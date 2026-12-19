"""
MySQL 备份/恢复服务，用 mysqldump 转储、用 mysql 客户端恢复。

继承 :class:`~pykunlun.db.RdbBackupService`，只写随数据库而异的几处：转储命令、恢复命令、
完成标记的检查。执行、压缩、临时文件和成败判断都在基类。

连接密码写进本次备份临时目录里的一个选项文件，经 ``--defaults-extra-file`` 交给 mysqldump，
不出现在命令行上，备份结束随临时目录删除。

转储默认只带只读账号能用的参数：一致性快照（``--single-transaction``）、逐行取数（``--quick``）、
二进制列写成十六进制（``--hex-blob``）、不导出表空间（``--no-tablespaces``），
并把单行大小的上限放到最大（``--max-allowed-packet``），表里有几十 MB 的大行也能导出。
触发器默认导出（账号有 TRIGGER 权限才导得出），存储过程、函数、事件默认不导出，
需要时经备份设置的 ``extra_args`` 追加（命令行上写 ``--extra-arg=--routines``）。
"""

import os
import re
import subprocess
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import ClassVar

from pykunlun.db import RdbBackupService, RdbCfg, RdbDumpOptions
from pykunlun.util import logutil

log = logutil.getLogger(__name__)

#: 没配字符集时用的字符集，任何字符集的表都能无损转成它。
DEFAULT_CHARSET = "utf8mb4"

#: 转储时一次能读出的最大一行。mysqldump 默认只认 24MB，表里有更大的行会直接报错；
#: 调到上限后，单行能有多大由服务器的 ``max_allowed_packet`` 决定。
MAX_ALLOWED_PACKET = "1G"

#: 转储正常结束时，输出末尾会写的一行标记。
DUMP_COMPLETED_MARK = b"-- Dump completed on"

#: 带上这些参数时，mysqldump 不写完成标记。
_NO_MARKER_ARGS = frozenset(
    {"--compact", "--skip-comments", "--xml", "-X", "--tab", "-T"}
)

#: 旧版客户端的版本输出形如 ``Ver 10.13 Distrib 5.7.44``，版本号跟在 Distrib 后面。
_VERSION_WITH_DISTRIB = re.compile(r"Distrib\s+(\d+)\.(\d+)")

#: MySQL 8 起的版本输出形如 ``Ver 8.0.36 for Win64``。
_VERSION_PLAIN = re.compile(r"Ver\s+(\d+)\.(\d+)\.\d+")


@dataclass(frozen=True)
class ClientVersion:
    """
    转储工具（mysqldump）自己的版本。

    Attributes:
        major: 主版本号。
        minor: 次版本号。
        mariadb: 是不是 MariaDB 自带的客户端。
    """

    major: int
    minor: int
    mariadb: bool

    def at_least(self, major: int, minor: int) -> bool:
        """
        判断版本是否不低于给定的版本。
        """
        return (self.major, self.minor) >= (major, minor)


def _parse_client_version(text: str) -> ClientVersion | None:
    """
    从 ``mysqldump --version`` 的输出里解析版本，认不出时返回 ``None``。
    """
    mariadb = "mariadb" in text.lower()
    matched = _VERSION_WITH_DISTRIB.search(text)
    if matched:
        return ClientVersion(int(matched[1]), int(matched[2]), mariadb)
    matched = _VERSION_PLAIN.search(text)
    if matched:
        return ClientVersion(int(matched[1]), int(matched[2]), mariadb)
    return None


@cache
def _client_version(tool: str) -> ClientVersion | None:
    """
    运行 ``tool --version`` 取客户端的版本；运行失败或认不出时返回 ``None``。

    每个程序路径只查一次，之后用缓存。
    """
    try:
        done = subprocess.run(
            [tool, "--version"], capture_output=True, timeout=30, check=False
        )
    except (OSError, subprocess.SubprocessError):
        log.warning("取 %s 的版本失败，按旧版客户端处理", tool)
        return None
    return _parse_client_version(done.stdout.decode("ascii", errors="replace"))


def _quote(value: str) -> str:
    """
    给选项文件里的取值加双引号，转义里面的反斜杠、双引号和换行。
    """
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _write_option_file(path: Path, cfg: RdbCfg) -> Path:
    """
    把连接信息写成 MySQL 客户端能读的选项文件，返回文件路径。

    文件一创建就只有本人可读。

    Args:
        path: 要写的文件，应放在本次备份的临时目录里。
        cfg: 数据库配置，端口没配时不写，客户端用它自己的默认值。

    Returns:
        写好的文件路径。
    """
    lines = ["[client]", f"host={cfg.host}"]
    if cfg.port:
        lines.append(f"port={cfg.port}")
    lines.append(f"user={_quote(cfg.username or '')}")
    if cfg.password:
        lines.append(f"password={_quote(cfg.password)}")
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        file.write("\n".join(lines) + "\n")
    return path


def _check_cfg(cfg: RdbCfg) -> None:
    """
    检查备份和恢复都要的连接项，缺了就报错。

    Raises:
        ValueError: 地址、用户名或库名没配时抛出。
    """
    required = (
        ("host", cfg.host),
        ("username", cfg.username),
        ("database", cfg.database),
    )
    missing = [name for name, value in required if not value]
    if missing:
        raise ValueError(f"MySQL 配置缺了必填项: {', '.join(missing)}")


def _table_name(name: str) -> str:
    """
    检查命令行上的表名：以 ``-`` 开头或带空白的话，会被 mysqldump 当成选项。

    Args:
        name: 表名。

    Returns:
        去掉首尾空白后的表名。

    Raises:
        ValueError: 表名的写法在命令行上会出问题时抛出。
    """
    name = name.strip()
    if not name or name.startswith("-") or any(char.isspace() for char in name):
        raise ValueError(f"表名不能为空、不能以 - 开头、也不能带空白: {name!r}")
    return name


def _marker_disabled(extra_args: list[str]) -> bool:
    """
    判断追加的参数里有没有让 mysqldump 不写完成标记的。
    """
    return any(arg.split("=", 1)[0] in _NO_MARKER_ARGS for arg in extra_args)


class MysqlBackupService(RdbBackupService):
    """MySQL 备份/恢复服务，转储用 mysqldump，恢复用 mysql。"""

    db_type = "mysql"
    tool_name = "mysqldump"
    install_hints: ClassVar[dict[str, str]] = {
        "winget": "winget install Oracle.MySQL",
        "choco": "choco install mysql",
        "brew": "brew install mysql-client，再把它的 bin 目录加进 PATH："
        'export PATH="/opt/homebrew/opt/mysql-client/bin:$PATH"',
        "apt-get": "sudo apt-get install mysql-client",
        "dnf": "sudo dnf install mysql",
        "yum": "sudo yum install mysql  # 装到的是 MariaDB 的客户端；"
        "要 MySQL 官方版，先装 mysql80-community-release 再装 mysql-community-client",
        "windows": "从 https://dev.mysql.com/downloads/mysql/ 下载 ZIP 压缩包，"
        "解压后把里面的 bin 目录加进 PATH",
    }

    def _build_dump_command(
        self, cfg: RdbCfg, options: RdbDumpOptions, work_dir: str
    ) -> list[str]:
        """
        构建转储命令：选项文件必须是第一个参数，其余参数按 mysqldump 的要求排列。

        Raises:
            ValueError: 配置缺必填项，或表名的写法有问题时抛出。
        """
        _check_cfg(cfg)
        option_file = _write_option_file(Path(work_dir) / "client.cnf", cfg)
        charset = cfg.charset or DEFAULT_CHARSET
        cmd = [
            self.tool_name,
            f"--defaults-extra-file={option_file}",
            "--single-transaction",
            "--quick",
            "--hex-blob",
            "--no-tablespaces",
            f"--max-allowed-packet={MAX_ALLOWED_PACKET}",
            f"--default-character-set={charset}",
        ]

        # 因客户端版本而异的两个参数，MariaDB 的客户端都不认识，不能加
        version = _client_version(self._resolve_tool() or self.tool_name)
        if version is not None and not version.mariadb:
            # MySQL 8 的客户端默认会去查 5.7 里没有的 COLUMN_STATISTICS 表，查不到直接报错
            if version.at_least(8, 0):
                cmd.append("--column-statistics=0")
            # 不把 GTID 写进备份，否则恢复到另一台没开 GTID 的服务器上会失败
            cmd.append("--set-gtid-purged=OFF")

        if options.schema_only:
            cmd.append("--no-data")
        for table in options.exclude_tables or []:
            cmd.append(f"--ignore-table={cfg.database}.{_table_name(table)}")
        cmd.append(cfg.database or "")
        excluded = set(options.exclude_tables or [])
        for table in options.tables or []:
            if table not in excluded:
                cmd.append(_table_name(table))
        cmd.extend(options.extra_args)
        return cmd

    def _is_dump_complete(self, tail: bytes, options: RdbDumpOptions) -> bool:
        """
        转储输出的末尾要有完成标记；追加的参数让 mysqldump 不写标记时，只看退出码。
        """
        if _marker_disabled(options.extra_args):
            return True
        return DUMP_COMPLETED_MARK in tail

    def _build_restore_command(self, cfg: RdbCfg, work_dir: str) -> list[str]:
        """
        构建恢复命令：mysql 客户端从标准输入读 SQL 执行，选项文件同样是第一个参数。

        Raises:
            ValueError: 配置缺必填项时抛出。
        """
        _check_cfg(cfg)
        option_file = _write_option_file(Path(work_dir) / "client.cnf", cfg)
        charset = cfg.charset or DEFAULT_CHARSET
        return [
            "mysql",
            f"--defaults-extra-file={option_file}",
            f"--default-character-set={charset}",
            cfg.database or "",
        ]
