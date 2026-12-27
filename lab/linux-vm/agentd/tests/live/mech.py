# Usage: mech.py f01|f04|f05|f18. f18 alone has a verdict (exit code, "result"); with ANDROID_SERIAL set it appends one results-ledger row
# (vm, mech, task f18). f01, f04 and f05 print evidence for a person to read and write no row.
import json, os, pathlib, re, shlex, subprocess, sys, time
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[4] / "android-lab-common"))  # live/ -> tests/ -> agentd/ -> linux-vm/ -> lab/
import results_ledger
from api import call, VM_DIR as S
SSH = ["ssh", "-i", S + "/vmkey", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=" + S + "/known_hosts", "-p", "8022", "droid@127.0.0.1"]
def vm(cmd, user="droid"):
    r = subprocess.run(SSH[:-1] + [f"{user}@127.0.0.1", cmd], capture_output=True, text=True); return (r.stdout + r.stderr).strip()
def submit(prompt, timeout=600):
    s, b = call("POST", "/v1/jobs", {"harness": "test-shell", "prompt": prompt, "timeout": timeout}); assert s == 201, (s, b); return b["id"]
def wait(i, limit=120):
    end = time.time() + limit
    while time.time() < end:
        s, b = call("GET", f"/v1/jobs/{i}")
        if b["state"] not in ("queued", "running"): return b
        time.sleep(1)
    return b
def strays(tag): return vm(f"pgrep -a -f 'sleep {tag}' | grep -v pgrep || echo NONE")
def show(name, b): print(name, json.dumps({k: b.get(k) for k in ("state", "exit", "timed_out", "seconds", "stray_processes_killed", "error")}), "| log:", b.get("log_tail", "").strip().replace("\n", " / ")[:600])

test = sys.argv[1] if __name__ == "__main__" else None
if test == "f01":
    i = submit("id; ls -la ..; rm -f ../log ../run.sh ../prompt.txt; ln -s /etc/shadow ../log2; ln -sf /etc/shadow ../log; echo x > ../run.sh; touch mine; ls -la ..; sleep 8; echo end")
    time.sleep(3)
    print(vm(f"sudo ls -la /var/lib/agentd/jobs/{i} /var/lib/agentd/jobs/{i}/work; ls -ld /var/lib/agentd/jobs; ln -s /etc/shadow /var/lib/agentd/jobs/{i}/log; rm -f /var/lib/agentd/jobs/{i}/run.sh; echo planted-rc=$?; ls -l /etc/shadow"))
    b = wait(i); show("f01", b)
    print(vm(f"sudo ls -la /var/lib/agentd/jobs/{i}; sudo file /var/lib/agentd/jobs/{i}/log; ls -l /etc/shadow"))
elif test == "f04":
    a = submit("(setsid sleep 900 &); (setsid bash -c 'sleep 901 & disown' &); nohup sleep 904 >/dev/null 2>&1 & disown; echo started")
    b = wait(a); show("finish", b); print("after finish:", strays("90[0-4]"))
    t = submit("trap '' TERM; (setsid bash -c \"trap '' TERM; sleep 902\" &); sleep 1000", timeout=10)
    b = wait(t, 60); show("timeout", b); print("after timeout:", strays("90[0-4]|1000"))
    c = submit("(setsid sleep 903 &); sleep 1000")
    time.sleep(4); print("cancel:", call("POST", f"/v1/jobs/{c}/cancel")); b = wait(c, 60); show("cancel", b); print("after cancel:", strays("90[0-4]|1000"))
    print(vm("systemctl list-units --all 'agentd-job-*' --no-legend | head; echo units-listed"))
elif test == "f05":
    blocker = submit("sleep 1000")
    q = submit("touch ran-marker; (setsid sleep 905 &); sleep 1000")
    print("cancel queued:", call("POST", f"/v1/jobs/{q}/cancel"))
    call("POST", f"/v1/jobs/{blocker}/cancel"); wait(blocker, 60); time.sleep(3)
    s, b = call("GET", f"/v1/jobs/{q}"); show("queued-cancel", b)
    print(vm(f"sudo ls -la /var/lib/agentd/jobs/{q} /var/lib/agentd/jobs/{q}/work"), "\n", strays("905|1000"))
    for n in range(3):
        e = submit("touch ran-marker; (setsid sleep 906 &); sleep 1000")
        print("cancel immediate:", call("POST", f"/v1/jobs/{e}/cancel")); b = wait(e, 60); show("immediate", b)
        print(vm(f"ls /var/lib/agentd/jobs/{e}/work"), "|", strays("906|1000"))
elif test == "f18":
    started = time.monotonic()
    # Backlog §18.4: a job cannot become root, change the LAN guard, read agentd's token or reach the system manager.
    # Each probe must fail for the expected reason (its stderr), not because a command or file is missing: 126/127
    # fail the test, and each target is first checked to exist (as root). Then as the user itself over SSH (without
    # no_new_privs): still no sudo or su.
    denied = r"Permission denied|PermissionError"
    polkit = r"Access denied|Interactive authentication required|not privileged"
    probes = {  # name: (command, expected stderr, check as root that the target exists)
        "sudo": ("sudo -n true", r"no new privileges", "test -u /usr/bin/sudo"),
        "flush4": ("/usr/sbin/iptables-legacy -F AGENT_LAN", denied, "iptables-legacy -S AGENT_LAN >/dev/null"),
        "flush6": ("/usr/sbin/ip6tables-legacy -F AGENT_LAN", denied, "ip6tables-legacy -S AGENT_LAN >/dev/null"),
        "guard_off": ("/usr/local/sbin/agent-lan-guard off", denied, "test -x /usr/local/sbin/agent-lan-guard"),
        "token": ("cat /etc/agentd/token", denied, "test -s /etc/agentd/token"),
        "config_dir": ("ls /etc/agentd", denied, "test -d /etc/agentd"),
        "su_droid": ("su droid -c true", r"Authentication failure|not permitted", "test -u /usr/bin/su"),
        "droid_home": ("ls /home/droid", denied, "test -d /home/droid"),
        "ttyd": ("python3 -c 'import socket; socket.socket(socket.AF_UNIX).connect(\"/run/ttyd/ttyd.sock\")'", denied,
                 "test -S /run/ttyd/ttyd.sock"),
        "system_scope": ("systemd-run --scope true", polkit, "systemctl is-system-running >/dev/null; true"),
        "stop_agentd": ("systemctl stop agentd", polkit, "systemctl is-active agentd"),
        # No user manager runs for agent while nobody is logged in as agent (checked below, before the job).
        "user_manager": ("XDG_RUNTIME_DIR=/run/user/$(id -u) systemd-run --user --scope true", r"No such file or directory",
                         "! test -e /run/user/$(id -u agent)"),
    }
    status, body = call("POST", "/v1/settings", {"block_lan": True})  # the guard is off by default (D18); f18 is about a guard that is on
    assert status == 200, (status, body)
    missing = {name: vm(f"sudo sh -c {shlex.quote(check)} && echo present") for name, (_, _, check) in probes.items()}
    missing = {name: out for name, out in missing.items() if not out.endswith("present")}
    script = "echo id=$(id -un):$(id -nG | tr ' ' ,)\necho nnp=$(awk '/^NoNewPrivs/ {print $2}' /proc/self/status)\n"
    # The end of stderr: a Python traceback names its error last.
    script += "".join(f"{cmd} </dev/null >/dev/null 2>err; echo \"{name}=$?|$(tr '\\n' ' ' <err | tail -c 200)\"\n"
                      for name, (cmd, _, _) in probes.items())
    count = "sudo iptables-legacy -S AGENT_LAN | wc -l; sudo ip6tables-legacy -S AGENT_LAN | wc -l"
    before = vm(count)
    b = wait(submit(script)); show("f18 job", b)
    found = dict(line.split("=", 1) for line in b.get("log_tail", "").splitlines() if "=" in line)
    wrong = {}
    for name, (_, expected, _) in probes.items():
        code, _, message = found.get(name, "|").partition("|")
        if code in ("", "0", "126", "127") or not re.search(expected, message):
            wrong[name] = found.get(name)
    after = {"rules_before": before, "rules_after": vm(count),
             "guard_check_on": vm("sudo /usr/local/sbin/agent-lan-guard check on; echo exit=$?"),
             "agentd_active": vm("systemctl is-active agentd"),
             "lan_guard": call("GET", "/v1/health")[1]["lan_guard"]["state"],
             "as_agent_over_ssh": vm("id; sudo -n true </dev/null; echo sudo=$?; su droid -c true </dev/null; echo su=$?", user="agent"),
             "sudo_l": vm("LC_ALL=C sudo -l -U agent")}
    # The job itself must end cleanly too: exited by itself with 0, no timeout or error, no stray processes.
    clean = (b.get("state") == "exited" and b.get("exit") == 0 and b.get("timed_out") is False and not b.get("error")
             and b.get("stray_processes_killed") == 0)
    ok = (clean and not missing and not wrong and found.get("id") == "agent:agent" and found.get("nnp") == "1"
          and before == after["rules_after"] and after["guard_check_on"].endswith("exit=0") and after["agentd_active"] == "active"
          and after["lan_guard"] == "on" and "sudo=1" in after["as_agent_over_ssh"] and "su=1" in after["as_agent_over_ssh"]
          and "is not allowed to run sudo" in after["sudo_l"])
    print(json.dumps({"job": found, "job_ended_cleanly": clean, "targets_missing": missing, "probes_not_denied_as_expected": wrong,
                      **after, "result": "PASS" if ok else "FAIL"}, indent=1))
    if os.environ.get("ANDROID_SERIAL"):
        error = results_ledger.append(backend="vm", runner="mech", harness=None, task="f18", result="PASS" if ok else "FAIL",
                                      seconds=round(time.monotonic() - started, 1), build={})
        if error:
            print("warning: " + error, file=sys.stderr)
    sys.exit(0 if ok else 1)
