"""
tests/unit/chrome_trang.py — mở trang trong site/ bằng Chrome headless THẬT và lấy DOM sau khi JS chạy.

Dùng cho test cần bố cục hoặc JS thật (jsdom không tính layout). Server HTTP chạy
trong thread phục vụ site/; `routes` ghi đè vài đường dẫn (vd /status.json dựng
bằng trader.publish.build_status, trang kiểm /__check.html).

Không có Chrome: local bỏ qua (skip có lý do); CI (biến CI) thì FAIL — runner
ubuntu-latest có sẵn google-chrome, thiếu nghĩa là môi trường đổi, không được im.
"""

import os
import shutil
import subprocess
import threading
from functools import partial
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SITE = Path(__file__).resolve().parents[2] / "site"
WIN_CHROME = (
    "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe"  # WSL2 local của Pan
)
_TYPES = {".html": "text/html; charset=utf-8", ".json": "application/json"}


def chrome_or_skip() -> str:
    for c in (
        os.environ.get("CHROME_BIN"),
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
    ):
        if c and shutil.which(c):
            return shutil.which(c)
    if Path(WIN_CHROME).exists():
        return WIN_CHROME
    if os.environ.get("CI"):
        pytest.fail(
            "CI không có Chrome (google-chrome/chromium/CHROME_BIN) — không kiểm được trang bằng trình duyệt"
        )
    pytest.skip("không có Chrome ở máy này (đặt CHROME_BIN để chạy)")


class _Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, routes, **kw):
        self.routes = routes
        super().__init__(*args, **kw)

    def do_GET(self):  # noqa: N802 — tên do http.server quy định
        path = self.path.split("?", 1)[0]
        if path in self.routes:
            body = self.routes[path]
            self.send_response(200)
            self.send_header(
                "Content-Type",
                _TYPES.get(Path(path).suffix, "application/octet-stream"),
            )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def log_message(self, *args):
        pass


def dump_dom(path: str, routes: dict[str, bytes], *, budget_ms: int = 8000) -> str:
    """DOM của http://127.0.0.1:<port><path> sau khi JS chạy hết virtual-time-budget."""
    chrome = chrome_or_skip()
    srv = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(_Handler, routes=routes, directory=str(SITE))
    )
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}{path}"
        args = [chrome, "--headless=new", "--disable-gpu", "--window-size=1500,1200",
                f"--virtual-time-budget={budget_ms}", "--dump-dom", url]  # fmt: skip
        if os.environ.get("CI"):
            args.insert(
                1, "--no-sandbox"
            )  # runner CI không có user namespace cho sandbox
        out = subprocess.run(args, capture_output=True, text=True, timeout=90)
    finally:
        srv.shutdown()
    assert (
        "<html" in out.stdout
    ), f"Chrome không trả DOM: rc={out.returncode} {out.stderr[:300]!r}"
    return out.stdout


class _TextById(HTMLParser):
    """Gom các đoạn chữ (đã strip, bỏ rỗng) nằm trong phần tử có id cho trước."""

    VOID = {"br", "img", "input", "meta", "link", "hr", "col", "source", "wbr"}

    def __init__(self, target: str):
        super().__init__()
        self.target, self.depth, self.chunks, self.found = target, 0, [], False

    def handle_starttag(self, tag, attrs):
        if tag in self.VOID:
            return
        if self.depth:
            self.depth += 1
        elif dict(attrs).get("id") == self.target:
            self.depth, self.found = 1, True

    def handle_endtag(self, tag):
        if self.depth and tag not in self.VOID:
            self.depth -= 1

    def handle_data(self, data):
        if self.depth and data.strip():
            self.chunks.append(data.strip())


def texts(dom: str, element_id: str) -> list[str]:
    p = _TextById(element_id)
    p.feed(dom)
    assert p.found, f"không có phần tử id={element_id!r} trong DOM"
    return p.chunks
