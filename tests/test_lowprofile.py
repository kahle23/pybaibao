"""lowprofile 单元测试：human_pause / risk_wall_hit / wall_hit / wait_logged_in /
wait_wall_cleared / launch_browser_persistent（含 launch_browser 回退链回归与有头铺满模式）。

全部用 stub 对象（不启动浏览器）：stub chromium 记录每次启动尝试的 kwargs，
断言浏览器选择链顺序与低调运行默认值（有头 / 不模拟 viewport / 自动追加
AutomationControlled 参数）；等待类函数用可变状态的假 Page 快进。
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import patch

from baibao.autotest.browser import (
    _maximize_window,
    launch_browser,
    launch_browser_persistent,
)
from baibao.autotest.envutil import normalize_base_url
from baibao.autotest.login_state import LoginCfg, login_context
from baibao.autotest.lowprofile import (
    human_pause,
    risk_wall_hit,
    wait_logged_in,
    wait_wall_cleared,
    wall_hit,
)

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Page, Playwright


# ---------- stub ----------
class _StubContext:
    """记录 new_page 收到的参数；返回的假 Page 记住所属 context。"""

    def __init__(self) -> None:
        self.pages: list[dict[str, Any]] = []

    def new_page(self, **kwargs: Any) -> "_StubPage":
        self.pages.append(dict(kwargs))
        page = _StubPage()
        page.context = self
        return page


class _StubPage:
    def __init__(self) -> None:
        self.context: _StubContext = _StubContext()


class _StubBrowser:
    """launch_browser 的返回替身：记录 new_context / new_page 收到的参数。"""

    def __init__(self) -> None:
        self.contexts: list[dict[str, Any]] = []
        self.pages: list[dict[str, Any]] = []

    def new_context(self, **kwargs: Any) -> _StubContext:
        self.contexts.append(dict(kwargs))
        return _StubContext()

    def new_page(self, **kwargs: Any) -> _StubPage:
        self.pages.append(dict(kwargs))
        return _StubPage()


class _StubChromium:
    """记录全部启动尝试；可配置内置内核失败次数与特定 channel 失败。"""

    def __init__(self, *, fail_builtins: int = 0,
                 fail_channels: set[str] | tuple[str, ...] = (),
                 fail_paths: set[str] | tuple[str, ...] = ()) -> None:
        self.attempts: list[dict[str, Any]] = []
        self.fail_builtins = fail_builtins
        self.fail_channels: set[str] = set(fail_channels)
        self.fail_paths: set[str] = set(fail_paths)

    def _try(self, kwargs: dict[str, Any], *, builtin: bool, key: str | None) -> None:
        self.attempts.append(dict(kwargs))
        if builtin and self.fail_builtins > 0:
            self.fail_builtins -= 1
            raise RuntimeError("stub: 内置 Chromium 缺失")
        if key in self.fail_channels or key in self.fail_paths:
            raise RuntimeError(f"stub: {key} 不可用")

    def launch(self, **kwargs: Any) -> _StubBrowser:
        builtin = "channel" not in kwargs and "executable_path" not in kwargs
        key = kwargs.get("channel") or kwargs.get("executable_path")
        self._try(kwargs, builtin=builtin, key=key)
        return _StubBrowser()

    def launch_persistent_context(self, **kwargs: Any) -> tuple[str, Any]:
        builtin = "channel" not in kwargs and "executable_path" not in kwargs
        key = kwargs.get("channel") or kwargs.get("executable_path")
        self._try(kwargs, builtin=builtin, key=key)
        return ("ctx", kwargs["user_data_dir"])


class _StubPlaywright:
    def __init__(self, chromium: _StubChromium) -> None:
        self.chromium = chromium


class _FakePage:
    """记录 wait_for_timeout 收到的毫秒数。"""

    def __init__(self) -> None:
        self.waits_ms: list[int] = []

    def wait_for_timeout(self, ms: int) -> None:
        self.waits_ms.append(ms)


class _FakeStatePage:
    """带 url/title/body/身份元素状态的假 Page；支持 reload 触发状态变化。"""

    def __init__(self, url: str = "", title: str = "", body: str = "",
                 identity_count: int = 0) -> None:
        self.url = url
        self.title_text = title
        self.body = body
        self.identity_count = identity_count
        self.reloads = 0
        self.waits_ms: list[int] = []

    def title(self) -> str:
        return self.title_text

    def inner_text(self, _sel: str) -> str:
        return self.body

    def reload(self, **_kw: Any) -> None:
        self.reloads += 1
        self.on_reload()

    def on_reload(self) -> None:
        pass  # 测试里按需覆写状态变化

    def locator(self, _sel: str) -> Any:
        page = self

        class _Loc:
            def count(self) -> int:
                return page.identity_count

        return _Loc()

    def wait_for_timeout(self, ms: int) -> None:
        self.waits_ms.append(ms)


# ---------- human_pause ----------
class TestHumanPause(unittest.TestCase):
    """human_pause：随机抖动等待，等待毫秒数与返回值一致。"""

    def test_pauses_random_seconds_and_returns_it(self) -> None:
        page = _FakePage()
        with patch("baibao.autotest.lowprofile.random.uniform", return_value=5.234) as mock_uniform:
            sec = human_pause(cast("Page", page))
        self.assertEqual(sec, 5.234)
        self.assertEqual(page.waits_ms, [5234])
        mock_uniform.assert_called_once_with(3.0, 8.0)  # 默认区间 3~8s

    def test_custom_bounds_forwarded(self) -> None:
        page = _FakePage()
        with patch("baibao.autotest.lowprofile.random.uniform", return_value=1.5) as mock_uniform:
            sec = human_pause(cast("Page", page), lo=1.0, hi=2.0)
        self.assertEqual(sec, 1.5)
        self.assertEqual(page.waits_ms, [1500])
        mock_uniform.assert_called_once_with(1.0, 2.0)


# ---------- risk_wall_hit ----------
class TestRiskWallHit(unittest.TestCase):
    """risk_wall_hit：验证墙特征词命中即返回，宁误停不硬闯。"""

    def test_normal_text_no_hit(self) -> None:
        body = "烧烤 人均¥102 口味很好 环境不错 营业中 10:00-22:00 推荐菜：烤茄子"
        self.assertIsNone(risk_wall_hit(body))

    def test_wall_text_hits(self) -> None:
        body = "为了你的账号安全，请依次点击下图中的图标完成验证"
        self.assertEqual(risk_wall_hit(body), "请依次点击")

    def test_slider_wall_hits(self) -> None:
        self.assertEqual(risk_wall_hit("请拖动滑块完成拼图"), "请拖动")

    def test_rate_limit_hits(self) -> None:
        self.assertEqual(risk_wall_hit("访问频率过高，请稍后再试"), "访问频率")

    def test_extra_keys_site_specific(self) -> None:
        body = "为了正常浏览，请完成汉字点选校验"  # 站点特有措辞，不在默认词表
        self.assertIsNone(risk_wall_hit(body))
        self.assertEqual(risk_wall_hit(body, extra_keys=["汉字点选"]), "汉字点选")

    def test_empty_text_is_none(self) -> None:
        self.assertIsNone(risk_wall_hit(""))

    def test_url_hijack_form_hits(self) -> None:
        # 整页 302 劫持到独立验证域：URL 比正文更早更稳，正文正常也命中
        self.assertEqual(risk_wall_hit("", url="https://verify.meituan.com/v2/app?x=1"), "verify.")
        self.assertEqual(risk_wall_hit("一切正常", url="https://verify.meituan.com/v2"), "verify.")
        self.assertEqual(risk_wall_hit("正常内容", url="https://a.com/captcha/show"), "captcha")
        self.assertIsNone(risk_wall_hit("正常内容", url="https://www.example.com/list"))

    def test_verify_center_in_default_keys(self) -> None:
        self.assertEqual(risk_wall_hit("验证中心"), "验证中心")


class TestWallHit(unittest.TestCase):
    """wall_hit：Page 级三层检测（URL 域名 → title → 正文头部）。"""

    def test_url_hijack(self) -> None:
        page = _FakeStatePage(url="https://verify.meituan.com/v2/app")
        self.assertEqual(wall_hit(cast("Page", page)), "verify.")

    def test_title_form(self) -> None:
        page = _FakeStatePage(url="https://www.site.com/x", title="验证中心", body="")
        self.assertEqual(wall_hit(cast("Page", page)), "验证中心")

    def test_body_form_with_extra_keys(self) -> None:
        page = _FakeStatePage(url="https://www.site.com/x", title="店名", body="请完成下方验证")
        self.assertEqual(wall_hit(cast("Page", page), ["请完成下方验证"]), "请完成下方验证")

    def test_clean_page_is_none(self) -> None:
        page = _FakeStatePage(
            url="https://www.site.com/list", title="【上海烧烤】", body="人均¥102 营业中",
        )
        self.assertIsNone(wall_hit(cast("Page", page)))


class TestWaitLoggedIn(unittest.TestCase):
    """wait_logged_in：手动登录等待，含"身份元素须刷新才出现"的关键行为。"""

    def test_identity_appears_only_after_reload(self) -> None:
        # 扫码成功后 cookie 已落但页面不刷新：身份元素只在 reload 后出现
        page = _FakeStatePage(identity_count=0)

        def on_reload() -> None:
            page.identity_count = 1

        page.on_reload = on_reload  # type: ignore[method-assign]
        ok = wait_logged_in(cast("Page", page), "a.member", timeout_s=5, reload_every_s=0, poll_s=0)
        self.assertTrue(ok)
        self.assertGreaterEqual(page.reloads, 1)

    def test_identity_present_immediately(self) -> None:
        page = _FakeStatePage(identity_count=1)
        self.assertTrue(wait_logged_in(cast("Page", page), "a.member", timeout_s=5, poll_s=0))
        self.assertEqual(page.reloads, 0)  # 检测先于刷新完成，不打扰用户

    def test_timeout_returns_false(self) -> None:
        page = _FakeStatePage(identity_count=0)
        self.assertFalse(wait_logged_in(cast("Page", page), "a.member", timeout_s=0.02, poll_s=0))


class TestWaitWallCleared(unittest.TestCase):
    """wait_wall_cleared：等用户手动过墙，墙消失即 True。"""

    def test_cleared_after_manual_pass(self) -> None:
        page = _FakeStatePage(url="https://verify.meituan.com/v2/app")
        original_wait = page.wait_for_timeout

        def wait(ms: int) -> None:
            # 第 2 次轮询前用户已过墙：302 回原地址
            page.url = "https://www.dianping.com/shanghai/ch10/g508r7?response_code=ok"
            original_wait(ms)

        page.wait_for_timeout = wait  # type: ignore[method-assign]
        self.assertTrue(wait_wall_cleared(cast("Page", page), timeout_s=5, poll_s=0))

    def test_still_walled_timeout(self) -> None:
        page = _FakeStatePage(url="https://verify.meituan.com/v2/app")
        self.assertFalse(wait_wall_cleared(cast("Page", page), timeout_s=0.02, poll_s=0))


# ---------- launch_browser_persistent / 回退链 ----------
_NO_AUTO_INSTALL = {"BAIBAO_BROWSER_AUTO_INSTALL": "false"}


class TestLaunchBrowserPersistent(unittest.TestCase):
    """launch_browser_persistent：低调默认值 + 与 launch_browser 同一条浏览器选择链。"""

    def test_builtin_success_lowprofile_defaults(self) -> None:
        chromium = _StubChromium()
        ctx = launch_browser_persistent(
            cast("Playwright", _StubPlaywright(chromium)), user_data_dir="site_profile",
        )
        self.assertEqual(ctx, ("ctx", "site_profile"))
        (kwargs,) = chromium.attempts
        self.assertEqual(kwargs["user_data_dir"], "site_profile")
        self.assertFalse(kwargs["headless"])                      # 默认有头
        self.assertEqual(kwargs["locale"], "zh-CN")
        self.assertNotIn("viewport", kwargs)                      # 默认不模拟视口（跟随真实窗口）
        self.assertIs(kwargs["no_viewport"], True)                # Python 版 viewport=None 只是"不传"，关闭仿真须显式
        self.assertIn("--start-maximized", kwargs["args"])        # 有头默认最大化
        self.assertNotIn("channel", kwargs)
        self.assertNotIn("executable_path", kwargs)
        self.assertIn("--disable-blink-features=AutomationControlled", kwargs["args"])

    def test_own_window_args_skip_start_maximized(self) -> None:
        """调用方自定窗口参数时不强加 --start-maximized（按调用方的来）。"""
        chromium = _StubChromium()
        launch_browser_persistent(
            cast("Playwright", _StubPlaywright(chromium)),
            user_data_dir="p", args=["--window-size=1200,800"],
        )
        self.assertEqual(
            chromium.attempts[0]["args"],
            ["--window-size=1200,800", "--disable-blink-features=AutomationControlled"],
        )

    def test_headless_skips_start_maximized(self) -> None:
        chromium = _StubChromium()
        launch_browser_persistent(
            cast("Playwright", _StubPlaywright(chromium)), user_data_dir="p", headless=True,
        )
        self.assertNotIn("--start-maximized", chromium.attempts[0]["args"])
        self.assertNotIn("no_viewport", chromium.attempts[0])              # 无头保持框架默认视口

    def test_pathlib_user_data_dir_accepted(self) -> None:
        from pathlib import Path

        chromium = _StubChromium()
        launch_browser_persistent(
            cast("Playwright", _StubPlaywright(chromium)),
            user_data_dir=Path("prof") / "site",
        )
        self.assertEqual(chromium.attempts[0]["user_data_dir"], os.fspath(Path("prof") / "site"))

    def test_automation_flag_not_duplicated(self) -> None:
        chromium = _StubChromium()
        launch_browser_persistent(
            cast("Playwright", _StubPlaywright(chromium)),
            user_data_dir="p",
            args=["--disable-blink-features=AutomationControlled", "--lang=zh-CN"],
        )
        self.assertEqual(
            chromium.attempts[0]["args"],
            ["--disable-blink-features=AutomationControlled", "--lang=zh-CN", "--start-maximized"],
        )

    def test_explicit_viewport_and_slow_mo_forwarded(self) -> None:
        chromium = _StubChromium()
        launch_browser_persistent(
            cast("Playwright", _StubPlaywright(chromium)), user_data_dir="p",
            viewport={"width": 1366, "height": 900}, slow_mo=50,
        )
        kwargs = chromium.attempts[0]
        self.assertEqual(kwargs["viewport"], {"width": 1366, "height": 900})
        self.assertEqual(kwargs["slow_mo"], 50)

    def test_fallback_to_local_channel_when_builtin_missing(self) -> None:
        chromium = _StubChromium(fail_builtins=1)
        with patch.dict(os.environ, _NO_AUTO_INSTALL):
            launch_browser_persistent(
                cast("Playwright", _StubPlaywright(chromium)), user_data_dir="p",
            )
        # 尝试序列：内置（失败）→ channel chrome（成功）；不再往下试 msedge
        self.assertEqual(
            [(a.get("channel"), a.get("executable_path")) for a in chromium.attempts],
            [(None, None), ("chrome", None)],
        )

    def test_fallback_skips_to_msedge_when_chrome_missing(self) -> None:
        chromium = _StubChromium(fail_builtins=1, fail_channels={"chrome"})
        with patch.dict(os.environ, _NO_AUTO_INSTALL):
            launch_browser_persistent(
                cast("Playwright", _StubPlaywright(chromium)), user_data_dir="p",
            )
        self.assertEqual(
            [a.get("channel") for a in chromium.attempts], [None, "chrome", "msedge"],
        )

    def test_explicit_chrome_path_used_before_channels(self) -> None:
        chromium = _StubChromium(fail_builtins=1)
        with patch.dict(os.environ, _NO_AUTO_INSTALL):
            launch_browser_persistent(
                cast("Playwright", _StubPlaywright(chromium)), user_data_dir="p",
                chrome_path=r"C:\chrome.exe",
            )
        self.assertEqual(chromium.attempts[1]["executable_path"], r"C:\chrome.exe")

    def test_force_builtin_reraises_when_missing(self) -> None:
        chromium = _StubChromium(fail_builtins=1)
        with (
            patch.dict(os.environ, _NO_AUTO_INSTALL),
            self.assertRaisesRegex(RuntimeError, "内置 Chromium 缺失"),
        ):
            launch_browser_persistent(
                cast("Playwright", _StubPlaywright(chromium)), user_data_dir="p",
                use_builtin_chromium=True,
            )


class TestLaunchBrowserChainRegression(unittest.TestCase):
    """launch_browser（重构后）：普通启动共用同一条选择链，行为不变。"""

    def test_builtin_success(self) -> None:
        chromium = _StubChromium()
        browser = launch_browser(cast("Playwright", _StubPlaywright(chromium)))
        self.assertIsInstance(browser, _StubBrowser)
        (kwargs,) = chromium.attempts
        self.assertFalse(kwargs["headless"])
        self.assertNotIn("slow_mo", kwargs)

    def test_fallback_chain_same_as_persistent(self) -> None:
        chromium = _StubChromium(fail_builtins=1, fail_channels={"chrome"})
        with patch.dict(os.environ, _NO_AUTO_INSTALL):
            launch_browser(cast("Playwright", _StubPlaywright(chromium)))
        self.assertEqual(
            [a.get("channel") for a in chromium.attempts], [None, "chrome", "msedge"],
        )

    def test_headless_and_slow_mo_forwarded(self) -> None:
        chromium = _StubChromium()
        launch_browser(
            cast("Playwright", _StubPlaywright(chromium)), headless=True, slow_mo=30,
        )
        kwargs = chromium.attempts[0]
        self.assertTrue(kwargs["headless"])
        self.assertEqual(kwargs["slow_mo"], 30)


# ---------- launch_browser 有头铺满（context 跟随窗口 + 最大化） ----------
_FHD = (1920, 1080)


class TestLaunchBrowserFollowWindow(unittest.TestCase):
    """launch_browser 有头铺满：context 默认跟随真实窗口（no_viewport），auto 档逐窗口最大化。

    背景：context 只要带 viewport（默认 1280×720），Playwright 就把 OS 窗口改成 viewport+边框，
    启动参数 --window-size 被盖掉——只注入启动参数时窗口仍是 1296×808。
    """

    def _launch(self, chromium: _StubChromium, **kw: Any) -> _StubBrowser:
        with patch("baibao.autotest.browser._detect_screen_size", return_value=_FHD):
            return cast(
                "_StubBrowser", launch_browser(cast("Playwright", _StubPlaywright(chromium)), **kw),
            )

    def test_auto_maximizes_and_context_follows_window(self) -> None:
        chromium = _StubChromium()
        browser = self._launch(chromium)
        # 启动参数仍是铺满三件套（只决定窗口初始尺寸）
        self.assertEqual(
            chromium.attempts[0]["args"],
            ["--window-position=0,0", "--window-size=1920,1080", "--force-device-scale-factor=1"],
        )
        with patch("baibao.autotest.browser._maximize_window") as maximize:
            ctx = browser.new_context()
            self.assertEqual(browser.contexts, [{"no_viewport": True}])    # 默认不模拟 viewport
            page = ctx.new_page()
            self.assertIs(page.context, ctx)
            maximize.assert_called_once_with(page)                          # 页面建出来即最大化所在窗口

    def test_browser_new_page_follows_window_and_maximizes(self) -> None:
        chromium = _StubChromium()
        browser = self._launch(chromium)
        with patch("baibao.autotest.browser._maximize_window") as maximize:
            page = browser.new_page()
            self.assertEqual(browser.pages, [{"no_viewport": True}])
            maximize.assert_called_once_with(page)

    def test_explicit_viewport_untouched(self) -> None:
        """显式 viewport（如小屏 RDP 上固定 1080p 复现大屏布局）不干预：窗口照旧缩回 viewport+边框。"""
        chromium = _StubChromium()
        browser = self._launch(chromium)
        with patch("baibao.autotest.browser._maximize_window") as maximize:
            viewport = {"width": 1920, "height": 1080}
            browser.new_context(viewport=viewport, storage_state="s.json").new_page()
            browser.new_context(no_viewport=False).new_page()
            self.assertEqual(
                browser.contexts,
                [{"viewport": viewport, "storage_state": "s.json"}, {"no_viewport": False}],
            )
            maximize.assert_not_called()

    def test_explicit_size_follows_window_without_maximize(self) -> None:
        """window_size="宽x高"：context 跟随窗口才不被缩回，但不强行最大化。"""
        chromium = _StubChromium()
        browser = self._launch(chromium, window_size="1600x900")
        self.assertEqual(
            chromium.attempts[0]["args"],
            ["--window-position=0,0", "--window-size=1600,900", "--force-device-scale-factor=1"],
        )
        with patch("baibao.autotest.browser._maximize_window") as maximize:
            browser.new_context().new_page()
            maximize.assert_not_called()
        self.assertEqual(browser.contexts, [{"no_viewport": True}])

    def test_detect_failure_still_follows_and_maximizes(self) -> None:
        """OS 实测失败（无显示器/探测异常）：不注入窗口参数，最大化兜底。"""
        chromium = _StubChromium()
        with patch("baibao.autotest.browser._detect_screen_size", return_value=None):
            browser = cast(
                "_StubBrowser", launch_browser(cast("Playwright", _StubPlaywright(chromium))),
            )
        self.assertNotIn("args", chromium.attempts[0])
        with patch("baibao.autotest.browser._maximize_window") as maximize:
            browser.new_context().new_page()
            maximize.assert_called_once()

    def test_default_escape_hatch_keeps_stock_behavior(self) -> None:
        """window_size="default"：不注入参数、不改 context 默认——框架原生 1280×720。"""
        chromium = _StubChromium()
        browser = self._launch(chromium, window_size="default")
        self.assertNotIn("args", chromium.attempts[0])
        with patch("baibao.autotest.browser._maximize_window") as maximize:
            browser.new_context().new_page()
            browser.new_page()
        self.assertEqual(browser.contexts, [{}])
        self.assertEqual(browser.pages, [{}])
        maximize.assert_not_called()

    def test_headless_untouched(self) -> None:
        chromium = _StubChromium()
        browser = self._launch(chromium, headless=True)
        self.assertNotIn("args", chromium.attempts[0])
        browser.new_context()
        self.assertEqual(browser.contexts, [{}])

    def test_invalid_window_size_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "window_size 仅支持"):
            self._launch(_StubChromium(), window_size="big")

    def test_auto_viewport_follows_window(self) -> None:
        """LoginCfg.viewport 的默认值（AutoViewport）与 viewport=None 在有头铺满浏览器上等同"没指定"。"""
        chromium = _StubChromium()
        browser = self._launch(chromium)
        with patch("baibao.autotest.browser._maximize_window") as maximize:
            browser.new_context(storage_state="s.json", viewport=LoginCfg().viewport).new_page()
            browser.new_context(viewport=None).new_page()
        self.assertEqual(
            browser.contexts,
            [{"storage_state": "s.json", "no_viewport": True}, {"no_viewport": True}],
        )
        self.assertEqual(maximize.call_count, 2)

    def test_auto_viewport_without_follow_is_plain_1920x1080(self) -> None:
        """无头等不铺满的情况：AutoViewport 就是普通 dict，固定 1920×1080（原行为不变）。"""
        chromium = _StubChromium()
        browser = self._launch(chromium, headless=True)
        browser.new_context(viewport=LoginCfg().viewport)
        self.assertEqual(browser.contexts, [{"viewport": {"width": 1920, "height": 1080}}])
        self.assertEqual(json.dumps(LoginCfg().viewport), '{"width": 1920, "height": 1080}')

    def test_login_context_follows_window_by_default(self) -> None:
        """login_context 默认配置：有头铺满浏览器上不模拟 viewport，页面建出来即最大化。"""
        with tempfile.TemporaryDirectory() as tmp:
            auth_dir = Path(tmp)
            state = auth_dir / "admin.json"
            state.write_text("{}", encoding="utf-8")
            state.with_suffix(".meta.json").write_text(
                json.dumps({"username": "u", "base_url": normalize_base_url("http://t")}),
                encoding="utf-8",
            )
            chromium = _StubChromium()
            browser = self._launch(chromium)
            with patch("baibao.autotest.browser._maximize_window") as maximize:
                _, page = login_context(
                    cast("Browser", browser), LoginCfg(), auth_dir, "admin", "http://t", "u", "p",
                )
            self.assertEqual(browser.contexts, [{"storage_state": str(state), "no_viewport": True}])
            maximize.assert_called_once_with(page)

    def test_login_context_explicit_viewport_stays_fixed(self) -> None:
        """显式赋普通 dict（小屏远程桌面固定 1080p 复现大屏）：有头也不跟随、不最大化。"""
        with tempfile.TemporaryDirectory() as tmp:
            auth_dir = Path(tmp)
            state = auth_dir / "admin.json"
            state.write_text("{}", encoding="utf-8")
            state.with_suffix(".meta.json").write_text(
                json.dumps({"username": "u", "base_url": normalize_base_url("http://t")}),
                encoding="utf-8",
            )
            chromium = _StubChromium()
            browser = self._launch(chromium)
            fixed = {"width": 1920, "height": 1080}
            with patch("baibao.autotest.browser._maximize_window") as maximize:
                login_context(
                    cast("Browser", browser), LoginCfg(viewport=fixed), auth_dir, "admin",
                    "http://t", "u", "p",
                )
            self.assertEqual(browser.contexts, [{"storage_state": str(state), "viewport": fixed}])
            maximize.assert_not_called()


class _FakeCdpSession:
    def __init__(self) -> None:
        self.commands: list[tuple[str, dict[str, Any] | None]] = []
        self.detached = False

    def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.commands.append((method, params))
        return {"windowId": 7}

    def detach(self) -> None:
        self.detached = True


class _FakeCdpContext:
    def __init__(self, cdp: _FakeCdpSession) -> None:
        self._cdp = cdp

    def new_cdp_session(self, _page: Any) -> _FakeCdpSession:
        return self._cdp


class TestMaximizeWindow(unittest.TestCase):
    """_maximize_window：对 page 所在窗口下发最大化，失败静默。"""

    def test_sets_window_state_maximized(self) -> None:
        cdp = _FakeCdpSession()
        page = _StubPage()
        page.context = cast("Any", _FakeCdpContext(cdp))
        _maximize_window(cast("Page", page))
        self.assertEqual(
            cdp.commands,
            [
                ("Browser.getWindowForTarget", None),
                ("Browser.setWindowBounds", {"windowId": 7, "bounds": {"windowState": "maximized"}}),
            ],
        )
        self.assertTrue(cdp.detached)

    def test_failure_is_silent(self) -> None:
        class _BrokenContext:
            def new_cdp_session(self, _page: Any) -> Any:
                raise RuntimeError("stub: 无窗口")

        page = _StubPage()
        page.context = cast("Any", _BrokenContext())
        _maximize_window(cast("Page", page))    # 不抛


if __name__ == "__main__":
    unittest.main()
