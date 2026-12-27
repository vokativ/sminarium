#!/bin/bash
# Install (optional) and run the tools lab self-test on the tablet; prints the status and the failures.
# Usage: scripts/tablet lab/android-tools-lab/run_selftest.sh [apk] [groups, e.g. base,python]
# Full log: ~/.phone-based-agent-android-lab-tools/last-selftest.log
#
# Only a NEW run counts: the run id in files/runs/latest must differ from the one there before the launch (the launch
# is occasionally dropped, and the previous run's result must never be shown as this one's). Exit code: 0 only if the
# new run exited by itself with exit code 0, was not timed out, left no surviving process (status.json must carry a
# valid "survivors" count of 0; AGENTS.md R11: PASS needs no surviving process), and every RESULT line is PASS (at least one).
# 3: no new run started; 4: the new run did not reach a terminal status; 5: its status or log cannot be read; 1: it did not pass;
# 6: the run id from before the launch could not be read (not the same as "there was none"), so a new run cannot be told
# from an old one: nothing is launched and nothing is shown as a result.
# With ANDROID_SERIAL set (scripts/tablet and install-and-test set it) and no groups given, a finished run also appends one results-ledger
# row (app, selftest, task selftest): PASS only on exit 0, FAIL on exit 1 once the run has ended; the other codes write no row.
# Env for tests: SELFTEST_POLL_SECONDS (3), SELFTEST_START_POLLS (20: polls waiting for a new run id, 60 s),
# SELFTEST_FINISH_POLLS (300: polls waiting for the run to end, 900 s).
set -u
P=com.vokativ.phoneagent.toolslab; LOG=$HOME/.phone-based-agent-android-lab-tools/last-selftest.log
POLL=${SELFTEST_POLL_SECONDS:-3}; START_POLLS=${SELFTEST_START_POLLS:-20}; FINISH_POLLS=${SELFTEST_FINISH_POLLS:-300}
# The run id in files/runs/latest, read with one plain `run-as cat` (run-as executes its argument directly, with no shell:
# a quoted compound script would be taken as ONE command name and fail on the tablet). Stdout and stderr are read together,
# with the exit code. Prints ABSENT when cat says "No such file or directory" (confirmed: no earlier run), the id when it
# is a valid run id, and nothing (returns 1) for anything else, including a failed adb call: that must not look like "no
# earlier run".
latest() {
  local out rc=0
  out=$(adb exec-out run-as $P cat files/runs/latest 2>&1) || rc=$?
  out=${out//$'\r'/}
  if [[ "$out" == *"No such file or directory"* && "$out" != *$'\n'* ]]; then echo ABSENT; return 0; fi
  [ "$rc" -eq 0 ] || return 1
  out=${out//$'\n'/}
  [[ "$out" =~ ^[A-Za-z0-9._-]+$ ]] || return 1
  echo "$out"
}
LAB_COMMON=$(cd "$(dirname "$0")/../android-lab-common" && pwd); T0=$SECONDS; RAN=""
ledger() {  # $1 PASS|FAIL; a ledger problem is a warning, never the exit code
  [ -n "${ANDROID_SERIAL:-}" ] && [ -z "${2:-}" ] || return 0
  python3 - "$1" "$((SECONDS - T0))" "$LAB_COMMON" <<'EOF' || echo "run_selftest: warning: ledger row not written" >&2
import os, sys
sys.path.insert(0, sys.argv[3])
import results_ledger
sha = os.environ.get("INSTALLED_APK_SHA256")
error = results_ledger.append(backend="app", runner="selftest", harness=None, task="selftest", result=sys.argv[1],
                              seconds=float(sys.argv[2]), build={"apk_sha256": sha} if sha else {})
if error:
    print("run_selftest: warning: " + error, file=sys.stderr)
EOF
}
fail() { echo "run_selftest: $2" >&2; [ "$1" = 1 ] && [ -n "$RAN" ] && ledger FAIL "${GROUPS_ARG:-}"; exit "$1"; }
GROUPS_ARG=${2:-}
if [ -n "${1:-}" ]; then
  out=$(adb install -r "$1" 2>&1); echo "$out" | tail -1
  [[ "$out" == *Success* ]] || fail 1 "install failed; not running the self-test"
fi
adb shell 'input keyevent KEYCODE_WAKEUP; wm dismiss-keyguard'
before=$(latest) || fail 6 "cannot read the run id that is on the device before the launch; without it a new run cannot be told from an old one. Nothing was launched."
# before is the run id present before the launch, or ABSENT if the file is confirmed not there
adb shell am start -f 0x10008000 -n $P/.ToolsLabActivity --es action selftest ${2:+--es groups $2} >/dev/null
s=""
for ((i = 0; i < START_POLLS; i++)); do
  sleep "$POLL"
  s=$(latest) || s=""  # a failed read in the loop is only a poll without an answer
  [ -n "$s" ] && [ "$s" != ABSENT ] && [ "$s" != "$before" ] && break
  s=""
done
[ -n "$s" ] || fail 3 "no new run started after $START_POLLS polls ${POLL}s apart (latest is still '$before'); the launch was probably dropped. Not showing that run's result as this one's."
state=""; status=""
for ((i = 0; i < FINISH_POLLS; i++)); do
  status=$(adb exec-out run-as $P cat files/runs/$s/status.json 2>/dev/null)
  state=$(printf '%s' "$status" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("state",""))' 2>/dev/null)
  [ "$state" = exited ] && break
  sleep "$POLL"
done
[ "$state" = exited ] || fail 4 "run $s did not exit after $FINISH_POLLS polls ${POLL}s apart (last state: '${state:-unreadable status}')"
RAN=1
printf '%s' "$status" | tr -d '\n '; echo
mkdir -p "$(dirname "$LOG")"
adb exec-out run-as $P cat files/runs/$s/output.log > "$LOG" || fail 5 "cannot read the log of run $s"
code=$(printf '%s' "$status" | python3 -c 'import json,sys; d=json.load(sys.stdin); sv=d.get("survivors"); ok=d.get("exit_code")==0 and d.get("timed_out") is False; print("bad" if not ok else "ok" if type(sv) is int and sv==0 else "survivors")' 2>/dev/null)
passes=$(grep -c $'\tPASS\t' "$LOG")
echo "PASS: $passes"
others=$(grep RESULT "$LOG" | grep -v $'\tPASS\t')
[ -n "$others" ] && printf '%s\n' "$others" | cut -c1-330
[ "$code" != survivors ] || fail 1 "run $s: surviving processes, or the survivor count is missing or not a number (status.json 'survivors' must be 0)"
[ "$code" = ok ] || fail 1 "run $s: exit_code is not 0 or it timed out (see the status above)"
[ -z "$others" ] || fail 1 "run $s: not every check passed"
[ "$passes" -gt 0 ] || fail 1 "run $s: no PASS line in the log"
echo "run $s: all checks passed"
ledger PASS "$GROUPS_ARG"
