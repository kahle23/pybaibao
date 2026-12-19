"""
web_check 命令 - 网站「打开慢」检测。

对指定 URL 自动跑一整套慢访问排查并自动下结论：DNS 解析与 IP 归属地、ping、首页请求
分阶段计时（DNS / TCP / TLS / 等响应头 / body）、首页静态资源概况、单流与并发下载吞吐、
国内 / 国际对照组测速。产出 Markdown 报告 + 原始数据 JSON。

测量与结论逻辑在 :mod:`baibao.net.web`（可当库用），本模块只管参数解析与输入输出。

使用方式：
    python -m baibao web_check https://example.com/
    python -m baibao web_check https://example.com/ --streams 4,8 --runs 5
    python -m baibao web_check https://example.com/ --quick --no-geo --no-control
    python -m baibao web_check https://example.com/ --browser-ua   # 站点对非浏览器 UA 只回壳页时
    python -m baibao web_check https://example.com/ --target-file https://example.com/static/big.zip

报告默认写到当前目录下的 .baibao/tmp/web_check/，可用 --out 指定其他目录。

请求默认如实标识为工具自身（User-Agent: baibao-web_check/1.0），不伪装浏览器；有的站点对非浏览器 UA
只回一个跳转壳页 / 反爬验证页，这时加 --browser-ua 换成浏览器 UA 复测。

HTTPS 证书校验用系统自带的根证书，另并入 certifi 的根证书；certifi 没装会在检测开始前自动安装
（装不上只写一条告警，检测照常，证书校验只用系统自带的根证书）。

吞吐测试自动挑的目标太小时测不准（输出里会标"仅供参考"），可用 --target-file 指定一个同源的大文件。
每次吞吐下载最多读 16 MB 或传 4 秒即停，指定大文件也不会把检测拖得很久。

输出约定：检测摘要走 stdout（便于管道 / 截取），探测进度走 stderr（日志）。
退出码遵循框架约定：域名解析不了或首页完全打不开返回 False → exit 1；检测跑完 exit 0。
"""

import argparse
from typing import Any

from pykunlun.cli import CliContext, Command
from pykunlun.util import logutil

from baibao.net.web import (
    BROWSER_USER_AGENT,
    MAX_STREAM_TIERS,
    MAX_STREAMS,
    USER_AGENT,
    WebCheckOptions,
    check_user_agent,
    check_website,
    normalize_url,
    render_summary,
    validate_streams,
    write_report,
)

log = logutil.getLogger(__name__)

#: 报告默认输出目录（.baibao/tmp/ 约定为 baibao 命令运行时产物目录）
DEFAULT_OUT_DIR = ".baibao/tmp/web_check"


def _positive_int(value: str) -> int:
    """
    argparse 类型：正整数。

    Args:
        value: 命令行原始字符串。

    Returns:
        解析出的整数。

    Raises:
        argparse.ArgumentTypeError: 不是整数或不大于 0。
    """
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"应为正整数: {value!r}") from None
    if number < 1:
        raise argparse.ArgumentTypeError(f"应大于 0: {value!r}")
    return number


def _positive_float(value: str) -> float:
    """
    argparse 类型：正数（允许小数）。

    Args:
        value: 命令行原始字符串。

    Returns:
        解析出的浮点数。

    Raises:
        argparse.ArgumentTypeError: 不是数字或不大于 0。
    """
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"应为正数: {value!r}") from None
    if number <= 0:
        raise argparse.ArgumentTypeError(f"应大于 0: {value!r}")
    return number


def _parse_streams(value: str) -> tuple[int, ...]:
    """
    argparse 类型：逗号分隔的正整数并发档位（如 ``"4,8"``），重复档位去掉。

    上限（每档 :data:`~baibao.net.web.MAX_STREAMS` 路、最多 :data:`~baibao.net.web.MAX_STREAM_TIERS` 档）
    由 :func:`~baibao.net.web.validate_streams` 统一把关，这里只把它的 ``ValueError`` 换成参数错误。

    Args:
        value: 命令行原始字符串。

    Returns:
        并发档位元组。

    Raises:
        argparse.ArgumentTypeError: 为空、含非整数，或超出并发上限。
    """
    try:
        streams = [int(x) for x in value.split(",") if x.strip()]
    except ValueError:
        raise argparse.ArgumentTypeError(f"并发流数应为逗号分隔的正整数: {value!r}") from None
    deduped = tuple(dict.fromkeys(streams))
    try:
        validate_streams(deduped)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None
    return deduped


def _user_agent(value: str) -> str:
    """
    argparse 类型：User-Agent（去首尾空白）。

    为空或含控制字符时报参数错误，不让它等到发请求时才炸。

    Args:
        value: 命令行原始字符串。

    Returns:
        去掉首尾空白后的 User-Agent。

    Raises:
        argparse.ArgumentTypeError: 去掉空白后为空，或含控制字符。
    """
    try:
        return check_user_agent(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def _pick_user_agent(custom: str | None, browser: bool) -> str:
    """
    定下这次检测用的 User-Agent：``--user-agent`` 优先，其次 ``--browser-ua``，都没给就用工具自身标识。

    Args:
        custom: ``--user-agent`` 的值；没给为 None。
        browser: 是否带了 ``--browser-ua``。

    Returns:
        要发出的 User-Agent。
    """
    if custom is not None:
        return custom
    return BROWSER_USER_AGENT if browser else USER_AGENT


class WebCheckCommand(Command):
    """
    网站「打开慢」检测命令。

    跑一整套探测（分阶段计时 + 吞吐测试 + 国内外对照），自动下结论，
    产出 Markdown 报告与原始数据 JSON，摘要打到 stdout。
    """

    @property
    def name(self) -> str:
        return "web_check"

    # 不设缩写：新命令默认不加（基类 abbr 返回 None）；短名省不了几个字，还容易和系统命令撞名

    @property
    def description(self) -> str:
        return "网站「打开慢」检测（分阶段计时+吞吐测试+国内外对照，出 Markdown 报告）"

    @property
    def usage(self) -> str:
        return (
            "python -m baibao web_check <url> [选项]\n"
            "\n"
            "选项:\n"
            "  --runs N              首页计时 / 单流吞吐采样次数（默认 3）\n"
            "  --ping-count N        ping 次数（默认 10）\n"
            f"  --streams N[,N...]    并发测试流数，逗号分隔（默认 4,8；每档最多 {MAX_STREAMS} 路、"
            f"最多 {MAX_STREAM_TIERS} 档）\n"
            "  --timeout SEC         单请求超时秒数（默认 15）\n"
            "  --out DIR             报告输出目录（默认 .baibao/tmp/web_check）\n"
            "  --quick               快速模式：采样减半，只测 4 并发\n"
            "  --no-geo              跳过 IP 归属地查询\n"
            "  --no-control          跳过国内 / 国际对照测速\n"
            "  --insecure            跳过 HTTPS 证书校验（公司 TLS 解密网关场景）\n"
            "  --browser-ua          用浏览器 UA 发请求（站点对非浏览器 UA 只回壳页 / 验证页时用）\n"
            "  --user-agent UA       自定义 User-Agent（优先于 --browser-ua）\n"
            "  --target-file URL     手动指定吞吐测试用的文件（建议同源、512 KB 以上），不指定则自动挑选\n"
            "  -h, --help            显示帮助信息\n"
            "\n"
            "示例:\n"
            "  python -m baibao web_check https://example.com/\n"
            "  python -m baibao web_check https://example.com/ --streams 4,8 --runs 5\n"
            "  python -m baibao web_check https://example.com/ --quick --no-geo --no-control\n"
            "  python -m baibao web_check https://example.com/ --browser-ua\n"
            "  python -m baibao web_check https://example.com/ --target-file https://example.com/static/big.zip\n"
            "  python -m baibao web_check https://example.com/ --delim __WEB_CHECK__   # 只要干净的摘要\n"
            "\n"
            "输出: 摘要走 stdout，探测进度走 stderr；报告与原始数据 JSON 写入 --out 目录\n"
            "退出码: 域名解析不了 / 首页完全打不开 → exit 1，检测跑完 → exit 0"
        )

    # region ======== 参数解析 ========
    def _parse_args(self, args: list[str]) -> argparse.Namespace:
        parser = argparse.ArgumentParser(
            prog=f"python -m baibao {self.name}",
            description=self.description,
        )
        parser.add_argument(
            "url",
            help="要检测的 URL（建议带 scheme，如 https://...；缺省按 https）",
        )
        parser.add_argument(
            "--runs", type=_positive_int, default=3,
            help="首页计时 / 单流吞吐采样次数（默认 3）",
        )
        parser.add_argument(
            "--ping-count", type=_positive_int, default=10,
            help="ping 次数（默认 10）",
        )
        parser.add_argument(
            "--streams", type=_parse_streams, default=(4, 8),
            help=f"并发测试流数，逗号分隔（默认 4,8；每档 1~{MAX_STREAMS} 路，最多 {MAX_STREAM_TIERS} 档）",
        )
        parser.add_argument(
            "--timeout", type=_positive_float, default=15.0,
            help="单请求超时秒数（默认 15）",
        )
        parser.add_argument(
            "--out", default=DEFAULT_OUT_DIR,
            help="报告输出目录（默认 .baibao/tmp/web_check）",
        )
        parser.add_argument(
            "--quick", action="store_true",
            help="快速模式：采样减半，只测 4 并发",
        )
        parser.add_argument(
            "--no-geo", action="store_true",
            help="跳过 IP 归属地查询",
        )
        parser.add_argument(
            "--no-control", action="store_true",
            help="跳过国内 / 国际对照测速",
        )
        parser.add_argument(
            "--insecure", action="store_true",
            help="跳过 HTTPS 证书校验（公司 TLS 解密网关场景）",
        )
        parser.add_argument(
            "--browser-ua", action="store_true",
            help="用浏览器 UA 发请求（站点对非浏览器 UA 只回壳页 / 验证页时用）",
        )
        parser.add_argument(
            "--user-agent", type=_user_agent, default=None,
            help="自定义 User-Agent（优先于 --browser-ua）",
        )
        parser.add_argument(
            "--target-file", default=None,
            help="手动指定吞吐测试用的文件 URL（建议同源、512 KB 以上）；不指定则自动挑选",
        )
        return parser.parse_args(args)
    # endregion

    def execute(self, ctx: CliContext) -> Any:
        args = ctx.current_args
        if args and args[0] in ("-h", "--help"):
            self.show_usage()
            return True
        if not args:
            self.show_usage()
            return False
        try:
            ns = self._parse_args(args)
        except SystemExit:
            return False  # argparse 已打印错误与用法（exit 2）

        try:
            url = normalize_url(ns.url)
            target_file = normalize_url(ns.target_file) if ns.target_file is not None else None
        except ValueError as e:
            log.error(str(e))
            return False

        options = WebCheckOptions(
            runs=ns.runs,
            ping_count=ns.ping_count,
            streams=tuple(ns.streams),
            timeout=ns.timeout,
            quick=ns.quick,
            no_geo=ns.no_geo,
            no_control=ns.no_control,
            insecure=ns.insecure,
            user_agent=_pick_user_agent(ns.user_agent, ns.browser_ua),
            target_file=target_file,
        )
        result = check_website(url, options, on_progress=lambda msg: log.info(msg.strip()))
        report_path = write_report(result, ns.out)

        ctx.print_delim()
        print(render_summary(result, report_path))
        ctx.print_delim()
        if result.fatal:
            log.error(f"检测中止: {result.fatal}")
            return False
        return True
