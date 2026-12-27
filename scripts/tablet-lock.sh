# tablet-lock.sh: the tablet lock, sourced by scripts/tablet and scripts/install-and-test (never run directly).
#
# One lock file ($TABLET_LOCK), taken with flock on FD 9. The two scripts take it separately: neither can use the other's
# hold. A process that scripts/tablet started gets TABLET_LOCK_HELD=1 in its environment, and both scripts REFUSE to run
# when that variable is set (exit 2) instead of waiting for their own parent. The variable proves nothing about who
# holds the lock now, so it is only ever a reason to refuse, never a reason to skip the lock.
#
# Holder record "$LOCK.holder": who, why, since, pid and cmd (the executable's basename and nothing else: no argument,
# flag, flag value or URL, any of which can carry a secret). Waiter records "$LOCK.waiters/<pid>": who, since, pid; each
# is written to ".<pid>.tmp" and renamed, so a reader never sees half a record. Status removes only complete records whose
# pid is dead, and never touches an unfinished one.
#
# Lock log (acquired / released / gave-up, one line each; see lock_log): its cmd= field is only the executable's basename,
# plus `-c` or the repo-relative script path (.py or .sh) for an interpreter, and `install-and-test <apk basename>` in
# front for install-and-test. Each log write is bounded to about 3 s and never holds the lock descriptor: a path that is
# not a regular file is skipped with one warning.
#
# Screen off at the end (issue #49): when the caller sets SLEEP_AFTER=1, the EXIT trap sends
# `adb -s "$SERIAL" shell input keyevent KEYCODE_SLEEP` as the last adb call, still holding the lock, bounded by
# TABLET_SLEEP_TIMEOUT seconds (default 10). It never changes the exit code, and it does not run if the tablet was never
# reached. scripts/install-and-test does it unless --keep-awake / TABLET_KEEP_AWAKE=1; scripts/tablet only with
# --sleep-after / TABLET_SLEEP_AFTER=1.
#
# flock exit codes: 0 got it; 99 (our -E value) busy or timed out; anything else is a flock error (missing binary, bad
# file, bad option). An error is reported and the script exits 70 without running anything; it is never taken for busy.

SERIAL="${TABLET_SERIAL:-TABLETSERIAL01}"
LOCK="${TABLET_LOCK:-/tmp/phone-agent-tablet.lock}"
INFO="$LOCK.holder"
WAITERS="$LOCK.waiters"
OMP_LOCK="${OMP_REVIEW_LOCK:-/tmp/phone-agent-omp-review.lock}"
WAIT="${TABLET_LOCK_WAIT:-3600}"
BUSY=99

# One line of plain text: control characters removed, at most $2 characters (default 80).
clean() { printf '%s' "$1" | tr -d '\000-\037\177' | cut -c1-"${2:-80}"; }

my_who() { local who; who=$(clean "${TABLET_WHO:-${USER:-unknown}@$(basename "$PWD")}"); printf '%s' "${who//|//}"; }

# Root of the repository this script lives in (the parent of scripts/): script paths in the lock log are shown relative to it.
REPO_ROOT="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"

# The executable's basename and nothing else. A name with anything but letters, digits and . _ + - (an environment
# assignment such as FOO=secret, a URL, a shell string) is not a program name: it is shown as "unknown".
sanitize_cmd() {
  local name="${1##*/}"
  if [[ "$name" =~ ^[A-Za-z0-9._+-]+$ ]]; then clean "$name" 100; else printf 'unknown'; fi
}

# A script path that is safe to log: relative to the repository (or the current directory), never an absolute path
# elsewhere (its basename only), never with ".." in it, only letters, digits and . _ + - /. Empty if nothing safe is left.
safe_script_path() {
  local path="$1"
  if [[ "$path" == "$REPO_ROOT"/* ]]; then path="${path#"$REPO_ROOT"/}"
  elif [[ "$path" == "$PWD"/* ]]; then path="${path#"$PWD"/}"
  elif [[ "$path" == /* || "$path" == *..* ]]; then path="${path##*/}"; fi
  path="${path#./}"
  [[ "$path" =~ ^[A-Za-z0-9._+/-]+$ ]] || return 0
  clean "$path" 100
}

# What the lock log may say about a command line "$@", and nothing more: the executable's basename (see sanitize_cmd) and,
# when the executable is an interpreter (python, python3, python3.N, bash, sh):
#   - the literal `-c` if an option cluster ending in c comes first (the string after it is code: never shown), or
#   - the repo-relative path of the first non-option argument if it ends in .py or .sh (a script, not its arguments).
# Only options known to take no value (-u -B -E -s -S -I -O -q -v -x -e -l -i -p -f -n -a, alone or clustered) are skipped
# on the way to the script: any other option (-m, -W, -o, --anything) may take a value, so the search stops there.
# No other argument, flag, flag value, URL, environment assignment or shell string is ever included.
safe_cmd_id() {
  local exe id arg script
  (($#)) || return 0
  exe=$(sanitize_cmd "$1"); id="$exe"
  shift
  case "$exe" in python|python3|python3.[0-9]*|bash|sh) ;; *) printf '%s' "$id"; return 0 ;; esac
  for arg in "$@"; do
    if [[ "$arg" =~ ^-[A-Za-z]*c$ ]]; then id+=" -c"; break; fi
    if [[ "$arg" =~ ^-[uBEsSIOqvxelipfna]+$ ]]; then continue; fi
    if [[ "$arg" != -* && ( "$arg" == *.py || "$arg" == *.sh ) ]]; then
      script=$(safe_script_path "$arg")
      [[ -z "$script" ]] || id+=" $script"
    fi
    break
  done
  printf '%s' "$id"
}

# Value of key $1 in the key=value file $2 (empty if missing).
field() {
  local line
  [[ -r "$2" ]] || return 0
  while IFS= read -r line; do
    if [[ "$line" == "$1="* ]]; then printf '%s' "${line#*=}"; return 0; fi
  done < "$2"
}

# "12 min ago" for an ISO UTC time; empty if it cannot be read.
ago() {
  local then now seconds
  then=$(date -u -d "$1" +%s 2>/dev/null) || return 0
  now=$(date -u +%s)
  seconds=$((now - then))
  if ((seconds < 120)); then printf '%ss ago' "$seconds"
  elif ((seconds < 7200)); then printf '%s min ago' $((seconds / 60))
  else printf '%s h ago' $((seconds / 3600)); fi
}

alive() { [[ -n "$1" && "$1" =~ ^[0-9]+$ && -d "/proc/$1" ]]; }

# Live waiters, oldest first, as "who|since|pid" lines. Temporary names (a leading dot) and records without a pid are
# another process's unfinished work: ignored, never deleted. A complete record whose pid is dead is removed.
live_waiters() {
  local file pid
  [[ -d "$WAITERS" ]] || return 0
  for file in "$WAITERS"/*; do  # the glob skips names that start with a dot
    [[ -f "$file" ]] || continue
    pid=$(field pid "$file")
    [[ -n "$pid" ]] || continue
    if alive "$pid"; then
      printf '%s|%s|%s\n' "$(field since "$file")" "$(field who "$file")" "$pid"
    else
      rm -f "$file"
    fi
  done | sort | while IFS='|' read -r since who pid; do printf '%s|%s|%s\n' "$who" "$since" "$pid"; done
}

holder_summary() {
  local who since
  who=$(field who "$INFO"); since=$(field since "$INFO")
  if [[ -z "$who" ]]; then echo "details not written yet"; return; fi
  echo "$who, pid $(field pid "$INFO"), since $since${since:+ ($(ago "$since"))}"
}

# Line 1 is `free`, `held: ...` or `unknown: ...` (a flock error); a loop that waits for the tablet reads only that line.
show_status() {
  local who since pid count=0 omp=0 rc=0
  flock -n -E "$BUSY" "$LOCK" true 2>/dev/null || rc=$?
  case "$rc" in
    0) echo "free" ;;
    "$BUSY")
      echo "held: $(holder_summary)"
      if [[ -n "$(field why "$INFO")" ]]; then echo "  purpose: $(field why "$INFO")"; fi
      if [[ -n "$(field cmd "$INFO")" ]]; then echo "  command: $(field cmd "$INFO")"; fi
      if [[ -n "$(field pid "$INFO")" ]] && ! alive "$(field pid "$INFO")"; then echo "  note: that pid is not running"; fi ;;
    *) echo "unknown: flock failed (exit $rc) on $LOCK" ;;
  esac
  while IFS='|' read -r who since pid; do
    [[ -n "$pid" ]] || continue
    if ((count++ == 0)); then echo "waiting:"; fi
    echo "  $who, pid $pid, since $since${since:+ ($(ago "$since"))}"
  done < <(live_waiters)
  if ((count == 0)); then echo "waiting: nobody"; fi
  if [[ ! -e "$OMP_LOCK" ]]; then
    echo "OMP review lock: free"
  else
    flock -n -E 99 "$OMP_LOCK" true 2>/dev/null || omp=$?
    case "$omp" in
      0) echo "OMP review lock: free" ;;
      99) echo "OMP review lock: held" ;;
      *) echo "OMP review lock: unknown ($OMP_LOCK cannot be opened)" ;;
    esac
  fi
}

# Exit 2 if this process runs inside a command started by scripts/tablet (or inherited its environment).
refuse_if_inside_tablet() {
  if [[ -n "${TABLET_LOCK_HELD:-}" ]]; then
    echo "$1: TABLET_LOCK_HELD is set, so this runs inside scripts/tablet (or inherited its environment). Do not wrap $1 in scripts/tablet, and do not start it from a tablet call: it takes the lock itself. Refusing; nothing was run." >&2
    exit 2
  fi
}

# SLEEP_AFTER=1 (set by the caller before acquire_tablet) turns the screen off as the very last adb call, on every exit
# once the tablet answered: success, a failing command and an early failure alike, but NOT when the exit status is 130 or
# 143 (SIGINT or SIGTERM reached this script or ended the command): an interrupted run may leave the app's session alive
# for the owner to clean up, and with the screen off it would have no network. SCREEN_READY is set once `get-state`
# succeeded, so a missing tablet is never asked to sleep.
HOLDING=0 WAITER_FILE="" FLOCK_PID="" SLEEP_AFTER="${SLEEP_AFTER:-0}" SCREEN_READY=0
LOCK_T0=0 LOCK_ACQUIRED=0 LOCK_CMD_ID="" LOCK_LOG_WARNED=0
SLEEP_TIMEOUT="${TABLET_SLEEP_TIMEOUT:-10}"

# Runs from the EXIT trap while FD 9 still holds the lock, after the wrapped command has ended (so nothing the command
# needs the network for is running: Android has no network with the screen off). Bounded by a timeout, and it can never
# change the exit status: its failure is ignored (the `|| true` also keeps `set -e` from ending the trap early).
sleep_screen() {
  ((SLEEP_AFTER && SCREEN_READY)) || return 0
  [[ "$1" == 130 || "$1" == 143 ]] && return 0
  timeout -k 2 "$SLEEP_TIMEOUT" adb -s "$SERIAL" shell input keyevent KEYCODE_SLEEP </dev/null >/dev/null 2>&1 9>&- || true
}

# Lock log: one line per event, appended to ${TABLET_LOCK_LOG:-$HOME/.phone-based-agent-android-lab-auth/results/tablet-lock.log}:
#   <utc> acquired|released|gave-up holder=<who> pid=<pid> waited_s=<n> held_s=<n> cmd=<id>
# waited_s runs from the first attempt to the acquisition (or to giving up); held_s from the acquisition to the release
# (0 for acquired and gave-up). <id> is built by safe_cmd_id and holds only: the executable's basename; for an
# interpreter (python, python3, bash, sh) also `-c` or the repo-relative path of its script (.py or .sh); for
# scripts/install-and-test also `install-and-test <apk basename>` in front. Never another argument, flag value, URL,
# environment assignment or shell string: any of them can carry a secret.
# Each write runs in a child under `timeout -k 1 2` (so it is over in about 3 s at the most, whatever the filesystem
# does) started with `9>&- </dev/null` (so it never holds the lock descriptor, even if it outlives the timeout). The
# child creates the directory, opens the file O_APPEND|O_CREAT|O_NONBLOCK, fstat's the open descriptor and refuses
# anything that is not a regular file (a symlink to one is fine): a FIFO, device, socket or directory is never written,
# and swapping the path for a FIFO after a check cannot block it. A log that cannot be written (refused, timed out,
# directory not creatable) is warned about once on stderr and never changes what the locked command does or its exit
# status.
LOCK_LOG_APPENDER='
import os, stat, sys
path, line = sys.argv[1], sys.argv[2]
os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NONBLOCK | os.O_NOCTTY, 0o644)
if not stat.S_ISREG(os.fstat(fd).st_mode):
    sys.exit(1)
os.write(fd, (line + "\n").encode())
'

# The interpreter is a fixed path, not looked up on PATH: a caller's PATH may hold a different python3 (the tests put stand-ins
# there). TABLET_LOCK_PYTHON overrides it.
LOCK_LOG_PYTHON="${TABLET_LOCK_PYTHON:-/usr/bin/python3}"

# Append line $2 to file $1 as described above; returns non-zero if it was refused, failed or timed out.
lock_log_append() {
  timeout -k 1 2 "$LOCK_LOG_PYTHON" -c "$LOCK_LOG_APPENDER" "$1" "$2" 9>&- </dev/null >/dev/null 2>&1
}

lock_log() {
  local event="$1" waited="$2" held="$3" file who line
  file="${TABLET_LOCK_LOG:-$HOME/.phone-based-agent-android-lab-auth/results/tablet-lock.log}"
  who=$(my_who); who="${who//[[:space:]]/_}"
  line=$(printf '%s %s holder=%s pid=%s waited_s=%s held_s=%s cmd=%s' "$(date -u +%FT%TZ)" "$event" "$who" "$$" "$waited" "$held" \
    "$(clean "$LOCK_CMD_ID" 120)")
  if lock_log_append "$file" "$line"; then
    return 0
  fi
  if ((LOCK_LOG_WARNED == 0)); then
    LOCK_LOG_WARNED=1
    echo "tablet lock: cannot write the lock log $file (not a regular file, not creatable, or too slow); carrying on" >&2
  fi
  return 0
}

lock_cleanup() {
  local status=$?  # the exit status being left with: it must stay exactly that
  sleep_screen "$status"
  if [[ -n "$FLOCK_PID" ]]; then kill "$FLOCK_PID" 2>/dev/null || true; fi
  if [[ -n "$WAITER_FILE" ]]; then rm -f "$WAITER_FILE" "$WAITERS/.$$.tmp"; fi
  if ((HOLDING)); then lock_log released $((LOCK_ACQUIRED - LOCK_T0)) $(($(date +%s) - LOCK_ACQUIRED)); rm -f "$INFO"; fi
}

lock_error() { echo "$1: $2; not running anything (this is a flock error, not a busy tablet)" >&2; exit 70; }

# Take the lock (waiting up to $WAIT seconds, exit 75 if still busy), write the holder record for program $2 (only its
# basename is kept), and make the tablet ready: ANDROID_SERIAL exported, device present (exit 69 if not), screen awake.
# $1 names the caller in messages; optional $3 is the id for the lock log, already safe (see safe_cmd_id; default: the
# basename of $2). Afterwards every child
# must be started with `9>&-` so it does not inherit the lock.
acquire_tablet() {
  local caller="$1" rc=0
  LOCK_T0=$(date +%s)
  LOCK_CMD_ID="${3:-$(sanitize_cmd "$2")}"
  trap lock_cleanup EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  trap 'exit 129' HUP
  exec 9>"$LOCK" || lock_error "$caller" "cannot open the lock file $LOCK"
  flock -n -E "$BUSY" 9 || rc=$?
  if ((rc == BUSY)); then
    mkdir -p "$WAITERS"
    WAITER_FILE="$WAITERS/$$"
    printf 'who=%s\nsince=%s\npid=%s\n' "$(my_who)" "$(date -u +%FT%TZ)" "$$" > "$WAITERS/.$$.tmp"
    mv -f "$WAITERS/.$$.tmp" "$WAITER_FILE"  # a reader sees the whole record or none
    echo "tablet busy ($(holder_summary)); waiting up to ${WAIT}s..." >&2
    # In the background, so that a signal ends the wait at once; the lock is on the shared file description (FD 9).
    flock -w "$WAIT" -E "$BUSY" 9 &
    FLOCK_PID=$!
    rc=0
    wait "$FLOCK_PID" || rc=$?
    FLOCK_PID=""
    if ((rc == BUSY)); then
      echo "tablet still busy after ${WAIT}s; giving up without running the command" >&2
      lock_log gave-up $(($(date +%s) - LOCK_T0)) 0
      exit 75
    fi
    ((rc == 0)) || lock_error "$caller" "flock exited $rc while waiting for $LOCK"
    rm -f "$WAITER_FILE"
    WAITER_FILE=""
  elif ((rc != 0)); then
    lock_error "$caller" "flock exited $rc on $LOCK"
  fi
  HOLDING=1
  LOCK_ACQUIRED=$(date +%s)
  lock_log acquired $((LOCK_ACQUIRED - LOCK_T0)) 0
  {
    printf 'who=%s\n' "$(my_who)"
    printf 'why=%s\n' "$(clean "${TABLET_WHY:-}" 120)"
    printf 'since=%s\npid=%s\n' "$(date -u +%FT%TZ)" "$$"
    printf 'cmd=%s\n' "$(sanitize_cmd "$2")"
  } > "$INFO.$$"
  mv -f "$INFO.$$" "$INFO"
  export ANDROID_SERIAL="$SERIAL" TABLET_LOCK_HELD=1
  adb -s "$SERIAL" get-state >/dev/null 2>&1 9>&- || { echo "tablet $SERIAL not connected" >&2; exit 69; }
  SCREEN_READY=1
  # The app has no network while the lock screen shows (backlog §10); wake and unlock before any device work.
  adb -s "$SERIAL" shell 'input keyevent KEYCODE_WAKEUP; wm dismiss-keyguard' </dev/null >/dev/null 2>&1 9>&- || true  # </dev/null: it must not eat the caller's stdin
}
