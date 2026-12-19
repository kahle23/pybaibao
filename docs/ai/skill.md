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
| 一条命令对应一个子包能力 | 命令文件放 `baibao.cli`，只做参数解析；逻辑在子包里。命令清单见 [cli.md](../cli.md) |

## 现有子包

### prototype — 原型壳脚手架（命令 `prototype_init`）

对应技能 `ui-prototype-doc-workflow`。一条命令按技能里的模板生成单文件自包含的 HTML 原型壳：模板清单列的 CSS 与 JS 原样内联，壳骨架已渲染好，保真度声明的占位已就位，所有待填位置统一带 `TODO(AI 填充)` 标记。

```bash
# 列出技能里可用的模板
python -m baibao prototype_init --base-dir <技能根目录>

# 按模板生成
python -m baibao prototype_init --base-dir <技能根目录> --tpl <模板名> --title "XX功能" --out "<输出路径>.html" [--ver V1.9.0] [--requirement-id 1234] [--pages 4]
```

参数表、示例、退出码与已知坑见 [cli.md 的 prototype_init 一节](../cli.md#prototype_init)。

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
