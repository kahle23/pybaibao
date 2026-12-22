"""ocr_server 服务端的单元测试：引擎注册表、多引擎预加载、/ocr 接口的各种分支。

直接用字典 environ 调 WSGI 应用，不起服务；引擎是假的，不加载模型。
"""

import base64
import io
import json
from types import SimpleNamespace
from typing import Any, cast

import pytest
from pykunlun.ai.ocr import OcrCfg, OcrEngine, OcrResult

from baibao.ai.ocr import server


class _FakeEngine(OcrEngine):
    """按预设返回结果的引擎：不加载模型，记下每次收到的输入。"""

    engine_type = "fake"

    def __init__(self, text: str = "hello", error: Exception | None = None) -> None:
        super().__init__(OcrCfg(engine_type="fake"))
        self.text = text
        self.error = error
        self.seen: list[Any] = []

    def _recognize_array(self, image: Any) -> list[OcrResult]:
        self.seen.append(image)
        if self.error is not None:
            raise self.error
        return [OcrResult(text=self.text, bbox=[(1, 1), (9, 1), (9, 9), (1, 9)], confidence=0.87654)]


class _NamedStub(OcrEngine):
    """配合预加载测试的引擎：engine_type 由 _stub_class 指定，构造时照常绑定 cfg，识别恒返回空。"""

    def __init__(self, cfg: OcrCfg) -> None:
        super().__init__(cfg)

    def _recognize_array(self, image: Any) -> list[OcrResult]:
        return []


def _stub_class(engine_type: str) -> type[OcrEngine]:
    """造一个 engine_type 为指定值的引擎类，不加载任何模型。"""
    return type(f"_Stub_{engine_type}", (_NamedStub,), {"engine_type": engine_type})


# region ======== 引擎注册表与预加载 ========
def test_registry_without_engines_cannot_resolve() -> None:
    with pytest.raises(ValueError, match="尚未加载任何 OCR 引擎"):
        server.OcrEngineRegistry().resolve(None)


def test_registry_unknown_engine_lists_what_is_loaded() -> None:
    registry = server.OcrEngineRegistry()
    registry.register("a", _FakeEngine())
    with pytest.raises(ValueError, match="引擎 'zzz' 未加载.*'a'"):
        registry.resolve("zzz")


def test_registry_default_and_names() -> None:
    registry = server.OcrEngineRegistry()
    registry.register("a", _FakeEngine("A"))
    registry.register("b", _FakeEngine("B"))
    assert registry.names() == ["a", "b"]
    assert registry.default_name is None

    registry.set_default("b")
    name, loaded = registry.resolve(None)
    assert (name, cast("_FakeEngine", loaded.engine).text) == ("b", "B")
    with pytest.raises(ValueError, match="未加载"):
        registry.set_default("nope")


def test_preload_gives_each_engine_its_own_cfg(monkeypatch: pytest.MonkeyPatch) -> None:
    """多个引擎各拿一份配置副本。共用同一个 OcrCfg 的话，第二个引擎会因 engine_type 被改写而校验失败。"""
    built: list[OcrCfg] = []

    def fake_build(engine_type: str, cfg: OcrCfg, **kwargs: Any) -> OcrEngine:
        built.append(cfg)
        return _stub_class(engine_type)(cfg)

    monkeypatch.setattr(server, "build_ocr_engine", fake_build)
    options = OcrCfg(lang="en", gpu=True)

    registry = server.preload_engines(["rapid", "paddle3", "easy"], options, default="paddle3")

    assert registry.names() == ["rapid", "paddle3", "easy"]
    assert registry.default_name == "paddle3"
    assert [cfg.engine_type for cfg in built] == ["rapid", "paddle3", "easy"]
    assert all(cfg.lang == "en" and cfg.gpu for cfg in built)  # 调用方给的选项都带上了
    assert options.engine_type is None  # 调用方的 options 没被改写


def test_preload_without_explicit_default_uses_first_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_build(engine_type: str, cfg: OcrCfg) -> OcrEngine:
        return _stub_class(engine_type)(cfg)

    monkeypatch.setattr(server, "build_ocr_engine", fake_build)
    registry = server.preload_engines(["easy", "rapid"], OcrCfg())
    assert registry.default_name == "easy"
# endregion


# region ======== /ocr 接口 ========
def _call(
    app: Any,
    method: str,
    path: str,
    body: bytes = b"",
    content_type: str | None = None,
    content_length: int | None = None,
) -> tuple[int, Any]:
    """直接以 WSGI 方式调用应用，返回 (状态码, 解析后的 JSON)。"""
    environ: dict[str, Any] = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "QUERY_STRING": "",
        "SERVER_NAME": "127.0.0.1",
        "SERVER_PORT": "80",
        "SERVER_PROTOCOL": "HTTP/1.1",
        "wsgi.version": (1, 0),
        "wsgi.url_scheme": "http",
        "wsgi.input": io.BytesIO(body),
        "wsgi.errors": io.StringIO(),
        "REMOTE_ADDR": "127.0.0.1",
        "CONTENT_LENGTH": str(len(body) if content_length is None else content_length),
    }
    if content_type:
        environ["CONTENT_TYPE"] = content_type
    status: dict[str, str] = {}

    def start_response(status_line: str, headers: list[Any], exc_info: Any = None) -> None:
        status["line"] = status_line

    out = app(environ, start_response)
    raw = out if isinstance(out, bytes) else b"".join(out)
    return int(status["line"].split()[0]), json.loads(raw)


def _post_json(app: Any, payload: dict[str, Any], content_length: int | None = None) -> tuple[int, Any]:
    return _call(app, "POST", "/ocr", json.dumps(payload).encode(), "application/json", content_length)


@pytest.fixture
def service(png_bytes: bytes) -> SimpleNamespace:
    """预装三个假引擎的应用：fake（默认）、other、boom（识别时抛异常）。"""
    engines = {"fake": _FakeEngine("hello"), "other": _FakeEngine("world")}
    engines["boom"] = _FakeEngine(error=RuntimeError("model exploded"))
    registry = server.OcrEngineRegistry()
    for name, engine in engines.items():
        registry.register(name, engine)
    registry.set_default("fake")
    return SimpleNamespace(app=server.build_app(registry, max_image_bytes=1024 * 1024), engines=engines, png=png_bytes)


def _b64(png_bytes: bytes) -> str:
    return base64.b64encode(png_bytes).decode()


def test_status_endpoints_list_engines(service: SimpleNamespace) -> None:
    engines = ["fake", "other", "boom"]
    assert _call(service.app, "GET", "/") == (200, {"service": "baibao-ocr", "engines": engines, "default": "fake"})
    assert _call(service.app, "GET", "/engines") == (200, {"engines": engines, "default": "fake"})


def test_json_base64_with_details(service: SimpleNamespace) -> None:
    status, payload = _post_json(service.app, {"image_base64": _b64(service.png), "details": "true"})
    assert status == 200
    assert payload == {
        "success": True,
        "engine": "fake",
        "text": "hello",
        "details": [{"text": "hello", "confidence": 0.8765, "bbox": [[1, 1], [9, 1], [9, 9], [1, 9]]}],
    }
    # 上传的字节在这里就解码成图像数组再交给引擎
    assert getattr(service.engines["fake"].seen[-1], "shape", None) == (8, 8, 3)


def test_json_base64_without_details(service: SimpleNamespace) -> None:
    assert _post_json(service.app, {"image_base64": _b64(service.png)}) == (
        200,
        {"success": True, "engine": "fake", "text": "hello"},
    )
    assert _post_json(service.app, {"image_base64": _b64(service.png), "details": "false"}) == (
        200,
        {"success": True, "engine": "fake", "text": "hello"},
    )


def test_engine_parameter_selects_loaded_engine(service: SimpleNamespace) -> None:
    status, payload = _post_json(service.app, {"image_base64": _b64(service.png), "engine": "other"})
    assert (status, payload["engine"], payload["text"]) == (200, "other", "world")


def test_engine_parameter_is_tolerant(service: SimpleNamespace) -> None:
    """engine 传空串用默认引擎，传数字按字符串去找（找不到就 400），都不至于 500。"""
    assert _post_json(service.app, {"image_base64": _b64(service.png), "engine": ""})[1]["engine"] == "fake"
    status, payload = _post_json(service.app, {"image_base64": _b64(service.png), "engine": 123})
    assert (status, "未加载" in payload["error"]) == (400, True)


def test_json_local_path(service: SimpleNamespace, tmp_path: Any) -> None:
    """image_path 是服务所在机器上的路径；中文路径也能读。"""
    path = tmp_path / "截图.png"
    path.write_bytes(service.png)
    status, payload = _post_json(service.app, {"image_path": str(path)})
    assert (status, payload["text"]) == (200, "hello")


def test_multipart_upload(service: SimpleNamespace) -> None:
    boundary = "----baibaoocr"
    head = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"engine\"\r\n\r\nother\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"details\"\r\n\r\ntrue\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"a.png\"\r\n"
        f"Content-Type: image/png\r\n\r\n"
    ).encode()
    body = head + service.png + f"\r\n--{boundary}--\r\n".encode()
    status, payload = _call(service.app, "POST", "/ocr", body, f"multipart/form-data; boundary={boundary}")
    assert status == 200
    assert (payload["engine"], payload["text"], payload["details"][0]["text"]) == ("other", "world", "world")
    assert getattr(service.engines["other"].seen[-1], "shape", None) == (8, 8, 3)


def test_urlencoded_path(service: SimpleNamespace, tmp_path: Any) -> None:
    path = tmp_path / "a.png"
    path.write_bytes(service.png)
    body = f"image_path={path}&engine=other".encode()
    assert _call(service.app, "POST", "/ocr", body, "application/x-www-form-urlencoded") == (
        200,
        {"success": True, "engine": "other", "text": "world"},
    )


@pytest.mark.parametrize("content_type", ["application/json", "multipart/form-data; boundary=x"])
def test_request_without_image_is_400(service: SimpleNamespace, content_type: str) -> None:
    body = b"{}" if content_type == "application/json" else b"--x--\r\n"
    status, payload = _call(service.app, "POST", "/ocr", body, content_type)
    assert status == 400
    assert "image_base64" in payload["error"] or "image_path" in payload["error"]


def test_unknown_engine_is_400(service: SimpleNamespace) -> None:
    status, payload = _post_json(service.app, {"image_base64": _b64(service.png), "engine": "nope"})
    assert status == 400
    assert "未加载" in payload["error"]


def test_undecodable_image_is_400(service: SimpleNamespace) -> None:
    status, payload = _post_json(service.app, {"image_base64": _b64(b"not an image at all")})
    assert (status, "无法解码图片" in payload["error"]) == (400, True)


def test_oversized_image_is_400(png_bytes: bytes) -> None:
    """图片解码后超过上限：400，提示里说清是图片过大（不是请求体过大）。"""
    registry = server.OcrEngineRegistry()
    registry.register("fake", _FakeEngine())
    registry.set_default("fake")
    limit = len(png_bytes) - 1  # 请求体（base64 后更大）还在 2 倍上限内，走到按图片字节数的精确校验
    app = server.build_app(registry, max_image_bytes=limit)
    status, payload = _post_json(app, {"image_base64": _b64(png_bytes)})
    assert (status, "图片过大" in payload["error"]) == (400, True)


def test_oversized_body_is_rejected_before_reading(service: SimpleNamespace) -> None:
    status, payload = _post_json(service.app, {"image_base64": "x"}, content_length=50_000_000)
    assert (status, "请求体过大" in payload["error"]) == (413, True)


def test_missing_local_file_is_404(service: SimpleNamespace, tmp_path: Any) -> None:
    status, payload = _post_json(service.app, {"image_path": str(tmp_path / "missing.png")})
    assert (status, "图片文件不存在" in payload["error"]) == (404, True)


def test_engine_crash_is_500(service: SimpleNamespace) -> None:
    status, payload = _post_json(service.app, {"image_base64": _b64(service.png), "engine": "boom"})
    assert (status, "model exploded" in payload["error"]) == (500, True)


def test_unknown_route_and_wrong_method_answer_json(service: SimpleNamespace) -> None:
    assert _call(service.app, "GET", "/nope") == (404, {"success": False, "error": "路由不存在: /nope"})
    assert _call(service.app, "GET", "/ocr") == (405, {"success": False, "error": "请求方法不允许"})
# endregion
