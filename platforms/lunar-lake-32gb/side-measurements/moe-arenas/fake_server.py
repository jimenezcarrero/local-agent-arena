"""A stand-in for llama-server in the offline tests. It loads no model.

It takes the real command line's port, seed and sampler, and plays a scripted
"model" that answers each prompt with one bash call and then a short text.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import sys
import threading
import time

PLAN = json.loads(open(os.environ["FAKE_PLAN"]).read())
ARGS = dict(zip(sys.argv[1:], sys.argv[2:]))
FAULTS = PLAN.get("faults", {})
SAMPLER = dict(temperature="--temp", top_p="--top-p", top_k="--top-k", min_p="--min-p",
               repeat_penalty="--repeat-penalty", presence_penalty="--presence-penalty",
               frequency_penalty="--frequency-penalty")
PARAMS = dict({k: float(ARGS[flag]) for k, flag in SAMPLER.items()}, seed=int(ARGS["--seed"]))
MARKER = ("Thinking effort level: {}<|end_message|>" if "inkling" in ARGS["--alias"]
          else "Reasoning effort is set to {}.")
LEVEL = {"high": "0.9", "low": "0.2"} if "inkling" in ARGS["--alias"] else {"high": "high", "low": "low"}
LOCK = threading.Lock()
SLOT = dict(id=0, n_ctx=int(ARGS["-c"]), speculative=ARGS["--spec-type"] != "none", is_processing=False)
SEEN = set()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, value, code=200):
        body = json.dumps(value).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self.reply(dict(status="ok"))
        elif self.path == "/props":
            self.reply(dict(default_generation_settings=dict(params=PARAMS)))
        elif self.path == "/slots":
            with LOCK:
                self.reply([SLOT])

    def event(self, delta=None, finish=None, **extra):
        choice = dict(index=0, delta=delta or {}, finish_reason=finish)
        row = dict(id="x", object="chat.completion.chunk", created=1, model="fake", choices=[choice], **extra)
        self.wfile.write(b"data: " + json.dumps(row).encode() + b"\n\n")
        self.wfile.flush()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/apply-template":
            level = "low" if "same_effort" in FAULTS else body["reasoning_effort"]
            return self.reply(dict(prompt=MARKER.format(LEVEL[level])))
        with open(os.environ["FAKE_PLAN"] + ".requests", "a") as out:
            print(json.dumps(body), file=out)
        messages = body["messages"]
        summary = not body.get("tools")
        texts = [m["content"] if isinstance(m["content"], str) else "".join(b.get("text", "") for b in m["content"])
                 for m in messages if m["role"] == "user"]
        turn = max((PLAN["prompts"].index(t) + 1 for t in texts if t in PLAN["prompts"]), default=0)
        acted = messages[-1]["role"] == "tool"
        fault = None if summary or acted else FAULTS.get(str(turn))
        if fault == "reject" and turn not in SEEN:
            SEEN.add(turn)
            return self.reply(dict(error=dict(code=500, message="template failed", type="server_error")), 500)
        if fault == "crash":
            os._exit(1)
        refused = fault == "refuse_in_slot" and turn not in SEEN
        with LOCK:
            params = dict(PARAMS, n_predict=body["max_completion_tokens"] if "max_completion_tokens" in body
                          else body["max_tokens"])
            if "wrong_seed" in FAULTS or refused and FAULTS.get("refused_seed"):
                params["seed"] += 1
            if "stale_slot" not in FAULTS:
                SLOT.update(id_task=SLOT.get("id_task", 0) + 2, params=params, is_processing=True,
                            n_prompt_tokens=100)
        if refused:
            SEEN.add(turn)
            with LOCK:
                SLOT["is_processing"] = False
            return self.reply(dict(error=dict(code=500, message="failed in the slot", type="server_error")), 500)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.answer(turn, summary, acted, fault)
        except OSError:
            pass
        finally:
            if fault != "stuck":
                with LOCK:
                    SLOT["is_processing"] = False

    def answer(self, turn, summary, acted, fault):
        while fault in ("hang", "stuck"):
            self.wfile.write(b":\n\n")
            self.wfile.flush()
            time.sleep(.05)
        if fault == "midstream" and turn not in SEEN:
            SEEN.add(turn)
            self.wfile.write(b'data: {"error":{"code":500,"message":"Failed to parse input","type":"server_error"}}\n\n')
            return
        self.event(dict(role="assistant", reasoning_content="thinking"))
        finish = "stop"
        if summary:
            self.event(dict(content="Summary of the work so far."))
        elif acted:
            self.event(dict(content="Done."))
        else:
            call = dict(index=0, id=f"call_{turn}_{SLOT.get('id_task')}", type="function",
                        function=dict(name="bash", arguments=json.dumps(dict(command=PLAN["commands"][turn - 1]))))
            self.event(dict(tool_calls=[call]))
            finish = "tool_calls"
        self.event(finish=finish)
        # Pi compacts on reported usage, so one large number is enough to trigger it.
        used = 60000 if acted and turn == PLAN.get("compact_after") else 2000
        usage = dict(prompt_tokens=used, completion_tokens=20, total_tokens=used + 20)
        self.wfile.write(b"data: " + json.dumps(dict(id="x", object="chat.completion.chunk", created=1, model="fake",
                                                     choices=[], usage=usage)).encode() + b"\n\ndata: [DONE]\n\n")


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(ARGS["--port"])), Handler).serve_forever()
