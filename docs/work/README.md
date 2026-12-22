# work_item 工作事项管理

> 工作事项能力：事项 = 待办的"头" + 阶段链 + append-only 留痕。
> 缩写 `wi`。数据库是唯一真相源，AI 会话、脚本、人工 CLI 都是可互换的客户端——新会话接手只需 `open <item_id>`，背景、当前阶段、近期留痕一个包带回。
> 适用场景：一个功能点、一次采购、一单客诉——任何要跨人、跨会话多轮推进的事，先建事项再推进全周期。

```bash
python -m baibao work_item <子命令> [选项]
python -m baibao wi <子命令> [选项]        # 缩写
```

标准循环：`init → create → (open → 干活 → log / stage move)* → status`
AI 接力入口：新会话 `open <item_id>`（接链包）

## 命令清单

| 子命令 | 功能 | 用法一行 |
|--------|------|----------|
| `init` | 幂等建 work_* 三张表 | `wi init` |
| `create` | 建事项，按类型模板展开阶段链 | `wi create --title T --background-file F` |
| `list` | 看板查询（updated_at 倒序） | `wi list --status doing --owner 张三` |
| `status` | 事项详情（头 + 阶段链 + 进度计数 + 外部索引） | `wi status <item_id>` |
| `open` | 接链包（接手的人/AI 所需全部信息） | `wi open <item_id> [--events N]` |
| `update` | 白名单字段更新，自动留痕 | `wi update <item_id> --status blocked` |
| `stage add` | 加阶段（链尾追加或指定位置插入） | `wi stage add <item_id> --name N` |
| `stage move` | 阶段状态流转，事项状态自动联动 | `wi stage move <stage_id> --to doing` |
| `stage update` | 改阶段名/指令/负责人 | `wi stage update <stage_id> --instruction-file F` |
| `log` | 记链留痕（append-only） | `wi log <item_id> --type decision --content "..."` |
| `event list` | 留痕查询（复盘时间线） | `wi event list <item_id> --asc` |
| `ref add` | 挂外部索引 | `wi ref add <item_id> --kind url --ref R` |
| `delete` | 硬删事项+阶段+留痕（仅限误建清理） | `wi delete <item_id> --yes` |

---

## 核心概念

| 概念 | 说明 |
|------|------|
| 事项（work_item 表） | 待办的"头"：标题、一句话摘要、背景全文、状态、负责人/参与者、记忆关键词、外部索引 |
| 阶段（work_stage 表） | 执行链骨架，按 seq 串行（同事项内唯一）；建事项时按类型模板展开为实例行，可中途增删 |
| 留痕（work_event 表） | append-only 流水账，只有写入和查询，没有改和删；复盘与 AI 接链的上下文来源 |
| 接链包 | `open` 返回的一个 dict：事项全字段 + 阶段链 + 当前阶段 + 最近 N 条留痕，接手所需的全部信息 |
| 外部索引（refs） | 事项上挂的引用列表 `[{kind, ref, note}]`：文件、报告、URL、plan_task 任务、禅道单、记忆条目等 |
| 类型模板 | 事项类型（dev/purchase/complaint/general）对应一份默认阶段名列表，建事项时展开 |

事项状态：`todo → doing → done/cancelled`，另有 `blocked`；done/cancelled 是终态。
阶段状态：`pending → doing → done/skipped`；自由流转，终态也可回 `pending` 重开（修错用）。

留痕事件类型（event_type）分两类：

| event_type | 谁写入 | 什么时候 |
|------------|--------|----------|
| `created` | 系统自动 | 建事项时 |
| `stage_move` | 系统自动 | 加阶段、阶段流转 |
| `item_change` | 系统自动 | 事项/阶段字段更新、事项状态联动 |
| `note` | 手动 `log`，默认值 | 一般记录 |
| `discuss` | 手动 `log` | 一轮讨论 |
| `decision` | 手动 `log` | 拍板、结论 |
| `artifact` | 手动 `log`；`ref add` 也自动写一条 | 产物、挂索引 |
| `handoff` | 手动 `log` | 交接 |

级别（level）：`info` / `warn` / `error`，默认 info。

### 类型模板（DEFAULT_TEMPLATES）

| 类型 | 默认阶段链 |
|------|-----------|
| `dev` | 业务需求沟通 → 技术需求文档 → 产品需求与原型 → 技术设计 → 实施 → 测试发版 |
| `purchase` | 提需求 → 比价 → 审批 → 下单/执行 → 到货验收 → 归档 |
| `complaint` | 受理 → 查因 → 定方案 → 执行与回访 → 关闭 |
| `general` | 启动 → 执行 → 验收 → 收尾 |

模板只是默认草稿：建链后可随时 `stage add` 增补、`stage update` 改名。`--type` 拼错不报错，回退 `general` 模板展开（日志有提示）；不想用模板用 `--stages-file` 自定义，或 `--no-stages` 建裸事项。

---

## 与 plan_task（task/plan）的分工

两边都管"事"，管的阶段不同：

| | work_item（`wi`） | plan_task（`pt`） |
|--|-------------------|-------------------|
| 管什么 | 人与事的全周期：背景、阶段推进、沟通留痕、外部索引 | AI 执行状态机：claim/finish、重试预算、断点续跑 |
| 典型提问 | 这个事推进到哪了、谁在负责、中间聊了什么 | 这一步执行成功没有、失败怎么重试 |

事项进入 AI 干活阶段时，两边互指一行字：work 侧 `wi ref add <item_id> --kind pt_task --ref <task_id>` 把 plan_task 任务挂到事项上；plan_task 侧把事项 id 写进步骤指令或产物备注。plan_task 的用法见 [../task/README.md](../task/README.md)。

---

## 配置

配置文件放环境事实（`rdb_name`）和操作者兜底标签（`owner`）；操作者身份优先走 `--operator` 标志或环境变量。解析优先级见下表。

配置文件 `.baibao/work_item.config`（JSON，当前目录优先，再 `~/.baibao/`）：

| 配置项 | 环境变量 | 类型 | 默认值 | 说明 |
|--------|---------|------|--------|------|
| `rdb_name` | `WORK_ITEM_DB` | str | rdb 默认实例 | rdb 实例名；建议与 plan_task 同实例（如 `ai_agent`），表名不同域互不干扰 |
| `owner` | `WORK_ITEM_OWNER` | str | - | 操作者标签（creator/operator 落痕用），不鉴权；未配置仅告警不阻断 |

操作者解析优先级：`--operator` 标志 > `WORK_ITEM_OWNER` > 配置 `owner`。

```json
{
  "rdb_name": "ai_agent",
  "owner": "你的用户标识"
}
```

---

## 子命令

### init — 建表

```bash
python -m baibao wi init
```

幂等建 `work_item` / `work_stage` / `work_event` 三张表，打印就绪信息。首次使用前跑一次即可。

### create — 建事项

```bash
# 按类型模板展开阶段链；背景从 stdin 读（长中文推荐走文件或 stdin）
python -m baibao wi create --title "结算对账差异排查" --type dev \
  --owner 张三 --participants "张三,李四" --priority high --due-date 2026-01-15 \
  --keywords "结算,对账" --background-file - <<'EOF'
## 背景
月结对账出现 37 笔差异，金额合计 12.4 万。已知线索：差异集中在预售订单。
EOF

# 自定义阶段链
python -m baibao wi create --title "机房搬迁" --stages-file - <<'EOF'
[
  {"name": "清单盘点", "instruction": "盘点现有设备，产出清单", "owner": "王五"},
  {"name": "搬迁执行", "owner": "王五"},
  {"name": "回访验证"}
]
EOF
```

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `--title` | str | 是 | - | 事项标题 |
| `--background` | str | 二选一 | - | 背景全文（markdown）；与 `--background-file` 互斥 |
| `--background-file` | str | 二选一 | - | 背景文件；`-` 读 stdin |
| `--type` | str | 否 | `general` | 事项类型，决定默认阶段模板；内置 dev/purchase/complaint/general，未知类型回退 general |
| `--stages-file` | str | 二选一 | - | 自定义阶段 JSON 数组（`[{"name", "instruction?", "owner?"}]`，每个元素必须有 `name`）；`-` 读 stdin；覆盖类型模板 |
| `--no-stages` | 开关 | 二选一 | 关 | 不建阶段（裸事项，后续 `stage add` 补） |
| `--owner` | str | 否 | - | 负责人（人名字符串，不绑系统账号） |
| `--participants` | str | 否 | - | 参与者，逗号分隔人名 |
| `--priority` | 枚举 | 否 | `normal` | `urgent` / `high` / `normal` / `low` |
| `--due-date` | str | 否 | - | 截止日期 YYYY-MM-DD |
| `--keywords` | str | 否 | - | 记忆库 recall 关键词，逗号分隔；AI 接链时按此查 agent_memory 拉背景 |
| `--operator` | str | 否 | 环境变量/配置 | 创建者标签 |
| `--format` | 枚举 | 否 | `jsonl` | `json` / `jsonl` / `csv` / `table` |

输出事项 id（日志行）和创建后的事项行。事项初始状态固定 `todo`；`summary` 建时不填，需要时 `update --summary` 补。

### list — 看板查询

```bash
python -m baibao wi list --status doing --owner 张三
python -m baibao wi list --type complaint --keyword "客诉" --limit 20
```

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `--status` | str | 否 | - | 限定事项状态：todo/doing/blocked/done/cancelled |
| `--owner` | str | 否 | - | 限定负责人 |
| `--participant` | str | 否 | - | 限定参与者（包含匹配，人名含引号/百分号时可能失准） |
| `--type` | str | 否 | - | 限定事项类型 |
| `--keyword` | str | 否 | - | 标题/摘要模糊匹配 |
| `--limit` | int | 否 | 50 | 最多返回条数 |
| `--format` | 枚举 | 否 | `jsonl` | `json` / `jsonl` / `csv` / `table` |

按 `updated_at` 倒序返回。每行含 id、title、summary、item_type、status、priority、due_date、owner、recall_keywords、created_at、updated_at，不含 background 全文。

### status — 事项详情

```bash
python -m baibao wi status 1
python -m baibao wi status 1 --full     # background/instruction 输出全文
```

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `item_id` | int | 是 | - | 事项 id（位置参数） |
| `--snippet` | int | 否 | 300 | 长字段预览截断字数；`--full` 时忽略 |
| `--full` | 开关 | 否 | 关 | 输出长字段全文 |
| `--format` | 枚举 | 否 | `jsonl` | `json` / `jsonl` / `csv` / `table` |

输出两块：事项总览（全字段 + `stage_total`/`stage_done`/`stage_doing`/`stage_pending` 进度计数 + `ref_count` 索引条数）和阶段列表。

### open — 接链包

```bash
python -m baibao wi open 1
python -m baibao wi open 1 --events 20 --full
```

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `item_id` | int | 是 | - | 事项 id（位置参数） |
| `--events` | int | 否 | 10 | 携带最近留痕条数 |
| `--snippet` | int | 否 | 300 | 长字段预览截断字数；`--full` 时忽略 |
| `--full` | 开关 | 否 | 关 | 输出长字段全文 |
| `--format` | 枚举 | 否 | `jsonl` | 仅 `json` / `jsonl` |

返回一个接链包（单对象输出）：

```json
{
  "item":          {"id": 1, "title": "...", "background": "...", "recall_keywords": "结算,对账", "status": "doing"},
  "stages":        [{"seq": 1, "name": "业务需求沟通", "status": "done"}],
  "current_stage": {"seq": 4, "name": "技术设计", "status": "doing", "instruction": "自包含的工作指令"},
  "recent_events": [{"event_type": "decision", "content": "..."}]
}
```

`current_stage` 取第一个 doing 的阶段，没有则取第一个 pending；链全部完成时为 null。
AI 接力协议：读包 → 按 `item.recall_keywords` 查记忆库拉背景 → 干 `current_stage` 的活（`instruction` 是自包含指令）。

### update — 白名单字段更新

```bash
python -m baibao wi update 1 --status blocked --summary "等采购比价结果"
python -m baibao wi update 1 --background-file new-bg.md --operator 李四
python -m baibao wi update 1 --due-date ""     # 空串清除截止日期
```

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `item_id` | int | 是 | - | 事项 id（位置参数） |
| `--title` | str | 否 | - | 事项标题 |
| `--summary` | str | 否 | - | 一句话摘要 |
| `--background` | str | 二选一 | - | 背景全文；与 `--background-file` 互斥 |
| `--background-file` | str | 二选一 | - | 背景文件；`-` 读 stdin |
| `--status` | 枚举 | 否 | - | todo/doing/blocked/done/cancelled |
| `--priority` | 枚举 | 否 | - | urgent/high/normal/low |
| `--due-date` | str | 否 | - | YYYY-MM-DD；空串清除 |
| `--owner` | str | 否 | - | 负责人 |
| `--participants` | str | 否 | - | 参与者，逗号分隔；**整体替换** |
| `--keywords` | str | 否 | - | 记忆库 recall 关键词，逗号分隔；**整体替换** |
| `--refs-json` | str | 否 | - | 外部索引 JSON 数组（`[{kind,ref,note}]`）；**整体替换**，追加用 `ref add` |
| `--operator` | str | 否 | 环境变量/配置 | 操作者标签 |
| `--format` | 枚举 | 否 | `jsonl` | `json` / `jsonl` / `csv` / `table` |

只接受白名单字段（title/summary/background/status/priority/due_date/owner/participants/recall_keywords/refs）。每次更新自动留痕 `item_change`，记下改了哪些字段和新值（background 等长值只记字段名）。正常收尾用 `update --status cancelled`，不用 `delete`。

### stage add — 加阶段

```bash
python -m baibao wi stage add 1 --name "补充回归测试" --instruction-file instr/retest.md
python -m baibao wi stage add 1 --name "临时评审" --after-seq 3   # 插到阶段 3 之后，后方顺延重排
```

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `item_id` | int | 是 | - | 事项 id（位置参数） |
| `--name` | str | 是 | - | 阶段名 |
| `--instruction` | str | 二选一 | - | 该阶段工作指令（自包含 prompt）；与 `--instruction-file` 互斥 |
| `--instruction-file` | str | 二选一 | - | 指令文件；`-` 读 stdin |
| `--owner` | str | 否 | - | 该阶段负责人（可与事项负责人不同） |
| `--after-seq` | int | 否 | - | 插到该 seq 的阶段之后；缺省追加链尾 |
| `--operator` | str | 否 | 环境变量/配置 | 操作者标签 |
| `--format` | 枚举 | 否 | `jsonl` | `json` / `jsonl` / `csv` / `table` |

输出新阶段行（含 stage_id）。加阶段自动留痕 `stage_move`。

### stage move — 阶段状态流转

```bash
python -m baibao wi stage move 12 --to doing
python -m baibao wi stage move 12 --to done --operator 张三
```

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `stage_id` | int | 是 | - | 阶段 id（`status` 输出里有；位置参数） |
| `--to` | 枚举 | 是 | - | 目标状态：pending/doing/done/skipped |
| `--operator` | str | 否 | 环境变量/配置 | 操作者标签 |
| `--format` | 枚举 | 否 | `jsonl` | `json` / `jsonl` / `csv` / `table` |

自由流转，全程留痕 `stage_move`（`阶段 3. 技术设计: doing → done`）。事项状态两条联动规则（自动，各留一条 `item_change`）：

- 阶段置 doing 且事项还是 todo → 事项自动置 doing（阶段开工联动）；
- 全部阶段到达终态（done/skipped）且事项非终态 → 事项自动置 done（全部阶段终态联动）。

### stage update — 改阶段

```bash
python -m baibao wi stage update 12 --name "技术设计（含评审）" --owner 李四
python -m baibao wi stage update 12 --instruction-file instr/new-prompt.md
```

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `stage_id` | int | 是 | - | 阶段 id（位置参数） |
| `--name` | str | 否 | - | 阶段名 |
| `--instruction` | str | 二选一 | - | 阶段工作指令；与 `--instruction-file` 互斥 |
| `--instruction-file` | str | 二选一 | - | 指令文件；`-` 读 stdin |
| `--owner` | str | 否 | - | 该阶段负责人 |
| `--operator` | str | 否 | 环境变量/配置 | 操作者标签 |
| `--format` | 枚举 | 否 | `jsonl` | `json` / `jsonl` / `csv` / `table` |

三个字段至少传一个。留痕 `item_change`。

### log — 记链留痕

```bash
python -m baibao wi log 1 --type discuss --content-file - <<'EOF'
与业务对齐：差异单以财务台账为准，技术侧只负责出明细。
EOF
python -m baibao wi log 1 --type decision --content "拍板：先修 37 笔里的重复扣款，其余下迭代" --stage-id 12
python -m baibao wi log 1 --type artifact --content "出账脚本已更新" --ref scripts/reconcile.py --level info
```

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `item_id` | int | 是 | - | 事项 id（位置参数） |
| `--content` | str | 二选一 | - | 留痕正文（markdown）；与 `--content-file` 互斥 |
| `--content-file` | str | 二选一 | - | 正文文件；`-` 读 stdin |
| `--type` | 枚举 | 否 | `note` | note/discuss/decision/artifact/handoff（系统自动的三类不可手动写） |
| `--stage-id` | int | 否 | - | 关联阶段 id；不设为事项级留痕 |
| `--ref` | str | 否 | - | 关联引用（产物路径/记忆条目/外链，单值） |
| `--level` | 枚举 | 否 | `info` | info/warn/error |
| `--operator` | str | 否 | 环境变量/配置 | 操作者标签（人名或 AI 会话标识） |

留痕 append-only：写进去就改不了也删不了。写错就再补一条更正。

### event list — 留痕查询

```bash
python -m baibao wi event list 1 --asc --limit 200
```

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `item_id` | int | 是 | - | 事项 id（位置参数） |
| `--limit` | int | 否 | 100 | 返回条数 |
| `--asc` | 开关 | 否 | 关 | 时间线正序（复盘从头看）；默认最近在前 |
| `--snippet` | int | 否 | 300 | content 预览字数 |
| `--full` | 开关 | 否 | 关 | 输出全文 |
| `--format` | 枚举 | 否 | `jsonl` | `json` / `jsonl` / `csv` / `table` |

id 单调递增即时间线序。状态对不上时以留痕流水为准。

### ref add — 挂外部索引

```bash
python -m baibao wi ref add 1 --kind pt_task --ref 42 --note "AI 执行任务"
python -m baibao wi ref add 1 --kind url --ref "https://jira.example.com/bug/1234"
python -m baibao wi ref add 1 --kind file --ref docs/reconcile-report.md --note "复盘报告"
```

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `item_id` | int | 是 | - | 事项 id（位置参数） |
| `--kind` | 枚举 | 是 | - | file/report/diff/url/pt_task/zentao/memory/other |
| `--ref` | str | 是 | - | 索引值（路径/URL/id 等） |
| `--note` | str | 否 | - | 备注 |
| `--operator` | str | 否 | 环境变量/配置 | 操作者标签 |
| `--format` | 枚举 | 否 | `jsonl` | `json` / `jsonl` / `csv` / `table` |

往事项的 refs 列表追加一条 `{kind, ref, note}` 并自动留痕 `artifact`。kind 是开放枚举，新场景用 `other` 或直接扩 `REF_KINDS`，不改表。查询走 `status` / `open` 的 refs 字段。整体替换用 `update --refs-json`。

### delete — 硬删

```bash
python -m baibao wi delete 99 --yes
```

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `item_id` | int | 是 | - | 事项 id（位置参数） |
| `--yes` | 开关 | 是 | - | 确认硬删（事项+阶段+留痕三表一并删除，不可恢复） |

仅限误建清理。正常收尾用 `update --status cancelled`，留痕保留。

---

## Python API

不走命令行时直接用 `MySqlWorkItemService`（`from baibao.work import MySqlWorkItemService`），构造参数 `db_name` 指定 rdb 实例名，None 用默认实例：

```python
from baibao.work import MySqlWorkItemService

svc = MySqlWorkItemService(db_name='ai_agent')
svc.setup()                                  # 幂等建三张表
item_id = svc.create_item(title='结算对账差异排查', item_type='dev',
                          background='...', stages=[{'name': '查因'}])
pkg = svc.open_item(item_id)                 # 接链包 dict
```

公开方法一览（返回 None 的省略说明）：

| 方法 | 返回 | 说明 |
|------|------|------|
| `setup()` | 表名列表 | 幂等建 work_* 三张表 |
| `create_item(title, background=None, item_type='general', status='todo', priority='normal', due_date=None, owner=None, creator=None, participants=None, recall_keywords=None, stages=None)` | 事项 id | 建事项并展开阶段链（同一事务） |
| `get_item(item_id)` | dict 或 None | 单个事项，participants/refs 已反序列化 |
| `list_items(status=None, owner=None, participant=None, item_type=None, keyword=None, limit=50)` | 行列表 | 看板查询，updated_at 倒序 |
| `update_item(item_id, fields, operator=None)` | dict 或 None | 白名单字段更新，自动留痕 |
| `delete_item(item_id)` | bool | 硬删三表相关行 |
| `add_stage(item_id, name, instruction=None, owner=None, after_seq=None, operator=None)` | 阶段行 | 加阶段，插入时后方顺延重排 |
| `list_stages(item_id)` | 行列表 | 阶段清单，seq 升序 |
| `get_stage(stage_id)` | dict 或 None | 单个阶段 |
| `set_stage_status(stage_id, to_status, operator=None)` | 阶段行 | 阶段流转 + 事项状态联动 + 留痕 |
| `update_stage(stage_id, name=None, instruction=None, owner=None, operator=None)` | dict 或 None | 改阶段三字段，留痕 |
| `add_event(item_id, event_type, content, stage_id=None, ref=None, operator=None, level='info')` | 事件 id | 追加留痕（唯一写入口，无改删路径） |
| `list_events(item_id, limit=100, ascending=False)` | 行列表 | 留痕查询，默认最近在前 |
| `add_ref(item_id, kind, ref, note=None, operator=None)` | dict 或 None | refs 追加一条 `{kind, ref, note}` |
| `open_item(item_id, recent_events=10)` | dict 或 None | 接链包 |

包级导出：`MySqlWorkItemService`、`ITEM_STATUSES`、`STAGE_STATUSES`、`EVENT_TYPES`、`EVENT_LEVELS`、`REF_KINDS`、`DEFAULT_TEMPLATES`、`FALLBACK_TYPE`、`template_stages(item_type)`（按类型取默认阶段名列表，未知类型回退 general）。

---

## 输出

- 默认格式 `jsonl`（一行一对象，省 token）；`--format json` 缩进多行便于人读，`csv` / `table` 用于浏览。`open` 仅支持 `json` / `jsonl`（接链包是单对象）。
- 长字段（background/instruction/content）默认 300 字预览，超长截断为 `…（+N 字，--full 看全文）`；`--full` 输出全文，`--snippet N` 调整截断长度。
- `log` / `delete` 不打印数据行，只输出日志（log 打印留痕 id，delete 打印删没删到）；`init` 打印建表就绪信息。
- 退出码：`0` 成功；`1` 命令失败（未知子命令、事项/阶段不存在、连接异常）；`2` 参数错误（缺必填选项、枚举值不合法，argparse 拦下）。失败原因看 stderr 日志。

---

## 已知坑与版本兼容

| 现象 | 根因 | 解法 |
|------|------|------|
| 内联长中文背景/指令被 shell 吃掉引号或乱码 | Windows shell argv 引号处理 | 用 `--background-file` / `--instruction-file` / `--content-file`，`-` 读 stdin |
| 想改一条写错的留痕 | work_event append-only，无改删路径 | 补一条 `log --type note` 说明更正；确要清除只能 `delete` 整个事项（硬删） |
| `ref add` 挂重了想替换 | ref add 只追加 | `update --refs-json` 整体替换；`--participants` / `--keywords` 同为整体替换 |
| `list --participant 张三` 查不全 | participants 是 JSON 文本，按包含匹配 | 人名避开引号/百分号；或改用 `--owner` 过滤 |
| `create --type` 拼错没报错 | 未知类型回退 general 模板 | 看 create 日志提示；要自定义链用 `--stages-file` |
| `stage move --to` 没有取消选项 | 阶段只有 pending/doing/done/skipped 四态 | 想取消整个事项用 `update --status cancelled`，阶段没有 cancelled 态 |
| `log` 到写错的 item_id 也返回成功 | add_event 不校验事项存在（表间无外键），误写的留痕没有删除命令 | 写之前用 `status` / `open` 确认 id；确要清除需手工删库（仅限这种误写清理） |

### 版本兼容

| 组件 | 要求 | 说明 |
|------|------|------|
| 数据库 | 仅 MySQL | 非 MySQL 实例直接报错拒绝（`NotImplementedError`） |
| Python | ≥ 3.10 | 源码用 `X \| Y` 类型注解语法 |
| rdb 实例 | 建议与 plan_task 同实例（如 `ai_agent`） | work_* 与 ai_task_* 同库不同域 |

---

## 完整示例

一个客诉事项从建到关的完整流程：

```bash
# 0) 首次初始化
python -m baibao wi init

# 1) 建事项（complaint 模板展开：受理 → 查因 → 定方案 → 执行与回访 → 关闭）
python -m baibao wi create --title "客户 A 反馈结算延迟" --type complaint \
  --owner 张三 --participants "张三,李四" --priority urgent \
  --keywords "结算延迟,客户A" --background-file - <<'EOF'
客户 A 反馈 12 月结算比往常晚 3 天，疑似预售单走错通道。影响：该客户月结 80 万。
EOF
# 日志输出事项 id，示例记为 1

# 2) 接链（AI 新会话或人工接手，同一个入口）
python -m baibao wi open 1
# → 接链包：背景 + 阶段链 + 当前阶段（1. 受理）+ 最近留痕
#   AI 接力协议：按 item.recall_keywords 查记忆库 → 干 current_stage.instruction 的活

# 3) 推进：受理完成，进入查因
python -m baibao wi log 1 --type discuss --content "与客户核对：延迟的是预售单结算" --operator 张三
python -m baibao wi stage move <stage_id_受理> --to done
python -m baibao wi stage move <stage_id_查因> --to doing

# 4) 中途发现要补一个阶段：插入"对账单核对"在查因之后
python -m baibao wi stage add 1 --name "对账单核对" --after-seq 2 --owner 李四

# 5) 进入 AI 干活阶段，挂上 plan_task 任务
python -m baibao pt create --title "出对账明细" --goal-file goal.md   # 得 task_id: 42
python -m baibao wi ref add 1 --kind pt_task --ref 42 --note "AI 执行对账明细"

# 6) 拍板与产物
python -m baibao wi log 1 --type decision --content "按财务台账口径重出明细" --stage-id <stage_id_定方案>
python -m baibao wi ref add 1 --kind file --ref docs/reconcile-report.md --note "复盘报告"

# 7) 复盘与收尾
python -m baibao wi event list 1 --asc          # 时间线正序看全程
python -m baibao wi status 1                    # 阶段进度计数 + 索引
python -m baibao wi stage move <stage_id_关闭> --to done
# → 全部阶段终态时事项自动置 done（全部阶段终态联动）

# 8) 误建清理（仅限误建；正常收尾走第 7 步）
python -m baibao wi delete 99 --yes
```
