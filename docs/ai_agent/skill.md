# ai_agent.skill — 技能配套

给具体 AI 技能补上确定性的执行能力，一个技能一个子包。技能文档（markdown）回答"何时做、做成什么样"，这里回答其中适合交给程序的"怎么做"。

## 解决什么问题

AI 技能让模型按流程做事，但有些步骤是纯机械的：把一份几十 KB 的 CSS 原样复制进产物、按固定结构拼一个文件。交给模型做，它就得把这些资产读进上下文再手工抄写——费 token，还容易抄漏。这类步骤改由命令完成，模型只负责在产物上写业务内容。

## 约定

| 约定 | 说明 |
|------|------|
| 一个技能一个子包 | 子包名取技能的主题词，如原型技能 `ui-prototype-doc-workflow` 对应 `baibao.ai_agent.skill.prototype` |
| 资产的事实源在技能仓库 | baibao 不保存任何资产副本，一律在运行时从技能根目录读取。命令行通过 `--base-dir` 接收技能根目录，AI 加载技能时就知道这个路径 |
| 失败就退回手工流程 | 资产缺失或结构与约定不符时命令报错退出，并提示退回技能文档里的手工流程。手工流程在技能里始终保留，机器上没有 baibao 新版本时技能照样能用 |
| 一条命令对应一个子包能力 | 命令文件放 `baibao.cli`，只做参数解析；逻辑在子包里。命令清单见 [cli/README.md](../cli/README.md) |

## 现有子包

### prototype — 原型壳脚手架（命令 `prototype_init`）

对应技能 `ui-prototype-doc-workflow`。一条命令按技能里的模板生成单文件自包含的 HTML 原型壳：模板清单列的 CSS 与 JS 原样内联，壳骨架已渲染好，保真度声明的占位已就位，所有待填位置统一带 `TODO(AI 填充)` 标记。

```bash
# 列出技能里可用的模板
python -m baibao prototype_init --base-dir <技能根目录>

# 按模板生成
python -m baibao prototype_init --base-dir <技能根目录> --tpl <模板名> --title "XX功能" --out "<输出路径>.html" [--ver V1.9.0] [--requirement-id 1234] [--pages 4]
```

### 命令行：prototype_init

#### 用法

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

#### 示例

```bash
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

# 数据大屏壳（没有页数；图表靠外链的 ECharts，要联网）
python -m baibao prototype_init --base-dir ~/.zcode/skills/ui-prototype-doc-workflow \
    --tpl screen --title "全球布局数据大屏" --out "全球布局数据大屏-原型.html"
```

#### 结果与副作用

- 成功：写出 `--out` 指定的文件（UTF-8、LF 行尾），退出码 0。
- 只列模板（没传 `--tpl`）：不写文件，退出码 0。
- 失败：不写文件，退出码 1；参数缺失或取值非法时退出码 2。
- 结果信息与报错都以日志形式打到 stderr，stdout 没有输出。成功时打印文件路径与大小、实际内联的资产清单、待填处数。
- 产物里所有待填位置都带 `TODO(AI 填充)` 标记，交付前全文检索清零。

#### 已知坑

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

#### 模板目录的约定

baibao 不认识任何具体的壳。一种壳就是技能 `references/assets/templates/` 下的一个目录；技能里新增一个目录，命令就多一种壳，baibao 不用改。只差几行的变体（如科技风版）也是一个目录：骨架继承基础壳的，清单里把多出来的 CSS 列上。命令依赖的约定只有下面这些，任何一处对不上都会拒绝生成，不会产出残缺的壳：

| 位置 | 约定 |
|------|------|
| `<模板名>/manifest.json` | 清单。必填 `name`（与目录同名）、`description`；可选 `css`、`js`（按顺序内联的文件，路径相对模板目录，须在技能的 `references/assets/` 内）、`pages`（写了才支持 `--pages`，值是说明页数含义的文字）、`kind`（标题里的档位词，默认 `交互原型`）。出现别的字段按错误处理 |
| `<模板名>/template.html` | 壳骨架，Jinja2 语法，用到没提供的变量按错误处理。槽位 `<!-- @slot css -->`、`<!-- @slot js -->` 各至多一个，清单列了文件就必须有对应槽位。可以用 `{% extends %}` 继承另一个模板的骨架，路径相对技能的 `references/assets/` 写（如 `templates/crud/template.html`），不能指到这个目录外 |
| 骨架可用的变量 | `title`、`version`、`requirement_id`、`pages`、`todo`、`name`、`kind`、`doc_title`、`sources`，以及函数 `circled(序号)` |
| 骨架与资产要对得上 | 骨架用到的 class 得在内联的 CSS 里有定义，或是内联 JS 的选择器里出现的挂钩类；事件属性里调用的函数得在内联的 JS 里有声明，浏览器自带的除外 |
| 内联后的 style / script 块要完整 | style 块里的 CSS 注释成对闭合；内联资产前后 style / script 的起止标签数量不变（骨架或资产的注释里不能带闭合标签字样）。没闭合的注释会吞掉后面续写的业务样式，页面不报错只是样式不生效，所以按错误处理 |

写模板的步骤和手工回退流程在技能的 `04-html-assets.md` 里，这里不重复。要给别的技能新增配套时，子包的共同约定见 `baibao.ai_agent.skill` 的包说明。
