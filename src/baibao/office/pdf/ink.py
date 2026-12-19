"""
位图上的墨迹分析：哪些像素是字、字在哪里、把框吸附到字上，以及在扫描图上找表格线。

只依赖 numpy，不含任何识别模型。给四条路用：没有矢量表格线时在扫描图上找候选文字框，
把视觉模型报的"大致位置"收紧到实际墨迹，在位图扫描件上找表格线（归格要用），
量一段原文的字迹到哪（译文贴着原文摆时按字迹留间距）。
"""

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from ._deps import get_numpy
from .raster import Bitmap

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

# numpy 存根里 ndarray.copy() / T 这类 Self 返回，pyright strict 解不出类型参数（判为 Unknown）；
# 本模块一律用等价的 np.array(x, copy=True) / np.transpose(x)


# region ======== 掩码 ========
def ink_mask(
    bitmap: Bitmap, *, threshold: int | None = 200, invert: bool = False, margin: int = 40
) -> "NDArray[np.bool_]":
    """
    把位图转成"哪里有墨迹"的布尔掩码。

    Args:
        bitmap: 位图，灰度或 RGB。
        threshold: 亮度阈值（0~255），亮度低于它算墨迹。为 None 时不定死数值，改成和周围比：
            比附近最亮的地方至少暗 ``margin`` 才算墨迹；纸张发灰、受光不匀、细线被扫描糊成浅灰的页面用这种。
        invert: 是否反相；深底浅字的页面用。
        margin: 和周围比时，至少比附近最亮处暗多少才算墨迹。

    Returns:
        与位图同高宽的布尔数组，True 为墨迹。
    """
    luminance = _luminance(bitmap)
    if invert:
        luminance = 255 - luminance
    if threshold is None:
        contrast: NDArray[np.bool_] = _widest(_widest(luminance, 16, axis=0), 16, axis=1) - luminance > margin
        return contrast
    mask: NDArray[np.bool_] = luminance < threshold
    return mask


def text_ink_mask(bitmap: Bitmap) -> "NDArray[np.bool_]":
    """
    把位图转成"哪里是字"的布尔掩码，底色是深是浅都认得。

    深色像素占了大半的是深底浅字，反过来找浅色的；其余按深色找。两种都用自适应阈值（见 :func:`ink_mask`）。

    Args:
        bitmap: 位图，灰度或 RGB；一般是一小块文字的截图。

    Returns:
        与位图同高宽的布尔数组，True 为字迹。
    """
    if ink_mask(bitmap).mean() > 0.5:
        return ink_mask(bitmap, threshold=None, invert=True)
    return ink_mask(bitmap, threshold=None)


def _luminance(bitmap: Bitmap) -> "NDArray[Any]":
    """位图的亮度（0~255），每个像素一个数。"""
    np = get_numpy()
    px = bitmap.pixels
    if bitmap.channels == 3:
        shaded: NDArray[Any] = px.astype(np.float32) @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
        return shaded
    return px[..., 0]


def _widest(values: "NDArray[Any]", radius: int, *, axis: int) -> "NDArray[Any]":
    """
    沿某个轴，求每个位置前后各 ``radius`` 格里的最大值；两头不够的按边缘值算。

    每一轮把隔 ``size`` 格的两个结果合起来，窗口按 1、2、4、8… 翻倍，比一格一格扫快得多。

    Args:
        values: 数值数组。
        radius: 前后各看几格（连自己在内 ``2 * radius + 1`` 格），必须是 2 的幂。
        axis: 沿哪条轴看。

    Returns:
        同形状的数组，每个位置是窗口内的最大值。
    """
    np = get_numpy()
    work: NDArray[Any] = values if axis == 0 else np.transpose(values)
    blank = ((0, 0),) * (work.ndim - 1)
    padded: NDArray[Any] = np.pad(work, ((radius, radius),) + blank, mode="edge")
    windows: NDArray[Any] = padded
    size = 1
    while size < 2 * radius:
        windows = np.maximum(windows[:-size], windows[size:])   # 每个位置：从它起、长 2 * size 的一段里的最大值
        size *= 2
    count = work.shape[0]
    widest: NDArray[Any] = np.maximum(windows[:count], padded[2 * radius : 2 * radius + count])   # 长 2 * radius 的一段，再补上末尾一格
    return widest if axis == 0 else np.transpose(widest)


def ink_bbox(mask: "NDArray[np.bool_]", *, region: Sequence[int] | None = None, drop_rules: bool = False) -> list[int] | None:
    """
    求区域内墨迹的外接框。

    Args:
        mask: 墨迹掩码。
        region: 限定范围 ``[x0, y0, x1, y1]``（像素）；为 None 时取整张图。
        drop_rules: 是否先去掉像表格线的行、列再求。字框边上贴着格线时，格线抗锯齿的灰边会在字框边上留一条，
            不去掉的话量出来的字迹就和字框一样大。某一列（行）九成以上都是墨迹的算竖线（横线）：字的笔画占不了这么满。

    Returns:
        外接框 ``[x0, y0, x1, y1]``（像素坐标）；范围内没有墨迹（或只剩线）返回 None。
    """
    height, width = mask.shape
    x0, y0, x1, y1 = _clamp_rect(region if region is not None else [0, 0, width, height], width, height)
    sub = mask[y0:y1, x0:x1]
    if drop_rules:
        sub = _without_rules(sub)
    rows, cols = sub.any(axis=1), sub.any(axis=0)
    if not rows.any():
        return None
    ry, cx = rows.nonzero()[0], cols.nonzero()[0]
    return [x0 + int(cx[0]), y0 + int(ry[0]), x0 + int(cx[-1]) + 1, y0 + int(ry[-1]) + 1]


def _without_rules(mask: "NDArray[np.bool_]") -> "NDArray[np.bool_]":
    """
    抹掉贯穿整块的竖线、横线，形状不变（外接框的坐标还是原来掩码上的）。

    Args:
        mask: 墨迹掩码。

    Returns:
        竖线所在的列、横线所在的行都置为 False 的掩码。
    """
    np = get_numpy()
    kept: NDArray[Any] = np.array(mask, copy=True)
    kept[:, mask.mean(axis=0) > 0.9] = False                 # 竖线所在的列
    kept[mask.mean(axis=1) > 0.9, :] = False                 # 横线所在的行
    return kept
# endregion


# region ======== 找直线 ========
def find_lines(
    mask: "NDArray[np.bool_]",
    *,
    min_len: int = 60,
    max_thick: int = 8,
    bridge: int = 2,
) -> dict[str, list[list[int]]]:
    """
    在墨迹掩码上找又长又细的直线段，给位图扫描件上的表格线用。

    横向、纵向分别找：一行（一列）里连续的墨迹不短于 ``min_len`` 是候选，中间断开不超过 ``bridge`` 像素的算连着；
    相邻行（列）里位置基本重合的候选并成一条线。沿线取样量粗细：都不超过 ``max_thick`` 才算线，更粗的是色块、
    粗体大字的笔画。扫描略歪时线是斜的，按取样拟合出中心线，给出两个头各自的位置。

    Args:
        mask: 墨迹掩码。
        min_len: 线的最短长度（像素），短于它的不算线。
        max_thick: 线的最大粗细（像素），粗于它的是色块。
        bridge: 线上允许断开的最大空隙（像素）。

    Returns:
        ``hlines`` 横线、``vlines`` 竖线。每条 ``[x0, y0, x1, y1]`` 是中心线两个头的像素坐标：
        横线 ``x0 < x1``、竖线 ``y0 < y1``；线是斜的时候，两个头的另一个坐标各是各的。
    """
    np = get_numpy()
    rows = _strands(mask, min_len=min_len, max_thick=max_thick, bridge=bridge)
    cols = _strands(np.transpose(mask), min_len=min_len, max_thick=max_thick, bridge=bridge)
    return {"hlines": rows, "vlines": [[p0, a0, p1, a1] for a0, p0, a1, p1 in cols]}


def _strands(
    mask: "NDArray[np.bool_]", *, min_len: int, max_thick: int, bridge: int
) -> list[list[int]]:
    """
    在掩码的每一行里找长墨迹段，上下相邻、左右基本重合的并成一条线，再量粗细、拟合中心线。

    Args:
        mask: 墨迹掩码（找竖线时传它的转置）。
        min_len: 线的最短长度（像素）。
        max_thick: 线的最大粗细（像素）。
        bridge: 线上允许断开的最大空隙（像素）。

    Returns:
        每条线 ``[a0, p0, a1, p1]``：两个头的列坐标、行坐标，``a0 < a1``。
    """
    np = get_numpy()
    height, width = mask.shape
    short = max(8, min_len // 2)                       # 单行里的段允许短一些：线是斜的时候，一行只切到线的一小截
    grown: NDArray[Any] = np.array(mask, copy=True)
    for step in range(1, bridge + 1):                 # 每个墨迹向右延长 bridge 格，不超过 bridge 的断口就被填上
        grown[:, step:] |= mask[:, :-step]
    padded = np.zeros((height, width + 2), dtype=np.int8)
    padded[:, 1:-1] = grown
    change = np.diff(padded, axis=1).ravel()
    starts, ends = np.flatnonzero(change == 1), np.flatnonzero(change == -1)
    stride = width + 1
    runs: list[tuple[int, int, int]] = []
    for start, end in zip(starts, ends, strict=True):
        if end - start - bridge < short:
            continue
        row, col = divmod(int(start), stride)
        stop = int(end) - stride * row
        solid = np.flatnonzero(mask[row, col:stop])
        if solid.size and solid[-1] + 1 >= short:
            runs.append((row, col, col + solid[-1].item() + 1))

    living: list[dict[str, int]] = []
    found: list[dict[str, int]] = []
    for row, col0, col1 in runs:
        staying: list[dict[str, int]] = []
        for line in living:
            (staying if line["last"] >= row - 1 else found).append(line)
        living = staying
        best: dict[str, int] | None = None
        overlap = 0
        for line in living:
            if line["last"] != row - 1:
                continue                               # 同一行的另一段，或是隔了一行的，都不接
            common = min(col1, line["x1"]) - max(col0, line["x0"])
            if common * 3 >= min(col1 - col0, line["x1"] - line["x0"]) and common > overlap:
                best, overlap = line, common           # 细线歪的时候每往下一行只错开半截，所以三分之一重合就接
        if best is None:
            living.append({"x0": col0, "x1": col1, "top": row, "last": row})
        else:
            best["x0"], best["x1"], best["last"] = min(best["x0"], col0), max(best["x1"], col1), row
    found += living

    strands: list[list[int]] = []
    for line in found:
        if line["x1"] - line["x0"] < min_len:
            continue
        top, bottom = line["top"], line["last"] + 1
        count = min(48, max(3, (line["x1"] - line["x0"]) // 8))
        samples: list[tuple[int, float, int]] = []
        columns = np.unique(np.linspace(line["x0"], line["x1"] - 1, num=count).astype(int))
        for col in columns:
            pieces = _runs(mask[top:bottom, col])
            if pieces:
                first, last = max(pieces, key=lambda piece: piece[1] - piece[0])
                samples.append((int(col), top + (first + last - 1) / 2, last - first))
        if len(samples) < 3:
            continue
        thick = float(np.median([size for _, _, size in samples]))
        if thick > max_thick:
            continue                                   # 色块、粗体大字的笔画
        points = np.array([(col, mid) for col, mid, _ in samples], dtype=float)
        slope, intercept = _fit_line(points)
        off = np.abs(points[:, 1] - (intercept + slope * points[:, 0])) <= max(2.0, thick)
        if off.sum() < 0.75 * len(points):
            continue                                   # 不是直的
        traced = _trace(mask, columns, slope, intercept, max_thick, height)   # 顺着线再量一遍，更准
        if len(traced) >= 3:
            points = np.array(traced, dtype=float)
            slope, intercept = _fit_line(points)
            points = points[np.abs(points[:, 1] - (intercept + slope * points[:, 0])) <= max(2.0, thick)]
        slope, intercept = (float(v) for v in np.linalg.lstsq(np.stack([points[:, 0], np.ones(len(points))], axis=1), points[:, 1], rcond=None)[0])
        ends = [min(bottom - 1, max(top, round(intercept + slope * col))) for col in (line["x0"], line["x1"] - 1)]
        strands.append([line["x0"], ends[0], line["x1"], ends[1]])
    return strands


def _fit_line(points: "NDArray[np.float64]") -> tuple[float, float]:
    """
    给一组 (列, 位置) 点拟合直线：斜率、截距各取两两计算结果的中位数。

    个别点被交叉的线带偏也不要紧，适合先估出大致位置。

    Args:
        points: 每行一个点 ``(列, 位置)``，至少两个，列各不相同。

    Returns:
        ``(斜率, 截距)``。
    """
    np = get_numpy()
    upper = np.triu_indices(len(points), k=1)
    slope = float(np.median((points[upper[0], 1] - points[upper[1], 1]) / (points[upper[0], 0] - points[upper[1], 0])))
    return slope, float(np.median(points[:, 1] - slope * points[:, 0]))


def _trace(
    mask: "NDArray[np.bool_]", columns: "NDArray[np.integer]", slope: float, intercept: float, max_thick: int, height: int
) -> list[tuple[int, float]]:
    """
    顺着一条大致的线重新取样：每一列只看预测位置上下 ``max_thick`` 格，取压着它的那段墨迹的中点。

    整条带一起量会被带头带尾截掉的部分、交叉的线干扰；贴着线量就没有这些问题。

    Args:
        mask: 墨迹掩码。
        columns: 取样的列。
        slope: 大致的斜率。
        intercept: 大致的截距。
        max_thick: 线的最大粗细（像素），压着预测位置的墨迹比它还粗（有线交叉）就不要。
        height: 掩码的高。

    Returns:
        取到的点 ``(列, 中点)``。
    """
    traced: list[tuple[int, float]] = []
    for col in columns:
        guess = intercept + slope * col
        low = max(0, math.floor(guess) - max_thick)
        high = min(height, math.ceil(guess) + max_thick + 1)
        at = min(max(math.floor(guess) - low, 0), high - low - 1)
        hit = next(((first, last) for first, last in _runs(mask[low:high, col]) if first - 1 <= at <= last <= first + max_thick), None)
        if hit is not None:
            traced.append((int(col), low + (hit[0] + hit[1] - 1) / 2))
    return traced
# endregion


# region ======== 找框与吸附 ========
def find_text_boxes(
    mask: "NDArray[np.bool_]",
    *,
    line_gap: int = 2,
    min_height: int = 5,
    min_width: int = 3,
    gap_x: int | None = None,
    gap_x_ratio: float = 0.6,
    rule_min_width_ratio: float = 0.5,
    rule_min_height_ratio: float = 0.5,
) -> list[dict[str, Any]]:
    """
    在墨迹掩码上找候选文字框：先剔掉表格线，再按行切成横带，带内按列切成段。

    只看墨迹的疏密，不认字；结果是"哪里像有字"，供 OCR 或视觉模型接着处理。

    Args:
        mask: 墨迹掩码。
        line_gap: 行与行之间至少隔着这么多空白像素才算两行。
        min_height: 文字框的最小高度（像素），更矮的当作噪点丢弃。
        min_width: 文字框的最小宽度（像素），更窄的丢弃。
        gap_x: 同一行内两段字之间的最大空隙（像素），不超过它就并成一段。为 None 时按这一行字高乘 ``gap_x_ratio`` 取，
            字号大小不同的行各用各的门槛，默认一行字一个框、词与词之间不拆开。
        gap_x_ratio: 自动取空隙门槛时占行高的比例；想按词拆就调小（如 0.2）。
        rule_min_width_ratio: 横向表格线的判定：一行里连续墨迹不短于图宽的这个比例即算线，先剔掉；
            调到大于 1 可关闭。
        rule_min_height_ratio: 竖向表格线的判定：一列里连续墨迹不短于图高的这个比例即算线，先剔掉；
            调到大于 1 可关闭。

    Returns:
        候选框列表，按先上后左排序。每项含 ``bbox``（像素坐标）、``band``（所在行带的序号，从 0 起）。
    """
    height, width = mask.shape
    cleaned = _strip_rules(mask, rule_min_width_ratio * width, rule_min_height_ratio * height)
    boxes: list[dict[str, Any]] = []
    for band, (y0, y1) in enumerate(_runs(cleaned.any(axis=1), bridge=line_gap - 1)):
        if y1 - y0 < min_height:
            continue
        gap = max(1, round(gap_x_ratio * (y1 - y0))) if gap_x is None else gap_x
        for x0, x1 in _runs(cleaned[y0:y1].any(axis=0), bridge=gap - 1):
            if x1 - x0 < min_width:
                continue
            ys = cleaned[y0:y1, x0:x1].any(axis=1).nonzero()[0]
            boxes.append({"bbox": [x0, y0 + int(ys[0]), x1, y0 + int(ys[-1]) + 1], "band": band})
    boxes.sort(key=lambda b: (b["bbox"][1], b["bbox"][0]))
    return boxes


def _strip_rules(mask: "NDArray[np.bool_]", min_rule_width: float, min_rule_height: float) -> "NDArray[np.bool_]":
    """
    剔掉表格线：每行里过长的连续墨迹、每列里过长的连续墨迹，都置为 False。

    Args:
        mask: 墨迹掩码。
        min_rule_width: 横向线的最小长度（像素）；不大于 0 时不剔横线。
        min_rule_height: 竖向线的最小长度（像素）；不大于 0 时不剔竖线。

    Returns:
        剔除后的新掩码，原掩码不变。
    """
    np = get_numpy()
    cleaned: NDArray[Any] = np.array(mask, copy=True)
    height, width = mask.shape
    if min_rule_width > 0:
        for y in range(height):
            for start, end in _runs(mask[y]):
                if end - start >= min_rule_width:
                    cleaned[y, start:end] = False
    if min_rule_height > 0:
        for x in range(width):
            for start, end in _runs(mask[:, x]):
                if end - start >= min_rule_height:
                    cleaned[start:end, x] = False
    return cleaned


def snap_to_ink(
    mask: "NDArray[np.bool_]",
    rect: Sequence[int],
    *,
    pad: int = 1,
    max_grow: int = 12,
    grow_gap: int = 2,
) -> list[int]:
    """
    把一个大致的框收紧到它覆盖的墨迹上。

    在 ``rect`` 四周 ``max_grow`` 像素范围内找墨迹：与原框有交叠的墨迹带全部算进来，
    离已选范围不超过 ``grow_gap`` 像素的相邻墨迹带也并入（多行文字不会被截成一行）。
    范围内没有墨迹时原样返回 ``rect``。

    Args:
        mask: 墨迹掩码。
        rect: 待收紧的框 ``[x0, y0, x1, y1]``（像素坐标）。
        pad: 收紧后四边再外扩的像素数。
        max_grow: 向四周找墨迹的最大距离（像素）。
        grow_gap: 相邻墨迹带并入已选范围的最大空隙（像素）。

    Returns:
        收紧后的框 ``[x0, y0, x1, y1]``（像素坐标，整数）。
    """
    height, width = mask.shape
    x0, y0, x1, y1 = _clamp_rect(rect, width, height)
    ox, oy = max(0, x0 - max_grow), max(0, y0 - max_grow)
    window = mask[oy:min(height, y1 + max_grow), ox:min(width, x1 + max_grow)]
    if not window.any():
        return [x0, y0, x1, y1]

    rows = _hit(window.any(axis=1), y0 - oy, y1 - oy, grow_gap)
    if rows is None:
        return [x0, y0, x1, y1]
    cols = _hit(window[rows[0]:rows[1]].any(axis=0), x0 - ox, x1 - ox, grow_gap)
    if cols is None:
        return [x0, y0, x1, y1]
    return [max(0, ox + cols[0] - pad), max(0, oy + rows[0] - pad),
            min(width, ox + cols[1] + pad), min(height, oy + rows[1] + pad)]


def _runs(flags: "NDArray[np.bool_]", *, bridge: int = 0) -> list[tuple[int, int]]:
    """
    找布尔序列里连续为 True 的区间。

    Args:
        flags: 一维布尔序列。
        bridge: 两个区间之间夹的 False 不超过这个数时并成一个区间；0 表示严格相连才并。

    Returns:
        区间列表 ``[(起点, 终点), ...]``，终点不含，按位置升序。
    """
    if bridge < 0:
        raise ValueError(f"bridge 不能为负，实际: {bridge}")
    np = get_numpy()
    idx = flags.nonzero()[0]
    if idx.size == 0:
        return []
    breaks = np.nonzero(np.diff(idx) > bridge + 1)[0]
    starts = np.concatenate(([idx[0]], idx[breaks + 1]))
    ends = np.concatenate((idx[breaks], [idx[-1]])) + 1
    return [(int(s), int(e)) for s, e in zip(starts, ends)]


def _hit(flags: "NDArray[np.bool_]", low: int, high: int, gap: int) -> tuple[int, int] | None:
    """
    在布尔序列里找与 ``[low, high)`` 有交叠的墨迹区间，返回它们的外接范围。

    相邻区间间隔不超过 ``gap`` 的先并成一个区间，再判断是否与目标范围交叠。

    Args:
        flags: 一维布尔序列。
        low: 目标区间起点（含）。
        high: 目标区间终点（不含）。
        gap: 相邻区间并入的最大间隔。

    Returns:
        命中区间的外接 ``(起点, 终点)``；没有交叠返回 None。
    """
    hits = [(s, e) for s, e in _runs(flags, bridge=gap) if s < high and e > low]
    if not hits:
        return None
    return min(s for s, _ in hits), max(e for _, e in hits)


def _clamp_rect(rect: Sequence[int], width: int, height: int) -> tuple[int, int, int, int]:
    """
    把矩形裁进 ``[0, width] × [0, height]`` 并转成整数。

    Args:
        rect: 矩形 ``[x0, y0, x1, y1]``。
        width: 允许的最大宽度。
        height: 允许的最大高度。

    Returns:
        裁剪后的 ``(x0, y0, x1, y1)``，整数。
    """
    return (min(max(int(rect[0]), 0), width), min(max(int(rect[1]), 0), height),
            min(max(int(rect[2]), 0), width), min(max(int(rect[3]), 0), height))
# endregion
