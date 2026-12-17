package com.opencode.pocket;

import android.animation.ValueAnimator;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.DialogInterface;
import android.content.Intent;
import android.graphics.Color;
import android.os.Bundle;
import android.os.Handler;
import android.text.InputType;
import android.util.Log;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.animation.AccelerateDecelerateInterpolator;
import android.widget.BaseAdapter;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.util.ArrayList;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Session list: tap to open, long-press for pin/archive/rename/delete, archive view toggle. */
public class SessionsActivity extends Activity {
    private static final String TAG = "PocketSessions";
    private static final int REFRESH_MS = 15000;
    // Soft breathing highlight for active sessions: pulse between 25% and 100%
    // of Ui.COLOR_ACTIVE_BG mixed into the row background (one way takes 1.2 s).
    private static final float PULSE_MIN = 0.25f;
    private static final float PULSE_MAX = 1.0f;
    private static final float PULSE_STATIC = 0.75f;
    private static final long PULSE_MS = 1200L;
    // Failed update attempts (check/download/installer) are retried after a
    // 5 s countdown that can be cancelled by the user; retries never give up.
    private static final long UPDATE_RETRY_DELAY_MS = 5000L;
    private static final long UPDATE_RETRY_TICK_MS = 1000L;
    private static final int RETRY_NONE = 0;
    private static final int RETRY_CHECK = 1;
    private static final int RETRY_DOWNLOAD = 2;
    private static final int RETRY_INSTALL = 3;

    private final ExecutorService io = Executors.newSingleThreadExecutor();
    private final Handler ui = new Handler();
    private final ArrayList<SessionItem> items = new ArrayList<SessionItem>();
    private SessionAdapter adapter;
    private ListView listView;
    private ValueAnimator pulseAnimator;
    private float pulse = PULSE_STATIC;
    private boolean pulseStaticLogged = false;
    private TextView headingView;
    private TextView statusView;
    private Button newButton;
    private Button refreshButton;
    private Button themeButton;
    private Button archiveButton;
    private Button updateButton;
    private boolean resumed = false;
    private boolean loading = false;
    private boolean pendingReload = false;
    private boolean archiveView = false;
    private boolean busyCreate = false;
    private boolean hasLoadedOnce = false;
    private boolean builtDark = false;
    private boolean checkingUpdate = false;
    private boolean downloadingUpdate = false;
    private String promptedVersion = "";
    private AlertDialog downloadDialog;
    private ApiClient.CancelToken activeDownloadCancel;
    private int updateRetryStage = RETRY_NONE;
    private int updateRetryRemaining = 0;
    private int updateRetryAttempt = 0;
    private UpdateManager.Info updateRetryInfo;
    private File updateRetryApk;
    private String updateRetryError = "";
    private AlertDialog updateRetryDialog;

    private final Runnable autoRefresh = new Runnable() {
        public void run() {
            loadSessions(false);
        }
    };

    private final Runnable autoUpdateCheck = new Runnable() {
        public void run() {
            if (!resumed || isFinishing() || isDestroyed()) {
                return;
            }
            checkForUpdate(false);
        }
    };

    private final Runnable updateRetryTick = new Runnable() {
        public void run() {
            if (updateRetryStage == RETRY_NONE) {
                return;
            }
            if (isFinishing() || isDestroyed() || !resumed) {
                cancelUpdateRetries("inactive");
                return;
            }
            updateRetryRemaining--;
            if (updateRetryRemaining > 0) {
                refreshUpdateRetryUi();
                ui.postDelayed(updateRetryTick, UPDATE_RETRY_TICK_MS);
            } else {
                launchUpdateRetry();
            }
        }
    };

    static class SessionItem {
        String id = "";
        String title = "";
        String dirShort = "";
        String status = "";
        String updatedText = "";
        String usageShort = "";
        boolean active = false;
        boolean failed = false;
        boolean pinned = false;
        boolean archived = false;
    }

    private class SessionAdapter extends BaseAdapter {
        public int getCount() {
            return items.size();
        }

        public Object getItem(int position) {
            return items.get(position);
        }

        public long getItemId(int position) {
            return position;
        }

        public View getView(int position, View convertView, ViewGroup parent) {
            LinearLayout row;
            TextView title;
            TextView meta;
            if (convertView instanceof LinearLayout && ((LinearLayout) convertView).getChildCount() == 2) {
                row = (LinearLayout) convertView;
                title = (TextView) row.getChildAt(0);
                meta = (TextView) row.getChildAt(1);
            } else {
                row = new LinearLayout(SessionsActivity.this);
                row.setOrientation(LinearLayout.VERTICAL);
                int pad = Ui.dp(SessionsActivity.this, 8);
                row.setPadding(pad, pad, pad, pad);
                title = Ui.text(SessionsActivity.this, "", 16, Ui.COLOR_TEXT, true);
                meta = Ui.text(SessionsActivity.this, "", 12, Ui.COLOR_MUTED, false);
                row.addView(title, Ui.matchWrap());
                row.addView(meta, Ui.matchWrap());
            }
            SessionItem s = items.get(position);
            row.setTag(Boolean.valueOf(s.active));
            row.setBackgroundColor(s.active ? activeRowColor(pulse) : Ui.COLOR_BG);
            title.setText((s.pinned ? "★ " : "") + s.title);
            title.setTextColor(s.active ? Ui.COLOR_BLUE : Ui.COLOR_TEXT);
            StringBuilder sb = new StringBuilder();
            if (s.status.length() > 0) {
                sb.append("[").append(s.status).append("] ");
            }
            if (s.dirShort.length() > 0) {
                sb.append(s.dirShort);
            }
            if (s.updatedText.length() > 0) {
                if (sb.length() > 0) {
                    sb.append(" · ");
                }
                sb.append(s.updatedText);
            }
            if (s.usageShort.length() > 0) {
                if (sb.length() > 0) {
                    sb.append(" · ");
                }
                sb.append(s.usageShort);
            }
            meta.setText(sb.toString());
            meta.setTextColor(s.failed ? Ui.COLOR_ERR : Ui.COLOR_MUTED);
            return row;
        }
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        if (Prefs.getToken(this).length() == 0 || Prefs.getBaseUrl(this).length() == 0) {
            startActivity(new Intent(this, PairActivity.class));
            finish();
            return;
        }
        Ui.useTheme(this);
        Ui.applyWindow(this);
        builtDark = Prefs.isDark(this);
        if (savedInstanceState != null) {
            archiveView = savedInstanceState.getBoolean("archive_view", false);
        }
        buildUi();
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        outState.putBoolean("archive_view", archiveView);
    }

    private void buildUi() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(Ui.COLOR_BG);
        int pad = Ui.dp(this, 8);
        root.setPadding(pad, pad, pad, pad);

        LinearLayout header = new LinearLayout(this);
        header.setOrientation(LinearLayout.HORIZONTAL);
        header.setGravity(Gravity.CENTER_VERTICAL);
        headingView = Ui.text(this, "Сессии OpenCode", 19, Ui.COLOR_TEXT, true);
        header.addView(headingView, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        archiveButton = Ui.button(this, "Архив");
        archiveButton.setTextSize(11);
        LinearLayout.LayoutParams archiveLp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        Ui.setMargins(archiveLp, 0, 0, Ui.dp(this, 3), 0);
        header.addView(archiveButton, archiveLp);
        updateButton = Ui.button(this, "Обновить APK");
        updateButton.setTextSize(11);
        LinearLayout.LayoutParams updateLp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        Ui.setMargins(updateLp, 0, 0, Ui.dp(this, 3), 0);
        header.addView(updateButton, updateLp);
        root.addView(header, Ui.matchWrap());

        LinearLayout buttons = new LinearLayout(this);
        buttons.setOrientation(LinearLayout.HORIZONTAL);
        newButton = Ui.button(this, "Новая");
        refreshButton = Ui.button(this, "Обновить");
        themeButton = Ui.button(this, Prefs.isDark(this) ? "Светлая" : "Тёмная");
        Button logoutButton = Ui.button(this, "Выход");
        newButton.setTextSize(12);
        refreshButton.setTextSize(12);
        themeButton.setTextSize(12);
        logoutButton.setTextSize(12);
        buttons.addView(newButton, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        buttons.addView(refreshButton, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        buttons.addView(themeButton, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        buttons.addView(logoutButton, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        LinearLayout.LayoutParams buttonsLp = Ui.matchWrap();
        Ui.setMargins(buttonsLp, 0, Ui.dp(this, 4), 0, Ui.dp(this, 4));
        root.addView(buttons, buttonsLp);

        statusView = Ui.text(this, "Загрузка…", 12, Ui.COLOR_MUTED, false);
        root.addView(statusView, Ui.matchWrap());

        listView = new ListView(this);
        listView.setBackgroundColor(Ui.COLOR_BG);
        listView.setCacheColorHint(Ui.COLOR_BG);
        adapter = new SessionAdapter();
        listView.setAdapter(adapter);
        listView.setOnItemClickListener(new android.widget.AdapterView.OnItemClickListener() {
            public void onItemClick(android.widget.AdapterView<?> parent, View view, int position, long id) {
                if (position < 0 || position >= items.size()) {
                    return;
                }
                openSession(items.get(position));
            }
        });
        listView.setOnItemLongClickListener(new android.widget.AdapterView.OnItemLongClickListener() {
            public boolean onItemLongClick(android.widget.AdapterView<?> parent, View view, int position, long id) {
                if (position < 0 || position >= items.size()) {
                    return true;
                }
                showSessionActions(items.get(position));
                return true;
            }
        });
        root.addView(listView, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        newButton.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                pickProject();
            }
        });
        refreshButton.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                reloadSessions(true);
            }
        });
        themeButton.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                Ui.toggleTheme(SessionsActivity.this);
            }
        });
        logoutButton.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                confirmLogout();
            }
        });
        updateButton.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                checkForUpdate(true);
            }
        });
        archiveButton.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                archiveView = !archiveView;
                applyArchiveUi();
                items.clear();
                adapter.notifyDataSetChanged();
                updatePulseAnimation();
                reloadSessions(true);
            }
        });

        applyArchiveUi();
        setContentView(root);
    }

    private void applyArchiveUi() {
        if (archiveButton != null) {
            archiveButton.setText(archiveView ? "К сессиям" : "Архив");
        }
        if (headingView != null) {
            headingView.setText(archiveView ? "Архив" : "Сессии OpenCode");
        }
        if (newButton != null) {
            newButton.setVisibility(archiveView ? View.GONE : View.VISIBLE);
        }
    }

    private void openSession(SessionItem item) {
        Intent intent = new Intent(SessionsActivity.this, SessionActivity.class);
        intent.putExtra("sid", item.id);
        intent.putExtra("title", item.title);
        startActivity(intent);
    }

    // ------------------------------------------------------ session management
    private void showSessionActions(final SessionItem item) {
        final ArrayList<String> labels = new ArrayList<String>();
        final ArrayList<String> actions = new ArrayList<String>();
        labels.add("Открыть");
        actions.add("open");
        if (!archiveView) {
            if (item.pinned) {
                labels.add("Открепить");
                actions.add("unpin");
            } else {
                labels.add("Закрепить сверху");
                actions.add("pin");
            }
        }
        if (archiveView || item.archived) {
            labels.add("Вернуть из архива");
            actions.add("restore");
        } else {
            labels.add("В архив");
            actions.add("archive");
        }
        labels.add("Переименовать");
        actions.add("rename");
        labels.add("Скопировать ID");
        actions.add("copy_id");
        labels.add("Удалить");
        actions.add("delete");
        final String[] labelArr = labels.toArray(new String[0]);
        Ui.dialogBuilder(this)
                .setTitle(item.title)
                .setItems(labelArr, new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface dialog, int which) {
                        String action = actions.get(which);
                        String sidPath = "/api/m/session/" + ApiClient.urlEncode(item.id);
                        if ("open".equals(action)) {
                            openSession(item);
                        } else if ("pin".equals(action)) {
                            runSessionAction("POST", sidPath + "/pin", new JSONObject(), "Закреплено сверху");
                        } else if ("unpin".equals(action)) {
                            runSessionAction("POST", sidPath + "/unpin", new JSONObject(), "Откреплено");
                        } else if ("archive".equals(action)) {
                            runSessionAction("POST", sidPath + "/archive", new JSONObject(), "Сессия перемещена в архив");
                        } else if ("restore".equals(action)) {
                            runSessionAction("POST", sidPath + "/restore", new JSONObject(), "Сессия возвращена из архива");
                        } else if ("rename".equals(action)) {
                            showRenameDialog(item);
                        } else if ("copy_id".equals(action)) {
                            copySessionId(item);
                        } else if ("delete".equals(action)) {
                            confirmDeleteSession(item);
                        }
                    }
                })
                .setNegativeButton("Отмена", null)
                .show();
    }

    private void copySessionId(SessionItem item) {
        try {
            ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
            if (cm != null) {
                cm.setPrimaryClip(ClipData.newPlainText("session id", item.id));
                Toast.makeText(this, "ID скопирован: " + item.id, Toast.LENGTH_SHORT).show();
            }
        } catch (Throwable e) {
            Toast.makeText(this, "Не удалось скопировать ID", Toast.LENGTH_SHORT).show();
        }
    }

    private void showRenameDialog(final SessionItem item) {
        final EditText input = Ui.edit(this, "Название сессии", InputType.TYPE_CLASS_TEXT);
        input.setSingleLine(true);
        input.setText(item.title);
        input.setSelection(input.getText().length());
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        int side = Ui.dp(this, 20);
        box.setPadding(side, Ui.dp(this, 8), side, 0);
        box.addView(input, Ui.matchWrap());
        Ui.dialogBuilder(this)
                .setTitle("Переименовать сессию")
                .setView(box)
                .setPositiveButton("Сохранить", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface dialog, int which) {
                        String title = input.getText().toString().trim();
                        if (title.length() == 0) {
                            Toast.makeText(SessionsActivity.this, "Название не может быть пустым", Toast.LENGTH_SHORT).show();
                            return;
                        }
                        JSONObject body = new JSONObject();
                        try {
                            body.put("title", title);
                        } catch (Throwable ignored) {
                        }
                        runSessionAction("POST", "/api/m/session/" + ApiClient.urlEncode(item.id) + "/rename",
                                body, "Сессия переименована");
                    }
                })
                .setNegativeButton("Отмена", null)
                .show();
    }

    private void confirmDeleteSession(final SessionItem item) {
        Ui.dialogBuilder(this)
                .setTitle("Удалить сессию?")
                .setMessage("Сессия «" + item.title + "» и её дочерние сессии будут удалены без возможности восстановления.")
                .setPositiveButton("Удалить", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface dialog, int which) {
                        runSessionAction("DELETE", "/api/m/session/" + ApiClient.urlEncode(item.id),
                                null, "Сессия удалена");
                    }
                })
                .setNegativeButton("Отмена", null)
                .show();
    }

    private void runSessionAction(final String method, final String path, final JSONObject body,
                                  final String okMessage) {
        ui.removeCallbacks(autoRefresh);
        statusView.setTextColor(Ui.COLOR_MUTED);
        statusView.setText("Выполняется…");
        final String base = Prefs.getBaseUrl(this);
        final String token = Prefs.getToken(this);
        io.execute(new Runnable() {
            public void run() {
                try {
                    ApiClient.request(method, base, token, path, body);
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (isFinishing() || isDestroyed()) {
                                return;
                            }
                            Toast.makeText(SessionsActivity.this, okMessage, Toast.LENGTH_SHORT).show();
                            reloadSessions(false);
                        }
                    });
                } catch (final ApiException e) {
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (isFinishing() || isDestroyed()) {
                                return;
                            }
                            if (e.status == 401) {
                                handleUnauthorized();
                                return;
                            }
                            String message = e.getMessage() == null ? "неизвестная ошибка" : e.getMessage();
                            statusView.setTextColor(Ui.COLOR_ERR);
                            statusView.setText("Ошибка: " + message);
                            Toast.makeText(SessionsActivity.this, "Ошибка: " + message, Toast.LENGTH_LONG).show();
                            scheduleRefresh();
                        }
                    });
                }
            }
        });
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (builtDark != Prefs.isDark(this) || Ui.isDark() != Prefs.isDark(this)) {
            Ui.useTheme(this);
            recreate();
            return;
        }
        resumed = true;
        handlePendingInstall();
        updatePulseAnimation();
        reloadSessions(items.isEmpty());
        maybeAutoCheckUpdate();
    }

    @Override
    protected void onPause() {
        super.onPause();
        resumed = false;
        if (updateRetryStage != RETRY_NONE) {
            cancelUpdateRetries("paused");
        }
        updatePulseAnimation();
        ui.removeCallbacks(autoRefresh);
        ui.removeCallbacks(autoUpdateCheck);
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        ui.removeCallbacks(updateRetryTick);
        dismissUpdateRetryDialog();
        updateRetryStage = RETRY_NONE;
        updateRetryInfo = null;
        updateRetryApk = null;
        if (pulseAnimator != null) {
            pulseAnimator.cancel();
            pulseAnimator = null;
        }
        ui.removeCallbacksAndMessages(null);
        ApiClient.CancelToken token = activeDownloadCancel;
        activeDownloadCancel = null;
        if (token != null) {
            token.cancel("Скачивание отменено.");
        }
        if (downloadDialog != null) {
            try {
                downloadDialog.dismiss();
            } catch (Throwable ignored) {
            }
            downloadDialog = null;
        }
        io.shutdownNow();
    }

    private void scheduleRefresh() {
        scheduleRefresh(REFRESH_MS);
    }

    private void scheduleRefresh(long delayMs) {
        if (!resumed) {
            return;
        }
        ui.removeCallbacks(autoRefresh);
        ui.postDelayed(autoRefresh, delayMs);
    }

    // ------------------------------------------------- active row highlight
    private int activeCount() {
        int count = 0;
        for (int i = 0; i < items.size(); i++) {
            if (items.get(i).active) {
                count++;
            }
        }
        return count;
    }

    private boolean animationsEnabled() {
        try {
            return ValueAnimator.areAnimatorsEnabled();
        } catch (Throwable t) {
            return true;
        }
    }

    /**
     * Runs one shared animator only while the list is visible and has active
     * sessions; when animations are turned off in system settings (accessibility
     * or battery saver) active rows keep a static highlight instead.
     */
    private void updatePulseAnimation() {
        int active = activeCount();
        boolean canRun = resumed && !isFinishing() && !isDestroyed() && active > 0;
        boolean animate = canRun && animationsEnabled();
        if (animate) {
            pulseStaticLogged = false;
            if (pulseAnimator == null) {
                Log.i(TAG, "active highlight pulse started (active=" + active + ", duration=" + PULSE_MS + "ms)");
                pulseAnimator = ValueAnimator.ofFloat(PULSE_MIN, PULSE_MAX);
                pulseAnimator.setDuration(PULSE_MS);
                pulseAnimator.setRepeatCount(ValueAnimator.INFINITE);
                pulseAnimator.setRepeatMode(ValueAnimator.REVERSE);
                pulseAnimator.setInterpolator(new AccelerateDecelerateInterpolator());
                pulseAnimator.addUpdateListener(new ValueAnimator.AnimatorUpdateListener() {
                    public void onAnimationUpdate(ValueAnimator animation) {
                        pulse = (Float) animation.getAnimatedValue();
                        applyPulseToRows();
                    }
                });
                pulseAnimator.start();
            }
            return;
        }
        if (pulseAnimator != null) {
            pulseAnimator.cancel();
            pulseAnimator = null;
            pulse = PULSE_STATIC;
            applyPulseToRows();
            Log.i(TAG, "active highlight pulse stopped (active=" + active + ", resumed=" + resumed + ")");
        } else if (pulse != PULSE_STATIC) {
            pulse = PULSE_STATIC;
            applyPulseToRows();
        }
        if (canRun && !animationsEnabled()) {
            if (!pulseStaticLogged) {
                pulseStaticLogged = true;
                Log.i(TAG, "active highlight static: animations disabled (active=" + active + ")");
            }
        } else {
            pulseStaticLogged = false;
        }
    }

    private void applyPulseToRows() {
        if (listView == null) {
            return;
        }
        int color = activeRowColor(pulse);
        int count = listView.getChildCount();
        for (int i = 0; i < count; i++) {
            View child = listView.getChildAt(i);
            if (child != null && Boolean.TRUE.equals(child.getTag())) {
                child.setBackgroundColor(color);
            }
        }
    }

    private static int activeRowColor(float value) {
        float t = Math.max(0f, Math.min(1f, value));
        int from = Ui.COLOR_BG;
        int to = Ui.COLOR_ACTIVE_BG;
        int a = (int) (Color.alpha(from) + (Color.alpha(to) - Color.alpha(from)) * t + 0.5f);
        int r = (int) (Color.red(from) + (Color.red(to) - Color.red(from)) * t + 0.5f);
        int g = (int) (Color.green(from) + (Color.green(to) - Color.green(from)) * t + 0.5f);
        int b = (int) (Color.blue(from) + (Color.blue(to) - Color.blue(from)) * t + 0.5f);
        return Color.argb(a, r, g, b);
    }

    private static boolean isTransient(int status) {
        return status == 0 || status == 502 || status == 503 || status == 504;
    }

    private void handleUnauthorized() {
        Prefs.clearToken(this);
        Toast.makeText(this, "Сессия истекла. Подключите телефон заново.", Toast.LENGTH_LONG).show();
        startActivity(new Intent(this, PairActivity.class));
        finish();
    }

    private void confirmLogout() {
        Ui.dialogBuilder(this)
                .setTitle("Выход")
                .setMessage("Завершить сеанс на этом устройстве? Понадобится новый код из pocket pair.")
                .setPositiveButton("Выйти", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface dialog, int which) {
                        Prefs.clearToken(SessionsActivity.this);
                        startActivity(new Intent(SessionsActivity.this, PairActivity.class));
                        finish();
                    }
                })
                .setNegativeButton("Отмена", null)
                .show();
    }

    private static ArrayList<SessionItem> parseSessions(JSONObject res) {
        ArrayList<SessionItem> list = new ArrayList<SessionItem>();
        JSONArray arr = res.optJSONArray("sessions");
        if (arr == null) {
            return list;
        }
        for (int i = 0; i < arr.length(); i++) {
            JSONObject o = arr.optJSONObject(i);
            if (o == null) {
                continue;
            }
            SessionItem s = new SessionItem();
            s.id = o.optString("id", "");
            s.title = o.optString("title", "(без названия)");
            s.dirShort = o.optString("dir_short", "");
            s.status = o.optString("status", "");
            s.updatedText = o.optString("updated_text", "");
            s.usageShort = o.optString("usage_short", "");
            s.active = o.optBoolean("active", false);
            s.failed = "ошибка".equals(s.status);
            s.pinned = o.optBoolean("pinned", false);
            s.archived = o.optBoolean("archived", false);
            if (s.id.length() > 0) {
                list.add(s);
            }
        }
        return list;
    }

    private void reloadSessions(boolean showLoading) {
        if (loading) {
            pendingReload = true;
            if (showLoading) {
                statusView.setTextColor(Ui.COLOR_MUTED);
                statusView.setText("Загрузка…");
            }
            return;
        }
        loadSessions(showLoading);
    }

    private void updateStatusText(int activeCount) {
        String msg;
        if (archiveView) {
            msg = items.isEmpty() ? "Архив пуст" : "В архиве: " + items.size();
        } else {
            msg = "Сессий: " + items.size();
            if (activeCount > 0) {
                msg += " · выполняется: " + activeCount;
            }
        }
        statusView.setTextColor(Ui.COLOR_MUTED);
        statusView.setText(msg);
    }

    private void loadSessions(boolean showLoading) {
        if (loading) {
            return;
        }
        loading = true;
        final boolean wantArchive = archiveView;
        final String path = wantArchive ? "/api/m/sessions?archived=1" : "/api/m/sessions";
        if (showLoading) {
            statusView.setTextColor(Ui.COLOR_MUTED);
            statusView.setText("Загрузка…");
            refreshButton.setEnabled(false);
        }
        final String base = Prefs.getBaseUrl(this);
        final String token = Prefs.getToken(this);
        io.execute(new Runnable() {
            public void run() {
                try {
                    final JSONObject res = ApiClient.get(base, token, path);
                    final ArrayList<SessionItem> parsed = parseSessions(res);
                    final int activeCount = res.optInt("active", 0);
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (isFinishing() || isDestroyed()) {
                                return;
                            }
                            loading = false;
                            refreshButton.setEnabled(true);
                            if (wantArchive != archiveView || pendingReload) {
                                pendingReload = false;
                                loadSessions(false);
                                return;
                            }
                            hasLoadedOnce = true;
                            items.clear();
                            items.addAll(parsed);
                            adapter.notifyDataSetChanged();
                            updateStatusText(activeCount);
                            updatePulseAnimation();
                            scheduleRefresh();
                        }
                    });
                } catch (final ApiException e) {
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (isFinishing() || isDestroyed()) {
                                return;
                            }
                            loading = false;
                            refreshButton.setEnabled(true);
                            if (e.status != 401 && (wantArchive != archiveView || pendingReload)) {
                                pendingReload = false;
                                loadSessions(false);
                                return;
                            }
                            pendingReload = false;
                            if (e.status == 401) {
                                handleUnauthorized();
                                return;
                            }
                            if (hasLoadedOnce && isTransient(e.status)) {
                                // Не пугаем красной ошибкой из-за короткого сбоя сети/туннеля:
                                // список остаётся на экране, повторим запрос через несколько секунд.
                                statusView.setTextColor(Ui.COLOR_WARN);
                                statusView.setText("Нет связи. Повторяю…");
                                scheduleRefresh(5000);
                            } else {
                                statusView.setTextColor(Ui.COLOR_ERR);
                                statusView.setText("Ошибка: " + e.getMessage());
                                scheduleRefresh();
                            }
                        }
                    });
                }
            }
        });
    }

    private void pickProject() {
        if (busyCreate) {
            return;
        }
        busyCreate = true;
        newButton.setEnabled(false);
        statusView.setTextColor(Ui.COLOR_MUTED);
        statusView.setText("Загрузка списка папок…");
        final String base = Prefs.getBaseUrl(this);
        final String token = Prefs.getToken(this);
        io.execute(new Runnable() {
            public void run() {
                try {
                    final JSONObject res = ApiClient.get(base, token, "/api/m/projects");
                    final JSONArray arr = res.optJSONArray("directories");
                    final String[] dirs;
                    if (arr == null) {
                        dirs = new String[0];
                    } else {
                        String[] tmp = new String[arr.length()];
                        int n = 0;
                        for (int i = 0; i < arr.length(); i++) {
                            String d = arr.optString(i, "");
                            if (d.length() > 0) {
                                tmp[n++] = d;
                            }
                        }
                        dirs = new String[n];
                        System.arraycopy(tmp, 0, dirs, 0, n);
                    }
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (isFinishing()) {
                                return;
                            }
                            busyCreate = false;
                            newButton.setEnabled(true);
                            if (dirs.length == 0) {
                                statusView.setTextColor(Ui.COLOR_MUTED);
                                statusView.setText("Проекты не найдены.");
                                return;
                            }
                            statusView.setTextColor(Ui.COLOR_MUTED);
                            statusView.setText("Выберите папку для новой сессии");
                            Ui.dialogBuilder(SessionsActivity.this)
                                    .setTitle("Новая сессия: папка")
                                    .setItems(dirs, new DialogInterface.OnClickListener() {
                                        public void onClick(DialogInterface dialog, int which) {
                                            createSession(dirs[which]);
                                        }
                                    })
                                    .setNegativeButton("Отмена", null)
                                    .show();
                        }
                    });
                } catch (final ApiException e) {
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (isFinishing()) {
                                return;
                            }
                            busyCreate = false;
                            newButton.setEnabled(true);
                            if (e.status == 401) {
                                handleUnauthorized();
                                return;
                            }
                            statusView.setTextColor(Ui.COLOR_ERR);
                            statusView.setText("Ошибка: " + e.getMessage());
                        }
                    });
                }
            }
        });
    }

    private void createSession(final String directory) {
        busyCreate = true;
        newButton.setEnabled(false);
        statusView.setTextColor(Ui.COLOR_MUTED);
        statusView.setText("Создание сессии…");
        final String base = Prefs.getBaseUrl(this);
        final String token = Prefs.getToken(this);
        io.execute(new Runnable() {
            public void run() {
                try {
                    JSONObject body = new JSONObject();
                    try {
                        body.put("directory", directory);
                    } catch (Throwable ignored) {
                    }
                    final JSONObject res = ApiClient.post(base, token, "/api/m/sessions", body);
                    final String newId = res.optString("id", "");
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (isFinishing()) {
                                return;
                            }
                            busyCreate = false;
                            newButton.setEnabled(true);
                            if (newId.length() == 0) {
                                statusView.setTextColor(Ui.COLOR_ERR);
                                statusView.setText("Ошибка: сервер не вернул id сессии.");
                                return;
                            }
                            statusView.setTextColor(Ui.COLOR_MUTED);
                            statusView.setText("");
                            Intent intent = new Intent(SessionsActivity.this, SessionActivity.class);
                            intent.putExtra("sid", newId);
                            intent.putExtra("title", "Новая сессия");
                            startActivity(intent);
                        }
                    });
                } catch (final ApiException e) {
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (isFinishing()) {
                                return;
                            }
                            busyCreate = false;
                            newButton.setEnabled(true);
                            if (e.status == 401) {
                                handleUnauthorized();
                                return;
                            }
                            statusView.setTextColor(Ui.COLOR_ERR);
                            statusView.setText("Ошибка: " + e.getMessage());
                        }
                    });
                }
            }
        });
    }

    // -------------------------------------------------------- in-app APK update
    private void maybeAutoCheckUpdate() {
        long now = System.currentTimeMillis();
        long last = Prefs.getLastUpdateCheck(this);
        if (last > 0 && now >= last && now - last < UpdateManager.AUTO_CHECK_INTERVAL_MS) {
            return;
        }
        ui.removeCallbacks(autoUpdateCheck);
        ui.postDelayed(autoUpdateCheck, 1200);
    }

    private static String updateErrorMessage(ApiException e) {
        if (e != null && e.status == 404) {
            return "сервер Pocket не поддерживает обновление (нужен Pocket 0.5.2 или новее).";
        }
        return e == null || e.getMessage() == null ? "неизвестная ошибка" : e.getMessage();
    }

    private void checkForUpdate(final boolean manual) {
        if (updateRetryStage != RETRY_NONE) {
            if (manual) {
                Toast.makeText(this, "Повторная попытка через " + updateRetryRemaining + " с…", Toast.LENGTH_SHORT).show();
            }
            return;
        }
        if (checkingUpdate) {
            if (manual) {
                Toast.makeText(this, "Проверка обновлений уже идёт…", Toast.LENGTH_SHORT).show();
            }
            return;
        }
        if (downloadingUpdate) {
            if (manual) {
                Toast.makeText(this, "Обновление уже скачивается…", Toast.LENGTH_SHORT).show();
            }
            return;
        }
        checkingUpdate = true;
        if (manual) {
            updateButton.setEnabled(false);
            updateButton.setText("Проверка…");
            statusView.setTextColor(Ui.COLOR_MUTED);
            statusView.setText("Проверка обновлений…");
        }
        final Context app = getApplicationContext();
        final String base = Prefs.getBaseUrl(app);
        final String token = Prefs.getToken(app);
        io.execute(new Runnable() {
            public void run() {
                try {
                    final JSONObject res = ApiClient.get(base, token, UpdateManager.CHECK_PATH);
                    final UpdateManager.Info info = UpdateManager.parseInfo(res);
                    Prefs.setLastUpdateCheck(app, System.currentTimeMillis());
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (isFinishing() || isDestroyed()) {
                                return;
                            }
                            checkingUpdate = false;
                            if (manual) {
                                updateButton.setEnabled(true);
                                updateButton.setText("Обновить APK");
                            }
                            if (updateRetryAttempt > 0) {
                                Log.i(TAG, "update retry succeeded (stage=check, attempts=" + updateRetryAttempt + ")");
                            }
                            updateRetryAttempt = 0;
                            if (UpdateManager.isNewer(SessionsActivity.this, info)) {
                                if (manual || !info.version.equals(promptedVersion)) {
                                    promptedVersion = info.version;
                                    showUpdateDialog(info);
                                }
                            } else if (manual) {
                                String current = UpdateManager.installedVersionName(SessionsActivity.this);
                                statusView.setTextColor(Ui.COLOR_MUTED);
                                statusView.setText("Установлена последняя версия: " + current);
                                Toast.makeText(SessionsActivity.this, "Установлена последняя версия: " + current, Toast.LENGTH_SHORT).show();
                            }
                        }
                    });
                } catch (final ApiException e) {
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (isFinishing() || isDestroyed()) {
                                return;
                            }
                            checkingUpdate = false;
                            if (!manual) {
                                return;
                            }
                            updateButton.setEnabled(true);
                            updateButton.setText("Обновить APK");
                            if (e.status == 401) {
                                handleUnauthorized();
                                return;
                            }
                            String message = updateErrorMessage(e);
                            scheduleUpdateRetry(RETRY_CHECK, null, null,
                                    "Не удалось проверить обновления: " + message);
                        }
                    });
                } catch (final Throwable e) {
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (isFinishing() || isDestroyed()) {
                                return;
                            }
                            checkingUpdate = false;
                            if (!manual) {
                                return;
                            }
                            updateButton.setEnabled(true);
                            updateButton.setText("Обновить APK");
                            String message = "ошибка " + e.getClass().getSimpleName();
                            scheduleUpdateRetry(RETRY_CHECK, null, null,
                                    "Не удалось проверить обновления: " + message);
                        }
                    });
                }
            }
        });
    }

    private void showUpdateDialog(final UpdateManager.Info info) {
        String current = UpdateManager.installedVersionName(this);
        String message = "Доступна версия " + info.version + " (у вас " + current + ").\n\n"
                + "APK будет скачан через сервер Pocket из GitHub Releases и проверен. "
                + "Вход и данные приложения сохранятся.";
        Ui.dialogBuilder(this)
                .setTitle("Обновление приложения")
                .setMessage(message)
                .setPositiveButton("Обновить", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface dialog, int which) {
                        startUpdate(info);
                    }
                })
                .setNegativeButton("Позже", null)
                .show();
    }

    private void startUpdate(final UpdateManager.Info info) {
        if (downloadingUpdate) {
            return;
        }
        downloadingUpdate = true;
        updateButton.setEnabled(false);
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        int side = Ui.dp(this, 20);
        box.setPadding(side, Ui.dp(this, 8), side, 0);
        final TextView message = Ui.text(this, "Скачивание обновления " + info.version + "…", 14, Ui.COLOR_TEXT, false);
        box.addView(message, Ui.matchWrap());
        final ProgressBar bar = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        bar.setMax(100);
        bar.setIndeterminate(true);
        LinearLayout.LayoutParams barLp = Ui.matchWrap();
        Ui.setMargins(barLp, 0, Ui.dp(this, 8), 0, 0);
        box.addView(bar, barLp);
        final ApiClient.CancelToken cancel = new ApiClient.CancelToken();
        activeDownloadCancel = cancel;
        final AlertDialog dialog = Ui.dialogBuilder(this)
                .setTitle("Обновление приложения")
                .setView(box)
                .setCancelable(false)
                .setNegativeButton("Отмена", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface d, int which) {
                        cancelDownload(cancel, message);
                    }
                })
                .create();
        downloadDialog = dialog;
        dialog.show();
        final Context app = getApplicationContext();
        final String base = Prefs.getBaseUrl(app);
        final String token = Prefs.getToken(app);
        io.execute(new Runnable() {
            public void run() {
                try {
                    final File apk = UpdateManager.download(app, base, token, info, new ApiClient.DownloadProgress() {
                        public void onProgress(final long read, final long total) {
                            runOnUiThread(new Runnable() {
                                public void run() {
                                    if (cancel.isCancelled() || isFinishing() || isDestroyed() || !dialog.isShowing()) {
                                        return;
                                    }
                                    if (total > 0) {
                                        int pct = (int) Math.min(100L, read * 100L / total);
                                        bar.setIndeterminate(false);
                                        bar.setProgress(pct);
                                        message.setText("Скачивание обновления " + info.version + "… " + pct + "%");
                                    } else {
                                        message.setText("Скачивание обновления " + info.version + "… " + (read / 1024) + " КБ");
                                    }
                                }
                            });
                        }
                    }, cancel);
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (activeDownloadCancel == cancel) {
                                activeDownloadCancel = null;
                            }
                            if (cancel.isCancelled()) {
                                handleDownloadCancelled(dialog, info);
                                return;
                            }
                            downloadingUpdate = false;
                            dismissDownloadDialog(dialog);
                            if (isFinishing() || isDestroyed()) {
                                return;
                            }
                            updateButton.setEnabled(true);
                            if (updateRetryAttempt > 0) {
                                Log.i(TAG, "update retry succeeded (stage=download, attempts=" + updateRetryAttempt + ")");
                            }
                            updateRetryAttempt = 0;
                            installDownloaded(apk);
                        }
                    });
                } catch (final ApiException e) {
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (activeDownloadCancel == cancel) {
                                activeDownloadCancel = null;
                            }
                            if (cancel.isCancelled()) {
                                handleDownloadCancelled(dialog, info);
                                return;
                            }
                            downloadingUpdate = false;
                            dismissDownloadDialog(dialog);
                            if (isFinishing() || isDestroyed()) {
                                return;
                            }
                            updateButton.setEnabled(true);
                            if (e.status == 401) {
                                handleUnauthorized();
                                return;
                            }
                            scheduleUpdateRetry(RETRY_DOWNLOAD, info, null,
                                    "Не удалось скачать обновление: " + updateErrorMessage(e));
                        }
                    });
                } catch (final Throwable e) {
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (activeDownloadCancel == cancel) {
                                activeDownloadCancel = null;
                            }
                            if (cancel.isCancelled()) {
                                handleDownloadCancelled(dialog, info);
                                return;
                            }
                            downloadingUpdate = false;
                            dismissDownloadDialog(dialog);
                            if (isFinishing() || isDestroyed()) {
                                return;
                            }
                            updateButton.setEnabled(true);
                            String detail = e.getMessage() == null ? e.getClass().getSimpleName() : e.getMessage();
                            scheduleUpdateRetry(RETRY_DOWNLOAD, info, null,
                                    "Не удалось скачать обновление: " + detail);
                        }
                    });
                }
            }
        });
    }

    private void cancelDownload(ApiClient.CancelToken cancel, TextView message) {
        if (cancel == null || cancel.isCancelled()) {
            return;
        }
        Log.i(TAG, "update download cancel requested");
        cancel.cancel("Скачивание отменено.");
        if (message != null) {
            try {
                message.setText("Отмена скачивания…");
            } catch (Throwable ignored) {
            }
        }
    }

    private void handleDownloadCancelled(AlertDialog dialog, UpdateManager.Info info) {
        downloadingUpdate = false;
        dismissDownloadDialog(dialog);
        Log.i(TAG, "update download cancelled by user version=" + (info == null ? "" : info.version));
        if (isFinishing() || isDestroyed()) {
            return;
        }
        updateButton.setEnabled(true);
        updateButton.setText("Обновить APK");
        statusView.setTextColor(Ui.COLOR_MUTED);
        statusView.setText("Скачивание обновления отменено");
    }

    private void dismissDownloadDialog(AlertDialog dialog) {
        try {
            if (dialog != null && dialog.isShowing()) {
                dialog.dismiss();
            }
        } catch (Throwable ignored) {
        }
        if (downloadDialog == dialog) {
            downloadDialog = null;
        }
    }

    private void installDownloaded(File apk) {
        if (!UpdateManager.canInstallPackages(this)) {
            Prefs.setPendingApk(this, apk.getAbsolutePath());
            Toast.makeText(this, "Разрешите установку приложений из этого приложения и вернитесь — обновление установится автоматически.", Toast.LENGTH_LONG).show();
            UpdateManager.openInstallPermissionSettings(this);
            return;
        }
        try {
            UpdateManager.startInstaller(this, apk);
            Prefs.setPendingApk(this, "");
            if (updateRetryAttempt > 0) {
                Log.i(TAG, "update retry succeeded (stage=install, attempts=" + updateRetryAttempt + ")");
            }
            updateRetryAttempt = 0;
            statusView.setTextColor(Ui.COLOR_MUTED);
            statusView.setText("Открыт установщик Android. Подтвердите обновление.");
        } catch (Throwable e) {
            String detail = e.getMessage() == null ? e.getClass().getSimpleName() : e.getMessage();
            scheduleUpdateRetry(RETRY_INSTALL, null, apk,
                    "Не удалось открыть установщик: " + detail);
        }
    }

    private void handlePendingInstall() {
        String path = Prefs.getPendingApk(this);
        if (path == null || path.length() == 0) {
            return;
        }
        File apk = new File(path);
        if (!apk.isFile()) {
            Prefs.setPendingApk(this, "");
            return;
        }
        if (!UpdateManager.canInstallPackages(this)) {
            // Пользователь ещё не разрешил установку из приложения в настройках.
            return;
        }
        if (!UpdateManager.isNewerApk(this, apk)) {
            Prefs.setPendingApk(this, "");
            apk.delete();
            return;
        }
        try {
            UpdateManager.startInstaller(this, apk);
            Prefs.setPendingApk(this, "");
            updateRetryAttempt = 0;
            statusView.setTextColor(Ui.COLOR_MUTED);
            statusView.setText("Открыт установщик Android. Подтвердите обновление.");
        } catch (Throwable e) {
            String detail = e.getMessage() == null ? e.getClass().getSimpleName() : e.getMessage();
            scheduleUpdateRetry(RETRY_INSTALL, null, apk,
                    "Не удалось открыть установщик: " + detail);
        }
    }

    // ---------------------------------------------- automatic update retries
    private static String updateRetryStageName(int stage) {
        switch (stage) {
            case RETRY_CHECK:
                return "check";
            case RETRY_DOWNLOAD:
                return "download";
            case RETRY_INSTALL:
                return "install";
            default:
                return "none";
        }
    }

    private String updateRetryDialogMessage() {
        return updateRetryError + "\n\nПовторная попытка через " + updateRetryRemaining + " с…";
    }

    private String updateRetryStatusText() {
        return updateRetryError + " Повтор через " + updateRetryRemaining + " с…";
    }

    private void refreshUpdateRetryUi() {
        if (statusView != null) {
            statusView.setTextColor(Ui.COLOR_ERR);
            statusView.setText(updateRetryStatusText());
        }
        if (updateRetryDialog != null) {
            try {
                updateRetryDialog.setMessage(updateRetryDialogMessage());
            } catch (Throwable ignored) {
            }
        }
    }

    private void showUpdateRetryDialog() {
        dismissUpdateRetryDialog();
        AlertDialog.Builder builder = Ui.dialogBuilder(this)
                .setTitle("Обновление приложения")
                .setMessage(updateRetryDialogMessage())
                .setPositiveButton("Повторить сейчас", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface dialog, int which) {
                        launchUpdateRetry();
                    }
                })
                .setNegativeButton("Отменить", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface dialog, int which) {
                        cancelUpdateRetries("user");
                    }
                })
                .setOnCancelListener(new DialogInterface.OnCancelListener() {
                    public void onCancel(DialogInterface dialog) {
                        cancelUpdateRetries("user");
                    }
                });
        AlertDialog dialog = builder.create();
        dialog.setCanceledOnTouchOutside(false);
        updateRetryDialog = dialog;
        try {
            dialog.show();
        } catch (Throwable ignored) {
            updateRetryDialog = null;
        }
    }

    private void dismissUpdateRetryDialog() {
        AlertDialog dialog = updateRetryDialog;
        updateRetryDialog = null;
        try {
            if (dialog != null && dialog.isShowing()) {
                dialog.dismiss();
            }
        } catch (Throwable ignored) {
        }
    }

    private void scheduleUpdateRetry(int stage, UpdateManager.Info info, File apk, String message) {
        if (isFinishing() || isDestroyed() || !resumed) {
            Log.i(TAG, "update retry not scheduled (inactive): " + message);
            return;
        }
        ui.removeCallbacks(updateRetryTick);
        dismissUpdateRetryDialog();
        updateRetryStage = stage;
        updateRetryInfo = info;
        updateRetryApk = apk;
        updateRetryError = message == null ? "Не удалось выполнить обновление." : message;
        updateRetryAttempt++;
        updateRetryRemaining = (int) (UPDATE_RETRY_DELAY_MS / 1000L);
        updateButton.setEnabled(false);
        updateButton.setText("Обновить APK");
        refreshUpdateRetryUi();
        showUpdateRetryDialog();
        Log.i(TAG, "update retry scheduled (stage=" + updateRetryStageName(stage)
                + ", attempt=" + updateRetryAttempt + ", delayMs=" + UPDATE_RETRY_DELAY_MS + "): "
                + updateRetryError);
        ui.postDelayed(updateRetryTick, UPDATE_RETRY_TICK_MS);
    }

    private void launchUpdateRetry() {
        if (updateRetryStage == RETRY_NONE) {
            return;
        }
        if (isFinishing() || isDestroyed() || !resumed) {
            cancelUpdateRetries("inactive");
            return;
        }
        int stage = updateRetryStage;
        UpdateManager.Info info = updateRetryInfo;
        File apk = updateRetryApk;
        int attempt = updateRetryAttempt;
        ui.removeCallbacks(updateRetryTick);
        updateRetryStage = RETRY_NONE;
        updateRetryInfo = null;
        updateRetryApk = null;
        updateRetryRemaining = 0;
        dismissUpdateRetryDialog();
        Log.i(TAG, "update retry started (stage=" + updateRetryStageName(stage)
                + ", attempt=" + attempt + ")");
        if (stage == RETRY_CHECK) {
            checkForUpdate(true);
        } else if (stage == RETRY_DOWNLOAD) {
            if (info == null) {
                updateRetryAttempt = 0;
                return;
            }
            statusView.setTextColor(Ui.COLOR_MUTED);
            statusView.setText("Повторное скачивание обновления…");
            startUpdate(info);
        } else if (stage == RETRY_INSTALL) {
            if (apk == null || !apk.isFile()) {
                scheduleUpdateRetry(RETRY_CHECK, null, null,
                        "Файл обновления не найден, проверяю обновления заново.");
                return;
            }
            statusView.setTextColor(Ui.COLOR_MUTED);
            statusView.setText("Открытие установщика…");
            updateButton.setEnabled(true);
            installDownloaded(apk);
        }
    }

    private void cancelUpdateRetries(String reason) {
        if (updateRetryStage == RETRY_NONE) {
            dismissUpdateRetryDialog();
            return;
        }
        int stage = updateRetryStage;
        int remaining = updateRetryRemaining;
        ui.removeCallbacks(updateRetryTick);
        updateRetryStage = RETRY_NONE;
        updateRetryInfo = null;
        updateRetryApk = null;
        updateRetryRemaining = 0;
        updateRetryAttempt = 0;
        dismissUpdateRetryDialog();
        Log.i(TAG, "update retry cancelled (stage=" + updateRetryStageName(stage)
                + ", remainingSec=" + remaining + ", reason=" + reason + ")");
        if (isFinishing() || isDestroyed()) {
            return;
        }
        if (!checkingUpdate && !downloadingUpdate) {
            updateButton.setEnabled(true);
            updateButton.setText("Обновить APK");
        }
        statusView.setTextColor(Ui.COLOR_MUTED);
        statusView.setText("Попытки обновления отменены");
    }
}
