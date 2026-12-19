"""
PDF 页面结构提取：文字层、图片区域、矢量表格线。

把一页里"有什么、在哪"取成带坐标的纯字典，不改动原文档。
坐标统一为**显示坐标**：页面 pt、左上角原点、按页面旋转之后看到的样子，矩形写作 ``[x0, y0, x1, y1]``。
页面带旋转（``/Rotate``）时 PyMuPDF 的文字、图片、线条接口给的是未旋转的页面坐标，本模块统一换成显示坐标，
与出图 (:func:`~baibao.office.pdf.raster.render_bitmap`)、落字 (:class:`~baibao.office.pdf.annotate.Annotator`) 用同一套。
有文字层的页直接取文字层；图片区域和无文字层的页交给调用方去做 OCR 或视觉识别。
归格与合并（把文字项归进表格格子、把零碎文字并成段）是纯计算、不碰 PDF，放在 :mod:`pykunlun.text.layout`
（:func:`~pykunlun.text.layout.group_cells`、:func:`~pykunlun.text.layout.merge_boxes`），本包不转发，要用就直接从 pykunlun 导入。
"""

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from pykunlun.math.geometry import linked_lines, union_rects

from ._deps import get_pymupdf
from .ink import find_lines, ink_mask
from .raster import Bitmap, rect_px_to_pt

if TYPE_CHECKING:
    import pymupdf

# PyMuPDF 自带 py.typed，但不少属性、方法的类型信息不完整（get_text 没有注解，get_drawings 的返回值只注解成裸 list，
# rotation、Matrix.a 的注解里带未知类型），带类型使用时 Unknown 沿调用链级联；这类对象进入函数时统一按 Any 用，
# 取出的值按真实形状注解

_GRANULARITIES = ("line", "block", "word")

# 文字层的渲染模式：3 表示不可见（扫描件自带的隐藏 OCR 文字层常用这种画法）。
_INVISIBLE_RENDER_MODE = 3


# region ======== 坐标换算 ========
def display_rect(page: "pymupdf.Page", rect: Sequence[float], *, round_to: int = 2) -> list[float]:
    """
    把页面坐标的矩形换成显示坐标。

    PyMuPDF 读写字、图、线的接口（``get_text`` / ``get_image_info`` / ``get_drawings`` / ``insert_text`` / ``Shape``）
    用的都是未旋转的页面坐标；预览图和用户看到的版面用的是显示坐标。本包对外一律给显示坐标。

    Args:
        page: 页面对象。
        rect: 页面坐标的矩形 ``[x0, y0, x1, y1]``（pt）。
        round_to: 坐标保留的小数位。

    Returns:
        显示坐标的矩形 ``[x0, y0, x1, y1]``（pt）。
    """
    return _display(rect, _display_matrix(page), round_to)


def page_rect(page: "pymupdf.Page", rect: Sequence[float]) -> list[float]:
    """
    把显示坐标的矩形换回页面坐标，交给 PyMuPDF 的读写接口时用。

    Args:
        page: 页面对象。
        rect: 显示坐标的矩形 ``[x0, y0, x1, y1]``（pt）。

    Returns:
        页面坐标的矩形 ``[x0, y0, x1, y1]``（pt）。
    """
    fitz = get_pymupdf()
    target: Any = page  # rotation 带未知类型
    if target.rotation == 0:
        return [float(v) for v in rect[:4]]
    shown = fitz.Rect(rect[:4]) * page.derotation_matrix
    return [shown.x0, shown.y0, shown.x1, shown.y1]


def _display_matrix(page: "pymupdf.Page") -> "pymupdf.Matrix | None":
    """
    取页面的"页面坐标 → 显示坐标"矩阵；页面不带旋转时两种坐标相同，返回 None 省掉换算。

    Args:
        page: 页面对象。

    Returns:
        旋转矩阵，或 None。
    """
    target: Any = page  # rotation 带未知类型
    return page.rotation_matrix if target.rotation else None


def _display(rect: Sequence[float], mat: "pymupdf.Matrix | None", round_to: int) -> list[float]:
    """
    把页面坐标的矩形换成显示坐标并保留小数位；``mat`` 为 None 时原样取整。

    Args:
        rect: 页面坐标的矩形。
        mat: :func:`_display_matrix` 的结果。
        round_to: 保留的小数位。

    Returns:
        显示坐标的矩形列表。
    """
    return [round(v, round_to) for v in _shown_rect(rect, mat)]


def _shown_rect(rect: Sequence[float], mat: "pymupdf.Matrix | None") -> list[float]:
    """
    把页面坐标的矩形换成显示坐标的矩形。

    Args:
        rect: 页面坐标的矩形。
        mat: :func:`_display_matrix` 的结果。

    Returns:
        显示坐标的矩形 ``[x0, y0, x1, y1]``。
    """
    fitz = get_pymupdf()
    box = fitz.Rect(rect[:4])
    shown = box if mat is None else box * mat
    return [shown.x0, shown.y0, shown.x1, shown.y1]


def _shown_point(point: Sequence[float], mat: "pymupdf.Matrix | None") -> tuple[float, float]:
    """
    把页面坐标的点换成显示坐标的点。

    Args:
        point: 页面坐标的点 ``(x, y)``。
        mat: :func:`_display_matrix` 的结果。

    Returns:
        显示坐标的点 ``(x, y)``。
    """
    fitz = get_pymupdf()
    dot = fitz.Point(point)
    turned = dot if mat is None else dot * mat
    return turned.x, turned.y
# endregion


# region ======== 文字可见性 ========
def _is_visible(bbox: Sequence[float], hidden: Sequence[Sequence[float]]) -> bool:
    """
    判断文字框是否可见：中心点落在任一隐藏文字矩形内即视为不可见。

    Args:
        bbox: 文字框 ``[x0, y0, x1, y1]``。
        hidden: 隐藏文字的矩形列表，每项 ``[x0, y0, x1, y1]``。

    Returns:
        可见返回 True。
    """
    cx, cy = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
    return not any(r[0] - 0.5 <= cx <= r[2] + 0.5 and r[1] - 0.5 <= cy <= r[3] + 0.5 for r in hidden)


def _invisible_rects(page: "pymupdf.Page") -> list[list[float]]:
    """
    取渲染模式为"不可见"的文字跨度（扫描件自带的隐藏 OCR 层）的外框。

    Args:
        page: 页面对象。

    Returns:
        外框列表，每项 ``[x0, y0, x1, y1]``。
    """
    target: Any = page  # get_texttrace 的返回值没有注解
    return [[float(v) for v in span["bbox"]] for span in target.get_texttrace() if span["type"] == _INVISIBLE_RENDER_MODE]
# endregion


# region ======== 文字层 ========
def text_items(
    page: "pymupdf.Page",
    *,
    granularity: str = "line",
    include_invisible: bool = True,
    round_to: int = 2,
) -> list[dict[str, Any]]:
    """
    取页面文字层里的文字项，带坐标。

    Args:
        page: 页面对象。
        granularity: 粒度，``line`` 视觉行 / ``block`` 文本块（多行） / ``word`` 单词。
        include_invisible: 是否保留不可见文字（渲染模式为隐藏的文字，常见于扫描件自带的 OCR 层）；
            False 时丢弃。
        round_to: 坐标与字号保留的小数位。

    Returns:
        文字项列表，按先上后左排序。每项含 ``bbox``（``[x0, y0, x1, y1]``，显示坐标 pt）、``text``、
        ``size``（字号 pt；``word`` 粒度取框高作近似值）、``visible``（是否可见）；
        ``line`` / ``block`` 粒度另含 ``dir``（书写方向，显示坐标下的单位向量，横排为 ``[1, 0]``）。

    Raises:
        ValueError: ``granularity`` 取值非法时抛出。
    """
    if granularity not in _GRANULARITIES:
        raise ValueError(f"granularity 仅支持 {', '.join(_GRANULARITIES)}，实际: {granularity!r}")
    mat = _display_matrix(page)
    hidden = _invisible_rects(page)
    target: Any = page  # get_text 的返回值没有注解
    items: list[dict[str, Any]] = []

    if granularity == "word":
        words: list[list[Any]] = target.get_text("words")
        for x0, y0, x1, y1, word, *_rest in words:
            raw_box: list[float] = [float(x0), float(y0), float(x1), float(y1)]
            items.append(
                {
                    "bbox": _display(raw_box, mat, round_to),
                    "text": str(word),
                    "size": round(raw_box[3] - raw_box[1], round_to),
                    "visible": _is_visible(raw_box, hidden),
                }
            )
    else:
        blocks: list[dict[str, Any]] = target.get_text("dict")["blocks"]
        for block in blocks:
            if block.get("type") != 0:
                continue
            lines: list[dict[str, Any]] = block.get("lines", [])
            pieces = [lines] if granularity == "block" else [[line] for line in lines]
            for piece in pieces:
                texts = ["".join(span["text"] for span in line.get("spans", [])).strip() for line in piece]
                text = ("\n" if granularity == "block" else " ").join(t for t in texts if t)
                box = union_rects(line["bbox"] for line in piece)
                if not text or box is None:
                    continue
                size = max(span["size"] for line in piece for span in line.get("spans", []))
                items.append(
                    {
                        "bbox": _display(box, mat, round_to),
                        "text": text,
                        "size": round(size, round_to),
                        "visible": _is_visible(box, hidden),
                        "dir": _display_dir(piece[0].get("dir", (1.0, 0.0)), mat),
                    }
                )

    items.sort(key=lambda it: (it["bbox"][1], it["bbox"][0]))
    return [it for it in items if include_invisible or it["visible"]]


def _display_dir(direction: Sequence[float], mat: "pymupdf.Matrix | None") -> list[float]:
    """
    把书写方向向量换到显示坐标。

    Args:
        direction: PyMuPDF 给的行方向 ``(cos, sin)``，未旋转的页面坐标。
        mat: 页面坐标到显示坐标的矩阵；为 None 表示不用转。

    Returns:
        显示坐标下的方向向量 ``[dx, dy]``。
    """
    dx, dy = float(direction[0]), float(direction[1])
    if mat is not None:
        m: Any = mat  # Matrix 的 a / b / c / d 带未知类型
        dx, dy = dx * m.a + dy * m.c, dx * m.b + dy * m.d
    return [round(dx, 4), round(dy, 4)]
# endregion


# region ======== 图片区域 ========
def image_regions(
    page: "pymupdf.Page",
    *,
    min_size: tuple[float, float] = (24.0, 24.0),
    skip_full_page: bool = True,
    full_page_ratio: float = 0.9,
    round_to: int = 2,
) -> list[dict[str, Any]]:
    """
    找页面上内嵌位图的区域。

    Args:
        page: 页面对象。
        min_size: 区域最小宽高（pt），小于它的视为图标不返回。
        skip_full_page: 是否跳过铺满整页的大图（整页扫描图的页面走整页识别，不按区域处理）。
        full_page_ratio: 铺满整页的判定：区域面积占页面面积的比例不低于它即算。
        round_to: 坐标保留的小数位。

    Returns:
        图片区域列表，按先上后左排序。每项含 ``bbox``（显示坐标 pt）、``width`` / ``height``（像素）、
        ``native_dpi``（图片自身的有效分辨率）、``xref``（PDF 内部对象号）。
    """
    mat = _display_matrix(page)
    page_area = abs(page.rect)
    regions: list[dict[str, Any]] = []
    target: Any = page  # get_image_info 的返回值只注解成裸 list
    infos: list[dict[str, Any]] = target.get_image_info(xrefs=True)
    for info in infos:
        bbox = _display(info["bbox"], mat, round_to)
        width_pt, height_pt = bbox[2] - bbox[0], bbox[3] - bbox[1]
        if width_pt < min_size[0] or height_pt < min_size[1]:
            continue
        if skip_full_page and width_pt * height_pt >= full_page_ratio * page_area:
            continue
        native_dpi = info["width"] / width_pt * 72 if width_pt > 0 else 0.0
        regions.append(
            {
                "bbox": bbox,
                "width": int(info["width"]),
                "height": int(info["height"]),
                "native_dpi": round(native_dpi, 1),
                "xref": int(info.get("xref") or 0),
            }
        )
    regions.sort(key=lambda r: (r["bbox"][1], r["bbox"][0]))
    return regions
# endregion


# region ======== 矢量表格线 ========
def vector_grid(
    page: "pymupdf.Page",
    *,
    min_len: float = 15.0,
    max_thick: float = 2.0,
    min_fill: float = 0.0,
    max_fill: float = 0.98,
    merge_tol: float = 1.5,
    skip_footer: bool = True,
    footer_ratio: float = 0.9,
    footer_min_width_ratio: float = 0.9,
    linked_only: bool = True,
    round_to: int = 1,
) -> dict[str, Any]:
    """
    从页面的矢量图形里找出表格线，还原成行列边界。

    认两种画法：细长填充矩形（宽 ≥ ``min_len`` 且高 ≤ ``max_thick`` 为横线，竖线相反）
    和细描边线段。表格有行线也有列线（各不少于两条）时才有网格。

    Args:
        page: 页面对象。
        min_len: 线的最短长度（pt），短于它的不算线。
        max_thick: 线的最大粗细（pt），粗于它的是色块或粗框，不算表格线。
        min_fill: 填充线允许的最暗亮度（0 黑 ~ 1 白），更暗的不算线。
        max_fill: 填充线与描边线允许的最亮亮度，更亮的不算线（用来排除白色填充块）。
        merge_tol: 位置相近的线合并为一条的最大间距（pt）。
        skip_footer: 是否剔除页脚分隔线。
        footer_ratio: 页脚区起点占页高的比例，横线位于其下方才可能被当作页脚线。
        footer_min_width_ratio: 页脚线的最小长度占页宽的比例。
        linked_only: 是否只留两头都搭在垂直方向线上的线。标题下的装饰线、孤立的分隔线两头什么都不挨着，
            却会和表格线一起把旁边的正文圈成格子；默认筛掉。
        round_to: 坐标保留的小数位。

    Returns:
        ``x`` 列边界坐标、``y`` 行边界坐标（均已合并升序，显示坐标），以及原始的
        ``hlines``（每条 ``[x0, y, x1]``）与 ``vlines``（每条 ``[x, y0, y1]``）。
    """
    hlines: list[tuple[float, float, float]] = []
    vlines: list[tuple[float, float, float]] = []
    page_w, page_h = page.rect.width, page.rect.height
    mat = _display_matrix(page)
    target: Any = page  # get_drawings 的返回值只注解成裸 list

    drawings: list[dict[str, Any]] = target.get_drawings()
    for drawing in drawings:
        fill = drawing.get("fill")
        stroke = drawing.get("color")
        raw_width = drawing.get("width")
        stroke_w = 0.0 if raw_width is None else float(raw_width)
        for item in drawing["items"]:
            if item[0] == "re" and _gray_in(fill, min_fill, max_fill):
                x0, y0, x1, y1 = _shown_rect(item[1], mat)
                width, height = max(0, x1 - x0), max(0, y1 - y0)   # 同 Rect 的 width / height
                if width >= min_len and height <= max_thick:
                    hlines.append((x0, (y0 + y1) / 2, x1))
                elif height >= min_len and width <= max_thick:
                    vlines.append(((x0 + x1) / 2, y0, y1))
            elif item[0] == "l" and _stroke_ok(stroke, stroke_w, max_thick, max_fill):
                ax, ay = _shown_point(item[1], mat)
                bx, by = _shown_point(item[2], mat)
                if abs(ay - by) <= max_thick and abs(ax - bx) >= min_len:
                    hlines.append((min(ax, bx), (ay + by) / 2, max(ax, bx)))
                elif abs(ax - bx) <= max_thick and abs(ay - by) >= min_len:
                    vlines.append(((ax + bx) / 2, min(ay, by), max(ay, by)))

    if skip_footer:
        hlines = [
            line
            for line in hlines
            if not (line[1] >= footer_ratio * page_h and line[2] - line[0] >= footer_min_width_ratio * page_w)
        ]
    if linked_only:
        hlines, vlines = linked_lines(hlines, vlines)

    h_sorted = sorted(hlines)
    v_sorted = sorted(vlines)
    return {
        "x": _merge_coords([line[0] for line in v_sorted], merge_tol, round_to),
        "y": _merge_coords([line[1] for line in h_sorted], merge_tol, round_to),
        "hlines": [[round(v, round_to) for v in line] for line in h_sorted],
        "vlines": [[round(v, round_to) for v in line] for line in v_sorted],
    }


# region ======== 位图表格线 ========
def raster_grid(
    bitmap: Bitmap,
    *,
    min_len: float = 15.0,
    max_thick: float = 3.0,
    threshold: int | None = None,
    invert: bool = False,
    bridge: int = 2,
    merge_tol: float = 1.5,
    linked_only: bool = True,
    tilt: float = 0.5,
    round_to: int = 1,
) -> dict[str, Any]:
    """
    在渲染好的位图上找表格线，还原成行列边界。给位图扫描件用：纸扫出来的页没有矢量表格线，线只是图上的墨迹。

    线要又长又细：长不短于 ``min_len``、粗不超过 ``max_thick``。扫描略歪时线是斜的：筛线时按两个头的真实位置判断
    接没接上，留下来的线再按 ``tilt`` 切成几段高度（横坐标）不变的小段。输出的形状和 :func:`vector_grid` 一样，
    归格、避让的用法不变。

    Args:
        bitmap: 页面位图，通常就是 OCR 用的那一张（300 dpi）；坐标按它的 ``clip`` 与 ``scale`` 换回页面 pt（显示坐标）。
        min_len: 线的最短长度（pt），短于它的不算线。
        max_thick: 线的最大粗细（pt），粗于它的是色块。
        threshold: 墨迹的亮度阈值（0~255）；为 None（默认）时和周围最亮处比，纸张发灰、受光不匀、低分辨率扫描
            放大后线发灰的页面都能用（见 :func:`~baibao.office.pdf.ink.ink_mask`）。
        invert: 是否反相；深底浅字的页面用。
        bridge: 线上允许断开的最大空隙（像素）。
        merge_tol: 位置相近的线并成一条的最大间距（pt），也是判断两头接没接上的容差。
        linked_only: 是否只留两头都搭在垂直方向线上的线（含义同 :func:`vector_grid`）。
        tilt: 一条线的两个头高度（横坐标）相差不超过它（pt）就当一条直的；超过就切成小段。
        round_to: 坐标保留的小数位。

    Returns:
        和 :func:`vector_grid` 一样：``x`` 列边界坐标、``y`` 行边界坐标（显示坐标 pt），以及
        ``hlines``（每条 ``[x0, y, x1]``）、``vlines``（每条 ``[x, y0, y1]``）。
    """
    scale = bitmap.scale
    found = find_lines(
        ink_mask(bitmap, threshold=threshold, invert=invert),
        min_len=max(4, round(min_len * scale)),
        max_thick=max(2, round(max_thick * scale)),
        bridge=bridge,
    )
    rows = _fuse([rect_px_to_pt(bitmap, line) for line in found["hlines"]], merge_tol)
    cols = _fuse([[y0, x0, y1, x1] for x0, y0, x1, y1 in (rect_px_to_pt(bitmap, line) for line in found["vlines"])], merge_tol)
    if linked_only:
        rows, cols = linked_lines(rows, [[x0, y0, x1, y1] for y0, x0, y1, x1 in cols], tol=merge_tol)
        cols = [[x0, y0, x1, y1] for y0, x0, y1, x1 in cols]
        if not rows or not cols:                       # 只剩一个方向（照片里的边、方括号形的笔画）围不成格子，都不算
            rows, cols = [], []
    hlines = sorted([a0, p, a1] for row in rows for a0, p, a1 in _pieces(row, tilt, round_to))
    vlines = sorted([p, a0, a1] for col in cols for a0, p, a1 in _pieces(col, tilt, round_to))
    return {
        "x": _merge_coords([line[0] for line in vlines], merge_tol, round_to),
        "y": _merge_coords([line[1] for line in hlines], merge_tol, round_to),
        "hlines": hlines,
        "vlines": vlines,
    }


def _pieces(line: list[float], tilt: float, round_to: int) -> list[list[float]]:
    """
    把一条可能是斜的线切成位置不变的小段。

    Args:
        line: 线的两个头 ``[a0, p0, a1, p1]``。
        tilt: 两个头的位置相差不超过它就当成一条直的；超过就切成小段，每段内部的位置差不超过它。
        round_to: 坐标保留的小数位。

    Returns:
        小段列表，每段 ``[a0, p, a1]``。
    """
    a0, p0, a1, p1 = line
    count = max(1, math.ceil(abs(p1 - p0) / tilt)) if tilt > 0 else 1
    return [[round(a0 + (a1 - a0) * i / count, round_to), round(p0 + (p1 - p0) * (i + 0.5) / count, round_to),
             round(a0 + (a1 - a0) * (i + 1) / count, round_to)] for i in range(count)]


def _fuse(lines: list[list[float]], tol: float) -> list[list[float]]:
    """
    把挨得很近、前后重叠的同向线并成一条：扫描的锯齿会让一条线出两三回。

    Args:
        lines: 线列表，每条 ``[a0, p0, a1, p1]``。
        tol: 重叠段上两条线的位置相差不超过它（同一单位）就并。

    Returns:
        并完的线列表，写法同入参。
    """
    merged = True
    while merged:
        merged = False
        kept: list[list[float]] = []
        for line in lines:
            hit = next((other for other in kept
                        if max(line[0], other[0]) <= min(line[2], other[2])
                        and all(abs(_along(other, a) - _along(line, a)) <= tol
                                for a in (max(line[0], other[0]), min(line[2], other[2])))), None)
            if hit is None:
                kept.append(line)
            else:
                a0, a1 = min(line[0], hit[0]), max(line[2], hit[2])
                hit[:] = [a0, (_along(hit, a0) + _along(line, a0)) / 2, a1, (_along(hit, a1) + _along(line, a1)) / 2]
                merged = True
        lines = kept
    return lines


def _along(line: Sequence[float], at: float) -> float:
    """
    沿一条线走到某一处时，另一条坐标轴上的位置（两个头之间线性插值）。

    Args:
        line: 线的两个头 ``[a0, p0, a1, p1]``。
        at: 沿线方向的坐标。

    Returns:
        该处的位置。
    """
    a0, p0, a1, p1 = line
    return p0 if a1 == a0 else p0 + (p1 - p0) * (at - a0) / (a1 - a0)
# endregion


def _luminance(color: Sequence[float] | None) -> float | None:
    """
    取颜色的亮度（0 黑 ~ 1 白），按 RGB 分量加权；无颜色时返回 None。

    Args:
        color: RGB 颜色三元组，None 表示无。

    Returns:
        亮度值，或 None。
    """
    if color is None:
        return None
    return 0.299 * color[0] + 0.587 * color[1] + 0.114 * color[2]


def _gray_in(color: Sequence[float] | None, min_fill: float, max_fill: float) -> bool:
    """
    判断填充色亮度是否在线的合理范围内。

    Args:
        color: 填充色，None 表示无填充。
        min_fill: 允许的最暗亮度。
        max_fill: 允许的最亮亮度。

    Returns:
        在范围内返回 True。
    """
    gray = _luminance(color)
    return gray is not None and min_fill <= gray <= max_fill


def _stroke_ok(stroke: Sequence[float] | None, width: float, max_thick: float, max_fill: float) -> bool:
    """
    判断描边是否算细线：有线色、不是白色、粗细不超限。

    Args:
        stroke: 描边色，None 表示无描边。
        width: 描边粗细（pt）。
        max_thick: 线的最大粗细（pt）。
        max_fill: 允许的最亮亮度，更亮的不算线。

    Returns:
        算细线返回 True。
    """
    gray = _luminance(stroke)
    return gray is not None and gray <= max_fill and width <= max_thick


def _merge_coords(values: Sequence[float], tol: float, round_to: int) -> list[float]:
    """
    把相近的线坐标并成一个：升序排列后，相邻差值不超过 ``tol`` 的归为一簇，取簇内平均值。

    Args:
        values: 线坐标列表，顺序不限。
        tol: 同簇最大差值（pt）。
        round_to: 结果保留的小数位。

    Returns:
        合并后的坐标列表，升序。
    """
    if not values:
        return []
    ordered = sorted(values)
    clusters: list[list[float]] = [[ordered[0]]]
    for value in ordered[1:]:
        if value - clusters[-1][-1] <= tol:
            clusters[-1].append(value)
        else:
            clusters.append([value])
    return [round(sum(c) / len(c), round_to) for c in clusters]
# endregion
