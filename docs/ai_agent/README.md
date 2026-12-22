# AI Agent 配套（baibao.ai_agent）

`baibao.ai_agent` 给 AI agent 会话提供跨会话的配套能力，分三个子域，各有自己的命令行入口：

| 子域 | 功能 | 命令 | 文档 |
|------|------|------|------|
| `ai_agent.memory` | AI 记忆：记/回忆/更新/遗忘事实类项目知识 | `agent_memory`（`am`） | [memory.md](./memory.md) |
| `ai_agent.prompt` | AI prompt 模板库：团队共享、可搜索、可参数化 | `agent_prompt`（`ap`） | [prompt.md](./prompt.md) |
| `ai_agent.skill` | 技能配套：给 AI 技能补上确定性的执行能力，一个技能一个子包 | `prototype_init` | [skill.md](./skill.md) |

memory 和 prompt 共用同一套底座：数据存在 rdb 实例里（默认实例名 `ai_agent`，复用 `~/.baibao/rdb.config`），身份按 owner 区分个人与团队共享，配置文件在 `.baibao/`；skill 不落库，按约定生成目录。各篇的"配置"一节写各自的路径与开关。

与 `baibao.task`（plan_task）的分工：这里管"知识"（记事实、存模板），task 管执行状态机，见 [task](../task/README.md)。
