"""全仓结构检查：region / endregion 折叠标记要成对。"""

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def test_region_markers_are_paired() -> None:
    """多开或丢一个 endregion，Python 不报错、ruff 不查，只有编辑器折叠会错，用测试拦住。"""
    for path in [*_ROOT.joinpath("src", "baibao").rglob("*.py"), *_ROOT.joinpath("tests").rglob("*.py")]:
        lines = [line.strip() for line in path.read_text(encoding="utf-8-sig").splitlines()]
        opened = sum(1 for line in lines if line.startswith("# region"))
        closed = sum(1 for line in lines if line.startswith("# endregion"))
        assert opened == closed, f"{path.relative_to(_ROOT)}: {opened} 个 # region，{closed} 个 # endregion"
