# convert — HTML 转带样式 Excel（html2xlsx）

> `baibao.render.convert` 把源 HTML 文档转写成 Excel 成稿，目前包含 html2xlsx 一个转换器：把语义 HTML（带 class 与行内样式，无 `<style>` 块）转成带样式的 xlsx 文件，保留表格结构与合并单元格、边框、字体、对齐、背景填充、列宽、行高、浮动图片和 A4 打印设置。面向合同、单据这类"表格 + 段落"型 HTML 存档转 Excel，也适用于任意同类 HTML 的降级转写。

render 包按"对 HTML 做什么"分工：[html](./README.md) 造 HTML（数据 → 片段），template 填 HTML（模板 → 实例），convert 消费 HTML（源文档 → 成稿）。转换的本质仍是渲染——把 CSS 视觉模型转写成 Excel 视觉模型，后者就是 [office.excel](../office/excel.md) 那套通用样式模型（`CellStyle`/`BorderStyle`/`ImageAnchor`）。

## 快速上手

最简单的一转，什么都不配：表格全线框，其余按 HTML 原样落。

```python
from baibao.render.convert import convert_html_to_xlsx

html = """
<table>
  <tr><th style="width:50%">品名</th><th style="width:25%">数量</th><th style="width:25%">金额</th></tr>
  <tr><td>款A</td><td>10</td><td style="color:red">USD 100.00</td></tr>
</table>
"""
result = convert_html_to_xlsx(html, "报价单.xlsx")
print(result.rows, result.merges)
for w in result.warnings:      # 降级清单：哪些样式没落上，看这里
    print(w)
```

业务 HTML 有自己的 class 语义（哪个 class 是标题、哪块左右分栏、印章贴在哪）时，用规则集注入，见下文。

## 入口与依赖

对外入口 `convert_html_to_xlsx`：

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `html` | str | 是 | - | 语义 HTML 字符串：带 class 与行内样式，无 `<style>` 块 |
| `output_path` | str \| Path | 是 | - | 输出 xlsx 路径 |
| `profile` | Html2XlsxProfile \| None | 否 | `None` | 转换规则集；`None` 用通用默认（全线框表格、无多栏规则） |
| `sheet_name` | str \| None | 否 | `None` | 工作表名，默认 Sheet1 |
| `images` | dict[str, bytes] \| None | 否 | `None` | `<img src>` 到图片字节数据的映射，引擎不联网下载 |
| `renderer_class` | type[Html2XlsxRenderer] \| None | 否 | `None` | 换用自定义渲染器（`Html2XlsxRenderer` 的子类），一般用不到 |

返回 `Html2XlsxResult`。输出路径不可写抛 `OSError`；依赖自动安装失败抛 `ImportError`。

依赖 bs4（beautifulsoup4）与 openpyxl，第一次真正用到时经 pykunlun 的 modutil 自动安装，`import` 本包零副作用。常用的入口和模型类随 `baibao.render.convert` 转出；`Html2XlsxRenderer` 与其余内部名从 `baibao.render.convert.html2xlsx` 导入。

## 转换规则集：Html2XlsxProfile

引擎本身不含业务词汇。一份合同 HTML 里哪个 class 是标题、哪块左右分栏、印章贴到哪个格子，都由规则集注入：

| 字段 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `container_class` | str \| None | `None` | 内容根节点的 class，只转它包住的部分；`None` 时取 `<body>`（没有 body 用整棵树）。指定的 class 没找到时记警告并退回 body |
| `class_styles` | dict[str, CellStyle] | `{}` | class 到样式的映射。键支持 `.cls`、`tag` 与两级作用域 `.scope .cls`；命中多条按特异性（作用域级数）从低到高依次合并 |
| `full_width_border` | bool | `True` | 表格默认全线框：单元格四边补细线；行内显式 `border: none` 仍可关掉单边 |
| `column_layouts` | dict[str, tuple[float, ...]] | `{}` | 多栏容器规则：容器 class 到各子块的相对宽度（如 `{"head": (1.0, 1.0)}`）；未登记的容器按纵向堆叠降级 |
| `table_style_rule` | Callable \| None | `None` | 位置规则回调 `(table_class, row_idx, col_idx, style, total_rows) -> style`，做 `tr:nth-child` 类的按位覆盖（如签署栏"第 2 行第 1 列去底线"） |
| `image_rule` | Callable \| None | `None` | 图片规则回调 `(img_node, containing) -> ImageAnchor \| None`。`containing` 是 `("table", table_class, row, col)` 或 `("block", class)`；返回 `None` 跳过该图 |
| `total_width_chars` | float | `118.0` | 列宽总预算（字符数），默认按 A4 纵向、10pt 左右字号 |
| `base_grid_cols` | int | `24` | 基础网格列数，最小 8 |
| `row_height_factor` | float | `1.35` | 行高系数，见"列宽与行高" |
| `landscape` | bool | `False` | 打印方向；`False` 为 A4 纵向 |
| `table_column_widths` | dict[str, tuple[float, ...]] | `{}` | 指定某张表各列的百分比宽度（键为表格 class），优先级高于首行 `width%` |

## 样式从哪来

一个节点最终用哪个单元格样式，按三层从低到高合成（`CellStyle.merge`）：

1. **标签默认**：th 水平垂直居中加粗；b/strong/h1~h3 加粗；i/em 斜体；u 下划线。
2. **class 映射**：`profile.class_styles` 命中的样式。
3. **行内样式**：`style` 属性，优先级最高，只认下表白名单里的 CSS。

字号三层合成完仍是 `None` 的，按 9pt 落格；表格单元格垂直对齐没指定的按居中。

## 支持的 CSS 属性（行内样式白名单）

| CSS 属性 | 落到 | 规则 |
|----------|------|------|
| `text-align` | `halign` | left/center/right；其他值记警告 |
| `vertical-align` | `valign` | top/middle/bottom；middle 记 center |
| `font-weight` | `bold` | 仅 bold/700/800/900 |
| `font-size` | `font_size_pt` | 仅 px，按 96dpi 折算（× 0.75） |
| `color` | `font_color` | 见下方"颜色" |
| `background` / `background-color` | `fill_color` | 纯色填充，颜色同上 |
| `white-space` | `wrap_text` | 仅 pre-line |
| `width` | `width_percent` | 仅百分比；表格首行的值参与列宽计划 |
| `border` | 四边 `BorderStyle` | `Npx solid 颜色` → thin 细线；`none`/`0` 显式去边框 |
| `border-top` / `-bottom` / `-left` / `-right` | 对应单边 | 同上，只动一条边 |

**颜色**：认 `#RGB`、`#RRGGBB` 与九个英文色名（black/white/red/green/blue/gray/grey/yellow/orange），统一转成 ARGB（补 `FF` 不透明前缀）；`rgb(...)` 等写法不认，记警告。边框颜色解析不了时退黑色。

白名单之外的属性（letter-spacing、mix-blend-mode 这类没有 Excel 对应物的）忽略并记警告；认识的属性给了不认识的值（如 `text-align: justify`）也记警告。所有降级都进 `warnings`，不做静默丢弃。

## HTML 结构的转写范围

- **表格**：`table`/`tr`/`td`/`th`。`colspan`/`rowspan` 展开成合并单元格，值写在段首，边框铺满合并区每个成员格；th 按标签默认居中加粗。单元格里的行内标签连排、`<br>` 换行；嵌在单元格里的小表格只取文字，不再展开成子表。同一张工作表可以放多张表，表与表之间空一行。
- **段落**：p/div/li 等块级元素各成一行；span/b/strong/i/em/u/a/label/small/sub/sup/font 这些行内标签的文本连续拼接；`<br>` 转单元格内换行。段落与多栏子块一律自动换行、顶端对齐。
- **容器块**：自身没有直接文本、子块各自带文本的容器（如条款列表），逐子块成行，容器样式向下继承；直接文本和行内子元素混排的块（如"标签：值"）保持整行，不拆开。
- **多栏容器**：登记进 `column_layouts` 的容器，各子块按相对宽度并排到基础列段（Excel 没有 flex，这是近似摆法），没文字的子块不占栏。
- **有序列表**：`<ol>` 的直接子项自动加 `1. `、`2. ` 编号，复刻 HTML 有序列表的观感。
- **跳过**：script、style、hr；HTML 注释与声明节点不产出文本，不会以字面标签泄漏进单元格。
- **其他标签**：上面没列的块级标签按普通块处理，取文字成行。

## 列宽与行高

Excel 的列宽是整列属性，而一份文档里多张表的列宽比例各不相同，引擎用**基础网格**统一：工作表物理列等宽（默认 24 根，总宽预算 118 字符，每根约 4.9 字符），每张表把自己的逻辑列按百分比映射到基础列段，再靠合并单元格表达比例，多表共存互不干扰。

每张表的列宽百分比按这个优先级取：

1. `profile.table_column_widths[表格class]`；
2. 首行单元格行内的 `width: N%`；
3. 都没有则均分。标注合计不满 100% 时，没标的列均摊剩余。

行高按内容行数估算：行数看换行数和显示宽度（中日韩全角字符记 2 个字符宽，可用宽度按字号缩放），行高 = 行数 × 字号pt × `row_height_factor` + 固定余量。下限 14pt，上限 220pt——超长内容截断显示，不把一行撑到荒谬高度。

## 图片

引擎不联网。`<img>` 的字节数据由调用方下载好，经 `images={"src": bytes}` 传入；`images` 里没有的 src 记警告跳过。每张图经 `profile.image_rule` 问一次锚点，返回 `None` 跳过该图；`ImageAnchor` 的 `row`/`col` 给 0 表示落到宿主单元格（表格单元格或块级元素所在位置）。图片以浮动图片写入，显示大小用锚点里的 `width_px`/`height_px`。

## 结果摘要：Html2XlsxResult

| 字段 | 类型 | 说明 |
|------|------|------|
| `output_path` | Path | 输出文件路径 |
| `rows` | int | 最后一行有内容的行号（1 起） |
| `cols` | int | 基础网格列数 |
| `merges` | int | 合并单元格个数 |
| `images` | int | 落进文件的图片数 |
| `warnings` | list[str] | 降级与忽略清单，同类按首次出现去重 |

`warnings` 常见条目：容器 class 没找到、图片无字节数据、无法解析的样式值、白名单外的 CSS 属性。转换完扫一遍 `warnings`，就知道哪些样式没落上。

## 打印设置

每张工作表按 A4 出：宽度压进一页（`fitToWidth=1`、`fitToHeight=0`，长度顺着内容分页），页边距左右 0.39 英寸、上下 0.49 英寸，方向由 `profile.landscape` 决定。

## 已知限制

- 不解析 `<style>` 块，也不做 CSS 级联计算。样式只能来自标签默认、class 映射、行内样式这三层。
- 行内样式只认白名单（见上表）：font-size 仅 px、width 仅百分比、border 仅 `Npx solid 颜色`；`rgb()`、em、pt 这些写法都不认。
- 边框解析后一律 thin 细线，`1px`、`2px` 的线宽差别不保留。
- 所有内容按文本写入单元格，没有数值与日期格式：金额落进 Excel 不是可求和的数字。
- 行高上限 220pt，超长内容截断显示。
- 引擎不联网，图片字节必须调用方自备。
- flex、绝对定位没有精确对应物，多栏布局是列段并排的近似。

## 完整示例

一份购销合同 HTML 转带样式的 Excel：标题居中、抬头左右分栏、金额右对齐、签署栏去底线、公章贴到签署格。

```python
from baibao.render.convert import (
    BorderStyle, CellStyle, Html2XlsxProfile, ImageAnchor, convert_html_to_xlsx,
)


def seal_rule(img, containing):
    # class 带 seal 的图片贴到宿主单元格，120×120
    if "seal" in (img.get("class") or []):
        return ImageAnchor(row=0, col=0, width_px=120, height_px=120)
    return None


def sign_rule(table_cls, row_idx, col_idx, style, total_rows):
    # 签署栏第 2 行第 1 列去底线（对应 CSS 的 tr:nth-child(2) td:first-child）
    if table_cls == "sign-table" and row_idx == 1 and col_idx == 0:
        return style.merge(CellStyle(border_bottom=BorderStyle(style=None)))
    return style


profile = Html2XlsxProfile(
    container_class="contract",
    class_styles={
        ".title": CellStyle(bold=True, font_size_pt=14, halign="center"),
        ".head-left": CellStyle(halign="left"),
        ".head-right": CellStyle(halign="right"),
        ".num": CellStyle(halign="right"),
    },
    column_layouts={"contract-head": (1.0, 1.0)},   # 抬头左右两栏等宽
    table_style_rule=sign_rule,
    image_rule=seal_rule,
)

html = """
<div class="contract">
  <div class="title">购销合同</div>
  <div class="contract-head">
    <div class="head-left"><p>需方：甲公司</p></div>
    <div class="head-right"><p>合同编号：HT-2026-001</p></div>
  </div>
  <table class="goods-table">
    <tr><th style="width:50%">品名</th><th style="width:25%">数量</th><th style="width:25%">金额</th></tr>
    <tr><td>款A</td><td>10</td><td class="num">USD 1,393.20</td></tr>
  </table>
  <ol>
    <li>凭样品进行买卖。</li>
    <li>卖方送货物入买方仓库。</li>
  </ol>
  <table class="sign-table">
    <tr><td>供方（章）</td><td>需方（章）</td></tr>
    <tr><td><img class="seal" src="seal.png"></td><td>年 月 日</td></tr>
  </table>
</div>
"""

import base64
from pathlib import Path

# 印章图示意：真实场景读现成的图；这里自造一个 1x1 png 保证示例能独立跑
Path("seal.png").write_bytes(base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="))
with open("seal.png", "rb") as f:
    images = {"seal.png": f.read()}

result = convert_html_to_xlsx(html, "合同.xlsx", profile=profile,
                              sheet_name="购销合同", images=images)
print(result.rows, result.merges, result.images)
for w in result.warnings:
    print(w)
```

示例里的每个用法（规则集字段、两个回调的签名、images 传字节、结果摘要）都对应 `tests/render/convert/test_html2xlsx.py` 里验证过的行为。
