"""
网站检测子包。

回答"网站打开慢到底慢在哪一段"：把一次请求拆成 DNS / TCP / TLS / 等响应头 / body 分别计时，
配上 ping、IP 归属地、首页静态资源概况、单流与并发吞吐、国内外对照组测速，自动下结论。
只用标准库。唯一的可选项是 certifi：HTTPS 证书校验在系统自带的根证书之外并入它的根证书，
第一次用到时没装会自动安装，装不上不影响检测。入口是 certifi_bundle。

包含子模块：

  - http_timing: 带分阶段计时的 HTTP 客户端（原始 socket，HTTP/1.1）
  - probes: 单项探测（HTTP/2 握手、ping、IP 归属地、静态资源分析、并发下载）
  - check: 编排成一整套检测并自动下结论（选项类 WebCheckOptions、结果类 WebCheckResult）
  - report: Markdown 报告、终端摘要、落盘

典型用法::

    from baibao.net.web import WebCheckOptions, check_website, render_report

    result = check_website("https://example.com/", WebCheckOptions(quick=True),
                           on_progress=print)
    print(render_report(result))
    for line in result.conclusions:
        print(line)
"""

from .check import (
    MAX_STREAM_TIERS,
    MAX_STREAMS,
    WebCheckOptions,
    WebCheckResult,
    build_conclusions,
    check_website,
    normalize_url,
    validate_streams,
)
from .http_timing import (
    BROWSER_USER_AGENT,
    USER_AGENT,
    ConnectFailure,
    HttpTiming,
    certifi_bundle,
    check_user_agent,
    resolve_host,
    timed_get,
)
from .probes import (
    GEO_PROVIDERS,
    ConcurrentResult,
    GeoInfo,
    PingStats,
    concurrent_download,
    extract_assets,
    lookup_geo,
    ping_stats,
    probe_h2,
)
from .report import render_report, render_summary, write_report

__all__ = [
    "BROWSER_USER_AGENT",
    "GEO_PROVIDERS",
    "MAX_STREAMS",
    "MAX_STREAM_TIERS",
    "USER_AGENT",
    "ConcurrentResult",
    "ConnectFailure",
    "GeoInfo",
    "HttpTiming",
    "PingStats",
    "WebCheckOptions",
    "WebCheckResult",
    "build_conclusions",
    "certifi_bundle",
    "check_user_agent",
    "check_website",
    "concurrent_download",
    "extract_assets",
    "lookup_geo",
    "normalize_url",
    "ping_stats",
    "probe_h2",
    "render_report",
    "render_summary",
    "resolve_host",
    "timed_get",
    "validate_streams",
    "write_report",
]
