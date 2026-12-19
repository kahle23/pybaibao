"""baibao.net.web.probes 单元测试：ping 解析、IP 归属地、HTTP/2 探测、资源分析、并发下载。"""

import platform
import subprocess
from typing import Any
from urllib.parse import urlparse

import pytest

from baibao.net.web import probes
from baibao.net.web.http_timing import HttpTiming
from tests.net.web.conftest import CSS_BODY, JS_BODY

_WIN_ZH = (
    "\r\n正在 Ping 1.2.3.4 具有 32 字节的数据:\r\n\r\n"
    "来自 1.2.3.4 的回复: 字节=32 时间=28ms TTL=52\r\n"
    "来自 1.2.3.4 的回复: 字节=32 时间=27ms TTL=52\r\n"
    "请求超时。\r\n"
    "来自 1.2.3.4 的回复: 字节=32 时间=150ms TTL=52\r\n\r\n"
    "1.2.3.4 的 Ping 统计信息:\r\n    数据包: 已发送 = 4，已接收 = 3，丢失 = 1 (25% 丢失)，"
).encode("gbk")
_WIN_EN_ALL_LOST = (
    b"Pinging 1.2.3.4 with 32 bytes of data:\r\nRequest timed out.\r\nRequest timed out.\r\n\r\n"
)
_WIN_EN_DEAD = (
    b"Ping request could not find host nope.invalid. Please check the name and try again.\r\n"
)
_LINUX = (
    b"PING 1.2.3.4 (1.2.3.4) 56(84) bytes of data.\n"
    b"64 bytes from 1.2.3.4: icmp_seq=1 ttl=52 time=28.5 ms\n"
    b"64 bytes from 1.2.3.4: icmp_seq=2 ttl=52 time=29.1 ms\n\n"
    b"--- 1.2.3.4 ping statistics ---\n2 packets transmitted, 2 received, 0% packet loss\n"
)


def _stub_ping(monkeypatch: pytest.MonkeyPatch, system: str, stdout: bytes) -> dict[str, Any]:
    """把平台与 ping 进程都换成桩，返回调用记录（cmd / env / timeout）。"""
    seen: dict[str, Any] = {}

    def run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        seen.update(cmd=cmd, env=kwargs.get("env"), timeout=kwargs.get("timeout"))
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr=b"")

    monkeypatch.setattr(platform, "system", lambda: system)
    monkeypatch.setattr(subprocess, "run", run)
    return seen


def test_ping_stats_windows_zh(monkeypatch: pytest.MonkeyPatch) -> None:
    """中文 Windows：按"时间=xxms"解析延迟、按 TTL 数应答；-w 用毫秒。"""
    seen = _stub_ping(monkeypatch, "Windows", _WIN_ZH)
    stats = probes.ping_stats("1.2.3.4", 4, 2.0)
    assert stats.sent == 4 and stats.recv == 3
    assert stats.loss == pytest.approx(0.25)
    assert stats.times == [0.028, 0.027, 0.150]
    assert stats.min == 0.027 and stats.max == 0.150 and stats.avg == pytest.approx(0.0683, abs=1e-3)
    assert stats.error is None
    assert seen["cmd"] == ["ping", "-n", "4", "-w", "2000", "1.2.3.4"]
    assert seen["env"] is None and seen["timeout"] == pytest.approx(4 * 3 + 10)


def test_ping_stats_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    """Linux：time=xx ms 可带小数；-W 用秒；LC_ALL=C 固定英文输出。"""
    seen = _stub_ping(monkeypatch, "Linux", _LINUX)
    stats = probes.ping_stats("1.2.3.4", 2, 2.0)
    assert stats.recv == 2 and stats.loss == 0 and stats.times == [0.0285, 0.0291]
    assert seen["cmd"] == ["ping", "-c", "2", "-W", "2", "1.2.3.4"]
    assert seen["env"]["LC_ALL"] == "C"


def test_ping_stats_macos_wait_in_milliseconds(monkeypatch: pytest.MonkeyPatch) -> None:
    """macOS 的 -W 单位是毫秒，不能照搬 Linux 的秒（否则全判丢包）。"""
    seen = _stub_ping(monkeypatch, "Darwin", _LINUX)
    probes.ping_stats("1.2.3.4", 2, 2.0)
    assert seen["cmd"] == ["ping", "-c", "2", "-W", "2000", "1.2.3.4"]


def test_ping_stats_all_lost_is_not_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """全部无应答：丢包 100%，但 ping 是发出去了的（多半目标禁 ICMP），error 留空。"""
    _stub_ping(monkeypatch, "Windows", _WIN_EN_ALL_LOST)
    stats = probes.ping_stats("1.2.3.4", 2, 2.0)
    assert stats.recv == 0 and stats.loss == 1.0 and stats.min is None and stats.avg is None
    assert stats.error is None


def test_ping_stats_dead_target_reports_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    """目标解析不了：ping 根本没发出去，不能算 100% 丢包，error 带原始提示。"""
    _stub_ping(monkeypatch, "Windows", _WIN_EN_DEAD)
    stats = probes.ping_stats("nope.invalid", 2, 2.0)
    assert stats.error is not None and "could not find host" in stats.error


def _timing(text: str) -> HttpTiming:
    return HttpTiming(url="u", url_final="u", ip="1.1.1.1", status=200, body_text=text)


def test_geo_prefers_ipapi(monkeypatch: pytest.MonkeyPatch) -> None:
    """首选 ip-api.com（国内可达性好）：中文字段映射、归属地串去掉相邻重复。"""
    calls: list[str] = []

    def fake_timed_get(url: str, **kwargs: Any) -> HttpTiming:
        calls.append(url)
        return _timing(
            '{"status":"success","country":"中国","regionName":"上海","city":"上海",'
            '"isp":"电信","org":"T","as":"AS4134 telecom"}'
        )

    monkeypatch.setattr(probes, "timed_get", fake_timed_get)
    geo = probes.lookup_geo("1.2.3.4")
    assert geo.source == "ip-api.com" and geo.overseas is False
    assert geo.location == "中国 上海" and geo.org == "电信"
    assert calls == ["http://ip-api.com/json/1.2.3.4?lang=zh-CN&fields=status,country,regionName,city,isp,org,as"]


def test_geo_falls_back_to_ipinfo(monkeypatch: pytest.MonkeyPatch) -> None:
    """首选源返回异常时回退 ipinfo.io。"""

    def fake_timed_get(url: str, **kwargs: Any) -> HttpTiming:
        if "ip-api.com" in url:
            return _timing('{"status":"fail","message":"private range"}')
        return _timing('{"country":"US","region":"California","city":"Los Angeles","org":"AS13335 Cloudflare"}')

    monkeypatch.setattr(probes, "timed_get", fake_timed_get)
    geo = probes.lookup_geo("8.8.8.8")
    assert geo.source == "ipinfo.io" and geo.overseas is True
    assert geo.location == "US California Los Angeles" and geo.org == "AS13335 Cloudflare"


def test_geo_all_sources_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    """两个源都失败：报错里带上每个源的失败原因。"""

    def fake_timed_get(url: str, **kwargs: Any) -> HttpTiming:
        raise OSError("boom")

    monkeypatch.setattr(probes, "timed_get", fake_timed_get)
    with pytest.raises(RuntimeError, match="全部归属地源失败.*ip-api.com.*ipinfo.io"):
        probes.lookup_geo("8.8.8.8")


@pytest.mark.parametrize(
    "country, region, overseas",
    [
        ("中国", "上海", False),
        ("中国", "香港", True),  # ip-api 中文：国家是中国，地区是香港
        ("中国", "台湾", True),
        ("CN", "Beijing", False),
        ("US", "California", True),
        ("HK", "Hong Kong", True),  # ipinfo：国家码 HK
        ("", "", False),  # 没查到国家：无法判断，按境内
    ],
)
def test_is_overseas(country: str, region: str, overseas: bool) -> None:
    """境内看国家；港澳台在两个源里写法不同（中国+香港 / HK），都判境外。"""
    assert probes._is_overseas(country, region) is overseas


@pytest.mark.parametrize("text", [None, "", "not json", "[1, 2]", '"str"'])
def test_json_object_rejects_non_object(text: str | None) -> None:
    """不是 JSON 对象的一律当空对象，交给调用方按"返回异常"处理。"""
    assert probes._json_object(text) == {}
    assert probes._json_object('{"a": 1}') == {"a": 1}


def test_extract_assets_dedupes_and_absolutizes() -> None:
    """相对地址转绝对、去重保序，并数出 modulepreload 个数。"""
    html = (
        '<link rel="stylesheet" href="/assets/app.css?v=1">'
        '<link rel="modulepreload" href="/assets/chunk-1.js">'
        '<script type="module" src="/assets/index-abc.js?v=2"></script>'
        '<script src="lib/late.js"></script>'
        '<script src="/assets/index-abc.js?v=2"></script>'
    )
    assets, preload = probes.extract_assets(html, "https://example.com/app/")
    assert assets == [
        "https://example.com/assets/app.css?v=1",
        "https://example.com/assets/chunk-1.js",
        "https://example.com/assets/index-abc.js?v=2",
        "https://example.com/app/lib/late.js",
    ]
    assert preload == 1
    assert probes.extract_assets("<html><body>plain</body></html>", "https://example.com/") == ([], 0)


def test_pick_throughput_target() -> None:
    """没有大小可参考时：优先主入口 index-*.js，其次第一个 JS，都没有就退回页面本身。"""
    base = "https://example.com/"
    assert probes.pick_throughput_target(
        ["https://e.com/a.css", "https://e.com/assets/index-abc.js"], base,
    ) == "https://e.com/assets/index-abc.js"
    assert probes.pick_throughput_target(
        ["https://e.com/a.css", "https://e.com/vendor.js?v=1"], base,
    ) == "https://e.com/vendor.js?v=1"
    assert probes.pick_throughput_target(["https://e.com/a.css"], base) == base
    assert probes.pick_throughput_target([], base) == base


def test_pick_throughput_target_prefers_largest_same_origin_asset() -> None:
    """有 HEAD 采样大小：取同源资源里最大的那个；跨域资源走的是别家 CDN 的路径，不算数。"""
    base = "https://example.com/app/"
    assets = [
        "https://example.com/assets/index-abc.js",
        "https://example.com/assets/vendor-big.js",
        "https://cdn.other.com/assets/huge.js",
        "https://example.com/assets/unknown.js",
    ]
    sizes = {
        assets[0]: 300_000,
        assets[1]: 900_000,
        assets[2]: 5_000_000,  # 最大，但不同源
        assets[3]: None,  # 没采到大小
    }
    assert probes.pick_throughput_target(assets, base, sizes) == assets[1]
    # 采到的全是跨域的 / 都没采到：退回启发式
    assert probes.pick_throughput_target(
        assets[:1], base, {assets[2]: 5_000_000},
    ) == assets[0]
    assert probes.pick_throughput_target(assets[:1], base, {assets[0]: None}) == assets[0]
    assert probes.pick_throughput_target(assets[:1], base, {}) == assets[0]


def test_pick_throughput_target_without_same_origin_assets() -> None:
    """首页的 JS/CSS 全在别的域名上（百度就这样）：首页够大就用首页；退而求其次用跨域资源里最大的。

    回归：曾按名字选中跨域的 1 KB 小文件（名字里带 index-），放着几百 KB 的首页不用，整轮吞吐测试作废。
    """
    base = "https://www.baidu.com/"
    assets = [
        "https://pss.bdstatic.com/static/superman/js/lib/jquery-1.js",  # 144 KB
        "https://pss.bdstatic.com/static/superman/js/s_super_index-895c.js",  # 1 KB，名字带 index-
    ]
    sizes: dict[str, int | None] = {assets[0]: 143_929, assets[1]: 1121}

    # 首页够大：一定同源，比跨域资源更能代表本站
    assert probes.pick_throughput_target(assets, base, sizes, page_bytes=156_900) == base
    # 首页太小（不到 32 KB）：用跨域资源里最大的，而不是名字带 index- 的小文件
    assert probes.pick_throughput_target(assets, base, sizes, page_bytes=1500) == assets[0]
    # 跨域资源也没采到大小：才按名字找
    assert probes.pick_throughput_target(assets, base, None, page_bytes=1500) == assets[1]
    # "够大"的门槛由调用方定
    assert probes.pick_throughput_target(assets, base, sizes, 40 * 1024, 64 * 1024) == assets[0]


def test_pick_throughput_target_by_name_prefers_same_origin() -> None:
    """没采到大小、按名字找主入口：同源的优先于跨域的同名文件；没有同源资源才轮到跨域的。"""
    base = "https://example.com/"
    assets = ["https://cdn.other.com/static/index-aaa.js", "https://example.com/assets/index-bbb.js"]
    assert probes.pick_throughput_target(assets, base) == assets[1]
    cross = ["https://cdn.other.com/a.css", "https://cdn.other.com/index-aaa.js"]
    assert probes.pick_throughput_target(cross, base) == cross[1]


def test_head_sizes_and_head_unsupported(site: str) -> None:
    """HEAD 采样拿到 Content-Length；服务器对 HEAD 不回大小的记 None。"""
    js, css, bare = f"{site}/assets/index-abc123.js", f"{site}/assets/app.css", f"{site}/head-no-length"
    sizes = probes.head_sizes([js, css, bare], timeout=5.0, insecure=False)
    assert sizes[js] == len(JS_BODY) and sizes[css] == len(CSS_BODY) and sizes[bare] is None
    assert len(probes.head_sizes([js, css], 5.0, False, limit=1)) == 1  # 只采样前 limit 个


def test_concurrent_download(site: str) -> None:
    """N 路并发全部成功：合计吞吐为正、最慢流有值、逐流速度条数等于成功数。"""
    r = probes.concurrent_download(f"{site}/assets/index-abc123.js", 4, timeout=5.0, insecure=False)
    assert r.streams == 4 and r.ok == 4 and r.fail == 0 and r.errors == []
    assert r.agg_speed > 0 and r.slowest is not None and r.slowest > 0
    assert len(r.per_stream_speed) == 4


def test_concurrent_download_all_fail() -> None:
    """全部失败：不计吞吐、最慢流为 None，每路的报错都留着。"""
    r = probes.concurrent_download("ftp://127.0.0.1/x.js", 3, timeout=5.0, insecure=False)
    assert r.ok == 0 and r.fail == 3 and len(r.errors) == 3
    assert r.agg_speed == 0.0 and r.slowest is None and r.per_stream_speed == []


def test_probes_forward_user_agent_and_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """资源 HEAD 采样与并发下载都带上指定的 UA；并发下载还带上下载上限：一次检测里请求同身份、吞吐同口径。"""
    seen: list[dict[str, Any]] = []

    def fake(url: str, **kwargs: Any) -> HttpTiming:
        seen.append(kwargs)
        return HttpTiming(url=url, url_final=url, ip="1.2.3.4", status=200, headers={"content-length": "10"})

    monkeypatch.setattr(probes, "timed_get", fake)
    sizes = probes.head_sizes(["http://x/a.js"], 5.0, False, user_agent="ua/1")
    streams = probes.concurrent_download("http://x/a.js", 3, 5.0, False, user_agent="ua/1",
                                         max_body=1000, max_seconds=2.0)
    assert sizes == {"http://x/a.js": 10} and streams.ok == 3
    assert [k.get("user_agent") for k in seen] == ["ua/1"] * 4
    assert seen[0].get("max_body") is None  # HEAD 采样不带下载上限
    assert all(k.get("max_body") == 1000 and k.get("max_seconds") == 2.0 for k in seen[1:])


def test_probe_h2_against_plain_http_returns_empty(site: str) -> None:
    """对非 TLS 端口握手失败：返回空串表示"探测失败"，不抛错。"""
    parsed = urlparse(site)
    assert probes.probe_h2(parsed.hostname or "127.0.0.1", parsed.port or 80, timeout=3.0) == ""
