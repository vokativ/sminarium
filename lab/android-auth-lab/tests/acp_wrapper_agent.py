"""The fake ACP agent behind a thin wrapper, for the tests of tests/test_acp_round4_s3.py that need the adapter to misbehave in ways the fake agent has no
switch for. Same command line as lab/client/tests/fake_acp_agent.py; what it adds comes from the environment:

  ACP_WRAP_STDERR_BYTES   write this many bytes to stderr before anything else (more than a pipe holds): an adapter that does so blocks until somebody reads it
  ACP_WRAP_DELAY          seconds to wait before forwarding a request whose method is in ACP_WRAP_DELAY_METHODS (comma separated)
  ACP_WRAP_HOLD_DIR       a directory: while the file `hold` exists in it, a session/resume or session/load request is not forwarded; the file `held` is
                          created when one is waiting, and the request goes on when the file `release` exists

Not shipped.
"""
import json
import os
import pathlib
import signal
import subprocess
import sys
import time

FAKE = pathlib.Path(__file__).resolve().parents[3] / "lab/client/tests/fake_acp_agent.py"


def main():
    flood = int(os.environ.get("ACP_WRAP_STDERR_BYTES", "0"))
    delay = float(os.environ.get("ACP_WRAP_DELAY", "0"))
    delayed = set(filter(None, os.environ.get("ACP_WRAP_DELAY_METHODS", "").split(",")))
    hold = os.environ.get("ACP_WRAP_HOLD_DIR")
    if flood:
        line = b"wrapper noise " + b"x" * 1000 + b"\n"
        written = 0
        while written < flood:
            sys.stderr.buffer.write(line)
            sys.stderr.buffer.flush()
            written += len(line)
    command = [sys.executable, str(FAKE), *sys.argv[1:]]
    if not (delayed and delay) and not hold:
        os.execv(sys.executable, command)
    child = subprocess.Popen(command, stdin=subprocess.PIPE)

    def end(*_):
        child.kill()
        os._exit(0)

    signal.signal(signal.SIGTERM, end)
    signal.signal(signal.SIGINT, end)
    for raw in sys.stdin.buffer:
        method = None
        try:
            method = json.loads(raw).get("method")
        except (ValueError, AttributeError):
            pass
        if method in delayed:
            time.sleep(delay)
        if hold and method in ("session/resume", "session/load") and os.path.exists(os.path.join(hold, "hold")):
            pathlib.Path(hold, "held").touch()
            while not os.path.exists(os.path.join(hold, "release")):
                time.sleep(0.05)
        try:
            child.stdin.write(raw)
            child.stdin.flush()
        except (BrokenPipeError, OSError):
            break
    try:
        child.stdin.close()
    except OSError:
        pass
    child.wait()


if __name__ == "__main__":
    main()
