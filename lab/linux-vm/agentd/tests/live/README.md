# Live tests for agentd (in the Linux VM)

Run on the workstation, against the VM on the tablet, always under `scripts/tablet` (which holds the device lock). They need `adb forward tcp:8765 tcp:8765` (and `tcp:8022 tcp:8022` for SSH) and the secrets in `$PHONE_AGENT_VM_DIR` (default `~/.config/phone-based-agent/vm`: `vmkey`, `known_hosts`, `agentd-token`; never print the token).

| Script | What it checks | Quota |
|---|---|---|
| `api.py METHOD PATH [JSON]` | One API call; also the helper the others import | none |
| `each.py codex claude agy pi omp vibe` | One small real job per harness through agentd (product of two numbers, checked from `/files`) | one short task each |
| `e2e.py` | Claude job that should use the shared browser (note: does not prove browser use) | one task |
| `mech.py f01\|f04\|f05` | Job directory ownership, stray processes on exit/timeout/cancel, cancel of queued jobs. **Needs test mode** | none |
| `mech.py f18` | Backlog §18.4: a job (as `agent`, no_new_privs) fails `sudo -n true`, flushing `AGENT_LAN`, `agent-lan-guard off`, reading `/etc/agentd/token`, `su droid`, `droid`'s home, the Terminal's ttyd socket, the system manager (`systemd-run --scope`, `systemctl stop agentd`) and a user manager. Each probe must fail for its expected reason (stderr), never with 126/127, and each target is checked to exist first. The job must end cleanly; the guard's rules are unchanged afterwards; over SSH as `agent` (without no_new_privs) `sudo` and `su` still fail. It first turns the LAN guard on (off is the default) and leaves it on. **Needs test mode** and the lab key in `agent`'s `authorized_keys` | none |
| `preexisting.sh <label> [keep-off]` | LAN guard cuts a connection opened before it went on (listener on the Android host). Toggles the guard; ends with it on | none |

Test mode (adds the `test-shell` harness) is a runtime drop-in. Switch it on, run `mech.py`, then remove it in a separate command and check that `test-shell` is refused (400):

```sh
ssh … 'sudo mkdir -p /run/systemd/system/agentd.service.d && printf "[Service]\nEnvironment=AGENTD_TEST_MODE=1\n" | sudo tee /run/systemd/system/agentd.service.d/test.conf && sudo systemctl daemon-reload && sudo systemctl restart agentd'
ssh … 'sudo rm /run/systemd/system/agentd.service.d/test.conf && sudo rmdir /run/systemd/system/agentd.service.d && sudo systemctl daemon-reload && sudo systemctl restart agentd'
```

Workstation unit tests (no device): `python3 -m unittest discover -s lab/linux-vm/agentd/tests`.
