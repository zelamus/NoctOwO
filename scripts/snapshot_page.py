"""Save a dashboard page as a standalone HTML file with canned API data.

Usage:  .\\.venv\\Scripts\\python.exe scripts\\snapshot_page.py <port> <path> <out>

The page script polls its own endpoints with ``fetch``.  A file opened outside
the server cannot reach them, so this helper captures each JSON body once and
installs a small ``fetch`` shim before the page script runs.  The result looks
like the live page and needs no network.
"""

from __future__ import annotations

import contextlib
import json
import sys
import urllib.request
from pathlib import Path

ROUTES = {
    "/": ["/api/status", "/api/nav", "/api/analytics/summary?hours=24"],
    "/p/analytics": ["/api/analytics/summary?hours=24", "/api/nav"],
    "/p/giveaway": ["/api/giveaway", "/api/nav"],
    "/p/gambling": ["/api/gambling", "/api/nav"],
    "/p/logs": ["/api/logs?lines=40", "/api/nav"],
    "/p/maintenance": ["/api/updater", "/api/nav"],
    "/p/accounts": ["/api/accounts", "/api/nav"],
    "/p/schedule": ["/api/schedule", "/api/nav"],
}


def _registry_routes() -> dict:
    """Return ROUTES plus one entry for every page in the webui registry.

    The registry import is best-effort. A failure returns the static table.
    """
    routes = dict(ROUTES)
    try:
        root = Path(__file__).resolve().parent.parent
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        import webui

        if not webui.pages(admin_open=True):
            class _Router:
                def __getattr__(self, name):
                    def _noop(*args, **kwargs):
                        return None

                    return _noop

            class _App:
                router = _Router()

            class _Dashboard:
                def guard(self, handler=None, *args, **kwargs):
                    return handler

            with contextlib.suppress(Exception):
                webui.install(_App(), _Dashboard())
        for page in webui.pages(admin_open=True):
            path = f"/p/{page.slug}"
            if path not in routes:
                routes[path] = [f"/api/{page.slug}", "/api/nav"]
            if page.slug == "welcome":
                routes.setdefault("/welcome", ["/api/welcome", "/api/nav"])
    except Exception:
        return dict(ROUTES)
    return routes


def fetch_text(base: str, path: str) -> str:
    with urllib.request.urlopen(base + path, timeout=10) as response:
        return response.read().decode("utf-8", "replace")


def main() -> int:
    port, page, out = sys.argv[1], sys.argv[2], sys.argv[3]
    base = f"http://127.0.0.1:{port}"
    html = fetch_text(base, page)
    payloads = {}
    for route in _registry_routes().get(page, ["/api/nav"]):
        try:
            payloads[route.split("?")[0]] = json.loads(fetch_text(base, route))
        except Exception:
            payloads[route.split("?")[0]] = {"error": "unavailable"}
    shim = (
        "<script>window.fetch=function(url){"
        "var key=String(url).split('?')[0].replace(/^https?:\\/\\/[^/]+/,'');"
        f"var data={json.dumps(payloads)};"
        "var body=data[key]||{};"
        "return Promise.resolve({ok:true,status:200,"
        "json:function(){return Promise.resolve(body);},"
        "text:function(){return Promise.resolve(JSON.stringify(body));}});"
        "};</script>"
    )
    html = html.replace("</head>", shim + "</head>", 1)
    for unit in ("100dvh", "100vh"):
        html = html.replace(unit, "900px")
    Path(out).write_text(html, encoding="utf-8")
    print(f"wrote {out} ({len(html)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
