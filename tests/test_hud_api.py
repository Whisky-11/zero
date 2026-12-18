"""Origin / Host guards for the HUD (pure functions, stdlib only)."""
import http.client
import threading
import socketserver

from zero import hud_api
from zero.hud_api import HudApiHandler, claude_project_slug, host_allowed, origin_allowed


def test_origin_allowlist():
    assert origin_allowed(None, 9911)                        # local non-browser client
    assert origin_allowed("http://127.0.0.1:9911", 9911)
    assert origin_allowed("http://localhost:9911", 9911)
    assert not origin_allowed("https://evil.example", 9911)
    assert not origin_allowed("http://localhost:3000", 9911)  # other local app
    assert not origin_allowed("null", 9911)                  # file:// / sandboxed
    assert not origin_allowed("http://127.0.0.1:9911.evil.example", 9911)


def test_host_allowlist():
    assert host_allowed("127.0.0.1:9911", 9911)
    assert host_allowed("localhost:9911", 9911)
    assert host_allowed("[::1]:9911", 9911)
    assert not host_allowed("evil.example:9911", 9911)      # DNS rebinding
    assert not host_allowed("localhost.evil.example:9911", 9911)
    assert not host_allowed("127.0.0.1:8080", 9911)
    assert not host_allowed(None, 9911)
    assert not host_allowed("", 9911)


def test_claude_project_slug_matches_claude_code():
    assert claude_project_slug(r"C:\Users\someone") == "C--Users-someone"
    assert claude_project_slug("/Users/someone") == "-Users-someone"


def _serve():
    class S(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True
    srv = S(("127.0.0.1", 0), HudApiHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _get(port, path, host):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.putrequest("GET", path, skip_host=True)
    conn.putheader("Host", host)
    conn.endheaders()
    r = conn.getresponse()
    r.read()
    conn.close()
    return r.status


def test_http_server_rejects_foreign_host_header():
    srv = _serve()
    try:
        port = srv.server_address[1]
        assert _get(port, "/api/connections", f"127.0.0.1:{port}") == 200
        assert _get(port, "/api/connections", f"localhost:{port}") == 200
        assert _get(port, "/api/connections", f"evil.example:{port}") == 403
        assert _get(port, "/", "attacker.test") == 403
    finally:
        srv.shutdown()
        srv.server_close()


def test_vault_api_off_in_demo(monkeypatch):
    monkeypatch.setattr(hud_api, "VAULT_ENABLED", False)
    srv = _serve()
    try:
        port = srv.server_address[1]
        assert _get(port, "/api/vault", f"127.0.0.1:{port}") == 404
        assert _get(port, "/api/vault/file?scope=memory&p=MEMORY.md", f"127.0.0.1:{port}") == 404
    finally:
        srv.shutdown()
        srv.server_close()
