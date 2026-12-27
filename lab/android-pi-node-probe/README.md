# Pi + Bionic Node Android app-process lab

> Early probe (October 2026), kept for reference. On the Pixel Tablet run device commands through `scripts/tablet` (AGENTS.md R4); commands for emulators use their own serial.

This isolated SDK-only lab asks whether real **Termux-built Bionic Node 24.18.0-1** and **`@earendil-works/pi-coding-agent@1.1.0`** run as ordinary Android app children: app UID, executable extracted by the installer into `nativeLibraryDir`, no Termux process, root or `adb shell` execution of Node. Package: `com.vokativ.phoneagent.pilab`; activity: `.PiProbeActivity`. Minimum API 29; compile/target API 36; x86_64 only; Java 8 source; SDK APIs only. The APK is a debug lab, not a consumer distribution.

The UI has a title, provenance summary, status and one **Run offline ladder** button. Intent extras opt into local or hosted model turns. Network permission and cleartext support exist for the loopback local endpoint; offline admission is an environment/protocol experiment, not an Android network sandbox.

## Observed results — 12 October 2026

Emulator integration only: Android 17 / API 37, x86_64, 16 KB pages; app UID 10232/nativeLibraryDir, no Termux install. Final APK SHA-256 `bad5fd384b62c1d53351ab41dca3a9910b5d19744bb7e5d9a9edd49a3f476099`, 127,243,652 B; no page-size compatibility dialog. Recorded final run: `~/.phone-based-agent-android-lab-pi/run-20261012T103746Z-ee6e8eaf08df/` (build/run JSON and `pi-rpc-idle-memory.txt`).

Final offline ladder PASS: Node 104 ms, runtime 202 ms, Pi version 502 ms, RPC including 30 s idle hold. Recorded idle child VmRSS/VmHWM 100,424 kB, 11 threads; child TOTAL PSS 97,070 kB/TOTAL RSS 100,036 kB, Activity TOTAL PSS 36,038 kB; two-process PSS ≈133 MB on this idle emulator, not physical/full active-tree clearance. Earlier first extraction 17.3 s is a supplied unrecorded sample, separate from cached RPC startup.

Live local turns **PASS 4/4 across two APK builds with identical native/runtime payloads**; final build 13.1 s. Model selected `read_synthetic_note`; actual tool log hash matched. Acceptance requires final text **contains** nonce; observed exactly equal in all runs. Official workstation llama.cpp b11564/Qwen2.5-3B through `adb reverse`, not phone or hosted inference. Recorded desktop control: `~/.phone-based-agent-android-lab-codexbionic/desktop-controls-20261012T103853Z/desktop-pi-node22-turn.txt`; server requests: `~/.phone-agent-harness-cache/llama/server-logs-20261012/llama-qwen2.5-3b.log`. Other historical figures/pins are supplied observations, unrecorded unless tied to these artifacts.

Hosted API-key nonce turns on 12 October 2026: **PASS** OpenAI `gpt-4.1-mini` in 7.588 s and Google `gemini-3.5-flash-lite` in 3.684 s, exit 0, actual `read_synthetic_note` tool-end/log correlation and final nonce absent from prompt. Earlier Google `gemini-2.5-flash-lite` remains **FAIL** (2.240 s, provider 404 model retirement, zero tokens/no tool), before recommended replacement PASS. Installed final APK digest above was unchanged. Approved stdin-only provisioning and pre-launch key deletion/absence checks passed for these lab tests only, with hard caps within US$1. Campaign conservative usage-based estimate $0.014 is not actual billing; Anthropic/OpenRouter unused. Private evidence: `~/.phone-based-agent-hosted-tests/run-20261012T140505Z/`, `run-20261012T142044Z/` and `run-20261012T142137Z/` under the same root. ARM64, physical 4 KB/16 KB devices, product mediation/confinement, lifecycle/Doze, battery/thermal, redistribution and Play policy remain open. The 12 October results are in git history (the consolidated spike document was removed 20 October 2026); this is API-key feasibility, not subscription OAuth.

## Explicit local inputs and staging

The builder **never downloads**, runs npm, compiles native code, modifies ELF, changes `PT_INTERP`/RUNPATH, fabricates versions or reads workstation authentication. The parent stages inputs outside the repository. Default cache: `$HOME/.phone-agent-harness-cache`.

For these runs, package SHA-256 matched the Termux primary-repo Packages index; index signature verification was **not recorded as an artifact**. For future staging, use a previously trusted Termux archive keyring to verify `dists/stable/InRelease`, then verify the exact Packages index SHA-256 and size against that signed release. Use matching stanzas' Filename/SHA256/Size for package retrieval/checks, plus the independent pins below. HTTPS alone is not index authentication; do not trust a newly fetched unverified key.

```sh
CACHE="$HOME/.phone-agent-harness-cache"
TERMUX_REPO=https://packages.termux.dev/apt/termux-main
mkdir -p "$CACHE"
chmod 700 "$CACHE"
curl --fail --location "$TERMUX_REPO/dists/stable/InRelease" -o "$CACHE/Termux-InRelease"
gpgv --keyring "$TERMUX_TRUSTED_KEYRING" "$CACHE/Termux-InRelease"
curl --fail --location "$TERMUX_REPO/dists/stable/main/binary-x86_64/Packages.gz" \
  -o "$CACHE/Packages-x86_64.gz"
```

Use the matching package index stanzas' `Filename` fields to fetch these exact files with `curl --fail --location "$TERMUX_REPO/$FILENAME" -o "$CACHE/$BASENAME"`. The builder independently matches the indicated filename patterns and requires exactly one match each, then verifies the following pins. Do not substitute a newer repository build if the pinned file has disappeared; obtain the exact retained artifact or stop.

| Staged filename | Required SHA-256 |
|---|---|
| `nodejs-lts_24.18.0-1_x86_64.deb` | `2a41c61c609993a7d897fed130adf4d6debb0b30713ab85bb47c2fc8373458ba` |
| `libc++_30_x86_64.deb` (`libc++_*_x86_64.deb`) | `c9bcd9a8067a19c9c0e4893a72d314a2e37d6b67ce8dd05c67b9bbacad044b4f` |
| `openssl_3.6.5_x86_64.deb` | `540f144592d23d35672976e175ede1b5d8cf464f153f646df5d4e6dcd8491a15` |
| `c-ares_1.34.8_x86_64.deb` | `c5d6194d69a04089040ca50dad96ed7df8773bd3c3d7c4be7d1dd5661ceae6b4` |
| `libicu_78.3_x86_64.deb` | `19fa8c4d828719f465d523983b1e0d833e4130bb22790104638965d97e27fe60` |
| `libsqlite_3.54.0_x86_64.deb` | `8c15e92cef3cb7dc387644c438aa35abab408e3211fcc9c0da6f35cfa0213202` |
| `zlib_1.3.2_x86_64.deb` | `c61b089dd30981452f5953b2bad4c4e7857062b2abd971f87fb0aec441bc02f4` |

Before extracting, verify with `sha256sum --check` using a parent-generated private checksum file containing the table's pins and filenames. Extract every pinned package to the **same fresh** `$CACHE/node-extract/` using `dpkg-deb -x "$CACHE/$BASENAME" "$CACHE/node-extract"`. This produces `data/data/com.termux/files/usr/bin/node` and `lib/`; preserve its library symlinks. No executable from this tree is launched during packaging. Provenance records both pinned source .debs and every actual extracted ELF's digest; staging remains a parent-controlled extraction step, not cryptographically attested reconstruction by this builder.

Stage Pi in a fresh directory (not a workspace with auth/session files):

```sh
mkdir -p "$CACHE/pi-install"
chmod 700 "$CACHE/pi-install"
(cd "$CACHE/pi-install" && \
  npm install --ignore-scripts --no-bin-links --no-audit --no-fund --omit=dev \
    @earendil-works/pi-coding-agent@1.1.0)
```

`--no-bin-links` is required because default npm `.bin/` symlinks are deliberately rejected. It does not remove package JavaScript or change the pinned Pi version. The builder verifies the installed Pi version, records the lock digest and every lock package's name/version/license/resolved/integrity (including absent optional packages), and records installed package license fields separately where the lock omits them. These metadata and hashes are evidence, not a release attestation or transitive license clearance.

## Build

Installed Linux x86_64 JDK 17 and Android SDK platform 36/build-tools 36.0.0 are required. NDK 28.2.13676358 is the reference environment but is **not used** here; `--ndk` is accepted only for recipe parity. Python standard library only:

```sh
python3 lab/android-pi-node-probe/build.py \
  --sdk "$HOME/Android/Sdk" \
  --termux-usr "$CACHE/node-extract/data/data/com.termux/files/usr" \
  --termux-debs "$CACHE" --pi-install "$CACHE/pi-install"
```

The output root (default `~/.phone-based-agent-android-lab-pi`; `--stream NAME` builds into `<root>/streams/NAME/` with the root's key) must be owned by the current user with mode 0700. A unique `run-.../` contains `pi-node-lab.apk`, `build-result.json`, `build-provenance.json` and the dedicated debug signing certificate; files are mode 0600. The dedicated `lab-debug.keystore` remains at the private output root. After a successful build the newest 3 finished runs are kept (the run just built is one of them; a run pinned with a `KEEP` file is kept besides; `--keep N`, `PBA_LAB_KEEP`); older runs and failed ones are deleted, and a build refuses to start with less than 10 GiB free (`--min-free-gb`, `PBA_LAB_MIN_FREE_GB`; see `lab/clean.py` and TESTING.md "Build output retention"). The script emits one JSON line with the deliverable paths and signed APK digest; compilation/signing tool output is recorded, not mixed into that line. Mutable staging is removed even on failure. The keystore is lab-only, never production.

Packaging rules:

- Follow `DT_NEEDED` transitively from Node through the staged `lib/`; only `libc.so`, `libm.so`, `libdl.so`, `liblog.so` are Android-system exemptions. Unresolved dependencies fail. `libz.so.1` is **not** the system `libz.so`.
- Preserve ELF byte streams. Node must be x86_64 ET_DYN with `/system/bin/linker64`; every packaged ELF must have 16 KiB-compatible PT_LOAD offsets/virtual addresses and alignment at least `0x4000`. Metadata includes DT_NEEDED/SONAME/RUNPATH/RPATH; none is patched.
- Installer-safe entries: Node becomes `lib/x86_64/libnode_exec.so`; `lib*.so` names stay unchanged; version suffixes mangle deterministically (`libz.so.1` → `libz_so_1.so`, `libcrypto.so.3` → `libcrypto_so_3.so`). `assets/native-map.json` records needed name, APK entry, extracted filename, SHA-256 and size.
- `assets/pi-runtime.zip` is STORED in the APK; its payload members are deflated. All node_modules symlinks/escaping paths are rejected. ELF/Mach-O/PE magic files and Pi coding-agent `examples/` are excluded with digest/reason evidence and example count/bytes. WASM is retained. Pi's platform-native TUI helpers are gated to darwin/win32 or linux+DISPLAY; Android Node must actually report `android` in the runtime stage.
- `pi-runtime-manifest.json` inventories every **payload** member. Its own archive entry is verified against the identical external manifest asset and the digest in build provenance; self-hashing is intentionally not attempted.
- APK native entries are STORED, `zipalign -P 16 -f 4` aligned, then signed v1/v2/v3 with v4 disabled. Manifest uses `extractNativeLibs=true`.

## Install and run

Use an emulator selected by **`ANDROID_SERIAL`** (no serial, endpoint or PIN belongs in this repository). Set `APK` to the path printed by the builder.

For a large APK, push compressed transport, then invoke package installation:

```sh
adb -s "$ANDROID_SERIAL" push -z zstd "$APK" /data/local/tmp/pi-node-lab.apk
adb -s "$ANDROID_SERIAL" shell pm install -r /data/local/tmp/pi-node-lab.apk
adb -s "$ANDROID_SERIAL" shell rm /data/local/tmp/pi-node-lab.apk
```

Alternatively: `adb -s "$ANDROID_SERIAL" install -r "$APK"`.

Offline ladder (no model call):

```sh
adb -s "$ANDROID_SERIAL" shell am start -n com.vokativ.phoneagent.pilab/.PiProbeActivity \
  --ez auto_run true --es mode offline
```

For external idle-memory sampling after both RPC responses, add `--ei hold_seconds 30` (0..120; default 0). One run at a time; another intent while running is refused, not queued. Force-stop only when deliberately cancelling a run; destruction kills the active child and the worker attempts to reap/save evidence.

### Live local: workstation llama.cpp, not phone inference

The parent starts its explicit llama-server build/model on the workstation, for example llama.cpp **b11564** serving Qwen2.5 3B Instruct under model ID `qwen2.5-3b-instruct` on loopback port 18080. It must expose OpenAI-compatible `/v1`, support model-selected tool calls and remain reachable for the deadline. Then:

```sh
adb -s "$ANDROID_SERIAL" reverse tcp:18080 tcp:18080
adb -s "$ANDROID_SERIAL" shell am start -n com.vokativ.phoneagent.pilab/.PiProbeActivity \
  --ez auto_run true --es mode live_local \
  --es base_url http://127.0.0.1:18080/v1 --es model_id qwen2.5-3b-instruct \
  --ei turn_deadline_seconds 600
```

`base_url` must match `^http://127\.0\.0\.1:[0-9]{2,5}/v1$`; model ID must match `^[A-Za-z0-9._:/-]{1,128}$`. No workstation IP is passed. The app writes only its private lablocal `models.json`: OpenAI completions API, dummy `lab-local-no-key`, text-only, 32768 context/1024 maxTokens/no reasoning. `PI_OFFLINE=1` blocks Pi update behavior but does not prohibit this explicitly selected local model request. Remove forwarding afterwards with `adb -s "$ANDROID_SERIAL" reverse --remove tcp:18080`.

### Live hosted: explicit one-shot key and cost guard

Supported built-in providers: `openai`, `anthropic`, `google`, `openrouter`. In a **local private file outside the repo**, put one line using the matching variable: `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, or `OPENROUTER_API_KEY`. Do not type a key in chat, commands/argv, intent extras or logs. Have the parent provision this file using its secret-management workflow; this lab never reads workstation auth stores.

**Do not use the following provisioning command without explicit user approval:** it uses `run-as` to WRITE the key. Stdin-only provisioning/deletion was explicitly approved and exercised for the completed 12 October 2026 lab campaign only; that does not authorize future users or runs. Approval for provisioning is separate from spend consent and applicable hard provider-side caps. Once approved, start the app to establish `files/`, then stream the private file via stdin, never argv:

```sh
adb -s "$ANDROID_SERIAL" shell run-as com.vokativ.phoneagent.pilab \
  sh -c 'umask 077; cat > files/harness-secret.env' < "$PRIVATE_KEY_FILE"
adb -s "$ANDROID_SERIAL" shell am start -n com.vokativ.phoneagent.pilab/.PiProbeActivity \
  --ez auto_run true --es mode live_hosted --es provider openai \
  --es model_id gpt-4.1-mini --es max_cost_usd 0.25 --ei turn_deadline_seconds 600
```

The exercised options are `--es provider openai --es model_id gpt-4.1-mini` above, or `--es provider google --es model_id gemini-3.5-flash-lite` with the matching privately provisioned `GEMINI_API_KEY`. The retired `gemini-2.5-flash-lite` returned 404 and is not the replacement example.

The activity reads and deletes the mode-0600 key file as the **first live_hosted step, before validation, native/runtime preparation or any child launch**. It passes the value only to the live Pi child's cleared environment. Evidence contains variable name and length, never the key; retained strings are redacted before persistence. Logcat contains fixed stage/status/timing only. Hosted consumption/deletion and subsequent file absence were confirmed in the completed OpenAI/Google tests.

`max_cost_usd` defaults to 0.25, must be positive and at most 1.0; a numeric intent extra or string is accepted. Usage snapshots are cumulative within one assistant message and are not double-counted; more than the cap triggers an RPC abort and FAIL `cost_cap`. More than four `turn_start` events also aborts. This is a **provider-reported, reactive cost guard**, not a hard billing limit: a provider may report cost only at completion or omit pricing, so actual spend can overshoot. `turn_deadline_seconds` is 1..1200, default 600. A hosted run is optional and paid; an offline/local PASS does not require it.

Require a provider-side **hard** cap before any future paid run, with approved per-run/aggregate limits; do not run if unavailable. The reactive Pi guard and a soft billing alert are not substitutes. The completed campaign's hard-cap/provisioning approval does not carry forward.

### Useful two-prompt file workflow — observed app-UID PASS

The file workflow passed on the 16 KB Android emulator using Pi1.1.0, Bionic Node24.18.0 and requested Google `gemini-3.8-flash`: actual built-in reads, `write`, then `edit` in one RPC process. Combined time25.957s; retrieved initial/final reports were422/708B, correctly changing Maple110/3 to Birch95/9. Evidence: `~/.phone-based-agent-stronger-tests/android-pi-20261012T154131Z/`; APK SHA-256 `c11f4170dc02ada31b0e64e763940f53eafda94c472e39ef45ad7c9616606657`. This is hosted inference with an API key, not subscription OAuth or phone-local inference.

`scenario` defaults to `nonce`, retaining the ladder above. Set `--es scenario workflow` with a live mode for the useful task. Further runs require separately approved one-shot provisioning and provider hard caps:

```sh
adb -s "$ANDROID_SERIAL" shell am start -n com.vokativ.phoneagent.pilab/.PiProbeActivity \
  --ez auto_run true --es scenario workflow --es mode live_hosted \
  --es provider "$PROVIDER" --es model_id "$MODEL_ID" \
  --es max_cost_usd 0.10 --ei turn_deadline_seconds 300
```

The same scenario also supports `live_local` with the existing loopback `base_url`/`model_id` extras. Workflow runs require a live mode; `offline` is rejected without generation. The usual offline controls still precede the live workflow.

Workflow launches the genuine Pi RPC process with `--tools read,write,edit --thinking off`, **without** the synthetic-note extension or bash. App control sends only the two user prompts, observes RPC events and snapshots files; Pi owns model/tool orchestration. The first prompt reads `brief.md` and `offers.csv`, then writes `report.md`. App code waits for successful p1 response and `agent_settled`, preserves the actual initial file, then sends p2 to the **same process**. The second prompt rereads the report/source and edits the report for maximum delivery 10 days instead of 7, keeping budget USD110.

`--thinking off` is the requested configuration. Recorded model events reported effective `low`, with zero reasoning tokens; do not infer that the provider honored “off”. The API key is deleted from the provisioning file before launch, but lives in the child environment during generation: this disposable lab does not prove secret isolation from arbitrary harness file tools.

The source rows are Cedar USD120/5days, Birch USD95/9days and Maple USD110/3days, all available. A SecureRandom verification value appears in the source CSV and brief, never either prompt. Correct initial recommendation is Maple110/3; revised is Birch95/9. File acceptance independently checks the heading, all three comparison rows/prices/delivery, Recommendation and Verification sections, revision explanation, unchanged input fixtures and differing initial/final hashes. A workflow PASS also requires successful model-selected built-in reads of both inputs (and the report on revision), `write` of `report.md` initially and `edit` on revision, prompt settlement and clean exit. Final chat alone cannot pass.

Each prompt has its own deadline (default300s, existing1..1200 override) and at most20tool executions; the hosted cumulative reactive cost cap spans both prompts. The old four-turn nonce cap remains unchanged. Usage/cost are estimates, not a provider hard billing limit.

Before transient work cleanup, the app saves mode0600 source fixtures and actual report snapshots under mode0700 `files/workflow-artifacts/<run_id>/`: `offers.csv`, `brief.md`, `report-initial.md`, `report-final.md`, `rpc-events.jsonl` and `rpc-evidence.json`. Absent reports are recorded as missing, never fabricated. These artifacts survive usual stage cleanup; uninstall/app-data clearing removes them. Full JSONL records are privately retained up to16MiB with key-value redaction; overflow fails the workflow. Stderr remains the explicitly bounded prefix in evidence. This is not process-group confinement.

Result additions: `scenario`, `workflow_status`, `workflow_artifact_directory`, `workflow_initial` and `workflow_revision`. Each summary exposes source path, retrieval `filename`, actual bytes/content/SHA256, per-content acceptance booleans, tool/model-call and usage-object counts, tool events, usage objects, and evidence/event filenames. Pi model-call count is observed assistant message starts. `stages[]` includes the overall `workflow` RPC stage instead of `synthetic_note_turn`. Retrieve each path reported in a summary using the existing read-only route, for example:

```sh
adb -s "$ANDROID_SERIAL" exec-out run-as com.vokativ.phoneagent.pilab \
  cat "files/workflow-artifacts/$RUN_ID/report-initial.md" > "$PRIVATE_INITIAL_FILE"
adb -s "$ANDROID_SERIAL" exec-out run-as com.vokativ.phoneagent.pilab \
  cat "files/workflow-artifacts/$RUN_ID/report-final.md" > "$PRIVATE_FINAL_FILE"
```


## Runtime commands and acceptance

Every child gets fresh `files/pi-lab/run-<uuid>/{home,tmp,agent,work}/`, cwd `work/`, and a cleared environment containing only `PATH=/system/bin`, HOME, TMPDIR, PI_CODING_AGENT_DIR, LD_LIBRARY_PATH, PI_SKIP_VERSION_CHECK=1, PI_TELEMETRY=0, the mode-specific PI_OFFLINE and (live only) nonce/tool-log variables plus the hosted key variable. NODE_OPTIONS is absent. Private per-child state is deleted after reaping; the verified runtime cache is kept. `files/pi-lab/ldpath/` is freshly recreated with needed-name symlinks into nativeLibraryDir after every extracted native file's hash/size is verified.

Let `NODE=<nativeLibraryDir>/libnode_exec.so`, `CLI=<runtime>/node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js`, and `COMMON='--no-session -ne -ns -np -nc --no-themes --no-mcp'`:

1. `NODE --version` (20 seconds): actual `v24.18.0`.
2. `NODE -e <fixed runtime JSON script>` (20 seconds): version/versions, android/x64 platform, execPath, OS/CPU/memory, timezone/Intl, randomUUID, fetch and localhost DNS plus `/proc/self/status` VmHWM/VmRSS.
3. `NODE --use-bundled-ca CLI COMMON --version` (60 seconds, offline): actual stdout `1.1.0`.
4. `NODE --use-bundled-ca CLI COMMON --mode rpc --no-tools` (90 seconds + hold): send IDs s1/get_state and m1/get_available_models; require both success responses, optional idle hold, stdin EOF then exit within 10 seconds.
5. Live modes only: `NODE --use-bundled-ca CLI COMMON --mode rpc --provider <provider> --model <model_id> -e <runtime>/extension/synthetic-note-tool.js --tools read_synthetic_note --thinking off`. Send p1/prompt, require a started prompt and `agent_settled`, then EOF/reap. The model must choose the tool, not merely say it did.

RPC stdout is strict UTF-8 LF-delimited JSONL (one trailing CR stripped; record bound 1 MiB; overflow/invalid syntax/unterminated EOF FAIL). Retained stdout/stderr are each 64 KiB while readers keep draining. Deadlines kill/reap **only the direct child**; grandchildren are not process-group-killed. This is not a production process-tree cleanup guarantee.

The live prompt asks to read `synthetic-note-1` and return only its verification code. A fresh SecureRandom `PILAB-` nonce plus twelve uppercase alphanumeric characters lives only in a private mode-0600 file read by the extension. PASS requires a successful tool_execution_end correlated by toolCallId to a real extension log record with the matching nonce hash/known note, nonce absent from the prompt, and the last assistant message text containing it. Merely returning a guessed nonce, a tool-call block without execution, tool errors, a started prompt without `agent_settled`, malformed RPC, timeout or nonzero child exit do **not** pass.

## Evidence

```sh
adb -s "$ANDROID_SERIAL" exec-out run-as com.vokativ.phoneagent.pilab \
  cat files/pi-probe-result.json > "$PRIVATE_RESULT_FILE"
adb -s "$ANDROID_SERIAL" logcat -d -s PiLab:I
```

Redirection targets must be private/outside the repository. Evidence retrieval uses `run-as` only to read app-written evidence. The separate key-provisioning WRITE above requires explicit user approval; neither route executes the harness. `AtomicFile` writes mode-0600 `files/pi-probe-result.json`.

Evidence schema **1**: mode/run_id/UTC start and finish; app UID/PID/SELinux; API/release/ABIs/page size; nativeLibraryDir and installed APK digest/size; embedded provenance digest; native-map digest and extracted verification; exact link targets/creation outcomes/LD path; runtime ZIP+manifest digests, extract_ms, member count and reuse; `stages[]`; overall PASS/FAIL; limitations and cleanup/experiment errors. Every attempted stage includes relativized argv, cwd/run directory, wall_ms/deadline, exit code plus explicitly non-authoritative signal-ish description, timed_out, reaped status, bounded stdout/stderr and counts/truncation. Blocked ladder stages record no launch.

RPC adds first-response latency, correlated responses, event counts and success flags. Live turns add prompt disposition, tool start/end metadata and args, assistant tool-call blocks, final assistant text (2 KiB UTF-8 retained), usage snapshots, cumulative reported cost, turn/abort evidence, tool-log records, synthetic nonce+hash and the three acceptance booleans. Synthetic nonce is not a secret. Build-result schema 1 includes source/tool/input/dex/native digests, ELF metadata, pinned .debs, lock/package/license inventory, runtime exclusions and manifest/ZIP digests, signing certificate digest, command records and final aligned APK digest/entry offsets.

## Scope and non-passes

Only actual app-process evidence counts. Running Node/Pi inside Termux, `adb shell`, `run-as` or directly on the workstation is not this experiment. Local model inference is on the workstation, not phone-native and not a hosted provider. Emulator results say nothing about physical hardware. RPC/tool success does not establish Android support, app lifecycle/background survivability, policy acceptance, thermal/battery/storage budgets, latency targets or product readiness.

Product authority follows the gates in LAUNCH_GATES.md; personal-data workloads (mail, calendar, contacts, messages through connectors) are out of scope today and have no gate there (the old requirement is under "Facts"). Pi tool configuration is not OS confinement. The lab runtime reuse trusts its `.complete` marker without rehashing all members; this is not the product release-set verification gate. Product cache identity/verification, interrupted upgrade/rollback and resource selection follow the packaging gates in LAUNCH_GATES.md.

Artifacts are **Termux-built**. Declared upstream licenses: Node MIT, OpenSSL Apache-2.0, ICU Unicode, zlib, c-ares MIT, SQLite public domain, libc++ Apache-2.0-with-LLVM-exception; Termux package build scripts Apache-2.0. Package metadata is retained but `transitive_consumer_release_rights_cleared` is **false**. Do not ship this APK as a cleared consumer release.
