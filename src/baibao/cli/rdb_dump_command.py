"""
rdb_dump 命令 - 数据库备份（转储）。

把一个实例的数据库转储成 SQL，边转储边压缩，写成一个备份文件。手动运维和程序都调它，
比如 Java 后端起一个进程执行这条命令，等进程结束，再看备份文件在不在。

备份怎么做（备哪些表、压缩格式、超时）有三处来源，优先级从高到低：命令行参数 >
实例配置里的 ``dump_options`` > 内置默认值。

给程序的约定：

  - 退出码：成功 0，失败 1。参数写错时没有结果文件，看退出码和屏幕上的报错。
  - 成功时 stdout 只有一行，是备份文件的路径；日志和进度都走 stderr。
  - ``--result-file`` 指定的 JSON 文件在成功和失败时都会写，字段同
    :class:`pykunlun.db.rdb.backup.RdbBackupResult`。
  - 备份文件先写成 ``文件名.part``，全部检查通过才改成正式文件名，所以正式的备份文件存在就等于备份完整。
"""

import argparse
import json
import re
from pathlib import Path
from typing import Any, cast

from pykunlun.cli import CliContext, Command
from pykunlun.db import RdbBackupResult, RdbCfg, RdbDumpOptions, RdbDumpProgress
from pykunlun.db.rdb import compress
from pykunlun.util import fileutil, fmtutil, logutil

from baibao.db.rdb import rdb_mgr

log = logutil.getLogger(__name__)

#: 默认的配置文件路径，文件存在才读。
DEFAULT_CONFIG_FILE = "./db.config"
#: 默认的备份输出目录。
DEFAULT_OUTPUT_DIR = "./backups"
#: 两条进度日志之间至少隔多少秒。
PROGRESS_LOG_INTERVAL_SECONDS = 30


def _split_names(text: str | None) -> list[str] | None:
    """
    把逗号分隔的表名拆成列表；没给时返回 ``None``，表示"没有指定"。
    """
    if not text:
        return None
    names = [item.strip() for item in text.split(",") if item.strip()]
    return names or None


def _file_stem(database: str) -> str:
    """
    把库名变成能放进备份文件名的片段。

    对文件型数据库（如 SQLite）库名是一个路径，只取文件名、去掉后缀；
    剩下的字符里只留字母、数字、下划线、点和中划线，别的都换成下划线。

    Args:
        database: 库名。

    Returns:
        可以放进文件名的片段；整理完是空串时为 ``"db"``。
    """
    cleaned = re.sub(r"[^\w.-]+", "_", Path(database).stem)
    return cleaned or "db"


def _read_config_file(config_file: str, config_name: str) -> dict[str, Any]:
    """
    读配置文件，返回要用的那个实例的配置。

    文件可以是一个实例的写法（整个文件是一个 JSON 对象），也可以像 ``rdb.config``
    那样按实例名分组，这时取 ``config_name`` 对应的那一个。

    Raises:
        ValueError: 文件不是 JSON 对象，或者按实例名分组却没有要找的实例时抛出。
    """
    content: object = json.loads(Path(config_file).read_text(encoding="utf-8"))
    if not isinstance(content, dict):
        raise ValueError("文件内容不是 JSON 对象")  # noqa: TRY004
    data = cast("dict[str, Any]", content)
    if data and all(isinstance(value, dict) for value in data.values()):
        if config_name not in data:
            raise ValueError(f"文件按实例名分组，但没有名为 {config_name!r} 的实例")
        return cast("dict[str, Any]", data[config_name])
    return data


def _load_config(config_name: str, config_file: str) -> RdbCfg | None:
    """
    加载数据库配置：配置文件存在就读文件，否则按实例名取已注册实例的配置。

    取已注册实例时会触发 ``.baibao/rdb.config`` 的加载（先找当前目录，再找用户目录）。

    Args:
        config_name: 实例名。
        config_file: 配置文件路径。

    Returns:
        数据库配置；找不到或读不了时为 ``None``，原因已打进日志。
    """
    if Path(config_file).is_file():
        try:
            return RdbCfg(**_read_config_file(config_file, config_name))
        except (OSError, ValueError, TypeError) as e:
            log.error("读配置文件失败: %s（%s）", e, config_file)
            return None

    try:
        name = config_name if config_name != "default" else None
        return rdb_mgr.get_client(name).cfg
    except ValueError as e:
        log.error(
            "找不到数据库配置: 配置名=%s，配置文件=%s（%s）",
            config_name,
            config_file,
            e,
        )
        return None


def _merge_options(cfg: RdbCfg, ns: argparse.Namespace) -> RdbDumpOptions:
    """
    把命令行参数合到实例配置的备份设置上：命令行写了的才覆盖，没写的保持原样。

    Raises:
        ValueError: 实例配置里的 ``dump_options`` 写错了时抛出。
    """
    options = RdbDumpOptions.from_cfg(cfg)
    compress = ns.compress or ("none" if ns.no_compress else None)
    merged = options.overridden(
        tables=_split_names(ns.tables),
        exclude_tables=_split_names(ns.exclude_tables),
        schema_only=True if ns.schema_only else None,
        compress=compress,
        timeout=ns.timeout,
    )
    merged.extra_args = [*merged.extra_args, *ns.extra_arg]
    return merged


def _write_result(result_file: str, result: RdbBackupResult) -> bool:
    """
    把备份结果写成 JSON 文件。

    Args:
        result_file: 结果文件路径，空串表示调用方没有要。
        result: 备份结果。

    Returns:
        写成功或调用方没有要结果文件时为 ``True``。
    """
    if not result_file:
        return True
    try:
        path = Path(result_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as e:
        log.error("结果文件写不进去: %s（%s）", e, result_file)
        return False
    return True


class _ProgressLogger:
    """
    把备份进度隔一段时间打到日志，免得长时间的备份看着像卡住了。
    """

    def __init__(self, interval: int = PROGRESS_LOG_INTERVAL_SECONDS) -> None:
        self._interval = interval
        self._last_logged = 0.0

    def report(self, progress: RdbDumpProgress) -> None:
        """
        距上一条进度日志满 ``interval`` 秒才再打一条。
        """
        if progress.elapsed_seconds - self._last_logged < self._interval:
            return
        self._last_logged = progress.elapsed_seconds
        log.info(
            "备份进行中: 已转储 %s，用时 %d 秒",
            fmtutil.format_bytes(progress.raw_size),
            int(progress.elapsed_seconds),
        )


class RdbDumpCommand(Command):
    """数据库备份（转储）命令。"""

    @property
    def name(self) -> str:
        return "rdb_dump"

    @property
    def description(self) -> str:
        return "数据库备份（转储）"

    @property
    def usage(self) -> str:
        supported = ", ".join(rdb_mgr.get_registered_backup_types())
        return (
            f"python -m baibao rdb_dump [选项]        （支持: {supported}）\n"
            "\n"
            "选项:\n"
            "  -c, --config NAME         实例名（默认: default，从 .baibao/rdb.config 取）\n"
            f"  -f, --config-file PATH    配置文件路径（默认: {DEFAULT_CONFIG_FILE}，文件存在才读）\n"
            f"  -o, --output DIR          备份输出目录（默认: {DEFAULT_OUTPUT_DIR}）\n"
            "  -O, --output-file PATH    备份文件的确切路径（写了就不再用 -o）\n"
            "  --tables TABLES           只备份这些表（逗号分隔）\n"
            "  --exclude-tables TABLES   不备份这些表（逗号分隔）\n"
            "  --schema-only             只备份结构，不备份数据\n"
            "  --compress FORMAT         压缩格式: none / gz / xz / 7z"
            "（默认取实例配置，没配置是 gz）\n"
            "  --no-compress             不压缩，等同于 --compress none\n"
            "  --timeout SECONDS         转储的超时秒数（默认取实例配置，没配置是 3600）\n"
            "  --extra-arg ARG           追加给转储命令的参数，可以写多次，排在内置参数之后；"
            "以 - 开头的写成 --extra-arg=--compact\n"
            "  --result-file PATH        把结果写成 JSON 到这个文件，成功和失败都会写\n"
            "  --verbose                 显示详细输出（命令和环境变量，密码已打码）\n"
            "  -h, --help                显示帮助信息\n"
            "\n"
            "例子:\n"
            "  python -m baibao rdb_dump -c pre\n"
            "  python -m baibao rdb_dump -c pre --compress 7z --exclude-tables base_op_log,base_change_log\n"
            "  python -m baibao rdb_dump -c prod -O /data/db-backup/core_serv.sql.7z"
            " --result-file /data/db-backup/result.json"
        )

    def _build_parser(self) -> argparse.ArgumentParser:
        """
        构建参数解析器。
        """
        parser = argparse.ArgumentParser(
            prog=f"python -m baibao {self.name}",
            description=self.description,
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        parser.add_argument(
            "-c", "--config", default="default", help="实例名（默认: default）"
        )
        parser.add_argument(
            "-f",
            "--config-file",
            default=DEFAULT_CONFIG_FILE,
            help="配置文件路径（文件存在才读）",
        )
        parser.add_argument(
            "-o", "--output", default=DEFAULT_OUTPUT_DIR, help="备份输出目录"
        )
        parser.add_argument(
            "-O", "--output-file", default="", help="备份文件的确切路径"
        )
        parser.add_argument("--tables", default=None, help="只备份这些表（逗号分隔）")
        parser.add_argument(
            "--exclude-tables", default=None, help="不备份这些表（逗号分隔）"
        )
        parser.add_argument(
            "--schema-only", action="store_true", help="只备份结构，不备份数据"
        )
        parser.add_argument(
            "--compress",
            choices=list(compress.COMPRESS_FORMATS),
            default=None,
            help="压缩格式（默认取实例配置，没配置是 gz）",
        )
        parser.add_argument(
            "--no-compress", action="store_true", help="不压缩，等同于 --compress none"
        )
        parser.add_argument("--timeout", type=int, default=None, help="转储的超时秒数")
        parser.add_argument(
            "--extra-arg",
            action="append",
            default=[],
            metavar="ARG",
            help="追加给转储命令的参数，可以写多次；参数本身以 - 开头时写成 --extra-arg=--compact",
        )
        parser.add_argument(
            "--result-file", default="", help="把结果写成 JSON 到这个文件"
        )
        parser.add_argument("--verbose", action="store_true", help="显示详细输出")
        return parser

    def execute(self, ctx: CliContext) -> Any:
        """
        执行备份：解析参数 → 取配置 → 合并备份设置 → 备份 → 写结果文件。
        """
        args = ctx.current_args
        if "-h" in args or "--help" in args:
            self.show_usage()
            return True
        try:
            ns = self._build_parser().parse_args(args)
        except SystemExit:
            # 参数写错：argparse 已经把原因打到屏幕上了
            return False

        cfg = _load_config(ns.config, ns.config_file)
        if cfg is None:
            return False
        if not cfg.db_type or not cfg.database:
            return self._fail(
                ns.result_file, "配置缺少必填项 db_type / database，无法备份"
            )
        try:
            options = _merge_options(cfg, ns)
        except ValueError as e:
            return self._fail(ns.result_file, str(e))

        if ns.output_file:
            output_path = Path(ns.output_file).resolve()
        else:
            filename = fileutil.timestamped_filename(
                [cfg.db_type, _file_stem(cfg.database)],
                f"sql{compress.compress_suffix(options.compress)}",
            )
            output_path = Path(ns.output).resolve() / filename

        log.info(
            "开始备份: %s 库（实例 %s，%s，压缩格式 %s）",
            cfg.database,
            ns.config,
            cfg.db_type,
            options.compress,
        )
        try:
            result = rdb_mgr.dump(
                cfg,
                str(output_path),
                options=options,
                verbose=ns.verbose,
                on_progress=_ProgressLogger().report,
            )
        except ValueError as e:
            return self._fail(ns.result_file, str(e))

        written = _write_result(ns.result_file, result)
        if result.success:
            log.info(
                "备份成功: %s（文件 %s，转储 %s，用时 %.1f 秒）",
                result.output_path,
                fmtutil.format_bytes(result.file_size),
                fmtutil.format_bytes(result.raw_size),
                result.duration,
            )
            if not written:
                return False
            ctx.print_delim()
            print(result.output_path)
            ctx.print_delim()
            return True
        log.error("备份失败: %s", result.error_message)
        return False

    @staticmethod
    def _fail(result_file: str, message: str) -> bool:
        """
        报告失败：打日志，要了结果文件的话也写上原因。
        """
        log.error("备份失败: %s", message)
        _write_result(result_file, RdbBackupResult(False, error_message=message))
        return False
