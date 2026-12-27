#!/bin/bash
# Run an ad-hoc bash script inside the tools lab app (its sandbox, its toolset) and print its output and status.
# Usage: scripts/tablet lab/android-tools-lab/run_exec.sh '<script>' [timeout seconds]
set -u
P=com.vokativ.phoneagent.toolslab
adb shell 'input keyevent KEYCODE_WAKEUP; wm dismiss-keyguard'
start=$(adb shell date -u +%Y%m%dT%H%M%SZ | tr -d '\r')
adb shell am start -f 0x10008000 -n $P/.ToolsLabActivity --es action exec --es cmd "$(printf '%s' "$1" | base64 -w0)" ${2:+--es timeout $2} >/dev/null
for i in $(seq 1 300); do
  sleep 2; s=$(adb exec-out run-as $P cat files/runs/latest 2>/dev/null)
  [[ "$s" > "$start" ]] && adb exec-out run-as $P cat files/runs/$s/status.json 2>/dev/null | grep -q '"exited"' && break
done
adb exec-out run-as $P cat files/runs/$s/output.log
adb exec-out run-as $P cat files/runs/$s/status.json | tr -d '\n '; echo
