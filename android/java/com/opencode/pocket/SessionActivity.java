package com.opencode.pocket;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.DialogInterface;
import android.content.Intent;
import android.database.Cursor;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Matrix;
import android.media.ExifInterface;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.provider.MediaStore;
import android.provider.OpenableColumns;
import android.text.InputType;
import android.text.TextUtils;
import android.util.Log;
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

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** One session: messages, forms, commands, permissions, prompt input, interrupt, 5 s auto-refresh. */
public class SessionActivity extends Activity {
    private static final String TAG = "PocketSession";
    private static final int POLL_MS = 5000;
    private static final int REQ_PICK_IMAGE = 4101;
    private static final int REQ_CAPTURE_IMAGE = 4102;
    private static final int MAX_ATTACHMENTS = 4;
    /** Предельное время одной отправки: зависший запрос сам отменяется и разблокирует экран. */
    private static final long SEND_PHOTO_TIMEOUT_MS = 45000;
    private static final long SEND_TEXT_TIMEOUT_MS = 25000;
    /** Небольшие картинки (скриншоты) отправляем как есть, большие — сжимаем. */
    private static final int MAX_KEEP_BYTES = 1536 * 1024;
    private static final int MAX_DIMENSION = 1600;
    private static final int JPEG_QUALITY = 82;
    private static final int JPEG_MAX_BYTES = 2_500_000;

    private static final class PendingImage {
        String name;
        String mime;
        byte[] data;
        String sha256;
        int bytes;
    }

    /**
     * Пул потоков, а не один поток: отправка фото не должна блокировать
     * автообновление и кнопку «Стоп».
     */
    private final ExecutorService io = Executors.newCachedThreadPool();
    private final Handler ui = new Handler();
    private final ArrayList<PendingImage> attachments = new ArrayList<PendingImage>();

    private String sid;
    private boolean resumed = false;
    private boolean loading = false;
    private boolean sending = false;
    private boolean processingImage = false;
    private int sendSeq = 0;
    private ApiClient.CancelToken activeSendCancel;
    private Runnable sendWatchdog;
    private Uri cameraUri;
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
    private Button photoButton;
    private LinearLayout attachRow;
    private TextView attachView;
    private Button clearAttachButton;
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

        metaView = Ui.text(this, "", 11, Ui.COLOR_MUTED, false);
        metaView.setSingleLine(true);
        metaView.setEllipsize(TextUtils.TruncateAt.END);
        metaView.setVisibility(View.GONE);
        root.addView(metaView, Ui.matchWrap());

        usageView = Ui.text(this, "", 12, Ui.COLOR_MUTED, false);
        usageView.setVisibility(View.GONE);
        root.addView(usageView, Ui.matchWrap());

        statusView = Ui.text(this, "", 12, Ui.COLOR_MUTED, false);
        statusView.setVisibility(View.GONE);
        root.addView(statusView, Ui.matchWrap());

        LinearLayout buttons = new LinearLayout(this);
        buttons.setOrientation(LinearLayout.HORIZONTAL);
        buttons.setGravity(Gravity.CENTER_VERTICAL);
        commandsButton = Ui.button(this, "Команды");
        commandsButton.setTextColor(Ui.COLOR_BLUE);
        themeButton = Ui.button(this, Prefs.isDark(this) ? "Светлая" : "Тёмная");
        stopButton = Ui.button(this, "Стоп");
        stopButton.setTextColor(Ui.COLOR_ERR);
        stopButton.setVisibility(View.GONE);
        commandsButton.setTextSize(12);
        themeButton.setTextSize(12);
        stopButton.setTextSize(12);
        buttons.addView(commandsButton, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        LinearLayout.LayoutParams themeLp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        Ui.setMargins(themeLp, Ui.dp(this, 6), 0, 0, 0);
        buttons.addView(themeButton, themeLp);
        View buttonsSpacer = new View(this);
        buttons.addView(buttonsSpacer, new LinearLayout.LayoutParams(0, 1, 1f));
        buttons.addView(stopButton, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        LinearLayout.LayoutParams buttonsLp = Ui.matchWrap();
        Ui.setMargins(buttonsLp, 0, Ui.dp(this, 3), 0, Ui.dp(this, 4));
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

        attachRow = new LinearLayout(this);
        attachRow.setOrientation(LinearLayout.HORIZONTAL);
        attachRow.setGravity(Gravity.CENTER_VERTICAL);
        attachView = Ui.text(this, "", 12, Ui.COLOR_MUTED, false);
        attachView.setSingleLine(true);
        attachView.setEllipsize(TextUtils.TruncateAt.END);
        attachRow.addView(attachView, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        clearAttachButton = Ui.button(this, "Убрать");
        clearAttachButton.setTextSize(11);
        attachRow.addView(clearAttachButton, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        attachRow.setVisibility(View.GONE);
        root.addView(attachRow, Ui.matchWrap());

        LinearLayout inputRow = new LinearLayout(this);
        inputRow.setOrientation(LinearLayout.HORIZONTAL);
        inputRow.setGravity(Gravity.BOTTOM);
        input = Ui.edit(this, "Сообщение агенту…",
                InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE | InputType.TYPE_TEXT_FLAG_CAP_SENTENCES);
        input.setMinLines(1);
        input.setMaxLines(3);
        LinearLayout.LayoutParams inputLp = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
        Ui.setMargins(inputLp, 0, 0, Ui.dp(this, 4), 0);
        inputRow.addView(input, inputLp);
        photoButton = Ui.button(this, "Фото");
        photoButton.setTextSize(12);
        photoButton.setTextColor(Ui.COLOR_BLUE);
        LinearLayout.LayoutParams photoLp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        Ui.setMargins(photoLp, 0, 0, Ui.dp(this, 4), 0);
        inputRow.addView(photoButton, photoLp);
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
        photoButton.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                openPhotoMenu();
            }
        });
        clearAttachButton.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                clearAttachments();
            }
        });

        setContentView(root);
    }

    // -------------------------------------------------------- photos (input)
    private void openPhotoMenu() {
        if (processingImage) {
            Toast.makeText(this, "Фото ещё обрабатывается…", Toast.LENGTH_SHORT).show();
            return;
        }
        if (attachments.size() >= MAX_ATTACHMENTS) {
            Toast.makeText(this, "Можно прикрепить не больше " + MAX_ATTACHMENTS + " фото", Toast.LENGTH_SHORT).show();
            return;
        }
        Ui.dialogBuilder(this)
                .setTitle("Прикрепить фото")
                .setItems(new String[]{"Выбрать из галереи", "Сделать фото"}, new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface dialog, int which) {
                        if (which == 0) {
                            pickFromGallery();
                        } else {
                            takePhoto();
                        }
                    }
                })
                .setNegativeButton("Отмена", null)
                .show();
    }

    private void pickFromGallery() {
        Intent intent = new Intent(Intent.ACTION_GET_CONTENT);
        intent.setType("image/*");
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
        try {
            startActivityForResult(intent, REQ_PICK_IMAGE);
            Log.i(TAG, "gallery picker opened");
        } catch (ActivityNotFoundException e) {
            Log.w(TAG, "gallery picker unavailable", e);
            Toast.makeText(this, "Нет приложения для выбора фото", Toast.LENGTH_LONG).show();
        }
    }

    private void takePhoto() {
        Uri uri;
        try {
            ContentValues values = new ContentValues();
            values.put(MediaStore.Images.Media.DISPLAY_NAME, "pocket_" + System.currentTimeMillis() + ".jpg");
            values.put(MediaStore.Images.Media.MIME_TYPE, "image/jpeg");
            uri = getContentResolver().insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values);
        } catch (Throwable t) {
            Log.w(TAG, "camera output uri failed", t);
            uri = null;
        }
        if (uri == null) {
            Toast.makeText(this, "Не удалось подготовить камеру", Toast.LENGTH_LONG).show();
            return;
        }
        Intent intent = new Intent(MediaStore.ACTION_IMAGE_CAPTURE);
        intent.putExtra(MediaStore.EXTRA_OUTPUT, uri);
        intent.addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION | Intent.FLAG_GRANT_READ_URI_PERMISSION);
        cameraUri = uri;
        try {
            startActivityForResult(intent, REQ_CAPTURE_IMAGE);
            Log.i(TAG, "camera opened");
        } catch (ActivityNotFoundException e) {
            cameraUri = null;
            try {
                getContentResolver().delete(uri, null, null);
            } catch (Throwable ignored) {
            }
            Log.w(TAG, "camera app unavailable", e);
            Toast.makeText(this, "Нет приложения камеры", Toast.LENGTH_LONG).show();
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQ_PICK_IMAGE) {
            if (resultCode != RESULT_OK || data == null) {
                Log.i(TAG, "gallery pick cancelled resultCode=" + resultCode);
                return;
            }
            ArrayList<Uri> uris = new ArrayList<Uri>();
            ClipData clip = data.getClipData();
            if (clip != null) {
                for (int i = 0; i < clip.getItemCount(); i++) {
                    Uri u = clip.getItemAt(i) == null ? null : clip.getItemAt(i).getUri();
                    if (u != null) {
                        uris.add(u);
                    }
                }
            }
            Uri single = data.getData();
            if (single != null) {
                uris.add(single);
            }
            if (uris.isEmpty()) {
                Log.w(TAG, "gallery pick returned no uri");
                return;
            }
            Log.i(TAG, "gallery picked count=" + uris.size());
            processImageUris(uris);
        } else if (requestCode == REQ_CAPTURE_IMAGE) {
            Uri uri = cameraUri;
            cameraUri = null;
            if (resultCode != RESULT_OK) {
                if (uri != null) {
                    try {
                        getContentResolver().delete(uri, null, null);
                    } catch (Throwable ignored) {
                    }
                }
                Log.i(TAG, "camera cancelled resultCode=" + resultCode);
                return;
            }
            if (uri == null) {
                Log.w(TAG, "camera result without uri");
                return;
            }
            Log.i(TAG, "camera captured " + uri);
            ArrayList<Uri> uris = new ArrayList<Uri>();
            uris.add(uri);
            processImageUris(uris);
        }
    }

    private void processImageUris(final ArrayList<Uri> uris) {
        final int free = MAX_ATTACHMENTS - attachments.size();
        if (free <= 0) {
            Toast.makeText(this, "Можно прикрепить не больше " + MAX_ATTACHMENTS + " фото", Toast.LENGTH_SHORT).show();
            return;
        }
        final ArrayList<Uri> take = new ArrayList<Uri>();
        for (int i = 0; i < uris.size() && take.size() < free; i++) {
            if (uris.get(i) != null) {
                take.add(uris.get(i));
            }
        }
        if (uris.size() > take.size()) {
            Toast.makeText(this, "Можно прикрепить не больше " + MAX_ATTACHMENTS + " фото — лишние пропущены", Toast.LENGTH_LONG).show();
        }
        if (take.isEmpty()) {
            return;
        }
        processingImage = true;
        setStatus(Ui.COLOR_MUTED, "Обработка фото…");
        Log.i(TAG, "processing images count=" + take.size());
        io.execute(new Runnable() {
            public void run() {
                final ArrayList<PendingImage> loaded = new ArrayList<PendingImage>();
                final ArrayList<String> errors = new ArrayList<String>();
                for (Uri uri : take) {
                    try {
                        PendingImage img = readImage(uri);
                        loaded.add(img);
                        Log.i(TAG, "image ready name=" + img.name + " mime=" + img.mime
                                + " bytes=" + img.bytes + " sha256=" + img.sha256.substring(0, 12));
                    } catch (Throwable t) {
                        String msg = t.getMessage() == null ? t.getClass().getSimpleName() : t.getMessage();
                        errors.add(msg);
                        Log.e(TAG, "image read failed uri=" + uri + ": " + msg, t);
                    }
                }
                runOnUiThread(new Runnable() {
                    public void run() {
                        processingImage = false;
                        if (isFinishing() || isDestroyed()) {
                            return;
                        }
                        if (!loaded.isEmpty()) {
                            attachments.addAll(loaded);
                            updateAttachUi();
                            setStatus(Ui.COLOR_MUTED, "Прикреплено фото: " + attachments.size());
                            Log.i(TAG, "attachments updated count=" + attachments.size());
                        }
                        if (!errors.isEmpty()) {
                            Toast.makeText(SessionActivity.this, "Не удалось прикрепить фото: " + errors.get(0), Toast.LENGTH_LONG).show();
                        }
                    }
                });
            }
        });
    }

    private static String normalizeMime(String mime) {
        if (mime == null) {
            return "";
        }
        String m = mime.trim().toLowerCase();
        int semi = m.indexOf(';');
        if (semi >= 0) {
            m = m.substring(0, semi).trim();
        }
        if ("image/jpg".equals(m)) {
            m = "image/jpeg";
        }
        if ("image/jpeg".equals(m) || "image/png".equals(m) || "image/gif".equals(m) || "image/webp".equals(m)) {
            return m;
        }
        return "";
    }

    private static String sniffImageMime(byte[] raw) {
        if (raw == null) {
            return "";
        }
        if (raw.length >= 3 && (raw[0] & 0xFF) == 0xFF && (raw[1] & 0xFF) == 0xD8 && (raw[2] & 0xFF) == 0xFF) {
            return "image/jpeg";
        }
        if (raw.length >= 8 && (raw[0] & 0xFF) == 0x89 && raw[1] == 'P' && raw[2] == 'N' && raw[3] == 'G'
                && raw[4] == 0x0D && raw[5] == 0x0A && raw[6] == 0x1A && raw[7] == 0x0A) {
            return "image/png";
        }
        if (raw.length >= 6 && raw[0] == 'G' && raw[1] == 'I' && raw[2] == 'F' && raw[3] == '8'
                && (raw[4] == '7' || raw[4] == '9') && raw[5] == 'a') {
            return "image/gif";
        }
        if (raw.length >= 12 && raw[0] == 'R' && raw[1] == 'I' && raw[2] == 'F' && raw[3] == 'F'
                && raw[8] == 'W' && raw[9] == 'E' && raw[10] == 'B' && raw[11] == 'P') {
            return "image/webp";
        }
        return "";
    }

    private static String extForMime(String mime) {
        if ("image/png".equals(mime)) {
            return "png";
        }
        if ("image/gif".equals(mime)) {
            return "gif";
        }
        if ("image/webp".equals(mime)) {
            return "webp";
        }
        return "jpg";
    }

    private static String baseName(String name) {
        int slash = Math.max(name.lastIndexOf('/'), name.lastIndexOf('\\'));
        return slash >= 0 ? name.substring(slash + 1) : name;
    }

    private PendingImage readImage(Uri uri) throws IOException {
        ContentResolver cr = getContentResolver();
        String name = null;
        Cursor cursor = null;
        try {
            cursor = cr.query(uri, new String[]{OpenableColumns.DISPLAY_NAME}, null, null, null);
            if (cursor != null && cursor.moveToFirst()) {
                int idx = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                if (idx >= 0 && !cursor.isNull(idx)) {
                    name = cursor.getString(idx);
                }
            }
        } catch (Throwable t) {
            Log.w(TAG, "display name query failed: " + t.getClass().getSimpleName());
        } finally {
            if (cursor != null) {
                try {
                    cursor.close();
                } catch (Throwable ignored) {
                }
            }
        }
        if (name == null || name.trim().length() == 0) {
            name = "photo-" + System.currentTimeMillis();
        }
        name = baseName(name.trim());

        // 1) Try to read the original bytes. Small JPEG/PNG/GIF/WebP files are
        // sent untouched (screenshots keep crisp text); anything else is resized.
        byte[] original = null;
        try {
            original = readUpTo(uri, MAX_KEEP_BYTES + 1);
        } catch (Throwable t) {
            Log.w(TAG, "original read failed, will try decoding: " + t.getClass().getSimpleName());
        }
        if (original != null && original.length > 0 && original.length <= MAX_KEEP_BYTES) {
            String sniffed = sniffImageMime(original);
            if (sniffed.length() > 0) {
                PendingImage img = new PendingImage();
                img.mime = sniffed;
                img.name = name;
                img.bytes = original.length;
                img.data = original;
                img.sha256 = sha256Hex(original);
                Log.i(TAG, "image kept original bytes=" + original.length);
                return img;
            }
            Log.i(TAG, "image format is not kept as-is (sniffed=" + sniffed + "), converting");
        }

        // 2) Decode with downsampling, apply EXIF orientation, scale and compress to JPEG.
        BitmapFactory.Options bounds = new BitmapFactory.Options();
        bounds.inJustDecodeBounds = true;
        InputStream in = cr.openInputStream(uri);
        if (in == null) {
            throw new IOException("Пустой файл");
        }
        try {
            BitmapFactory.decodeStream(in, null, bounds);
        } finally {
            try {
                in.close();
            } catch (Throwable ignored) {
            }
        }
        if (bounds.outWidth <= 0 || bounds.outHeight <= 0) {
            throw new IOException("Не удалось распознать изображение");
        }
        int maxSide = Math.max(bounds.outWidth, bounds.outHeight);
        int sample = 1;
        while (maxSide / sample > MAX_DIMENSION) {
            sample *= 2;
        }
        BitmapFactory.Options opts = new BitmapFactory.Options();
        opts.inSampleSize = sample;
        Bitmap bitmap = null;
        in = cr.openInputStream(uri);
        if (in == null) {
            throw new IOException("Пустой файл");
        }
        try {
            bitmap = BitmapFactory.decodeStream(in, null, opts);
        } finally {
            try {
                in.close();
            } catch (Throwable ignored) {
            }
        }
        if (bitmap == null) {
            throw new IOException("Не удалось декодировать изображение");
        }
        int orientation = ExifInterface.ORIENTATION_NORMAL;
        try {
            InputStream exifIn = cr.openInputStream(uri);
            if (exifIn != null) {
                try {
                    ExifInterface exif = new ExifInterface(exifIn);
                    orientation = exif.getAttributeInt(ExifInterface.TAG_ORIENTATION, ExifInterface.ORIENTATION_NORMAL);
                } finally {
                    try {
                        exifIn.close();
                    } catch (Throwable ignored) {
                    }
                }
            }
        } catch (Throwable t) {
            Log.w(TAG, "exif read failed: " + t.getClass().getSimpleName());
        }
        bitmap = applyOrientation(bitmap, orientation);
        int w = bitmap.getWidth();
        int h = bitmap.getHeight();
        int side = Math.max(w, h);
        if (side > MAX_DIMENSION) {
            float scale = (float) MAX_DIMENSION / (float) side;
            int nw = Math.max(1, Math.round(w * scale));
            int nh = Math.max(1, Math.round(h * scale));
            Bitmap scaled = Bitmap.createScaledBitmap(bitmap, nw, nh, true);
            if (scaled != bitmap) {
                bitmap.recycle();
            }
            bitmap = scaled;
        }
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        if (!bitmap.compress(Bitmap.CompressFormat.JPEG, JPEG_QUALITY, out)) {
            bitmap.recycle();
            throw new IOException("Не удалось сжать изображение");
        }
        byte[] jpeg = out.toByteArray();
        if (jpeg.length > JPEG_MAX_BYTES) {
            out.reset();
            bitmap.compress(Bitmap.CompressFormat.JPEG, 65, out);
            jpeg = out.toByteArray();
        }
        int outW = bitmap.getWidth();
        int outH = bitmap.getHeight();
        bitmap.recycle();

        PendingImage img = new PendingImage();
        img.mime = "image/jpeg";
        int dot = name.lastIndexOf('.');
        String stem = dot > 0 ? name.substring(0, dot) : name;
        img.name = stem + ".jpg";
        img.bytes = jpeg.length;
        img.data = jpeg;
        img.sha256 = sha256Hex(jpeg);
        Log.i(TAG, "image converted size=" + outW + "x" + outH + " sample=" + sample
                + " jpeg_bytes=" + jpeg.length + " orientation=" + orientation);
        return img;
    }

    private static String sha256Hex(byte[] data) {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            byte[] digest = md.digest(data);
            char[] hex = "0123456789abcdef".toCharArray();
            StringBuilder sb = new StringBuilder(digest.length * 2);
            for (byte b : digest) {
                sb.append(hex[(b >> 4) & 0xF]).append(hex[b & 0xF]);
            }
            return sb.toString();
        } catch (Throwable e) {
            return "";
        }
    }

    private static Bitmap applyOrientation(Bitmap bitmap, int orientation) {
        Matrix m = new Matrix();
        switch (orientation) {
            case ExifInterface.ORIENTATION_ROTATE_90:
                m.postRotate(90);
                break;
            case ExifInterface.ORIENTATION_ROTATE_180:
                m.postRotate(180);
                break;
            case ExifInterface.ORIENTATION_ROTATE_270:
                m.postRotate(270);
                break;
            case ExifInterface.ORIENTATION_FLIP_HORIZONTAL:
                m.postScale(-1, 1);
                break;
            case ExifInterface.ORIENTATION_FLIP_VERTICAL:
                m.postScale(1, -1);
                break;
            case ExifInterface.ORIENTATION_TRANSPOSE:
                m.postRotate(90);
                m.postScale(-1, 1);
                break;
            case ExifInterface.ORIENTATION_TRANSVERSE:
                m.postRotate(270);
                m.postScale(-1, 1);
                break;
            default:
                return bitmap;
        }
        try {
            Bitmap rotated = Bitmap.createBitmap(bitmap, 0, 0, bitmap.getWidth(), bitmap.getHeight(), m, true);
            if (rotated != bitmap) {
                bitmap.recycle();
            }
            return rotated;
        } catch (Throwable t) {
            Log.w(TAG, "orientation transform failed: " + t.getClass().getSimpleName());
            return bitmap;
        }
    }

    private byte[] readUpTo(Uri uri, int limit) throws IOException {
        InputStream in = getContentResolver().openInputStream(uri);
        if (in == null) {
            throw new IOException("Пустой файл");
        }
        try {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buf = new byte[16 * 1024];
            int total = 0;
            int n;
            while (total < limit && (n = in.read(buf, 0, Math.min(buf.length, limit - total))) > 0) {
                out.write(buf, 0, n);
                total += n;
            }
            return out.toByteArray();
        } finally {
            try {
                in.close();
            } catch (Throwable ignored) {
            }
        }
    }

    private void updateAttachUi() {
        if (attachRow == null) {
            return;
        }
        if (attachments.isEmpty()) {
            attachView.setText("");
            attachRow.setVisibility(View.GONE);
            return;
        }
        StringBuilder sb = new StringBuilder();
        sb.append(attachments.size() == 1 ? "Фото: " : "Фото (").append(attachments.size());
        sb.append(attachments.size() == 1 ? " · " : "): ");
        for (int i = 0; i < attachments.size(); i++) {
            if (i > 0) {
                sb.append(", ");
            }
            sb.append(attachments.get(i).name);
        }
        attachView.setText(sb.toString());
        attachRow.setVisibility(View.VISIBLE);
    }

    private void clearAttachments() {
        if (attachments.isEmpty()) {
            return;
        }
        Log.i(TAG, "attachments cleared count=" + attachments.size());
        attachments.clear();
        updateAttachUi();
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
        ApiClient.CancelToken token = activeSendCancel;
        activeSendCancel = null;
        if (token != null) {
            token.cancel("Экран закрыт");
        }
        io.shutdownNow();
    }

    private void setStatus(int color, String text) {
        statusView.setTextColor(color);
        statusView.setText(text);
        statusView.setVisibility(text == null || text.length() == 0 ? View.GONE : View.VISIBLE);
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
        callApi(method, path, body, null, cb);
    }

    private void callApi(final String method, final String path, final JSONObject body,
                         final ApiClient.CancelToken cancel, final ApiCallback cb) {
        final String base = Prefs.getBaseUrl(this);
        final String token = Prefs.getToken(this);
        if (io.isShutdown()) {
            return;
        }
        io.execute(new Runnable() {
            public void run() {
                try {
                    final JSONObject res = ApiClient.request(method, base, token, path, body, cancel);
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
        metaView.setVisibility(meta.length() > 0 ? View.VISIBLE : View.GONE);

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
    private void setSendingUi(boolean busy) {
        sending = busy;
        sendButton.setText(busy ? "Отправка…" : "Отправить");
        if (photoButton != null) {
            photoButton.setEnabled(!busy);
        }
        if (clearAttachButton != null) {
            clearAttachButton.setEnabled(!busy);
        }
    }

    private void clearSendWatchdog() {
        if (sendWatchdog != null) {
            ui.removeCallbacks(sendWatchdog);
            sendWatchdog = null;
        }
        activeSendCancel = null;
    }

    /** Сбрасывает текущую отправку и разрывает её соединение (для «Стоп» и таймаута). */
    private void cancelActiveSend(String reason) {
        sendSeq++;
        ApiClient.CancelToken token = activeSendCancel;
        clearSendWatchdog();
        if (token != null) {
            token.cancel(reason);
        }
        if (sending) {
            setSendingUi(false);
        }
    }

    /** Перезапускает таймер простоя отправки (сбрасывается на каждом чанке фото). */
    private void touchSendWatchdog(final int seq, final ApiClient.CancelToken cancel, final int sentImages) {
        if (seq != sendSeq || !sending) {
            return;
        }
        if (sendWatchdog != null) {
            ui.removeCallbacks(sendWatchdog);
        }
        final long timeoutMs = sentImages > 0 ? SEND_PHOTO_TIMEOUT_MS : SEND_TEXT_TIMEOUT_MS;
        final long timeoutSec = timeoutMs / 1000;
        final Runnable watchdog = new Runnable() {
            public void run() {
                if (seq != sendSeq || !sending) {
                    return;
                }
                String msg = "Сервер не ответил за " + timeoutSec + " с. Отправка отменена.";
                Log.w(TAG, "send timeout sid=" + sid + " images=" + sentImages + " idle_ms=" + timeoutMs);
                sendSeq++;
                clearSendWatchdog();
                cancel.cancel(msg);
                setSendingUi(false);
                setStatus(Ui.COLOR_ERR, "Не отправлено: " + msg + " Нажмите «Отправить» ещё раз.");
            }
        };
        sendWatchdog = watchdog;
        ui.postDelayed(watchdog, timeoutMs);
    }

    private void sendPrompt() {
        if (sending) {
            Toast.makeText(this, "Предыдущее сообщение ещё отправляется…", Toast.LENGTH_SHORT).show();
            setStatus(Ui.COLOR_MUTED, "Отправка ещё идёт… Подождите или нажмите «Стоп».");
            return;
        }
        if (processingImage) {
            Toast.makeText(this, "Фото ещё обрабатывается…", Toast.LENGTH_SHORT).show();
            return;
        }
        final String text = input.getText() == null ? "" : input.getText().toString().trim();
        if (text.length() == 0 && attachments.isEmpty()) {
            Toast.makeText(this, "Введите текст или прикрепите фото", Toast.LENGTH_SHORT).show();
            return;
        }
        setSendingUi(true);
        final ArrayList<PendingImage> images = new ArrayList<PendingImage>(attachments);
        final int sentImages = images.size();
        final int sentTextLen = text.length();
        final int seq = ++sendSeq;
        final ApiClient.CancelToken cancel = new ApiClient.CancelToken();
        activeSendCancel = cancel;
        setStatus(Ui.COLOR_MUTED, sentImages > 0 ? "Отправка фото…" : "Отправка…");
        touchSendWatchdog(seq, cancel, sentImages);
        final String base = Prefs.getBaseUrl(this);
        final String token = Prefs.getToken(this);
        if (sentImages > 0) {
            StringBuilder logNames = new StringBuilder();
            for (int i = 0; i < images.size(); i++) {
                PendingImage img = images.get(i);
                if (i > 0) {
                    logNames.append(", ");
                }
                logNames.append(img.name).append(' ').append(img.mime).append(' ').append(img.bytes).append('B');
            }
            Log.i(TAG, "send sid=" + sid + " text_len=" + sentTextLen + " images=" + sentImages
                    + " [" + logNames + "]");
        } else {
            Log.i(TAG, "send sid=" + sid + " text_len=" + sentTextLen + " images=0");
        }
        if (io.isShutdown()) {
            return;
        }
        io.execute(new Runnable() {
            public void run() {
                try {
                    JSONObject body = new JSONObject();
                    body.put("text", text);
                    if (sentImages > 0) {
                        int totalBytes = 0;
                        for (int i = 0; i < images.size(); i++) {
                            totalBytes += images.get(i).data.length;
                        }
                        final int allBytes = totalBytes;
                        int doneBytes = 0;
                        JSONArray uploadsArr = new JSONArray();
                        int rememberedChunk = Prefs.getPhotoChunkBytes(SessionActivity.this, base);
                        boolean rememberedJson = Prefs.getPhotoJsonMode(SessionActivity.this, base);
                        for (int index = 0; index < images.size(); index++) {
                            if (cancel.isCancelled()) {
                                throw new ApiException(0, cancel.reason());
                            }
                            final PendingImage img = images.get(index);
                            final int photoIndex = index;
                            final int photoBaseBytes = doneBytes;
                            postSendProgress(seq, cancel, sentImages, photoIndex, photoBaseBytes, totalBytes,
                                    true, null);
                            JSONObject init = new JSONObject();
                            init.put("name", img.name);
                            init.put("mime", img.mime);
                            init.put("size", img.bytes);
                            init.put("sha256", img.sha256 == null ? "" : img.sha256);
                            JSONObject initRes = ApiClient.request(
                                    "POST", base, token,
                                    "/api/m/session/" + ApiClient.urlEncode(sid) + "/upload/init",
                                    init, cancel);
                            String uploadId = initRes.optString("upload_id", "");
                            if (uploadId.length() == 0) {
                                throw new ApiException(0, "Сервер не выдал идентификатор загрузки фото.");
                            }
                            int serverChunk = initRes.optInt("chunk_size", 4096);
                            if (serverChunk < 512 || serverChunk > 256 * 1024) {
                                serverChunk = 4096;
                            }
                            // Если для этого сервера уже подобраны куски меньше — начинаем с них.
                            int startChunk = serverChunk;
                            if (rememberedChunk >= 512 && rememberedChunk < startChunk) {
                                startChunk = rememberedChunk;
                            }
                            ApiClient.UploadResult tuning = ApiClient.uploadPhotoData(
                                    base, token,
                                    "/api/m/session/" + ApiClient.urlEncode(sid)
                                            + "/upload/" + ApiClient.urlEncode(uploadId),
                                    img.data, startChunk, rememberedJson, cancel,
                                    new ApiClient.UploadListener() {
                                        public void onUploadProgress(int sentBytesPhoto, int totalBytesPhoto,
                                                                     int chunkBytes, boolean jsonMode,
                                                                     String note) {
                                            if (note != null) {
                                                Log.i(TAG, "photo upload adjust sid=" + sid + " index="
                                                        + (photoIndex + 1) + "/" + sentImages + " note=" + note
                                                        + " chunk=" + chunkBytes + " json=" + jsonMode);
                                            }
                                            postSendProgress(seq, cancel, sentImages, photoIndex,
                                                    photoBaseBytes + sentBytesPhoto, allBytes, false, note);
                                        }
                                    });
                            doneBytes += img.data.length;
                            uploadsArr.put(uploadId);
                            Prefs.setPhotoTuning(SessionActivity.this, base, tuning.chunkBytes, tuning.jsonMode);
                            rememberedChunk = tuning.chunkBytes;
                            rememberedJson = tuning.jsonMode;
                            Log.i(TAG, "photo uploaded sid=" + sid + " index=" + (index + 1) + "/"
                                    + sentImages + " name=" + img.name + " bytes=" + img.bytes
                                    + " chunks=" + ((img.data.length + tuning.chunkBytes - 1) / tuning.chunkBytes)
                                    + " chunk_size=" + tuning.chunkBytes + " json=" + tuning.jsonMode);
                        }
                        body.put("uploads", uploadsArr);
                    }
                    final JSONObject res = ApiClient.request(
                            "POST", base, token,
                            "/api/m/session/" + ApiClient.urlEncode(sid) + "/send",
                            body, cancel);
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (seq != sendSeq) {
                                return;
                            }
                            sendSeq++;
                            clearSendWatchdog();
                            setSendingUi(false);
                            input.setText("");
                            attachments.clear();
                            updateAttachUi();
                            Log.i(TAG, "send ok sid=" + sid + " text_len=" + sentTextLen + " images=" + sentImages);
                            setStatus(Ui.COLOR_OK, "Отправлено. Агент отвечает…");
                            pollSoon(1200);
                        }
                    });
                } catch (final ApiException e) {
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (seq != sendSeq) {
                                return;
                            }
                            sendSeq++;
                            clearSendWatchdog();
                            setSendingUi(false);
                            if (e.status == 401) {
                                handleUnauthorized();
                                return;
                            }
                            Log.w(TAG, "send failed sid=" + sid + " status=" + e.status + " message=" + e.getMessage());
                            setStatus(Ui.COLOR_ERR, "Не отправлено: " + e.getMessage());
                        }
                    });
                } catch (final Throwable t) {
                    runOnUiThread(new Runnable() {
                        public void run() {
                            if (seq != sendSeq) {
                                return;
                            }
                            sendSeq++;
                            clearSendWatchdog();
                            setSendingUi(false);
                            Log.e(TAG, "send error", t);
                            setStatus(Ui.COLOR_ERR, "Не отправлено: " + t.getClass().getSimpleName());
                        }
                    });
                }
            }
        });
    }

    /** Updates upload progress and resets the idle watchdog; always called on the UI thread. */
    private void postSendProgress(final int seq, final ApiClient.CancelToken cancel, final int sentImages,
                                  final int photoIndex, final int sentBytes, final int totalBytes,
                                  final boolean startingPhoto, final String note) {
        runOnUiThread(new Runnable() {
            public void run() {
                if (seq != sendSeq || !sending || cancel.isCancelled()) {
                    return;
                }
                touchSendWatchdog(seq, cancel, sentImages);
                int pct = totalBytes > 0 ? (int) Math.min(100L, sentBytes * 100L / totalBytes) : 0;
                String prefix = sentImages > 1
                        ? "Отправка фото " + (photoIndex + 1) + "/" + sentImages + "… "
                        : "Отправка фото… ";
                if (startingPhoto && sentImages == 1 && pct == 0 && note == null) {
                    setStatus(Ui.COLOR_MUTED, "Отправка фото…");
                } else {
                    String text = prefix + pct + "%";
                    if (note != null && note.length() > 0) {
                        text += " · " + note;
                    }
                    setStatus(Ui.COLOR_MUTED, text);
                }
            }
        });
    }

    private void interrupt() {
        // «Стоп» работает даже во время зависшей отправки: отменяем её и
        // отдельным потоком (пул) отправляем /interrupt, не дожидаясь её конца.
        if (sending) {
            Log.i(TAG, "stop pressed during send: cancelling send sid=" + sid);
            cancelActiveSend("Отправка отменена кнопкой «Стоп».");
        }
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
