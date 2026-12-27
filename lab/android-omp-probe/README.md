# OMP Android app-UID diagnostic lab

> Early probe (October 2026), kept for reference. On the Pixel Tablet run device commands through `scripts/tablet` (AGENTS.md R4); commands for emulators use their own serial.

Package: `com.vokativ.phoneagent.omplab`. **Real OMP18.10.2 execution, native tools and hosted file generation are now observed under Android app UID on the4KB Linux/PRoot route**; the Bionic and16KB failures remain separate. It packages unchanged Termux Bun1.4.3, Bionic Node24.18.0-1, npm OMP18.10.2 and the official full Linux standalone. Normal permissions are `INTERNET` and `ACCESS_NETWORK_STATE`; min29/target36, debuggable, backup disabled, native libraries installer-extracted. No ELF patch, native stub, fabricated exports, fake root or substitute harness.

## Paired emulator diagnosis and resolved configuration blockers

| Boundary | Android17/API37 x86_64,16384-byte pages | AOSP Android15/API35 x86_64,4096-byte pages |
|---|---|---|
| Same unmodified Termux Bun1.4.3 | Version/help start; every real JS/JIT/smol/GC variant aborts134 | All corresponding JS variants execute the real marker |
| Bionic OMP native target | Android native target not published | Actual OMP import rejects `Unsupported platform android-x64` |
| Direct unchanged GNU loader/OMP | Loader127: ELF load address/offset not page-aligned | SIGSYS159 before main; trace identifies `access("/etc/ld.so.preload", R_OK)` |
| Real Android PRoot + GNU OMP | No16KB success claimed | Actual libc control, version/help, provider calls and native file tools work |

Paired proof: `~/.phone-based-agent-stronger-tests/android-omp-20261012T173024Z/` and `android-omp-4k-20261012T173024Z/`. API/kernel/CPU also differ: **not a page-size-only controlled experiment**. Unmodified official Bun profile disassembly contains the actual4KB `WTF::pageSize` guard; stripped Bun and standalone OMP have corresponding sysconf/abort guards. Runtime JIT/GC switches did not fix the16KB cell. A genuine source rebuild or separate ARM target needs its own proof; this is not universal Android impossibility.

The stock4KB GNU failure was an Android app-seccomp syscall mismatch, not missing glibc or proof that GNU software cannot run. Real [Termux PRoot5.1.107.96](https://github.com/termux/proot/blob/v5.1.107.96/src/tracee/seccomp.c) maps legacy `access` to actual `faccessat`; unsupported operations can still return `ENOSYS`. It does not remove Android's app UID, SELinux or seccomp policy.

Subsequent native-loading failure was also real configuration: canonical `.node`→`.so` symlinks were parsed as JavaScript, while embedded extraction hit unsupported rename syscalls. `native_cache_mode=bind` uses real PRoot filesystem mappings to expose the unchanged installer-extracted baseline/modern libraries at their expected versioned `.node` paths. `PI_NATIVE_VARIANT=baseline` is the supported implementation selection, not a CPU/OS spoof. Direct addon diagnostics use actual `process.dlopen`, not fabricated module exports.

The first provider request failed `getaddrinfo EAI_AGAIN` with zero tokens. `android_dns=true` reads the actual active network's `LinkProperties` DNS and binds a private resolver file to `/etc/resolv.conf`; active Private DNS is refused, not bypassed. Transfer timeouts, install peak-storage failures and repeated diagnostic-tree extraction were infrastructure failures; verified runtime extraction is now shared once per run, and per-stage progress evidence persists.

## Build and launch (parent-owned gates)

Python standard library builder reuses the Pi lab's SDK36/JDK17 recipe and its bounded ELF reader. It checks pinned Node closure debs and Bun deb SHA, verifies packaged Bionic ELF bytes occur inside those pinned debs, traverses DT_NEEDED, verifies Bionic interpreters and 16KB alignment for Bionic payloads, inventories source/native/tool/lock digests, verifies OMP package/installed-lock versions, and signs using a dedicated private debug key. Output is a fresh mode0700 directory outside the repo; files0600. No builder downloads or runs the staged harnesses. Builder invocation itself compiles and packages, so only the parent runs it.

```sh
CACHE="$HOME/.phone-agent-harness-cache"
python3 lab/android-omp-probe/build.py \
  --strace-root "$CACHE/strace-android/extract/data/data/com.termux/files/usr" \
  --strace-inventory "$CACHE/strace-android/inputs.json" \
  --linux-userland "$CACHE/omp-linux-userland" \
  --proot-root "$CACHE/proot-android/extract/data/data/com.termux/files/usr" \
  --proot-inventory "$CACHE/proot-android/inputs.json"

adb -s "$ANDROID_SERIAL" install -r /PRIVATE/BUILD/omp-probe-lab.apk
adb -s "$ANDROID_SERIAL" shell am start \
  -n com.vokativ.phoneagent.omplab/.OmpProbeActivity \
  --ez auto_run true --es mode offline --ez trace true
adb -s "$ANDROID_SERIAL" exec-out run-as com.vokativ.phoneagent.omplab \
  cat files/omp-probe-result.json
```

Inputs can be overridden with `--sdk`, `--termux-usr`, `--termux-debs`, `--bun`, `--bun-deb`, `--omp-install`. Tracer flags are optional together. When present, inventory must declare strace7.2, its listed archives must match their supplied hashes, and the executable and every non-system DT_NEEDED library are packaged from that closure or the pinned Node closure. This includes libdw/libelf and their dependencies rather than assuming host libraries. Bun DT_NEEDED must use only the explicit Bionic system allowlist (`libc.so`, `libm.so`, `libdl.so`, `liblog.so`). The input inventory is a supplied provenance boundary, not independent release attestation.

## Optional full Linux/glibc standalone route

`--linux-userland ROOT` adds the parent's staged **official full `omp-linux-x64`18.10.2 standalone**, pinned SHA256 `3d8f967bb4cf2a154592115edaf4bb723d7a6a6448eec933ac5eb49344938125`, bytes276010976, and the unmodified glibc closure whose individual hashes/sizes and distro versions are supplied by `ROOT/glibc/inputs.json`. Builder snapshots the real executable as `libomp_linux_exec.so`, loader as `libglibc_loader.so`, and every listed glibc/libstdc++/libgcc/NSS library under installer-safe names. It inventories every ELF DT_NEEDED and requires the supplied closure resolve all of them. It does **not** demand foreign4KB ELF become16KB-compatible: compatibility warnings are explicit provenance, not suppressed or rewritten. This route is separate from the Bionic Bun/foreign npm addon experiment.

App makes an exact-name glibc symlink directory whose targets are installer-extracted files, never executable writable-data copies. Actual argv is `nativeLibraryDir/libglibc_loader.so --library-path PRIVATE_GLIBC_SYMLINK_DIR nativeLibraryDir/libomp_linux_exec.so --version` and then `--help`, with fresh HOME/TMPDIR/work and cleared environment. If startup fails, a one-change `BUN_JSC_useJIT=false` version/help pair is tried. Optional `linux_omp_help_strace` observes only secret-free startup: Bionic strace receives its own Bionic LD path and `-E LD_LIBRARY_PATH` removes that variable for the glibc child, whose explicit loader `--library-path` is unchanged. All actual exit/crash/output/hash/trace facts persist with UI boundary **OMP entry (Linux/glibc)**. No `LD_PRELOAD`, syscall shim, fake glibc version, ELF rewrite, source patch or stub is used.

Parent's supplied distro provenance says libc2.43/libstdc++16. [Observed static ELF inspection] The standalone is x86_64 **ET_EXEC**, PT_INTERP `/lib64/ld-linux-x86-64.so.2`, LOAD alignment0x1000, DT_NEEDED libc.so.6/ld-linux-x86-64.so.2/libpthread.so.0/libdl.so.2/libm.so.6. This static metadata is not an app execution claim. Explicit loader invocation experiments with the real complete harness rather than its fake replacement; loader/bootstrap/syscall/JSC/native extraction/child reexec failures remain possible and observable. No consumer Android/Play/physical-device support is claimed even if startup succeeds.

Hosted route extra `route=linux_userland` or `route=bun_bionic` selects a path explicitly. Without it, successful Bun/OMP startup is preferred, otherwise successful full Linux standalone startup is used. Each selected route must pass its own genuine18.10.2 version/help checks before paid workflow. A glibc startup success does not erase a Bionic Bun or native-addon failure.

The demonstrated adapter route instead selects `--ez proot_only true`. Offline performs actual libc control and OMP version/help. Hosted additionally uses `--es native_cache_mode bind --ez android_dns true`, the standard provider/model extras and separately approved stdin-only key provisioning. `PROOT_NO_SECCOMP=1` disables PRoot's optional acceleration **only**, not Android's filter. The adapter's real loader/executables remain installer-extracted `nativeLibraryDir` bytes; no writable-data executable or `-0`/fake-root option is used.

## Native staging and missing Android target

`libbun_exec.so` and `libnode_exec.so` execute only from `nativeLibraryDir`. A byte-identical second Bun `libbun.so` isolates installer filename changes. SONAME links in a private LD directory point into that installer-extracted directory. JS/npm sources are hash-verified into one shared private runtime per run; minimal Bun controls do not extract the full tree. HOME/TMPDIR/work remain fresh for each diagnostic. Environment is cleared, NO_COLOR and DO_NOT_TRACK are set; no workstation auth or `.env` is bundled. Code/raw diagnostics persist until explicitly retrieved and removed.

The real Linux baseline `pi_natives.linux-x64-baseline.node` is installed as **`libomp_native_linux.so`**; its original npm `.node` location is a symlink to the installer-extracted bytes. Other x86_64 ELF addons/libraries found in the closure are likewise inventoried and installer-staged with original-path symlinks. Incompatible glibc libraries are not patched or supplied with fake exports. Their DT_NEEDED, interpreter, LOAD alignment, source/hash and foreign status remain in `build-provenance.json`. Non-x86_64 ELF, Mach-O and PE optional artifacts are recorded as unsupported architecture/platform inputs and are not placed on an Android executable path. This is not an Android port of sharp/onnx/sherpa or a promise their native closure loads. Foreign entries may retain incompatible LOAD alignment; that metadata is deliberately recorded rather than falsely validated as Bionic-compatible.

Exact `pi-natives/package.json` optional dependency list:

- `@oh-my-pi/pi-natives-linux-x64`: `18.10.2`
- `@oh-my-pi/pi-natives-linux-arm64`: `18.10.2`
- `@oh-my-pi/pi-natives-darwin-x64`: `18.10.2`
- `@oh-my-pi/pi-natives-darwin-arm64`: `18.10.2`
- `@oh-my-pi/pi-natives-win32-x64`: `18.10.2`
- `@oh-my-pi/pi-natives-win32-arm64`: `18.10.2`

There is no declared `android-x64` or `android-arm64` leaf. Actual staged loader `native/loader-state.js` builds `${process.platform}-${process.arch}`, lists those six supported platforms, selects x64 baseline/modern, searches candidates, and ultimately reports unsupported platforms or the aggregated real native-load failures. `PI_NATIVE_VARIANT=baseline` is a genuine loader override, not a platform override. The Linux x64 leaf manifest `main` names the baseline addon. Node direct `require` of that real leaf exposes Android linker compatibility separately from this JS platform selection. The activity never changes `process.platform`, OMP sources, native binaries or supported-platform checks.

## One-change diagnostic ladder

The result and UI distinguish **Bun runtime**, **native addon**, **OMP entry**. Each stage records `compare_to`, `one_change`, exact argv/configuration, secret-free environment, true process exit status, elapsed time, output, target SHA, and optional syscall trace. A PASS process status alone is not JS execution proof: selection requires the control script's `OMP_BUN_EXEC_OK` marker. Default `Bun --version` and the previously observed failing default `-e` baseline are not rerun.

| Case | Compare/change | Boundary |
| --- | --- | --- |
| `bun_help` | New `--help` startup boundary | Bun runtime |
| `bun_script_file` | Minimal real `.cjs` file rather than old `-e` experiment | Bun runtime |
| `bun_file_jit_false` | File + only `BUN_JSC_useJIT=false` | Bun runtime |
| `bun_file_jit_zero` | Only boolean spelling `false` → `0` | Bun runtime |
| `bun_file_jit_false_option_dump` | Disabled JIT + only `BUN_JSC_dumpOptions=3` | Bun/JSC report |
| `bun_eval_jit_false` | Same disabled-JIT env, file → `-e` | Bun runtime |
| `bun_file_smol` | Only documented `--smol` memory policy, not a no-JIT flag | Bun runtime |
| `bun_file_gc_one` | Only `BUN_JSC_numberOfGCMarkers=1` | Bun runtime |
| `bun_file_no_concurrent_jit` | Only `BUN_JSC_useConcurrentJIT=false` | Bun runtime |
| `bun_file_short_filename` | Only executable basename `libbun_exec.so` → `libbun.so`; identical ELF | Bun runtime |
| Three `*_strace` cases | Add tracing to help/file/disabled-JIT-file; offline env only | Syscall boundary |
| `node_omp_version`, `node_omp_help` | Genuine unchanged OMP `dist/cli.js` under Bionic Node, no Bun shims | OMP entry |
| `node_real_native_import` | Genuine package import | Native JS loader |
| `node_linux_baseline_dlopen` | Direct require of actual foreign Linux leaf | Native ELF loader |
| `bun_omp_version`, `bun_omp_help` | Only after real Bun execution; genuine entry under executing config | OMP entry |
| `bun_real_native_import`, `bun_real_native_baseline`, `bun_linux_baseline_dlopen` | Actual package import, then only PI_NATIVE_VARIANT=baseline, then direct baseline require | Native addon |

The first non-traced executing configuration is used for real OMP checks. For a successful `--smol` control, documented `BUN_OPTIONS=--smol` carries that policy to subsequent launches, which must independently pass. If none executes, OMP-via-Bun stages are honestly blocked, not declared native failures. Genuine Node entry/import/dlopen experiments still run. `strace` is optional; denied ptrace, tracer startup failures and real trace output remain evidence rather than silently replacing observations. No traced environment ever contains the hosted key. Each offline child has a30s deadline, bounded stdout/stderr2MiB, trace16MiB, and direct-child force-kill/reap. Child descendants/process groups are not guaranteed cleaned.

Current research does **not** establish a root cause. App-side `/proc/self/status`, `/proc/self/limits`, `/proc/cpuinfo` reads/errors and SELinux/page-size facts are included. Bun traces can expose resource reads, denied opens, mmap/mprotect, thread creation and abort signals; a denied proc read alone is not proof it caused an abort. Installer basename remains different from literal `bun`/`node`: the short-name case does not prove arbitrary argv0 equivalence. No CPU baseline rebuild is bundled. MTE is ARM-specific; x86_64 emulator results do not diagnose an ARM/MTE failure or prove an ARM executable runs through the native bridge.

### Primary configuration sources

- [Termux Bun1.4.3 recipe](https://github.com/termux/termux-packages/blob/master/packages/bun/build.sh): builds official Bun with `--abi=android`, NDK, x64/arm64, release+LTO; excludes arm/i686. The claim that current Bun has no Android build path is stale.
- [Bun1.4.3 JSC initialization](https://github.com/oven-sh/bun/blob/bun-v1.4.3/src/jsc/bindings/ZigGlobalObject.cpp): `JSCInitialize` disables `JSC_*` environment options, defaults JIT on, forwards `BUN_JSC_*` entries through `Options::setOption` before VM initialization, and includes one-shot concurrency/GC policy. This supports the tested JIT/concurrency/GC options; it does not promise every Android build has a functioning no-JIT interpreter.
- [Bun WebKit option parser](https://github.com/oven-sh/WebKit/blob/main/Source/JavaScriptCore/runtime/Options.cpp): bool accepts false/no/0 and true/yes/1. Current parser source, not a cryptographic attestation of the exact linked WebKit commit in the staged deb.
- [Bun1.4.3 argument table](https://github.com/oven-sh/bun/blob/bun-v1.4.3/src/runtime/cli/Arguments.rs): documented `--smol`, `-e`, `--no-env-file`, `--no-install`; no `--jitless`, `--no-jit`, or `--interpreter` flag in the inspected table, so the lab does not invent such flags.
- [Bun environment docs](https://bun.com/docs/runtime/environment-variables): HOME/TMPDIR/cache behavior, NO_COLOR, DO_NOT_TRACK and BUN_OPTIONS; automatic env loading makes fresh code/HOME directories important.
- [Android Arm MTE docs](https://developer.android.com/ndk/guides/arm-mte): ARM support, SYNC/ASYNC, manifest/compat controls, and specific MTE signal codes. No MTE manifest setting is changed in this x86_64 ladder.
- [OMP native loader](https://github.com/can1357/oh-my-pi/blob/main/packages/natives/native/loader-state.js) and [native package manifest](https://github.com/can1357/oh-my-pi/blob/main/packages/natives/package.json). The bundled18.10.2 copies, not moving upstream URLs, supply the build's exact target inventory.

## Genuine hosted workflows — corrected-gate strict PASS

**PASS_TWO_STEP_REPORT**, independently reviewed **GO-WITH-CONDITIONS**, on Android15/API35 x86_64/4096-byte pages under ordinary app UID with unchanged OMP18.10.2/GNU libc2.43/PRoot5.1.107.96. Requested `poolside/laguna-s-2.1:free`; observed usage cost0. Initial29.217s/revision135.646s: source reads and native write created1090B; rereads plus **six real report edits**, no revision write, produced1558B. Every native `oldText` matched the previous `newText`; the chain exactly reproduced the final on-disk report. Working input files and preserved source snapshots matched their original hashes.

Evidence: `~/.phone-based-agent-stronger-tests/android-omp-4k-20261012T194040Z/`; APK SHA-256 `0847f3724bda6e9d4e9ce97193e9433cd900c7bd7fd5fa6ab373b8e4ee0b59b6`. Initial/final SHA-256 `3b3b7a41e5e7166fe582ea3eda9fb1ec3ffc6db3bad21517785679579019a2fa` / `5c850e6b9b7cbca7bc0029867aab3049ca319989dd29f13b95fd0f657c65d647`. Exact compiled source is archived in `tested-source-archives/omp-0847f372/` under the private evidence root. Gitignored actual report copies: `private-artifacts/stronger-harness-tests/omp/report-{initial,final}.md`.

The prompts explicitly require write, then `edit(report.md)`, with immutable sources: this is an end-to-end native-tool capability proof, **not spontaneous tool selection**. Recommendation/table/verification/Revision are correct; final report line3 incorrectly attributes the10-day prompt override to the unchanged7-day `brief.md`. The Revision explains the override correctly. The raw report is preserved without operator correction.

### Historical false strict pass — retained and retracted

Real OMP18.10.2, native addons, provider calls and Markdown generation are observed on the4KB app-UID PRoot route. **The wrapper's `PASS_TWO_STEP_REPORT` for `android-omp-4k-20261012T184748Z` was independently disproven and is retracted as a strict PASS.** Poolside produced the correct final recommendation but edited `brief.md` from7→10 and rewrote `report.md` with `write`; it did not perform the required report edit or preserve its input fixture. Raw result/files/digests are retained unchanged as gate-defect evidence.

The old acceptance checked successful tool names only, so an unrelated `edit` satisfied the report requirement. The corrected gate binds authoritative hashline targets and native old/new result text to the real report, checks its final disk hash and source hashes, rejects non-report mutations, requires explicit completion status/native write-target binding/no pending calls and keeps snapshots outside the working directory. The corrected194040Z run above exercised these checks; the earlier raw false-pass record was not rewritten.

The JDK-only regressions exercise wrong-file/path-spoof rejection, fixture mutation even after restoration, real alias-bound edits, native old/new-text-to-final-disk provenance, overwrite precedence, failed-edit rejection, pending completion and native write-target binding:

```sh
javac -encoding UTF-8 -d "$PRIVATE_CLASSES" \
  lab/android-omp-probe/src/WorkflowToolEvidence.java \
  lab/android-omp-probe/tests/WorkflowToolEvidenceTest.java
java -cp "$PRIVATE_CLASSES" com.vokativ.phoneagent.omplab.WorkflowToolEvidenceTest
```

`PI_EDIT_VARIANT=hashline` pins the real upstream edit schema. Both prompts explicitly state that sources are immutable; revision requests the real `edit` tool on `report.md`, not a full rewrite. Snapshots live outside the agent cwd, but share its app UID: recorded hashes establish evidence integrity, not filesystem confinement.

Earlier model outcomes also remain failures: Cohere retained the wrong7-day recommendation; NVIDIA changed the recommendation correctly but used `write` after failed edit attempts and included an incorrect claim about Cedar's budget exclusion being resolved. A heading-format restriction had separately rejected a valid bold-label Verification section; that incidental restriction was removed without relaxing numeric/source requirements.

The diagnostic APK is roughly1GB because it includes duplicate controls, full standalone/native variants and foreign dependencies, not a minimal product or memory measurement. No fresh subscription OAuth, physical tablet, unattended lifecycle, native Android OMP target or16KB OMP success is claimed.

Only `mode=live_hosted`, with successful actual OMP `--version`18.10.2 / `--help` startup on the selected route, can attempt paid CLI execution. The Bun/Bionic route additionally requires real Bun JS execution; Linux/glibc uses the genuine full standalone through its real loader. Otherwise `workflow.status=BLOCKED_OFFLINE_STARTUP` and no hosted request is attempted. Parent must enforce the aggregate **US$1 hard provider-side cap** across labs; usage estimates cannot cap a request already in flight. This harness accepts only `provider=openai` or `openrouter`, `model_id` selected by parent from the actual current catalog, string `max_cost_usd` (default0.10, >0 ≤1), and `turn_deadline_seconds`1..300. Tool cap20 per turn; malformed/unbounded/non-LF JSONL, missing cost, cap excess, output bound or timeout terminates the direct child.

Parent supplies a dedicated one-shot `files/harness-secret.env` via stdin-only run-as provisioning, mode0600: one `OPENAI_API_KEY=...` or `OPENROUTER_API_KEY=...` line. Activity reads and deletes before validation/preparation; key is only added to live child environment, never argv/config JSON/strace. Hosted stdout/event strings are redacted if the exact key appears. No workstation credentials or OAuth are read. Use `--es mode live_hosted --es provider PROVIDER --es model_id MODEL --es max_cost_usd 0.10`; never put a key in `am start` extras or repo logs.

Source-investigated CLI uses actual `-p --mode json --provider ... --model ... --tools read,write,edit --no-session`, with extensions/skills/rules/title disabled, not a custom agent loop. [Print-mode source](https://github.com/can1357/oh-my-pi/blob/main/packages/coding-agent/src/modes/print-mode.ts) emits session/agent event JSONL. Two independent genuine CLI invocations receive initial/revision prompts; persisted report/source files carry context, not a fabricated assistant session. HOME/TMPDIR/code are fresh per turn. Only built-in read/write/edit tools are enabled, not shell/network tools. No stub reports are written by the app.

Fixture: `offers.csv` contains Cedar120/5, Birch95/9, Maple110/3 with a SecureRandom source-only nonce; `brief.md` budget110/delivery7. Initial report must recommend Maple110/3, contain all three numeric table rows and Verification source nonce. Second prompt changes delivery to10 and must reread files, use successful native edit tool and recommend Birch95/9 with Revision while preserving table/nonce. Initial and final actual contents/SHA/bytes are recorded separately as `report.initial.md` / `report.final.md`; files must differ. Successful read and write/edit event evidence is required for each turn. Artifacts persist under `files/workflow-artifacts/<runid>/` and result names exact paths. PASS means those observed checks, not production safety or billing proof.

## Evidence and interpretation

Primary evidence: **`files/omp-probe-result.json`**, written with AtomicFile. Private persistent `files/omp-diagnostics/<runid>/` includes each fresh source/home/tmp, stdout/stderr, stage JSON, and optional `syscalls.strace`; SHA256/bytes/path inventory is included before any cleanup. Trace excerpt in result is bounded; retrieve full private trace separately. Startup crash/JSC/Bun report text is preserved in real stdout/stderr, not replaced with inferred causes. The per-case stage file captures execution before enrichment; the final stages array is the authoritative complete environment/boundary/comparison record. Repeated runs make new evidence directories and overwrite only the current AtomicFile result. Large JS trees are intentionally persistent private diagnostics, not a consumer-storage design.

The parent built, installed and exercised the paired ordinary app-UID cells, real PRoot controls and hosted native tools above. Historical exit134/JSC output alone was not treated as universal incompatibility: paired execution and compiled page guards narrowed the Bun boundary. The actual GNU startup trace identified the disallowed syscall before the adapter was tried. Node `bun:*` dependency errors and missing Android native-target errors remain distinct from foreign ELF loading. No physical/Play/production support is inferred.

## Concrete native Android forward path (not a silent port)

Primary inspected upstream commit **`c8913466dd7bf92040de911f8e00e30b8f4e48a2`** declares workspace version18.10.2 and Rust edition2024. [Actual native crate](https://github.com/can1357/oh-my-pi/blob/c8913466dd7bf92040de911f8e00e30b8f4e48a2/crates/pi-natives/Cargo.toml) is `cdylib`, default features empty; npm package omits Rust sources. [Workspace](https://github.com/can1357/oh-my-pi/blob/c8913466dd7bf92040de911f8e00e30b8f4e48a2/Cargo.toml) includes local pi-* crates and patched vendored brush/napi/tree-sitter crates. [Bazel shipped platforms](https://github.com/can1357/oh-my-pi/blob/c8913466dd7bf92040de911f8e00e30b8f4e48a2/bazel/platforms/BUILD.bazel) target Linux glibc2.17/musl, Darwin, Windows; no Android platform is supplied.

Meaningful compilation experiment requires:

1. Stage the full source commit/workspace, Cargo.lock, vendored crates and generated resources, not only npm JS or Rust compiler. Use matching release identity/version exports; preserve the complete native surface.
2. Stage Rust supporting edition2024 and `x86_64-linux-android` (later `aarch64-linux-android`) std targets, Android NDK clang/sysroot, C/C++ build support and offline locked crate sources. A candidate Cargo route is `cargo build --locked -p pi-natives --target x86_64-linux-android --release` with NDK linker/compiler env and 16KB linker alignment; it is an experiment, not an observed supported upstream command.
3. Supply/compile real Bionic dependencies as resolved from locked sources: PCRE2/search, Oniguruma/syntect, tree-sitter C grammars, zstd and Opus/audio among the native-linked stacks; inspect pi-voice's WebRTC/audio and pi-shell/PTY platform conditions. Desktop clipboard/capture/integration branches and Android `cfg` coverage need actual source/build evidence. Do not disable fundamental features simply to obtain a library, and do not substitute exports.
4. Upstream native loader must genuinely recognize Android leaf names and Android release identity/candidates; changing ELF filename alone does not supply this. Such source work is an explicit Android port outside this unchanged-input diagnostic experiment.
5. Package the compiled Bionic addon through installer extraction and original `.node` symlink, then independently prove actual import, real OMP startup, native read/write/edit, two-step report and physical ARM resource behavior.

[INFERENCE] An Android Rust/NDK experiment is technically meaningful because N-API cdylib and Android Rust targets exist, but a full unmodified crate build is not established by these manifests. Rust alone is insufficient; shipping features, unsupported desktop conditions, build scripts/dependency target support, and JS loader platform assumptions remain concrete prerequisites. Do not label a reduced/stubbed crate as OMP.
