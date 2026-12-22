"""
命令行数值参数的 ``type=`` 函数：正整数、正数、大于 0 的秒数。

各命令共用（``web_check`` 的 ``--runs`` / ``--ping-count`` / ``--timeout``、
``ocr`` 的 ``--server-timeout``）。非法值在解析参数这一步就由 argparse 报错，
不会带进命令执行。
"""

import argparse
import math


def positive_int(value: str) -> int:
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


def positive_float(value: str) -> float:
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


def positive_seconds(value: str) -> float:
    """
    argparse 类型：大于 0 的秒数（允许小数）。正数之外还要求有限值：超时设成无穷大没有意义。

    Args:
        value: 命令行原始字符串。

    Returns:
        解析出的秒数。

    Raises:
        argparse.ArgumentTypeError: 不是数字、不大于 0，或是无穷大。
    """
    try:
        seconds = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"应为大于 0 的秒数: {value!r}") from None
    if math.isnan(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError(f"应大于 0: {value!r}")
    if math.isinf(seconds):
        raise argparse.ArgumentTypeError(f"不能是无穷大: {value!r}")
    return seconds
