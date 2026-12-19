"""
PDF 页面出图：整页或局部渲染成位图，可在图上叠加坐标标尺、行列号、带编号的框；也能把一组区域缩略后排成总览图。

原图文档不会被改动。带叠加层时，先把裁剪区按同一分辨率渲染成位图贴到临时页上，再画叠加层；
页面带旋转、带裁切框时也和不带叠加层的整页渲染一个样。
出图结果给三条路用：OCR 的输入、给视觉模型看的图、给 AI 回头核对框位置的图。

坐标统一为显示坐标（按页面旋转之后看到的样子），与 :mod:`~baibao.office.pdf.extract` 的输出一致。
"""

import math
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ._deps import get_numpy, get_pymupdf

if TYPE_CHECKING:
    import numpy as np
    import pymupdf
    from numpy.typing import NDArray

# PyMuPDF 自带 py.typed，但不少属性、方法的类型信息不完整（Pixmap.width、page_count 没有注解，get_pixmap 的参数、
# Rect.x0、Shape.draw_* 的注解里带未知类型），带类型使用时 Unknown 沿调用链级联；这类对象进入函数时统一按 Any 用，
# 取出的值按真实形状注解

_PROBE_CHARSET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_PT_PER_INCH = 72.0


@dataclass(frozen=True)
class Bitmap:
    """
    渲染出的一张位图。

    Attributes:
        pixels: 像素数组，形状 ``(高, 宽, 通道数)``，uint8，行序自上而下。
        channels: 通道数：1 灰度，3 RGB。
        width: 像素宽。
        height: 像素高。
        dpi: 渲染分辨率（dpi）。
        scale: 每 1 pt 对应的像素数，即 dpi / 72。
        clip: 这张图实际覆盖的页面区域 ``[x0, y0, x1, y1]``（pt，左上角原点）；
            带叠加留白时比请求的区域更大，留白部分可能超出页面边界（坐标为负或超过页宽高）。
    """

    pixels: "NDArray[np.uint8]"
    channels: int
    width: int
    height: int
    dpi: float
    scale: float
    clip: list[float]


@dataclass(frozen=True)
class _Overlay:
    """画叠加层用的定位信息：把页面 pt 坐标平移到临时页坐标。"""

    canvas: "pymupdf.Page"
    dx: float  # 横向平移量（pt）：临时页 x = 页面 x + dx
    dy: float  # 纵向平移量（pt）：临时页 y = 页面 y + dy
    clip: list[float]  # 原内容的裁剪区（页面 pt）
    left: float  # 左侧留白（pt）
    top: float  # 上方留白（pt）


# region ======== 坐标换算 ========
def rect_px_to_pt(bitmap: Bitmap, rect: Sequence[float], *, round_to: int = 2) -> list[float]:
    """
    把位图上的像素坐标矩形换算成页面 pt 坐标。

    Args:
        bitmap: 位图，用它的 ``clip`` 与 ``scale`` 做换算。
        rect: 像素坐标矩形 ``[x0, y0, x1, y1]``。
        round_to: 结果保留的小数位。

    Returns:
        页面 pt 坐标矩形 ``[x0, y0, x1, y1]``。
    """
    scale, ox, oy = bitmap.scale, bitmap.clip[0], bitmap.clip[1]
    return [round(ox + rect[0] / scale, round_to), round(oy + rect[1] / scale, round_to),
            round(ox + rect[2] / scale, round_to), round(oy + rect[3] / scale, round_to)]


def rect_pt_to_px(bitmap: Bitmap, rect: Sequence[float]) -> list[int]:
    """
    把页面 pt 坐标矩形换算成位图上的像素坐标矩形，结果取整向外扩。

    Args:
        bitmap: 位图，用它的 ``clip`` 与 ``scale`` 做换算。
        rect: 页面 pt 坐标矩形 ``[x0, y0, x1, y1]``。

    Returns:
        像素坐标矩形 ``[x0, y0, x1, y1]``，整数。
    """
    scale, ox, oy = bitmap.scale, bitmap.clip[0], bitmap.clip[1]
    return [math.floor((rect[0] - ox) * scale), math.floor((rect[1] - oy) * scale),
            math.ceil((rect[2] - ox) * scale), math.ceil((rect[3] - oy) * scale)]
# endregion


# region ======== 渲染 ========
def render_bitmap(
    page: "pymupdf.Page",
    *,
    clip: Sequence[float] | None = None,
    dpi: float = 200.0,
    gray: bool = False,
    overlay: Mapping[str, Any] | None = None,
) -> Bitmap:
    """
    把页面的一块区域渲染成位图。

    Args:
        page: 页面对象，必须是当前有效的页（按页号现取）。
        clip: 要渲染的页面区域 ``[x0, y0, x1, y1]``（pt）；为 None 时取整页。超出页面的部分会被裁掉。
        dpi: 渲染分辨率（dpi）。
        gray: 是否输出灰度图；False 时输出 RGB。
        overlay: 叠加层，为 None 时只渲染原内容。可含四项，均可省略：
            ``margin``（四边留白 pt：``left`` / ``top`` / ``right`` / ``bottom``，留给标签用）、
            ``rulers``（坐标标尺：``step`` 间距 pt、``color``、``width``、``font_size``、``opacity``；
            上边留白里标 x 坐标，左边留白里标 y 坐标）、
            ``grid``（行列线：``x`` / ``y`` 边界坐标、``color``、``width``、``opacity``、
            ``label_rows`` / ``label_cols`` 是否标行号列号、``font_size``；行号列号从 0 起，写成 ``R0`` / ``C0``）、
            ``boxes``（框列表，每项 ``bbox`` 页面 pt、``label``、``color``、``width``、``font_size``）。
            标签只在留白放得下时才画。

    Returns:
        位图。``clip`` 记录实际覆盖的页面区域（含留白）。

    Raises:
        ValueError: 页对象已失效（文档增删页后未重新获取）或 ``dpi`` 不大于 0 时抛出。
    """
    fitz = get_pymupdf()
    np = get_numpy()
    dpi = _int_dpi(dpi)
    if page.parent is None:
        raise ValueError("页对象已失效：文档增删页后需按页号重新获取")

    target: Any = page  # get_pixmap 的 matrix / dpi / clip 参数带未知类型，Pixmap 的 width / height / n 没有注解
    page_rect = [float(v) for v in page.rect]
    clip = _intersect(list(clip) if clip is not None else page_rect, page_rect)
    colorspace = fitz.csGRAY if gray else fitz.csRGB

    if overlay is None:
        pix = target.get_pixmap(dpi=dpi, colorspace=colorspace, clip=fitz.Rect(clip), alpha=False)
        covered = clip
    else:
        scale = float(dpi) / _PT_PER_INCH
        # 留白取整到整像素，内容图贴上去与输出逐像素对应，不发虚
        left, top, right, bottom = (math.ceil(m * scale) / scale for m in _margins(overlay))
        content = target.get_pixmap(dpi=dpi, colorspace=colorspace, clip=fitz.Rect(clip), alpha=False)
        width, height = content.width / scale, content.height / scale  # 内容图在画布上的尺寸
        covered = [clip[0] - left, clip[1] - top, clip[0] + width + right, clip[1] + height + bottom]
        tmp = fitz.open()
        canvas = tmp.new_page(width=left + width + right, height=top + height + bottom)
        canvas.insert_image(fitz.Rect(left, top, left + width, top + height), pixmap=content)
        _draw_overlay(_Overlay(canvas, left - clip[0], top - clip[1], list(clip), left, top), overlay)
        pix = canvas.get_pixmap(dpi=dpi, colorspace=colorspace, alpha=False)
        tmp.close()

    pixels = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n).copy()
    return Bitmap(pixels, int(pix.n), pix.width, pix.height, float(dpi), float(dpi) / _PT_PER_INCH,
                  [round(v, 2) for v in covered])


def save_bitmap(bitmap: Bitmap, path: str | Path) -> Path:
    """
    把位图存成 PNG。

    Args:
        bitmap: 位图。
        path: 输出文件路径，父目录不存在会自动创建。

    Returns:
        输出文件的路径。
    """
    fitz = get_pymupdf()
    pix = fitz.Pixmap(fitz.csGRAY if bitmap.channels == 1 else fitz.csRGB, bitmap.width, bitmap.height,
                      bitmap.pixels.tobytes(), False)
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(pix.tobytes("png"))
    return out


def make_vision_probe(
    *,
    length: int = 6,
    fontsize: float = 40.0,
    charset: str = _PROBE_CHARSET,
    dpi: float = 150.0,
    pad: float = 16.0,
) -> dict[str, Any]:
    """
    生成一张写着随机字符串的小图，用来探测当前模型能不能真的看到图片内容。

    调用方让模型读图并回报字符串，与 ``answer`` 一致即说明模型有视觉能力。

    Args:
        length: 随机字符串的长度（字符数）。
        fontsize: 字号（pt）。
        charset: 随机字符的取值范围。
        dpi: 渲染分辨率（dpi）。
        pad: 四周留白（pt）。

    Returns:
        含 ``answer``（正确答案）与 ``bitmap``（图）的字典。

    Raises:
        ValueError: ``dpi`` 不大于 0 时抛出。
    """
    fitz = get_pymupdf()
    np = get_numpy()
    dpi = _int_dpi(dpi)
    answer = "".join(secrets.choice(charset) for _ in range(length))
    width, height = pad * 2 + length * fontsize * 0.72, pad * 2 + fontsize * 1.4
    doc = fitz.open()
    page = doc.new_page(width=width, height=height)
    page.insert_text((pad, pad + fontsize), answer, fontsize=fontsize, fontname="hebo")
    pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csRGB, alpha=False)
    pixels = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n).copy()
    doc.close()
    return {
        "answer": answer,
        "bitmap": Bitmap(pixels, int(pix.n), pix.width, pix.height, float(dpi), float(dpi) / _PT_PER_INCH,
                         [0.0, 0.0, width, height]),
    }
# endregion


# region ======== 总览图 ========
def contact_sheet(
    doc: "pymupdf.Document",
    regions: Sequence[tuple[int, Sequence[float]]],
    *,
    cols: int = 6,
    cell: Sequence[float] = (120.0, 120.0),
    dpi: float = 150.0,
    gap: float = 6.0,
    label_size: float = 10.0,
    max_upscale: float = 3.0,
) -> tuple[Bitmap, list[list[float]]]:
    """
    把文档里的一组区域缩略后排成一张总览图：每格一张，格子左上角的外侧标序号（从 1 起）。

    用来一次看完很多小图（页面上的图片、缩略图），挑出要细看的那几张。每张保持长宽比，缩到格子里放得下为止，
    居中摆放；小图最多放大 ``max_upscale`` 倍，免得一个小图标被撑满一格、看着比实际大得多。
    序号用内置的 Helvetica 粗体写，不嵌字体。

    Args:
        doc: 来源文档，不会被改动。
        regions: 要排的区域，每项 ``(页码, 区域)``：页码从 1 起，区域是显示坐标 ``[x0, y0, x1, y1]``（pt）。
        cols: 每行几格。
        cell: 每格的大小 ``(宽, 高)``（pt）；序号写在格子上方，不占格子。
        dpi: 出图分辨率。
        gap: 格子之间、格子与图边缘的间距（pt）。
        label_size: 序号的字号（pt）。
        max_upscale: 小图最多放大的倍数。

    Returns:
        ``(位图, 每张图在总览图上的位置)``：位图覆盖整张总览图（左上角原点，pt）；位置每项 ``[x0, y0, x1, y1]``（pt），
        与 ``regions`` 一一对应。

    Raises:
        ValueError: ``cols``、格子宽高、``dpi`` 不大于 0，或页码超出文档范围时抛出。
    """
    fitz = get_pymupdf()
    from .extract import (
        page_rect,  # 延后导入：extract 依赖本模块的 Bitmap，顶层互相导入会转圈
    )

    dpi = _int_dpi(dpi)
    cols, cell_w, cell_h = int(cols), float(cell[0]), float(cell[1])
    if cols <= 0 or cell_w <= 0 or cell_h <= 0:
        raise ValueError(f"cols 和格子的宽高都要大于 0，实际: cols={cols!r}, cell={cell!r}")
    band = label_size + 4.0                                   # 序号带的高度
    rows = max(1, math.ceil(len(regions) / cols))
    sheet = fitz.open()
    page = sheet.new_page(width=gap + cols * (cell_w + gap), height=gap + rows * (cell_h + band + gap))
    document: Any = doc  # page_count 没有注解
    slots: list[list[float]] = []
    for number, (pno, region) in enumerate(regions, 1):
        if not 1 <= pno <= document.page_count:
            raise ValueError(f"第 {number} 个区域的页码超出范围: {pno!r}（文档共 {document.page_count} 页）")
        row, col = divmod(number - 1, cols)
        x, y = gap + col * (cell_w + gap), gap + band + row * (cell_h + band + gap)
        source = fitz.Rect(page_rect(doc[pno - 1], region))     # show_pdf_page 要的是页面坐标
        scale = min(cell_w / source.width, cell_h / source.height, max_upscale)
        width, height = source.width * scale, source.height * scale
        target = fitz.Rect(x + (cell_w - width) / 2, y + (cell_h - height) / 2,
                           x + (cell_w + width) / 2, y + (cell_h + height) / 2)
        page.show_pdf_page(target, doc, pno - 1, clip=source, keep_proportion=True)
        page.draw_rect(target, color=(0.7, 0.7, 0.7), width=0.5)
        page.insert_text((x, y - 2.0), str(number), fontsize=label_size, fontname="hebo", color=(0.1, 0.1, 0.1))
        slots.append([round(v, 2) for v in target])
    bitmap = render_bitmap(page, dpi=dpi)
    sheet.close()
    return bitmap, slots
# endregion


# region ======== 叠加层 ========
def _draw_overlay(ctx: _Overlay, overlay: Mapping[str, Any]) -> None:
    """
    在已经摆好原内容的临时页上画叠加层：标尺、行列线、带编号的框。

    Args:
        ctx: 定位信息。
        overlay: 叠加层规格，含义见 :func:`render_bitmap`。
    """
    rulers, grid = overlay.get("rulers"), overlay.get("grid")
    if rulers:
        _draw_rulers(ctx, rulers)
    if grid:
        _draw_grid(ctx, grid)
    boxes: list[Mapping[str, Any]] = overlay.get("boxes") or []
    if boxes:
        _draw_boxes(ctx, boxes)


def _lines(ctx: _Overlay, xs: Sequence[float], ys: Sequence[float], color: Sequence[float], width: float,
           opacity: float) -> None:
    """
    在临时页上画一组通高、通宽的细线。

    Args:
        ctx: 定位信息。
        xs: 竖线的页面 x 坐标。
        ys: 横线的页面 y 坐标。
        color: 线色。
        width: 线宽（pt）。
        opacity: 不透明度。
    """
    shape: Any = ctx.canvas.new_shape()  # draw_line 的 p1 / p2、finish 的 color / fill / morph 参数类型未知
    for x in xs:
        shape.draw_line((x + ctx.dx, 0), (x + ctx.dx, ctx.canvas.rect.height))
    for y in ys:
        shape.draw_line((0, y + ctx.dy), (ctx.canvas.rect.width, y + ctx.dy))
    shape.finish(color=color, width=width, stroke_opacity=opacity)
    shape.commit()


def _label(ctx: _Overlay, text: str, x: float, y: float, font_size: float, color: Sequence[float], *,
           align: str = "center", bold: bool = False) -> None:
    """
    在临时页上写一行拉丁标签，按基线点定位。

    Args:
        ctx: 定位信息。
        text: 标签文字（内置 Helvetica 字体，只支持拉丁、数字）。
        x: 锚点在临时页上的横坐标。
        y: 基线在临时页上的纵坐标。
        font_size: 字号（pt）。
        color: 文字颜色。
        align: 水平对齐方式：``left`` / ``center`` / ``right``，相对锚点 x。
        bold: 是否用粗体。
    """
    fitz = get_pymupdf()
    fontname = "hebo" if bold else "helv"
    half = fitz.get_text_length(text, fontname=fontname, fontsize=font_size) / 2
    shift = {"left": 0.0, "center": half, "right": half * 2}[align]
    canvas: Any = ctx.canvas  # insert_text 的 point 参数类型未知
    canvas.insert_text((x - shift, y), text, fontsize=font_size, fontname=fontname, color=color)


def _draw_rulers(ctx: _Overlay, rulers: Mapping[str, Any]) -> None:
    """
    画坐标标尺：按固定间距的浅色细线，上边留白标 x 坐标，左边留白标 y 坐标。

    Args:
        ctx: 定位信息。
        rulers: 标尺规格：``step`` 间距（pt）、``color``、``width``、``font_size``、``opacity``。
    """
    step = float(rulers.get("step", 50.0))
    if step <= 0:
        return
    color = rulers.get("color", (0.85, 0.25, 0.25))
    font_size = float(rulers.get("font_size", 6.0))
    xs = _ticks(ctx.clip[0], ctx.clip[2], step)
    ys = _ticks(ctx.clip[1], ctx.clip[3], step)
    _lines(ctx, xs, ys, color, float(rulers.get("width", 0.4)), float(rulers.get("opacity", 0.35)))
    if ctx.top >= font_size + 2:
        for x in xs:
            _label(ctx, f"{x:.0f}", x + ctx.dx, ctx.top - 2, font_size, color)
    if ctx.left >= font_size + 3:
        for y in ys:
            _label(ctx, f"{y:.0f}", ctx.left - 2, y + ctx.dy + font_size * 0.36, font_size, color, align="right")


def _draw_grid(ctx: _Overlay, grid: Mapping[str, Any]) -> None:
    """
    画行列线，并在留白里标行号、列号。

    Args:
        ctx: 定位信息。
        grid: 行列线规格：``x`` / ``y`` 边界坐标、``color``、``width``、``opacity``、
            ``label_rows`` / ``label_cols``、``font_size``。
    """
    xs = [float(v) for v in grid.get("x", [])]
    ys = [float(v) for v in grid.get("y", [])]
    if not xs and not ys:
        return
    color = grid.get("color", (0.2, 0.2, 0.9))
    font_size = float(grid.get("font_size", 7.0))
    _lines(ctx, xs, ys, color, float(grid.get("width", 0.6)), float(grid.get("opacity", 0.8)))
    if grid.get("label_rows", True) and ctx.left >= font_size + 3:
        for i in range(len(ys) - 1):
            _label(ctx, f"R{i}", ctx.left - 2, (ys[i] + ys[i + 1]) / 2 + ctx.dy + font_size * 0.36, font_size,
                   color, align="right", bold=True)
    if grid.get("label_cols", True) and ctx.top >= font_size + 2:
        for i in range(len(xs) - 1):
            _label(ctx, f"C{i}", (xs[i] + xs[i + 1]) / 2 + ctx.dx, ctx.top - 2, font_size, color, bold=True)


def _draw_boxes(ctx: _Overlay, boxes: Sequence[Mapping[str, Any]]) -> None:
    """
    画带编号的框：描边矩形，标签写在框内左上角。

    Args:
        ctx: 定位信息。
        boxes: 框列表，每项 ``bbox``（页面 pt）、``label``、``color``、``width``、``font_size``；
            ``label`` 画在框左上角上方的白底编号牌里。
    """
    fitz = get_pymupdf()
    for box in boxes:
        x0, y0, x1, y1 = box["bbox"]
        rect = fitz.Rect(x0 + ctx.dx, y0 + ctx.dy, x1 + ctx.dx, y1 + ctx.dy)
        color = box.get("color", (0.0, 0.6, 0.2))
        shape: Any = ctx.canvas.new_shape()  # draw_rect 的 rect、finish 的 color / fill 参数类型未知
        shape.draw_rect(rect)
        shape.finish(color=color, width=float(box.get("width", 1.0)))
        shape.commit()
        label = box.get("label")
        if label:
            _badge(ctx, str(label), rect, color, float(box.get("font_size", 6.0)))


def _badge(ctx: _Overlay, text: str, rect: "pymupdf.Rect", color: Sequence[float], font_size: float) -> None:
    """
    在框的左上角上方画一个白底编号牌，不挡框里的内容；框顶到画布上缘放不下时改画在框的下方。

    Args:
        ctx: 定位信息。
        text: 编号文字。
        rect: 框在临时页上的位置。
        color: 牌子边框与文字的颜色。
        font_size: 字号（pt）。
    """
    fitz = get_pymupdf()
    box: Any = rect  # Rect 的 x0 / y0 / y1 带未知类型
    width, height = font_size * (0.62 * len(text) + 0.5), font_size * 1.25
    top = box.y0 - height - 1.0 if box.y0 - height - 1.0 >= 0 else box.y1 + 1.0
    plate = fitz.Rect(box.x0 - 0.5, top, box.x0 - 0.5 + width, top + height)
    shape: Any = ctx.canvas.new_shape()  # draw_rect 的 rect、finish 的 color / fill 参数类型未知
    shape.draw_rect(plate, radius=0.25)
    shape.finish(fill=(1, 1, 1), color=color, width=0.6)
    shape.commit()
    _label(ctx, text, plate.x0 + width / 2, plate.y0 + font_size, font_size, color, align="center", bold=True)
# endregion


def _intersect(rect: Sequence[float], bounds: Sequence[float]) -> list[float]:
    """
    求矩形与边界的交集。

    Args:
        rect: 矩形 ``[x0, y0, x1, y1]``。
        bounds: 边界矩形 ``[x0, y0, x1, y1]``。

    Returns:
        交集矩形。
    """
    return [max(rect[0], bounds[0]), max(rect[1], bounds[1]), min(rect[2], bounds[2]), min(rect[3], bounds[3])]


def _int_dpi(dpi: float) -> int:
    """
    把渲染分辨率规整成 PyMuPDF 要求的整数。

    Args:
        dpi: 渲染分辨率（dpi），四舍五入到整数。

    Returns:
        整数分辨率。

    Raises:
        ValueError: ``dpi`` 不大于 0 时抛出。
    """
    value = round(dpi)
    if value <= 0:
        raise ValueError(f"dpi 必须大于 0，实际: {dpi!r}")
    return value


def _margins(overlay: Mapping[str, Any] | None) -> tuple[float, float, float, float]:
    """
    从叠加层规格里取四边留白，缺省为 0。

    Args:
        overlay: 叠加层规格；为 None 时四边留白都是 0。

    Returns:
        ``(left, top, right, bottom)``，单位 pt。
    """
    spec: Mapping[str, Any] = overlay or {}
    margin: Mapping[str, Any] = spec.get("margin") or {}
    return (float(margin.get("left", 0)), float(margin.get("top", 0)),
            float(margin.get("right", 0)), float(margin.get("bottom", 0)))


def _ticks(start: float, end: float, step: float) -> list[float]:
    """
    取区间内 step 整数倍的刻度坐标。

    Args:
        start: 区间起点（pt）。
        end: 区间终点（pt）。
        step: 刻度间距（pt）。

    Returns:
        刻度坐标列表，升序。
    """
    first = math.ceil(start / step) * step
    count = int((end - first) // step) + 1
    return [round(first + i * step, 2) for i in range(count)]
