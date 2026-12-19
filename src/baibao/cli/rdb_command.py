"""
数据库操作命令 - 提供 SQL 查询、SQL 执行、列出已注册数据库等功能。
"""

import argparse
import copy
import csv
import io
import json
import os
import re
import sys
import tempfile
from datetime import date, datetime, time
from typing import Any, cast

from pykunlun.cli import CliContext, Command
from pykunlun.util import ResolveType, logutil, pathutil

from baibao.db.rdb import rdb_mgr

log = logutil.getLogger(__name__)

#: rdb 配置文件的相对路径（与配置加载器一致：先当前工作目录，再用户主目录）
_RDB_CONFIG_RELPATH = ".baibao/rdb.config"


def _read_text_source(path: str | None) -> str | None:
    """从文件或 stdin 读取文本（SQL），绕开命令行 shell 引号转义问题。

    供 ``--sql-file`` 使用：含双引号/特殊字符/超长的 SQL 在 Windows PowerShell 等
    shell 下经 argv 传递时易被 CRT 剥离（解析发生在 Python 运行之前），改走文件/stdin 可靠。

    - ``path`` 为 None/空：返回 None（调用方按原参数处理）。
    - ``path == '-'``：读取 stdin 全文。
    - 其它：按 UTF-8（容忍 BOM）读取文件全文，原样返回（不去除换行）。
    """
    if not path:
        return None
    if path == "-":
        return sys.stdin.read()
    with open(path, encoding="utf-8-sig") as f:
        return f.read()


class _CustomEncoder(json.JSONEncoder):
    """自定义 JSON 编码器，处理日期时间类型。"""

    def default(self, o: Any) -> Any:
        if isinstance(o, (datetime, date, time)):
            return o.isoformat()
        return super().default(o)


class RdbCommand(Command):
    """
    数据库操作命令。

    支持子命令：
    - list: 列出已注册的数据库名称（含别名）
    - query: 执行 SQL 查询并显示结果
    - execute: 执行 SQL 语句（INSERT/UPDATE/DELETE/DDL）
    - alias: 管理实例别名（add/remove），写入 .baibao/rdb.config
    """

    @property
    def name(self) -> str:
        return "rdb"

    @property
    def abbr(self) -> str:
        return "r"

    @property
    def description(self) -> str:
        return "数据库操作（查询/执行/列出数据库/管理别名）"

    @property
    def usage(self) -> str:
        return (
            "python -m baibao rdb <子命令> [选项]\n"
            "\n"
            "子命令:\n"
            "  list                                         列出已注册的数据库名称（含别名）\n"
            "  query   --sql SQL | --sql-file PATH [--db=NAME] [--format=FORMAT]  执行 SQL 查询\n"
            "  execute --sql SQL | --sql-file PATH [--db=NAME]                    执行 SQL 语句（写操作）\n"
            "  alias   add <实例名> <别名> [<别名>...]       给实例添加别名（写入配置文件）\n"
            "  alias   remove <实例名> <别名> [<别名>...]    移除实例的别名（写入配置文件）\n"
            "\n"
            "选项:\n"
            "  --db     NAME   指定数据库实例名或别名（默认: default）\n"
            "  --sql    SQL    内联 SQL（与 --sql-file 二选一；含双引号时改用 --sql-file）\n"
            "  --sql-file PATH 从 UTF-8 文件读取 SQL（传 - 读 stdin）；含引号/特殊字符/超长 SQL 用此项\n"
            "  --format FORMAT 输出格式: json|jsonl|csv|table（默认: jsonl）\n"
            "  --delim  STR    结果分隔符：设则用其在 stdout 结果前后各占一行包裹，\n"
            "                  便于在夹杂日志时精准截取（由调用方保证唯一）\n"
            "  -h, --help      显示帮助信息"
        )

    def execute(self, ctx: CliContext) -> Any:
        args = ctx.current_args
        if not args:
            self.show_usage()
            return False

        subcommand = args[0]
        subcommand_args = args[1:]

        if subcommand == "list":
            return self._list_databases(ctx)
        elif subcommand == "query":
            return self._execute_query(ctx, subcommand_args)
        elif subcommand == "execute":
            return self._execute_sql(subcommand_args)
        elif subcommand == "alias":
            return self._alias_command(ctx, subcommand_args)
        elif subcommand in ("-h", "--help"):
            self.show_usage()
            return True
        else:
            log.error(f"未知子命令: {subcommand}")
            self.show_usage()
            return False

    def _list_databases(self, ctx: CliContext) -> bool:
        """列出已注册的数据库名称及别名。"""
        loader = rdb_mgr.get_config_loader()
        if loader:
            loader(rdb_mgr, "")
        names = rdb_mgr.get_registered_names()
        if not names:
            log.info("没有已注册的数据库")
            return True

        alias_map = rdb_mgr.get_alias_map()
        ctx.print_delim()
        print("已注册的数据库:")
        for name in sorted(names):
            aliases = alias_map.get(name) or []
            if aliases:
                print(f"  - {name}    别名: {'、'.join(aliases)}")
            else:
                print(f"  - {name}")
        ctx.print_delim()
        return True

    def _parse_query_args(self, args: list[str]) -> argparse.Namespace:
        """解析 query 子命令参数。"""
        parser = argparse.ArgumentParser(
            prog="python -m baibao rdb query",
            description="执行 SQL 查询",
        )
        sql_group = parser.add_mutually_exclusive_group(required=True)
        sql_group.add_argument(
            "--sql",
            dest="sql",
            default=None,
            help="内联 SQL（含双引号时仍会被 shell argv 剥离，请改用 --sql-file）",
        )
        sql_group.add_argument(
            "--sql-file",
            dest="sql_file",
            default=None,
            help="从 UTF-8 文件读取 SQL（传 - 读 stdin），适合含引号/特殊字符/超长 SQL",
        )
        parser.add_argument("--db", default=None, help="数据库实例名或别名（默认: default）")
        parser.add_argument(
            "--format",
            choices=["json", "jsonl", "csv", "table"],
            default="jsonl",
            help="输出格式（默认: jsonl）",
        )
        ns = parser.parse_args(args)
        # 互斥必填组保证恰好一个；--sql-file 时走文件/stdin
        ns.sql = ns.sql if ns.sql is not None else _read_text_source(ns.sql_file)
        return ns

    def _parse_execute_args(self, args: list[str]) -> argparse.Namespace:
        """解析 execute 子命令参数。"""
        parser = argparse.ArgumentParser(
            prog="python -m baibao rdb execute",
            description="执行 SQL 语句（写操作）",
        )
        sql_group = parser.add_mutually_exclusive_group(required=True)
        sql_group.add_argument(
            "--sql",
            dest="sql",
            default=None,
            help="内联 SQL（含双引号时仍会被 shell argv 剥离，请改用 --sql-file）",
        )
        sql_group.add_argument(
            "--sql-file",
            dest="sql_file",
            default=None,
            help="从 UTF-8 文件读取 SQL（传 - 读 stdin），适合含引号/特殊字符/超长 SQL",
        )
        parser.add_argument("--db", default=None, help="数据库实例名或别名（默认: default）")
        ns = parser.parse_args(args)
        ns.sql = ns.sql if ns.sql is not None else _read_text_source(ns.sql_file)
        return ns

    def _execute_query(self, ctx: CliContext, args: list[str]) -> bool:
        """执行 SQL 查询。"""
        try:
            ns = self._parse_query_args(args)
        except SystemExit:
            return False

        try:
            db_name = ns.db if ns.db else None
            log.info(f"执行查询: {ns.sql}")
            result = rdb_mgr.query(ns.sql, name=db_name)

            if not result:
                log.info("查询结果为空")
                return True

            ctx.print_delim()
            self._display_result(result, ns.format)
            ctx.print_delim()
            return True
        except Exception as e:
            log.error(f"查询失败: {e}")
            return False

    def _execute_sql(self, args: list[str]) -> bool:
        """执行 SQL 语句（写操作）。"""
        try:
            ns = self._parse_execute_args(args)
        except SystemExit:
            return False

        try:
            db_name = ns.db if ns.db else None
            log.info(f"执行 SQL: {ns.sql}")
            affected_rows = rdb_mgr.execute(ns.sql, name=db_name)
            log.info(f"执行成功，受影响行数: {affected_rows}")
            return True
        except Exception as e:
            log.error(f"执行失败: {e}")
            return False

    # region ======== alias 子命令（管理实例别名，写 .baibao/rdb.config） ========
    def _alias_command(self, ctx: CliContext, args: list[str]) -> bool:
        """管理实例别名：``rdb alias add|remove <实例名> <别名> [<别名>...]``。

        定位配置文件的顺序与配置加载器一致（先当前工作目录、再用户主目录），
        改先找到的那个；校验不过或实例不存在时报错且不改文件。
        输出只描述做了什么，绝不打印文件内容（内含密码）。
        """
        if not args or args[0] not in ("add", "remove"):
            log.error("用法: python -m baibao rdb alias add|remove <实例名> <别名> [<别名>...]")
            return False
        action = args[0]
        rest = args[1:]
        if len(rest) < 2:
            log.error(f"rdb alias {action} 需要 <实例名> 和至少一个 <别名>")
            return False
        instance_name, raw_aliases = rest[0], rest[1:]

        config_path = self._locate_config_file()
        if config_path is None:
            log.error(f"未找到配置文件 {_RDB_CONFIG_RELPATH}（已尝试当前目录与用户主目录）")
            return False

        try:
            # newline=''：保留原行尾（CRLF 不被转换），改写时才能原样保留
            with open(config_path, encoding="utf-8-sig", newline="") as f:
                text = f.read()
            config: dict[str, Any] = json.loads(text)
        except (OSError, ValueError) as e:
            log.error(f"读取配置文件失败: {e}")
            return False

        if instance_name not in config:
            existing = "、".join(config.keys()) or "（无）"
            log.error(f"实例 '{instance_name}' 不存在于配置文件，已有实例: {existing}")
            return False
        if not isinstance(config[instance_name], dict):
            log.error(f"实例 '{instance_name}' 的配置不是 JSON 对象，无法管理别名")
            return False

        if action == "add":
            return self._alias_add(ctx, config_path, text, config, instance_name, raw_aliases)
        return self._alias_remove(ctx, config_path, text, config, instance_name, raw_aliases)

    def _locate_config_file(self) -> str | None:
        """定位 rdb 配置文件：先当前工作目录，再用户主目录（与配置加载器顺序一致）。"""
        for rt in (ResolveType.CURRENT, ResolveType.USER):
            candidate = pathutil.resolve_relative(_RDB_CONFIG_RELPATH, rt)
            if os.path.isfile(candidate):
                return candidate
        return None

    def _alias_add(self, ctx: CliContext, config_path: str, text: str,
                   config: dict[str, Any], instance_name: str, raw_aliases: list[str]) -> bool:
        """给实例添加别名：校验全部通过后写回（只替换该实例的 aliases 值），任一校验不过则不改文件。"""
        instance_names = set(config.keys())
        # 各实例已有别名的占用表（别名 -> 所属实例名），用于跨实例冲突检查
        taken: dict[str, str] = {}
        for n, cfg_data in config.items():
            if not isinstance(cfg_data, dict):
                continue
            # 配置来自 JSON、形态不可信：isinstance 收窄出的裸 dict 在 pyright 下是
            # dict[Unknown, Unknown]，转成 Any 再取值
            data: Any = cast(Any, cfg_data)
            if not isinstance(data.get("aliases"), list):
                continue
            aliases: list[Any] = data["aliases"]
            for a in aliases:
                if isinstance(a, str) and a.strip():
                    taken.setdefault(a.strip(), n)

        new_list = self._current_aliases(config, instance_name)
        added: list[str] = []
        for raw in raw_aliases:
            alias = raw.strip()
            if not alias:
                log.error("别名不能为空白")
                return False
            if alias in instance_names:
                log.error(f"别名 '{alias}' 与已有实例名相同，不能添加")
                return False
            owner = taken.get(alias)
            if owner is not None and owner != instance_name:
                log.error(f"别名 '{alias}' 已被实例 '{owner}' 占用，不能添加")
                return False
            if alias in new_list:
                log.info(f"别名 '{alias}' 已存在于实例 {instance_name}，跳过")
                continue
            new_list.append(alias)
            added.append(alias)

        if not added:
            ctx.print_delim()
            print(f"没有需要添加的别名（实例 {instance_name}）")
            ctx.print_delim()
            return True
        new_text = self._update_aliases_text(text, instance_name, new_list)
        if not self._self_check_new_text(config, instance_name, new_list, new_text):
            log.error("配置写回自检未通过，已放弃写入，配置文件保持原样")
            return False
        self._write_config_atomic(config_path, new_text)
        ctx.print_delim()
        print(f"已给实例 {instance_name} 添加别名: {'、'.join(added)}")
        ctx.print_delim()
        return True

    def _alias_remove(self, ctx: CliContext, config_path: str, text: str,
                      config: dict[str, Any], instance_name: str, raw_aliases: list[str]) -> bool:
        """移除实例的别名：别名不存在时提示跳过（不算失败）；只改本实例的 aliases 字段。"""
        new_list = self._current_aliases(config, instance_name)
        removed: list[str] = []
        for raw in raw_aliases:
            alias = raw.strip()
            if not alias:
                log.error("别名不能为空白")
                return False
            if alias not in new_list:
                log.info(f"别名 '{alias}' 不在实例 {instance_name} 的别名中，跳过")
                continue
            new_list.remove(alias)
            removed.append(alias)

        if not removed:
            ctx.print_delim()
            print(f"没有需要移除的别名（实例 {instance_name}）")
            ctx.print_delim()
            return True
        # 删空后保留空数组（字段仍在，便于后续继续添加）
        new_text = self._update_aliases_text(text, instance_name, new_list)
        if not self._self_check_new_text(config, instance_name, new_list, new_text):
            log.error("配置写回自检未通过，已放弃写入，配置文件保持原样")
            return False
        self._write_config_atomic(config_path, new_text)
        ctx.print_delim()
        print(f"已从实例 {instance_name} 移除别名: {'、'.join(removed)}")
        ctx.print_delim()
        return True

    @staticmethod
    def _current_aliases(config: dict[str, Any], instance_name: str) -> list[Any]:
        """
        取实例现有 aliases 的副本（内部工具）。

        每一项原样保留（含非字符串项）；字段不是数组时当成空列表。

        Args:
            config: 整份配置。
            instance_name: 实例名。

        Returns:
            现有别名的副本。
        """
        raw: Any = config[instance_name].get("aliases")
        # isinstance 收窄出的裸 list 在 pyright 下是 list[Unknown]，转成 Any
        current: list[Any] = cast(Any, raw) if isinstance(raw, list) else []
        return list(current)

    def _update_aliases_text(self, text: str, instance_name: str, new_list: list[str]) -> str:
        """在原文中只替换目标实例的 ``aliases`` 字段值，其余字节原样保留（内部工具）。

        不做整文件重序列化——那会把原有内联数组重排成多行、改变无关实例的字节。
        做法：按**顶层缩进**定位顶层 ``"<instance_name>"`` 键（避免误配嵌套的同名键）
        → 圈出其对象 → 替换其中 ``aliases`` 的值（原为多行数组则保持多行与元素缩进，
        见 :meth:`_render_aliases_value`）；没有 ``aliases`` 键时在该对象末尾插入
        （单行对象行内插入，见 :meth:`_insert_into_object`）。
        """
        # 顶层缩进：取首个顶层键行的缩进（开括号后第一个行首引号行）
        brace = text.find('{')
        first_key = re.search(r'(?m)^( *)"[^"]+"\s*:', text[brace + 1:]) if brace >= 0 else None
        top_indent = first_key.group(1) if first_key else ''
        key_re = re.compile(
            r'(?m)^' + re.escape(top_indent) + '"' + re.escape(instance_name) + r'"\s*:')
        m = key_re.search(text)
        if m is None:  # JSON 已解析成功且键存在，理论上到不了；防御性兜底走整文件重写
            log.warning("未能在原文中定位顶层实例 '%s'，回退为整文件重写", instance_name)
            config: dict[str, Any] = json.loads(text)
            config[instance_name]["aliases"] = new_list
            indent_match = re.search(r"(?m)^( +)\S", text)
            indent = 4 if indent_match and len(indent_match.group(1)) >= 4 else 2
            new_text = json.dumps(config, ensure_ascii=False, indent=indent)
            if text.endswith("\n"):
                new_text += "\n"
            if "\r\n" in text:
                new_text = new_text.replace("\n", "\r\n")
            return new_text
        brace_pos = text.index('{', m.end())
        end = self._find_matching_bracket(text, brace_pos)
        obj_text = text[brace_pos:end + 1]
        am = re.search(r'"aliases"\s*:\s*', obj_text)
        if am is not None:
            val_start = am.end()
            val_end = self._find_value_end(obj_text, val_start)
            old_value = obj_text[val_start:val_end]
            new_val = self._render_aliases_value(old_value, new_list)
            new_obj = obj_text[:val_start] + new_val + obj_text[val_end:]
        else:
            new_obj = self._insert_into_object(obj_text, json.dumps(new_list, ensure_ascii=False))
        return text[:brace_pos] + new_obj + text[end + 1:]

    @staticmethod
    def _render_aliases_value(old_value: str, new_list: list[str]) -> str:
        """按原值的排版渲染新的 ``aliases`` 值（内部工具）。

        原值为多行数组（一行一个别名）时保持多行写法、沿用原元素行与闭括号缩进；
        删空时一律渲染为一行 ``[]``；其余情况渲染为单行数组。
        """
        if not new_list:
            return '[]'
        if '\n' not in old_value:
            return json.dumps(new_list, ensure_ascii=False)
        nl = '\r\n' if '\r\n' in old_value else '\n'
        elem = re.search(r'\r?\n( +)', old_value)
        elem_indent = elem.group(1) if elem else '    '
        close = re.search(r'\r?\n( *)\]', old_value)
        close_indent = close.group(1) if close else ''
        items = (',' + nl + elem_indent).join(json.dumps(a, ensure_ascii=False) for a in new_list)
        return '[' + nl + elem_indent + items + nl + close_indent + ']'

    def _insert_into_object(self, obj_text: str, value_json: str) -> str:
        """把 ``"aliases": <值>`` 插入 JSON 对象文本末尾（内部工具）。

        单行对象（对象内无换行）在行内插入、不拆行；
        多行对象保持原缩进与行尾风格，在末尾成员后插入。
        """
        body = obj_text[:-1]  # 去掉结尾 '}'
        stripped = body.rstrip()
        if not stripped.strip('{ \t\r\n'):  # 空对象 {}
            return '{' + f'"aliases": {value_json}' + '}'
        if '\n' not in obj_text:  # 单行对象：行内插入
            return stripped + ', ' + f'"aliases": {value_json}' + '}'
        nl = '\r\n' if '\r\n' in obj_text else '\n'
        inner = re.search(r'(?m)^( +)', obj_text)
        inner_indent = inner.group(1) if inner else '    '
        close = re.search(r'\r?\n( *)\}$', obj_text)
        close_indent = close.group(1) if close else ''
        return (stripped + ',' + nl + inner_indent + f'"aliases": {value_json}'
                + (nl + close_indent + '}' if close else '}'))

    @staticmethod
    def _self_check_new_text(original_config: dict[str, Any], instance_name: str,
                             new_list: list[str], new_text: str) -> bool:
        """配置写盘前自检（内部工具）。

        ``new_text`` 必须是合法 JSON，且解析结果必须恰为
        「原配置深拷贝 + 目标实例 ``aliases`` 换成 ``new_list``」。
        防止定位错对象（如误配嵌套同名键）改坏含密码的配置文件。
        """
        try:
            parsed = json.loads(new_text)
        except ValueError:
            return False
        expected = copy.deepcopy(original_config)
        expected[instance_name]["aliases"] = new_list
        return bool(parsed == expected)

    @staticmethod
    def _find_matching_bracket(text: str, open_pos: int) -> int:
        """返回与 ``open_pos`` 处 ``{``/``[`` 配对的闭括号下标（跳过字符串，内部工具）。"""
        depth = 0
        i = open_pos
        in_str = False
        while i < len(text):
            ch = text[i]
            if in_str:
                if ch == '\\':
                    i += 2
                    continue
                if ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch in '{[':
                    depth += 1
                elif ch in '}]':
                    depth -= 1
                    if depth == 0:
                        return i
            i += 1
        raise ValueError("JSON 文本括号不配对")

    @staticmethod
    def _find_value_end(text: str, start: int) -> int:
        """返回 JSON 值（数组/对象/字符串/标量）结束位置的后一个下标（内部工具）。"""
        ch = text[start]
        if ch in '[{':
            return RdbCommand._find_matching_bracket(text, start) + 1
        if ch == '"':
            i = start + 1
            while i < len(text):
                if text[i] == '\\':
                    i += 2
                    continue
                if text[i] == '"':
                    return i + 1
                i += 1
            raise ValueError("JSON 字符串未闭合")
        i = start
        while i < len(text) and text[i] not in ',}':
            i += 1
        return i

    def _write_config_atomic(self, config_path: str, new_text: str) -> None:
        """把新文本写回配置文件：先写同目录临时文件再原子替换。

        UTF-8 无 BOM；``os.replace`` 原子替换，避免写一半损坏原文件（内含密码）。
        行尾风格与末尾换行由调用方在生成 ``new_text`` 时保持。
        """
        config_dir = os.path.dirname(os.path.abspath(config_path))
        fd, tmp_path = tempfile.mkstemp(prefix=".rdb.config.", suffix=".tmp", dir=config_dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.write(new_text)
            os.replace(tmp_path, config_path)
        except BaseException:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            raise
    # endregion

    def _display_result(self, result: list[dict[str, Any]], output_format: str) -> None:
        """显示查询结果。"""
        if output_format == "json":
            self._display_json(result)
        elif output_format == "jsonl":
            self._display_jsonl(result)
        elif output_format == "csv":
            self._display_csv(result)
        elif output_format == "table":
            self._display_table(result)

    def _display_json(self, result: list[dict[str, Any]]) -> None:
        """JSON 格式输出。"""
        print(json.dumps(result, ensure_ascii=False, indent=2, cls=_CustomEncoder))

    def _display_jsonl(self, result: list[dict[str, Any]]) -> None:
        """JSONL 格式输出 - 每行一个 JSON 对象。"""
        for row in result:
            print(json.dumps(row, ensure_ascii=False, cls=_CustomEncoder))

    def _display_csv(self, result: list[dict[str, Any]]) -> None:
        """CSV 格式输出。"""
        if not result:
            return

        output = io.StringIO()
        columns = list(result[0].keys())
        writer = csv.DictWriter(output, fieldnames=columns)
        writer.writeheader()
        writer.writerows(result)
        print(output.getvalue(), end="")

    def _display_table(self, result: list[dict[str, Any]]) -> None:
        """表格格式输出。"""
        if not result:
            return

        columns = list(result[0].keys())

        col_widths: dict[str, int] = {}
        for col in columns:
            col_widths[col] = max(
                len(str(col)),
                max(len(str(row.get(col, ""))) for row in result),
            )

        header = " | ".join(str(col).ljust(col_widths[col]) for col in columns)
        print(header)
        print("-" * len(header))

        for row in result:
            row_str = " | ".join(
                str(row.get(col, "")).ljust(col_widths[col]) for col in columns
            )
            print(row_str)

        print(f"\n共 {len(result)} 条记录")
