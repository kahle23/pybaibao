"""extract 模块单元测试：文字层、图片区域、矢量与位图表格线、归格与合并、旋转页的显示坐标。"""

import math
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pytest

pymupdf = pytest.importorskip("pymupdf")

from pykunlun.math.geometry import enclosing_rect, union_rects
from pykunlun.text import group_cells, merge_boxes

from baibao.office.pdf import render_bitmap
from baibao.office.pdf.extract import (
    display_rect,
    image_regions,
    page_rect,
    raster_grid,
    text_items,
    vector_grid,
)

# PyMuPDF 经 importorskip 引入，没有可用的静态类型：渲染出的位图对象注解成 Any


def _has_ink(pix: Any, dark: int = 235) -> bool:
    """渲染结果里有没有比 ``dark`` 更深的像素；用来验证"给的坐标处确实有东西"。"""
    # numpy 存根的 frombuffer / reshape 重载缺类型参数（上游存根问题），按行豁免；结果按 Any 用
    pixels: Any = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)  # pyright: ignore[reportUnknownMemberType]
    return bool(pixels[..., :3].min() < dark)


def test_text_items_line_granularity_and_invisible(text_pdf: Path) -> None:
    """按行取文字层：顺序先上后左、字号正确、隐藏文字可识别并可在 include_invisible=False 时丢弃。"""
    doc = pymupdf.open(text_pdf)
    items = text_items(doc[0])
    assert [it["text"] for it in items] == ["Hello Style No. PAD08-001", "100% Polyester French terry", "HIDDEN OCR TEXT"]
    assert [it["visible"] for it in items] == [True, True, False]
    assert items[0]["size"] == pytest.approx(12, abs=0.1)
    assert items[0]["bbox"][0] == pytest.approx(50, abs=0.5)
    assert items[0]["bbox"][3] <= items[1]["bbox"][1]  # 第一行在第二行上方

    visible_only = text_items(doc[0], include_invisible=False)
    assert [it["text"] for it in visible_only] == [it["text"] for it in items[:2]]
    doc.close()


def test_text_items_block_and_word_granularity(text_pdf: Path) -> None:
    """块粒度把同一文本块的多行用换行拼接；词粒度按单词拆。"""
    doc = pymupdf.open(text_pdf)
    blocks = text_items(doc[1], granularity="block")
    assert len(blocks) == 1 and blocks[0]["text"] == "line one is here\nline two follows"

    words = text_items(doc[1], granularity="word")
    assert [w["text"] for w in words][:4] == ["line", "one", "is", "here"]
    assert all(w["size"] > 0 for w in words)

    with pytest.raises(ValueError, match="granularity"):
        text_items(doc[1], granularity="char")
    doc.close()


def test_image_regions_filters_icon_and_full_page(image_pdf: Path) -> None:
    """大图带原生分辨率返回；小图标被最小尺寸滤掉；整页扫描图默认跳过，可关掉开关取回。"""
    doc = pymupdf.open(image_pdf)
    regions = image_regions(doc[0])
    assert len(regions) == 1
    assert regions[0]["bbox"] == pytest.approx([500, 100, 800, 220], abs=0.5)
    assert (regions[0]["width"], regions[0]["height"]) == (600, 240)
    assert regions[0]["native_dpi"] == pytest.approx(144, abs=0.1)
    assert regions[0]["xref"] > 0

    assert image_regions(doc[1]) == []
    assert len(image_regions(doc[1], skip_full_page=False)) == 1
    assert len(image_regions(doc[0], min_size=(1, 1))) == 2  # 放宽最小尺寸后小图标也算
    doc.close()


def test_vector_grid_fills_strokes_and_exclusions(table_pdf: Path) -> None:
    """填充细矩形与彩色描边线都算表格线；粗色带不算；页脚通栏线默认剔除；两头搭不上别的线的默认出局。"""
    doc = pymupdf.open(table_pdf)
    page = doc[0]
    grid = vector_grid(page)
    assert grid["x"] == pytest.approx([60.4, 200.4, 400.4], abs=0.2)
    assert grid["y"] == pytest.approx([100.4, 130.4, 160.4], abs=0.2)
    assert len(grid["hlines"]) == 3 and len(grid["vlines"]) == 3  # 蓝线、页脚线两头搭不上别的线，默认出局

    # 关掉筛选：蓝色描边线、页脚通栏线都回来，蓝线 100 与灰线 100.4 并成一条
    raw = vector_grid(page, skip_footer=False, linked_only=False)
    assert raw["x"] == pytest.approx([60.4, 200.4, 400.4, 450], abs=0.2)
    assert raw["y"] == pytest.approx([100.2, 130.4, 160.4, 570.4], abs=0.2)
    assert len(raw["hlines"]) == 5 and len(raw["vlines"]) == 4  # 横线：3 条灰 + 1 条蓝 + 页脚；竖线：3 条灰 + 1 条蓝
    assert vector_grid(page, skip_footer=True, linked_only=False)["y"] == pytest.approx([100.2, 130.4, 160.4], abs=0.2)

    # 粗细门槛卡在 0.8 与 1.0 之间：填充细矩形留下，1pt 的蓝色描边线出局
    assert vector_grid(page, max_thick=0.9)["x"] == pytest.approx([60.4, 200.4, 400.4], abs=0.2)
    # 亮度门槛调到 0.5：灰色填充线（0.75）出局，只剩蓝色描边线；那两条各有一头悬空，关掉筛选才看得到
    assert vector_grid(page, max_fill=0.5)["hlines"] == [] and vector_grid(page, max_fill=0.5)["vlines"] == []
    dark_only = vector_grid(page, max_fill=0.5, linked_only=False)
    assert dark_only["hlines"] == [[450, 100, 650]] and dark_only["vlines"] == [[450, 100, 160]]
    doc.close()


def test_vector_grid_drops_decorative_rules(tmp_path: Path) -> None:
    """标题下的装饰线挨着下面的表格：不筛的话正文被圈进格子，默认筛掉后只剩真正的表格线。"""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.draw_line((50, 66), (545, 66), width=2)
    for y in (150, 180, 210):
        page.draw_line((50, y), (200, y), width=0.6)
    for x in (50, 200):
        page.draw_line((x, 150), (x, 210), width=0.6)
    assert vector_grid(page, linked_only=False)["y"] == pytest.approx([66.0, 150.0, 180.0, 210.0], abs=0.2)
    assert vector_grid(page)["y"] == pytest.approx([150.0, 180.0, 210.0], abs=0.2)
    doc.close()


# region ======== 位图表格线 ========
_TEXT_SPOTS = {"Image": (80, 118), "CHIP01": (80, 148), "Description": (230, 118), "Washing chip pocket": (230, 148)}
_CELLS = {"Image": [60, 100, 200, 130], "CHIP01": [60, 130, 200, 160],
          "Description": [200, 100, 400, 130], "Washing chip pocket": [200, 130, 400, 160]}


def _scanned(point: tuple[float, float], angle: float) -> tuple[float, float]:
    """页面上一点扫描歪斜 ``angle`` 度之后的位置（绕页面中心旋转）。"""
    rad = math.radians(angle)
    dx, dy = point[0] - 421.0, point[1] - 297.5
    return 421.0 + math.cos(rad) * dx - math.sin(rad) * dy, 297.5 + math.sin(rad) * dx + math.cos(rad) * dy


def _scanned_cell(cell: Sequence[float], spot: tuple[float, float], angle: float) -> list[float]:
    """歪了之后把 ``spot`` 围住的那个格子：四条边都是斜的，各取它在 ``spot`` 所在位置上的坐标。"""
    x0, y0, x1, y1 = cell
    at = _scanned(spot, angle)

    def edge(start: tuple[float, float], end: tuple[float, float], along: int) -> float:
        """线段 start-end 沿 ``along`` 轴走到 ``spot`` 的位置时，另一条轴上的值。"""
        a, b = _scanned(start, angle), _scanned(end, angle)
        return a[1 - along] + (b[1 - along] - a[1 - along]) * (at[along] - a[along]) / (b[along] - a[along])

    return [edge((x0, y0), (x0, y1), 1), edge((x0, y0), (x1, y0), 0),
            edge((x1, y0), (x1, y1), 1), edge((x0, y1), (x1, y1), 0)]


@pytest.mark.parametrize(("angle", "dpi", "paper"), [(0.0, 300, 1.0), (0.3, 300, 1.0), (1.0, 150, 1.0), (2.0, 300, 0.75)])
def test_raster_grid_finds_cells_on_scanned_tables(scan_pdf: Callable[..., Path], angle: float, dpi: int, paper: float) -> None:
    """扫描件没有矢量线，在位图上找出来的线照样把文字围进各自的格子：直的、歪 2 度的、150 dpi 线发灰的、纸发灰的都行。"""
    doc = pymupdf.open(scan_pdf(angle=angle, dpi=dpi, paper=paper))
    page = doc[0]
    assert vector_grid(page)["hlines"] == [] and page.get_text().strip() == ""   # 是扫描件：没有矢量线，也没有文字层
    grid = raster_grid(render_bitmap(page, dpi=300))
    assert len(grid["x"]) == 3 and len(grid["y"]) == 3
    for text, spot in _TEXT_SPOTS.items():
        x, y = _scanned(spot, angle)
        found = enclosing_rect(x, y, grid["hlines"], grid["vlines"])
        assert found == pytest.approx(_scanned_cell(_CELLS[text], spot, angle), abs=0.8), text
    doc.close()


def test_raster_grid_options(scan_pdf: Callable[..., Path]) -> None:
    """关掉筛选后蓝色那两条、页脚通栏线都回来；歪得多的线默认切成小段，tilt=0 时整条算直的；固定阈值认不出灰纸上的线。"""
    doc = pymupdf.open(scan_pdf())
    bitmap = render_bitmap(doc[0], dpi=300)
    clean = raster_grid(bitmap)
    assert clean["x"] == pytest.approx([60.2, 200.2, 400.2], abs=0.3) and clean["y"] == pytest.approx([100.3, 130.3, 160.3], abs=0.3)
    assert len(clean["hlines"]) == 3 and len(clean["vlines"]) == 3
    raw = raster_grid(bitmap, linked_only=False)
    assert any(abs(x - 450) < 0.6 for x in raw["x"]) and any(abs(y - 570) < 0.6 for y in raw["y"])
    fixed = raster_grid(bitmap, threshold=200)                        # 干净的白纸扫描件，固定阈值找出来的和自适应一样
    assert fixed["x"] == pytest.approx(clean["x"]) and fixed["y"] == pytest.approx(clean["y"])
    assert len(fixed["hlines"]) == 3 and len(fixed["vlines"]) == 3
    doc.close()

    doc = pymupdf.open(scan_pdf(angle=1.0))
    bitmap = render_bitmap(doc[0], dpi=300)
    tilted = raster_grid(bitmap)
    assert len(tilted["x"]) == 3 and len(tilted["hlines"]) > 3        # 斜线切成几段高度不变的小段
    flat = raster_grid(bitmap, tilt=0)
    assert len(flat["hlines"]) == 3 and len(flat["vlines"]) == 3      # 不切：每条斜线算一条，位置取中间
    doc.close()

    doc = pymupdf.open(scan_pdf(paper=0.75))
    bitmap = render_bitmap(doc[0], dpi=300)
    assert raster_grid(bitmap, threshold=200)["x"] == []              # 灰纸整张都比阈值暗，固定阈值下全是墨迹
    assert len(raster_grid(bitmap)["x"]) == 3
    doc.close()


def test_group_cells_and_free_items(table_pdf: Path) -> None:
    """格内文字按行列归格并带格边界；表格外的标题算散文字；无网格时全是散文字。"""
    doc = pymupdf.open(table_pdf)
    items = text_items(doc[0])
    grid = vector_grid(doc[0])
    result = group_cells(items, grid)
    cells = {(c["row"], c["col"]): c["text"] for c in result["cells"]}
    assert cells == {(0, 0): "Image", (1, 0): "CHIP01", (0, 1): "Description", (1, 1): "Washing chip pocket"}
    cell = result["cells"][0]
    assert cell["rect"][0] == pytest.approx(60.4, abs=0.2) and cell["rect"][3] == pytest.approx(130.4, abs=0.2)
    assert [f["text"] for f in result["free"]] == ["TECHPACK"]

    no_grid = group_cells(items, {"x": [], "y": []})
    assert no_grid["cells"] == [] and len(no_grid["free"]) == len(items)

    top_left = group_cells(items, grid, anchor="topleft", joiner="|")
    assert top_left["cells"][0]["text"] == "Image"  # 换锚点不影响这组数据
    doc.close()


def test_merge_boxes_keeps_order_of_sideways_lines() -> None:
    """侧排的文字：转到自己的方向上合并，行序不颠倒、标题和段落也不会因为"左对齐"被并到一起。"""
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=400)
    page.insert_text((200, 60), "First line here", fontsize=11, rotate=270)       # 自上而下读，下一行在左边
    page.insert_text((186, 60), "Second line here", fontsize=11, rotate=270)
    page.insert_text((120, 60), "Sideways title", fontsize=18, rotate=270)
    items = text_items(page)
    assert all(abs(it["dir"][0]) < 0.01 and abs(abs(it["dir"][1]) - 1) < 0.01 for it in items)
    merged = merge_boxes(items)
    assert [b["text"] for b in merged] == ["Sideways title", "First line here\nSecond line here"]
    lines = [it for it in items if "line here" in it["text"]]
    assert merged[1]["bbox"] == pytest.approx(union_rects(it["bbox"] for it in lines))      # 转出去再转回来不走样
    first = next(i for i, it in enumerate(items) if it["text"] == "First line here")
    assert merged[1]["item_indices"][0] == first                                           # 成员下标按阅读顺序记
    doc.close()


def test_text_items_writing_direction_follows_page_rotation(text_pdf: Path) -> None:
    """书写方向跟着页面旋转换算：不旋转时朝右（[1, 0]），页面转 90° 后文字在显示坐标里是竖着的。"""
    doc = pymupdf.open(text_pdf)
    assert text_items(doc[0])[0]["dir"] == [1.0, 0.0]
    doc[0].set_rotation(90)
    assert text_items(doc[0])[0]["dir"] == [0.0, 1.0]                               # 朝右的方向转成了朝下
    doc.close()
# endregion


# region ======== 旋转页 ========
@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_rotated_page_gives_display_coordinates(table_pdf: Path, image_pdf: Path, rotation: int) -> None:
    """带旋转的页：文字、图片、表格线给的坐标都是"转正之后看到的样子"，拿去裁图正好裁到东西，读序也正常。"""
    plain = pymupdf.open(table_pdf)
    doc = pymupdf.open(table_pdf)
    doc[0].set_rotation(rotation)
    page = doc[0]
    shown = page.rect

    items = text_items(page)
    assert sorted(it["text"] for it in items) == sorted(it["text"] for it in text_items(plain[0]))  # 字都在
    assert [(it["bbox"][1], it["bbox"][0]) for it in items] == sorted((it["bbox"][1], it["bbox"][0]) for it in items)
    for item in items:
        x0, y0, x1, y1 = item["bbox"]
        assert shown.x0 <= x0 < x1 <= shown.x1 and shown.y0 <= y0 < y1 <= shown.y1  # 都落在页面内
        assert _has_ink(page.get_pixmap(dpi=72, clip=pymupdf.Rect(item["bbox"])))  # 坐标处确实有字

    grid = vector_grid(page)
    # 页脚那条通栏线、蓝色那两条各有一头悬空，默认出局；转不转都只剩表格的 3 条横线、3 条竖线
    assert len(grid["hlines"]) == 3 and len(grid["vlines"]) == 3
    for x0, y, x1 in grid["hlines"]:
        assert _has_ink(page.get_pixmap(dpi=72, clip=pymupdf.Rect(x0, y - 0.5, x1, y + 0.5)))
    for x, y0, y1 in grid["vlines"]:
        assert _has_ink(page.get_pixmap(dpi=72, clip=pymupdf.Rect(x - 0.5, y0, x + 0.5, y1)))
    plain.close()
    doc.close()

    # 图片：页面坐标 (500, 100, 800, 220) 那块图，转正后在页面的另一侧，位置有确定值
    doc = pymupdf.open(image_pdf)
    doc[0].set_rotation(rotation)
    page = doc[0]
    expected = {
        90: [595 - 220, 500, 595 - 100, 800],
        180: [842 - 800, 595 - 220, 842 - 500, 595 - 100],
        270: [100, 842 - 800, 220, 842 - 500],
        0: [500, 100, 800, 220],
    }[rotation]
    regions = image_regions(page)
    assert regions[0]["bbox"] == pytest.approx(expected, abs=0.6)
    assert _has_ink(page.get_pixmap(dpi=72, clip=pymupdf.Rect(expected)))
    doc.close()


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_cropped_rotated_page_coordinates_match_rendering(rotation: int) -> None:
    """mediabox 原点不为 0、带裁切框、带旋转的页：文字框正好框住渲染出来的字，框外一圈是白的。"""
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=200)
    page.insert_text((90, 100), "Inside crop", fontsize=12)
    page.set_mediabox(pymupdf.Rect(50, 60, 350, 260))
    doc.xref_set_key(page.xref, "CropBox", "[70 80 330 230]")
    page.set_rotation(rotation)
    page = doc[0]
    items = text_items(page)
    assert [it["text"] for it in items] == ["Inside crop"]
    x0, y0, x1, y1 = items[0]["bbox"]
    assert 0 <= x0 < x1 <= page.rect.width and 0 <= y0 < y1 <= page.rect.height
    assert _has_ink(page.get_pixmap(dpi=144, clip=pymupdf.Rect(x0, y0, x1, y1)))  # 框里有字
    for strip in ((x0 - 6, y0 - 6, x1 + 6, y0 - 1), (x0 - 6, y1 + 1, x1 + 6, y1 + 6),
                  (x0 - 6, y0, x0 - 1, y1), (x1 + 1, y0, x1 + 6, y1)):
        assert not _has_ink(page.get_pixmap(dpi=144, clip=pymupdf.Rect(strip)))  # 框外留白处没有字
    doc.close()


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_display_and_page_rect_round_trip(table_pdf: Path, rotation: int) -> None:
    """显示坐标与页面坐标互转：来回一趟回到原处；页面坐标随旋转各不相同，显示坐标不转时才等于页面坐标。"""
    doc = pymupdf.open(table_pdf)
    doc[0].set_rotation(rotation)
    page = doc[0]
    shown = display_rect(page, [60, 100, 400, 160])
    assert page_rect(page, shown) == pytest.approx([60, 100, 400, 160], abs=0.05)
    if rotation == 0:
        assert shown == pytest.approx([60, 100, 400, 160])
    else:
        assert shown != pytest.approx([60, 100, 400, 160])
        width, height = shown[2] - shown[0], shown[3] - shown[1]
        assert (round(width), round(height)) == ((60, 340) if rotation in (90, 270) else (340, 60))  # 转了就横竖互换
    doc.close()
# endregion
