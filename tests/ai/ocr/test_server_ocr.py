"""ServerOcr（把识别转发给 ocr_server 的客户端）的单元测试：打本机假服务，不加载模型。"""

import base64
import http.client
import json
import socket
import threading
import time
import urllib.error
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from typing import Any, cast

import pytest
from pykunlun.ai.ocr import OcrResult

from baibao.ai.ocr import ServerOcr
from baibao.ai.ocr.server_ocr import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    _is_loopback,
    _network_error_message,
)

_REPLY = {
    "success": True,
    "engine": "fake",
    "text": "hello",
    "details": [{"text": "hello", "confidence": 0.9, "bbox": [[1, 1], [9, 1], [9, 9], [1, 9]]}],
}


@pytest.fixture
def fake_server() -> Iterator[SimpleNamespace]:
    """
    本机假 ocr_server：记下收到的 /ocr 请求，按 state.reply / state.status 应答。

    state.reply 是 dict 时按 JSON 发；给 bytes 就原样发，用来冒充不返回 JSON 的服务。
    state.delay 是应答前先睡的秒数，用来冒充识别很慢的服务。
    """
    state = SimpleNamespace(requests=[], reply=_REPLY, status=200, url="", delay=0.0)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            state.requests.append((self.path, json.loads(raw), self.headers.get("Content-Type")))
            time.sleep(state.delay)
            self.send_response(state.status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            body = state.reply if isinstance(state.reply, bytes) else json.dumps(state.reply).encode("utf-8")
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    state.url = f"http://127.0.0.1:{httpd.server_port}"
    yield state
    httpd.shutdown()
    httpd.server_close()


def _closed_port() -> int:
    """取一个此刻没人监听的本机端口：绑定后立刻放开。"""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


# region ======== 请求与结果映射 ========
def test_posts_file_bytes_and_maps_details(fake_server: SimpleNamespace, tmp_path: Any) -> None:
    """图片文件按原始字节上送（本地不解码），服务端的 details 映射成 OcrResult。"""
    image = tmp_path / "shot.png"
    image.write_bytes(b"\x89PNG fake")
    ocr = ServerOcr(server_url=fake_server.url, server_engine="paddle3")

    (result,) = ocr.recognize_with_details(str(image))

    assert isinstance(result, OcrResult)
    assert (result.text, result.confidence) == ("hello", 0.9)
    assert cast(Any, result.bbox) == [[1, 1], [9, 1], [9, 9], [1, 9]]
    path, body, content_type = fake_server.requests[0]
    assert (path, content_type) == ("/ocr", "application/json")
    assert body == {
        "image_base64": base64.b64encode(b"\x89PNG fake").decode(),
        "details": True,
        "engine": "paddle3",
    }


def test_recognize_joins_texts(fake_server: SimpleNamespace) -> None:
    fake_server.reply = {
        "success": True,
        "details": [
            {"text": "a", "confidence": 0.9, "bbox": []},
            {"text": "", "confidence": 0.9, "bbox": []},
            {"text": "b", "confidence": 0.9, "bbox": []},
        ],
    }
    assert ServerOcr(server_url=fake_server.url).recognize(b"img") == "a\nb"


def test_numpy_input_is_sent_as_png(fake_server: SimpleNamespace) -> None:
    """numpy 数组在本地编码成 PNG 再上送。"""
    pytest.importorskip("cv2")
    numpy = pytest.importorskip("numpy")
    ServerOcr(server_url=fake_server.url).recognize(numpy.zeros((6, 6, 3), numpy.uint8))
    _, body, _ = fake_server.requests[0]
    assert base64.b64decode(body["image_base64"]).startswith(b"\x89PNG")


def test_missing_file_raises_not_found() -> None:
    with pytest.raises(FileNotFoundError):
        ServerOcr()._image_to_base64("Z:/no/such/file.png")
# endregion


# region ======== 出错时的提示 ========
def test_server_failure_raises_runtime_error(fake_server: SimpleNamespace) -> None:
    fake_server.reply = {"success": False, "error": "引擎 'x' 未加载"}
    with pytest.raises(RuntimeError, match="引擎 'x' 未加载"):
        ServerOcr(server_url=fake_server.url).recognize(b"img")


def test_http_error_with_json_keeps_the_error_field(fake_server: SimpleNamespace) -> None:
    """服务端自己报的错（JSON 里的 error）：带上状态码和这句说明。"""
    fake_server.status, fake_server.reply = 500, {"success": False, "error": "boom"}
    with pytest.raises(RuntimeError) as info:
        ServerOcr(server_url=fake_server.url).recognize(b"img")
    assert str(info.value) == f"OCR 服务 {fake_server.url} 返回 HTTP 500: boom"


def test_http_error_with_html_page_keeps_the_title(fake_server: SimpleNamespace) -> None:
    """地址上是别的网站、返回 404 网页：只留页面标题，不把整段 HTML 贴进报错。"""
    fake_server.status = 404
    fake_server.reply = b"<html><head><title>404 Not Found</title></head><body><h1>Not Found</h1></body></html>"
    with pytest.raises(RuntimeError) as info:
        ServerOcr(server_url=fake_server.url).recognize(b"img")
    message = str(info.value)
    assert "HTTP 404" in message and "404 Not Found" in message and "地址或端口" in message
    assert "<" not in message


def test_failure_without_reason_shows_the_response(fake_server: SimpleNamespace) -> None:
    fake_server.reply = {"success": False, "code": 7}
    with pytest.raises(RuntimeError, match="code"):
        ServerOcr(server_url=fake_server.url).recognize(b"img")


@pytest.mark.parametrize(
    "body",
    [
        b"<html><head><title>Welcome to nginx!</title></head><body></body></html>",
        b"\xff\xfe garbage",
    ],
)
def test_non_json_response_says_so(fake_server: SimpleNamespace, body: bytes) -> None:
    """返回 200 但内容不是 JSON 对象：报出地址和排查方向，不是一句 Expecting value。"""
    fake_server.reply = body
    with pytest.raises(RuntimeError) as info:
        ServerOcr(server_url=fake_server.url).recognize(b"img")
    message = str(info.value)
    assert "不是 JSON 对象" in message and fake_server.url in message and "地址或端口" in message


def test_json_that_is_not_an_object_says_so(fake_server: SimpleNamespace) -> None:
    fake_server.reply = b"[1, 2]"
    with pytest.raises(RuntimeError, match="不是 JSON 对象"):
        ServerOcr(server_url=fake_server.url).recognize(b"img")


def test_slow_server_reports_timeout(fake_server: SimpleNamespace) -> None:
    """服务端收下了请求、但超过时限没应答：报出等了多少秒、往哪方面查。"""
    fake_server.delay = 0.6
    ocr = ServerOcr(server_url=fake_server.url, timeout=0.2)
    with pytest.raises(RuntimeError, match="0.2 秒内没有返回结果") as info:
        ocr.recognize(b"img")
    assert "--server-timeout" in str(info.value)


def test_unreachable_server_tells_how_to_start() -> None:
    """端口上没有服务：带上启动服务的命令。"""
    ocr = ServerOcr(server_url=f"http://127.0.0.1:{_closed_port()}", timeout=0.5)
    with pytest.raises(RuntimeError, match="无法连接 OCR 服务") as info:
        ocr.recognize(b"img")
    assert "baibao ocr_server" in str(info.value)


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        pytest.param(
            urllib.error.URLError(ConnectionRefusedError(10061, "由于目标计算机积极拒绝，无法连接。")),
            "积极拒绝",
            id="refused",
        ),
        pytest.param(urllib.error.URLError(TimeoutError("timed out")), "秒内没有连上", id="connect-timeout"),
        pytest.param(TimeoutError("timed out"), "秒内没有返回结果", id="read-timeout"),
        pytest.param(http.client.BadStatusLine("garbage"), "响应出错", id="bad-status-line"),
        pytest.param(ConnectionResetError(10054, "远程主机强迫关闭了一个现有的连接。"), "响应出错", id="reset"),
    ],
)
def test_network_error_message_covers_each_stage(exc: Exception, expected: str) -> None:
    """连接被拒、连接超时、等结果超时、响应不是 HTTP、连接被断开：五种情况各说各的话。

    前两种在本机造不出来（有的机器连空端口是被拒绝，有的是一直等），所以直接喂异常测提示语。
    """
    message = _network_error_message(exc, "http://127.0.0.1:8000", 3.0)
    assert expected in message and "127.0.0.1:8000" in message


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        pytest.param("http://127.0.0.1:8000", True, id="ipv4"),
        pytest.param("http://localhost:8000", True, id="localhost"),
        pytest.param("http://LOCALHOST:8000", True, id="localhost-upper"),
        pytest.param("http://[::1]:8000", True, id="ipv6"),
        pytest.param("http://10.0.0.5:9000", False, id="lan"),
        pytest.param("http://localhost@10.0.0.5:9000", False, id="userinfo"),
        pytest.param("https://example.com/ocr", False, id="https"),
    ],
)
def test_loopback_detection(url: str, expected: bool) -> None:
    """只有主机是本机回环地址才直连；用户名里写 localhost、大写主机名这些边界都按主机名判断。"""
    assert _is_loopback(url) is expected
# endregion


# region ======== 服务端地址与代理 ========
def test_default_url_is_the_server_default_address(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BAIBAO_OCR_SERVER_URL", raising=False)
    assert ServerOcr().server_url == f"http://{DEFAULT_HOST}:{DEFAULT_PORT}"
    monkeypatch.setenv("BAIBAO_OCR_SERVER_URL", "http://10.0.0.5:9000/")
    assert ServerOcr().server_url == "http://10.0.0.5:9000"  # 末尾斜杠去掉
    assert ServerOcr(server_url="http://10.0.0.6:9000").server_url == "http://10.0.0.6:9000"  # 显式参数优先


def test_loopback_address_bypasses_proxy(
    fake_server: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """环境里设了 HTTP_PROXY、NO_PROXY 没写本机：访问 127.0.0.1 也要直连，不能转发给代理。"""
    monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{_closed_port()}")  # 代理地址上没有服务
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    assert ServerOcr(server_url=fake_server.url).recognize(b"img") == "hello"
    assert len(fake_server.requests) == 1


def test_other_hosts_still_use_proxy(fake_server: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """非回环地址照常走代理：这里让假服务冒充代理，那个真实地址上其实没有服务。"""
    monkeypatch.setenv("HTTP_PROXY", fake_server.url)
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    target = f"http://{socket.gethostname()}:1/"
    assert ServerOcr(server_url=target).recognize(b"img") == "hello"
    assert len(fake_server.requests) == 1
# endregion
