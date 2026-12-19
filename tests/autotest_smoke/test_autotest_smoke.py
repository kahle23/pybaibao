"""
test_autotest_smoke — 真浏览器框架链冒烟（pytest 包装）。

跑同目录 framework_smoke.py（子进程）：本地迷你 HTTP 服务 + EP 风格玩具页 +
真 Chromium 无头，过一遍 launch_browser / NetWatch（真 context 事件）/
TokenSession（真服务端 401 重登重放）/ ep_widgets / BasePage 薄委托 /
tables / recorder / textutil。这是 autotest 框架级的真浏览器回归（单测之外）。

playwright/浏览器不可用的环境自动 skip。手动直跑：
python tests/autotest_smoke/framework_smoke.py
"""
import subprocess
import sys
from pathlib import Path

import pytest

_SMOKE = Path(__file__).parent / "framework_smoke.py"


def test_framework_smoke_chain(tmp_path: Path) -> None:
    """
    框架链冒烟：exit 0 = 全部功能项通过（BLOCKED 前置跳过语义测试不算失败）。
    """
    pytest.importorskip("playwright")
    try:
        import baibao.autotest.browser  # noqa: F401  # pyright: ignore[reportUnusedImport]
    except ImportError:
        pytest.skip("baibao autotest 未安装")
    proc = subprocess.run(
        [sys.executable, str(_SMOKE)],
        check=False, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=180, cwd=str(tmp_path),
    )
    assert proc.returncode == 0, (
        f"框架链冒烟失败（exit={proc.returncode}）：\n{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}")
