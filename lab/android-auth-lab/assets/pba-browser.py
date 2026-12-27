"""pba-browser: look at a web page from an agent's task on this device (docs/BROWSER.md, D77).

The page opens in the app's own browser (Android's WebView, never on screen). Commands:

  pba-browser shot <file|https-url> [-o out.png] [--width 390] [--height 844] [--desktop] [--wide] [--full]
      A picture (PNG) of the page; --full: the whole page, cut into tiles of at most 1500 px high (out-1.png, out-2.png, ...).
      Width in CSS pixels: 390 is a phone, 1280 a laptop (--desktop also sends a desktop user agent). --wide shows a page that has
      no viewport tag zoomed out, as a phone's Chrome does. Prints the files written; open them to look at the page.
  pba-browser text [<file|https-url>]       The page's visible text.
  pba-browser pdf  <file|https-url> -o out.pdf  A PDF of the whole page as drawn (A4 pages; pictures, so the text is not selectable).
  pba-browser snapshot [<file|https-url>]   The page's links, buttons and fields, each with a handle such as 3.12.
  pba-browser click <handle>                 Clicks that element of the open page.
  pba-browser fill <handle> <text>           Types text into that field (not password, hidden or file fields).

Without a file or address, a command works on the page already open. A file is opened from this task's folder; pages may load public
https resources (CDN scripts, fonts) but never addresses on this device or the local network. http is refused. Each task starts with a
fresh browser: no cookies or sign-ins carry over. While the user holds the page on their phone the command waits up to about 100 s, then exits 75 asking you to run it again.
"""
import json
import os
import socket
import sys
import time

USAGE = __doc__.split("\n\n", 1)[1]
TIMEOUT = 150  # the host bounds each step; this only stops a hung host from holding the agent forever
WAIT_LIMIT = 100  # seconds to wait while the user's phone holds the page (PBA_BROWSER_WAIT_SECONDS, 5..590); under agent tool timeouts


def parse(argv):
    if not argv or argv[0] in ("-h", "--help", "help"):
        return None
    cmd, rest = argv[0], argv[1:]
    req = {"cmd": cmd, "cwd": os.getcwd()}
    positional = []
    i = 0
    while i < len(rest):
        arg = rest[i]
        if arg in ("-o", "--out", "--width", "--height"):
            if i + 1 >= len(rest):
                raise ValueError(f"{arg} needs a value")
            value = rest[i + 1]
            if arg in ("-o", "--out"):
                req["out"] = os.path.abspath(value)
            else:
                try:
                    req[arg[2:]] = int(value)
                except ValueError:
                    raise ValueError(f"{arg} needs a number") from None
            i += 2
            continue
        if arg in ("--desktop", "--wide", "--full"):
            req[arg[2:]] = True
        elif arg.startswith("--") and len(arg) > 2:
            raise ValueError(f"unknown option {arg}")
        else:
            positional.append(arg)
        i += 1
    if cmd in ("shot", "text", "pdf", "snapshot"):
        if len(positional) > 1:
            raise ValueError("give one file or address")
        if positional:
            req["target"] = positional[0]
        if cmd == "shot" and "out" not in req:
            req["out"] = os.path.abspath(time.strftime("pba-shot-%Y%m%d-%H%M%S.png"))
        if cmd == "pdf" and "out" not in req:
            raise ValueError("pdf needs -o out.pdf")
    elif cmd == "click":
        if len(positional) != 1:
            raise ValueError("click needs one handle, such as 3.12 (from snapshot)")
        req["handle"] = positional[0]
    elif cmd == "fill":
        if len(positional) != 2:
            raise ValueError("fill needs a handle and the text")
        req["handle"], req["value"] = positional
    else:
        raise ValueError(f"unknown command {cmd}")
    return req


class PageBusy(Exception):
    """The user's phone held the page for the whole wait limit; the call was dropped before anything ran."""


def wait_limit(environ=None):
    """Seconds a call may wait while the host keeps it alive for a phone holding the page."""
    environ = os.environ if environ is None else environ
    test = environ.get("PBA_BROWSER_WAIT_TEST_SECONDS")  # tests only: any positive value
    if test is not None:
        try:
            if float(test) > 0:
                return float(test)
        except ValueError:
            pass
    try:
        value = int(environ.get("PBA_BROWSER_WAIT_SECONDS", ""))
    except ValueError:
        return WAIT_LIMIT
    return value if 5 <= value <= 590 else WAIT_LIMIT


def _limit_reached(sock):
    """The wait limit is reached while the host has only sent keep-alive spaces: one last look at what it wrote, without waiting for more.

    Returns the bytes found (the host admitted the call: carry on waiting) or raises PageBusy when there are none (the call was never admitted and will not be).
    Race-free on an AF_UNIX stream. The first look is a non-blocking read; a TAB the host wrote before it is found. When it finds nothing, shutdown(SHUT_RD) makes every later write
    of the host fail with EPIPE (Linux marks the peer's sending side shut), and the host drops a call whose TAB cannot be written, so nothing runs after this point. A TAB written between
    the first look and the shutdown is already queued (a Unix socket queues a write at once) and the second read returns it: the call started, and "Nothing was done" would be wrong,
    so that case is an error that says it may have run. Whatever order the host and this client run in, either exit 75 is true or the TAB is seen."""
    sock.settimeout(0)
    try:
        chunk = sock.recv(65536)
    except (BlockingIOError, socket.timeout):
        chunk = b""
    if chunk:
        sock.settimeout(TIMEOUT)
        return chunk
    try:
        sock.shutdown(socket.SHUT_RD)
        chunk = sock.recv(65536)
    except OSError:  # nothing queued (would block), or already disconnected
        chunk = b""
    if chunk:
        raise OSError("the call started just as the wait limit ended")
    raise PageBusy()


def call(req, path):
    limit = wait_limit()
    started = time.monotonic()
    began = False  # a TAB (or an answer byte) was read: the host admitted the call and runs it, so only TIMEOUT applies from here on
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(TIMEOUT)
    try:
        sock.connect(path)
        sock.sendall((json.dumps(req) + "\n").encode())
        data = b""
        while not data.endswith(b"\n"):
            waiting = bool(data) and not began  # only keep-alive spaces so far, no TAB and no answer byte
            chunk = None
            if waiting:
                left = limit - (time.monotonic() - started)
                if left > 0:
                    sock.settimeout(min(TIMEOUT, left))
                else:
                    chunk = _limit_reached(sock)
            if chunk is None:
                try:
                    chunk = sock.recv(65536)
                except socket.timeout:
                    if not waiting or time.monotonic() - started < limit:
                        raise
                    chunk = _limit_reached(sock)
            if not chunk:
                break
            if b"\t" in chunk or chunk.strip():
                began = True
                sock.settimeout(TIMEOUT)  # the wait limit no longer applies
            data += chunk
    finally:
        sock.close()
    if not data.strip():
        raise OSError("the browser closed the connection without an answer")
    return json.loads(data)


def show(req, answer):
    """The answer as plain text for the agent. Returns the exit status."""
    if not answer.get("ok"):
        print(f"pba-browser: {answer.get('error', 'failed')}", file=sys.stderr)
        return 1
    lines = []
    if answer.get("title") or answer.get("url"):
        lines.append(f"page: {answer.get('title', '')} ({answer.get('url', '')})")
    if answer.get("blocked"):
        lines.append(f"refused: {answer['blocked']} (only public https and this task's files are allowed)")
    cmd = req["cmd"]
    if cmd == "text":
        lines.append(answer.get("text", ""))
        if answer.get("truncated"):
            lines.append("[text cut off]")
    elif cmd == "snapshot":
        for el in answer.get("elements", []):
            kind = el["tag"] + (f"[{el['type']}]" if el.get("type") else "")
            extra = f" -> {el['href']}" if el.get("href") else ""
            lines.append(f"{el['handle']}  {kind}  {el.get('label', '')!r}{extra}{'  (disabled)' if el.get('disabled') else ''}")
        if not answer.get("elements"):
            lines.append("(no links, buttons or fields)")
    elif cmd in ("shot", "pdf"):
        files = answer.get("files", [])
        if cmd == "shot":
            note = f"{len(files)} picture(s), {answer.get('width_px')} px wide, page width {answer.get('css_width')} CSS px"
            if "page_css_height" in answer:
                note += f", page height {answer['page_css_height']} CSS px"
            lines.append(note + ". Open each file to look at it:")
        else:
            lines.append(f"PDF, {answer.get('pages')} page(s):")
        lines.extend(files)
        if answer.get("truncated"):
            lines.append("[page cut off: it is longer than pba-browser draws]")
    print("\n".join(lines))
    return 0


def main(argv):
    try:
        req = parse(argv)
    except ValueError as error:
        print(f"pba-browser: {error}\n\n{USAGE}", file=sys.stderr)
        return 2
    if req is None:
        print(USAGE)
        return 0
    path = os.environ.get("PBA_BROWSER_SOCKET")
    if not path:
        print("pba-browser: not available here (PBA_BROWSER_SOCKET is not set; it works only inside an agent's task in the app)", file=sys.stderr)
        return 1
    try:
        answer = call(req, path)
    except PageBusy:
        print("pba-browser: the user is using this page on their phone right now and will give it back. Nothing was done. "
              "This is not an error: run the same command again to keep waiting, and do not end your turn or give up on the task.",
              file=sys.stderr)
        return 75
    except (OSError, ValueError) as error:
        if req["cmd"] in ("click", "fill"):
            print(f"pba-browser: no answer from the browser ({error}); the {req['cmd']} may or may not have happened. Do not repeat it blindly: "
                  "look at the page first (`pba-browser text` or `pba-browser shot`).", file=sys.stderr)
        else:
            print(f"pba-browser: the browser did not answer ({error}). Try again once; if it fails again, use `pba-browser text` or tell the user.",
                  file=sys.stderr)
        return 1
    return show(req, answer)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
