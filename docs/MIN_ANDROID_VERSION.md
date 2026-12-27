# Minimum Android version (analysis, 16 October 2026)

For owner discussion. This document sets the minimum from functionality first. Hardware (which phones qualify) follows in §5.

## 1. Recommendation

| | Version | Why |
|---|---|---|
| **Installable minimum (`minSdk`)** | **Android 11 (API 30)** | Everything we need works from here, process-death diagnostics (`ApplicationExitInfo`) arrive in 11, and Termux's Google Play build uses the same floor while running downloaded tools through the system linker |
| **Supported and tested** | **Android 13 and newer** | Must be tested on 13, 14, 15, 16 and 17. Android 12 and 12L also install, but carry the extra "phantom process" risk (§3) |
| **`targetSdk`** | **36 now, 37 next** | Google Play requires API 36 for new apps and updates from 31 August 2026 ([target API requirements](https://developer.android.com/google/play/requirements/target-sdk)) |

The build files use `minSdk` 30 since 20 October 2026 (owner decision, D24). Since 22 November 2026 that is the minimum for the whole app, the phone role included, while there is one app (D73, §6).

Going below Android 11 gains few devices (§4), adds older kernels and unpatched systems, and loses the diagnostics. Moving the floor to 12 or 13 later is easy. Lowering it after launch means new test work.

## 2. What sets the floor

**Our binaries.** Every Bionic (Android-native) binary in the lab APK carries an Android ident note for **API 24** (Android 7.0): Codex, Antigravity, Node, bash, git, curl, ripgrep and `ptyrun`. Claude Code and OMP are musl binaries started through our loader, so they do not depend on the Android API level. Bun, which builds Claude Code and OMP, "runs on kernels as old as 3.10 … with graceful degradation" and recommends 5.6+ ([Bun installation](https://bun.com/docs/installation)). **The binaries do not set the floor.**

**64-bit only.** Codex, Claude Code, Antigravity and OMP ship only `arm64-v8a` builds. Phones that run a 32-bit Android system (many Android Go and budget phones, even with 64-bit CPUs) cannot run them, whatever their version.

**Platform features we use or plan to use:**

| Feature | Needed for | Available from |
|---|---|---|
| Running binaries from the app's native library folder | All harnesses and tools | All versions |
| Play on-demand feature modules (harness downloads) | Packaging | Android 5 (API 21) |
| Foreground service + battery-optimization exemption | Always-on (backlog §10) | Android 8 / 6 |
| `VpnService` limited to our own app | LAN protection (backlog §6) | Android 5 |
| Private DNS status (`LinkProperties.isPrivateDnsActive`) | DNS (backlog §8) | Android 9 (API 28) |
| `DnsResolver` | App-side resolver (backlog §8) | Android 10 (API 29) |
| `ApplicationExitInfo` (why a process died) | Always-on supervision and soak diagnostics | **Android 11 (API 30)** |
| Starting a downloaded binary through `/system/bin/linker64` | Vendor-download route (PRODUCT_PACKAGING.md §3) | Termux on Play does this with `minSdk 30` ([gradle.properties](https://github.com/termux-play-store/termux-apps/blob/main/gradle.properties)); **works on our tablet** (Android 17) and **on Android 11** (OPPO A15s, 24 November 2026: a libc-free PIE in the app's files directory ran through `linker64` from an app process, while starting it directly was refused with `EACCES`; OPPO_A15S.md §3.1). Android 12 to 16 not tried |
| `specialUse` foreground-service type | Required when targeting API 34+ | Android 14 (older versions need no type) |

## 3. Behaviour changes that affect an always-on agent

- **Android 12 (API 31): foreground services cannot be started from the background** unless an exemption applies. The one we use is the user turning off battery optimization for the app ([FGS changes](https://developer.android.com/about/versions/12/foreground-services)). Onboarding must ask for it.
- **Android 12 and later: the "phantom process" limit.** Android watches processes forked by apps and kills them when more than 32 exist (sources disagree whether that is per app or for all apps combined), or when one uses too much CPU in the background ([Termux notes](https://github.com/agnostic-apollo/Android-Docs/blob/master/en/docs/apps/processes/phantom-cached-and-empty-processes.md)). An agent running bash, Node, git, ripgrep and builds can approach this.
  - 12L and later can switch the limit off from developer options, but that is not something to ask of an average user.
  - **Must be measured:** our process counts under real tasks, and whether a foreground service changes the behaviour. On 12/12L/13 this is the main reason they are "install-only" until tested.
- **Android 14 (API 34):** foreground services need a declared type (`specialUse`, with a Play justification).
- **Android 15 (API 35):** some devices use **16 KB memory pages**. All 38 native files in our APK are 16 KB-aligned, but nothing has yet run on a 16 KB arm64 device. The earlier FFmpeg/Pandoc closure failed on a 16 KB emulator.
- **Every version: the app seccomp filter kills newer syscalls with `SIGSYS`** instead of returning `ENOSYS`, so a program's fallback never runs. The allowed list grows with each release (bionic's `SYSCALLS.TXT` and `SECCOMP_ALLOWLIST_*.TXT`): `close_range` from 13, `clone3` and `epoll_pwait2` from 15, `pidfd_send_signal` and `pidfd_getfd` from 12, `landlock_create_ruleset` from 16; `faccessat2`, `openat2`, `fchmodat2`, `rseq`, `io_uring_setup` and `set_robust_list` are killed on all of them. **Measured on Android 11** (OPPO A15s, 24 November 2026, `lab/device-probe` (archived in the private repository, not published), archived 8 December 2026): all of these were killed inside an app process. From the adb shell (no app filter) most of them were missing from the 4.19 kernel (`ENOSYS`), but `pidfd_send_signal`, `set_robust_list`, `bpf` and `keyctl` exist in the kernel and are blocked only by the app filter. So a harness that passes on the tablet (Android 17) can die on Android 11 to 14. Bun had exactly this bug with `close_range` (bun#30766, fixed in Bun 1.4.4, which Claude Code 2.1.322 embeds). Details and the per-release table: OPPO_A15S.md §3.1.
- **Android 15 and 16** refuse to install apps targeting below API 24 (third-party matrix, [bayton.org](https://bayton.org/android/android-minimum-targetsdk-matrix/), not confirmed by Google). This only matters for an old-`targetSdk` sideload build, which the linker route makes unnecessary.

## 4. How many devices each floor covers

Google's distribution data (devices that visited Play, December 2025, via [9to5Google](https://9to5google.com/2026/01/30/android-16-is-on-7-5-of-devices-in-latest-distribution-numbers-update/)):

| Version | Share | Share of devices at or above it |
|---|---|---|
| Android 16 | 7.5% | 7.5% |
| Android 15 | 19.3% | 26.8% |
| Android 14 | 17.2% | 44.0% |
| Android 13 | 13.9% | 57.9% |
| Android 12 | 11.4% | 69.3% |
| **Android 11** | 13.7% | **83.0%** |

StatCounter's web-traffic data for mid-2026 puts Android 16 near 25% and shifts everything newer. The trend is the same. The "spare phone in a drawer" is typically 3–6 years old, which is mostly Android 11–14 by its last update.

**Unverified:** which Android versions still receive Google's monthly security patches in October 2026. A device that runs unattended on the home network, holding subscription tokens, should be patched. That argues for recommending 13+ even if 11 installs.

## 5. Hardware (next discussion)

To measure on the tablet before setting numbers:
- **RAM:** peak resident memory of each harness during the 30-task suite, plus the app and tools. Proposed minimum 4 GB, recommended 6 GB+. **Still not measured** (22 November 2026): these two numbers are a proposal, not a result, and 6 GB is not a rule anywhere. What each RAM line keeps of the common used phones, and how to test a 4 GB device: [ANDROID_CANDIDATE_MODELS.md](ANDROID_CANDIDATE_MODELS.md) "Android 11 and RAM check".
- **Storage:** installed size per harness (about 2× the download, because native libraries are extracted) plus workspaces. Proposed minimum of 3 GB free.
- **64-bit Android system** (`arm64-v8a` in `ro.product.cpu.abilist`).
- **Charging 24/7:** recommend a charge limit (Pixel "Charging optimization" or Samsung "Protect battery") against battery swelling, and show it in onboarding.
- **Test devices to acquire:** one Android 12 or 13 phone (phantom-process limit), one Android 15+ phone with 16 KB pages, and one Samsung phone (aggressive background killing).

## 6. Android 10 and the one app (22 November 2026)

**Decision D73** (owner, 22 November 2026) It amends D24's "Client app minimum Android 10" (29 October 2026), which assumed D39's separate client app; D72 (21 November 2026) made it one app, and one app has one `minSdk`.

What ties the host to Android 11 (found by compiling the app against the Android 10 SDK, 22 November 2026, on private PR #147; the host role itself was not run on Android 10):

1. **`ApplicationExitInfo`** (why the app was stopped), used by always-on supervision and the soak diagnostics (`AlwaysOn.previousExit`): an Android 11 API. This is D24's own reason.
2. **The screen-lock step of the host's first run** (`ScreenLock`) prefers `Settings.ACTION_BIOMETRIC_ENROLL` with `BiometricManager.Authenticators`, both Android 11 APIs. When that screen is missing it already falls back to `ACTION_SET_NEW_PASSWORD` and then `ACTION_SECURITY_SETTINGS`, which Android 10 has, so on Android 10 it would most likely open the older screen (not tried): a wording and test question, not a blocker.
3. **Starting downloaded tools through `/system/bin/linker64`**, the route of the Play modules: works on the tablet (Android 17) and, since 24 November 2026, on a real Android 11 phone (OPPO A15s, `lab/device-probe` (archived in the private repository, not published), archived 8 December 2026, tag `archive/pre-streamline-2026-12-08`; §2 table). On Android 10 it was never tried.

The phone role alone runs on Android 10 with the three small fixes of private PR #147 ([PHONE_CLIENT.md](PHONE_CLIENT.md), "Walked on Android 10 and 12"). In one app, Android 10 would need a base at 29 with the host refused at runtime below 11, a compile check against the Android 10 SDK, and Android 10 test runs; under D73 none of that is done while there is one app, and a split into two apps reopens the question rather than settling it. The API 29 emulator walks that `scripts/plan` lists stay, as a **below-floor compatibility probe** of a copy repacked with `client_repack.py --min-sdk 29`: they show the phone screens still work on Android 10, and they are not a test of the shipped floor. The floor has two separate checks: **the declared value**, read from the unmodified APK's compiled manifest (`aapt2 dump badging <apk>` must show `sdkVersion:'30'`; `play_modules.py` reads the same `android:minSdkVersion` field), which catches a floor that slipped either way; and **installability and runtime on Android 11**, the unmodified APK installed and run on an API 30 image or device. Runs on Android 12 and newer are separate coverage. Neither floor check is in `scripts/plan` today, and no API 30 image is installed on the workstation (22 November 2026: 29, 31 and 37.2 only). The help text of `lab/pba_avd.py --api` and `client_repack.py --min-sdk`, and the d8 comment in `build.py`, still call 29 the (client) minimum after D24; reword them with the next change to those files (left out here so this docs change does not owe the emulator walks).
