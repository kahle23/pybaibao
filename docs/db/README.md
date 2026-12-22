# 数据库模块（baibao.db）

`baibao.db` 提供统一的关系型数据库操作接口，支持 MySQL、PostgreSQL、SQLite。Python API 与 `python -m baibao rdb` 命令的用法都在本篇；数据库备份（`rdb_dump` 命令）单独一篇见 [dump.md](./dump.md)。

## 模块概述

`baibao.db` 模块基于 `pykunlun` 的 `RdbClient` / `RdbManager` 抽象层，提供简洁的关系型数据库操作接口。主要特点：

- 统一的 API 接口，简化数据库操作
- 自动管理连接生命周期（连接池模式：获取、使用、归还）
- 支持多数据源（按实例名注册多个客户端实例）
- 参数化查询防止 SQL 注入
- 自动处理事务提交和回滚

核心组件：

| 组件 | 说明 |
| --- | --- |
| `RdbCfg` | 数据库连接配置（host、port、账号、db_type 等） |
| `RdbClient` | 数据库客户端抽象基类；具体实现有 `MysqlClient`、`PostgresqlClient`、`SqliteClient`（都从 `baibao.db.rdb` 导入） |
| `rdb_mgr` | 模块级 `RdbManager` 默认实例，按实例名管理多个客户端。注意 `baibao.db` 里的 `rdb` 指子包模块 `baibao.db.rdb` 本身，管理器实例叫 `rdb_mgr` |

子包 `db.kv`（Redis 等 KV 存储）与 `db.vector`（Milvus / Chroma 等向量存储）、`db.sql` 目前是占位，尚无可用接口。

## 基本使用

### 导入模块

从 `baibao.db` 导入管理器实例 `rdb_mgr` 与配置类 `RdbCfg`（顶层包不再 re-export 子模块符号）：

```python
from baibao.db import rdb_mgr, RdbCfg
```

具体的数据库客户端类需从 `baibao.db.rdb` 导入：

```python
from baibao.db.rdb import MysqlClient, PostgresqlClient, SqliteClient
```

### 数据库配置

使用 `RdbCfg` 创建数据库连接配置：

```python
from baibao.db import RdbCfg
from pykunlun.util import loadutil

# 直接构造配置
cfg = RdbCfg(
    host="localhost",
    port=3306,
    username="root",
    password="your_password",
    database="your_database",
    db_type="mysql",      # 支持 "mysql"、"postgresql"、"sqlite"，默认 "mysql"
    charset="utf8mb4"     # 默认 utf8mb4
)

# 从 JSON 文件加载配置（文件不存在会抛 FileNotFoundError）
# cfg = loadutil.load_dataclass_from_json_file("db.config", RdbCfg)
```

> SQLite 为文件型数据库，仅需 `database`（文件路径，或 `:memory:` 表示内存库），无需 host/port/username/password。

`db.config` 文件示例：

```json
{
    "host": "localhost",
    "port": 3306,
    "username": "root",
    "password": "your_password",
    "database": "your_database",
    "db_type": "mysql",
    "aliases": ["主库", "生产库"]
}
```

## 数据库客户端管理

客户端需先构造再注册到管理器，随后即可通过管理器按实例名执行 SQL。

### 注册客户端

```python
from baibao.db import rdb_mgr, RdbCfg
from baibao.db.rdb import MysqlClient

cfg = RdbCfg(host="localhost", port=3306, username="root",
             password="123456", database="test_db")

# 构造客户端并注册（MySQL/PostgreSQL 默认使用连接池模式）
rdb_mgr.register("my_db", MysqlClient(cfg))
```

SQLite 用法相同，且不依赖外部服务（文件库路径或 `:memory:` 内存库；内存库每次执行开关一个连接，跨调用要用文件库）：

```python
from baibao.db import rdb_mgr, RdbCfg
from baibao.db.rdb import SqliteClient

rdb_mgr.register("local", SqliteClient(RdbCfg(db_type="sqlite", database="demo.db")))
print(rdb_mgr.get_registered_names())   # ['local']
```

`register` 的第二个参数也可以直接传 `RdbCfg`，管理器按 `db_type` 自动选客户端类。客户端类注册表默认是空的（从 `.baibao/rdb.config` 首次加载配置时才自动注册三类内置客户端），不走配置文件时先显式注册类：

```python
from baibao.db import rdb_mgr, RdbCfg
from baibao.db.rdb import SqliteClient

rdb_mgr.register_client_class(SqliteClient)
rdb_mgr.register("auto", RdbCfg(db_type="sqlite", database="demo.db"))
```

可在构造客户端时自定义连接池参数：

```python
client = MysqlClient(
    cfg,
    use_pool=True,       # 是否使用连接池，默认 True
    mincached=1,         # 最小空闲连接数
    maxcached=10,        # 最大空闲连接数
    maxconnections=20,   # 最大总连接数
)
rdb_mgr.register("my_db", client)
```

#### 连接模式说明

**连接池模式（默认）**：适合高并发场景，线程安全
- 基于 DBUtils.PooledDB 实现
- 连接使用后归还到连接池，不会真正关闭
- 可配置最小/最大空闲连接数和最大总连接数

**单连接模式**：适合低并发或资源受限场景，非线程安全，仅限单线程使用
- 使用单个数据库连接
- 返回代理对象，防止调用方误关闭共享连接
- 连接的生命周期由客户端统一管理

```python
# 使用单连接模式
client = MysqlClient(cfg, use_pool=False)
rdb_mgr.register("my_db", client)
```

> SQLite 客户端（`SqliteClient`）基于 `pykunlun` 内置实现，采用 connect-per-call（每次执行开关一个连接），无连接池参数。

### 获取客户端

```python
from baibao.db import rdb_mgr, RdbCfg
from baibao.db.rdb import SqliteClient

rdb_mgr.register("my_db", SqliteClient(RdbCfg(db_type="sqlite", database="demo.db")))

# 获取指定实例名的客户端
client = rdb_mgr.get_client("my_db")

# 省略实例名时使用默认实例名 "default"
rdb_mgr.register("default", SqliteClient(RdbCfg(db_type="sqlite", database="demo.db")))
client = rdb_mgr.get_client()
```

### 移除客户端

```python
from baibao.db import rdb_mgr, RdbCfg
from baibao.db.rdb import SqliteClient

rdb_mgr.register("my_db", SqliteClient(RdbCfg(db_type="sqlite", database="demo.db")))

# 移除指定实例名的客户端
rdb_mgr.unregister("my_db")
```

> `unregister()` 仅把客户端从管理器中注销，不会自动关闭其底层连接池；如需释放资源，请对取出的客户端调用 `client.close()`。

### 查看已注册的实例名

```python
from baibao.db import rdb_mgr, RdbCfg
from baibao.db.rdb import SqliteClient

rdb_mgr.register("my_db", SqliteClient(RdbCfg(db_type="sqlite", database="demo.db")))
names = rdb_mgr.get_registered_names()   # ['my_db']
```

### 实例别名

实例名之外，还可以给实例配置**别名**（`RdbCfg` 的 `aliases` 字段，字符串数组）。别名只用于按名字查找实例，不会传给数据库驱动。

```python
from baibao.db import rdb_mgr, RdbCfg
from baibao.db.rdb import SqliteClient

cfg = RdbCfg(db_type="sqlite", database="demo.db",
             aliases=["开发库", "日常库"])
rdb_mgr.register("my_db", SqliteClient(cfg))

# 按实例名或别名获取客户端（query / execute / get_connection 同样都认）
client = rdb_mgr.get_client("my_db")
client = rdb_mgr.get_client("开发库")

# 查看「实例名 -> 别名列表」映射
alias_map = rdb_mgr.get_alias_map()   # {'my_db': ['开发库', '日常库']}
```

冲突规则：

- **实例名优先**：别名与任何已注册实例名相同时，跳过该别名并打 warning；
- 同一别名已被其他实例占用时，后注册的实例跳过该别名并打 warning（先注册的占着）；
- `register` / `unregister` 只认实例名（第一个参数），不做别名解析；`unregister` 会同时清掉该实例的别名。

命令行管理别名见本篇[命令行：rdb](#命令行rdb) 的 `alias` 子命令（写入 `.baibao/rdb.config`）。

## 执行 SQL 操作

注册客户端后，可直接通过 `rdb_mgr` 执行 SQL；通过 `name` 指定实例名，省略时作用于默认实例名 `"default"`。

### 执行写操作（INSERT/UPDATE/DELETE）

使用 `execute()` 方法执行写操作，自动提交事务：

```python
from baibao.db import rdb_mgr

# 插入数据
affected_rows = rdb_mgr.execute(
    "INSERT INTO users (name, email) VALUES (%s, %s)",
    params=("张三", "zhangsan@example.com"),
    name="my_db",
)
print(f"插入了 {affected_rows} 行")

# 更新数据
affected_rows = rdb_mgr.execute(
    "UPDATE users SET email = %s WHERE name = %s",
    params=("new_email@example.com", "张三"),
    name="my_db",
)

# 删除数据
affected_rows = rdb_mgr.execute(
    "DELETE FROM users WHERE name = %s",
    params=("张三",),
    name="my_db",
)
```

### 执行查询操作（SELECT）

使用 `query()` 方法执行查询，返回 `list[dict]`：

```python
from baibao.db import rdb_mgr

# 查询所有用户
users = rdb_mgr.query("SELECT * FROM users", name="my_db")
for user in users:
    print(user)  # {'id': 1, 'name': '张三', 'email': 'zhangsan@example.com'}

# 带参数的查询
users = rdb_mgr.query(
    "SELECT * FROM users WHERE name = %s",
    params=("张三",),
    name="my_db",
)

# 把 Decimal 转成 float（适用于金额等字段）：converters 按类型映射
import decimal

orders = rdb_mgr.query(
    "SELECT * FROM orders WHERE amount > %s",
    params=(100,),
    converters={decimal.Decimal: float},
    name="my_db",
)
```

> **占位符**：MySQL/PostgreSQL 使用 `%s`，SQLite 使用 `?`。

## 多数据源管理

支持同时管理多个数据库连接，按实例名区分：

```python
from baibao.db import rdb_mgr, RdbCfg
from baibao.db.rdb import MysqlClient

# 配置并注册主数据库
main_cfg = RdbCfg(
    host="localhost", port=3306, username="root",
    password="123456", database="main_db",
)
rdb_mgr.register("main", MysqlClient(main_cfg))

# 配置并注册日志数据库
log_cfg = RdbCfg(
    host="localhost", port=3306, username="root",
    password="123456", database="log_db",
)
rdb_mgr.register("log", MysqlClient(log_cfg))

# 使用指定数据源执行操作
users = rdb_mgr.query("SELECT * FROM users", name="main")
logs = rdb_mgr.query("SELECT * FROM access_logs", name="log")

# 在指定数据源执行写操作
rdb_mgr.execute(
    "INSERT INTO access_logs (user_id, action) VALUES (%s, %s)",
    params=(1, "login"),
    name="log",
)
```

## 完整示例

用 SQLite 文件库，全程不依赖外部服务；换 MySQL/PostgreSQL 只需改 `RdbCfg` 和占位符（`%s`）：

```python
from baibao.db import rdb_mgr, RdbCfg
from baibao.db.rdb import SqliteClient

def main():
    # 1. 配置并注册数据库客户端
    cfg = RdbCfg(db_type="sqlite", database="demo.db")
    rdb_mgr.register("test", SqliteClient(cfg))

    try:
        # 2. 创建表
        rdb_mgr.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT UNIQUE
            )
        """, name="test")

        # 3. 插入数据（SQLite 占位符是 ?；MySQL/PostgreSQL 用 %s）
        affected = rdb_mgr.execute(
            "INSERT INTO users (name, email) VALUES (?, ?)",
            params=("李四", "lisi@example.com"),
            name="test",
        )
        print(f"插入了 {affected} 条记录")

        # 4. 查询数据
        users = rdb_mgr.query(
            "SELECT * FROM users WHERE name = ?",
            params=("李四",),
            name="test",
        )
        print(f"查询到 {len(users)} 条记录")

        # 5. 更新数据
        rdb_mgr.execute(
            "UPDATE users SET email = ? WHERE name = ?",
            params=("new_email@example.com", "李四"),
            name="test",
        )

        # 6. 删除数据
        rdb_mgr.execute(
            "DELETE FROM users WHERE name = ?",
            params=("李四",),
            name="test",
        )

    except Exception as e:
        print(f"操作失败: {e}")

    finally:
        # 7. 释放资源并移除客户端
        client = rdb_mgr.get_client("test")
        client.close()
        rdb_mgr.unregister("test")

if __name__ == "__main__":
    main()
```

> 完整示例里的 `.execute()` / `.query()` 涉及真实数据库写入，文档检查器按配置跳过不实跑；用法与 `tests/` 下数据库相关用例一致。

## 注意事项

1. **参数化查询**：始终使用占位符（MySQL/PostgreSQL 为 `%s`，SQLite 为 `?`）配合 `params` 参数，避免 SQL 注入
2. **连接管理**：`execute()` 和 `query()` 方法会自动管理连接生命周期，无需手动关闭
3. **事务处理**：`execute()` 方法自动提交事务，异常时自动回滚
4. **配置文件**：可通过 `loadutil.load_dataclass_from_json_file(path, RdbCfg)` 从 JSON 文件加载配置
5. **字符集**：MySQL 默认使用 `utf8mb4` 字符集，支持完整的 Unicode 字符

## 错误处理

```python
from baibao.db import rdb_mgr

try:
    # 尝试执行数据库操作
    result = rdb_mgr.query("SELECT * FROM non_existent_table")
except ValueError as e:
    # 实例名（或别名）尚未注册时抛出 ValueError
    print(f"配置错误: {e}")
except Exception as e:
    print(f"数据库操作失败: {e}")
```

## 命令行：rdb

数据库操作命令，基于 `baibao.db.rdb` 的 `rdb_mgr`。子命令：`list`（列出已注册库，有别名的一并显示）、`query`（查询）、`execute`（写操作）、`alias`（管理实例别名，写入配置文件）。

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
