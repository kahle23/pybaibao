"""fonts 模块单元测试：按条件找字体、加载与错误。"""

from pathlib import Path
from typing import Any

import pytest

from baibao.office.pdf.fonts import find_font, load_font

# PyMuPDF 的 Font 里 has_glyph / text_length 的参数与返回值没有注解，字体对象一律按 Any 用


def test_find_font_skips_missing_and_broken(tmp_path: Path) -> None:
    """不存在的路径、不是字体的文件都跳过。"""
    assert find_font([str(tmp_path / "nope.ttf")]) is None
    bad = tmp_path / "bad.ttf"
    bad.write_bytes(b"this is not a font file")
    assert find_font([str(bad)]) is None


def test_find_font_checks_glyph_coverage(cjk_font_path: Path) -> None:
    """能用的字体原样返回；样例文字里有它没有的字形就不选。"""
    assert find_font([str(cjk_font_path)]) == cjk_font_path
    assert find_font([str(cjk_font_path)], sample="\U0001f600") is None  # 常规中文字体不含表情


def test_find_font_rejects_shared_space_glyph() -> None:
    """空格与不换行空格共用一个字形的字体默认不选（复制出来空格会变样），关掉开关才可选。"""
    import pymupdf

    yahei = Path(r"C:\Windows\Fonts\msyh.ttc")
    if not yahei.is_file():
        pytest.skip("本机没有微软雅黑")
    font: Any = pymupdf.Font(fontfile=str(yahei))
    assert font.has_glyph(ord(" ")) == font.has_glyph(ord("\xa0"))  # 该字体确有此问题
    assert find_font([str(yahei)]) is None
    assert find_font([str(yahei)], plain_space=False) == yahei


def test_load_font(cjk_font_path: Path, tmp_path: Path) -> None:
    """加载后可量宽；文件不存在报 FileNotFoundError，文件损坏报 ValueError。"""
    font: Any = load_font(cjk_font_path)
    assert font.is_writable and font.text_length("水洗标袋", fontsize=6) > 0
    with pytest.raises(FileNotFoundError):
        load_font(tmp_path / "missing.ttf")
    bad = tmp_path / "bad.ttf"
    bad.write_bytes(b"still not a font")
    with pytest.raises(ValueError, match="不是合法的字体"):
        load_font(bad)
