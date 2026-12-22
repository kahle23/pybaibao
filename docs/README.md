# baibao 使用指南

百宝（baibao）—— 方便好用的 Python 常用功能库，把日常开发反复用到的能力（AI、数据库、邮件、渲染、自动化测试、CLI 工具）封装成简洁 API，开箱即用。安装总入口见 [根 README](../README.md#开始使用)。

## 从哪开始

- **第一次用**：看 [根 README](../README.md) 的"开始使用"，3 步装好并跑通。
- **要用某个模块**：直接开下表对应篇，篇内"快速上手"在最前。
- **遇到报错 / 升级版本**：跳各篇的"已知坑与版本兼容"小节，坑表一行一坑方便定位。

## 文档清单

| 文档 | 类型 | 一句话定位 |
|------|------|-----------|
| [cli](./cli/README.md) | 命令 | `python -m baibao` 全部命令速查、通用约定与扩展指南；各命令的详解在所属模块篇 |
| [ai](./ai/README.md) | 模块 | 统一 AI 能力：LLM 对话（[llm.md](./ai/llm.md)）、OCR 文字识别（[ocr.md](./ai/ocr.md)，含 `ocr`/`ocr_server` 命令） |
| [ai_agent](./ai_agent/README.md) | 模块 | AI agent 配套：记忆（[memory.md](./ai_agent/memory.md)，`am`）、prompt 模板库（[prompt.md](./ai_agent/prompt.md)，`ap`）、技能配套（[skill.md](./ai_agent/skill.md)） |
| [autotest](./autotest/README.md) | 模块 | Playwright E2E 测试基础设施（BasePage/真实输入/登录态缓存/DOM 摘要探针） |
| [code](./code/README.md) | 模块 | Java 源文件迁移：改 package + 同步 import（`move_java` 命令） |
| [data](./data/README.md) | 模块 | 货币查询与元数据定义（Field/Style） |
| [db](./db/README.md) | 模块 | MySQL/PostgreSQL/SQLite 统一客户端（含 `rdb` 命令）；备份单独见 [dump.md](./db/dump.md) |
| [message](./message/README.md) | 模块 | 邮件发送（文本/HTML/附件，自动判 SSL/STARTTLS） |
| [net](./net/README.md) | 模块 | 网站「打开慢」检测（`web_check` 命令）：分阶段计时、吞吐测试、国内外对照与自动结论 |
| [office](./office/README.md) | 模块 | 办公文档：PDF 提取、出图、识别与译文标注（[pdf.md](./office/pdf.md)）；Excel 通用样式模型（[excel.md](./office/excel.md)） |
| [oss](./oss/README.md) | 模块 | 对象存储统一管理（本地目录/阿里云 OSS，`oss` 命令） |
| [render](./render/README.md) | 模块 | HTML 报告片段（表格/图表/指标卡片）、Jinja2 模板引擎；HTML 转 xlsx 见 [convert.md](./render/convert.md) |
| [system](./system/README.md) | 模块 | 环境变量永久写入（Windows/Unix），含 `python_path_setup` 命令 |
| [task](./task/README.md) | 模块 | AI 计划任务：建任务/拆步骤/认领/断点续跑（`pt` 命令） |
| [text](./text/README.md) | 模块 | 源文件乱码检测与修复（UTF-8 当 GBK 解读型，`mojibake` 命令） |
| [work](./work/README.md) | 模块 | 工作事项管理：事项 + 阶段链 + 留痕（`wi` 命令） |
| [开发指南](./dev.md) | 指南 | 本地安装、开发依赖、代码质量检查、打包上传、文档怎么摆 |

## 可选能力与依赖

baibao 核心依赖很轻（仅 `pykunlun`），重依赖按需安装：

| 能力 | 安装方式 | 文档 |
|------|---------|------|
| OCR — RapidOCR（默认引擎） | 首次使用时自动安装（`rapidocr` + `onnxruntime`） | [ai/ocr.md](./ai/ocr.md) |
| OCR — EasyOCR（多语言） | `pip install easyocr opencv-python numpy` | [ai/ocr.md](./ai/ocr.md) |
| OCR — PaddleOCR（中文精度更高） | `pip install paddlepaddle paddleocr opencv-python numpy` | [ai/ocr.md](./ai/ocr.md) |
| OCR HTTP 常驻服务 | `pip install bottle`（首次启动自动安装） | [ai/ocr.md](./ai/ocr.md) |
| PDF（PyMuPDF、numpy） | 首次使用时自动安装 | [office/pdf.md](./office/pdf.md) |
| 对象存储 — 阿里云 OSS | 首次使用时自动安装（`oss2`） | [oss/README.md](./oss/README.md) |
| 自动化测试 | `pip install "baibao[autotest]"` | [autotest/README.md](./autotest/README.md) |
| 全部可选依赖 | `pip install "baibao[all]"` | — |
| 开发依赖（ruff/mypy/pytest） | `pip install "baibao[dev]"` | — |

> 国内镜像加速：上述命令末尾加 `-i https://pypi.tuna.tsinghua.edu.cn/simple/`。`pip_install` / `pip_upgrade` 命令已内置清华/阿里云/官方源自动 fallback。

## 通用约定

- **导入按子包路径来**：哪个符号从哪导入，以各篇"快速上手"的示例为准，示例可直接复制。
- **命令详解跟着模块走**：`python -m baibao` 的命令属于哪个模块，用法就写进该模块的文档；全命令速查在 [cli/README.md](./cli/README.md)。
- **目录结构对齐包结构**：`docs/<包名>/` 对应 `src/baibao/<包名>`，新增模块时文档放哪、要动哪几处，见[开发指南的"文档怎么摆"](./dev.md#文档怎么摆)。
- **抽象在 pykunlun，重实现在这里**：`RdbClient`、`OcrEngine`、`OssManager` 等抽象基类都在 pykunlun（见其仓库文档），baibao 提供带第三方依赖的具体实现（MySQL/PostgreSQL 客户端、EasyOCR/PaddleOCR、阿里云 OSS 等）。
