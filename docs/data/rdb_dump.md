# rdb_dump 命令行工具

> 数据库备份（转储）：把一个实例的库导出成 SQL，边导出边压缩，写成一个备份文件。
> 手动运维时直接执行；Java 后端也可以起一个进程执行它，等进程结束，再看备份文件在不在。

```bash
python -m baibao rdb_dump [选项]
```

## 先看这三点

- **正式的备份文件存在，就等于备份完整。** 备份先写成 `文件名.part`，转储工具和压缩工具都正常结束、输出末尾有完成标记（MySQL 才有），才改成正式文件名。任何一步出错都会删掉 `.part`，输出位置上已有的旧备份也不会被动到。
- **密码不出现在命令行上。** MySQL 的连接信息写进本次备份临时目录里的一个选项文件，备份结束随目录删除，用 `ps` 看不到密码。
- **备份怎么做，命令行参数最优先。** 备哪些表、压缩格式、超时这类设置有三处来源，优先级从高到低：命令行参数 > 实例配置里的 `dump_options` > 内置默认值。

## 常用写法

```bash
# 按实例名备份，其余设置取实例配置或默认值，文件写到 ./backups
python -m baibao rdb_dump -c pre

# 排除两张日志表，用 7z 压缩
python -m baibao rdb_dump -c pre --compress 7z --exclude-tables base_op_log,base_change_log

# 指定输出文件，并把结果写成 JSON
python -m baibao rdb_dump -c prod --compress 7z -O /data/db-backup/core_serv.sql.7z --result-file /data/db-backup/result.json
```

## 选项

| 选项 | 默认值 | 说明 |
|------|--------|------|
| `-c, --config NAME` | `default` | 实例名，连接信息从 `.baibao/rdb.config` 取 |
| `-f, --config-file PATH` | `./db.config` | 配置文件路径，文件存在才读。可以只有一个实例的写法（整个文件是一个 JSON 对象），也可以像 `rdb.config` 那样按实例名分组，这时配合 `-c` 选实例 |
| `-o, --output DIR` | `./backups` | 备份输出目录 |
| `-O, --output-file PATH` | 无 | 备份文件的确切路径，写了就不再用 `-o` |
| `--tables TABLES` | 全部表 | 只备份这些表，逗号分隔 |
| `--exclude-tables TABLES` | 不排除 | 不备份这些表，逗号分隔。同一张表既在这里又在 `--tables` 里时，以排除为准 |
| `--schema-only` | 关 | 只备份结构，不备份数据 |
| `--compress FORMAT` | `gz` | 压缩格式：`none`（不压缩）、`gz`、`xz`、`7z` |
| `--no-compress` | 关 | 不压缩，等同于 `--compress none` |
| `--timeout SECONDS` | `3600` | 转储的超时秒数。到时间转储还没结束，进程会被结束，按失败处理 |
| `--extra-arg ARG` | 无 | 追加给转储工具的参数，可以写多次，排在内置参数之后。以 `-` 开头的要写成 `--extra-arg=--compact` |
| `--result-file PATH` | 无 | 把结果写成 JSON 到这个文件，成功和失败都会写 |
| `--verbose` | 关 | 显示转储命令和环境变量（密码已打码） |

没写 `-O` 时，备份文件名是 `数据库类型_库名_年月日_时分秒.sql` 加压缩后缀，例如 `mysql_core_serv_20261220_030000.sql.gz`。

## 实例配置里写默认设置

`.baibao/rdb.config` 里每个实例可以多一个 `dump_options` 字段，写这个实例备份时的默认设置。不写就全部用内置默认值。

```json
{
  "pre": {
    "db_type": "mysql", "host": "db.example.com", "port": 3306,
    "username": "backup", "password": "******", "database": "core_serv",
    "dump_options": {
      "compress": "7z",
      "exclude_tables": ["base_op_log", "base_change_log"],
      "timeout": 7200
    }
  }
}
```

`dump_options` 的字段：

| 字段 | 默认值 | 说明 |
|------|--------|------|
| `tables` | 不限 | 只备份的表，字符串数组 |
| `exclude_tables` | 不排除 | 不备份的表，字符串数组 |
| `schema_only` | `false` | 只备份结构 |
| `compress` | `gz` | 压缩格式 |
| `timeout` | `3600` | 超时秒数 |
| `extra_args` | 空 | 追加给转储工具的参数，字符串数组 |

字段名写错、取值的类型不对时，命令直接报错退出，不会悄悄按默认值备份。想排除的大表没被排除，比当场报错更难发现。

## 给程序调用

| 项目 | 约定 |
|------|------|
| 退出码 | 成功 0，失败 1。参数写错时也是失败，这时没有结果文件，原因在屏幕上 |
| stdout | 成功时只有一行，是备份文件的路径；失败时没有输出 |
| stderr | 日志。备份超过 30 秒后，每 30 秒有一行进度：已经转储了多少、用了多少秒 |
| 结果文件 | `--result-file` 指定的 JSON 文件，成功和失败都会写 |

结果文件的内容：

```json
{
  "success": true,
  "output_path": "/data/db-backup/core_serv.sql.7z",
  "file_size": 115343360,
  "error_message": "",
  "raw_size": 1468006400,
  "duration": 412.5
}
```

| 字段 | 说明 |
|------|------|
| `success` | 是否成功 |
| `output_path` | 备份文件路径；失败时是空串 |
| `file_size` | 备份文件的大小，单位字节 |
| `error_message` | 失败原因；成功时是空串。转储工具自己的报错原文也在里面 |
| `raw_size` | 转储出来的 SQL 没压缩时的大小，单位字节 |
| `duration` | 用时，单位秒 |

调用方的判断顺序：进程退出码是 0 → 结果文件里 `success` 是 true → 备份文件在。只看备份文件在不在也可以，因为正式文件存在就等于备份完整。

## 工具没装时

命令开始前先检查要用的程序。缺了就退出，按本机的包管理器给出一条安装命令，不会自动安装。

| 程序 | 什么时候要用 | 安装命令 |
|------|-------------|---------|
| `mysqldump` | 备份 MySQL | RHEL / CentOS：`sudo yum install mysql`（装到的是 MariaDB 的客户端；要 MySQL 官方版，先装 `mysql80-community-release`，再装 `mysql-community-client`）<br>Debian / Ubuntu：`sudo apt-get install mysql-client`<br>macOS：`brew install mysql-client`，再把它的 `bin` 目录加进 PATH<br>Windows：从 <https://dev.mysql.com/downloads/mysql/> 下载 ZIP 压缩包，解压后把 `bin` 目录加进 PATH |
| `7z` | `--compress 7z` | RHEL / CentOS：`sudo yum install p7zip p7zip-plugins`<br>Debian / Ubuntu：`sudo apt-get install p7zip-full`<br>macOS：`brew install p7zip`<br>Windows：从 <https://www.7-zip.org/download.html> 下载安装 |

`gz` 和 `xz` 两种格式用 Python 自带的能力压缩，不需要额外的程序。

## 压缩格式怎么选

| 格式 | 文件后缀 | 需要的程序 | 什么时候用 |
|------|---------|-----------|-----------|
| `none` | `.sql` | 无 | 想直接看 SQL，或者后面还有别的处理 |
| `gz` | `.sql.gz` | 无 | 默认值。压缩快 |
| `xz` | `.sql.xz` | 无 | 文件比 `gz` 小，压缩耗时更长 |
| `7z` | `.sql.7z` | 7z | 大的库想少占空间。文件比 `gz` 小，压缩耗时更长 |

恢复时不用告诉程序压缩格式，按文件后缀自动识别。

## MySQL 默认导出什么

mysqldump 默认带这几个参数，只读账号就能跑：

| 参数 | 作用 |
|------|------|
| `--single-transaction` | 在一个一致性快照里导出，导出期间不锁表，别的程序照常读写 |
| `--quick` | 一行一行地取，不在内存里攒整张表 |
| `--hex-blob` | 二进制列写成十六进制，避免导出后损坏 |
| `--no-tablespaces` | 不导出表空间信息，这样不需要 PROCESS 权限 |
| `--max-allowed-packet=1G` | 单行能读出的最大大小。mysqldump 默认只认 24MB，表里有一行超过就会报错、备份失败。调成上限后，单行能有多大由服务器的 `max_allowed_packet` 决定 |
| `--set-gtid-purged=OFF` | 备份里不写 GTID，这样能恢复到没开 GTID 的服务器上 |

- 表的触发器默认导出，账号要有 TRIGGER 权限才导得出。存储过程、函数、事件默认不导出，需要时加 `--extra-arg=--routines`。
- MySQL 8.0 的客户端连 5.7 的库，默认会报 `Unknown table 'COLUMN_STATISTICS'`。命令会先看客户端的版本，是 8.0 就自动加上 `--column-statistics=0`。
- 字符集默认 `utf8mb4`，实例配置里写了 `charset` 就用配置里的。
- MySQL 8.0 的客户端、MariaDB 的客户端、5.7 的客户端，命令会按版本调整参数。MariaDB 的客户端不认识 `--set-gtid-purged` 和 `--column-statistics`，不会加。

## 已知限制

- 这条命令只管备份。恢复只有 Python 接口（`rdb_mgr.restore`），没有对应的命令行。
- 恢复到哪台服务器，那台服务器的 `max_allowed_packet` 要不小于备份里最大的一条语句，否则导入到那里会报错。二进制列在备份里是十六进制，占的字节是原来的两倍。MySQL 5.7 新装后默认只有 4MB，导入前先用 `SHOW VARIABLES LIKE 'max_allowed_packet'` 看一眼目标服务器的取值。
- 进程被强制结束（`kill -9`、断电）时会留下 `.part` 文件，不会有正式的备份文件。看到 `.part` 就是上一次没做完，可以直接删。
- 同一个输出路径不能让两个备份同时写。
- `--compact`、`--skip-comments`、`--xml` 这类参数会让 mysqldump 不写完成标记，这时成败只看退出码。
- 转储过程中如果有人改表结构（DDL），一致性快照会被破坏，备份可能出错或者数据不一致。尽量选没人改表的时间备份。
