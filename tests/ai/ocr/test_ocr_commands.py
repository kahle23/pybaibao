"""ocr / ocr_server 命令的单元测试：命令只管解析参数和输出，引擎用替身，不加载模型。"""

import contextlib
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pykunlun.ai.ocr import OcrResult
from pykunlun.cli import CliContext

from baibao.ai.ocr import ServerOcr
from baibao.ai.ocr.server import (
    DEFAULT_ENGINES,
    DEFAULT_HOST,
    DEFAULT_MAX_IMAGE_MB,
    DEFAULT_PORT,
    ENGINE_TYPES,
)
from baibao.cli import ocr_command, ocr_server_command
from baibao.cli.ocr_command import OcrCommand
from baibao.cli.ocr_server_command import OcrServerCommand

BOX = [(1, 1), (9, 1), (9, 9), (1, 9)]


class _RecordingEngine:
    """替身引擎：数识别次数和画框次数，返回固定结果。"""

    def __init__(self, text: str = "hello") -> None:
        self.text = text
        self.recognitions = 0
        self.draws = 0

    def recognize_with_details(self, image: Any) -> list[OcrResult]:
        self.recognitions += 1
        return [OcrResult(text=self.text, bbox=BOX, confidence=0.87654)]

    def draw_results(self, image: Any, results: list[OcrResult], output_path: str | None = None) -> None:
        self.draws += 1
        assert output_path is not None and results[0].text == self.text
        Path(output_path).write_bytes(b"png")


@pytest.fixture
def image_file(tmp_path: Path) -> Path:
    """命令只检查文件在不在，替身引擎不会真去读它。"""
    path = tmp_path / "shot.png"
    path.write_bytes(b"stub")
    return path


def _run(monkeypatch: pytest.MonkeyPatch, engine: _RecordingEngine, *args: str, capture: bool = True) -> tuple[bool, str]:
    """跑一次 ocr 命令，返回 (是否成功, stdout 输出)。capture=False 时输出走当时的 sys.stdout，由调用方自己接。"""

    def fake_build(engine_type: str, options: Any, **kwargs: Any) -> Any:
        return engine

    monkeypatch.setattr(ocr_command, "build_ocr_engine", fake_build)
    ctx = CliContext(["ocr", *args])
    ctx.init()
    if not capture:
        return OcrCommand().execute(ctx) is True, ""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        ok = OcrCommand().execute(ctx)
    return ok is True, buffer.getvalue()


# region ======== ocr：识别与输出 ========
def test_plain_output_recognizes_once(monkeypatch: pytest.MonkeyPatch, image_file: Path) -> None:
    engine = _RecordingEngine()
    ok, out = _run(monkeypatch, engine, str(image_file))
    assert (ok, out) == (True, "hello\n")
    assert (engine.recognitions, engine.draws) == (1, 0)


def test_draw_reuses_the_recognition(monkeypatch: pytest.MonkeyPatch, image_file: Path, tmp_path: Path) -> None:
    """带 --draw 时只识别一次：同一份结果既拿去输出，又拿去画框；输出目录不存在就自己建。"""
    engine = _RecordingEngine()
    out_png = tmp_path / "new dir" / "标注.png"
    ok, out = _run(monkeypatch, engine, str(image_file), "--draw", str(out_png))
    assert (ok, out) == (True, "hello\n")
    assert (engine.recognitions, engine.draws) == (1, 1)
    assert out_png.exists()


def test_details_output_is_one_json_object_per_line(
    monkeypatch: pytest.MonkeyPatch, image_file: Path
) -> None:
    ok, out = _run(monkeypatch, _RecordingEngine(), str(image_file), "--details")
    assert ok
    lines = out.splitlines()
    assert (lines[0], lines[-1]) == ("[", "]")
    assert json.loads(lines[1]) == {"text": "hello", "confidence": 0.8765, "bbox": [[1, 1], [9, 1], [9, 9], [1, 9]]}


def test_no_text_gets_a_marker(monkeypatch: pytest.MonkeyPatch, image_file: Path) -> None:
    ok, out = _run(monkeypatch, _RecordingEngine("   "), str(image_file))
    assert ok and "未识别到任何文字" in out


def test_delim_wraps_output(monkeypatch: pytest.MonkeyPatch, image_file: Path) -> None:
    ok, out = _run(monkeypatch, _RecordingEngine(), str(image_file), "--delim", "__OCR__")
    assert (ok, out) == (True, "__OCR__\nhello\n__OCR__\n")


def test_missing_image_fails_with_marker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    engine = _RecordingEngine()
    ok, out = _run(monkeypatch, engine, str(tmp_path / "missing.png"))
    assert ok is False
    assert "OCR 失败" in out
    assert engine.recognitions == 0


def test_engine_setup_failure_fails_with_marker(
    monkeypatch: pytest.MonkeyPatch, image_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(engine_type: str, options: Any, **kwargs: Any) -> Any:
        raise ImportError("paddleocr 未安装")

    monkeypatch.setattr(ocr_command, "build_ocr_engine", broken)
    ctx = CliContext(["ocr", str(image_file)])
    ctx.init()
    assert OcrCommand().execute(ctx) is False
    assert "引擎初始化失败" in capsys.readouterr().out
# endregion


# region ======== ocr：输出编码 ========
def test_unencodable_output_points_to_output_charset(
    monkeypatch: pytest.MonkeyPatch, image_file: Path
) -> None:
    """stdout 是 gbk、结果是韩文：说清是输出编码写不出、该加 --output-charset utf-8。"""
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="gbk"))
    ok, _ = _run(monkeypatch, _RecordingEngine("안녕하세요"), str(image_file), capture=False)
    sys.stdout.flush()
    out = raw.getvalue().decode("gbk")
    assert ok is False
    assert "输出编码写不出识别结果" in out
    assert "--output-charset utf-8" in out


def test_output_charset_flag_fixes_encoding(monkeypatch: pytest.MonkeyPatch, image_file: Path) -> None:
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="gbk"))
    ok, _ = _run(
        monkeypatch,
        _RecordingEngine("안녕하세요"),
        str(image_file),
        "--output-charset",
        "utf-8",
        capture=False,
    )
    sys.stdout.flush()
    assert ok
    assert "안녕하세요" in raw.getvalue().decode("utf-8")
# endregion


# region ======== ocr：server 引擎的等待时限 ========
def _build_kwargs(monkeypatch: pytest.MonkeyPatch, *args: str) -> dict[str, Any]:
    """跑一次 ocr 命令，返回传给引擎工厂的关键字参数。"""

    def recording_build(engine_type: str, options: Any, **kwargs: Any) -> Any:
        seen.update(kwargs)
        return _RecordingEngine()

    seen: dict[str, Any] = {}
    monkeypatch.setattr(ocr_command, "build_ocr_engine", recording_build)
    buffer = io.StringIO()
    ctx = CliContext(["ocr", *args])
    ctx.init()
    with contextlib.redirect_stdout(buffer):
        ok = OcrCommand().execute(ctx)
    assert ok is True, buffer.getvalue()
    return seen


def test_server_timeout_defaults_to_sixty_seconds(monkeypatch: pytest.MonkeyPatch, image_file: Path) -> None:
    seen = _build_kwargs(monkeypatch, str(image_file), "--engine", "server")
    assert seen["server_timeout"] == ServerOcr.DEFAULT_TIMEOUT == 60.0


def test_server_timeout_flag_reaches_the_engine(monkeypatch: pytest.MonkeyPatch, image_file: Path) -> None:
    seen = _build_kwargs(monkeypatch, str(image_file), "--engine", "server", "--server-timeout", "120.5")
    assert seen["server_timeout"] == 120.5


@pytest.mark.parametrize("bad", ["0", "-3", "abc", "inf", "nan"])
def test_server_timeout_rejects_bad_values(
    monkeypatch: pytest.MonkeyPatch, image_file: Path, capsys: pytest.CaptureFixture[str], bad: str
) -> None:
    """不大于 0、不是数字、无穷大的时限在解析参数这一步就拦下，不会去建引擎。"""
    engine = _RecordingEngine()
    ok, _ = _run(monkeypatch, engine, str(image_file), "--engine", "server", "--server-timeout", bad)
    assert ok is False
    assert engine.recognitions == 0
    err = capsys.readouterr().err
    assert "大于 0" in err or "无穷大" in err
# endregion


# region ======== 用法说明跟常量走 ========
def test_ocr_usage_is_built_from_shared_constants() -> None:
    usage = OcrCommand().usage
    assert ", ".join(ENGINE_TYPES) in usage  # 可选引擎
    assert "server" in usage
    assert f"http://{DEFAULT_HOST}:{DEFAULT_PORT}" in usage  # server 引擎的默认地址
    assert f"默认: {ServerOcr.DEFAULT_TIMEOUT:g}" in usage  # server 引擎等待结果的默认时限
    assert "--output-charset" in usage
    assert "--server-timeout" in usage


def test_ocr_server_usage_is_built_from_shared_constants() -> None:
    usage = OcrServerCommand().usage
    assert ", ".join(ENGINE_TYPES) in usage
    assert f"默认: {DEFAULT_ENGINES}" in usage
    assert f"默认: {DEFAULT_PORT}" in usage
    assert f"默认: {DEFAULT_MAX_IMAGE_MB} MB" in usage
# endregion


# region ======== ocr_server 命令 ========
class _NeverBottle:
    @staticmethod
    def import_module(module_name: str, install_name: str | None = None) -> Any:
        raise AssertionError("参数有问题时不该走到导入 bottle 这一步")


def _execute_server(monkeypatch: pytest.MonkeyPatch, *args: str) -> bool:
    ctx = CliContext(["ocr_server", *args])
    ctx.init()
    return OcrServerCommand().execute(ctx) is True


def test_ocr_server_rejects_bad_args_before_touching_bottle(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(ocr_server_command, "modutil", _NeverBottle)
    cases = [
        (["--engines", "nope"], "未知引擎"),
        (["--engines", " "], "不能为空"),
        (["--engines", "rapid", "--default-engine", "easy"], "未在 --engines 中列出"),
        (["--max-image-mb", "0"], "必须"),
    ]
    for args, message in cases:
        assert _execute_server(monkeypatch, *args) is False
        assert message in caplog.text, args


def test_ocr_server_reports_failed_bottle_install(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def failing(module_name: str, install_name: str | None = None) -> Any:
        raise ImportError("安装 bottle 失败: 镜像都连不上")

    monkeypatch.setattr(ocr_server_command, "modutil", SimpleNamespace(import_module=failing))
    assert _execute_server(monkeypatch) is False
    assert "pip install bottle" in caplog.text


def test_ocr_server_defaults_match_shared_constants(monkeypatch: pytest.MonkeyPatch) -> None:
    """不传参数时，交给服务端的正是包里定义的默认值。"""
    captured: dict[str, Any] = {}

    def fake_run_server(registry: Any, host: str, port: int, max_image_mb: int) -> None:
        captured.update(host=host, port=port, max_image_mb=max_image_mb)

    def fake_import_module(module_name: str, install_name: str | None = None) -> Any:
        return None

    def fake_preload(engines: list[str], options: Any, default: str | None = None) -> Any:
        captured.update(engines=engines, default=default)

    monkeypatch.setattr(ocr_server_command, "modutil", SimpleNamespace(import_module=fake_import_module))
    monkeypatch.setattr(ocr_server_command, "preload_engines", fake_preload)
    monkeypatch.setattr(ocr_server_command, "run_server", fake_run_server)

    assert _execute_server(monkeypatch) is True

    assert captured["engines"] == DEFAULT_ENGINES.split(",")
    assert captured["default"] is None
    assert (captured["host"], captured["port"], captured["max_image_mb"]) == (DEFAULT_HOST, DEFAULT_PORT, DEFAULT_MAX_IMAGE_MB)
# endregion
