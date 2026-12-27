# Job API client

A Python client for the job API in [docs/JOB_API.md](../../docs/JOB_API.md): agentd in the Linux VM, and the app's `JobServer` (built; the app's server is started by its always-on service or by `action=jobserver`). Standard library only; Python 3.12 or later. The client downloads a job's work directory as the server's tar and checks that it arrived complete; it does not unpack it (an agent made it; unpacking it safely is a separate task, [docs/JOB_API.md](../../docs/JOB_API.md) "Open points").

| File | What |
|---|---|
| `jobclient.py` | Library (`JobClient`) and CLI |
| `conformance.py` | 12 protocol checks against any server in test mode; one JSON line per check |
| `tests/workstation_agentd.py` | Runs `lab/linux-vm/agentd/agentd.py` unchanged on the workstation, in test mode, under the systemd user manager (only `test-shell`; listens on 127.0.0.1) |
| `tests/fake-lan-guard` | Stand-in for `agent-lan-guard` that records the state; can be told to fail |
| `tests/test_client.py` | Conformance against the workstation agentd, LAN-guard failure paths, client safety rules |

## Use

Against agentd in the VM, through the device lock and `adb forward tcp:8765 tcp:8765` (token in `~/.config/phone-based-agent/vm/agentd-token`, the default; never print it):

```sh
scripts/tablet python3 lab/client/jobclient.py health
scripts/tablet python3 lab/client/jobclient.py run codex "Write the product of the numbers in numbers.txt to product.txt" \
    --file numbers.txt=numbers.txt --tar ~/.phone-based-agent-android-lab-auth/jobs/<name>.tar
python3 lab/client/jobclient.py status <id> | wait <id> | cancel <id> | files <id> out.tar | settings
```

A real harness uses subscription quota (AGENTS.md R12). `run` exits 0 only if the job exited by itself with code 0 (and, with `--tar`, the archive downloaded); check the files too, for example with `tar -tvf`.

Conformance against a server in test mode (agentd: the runtime drop-in in [lab/linux-vm/agentd/tests/live/README.md](../linux-vm/agentd/tests/live/README.md); remove it afterwards):

```sh
scripts/tablet python3 lab/client/conformance.py --url http://127.0.0.1:8765 \
    --token-file ~/.config/phone-based-agent/vm/agentd-token --output <new-file>.jsonl
```

`--toggle-settings` also switches LAN protection to the other setting and back (agentd defaults to off when its settings file is absent, so it turns it on and back off; the app has no LAN protection and answers `501` to turning it on, which the check expects). Since 20 October 2026 it passes against the app too (12/12 on the tablet).

## Tests (workstation, no device)

```sh
python3 -m unittest discover -s lab/client/tests -v    # about 90 s; needs `systemd-run --user`
```

Jobs run as you, in scopes named `agentd-ws<random>-job-<id>.scope` in your user manager (`agentd-wsc<wscheck pid>x<start ticks>x<target index>x<suffix>-…` when `scripts/wscheck` started the run, so it can stop them if the launcher dies first), with HOME in a temporary directory. The launcher drops the real harnesses, so no test can start a subscription harness on the workstation.

## ACP sessions (multi-turn)

Client side of [docs/ACP.md](../../docs/ACP.md), same rules as the job client (loopback unless `--allow-remote`, no proxy, no redirect, a deadline on every request, the token read from a file and never printed). Standard library only.

| File | What |
|---|---|
| `acpclient.py` | Library (`AcpClient`, `Follower`, `Session`, `Renderer`) and CLI. `Follower` is the cursor long-poll with the reconnect rules of ACP.md section 5: the cursor survives every failure, retries back off with jitter up to a cap, an empty answer means "alive", a repeated event is dropped, a `gap` is healed from the transcript, `503 busy` is waited out. Sends the host session id as `params.sessionId` in its frames; the broker overwrites it with the adapter's id |
| `tests/fake_acp_agent.py` | The ACP v1 stdio test agent of ACP.md section 14 (`@fake {json}` directives, faults, `--variant`, `--caps`, `--store`); runs no model. Both backends run it as `test-acp` in test mode |
| `tests/acp_redaction_fixtures.json` | Credential shapes the redactor must mask and benign text it must keep; the Java `Redactor` and agentd's Python port are both run through it |
| `tests/acp_redaction_object_cases.json` | Structured frames both ACP brokers clean alike (a credential under a credential key name, protocol ids and token counts that stay) and the `R5-2-01` table of real-world credential shapes; the rules they test are `lab/shared/acp_redaction_rules.json` |
| `tests/acp_asks_cases.json`, `tests/acp_asks_corpus_vectors.json` | The asks classifier (docs/ACP.md §8A): 60 synthetic cases (text, tier, rule names) run through both the app's `AcpAsks.java` and agentd's `acp_asks.py`, and the 439 hand-labelled turns of the question-heuristics research as content-free feature vectors (no text), whose tier counts must equal the published ones |
| `tests/acp_schema_v1_subset.json` | The part of the pinned ACP v1.28.0 schema the fake agent emits; `test_fake_acp_agent.py` checks every frame against it |
| `tests/acp_stub.py` | An in-process stub of the phone-facing routes with fault injection (reset, lost reply, status, hold, cut, repeated events, trimmed log) |
| `tests/test_fake_acp_agent.py`, `tests/test_acpclient.py` | The fake agent through its stdio (88 tests, about 25 s) and the client against the stub (98 tests, about 60 s) |
| `acp_conformance.py` | The 40 ACP-session checks of ACP.md section 15.1 (CLI and library), written independently of `acpclient.py`; `--prefix /vm` and `--front-door` for runs through the phone listener |
| `tests/test_acp_agentd.py`, `tests/test_acp_end_to_end.py` | Conformance and the client against the workstation agentd directly (105 tests, about 270 s), and **end to end through the real `PhoneListener` over TLS 1.3 and the paired-phone bridge for both backends**, `/v1` to the Java `AcpServe` and `/vm/v1` to agentd with an enrolled token (31 tests, about 450 s) |

```sh
python3 lab/client/acpclient.py --url http://127.0.0.1:8765 --token-file ~/.config/phone-based-agent/vm/agentd-token harnesses
python3 lab/client/acpclient.py ... create test-acp --title demo          # prints the session id
python3 lab/client/acpclient.py ... prompt ID "Write hello.txt" --follow  # shows the turn live; exit 0 end_turn, 4 any other stop
python3 lab/client/acpclient.py ... follow ID --after 0 [--json]          # message text streams; tool calls, plan, requests with option ids
python3 lab/client/acpclient.py ... answer ID a7 allow-once               # or --cancel; elicitation: --accept --content '{"k":"v"}' | --decline | --dismiss
python3 lab/client/acpclient.py ... list | show ID | cancel ID | mode ID MODE | config ID KEY VALUE | transcript ID | close ID | delete ID | files ID out.tar
```

Exit codes: 0 ok, 1 a request failed, 2 usage, 3 timeout, 4 the turn or session ended badly, 5 another phone controls the session (`--take-over`), 130 interrupted. The phone's own id (ACP.md section 3) is made once and kept in `~/.config/phone-based-agent/acp-client-id`.

Through the paired-phone bridge (`phonelink.py bridge`), the app is at `/v1/acp/...` and Linux mode at `/vm/v1/acp/...`: pass `--prefix /vm` for Linux mode. The bridge relays only the routes of the listener's allow-list (`phonelink.ROUTES`, compared route by route with `PhoneListener.allowed` in `test_phonelink.py`) and gives long-polls the deadline they need.

```sh
python3 -m unittest discover -s lab/client/tests -p 'test_fake_acp_agent.py' -v
python3 -m unittest discover -s lab/client/tests -p 'test_acpclient.py' -v
python3 -m unittest lab.client.tests.test_phonelink.AllowListTest lab.client.tests.test_phonelink.AcpThroughTheListenerTest   # needs JDK 17 and openssl
python3 -m unittest discover -s lab/client/tests -p 'test_acp_end_to_end.py' -v   # JDK 17, systemd-run --user; both backends through the listener
```
