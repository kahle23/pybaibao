"""
PDF 子包的按需依赖导入。

PyMuPDF、numpy 这类重依赖不在子包顶层导入：未安装时 ``import baibao.office.pdf`` 照常可用，
真正用到时才经本模块导入，缺包会自动安装。
"""

from types import ModuleType

from pykunlun.util import modutil


def get_pymupdf() -> ModuleType:
    """
    按需导入 PyMuPDF。

    Returns:
        ``pymupdf`` 模块对象。

    Raises:
        ImportError: PyMuPDF 未安装且自动安装失败时抛出。
    """
    return modutil.import_module("pymupdf")


def get_numpy() -> ModuleType:
    """
    按需导入 numpy。

    Returns:
        ``numpy`` 模块对象。

    Raises:
        ImportError: numpy 未安装且自动安装失败时抛出。
    """
    return modutil.import_module("numpy")
