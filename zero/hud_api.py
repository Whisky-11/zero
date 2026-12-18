"""hud_api.py — read-only HTTP handler for the Zero HUD.

Serves the static HUD from ui/ AND a small read-only API the HUD uses:
  GET /api/vault                      → JSON list of every memory + wiki file
  GET /api/vault/file?scope=&p=       → raw markdown of one file (path-sandboxed)
  GET /api/connections                → the OS topology graph + live-ish counts

Pure stdlib (no torch/whisper) so it runs under system python3 for a HUD-only
preview, and is also used by zero/hud.py in full voice mode. All reads are
sandboxed to two roots and to *.md — nothing else is reachable.
"""
from __future__ import annotations
import json
import os
import re
import urllib.parse
from http.server import SimpleHTTPRequestHandler

HOME = os.path.expanduser("~")


def _first_dir(*cands):
    """First candidate root that exists (cross-machine); fall back to cands[0]."""
    return next((p for p in cands if os.path.isdir(p)), cands[0])


def claude_project_slug(path: str) -> str:
    """Claude Code's per-project folder name: every non-alphanumeric char → '-'.
    e.g. C:\\Users\\me → C--Users-me ; /Users/me → -Users-me"""
    return re.sub(r"[^A-Za-z0-9]", "-", path)


# Roots are derived from the home dir (no hard-coded user names). Override with
# ZERO_MEMORY_DIR / ZERO_VAULT_DIR. Defaults resolve to the same locations the
# HUD always used: Claude Code's memory/ for the home "project", and the wiki/
# of the memory vault (Windows layout first, then macOS layout).
ROOTS = {
    "memory": os.environ.get("ZERO_MEMORY_DIR") or os.path.join(
        HOME, ".claude", "projects", claude_project_slug(HOME), "memory"),
    "vault": os.environ.get("ZERO_VAULT_DIR") or _first_dir(
        os.path.join(HOME, "projects", "claude-memory-vault", "wiki"),
        os.path.join(HOME, "Desktop", "projects", "calude code meomry", "wiki")),
}
# Set False (demo mode) to stop the HUD serving private memory/vault files.
VAULT_ENABLED = True

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}


def host_allowed(host: str | None, port: int) -> bool:
    """DNS-rebinding guard: the Host header must name this machine on our port."""
    if not host:
        return False
    host = host.strip().lower()
    if host.startswith("["):
        name, _, rest = host.partition("]")
        name += "]"
        hport = rest[1:] if rest.startswith(":") else ""
    else:
        name, _, hport = host.partition(":")
    if name not in _LOCAL_HOSTS:
        return False
    if hport == "":
        return port == 80
    return hport.isdigit() and int(hport) == int(port)


def allowed_origins(http_port: int) -> list[str]:
    return [f"http://127.0.0.1:{http_port}", f"http://localhost:{http_port}"]


def origin_allowed(origin: str | None, http_port: int) -> bool:
    """WebSocket Origin guard. No Origin header = local non-browser client (ok);
    a browser always sends one, so any other site is refused."""
    if origin is None:
        return True
    return origin.strip().lower() in allowed_origins(http_port)


UI_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui")


def _list_files():
    out = []
    for scope, root in ROOTS.items():
        if not os.path.isdir(root):
            continue
        for base, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for fn in files:
                if not fn.endswith(".md"):
                    continue
                ap = os.path.join(base, fn)
                rel = os.path.relpath(ap, root)
                try:
                    stt = os.stat(ap)
                except OSError:
                    continue
                # first non-empty, non-frontmatter line as a hint
                hint = ""
                try:
                    with open(ap, encoding="utf-8", errors="replace") as f:
                        infm = False
                        for ln in f:
                            s = ln.strip()
                            if s == "---":
                                infm = not infm
                                continue
                            if infm or not s or s.startswith("#"):
                                if s.startswith("# "):
                                    hint = s[2:]; break
                                continue
                            hint = s; break
                except OSError:
                    pass
                out.append({
                    "scope": scope,
                    "name": fn,
                    "path": rel.replace(os.sep, "/"),
                    "size": stt.st_size,
                    "mtime": int(stt.st_mtime),
                    "hint": hint[:120],
                })
    out.sort(key=lambda e: (-e["mtime"]))
    return out


def _read_file(scope, rel):
    root = ROOTS.get(scope)
    if not root:
        return None
    # sandbox: resolve and confirm it stays under the root, .md only
    ap = os.path.realpath(os.path.join(root, rel))
    if not ap.startswith(os.path.realpath(root) + os.sep) or not ap.endswith(".md"):
        return None
    if not os.path.isfile(ap):
        return None
    try:
        with open(ap, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


# the OS topology — structure is static; the UI lights nodes from /api/state (7717)
CONNECTIONS = {
    "nodes": [
        {"id": "ahmad", "label": "Ahmad", "group": "human", "x": 50, "y": 8},
        {"id": "zero", "label": "Zero — voice (ears/mouth)", "group": "zero", "x": 50, "y": 30},
        {"id": "bus", "label": "State bus  ~/.whisky-os-state", "group": "bus", "x": 50, "y": 54},
        {"id": "foundation", "label": "force-ai-foundation — eyes/hands", "group": "os", "x": 22, "y": 78},
        {"id": "memory", "label": "Memory + vault — brain", "group": "memory", "x": 78, "y": 78},
        {"id": "dream", "label": "dream cycle + audit fleet", "group": "os", "x": 22, "y": 95},
        {"id": "dash", "label": "dashboard :7717", "group": "os", "x": 50, "y": 78},
        {"id": "recall", "label": "graphify recall", "group": "memory", "x": 78, "y": 95},
    ],
    "edges": [
        ["ahmad", "zero", "speaks / hears"],
        ["zero", "bus", "reads status + inbox"],
        ["zero", "memory", "recalls"],
        ["foundation", "bus", "emit_event / emit_inbox"],
        ["dream", "foundation", "scans → findings"],
        ["dash", "bus", "renders"],
        ["memory", "recall", "graphify"],
        ["foundation", "memory", "encoded detectors ← lessons"],
    ],
}


class HudApiHandler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=UI_DIR, **kw)

    # NOTE: deliberately NO Access-Control-Allow-Origin. The HUD page is served
    # from this same origin, so it needs no CORS. A wildcard here would let ANY
    # website open in the browser fetch + read the private vault/memory files
    # cross-origin (data exfiltration). Without CORS the browser makes such a
    # cross-origin response opaque/unreadable, so contents stay protected.
    def _json(self, obj, code=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _text(self, s, code=200):
        body = s.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/markdown; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def parse_request(self):  # every method passes through here
        if not super().parse_request():
            return False
        port = self.server.server_address[1]
        if not host_allowed(self.headers.get("Host"), port):
            self.send_error(403, "Forbidden host")
            return False
        return True

    def do_GET(self):  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path.startswith("/api/vault") and not VAULT_ENABLED:
            return self._text("vault disabled (demo mode)", 404)
        if parsed.path == "/api/vault":
            return self._json({"files": _list_files()})
        if parsed.path == "/api/vault/file":
            q = urllib.parse.parse_qs(parsed.query)
            scope = (q.get("scope") or [""])[0]
            rel = (q.get("p") or [""])[0]
            content = _read_file(scope, rel)
            if content is None:
                return self._text("not found / not allowed", 404)
            return self._text(content)
        if parsed.path == "/api/connections":
            return self._json(CONNECTIONS)
        return super().do_GET()

    def log_message(self, *a):  # quiet
        pass
