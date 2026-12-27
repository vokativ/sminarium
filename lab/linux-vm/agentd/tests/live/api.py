#!/usr/bin/env python3
"""api.py METHOD PATH [JSON] -> prints status and body (token read from file, never printed)."""
import json, os, sys, urllib.request, urllib.error
# Secrets live outside the repo: the VM SSH key, known_hosts and agentd token (see docs/TESTING.md).
VM_DIR = os.environ.get("PHONE_AGENT_VM_DIR", os.path.expanduser("~/.config/phone-based-agent/vm"))
TOKEN = open(os.path.join(VM_DIR, "agentd-token")).read().strip()
def call(method, path, body=None, raw=False, timeout=120):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request("http://127.0.0.1:8765" + path, data=data, method=method,
                                 headers={"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            payload = r.read()
            return r.status, payload if raw else json.loads(payload)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")
if __name__ == "__main__":
    status, out = call(sys.argv[1], sys.argv[2], json.loads(sys.argv[3]) if len(sys.argv) > 3 else None)
    print(status, json.dumps(out, indent=1))
