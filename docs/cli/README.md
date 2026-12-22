# baibao 命令行（python -m baibao）

所有命令通过 `python -m baibao <命令>` 调用，框架（命令注册、缩写、帮助）来自 `pykunlun.cli`，命令实现在 `baibao/cli/*_command.py`。

命令的详解跟随所属模块：`rdb` 写在 [db](../db/README.md)，`ocr` 写在 [ai/ocr](../ai/ocr.md)——命令是模块的入口之一，和 API 用法放在一起。本篇只管三件事：**全部命令的速查**、**命令行的通用约定**、**不属于任何业务模块的命令**（环境与包管理、知识库骨架、agent 会话取图、webhook 触发）。新增模块命令时，详解写进模块文档，速查表加一行即可。

## 命令速查

| 命令（缩写） | 功能 | 详解 |
|------|------|------|
| [`help`](#help) | 显示帮助信息 | 本篇 |
| [`pip_install`](#pip_install) | 安装 Python 包（自动切换镜像） | 本篇 |
| [`pip_upgrade`](#pip_upgrade) | 升级 Python 包 | 本篇 |
| [`py_clean`](#py_clean) | 清理构建缓存 | 本篇 |
| [`python_path_setup`](../system/README.md) | 把 Python 目录与 Scripts 加到 PATH | [system](../system/README.md) |
| [`kbase_init`](#kbase_init) | 生成知识库目录骨架 / 新增项目目录 | 本篇 |
| [`prototype_init`](../ai_agent/skill.md) | 按技能里的模板生成 HTML 原型壳 | [ai_agent.skill](../ai_agent/skill.md) |
| [`rdb`](../db/README.md)（`r`） | 数据库查询/执行/列出库 | [db](../db/README.md) |
| [`rdb_dump`](../db/dump.md) | 数据库备份转储 | [db/dump](../db/dump.md) |
| [`ocr`](../ai/ocr.md) | 识别图片文字 | [ai/ocr](../ai/ocr.md) |
| [`ocr_server`](../ai/ocr.md)（`ocs`） | 启动常驻内存 OCR HTTP 服务 | [ai/ocr](../ai/ocr.md) |
| [`oss`](../oss/README.md)（`o`） | 对象存储操作（上传/下载/列举/删除/复制） | [oss](../oss/README.md) |
| [`agent_image`](#agent_image) | 从 AI agent 会话库取最新粘贴图 | 本篇 |
| [`agent_memory`](../ai_agent/memory.md)（`am`） | AI 记忆操作（记/回忆/更新/遗忘） | [ai_agent.memory](../ai_agent/memory.md) |
| [`agent_prompt`](../ai_agent/prompt.md)（`ap`） | AI prompt 模板库 | [ai_agent.prompt](../ai_agent/prompt.md) |
| [`plan_task`](../task/README.md)（`pt`） | AI 计划任务（建任务/拆步骤/认领/续跑） | [task](../task/README.md) |
| [`mojibake`](../text/README.md) | 检测/修复源文件乱码 | [text](../text/README.md) |
| [`move_java`](../code/README.md) | 迁移 Java 源文件到新包 | [code](../code/README.md) |
| [`autotest`](../autotest/README.md)（`au`） | Web 自动化测试辅助（DOM 摘要探针） | [autotest](../autotest/README.md) |
| [`hookshot`](#hookshot) | Webhook 触发器管理（列出/触发/查状态） | 本篇 |
| [`web_check`](../net/README.md) | 网站「打开慢」检测 | [net](../net/README.md) |
| [`work_item`](../work/README.md)（`wi`） | 事项管理（待办头 + 阶段链 + 留痕） | [work](../work/README.md) |

## 通用约定

### 镜像源

`pip_install` 和 `pip_upgrade` 内置多个镜像源，自动尝试：清华大学镜像 → 阿里云镜像 → 官方 PyPI。某源失败自动切换到下一个，无需手动配置。手动安装命令也可末尾加 `-i https://pypi.tuna.tsinghua.edu.cn/simple/` 加速。

### stdout / stderr 分离约定

凡结果型命令（`ocr`、`rdb query`、`agent_image` 等）遵循同一约定：**结果走 stdout，日志走 stderr**。脚本化调用时加 `2>$null`（PowerShell）或 `2>/dev/null`（bash）丢弃日志即可拿干净输出；担心框架偶发把日志写到 stdout 时，用 `--delim` 包裹结果精准截取。

### 输出编码

结果里有当前控制台编码写不出的文字（如 Windows 控制台默认 GBK，结果含韩文）时，命令末尾加 `--output-charset utf-8`（baibao 命令行的全局开关）。

---

## help

### 用法

```bash
python -m baibao help [命令名]
```

### 示例

```bash
# 查看所有命令
python -m baibao help

# 查看特定命令的详细用法
python -m baibao help pip_install
```

---

## pip_install

安装 Python 包，内置清华、阿里云、官方 PyPI 多镜像自动 fallback：某源失败自动切下一个，无需手动配置。

### 用法

```bash
python -m baibao pip_install <包名> [包名2 ...]
```

### 示例

```bash
# 安装单个包
python -m baibao pip_install requests

# 安装多个包
python -m baibao pip_install numpy pandas matplotlib
```

---

## pip_upgrade

升级 Python 包，镜像源策略同 `pip_install`。

### 用法

```bash
python -m baibao pip_upgrade <包名> [包名2 ...]
```

### 示例

```bash
python -m baibao pip_upgrade requests
python -m baibao pip_upgrade numpy pandas
```

---

## py_clean

清理构建缓存目录。递归删除以下内容：`build/`、`dist/`、`*.egg-info`、`__pycache__/`。

### 用法

```bash
python -m baibao py_clean [目录路径]
```

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `目录路径` | 路径 | 否 | 当前目录 | 要清理的项目根目录 |

### 示例

```bash
python -m baibao py_clean            # 清理当前目录
python -m baibao py_clean /path/to/project
```

---

## kbase_init

通过「模板」定义知识库长什么样，用 `-t/--template` 指定模板（必填）。内置「公司」模板：公司资料、项目资产、运营支持、团队流程、知识沉淀、资源工具、归档等顶层职能域，预置「自研项目」「三方系统」两套可复制样板。

### 用法

```bash
python -m baibao kbase_init -t <模板> [目录]          # 生成完整骨架（默认当前目录）
python -m baibao kbase_init list                      # 列出所有可用模板
python -m baibao kbase_init new -t <模板> <类型> <标题> [目录]   # 新增一个项目目录
```

| 选项/参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `-t, --template` | 模板名 | 是 | — | 知识库模板，如「公司」 |
| `目录` | 路径 | 否 | 当前目录 | 知识库根目录 |
| `类型`（new 子命令） | 模板定义的项目类型 | 是 | — | 如「自研」「三方」 |
| `标题`（new 子命令） | str | 是 | — | 项目名 |

### 示例

```bash
# 生成完整骨架（必须指定模板，默认当前目录）
python -m baibao kbase_init -t 公司

# 列出所有可用模板
python -m baibao kbase_init list

# 新增自研项目（编号自动取下一个，如 01-xxx）
python -m baibao kbase_init new -t 公司 自研 我的系统

# 新增三方系统（指定目录 + 模板）
python -m baibao kbase_init new 三方 采购系统 /path/to/knowledge-base -t 公司
```

设计原则：顶层按稳定的职能域划分，文件用命名规范承载维度（日期/项目/类型/标题/版本），不靠多层文件夹表达维度；样板项目（以"模板"开头）固定使用 99 编号。

### 扩展：新增知识库模板

模板是 `KbaseTemplate` 的实例，注册后立即可用，命令侧无需改动：

```python
from baibao.cli.kbase_command import KbaseTemplate, register_template

register_template(KbaseTemplate(
    name="个人",                  # 用作 -t 参数
    description="个人知识库",
    top_levels={"00-首页": "...", "01-笔记": "..."},
    second_levels={"00-首页": [], "01-笔记": ["技术", "生活"]},
    project_templates={"个人项目": {"00-概览": [], "01-笔记": []}},
    seed_projects=[("个人项目", "模板个人项目")],
))
```

注册后即可 `python -m baibao kbase_init -t 个人`。同分类多版本只需注册多个不同 `name`（如「公司」「公司v2」）。

---

## agent_image

从 AI agent（如 opencode）的会话库取"最新一张粘贴图"。很多 AI agent 把用户粘贴的图片以 base64 内联存入会话存储（文件名常被丢弃），模型不支持视觉输入时无法直接看到。本命令按 `--agent` 选择适配器，取最新一条图片记录，base64 解码写成临时图片文件，向 stdout 输出其绝对路径，供下游（OCR、文档生成等）继续处理。

### 用法

```bash
python -m baibao agent_image [选项]
```

### 选项

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `--agent NAME` | 枚举 | 否 | `opencode` | 来源 agent（当前支持 `opencode`） |
| `--max-age N` | int | 否 | `120` | 只取该秒数内的图片；`0` 不限时效，取库里最新 |
| `--db PATH` | 路径 | 否 | 按 `--agent` 推断 | 会话库路径 |
| `--out-dir PATH` | 路径 | 否 | 系统临时目录 | 解码后临时图存放目录 |
| `--list` | 开关 | 否 | 关 | 仅列出最近 5 条图片记录元信息，不解码 |
| `--delim STR` | str | 否 | — | 结果分隔符：设则在 stdout 结果前后各占一行包裹，便于精准截取 |

### 示例

```bash
# 默认 agent=opencode，取最新图（≤120s）
python -m baibao agent_image

# 不限时效，取库里最新一张
python -m baibao agent_image --max-age 0

# 仅列候选（调试）
python -m baibao agent_image --list

# 用分隔符包裹结果，便于在夹杂日志时精准截取
python -m baibao agent_image --delim __IMG__ 2>$null
```

### 输出

- 结果路径走 **stdout**，诊断日志走 **stderr**；`--delim` 可包裹结果便于精准截取。
- 以只读方式（SQLite URI `mode=ro`）打开会话库，绝不锁住正在写入的 agent 进程。
- 失败时 stdout 输出 `(未找到图片：…)` 标记，去掉 `2>$null` 可看 stderr 详细报错。

### 扩展：新增 agent 适配器

实现一个 `AgentImageAdapter` 子类（覆盖 `name`/`default_db_path`/`fetch_latest_sql`/`list_sql`/`parse_row` 等），注册到 `_AGENTS` 字典即可，命令侧无需改动。

---

## hookshot

Webhook 触发器管理（"钩爪枪，一发即中"）：把任意系统的一条触发链接（webhook / 触发器 URL / 一键触发接口）登记到 `.baibao/hookshot.config`，即可列出、触发、查询——等价于点网页上的触发按钮，不操作浏览器。**通用工具，不绑定具体系统**：成败只按 HTTP 状态码判定（2xx/3xx 成功），响应体原样输出不解析（Jpom 状态码映射等系统知识由调用方/AI 技能适配文档解读）。

```bash
# 列出已配置触发器（含备注，疑似凭证打码）
python -m baibao hookshot list

# 触发（--dry-run 仅打码预览不发请求；条目 env=prod 必须加 --yes）
python -m baibao hookshot fire <别名> [--dry-run] [--yes]

# 只读请求条目的 status_url，输出原始响应
python -m baibao hookshot status <别名>
```

配置文件 `.baibao/hookshot.config`（JSON、UTF-8 无 BOM；当前目录 `.baibao/` 优先，其次 `~/.baibao/`，与 rdb.config 同语义）：顶层 key=触发器别名（建议 `项目名-环境`），条目字段 `system`（标签：jpom/jenkins/generic，命令不因它改变行为）、`trigger_url`（必填，后台原样整条复制）、`status_url`、`method`（默认 POST）、`headers`（字典）、`env`（"prod" 触发需 --yes）、`note`（备注）。含 token 不入 git；追加条目只加 key、严禁整文件覆盖。AI 技能侧（hookshot 技能，agent-skills 仓库）有各系统适配文档与配置模板。

安全：触发 URL 即凭证——输出对疑似凭证自动打码（query 中键名含 token/secret/key/sign 的参数值、≥16 位十六进制的路径段、Authorization 头值）。退出码遵循框架约定：失败（配置缺失/别名未匹配/prod 未确认/请求失败）exit 1，成功 exit 0。

---

## 架构说明

该模块采用命令模式设计：

- `Command` 基类（来自 `pykunlun.cli`）：定义命令接口（`name`、`abbr`、`description`、`usage`、`execute`）。
- `CommandManager`：管理命令注册和执行，支持命令缩写、帮助命令、线程安全。
- 具体命令类：在 `baibao/cli/*_command.py` 中实现，于 `cli/__init__.py` 中 `command_manager.register(...)` 注册。

### 扩展自定义命令

要添加自定义命令，只需：

1. 创建继承 `Command` 的类，实现 `name` / `description` / `usage` / `execute`。
2. 在 `cli/__init__.py` 中注册命令。
3. 命令详解写进所属模块的文档（没有所属模块的写进本篇），并在[命令速查](#命令速查)表加一行。

```python
from pykunlun.cli import Command

class MyCommand(Command):
    @property
    def name(self) -> str:
        return "my_command"

    @property
    def description(self) -> str:
        return "我的自定义命令"

    @property
    def usage(self) -> str:
        return "python -m baibao my_command [args]"

    def execute(self, ctx):
        # 实现命令逻辑
        pass
```

### 命名约定

- 命令名说清**操作对象和动作**，用下划线连接：`pip_install`、`rdb_dump`、`web_check`（检测网站）。
- **新命令默认不加缩写**（`abbr` 保持基类默认的 `None`）。缩写只省打字，而这些命令更多是被 AI 技能和脚本调用，全名才看得出干什么；两三个字母的空间小，容易撞名，也容易和系统命令混淆。命令速查里带缩写的几个是历史遗留，继续可用。
