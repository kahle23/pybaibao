"""
PostgreSQL 备份/恢复服务，用 pg_dump 转储、用 psql 恢复。

继承 :class:`~pykunlun.db.RdbBackupService`，只写随数据库而异的几处：转储命令、恢复命令。
执行、压缩、临时文件和成败判断都在基类。

密码经 ``PGPASSWORD`` 环境变量传给两个程序，不出现在命令行上。
pg_dump 的输出没有完成标记，成败只看它的退出码。
"""

import os
from typing import ClassVar

from pykunlun.db import RdbBackupService, RdbCfg, RdbDumpOptions


def _check_cfg(cfg: RdbCfg) -> None:
    """
    检查备份和恢复都要的连接项，缺了就报错。

    Raises:
        ValueError: 地址、端口、用户名或库名没配时抛出。
    """
    required = (
        ("host", cfg.host),
        ("port", cfg.port),
        ("username", cfg.username),
        ("database", cfg.database),
    )
    missing = [name for name, value in required if not value]
    if missing:
        raise ValueError(f"PostgreSQL 配置缺了必填项: {', '.join(missing)}")


class PostgresqlBackupService(RdbBackupService):
    """PostgreSQL 备份/恢复服务，转储用 pg_dump，恢复用 psql。"""

    db_type = "postgresql"
    tool_name = "pg_dump"
    install_hints: ClassVar[dict[str, str]] = {
        "winget": "winget install PostgreSQL.PostgreSQL",
        "choco": "choco install postgresql",
        "brew": 'brew install libpq，再把它的 bin 目录加进 PATH：export PATH="/opt/homebrew/opt/libpq/bin:$PATH"',
        "apt-get": "sudo apt-get install postgresql-client",
        "dnf": "sudo dnf install postgresql",
        "yum": "sudo yum install postgresql",
        "windows": "从 https://www.postgresql.org/download/windows/ 下载安装包，"
        "安装时只勾选 Command Line Tools",
    }

    def _get_env(self, cfg: RdbCfg) -> dict[str, str] | None:
        """
        密码经环境变量 ``PGPASSWORD`` 传递；没配密码时不加。
        """
        if not cfg.password:
            return None
        env = os.environ.copy()
        env["PGPASSWORD"] = cfg.password
        return env

    def _build_dump_command(
        self, cfg: RdbCfg, options: RdbDumpOptions, work_dir: str
    ) -> list[str]:
        """
        构建转储命令，导出成纯文本的 SQL。

        Raises:
            ValueError: 配置缺必填项时抛出。
        """
        _check_cfg(cfg)
        cmd = [
            self.tool_name,
            f"--host={cfg.host}",
            f"--port={cfg.port}",
            f"--username={cfg.username}",
            f"--dbname={cfg.database}",
            "--no-password",
            "--format=plain",
        ]
        if options.schema_only:
            cmd.append("--schema-only")
        for table in options.tables or []:
            cmd.extend(["--table", table])
        for table in options.exclude_tables or []:
            cmd.extend(["--exclude-table", table])
        cmd.extend(options.extra_args)
        return cmd

    def _build_restore_command(self, cfg: RdbCfg, work_dir: str) -> list[str]:
        """
        构建恢复命令：psql 从标准输入读 SQL 执行，遇到报错就停下并以非 0 退出。

        Raises:
            ValueError: 配置缺必填项时抛出。
        """
        _check_cfg(cfg)
        return [
            "psql",
            f"--host={cfg.host}",
            f"--port={cfg.port}",
            f"--username={cfg.username}",
            f"--dbname={cfg.database}",
            "--no-password",
            "--quiet",
            "--set=ON_ERROR_STOP=1",
        ]
