"""Both ACP brokers read the SAME redaction rules file (lab/shared/acp_redaction_rules.json; review S2-01, FC4-1-03): the app's AcpFrames (through
tests/AcpRulesProbe.java, which loads the file the way the checks do) and agentd's acp_broker (imported). The file's content and hash are the
same on both sides, the shared object cases give the same cleaned frames on both, and a changed copy of the file changes what BOTH mask (there is
no second list in either). A missing or invalid file is refused by both. agentd's own start-up refusal and the round-4 shapes through its whole
broker are in lab/linux-vm/agentd/tests/test_acp_redaction_rules.py; the app's, in tests/AcpCoreCheck.java (structuredSecrets).
Run: python3 -m unittest discover -s lab/android-auth-lab/tests -p 'test_acp_shared_rules.py' -v
"""
import hashlib
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent.parent / "linux-vm" / "agentd"))
import acp_testlib as lib  # noqa: E402
import acp_broker  # noqa: E402

OBJECT_CASES = lib.REPO / "lab/client/tests/acp_redaction_object_cases.json"
READY = bool(lib.BIN and lib.JAR)
CLASSES = None
EXTRA_INPUTS = [  # beyond the shared cases: the names the mutations below add or remove
    {"vault_pin": "zzFAKEopaque00001", "my_token": "zzFAKEopaque00002", "EDITOR": "vim"},
    {"settings": {"permit": {"zzaccess": "zzFAKEopaque00003"}}, "protocol": {"uri": "sk-ant-FAKEopaque00004abcdefghij", "id": "plain-id"}},
    {"notes": "text zzFAKEopaque00009 text", "tokenizer": "zzFAKEopaque00010", "author": "zzFAKEopaque00011"},
    {"anthropic": {"access": "zzFAKEopaque00006", "expires": 1}, "oauth": {"refresh": "zzFAKEopaque00007"}, "net": {"access": "zzFAKEopaque00008"}},
]


def setUpModule():
    global CLASSES
    if READY:
        CLASSES = lib.compile_classes(extra_tests=("AcpRulesProbe",))


def tearDownModule():
    if CLASSES:
        shutil.rmtree(CLASSES, ignore_errors=True)


def corpus():
    return [case["input"] for case in json.loads(OBJECT_CASES.read_text())["cases"]] + EXTRA_INPUTS


def app_side(rules, values):
    """(exit code, first line, cleaned values) of the app's AcpFrames.clean over `values`, with `rules` loaded by AcpFrames.useRulesFile."""
    done = subprocess.run([str(lib.BIN / "java"), "-cp", str(CLASSES), f"{lib.PACKAGE}.AcpRulesProbe", str(rules)],
                          input="".join(json.dumps(v) + "\n" for v in values), capture_output=True, text=True, timeout=120)
    lines = done.stdout.splitlines()
    return done.returncode, (lines[0] if lines else ""), [json.loads(line) for line in lines[1:]] if done.returncode == 0 else []


def agentd_side(rules, values):
    loaded = acp_broker.load_redaction_rules(rules)
    return loaded.sha256, [acp_broker.sanitize(value, [0]) for value in values]


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class SharedRulesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(acp_broker.load_redaction_rules)  # the default file again
        self.dir = pathlib.Path(self.tmp.name)

    def variant(self, change):
        data = json.loads(lib.RULES_FILE.read_text())
        change(data)
        path = self.dir / f"rules-{len(list(self.dir.iterdir()))}.json"
        path.write_text(json.dumps(data))
        return path

    def both(self, rules, values=None):
        values = corpus() if values is None else values
        code, first, app = app_side(rules, values)
        self.assertEqual(code, 0, first)
        digest, linux = agentd_side(rules, values)
        self.assertEqual(first, "sha256 " + digest, "both brokers loaded the same bytes")
        self.assertEqual(digest, hashlib.sha256(pathlib.Path(rules).read_bytes()).hexdigest())
        return app, linux

    def test_both_brokers_load_the_same_file_and_clean_every_shared_case_alike(self):
        app, linux = self.both(lib.RULES_FILE)
        self.assertEqual(app, linux)
        self.assertEqual(len(app), len(corpus()))
        # the round-4 shapes are masked by both, and the ordinary access/refresh fields are not
        masked = json.dumps(linux)
        for secret in ("mkFAKEopaque55555", "awFAKEopaque77777", "ghFAKEopaque88888", "acFAKEopaque11122", "reFAKEopaque33344"):
            self.assertNotIn(secret, masked)
        for kept in ("read-write", "/srv/x", "auto"):
            self.assertIn(kept, masked)

    def test_the_table_of_real_world_shapes_is_masked_and_kept_alike_by_both(self):
        """R5-2-01: the 'R5-2-01' cases of the shared table (cloud key ids and secrets, provider tokens, PEM, JWT, credential key names, and
        the near-misses that must stay) give the same cleaned frame on both brokers, and each case's absent and present strings hold on it."""
        cases = [case for case in json.loads(OBJECT_CASES.read_text())["cases"] if case["name"].startswith("R5-2-01")]
        self.assertGreaterEqual(len(cases), 40)
        app, linux = self.both(lib.RULES_FILE, [case["input"] for case in cases])
        self.assertEqual(app, linux)
        for case, cleaned in zip(cases, linux):
            with self.subTest(case["name"]):
                shown = json.dumps(cleaned, ensure_ascii=False)
                for gone in case["absent"]:
                    self.assertNotIn(gone, shown)
                for kept in case["present"]:
                    self.assertIn(kept, shown)

    @staticmethod
    def schema_cases():
        return [case for case in json.loads(OBJECT_CASES.read_text())["cases"] if case["name"].startswith(("FC6-1-01", "FC7-01", "FC7-07"))]

    @staticmethod
    def at(tree, path):
        for key in path:
            tree = tree[key]
        return tree

    def test_json_schemas_are_kept_by_both_brokers_and_credential_values_around_them_are_not(self):
        """FC6-1-01, FC7-01, FC7-07: an elicitation's requestedSchema (author_name, tokenizer, password_hint ... as property names) comes out exactly
        as sent from both brokers; the credentials beside and inside it (default, enum, const, _meta, x-*) are masked by both, and a schema-shaped
        object anywhere else is ordinary data. The same cases through both, on the same inputs: the cleaned frames are equal."""
        cases = self.schema_cases()
        self.assertGreaterEqual(len(cases), 10)
        app, linux = self.both(lib.RULES_FILE, [case["input"] for case in cases])
        self.assertEqual(app, linux)
        for case, cleaned in zip(cases, linux):
            with self.subTest(case["name"]):
                shown = json.dumps(cleaned, ensure_ascii=False)
                for path in case["unchanged"]:
                    self.assertEqual(self.at(cleaned, path), self.at(case["input"], path))
                for gone in case["absent"]:
                    self.assertNotIn(gone, shown)
                for kept in case["present"]:
                    self.assertIn(kept, shown)

    def test_a_url_elicitation_is_cleaned_alike_by_both_brokers_a_sign_in_code_kept_and_a_token_masked(self):
        """D48 (ACP elicitation url mode): the url and the elicitationId of an elicitation/create are ordinary text leaves on both brokers, neither is
        on the protocol-identifier list. A device sign-in link (?code=...&state=...) comes out as sent; a link whose query value is a token has that
        value masked, by both, to the same frame."""
        cases = [case for case in json.loads(OBJECT_CASES.read_text())["cases"] if case["name"].startswith("D48-01")]
        self.assertEqual(len(cases), 3)
        app, linux = self.both(lib.RULES_FILE, [case["input"] for case in cases])
        self.assertEqual(app, linux)
        for case, cleaned in zip(cases, linux):
            with self.subTest(case["name"]):
                shown = json.dumps(cleaned, ensure_ascii=False)
                for path in case["unchanged"]:
                    self.assertEqual(self.at(cleaned, path), self.at(case["input"], path))
                for gone in case["absent"]:
                    self.assertNotIn(gone, shown)
                for kept in case["present"]:
                    self.assertIn(kept, shown)
        self.assertEqual(linux[0]["params"]["url"], cases[0]["input"]["params"]["url"])
        for cleaned in linux[1:]:
            self.assertIn("<redacted>", cleaned["params"]["url"])

    def test_credential_shaped_values_are_masked_alike_wherever_a_schema_keeps_them(self):
        """FC7-07: Python and Java once disagreed on a default holding an AWS key id (Java kept a `data` string made of base64 characters whatever
        its object, Python only beside a mimeType). Every shape x every place a value can sit in a schema, and outside one."""
        fakes = ["AKIAFAKE0FAKE0FAKE00", "ASIAFAKE0FAKE0FAKE00", "AKIAFAKE0FAKE0FAKE00 wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
                 "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY AKIAFAKE0FAKE0FAKE00",
                 "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJGQUtFIiwibmFtZSI6IkZBS0UifQ.FAKEsignature0123456789abcdef"]
        values = []
        for fake in fakes:
            for place in ({"default": fake}, {"default": {"data": fake}}, {"default": {"data": fake, "mimeType": "image/png"}}, {"default": {"id": fake, "uri": fake}},
                          {"default": [fake, {"data": [fake]}]}, {"enum": [fake], "const": fake, "examples": [fake]}, {"x-note": fake, "description": fake},
                          {"type": fake, "title": fake}):
                schema = {"type": "object", "properties": {"field": dict({"type": "string"}, **place)}}
                values.append({"jsonrpc": "2.0", "id": 1, "method": "elicitation/create", "params": {"mode": "form", "requestedSchema": schema}})
            values.append({"sessionUpdate": "agent_message_chunk", "content": [{"data": fake}, {"id": [fake]}, {"data": [fake], "mimeType": "image/png"}]})
        app, linux = self.both(lib.RULES_FILE, values)
        self.assertEqual(app, linux)
        for fake in fakes:
            self.assertNotIn(fake.split()[0], json.dumps(linux))

    def test_which_request_holds_the_schema_is_in_the_file_for_both_brokers(self):
        [form] = [case for case in self.schema_cases() if "elicitation form" in case["name"]]
        path = self.variant(lambda data: data["schema"]["request"].update(method="zz/other"))
        app, linux = self.both(path, [form["input"]])
        self.assertEqual(app, linux)
        schema = self.at(linux[0], ["params", "requestedSchema"])
        self.assertNotEqual(schema, self.at(form["input"], ["params", "requestedSchema"]))  # not that request: its keys are names like any other
        self.assertEqual(schema["properties"]["author_name"], {"type": "<redacted>", "title": "<redacted>", "description": "<redacted>", "minLength": "<redacted>"})

    def test_a_changed_file_changes_what_both_brokers_mask(self):
        before_app, before_linux = self.both(lib.RULES_FILE, EXTRA_INPUTS)
        self.assertEqual(before_app, before_linux)
        before = json.dumps(before_linux)
        self.assertIn("zzFAKEopaque00001", before)  # vault_pin: not a credential name yet
        self.assertNotIn("zzFAKEopaque00002", before)  # my_token: the name part "token"
        self.assertIn("zzFAKEopaque00003", before)  # zzaccess: not a name part yet
        self.assertIn("zzFAKEopaque00009", before)  # a text that is no known shape yet
        self.assertNotIn("zzFAKEopaque00010", before)  # tokenizer: contains "token"
        self.assertIn("zzFAKEopaque00011", before)  # author: not a credential name
        self.assertIn("sk-ant-FAKEopaque00004abcdefghij", before)  # uri: a protocol key, left as sent
        self.assertNotIn("zzFAKEopaque00006", before)  # access beside expires: the sibling rule
        self.assertNotIn("zzFAKEopaque00007", before)  # refresh under oauth: "oauth" contains the name part "auth"
        self.assertIn("zzFAKEopaque00008", before)  # access under net: neither

        def edit(data):
            data["credential_name_parts"].append("vaultpin")  # a name part added
            data["credential_name_parts"].remove("token")  # a name part taken away
            data["credential_name_parts"].append("zzaccess")  # another added
            data["not_credential_names"].remove("author")  # an exception taken away
            data["value_shapes"]["shapes"].append({"name": "test shape", "pattern": "zzFAKEopaque00009"})  # a value shape added
            data["oauth"]["ambiguous_names"].append("zzaccess")
            data["protocol_keys"].remove("uri")  # an identifier key taken away: its value is cleaned like any text
            data["credential_name_parts"].remove("auth")  # a name part taken away: oauth is no credential name any more ...
            data["credential_name_parts"].append("author")  # ... and one added, which the exception just removed no longer excuses

        changed = self.variant(edit)
        after_app, after_linux = self.both(changed, EXTRA_INPUTS)
        self.assertEqual(after_app, after_linux, "both brokers still agree on the changed file")
        self.assertNotEqual(after_linux, before_linux)
        after = json.dumps(after_linux)
        self.assertNotIn("zzFAKEopaque00001", after)  # vault_pin: the added name
        self.assertIn("zzFAKEopaque00002", after)  # my_token: the removed name part
        self.assertNotIn("zzFAKEopaque00003", after)  # zzaccess: the added name part
        self.assertNotIn("zzFAKEopaque00009", after)  # the added value shape
        self.assertIn("zzFAKEopaque00010", after)  # tokenizer: no longer contains a part
        self.assertNotIn("zzFAKEopaque00011", after)  # author: a name part now, and no longer an exception
        self.assertNotIn("sk-ant-FAKEopaque00004abcdefghij", after)  # uri: no longer a protocol key, so its text is redacted
        self.assertIn("plain-id", after)  # id: still one
        self.assertNotIn("zzFAKEopaque00006", after)  # the sibling rule is unchanged
        self.assertIn("zzFAKEopaque00007", after)  # refresh under oauth: "auth" is no name part any more
        self.assertIn("zzFAKEopaque00008", after)

    def test_a_missing_or_invalid_file_is_refused_by_both(self):
        broken = [self.dir / "nothing.json", self.variant(lambda data: data.update(version=2)), self.variant(lambda data: data["credential_name_parts"].clear()),
                  self.variant(lambda data: data["credential_name_parts"].append("Token")),
                  self.variant(lambda data: data["value_shapes"]["shapes"].append({"name": "broken", "pattern": "(unclosed"})),
                  self.variant(lambda data: data.pop("value_shapes"))]
        (self.dir / "text.json").write_text("{")
        broken.append(self.dir / "text.json")
        for path in broken:
            with self.subTest(path.name):
                code, first, _ = app_side(path, [{}])
                self.assertEqual((code, first.startswith("refused: ")), (3, True), first)
                with self.assertRaises(acp_broker.RulesError):
                    acp_broker.load_redaction_rules(path)


if __name__ == "__main__":
    unittest.main()
