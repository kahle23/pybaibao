# BaiBao (百宝)

方便好用的 Python 常用功能库。把日常开发中反复用到的能力（日志、包管理、数据库、邮件、OCR、自动化测试）封装成简洁的 API，开箱即用。<br />

[![PyPI](https://img.shields.io/pypi/v/baibao.svg)](https://pypi.org/project/baibao/)

<br />

## 优势

- **统一抽象，随时替换** — LLM、OCR、模板引擎均采用策略模式设计，共享同一抽象接口，运行时自由切换后端实现
- **零配置依赖管理** — `import_module()` 首次导入时自动检测并安装缺失的包；pip 操作内置清华、阿里云等多镜像自动 fallback
- **数据库双模支持** — 连接池模式（高并发/线程安全）与单连接模式（轻量级）自由切换，MySQL / PostgreSQL 驱动自动安装
- **可扩展 CLI 框架** — 基于注册机制的命令行系统，支持命令缩写、帮助命令、线程安全，轻松添加自定义命令
- **配置即代码** — 所有配置类均为 `dataclass`，支持从 JSON 一键加载，自动校验必填字段，拒绝运行时 TypeError
- **邮件收发一体** — 支持纯文本、HTML 和附件，自动判断 SSL / STARTTLS 加密方式，抄送/密送/群发一应俱全

<br />

## 开始使用

### 安装

```bash
# 安装 baibao（使用清华镜像源加速）
pip install baibao -i https://pypi.tuna.tsinghua.edu.cn/simple/
```

<br />

### OCR 引擎（可选）

`baibao.ai.ocr` 默认用 RapidOCR（轻量本地引擎，模型约 30MB 随包自带，中英文），也可切 EasyOCR（多语言）或 PaddleOCR（中文精度更高）。PaddleOCR 封装会**按已装版本自动选择** `PaddleOcrV2`（2.x API）或 `PaddleOcrV3`（3.x API），无需钉版本。后两者依赖较重，按需装其一：

```bash
# RapidOCR（默认）—— 首次使用自动安装，无需手动操作
python -m pip install rapidocr onnxruntime opencv-python numpy -i https://pypi.tuna.tsinghua.edu.cn/simple/

# EasyOCR（多语言）—— 首次使用自动安装，另需下载约 1GB 模型
python -m pip install easyocr opencv-python numpy -i https://pypi.tuna.tsinghua.edu.cn/simple/

# PaddleOCR（中文精度更高）—— 2.x / 3.x 均可，baibao 自动适配
python -m pip install paddlepaddle paddleocr opencv-python numpy -i https://pypi.tuna.tsinghua.edu.cn/simple/
```

> PaddleOCR 在新版 Python（3.13）/ Windows 上有几个坑（torch 的 `c10.dll`、paddlepaddle 的 mkldnn PIR bug、3.0.0 与 PP-OCRv6 不兼容等），其中 mkldnn 的坑 baibao 已内置绕过。详见 [OCR 文档 — PaddleOCR 版本与已知坑](./docs/ai/ocr.md)。

<br />

### 模块概览

> 完整文档清单与使用指南见 [docs/README.md](./docs/README.md)。

| 分类 | 模块 | 功能 | 文档 |
|------|------|------|------|
| **AI** | `baibao.ai` | LLM 对话（OpenAI 兼容）、OCR 文字识别 | [文档](https://github.com/kahle23/pybaibao/blob/master/docs/ai/README.md) |
| **AI Agent** | `baibao.ai_agent` | AI 记忆（`am`）、prompt 模板库（`ap`）、技能配套 | [文档](https://github.com/kahle23/pybaibao/blob/master/docs/ai_agent/README.md) |
| **计划任务** | `baibao.task` | AI 计划任务：建任务/拆步骤/认领/断点续跑（`pt`） | [文档](https://github.com/kahle23/pybaibao/blob/master/docs/task/README.md) |
| **工作事项** | `baibao.work` | 事项管理：事项 + 阶段链 + 留痕（`wi`） | [文档](https://github.com/kahle23/pybaibao/blob/master/docs/work/README.md) |
| **PDF** | `baibao.office.pdf` | PDF 提取、出图、识别与译文标注 | [文档](https://github.com/kahle23/pybaibao/blob/master/docs/office/pdf.md) |
| **数据** | `baibao.data` | 货币查询、元数据定义（Field/Style） | [文档](https://github.com/kahle23/pybaibao/blob/master/docs/data/README.md) |
| **数据库** | `baibao.db` | MySQL/PostgreSQL/SQLite 统一客户端、备份 | [文档](https://github.com/kahle23/pybaibao/blob/master/docs/db/README.md) |
| **对象存储** | `baibao.oss` | 本地目录/阿里云 OSS 统一管理（`oss`） | [文档](https://github.com/kahle23/pybaibao/blob/master/docs/oss/README.md) |
| **渲染** | `baibao.render` | HTML 报告片段、模板引擎（Jinja2）、HTML 转 xlsx | [文档](https://github.com/kahle23/pybaibao/blob/master/docs/render/README.md) |
| **消息** | `baibao.message` | 邮件发送（文本/HTML/附件） | [文档](https://github.com/kahle23/pybaibao/blob/master/docs/message/README.md) |
| **自动化测试** | `baibao.autotest` | Playwright E2E 测试基础设施（BasePage/真实输入/登录态缓存/DOM 探针） | [文档](https://github.com/kahle23/pybaibao/blob/master/docs/autotest/README.md) |
| **网站检测** | `baibao.net.web` | 网站「打开慢」检测：分阶段计时、吞吐与国内外对照 | [文档](https://github.com/kahle23/pybaibao/blob/master/docs/net/README.md) |
| **文字处理** | `baibao.text` | 源文件乱码检测与修复（`mojibake`） | [文档](https://github.com/kahle23/pybaibao/blob/master/docs/text/README.md) |
| **源码工具** | `baibao.code` | Java 源文件迁移：改 package + 同步 import（`move_java`） | [文档](https://github.com/kahle23/pybaibao/blob/master/docs/code/README.md) |
| **系统环境** | `baibao.system` | 环境变量永久写入（`python_path_setup`） | [文档](https://github.com/kahle23/pybaibao/blob/master/docs/system/README.md) |
| **命令行** | `baibao.cli` | 全部命令速查、通用约定与扩展指南 | [文档](https://github.com/kahle23/pybaibao/blob/master/docs/cli/README.md) |

<br />

## 开发指南

本地安装、开发依赖、代码质量检查、打包上传、文档怎么摆，见 [docs/dev.md](./docs/dev.md)。

<br />

## 许可证

GPL-3.0-or-later

<br />
