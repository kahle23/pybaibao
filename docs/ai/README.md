# AI 能力（baibao.ai）

`baibao.ai` 提供统一的 AI 能力接口，采用策略模式设计，支持运行时自由切换后端实现。分两个子域：

| 子域 | 功能 | 文档 |
|------|------|------|
| `baibao.ai.llm` | 大语言模型对话：兼容 OpenAI API 格式，多配置切换、流式输出 | [llm.md](./llm.md) |
| `baibao.ai.ocr` | 文字识别：RapidOCR（默认）/ EasyOCR / PaddleOCR / 常驻服务，含 `ocr`、`ocr_server` 命令 | [ocr.md](./ocr.md) |

依赖都按需自动安装：LLM 首次使用装 `openai`；OCR 默认引擎 RapidOCR 首次使用自动装，EasyOCR / PaddleOCR 按需另装（依赖较重，见 [ocr.md 的依赖说明](./ocr.md#依赖说明)）。
