package com.vokativ.phoneagent.authlab;

import com.vokativ.phoneagent.lab.ProcessSupervisor;
import java.io.File;
import java.io.IOException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * How each harness is started: the home and environment, the argv, the loader and the ptyrun wrapper. SessionRunner (jobs,
 * sign-ins, the lab's tasks) and the ACP launcher (AcpLaunchers) both build their process from here, so a harness is
 * launched one way. Plain Java: everything that reads an Android object (the APK's assets, the native library directory, the
 * network's DNS servers, the toolset) is behind Platform, so tests/HarnessLaunchCheck.java runs this on a JVM and compares
 * it with the recipe as it was inside SessionRunner.run (tests/fixtures/launch-golden.jsonl).
 *
 * It was moved out of SessionRunner.run line for line: every variable, string and call order is the original's. prepare()
 * is the part before the harness-specific branches and command() the branches, then the ptyrun wrapping. SessionRunner
 * works between the two (it makes a task's work directory and takes its prompt).
 */
final class HarnessLaunch {
    /** What the recipe needs from the device. The app's implementation is HarnessDevice. */
    interface Platform {
        /** files/. */
        File filesDir();
        /** The application id of this install (the lab app, its test copy, the Google Play app): part of the paths under /data. */
        default String packageName() { return "com.vokativ.phoneagent.authlab"; }
        /** A file in the APK's native library directory. */
        File nativeFile(String name);
        /** Creates the directory (mode 0700) if needed and returns it. */
        File directory(File dir) throws IOException;
        /** Points link at target, replacing whatever was there unless it already points there. */
        void symlink(File target, File link) throws Exception;
        void deleteTree(File file);
        /** Writes the file whole or not at all. */
        void write(File file, byte[] bytes) throws IOException;
        /** The harness's module check and the soname links of files/ldpath (SessionRunner.prepareLdPath's work). */
        void prepareLdPath(String harness) throws Exception;
        /** files/pi-runtime/<digest>, extracted from the APK if it is not there yet. */
        File preparePiRuntime() throws Exception;
        /**
         * files/acp-runtime/&lt;digest&gt;, the adapters' npm packages (node_modules/&lt;pkg&gt; at its root), extracted from the APK if
         * it is not there yet. Throws a plain sentence if this build has none.
         */
        File prepareAcpRuntime() throws Exception;
        /** Writes a launcher script whole or not at all, readable and executable by the app only (mode 0700). */
        void writeScript(File file, byte[] bytes) throws IOException;
        /** The packaged OMP version (build-provenance.json). */
        String ompVersion() throws Exception;
        /** The active network's DNS servers, comma separated; "" if there are none. */
        String dnsServers();
        /** files/usr/bin of the packaged toolset. */
        File toolsBin() throws Exception;
        /** The tool environment of the packaged toolset (HarnessEnv.toolEnv). */
        Map<String, String> toolEnv(File home, File tmp) throws Exception;
        /**
         * files/vibe-runtime/&lt;digest&gt;, unpacked from libvibe_runtime.so if it is not there yet, with every library link checked
         * and made again (an install moves the library folder). Throws a plain sentence if this build has none.
         */
        File prepareVibeRuntime() throws Exception;
        /** A file of the APK's assets. */
        byte[] readAsset(String name) throws IOException;
    }

    /** What command() needs to know about the session. */
    static final class Spec {
        /** login, status, logout or run. */
        String action, provider, model, prompt;
        /** Everything but the smoke task: each harness's normal tool set. */
        boolean fullTools;
        /** A job-API job (SessionRunner's jobPrompt != null). */
        boolean job;
        long timeoutMillis;
        /**
         * Mistral Vibe's login only: the private file the login script hands its sign-in link to (LoginLinkChannel), or null for none.
         * The Redactor would mask the link's one-time token if it were printed.
         */
        String loginLinkFile;
        /** agy's Remote Control trial only: the fresh, empty folder the app made for the session, trusted for that one session (`--settings`), or null. */
        String trustedWorkspace;
    }

    /** The finished process recipe. The caller adds the working directory. */
    static final class Command {
        final List<String> argv;
        final Map<String, String> env;
        /** Started on a new terminal instead of through the setsid launcher (agy's TUI sign-in). */
        final boolean pty;

        Command(List<String> argv, Map<String, String> env, boolean pty) { this.argv = argv; this.env = env; this.pty = pty; }
    }

    private final Platform platform;
    final String harness;
    /** files/harness/&lt;harness&gt;, with the persistent home and the temporary directory. */
    final File home, userHome, tmp;
    /** The environment so far; command() adds the harness's own variables. */
    final Map<String, String> env;
    /** The tool environment and the session marker, as the verifier tools of a lab task get it (Tasks.toolEnv). */
    final Map<String, String> toolEnv;

    private final String sessionId;

    private HarnessLaunch(Platform platform, String harness, String sessionId, File home, File userHome, File tmp, Map<String, String> env) {
        this.platform = platform; this.harness = harness; this.sessionId = sessionId; this.home = home; this.userHome = userHome; this.tmp = tmp; this.env = env;
        toolEnv = new HashMap<>(env);
    }

    /**
     * The harness's directories and the environment every process of the session gets: the toolset's, TERM and the session
     * marker (backlog §9.1: every process of the session, verifier tools included, carries it).
     */
    static HarnessLaunch prepare(Platform platform, String harness, String sessionId) throws Exception {
        // Harness libraries' soname links first; the toolset's links (newer OpenSSL, sqlite, libc++) then win.
        platform.prepareLdPath(harness);
        File home = platform.directory(new File(platform.directory(new File(platform.filesDir(), "harness")), harness));
        File userHome = platform.directory(new File(home, "home")), tmp = platform.directory(new File(home, "tmp"));
        // The packaged toolset and the tool environment shared with the tools lab (lab/android-lab-common).
        Map<String, String> env = platform.toolEnv(userHome, tmp);
        env.put("TERM", "xterm-256color");
        // Every process of this session, verifier tools included, carries the session marker (backlog §9.1).
        env.put(ProcessSupervisor.MARKER, sessionId);
        return new HarnessLaunch(platform, harness, sessionId, home, userHome, tmp, env);
    }

    /** The command of one action. Throws a plain sentence for an action or a missing model the harness cannot run. */
    Command command(Spec spec) throws Exception {
        String action = spec.action, provider = spec.provider, model = spec.model, prompt = spec.prompt;
        boolean fullTools = spec.fullTools;
        List<String> argv = new ArrayList<>();
        boolean pty = false;
        // Harness self-updaters (Play: executable code only from Play; docs/RELEASE_PLAN.md section 4 has the table with the
        // evidence level of every line). Every updater switch is set in this block, in the branch of its harness, as an
        // environment variable: a switch that needs a config file is not set, because the vault checks those (Vault.CONFIG).
        if (JobServer.TEST_HARNESS.equals(harness)) {
            // JobServer's test harness: the prompt as a shell script, in the jobs' environment and supervision.
            argv.addAll(Arrays.asList(new File(platform.toolsBin(), "bash").getAbsolutePath(), "-c", prompt));
        } else if ("codex".equals(harness)) {
            env.put("CODEX_HOME", platform.directory(new File(userHome, ".codex")).getAbsolutePath());
            env.put("NO_COLOR", "1");
            // Codex finds codex-code-mode-host next to /proc/self/exe; Android only extracts lib*.so,
            // so provide correctly named symlinks and redirect /proc/self/exe there (exe_override.c).
            File codexBin = platform.directory(new File(platform.filesDir(), "codexbin"));
            platform.symlink(platform.nativeFile("libcodex_exec.so"), new File(codexBin, "codex"));
            platform.symlink(platform.nativeFile("libcodex_code_mode_host_exec.so"), new File(codexBin, "codex-code-mode-host"));
            env.put("LD_PRELOAD", platform.nativeFile("libexe_override.so").getAbsolutePath() + ":" + platform.nativeFile("libexec_compat.so").getAbsolutePath());
            env.put("AUTHLAB_SELF_EXE", new File(codexBin, "codex").getAbsolutePath());
            argv.add(new File(codexBin, "codex").getAbsolutePath());
            // Updater: no switch. The app runs only `exec`; whether that path ever self-updates is [INFERENCE], and whether
            // `-c check_for_update_on_startup=false` is accepted after `exec` is unconfirmed (config.toml is vault-checked).
            if ("login".equals(action)) argv.addAll(Arrays.asList("login", "--device-auth"));
            else if ("status".equals(action)) argv.addAll(Arrays.asList("login", "status"));
            else if ("logout".equals(action)) argv.add("logout");
            else {
                argv.addAll(Arrays.asList("exec", "--skip-git-repo-check", "-s", "danger-full-access"));
                if (model != null) argv.addAll(Arrays.asList("-m", model));
                argv.add(prompt);
            }
        } else if ("pi".equals(harness)) {
            File runtime = platform.preparePiRuntime();
            env.put("PI_CODING_AGENT_DIR", platform.directory(new File(userHome, ".pi/agent")).getAbsolutePath());
            env.put("PI_SKIP_VERSION_CHECK", "1"); env.put("PI_TELEMETRY", "0");
            // Updater: the version check only asks pi.dev (source-confirmed: dist/utils/version-check.js); PI_OFFLINE is not set,
            // it would also stop the model catalog refresh and no run shows hosted model traffic still works under it.
            argv.addAll(Arrays.asList(platform.nativeFile("libnode_exec.so").getAbsolutePath(), "--use-bundled-ca"));
            String cli = new File(runtime, "node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js").getAbsolutePath();
            String login = new File(runtime, "pi-login.mjs").getAbsolutePath();
            if ("login".equals(action)) argv.addAll(Arrays.asList(login, provider));
            else if ("status".equals(action)) argv.addAll(provider != null ? Arrays.asList(login, "--status", provider) : Arrays.asList(login, "--status"));
            else if ("logout".equals(action)) argv.addAll(Arrays.asList(login, "--logout", provider));
            else {
                if (model == null) throw new IOException("pi run needs model");
                // Sessions are kept so every run leaves a tool transcript under the harness home.
                argv.addAll(Arrays.asList(cli, "-p", "--provider", provider, "--model", model, prompt));
            }
        } else if ("omp".equals(harness)) {
            argv.addAll(ompLoader());
            if ("login".equals(action)) argv.addAll(Arrays.asList("login", provider));
            else if ("status".equals(action)) argv.add("usage");
            else if ("run".equals(action)) {
                if (model == null) throw new IOException("omp run needs model");
                argv.addAll(Arrays.asList("-p", "--model", model, prompt));
            } else throw new IOException("omp supports login, status and run");
        } else if ("claude".equals(harness)) {
            // Official linux-arm64-musl build, same loader and compatibility shim as OMP.
            env.put("CLAUDE_CONFIG_DIR", platform.directory(new File(userHome, ".claude")).getAbsolutePath());
            env.put("DISABLE_AUTOUPDATER", "1");
            // DISABLE_AUTOUPDATER stops the background check only; DISABLE_UPDATES also blocks `claude update` (documented
            // 22 October 2026 at code.claude.com/docs/en/setup#disable-auto-updates; both names are in the shipped 2.1.301).
            env.put("DISABLE_UPDATES", "1");
            env.put("USE_BUILTIN_RIPGREP", "0"); // use the packaged rg on PATH
            argv.addAll(muslCommand("libclaude_exec.so"));
            if ("login".equals(action)) argv.addAll(Arrays.asList("auth", "login", "--claudeai"));
            else if ("status".equals(action)) argv.addAll(Arrays.asList("auth", "status"));
            else if ("logout".equals(action)) argv.addAll(Arrays.asList("auth", "logout"));
            else {
                // = form: the flag is variadic and would otherwise swallow the prompt.
                argv.addAll(Arrays.asList("-p", "--permission-mode", "acceptEdits",
                    fullTools ? "--allowedTools=Read,Write,Edit,Bash,Grep,Glob,WebFetch" : "--allowedTools=Read,Write"));
                if (model != null) argv.addAll(Arrays.asList("--model", model));
                argv.add(prompt);
            }
        } else if ("vibe".equals(harness)) {
            // Mistral Vibe: Python with glibc native code (a Rust TUI and a Rust harness extension), run through Termux's glibc
            // loader named explicitly, like the musl loader above; nothing is patched (docs/MISTRAL_VIBE.md). The model of a run
            // is declared in the harness's own config, as Vibe only knows the models its config lists.
            File runtime = vibeEnvironment("run".equals(action) ? model : null);
            List<String> python = glibcCommand(runtime, "libvibe_python_exec.so");
            // vibe-rs starts Vibe's Python app server itself; the `vibe-app-server` script it would otherwise start is a
            // shebang file in app storage, which Android refuses to execute, so the command is named here.
            StringBuilder server = new StringBuilder();
            for (String part : python) server.append(part).append(' ');
            env.put("VIBE_APP_SERVER_CMD", server + "-c 'from vibe.app_server.stdio import main; main()'");
            if ("run".equals(action)) {
                if (model == null) throw new IOException("vibe run needs model");
                argv.addAll(glibcCommand(runtime, "libvibe_rs_exec.so"));
                // --auto-approve: every tool call is approved (no one is there to ask), as the other harnesses run full-auto.
                argv.addAll(Arrays.asList("-p", prompt, "--auto-approve", "--output", "text", "--model", model));
            } else {
                File login = new File(runtime, "vibe-login.py");
                platform.write(login, platform.readAsset("vibe-login.py"));
                argv.addAll(python);
                argv.add(login.getAbsolutePath());
                if ("status".equals(action)) argv.add("--status");
                else if ("logout".equals(action)) argv.add("--logout");
                else if (!"login".equals(action)) throw new IOException("vibe supports login, status, logout and run");
                if ("login".equals(action) && spec.loginLinkFile != null) env.put(LoginLinkChannel.ENV, spec.loginLinkFile);
            }
        } else {
            // Updater: documented (antigravity.google/docs/cli/troubleshooting, 22 October 2026) and source-confirmed in agy 1.4.0.
            env.put("AGY_CLI_DISABLE_AUTO_UPDATE", "true");
            // Headless agy auto-denies tools without allow rules; grant only what the smoke task needs.
            File settings = new File(platform.directory(new File(userHome, ".gemini/antigravity-cli")), "settings.json");
            if (!settings.isFile() || settings.length() < 8)
                platform.write(settings, "{\n  \"permissions\": {\"allow\": [\"write_file(answer.txt)\", \"command(cat)\", \"command(ls)\", \"command(pwd)\"]}\n}\n".getBytes(java.nio.charset.StandardCharsets.UTF_8));
            argv.add(platform.nativeFile("libagy_exec.so").getAbsolutePath());
            if ("login".equals(action)) { pty = true; argv.addAll(Arrays.asList("acp", "--login")); } // paste-a-code sign-in of agy 1.5.x (no TUI, no menus)
            else if ("run".equals(action)) {
                // A job's own timeout decides (agy's limit is set past it, PR #16 review R6-2); lab tasks keep 300 s.
                String printTimeout = spec.job ? (spec.timeoutMillis / 1000 + 30) + "s" : "300s";
                argv.addAll(Arrays.asList("-p", prompt, "--print-timeout", printTimeout));
                // Headless mode cannot prompt; the smoke allow-list is too narrow for general tasks.
                if (fullTools) argv.add("--dangerously-skip-permissions");
                if (model != null) argv.addAll(Arrays.asList("--model", model));
            } else if ("remote".equals(action)) {
                // The Remote Control trial (SessionRunner action "remote", adb only): agy's interactive CLI with its tunnel switched on, no prompt and no -p.
                // It is a TUI, so it always runs on a terminal.
                pty = true;
                argv.add("--remote-control");
                // agy asks "Do you trust the contents of this project?" for its folder. The trial's folder is a fresh, empty one the app made for it,
                // so it is trusted for this one session only (`--settings` is "for this session only, never saved"); nothing else is trusted.
                // Owner, 8 December 2026: run the trial; agy 1.5.25 showed this question right after the terms screen.
                if (spec.trustedWorkspace != null) {
                    argv.add("--settings");
                    argv.add("{\"trustedWorkspaces\":[\"" + spec.trustedWorkspace.replace("\\", "\\\\").replace("\"", "\\\"") + "\"]}");
                }
            } else throw new IOException("agy supports login and run only");
        }
        return wrap(argv, pty, false);
    }

    /**
     * agy's `agy models` (no model call, no quota, about 2 s): one `slug TAB display name` line per model the signed-in account offers, on stdout.
     * The same binary, environment and ptyrun launcher as the run, no terminal. SessionRunner runs it before a job's run to pick the model
     * (chooseAgyModel); call it before command() so both share one environment.
     */
    Command modelsCommand() throws Exception {
        if (!"agy".equals(harness)) throw new IOException("only agy lists its models");
        env.put("AGY_CLI_DISABLE_AUTO_UPDATE", "true");
        List<String> argv = new ArrayList<>(Arrays.asList(platform.nativeFile("libagy_exec.so").getAbsolutePath(), "models"));
        return wrap(argv, false, false);
    }

    /** The effort suffixes agy puts on a slug (gemini-4-hydrogen-medium); a preference without one also matches its suffixed slugs. */
    private static final List<String> AGY_EFFORTS = Arrays.asList("minimal", "low", "medium", "high");

    /** The slugs of `agy models` output: the text before the first tab of each line that has one (a line without a tab is no model line). */
    static List<String> agyModelSlugs(String output) {
        List<String> slugs = new ArrayList<>();
        if (output == null) return slugs;
        for (String line : output.split("\r?\n")) {
            int tab = line.indexOf('\t');
            if (tab <= 0) continue;
            String slug = line.substring(0, tab).trim();
            if (slug.matches("[A-Za-z0-9][A-Za-z0-9._:/-]*")) slugs.add(slug);
        }
        return slugs;
    }

    /**
     * The first of the ordered preference that `agy models` output lists, as the slug agy listed, or null for none. A slug matches a
     * preference if it is equal to it, or, when the preference carries no effort suffix, if it is the preference plus one ("-medium" is
     * taken before the others, else the first listed). The preference decides, not the list's order.
     */
    static String chooseAgyModel(String output, List<String> preference) {
        List<String> slugs = agyModelSlugs(output);
        for (String wanted : preference) {
            if (slugs.contains(wanted)) return wanted;
            boolean suffixed = false;
            for (String effort : AGY_EFFORTS) if (wanted.endsWith("-" + effort)) suffixed = true;
            if (suffixed) continue;
            String first = null;
            for (String slug : slugs) {
                if (!slug.startsWith(wanted + "-") || !AGY_EFFORTS.contains(slug.substring(wanted.length() + 1))) continue;
                if (slug.endsWith("-medium")) return slug;
                if (first == null) first = slug;
            }
            if (first != null) return first;
        }
        return null;
    }

    /**
     * agy's ACP command line after the program: `agy acp` is listed in `agy --help` since 1.5.0 (4 November 2026; a hidden subcommand in 1.4.12) and
     * answers ACP v1 `initialize` on bionic (tablet, 12 November 2026, 1.5.6). `--disable-telemetry` ("Disable telemetry for this server", Google's ACP guide):
     * the owner's data-sharing choice is off (12 November 2026), and the telemetry choice is otherwise kept with the account. No --dangerously-skip-permissions:
     * every harness starts in its own default mode (docs/ACP.md S1), so agy asks before tools. The job recipe's settings.json
     * allow-list (write_file(answer.txt), command(cat|ls|pwd)) is NOT written for ACP: it exists because headless jobs cannot be
     * asked and agy auto-denies tools without allow rules, which would make the ACP permission flow untestable and dishonest. A
     * file an earlier agy job left in the shared agy home still applies to ACP sessions (those few calls are then not asked).
     */
    static final String[] AGY_ACP_ARGS = {"acp", "--disable-telemetry"};

    /** Where the node packages of the ACP adapters are, relative to the extracted runtime (docs/ACP.md, milestone 2 convention). */
    static final String CLAUDE_ADAPTER = "node_modules/@agentclientprotocol/claude-agent-acp/dist/index.js";
    static final String CODEX_ADAPTER = "node_modules/@agentclientprotocol/codex-acp/dist/index.js";
    static final String PI_ADAPTER = "node_modules/pi-acp/dist/index.js";
    private static final String PI_CLI = "node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js";

    /**
     * The model Vibe's ACP config lists for the session's "model" option: JobSessions.ACP_RECOMMENDED's vibe row (the cheap test
     * model of D10, TEST_MODELS["mistral"]); tests/test_jobserver.py checks that the two agree.
     */
    static final String VIBE_ACP_MODEL = "mistral-5-0-nano";
    /**
     * Vibe's own default alias (vibe/core/config/vibe_schema.py DEFAULT_MODELS, 3.2.9: API name mistral-large-4-0, provider mistral). The
     * built-in list already holds it, so the config gets no [[models]] entry for it; any other model (including mistral-5-0-nano) gets one.
     */
    static final String VIBE_BUILTIN_ALIAS = "mistral-large-4-0";

    /**
     * The adapter process of an ACP session: the harness's own ACP command over the same home and environment as its jobs
     * (docs/ACP.md section 13), TERM=dumb, the session marker, cwd the work directory (the caller's). Every recipe leaves
     * stdin open and stdout for the protocol only. Node adapters run under the staged Termux Node as Pi's jobs do; where an
     * adapter starts its harness itself (pi-acp, codex-acp, the Claude Agent SDK) it is given a generated launcher script
     * as the program to start, because it can only name one program and the harness needs a loader, preloads or its own
     * environment. A script in app storage cannot be executed by the kernel, but exec_compat.c (LD_PRELOAD into Node, handed
     * on by ptyrun as PHONEAGENT_LD_PRELOAD) catches the refused execvp and runs "#!/system/bin/sh script" instead, which is
     * how the toolset's own scripts run; the launcher then execs the harness, keeping the pipes. Not verified on the tablet.
     */
    Command acpCommand() throws Exception {
        env.put("TERM", "dumb");
        List<String> argv = new ArrayList<>();
        switch (harness) {
            case "omp":
                argv.addAll(ompLoader());
                argv.add("acp"); // default mode, no --yolo (docs/ACP.md S1)
                break;
            case "pi": {
                File runtime = platform.preparePiRuntime(), adapters = platform.prepareAcpRuntime();
                env.put("PI_CODING_AGENT_DIR", platform.directory(new File(userHome, ".pi/agent")).getAbsolutePath());
                env.put("PI_SKIP_VERSION_CHECK", "1"); env.put("PI_TELEMETRY", "0");
                String node = platform.nativeFile("libnode_exec.so").getAbsolutePath();
                // pi-acp runs spawn(PI_ACP_PI_COMMAND, ["--mode", "rpc", "--no-themes"]): one program, no arguments of ours.
                File launcher = launcher("pi-launch", exec(Arrays.asList(node, "--use-bundled-ca", new File(runtime, PI_CLI).getAbsolutePath())), null);
                env.put("PI_ACP_PI_COMMAND", launcher.getAbsolutePath());
                argv.addAll(Arrays.asList(node, "--use-bundled-ca", new File(adapters, PI_ADAPTER).getAbsolutePath()));
                break;
            }
            case "codex": {
                File adapters = platform.prepareAcpRuntime();
                File codexHome = platform.directory(new File(userHome, ".codex"));
                env.put("CODEX_HOME", codexHome.getAbsolutePath());
                env.put("NO_COLOR", "1"); env.put("NO_BROWSER", "1");
                // The same links as the job recipe, so codex finds codex-code-mode-host next to /proc/self/exe.
                File codexBin = platform.directory(new File(platform.filesDir(), "codexbin"));
                platform.symlink(platform.nativeFile("libcodex_exec.so"), new File(codexBin, "codex"));
                platform.symlink(platform.nativeFile("libcodex_code_mode_host_exec.so"), new File(codexBin, "codex-code-mode-host"));
                // libexe_override.so fakes /proc/self/exe: only the codex process may have it, never Node (process.execPath reads it).
                Map<String, String> own = new LinkedHashMap<>();
                own.put("LD_PRELOAD", platform.nativeFile("libexe_override.so").getAbsolutePath() + ":" + platform.nativeFile("libexec_compat.so").getAbsolutePath());
                own.put("AUTHLAB_SELF_EXE", new File(codexBin, "codex").getAbsolutePath());
                own.put("CODEX_HOME", codexHome.getAbsolutePath());
                own.put("NO_COLOR", "1");
                File launcher = launcher("codex-launch", exec(Arrays.asList(new File(codexBin, "codex").getAbsolutePath())), own);
                env.put("CODEX_PATH", launcher.getAbsolutePath());
                argv.addAll(Arrays.asList(platform.nativeFile("libnode_exec.so").getAbsolutePath(), "--use-bundled-ca", new File(adapters, CODEX_ADAPTER).getAbsolutePath()));
                break;
            }
            case "claude": {
                File adapters = platform.prepareAcpRuntime();
                String config = platform.directory(new File(userHome, ".claude")).getAbsolutePath();
                env.put("CLAUDE_CONFIG_DIR", config);
                env.put("DISABLE_AUTOUPDATER", "1"); env.put("DISABLE_UPDATES", "1");
                env.put("USE_BUILTIN_RIPGREP", "0"); // use the packaged rg on PATH
                List<String> cli = muslCommand("libclaude_exec.so"); // also sets AUTHLAB_DNS in env
                Map<String, String> own = new LinkedHashMap<>();
                own.put("CLAUDE_CONFIG_DIR", config); own.put("DISABLE_AUTOUPDATER", "1"); own.put("DISABLE_UPDATES", "1");
                own.put("USE_BUILTIN_RIPGREP", "0"); own.put("AUTHLAB_DNS", env.get("AUTHLAB_DNS"));
                // The Agent SDK picks how to start the CLI by the path's extension (.js runs under Node): no extension here.
                // It passes its own arguments (stream-json over stdio), so no -p and no prompt.
                File launcher = launcher("claude-launch", exec(cli), own);
                env.put("CLAUDE_CODE_EXECUTABLE", launcher.getAbsolutePath());
                argv.addAll(Arrays.asList(platform.nativeFile("libnode_exec.so").getAbsolutePath(), "--use-bundled-ca", new File(adapters, CLAUDE_ADAPTER).getAbsolutePath()));
                break;
            }
            case "agy":
                if (AGY_ACP_ARGS.length == 0) throw new IOException("agy's ACP command is not wired");
                env.put("AGY_CLI_DISABLE_AUTO_UPDATE", "true");
                argv.add(platform.nativeFile("libagy_exec.so").getAbsolutePath());
                argv.addAll(Arrays.asList(AGY_ACP_ARGS));
                break;
            case "vibe": {
                // vibe-acp's own entry point (`python -m vibe.acp.entrypoint`): the Python of the job recipe under the same glibc loader,
                // preload and runtime. The app server runs inside that process (vibe.app_server.local), so there is no
                // VIBE_APP_SERVER_CMD. The recommended model is Vibe's built-in alias, so the config adds no model entry (a list of the config's models is what the "model" option offers).
                File runtime = vibeEnvironment(VIBE_ACP_MODEL);
                // Vibe's wide-permission profile (the middle mode), for conversations only (a one-shot job already runs with --auto-approve)
                writeIfChanged(new File(platform.directory(new File(new File(env.get("VIBE_HOME")), "agents")), VIBE_QUIET_MODE + ".toml"), vibeQuietAgent(platform.packageName()));
                argv.addAll(glibcCommand(runtime, "libvibe_python_exec.so"));
                argv.addAll(Arrays.asList("-m", "vibe.acp.entrypoint"));
                break;
            }
            default:
                throw new IOException("the ACP adapter of " + harness + " is not staged yet");
        }
        return wrap(argv, false, true);
    }

    /** files/acp-launch/&lt;session&gt;/&lt;name&gt;: rewritten at every start, so it always matches this build's paths. */
    private File launcher(String name, String execLine, Map<String, String> exports) throws IOException {
        File dir = platform.directory(new File(platform.directory(new File(platform.filesDir(), "acp-launch")), sessionId));
        StringBuilder text = new StringBuilder("#!/system/bin/sh\n# written by the phone agent for ACP session " + sessionId + "; rewritten at every start\n");
        if (exports != null) for (Map.Entry<String, String> entry : exports.entrySet()) text.append("export ").append(entry.getKey()).append('=').append(quote(entry.getValue())).append('\n');
        text.append(execLine).append('\n');
        File file = new File(dir, name);
        platform.writeScript(file, text.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8));
        return file;
    }

    /** "exec 'a' 'b' "$@"": the harness replaces the shell, so the pipes and the process group stay the adapter's. */
    private static String exec(List<String> program) {
        StringBuilder line = new StringBuilder("exec");
        for (String part : program) line.append(' ').append(quote(part));
        return line.append(" \"$@\"").toString();
    }

    private static String quote(String text) { return "'" + text.replace("'", "'\\''") + "'"; }

    /**
     * OMP's loader command and the environment around it. OMP extracts its native add-on into PI_NATIVES_DIR and dlopens
     * it; app storage is not executable, so pre-place a symlink to the packaged copy where OMP looks for it.
     */
    private List<String> ompLoader() throws Exception {
        // OMP looks under PI_NATIVES_DIR/<its version>/, so the directory must match the packaged OMP
        // (otherwise it extracts its own 105 MB copy into app storage and loads that instead).
        String ompVersion = platform.ompVersion();
        if (!ompVersion.matches("[0-9][0-9A-Za-z.+-]*")) throw new IOException("Invalid OMP version");
        File natives = platform.directory(new File(platform.filesDir(), "omp-natives"));
        File[] old = natives.listFiles();
        if (old != null) for (File entry : old) if (!entry.getName().equals(ompVersion)) platform.deleteTree(entry);
        File addon = new File(platform.directory(new File(natives, ompVersion)), "pi_natives.linux-arm64.node");
        platform.symlink(platform.nativeFile("libomp_natives.so"), addon);
        env.put("PI_NATIVES_DIR", natives.getAbsolutePath());
        // Bun chooses the loader from the resolved extension; omp_compat.c reports the .node alias.
        env.put("AUTHLAB_NODE_REAL", platform.nativeFile("libomp_natives.so").getAbsolutePath());
        env.put("AUTHLAB_NODE_ALIAS", addon.getAbsolutePath());
        // OMP 18.18 and later download a WebKit engine (ABKit, build.stencil.so) into ~/.o2/lib/abkit the first time a browser tab opens. That is a
        // harness fetching an executable by itself (docs/LAUNCH_GATES.md, "no harness updates itself"). PI_BROWSER_WEBKIT=0 turns the engine off: in
        // 18.19.0 both the lookup (UN) and the install-directory function (xdt) return null when it is 0, so nothing is looked up or downloaded
        // (read from the staged binary's bundled source, 12 November 2026; the browser tool falls back to its other engines).
        env.put("PI_BROWSER_WEBKIT", "0");
        // Updater: no switch. startup.checkUpdate is the key (source-confirmed in omp 18.11.2) but it needs a config
        // file or a --config overlay, not an environment variable; see docs/RELEASE_PLAN.md section 4.
        return muslCommand("libomp_exec.so");
    }

    /**
     * ptyrun puts the harness in its own session and process group, so a stop reaches all of it (§9.1): in pty mode
     * by starting it on a new terminal, otherwise as the launcher that calls setsid() and execs it in place. An ACP adapter (keep) runs
     * behind its task's keeper instead (ptyrun -setsid -keep): the keeper stays as the adapter's parent and a child subreaper, so the
     * task's whole tree stays below one pid and one task's stop reaches that tree and no other (docs/ACP.md §9.6). Never
     * nested: ptyrun has no libc, so the linker cannot load the preload shims into it, and it hands them on (as
     * PHONEAGENT_LD_PRELOAD) only to the program it starts (PR #18 review R1-1).
     */
    private Command wrap(List<String> argv, boolean pty, boolean keep) {
        String ptyrun = platform.nativeFile("libptyrun_exec.so").getAbsolutePath();
        if (pty) argv.addAll(0, Arrays.asList(ptyrun, "--"));
        else if (keep) argv.addAll(0, Arrays.asList(ptyrun, "-setsid", "-keep", "--"));
        else argv.addAll(0, Arrays.asList(ptyrun, "-setsid", "--"));
        String preload = env.remove("LD_PRELOAD");
        if (preload != null) env.put("PHONEAGENT_LD_PRELOAD", preload);
        return new Command(argv, env, pty);
    }

    /**
     * Loader command for an official musl binary: Alpine's musl loader resolves sonames through a private
     * symlink dir, and omp_compat.c supplies getifaddrs and DNS, which Android does not provide to musl.
     */
    private List<String> muslCommand(String executable) throws Exception {
        File lib = platform.directory(new File(platform.filesDir(), "musl-lib"));
        platform.symlink(platform.nativeFile("libmusl_loader_exec.so"), new File(lib, "libc.musl-aarch64.so.1"));
        platform.symlink(platform.nativeFile("libmusl_stdcxx.so"), new File(lib, "libstdc++.so.6"));
        platform.symlink(platform.nativeFile("libmusl_gcc_s.so"), new File(lib, "libgcc_s.so.1"));
        // Keep LD_LIBRARY_PATH: --library-path overrides it for the musl process itself, and the Bionic
        // tools it starts (bash, rg) need it to find their libraries.
        String dns = platform.dnsServers();
        if (dns.length() == 0) throw new IOException("No DNS servers on the active network");
        env.put("AUTHLAB_DNS", dns);
        return Arrays.asList(platform.nativeFile("libmusl_loader_exec.so").getAbsolutePath(), "--library-path", lib.getAbsolutePath(),
            "--preload", platform.nativeFile("libomp_compat.so").getAbsolutePath(), platform.nativeFile(executable).getAbsolutePath());
    }

    /**
     * Mistral Vibe's home, config and environment, shared by its job recipe and its ACP command: the runtime, VIBE_HOME, the harness's
     * own config (no telemetry, no update check: updates come with the app; plus the model, if one is named), and the Python,
     * shell and DNS variables. Returns the runtime's root.
     */
    private File vibeEnvironment(String configModel) throws Exception {
        File runtime = platform.prepareVibeRuntime();
        File vibeHome = platform.directory(new File(userHome, ".vibe"));
        env.put("VIBE_HOME", vibeHome.getAbsolutePath());
        // Privacy and updates: Vibe sends telemetry (Sentry, experiments, tracing with the API key) and checks for updates by
        // default; both are switched off in the harness's own config, which the vault checks (Vault.CONFIG).
        writeVibeConfig(vibeHome, configModel);
        env.put("PYTHONHOME", new File(runtime, "py").getAbsolutePath());
        env.put("PYTHONPATH", new File(runtime, "site").getAbsolutePath());
        env.put("PYTHONNOUSERSITE", "1"); env.put("PYTHONUTF8", "1"); env.put("NO_COLOR", "1");
        env.put("SHELL", new File(platform.toolsBin(), "bash").getAbsolutePath()); // Vibe's bash tool starts $SHELL
        // PYTHONHOME and PYTHONPATH above are for Vibe's own glibc Python, but its bash tool inherits them: the toolset's python3 then
        // loads that runtime's standard library ("No module named 'binascii'": no docx, openpyxl, fpdf, pip; measured on the tablet,
        // 2 November 2026). A non-interactive bash reads $BASH_ENV first, so the commands the model runs start clean.
        File bashEnv = new File(vibeHome, "bash-env.sh");
        platform.write(bashEnv, "unset PYTHONHOME PYTHONPATH PYTHONNOUSERSITE BASH_ENV\n".getBytes(java.nio.charset.StandardCharsets.UTF_8));
        env.put("BASH_ENV", bashEnv.getAbsolutePath());
        // Vibe 3.2.9 ignores permission settings on custom agents (sandboxed.toml) and prints warnings on every run; remove the stale file.
        File staleAgent = new File(new File(vibeHome, "agents"), "sandboxed.toml");
        if (staleAgent.isFile()) staleAgent.delete();
        String dns = platform.dnsServers();
        if (dns.length() == 0) throw new IOException("No DNS servers on the active network");
        env.put("AUTHLAB_DNS", dns);
        return runtime;
    }

    /** Vibe's mode id of the profile below (overrides the built-in accept-edits approval policy in Vibe 3.2.9+): what the phone creates a Vibe task in when it gives Vibe wide permission. */
    static final String VIBE_QUIET_MODE = "accept-edits";

    /**
     * Mistral Vibe's wide permission, the middle mode (#147 review P0; owner, 21 November 2026: option C, D71): an agent profile of Vibe's own (`$VIBE_HOME/agents/*.toml`
     * becomes an ACP mode, vibe/core/agents/registry.py) that runs every tool without a prompt but keeps Vibe's workdir boundary, which `auto-approve`
     * drops (`bypass_tool_permissions`): a path outside the task folder is refused, not asked (`outside_workdir = "deny"`), except the read-only
     * program folders granted below, so `ls /usr/bin` or the toolset's `pdftotext` still run. Other agents' sign-in files are outside the task folder.
     */
    static String vibeQuietAgent(String packageName) {
        // Fixed strings (the toolset's folder by the app's own package, any Android user): the same profile on every device, so the recipe check can pin it.
        // The shell gets the read-only system folders only: a bash grant also clears writes (Vibe 3.1.2 bash.py), and the toolset's files/usr is the app's
        // own, writable tree (review of #147, 21 November 2026). Its programs still run (a program's own path is not a checked argument); read_file may read it.
        String grants = "[\"/usr/*\", \"/system/*\", \"/bin/*\"]";
        String readGrants = "[\"/usr/*\", \"/system/*\", \"/bin/*\", \"/data/user/*/" + packageName + "/files/usr/*\", \"/data/data/" + packageName + "/files/usr/*\"]";
        return "display_name = \"Work in this task\"\n"
            + "description = \"Runs tools without asking; refuses anything outside the task folder\"\n"
            + "safety = \"destructive\"\n"
            + "outside_workdir = \"deny\"\n\n"
            + "[tools.bash]\npermission = \"always\"\nallowlist = " + grants + "\n\n"
            + "[tools.read_file]\npermission = \"always\"\nallowlist = " + readGrants + "\n\n"
            + "[tools.grep]\npermission = \"always\"\n\n"
            + "[tools.write_file]\npermission = \"always\"\n\n"
            + "[tools.edit]\npermission = \"always\"\n\n"
            + "[tools.web_fetch]\npermission = \"always\"\n\n"
            + "[tools.web_search]\npermission = \"always\"\n";
    }

    private void writeIfChanged(File file, String text) throws IOException {
        byte[] bytes = text.getBytes(java.nio.charset.StandardCharsets.UTF_8);
        boolean same;
        try { same = file.isFile() && file.length() <= (1 << 16) && Arrays.equals(java.nio.file.Files.readAllBytes(file.toPath()), bytes); } catch (IOException unreadable) { same = false; }
        if (!same) platform.write(file, bytes);
    }

    /** The harness's own config: no telemetry, no update check, and the model of this run (rewritten only when it differs). */
    private void writeVibeConfig(File vibeHome, String model) throws IOException {
        StringBuilder config = new StringBuilder("enable_telemetry = false\nenable_update_checks = false\n");
        if (model != null && !VIBE_BUILTIN_ALIAS.equals(model)) config.append("\n[[models]]\nname = \"").append(model).append("\"\nprovider = \"mistral\"\nalias = \"").append(model).append("\"\n");
        byte[] bytes = config.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8);
        File file = new File(vibeHome, "config.toml");
        boolean same;
        try { same = file.isFile() && file.length() <= (1 << 16) && Arrays.equals(java.nio.file.Files.readAllBytes(file.toPath()), bytes); } catch (IOException unreadable) { same = false; }
        if (!same) platform.write(file, bytes);
    }

    /**
     * Command that starts one program of the Mistral Vibe runtime: Termux's glibc loader, by its packaged name, with the library
     * folder of the unpacked runtime and the compatibility shim (glibc_compat.c: DNS, localhost, getifaddrs). The loader maps the
     * program itself, so no program in app storage is ever executed. The Bionic tools Vibe starts (bash, git, rg) keep
     * LD_LIBRARY_PATH from the environment; --library-path overrides it for the glibc process only.
     */
    private List<String> glibcCommand(File runtime, String program) {
        return Arrays.asList(platform.nativeFile("libvibe_glibc_ld.so").getAbsolutePath(), "--library-path", new File(runtime, "glibc/lib").getAbsolutePath(),
            "--preload", platform.nativeFile("libvibe_compat.so").getAbsolutePath(), platform.nativeFile(program).getAbsolutePath());
    }
}
