import base64, io, json, random, tarfile, time, urllib.request
from api import call, TOKEN
a, b = random.randint(100000, 999999), random.randint(1000, 9999)
expected = f"value-{a * b}"
page = f"""<!doctype html><html><body><p id="out">loading</p><script>
document.getElementById('out').textContent = 'value-' + ({a} * {b});</script></body></html>"""
prompt = ("Open the file page.html in the current directory in a browser that runs JavaScript, read the text that the page "
          "shows in the element with id out after its script has run, and write exactly that text to a file named answer.txt. "
          "The raw HTML does not contain the answer; it is computed by JavaScript. Then reply with DONE.")
s, r = call("POST", "/v1/jobs", {"harness": "claude", "prompt": prompt, "timeout": 600, "files": {"page.html": base64.b64encode(page.encode()).decode()}})
print("submit", s, r); job = r["id"]; t = time.time()
while True:
    s, j = call("GET", f"/v1/jobs/{job}")
    if j["state"] not in ("queued", "running"): break
    time.sleep(3)
print(json.dumps({k: j.get(k) for k in ("state", "exit", "timed_out", "seconds", "stray_processes_killed", "error")}))
print("log tail:", j["log_tail"][-800:])
req = urllib.request.Request(f"http://127.0.0.1:8765/v1/jobs/{job}/files", headers={"Authorization": "Bearer " + TOKEN})
data = urllib.request.urlopen(req, timeout=120).read()
with tarfile.open(fileobj=io.BytesIO(data)) as tar:
    names = tar.getnames(); member = tar.extractfile("./answer.txt") if "./answer.txt" in names else None
    got = member.read().decode().strip() if member else None
print("files:", names); print("expected", expected, "got", got, "PASS" if got == expected and j["exit"] == 0 and not j["timed_out"] else "FAIL")
