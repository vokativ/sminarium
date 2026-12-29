#!/usr/bin/env python3
"""Run the Auth Lab tool-coverage tasks for each harness on a connected device and print a result table.

Each run is started through the lab activity, waited on via its status.json, and recorded as one JSON line
in the output file so a partial run still leaves usable results.

Android cuts network for the app while the screen is off, even with the activity on top
(docs/HARDENING_BACKLOG.md §10). The suite therefore keeps the screen on while powered, wakes the device
before each task, and restores the setting at the end.
"""
import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "android-lab-common"))
import results_ledger  # noqa: E402  (one line per cell for every runner; PBA_LEDGER=off disables it)

PACKAGE = "com.vokativ.phoneagent.authlab"
TASKS = ["edit", "shell", "search", "csv", "web", "repo", "script", "office", "pdf", "media"]
# The suite tests the harnesses, not the models: each provider's routes use its cheapest reasonable model (owner
# decision, 18 October 2026). ChatGPT: gpt-6-luna ($0.10/$0.50 per million tokens in Pi's catalogue, against $2/$10
# for gpt-6.1-sol); Claude: Haiku 5.5; Google: Gemini 3.8 Flash; Mistral: Mistral Small 4. agentd and JobServer use them too while everything is testing (HARDENING_BACKLOG.md §22).
TEST_MODELS = {"chatgpt": "gpt-6-luna", "claude": "claude-haiku-5-5", "google": "gemini-3.8-flash", "mistral": "mistral-5-0-nano"}
CHATGPT_TEST_MODEL = TEST_MODELS["chatgpt"]
# Owner decision D65 (16 November 2026): Oh My Pi is paused, not deleted. A harness named here is in no default run and no --harness
# choice (naming it is a clear error); its routes below stay declared. Re-enable it by emptying the set.
PAUSED_HARNESSES = {"omp"}
# (label, harness, extras)
DECLARED_HARNESSES = {
    "codex": ("Codex / ChatGPT", "codex", {"model": CHATGPT_TEST_MODEL}),
    "claude": ("Claude Code / Claude", "claude", {"model": TEST_MODELS["claude"]}),
    "agy": ("Antigravity / Google", "agy", {"model": TEST_MODELS["google"]}),
    "pi": ("Pi / ChatGPT", "pi", {"provider": "openai", "model": CHATGPT_TEST_MODEL}),  # OpenAI "Sign in with ChatGPT" (backlog §17)
    "omp": ("OMP / ChatGPT", "omp", {"model": "openai-codex/" + CHATGPT_TEST_MODEL}),
    "vibe": ("Mistral Vibe / Mistral", "vibe", {"model": TEST_MODELS["mistral"]}),
}
# Informed opt-in routes (AGENTS.md R3): other vendors' OAuth clients. Run only when named with --harness, never by
# default; each needs its own sign-in first (action=login with the same provider). Pi 1.3.0 has no Google sign-in
# (its Google providers are an API key and Vertex), so there is no Pi / Google route.
# No Pi / Claude route either: Anthropic bills Pi as a third-party app on paid extra usage, which the owner keeps
# off (18 October 2026).
DECLARED_OPT_IN = {
    "omp-claude": ("OMP / Claude", "omp", {"model": "anthropic/" + TEST_MODELS["claude"]}),
    "omp-google": ("OMP / Google", "omp", {"model": "google-antigravity/" + TEST_MODELS["google"]}),
}
HARNESSES = {key: route for key, route in DECLARED_HARNESSES.items() if route[1] not in PAUSED_HARNESSES}
# The model a cell actually sends, where the account signed in on the tablet does not offer the table's model. The table above stays the app's
# own (JobSessions.HARNESSES, which tests/test_jobserver.py keeps equal to it): the app's agy jobs choose their model from `agy models`
# (AGY_MODEL_PREFERENCE), but the adb `run` action this suite uses sends the model it is given, and `agy -p --model` refuses one the account
# does not list. Antigravity on the tablet (14 December 2026, agy 1.5.30): its own "Available models" list, printed when it refused
# gemini-3.8-flash, has Gemini 4 Neon, Carbon and Hydrogen (Low, Medium, High, XHigh), the orchestrators and Claude Opus and Sonnet 5.5,
# and no Flash. Hydrogen is the cheap one (owner, 8 December 2026, D68) and Low its cheapest
# effort; `agy models` names it `gemini-4-hydrogen-low` (slugs carry the effort suffix, docs/ACP_RESULTS.md, 8 December 2026).
RUN_MODELS = {"agy": "gemini-4-hydrogen-low"}
OPT_IN = {key: route for key, route in DECLARED_OPT_IN.items() if route[1] not in PAUSED_HARNESSES}


def refuse_paused(keys):
    """ValueError naming the routes of a paused harness among `keys` (--harness values), so a request for OMP is refused, never run."""
    declared = {**DECLARED_HARNESSES, **DECLARED_OPT_IN}
    paused = [key for key in keys if key in declared and declared[key][1] in PAUSED_HARNESSES]
    if paused:
        raise ValueError(f"{', '.join(paused)}: {declared[paused[0]][1].upper()} is paused (owner decision D65), so it is not run; "
                         "re-enable it by emptying PAUSED_HARNESSES in run_suite.py")


LEGACY_TEST_MODELS = {"mistral": ("mistral-medium-3.5",)}  # Linux VM stays on Vibe 3.0.4 (D91 paused)


def provider_of(route):
    """The TEST_MODELS key (chatgpt, claude, google, mistral) whose test model a route uses, or None. `route` is a model name or a
    command line that contains it; the harness tables name the model, so no second table is kept."""
    text = route or ""
    found = next((provider for provider, model in TEST_MODELS.items() if model in text), None)
    if found is not None:
        return found
    return next((provider for provider, models in LEGACY_TEST_MODELS.items() if any(m in text for m in models)), None)


# A harness that stops on its provider's quota says so in its output. Such a failure is the result QUOTA, counted apart
# from PASS and FAIL (coordinator, 19 October 2026): a spent subscription is not a broken harness, and QUOTA means "not
# tested", not "passed". The same pattern is soak.py's QUOTA_PATTERN; vm_suite.py imports this one. It matches only
# provider diagnostics that say a limit was reached or exceeded ("hit your usage limit", "usage limit has been reached",
# "The ChatGPT user has reached their ... usage limit", usage_limit_reached, rate_limit_exceeded, quota exceeded,
# insufficient_quota, RESOURCE_EXHAUSTED, "429 ... Too Many Requests", "status 429", and Mistral's 402 "Vibe budget exhausted" /
# billing_vibe_budget_exhausted, seen in the VM on 13 November 2026), never a bare "usage limit", "rate
# limit" or "Too Many Requests". Grounded in the saved suite results: Codex, OMP and Pi quota stops; no Claude or
# Antigravity quota text has been seen, so none is listed. A matching line that looks like an exception frame or a
# fetched page (EXCEPTION_LINE, PAGE_LINE) does not count (quota_ends_the_output).
QUOTA_PATTERN = re.compile(r"\b(?:hit|reached|exceeded)\b[^\n]{0,40}\b(?:usage|rate).limits?\b|\b(?:usage|rate).limits?\b[^\n]{0,30}\b(?:reached|exceeded)\b|\busage_limit_reached\b|\brate_limit_exceeded\b|\bquota.exceeded\b|\binsufficient_quota\b|\bexceeded your current quota\b|\bRESOURCE_EXHAUSTED\b|\b429\b[^\n]{0,12}\bToo Many Requests\b|\bstatus\b[^\n]{0,3}\b429\b|\bbilling_vibe_budget_exhausted\b|\bVibe budget exhausted\b", re.I)
SUMMARY_ORDER = ("PASS", "FAIL", "QUOTA", "ERROR")


QUOTA_TAIL_LINES = 3
# Something that says the harness broke after (or instead of) hitting a limit.
FAILURE_MARKER = re.compile(r"\bTraceback\b|\bpanic:|\w*Exception\b|\w+Error:")
# A line that quotes task content rather than reporting a provider error: a Python exception frame (KeyError: ..., Exception: ...)
# or the text of a fetched page (HTTP ...).
EXCEPTION_LINE = re.compile(r"^\s*(?:[\w.]*\.)?(?:\w+(?:Error|Exception)|Exception)\s*:")
PAGE_LINE = re.compile(r"\bHTTP\b")


def normal_exit(exit_code):
    """True for a harness that ended by itself with an ordinary exit code (0-127). A signal exit (128 and up, for
    example 139 for SIGSEGV or 137 for SIGKILL), a missing code and -1 (unknown) are not normal."""
    return isinstance(exit_code, int) and not isinstance(exit_code, bool) and 0 <= exit_code < 128


def quota_ends_the_output(text):
    """True if the provider's quota phrase is on one of the last QUOTA_TAIL_LINES non-empty lines of `text` (not on an
    exception-frame or fetched-page line) and nothing after the last such line looks like a crash (a traceback, `panic:`,
    an exception name). Earlier lines may be a page the harness fetched or a log line that mentions limits."""
    lines = [line for line in text.splitlines() if line.strip()][-QUOTA_TAIL_LINES:]
    hits = [i for i, line in enumerate(lines)
            if QUOTA_PATTERN.search(line) and not EXCEPTION_LINE.search(line) and not PAGE_LINE.search(line)]
    if not hits:
        return False
    last = lines[hits[-1]]
    after = last[[m.end() for m in QUOTA_PATTERN.finditer(last)][-1]:]  # the rest of the matching line counts too
    return not FAILURE_MARKER.search("\n".join([after, *lines[hits[-1] + 1:]]))


def classify_quota(result, text, clean, exit_code):
    """Returns (result, quota_text): a FAIL whose output has the provider's quota text becomes QUOTA, but only when
    the quota is the whole story: `clean` says the run was supervised to its end (no timeout, no stray process, the
    files fetched and checked), the harness exited by itself with a normal exit code (not a crash or a kill), and the
    phrase is at the very end of the harness's own output with no traceback or exception after it
    (quota_ends_the_output). Otherwise it stays FAIL and the text is still reported as quota_text (a hint for the
    reader, not a verdict)."""
    text = text or ""
    if result != "FAIL" or not QUOTA_PATTERN.search(text):
        return result, False
    is_quota = clean and normal_exit(exit_code) and quota_ends_the_output(text)
    return ("QUOTA" if is_quota else result), True


def summary_line(rows):
    """'PASS 48  FAIL 1  QUOTA 1  ERROR 0  (QUOTA = not tested)'; other results (NOT_STARTED, ...) are added when present."""
    counts = {}
    for row in rows:
        counts[row["result"]] = counts.get(row["result"], 0) + 1
    names = list(SUMMARY_ORDER) + sorted(set(counts) - set(SUMMARY_ORDER))
    return "  ".join(f"{name} {counts.get(name, 0)}" for name in names if name in SUMMARY_ORDER or counts.get(name)) + "  (QUOTA = not tested)"


def first_row_context():
    """Extra keys for the first row of a run: the hash of the APK scripts/install-and-test verified, if it set it."""
    sha = os.environ.get("INSTALLED_APK_SHA256")
    return {"installed_apk_sha256": sha} if sha else {}


def ledger_append(**fields):
    """results_ledger.append, with a ledger problem printed as a warning: it never changes a suite's result or exit code."""
    error = results_ledger.append(**fields)
    if error:
        print(f"warning: {error}", file=sys.stderr, flush=True)


def adb(*args, check=True):
    return subprocess.run(["adb", *args], capture_output=True, text=True, check=check).stdout


def read_private(path):
    return adb("exec-out", "run-as", PACKAGE, "cat", path, check=False)


def keep_awake():
    """Returns the settings to restore after the suite."""
    saved = {("global", "stay_on_while_plugged_in"): adb("shell", "settings", "get", "global", "stay_on_while_plugged_in").strip()}
    adb("shell", "settings", "put", "global", "stay_on_while_plugged_in", "15")  # AC, USB, wireless and dock
    return saved


def restore(saved):
    for (namespace, key), value in saved.items():
        if value == "null":
            adb("shell", "settings", "delete", namespace, key, check=False)
        else:
            adb("shell", "settings", "put", namespace, key, value, check=False)


def locked():
    return "isKeyguardShowing=true" in adb("shell", "dumpsys", "window")


def wake():
    # A lock screen over the app counts as background too: the screen is on but the app has no network.
    if "mWakefulness=Awake" not in adb("shell", "dumpsys", "power") or locked():
        adb("shell", "input", "keyevent", "KEYCODE_WAKEUP")
        time.sleep(1)
        adb("shell", "wm", "dismiss-keyguard", check=False)
        time.sleep(2)
    if "mWakefulness=Awake" not in adb("shell", "dumpsys", "power") or locked():
        raise SystemExit("Device will not stay awake and unlocked; the app would have no network")


def run_task(harness, extras, task, timeout):
    wake()
    previous = read_private("files/sessions/latest").strip()
    command = ["shell", "am", "start", "-f", "0x10008000", "-n", f"{PACKAGE}/.AuthLabActivity",
               "--es", "action", "run", "--es", "harness", harness, "--es", "task", task]
    for key, value in extras.items():
        command += ["--es", key, value]
    session = None
    for _ in range(3):  # a launch right after an install or a previous run is occasionally dropped
        adb(*command)
        for _ in range(20):
            time.sleep(1)
            latest = read_private("files/sessions/latest").strip()
            if latest and latest != previous:
                session = latest
                break
        if session:
            break
    if not session:
        return {"result": "NOT_STARTED"}
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            status = json.loads(read_private(f"files/sessions/{session}/status.json"))
        except json.JSONDecodeError:
            status = {}
        if status.get("state") in ("exited", "failed"):
            break
        time.sleep(4)
    else:
        adb("shell", "am", "start", "-f", "0x10008000", "-n", f"{PACKAGE}/.AuthLabActivity", "--es", "action", "cancel")
        time.sleep(3)
        status = json.loads(read_private(f"files/sessions/{session}/status.json") or "{}")
    started, finished = status.get("started_utc"), status.get("finished_utc")
    seconds = None
    if started and finished:
        parse = lambda s: time.mktime(time.strptime(s, "%Y-%m-%dT%H:%M:%SZ"))
        seconds = int(parse(finished) - parse(started))
    result = status.get("result", status.get("state"))
    verify = status.get("verify")
    clean = (status.get("state") == "exited" and not status.get("timed_out") and not status.get("cancelled")
             and not status.get("surviving_processes") and not (isinstance(verify, dict) and verify.get("error")))
    result, quota_text = classify_quota(result, f"{status.get('screen_tail') or ''}\n{status.get('error') or ''}", clean,
                                       status.get("exit_code"))
    row = {"session": session, "result": result, "exit": status.get("exit_code"),
           "seconds": seconds, "verify": verify, "error": status.get("error"),
           "tail": (status.get("screen_tail") or "")[-400:]}
    if quota_text:
        row["quota_text"] = True
    return row


def harness_route(key):
    """argparse type of --harness: a paused harness's route is refused with the reason, any other name goes on to `choices`."""
    try:
        refuse_paused([key])
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error))
    return key


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--harness", action="append", type=harness_route, choices=sorted({**HARNESSES, **OPT_IN}), help="default: the five standard harness routes (OMP is paused, owner decision D65, and is refused by name); the OPT_IN routes only by name")
    parser.add_argument("--task", action="append", choices=TASKS, help="default: all")
    parser.add_argument("--timeout", type=int, default=660)
    parser.add_argument("--output", required=True, help="JSON lines results file (appended)")
    arguments = parser.parse_args()
    rows = []
    saved = keep_awake()
    try:
        run_all(arguments, rows)
    finally:
        restore(saved)
    print(summary_line(rows), flush=True)
    return 0 if all(r["result"] == "PASS" for r in rows) else 1


def run_all(arguments, rows):
    refuse_paused(arguments.harness or [])
    context = first_row_context()
    build = {"apk_sha256": os.environ["INSTALLED_APK_SHA256"]} if os.environ.get("INSTALLED_APK_SHA256") else {}
    with open(arguments.output, "a") as out:
        exhausted = set()  # providers whose quota ended a run: their remaining cells are not started
        for key in arguments.harness or list(HARNESSES):
            label, harness, extras = {**HARNESSES, **OPT_IN}[key]
            provider = provider_of(extras.get("model"))   # the table's model names the provider (and its quota)
            if key in RUN_MODELS:
                extras = {**extras, "model": RUN_MODELS[key]}
            for task in arguments.task or TASKS:
                if provider in exhausted:
                    row = {"harness": key, "label": label, "task": task, "session": None, "result": "QUOTA", "exit": None,
                           "seconds": None, "verify": None, "error": None, "tail": "", "skipped": "provider exhausted", **context}
                else:
                    row = {"harness": key, "label": label, "task": task, **run_task(harness, extras, task, arguments.timeout), **context}
                context = {}  # only the first row of the run carries it
                row["utc"] = results_ledger.utc_now()
                out.write(json.dumps(row) + "\n")
                out.flush()
                rows.append(row)
                ledger_append(backend="app", runner="run_suite", harness=key, task=task, result=row["result"], seconds=row.get("seconds"),
                              build=build, file=arguments.output, utc=row["utc"])
                if row["result"] == "QUOTA" and provider:
                    exhausted.add(provider)
                print(f"{label:24} {task:7} {row['result']:12} {row.get('seconds')}s{'  skipped: provider exhausted' if row.get('skipped') else ''}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
