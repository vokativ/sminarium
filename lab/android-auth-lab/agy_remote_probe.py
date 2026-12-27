#!/usr/bin/env python3
"""Observe the Antigravity adapter's initial ACP command list on the tablet.

    scripts/tablet python3 lab/android-auth-lab/agy_remote_probe.py --output <new>.jsonl

Creates and deletes one agy session. Sends no prompt, answers no permission
requests and does not enable Remote Control. No model turns or model quota
expected. Does not test whether Remote Control actually works.
"""
import argparse
import json
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "client"))
import acp_suite  # noqa: E402
import runner_common  # noqa: E402
from acpclient import AcpClient, ApiError  # noqa: E402


def remote_control_in_list(event):
    """True/False for an advertised list, or None if this is not a list update."""
    update = acp_suite.update_of(event)
    commands = update.get("availableCommands")
    if update.get("sessionUpdate") != "available_commands_update" or not isinstance(commands, list):
        return None
    return any(isinstance(command, dict) and str(command.get("name", "")).lstrip("/") == "remote-control"
               for command in commands)


def observe(client, session_id):
    """Look from the start so a command list sent during session creation is not missed."""
    deadline = time.monotonic() + 30
    cursor = 0
    saw_list = False
    while (left := deadline - time.monotonic()) > 0:
        page = client.events(session_id, after=cursor, wait=min(left, 5))
        if page.get("gap"):
            return "incomplete_event_stream"
        for event in page["events"]:
            if event["seq"] != cursor + 1:
                return "incomplete_event_stream"
            cursor = event["seq"]
            if event.get("kind") == "host" and (event.get("event") or {}).get("type") == "oversized_event_omitted":
                return "incomplete_event_stream"
            listed = remote_control_in_list(event)
            if listed is True:
                return "advertised"
            saw_list |= listed is False
        if page.get("state") == "failed":
            return "session_failed"
    return "not_in_observed_lists" if saw_list else "no_command_list_observed"


def record(out, task, result, **counts):
    # Callers supply fixed result labels and counts, never event or error text.
    out.write(json.dumps({"task": task, "result": result, **counts}) + "\n")
    out.flush()
    print(f"agy_remote_probe: {task}: {result}")


def run(client, out):
    interrupted = False
    try:
        session = client.create("agy", title="PBA agy capability probe")
        result = observe(client, session["id"])
        record(out, "remote_control_advertisement", result)
    except KeyboardInterrupt:
        interrupted = True
        result = "interrupted"
        record(out, "remote_control_advertisement", result)
    except ApiError as error:
        result = "host_request_failed"
        record(out, "remote_control_advertisement", result,
               http_status=error.status if isinstance(error.status, int) else None)
    except (OSError, ValueError):
        result = "probe_failed"
        record(out, "remote_control_advertisement", result)
    finally:
        deleted = None
        try:
            outcome = client.delete_made()
            deleted = len(outcome["deleted"])
            cleanup = "failed" if outcome["left"] else "complete"
        except KeyboardInterrupt:
            interrupted = True
            cleanup = "interrupted"
        record(out, "cleanup", cleanup, deleted=deleted,
               remaining=len(client.made()), unconfirmed_creates=client.unconfirmed())
    if interrupted:
        return 130
    completed = result in ("advertised", "not_in_observed_lists", "no_command_list_observed")
    return 0 if completed and cleanup == "complete" else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", required=True, help="a new JSONL results file")
    parser.add_argument("--url", default="http://127.0.0.1:8766")
    parser.add_argument("--token-file", default="~/.config/phone-based-agent/app/jobserver-token")
    args = parser.parse_args(argv)
    runner_common.install_termination_handlers()  # SIGTERM and SIGHUP take the same cleanup path as Ctrl-C.
    try:
        client = AcpClient(args.url, token_file=args.token_file)
    except (OSError, ValueError):
        print("agy_remote_probe: check --url and --token-file", file=sys.stderr)
        return 2
    try:
        out = open(args.output, "x", encoding="utf-8")
    except OSError:
        print("agy_remote_probe: --output must be a writable new file", file=sys.stderr)
        return 2
    with out:
        try:
            acp_suite.AdbHooks(args.url).setup()
        except (acp_suite.Unavailable, runner_common.AdbError, OSError):
            record(out, "tablet_setup", "failed")
            print("agy_remote_probe: use scripts/tablet with the tablet connected", file=sys.stderr)
            return 2
        except KeyboardInterrupt:
            return 130
        return run(client, out)


if __name__ == "__main__":
    sys.exit(main())
