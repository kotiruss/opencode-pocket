package com.opencode.pocket;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.DialogInterface;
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

import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** One session: messages, forms, commands, permissions, prompt input, interrupt, 5 s auto-refresh. */
public class SessionActivity extends Activity {
    private static final int POLL_MS = 5000;

    private final ExecutorService io = Executors.newSingleThreadExecutor();
    private final Handler ui = new Handler();

    private String sid;
    private boolean resumed = false;
    private boolean loading = false;
    private boolean sending = false;
    private boolean permissionBusy = false;
    private boolean formBusy = false;
    private boolean commandsBusy = false;
    private boolean commandBusy = false;
    private boolean firstRender = true;
    private boolean builtDark = false;
    private String lastMessagesSig = "";
    private String lastFormsSig = "";
    /** Ключи tool-блоков и synthetic, раскрытых пользователем (по умолчанию свёрнуты). */
    private final HashSet<String> expandedTools = new HashSet<String>();
    private final ArrayList<FormView> formViews = new ArrayList<FormView>();
    private final HashMap<String, Map<String, Object>> savedFormValues =
            new HashMap<String, Map<String, Object>>();
    /** Кэш открытого чата: при возврате в течение 10 минут показываем его сразу. */
    private SessionCache.Entry cachedEntry;
    private JSONObject lastResponse;
    private boolean restoreScrollPending = false;
    private int restoreScrollY = 0;

    private TextView titleView;
    private TextView metaView;
    private TextView usageView;
    private TextView statusView;
    private Button commandsButton;
    private Button themeButton;
    private Button stopButton;
    private Button sendButton;
    private EditText input;
    private ScrollView scroll;
    private LinearLayout content;
    private LinearLayout permissionsBox;
    private LinearLayout formsBox;
    private LinearLayout messagesBox;

    private final Runnable poll = new Runnable() {
        public void run() {
            if (loading) {
                schedulePoll();
                return;
            }
            load(false);
        }
    };

    private final FormView.Listener formListener = new FormView.Listener() {
        public void onSubmit(String formId, JSONObject answer) {
            replyForm(formId, answer);
        }

        public void onCancel(String formId) {
            cancelForm(formId);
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
        Ui.useTheme(this);
        Ui.applyWindow(this);
        builtDark = Prefs.isDark(this);
        cachedEntry = SessionCache.get(sid);
        if (cachedEntry != null) {
            if (cachedEntry.expandedTools != null) {
                expandedTools.addAll(cachedEntry.expandedTools);
            }
            if (cachedEntry.savedFormValues != null) {
                for (Map.Entry<String, Map<String, Object>> e : cachedEntry.savedFormValues.entrySet()) {
                    if (e.getValue() != null) {
                        savedFormValues.put(e.getKey(), new HashMap<String, Object>(e.getValue()));
                    }
                }
            }
        }
        buildUi();
        if (cachedEntry != null && cachedEntry.inputText != null && cachedEntry.inputText.length() > 0) {
            input.setText(cachedEntry.inputText);
            input.setSelection(input.getText().length());
        }
        String title = getIntent().getStringExtra("title");
        if (cachedEntry == null && title != null && title.length() > 0) {
            titleView.setText(title);
        }
    }

    private void buildUi() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(Ui.COLOR_BG);
        int pad = Ui.dp(this, 8);
        root.setPadding(pad, pad, pad, Ui.dp(this, 6));

        titleView = Ui.text(this, "Сессия", 17, Ui.COLOR_TEXT, true);
        titleView.setSingleLine(true);
        titleView.setEllipsize(TextUtils.TruncateAt.END);
        root.addView(titleView, Ui.matchWrap());

        metaView = Ui.text(this, "", 12, Ui.COLOR_MUTED, false);
        root.addView(metaView, Ui.matchWrap());

        usageView = Ui.text(this, "", 12, Ui.COLOR_MUTED, false);
        root.addView(usageView, Ui.matchWrap());

        statusView = Ui.text(this, "", 12, Ui.COLOR_MUTED, false);
        root.addView(statusView, Ui.matchWrap());

        LinearLayout buttons = new LinearLayout(this);
        buttons.setOrientation(LinearLayout.HORIZONTAL);
        commandsButton = Ui.button(this, "Команды");
        commandsButton.setTextColor(Ui.COLOR_BLUE);
        themeButton = Ui.button(this, Prefs.isDark(this) ? "Светлая" : "Тёмная");
        stopButton = Ui.button(this, "Стоп");
        stopButton.setTextColor(Ui.COLOR_ERR);
        stopButton.setVisibility(View.GONE);
        commandsButton.setTextSize(12);
        themeButton.setTextSize(12);
        stopButton.setTextSize(12);
        buttons.addView(commandsButton, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        buttons.addView(themeButton, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        buttons.addView(stopButton, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        LinearLayout.LayoutParams buttonsLp = Ui.matchWrap();
        Ui.setMargins(buttonsLp, 0, Ui.dp(this, 2), 0, Ui.dp(this, 4));
        root.addView(buttons, buttonsLp);

        scroll = new ScrollView(this);
        scroll.setBackgroundColor(Ui.COLOR_BG);
        content = new LinearLayout(this);
        content.setOrientation(LinearLayout.VERTICAL);

        permissionsBox = new LinearLayout(this);
        permissionsBox.setOrientation(LinearLayout.VERTICAL);
        content.addView(permissionsBox, Ui.matchWrap());

        formsBox = new LinearLayout(this);
        formsBox.setOrientation(LinearLayout.VERTICAL);
        content.addView(formsBox, Ui.matchWrap());

        messagesBox = new LinearLayout(this);
        messagesBox.setOrientation(LinearLayout.VERTICAL);
        content.addView(messagesBox, Ui.matchWrap());

        scroll.addView(content, new ScrollView.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        root.addView(scroll, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        LinearLayout inputRow = new LinearLayout(this);
        inputRow.setOrientation(LinearLayout.HORIZONTAL);
        inputRow.setGravity(Gravity.BOTTOM);
        input = Ui.edit(this, "Сообщение агенту…",
                InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE | InputType.TYPE_TEXT_FLAG_CAP_SENTENCES);
        input.setMinLines(1);
        input.setMaxLines(3);
        inputRow.addView(input, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        sendButton = Ui.button(this, "Отправить");
        inputRow.addView(sendButton, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        root.addView(inputRow, Ui.matchWrap());

        commandsButton.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                openCommands();
            }
        });
        themeButton.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                Ui.toggleTheme(SessionActivity.this);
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
        if (builtDark != Prefs.isDark(this) || Ui.isDark() != Prefs.isDark(this)) {
            Ui.useTheme(this);
            recreate();
            return;
        }
        resumed = true;
        if (cachedEntry != null) {
            SessionCache.Entry entry = cachedEntry;
            cachedEntry = null;
            restoreScrollY = entry.scrollY;
            restoreScrollPending = true;
            boolean active = false;
            if (entry.response != null) {
                try {
                    active = render(entry.response);
                } catch (Throwable ignored) {
                    lastMessagesSig = "";
                    lastFormsSig = "";
                    firstRender = true;
                    restoreScrollPending = false;
                }
            }
            if (lastResponse != null) {
                setStatus(Ui.COLOR_MUTED, active
                        ? "Агент выполняется · автообновление 5 с"
                        : "Автообновление 5 с");
            }
            load(firstRender);
        } else {
            load(firstRender);
        }
    }

    @Override
    protected void onPause() {
        super.onPause();
        resumed = false;
        ui.removeCallbacks(poll);
        saveToCache();
    }

    private void saveToCache() {
        if (sid == null || sid.length() == 0 || lastResponse == null) {
            return;
        }
        try {
            captureOpenForms();
        } catch (Throwable ignored) {
        }
        SessionCache.Entry entry = new SessionCache.Entry();
        entry.response = lastResponse;
        entry.expandedTools = new HashSet<String>(expandedTools);
        for (Map.Entry<String, Map<String, Object>> e : savedFormValues.entrySet()) {
            if (e.getValue() != null) {
                entry.savedFormValues.put(e.getKey(), new HashMap<String, Object>(e.getValue()));
            }
        }
        entry.inputText = input != null && input.getText() != null ? input.getText().toString() : "";
        entry.scrollY = scroll != null ? scroll.getScrollY() : 0;
        SessionCache.put(sid, entry);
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
        lastResponse = null;
        cachedEntry = null;
        SessionCache.clear();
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

    /** Автообновление работает всё время, пока открыт экран сессии (раз в 5 секунд). */
    private void schedulePoll() {
        if (!resumed) {
            return;
        }
        ui.removeCallbacks(poll);
        ui.postDelayed(poll, POLL_MS);
    }

    private void pollSoon(long delayMs) {
        if (!resumed) {
            return;
        }
        ui.removeCallbacks(poll);
        ui.postDelayed(poll, delayMs);
    }

    private void load(boolean showLoading) {
        if (loading) {
            return;
        }
        loading = true;
        if (showLoading && firstRender) {
            setStatus(Ui.COLOR_MUTED, "Загрузка…");
        }
        final String path = "/api/m/session/" + ApiClient.urlEncode(sid);
        callApi("GET", path, null, new ApiCallback() {
            public void onSuccess(JSONObject res) {
                loading = false;
                boolean active = false;
                boolean ok = true;
                try {
                    active = render(res);
                } catch (Throwable t) {
                    ok = false;
                    setStatus(Ui.COLOR_ERR, "Ошибка разбора ответа: " + t.getClass().getSimpleName());
                }
                if (ok) {
                    setStatus(Ui.COLOR_MUTED, active
                            ? "Агент выполняется · автообновление 5 с"
                            : "Автообновление 5 с");
                }
                schedulePoll();
            }

            public void onError(ApiException e) {
                loading = false;
                boolean transientError = e.status == 0 || e.status == 502 || e.status == 503 || e.status == 504;
                if (transientError && !firstRender) {
                    // Уже показанные сообщения не сбрасываем и не пугаем красной ошибкой
                    // из-за короткого обрыва связи — просто повторяем запрос.
                    setStatus(Ui.COLOR_WARN, "Нет связи. Повторяю…");
                } else {
                    setStatus(Ui.COLOR_ERR, "Ошибка: " + e.getMessage());
                }
                pollSoon(POLL_MS);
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

    private static String buildFormsSignature(JSONArray forms) {
        if (forms == null) {
            return "";
        }
        StringBuilder sig = new StringBuilder();
        for (int i = 0; i < forms.length(); i++) {
            JSONObject f = forms.optJSONObject(i);
            if (f == null) {
                continue;
            }
            sig.append("F:").append(f.optString("id")).append(':').append(f.optString("title")).append(':');
            JSONArray fields = f.optJSONArray("fields");
            if (fields != null) {
                for (int j = 0; j < fields.length(); j++) {
                    JSONObject field = fields.optJSONObject(j);
                    if (field != null) {
                        sig.append(field.toString()).append('\u0002');
                    }
                }
            }
            sig.append('\u0003');
        }
        return sig.toString();
    }

    /** Updates UI from the API response; returns whether the session is active. */
    private boolean render(JSONObject res) {
        lastResponse = res;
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
        String costText = sess.optString("cost_text", "");
        String tokensText = sess.optString("tokens_text", "");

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

        StringBuilder usage = new StringBuilder();
        if (costText.length() > 0 || tokensText.length() > 0) {
            usage.append("Расход: ");
            if (costText.length() > 0) {
                usage.append(costText);
            }
            if (tokensText.length() > 0) {
                if (costText.length() > 0) {
                    usage.append(" · ");
                }
                usage.append(tokensText);
            }
        }
        usageView.setText(usage.toString());
        usageView.setVisibility(usage.length() > 0 ? View.VISIBLE : View.GONE);
        stopButton.setVisibility(active ? View.VISIBLE : View.GONE);

        JSONArray perms = res.optJSONArray("permissions");
        JSONArray forms = res.optJSONArray("forms");
        JSONArray items = res.optJSONArray("items");

        StringBuilder sig = new StringBuilder();
        sig.append(title).append('|').append(dirShort).append('|').append(model);
        if (perms != null) {
            for (int i = 0; i < perms.length(); i++) {
                JSONObject p = perms.optJSONObject(i);
                if (p == null) {
                    continue;
                }
                sig.append("|P:").append(p.optString("id")).append(':').append(p.optString("action"))
                        .append(':').append(p.optString("resources"))
                        .append(':').append(p.optString("message"));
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
        String messagesSignature = sig.toString();
        String formsSignature = buildFormsSignature(forms);
        boolean messagesChanged = !messagesSignature.equals(lastMessagesSig);
        boolean formsChanged = !formsSignature.equals(lastFormsSig);
        if (!messagesChanged && !formsChanged) {
            return active;
        }
        boolean wasFirst = firstRender;
        lastMessagesSig = messagesSignature;
        lastFormsSig = formsSignature;

        int oldY = scroll.getScrollY();
        boolean wasAtBottom = firstRender || content.getHeight() == 0
                || (oldY + scroll.getHeight() >= content.getHeight() - Ui.dp(this, 80));

        if (formsChanged) {
            rebuildForms(forms);
        }
        if (messagesChanged || wasFirst) {
            rebuildMessages(perms, items);
        }

        boolean hasFormsNow = forms != null && forms.length() > 0;
        final boolean useCachedScroll = restoreScrollPending && wasFirst;
        restoreScrollPending = false;
        final int cachedY = restoreScrollY;
        final boolean scrollTop = !useCachedScroll && (formsChanged && hasFormsNow || wasFirst && hasFormsNow);
        final boolean scrollToBottom = !useCachedScroll && !scrollTop && wasAtBottom;
        final int restoreY = oldY;
        scroll.post(new Runnable() {
            public void run() {
                if (useCachedScroll) {
                    // Высота содержимого становится известна после разметки.
                    scroll.post(new Runnable() {
                        public void run() {
                            int max = Math.max(0, content.getHeight() - scroll.getHeight());
                            scroll.scrollTo(0, Math.max(0, Math.min(cachedY, max)));
                        }
                    });
                } else if (scrollTop) {
                    scroll.scrollTo(0, 0);
                } else if (scrollToBottom) {
                    scroll.fullScroll(View.FOCUS_DOWN);
                } else {
                    scroll.scrollTo(0, restoreY);
                }
            }
        });
        firstRender = false;
        return active;
    }

    private void captureOpenForms() {
        for (FormView fv : formViews) {
            String id = fv.getFormId();
            if (id.length() > 0) {
                savedFormValues.put(id, fv.captureValues());
            }
        }
    }

    private void rebuildForms(JSONArray forms) {
        captureOpenForms();
        formsBox.removeAllViews();
        formViews.clear();
        HashSet<String> currentIds = new HashSet<String>();
        if (forms != null) {
            for (int i = 0; i < forms.length(); i++) {
                JSONObject f = forms.optJSONObject(i);
                if (f == null) {
                    continue;
                }
                String id = f.optString("id", "");
                if (id.length() == 0) {
                    continue;
                }
                currentIds.add(id);
                FormView fv = new FormView(this, f, savedFormValues.get(id), formListener);
                formViews.add(fv);
                formsBox.addView(fv);
            }
        }
        savedFormValues.keySet().retainAll(currentIds);
    }

    private void rebuildMessages(JSONArray perms, JSONArray items) {
        permissionsBox.removeAllViews();
        messagesBox.removeAllViews();
        int permCount = 0;
        if (perms != null) {
            for (int i = 0; i < perms.length(); i++) {
                JSONObject p = perms.optJSONObject(i);
                if (p != null) {
                    permissionsBox.addView(buildPermissionBox(p));
                    permCount++;
                }
            }
        }
        int itemCount = 0;
        if (items != null) {
            for (int i = 0; i < items.length(); i++) {
                JSONObject it = items.optJSONObject(i);
                if (it == null) {
                    continue;
                }
                View block = buildItemView(it);
                if (block != null) {
                    messagesBox.addView(block);
                    itemCount++;
                }
            }
        }
        if (permCount == 0 && itemCount == 0) {
            TextView empty = Ui.text(this, "Сообщений пока нет.", 13, Ui.COLOR_MUTED, false);
            LinearLayout.LayoutParams emptyLp = Ui.matchWrap();
            emptyLp.setMargins(0, Ui.dp(this, 8), 0, 0);
            messagesBox.addView(empty, emptyLp);
        }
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
            // полный текст раскрывается тапом по блоку.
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
                        toolError ? Ui.COLOR_ERR : Ui.COLOR_BODY, false);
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
                textColor = Ui.COLOR_BODY;
            }
            float sp = (isUser || "assistant".equals(kind) || isError) ? 15 : 13;
            block.addView(Ui.text(this, text, sp, textColor, false), Ui.matchWrap());
        }

        LinearLayout.LayoutParams lp = Ui.matchWrap();
        lp.setMargins(0, 0, 0, Ui.dp(this, 3));
        block.setLayoutParams(lp);
        return block;
    }

    // -------------------------------------------------------------- commands
    private void openCommands() {
        if (commandsBusy) {
            return;
        }
        commandsBusy = true;
        setStatus(Ui.COLOR_MUTED, "Загрузка команд…");
        callApi("GET", "/api/m/session/" + ApiClient.urlEncode(sid) + "/commands", null, new ApiCallback() {
            public void onSuccess(JSONObject res) {
                commandsBusy = false;
                JSONArray arr = res.optJSONArray("commands");
                final ArrayList<String> names = new ArrayList<String>();
                final ArrayList<String> labels = new ArrayList<String>();
                if (arr != null) {
                    for (int i = 0; i < arr.length(); i++) {
                        JSONObject cmd = arr.optJSONObject(i);
                        if (cmd == null) {
                            continue;
                        }
                        String name = cmd.optString("name", "").trim();
                        if (name.length() == 0) {
                            continue;
                        }
                        String desc = cmd.optString("description", "").trim();
                        names.add(name);
                        labels.add("/" + name + (desc.length() > 0 ? " — " + desc : ""));
                    }
                }
                setStatus(Ui.COLOR_MUTED, "Автообновление 5 с");
                if (names.isEmpty()) {
                    setStatus(Ui.COLOR_WARN, "Команды не найдены. Добавьте .opencode/commands/*.md");
                    return;
                }
                final String[] nameArr = names.toArray(new String[0]);
                String[] labelArr = labels.toArray(new String[0]);
                Ui.dialogBuilder(SessionActivity.this)
                        .setTitle("Команды OpenCode")
                        .setItems(labelArr, new DialogInterface.OnClickListener() {
                            public void onClick(DialogInterface dialog, int which) {
                                askCommandArgs(nameArr[which]);
                            }
                        })
                        .setNegativeButton("Отмена", null)
                        .show();
            }

            public void onError(ApiException e) {
                commandsBusy = false;
                setStatus(Ui.COLOR_ERR, "Команды: " + e.getMessage());
            }
        });
    }

    private void askCommandArgs(final String name) {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        int hp = Ui.dp(this, 18);
        box.setPadding(hp, Ui.dp(this, 6), hp, 0);
        final EditText args = Ui.edit(this, "Аргументы (необязательно)",
                InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE | InputType.TYPE_TEXT_FLAG_CAP_SENTENCES);
        args.setMinLines(2);
        args.setMaxLines(5);
        box.addView(args, Ui.matchWrap());
        if ("goal".equalsIgnoreCase(name)) {
            box.addView(Ui.text(this, "Управление целью: pause — пауза, resume — продолжить, clear — сбросить.", 12, Ui.COLOR_MUTED, false), Ui.matchWrap());
            LinearLayout quick = new LinearLayout(this);
            quick.setOrientation(LinearLayout.HORIZONTAL);
            final String[] presets = {"pause", "resume", "clear"};
            final String[] labels = {"Пауза", "Продолжить", "Сбросить"};
            for (int i = 0; i < presets.length; i++) {
                final String preset = presets[i];
                Button quickButton = Ui.button(this, labels[i]);
                quickButton.setTextSize(12);
                quickButton.setOnClickListener(new View.OnClickListener() {
                    public void onClick(View v) {
                        args.setText(preset);
                        args.setSelection(args.getText().length());
                    }
                });
                quick.addView(quickButton, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
            }
            box.addView(quick, Ui.matchWrap());
        }
        Ui.dialogBuilder(this)
                .setTitle("Команда /" + name)
                .setView(box)
                .setPositiveButton("Выполнить", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface dialog, int which) {
                        String text = args.getText() == null ? "" : args.getText().toString().trim();
                        runCommand(name, text);
                    }
                })
                .setNegativeButton("Отмена", null)
                .show();
    }

    private void runCommand(final String name, final String text) {
        if (commandBusy) {
            return;
        }
        commandBusy = true;
        setStatus(Ui.COLOR_MUTED, "Отправка команды /" + name + "…");
        try {
            JSONObject body = new JSONObject();
            body.put("name", name);
            body.put("text", text);
            callApi("POST", "/api/m/session/" + ApiClient.urlEncode(sid) + "/command", body, new ApiCallback() {
                public void onSuccess(JSONObject res) {
                    commandBusy = false;
                    setStatus(Ui.COLOR_OK, "Команда /" + name + " отправлена.");
                    pollSoon(800);
                }

                public void onError(ApiException e) {
                    commandBusy = false;
                    setStatus(Ui.COLOR_ERR, "Команда не отправлена: " + e.getMessage());
                }
            });
        } catch (Throwable t) {
            commandBusy = false;
            setStatus(Ui.COLOR_ERR, "Команда не отправлена: " + t.getClass().getSimpleName());
        }
    }

    // ----------------------------------------------------------------- forms
    private void replyForm(final String formId, JSONObject answer) {
        if (formBusy) {
            return;
        }
        formBusy = true;
        setStatus(Ui.COLOR_MUTED, "Отправка ответа…");
        try {
            JSONObject body = new JSONObject();
            body.put("form_id", formId);
            body.put("answer", answer);
            callApi("POST", "/api/m/session/" + ApiClient.urlEncode(sid) + "/form/reply", body, new ApiCallback() {
                public void onSuccess(JSONObject res) {
                    formBusy = false;
                    savedFormValues.remove(formId);
                    setStatus(Ui.COLOR_OK, "Ответ отправлен.");
                    pollSoon(500);
                }

                public void onError(ApiException e) {
                    formBusy = false;
                    setStatus(Ui.COLOR_ERR, "Ответ не отправлен: " + e.getMessage());
                }
            });
        } catch (Throwable t) {
            formBusy = false;
            setStatus(Ui.COLOR_ERR, "Ответ не отправлен: " + t.getClass().getSimpleName());
        }
    }

    private void cancelForm(final String formId) {
        if (formBusy) {
            return;
        }
        formBusy = true;
        setStatus(Ui.COLOR_MUTED, "Отмена вопроса…");
        try {
            JSONObject body = new JSONObject();
            body.put("form_id", formId);
            callApi("POST", "/api/m/session/" + ApiClient.urlEncode(sid) + "/form/cancel", body, new ApiCallback() {
                public void onSuccess(JSONObject res) {
                    formBusy = false;
                    savedFormValues.remove(formId);
                    setStatus(Ui.COLOR_OK, "Вопрос отменён.");
                    pollSoon(500);
                }

                public void onError(ApiException e) {
                    formBusy = false;
                    setStatus(Ui.COLOR_ERR, "Не удалось отменить: " + e.getMessage());
                }
            });
        } catch (Throwable t) {
            formBusy = false;
            setStatus(Ui.COLOR_ERR, "Не удалось отменить: " + t.getClass().getSimpleName());
        }
    }

    // ---------------------------------------------------------- send/stop/perm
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
                    pollSoon(1200);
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
                pollSoon(600);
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
                    pollSoon(500);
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
