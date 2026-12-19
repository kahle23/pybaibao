# cli — 命令行工具

> 基于 `python -m baibao <命令>` 调用的全部命令行工具。核心依赖很轻，重依赖（OCR 引擎、bottle 等）按需安装，详见 [可选能力与依赖](./README.md#可选能力与依赖)。

## 命令清单

| 命令（缩写） | 功能 | 用法一行 |
|------|------|------|
| [`help`](#help) | 显示帮助信息 | `python -m baibao help [命令名]` |
| [`pip_install`](#pip_install) | 安装 Python 包（自动切换镜像） | `python -m baibao pip_install <包名> [包名2 ...]` |
| [`pip_upgrade`](#pip_upgrade) | 升级 Python 包 | `python -m baibao pip_upgrade <包名> [包名2 ...]` |
| [`py_clean`](#py_clean) | 清理构建缓存 | `python -m baibao py_clean [目录路径]` |
| [`python_path_setup`](#python_path_setup) | 把 Python 目录与 Scripts 加到 PATH | `python -m baibao python_path_setup [--force]` |
| [`kbase_init`](#kbase_init) | 生成知识库目录骨架 / 新增项目目录 | `python -m baibao kbase_init -t <模板> [目录]` |
| [`prototype_init`](#prototype_init) | 按技能里的模板生成 HTML 原型壳（CSS / JS 内联 + 壳结构） | `python -m baibao prototype_init --base-dir <技能根目录> --tpl <模板名> --title <功能名> --out <输出.html>` |
| [`rdb`](#rdb)（`r`） | 数据库查询/执行/列出库 | `python -m baibao rdb <list\|query\|execute> [选项]` |
| [`rdb_dump`](#rdb_dump) | 数据库备份转储 | `python -m baibao rdb_dump [选项]` |
| [`ocr`](#ocr) | 识别图片文字 | `python -m baibao ocr <图片路径> [选项]` |
| [`ocr_server`](#ocr_server)（`ocs`） | 启动常驻内存 OCR HTTP 服务 | `python -m baibao ocr_server [选项]` |
| [`agent_image`](#agent_image) | 从 AI agent 会话库取最新粘贴图 | `python -m baibao agent_image [选项]` |
| [`agent_memory`](#agent_memory)（`am`） | AI 记忆操作（记/回忆/更新/遗忘） | `python -m baibao am <子命令> [选项]` |
| [`agent_prompt`](#agent_prompt)（`ap`） | AI prompt 模板库 | `python -m baibao ap <子命令> [选项]` |
| [`plan_task`](#plan_task)（`pt`） | AI 计划任务（建任务/拆步骤/认领/续跑） | `python -m baibao pt <子命令> [选项]` |
| [`mojibake`](#mojibake) | 检测/修复源文件乱码 | `python -m baibao mojibake [路径] [选项]` |
| [`move_java`](#move_java) | 迁移 Java 源文件到新包 | `python -m baibao move_java <src> <dest> [选项]` |
| [`autotest`](#autotest)（`au`） | Web 自动化测试辅助（DOM 摘要探针） | `python -m baibao autotest probe <路由> [选项]` |
| [`hookshot`](#hookshot) | Webhook 触发器管理（列出/触发/查状态） | `python -m baibao hookshot <list\|fire\|status> [选项]` |
| [`web_check`](#web_check) | 网站「打开慢」检测 | `python -m baibao web_check <url> [选项]` |

> `agent_memory` / `agent_prompt` / `plan_task` 子命令丰富、概念独立，本篇只给命令行调用差异，完整语义见各自的命令篇：[agent_memory.md](./ai/agent_memory.md)、[agent_prompt.md](./ai/agent_prompt.md)、[plan_task.md](./ai/plan_task.md)。`rdb` 的 SQL API 语义见 [db.md](./data/db.md)，`ocr` 的引擎参数语义见 [ai.md](./ai/ai.md)。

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

## python_path_setup

将 Python 安装目录与 Scripts 目录加入 PATH 环境变量。创建 `PYTHON_HOME` 与 `PYTHON_SCRIPT_HOME` 环境变量后引用加入 PATH，跨平台（Windows 用 set，类 Unix 用 export 提示）。

### 用法

```bash
python -m baibao python_path_setup [--force]
```

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `--force` | 开关 | 否 | 关 | 已存在但值不同时直接覆盖，不再交互确认 |

### 输出

- 检查与设置过程走日志输出；完成后提示重启终端或执行给出的 `set`/`export` 命令使变量生效。
- Scripts 目录不存在时会交互询问是否创建。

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

## prototype_init

按技能 `ui-prototype-doc-workflow` 里的模板生成 HTML 原型壳：一条命令产出单文件自包含的 HTML，模板清单列的 CSS 与 JS 原样内联，壳结构已渲染好，保真度声明的占位已就位，AI 只需在壳上写业务内容。一种壳一个模板目录，技能里加目录就多一种壳，不用改 baibao；只差几行的变体（如科技风版）也是一个目录，骨架可以继承另一个目录的。这类"技能配套"能力的共同约定、模板目录的约定见 [skill.md](./ai/skill.md)。

### 用法

```bash
# 列出技能里可用的模板
python -m baibao prototype_init --base-dir <技能根目录>

# 按模板生成
python -m baibao prototype_init --base-dir <技能根目录> --tpl <模板名> --title <功能名> --out <输出.html> [选项]
```

| 选项/参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `--base-dir` | 路径 | 是 | — | 技能 ui-prototype-doc-workflow 的根目录，其下须有 `references/assets/templates/`；`~` 会展开 |
| `--tpl` | str | 生成时是 | — | 模板名，即技能 `references/assets/templates/` 下的目录名（如 `crud`、`multiview`、`spa`、`mobile`、`dashboard`、`screen`；科技风版 `crud-tech`、`multiview-tech` 也是目录）。不传则列出可用模板后退出 |
| `--title` | str | 生成时是 | — | 功能名，写进 `<title>` 与面包屑 |
| `--out` | 路径 | 生成时是 | — | 输出的 HTML 文件；父目录不存在时一并创建 |
| `--ver` | str | 否 | 不带 | 原型版本号，如 `V1.9.0` |
| `--requirement-id` | str | 否 | 不带 | 需求号 |
| `--pages` | int | 否 | `4` | 页数，含义由模板清单决定（多视图壳及其科技风版、SPA 壳、看板壳都是视图数，手机壳是角色一的屏数）；模板没有页数概念（如单页壳、数据大屏壳）时不能传 |
| `--force` | 开关 | 否 | 关 | 目标文件已存在时覆盖 |

### 示例

```bash
# 列出技能里有哪些模板
python -m baibao prototype_init --base-dir ~/.zcode/skills/ui-prototype-doc-workflow

# 多视图壳：一个需求演示多个页面
python -m baibao prototype_init --base-dir ~/.zcode/skills/ui-prototype-doc-workflow \
    --tpl multiview --title "库存查询" --ver V1.9.0 --requirement-id 1234 --pages 4 \
    --out "库存查询.asset/库存查询-交互原型.html"

# 单页列表壳的科技风版：骨架同 crud，多内联一份科技风皮肤，声明里多一行视觉风格
python -m baibao prototype_init --base-dir ~/.zcode/skills/ui-prototype-doc-workflow \
    --tpl crud-tech --title "出入库明细" --out "出入库明细-交互原型.html"

# SPA 后台控制台壳，6 个视图页
python -m baibao prototype_init --base-dir ~/.zcode/skills/ui-prototype-doc-workflow \
    --tpl spa --title "库存管理" --pages 6 --out "库存管理-交互原型.html"

# 看板壳（科技风皮肤自带），3 个视图页
python -m baibao prototype_init --base-dir ~/.zcode/skills/ui-prototype-doc-workflow \
    --tpl dashboard --title "工厂库存看板" --pages 3 --out "工厂库存看板-交互原型.html"

# 数据大屏壳（没有页数；图表靠外链的 ECharts，要联网）
python -m baibao prototype_init --base-dir ~/.zcode/skills/ui-prototype-doc-workflow \
    --tpl screen --title "全球布局数据大屏" --out "全球布局数据大屏-原型.html"

# 手机壳小程序
python -m baibao prototype_init --base-dir ~/.zcode/skills/ui-prototype-doc-workflow \
    --tpl mobile --title "费用报销" --pages 4 --out "费用报销-小程序原型.html"
```

### 结果与副作用

- 成功：写出 `--out` 指定的文件（UTF-8、LF 行尾），退出码 0。
- 只列模板（没传 `--tpl`）：不写文件，退出码 0。
- 失败：不写文件，退出码 1；参数缺失或取值非法时退出码 2。
- 结果信息与报错都以日志形式打到 stderr，stdout 没有输出。成功时打印文件路径与大小、实际内联的资产清单、待填处数。
- 产物里所有待填位置都带 `TODO(AI 填充)` 标记，交付前全文检索清零。

### 已知坑

| 现象 | 根因 | 解法 |
|------|------|------|
| 加了 `--version V1.9.0` 后只打印一行 `baibao 0.0.11` 就退出，没有生成文件 | `--version` / `-v` 是 CLI 框架查询 baibao 自身版本号的全局标记，优先于一切命令 | 原型版本用 `--ver` |
| 报 `目标文件已存在，没有覆盖` | 目标路径上已有文件，默认不覆盖，防止把评审多轮的原型冲成空壳 | 换一个输出路径；确认要重建成空壳才加 `--force` |
| 报 `技能目录下没有模板目录` | `--base-dir` 指的目录下没有 `references/assets/templates/`：目录传错了，或这台机器的技能版本太旧 | `--base-dir` 传技能根目录（AI 加载技能时拿到的那个路径）；技能太旧就升级技能，或按技能文档里的手工流程起壳 |
| 报 `技能里没有模板「x」。可用模板：…` | `--tpl` 写错了，或这台机器的技能里还没有这个模板 | 照报错里列出的名字改；不传 `--tpl` 也能列出可用模板 |
| 报 `模板 x 不按页数生成，不能传 --pages` | 模板清单没有声明页数 | 去掉该选项 |
| 报 `… class 既不在模板内联的 CSS 里，也不是内联 JS 用到的挂钩类`，或 `… 调用了内联 JS 里没有声明的函数` | 技能里的模板骨架与清单列的资产对不上 | 改技能里的模板或资产（写法见技能的 04-html-assets.md 第三节）；暂时改不了就按手工流程起壳 |
| 报 `… style 块里有没闭合的 CSS 注释`，或 `… style 块 / script 块的起止标签变了` | 技能里的模板或资产有笔误：业务补充样式区的注释没用 `*/` 收尾，或注释里带了 `</style>`、`</script>` 字样。不拦的话生成的壳打开不报错，但 AI 往后写的业务样式全不生效 | 改技能里的模板或资产；暂时改不了就按手工流程起壳 |
| 报 `… 继承或包含的模板不存在`，或 `… 第 N 行模板语法错误` | 技能里的模板骨架用 `extends` / `include` 指向的文件读不到（路径要相对技能的 `references/assets/` 写，且不能指到目录外），或骨架里有 Jinja2 语法错误；报错里带文件路径和行号 | 改技能里的模板；暂时改不了就按手工流程起壳 |
| 报 `模板引擎 jinja2 不可用` | 壳骨架用 Jinja2 渲染，baibao 没把它列为必装依赖，首次使用时自动安装，机器离线就会失败 | 联网后重试，或手动 `pip install jinja2` |
| 列出的模板名、报错里的中文是乱码 | 运行环境没按 UTF-8 输出（Windows 控制台默认 GBK），而结果和报错都走 stderr | 命令末尾加 `--output-charset utf-8`（baibao 命令行的全局开关） |

---

## rdb

数据库操作命令，基于 `baibao.db.rdb` 的 `rdb_mgr`。子命令：`list`（列出已注册库，有别名的一并显示）、`query`（查询）、`execute`（写操作）、`alias`（管理实例别名，写入配置文件）。SQL API 语义、配置文件、连接池/单连接模式见 [db.md](./data/db.md)。

### 用法

```bash
python -m baibao rdb <子命令> [选项]
```

| 子命令 | 功能 |
|------|------|
| `list` | 列出已注册的数据库名称（有别名的一并显示） |
| `query` | 执行 SQL 查询并显示结果 |
| `execute` | 执行 SQL 语句（INSERT/UPDATE/DELETE/DDL） |
| `alias` | 管理实例别名（`add` / `remove`，写入配置文件） |

### query 选项

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `--sql SQL` | str | 与 `--sql-file` 二选一 | — | 内联 SQL；含双引号时易被 shell argv 剥离，改用 `--sql-file` |
| `--sql-file PATH` | 路径 | 与 `--sql` 二选一 | — | 从 UTF-8 文件读 SQL；传 `-` 读 stdin，适合含引号/特殊字符/超长 SQL |
| `--db NAME` | str | 否 | `default` | 数据库实例名或别名 |
| `--format FMT` | 枚举 | 否 | `jsonl` | 输出格式：`json` / `jsonl` / `csv` / `table` |

### execute 选项

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `--sql SQL` | str | 与 `--sql-file` 二选一 | — | 内联 SQL |
| `--sql-file PATH` | 路径 | 与 `--sql` 二选一 | — | 从文件/stdin 读 SQL |
| `--db NAME` | str | 否 | `default` | 数据库实例名或别名 |

### alias 子命令

管理实例别名：把别名写进 `.baibao/rdb.config` 中目标实例的 `aliases` 字段，避免直接手工编辑含密码的配置文件。

```bash
python -m baibao rdb alias add <实例名> <别名> [<别名>...]
python -m baibao rdb alias remove <实例名> <别名> [<别名>...]
```

- 配置文件先找当前目录的 `.baibao/rdb.config`，再找用户主目录下的，与配置加载顺序一致；改先找到的那个。
- 只改目标实例的 `aliases` 字段，文件其余内容（其他实例、缩进、行尾）保持不变。
- 别名与已有实例名相同、已被其他实例占用、或实例不存在时，命令报错并且不改文件；别名已在本实例的别名里时提示跳过，不算失败。
- 输出只打印做了什么（如 `已给实例 prod 添加别名: 生产环境、线上库`），不会打印文件内容（内含密码）。
- `remove` 删空后保留空数组 `"aliases": []`。

示例：

```bash
# 给实例 prod 添加别名
python -m baibao rdb alias add prod 生产环境 线上库

# 移除实例 prod 的别名
python -m baibao rdb alias remove prod 线上库

# 之后 query / execute 的 --db 直接写别名
python -m baibao rdb query --sql "SELECT 1" --db 生产环境
```

### 示例

```bash
# 列出已注册数据库（有别名的一并显示）
python -m baibao rdb list
# 已注册的数据库:
#   - dev    别名: 开发环境、开发库
#   - prod

# 内联 SQL 查询（默认 jsonl 输出）
python -m baibao rdb query --sql "SELECT id, name FROM users LIMIT 5"

# 含双引号/特殊字符的 SQL 走文件
python -m baibao rdb query --sql-file query.sql --db mydb --format table

# 从 stdin 读 SQL
echo "SELECT 1" | python -m baibao rdb query --sql-file -

# 写操作
python -m baibao rdb execute --sql "UPDATE users SET active=1 WHERE id=10"
```

### 输出

- 查询结果走 **stdout**，日志走 **stderr**；`--format jsonl` 每行一个 JSON 对象，`table` 带对齐表头与"共 N 条记录"。
- `execute` 成功时日志输出受影响行数；失败返回非零退出码。

---

## rdb_dump

数据库备份（转储）。通过适配器工厂按数据库类型执行备份，支持 MySQL/PostgreSQL/SQLite（实际可用类型取决于已注册的备份适配器）。

### 用法

```bash
python -m baibao rdb_dump [选项]
```

### 选项

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `-c, --config NAME` | str | 否 | `default` | 数据库配置名 |
| `-f, --config-file PATH` | 路径 | 否 | `./db.config` | 数据库配置文件路径 |
| `-o, --output DIR` | 路径 | 否 | `./backups` | 备份输出目录 |
| `--tables TABLES` | str | 否 | — | 只备份指定的表，逗号分隔 |
| `--schema-only` | 开关 | 否 | 关 | 只备份结构，不备份数据 |
| `--no-compress` | 开关 | 否 | 关 | 不压缩备份文件（默认压缩为 `.sql.gz`） |
| `--verbose` | 开关 | 否 | 关 | 显示详细输出 |

### 示例

```bash
# 默认配置 default + ./db.config，输出到 ./backups
python -m baibao rdb_dump

# 指定配置名 + 输出目录
python -m baibao rdb_dump -c prod -o /backup/db

# 只备份指定表，不压缩
python -m baibao rdb_dump --tables users,orders --no-compress

# 只备份结构
python -m baibao rdb_dump --schema-only
```

### 输出

- 备份成功日志输出 `[OK] ...`，失败输出 `[FAIL] ...`；备份文件名按 `db_type-database-时间戳.sql[.gz]` 命名。

---

## ocr

识别图片中的文字，结果输出到 stdout。默认 EasyOCR，可切 PaddleOCR（按已装版本自动选 V2/V3）。引擎参数差异、版本兼容与已知坑见 [ai.md](./ai/ai.md)。

### 用法

```bash
python -m baibao ocr <图片路径> [选项]
```

### 选项

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `<图片路径>` | 路径 | 是 | — | 待识别图片 |
| `-e, --engine` | 枚举 | 否 | `easy` | 引擎：`easy` / `paddle`（按已装版本自动选 V2/V3）/ `paddle2` / `paddle3` |
| `--lang CODE` | str | 否 | `ch` | 识别语言：`ch`（中英）/ `en` / `japan` / `ko` / `ch_tra` |
| `--gpu` | 开关 | 否 | 关 | 启用 GPU（easyocr 需 CUDA 版 torch；paddle 需 `paddlepaddle-gpu`） |
| `--cpu-threads N` | int | 否 | — | CPU 推理线程数（仅 paddle 生效）。建议取核数一半以上 |
| `-d, --details` | 开关 | 否 | 关 | 输出 JSON 数组，每项一行紧凑输出：`text` / `confidence`(0~1) / `bbox` |
| `--delim STR` | str | 否 | — | 结果分隔符：设则在结果前后各占一行包裹，便于精准截取 |
| `--draw PATH` | 路径 | 否 | — | 将识别框绘制到图片并保存到 PATH |

### 示例

```bash
# 默认 easy 引擎
python -m baibao ocr image.png

# PaddleOCR（中文精度更高，自动按已装版本选 V2/V3）
python -m baibao ocr image.png --engine paddle

# 指定语言 + 多线程 CPU
python -m baibao ocr image.png --engine paddle --lang en --cpu-threads 8

# 启用 GPU
python -m baibao ocr image.png --engine paddle --gpu

# 强制指定版本
python -m baibao ocr image.png --engine paddle3   # 3.x API

# 输出含坐标与置信度的 JSON 详情
python -m baibao ocr image.png --engine paddle --details

# 用分隔符包裹结果（防日志混入 stdout，配合 2>$null 最稳）
python -m baibao ocr image.png --engine paddle --delim __OCR__ 2>$null

# 把识别框画到图上另存
python -m baibao ocr image.png --engine paddle --draw out.png
```

### 输出

- 识别文字走 **stdout**，日志/下载进度走 **stderr**，两路分离；Windows 下 stdout 已强制 UTF-8。
- 想要干净输出（只留文字），命令末尾加 `2>$null` 丢弃 stderr；担心 OCR 框架偶发把日志写到 stdout 时，加 `--delim <STR>` 包裹结果，取两个分隔符行之间的内容。
- 失败时 stdout 输出 `(OCR 失败：…)` 标记；首次运行会自动下载引擎依赖与模型（一次性）。
- PaddleOCR 在 Python 3.13 / Windows 上的版本兼容与已知坑见 [AI 模块文档](./ai/ai.md#paddleocr-版本与已知坑重要)。

---

## ocr_server — OCR HTTP 服务

启动常驻内存的 OCR HTTP 服务：模型在启动时按 `--engines` 预加载一次并驻留内存，避免每次 OCR 都重新加载模型。请求时通过 `engine` 参数选择已加载的引擎。引擎参数语义见 [ai.md](./ai/ai.md)。

### 用法

```bash
python -m baibao ocr_server [选项]    # Ctrl+C 退出
```

### 选项

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `--host HOST` | str | 否 | `127.0.0.1` | 监听地址 |
| `-p, --port PORT` | int | 否 | `8000` | 监听端口；传 `0` 由系统分配空闲端口 |
| `--engines LIST` | str | 否 | `easy` | 预加载引擎，逗号分隔（`easy` / `paddle` / `paddle2` / `paddle3`） |
| `--lang CODE` | str | 否 | `ch` | 识别语言，作用于所有预加载引擎 |
| `--gpu` | 开关 | 否 | 关 | 启用 GPU |
| `--cpu-threads N` | int | 否 | — | CPU 推理线程数（仅 paddle 引擎生效） |
| `--no-angle-cls` | 开关 | 否 | 关 | 关闭角度/方向分类（更快，但倾斜文本识别变差） |
| `--default-engine NAME` | str | 否 | `--engines` 第一个 | 请求未指定 engine 时使用的默认引擎 |
| `--max-image-mb N` | int | 否 | `16` | 单次请求图片大小上限（MB） |

### 示例

```bash
# 默认加载 easy
python -m baibao ocr_server

# 同时加载两个引擎
python -m baibao ocr_server --engines easy,paddle3

# PaddleOCR + 英文 + GPU + 自定义端口
python -m baibao ocr_server --engines paddle --lang en --gpu --port 9000
```

### 输出

服务启动后阻塞运行直到 Ctrl+C。调用方式（服务启动后）：

```bash
# 1) multipart 上传文件（最常用）
curl -F "image=@shot.png" -F "engine=paddle" http://127.0.0.1:8000/ocr

# 2) JSON base64（适合跨机器调用）
curl -H "Content-Type: application/json" \
     -d "{\"image_base64\":\"$(base64 -w0 shot.png)\",\"details\":true}" \
     http://127.0.0.1:8000/ocr

# 3) JSON 本地路径（仅适合服务所在机器，省去上传开销）
curl -H "Content-Type: application/json" \
     -d "{\"image_path\":\"C:/shots/shot.png\"}" http://127.0.0.1:8000/ocr
```

- 首次启动若未装 `bottle` 会自动安装（与 OCR 引擎的自动安装策略一致）。
- 未在启动时加载的引擎会被拒绝，从而尊重"哪些模型加载、哪些不加载"的配置意图。

---

## agent_image

从 AI agent（如 opencode）的会话库取"最新一张粘贴图"。很多 AI agent 把用户粘贴的图片以 base64 内联存入会话存储（文件名常被丢弃），模型不支持视觉输入时无法直接看到。本命令按 `--agent` 选择适配器，取最新一条图片记录，base64 解码落地为临时图片文件，向 stdout 输出其绝对路径，供下游（OCR、文档生成等）继续处理。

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

## agent_memory

AI 记忆操作，子命令丰富、有独立的鉴权/去重概念。本篇只给入口，完整语义、子命令详解、配置与已知坑见 [agent_memory.md](./ai/agent_memory.md)。

### 子命令一览

| 子命令 | 功能 |
|------|------|
| `init` | 幂等建表 + 自检计数 |
| `remember` | 记一条事实（INSERT，含 scope+title 去重提示） |
| `recall` | 模糊检索（多关键词多字段加权，命中自动累加计数） |
| `update` | 按 id 部分更新 |
| `forget` | 按 id 软删除 |
| `get` | 按 id 取单条 |
| `list` | 浏览（按 scope/category 过滤，不计命中次数） |
| `count` | 统计条数 |

```bash
python -m baibao am init
python -m baibao am remember --scope myproj --category quirk --title "X 坑" --content "..."
python -m baibao am recall 登录 超时
```

> 完整选项、身份与角色（`--owner`/`--shared`）、去重维度（`--dedup`）见 [agent_memory.md](./ai/agent_memory.md)。

---

## agent_prompt

AI prompt 模板库（存/搜/取/渲染给 AI 的任务 prompt 模板）。完整子命令、块标记语法、鉴权模型见 [agent_prompt.md](./ai/agent_prompt.md)。

### 子命令一览

| 子命令 | 功能 |
|------|------|
| `init` | 初始化模板库 |
| `save` | 保存模板 |
| `list` | 列出模板 |
| `search` | 搜索模板 |
| `get` | 取模板全文 |
| `render` | 渲染模板（变量替换 + 块裁剪） |
| `update` | 更新模板 |
| `forget` | 删除模板 |
| `export` / `import` | 导出/导入 |
| `tags` / `stats` | 标签统计 |

```bash
python -m baibao ap init
python -m baibao ap save --name code-review --content-file prompt.txt
python -m baibao ap render code-review --set lang=python
```

> 完整选项与块标记语法 `<!-- @block:x | default:on/off -->` 见 [agent_prompt.md](./ai/agent_prompt.md)。

---

## plan_task

AI 计划任务（建任务/拆步骤/认领/收口/断点续跑）。完整子命令、状态机、重试预算、心跳僵尸检测见 [plan_task.md](./ai/plan_task.md)。

### 子命令一览

| 子命令 | 功能 |
|------|------|
| `init` | 初始化任务库 |
| `create` | 创建任务 |
| `plan` | 规划步骤 |
| `step add` | 添加步骤 |
| `claim` / `finish` / `fail` | 认领/完成/失败步骤 |
| `heartbeat` | 续命心跳 |
| `status` / `list` | 查看状态/列表 |
| `pause` / `resume` / `cancel` | 暂停/恢复/取消 |
| `retry` / `skip` / `sweep` | 重试/跳过/清扫僵尸 |
| `artifact add` / `artifact list` | 产物登记 |
| `event list` | 事件流水 |
| `template save` / `template list` | 任务蓝图模板 |

```bash
python -m baibao pt init
python -m baibao pt create --title "重构 OCR 模块" --description "..."
python -m baibao pt status <task_id>
```

> 完整选项、续跑上下文包、产物登记见 [plan_task.md](./ai/plan_task.md)。

---

## mojibake

检测/修复源文件中的乱码（UTF-8 字节被当作 GBK/CP936 解读后又存成 UTF-8 型，中文项目常见，如"鎸囧畾闆嗙兢鍚嶇О"）。通过往返还原法修复：把乱码文本按 GB18030 编码取字节，再按 UTF-8 解码。用 GB18030 而非 GBK 是因为 GBK 无法编码 PUA 区字符。

### 用法

```bash
python -m baibao mojibake [路径] [选项]    # 默认路径为当前目录
```

### 选项

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `路径` | 路径 | 否 | `.` | 要扫描的目录或文件 |
| `-f, --fix` | 开关 | 否 | 关 | 修复模式（就地修改原文件）；默认只检测 |
| `--clean-fffd MODE` | 枚举 | 否 | — | 清理 U+FFFD 残留：`conservative`（仅删孤立 U+FFFD）/ `aggressive`（U+FFFD+'?' 替换为 '：'，约 80% 准确） |
| `--dry-run` | 开关 | 否 | 关 | 预览模式（只打印将发生的改动，不写盘）；常与 `--fix` 搭配 |
| `-s, --suffix EXT` | str | 否 | `.java` | 扫描的文件后缀；可多次指定扫描多种类型 |

### 示例

```bash
# 检测当前目录下所有 .java
python -m baibao mojibake

# 检测指定目录
python -m baibao mojibake src/

# 检测单个文件
python -m baibao mojibake File.java

# 修复 src/ 下所有文件
python -m baibao mojibake --fix src/

# 修复 + 清理残留
python -m baibao mojibake --fix --clean-fffd aggressive src/

# 预览将要修复的内容（不写盘）
python -m baibao mojibake --fix --dry-run src/

# 扫描其他后缀（可多次 -s）
python -m baibao mojibake data/ -s .txt -s .md
```

### 输出

- 检测结果走 **stdout**（便于管道），日志走 **stderr**。
- 单文件无乱码输出 `[OK] <path>`；检测到输出 `[WARN]` 加行号与片段；修复输出 `[FIX]`/`[DRY-RUN-FIX]` 加 run 数。

---

## move_java

迁移 Java 源文件到新包（自动改 package + 同步引用方的 import）。支持包重构、main↔test 跨源根迁移、修正测试包路径与被测类不一致。

### 用法

```bash
python -m baibao move_java <src_relpath> <dest_relpath> [--dest-root ROOT]    # 单文件
python -m baibao move_java --map <csv_file>                                   # 批量
```

### 选项

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `src` | 路径 | 与 `--map` 二选一 | — | 源文件相对路径（相对源根） |
| `dest` | 路径 | 与 `--map` 二选一 | — | 目标文件相对路径 |
| `--map FILE` | 路径 | 与单文件二选一 | — | 批量迁移 CSV 映射文件，每行 `src\|dest[\|dest_root]`，`#` 开头为注释 |
| `--dest-root ROOT` | 路径 | 否 | `src/main/java` | 目标源根（跨根迁移用，如 `src/test/java`） |
| `--src-roots ROOTS` | str | 否 | `src/main/java,src/test/java` | 扫描 import 的源根列表，逗号分隔 |
| `--dry-run` | 开关 | 否 | 关 | 预演模式（不写盘） |

### 示例

```bash
# 单文件迁移
python -m baibao move_java store/code/csv/ApacheCsvDemo.java store/code/demo/csv/ApacheCsvDemo.java

# 跨源根迁移（main -> test）
python -m baibao move_java store/code/barcode/QRCodeDemo.java \
                         store/code/demo/barcode/QRCodeDemo.java \
                         --dest-root src/test/java

# 批量迁移（CSV 映射文件）
python -m baibao move_java --map moves.csv

# 预演（不写盘）
python -m baibao move_java --map moves.csv --dry-run
```

CSV 文件示例（`moves.csv`）：

```text
# 普通迁移
store/code/csv/ApacheCsvDemo.java|store/code/demo/csv/ApacheCsvDemo.java
# 跨源根迁移（第三列为 dest_root）
store/code/barcode/QRCodeDemo.java|store/code/demo/barcode/QRCodeDemo.java|src/test/java
```

### 输出

- 成功日志输出 `[OK] src -> dest`；源不存在或 src==dest 输出 `[SKIP]`。
- 批量模式从 CSV 加载条目数，完成后汇总成功/跳过数。

---

## autotest

Web 自动化测试（Playwright）辅助工具。需安装 `baibao[autotest]` extra。
完整语义见 [autotest.md](./test/autotest.md)。

### 用法

```text
python -m baibao autotest probe TARGET [选项]

TARGET            路由（如 it-asset、#/it-asset）或完整 URL；
                  Git Bash 下用纯路由（不带开头 # 或 /），免疫 MSYS 路径转换
--role NAME       角色名，登录态缓存 <role>.json（默认: admin）
--base-url URL    被测系统基础地址（默认: 环境变量 BASE_URL）
--auth-dir DIR    登录态缓存目录（默认: .auth）
--username NAME   登录用户名（默认: 环境变量 ADMIN_USERNAME）
--password PASS   登录密码（默认: 环境变量 ADMIN_PASSWORD）
--captcha CODE    验证码（默认: 环境变量 CAPTCHA_VALUE）
--click-label L   提取前先点击的表单项标签，可重复（展开下拉拿实际选项）
--brief           超简略模式：只留骨架，去掉当前值/首行样本/分页数据
--js CODE         自定义提取 JS（表达式或箭头函数），返回结果的紧凑 JSON
--js-file PATH    从 UTF-8 文件读自定义 JS（传 - 读 stdin）；含引号 JS 用此项
--headless        无头模式运行（默认有头）
--out FILE        摘要同时写入指定文件（UTF-8）
```

### 示例

```bash
# 输出页面结构摘要（表单/表格/按钮/弹窗/消息）
python -m baibao autotest probe "#/oa/asset"

# 展开下拉后提取实际选项
python -m baibao autotest probe "#/purchase/stock" --click-label 供应商

# 超简略模式（骨架）
python -m baibao autotest probe "#/oa/asset" --brief

# 自定义提取：当前页表格行数（紧凑 JSON 输出）
python -m baibao autotest probe "#/oa/asset" --js 'document.querySelectorAll(".el-table__row").length'

# 丢弃日志拿干净 stdout（结果/日志分离约定）
python -m baibao autotest probe "#/oa/asset" 2>/dev/null
```

规划中（未实现，勿依赖）：`login`（预热/刷新角色登录态缓存）、`doctor`（环境自检）。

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

## web_check

网站「打开慢」检测：对指定 URL 跑一整套慢访问排查并自动下结论（分阶段计时、ping、IP 归属地、首页静态资源、单流与并发吞吐、国内 / 国际对照）。只用标准库，没有必须装的依赖；certifi 没装时会在检测 HTTPS 站点前自动安装（装不上不影响检测）。本节只写命令行用法；检测步骤、判定口径、已知坑和当库用的写法见 [web.md](./net/web.md)。

### 用法

```bash
python -m baibao web_check <url> [选项]
```

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `url` | str | 是 | — | 要检测的 URL（建议带 scheme，如 `https://...`；缺省按 `https`） |
| `--runs N` | int | 否 | `3` | 首页计时 / 单流吞吐的采样次数 |
| `--ping-count N` | int | 否 | `10` | ping 次数 |
| `--streams N[,N...]` | str | 否 | `4,8` | 并发测试的流数档位，逗号分隔；每档 1~16 路、最多 4 档，超出直接报参数错误 |
| `--timeout SEC` | float | 否 | `15` | 单请求超时秒数 |
| `--out DIR` | 路径 | 否 | `.baibao/tmp/web_check` | 报告输出目录（相对执行命令时的当前目录） |
| `--quick` | 开关 | 否 | 关 | 快速模式：采样次数减半，只测 4 并发 |
| `--no-geo` | 开关 | 否 | 关 | 跳过 IP 归属地查询 |
| `--no-control` | 开关 | 否 | 关 | 跳过国内 / 国际对照测速 |
| `--insecure` | 开关 | 否 | 关 | 跳过 HTTPS 证书校验（公司 TLS 解密网关场景） |
| `--browser-ua` | 开关 | 否 | 关 | 用浏览器 UA 发请求（站点对非浏览器 UA 只回跳转壳页 / 反爬验证页时用） |
| `--user-agent UA` | str | 否 | 工具自身标识 | 自定义 User-Agent（优先于 `--browser-ua`） |
| `--target-file URL` | str | 否 | 自动挑选 | 手动指定吞吐测试用的文件（建议同源、512 KB 以上）；不指定则自动挑选 |

### 示例

```bash
# 完整检测（3 次采样、4/8 并发、归属地、国内外对照）
python -m baibao web_check https://example.com/

# 自定义采样次数与并发档位（每档最多 16 路、最多 4 档）
python -m baibao web_check https://example.com/ --streams 4,8 --runs 5

# 快速模式，跳过归属地与对照
python -m baibao web_check https://example.com/ --quick --no-geo --no-control

# 站点对非浏览器 UA 只回壳页 / 验证页时（结论里会有提示），换浏览器 UA 复测
python -m baibao web_check https://example.com/ --browser-ua

# 自动挑到的吞吐目标太小时，手动指定一个同源的大文件（输出里标「手动指定」）
python -m baibao web_check https://example.com/ --target-file https://example.com/static/big.zip

# 只要干净的摘要（丢弃 stderr 的进度日志；--delim 便于夹杂日志时精准截取；PowerShell 用 2>$null）
python -m baibao web_check https://example.com/ --delim __WEB_CHECK__ 2>/dev/null
```

### 输出

- **检测摘要走 stdout**（结论 + 处置建议 + 几行关键数字 + 报告路径，顺序同报告），**探测进度走 stderr**（日志）；脚本化调用加 `2>$null` / `2>/dev/null` 即可拿干净输出。
- `--out` 目录（默认是当前目录下的 `.baibao/tmp/web_check/`）里成对落盘：`report_<主机名>_<时间戳>.md`（Markdown 报告）与 `data_<主机名>_<时间戳>.json`（原始数据）。
- 摘要第一行给各级结论的条数，结论按级别排序（没有异常和注意时写「无异常」），后面是处置建议、几行关键数字、报告路径。各级标签的含义和报告的排版见 [web.md](./net/web.md#自动结论)。
- 单个步骤失败只记进报告的「执行异常」一节，检测照常完成；只有域名解析不了或首页完全打不开才算检测没做成（同样留档）。
- 退出码遵循框架约定：失败 exit 1，检测跑完 exit 0。

> 选项和库参数的对应：除 `--out`、`--delim` 是命令行专属外，其余选项就是 `WebCheckOptions` 的同名字段，`--browser-ua` 对应 `user_agent=BROWSER_USER_AGENT`。参数含义、判定口径与已知坑见 [web.md](./net/web.md)。

---

## 环境说明

### 镜像源

`pip_install` 和 `pip_upgrade` 内置多个镜像源，自动尝试：清华大学镜像 → 阿里云镜像 → 官方 PyPI。某源失败自动切换到下一个，无需手动配置。手动安装命令也可末尾加 `-i https://pypi.tuna.tsinghua.edu.cn/simple/` 加速。

### stdout / stderr 分离约定

凡结果型命令（`ocr`、`rdb query`、`agent_image` 等）遵循同一约定：**结果走 stdout，日志走 stderr**。脚本化调用时加 `2>$null`（PowerShell）或 `2>/dev/null`（bash）丢弃日志即可拿干净输出；担心框架偶发把日志写到 stdout 时，用 `--delim` 包裹结果精准截取。

## 架构说明

该模块采用命令模式设计：

- `Command` 基类（来自 `pykunlun.cli`）：定义命令接口（`name`、`abbr`、`description`、`usage`、`execute`）。
- `CommandManager`：管理命令注册和执行，支持命令缩写、帮助命令、线程安全。
- 具体命令类：在 `baibao/cli/*_command.py` 中实现，于 `cli/__init__.py` 中 `command_manager.register(...)` 注册。

### 扩展自定义命令

要添加自定义命令，只需：

1. 创建继承 `Command` 的类，实现 `name` / `description` / `usage` / `execute`。
2. 在 `cli/__init__.py` 中注册命令。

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
- **新命令默认不加缩写**（`abbr` 保持基类默认的 `None`）。缩写只省打字，而这些命令更多是被 AI 技能和脚本调用，全名才看得出干什么；两三个字母的空间小，容易撞名，也容易和系统命令混淆。命令清单里带缩写的几个是历史遗留，继续可用。
