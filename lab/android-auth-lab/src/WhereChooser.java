package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.LinearLayout;
import android.widget.RadioButton;

import java.util.ArrayList;
import java.util.List;

/**
 * "Where should it run?" (New task and the import screen): one radio row per backend the phone can use. The Linux-mode row carries the info icon that
 * opens {@link LinuxInfo} (owner, 13 November 2026); it is drawn only because that row is (the device confirmed Linux mode), so nothing about Linux
 * mode shows anywhere else. The rows are kept apart from a RadioGroup so the icon can sit at the end of its row: choosing one clears the others here.
 */
final class WhereChooser {
    interface Listener { void chosen(String backendId); }

    private WhereChooser() { }

    static LinearLayout build(final Activity activity, List<AcpBackends.Backend> backends, String selected, boolean enabled, final Listener listener) {
        LinearLayout list = Ui.column(activity);
        final List<RadioButton> buttons = new ArrayList<>();
        for (AcpBackends.Backend backend : backends) {
            LinearLayout row = Ui.row(activity);
            row.setGravity(android.view.Gravity.CENTER_VERTICAL);
            final RadioButton button = new RadioButton(activity);
            button.setText(AcpWording.backendName(backend.isVm()));
            button.setMinHeight(Ui.dp(activity, 48));
            button.setTag(backend.id);
            button.setEnabled(enabled); // a request in flight belongs to the backend and agent it was made for
            button.setChecked(backend.id.equals(selected));
            buttons.add(button);
            row.addView(button, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
            if (backend.isVm()) {
                row.addView(AcpViews.iconButton(activity, Glyphs.Icon.INFO, AcpWording.LINUX_INFO_BUTTON, new View.OnClickListener() {
                    @Override public void onClick(View view) { LinuxInfo.show(activity); }
                }));
            }
            final String id = backend.id;
            button.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View view) {
                    boolean changed = false;
                    for (RadioButton other : buttons) {
                        boolean mine = other == button;
                        if (!mine && other.isChecked()) changed = true;
                        other.setChecked(mine);
                    }
                    if (changed) listener.chosen(id);
                }
            });
            list.addView(row);
        }
        return list;
    }
}
