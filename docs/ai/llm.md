# LLM 对话（baibao.ai.llm）

`baibao.ai.llm` 提供大语言模型对话：单轮/多轮对话、流式输出，兼容所有 OpenAI API 格式的服务商（OpenAI、DeepSeek、Moonshot、智谱、本地 Ollama 等），支持多套配置按名切换。

## 基本使用

```python
from baibao.ai.llm import chat, set_llm_service, LlmCfg, ChatMessage
from baibao.ai.llm.openai_llm import OpenAiLlm

# 1. 设置 LLM 服务
set_llm_service("default", OpenAiLlm(LlmCfg(
    service_type="openai",
    api_key="sk-xxx",
    base_url="https://api.openai.com/v1",
    model="gpt-4o-mini",
)))

# 2. 单轮对话
response = chat([ChatMessage(role="user", content="你好，请介绍一下自己")])
print(response.content)
```

## 支持的服务商

`OpenAiLlm` 兼容所有 OpenAI API 格式的服务商：

```python
from baibao.ai.llm import LlmCfg
from baibao.ai.llm.openai_llm import OpenAiLlm

# OpenAI 官方
llm = OpenAiLlm(LlmCfg(service_type="openai", api_key="sk-xxx", model="gpt-4o-mini"))

# DeepSeek
llm = OpenAiLlm(LlmCfg(
    service_type="openai",
    api_key="sk-xxx",
    base_url="https://api.deepseek.com/v1",
    model="deepseek-chat",
))

# 月之暗面 (Moonshot)
llm = OpenAiLlm(LlmCfg(
    service_type="openai",
    api_key="sk-xxx",
    base_url="https://api.moonshot.cn/v1",
    model="moonshot-v1-8k",
))

# 智谱 AI (GLM)
llm = OpenAiLlm(LlmCfg(
    service_type="openai",
    api_key="xxx",
    base_url="https://open.bigmodel.cn/api/paas/v4",
    model="glm-4",
))

# 本地 Ollama
llm = OpenAiLlm(LlmCfg(
    service_type="openai",
    api_key="ollama",
    base_url="http://localhost:11434/v1",
    model="llama3",
))
```

## 环境变量配置

支持通过环境变量自动获取配置，无需硬编码：

```bash
# 设置环境变量
export OPENAI_API_KEY="sk-xxx"
export OPENAI_BASE_URL="https://api.openai.com/v1"

# 或使用 DeepSeek 的环境变量
export DEEPSEEK_API_KEY="sk-xxx"
```

```python
import os

from baibao.ai.llm import LlmCfg
from baibao.ai.llm.openai_llm import OpenAiLlm

# api_key / base_url 自动取环境变量；model 必须显式给出，没有默认值
llm = OpenAiLlm(LlmCfg(
    service_type="openai",
    api_key=os.environ.get("OPENAI_API_KEY", "sk-xxx"),
    model="gpt-4o-mini",
))
```

## 多配置管理

可以设置多个 LLM 配置，按需切换：

```python
from baibao.ai.llm import chat, set_llm_service, LlmCfg, ChatMessage
from baibao.ai.llm.openai_llm import OpenAiLlm

# 设置多个配置
set_llm_service("fast", OpenAiLlm(LlmCfg(service_type="openai", api_key="sk-xxx", model="gpt-4o-mini")))
set_llm_service("code", OpenAiLlm(LlmCfg(service_type="openai", api_key="sk-xxx", model="gpt-4o")))

# 使用指定配置
response = chat([ChatMessage(role="user", content="写一个快排算法")], llm_name="code")
response = chat([ChatMessage(role="user", content="简要概括")], llm_name="fast")
```

## 多轮对话

```python
from baibao.ai.llm import chat, ChatMessage

messages = [
    ChatMessage(role="system", content="你是一个有用的助手"),
    ChatMessage(role="user", content="你好"),
    ChatMessage(role="assistant", content="你好！有什么可以帮助你的吗？"),
    ChatMessage(role="user", content="今天天气怎么样？"),
]

response = chat(messages)
print(response.content)
```

## 流式输出

```python
from baibao.ai.llm import stream_chat, ChatMessage

# 单轮流式输出
for chunk in stream_chat([ChatMessage(role="user", content="讲一个关于人工智能的故事")]):
    print(chunk, end="", flush=True)

# 多轮流式输出
messages = [
    ChatMessage(role="user", content="你好"),
    ChatMessage(role="assistant", content="你好！有什么可以帮你的？"),
    ChatMessage(role="user", content="讲个笑话"),
]
for chunk in stream_chat(messages):
    print(chunk, end="", flush=True)
```

## 响应对象

`ChatResponse` 包含丰富的元数据：

```python
from baibao.ai.llm import chat, ChatMessage

response = chat([ChatMessage(role="user", content="你好")])

print(response.content)        # 响应文本
print(response.model)          # 使用的模型名称
print(response.usage)          # token 使用情况
# {'prompt_tokens': 10, 'completion_tokens': 20, 'total_tokens': 30}
print(response.finish_reason)  # 结束原因: 'stop'、'length' 等
```

## API 参数

对话方法支持多种参数控制生成行为：

```python
response = chat(
    messages=[
        ChatMessage(role="system", content="你是一个诗人"),
        ChatMessage(role="user", content="写一首诗"),
    ],
    temperature=0.9,    # 温度，越高越随机 (0~2)
    max_tokens=500,     # 最大生成 token 数
    top_p=0.9,          # 核采样参数
    frequency_penalty=0.5,  # 频率惩罚
)
```

## 管理函数

```python
from baibao.ai.llm import get_llm_service, set_llm_service, remove_llm_service, LlmCfg
from baibao.ai.llm.openai_llm import OpenAiLlm

# 设置服务
set_llm_service("my_llm", OpenAiLlm(LlmCfg(service_type="openai", api_key="sk-xxx", model="gpt-4o-mini")))

# 获取服务
llm = get_llm_service("my_llm")

# 移除服务
remove_llm_service("my_llm")
```

## 依赖说明

| 依赖包 | 说明 | 安装方式 |
|--------|------|----------|
| openai | OpenAI 官方 SDK | 首次使用自动安装 |

## 完整示例：多服务商切换

```python
from baibao.ai.llm import chat, set_llm_service, LlmCfg, ChatMessage
from baibao.ai.llm.openai_llm import OpenAiLlm

# 配置多个服务商
set_llm_service("gpt", OpenAiLlm(LlmCfg(
    service_type="openai",
    api_key="sk-xxx",
    model="gpt-4o",
)))

set_llm_service("deepseek", OpenAiLlm(LlmCfg(
    service_type="openai",
    api_key="sk-xxx",
    base_url="https://api.deepseek.com/v1",
    model="deepseek-chat",
)))

# 按需切换
response1 = chat([ChatMessage(role="user", content="你好")], llm_name="gpt")
response2 = chat([ChatMessage(role="user", content="你好")], llm_name="deepseek")
```
