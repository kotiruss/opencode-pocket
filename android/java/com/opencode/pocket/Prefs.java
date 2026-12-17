package com.opencode.pocket;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Build;

final class Prefs {
    private static final String FILE = "pocket_prefs";
    private static final String KEY_BASE_URL = "base_url";
    private static final String KEY_TOKEN = "token";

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
