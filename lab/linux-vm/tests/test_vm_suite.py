"""Workstation tests for vm_suite.py: scope cleanup outcomes (O3) and the office verifier's region/total pairing (O4).

Run: python3 -m unittest discover -s lab/linux-vm/tests
- Cleanup: fakes for SSH failures; the real cleanup script against a fake systemctl; and, if this machine has a systemd
  user session, real scopes run locally (a clean command, a setsid survivor, a timeout).
- Office: tiny DOCX/XLSX files built here with zipfile. If a JDK and the Android SDK's android.jar are found, the same
  files are also checked with Tasks.java's parser (lab/android-auth-lab/tests/OfficeCheck.java) and must give the same
  answers.
"""
import contextlib
import io
import json
import os
import pathlib
import random
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import uuid
import zipfile
from unittest import mock
from xml.sax.saxutils import escape

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
import vm_suite  # noqa: E402
run_suite = vm_suite.run_suite


def setUpModule():
    """Tests that run main() in-process write no rows to the real ledger; the ones that look at the ledger point it at a temporary file."""
    patcher = mock.patch.dict(os.environ, {"PBA_LEDGER": "off"})
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


TOTALS = {"Central": 4321, "East": 1234, "North": 9876, "South": 5555, "West": 2468}
REGIONS = sorted(TOTALS)
ROTATED = dict(zip(REGIONS, [TOTALS[r] for r in REGIONS[1:] + REGIONS[:1]]))


# ---- Office files -------------------------------------------------------------------------------------------------

def docx_cell(value):
    """A python-docx-like cell. A list is split into several runs; a tuple into several paragraphs."""
    if isinstance(value, tuple):
        return "<w:tc>" + "".join(f"<w:p><w:r><w:t>{escape(str(v))}</w:t></w:r></w:p>" for v in value) + "</w:tc>"
    parts = value if isinstance(value, list) else [value]
    runs = "".join(f'<w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">{escape(str(p))}</w:t></w:r>' for p in parts)
    return f'<w:tc><w:tcPr><w:tcW w:w="4320" w:type="dxa"/></w:tcPr><w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="720"/></w:tabs></w:pPr>{runs}</w:p></w:tc>'


def make_docx(path, rows, heading="Sales report"):
    body = f'<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>{heading}</w:t></w:r></w:p>'
    body += "<w:tbl><w:tblPr/><w:tblGrid/>" + "".join(
        '<w:tr w:rsidR="00A1"><w:trPr/>' + "".join(docx_cell(c) for c in row) + "</w:tr>" for row in rows) + "</w:tbl>"
    xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:document '
           'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + body + "<w:sectPr/></w:body></w:document>")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", xml)


def make_xlsx(path, rows, strings="shared", prefix="", numbers_as_text=False):
    """rows: lists of str (string cells) and int/float (numeric cells). strings: shared, rich (shared, split into runs,
    with a phonetic run) or inline. prefix: namespace prefix for every element ("x:"), or none."""
    p, shared, xml_rows = prefix, [], []
    for i, row in enumerate(rows, 1):
        cells = []
        for j, value in enumerate(row):
            ref = f'r="{"ABCDEF"[j]}{i}"'
            if isinstance(value, str) or numbers_as_text:
                text = escape(str(value))
                if strings == "inline":
                    cells.append(f'<{p}c {ref} t="inlineStr"><{p}is><{p}t>{text}</{p}t></{p}is></{p}c>')
                else:
                    if strings == "rich" and len(text) > 2:
                        text = f"<{p}r><{p}t>{text[:2]}</{p}t></{p}r><{p}r><{p}t>{text[2:]}</{p}t></{p}r><{p}rPh><{p}t>X</{p}t></{p}rPh>"
                    else:
                        text = f"<{p}t>{text}</{p}t>"
                    shared.append(text)
                    cells.append(f'<{p}c {ref} t="s"><{p}v>{len(shared) - 1}</{p}v></{p}c>')
            else:
                cells.append(f'<{p}c {ref} s="1"><{p}v>{value}</{p}v></{p}c>')
        xml_rows.append(f'<{p}row r="{i}" spans="1:2">' + "".join(cells) + f"</{p}row>")
    ns = f'xmlns{":" + p[:-1] if p else ""}="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    sheet = f'<?xml version="1.0" encoding="UTF-8"?>\n<{p}worksheet {ns}><{p}sheetData>' + "".join(xml_rows) + f"</{p}sheetData></{p}worksheet>"
    sst = f'<{p}sst {ns} count="{len(shared)}">' + "".join(f"<{p}si>{s}</{p}si>" for s in shared) + f"</{p}sst>"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", sheet)
        if shared:
            z.writestr("xl/sharedStrings.xml", sst)


def table(totals, header=("Region", "Total"), fmt=lambda t: t, sum_row=True):
    rows = [list(header)] if header else []
    rows += [[region, fmt(total)] for region, total in sorted(totals.items())]
    if sum_row:
        rows.append(["Total", fmt(sum(totals.values()))])
    return rows


# (name, docx rows, xlsx rows, xlsx options, expected DOCX unpaired, expected XLSX unpaired)
CASES = [
    ("plain", table(TOTALS), table(TOTALS), {}, [], []),
    ("formatted", table(TOTALS, fmt=lambda t: f"{t:,}"), table(TOTALS, fmt=float, sum_row=False), {}, [], []),
    ("decimals_currency", table(TOTALS, fmt=lambda t: f"$ {t:.2f}"), table(TOTALS), {"strings": "inline"}, [], []),
    ("split_runs", [[[r[:2], r[2:]], [str(t)[:1], str(t)[1:]]] for r, t in sorted(TOTALS.items())],
     table(TOTALS, header=None), {"strings": "rich"}, [], []),
    ("total_first_lowercase", [[t, r.lower()] for r, t in TOTALS.items()], [[t, r.upper()] for r, t in TOTALS.items()],
     {"prefix": "x:"}, [], []),
    ("paragraphs_in_one_cell", [[(r, f"{t:,}")] for r, t in TOTALS.items()], table(TOTALS), {}, [], []),
    # The finding: every name and every number is present, but paired wrongly.
    ("rotated", table(ROTATED), table(ROTATED), {}, REGIONS, REGIONS),
    ("sorted_independently", table(dict(zip(REGIONS, sorted(TOTALS.values())))), table(dict(zip(REGIONS, sorted(TOTALS.values())))), {},
     ["Central", "East", "North", "West"], ["Central", "East", "North", "West"]),
    ("one_wrong", table({**TOTALS, "East": 1235}), table({**TOTALS, "West": 2467}), {}, ["East"], ["West"]),
    ("missing_region", table({r: t for r, t in TOTALS.items() if r != "South"}), table({r: t for r, t in TOTALS.items() if r != "North"}), {},
     ["South"], ["North"]),
    # Totals as text in the sheet were refused before too (the prompt asks for numbers).
    ("xlsx_numbers_as_text", table(TOTALS), table(TOTALS), {"numbers_as_text": True}, [], REGIONS),
    # Signs count: a negative total does not pair (PR #4 review); a currency note in parentheses after it is not a sign.
    ("docx_negative_totals", [[r, {"East": f"-{t}", "West": f"({t:,})", "North": f"$ \u2212{t:.2f}"}.get(r, t)] for r, t in sorted(TOTALS.items())],
     table(TOTALS), {}, ["East", "North", "West"], []),
    ("currency_note_in_parentheses", table(TOTALS, fmt=lambda t: f"{t} (EUR)", sum_row=False), table(TOTALS), {}, [], []),
    # Review round 3: a currency code or symbol between the sign and the number keeps the sign; a plain one is positive.
    ("docx_negative_currency_labels",
     [[r, {"Central": f"USD -{t:,}", "East": f"(USD {t:,})", "North": f"({t:,} USD)", "South": f"-\u20ac{t}", "West": f"{t:.2f}-"}[r]]
      for r, t in sorted(TOTALS.items())], table(TOTALS), {}, REGIONS, []),
    ("docx_currency_labels", [[r, f"USD {t:,}" if r < "N" else f"{t:,} \u20ac"] for r, t in sorted(TOTALS.items())], table(TOTALS), {}, [], []),
    # A row naming two regions cannot pair either.
    ("two_regions_per_row", [["North South", TOTALS["North"], TOTALS["South"]], ["Central", TOTALS["Central"]],
                             ["East", TOTALS["East"]], ["West", TOTALS["West"]]], table(TOTALS), {}, ["North", "South"], []),
]


def write_case(directory, docx_rows, xlsx_rows, options, totals=TOTALS):
    directory.mkdir(parents=True, exist_ok=True)
    make_docx(directory / "report.docx", docx_rows)
    make_xlsx(directory / "summary.xlsx", xlsx_rows, **options)
    (directory / "totals.txt").write_text("".join(f"{r}={t}\n" for r, t in sorted(totals.items())))


def python_unpaired(directory, totals=TOTALS):
    document = vm_suite.zip_entry(directory / "report.docx", "word/document.xml")
    sheet = vm_suite.zip_entry(directory / "summary.xlsx", "xl/worksheets/sheet1.xml")
    strings = vm_suite.zip_entry(directory / "summary.xlsx", "xl/sharedStrings.xml")
    return vm_suite.unpaired(vm_suite.docx_rows(document), totals), vm_suite.unpaired(vm_suite.xlsx_rows(sheet, strings), totals)


class OfficePairing(unittest.TestCase):
    def test_cases(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, docx_rows, xlsx_rows, options, docx_expected, xlsx_expected in CASES:
                with self.subTest(name):
                    write_case(pathlib.Path(tmp) / name, docx_rows, xlsx_rows, options)
                    self.assertEqual(python_unpaired(pathlib.Path(tmp) / name), (docx_expected, xlsx_expected))

    def test_task_verifier(self):
        """The office task's own verify(): a correct pair of files passes, the same names and values rotated fail."""
        for seed in range(5):
            prompt, files, verify = vm_suite.make_task("office", random.Random(seed))
            totals = {}
            for line in files["sales.csv"].decode().splitlines()[1:]:
                region, amount = line.split(",")
                totals[region] = totals.get(region, 0) + int(amount)
            regions = sorted(totals)
            rotated = dict(zip(regions, [totals[r] for r in regions[1:] + regions[:1]]))
            with tempfile.TemporaryDirectory() as tmp:
                work = pathlib.Path(tmp)
                make_docx(work / "report.docx", table(totals))
                make_xlsx(work / "summary.xlsx", table(totals))
                self.assertEqual(verify(work), {"pass": True, "docx": True, "xlsx": True, "docx_unpaired": [], "xlsx_unpaired": []})
                make_docx(work / "report.docx", table(totals), heading="Sales")
                self.assertFalse(verify(work)["docx"])
                make_docx(work / "report.docx", table(rotated))
                make_xlsx(work / "summary.xlsx", table(rotated))
                verdict = verify(work)
                self.assertFalse(verdict["pass"])
                self.assertEqual((verdict["docx_unpaired"], verdict["xlsx_unpaired"]), (regions, regions))
                (work / "report.docx").unlink()
                (work / "summary.xlsx").unlink()
                self.assertEqual(verify(work)["pass"], False)


def find_java():
    homes = [os.environ.get("JAVA_HOME"), str(pathlib.Path.home() / ".local/share/mise/installs/java/temurin-17")]
    for home in filter(None, homes):
        if (pathlib.Path(home) / "bin/javac").is_file():
            return pathlib.Path(home) / "bin/javac", pathlib.Path(home) / "bin/java"
    javac, java = shutil.which("javac"), shutil.which("java")
    return (pathlib.Path(javac), pathlib.Path(java)) if javac and java else (None, None)


def find_android_jar():
    for root in (os.environ.get("ANDROID_SDK_ROOT"), os.environ.get("ANDROID_HOME"), str(pathlib.Path.home() / "Android/Sdk")):
        if root and (pathlib.Path(root) / "platforms/android-36/android.jar").is_file():
            return pathlib.Path(root) / "platforms/android-36/android.jar"
    return None


class OfficeParityWithJava(unittest.TestCase):
    def test_same_answers_as_tasks_java(self):
        javac, java = find_java()
        android_jar = find_android_jar()
        if not javac or not android_jar:
            self.skipTest("needs a JDK and the Android SDK's platforms/android-36/android.jar")
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp)
            classes = tmp / "classes"
            # The auth lab's own javac flags (build.py), plus the plain-JVM driver. Tasks.java's tamper task uses Vault, which
            # uses SessionStore and the shared lab classes, so those compile with it.
            sources = [LAB / "android-auth-lab/src/Tasks.java", LAB / "android-auth-lab/src/Vault.java",
                       LAB / "android-auth-lab/src/SignOutFiles.java", LAB / "android-auth-lab/src/Json.java",
                       LAB / "android-auth-lab/src/SessionStore.java", LAB / "android-auth-lab/src/DotenvResidue.java", *sorted((LAB / "android-lab-common/src/com/vokativ/phoneagent/lab").glob("*.java")),
                       LAB / "android-auth-lab/tests/OfficeCheck.java"]
            subprocess.run([javac, "-encoding", "UTF-8", "-source", "8", "-target", "8", "-nowarn", "-bootclasspath", android_jar,
                            "-d", classes, *sources],
                           check=True, capture_output=True)
            dirs = []
            for name, docx_rows, xlsx_rows, options, _, _ in CASES:
                write_case(tmp / "cases" / name, docx_rows, xlsx_rows, options)
                dirs.append(tmp / "cases" / name)
            out = subprocess.run([java, "-cp", f"{classes}{os.pathsep}{android_jar}", "com.vokativ.phoneagent.authlab.OfficeCheck", *dirs],
                                 check=True, capture_output=True, text=True).stdout
            got = {line.split("\t")[0]: line.split("\t")[1:] for line in out.splitlines()}
            for (name, _, _, _, docx_expected, xlsx_expected), directory in zip(CASES, dirs):
                with self.subTest(name):
                    self.assertEqual(got[name], [",".join(docx_expected), ",".join(xlsx_expected)])
                    self.assertEqual(python_unpaired(directory), (docx_expected, xlsx_expected))


# ---- Scope cleanup ------------------------------------------------------------------------------------------------

def done(stdout=b"", returncode=0, stderr=b""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


class FakeVM:
    def __init__(self, reply):
        self.reply = reply

    def run(self, command, stdin=None, timeout=None):
        if isinstance(self.reply, BaseException):
            raise self.reply
        return self.reply


class LocalVM:
    """Runs the suite's remote commands with bash on this machine (optionally with a fake systemctl first on PATH)."""
    def __init__(self, path_prefix=None):
        self.env = dict(os.environ)
        if path_prefix:
            self.env["PATH"] = f"{path_prefix}:{self.env['PATH']}"

    def run(self, command, stdin=None, timeout=None):
        return subprocess.run(["bash", "-c", command], input=stdin, capture_output=True, timeout=timeout, env=self.env)


def fake_systemctl(directory, script):
    path = pathlib.Path(directory) / "systemctl"
    path.write_text("#!/bin/bash\n" + script)
    path.chmod(0o755)
    return directory


class VibeSetup(unittest.TestCase):
    GOOD = 'enable_telemetry = false\n'

    def problem(self, text):
        vm = FakeVM(subprocess.CompletedProcess([], 0, text.encode(), b""))
        vm.user = "agent"
        return vm_suite.vibe_config_problem(vm)

    def test_config_is_checked_not_written(self):
        self.assertIsNone(self.problem(self.GOOD))
        self.assertIn("enable_telemetry = false", self.problem(self.GOOD.replace("= false", "= true")))
        self.assertIsNone(self.problem(self.GOOD + '[[models]]\nname = "mistral-medium-3.5"\nprovider = "mistral"\nalias = "mistral-medium-3.5"\n'))
        self.assertIn("enable_telemetry = false", self.problem(""))  # the alias is Vibe's built-in one: no entry is required

    def test_oh_my_pi_is_paused_not_a_default_run_and_not_a_choice(self):
        """D65 (16 November 2026): vm_suite.PAUSED_HARNESSES is the one switch."""
        self.assertEqual(vm_suite.PAUSED_HARNESSES, {"omp"})
        self.assertEqual(list(vm_suite.HARNESSES), ["codex", "claude", "agy", "pi", "vibe"])

    def test_command_uses_the_test_model_and_approves_tools(self):
        command = vm_suite.HARNESSES["vibe"][1]
        self.assertIn("--auto-approve", command)
        self.assertTrue(command.endswith(f"--model {vm_suite.TEST_MODELS['mistral']}"))
        self.assertEqual(run_suite.provider_of(command), "mistral")


class CleanupOutcome(unittest.TestCase):
    def test_reply_parsing(self):
        cases = [
            (done(b"CLEANUP=none\n"), ("none", [], None)),
            (done(b"SURVIVOR 41 sleep 600 \nCLEANUP=killed\n"), ("killed", ["41 sleep 600"], None)),
            # The finding: SSH fails (255, nothing printed) and the result must not read as "no survivors".
            (done(b"", 255, b"ssh: connect to host 127.0.0.1 port 8022: Connection refused"), ("unknown", [], mock.ANY)),
            (done(b""), ("unknown", [], "cleanup printed no result")),
            (done(b"CLEANUP=unknown cannot read the scope's state or cgroup\n"), ("unknown", [], "cannot read the scope's state or cgroup")),
            (done(b"SURVIVOR 41 x\nCLEANUP=none\n"), ("unknown", ["41 x"], mock.ANY)),
            (done(b"CLEANUP=killed\n"), ("unknown", [], mock.ANY)),
            (done(b"CLEANUP=none\nCLEANUP=none\n"), ("unknown", [], "cleanup printed no result")),
            (done(b"CLEANUP=gone\n"), ("unknown", [], mock.ANY)),
            (done(b"CLEANUP=unlisted\n"), ("unlisted", [], None)),
            (done(b"SURVIVOR 41 x\nCLEANUP=unlisted\n"), ("unknown", ["41 x"], mock.ANY)),
            (subprocess.TimeoutExpired("ssh", 60), ("unknown", [], "cleanup over SSH timed out after 60 s")),
        ]
        for reply, expected in cases:
            with self.subTest(reply):
                self.assertEqual(vm_suite.stop_scope(FakeVM(reply), "u.scope"), expected)

    def test_unknown_cleanup_fails_a_correct_run(self):
        """Harness exits 0, the files are right, the artifact fetch works, but the cleanup SSH connection fails."""
        files = io.BytesIO()
        with tarfile.open(fileobj=files, mode="w") as archive:
            data = b"Project: Garden shed\nStatus: final\nOwner: Ana\nBudget: 400\n"
            info = tarfile.TarInfo("report.md")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))

        cleanup = {"reply": done(b"", 255)}

        def reply(command, stdin=None, timeout=None):
            if command.startswith("systemd-run"):
                return done(b"EXIT=0\n")
            if command.startswith("bash -c"):
                return cleanup["reply"]
            if command.startswith("tar -C"):
                return done(files.getvalue())
            return done()
        vm = mock.Mock()
        vm.run.side_effect = reply
        record = vm_suite.run_one(vm, "codex", "edit", 60, random.Random(1))
        self.assertTrue(record["verify"]["pass"])
        self.assertEqual((record["result"], record["exit"], record["survivors"], record["cleanup"]), ("FAIL", 0, [], "unknown"))
        self.assertIn("255", record["cleanup_error"])
        # The same run with a confirmed empty scope passes.
        cleanup["reply"] = done(b"CLEANUP=none\n")
        record = vm_suite.run_one(vm, "codex", "edit", 60, random.Random(1))
        self.assertEqual((record["result"], record["cleanup"]), ("PASS", "none"))
        self.assertNotIn("cleanup_error", record)

    def test_script_with_failing_systemctl(self):
        """PR #4 review: a scope that cannot be inspected is still killed and stopped."""
        with tempfile.TemporaryDirectory() as tmp:
            vm = LocalVM(fake_systemctl(tmp, f'echo "$*" >> {tmp}/calls; echo "Failed to connect to bus" >&2; exit 1\n'))
            self.assertEqual(vm_suite.stop_scope(vm, "u.scope"),
                             ("unknown", [], "cannot read the scope's state or cgroup, before or 10 s after SIGKILL"))
            calls = pathlib.Path(tmp, "calls").read_text().splitlines()
            self.assertIn("--user kill -s KILL -- u.scope", calls)
            self.assertIn("--user stop --no-block -- u.scope", calls)

    def test_script_kills_a_scope_it_could_not_inspect(self):
        """Inspection fails three times, the kill is sent, and then the scope reads as gone: contained, not passed."""
        with tempfile.TemporaryDirectory() as tmp:
            vm = LocalVM(fake_systemctl(tmp, f'echo "$*" >> {tmp}/calls\n'
                                             f'[ "$2" = show ] || exit 0\n'
                                             f'grep -q "kill -s KILL" {tmp}/calls || exit 1\n'
                                             'echo ActiveState=inactive; echo ControlGroup=\n'))
            self.assertEqual(vm_suite.stop_scope(vm, "u.scope"), ("unlisted", [], None))

    def test_script_with_unreadable_cgroup(self):
        with tempfile.TemporaryDirectory() as tmp:
            vm = LocalVM(fake_systemctl(tmp, "echo ActiveState=active; echo ControlGroup=/no/such/cgroup\n"))
            self.assertEqual(vm_suite.stop_scope(vm, "u.scope")[0], "unknown")

    def test_script_with_unknown_unit(self):
        with tempfile.TemporaryDirectory() as tmp:
            vm = LocalVM(fake_systemctl(tmp, '[ "$2" = show ] && { echo ActiveState=inactive; echo ControlGroup=; }; exit 0\n'))
            self.assertEqual(vm_suite.stop_scope(vm, "u.scope"), ("none", [], None))

class SuiteStops(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(vm_suite, "forwarder_problem", return_value=None)  # no ssh here: the preflight has its own tests below
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_artifact_failure_keeps_the_cleanup_outcome(self):
        """Review round 3: the cleanup is unknown and then fetching the files times out; the row keeps "unknown"."""
        def reply(command, stdin=None, timeout=None):
            if command.startswith("systemd-run"):
                return done(b"EXIT=0\n")
            if command.startswith("bash -c"):
                raise subprocess.TimeoutExpired("ssh", 60)
            if command.startswith("tar -C"):
                raise subprocess.TimeoutExpired("ssh", 300)
            return done()
        vm = mock.Mock()
        vm.run.side_effect = reply
        record = vm_suite.run_one(vm, "codex", "edit", 60, random.Random(1))
        self.assertEqual((record["result"], record["cleanup"]), ("FAIL", "unknown"))
        self.assertFalse(record["verify"]["pass"])
        self.assertIn("TimeoutExpired", record["verify"]["error"])

    def test_suite_stops_after_a_run_that_raised(self):
        def run_one(vm, harness, task, timeout, rng):
            if task == "edit":
                raise RuntimeError("setup failed: broken pipe")
            return {"id": task, "harness": harness, "task": task, "result": "PASS", "cleanup": "none"}
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp, "out.jsonl")
            argv = ["vm_suite.py", "--key", "k", "--output", str(out), "--harness", "codex", "--task", "shell", "--task", "edit", "--task", "office"]
            with mock.patch.object(vm_suite, "run_one", run_one), mock.patch.object(vm_suite, "harness_version", return_value=("codex 1.0", None)), \
                    mock.patch.object(sys, "argv", argv), \
                    mock.patch("builtins.print"), self.assertRaisesRegex(SystemExit, "setup failed"):
                vm_suite.main()
            self.assertEqual([json.loads(l)["result"] for l in out.read_text().splitlines()], ["PASS", "ERROR"])

    def test_suite_stops_after_an_unknown_cleanup(self):
        """PR #4 review: the next run must not start while the last one's scope may still hold processes."""
        def run_one(vm, harness, task, timeout, rng):
            cleanup = "unknown" if task == "edit" else "none"
            return {"id": f"{harness}-{task}", "harness": harness, "task": task, "result": "FAIL", "cleanup": cleanup,
                    "cleanup_error": "cleanup over SSH timed out after 60 s"}
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp, "out.jsonl")
            argv = ["vm_suite.py", "--key", "k", "--output", str(out), "--harness", "codex", "--task", "shell", "--task", "edit", "--task", "office"]
            with mock.patch.object(vm_suite, "run_one", run_one), mock.patch.object(vm_suite, "harness_version", return_value=("codex 1.0", None)), \
                    mock.patch.object(sys, "argv", argv), \
                    mock.patch("builtins.print"), self.assertRaisesRegex(SystemExit, "codex edit may still hold processes"):
                vm_suite.main()
            self.assertEqual([json.loads(l)["task"] for l in out.read_text().splitlines()], ["shell", "edit"])


    def test_every_row_carries_the_versions_and_a_missing_one_is_null_with_a_reason(self):
        def run_one(vm, harness, task, timeout, rng):
            if task == "edit":
                raise RuntimeError("setup failed")
            return {"id": task, "harness": harness, "task": task, "result": "PASS", "cleanup": "none"}
        for versions, expected in ((("codex 1.0", None), ("codex 1.0", None)), ((None, "no output"), (None, "no output"))):
            with tempfile.TemporaryDirectory() as tmp:
                out = pathlib.Path(tmp, "out.jsonl")
                argv = ["vm_suite.py", "--key", "k", "--output", str(out), "--harness", "codex", "--task", "shell", "--task", "edit"]
                with mock.patch.object(vm_suite, "run_one", run_one), mock.patch.object(vm_suite, "harness_version", return_value=versions), \
                        mock.patch.object(sys, "argv", argv), mock.patch("builtins.print"), self.assertRaises(SystemExit):
                    vm_suite.main()
                rows = [json.loads(line) for line in out.read_text().splitlines()]
                self.assertEqual([r["result"] for r in rows], ["PASS", "ERROR"])  # an ERROR row has them too
                for row in rows:
                    self.assertEqual((row["harness_version"], row.get("harness_version_reason")), expected)
                    self.assertIsNone(row["agentd_version"])
                    self.assertTrue(row["agentd_version_reason"])


class RowsAndPreflight(unittest.TestCase):
    """utc and ledger rows on every result row, and the ssh probe before each cell (fake probe answers; no ssh)."""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="vm-suite-rows-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.out = self.tmp / "out.jsonl"
        self.started = []
        self.probe = None

    def run_main(self, outcomes=None, probes=None, tasks=("shell", "edit", "office"), harnesses=("codex",), ledger="off", vm=None):
        """(exit code or the stop message, result rows, stderr). `probes` is the list of answers of a fake forwarder_problem, one per cell; with
        `vm` the real forwarder_problem asks that fake VM instead."""
        def run_one(vm, harness, task, timeout, rng):
            self.started.append((harness, task))
            return {"id": f"{harness}-{task}", "harness": harness, "task": task, "result": (outcomes or {}).get((harness, task), "PASS"),
                    "cleanup": "none", "seconds": 1.5}
        argv = (["vm_suite.py", "--key", "k", "--output", str(self.out)] + [a for h in harnesses for a in ("--harness", h)]
                + [a for t in tasks for a in ("--task", t)])
        err = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(sys, "argv", argv))
            stack.enter_context(mock.patch.object(vm_suite, "run_one", run_one))
            stack.enter_context(mock.patch.object(vm_suite, "harness_version", return_value=("codex 1.0", None)))
            stack.enter_context(mock.patch.dict(os.environ, {"PBA_LEDGER": ledger}))
            if vm is not None:
                stack.enter_context(mock.patch.object(vm_suite, "VM", return_value=vm))
                stack.enter_context(mock.patch.object(vm_suite, "PROBE_RETRY_WAIT", 0))
            else:
                self.probe = mock.Mock(side_effect=probes) if probes is not None else mock.Mock(return_value=None)
                stack.enter_context(mock.patch.object(vm_suite, "forwarder_problem", self.probe))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stack.enter_context(mock.patch("sys.stderr", err))
            try:
                code = vm_suite.main()
            except SystemExit as stop:
                code = stop.code
        return code, [json.loads(line) for line in self.out.read_text().splitlines()], err.getvalue()

    def test_every_row_has_utc_and_goes_to_the_ledger_with_the_build(self):
        ledger = self.tmp / "ledger.jsonl"
        code, rows, _ = self.run_main(ledger=str(ledger))
        self.assertEqual(code, 0)
        entries = vm_suite.results_ledger.read(ledger)
        self.assertEqual([r["task"] for r in rows], ["shell", "edit", "office"])
        self.assertEqual(len(entries), len(rows))
        for row, entry in zip(rows, entries):
            self.assertRegex(row["utc"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
            self.assertEqual((entry["backend"], entry["runner"], entry["harness"], entry["task"], entry["result"], entry["seconds"]),
                             ("vm", "vm_suite", "codex", row["task"], "PASS", 1.5))
            self.assertEqual(entry["build"], {"harness_version": "codex 1.0"})
            self.assertEqual((entry["file"], entry["utc"]), (str(self.out), row["utc"]))

    def test_ledger_off_writes_nothing(self):
        default = self.tmp / "default-ledger.jsonl"
        with mock.patch.object(vm_suite.results_ledger, "DEFAULT", default):
            code, rows, _ = self.run_main(ledger="off")
        self.assertEqual((code, len(rows)), (0, 3))
        self.assertFalse(default.exists())
        self.assertTrue(all("utc" in r for r in rows), "utc is in the file whether or not the ledger is on")

    def test_quota_skipped_rows_are_in_the_ledger_too(self):
        ledger = self.tmp / "ledger.jsonl"
        code, rows, _ = self.run_main({("codex", "shell"): "QUOTA"}, tasks=("shell", "edit"), harnesses=("codex", "pi"), ledger=str(ledger))
        self.assertEqual(code, 1)
        self.assertEqual(self.started, [("codex", "shell")])
        entries = vm_suite.results_ledger.read(ledger)
        self.assertEqual([(e["harness"], e["task"], e["result"]) for e in entries],
                         [("codex", "shell", "QUOTA"), ("codex", "edit", "QUOTA"), ("pi", "shell", "QUOTA"), ("pi", "edit", "QUOTA")])
        self.assertEqual([e["seconds"] for e in entries], [1.5, None, None, None])
        self.assertTrue(all(r["utc"] for r in rows))

    def test_a_ledger_error_is_a_warning_and_never_changes_the_exit_code(self):
        (self.tmp / "file").write_text("x")
        code, rows, err = self.run_main(ledger=str(self.tmp / "file" / "ledger.jsonl"))  # its parent is a file: the append fails
        self.assertEqual((code, len(rows)), (0, 3))
        self.assertIn("warning: ledger:", err)

    def test_the_probe_runs_before_every_cell(self):
        code, rows, _ = self.run_main(tasks=("shell", "edit"), harnesses=("codex", "claude"))
        self.assertEqual((code, len(rows), self.probe.call_count), (0, 4, 4))

    def test_a_failed_probe_writes_an_error_row_and_stops_the_run(self):
        ledger = self.tmp / "ledger.jsonl"
        code, rows, _ = self.run_main(probes=[None, "ssh exited 255: Connection refused"], ledger=str(ledger))
        self.assertIsInstance(code, str, "a stop message, so the exit status is non-zero")
        self.assertIn("stopping: ssh to the VM on 127.0.0.1:8022 does not answer before codex edit", code)
        self.assertEqual(self.started, [("codex", "shell")], "no cell ran after the probe failed")
        self.assertEqual([(r["task"], r["result"]) for r in rows], [("shell", "PASS"), ("edit", "ERROR")])
        self.assertEqual(rows[1]["error"], "forwarder: ssh exited 255: Connection refused")
        self.assertEqual((rows[1]["harness"], rows[1]["harness_version"]), ("codex", None))
        self.assertTrue(rows[1]["utc"])
        entries = vm_suite.results_ledger.read(ledger)
        self.assertEqual([(e["task"], e["result"]) for e in entries], [("shell", "PASS"), ("edit", "ERROR")])

    def test_a_failed_first_probe_ends_the_run_before_any_cell(self):
        code, rows, _ = self.run_main(probes=["ssh gave no answer within 20 s"])
        self.assertIsInstance(code, str)
        self.assertEqual(self.started, [])
        self.assertEqual([(r["task"], r["error"]) for r in rows], [("shell", "forwarder: ssh gave no answer within 20 s")])

    def test_ssh_probe_classification(self):
        refused = b"ssh: connect to host 127.0.0.1 port 8022: Connection refused\n"
        cases = [(done(), None),
                 (done(returncode=255, stderr=refused), "ssh exited 255: ssh: connect to host 127.0.0.1 port 8022: Connection refused"),
                 (done(returncode=255), "ssh exited 255: no message"),
                 (subprocess.TimeoutExpired("ssh", 20), "ssh gave no answer within 20 s"),
                 (FileNotFoundError("ssh"), "ssh could not be started: ssh")]
        for reply, expected in cases:
            with self.subTest(reply=repr(reply)):
                self.assertEqual(vm_suite.ssh_problem(FakeVM(reply)), expected)

    def test_one_retry_after_three_seconds_before_the_drop_is_declared(self):
        self.assertEqual((vm_suite.PROBE_RETRY_WAIT, vm_suite.PROBE_TIMEOUT), (3, 20))
        failed, fine = done(returncode=255, stderr=b"refused"), done()
        for replies, expected, waits in (([fine], None, []), ([failed, fine], None, [3]), ([failed, failed], "ssh exited 255: refused", [3])):
            with self.subTest(replies=len(replies), expected=expected):
                vm, waited = mock.Mock(), []
                vm.run.side_effect = replies
                self.assertEqual(vm_suite.forwarder_problem(vm, sleep=waited.append), expected)
                self.assertEqual(waited, waits)
                self.assertEqual(vm.run.call_count, len(replies))
                vm.run.assert_called_with("true", timeout=20)

    def test_main_declares_the_drop_from_the_vms_own_answer_after_one_retry(self):
        vm = mock.Mock(user="agent")
        vm.run.return_value = done(returncode=255, stderr=b"refused")
        code, rows, _ = self.run_main(vm=vm, tasks=("shell",))
        self.assertIsInstance(code, str)
        self.assertEqual(self.started, [])
        self.assertEqual(vm.run.call_count, 2, "one try and one retry")
        self.assertEqual([r["error"] for r in rows], ["forwarder: ssh exited 255: refused"])



def processes_with(marker):
    found = []
    for entry in pathlib.Path("/proc").iterdir():
        try:
            if entry.name.isdigit() and marker.encode() in (entry / "cmdline").read_bytes():
                found.append(entry.name)
        except OSError:
            pass  # exited while we looked
    return found


def has_user_systemd():
    try:
        return subprocess.run(["systemd-run", "--user", "--scope", "--quiet", "--collect", "true"], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@unittest.skipUnless(has_user_systemd(), "needs a systemd user session on this machine")
class LocalScopes(unittest.TestCase):
    """Real systemd user scopes on this machine, the same commands as in the VM."""
    def unit(self):
        return f"vm-suite-test-{uuid.uuid4().hex[:12]}.scope"

    def test_clean_command(self):
        self.assertEqual(vm_suite.run_scoped(LocalVM(), self.unit(), "true", 30), (0, False, [], "none", None))

    def test_detached_survivor_is_listed_killed_and_gone(self):
        marker = "vm-suite-test-" + uuid.uuid4().hex
        command = f"setsid bash -c 'exec -a {marker} sleep 300' </dev/null >/dev/null 2>&1 & sleep 0.5"
        exit_code, timed_out, survivors, cleanup, error = vm_suite.run_scoped(LocalVM(), self.unit(), command, 30)
        self.assertEqual((exit_code, timed_out, cleanup, error), (0, False, "killed", None))
        self.assertEqual(len(survivors), 1)
        self.assertIn(marker, survivors[0])
        time.sleep(0.5)
        self.assertEqual(processes_with(marker), [])

    def test_timeout(self):
        self.assertEqual(vm_suite.run_scoped(LocalVM(), self.unit(), "sleep 30", 1), (124, True, [], "none", None))


if __name__ == "__main__":
    unittest.main()
