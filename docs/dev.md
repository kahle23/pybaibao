# baibao 开发指南

> 面向要改这个库本身的人：本地安装、开发依赖、代码质量检查、打包上传、文档怎么摆。使用指南见 [README](./README.md)。

## 本地安装

```bash
# 开发模式（修改源码立刻生效，无需重新安装）
python -m pip install -e . -i https://pypi.tuna.tsinghua.edu.cn/simple/

# 基础安装
python -m pip install . -i https://pypi.tuna.tsinghua.edu.cn/simple/

# 升级已安装的 baibao
python -m pip install --upgrade baibao -i https://pypi.tuna.tsinghua.edu.cn/simple/
```

<br />

## 开发依赖

```bash
# 安装开发依赖（代码检查、测试等）
python -m pip install ".[dev]"

# 安装全部依赖（含可选能力）
python -m pip install ".[all]"
```

<br />

## 代码质量

```bash
# 代码风格检查
python -m ruff check src/ tests/

# 类型检查
python -m mypy src/ tests/

# 类型检查（Pyright strict，配置在 pyrightconfig.json；
# 全局安装：npm install -g pyright，国内镜像加 --registry=https://registry.npmmirror.com）
pyright src/ tests/

# 运行测试
python -m pytest tests/
```

<br />

## 打包上传

```bash
# 清理 __pycache__ 缓存
python -m baibao py_clean .

# 构建源码包和 wheel 包
python -m build

# 构建结果
ls dist/

# 检查元数据
python -m twine check dist/*

# 上传到正式 PyPI
python -m twine upload dist/*
```

<br />

## 文档怎么摆

docs 目录的结构对齐 `src/baibao` 的包结构，代码加到哪，文档就放到哪：

- **一个顶层包一个目录，目录里一篇 `README.md`**：`docs/db/README.md` 讲 `baibao.db`。包内某个子域内容多时，在包目录里拆成单独的 `.md`（如 `db/dump.md`、`ai/ocr.md`），README.md 做导览。
- **命令详解跟着模块走**：`python -m baibao` 的命令属于哪个模块，用法就写进该模块的文档（`rdb` 在 db 篇、`ocr` 在 ai/ocr 篇）。[cli/README.md](./cli/README.md) 只留全命令速查、通用约定和扩展指南。
- **新增一个模块**要动的地方：

| 位置 | 做什么 |
|------|--------|
| `docs/<包名>/README.md` | 新写本篇：模块概述 → 快速上手 → 分节详解 → 已知坑 → 完整示例 |
| `docs/README.md` | 文档清单加一行 |
| `docs/cli/README.md` | 有新命令时，命令速查表加一行，详解写进模块文档 |
| `README.md`（根） | 模块概览表可选加一行 |

- **措辞**：文档用词按 plain-writing-standard 技能的规矩来——说读者拿到什么，不写空话，同一个东西一个叫法。

<br />
