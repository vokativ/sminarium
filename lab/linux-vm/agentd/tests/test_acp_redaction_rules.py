"""The shared redaction rules (lab/shared/acp_redaction_rules.json, review S2-01 / FC4-1-03) on agentd's side: the loader and its fail-closed
checks, agentd refusing to start the ACP broker without a valid file, and the round-4 credential shapes through the real broker (events,
transcript, state.json). The app's side, and the proof that both brokers read the same file, is lab/android-auth-lab/tests/test_acp_shared_rules.py.
Run: python3 -m unittest discover -s lab/linux-vm/agentd/tests
"""
import copy
import hashlib
import importlib.machinery
import importlib.util
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))  # acp_broker, when this file runs alone (scripts/wscheck)
import acp_broker  # noqa: E402
import test_acp  # noqa: E402
from test_acp import Env, wait_until  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent.parent
RULES = HERE.parent.parent / "shared" / "acp_redaction_rules.json"
ROUND4 = {
    "MISTRAL_API_KEY": "mkFAKEopaque55555", "OPENAI_API_KEY": "okFAKEopaque66666", "AWS_SECRET_ACCESS_KEY": "awFAKEopaque77777",
    "GITHUB_TOKEN": "ghFAKEopaque88888", "DB_PASSWORD": "dbFAKEopaque99999",
    "anthropic": {"type": "oauth", "access": "acFAKEopaque11122", "refresh": "reFAKEopaque11122", "expires": 1767225600000},
    "oauth": {"refresh": "reFAKEopaque33344"}, "credentials_file": {"access": "acFAKEopaque33344"},
}
KEPT = {"permissions": {"access": "read-write", "path": "/srv/x"}, "ui": {"refresh": "auto", "interval": 5}, "EDITOR": "vim"}


def secrets_of(tree):
    out = []
    if isinstance(tree, dict):
        for value in tree.values():
            out += secrets_of(value)
    elif isinstance(tree, str) and tree.endswith(("FAKEopaque55555", "FAKEopaque66666", "FAKEopaque77777", "FAKEopaque88888", "FAKEopaque99999",
                                                  "FAKEopaque11122", "FAKEopaque33344")):
        out.append(tree)
    return out


class RulesCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = pathlib.Path(self.tmp.name)
        self.addCleanup(acp_broker.load_redaction_rules)  # the default file again for the tests that follow

    def variant(self, change):
        """A copy of the shared file after `change(data)`, written to the temporary directory; returns its path."""
        data = json.loads(RULES.read_text())
        change(data)
        path = self.dir / "rules.json"
        path.write_text(json.dumps(data))
        return path


class LoaderTest(RulesCase):
    def test_the_file_loads_with_the_digest_of_its_bytes(self):
        loaded = acp_broker.load_redaction_rules(RULES)
        self.assertEqual(loaded.sha256, hashlib.sha256(RULES.read_bytes()).hexdigest())
        self.assertIs(acp_broker.rules(), loaded)

    def test_an_invalid_or_missing_file_is_refused_and_leaves_no_rules_in_force(self):
        def drop(field):
            return lambda data: data.pop(field)

        def oauth_without_siblings(data):
            data["oauth"]["sibling_names"] = []

        broken = {
            "missing version": drop("version"),
            "no credential name parts": drop("credential_name_parts"),
            "empty name parts": lambda data: data.update(credential_name_parts=[]),
            "no not-credential names": drop("not_credential_names"),
            "no count suffixes": drop("count_name_suffixes"),
            "no value shapes": drop("value_shapes"),
            "no shapes in value_shapes": lambda data: data["value_shapes"].update(shapes=[]),
            "a shape that does not compile": lambda data: data["value_shapes"]["shapes"].append({"name": "broken", "pattern": "(unclosed"}),
            "a shape without a name": lambda data: data["value_shapes"]["shapes"].append({"pattern": "abc"}),
            "no oauth": drop("oauth"),
            "no schema section": drop("schema"),
            "no schema request": lambda data: data["schema"].pop("request"),
            "no schema request method": lambda data: data["schema"]["request"].update(method=""),
            "no schema request path": lambda data: data["schema"]["request"].update(path=[]),
            "a schema request path with a number": lambda data: data["schema"]["request"].update(path=["params", 7]),
            "no schema name maps": lambda data: data["schema"].pop("name_maps"),
            "no schema subschema keywords": lambda data: data["schema"].update(subschema_keywords=[]),
            "empty oauth siblings": oauth_without_siblings,
            "a name that is not normalized": lambda data: data["credential_name_parts"].append("Api_Key"),
            "a name that is not a string": lambda data: data["credential_name_parts"].append(7),
            "an empty protocol key": lambda data: data["protocol_keys"].append(""),
            "another version": lambda data: data.update(version=2),
        }
        for what, change in broken.items():
            with self.subTest(what):
                path = self.variant(change)
                acp_broker.load_redaction_rules(RULES)
                with self.assertRaises(acp_broker.RulesError):
                    acp_broker.load_redaction_rules(path)
                self.assertIsNone(acp_broker.RULES)
        for what, content in (("not JSON", b"{"), ("not an object", b"[]"), ("not UTF-8", b"\xff\xfe")):
            with self.subTest(what):
                path = self.dir / "bad.json"
                path.write_bytes(content)
                with self.assertRaises(acp_broker.RulesError):
                    acp_broker.load_redaction_rules(path)
        with self.subTest("missing"):
            with self.assertRaises(acp_broker.RulesError):
                acp_broker.load_redaction_rules(self.dir / "nothing.json")
            self.assertIsNone(acp_broker.RULES)

    def test_with_no_file_at_the_default_place_nothing_is_cleaned_and_no_broker_is_made(self):
        with mock.patch.object(acp_broker, "default_rules_path", return_value=self.dir / "nothing.json"):
            acp_broker.RULES = None
            with self.assertRaises(acp_broker.RulesError):
                acp_broker.sanitize({"api_key": "x"}, [0])
            with self.assertRaises(acp_broker.RulesError):
                acp_broker.Broker(self.dir, test_acp.Host(self.dir), acp_broker.Limits(), test_acp.FakeClock(), test_acp.FakeLauncher())

    def test_the_default_place_is_next_to_the_module_then_the_checkout(self):
        self.assertEqual(acp_broker.default_rules_path().resolve(), RULES.resolve())  # the checkout: no copy next to acp_broker.py
        (self.dir / "acp_broker.py").write_text("")
        (self.dir / acp_broker.REDACTION_RULES_FILE).write_text("{}")
        with mock.patch.object(acp_broker, "__file__", str(self.dir / "acp_broker.py")):
            self.assertEqual(acp_broker.default_rules_path(), (self.dir / acp_broker.REDACTION_RULES_FILE).resolve())


class AgentdStartTest(RulesCase):
    @classmethod
    def setUpClass(cls):
        loader = importlib.machinery.SourceFileLoader("agentd_rules_under_test", str(HERE / "agentd.py"))
        cls.agentd = importlib.util.module_from_spec(importlib.util.spec_from_loader("agentd_rules_under_test", loader))
        loader.exec_module(cls.agentd)

    def test_agentd_starts_no_acp_broker_without_a_valid_rules_file(self):
        for what, path in (("missing", self.dir / "nothing.json"), ("invalid", self.variant(lambda data: data.update(version=9)))):
            with self.subTest(what):
                with mock.patch.object(self.agentd, "BROKER", None):
                    broker = mock.patch.object(self.agentd.acp_broker, "Broker")
                    with broker as made, mock.patch.object(self.agentd, "TEST_MODE", True), mock.patch.object(self.agentd, "log") as log, \
                            mock.patch.dict(self.agentd.os.environ, {"AGENTD_TEST_ACP_RULES": str(path)}):
                        self.agentd.start_broker({})
                        made.assert_not_called()
                        self.assertIsNone(self.agentd.BROKER)
                        self.assertIn("ACP SESSIONS ARE OFF", log.call_args[0][0])

    def test_agentd_starts_the_broker_with_a_valid_file(self):
        with mock.patch.object(self.agentd, "BROKER", None), mock.patch.object(self.agentd, "TEST_MODE", True), mock.patch.object(self.agentd, "STATE", self.dir), \
                mock.patch.dict(self.agentd.os.environ, {"AGENTD_TEST_ACP_RULES": str(RULES)}), mock.patch.object(self.agentd.acp_broker, "Broker") as made:
            self.agentd.start_broker({})
            made.assert_called_once()
            self.assertIs(self.agentd.BROKER, made.return_value)
            self.assertEqual(acp_broker.rules().sha256, hashlib.sha256(RULES.read_bytes()).hexdigest())

    def test_outside_test_mode_the_file_is_not_overridable_from_the_environment(self):
        with mock.patch.object(self.agentd, "BROKER", None), mock.patch.object(self.agentd, "TEST_MODE", False), mock.patch.object(self.agentd, "STATE", self.dir), \
                mock.patch.dict(self.agentd.os.environ, {"AGENTD_TEST_ACP_RULES": str(self.dir / "nothing.json")}), mock.patch.object(self.agentd.acp_broker, "Broker") as made:
            self.agentd.start_broker({})
            made.assert_called_once()  # the variable was ignored: the default file (the checkout's) was loaded


class BrokerPathsTest(RulesCase):
    """The shapes through a whole broker: the events a phone reads, the transcript and every file of the session (state.json included)."""

    def seen(self, env, sid):
        parts = [json.dumps(env.all(sid)), json.dumps(env.ok("GET", f"/v1/acp/sessions/{sid}/transcript"))]
        for path in (env.state / "acp" / sid).rglob("*"):
            if path.is_file() and path.name != "adapter.log":
                parts.append(path.read_text(errors="replace"))
        return parts

    def test_round_4_shapes_are_masked_in_events_transcript_and_state(self):
        acp_broker.load_redaction_rules(RULES)
        env = Env(self)
        sid = env.create()
        proc = env.proc(sid)
        head = env.snap(sid)["head"]
        proc.update("tool_call_update", toolCallId="t1", status="completed", rawOutput=dict(copy.deepcopy(ROUND4), **copy.deepcopy(KEPT)))
        proc.update("config_option_update", configOptions=[dict({"id": "provider", "name": "Provider"}, **copy.deepcopy(ROUND4), **copy.deepcopy(KEPT))])
        wait_until(lambda: env.snap(sid)["head"] >= head + 2, 5, "both updates logged")
        wait_until(lambda: "provider" in (env.state / "acp" / sid / "state.json").read_text(), 5, "the config options saved")
        seen = self.seen(env, sid)
        self.assertEqual(len(secrets_of(ROUND4)), 9)  # the helper finds every one, or the loop below proves nothing
        for secret in secrets_of(ROUND4):
            for where in seen:
                self.assertNotIn(secret, where)
        for kept in ("read-write", "/srv/x", "vim"):
            self.assertIn(kept, seen[0])  # the events keep what is no credential ...
            self.assertIn(kept, "".join(seen[2:]), "and so do the session's files")

    def test_changing_the_file_changes_what_a_whole_broker_masks(self):
        value = "zzFAKEopaque00001"
        def add_shape(data):
            data["value_shapes"]["shapes"].append({"name": "test shape", "pattern": "zzFAKEopaque[0-9]{5}"})

        for name, change, output in (("a new credential name part", lambda data: data["credential_name_parts"].append("vaultpin"), {"vault_pin": value}),
                                     ("a new value shape", add_shape, {"note": "see " + value})):
            with self.subTest(name):
                path = self.variant(change)
                for rules, masked in ((RULES, False), (path, True)):
                    acp_broker.load_redaction_rules(rules)
                    env = Env(self)
                    sid = env.create()
                    head = env.snap(sid)["head"]
                    env.proc(sid).update("tool_call_update", toolCallId="t1", status="completed", rawOutput=output)
                    wait_until(lambda: env.snap(sid)["head"] >= head + 1, 5)
                    self.assertEqual(value not in json.dumps(env.all(sid)), masked, rules)


class SchemaPathsTest(RulesCase):
    """FC6-1-01, FC7-01, FC7-07: the one schema in a frame is params.requestedSchema of an elicitation/create request. Its properties may be called
    author_name, tokenizer or password_hint and reach the phone as sent; every value in it, and every key that is not a property name, is cleaned
    like anything else, and a key called requestedSchema or inputSchema anywhere else is an ordinary key."""

    CASES = json.loads((HERE.parent.parent / "client" / "tests" / "acp_redaction_object_cases.json").read_text())["cases"]
    FAKE_KEY = "AKIAFAKE0FAKE0FAKE00"
    FAKE_TEMP = "ASIAFAKE0FAKE0FAKE00"
    FAKE_PAIR = "AKIAFAKE0FAKE0FAKE00 wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
    FAKE_JWT = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJGQUtFIiwibmFtZSI6IkZBS0UifQ.FAKEsignature0123456789abcdef"

    @staticmethod
    def at(tree, path):
        for key in path:
            tree = tree[key]
        return tree

    def schema_cases(self):
        cases = [case for case in self.CASES if case["name"].startswith(("FC6-1-01", "FC7-01", "FC7-07"))]
        self.assertGreaterEqual(len(cases), 10)
        return cases

    def seen(self, env, sid):
        parts = [json.dumps(env.all(sid)), json.dumps(env.snap(sid))]
        for path in (env.state / "acp" / sid).rglob("*"):
            if path.is_file() and path.name != "adapter.log":
                parts.append(path.read_text(errors="replace"))
        return "".join(parts)

    def test_the_shared_schema_cases_come_out_as_declared(self):
        acp_broker.load_redaction_rules(RULES)
        for case in self.schema_cases():
            with self.subTest(case["name"]):
                out = acp_broker.sanitize(copy.deepcopy(case["input"]), [0])
                shown = json.dumps(out, ensure_ascii=False)
                for path in case["unchanged"]:
                    self.assertEqual(self.at(out, path), self.at(case["input"], path))
                for gone in case["absent"]:
                    self.assertNotIn(gone, shown)
                for kept in case["present"]:
                    self.assertIn(kept, shown)

    def test_an_elicitation_form_reaches_the_phone_with_its_schema_intact_and_its_credential_value_masked(self):
        acp_broker.load_redaction_rules(RULES)
        [case] = [c for c in self.schema_cases() if "elicitation form" in c["name"]]
        params = copy.deepcopy(case["input"]["params"])
        schema, secret = copy.deepcopy(params["requestedSchema"]), case["input"]["_meta"]["api_key"]
        env = Env(self)
        sid = env.create()
        env.start_turn(sid)
        proc = env.proc(sid)
        proc.ask(901, "elicitation/create", dict(params, sessionId=proc.acp_id, _meta={"api_key": secret}))
        snap = wait_until(lambda: (lambda s: s if s["pending"] else None)(env.snap(sid)), 5, "the pending elicitation")
        self.assertEqual(snap["pending"][0]["kind"], "elicitation")
        [event] = [e for e in env.all(sid) if e["kind"] == "request" and e["msg"].get("method") == "elicitation/create"]
        for where in (snap["pending"][0]["frame"]["params"], event["msg"]["params"]):
            self.assertEqual(where["requestedSchema"], schema)  # types, titles, enum choices, required: as the adapter sent them
            self.assertEqual(where["_meta"], {"api_key": "<redacted>"})
        for path in (env.state / "acp" / sid).rglob("*"):
            if path.is_file() and path.name != "adapter.log":
                self.assertNotIn(secret, path.read_text(errors="replace"))

    def test_a_url_elicitation_reaches_the_phone_with_a_sign_in_code_kept_and_a_credential_value_masked(self):
        """D48: the url and elicitationId are ordinary text leaves; a device sign-in link (?code=...&state=...) is shown as sent, a token in the
        query is masked in the pending frame, the event and every stored file."""
        acp_broker.load_redaction_rules(RULES)
        cases = [c for c in self.CASES if c["name"].startswith("D48-01")]
        self.assertEqual(len(cases), 3)
        for case in cases:
            with self.subTest(case["name"]):
                params = copy.deepcopy(case["input"]["params"])
                env = Env(self)
                sid = env.create()
                env.start_turn(sid)
                proc = env.proc(sid)
                proc.ask(903, "elicitation/create", dict(params, sessionId=proc.acp_id))
                snap = wait_until(lambda: (lambda s: s if s["pending"] else None)(env.snap(sid)), 5, "the pending elicitation")
                self.assertEqual(snap["pending"][0]["kind"], "elicitation")
                [event] = [e for e in env.all(sid) if e["kind"] == "request" and e["msg"].get("method") == "elicitation/create"]
                seen = self.seen(env, sid)
                for where in (snap["pending"][0]["frame"]["params"], event["msg"]["params"]):
                    self.assertEqual(where["mode"], "url")
                    self.assertEqual(where["elicitationId"], params["elicitationId"])
                    for kept in case["present"]:
                        if kept != "elicitation/create":
                            self.assertIn(kept, json.dumps(where))
                for gone in case["absent"]:
                    self.assertNotIn(gone, seen)

    def test_a_credential_shaped_default_in_an_elicitation_schema_is_masked_in_events_pending_and_state(self):
        acp_broker.load_redaction_rules(RULES)
        [case] = [c for c in self.schema_cases() if c["name"].startswith("FC7-07 credential-shaped")]
        params = copy.deepcopy(case["input"]["params"])
        env = Env(self)
        sid = env.create()
        env.start_turn(sid)
        proc = env.proc(sid)
        proc.ask(902, "elicitation/create", dict(params, sessionId=proc.acp_id))
        wait_until(lambda: env.snap(sid)["pending"] or None, 5, "the pending elicitation")
        seen = self.seen(env, sid)
        for secret in case["absent"] + ["wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"]:
            self.assertNotIn(secret, seen)
        for name in ("access_key_id", "key_pair", "safe-choice"):
            self.assertIn(name, seen)

    def test_a_schema_shaped_object_in_a_tool_output_is_ordinary_data_in_events_and_state(self):
        """FC7-01 trigger: rawOutput.inputSchema.api_key (and a requestedSchema nested in it) is masked by name like any other key."""
        acp_broker.load_redaction_rules(RULES)
        output = {"inputSchema": {"type": "object", "api_key": "zzFAKEopaque40001", "properties": {"password": "zzFAKEopaque40002"},
                                  "requestedSchema": {"properties": {"token": "zzFAKEopaque40003"}, "x-auth": "zzFAKEopaque40004"}},
                  "outputSchema": {"secret": "zzFAKEopaque40005"}}
        env = Env(self)
        sid = env.create()
        head = env.snap(sid)["head"]
        env.proc(sid).update("tool_call_update", toolCallId="t1", status="completed", rawOutput=output)
        wait_until(lambda: env.snap(sid)["head"] >= head + 1, 5, "the update logged")
        seen = self.seen(env, sid)
        for number in range(1, 6):
            self.assertNotIn(f"zzFAKEopaque4000{number}", seen)
        self.assertIn("inputSchema", seen)

    def test_an_elicitation_request_is_the_only_schema_whatever_the_key_is_called_elsewhere(self):
        acp_broker.load_redaction_rules(RULES)
        schema = {"type": "object", "properties": {"author_name": {"type": "string"}}}
        frame = {"jsonrpc": "2.0", "id": 5, "method": "elicitation/create", "params": {"mode": "form", "requestedSchema": schema}}
        self.assertEqual(acp_broker.sanitize(copy.deepcopy(frame), [0]), frame)
        for other in (dict(frame, method="session/request_permission"), {k: v for k, v in frame.items() if k != "id"}, dict(frame, id=None),
                      {"result": {"requestedSchema": schema}}, {"params": {"inputSchema": schema, "requestedSchema": schema}},
                      {"jsonrpc": "2.0", "id": 5, "method": "elicitation/create", "params": {"nested": {"requestedSchema": schema}}}):
            with self.subTest(other):
                cleaned = json.dumps(acp_broker.sanitize(copy.deepcopy(other), [0]))
                self.assertNotEqual(cleaned, json.dumps(other))
                self.assertIn("<redacted>", cleaned)

    def test_the_protocol_key_and_image_exceptions_end_at_the_schema(self):
        """FC7-07: a value in a schema (a default holding an id, a uri or an image-like object) goes through the text shapes; the same object outside one keeps them."""
        acp_broker.load_redaction_rules(RULES)
        blob = {"id": self.FAKE_KEY, "uri": self.FAKE_TEMP, "data": self.FAKE_KEY, "mimeType": "image/png"}
        schema = {"type": "object", "properties": {"field": {"type": "string", "default": copy.deepcopy(blob), "examples": [copy.deepcopy(blob)]}}}
        frame = {"jsonrpc": "2.0", "id": 3, "method": "elicitation/create", "params": {"requestedSchema": schema}}
        inside = json.dumps(acp_broker.sanitize(frame, [0]))
        for fake in (self.FAKE_KEY, self.FAKE_TEMP):
            self.assertNotIn(fake, inside)
        outside = json.dumps(acp_broker.sanitize({"rawOutput": copy.deepcopy(blob)}, [0]))
        self.assertIn(self.FAKE_KEY, outside)  # the id and the image data beside a mimeType are what they are
        self.assertIn(self.FAKE_TEMP, outside)

    def test_which_request_holds_the_schema_is_in_the_file(self):
        [form] = [c for c in self.schema_cases() if "elicitation form" in c["name"]]
        acp_broker.load_redaction_rules(self.variant(lambda data: data["schema"]["request"].update(method="zz/other")))
        schema = acp_broker.sanitize(copy.deepcopy(form["input"]), [0])["params"]["requestedSchema"]
        self.assertEqual(schema["properties"]["author_name"]["type"], "<redacted>")


if __name__ == "__main__":
    unittest.main()
