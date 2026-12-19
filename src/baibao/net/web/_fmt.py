"""
检测用的可读格式化：字节量、吞吐、耗时、协议。

进度输出（stderr）与 Markdown 报告共用，单独成模块免得 check_website 与 report 互相依赖。
"""

from pykunlun.util import fmtutil


def fmt_bytes(n: float | None) -> str:
    """
    字节量转可读串：B 不带小数，KB 起保留 1 位小数。

    Args:
        n: 字节数；None 显示 ``-``。

    Returns:
        形如 ``"512 B"`` / ``"1.5 MB"`` 的字符串。
    """
    if n is None:
        return "-"
    if n < 1024:
        return f"{n:.0f} B"
    return fmtutil.format_bytes(n)


def fmt_bs(n: float | None) -> str:
    """
    吞吐转可读串（字节量后加 ``/s``）。

    Args:
        n: 吞吐（字节/秒）；None 或 0 显示 ``-``。

    Returns:
        形如 ``"1.5 MB/s"`` 的字符串。
    """
    return f"{fmt_bytes(n)}/s" if n else "-"


def fmt_s(sec: float | None) -> str:
    """
    耗时转可读串：不到 10 秒用毫秒（整数），否则用秒（2 位小数）。

    Args:
        sec: 耗时秒数；None 显示 ``-``。

    Returns:
        形如 ``"150 ms"`` / ``"1.60 s"`` 的字符串。
    """
    if sec is None:
        return "-"
    return f"{sec * 1000:.0f} ms" if sec < 10 else f"{sec:.2f} s"


def fmt_control(steady: float | None, same: float | None) -> str:
    """
    对照速度的可读串：稳态速度，后面括号里带同尺寸速度（没有就不带）。

    Args:
        steady: 对照文件整个下完算出的稳态速度。
        same: 只拿与目标主包等量字节算出的同尺寸速度；None 表示没测。

    Returns:
        形如 ``"12.4 MB/s（同尺寸 1.1 MB/s）"`` 的字符串。
    """
    if same is None:
        return fmt_bs(steady)
    return f"{fmt_bs(steady)}（同尺寸 {fmt_bs(same)}）"


def fmt_alpn(alpn: str) -> str:
    """
    HTTP/2 探测结果转可读串（进度日志、摘要、报告共用一份）。

    Args:
        alpn: TLS 握手协商到的协议（``"h2"`` / ``"http/1.1"``）；没探测或探测失败为空串。

    Returns:
        形如 ``"支持（协商到 HTTP/2）"`` 的字符串。
    """
    if alpn == "h2":
        return "支持（协商到 HTTP/2）"
    if alpn == "http/1.1":
        return "未启用（仅 HTTP/1.1）"
    return "探测失败/非 HTTPS"
