package com.opencode.pocket;

import android.app.Activity;
import android.content.ClipData;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.content.pm.Signature;
import android.net.Uri;
import android.os.Build;
import android.provider.Settings;

import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.InputStream;
import java.security.MessageDigest;
import java.util.HashSet;

/** Checks the Pocket server for a newer APK, downloads and verifies it, opens the installer. */
final class UpdateManager {
    static final String CHECK_PATH = "/api/m/app/update";
    static final String DOWNLOAD_PATH = "/api/m/app/download";
    /** Автопроверка при запуске списка сессий — не чаще раза в 30 минут. */
    static final long AUTO_CHECK_INTERVAL_MS = 30 * 60 * 1000L;
    private static final int BUFFER_SIZE = 8192;
    private static final char[] HEX = "0123456789abcdef".toCharArray();

    static final class Info {
        String version = "";
        String tag = "";
        String assetName = "";
        long size = 0L;
        String sha256 = "";
        String pageUrl = "";
        String downloadPath = DOWNLOAD_PATH;
    }

    private UpdateManager() {}

    static String installedVersionName(Context c) {
        try {
            return c.getPackageManager().getPackageInfo(c.getPackageName(), 0).versionName;
        } catch (Throwable e) {
            return "0.0.0";
        }
    }

    static Info parseInfo(JSONObject res) throws ApiException {
        Info info = new Info();
        info.version = res.optString("latest_version", "").trim();
        if (info.version.length() == 0) {
            throw new ApiException(0, "Сервер не сообщил версию обновления.");
        }
        info.tag = res.optString("latest_tag", "");
        info.assetName = res.optString("asset_name", "");
        info.size = res.optLong("size", 0L);
        info.sha256 = res.optString("sha256", "").trim().toLowerCase();
        info.pageUrl = res.optString("page_url", "");
        String download = res.optString("download", "");
        if (download.startsWith("/api/m/") && !download.startsWith("//")) {
            info.downloadPath = download;
        }
        return info;
    }

    static boolean isNewer(Context c, Info info) {
        return compareVersions(info.version, installedVersionName(c)) > 0;
    }

    static int compareVersions(String a, String b) {
        int[] x = versionParts(a);
        int[] y = versionParts(b);
        int n = Math.max(x.length, y.length);
        for (int i = 0; i < n; i++) {
            int xv = i < x.length ? x[i] : 0;
            int yv = i < y.length ? y[i] : 0;
            if (xv != yv) {
                return xv < yv ? -1 : 1;
            }
        }
        return 0;
    }

    private static int[] versionParts(String value) {
        if (value == null) {
            return new int[]{0};
        }
        String text = value.trim();
        if (text.startsWith("v") || text.startsWith("V")) {
            text = text.substring(1);
        }
        String[] raw = text.split("\\.");
        int[] parts = new int[raw.length];
        for (int i = 0; i < raw.length; i++) {
            String piece = raw[i];
            int n = 0;
            for (int j = 0; j < piece.length(); j++) {
                char ch = piece.charAt(j);
                if (ch < '0' || ch > '9') {
                    break;
                }
                if (n < 10000000) {
                    n = n * 10 + (ch - '0');
                }
            }
            parts[i] = n;
        }
        return parts;
    }

    /** Downloads the APK via the Pocket server, verifies it and returns the saved file. */
    static File download(Context c, String baseUrl, String token, Info info, ApiClient.DownloadProgress progress,
                         ApiClient.CancelToken cancel) throws ApiException {
        File dir = ApkProvider.updateDir(c);
        if (!dir.isDirectory() && !dir.mkdirs()) {
            throw new ApiException(0, "Не удалось создать папку для обновления.");
        }
        File[] old = dir.listFiles();
        if (old != null) {
            for (File f : old) {
                if (f.isFile()) {
                    f.delete();
                }
            }
        }
        String name = safeFilename(info);
        File part = new File(dir, name + ".part");
        File dest = new File(dir, name);
        try {
            ApiClient.download(baseUrl, token, info.downloadPath, part, info.size, progress, cancel);
            verifyDownloadedApk(c, part, info);
            if (dest.exists()) {
                dest.delete();
            }
            if (!part.renameTo(dest)) {
                throw new ApiException(0, "Не удалось сохранить обновление.");
            }
            return dest;
        } catch (ApiException e) {
            part.delete();
            throw e;
        } catch (Throwable e) {
            part.delete();
            throw new ApiException(0, "Не удалось сохранить обновление: " + e.getClass().getSimpleName());
        }
    }

    private static String safeFilename(Info info) {
        String name = info.assetName == null ? "" : info.assetName.trim();
        boolean ok = name.length() > 0 && name.length() <= 80 && name.endsWith(".apk") && !name.startsWith(".")
                && name.matches("[A-Za-z0-9._-]+");
        if (!ok) {
            String version = info.version == null ? "new" : info.version.replaceAll("[^0-9A-Za-z._-]", "_");
            name = "opencode-pocket-" + version + ".apk";
        }
        return name;
    }

    private static void verifyDownloadedApk(Context c, File apk, Info info) throws ApiException {
        long size = apk.length();
        if (size <= 0) {
            throw new ApiException(0, "Скачанный файл пустой.");
        }
        if (info.size > 0 && size != info.size) {
            throw new ApiException(0, "Размер скачанного APK не совпадает с ожидаемым.");
        }
        if (info.sha256 != null && info.sha256.length() > 0) {
            String actual = sha256File(apk);
            if (!info.sha256.equalsIgnoreCase(actual)) {
                throw new ApiException(0, "Контрольная сумма APK не совпала.");
            }
        }
        PackageInfo archive = readArchive(c, apk);
        PackageInfo current = currentPackage(c);
        if (!sameSigner(current, archive)) {
            throw new ApiException(0, "Подпись APK не совпадает с установленным приложением.");
        }
        if (versionCode(archive) <= versionCode(current)) {
            throw new ApiException(0, "Скачанная версия не новее установленной.");
        }
    }

    /** True when the file is a valid APK of this app signed with the same key and newer than installed. */
    static boolean isNewerApk(Context c, File apk) {
        try {
            PackageInfo archive = readArchive(c, apk);
            PackageInfo current = currentPackage(c);
            if (!sameSigner(current, archive)) {
                return false;
            }
            return versionCode(archive) > versionCode(current);
        } catch (Throwable e) {
            return false;
        }
    }

    private static PackageInfo readArchive(Context c, File apk) throws ApiException {
        try {
            PackageInfo info = c.getPackageManager().getPackageArchiveInfo(apk.getAbsolutePath(), PackageManager.GET_SIGNATURES);
            if (info == null || info.packageName == null) {
                throw new ApiException(0, "Скачанный файл не является APK.");
            }
            if (!c.getPackageName().equals(info.packageName)) {
                throw new ApiException(0, "APK относится к другому приложению.");
            }
            return info;
        } catch (ApiException e) {
            throw e;
        } catch (Throwable e) {
            throw new ApiException(0, "Не удалось проверить APK: " + e.getClass().getSimpleName());
        }
    }

    private static PackageInfo currentPackage(Context c) throws ApiException {
        try {
            return c.getPackageManager().getPackageInfo(c.getPackageName(), PackageManager.GET_SIGNATURES);
        } catch (Throwable e) {
            throw new ApiException(0, "Не удалось проверить установленное приложение.");
        }
    }

    private static long versionCode(PackageInfo info) {
        if (Build.VERSION.SDK_INT >= 28) {
            return info.getLongVersionCode();
        }
        return info.versionCode;
    }

    private static boolean sameSigner(PackageInfo current, PackageInfo archive) {
        Signature[] cur = current == null ? null : current.signatures;
        Signature[] arc = archive == null ? null : archive.signatures;
        if (cur == null || arc == null || cur.length == 0 || arc.length == 0) {
            return false;
        }
        HashSet<String> known = new HashSet<String>();
        for (Signature s : cur) {
            known.add(sha256(s.toByteArray()));
        }
        for (Signature s : arc) {
            if (!known.contains(sha256(s.toByteArray()))) {
                return false;
            }
        }
        return true;
    }

    private static String sha256(byte[] data) {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            return hex(md.digest(data));
        } catch (Throwable e) {
            return "";
        }
    }

    private static String sha256File(File file) throws ApiException {
        InputStream in = null;
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            in = new FileInputStream(file);
            byte[] buf = new byte[BUFFER_SIZE];
            int n;
            while ((n = in.read(buf)) != -1) {
                md.update(buf, 0, n);
            }
            return hex(md.digest());
        } catch (Throwable e) {
            throw new ApiException(0, "Не удалось проверить контрольную сумму APK.");
        } finally {
            if (in != null) {
                try {
                    in.close();
                } catch (Throwable ignored) {
                }
            }
        }
    }

    private static String hex(byte[] digest) {
        StringBuilder sb = new StringBuilder(digest.length * 2);
        for (byte b : digest) {
            sb.append(HEX[(b >> 4) & 0xF]).append(HEX[b & 0xF]);
        }
        return sb.toString();
    }

    static boolean canInstallPackages(Context c) {
        try {
            return c.getPackageManager().canRequestPackageInstalls();
        } catch (Throwable e) {
            return true;
        }
    }

    static void openInstallPermissionSettings(Context c) {
        try {
            c.startActivity(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                    Uri.parse("package:" + c.getPackageName())));
            return;
        } catch (Throwable ignored) {
        }
        try {
            c.startActivity(new Intent(Settings.ACTION_SECURITY_SETTINGS));
        } catch (Throwable ignored) {
        }
    }

    static void startInstaller(Context c, File apk) {
        Uri uri = ApkProvider.uriFor(apk);
        Intent intent = new Intent(Intent.ACTION_VIEW);
        intent.setDataAndType(uri, "application/vnd.android.package-archive");
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        intent.setClipData(ClipData.newRawUri("apk", uri));
        if (!(c instanceof Activity)) {
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        }
        c.startActivity(intent);
    }
}
