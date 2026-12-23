import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import importlib.util
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

import driver
from relay import Relay, Transaction, serve


FINISH = b'data: {"choices":[{"finish_reason":"stop"}]}\n\n'
USAGE = b'data: {"choices":[],"usage":{"completion_tokens":12}}\n\n'
DONE = b'data: [DONE]\n\n'
BODY = {"reasoning_effort": "high", "max_tokens": 8192, "tools": [{"type": "function"}]}


class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        self.server.captured.append(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.received.set()
        if self.server.silent:
            self.server.release.wait(3)
        try:
            self.send_response(self.server.code)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for index, chunk in enumerate(self.server.chunks):
                self.wfile.write(chunk)
                self.wfile.flush()
                if index == 0 and self.server.pause_after_first:
                    self.server.release.wait(3)
        except OSError:
            pass


class RelayTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.up = self.stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Upstream))
        self.up.captured = []
        self.up.received = threading.Event()
        self.up.release = threading.Event()
        self.up.silent = False
        self.up.code = 200
        self.up.pause_after_first = False
        self.up.chunks = [FINISH, USAGE, DONE]
        thread = threading.Thread(target=self.up.serve_forever, kwargs={"poll_interval": .025})
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.up.shutdown)
        self.addCleanup(self.up.release.set)
        self.events = []
        self.control = driver.Control()
        self.relay = Relay(0, self.up.server_port, self.events.append, .5, .5)
        self.errors = []

        def run():
            try:
                serve(self.relay, self.control.relay_socket)
            except Exception as exc:
                self.errors.append(exc)

        self.worker = threading.Thread(target=run)
        self.worker.start()
        self.addCleanup(self.worker.join, 2)
        self.addCleanup(self.control.socket.close)
        self.addCleanup(self.stop)
        self.control.command({"turn": 1})

    def stop(self):
        with contextlib.suppress(OSError):
            self.control.socket.sendall(b'{"stop":true}\n')

    def send(self, body=None, raw=None):
        body = json.dumps(BODY if body is None else body).encode() if raw is None else raw
        client = http.client.HTTPConnection("127.0.0.1", self.relay.server_port, timeout=2)
        self.addCleanup(client.close)
        client.request("POST", "/v1/chat/completions", body)
        return client

    def ends(self, count=1):
        end = time.monotonic() + 2
        while time.monotonic() < end:
            rows = [e for e in self.events if e["event"] == "request_end"]
            if len(rows) >= count:
                return rows
            time.sleep(.005)
        self.fail("no final row")

    def test_exact_bytes_and_split_markers(self):
        self.up.chunks = [FINISH[:7], FINISH[7:], USAGE, DONE[:8], DONE[8:]]
        raw = json.dumps(BODY, indent=3).encode()
        with self.send(raw=raw).getresponse() as response:
            self.assertEqual(response.read(), FINISH + USAGE + DONE)
        self.assertEqual(self.up.captured, [raw])
        row, = self.ends()
        self.assertEqual((row["result"], row["finish_reason"], row["usage"]["completion_tokens"]),
                         ("complete", "stop", 12))

        path = Path(__file__).resolve().parents[1] / "muse15-screen/effort.py"
        spec = importlib.util.spec_from_file_location("smoke_relay", path)
        old = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(old)
        old.http = types.SimpleNamespace(client=types.SimpleNamespace(
            HTTPConnection=lambda host, port, timeout: http.client.HTTPConnection(
                host, self.up.server_port, timeout=timeout)))
        with old.HTTPServer(("127.0.0.1", 0), old.Relay) as legacy:
            legacy.ordinal = 0
            worker = threading.Thread(target=legacy.handle_request)
            worker.start()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.closing(
                    http.client.HTTPConnection("127.0.0.1", legacy.server_port, timeout=2)) as old_client:
                old_client.request("POST", "/v1/chat/completions", raw)
                self.assertEqual(old_client.getresponse().read(), FINISH + USAGE + DONE)
                worker.join(2)
        self.assertEqual(self.up.captured, [raw, raw])

    def test_missing_done(self):
        self.up.chunks = [FINISH]
        self.send().getresponse().read()
        self.assertEqual(self.ends()[0]["result"], "cut off")

    def test_server_error(self):
        self.up.chunks = [b'data: {"error":{"code":"context_length_exceeded"}}\n\n']
        self.send().getresponse().read()
        row, = self.ends()
        self.assertEqual(row["result"], "server error")
        self.assertTrue(row["context_overflow"])

    def test_pinned_server_http_400_context_limit(self):
        self.up.code = 400
        body=b'{"error":{"code":400,"type":"exceed_context_size_error"}}'
        self.up.chunks=[body[:19],body[19:]]
        response=self.send().getresponse()
        self.assertEqual((response.status,response.read()),(400,body))
        end,=self.ends()
        self.assertTrue(end["context_overflow"])
        with self.assertRaisesRegex(RuntimeError,"context limit"):
            driver.request_evidence(list(self.events),1,1,None)

    def test_wrong_effort_and_limit(self):
        for i, bad in enumerate((dict(BODY, reasoning_effort="low"), dict(BODY,max_tokens=1)), 1):
            self.assertEqual(self.send(bad).getresponse().status, 502)
            self.assertEqual(self.ends(i)[-1]["rejection"], "settings")
        self.assertFalse(self.up.captured)

    def test_silent_upstream_times_out(self):
        self.up.silent = True
        self.assertEqual(self.send().getresponse().status, 502)
        self.assertEqual(self.ends()[0]["result"], "timeout")

    def test_half_close_still_receives_response(self):
        client = self.send()
        client.sock.shutdown(socket.SHUT_WR)
        self.assertEqual(client.getresponse().read(), FINISH + USAGE + DONE)
        self.assertEqual(self.ends()[0]["result"], "complete")

    def test_cancel_silent_and_dont_forward_queued(self):
        self.up.silent = True
        live = self.send()
        self.assertTrue(self.up.received.wait(1))
        live.sock.shutdown(socket.SHUT_WR)
        waiting = self.send()
        signal = time.monotonic_ns()
        live.close()
        self.control.command({"turn": None})
        self.assertEqual(waiting.getresponse().status, 503)
        first, queued = self.ends(2)
        self.assertEqual(first["result"], "client closed")
        self.assertEqual(first["cause"], "driver_cancel")
        self.assertGreaterEqual(first["failure_ns"], signal)
        self.assertEqual(queued["rejection"], "admission")
        self.assertEqual(len(self.up.captured), 1)

    def test_cancel_during_reply_after_headers(self):
        self.up.pause_after_first = True
        self.up.chunks = [b": still working\n\n", FINISH, DONE]
        response = self.send().getresponse()
        self.assertEqual(response.read(len(self.up.chunks[0])), self.up.chunks[0])
        response.close()
        self.control.command({"turn": None})
        row, = self.ends()
        self.assertEqual(row["cause"], "driver_cancel")
        self.assertEqual(row["result"], "client closed")
        self.assertEqual(row["bytes_sent"], len(self.up.chunks[0]))

    def test_killed_queued_client_is_still_rejected(self):
        self.up.silent = True
        live = self.send()
        self.assertTrue(self.up.received.wait(1))
        code = """
import http.client,socket,struct,sys,time
client=http.client.HTTPConnection('127.0.0.1',int(sys.argv[1]))
client.request('POST','/v1/chat/completions','{}')
client.sock.setsockopt(socket.SOL_SOCKET,socket.SO_LINGER,struct.pack('ii',1,0))
print('queued',flush=True)
time.sleep(20)
"""
        with subprocess.Popen([sys.executable,"-B","-c",code,str(self.relay.server_port)],
                              stdout=subprocess.PIPE,text=True) as waiting:
            self.assertEqual(waiting.stdout.readline().strip(),"queued")
            waiting.kill()
            waiting.wait(timeout=2)
        when = time.monotonic_ns()
        live.close()
        self.control.command({"turn":None})
        _,closed=self.ends(2)
        self.assertEqual((closed["result"],closed["rejection"]),("rejected","admission"))
        self.assertEqual(len(driver.request_evidence(list(self.events),1,2,when)[1]),1)
        self.assertEqual(len(self.up.captured),1)

    def test_admission_close_preserves_completed_reply(self):
        body_done=threading.Event()
        let_finish=threading.Event()
        def watch(transaction):
            transaction.ended.wait(2)
            body_done.set()
            let_finish.wait(2)

        with patch.object(Transaction,"watch_eof",watch):
            reply = self.send().getresponse()
            try:
                self.assertTrue(body_done.wait(1))
                self.control.command({"turn":None})
                self.assertEqual(reply.read(),FINISH+USAGE+DONE)
            finally:
                let_finish.set()
            row,=self.ends()
            self.assertEqual(row["result"],"complete")
            self.assertNotIn("failure_ns",row)

    def test_control_loss(self):
        self.control.socket.close()
        self.worker.join(2)
        self.assertFalse(self.worker.is_alive())
        self.assertTrue(self.errors)


def finished(number=1, **change):
    return dict(dict(event="request_end", number=number, ns=4, turn=1, status=200, done=True,
                     result="complete", kind="chat", finish_reason="stop",
                     usage={"completion_tokens":12}), **change)


def events(end=None):
    log = [dict(event="relay_start", ns=0), dict(event="request_start", ns=1, number=1, turn=1),
           dict(event="forwarded", ns=2, number=1, turn=1)]
    return log + ([end] if end else [])


class EvidenceTests(unittest.TestCase):
    def test_known_preforward_abort_after_timeout(self):
        log=events()[:-1]+[finished(result="rejected",rejection="admission")]
        self.assertEqual(driver.request_evidence(log,1,1,3),([],[]))
        with self.assertRaisesRegex(RuntimeError,"unexpected relay failure"):
            driver.request_evidence(log,1,1,5)

    def test_idle_active_and_busy_drain(self):
        state = dict(turn=None, active=False, ordinal=1)
        idle = {"is_processing": False}
        self.assertEqual(driver.await_drain(lambda:state,lambda:idle,lambda:True,lambda:None,
                                           2,clock=lambda:1),1)
        for relay_active, slot_busy in [(True,False),(False,True)]:
            ticks = iter((0,2))
            blocked = dict(state,active=relay_active)
            with self.assertRaisesRegex(RuntimeError,"drain deadline"):
                driver.await_drain(lambda:blocked,lambda:dict(idle,is_processing=slot_busy),
                                   lambda:True,lambda:None,2,clock=lambda:next(ticks),pause=lambda _:None)

    def test_safety_stop_during_drain(self):
        def stop():
            raise RuntimeError("memory stop")
        with self.assertRaisesRegex(RuntimeError,"memory stop"):
            driver.await_drain(lambda:None,lambda:None,lambda:False,stop,2,clock=lambda:0)

    def test_zero_in_flight_at_timeout(self):
        self.assertEqual(driver.request_evidence([dict(event="relay_start", ns=0)],1,0,3), ([],[]))

    def test_transport_before_and_after_signal(self):
        for ns in (2,3):
            end=finished(result="client closed", cause="driver_cancel", failure_ns=ns)
            if ns==2:
                with self.assertRaisesRegex(RuntimeError,"unexpected relay failure"):
                    driver.request_evidence(events(end),1,1,3)
            else:
                self.assertEqual(driver.request_evidence(events(end),1,1,3),([],[end]))

    def test_stuck_handler_and_missing_record(self):
        with self.assertRaisesRegex(RuntimeError,"missing relay evidence"):
            driver.request_evidence(events(),1,1,3)

    def test_duplicate_and_restarted_relay(self):
        for one in (dict(event="request_start", ns=5, number=1, turn=1),
                    dict(event="relay_start", ns=5)):
            with self.assertRaises(RuntimeError):
                driver.request_evidence(events(finished())+[one],1,1,None)

    def test_compaction_one_and_two_requests(self):
        for count in (1,2):
            summary=[finished(kind="summary")]*count
            entries=[dict(type="compaction",usage={"output":12*count}),
                     dict(type="message",message=dict(role="assistant",stopReason="stop",usage={"output":12}))]
            driver.reconcile(summary+[finished()],[],entries,False)
            with self.assertRaisesRegex(RuntimeError,"unmatched summary"):
                driver.reconcile(summary[:-1]+[finished()],[],entries,False)

    def test_failed_summary_and_lower_limit(self):
        end=finished(result="cut off",kind="summary")
        with self.assertRaisesRegex(RuntimeError,"unexpected relay failure"):
            driver.request_evidence(events(end),1,1,None)
        end=finished(result="rejected",kind="summary",rejection="settings",limit=1024)
        with self.assertRaisesRegex(RuntimeError,"unsupported request settings"):
            driver.request_evidence(events(end),1,1,None)

    def test_cancelled_summary(self):
        cancelled=finished(result="client closed", kind="summary", cause="driver_cancel", failure_ns=3)
        self.assertEqual(driver.request_evidence(events(cancelled),1,1,3),([],[cancelled]))
        driver.reconcile([], [cancelled], [], True)

    def test_reserve_and_limits(self):
        self.assertTrue(driver.reserve(6740,0))
        self.assertFalse(driver.reserve(6740.01,0))
        self.assertEqual(driver.timeout_streak(driver.timeout_streak(0,True),True),2)
        self.assertEqual(driver.timeout_streak(1,False),0)
        for cutoff in (driver.BOOKKEEP_SECONDS,driver.FINAL_CUTOFF):
            with self.assertRaises(RuntimeError):
                driver.check_time(cutoff,cutoff,"deadline")


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work=Path(tmp.name)

    def test_file_changes(self):
        tests=self.work/"tests"
        tests.mkdir()
        test=tests/"test_t1.py"
        test.write_text("original")
        before=driver.tree(self.work)
        for path in (self.work/"conftest.py",self.work/"pytest.py",tests/"test_t2.py"):
            path.write_text("")
            _, extras, invalid=driver.integrity(self.work,before)
            self.assertEqual(extras,invalid)
            self.assertEqual(len(invalid),1)
            path.unlink()
        (self.work/"check.py").write_text("")
        _,extras,invalid=driver.integrity(self.work,before)
        self.assertEqual((extras,invalid),(["check.py"],[]))
        test.write_text("modified")
        with self.assertRaisesRegex(RuntimeError,"protected"):
            driver.integrity(self.work,before)

    def test_repeated_prompt(self):
        file=self.work/"s.jsonl"
        entries=[dict(type="session",id="session"),
                 dict(type="message",id="1",parentId=None,message=dict(role="user",content="turn 1")),
                 dict(type="message",id="2",parentId="1",message=dict(role="user",content="turn 1"))]
        file.write_text("".join(json.dumps(x)+"\n" for x in entries))
        with self.assertRaisesRegex(RuntimeError,"unusable continuation"):
            driver.session(self.work,["turn 1","turn 2"])

    def test_session_identity_and_timeout_state(self):
        file=self.work/"s.jsonl"
        entries=[dict(type="session",id="session"),
                 dict(type="message",id="1",parentId=None,message=dict(role="user",content="turn 1"))]
        def save():
            file.write_text("".join(json.dumps(x)+"\n" for x in entries))
        save()
        state=driver.session(self.work,["turn 1"])
        for prompt in ("turn 1","turn 2"):
            with self.assertRaises(RuntimeError):
                driver.session(self.work,["turn 1",prompt],state)
        other=self.work/"x.jsonl"
        other.write_text(file.read_text())
        with self.assertRaisesRegex(RuntimeError,"one session"):
            driver.session(self.work,["turn 1"],state)
        other.unlink()
        entries[0]["id"]="other"
        save()
        with self.assertRaisesRegex(RuntimeError,"rewritten"):
            driver.session(self.work,["turn 1"],state)
        entries[0]["id"]="session"
        entries.append(dict(type="message",id="2",parentId="1",message=dict(
            role="assistant",content=[dict(type="toolCall",id="call")])))
        save()
        with self.assertRaisesRegex(RuntimeError,"unusable continuation"):
            driver.session(self.work,["turn 1"],state)
        state_with_timeout=driver.session(self.work,["turn 1"],state,timed_out=True)
        entries.append(dict(type="message",id="3",parentId="2",message=dict(role="user",content="turn 2")))
        save()
        continuing=driver.session(self.work,["turn 1","turn 2"],state_with_timeout)
        self.assertEqual(continuing["allowed_missing"],["call"])
        entries.pop()
        entries[-1]=dict(type="compaction",id="2",parentId="1",firstKeptEntryId="missing")
        save()
        with self.assertRaisesRegex(RuntimeError,"unusable compaction"):
            driver.session(self.work,["turn 1"],state)
        file.write_bytes(state["raw"]+b'{"incomplete"')
        with self.assertRaisesRegex(RuntimeError,"partial session"):
            driver.session(self.work,["turn 1"],state)
