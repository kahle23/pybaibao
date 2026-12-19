"""
字体查找与加载：找系统里能写中文、能嵌入 PDF 的字体，加载成可量宽的字体对象。

译文标注要用它量文字宽度、把字嵌进输出 PDF。找不到合适字体时不替调用方做决定，返回 None。
"""

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from ._deps import get_pymupdf

if TYPE_CHECKING:
    import pymupdf

# 各系统常见的中文字体，按优先级排列：微软雅黑、黑体、等线、宋体，macOS 苹方，Linux Noto 与文泉驿。
CJK_FONT_CANDIDATES: tuple[str, ...] = (
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\Deng.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/usr/share/fonts/opentype-noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
)


def find_font(
    candidates: Sequence[str] | None = None,
    *,
    sample: str = "中文Aa1",
    plain_space: bool = True,
) -> Path | None:
    """
    找第一个能用、能嵌入、且覆盖样例文字全部字形的字体文件。

    Args:
        candidates: 候选字体文件路径，按优先级排列；为 None 时用各系统常见中文字体表。
        sample: 用来检验字形覆盖的样例文字。
        plain_space: 是否要求"空格与不换行空格是不同字形"。两者共用一个字形的字体
            （如微软雅黑）写进 PDF 后，复制出来的空格会变成不换行空格，按文本搜索也搜不到。

    Returns:
        字体文件路径；一个都不合适返回 None。
    """
    fitz = get_pymupdf()
    for candidate in CJK_FONT_CANDIDATES if candidates is None else candidates:
        path = Path(candidate)
        if not path.is_file():
            continue
        try:
            font = fitz.Font(fontfile=str(path))
        except fitz.mupdf.FzErrorBase:
            # 不是合法字体文件（损坏、格式不支持），换下一个候选
            continue
        if not font.is_writable or not all(font.has_glyph(ord(char)) for char in sample):
            continue
        if plain_space and font.has_glyph(ord(" ")) == font.has_glyph(ord("\xa0")):
            continue
        return path
    return None


def load_font(path: str | Path) -> "pymupdf.Font":
    """
    加载字体文件，返回可量宽、可嵌入的字体对象。

    Args:
        path: 字体文件路径，支持 ttf / otf / ttc（ttc 取第一个字体）。

    Returns:
        字体对象。

    Raises:
        FileNotFoundError: 文件不存在时抛出。
        ValueError: 文件不是合法字体，或字体不允许嵌入时抛出。
    """
    fitz = get_pymupdf()
    font_path = Path(path)
    if not font_path.is_file():
        raise FileNotFoundError(f"字体文件不存在: {font_path}")
    font: pymupdf.Font
    try:
        font = fitz.Font(fontfile=str(font_path))
    except fitz.mupdf.FzErrorBase as exc:
        raise ValueError(f"不是合法的字体文件: {font_path}") from exc
    if not font.is_writable:
        raise ValueError(f"字体不允许嵌入，换一个字体文件: {font_path}")
    return font
