# Play probe (lab only)

A throwaway app that answers, on a real Play install, the questions of PRODUCT_PACKAGING.md §8.8 for the one-app layout (D72): do programs shipped in feature modules land where Android lets an app start them, and how does Play's download behave for "the host core plus the agents you picked, in one go". It is not a harness: no sign-in, no quota. It is never part of a shipped APK, and it never runs on the shared tablet.

- `build.py`: builds `probe.aab` without Gradle (aapt2 proto format, javac, d8, Zig, bundletool 1.18.3, jarsigner), inputs pinned by SHA-256 with their sources in the script; `--fetch` once.
- `src/lab/pbaprobe/ProbeActivity.java`: one activity, driven by `am start` extras; logs JSON lines under the tag `pbaprobe`.
- `native/probe_exec.c`: the fixture program, about 2 KB, one per module as `lib<module>_exec.so`.
- `run_probe.py`: the sequence, `--mode local` (bundletool local testing on a `pba-` emulator) or `--mode play` (installed from Play).
- The package name is one constant, `PACKAGE` in `build.py` (`com.example.pbaprobe`, which Play refuses, so a local build cannot be uploaded by mistake). A Play package name is permanent and can never be reused, so the probe gets its own throwaway name (any valid reversed-domain name you choose; not the product's name, never `com.vokativ.phoneagent.*`), chosen now and independent of the publishing account and the product domain.

## The owner's steps for the real Play probe (one page)

**Reminder before the first upload of the real app (owner, 22 November 2026):** finalize the domain, then the package name (permanent on Play; PRODUCT_PACKAGING.md §8.12). The probe does not wait for it: its package name is throwaway, and it runs now in the personal account (§8.7, answer 3).

What it answers: where Play puts the agents' programs and whether they start; how many consent dialogs one request for the core and two agents shows (two of the three modules are over Play's 150 MB line; a run with no dialog at all is inconclusive for this, so note whether the device was on Wi-Fi or mobile data); what an agent added later asks. It does not answer whether a download goes on after you leave the app (still open). About one evening, most of it waiting.

1. **Use your personal Play developer account** (created in 2025) for the probe, now. The probe does not depend on which account will publish Sminarium (that choice is for the real app, §8.11). Internal app sharing and the internal track have no 12-tester requirement, and a personal account created after 13 November 2023 is not blocked from them (§8.11).
2. **Tell the session the throwaway package name** for the probe (any valid name, for example `<your reversed domain>.pbaprobe` if you own one, or another name you choose; it is used up for good once created, so pick it deliberately). The session then runs `python3 lab/android-play-probe/build.py --play-sizes --name play --package <that name>` and hands you `play.aab` (about 590 MB: incompressible padding so the modules have real-world sizes); its record stays beside it as `play.provenance.json`, untouched by later local builds.
3. **Play Console, Create app:** name "PBA probe" (any), the package name from step 2, app, free; accept the declarations and the Play App Signing terms. Play keeps the signing key; the probe's throwaway upload key stays in `~/.phone-based-agent-probes/android-play-probe/` (internal app sharing re-signs uploads anyway).
4. **Upload to the Internal testing track** (Console: Test and release, Testing, Internal testing: create a release with `play.aab`, add the test Google account to the testers list, open the opt-in link with it). This track has no access requirement, and its bundle shows in App Bundle Explorer, whose Delivery tab gives **Play's own download size per module**: note them before the run, because a dialog count means something only once we know which modules Play counts as over 150 MB (the padding aims at 160 MB, but Play's number decides). Internal app sharing (a link, re-signed uploads, 60 days, up to 100 people) is quicker but does not show those sizes; if it is used, each module's size must come from single-module requests on clean installs instead.
5. **The test device:** either a Play Store emulator the session starts with `lab/pba_avd.py` (headless; it opens its screen for you with `scrcpy`), where you sign in to the Play Store with your test Google account (the one you called "the Firebase Google account"); the emulator and that sign-in are deleted when the run ends. Or a spare phone signed in with that account. Not the tablet, not your daily phone. Open the opt-in link and install the probe from the Play Store (for an internal app sharing link, first: Play Store, profile picture, Settings, About, tap "Play Store version" seven times, then turn on **Internal app sharing**).
6. **Then the session runs** `ANDROID_SERIAL=<device> python3 lab/android-play-probe/run_probe.py --mode play --name play --output private-artifacts/play-probe/play-<date>.jsonl`. It first checks the device is not the tablet, that the Play Store installed this build (version code and build id from `play.provenance.json`), that no on-demand module is present yet (a fresh install) and that the install-time control program runs, and stops otherwise. **Your part while it runs:** when it prints "Play asks for confirmation", tap the dialog on the device (count them: that is the answer to question 1); otherwise leave the device alone, with the probe on screen. Question 2 (does a download go on after leaving the app or locking the screen) is not part of this run; it needs its own trial, not designed yet. It ends with a table, the results file, and exit status 1 if any trial or any program check after a restart did not end as planned.
7. **After:** the probe app can stay as an unpublished draft. Its package name is used up for good, which is why it is a throwaway name.

What it will not show: Play's review of the real host (no foreground service or harness is in the probe), the real harness chains starting (Vibe's loader, Node), the closed test.

## Local run (no Play; already done, 21 November 2026)

```sh
python3 lab/android-play-probe/build.py --fetch
python3 lab/pba_avd.py run --name pba-playprobe --port 5660 -- \
    python3 lab/android-play-probe/run_probe.py --mode local --output private-artifacts/play-probe/local-<date>.jsonl
```

Results and their limits: PRODUCT_PACKAGING.md §8.8 "Probe kit and local run".
