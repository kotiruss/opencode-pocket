package com.opencode.pocket;

import android.content.Context;
import android.graphics.Typeface;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

/** Small UI helpers: colors, dp conversion, text/button factories. */
final class Ui {
    static final int COLOR_TEXT = 0xFF111111;
    static final int COLOR_MUTED = 0xFF555555;
    static final int COLOR_BLUE = 0xFF0645AD;
    static final int COLOR_USER_BG = 0xFFEEF3FF;
    static final int COLOR_TOOL_BG = 0xFFF5F5F5;
    static final int COLOR_WARN_BG = 0xFFFFF8E6;
    static final int COLOR_WARN_BORDER = 0xFFCC8800;
    static final int COLOR_ERR = 0xFFAA0000;
    static final int COLOR_WARN = 0xFFB36B00;
    static final int COLOR_OK = 0xFF006600;
    static final int COLOR_LINE = 0xFFDDDDDD;

    private Ui() {}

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
        b.setAllCaps(false);
        b.setMinHeight(0);
        b.setMinimumHeight(0);
        b.setPadding(dp(c, 8), dp(c, 6), dp(c, 8), dp(c, 6));
        return b;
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
