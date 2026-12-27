"""What update_test.py and restore_test.py share: one emulator, the host app on it, and the workstation as a paired phone.

Everything here runs on an EMULATOR only (the tablet holds the owner's sign-ins and is never reinstalled, reset or backed up by these
scripts): `Lab.require_emulator()` is the first call of both. Nothing signs in to a provider and nothing spends quota: the only jobs are
`test-shell` jobs of the job server's test mode, the only sign-ins are fake files named FAKE-... that the script plants itself, and the
only tokens (the job token, the phone key) are used and compared in memory, never printed or written to a results file.

The pure parts (parsers, the state comparison) have workstation tests in lab/android-auth-lab/tests/test_emulator_lab.py.
"""
import hashlib
import json
import pathlib
import re
import secrets
import subprocess
import sys
import time
import xml.etree.ElementTree as ElementTree

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "client"))
import always_on_test as aot  # noqa: E402
import phone_client_test as pct  # noqa: E402
import phonelink  # noqa: E402

PACKAGE = aot.PACKAGE
ACTIVITY = f"{PACKAGE}/.AuthLabActivity"
FLAGS = aot.ACTIVITY_FLAGS
SDK_TOOLS = pathlib.Path.home() / "Android/Sdk/build-tools/36.0.0"
# Where the app keeps what a user would miss (run-as paths; the last two roots are device-protected storage, where Always on, the
# vault switch and the Linux mode watch keep their settings). Read once per snapshot, hashed on the device.
STATE_ROOTS = ("files/jobserver", "files/sessions", "files/harness", "files/vault", "files/vault-wiring-test", "no_backup", "shared_prefs",
               "databases", f"/data/user_de/0/{PACKAGE}/shared_prefs", f"/data/user_de/0/{PACKAGE}/files")
# Files the app rewrites by itself on every start: a different hash there is not a loss. Everything else must be byte-identical after an update.
# alwayson.xml counts boots and exits as well as holding the switch: its `enabled` value is checked on its own.
VOLATILE = (re.compile(r"^files/sessions/startup-sweep\.json$"), re.compile(r".*/alwayson-events\.jsonl$"), re.compile(r"^files/sessions/latest$"),
            re.compile(r".*/shared_prefs/alwayson\.xml$"))
# The credential paths of two harnesses (Vault.CREDENTIALS), where the scripts plant FAKE sign-ins for the vault to seal.
FAKE_SIGN_INS = {"codex": "files/harness/codex/home/.codex/auth.json", "claude": "files/harness/claude/home/.claude/.credentials.json"}


# ---- parsers (pure) ------------------------------------------------------------------------------------------------------------------

def parse_badging(text):
    """{package, version_code, version_name} from `aapt2 dump badging`, or None."""
    found = re.search(r"package: name='([^']+)' versionCode='(\d+)' versionName='([^']*)'", text)
    return {"package": found.group(1), "version_code": int(found.group(2)), "version_name": found.group(3)} if found else None


def parse_signer(text):
    """The SHA-256 of the first signer's certificate from `apksigner verify --print-certs`, or None."""
    found = re.search(r"Signer #1 certificate SHA-256 digest: ([0-9a-f]{64})", text)
    return found.group(1) if found else None


def parse_install_failure(text):
    """(code, message) of `adb install`'s failure, e.g. ('INSTALL_FAILED_VERSION_DOWNGRADE', 'Downgrade detected: ...'); None if it succeeded."""
    found = re.search(r"Failure \[([A-Z_]+)(?:: ([^\]]*))?\]", text)
    if found:
        return found.group(1), (found.group(2) or "").strip()
    return None if "Success" in text else ("UNKNOWN", text.strip()[-200:])


def parse_package_dump(text):
    """The installed package's {version_code, version_name, first_install, last_update, flags (a set)} from `dumpsys package <pkg>`."""
    def one(pattern):
        found = re.search(pattern, text, re.M)
        return found.group(1) if found else None
    code = one(r"^\s*versionCode=(\d+)")
    flags = one(r"^\s*flags=\[ ([^\]]*)\]")
    return {"version_code": int(code) if code else None, "version_name": one(r"^\s*versionName=(\S+)"),
            "first_install": one(r"^\s*firstInstallTime=(.+)$"), "last_update": one(r"^\s*lastUpdateTime=(.+)$"),
            "flags": set(flags.split()) if flags else set()}


def parse_manifest_backup(text):
    """{allowBackup, fullBackupContent} as the strings `aapt2 dump xmltree --file AndroidManifest.xml` prints for them (None if absent)."""
    found = {}
    for name in ("allowBackup", "fullBackupContent", "dataExtractionRules"):
        match = re.search(rf"android:{name}\(0x[0-9a-f]+\)=(\S+)", text)
        found[name] = match.group(1) if match else None
    return found


def parse_prefs(xml):
    """{name: value} of a SharedPreferences file (strings, ints, longs, booleans); {} if it is not one."""
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError:
        return {}
    values = {}
    for node in root:
        name = node.get("name")
        if node.tag == "string":
            values[name] = node.text or ""
        elif node.tag == "boolean":
            values[name] = node.get("value") == "true"
        elif node.tag in ("int", "long"):
            values[name] = int(node.get("value"))
    return values


def parse_hash_list(text):
    """{path: sha256} from `sha256sum` output ('<hash>  <path>' lines)."""
    return {match.group(2): match.group(1) for match in re.finditer(r"^([0-9a-f]{64})  (.+)$", text, re.M)}


def diff_state(before, after, volatile=VOLATILE):
    """(missing, changed, added) path lists between two {path: sha256} snapshots; a changed file the app rewrites by itself (VOLATILE)
    is not listed. A missing file is always a loss."""
    def quiet(path):
        return any(pattern.match(path) for pattern in volatile)
    missing = sorted(path for path in before if path not in after)
    changed = sorted(path for path in before if path in after and before[path] != after[path] and not quiet(path))
    added = sorted(path for path in after if path not in before)
    return missing, changed, added


def parse_backupnow(text):
    """({package: result text}, overall result text) from `bmgr backupnow <pkg>`: the last 'with result:' line of each package."""
    results = {}
    for match in re.finditer(r"^Package (\S+) with result: (.+)$", text, re.M):
        results[match.group(1)] = match.group(2).strip()
    overall = re.search(r"^Backup finished with result: (.+)$", text, re.M)
    return results, overall.group(1).strip() if overall else None


def parse_ever_backed_up(text):
    """{package: size in bytes} of the 'Ever backed up' list of `dumpsys backup`."""
    block = re.search(r"^Ever backed up: \d+\n((?:[ \t]+\S+ \(Size: \d+ bytes\)\n?)*)", text, re.M)
    return {m.group(1): int(m.group(2)) for m in re.finditer(r"(\S+) \(Size: (\d+) bytes\)", block.group(1))} if block else {}


def parse_full_backup_queue(text):
    """The packages in `dumpsys backup`'s 'Full backup queue' (every package Android considers eligible for a full-data backup)."""
    block = re.search(r"^Full backup queue:\d+\n((?:[ \t]+\d+ : \S+\n?)*)", text, re.M)
    return {match.group(1) for match in re.finditer(r"\d+ : (\S+)", block.group(1))} if block else set()


def parse_sets(text):
    """[(token, description)] from `bmgr list sets` ('<token> : <description>' lines, the token as printed)."""
    return [(m.group(1), m.group(2).strip()) for m in re.finditer(r"^\s*(\S+)\s*:\s*(.+)$", text, re.M)]


def parse_transports(text):
    """(current, [all]) from `bmgr list transports` ('*' marks the current one)."""
    names, current = [], None
    for line in text.splitlines():
        found = re.match(r"^\s*(\*)?\s*([\w.]+/[\w.$]+)\s*$", line)
        if found:
            names.append(found.group(2))
            if found.group(1):
                current = found.group(2)
    return current, names


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---- the emulator --------------------------------------------------------------------------------------------------------------------

class InspectionError(RuntimeError):
    """The device could not be inspected (adb, run-as or the shell failed). Never read as 'nothing there': the run ends as an ERROR row."""


class Lab(aot.Device):
    """The emulator and the host app on it (always_on_test.Device plus what these two scripts need)."""

    def __init__(self, serial, port=28766):
        super().__init__(serial, PACKAGE, port)
        self.forwards = []

    def require_emulator(self):
        if not self.is_emulator():
            raise SystemExit(f"{self.serial} is not an emulator: these scripts reinstall the app and clear its data, which the tablet's sign-ins must never see")

    # shell and files
    def run_as(self, command, timeout=60, package=PACKAGE):
        """(exit code, output) of `sh -c <command>` as the app's own user (the app is debuggable). `adb exec-out` quotes the arguments but
        always exits 0, so the command's own status is read from a marker it prints last; its standard error is part of the output."""
        code, out = self.adb("exec-out", "run-as", package, "sh", "-c", f"( {command} ); echo __rc=$?", timeout=timeout)
        found = re.search(r"__rc=(\d+)\s*$", out)
        if code != 0 or not found:
            return -1, out
        return int(found.group(1)), out[:found.start()]

    def private(self, path, package=PACKAGE):
        """The text of a file in the app's private storage, or None when it is not there."""
        code, out = self.run_as(f"cat {path}", package=package)
        return out if code == 0 else None

    def private_exists(self, path):
        """True or False; a failed inspection (adb or the shell broke, exit status neither 0 nor 1) raises InspectionError, never 'absent'."""
        code, out = self.run_as(f"test -e {path}")
        if code not in (0, 1):
            raise InspectionError(f"could not look for {path}: exit {code} {out.strip()[:120]}")
        return code == 0

    def hashes(self, roots=STATE_ROOTS):
        """{path: sha256} of every file under the state roots (hashed on the device; no file is read here, so no secret is)."""
        script = " ".join(f"if [ -e {root} ]; then find {root} -type f -exec sha256sum {{}} \\; || exit 1; fi;" for root in roots)
        code, out = self.run_as(script, timeout=180)
        found = parse_hash_list(out)
        stray = [line for line in out.splitlines() if line.strip() and not re.match(r"^[0-9a-f]{64}  .+$", line)]
        if code != 0 or stray:
            raise InspectionError(f"the state listing failed: exit {code}; unparsed output {stray[:3]}")
        return found

    def package_dump(self):
        return parse_package_dump(self.shell(f"dumpsys package {PACKAGE}", timeout=60))

    def installed(self):
        return self.shell(f"pm path {PACKAGE}").strip().startswith("package:")

    def install(self, apk, replace=False, timeout=900):
        """(ok, failure code, text) of `adb install` (streamed, as a developer does); `replace` adds -r. The failure line goes to adb's
        standard error, so both streams are read."""
        command = ["adb", "-s", self.serial, "install"] + (["-r"] if replace else []) + [str(apk)]
        try:
            done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", timeout=timeout,
                                  stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return False, "TIMEOUT", f"adb install did not finish in {timeout} s"
        failure = parse_install_failure(done.stdout)
        return failure is None and done.returncode == 0, failure[0] if failure else None, done.stdout.strip()[-300:]

    def uninstall(self, package=PACKAGE):
        return "Success" in self.adb("uninstall", package, timeout=300)[1]

    # app commands
    def lab_command(self, extras, wait=30, match=None):
        """Starts AuthLabActivity with --es extras; with `match` waits for the PhoneAgent log line that holds it and returns its JSON."""
        self.adb("logcat", "-c", timeout=15)
        command = f"am start -f {FLAGS} -n {ACTIVITY}" + "".join(f" --es {key} {value}" for key, value in extras)
        self.shell(command)
        if match is None:
            return None
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            self.sleep(1)
            for line in reversed(self.adb("logcat", "-d", "-s", "PhoneAgent:I", timeout=20)[1].splitlines()):
                if match in line and "{" in line:
                    try:
                        return json.loads(line[line.index("{"):])
                    except ValueError:
                        continue
        return None

    def always_on(self, on):
        """Switches Always on (the notification permission is granted first: an emulator has no one to tap the dialog)."""
        self.shell(f"pm grant {PACKAGE} android.permission.POST_NOTIFICATIONS")
        return self.lab_command([("action", "alwayson"), ("state", "on" if on else "off")], wait=20, match='"always_on"')

    def listener_status(self, wait=40):
        """The phonelink status answer ({listener_port, phones, device_pin prefix, ...}) or None. Starts the job server if it is not up."""
        return self.lab_command([("action", "phonelink"), ("phonelink", "status")], wait=wait, match='"listener_port"')

    def test_mode(self, on=True):
        self.lab_command([("action", "jobserver"), ("test_mode", "1" if on else "0")])
        self.sleep(4)

    def vault(self, value, wait=40):
        """action=vault: the answer as files/sessions/vault-switch.json holds it (a dict; {"error": ...} on a failure). The answer file is
        removed first, so any complete answer that appears is this command's: its own time_utc has one-second resolution, so comparing the
        text with the old one could take an old answer for a new one."""
        self.run_as("rm -f files/sessions/vault-switch.json")
        self.shell(f"am start -f {FLAGS} -n {ACTIVITY} --es action vault --es vault {value}")
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            self.sleep(1)
            text = self.private("files/sessions/vault-switch.json")
            if text:
                try:
                    return json.loads(text)
                except ValueError:
                    continue
        return {"error": f"no answer from action=vault within {wait} s"}

    def plant_fake_sign_ins(self):
        """Writes a FAKE sign-in file for two harnesses (plain, mode 600) and returns {harness: sha256 of the planted text}. The text
        is random and starts with FAKE-: it is not a credential of any account."""
        planted = {}
        for harness, path in FAKE_SIGN_INS.items():
            text = f"FAKE-{harness}-{secrets.token_hex(12)}"
            directory = path.rsplit("/", 1)[0]
            code, out = self.run_as(f"mkdir -p {directory} && printf %s '{text}' > {path} && chmod 600 {path}")
            if code != 0:
                raise RuntimeError(f"cannot plant the fake {harness} sign-in: {out.strip()[:200]}")
            planted[harness] = sha256_text(text)
        return planted

    def fake_sign_in_hashes(self):
        """{harness: sha256 of the plain file} for the fake sign-ins that exist in plain now (a sealed one is not there)."""
        out = {}
        for harness, path in FAKE_SIGN_INS.items():
            if not self.private_exists(path):
                continue
            code, text = self.run_as(f"sha256sum {path}")
            found = re.match(r"([0-9a-f]{64})  ", text) if code == 0 else None
            if not found:
                raise InspectionError(f"could not hash {path}: exit {code} {text.strip()[:120]}")
            out[harness] = found.group(1)
        return out

    # the workstation as a phone
    def forward_port(self, host_port, device_port):
        self.adb("forward", f"tcp:{host_port}", f"tcp:{device_port}", timeout=15)
        self.forwards.append(host_port)

    def drop_forwards(self):
        for host_port in self.forwards:
            self.adb("forward", "--remove", f"tcp:{host_port}", timeout=15)
        self.forwards = []

    def first_run(self, wait=25):
        """Drives FirstRunActivity as a user would: 'My agent device', Continue, Skip (or Continue) the lock, up to the pairing screen.
        Returns the shared preferences it left (role, step). Raises pct.Check with the screen's texts if a screen is not as expected."""
        words = pct.load_all_wording()
        dev = pct.Device(self.serial)
        run = pct.Run(dev, words, wait)
        dev.launch("FirstRunActivity")
        run.expect(words["ROLE_TITLE"])
        run.tap(words["ROLE_DEVICE"])
        run.expect(words["ALWAYS_ON"])
        pct.pass_always_on(run)  # step 1 is two screens (the intro, then the switch, left alone): Always on is set by `always_on`, as a lab command
        run.expect(words["SCREEN_LOCK"])
        run.tap(words["CONTINUE"] if run.seen(words["CONTINUE"], scroll=False) else words["LOCK_DECLINE"])
        run.tap(words["APP_DONE"])
        run.expect(words["HOST_PAIR_TITLE"])
        run.expect(words["PAIR_ON_DEVICE"])
        return parse_prefs(self.private("shared_prefs/phone_client.xml") or "")

    def open_offer(self):
        """Opens a pairing offer by the lab command and returns (parsed offer, pairing port); the text is read from the app's private
        file, removed again, and never printed."""
        self.run_as("rm -f files/phonelink/offer.txt")
        answer = self.lab_command([("action", "phonelink"), ("phonelink", "offer")], wait=40, match='"offer_file"')
        if not answer:
            raise RuntimeError("the app did not open an offer")
        text = (self.private("files/phonelink/offer.txt") or "").strip()
        self.run_as("rm -f files/phonelink/offer.txt")
        return phonelink.parse_offer(text), answer["pairing_port"]

    def pair(self, phone, name, listener_port, host_listener, host_pairing, opened=None):
        """Pairs the workstation `phone` (a phonelink.Phone) with the app through two adb forwards; returns the pairing record. `opened` is
        an (offer, pairing port) from open_offer() when the caller already has one."""
        offer, pairing_port = opened or self.open_offer()
        self.forward_port(host_listener, listener_port)
        self.forward_port(host_pairing, pairing_port)
        return phonelink.pair(phone, offer, name, host="127.0.0.1", port=host_listener, pairing_port=host_pairing)

    # the job server, through the paired phone
    @staticmethod
    def call(phone, pairing, method, path, body=None, key=None, read_timeout=30):
        """(status, parsed JSON or None) of one request through the listener as this paired phone; phonelink.NotPaired on a 403."""
        headers = {"Content-Type": "application/json"} if body is not None else {}
        if key:
            headers["Idempotency-Key"] = key
        payload = json.dumps(body).encode() if body is not None else None
        status, _, data = phonelink.request(phone, pairing, method, path, payload, headers, read_timeout=read_timeout)
        try:
            return status, json.loads(data) if data else None
        except ValueError:
            return status, None

    def run_test_job(self, phone, pairing, script, key=None, limit=120):
        """Submits one test-shell job through the listener (Idempotency-Key as the phone sends it) and waits for its final record.
        Returns (job id, the final record). The server must be in test mode."""
        key = key or secrets.token_urlsafe(16)
        status, answer = self.call(phone, pairing, "POST", "/v1/jobs", {"harness": "test-shell", "prompt": script, "timeout": 60}, key=key)
        if status != 201 or not answer or "id" not in answer:
            raise RuntimeError(f"the job was not accepted: HTTP {status} {answer}")
        return answer["id"], self.wait_job(phone, pairing, answer["id"], limit), key

    def wait_job(self, phone, pairing, job_id, limit=120):
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            status, job = self.call(phone, pairing, "GET", f"/v1/jobs/{job_id}")
            if status == 200 and job and job.get("state") not in ("queued", "running"):
                return job
            self.sleep(2)
        raise TimeoutError(f"job {job_id} not final after {limit} s")


def aapt2(*args):
    done = subprocess.run([str(SDK_TOOLS / "aapt2"), *args], capture_output=True, text=True)
    return done.stdout


def apk_identity(apk):
    """{package, version_code, version_name, signer} of an APK file, read with aapt2 and apksigner (no device)."""
    badge = parse_badging(aapt2("dump", "badging", str(apk)))
    signer = parse_signer(subprocess.run([str(SDK_TOOLS / "apksigner"), "verify", "--print-certs", str(apk)], capture_output=True, text=True).stdout)
    return None if badge is None else {**badge, "signer": signer}


def apk_backup_flags(apk):
    """The manifest's backup attributes as built into the APK (aapt2 dump xmltree)."""
    return parse_manifest_backup(aapt2("dump", "xmltree", "--file", "AndroidManifest.xml", str(apk)))


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


class Report:
    """Rows of a results file (JSON lines, a new file name every run; the run appends) and the same lines on the screen. Results: PASS and
    FAIL (a rule held or not), INFO (observed, no rule), UNSUPPORTED (this emulator image cannot do the step), INCONCLUSIVE (a precondition
    did not hold, so the run says nothing about the rule), ERROR (the script failed)."""

    def __init__(self, path):
        self.path = pathlib.Path(path)
        if self.path.exists():
            raise SystemExit(f"{path} exists: this test appends, so use a new file name")
        self.rows = []

    def add(self, check, result, detail=None, **extra):
        row = {"check": check, "result": result, "detail": detail, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **extra}
        self.rows.append(row)
        with self.path.open("a") as out:
            out.write(json.dumps(row) + "\n")
        print(f"{result:12} {check}" + (f": {detail}" if detail else ""), flush=True)
        return result == "PASS"

    def passed(self, check, ok, detail=None, **extra):
        return self.add(check, "PASS" if ok else "FAIL", detail, **extra)

    def summary_text(self):
        """'N PASS (M of them simulated), K FAIL' for the rows so far, naming the failures."""
        passed = [row for row in self.rows if row["result"] == "PASS"]
        simulated = sum(1 for row in passed if row.get("simulated"))
        text = f"{len(passed)} PASS" + (f" ({simulated} of them simulated, not the real thing)" if simulated else "") + f", {len(self.failed())} FAIL"
        return text + (f": {self.failed()}" if self.failed() else "")

    def failed(self):
        return [row["check"] for row in self.rows if row["result"] in ("FAIL", "ERROR")]

    def exit_code(self):
        if self.failed():
            return 1
        return 3 if any(row["result"] in ("INCONCLUSIVE", "UNSUPPORTED") for row in self.rows) else 0
