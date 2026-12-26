"""PKI (client certificate) sign-in against a local HTTPS stand-in portal."""
from __future__ import annotations

import json
import shutil
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import webmap_service_report as w

pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")


def _cert(tmp, name, san=None):
    cmd = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
           "-keyout", str(tmp / f"{name}.key"), "-out", str(tmp / f"{name}.pem"), "-subj", f"/CN={name}"]
    if san:
        cmd += ["-addext", f"subjectAltName={san}"]
    subprocess.run(cmd, check=True, capture_output=True)
    return str(tmp / f"{name}.pem"), str(tmp / f"{name}.key")


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        path = self.path.split("?", 1)[0]
        body = {"error": {"code": 400, "message": "unknown"}}
        if path.endswith("/portals/self"):
            body = {"id": "ORG", "isPortal": True, "user": {"username": "pkiuser"}}
        elif path.endswith("/portals/self/servers"):
            body = {"servers": []}
        elif path.endswith("/search"):
            body = {"total": 0, "results": [], "nextStart": -1}
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture()
def https_portal(tmp_path):
    server_pem, server_key = _cert(tmp_path, "server", "IP:127.0.0.1")
    client_pem, client_key = _cert(tmp_path, "client")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(server_pem, server_key)
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_verify_locations(client_pem)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"https://127.0.0.1:{httpd.server_address[1]}/portal", server_pem, client_pem, client_key
    httpd.shutdown()
    httpd.server_close()


def test_pki_sign_in(https_portal, tmp_path, caplog):
    url, ca, cert, key = https_portal
    out = tmp_path / "out"
    base = ["--portal", url, "--ca-bundle", ca, "--out-dir", str(out), "--prefix", "r", "--format", "csv"]
    assert w.main(base + ["--auth", "pki", "--cert-file", cert, "--key-file", key]) == 0
    summary = (out / "r_summary.csv").read_text(encoding="utf-8-sig")
    assert "pkiuser" in summary
    # Without the certificate the portal can't be read.
    assert w.main(base + ["--auth", "none"]) == 2
