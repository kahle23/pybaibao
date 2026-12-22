# excel — Excel 通用样式模型

> `baibao.office.excel` 是 Excel 格式家族（xls/xlsx/xlsm）通用的样式模型层：三个纯 dataclass，描述单元格样式（`CellStyle`）、单边框（`BorderStyle`）与浮动图片锚定（`ImageAnchor`）。模型不绑定实现库，落到具体文件由各实现层负责映射到目标库（openpyxl/xlwt 等）——本仓库目前的实现是 [render.convert.html2xlsx](../render/convert.md) 的 openpyxl 渲染器，它解析 HTML 得到的 Excel 样式用的就是这套词汇。

office 包按文档家族分子域，另一子域 PDF 见 [pdf.md](./pdf.md)。

## 通用约定

- 颜色统一用 ARGB 八位十六进制字符串，前两位是透明度，`FF` 为不透明：`FF000000` 黑、`FFFF0000` 红。
- 样式字段为 `None` 表示"未指定"：多层样式合成时，`None` 不覆盖别人，非 `None` 才覆盖。
- 纯数据模型：只 import 标准库，`import baibao.office.excel` 不装、不导入任何第三方库，零副作用。三个模型都能从 `baibao.office.excel` 直接导入。

## CellStyle — 单元格样式

| 字段 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `bold` / `italic` / `underline` | bool \| None | `None` | 加粗 / 斜体 / 下划线 |
| `font_name` | str \| None | `None` | 字体名（如 宋体/Arial） |
| `font_size_pt` | float \| None | `None` | 字号，单位 pt |
| `font_color` | str \| None | `None` | 字体颜色（ARGB） |
| `fill_color` | str \| None | `None` | 背景填充色，纯色（ARGB） |
| `halign` | str \| None | `None` | 水平对齐：left/center/right |
| `valign` | str \| None | `None` | 垂直对齐：top/center/bottom |
| `wrap_text` | bool \| None | `None` | 是否自动换行 |
| `border_top` / `border_bottom` / `border_left` / `border_right` | BorderStyle \| None | `None` | 四边边框，各边独立指定 |
| `width_percent` | float \| None | `None` | 相对宽度意图（列宽百分比，如 50.0），供表格列计划使用；本身不改单元格的显示 |

两个方法，都返回新对象，原对象不动：

- `merge(override)`：override 里非 `None` 的字段覆盖当前值，其余保持原样。分层样式合成靠它：`默认层.merge(class层).merge(行内层)`。
- `with_grid_borders(side)`：四边补上指定边框，已有显式边框的边不动。做"表格全线框、个别格去边"用得着。

## BorderStyle — 单边框

| 字段 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `style` | str \| None | `"thin"` | 线型（如 thin/medium/dashed/double）；`None` 表示显式无边框 |
| `color` | str \| None | `"FF000000"` | 线色（ARGB），默认黑 |

`BorderStyle()` 就是细黑线，补全线框常用它。`style=None` 的意义在合成时体现：`border_bottom=BorderStyle(style=None)` 占住了字段位，`merge` 时挡掉更早层给的边框——"这格就是不要线"和"这层没表态"（`border_bottom=None`）是两回事。

## ImageAnchor — 浮动图片锚定

Excel 的浮动图片不住在单元格里，锚定描述它钉在哪一格、多大、偏多少：

| 字段 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `row` | int | 必填 | 锚定行号（1 起）；`0` 表示由实现层落位到当前单元格所在行 |
| `col` | int | 必填 | 锚定列号（1 起）；`0` 同理，落到当前单元格所在列 |
| `width_px` / `height_px` | int | 必填 | 显示宽、高，px |
| `offset_x_px` / `offset_y_px` | int | `0` | 相对锚点的水平、垂直偏移，px |

## 典型用法

```python
from baibao.office.excel import BorderStyle, CellStyle

base = CellStyle(font_name="宋体", font_size_pt=9, valign="center")
money = base.merge(CellStyle(halign="right"))                  # 只改对齐，其余继承 base
boxed = base.with_grid_borders(BorderStyle())                  # 四边补细黑线
no_under = boxed.merge(CellStyle(border_bottom=BorderStyle(style=None)))  # 显式去底线
```

模型只描述样式，写进 xlsx 要靠实现层。仓库里现成的实现是 html2xlsx 的 openpyxl 渲染器，用法与 CSS 映射规则见 [render/convert.md](../render/convert.md)。

## 谁在用

- `baibao.render.convert.html2xlsx`：仓库里唯一的生产调用方。它的 CSS→Excel 映射产出 `CellStyle`/`BorderStyle`，印章这类浮动图片经 `ImageAnchor` 锚定。
- 设计意图是这套词汇供 xls/xlsx/xlsm 各格式的读写实现共用；除 html2xlsx 及其测试（tests/render/convert/test_html2xlsx.py）外，仓库里还没有别的实现，仓库外有没有调用方没核实。
