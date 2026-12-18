package com.opencode.pocket;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Build;

final class Prefs {
    private static final String FILE = "pocket_prefs";
    private static final String KEY_BASE_URL = "base_url";
    private static final String KEY_TOKEN = "token";
    private static final String KEY_DARK = "dark_theme";
    private static final String KEY_PENDING_APK = "pending_apk";
    private static final String KEY_LAST_UPDATE_CHECK = "last_update_check";
    private static final String KEY_PHOTO_URL = "photo_tuning_url";
    private static final String KEY_PHOTO_CHUNK = "photo_chunk_bytes";
    private static final String KEY_PHOTO_JSON = "photo_json_mode";

    private Prefs() {}

    private static SharedPreferences sp(Context ctx) {
        return ctx.getApplicationContext().getSharedPreferences(FILE, Context.MODE_PRIVATE);
    }

    static String getBaseUrl(Context ctx) {
        return sp(ctx).getString(KEY_BASE_URL, "");
    }

    static String getToken(Context ctx) {
        return sp(ctx).getString(KEY_TOKEN, "");
    }

    static void savePair(Context ctx, String baseUrl, String token) {
        sp(ctx).edit().putString(KEY_BASE_URL, baseUrl).putString(KEY_TOKEN, token).commit();
    }

    static void clearToken(Context ctx) {
        sp(ctx).edit().remove(KEY_TOKEN).commit();
    }

    static boolean isDark(Context ctx) {
        return sp(ctx).getBoolean(KEY_DARK, false);
    }

    static void setDark(Context ctx, boolean dark) {
        sp(ctx).edit().putBoolean(KEY_DARK, dark).commit();
    }

    static String getPendingApk(Context ctx) {
        return sp(ctx).getString(KEY_PENDING_APK, "");
    }

    static void setPendingApk(Context ctx, String path) {
        sp(ctx).edit().putString(KEY_PENDING_APK, path == null ? "" : path).commit();
    }

    static long getLastUpdateCheck(Context ctx) {
        return sp(ctx).getLong(KEY_LAST_UPDATE_CHECK, 0L);
    }

    static void setLastUpdateCheck(Context ctx, long millis) {
        sp(ctx).edit().putLong(KEY_LAST_UPDATE_CHECK, millis).commit();
    }

    /** Рабочий размер куска фото для этого сервера (0 — ещё не подобран). */
    static int getPhotoChunkBytes(Context ctx, String baseUrl) {
        SharedPreferences p = sp(ctx);
        if (!p.getString(KEY_PHOTO_URL, "").equals(baseUrl == null ? "" : baseUrl)) {
            return 0;
        }
        return p.getInt(KEY_PHOTO_CHUNK, 0);
    }

    static boolean getPhotoJsonMode(Context ctx, String baseUrl) {
        SharedPreferences p = sp(ctx);
        if (!p.getString(KEY_PHOTO_URL, "").equals(baseUrl == null ? "" : baseUrl)) {
            return false;
        }
        return p.getBoolean(KEY_PHOTO_JSON, false);
    }

    static void setPhotoTuning(Context ctx, String baseUrl, int chunkBytes, boolean jsonMode) {
        sp(ctx).edit()
                .putString(KEY_PHOTO_URL, baseUrl == null ? "" : baseUrl)
                .putInt(KEY_PHOTO_CHUNK, chunkBytes)
                .putBoolean(KEY_PHOTO_JSON, jsonMode)
                .commit();
    }

    static String deviceName() {
        String name = "";
        try {
            name = (Build.MANUFACTURER + " " + Build.MODEL).trim();
        } catch (Throwable ignored) {
        }
        if (name.length() == 0) {
            name = "android-phone";
        }
        if (name.length() > 80) {
            name = name.substring(0, 80);
        }
        return name;
    }
}
