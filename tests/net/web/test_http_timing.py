"""baibao.net.web.http_timing 单元测试：分阶段计时 HTTP 客户端（打本地服务，不依赖外网）。"""

import gzip
import importlib
import inspect
import socket
import ssl
import zlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse

import pytest
from pykunlun.system import pip
from pykunlun.util import modutil

from baibao.net import web
from baibao.net.web import http_timing as ht
from baibao.net.web.http_timing import HttpTiming, timed_get
from tests.net.web.conftest import (
    BIG_GZIP,
    BIG_GZIP_RAW,
    CSS_BODY,
    DRIP_CHUNK,
    DRIP_CHUNKS,
    GZIP_RAW,
    JS_BODY,
    TEST_ROOT_PEM,
)


def test_parse_headers_lowercases_and_joins_duplicates() -> None:
    """状态码解析、头名统一小写、重复头以逗号拼接。"""
    head = b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nSet-Cookie: a=1\r\nSet-Cookie: b=2\r\nX-Empty:"
    status, headers = ht._parse_headers(head)
    assert status == 200
    assert headers == {"content-type": "text/html", "set-cookie": "a=1, b=2", "x-empty": ""}


def test_parse_headers_bad_status_line() -> None:
    """状态行不合法时状态码记 0，不抛错。"""
    assert ht._parse_headers(b"garbage\r\nA: 1")[0] == 0


@pytest.mark.parametrize(
    "data, expected",
    [
        (b"5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n", b"hello world"),  # 基本形态
        (b"5;ext=1\r\nhello\r\n0\r\nX-Trailer: t\r\n\r\n", b"hello"),  # 块扩展与 trailer 被忽略
        (b"5\r\nhel", b"hel"),  # 数据不完整：返回已解出的部分
        (b"zz\r\nhello", b""),  # 块长度不合法：停
    ],
)
def test_dechunk(data: bytes, expected: bytes) -> None:
    """chunked 解码：基本形态、块扩展/trailer、截断、非法长度。"""
    assert ht._dechunk(data) == expected


def test_decode_body_gzip_and_deflate() -> None:
    """gzip、zlib 封装的 deflate、裸 deflate 都能解；未知编码与解不开的原样返回。"""
    raw = b"payload " * 50
    assert ht._decode_body(gzip.compress(raw), "gzip") == raw
    assert ht._decode_body(zlib.compress(raw), "deflate") == raw
    compressor = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS)
    naked = compressor.compress(raw) + compressor.flush()
    assert ht._decode_body(naked, "deflate") == raw
    assert ht._decode_body(raw, "br") == raw
    assert ht._decode_body(b"not gzip at all", "gzip") == b"not gzip at all"


@pytest.mark.parametrize(
    "host, port, secure, expected",
    [
        ("example.com", 443, True, "example.com"),
        ("example.com", 80, False, "example.com"),
        ("example.com", 8080, False, "example.com:8080"),
        ("example.com", 8443, True, "example.com:8443"),
        ("::1", 8080, False, "[::1]:8080"),
    ],
)
def test_host_header(host: str, port: int, secure: bool, expected: str) -> None:
    """Host 头：默认端口省略，非默认端口带上，IPv6 字面量加方括号。"""
    assert ht._host_header(host, port, secure) == expected


def test_quote_url_part_keeps_escapes_and_reserved() -> None:
    """只编码空格、中文等非法字符；已有的 %XX 转义与保留字符原样保留。"""
    assert ht._quote_url_part("/a b/中文/%E4%BD%A0/", ht._SAFE_PATH_CHARS) == (
        "/a%20b/%E4%B8%AD%E6%96%87/%E4%BD%A0/"
    )
    assert ht._quote_url_part("/x~y/:@!$&'()*+,;=-._", ht._SAFE_PATH_CHARS) == "/x~y/:@!$&'()*+,;=-._"


def test_timed_get_fixed_length(site: str) -> None:
    """Content-Length 定长响应：状态、body、线上字节（含响应头）、各阶段耗时自洽。"""
    url = f"{site}/assets/index-abc123.js"
    r = timed_get(url)
    assert r.status == 200
    assert r.body_wire == len(JS_BODY)
    assert r.wire_total > r.body_wire
    assert r.hops == 1 and r.url == url and r.url_final == url
    assert r.ip == "127.0.0.1"
    assert r.tls == 0.0 and r.alpn == "" and r.tls_version == ""
    assert r.dns >= 0 and r.tcp >= 0 and r.server_phase >= 0 and r.body_t >= 0
    assert r.total >= r.hop_total > 0
    assert r.speed > 0 and r.transfer_speed > 0
    assert r.ttfb == pytest.approx(r.dns + r.tcp + r.tls + r.server_phase)
    assert not r.truncated and r.connect_failures == []


def test_timed_get_capture_body(site: str) -> None:
    """capture_body 才带 body_text，默认不带（免得整页 HTML 混进落盘数据）。"""
    r = timed_get(f"{site}/", capture_body=True)
    assert "index-abc123.js" in (r.body_text or "")
    assert r.headers["content-type"].startswith("text/html")
    assert timed_get(f"{site}/").body_text is None


def test_timed_get_chunked(site: str) -> None:
    """chunked 响应：body 解块后拼接，线上字节含分块开销。"""
    r = timed_get(f"{site}/chunked")
    assert r.decoded_bytes == len(b"hello chunked world")
    assert r.body_wire > r.decoded_bytes


def test_timed_get_compressed(site: str) -> None:
    """gzip / 裸 deflate：线上字节是压缩后大小，decoded_bytes 是解压后大小。"""
    r = timed_get(f"{site}/gzip", capture_body=True)
    assert r.body_text == GZIP_RAW.decode()
    assert r.body_wire == len(gzip.compress(GZIP_RAW))
    assert r.decoded_bytes == len(GZIP_RAW)
    assert r.body_wire < r.decoded_bytes
    d = timed_get(f"{site}/deflate-raw", capture_body=True)
    assert d.body_text == GZIP_RAW.decode()


def test_timed_get_no_content_length_reads_until_close(site: str) -> None:
    """没有 Content-Length：读到对端关闭为止。"""
    r = timed_get(f"{site}/no-length", capture_body=True)
    assert r.status == 200 and r.body_text == "streamed body without length"


def test_timed_get_skips_early_hints(site: str) -> None:
    """103 Early Hints 只是中间响应：状态码与 body 取后面那个真正的响应。"""
    r = timed_get(f"{site}/early", capture_body=True)
    assert r.status == 200 and r.body_text == "after early hints"


def test_timed_get_follows_redirects(site: str) -> None:
    """跟随重定向：请求数、最终 URL、全程线上字节累计（含每一跳的响应头）。"""
    r = timed_get(f"{site}/redirect")
    assert r.hops == 2 and r.status == 200
    assert r.url == f"{site}/redirect" and r.url_final == f"{site}/early"
    assert r.wire_total > r.body_wire
    rel = timed_get(f"{site}/redirect-relative")
    assert rel.hops == 2 and rel.url_final == f"{site}/early"


def test_timed_get_redirect_loop_stops_at_max_hops(site: str) -> None:
    """重定向环：走满 max_hops 后返回最后一个重定向响应，不会无限循环。"""
    r = timed_get(f"{site}/loop", max_hops=3)
    assert r.hops == 3 and r.status == 302
    with pytest.raises(ValueError, match="max_hops"):
        timed_get(f"{site}/", max_hops=0)


def test_timed_get_head_has_no_body(site: str) -> None:
    """HEAD：不读 body，但能从 Content-Length 拿到大小。"""
    r = timed_get(f"{site}/assets/index-abc123.js", method="HEAD")
    assert r.status == 200 and r.body_wire == 0
    assert r.headers["content-length"] == str(len(JS_BODY))


def test_timed_get_bodyless_status_ignores_content_length(site: str) -> None:
    """204 约定无 body：即使带了 Content-Length 也不等它，立刻返回。"""
    r = timed_get(f"{site}/204")
    assert r.status == 204 and r.body_wire == 0


def test_timed_get_sends_port_in_host_header_and_quotes_path(site: str) -> None:
    """非默认端口进 Host 头；带空格/中文的路径被百分号编码后服务端仍能路由回来。"""
    port = urlparse(site).port
    r = timed_get(f"{site}/echo", capture_body=True)
    assert r.body_text == f"127.0.0.1:{port}|/echo"
    quoted = timed_get(f"{site}/sp ace/é", capture_body=True)
    assert quoted.status == 200 and quoted.body_text == "quoted"


def test_timed_get_user_agent(site: str) -> None:
    """默认如实标识工具；可以换成浏览器 UA 或自定义 UA，跟随重定向后的请求也带同一个。"""
    assert timed_get(f"{site}/ua", capture_body=True).body_text == ht.USER_AGENT
    browser = timed_get(f"{site}/ua", capture_body=True, user_agent=ht.BROWSER_USER_AGENT)
    assert browser.body_text == ht.BROWSER_USER_AGENT
    custom = timed_get(f"{site}/to-ua", capture_body=True, user_agent="  MyTool/1.0  ")
    assert custom.hops == 2 and custom.body_text == "MyTool/1.0"  # 去首尾空白；重定向后不变


@pytest.mark.parametrize("bad", ["", "   ", "a\r\nX-Injected: 1", "a\x00b"])
def test_timed_get_rejects_bad_user_agent(bad: str) -> None:
    """UA 为空或含控制字符（换行会截断请求头，等于自己给自己注入请求头）：发请求之前就报 ValueError。"""
    with pytest.raises(ValueError, match="User-Agent"):
        timed_get("https://example.com/", user_agent=bad)


def test_timed_get_incomplete_headers_raises(site: str) -> None:
    """服务端一个字节都不回就断开：报响应头不完整，而不是挂死或返回半截数据。"""
    with pytest.raises(RuntimeError, match="响应头不完整"):
        timed_get(f"{site}/close")


def test_timed_get_timeout(site: str) -> None:
    """服务端迟迟不回：到超时就按 socket 超时抛 TimeoutError。"""
    with pytest.raises(TimeoutError):
        timed_get(f"{site}/slow", timeout=0.1)


@pytest.mark.parametrize("url", ["ftp://example.com/", "https://", "example"])
def test_timed_get_rejects_bad_url(url: str) -> None:
    """协议不是 http/https 或缺主机名：发请求之前就报 ValueError。"""
    with pytest.raises(ValueError):
        timed_get(url)


def test_timed_get_max_body_stops_early(site: str) -> None:
    """max_body：只读前 N 字节就停并标记截断；整个 body 本来就不超过 N 时不标记。"""
    r = timed_get(f"{site}/assets/index-abc123.js", max_body=1000)
    assert r.body_wire == 1000 and r.truncated
    whole = timed_get(f"{site}/assets/app.css", max_body=10_000)
    assert whole.body_wire == len(CSS_BODY) and not whole.truncated


def test_timed_get_max_seconds_stops_early(site: str) -> None:
    """max_seconds：body 传够这么久就停并标记没读完，不等整个文件下完（大文件测吞吐时用它封顶耗时）。"""
    r = timed_get(f"{site}/drip", max_seconds=0.3)
    assert r.truncated and 0 < r.body_wire < len(DRIP_CHUNK) * DRIP_CHUNKS
    assert r.body_t == pytest.approx(0.3, abs=0.1)


def test_timed_get_limits_leave_small_bodies_alone(site: str) -> None:
    """上限比 body 大（含刚好相等）：照常读完，不标记没读完。"""
    r = timed_get(f"{site}/assets/index-abc123.js", max_body=10 * 1024 * 1024, max_seconds=4.0)
    assert r.body_wire == len(JS_BODY) and not r.truncated
    exact = timed_get(f"{site}/assets/app.css", max_body=len(CSS_BODY))
    assert exact.body_wire == len(CSS_BODY) and not exact.truncated


def test_timed_get_decodes_truncated_gzip_leniently(site: str) -> None:
    """只读了前一部分的 gzip body：能解多少算多少，不抛"流不完整"（大文件触发上限时的常态）。"""
    assert len(BIG_GZIP) > 400_000  # 夹具够大，200 KB 处截断确实没读完
    r = timed_get(f"{site}/big-gzip", max_body=200_000, capture_body=True)
    assert r.truncated and r.body_wire == 200_000
    assert 0 < r.decoded_bytes < len(BIG_GZIP_RAW) and (r.body_text or "").startswith("item00000000")
    whole = timed_get(f"{site}/big-gzip")
    assert not whole.truncated and whole.decoded_bytes == len(BIG_GZIP_RAW)


def test_timed_get_falls_back_to_next_address(monkeypatch: pytest.MonkeyPatch, site: str) -> None:
    """首选地址连不上时按序回退到下一个：请求成功，失败明细记在 connect_failures。"""
    real = socket.getaddrinfo

    def fake_getaddrinfo(host: str, p: int | None, *args: Any, **kwargs: Any) -> list[tuple[Any, ...]]:
        infos = real(host, p, *args, **kwargs)
        bad = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("300.300.300.300", p or 80))
        return [bad, *infos]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    r = timed_get(f"{site}/assets/app.css")
    assert r.ip == "127.0.0.1" and r.body_wire == len(CSS_BODY)
    assert len(r.connect_failures) == 1
    assert r.connect_failures[0].ip == "300.300.300.300"


def test_resolve_host_dedupes_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """地址去重并保持系统偏好顺序。"""

    def fake(host: str, p: int | None, *args: Any, **kwargs: Any) -> list[tuple[Any, ...]]:
        entry = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 80))
        return [entry, entry, (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("2.2.2.2", 80))]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    ips, elapsed = ht.resolve_host("example.com", 80)
    assert ips == ["1.1.1.1", "2.2.2.2"] and elapsed >= 0


def test_speed_properties_handle_zero_denominator() -> None:
    """耗时为 0 时吞吐记 0 而不是除零。"""
    r = HttpTiming(url="u", url_final="u", ip="1.1.1.1", status=200, wire_total=100, body_wire=100)
    assert r.speed == 0.0 and r.transfer_speed == 0.0 and r.ttfb == 0.0


# ---------------------------------------------------------------- TLS 上下文与根证书

#: 桩 certifi 的 ``where()`` 回的路径（不指向真实文件）
FAKE_BUNDLE = "roots/cacert.pem"

#: 真的 certifi_bundle（在共用夹具把它换成桩之前先留一份）
REAL_CERTIFI_BUNDLE = ht.certifi_bundle


@pytest.fixture
def real_certifi_bundle(monkeypatch: pytest.MonkeyPatch) -> None:
    """把共用夹具换成桩的 certifi_bundle 换回真函数：下面几条用例测的就是它本身（pip、导入都换成桩）。"""
    monkeypatch.setattr(ht, "certifi_bundle", REAL_CERTIFI_BUNDLE)


@pytest.fixture
def no_system_roots(monkeypatch: pytest.MonkeyPatch) -> None:
    """把系统根证书库换成一张空白的上下文：这样上下文里有的根证书只可能是额外并入的。"""
    monkeypatch.setattr(ssl, "create_default_context", lambda: ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))


@pytest.fixture
def alpn_announced(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """记下每次建上下文时声明的 ALPN 协议列表（SSLContext 只能设、读不回来）。"""
    announced: list[list[str]] = []
    real_set = ssl.SSLContext.set_alpn_protocols

    def spy(ctx: ssl.SSLContext, protocols: list[str]) -> None:
        announced.append(protocols)
        real_set(ctx, protocols)

    monkeypatch.setattr(ssl.SSLContext, "set_alpn_protocols", spy)
    return announced


def _fake_certifi(monkeypatch: pytest.MonkeyPatch, *, importable: bool = True) -> None:
    """把 certifi 换成桩模块：``where()`` 固定回一个路径；``importable=False`` 模拟它导不了。"""
    real_import = importlib.import_module
    stub = SimpleNamespace(where=lambda: FAKE_BUNDLE)

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name != "certifi":
            return real_import(name, *args, **kwargs)
        if not importable:
            raise ImportError("certifi is broken")
        return stub

    monkeypatch.setattr(importlib, "import_module", fake_import)


def _ca_roots(ctx: ssl.SSLContext) -> int:
    """上下文信任的根证书张数。"""
    return ctx.cert_store_stats()["x509_ca"]


def test_ssl_context_merges_extra_roots(no_system_roots: None, alpn_announced: list[list[str]],
                                        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """证书校验开着：根证书 = 系统自带的 + certifi 的根证书包（包里那张根证书被加进来了）；只声明 http/1.1。"""
    pem = tmp_path / "extra-roots.pem"
    pem.write_text(TEST_ROOT_PEM, encoding="ascii")
    asked: list[bool] = []

    def fake_bundle(auto_install: bool = False) -> str | None:
        asked.append(auto_install)
        return str(pem)

    monkeypatch.setattr(ht, "certifi_bundle", fake_bundle)

    ctx = ht.create_ssl_context()

    assert asked == [True]  # 建上下文是真要用根证书的场合：certifi 没装就装
    assert _ca_roots(ctx) == 1
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    assert alpn_announced == [["http/1.1"]]


def test_ssl_context_insecure_loads_no_roots(no_system_roots: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """跳过校验时不去找根证书包：反正不校验，省下读根证书库（可能还要装 certifi）的时间。"""

    def never(*args: Any, **kwargs: Any) -> str | None:
        raise AssertionError("跳过校验时不该去找根证书包")

    monkeypatch.setattr(ht, "certifi_bundle", never)
    ctx = ht.create_ssl_context(insecure=True)
    assert ctx.verify_mode == ssl.CERT_NONE and not ctx.check_hostname
    assert _ca_roots(ctx) == 0


@pytest.mark.parametrize(
    ("text", "encoding"),
    [
        ("not a certificate", "ascii"),  # 内容根本不是证书
        (TEST_ROOT_PEM, "utf-16"),  # 被 PowerShell 之类的工具重存成了带 BOM 的 UTF-16
    ],
)
def test_ssl_context_survives_broken_extra_roots(no_system_roots: None, monkeypatch: pytest.MonkeyPatch,
                                                 tmp_path: Path, text: str, encoding: str) -> None:
    """根证书包读不了：只写一条告警，照常用系统自带的根证书校验，不降级成不校验。"""
    pem = tmp_path / "broken.pem"
    pem.write_text(text, encoding=encoding)
    monkeypatch.setattr(ht, "certifi_bundle", lambda auto_install=False: str(pem))

    ctx = ht.create_ssl_context()

    assert ctx.verify_mode == ssl.CERT_REQUIRED and _ca_roots(ctx) == 0


def test_ssl_context_is_cached_per_parameters(alpn_announced: list[list[str]]) -> None:
    """同样参数只建一次上下文（建一次要读根证书库，慢）；参数不同各建各的。"""
    plain = ht.create_ssl_context()
    h2 = ht.create_ssl_context(alpn=("h2", "http/1.1"))
    loose = ht.create_ssl_context(insecure=True)

    assert ht.create_ssl_context() is plain
    assert ht.create_ssl_context(alpn=("h2", "http/1.1")) is h2
    assert ht.create_ssl_context(insecure=True) is loose
    assert loose.verify_mode == ssl.CERT_NONE
    assert alpn_announced == [["http/1.1"], ["h2", "http/1.1"], ["http/1.1"]]  # 一共只建了 3 次


def _stub_certifi(monkeypatch: pytest.MonkeyPatch, *, installed: bool, importable: bool = True,
                  pip_result: tuple[bool, str] | None) -> list[tuple[tuple[Any, ...], dict[str, Any]]]:
    """certifi 相关的三样都换成桩，返回 pip 安装的调用记录。

    installed: 查"装没装"时的回答（pip 回装成功后翻成已装，磁盘上确实有了）。
    importable: 桩模块导不导得进来。
    pip_result: pip 安装的结果；None 表示不该走到安装，走到了直接断言失败。
    """
    state: dict[str, bool] = {"installed": installed}
    _fake_certifi(monkeypatch, importable=importable)
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def is_installed(name: str) -> bool:
        return state["installed"]

    def install(*args: Any, **kwargs: Any) -> tuple[bool, str]:
        assert pip_result is not None, "这里不该调用 pip 安装"
        calls.append((args, kwargs))
        state["installed"] = pip_result[0]
        return pip_result

    monkeypatch.setattr(modutil, "is_installed", is_installed)
    monkeypatch.setattr(pip, "install", install)
    return calls


def test_certifi_bundle_is_used_when_installed(real_certifi_bundle: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """certifi 已装：直接用它的根证书包，不去碰 pip。"""
    calls = _stub_certifi(monkeypatch, installed=True, pip_result=None)
    assert ht.certifi_bundle() == FAKE_BUNDLE
    assert ht.certifi_bundle(auto_install=True) == FAKE_BUNDLE
    assert calls == []


def test_certifi_bundle_does_not_install_unless_asked(real_certifi_bundle: None,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    """certifi 没装、调用方没要求自动安装：只回答"用不上"，不碰 pip；之后要求装时照样装。"""
    calls = _stub_certifi(monkeypatch, installed=False, pip_result=(True, ""))
    assert ht.certifi_bundle() is None
    assert calls == []
    assert ht.certifi_bundle(auto_install=True) == FAKE_BUNDLE
    assert len(calls) == 1


def test_certifi_bundle_is_a_public_entry() -> None:
    """certifi_bundle 对外开放：能从包顶层导入、在 __all__ 里，默认不自动安装。"""
    assert "certifi_bundle" in web.__all__
    assert web.certifi_bundle.__module__ == ht.__name__
    assert inspect.signature(web.certifi_bundle).parameters["auto_install"].default is False


def test_certifi_is_installed_once_when_missing(real_certifi_bundle: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """certifi 没装且要求自动安装：装一次（带上单独的超时上限），装完用它的根证书包；之后不再装。"""
    calls = _stub_certifi(monkeypatch, installed=False, pip_result=(True, ""))
    assert ht.certifi_bundle(auto_install=True) == FAKE_BUNDLE
    assert ht.certifi_bundle(auto_install=True) == FAKE_BUNDLE
    assert calls == [(("certifi",), {"timeout": ht.CERTIFI_INSTALL_TIMEOUT_S})]


@pytest.mark.parametrize(
    ("installed", "pip_result", "importable"),
    [
        (True, None, False),  # 装着却导不了：重装未必好，不值得为此联网
        (False, (False, "pip 的报错摘要"), True),  # 装不上（没网、没权限）
        (False, (True, ""), False),  # 装上了却导不了
    ],
)
def test_certifi_failure_falls_back_to_system_roots(
    real_certifi_bundle: None, monkeypatch: pytest.MonkeyPatch,
    installed: bool, pip_result: tuple[bool, str] | None, importable: bool,
) -> None:
    """让它自动安装也用不上：返回 None（证书校验退回只用系统自带的根证书库），不抛异常；装过没成就不再装。"""
    calls = _stub_certifi(monkeypatch, installed=installed, importable=importable, pip_result=pip_result)

    assert ht.certifi_bundle(auto_install=True) is None
    assert ht.certifi_bundle(auto_install=True) is None
    assert len(calls) == (0 if installed else 1)


def test_request_prepares_tls_context_before_the_clock_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    """https 请求在计时开始之前就拿到 TLS 上下文（建上下文的时间不计入任何阶段）；http 不建上下文。"""
    order: list[str] = []
    real_ctx = ht.create_ssl_context

    def spy_ctx(insecure: bool = False, *rest: Any) -> ssl.SSLContext:
        order.append(f"ctx(insecure={insecure})")
        return real_ctx(insecure, *rest)

    def stop(*args: Any, **kwargs: Any) -> Any:
        order.append("dns")
        raise OSError("到这里为止，不真联网")

    monkeypatch.setattr(ht, "create_ssl_context", spy_ctx)
    monkeypatch.setattr(socket, "getaddrinfo", stop)

    with pytest.raises(OSError, match="不真联网"):
        timed_get("https://example.com/", timeout=5.0, insecure=True)
    assert order == ["ctx(insecure=True)", "dns"]

    order.clear()
    with pytest.raises(OSError, match="不真联网"):
        timed_get("http://example.com/", timeout=5.0, insecure=True)
    assert order == ["dns"]
