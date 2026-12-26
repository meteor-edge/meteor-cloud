"""A stand-in for the data API's POST /v1/messages (contracts/data-plane-v1.md).

Accepts every message, appends it as one JSON line to /out/messages.jsonl and answers like
the data API. Of the sign-in it checks only that the token is $EXPECTED_TOKEN.
Standard library only.
"""

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

OUT = "/out/messages.jsonl"
AUTHORIZATION = f"Bearer {os.environ['EXPECTED_TOKEN']}"


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        if self.path != "/v1/messages" or self.headers.get("Authorization") != AUTHORIZATION:
            self.send_response(404 if self.path != "/v1/messages" else 401)
            self.end_headers()
            return
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
        messages = body.get("messages", [])
        # One write per batch, so a reader sees whole lines (the test also skips a partial last one).
        with open(OUT, "a", encoding="utf-8") as out:
            out.write("".join(json.dumps(message) + "\n" for message in messages))
        answer = {
            "results": [
                {"index": i, "id": m.get("id") or f"generated-{i}", "status": "accepted"}
                for i, m in enumerate(messages)
            ]
        }
        data = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args) -> None:
        pass


ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
