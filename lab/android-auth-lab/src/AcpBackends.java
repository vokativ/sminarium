package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * The backends a device offers, from {@code GET /gw/v1/info} {@code backends} (docs/ACP.md section 12): the app's own job server ({@code app},
 * prefix {@code /v1}) and Linux mode ({@code vm}, prefix {@code /vm/v1}, with whether the app has enrolled with agentd). A device that does not
 * send the field is an older build with the app backend alone.
 *
 * A {@code vm} entry counts only when it carries {@code "supported": true} (the JSON boolean): the device itself has confirmed it can run
 * Linux mode. Without it (missing, false, null, a string, an older build's unconditional entry, {@code enrolled} or not) the entry is dropped
 * here, so no screen has anything about Linux mode to show: no choice, no setup note, no wording. Nothing is guessed from this phone.
 */
final class AcpBackends {
    static final class Backend {
        final String id, prefix;
        final boolean enrolled;

        Backend(String id, String prefix, boolean enrolled) { this.id = id; this.prefix = prefix; this.enrolled = enrolled; }

        boolean isVm() { return AcpLink.VM.equals(id); }
    }

    private AcpBackends() { }

    static List<Backend> parse(Map<String, Object> info) {
        List<Backend> out = new ArrayList<>();
        for (Map<String, Object> entry : AcpValues.maps(info == null ? null : info.get("backends"))) {
            String id = AcpValues.str(entry, "id");
            if (!AcpLink.APP.equals(id) && !AcpLink.VM.equals(id)) continue; // a backend this app does not know is not offered
            if (AcpLink.VM.equals(id) && !Boolean.TRUE.equals(entry.get("supported"))) continue; // Linux mode the device has not confirmed is not offered
            out.add(new Backend(id, AcpValues.str(entry, "prefix"), AcpLink.APP.equals(id) || AcpValues.bool(entry, "enrolled", false)));
        }
        if (out.isEmpty()) out.add(new Backend(AcpLink.APP, "/v1", true));
        return out;
    }

    /** The backends the phone can use now: Linux mode only when it is enrolled. */
    static List<Backend> usable(List<Backend> all) {
        List<Backend> out = new ArrayList<>();
        for (Backend backend : all) if (backend.enrolled) out.add(backend);
        return out;
    }

    /** True if the device confirmed Linux mode ({@code supported: true}) in this answer. */
    static boolean offersLinux(List<Backend> all) {
        for (Backend backend : all) if (backend.isVm()) return true;
        return false;
    }

    /** True if the device confirmed Linux mode but the app is not enrolled: the chooser says what to do on the device instead of hiding it. */
    static boolean vmNeedsSetup(List<Backend> all) {
        for (Backend backend : all) if (backend.isVm() && !backend.enrolled) return true;
        return false;
    }
}
