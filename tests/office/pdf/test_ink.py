"""ink 模块单元测试：墨迹掩码、外接框、候选文字框、框吸附、找直线。"""

from collections.abc import Callable
from typing import TYPE_CHECKING, TypeAlias

import numpy as np
import pytest

from baibao.office.pdf.ink import (
    find_lines,
    find_text_boxes,
    ink_bbox,
    ink_mask,
    snap_to_ink,
    text_ink_mask,
)
from baibao.office.pdf.raster import Bitmap

if TYPE_CHECKING:
    from numpy.typing import NDArray

pytest.importorskip("numpy")

_Pixels: TypeAlias = "NDArray[np.uint8]"
"""测试里手绘的灰度位图（高 × 宽 × 1，uint8）。"""


def _bitmap(width: int, height: int, paint: Callable[[_Pixels], None] | None = None) -> Bitmap:
    """造一张白底位图，paint(像素数组) 负责往上涂黑。"""
    pixels = np.full((height, width, 1), 255, dtype=np.uint8)
    if paint is not None:
        paint(pixels)
    return Bitmap(pixels, 1, width, height, 72.0, 1.0, [0.0, 0.0, float(width), float(height)])


def _blot(pixels: _Pixels, x0: int, y0: int, x1: int, y1: int) -> None:
    pixels[y0:y1, x0:x1] = 0


def _sample(pixels: _Pixels) -> None:
    """两行"字"（小黑块模拟字形，行内有 1 像素和 5 像素的小间隙、19 像素的大间隙）、一条通栏细线、一根竖线。"""
    for x in (10, 14, 18, 22, 30, 34, 38, 60, 64):  # 第一行：三簇 [10,25) [30,41) [60,67)
        _blot(pixels, x, 10, x + 3, 20)
    for x in (10, 14, 18, 26):  # 第二行：一簇 [10,29)（最后一块隔着 5 像素）
        _blot(pixels, x, 40, x + 3, 50)
    _blot(pixels, 0, 61, 200, 63)  # 横向表格线：通栏、很矮
    _blot(pixels, 150, 5, 152, 90)  # 竖向表格线：通高、很窄


def test_ink_mask_and_bbox() -> None:
    """暗像素算墨迹；反相后反过来；外接框只框住指定范围内的墨迹。"""
    bitmap = _bitmap(50, 40, lambda px: _blot(px, 10, 5, 20, 15))
    mask = ink_mask(bitmap)
    assert mask.shape == (40, 50) and mask.sum() == 100 and mask[5, 10] and not mask[0, 0]
    assert ink_mask(bitmap, invert=True).sum() == 40 * 50 - 100
    assert ink_bbox(mask) == [10, 5, 20, 15]
    assert ink_bbox(mask, region=[0, 0, 50, 4]) is None  # 范围内无墨迹

    def beside_rule(px: _Pixels) -> None:  # 字的左边、底下各贴着一条格线
        _blot(px, 10, 5, 20, 15)
        px[0:40, 0] = 0
        px[39, :] = 0

    ruled = ink_mask(_bitmap(50, 40, beside_rule))
    assert ink_bbox(ruled) == [0, 0, 50, 40]                             # 线也算墨迹：外框撑到了边上
    assert ink_bbox(ruled, drop_rules=True) == [10, 5, 20, 15]           # 去掉线：只要字
    assert ink_bbox(ruled, drop_rules=True, region=[0, 16, 50, 40]) is None   # 范围里只剩线：没有字

    blue = Bitmap(np.full((4, 4, 3), (10, 10, 250), dtype=np.uint8), 3, 4, 4, 72, 1, [0, 0, 4, 4])
    assert ink_mask(blue).sum() == 16  # 蓝色像素亮度低，算墨迹
    yellow = Bitmap(np.full((4, 4, 3), (250, 250, 10), dtype=np.uint8), 3, 4, 4, 72, 1, [0, 0, 4, 4])
    assert ink_mask(yellow).sum() == 0  # 黄色像素亮度高，不算墨迹


def test_ink_mask_adaptive_contrast() -> None:
    """固定阈值只认比它暗的像素：复印发灰的纸整张都算墨迹，白纸上的浅灰线又漏掉；和周围最亮处比，两种都认得。"""
    def faint(px: _Pixels) -> None:
        _blot(px, 20, 30, 180, 33)  # 黑线
        _blot(px, 20, 60, 180, 63)
        px[60:63, 20:180] = 210  # 白纸上的浅灰线

    bitmap = _bitmap(200, 100, faint)
    fixed = ink_mask(bitmap)
    assert fixed[31, 100] and not fixed[61, 100] and not fixed[0, 0]
    adaptive = ink_mask(bitmap, threshold=None)
    assert adaptive[31, 100] and adaptive[61, 100] and not adaptive[0, 0] and not adaptive[45, 100]

    def photocopied(px: _Pixels) -> None:
        px[:] = 190  # 复印发灰的纸
        px[30:33, 20:180] = 140  # 纸上的线

    gray = _bitmap(200, 100, photocopied)
    assert ink_mask(gray).all()  # 固定阈值下整张纸都是墨迹
    assert ink_mask(gray, threshold=None).sum() == 3 * 160

    def dark(px: _Pixels) -> None:
        px[:] = 30
        px[30:33, 20:180] = 200  # 深底上的浅线

    assert ink_mask(_bitmap(200, 100, dark), threshold=None, invert=True).sum() == 3 * 160
    night = ink_mask(_bitmap(200, 100, dark), threshold=None)  # 不反相：深底是"墨迹"，浅线本身不是
    assert not night[31, 100] and night[20, 100] and not night[0, 0]


def test_text_ink_mask_reads_dark_or_light_paper() -> None:
    """字是深是浅都认得：深色像素占了大半的是深底浅字，按浅色找；其余按深色找。"""

    def letters(px: _Pixels) -> None:  # 浅底深字
        _blot(px, 10, 40, 60, 52)

    day = _bitmap(200, 100, letters)
    assert (text_ink_mask(day) == ink_mask(day, threshold=None)).all() and text_ink_mask(day).sum() == 50 * 12

    def night(px: _Pixels) -> None:  # 深底浅字（白字，_blot 画的是黑的，这里手涂）
        px[:] = 30
        px[40:52, 10:60] = 255

    mask = text_ink_mask(_bitmap(200, 100, night))
    assert mask.sum() == 50 * 12 and mask[45, 30] and not mask[0, 0]


def test_find_text_boxes_strips_rules_then_segments() -> None:
    """先剔表格线再切：两行字各自成框，小间隙并段、大间隙分段，横竖表格线都不出现在结果里。"""
    mask = ink_mask(_bitmap(200, 100, _sample))
    boxes = find_text_boxes(mask)
    assert [(b["bbox"], b["band"]) for b in boxes] == [
        ([10, 10, 41, 20], 0), ([60, 10, 67, 20], 0), ([10, 40, 29, 50], 1)
    ]

    narrow = find_text_boxes(mask, gap_x=3)  # 间隙门槛收窄：5 像素的间隙也分段
    assert [b["bbox"] for b in narrow] == [[10, 10, 25, 20], [30, 10, 41, 20], [60, 10, 67, 20],
                                           [10, 40, 21, 50], [26, 40, 29, 50]]
    assert [b["bbox"] for b in find_text_boxes(mask, gap_x=25)[:1]] == [[10, 10, 67, 20]]  # 放大：整行并成一段
    assert find_text_boxes(mask, line_gap=1) == boxes  # 行间距远大于门槛，结果不变
    assert find_text_boxes(mask, gap_x_ratio=0.6) == boxes  # 默认门槛 = 行高 10 像素 × 0.6
    split = find_text_boxes(mask, gap_x_ratio=0.3)  # 门槛收到 3 像素：5 像素的间隙也分段
    assert [b["bbox"] for b in split][:2] == [[10, 10, 25, 20], [30, 10, 41, 20]]


def test_find_text_boxes_without_rule_stripping_degenerates() -> None:
    """关掉剔线后，通栏线把整页连成一团，只剩一个巨框——说明剔线这步是必要的。"""
    mask = ink_mask(_bitmap(200, 100, _sample))
    boxes = find_text_boxes(mask, rule_min_width_ratio=2, rule_min_height_ratio=2)
    assert boxes == [{"bbox": [0, 5, 200, 90], "band": 0}]


def test_snap_to_ink_tightens_and_tolerates_offset() -> None:
    """偏大偏歪的框收紧到墨迹上；压住两行则两行都保留；空白处原样返回。"""
    mask = ink_mask(_bitmap(200, 100, _sample))
    assert snap_to_ink(mask, [8, 8, 27, 22]) == [9, 9, 26, 21]  # 四周各外扩 pad=1
    assert snap_to_ink(mask, [28, 12, 44, 18], pad=0) == [30, 10, 41, 20]  # 框偏了也能吸回去
    assert snap_to_ink(mask, [5, 5, 45, 55]) == [9, 9, 42, 51]  # 同时压住两行，两行都算
    assert snap_to_ink(mask, [90, 80, 120, 90]) == [90, 80, 120, 90]  # 空白处：原样返回
    assert snap_to_ink(mask, [10, 10, 20, 20], max_grow=0, pad=0) == [10, 10, 20, 20]  # 不许外扩时不出原框


def test_find_text_boxes_gap_scales_with_text_height() -> None:
    """切分门槛跟着字高走：同样 12 像素的空隙，大字之间算同一行，小字之间算两段。"""
    # 画布留够高，免得字块被当成竖向表格线剔掉
    def big_glyphs(px: _Pixels) -> None:  # 字高 40，间隙 12
        _blot(px, 10, 10, 50, 50)
        _blot(px, 62, 10, 100, 50)

    def small_glyphs(px: _Pixels) -> None:  # 字高 8，间隙 12
        _blot(px, 10, 10, 18, 18)
        _blot(px, 30, 10, 38, 18)

    big = _bitmap(300, 120, big_glyphs)
    small = _bitmap(300, 40, small_glyphs)
    assert len(find_text_boxes(ink_mask(big))) == 1
    assert len(find_text_boxes(ink_mask(small))) == 2


def test_find_lines_keeps_long_thin_straights() -> None:
    """长、细、直的留下：中间 2 格以内的断口算连着；短了、粗了（色块）、零星噪点都不算。"""
    def paint(px: _Pixels) -> None:
        _blot(px, 20, 30, 170, 33)  # 横线：长 150、粗 3
        px[30:33, 100:102] = 255  # 中间断 2 格
        _blot(px, 60, 10, 63, 90)  # 竖线：长 80、粗 3
        _blot(px, 10, 60, 36, 63)  # 横线：只有 26 长
        _blot(px, 200, 20, 260, 40)  # 色块：60×20
        _blot(px, 120, 70, 124, 74)  # 噪点

    found = find_lines(ink_mask(_bitmap(300, 100, paint)), min_len=60, max_thick=8)
    assert found == {"hlines": [[20, 31, 170, 31]], "vlines": [[61, 10, 61, 90]]}


def test_find_lines_gap_up_to_bridge() -> None:
    """断口不超过 ``bridge`` 才算一条线：断 10 格，默认断成两段；bridge 放到 12 就接上了。"""
    def paint(px: _Pixels) -> None:
        _blot(px, 20, 30, 170, 33)
        px[30:33, 100:110] = 255

    mask = ink_mask(_bitmap(300, 100, paint))
    assert find_lines(mask, min_len=60, max_thick=8)["hlines"] == [[20, 31, 100, 31], [110, 31, 170, 31]]
    assert find_lines(mask, min_len=60, max_thick=8, bridge=12)["hlines"] == [[20, 31, 170, 31]]


def test_find_lines_tilted_line_and_crossings() -> None:
    """略歪的线给出两个头各自的位置；两头有竖线交叉穿过，交叉处量出来偏粗也不把它带偏；拐了弯的不算直线。"""
    def tilted(px: _Pixels) -> None:
        for x in range(20, 240):  # 从 (20, 40) 歪到 (239, 52) 的线，粗 3
            y = round(40 + 12 * (x - 20) / 219)
            _blot(px, x, y, x + 1, y + 3)
        _blot(px, 19, 10, 22, 90)  # 左头的竖线，上下都穿出去
        _blot(px, 238, 10, 241, 90)  # 右头的竖线

    found = find_lines(ink_mask(_bitmap(300, 100, tilted)), min_len=60, max_thick=8)
    (row,), (left, right) = found["hlines"], found["vlines"]
    assert 19 <= row[0] <= 20 and 240 <= row[2] <= 241 and abs(row[1] - 41) <= 1 and abs(row[3] - 53) <= 1
    assert left == [20, 10, 20, 90] and right == [239, 10, 239, 90]

    def arm(px: _Pixels) -> None:  # 同样的粗细和斜率，只画左半截：是直线，找得到
        for x in range(20, 131):
            y = round(32 + 12 * (x - 20) / 110)
            _blot(px, x, y, x + 1, y + 4)

    assert len(find_lines(ink_mask(_bitmap(300, 100, arm)), min_len=60, max_thick=8)["hlines"]) == 1

    def bow(px: _Pixels) -> None:  # 弯成弧线的长条（两头比中间高 16 格）
        for x in range(50, 450):
            y = round(60 + 16 * ((x - 250) / 200) ** 2)
            _blot(px, x, y, x + 1, y + 4)

    def straight(px: _Pixels) -> None:  # 一样长、一样粗的直线
        _blot(px, 50, 60, 450, 64)

    segments = find_lines(ink_mask(_bitmap(500, 200, bow)), min_len=60, max_thick=8)["hlines"]
    assert all(line[0] > 60 or line[2] < 440 for line in segments)  # 弯的最多报成贴着它的几小段，不会报成一条贯通两头的直线
    assert find_lines(ink_mask(_bitmap(500, 200, straight)), min_len=60, max_thick=8)["hlines"] == [[50, 62, 450, 62]]
