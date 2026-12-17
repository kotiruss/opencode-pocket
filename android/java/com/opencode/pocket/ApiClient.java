package com.opencode.pocket;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.io.IOException;
import java.net.HttpURLConnection;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.net.UnknownHostException;
import java.nio.charset.Charset;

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

    /** Downloads a binary response (the update APK) to a local file. */
    static void download(String baseUrl, String token, String path, File dest, DownloadProgress progress) throws ApiException {
        ApiException last = null;
        for (int attempt = 0; attempt < 2; attempt++) {
            Log.i(TAG, "GET " + path + " download attempt " + (attempt + 1));
            try {
                downloadOnce(baseUrl, token, path, dest, progress);
                return;
            } catch (ApiException e) {
                last = e;
                boolean retry = attempt < 1 && isRetryable("GET", e);
                Log.w(TAG, "GET " + path + " download attempt " + (attempt + 1) + " failed: HTTP "
                        + e.status + " " + e.getMessage() + (retry ? " (retrying)" : ""));
                if (!retry) {
                    throw e;
                }
                try {
                    Thread.sleep(RETRY_DELAY_MS);
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                    throw e;
                }
            }
        }
        throw last;
    }

    private static void downloadOnce(String baseUrl, String token, String path, File dest, DownloadProgress progress) throws ApiException {
        HttpURLConnection conn = null;
        FileOutputStream out = null;
        long read = 0;
        long total = 0;
        try {
            conn = openConnection("GET", baseUrl, token, path, "application/vnd.android.package-archive");
            int status = conn.getResponseCode();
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
            total = conn.getContentLengthLong();
            Log.i(TAG, "GET " + path + " download -> " + status + " (" + total + " bytes)");
            InputStream in = conn.getInputStream();
            out = new FileOutputStream(dest);
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) != -1) {
                out.write(buf, 0, n);
                read += n;
                if (progress != null) {
                    try {
                        progress.onProgress(read, total);
                    } catch (Throwable ignored) {
                    }
                }
            }
            out.flush();
            try {
                in.close();
            } catch (Throwable ignored) {
            }
            Log.i(TAG, "GET " + path + " downloaded " + read + " bytes");
            if (progress != null) {
                try {
                    progress.onProgress(read, total > 0 ? total : read);
                } catch (Throwable ignored) {
                }
            }
        } catch (ApiException e) {
            throw e;
        } catch (UnknownHostException e) {
            Log.w(TAG, "GET " + path + " download failed after " + read + "/" + total + " bytes: " + e);
            throw new ApiException(0, "Сервер не найден (нет DNS или интернета): " + friendlyHost(baseUrl));
        } catch (SocketTimeoutException e) {
            Log.w(TAG, "GET " + path + " download failed after " + read + "/" + total + " bytes: " + e);
            throw new ApiException(0, "Сервер не ответил вовремя. Проверьте, что ПК включён и туннель запущен.");
        } catch (SSLException e) {
            Log.w(TAG, "GET " + path + " download failed after " + read + "/" + total + " bytes: " + e);
            throw new ApiException(0, "Ошибка защищённого соединения (TLS): " + e.getClass().getSimpleName()
                    + ". Возможно, Android слишком старый для этого шифрования.");
        } catch (IOException e) {
            Log.w(TAG, "GET " + path + " download failed after " + read + "/" + total + " bytes: " + e);
            throw new ApiException(0, "Нет связи с сервером: " + e.getClass().getSimpleName()
                    + (e.getMessage() == null ? "" : " (" + e.getMessage() + ")"));
        } catch (Throwable e) {
            Log.w(TAG, "GET " + path + " download failed after " + read + "/" + total + " bytes: " + e);
            throw new ApiException(0, "Ошибка загрузки: " + e.getClass().getSimpleName()
                    + (e.getMessage() == null ? "" : " (" + e.getMessage() + ")"));
        } finally {
            if (out != null) {
                try {
                    out.close();
                } catch (Throwable ignored) {
                }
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
