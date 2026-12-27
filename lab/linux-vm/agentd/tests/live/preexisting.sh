#!/bin/bash
# A TCP connection the VM opens to the Android host (its gateway) while the guard is off; the guard goes on midway.
# Prints what the listener received. Usage: scripts/tablet lab/linux-vm/agentd/tests/live/preexisting.sh <label> [keep-off]
# Turns the LAN guard off and on again via the API; the last line shows its final state (must be on).
V="${PHONE_AGENT_VM_DIR:-$HOME/.config/phone-based-agent/vm}"
SSH="ssh -i $V/vmkey -o UserKnownHostsFile=$V/known_hosts -p 8022 droid@127.0.0.1"
cd "$(dirname "$0")"
adb forward tcp:8022 tcp:8022 >/dev/null; adb forward tcp:8765 tcp:8765 >/dev/null
GW=$($SSH "ip -4 route show default | awk '{print \$3; exit}'")  # the Android host, as seen from the VM
adb shell 'rm -f /data/local/tmp/recv.txt; setsid toybox nc -l -p 9999 > /data/local/tmp/recv.txt 2>&1 < /dev/null &' 
python3 -c 'from api import call; print("guard off:", call("POST", "/v1/settings", {"block_lan": False}))'
$SSH 'python3 -c "
import socket, time
s = socket.create_connection((\"$GW\", 9999), timeout=5); s.sendall(b\"before\n\"); time.sleep(12)
try:
    s.sendall(b\"after\n\"); time.sleep(2); s.sendall(b\"after2\n\"); print(\"send after: ok\")
except OSError as e: print(\"send after:\", e)
" > /tmp/pre.out 2>&1 &'
sleep 4
[ "${2:-}" = keep-off ] || python3 -c 'from api import call; print("guard on:", call("POST", "/v1/settings", {"block_lan": True}))'
sleep 14
echo "[$1] VM side: $($SSH cat /tmp/pre.out)"
echo "[$1] listener received: $(adb shell cat /data/local/tmp/recv.txt | tr '\n' ' ')"
$SSH 'python3 -c "
import socket
try: socket.create_connection((\"$GW\", 9999), timeout=5); print(\"new connection: open\")
except OSError as e: print(\"new connection:\", e)
"'
adb shell 'pkill -f "nc -l -p 9999"; rm -f /data/local/tmp/recv.txt'
python3 -c 'from api import call; print("final guard:", call("GET", "/v1/health")[1]["lan_guard"]["state"])'
