# 系统环境（baibao.system）

`baibao.system` 目前提供环境变量的永久写入（子模块 `baibao.system.env_var`）：把变量写进 Windows 注册表或 Unix 的 shell 配置文件，新开的进程也能读到。抽象接口（`EnvVarService` / `EnvVarManager`）在 `pykunlun.system`（见 pykunlun 仓库文档 `docs/system/README.md`），baibao 这层注册两个平台的具体实现，并提供默认管理器实例 `env_var_manager`。

> 这个模块的每个操作都**永久改动机器**：Windows 改注册表、Unix 改 shell 配置文件、PATH 追加不改回来。给程序调用时想清楚再写。

## 快速上手

```python
from baibao.system.env_var import env_var_manager

svc = env_var_manager.get_service()        # 按当前系统自动选 Windows 或 Unix 实现
svc = env_var_manager.get_service("unix")  # 显式指定平台

svc.set_var("FOO", "bar")                  # 永久写入
print(svc.get_var("FOO"))
svc.append_to_path("/some/path")           # 永久追加到 PATH
```

## 两个平台的实现

| | Windows（`WindowsEnvService`） | Unix（`UnixEnvService`） |
|------|------|------|
| 持久化到哪 | 注册表：系统级 HKLM、用户级 HKCU；优先 PowerShell 写入，系统级失败回退 `reg` 命令 | shell 配置文件追加一行 `export NAME="VALUE"`，文件按 `SHELL` 环境变量推断（`~/.bashrc`、`~/.zshrc`、`~/.profile` 等） |
| 支持的级别 | 系统级（要管理员权限）和用户级 | 只支持用户级；传系统级抛 `ValueError` |
| `get_var` | 读当前进程环境（`os.environ`） | 同左 |

### scope 的默认值两平台不同

`set_var(name, value, scope)` 的 `scope`：`SCOPE_SYSTEM`(1) 系统级、`SCOPE_USER`(2) 用户级、`None` 由实现决定——**Windows 落到系统级（普通权限会失败），Unix 落到用户级**。日常配置显式传 `scope`：

```python
from pykunlun.system import env_var

svc.set_var("MY_SERVICE_URL", "http://localhost:8000", scope=env_var.SCOPE_USER)
```

`append_to_path` 在 Windows 上发现路径已在系统 PATH 里时跳过写入、返回 `True`，不会重复。

## 命令行：python_path_setup

把当前 Python 的安装目录和 Scripts 目录永久加入 PATH：创建 `PYTHON_HOME`、`PYTHON_SCRIPT_HOME` 两个环境变量，再把两个目录追加到 PATH。跨平台（Windows 写注册表，类 Unix 写 shell 配置）。

### 用法

```bash
python -m baibao python_path_setup [--force]
```

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `--force` | 开关 | 否 | 关 | 变量已存在但值不同时直接覆盖，不再交互确认 |

### 过程与交互

1. 取当前解释器的安装目录与 Scripts 目录；Scripts 目录不存在时交互询问是否创建。
2. 逐个设置 `PYTHON_HOME`、`PYTHON_SCRIPT_HOME`：变量不存在直接写；已存在且值相同跳过；已存在但值不同时询问是否覆盖（`--force` 跳过询问）。跳过不算失败。
3. 把两个目录追加到 PATH。
4. 完成后提示重启终端，或临时执行给出的 `set` / `export` 命令使变量生效。

### 输出

检查与设置过程走日志输出（stderr），stdout 没有结果输出。

### 已知限制

- Windows 上写系统级注册表要管理员权限；没权限时设置失败，日志报错。
- 重复执行是安全的：变量已存在且值相同就跳过，PATH 追加在 Windows 上按已有条目去重。Unix 上 PATH 去重按子串判断，路径被配置文件里更长的路径包含时会误判"已存在"而跳过——先 `remove_from_path` 再 `append_to_path`，或手工改配置文件（该行为来自 pykunlun 的实现，详见其文档的坑表）。

## 已知坑与版本兼容

| 现象 | 原因 | 处理 |
|------|------|------|
| Windows 上 `set_var` 不传 `scope` 返回 `False`（普通权限跑） | `scope=None` 默认落到系统级（HKLM，要管理员） | 显式传 `scope=env_var.SCOPE_USER` |
| Unix 上 `set_var(..., scope=env_var.SCOPE_SYSTEM)` 抛 `ValueError` | Unix 实现只做用户级 | 系统级配置用管理员手段手工改 |
| 设置完当前终端里 `echo $FOO` 还是空的 | 永久写入只对新开的进程生效 | 重启终端，或临时 `export` / `set` 一次 |

更完整的坑表（含 `reg` 回退只管系统级等实现细节）见 pykunlun 仓库文档 `docs/system/README.md`。
