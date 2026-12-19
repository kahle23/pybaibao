"""raster 模块单元测试：渲染尺寸与裁剪、坐标换算、叠加层、存图、视觉探针、总览图。"""

from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray

pymupdf = pytest.importorskip("pymupdf")
pytest.importorskip("numpy")

from baibao.office.pdf import display_rect
from baibao.office.pdf.raster import (
    contact_sheet,
    make_vision_probe,
    rect_pt_to_px,
    rect_px_to_pt,
    render_bitmap,
    save_bitmap,
)


def _min(pixels: NDArray[np.uint8]) -> int:
    """
    位图里最小的像素值。

    转成 Python 列表再取，是因为 numpy 的类型存根两边不齐：不带参数的 ``.min()`` mypy 不认，
    ``np.min()`` pyright 又报。
    """
    values: list[int] = pixels.ravel().tolist()
    return min(values)


def test_render_whole_page_and_clip(table_pdf: Path) -> None:
    """整页渲染的尺寸随 dpi 变化；局部渲染只覆盖请求的区域，越界部分被裁掉。"""
    doc = pymupdf.open(table_pdf)
    page = doc[0]
    whole = render_bitmap(page, dpi=72)
    assert (whole.width, whole.height, whole.channels) == (842, 595, 3)
    assert whole.scale == pytest.approx(1.0) and whole.clip == [0, 0, 842, 595]

    part = render_bitmap(page, clip=[100, 100, 300, 200], dpi=144, gray=True)
    assert (part.width, part.height, part.channels) == (400, 200, 1)
    assert part.scale == pytest.approx(2.0) and part.clip == [100, 100, 300, 200]

    clamped = render_bitmap(page, clip=[700, 500, 2000, 2000], dpi=72)
    assert clamped.clip == [700, 500, 842, 595] and clamped.width == 142
    doc.close()


def test_render_rejects_stale_page(text_pdf: Path) -> None:
    """文档增删页后旧页对象失效，渲染时报 ValueError 而不是莫名崩溃。"""
    doc = pymupdf.open(text_pdf)
    stale = doc[0]
    doc.new_page()
    with pytest.raises(ValueError, match="页对象已失效"):
        render_bitmap(stale)
    doc.close()


def test_rect_conversions_round_trip() -> None:
    """像素与页面 pt 互转：位图有原点偏移和非 1 缩放时也算得对。"""
    bitmap = make_vision_probe()["bitmap"]
    bitmap = type(bitmap)(bitmap.pixels, 3, bitmap.width, bitmap.height, 144.0, 2.0, [50.0, 60.0, 350.0, 260.0])
    assert rect_px_to_pt(bitmap, [0, 0, 100, 40]) == [50.0, 60.0, 100.0, 80.0]
    assert rect_pt_to_px(bitmap, [50, 60, 100, 80]) == [0, 0, 100, 40]
    assert rect_pt_to_px(bitmap, [50.3, 60.6, 100.9, 80.2]) == [0, 1, 102, 41]  # 向外取整


def test_overlay_margins_labels_and_source_untouched(table_pdf: Path) -> None:
    """叠加层：位图按留白变大，留白里画出标签，原页面内容不被改动。"""
    doc = pymupdf.open(table_pdf)
    page = doc[0]
    drawings_before = len(page.get_drawings())
    overlay = {
        "margin": {"left": 24, "top": 16, "right": 6, "bottom": 6},
        "rulers": {"step": 100, "font_size": 7},
        "grid": {"x": [60.4, 200.4, 400.4], "y": [100.2, 130.4, 160.4], "font_size": 8},
        "boxes": [{"bbox": [450, 38, 560, 52], "label": "7"}],
    }
    bitmap = render_bitmap(page, dpi=72, overlay=overlay)
    assert bitmap.width == 842 + 30 and bitmap.height == 595 + 22
    assert bitmap.clip == [-24, -16, 848, 601]

    pixels = bitmap.pixels
    assert _min(pixels[:12, 30:]) < 160  # 上边留白里有深色标签
    assert _min(pixels[:, :18]) < 160  # 左边留白里有深色标签
    assert len(page.get_drawings()) == drawings_before  # 原页面没被画花
    doc.close()


def test_overlay_without_margin_draws_no_labels(text_pdf: Path) -> None:
    """不留白时标尺线照画，放不下的标签自动省略，不报错。"""
    doc = pymupdf.open(text_pdf)
    bitmap = render_bitmap(doc[0], dpi=72, overlay={"rulers": {"step": 50}, "grid": {"x": [100, 300], "y": [50, 80]}})
    assert bitmap.width == 842 and bitmap.height == 595
    doc.close()


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("cropped", [False, True])
def test_overlay_keeps_content_identical(text_pdf: Path, rotation: int, cropped: bool) -> None:
    """带叠加层出图，内容区与不带叠加层的渲染逐像素一致；页面带旋转、带裁切框（mediabox 原点不为 0）时也一样。"""
    doc = pymupdf.open(text_pdf)
    page = doc[0]
    if cropped:
        page.set_mediabox(pymupdf.Rect(50, 60, 892, 655))
        doc.xref_set_key(page.xref, "CropBox", "[80 100 812 615]")
        doc[0].insert_text((100, 60), "Inside crop text", fontsize=12)
    page.set_rotation(rotation)
    page = doc[0]
    plain = render_bitmap(page, dpi=72)
    with_margin = render_bitmap(page, dpi=72, overlay={"margin": {"left": 14, "top": 12}})
    assert with_margin.clip == pytest.approx([plain.clip[0] - 14, plain.clip[1] - 12, plain.clip[2], plain.clip[3]])
    # np.array_equal 的存根重载缺类型参数（上游 numpy 存根问题），按行豁免
    assert np.array_equal(with_margin.pixels[12:, 14:], plain.pixels)  # 留白取整像素，内容区原样  # pyright: ignore[reportUnknownMemberType]
    with_rulers = render_bitmap(page, dpi=72, overlay={"margin": {"left": 14, "top": 12}, "rulers": {"step": 100}})
    assert _min(with_rulers.pixels[:10, 20:]) < 200  # 上边留白里有标尺
    doc.close()


def test_save_bitmap_png(tmp_path: Path) -> None:
    """存成 PNG：文件头正确，父目录自动创建。"""
    bitmap = make_vision_probe(dpi=72)["bitmap"]
    out = save_bitmap(bitmap, tmp_path / "嵌套 目录" / "probe.png")
    assert out.exists() and out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_make_vision_probe() -> None:
    """探针答案长度与字符集正确，图不是一片空白。"""
    probe = make_vision_probe(length=8, charset="XYZ")
    assert len(probe["answer"]) == 8 and set(probe["answer"]) <= set("XYZ")
    assert _min(probe["bitmap"].pixels) < 128


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_contact_sheet_thumbnails_match_regions(image_pdf: Path, rotation: int) -> None:
    """总览图：每格一张缩略图，保持长宽比、居中摆放，小图最多放大有限倍；页面带旋转时缩略图和局部出图看到的一样；序号写在格子上方。"""
    doc = pymupdf.open(image_pdf)
    doc[0].set_rotation(rotation)
    page = doc[0]
    raw = sorted((info["bbox"] for info in page.get_image_info()), key=lambda rect: rect[2] - rect[0])
    small, big = (display_rect(page, rect) for rect in (raw[0], raw[-1]))

    bitmap, slots = contact_sheet(doc, [(1, big), (1, small)], cols=2, cell=(150, 150), dpi=72, gap=6, max_upscale=2)
    assert (bitmap.width, bitmap.height) == (6 + 2 * 156, 6 + 150 + 14 + 6)  # 两格并排；每格上方留 14pt 写序号
    assert slots == [[6.0, 65.0, 156.0, 125.0], [225.0, 90.2, 249.0, 99.8]]  # 300×120 的大图缩成 150×60；12×4.8 的小图只放大 2 倍
    # ndarray.reshape 的存根重载缺类型参数（上游 numpy 存根问题），按行豁免
    tiles = render_bitmap(page, clip=big, dpi=144).pixels.reshape(60, 4, 150, 4, 3)  # pyright: ignore[reportUnknownMemberType]
    direct = tiles.mean(axis=(1, 3))
    assert np.abs(bitmap.pixels[65:125, 6:156].astype(float) - direct).mean() < 20  # 缩略图就是那块区域，方向也正
    assert bitmap.pixels[91:99, 226:248].std() > 10  # 小图有内容
    assert _min(bitmap.pixels[8:19, 6:30]) < 100 and _min(bitmap.pixels[8:19, 162:186]) < 100  # 序号 1、2 写在格子上方
    assert doc.page_count == 2  # 来源文档没被改动

    with pytest.raises(ValueError, match="大于 0"):
        contact_sheet(doc, [(1, big)], cols=0)
    with pytest.raises(ValueError, match="页码超出范围"):
        contact_sheet(doc, [(3, big)])
    doc.close()
