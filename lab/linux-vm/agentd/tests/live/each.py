import base64, io, json, random, sys, tarfile, time, urllib.request
from api import call, TOKEN
for harness in sys.argv[1:]:
    a, b = random.randint(1000, 9999), random.randint(1000, 9999)
    prompt = ("Read the two integers in numbers.txt, compute their product with a shell command, and write only the "
              "product to a new file named product.txt. Then reply DONE.")
    s, r = call("POST", "/v1/jobs", {"harness": harness, "prompt": prompt, "timeout": 600,
                                     "files": {"numbers.txt": base64.b64encode(f"{a} {b}\n".encode()).decode()}})
    job = r["id"]
    while True:
        s, j = call("GET", f"/v1/jobs/{job}")
        if j["state"] not in ("queued", "running"): break
        time.sleep(3)
    req = urllib.request.Request(f"http://127.0.0.1:8765/v1/jobs/{job}/files", headers={"Authorization": "Bearer " + TOKEN})
    with tarfile.open(fileobj=io.BytesIO(urllib.request.urlopen(req, timeout=120).read())) as tar:
        m = tar.extractfile("./product.txt") if "./product.txt" in tar.getnames() else None
        got = m.read().decode().strip() if m else None
    ok = got == str(a * b) and j["exit"] == 0 and not j["timed_out"] and j["state"] == "exited"
    print(json.dumps({"harness": harness, **{k: j.get(k) for k in ("state", "exit", "timed_out", "seconds", "stray_processes_killed")},
                      "expected": a * b, "got": got, "result": "PASS" if ok else "FAIL"}), flush=True)
    if not ok: print(j["log_tail"][-600:])
