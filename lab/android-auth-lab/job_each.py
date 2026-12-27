#!/usr/bin/env python3
"""job_each: one job per harness through the app's job API (JobServer), like lab/linux-vm/agentd/tests/live/each.py.

    scripts/tablet python3 lab/android-auth-lab/job_each.py --output <new-file>.jsonl [--harness codex ...]
        [--url http://127.0.0.1:8766] [--token-file ~/.config/phone-based-agent/app/jobserver-token]

Each job gets numbers.txt with two random integers and must write their product, computed with a shell command, to
product.txt. PASS: the job exited by itself with 0, did not time out, and product.txt in its work directory (read
from the /files archive, never unpacked) holds the product and nothing else. A job the script gives up on (a failed
poll, not finished within 15 minutes, or Ctrl-C) is cancelled and recorded as ERROR. Uses one run of each harness's quota.
Needs `adb forward tcp:8766 tcp:8766` and the server started (docs/JOB_API.md "Where the app's JobServer differs").
"""
import argparse
import json
import pathlib
import random
import sys
import tarfile
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "client"))
from jobclient import JobClient  # noqa: E402

# Owner decision D65 (16 November 2026): Oh My Pi is paused, not deleted. A harness named here is in no default run and is not a --harness
# choice; re-enable it by emptying the set.
PAUSED_HARNESSES = {"omp"}
HARNESSES = [name for name in ["codex", "claude", "agy", "pi", "omp", "vibe"] if name not in PAUSED_HARNESSES]
PROMPT = ("Read the two integers in numbers.txt, compute their product with a shell command, and write only the "
          "product to a new file named product.txt. Then reply DONE.")


MAX_PRODUCT = 64  # bytes; product.txt must hold only the product


def product_of(client, job_id):
    """product.txt from the job's /files archive (read, never unpacked), whitespace stripped: the whole file, or
    "<N bytes>" if it is larger than MAX_PRODUCT (never a prefix; PR #16 review R4-2). None if it is missing."""
    with tempfile.TemporaryDirectory() as tmp:
        path = pathlib.Path(tmp, "work.tar")
        client.download(job_id, str(path))  # checks that the archive is complete
        with tarfile.open(path, "r:") as tar:
            for member in tar:
                if member.name == "./product.txt" and member.isfile():
                    if member.size > MAX_PRODUCT:
                        return f"<{member.size} bytes>"
                    return tar.extractfile(member).read().decode("utf-8", "replace").strip()
    return None


def stop(client, job_id):
    """Cancel a job this run gave up on, so it cannot start later and spend quota; returns its final state, or None
    if that could not be confirmed within 60 s."""
    try:
        client.cancel(job_id)
        return client.wait(job_id, limit=60)["state"]
    except Exception:
        return None


class Interrupted(Exception):
    """Ctrl-C (or another BaseException) during a job: the job was cancelled as far as possible; line says how."""

    def __init__(self, line):
        super().__init__(line.get("job"))
        self.line = line


def run_one(client, harness, limit=900):
    """One job; returns its result line. A submit that fails raises (no job id is known). Anything that fails after
    it, a wait past limit included, cancels the job and gives result ERROR (PR #16 review R4-1); an interruption does
    the same, then raises Interrupted so that no further job is submitted (R5-1)."""
    a, b = random.randint(1000, 9999), random.randint(1000, 9999)
    line = {"harness": harness, "expected": a * b, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    line["job"] = client.submit(harness, PROMPT, timeout=600, files={"numbers.txt": f"{a} {b}\n".encode()})
    try:
        job = client.wait(line["job"], limit=limit, poll=3)
        got = product_of(client, line["job"])
    except BaseException as error:
        final = stop(client, line["job"])
        line.update(result="ERROR", error=f"{type(error).__name__}: {error}", state_after_cancel=final)
        if final is None:
            line["note"] = "cancel not confirmed: check the server's queue"
        if isinstance(error, Exception):
            return line
        line.setdefault("note", "interrupted; run stopped")
        raise Interrupted(line) from error
    ok = job["state"] == "exited" and job.get("exit") == 0 and job.get("timed_out") is False and job.get("stray_processes_killed") == 0 and got == str(a * b)
    line.update(result="PASS" if ok else "FAIL", got=got,
                **{k: job.get(k) for k in ("state", "exit", "timed_out", "seconds", "stray_processes_killed", "error")})
    if not ok:
        line["log_tail"] = job.get("log_tail", "")[-1500:]
    return line


def harness_name(name):
    """argparse type of --harness: a paused harness is refused with the reason, any other name goes on to `choices`."""
    if name in PAUSED_HARNESSES:
        raise argparse.ArgumentTypeError(f"{name.upper()} is paused (owner decision D65), so it is not run; re-enable it by emptying PAUSED_HARNESSES in job_each.py")
    return name


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--url", default="http://127.0.0.1:8766")
    parser.add_argument("--token-file", default="~/.config/phone-based-agent/app/jobserver-token")
    parser.add_argument("--harness", action="append", type=harness_name, choices=HARNESSES, help="default: all five (OMP is paused, D65)")
    parser.add_argument("--output", required=True, help="JSONL file to append results to")
    args = parser.parse_args()
    client = JobClient(args.url, token_file=args.token_file)
    harnesses, passed = args.harness or HARNESSES, 0
    for harness in harnesses:
        try:
            line = run_one(client, harness)
        except Interrupted as stopped:
            line = stopped.line
        except KeyboardInterrupt:  # during the submit: whether a job was queued is unknown
            line = {"harness": harness, "result": "ERROR", "error": "interrupted during submit",
                    "note": "a job may be queued that this run cannot identify; check the server's queue"}
        except Exception as error:
            # Without a reply the server may still have queued the job, which this run cannot identify: stop here.
            line = {"harness": harness, "result": "ERROR", "error": f"submit failed: {type(error).__name__}: {error}",
                    "note": "a job may be queued that this run cannot identify; check the server's queue"}
        passed += line["result"] == "PASS"
        print(json.dumps(line), flush=True)
        with open(args.output, "a") as handle:
            handle.write(json.dumps(line) + "\n")
        if "note" in line:
            break
    print(f"{passed}/{len(harnesses)} passed", file=sys.stderr)
    return 0 if passed == len(harnesses) else 1


if __name__ == "__main__":
    sys.exit(main())
