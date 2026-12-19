"""
带分阶段计时的 HTTP 客户端（原始 socket 实现）。

把一次请求拆成 DNS → TCP → TLS → 等响应头 → 传 body 几段分别计时，并统计线上字节数
（压缩后的实际传输量），用来回答"打开慢到底慢在哪一段"。

只用 HTTP/1.1：h2 需要独立的帧解析，不在本模块范围；服务端是否支持 h2 由
:func:`baibao.net.web.probes.probe_h2` 单独握手探测。

为何不走 urllib / http.client：它们不暴露 DNS、TCP、TLS 各阶段耗时，也拿不到线上字节数。
代价是只实现 HTTP/1.1 的最小子集：GET/HEAD、跟随重定向、按 Content-Length / chunked /
连接关闭三种方式给 body 定界、gzip/deflate 解压。

HTTPS 的证书校验除系统自带的根证书外，还并入可选依赖 certifi 的根证书，见 :func:`create_ssl_context`。
"""

import gzip
import importlib
import socket
import ssl
import threading
import time
import zlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin, urlparse

from pykunlun.system import pip
from pykunlun.util import logutil, modutil

log = logutil.getLogger(__name__)

#: 发出的 User-Agent：如实标识工具身份，不伪装浏览器
USER_AGENT = "baibao-web_check/1.0"

#: 桌面版 Chrome 的 UA。有的站点对非浏览器 UA 只回一个跳转壳页或反爬验证页（百度就是），
#: 测到的不是真实首页；这种情况由使用者显式换上它复测，默认不用
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/159.0.0.0 Safari/537.36"
)

#: 响应头上限（字节），超过即停止读取
_MAX_HEADER_BYTES = 262144

#: 单次 recv 的缓冲大小
_RECV_SIZE = 65536

#: 重定向状态码
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

#: 约定不带 body 的状态码
_BODYLESS_STATUSES = frozenset({204, 304})

#: URL path / query 里原样保留的字符（RFC 3986 保留字符 + 已有的 %XX 转义）
_SAFE_PATH_CHARS = "/:@!$&'()*+,;=-._~%"
_SAFE_QUERY_CHARS = "/?:@!$&'()*+,;=-._~%"


@dataclass
class ConnectFailure:
    """
    一次 TCP 建连失败的记录。

    Attributes:
        ip: 没连上的地址（可能是 IPv6 字面量，自带冒号，所以不能拼进字符串里存）。
        error: 操作系统返回的报错。
    """

    ip: str
    error: str


@dataclass
class HttpTiming:
    """
    一次带分阶段计时的 HTTP 请求结果；各耗时字段单位为秒。

    Attributes:
        url: 起始 URL。
        url_final: 跟随重定向后的最终 URL。
        ip: 实际建连的 IP。
        status: 最终状态码。
        headers: 最终响应头（键统一小写，重复键以 ", " 拼接）。
        alpn: 协商到的应用层协议（``"http/1.1"``）；非 HTTPS 为空串。
        tls_version: TLS 版本（如 ``"TLSv1.3"``）；非 HTTPS 为空串。
        dns: 域名解析耗时。
        tcp: TCP 建连耗时；回退到备用地址才连上时，含之前失败尝试的耗时。
        tls: TLS 握手耗时；非 HTTPS 为 0。
        server_phase: 发出请求 → 收完响应头，等于一个网络往返 + 服务端处理。
        body_t: 收完响应头 → body 读完。
        hop_total: 末跳总耗时（dns + tcp + tls + server_phase + body_t）。
        total: 全程耗时（含重定向各跳）。
        hops: 实际发出的请求数（重定向次数 + 1）。
        wire_total: 线上字节（响应头 + body），全程累计。
        body_wire: 末跳 body 的线上字节数（压缩后）。
        decoded_bytes: 末跳 body 解压后的字节数。
        connect_failures: 连上之前失败的其他地址（:class:`ConnectFailure`），正常为空。
        truncated: body 是否只读了前一部分（触发了 ``max_body`` 字节或 ``max_seconds`` 秒的上限）。
        body_text: 仅 ``capture_body=True`` 时带上，解码后的 body 文本。
    """

    url: str
    url_final: str
    ip: str
    status: int
    headers: dict[str, str] = field(default_factory=dict[str, str])
    alpn: str = ""
    tls_version: str = ""
    dns: float = 0.0
    tcp: float = 0.0
    tls: float = 0.0
    server_phase: float = 0.0
    body_t: float = 0.0
    hop_total: float = 0.0
    total: float = 0.0
    hops: int = 1
    wire_total: int = 0
    body_wire: int = 0
    decoded_bytes: int = 0
    connect_failures: list[ConnectFailure] = field(default_factory=list[ConnectFailure])
    truncated: bool = False
    body_text: str | None = None

    @property
    def ttfb(self) -> float:
        """首字节时间：从开始解析到收完响应头（dns + tcp + tls + server_phase）。"""
        return self.dns + self.tcp + self.tls + self.server_phase

    @property
    def speed(self) -> float:
        """端到端吞吐（字节/秒）：全程线上字节 ÷ 全程耗时，含握手与等首字节。"""
        return self.wire_total / self.total if self.total > 0 else 0.0

    @property
    def transfer_speed(self) -> float:
        """传输段吞吐（字节/秒）：末跳 body 线上字节 ÷ body 传输耗时，不含握手与等首字节。"""
        return self.body_wire / self.body_t if self.body_t > 0 else 0.0


def _quote_url_part(value: str, safe: str) -> str:
    """
    给 URL 的 path / query 做百分号编码，只动空格、中文等非法字符。

    ``quote`` 默认会把已有的 ``%`` 也编成 ``%25``，这里先用占位符把 ``%`` 护住，
    编完再还原，保证已有的 ``%E4%BD%A0`` 之类转义原样保留。

    Args:
        value: 原始 path 或 query。
        safe: 原样保留的字符集。

    Returns:
        编码后的字符串。
    """
    return quote(value.replace("%", "\x00"), safe=safe).replace("%00", "%")


def _host_header(host: str, port: int, secure: bool) -> str:
    """
    拼 Host 请求头：默认端口省略，非默认端口带上，IPv6 字面量加方括号。

    虚拟主机 / 反向代理按 Host 路由，非默认端口漏掉会被部分服务端拒绝。

    Args:
        host: 主机名或 IP 字面量。
        port: 端口。
        secure: 是否 HTTPS（决定默认端口是 443 还是 80）。

    Returns:
        Host 头的值。
    """
    if port == (443 if secure else 80):
        return host
    if ":" in host and not host.startswith("["):
        return f"[{host}]:{port}"
    return f"{host}:{port}"


def _recv_headers(sock: socket.socket, pending: bytes = b"") -> tuple[bytes, bool, bytes]:
    """
    读响应头直到空行；返回 (头部字节, 是否完整, 头部之后已到达的首段 body)。

    Args:
        sock: 已建连的 socket。
        pending: 之前读响应头时多读出来、属于本段响应头的字节。

    Returns:
        三元组 ``(head, complete, rest)``：``complete`` 为 False 表示连接提前关闭或超出上限。
    """
    buf = bytearray(pending)
    while b"\r\n\r\n" not in buf and len(buf) < _MAX_HEADER_BYTES:
        chunk = sock.recv(_RECV_SIZE)
        if not chunk:
            break
        buf += chunk
    head, sep, rest = bytes(buf).partition(b"\r\n\r\n")
    return head, bool(sep), rest


def _parse_headers(head: bytes) -> tuple[int, dict[str, str]]:
    """
    解析状态码与响应头（键统一小写，重复键以 ", " 拼接）。

    Args:
        head: 不含结尾空行的响应头字节。

    Returns:
        二元组 ``(status, headers)``；状态行不合法时 ``status`` 为 0。
    """
    lines = head.decode("iso-8859-1", "replace").split("\r\n")
    parts = lines[0].split(" ", 2)
    status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().lower()
        value = value.strip()
        headers[key] = f"{headers[key]}, {value}" if key in headers else value
    return status, headers


def _content_length(headers: dict[str, str]) -> int | None:
    """取 Content-Length；缺失或不是合法数字返回 None（改按连接关闭定界）。"""
    value = headers.get("content-length")
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _dechunk(data: bytes) -> bytes:
    """
    最小化 chunked 解码：按块长度逐块取 body，忽略块扩展与 trailer。

    遇到长度不合法或数据不完整就停，返回已解出的部分（只影响统计，不影响结论）。

    Args:
        data: chunked 编码的 body 字节。

    Returns:
        解码后的 body。
    """
    out = bytearray()
    i = 0
    while True:
        j = data.find(b"\r\n", i)
        if j < 0:
            break
        try:
            size = int(data[i:j].split(b";")[0].strip() or b"0", 16)
        except ValueError:
            break
        if size == 0:
            break
        out += data[j + 2 : j + 2 + size]
        i = j + 2 + size + 2
    return bytes(out)


def _read_body(sock: socket.socket, status: int, headers: dict[str, str],
               method: str, rest: bytes, max_body: int | None = None,
               max_seconds: float | None = None) -> tuple[bytes, bytes, bool]:
    """
    读 body，返回 (解块后的 body, 线上原始字节, 是否读完整)。

    按 chunked / Content-Length / 连接关闭三种策略定界：chunked 优先于 Content-Length
    （RFC 9112），两者都没有就读到对端关闭。

    Args:
        sock: 已读完响应头的 socket。
        status: 状态码。
        headers: 响应头。
        method: 请求方法；HEAD 不读 body。
        rest: 读响应头时多读出来的首段 body。
        max_body: 最多读多少 body 字节就停（够数即返回，不等整个 body 传完）；None 不限。
        max_seconds: body 最多传多少秒就停；None 不限。两个上限先到为准。

    Returns:
        三元组 ``(body, wire, complete)``；``complete`` 为 False 表示触发了上限才停、body 没读完。
    """
    if method == "HEAD" or status in _BODYLESS_STATUSES or 100 <= status < 200:
        return b"", b"", True
    chunked = "chunked" in headers.get("transfer-encoding", "").lower()
    need = None if chunked else _content_length(headers)
    chunks = [rest]
    got = len(rest)
    deadline = None if max_seconds is None else time.perf_counter() + max_seconds
    limited = False
    while need is None or got < need:
        hit_bytes = max_body is not None and got >= max_body
        hit_time = deadline is not None and time.perf_counter() >= deadline
        if hit_bytes or hit_time:
            limited = True
            break
        chunk = sock.recv(_RECV_SIZE)
        if not chunk:
            break
        chunks.append(chunk)
        got += len(chunk)
    wire = b"".join(chunks)
    if need is not None:
        wire = wire[:need]
    if max_body is not None:
        wire = wire[:max_body]
    return (_dechunk(wire) if chunked else wire), wire, not limited


def _decode_body(body: bytes, content_encoding: str) -> bytes:
    """
    按 Content-Encoding 解压（gzip / deflate）；解不开就原样返回，只影响统计不影响结论。

    只读了前一部分的 body（触发上限提前停）解压会报"流不完整"，这时能解多少算多少。

    Args:
        body: 压缩的 body。
        content_encoding: 响应头 Content-Encoding 的值。

    Returns:
        解压后的 body。
    """
    enc = content_encoding.lower()
    try:
        if "gzip" in enc:
            return gzip.decompress(body)
        if "deflate" in enc:
            try:
                return zlib.decompress(body)
            except zlib.error:
                return zlib.decompress(body, -zlib.MAX_WBITS)
    except (OSError, EOFError, zlib.error):
        # 流式解压对不完整的输入不报错，有多少解多少：依次试 gzip / zlib 头 / 裸 deflate
        for wbits in (zlib.MAX_WBITS | 16, zlib.MAX_WBITS, -zlib.MAX_WBITS):
            try:
                return zlib.decompressobj(wbits).decompress(body)
            except zlib.error:
                continue
    return body


def _connect(infos: list[tuple[Any, ...]],
             timeout: float) -> tuple[socket.socket, str, float, list[ConnectFailure]]:
    """
    按解析顺序逐个地址尝试 TCP 建连，返回 (socket, 连上的 IP, 建连耗时, 失败明细)。

    多数主机只有一个地址；双栈主机可能首选 IPv6 而本机 IPv6 半通（有路由没出口），
    这时按序回退到下一个地址，而不是让整次请求失败。

    Args:
        infos: :func:`socket.getaddrinfo` 的结果。
        timeout: 单次建连超时秒数。

    Returns:
        四元组 ``(sock, ip, elapsed, failures)``。

    Raises:
        OSError: 所有地址都连不上（抛最后一个地址的原始异常）；没有可用地址抛 ``OSError``。
    """
    started = time.perf_counter()
    failures: list[ConnectFailure] = []
    seen: set[tuple[Any, ...]] = set()
    last_exc: OSError | None = None
    for info in infos:
        family, _, _, _, sockaddr = info
        if sockaddr in seen:
            continue
        seen.add(sockaddr)
        sock = socket.socket(family, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect(sockaddr)
        except OSError as exc:
            sock.close()
            failures.append(ConnectFailure(ip=str(sockaddr[0]), error=str(exc)))
            last_exc = exc
            continue
        return sock, str(sockaddr[0]), time.perf_counter() - started, failures
    if last_exc is None:
        raise OSError("域名没有解析出可用地址")
    raise last_exc


def resolve_host(host: str, port: int | None = None) -> tuple[list[str], float]:
    """
    解析主机名，返回 (去重后的地址列表, 耗时秒)。

    地址保持系统偏好顺序（首选地址即浏览器默认会连的那个），重复地址只留一个。

    Args:
        host: 主机名或 IP。
        port: 端口；只影响 :func:`socket.getaddrinfo` 返回的地址结构，不影响解析结果。

    Returns:
        二元组 ``(ips, elapsed)``。

    Raises:
        socket.gaierror: 域名解析失败。
    """
    t0 = time.perf_counter()
    infos: list[tuple[Any, ...]] = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    elapsed = time.perf_counter() - t0
    ips: list[str] = []
    for info in infos:
        ip = str(info[4][0])
        if ip not in ips:
            ips.append(ip)
    return ips, elapsed


def check_user_agent(user_agent: str) -> str:
    """
    校验 User-Agent：去掉首尾空白，为空或含控制字符时抛错。

    Args:
        user_agent: 使用者给的 User-Agent。

    Returns:
        去掉首尾空白后的 User-Agent。

    Raises:
        ValueError: 为空，或含控制字符（换行会把请求头截断，等于自己给自己注入请求头）。
    """
    ua = user_agent.strip()
    if not ua or any(ord(c) < 32 or ord(c) == 127 for c in ua):
        raise ValueError(f"User-Agent 不能为空、也不能含控制字符: {user_agent!r}")
    return ua


#: 自动安装 certifi 的超时秒数（每个镜像站各算一次，依次试 4 个镜像站）。这是个诊断网络的工具，
#: 不该卡在装包上：装不上就只用系统自带的根证书库，照常检测
CERTIFI_INSTALL_TIMEOUT_S = 30

#: 一个进程里最多自动装一次：装失败往往要等到超时，每建一次上下文都重试会把检测拖住
_certifi_install_tried = False

#: TLS 上下文缓存，键是 (是否跳过校验, ALPN 协议列表)
_SSL_CONTEXTS: dict[tuple[bool, tuple[str, ...]], ssl.SSLContext] = {}

#: 建上下文时上锁：首次调用可能要自动安装 certifi，不能让并发下载的几个线程同时装
_SSL_LOCK = threading.Lock()


def certifi_bundle(auto_install: bool = False) -> str | None:
    """
    certifi 的入口：这次检测能不能用它的根证书包，能用就给出文件路径。

    证书校验要并入 certifi 的根证书，都从这里拿，别各自去导入 certifi。
    用不上时不抛异常，只是返回 None，这时证书校验只靠系统自带的根证书库。

    Args:
        auto_install: certifi 没装时要不要自动装。默认不装，只回答"用不上"；传 True 才装，
            一个进程里只装一次，装失败后不再重试（装失败往往要等到超时）。
            装不上（没网、没权限）只写一条告警。

    Returns:
        certifi 的根证书包（PEM 文件）的路径；用不上为 None。
    """
    global _certifi_install_tried
    if not modutil.is_installed("certifi"):
        if not auto_install:
            return None
        if _certifi_install_tried:
            log.debug("certifi 之前自动安装没成功，不再重试")
            return None
        _certifi_install_tried = True
        log.info("certifi 未安装，自动安装（HTTPS 证书校验要用它的根证书）")
        ok, msg = pip.install("certifi", timeout=CERTIFI_INSTALL_TIMEOUT_S)
        if not ok:
            log.warning("certifi 自动安装失败，HTTPS 证书校验只用系统自带的根证书库，可手动执行 pip install certifi: %s", msg)
            return None
        log.info("certifi 已装好")
    # import_module 的返回类型是 ModuleType，成员按 Any 用（项目对动态导入的库统一这样收口）
    try:
        certifi: Any = importlib.import_module("certifi")
    except ImportError as exc:
        # 装着却导不了：多半是它自己坏了，重装一遍未必好，不值得为此联网
        log.warning("certifi 已安装但导入失败，HTTPS 证书校验只用系统自带的根证书库: %s", exc)
        return None
    return str(certifi.where())


def _build_ssl_context(insecure: bool, alpn: tuple[str, ...]) -> ssl.SSLContext:
    """建一个新的 TLS 上下文（不缓存）；参数含义见 :func:`create_ssl_context`。"""
    ctx = ssl.create_default_context()
    if not insecure:
        bundle = certifi_bundle(auto_install=True)
        if bundle is not None:
            try:
                # 读成字符串再加载，不直接给文件路径：按路径解析每张证书约 5 毫秒，读成字符串约 0.2 毫秒
                # （实测 Windows + OpenSSL 3.0、certifi 的 121 张根证书：0.8 秒对 0.02 秒），校验结果一样
                ctx.load_verify_locations(cadata=Path(bundle).read_text("ascii"))
            except (OSError, UnicodeDecodeError, ssl.SSLError) as exc:
                log.warning("certifi 的根证书包加载不了，HTTPS 证书校验只用系统自带的根证书库: %s", exc)
    try:
        ctx.set_alpn_protocols(list(alpn))
    except (ValueError, NotImplementedError):
        pass  # 平台的 OpenSSL 不支持 ALPN
    if insecure:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def create_ssl_context(insecure: bool = False, alpn: Sequence[str] = ("http/1.1",)) -> ssl.SSLContext:
    """
    建 TLS 上下文并缓存：系统自带的根证书，再并入 certifi 的根证书（见 :func:`certifi_bundle`）。

    为什么并入 certifi：Python 直接用系统根证书库，不像浏览器那样按需下载缺失的根。Windows 只预装
    少量根证书时，一部分外网站点在 Python 里校验失败、浏览器却正常，检测会误报"首页完全打不开"。

    建一次上下文要几十毫秒（读系统根证书库、并入 certifi 的根证书，首次还可能自动安装 certifi），所以按参数缓存、各线程共用。
    调用方不要改返回的上下文；计时之前先调它，别把建上下文的时间算进 TLS 握手。

    Args:
        insecure: 跳过证书校验（公司 TLS 解密网关场景）；这时不加载根证书。
        alpn: 握手时声明的协议列表。

    Returns:
        TLS 上下文。
    """
    key = (insecure, tuple(alpn))
    with _SSL_LOCK:
        ctx = _SSL_CONTEXTS.get(key)
        if ctx is None:
            ctx = _build_ssl_context(insecure, key[1])
            _SSL_CONTEXTS[key] = ctx
    return ctx


def _request_once(url: str, method: str, timeout: float, insecure: bool,
                  capture_body: bool = False, max_body: int | None = None,
                  user_agent: str = USER_AGENT, max_seconds: float | None = None) -> HttpTiming:
    """
    发一次请求（不跟随重定向），测量各阶段耗时。

    Args:
        url: 目标 URL，仅支持 http / https。
        method: 请求方法（GET / HEAD）。
        timeout: 单次 socket 操作的超时秒数。
        insecure: 是否跳过证书校验。
        capture_body: 是否把 body 解码成文本带在结果里。
        max_body: 最多读多少 body 字节就停；None 不限。
        user_agent: 发出的 User-Agent。
        max_seconds: body 最多传多少秒就停；None 不限。

    Returns:
        本次请求的 :class:`HttpTiming`（``url`` 与 ``url_final`` 相同，``total`` 等于 ``hop_total``）。

    Raises:
        ValueError: 协议不是 http / https，或 URL 缺主机名。
        OSError: 解析失败、连不上、超时（含 :class:`TimeoutError`）。
        ssl.SSLError: TLS 层错误（证书校验失败等）。
        RuntimeError: 响应头不完整。
    """
    p = urlparse(url)
    scheme = p.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"仅支持 http / https 地址: {url}")
    host = p.hostname
    if not host:
        raise ValueError(f"URL 缺少主机名: {url}")
    secure = scheme == "https"
    port = p.port or (443 if secure else 80)
    # TLS 上下文在计时开始之前备好：建上下文、读根证书要几十毫秒（首次还要自动安装 certifi），
    # 算进去会把 TLS 握手耗时测高。只协商 http/1.1；h2 支持另由 probe_h2 探测
    ctx: ssl.SSLContext | None = create_ssl_context(insecure) if secure else None
    started = time.perf_counter()

    t0 = time.perf_counter()
    infos: list[tuple[Any, ...]] = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    t_dns = time.perf_counter() - t0
    sock, ip, t_tcp, failures = _connect(infos, timeout)
    # conn 是实际收发的连接。HTTPS 下换成 TLS 包装后的 socket：wrap_socket 会接管原 socket 的 fd，
    # 原 socket 从此不能再收发；关 conn 即可关掉整条连接
    conn: socket.socket = sock
    try:
        t_tls = 0.0
        alpn = ""
        tls_version = ""
        if ctx is not None:
            t0 = time.perf_counter()
            conn = ctx.wrap_socket(sock, server_hostname=host)
            t_tls = time.perf_counter() - t0
            alpn = conn.selected_alpn_protocol() or "http/1.1"
            tls_version = conn.version() or ""

        path = _quote_url_part(p.path or "/", _SAFE_PATH_CHARS)
        if p.query:
            path = f"{path}?{_quote_url_part(p.query, _SAFE_QUERY_CHARS)}"
        request = (
            f"{method} {path} HTTP/1.1\r\n"
            f"Host: {_host_header(host, port, secure)}\r\n"
            f"User-Agent: {user_agent}\r\n"
            "Accept: */*\r\n"
            "Accept-Encoding: gzip, deflate\r\n"
            "Connection: close\r\n\r\n"
        ).encode()
        t0 = time.perf_counter()
        conn.sendall(request)
        head, complete, rest = _recv_headers(conn)
        status, headers = _parse_headers(head)
        # 1xx（100 Continue / 103 Early Hints）只是中间响应，真正的响应头跟在后面
        while 100 <= status < 200 and complete:
            head, complete, rest = _recv_headers(conn, rest)
            status, headers = _parse_headers(head)
        if not complete:
            raise RuntimeError("响应头不完整（连接提前关闭）")
        t_headers = time.perf_counter()
        body, wire, complete = _read_body(conn, status, headers, method, rest, max_body, max_seconds)
        t_end = time.perf_counter()
    finally:
        conn.close()

    decoded = _decode_body(body, headers.get("content-encoding", ""))
    hop_total = t_end - started
    return HttpTiming(
        url=url,
        url_final=url,
        ip=ip,
        status=status,
        headers=headers,
        alpn=alpn,
        tls_version=tls_version,
        dns=t_dns,
        tcp=t_tcp,
        tls=t_tls,
        server_phase=t_headers - t0,
        body_t=t_end - t_headers,
        hop_total=hop_total,
        total=hop_total,
        wire_total=len(head) + 4 + len(wire),
        body_wire=len(wire),
        decoded_bytes=len(decoded),
        connect_failures=failures,
        truncated=not complete,
        body_text=decoded.decode("utf-8", "replace") if capture_body else None,
    )


def timed_get(url: str, *, timeout: float = 15.0, insecure: bool = False, method: str = "GET",
              max_hops: int = 4, capture_body: bool = False, max_body: int | None = None,
              user_agent: str = USER_AGENT, max_seconds: float | None = None) -> HttpTiming:
    """
    带分阶段计时的 HTTP 请求（DNS → TCP → TLS → 响应头 → body），自动跟随重定向。

    Args:
        url: 目标 URL，仅支持 http / https。
        timeout: 单次 socket 操作的超时秒数。
        insecure: 跳过 HTTPS 证书校验（公司 TLS 解密网关之类场景）。
        method: 请求方法，GET 或 HEAD。
        max_hops: 最多跟随几跳重定向（含首个请求）；用尽时返回最后一个重定向响应本身。
        capture_body: 是否把末跳 body 解码成文本带在结果里（``body_text``）。
        max_body: 末跳 body 最多读多少字节就停（``truncated`` 标记是否没读完）；用来测"拿到同样多的
            字节要多久"，不必把大文件整个下完。
        user_agent: 发出的 User-Agent（各跳重定向都用同一个）；默认 :data:`USER_AGENT`。
        max_seconds: 末跳 body 最多传多少秒就停（``truncated`` 标记是否没读完）；与 ``max_body``
            先到为准。测大文件的吞吐时用它封顶耗时，读到的就是稳定传输段的速度。

    Returns:
        本次请求的 :class:`HttpTiming`；``total`` 是含重定向的全程耗时，``hop_total`` 只是末跳。

    Raises:
        ValueError: 协议不是 http / https，URL 缺主机名，``max_hops`` 小于 1，或 ``user_agent`` 不合法。
    OSError: 解析失败、连不上、超时。
    ssl.SSLError: TLS 层错误（证书校验失败等）。
    RuntimeError: 响应头不完整。
    """
    if max_hops < 1:
        raise ValueError(f"max_hops 必须 ≥ 1: {max_hops}")
    ua = check_user_agent(user_agent)
    started = time.perf_counter()
    current = url
    method = method.upper()
    hops = 1
    result = _request_once(current, method, timeout, insecure, capture_body, max_body, ua, max_seconds)
    wire_total = result.wire_total
    while hops < max_hops:
        location = result.headers.get("location")
        if result.status not in _REDIRECT_STATUSES or not location:
            break
        current = urljoin(current, location)
        hops += 1
        result = _request_once(current, method, timeout, insecure, capture_body, max_body, ua, max_seconds)
        wire_total += result.wire_total
    result.url = url
    result.url_final = current
    result.hops = hops
    result.wire_total = wire_total
    result.total = time.perf_counter() - started
    return result
