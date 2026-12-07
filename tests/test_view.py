"""Offline tests for board/python/view.py: a real server on localhost, no camera."""
import socket
import sys
import threading
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "board" / "python"))
import view  # noqa: E402


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_local_address():
    for ip in ("192.168.1.20", "10.247.137.5", "172.17.0.1", "127.0.0.1", "169.254.3.4", "fe80::1", "::ffff:192.168.1.2"):
        assert view.local_address(ip), ip
    for ip in ("8.8.8.8", "130.64.1.1", "2001:4860::8888", "nonsense"):
        assert not view.local_address(ip), ip


def test_serves_only_while_on():
    port = free_port()
    live = view.LiveView(port=port, log=lambda *a: None)
    url = f"http://127.0.0.1:{port}"
    assert live.start() and not live.start()
    try:
        assert b"Elf live view" in urllib.request.urlopen(url + "/", timeout=3).read()
        live.push(b"\xff\xd8fakejpeg\xff\xd9", {"servo_deg": 97, "summary": "1 person: left"})
        assert b'"servo_deg": 97' in urllib.request.urlopen(url + "/status.json", timeout=3).read()
        got = {}

        def read_stream():
            r = urllib.request.urlopen(url + "/stream", timeout=3)
            got["ctype"] = r.headers["Content-Type"]
            got["chunk"] = r.read(200)                  # ends when the view stops

        t = threading.Thread(target=read_stream)
        t.start()
        threading.Timer(0.3, lambda: live.push(b"\xff\xd8second\xff\xd9", {})).start()
        threading.Timer(0.8, live.stop).start()
        t.join(5)
        assert not t.is_alive()
        assert got["ctype"].startswith("multipart/x-mixed-replace")
        assert b"second" in got["chunk"]
    finally:
        live.stop()
    assert not live.on and not live.stop()
    try:                                                # nothing listens when off
        urllib.request.urlopen(url + "/", timeout=1)
        raise AssertionError("still serving after stop")
    except OSError:
        pass


def test_refuses_other_networks():
    port = free_port()
    live = view.LiveView(port=port, log=lambda *a: None)
    old = view.local_address
    view.local_address = lambda ip: False               # pretend the client is outside
    live.start()
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=3)
        raise AssertionError("not refused")
    except urllib.error.HTTPError as e:
        assert e.code == 403
    finally:
        view.local_address = old
        live.stop()


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            n += 1
    print(f"{n} tests passed")
