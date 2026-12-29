# Tools lab

Tests the command-line tools we intend to ship by running them **inside an app's own UID and SELinux domain**, the context a harness runs in. For an approachable-to-technical overview with diagrams of how this Termux-derived environment works and compares to normal Linux, see [`docs/LINUX_ENVIRONMENT.md`](../../docs/LINUX_ENVIRONMENT.md). Results and analysis: `docs/TOOL_TESTS.md`.

## Build and run

```sh
lab/android-tools-lab/recipes/build.sh python-cffi python-matplotlib   # only to rebuild our own packages (Docker; recipes/README.md)
python3 lab/android-tools-lab/stage.py      # download + verify Termux/TUR packages and PyPI wheels into the cache
python3 lab/android-tools-lab/stage.py --local-only   # swap only our rebuilt .debs (recipes/) into the existing stage
export JAVA_HOME=$HOME/.local/share/mise/installs/java/temurin-17 PATH=$JAVA_HOME/bin:$PATH
python3 lab/android-tools-lab/build.py      # prints the APK path and per-group sizes
python3 lab/android-tools-lab/build.py --verify-only [--against <earlier build-provenance.json>]   # check inputs only
python3 lab/android-tools-lab/build.py --update-lock   # only after a deliberate re-stage; commit inputs.lock.json
scripts/tablet adb install -r <apk>
scripts/tablet adb shell am start -f 0x10008000 -n com.vokativ.phoneagent.toolslab/.ToolsLabActivity --es action selftest
#   optional: --es groups base,python,documents,media   (platform checks always run)
#   or without taking the screen (keeps running while another app is in front):
scripts/tablet adb shell am start-foreground-service -n 'com.vokativ.phoneagent.toolslab/.ToolsLabActivity$RunService' --es action selftest
scripts/tablet adb shell am start ... --es action exec --es cmd "$(printf '%s' 'magick -version' | base64 -w0)"   # ad-hoc command
scripts/tablet adb exec-out run-as com.vokativ.phoneagent.toolslab sh -c 'cat files/runs/$(cat files/runs/latest)/output.log'
```

The `$` of `…ToolsLabActivity$RunService` must reach the device shell inside single quotes, as above; otherwise `am` answers "Error: Not found; no service started" and a stale run is read as the new result (1 November 2026). `run-as` takes one plain command: `run-as <pkg> sh -c "du …; ls …"` sent through `scripts/tablet bash -c '…'` printed the whole `files` tree (3,664 lines), so call `run-as` once per command (`run_selftest.sh` says the same). The activity requires `android.permission.DUMP`, so only `adb` can start it. Lab only, like the auth lab. On the Pixel Tablet, hold the lock for a whole install-plus-test as one unit, for example `scripts/tablet bash -c 'adb install -r <apk> && adb shell am start …'`, or run the packaged selftest: `scripts/tablet lab/android-tools-lab/run_selftest.sh [apk]` (AGENTS.md R4).

## How it works

- **`stage.py`:**
  - resolves the Termux package closure of four groups (base, python, documents, media) over three sources, in order of precedence:
    - our own builds ([`recipes/`](recipes/README.md): cffi, matplotlib), checked against `recipes/local-packages.json`;
    - Termux main;
    - the Termux User Repository (TUR), for pandas, the one package Termux main lacks;
  - downloads each `.deb` and checks its SHA-256 and size against its index;
  - extracts only the Termux prefix, refusing paths that escape it;
  - fetches pure-Python wheels and checks them against PyPI's SHA-256.

  Paper Office (`paper-docx`, `paper-pptx`, `paper-xlsx`) replaces python-docx, python-pptx and openpyxl: the forks keep those import names and must not be installed alongside them.
- **`build.py`:**
  - checks every file it reads from the cache against [`inputs.lock.json`](inputs.lock.json) and fails on any unlisted, changed or missing input (backlog §13); the auth lab checks the same lock for the toolset;
  - puts every ELF the tools need (executables, their `DT_NEEDED` closure, and ELF files inside data trees such as Python extension modules) into `lib/arm64-v8a/`, where Android allows execution;
  - puts the rest (the Python standard library, `file`'s magic database, ImageMagick config, packaged scripts) into `assets/tree.zip`;
  - records group sizes, 16 KB alignment and provenance;
  - builds the same APK entries and provenance from any checkout of the same sources and cache, except the build time; [`tests/compare_builds.py`](tests/compare_builds.py) compares two builds (entries, provenance and signatures; needs the SDK's `apksigner`) (backlog §13, "Compiled objects").
- **`ToolsLabActivity`:**
  - extracts the tree to `files/usr` and links every ELF back under its real name;
  - builds the environment (`PATH`, `LD_LIBRARY_PATH` through an `ldpath` directory of soname links, Android's CA store, `PYTHONHOME`, `OPENSSL_MODULES`, `MPLBACKEND=Agg`, `MPLCONFIGDIR`, `MAGIC`, `MAGICK_CONFIGURE_PATH`, `GIT_*`);
  - loads `native/exec-compat/exec_compat.c` with `LD_PRELOAD`.
- **`assets/selftest.sh`:** one functional check per tool. The `platform` group records what Android itself allows, with and without the shim.

## Workarounds

| Problem | Workaround |
|---|---|
| Android refuses `execve()` of scripts and binaries in app storage | `exec_compat` retries through the interpreter, or `/system/bin/linker64` for ELF files |
| Bionic's `execvp`/`execl*` bypass an `execve` hook | `exec_compat` provides the whole exec family |
| Termux paths compiled in (`/data/data/com.termux/files/usr/bin/sh`, …) | `exec_compat` maps them onto `files/usr`; `sh` is a link to bash |
| `/usr/bin/env` does not exist on Android | Mapped to `files/usr/bin/env` (GNU coreutils) |
| `file`, ImageMagick and git look for data under the Termux prefix | `MAGIC`, `MAGICK_CONFIGURE_PATH`, `GIT_TEMPLATE_DIR` |
| No zoneinfo tree on Android | `tzdata` wheel |
| OpenSSL looks for its providers under the Termux prefix (cryptography loads the legacy provider at import) | `OPENSSL_MODULES`, and `lib/ossl-modules` is packaged |
| matplotlib has no GUI toolkit and wants a writable config/cache directory | `MPLBACKEND=Agg`, `MPLCONFIGDIR=files/mplconfig` |
| Android freezes the processes of a backgrounded (cached) app, so a selftest stalls and checks time out | Start runs through the `RunService` foreground service, which is not frozen (a run started from the activity stalls once another app, such as the Linux Terminal, comes to the front) |
