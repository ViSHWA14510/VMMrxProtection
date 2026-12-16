"""
Small HTTP server that runs next to the bot.

  GET /            -> "OK" (platform health check)
  GET /r/<code>    -> counts a shortener view and shows a countdown page
                      (REDIRECT_SECONDS, default 3) that then redirects to
                      the real destination (the "last redirecting page").
"""
import hashlib
import html
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_BOT_UA = re.compile(
    r"bot|crawl|spider|preview|facebookexternalhit|whatsapp|telegram|discord|"
    r"slack|curl|wget|python-requests|aiohttp|httpclient|headless|monitor|uptime",
    re.I,
)


REDIRECT_SECONDS = max(1, int(os.environ.get("REDIRECT_SECONDS", "3")))
PAGE_TITLE = os.environ.get("BOT_NAME", "VMMrx Protection")

_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<meta http-equiv="refresh" content="{fallback};url={url}">
<title>Redirecting...</title>
<style>
  :root {{ --bg:#0f1115; --card:#181b22; --text:#eef0f4; --muted:#9aa3b2; --accent:#4f8cff; --track:#262b36; }}
  @media (prefers-color-scheme: light) {{
    :root {{ --bg:#f4f6fa; --card:#ffffff; --text:#14171f; --muted:#5b6475; --accent:#2f6df6; --track:#e3e7ef; }}
  }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; min-height:100vh; display:flex; align-items:center; justify-content:center;
         background:var(--bg); color:var(--text);
         font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; padding:16px; }}
  .card {{ width:100%; max-width:380px; background:var(--card); border-radius:18px; padding:32px 24px;
          text-align:center; box-shadow:0 10px 40px rgba(0,0,0,.25); }}
  .brand {{ font-size:13px; letter-spacing:.08em; text-transform:uppercase; color:var(--muted); margin-bottom:18px; }}
  .ring {{ position:relative; width:110px; height:110px; margin:0 auto 20px; }}
  .ring svg {{ transform:rotate(-90deg); }}
  .ring circle {{ fill:none; stroke-width:8; }}
  .ring .bg {{ stroke:var(--track); }}
  .ring .fg {{ stroke:var(--accent); stroke-linecap:round; stroke-dasharray:314; stroke-dashoffset:0;
              transition:stroke-dashoffset 1s linear; }}
  .count {{ position:absolute; inset:0; display:flex; align-items:center; justify-content:center;
           font-size:38px; font-weight:700; }}
  h1 {{ font-size:18px; margin:0 0 6px; }}
  p {{ margin:0 0 22px; color:var(--muted); font-size:14px; word-break:break-all; }}
  a.btn {{ display:inline-block; background:var(--accent); color:#fff; text-decoration:none;
          padding:12px 26px; border-radius:10px; font-weight:600; font-size:15px; }}
</style>
</head>
<body>
  <div class="card">
    <div class="brand">{brand}</div>
    <div class="ring">
      <svg width="110" height="110" viewBox="0 0 110 110">
        <circle class="bg" cx="55" cy="55" r="50"/>
        <circle class="fg" id="fg" cx="55" cy="55" r="50"/>
      </svg>
      <div class="count" id="count">{seconds}</div>
    </div>
    <h1>Please wait, redirecting you...</h1>
    <p>Taking you to <b>{host}</b></p>
    <a class="btn" id="go" href="{url}" rel="noreferrer">Continue now</a>
  </div>
<script>
  var total = {seconds}, left = total;
  var target = {url_js};
  var count = document.getElementById("count");
  var fg = document.getElementById("fg");
  var t = setInterval(function () {{
    left -= 1;
    count.textContent = Math.max(left, 0);
    fg.style.strokeDashoffset = 314 * (1 - left / total);
    if (left <= 0) {{ clearInterval(t); window.location.replace(target); }}
  }}, 1000);
</script>
</body>
</html>"""


def _render_page(target: str) -> bytes:
    from urllib.parse import urlparse
    import json
    host = urlparse(target).netloc or target
    body = _PAGE.format(
        url=html.escape(target, quote=True),
        url_js=json.dumps(target).replace("</", "<\\/"),
        host=html.escape(host),
        brand=html.escape(PAGE_TITLE),
        seconds=REDIRECT_SECONDS,
        fallback=REDIRECT_SECONDS + 2,
    )
    return body.encode("utf-8")


def _client_ip(handler) -> str:
    fwd = handler.headers.get("X-Forwarded-For", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return handler.client_address[0]


class _Handler(BaseHTTPRequestHandler):
    def _send(self, status, body=b"", ctype="text/plain", extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        m = re.fullmatch(r"/r/([A-Za-z0-9_-]{4,32})", path)
        if not m:
            self._send(200, b"OK")
            return

        code = m.group(1)
        try:
            import db
            target = db.get_tracked_target(code)
        except Exception:
            self._send(503, b"Temporarily unavailable")
            return

        if not target:
            self._send(404, b"Link not found")
            return

        # HEAD requests and obvious bots/previews get the page but are not counted
        ua = self.headers.get("User-Agent", "")
        if self.command != "HEAD":
            try:
                visitor = hashlib.sha256(f"{_client_ip(self)}|{ua}".encode()).hexdigest()[:20]
                db.record_view(code, visitor, bool(_BOT_UA.search(ua)) or not ua)
            except Exception:
                pass  # never block the redirect because of stats

        # Show the countdown page; the browser redirects after REDIRECT_SECONDS
        self._send(200, _render_page(target), ctype="text/html; charset=utf-8")

    def log_message(self, *args):
        pass


def start_health_server():
    port = int(os.environ.get("PORT", "8000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
