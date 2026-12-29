# How Sminarium's Linux Environment Works

Your Android phone already runs a Linux engine underneath. Normally, Android keeps that hidden and locks every app inside its own private box — there is no command prompt, no Python, no video converter, and no way to install everyday desktop tools without hacking the phone.

Sminarium packs a ready-made set of everyday Linux tools straight into a regular Android app. That lets AI coding agents run commands, write scripts, build charts, edit Office files, convert PDFs and videos, and open web pages — all on a spare phone, with no rooting, no unlocked bootloader, and no virtual machine.

If you have heard of **Termux** (the popular Linux toolkit for Android), that is the closest cousin. The main difference is that Sminarium ships a **fixed, ready-to-use snapshot** instead of asking you to type install commands yourself. On Google Play, the app starts small and downloads the core toolbox plus only the AI agents you pick during setup.

---

## Part 1 — How It Compares to Normal Linux

You get most of the everyday tools of a Linux laptop, minus the admin powers and heavyweight server features that Android does not allow inside an ordinary app.

<p align="center">
  <img src="linux-env/linux-comparison.jpg" alt="Editorial Venn diagram titled Linux vs. Sminarium on Android. Left circle (Normal Linux): root, apt, containers, compilers, and a dashed inset circle for Optional Debian VM (a full Linux guest on select Android 15+ devices). Right circle (Android Phone): spare phone, sandbox, Play modules, with a curved arrow saying Closest cousin: Termux. Overlapping center (Shared!): kernel, bash &amp; git, Python, PDF &amp; media, scripts." width="960">
</p>

A few everyday differences stand out right away:

- **No admin password or live app store.** Agents cannot run `sudo apt install`. You start with a fixed, tested toolbox instead of installing system packages on the fly.
- **No standard computer folders.** Android has no `/usr/bin` or `/etc` for apps. Everything stays neatly inside the app's own private folder, while shortcuts make common scripts feel right at home.
- **Written files cannot run directly.** Android stops apps from launching new programs straight out of writable folders. Sminarium's helper intercepts standard hooked launches and runs scripts cleanly — and when a caller bypasses those hooks (or to be safe everywhere), running an installed interpreter such as `bash script.sh` always works.
- **No containers or heavy compilers.** Docker, background system services, and C/Rust compilers are not included in the regular app.
- **One shared account.** All agents share the app's own user account — just like running them under your own user login on a laptop — while staying sealed off from every other app on the phone.

| Question | Normal Linux Computer | Sminarium Regular App *(primary)* | Optional Debian VM *(paused)* |
|---|---|---|---|
| **What it runs on** | Desktop PC, laptop, or cloud server | Spare Android 11+ phone (no root) | Built-in Debian VM on select Android 15+ devices |
| **Closest family** | Debian, Ubuntu, Fedora, Arch, Alpine | **Termux** (fixed, ready-to-use snapshot) | Standard **Debian** |
| **Adding tools** | Live `apt install`, compilers, Docker | Toolbox downloaded on demand; pure Python/JS installs work | Full `apt`, Docker, and native builds inside the VM |
| **Setup effort** | Buy/maintain a box, SSH, VPN | Install one app and pick your agents | Developer options, Terminal app, and port rules |
| **Phone reach** | N/A | Broad 64-bit ARM Android 11+ support | Pixel, select Exynos/MediaTek (not stock Snapdragon) |

---

## Part 2 — Inside the Phone Sandbox

Think of Android's app sandbox as a spare phone split into two side-by-side rooms resting on Android's foundation:

<p align="center">
  <img src="linux-env/inside-android-sandbox.jpg" alt="Cutaway editorial illustration titled Inside the Phone Sandbox. A smartphone sits on a dark slab labeled Android Foundation (Linux kernel, Sandbox walls). Left room: Tool Vault (Read-only, Can run) holding shelves of packaged binaries, tools, media reel, book, and agent figurines. Right room: Workbench (Writable, No direct run) with a drafting table, scripts, files, and browser window (note: extracted Python stdlib and pure-Python packages also live on this writable side after setup). Dashed Shortcuts arrows cross the wall at top, and an Exec helper figure carries a rolled script through an arched doorway below." width="960">
</p>

- **Tool Vault (read-only, can run):** Holds packaged binaries, native extensions, and whichever AI agents you downloaded. Android lets the app run programs stored here, and apps cannot overwrite them.
- **Workbench (writable, no direct run):** Holds your tasks, scripts, reports, charts, downloads — **and the extracted Python standard library and pure-Python packages** (`files/usr/`, kept writable until the archive digest changes, so a task's edits there persist for later tasks). Agents can edit files freely here, but Android blocks launching programs straight out of this room.
- **Shortcuts & Exec helper:** Shortcuts link familiar tool names from the Workbench to the Tool Vault. For standard hooked launches, the **Exec helper** hands a script written on the Workbench off to the right runner; it does not see direct OS calls that bypass those hooks (such as `ptyrun -setsid`), so invoking an installed interpreter explicitly (`bash script.sh`) is the always-reliable option.

### What Is Inside the Toolbox?

| Category | What is included | Good for |
|---|---|---|
| **Everyday shell & git** | `bash`, `git`, `ripgrep`, `fd`, `curl`, `wget`, `jq`, `yq`, `sqlite3`, `tar`, `zip`, GNU core utilities | Scripting, searching code, API calls, archives, and version control |
| **Python & Office/data** | Python 3.14, `pip`, NumPy, pandas, SciPy, Matplotlib, Word/PowerPoint/Excel (`paper-docx`, `paper-pptx`, `paper-xlsx`), `pypdf`, `fpdf2` | Analysis, charts, spreadsheets, slides, PDFs, and web requests |
| **Documents & PDFs** | `pandoc`, `typst`, Poppler, `qpdf` | Writing, converting, merging, and inspecting PDFs and reports |
| **Video & images** | `ffmpeg`, ImageMagick | Inspecting and converting audio, video, and images |

**Built-in browser:** Instead of bundling a second heavy desktop browser, Sminarium gives agents a lightweight command (`pba-browser`) that controls a hidden Android browser view inside the app. Agents can screenshot HTML reports they make or read public `https://` pages (with best-effort blocking of private/home network addresses; see [BROWSER.md](BROWSER.md)).

**Five AI agents (downloaded on demand on Google Play):**
- **Codex**
- **Claude Code**
- **Antigravity**
- **Pi**
- **Mistral Vibe**

All five speak the same local conversation protocol ([ACP.md](ACP.md)). On Google Play, setup downloads the shared core toolbox plus only the agents you choose ([PLAY_MODULES.md](PLAY_MODULES.md), [MISTRAL_VIBE.md](MISTRAL_VIBE.md), [MIN_ANDROID_VERSION.md](MIN_ANDROID_VERSION.md)).

---

## Part 3 — One Phone, Three Linux Dialects

Different AI agent makers ship their official programs for slightly different "dialects" of Linux. Rather than modifying or patching those official downloads, Sminarium plugs them straight into the same phone workbench — snapping in a small translation adapter only when a dialect needs one:

<p align="center">
  <img src="linux-env/three-dialects.jpg" alt="Editorial plug-adapter diagram titled One Phone, Three Linux Dialects. Three color-coded braided cables run from left to right into a Shared Workbench smartphone hub with terminal, git, chart, and browser icons. Native Android (Toolset, Codex, Antigravity, Pi) plugs straight in as a Direct fit. musl Linux (Claude Code) passes through a coral musl adapter. glibc Linux (Mistral Vibe) passes through a golden glibc adapter. Caption: Same phone, Zero patched binaries." width="960">
</p>

- **Native Android (direct fit):** The toolbox, Codex, Antigravity, and Pi speak Android's own dialect and plug straight in.
- **`musl` adapter (Claude Code):** Claude Code ships for a lightweight Linux dialect called `musl`. A small adapter lets the official download run unmodified while still launching the phone's normal tools.
- **`glibc` adapter (Mistral Vibe):** Mistral Vibe needs standard desktop-style Linux libraries (`glibc`). Its own adapter supplies them alongside an isolated Python setup so it never clashes with the main toolbox's Python.

---

## Part 4 — Honest Trade-Offs & Where to Improve

**What works well today**
- Runs on ordinary spare 64-bit Android 11+ phones and tablets — no root, custom ROM, or special chip needed.
- Zero manual setup: after the Play download (or immediately in a self-built lab APK), every user gets the exact same version-pinned tools.
- Official agent binaries stay untouched and unmodified.
- Shell, git, Python data/Office/PDF tools, `pandoc`, `typst`, `ffmpeg`, ImageMagick, and `pba-browser` cover most everyday research, coding, and document work.

**Known gaps compared to a normal Linux laptop or server**
- No bundled C or Rust compiler (`gcc`, `clang`, `cargo`) and no live `apt`, so Python or Node packages that compile native code on the device will fail unless pure Python/JS or pre-bundled.
- No Docker, Podman, containers, FUSE mounts, or `systemd`.
- Older Android versions (11–14) block more newer Linux system calls than Android 15–17, and Android 12+ limits how many background child processes an app may spawn.
- Tasks share one app user account rather than separate OS user accounts or containers.
- While the Tool Vault (`nativeLibraryDir`) is read-only, the extracted toolbox files in writable storage can still be modified by same-app tasks until the next archive update.

**Promising directions to improve**
- Add an optional developer/compiler download module (`clang`, `zig`, `make`) for users who want on-device native builds without bloating the base app.
- Consider splitting heavy optional tool groups (`documents`, `media`) into separate on-demand downloads.
- Measure and tune parallel child-process counts to stay comfortably under Android 12+'s background process ceiling.
- Keep refreshing tool and agent snapshots on a regular cadence for security and compatibility fixes.
- Revisit the optional Debian VM backend if stock Snapdragon phones gain full support and smoother background behavior.

---

## Part 5 — Technical Details (Under the Hood)

Everything below is for developers, reviewers, and curious readers who want exact module names, paths, shims, and OS boundaries.

<details>
<summary><strong>Play modules vs. lab APK, exact paths, and full package list</strong></summary>

#### Google Play vs. lab APK packaging
- **Google Play (`lab/android-auth-lab/bundle.py`):** A fresh install contains no `bash` or `python3`. **`host_core`** (toolset, Node `>=22`, shared loaders and MIT shims including the `musl` loader, `ptyrun`, and `tools-tree.zip` / `acp-runtime.zip` delivered as `libpba_tools_tree_zip.so` and `libpba_acp_runtime_zip.so`) and all five harness modules (`harness_codex`, `harness_claude`, `harness_agy`, `harness_pi` with `libpba_pi_runtime_zip.so`, `harness_vibe`) are available **on demand**. During host setup, `AgentParts.request()` / `PlayModuleStore` downloads `host_core` plus only the harnesses the user selected (for example, selecting Claude alone downloads `host_core` and `harness_claude`).
- **Self-built lab APK (`lab/android-auth-lab/build.py`):** Bundles `host_core` and all five harnesses up front, carrying the non-ELF archive as `assets/tools-tree.zip` (auth lab) or `assets/tree.zip` (tools lab).
- **Platform baseline:** Requires `arm64-v8a` and `minSdk 30` (Android 11+), built with `extractNativeLibs="true"` and 16 KB ELF page-alignment checks for modern Android 15+ devices ([MIN_ANDROID_VERSION.md](MIN_ANDROID_VERSION.md)).

#### Split filesystem & exact on-device paths
- **`lab/android-tools-lab/build.py`** puts every executable ELF, its `DT_NEEDED` shared-library closure, and every ELF inside data trees (such as Python `.so` extensions) into `lib/arm64-v8a/lib*.so`, which Android extracts into read-only `nativeLibraryDir`.
- Everything non-ELF (Python 3.14 stdlib, pure-Python `site-packages`, `magic.mgc`, `git` templates, `lib/ossl-modules`, Poppler data, ImageMagick config, fontconfig files) goes into the tools archive (skipping package `tests/` suites and unused stdlib pieces like `tkinter` and `idlelib`).
- At runtime, **`HarnessEnv.prepare()`** opens the archive via `openArchive()` (`libpba_tools_tree_zip.so` on Play, `assets/` in lab APKs), extracts it into **`files/usr/`** whenever the archive digest marker (**`files/usr.complete`**) changes, creates SONAME symlinks in **`files/ldpath/`**, and links real names (`files/usr/bin/jq`, `files/usr/bin/sh -> bash`, Python extensions) back to `nativeLibraryDir/lib*.so`.
- Stray files dropped into `files/usr/bin/` are cleaned on the next prepare. Edits made elsewhere under app-writable `files/usr/` (such as a modified `.py` file) persist until the archive digest changes and can be imported by later tasks, just like files modified inside a single-user installation on a laptop.
- **`files/usr/pyvenv.cfg`** is a regular file rewritten on every prepare so `python3 -I` and `-E` find the stdlib; empty regular **`__pycache__`** files are placed under `files/usr/lib` once per extracted tree to prevent bytecode writes even when `PYTHONDONTWRITEBYTECODE=1` is ignored.
- **Homes and workspaces:** harness homes live at `files/harness/<harness>/home`; one-shot job workspaces at `files/jobserver/jobs/<id>/work`; ACP session workspaces at `files/jobserver/acp/sessions/<id>/work`.

#### Exact 4-group closure (`lab/android-tools-lab/stage.py`)
- **`base`:** `bash`, `ripgrep`, `git`, `curl`, `fd`, `tree`, `file`, `jq`, `yq`, `sqlite`, `gawk`, `sed`, `grep`, `findutils`, `diffutils`, `patch`, `tar`, `gzip`, `xz-utils`, `zstd`, `unzip`, `zip`, `wget`, `coreutils`, `bc`.
- **`python`:** CPython 3.14, `pip`, `numpy`, `pillow`, `lxml`, `python-pandas` (Termux User Repository), `scipy`, `python-cffi` and `python-matplotlib` (local Docker Termux recipes), `cryptography`, `contourpy`, `kiwisolver`, plus 26 pure-Python PyPI wheels (`paper-docx`, `paper-pptx`, `paper-xlsx`, `et-xmlfile`, `XlsxWriter`, `typing-extensions`, `pypdf`, `requests`, `urllib3`, `idna`, `certifi`, `charset-normalizer`, `beautifulsoup4`, `soupsieve`, `python-dateutil`, `six`, `tabulate`, `markdown`, `tzdata`, `fpdf2`, `defusedxml`, `fonttools`, `pycparser`, `cycler`, `pyparsing`, `packaging`). The Paper Office forks keep the `docx`, `pptx`, and `openpyxl` import names.
- **`documents`:** `pandoc`, Poppler, `qpdf`, `typst`.
- **`media`:** `ffmpeg`, ImageMagick.
- **Skipped interactive Termux packages:** `termux-tools`, `termux-auth`, `termux-exec`, `termux-am`, `termux-keyring`, `dash`, `less`, `openssh`, `openssh-sftp-server`, `ncurses-utils`, `gnupg`, `pinentry`.

</details>

<details>
<summary><strong>Solving Android W^X (`libexec_compat.so`) and its limits</strong></summary>

Since `targetSdk 29`, Android refuses `execve()` directly from writable app storage with `EACCES`. Sminarium never patches upstream binaries; instead, `HarnessEnv` sets `LD_PRELOAD` to **`libexec_compat.so`** (`lab/android-tools-lab/native/exec-compat/exec_compat.c`, MIT-licensed):

- **No libc dependency:** Uses raw `aarch64` `svc #0` syscalls internally (`openat`, `close`, `read`, `execve`, `getcwd`) with weak references to both `__errno` (Bionic) and `__errno_location` (musl), so one binary loads into both C libraries.
- **Fast path untouched:** Successful `execve()` calls pass straight through to the kernel.
- **Rewrite on `EACCES` or `ENOENT`:** Maps `/data/data/com.termux/files/usr`, `/usr/bin`, `/usr/local/bin`, and `/bin` onto `$EXEC_COMPAT_PREFIX` (`files/usr`).
- **`#!` scripts and compatible Bionic ELFs:** Parses `#!` interpreter and optional single argument recursively through the same path mapping. For an ELF binary sitting in writable app storage, it retries via `/system/bin/linker64 <elf> <args...>`. This helps Bionic/Android-compatible `arm64` binaries run under W^X, **not** arbitrary desktop-Linux binaries: `exec_compat` does not select a `glibc` or `musl` loader for downloaded tools.
- **Hooked `exec` family only:** Provides `execve`, `execv`, `execvpe`, `execvp`, and `execl`/`execlp`/`execle` (because Bionic's `execvp`/`execl*` do not route through an interposable `execve()`), treating empty `PATH` entries as `.` and returning `ENAMETOOLONG` rather than truncating over-long paths. Calls that bypass preload hooks — such as raw syscalls made directly by a binary — are not intercepted.

</details>

<details>
<summary><strong>Three C libraries, four MIT shims, and environment wiring (`HarnessEnv.java`)</strong></summary>

All four compatibility shims under `lab/*/native/` are **MIT-licensed** (`REUSE.toml`), so loading them into agent processes places no AGPL condition on the agents.

| C Library | Dynamic Loader | Preload Shim | What it fixes | Hosted components |
|---|---|---|---|---|
| **Android Bionic** | `/system/bin/linker64` *(system OS)* | `libexec_compat.so` (all), `libexe_override.so` (Codex) *(both `host_core`)* | `exec_compat`: W^X & prefix rewriting. `exe_override`: raw `readlinkat` returning `$AUTHLAB_SELF_EXE` for `/proc/self/exe` so Codex finds sibling helpers next to its symlink | 4-group toolset, `node` (`>=22`), `ptyrun`, ACP npm adapters (`codex-acp`, `claude-agent-acp`, `pi-acp`), Codex (`harness_codex`), Antigravity (`harness_agy`), Pi (`harness_pi`) |
| **Alpine `musl`** | `libmusl_loader_exec.so --library-path <musl-lib>` *(`host_core`)* | `libomp_compat.so` *(`--preload`, `host_core`)* | Loopback `getifaddrs()` fallback (netlink is blocked) + UDP DNS via `$AUTHLAB_DNS` (no `/etc/resolv.conf`) + `$AUTHLAB_NODE_REAL` -> `$AUTHLAB_NODE_ALIAS` for Bun `.node` resolution | Claude Code (`libclaude_exec.so` in `harness_claude`, official `linux-arm64-musl` binary) |
| **Termux `glibc`** | `libvibe_glibc_ld.so --library-path <rt>/glibc/lib` *(`harness_vibe`)* | `libvibe_compat.so` *(`--preload`, `harness_vibe`)* | Loopback `getifaddrs()` fallback + `localhost` (`127.0.0.1` / `::1`) + UDP DNS via `$AUTHLAB_DNS` (Termux's `/etc/resolv.conf` and `/etc/hosts` are absent) | Mistral Vibe (`python-build-standalone` CPython 3.14 + wheels + Rust extensions in `harness_vibe`) |

- **Coexistence:** `musl` and `glibc` loaders take `--library-path` for their own process while leaving `LD_LIBRARY_PATH` intact for child Bionic tools (`bash`, `git`, `rg`).
- **Vibe's Python handoff:** `HarnessLaunch.java` writes `$VIBE_HOME/bash-env.sh` (`unset PYTHONHOME PYTHONPATH PYTHONNOUSERSITE BASH_ENV`) and exports `BASH_ENV`, so non-interactive shell commands spawned by Mistral Vibe use the toolset's Bionic `python3` cleanly instead of Vibe's glibc stdlib.
- **Missing Linux globals wired in `HarnessEnv.java`:**
  - TLS: daily PEM bundle at `files/cacert.pem` concatenated from `/system/etc/security/cacerts`, exported as `SSL_CERT_FILE`, `CURL_CA_BUNDLE`, `GIT_SSL_CAINFO` (plus `SSL_CERT_DIR`).
  - DNS: Bionic uses Android's `netd` natively; `musl`/`glibc` shims read Android `LinkProperties` DNS servers from `$AUTHLAB_DNS`.
  - Relocated Termux paths: `GIT_EXEC_PATH`, `GIT_TEMPLATE_DIR`, `GIT_CONFIG_NOSYSTEM=1`, `GIT_TERMINAL_PROMPT=0`, `GIT_PAGER=cat`, `MAGIC` (`magic.mgc`), `MAGICK_CONFIGURE_PATH`, `OPENSSL_MODULES` (legacy provider for `cryptography`), `MPLBACKEND=Agg`, `MPLCONFIGDIR` (`files/mplconfig`), and the `tzdata` wheel.
- **`pba-browser`:** `files/pba-bin/pba-browser` talks over Unix socket `files/browser.sock` to `BrowserHost` (Android WebView). Peer credentials check the app UID and `/proc/<pid>/environ` binds the request to a live `PHONEAGENT_SESSION`. Task-local HTML/SVG uses virtual origin `s<id>.pba.invalid` instead of `file://`. Public `https://` requests pass through a best-effort private-network filter ([BROWSER.md](BROWSER.md)).

</details>

<details>
<summary><strong>Process supervision, Android OS limits, and trust model</strong></summary>

- **Two `ptyrun` supervision paths:** `ptyrun` has no libc, so `HarnessLaunch.wrap()` passes `LD_PRELOAD` through `PHONEAGENT_LD_PRELOAD`. Every run is tagged with `PHONEAGENT_SESSION`:
  - **ACP sessions (`AcpLaunchers`, `keep=true`):** Run behind `ptyrun -setsid -keep`, a child subreaper that adopts orphaned grandchildren. Stopping one task calls `ProcessSupervisor.stopTask()`, walking session marker and `/proc` parent links, running a `SIGSTOP` freeze loop until every member stops, verifying start times against PID reuse, sending `SIGKILL`, waiting for keeper exit, and reporting survivors if cleanup cannot be confirmed.
  - **One-shot jobs (`HarnessLaunch.command()`, `keep=false`):** With `-setsid`, `ptyrun` calls `Setsid()` and execs the harness in place (`syscall.Exec`) with no keeper. In PTY mode (`ptyrun --`, e.g., Antigravity sign-in), `ptyrun` spawns a separate child with `Setsid` and `Setctty`, relays terminal I/O, and waits as its parent without becoming an ACP keeper. `SessionRunner.sweep()` calls `ProcessSupervisor.stopSession()` followed by `ProcessSupervisor.stopAppProcesses()`. Processes from `adb shell run-as` run in a separate SELinux domain and remain invisible (`/proc` uses `hidepid=invisible`).
- **Always-on lifetime:** Runs under a `specialUse` foreground service paired with an onboarding battery-optimization exemption (required since Android 12 for background foreground-service starts). `ApplicationExitInfo` (Android 11+) reports prior OS kills. A RAM-aware scheduler recommends 1–3 concurrent tasks.
- **App seccomp filter (`SIGSYS`):** Android kills disallowed syscalls with `SIGSYS` instead of returning `ENOSYS`, defeating runtime fallbacks. Blocked across Android versions: `faccessat2`, `openat2`, `fchmodat2`, `rseq`, `io_uring_setup`, `set_robust_list`. Unlocked gradually: `pidfd_send_signal`/`pidfd_getfd` (Android 12), `close_range` (13), `clone3`/`epoll_pwait2` (15), `landlock_create_ruleset` (16).
- **Phantom-process limit (Android 12+):** Android monitors forked background child processes and can kill them if more than 32 exist or CPU exceeds background thresholds.
- **Trust & pairing model:** App-private storage isolates sign-ins from *other Android apps*, not from same-UID harnesses (matching a single-user laptop). The optional [vault](VAULT.md) is **off by default**, applies only to the one-shot `SessionRunner` path (opening and sealing sign-ins around a run), and blocks ACP launch (`AcpLaunchers` refuses to start while enabled). The daily phone connects directly over mutual TLS 1.3 with pinned Android Keystore ECDSA P-256 keys ([PHONE_CLIENT.md](PHONE_CLIENT.md)).

</details>

<details>
<summary><strong>Reproducibility pins and Optional Linux VM mode</strong></summary>

- **Staging checks vs. build pins:** `stage_harnesses.py` verifies downloaded upstream sources against publisher checksums during staging (for example, checking Antigravity's tarball against Google's SHA-512 manifest entry before extracting the executable). `inputs.lock.json` (`lab/android-tools-lab/inputs.lock.json` and `lab/android-auth-lab/inputs.lock.json`) then pins the **SHA-256 hashes of the retained build inputs** read by `build.py` (`.deb` packages, wheels, extracted harness executables such as `agy`, Node, dynamic loaders, runtime archives), not necessarily every transient downloaded archive. Builds fail if any retained input is missing, altered, or unlisted. Build commands live in [AGENTS.md](../AGENTS.md).
- **Optional Linux VM mode (`lab/linux-vm`):** Talks to `agentd` inside Google's **Terminal** app (`com.android.virtualization.terminal`), a real Debian ARM64 VM on the Android Virtualization Framework (AVF). Gives unmodified Linux binaries, `apt`, and Docker/Podman with no W^X or app-seccomp limits — but testing is paused because stock firmware support excludes Qualcomm Snapdragon phones (non-protected VMs), requires Developer options, Port control, and disabling child-process restrictions, and swiping the Terminal task away stops the VM. See [LINUX_VM_MODE.md](LINUX_VM_MODE.md).

</details>
