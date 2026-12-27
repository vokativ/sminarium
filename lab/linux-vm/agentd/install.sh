#!/bin/sh
# Install agentd in the Android Linux VM. Usage: sudo sh install.sh <pairing-token> [--restart-forwarder]
# (Product: the phone app shows a one-line command that downloads this script with the token filled in.)
# --restart-forwarder also restarts the Terminal app's linux_vm_manager.service so agentd-forwarder-fix takes effect now (see the end).
set -eu
token=${1:?pairing token required}
restart_forwarder=0
case "${2:-}" in
  "") ;;
  --restart-forwarder) restart_forwarder=1 ;;
  *) echo "usage: sudo sh install.sh <pairing-token> [--restart-forwarder]" >&2; exit 2 ;;
esac
# agentd refuses to serve with a blank token; refuse one here too, and anything but printable ASCII without spaces.
[ "$(printf '%s' "$token" | tr -d '[:graph:]' | wc -c)" -eq 0 ] || { echo "pairing token: printable ASCII, no spaces" >&2; exit 2; }
here=$(cd "$(dirname "$0")" && pwd)
# bubblewrap: Codex's sandboxed modes (its default "agent" and "read-only" in ACP sessions) run every command through `bwrap`;
# without it each command panics ("bubblewrap is unavailable") and the model must escalate or gives up (measured 2 November 2026).
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq iptables chromium bubblewrap >/dev/null
# Jobs and the shared browser run as `agent`: no sudo, a 0700 home, in no group but its own. `droid` keeps its sudo for
# the Terminal app (its enable_display, enable_gfxstream and restore-backup use it).
id agent >/dev/null 2>&1 || useradd --create-home --user-group --shell /bin/bash --comment "agentd jobs" agent
[ "$(getent passwd agent | cut -d: -f6)" = /home/agent ] || { echo "user agent: home must be /home/agent" >&2; exit 1; }
[ "$(id -nG agent)" = agent ] || { echo "user agent must be in group agent only, not: $(id -nG agent)" >&2; exit 1; }
LC_ALL=C sudo -l -U agent | grep -q 'is not allowed to run sudo' || { echo "user agent can run sudo; remove that first" >&2; exit 1; }
chmod 700 /home/agent
# A VM set up before the job user: harnesses and sign-ins still in droid's home are not found by jobs any more.
for item in .codex .claude .claude.json .gemini .pi .omp; do
  if [ -e "/home/droid/$item" ]; then
    echo "NOTE: harness sign-ins are still in /home/droid; jobs run as agent now. Move them (never copy):" >&2
    echo "      sudo python3 $here/move-signins.py --dry-run, then the same without --dry-run" >&2
    break
  fi
done
install -d -m 755 /opt/agentd
install -m 755 "$here/agentd.py" /opt/agentd/agentd.py
# agentd.py imports these from its own directory: the ACP broker, its redaction port and the enrollment book.
for module in acp_broker.py acp_redact.py acp_asks.py enrollment.py; do
  install -m 644 "$here/$module" "/opt/agentd/$module"
done
# The credential key names both ACP brokers load (lab/shared/): acp_broker.py reads it from its own directory; without it agentd does not start the ACP broker.
install -m 644 "$here/../../shared/acp_redaction_rules.json" /opt/agentd/acp_redaction_rules.json
install -m 755 "$here/agent-lan-guard" /usr/local/sbin/agent-lan-guard
# `sudo agentd-enroll` lets the host app get its own token; it needs enrollment.py from /opt/agentd (root-owned).
install -m 755 "$here/agentd-enroll" /usr/local/sbin/agentd-enroll
install -m 755 "$here/agentd-forwarder-fix" /usr/local/sbin/agentd-forwarder-fix
install -d -m 700 /etc/agentd
install -d -m 700 /etc/agentd/tokens.d  # enrolled clients' token hashes; a re-install keeps them
umask 077
# Replace the token atomically (agentd reads it on every request): never truncate the live file. One command per
# line: `set -e` does not stop at a failure inside an && list.
tmp=$(mktemp /etc/agentd/.token.XXXXXX)
trap 'rm -f "$tmp"' EXIT
printf '%s\n' "$token" > "$tmp"
chmod 600 "$tmp"
mv -f "$tmp" /etc/agentd/token
# Only a NEW install gets block_lan false (D18: off by default); a VM that already has settings.json keeps its saved value.
[ -f /etc/agentd/settings.json ] || echo '{"block_lan": false}' > /etc/agentd/settings.json
install -m 644 "$here/agentd.service" "$here/agent-browser.service" /etc/systemd/system/
grep -q '^BROWSER=' /etc/environment || echo 'BROWSER=/bin/true' >> /etc/environment
systemctl daemon-reload
systemctl enable agent-browser.service agentd.service
# Restart, not `enable --now`, which leaves a running agentd or Chromium on its old code. Restarting agentd stops
# running jobs (ExecStopPost stops their scopes; at startup agentd stops any left and lists in /v1/health those it
# cannot confirm stopped), and the new agentd does not know their IDs (404). Chromium is always restarted too: apt-get
# may have upgraded it or its unit changed, and no job can be using it once agentd has restarted.
systemctl restart agent-browser.service agentd.service
# Installed only once agentd answers with this token (its startup applies the LAN guard first; allow 2 minutes).
AGENTD_TOKEN=$token python3 -c '
import os, sys, time, urllib.request
request = urllib.request.Request("http://127.0.0.1:8765/v1/settings", headers={"Authorization": "Bearer " + os.environ["AGENTD_TOKEN"]})
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never through an http_proxy: the request carries the token
deadline = time.monotonic() + 120
while True:
    try:
        sys.exit(opener.open(request, timeout=5).status != 200)
    except OSError:
        if time.monotonic() > deadline:
            sys.exit(1)
        time.sleep(1)
' || { echo "agentd is not answering with the new token; see journalctl -u agentd" >&2; exit 1; }
for unit in agent-browser.service agentd.service; do
  systemctl is-active --quiet "$unit" || { echo "$unit is not active; see journalctl -u $unit" >&2; exit 1; }
done
echo "agentd installed; allow port 8765 in the Terminal notification (Allow always)."
echo "To connect the host app to Linux mode, run: sudo agentd-enroll (it prints a code to type into the app)."
# The Terminal app's guest agent leaks one dead socat per forwarded connection and, when 4621 are there, stops forwarding (docs/LINUX_VM_MODE.md
# "The forwarder leak"). This writes a systemd drop-in for linux_vm_manager.service that ignores SIGCHLD; it changes nothing running. It takes
# effect when that service restarts, which drops ssh and agentd connections for 10 to 30 s, so it is only done with --restart-forwarder.
agentd-forwarder-fix install
if [ "$restart_forwarder" = 1 ]; then
  agentd-forwarder-fix restart
else
  echo "To start it now (drops the connections through the Terminal app for 10 to 30 s): sudo agentd-forwarder-fix restart (check: sudo agentd-forwarder-fix check)"
fi
