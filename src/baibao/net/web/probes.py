"""
网站慢访问排查用到的单项探测。

每个函数独立可复用：HTTP/2 支持探测、ping、IP 归属地、首页静态资源分析、并发下载。
彼此不依赖，由 :mod:`baibao.net.web.check` 编排成一整套检测。
"""

import json
import os
import platform
import re
import socket
import statistics
import subprocess
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, cast
from urllib.parse import urljoin, urlparse

from .http_timing import USER_AGENT, HttpTiming, create_ssl_context, timed_get

#: 归属地查询超时（秒）。归属地只是辅助信息：固定短超时、不跟随检测的 --timeout，免得拖慢主流程
GEO_TIMEOUT_S = 5.0

#: 首页引用的 JS/CSS（``src=`` / ``href=`` 属性值，可带 query）
_ASSET_RE = re.compile(r"""(?:src|href)=["']([^"']+?\.(?:js|css)(?:\?[^"']*)?)["']""", re.IGNORECASE)

#: 模块预加载标记（Vite 多分包特征）
_MODULEPRELOAD_RE = re.compile(r"""rel=["']modulepreload["']""", re.IGNORECASE)

# ping 输出里表示"探测根本没发出去"的关键词（目标解析失败、本机无路由等）：出现就不算丢包
_PING_DEAD_HINTS = (
    "could not find host",  # 英文 Windows
    "找不到主机",  # 中文 Windows
    "general failure",
    "一般故障",
    "unknown host",
    "name or service not known",  # Linux
    "network is unreachable",
    "网络不可达",
    "transmission failed",
)
_PING_TIME_RE = re.compile(r"(?:时间|time)[=<]\s*([\d.]+)\s*ms", re.IGNORECASE)
_PING_TTL_RE = re.compile(r"ttl[=:]", re.IGNORECASE)

# 境内外判定：country 命中任一即境内；港澳台两个源写法不同（ip-api 中文返回"中国 + 香港"，
# ipinfo 返回国家码 HK/TW/MO），单独按 region 识别，保证同一 IP 换源结论不变
_MAINLAND_HINTS = ("中国", "CN", "China")
_OFFSHORE_REGION_HINTS = ("香港", "澳门", "台湾", "Hong Kong", "Macao", "Macau", "Taiwan")


@dataclass
class PingStats:
    """
    系统 ping 的解析结果；各耗时字段单位为秒。

    Attributes:
        sent: 发送次数。
        recv: 收到应答次数。
        loss: 丢包率（0~1）。
        times: 每个收到应答的往返时间。
        min: 最小往返时间；一个都没收到时为 None。
        avg: 平均往返时间；一个都没收到时为 None。
        max: 最大往返时间；一个都没收到时为 None。
        error: ping 没能发出的原因（目标解析不了、本机无路由等）；正常探测为 None。
    """

    sent: int
    recv: int
    loss: float
    times: list[float] = field(default_factory=list[float])
    min: float | None = None
    avg: float | None = None
    max: float | None = None
    error: str | None = None


@dataclass
class GeoInfo:
    """
    IP 归属地。

    Attributes:
        country: 国家（ip-api 中文返回"中国"，ipinfo 返回国家码如 ``"US"``）。
        region: 省 / 州。
        city: 城市。
        org: 运营商或所属机构。
        source: 命中的归属地源名称。
        overseas: 是否境外（含港澳台）。
    """

    country: str
    region: str
    city: str
    org: str
    source: str = ""
    overseas: bool = False

    @property
    def location(self) -> str:
        """``国家 省/州 城市`` 拼成的归属地串，相邻重复项（如"中国 香港 香港"）只留一个。"""
        return " ".join(dict.fromkeys(x for x in (self.country, self.region, self.city) if x))


@dataclass
class ConcurrentResult:
    """
    N 路并发同时完整下载同一资源的测量结果。

    Attributes:
        streams: 并发路数。
        wall: 全部流跑完的实际耗时（秒）。
        ok: 成功的流数。
        fail: 失败的流数。
        agg_speed: 合计吞吐（字节/秒）：各成功流的线上字节之和 ÷ wall。
        slowest: 成功流里最慢一条的耗时；全部失败时为 None。
        per_stream_speed: 各成功流的端到端吞吐（字节/秒，取整）。
        errors: 各失败流的报错。
        agg_speeds: 这一档各轮测量的合计吞吐（字节/秒），按测量顺序；只测一轮时只有一项。
    """

    streams: int
    wall: float
    ok: int
    fail: int
    agg_speed: float
    slowest: float | None
    per_stream_speed: list[int] = field(default_factory=list[int])
    errors: list[str] = field(default_factory=list[str])
    agg_speeds: list[float] = field(default_factory=list[float])


def probe_h2(host: str, port: int = 443, timeout: float = 15.0, insecure: bool = False) -> str:
    """
    只做 TLS 握手探测服务端是否支持 HTTP/2（协商到即断开，不发请求）。

    同时 offer ``h2`` 与 ``http/1.1``：支持 h2 的服务端会选 h2，不支持的落到 http/1.1。
    只 offer h2 的话，仅支持 http/1.1 的服务端可能直接告警断开，被误判成探测失败。

    Args:
        host: 主机名。
        port: 端口。
        timeout: 超时秒数。
        insecure: 跳过证书校验。

    Returns:
        ``"h2"`` 或 ``"http/1.1"``；握手失败（证书错误、端口不通等）返回空串。
    """
    try:
        ctx = create_ssl_context(insecure, ("h2", "http/1.1"))
        with (
            socket.create_connection((host, port), timeout=timeout) as sock,
            ctx.wrap_socket(sock, server_hostname=host) as tls,
        ):
            return tls.selected_alpn_protocol() or "http/1.1"
    except (OSError, ValueError):
        return ""


def _first_hint_line(text: str) -> str | None:
    """返回 ping 输出里第一行命中"没发出去"关键词的原文；没命中返回 None。"""
    for line in text.splitlines():
        lowered = line.lower()
        if any(hint.lower() in lowered for hint in _PING_DEAD_HINTS):
            return line.strip()
    return None


def ping_stats(host: str, count: int, timeout_s: float = 2.0) -> PingStats:
    """
    调系统 ping 并解析延迟/丢包（兼容中英文输出）。

    Args:
        host: 目标主机（域名或 IP）。
        count: 发送次数。
        timeout_s: 单次等待应答的超时秒数。

    Returns:
        解析结果。ping 进程跑不起来（容器 / 精简系统）直接抛错，由调用方记为异常项。

    Raises:
        OSError: 系统没有 ping 命令。
        subprocess.TimeoutExpired: ping 超过整体保护超时仍未结束。
    """
    system = platform.system().lower()
    if system.startswith("win"):
        cmd = ["ping", "-n", str(count), "-w", str(int(timeout_s * 1000)), host]
        # 控制台代码页；不随 PYTHONUTF8 变，中文系统的"时间=xxms"才能对上
        encoding = "mbcs"
        env: dict[str, str] | None = None
    elif system == "darwin":
        cmd = ["ping", "-c", str(count), "-W", str(int(timeout_s * 1000)), host]
        encoding = "utf-8"
        env = {**os.environ, "LC_ALL": "C"}
    else:
        cmd = ["ping", "-c", str(count), "-W", str(max(1, int(timeout_s))), host]
        encoding = "utf-8"
        # 输出固定英文，time=xx ms 才稳定可解析
        env = {**os.environ, "LC_ALL": "C"}
    proc = subprocess.run(cmd, capture_output=True, check=False, env=env,
                          timeout=count * (timeout_s + 1) + 10)
    text = proc.stdout.decode(encoding, "replace")
    # ping 的延迟是毫秒，统一折算成秒，与其他计时口径一致
    times = [float(x) / 1000 for x in _PING_TIME_RE.findall(text)]
    recv = len(_PING_TTL_RE.findall(text))
    stats = PingStats(
        sent=count,
        recv=recv,
        loss=(count - recv) / count if count else 1.0,
        times=times,
        min=min(times) if times else None,
        avg=statistics.mean(times) if times else None,
        max=max(times) if times else None,
    )
    if recv == 0:
        stats.error = _first_hint_line(text)
    return stats


def _is_overseas(country: str, region: str) -> bool:
    """按国家与地区判是否境外：国家不在境内，或地区是港澳台。国家为空时无法判断，按境内。"""
    if any(hint in region for hint in _OFFSHORE_REGION_HINTS):
        return True
    return bool(country) and not any(hint in country for hint in _MAINLAND_HINTS)


def _json_object(text: str | None) -> dict[str, Any]:
    """
    把归属地接口返回的 JSON 解析成对象。

    Args:
        text: 响应 body 文本；None 当空对象。

    Returns:
        JSON 对象；不是 JSON 对象（数组、字符串、解析失败）时返回空字典，由调用方按"返回异常"处理。
    """
    try:
        data = json.loads(text or "{}")
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    # isinstance 会把 Any 收窄成 dict[Unknown, ...]，cast 回真实形状
    return cast("dict[str, Any]", data)


def _geo_ipapi(ip: str, timeout: float, insecure: bool) -> GeoInfo:
    """ip-api.com 免费接口（首选：国内可达性实测最好，中文，带 ISP/AS）。"""
    result = timed_get(
        f"http://ip-api.com/json/{ip}?lang=zh-CN&fields=status,country,regionName,city,isp,org,as",
        timeout=timeout, insecure=insecure, capture_body=True,
    )
    data = _json_object(result.body_text)
    if data.get("status") != "success":
        raise RuntimeError(f"ip-api 返回异常: {(result.body_text or '')[:200]}")
    return GeoInfo(
        country=str(data.get("country") or ""),
        region=str(data.get("regionName") or ""),
        city=str(data.get("city") or ""),
        org=str(data.get("isp") or data.get("org") or data.get("as") or ""),
    )


def _geo_ipinfo(ip: str, timeout: float, insecure: bool) -> GeoInfo:
    """ipinfo.io 兜底（境外服务，依赖国际链路，慢/丢包时段可能失败）。"""
    result = timed_get(f"https://ipinfo.io/{ip}/json", timeout=timeout, insecure=insecure,
                       capture_body=True)
    data = _json_object(result.body_text)
    if not data.get("country"):
        raise RuntimeError(f"ipinfo 返回异常: {(result.body_text or '')[:200]}")
    return GeoInfo(
        country=str(data.get("country") or ""),
        region=str(data.get("region") or ""),
        city=str(data.get("city") or ""),
        org=str(data.get("org") or ""),
    )


#: 归属地源回退链：按国内可达性排序，前一个失败才试下一个
GEO_PROVIDERS: tuple[tuple[str, Callable[[str, float, bool], GeoInfo]], ...] = (
    ("ip-api.com", _geo_ipapi),
    ("ipinfo.io", _geo_ipinfo),
)


def lookup_geo(ip: str, timeout: float = GEO_TIMEOUT_S, insecure: bool = False) -> GeoInfo:
    """
    IP 归属地查询：按 :data:`GEO_PROVIDERS` 顺序逐个源尝试，拿到即返回。

    Args:
        ip: 要查的 IP。
        timeout: 单个源的超时秒数。
        insecure: 查询 HTTPS 源时是否跳过证书校验。

    Returns:
        归属地（带 ``source`` 与归一化后的 ``overseas``）。

    Raises:
        RuntimeError: 全部归属地源都失败。
    """
    failures: list[str] = []
    for name, fetch in GEO_PROVIDERS:
        try:
            geo = fetch(ip, timeout, insecure)
            geo.source = name
            geo.overseas = _is_overseas(geo.country, geo.region)
            return geo
        except Exception as exc:
            failures.append(f"{name}: {type(exc).__name__}: {exc}")
    raise RuntimeError("全部归属地源失败；" + "；".join(failures))


def extract_assets(html: str, base_url: str) -> tuple[list[str], int]:
    """
    提取页面引用的 JS/CSS 资源（转绝对 URL，去重保序），并统计 modulepreload 次数。

    Args:
        html: 页面 HTML。
        base_url: 拼相对地址用的基准 URL。

    Returns:
        二元组 ``(assets, modulepreload)``。
    """
    seen: set[str] = set()
    assets: list[str] = []
    for match in _ASSET_RE.finditer(html):
        absolute = urljoin(base_url, match.group(1))
        if absolute not in seen:
            seen.add(absolute)
            assets.append(absolute)
    return assets, len(_MODULEPRELOAD_RE.findall(html))


def pick_throughput_target(assets: list[str], base_url: str,
                           sizes: dict[str, int | None] | None = None, page_bytes: int = 0,
                           min_page_bytes: int = 32 * 1024) -> str:
    """
    选吞吐测试目标：越大越能压出带宽差异，同源才代表本站。

    依次：

    1. **同源**资源里 HEAD 采样最大的那个——跨域资源走的是别家 CDN 的路径，测出来不代表本站；
    2. 同源资源没采到大小：按名字找主入口 ``index-*.js`` → 第一个 JS；
    3. 没有同源资源、而首页自己够大（``page_bytes`` ≥ ``min_page_bytes``）：用首页，它一定同源；
    4. 退而求其次用跨域资源：采样最大的 → ``index-*.js`` → 第一个 JS；
    5. 首页。

    回归：首页的 JS/CSS 全在别的域名上时，第 2 步曾按名字选中一个跨域的 1 KB 小文件
    （名字里带 ``index-``），放着几百 KB 的首页不用，整轮吞吐测试跟着作废。

    Args:
        assets: :func:`extract_assets` 提取到的资源列表。
        base_url: 页面地址，用来判断同源与兜底。
        sizes: :func:`head_sizes` 的采样结果；None 或没采到就退回按名字找。
        page_bytes: 首页 body 的线上字节数；不到 ``min_page_bytes`` 不拿来当吞吐目标。
        min_page_bytes: 目标至少要多大，速度数字才不只是握手噪声。

    Returns:
        吞吐测试目标 URL。
    """
    origin = urlparse(base_url).netloc.lower()
    same = [u for u in assets if urlparse(u).netloc.lower() == origin]
    same_set = set(same)
    other = [u for u in assets if u not in same_set]
    known = sizes or {}

    def largest(cands: list[str]) -> str | None:
        """采到大小的候选里挑最大的；都没采到返回 None。"""
        biggest = max(((known.get(u) or 0, u) for u in cands), default=(0, ""))
        return biggest[1] if biggest[0] else None

    def by_name(cands: list[str]) -> str | None:
        """没有大小可参考：主入口 index-*.js → 第一个 JS。"""
        for u in cands:
            if re.search(r"index-[^/]*\.js(\?|$)", u):
                return u
        for u in cands:
            if u.split("?")[0].endswith(".js"):
                return u
        return None

    page_is_big = base_url if page_bytes >= min_page_bytes else None
    return largest(same) or by_name(same) or page_is_big or largest(other) or by_name(other) or base_url


def head_sizes(urls: list[str], timeout: float, insecure: bool, limit: int = 12, *,
               user_agent: str = USER_AGENT) -> dict[str, int | None]:
    """
    并发 HEAD 采样资源原始大小（最多 ``limit`` 个）。

    部分服务器对 HEAD 不回 Content-Length，这类记为 None。

    Args:
        urls: 资源 URL 列表。
        timeout: 单请求超时秒数。
        insecure: 跳过证书校验。
        limit: 最多采样几个。
        user_agent: 发出的 User-Agent。

    Returns:
        URL → Content-Length（取不到为 None）。
    """
    sampled = urls[:limit]

    def one(u: str) -> tuple[str, int | None]:
        try:
            r = timed_get(u, timeout=timeout, insecure=insecure, method="HEAD", user_agent=user_agent)
            cl = r.headers.get("content-length")
            size = int(cl) if cl is not None else None
            return u, size if size else None  # 0 视为无效
        except Exception:
            return u, None

    sizes: dict[str, int | None] = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        for u, size in pool.map(one, sampled):
            sizes[u] = size
    return sizes


def concurrent_download(url: str, streams: int, timeout: float, insecure: bool, *,
                        user_agent: str = USER_AGENT, max_body: int | None = None,
                        max_seconds: float | None = None) -> ConcurrentResult:
    """
    N 路并发同时完整下载同一资源，测合计吞吐与最慢流（验证"并发越多越慢"的窄管道拥塞特征）。

    Args:
        url: 目标 URL。
        streams: 并发路数。
        timeout: 单请求超时秒数。
        insecure: 跳过证书校验。
        user_agent: 发出的 User-Agent。
        max_body: 每路最多读多少 body 字节就停；None 不限。
        max_seconds: 每路 body 最多传多少秒就停；None 不限。

    Returns:
        汇总结果；失败的流只计入 ``fail`` 与 ``errors``，不参与吞吐计算。
    """
    # 单流结果：(成功的 HttpTiming, 报错信息)；二者必有一个为空。入参是流的序号，用不到
    def one(_index: int) -> tuple[HttpTiming | None, str]:
        try:
            got = timed_get(url, timeout=timeout, insecure=insecure, user_agent=user_agent,
                            max_body=max_body, max_seconds=max_seconds)
            return got, ""
        except Exception as exc:
            return None, f"{type(exc).__name__}: {exc}"

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=streams) as pool:
        outcomes = list(pool.map(one, range(streams)))
    wall = time.perf_counter() - started
    ok = [timing for timing, _ in outcomes if timing is not None]
    return ConcurrentResult(
        streams=streams,
        wall=wall,
        ok=len(ok),
        fail=len(outcomes) - len(ok),
        agg_speed=sum(r.wire_total for r in ok) / wall if wall > 0 and ok else 0.0,
        slowest=max((r.total for r in ok), default=None),
        per_stream_speed=[round(r.speed) for r in ok],
        errors=[err for _, err in outcomes if err],
    )
