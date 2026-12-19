"""PDF 子包测试共用的样例文档：文字页、表格页、图片页、整页扫描页。"""

import math
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pymupdf = pytest.importorskip("pymupdf")

# PyMuPDF 经 importorskip 引入，没有可用的静态类型：涉及它的页、文档、字体对象的参数一律注解成 Any


def _save(doc: Any, path: Path) -> Path:
    doc.save(path)
    doc.close()
    return path


def build_text_pdf(path: Path) -> Path:
    """第 1 页：两行可见英文加一行隐藏文字；第 2 页：一个多行文本块。"""
    doc = pymupdf.open()
    page = doc.new_page(width=842, height=595)
    page.insert_text((50, 50), "Hello Style No. PAD08-001", fontsize=12)
    page.insert_text((50, 80), "100% Polyester French terry", fontsize=10)
    page.insert_text((50, 300), "HIDDEN OCR TEXT", fontsize=10, render_mode=3)
    page2 = doc.new_page(width=842, height=595)
    page2.insert_textbox(pymupdf.Rect(50, 50, 400, 120), "line one is here\nline two follows", fontsize=10)
    return _save(doc, path)


def _draw_table(page: Any) -> None:
    """灰色填充细矩形画的表格、蓝色描边线画的一条边、深色色带、页脚通栏线，格内有文字。"""
    for y in (100, 130, 160):
        page.draw_rect(pymupdf.Rect(60, y, 400, y + 0.8), color=None, fill=(0.75, 0.75, 0.75))
    for x in (60, 200, 400):
        page.draw_rect(pymupdf.Rect(x, 100, x + 0.8, 160), color=None, fill=(0.75, 0.75, 0.75))
    page.draw_line((450, 100), (650, 100), color=(0, 0, 1), width=1)
    page.draw_line((450, 100), (450, 160), color=(0, 0, 1), width=1)
    page.draw_rect(pymupdf.Rect(60, 200, 400, 220), color=None, fill=(0.2, 0.2, 0.2))
    page.draw_rect(pymupdf.Rect(30, 570, 812, 570.8), color=None, fill=(0.5, 0.5, 0.5))
    page.insert_text((70, 120), "Image", fontsize=8)
    page.insert_text((70, 150), "CHIP01", fontsize=8)
    page.insert_text((210, 120), "Description", fontsize=8)
    page.insert_text((210, 150), "Washing chip pocket", fontsize=8)
    page.insert_text((450, 50), "TECHPACK", fontsize=14)


def build_table_pdf(path: Path) -> Path:
    """一页表格，内容见 :func:`_draw_table`。"""
    doc = pymupdf.open()
    _draw_table(doc.new_page(width=842, height=595))
    return _save(doc, path)


def build_scan_pdf(path: Path, *, angle: float = 0.0, dpi: int = 300, paper: float = 1.0) -> Path:
    """
    表格页扫描出来的样子：整页只有一张位图，没有文字层和矢量线。

    Args:
        path: 保存位置。
        angle: 扫描歪斜的角度（度），内容绕页面中心旋转。
        dpi: 位图分辨率；低于 300 时细线放大后会发灰。
        paper: 纸张亮度系数，1.0 是白纸，0.75 左右是复印发灰的纸。

    Returns:
        保存后的文件路径。
    """
    np = pytest.importorskip("numpy")
    src = pymupdf.open()
    _draw_table(src.new_page(width=842, height=595))
    pix = src[0].get_pixmap(dpi=2 * dpi, colorspace=pymupdf.csGRAY, alpha=False)   # 先按两倍分辨率渲染
    big = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[..., 0]
    yy, xx = np.mgrid[0:pix.height, 0:pix.width]
    cx, cy = (pix.width - 1) / 2, (pix.height - 1) / 2
    rad = math.radians(angle)
    dx, dy = xx - cx, yy - cy
    sx = np.rint(cx + math.cos(rad) * dx + math.sin(rad) * dy).astype(np.int64)   # 每个输出像素回头取旋转前的那一格
    sy = np.rint(cy - math.sin(rad) * dx + math.cos(rad) * dy).astype(np.int64)
    np.clip(sx, 0, pix.width - 1, out=sx)
    np.clip(sy, 0, pix.height - 1, out=sy)
    height, width = pix.height // 2, pix.width // 2
    turned = big[sy, sx][: 2 * height, : 2 * width].reshape(height, 2, width, 2)
    small = (turned.mean(axis=(1, 3)) * paper).astype(np.uint8)   # 四格并一格，线边缘是灰的，像真扫描
    scan = pymupdf.Pixmap(pymupdf.csGRAY, width, height, small.tobytes(), False)
    doc = pymupdf.open()
    page = doc.new_page(width=842, height=595)
    page.insert_image(pymupdf.Rect(0, 0, width * 72 / dpi, height * 72 / dpi), pixmap=scan)
    return _save(doc, path)


def build_image_pdf(path: Path) -> Path:
    """第 1 页：一块带字的大图加一个小图标；第 2 页：铺满整页的扫描图（无文字层）。

    PyMuPDF 2.x 在文档增删页后会让旧页对象失效，所以这里先把四页建齐，再按页号逐页取用。
    """
    doc = pymupdf.open()
    for width, height in ((300, 120), (842, 595), (595, 842), (595, 842)):
        doc.new_page(width=width, height=height)
    doc[0].insert_text((10, 40), "Photo label", fontsize=20)
    doc[0].insert_text((10, 90), "SIZE: 2XL", fontsize=20)
    pix = doc[0].get_pixmap(dpi=144)
    doc[3].insert_text((60, 120), "Scanned page text", fontsize=24)
    scan_pix = doc[3].get_pixmap(dpi=150)
    doc[1].insert_image(pymupdf.Rect(500, 100, 800, 220), pixmap=pix)
    doc[1].insert_image(pymupdf.Rect(50, 400, 62, 412), pixmap=pix)
    doc[1].insert_text((50, 50), "Caption above picture", fontsize=10)
    doc[2].insert_image(pymupdf.Rect(0, 0, 595, 842), pixmap=scan_pix)
    doc.delete_page(3)
    doc.delete_page(0)
    return _save(doc, path)


@pytest.fixture
def text_pdf(tmp_path: Path) -> Path:
    return build_text_pdf(tmp_path / "text.pdf")


@pytest.fixture
def table_pdf(tmp_path: Path) -> Path:
    return build_table_pdf(tmp_path / "table.pdf")


@pytest.fixture
def image_pdf(tmp_path: Path) -> Path:
    return build_image_pdf(tmp_path / "image.pdf")


@pytest.fixture
def scan_pdf(tmp_path: Path) -> Callable[..., Path]:
    """造扫描件：``scan_pdf(angle=…, dpi=…, paper=…)``，参数见 :func:`build_scan_pdf`。"""

    def make(**options: Any) -> Path:
        return build_scan_pdf(tmp_path / "scan.pdf", **options)

    return make


@pytest.fixture(scope="session")
def cjk_font_path() -> Path:
    """系统里第一个能嵌入、能写中文的字体文件；找不到就跳过依赖它的用例。"""
    from baibao.office.pdf.fonts import find_font

    found = find_font()
    if found is None:
        pytest.skip("系统里没有可嵌入的中文字体")
    return found


@pytest.fixture(scope="session")
def cjk_font(cjk_font_path: Path) -> Any:
    """加载好的中文字体对象，供只测几何、不碰 PDF 的用例使用。"""
    from baibao.office.pdf.fonts import load_font

    return load_font(cjk_font_path)
