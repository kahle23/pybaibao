"""net 子包测试共用的夹具：本地 HTTP 服务（覆盖各种响应形态）与 ping 桩。

不依赖外网：分阶段计时、资源分析、并发下载、整套检测编排都打这个本地服务。
"""

import gzip
import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import unquote, urlparse

import pytest

import baibao.net.web.check as wc
from baibao.net.web import http_timing
from baibao.net.web.probes import PingStats

#: 一张自签名的测试根证书（没有私钥，只用来验证"根证书确实被并进了 TLS 上下文"）
TEST_ROOT_PEM = """-----BEGIN CERTIFICATE-----
MIIBjDCCATOgAwIBAgIUCuBUur3EI9MLPbiMy+digeS6MXgwCgYIKoZIzj0EAwIw
GzEZMBcGA1UEAwwQYmFpYmFvLXRlc3Qtcm9vdDAgFw0yNjEyMTgxOTA1NDBaGA8y
MTI2MTEyNDE5MDU0MFowGzEZMBcGA1UEAwwQYmFpYmFvLXRlc3Qtcm9vdDBZMBMG
ByqGSM49AgEGCCqGSM49AwEHA0IABG3y6IM67mWZaV6+wmRC+YXgX0eLBW/vtRp0
G30twDrAIssiC6xxI1y9z2d7OIgkLLllZt2MQDF8r/pgpFVlwRujUzBRMB0GA1Ud
DgQWBBQJT7ZJllo2FL2MYCEjMoHsZZzI/jAfBgNVHSMEGDAWgBQJT7ZJllo2FL2M
YCEjMoHsZZzI/jAPBgNVHRMBAf8EBTADAQH/MAoGCCqGSM49BAMCA0cAMEQCIHrt
VB24ZRrALP0X2u0ORIxhC7jOUijmK1gJSTqkELeGAiA6rvYTIWnilYRkkyy/+KGO
B7FL0+2h50tVGmsbvIhGZw==
-----END CERTIFICATE-----
"""

#: 主入口包：200 KB，够让"只读前 N 字节"的截断测试有东西可截
JS_BODY = b"console.log('index');" + b"//" + b"x" * (200 * 1024)
CSS_BODY = b"body{margin:0}"
CHUNK_BODY = b"export const chunk = 1;"
GZIP_RAW = b"hello gzip " * 100
#: /drip：大而慢的 body（200 块 × 64 KB，每 20 ms 发一块，约 4 秒发完），用来测"传够多久就停"
DRIP_CHUNK = b"x" * 65536
DRIP_CHUNKS = 200
#: /big-gzip：gzip 压缩的大 body（线上 1 MB 上下），用来测"只读了前一部分的压缩流"
BIG_GZIP_RAW = "".join(f"item{i:08d};value={i * 7}\n" for i in range(120_000)).encode()
BIG_GZIP = gzip.compress(BIG_GZIP_RAW)
HTML = (
    "<!doctype html><html><head>"
    '<link rel="stylesheet" href="/assets/app.css">'
    '<link rel="modulepreload" href="/assets/chunk-1.js">'
    '<link rel="modulepreload" href="/assets/chunk-2.js">'
    '<script type="module" src="/assets/index-abc123.js"></script>'
    "</head><body>ok</body></html>"
)


class _Handler(BaseHTTPRequestHandler):
    """按路径返回各种响应形态的测试服务；不写访问日志。"""

    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send(self, body: bytes, status: int = 200, extra: dict[str, str] | None = None,
              head_only: bool = False) -> None:
        self.send_response(status)
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def do_GET(self) -> None:
        self._route(head_only=False)

    def do_HEAD(self) -> None:
        self._route(head_only=True)

    def _route(self, head_only: bool) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        host = self.headers.get("Host", "")
        if path == "/":
            self._send(HTML.encode(), extra={"Content-Type": "text/html; charset=utf-8"}, head_only=head_only)
        elif path == "/assets/index-abc123.js":
            self._send(JS_BODY, extra={"Content-Type": "application/javascript"}, head_only=head_only)
        elif path == "/assets/app.css":
            self._send(CSS_BODY, extra={"Content-Type": "text/css"}, head_only=head_only)
        elif path in ("/assets/chunk-1.js", "/assets/chunk-2.js"):
            self._send(CHUNK_BODY, head_only=head_only)
        elif path == "/chunked":
            # 带块扩展与 trailer 的 chunked body
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for piece in (b"hello ", b"chunked ", b"world"):
                self.wfile.write(f"{len(piece):x};ext=1\r\n".encode() + piece + b"\r\n")
            self.wfile.write(b"0\r\nX-Trailer: t\r\n\r\n")
        elif path == "/gzip":
            self._send(_gzip(GZIP_RAW), extra={"Content-Encoding": "gzip"}, head_only=head_only)
        elif path == "/big-gzip":
            self._send(BIG_GZIP, extra={"Content-Encoding": "gzip"}, head_only=head_only)
        elif path == "/drip":
            # 大而慢的 body：每 20 ms 发一块，约 4 秒发完；客户端读够上限会提前断开，后面的写入会报连接错误
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(DRIP_CHUNK) * DRIP_CHUNKS))
            self.end_headers()
            for _ in range(DRIP_CHUNKS):
                self.wfile.write(DRIP_CHUNK)
                time.sleep(0.02)
        elif path == "/deflate-raw":
            self._send(_raw_deflate(GZIP_RAW), extra={"Content-Encoding": "deflate"}, head_only=head_only)
        elif path == "/redirect":
            self._send(b"", status=302, extra={"Location": "/early"})
        elif path == "/redirect-relative":
            self._send(b"", status=301, extra={"Location": "early"})
        elif path == "/loop":
            self._send(b"", status=302, extra={"Location": "/loop"})
        elif path == "/early":
            # 先发 103 Early Hints，再发真正的响应
            self.send_response(103)
            self.send_header("Link", "</assets/app.css>; rel=preload")
            self.end_headers()
            self._send(b"after early hints")
        elif path == "/no-length":
            self.send_response(200)
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(b"streamed body without length")
            self.close_connection = True
        elif path == "/close":
            self.close_connection = True  # 一个字节都不回就断开
        elif path == "/204":
            self.send_response(204)
            self.send_header("Content-Length", "100")  # 约定无 body，客户端不该傻等这 100 字节
            self.end_headers()
        elif path == "/head-no-length":
            if head_only:
                self.send_response(200)
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
            else:
                self._send(b"body that head never describes")
        elif path == "/slow":
            time.sleep(0.5)  # 故意拖过客户端的超时
            self._send(b"late")
        elif path == "/echo":
            self._send(f"{host}|{self.path}".encode(), head_only=head_only)
        elif path == "/ua":
            # 原样回显收到的 User-Agent，用来验证请求身份
            self._send(self.headers.get("User-Agent", "").encode(), head_only=head_only)
        elif path == "/to-ua":
            self._send(b"", status=302, extra={"Location": "/ua"})
        elif path == "/sp ace/é":
            self._send(b"quoted", head_only=head_only)
        else:
            self._send(b"not found", status=404, head_only=head_only)


class _Server(ThreadingHTTPServer):
    def handle_error(self, request: Any, client_address: Any) -> None:
        # 客户端读够字节提前断开时，服务端继续写会报连接错误，属正常情况
        if isinstance(sys.exc_info()[1], (ConnectionError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def _gzip(raw: bytes) -> bytes:
    import gzip

    return gzip.compress(raw)


def _raw_deflate(raw: bytes) -> bytes:
    import zlib

    compressor = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS)
    return compressor.compress(raw) + compressor.flush()


@pytest.fixture(scope="session")
def site() -> Iterator[str]:
    """起一个本地 HTTP 服务，返回它的根地址（形如 http://127.0.0.1:端口）。"""
    server = _Server(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def _no_certifi_bundle(auto_install: bool = False) -> str | None:
    """certifi_bundle 的桩：一律回"用不上"，也不真去装。"""
    return None


@pytest.fixture(autouse=True)
def no_certifi_install(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """所有用例都不真去装 certifi：跑测试不该联网装包。

    默认把"certifi 根证书包"换成"用不了"（只靠系统根证书库）；要验证并入根证书的用例自己再打桩。
    check 是按名导入的，模块里各留了一份引用，两处都要换。
    TLS 上下文是按进程缓存的，每个用例前后各清一次，免得用例之间串。"""
    monkeypatch.setattr(http_timing, "certifi_bundle", _no_certifi_bundle)
    monkeypatch.setattr(wc, "certifi_bundle", _no_certifi_bundle)
    monkeypatch.setattr(http_timing, "_certifi_install_tried", False)
    http_timing._SSL_CONTEXTS.clear()
    yield
    http_timing._SSL_CONTEXTS.clear()


@pytest.fixture
def no_ping(monkeypatch: pytest.MonkeyPatch) -> PingStats:
    """把 ping 换成固定结果（RTT 1.5 ms、无丢包），测试不依赖系统 ping；返回这个固定结果。"""
    stats = PingStats(sent=2, recv=2, loss=0.0, times=[0.001, 0.002], min=0.001, avg=0.0015, max=0.002)

    def fixed_ping(host: str, count: int, timeout_s: float = 2.0) -> PingStats:
        return stats

    monkeypatch.setattr(wc, "ping_stats", fixed_ping)
    return stats
