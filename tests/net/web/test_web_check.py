"""baibao.net.web.check 单元测试：编排流程、RTT 扣除、同尺寸对照、自动结论（本地服务 + 桩，不依赖外网）。"""

import json
import socket
import ssl
import statistics
from collections.abc import Callable
from typing import Any

import pytest

import baibao.net.web.check as wc
from baibao.net.web import probes
from baibao.net.web._fmt import fmt_bs, fmt_bytes
from baibao.net.web.check import (
    AssetSummary,
    WebCheckOptions,
    WebCheckResult,
    build_conclusions,
    check_website,
    normalize_url,
)
from baibao.net.web.http_timing import (
    USER_AGENT,
    ConnectFailure,
    HttpTiming,
    create_ssl_context,
)
from baibao.net.web.probes import ConcurrentResult, GeoInfo, PingStats
from tests.net.web.conftest import (
    CHUNK_BODY,
    CSS_BODY,
    DRIP_CHUNK,
    DRIP_CHUNKS,
    HTML,
    JS_BODY,
)


def _timing(wire: int = 1200, body: int = 1000, **extra: Any) -> HttpTiming:
    """默认 0.1 s 传完的 200 样本；额外字段按名覆盖（如 total=0.5 改出别的速度、status=404 改出错误页）。"""
    fields: dict[str, Any] = {"url": "u", "url_final": "u", "ip": "127.0.0.1", "status": 200,
                              "wire_total": wire, "body_wire": body, "total": 0.1, "hop_total": 0.1}
    fields.update(extra)
    return HttpTiming(**fields)


def _result(**overrides: Any) -> WebCheckResult:
    base: dict[str, Any] = {"url": "https://x/", "host": "x", "tested_at": "t",
                            "python": "3.10", "platform": "p", "runs": 1, "streams": (4, 8)}
    base.update(overrides)
    return WebCheckResult(**base)


def _opts(**overrides: Any) -> WebCheckOptions:
    base: dict[str, Any] = {"runs": 2, "streams": (2,), "ping_count": 2,
                            "no_geo": True, "no_control": True}
    base.update(overrides)
    return WebCheckOptions(**base)


def _fixed_resolve(host: str, port: int | None = None) -> tuple[list[str], float]:
    """resolve_host 桩：不查 DNS，固定回一个地址。"""
    return ["1.2.3.4"], 0.0


def _always_h2(host: str, port: int = 443, timeout: float = 15.0, insecure: bool = False) -> str:
    """probe_h2 桩：不握手，固定回 h2。"""
    return "h2"


def _stub_https_site(monkeypatch: pytest.MonkeyPatch) -> None:
    """把 https 目标的 DNS 与 HTTP/2 探测换成桩：用例只关心后面的首页请求。"""
    monkeypatch.setattr(wc, "resolve_host", _fixed_resolve)
    monkeypatch.setattr(wc, "probe_h2", _always_h2)


# ---------------------------------------------------------------- 编排流程

def test_check_local_site(site: str, no_ping: PingStats) -> None:
    """整套流程打本地服务：各步数据齐全、无异常、进度号连续（跳过的步骤不占号）。"""
    progress: list[str] = []
    d = check_website(f"{site}/", _opts(), on_progress=progress.append)

    assert d.fatal is None and d.errors == {}
    assert d.url == f"{site}/" and d.host == "127.0.0.1" and d.ip_all == ["127.0.0.1"]
    assert len(d.home_runs) == 2 and d.status == 200
    assert d.ttfb_med is not None and d.page_med is not None and d.server_pure_med is not None
    assert d.rtt == pytest.approx(0.0015)  # RTT 取 ping 平均
    assert d.server_pure_med == pytest.approx(max(0.0, (d.server_phase_med or 0) - 0.0015))
    assert d.assets.total == 4 and d.assets.modulepreload == 2
    assert d.assets.html_bytes == len(HTML)  # 首页是纯 ASCII，解码后字节数即字符数
    assert d.assets.target == f"{site}/assets/index-abc123.js"
    assert d.assets.sampled_bytes == len(JS_BODY) + len(CSS_BODY) + 2 * len(CHUNK_BODY)
    assert d.assets.est_wire == pytest.approx(d.assets.sampled_bytes / 3)
    # 首屏下载时间用传输段速度估（不含握手）；单流速度出来后才算得出
    est_wire = d.assets.est_wire
    assert est_wire is not None
    expected = est_wire / statistics.median(r.transfer_speed for r in d.single_runs)
    assert d.assets.est_firstload_sec == pytest.approx(expected)
    assert len(d.single_runs) == 2 and d.single_speed_med and d.single_speed_med > 0
    assert [c.streams for c in d.conc] == [2] and d.conc[0].ok == 2
    # 并发每档测多轮取中位（runs=2 → 2 轮），各轮吞吐留在 agg_speeds 里，agg_speed 就是它们的中位数
    assert len(d.conc[0].agg_speeds) == 2 and d.conc[0].agg_speed == pytest.approx(
        statistics.median(d.conc[0].agg_speeds))
    assert any("2 路: " in p and "2 轮取中位" in p for p in progress)
    assert d.dom_speed is None and d.intl_speed_same is None  # --no-control
    assert d.conclusions[-1] == "[提示] 结果只是此刻的快照，建议早 / 中 / 晚各测一次对比"
    json.dumps(d.to_dict())  # 原始数据可直接落 JSON

    titles = [p for p in progress if p.startswith("[")]
    assert titles == [
        "[1/6] DNS 解析", "[2/6] ping x2", "[3/6] 首页分阶段计时 x2",
        "[4/6] 首页静态资源", "[5/6] 单流下载吞吐", "[6/6] 并发吞吐（2 路）",
    ]
    assert progress[1] == "  127.0.0.1 -> 127.0.0.1"
    assert any(f"吞吐目标: {site}/assets/index-abc123.js（同源资源）" in p for p in progress)


def test_check_quick_mode(site: str, no_ping: PingStats) -> None:
    """快速模式：采样次数减半（至少 1 次）、只测 4 并发；实际档位记在结果里。"""
    d = check_website(f"{site}/", WebCheckOptions(quick=True, no_geo=True, no_control=True, ping_count=2))
    assert d.runs == 1 and d.streams == (4,)
    assert len(d.home_runs) == 1 and [c.streams for c in d.conc] == [4]
    assert d.conc[0].agg_speeds == [d.conc[0].agg_speed]  # 快速模式每档只测一轮：各轮吞吐就它自己
    assert d.fatal is None


def test_check_dns_failure(monkeypatch: pytest.MonkeyPatch, no_ping: PingStats) -> None:
    """域名解析不了：检测没做成，fatal 带原因，后面的步骤不再跑。"""
    progress: list[str] = []

    def boom(host: str, port: int | None = None) -> list[str]:
        raise socket.gaierror(11001, "getaddrinfo failed")

    monkeypatch.setattr(wc, "resolve_host", boom)
    d = check_website("https://nope.invalid/", _opts(), on_progress=progress.append)
    assert d.fatal is not None and "域名无法解析" in d.fatal and "nope.invalid" in d.fatal
    assert d.host == "nope.invalid" and d.home_runs == []
    assert [p for p in progress if p.startswith("[")] == ["[1/6] DNS 解析"]


def test_check_home_unreachable(monkeypatch: pytest.MonkeyPatch, no_ping: PingStats) -> None:
    """首页每次都打不开：记下每次的报错，fatal 中止，不再往下测吞吐。"""

    def boom(url: str, **kwargs: Any) -> HttpTiming:
        raise ConnectionRefusedError(111, "refused")

    monkeypatch.setattr(wc, "timed_get", boom)
    d = check_website("http://127.0.0.1:1/", _opts())
    assert d.fatal is not None and "首页完全打不开" in d.fatal
    assert sorted(d.errors) == ["首页计时#1", "首页计时#2"]
    assert d.conclusions == ["[异常] 目标完全无法访问。"]
    assert d.single_runs == [] and d.conc == []


#: 首页证书校验失败时的两种提示，按 certifi 用没用上分
HINT_NO_CERTIFI = (
    "[提示] 是证书校验失败：certifi 没用上，根证书只用了本机自带的。"
    "手动执行 pip install certifi 后重跑；公司 TLS 解密网关所致就加 --insecure"
)
HINT_WITH_CERTIFI = (
    "[提示] 是证书校验失败：certifi 和本机的根证书都不认它，"
    "多是公司 TLS 解密网关或内网自签证书，加 --insecure 跳过校验"
)


@pytest.mark.parametrize(
    ("make_exc", "bundle", "hint"),
    [
        (lambda: ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] self-signed certificate"),
         None, HINT_NO_CERTIFI),
        (lambda: ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] self-signed certificate"),
         "roots/cacert.pem", HINT_WITH_CERTIFI),
        (lambda: ssl.SSLError(1, "[SSL: WRONG_VERSION_NUMBER] wrong version number"), None, None),
        (lambda: TimeoutError("timed out"), None, None),
    ],
    ids=["cert-error-without-certifi", "cert-error-with-certifi", "other-tls-error", "timeout"],
)
def test_check_home_failure_cert_hint(monkeypatch: pytest.MonkeyPatch, no_ping: PingStats,
                                      make_exc: Callable[[], Exception], bundle: str | None,
                                      hint: str | None) -> None:
    """首页打不开时：只有证书校验失败才给提示，且按 certifi 用没用上给不同的下一步；别的报错不给。"""
    _stub_https_site(monkeypatch)

    def boom(url: str, **kwargs: Any) -> HttpTiming:
        raise make_exc()

    monkeypatch.setattr(wc, "timed_get", boom)  # 共用夹具已把 certifi 换成"用不上"

    def fake_bundle(auto_install: bool = False) -> str | None:
        assert not auto_install, "这里只问 certifi 用没用上，不该触发安装"
        return bundle

    monkeypatch.setattr(wc, "certifi_bundle", fake_bundle)

    d = check_website("https://example.com/", _opts())

    assert d.fatal is not None and d.single_runs == []
    assert d.conclusions[0] == "[异常] 目标完全无法访问。"
    assert d.conclusions[1:] == ([hint] if hint else [])


def test_check_prepares_tls_context_before_any_request(monkeypatch: pytest.MonkeyPatch, no_ping: PingStats) -> None:
    """TLS 上下文在第一个请求发出之前备好，整套检测只备一次；目标站是 HTTP 又关了对照时用不到，不备。"""
    order: list[str] = []
    real_ctx = create_ssl_context

    def spy_ctx(*args: Any, **kwargs: Any) -> ssl.SSLContext:
        order.append("ctx")
        return real_ctx(*args, **kwargs)

    def fake_timed_get(url: str, **kwargs: Any) -> HttpTiming:
        order.append("get")
        body_text = '<script src="/assets/index-x.js"></script>' if kwargs.get("capture_body") else None
        return _timing(body_text=body_text)

    monkeypatch.setattr(wc, "create_ssl_context", spy_ctx)
    _stub_https_site(monkeypatch)
    monkeypatch.setattr(wc, "timed_get", fake_timed_get)
    monkeypatch.setattr(probes, "timed_get", fake_timed_get)

    check_website("https://example.com/", _opts())
    assert order[0] == "ctx" and order.count("ctx") == 1 and order.count("get") > 1

    order.clear()
    check_website("http://example.com/", _opts(no_control=False))  # 目标是 HTTP，但对照测速要走 HTTPS
    assert order[0] == "ctx" and order.count("ctx") == 1 and order.count("get") > 1

    order.clear()
    check_website("http://example.com/", _opts())
    assert "ctx" not in order and order.count("get") > 1


def test_check_survives_unpreparable_tls_context(monkeypatch: pytest.MonkeyPatch, no_ping: PingStats) -> None:
    """开头备 TLS 上下文失败（如 SSL_CERT_FILE 指向坏文件）不直接抛栈：记进 errors，后面照常跑。"""

    def boom(*args: Any, **kwargs: Any) -> ssl.SSLContext:
        raise ssl.SSLError(1, "bad PEM file")

    def fake_timed_get(url: str, **kwargs: Any) -> HttpTiming:
        return _timing()

    monkeypatch.setattr(wc, "create_ssl_context", boom)
    _stub_https_site(monkeypatch)
    monkeypatch.setattr(wc, "timed_get", fake_timed_get)
    monkeypatch.setattr(probes, "timed_get", fake_timed_get)

    d = check_website("https://example.com/", _opts())

    assert d.fatal is None and d.single_runs
    assert d.errors == {"准备 HTTPS 证书校验": "SSLError: bad PEM file"}


def test_check_step_failure_does_not_abort(site: str, no_ping: PingStats,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    """单个步骤失败只记进 errors：归属地查不到不影响后面的步骤。"""

    def boom(ip: str, **kwargs: Any) -> GeoInfo:
        raise RuntimeError("全部归属地源失败；ip-api.com: timeout")

    monkeypatch.setattr(wc, "lookup_geo", boom)
    progress: list[str] = []
    d = check_website(f"{site}/", _opts(no_geo=False), on_progress=progress.append)
    assert d.fatal is None and d.geo is None
    assert "geo" in d.errors and "全部归属地源失败" in d.errors["geo"]
    assert any(p.startswith("[4/7] IP 归属地") for p in progress)
    assert len(d.single_runs) == 2 and d.conc


def test_check_geolocates_the_ip_actually_connected(
    site: str, no_ping: PingStats, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """归属地查的是实际连上的 IP（多地址回退时它未必是解析列表第一个）。"""
    asked: list[str] = []

    def fake(ip: str, **kwargs: Any) -> GeoInfo:
        asked.append(ip)
        return GeoInfo(country="CN", region="Local", city="", org="loopback", source="stub")

    monkeypatch.setattr(wc, "lookup_geo", fake)
    d = check_website(f"{site}/", _opts(no_geo=False))
    assert asked == ["127.0.0.1"] and d.geo is not None and d.geo.source == "stub"


def test_check_rtt_falls_back_to_tcp_when_ping_has_no_reply(
    site: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ping 全无应答（目标禁 ICMP）：RTT 改取 TCP 握手中位，服务端处理照样扣得出来。"""

    def no_reply(host: str, count: int, timeout_s: float = 2.0) -> PingStats:
        return PingStats(sent=count, recv=0, loss=1.0)

    monkeypatch.setattr(wc, "ping_stats", no_reply)
    d = check_website(f"{site}/", _opts())
    assert d.rtt == pytest.approx(statistics.median(r.tcp for r in d.home_runs))
    assert d.server_pure_med is not None and d.server_pure_med >= 0.0


def test_check_same_size_controls(monkeypatch: pytest.MonkeyPatch, no_ping: PingStats) -> None:
    """对照组：稳态各测一次；同尺寸与目标一样采样 runs 次、取中位，字节数取单流 body 的中位。
    所有吞吐下载（目标的单流 / 并发、对照的稳态 / 同尺寸）都带同一个时间上限。"""
    seen: list[dict[str, Any]] = []
    dom_url, intl_url = wc.DOMESTIC_CONTROL_URL, wc.INTL_CONTROL_URL
    cap = wc.THROUGHPUT_MAX_BYTES

    def fake_timed_get(url: str, **kwargs: Any) -> HttpTiming:
        seen.append({"url": url, **kwargs})
        size = kwargs.get("max_body")
        if url in (dom_url, intl_url):
            if size == cap:  # 稳态：对照大文件，字节上限就是默认的 16 MB
                return HttpTiming(url=url, url_final=url, ip="9.9.9.9", status=200, body_wire=5_000_000,
                                  wire_total=5_000_100, total=4.0, hop_total=4.0)
            assert size is not None  # 同尺寸探测：被测方带着目标字节数来的
            return HttpTiming(url=url, url_final=url, ip="9.9.9.9", status=200, body_wire=size,
                              wire_total=size, total=0.5, hop_total=0.5)
        body_text = '<script src="/assets/index-x.js"></script>' if kwargs.get("capture_body") else None
        return _timing(body_text=body_text)

    monkeypatch.setattr(wc, "resolve_host", _fixed_resolve)
    monkeypatch.setattr(wc, "probe_h2", _always_h2)
    monkeypatch.setattr(wc, "timed_get", fake_timed_get)
    monkeypatch.setattr(probes, "timed_get", fake_timed_get)
    progress: list[str] = []

    d = check_website("https://example.com/", _opts(no_control=False), on_progress=progress.append)

    assert d.fatal is None
    assert d.dom_speed == pytest.approx(5_000_100 / 4.0) and d.intl_speed == pytest.approx(5_000_100 / 4.0)
    assert d.dom_speed_same == pytest.approx(1000 / 0.5) and d.intl_speed_same == pytest.approx(1000 / 0.5)
    # 稳态各 1 次；同尺寸各采样 runs(=2) 次，只拿与目标等量的 1000 字节
    assert [(c["url"], c["max_body"]) for c in seen if c["url"] in (dom_url, intl_url)] == [
        (dom_url, cap), (intl_url, cap),
        (dom_url, 1000), (dom_url, 1000), (intl_url, 1000), (intl_url, 1000),
    ]
    # 凡是吞吐下载（带了字节上限的）都带时间上限：目标的单流 / 并发用 16 MB 封顶，对照的同尺寸探测用目标字节数
    downloads = [c for c in seen if c.get("max_body") is not None]
    assert downloads and {c["max_seconds"] for c in downloads} == {wc.THROUGHPUT_MAX_SECONDS}
    target_downloads = [c for c in downloads if c["url"] not in (dom_url, intl_url)]
    # 单流 runs(=2) 次 + 并发 2 轮 × 2 路
    assert {c["max_body"] for c in target_downloads} == {cap} and len(target_downloads) == 2 + 2 * 2
    assert "  国内对照(同尺寸) x2: 2.0 KB/s / 2.0 KB/s" in progress
    assert "  HTTP/2 探测: 支持（协商到 HTTP/2）" in progress  # 协议写全称，不露 ALPN 的内部代号 h2


def test_control_steady_restarts_from_the_final_address(monkeypatch: pytest.MonkeyPatch) -> None:
    """对照地址会跳转 → 跟一次拿到最终地址后，从最终地址重新下载一次（速度按一次握手算）；
    不跳转只下一次；跳转次数用尽、仍停在重定向响应上的没有最终地址可打，不再重试。"""
    registry, cdn = "https://registry.npmmirror.com/a.tgz", "https://cdn.npmmirror.com/packages/a.tgz"
    limits = {"max_body": wc.THROUGHPUT_MAX_BYTES, "max_seconds": wc.THROUGHPUT_MAX_SECONDS}
    calls: list[dict[str, Any]] = []

    def fake(url: str, **kwargs: Any) -> HttpTiming:
        calls.append({"url": url, **kwargs})
        if url == registry:
            return _timing(hops=2, url_final=cdn, total=0.6, hop_total=0.4)  # 含跳转那一跳：慢
        return _timing(url_final=url, total=0.3, hop_total=0.3)

    monkeypatch.setattr(wc, "timed_get", fake)
    got = wc._control_steady(registry, 5.0, False)
    assert got is not None and got.url_final == cdn and got.speed == pytest.approx(1200 / 0.3)
    request = {"timeout": 5.0, "insecure": False, "user_agent": USER_AGENT, **limits}
    assert calls == [{"url": registry, **request}, {"url": cdn, **request}]

    calls.clear()
    assert wc._control_steady(cdn, 5.0, False) is not None and [c["url"] for c in calls] == [cdn]

    def looping(url: str, **kwargs: Any) -> HttpTiming:
        calls.append({"url": url})
        return _timing(status=302, hops=4, url_final="https://x/again")

    calls.clear()
    monkeypatch.setattr(wc, "timed_get", looping)
    assert wc._control_steady(registry, 5.0, False) is not None and [c["url"] for c in calls] == [registry]


def test_check_control_follows_redirect_before_measuring(monkeypatch: pytest.MonkeyPatch,
                                                         no_ping: PingStats) -> None:
    """回归（npmmirror 实测）：国内对照的 registry 地址会 302 到 cdn 域名，跟完全程的耗时里多一次握手，
    同尺寸速度被压低 2.5 倍、三角定位失真。现在稳态改从最终地址重新下载，同尺寸探测也请求最终地址。"""
    seen: list[dict[str, Any]] = []
    registry = wc.DOMESTIC_CONTROL_URL
    cdn = "https://cdn.npmmirror.com/packages/typescript-5.4.5.tgz"
    intl_url, cap = wc.INTL_CONTROL_URL, wc.THROUGHPUT_MAX_BYTES

    def fake_timed_get(url: str, **kwargs: Any) -> HttpTiming:
        seen.append({"url": url, **kwargs})
        size = kwargs.get("max_body")
        if url == registry:
            return _timing(hops=2, url_final=cdn, total=0.6, hop_total=0.4)
        if url in (cdn, intl_url):
            if size == cap:
                return _timing(url_final=url, wire=5_000_100, body=5_000_000, total=0.5, hop_total=0.5)
            assert size is not None  # 同尺寸探测：被测方带着目标字节数来的
            return _timing(url_final=url, wire=size, body=size, total=0.1, hop_total=0.1)
        body_text = '<script src="/assets/index-x.js"></script>' if kwargs.get("capture_body") else None
        return _timing(body_text=body_text)

    monkeypatch.setattr(wc, "resolve_host", _fixed_resolve)
    monkeypatch.setattr(wc, "probe_h2", _always_h2)
    monkeypatch.setattr(wc, "timed_get", fake_timed_get)
    monkeypatch.setattr(probes, "timed_get", fake_timed_get)
    progress: list[str] = []

    d = check_website("https://example.com/", _opts(no_control=False), on_progress=progress.append)

    assert d.fatal is None
    assert d.dom_speed == pytest.approx(5_000_100 / 0.5) and d.dom_speed_same == pytest.approx(1000 / 0.1)
    assert d.intl_speed == pytest.approx(5_000_100 / 0.5) and d.intl_speed_same == pytest.approx(1000 / 0.1)
    # 稳态：先跟一次拿到最终地址，再从最终地址重下；国际对照不跳转，只下一次
    assert [(c["url"], c["max_body"]) for c in seen if c["url"] in (registry, cdn, intl_url)] == [
        (registry, cap), (cdn, cap), (intl_url, cap),
        (cdn, 1000), (cdn, 1000), (intl_url, 1000), (intl_url, 1000),
    ]
    assert "  国内对照 registry.npmmirror.com 会跳转，已从最终地址 cdn.npmmirror.com 起测" in progress


def test_same_size_speeds_reuses_small_steady_download() -> None:
    """稳态那次传的字节本来就不超过目标大小：直接复用它的速度，不再发请求。"""
    steady = _timing(wire=1000, body=900)  # 1000 字节 / 0.1 s
    assert wc._same_size_speeds("u", 1000, steady, 3, 5.0, False) == [pytest.approx(10_000)]


def test_same_size_speeds_samples_each_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """稳态文件比目标大：采样 N 次，每次只下前 size 字节就停；稳态没测成也可以单独测。"""
    steady = _timing(wire=5_000_100, body=5_000_000)
    calls: list[dict[str, Any]] = []

    def fake(url: str, **kwargs: Any) -> HttpTiming:
        calls.append({"url": url, **kwargs})
        return _timing(wire=2048, body=2048, total=0.5, hop_total=0.5)  # 2048 字节 / 0.5 s

    monkeypatch.setattr(wc, "timed_get", fake)
    assert wc._same_size_speeds("u", 2048, steady, 3, 5.0, False) == [4096.0, 4096.0, 4096.0]
    assert calls == [{"url": "u", "timeout": 5.0, "insecure": False, "max_body": 2048,
                      "max_seconds": wc.THROUGHPUT_MAX_SECONDS, "user_agent": USER_AGENT}] * 3
    assert len(wc._same_size_speeds("u", 2048, None, 1, 5.0, True)) == 1
    assert calls[-1]["insecure"] is True
    assert len(wc._same_size_speeds("u", 2048, None, 0, 5.0, False)) == 1  # 采样次数至少 1 次


def test_same_size_speeds_skips_failed_samples(monkeypatch: pytest.MonkeyPatch) -> None:
    """单次采样失败跳过、用成功的那些；全部失败才抛错。"""
    outcomes = iter([OSError("boom"), None, OSError("boom")])

    def flaky(url: str, **kwargs: Any) -> HttpTiming:
        exc = next(outcomes)
        if exc is not None:
            raise exc
        return _timing(wire=1000, body=1000, total=0.2, hop_total=0.2)  # 5000 B/s

    monkeypatch.setattr(wc, "timed_get", flaky)
    assert wc._same_size_speeds("u", 1000, None, 3, 5.0, False) == [pytest.approx(5000)]

    def always_fail(url: str, **kwargs: Any) -> HttpTiming:
        raise TimeoutError("timed out")

    monkeypatch.setattr(wc, "timed_get", always_fail)
    with pytest.raises(TimeoutError):
        wc._same_size_speeds("u", 1000, None, 2, 5.0, False)


# ---------------------------------------------------------------- URL 规范化

@pytest.mark.parametrize(
    "raw, expected",
    [
        ("example.com", "https://example.com"),
        ("  example.com/path  ", "https://example.com/path"),
        ("http://h:8080/p", "http://h:8080/p"),
        ("localhost:8000", "https://localhost:8000"),
    ],
)
def test_normalize_url(raw: str, expected: str) -> None:
    """缺协议补 https、去首尾空白；带端口的裸域名不被误当成协议名。"""
    assert normalize_url(raw) == expected


@pytest.mark.parametrize("bad", ["ftp://x/", "https://", "http://h:99999/", "http://h:abc/"])
def test_normalize_url_rejects(bad: str) -> None:
    """协议不是 http/https、缺主机名、端口不合法：发请求之前就报 ValueError。"""
    with pytest.raises(ValueError):
        normalize_url(bad)


# ---------------------------------------------------------------- 并发上限

def test_validate_streams_boundaries() -> None:
    """每档 1~16 路、最多 4 档：边界值放行，超一格就拦。"""
    wc.validate_streams((1,))
    wc.validate_streams((4, 8, 16))
    wc.validate_streams((16, 16, 16, 16))  # 只管个数；重复档位由命令行那头去重
    for bad in ((), (0,), (-1,), (17,), (4, 80), (1, 2, 4, 8, 16)):
        with pytest.raises(ValueError):
            wc.validate_streams(bad)


def test_check_website_rejects_excessive_streams_before_any_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """当库直接调也拦得住：并发档位超限时，发第一个请求之前就报 ValueError。"""

    def never(host: str, port: int | None = None) -> tuple[list[str], float]:
        raise AssertionError("不应该走到 DNS 解析")

    monkeypatch.setattr(wc, "resolve_host", never)
    with pytest.raises(ValueError, match="每档并发路数应在 1~16 之间"):
        check_website("https://example.com/", _opts(streams=(4, 80)))
    with pytest.raises(ValueError, match="并发档位最多 4 档"):
        check_website("https://example.com/", _opts(streams=(1, 2, 4, 8, 16)))


def test_check_website_rejects_bad_user_agent_before_any_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """当库直接调也拦得住：UA 为空 / 含控制字符时，发第一个请求之前就报 ValueError。"""

    def never(host: str, port: int | None = None) -> tuple[list[str], float]:
        raise AssertionError("不应该走到 DNS 解析")

    monkeypatch.setattr(wc, "resolve_host", never)
    for bad in ("", " ", "a\r\nX-Fake: 1"):
        with pytest.raises(ValueError, match="User-Agent"):
            check_website("https://example.com/", _opts(user_agent=bad))


def test_check_website_sends_the_same_user_agent_everywhere(monkeypatch: pytest.MonkeyPatch,
                                                            no_ping: PingStats) -> None:
    """自定义 UA 贯穿全部请求（首页、资源 HEAD、单流、并发、国内外对照），没有哪一路漏成默认的工具 UA。"""
    seen: list[tuple[str, str | None]] = []

    def fake_timed_get(url: str, **kwargs: Any) -> HttpTiming:
        seen.append((url, kwargs.get("user_agent")))
        body_text = '<script src="/assets/index-x.js"></script>' if kwargs.get("capture_body") else None
        return _timing(body_text=body_text)

    monkeypatch.setattr(wc, "resolve_host", _fixed_resolve)
    monkeypatch.setattr(wc, "probe_h2", _always_h2)
    monkeypatch.setattr(wc, "timed_get", fake_timed_get)
    monkeypatch.setattr(probes, "timed_get", fake_timed_get)

    d = check_website("https://example.com/", _opts(no_control=False, user_agent="  ua/1  "))

    assert d.user_agent == "ua/1"  # 去了首尾空白
    assert seen and {ua for _, ua in seen} == {"ua/1"}
    urls = [url for url, _ in seen]
    assert "https://example.com/assets/index-x.js" in urls  # 资源 HEAD 与吞吐目标
    assert wc.DOMESTIC_CONTROL_URL in urls and wc.INTL_CONTROL_URL in urls


def test_check_website_uses_the_page_when_assets_are_cross_origin(monkeypatch: pytest.MonkeyPatch,
                                                                  no_ping: PingStats) -> None:
    """首页的 JS/CSS 全在别的域名、首页自己够大：吞吐目标改用首页（一定同源），进度里标明。"""
    progress: list[str] = []

    def fake_timed_get(url: str, **kwargs: Any) -> HttpTiming:
        html = '<script src="https://cdn.other.com/index-abc.js"></script>'
        body_text = html if kwargs.get("capture_body") else None
        return _timing(body_text=body_text, body_wire=200_000, wire_total=200_400)

    monkeypatch.setattr(wc, "resolve_host", _fixed_resolve)
    monkeypatch.setattr(wc, "probe_h2", _always_h2)
    monkeypatch.setattr(wc, "timed_get", fake_timed_get)
    monkeypatch.setattr(probes, "timed_get", fake_timed_get)

    d = check_website("https://example.com/", _opts(), on_progress=progress.append)

    assert d.assets.total == 1 and d.assets.target == "https://example.com/"
    assert any("吞吐目标: https://example.com/（首页本身）" in p for p in progress)


def test_check_website_uses_manual_target_file(site: str, no_ping: PingStats) -> None:
    """手动指定吞吐目标：跳过自动挑选，改测指定的文件；首页静态资源分析照做；输出里标"手动指定"。"""
    progress: list[str] = []
    chosen = f"{site}/assets/chunk-1.js"  # 自动挑选会选最大的 index-abc123.js，这里故意指定最小的
    d = check_website(f"{site}/", _opts(target_file=chosen), on_progress=progress.append)

    assert d.fatal is None
    assert d.assets.target == chosen and d.assets.target_manual is True
    assert d.assets.total == 4  # 首页引用的资源照常统计
    assert [r.url for r in d.single_runs] == [chosen] * 2
    assert any(f"吞吐目标: {chosen}（手动指定）" in p for p in progress)
    json.dumps(d.to_dict())


def test_check_website_stops_big_downloads_at_the_limit(site: str, no_ping: PingStats,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """大文件测吞吐：每次下载传够上限就停（这里把上限调小），不等整个文件下完；进度里注明。"""
    monkeypatch.setattr(wc, "THROUGHPUT_MAX_SECONDS", 0.3)
    progress: list[str] = []

    d = check_website(f"{site}/", _opts(target_file=f"{site}/drip"), on_progress=progress.append)

    assert d.fatal is None and len(d.single_runs) == 2
    assert all(r.truncated and 0 < r.body_wire < len(DRIP_CHUNK) * DRIP_CHUNKS for r in d.single_runs)
    assert d.single_speed_med and d.single_speed_med > 0
    assert sum("读够上限即停" in p for p in progress) == 2
    assert [c.ok for c in d.conc] == [2]  # 并发各路同样读够即停


def test_check_website_manual_target_on_other_host_is_called_out(monkeypatch: pytest.MonkeyPatch,
                                                                  no_ping: PingStats) -> None:
    """手动指定到别的域名：照测，但标"手动指定，跨域资源"，结论里说明它不代表本站。"""
    progress: list[str] = []

    def fake_timed_get(url: str, **kwargs: Any) -> HttpTiming:
        return _timing()

    monkeypatch.setattr(wc, "resolve_host", _fixed_resolve)
    monkeypatch.setattr(wc, "probe_h2", _always_h2)
    monkeypatch.setattr(wc, "timed_get", fake_timed_get)
    monkeypatch.setattr(probes, "timed_get", fake_timed_get)

    d = check_website("https://example.com/", _opts(target_file="https://cdn.other.com/big.zip"),
                      on_progress=progress.append)

    assert d.assets.target == "https://cdn.other.com/big.zip" and d.assets.target_manual is True
    assert any("吞吐目标: https://cdn.other.com/big.zip（手动指定，跨域资源）" in p for p in progress)
    assert "[前提] 吞吐目标是手动指定的跨域资源（cdn.other.com），速度不代表本站" in d.conclusions


def test_check_website_rejects_bad_target_file_before_any_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """手动指定的吞吐目标不是合法的 http / https 地址：发第一个请求之前就报 ValueError。"""

    def never(host: str, port: int | None = None) -> tuple[list[str], float]:
        raise AssertionError("不应该走到 DNS 解析")

    monkeypatch.setattr(wc, "resolve_host", never)
    for bad in ("ftp://x/big.zip", "https:///big.zip", "http://h:99999/big.zip"):
        with pytest.raises(ValueError):
            check_website("https://example.com/", _opts(target_file=bad))


def test_firstload_estimate_skips_tiny_throughput_target(site: str, no_ping: PingStats) -> None:
    """吞吐目标不到 32 KB（比如手动指到了一个小文件 / 错误页）：传输段速度测不准，不估首屏下载时间。
    回归：一个 1 KB 的 404 错误页曾让结论算出"首屏资源要下 50 秒"。"""
    d = check_website(f"{site}/", _opts(target_file=f"{site}/assets/app.css"))
    assert d.assets.est_wire and d.assets.target == f"{site}/assets/app.css"
    assert d.assets.est_firstload_sec is None
    assert not any("光下载就要" in c for c in d.conclusions)


def test_check_website_quick_mode_ignores_streams_option(
    site: str, no_ping: PingStats,
) -> None:
    """快速模式固定只测 4 路：--streams 给得再离谱也不生效，自然不会被上限拦下。"""
    d = check_website(f"{site}/", _opts(quick=True, streams=(4, 80)))
    assert d.streams == (4,) and [c.streams for c in d.conc] == [4]


# ---------------------------------------------------------------- 自动结论

@pytest.mark.parametrize(
    "server_phase, rtt, tag",
    [
        (0.28, 0.20, "[正常]"),
        (0.60, 0.20, "[注意]"),
        (1.50, 0.20, "[异常]"),
        (0.35, 0.30, "[正常]"),  # 原始 350ms 看着偏慢，其中 300ms 是网络往返：服务端其实很快
    ],
)
def test_conclusion_server_phase_deducts_rtt(server_phase: float, rtt: float, tag: str) -> None:
    """请求→响应头含一个网络往返，扣掉 RTT 才是服务端自己的处理时间。"""
    d = _result(server_phase_med=server_phase, rtt=rtt, server_pure_med=max(0.0, server_phase - rtt))
    con, _ = build_conclusions(d)
    assert con[0].startswith(tag)


def test_conclusion_triage_uses_same_size_controls() -> None:
    """吞吐三角定位按同尺寸速度比：四个分支各归各位，每条都是"判断 + 关键数字"。"""
    runs = [_timing(wire=200_000, body=200_000)]

    link_limited = _result(single_runs=runs, single_speed_med=100_000, intl_speed_same=90_000,
                         dom_speed_same=1_000_000, intl_speed=5_000_000, dom_speed=8_000_000)
    con, sug = build_conclusions(link_limited)
    limited = next(c for c in con if c.startswith("[异常] 链路受限"))
    assert f"目标 {fmt_bs(100_000)} ≈ 国际对照 {fmt_bs(90_000)}" in limited and "出境 / 公网链路" in limited
    assert any("CDN" in s for s in sug)

    slow_target = _result(single_runs=runs, single_speed_med=100_000, intl_speed_same=400_000,
                        dom_speed_same=1_000_000)
    con, sug = build_conclusions(slow_target)
    assert (f"[异常] 目标吞吐远低于国际对照（{fmt_bs(100_000)} vs {fmt_bs(400_000)}）→ 多半是服务器带宽 / 路由问题"
            in con)
    assert any("带宽" in s for s in sug)

    fine = _result(single_runs=runs, single_speed_med=900_000, intl_speed_same=100_000,
                 dom_speed_same=1_000_000)
    con, sug = build_conclusions(fine)
    assert (f"[正常] 链路不慢：目标 {fmt_bs(900_000)}，与国内对照 {fmt_bs(1_000_000)} 相当；"
            "打开慢更可能在页面体积 / 请求数") in con
    assert sug == []  # 链路没毛病就不给处置建议（该往哪查已写在结论里），不和无异常的结论自相矛盾

    # 目标明显快于国内对照（本站带宽比对照站充裕）：直说"快于"，不写成"相当"
    # （回归：百度实测目标 1.4 MB/s、对照 435 KB/s，结论曾写"与国内对照相当"）
    faster = _result(single_runs=runs, single_speed_med=1_400_000, intl_speed_same=85_000,
                     dom_speed_same=435_000)
    con, _ = build_conclusions(faster)
    assert any(c.startswith("[正常] 链路不慢") and "快于国内对照" in c and "相当" not in c for c in con)

    # 目标与国际对照同一量级（差在 10% 以内）：文案写"≈"
    about_equal = _result(single_runs=runs, single_speed_med=99_000, intl_speed_same=100_000,
                          dom_speed_same=1_000_000)
    limited = next(c for c in build_conclusions(about_equal)[0] if c.startswith("[异常] 链路受限"))
    assert f"目标 {fmt_bs(99_000)} ≈ 国际对照 {fmt_bs(100_000)}" in limited
    # 目标明显慢于国际对照、但还没到"只有一半"：不再写"≈"，照实说只有人家的百分之多少
    somewhat_slower = _result(single_runs=runs, single_speed_med=60_000, intl_speed_same=100_000,
                              dom_speed_same=1_000_000)
    limited = next(c for c in build_conclusions(somewhat_slower)[0] if c.startswith("[异常] 链路受限"))
    assert f"目标 {fmt_bs(60_000)}，只有国际对照的 60%" in limited and "≈" not in limited

    all_slow = _result(single_runs=runs, single_speed_med=200_000, intl_speed_same=300_000,
                       dom_speed_same=300_000)
    con, _ = build_conclusions(all_slow)
    assert (f"[注意] 目标 {fmt_bs(200_000)}、国内 {fmt_bs(300_000)}、国际 {fmt_bs(300_000)} 都偏慢，"
            "更像本地网络此刻整体慢；建议错峰复测") in con

    # 比国际对照快、又明显慢于国内对照：两边都不像，如实说"介于两者之间"，不硬套"都偏慢"
    between = _result(single_runs=runs, single_speed_med=200_000, intl_speed_same=100_000,
                      dom_speed_same=400_000)
    con, sug = build_conclusions(between)
    assert (f"[注意] 目标 {fmt_bs(200_000)} 介于国内对照 {fmt_bs(400_000)} 与国际对照 {fmt_bs(100_000)} 之间，"
            "没有明显瓶颈；建议错峰复测") in con
    assert sug == []  # 没有明确的瓶颈，不给处置建议

    # 只有一个对照测成：说清缺了哪一边、做不了三角定位
    dom_only = _result(single_runs=runs, single_speed_med=200_000, dom_speed_same=400_000)
    con, _ = build_conclusions(dom_only)
    assert f"[注意] 目标 {fmt_bs(200_000)} 慢于国内对照 {fmt_bs(400_000)}（国际对照没测成，无法三角定位）" in con
    intl_only = _result(single_runs=runs, single_speed_med=200_000, intl_speed_same=100_000)
    con, _ = build_conclusions(intl_only)
    assert f"[注意] 目标 {fmt_bs(200_000)} 不比国际对照 {fmt_bs(100_000)} 慢（国内对照没测成，无法三角定位）" in con


def test_conclusion_tiny_target_skips_triage() -> None:
    """目标不到 32 KB：速度全是握手噪声，不做吞吐对比（回归：小首页曾被判"链路受限"）；
    结论里正面写清目标多大、为什么不准、多大才准。"""
    d = _result(single_runs=[_timing(wire=1500, body=1500)], single_speed_med=18_000,
              intl_speed_same=6_000, dom_speed_same=6_100, intl_speed=1_000_000, dom_speed=7_000_000)
    con, _ = build_conclusions(d)
    assert not any(c.startswith(("[异常] 链路受限", "[异常] 目标吞吐", "[正常] 链路不慢", "[注意] 目标 ")) for c in con)
    hint = next(c for c in con if "吞吐目标" in c)
    assert hint == (f"[提示] 吞吐目标只有 {fmt_bytes(1500)}，握手占耗时 100%，速度无参考意义、已跳过吞吐对比"
                    f"（{wc.THROUGHPUT_RANGE_NOTE}）")


def test_conclusion_low_confidence_hint_gives_the_size_rule() -> None:
    """32 KB~512 KB 的目标：三角定位照做，但说明速度低于真实带宽、仅供参考，并把"多大才准"讲清楚。"""
    runs = [_timing(wire=200_000, body=200_000, total=0.5, hop_total=0.5, body_t=0.1)]
    con, _ = build_conclusions(_result(single_runs=runs, single_speed_med=900_000,
                                       intl_speed_same=100_000, dom_speed_same=1_000_000))
    hint = next(c for c in con if "吞吐目标" in c)
    assert hint == (f"[提示] 吞吐目标 {fmt_bytes(200_000)}，偏小（握手占耗时 80%），速度仅供参考"
                    f"（{wc.THROUGHPUT_RANGE_NOTE}）")
    assert any("链路不慢" in c for c in con)  # 同尺寸对比照做

    no_control = _result(single_runs=runs, single_speed_med=900_000)
    con, _ = build_conclusions(no_control)
    hint = next(c for c in con if "吞吐目标" in c)
    assert hint.endswith("；要定位卡点请开启对照测速")


def test_conclusion_big_target_but_slow_handshake_is_flagged() -> None:
    """文件够大、但握手与等首字节占了单流耗时的一半（链路往返长）：速度同样失真，照样提示，并说明不是文件小。"""
    runs = [_timing(wire=800_000, body=800_000, total=1.0, hop_total=1.0, body_t=0.5)]
    con, _ = build_conclusions(_result(single_runs=runs, single_speed_med=800_000, dom_speed_same=900_000))
    hint = next(c for c in con if "吞吐目标" in c)
    assert hint.startswith(f"[提示] 吞吐目标 {fmt_bytes(800_000)}，握手占耗时 50%（链路往返长），速度仅供参考")
    assert "偏小" not in hint


def test_conclusion_reliable_throughput_has_no_confidence_hint() -> None:
    """目标够大、握手占比也低：不出可信度提示（没毛病就不啰嗦）。"""
    runs = [_timing(wire=2_000_000, body=2_000_000, total=1.0, hop_total=1.0, body_t=0.85)]
    con, _ = build_conclusions(_result(single_runs=runs))
    assert not any("吞吐目标" in c for c in con)


@pytest.mark.parametrize(
    "wire, body_t, level, why",
    [
        (1500, 0.0, wc.CONF_TOO_SMALL, "握手占耗时 100%"),
        (wc.TRIAGE_MIN_BYTES - 1, 0.8, wc.CONF_TOO_SMALL, "握手占耗时 20%"),
        (wc.TRIAGE_MIN_BYTES, 0.8, wc.CONF_LOW, "偏小（握手占耗时 20%）"),  # 到了 32 KB：不再"太小"
        (wc.SMALL_TARGET_BYTES - 1, 0.9, wc.CONF_LOW, "偏小（握手占耗时 10%）"),
        (wc.SMALL_TARGET_BYTES, 0.75, wc.CONF_OK, ""),  # 刚过 512 KB、握手占比刚好 25%：可信
        # 够大、但握手占比超过 25%（链路往返长）：不说"偏小"，只说握手占比高
        (wc.SMALL_TARGET_BYTES, 0.7, wc.CONF_LOW, "握手占耗时 30%（链路往返长）"),
        (4_000_000, 0.9, wc.CONF_OK, ""),
    ],
)
def test_throughput_confidence_levels(wire: int, body_t: float, level: str, why: str) -> None:
    """可信度三档：不到 32 KB 太小；32 KB~512 KB 偏低；够大但握手占比超过 25% 也偏低（链路往返长）；其余可靠。"""
    runs = [_timing(wire=wire, body=wire, total=1.0, hop_total=1.0, body_t=body_t)]
    assert wc.throughput_confidence(_result(single_runs=runs)) == (level, why)


def test_throughput_size_and_overhead_share_use_medians() -> None:
    """目标大小与握手占比都取各次单流采样的中位，不被单次离群值带偏；没有采样就不下结论。"""
    runs = [_timing(wire=1000, body=1000, total=1.0, hop_total=1.0, body_t=0.1),
            _timing(wire=3000, body=3000, total=1.0, hop_total=1.0, body_t=0.6),
            _timing(wire=9000, body=9000, total=1.0, hop_total=1.0, body_t=0.2)]
    d = _result(single_runs=runs)
    assert wc.throughput_size(d) == 3000 and wc.overhead_share(d) == pytest.approx(0.8)
    assert wc.throughput_confidence(_result()) == (wc.CONF_OK, "")


def test_conclusion_stub_homepage_hint() -> None:
    """首页 HTML 不到 1 KB 又没引用任何 JS/CSS（百度对非浏览器 UA 就回这种壳页）：标 [前提]，排在最前面提醒。"""
    con, _ = build_conclusions(_result(assets=AssetSummary(html_bytes=227, total=0)))
    assert con[0] == ("[前提] 首页只有 227 B 且没有任何 JS/CSS，拿到的可能是壳页 / 验证页，数字仅供参考"
                      "；可加 --browser-ua 复测")
    # 边界：正好 1 KB 就不算
    edge, _ = build_conclusions(_result(assets=AssetSummary(html_bytes=1024, total=0)))
    assert not any("壳页" in c for c in edge)


def test_conclusion_stub_homepage_hint_is_quiet_when_not_suspicious() -> None:
    """页面够大、或引用了 JS/CSS（几百字节的 SPA 入口页很常见）、或没取到 HTML：都不出壳页提示。"""
    cases = (AssetSummary(html_bytes=800, total=3), AssetSummary(html_bytes=3000, total=0), AssetSummary())
    for assets in cases:
        assert not any("壳页" in c for c in build_conclusions(_result(assets=assets))[0])


def test_conclusion_stub_homepage_hint_drops_flag_when_ua_already_changed() -> None:
    """已经在用自定义 UA 还这么小：照样提醒数字仅供参考，但不再劝加 --browser-ua。"""
    con, _ = build_conclusions(_result(assets=AssetSummary(html_bytes=227, total=0), user_agent="Mozilla/5.0 x"))
    assert con[0] == "[前提] 首页只有 227 B 且没有任何 JS/CSS，拿到的可能是壳页 / 验证页，数字仅供参考"


@pytest.mark.parametrize(
    "status, expected",
    [
        (567, "[异常] 首页返回 567"),  # 腾讯首页间歇回的反爬验证页：出现时对哪种 UA 都一样
        (503, "[异常] 首页返回 503"),
        (405, "[异常] 首页返回 405"),
        (403, "[异常] 首页返回 403"),
        (302, "[注意] 首页停在重定向（302）"),
    ],
)
def test_conclusion_home_status_is_not_2xx(status: int, expected: str) -> None:
    """首页最终状态码不是 2xx（验证页 / 报错页 / 没跟完的重定向）：排在结论最前面，说明后面的数字不代表真实首页。"""
    con, _ = build_conclusions(_result(status=status))
    assert con[0].startswith(expected) and "不代表真实首页" in con[0]


@pytest.mark.parametrize("status", [0, 200, 204])
def test_conclusion_home_status_ok_is_quiet(status: int) -> None:
    """状态码正常（或没有记录）不提。"""
    assert not any("首页返回" in c or "重定向" in c for c in build_conclusions(_result(status=status))[0])


def test_conclusion_home_status_wins_over_stub_hint() -> None:
    """状态码已经说明拿到的不是正常页面时，不再叠一条壳页提示（gitee 对谁都是 405 + 797 字节的小页面）。"""
    con, _ = build_conclusions(_result(status=405, assets=AssetSummary(html_bytes=797, total=0)))
    assert con[0].startswith("[异常] 首页返回 405")
    assert not any("壳页" in c for c in con)


@pytest.mark.parametrize(
    "target, expected",
    [
        ("https://x/assets/a.js", "同源资源"),
        ("https://x/", "首页本身"),
        ("https://cdn.other.com/a.js", "跨域资源"),
        ("https://x:8443/assets/a.js", "跨域资源"),  # 端口不同也算不同源
    ],
)
def test_describe_target(target: str, expected: str) -> None:
    assert wc.describe_target(target, "https://x/") == expected


def test_describe_target_manual() -> None:
    """手动指定的目标标"手动指定"；指到别的域名上再附注是跨域资源。"""
    page = "https://x/"
    assert wc.describe_target("https://x/big.zip", page, manual=True) == "手动指定"
    assert wc.describe_target(page, page, manual=True) == "手动指定"
    assert wc.describe_target("https://cdn.other.com/big.zip", page, manual=True) == "手动指定，跨域资源"


def test_conclusion_manual_target_that_is_not_a_file() -> None:
    """手动指定的地址返回 404：测到的是错误页，直接说明吞吐数字无参考意义。"""
    missing = _result(single_runs=[_timing(status=404)],
                      assets=AssetSummary(target="https://x/missing.zip", total=1, target_manual=True))
    con, _ = build_conclusions(missing)
    assert "[异常] --target-file 指定的文件返回 404，测到的是错误页，吞吐数字无参考意义" in con
    fine = _result(single_runs=[_timing()],
                   assets=AssetSummary(target="https://x/big.zip", total=1, target_manual=True))
    assert not any("--target-file 指定的文件返回" in c for c in build_conclusions(fine)[0])


def test_conclusion_manual_target_too_small_suggests_a_bigger_file() -> None:
    """手动指定的文件还是太小：除了可信度提示，再明确劝一句换个更大的文件；自动挑选的不劝。"""
    tiny = [_timing(wire=1500, body=1500)]
    manual = _result(single_runs=tiny, assets=AssetSummary(target="https://x/tiny.js", total=1, target_manual=True))
    assert any("吞吐目标只有" in c and "建议换个更大的文件" in c for c in build_conclusions(manual)[0])
    auto = _result(single_runs=tiny)
    assert not any("换个更大的文件" in c for c in build_conclusions(auto)[0])


def test_conclusion_cross_origin_target_is_called_out() -> None:
    """吞吐目标是跨域资源：结论里先划清界限（下面的速度属于别家 CDN）；同源 / 首页本身 / 没有目标则不提。"""
    runs = [_timing(wire=200_000, body=200_000)]
    cross = _result(single_runs=runs, single_speed_med=1_000_000, dom_speed_same=1_000_000, intl_speed_same=200_000,
                    assets=AssetSummary(target="https://cdn.other.com/a.js", total=3))
    con, _ = build_conclusions(cross)
    assert "[前提] 首页没有同源 JS/CSS，吞吐改测跨域资源（cdn.other.com），速度不代表本站" in con
    # 这条前提排在吞吐三角定位的结论之前：先知道"目标速度"是谁的，再看定位结果
    triage = next(i for i, c in enumerate(con) if "链路不慢" in c)
    note = next(i for i, c in enumerate(con) if c.startswith("[前提]"))
    assert note < triage
    for target in ("https://x/assets/a.js", "https://x/", ""):
        quiet = _result(single_runs=runs, single_speed_med=1_000_000,
                        assets=AssetSummary(target=target, urls=["https://x/a.js"]))
        assert not any("跨域资源" in c for c in build_conclusions(quiet)[0])


def test_conclusion_concurrency_uses_min_max_streams() -> None:
    """并发结论按实际测的最小/最大档位比，不再写死 4/8。"""
    low = ConcurrentResult(streams=2, wall=1.0, ok=2, fail=0, agg_speed=1_000_000, slowest=1.0)
    worse = ConcurrentResult(streams=16, wall=2.0, ok=16, fail=0, agg_speed=500_000, slowest=2.0)
    flat = ConcurrentResult(streams=16, wall=1.0, ok=16, fail=0, agg_speed=1_100_000, slowest=1.0)

    con, _ = build_conclusions(_result(conc=[low, worse]))
    assert any(c.startswith("[异常] 并发越多越慢（2并发 ") and "→ 16并发 " in c for c in con)
    assert not any("并发越多越慢" in c for c in build_conclusions(_result(conc=[low, flat]))[0])
    assert not any("并发越多越慢" in c for c in build_conclusions(_result(conc=[low]))[0])


def _conc(streams: int, speeds: list[float]) -> ConcurrentResult:
    """某档位多轮并发测量的汇总结果：agg_speed 取各轮中位，各轮吞吐记在 agg_speeds。"""
    return wc.median_concurrent([
        ConcurrentResult(streams=streams, wall=1.0, ok=streams, fail=0, agg_speed=s, slowest=1.0) for s in speeds
    ])


def test_median_concurrent_averages_the_middle_two_and_keeps_every_round() -> None:
    """多轮汇总：agg_speed 取各轮中位数（偶数轮是中间两个的平均，不是"挑一轮"——否则慢的那轮被整个丢掉）；
    slowest 取最接近中位的那一轮；各轮吞吐按原顺序另存。"""
    fast = ConcurrentResult(streams=8, wall=0.1, ok=8, fail=0, agg_speed=9_000_000.0, slowest=0.1)
    slow = ConcurrentResult(streams=8, wall=2.0, ok=8, fail=0, agg_speed=1_000_000.0, slowest=2.0)
    middle = ConcurrentResult(streams=8, wall=0.5, ok=8, fail=0, agg_speed=5_000_000.0, slowest=0.5)
    merged = wc.median_concurrent([fast, slow, middle])
    assert merged.agg_speed == 5_000_000.0 and merged.slowest == 0.5 and merged.streams == 8
    assert merged.agg_speeds == [9_000_000.0, 1_000_000.0, 5_000_000.0]
    # 偶数轮：中位数是两个数的平均；两轮离它一样近时取先出现的那个
    two = wc.median_concurrent([fast, slow])
    assert two.agg_speed == pytest.approx(5_000_000.0) and two.slowest == 0.1
    assert wc.median_concurrent([fast]).agg_speed == 9_000_000.0  # 只有一轮就是它自己
    with pytest.raises(ValueError):
        wc.median_concurrent([])


def test_conclusion_concurrency_median_filters_a_stray_slow_round() -> None:
    """回归（百度首页实测 8 并发偶发 2.3 MB/s）：4 轮里一半正常、一半被慢流拖低——中位数落在正常一侧，
    根本不触发"并发越多吞吐越差"。只测一轮时这一个数就会直接触发误报。"""
    low = _conc(4, [4.4e6, 4.6e6])
    high = _conc(8, [7.0e6, 7.2e6, 2.3e6, 2.4e6])
    assert high.agg_speed == pytest.approx(4.7e6)
    con, _ = build_conclusions(_result(conc=[low, high]))
    assert not any("并发越多越慢" in c or "偶尔变慢" in c for c in con)


def test_conclusion_concurrency_downgrades_when_not_every_round_is_bad() -> None:
    """多数轮差、但有一轮正常：中位仍明显低于低档位，可这是"经常拖后腿"不是"轮轮如此"——降级为注意并列出各轮。"""
    low = _conc(4, [4.4e6, 4.6e6])
    high = _conc(8, [7.0e6, 2.3e6, 2.4e6, 2.2e6])
    con, _ = build_conclusions(_result(conc=[low, high]))
    assert any(c.startswith("[注意] 高并发时偶尔变慢（4并发 ") and "→ 8并发 " in c for c in con)
    assert not any("并发越多越慢" in c for c in con)


def test_conclusion_concurrency_still_flags_a_real_narrow_pipe() -> None:
    """高档位轮轮都差：仍然判"异常"。有一档只测了一轮时无从逐轮核对，也维持原判定。"""
    low = _conc(4, [4.4e6, 4.6e6])
    high = _conc(8, [2.3e6, 2.4e6, 2.2e6, 2.5e6])  # 每一轮都不到 4 并发最差一轮的 70%
    assert any(c.startswith("[异常] 并发越多越慢") for c in build_conclusions(_result(conc=[low, high]))[0])
    single_round = _result(conc=[ConcurrentResult(streams=4, wall=1.0, ok=4, fail=0, agg_speed=4_000_000.0,
                                                   slowest=1.0),
                                 ConcurrentResult(streams=8, wall=2.0, ok=8, fail=0, agg_speed=1_500_000.0,
                                                  slowest=2.0)])
    assert any(c.startswith("[异常] 并发越多越慢") for c in build_conclusions(single_round)[0])


def test_conclusion_tls_jitter() -> None:
    con, _ = build_conclusions(_result(tls_max=1.2))
    assert "[注意] TLS 握手最长 1200 ms，链路可能有丢包重传" in con
    assert not any("TLS 握手最长" in c for c in build_conclusions(_result(tls_max=0.3))[0])


@pytest.mark.parametrize(
    "ping, expected",
    [
        (PingStats(sent=4, recv=4, loss=0.0), None),
        (PingStats(sent=4, recv=3, loss=0.25), "[注意] ping 丢包 25%"),
        (PingStats(sent=4, recv=0, loss=1.0), "[注意] ping 全无应答"),
        (PingStats(sent=4, recv=0, loss=1.0, error="Ping request could not find host x"),
         "[提示] ping 没能发出"),
    ],
)
def test_conclusion_ping(ping: PingStats, expected: str | None) -> None:
    """无丢包不提；部分丢包报丢包率；全无应答提示多半禁 ICMP；没发出去说明原因。"""
    got = [c for c in build_conclusions(_result(ping=ping))[0] if "ping" in c]
    if expected is None:
        assert got == []
    else:
        assert len(got) == 1 and got[0].startswith(expected)


def test_conclusion_connect_fallback_keeps_ipv6_intact() -> None:
    """首选地址连不上、回退才通：结论里报出那个地址（IPv6 带冒号，不能被截断）。"""
    home = HttpTiming(url="u", url_final="u", ip="1.1.1.1", status=200,
                      connect_failures=[ConnectFailure(ip="2400:cb00::1", error="[Errno 11001] getaddrinfo failed")])
    con, _ = build_conclusions(_result(home_runs=[home]))
    assert any(c.startswith("[注意] 首选 IP 连不上") and "2400:cb00::1" in c for c in con)


def test_conclusion_h2_cdn_overseas() -> None:
    """HTTP/2、CDN 响应头、境外源站三类结论各自的触发条件。"""
    con, _ = build_conclusions(_result(alpn="h2"))
    assert "[正常] 已启用 HTTP/2" in con

    con, sug = build_conclusions(_result(alpn="http/1.1"))
    assert any(c.startswith("[建议] 未启用 HTTP/2（当前 HTTP/1.1）") for c in con) and any("http2" in s for s in sug)

    assert not any("HTTP/2" in c for c in build_conclusions(_result())[0])  # 非 HTTPS / 没探测：不提

    con, _ = build_conclusions(_result(home_headers={"cf-ray": "abc", "server": "nginx"}))
    assert "[正常] 检测到 CDN / 缓存层（cf-ray）" in con
    # 海外主流托管平台的特征头也算 CDN，免得对 Netlify 站点误报"静态资源直连源站"
    con, sug = build_conclusions(_result(
        home_headers={"x-nf-request-id": "01abc"},
        geo=GeoInfo(country="US", region="Virginia", city="", org="Amazon", overseas=True),
    ))
    assert "[正常] 检测到 CDN / 缓存层（x-nf-request-id）" in con
    assert not any("源站在境外" in c for c in con) and sug == []

    overseas = GeoInfo(country="US", region="California", city="Los Angeles", org="Cloudflare", overseas=True)
    con, sug = build_conclusions(_result(geo=overseas))
    assert "[建议] 没用 CDN 且源站在境外（US / Cloudflare），静态资源直连源站会放大跨境延迟" in con
    assert any("CDN" in s for s in sug)

    hongkong = GeoInfo(country="中国", region="香港", city="香港", org="x", overseas=True)
    assert any("源站在境外" in c for c in build_conclusions(_result(geo=hongkong))[0])

    domestic = GeoInfo(country="中国", region="上海", city="上海", org="x", overseas=False)
    assert not any("源站在境外" in c for c in build_conclusions(_result(geo=domestic))[0])


def test_conclusion_firstload_estimate() -> None:
    """首屏采样资源按单流速度要下 5 秒以上才提示体积问题。"""
    heavy = AssetSummary(total=40, sampled_bytes=6_000_000, est_wire=2_000_000, est_firstload_sec=20.0)
    con, _ = build_conclusions(_result(assets=heavy))
    assert f"[注意] 首屏资源偏重：40 个、线上约 {fmt_bytes(2_000_000)}，按当前速度光下载就要约 20.00 s" in con
    light = AssetSummary(total=2, sampled_bytes=6000, est_wire=2000, est_firstload_sec=0.5)
    assert not any("光下载就要" in c for c in build_conclusions(_result(assets=light))[0])
