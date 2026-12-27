package com.vokativ.phoneagent.backupcontrol;

import android.app.Activity;
import android.os.Bundle;

/** Opened once so the package is no longer in the "stopped" state (Android skips stopped packages when it backs up); shows nothing. */
public final class Open extends Activity {
    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        finish();
    }
}
