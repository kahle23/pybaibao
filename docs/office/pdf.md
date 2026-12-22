# pdf — PDF 提取、出图、识别与译文标注

> 把"读懂一份 PDF、再往上写译文"拆成几块能单独调用的积木：取出页面内容、渲染成图、墨迹分析、局部 OCR、摆放并绘制译文。流程由调用方（脚本或 AI）自己拼，每块都能单独用。

## 模块概述

| 子模块 | 功能 | 说明 |
|--------|------|------|
| `baibao.office.pdf.extract` | 取出页面内容 | 文字层、图片区域、矢量表格线与位图表格线 |
| `baibao.office.pdf.raster` | 渲染成图 | 整页或局部；可叠标尺、行列线、带编号的框；一组区域缩略排成总览图 |
| `baibao.office.pdf.ink` | 墨迹分析 | 在位图上找文字块、把框吸附到墨迹、找直线 |
| `baibao.office.pdf.ocr` | 局部 OCR | 位图进，带页面坐标的文字项出 |
| `baibao.office.pdf.fonts` | 字体 | 找系统里能写中文、能嵌入 PDF 的字体 |
| `baibao.office.pdf.annotate` | 译文标注 | 摆放与找位避让、绘制、加宽出右栏、译文附页；另有直接写字，画框、画线、贴图，斜排与竖排，多字体混用 |

本文列出的函数与类都可以从 `baibao.office.pdf` 直接导入。

**有几样不在本包里**：文字框归格（`group_cells`）、零碎文字合并成段（`merge_boxes`）、断行（`wrap_text`）不碰 PDF，是纯文字处理，在 `pykunlun.text`；矩形的外接框（`union_rects`）是几何，在 `pykunlun.math.geometry`。`baibao` 不转发，要用就直接从 `pykunlun` 导入；本包内部也是这么用的。

**坐标约定**：全包统一用**显示坐标**——页面 pt、左上角原点、按页面旋转之后看到的样子，矩形写作 `[x0, y0, x1, y1]`。页面带旋转、带裁切框时已经换算好，提取结果、出图、落字用的是同一套坐标。

## 安装与依赖

- PyMuPDF、numpy 按需加载：第一次真正用到时才导入，没装会自动安装；`import baibao.office.pdf` 本身不需要它们。
- 局部 OCR 走 `baibao.ai.ocr` 的引擎链，引擎依赖见 [ai/ocr.md](../ai/ocr.md)，默认本地 rapid 引擎。
- 写译文要有能嵌入的中文字体：自动在 Windows（黑体、等线、宋体）、macOS（苹方）、Linux（Noto、文泉驿）里找；都找不到时在样式里用 `font_path` 指定。一份 PDF 里要混用几种文字（比如中文里夹阿拉伯语），`font_path` 给一组字体文件。
- 已在 PyMuPDF 2.1、numpy 2.5、Python 3.13 上验证。

## 快速上手

把第 1 页的每段译文写在原文正下方：

```python
import pymupdf
from baibao.office.pdf import Annotator, text_items

doc = pymupdf.open("input.pdf")
items = text_items(doc[0])                                          # 第 1 页的文字，带位置
annotator = Annotator(doc)
placer = annotator.placer(1, obstacles=[it["bbox"] for it in items])  # 原文算障碍，译文不压原文
for item in items:
    box = placer.below("这里放译文", item["bbox"])                    # 放在原文正下方；放不下返回 None
    if box is not None:
        placer.add(box)
annotator.draw(1)
annotator.save("output.pdf")                                        # 不能存回 input.pdf
```

## 取出页面内容

有文字层的页直接取文字层；图片里的字、整页扫描件没有文字层，要走"渲染成图 → 视觉模型或 OCR"。

### 文字层

```python
import pymupdf
from baibao.office.pdf import text_items

doc = pymupdf.open("input.pdf")
lines = text_items(doc[0])                     # 按视觉行取
lines[0]["bbox"], lines[0]["text"]             # [50.0, 37.1, 194.72, 53.59], 'Hello Style No. PAD08-001'
words = text_items(doc[0], granularity="word")  # 按单词取
visible = text_items(doc[0], include_invisible=False)  # 丢掉隐藏文字
```

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `page` | `pymupdf.Page` | 是 | - | 页面对象，按页号现取 |
| `granularity` | str | 否 | `"line"` | `line` 视觉行 / `block` 文本块（多行用 `\n` 连接） / `word` 单词 |
| `include_invisible` | bool | 否 | `True` | 是否保留隐藏文字。扫描件自带的隐藏 OCR 文字层是隐藏的，每项带 `visible` 标记 |
| `round_to` | int | 否 | `2` | 坐标与字号保留的小数位 |

返回文字项列表，按先上后左排序，每项含 `bbox`（显示坐标）、`text`、`size`（字号 pt）、`visible`；
`line` / `block` 粒度另含 `dir`（书写方向，显示坐标下的单位向量，横排是 `[1, 0]`，页面旋转的影响已经算进去）。
没有文字层的页返回空列表；`granularity` 取值非法抛 `ValueError`。

### 图片区域与表格线

```python
from baibao.office.pdf import image_regions, raster_grid, render_bitmap, text_items, vector_grid
from pykunlun.text import group_cells, group_cells_by_lines, merge_boxes

page = doc[0]
regions = image_regions(page)            # 内嵌位图：[{"bbox": [500.0, 100.0, 800.0, 220.0], "width": 600, "height": 240, "native_dpi": 144.0, "xref": 15}]
grid = vector_grid(page)                 # 表格线：{"x": [60.4, 200.4, 400.4], "y": [100.4, 130.4, 160.4], "hlines": [...], "vlines": [...]}
grouped = group_cells(text_items(page), grid)   # 表格里的文字归进格子（归格、合并在 pykunlun.text）
grouped["cells"][0]["text"], grouped["cells"][0]["rect"]   # 'Image', [60.4, 100.4, 200.4, 130.4]
blocks = merge_boxes(grouped["free"])   # 表格外的零碎文字并成段：[{"bbox": [450.0, 34.95, 526.23, 54.19], "text": "TECHPACK", "item_indices": [0]}]
true_cells = group_cells_by_lines(text_items(page), grid["hlines"], grid["vlines"])   # 每个文字项找围着它自己的四条线
true_cells["cells"][1]["text"], true_cells["cells"][1]["rect"]   # 'Description', [200.4, 100.4, 400.4, 130.4]

scanned = raster_grid(render_bitmap(page, dpi=300))   # 扫描件没有矢量线：在位图上找，输出和 vector_grid 一个形状
```

| 函数 | 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|------|--------|------|
| `image_regions` | `page` | `pymupdf.Page` | 是 | - | 页面对象 |
| | `min_size` | tuple[float, float] | 否 | `(24, 24)` | 区域最小宽高（pt），小于它的是图标，不返回 |
| | `skip_full_page` | bool | 否 | `True` | 是否跳过铺满整页的大图（整页扫描图走整页识别） |
| | `full_page_ratio` | float | 否 | `0.9` | 区域面积占页面面积不低于它即算铺满整页 |
| `vector_grid` | `page` | `pymupdf.Page` | 是 | - | 页面对象 |
| | `min_len` | float | 否 | `15.0` | 线的最短长度（pt） |
| | `max_thick` | float | 否 | `2.0` | 线的最大粗细（pt），更粗的是色块 |
| | `min_fill` / `max_fill` | float | 否 | `0.0` / `0.98` | 填充线亮度的下限、上限（0 黑 ~ 1 白），太暗是色块、太亮是白色填充块，都不算线 |
| | `merge_tol` | float | 否 | `1.5` | 位置相差不超过它的线并成一条 |
| | `skip_footer` | bool | 否 | `True` | 是否剔除页脚分隔线 |
| | `footer_ratio` | float | 否 | `0.9` | 页脚区起点占页高的比例 |
| | `footer_min_width_ratio` | float | 否 | `0.9` | 页脚线的最小长度占页宽的比例 |
| | `linked_only` | bool | 否 | `True` | 是否只留两头都搭在垂直方向线上的线：标题下的装饰线、孤立的分隔线不算表格线（筛法是 `pykunlun.math.geometry.linked_lines`） |
| `raster_grid` | `bitmap` | `Bitmap` | 是 | - | 页面位图，通常就是 OCR 用的那一张（300 dpi）；坐标按它的 `clip` 与 `scale` 换回页面 |
| | `min_len` | float | 否 | `15.0` | 线的最短长度（pt） |
| | `max_thick` | float | 否 | `3.0` | 线的最大粗细（pt），更粗的是色块 |
| | `threshold` | int \| None | 否 | `None` | 墨迹的亮度阈值；`None` 时和周围最亮处比（见墨迹分析），纸张发灰、受光不匀、低分辨率扫描放大后线发灰都能用 |
| | `invert` | bool | 否 | `False` | 反色页面（白字黑底）时打开 |
| | `bridge` | int | 否 | `2` | 线上允许断开的最大空隙（像素） |
| | `merge_tol` | float | 否 | `1.5` | 位置相近的线并成一条的间距（pt），也是判断两头接没接上的容差 |
| | `linked_only` | bool | 否 | `True` | 含义同 `vector_grid`；筛完只剩一个方向（照片里的边、方括号形的笔画）时也一并丢掉 |
| | `tilt` | float | 否 | `0.5` | 一条线两头的高度（横坐标）相差超过它（pt），就切成几段位置不变的小段 |

`group_cells` 返回 `cells`（每项含 `row`、`col`、格边界 `rect`、文字外框 `bbox`、`text`、成员下标 `item_indices`）、`free`（不在任何格里的文字项）、`grid`。
`group_cells_by_lines` 不用整页的行列边界，而是给每个文字项找**围着它自己的那四条线**（`pykunlun.math.geometry.enclosing_rect`），返回同样的 `cells`、`free`：
同一页上有几张列宽不同的表、有合并单元格时用它，各归各的，不会被别的表的线切碎。`vector_grid` 默认只留两头都搭在线上的表格线（`linked_lines`），正好配它。
`group_cells`、`merge_boxes` 的参数见 pykunlun 的文档 `docs/text.md`；识别出来的文字没有字号时，用 `pykunlun.text.font_size_from_box` 按框高估。

**扫描件的表格**：纸扫出来的页没有矢量表格线，`vector_grid` 找出来是空的，改用 `raster_grid`——线只是图上的墨迹。直的、歪 2° 以内的、150 dpi 扫描放大后发灰的线、复印发灰的纸都认得出来，每页（A4、300 dpi）约 0.25 秒。
歪的线按两个头的真实位置判断接没接上，留下的再切成小段，所以归格、避让的用法和 `vector_grid` 完全一样。
认不出来的：断口超过 `bridge` 像素的虚线（调大 `bridge`，但字与字之间也会被连起来）、弯得厉害的线（纸面翘曲严重）、圆角的框。

### 显示坐标与页面坐标互转

PyMuPDF 自己的接口（`insert_text`、`get_drawings`、`Shape` 等）用的是未旋转的页面坐标，不能直接喂本包给的显示坐标。要自己调 PyMuPDF 时用这两个函数换算。拿 PyMuPDF 模块用 `get_pymupdf()`（没装会自动安装，和包内用的是同一份），numpy 同理用 `get_numpy()`：

```python
from baibao.office.pdf import display_rect, page_rect

page = doc[0]                              # 这一页带了 90° 旋转
display_rect(page, [40.0, 137.1, 81.3, 153.6])   # 页面坐标 → 显示坐标：[441.4, 40.0, 457.9, 81.3]
page_rect(page, [441.4, 40.0, 457.9, 81.3])      # 显示坐标 → 页面坐标：[40.0, 137.1, 81.3, 153.6]
```

## 渲染成图

给视觉模型看的图、OCR 的输入、回头核对位置的图，都从这里出。

```python
from baibao.office.pdf import render_bitmap, save_bitmap

page = doc[0]
whole = render_bitmap(page, dpi=200)                    # 整页，200 dpi
part = render_bitmap(page, clip=[60, 100, 400, 160], dpi=300, gray=True)  # 局部，灰度
save_bitmap(whole, "preview.png")                       # 存成 PNG，父目录自动创建
part.pixels.shape, part.clip                            # (251, 1417, 1), [60, 100, 400, 160]
```

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `page` | `pymupdf.Page` | 是 | - | 页面对象，按页号现取 |
| `clip` | list[float] \| None | 否 | `None` | 要渲染的区域（显示坐标）；为 `None` 取整页，超出页面的部分裁掉 |
| `dpi` | float | 否 | `200.0` | 渲染分辨率，取整使用 |
| `gray` | bool | 否 | `False` | 是否输出灰度图 |
| `overlay` | dict \| None | 否 | `None` | 叠加层，见下表；为 `None` 只渲染原内容 |

返回 `Bitmap`：`pixels`（numpy 数组，形状"高 × 宽 × 通道"，uint8）、`channels`（1 灰 / 3 RGB）、`width`、`height`（像素）、`dpi`、`scale`（每 1 pt 的像素数）、`clip`（这张图实际覆盖的页面区域，含留白）。
原页面不会被改动。页对象已失效（文档增删页后没重新取）或 `dpi` 不大于 0 时抛 `ValueError`。

叠加层 `overlay` 的四项都可省略：

| 键 | 子项 | 说明 |
|----|------|------|
| `margin` | `left` / `top` / `right` / `bottom` | 四边留白（pt），缺省 0，留给标签用；留白会计入 `Bitmap.clip`，坐标可能为负 |
| `rulers` | `step`、`color`、`width`、`font_size`、`opacity` | 坐标标尺，缺省每 50 pt 一条；上边留白标 x 坐标，左边留白标 y 坐标 |
| `grid` | `x` / `y`（边界坐标）、`color`、`width`、`opacity`、`label_rows` / `label_cols`、`font_size` | 行列线，通常传 `vector_grid` 的 `x`、`y`；行号列号从 0 起，写成 `R0` / `C0` |
| `boxes` | 每项 `bbox`、`label`、`color`、`width`、`font_size` | 带编号的框，`bbox` 用显示坐标 |

标签只在留白放得下时才画。坐标标尺与行列线会画进内容区，要"干净的图"就别传 `rulers`、`grid`。

像素与页面坐标互转：`rect_px_to_pt(bitmap, rect)`、`rect_pt_to_px(bitmap, rect)`，换算用位图自带的 `clip` 与 `scale`。

### 视觉探针

给模型看一张带随机字符串的图，让它读出来，用来判断当前模型能不能看图：

```python
from baibao.office.pdf import make_vision_probe, save_bitmap

probe = make_vision_probe()               # {"answer": "K7M3QX", "bitmap": Bitmap(...)}
save_bitmap(probe["bitmap"], "probe.png") # 把图交给模型，回答等于 probe["answer"] 即支持看图
```

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `length` | int | 否 | `6` | 字符串长度 |
| `fontsize` | float | 否 | `40.0` | 字号（pt） |
| `charset` | str | 否 | `ABCDEFGHJKLMNPQRSTUVWXYZ23456789` | 字符集，默认去掉了容易看混的 0/O、1/I |
| `dpi` | float | 否 | `150.0` | 渲染分辨率，取整使用 |
| `pad` | float | 否 | `16.0` | 四周留白（pt） |

`dpi` 不大于 0 时抛 `ValueError`。

### 总览图

把文档里的一组区域缩略后排成一张图，每格一张、格子左上角标序号，用来一次看完很多小图（页面上的图片、缩略图）：

```python
from baibao.office.pdf import contact_sheet, save_bitmap

regions = [(1, [500, 100, 800, 220]), (1, [50, 400, 62, 412]), (2, [0, 0, 595, 842])]  # (页码, 显示坐标的矩形)
bitmap, slots = contact_sheet(doc, regions, cols=3, cell=(120, 120), dpi=110)
save_bitmap(bitmap, "sheet.png")
len(slots), slots[0]                                  # 3, 每张图在总览图上的位置（pt）
```

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `doc` | `pymupdf.Document` | 是 | - | 来源文档，不会被改动 |
| `regions` | list[tuple[int, list[float]]] | 是 | - | 要排的区域，每项 `(页码, 区域)`；页码从 1 起，区域用显示坐标 |
| `cols` | int | 否 | `6` | 每行几格 |
| `cell` | tuple[float, float] | 否 | `(120, 120)` | 每格的宽、高（pt）；序号写在格子上方，不占格子 |
| `dpi` | float | 否 | `150.0` | 出图分辨率，取整使用 |
| `gap` | float | 否 | `6.0` | 格子之间、格子与图边缘的间距（pt） |
| `label_size` | float | 否 | `10.0` | 序号的字号（pt），内置 Helvetica 粗体，不嵌字体 |
| `max_upscale` | float | 否 | `3.0` | 小图最多放大的倍数，免得一个小图标被撑满一格 |

返回 `(Bitmap, slots)`：位图覆盖整张总览图（左上角原点，pt）；`slots` 是每张图在总览图上的位置，与 `regions` 一一对应。
每张图保持长宽比，缩到格子里放得下为止，居中摆放。`cols`、格子宽高、`dpi` 不大于 0，或页码超出文档范围时抛 `ValueError`。

## 墨迹分析

在位图上找"哪里有字"，给没有文字层的页（扫描件、图片）定文字框；也能把模型报来的框吸到真实的字上；在扫描图上找直线。

```python
from baibao.office.pdf import find_lines, find_text_boxes, ink_bbox, ink_mask, snap_to_ink, text_ink_mask

mask = ink_mask(part)                              # 哪些像素是"墨"（比阈值暗）
ink_bbox(mask)                                     # 整块墨迹的外接框（像素），没有墨返回 None
boxes = find_text_boxes(mask)                      # 候选文字框：[{"bbox": [x0, y0, x1, y1], "band": 0}, ...]
snapped = snap_to_ink(mask, [10, 12, 88, 31])      # 把框扩到贴住墨迹
lines = find_lines(ink_mask(part, threshold=None)) # 直线：{"hlines": [[x0, y0, x1, y1], ...], "vlines": [...]}（像素）
part = render_bitmap(page, clip=source_bbox, dpi=300)
seen = ink_bbox(text_ink_mask(part), drop_rules=True)   # 一块原文的字迹到哪：深底浅字也认得，贴着字框的格线不算
```

| 函数 | 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|------|--------|------|
| `ink_mask` | `bitmap` | `Bitmap` | 是 | - | 位图 |
| | `threshold` | int \| None | 否 | `200` | 亮度低于它算墨（0 黑 ~ 255 白）；`None` 时改成和周围比：比附近 16 像素内最亮的地方至少暗 `margin` 才算墨 |
| | `invert` | bool | 否 | `False` | 反色页面（白字黑底）时打开 |
| | `margin` | int | 否 | `40` | 和周围比时，至少暗多少才算墨 |
| `text_ink_mask` | `bitmap` | `Bitmap` | 是 | - | 位图，一般是一小块文字；按深色像素占的面积判断是深底浅字还是浅底深字，返回"哪里是字"的掩码（自适应阈值） |
| `ink_bbox` | `mask` | numpy 数组 | 是 | - | `ink_mask` 的结果 |
| | `region` | list[int] \| None | 否 | `None` | 只在这一块（像素）里找 |
| | `drop_rules` | bool | 否 | `False` | 先去掉像表格线的行、列再求：某一列（行）九成以上是墨迹的算线。字框边上贴着格线时，格线抗锯齿的灰边会在字框边上留一条，不去掉量出来的字迹就和字框一样大 |
| `find_text_boxes` | `mask` | numpy 数组 | 是 | - | `ink_mask` 的结果 |
| | `line_gap` | int | 否 | `2` | 多大的竖向间隙算换行（像素） |
| | `min_height` / `min_width` | int | 否 | `5` / `3` | 文字块的最小高、最小宽（像素），再小的是噪点 |
| | `gap_x` | int | 否 | `6` | 同一行内多段合并的最大水平间隙（像素） |
| | `rule_min_width_ratio` / `rule_min_height_ratio` | float | 否 | `0.5` / `0.5` | 横线、竖线要占到图像宽、高的多大比例才当表格线剔除 |
| `snap_to_ink` | `mask` | numpy 数组 | 是 | - | `ink_mask` 的结果 |
| | `rect` | list[int] | 是 | - | 待吸附的框（像素） |
| | `pad` | int | 否 | `1` | 吸附后留的边（像素） |
| | `max_grow` | int | 否 | `12` | 每个方向最多扩多少（像素） |
| | `grow_gap` | int | 否 | `2` | 扩的过程中允许跨过的空白（像素） |
| `find_lines` | `mask` | numpy 数组 | 是 | - | `ink_mask` 的结果 |
| | `min_len` | int | 否 | `60` | 线的最短长度（像素），短于它不算线 |
| | `max_thick` | int | 否 | `8` | 线的最大粗细（像素），粗于它的是色块、粗体大字的笔画 |
| | `bridge` | int | 否 | `2` | 线上允许断开的最大空隙（像素） |

这一组的坐标都是**像素**，要用 `rect_px_to_pt` 换回页面。`find_text_boxes` 先剔掉通栏表格线再找字，免得整张表格连成一块。
量一块原文的字迹给摆放器的 `ink` 用（见 `auto`）：文字的外框是按字号给的行高，字母上、下各有一截通常是空的，字迹比外框小一圈。

固定阈值管不了两种扫描件：复印发灰的纸整张都比阈值暗，全成了墨迹；低分辨率扫描放大后细线发灰，比阈值亮，被漏掉。
这种页面给 `ink_mask` 传 `threshold=None`，改成和周围最亮处比。`raster_grid` 默认就这么做。
`find_lines` 找的是又长又细的直线段，扫描略歪时线是斜的，给出两个头各自的位置；`raster_grid` 是它加上换算到页面坐标、并线、筛掉围不成格子的线，归格直接用 `raster_grid`。

## 局部 OCR

```python
from baibao.office.pdf import ocr_bitmap, render_bitmap

part = render_bitmap(page, clip=[500, 100, 800, 220], dpi=300)
found = ocr_bitmap(part)                 # [{"text": "Photo label", "conf": 0.9839, "bbox": [...], "quad": [...], "page_bbox": [...]}, ...]
found[0]["text"], found[0]["page_bbox"]  # 'Photo label', [506.96, 121.12, 613.04, 144.88]（换算回页面的框，显示坐标）
```

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `bitmap` | `Bitmap` | 是 | - | 位图，通常来自 `render_bitmap`；靠它记录的 `clip` 与 `scale` 换算坐标 |
| `engine` | str | 否 | `"rapid"` | `rapid` / `easy` / `paddle` / `paddle2` / `paddle3` / `server`；传了 `ocr` 时忽略 |
| `lang` | str | 否 | `"ch"` | 识别语言，`ch` 中英；传了 `ocr` 时忽略 |
| `min_conf` | float | 否 | `0.0` | 最低置信度（0~1），低于它的丢弃 |
| `ocr` | `OcrEngine` \| None | 否 | `None` | 已建好的引擎实例，给了就复用，省去反复加载模型 |
| `server_url` | str \| None | 否 | `None` | 仅 `server` 引擎：服务地址 |
| `server_engine` | str \| None | 否 | `None` | 仅 `server` 引擎：要求服务端使用的引擎名 |
| `round_to` | int | 否 | `2` | `page_bbox` 保留的小数位 |

返回文字项，按先上后左排序，每项含 `text`、`conf`（0~1）、`bbox`（位图像素外接框）、`quad`（四点框，像素）、`page_bbox`（显示坐标）。
`engine` 取值非法抛 `ValueError`；引擎依赖没装且自动安装失败抛 `ImportError`。多页复用同一个 `ocr` 实例，不要每页重建。

## 落译文

分两步：摆放器只算位置（放不下返回 `None`，由调用方换招），标注器把摆好的译文画上去。

### 摆放

```python
from baibao.office.pdf import Annotator

annotator = Annotator(doc)
placer = annotator.placer(1, obstacles=[it["bbox"] for it in items])   # 一页一个摆放器
anchor = [60.4, 100.2, 200.4, 122.6]                                   # 原文框

placer.below("图片", anchor)                        # 原文正下方，可多行
placer.above("第 2 页", anchor)                     # 原文正上方（页脚、页码这种贴着页面底边的原文）
placer.right("图片", anchor)                        # 原文右侧同一行，不折行
placer.auto("图片", anchor, cell=[60.4, 100.2, 200.4, 130.4])   # 表格格子里自动找位：下方 → 右侧 → 格内空位 → 紧贴原文上、下方 → 溢出到格下
placer.auto("编码", header, cell=cell, spill=3, cross=cell_lines, ink=measure)  # 挤在原文上、下方，底衬可以压过格线 3pt，间距按字迹留
placer.auto("备注", anchor, cell=cell, force=True, light=lines)  # 都放不下时硬塞：允许压住别的障碍，挑压住得最少的
placer.area("较长的译文", [300, 300], 40, bottom=320)  # 排进指定区域：左上角起点、折行宽度、底边上限
placer.explicit("标题译文", 300, 20)                # 按绝对基线坐标落，不避让、不垫底衬
placer.explicit("斜着的译文", 300, 200, angle=30)    # 斜排：基线方向 30°，可以是任意角度
placer.explicit("竖排译文", 500, 40, vertical=True)  # 竖排：一个字一行，自上而下
placer.centered("表头", 400, 50)                    # 以 400 为中心水平居中
placer.stack([("第一条", 110), ("第二条", 100)], [210, 100, 300, 140])  # 多条自上而下排进右栏
placer.below("ABC", anchor, font=1)                 # 点名用字体链里的第 2 个字体；不给 font 按文字自动挑
```

上面每个调用返回一块摆好的译文（`PlacedBox`），放不下返回 `None`。摆放结果不会自动登记，放好了要调 `placer.add(box)`，之后的避让才把它算进去。

| 方法 | 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|------|--------|------|
| `Annotator.placer` | `pno` | int | 是 | - | 页码，从 1 起；一页一个摆放器，第一次取时创建 |
| | `obstacles` | list[list[float]] | 否 | `()` | 障碍物（原文文字框、图片区域），译文不压它们 |
| | `bounds` | list[float] \| None | 否 | `None` | 页面可用区域；为 `None` 取整页 |
| `below` | `text` | str | 是 | - | 译文 |
| | `anchor` | list[float] | 是 | - | 原文框 |
| | `gap` | float | 否 | `1.6` | 译文顶边与原文底边的间距（pt） |
| | `x` | float \| None | 否 | `None` | 译文左边界；为 `None` 与原文左对齐 |
| | `max_width` | float \| None | 否 | `None` | 折行宽度；为 `None` 到可用区域右缘 |
| | `bottom` | float \| None | 否 | `None` | 译文底边上限；为 `None` 只受可用区域约束 |
| | `centered` | bool | 否 | `False` | 是否按实际文字宽度以原文的水平中心居中：原文很窄、译文比它宽时用，短译文不会偏到一边 |
| | `font_size` / `min_font_size` | float \| None | 否 | `None` | 起始字号、字号下限；为 `None` 用样式默认值 |
| `right` | `gap` | float | 否 | `3.0` | 译文左缘与原文右缘的间距 |
| | `right_limit` | float \| None | 否 | `None` | 译文右缘上限；为 `None` 取可用区域右缘 |
| `above` | `gap` | float | 否 | `1.6` | 译文底边与原文顶边的间距 |
| | `top` | float \| None | 否 | `None` | 译文顶边下限；为 `None` 只受可用区域约束 |
| | `centered` | bool | 否 | `False` | 含义同 `below` |
| `area` | `origin` | list[float] | 是 | - | 区域左上角 `[x, y]` |
| | `max_width` | float | 是 | - | 折行宽度 |
| | `ignore_obstacles` | bool | 否 | `False` | 跳过避让检查；调用方确信区域是空白时用 |
| `explicit` | `x` / `baseline` | float | 是 | - | 第一行基线起点的横、纵坐标；`baseline` 缺省取原文底边 |
| | `angle` | float | 否 | `0` | 基线方向角（度）：0 从左到右，90 从上到下，-90 从下到上，任意角度都行。要跟着倾斜的原文走，取 `text_items` 的 `dir` 用 `atan2(dir[1], dir[0])` 算。多行时沿基线的垂直方向顺排 |
| | `vertical` | bool | 否 | `False` | 竖排：一个字一行、自上而下，空白不占位。不能和 `angle` 同时给 |
| `centered` | `cx` / `baseline` | float | 是 | - | 水平中心点、基线 y |
| `auto` | `cell` | list[float] \| None | 否 | `None` | 格子边界；为 `None` 把可用区域当格子 |
| | `try_right` | bool | 否 | `True` | 原文是单行时是否试右侧 |
| | `try_inside` | bool | 否 | `True` | 下方、右侧都放不下时，是否在格子里另找空位：只认贴着原文的（正上方、正下方、右侧、右上角），取最近的。原文下方被图片占着时放到图片下面；左下方这种读着像别处东西的位置不要 |
| | `soft` | list[list[float]] | 否 | `[]` | 格子里可以让位的图片（色块、产品图）。空位也没有时，译文可以压住图片上面或下面的一条：原文在上、图在下的，贴着原文压在图的上沿；盖不住这么多再退到图的下沿、格底。这些框照常当障碍，只是到这里可以压 |
| | `max_cover` | float | 否 | `0.35` | 每样可以让位的图片，最多被译文盖住多大比例（按面积）。压不到这么少就换位置，都不行才返回 `None`；给 `0` 等于不让位 |
| | `tight_min_font` | float \| None | 否 | `None` | 以上都放不下时，紧贴原文的下方、上方再试一次（间距小、只留 `tight_gap`），这一招的字号下限（pt）；为 `None` 时和 `min_font_size` 一样。表头这种上下只剩几 pt 的格子用，英文和中文都在，只是中文更小 |
| | `tight_gap` | float | 否 | `0.8` | 这一招里底衬与原文的间距（pt） |
| | `spill` | float | 否 | `0` | 这一招里底衬最多伸出自己格子的边线多少（pt）；0 和平时一样不碰格线。给 3 就是最多压过格线 3pt，底衬伸到格线上时改成不透明的 |
| | `cross` | list[list[float]] | 否 | `()` | 底衬伸到格线上时允许压过去的障碍，通常是这一格上、下边的格线；别的障碍（下一行的文字、图片）照旧不能压 |
| | `ink` | list[float] \| callable \| None | 否 | `None` | 原文实际字迹的外框 `[x0, y0, x1, y1]`（pt）；`None` 当字迹和 `anchor` 一样大。字框里没字的那一截（字母下面留给 g、j、p 的那一截）"紧贴原文的上、下方"这一招可以让给译文。也可以给一个量字迹的函数（没有参数，返回外框或 `None`）：轮到这一招才调用，前面的招放得下就不用量 |
| | `allow_overflow` | bool | 否 | `True` | 以上都放不下时，是否允许溢出到格子下方 |
| | `force` | bool | 否 | `False` | 溢出也放不下时是否硬塞：译文贴着原文的下方、上方、右侧摆，允许压住别的障碍，挑压住得最少的（要配合 `allow_overflow`）。`strategy` 记 `forced`，调用方好在报告里点出来 |
| | `light` | list[list[float]] | 否 | `()` | 压了也不要紧的障碍（表格线），硬塞时几乎不计；`soft` 里的图片算四分之一，文字、已放的译文才算数 |
| | `inset` | float | 否 | `1.4` | 译文与格右缘的间距；比底衬的外扩加余量还小时按后者算，底衬不压格线 |
| `stack` | `entries` | list[tuple[str, float]] | 是 | - | `(译文, 原文的纵坐标)`；每条尽量贴近自己原文的高度。也可写 `(译文, 纵坐标, 起始字号)` 让这一条用自己的字号 |
| | `region` | list[float] | 是 | - | 可用区域，通常是右栏 |
| | `gap` / `pad` | float | 否 | `4.0` / `4.0` | 相邻两条的间距、区域内边距 |
| 所有摆法 | `font` | int \| None | 否 | `None` | 点名用字体链里的第几个字体；为 `None` 用链上第一个能写出这段字的 |

`below`、`above`、`right`、`area`、`auto` 放不下时会逐级缩小字号再试，缩到下限还压到障碍或超出边界才返回 `None`。
`auto` 的几招在 `strategy` 里分别是 `below`、`right`、`inside`、`cover`、`outbelow`（最后一招溢出到格下）；紧贴原文上、下方的那一招按位置记 `below` 或 `above`，底衬伸出格线的另带 `spill`；硬塞的记 `forced`。格子里的摆放（下方、右侧、格内空位）底衬都不压格线：原文紧贴左边线时译文往右挪一点。

色卡这种格子——上面一行色名、下面一块色块把格子占满——用 `soft` 让译文压住色块靠上的一条：

```python
placer = annotator.placer(1, obstacles=[name_bbox, swatch_bbox])
box = placer.auto("白色-100", name_bbox, cell=cell_bbox, allow_overflow=False, soft=[swatch_bbox], max_cover=0.35)
```

译文贴着色名、盖住色块上面的一条（不超过 `max_cover`），色名一个字不压；格内位置都是离原文越近越好，一样近挑盖住图片最少的。

表头这种格子——文字上下居中、上下只剩几 pt，正下方、右侧、格内空位都放不下——用 `spill` 让译文挤在原文的上、下方，
底衬压过格线一点，英文和中文都在。间距按原文字迹留（`ink`），字框里空着的那一截让给译文，能少压线、字号也大一些：

```python
from baibao.office.pdf import ink_bbox, rect_px_to_pt, render_bitmap, text_ink_mask
lines = [[60, 121.7, 116, 122.3], [60, 99.7, 116, 100.3]]                 # 这一格上、下边的格线（也登记成了障碍）

def measure():                                   # 量原文字迹：轮到挤一挤才调用，量不出来按外框算
    part = render_bitmap(page, clip=header_bbox, dpi=300)
    found = ink_bbox(text_ink_mask(part), drop_rules=True)
    return None if found is None else rect_px_to_pt(part, found)

box = placer.auto("编码", header_bbox, cell=cell_bbox, allow_overflow=False, spill=3, cross=lines, tight_min_font=4, ink=measure)
annotator.placer(1).add(box)      # 底衬压线的那块画出来是不透明的，格线被盖住一小截；别的不用管
```

先试下方、再试上方；下一行（上一行）的文字、图片顶着格线的那一侧不放。`spill` 是 0 时这一招只是间距更小（`tight_gap`），
不碰格线。底衬不压原文的字迹，原文一个字不动。

原文附近实在放不下、又非要放在附近（不收进右栏）的，用 `force` 硬塞：

```python
box = placer.auto("备注", anchor, cell=cell_bbox, force=True, light=table_lines)
```

下方、上方、右侧，各个字号、折行或不折行里挑压住得最少的：文字、已放的译文按面积算（已放的译文算两倍——两句译文叠在一起
两句都读不成），`soft` 里的图片算四分之一，`light` 里的表格线几乎不算；压得住的东西一样多时取字号大的。
字本身压到别的字、已放译文的，不垫底衬、字加白边（`chip` 为 `False`，`halo` 是字号的 0.08 倍）：底衬会把底下的原文盖住。
只压到格线的底衬是不透明的。译文自己的原文框永远不压。

`PlacedBox` 含 `rect`（外框，斜排时是转过之后的外接矩形）、`lines`（每行的落位 `(x, 基线 y, 文字, 字号)`）、`text`、`font_size`、`strategy`（用了哪一招）、`chip`（是否垫底衬）、`font`（用了字体链里的第几个）、`angle`；底衬压过格线的另有 `spill`（伸出格线多少 pt）和 `chip_opacity`（那一块底衬的不透明度，压线的是 1），不垫底衬的硬塞译文另有 `halo`（这一块文字的光晕宽度；其余为 `None`，用样式的），`as_dict()` 转成可直接写 JSON 的字典。
`placer.report()` 汇总已登记的译文；`placer.blocked(rect)` 判断一个框是否压到了障碍或已放的译文；`placer.wrap_text(text)` 只断行不落位。

单独断行用 `pykunlun.text` 的 `wrap_text(text, font, font_size, max_width)`：中文按宽度断，英文数字串、括号内容不拆，句读标点不落行首。规则可以用 `WrapRules(token_pattern, no_start, no_end)` 改；摆放器内部断行用的也是它。

### 样式

```python
from baibao.office.pdf import AnnotateStyle, Annotator

style = AnnotateStyle(font_size=7, color=(0.1, 0.3, 0.8), font_path="my_font.ttf")
style = AnnotateStyle.from_mapping({"font_size": 7, "不认识的键": 1})   # 从 JSON 配置构造，不认识的键忽略
annotator = Annotator(doc, style=style)
```

| 字段 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `color` | tuple[float, float, float] | `(0.87, 0.07, 0.07)` | 译文颜色，RGB 各分量 0~1 |
| `font_size` | float | `5.7` | 起始字号（pt） |
| `min_font_size` | float | `4.3` | 自动缩字号的字号下限（pt） |
| `font_step` | float | `0.3` | 每次缩多少（pt） |
| `line_height` | float | `1.18` | 行距，字号的倍数 |
| `halo` | float | `0` | 文字描边光晕的宽度（pt），0 关闭。开了之后成品里复制、搜索译文每行会出现两遍，默认靠底衬保证可读 |
| `chip` | bool | `True` | 是否给译文垫白色底衬 |
| `chip_color` / `chip_opacity` | tuple / float | `(1, 1, 1)` / `0.9` | 底衬颜色、不透明度 |
| `chip_radius` | float | `0.28` | 底衬圆角占短边的比例，0~0.5，0.5 是胶囊形 |
| `chip_pad` | tuple[float, float, float, float] | `(0.9, 0.7, 0.9, 0.8)` | 底衬向左、上、右、下外扩的宽度（pt） |
| `margin` | float | `2.0` | 译文与页面可用区域边缘的最小间距（pt） |
| `font_path` | str \| list[str] \| None | `None` | 字体文件路径。给一组时是字体链：每段译文用链上第一个能写出它的字体，两个字体都会嵌进 PDF；为 `None` 自动找中文字体 |

建 `Annotator` 时一个字体文件都没给、或者找不到可用字体，抛 `ValueError`。

### 画上去、右栏、附页、保存

```python
sidebar = annotator.widen(1, width=200)                        # 页面加宽 200 pt，腾出右栏
boxes = annotator.placer(1).stack([("放不下的译文", 150)], sidebar)  # 收进右栏
for box in boxes:
    if box is not None:
        annotator.placer(1).add(box)
annotator.draw(1)                                              # 这页原位的、右栏里的译文一起画上去
annotator.append_translation_page(1, [{"text": "译文", "source": "original", "label": "R2"}])  # 最后再插附页
annotator.append_translation_page(1, [{"text": "另一条译文"}], style=AppendixStyle(columns=2, show_source=False))  # 两栏、不带原文
annotator.save("output.pdf")
```

| 方法 | 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|------|--------|------|
| `draw` | `pno` | int | 是 | - | 页码。**同一页只画一次**，重复调用会叠字。先垫底衬，再写字；某块底衬自带不透明度的（压过格线的那种）按它自己的画 |
| `widen` | `pno` | int | 是 | - | 页码 |
| | `width` | float \| None | 否 | `None` | 栏宽（pt）；为 `None` 取原页宽 × `ratio`，且不小于 `min_width` |
| | `ratio` | float | 否 | `0.42` | 栏宽占原页宽的比例 |
| | `min_width` | float | 否 | `180.0` | 栏宽下限（pt） |
| | `background` | tuple \| None | 否 | `(0.96, 0.96, 0.96)` | 栏的底色；`None` 不铺 |
| | `divider` | bool | 否 | `True` | 是否画分隔线 |
| | `divider_color` / `divider_width` | tuple / float | 否 | `(0.6, 0.6, 0.6)` / `0.8` | 分隔线的颜色、线宽（pt） |
| `append_translation_page` | `after_pno` | int | 是 | - | 插在第几页之后 |
| | `entries` | list[dict] | 是 | - | 每项含 `text`（必有）、`source`、`label`（缺省用序号） |
| | `title` | str \| None | 否 | `None` | 附页标题；为 `None` 用"第 N 页译文"，续页自动加"（续）" |
| | `style` | `AppendixStyle \| None` | 否 | `None` | 附页版式，见下表；为 `None` 用默认版式 |
| | `font` | int \| None | 否 | `None` | 点名用字体链里的第几个字体；为 `None` 按每行文字自动挑 |
| `save` | `path` | str \| Path | 是 | - | 输出路径，父目录自动创建，**不能与原文件相同** |
| | `garbage` / `deflate` | int / bool | 否 | `3` / `True` | PyMuPDF 的垃圾回收级别、是否压缩 |

- `widen` 把栏加在"看起来的"右侧，原有内容在屏幕上的位置不变，返回栏的区域（显示坐标）；之前取好的原文位置不用改。
- `append_translation_page` 一栏排满换下一栏，各栏都满了自动续页，返回新插的页码；`entries` 为空不插页。**插页会让之前取到的页对象失效**，所以要先画完所有页再插附页。
- `save` 会先把字体子集化，输出文件只带用到的字。子集化失败不影响保存，会打一条告警并按完整字体保存（文件大一些）。

附页版式 `AppendixStyle`，也可以用 `AppendixStyle.from_mapping({...})` 从 JSON 构造：

| 字段 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `columns` | int | `1` | 栏数 |
| `show_source` | bool | `True` | 条目里带不带原文 |
| `number_format` | str | `"[{label}]"` | 编号写法，可填 `{label}`（条目自带的编号）和 `{n}`（顺序号）；空串不写编号 |
| `indent` | float | `12.0` | 译文相对编号的缩进（pt） |
| `column_gap` | float | `18.0` | 栏间距（pt） |
| `entry_gap` | float | `0.8` | 条目间距，正文字号的倍数 |
| `margin` | float | `36.0` | 页边距（pt） |
| `font_size` | float \| None | `None` | 正文字号（pt）；为 `None` 用样式的起始字号放大到不小于 9 pt |
| `source_scale` | float | `0.85` | 原文字号是正文字号的多少倍 |
| `title_size` | float \| None | `None` | 标题字号（pt）；为 `None` 是正文字号的 1.2 倍 |
| `size` | tuple[float, float] \| None | `None` | 附页页面尺寸 `(宽, 高)`（pt）；为 `None` 和原来那页一样大 |
| `label_color` / `source_color` | tuple | `(0.35, 0.35, 0.35)` | 编号、原文的颜色 |
| `text_color` / `title_color` | tuple \| None | `None` | 译文、标题的颜色；为 `None` 用样式的译文颜色 |

栏数小于 1、编号写法里有不认识的花括号字段、页边距或栏间距大到算不出栏宽，都抛 `ValueError`。

### 直接作画

不走摆放器，按显示坐标往页上直接画。调用完毕立即生效，页面带旋转、带裁切框都落得准：

```python
annotator.draw_rect(1, [56, 88, 223, 105], fill=(1, 1, 1))                  # 铺白块，把这块原文盖住（文字层还在）
annotator.draw_rect(1, [400, 300, 520, 360], stroke=(0.9, 0, 0), width=1.2)  # 画个红框
annotator.draw_line(1, [223, 96], [300, 120], color=(0.9, 0, 0), width=0.8)  # 画条线
annotator.draw_polyline(1, [[70, 20], [110, 20], [90, 45]], fill=(1, 1, 0))  # 画个三角形
annotator.draw_image(1, "logo.png", [700, 20, 760, 50])                      # 贴图，页面上看起来是正的
annotator.draw_text(1, 400, 296, "12", size=9, color=(0.9, 0, 0), halo=0.4)  # 写个编号：基线起点 (400, 296)，带 0.4pt 白边
annotator.text_width("12", 9)                                                   # 先量宽：9.0（黑体的数字是半角，一个 4.5 pt）
```

| 方法 | 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|------|--------|------|
| `draw_rect` | `pno` / `rect` | int / list[float] | 是 | - | 页码；矩形 `[x0, y0, x1, y1]` |
| | `fill` / `stroke` | tuple \| None | 否 | `None` | 填充色、描边色，RGB 各 0~1；都不给就什么也画不出来 |
| | `width` | float | 否 | `0.5` | 线宽（pt） |
| | `radius` | float | 否 | `0` | 圆角占短边的比例，0~0.5 |
| | `opacity` | float | 否 | `1` | 不透明度 |
| | `dashes` | str \| None | 否 | `None` | 虚线写法，同 PDF，如 `"[3 2] 0"`；`None` 画实线 |
| `draw_line` | `start` / `end` | list[float] | 是 | - | 起点、终点 `(x, y)` |
| | `color` / `width` | tuple / float | 否 | `(0, 0, 0)` / `0.5` | 线色、线宽 |
| `draw_polyline` | `points` | list[list[float]] | 是 | - | 顶点列表，至少两个 |
| | `stroke` / `fill` | tuple \| None | 否 | `None` | 描边色、填充色 |
| | `close` | bool | 否 | `True` | 是否首尾相连 |
| `draw_image` | `image` | str \| bytes | 是 | - | 图片文件路径，或图片内容的字节 |
| | `rect` | list[float] | 是 | - | 目标矩形 |
| | `keep_proportion` | bool | 否 | `True` | 是否保持图片原来的宽高比 |
| | `overlay` | bool | 否 | `True` | 盖在原有内容之上，还是垫在下面 |
| `draw_text` | `pno` / `x` / `baseline` / `text` | int / float / float / str | 是 | - | 页码；基线起点的横、纵坐标（显示坐标）；要写的文字 |
| | `size` / `color` | float / tuple | 是 | - | 字号（pt）；字色，RGB 各 0~1 |
| | `halo` | float | 否 | `0` | 文字外面白边的宽度（pt），0 关闭。压在表格线、深色图上也看得清 |
| | `angle` | float | 否 | `0` | 基线方向角（度），0 是从左到右，可以取任意角度 |
| | `font` | int \| None | 否 | `None` | 用字体链里的第几个字体；为 `None` 按文字自动挑 |
| `text_width` | `text` | str | 是 | - | 要量的文字 |
| | `font_size` | float \| None | 否 | `None` | 字号（pt）；为 `None` 用样式的起始字号 |
| | `font` | int \| None | 否 | `None` | 用字体链里的第几个字体量；为 `None` 按文字自动挑 |

盖住原文只是在上面铺了色块，文字层还在，复制、搜索仍能搜到。

`draw_text` 不折行、不避让、不垫底衬，位置、大小、颜色全由调用方定，适合写编号、角标这类短标记。带了 `halo` 时白边那一层也是文字，
成品里复制、搜索这几个字会出现两遍，所以只拿它写标记，译文走摆放器。`font` 超出字体链的范围时抛 `IndexError`。

## 已知坑与版本兼容

| 现象 | 根因 | 解法 |
|------|------|------|
| 报 `页对象已失效`、或 `'NoneType' object has no attribute ...` | 文档增删页之后，之前取到的页对象作废 | 每次用 `doc[页码 - 1]` 现取，不要缓存页对象 |
| 同一段译文印了两遍 | 同一页 `draw` 调了两次 | 一页的译文全部登记完再 `draw` 一次 |
| 从成品里复制、搜索译文，每行出现两遍 | 开了光晕（`halo > 0`），描边那一层也是文字；`draw_text` 带 `halo` 写的字同理；硬塞时字压到了别的字的那几块也带白边 | 译文的光晕关掉（默认就是关的），靠底衬 `chip` 保证可读；`draw_text` 的 `halo` 只用在编号这类短标记上；硬塞的那几块是没办法才加白边的，交稿前挑出来看一眼 |
| 硬塞（`force`）的译文压到了别的字 | 上下左右都找不出不压字的地方，才挑了压得最少的；字压到字的没垫底衬，英文还在，只是挤 | 能进右栏的别用 `force`；个别块手动指定摆法（`area` / `explicit`），或缩小周围的障碍（比如把不翻的块从障碍里拿掉） |
| 右栏的译文印在了原位译文上面、或右栏里字的方向不对 | 页面带旋转时自己用 PyMuPDF 的接口往右栏画 | 用 `Annotator` 画，它负责旋转页的换算 |
| 报 `save to original must be incremental` | 输出路径与输入是同一个文件 | 输出换个文件名 |
| 报 `字体不允许嵌入` | 指定的字体文件不允许嵌入 PDF | 换一个字体文件 |
| 某个字落不下来（显示成方块或空白） | 字体里没有这个字的字形 | `find_font(sample=...)` 传入要写的字来筛字体，或换字体 |
| 用微软雅黑，译文里的空格搜不到 | 微软雅黑的空格和不换行空格共用一个字形，写进 PDF 后空格变成了不换行空格 | 默认不选微软雅黑；确要它，`find_font(..., plain_space=False)` |
| 自己调 PyMuPDF 落字，位置偏了、字是横着的 | 把显示坐标直接给了 PyMuPDF 的接口，或页面带旋转 | 用 `page_rect` 换成页面坐标；带旋转的页交给 `Annotator` 画 |
| `insert_text` 报 `bad rotate value` | rotate 不是 90 的倍数 | 页面旋转补偿只传 0 / 90 / 180 / 270；译文要任意角度，用 `placer.explicit(..., angle=)` |
| 斜排的字、或者转了 180° 的页面上的字，取字结果的外框跑到了基线另一侧 | 取字工具算外框时一律按"字身在基线上方"算 | 方向看 `dir`；要核对位置就渲染出来看墨迹 |
| 自己用 `insert_image` 贴图，带裁切框偏移的页上位置不对 | PyMuPDF 内部的坐标换算没算裁切框偏移 | 用 `annotator.draw_image` |
| 扫描件取不到字 | 没有文字层，或只有隐藏的 OCR 层 | `image_regions` + OCR 或视觉模型；隐藏层文字带 `visible=False` |
| 扫描件上的表格归不了格 | 纸扫出来的页没有矢量表格线，`vector_grid` 是空的 | `raster_grid(render_bitmap(page, dpi=300))`，输出形状和 `vector_grid` 一样 |
| 自己用 `page.get_drawings()` 找表格线，拿到的外框是把好几个格子圈在一起的大框 | PyMuPDF 按路径返回：一条路径里画了多个形状（比如一个框的四条边）时，只给一个并集 `rect` | 逐个形状取 `items` 里的子项（`re` 带自己的矩形，`l` 带两个端点）；或者直接用 `vector_grid`，它就是这么取的 |
| 侧着印的段落行序颠倒了，或标题被并进了段落 | 自己按（上，左）排序合并，侧排文字的"下一行"在左边或右边而不是下面 | 用 `pykunlun.text` 的 `merge_boxes` 合并 `text_items` 的结果（带 `dir`）；同在 `pykunlun.text` 的 `group_cells` 归格只认横排表格线，侧排表格里的文字会全算散文字 |
| OCR 很慢 | 每页都重建引擎 | 建一个 `OcrEngine` 实例，用 `ocr=` 传进去复用 |

| 告警 | 含义 | 是否需处理 |
|------|------|-----------|
| `字体子集化失败，按完整字体保存` | 字体子集化出错，输出文件大一些 | 否 |

| 组件 | 要求 | 说明 |
|------|------|------|
| PyMuPDF | 2.x | 在 2.1 上验证；1.x 的 `Shape`、`Page.get_fonts` 等接口签名不同，未验证 |
| numpy | 2.x | 在 2.5 上验证 |
| Python | ≥ 3.11 | 在 3.13 上验证 |

## 完整示例

一份常见流程：表格格子里的文字和正文都试着原位放，放不下的收进右栏。

```python
import pymupdf

from baibao.office.pdf import AnnotateStyle, Annotator, raster_grid, render_bitmap, text_items, vector_grid
from pykunlun.text import group_cells, merge_boxes


def translate(text: str) -> str:
    """换成真正的翻译（调模型或查词典）。"""
    return "译文：" + text[:12]


doc = pymupdf.open("input.pdf")
annotator = Annotator(doc, style=AnnotateStyle(font_size=6.5))
for pno in range(1, doc.page_count + 1):
    page = doc[pno - 1]                                          # 每页现取，不缓存页对象
    items = [it for it in text_items(page) if it["visible"]]
    grid = vector_grid(page)
    if not grid["hlines"]:                                       # 扫描件没有矢量线：在位图上找
        grid = raster_grid(render_bitmap(page, dpi=300))
    grouped = group_cells(items, grid)

    placer = annotator.placer(pno, obstacles=[it["bbox"] for it in items])
    overflow = []                                                # 原位放不下的：(译文, 原文的纵坐标)
    for cell in grouped["cells"]:                                # 表格格子：格内自动找位
        box = placer.auto(translate(cell["text"]), cell["bbox"], cell=cell["rect"])
        if box is None:
            overflow.append((translate(cell["text"]), cell["bbox"][1]))
        else:
            placer.add(box)
    for block in merge_boxes(grouped["free"]):                   # 格外的文字：原文正下方
        box = placer.auto(translate(block["text"]), block["bbox"])
        if box is None:
            overflow.append((translate(block["text"]), block["bbox"][1]))
        else:
            placer.add(box)

    if overflow:
        sidebar = annotator.widen(pno, width=170)               # 加宽出右栏
        for text, y in overflow:
            box = placer.stack([(text, y)], sidebar)[0]
            if box is not None:
                placer.add(box)
    annotator.draw(pno)

annotator.save("output.pdf")
```
