package com.vokativ.phoneagent.authlab;

import android.os.Bundle;
import android.view.View;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;

/**
 * The licences screen (RELEASE_PLAN.md item 6): the programs this app ships, from the notices packaged under assets/licences
 * (lab/android-auth-lab/licences.py writes them from the input locks). A list of components; tap one to read its licence, where
 * its source code is (or where it was downloaded from, when no source is recorded), its source offer where the licence needs one,
 * the packages of a group of npm or Python packages, and the notice its package carried. Not exported. Reached from the first
 * screens and from the client's home and pairing screens. Every word is in {@link Wording}.
 */
public final class LicencesActivity extends BackStepActivity {
    private static final String ROOT = "licences/";
    /** A notice longer than this is cut: the screen has to stay light, and the full text is in the APK. */
    private static final int NOTICE_LIMIT = 262144;
    private ScrollView scroll;
    private LinearLayout content;
    private JSONObject index;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        scroll = new ScrollView(this);
        content = Ui.column(this);
        int pad = Ui.dp(this, 24);
        content.setPadding(pad, pad, pad, pad);
        scroll.addView(content);
        Ui.fitSystemBars(scroll);
        setContentView(scroll);
        try {
            index = new JSONObject(read(ROOT + "index.json", -1));
        } catch (IOException | JSONException error) {
            index = null;
        }
        render();
    }

    /** Back from one licence goes to the list; from the list it leaves. */
    @Override protected void onBackStep() { render(); }

    /** "← Back" at the top: from a licence to the list, from the list out of the screen (R5-04's rule: Back goes to the screen before). */
    private View topBack(final boolean toList) {
        Button button = Ui.button(this, Ui.Kind.TEXT_ONLY, HostWording.BACK_BUTTON, new View.OnClickListener() {
            @Override public void onClick(View view) { if (toList) render(); else finish(); }
        });
        button.setContentDescription(HostWording.BACK);
        button.setPadding(0, 0, Ui.dp(this, 16), 0);
        return button;
    }

    /** A JSON null reads as "null" through optString; every field goes through here. */
    private static String str(JSONObject object, String key) {
        return object == null || object.isNull(key) ? "" : object.optString(key);
    }

    private static String inferred(JSONObject comp) {
        return comp.optBoolean("inferred") ? Wording.LICENCE_INFERRED : "";
    }

    private void render() {
        content.removeAllViews();
        scroll.scrollTo(0, 0);
        backStep(false);
        content.addView(topBack(false), new LinearLayout.LayoutParams(android.view.ViewGroup.LayoutParams.WRAP_CONTENT, android.view.ViewGroup.LayoutParams.WRAP_CONTENT));
        content.addView(Ui.text(this, Wording.LICENCES_TITLE, 24, Ui.TEXT, true), Ui.wide(this, 4));
        JSONArray components = index == null ? null : index.optJSONArray("components");
        if (components == null) {
            content.addView(Ui.text(this, Wording.LICENCES_MISSING, 14, Ui.MUTED, false), Ui.wide(this, 12));
            return;
        }
        content.addView(Ui.text(this, Wording.LICENCES_INTRO, 14, Ui.MUTED, false), Ui.wide(this, 8));
        for (int i = 0; i < components.length(); i++) {
            final JSONObject comp = components.optJSONObject(i);
            if (comp == null) {
                continue;
            }
            String label = Wording.licenceRow(str(comp, "name"), str(comp, "version"), str(comp, "licence")) + inferred(comp);
            content.addView(Ui.button(this, Ui.Kind.TONAL, label, new View.OnClickListener() {
                @Override public void onClick(View view) { detail(comp); }
            }), Ui.wide(this, 8));
        }
    }

    private void detail(JSONObject comp) {
        content.removeAllViews();
        scroll.scrollTo(0, 0);
        backStep(true);
        content.addView(topBack(true), new LinearLayout.LayoutParams(android.view.ViewGroup.LayoutParams.WRAP_CONTENT, android.view.ViewGroup.LayoutParams.WRAP_CONTENT));
        content.addView(Ui.text(this, Wording.licenceRow(str(comp, "name"), str(comp, "version"), str(comp, "licence")) + inferred(comp), 20, Ui.TEXT, true), Ui.wide(this, 4));
        content.addView(Ui.text(this, Wording.licenceLine(str(comp, "licence")) + inferred(comp), 16, Ui.TEXT, false), Ui.wide(this, 12));
        JSONObject source = comp.optJSONObject("source");
        String url = str(source, "url");
        String binary = str(source, "binary_url");
        if (comp.optJSONObject("offer") != null) {
            content.addView(Ui.text(this, Wording.licenceOffer(url.isEmpty() ? null : url), 14, Ui.TEXT, false), Ui.wide(this, 8));
            JSONArray patches = comp.optJSONObject("offer").optJSONArray("patches");
            for (int i = 0; patches != null && i < patches.length(); i++) {
                JSONObject patch = patches.optJSONObject(i);
                content.addView(Ui.text(this, Wording.licencePatch(str(patch, "kind"), str(patch, "file"), str(patch, "sha256"), str(patch, "url")), 14, Ui.TEXT, false), Ui.wide(this, 8));
            }
        } else if (!url.isEmpty()) {
            content.addView(Ui.text(this, Wording.licenceSource(url), 14, Ui.TEXT, false), Ui.wide(this, 8));
        } else if (!binary.isEmpty()) {
            content.addView(Ui.text(this, Wording.licenceDownload(binary), 14, Ui.TEXT, false), Ui.wide(this, 8));
        } else {
            content.addView(Ui.text(this, Wording.LICENCE_NO_ADDRESS, 14, Ui.TEXT, false), Ui.wide(this, 8));
        }
        if ("npm-tree".equals(str(comp, "kind"))) {
            showPackages(str(comp, "name"));
        }
        JSONArray texts = comp.optJSONArray("texts");
        JSONObject shipped = index.optJSONObject("texts");
        for (int i = 0; texts != null && shipped != null && i < texts.length(); i++) {
            String id = texts.optString(i);
            JSONObject text = shipped.optJSONObject(id);
            if (text == null) {
                continue;
            }
            content.addView(Ui.text(this, Wording.licenceText(id), 16, Ui.TEXT, true), Ui.wide(this, 16));
            content.addView(Ui.text(this, readOrMissing(ROOT + "texts/" + str(text, "file")), 12, Ui.MUTED, false), Ui.wide(this, 4));
        }
        String notice = str(comp, "notice");
        content.addView(Ui.text(this, Wording.LICENCE_NOTICE, 16, Ui.TEXT, true), Ui.wide(this, 16));
        content.addView(Ui.text(this, notice.isEmpty() ? Wording.LICENCE_NO_NOTICE : readOrMissing(ROOT + notice), 12, Ui.MUTED, false),
                Ui.wide(this, 4));
        content.addView(Ui.button(this, Ui.Kind.TEXT_ONLY, Wording.LICENCES_BACK, new View.OnClickListener() {
            @Override public void onClick(View view) { render(); }
        }), Ui.wide(this, 16));
    }

    /** The packages of one npm tree or one Python group, from packages.txt (tab-separated: group, name, version, licence). */
    private void showPackages(String group) {
        content.addView(Ui.text(this, Wording.LICENCE_PACKAGES, 16, Ui.TEXT, true), Ui.wide(this, 16));
        content.addView(Ui.text(this, Wording.packageList(readOrMissing(ROOT + "packages.txt"), group), 13, Ui.TEXT, false), Ui.wide(this, 4));
    }

    private String readOrMissing(String path) {
        try {
            return read(path, NOTICE_LIMIT);
        } catch (IOException error) {
            return Wording.LICENCE_NOT_PACKAGED;
        }
    }

    /** Reads an asset as UTF-8, at most {@code limit} bytes (no limit when negative). */
    private String read(String path, int limit) throws IOException {
        try (InputStream in = getAssets().open(path)) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buffer = new byte[65536];
            for (int n = in.read(buffer); n > 0; n = in.read(buffer)) {
                if (limit >= 0 && out.size() + n > limit) {
                    out.write(buffer, 0, limit - out.size());
                    return Wording.licenceTruncated(new String(out.toByteArray(), StandardCharsets.UTF_8));
                }
                out.write(buffer, 0, n);
            }
            return new String(out.toByteArray(), StandardCharsets.UTF_8);
        }
    }
}
