"""annotate 模块单元测试：摆放器的找位与避让、标注器的绘制、右栏与附页、字体链、斜排与直接作画。"""

import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest

pymupdf = pytest.importorskip("pymupdf")

from baibao.office.pdf.annotate import (
    AnnotateStyle,
    Annotator,
    AppendixStyle,
    PlacedBox,
    Placer,
)
from baibao.office.pdf.extract import text_items
from baibao.office.pdf.raster import render_bitmap

pytest.importorskip("numpy")

# PyMuPDF 经 importorskip 引入，没有可用的静态类型：文档、页、字体对象一律注解成 Any

PAGE = [0.0, 0.0, 842.0, 595.0]


def _placer(font: Any, **kwargs: Any) -> Placer:
    """起始 6pt、最小 4pt、步长 0.5 的摆放器，可用区域默认整页。"""
    style = AnnotateStyle(font_size=6, min_font_size=4, font_step=0.5)
    return Placer(font, style, bounds=kwargs.pop("bounds", PAGE), **kwargs)


def _placed(box: PlacedBox | None) -> PlacedBox:
    """
    摆放结果收窄：放不下（None）时用例直接失败，后面可以放心读属性。
    """
    assert box is not None
    return box


# region ======== 摆放器 ========
def test_placer_below_right_and_blocking(cjk_font: Any) -> None:
    """下方摆放落在原文下；已占位置不再复用；右侧摆放贴原文右边，限宽放不下返回 None。"""
    placer = _placer(cjk_font)
    anchor = [10, 10, 50, 20]
    box = placer.below("水洗标袋", anchor)
    assert box is not None and box.strategy == "below"
    assert box.rect[0] < 10 and anchor[3] < box.rect[1] < box.lines[0][1]
    placer.add(box)
    assert placer.below("再来一块", anchor) is None
    assert placer.blocked(box.rect) and not placer.blocked([700, 500, 800, 580])
    assert placer.report()[0]["text"] == "水洗标袋"

    right = placer.right("帽子", [120, 10, 140, 20])
    assert right is not None and right.strategy == "right" and right.rect[0] >= 140
    assert placer.right("很长很长的译文放不下", [120, 10, 140, 20], right_limit=142) is None


def test_placer_shrinks_font_and_respects_obstacles(cjk_font: Any) -> None:
    """放不下时逐级缩字号；限高太狠就放弃；障碍物挡住原位时换位置能放下。"""
    anchor = [10, 10, 60, 20]
    free = _placer(cjk_font).below("水洗标袋水洗标袋", anchor, max_width=24)
    assert free is not None and len(free.lines) == 2 and free.font_size == 6
    tight = _placer(cjk_font).below("水洗标袋水洗标袋", anchor, max_width=24, bottom=32)
    assert tight is not None and tight.font_size == 4 and len(tight.lines) == 2 and tight.rect[3] <= 32
    assert _placer(cjk_font).below("水洗标袋水洗标袋", anchor, max_width=24, bottom=30) is None  # 缩到下限还是高

    blocked = _placer(cjk_font, obstacles=[[10, 21, 60, 40]])
    assert blocked.below("水洗标袋", anchor) is None
    moved = blocked.below("水洗标袋", anchor, x=100)
    assert moved is not None and moved.rect[0] < 100


def test_placer_auto_falls_through_ladder(cjk_font: Any) -> None:
    """格内自动找位：下方够高放下方，不够高放右侧；右侧被占、上方也被占的才溢出到格下，不许溢出则放弃；
    右侧被占、上方还有地方的，紧贴原文上方（间距比平时小）放下。"""
    anchor = [70, 111.4, 92.2, 122.4]
    low = [60.4, 100.2, 200.4, 128.4]
    tall = _placer(cjk_font).auto("图片", anchor, cell=[60.4, 100.2, 200.4, 160.4])
    assert tall is not None and tall.strategy == "below" and tall.font_size == 6
    assert _placed(_placer(cjk_font).auto("图片", anchor, cell=low)).strategy == "right"

    big = _placer(cjk_font).auto("图片", anchor, cell=[60.4, 100.2, 200.4, 160.4], font_size=8)  # 起始字号可以单独给
    assert big is not None and big.strategy == "below" and big.font_size == 8
    right_taken = _placer(cjk_font, obstacles=[[95, 111, 199, 122.5]])
    boxed_in = _placer(cjk_font, obstacles=[[95, 111, 199, 122.5], [60.4, 100.2, 200.4, 108]])   # 右侧被占，上方也被占
    assert _placed(boxed_in.auto("图片", anchor, cell=low, try_inside=False)).strategy == "outbelow"
    assert boxed_in.auto("图片", anchor, cell=low, try_inside=False, allow_overflow=False) is None
    near = right_taken.auto("图片", anchor, cell=low, allow_overflow=False)   # 格内另找空位：原文上方贴着格顶的地方
    assert near is not None and near.strategy == "inside" and near.rect[3] <= anchor[1] and near.rect[1] >= low[1]


def test_placer_auto_keeps_chip_off_cell_border(cjk_font: Any) -> None:
    """原文紧贴格子的左边线：底衬不压到边线上（以前伸出去一点，被当成压线，明明放得下却放不下），译文往右挪一点照常放在下方。"""
    cell, line = [60.4, 100.2, 200.4, 160.4], [60.1, 100.2, 60.7, 160.4]   # 格子、格子的左边线（算障碍）
    snug = [61.4, 111.4, 92.2, 122.4]                                       # 原文离左边线只有 1pt
    box = _placer(cjk_font, obstacles=[line]).auto("图片", snug, cell=cell)
    assert box is not None and box.strategy == "below" and box.rect[0] > line[2]
    assert box.lines[0][0] > snug[0]                                        # 挪了多少：底衬宽度加余量，减去原文离边线的距离

    roomy = [80, 111.4, 92.2, 122.4]                                        # 原文离边线远：位置和以前一样
    assert _placed(_placer(cjk_font, obstacles=[line]).auto("图片", roomy, cell=cell)).lines[0][0] == roomy[0]


def test_placer_auto_finds_room_inside_cell(cjk_font: Any) -> None:
    """格子里有张色块小图：正下方被图占着，右侧又窄，就在格子里另找空位——放在图片下面（格内离原文最近的空当），不出格、不压图。"""
    cell, swatch = [60, 180, 116, 244], [64, 195, 96, 227]                  # 56×64 的格子，图占着中间
    name = [62, 184, 110, 194]                                              # 色名在格子顶上
    placer = _placer(cjk_font, obstacles=[swatch, name])
    box = placer.auto("海洋蓝", name, cell=cell, allow_overflow=False)
    assert box is not None and box.strategy == "inside"
    assert box.rect[1] >= swatch[3] and cell[1] < box.rect[1] and box.rect[3] <= cell[3]   # 图下面、格子里面
    assert box.lines[0][0] == name[0] and not placer.blocked(box.rect)                      # 和原文左对齐，什么都不压
    assert placer.auto("海洋蓝", name, cell=cell, allow_overflow=False, try_inside=False) is None


def test_placer_inside_skips_spots_left_of_source(cjk_font: Any) -> None:
    """格里只有原文左下方有空地（原文在格子右上角）：这种位置不要，宁可放不下——读着像左边、下一行的东西。"""
    cell, picture = [60, 100, 140, 160], [90, 116, 138, 158]                # 格子、占着下半部右边的大图
    corner = _placer(cjk_font, obstacles=[picture, [100, 103, 136, 113]])
    assert corner.auto("海洋蓝", [100, 103, 136, 113], cell=cell, allow_overflow=False) is None


def test_placer_auto_covers_a_strip_of_cell_picture(cjk_font: Any) -> None:
    """色块把格子占满、上下都没有空位：贴着原文、压住色块上面的一条放下，盖住的比例有上限，原文绝不压；上沿盖不下这么多
    （max_cover 小）就退到色块下面、字缩一号盖得更少；一点都不许盖（max_cover=0）就放不下。"""
    cell, swatch = [60, 180, 116, 232], [61.6, 195.6, 114.4, 227.6]          # 56×52 的格子，图通宽、占着中下部，底下只剩 4.4pt
    name = [62, 184, 110, 194]
    area = (swatch[2] - swatch[0]) * (swatch[3] - swatch[1])

    def covered(box: PlacedBox) -> float:                                 # 译文盖住了色块多大的面积
        return (max(0.0, min(box.rect[3], swatch[3]) - max(box.rect[1], swatch[1]))
                * max(0.0, min(box.rect[2], swatch[2]) - max(box.rect[0], swatch[0])))

    placer = _placer(cjk_font, obstacles=[swatch, name])
    assert placer.auto("白色", name, cell=cell, allow_overflow=False) is None
    assert placer.auto("白色", name, cell=cell, allow_overflow=False, soft=[swatch], max_cover=0) is None
    box = placer.auto("白色", name, cell=cell, allow_overflow=False, soft=[swatch])
    assert box is not None and box.strategy == "cover"
    assert box.rect[3] <= cell[3] and name[3] <= box.rect[1] < swatch[1] < box.rect[3] < swatch[3]   # 格子里、贴着原文、压着图的上沿
    assert 0 < covered(box) <= 0.35 * area
    tight = placer.auto("白色", name, cell=cell, allow_overflow=False, soft=[swatch], max_cover=0.02)
    assert tight is not None and tight.strategy == "cover" and tight.rect[1] > box.rect[3]   # 上沿盖不下：退到图的下面
    assert 0 < covered(tight) <= 0.02 * area and tight.font_size < box.font_size
    assert placer.auto("白色", name, cell=cell, allow_overflow=False, soft=[swatch], max_cover=0.01) is None   # 缩到头也盖不了这么少


def test_placer_auto_tucks_translation_around_header(cjk_font: Any) -> None:
    """表头格子：文字上下居中、上下各剩 4pt，平时怎么都放不下——挤一点：译文紧贴原文的下方，底衬压过格线一小截（改成不透明）；
    只许伸一点就字缩小，这一招的字号下限可以比平时更低；下方有下一行的文字顶着就换到上方；不许出格、没把格线列进可压的、
    上下都有东西顶着的，都放不下。"""
    cell, header = [60, 100, 116, 122], [68, 104, 108, 116]               # 56×22 的格子，原文上下各剩 4pt
    bottom_line, top_line = [60, 121.7, 116, 122.3], [60, 99.7, 116, 100.3]
    both: list[Sequence[float]] = [header, bottom_line, top_line]

    def tuck(obstacles: Sequence[Sequence[float]] = both, **extra: Any) -> PlacedBox | None:   # 挤一点的默认条件：最多伸出格线 3pt，上下格线都可以压
        options: dict[str, Any] = {"cell": cell, "allow_overflow": False, "spill": 3, "cross": [bottom_line, top_line], **extra}
        return _placer(cjk_font, obstacles=obstacles).auto("颜色规格", header, **options)

    assert tuck(spill=0) is None                                            # 不许出格：还是放不下
    box = tuck()
    assert box is not None and box.strategy == "below" and box.font_size == 6 and box.chip_opacity == 1.0
    assert box.rect[1] >= header[3] and box.rect[3] <= cell[3] + 3         # 在原文下面，伸出格线不超过 3pt
    assert 0 < box.spill <= 3 and box.spill == pytest.approx(box.rect[3] - cell[3])
    assert box.as_dict()["spill"] == pytest.approx(box.spill, abs=0.01)
    smaller = tuck(spill=1.2)
    assert smaller is not None and smaller.font_size < box.font_size and smaller.rect[3] <= cell[3] + 1.2    # 只许伸 1.2pt：字缩一号
    tiny = tuck(spill=0.4, tight_min_font=3.5)
    assert tiny is not None and tiny.font_size == 3.5                     # 这一招的下限可以比平时更低
    assert _placer(cjk_font, obstacles=both).auto("颜色规格", header, cell=cell, allow_overflow=False, spill=3) is None   # 没把格线列进可压的：压不了线
    up = tuck(obstacles=[*both, [62, 122.5, 110, 134.5]])
    assert up is not None and up.strategy == "above" and up.rect[3] <= header[1] and up.spill > 0   # 下一行的字顶着格线：换到上方
    crowded = [*both, [62, 122.5, 110, 134.5], [62, 93, 110, 97.4]]       # 上一行的字也顶着上边线
    assert tuck(obstacles=crowded) is None
    # 原文的字迹比外框小一圈（字母上、下留给伸出去的笔画的那一截是空的）：间距按字迹留，字框里的空当让给译文，不出格也放得下
    inked = tuck(spill=0, ink=[69, 105.6, 107, 112.6])
    assert inked is not None and inked.strategy == "below" and inked.spill == 0 and inked.chip_opacity is None
    assert 112.6 <= inked.rect[1] < header[3] and inked.rect[3] <= cell[3] - 0.7   # 紧贴字迹、还在外框里，没碰到格线
    calls: list[int] = []

    def ink_probe() -> list[float]:  # 也可以给个量字迹的函数
        calls.append(1)
        return [69, 105.6, 107, 112.6]

    lazy = tuck(spill=0, ink=ink_probe)
    assert lazy is not None and lazy.rect == inked.rect and len(calls) == 1           # 轮到这一招量了一次，结果一样
    assert tuck(spill=0, ink=lambda: None) is None                                   # 量不出来：照旧按外框算，还是放不下


def test_placer_auto_forces_translation_beside_source(cjk_font: Any) -> None:
    """原文附近实在放不下、又非要放在附近（不进右栏）：硬塞——下方、上方、各个字号里挑压住得最少的，
    表格线压了不要紧，字自己的原文框永远不压；字压到了别的字的，不垫底衬、字加白边。不开 force 照旧放不下。"""
    cell, header = [60, 100, 116, 122], [68, 104, 108, 116]
    bottom_line, top_line = [60, 121.7, 116, 122.3], [60, 99.7, 116, 100.3]
    crowded = [header, bottom_line, top_line, [62, 122.5, 110, 134.5], [62, 93, 110, 97.4]]   # 上、下一行的字都顶着格线

    def force(**extra: Any) -> PlacedBox | None:
        return _placer(cjk_font, obstacles=crowded).auto("颜色规格", header, cell=cell, force=True, **extra)

    assert _placer(cjk_font, obstacles=crowded).auto("颜色规格", header, cell=cell) is None   # 溢出到格下也被下一行挡着
    assert force() is not None and _placed(force(light=[bottom_line, top_line])).strategy == "forced"
    squeezed = _placed(force(light=[bottom_line, top_line]))
    assert squeezed.rect[3] <= header[1] and squeezed.rect[1] < top_line[1]     # 下一行的字压得多，换到上方：只压到上一行字的边
    assert squeezed.chip is True and squeezed.chip_opacity == 1.0 and squeezed.spill == pytest.approx(cell[1] - squeezed.rect[1])
    assert header[3] <= squeezed.rect[1] or squeezed.rect[3] <= header[1]       # 自己的原文框没压
    pinned = _placer(cjk_font, obstacles=[header, [62, 116.5, 110, 134.5], [62, 90, 110, 103.5]])
    on_text = pinned.auto("颜色规格", header, cell=cell, force=True)             # 上、下紧挨着都是字：怎么放都压到字
    assert on_text is not None and on_text.chip is False and on_text.halo == pytest.approx(on_text.font_size * 0.08)
    assert pinned.auto("", header, cell=cell, force=True) is None                # 译文是空的：没什么可塞的
    # 上下都紧挨着别的字、右边空着：塞到原文右侧，和原文顶边对齐，什么都不压，底衬照垫
    wide = _placer(cjk_font, obstacles=[header, [68, 116.5, 116, 134.5], [68, 90, 116, 103.5]])
    aside = wide.auto("颜色规格", header, cell=[60, 100, 200, 122], try_inside=False, force=True)
    assert aside is not None and aside.strategy == "forced" and aside.rect[0] > header[2] and abs(aside.rect[1] - header[1]) < 1.0
    assert aside.chip is True and aside.chip_opacity is None and aside.spill == 0 and not wide.blocked(aside.rect, ignore=[header])
    assert _placed(_placer(cjk_font).auto("颜色规格", [760, 100, 800, 112], try_inside=False, force=True)).rect[2] <= 840  # 不写出页面


def test_placer_below_centered_under_narrow_source(cjk_font: Any) -> None:
    """原文很窄：译文以原文的水平中心为中心，按实际宽度算（以前整块居中、字靠左，短译文偏到左下角，看着像下一行的）。"""
    anchor = [264.2, 52.8, 283.0, 64.1]                                     # "Men" 那么窄
    box = _placer(cjk_font).below("男", anchor, max_width=39, centered=True)
    assert box is not None and box.rect[0] > anchor[0]
    assert (box.rect[0] + box.rect[2]) / 2 == pytest.approx((anchor[0] + anchor[2]) / 2)
    assert _placed(_placer(cjk_font).below("男", anchor, max_width=39)).lines[0][0] == anchor[0]   # 不要求居中：和原文左对齐
    edge = _placer(cjk_font).below("男", [3, 10, 8, 20], centered=True)      # 原文贴着页面左边：往里收，不出界
    assert edge is not None and edge.rect[0] >= 2 and edge.rect[0] < 4


def test_placer_above(cjk_font: Any) -> None:
    """原文在页面最底下：下方放不下，译文贴着原文顶边放在正上方；上方也被占就放不下。"""
    footer = [700, 570, 780, 584]                                           # 页高 595，下方只剩 11pt
    box = _placer(cjk_font).above("第 2 页，共 18 页", footer)
    assert box is not None and box.strategy == "above" and box.rect[3] <= footer[1] and box.lines[0][0] == footer[0]
    assert _placer(cjk_font, obstacles=[[600, 500, 800, 569]]).above("第 2 页，共 18 页", footer) is None


def test_placer_area_explicit_centered(cjk_font: Any) -> None:
    """指定区域摆放受底边约束；绝对坐标不避让不垫底衬；居中摆放以中心点对齐。"""
    placer = _placer(cjk_font)
    area = placer.area("毛圈布面料说明文字", [300, 300], 40, bottom=320)
    assert area is not None and area.rect[3] <= 320 and len(area.lines) == 2 and area.font_size == 6
    squeezed = placer.area("毛圈布面料说明文字", [300, 300], 40, bottom=308)
    assert squeezed is not None and len(squeezed.lines) == 1 and squeezed.font_size == 4  # 缩到 4pt 才排成一行
    assert placer.area("毛圈布面料说明文字", [300, 300], 40, bottom=304) is None

    explicit = placer.explicit("标题译文\n第二行", 300, 20, font_size=8)
    assert explicit.lines[0][:2] == (300, 20) and explicit.lines[1][1] > 20 and explicit.chip is False
    centered = placer.centered("表头", 400, 50, font_size=8)
    assert centered.lines[0][0] < 400 < centered.rect[2] and centered.lines[0][1] == 50


def test_placer_stack_fills_region_top_down(cjk_font: Any) -> None:
    """右栏式堆叠：按原文位置起步但不互相压；装不下的那条返回 None。"""
    region = [210, 100, 300, 140]
    results = _placer(cjk_font).stack([("第一条", 110), ("第二条", 100), ("第三条", 125)], region, gap=2, pad=2)
    assert all(r is not None for r in results)
    first, second, third = (_placed(r) for r in results)
    assert first.rect[1] >= 110 - 6 and second.rect[1] >= first.rect[3]
    assert third.rect[3] <= 140
    assert _placer(cjk_font).stack([("很长" * 200, 100)], region) == [None]


def test_placer_stack_accepts_per_entry_font_size(cjk_font: Any) -> None:
    """条目自带起始字号：第三项生效，None 回到统一的 font_size。"""
    region = [210, 100, 300, 160]
    big, default, small = _placer(cjk_font).stack([("第一条", 100, 12), ("第二条", 100, None), ("第三条", 100, 5)], region)
    assert big is not None and default is not None and small is not None
    assert big.font_size == 12 and default.font_size == _placer(cjk_font).style.font_size and small.font_size == 5
    assert big.rect[3] > small.rect[3] - small.rect[1] + 100            # 字大的那条占的高度更大


def test_style_from_mapping_ignores_unknown_keys() -> None:
    """从字典构造样式：认识的字段生效，不认识的忽略。"""
    style = AnnotateStyle.from_mapping({"font_size": 7, "halo": 0, "unknown": 1})
    assert style.font_size == 7 and style.halo == 0 and "unknown" not in vars(style)


def test_placer_wrap_text_with_real_font(cjk_font: Any) -> None:
    """摆放器用真字体的度量断行：PyMuPDF 的 Font 直接当 pykunlun.text.layout 的量宽器用。"""
    two = cjk_font.text_length("水洗", fontsize=6)
    assert _placer(cjk_font).wrap_text("水洗标袋", font_size=6, max_width=two) == ["水洗", "标袋"]
# endregion


# region ======== 标注器 ========
def test_annotator_draw_and_save(table_pdf: Path, tmp_path: Path, cjk_font_path: Path) -> None:
    """摆好的译文能画到页上并保存；重开后文字可检索、字体已嵌入。"""
    doc = pymupdf.open(table_pdf)
    annotator = Annotator(doc)
    placer = annotator.placer(1)
    assert placer.bounds == PAGE
    anchor = [450, 38, 560, 52]
    box = placer.right("技术包", anchor)
    assert box is not None
    placer.add(box)
    assert annotator.draw(1) == [box]

    out = annotator.save(tmp_path / "out.pdf")
    reopened = pymupdf.open(out)
    assert "技术包" in reopened[0].get_text()
    assert any("+" in font[3] for font in reopened[0].get_fonts())  # 子集化后的嵌入字体名带加号
    assert "Image" in reopened[0].get_text()  # 原文还在
    doc.close()


def test_annotator_draws_spilled_chip_opaque(tmp_path: Path, cjk_font_path: Path) -> None:
    """压过格线的底衬是不透明的：格线在它底下看不见；文字照常写在上面，原文一个字没动。"""
    doc = pymupdf.open()
    page = doc.new_page(width=842, height=595)
    for y in (100, 122):
        page.draw_line((60, y), (100, y), color=(0, 0, 0), width=0.8)
    page.insert_text((66, 113.3), "Notes", fontsize=9)
    source = text_items(page)[0]["bbox"]
    lines = [[60, 99.7, 100, 100.3], [60, 121.7, 100, 122.3]]
    annotator = Annotator(doc, style=AnnotateStyle(font_path=str(cjk_font_path)))
    box = annotator.placer(1, obstacles=[source, *lines]).auto("备注", source, cell=[60, 100, 100, 122], allow_overflow=False,
                                                                spill=3, cross=lines)
    assert box is not None and box.spill > 0 and box.chip_opacity == 1.0
    annotator.placer(1).add(box)
    annotator.draw(1)
    reopened = pymupdf.open(annotator.save(tmp_path / "spilled.pdf"))
    assert "Notes" in reopened[0].get_text() and "备注" in reopened[0].get_text()   # 英文还在，中文写上了
    edge = 122 if box.rect[3] > 122 else 100                             # 底衬压过去的那条格线
    x = box.rect[0] + 0.45                                               # 底衬左边的留白里：有底衬、没有字
    pixel = reopened[0].get_pixmap(dpi=300, clip=pymupdf.Rect(x, edge, x, edge), alpha=False).pixel(0, 0)
    assert min(pixel) > 250                                              # 线被不透明的底衬盖住了，看到的是白的
    doc.close()


def test_annotator_draws_forced_translation_without_chip(tmp_path: Path, cjk_font_path: Path) -> None:
    """硬塞时字压到了别的字：不垫底衬、字加白边，底下的英文还在（垫了底衬，0.9 的白一盖，英文就看不见了）。"""
    doc = pymupdf.open()
    page = doc.new_page(width=842, height=595)
    for y in (104, 116, 128):                                             # 三行挨着的英文，中间那行是要翻译的
        page.insert_text((66, y), "Sample Sample", fontsize=9)
    sources = [item["bbox"] for item in text_items(page)]
    annotator = Annotator(doc, style=AnnotateStyle(font_path=str(cjk_font_path)))
    placer = annotator.placer(1, obstacles=[*sources, [sources[1][2] + 1, 95, 400, 140]])   # 右侧也被占着
    box = placer.auto("样品", sources[1], try_right=False, try_inside=False, force=True, font_size=6)
    assert box is not None and box.strategy == "forced" and box.chip is False and box.halo and box.spill == 0

    def black(document: Any) -> int:                                      # 译文框里的黑像素（英文的笔画）
        pix = document[0].get_pixmap(dpi=288, clip=pymupdf.Rect(*box.rect), alpha=False)
        # numpy 存根的 frombuffer / reshape 重载缺类型参数（上游存根问题），按行豁免
        pixels = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[..., :3]  # pyright: ignore[reportUnknownMemberType]
        return int((pixels < 100).all(axis=2).sum())

    before = black(doc)
    placer.add(box)
    annotator.draw(1)
    reopened = pymupdf.open(annotator.save(tmp_path / "forced.pdf"))
    assert "Sample Sample" in reopened[0].get_text() and "样品" in reopened[0].get_text()
    assert black(reopened) >= before * 0.4                               # 没垫底衬：英文的笔画大半还在
    doc.close()

def test_annotator_widen_adds_sidebar(table_pdf: Path, tmp_path: Path, cjk_font_path: Path) -> None:
    """加宽页面得到右栏：页宽增加、栏有底色、摆放器可用区域同步放大、译文能排进栏里。"""
    doc = pymupdf.open(table_pdf)
    annotator = Annotator(doc)
    before = doc[0].rect.width
    sidebar = annotator.widen(1, width=200)
    assert doc[0].rect.width == pytest.approx(before + 200)
    assert sidebar == pytest.approx([before, 0, before + 200, 595])
    bounds = annotator.placer(1).bounds
    assert bounds is not None and bounds[2] == pytest.approx(before + 200)

    boxes = annotator.placer(1).stack([("右栏第一条", 20), ("右栏第二条", 60)], sidebar)
    assert all(b is not None for b in boxes)
    for item in boxes:
        annotator.placer(1).add(_placed(item))
    annotator.draw(1)
    reopened = pymupdf.open(annotator.save(tmp_path / "wide.pdf"))
    text = reopened[0].get_text()
    assert "右栏第一条" in text and "右栏第二条" in text
    pixel = reopened[0].get_pixmap(dpi=72, clip=pymupdf.Rect(before + 100, 300, before + 120, 320)).pixel(5, 5)
    assert all(240 <= channel <= 248 for channel in pixel)  # 0.96 灰底
    doc.close()


@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_annotator_widen_rotated_page(rotation: int) -> None:
    """页面带旋转时栏仍加在"看起来的"右侧：显示宽度增加指定值，原文的显示位置不动，栏里有底色。"""
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=200)
    page.insert_text((40, 100), "Original text", fontsize=12)
    page.set_rotation(rotation)
    before = [it["bbox"] for it in text_items(doc[0])]
    shown_width = doc[0].rect.width
    annotator = Annotator(doc)
    sidebar = annotator.widen(1, width=50)
    page = doc[0]
    assert page.rect.width == pytest.approx(shown_width + 50)
    assert sidebar[0] == pytest.approx(shown_width) and sidebar[2] - sidebar[0] == pytest.approx(50)
    after = [v for it in text_items(page) for v in it["bbox"]]
    assert after == pytest.approx([v for box in before for v in box])  # 显示坐标不变，之前取好的原文位置照用
    assert all(it["bbox"][2] <= sidebar[0] for it in text_items(page))  # 原文都在栏左边
    pixel = page.get_pixmap(dpi=72, clip=pymupdf.Rect(shown_width + 10, 100, shown_width + 12, 102)).pixel(0, 0)
    assert all(240 <= channel <= 248 for channel in pixel)  # 栏里铺了 0.96 灰底
    doc.close()


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_annotator_widen_keeps_cropbox(rotation: int) -> None:
    """可视范围比 mediabox 小的页（带裁切框）：加宽后可视范围只多出右栏，原文的显示位置不动。"""
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=200)
    page.insert_text((90, 100), "Inside crop", fontsize=12)  # 原始坐标 (90, 100)，落在裁切框 [70 80 330 230] 里
    page.set_mediabox(pymupdf.Rect(50, 60, 350, 260))
    doc.xref_set_key(page.xref, "CropBox", "[70 80 330 230]")  # 原始坐标；故意不对称
    page.set_rotation(rotation)
    before = [it["bbox"] for it in text_items(doc[0])]
    shown = (doc[0].rect.width, doc[0].rect.height)
    assert shown == pytest.approx((260, 150) if rotation in (0, 180) else (150, 260))  # 转了 90° 宽高互换

    sidebar = Annotator(doc).widen(1, width=40)
    page = doc[0]
    assert (page.rect.width, page.rect.height) == pytest.approx((shown[0] + 40, shown[1]))
    after = [v for it in text_items(page) for v in it["bbox"]]
    assert after == pytest.approx([v for box in before for v in box])
    assert sidebar[0] == pytest.approx(shown[0]) and sidebar[2] - sidebar[0] == pytest.approx(40)
    pixel = page.get_pixmap(dpi=72, clip=pymupdf.Rect(shown[0] + 10, 10, shown[0] + 12, 12)).pixel(0, 0)
    assert all(240 <= channel <= 248 for channel in pixel)  # 底色铺在栏里，没跑到别处
    assert page.cropbox != page.mediabox  # 裁切框还在，原来的可视范围没被放开
    doc.close()


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_annotator_draw_on_cropped_page(tmp_path: Path, cjk_font_path: Path, rotation: int) -> None:
    """mediabox 原点不为 0、又带裁切框的页：译文照样落在显示坐标指定的位置，字是正的。"""
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=200)
    page.insert_text((90, 100), "Inside crop", fontsize=12)
    page.set_mediabox(pymupdf.Rect(50, 60, 350, 260))
    doc.xref_set_key(page.xref, "CropBox", "[70 80 330 230]")
    page.set_rotation(rotation)
    annotator = Annotator(doc, style=AnnotateStyle(halo=0))
    box = annotator.placer(1).explicit("国一", 20, 40, font_size=6)
    annotator.placer(1).add(box)
    annotator.draw(1)

    reopened = pymupdf.open(annotator.save(tmp_path / "cropped.pdf"))
    _assert_translation_upright_at(reopened[0], 20, 40, "国一")
    doc.close()
    reopened.close()


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_annotator_draw_on_rotated_page(tmp_path: Path, cjk_font_path: Path, rotation: int) -> None:
    """按显示坐标落的译文，页面转正看就在那个位置、字是正的；存盘重开也一样，还能取到字。"""
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=200)
    page.insert_text((40, 100), "Original text", fontsize=12)
    page.set_rotation(rotation)
    annotator = Annotator(doc, style=AnnotateStyle(halo=0))
    box = annotator.placer(1).explicit("国一", 20, 40, font_size=6)
    annotator.placer(1).add(box)
    annotator.draw(1)

    reopened = pymupdf.open(annotator.save(tmp_path / "rotated.pdf"))
    page = reopened[0]
    assert (page.rect.width, page.rect.height) == pytest.approx((200, 300) if rotation in (90, 270) else (300, 200))
    assert "Original text" in page.get_text()  # 原文还在
    _assert_translation_upright_at(page, 20, 40, "国一")
    doc.close()
    reopened.close()


def test_default_style_text_is_extracted_once(tmp_path: Path, cjk_font_path: Path) -> None:
    """默认样式下成品里的译文只出现一遍：复制、搜索不会得到重复的行（描边光晕默认关，靠底衬保证可读）。"""
    doc = pymupdf.open()
    doc.new_page(width=300, height=200)
    style = AnnotateStyle(font_path=str(cjk_font_path))
    assert style.halo == 0 and style.chip
    annotator = Annotator(doc, style=style)
    box = annotator.placer(1).explicit("国一", 20, 40, font_size=6)
    annotator.placer(1).add(box)
    annotator.draw(1)
    reopened = pymupdf.open(annotator.save(tmp_path / "once.pdf"))
    assert reopened[0].get_text().count("国一") == 1
    doc.close()
    reopened.close()


def _red_ink(page: Any, clip: Any) -> tuple[list[float], float]:
    """渲染一小块（每 pt 4 像素），返回红色译文墨迹的外接框（换算回 pt）和重心 x；没有红墨迹返回空框和 0。"""
    pix = page.get_pixmap(dpi=288, clip=clip)
    # numpy 存根的 frombuffer / reshape / nonzero 重载缺类型参数（上游存根问题），按行豁免
    pixels = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[..., :3].astype(int)  # pyright: ignore[reportUnknownMemberType]
    mask = (pixels[..., 0] - pixels[..., 1] > 40) & (pixels[..., 0] - pixels[..., 2] > 40)
    ys, xs = np.nonzero(mask)  # pyright: ignore[reportUnknownMemberType]
    if not len(xs):
        return [], 0.0
    box = [clip.x0 + xs.min() / 4, clip.y0 + ys.min() / 4, clip.x0 + xs.max() / 4, clip.y0 + ys.max() / 4]
    return box, clip.x0 + float(xs.mean()) / 4


def _assert_translation_upright_at(page: Any, x: float, baseline: float, text: str) -> None:
    """译文落在显示坐标 (x, baseline)：位置对、字是正的（"国一"墨多的国在前，正立时重心偏左）、能取到字。"""
    assert text in page.get_text()
    box, centroid = _red_ink(page, pymupdf.Rect(x - 10, baseline - 15, x + len(text) * 6 + 10, baseline + 10))
    assert box[0] == pytest.approx(x, abs=0.8) and box[2] == pytest.approx(x + len(text) * 6, abs=1.2)
    assert box[1] == pytest.approx(baseline - 5, abs=1.2) and box[3] <= baseline + 1
    assert centroid < (box[0] + box[2]) / 2  # 倒过来的话重心偏右


def test_append_translation_page(text_pdf: Path, tmp_path: Path, cjk_font_path: Path) -> None:
    """附页插在指定页之后，带标题、编号、原文与译文；装不下自动续页；空条目不插页。"""
    doc = pymupdf.open(text_pdf)
    annotator = Annotator(doc)
    assert annotator.append_translation_page(1, []) == [] and doc.page_count == 2

    created = annotator.append_translation_page(
        1, [{"text": "第一行在这里", "source": "line one is here"}, {"text": "第二行", "label": "R2"}]
    )
    assert created == [2] and doc.page_count == 3
    appendix = doc[1].get_text()
    assert "第 1 页译文" in appendix and "[1]" in appendix and "line one is here" in appendix
    assert "第一行在这里" in appendix and "[R2]" in appendix and "第二行" in appendix
    assert "line two follows" in doc[2].get_text()  # 原第 2 页顺延到第 3 页，内容还在

    many = [{"text": "译文" * 30, "source": "source text " * 20} for _ in range(80)]
    pages = annotator.append_translation_page(3, many, title="补充译文")
    assert len(pages) >= 2
    assert "补充译文" in doc[pages[0] - 1].get_text() and "补充译文（续）" in doc[pages[1] - 1].get_text()
    annotator.save(tmp_path / "appendix.pdf")
    doc.close()


def test_append_translation_page_style(text_pdf: Path) -> None:
    """附页版式都能配：栏数（条目短时两栏省纸）、带不带原文、编号写法、页面尺寸；不合法的栏数、编号写法报错。"""
    doc = pymupdf.open(text_pdf)
    annotator = Annotator(doc)
    many = [{"text": "译文" * 30, "source": "source text " * 20} for _ in range(60)]
    one_column = annotator.append_translation_page(1, many, style=AppendixStyle(columns=1, number_format=""))
    assert "[" not in doc[one_column[0] - 1].get_text() and "source text" in doc[one_column[0] - 1].get_text()
    two_columns = annotator.append_translation_page(one_column[-1], many, style=AppendixStyle(columns=2))
    first = doc[two_columns[0] - 1]
    lines = text_items(first)
    column_width = (first.rect.width - 36 * 2 - 18) / 2
    assert any(line["bbox"][2] <= 36 + column_width for line in lines)  # 第一栏排了字
    assert any(line["bbox"][0] > 36 + column_width for line in lines)  # 排满了换到第二栏

    small = pymupdf.open()
    small.new_page(width=300, height=200)
    annotator = Annotator(small)
    short = [{"text": f"第{number}条译文"} for number in range(20)]
    one = annotator.append_translation_page(1, short, style=AppendixStyle(columns=1))
    two = annotator.append_translation_page(one[-1], short, style=AppendixStyle(columns=2))
    assert len(two) < len(one)  # 条目短，单栏页尾留白多；两栏排得满，用的纸少
    bare = annotator.append_translation_page(
        two[-1], [{"text": "只有译文", "source": "source text", "label": "R9"}],
        style=AppendixStyle(show_source=False, number_format="{n}.", size=(900, 300), text_color=(0, 0, 1)),
    )
    page = small[bare[0] - 1]
    content = page.get_text()
    assert "source text" not in content and "R9" not in content and "1." in content and "只有译文" in content
    assert (page.rect.width, page.rect.height) == pytest.approx((900, 300))

    with pytest.raises(ValueError):
        annotator.append_translation_page(1, [{"text": "x"}], style=AppendixStyle(columns=0))
    with pytest.raises(ValueError):
        annotator.append_translation_page(1, [{"text": "x"}], style=AppendixStyle(number_format="{nope}"))
    assert AppendixStyle.from_mapping({"columns": 3, "nope": 1}).columns == 3
    small.close()
    doc.close()
# endregion


# region ======== 字体链 ========
def _latin_font_path() -> Path:
    """系统里一个只覆盖拉丁字母的字体文件；找不到就跳过依赖它的用例。"""
    for candidate in ("C:/Windows/Fonts/arial.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf",
                      "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if Path(candidate).is_file():
            return Path(candidate)
    pytest.skip("系统里没有找到常见的拉丁字体")


def test_font_chain_picks_font_that_can_write_the_text(tmp_path: Path, cjk_font_path: Path) -> None:
    """字体链：每段译文用链上第一个能写出它的字体，宽度按那个字体量；也能手动指定；两个字体嵌进同一份 PDF。"""
    latin = _latin_font_path()
    doc = pymupdf.open()
    doc.new_page(width=300, height=200)
    annotator = Annotator(doc, style=AnnotateStyle(font_path=[latin, cjk_font_path], halo=0))
    assert cast(Any, annotator.font).name == pymupdf.Font(fontfile=str(latin)).name  # 链的第一个字体
    placer = annotator.placer(1)
    plain = placer.explicit("ABC", 20, 40)
    mixed = placer.explicit("ABC 中文", 20, 80)
    forced = placer.explicit("ABC", 20, 120, font=1)
    assert (plain.font, mixed.font, forced.font) == (0, 1, 1)  # 拉丁字体写不了中文，往后找；也能点名用第二个
    latin_width = pymupdf.Font(fontfile=str(latin)).text_length("ABC", fontsize=5.7)
    cjk_width = pymupdf.Font(fontfile=str(cjk_font_path)).text_length("ABC", fontsize=5.7)
    assert plain.rect[2] - plain.rect[0] == pytest.approx(latin_width, abs=0.01)
    assert forced.rect[2] - forced.rect[0] == pytest.approx(cjk_width, abs=0.01)
    for box in (plain, mixed, forced):
        placer.add(box)
    annotator.draw(1)
    names = sorted(font[4] for font in doc[0].get_fonts())  # (xref, 扩展名, 类型, 字体名, 资源名, 编码)
    assert "baibao_zh" in names and "baibao_zh1" in names
    reopened = pymupdf.open(annotator.save(tmp_path / "chain.pdf"))
    assert "ABC 中文" in reopened[0].get_text()
    reopened.close()

    with pytest.raises(IndexError):
        Annotator(pymupdf.open(), style=AnnotateStyle(font_path=str(cjk_font_path))).placer(1).explicit("ABC", 0, 0, font=2)
    with pytest.raises(ValueError):
        Annotator(doc, style=AnnotateStyle(font_path=[]))  # 一个字体文件都没给
    doc.close()
# endregion


# region ======== 斜排、竖排与直接作画 ========
@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("angle", [0, 30, 90, 180, -45, 120])
def test_explicit_angle_is_the_baseline_direction(rotation: int, angle: int) -> None:
    """斜排的字画上去，方向角就是显示坐标里的基线方向，字身落在对的一侧，外接矩形包得住；页面带旋转、带裁切框时也一样。

    位置看实际墨迹，不看取字工具给的外框：后者一律按"字身在基线上方"算，遇到倒着写的字、转了 180 度的页面会算反。
    """
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=200)
    page.set_mediabox(pymupdf.Rect(50, 60, 350, 260))
    doc.xref_set_key(page.xref, "CropBox", "[70 80 330 230]")
    page.set_rotation(rotation)
    annotator = Annotator(doc)
    box = annotator.placer(1).explicit("ABCD", 40, 60, font_size=6, angle=angle)
    annotator.placer(1).add(box)
    annotator.draw(1)

    found = [item for item in text_items(doc[0]) if item["text"] == "ABCD"]
    assert len(found) == 1 and box.angle == angle
    radians = math.radians(angle)
    assert found[0]["dir"] == pytest.approx((math.cos(radians), math.sin(radians)), abs=0.02)
    ink, _ = _red_ink(doc[0], pymupdf.Rect(10, 10, 90, 110))
    assert ink[0] >= box.rect[0] - 0.3 and ink[1] >= box.rect[1] - 0.3  # 墨迹在外接矩形里
    assert ink[2] <= box.rect[2] + 0.3 and ink[3] <= box.rect[3] + 0.3
    assert ink[2] - ink[0] > 1 and ink[3] - ink[1] > 1  # 不论文档怎么转、字怎么斜，都真画出来了
    if angle == 0:
        assert ink[3] <= 60.5 and ink[2] - ink[0] == pytest.approx(box.rect[2] - box.rect[0], abs=0.6)  # 字身在基线上方
    elif angle == 180:
        assert ink[1] >= 59.5  # 倒过来写，字身在基线下方
    elif angle == 90:
        assert ink[0] >= 39.5  # 从上到下写：字顶朝右，字身在基线右侧
    elif angle == 270:
        assert ink[2] <= 40.5  # 从下到上写：字顶朝左，字身在基线左侧
    doc.close()


def test_explicit_vertical_stacks_characters(cjk_font: Any) -> None:
    """竖排：一个字一行、自上而下，空白不占位；多行斜排时后一行沿基线的垂直方向错开；两者不能同时要。"""
    placer = _placer(cjk_font)
    box = placer.explicit("中文 字", 100, 50, vertical=True)
    assert [line[2] for line in box.lines] == ["中", "文", "字"] and {line[0] for line in box.lines} == {100}
    assert box.lines[0][1] < box.lines[1][1] < box.lines[2][1] and box.rect[0] == 100 and box.rect[3] > box.lines[-1][1]
    assert box.angle == 0 and box.chip is False

    tilted = placer.explicit("国一\n国二", 100, 50, angle=90)
    assert tilted.lines[0][:2] == (100, 50) and tilted.lines[1][0] < 100 and tilted.lines[1][1] == pytest.approx(50)
    assert tilted.angle == 90 and tilted.rect[1] == pytest.approx(50, abs=0.01)  # 从上到下写，顶边就在起点；下一行在左边
    with pytest.raises(ValueError):
        placer.explicit("中文", 100, 50, vertical=True, angle=30)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_draw_primitives_and_image_follow_display_coords(tmp_path: Path, rotation: int) -> None:
    """画框、画线、画多边形、贴图都落在显示坐标指定的位置；页面带旋转、带裁切框时图还是正的。"""
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=200)
    page.set_mediabox(pymupdf.Rect(50, 60, 350, 260))
    doc.xref_set_key(page.xref, "CropBox", "[70 80 330 230]")
    page.set_rotation(rotation)
    annotator = Annotator(doc)
    annotator.draw_rect(1, [20, 20, 60, 50], fill=(0, 0, 1))
    annotator.draw_line(1, [5, 5], [15, 15], color=(1, 0, 0), width=2)
    annotator.draw_polyline(1, [[70, 20], [110, 20], [90, 45]], fill=(0, 1, 0), stroke=(0, 0, 0))
    mark = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 20), False)  # 白底，左上角涂黑
    mark.clear_with(255)
    mark.set_rect(pymupdf.IRect(0, 0, 10, 10), (0, 0, 0))
    annotator.draw_image(1, mark.tobytes("png"), [20, 70, 80, 100], keep_proportion=False)

    reopened = pymupdf.open(annotator.save(tmp_path / "draw.pdf"))
    page = reopened[0]
    assert len(page.get_images()) == 1 and len(page.get_drawings()) == 3
    bitmap = render_bitmap(page, dpi=72)

    def rgb(x: float, y: float) -> tuple[int, ...]:
        """显示坐标 (x, y) 处的像素颜色。"""
        return tuple(int(value) for value in bitmap.pixels[int(y * bitmap.scale), int(x * bitmap.scale), :3])

    assert rgb(40, 35) == (0, 0, 255) and rgb(10, 10) == (255, 0, 0) and rgb(90, 30) == (0, 255, 0)
    assert rgb(23, 73) == (0, 0, 0)  # 黑块在图片左上角，也就是显示矩形的左上角：图是正的
    assert rgb(77, 73) == (255, 255, 255) and rgb(23, 97) == (255, 255, 255) and rgb(77, 97) == (255, 255, 255)
    assert rgb(120, 73) == (255, 255, 255)  # 矩形外面没铺到图
    reopened.close()
    doc.close()


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_draw_text_puts_marker_where_told(tmp_path: Path, rotation: int) -> None:
    """直接写字落在给的基线位置、用给的字号和颜色；带描边时字周围铺一圈白边（宽度按 pt 算），压在深色内容上也看得清；页面带旋转、带裁切框时字是正的。"""
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=200)
    page.set_mediabox(pymupdf.Rect(50, 60, 350, 260))
    doc.xref_set_key(page.xref, "CropBox", "[70 80 330 230]")
    page.set_rotation(rotation)
    annotator = Annotator(doc)
    width = annotator.text_width("12", 12)
    assert 10 < width < 16  # 两位数字，12 号字
    annotator.draw_rect(1, [20, 20, 140, 50], fill=(0, 0, 0))  # 黑底，模拟压在深色内容上
    annotator.draw_text(1, 40, 40, "12", size=12, color=(1, 0, 0), halo=0.5)
    annotator.draw_text(1, 100, 40, "7", size=12, color=(1, 0, 0), angle=90)
    annotator.draw_text(1, 80, 100, "12", size=12, color=(1, 0, 0))

    reopened = pymupdf.open(annotator.save(tmp_path / "marker.pdf"))
    page = reopened[0]
    assert page.get_text().count("12") == 3  # 描边那一层也是字：带描边的出现两遍，不带的一遍
    ink, _ = _red_ink(page, pymupdf.Rect(30, 25, 58, 45))
    again, _ = _red_ink(page, pymupdf.Rect(70, 85, 108, 105))
    assert [b - a for a, b in zip(ink, again)] == pytest.approx([40, 60, 40, 60], abs=0.3)  # 给哪就写哪
    assert 40 <= ink[0] < 42 and 40 + width - 2 < ink[2] <= 40 + width  # 字落在给的宽度里，两侧的留白看字体
    assert ink[3] == pytest.approx(40, abs=1.0) and 40 - 12 * 0.8 < ink[1] < 40 - 12 * 0.6  # 数字没有下伸部分，底边就在基线；字高对得上字号

    bitmap = render_bitmap(page, dpi=288)
    patch = bitmap.pixels[int(26 * bitmap.scale):int(44 * bitmap.scale), int(36 * bitmap.scale):int(58 * bitmap.scale), :3]
    gray = (abs(patch[..., 0] - patch[..., 1]) < 40) & (abs(patch[..., 0] - patch[..., 2]) < 40) & (patch[..., 0] > 50)
    assert 6 * 16 < int(gray.sum()) < 30 * 16  # 红字外面真铺了白边，0.5pt 宽：周长几十 pt × 0.5pt 的十几平方 pt
    assert all(int(value) == 0 for value in bitmap.pixels[int(23 * bitmap.scale), int(60 * bitmap.scale), :3])  # 离字远的地方还是黑的

    tilted, _ = _red_ink(page, pymupdf.Rect(90, 25, 115, 45))
    assert 40 <= tilted[1] < 41.5 and 100 <= tilted[0] < 101  # 从给的基线点起笔
    assert tilted[3] <= 40 + annotator.text_width("7", 12) and tilted[2] > 100 + 12 * 0.5  # 90 度是从上往下写，字身在基线右侧
    reopened.close()

    with pytest.raises(IndexError):
        annotator.draw_text(1, 40, 40, "12", size=12, color=(1, 0, 0), font=5)
    doc.close()
# endregion
