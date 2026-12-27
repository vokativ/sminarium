# Linux VM experiment on the Pixel Tablet (16 October 2026)

Branch `spike/linux-vm` was the original branch for this experiment; it is merged into `main`. Device: Pixel Tablet (`tangorpro`), Android 17 (API 37), stock firmware, on AC power. Background: [LINUX_VM_MODE.md](LINUX_VM_MODE.md).

## Result in one line

On stock Android 17, Google's Linux VM runs **every harness's official, unmodified Linux build**. It keeps working **with the screen off, the tablet locked, and under forced deep Doze**, with no settings changed. Its weak point is that **swiping the Terminal away from Recents stops the VM**; reopening it brings the VM back in about 7 seconds.

## Setup a user goes through (screenshots in [`linux-vm/`](linux-vm/))

1. **Developer options → Linux development environment → "(Experimental) Run Linux terminal on Android"** (01). On this tablet the entry was easiest to find through Settings search: "Linux". The option is visible only on supported devices. Turning it off clears the Linux data.
2. **Open Terminal.** It asks for three permissions and *requires* two of them:
   - **Microphone**, needed ("requires … record audio"; 02, 07). Answer *While using the app*.
   - **Nearby devices**, needed (03, 05, 06). On Android 17 this group holds the new `ACCESS_LOCAL_NETWORK` permission. If declined, the Terminal sends the user to its app settings (Permissions → Nearby devices → Allow).
   - **Notifications**, recommended (04): the VM's status and the port requests arrive as notifications.
3. **Install:** "download roughly 607 MB" (08). It took about 25 s on home Wi-Fi, and the shell was ready about 15 s later (09).
4. **Memory** (optional, recommended): Settings → Advanced → Memory size (10, 12, 13). The default is 1.0 GB; the slider goes to 5.2 GB on this 8 GB tablet (two-thirds of RAM). We set 4 GB. It needs a restart (14), which took 18 s.
5. **Port request:** when software in the VM opens a port, a notification asks "*sshd is trying to open ports: 8022. Allow forwarding?*" with *Allow once / Allow always / Deny* (15). *Allow always* persists across VM restarts. Settings → Security → Port control lists listening and saved ports (11). There is also an "Auto-forward all ports" switch that Google labels a security risk.

## What we measured

| Check | Result |
|---|---|
| Guest | Debian 13.7, Linux 6.12 (Android's own VM kernel), 8 vCPUs, 104 GB disk, internet works |
| Official harness builds, unmodified | **Claude Code 2.1.301** (Anthropic's installer, glibc), **Codex 0.163.0** (official musl release), **Antigravity 1.4.0** (official `agy_cli_linux_arm64`), **Pi 1.3.0** (official standalone), **OMP 18.11.2** (official glibc; 18.11.1 until 17 October). All print their versions; no shims, loaders or `exec_compat` |
| Reaching the VM from Android | `sshd` on port 8022 inside → *Allow always* → reachable at Android's `127.0.0.1:8022` (used here through `adb forward`) |
| Screen off (power key), 3 min | All HTTPS heartbeats (every 10 s) succeeded; SSH worked while the screen was off |
| Forced deep Doze (`deviceidle force-idle`, battery unplugged in software), 3 min | 37/37 heartbeats succeeded, no gaps |
| Terminal in background (Home) + screen off, 3 min | 56/56 heartbeats succeeded |
| **Terminal swiped away from Recents** | **The VM stops** within ~20 s (manifest `stopWithTask="true"`); the "Terminal is running" notification goes away |
| Reopen the Terminal (the launcher intent our app can send) | SSH back in **7 s**. `sshd` starts by itself, the port permission persists, installed software is intact, no "damaged disk" warning |
| Memory | VM process ~1.07 GB resident at the 1 GB setting with the heartbeat running; ~630 MB just after booting with 4 GB (memory is taken as the guest uses it). The Terminal app itself is ~240 MB |

**Compared with the native app path.** The regular app loses all network with the screen off or locked (backlog §10). It needs `exec_compat`, Termux builds and a musl loader. The VM needs none of that. The Terminal already runs the VM in a `specialUse` foreground service, which is why it keeps network.

## Android 17 differences from the documentation

- The Terminal's exported `android.virtualization.VM_TERMINAL` action **no longer exists**. The app is now `…terminal/.new2.ui.MainActivity`. Our app opens it with the package's normal launch intent (`getLaunchIntentForPackage`, which needs the `<queries>` entry).
- The Terminal now **requires** the microphone and Nearby-devices (local network) permissions.

## Side findings

- **Android 17 local network permission.** `ACCESS_LOCAL_NETWORK` is new and user-granted ("Nearby devices"). If Android blocks LAN access for apps that do not hold it, our own app (and the harnesses it runs) may get LAN protection from the OS without a VPN (backlog §6). **To verify.**
- **Android 17 warns about 16 KB compatibility** for debuggable apps. The tools lab triggered a system dialog listing `libwebp`, `libwebpmux`, `libwebpdemux`, `libsharpyuv` and `libandroid-utimes` as "LOAD segment not aligned", the same five we found. Nearly every other library showed "Unknown error", which looks like the checker's problem with uncompressed stored libraries. **To understand** before any release build.
- An Android 17 system update is waiting for a restart on the tablet. It was not restarted during the experiment.

## Real tasks with subscriptions: 50/50 PASS

Each harness was signed in **inside the VM**. That is a second sign-in, not a copy of the app's tokens, because two installs sharing one rotating refresh token can log each other out.

| Harness | Sign-in |
|---|---|
| Codex | device code |
| Claude Code | link + paste-back (Max) |
| Antigravity | Google link + paste-back; its optional data-sharing consent was left **off** |
| OMP | ChatGPT link, then the `localhost` redirect address pasted back |
| Pi 1.3.0 | ChatGPT link, then the redirect pasted back. It now uses an OpenAI client named `dynamic_agent_client` with `agent_name_hint=Pi` and scope `chatgpt.tokens.use.direct`, which looks like OpenAI's own sign-in route for third-party agents (relevant to backlog §11) |

[`lab/linux-vm/vm_suite.py`](../lab/linux-vm/vm_suite.py) runs the auth lab's 10 tasks inside the VM over SSH. It uses the same prompts, random fixtures and pass rules (tables read from `Tasks.java`). Since the private PR #3 review (round 3, 16 October 2026) it also applies the app's last two rules: the `script` task needs the executable bit, and no process may survive the run (each run is a systemd user scope; survivors are listed and killed). The first 50/50 below was measured before that (its five `script` runs all had the executable bit). The post-merge run of 17 October applies both rules, and also requires a confirmed cleanup: each run's scope must be confirmed empty or gone (`cleanup: none`), otherwise the run fails (OMP post-merge review O3). Results are verified on the workstation from the files left behind: `pdftotext`, `ffprobe`, zip/XML parsing, PNG header.

The VM's tools came from Debian 13 `apt` (git, ripgrep, fd, jq, sqlite3, Python with python-docx/openpyxl/fpdf2/pypdf/pandas/Pillow, Pandoc, Poppler, qpdf, FFmpeg, ImageMagick, WeasyPrint), plus python-pptx from PyPI and Typst's official arm64 release.

**Result: 50/50 PASS** (5 harnesses × 10 tasks), each with a clean exit; the app path was also 50/50. Total seconds across the 10 tasks:

| Harness (VM version) | App | VM |
|---|---|---|
| Codex 0.163.0 | 149 | 187 |
| Claude Code 2.1.301 | 137 | 129 |
| Antigravity 1.4.0 | 397 | 369 |
| Pi 1.3.0 | 143 | 172 |
| OMP 18.11.1 | 239 | 186 |

Speeds are comparable; the harness versions differ, and the VM numbers include SSH overhead.

**Post-merge run (17 October 2026), with the survivor and executable-bit rules: 50/50 PASS** (`results/vm-suite-post-merge-2026-10-17.jsonl`, 21 min). Every run: exit 0, `cleanup: none`, no survivors; the office verifier now pairs each region with its total (O4), nothing unpaired. OMP was 18.11.2 in both backends; the app suite on the same day was also 50/50. Total seconds across the 10 tasks:

| Harness | App | VM |
|---|---|---|
| Codex 0.163.0 | 140 | 197 |
| Claude Code 2.1.301 | 171 | 147 |
| Antigravity 1.4.0 | 315 | 376 |
| Pi 1.3.0 | 169 | 231 |
| OMP 18.11.2 | 216 | 201 |

After the run: agentd's guard on, `uncontained_jobs` empty, no `vm-suite-*` units left.

**Updating OMP in the VM (17 October 2026), checksum first.** Inside the VM: download `SHA256SUMS.txt`, `omp-linux-arm64` (the glibc build installed here) and `omp-linux-musl-arm64`; `sha256sum -c --ignore-missing SHA256SUMS.txt` OK for both; install the glibc build as `~/.local/bin/omp` (the old binary kept until the full suite passed). The app's OMP add-on is extracted in the VM from the musl build, isolated from `droid`'s config (`HOME=/tmp/omphome PI_NATIVES_DIR=/tmp/natives`). Two things the plan got wrong: the musl build needs Alpine's `libstdc++.so.6` and `libgcc_s.so.1` (Debian's `musl` package has neither; the copies pinned in the auth lab's `build.py` were used, through `LD_LIBRARY_PATH`), and `omp --version` does not extract the add-on: a command that loads it does, such as the offline `omp toks <file>`. The add-on's SHA-256 was compared in the VM and on the workstation. The OMP sign-in in `~/.omp` survived the update.

**Setup notes:**
- Codex's official release needs `codex-code-mode-host` (a separate release file) next to `codex`; the npm install includes it.
- Set `BROWSER=/bin/true` in the VM. Otherwise a login's "open browser" step opens Chrome on the tablet and pushes the Terminal into the background.

## The phantom-process killer

During the sign-ins, Chrome opened over the Terminal, and the VM was killed:

```
Killing PhantomProcessRecord {…crosvm_debian/u0a266}: excessive cpu 276970 during 300170 dur=290116 limit=25
Killing …:com.android.virtualization.terminal/u0a266 (adj 900): Caused by child process: excessive cpu
```

Android (12+) kills the child processes of an app that is no longer in the foreground when they use more than 25% CPU over about 5 minutes. With the Terminal in front, nothing is killed: apt ran for 189 s of heavy CPU and the full 50-run suite completed. Heartbeat tests with the screen off and in Doze survived because they used almost no CPU. Sign-ins and installed software survived the kill.

**Follow-up tests (one VM core at 100% for 7 minutes):**

| Terminal state | Result |
|---|---|
| In the background (Home) | **Survived** 422 s |
| Chrome opened over it | **Survived** 423 s |

In both, the Terminal kept its **`VmService` foreground service** (`specialUse`, process state 4, `oom adj` 200), and the CPU rule does not apply to such processes. At the earlier kill the process was at `adj 900` (cached), so at that moment it had no effective foreground service. Most likely this was the first VM session, started right after installation. That could not be confirmed: the log buffer had been cleared before the follow-up.

**Conclusion:** in normal use the VM is protected. The safety net is **Developer options → "Disable child process restrictions"** (present on Android 17, found through Settings search "restrictions"). It turns the limit off entirely and is reversible. It was not on when these tests ran (16 October 2026) and was switched on later the same day (see "Disable child process restrictions" below); it is on now (checked 17 October 2026). Reopening the Terminal once after installation is a cheap extra step.

## The Terminal app's port forwarder stopped (17 October 2026)

During the VM suite after the private PR #4 merge, the tablet stopped accepting connections on 8022 and 8765 right after cell 27 (`agy script`, which finished at 08:28:37 UTC). `adbd: failed to connect to socket 'tcp:8022': Connection refused`; no listener in `/proc/net/tcp*`. Bringing the Terminal app to the front did not help, and the Settings → Security page still showed both ports as forwarded.

The guest was healthy the whole time: its journal (kept across boots) shows the storage-balloon agent every 15 minutes through the 3-hour gap, and sshd and agentd running until the restart stopped them at 11:44:17. Not a single SSH connection reached sshd after 08:28:37. So the break was in the Terminal app's host-side forwarder; its own logs had rotated out of logcat before they could be read. The owner restarted the Terminal app; the VM booted with its disk, sign-ins and agentd intact (LAN guard `on`).

The tablet also showed the auth lab's 16 KB-page warning dialog (§15) on top of the Terminal app at that time; whether that is related is not known. The suite's stop rule (private PR #4 round 2) worked: it stopped instead of starting the next cell on an unreachable VM. Follow-up: backlog §21.

## Our app talking to the VM

From the auth lab's UID (`run-as`, which has the app's UID and network groups), connecting to `127.0.0.1:8022` returned the VM's SSH banner (`SSH-2.0-OpenSSH_10.0p2 Debian`). The app can reach a service in the VM over Android's localhost.

## Tablet restart (Android update applied, 16 October 2026)

The restart installed the waiting update: build `CP3A.261005.002.A1`, security patch 2026-10-05.
- **The VM does not start by itself after a restart.** Android starts the Terminal's process at boot (it holds `RECEIVE_BOOT_COMPLETED`), but no VM runs until the Terminal is opened. Opening it brought SSH back in **9 s**.
- Sign-ins (Codex, Claude Code …), installed software and saved port permissions all survived.
- **The VM's subnet changes on every boot** (172.31.58.x before, 10.148.48.x after), so nothing may hard-code it.
- **For the product:** after a reboot our app must get the Terminal opened. Apps cannot open another app's screen from the background since Android 10, so the likely route is a notification "Tap to start Linux". To test.

## Disable child process restrictions

Switched on (16 October 2026, after the tests above) through Settings search "child process" → Developer options → **Disable child process restrictions** (description: "Disable restrictions on the system resource usage of the app child processes"). It sets the persistent property `persist.sys.fflag.override.settings_enable_monitor_phantom_procs=false`, which survives restarts. **Owner decision:** include it in the setup instructions next to the Linux toggle, since users are already in Developer options. Screenshot: `linux-vm/16-child-process.png`. No problems seen with it on (agentd jobs and the browser below). **State on this tablet: ON** (checked 17 October 2026, read-only). **How to check (verified 17 October 2026):** `scripts/tablet adb shell getprop persist.sys.fflag.override.settings_enable_monitor_phantom_procs` prints `false` when the option is on (restrictions disabled). On Android 17 (`CP3A.261005.002.A1`), `settings get global settings_enable_monitor_phantom_procs` and `device_config get activity_manager max_phantom_processes` both print `null`, so use `getprop`. Anyone setting up Linux mode should switch the option on and check it with this command.

## agentd: the app's job service in the VM ([`lab/linux-vm/agentd`](../lab/linux-vm/README.md))

- **Service:** systemd units for `agentd` (an HTTP API on 8765 with a bearer token, one job at a time in its own process group under a timeout) and `agent-browser` (Chromium 155 with its own profile and CDP on `127.0.0.1:9222`, Chromium's sandbox on).
- **From an ordinary app's sandbox** (the tools lab's `untrusted_app` domain), through the forwarded port:
  - `GET /v1/health` returned all five harness versions, the browser and the settings;
  - a request without the token got `401`;
  - CDP on 9222 was not reachable from Android.
- **Browser job end to end:** the app submitted a Claude Code job with a `page.html` whose text is computed by JavaScript. Claude opened it in the shared CDP browser and wrote the correct value (`value-1714836736`) to `answer.txt`. The app fetched the result through `/v1/jobs/<id>/files`. 29 s.
- **LAN guard** (owner: block by default, show it as a user setting for people who know what they are doing; *19 October 2026, D18: planned to be off by default for now, not built*):
  - `iptables-legacy` rejects 10/8, 172.16/12, 192.168/16, 169.254/16, 100.64/10, fc00::/7 and fe80::/10, but allows the VM's own gateway and DNS stub;
  - before installing it the VM could reach the home router (`192.168.50.1` → 200);
  - with the guard on: router `000`, internet `200`. Through `POST /v1/settings {"block_lan": false}`: router `200`; `true` again: `000`.
- **Bug found and fixed:** `runuser` is in `/usr/sbin`, which the job's restricted `PATH` lacked; the failure also stopped the worker thread. It now uses an absolute path, and a failing job is marked failed without stopping the queue.

## Job user without sudo (17 October 2026)

Backlog §18, decision D6. Before this, jobs ran as `droid`, which has `NOPASSWD:ALL` sudo (from `/etc/sudoers.d/90-cloud-init-users`).

**What was done in the VM:**
1. Copied `lab/linux-vm/agentd` from branch `vm/job-user` to the VM, then ran `install.sh` with the existing token. It created `agent` (uid 1002, groups `agent` only, home `/home/agent` 0700); `sudo -l -U agent` gives "not allowed to run sudo". agentd and the browser restarted, and Chromium now runs as `agent`.
2. Stopped agentd and ran `move-signins.py` (dry run first). It renamed 15 items from `/home/droid` to `/home/agent` (same filesystem, so nothing was copied), then chowned them:
   - sign-ins and state: `.codex`, `.claude`, `.claude.json`, `.gemini`, `.pi`, `.omp`;
   - installs: `.local/bin/{agy,claude,codex,codex-code-mode-host,omp,pi}`, `.local/share/claude`, `.local/opt/pi`, `.local/state/claude`.

   No harness process was running. Two absolute symlinks were re-pointed (`claude`, `pi`). Antigravity rewrote its own launcher (`~/.gemini/antigravity-cli/bin/agentapi`) to the new path at its next start. Left in `droid`'s home: the old browser profile, `work/`, `runs/` and caches.
3. Put the lab's SSH public key in `/home/agent/.ssh/authorized_keys`, for `vm_suite.py` and `mech.py f18`.

**Results:**

| Check | Result |
|---|---|
| `/v1/health?refresh=1` (versions probed as `agent`) | Codex 0.163.0, Claude Code 2.1.301, Antigravity 1.4.0, Pi 1.3.0, OMP 18.11.2; LAN guard on |
| `each.py codex claude agy pi omp` (one real job each, as `agent`, with the moved sign-ins) | **5/5 PASS**, exit 0, no strays, 15–35 s; no new sign-in needed |
| `mech.py f18` (test mode; final version after review round 3): the job runs as `agent:agent` with `NoNewPrivs: 1`. Each target was first checked to exist (as root). Each probe failed for the expected reason (exit code, then stderr):<br>`sudo -n true`: 1, the "no new privileges" flag is set<br>`iptables-legacy -F AGENT_LAN` and `ip6tables-legacy -F AGENT_LAN`: 4, `/run/xtables.lock`: Permission denied<br>`agent-lan-guard off`: 1, PermissionError on its lock<br>`cat /etc/agentd/token`: 1, Permission denied<br>`ls /etc/agentd`: 2, Permission denied<br>`su droid`: 1, Authentication failure<br>`ls /home/droid`: 2, Permission denied<br>the Terminal's ttyd socket: 1, PermissionError<br>`systemd-run --scope true` (system manager): 1, "Interactive authentication required"<br>`systemctl stop agentd`: 1, "Interactive authentication required"<br>`agent`'s user manager: 1, its runtime directory does not exist (nobody logged in as `agent`) | **PASS**, and the job itself ended cleanly. Guard rules unchanged (12 IPv4 / 14 IPv6 lines before and after), `agent-lan-guard check on` exit 0, agentd still active, `/v1/health` guard on (`private-artifacts/vm-job-user-r3b-2026-10-17.log`) |
| The same user over SSH (without no_new_privs) | `sudo -n true`: "a password is required"; `su droid`: authentication failure |
| `mech.py f01`, `f04`, `f05` (job directory, strays, cancel) as `agent` | Same as before §18: `work/` owned by `agent`, everything else root; no stray processes after exit, timeout or cancel; a cancelled queued job never started |
| `vm_suite.py --user agent --harness pi --task shell` | PASS (10.3 s, cleanup `none`) |
| Test mode removed | `test-shell` refused (400), drop-in gone |

Results: `~/.phone-based-agent-android-lab-auth/results/vm-job-user-each-2026-10-17.jsonl` and `vm-job-user-suite-pi-shell-2026-10-17.jsonl`. The `mech.py` log is in `private-artifacts/vm-job-user-mech-2026-10-17.log`.

**Does the Terminal app need `droid`'s sudo?** Yes, for some features, so it stays:
- `/usr/local/bin/enable_display` and `enable_gfxstream` run `sudo systemd-run … --uid=1000 -p PAMName=login … sleep 1d`;
- `restore-backup` must be run with sudo.

The terminal shell does not need it. A root service, `ttyd_uds.service`, starts `setpriv --reuid=droid … bash -l` behind `/run/ttyd/ttyd.sock` (root:root 0660).

**Browser job with Chromium as `agent` (18 October 2026, after review round 6):** `e2e.py` PASS. Claude Code, as `agent`, read the value a page computes in JavaScript (`value-440991824`), wrote it to `answer.txt` (exit 0, no strays, 25.7 s), and agentd's guard stayed on. Chromium ran as `agent`. That the job used **the shared browser**, not one of its own, shows in the shared profile's History (`/home/agent/.agent-browser/Default/History`): before the job it had no `page.html`; after it, it held a visit to `file:///var/lib/agentd/jobs/95d0ca5dc9d48cec/work/page.html`. Log: `private-artifacts/vm-job-user-browser-2026-10-18.log`.

**Full suite as `agent` after the merge (18 October 2026):** `vm_suite.py` (default user `agent`; it runs each harness over SSH as `agent`, not through agentd's job launch, which `each.py` above covers) on `main` at `2f8ebcb`, with the agentd files in the VM matching `main` by SHA-256: **50/50 PASS**, every row exit 0, `cleanup: none`, no survivors, no timeouts (`results/vm-suite-post-pr10-2026-10-18.jsonl`; details in TOOL_TESTS.md "After the private PR #7, #8 and #10 merges").

**Not tested:**
- the Terminal's display and backup features after the change. They do not involve `agent`, and `droid`'s sudo still works.

## agentd jobs on the cheap test models (18 October 2026)

Owner decision, 18 October 2026: while everything is testing, agentd's jobs use each provider's cheapest model, the suites' `TEST_MODELS` (backlog §22). Branch `job-api/agentd-test-models`, commit `7118158`.

- **Deployed the usual way:** the six files of `lab/linux-vm/agentd` copied to the VM, then `sudo sh install.sh` with the token agentd already had (read inside the VM, never on the workstation). Afterwards `/opt/agentd/agentd.py` (`ed820df3…`), `/usr/local/sbin/agent-lan-guard` and `agentd.service` had the branch's SHA-256; agentd and the shared browser active since 14:36:31 UTC; no test-mode drop-in.
- **`each.py codex claude agy pi omp`, as `agent`: 5/5 PASS** (`results/vm-each-J-test-models-2026-10-18.jsonl`): exit 0, no timeout, 0 stray processes, the product read from `/files`. Seconds: Codex 9.7, Claude Code 10.8, Antigravity 21.5, Pi 10.8, OMP 11.8. Each job's `run.sh` (written by agentd as root) shows the model it ran: `codex … -m gpt-6-luna`, `claude … --model claude-haiku-5-5`, `agy … --model gemini-3.8-flash`, `pi --provider openai --model gpt-6-luna`, `omp --model openai-codex/gpt-6-luna`.
- `block_lan` stayed `true` with the guard `on` throughout; no setting on the tablet was changed.
- Evidence in this checkout's `private-artifacts/agentd-test-models/`: `vm-each-2026-10-18.log` (the job lines and `run.sh` lines; its first lines, with the hashes before the install and the install output, were lost to a logging mistake) and `vm-check-2026-10-18.log` (the hashes after, from a separate read-only check).
- **Not run:** the full VM suite (`vm_suite.py` already used these models), and the hash of agentd in the VM before the install (lost, see above).

## agentd: agy runs to the job's timeout (19 October 2026)

agy stops by itself after its `--print-timeout`. agentd passed 300 s, shorter than its 600 s default job timeout, so a long agy job ended early without `timed_out`. Now each job's `run.sh` sets `PRINT_TIMEOUT` to the job's timeout plus 30 s, as the app has done since private PR #23; `vm_suite.py`'s tasks keep 300 s. Branch `job-api/agentd-agy-timeout`, commit `57a38f8`.

- **Deployed with `install.sh`** (token read inside the VM): `/opt/agentd/agentd.py` went from `ed820df3…` (private PR #25) to `a2f42d1e…`, the branch's; guard and service equal the branch's; agentd and the browser active; no test-mode drop-in.
- **Past the old cutoff:** agy on `gemini-3.8-flash`, job timeout 600 s, prompt "run `sleep 330`, then write DONE to done.txt": `exited`, exit 0, `timed_out: false`, **349.4 s**, `done.txt` = DONE, 0 stray processes; `run.sh` has `PRINT_TIMEOUT=630s`.
- **At the job's deadline:** job timeout 60 s, `sleep 120`: `exited`, **`timed_out: true`, 60.9 s**, exit 1, no `done.txt`, 0 stray processes, `uncontained_jobs` empty; `run.sh` has `PRINT_TIMEOUT=90s`.
- Results: `results/vm-agy-bounds-J-2026-10-19.jsonl`. Log: this checkout's `private-artifacts/agentd-agy-timeout/vm-agy-2026-10-19.log`. `block_lan` stayed on; no tablet setting changed.
- **Not run:** the other four harnesses (their commands did not change) and the VM suite.

## Overnight soak (19 October 2026)

Owner decision, 19 October 2026: the soak in the overnight plan (removed since; its pass criteria are in LAUNCH_GATES.md) was resumed for that night. Driver: [`lab/linux-vm/soak.py`](../lab/linux-vm/soak.py) (private PR #27), run from the workstation under one tablet lock hold. Backlog §10's long run is its app side.

**In short:** the VM side could not run. The Terminal app's port forwarder had stopped (backlog §21) six minutes before the start, and at 18:35 UTC a WebView update killed the Terminal app and the VM with it. The app side ran the whole night with the screen off: **11/11 cells PASS** and 5 stopped by the ChatGPT usage limit. Every sample taken while a session ran showed the foreground service on and no network block. The VM side's code paths passed in the 20-minute dry run before (5/5 jobs, the heavy job and the browser job).

**Setup:** Pixel Tablet, Android 17 `CP3A.261005.002.A1`, on AC; auth lab APK `4a9d4ceb…4587` (`main` at `75df01b`, installed in the same hold and checked on the device); agentd in the VM `a2f42d1e…` (private PR #26's branch, same `TEST_MODELS`); "Disable child process restrictions" on. `stay_on_while_plugged_in` was 15 before, 0 during the run (owner-approved for that night only) and 15 after (restored by the driver's `finally`). `screen_off_timeout` 120 s. No other setting changed; the Terminal app was left alone (AGENTS.md R5 would allow otherwise).

**What the driver does:** a heartbeat every 60 s (agentd health plus an HTTPS fetch in the VM); every 15 min an agentd job rotating harness × the ten tasks; every 2 h a CPU-heavy job (clone and build zstd `v1.5.7` with all 8 cores, then compress 256 MB at `-19 -T0`, checked by decompressing on the workstation) and a browser job (the `e2e.py` page, plus a visit to the job's page in the shared browser's History); every 15 min, offset by 7.5 min, one cheap app cell started with the screen off (sampled every 5 s: screen, lock screen, the app's process state, `dumpsys netpolicy`, the foreground service and the wake lock); every 5 min an Android sample and a VM sample. Health failing twice in a row counts as an outage: diagnostics first; then on §21 (VM up, a port without a listener) the VM side stops and the owner is told, the Terminal is never touched (AGENTS.md); only if the VM is not running does the plan's reopen rule apply. Provider usage limits count as `QUOTA`, apart from PASS and FAIL.

### Timeline (UTC)

| Time | Event |
|---|---|
| 16:59–17:19 | Dry run, 20 min with short intervals (`results/soak-dry2-2026-10-19.jsonl`): VM jobs **5/5** (Codex edit, Claude Code search, Antigravity web, Pi script, OMP pdf; 11–33 s, 0 stray processes), heavy job **PASS** (180 s; 40 MB `.zst` round-tripped; aarch64 binary), browser job **PASS** (18 s; that run did not yet check History), app cells 4/5 (the fifth: ChatGPT usage limit), heartbeats 21/21, setting 15 → 0 → 15 |
| 17:48 | §21 during the coordinator's VM suite: both forwarded ports refused, VM running. The coordinator's reading: it followed Antigravity's `shell` task opening listening ports in the VM ("New listening port 34389 by agy"). Diagnostics: `private-artifacts/s21-2026-10-19/` in the main checkout |
| 17:54:35 | Night run starts (`results/soak-2026-10-19.jsonl`); heartbeats fail (`RemoteDisconnected`) |
| 17:55:35 | Second failure. The probe: `crosvm` ×3 and `crosvm_debian` alive (PID 19594, up 1 day 6 h), **no listener on 8022 or 8765** in `/proc/net/tcp*`, Terminal PID 4558 at proc state 4 / oom adj 200 with `VmService` in the foreground. §21. VM side stopped, `needs_owner`; captures in `private-artifacts/soak/night/outage-2026-10-18T175535Z/` (Terminal logcat by PID, all logcat, sockets, services, processes) |
| 18:03 | First app cell: Codex `edit`, `QUOTA` ("You've hit your usage limit") |
| 18:32 | Android starts two protected VMs of its own: `pd_vm` (owner u0_a139, exits after 5 s) and `tartarus_vm` (u0_a128, runs to the end) |
| **18:35:31** | **`ActivityManager: Killing 4558:com.android.virtualization.terminal/u0a266 (adj 200): stop com.google.android.webview due to killDueToPackageUpdate`**, then `am_foreground_service_stop … VmService`. The Debian VM is gone from then on. The Terminal process came back cached (proc state 19, adj 945–985, no foreground service) and did not start the VM. The forward never came back (no listener in any of the 51 samples) |
| 20:03 | Pi `web`: still `QUOTA` |
| 20:19 | OMP `script` PASS: the ChatGPT quota is back (when Codex had said it would be); every later ChatGPT cell PASSed |
| 22:00:01 | End at the deadline: `outcome: finished`, setting restored to 15. The app's last session had ended and no app work was in flight. Whether any agentd job was left in the VM could not be checked (the VM was gone), though none had been submitted since the start |

### App side (backlog §10's long run)

| Harness | PASS | QUOTA |
|---|---|---|
| Claude Code | 3 | 0 |
| Antigravity | 3 | 0 |
| Codex | 2 | 2 |
| Pi | 1 | 2 |
| OMP | 2 | 1 |
| **All** | **11/11** | **5** |

- Tasks: `edit`, `shell`, `search`, `csv`, `web` and `script` each passed at least once. Every task needs the provider's API, and `web` also fetched from GitHub (Antigravity at 21:03 UTC; OMP's and Pi's `web` cells met the quota), so the network worked with the screen off.
- **All 16 cells ran with the screen off and the lock screen showing** (`Dozing`, keyguard, in every running sample; 1–13 samples per cell). The app's process state was `4 (FOREGROUND_SERVICE)` and `dumpsys netpolicy` showed no block (`NONE`) in every running sample. `status.json` had `foreground_service.state: foreground` and the wake lock in every cell; every PASS had `clean_exit: true` and no `surviving_processes`. 3 s after each end the service and wake lock were gone, and the idle app was back to `TOP_SLEEPING` (network block `APP_BACKGROUND` in 10 of the 16 after-samples, `NONE` in 6).
- The 5 QUOTA cells failed on the provider before any work; their sessions also ran in the foreground with no block.
- Deep Doze never started (`deviceidle get deep` ACTIVE in all 51 samples): on AC power the tablet stays out of deep idle even with the screen off. Stream R's `force-idle` test covers deep idle.

### VM side

- **Not run in the night run:** 17 regular jobs, 2 heavy and 2 browser jobs were skipped (`VM side stopped (backlog §21)`), 244 heartbeats suppressed. The plan's pass criteria for the VM therefore fail or have no data: health 0 of 246, jobs 0/0, and one kill of the VM. (The summary's `vm_restarts` reads 2 because it counts changes in the set of crosvm processes, and Android's own `tartarus_vm` starting was one of them. Fixed after the run: only `crosvm_debian` is followed.)
- **The dry run is the only VM-side result:** 5/5 jobs, heavy and browser PASS, 21/21 heartbeats (the HTTPS fetch in the VM 21/21), no stray processes, agentd's LAN guard on. During the heavy job the Android-side `crosvm_debian` RSS rose to 1.1 GB and MemAvailable fell to 379 MB.
- **New: an update of WebView kills the Terminal app and its VM** (no reboot, no user action, screen off). Any package the Terminal app depends on can presumably do the same, and Play updates packages overnight on a charging tablet. Linux mode must expect the VM to vanish at least once a night: the app has to notice and get the Terminal reopened (backlog §21 item 2 and "Recovery without the user" below). Which WebView version came in was not checked.

### Temperature and memory

| Measure | Night run (51 samples, every 5 min) |
|---|---|
| Thermal status | 0 (none) in every sample |
| Battery | 28.7–30.4 °C; on AC but status 4 (not charging) in every sample, level 94 → 89 % (why it did not charge was not looked into) |
| HAL temperatures, highest | CPU BIG 52 °C, LITTLE 48 °C, MID 47 °C, GPU 41 °C, virtual skin 33.8 °C |
| Android MemAvailable | 281–607 MB while the VM ran (4 GB guest); about 4 GB after it was killed |
| Swap free | 1.7–2.7 GB of 3.6 GB |
| lowmemorykiller | killed cached background apps only (Wellbeing, Settings, Play Store background, permission controller, keychain …), never the Terminal or the auth lab |

**Watch item (coordinator, 19 October 2026):** with a 4 GB VM, Android runs with a few hundred MB available and kills background apps to keep it. Nothing the soak needed was killed, but a phone with less RAM would feel it.

### Not tested

- The VM side through a night: §21 was already present at the start, then the VM was killed. *(The VM part was repeated by day for 7 hours, below.)*
- The full browser check (History visit) on the device: added after the dry run.
- A battery-only night, a reboot during the night, a phone instead of the tablet, deep Doze on battery.
- The app starting the Terminal after the VM is gone.

Evidence: `results/soak-2026-10-19.jsonl` (night), `soak-dry2-2026-10-19.jsonl` (dry run), `soak-dry-2026-10-19.jsonl` and `soak-2026-10-19-start1-interrupted.jsonl` (two short starts stopped with SIGTERM, setting restored in both); logs and captures in `private-artifacts/soak/` of the `S` worktree.

### Repeat of the VM part, by day (19 October 2026)

**In short: every pass criterion met.** 7 hours, 07:43–14:43 UTC, screen off and the lock screen showing the whole time, both sides. VM: the once-a-minute health check answered 420 of 420 times, jobs **28/28**, heavy **4/4**, browser **4/4**, no outage, the port forwarder never stopped (§21), no VM restart, nothing killed. App: **27/28**; the one failure was Claude Code writing its answer in the wrong folder (below).

**Setup:** `main` at `6ba1793`, auth lab `270c65b6…a6d855` (installed and checked in the same hold, after the full suites; TOOL_TESTS.md "Full suites on the test models"); agentd `a2f42d1e…` in the VM, equal to the repository's, `TEST_MODELS` matching. `soak.py --hours 7`, same intervals as the night run. `stay_on_while_plugged_in` 15 before, 0 during, 15 after (restored by the driver; checked).

| Side | Result |
|---|---|
| Heartbeats | 420/420 agentd health; the HTTPS fetch in the VM 419/420 (one `curl: (56) Connection reset by peer` at 09:41:47 UTC, the next minute fine) |
| VM jobs | 28/28: Codex 6, Claude Code 6, Antigravity 6, Pi 5, OMP 5; all ten tasks, 2–3 each |
| Heavy job (zstd build and `-19 -T0`) | 4/4, 170–172 s each, no stray process |
| Browser job | 4/4, 15–25 s, with the History check |
| App cells | 27/28: Codex 6, Antigravity 6, Pi 5, OMP 5, Claude Code 5 of 6. All 28 with the screen off (`Dozing`, keyguard), process state `4 (FOREGROUND_SERVICE)`, never network-blocked, the service and wake lock dropped after each |
| Forwarded ports | 8022 and 8765 listening in all 85 samples; the Terminal kept its foreground service (proc state 4, adj 200) throughout |
| End check | `outcome: finished`, no job left in the VM, the app's last session exited |

**The one failure: Claude Code's `search`, model `claude-haiku-5-5`, 09:22 UTC.** The transcript (pulled from the harness's own session file) shows the agent found the right note, `note-01.txt`, but had run `cd notes` in an earlier command. Claude Code then moved its working directory into `notes/` ("Environment update" in the transcript), and the agent wrote `found.txt` there instead of in the work directory. It exited 0 and replied DONE; the verifier looked in the work directory and found nothing. The verifier was right; this is a harness-and-model mistake, not a device one. Not seen in the full suites.

| Measure | 85 samples, every 5 min |
|---|---|
| Thermal status | 0 in every sample |
| HAL temperatures, highest | CPU BIG 68 °C (during heavy jobs), LITTLE 61 °C, MID 59 °C, GPU 41 °C, virtual skin 34.8 °C |
| Battery | 24.3–32.6 °C; on AC, level 80 % throughout (status 2, charging, in 43 samples, 4 in 42) |
| Android MemAvailable | 257–1200 MB; swap free 1.7–2.2 GB of 3.6 GB; `crosvm_debian` RSS up to 1.46 GB |
| VM | no swap used, disk 8 %, load below 1.1 outside the heavy jobs |
| lowmemorykiller | cached background apps only (TTS, TalkBack, Settings intelligence, photo picker …) and Android's own `tartarus_vm`; never the Terminal or the auth lab |

**Still not tested:** a whole night (Play's overnight updates, such as the WebView one that killed the VM on 18 October); a battery-only run; a reboot. Evidence: `results/soak-vm-2026-10-19.jsonl`; log `private-artifacts/step0/main6ba-suites-soak-2026-10-19.log` and captures in `private-artifacts/soak/2026-10-19-vm/` in the main checkout.

## Not done yet
- The app starting the Terminal after a reboot (notification or overlay permission).
- Overnight soak of the VM side: the 19 October night run had §21 from the start and lost the VM to a WebView update (above). The 7-hour repeat by day passed every criterion; a whole night, with Play's overnight updates, is still to run once Linux mode notices and recovers (NEXT_AREAS.md area 3).
- Running on battery for hours, and Keep awake (not needed so far: it was off for every test above).
- Recovery without the user: our app noticing the VM is down and reopening the Terminal; whether that works from the background on Android 17.
