package com.opencode.pocket;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.DialogInterface;
import android.content.Intent;
import android.os.Bundle;
import android.os.Handler;
import android.view.View;
import android.view.ViewGroup;
import android.widget.BaseAdapter;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Session list with search-less simple refresh; tap to open a session. */
public class SessionsActivity extends Activity {
    private static final int REFRESH_MS = 15000;

    private final ExecutorService io = Executors.newSingleThreadExecutor();
    private final Handler ui = new Handler();
    private final ArrayList<SessionItem> items = new ArrayList<SessionItem>();
    private SessionAdapter adapter;
    private TextView statusView;
    private Button newButton;
    private Button refreshButton;
    private Button themeButton;
    private boolean resumed = false;
    private boolean loading = false;
    private boolean busyCreate = false;
    private boolean hasLoadedOnce = false;
    private boolean builtDark = false;

    private final Runnable autoRefresh = new Runnable() {
        public void run() {
            loadSessions(false);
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
            row.setBackgroundColor(Ui.COLOR_BG);
            SessionItem s = items.get(position);
            title.setText(s.title);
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
        buildUi();
    }

    private void buildUi() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(Ui.COLOR_BG);
        int pad = Ui.dp(this, 8);
        root.setPadding(pad, pad, pad, pad);

        TextView heading = Ui.text(this, "Сессии OpenCode", 19, Ui.COLOR_TEXT, true);
        root.addView(heading, Ui.matchWrap());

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

        ListView list = new ListView(this);
        list.setBackgroundColor(Ui.COLOR_BG);
        list.setCacheColorHint(Ui.COLOR_BG);
        adapter = new SessionAdapter();
        list.setAdapter(adapter);
        list.setOnItemClickListener(new android.widget.AdapterView.OnItemClickListener() {
            public void onItemClick(android.widget.AdapterView<?> parent, View view, int position, long id) {
                if (position < 0 || position >= items.size()) {
                    return;
                }
                SessionItem item = items.get(position);
                Intent intent = new Intent(SessionsActivity.this, SessionActivity.class);
                intent.putExtra("sid", item.id);
                intent.putExtra("title", item.title);
                startActivity(intent);
            }
        });
        root.addView(list, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        newButton.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                pickProject();
            }
        });
        refreshButton.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                loadSessions(true);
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

        setContentView(root);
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
        loadSessions(items.isEmpty());
    }

    @Override
    protected void onPause() {
        super.onPause();
        resumed = false;
        ui.removeCallbacks(autoRefresh);
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        ui.removeCallbacksAndMessages(null);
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
            if (s.id.length() > 0) {
                list.add(s);
            }
        }
        return list;
    }

    private void loadSessions(boolean showLoading) {
        if (loading) {
            return;
        }
        loading = true;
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
                    final JSONObject res = ApiClient.get(base, token, "/api/m/sessions");
                    final ArrayList<SessionItem> parsed = parseSessions(res);
                    final int activeCount = res.optInt("active", 0);
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (isFinishing()) {
                                return;
                            }
                            loading = false;
                            refreshButton.setEnabled(true);
                            hasLoadedOnce = true;
                            items.clear();
                            items.addAll(parsed);
                            adapter.notifyDataSetChanged();
                            String msg = "Сессий: " + items.size();
                            if (activeCount > 0) {
                                msg += " · выполняется: " + activeCount;
                            }
                            statusView.setTextColor(Ui.COLOR_MUTED);
                            statusView.setText(msg);
                            scheduleRefresh();
                        }
                    });
                } catch (final ApiException e) {
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (isFinishing()) {
                                return;
                            }
                            loading = false;
                            refreshButton.setEnabled(true);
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
}
