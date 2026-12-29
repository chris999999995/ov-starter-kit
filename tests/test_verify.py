import json
import os
import subprocess
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


class Endpoint(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        state = self.server
        state.calls.append(self.command)
        response = {"status": "ok"}
        if self.path == "/health":
            response["healthy"] = state.fault != "health"
        elif "/write" in self.path:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state.content = body["content"]
        elif "/read" in self.path:
            response["result"] = "wrong" if state.fault == "read" else state.content
        elif self.command == "DELETE" and state.fault == "delete":
            response = {"status": "error", "message": "private response"}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(response).encode())

    do_POST = do_DELETE = do_GET


class Verify(unittest.TestCase):
    def run_check(self, fault):
        with HTTPServer(("127.0.0.1", 0), Endpoint) as server:
            server.fault = fault
            server.calls = []
            thread = threading.Thread(target=server.serve_forever, args=(0.02,))
            thread.start()
            try:
                result = subprocess.run(["bash", "scripts/verify.sh"], text=True,
                    env={"PATH": os.environ["PATH"], "OV_KEY": "test-only",
                         "OV_URL": f"http://127.0.0.1:{server.server_port}"},
                    capture_output=True, timeout=10)
            finally:
                server.shutdown()
                thread.join()
            self.assertNotIn("private response", result.stdout + result.stderr)
            self.assertEqual(result.returncode, int(bool(fault)), result.stderr)
            self.assertEqual(server.calls, ["GET"] if fault == "health" else
                             ["GET", "POST", "POST", "GET", "DELETE"])

    def test_success(self):
        self.run_check("")

    def test_health_stops_writes(self):
        self.run_check("health")

    def test_read_failure_still_cleans_up(self):
        self.run_check("read")

    def test_cleanup_failure_fails_deployment(self):
        self.run_check("delete")

    def test_local_default(self):
        config = json.loads(Path("templates/ov.conf.example").read_text())
        self.assertEqual(config["server"]["host"], "127.0.0.1")
