"""
位图的局部 OCR：对渲染好的一块页面区域做文字识别，坐标换回页面 pt。

引擎用 baibao.ai.ocr 的那条链（rapid 本地轻量、paddle 高精度、server 常驻服务）。
本模块只管"位图进、带页面坐标的文字项出"，不关心引擎差异。
"""

from typing import TYPE_CHECKING, Any

from baibao.ai.ocr import OcrCfg, OcrEngine, build_ocr_engine

from ._deps import get_numpy
from .raster import Bitmap, rect_px_to_pt

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray


def ocr_bitmap(
    bitmap: Bitmap,
    *,
    engine: str = "rapid",
    lang: str = "ch",
    min_conf: float = 0.0,
    ocr: OcrEngine | None = None,
    server_url: str | None = None,
    server_engine: str | None = None,
    round_to: int = 2,
) -> list[dict[str, Any]]:
    """
    对位图做 OCR，返回带页面坐标的文字项。

    Args:
        bitmap: 位图，通常是 :func:`~baibao.office.pdf.raster.render_bitmap` 的结果；
            坐标换算靠它记录的 ``clip`` 与 ``scale``。
        engine: 引擎类型：rapid / easy / paddle / paddle2 / paddle3 / server；传了 ``ocr`` 时忽略。
        lang: 识别语言代码（``ch`` 中英、``en`` 等）；传了 ``ocr`` 时忽略。
        min_conf: 最低置信度（0~1），低于它的结果丢弃。
        ocr: 已构造好的引擎实例；给了就复用，省去每次重新加载模型。为 None 时按 ``engine`` 现建。
        server_url: 仅 server 引擎生效：服务地址。
        server_engine: 仅 server 引擎生效：要求服务端使用的引擎名。
        round_to: 页面坐标保留的小数位。

    Returns:
        文字项列表，按先上后左排序。每项含 ``text``、``conf``（0~1）、``bbox``（位图像素坐标的外接框）、
        ``quad``（四点框，像素坐标）、``page_bbox``（换算回页面 pt 的外接框）。

    Raises:
        ValueError: ``engine`` 取值非法时抛出。
        ImportError: 引擎依赖未安装且自动安装失败时抛出。
    """
    if ocr is None:
        ocr = build_ocr_engine(engine, OcrCfg(lang=lang), server_url=server_url, server_engine=server_engine)
    items: list[dict[str, Any]] = []
    for result in ocr.recognize_with_details(_to_bgr(bitmap)):
        if result.confidence < min_conf or len(result.bbox) < 4:
            continue
        xs, ys = [p[0] for p in result.bbox], [p[1] for p in result.bbox]
        bbox = [float(min(xs)), float(min(ys)), float(max(xs)), float(max(ys))]
        items.append(
            {
                "text": result.text,
                "conf": round(float(result.confidence), 4),
                "bbox": bbox,
                "quad": [[float(px), float(py)] for px, py in result.bbox],
                "page_bbox": rect_px_to_pt(bitmap, bbox, round_to=round_to),
            }
        )
    items.sort(key=lambda it: (it["bbox"][1], it["bbox"][0]))
    return items


def _to_bgr(bitmap: Bitmap) -> "NDArray[np.uint8]":
    """
    把位图转成 OCR 引擎要的三通道 BGR 数组。

    Args:
        bitmap: 位图，灰度或 RGB。

    Returns:
        形状 ``(高, 宽, 3)`` 的 uint8 数组，通道序 BGR。
    """
    numpy = get_numpy()
    bgr: NDArray[np.uint8]
    if bitmap.channels == 1:
        bgr = numpy.repeat(bitmap.pixels, 3, axis=2)
    else:
        # 反转通道后的连续副本：不写 .copy()，numpy 存根的 Self 返回 pyright strict 解不出类型
        bgr = numpy.ascontiguousarray(bitmap.pixels[..., ::-1])
    return bgr
