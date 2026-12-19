"""
网站「打开慢」检测编排：按固定步骤跑完一整套探测，汇总数据并自动下结论。

步骤：
  1. DNS 解析 + HTTP/2 握手探测
  2. ping 延迟与丢包
  3. 首页请求分阶段计时（多次采样看抖动）
  4. IP 归属地（查实际连上的那个 IP，判断源站在境内还是境外）
  5. 首页静态资源概况：JS/CSS 数量、modulepreload chunk 数、体积估算
  6. 单流下载吞吐（多次取中位）
  7. 多并发下载吞吐（验证"并发越多越慢"的窄管道拥塞特征）
  8. 国内 / 国际对照组测速（三角定位卡点在哪一段）

发第一个请求之前先把 TLS 上下文备好（系统自带的根证书并入 certifi 的根证书，certifi 没装会自动装一次）：
建上下文要几十毫秒，不能落在计时窗口里。备不好不在这里中止，真发请求时还会再建一次，失败照常记进 errors。

单个步骤失败只记进 ``WebCheckResult.errors``、不中断整体；只有域名解析不了 / 首页完全打不开
才算检测没做成（``WebCheckResult.fatal``）。结论阈值来自一次跨境源站慢访问的实战排查经验。
"""

import platform
import statistics
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from typing import Any, TypeVar
from urllib.parse import urlparse

from ._fmt import fmt_alpn, fmt_bs, fmt_bytes, fmt_control, fmt_s
from .http_timing import (
    USER_AGENT,
    HttpTiming,
    certifi_bundle,
    check_user_agent,
    create_ssl_context,
    resolve_host,
    timed_get,
)
from .probes import (
    ConcurrentResult,
    GeoInfo,
    PingStats,
    concurrent_download,
    extract_assets,
    head_sizes,
    lookup_geo,
    pick_throughput_target,
    ping_stats,
    probe_h2,
)

T = TypeVar("T")

#: 国内对照测速目标（阿里国内 CDN 上的 npm 包）
DOMESTIC_CONTROL_URL = "https://registry.npmmirror.com/typescript/-/typescript-5.4.5.tgz"

#: 国际对照测速目标（Cloudflare 测速端点，10 MB）
INTL_CONTROL_URL = "https://speed.cloudflare.com/__down?bytes=10000000"

#: 响应头里出现任一个，即说明目标前面有 CDN / 缓存层（国内云厂商 CDN + Cloudflare + 海外主流托管平台）
CDN_HINT_HEADERS = (
    "cf-ray", "cf-cache-status",  # Cloudflare
    "x-cache", "x-cache-lookup",  # 通用缓存命中标记 / 腾讯云 CDN
    "x-swift-cache", "ali-swift-cache", "eagleid",  # 阿里云 CDN
    "eo-log-uuid",  # 腾讯 EdgeOne
    "x-cdn", "via",
    "x-nf-request-id",  # Netlify
    "x-served-by", "x-vercel-id",  # Fastly / Vercel
    "x-amz-cf-id", "x-amz-cf-pop",  # AWS CloudFront
)

#: 服务端处理（已扣除网络往返）的判定阈值（秒）：≤ FAST 正常，≤ SLOW 注意，再往上是异常
SERVER_FAST_S = 0.30
SERVER_SLOW_S = 1.0

#: 吞吐三角定位的最小目标字节数：再小的话一次请求几乎全是握手，速度数字只剩噪声，不做对比
TRIAGE_MIN_BYTES = 32 * 1024

#: 吞吐测试目标小于这个字节数时，单流速度里握手与等首字节的占比高，结论里提示别当带宽看
SMALL_TARGET_BYTES = 512 * 1024

#: 单流下载里握手、等首字节等固定开销占耗时的比例上限：超过它，"速度 = 字节 ÷ 全程耗时"就明显低于真实带宽。
#: 文件够大但链路往返长时同样会超，所以光看文件大小不够
OVERHEAD_SHARE_MAX = 0.25

#: 吞吐数字可信度的三档（:func:`throughput_confidence` 的返回值）
CONF_TOO_SMALL = "太小"
CONF_LOW = "偏低"
CONF_OK = "可靠"

def _fmt_threshold(n: int) -> str:
    """整档的阈值不带小数（``512 KB`` 而不是 ``512.0 KB``），写进口径里读着顺。"""
    return fmt_bytes(n).replace(".0 ", " ")


#: 给用户看的经验口径：目标多大时吞吐数字才可信。文件越大越准，没有上限；512 KB 只是下限
THROUGHPUT_RANGE_NOTE = (
    f"目标 {_fmt_threshold(SMALL_TARGET_BYTES)} 以上、握手占比不到 {OVERHEAD_SHARE_MAX:.0%} 才测得准"
)

#: 首页 HTML 小于这个字节数、又没引用任何 JS/CSS：多半拿到的是跳转壳页 / 反爬验证页，不是真实首页
STUB_HTML_BYTES = 1024

#: 单档并发路数上限：并发测试是验证"路数多了吞吐会不会掉"，不是压测；再高就对目标站不礼貌了
#: （也挡住 --streams 4,80 这类手误）
MAX_STREAMS = 16

#: 并发档位数上限：总下载量 = 各档路数之和 × 主包大小，档位太多同样离谱
MAX_STREAM_TIERS = 4

#: 吞吐测试单个请求的上限：body 最多读这么多字节、或最多传这么多秒，先到为准。
#: 不设上限的话，手动指定的大文件会被完整下载几十遍（单流各次 + 各档并发各轮）；
#: 传够几秒再停，读到的是稳定传输段的速度，慢链路上也不会被一个大文件拖住。
#: 字节上限只防极端带宽（4 秒能读几百 MB 的链路）：默认设置下吞吐测试共下载 39 次，16 MB 封顶时
#: 最坏约 600 MB 流量；再大会成倍增加，再小则快链路上握手占比又上来了
THROUGHPUT_MAX_BYTES = 16 * 1024 * 1024
THROUGHPUT_MAX_SECONDS = 4.0


@dataclass
class WebCheckOptions:
    """
    检测选项。

    Attributes:
        runs: 首页计时 / 单流吞吐的采样次数。
        ping_count: ping 次数。
        streams: 并发测试的流数档位（从小到大）。
        timeout: 单请求超时秒数。
        quick: 快速模式：采样次数减半，只测 4 并发。
        no_geo: 跳过 IP 归属地查询。
        no_control: 跳过国内 / 国际对照测速。
        insecure: 跳过 HTTPS 证书校验（公司 TLS 解密网关场景）。
        user_agent: 发出的 User-Agent。默认如实标识工具；站点对非浏览器 UA 只回壳页 / 验证页时，
            换 :data:`~baibao.net.web.http_timing.BROWSER_USER_AGENT`。
        target_file: 手动指定吞吐测试用的文件 URL（``--target-file``）；None 自动挑选。自动挑到的目标太小时，
            指一个同源、够大的文件才测得准。
    """

    runs: int = 3
    ping_count: int = 10
    streams: tuple[int, ...] = (4, 8)
    timeout: float = 15.0
    quick: bool = False
    no_geo: bool = False
    no_control: bool = False
    insecure: bool = False
    user_agent: str = USER_AGENT
    target_file: str | None = None


@dataclass
class AssetSummary:
    """
    首页静态资源概况。

    Attributes:
        urls: 提取到的 JS/CSS 绝对 URL（去重保序）。
        total: 资源个数。
        modulepreload: modulepreload 预加载个数。
        sizes: HEAD 采样到的原始大小（URL → 字节数，取不到为 None）。
        sampled_bytes: 采样到的原始大小合计。
        est_wire: 采样原始大小按 gzip 约 3:1 估的线上传输量；没采到为 None。
        target: 吞吐测试目标 URL。
        target_manual: 吞吐目标是否由使用者手动指定（``--target-file``），而不是自动挑选的。
        est_firstload_sec: 采样资源按单流传输段速度（不含握手）下载要多久；吞吐目标不到 32 KB 时测不准，为 None。
        html_bytes: 首页 HTML 解码后的字节数；没取到为 0。
    """

    urls: list[str] = field(default_factory=list[str])
    total: int = 0
    modulepreload: int = 0
    sizes: dict[str, int | None] = field(default_factory=dict[str, int | None])
    sampled_bytes: int = 0
    est_wire: float | None = None
    target: str = ""
    target_manual: bool = False
    est_firstload_sec: float | None = None
    html_bytes: int = 0


@dataclass
class WebCheckResult:
    """
    一次检测的全部测量数据与结论；各耗时字段单位为秒，吞吐字段单位为字节/秒。

    Attributes:
        url: 规范化后的目标 URL。
        host: 主机名。
        tested_at: 测试时间（本地时间）。
        python: 解释器版本。
        platform: 平台描述。
        runs: 实际采样次数（已按 ``quick`` 折算）。
        streams: 实际测试的并发档位（已按 ``quick`` 折算）。
        user_agent: 本次检测发出的 User-Agent。
        ip_all: 域名解析出的全部地址（系统偏好顺序）。
        alpn: HTTP/2 握手探测结果（``"h2"`` / ``"http/1.1"``；非 HTTPS 或探测失败为空串）。
        geo: 实际连上 IP 的归属地。
        ping: ping 结果。
        home_runs: 首页各次采样的分阶段计时。
        ttfb_med: 首字节时间中位（dns + tcp + tls + server_phase）。
        page_med: 首页整页耗时中位（末跳）。
        server_phase_med: 请求→响应头耗时中位（含一个网络往返）。
        rtt: 网络往返时间估计（ping 平均；ping 不可用时取 TCP 握手中位）。
        server_pure_med: 扣除 RTT 后的服务端处理中位。
        tls_max: TLS 握手最长耗时。
        status: 首页最终状态码。
        home_headers: 首页最后一次成功响应的响应头。
        assets: 首页静态资源概况。
        single_runs: 单流下载各次采样。
        single_speed_med: 单流端到端速度中位。
        conc: 各并发档位的下载结果。
        dom_speed: 国内对照的稳态速度（整个对照文件下完）。
        intl_speed: 国际对照的稳态速度（整个对照文件下完）。
        dom_speed_same: 国内对照"只拿与目标主包等量字节"的速度，与目标同样采样次数取中位；三角定位用这个。
        intl_speed_same: 国际对照的同尺寸速度（同上）。
        conclusions: 自动结论，每条一句"判断 + 关键数字"，以 ``[前提]`` / ``[异常]`` / ``[注意]`` / ``[建议]`` /
            ``[正常]`` / ``[提示]`` 开头；``[前提]`` 说明这份结果可不可信（拿到的可能不是真实页面、吞吐目标是跨域资源）。
        suggestions: 处置建议。
        errors: 各步骤的异常（步骤名 → 报错），不影响已完成的项。
        fatal: 检测没做成的原因（域名解析不了 / 首页完全打不开）；正常为 None。
    """

    url: str
    host: str
    tested_at: str
    python: str
    platform: str
    runs: int
    streams: tuple[int, ...]
    user_agent: str = USER_AGENT
    ip_all: list[str] = field(default_factory=list[str])
    alpn: str = ""
    geo: GeoInfo | None = None
    ping: PingStats | None = None
    home_runs: list[HttpTiming] = field(default_factory=list[HttpTiming])
    ttfb_med: float | None = None
    page_med: float | None = None
    server_phase_med: float | None = None
    rtt: float | None = None
    server_pure_med: float | None = None
    tls_max: float | None = None
    status: int = 0
    home_headers: dict[str, str] = field(default_factory=dict[str, str])
    assets: AssetSummary = field(default_factory=AssetSummary)
    single_runs: list[HttpTiming] = field(default_factory=list[HttpTiming])
    single_speed_med: float | None = None
    conc: list[ConcurrentResult] = field(default_factory=list[ConcurrentResult])
    dom_speed: float | None = None
    intl_speed: float | None = None
    dom_speed_same: float | None = None
    intl_speed_same: float | None = None
    conclusions: list[str] = field(default_factory=list[str])
    suggestions: list[str] = field(default_factory=list[str])
    errors: dict[str, str] = field(default_factory=dict[str, str])
    fatal: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """
        转成可直接 ``json.dumps`` 的字典（嵌套 dataclass 一并展开）。

        Returns:
            JSON 友好的字典。
        """
        return asdict(self)


def normalize_url(url: str) -> str:
    """
    规范化待检测 URL：去首尾空白，缺协议时补 https，并校验协议、主机名与端口。

    Args:
        url: 用户输入的 URL。

    Returns:
        规范化后的 URL。

    Raises:
        ValueError: 协议不是 http / https，或缺主机名、端口不合法。
    """
    url = url.strip()
    if "://" not in url:
        url = f"https://{url}"
    p = urlparse(url)
    if p.scheme.lower() not in ("http", "https"):
        raise ValueError(f"仅支持 http / https 地址: {url}")
    if not p.hostname:
        raise ValueError(f"无法从 URL 解析主机名: {url}")
    _ = p.port  # 端口不合法时这里抛 ValueError，提前到发请求之前
    return url


def validate_streams(streams: tuple[int, ...]) -> None:
    """
    校验并发档位：每档 1 ~ :data:`MAX_STREAMS` 路，最多 :data:`MAX_STREAM_TIERS` 档。

    命令行解析与 :func:`check_website` 都走这里，当库直接调同样拦得住。

    Args:
        streams: 并发档位（每档的路数）。

    Raises:
        ValueError: 一档都没有、某档路数不在 1 ~ MAX_STREAMS 之间，或档位数超过 MAX_STREAM_TIERS。
    """
    if not streams:
        raise ValueError("并发流数至少要有一档")
    if len(streams) > MAX_STREAM_TIERS:
        raise ValueError(f"并发档位最多 {MAX_STREAM_TIERS} 档，收到 {len(streams)} 档: {list(streams)}")
    illegal = [n for n in streams if n < 1 or n > MAX_STREAMS]
    if illegal:
        raise ValueError(f"每档并发路数应在 1~{MAX_STREAMS} 之间，收到: {illegal}")


def _safe(errors: dict[str, str], say: Callable[[str], None], label: str,
          fn: Callable[..., T], *args: Any, **kwargs: Any) -> T | None:
    """
    跑一个探测步骤：失败记进 ``errors`` 并回报，不中断整体流程。

    Args:
        errors: 异常记录表（步骤名 → 报错）。
        say: 进度回报函数。
        label: 步骤名。
        fn: 要执行的探测函数。
        *args / **kwargs: 传给 ``fn`` 的参数。

    Returns:
        ``fn`` 的返回值；抛异常时返回 None。
    """
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        errors[label] = f"{type(exc).__name__}: {exc}"
        say(f"  !! {label} 失败: {type(exc).__name__}: {exc}")
        return None


def _summarize(d: WebCheckResult) -> None:
    """首页各次采样 → 中位数与极值，并估算 RTT 与扣除 RTT 后的服务端处理时间。"""
    home = d.home_runs
    d.status = home[-1].status
    d.home_headers = home[-1].headers
    d.ttfb_med = statistics.median(r.ttfb for r in home)
    d.page_med = statistics.median(r.hop_total for r in home)
    d.server_phase_med = statistics.median(r.server_phase for r in home)
    d.tls_max = max(r.tls for r in home)
    # RTT 估计：优先 ping 平均值（经 TLS 解密网关时 TCP 握手只到网关，会偏小）；
    # ping 不可用（目标禁 ICMP 等）退回 TCP 握手中位（SYN → SYN/ACK 恰好一个往返）
    ping_avg = d.ping.avg if d.ping is not None and d.ping.times else None
    rtt = ping_avg if ping_avg is not None else statistics.median(r.tcp for r in home)
    d.rtt = rtt
    d.server_pure_med = max(0.0, d.server_phase_med - rtt)


def check_website(url: str, options: WebCheckOptions | None = None, *,
             on_progress: Callable[[str], None] | None = None) -> WebCheckResult:
    """
    对一个 URL 跑完整套慢访问检测。

    Args:
        url: 目标 URL（缺协议按 https）。
        options: 检测选项；None 用默认值。
        on_progress: 进度回报函数，每个步骤标题、每行明细各回调一次；None 不回报。

    Returns:
        检测结果。域名解析不了或首页完全打不开时 ``fatal`` 非空，其余字段尽量保留已测到的数据。

    Raises:
        ValueError: URL 不合法（协议不是 http / https、缺主机名、端口不合法），并发档位超出上限，
            ``user_agent`` 为空 / 含控制字符，或 ``target_file`` 不是合法的 http / https 地址。
    """
    opts = options if options is not None else WebCheckOptions()
    say: Callable[[str], None] = on_progress if on_progress is not None else (lambda _msg: None)
    url = normalize_url(url)
    runs = max(1, opts.runs // 2) if opts.quick else opts.runs
    streams = (4,) if opts.quick else opts.streams
    validate_streams(streams)
    timeout, insecure = opts.timeout, opts.insecure
    ua = check_user_agent(opts.user_agent)
    # 手动指定的吞吐目标在发第一个请求之前就校验：地址拼错了不该等探测跑一半才报
    target_file = normalize_url(opts.target_file) if opts.target_file else None

    p = urlparse(url)
    host = p.hostname or ""
    secure = p.scheme == "https"
    port = p.port or (443 if secure else 80)

    d = WebCheckResult(
        url=url,
        host=host,
        tested_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        python=platform.python_version(),
        platform=platform.platform(),
        runs=runs,
        streams=streams,
        user_agent=ua,
    )
    err = d.errors

    # 步骤标题按执行顺序排好，进度号按标题反查，跳过的步骤（--no-geo / --no-control）不占号
    t_dns, t_ping, t_home = "DNS 解析", f"ping x{opts.ping_count}", f"首页分阶段计时 x{runs}"
    t_geo = "IP 归属地"
    t_assets, t_single = "首页静态资源", "单流下载吞吐"
    t_conc = f"并发吞吐（{'+'.join(map(str, streams))} 路）"
    t_control = "对照组测速（国内 / 国际）"
    titles = [t_dns, t_ping, t_home]
    if not opts.no_geo:
        titles.append(t_geo)
    titles += [t_assets, t_single, t_conc]
    if not opts.no_control:
        titles.append(t_control)

    def step(title: str) -> None:
        say(f"[{titles.index(title) + 1}/{len(titles)}] {title}")

    # TLS 上下文先备好：建上下文、并入 certifi 的根证书要几十毫秒（首次还要自动安装），不能落在计时窗口里，
    # 也不能等到并发下载时让几个线程同时触发。目标站是 HTTP 且关了对照时用不到，就不备。
    # 备不好也不在这里中止：真发请求时还会再建一次，失败照常记进 errors
    if secure or not opts.no_control:
        _safe(err, say, "准备 HTTPS 证书校验", create_ssl_context, insecure)

    step(t_dns)
    try:
        ip_all, _ = resolve_host(host, port)
    except (OSError, UnicodeError) as exc:
        d.fatal = f"域名无法解析: {host}（{type(exc).__name__}: {exc}）"
        return d
    d.ip_all = ip_all
    say(f"  {host} -> {', '.join(ip_all)}")
    if secure:
        d.alpn = probe_h2(host, port, timeout, insecure)
        if d.alpn:
            say(f"  HTTP/2 探测: {fmt_alpn(d.alpn)}")

    step(t_ping)
    d.ping = _safe(err, say, "ping", ping_stats, host, opts.ping_count, 2.0)
    if d.ping is not None:
        say(f"  丢包 {d.ping.loss * 100:.0f}%，平均 {fmt_s(d.ping.avg)}")

    step(t_home)
    for i in range(runs):
        r = _safe(err, say, f"首页计时#{i + 1}", timed_get, url, timeout=timeout, insecure=insecure,
                  user_agent=ua)
        if r is None:
            continue
        d.home_runs.append(r)
        fallback = f"（首选地址连不上，回退 {r.ip}）" if r.connect_failures else ""
        say(
            f"  #{i + 1}: dns={fmt_s(r.dns)} tcp={fmt_s(r.tcp)} tls={fmt_s(r.tls)} "
            f"等响应头={fmt_s(r.server_phase)} 总={fmt_s(r.hop_total)} [{r.status}] "
            f"{fmt_bytes(r.wire_total)}{fallback}"
        )
    if not d.home_runs:
        d.fatal = "首页完全打不开（后面测吞吐没有意义），具体报错见 errors"
        d.conclusions = ["[异常] 目标完全无法访问。"]
        if any(text.startswith("SSLCertVerificationError") for text in err.values()):
            # 这里只问结果：开头建上下文时已经找过 certifi（没装也试过装了），不传 auto_install，不会再触发安装
            if certifi_bundle() is None:
                d.conclusions.append(
                    "[提示] 是证书校验失败：certifi 没用上，根证书只用了本机自带的。"
                    "手动执行 pip install certifi 后重跑；公司 TLS 解密网关所致就加 --insecure"
                )
            else:
                d.conclusions.append(
                    "[提示] 是证书校验失败：certifi 和本机的根证书都不认它，"
                    "多是公司 TLS 解密网关或内网自签证书，加 --insecure 跳过校验"
                )
        return d
    _summarize(d)

    if not opts.no_geo:
        step(t_geo)
        # 查实际连上的 IP：多地址回退时它未必是解析列表里的第一个
        connected_ip = d.home_runs[-1].ip
        d.geo = _safe(err, say, "geo", lookup_geo, connected_ip, insecure=insecure)
        if d.geo is not None:
            say(f"  {connected_ip}: {d.geo.location} / {d.geo.org or '-'}（来源 {d.geo.source}）")

    step(t_assets)
    homepage = _safe(err, say, "首页HTML", timed_get, url, timeout=timeout, insecure=insecure,
                     capture_body=True, user_agent=ua)
    html = (homepage.body_text or "") if homepage is not None else ""
    assets, preload = extract_assets(html, url)
    sizes = _safe(err, say, "资源HEAD采样", head_sizes, assets, timeout, insecure, user_agent=ua) or {}
    sampled_bytes = sum(v for v in sizes.values() if v)
    if target_file:
        target, target_manual = target_file, True
    else:
        page_wire = int(statistics.median(r.body_wire for r in d.home_runs))
        target = pick_throughput_target(assets, url, sizes, page_wire, TRIAGE_MIN_BYTES)
        target_manual = False
    d.assets = AssetSummary(
        urls=assets,
        total=len(assets),
        modulepreload=preload,
        sizes=sizes,
        sampled_bytes=sampled_bytes,
        est_wire=sampled_bytes / 3 if sampled_bytes else None,
        target=target,
        target_manual=target_manual,
        html_bytes=homepage.decoded_bytes if homepage is not None else 0,
    )
    say(f"  JS/CSS {len(assets)} 个（modulepreload {preload}），吞吐目标: {target}"
        f"（{describe_target(target, url, target_manual)}）")

    step(t_single)
    for i in range(runs):
        r = _safe(err, say, f"单流#{i + 1}", timed_get, target, timeout=timeout, insecure=insecure,
                  user_agent=ua, **_throughput_limits())
        if r is None:
            continue
        d.single_runs.append(r)
        cut = "，读够上限即停" if r.truncated else ""
        say(f"  #{i + 1}: {fmt_bytes(r.wire_total)} / {fmt_s(r.total)} = {fmt_bs(r.speed)}{cut}")
    d.single_speed_med = statistics.median(r.speed for r in d.single_runs) if d.single_runs else None
    # 单流速度出来后，才能估"首屏采样资源按此速度要下多久"。用传输段速度（不含握手），和结论里
    # "不含握手"的说法一致；吞吐目标不到 32 KB 时传输段测不准（错误页、壳页更是如此），干脆不估——
    # 否则一个 1 KB 的错误页就能算出"首屏要下 50 秒"
    transfer = [r.transfer_speed for r in d.single_runs if r.body_wire >= TRIAGE_MIN_BYTES and r.transfer_speed > 0]
    if d.assets.est_wire and transfer:
        d.assets.est_firstload_sec = d.assets.est_wire / statistics.median(transfer)

    step(t_conc)
    # 每档测多轮取中位：只测一轮的话，目标小的时候一条流偶然慢一下，合计吞吐就被拖低，
    # "并发越多吞吐越差"的结论会凭空翻出来（实测百度首页：8 并发偶发 2.3 MB/s，复测 6 轮都在 6.6 MB/s 以上）。
    # 轮数与单流采样相同（默认 3 轮，够滤掉一个离群轮）；快速模式（runs 折算后为 1）仍只测一轮
    for n in streams:
        conc_rounds = max(1, runs)
        rounds: list[ConcurrentResult] = []
        for i in range(conc_rounds):
            label = f"并发{n}路" + (f"#{i + 1}" if conc_rounds > 1 else "")
            got = _safe(err, say, label, concurrent_download, target, n, timeout, insecure, user_agent=ua,
                        **_throughput_limits())
            if got is not None:
                rounds.append(got)
        if not rounds:
            continue
        best = median_concurrent(rounds)
        say(f"  {n} 路: 合计 {fmt_bs(best.agg_speed)}，最慢流 {fmt_s(best.slowest)}（成功 {best.ok}）"
            + (f"，{len(rounds)} 轮取中位" if len(rounds) > 1 else ""))
        d.conc.append(best)

    if not opts.no_control:
        step(t_control)
        dom = _safe(err, say, "国内对照", _control_steady, DOMESTIC_CONTROL_URL, timeout, insecure, ua)
        intl = _safe(err, say, "国际对照", _control_steady, INTL_CONTROL_URL, timeout, insecure, ua)
        for side, source, steady in (("国内", DOMESTIC_CONTROL_URL, dom), ("国际", INTL_CONTROL_URL, intl)):
            if steady is not None and steady.url_final != source:
                say(f"  {side}对照 {urlparse(source).netloc} 会跳转，"
                    f"已从最终地址 {urlparse(steady.url_final).netloc} 起测")
        d.dom_speed = dom.speed if dom is not None else None
        d.intl_speed = intl.speed if intl is not None else None
        # 同尺寸对照：三条路径各拿同样多的字节比耗时，口径才一致
        # （稳态速度是拿对照大文件算的，几十~几百 KB 的主包拿去比必然吃亏）。
        # 和目标一样采样 runs 次取中位：目标主包小的时候单次采样抖动大，一次定不了结论。
        # 对照同样带时间上限：目标是大文件时，慢链路上的对照不至于为了拿同样多的字节拖上几分钟
        probe_bytes = _target_body_bytes(d)
        if probe_bytes:
            # 同尺寸探测打稳态实际起测的地址（对照跳转过的话就是最终地址）；稳态没测成就还打原地址
            dom_url = dom.url_final if dom is not None else DOMESTIC_CONTROL_URL
            intl_url = intl.url_final if intl is not None else INTL_CONTROL_URL
            dom_speeds = _safe(err, say, "国内对照(同尺寸)", _same_size_speeds, dom_url,
                               probe_bytes, dom, runs, timeout, insecure, ua)
            intl_speeds = _safe(err, say, "国际对照(同尺寸)", _same_size_speeds, intl_url,
                                probe_bytes, intl, runs, timeout, insecure, ua)
            d.dom_speed_same = statistics.median(dom_speeds) if dom_speeds else None
            d.intl_speed_same = statistics.median(intl_speeds) if intl_speeds else None
            for name, speeds in (("国内", dom_speeds), ("国际", intl_speeds)):
                if speeds and len(speeds) > 1:
                    samples = " / ".join(fmt_bs(s) for s in speeds)
                    say(f"  {name}对照(同尺寸) x{len(speeds)}: {samples}")
        say(f"  国内(npmmirror): {fmt_control(d.dom_speed, d.dom_speed_same)}")
        say(f"  国际(Cloudflare): {fmt_control(d.intl_speed, d.intl_speed_same)}")

    d.conclusions, d.suggestions = build_conclusions(d)
    return d


def _throughput_limits(max_bytes: int | None = None) -> dict[str, Any]:
    """
    吞吐测试每次下载的上限参数（展开后传给 :func:`timed_get` / :func:`concurrent_download`）。

    单流、各档并发、国内 / 国际对照都走这里，保证所有吞吐数字是同一口径量出来的。

    Args:
        max_bytes: 覆盖默认的字节上限（同尺寸对照只拿与目标等量的字节时用）；None 用
            :data:`THROUGHPUT_MAX_BYTES`。

    Returns:
        含 ``max_body`` 与 ``max_seconds`` 的关键字参数。
    """
    return {
        "max_body": THROUGHPUT_MAX_BYTES if max_bytes is None else max_bytes,
        "max_seconds": THROUGHPUT_MAX_SECONDS,
    }


def _control_steady(url: str, timeout: float, insecure: bool, user_agent: str = USER_AGENT) -> HttpTiming:
    """
    对照站的稳态下载（上限同其他吞吐下载，见 :func:`_throughput_limits`）。

    对照地址会跳转时（npmmirror 的 registry 地址 302 到 cdn 域名）跟到最终地址，再从最终地址
    重新下载一次：:func:`timed_get` 的全程耗时含重定向那一跳，对照就比目标多付一次握手、速度被压低
    （实测 40 KB 的采样，多出的握手占六成耗时），拿去和目标做同尺寸对比就失真了。

    Args:
        url: 对照地址。
        timeout: 单请求超时秒数。
        insecure: 跳过证书校验。
        user_agent: 发出的 User-Agent。

    Returns:
        稳态下载的计时结果；``url_final`` 是实际起测的地址，同尺寸探测接着打它。

    Raises:
        OSError / ssl.SSLError / RuntimeError: 同 :func:`timed_get`。
    """
    got = timed_get(url, timeout=timeout, insecure=insecure, user_agent=user_agent, **_throughput_limits())
    # 跳转次数用尽、最后仍停在重定向响应上的没有"最终地址"可打，不再重试
    if got.hops > 1 and not (300 <= got.status < 400):
        return timed_get(got.url_final, timeout=timeout, insecure=insecure, user_agent=user_agent,
                         **_throughput_limits())
    return got


def describe_target(target: str, page_url: str, manual: bool = False) -> str:
    """
    吞吐目标是哪一类：同源资源 / 首页本身 / 跨域资源；手动指定的标"手动指定"。

    Args:
        target: 吞吐测试目标 URL。
        page_url: 页面地址。
        manual: 是否由使用者手动指定（``--target-file``）。

    Returns:
        ``"同源资源"`` / ``"首页本身"`` / ``"跨域资源"``；手动指定时返回 ``"手动指定"``，
        指到了别的域名上则返回 ``"手动指定，跨域资源"``。
    """
    if target == page_url:
        kind = "首页本身"
    elif urlparse(target).netloc.lower() != urlparse(page_url).netloc.lower():
        kind = "跨域资源"
    else:
        kind = "同源资源"
    if manual:
        return "手动指定，跨域资源" if kind == "跨域资源" else "手动指定"
    return kind


def median_concurrent(rounds: list[ConcurrentResult]) -> ConcurrentResult:
    """
    同一档位多轮并发测量的汇总。

    ``agg_speed`` 取各轮合计吞吐的中位数（偶数轮时是中间两个的平均）；``wall`` / ``slowest`` /
    ``per_stream_speed`` 取吞吐最接近这个中位数的一轮，让它们和 ``agg_speed`` 出自同一轮、数字自洽。
    各轮的合计吞吐另记在 ``agg_speeds``，供"并发越多吞吐越差"逐轮核对。

    Args:
        rounds: 同一档位的各轮结果（至少一轮）。

    Returns:
        汇总后的结果；``streams`` / ``ok`` / ``fail`` / ``errors`` 取中位那一轮。

    Raises:
        ValueError: ``rounds`` 为空。
    """
    if not rounds:
        raise ValueError("median_concurrent 需要至少一轮结果")
    agg = statistics.median(r.agg_speed for r in rounds)
    middle = min(rounds, key=lambda c: abs(c.agg_speed - agg))
    return replace(middle, agg_speed=agg, agg_speeds=[r.agg_speed for r in rounds])


def throughput_size(d: WebCheckResult) -> int | None:
    """
    吞吐目标的线上字节数（含响应头；各次单流采样的中位，向下取整）。

    Args:
        d: 已跑完单流采样的检测数据。

    Returns:
        字节数；没有采样数据时为 None。
    """
    if not d.single_runs:
        return None
    return int(statistics.median(r.wire_total for r in d.single_runs))


def overhead_share(d: WebCheckResult) -> float | None:
    """
    单流下载里握手、等首字节等固定开销占耗时的比例（各次采样的中位）。

    等于 ``(全程耗时 − body 下载耗时) ÷ 全程耗时``。它越高，"速度 = 字节 ÷ 全程耗时"就越低于真实带宽。

    Args:
        d: 已跑完单流采样的检测数据。

    Returns:
        0 ~ 1 之间的比例；没有采样数据（或耗时为 0）时为 None。
    """
    shares = [(r.total - r.body_t) / r.total for r in d.single_runs if r.total > 0]
    return statistics.median(shares) if shares else None


def throughput_confidence(d: WebCheckResult) -> tuple[str, str]:
    """
    判断吞吐数字可不可信，给用户一个明确的说法（文件多大、为什么不准）。

    档位：

      - :data:`CONF_TOO_SMALL`：目标不到 :data:`TRIAGE_MIN_BYTES`，一次请求几乎全是握手，速度数字没有参考意义；
      - :data:`CONF_LOW`：目标不到 :data:`SMALL_TARGET_BYTES`，或固定开销占比超过 :data:`OVERHEAD_SHARE_MAX`
        （文件够大但链路往返长），速度数字低于真实带宽，仅供参考；
      - :data:`CONF_OK`：其余情况，速度数字可信。

    Args:
        d: 已跑完单流采样的检测数据。

    Returns:
        二元组 ``(档位, 原因)``；原因是一句可以直接接在"吞吐目标 X KB，"后面的短语，可靠时为空串。
    """
    size = throughput_size(d)
    if size is None:
        return CONF_OK, ""
    share = overhead_share(d)
    overhead = f"握手占耗时 {share:.0%}" if share is not None else "握手占比很高"
    if size < TRIAGE_MIN_BYTES:
        return CONF_TOO_SMALL, overhead
    if size < SMALL_TARGET_BYTES:
        return CONF_LOW, f"偏小（{overhead}）"
    if share is not None and share > OVERHEAD_SHARE_MAX:
        return CONF_LOW, f"{overhead}（链路往返长）"
    return CONF_OK, ""


def _target_body_bytes(d: WebCheckResult) -> int:
    """
    吞吐测试目标的 body 线上字节数（各次单流采样的中位，向下取整）。

    Args:
        d: 已跑完单流采样的检测数据。

    Returns:
        字节数；没有采样数据时返回 0。
    """
    if not d.single_runs:
        return 0
    return int(statistics.median(r.body_wire for r in d.single_runs))


def _same_size_speeds(url: str, size: int, steady: HttpTiming | None, samples: int, timeout: float,
                      insecure: bool, user_agent: str = USER_AGENT) -> list[float]:
    """
    测"拿到 ``size`` 字节要多久"，返回各次采样的速度（字节/秒），用于与目标同口径的对照。

    稳态那次本来传的字节就不超过 ``size`` 时直接复用它的结果（只有一个样本），否则采样
    ``samples`` 次、每次最多下载前 ``size`` 字节就停（时间上限同 :data:`THROUGHPUT_MAX_SECONDS`：
    目标是大文件时，慢链路上的对照不至于为了拿同样多的字节拖上几分钟）。单次失败跳过，全部失败才抛错。

    Args:
        url: 对照目标。
        size: 要拿的字节数（取目标主包的 body 大小）。
        steady: 同一地址的稳态下载结果；没有传 None。
        samples: 采样次数（至少 1 次）。
        timeout: 单请求超时秒数。
        insecure: 跳过证书校验。
        user_agent: 发出的 User-Agent。

    Returns:
        各次成功采样的速度；复用稳态结果时只有一项。

    Raises:
        OSError / ssl.SSLError / RuntimeError: 全部采样都失败时抛最后一个异常（与 :func:`timed_get` 相同）。
    """
    if steady is not None and steady.body_wire <= size:
        return [steady.speed]
    speeds: list[float] = []
    last_exc: Exception | None = None
    for _ in range(max(1, samples)):
        try:
            got = timed_get(url, timeout=timeout, insecure=insecure, max_body=size,
                            max_seconds=THROUGHPUT_MAX_SECONDS, user_agent=user_agent)
            speeds.append(got.speed)
        except Exception as exc:
            last_exc = exc
    if not speeds:
        raise last_exc if last_exc is not None else OSError("没有可用的采样")
    return speeds


def _homepage_status_conclusion(status: int) -> str | None:
    """
    首页最终状态码不是 2xx 时的结论：拿到的不是正常页面，后面的计时与吞吐都不代表真实首页。

    反爬 / WAF 的验证页、服务端报错页、没跟完的重定向都走这里。只认状态码不看内容：
    验证页可大可小，按大小猜漏得太多（腾讯首页间歇回 567 + 7 KB 验证页，出现时对哪种 UA 都一样）。

    Args:
        status: 首页最终状态码；0 表示没有记录。

    Returns:
        结论文本；2xx 或没有记录时返回 None。
    """
    if status >= 500:
        return f"[异常] 首页返回 {status}，拿到的不是正常页面（报错页或反爬验证页），后面的数字不代表真实首页"
    if status >= 400:
        return f"[异常] 首页返回 {status}，拿到的不是正常页面（无权限或被反爬拦截），后面的数字不代表真实首页"
    if status >= 300:
        return f"[注意] 首页停在重定向（{status}），没跟到最终页面，后面的数字不代表真实首页"
    return None


def build_conclusions(d: WebCheckResult) -> tuple[list[str], list[str]]:
    """
    按测量数据生成（结论列表, 处置建议列表）。

    Args:
        d: 已汇总的检测数据。

    Returns:
        二元组 ``(conclusions, suggestions)``；结论每条以 ``[前提]`` / ``[异常]`` / ``[注意]`` / ``[建议]`` /
        ``[正常]`` / ``[提示]`` 开头。每条只写"判断 + 关键数字"：口径与方法放文档，不塞进结论。
    """
    con: list[str] = []
    sug: list[str] = []

    # 首页拿到的不是正常页面时先说清楚，它决定了后面所有数字可不可信。状态码非 2xx 最确凿；
    # 状态码正常、但页面小得反常又没引用任何 JS/CSS 的，多半是跳转壳页
    status_hint = _homepage_status_conclusion(d.status)
    html_bytes = d.assets.html_bytes
    if status_hint is not None:
        con.append(status_hint)
    elif 0 < html_bytes < STUB_HTML_BYTES and d.assets.total == 0:
        # [前提]：它决定后面的数字可不可信，展示时永远排在最前
        retake = "；可加 --browser-ua 复测" if d.user_agent == USER_AGENT else ""
        con.append(
            f"[前提] 首页只有 {fmt_bytes(html_bytes)} 且没有任何 JS/CSS，拿到的可能是壳页 / 验证页，数字仅供参考{retake}"
        )

    # 服务端：请求→响应头含一个网络往返，扣掉 RTT 才是服务端自己的处理时间
    if d.server_pure_med is not None:
        took = f"处理 {fmt_s(d.server_pure_med)}（已扣除网络往返）"
        if d.server_pure_med <= SERVER_FAST_S:
            con.append(f"[正常] 服务端快：{took}")
        elif d.server_pure_med <= SERVER_SLOW_S:
            con.append(f"[注意] 服务端偏慢：{took}，建议查服务端日志 / 负载")
        else:
            con.append(f"[异常] 服务端慢：{took}，优先查慢 SQL / 负载 / GC")

    # 吞吐三角定位：目标 / 国内对照 / 国际对照互比，判断卡点在出境链路还是目标服务器。
    # 必须用同尺寸对照：目标是几十~几百 KB 的主包，握手与等首字节占比高，拿它去比
    # 10 MB 级大文件的稳态速度，小目标的站会被误判成"链路受限"
    if d.assets.target and describe_target(d.assets.target, d.url) == "跨域资源":
        # 先划清界限：下面的"目标速度"其实是别家 CDN 的，不能算到本站服务器头上
        origin = urlparse(d.assets.target).netloc
        if d.assets.target_manual:
            con.append(f"[前提] 吞吐目标是手动指定的跨域资源（{origin}），速度不代表本站")
        else:
            con.append(f"[前提] 首页没有同源 JS/CSS，吞吐改测跨域资源（{origin}），速度不代表本站")
    if d.assets.target_manual:
        # 手动指定的地址打不开（404 之类）：测到的是错误页，得直说，免得拿错误页的速度当文件的速度
        bad = sorted({r.status for r in d.single_runs if not 200 <= r.status < 300})
        if bad:
            con.append(f"[异常] --target-file 指定的文件返回 {'/'.join(map(str, bad))}，测到的是错误页，吞吐数字无参考意义")
    size = throughput_size(d)
    tgt, intl, dom = d.single_speed_med, d.intl_speed_same, d.dom_speed_same
    if tgt and size is not None and size >= TRIAGE_MIN_BYTES:
        # 先判"目标明显慢于国际对照"：同样走国际路径、拿同样多字节，目标只有人家一半不到，
        # 瓶颈在目标自己的带宽/路径，不能因为国内对照快就说成"目标 ≈ 国际对照"
        if intl and tgt < intl * 0.5:
            con.append(f"[异常] 目标吞吐远低于国际对照（{fmt_bs(tgt)} vs {fmt_bs(intl)}）→ 多半是服务器带宽 / 路由问题")
            sug.append("核对服务器公网带宽与限速策略（云厂商带宽、防火墙 QoS）")
        elif intl and dom and tgt <= intl * 1.3 and dom >= tgt * 2:
            # 阈值放宽到 1.3 倍是为了容抖动，文案得照实说：差得明显就不写"≈"
            if tgt >= intl * 0.9:
                how = f"目标 {fmt_bs(tgt)} ≈ 国际对照 {fmt_bs(intl)}"
            else:
                how = f"目标 {fmt_bs(tgt)}，只有国际对照的 {tgt / intl:.0%}"
            con.append(f"[异常] 链路受限：{how}，远低于国内对照 {fmt_bs(dom)} → 卡点在出境 / 公网链路")
            sug.append("源站在海外：优先上 CDN（有备案用国内节点，否则选香港 / 新加坡），或评估专线 / SD-WAN")
        elif dom and tgt >= dom * 0.7:
            # "相当"只用于真的差不多；明显快于国内对照（通常是本站带宽比对照站充裕）就直说快。
            # 链路没问题时不给处置建议：该往哪查已经写在结论里，没毛病不啰嗦
            how = f"快于国内对照 {fmt_bs(dom)}" if tgt >= dom * 1.5 else f"与国内对照 {fmt_bs(dom)} 相当"
            con.append(f"[正常] 链路不慢：目标 {fmt_bs(tgt)}，{how}；打开慢更可能在页面体积 / 请求数")
        elif dom and intl and tgt > intl * 1.3:
            # 走到这里说明：比国际对照快，又明显慢于国内对照——两边都不像
            con.append(
                f"[注意] 目标 {fmt_bs(tgt)} 介于国内对照 {fmt_bs(dom)} 与国际对照 {fmt_bs(intl)} 之间，"
                "没有明显瓶颈；建议错峰复测"
            )
        elif dom and intl:
            # 走到这里说明：与国际对照同一量级，国内对照也没快多少——三条路径一起慢
            con.append(
                f"[注意] 目标 {fmt_bs(tgt)}、国内 {fmt_bs(dom)}、国际 {fmt_bs(intl)} 都偏慢，"
                "更像本地网络此刻整体慢；建议错峰复测"
            )
        elif dom:
            con.append(f"[注意] 目标 {fmt_bs(tgt)} 慢于国内对照 {fmt_bs(dom)}（国际对照没测成，无法三角定位）")
        elif intl:
            con.append(f"[注意] 目标 {fmt_bs(tgt)} 不比国际对照 {fmt_bs(intl)} 慢（国内对照没测成，无法三角定位）")
    # 吞吐数字可不可信，要正面说清楚：目标多大、为什么不准、多大才准。
    # 三角定位用的是同尺寸对比，照做；这里说的只是"速度数字别当带宽看"
    level, why = throughput_confidence(d)
    bigger = "；建议换个更大的文件" if d.assets.target_manual else ""
    if size is not None and level == CONF_TOO_SMALL:
        con.append(
            f"[提示] 吞吐目标只有 {fmt_bytes(size)}，{why}，速度无参考意义、已跳过吞吐对比"
            f"（{THROUGHPUT_RANGE_NOTE}）{bigger}"
        )
    elif size is not None and level == CONF_LOW:
        no_control = "" if (intl is not None or dom is not None) else "；要定位卡点请开启对照测速"
        con.append(f"[提示] 吞吐目标 {fmt_bytes(size)}，{why}，速度仅供参考（{THROUGHPUT_RANGE_NOTE}）{bigger}{no_control}")

    if len(d.conc) >= 2:
        low = min(d.conc, key=lambda c: c.streams)
        high = max(d.conc, key=lambda c: c.streams)
        if low.agg_speed and high.agg_speed and high.agg_speed < 0.7 * low.agg_speed:
            # 中位数上高档位明显更差。两档都测了多轮时再看每一轮：要轮轮如此才敢下"异常"——
            # 目标小的时候一条流偶然慢一下就能把某一轮拖低，只看一个数会误报（实测百度首页）
            trend = f"{low.streams}并发 {fmt_bs(low.agg_speed)} → {high.streams}并发 {fmt_bs(high.agg_speed)}"
            consistent = True
            if len(low.agg_speeds) > 1 and len(high.agg_speeds) > 1:
                consistent = all(s < 0.7 * min(low.agg_speeds) for s in high.agg_speeds)
            if consistent:
                con.append(f"[异常] 并发越多越慢（{trend}）→ 带宽是瓶颈（窄管道拥塞）")
            else:
                con.append(f"[注意] 高并发时偶尔变慢（{trend}），多数轮次正常，暂不能判定带宽瓶颈")

    if d.tls_max and d.tls_max > 1.0:
        con.append(f"[注意] TLS 握手最长 {fmt_s(d.tls_max)}，链路可能有丢包重传")

    ping = d.ping
    if ping is not None:
        if ping.error is not None:
            con.append(f"[提示] ping 没能发出（{ping.error}），往返时间改用 TCP 握手估算")
        elif ping.loss >= 1.0:
            con.append("[注意] ping 全无应答，多半是目标禁了 ICMP（不代表不通）")
        elif ping.loss > 0.05:
            con.append(f"[注意] ping 丢包 {ping.loss * 100:.0f}%")

    failed_ips = sorted({f.ip for r in d.home_runs for f in r.connect_failures})
    if failed_ips:
        con.append(
            f"[注意] 首选 IP 连不上、回退备用地址才通（{'、'.join(failed_ips)}；常见于 IPv6 解析得到却连不上），"
            "浏览器也会先在这里耗时"
        )

    if d.alpn == "h2":
        con.append("[正常] 已启用 HTTP/2")
    elif d.alpn:
        con.append("[建议] 未启用 HTTP/2（当前 HTTP/1.1），静态请求多时建议开启")
        sug.append("服务端 nginx 开启 http2 与 brotli 压缩")

    cdn_hits = [k for k in CDN_HINT_HEADERS if k in d.home_headers]
    geo = d.geo
    if cdn_hits:
        con.append(f"[正常] 检测到 CDN / 缓存层（{', '.join(cdn_hits)}）")
    elif geo is not None and geo.overseas:
        con.append(
            f"[建议] 没用 CDN 且源站在境外（{geo.country or '?'} / {geo.org or '?'}），"
            "静态资源直连源站会放大跨境延迟"
        )
        sug.append("静态资源上 CDN，并开启 http2、前端分包")

    est = d.assets.est_firstload_sec
    if est and est > 5:
        con.append(
            f"[注意] 首屏资源偏重：{d.assets.total} 个、线上约 {fmt_bytes(d.assets.est_wire)}，"
            f"按当前速度光下载就要约 {fmt_s(est)}"
        )

    con.append("[提示] 结果只是此刻的快照，建议早 / 中 / 晚各测一次对比")
    return con, sug
