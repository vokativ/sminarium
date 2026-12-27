"""A stand-in for a model API, for testing Mistral Vibe on a device without a sign-in and without spending quota.

It answers the OpenAI-style chat endpoints Vibe's generic provider uses: the first request of a conversation gets one `bash` tool
call (the command it was started with), a request that carries the tool's result gets the closing text "All done.". Standard
library only; the log of what Vibe sent (tool names, roles, the tool result) is in `server.log_lines`.

    server = FakeModel(command="echo hello > answer.txt")
    server.start()          # 127.0.0.1:<server.port>
    ...                     # adb reverse tcp:<port> tcp:<port> makes it reachable from the device
    server.stop()
"""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_COMMAND = "echo hello > answer.txt && ls && git --version && rg --version | head -1 && python3 --version"


class FakeModel:
    def __init__(self, command=DEFAULT_COMMAND, port=0):
        self.command = command
        self.log_lines = []
        self.tool_results = []   # the content of every tool message Vibe sent back: what its bash tool really printed
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, status, value):
                body = json.dumps(value).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                outer.log_lines.append(f"GET {self.path}")
                self._json(200, {"object": "list", "data": [{"id": "fake-model", "object": "model"}]})

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                messages = request.get("messages", [])
                tools = [t.get("function", {}).get("name") for t in request.get("tools", [])]
                done = any(m.get("role") == "tool" for m in messages)
                outer.tool_results.extend(str(m.get("content")) for m in messages if m.get("role") == "tool")
                outer.log_lines.append(f"POST {self.path} model={request.get('model')} stream={request.get('stream')} roles={[m.get('role') for m in messages]} "
                                       f"bash_tool={'bash' in tools} tool_result={done}")
                call = {"index": 0, "id": "call12345", "type": "function", "function": {"name": "bash", "arguments": json.dumps({"command": outer.command})}}
                usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
                if not request.get("stream"):
                    message = {"role": "assistant", "content": "All done."} if done else {"role": "assistant", "content": None, "tool_calls": [call]}
                    self._json(200, {"id": "c1", "object": "chat.completion", "created": int(time.time()), "model": "fake-model", "usage": usage,
                                     "choices": [{"index": 0, "message": message, "finish_reason": "stop" if done else "tool_calls"}]})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()

                def event(delta, finish=None, with_usage=None):
                    chunk = {"id": "c1", "object": "chat.completion.chunk", "created": int(time.time()), "model": "fake-model",
                             "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
                    if with_usage:
                        chunk["usage"] = with_usage
                    self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
                    self.wfile.flush()
                if done:
                    event({"role": "assistant", "content": "All done."})
                    event({}, "stop", usage)
                else:
                    event({"role": "assistant", "tool_calls": [call]})
                    event({}, "tool_calls", usage)
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, name="fake-model", daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
