package com.vokativ.phoneagent.authlab;

import java.util.Arrays;
import java.util.LinkedHashSet;
import java.util.Set;

/**
 * Which agents this phone started a sign-in for, per paired device (#140 R6-56, owner, 20 November 2026). Home and the list say "not confirmed" only for an agent
 * in this record whose account the device still reports as unknown. The record holds agent ids only, never a link, code or account name. Plain
 * Java: the phone puts it into SharedPreferences through {@link Store} (tests/HomeRowsCheck.java).
 */
final class SignInStarted {
    interface Store {
        String get(String key);

        void put(String key, String value);
    }

    private final Store store;

    SignInStarted(Store store) { this.store = store; }

    private Set<String> read(String devicePin) {
        String text = devicePin == null ? null : store.get(devicePin);
        Set<String> out = new LinkedHashSet<>();
        if (text != null && !text.isEmpty()) out.addAll(Arrays.asList(text.split(",")));
        return out;
    }

    /** True if a sign-in of {@code harness} was started on this phone with that device. */
    boolean has(String devicePin, String harness) { return harness != null && read(devicePin).contains(harness); }

    /** The sign-in of {@code harness} was started (the device accepted it). */
    void started(String devicePin, String harness) {
        if (devicePin == null || harness == null || harness.isEmpty() || harness.indexOf(',') >= 0) return;
        Set<String> all = read(devicePin);
        if (all.add(harness)) store.put(devicePin, String.join(",", all));
    }

    /** The agent was signed out (docs/PHONE_CLIENT.md 5.5): forget that a sign-in was started, so its card does not say "not confirmed". */
    void forget(String devicePin, String harness) {
        if (devicePin == null || harness == null) return;
        Set<String> all = read(devicePin);
        if (all.remove(harness)) store.put(devicePin, String.join(",", all));
    }
}
