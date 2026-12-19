"""ocr 模块单元测试：坐标换回页面、过滤与排序（桩引擎），外加一次真实识别。"""

from collections.abc import Sequence
from pathlib import Path
from typing import cast

import pytest
from pykunlun.ai.ocr import OcrCfg, OcrEngine, OcrResult

from baibao.ai.ocr import build_ocr_engine
from baibao.office.pdf import ocr as ocr_module
from baibao.office.pdf.ocr import ocr_bitmap
from baibao.office.pdf.raster import Bitmap, make_vision_probe, render_bitmap

pymupdf = pytest.importorskip("pymupdf")


class _FakeEngine:
    """按固定结果返回的假引擎：不加载模型，专测坐标换算与过滤。"""

    def __init__(self, results: list[OcrResult]) -> None:
        self.results = results
        self.calls = 0

    def recognize_with_details(self, image: object) -> list[OcrResult]:
        self.calls += 1
        return self.results


def _result(text: str, box: Sequence[int], conf: float = 0.9) -> OcrResult:
    x0, y0, x1, y1 = box
    return OcrResult(text=text, bbox=[(x0, y0), (x1, y0), (x1, y1), (x0, y1)], confidence=conf)


def _stub(monkeypatch: pytest.MonkeyPatch, results: list[OcrResult]) -> _FakeEngine:
    """把构造引擎的入口换成假引擎。"""
    engine = _FakeEngine(results)

    def build(*args: object, **kwargs: object) -> _FakeEngine:
        return engine

    monkeypatch.setattr(ocr_module, "build_ocr_engine", build)
    return engine


def _shifted_probe(clip: Sequence[float] = (100.0, 50.0, 400.0, 250.0), dpi: float = 144.0,
                   scale: float = 2.0) -> Bitmap:
    probe = make_vision_probe()["bitmap"]
    return Bitmap(probe.pixels, 3, probe.width, probe.height, dpi, scale, list(clip))


def test_ocr_maps_pixels_to_page_and_sorts(monkeypatch: pytest.MonkeyPatch) -> None:
    """像素坐标按位图的 clip 与 scale 换回页面 pt；按先上后左排序；低置信度与无框结果被丢弃。"""
    engine = _stub(monkeypatch, [
        _result("Second", (50, 60, 90, 80)),
        _result("First", (0, 0, 40, 20)),
        _result("Low", (0, 100, 40, 120), conf=0.3),
        OcrResult(text="NoBox", bbox=[], confidence=0.9),
    ])
    items = ocr_bitmap(_shifted_probe(), min_conf=0.5)
    assert [it["text"] for it in items] == ["First", "Second"]
    assert items[0]["page_bbox"] == [100.0, 50.0, 120.0, 60.0]
    assert items[1]["page_bbox"] == [125.0, 80.0, 145.0, 90.0]
    assert items[0]["quad"] == [[0.0, 0.0], [40.0, 0.0], [40.0, 20.0], [0.0, 20.0]]
    assert engine.calls == 1


def test_ocr_reuses_given_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    """传了现成引擎就不再构造，引擎参数被忽略。"""

    def rebuild(*args: object, **kwargs: object) -> None:
        pytest.fail("不应重新构造引擎")

    monkeypatch.setattr(ocr_module, "build_ocr_engine", rebuild)
    engine = _FakeEngine([_result("X", (0, 0, 10, 10))])
    items = ocr_bitmap(_shifted_probe(), engine="paddle", ocr=cast(OcrEngine, engine))  # 假引擎只实现了这一个方法
    assert [it["text"] for it in items] == ["X"]


def test_ocr_real_engine_reads_probe_and_image_region(image_pdf: Path) -> None:
    """真实 rapid 引擎：读得出探针图上的随机字符串，也读得出内嵌图片里的字，页面坐标落在图片区域内。"""
    pytest.importorskip("rapidocr")
    engine = build_ocr_engine("rapid", OcrCfg(lang="en", use_angle_cls=False))

    probe = make_vision_probe()
    assert "".join(it["text"] for it in ocr_bitmap(probe["bitmap"], ocr=engine)).replace(" ", "") == probe["answer"]

    doc = pymupdf.open(image_pdf)
    bitmap = render_bitmap(doc[0], clip=[500, 100, 800, 220], dpi=144)
    items = ocr_bitmap(bitmap, ocr=engine, min_conf=0.5)
    text = " ".join(it["text"] for it in items)
    assert "Photo" in text and "2XL" in text
    assert all(500 <= it["page_bbox"][0] and it["page_bbox"][2] <= 800 for it in items)
    assert all(100 <= it["page_bbox"][1] and it["page_bbox"][3] <= 220 for it in items)
    doc.close()
