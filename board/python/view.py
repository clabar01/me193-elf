"""Live debug view: a web page on the board with the camera feed and what follow sees.

Same idea as the finger lock's board page (an <img> showing an MJPEG /stream of
annotated frames, and a small status poll), but served with the standard
library's ThreadingHTTPServer (like me193_nav), so it exists only between
"/view on" and "/view off": no server, no open port, no camera use otherwise.
main.py pushes annotated JPEGs into it; nothing here touches the camera.

Local network only: requests from addresses that aren't private (10/8,
172.16/12, 192.168/16, 169.254/16, loopback, IPv6 ULA/link-local) get 403. But
App Lab publishes the port through Docker's userland proxy, so every client is
seen as the Docker gateway (172.28.0.1, private): on the board that check can't
tell clients apart. What keeps the view local is that the board's address is
private behind the router, and that the view is off unless turned on. There is
no login, so anyone on the same network can watch while it is on.
app.yaml publishes PORT from the container to the board.

    GET /             the page
    GET /stream       multipart/x-mixed-replace JPEG stream
    GET /status.json  the info dict main.py pushed with the latest frame
"""
import ipaddress
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 7000

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Elf live view</title>
<style>
 body { font: 15px system-ui, sans-serif; margin: 0; background: #111; color: #eee; }
 main { max-width: 680px; margin: auto; padding: 12px; }
 img { width: 100%; border-radius: 6px; background: #222; aspect-ratio: 4 / 3; display: block; }
 dl { display: grid; grid-template-columns: max-content 1fr; gap: 4px 14px; }
 dt { color: #999; } dd { margin: 0; font-variant-numeric: tabular-nums; }
 .small { color: #888; font-size: 13px; }
</style></head>
<body><main>
 <h1>Elf live view</h1>
 <img src="/stream" alt="live camera with person boxes">
 <dl>
  <dt>Servo</dt><dd id="servo">-</dd>
  <dt>Follow</dt><dd id="follow">-</dd>
  <dt>People</dt><dd id="people">-</dd>
  <dt>Frame</dt><dd id="frame">-</dd>
 </dl>
 <p class="small">Green box: the target (biggest person). Blue lines: the no-step band around
  the center. Frames come from the board only while <code>/view on</code>; send
  <code>/view off</code> to stop.</p>
</main>
<script>
async function poll() {
  try {
    const s = await (await fetch("/status.json", {cache: "no-store"})).json();
    document.getElementById("servo").textContent = s.servo_deg + " deg";
    document.getElementById("follow").textContent = s.follow || "off";
    document.getElementById("people").textContent = s.summary || "-";
    document.getElementById("frame").textContent =
      (s.fps ? s.fps + " fps, " : "") + (s.yolo_ms != null ? "YOLO " + s.yolo_ms + " ms, " : "") + (s.age_s != null ? s.age_s + " s old" : "");
  } catch (e) {
    document.getElementById("frame").textContent = "view is off";
  }
}
setInterval(poll, 500); poll();
</script></body></html>
"""


def local_address(ip):
    """True for private/loopback/link-local addresses (the local network)."""
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return False
    if getattr(a, "ipv4_mapped", None):
        a = a.ipv4_mapped
    return a.is_private or a.is_loopback or a.is_link_local


class LiveView:
    def __init__(self, port=PORT, log=print, clock=None):
        import time
        self.port, self.log = port, log
        self.clock = clock or time.monotonic
        self.cond = threading.Condition()
        self.httpd = None
        self.jpeg, self.seq, self.info, self.at = None, 0, {}, None

    @property
    def on(self):
        return self.httpd is not None

    def start(self):
        """Start serving; False if already on. Raises OSError if the port is taken."""
        with self.cond:
            if self.httpd is not None:
                return False
            httpd = ThreadingHTTPServer(("0.0.0.0", self.port), self._handler())
            httpd.daemon_threads = True
            self.httpd, self.jpeg, self.seq, self.info, self.at = httpd, None, 0, {}, None
        threading.Thread(target=httpd.serve_forever, daemon=True, name="view-http").start()
        self.log(f"view: serving on port {self.port}")
        return True

    def stop(self):
        """Stop serving and end open streams; False if it was off."""
        with self.cond:
            httpd, self.httpd = self.httpd, None
            self.jpeg = None
            self.cond.notify_all()
        if httpd is None:
            return False
        httpd.shutdown()
        httpd.server_close()
        self.log("view: stopped")
        return True

    def push(self, jpeg, info):
        """New annotated frame (JPEG bytes) and its status info."""
        with self.cond:
            if self.httpd is None:
                return
            self.jpeg, self.info, self.at = jpeg, info, self.clock()
            self.seq += 1
            self.cond.notify_all()

    def status(self):
        with self.cond:
            info = dict(self.info)
            if self.at is not None:
                info["age_s"] = round(self.clock() - self.at, 1)
        return info

    def _handler(self):
        view = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):          # no line per request
                pass

            def _send(self, code, body, ctype):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if not local_address(self.client_address[0]):
                    view.log(f"view: refused {self.client_address[0]} (not the local network)")
                    self._send(403, b"local network only\n", "text/plain")
                    return
                path = self.path.split("?")[0]
                if path == "/":
                    self._send(200, PAGE.encode(), "text/html; charset=utf-8")
                elif path == "/status.json":
                    self._send(200, json.dumps(view.status()).encode(), "application/json")
                elif path == "/stream":
                    self._stream()
                else:
                    self._send(404, b"not found\n", "text/plain")

            def _stream(self):
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                last = 0
                try:
                    while True:
                        with view.cond:
                            view.cond.wait_for(lambda: view.httpd is None or view.seq != last, timeout=5)
                            if view.httpd is None:
                                return
                            jpeg, last = view.jpeg, view.seq
                        if jpeg:
                            self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                             + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, TimeoutError):
                    pass                            # the browser went away

        return Handler
