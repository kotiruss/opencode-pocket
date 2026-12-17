package com.opencode.pocket;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;
import android.text.InputType;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import org.json.JSONObject;

import java.net.URL;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Login screen: Pocket server address + the password set on the Windows PC. */
public class PairActivity extends Activity {
    private EditText serverEdit;
    private EditText passwordEdit;
    private Button connectButton;
    private TextView statusView;
    private boolean builtDark = false;
    private final ExecutorService io = Executors.newSingleThreadExecutor();

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        if (Prefs.getToken(this).length() > 0 && Prefs.getBaseUrl(this).length() > 0) {
            openSessions();
            return;
        }
        Ui.useTheme(this);
        Ui.applyWindow(this);
        builtDark = Prefs.isDark(this);
        buildUi();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (Prefs.getToken(this).length() == 0 && builtDark != Prefs.isDark(this)) {
            Ui.useTheme(this);
            recreate();
        }
    }

    private void buildUi() {
        ScrollView root = new ScrollView(this);
        root.setBackgroundColor(Ui.COLOR_BG);
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(Ui.dp(this, 14), Ui.dp(this, 14), Ui.dp(this, 14), Ui.dp(this, 14));
        root.addView(box, new ScrollView.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        box.addView(Ui.text(this, "OpenCode Pocket", 22, Ui.COLOR_TEXT, true));
        TextView intro = Ui.text(this,
                "Подключение к вашему компьютеру через Pocket.\n"
                        + "Введите адрес сервера (его печатает pocket.cmd tunnel) и пароль, который вы задали на ПК командой pocket.cmd passwd.",
                13, Ui.COLOR_MUTED, false);
        LinearLayout.LayoutParams introLp = Ui.matchWrap();
        Ui.setMargins(introLp, 0, Ui.dp(this, 4), 0, Ui.dp(this, 10));
        box.addView(intro, introLp);

        box.addView(Ui.text(this, "Адрес сервера", 13, Ui.COLOR_TEXT, true));
        serverEdit = Ui.edit(this, "https://xxxxx.trycloudflare.com",
                InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        serverEdit.setSingleLine(true);
        serverEdit.setText(Prefs.getBaseUrl(this));
        box.addView(serverEdit, Ui.matchWrap());

        TextView passLabel = Ui.text(this, "Пароль", 13, Ui.COLOR_TEXT, true);
        LinearLayout.LayoutParams passLabelLp = Ui.matchWrap();
        Ui.setMargins(passLabelLp, 0, Ui.dp(this, 8), 0, 0);
        box.addView(passLabel, passLabelLp);
        passwordEdit = Ui.edit(this, "Пароль Pocket",
                InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        passwordEdit.setSingleLine(true);
        box.addView(passwordEdit, Ui.matchWrap());

        connectButton = Ui.button(this, "Войти");
        LinearLayout.LayoutParams btnLp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        Ui.setMargins(btnLp, 0, Ui.dp(this, 12), 0, 0);
        connectButton.setOnClickListener(new android.view.View.OnClickListener() {
            public void onClick(android.view.View v) {
                onConnectClicked();
            }
        });
        box.addView(connectButton, btnLp);

        statusView = Ui.text(this, "", 14, Ui.COLOR_ERR, false);
        LinearLayout.LayoutParams statusLp = Ui.matchWrap();
        Ui.setMargins(statusLp, 0, Ui.dp(this, 10), 0, 0);
        box.addView(statusView, statusLp);

        TextView note = Ui.text(this,
                "Пароль задаётся на компьютере командой pocket.cmd passwd; в приложении он не сохраняется — "
                        + "после входа хранится только токен устройства. Доступ можно отозвать: pocket.cmd revoke-all.",
                12, Ui.COLOR_MUTED, false);
        LinearLayout.LayoutParams noteLp = Ui.matchWrap();
        Ui.setMargins(noteLp, 0, Ui.dp(this, 16), 0, 0);
        box.addView(note, noteLp);

        setContentView(root);
    }

    private static String safe(CharSequence cs) {
        return cs == null ? "" : cs.toString();
    }

    private void setStatus(int color, String message) {
        statusView.setTextColor(color);
        statusView.setText(message);
    }

    private static boolean isLocalHttp(String server) {
        try {
            URL url = new URL(server);
            String host = url.getHost() == null ? "" : url.getHost().toLowerCase();
            if (host.equals("localhost") || host.equals("127.0.0.1") || host.equals("10.0.2.2")) {
                return true;
            }
            if (host.startsWith("192.168.") || host.startsWith("10.")) {
                return true;
            }
            if (host.startsWith("172.")) {
                String[] parts = host.split("\\.");
                if (parts.length == 4) {
                    int second = Integer.parseInt(parts[1]);
                    return second >= 16 && second <= 31;
                }
            }
        } catch (Throwable ignored) {
        }
        return false;
    }

    private void onConnectClicked() {
        String server = safe(serverEdit.getText()).trim();
        String password = safe(passwordEdit.getText());
        if (server.length() == 0) {
            setStatus(Ui.COLOR_ERR, "Укажите адрес сервера Pocket.");
            return;
        }
        if (!server.startsWith("http://") && !server.startsWith("https://")) {
            server = "https://" + server;
        }
        while (server.endsWith("/")) {
            server = server.substring(0, server.length() - 1);
        }
        if (server.startsWith("http://") && !isLocalHttp(server)) {
            setStatus(Ui.COLOR_ERR, "Нужен адрес https:// (http допустим только для локальной сети).");
            return;
        }
        try {
            new URL(server);
        } catch (Throwable e) {
            setStatus(Ui.COLOR_ERR, "Некорректный адрес сервера.");
            return;
        }
        if (password.length() == 0) {
            setStatus(Ui.COLOR_ERR, "Введите пароль Pocket.");
            return;
        }
        final String fServer = server;
        final String fPassword = password;
        connectButton.setEnabled(false);
        setStatus(Ui.COLOR_MUTED, "Вход…");
        io.execute(new Runnable() {
            public void run() {
                try {
                    JSONObject body = new JSONObject();
                    body.put("password", fPassword);
                    body.put("name", Prefs.deviceName());
                    final JSONObject res = ApiClient.post(fServer, null, "/api/m/login", body);
                    final String token = res.optString("token", "");
                    if (token.length() == 0) {
                        throw new ApiException(0, "Сервер не выдал токен доступа.");
                    }
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (isFinishing()) {
                                return;
                            }
                            Prefs.savePair(PairActivity.this, fServer, token);
                            openSessions();
                        }
                    });
                } catch (final Exception e) {
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (isFinishing()) {
                                return;
                            }
                            connectButton.setEnabled(true);
                            String msg = e.getMessage();
                            if (msg == null || msg.length() == 0) {
                                msg = "Ошибка: " + e.getClass().getSimpleName();
                            }
                            setStatus(Ui.COLOR_ERR, msg);
                        }
                    });
                }
            }
        });
    }

    private void openSessions() {
        startActivity(new Intent(this, SessionsActivity.class));
        finish();
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        io.shutdownNow();
    }
}
