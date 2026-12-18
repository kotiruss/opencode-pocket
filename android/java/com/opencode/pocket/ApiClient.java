package com.opencode.pocket;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.io.RandomAccessFile;
import java.io.IOException;
import java.net.HttpURLConnection;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.net.UnknownHostException;
import java.nio.charset.Charset;

import android.util.Base64;
import android.util.Log;

import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLException;
import javax.net.ssl.SSLSocketFactory;

import org.json.JSONObject;

/** Minimal JSON client for the Pocket mobile API (java.net + org.json only). */
final class ApiClient {
    private static final String TAG = "PocketApi";
    private static final Charset UTF8 = Charset.forName("UTF-8");
    private static final int CONNECT_TIMEOUT_MS = 20000;
    private static final int READ_TIMEOUT_MS = 60000;
    /** GET-запросы повторяем при обрыве/таймауте: мобильная сеть и туннель бывают нестабильны. */
    private static final int GET_ATTEMPTS = 3;
    private static final long RETRY_DELAY_MS = 900;
    /** APK качаем короткими Range-кусками: обрыв одного куска не теряет прогресс. */
    private static final int DOWNLOAD_CHUNK_BYTES = 32 * 1024;
    private static final int DOWNLOAD_CHUNK_ATTEMPTS = 4;
    private static final int DOWNLOAD_CONNECT_TIMEOUT_MS = 15000;
    private static final int DOWNLOAD_READ_TIMEOUT_MS = 20000;
    /**
     * Фото уходят маленькими кусками: на некоторых мобильных сетях тело запроса
     * даже в 64 КБ не доходит до сервера (заголовки приходят, тело висит до
     * таймаута). Стартовый размер приходит от сервера (4 КБ); при таймауте
     * кусок дробится до 1 КБ, затем включается JSON base64 (до 512 Б), который
     * идёт тем же маленьким JSON-путём, что и обычные сообщения.
     */
    private static final int UPLOAD_FALLBACK_CHUNK_BYTES = 4096;
    private static final int UPLOAD_MIN_RAW_CHUNK_BYTES = 1024;
    private static final int UPLOAD_MIN_JSON_CHUNK_BYTES = 512;
    private static final int UPLOAD_MAX_CHUNK_BYTES = 256 * 1024;
    private static final int UPLOAD_CHUNK_READ_TIMEOUT_MS = 20000;
    private static final int UPLOAD_SERVER_ATTEMPTS = 3;

    interface DownloadProgress {
        void onProgress(long read, long total);
    }

    /**
     * Отмена запроса из другого потока: разрывает текущее соединение, чтобы
     * зависшая отправка большого фото не блокировала экран навсегда.
     */
    static final class CancelToken {
        private volatile HttpURLConnection conn;
        private volatile String reason;

        void cancel(String why) {
            if (reason == null) {
                reason = why == null || why.length() == 0 ? "Запрос отменён" : why;
            }
            HttpURLConnection c = conn;
            if (c != null) {
                try {
                    c.disconnect();
                } catch (Throwable ignored) {
                }
            }
        }

        boolean isCancelled() {
            return reason != null;
        }

        String reason() {
            String r = reason;
            return r == null ? "Запрос отменён" : r;
        }

        private void attach(HttpURLConnection c) {
            conn = c;
            if (reason != null && c != null) {
                try {
                    c.disconnect();
                } catch (Throwable ignored) {
                }
            }
        }

        private void detach(HttpURLConnection c) {
            if (conn == c) {
                conn = null;
            }
        }
    }

    private ApiClient() {}

    static JSONObject get(String baseUrl, String token, String path) throws ApiException {
        return request("GET", baseUrl, token, path, null);
    }

    static JSONObject post(String baseUrl, String token, String path, JSONObject body) throws ApiException {
        return request("POST", baseUrl, token, path, body == null ? new JSONObject() : body);
    }

    static JSONObject request(String method, String baseUrl, String token, String path, JSONObject body) throws ApiException {
        return request(method, baseUrl, token, path, body, null);
    }

    static JSONObject request(String method, String baseUrl, String token, String path, JSONObject body, CancelToken cancel) throws ApiException {
        // POST (отправка сообщения, разрешение, вход) не повторяем автоматически,
        // чтобы не продублировать действие; GET безопасно повторить.
        int attempts = "GET".equals(method) ? GET_ATTEMPTS : 1;
        ApiException last = null;
        for (int attempt = 0; attempt < attempts; attempt++) {
            if (cancel != null && cancel.isCancelled()) {
                throw new ApiException(0, cancel.reason());
            }
            try {
                return requestOnce(method, baseUrl, token, path, body, cancel);
            } catch (ApiException e) {
                last = e;
                if (attempt >= attempts - 1 || !isRetryable(method, e)) {
                    throw e;
                }
                try {
                    Thread.sleep(RETRY_DELAY_MS * (attempt + 1));
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                    throw e;
                }
            }
        }
        throw last;
    }

    private static boolean isRetryable(String method, ApiException e) {
        if (!"GET".equals(method)) {
            return false;
        }
        // status == 0 — таймаут/обрыв/DNS; 502/503/504 — временная недоступность Pocket/OpenCode.
        return e.status == 0 || e.status == 502 || e.status == 503 || e.status == 504;
    }

    private static HttpURLConnection openConnection(String method, String baseUrl, String token, String path, String accept) throws IOException {
        URL url = new URL(baseUrl + path);
        HttpURLConnection conn = (HttpURLConnection) url.openConnection();
        conn.setRequestMethod(method);
        conn.setConnectTimeout(CONNECT_TIMEOUT_MS);
        conn.setReadTimeout(READ_TIMEOUT_MS);
        conn.setUseCaches(false);
        // Не переиспользуем «залипшее» keep-alive соединение через мобильную сеть/Cloudflare.
        conn.setRequestProperty("Connection", "close");
        conn.setRequestProperty("Accept", accept);
        conn.setRequestProperty("User-Agent", "OpenCodePocket-Android/1.2");
        if (token != null && token.length() > 0) {
            conn.setRequestProperty("Authorization", "Bearer " + token);
        }
        if (conn instanceof HttpsURLConnection) {
            HttpsURLConnection https = (HttpsURLConnection) conn;
            try {
                SSLSocketFactory base = https.getSSLSocketFactory();
                if (base == null) {
                    base = (SSLSocketFactory) HttpsURLConnection.getDefaultSSLSocketFactory();
                }
                https.setSSLSocketFactory(new Tls12SocketFactory(base));
            } catch (Throwable ignored) {
            }
        }
        return conn;
    }

    private static JSONObject requestOnce(String method, String baseUrl, String token, String path, JSONObject body, CancelToken cancel) throws ApiException {
        HttpURLConnection conn = null;
        try {
            if (cancel != null && cancel.isCancelled()) {
                throw new ApiException(0, cancel.reason());
            }
            conn = openConnection(method, baseUrl, token, path, "application/json");
            if (cancel != null) {
                cancel.attach(conn);
            }
            if (body != null) {
                byte[] payload = body.toString().getBytes(UTF8);
                conn.setDoOutput(true);
                conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                try {
                    conn.setFixedLengthStreamingMode(payload.length);
                } catch (Throwable ignored) {
                }
                if (cancel != null && cancel.isCancelled()) {
                    throw new ApiException(0, cancel.reason());
                }
                OutputStream os = conn.getOutputStream();
                try {
                    int off = 0;
                    while (off < payload.length) {
                        if (cancel != null && cancel.isCancelled()) {
                            throw new ApiException(0, cancel.reason());
                        }
                        int chunk = Math.min(16 * 1024, payload.length - off);
                        os.write(payload, off, chunk);
                        off += chunk;
                    }
                    os.flush();
                } finally {
                    try {
                        os.close();
                    } catch (Throwable ignored) {
                    }
                }
            }
            if (cancel != null && cancel.isCancelled()) {
                throw new ApiException(0, cancel.reason());
            }
            int status = conn.getResponseCode();
            InputStream stream = status >= 400 ? conn.getErrorStream() : conn.getInputStream();
            String text = readAll(stream);
            JSONObject json = null;
            if (text != null && text.trim().length() > 0) {
                try {
                    json = new JSONObject(text);
                } catch (Throwable parseError) {
                    json = null;
                }
            }
            if (status >= 200 && status < 300) {
                if (!"GET".equals(method)) {
                    Log.i(TAG, method + " " + path + " -> " + status + " (" + (text == null ? 0 : text.length()) + " chars)");
                }
                return json == null ? new JSONObject() : json;
            }
            String message = "HTTP " + status;
            if (json != null && json.optString("error", "").length() > 0) {
                message = json.optString("error");
            }
            Log.w(TAG, method + " " + path + " -> " + status + " " + message);
            throw new ApiException(status, message);
        } catch (ApiException e) {
            if (cancel != null && cancel.isCancelled()) {
                Log.w(TAG, method + " " + path + " cancelled: " + cancel.reason());
                throw new ApiException(0, cancel.reason());
            }
            throw e;
        } catch (UnknownHostException e) {
            if (cancel != null && cancel.isCancelled()) {
                Log.w(TAG, method + " " + path + " cancelled: " + cancel.reason());
                throw new ApiException(0, cancel.reason());
            }
            String msg = "Сервер не найден (нет DNS или интернета): " + friendlyHost(baseUrl);
            Log.w(TAG, method + " " + path + " failed: " + msg);
            throw new ApiException(0, msg);
        } catch (SocketTimeoutException e) {
            if (cancel != null && cancel.isCancelled()) {
                Log.w(TAG, method + " " + path + " cancelled: " + cancel.reason());
                throw new ApiException(0, cancel.reason());
            }
            String msg = "Сервер не ответил вовремя. Проверьте, что ПК включён и туннель запущен.";
            Log.w(TAG, method + " " + path + " failed: " + msg);
            throw new ApiException(0, msg);
        } catch (SSLException e) {
            if (cancel != null && cancel.isCancelled()) {
                Log.w(TAG, method + " " + path + " cancelled: " + cancel.reason());
                throw new ApiException(0, cancel.reason());
            }
            String msg = "Ошибка защищённого соединения (TLS): " + e.getClass().getSimpleName()
                    + ". Возможно, Android слишком старый для этого шифрования.";
            Log.w(TAG, method + " " + path + " failed: " + msg);
            throw new ApiException(0, msg);
        } catch (IOException e) {
            if (cancel != null && cancel.isCancelled()) {
                Log.w(TAG, method + " " + path + " cancelled: " + cancel.reason());
                throw new ApiException(0, cancel.reason());
            }
            String msg = "Нет связи с сервером: " + e.getClass().getSimpleName()
                    + (e.getMessage() == null ? "" : " (" + e.getMessage() + ")");
            Log.w(TAG, method + " " + path + " failed: " + msg);
            throw new ApiException(0, msg);
        } catch (Throwable e) {
            if (cancel != null && cancel.isCancelled()) {
                Log.w(TAG, method + " " + path + " cancelled: " + cancel.reason());
                throw new ApiException(0, cancel.reason());
            }
            String msg = "Ошибка запроса: " + e.getClass().getSimpleName()
                    + (e.getMessage() == null ? "" : " (" + e.getMessage() + ")");
            Log.w(TAG, method + " " + path + " failed: " + msg);
            throw new ApiException(0, msg);
        } finally {
            if (cancel != null) {
                cancel.detach(conn);
            }
            if (conn != null) {
                try {
                    conn.disconnect();
                } catch (Throwable ignored) {
                }
            }
        }
    }

    /**
     * Downloads the update APK as small Range chunks, retrying only the failed
     * chunk. Old servers that ignore Range are handled transparently by one
     * full-body download. Cancel disconnects the active chunk immediately.
     */
    static void download(String baseUrl, String token, String path, File dest, long expectedSize,
                         DownloadProgress progress, CancelToken cancel) throws ApiException {
        try {
            if (dest.exists()) {
                dest.delete();
            }
        } catch (Throwable ignored) {
        }
        long total = expectedSize > 0 ? expectedSize : -1L;
        long offset = 0L;
        boolean useRange = true;
        int chunkNo = 0;
        while (true) {
            if (cancel != null && cancel.isCancelled()) {
                throw new ApiException(0, cancel.reason());
            }
            if (total > 0 && offset >= total) {
                break;
            }
            ApiException lastError = null;
            boolean advanced = false;
            for (int attempt = 1; attempt <= DOWNLOAD_CHUNK_ATTEMPTS && !advanced; attempt++) {
                if (cancel != null && cancel.isCancelled()) {
                    throw new ApiException(0, cancel.reason());
                }
                chunkNo++;
                long end = useRange ? (offset + DOWNLOAD_CHUNK_BYTES - 1L) : -1L;
                if (useRange && total > 0) {
                    end = Math.min(end, total - 1L);
                }
                HttpURLConnection conn = null;
                FileOutputStream out = null;
                boolean append = offset > 0;
                try {
                    conn = openConnection("GET", baseUrl, token, path, "application/vnd.android.package-archive");
                    conn.setConnectTimeout(DOWNLOAD_CONNECT_TIMEOUT_MS);
                    conn.setReadTimeout(DOWNLOAD_READ_TIMEOUT_MS);
                    if (useRange) {
                        conn.setRequestProperty("Range", "bytes=" + offset + "-" + end);
                    }
                    if (cancel != null) {
                        cancel.attach(conn);
                    }
                    int status = conn.getResponseCode();
                    if (status == 416 && total > 0 && offset >= total) {
                        advanced = true;
                        break;
                    }
                    if (status == 200 && offset > 0) {
                        // Server ignored Range: restart from byte 0 with the full body.
                        Log.i(TAG, "GET " + path + " Range ignored at offset " + offset + ", restarting full download");
                        offset = 0L;
                        append = false;
                        useRange = false;
                    }
                    if (status < 200 || status >= 300) {
                        String text = readAll(conn.getErrorStream());
                        String message = "HTTP " + status;
                        try {
                            JSONObject json = new JSONObject(text);
                            if (json.optString("error", "").length() > 0) {
                                message = json.optString("error");
                            }
                        } catch (Throwable ignored) {
                        }
                        throw new ApiException(status, message);
                    }
                    long contentLength = conn.getContentLengthLong();
                    long responseTotal = total;
                    long expectedBody = contentLength;
                    if (status == 206) {
                        String contentRange = conn.getHeaderField("Content-Range");
                        long[] parsed = parseContentRange(contentRange);
                        if (parsed == null || parsed[0] != offset) {
                            throw new IOException("Некорректный ответ сервера (Content-Range)");
                        }
                        long rangeTotal = parsed[1];
                        if (rangeTotal > 0) {
                            total = rangeTotal;
                            responseTotal = rangeTotal;
                        }
                        expectedBody = parsed[2];
                    } else if (status == 200) {
                        if (contentLength > 0) {
                            total = contentLength;
                            responseTotal = contentLength;
                            expectedBody = contentLength;
                        } else if (total > 0) {
                            expectedBody = total;
                        }
                        offset = 0L;
                        append = false;
                    }
                    Log.i(TAG, "GET " + path + " chunk " + chunkNo + " offset=" + offset
                            + " status=" + status + " body=" + expectedBody + " total=" + responseTotal
                            + " attempt=" + attempt);
                    InputStream in = conn.getInputStream();
                    if (append) {
                        // Discard a partial body left by a previously failed attempt of this chunk.
                        RandomAccessFile raf = new RandomAccessFile(dest, "rw");
                        try {
                            raf.setLength(offset);
                        } finally {
                            raf.close();
                        }
                    }
                    out = new FileOutputStream(dest, append);
                    byte[] buf = new byte[8192];
                    long written = 0;
                    int n;
                    while ((n = in.read(buf)) != -1) {
                        if (cancel != null && cancel.isCancelled()) {
                            throw new ApiException(0, cancel.reason());
                        }
                        out.write(buf, 0, n);
                        written += n;
                        if (progress != null) {
                            try {
                                progress.onProgress(offset + written, responseTotal);
                            } catch (Throwable ignored) {
                            }
                        }
                    }
                    out.flush();
                    try {
                        in.close();
                    } catch (Throwable ignored) {
                    }
                    if (expectedBody > 0 && written != expectedBody) {
                        throw new IOException("Соединение оборвалось: получено " + written + " из " + expectedBody + " байт");
                    }
                    if (status == 206) {
                        offset += written;
                    } else {
                        offset = written;
                        if (total <= 0) {
                            total = written;
                        }
                    }
                    if (progress != null) {
                        try {
                            progress.onProgress(offset, total);
                        } catch (Throwable ignored) {
                        }
                    }
                    Log.i(TAG, "GET " + path + " chunk " + chunkNo + " ok received=" + written
                            + " offset=" + offset + "/" + total);
                    advanced = true;
                } catch (ApiException e) {
                    if (cancel != null && cancel.isCancelled()) {
                        throw new ApiException(0, cancel.reason());
                    }
                    lastError = e;
                    if (!isRetryable("GET", e) && e.status != 408 && e.status != 429) {
                        throw e;
                    }
                } catch (Throwable e) {
                    if (cancel != null && cancel.isCancelled()) {
                        throw new ApiException(0, cancel.reason());
                    }
                    String msg = downloadErrorMessage(baseUrl, e);
                    lastError = new ApiException(0, msg);
                } finally {
                    if (out != null) {
                        try {
                            out.close();
                        } catch (Throwable ignored) {
                        }
                    }
                    if (cancel != null) {
                        cancel.detach(conn);
                    }
                    if (conn != null) {
                        try {
                            conn.disconnect();
                        } catch (Throwable ignored) {
                        }
                    }
                }
                if (!advanced && attempt < DOWNLOAD_CHUNK_ATTEMPTS) {
                    Log.w(TAG, "GET " + path + " chunk at offset " + offset + " failed (attempt "
                            + attempt + "/" + DOWNLOAD_CHUNK_ATTEMPTS + "): "
                            + (lastError == null ? "unknown" : lastError.getMessage()) + "; retrying");
                    try {
                        Thread.sleep(RETRY_DELAY_MS * attempt);
                    } catch (InterruptedException interrupted) {
                        Thread.currentThread().interrupt();
                        throw lastError != null ? lastError
                                : new ApiException(0, "Загрузка прервана");
                    }
                }
            }
            if (!advanced) {
                throw lastError != null ? lastError
                        : new ApiException(0, "Не удалось скачать обновление.");
            }
        }
        long size = dest.length();
        Log.i(TAG, "GET " + path + " downloaded " + size + " bytes in " + chunkNo + " request(s)");
        if (progress != null) {
            try {
                progress.onProgress(size, size);
            } catch (Throwable ignored) {
            }
        }
    }

    /** Parses "bytes start-end/total" -> [start, total, bodyLength], or null. */
    private static long[] parseContentRange(String header) {
        if (header == null) {
            return null;
        }
        String value = header.trim();
        if (!value.toLowerCase().startsWith("bytes ")) {
            return null;
        }
        try {
            String rest = value.substring(6).trim();
            int slash = rest.indexOf('/');
            if (slash <= 0) {
                return null;
            }
            String span = rest.substring(0, slash).trim();
            String totalText = rest.substring(slash + 1).trim();
            int dash = span.indexOf('-');
            if (dash <= 0) {
                return null;
            }
            long start = Long.parseLong(span.substring(0, dash).trim());
            long end = Long.parseLong(span.substring(dash + 1).trim());
            long total = "*".equals(totalText) ? -1L : Long.parseLong(totalText);
            if (end < start) {
                return null;
            }
            return new long[]{start, total, end - start + 1};
        } catch (Throwable e) {
            return null;
        }
    }

    private static String downloadErrorMessage(String baseUrl, Throwable e) {
        if (e instanceof UnknownHostException) {
            return "Сервер не найден (нет DNS или интернета): " + friendlyHost(baseUrl);
        }
        if (e instanceof SocketTimeoutException) {
            return "Сервер не ответил вовремя. Проверьте, что ПК включён и туннель запущен.";
        }
        if (e instanceof SSLException) {
            return "Ошибка защищённого соединения (TLS): " + e.getClass().getSimpleName()
                    + ". Возможно, Android слишком старый для этого шифрования.";
        }
        if (e instanceof IOException) {
            return "Нет связи с сервером: " + e.getClass().getSimpleName()
                    + (e.getMessage() == null ? "" : " (" + e.getMessage() + ")");
        }
        return "Ошибка загрузки: " + e.getClass().getSimpleName()
                + (e.getMessage() == null ? "" : " (" + e.getMessage() + ")");
    }

    /** Прогресс/попытка загрузки фото; вызывается из фонового потока загрузки. */
    interface UploadListener {
        void onUploadProgress(int sentBytes, int totalBytes, int chunkBytes, boolean jsonMode, String note);
    }

    /** Подобранные для этой сети размер куска и транспорт (raw или JSON base64). */
    static final class UploadResult {
        final int chunkBytes;
        final boolean jsonMode;

        UploadResult(int chunkBytes, boolean jsonMode) {
            this.chunkBytes = chunkBytes;
            this.jsonMode = jsonMode;
        }
    }

    /**
     * Загружает фото целиком адаптивными кусками. При таймауте/обрыве (status 0
     * или 408) кусок дробится пополам: 4 КБ → 2 КБ → 1 КБ, затем транспорт
     * переключается на JSON base64 (1 КБ → 512 Б), который идёт тем же маленьким
     * JSON-путём, что и обычные сообщения. Серверные 5xx/429 считаются
     * временными и повторяются тем же размером. Отмена разрывает соединение.
     */
    static UploadResult uploadPhotoData(String baseUrl, String token, String uploadPath, byte[] data,
                                        int initialChunkBytes, boolean startJsonMode, CancelToken cancel,
                                        UploadListener listener) throws ApiException {
        int chunk = initialChunkBytes;
        if (chunk <= 0 || chunk > UPLOAD_MAX_CHUNK_BYTES) {
            chunk = UPLOAD_FALLBACK_CHUNK_BYTES;
        }
        boolean jsonMode = startJsonMode;
        if (jsonMode) {
            if (chunk < UPLOAD_MIN_JSON_CHUNK_BYTES) {
                chunk = UPLOAD_MIN_JSON_CHUNK_BYTES;
            }
            if (chunk > UPLOAD_MIN_RAW_CHUNK_BYTES) {
                chunk = UPLOAD_MIN_RAW_CHUNK_BYTES;
            }
        } else if (chunk < UPLOAD_MIN_RAW_CHUNK_BYTES) {
            chunk = UPLOAD_MIN_RAW_CHUNK_BYTES;
        }
        int offset = 0;
        int transientFailures = 0;
        int minSizeFailures = 0;
        while (offset < data.length) {
            if (cancel != null && cancel.isCancelled()) {
                throw new ApiException(0, cancel.reason());
            }
            int len = Math.min(chunk, data.length - offset);
            if (listener != null) {
                listener.onUploadProgress(offset, data.length, len, jsonMode, null);
            }
            try {
                JSONObject res = uploadChunkOnce(baseUrl, token, uploadPath + "?offset=" + offset,
                        data, offset, len, cancel, jsonMode);
                int received = res.optInt("received", offset + len);
                int next = Math.max(offset + len, Math.min(received, data.length));
                offset = Math.min(next, data.length);
                transientFailures = 0;
                minSizeFailures = 0;
                Log.i(TAG, "photo chunk ok offset=" + offset + "/" + data.length + " sent=" + len
                        + " mode=" + (jsonMode ? "json" : "raw") + " chunk=" + chunk);
            } catch (ApiException e) {
                if (cancel != null && cancel.isCancelled()) {
                    throw new ApiException(0, cancel.reason());
                }
                boolean sizeOrNetwork = e.status == 0 || e.status == 408;
                boolean transientServer = e.status == 429 || e.status == 500 || e.status == 502
                        || e.status == 503 || e.status == 504;
                Log.w(TAG, "POST " + uploadPath + " chunk offset=" + offset + " len=" + len
                        + " mode=" + (jsonMode ? "json" : "raw") + " failed: HTTP " + e.status
                        + " " + e.getMessage());
                if (sizeOrNetwork) {
                    transientFailures = 0;
                    if (!jsonMode && len > UPLOAD_MIN_RAW_CHUNK_BYTES) {
                        chunk = Math.max(UPLOAD_MIN_RAW_CHUNK_BYTES, Math.min(chunk, len) / 2);
                        minSizeFailures = 0;
                        Log.i(TAG, "upload chunk failed at this size: shrinking chunk to " + chunk
                                + " bytes (retrying)");
                        notifyDowngrade(listener, offset, data.length, chunk, false, "кусок " + chunkLabel(chunk));
                        continue;
                    }
                    if (!jsonMode) {
                        jsonMode = true;
                        chunk = UPLOAD_MIN_RAW_CHUNK_BYTES;
                        minSizeFailures = 0;
                        Log.i(TAG, "raw upload chunks failed: switching to JSON base64 chunks of " + chunk
                                + " bytes (retrying)");
                        notifyDowngrade(listener, offset, data.length, chunk, true,
                                "JSON-кусочки " + chunkLabel(chunk));
                        continue;
                    }
                    if (len > UPLOAD_MIN_JSON_CHUNK_BYTES) {
                        chunk = Math.max(UPLOAD_MIN_JSON_CHUNK_BYTES, Math.min(chunk, len) / 2);
                        minSizeFailures = 0;
                        Log.i(TAG, "JSON upload chunk failed: shrinking chunk to " + chunk + " bytes (retrying)");
                        notifyDowngrade(listener, offset, data.length, chunk, true,
                                "JSON-кусочки " + chunkLabel(chunk));
                        continue;
                    }
                    minSizeFailures++;
                    if (minSizeFailures >= 2) {
                        throw e;
                    }
                    Log.w(TAG, "POST " + uploadPath + " chunk offset=" + offset + " at minimum size failed: HTTP "
                            + e.status + " (retrying)");
                    sleepBeforeRetry(1);
                } else if (transientServer) {
                    transientFailures++;
                    if (transientFailures >= UPLOAD_SERVER_ATTEMPTS) {
                        throw e;
                    }
                    Log.w(TAG, "POST " + uploadPath + " chunk offset=" + offset + " server error: HTTP " + e.status
                            + " (retrying, attempt " + (transientFailures + 1) + "/" + UPLOAD_SERVER_ATTEMPTS + ")");
                    sleepBeforeRetry(transientFailures);
                } else {
                    throw e;
                }
            }
        }
        return new UploadResult(chunk, jsonMode);
    }

    private static void notifyDowngrade(UploadListener listener, int offset, int total, int chunk,
                                        boolean jsonMode, String note) {
        if (listener != null) {
            listener.onUploadProgress(offset, total, chunk, jsonMode, note);
        }
    }

    private static String chunkLabel(int bytes) {
        if (bytes >= 1024 && bytes % 1024 == 0) {
            return (bytes / 1024) + " КБ";
        }
        return bytes + " Б";
    }

    private static void sleepBeforeRetry(int attempt) throws ApiException {
        try {
            Thread.sleep(RETRY_DELAY_MS * Math.max(1, attempt));
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw new ApiException(0, "Загрузка фото прервана");
        }
    }

    private static JSONObject uploadChunkOnce(String baseUrl, String token, String path, byte[] data, int offset,
                                              int length, CancelToken cancel, boolean jsonMode) throws ApiException {
        HttpURLConnection conn = null;
        try {
            if (cancel != null && cancel.isCancelled()) {
                throw new ApiException(0, cancel.reason());
            }
            conn = openConnection("POST", baseUrl, token, path, "application/json");
            conn.setConnectTimeout(DOWNLOAD_CONNECT_TIMEOUT_MS);
            conn.setReadTimeout(UPLOAD_CHUNK_READ_TIMEOUT_MS);
            conn.setDoOutput(true);
            byte[] payload = null;
            if (jsonMode) {
                // Запасной транспорт: тот же маленький JSON-POST, что и у текста.
                JSONObject wrap = new JSONObject();
                try {
                    wrap.put("offset", offset);
                    wrap.put("data", Base64.encodeToString(data, offset, length, Base64.NO_WRAP));
                } catch (Throwable ignored) {
                }
                payload = wrap.toString().getBytes(UTF8);
                conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            } else {
                conn.setRequestProperty("Content-Type", "application/octet-stream");
            }
            int total = payload != null ? payload.length : length;
            try {
                conn.setFixedLengthStreamingMode(total);
            } catch (Throwable ignored) {
            }
            if (cancel != null) {
                cancel.attach(conn);
            }
            OutputStream os = conn.getOutputStream();
            try {
                int off = 0;
                while (off < total) {
                    if (cancel != null && cancel.isCancelled()) {
                        throw new ApiException(0, cancel.reason());
                    }
                    int piece = Math.min(16 * 1024, total - off);
                    if (payload != null) {
                        os.write(payload, off, piece);
                    } else {
                        os.write(data, offset + off, piece);
                    }
                    off += piece;
                }
                os.flush();
            } finally {
                try {
                    os.close();
                } catch (Throwable ignored) {
                }
            }
            int status = conn.getResponseCode();
            InputStream stream = status >= 400 ? conn.getErrorStream() : conn.getInputStream();
            String text = readAll(stream);
            JSONObject json = null;
            if (text != null && text.trim().length() > 0) {
                try {
                    json = new JSONObject(text);
                } catch (Throwable parseError) {
                    json = null;
                }
            }
            if (status >= 200 && status < 300) {
                return json == null ? new JSONObject() : json;
            }
            String message = "HTTP " + status;
            if (json != null && json.optString("error", "").length() > 0) {
                message = json.optString("error");
            }
            throw new ApiException(status, message);
        } catch (ApiException e) {
            if (cancel != null && cancel.isCancelled()) {
                throw new ApiException(0, cancel.reason());
            }
            throw e;
        } catch (Throwable e) {
            if (cancel != null && cancel.isCancelled()) {
                throw new ApiException(0, cancel.reason());
            }
            if (e instanceof UnknownHostException) {
                throw new ApiException(0, "Сервер не найден (нет DNS или интернета): " + friendlyHost(baseUrl));
            }
            if (e instanceof SocketTimeoutException) {
                throw new ApiException(0, "Сервер не ответил вовремя. Проверьте, что ПК включён и туннель запущен.");
            }
            if (e instanceof SSLException) {
                throw new ApiException(0, "Ошибка защищённого соединения (TLS): " + e.getClass().getSimpleName()
                        + ". Возможно, Android слишком старый для этого шифрования.");
            }
            throw new ApiException(0, "Ошибка загрузки фото: " + e.getClass().getSimpleName()
                    + (e.getMessage() == null ? "" : " (" + e.getMessage() + ")"));
        } finally {
            if (cancel != null) {
                cancel.detach(conn);
            }
            if (conn != null) {
                try {
                    conn.disconnect();
                } catch (Throwable ignored) {
                }
            }
        }
    }

    private static String friendlyHost(String baseUrl) {
        try {
            return new URL(baseUrl).getHost();
        } catch (Throwable ignored) {
            return baseUrl == null ? "" : baseUrl;
        }
    }

    private static String readAll(InputStream stream) throws IOException {
        if (stream == null) {
            return "";
        }
        BufferedReader reader = new BufferedReader(new InputStreamReader(stream, UTF8), 8192);
        StringBuilder sb = new StringBuilder();
        char[] buf = new char[4096];
        int n;
        while ((n = reader.read(buf)) != -1) {
            sb.append(buf, 0, n);
        }
        reader.close();
        return sb.toString();
    }

    static String urlEncode(String value) {
        try {
            return java.net.URLEncoder.encode(value, "UTF-8");
        } catch (Throwable ignored) {
            return value == null ? "" : value;
        }
    }
}
