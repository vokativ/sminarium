# Linux VM mode (research, 16 October 2026)

Basis for the Linux mode work (the first branch, `spike/linux-vm`, is merged; results in [LINUX_VM_SPIKE.md](LINUX_VM_SPIKE.md)). **Owner decisions:**
- **one app** (amended by D39, 29 October 2026: one **host app** on the spare device, next to the separate client app; Linux mode stays an option offered inside it, not an app of its own, which D39 does not touch), which recognizes devices that have Google's Linux VM and offers a "Linux mode" on them;
- **stock retail firmware only.** People who change firmware have their own solutions.

## Where this fits

Linux mode is the optional second backend, not the main product. The regular app (`lab/android-auth-lab`) is the primary path and runs on Android 11 to 14, where most target devices are; see [LINUX_ENVIRONMENT.md](LINUX_ENVIRONMENT.md) for how that bundled Termux-derived environment works and compares to both desktop Linux and this VM backend. Linux mode is for the few devices that have Google's Linux VM (Android 15 and later with AVF, stock firmware; [MIN_ANDROID_VERSION.md](MIN_ANDROID_VERSION.md)). Both backends answer the same job API ([JOB_API.md](JOB_API.md)) and run the same tasks and PASS rule (TESTING.md). The app never depends on the VM: it works with the Terminal app absent or stopped. **Parked since 19 November 2026 (D68, D69):** Linux mode is kept working and gets no new features; the owner. The probes behind that choice are in HARDENING_BACKLOG.md §38, with the one-paste setup it would need if it is revived.

## What it is

Android 15/16 ships a **Terminal** app (`com.android.virtualization.terminal`) that runs a real Debian VM on the Android Virtualization Framework (AVF). The user turns it on in **Developer options → Linux development environment**. Inside the VM:
- the official Linux builds of the harnesses run unmodified; a published guide runs Anthropic's official Claude Code installer;
- `apt` provides everything (pandas, matplotlib, LibreOffice …);
- Android's exec restrictions do not apply.

Our app cannot create or control the VM: the APIs need `MANAGE_VIRTUAL_MACHINE` and `USE_CUSTOM_VIRTUAL_MACHINE`, which are for system apps only. It can:
- start the Terminal app with its normal launch intent (`getLaunchIntentForPackage`). The `android.virtualization.VM_TERMINAL` action no longer exists on Android 17 (tested; see [LINUX_VM_SPIKE.md](LINUX_VM_SPIKE.md));
- talk to software inside the VM over ports the user allows in the Terminal app's **Port control**.

## Devices (stock firmware)

From the r/androidterminal community wiki and threads (saved by the owner, 16 October 2026), Android Authority, and our own tablet:

| Device | Chip | Notes |
|---|---|---|
| **Pixel 6 / 6a / 6 Pro, 7 / 7a / 7 Pro, 8 / 8a / 8 Pro, 9 / 9a / 9 Pro / 9 Pro Fold, 10 / 10 Pro / 10 Pro XL / 10 Pro Fold, Pixel Fold, Pixel Tablet** | Google Tensor | Standard. Terminal since the March 2025 update (Android 15 QPR2). **Verified on our Pixel Tablet.** Pixel 10a and 11 series are Tensor too (codenames below); not yet in the community list |
| Galaxy Tab S11 | MediaTek Dimensity 9400+ | First MediaTek device known to work (One UI 8 / Android 16). DeX and display output make it a desktop. Graphical apps reported through X11 forwarding |
| Galaxy Z Flip 7 | Exynos 2500 | Works. The Snapdragon Z Fold 7 does **not** (the Terminal crashes) |
| Galaxy S26 / S26+ | Exynos | **Exynos variant only**; Snapdragon S26 models not supported (March 2026) |
| Galaxy A56 | Exynos 1580 | In the community list |
| Xiaomi 15T / 15T Pro, Xiaomi Tab Mini | MediaTek | After the Android 16 (HyperOS 3) update. Xiaomi's aggressive background killing needs its battery settings relaxed ([dontkillmyapp.com/xiaomi](https://dontkillmyapp.com/xiaomi)) |
| Vivo X300 Pro | MediaTek Dimensity 9500 | Works, but the Developer-options toggle is missing: it needs a computer once, `adb shell pm enable com.android.virtualization.terminal` |
| Other Dimensity 9500 phones (OnePlus, Oppo, Honor, Vivo) | MediaTek | The chip supports it; vendors' firmware decides. No reports yet |
| Snapdragon phones | Qualcomm | **Not supported on stock firmware**: Qualcomm exposes only protected VMs, and the Terminal needs non-protected VMs |
| Budget chips (for example Unisoc T615) | — | The Terminal may install but fails to start (missing VM features) |

**Implications for detection:**
- The model list (step 1 below) stays Pixel-only, by codename; other brands vary even within one model name (Exynos versus Snapdragon variants), so they go straight to the capability checks.
- A device with the Terminal installed but **disabled and no Developer-options toggle** (Vivo) needs the one-time `adb` step. Show that as an "advanced" path with instructions, not as unsupported.
- Inside the VM people also run **Docker/Podman** (the VM brings its own kernel), which is useful for agent sandboxes later.

## Detecting support reliably

**Layered check (owner's suggestion, 16 October 2026):** a model list first, for clear messages even on devices that are not updated; then the capability checks below, which decide.

1. **Model list (first check).** `Build.MANUFACTURER == "Google"` and `Build.DEVICE` (the codename, which never changes) in the Tensor Pixel list, taken from Google's own [factory images page](https://developers.google.com/android/images):

   | Codename | Device |
   |---|---|
   | `oriole`, `raven`, `bluejay` | Pixel 6, 6 Pro, 6a |
   | `panther`, `cheetah`, `lynx` | Pixel 7, 7 Pro, 7a |
   | `felix` | Pixel Fold |
   | `tangorpro` | Pixel Tablet |
   | `shiba`, `husky`, `akita` | Pixel 8, 8 Pro, 8a |
   | `tokay`, `caiman`, `komodo`, `comet`, `tegu` | Pixel 9, 9 Pro, 9 Pro XL, 9 Pro Fold, 9a |
   | `frankel`, `blazer`, `mustang`, `rango`, `stallion` | Pixel 10, 10 Pro, 10 Pro XL, 10 Pro Fold, 10a |
   | `cubs`, `grizzly`, `kodiak`, `yogi` | Pixel 11, 11 Pro, 11 Pro XL, 11 Pro Fold |

   - **Listed model, Terminal app not installed:** "Your Pixel supports Linux mode after a system update (Settings → System → Software updates)."
   - **Unlisted model:** fall through to step 2, so new or non-Google devices (such as the Exynos Galaxy S26) work without an app update.
2. **Capability checks (decide).** All must pass:

Android's own Settings shows "Linux development environment" only if **all** of these hold (AOSP `LinuxTerminalPreferenceController.isAvailable()`):
1. the Terminal app package is installed (looked up including disabled packages);
2. total RAM ≥ 4 GB;
3. primary storage ≥ 16 GB;
4. the VM service reports `CAPABILITY_NON_PROTECTED_VM`.

Our app can check the same facts without system APIs. Verified with the tools lab's `vmprobe` action, from an ordinary app on the tablet (`untrusted_app_34`, Android 17); result `linux_mode_possible: true`, `linux_mode_ready: false` (Terminal not yet turned on):

| Check | How (public API) | Tablet |
|---|---|---|
| AVF present | `PackageManager.hasSystemFeature("android.software.virtualization_framework")` | yes |
| Non-protected VMs | system property `ro.boot.hypervisor.vm.supported == "1"`, readable by apps (`getprop`) | `1` |
| Terminal installed | `getPackageInfo("com.android.virtualization.terminal", MATCH_DISABLED_COMPONENTS)`; needs a `<queries>` entry | installed, disabled until the user turns it on |
| Already turned on | `ApplicationInfo.enabled` of that package | not yet (at the time of this probe, 16 October 2026; the Terminal has been on since) |
| RAM / storage | `ActivityManager.MemoryInfo.totalMem` ≥ 4 GB; storage ≥ 16 GB | 7.6 GB / 110 GB |

If all of these pass, show "Linux mode" with the illustrated setup steps. If the Terminal is installed but disabled, the first step is the Developer options toggle.

**To confirm on a device without support:** that `ro.boot.hypervisor.vm.supported` is what the VM service reports as `CAPABILITY_NON_PROTECTED_VM`. A Snapdragon phone should show `protected_vm.supported=1` and `vm.supported` unset.

## Known behaviour to test in the spike, and setup requirements

- **Setup must switch on and check "Disable child process restrictions"** (Developer options, next to the Linux toggle; owner decision, 16 October 2026). Without it Android can kill the VM's process when the Terminal is not in front and the VM uses more than 25% CPU. Check: `scripts/tablet adb shell getprop persist.sys.fflag.override.settings_enable_monitor_phantom_procs` prints `false` when it is on. `settings get global settings_enable_monitor_phantom_procs` and `device_config get activity_manager max_phantom_processes` both return `null` on Android 17 `CP3A.261005.002.A1` (read 17 October 2026), so `getprop` is the only way to see the flag. Details and dates: [LINUX_VM_SPIKE.md](LINUX_VM_SPIKE.md#disable-child-process-restrictions).
- **Keep awake** (Terminal → Settings → Advanced, up to 1 day) keeps the VM running with the screen off.
- The VM stops if the Terminal task is swiped away (`stopWithTask`).
- Memory is adjustable up to about two-thirds of RAM.
- Mobile data must be enabled in the app.
- An unclean shutdown marks the disk as damaged.
- The VM's IP changes on every boot; port forwarding goes to localhost only.

## Notice and one tap (area 3, built 21 October 2026)

private Issue #35 (closed; leftovers in #43). Built and merged 21 October 2026 (private PR #53). The plan of 19 October 2026 is in git (`git show 769cb08:docs/NEXT_AREAS.md`, area 3); the outages behind it: HARDENING_BACKLOG.md §21. The app now notices when Linux mode stops answering, says so once, and the tap opens the Terminal app. A laptop's shell would not need this; the aim is only that Linux mode never fails silently. Nothing here restarts anything: the app never starts, stops, restarts or force-stops the Terminal app by itself.

**The switch.** The watch is on only while "Linux mode watch" is on. It lives in device-protected storage like Always on (`LinuxMode`, prefs file `linuxmode`) and is **off by default in the lab**; the product turns it on for Linux-mode users (area 4 has the screen for it). Until then the lab activity sets it: `adb shell am start -n com.vokativ.phoneagent.authlab/.AuthLabActivity --es action linuxmode --es linuxmode on|off|status` (under `scripts/tablet`). `status` prints the status record to the view and to logcat tag `PhoneAgent`, with `linux_mode_launch_target`, the component a tap opens. The watch runs while `AgentService` is up, so Always on must be on too (`AgentService.onStartCommand` starts it, `onDestroy` stops it). With the switch off: no probe, no notice, and health says `linux_mode: off` and nothing else about it.

**Only on a device that supports Linux mode (7 November 2026, `LinuxCapability`).** The watch runs, and the notice shows, only when this device's capability is `SUPPORTED`: Android 15+ (SDK 35), the `android.software.virtualization_framework` feature, `ro.boot.hypervisor.vm.supported` equal to `1`, the system Terminal installed (a disabled one counts), total RAM at least 4,000,000,000 bytes and total data storage at least 16,000,000,000 bytes: the facts of the probe below, from public APIs only, read off the main thread (`getprop` limited to 3 s) and kept for 60 s (10 s when a fact could not be read). A fact that cannot be read gives `UNKNOWN`, which counts as not supported. There is no brand or model list in this rule (the Pixel list below is background and decides nothing). On a device that is not `SUPPORTED` no probe runs and no notice shows even if the switch is on; the saved switch is kept, the health record says `linux_mode: off`, and the check is asked again every 10 s while the watch's thread runs. The same answer decides whether `GET /gw/v1/info` lists the `vm` backend ([ACP.md](ACP.md) §12).

**How the app tells "Linux mode answers" from "it does not".** The app does not hold agentd's token (it stays inside the VM). It sends an unauthenticated `GET /v1/health` to `127.0.0.1:8765`, the Terminal app's forwarder to agentd. Verified in `lab/linux-vm/agentd/agentd.py` (`Handler.do_GET`, lines 523-527): the first statement is `if not self.authorized(): return`, and `authorized()` answers `401 {"error": "unauthorized"}` for a missing or wrong token before the path is looked at. So a healthy agentd answers `401` and never runs the (slow) health handler.

| What happens on 8765 | Meaning | Counted |
|---|---|---|
| HTTP `401` (or `200`) | agentd answers: Linux mode is up and the forward works | reachable |
| connection refused | nothing listens: the forwarder stopped, or the VM never started | failure |
| connection reset, or closed with no answer | the forwarder is up, the VM or agentd is not | failure |
| no answer within 5 s (one deadline for connect and reads) | something is stuck | failure |
| any other HTTP status (agentd's `503` "no valid token" too) or not HTTP | not agentd, or agentd that cannot run a job | failure |

The app cannot list another app's processes, so it cannot tell "VM dead" from "forwarder dead" (the plan's point). Both are "not reachable". [INFERENCE, not yet seen on the tablet] a forwarder that is up with the VM down closes the connection without an answer.

**Schedule, and why.** One probe when the service starts (and when the switch is turned on), then every **5 minutes** while Linux mode answers. After a failure, the next probe comes after **30 seconds**, and while Linux mode does not answer it keeps probing every 30 seconds. **Two failures in a row** make "not reachable". Reasons:
- A probe is a loopback connect and one request of about 70 bytes: no radio, no wake lock, no alarm, and expected to cost a few milliseconds of CPU (not measured). The interval is therefore chosen for how late the notice may be. 5 minutes puts the worst case at 5 minutes 30 seconds plus two probe timeouts of 5 seconds (the runner allows 370 seconds, which adds 30 seconds of slack), against outages that lasted hours on 17 and 18 October. A laptop user would notice a dead shell within minutes too.
- The 30-second retry rules out one blip, and makes the notice go away soon after the user's tap (the VM takes seconds to start). A phone left with Linux mode off on purpose, but the switch on, does a refused loopback connect every 30 seconds. The battery cost of that, and of the 5-minute probe, is **not measured**; a refused loopback connect is a few system calls, but no battery run was made.
- Timers run on the monotonic clock, which stands still while the CPU is suspended; nothing wakes the CPU for a probe. A suspended phone is probed again after it wakes (a laptop asleep notices nothing either). [INFERENCE, to be seen in the `outage --screen-off` run] The screen being off does not matter: a loopback connection needs no network, and the service is a foreground service.
- One probe at a time: a single scheduler thread, the next probe scheduled after the last one ended; never on the main thread. When the service goes down, the probe in flight is cancelled (its socket is closed, so it ends at once) and its answer is dropped, so an old probe cannot run on beside the first probe of a new start.

**The notice.** On the "Needs you" channel (`AlwaysOn.CHANNEL_NEEDS_YOU`), id 4, posted once per outage (not again for the same outage, even if the user swipes it away, or the process of the app dies, or the wording would change; and not on every probe), removed when a probe answers again, also by a later process of the app. It stays up if the service stops meanwhile (it was true at the last probe). The tap uses `getLaunchIntentForPackage("com.android.virtualization.terminal")` in a `PendingIntent.getActivity`: a normal launch with `NEW_TASK`, which brings the Terminal app to the front or starts it and never clears or restarts its task; a notification's `PendingIntent` may start another app's activity from the background (Android 10 and later). The manifest has a `<queries>` entry for that package (package visibility, Android 11+). The package name is the one the tablet runs (process `u0a266` in the 18 October `killDueToPackageUpdate` log, `soak.py`'s `TERMINAL`). If the Terminal app is not installed or turned off there is no launch intent: the notice then says "Open the Terminal app to …" without a tap target.

| Case | Title | Text |
|---|---|---|
| answered during this boot, not now | Linux mode stopped | Tap to restart. |
| answered before the last restart of the phone, not since (the VM does not start after a reboot until the Terminal app is opened; the first probes after the service starts cover it) | Linux mode is not running | Tap to start it. |
| never answered since the switch was turned on | Linux mode is not reachable | It has not answered since you turned it on. Tap to open the Terminal app. |

The app stores the boot count (`Settings.Global.BOOT_COUNT`) at the last answer, to tell the second row from the first, and the kind of outage already announced (`announced`), both in the same device-protected prefs file as the switch, until an answer clears the outage or the switch changes. A new process of the app after a crash or kill therefore does not announce the same outage again, even if the owner dismissed the notice, and its first answer removes a notice the old process left. Turning the switch on while it is on changes nothing (a running watch keeps its state and schedule); off and then on starts "since you turned it on" over.

**When the notice cannot be shown.** The outage counts as announced only after a post that worked: notifications enabled (`areNotificationsEnabled()`; on Android 13+ that includes the permission), the "Needs you" channel not blocked, and `notify()` not throwing. Otherwise `LinuxMode` calls `LinuxModeWatch.retract()`: nothing is marked or stored, the outage stays pending, and the next failed probe (30 seconds later, while Linux mode is down) tries again, so turning notifications on later, or restarting the app, still shows an ongoing outage. The failure is logged once per reason (`notice_failed` in the event log). A notice the user dismissed was posted successfully, so it stays announced and is not posted again for the same outage. Tests: `LinuxModeWatchCheck.failedPost()`; the Android calls themselves (`areNotificationsEnabled`, channel importance) are not unit-tested and not run on the tablet.

**Health.** `GET /v1/health` `service.linux_mode` is `off`, `unknown` (on, nothing decided yet, or the service is down), `reachable` or `unreachable`; with the switch on also `linux_mode_since` and `linux_mode_failures` ([ALWAYS_ON_SERVICE.md](ALWAYS_ON_SERVICE.md)). Additive and optional ([JOB_API.md](JOB_API.md)).

**What this does not do.**
- No check right before a job: the app has no Linux mode job client yet (area 4); the check will belong to it. Jobs for Linux mode are not queued or refused by this change.
- No restart, no reopening, no foreground-service trick around Google's Terminal app. Whether the tap brings back a stopped forwarder when the Terminal app is already open is not known (HARDENING_BACKLOG.md §21 plan item 2, with the Port control toggle, stays open; so does the forwarder test of #40; both touch the Terminal app and are the owner's).
- No probe while the service is down (Always on off and no session).
- The probe uses `127.0.0.1`. Whether the forwarder also answers there when it listens on IPv6 only is not verified.

**Tests.** Workstation (`python3 -m unittest discover -s lab/android-auth-lab/tests -v`; needs JDK 17): `tests/test_linux_mode_watch.py` compiles `LinuxModeWatch.java` for Java 8 and runs `tests/LinuxModeWatchCheck.java`: the state machine on a fake clock (off, one blip, two failures, no second notice for one outage, recovery, wording by boot, switch off and on, service restart during an outage), a new object built over the stored values (`lastReachableBoot`, `announced`: same outage not announced again, later one announced, first answer clears, switch change forgets it) and the probe against stub servers on loopback (401, 200, 503, not HTTP, refused, reset, closed with no answer, hang, trickle, cancelled during and before the probe), plus outage and recovery on the schedule with the real probe (notice within 5 minutes 30 seconds, cleared within 30 seconds). `tests/test_linux_mode_test.py` drives the device runner through a fake device and VM, and the VM class with scripted ssh replies (a first call that fails or times out, a job list that cannot be read, a stop that is not confirmed: all INCONCLUSIVE, agentd never stopped). Device: `lab/android-auth-lab/linux_mode_test.py off never outage` (and `outage --screen-off`) under `scripts/tablet`: stops agentd inside the VM over ssh (`sudo systemctl stop agentd`, only after reading that no job runs and the unit is active; the stop is confirmed by reading the unit again), never touches the Terminal app. Both ran on the tablet on 21 October 2026 and passed (3 of 3 and the `--screen-off` outage): results: "Results" below. The persistence in `LinuxMode` itself (SharedPreferences) and the overlap of an old and a new probe are not covered by a test: only the decisions and the socket cancel are.

**Runner rules added after review (21 October 2026).** The runner takes an empty notification list as "the notice is gone" only from a `dumpsys notification` that was really read (adb exit code 0 and the service's own text, "Current Notification Manager state" or "Notification List"; [INFERENCE] from AOSP's `dumpImpl`, to be confirmed by the next tablet run), because `Device.notifications()` also returns `[]` when adb fails or times out. The `off` scenario needs at least one such dump, and the wording checks (`not_the_*_wording`) are False for an unreadable dump. Every wait (`wait_notice`, `wait_no_notice`, `wait_state`) takes the time after each read and accepts a success only if the read ended within the limit: a slow `dumpsys` or health read that finishes after the limit is a miss. Tests on a fake clock and a failing adb: `tests/test_linux_mode_test.py` (`WaitTest` and the dump cases of `ScenarioTest`). These rules were added after the tablet runs above; the runner has not been run again since.

**Results (21 October 2026; moved here from NEXT_AREAS area 3 on 4 November 2026).** workstation: `python3 -m unittest discover -s lab/android-auth-lab/tests` 153 tests OK on the final head (JDK 17); APK `ed0334ba…` built. Tablet (Pixel Tablet, Android 17, APK `4f92a0f4`, no quota; run by the orchestrator with a throwaway script, because the Linux VM was down after the morning's reboot and `linux_mode_test.py` needs it up): with the VM down, `linuxmode on` posted "Linux mode is not reachable" (channel `needs_you`, not the "stopped" wording) after 30.9 s; health said `unreachable` with 2 failures; `action=linuxmode status` named `com.android.virtualization.terminal/.new2.ui.MainActivity` as the tap target; the notice was gone after `linuxmode off`; Always on and the notification grant were put back. Later the same day, with the owner having started the VM (first APK `4f92a0f4`; then again on the final head `b477f7b`, APK `ed0334ba…`, after the Greptile fixes; tablet lock held, no quota; results `~/.phone-based-agent-android-lab-auth/results/linux-mode-2026-10-21-{a,b}.jsonl` and `…-{c,d}.jsonl`): **`linux_mode_test.py off never outage` 3 of 3 PASS** (off: no notice while agentd stopped; never: "not reachable" notice, then cleared and reachable again; outage: reachable, agentd stopped, "Linux mode stopped" notice with the Terminal app as tap target, agentd started, notice cleared, reachable again) and **`outage --screen-off` PASS**. The run turned Always on, the watch and the notification grant on, and put all three back. **Not run:** the tap itself, a forwarder stop, a WebView-update kill, a reboot with the watch on.

**Not tested, and not faked** (owner or natural outage only): the Terminal app's forwarder stopping (§21), a WebView update killing the Terminal app and the VM, a reboot (the "not running" wording), and the tap itself (it opens the Terminal app). Stopping agentd looks the same to the app as those three, but it is not the same event.

## Enrollment: the host app gets its own agentd token (built 1 November 2026, workstation-tested)

The paragraph "The app does not hold agentd's token" above stays true for the watch: its unauthenticated `GET /v1/health` still answers `401` (every route but one needs a token). For ACP sessions in Linux mode the app does need a token that is not the VM's root token ([ACP.md](ACP.md) §12). The user runs `sudo agentd-enroll` in the Terminal (installed by `install.sh`); it writes a short-lived offer (the hash of a 12-character code, valid 5 minutes, 0600 root, in `/run/agentd/enroll.json`) and prints the code. The app sends the code to `POST http://127.0.0.1:8765/v1/enroll {"code", "name"}`, the one request without a token. agentd compares hashes in constant time; a wrong code is `401` after one second, five wrong codes remove the offer, and the right code makes a random 128-bit token, stores only its SHA-256 and the name in `/etc/agentd/tokens.d/<id>` and returns the token once. The root token in `/etc/agentd/token` is never shown or sent. `sudo agentd-enroll --list`, `--revoke <id>` and `--all` manage the enrolled clients; `GET /v1/health` shows only their number (`enrolled_clients`). Details and the API: [lab/linux-vm/README.md](../lab/linux-vm/README.md) "Enrollment". Tested on the workstation only (`lab/linux-vm/agentd/tests/test_acp.py`, `lab/client/tests/test_acp_agentd.py`); not run in the VM.

## ACP adapters in the VM (milestone 2, scripts written 1 November 2026, run in the VM since 2 November 2026)

agentd's broker starts each ACP adapter as `agent`, laptop style (D3). `sudo bash lab/linux-vm/install-adapters.sh` (run from the Terminal as the Terminal user; `--dry-run` prints the plan, `--check` compares the installed versions and `/var/lib/agentd/adapters.json` with the pins) installs Node v22 and the pinned `claude-agent-acp` 0.115.1, `codex-acp` 2.13.0 and `pi-acp` 0.0.35, each only after its sha512 matches the pin; it never installs the harnesses themselves. `GET /v1/acp/harnesses` then lists a harness as available only when its adapter, its own command and Node are executable for `agent` (checked as `agent`, cached 5 minutes, `?refresh=1` asks again) and otherwise says in plain words what is missing. Details: [lab/linux-vm/README.md](../lab/linux-vm/README.md).

The broker also keeps a session's settings across a revival (it sets back the model and mode the adapter forgot, before the pending prompt) and starts every session on the harness's recommended model (the cheap test model of each route) unless the create body names one; both are in [docs/ACP.md](ACP.md) and the README above. Whether codex, claude, agy and vibe really ask before they change files in the VM is not measured yet; the broker reports `asks_permission: true` for them and `false` only for Pi. OMP is paused (D65, 16 November 2026) and is not offered in the VM.

**The harnesses at the versions of the 12 November 2026 re-stage (13 November 2026; six then, OMP is paused since 16 November 2026, D65).** Claude Code 2.1.322, Codex 0.167.2, Antigravity 1.5.6, Pi 1.5.2, OMP 18.19.0 (paused, not offered now) and Vibe 3.1.2, each installed the vendor's way and compared with the vendor's own hash; the routes and hashes are in ACP_RESULTS.md §13.9. Newer releases exist and were left out on purpose. The adapters are claude-agent-acp 0.106.0, codex-acp 2.6.0 and pi-acp 0.0.34. Not run in the VM after this change: the job suite and the ACP suite.

**The harnesses and adapters at the versions of the 8 December 2026 re-stage (VM).** Claude Code 2.1.339, Codex 0.174.0, Antigravity 1.5.25, Pi 1.8.0 and Vibe 3.2.1 (latest on PyPI; the app's own Vibe staging was blocked that day), each installed the vendor's way and compared with the vendor's own hash; adapters claude-agent-acp 0.115.1, codex-acp 2.13.0 and pi-acp 0.0.35. Routes, hashes and the kept old builds are in ACP_RESULTS.md §13.10. Not run in the VM after this change: the job suite and the ACP suite.

**Mistral Vibe's sign-in in the VM (13 November 2026).** `vibe --setup` (as `agent`) offers a browser sign-in or an API key. With `BROWSER=/bin/true` the browser route prints no link: Vibe hands the link to the browser command, so to show it, point `BROWSER` at a small script that saves the link to a private file, and delete the script and file afterwards. Twice the browser route then ended "Browser sign-in poll failed" after the owner approved. The API-key route worked: in the session press `m` and paste a key from console.mistral.ai → API Keys; the key lands in `~/.vibe/.env`. Check it by the file's mtime, never by reading it.

**Updating a harness by hand in the VM (OMP 18.11.2 to 18.16.0, 3 November 2026).** The laptop way: download `omp-linux-arm64` from the release, check it with `sha256sum -c --ignore-missing SHA256SUMS.txt`, install it as `/home/agent/.local/bin/omp` and keep the old file as `omp.18.11.2`; nothing else is touched. Claude Code's own background updater is live in the VM: agentd's source sets no `DISABLE_AUTOUPDATER` (grep of `lab/linux-vm`, 4 November 2026; the app's launcher sets it, `HarnessLaunch.java`). It was first noted in OMP's round 4 on private PR #30, 19 October 2026, and not observed running. PRODUCT_PACKAGING.md §6 says harnesses in the VM update through each vendor's own installer.

**Testing `session/fork` in the VM** needs the host's capability flag, set for the test only with a drop-in `/etc/systemd/system/agentd.service.d/fork-test.conf` containing `Environment=AGENTD_ACP_UNSTABLE=fork`; remove it, and the directory, afterwards ([ACP.md](ACP.md) §6.8). A fork test of Codex or Vibe also needs the source session's idle adapter parked first (agentd now does that; 3 November 2026).

**Leftovers of the old adapter layout (3 November 2026).** For a few hours on 3 November the installer (round 4, before the second fix pass) put the adapters with `npm ci` straight into `agent`'s global `/home/agent/.local/lib/node_modules`, a flat tree of the whole lockfile; the lab VM was installed that way once (12:57 UTC). The installer now uses a prefix of its own (`/home/agent/.local/lib/phoneagent-adapters`) and its migration removes from the old place only the three adapter packages, their links and its own `package.json` / `package-lock.json`. The adapters' transitive dependencies stay there: in the lab VM 117 entries, 72 MB, with npm's `.package-lock.json` of that install (listed as `agent` after the migration; `--check` PASS, the adapter commands link into the new prefix). They are left on purpose: nothing proves that a package there was installed by us and not by the user (a removal would have to match name, version and integrity against the old lockfile and check that no remaining package depends on it). They are unused bytes, harmless; a user who never ran that installer version has none. To clear them by hand, as `agent`: compare with `npm ls --all --prefix ~/.local -g` first.

## Sign-in check and the Linux label (13 November 2026, D64)

Inside the VM the agents sign in as on a laptop (D3), and the phone cannot see those sign-ins: `GET /v1/accounts` is the app backend's, and agentd kept no record. So New task listed every Linux-mode agent under "Not sure yet". Now the phone can ask: a **Check** button on each row of that group runs the agent's own sign-in command in the VM (`POST /v1/acp/signins/check`, [ACP.md](ACP.md)), never by itself and never when a screen opens. A result moves the agent up to the signed-in group ("Signed in. Checked just now"), or lists it apart under "Not signed in" with the way forward ("Sign in on Pixel Tablet, then check again."), or says "Couldn't check just now" when the check could not tell (a timeout, a missing command, an unreadable answer): never a guess of "signed out". agentd keeps each agent's last result with its age.

Measured in the VM on 13 November 2026 (Codex 0.167.2, Claude Code 2.1.322, Pi 1.5.2, OMP 18.19.0, Antigravity 1.5.8, Vibe 3.1.2), as the `agent` user (`sudo -iu agent`: `sudo -u agent` keeps the `droid` HOME, and OMP then fails on `/home/droid/.omp/config.yml`): Codex 0.1 s, Claude Code 0.4 to 0.8 s, Pi 0.7 s, OMP 1.5 to 3.2 s, Antigravity 0.7 to 3.5 s (11 s offline), Vibe a file read. Codex, Claude Code and Pi still answered inside a network namespace with no connection, so they make no network call at all. Not exact in one respect: they say a sign-in is stored, not that the provider still accepts it (the same level as the app's own status check). Antigravity, OMP and Vibe have no status command; their checks are work-arounds (model list, usage report, the key line) and are labelled as such in the route's `how`.

The Linux choice of "Where should it run?" is `AcpWording.BACKEND_LINUX` (one constant; "Linux mode on your home device", the owner's choice of 14 November 2026) and carries an "i" button that opens "What is Linux mode?", a short plain text with links to Wikipedia (Virtual machine, Debian, Linux, Agent harness, and Android 16's "Linux terminal" section; English Wikipedia has no Android Virtualization Framework page). It is drawn by `WhereChooser` on New task and on the Import screen, and so only where the device confirmed Linux mode.

## The forwarder leak: the Terminal app's guest agent never reaps its `socat` (found 2 November 2026)

**What happened.** On 2 November 2026 the VM looked hung for about 33 minutes: ssh timed out at the banner, agentd on 8765 did not answer, `crosvm` was alive. The guest was fine. Its journal for that boot (`journalctl -b -1`; boot 13:23:58 UTC, last entry 17:51:09) shows no OOM, no hung task, no kernel warning except one line, and agentd and the ACP scopes kept starting and stopping normally:

```
Nov 02 17:18:07 debian kernel: cgroup: fork rejected by pids controller in /system.slice/linux_vm_manager.service
Nov 02 17:18:07 debian linux_vm_manager[331]: [ERROR linux_vm_manager::debian_service] Failed to launch socatwith port forwarding mode, tcp_port=8765, vsock_port=1656295157, err=Os { code: 11, kind: WouldBlock, message: "Resource temporarily unavailable" }
   … 92 more of the same, one per refused connection: port 8765 every ~10 s until 17:42, then 8022 …
Nov 02 17:49:57 debian linux_vm_manager[331]: [ERROR linux_vm_manager::debian_service] Failed to launch socatwith port forwarding mode, tcp_port=8022, vsock_port=1656295247, err=Os { code: 11, … }
Nov 02 17:50:33 debian linux_vm_manager[331]: [ERROR … tcp_port=8022, vsock_port=1656295248, err=Os { code: 11, … }
Nov 02 17:51:09 debian linux_vm_manager[331]: [ERROR … tcp_port=8022, vsock_port=1656295249, err=Os { code: 11, … }
(boot ends; the next boot's first entry is 17:52:04, linux_vm_manager started 17:52:06, after the Terminal app was restarted)
```

**The cause.** `linux_vm_manager.service` (`/usr/bin/linux_vm_manager`, part of the Terminal app's guest image, not a Debian package) is the guest half of the Terminal app's port forwarder. For every connection that the host forwards in (each ssh login, each HTTP request to agentd; vsock to the guest, then TCP to 127.0.0.1:8022 or :8765) it starts one `socat` as its own child and **never waits for it**. Every finished connection stays a zombie in the unit's cgroup, forever. The unit's `TasksMax` is systemd's default, 15 % of `kernel.threads-max` = **4621** here (`pids.max`). After 4621 connections (this boot: 3 h 54 min of ACP suites with real adapters, ssh logins of the workers and the app's requests) the kernel refuses the next fork (EAGAIN, code 11), no new connection reaches the guest, and the host side only sees a connection that accepts and then says nothing. It lasts until the guest agent restarts (a VM restart); retries do not help and do not make it worse (a failed launch takes no slot). Nothing else was exhausted: the VM held about 200 to 300 live processes (the rest of `ps` was zombies), `ulimit -u` 15405, `pid_max` 4194304, `threads-max` 30811, memory available 2.6 GB or more at the heaviest runs.

**Measured on 2 November 2026, 18:48 to 19:15 UTC** (guest: Debian 13.7, Linux 6.12.93-android16-6-g3a7d1771d492-ab16496487-4k aarch64, systemd 257.13, socat 1.8.0.3, `/usr/bin/linux_vm_manager` 4,581,240 bytes, sha256 `940cce4a2b246a69…`, built 16 October 2026; host: Pixel Tablet `google/tangorpro/tangorpro:17/CP3A.261005.002.A1/16269273:user/release-keys`, security patch 2026-10-05, Terminal app versionCode 37, versionName 17). The zombie count is `ps -e -o stat | grep -c '^Z'`; their parent is `linux_vm_manager` (PID 324); `pids.current` of the unit equals the zombies plus about 17.

| What ran through the forwarder | Connections (= zombies added) |
|---|---|
| 5 × `ssh … true`, then 5 × `curl /v1/health` | +6 and +6 (one each, plus noise) |
| `acp_suite.py --harness pi` (8 tasks, 75 s) | +189 (client side: 182 requests; 79 are events long-polls, 58 snapshots) |
| codex (66 s) / claude (83 s) | +241 / +297 |
| `vm_suite.py --harness pi` 3 tasks | +18 |
| create, one turn in three, delete of a fake-agent session (`test-acp`), 100 times | about 6.7 per cycle (+700) |
| 40 parallel ssh logins | +42; 9 of the 40 were refused by sshd's own `MaxStartups` (10:30:100), not by the forwarder |

After about 1.3 hours of VM time and these runs the unit held 2401 tasks (2384 zombies), 52 % of 4621. At the rate of the ACP suites (about 2.4 connections a second) the limit is 32 minutes away. Nothing in the guest or the Terminal app cleans them up: the count only ever grew in this boot.

**Reproduce** (takes a minute, on a VM nobody else is using): `sudo systemctl show -p MainPID --value linux_vm_manager` gives the PID; then from the workstation `adb forward tcp:8765 tcp:8765` and `for i in $(seq 200); do curl -s -o /dev/null -H "Authorization: Bearer $(cat ~/.config/phone-based-agent/vm/agentd-token)" http://127.0.0.1:8765/v1/health; done`. Before and after, in the guest: `cat /sys/fs/cgroup/system.slice/linux_vm_manager.service/pids.current` and `ps -e -o ppid=,stat= | awk -v p=<PID> '$1==p && $2 ~ /^Z/' | wc -l`. Both rise by 200 (without the drop-in). A stand-in shows the mechanism without the forwarder: `sudo systemd-run --scope -p TasksMax=20 python3 <script>` where the script starts 60 `/bin/true` and never waits: 19 start, 41 fail with errno 11; the same with `signal.signal(SIGCHLD, SIG_IGN)` first: 60 start, `pids.current` 1.

**The workaround, and what it changed on the VM.** A systemd drop-in starts the same binary with SIGCHLD ignored (inherited over `exec`), so the kernel reaps each child at once: `lab/linux-vm/agentd/agentd-forwarder-fix` (installed to `/usr/local/sbin/agentd-forwarder-fix` by `install.sh`) writes `/etc/systemd/system/linux_vm_manager.service.d/sigchld-ignore.conf`:

```
[Service]
ExecStart=
ExecStart=/usr/bin/python3 -S -c "import os, signal; signal.signal(signal.SIGCHLD, signal.SIG_IGN); os.execv('/usr/bin/linux_vm_manager', ['/usr/bin/linux_vm_manager'])"
```

Applied on the tablet's VM at 19:09:52 UTC after the VM tasks of the other workers had ended (it is the only change to Google's side: the drop-in, one `daemon-reload`, one restart of `linux_vm_manager.service`; the unit file and the binary are untouched). The restart dropped ssh and agentd for about 4 s. Then: zombies 2383 → 0, `SigIgn` of the new process `0000000001011000` (bit 16 = SIGCHLD), `pids.current` 17; **250 further connections (220 `curl /v1/health` in 8 parallel, 30 ssh in 5 parallel) left the zombie count at 0 and `pids.current` at 17**. Side effects seen: the journal tags the unit `python3[pid]` instead of `linux_vm_manager[pid]` (the identifier comes from the first process), and once, at start, `[ERROR … debian_service] Failed to wait for log streaming child process: Os { code: 10, … "No child process" }` for the `tail /var/log/syslog` it starts on a file this image does not have (it exits at once anyway, and the journald and dmesg streams went on). No other message, ports 8022, 8765 and 9222 re-registered as at every start.

**Runbook.** `sudo agentd-forwarder-fix check` (exit 0 installed, 1 not installed, 3 unit unreadable; prints the unit's tasks, limit and zombie children), `install` (idempotent, restarts nothing), `restart` (refuses while an agentd job or ACP scope runs; `--force` overrides; drops the forwards for 10 to 30 s), `uninstall` (removes the drop-in; the running process keeps the setting until it restarts). `install.sh <token> [--restart-forwarder]` runs `install` always and `restart` only with the flag. agentd's `GET /v1/health` carries `vm_forwarder: {readable, tasks, tasks_max, zombies, mitigation_installed, warning}`; `warning` is plain words from half of the limit on. It is the same fault if the VM looks hung while agentd's own journal is quiet: look for the kernel line above, and if the fix is not installed, restart the Terminal app (D46) and install it. The restart that worked on 3 November 2026, after the forwarder stopped answering on both ports although `agentd-forwarder-fix check` was clean (17 of 4621 tasks): `adb shell am force-stop com.android.virtualization.terminal`, then `adb shell monkey -p com.android.virtualization.terminal -c android.intent.category.LAUNCHER 1`. The VM was back in under 30 s (uptime 0 min: a fresh boot, the disk untouched); a launcher intent alone did not bring it back that time. `am start …MainActivity` does not exist on this build (observed 2 November 2026).

**Whose fault.** The bug is in Google's guest agent (it never waits for a child it started); it is not ours: agentd, the broker, the clients and the app only open ordinary connections, and the same would happen to any heavy user of the Terminal app's forwarder. Per D20 this is the test that shows it: a stand-in with the same cgroup limit reproduces the EAGAIN (errno 11), the real unit's cgroup holds the zombie children of `linux_vm_manager` itself, and the same binary with SIGCHLD ignored does not leak. The owner decides whether to file a report with Google. The drop-in is guest-side configuration of the Terminal VM; nothing else of Google's services was changed. The earlier forwarder outages of 17 and 18 October (HARDENING_BACKLOG.md §21) had a different signature (no listener on the ports, and a WebView update killing the app) and are not explained by this.

**Connection volume of our clients.** Every request is its own connection: agentd answers HTTP/1.0 and closes (`agentd.py` `Handler`), `PhoneListener.java:554-563` opens a new socket to agentd per phone request with `Connection: close`, the Python clients use urllib. The acp_suite of Pi made 176 requests in 74 s: 67 events long-polls (`acpclient.py` Follower, 38 %), 27 snapshots from the runner's `refresh` (`acp_suite.py:539`), 15 `rpc`, the rest under 10 each. In the app, a probe every 5 minutes (`LinuxModeWatch.java:35`, 30 s after a failure, `:37`), a long-poll cycle per phone event stream (`AcpFollower.java:11`, `AcpLink.java:120`), and one connection per enrollment (`AgentdEnrollment.java:106`). With the leak gone this volume costs only a socket each; HTTP/1.1 keep-alive would need the agentd handler, `PhoneListener.relay` and the Python clients to change together and is not done.

Sources:
- [AOSP LinuxTerminalPreferenceController](https://android.googlesource.com/platform/packages/apps/Settings/+/refs/heads/main/src/com/android/settings/development/linuxterminal/LinuxTerminalPreferenceController.java)
- [Terminal app manifest](https://android.googlesource.com/platform/packages/modules/Virtualization/+/refs/heads/main/android/TerminalApp/AndroidManifest.xml)
- [AVF API README](https://android.googlesource.com/platform/packages/modules/Virtualization/+/df3037fc/javalib/README.md)
- [AVF guide, claude-code-android](https://github.com/ferrumclaudepilgrim/claude-code-android/blob/main/docs/avf-guide.md)
- [SamMobile on the S26 Ultra](https://www.sammobile.com/news/galaxy-s26-ultra-may-offer-linux-terminal-support/)
- [Chrome Unboxed on the Terminal's purpose](https://chromeunboxed.com/linux-on-android-google-clarifies-the-new-terminal-apps-purpose/)
