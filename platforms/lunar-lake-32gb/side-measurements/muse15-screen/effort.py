"""Single-client Pi smoke relay. Log only request metadata; never rewrite the payload."""
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import json


class Relay(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.server.ordinal += 1
        record = {"ordinal": self.server.ordinal}
        upstream = http.client.HTTPConnection("127.0.0.1", 8081, timeout=600)
        started = False
        try:
            self.connection.settimeout(30)
            if self.path != "/v1/chat/completions" or self.headers.get("Transfer-Encoding"):
                raise ValueError("unexpected route or framing")
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 16 * 1024 * 1024:
                raise ValueError("invalid body length")
            body = self.rfile.read(size)
            if len(body) != size:
                raise ValueError("short body")
            data = json.loads(body)
            effort = data.get("reasoning_effort")
            limit = data.get("max_completion_tokens", data.get("max_tokens"))
            record.update(effort=effort if effort in ("high", "medium", "low") else "other/missing",
                          limit=limit if type(limit) is int else None)
            if effort != "high" or limit != 8192:
                raise ValueError("unexpected Pi settings")
            upstream.request("POST", self.path, body, {"Content-Type": "application/json"})
            response = upstream.getresponse()
            record["status"] = response.status
            self.send_response(response.status)
            self.send_header("Content-Type", response.getheader("Content-Type", "application/json"))
            self.send_header("Connection", "close")
            self.end_headers()
            started = True
            while chunk := response.read1(65536):
                self.wfile.write(chunk)
            record["complete"] = True
        except Exception as exc:
            record["error"] = type(exc).__name__
            if not started:
                self.send_error(502, "Pi smoke relay failed")
        finally:
            upstream.close()
            print(json.dumps(record), flush=True)


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 8080), Relay) as server:
        server.ordinal = 0
        server.serve_forever()
