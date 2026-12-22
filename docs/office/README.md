# 办公文档（baibao.office）

`baibao.office` 处理办公文档格式，分两个子域：

| 子域 | 功能 | 文档 |
|------|------|------|
| `baibao.office.pdf` | PDF 取内容（文字层/图片区域/表格线）、渲染成图、墨迹分析、局部 OCR、落译文 | [pdf.md](./pdf.md) |
| `baibao.office.excel` | Excel 通用样式模型（`CellStyle`/`BorderStyle`/`ImageAnchor`，纯 dataclass，不绑定实现库） | [excel.md](./excel.md) |

两个子域的衔接：`render.convert.html2xlsx`（见 [render/convert.md](../render/convert.md)）用 excel 的样式模型当词汇表，把语义 HTML 转成带样式的 xlsx。
