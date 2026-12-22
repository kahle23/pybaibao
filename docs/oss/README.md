# oss — 对象存储：阿里云实现、默认管理器与命令行

> `baibao.oss` 在 pykunlun 的对象存储门面之上加三样东西：阿里云 OSS 实现
> `AliyunOssClient`（基于官方 oss2 SDK，未安装时首次使用自动 `pip install oss2`）、
> 模块级默认管理器 `oss_mgr`（按实例名管理多个客户端，操作可按名转发）、
> `.baibao/oss.config` 配置文件（各实例的连接信息写在这里，不用写进代码）。
> 键/桶/前缀模型、读写删列举的统一 API、元数据覆盖语义这些抽象设计由 pykunlun 定义，
> 见 pykunlun 仓库（pykunlun）的 docs/oss/README.md，本篇不重复，只讲 baibao 这层加了什么。

## 模块概述

| 名称 | 来源 | 干什么 |
|------|------|--------|
| `AliyunOssClient` | 本包 | 阿里云 OSS 实现类，`oss_type='aliyun'`。把统一 API 落到 oss2 的对象接口上 |
| `oss_mgr` | 本包 | 模块级默认管理器（`OssManager` 实例）。按实例名注册客户端、按名转发操作，首次取实例自动读配置文件 |
| `LocalOssClient` | pykunlun 再导出 | 本地目录实现，`oss_type='local'`，零第三方依赖。本地开发和单测用它替代云端 |
| `OssCfg` | pykunlun 再导出 | 访问配置，纯数据容器 |
| `OssClient` / `OssManager` / `ObjectStat` | pykunlun 再导出 | 抽象基类、管理器基类、对象元信息 |

名字都从包顶层导入：

```python
from baibao.oss import AliyunOssClient, LocalOssClient, ObjectStat, OssCfg, OssClient, OssManager, oss_mgr
```

## 快速上手

本地目录实例，三步：写配置文件、命令行传一个文件、Python 里读回来。

第一步，在当前目录建 `.baibao/oss.config`：

```json
{
  "default": {"oss_type": "local", "bucket": "demo", "storage_options": {"base_dir": "D:/data/oss"}}
}
```

第二步，命令行传一个对象上去，再列出来看：

```bash
python -m baibao oss put reports/2026.csv --file ./report.csv
python -m baibao oss ls reports/
```

第三步，Python 里经 `oss_mgr` 按实例名操作（首次取实例自动读上面的配置文件）：

```python
from baibao.oss import oss_mgr

oss_mgr.get_client()                             # 取 "default" 实例，local 实现
oss_mgr.put_object("notes/todo.txt", "周五前完成")
oss_mgr.get_object_text("notes/todo.txt")        # '周五前完成'
```

换阿里云只需把配置里的实例换成 `oss_type: "aliyun"`（写法见下节），命令和代码一行不用改。

## 配置：.baibao/oss.config

JSON 文件，UTF-8，顶层是 `{实例名: OssCfg 字段映射}`。先找当前目录下的
`.baibao/oss.config`，再找用户主目录下的 `~/.baibao/oss.config`，用先找到的那个。

```json
{
  "default":     {"oss_type": "local", "bucket": "demo",
                  "storage_options": {"base_dir": "D:/data/oss"}},
  "aliyun-prod": {"oss_type": "aliyun", "bucket": "my-bucket",
                  "region": "cn-hangzhou", "prefix": "reports/",
                  "access_key_id": "AK", "access_key_secret": "SK"}
}
```

实例名随便起，命令行 `--inst` 和代码 `name=` 参数写它。配置里每个字段就是 `OssCfg`
的同名字段，常用字段：

| 字段 | 必填（aliyun） | 说明 |
|------|------|------|
| `oss_type` | 是 | `local` 或 `aliyun`。经配置文件注册时必须显式写，管理器按它选实现类 |
| `bucket` | 是 | 默认桶。各操作的 `bucket` 入参缺省时回退它 |
| `access_key_id` / `access_key_secret` | 是 | 阿里云访问密钥 |
| `region` / `endpoint` | 二选一 | 只写 `region` 时按 `https://oss-{region}.aliyuncs.com` 推导出 endpoint；两个都写时 `endpoint` 优先，尾部的 `/` 会去掉 |
| `security_token` | 否 | STS 临时凭证，写了就改用临时鉴权 |
| `prefix` | 否 | 全局键前缀，做"子目录"式隔离，对调用方透明（语义见 pykunlun 文档） |
| `read_only` | 否 | `true` 时所有写操作抛 `PermissionError` |
| `storage_options` | local 必填 | 实现特有参数；local 实现要写 `base_dir`（存储根目录），aliyun 不读它 |

### 什么时候加载

配置不在导入时读，而是首次按名称取实例时（`oss_mgr.get_client(...)`，包括所有按名
转发的操作落到未注册的名字上）加载一次。加载做两件事：注册 `local` 和 `aliyun` 两个
实现类；把配置文件里的每个实例注册进管理器。`python -m baibao oss list` 也会主动触发
一次加载再列出实例名。

加载失败不致命：文件不存在、JSON 写坏、字段名写错，都只记一条 warning（进程日志里找
`Failed to load oss config`），不中断程序，之后仍可手动 `register_client`。每个进程只
加载一次，失败也不重试。

## API

### 默认管理器 oss_mgr

| 方法 | 干什么 |
|------|--------|
| `register_client(name, 客户端或 OssCfg)` | 注册一个实例。传 `OssCfg` 时按 `cfg.oss_type` 选实现类工厂化创建；传现成实例（如 `AliyunOssClient(...)`）直接登记 |
| `get_client(name=None)` | 取实例，缺省名字 `"default"`；名字没注册时先触发配置加载，加载后仍没有则抛 `ValueError` |
| `get_registered_names()` | 已注册的实例名列表 |
| `unregister_client(name)` | 移除一个实例 |

注册之后，管理器把客户端的操作按名转发一遍，方法名与客户端一致，末尾多一个 `name`
参数指定实例，省略时用 `"default"`：

| 分组 | 方法 |
|------|------|
| 写 | `put_object`、`upload_file`、`copy_object`、`move_object`、`delete_object` |
| 读 | `get_object`、`get_object_text`、`exists`、`stat`、`list_objects`、`list_keys`、`download_file`、`presigned_url` |
| 生命周期 | `close` |

各方法参数、键的规范化、覆盖写与元数据语义见 pykunlun 文档，这里不重复。

```python
from baibao.oss import AliyunOssClient, OssCfg, oss_mgr

# 代码注册（不经配置文件）。oss_type 可省略，由实现类推导并写回；写错抛 ValueError
oss_mgr.register_client("prod", AliyunOssClient(OssCfg(
    bucket="my-bucket", region="cn-hangzhou",
    access_key_id="AK", access_key_secret="SK")))

oss_mgr.put_object("reports/2026.txt", "hello", name="prod")
oss_mgr.get_object_text("reports/2026.txt", name="prod")            # 'hello'
oss_mgr.presigned_url("reports/2026.txt", expires=600, name="prod") # 带签名的临时 URL
```

### AliyunOssClient 行为要点

- **构造零副作用**：不装 SDK、不建连接、不发请求，只校验配置（缺 `bucket`、密钥，或
  `endpoint`/`region` 都没给，抛 `ValueError`）。
- **oss2 按需安装**：首次真正操作时才导入 oss2，机器上没有就自动 `pip install oss2`。
- **连接惰性**：首次操作时按桶名建 `oss2.Bucket` 句柄并缓存，同一桶名复用同一句柄；
  `close()` 清空缓存，之后继续操作会按桶名重建。
- **大文件断点续传**：`upload_file` / `download_file` 走 oss2 的分片续传（分片 10 MB），
  小文件上传自动退化为普通上传。下载前先探存在性，键不存在时抛 `FileNotFoundError`，
  目标目录和文件都不会产生。
- **元数据翻译**：`metadata` 写裸键名（如 `author`），阿里云侧自动加 `x-oss-meta-` 请求头
  前缀；`stat` 读回时剥掉前缀还原裸键名。
- **异常统一**：oss2 的 NotFound 一律转译成内置 `FileNotFoundError`；删除幂等，键不存在
  也静默成功。
- **列举**：oss2 ObjectIteratorV2 自动翻页；`delimiter` 传给云端做目录层列举（这点和
  local 实现不同，local 不支持）。列举结果只有键、大小、修改时间、etag，没有
  `content_type` 和元数据——要元数据对单个键调 `stat`。

## 命令：python -m baibao oss

缩写 `o`。绝大多数操作对应管理器的一个转发方法，实例和桶用选项指定：

```text
python -m baibao oss <子命令> [选项]
```

| 子命令 | 功能 |
|--------|------|
| `list` | 列出已注册的存储实例名称（含各自的 oss_type） |
| `ls [PREFIX]` | 列举指定前缀下的键，一行一个：键 + 制表符 + 字节数 |
| `put KEY` | 上传对象，内容来自 `--file`、`--text` 或 stdin（三选一） |
| `get KEY` | 下载对象到 `--out` 指定的本地文件；不带 `--out` 按文本打印内容 |
| `cat KEY` | 打印对象文本内容 |
| `rm KEY [KEY...]` | 删除对象，可多个键，幂等（键不存在也按成功处理） |
| `cp SRC DST` | 复制对象，`--dst-bucket` 可跨桶 |
| `mv SRC DST` | 移动对象，`--dst-bucket` 可跨桶 |
| `stat KEY` | 查看对象元信息，输出 JSON |
| `url KEY` | 生成临时访问 URL（local 实例返回 `file://` 地址，有效期不生效） |

通用选项（除 `list` 外的子命令都支持）：

| 选项 | 默认值 | 说明 |
|------|--------|------|
| `--inst NAME` | `default` | 存储实例名，即配置文件里的顶层键 |
| `--bucket B` | 实例配置的默认桶 | 本次操作用的桶名 |
| `--dst-bucket DB` | 同源桶 | 目标桶名，仅 `cp` / `mv` 有 |
| `--expires N` | `3600` | URL 有效期秒数，仅 `url` 有 |

`put` 的专属选项：

| 选项 | 说明 |
|------|------|
| `--file PATH` | 本地源文件路径；传 `-` 读 stdin。与 `--text` 必须二选一 |
| `--text TEXT` | 内联文本内容（UTF-8）。与 `--file` 必须二选一 |
| `--content-type T` | 对象 MIME 类型（如 `image/png`）。省略时 `--file` 按扩展名推导，`--text` 和 stdin 不推导 |
| `--meta K=V` | 用户自定义元数据，格式 `键=值`，可重复写多个；键重复时取最后一个 |

输出约定与仓库其他命令一致：结果走 stdout（对象内容、键列表、元信息 JSON、URL、
实例清单），成功/失败提示走 stderr。脚本化调用加 `2>/dev/null` 拿干净输出。
退出码：成功 0，失败 1（`stat` 查不存在的键也按失败退出）。

### 示例

```bash
# 看配置文件里注册了哪些实例
python -m baibao oss list

# 上传本地文件；省略 --content-type 时按扩展名推导 MIME
python -m baibao oss put reports/2026/report.csv --file ./report.csv

# 上传一段内联文本，带元数据
python -m baibao oss put notes/todo.txt --text "周五前完成" --meta owner=张三

# 从 stdin 传内容（适合二进制、含特殊字符的文本）
tar czf - ./logs | python -m baibao oss put backup/logs.tgz --file -

# 列举与查看
python -m baibao oss ls reports/
python -m baibao oss stat reports/2026/report.csv
python -m baibao oss cat notes/todo.txt

# 下载到本地文件；生成 10 分钟有效的临时 URL
python -m baibao oss get reports/2026/report.csv --out ./report.csv
python -m baibao oss url reports/2026/report.csv --expires 600

# 删除（可多个键；键不存在也按成功处理）
python -m baibao oss rm notes/todo.txt reports/2026/old.csv

# 跨桶复制与移动
python -m baibao oss cp reports/2026/report.csv backup/report.csv --dst-bucket backup
python -m baibao oss mv notes/todo.txt notes/done.txt

# 指定实例和桶
python -m baibao oss ls --inst aliyun-prod --bucket my-bucket
```

`stat` 的输出：

```json
{
  "key": "reports/2026/report.csv",
  "size": 8,
  "last_modified": "2026-12-22T10:00:00",
  "etag": "\"5B3C1A2E-...\"",
  "content_type": "text/csv",
  "metadata": {"owner": "张三"}
}
```

## 已知坑与版本兼容

| 现象 | 根因 | 解法 |
|------|------|------|
| 配置里某个实例的字段名写错，或漏写 `oss_type` | 这类错误被降级成一条 warning，且从出错那个实例起，排在它后面的实例都不注册 | 进程日志里找 `Failed to load oss config`；跑 `python -m baibao oss list` 看缺了谁；字段以本篇配置一节的表为准 |
| 改了 `.baibao/oss.config`，程序里不生效 | 配置每个进程只加载一次，失败也不重试 | 重启进程；命令行每次是新进程，不受影响 |
| 首次用 aliyun 实例报安装失败 | oss2 没预装，首次操作时自动 `pip install oss2`，离线机器装不上 | 提前联网跑一次，或手动 `pip install oss2` |
| `put --text` 或 stdin 传的对象没有 content_type | 只有 `--file` 的文件级上传按扩展名推导 MIME，文本和 stdin 不推导 | 需要 content_type 就显式传 `--content-type` |
| `--meta` 写了重复的键，读回只剩一个 | 解析时重复键取最后一个值 | 要保留多个值就换不同的键名 |
| 列举结果里没有 `content_type` 和元数据 | 抽象层约定：列举接口不返回元数据，local 与 aliyun 一致 | 对单个键用 `stat` / `oss stat` |

| 组件 | 要求 | 说明 |
|------|------|------|
| Python | ≥ 3.10 | baibao 整体的版本要求 |
| oss2 | 仅 aliyun 实现需要 | 未预装时首次操作自动安装；local 实现零第三方依赖 |

## 完整示例

本地开发用 `local` 实例，线上用 `aliyun-prod` 实例，同一套命令和代码。

配置文件 `.baibao/oss.config`：

```json
{
  "default":     {"oss_type": "local", "bucket": "demo",
                  "storage_options": {"base_dir": "D:/data/oss"}},
  "aliyun-prod": {"oss_type": "aliyun", "bucket": "my-bucket",
                  "region": "cn-hangzhou", "prefix": "reports/",
                  "access_key_id": "AK", "access_key_secret": "SK"}
}
```

命令行全流程（不写 `--inst` 时走 `default` 本地实例；加 `--inst aliyun-prod` 换线上，
命令其余部分不变）：

```bash
python -m baibao oss put reports/2026/report.csv --file ./report.csv --meta owner=张三
python -m baibao oss ls reports/
python -m baibao oss stat reports/2026/report.csv
python -m baibao oss url reports/2026/report.csv --expires 600
python -m baibao oss get reports/2026/report.csv --out ./report-copy.csv
python -m baibao oss cp reports/2026/report.csv backup/report.csv --dst-bucket backup
python -m baibao oss rm reports/2026/report.csv
```

Python 全流程：

```python
from baibao.oss import oss_mgr

# 首次取实例自动加载上面的配置文件；不写 name 时用 "default" 本地实例
oss_mgr.put_object("reports/2026.csv", "id,name", name="aliyun-prod")
text = oss_mgr.get_object_text("reports/2026.csv", name="aliyun-prod")
url = oss_mgr.presigned_url("reports/2026.csv", expires=600, name="aliyun-prod")
oss_mgr.copy_object("reports/2026.csv", "report.csv", dst_bucket="backup", name="aliyun-prod")
keys = oss_mgr.list_keys("reports/", name="aliyun-prod")
oss_mgr.delete_object("reports/2026.csv", name="aliyun-prod")
```

## 待确认事项

- [没核实：本篇的命令示例与输出格式从 oss_command.py 的 argparse 定义和打印语句推出，
  未实际运行验证——需在一台配好 `.baibao/oss.config` 的机器上把每个子命令跑一遍]
- [没核实：aliyun 实现的联网行为（签名 URL 的实际形态、STS 临时鉴权、分片断点续传、
  跨桶复制）只有 fake SDK 的单测覆盖，未对真实阿里云 OSS 验证——需用真实凭证跑一轮]
