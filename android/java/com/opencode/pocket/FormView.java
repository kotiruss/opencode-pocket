package com.opencode.pocket;

import android.content.Context;
import android.content.DialogInterface;
import android.content.Intent;
import android.net.Uri;
import android.text.Editable;
import android.text.InputType;
import android.text.TextWatcher;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.CompoundButton;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.RadioButton;
import android.widget.RadioGroup;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.Collection;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.regex.Pattern;
import java.util.regex.PatternSyntaxException;

/**
 * One pending OpenCode form/question card. Supports string, number, integer,
 * boolean, multiselect and external fields, conditional `when` visibility,
 * required/min/max validation and submitting typed JSON answers.
 */
final class FormView extends LinearLayout {
    interface Listener {
        void onSubmit(String formId, JSONObject answer);

        void onCancel(String formId);
    }

    private static final class ValidationError extends Exception {
        ValidationError(String message) {
            super(message);
        }
    }

    private static final class FieldState {
        JSONObject def;
        String key = "";
        String type = "string";
        String label = "";
        boolean required = false;
        boolean staticHidden = false;
        boolean visible = true;
        LinearLayout box;
        EditText edit;
        EditText customEdit;
        RadioGroup radios;
        final HashMap<Integer, String> radioValues = new HashMap<Integer, String>();
        CheckBox boolBox;
        final ArrayList<CheckBox> checks = new ArrayList<CheckBox>();
        final ArrayList<String> checkValues = new ArrayList<String>();
    }

    private final Context ctx;
    private final String formId;
    private final Listener listener;
    private final List<FieldState> fields = new ArrayList<FieldState>();
    private final TextView errorView;
    private Button submitButton;

    FormView(Context context, JSONObject form, Map<String, Object> saved, Listener listener) {
        super(context);
        this.ctx = context;
        this.listener = listener;
        this.formId = form.optString("id", "");
        setOrientation(VERTICAL);
        setBackgroundColor(Ui.COLOR_FORM_BG);
        int pad = Ui.dp(ctx, 8);
        setPadding(pad, pad, pad, pad);
        LinearLayout.LayoutParams selfLp = Ui.matchWrap();
        selfLp.setMargins(0, 0, 0, Ui.dp(ctx, 6));
        setLayoutParams(selfLp);

        String title = form.optString("title", "").trim();
        if (title.length() == 0) {
            title = "Вопрос агента";
        }
        addView(Ui.text(ctx, "ВОПРОС АГЕНТА", 10, Ui.COLOR_MUTED, true), Ui.matchWrap());
        addView(Ui.text(ctx, title, 15, Ui.COLOR_TEXT, true), Ui.matchWrap());

        JSONArray fieldsArr = form.optJSONArray("fields");
        if (fieldsArr == null || fieldsArr.length() == 0) {
            TextView none = Ui.text(ctx, "В этом вопросе нет полей для ответа.", 12, Ui.COLOR_MUTED, false);
            LinearLayout.LayoutParams noneLp = Ui.matchWrap();
            noneLp.setMargins(0, Ui.dp(ctx, 4), 0, 0);
            addView(none, noneLp);
        } else {
            for (int i = 0; i < fieldsArr.length(); i++) {
                JSONObject field = fieldsArr.optJSONObject(i);
                if (field != null) {
                    addField(field, saved);
                }
            }
        }

        errorView = Ui.text(ctx, "", 12, Ui.COLOR_ERR, true);
        errorView.setVisibility(View.GONE);
        LinearLayout.LayoutParams errLp = Ui.matchWrap();
        errLp.setMargins(0, Ui.dp(ctx, 5), 0, 0);
        addView(errorView, errLp);

        LinearLayout buttons = new LinearLayout(ctx);
        buttons.setOrientation(HORIZONTAL);
        submitButton = Ui.button(ctx, "Ответить");
        Button cancelButton = Ui.button(ctx, "Отменить");
        cancelButton.setTextColor(Ui.COLOR_ERR);
        submitButton.setTextSize(13);
        cancelButton.setTextSize(13);
        buttons.addView(submitButton, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        buttons.addView(cancelButton, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        LinearLayout.LayoutParams btnLp = Ui.matchWrap();
        btnLp.setMargins(0, Ui.dp(ctx, 6), 0, 0);
        addView(buttons, btnLp);

        submitButton.setOnClickListener(new OnClickListener() {
            public void onClick(View v) {
                JSONObject answer = collectAnswer();
                if (answer != null) {
                    listener.onSubmit(formId, answer);
                }
            }
        });
        cancelButton.setOnClickListener(new OnClickListener() {
            public void onClick(View v) {
                confirmCancel();
            }
        });
        refreshVisibility();
    }

    String getFormId() {
        return formId;
    }

    private void addField(JSONObject f, Map<String, Object> saved) {
        FieldState fs = new FieldState();
        fs.def = f;
        fs.key = f.optString("key", "");
        if (fs.key.length() == 0) {
            return;
        }
        fs.type = f.optString("type", "string").toLowerCase();
        fs.required = f.optBoolean("required", false);
        fs.staticHidden = f.optBoolean("hidden", false);
        String title = f.optString("title", "").trim();
        fs.label = title.length() > 0 ? title : fs.key;

        LinearLayout box = new LinearLayout(ctx);
        box.setOrientation(VERTICAL);
        int top = Ui.dp(ctx, 7);
        box.setPadding(0, top, 0, 0);
        fs.box = box;
        fields.add(fs);

        if ("external".equals(fs.type)) {
            buildExternal(fs, f);
            return;
        }

        addFieldTitle(fs, f.optString("description", ""));
        Object savedValue = saved != null ? saved.get(fs.key) : null;
        if ("boolean".equals(fs.type)) {
            buildBoolean(fs, savedValue);
        } else if ("number".equals(fs.type) || "integer".equals(fs.type)) {
            buildNumber(fs, savedValue);
        } else if ("multiselect".equals(fs.type)) {
            buildMultiselect(fs, savedValue);
        } else {
            buildString(fs, savedValue);
        }
    }

    private void addFieldTitle(final FieldState fs, String description) {
        addViewToField(fs, Ui.text(ctx, fs.label + (fs.required ? " *" : ""), 14, Ui.COLOR_TEXT, true));
        if (description != null && description.trim().length() > 0) {
            addViewToField(fs, Ui.text(ctx, description.trim(), 12, Ui.COLOR_MUTED, false));
        }
    }

    private void addViewToField(FieldState fs, View v) {
        LinearLayout.LayoutParams lp = Ui.matchWrap();
        lp.setMargins(0, Ui.dp(ctx, 2), 0, 0);
        fs.box.addView(v, lp);
    }

    private void attachVisibilityWatcher(EditText edit) {
        edit.addTextChangedListener(new TextWatcher() {
            public void beforeTextChanged(CharSequence s, int start, int count, int after) {
            }

            public void onTextChanged(CharSequence s, int start, int before, int count) {
            }

            public void afterTextChanged(Editable s) {
                refreshVisibility();
            }
        });
    }

    private void buildString(final FieldState fs, Object savedValue) {
        JSONArray options = fs.def.optJSONArray("options");
        boolean hasOptions = options != null && options.length() > 0;
        boolean custom = fs.def.optBoolean("custom", false);
        Object rawDefault = savedValue != null ? savedValue : fs.def.opt("default");
        String initial = rawDefault instanceof String ? (String) rawDefault : "";

        if (hasOptions) {
            fs.radios = new RadioGroup(ctx);
            fs.radios.setOrientation(VERTICAL);
            for (int i = 0; i < options.length(); i++) {
                JSONObject option = options.optJSONObject(i);
                if (option == null) {
                    continue;
                }
                String value = option.optString("value", "");
                String label = option.optString("label", value);
                String desc = option.optString("description", "");
                RadioButton rb = new RadioButton(ctx);
                rb.setId(View.generateViewId());
                rb.setText(desc.length() > 0 ? label + "\n" + desc : label);
                Ui.styleChoice(rb);
                fs.radioValues.put(rb.getId(), value);
                fs.radios.addView(rb, Ui.matchWrap());
            }
            fs.radios.setOnCheckedChangeListener(new RadioGroup.OnCheckedChangeListener() {
                public void onCheckedChanged(RadioGroup group, int checkedId) {
                    if (checkedId != -1 && fs.customEdit != null) {
                        String current = fs.customEdit.getText() == null ? "" : fs.customEdit.getText().toString();
                        if (current.length() > 0) {
                            fs.customEdit.setText("");
                        }
                    }
                    refreshVisibility();
                }
            });
            addViewToField(fs, fs.radios);
            if (custom) {
                fs.customEdit = Ui.edit(ctx, "Свой ответ", stringInputType(fs.def));
                fs.customEdit.setSingleLine(true);
                attachVisibilityWatcher(fs.customEdit);
                fs.customEdit.addTextChangedListener(new TextWatcher() {
                    public void beforeTextChanged(CharSequence s, int start, int count, int after) {
                    }

                    public void onTextChanged(CharSequence s, int start, int before, int count) {
                    }

                    public void afterTextChanged(Editable s) {
                        if (s.length() > 0 && fs.radios != null && fs.radios.getCheckedRadioButtonId() != -1) {
                            fs.radios.clearCheck();
                        }
                    }
                });
                addViewToField(fs, fs.customEdit);
            }
            if (initial.length() > 0) {
                boolean matched = false;
                for (Map.Entry<Integer, String> entry : fs.radioValues.entrySet()) {
                    if (initial.equals(entry.getValue())) {
                        fs.radios.check(entry.getKey());
                        matched = true;
                        break;
                    }
                }
                if (!matched && fs.customEdit != null) {
                    fs.customEdit.setText(initial);
                }
            }
        } else {
            fs.edit = Ui.edit(ctx, fs.def.optString("placeholder", ""), stringInputType(fs.def));
            if (!"uri".equals(fs.def.optString("format", ""))) {
                fs.edit.setSingleLine(false);
                fs.edit.setMinLines(1);
                fs.edit.setMaxLines(4);
            } else {
                fs.edit.setSingleLine(true);
            }
            if (initial.length() > 0) {
                fs.edit.setText(initial);
            }
            attachVisibilityWatcher(fs.edit);
            addViewToField(fs, fs.edit);
        }
    }

    private static int stringInputType(JSONObject def) {
        String format = def.optString("format", "");
        if ("uri".equals(format)) {
            return InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI;
        }
        if ("email".equals(format)) {
            return InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS;
        }
        return InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE
                | InputType.TYPE_TEXT_FLAG_CAP_SENTENCES;
    }

    private void buildNumber(final FieldState fs, Object savedValue) {
        int inputType = InputType.TYPE_CLASS_NUMBER | InputType.TYPE_NUMBER_FLAG_SIGNED;
        if ("number".equals(fs.type)) {
            inputType |= InputType.TYPE_NUMBER_FLAG_DECIMAL;
        }
        fs.edit = Ui.edit(ctx, fs.def.optString("placeholder",
                "integer".equals(fs.type) ? "Целое число" : "Число"), inputType);
        fs.edit.setSingleLine(true);
        Object value = savedValue != null ? savedValue : fs.def.opt("default");
        if (value != null && value != JSONObject.NULL) {
            fs.edit.setText(value instanceof Number ? numberText(value) : String.valueOf(value));
        }
        attachVisibilityWatcher(fs.edit);
        addViewToField(fs, fs.edit);
    }

    private static String numberText(Object value) {
        if (value instanceof Number) {
            double d = ((Number) value).doubleValue();
            if (!Double.isNaN(d) && !Double.isInfinite(d) && d == Math.rint(d) && Math.abs(d) < 1e15) {
                return String.valueOf((long) d);
            }
            return String.valueOf(value);
        }
        return String.valueOf(value);
    }

    private void buildBoolean(final FieldState fs, Object savedValue) {
        CheckBox cb = new CheckBox(ctx);
        Ui.styleChoice(cb);
        cb.setText("Да");
        cb.setTextSize(14);
        Object value = savedValue != null ? savedValue : fs.def.opt("default");
        cb.setChecked(value instanceof Boolean && (Boolean) value);
        cb.setOnCheckedChangeListener(new CompoundButton.OnCheckedChangeListener() {
            public void onCheckedChanged(CompoundButton buttonView, boolean isChecked) {
                refreshVisibility();
            }
        });
        fs.boolBox = cb;
        addViewToField(fs, cb);
    }

    private void buildMultiselect(final FieldState fs, Object savedValue) {
        JSONArray options = fs.def.optJSONArray("options");
        Object rawDefault = savedValue != null ? savedValue : fs.def.opt("default");
        List<String> initial = toStringList(rawDefault);
        HashSet<String> optionValues = new HashSet<String>();
        if (options != null) {
            for (int i = 0; i < options.length(); i++) {
                JSONObject option = options.optJSONObject(i);
                if (option == null) {
                    continue;
                }
                String value = option.optString("value", "");
                String label = option.optString("label", value);
                String desc = option.optString("description", "");
                CheckBox cb = new CheckBox(ctx);
                cb.setText(desc.length() > 0 ? label + "\n" + desc : label);
                Ui.styleChoice(cb);
                cb.setChecked(initial.contains(value));
                cb.setOnCheckedChangeListener(new CompoundButton.OnCheckedChangeListener() {
                    public void onCheckedChanged(CompoundButton buttonView, boolean isChecked) {
                        refreshVisibility();
                    }
                });
                optionValues.add(value);
                fs.checks.add(cb);
                fs.checkValues.add(value);
                addViewToField(fs, cb);
            }
        }
        if (fs.def.optBoolean("custom", false)) {
            fs.customEdit = Ui.edit(ctx, "Свой вариант (через запятую)", InputType.TYPE_CLASS_TEXT);
            fs.customEdit.setSingleLine(true);
            ArrayList<String> extras = new ArrayList<String>();
            for (String value : initial) {
                if (!optionValues.contains(value)) {
                    extras.add(value);
                }
            }
            if (extras.size() > 0) {
                StringBuilder sb = new StringBuilder();
                for (int i = 0; i < extras.size(); i++) {
                    if (i > 0) {
                        sb.append(", ");
                    }
                    sb.append(extras.get(i));
                }
                fs.customEdit.setText(sb.toString());
            }
            attachVisibilityWatcher(fs.customEdit);
            addViewToField(fs, fs.customEdit);
        }
    }

    private static List<String> toStringList(Object value) {
        ArrayList<String> result = new ArrayList<String>();
        if (value instanceof JSONArray) {
            JSONArray arr = (JSONArray) value;
            for (int i = 0; i < arr.length(); i++) {
                String s = arr.optString(i, "");
                if (s.length() > 0) {
                    result.add(s);
                }
            }
        } else if (value instanceof Collection) {
            for (Object item : (Collection<?>) value) {
                if (item != null) {
                    result.add(String.valueOf(item));
                }
            }
        } else if (value instanceof String && ((String) value).length() > 0) {
            result.add((String) value);
        }
        return result;
    }

    private void buildExternal(final FieldState fs, JSONObject f) {
        final String url = f.optString("url", "");
        addViewToField(fs, Ui.text(ctx, fs.label, 14, Ui.COLOR_TEXT, true));
        String description = f.optString("description", "").trim();
        if (description.length() > 0) {
            addViewToField(fs, Ui.text(ctx, description, 12, Ui.COLOR_MUTED, false));
        }
        if (url.length() == 0) {
            return;
        }
        TextView link = Ui.text(ctx, url, 12, Ui.COLOR_BLUE, false);
        addViewToField(fs, link);
        Button open = Ui.button(ctx, "Открыть ссылку");
        open.setTextSize(12);
        open.setOnClickListener(new OnClickListener() {
            public void onClick(View v) {
                try {
                    Uri uri = Uri.parse(url);
                    String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase();
                    if (!"http".equals(scheme) && !"https".equals(scheme)) {
                        Toast.makeText(ctx, "Ссылку можно открыть только http/https", Toast.LENGTH_SHORT).show();
                        return;
                    }
                    ctx.startActivity(new Intent(Intent.ACTION_VIEW, uri));
                } catch (Throwable t) {
                    Toast.makeText(ctx, "Не удалось открыть ссылку", Toast.LENGTH_SHORT).show();
                }
            }
        });
        addViewToField(fs, open);
    }

    // ------------------------------------------------------------- values
    private Object fieldRawValue(FieldState fs) {
        if ("boolean".equals(fs.type)) {
            return fs.boolBox != null ? Boolean.valueOf(fs.boolBox.isChecked()) : null;
        }
        if ("external".equals(fs.type)) {
            return null;
        }
        if ("number".equals(fs.type) || "integer".equals(fs.type)) {
            if (fs.edit == null) {
                return null;
            }
            String s = fs.edit.getText() == null ? "" : fs.edit.getText().toString().trim();
            if (s.length() == 0) {
                return null;
            }
            try {
                return "integer".equals(fs.type) ? (Object) Long.valueOf(Long.parseLong(s)) : (Object) Double.valueOf(Double.parseDouble(s));
            } catch (NumberFormatException e) {
                return s;
            }
        }
        if ("multiselect".equals(fs.type)) {
            return collectMultiselect(fs);
        }
        // string (with options and/or custom input)
        if (fs.radios != null) {
            String selected = "";
            int checkedId = fs.radios.getCheckedRadioButtonId();
            if (checkedId != -1) {
                String val = fs.radioValues.get(checkedId);
                if (val != null) {
                    selected = val;
                }
            }
            if (fs.customEdit != null) {
                String custom = fs.customEdit.getText() == null ? "" : fs.customEdit.getText().toString().trim();
                if (custom.length() > 0) {
                    selected = custom;
                }
            }
            return selected;
        }
        if (fs.edit != null) {
            return fs.edit.getText() == null ? "" : fs.edit.getText().toString().trim();
        }
        return "";
    }

    private ArrayList<String> collectMultiselect(FieldState fs) {
        ArrayList<String> result = new ArrayList<String>();
        for (int i = 0; i < fs.checks.size(); i++) {
            if (fs.checks.get(i).isChecked()) {
                String value = fs.checkValues.get(i);
                if (!result.contains(value)) {
                    result.add(value);
                }
            }
        }
        if (fs.customEdit != null) {
            String raw = fs.customEdit.getText() == null ? "" : fs.customEdit.getText().toString();
            String[] parts = raw.split("[,;\\n]");
            for (String part : parts) {
                String value = part.trim();
                if (value.length() > 0 && !result.contains(value)) {
                    result.add(value);
                }
            }
        }
        return result;
    }

    private FieldState fieldByKey(String key) {
        for (FieldState fs : fields) {
            if (fs.key.equals(key)) {
                return fs;
            }
        }
        return null;
    }

    private static boolean valuesEqual(Object got, Object want) {
        boolean wantNull = want == null || want == JSONObject.NULL;
        if (got == null || wantNull) {
            return got == null && wantNull;
        }
        if (got instanceof Number && want instanceof Number) {
            return Double.compare(((Number) got).doubleValue(), ((Number) want).doubleValue()) == 0;
        }
        if (got instanceof Boolean || want instanceof Boolean) {
            return String.valueOf(got).equalsIgnoreCase(String.valueOf(want));
        }
        if (got instanceof Collection) {
            return false;
        }
        return String.valueOf(got).equals(String.valueOf(want));
    }

    private void refreshVisibility() {
        for (FieldState fs : fields) {
            boolean visible = !fs.staticHidden;
            if (visible) {
                JSONArray when = fs.def.optJSONArray("when");
                if (when != null) {
                    for (int i = 0; i < when.length(); i++) {
                        JSONObject cond = when.optJSONObject(i);
                        if (cond == null) {
                            continue;
                        }
                        String refKey = cond.optString("key", "");
                        String op = cond.optString("op", "eq");
                        Object want = cond.opt("value");
                        FieldState ref = fieldByKey(refKey);
                        Object got = ref != null ? fieldRawValue(ref) : null;
                        boolean eq = valuesEqual(got, want);
                        if (("eq".equals(op) && !eq) || ("neq".equals(op) && eq)) {
                            visible = false;
                            break;
                        }
                    }
                }
            }
            fs.visible = visible;
            fs.box.setVisibility(visible ? View.VISIBLE : View.GONE);
        }
    }

    /** Snapshot current inputs so they survive a rebuild when another form arrives. */
    Map<String, Object> captureValues() {
        LinkedHashMap<String, Object> values = new LinkedHashMap<String, Object>();
        for (FieldState fs : fields) {
            if ("external".equals(fs.type)) {
                continue;
            }
            Object value = fieldRawValue(fs);
            if (value != null) {
                values.put(fs.key, value);
            }
        }
        return values;
    }

    private JSONObject collectAnswer() {
        errorView.setVisibility(View.GONE);
        errorView.setText("");
        JSONObject answer = new JSONObject();
        try {
            for (FieldState fs : fields) {
                if (!fs.visible) {
                    if (fs.staticHidden && !"external".equals(fs.type)) {
                        Object def = fs.def.opt("default");
                        if (def != null && def != JSONObject.NULL) {
                            answer.put(fs.key, def);
                        }
                    }
                    continue;
                }
                putAnswer(fs, answer);
            }
        } catch (ValidationError e) {
            showError(e.getMessage());
            return null;
        } catch (Throwable t) {
            showError("Ошибка формы: " + t.getClass().getSimpleName());
            return null;
        }
        return answer;
    }

    private void putAnswer(FieldState fs, JSONObject answer) throws Exception {
        if ("external".equals(fs.type)) {
            return;
        }
        if ("boolean".equals(fs.type)) {
            answer.put(fs.key, fs.boolBox != null && fs.boolBox.isChecked());
            return;
        }
        if ("number".equals(fs.type) || "integer".equals(fs.type)) {
            String s = fs.edit == null || fs.edit.getText() == null ? "" : fs.edit.getText().toString().trim();
            if (s.length() == 0) {
                if (fs.required) {
                    throw new ValidationError("Укажите: " + fs.label);
                }
                return;
            }
            double numeric;
            long integerValue = 0;
            if ("integer".equals(fs.type)) {
                try {
                    integerValue = Long.parseLong(s);
                } catch (NumberFormatException e) {
                    throw new ValidationError("Введите целое число: " + fs.label);
                }
                numeric = (double) integerValue;
            } else {
                try {
                    numeric = Double.parseDouble(s);
                } catch (NumberFormatException e) {
                    throw new ValidationError("Введите число: " + fs.label);
                }
                if (Double.isNaN(numeric) || Double.isInfinite(numeric)) {
                    throw new ValidationError("Введите число: " + fs.label);
                }
            }
            checkRange(fs, numeric);
            if ("integer".equals(fs.type)) {
                answer.put(fs.key, integerValue);
            } else {
                answer.put(fs.key, numeric);
            }
            return;
        }
        if ("multiselect".equals(fs.type)) {
            ArrayList<String> values = collectMultiselect(fs);
            int minItems = fs.def.has("minItems") && !fs.def.isNull("minItems")
                    ? fs.def.optInt("minItems", 0) : (fs.required ? 1 : 0);
            int maxItems = fs.def.has("maxItems") && !fs.def.isNull("maxItems")
                    ? fs.def.optInt("maxItems", Integer.MAX_VALUE) : Integer.MAX_VALUE;
            if (fs.required && values.isEmpty()) {
                throw new ValidationError("Выберите вариант: " + fs.label);
            }
            if (values.size() < minItems) {
                throw new ValidationError("Выберите минимум " + minItems + ": " + fs.label);
            }
            if (values.size() > maxItems) {
                throw new ValidationError("Можно выбрать не больше " + maxItems + ": " + fs.label);
            }
            if (values.isEmpty()) {
                return;
            }
            JSONArray arr = new JSONArray();
            for (String value : values) {
                arr.put(value);
            }
            answer.put(fs.key, arr);
            return;
        }
        // string
        Object raw = fieldRawValue(fs);
        String value = raw == null ? "" : String.valueOf(raw).trim();
        if (value.length() == 0) {
            if (fs.required) {
                throw new ValidationError("Заполните: " + fs.label);
            }
            return;
        }
        if (fs.def.has("minLength") && !fs.def.isNull("minLength")) {
            int minLength = fs.def.optInt("minLength", 0);
            if (value.length() < minLength) {
                throw new ValidationError("Слишком короткий ответ: " + fs.label + " (минимум " + minLength + " симв.)");
            }
        }
        if (fs.def.has("maxLength") && !fs.def.isNull("maxLength")) {
            int maxLength = fs.def.optInt("maxLength", 0);
            if (maxLength > 0 && value.length() > maxLength) {
                throw new ValidationError("Слишком длинный ответ: " + fs.label + " (максимум " + maxLength + " симв.)");
            }
        }
        String pattern = fs.def.optString("pattern", "");
        if (pattern.length() > 0) {
            try {
                if (!Pattern.compile(pattern).matcher(value).find()) {
                    throw new ValidationError("Неверный формат: " + fs.label);
                }
            } catch (PatternSyntaxException ignored) {
                // Bad regex from the server: accept the answer rather than blocking it.
            }
        }
        answer.put(fs.key, value);
    }

    private void checkRange(FieldState fs, double value) throws ValidationError {
        if (fs.def.has("minimum") && !fs.def.isNull("minimum")) {
            double min = fs.def.optDouble("minimum");
            if (!Double.isNaN(min) && value < min) {
                throw new ValidationError("Минимум для «" + fs.label + "»: " + numberText(fs.def.opt("minimum")));
            }
        }
        if (fs.def.has("maximum") && !fs.def.isNull("maximum")) {
            double max = fs.def.optDouble("maximum");
            if (!Double.isNaN(max) && value > max) {
                throw new ValidationError("Максимум для «" + fs.label + "»: " + numberText(fs.def.opt("maximum")));
            }
        }
    }

    private void showError(String message) {
        errorView.setText(message);
        errorView.setVisibility(View.VISIBLE);
    }

    private void confirmCancel() {
        Ui.dialogBuilder(ctx)
                .setTitle("Отменить вопрос?")
                .setMessage("Агент получит отмену и продолжит без вашего ответа.")
                .setPositiveButton("Да, отменить", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface dialog, int which) {
                        listener.onCancel(formId);
                    }
                })
                .setNegativeButton("Назад", null)
                .show();
    }
}
