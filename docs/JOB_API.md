# Job API v1

The contract between a job server and its clients. Written 17 October 2026 (stream J, client part) from `lab/linux-vm/agentd/agentd.py` as it is on `main` (`0458009`); checked again on 18 October against `main` at `6f2aeec` (private PR #10, jobs run as the user `agent`).

- **Servers:** agentd in the Linux VM ([lab/linux-vm/README.md](../lab/linux-vm/README.md) "API"), and the app's `JobServer` for the regular-app backend (`lab/android-auth-lab/src/JobServer.java`, 18 October 2026, stream J; [differences](#where-the-apps-jobserver-differs)), so one client drives both.
- **Client:** [`lab/client/jobclient.py`](../lab/client/jobclient.py) (library and CLI).
- **Acceptance test for a server:** [`lab/client/conformance.py`](../lab/client/conformance.py), 13 checks against the server's test harness. A server conforms when all 13 pass.
- **ACP sessions** (multi-turn, streamed output, permission requests, cancel, revive) are a separate resource family on the same servers: [ACP.md](ACP.md). Jobs and this API do not change.

"Must" marks what a server has to do; "agentd:" notes say what agentd does where the contract leaves room or where agentd differs ([Differences](#where-agentd-differs-from-this-contract)).

## Transport and authentication

- Plain HTTP on loopback (agentd answers as HTTP/1.0 and closes each connection; clients must not rely on keep-alive). The app's `JobServer` **must** bind `127.0.0.1` only. agentd binds `0.0.0.0` inside the VM, whose only way in from Android is the Terminal app's port forwarder (`127.0.0.1:8765` on the Android side).
- Remote use from the user's daily phone (W6) goes through a separate authenticated channel to this local API, never by exposing this port on the network. The client refuses non-loopback hosts unless `allow_remote` is set, because the token would travel in clear text.
- **Every request** carries `Authorization: Bearer <token>`.
  - Wrong or missing token, or the right token under another scheme (`Basic <token>`): `401 {"error": "unauthorized"}`, and nothing else in the body.
  - Server without a usable token (missing, unreadable or blank): `503` for every request. An empty token must never match.
  - The comparison is constant-time. The token is never logged, echoed or put in an error message.
- **Every app on the Android device can open loopback ports.** The token is the only thing keeping other apps out, so it must be random (agentd: 128 bits or more, generated at install) and stored where only the server can read it (agentd: `/etc/agentd/token`, root-only; app: its private files).
- Clients do not follow redirects and ignore proxy variables (`http_proxy`, …): either could send the token somewhere else. This holds for every request that carries the token, including `conformance.py`'s probes that send it under a wrong scheme. Tests in `lab/client/tests/` cover both.

## Common rules

- Request and response bodies are JSON (UTF-8), except `/files`. A request body may be empty (read as `{}`). Request bodies over 64 MiB, and bodies that are not JSON, get `400`.
- Errors are `{"error": "<text for a person>"}` with status `400` (bad request), `401`, `404` (unknown path or job), `500` (the server could not do it; nothing changed), `501` (not available on this server: LAN protection on the app, see [Settings](#get-v1settings-and-post-v1settings)), `503` (refused for now). Methods other than GET and POST may get a non-JSON `501`.
- Job ids are 16 lowercase hex characters. Anything else in a job path is `404`; clients check the format before putting an id in a path.
- Times (`created`, `started`, `lan_guard.at`) are Unix seconds as numbers; `seconds` is wall time with 0.1 s resolution.

## Endpoints

### `GET /v1/health[?refresh=1]`

```json
{"ok": true,
 "harnesses": {"codex": "<first line of codex --version>", "claude": null, "...": "..."},
 "browser_cdp": "<browser version or null>",
 "settings": {"block_lan": false},
 "lan_guard": {"state": "off", "error": null, "inputs": {"...": "..."}, "at": 1792240000.0},
 "queue": 0,
 "uncontained_jobs": [],
 "service": {"always_on": true, "state": "ready", "...": "..."}}
```

- `harnesses`: every harness the server can run, with the first line of its `--version` output, or `null` if that failed. Cached for 5 minutes; `?refresh=1` probes again. A probe takes up to 20 s and all run in parallel; agentd stops waiting after 40 s.
- `browser_cdp`: the shared browser's version, or `null` when there is none (the app has no CDP browser: `null`).
- `lan_guard.state`: `on`, `off`, `unknown` or `none`; `error` is the last failure or `null`. `none` means the server has no LAN protection at all (the app, until its guard is built); `block_lan` is then always `false`. `inputs` and `at` are agentd's diagnostics (optional for other servers).
- `queue`: jobs waiting to start.
- `uncontained_jobs`: ids of jobs whose processes could not be confirmed stopped (see [Containment](#containment)).
- `service` (optional; the app only): the always-on service's status record, built when the request arrives (`always_on`, `state` `ready`/`working`/`starting`/`degraded`/`off`, why it was last off, what limits it, and the Linux mode watch: `linux_mode` `off`/`unknown`/`reachable`/`unreachable`, plus `linux_mode_since` and `linux_mode_failures` when it is not `off`; [ALWAYS_ON_SERVICE.md](ALWAYS_ON_SERVICE.md)). Clients must ignore keys they do not know, and the key is left out if the record cannot be built.

### `POST /v1/jobs`

Request: `{"harness": "codex", "prompt": "…", "timeout": 600, "files": {"in/numbers.txt": "<base64>"}}`. Reply: `201 {"id": "<16 hex>"}`.

- `harness` (required): one of the names in `/v1/health` `harnesses` (`codex`, `claude`, `agy`, `pi`, `vibe`), or `test-shell` in [test mode](#test-mode). Anything else: `400`. `omp` (Oh My Pi) is paused (D65, 16 November 2026): it is not listed in `/v1/health` `harnesses` and a request that names it is answered like any unknown harness, `400`, with an error text saying OMP is paused; the same holds for `/v1/accounts` and `/v1/logins`. Which command line and model each name runs is the server's choice (agentd: its `HARNESSES` table). While everything is testing, both servers use each provider's cheapest model; a client cannot choose one yet (HARDENING_BACKLOG.md §22). `vibe` (Mistral Vibe) was added by D45 (2 November 2026); the same id is valid in `/v1/accounts` and `/v1/logins`.
- `prompt` (required): a non-empty string. A server may append its own instructions for real harnesses (agentd adds a note about the shared browser), never for test harnesses.
- `timeout`: whole seconds as a JSON number, default 600, clamped to 10–3600. Not a number: `400` (agentd also takes numeric strings and truncates fractions).
- `files`: name → standard base64 (RFC 4648 §4, padded). Names are relative POSIX paths; subdirectories are created. A name that is absolute or leads outside the work directory (`../x`, `a/../../x`): `400`, and no job is created. Undecodable data: `400`.
- `503` while LAN protection is on but the guard is not confirmed on (agentd only: the app has no LAN protection and never refuses a job for it; [Settings](#get-v1settings-and-post-v1settings)).
- The job starts with its work directory holding exactly the input files, owned by the job's user.

**`Idempotency-Key`** (since 25 October 2026; both servers; `draft-ietf-httpapi-idempotency-key-header-07` names the header and the `422` and `409` answers, an expired individual draft). A phone that loses the `201` must be able to ask again without a second job, which would spend quota.

- Request header `Idempotency-Key: "<key>"` (quotes optional): 16 to 64 characters of `[A-Za-z0-9_-]`, random, one per user action. Any other value, or the header twice: `400`. Without the header the endpoint behaves as before.
- A created job records its key and the SHA-256 of the exact request body bytes in its own directory (`jobs/<id>/idempotency`, written whole or not at all), under the lock that creates it, before the `201` is sent. A `400`, `500` or `503` records nothing, so a corrected retry with the same key works.
- Same key, same body bytes: `200 {"id": "<the first job's id>", "replayed": true}`, no new job and no new directory. Same key, other bytes (also the same JSON written differently): `422 {"error": "that Idempotency-Key was used for a different request"}`. Same key while the first request is still being handled: `409 {"error": "the first request with this key is still being handled; ask again"}`. The key is reserved as soon as the request's headers are read, before the body, and released when the request ends without making a job (a `400`, `500` or `503`, or a connection cut off mid-body); a server behind a proxy that reads a whole body first (the phone listener's bridge) sees the request only when it is complete.
- Records last 24 hours from the job's creation and survive a restart: at start a server reads them from the job directories. After a restart the replay returns the old id and `GET /v1/jobs/<id>` is `404`, which a client reports as unknown; a job is never started a second time. After 24 hours a key is forgotten.
- Clients resend the same key and body on a timeout or connection error and never retry a request older than one hour. `jobclient.py`'s `submit` sends a fresh key on every call and takes `idempotency_key=` for a retry. `conformance.py`'s `idempotency` check covers replay, mismatch, concurrent, a refused request leaving no record, and a cut-off one; the restart behaviour has a test per server (`test_jobserver.py`, `test_client.py`).

### `GET /v1/jobs/<id>`

```json
{"id": "f1be6f2597d4236b", "harness": "test-shell", "state": "exited", "timeout": 600,
 "created": 1792244695.19, "started": 1792244695.19, "exit": 3, "timed_out": false, "seconds": 0.0,
 "stray_processes_killed": 1, "log_tail": "hi\n"}
```

| Field | Present | Meaning |
|---|---|---|
| `id`, `harness`, `state`, `timeout` (after clamping), `created`, `log_tail` | always | `log_tail`: the last 4000 bytes of the job's combined stdout and stderr, decoded as UTF-8 with replacement; may start mid-line; `""` before the job starts |
| `started` | once it started | |
| `exit`, `timed_out`, `seconds`, `stray_processes_killed` | once a job that ran is over (a job refused at the front of the queue has only `seconds: 0`) | `exit`: the harness's exit code; a negative `-N` means killed by signal N where the server can tell (agentd). `stray_processes_killed`: processes still running in the job's containment after the harness ended, killed then; `null` if that could not be determined |
| `error` | `failed` jobs | why |

**States.** `queued` → `running` → `exited` | `cancelled` | `failed`; also `queued` → `cancelled`. A job refused when it reaches the front of the queue (agentd: LAN protection on and the guard not confirmed; either server: the harness cannot be started) ends `failed`. The last three are final and never change. A server must set the final state only after every other field is in place, so a client that stops polling at a final state never reads a partial result (backlog §9.6).
- `exited`: the harness ended, by itself or at its timeout (`timed_out: true`).
- `cancelled`: stopped through `/cancel`, or cancelled before it started (then without `started` or `exit`).
- `failed`: the job could not be run or contained (see `error`).

**A job passed** when `state` is `exited`, `exit` is `0` and `timed_out` is `false`, and the client's own check of the files holds (the auth lab's PASS rule: verifiers check files, never the agent's words).

### `GET /v1/jobs/<id>/files`

The job's work directory as a tar stream: `200`, `Content-Type: application/x-tar`, no `Content-Length`, connection closed at the end.

- Member names start with `./`. Symbolic links are stored as links, never followed; the archive is made with the job user's rights (agentd runs `tar` as the job user, `agent` since private PR #10).
- The stream ends with tar's end-of-archive marker (two zero blocks). Without `Content-Length`, a connection that drops looks like a normal end, and Python's `tarfile` reads an archive cut inside a header as a shorter valid one. So the client treats a stream without the marker after the last member as an error, and keeps nothing.
- Available in every state. While the job runs, it is a snapshot that may be inconsistent.
- **The archive is made from a directory an agent controls.** It can hold links to anywhere (`/etc`), any names and any sizes. `jobclient.py` does not unpack it: it downloads it (within a size and time limit) and checks only that it is complete, with a walk of the headers that accepts the forms GNU tar writes for a work directory. That walk is not a safety check for unpacking. Unpacking safely is an open point below; until then, inspect an archive with `tar -tvf` before unpacking it anywhere that matters.

### `POST /v1/jobs/<id>/cancel`

Reply `200 {"id": "…", "state": "…"}`:
- a queued job: `cancelled` at once; it never starts;
- a running job: `cancelling`; the server stops it ([Containment](#containment)) and the job ends `cancelled`;
- a finished job: its final state, unchanged.

### `GET /v1/settings` and `POST /v1/settings`

`GET` → `{"block_lan": false}`. `POST {"block_lan": false}` → `200` with the settings now saved. A missing key keeps the current value. A key that is not a JSON boolean: `400`.

- `block_lan` is LAN protection: on, jobs cannot reach private, link-local or CGNAT addresses (agentd: [agent-lan-guard](../lab/linux-vm/README.md); app: a local `VpnService` firewall, not built yet, HARDENING_BACKLOG.md §6). **It is off by default in both backends** (owner decision of 19 October 2026, D18; the app's job server side built 20 October 2026, agentd's default is `false` from now on). Existing agentd installs keep their saved `block_lan`.
- **A server without LAN protection** (`lan_guard.state` is `none`: the app, until its guard exists) always reports `block_lan: false`, saves nothing, and never refuses a job because of LAN protection. `POST {"block_lan": true}` there is `501 {"error": "LAN protection is not available yet on this backend"}` and changes nothing; `POST {"block_lan": false}` is `200` and does nothing. `jobclient.py` raises the `501` as `ApiError`.
- If the guard cannot be changed or the setting cannot be saved: `500 {"error": "…", "settings": <unchanged>}`. The live rules and the saved setting stay the same as before the call.
- **Fail closed (agentd, while `block_lan` is `true`).** While `block_lan` is `true` and the guard is not confirmed `on`, `POST /v1/jobs` gets `503` and a queued job that reaches the front ends `failed`. The server re-applies the guard by itself (agentd: every 60 s) and accepts jobs again once it is on.

## Containment

What a server guarantees about a job's processes. agentd uses one systemd scope (cgroup) per job; the app's `JobServer` uses `ProcessSupervisor` with a process group and session marker per job (HARDENING_BACKLOG.md §9).

- One job runs at a time, first in first out. Clients must not rely on this staying so, but may rely on a queued job not starting before the one before it ends.
- At its end, timeout or cancel, everything the job started is stopped, including processes that called `setsid` or double-forked: SIGTERM, then SIGKILL after a grace period (agentd: 10 s). Stopped and killed processes are counted in `stray_processes_killed`.
- A process that survives SIGKILL (for example, stuck in uninterruptible I/O) does not hold up the queue: after a further grace period (agentd: 15 s) the job ends `failed`, its id is listed in `uncontained_jobs`, and the next job starts. The id leaves the list once its processes are confirmed gone.

## Test mode

- A server in test mode adds the harness `test-shell`: the prompt runs as a POSIX shell script (`bash -c` in agentd) in the work directory, with `setsid`, `pgrep`, `ln`, `mkdir` and `sleep` available. `conformance.py` needs it.
- Test mode must need an action only the device owner can take (agentd: a root-only systemd runtime drop-in, gone after a reboot; the app: a debug build). Without it, `test-shell` is `400` like any unknown harness.
- On the workstation: `lab/client/tests/workstation_agentd.py` runs agentd unchanged in test mode under the systemd user manager ([lab/client/README.md](../lab/client/README.md)).

## Where agentd differs from this contract

Found while writing it and in review (round 4 items checked against the workstation agentd); none breaks this client. Each is for a later agentd change (stream owners decide; not in this PR, which does not touch agentd).

1. `POST /v1/settings` coerces `block_lan` with Python's `bool()`, so `"false"` (a string) turns protection **on**. It errs on the safe side; the contract asks for a JSON boolean and `400` otherwise.
2. Base64 decoding is lenient: characters outside the alphabet are dropped silently. Bad padding is `400`.
3. Job records live in memory: after an agentd restart every earlier id is `404`, though the work directories stay on disk in `/var/lib/agentd/jobs/`. A client that gets `404` for an id it created must report the outcome as unknown.
4. Nothing is ever deleted: job directories accumulate. There is no retention rule or delete endpoint yet, so a client that retires a task from its own board must keep the host job id: the id is the only handle to the job's files (the board's rules are in DECISIONS.md D43).
5. A bare token without the `Bearer ` scheme is accepted (agentd strips an optional `Bearer ` prefix). The token is still required; `Basic <token>` is refused.
6. A JSON body that is not an object (`[]`, `1`, `"x"`) on `POST /v1/jobs` or `/v1/settings` makes the handler raise: the connection closes with no reply instead of `400`. Nothing is created or changed. `conformance.py` checks only that such a body is never accepted.
7. `timeout` accepts numeric strings (`"30"`) and truncates fractions (`12.9` → 12) instead of `400`.

## Where the app's `JobServer` differs

The app's server (`JobServer.java`, with `JobSessions.java` running each job as a `SessionRunner` session) follows the contract; where it leaves room, or where the app has no counterpart yet:

1. **Port 8766** on `127.0.0.1` (8765 is the Terminal app's forwarder to agentd). Started by the always-on service when Always on is on (nothing to run; the service binds it after the startup sweep), or by the lab activity: `adb shell am start -n com.vokativ.phoneagent.authlab/.AuthLabActivity --es action jobserver [--es test_mode 1]`. **The server lives as long as the app process:** there is no stop; turning Always on off stops the service, and the server stays bound until Android ends the process. Jobs are not started before the startup sweep has finished (they stay `queued`). Reach it from the workstation with `scripts/tablet adb forward tcp:8766 tcp:8766`.
2. **Token:** 64 hex characters (256 bits) made on first start in the app's private `files/jobserver/token`. To copy it to the workstation without printing it: `scripts/tablet adb exec-out run-as com.vokativ.phoneagent.authlab cat files/jobserver/token > ~/.config/phone-based-agent/app/jobserver-token` (mode 0600). Every harness runs under the app's UID, so a job can read the token (backlog §7).
3. **No LAN guard yet** (backlog §6; D18, built for the app on 20 October 2026). LAN protection is off and cannot be turned on: jobs always run, `settings` is `{"block_lan": false}`, `lan_guard` is `{"state": "none", "error": null}`, and `POST /v1/settings` with `block_lan: true` is `501` with the error text of [Settings](#get-v1settings-and-post-v1settings) (`false` is `200`, nothing is saved). A `settings.json` left by an older build in `files/jobserver/` is never read. `conformance.py` accepts state `none`, and `--toggle-settings` then checks the `501` and that nothing changed instead of switching. A job already running is never affected.
4. **Versions** in `/v1/health` are the packaged ones from `build-provenance.json` (for example `0.163.0`), not a `--version` run: a probe process would be inside the next job's sweep (`ProcessSupervisor` stops every process of the app). `?refresh=1` changes nothing.
5. **One session at a time, shared with the lab activity.** A job waits in the queue (`queued`) while an activity session (sign-in, `run_suite.py`) runs, and the activity refuses to start one while a job runs. The activity's `action=cancel` also cancels a running job.
6. **Containment** is the lab's (backlog §9 "Lab fix"): at the end, on cancel or timeout, every process of the app's UID except the app is stopped (SIGTERM, SIGKILL after 3 s). `stray_processes_killed` counts processes still alive after the harness ended. Survivors make the job `failed` and list it in `uncontained_jobs` until none of those PIDs exists. `exit` is Java's `exitValue()`: a process killed by signal N reports 128 + N, not -N.
7. **Strict input** where agentd is lenient (its differences 1, 2, 5, 6, 7): `block_lan` must be a JSON boolean (a valid `true` is still `501`, difference 3), base64 must be padded and in the alphabet, `timeout` must be a number (fractions truncated), a bare token without `Bearer ` is `401`, and a body that is not a JSON object is `400`. File names are normalised (`a/./b`, `d/../e` are accepted inside the work directory); two names for the same file, or a name under a file, are `400`.
8. **Records and files:** job records live in memory (agentd point 3); work directories stay in `files/jobserver/jobs/<id>/work`, and each job's output in its session directory `files/sessions/<stamp>-<harness>-job-<id>/` (no retention yet, agentd point 4).
9. **Test mode** (`test-shell`, run with the toolset's `bash -c`) is on only after an `action=jobserver` intent with `test_mode=1`, which only the adb shell can send (the activity needs `DUMP`); it is kept in memory only. The always-on service's start never changes it.
10. **`/files`** is written in Java (POSIX ustar, PAX records for names or link targets over 100 bytes), not by `tar`; sockets, devices and FIFOs are left out, as is an entry that disappears during the walk. Any other entry the app cannot read (mode 000) ends the stream without the end-of-archive marker, so the client rejects the archive. The walk does not follow links, but a running job that swaps a directory for a link between the listing and the descent can make it read through the link; that gives the job nothing it cannot already read (same UID, backlog §7). A job that swaps a file for a FIFO between the listing and the open can leave one handler thread blocked in `open(2)` (Java cannot open without blocking); 16 such swaps stop the server until the app restarts. A job running as the app's UID can stop the app outright anyway; the product server should open with `O_NONBLOCK` and check the opened file's type (private PR #16 review R6-1). Every connection is closed after 60 s (`/files`: one hour).
11. **agy's own limit:** for a job, agy runs with `--print-timeout` set to the job's timeout plus 30 s, so the job's timeout decides (`timed_out: true`); the lab's own tasks keep 300 s. agentd does the same since 19 October 2026 (`PRINT_TIMEOUT` in each job's `run.sh`; `vm_suite.py`'s tasks keep 300 s), so this is no longer a difference.

## Open points for the app's `JobServer`

- **LAN protection before the `VpnService` exists: decided, built for the app (owner decisions of 18 and 19 October 2026, D18).** The 18 October fail-closed rule is gone: no LAN protection by default in either mode. The app's `JobServer` accepts jobs and reports `lan_guard: none` (since 20 October 2026); agentd's `block_lan` defaults to `false`. The app's real LAN guard (a `VpnService` firewall) stays in HARDENING_BACKLOG.md §6, §14.
- Durability of job records across app restarts (agentd point 3), and retention (point 4).
- How a W6 client gets the token: proposed answer, it does not. The daily phone reaches the app through a listener that holds the token and forwards a fixed list of paths ([PHONE_CLIENT.md](PHONE_CLIENT.md) §2); a loopback client on the device still reads it from the app's private files.
- The server runs as long as the app process lives. The always-on service ([ALWAYS_ON_SERVICE.md](ALWAYS_ON_SERVICE.md)) keeps the process up between sessions; a Task Manager "Stop" or a low-memory kill ends it until the next boot, update or app open.
- **Unpacking a work-directory archive safely** on a client (taken out of private PR #7 on 18 October 2026, owner decision, after eight review rounds kept finding cases where a safety pre-check and Python's `tarfile` read an archive differently; PR7_REVIEW_TRIAGE.md rounds 6-8). Options recorded there: one parser that both checks and unpacks, or `tarfile` in a subprocess under OS limits.
- A foreground service must run while any job is queued or running (HARDENING_BACKLOG.md §10, stream R).
- Any app on the device can open connections to the port; 16 handler threads, a queue of 16 and the 60 s limit bound what that costs, but a local app can still keep the server busy.

## Sign-in routes (the app only; agentd answers `404`)

Built 25 October 2026 for the app's `JobServer.java` (implemented via `LoginFlows.java` and `JobSessions.java`). agentd answers `404` to these routes (Linux mode signs in the way a laptop does, D3).

- `GET /v1/accounts`: `{"accounts": [{"harness", "provider", "state": "signed_in"|"signed_out"|"unknown", "checked": <unix s or null>}]}`. An entry also has `"installed": false` when that agent was not downloaded to the device (the Google Play app only, [PLAY_MODULES.md](PLAY_MODULES.md) §0); absent means it is there, and a sign-in to a missing one is answered `400` with the sentence to show. A cache; it starts nothing. The device saves it (`files/jobserver/accounts.json`: only these four fields per harness), so it survives an app restart; a missing or damaged file leaves the accounts `unknown`. A sign-in or status check updates it, and so does a real job that ends `exited` with exit 0 and not timed out: that harness is then `signed_in`, checked now (and its provider is the one the job ran with, when the harness has one: a different stored provider is replaced, never kept signed in for another). Any other job outcome changes nothing.
- `POST /v1/logins {"harness", "provider", "action": "login"|"status"}` → `201 {"id": "<16 hex>"}`; `400` for an unknown harness or a missing provider; `409 {"error", "busy": "login"|"job"}` while another sign-in or a job runs (one session at a time under `AuthLabActivity.LOCK`). When a sign-in holds the device, the `409` also carries `"login": "<16 hex>"`, that sign-in's id (nothing else of it), so a client can cancel it (`POST /v1/logins/<id>/cancel`) and start again (12 November 2026, private issue #118 R3-02); a task gives `"busy": "job"` and no id.
- `GET /v1/logins/<id>` → `id`, `harness`, `provider`, `action`, `state` (`starting`, `waiting`, `finishing`, `done`, `failed`, `cancelled`, `timed_out`), `mode` (`device_code`, `paste_code`, `paste_url`, `open_link`), `link`, `links`, `code`, `needs_input`, `message` (a sentence the server wrote, never the harness's own text), `started`, `expires`. `done` for a login means the harness exited 0 and the automatic `status` check that follows says signed in.
- **`open_link` (harness `vibe`, `provider` null):** the client shows the one `link` and nothing else: `code` stays null and `needs_input` stays false (so no code to show and no paste box). The user opens the link on any device and signs in to Mistral. The server's `message` while `waiting` is "Open the link and sign in to Mistral. Nothing to paste back. Waiting for you, N minutes left." `POST /v1/logins/<id>/input` always answers `409 {"error": "this sign-in is not waiting for a code", "state"}`, because input is accepted only for `paste_code` and `paste_url`. The login ends by itself: when Vibe's own sign-in exits 0, the state goes `finishing` (the status check runs) and then `done`, and `GET /v1/accounts` shows `vibe` as `signed_in`. The other end states are the same as for every mode: `failed`, `cancelled` (`POST .../cancel`), `timed_out`. A client polls `GET /v1/logins/<id>` until a final state. A client that does not know a `mode` should show `link` and treat `needs_input` as the only sign that a paste box is wanted. Workstation test: `test_vibe_is_an_open_link_that_takes_no_input_and_ends_by_itself` in `lab/android-auth-lab/tests/test_logins.py` (a fake `vibe` script; no real Mistral sign-in has been run). `lab/client/jobclient.py` has no sign-in code and no mode list (it does not call `/v1/logins` or `/v1/accounts`), so it neither rejects nor knows `open_link`.
- **A login that shows nothing (11 November 2026, private issue #118 R2-18):** a `login` still `starting` after 90 seconds, with no link and no code, ends `failed` with the sentence "The sign-in did not start in time, so it was stopped. Start again." and its processes are stopped; a `status` action keeps its own 120 seconds. **Pi's ChatGPT login is `paste_url`** (the user copies the address the browser ends on, it starts with `http://127.0.0.1:1455`, and pastes it; `mode` of `harness` `pi` with provider `anthropic` stays `paste_code`).
- `POST /v1/logins/<id>/input {"text"}` (a code at most 2048 characters; an address, for `paste_url`, at most 64 KiB, a safety limit only: owner, 12 November 2026; one line, no control characters; only while `needs_input`): passes one pasted code or redirect URL to the harness. No reply of this API contains the text; the server's private session files may still hold an echo of it (PHONE_CLIENT.md §5.4). `POST /v1/logins/<id>/cancel` stops the session and answers `{id, state, stopped}` within about 5 seconds; `stopped` is true once the sign-in's processes are gone and the device is free. A client that wants to start another sign-in asks again until it is true (private PR #126's review round, 13 November 2026).
- `POST /v1/accounts/<harness>/logout {"confirm": "<harness>", "stop_tasks": false|true}` (built 23 November 2026, D74; [PHONE_CLIENT.md](PHONE_CLIENT.md) §5.6): removes that agent's sign-in **from this device only**; nothing is cancelled at the provider (D74, Q1). `confirm` must name the agent in the path (a seatbelt; the real confirmation is the phone's sheet). Codex, Claude Code and Antigravity: the app deletes the credential files itself (`SignOutFiles`, the paths of `Vault.CREDENTIALS`; no vendor command runs). Mistral Vibe: the app removes the `MISTRAL_API_KEY` binding of `.vibe/.env`, found with python-dotenv's grammar, and keeps every other byte. Pi: the app removes the `openai` entry of `auth.json` (always `openai`, the phone's only Pi provider) and keeps the others. No vendor process runs for any agent (Pi's own logout rewrote the file in place; Vibe's logout path rewrote `config.toml`). A rewrite goes to one fixed staging path next to its own file (`<file>.pba-signout-tmp`), created exclusively without following links, synced, renamed over the file, and the directory synced. The staging path is deleted in a finally, whether the rewrite worked or not. Only those two known paths (Pi's and Vibe's) are ever checked, with one no-follow lstat, at app start, at every admission once the startup sweep is confirmed (a session, a job, and each ACP adapter start), and by the vault's seal: nothing there passes, a regular file is unlinked; a directory, a link, a special file or a path whose type cannot be read is left in place and **blocks** every admission until a later check finds it gone. One check or one rewrite runs at a time, so a check never sees a rewrite's staging file. The block counts generations: a check lifts only the blocks set before it began. The status line ("agents not admitted: the sign-out staging path … is a directory, not a file …") is the local refusal's message and the startup record's `status`; over HTTP a refused sign-in or sign-out is the generic `503`, and a refused ACP start leaves the turn waiting. A failure at app start is retried by the ACP broker's retries and at the next app start (no admission runs before the startup sweep is confirmed). Nothing is listed, and no other agent's folder is touched. Deletes sync their directory. A link at a credential path or on the way to it, or a file that is not a regular file or cannot be parsed, is refused with nothing changed. Order: refuse while busy; write the cache **first** (`signed_out`, `checked` now); one session under the one-session gate with action `signout` (so the vault, when on, opens this agent first and seals after); then the same session proves the sign-in absent: no credential file (Pi: no `openai` entry; Vibe: no key line), with the vault on none in the newest sealed copy either, and no process of the session left. A status command's "not signed in" is not taken as proof (a crash says it too), so no status session runs; the device stays held from removal to the answer. The cache is written to disk before the session starts; if it cannot be written the answer is `503` and nothing runs. Answers: `200 {"harness", "provider", "state": "signed_out", "checked", "removed": true|false}` (`false`: nothing was there; a repeat is harmless); `400` unknown or paused harness, `confirm` mismatch, `stop_tasks` not a boolean; `409 {"error", "busy": "login"|"job"|"tasks"}` (`login` adds that sign-in's `login` id and `harness`; `tasks` adds `tasks`, the count of that agent's running or waiting conversation turns); `500 {"error": "Could not finish signing out."}` when the removal or the check failed, the account then `unknown`, never `signed_in` again; `503` with LoginFlows' `STORE` sentence when the sign-in store could not open before anything was removed (the cache as it was); a failure after the removal started is `500` and `unknown`. Deadlines: the route takes up to 180 s at the phone (`PhoneLink.LOAD_READ_MILLIS`), the listener (`loads`) and the job server (`LONG_OPERATION_SECONDS`); the session itself is limited to 60 s after up to 45 s for a task to stop. A phone that gets no answer says "Couldn't sign out fully. Check again.", never "nothing was changed". **A task of that agent** (owner, 23 November 2026, Q2): without `stop_tasks` the answer is `409 busy: tasks` and nothing changes; with `stop_tasks: true` the host first cancels that agent's running or waiting turns the way the phone's Stop does (`AcpSession` cancel: the turn and what is queued behind it, a pending question answered cancelled), waits up to 45 s for them to end, then signs out; another agent's tasks are never touched; a turn that does not end gives `409 busy: tasks` with nothing changed. The phone listener allows the route (app backend only); agentd answers `404`. The lab's `action=signout` adb extra is refused: only this route signs out.
- Sign-in records (the `<id>` of `/v1/logins/<id>`) live in memory: after a restart an id is `404`; the accounts cache above is not one of them. No tokens, files or harness output ever leave through these routes.

## Proposed (not implemented)

### Reserved, not proposed to be built: attachments (later; PHONE_CLIENT.md §5A)
- The bytes would come from `GET /v1/logins/<id>/attachments/<aid>` and `GET /v1/jobs/<id>/attachments/<aid>`, never from a harness's raw output; only `image/png` and `image/jpeg`, a size cap per image, re-encoded by the server. Nothing is built, and the phone listener does not forward these routes.

## What was tested (17–18 October 2026)

- `python3 -m unittest discover -s lab/client/tests -v`: 46 tests, all pass on the workstation (Arch Linux, Python 3.15.0, systemd user manager). 12 conformance checks plus checks that no job scope is left and that a failed check leaves no job behind, against agentd.py run unchanged in test mode; 2 LAN-guard failure tests; 30 client and launcher tests against a stub server or none. Review fixes: PR7_REVIEW_TRIAGE.md.
- `python3 -m unittest discover -s lab/linux-vm/agentd/tests`: 43 tests, all pass (agentd as on `main` at `6f2aeec`, with private PR #10's job user; this PR does not change agentd). The client tests above also pass against that agentd.
- **Not tested** (client part): `conformance.py` against agentd in the VM on the tablet (no tablet in that task). Real harnesses through `jobclient.py` (no quota used).

### The app's `JobServer` (18 October 2026, branch `job-api/server`)

- Workstation: `python3 -m unittest discover -s lab/android-auth-lab/tests -v`: 14 tests passed on 18 October 2026, among them `conformance.py`'s 12 checks against `JobServer.java` with `tests/StubJobRunner.java` (`sh -c`, contained by an environment marker), compiled with the auth lab's javac flags against `android.jar`. The others: loopback-only listener, 503 without a token, `test-shell` refused outside test mode, LAN protection on refuses jobs (replaced on 20 October 2026 by tests that jobs run with the default settings, `block_lan: true` is `501`, `lan_guard` is `none`, health has a `service` object only when the supplier gives one, and the worker survives an `Error`), strict input, name normalisation, PAX records for long names and link targets, a runner that cannot start a job, idle connections, (review R1-1) unreadable output that makes the download fail, and (review R4-1, R4-2, R5-1) `job_each.py` cancelling a job it gives up on or is interrupted in, and comparing the whole of `product.txt`.
- Tablet: `conformance.py` 12/12 against the app in test mode, then one job per harness 5/5 (head `d6699df`); conformance 12/12 again and the unreadable-output case on the final head `f96e971` (TOOL_TESTS.md "Job API in the app").
- **Tested on 21 October 2026 (APK `8c5e8d6d`, [ALWAYS_ON_SERVICE.md](ALWAYS_ON_SERVICE.md) §7):** job requests while the screen is off: four hourly `test-shell` jobs through `adb forward` to the loopback server during a 4 h screen-off soak, all accepted, finished and passed (a workstation client over USB, not a remote one). **Not tested:** a request body near 64 MiB on the device (memory), several clients at once on the device, an `uncontained_jobs` case on the device (no process survived SIGKILL).
