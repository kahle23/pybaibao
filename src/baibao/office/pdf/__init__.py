"""
PDF 子域。

把"读懂一份 PDF 再往上写译文"拆成几块能单独调用的积木，由 AI 或脚本自己拼流程：
提取页面内容、渲染成图、墨迹分析、局部 OCR、找字体、摆放并绘制译文。每块的阈值都留了参数。

坐标统一为**显示坐标**：页面 pt、左上角原点、按页面旋转之后看到的样子，矩形写作 ``[x0, y0, x1, y1]``。
页面带旋转、带裁切框时由本包负责换算，调用方拿到和看到的版面一致。

包含子模块：

  - extract: 页面结构提取（文字层、图片区域、矢量表格线与位图表格线、显示坐标与页面坐标互转）
  - raster: 整页或局部渲染成位图，可叠标尺、行列线、带编号的框；视觉探针；一组区域缩略排成的总览图
  - ink: 位图墨迹分析（掩码、外接框、候选文字框、框吸附、找直线）
  - ocr: 位图局部 OCR，坐标换回页面
  - fonts: 中文字体查找与加载
  - annotate: 译文标注（摆放与避让、绘制、加宽出右栏、译文附页、保存；另有直接写字，画框、画线、贴图，斜排与竖排）

归格、合并、断行不碰 PDF，是纯文字处理，实现在 :mod:`pykunlun.text.layout`（``group_cells``、``merge_boxes``、
``wrap_text``），本包不转发，要用就直接从 pykunlun 导入。
"""

from ._deps import get_numpy, get_pymupdf
from .annotate import AnnotateStyle, Annotator, AppendixStyle, PlacedBox, Placer
from .extract import (
    display_rect,
    image_regions,
    page_rect,
    raster_grid,
    text_items,
    vector_grid,
)
from .fonts import CJK_FONT_CANDIDATES, find_font, load_font
from .ink import (
    find_lines,
    find_text_boxes,
    ink_bbox,
    ink_mask,
    snap_to_ink,
    text_ink_mask,
)
from .ocr import ocr_bitmap
from .raster import (
    Bitmap,
    contact_sheet,
    make_vision_probe,
    rect_pt_to_px,
    rect_px_to_pt,
    render_bitmap,
    save_bitmap,
)

__all__ = [
    "CJK_FONT_CANDIDATES",
    "AnnotateStyle",
    "Annotator",
    "AppendixStyle",
    "Bitmap",
    "PlacedBox",
    "Placer",
    "contact_sheet",
    "display_rect",
    "find_font",
    "find_lines",
    "find_text_boxes",
    "get_numpy",
    "get_pymupdf",
    "image_regions",
    "ink_bbox",
    "ink_mask",
    "load_font",
    "make_vision_probe",
    "ocr_bitmap",
    "page_rect",
    "raster_grid",
    "rect_pt_to_px",
    "rect_px_to_pt",
    "render_bitmap",
    "save_bitmap",
    "snap_to_ink",
    "text_ink_mask",
    "text_items",
    "vector_grid",
]
