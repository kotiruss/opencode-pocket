package com.opencode.pocket;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;
import android.os.Handler;
import android.text.InputType;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** One session: messages, permission requests, prompt input, interrupt, polling. */
public class SessionActivity extends Activity {
    private static final int POLL_MS = 5000;

    private final ExecutorService io = Executors.newSingleThreadExecutor();
    private final Handler ui = new Handler();

    private String sid;
    private boolean full = false;
    private boolean resumed = false;
    private boolean loading = false;
    private boolean sending = false;
    private boolean permissionBusy = false;
    private boolean firstRender = true;
    private boolean reloadPending = false;
    private String lastSignature = "";
    /** Ключи tool-блоков, раскрытых пользователем (по умолчанию все свёрнуты). */
    private final java.util.HashSet<String> expandedTools = new java.util.HashSet<String>();

    private TextView titleView;
    private TextView metaView;
    private TextView statusView;
    private Button refreshButton;
    private Button fullButton;
    private Button stopButton;
    private Button sendButton;
    private EditText input;
    private ScrollView scroll;
    private LinearLayout content;

    private final Runnable poll = new Runnable() {
        public void run() {
            load(false);
        }
    };

    private interface ApiCallback {
        void onSuccess(JSONObject res);

        void onError(ApiException e);
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        if (Prefs.getToken(this).length() == 0 || Prefs.getBaseUrl(this).length() == 0) {
            startActivity(new Intent(this, PairActivity.class));
            finish();
            return;
        }
        sid = getIntent() == null ? null : getIntent().getStringExtra("sid");
        if (sid == null || sid.length() == 0) {
            finish();
            return;
        }
        buildUi();
        String title = getIntent().getStringExtra("title");
        if (title != null && title.length() > 0) {
            titleView.setText(title);
        }
    }

    private void buildUi() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xFFFFFFFF);
        int pad = Ui.dp(this, 8);
        root.setPadding(pad, pad, pad, Ui.dp(this, 6));

        titleView = Ui.text(this, "Сессия", 17, Ui.COLOR_TEXT, true);
        titleView.setSingleLine(true);
        titleView.setEllipsize(TextUtils.TruncateAt.END);
        root.addView(titleView, Ui.matchWrap());

        metaView = Ui.text(this, "", 12, Ui.COLOR_MUTED, false);
        root.addView(metaView, Ui.matchWrap());

        statusView = Ui.text(this, "", 12, Ui.COLOR_MUTED, false);
        root.addView(statusView, Ui.matchWrap());

        LinearLayout buttons = new LinearLayout(this);
        buttons.setOrientation(LinearLayout.HORIZONTAL);
        refreshButton = Ui.button(this, "Обновить");
        fullButton = Ui.button(this, "Полностью");
        stopButton = Ui.button(this, "Стоп");
        stopButton.setTextColor(Ui.COLOR_ERR);
        stopButton.setVisibility(View.GONE);
        buttons.addView(refreshButton, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        buttons.addView(fullButton, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        buttons.addView(stopButton, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        LinearLayout.LayoutParams buttonsLp = Ui.matchWrap();
        Ui.setMargins(buttonsLp, 0, Ui.dp(this, 2), 0, Ui.dp(this, 4));
        root.addView(buttons, buttonsLp);

        scroll = new ScrollView(this);
        scroll.setBackgroundColor(0xFFFFFFFF);
        content = new LinearLayout(this);
        content.setOrientation(LinearLayout.VERTICAL);
        scroll.addView(content, new ScrollView.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        root.addView(scroll, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        LinearLayout inputRow = new LinearLayout(this);
        inputRow.setOrientation(LinearLayout.HORIZONTAL);
        inputRow.setGravity(Gravity.BOTTOM);
        input = new EditText(this);
        input.setHint("Сообщение агенту…");
        input.setTextSize(15);
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE | InputType.TYPE_TEXT_FLAG_CAP_SENTENCES);
        input.setMinLines(1);
        input.setMaxLines(3);
        int ip = Ui.dp(this, 6);
        input.setPadding(ip, ip, ip, ip);
        inputRow.addView(input, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        sendButton = Ui.button(this, "Отправить");
        inputRow.addView(sendButton, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        root.addView(inputRow, Ui.matchWrap());

        refreshButton.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                load(true);
            }
        });
        fullButton.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                full = !full;
                fullButton.setText(full ? "Кратко" : "Полностью");
                lastSignature = "";
                if (loading) {
                    reloadPending = true;
                    return;
                }
                statusView.setTextColor(Ui.COLOR_MUTED);
                statusView.setText(full ? "Загрузка полного текста…" : "Загрузка краткого текста…");
                load(false);
            }
        });
        stopButton.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                interrupt();
            }
        });
        sendButton.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                sendPrompt();
            }
        });

        setContentView(root);
    }

    @Override
    protected void onResume() {
        super.onResume();
        resumed = true;
        load(firstRender);
    }

    @Override
    protected void onPause() {
        super.onPause();
        resumed = false;
        ui.removeCallbacks(poll);
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        ui.removeCallbacksAndMessages(null);
        io.shutdownNow();
    }

    private void setStatus(int color, String text) {
        statusView.setTextColor(color);
        statusView.setText(text);
    }

    private void handleUnauthorized() {
        Prefs.clearToken(this);
        Toast.makeText(this, "Сессия истекла. Подключите телефон заново.", Toast.LENGTH_LONG).show();
        startActivity(new Intent(this, PairActivity.class));
        finish();
    }

    private void callApi(final String method, final String path, final JSONObject body, final ApiCallback cb) {
        final String base = Prefs.getBaseUrl(this);
        final String token = Prefs.getToken(this);
        io.execute(new Runnable() {
            public void run() {
                try {
                    final JSONObject res = ApiClient.request(method, base, token, path, body);
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (!isFinishing()) {
                                cb.onSuccess(res);
                            }
                        }
                    });
                } catch (final ApiException e) {
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (isFinishing()) {
                                return;
                            }
                            if (e.status == 401) {
                                handleUnauthorized();
                                return;
                            }
                            cb.onError(e);
                        }
                    });
                }
            }
        });
    }

    private void schedulePoll(boolean active) {
        if (!resumed) {
            return;
        }
        ui.removeCallbacks(poll);
        if (active) {
            ui.postDelayed(poll, POLL_MS);
        }
    }

    private void load(boolean showLoading) {
        if (loading) {
            return;
        }
        loading = true;
        if (showLoading && content.getChildCount() == 0) {
            setStatus(Ui.COLOR_MUTED, "Загрузка…");
        }
        final String path = "/api/m/session/" + ApiClient.urlEncode(sid) + (full ? "?full=1" : "");
        callApi("GET", path, null, new ApiCallback() {
            public void onSuccess(JSONObject res) {
                loading = false;
                if (reloadPending) {
                    reloadPending = false;
                    load(false);
                    return;
                }
                boolean active = false;
                try {
                    active = render(res);
                } catch (Throwable t) {
                    setStatus(Ui.COLOR_ERR, "Ошибка разбора ответа: " + t.getClass().getSimpleName());
                }
                schedulePoll(active);
            }

            public void onError(ApiException e) {
                loading = false;
                if (reloadPending) {
                    reloadPending = false;
                    load(false);
                    return;
                }
                boolean transientError = e.status == 0 || e.status == 502 || e.status == 503 || e.status == 504;
                if (transientError && content.getChildCount() > 0) {
                    // Уже показанные сообщения не сбрасываем и не пугаем красной ошибкой
                    // из-за короткого обрыва связи — просто повторяем запрос.
                    setStatus(Ui.COLOR_WARN, "Нет связи. Повторяю…");
                    if (resumed) {
                        ui.removeCallbacks(poll);
                        ui.postDelayed(poll, 4000);
                    }
                } else {
                    setStatus(Ui.COLOR_ERR, "Ошибка: " + e.getMessage());
                    if (resumed) {
                        ui.removeCallbacks(poll);
                        ui.postDelayed(poll, transientError ? 5000 : 8000);
                    }
                }
            }
        });
    }

    private static String shortModel(String model) {
        if (model == null) {
            return "";
        }
        int slash = model.lastIndexOf('/');
        String shortName = slash >= 0 ? model.substring(slash + 1) : model;
        if (shortName.length() > 32) {
            shortName = shortName.substring(0, 32) + "…";
        }
        return shortName;
    }

    /** Updates UI from the API response; returns whether the session is active. */
    private boolean render(JSONObject res) {
        JSONObject sess = res.optJSONObject("session");
        if (sess == null) {
            sess = new JSONObject();
        }
        String title = sess.optString("title", "Сессия");
        String status = sess.optString("status", "");
        boolean active = sess.optBoolean("active", false);
        String dirShort = sess.optString("dir_short", "");
        String model = shortModel(sess.optString("model", ""));
        String updatedText = sess.optString("updated_text", "");

        titleView.setText(title);
        StringBuilder meta = new StringBuilder();
        if (status.length() > 0) {
            meta.append("[").append(status).append("] ");
        }
        if (dirShort.length() > 0) {
            meta.append(dirShort);
        }
        if (model.length() > 0) {
            if (meta.length() > 0) {
                meta.append(" · ");
            }
            meta.append(model);
        }
        if (updatedText.length() > 0) {
            if (meta.length() > 0) {
                meta.append(" · ");
            }
            meta.append(updatedText);
        }
        metaView.setText(meta.toString());
        stopButton.setVisibility(active ? View.VISIBLE : View.GONE);

        JSONArray perms = res.optJSONArray("permissions");
        JSONArray items = res.optJSONArray("items");

        StringBuilder sig = new StringBuilder();
        sig.append(full).append('|').append(title).append('|').append(dirShort).append('|').append(model);
        if (perms != null) {
            for (int i = 0; i < perms.length(); i++) {
                JSONObject p = perms.optJSONObject(i);
                if (p == null) {
                    continue;
                }
                sig.append("|P:").append(p.optString("id")).append(':').append(p.optString("action"))
                        .append(':').append(p.optString("resources"));
            }
        }
        if (items != null) {
            for (int i = 0; i < items.length(); i++) {
                JSONObject it = items.optJSONObject(i);
                if (it == null) {
                    continue;
                }
                sig.append("|I:").append(it.optString("id")).append(':').append(it.optString("kind"))
                        .append(':').append(it.optString("who"))
                        .append(':').append(it.optString("time")).append(':').append(it.optString("status"))
                        .append(':').append(it.optString("text").hashCode());
            }
        }
        String signature = sig.toString();
        if (signature.equals(lastSignature)) {
            return active;
        }
        lastSignature = signature;

        int oldY = scroll.getScrollY();
        boolean wasAtBottom = firstRender || content.getHeight() == 0
                || (oldY + scroll.getHeight() >= content.getHeight() - Ui.dp(this, 80));
        content.removeAllViews();

        if (perms != null) {
            for (int i = 0; i < perms.length(); i++) {
                JSONObject p = perms.optJSONObject(i);
                if (p != null) {
                    content.addView(buildPermissionBox(p));
                }
            }
        }
        if (items != null) {
            for (int i = 0; i < items.length(); i++) {
                JSONObject it = items.optJSONObject(i);
                if (it == null) {
                    continue;
                }
                View block = buildItemView(it);
                if (block != null) {
                    content.addView(block);
                }
            }
        }
        if (content.getChildCount() == 0) {
            TextView empty = Ui.text(this, "Сообщений пока нет.", 13, Ui.COLOR_MUTED, false);
            LinearLayout.LayoutParams emptyLp = Ui.matchWrap();
            emptyLp.setMargins(0, Ui.dp(this, 8), 0, 0);
            content.addView(empty, emptyLp);
        }

        final boolean scrollToBottom = wasAtBottom;
        final int restoreY = oldY;
        scroll.post(new Runnable() {
            public void run() {
                if (scrollToBottom) {
                    scroll.fullScroll(View.FOCUS_DOWN);
                } else {
                    scroll.scrollTo(0, restoreY);
                }
            }
        });
        firstRender = false;
        return active;
    }

    private LinearLayout buildPermissionBox(JSONObject p) {
        final String requestId = p.optString("id", "");
        String action = p.optString("action", "");
        String resources = p.optString("resources", "");
        String message = p.optString("message", "");

        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setBackgroundColor(Ui.COLOR_WARN_BG);
        int bp = Ui.dp(this, 7);
        box.setPadding(bp, bp, bp, bp);

        box.addView(Ui.text(this, "Запрос разрешения: " + action, 14, Ui.COLOR_TEXT, true), Ui.matchWrap());
        if (resources.length() > 0) {
            box.addView(Ui.text(this, "Ресурсы: " + resources, 12, Ui.COLOR_TEXT, false), Ui.matchWrap());
        }
        if (message.length() > 0) {
            box.addView(Ui.text(this, message, 12, Ui.COLOR_MUTED, false), Ui.matchWrap());
        }

        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        Button allow = Ui.button(this, "Разрешить");
        Button always = Ui.button(this, "Всегда");
        Button reject = Ui.button(this, "Отклонить");
        allow.setTextSize(12);
        always.setTextSize(12);
        reject.setTextSize(12);
        reject.setTextColor(Ui.COLOR_ERR);
        allow.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                replyPermission(requestId, "once");
            }
        });
        always.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                replyPermission(requestId, "always");
            }
        });
        reject.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                replyPermission(requestId, "reject");
            }
        });
        row.addView(allow, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        row.addView(always, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        row.addView(reject, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        LinearLayout.LayoutParams rowLp = Ui.matchWrap();
        rowLp.setMargins(0, Ui.dp(this, 4), 0, 0);
        box.addView(row, rowLp);

        LinearLayout.LayoutParams boxLp = Ui.matchWrap();
        boxLp.setMargins(0, 0, 0, Ui.dp(this, 6));
        box.setLayoutParams(boxLp);
        return box;
    }

    private View buildItemView(JSONObject it) {
        String kind = it.optString("kind", "info");
        String who = it.optString("who", "");
        String time = it.optString("time", "");
        String text = it.optString("text", "");
        String status = it.optString("status", "");
        if (text.length() == 0 && status.length() == 0) {
            return null;
        }
        boolean isUser = "user".equals(kind);
        boolean isTool = "tool".equals(kind);
        boolean isInfo = "info".equals(kind);
        boolean isError = "error".equals(kind);
        // synthetic приходит как info с who="synthetic" (старый сервер) или kind="synthetic".
        boolean isSynthetic = "synthetic".equals(kind) || (isInfo && "synthetic".equals(who));
        boolean collapsible = isTool || isSynthetic;
        boolean toolError = isTool && "error".equals(status);

        LinearLayout block = new LinearLayout(this);
        block.setOrientation(LinearLayout.VERTICAL);
        int hp = Ui.dp(this, 6);
        int vp = Ui.dp(this, 5);
        block.setPadding(hp, vp, hp, vp);
        if (isUser) {
            block.setBackgroundColor(Ui.COLOR_USER_BG);
        } else if (isTool || isInfo || isSynthetic) {
            block.setBackgroundColor(Ui.COLOR_TOOL_BG);
        }

        StringBuilder header = new StringBuilder();
        header.append(who.length() > 0 ? who : kind);
        if (time.length() > 0) {
            header.append(" · ").append(time);
        }
        if (isTool && status.length() > 0) {
            header.append(" [").append(status).append("]");
        }
        int headerColor = Ui.COLOR_MUTED;
        if (isError || toolError) {
            headerColor = Ui.COLOR_ERR;
        } else if (isUser) {
            headerColor = Ui.COLOR_BLUE;
        }
        String baseHeader = header.toString();

        if (collapsible) {
            // Вызов инструмента и содержимое synthetic по умолчанию свёрнуты;
            // тап по блоку раскрывает/сворачивает.
            String key = it.optString("id", "");
            if (key.length() == 0) {
                key = kind + "|" + who + "|" + time;
            }
            final String toolKey = key;
            final String toolHeader = baseHeader;
            final boolean[] expanded = {expandedTools.contains(toolKey)};
            final TextView headerView = Ui.text(this,
                    toolHeader + (text.length() > 0 ? (expanded[0] ? "  ▾" : "  ▸") : ""),
                    12, headerColor, true);
            block.addView(headerView, Ui.matchWrap());
            if (text.length() > 0) {
                final TextView body = Ui.text(this, text, 13,
                        toolError ? Ui.COLOR_ERR : 0xFF333333, false);
                body.setVisibility(expanded[0] ? View.VISIBLE : View.GONE);
                LinearLayout.LayoutParams bodyLp = Ui.matchWrap();
                bodyLp.setMargins(0, Ui.dp(this, 3), 0, 0);
                block.addView(body, bodyLp);
                View.OnClickListener toggle = new View.OnClickListener() {
                    public void onClick(View v) {
                        expanded[0] = !expanded[0];
                        if (expanded[0]) {
                            expandedTools.add(toolKey);
                        } else {
                            expandedTools.remove(toolKey);
                        }
                        headerView.setText(toolHeader + (expanded[0] ? "  ▾" : "  ▸"));
                        body.setVisibility(expanded[0] ? View.VISIBLE : View.GONE);
                    }
                };
                headerView.setOnClickListener(toggle);
                block.setOnClickListener(toggle);
            }
        } else {
            block.addView(Ui.text(this, baseHeader, 11, headerColor, true), Ui.matchWrap());
            int textColor = Ui.COLOR_TEXT;
            if (isError) {
                textColor = Ui.COLOR_ERR;
            } else if (isInfo || isSynthetic) {
                textColor = 0xFF333333;
            }
            float sp = (isUser || "assistant".equals(kind) || isError) ? 15 : 13;
            block.addView(Ui.text(this, text, sp, textColor, false), Ui.matchWrap());
        }

        LinearLayout.LayoutParams lp = Ui.matchWrap();
        lp.setMargins(0, 0, 0, Ui.dp(this, 3));
        block.setLayoutParams(lp);
        return block;
    }

    private void sendPrompt() {
        if (sending) {
            return;
        }
        String text = input.getText() == null ? "" : input.getText().toString().trim();
        if (text.length() == 0) {
            return;
        }
        sending = true;
        sendButton.setEnabled(false);
        setStatus(Ui.COLOR_MUTED, "Отправка…");
        try {
            JSONObject body = new JSONObject();
            body.put("text", text);
            callApi("POST", "/api/m/session/" + ApiClient.urlEncode(sid) + "/send", body, new ApiCallback() {
                public void onSuccess(JSONObject res) {
                    sending = false;
                    sendButton.setEnabled(true);
                    input.setText("");
                    setStatus(Ui.COLOR_OK, "Отправлено. Агент отвечает…");
                    if (resumed) {
                        ui.removeCallbacks(poll);
                        ui.postDelayed(poll, 1200);
                    }
                }

                public void onError(ApiException e) {
                    sending = false;
                    sendButton.setEnabled(true);
                    setStatus(Ui.COLOR_ERR, "Не отправлено: " + e.getMessage());
                }
            });
        } catch (Throwable t) {
            sending = false;
            sendButton.setEnabled(true);
            setStatus(Ui.COLOR_ERR, "Не отправлено: " + t.getClass().getSimpleName());
        }
    }

    private void interrupt() {
        stopButton.setEnabled(false);
        setStatus(Ui.COLOR_MUTED, "Останавливаю…");
        callApi("POST", "/api/m/session/" + ApiClient.urlEncode(sid) + "/interrupt", new JSONObject(), new ApiCallback() {
            public void onSuccess(JSONObject res) {
                stopButton.setEnabled(true);
                setStatus(Ui.COLOR_MUTED, res.optBoolean("interrupted", false) ? "Выполнение остановлено." : "Агент уже не выполнялся.");
                if (resumed) {
                    ui.removeCallbacks(poll);
                    ui.postDelayed(poll, 600);
                }
            }

            public void onError(ApiException e) {
                stopButton.setEnabled(true);
                setStatus(Ui.COLOR_ERR, "Ошибка: " + e.getMessage());
            }
        });
    }

    private void replyPermission(final String requestId, final String decision) {
        if (permissionBusy) {
            return;
        }
        permissionBusy = true;
        setStatus(Ui.COLOR_MUTED, "Отправка ответа…");
        try {
            JSONObject body = new JSONObject();
            body.put("request_id", requestId);
            body.put("decision", decision);
            callApi("POST", "/api/m/session/" + ApiClient.urlEncode(sid) + "/permission", body, new ApiCallback() {
                public void onSuccess(JSONObject res) {
                    permissionBusy = false;
                    setStatus(Ui.COLOR_OK, "once".equals(decision) ? "Разрешено один раз." : ("always".equals(decision) ? "Разрешено всегда." : "Отклонено."));
                    lastSignature = "";
                    if (resumed) {
                        ui.removeCallbacks(poll);
                        ui.postDelayed(poll, 500);
                    }
                }

                public void onError(ApiException e) {
                    permissionBusy = false;
                    setStatus(Ui.COLOR_ERR, "Ошибка: " + e.getMessage());
                }
            });
        } catch (Throwable t) {
            permissionBusy = false;
            setStatus(Ui.COLOR_ERR, "Ошибка: " + t.getClass().getSimpleName());
        }
    }
}
