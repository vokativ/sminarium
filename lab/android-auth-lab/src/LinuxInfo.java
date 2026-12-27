package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.app.AlertDialog;
import android.net.Uri;
import android.view.View;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

/**
 * The "What is Linux mode?" modal (owner, 13 November 2026: a tooltip that on a tap shows a modal explaining the Debian mode). A short plain text and one link per main term; a link opens in the phone's browser ({@link AcpBrowser}),
 * never inside this app. Shown only from the info icon that sits beside the Linux choice, which exists only where the device offers Linux mode.
 */
final class LinuxInfo {
    private LinuxInfo() { }

    static void show(final Activity activity) {
        LinearLayout column = Ui.column(activity);
        int pad = Ui.dp(activity, 20);
        column.setPadding(pad, pad / 2, pad, 0);
        column.addView(Ui.text(activity, AcpWording.linuxInfoBody(AcpApp.deviceName(activity)), Ui.SP_BODY, Ui.TEXT, false));
        column.addView(Ui.text(activity, AcpWording.LINUX_INFO_MORE, Ui.SP_BODY, Ui.TEXT, true), Ui.wide(activity, 12));
        for (final String[] link : AcpWording.LINUX_INFO_LINKS) {
            View open = Ui.button(activity, Ui.Kind.TEXT_ONLY, link[0], new View.OnClickListener() {
                @Override public void onClick(View view) {
                    if (!AcpBrowser.view(activity, Uri.parse(link[1]))) Toast.makeText(activity, AcpWording.LINUX_INFO_NO_BROWSER, Toast.LENGTH_LONG).show();
                }
            });
            column.addView(open, Ui.wide(activity, 0));
        }
        ScrollView scroll = new ScrollView(activity);
        scroll.addView(column);
        new AlertDialog.Builder(activity).setTitle(AcpWording.LINUX_INFO_TITLE).setView(scroll).setPositiveButton(AcpWording.LINUX_INFO_CLOSE, null).show();
    }
}
