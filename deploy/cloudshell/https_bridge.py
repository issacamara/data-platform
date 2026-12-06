#!/usr/bin/env python3
"""Plain-HTTP front for a local HTTPS tunnel so Cloud Shell Web Preview can open it.

usage: https_bridge.py LISTEN_PORT BACKEND_PORT [HOST_HEADER]
"""
import http.client, re, ssl, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

listen, backend = int(sys.argv[1]), int(sys.argv[2])
host = sys.argv[3] if len(sys.argv) > 3 else None
ctx = ssl._create_unverified_context()  # shortcut: demo certs are self-signed, upgrade if the tunnel ever leaves localhost
SKIP_REQ = {"connection", "accept-encoding"}
SKIP_RESP = {"transfer-encoding", "connection", "content-length"}


class Bridge(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def handle_any(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        headers = {k: v for k, v in self.headers.items() if k.lower() not in SKIP_REQ}
        if host:
            headers["Host"] = host  # NiFi rejects Host values missing from its proxy allow-list
        conn = http.client.HTTPSConnection("localhost", backend, context=ctx)
        conn.request(self.command, self.path, body, headers)
        resp = conn.getresponse()
        data = resp.read()
        self.send_response(resp.status)
        for k, v in resp.getheaders():
            if k.lower() in SKIP_RESP:
                continue
            if k.lower() == "location":
                v = re.sub(r"^https?://[^/]+", "", v)  # keep redirects on the preview host
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = handle_any


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", listen), Bridge).serve_forever()
