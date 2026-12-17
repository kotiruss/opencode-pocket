package com.opencode.pocket;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.res.ColorStateList;
import android.graphics.Typeface;
import android.text.InputType;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.widget.Button;
import android.widget.CompoundButton;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;

/** Small UI helpers: theme palette, dp conversion, text/button/input factories. */
final class Ui {
    static int COLOR_BG = 0xFFFFFFFF;
    static int COLOR_TEXT = 0xFF111111;
    static int COLOR_MUTED = 0xFF555555;
    static int COLOR_BLUE = 0xFF0645AD;
    static int COLOR_USER_BG = 0xFFEEF3FF;
    static int COLOR_TOOL_BG = 0xFFF5F5F5;
    static int COLOR_FORM_BG = 0xFFEEF3FF;
    static int COLOR_WARN_BG = 0xFFFFF8E6;
    static int COLOR_WARN_BORDER = 0xFFCC8800;
    static int COLOR_ERR = 0xFFAA0000;
    static int COLOR_WARN = 0xFFB36B00;
    static int COLOR_OK = 0xFF006600;
    static int COLOR_LINE = 0xFFDDDDDD;
    static int COLOR_BODY = 0xFF333333;
    static int COLOR_INPUT_BG = 0xFFF4F4F4;
    static int COLOR_BTN_BG = 0xFFE8E8E8;
    static int COLOR_ACTIVE_BG = 0xFFD2E3FF;

    private static boolean dark = false;

    private Ui() {}

    /** Applies the persisted light/dark palette to the static colour fields. */
    static void useTheme(Context c) {
        setDark(Prefs.isDark(c));
    }

    static boolean isDark() {
        return dark;
    }

    static void setDark(boolean value) {
        dark = value;
        if (dark) {
            COLOR_BG = 0xFF121212;
            COLOR_TEXT = 0xFFE8E8E8;
            COLOR_MUTED = 0xFFA8A8A8;
            COLOR_BLUE = 0xFF8AB4F8;
            COLOR_USER_BG = 0xFF1E2A3A;
            COLOR_TOOL_BG = 0xFF1F1F1F;
            COLOR_FORM_BG = 0xFF1B2430;
            COLOR_WARN_BG = 0xFF3A2E14;
            COLOR_WARN_BORDER = 0xFFD9A441;
            COLOR_ERR = 0xFFFF6B6B;
            COLOR_WARN = 0xFFFFB74D;
            COLOR_OK = 0xFF6BCB77;
            COLOR_LINE = 0xFF333333;
            COLOR_BODY = 0xFFCFCFCF;
            COLOR_INPUT_BG = 0xFF2A2A2A;
            COLOR_BTN_BG = 0xFF2D2D2D;
            COLOR_ACTIVE_BG = 0xFF203652;
        } else {
            COLOR_BG = 0xFFFFFFFF;
            COLOR_TEXT = 0xFF111111;
            COLOR_MUTED = 0xFF555555;
            COLOR_BLUE = 0xFF0645AD;
            COLOR_USER_BG = 0xFFEEF3FF;
            COLOR_TOOL_BG = 0xFFF5F5F5;
            COLOR_FORM_BG = 0xFFEEF3FF;
            COLOR_WARN_BG = 0xFFFFF8E6;
            COLOR_WARN_BORDER = 0xFFCC8800;
            COLOR_ERR = 0xFFAA0000;
            COLOR_WARN = 0xFFB36B00;
            COLOR_OK = 0xFF006600;
            COLOR_LINE = 0xFFDDDDDD;
            COLOR_BODY = 0xFF333333;
            COLOR_INPUT_BG = 0xFFF4F4F4;
            COLOR_BTN_BG = 0xFFE8E8E8;
            COLOR_ACTIVE_BG = 0xFFD2E3FF;
        }
    }

    /** Persists the opposite theme and recreates the activity with the new palette. */
    static void toggleTheme(Activity a) {
        boolean next = !Prefs.isDark(a);
        Prefs.setDark(a, next);
        setDark(next);
        a.recreate();
    }

    static void applyWindow(Activity a) {
        Window w = a.getWindow();
        if (w == null) {
            return;
        }
        w.setStatusBarColor(COLOR_BG);
        w.setNavigationBarColor(COLOR_BG);
        View decor = w.getDecorView();
        int flags = decor.getSystemUiVisibility();
        flags &= ~(View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);
        if (!dark) {
            flags |= View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
        }
        decor.setSystemUiVisibility(flags);
    }

    static int dp(Context c, float value) {
        return (int) (value * c.getResources().getDisplayMetrics().density + 0.5f);
    }

    static TextView text(Context c, CharSequence value, float sp, int color, boolean bold) {
        TextView tv = new TextView(c);
        tv.setText(value);
        tv.setTextSize(sp);
        tv.setTextColor(color);
        if (bold) {
            tv.setTypeface(Typeface.DEFAULT_BOLD);
        }
        return tv;
    }

    static Button button(Context c, String label) {
        Button b = new Button(c);
        b.setText(label);
        b.setTextSize(13);
        b.setTextColor(COLOR_TEXT);
        b.setBackgroundColor(COLOR_BTN_BG);
        b.setAllCaps(false);
        b.setMinWidth(0);
        b.setMinimumWidth(0);
        b.setMinHeight(0);
        b.setMinimumHeight(0);
        b.setPadding(dp(c, 9), dp(c, 7), dp(c, 9), dp(c, 7));
        return b;
    }

    static EditText edit(Context c, String hint, int inputType) {
        EditText e = new EditText(c);
        e.setHint(hint);
        e.setTextSize(15);
        e.setInputType(inputType);
        e.setTextColor(COLOR_TEXT);
        e.setHintTextColor(COLOR_MUTED);
        e.setBackgroundColor(COLOR_INPUT_BG);
        int p = dp(c, 6);
        e.setPadding(p, p, p, p);
        return e;
    }

    static void styleChoice(CompoundButton b) {
        b.setTextColor(COLOR_TEXT);
        b.setTextSize(13);
        b.setButtonTintList(ColorStateList.valueOf(COLOR_BLUE));
    }

    static AlertDialog.Builder dialogBuilder(Context c) {
        int theme = dark
                ? android.R.style.Theme_Material_Dialog_Alert
                : android.R.style.Theme_Material_Light_Dialog_Alert;
        return new AlertDialog.Builder(c, theme);
    }

    static LinearLayout.LayoutParams lp(int width, int height) {
        return new LinearLayout.LayoutParams(width, height);
    }

    static LinearLayout.LayoutParams lp(int width, int height, float weight) {
        return new LinearLayout.LayoutParams(width, height, weight);
    }

    static LinearLayout.LayoutParams matchWrap() {
        return new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
    }

    static LinearLayout.LayoutParams matchWrap(float weight) {
        return new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, weight);
    }

    static View divider(Context c) {
        View v = new View(c);
        v.setBackgroundColor(COLOR_LINE);
        v.setLayoutParams(new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, Math.max(1, dp(c, 1))));
        return v;
    }

    static void setMargins(LinearLayout.LayoutParams lp, int leftDp, int topDp, int rightDp, int bottomDp) {
        lp.setMargins(leftDp, topDp, rightDp, bottomDp);
    }
}
