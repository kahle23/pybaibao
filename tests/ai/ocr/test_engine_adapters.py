"""EasyOCR / PaddleOCR 适配层的单元测试：用假的第三方类替身，不装也不加载 easyocr / paddleocr。"""

import sys
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from pykunlun.ai.ocr import OcrCfg, OcrResult
from pykunlun.system import pip

from baibao.ai.ocr import paddle_ocr
from baibao.ai.ocr.easy_ocr import EasyOcr
from baibao.ai.ocr.paddle_ocr import (
    PaddleOcr,
    PaddleOcrV2,
    PaddleOcrV3,
    _major_version,
    get_paddleocr_version,
)


@pytest.fixture
def blank() -> Any:
    """一张 10×10 的纯黑图，喂给不需要真模型的适配层。"""
    numpy = pytest.importorskip("numpy")
    return numpy.zeros((10, 10, 3), numpy.uint8)


# region ======== EasyOCR ========
class TestEasyOcr:
    def test_lang_and_gpu_are_passed_to_reader(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen: dict[str, Any] = {}

        class FakeReader:
            def __init__(self, lang_list: list[str], gpu: bool) -> None:
                seen.update(langs=lang_list, gpu=gpu)

        monkeypatch.setitem(sys.modules, "easyocr", SimpleNamespace(Reader=FakeReader))
        ocr = EasyOcr(OcrCfg(lang="korean", gpu=True))
        assert seen == {"langs": ["ko", "en"], "gpu": True}
        assert ocr.langs == ["ko", "en"]
        assert ocr.gpu_enabled is True

    def test_readtext_result_is_mapped(self, monkeypatch: pytest.MonkeyPatch, blank: Any) -> None:
        class FakeReader:
            def __init__(self, lang_list: list[str], gpu: bool) -> None:
                pass

            def readtext(self, image: Any) -> list[tuple[list[list[float]], str, str]]:
                return [([[1.4, 2.2], [9, 2], [9, 8], [1, 8]], "hi", "0.87654")]

        monkeypatch.setitem(sys.modules, "easyocr", SimpleNamespace(Reader=FakeReader))
        results = EasyOcr(OcrCfg())._recognize_array(blank)
        assert results == [OcrResult(text="hi", bbox=[(1, 2), (9, 2), (9, 8), (1, 8)], confidence=0.87654)]

    def test_install_failure_tells_how_to_install_manually(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def failing(module_name: str, install_name: str | None = None) -> Any:
            raise ImportError("安装 easyocr 失败: 镜像都连不上")

        monkeypatch.setattr("baibao.ai.ocr.easy_ocr.modutil.import_module", failing)
        with pytest.raises(ImportError, match="pip install easyocr"):
            EasyOcr(OcrCfg())
# endregion


# region ======== PaddleOCR：版本探测 ========
class TestPaddleVersion:
    def test_reads_installed_version(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setitem(sys.modules, "paddleocr", SimpleNamespace(__version__="3.2.0"))
        assert get_paddleocr_version() == "3.2.0"

    def test_unimportable_package_reports_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """装了但导入不了（依赖坏、DLL 加载失败）：返回 None，不抛异常。"""
        monkeypatch.setitem(sys.modules, "paddleocr", None)
        assert get_paddleocr_version() is None

    @pytest.mark.parametrize(
        "version, major",
        [("2.7.3", 2), ("3.0.0", 3), ("4.1", 4), ("", 0), (None, 0), ("x.y", 0)],
    )
    def test_major_version(self, version: str | None, major: int) -> None:
        assert _major_version(version) == major
# endregion


# region ======== PaddleOCR：自动分发 ========
class _FakePaddleOCR:
    """顶替 paddleocr.PaddleOCR：只记下构造参数。"""

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs


def _no_paddleocr(user: str, hint: str) -> Any:
    """顶替 _import_paddleocr：不导入 paddleocr，返回假类。"""
    return _FakePaddleOCR


class TestPaddleDispatcher:
    def test_picks_impl_by_installed_major_version(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(paddle_ocr, "_import_paddleocr", _no_paddleocr)
        monkeypatch.setattr(paddle_ocr, "get_paddleocr_version", lambda: "3.2.0")
        assert PaddleOcr(OcrCfg()).impl == "paddle3"
        monkeypatch.setattr(paddle_ocr, "get_paddleocr_version", lambda: "2.7.3")
        assert PaddleOcr(OcrCfg()).impl == "paddle2"

    def test_gpu_reaches_v2_delegate(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """本机装的是 2.x 时，cfg.gpu 也要传到位，不能在分发这一步弄丢。"""
        seen: dict[str, Any] = {}

        class RecordingPaddleOCR:
            def __init__(self, **kwargs: Any) -> None:
                seen.update(kwargs)

        def recording(user: str, hint: str) -> Any:
            return RecordingPaddleOCR

        monkeypatch.setattr(paddle_ocr, "_import_paddleocr", recording)
        monkeypatch.setattr(paddle_ocr, "get_paddleocr_version", lambda: "2.7.3")
        PaddleOcr(OcrCfg(gpu=True))
        assert seen["use_gpu"] is True

    def test_install_failure_is_reported(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def failing_install(packages: str) -> tuple[bool, str]:
            return (False, "镜像都连不上")

        monkeypatch.setattr(paddle_ocr, "get_paddleocr_version", lambda: None)
        monkeypatch.setattr(pip, "install", failing_install)
        with pytest.raises(ImportError, match="自动安装失败"):
            PaddleOcr(OcrCfg())

    def test_installed_but_broken_explains_itself(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """装完还是导入不了：提示去查依赖，而不是再装一遍。"""
        installed: list[str] = []

        def fake_install(packages: str) -> tuple[bool, str]:
            installed.append(packages)
            return (True, "")

        monkeypatch.setattr(paddle_ocr, "get_paddleocr_version", lambda: None)
        monkeypatch.setattr(pip, "install", fake_install)
        with pytest.raises(ImportError, match="已安装但无法导入"):
            PaddleOcr(OcrCfg())
        assert installed == ["paddleocr"]
# endregion


# region ======== PaddleOCR 2.x 封装 ========
class TestPaddleV2:
    @staticmethod
    def _engine_with(api: Any) -> PaddleOcrV2:
        engine = object.__new__(PaddleOcrV2)
        engine._ocr = api
        engine._use_angle_cls = True
        return engine

    def test_maps_result_lines(self, blank: Any) -> None:
        calls: list[bool] = []

        class Api:
            def ocr(self, image: Any, cls: bool = True) -> Any:
                calls.append(cls)
                return [[[[[1.2, 3.4], [11, 3], [11, 9], [1, 9]], ["hi", 0.87]]]]

        results = self._engine_with(Api())._recognize_array(blank)
        assert results == [OcrResult(text="hi", bbox=[(1, 3), (11, 3), (11, 9), (1, 9)], confidence=0.87)]
        assert calls == [True]  # use_angle_cls 透传给 .ocr(cls=...)

    @pytest.mark.parametrize("empty", [None, [], [None]])
    def test_no_text_shapes(self, blank: Any, empty: Any) -> None:
        def ocr(image: Any, cls: bool = True) -> Any:
            return empty

        engine = self._engine_with(SimpleNamespace(ocr=ocr))
        assert engine._recognize_array(blank) == []

    def test_not_installed_explains_which_version(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setitem(sys.modules, "paddleocr", None)
        with pytest.raises(ImportError, match='2.x：pip install "paddleocr>=2.7,<3"'):
            PaddleOcrV2(OcrCfg())

    def test_cfg_maps_to_paddle_kwargs(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """gpu 对应 use_gpu：默认 False 就是 CPU，不跟着 paddleocr 2.x 自己的默认值（True）走；cpu_threads 不传。"""
        seen: dict[str, Any] = {}

        class RecordingPaddleOCR:
            def __init__(self, **kwargs: Any) -> None:
                seen.update(kwargs)

        def recording(user: str, hint: str) -> Any:
            return RecordingPaddleOCR

        monkeypatch.setattr(paddle_ocr, "_import_paddleocr", recording)
        PaddleOcrV2(OcrCfg())
        assert seen == {"use_angle_cls": True, "lang": "ch", "use_gpu": False}
        PaddleOcrV2(OcrCfg(gpu=True, cpu_threads=8, lang="en", use_angle_cls=False))
        assert seen == {"use_angle_cls": False, "lang": "en", "use_gpu": True}
# endregion


# region ======== PaddleOCR 3.x 封装 ========
_PLAIN_OUTPUT = {
    "rec_texts": ["a", "b"],
    "rec_scores": [0.9, 0.8],
    "rec_polys": [[[0, 0], [9, 0], [9, 9], [0, 9]], [[10, 10], [19, 10], [19, 19], [10, 19]]],
}


class TestPaddleV3:
    @staticmethod
    def _results(data: Any, blank: Any) -> list[OcrResult]:
        def predict(image: Any) -> list[Any]:
            return [SimpleNamespace(json=data)]

        engine = object.__new__(PaddleOcrV3)
        engine._ocr = SimpleNamespace(predict=predict)
        return engine._recognize_array(blank)

    def test_maps_predict_output(self, blank: Any) -> None:
        results = self._results(_PLAIN_OUTPUT, blank)
        assert [(r.text, r.confidence) for r in results] == [("a", 0.9), ("b", 0.8)]
        assert results[1].bbox == [(10, 10), (19, 10), (19, 19), (10, 19)]

    def test_unwraps_res_envelope(self, blank: Any) -> None:
        """paddleocr 3.7+ 把结果再包一层 {'res': {...}}；没有 'res' 的旧结构原样用。"""
        assert [r.text for r in self._results({"res": _PLAIN_OUTPUT}, blank)] == ["a", "b"]
        assert [r.text for r in self._results(_PLAIN_OUTPUT, blank)] == ["a", "b"]

    def test_missing_fields_are_tolerated(self, blank: Any) -> None:
        (result,) = self._results({"rec_texts": ["a"]}, blank)
        assert result == OcrResult(text="a", bbox=[], confidence=0.0)

    def test_no_output_means_no_text(self, blank: Any) -> None:
        def predict(image: Any) -> list[Any]:
            return []

        engine = object.__new__(PaddleOcrV3)
        engine._ocr = SimpleNamespace(predict=predict)
        assert engine._recognize_array(blank) == []

    def test_cfg_maps_to_paddle_kwargs(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """use_angle_cls 对应 use_textline_orientation，gpu 对应 device；关掉文档方向分类、矫正和 mkldnn。"""
        seen: dict[str, Any] = {}

        class RecordingPaddleOCR:
            def __init__(self, **kwargs: Any) -> None:
                seen.update(kwargs)

        def recording(user: str, hint: str) -> Any:
            return RecordingPaddleOCR

        monkeypatch.setattr(paddle_ocr, "_import_paddleocr", recording)
        PaddleOcrV3(OcrCfg(lang="en", gpu=True, cpu_threads=8, use_angle_cls=False))
        assert seen == {
            "use_doc_orientation_classify": False,
            "use_doc_unwarping": False,
            "use_textline_orientation": False,
            "lang": "en",
            "enable_mkldnn": False,
            "device": "gpu:0",
            "cpu_threads": 8,
        }

    def test_not_installed_explains_which_version(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setitem(sys.modules, "paddleocr", None)
        with pytest.raises(ImportError, match='3.x：pip install "paddleocr>=3"'):
            PaddleOcrV3(OcrCfg())
# endregion


# region ======== PaddleOCR：导入失败时的提示 ========
class _InstalledWithoutPaddle:
    """顶替已安装的 paddleocr：它一导入就去拿 paddle，拿不到就报缺这个模块。"""

    def __getattr__(self, name: str) -> Any:
        raise ModuleNotFoundError("No module named 'paddle'", name="paddle")


class TestPaddleImportHints:
    """paddleocr 没装、装了但缺依赖、装了但导不进去：三种情况的提示各不相同。"""

    @staticmethod
    def _hint(monkeypatch: pytest.MonkeyPatch, fake_module: Any) -> str:
        monkeypatch.setitem(sys.modules, "paddleocr", fake_module)
        with pytest.raises(ImportError) as info:
            PaddleOcrV2(OcrCfg())
        return str(info.value)

    def test_not_installed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        hint = self._hint(monkeypatch, None)
        assert "paddleocr 未安装" in hint and 'pip install "paddleocr>=2.7,<3"' in hint

    def test_installed_but_paddle_missing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """装了 paddleocr 2.x、没装 paddlepaddle：说清缺的是 paddle、该装哪个包，不能说成没装。"""
        hint = self._hint(monkeypatch, _InstalledWithoutPaddle())
        assert "paddleocr 已安装" in hint and "paddle" in hint
        assert "pip install paddlepaddle" in hint
        assert "未安装" not in hint

    def test_installed_but_broken_import(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """装了但导不进去（比如版本不对、里面缺东西）：说已安装，带原始报错。"""
        hint = self._hint(monkeypatch, ModuleType("paddleocr"))
        assert "paddleocr 已安装" in hint and "cannot import name 'PaddleOCR'" in hint
        assert "未安装" not in hint
# endregion
