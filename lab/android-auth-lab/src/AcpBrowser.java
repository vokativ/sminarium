package com.vokativ.phoneagent.authlab;

import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.ActivityInfo;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.net.Uri;

import java.util.ArrayList;
import java.util.List;

/**
 * Opens an address in the phone's browser, never inside this app. A plain ACTION_VIEW can hand an https link to a native app-link handler instead of a
 * browser (Custom Tabs without a session keep that routing), so a browser activity is always named: Chrome's when it is a generic web handler, else
 * the others in turn ({@link #view}). Used for the sign-in link of an agent's question, for the web addresses in an agent's answer (D62) and for the
 * privacy policy.
 */
final class AcpBrowser {
    private AcpBrowser() { }

    /** The privacy policy Play asks every app to link to "within your app" (owner's public page, D101; the Licences links carry it beside them). */
    static final String PRIVACY_URL = "https://sminarium.com/privacy/";

    /** Opens the privacy policy in the phone's browser; with no browser, a notice that names the address. */
    static void privacy(Context context) {
        if (!view(context, Uri.parse(PRIVACY_URL))) android.widget.Toast.makeText(context, Wording.privacyNoBrowser(PRIVACY_URL), android.widget.Toast.LENGTH_LONG).show();
    }

    /**
     * True if a browser was started on {@code uri}; false if the phone has none (or none would take it). Only generic web handlers count: an
     * activity whose matched filter takes https links with no host and no path of its own ({@link #generic}); an app that handles only its own
     * domains (or a wildcard of them) is never picked. Chrome's comes first when it is among them (a disabled Chrome is not), then the others in
     * Android's order; each is launched by its own activity until one starts.
     */
    static boolean view(Context context, Uri uri) {
        Intent probe = new Intent(Intent.ACTION_VIEW, Uri.parse(PROBE));
        probe.addCategory(Intent.CATEGORY_BROWSABLE);
        List<ResolveInfo> browsers = new ArrayList<>();
        for (ResolveInfo found : context.getPackageManager().queryIntentActivities(probe, PackageManager.GET_RESOLVED_FILTER)) {
            if (generic(found)) browsers.add(found);
        }
        for (int i = 0; i < browsers.size(); i++) {
            ActivityInfo activity = browsers.get(i).activityInfo;
            if (activity != null && CHROME.equals(activity.packageName)) { browsers.add(0, browsers.remove(i)); break; }
        }
        for (ResolveInfo browser : browsers) {
            ActivityInfo activity = browser.activityInfo;
            if (activity == null) continue;
            Intent intent = new Intent(Intent.ACTION_VIEW, uri);
            intent.addCategory(Intent.CATEGORY_BROWSABLE);
            intent.setClassName(activity.packageName, activity.name);
            try {
                context.startActivity(intent);
                return true;
            } catch (android.content.ActivityNotFoundException | SecurityException next) {
                // this one would not take it: the next browser
            }
        }
        return false;
    }

    /** A browser, not a site's own app: the filter Android matched names no host (authority) and no path, so it takes any https link. */
    static boolean generic(ResolveInfo found) {
        IntentFilter filter = found.filter;
        return found.activityInfo != null && filter != null && filter.countDataAuthorities() == 0 && filter.countDataPaths() == 0;
    }

    private static final String CHROME = "com.android.chrome";
    /** A host no site's app is likely to list (a reserved .invalid name, RFC 2606); {@link #generic} is what keeps a site's app out. */
    private static final String PROBE = "https://browser-probe.invalid/";
}
