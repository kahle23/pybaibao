"""
OCR HTTP 服务模块。

把 :mod:`baibao.ai.ocr` 的多种引擎（RapidOCR / EasyOCR / PaddleOCR 2.x/3.x）包装为常驻内存
的 HTTP 服务：模型在启动时按 ``--engines`` 预加载一次，后续请求直接复用内存中的
实例，避免每次 OCR 都重新加载模型（首次加载动辄数秒到数十秒）。

设计要点：
    - 一个统一的 ``POST /ocr`` 接口，请求时通过 ``engine`` 参数选择已加载的引擎，
      从而「一个接口走多个实现」；
    - 启动时通过 ``--engines`` 控制加载哪些引擎，未加载的引擎一律拒绝服务，
      从而尊重「哪些模型加载、哪些不加载」的显式配置；
    - 每个引擎实例配一把独立的锁串行化推理调用，规避底层库
      （EasyOCR / PaddleOCR）并发访问同一模型实例时的内部状态竞争；
    - HTTP 层用 bottle（轻量、单文件），配合标准库 ``wsgiref`` + ``ThreadingMixIn``
      提供多线程——不同引擎的请求可真正并行，同引擎请求串行排队。

接口一览：
    GET  /          服务状态与已加载引擎
    GET  /engines   已加载引擎列表
    POST /ocr       执行 OCR 识别（multipart 文件上传 或 JSON base64 / 本地路径）

注意：
    本模块不在顶部导入 bottle，仅在 :func:`build_app` 内按需导入（类型注解走
    ``TYPE_CHECKING``，运行时零成本）。调用方（含 CLI 命令）可直接 import 本模块，
    不会连带加载 bottle。
"""

import base64
import dataclasses
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from pykunlun.ai.ocr import OcrCfg, OcrEngine
from pykunlun.util import logutil

from . import (
    DEFAULT_ENGINE,
    build_ocr_engine,
    result_to_dict,
)
from . import (
    ENGINE_TYPES as _ALL_ENGINE_TYPES,
)
from .server_ocr import DEFAULT_HOST, DEFAULT_PORT

if TYPE_CHECKING:
    import bottle
    import numpy as np

log = logutil.getLogger(__name__)


# region ======== 常量 ========
# 本服务可预加载的引擎 = 全部引擎去掉 server（服务再转发给另一个服务没有意义）。
# 与 /ocr 的 engine 参数、CLI --engines 的合法取值一致；新增引擎只改包里的 _ENGINE_CLASSES。
ENGINE_TYPES: tuple[str, ...] = tuple(t for t in _ALL_ENGINE_TYPES if t != 'server')

# 监听地址默认值 DEFAULT_HOST / DEFAULT_PORT 定义在 server_ocr.py（加载顺序在前），此处导入后照旧可用
DEFAULT_ENGINES = DEFAULT_ENGINE
DEFAULT_MAX_IMAGE_MB = 16
# endregion


# region ======== 已加载引擎注册表 ========
@dataclass
class _LoadedEngine:
    """一个已加载的引擎实例及其专属推理锁。"""

    engine: OcrEngine
    lock: threading.Lock


class OcrEngineRegistry:
    """
    已加载 OCR 引擎的注册表（线程安全）。

    服务启动时按 ``--engines`` 预实例化各引擎的 :class:`OcrEngine` 并驻留内存。
    请求时按引擎类型取已加载实例；未加载的引擎会明确报错，从而尊重启动时的加载配置。
    每个引擎自带一把推理锁，调用方在调用 ``recognize*`` 前后加锁，串行化对同一
    模型实例的并发请求（不同引擎之间互不阻塞）。
    """

    def __init__(self) -> None:
        self._entries: dict[str, _LoadedEngine] = {}
        self._default: str | None = None
        self._lock = threading.Lock()

    def register(self, engine_type: str, engine: OcrEngine) -> None:
        """注册一个已实例化的引擎。"""
        with self._lock:
            self._entries[engine_type] = _LoadedEngine(
                engine=engine, lock=threading.Lock()
            )
            log.debug("已注册引擎: %s", engine_type)

    def set_default(self, engine_type: str) -> None:
        """设置默认引擎类型（请求未指定 engine_type 时使用）。"""
        with self._lock:
            if engine_type not in self._entries:
                raise ValueError(f"无法设置默认引擎：'{engine_type}' 未加载")
            self._default = engine_type

    def resolve(self, engine_type: str | None) -> tuple[str, _LoadedEngine]:
        """
        解析出实际使用的引擎类型及其已加载实例。

        Args:
            engine_type: 请求指定的引擎类型；为 ``None`` 时使用默认引擎。

        Returns:
            ``(engine_type, _LoadedEngine)`` 二元组。

        Raises:
            ValueError: 未加载任何引擎，或请求的引擎未在启动时加载。
        """
        with self._lock:
            name = engine_type or self._default
            if name is None:
                raise ValueError("尚未加载任何 OCR 引擎")
            loaded = self._entries.get(name)
            if loaded is None:
                available = list(self._entries)
                raise ValueError(f"引擎 '{name}' 未加载（可用: {available}）")
            return name, loaded

    def names(self) -> list[str]:
        """返回已加载引擎名列表（按注册顺序）。"""
        with self._lock:
            return list(self._entries)

    @property
    def default_name(self) -> str | None:
        """默认引擎名；未加载任何引擎时为 ``None``。"""
        with self._lock:
            return self._default


def preload_engines(
    engine_types: list[str],
    options: OcrCfg,
    default: str | None = None,
) -> OcrEngineRegistry:
    """
    按 ``engine_types`` 顺序预实例化各引擎并注册到新注册表。

    模型加载是耗时操作（EasyOCR 首次需下载约 1GB 模型；PaddleOCR 也需加载多个
    子模型），放在服务启动阶段一次性完成，后续请求零加载成本。

    Args:
        engine_types: 引擎类型列表，按顺序加载。每个引擎用 ``options`` 的一份副本构造
            （引擎间的参数差异由 :func:`build_ocr_engine` 内部映射）。基类构造时会改写
            ``cfg.engine_type``，几个引擎共用同一个实例的话，第二个起就会校验失败。
        options: 引擎无关的统一选项（lang/gpu/cpu_threads/use_angle_cls）。
        default: 默认引擎类型；为 ``None`` 时取 ``engine_types[0]``。

    Returns:
        已填入引擎实例的 :class:`OcrEngineRegistry`。

    Raises:
        ValueError: 未知引擎类型（透传自 :func:`build_ocr_engine`）。
        ImportError: 引擎依赖安装失败（透传自各引擎构造函数）。
    """
    registry = OcrEngineRegistry()
    for engine_type in engine_types:
        log.info(
            "正在加载 OCR 引擎: %s (lang=%s, gpu=%s, use_angle_cls=%s)",
            engine_type, options.lang, options.gpu, options.use_angle_cls,
        )
        engine = build_ocr_engine(engine_type, dataclasses.replace(options))
        registry.register(engine_type, engine)
        log.info("✓ 引擎就绪: %s", engine_type)

    default_name = default or (engine_types[0] if engine_types else None)
    if default_name:
        registry.set_default(default_name)
    return registry
# endregion


# region ======== 图片解码 / 工具 ========
def _decode_image_bytes(raw: bytes) -> 'np.ndarray[Any, np.dtype[Any]]':
    """把原始图片字节解码为 OpenCV 图像数组（BGR）。"""
    import cv2
    import numpy as np

    # numpy 2.x 自带 stub 的 frombuffer 首个重载把 buffer 参数标为 Unknown
    # （上游 stub 缺陷，本侧改不了），行级豁免
    arr = np.frombuffer(raw, dtype=np.uint8)  # pyright: ignore[reportUnknownMemberType]
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(
            "无法解码图片，请检查文件格式（支持 png/jpg/jpeg/bmp/webp 等）"
        )
    return img


def _check_size(raw: bytes, limit: int) -> None:
    """校验字节数据是否超过上限，超限抛 ValueError。"""
    if len(raw) > limit:
        mb = limit / (1024 * 1024)
        raise ValueError(f"图片过大: {len(raw)} 字节，超过上限约 {mb:.1f} MB")


def _decode_upload(raw: bytes, max_image_bytes: int) -> 'np.ndarray[Any, np.dtype[Any]]':
    """校验上传的图片字节没超限，再解码成 OpenCV 图像数组。"""
    _check_size(raw, max_image_bytes)
    return _decode_image_bytes(raw)


def _parse_bool(val: object, default: bool = False) -> bool:
    """宽松解析布尔值，兼容 bool/int/str（如 'true'、'1'、'yes'）。"""
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    return str(val).strip().lower() in ('1', 'true', 'yes', 'on')


def _engine_name(val: object) -> str | None:
    """请求里的 engine 字段：缺省或空串表示用服务端默认引擎，其余一律转成字符串。"""
    text = str(val or '').strip()
    return text or None
# endregion


# region ======== /ocr 请求解析 ========
class _HttpError(Exception):
    """处理 /ocr 的途中可以直接变成 HTTP 响应的错误：带状态码和给客户端看的提示。"""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _parse_ocr_request(
    request: Any, max_image_bytes: int
) -> "tuple[str | None, bool, str | np.ndarray[Any, np.dtype[Any]]]":
    """
    从 /ocr 请求里取出 ``(engine, details, image)``。

    ``engine`` 为 ``None`` 表示用服务端默认引擎；``image`` 是图片路径，或已解码的 BGR 数组
    （base64 / multipart 上传的字节在这里解码，超限也在这里拒绝）。请求有问题时抛
    :class:`_HttpError`。``request`` 是 bottle 的请求对象（无类型标注，按 ``Any`` 用）。
    """
    ctype = (request.content_type or '').lower()
    try:
        if ctype.startswith('application/json'):
            # bottle 的 json/forms/files 成员是 DictProperty 描述符（无类型标注），
            # 运行时分别是 dict / FormsDict，cast 到真实类型取值
            payload = cast("dict[str, Any]", request.json) or {}
            engine = _engine_name(payload.get('engine'))
            details = _parse_bool(payload.get('details'))
            image_path = payload.get('image_path')
            b64 = payload.get('image_base64')
            if image_path:
                return engine, details, str(image_path)
            if b64:
                return engine, details, _decode_upload(base64.b64decode(b64), max_image_bytes)
            raise _HttpError(400, "JSON 请求需提供 'image_base64' 或 'image_path'")

        # multipart/form-data 或 application/x-www-form-urlencoded
        # FormsDict 按 str→str 字典取值；FileUpload 仅用 .file 句柄，走 Any
        forms = cast("dict[str, str]", request.forms)
        engine = _engine_name(forms.get('engine'))
        details = _parse_bool(forms.get('details'))
        upload = cast("dict[str, Any]", request.files).get('image')
        path = forms.get('image_path')
        if upload is not None and upload.file is not None:
            return engine, details, _decode_upload(upload.file.read(), max_image_bytes)
        if path:
            return engine, details, str(path)
        raise _HttpError(400, "请通过 multipart 上传 'image' 文件，或提供 'image_path'")
    except _HttpError:
        raise
    except ValueError as e:
        raise _HttpError(400, str(e)) from e
    except Exception as e:
        log.exception("解析 /ocr 请求失败")
        raise _HttpError(400, f"解析请求失败: {e}") from e
# endregion


# region ======== HTTP 应用（bottle） ========
def build_app(registry: OcrEngineRegistry, max_image_bytes: int) -> 'bottle.Bottle':
    """
    构造 OCR HTTP 应用（:class:`bottle.Bottle`，本身是合法的 WSGI callable）。

    Args:
        registry: 已加载引擎的注册表。
        max_image_bytes: 单次请求图片字节上限，超限返回 413 / 400。
    """
    import bottle

    # bottle 无类型标注（项目不做 stubs）：在边界把 Unknown 收口为显式 Any——
    # reportUnknown* 只报 Unknown、不报显式 Any；结构化取值处仍按真实类型 cast。
    request: Any = bottle.request
    response: Any = bottle.response
    app: Any = bottle.Bottle()

    # bottle 默认 MEMFILE_MAX 仅 100KB，而 JSON(base64) 请求体动辄数 MB；
    # 不调高的话 bottle 在 .request.json 内部就会抛 413，根本到不了下面的
    # _check_size 精确校验。base64 膨胀约 4/3，加 JSON 外壳按 2 倍留余量。
    # （bottle 未标注 MEMFILE_MAX 可写，运行时它就是普通类属性，赋值合法）
    bottle.BaseRequest.MEMFILE_MAX = max_image_bytes * 2  # pyright: ignore[reportAttributeAccessIssue]

    # 每个请求进入/结束各打一条日志（方法、路径、客户端、状态、耗时），
    # 覆盖全部路由与全部返回路径（成功 / 400 / 413 / 500 / 异常）。
    def _on_request_start() -> None:
        request.environ['baibao.ocr.t0'] = time.perf_counter()
        log.info(
            "[http] --> %s %s client=%s ctype=%s len=%s",
            request.method,
            request.path,
            request.remote_addr,
            request.content_type or '',
            request.content_length or 0,
        )

    def _on_request_end() -> None:
        t0 = request.environ.get('baibao.ocr.t0')
        ms = (time.perf_counter() - t0) * 1000 if t0 is not None else -1
        log.info(
            "[http] <-- %s %s status=%s 耗时=%.1fms",
            request.method,
            request.path,
            response.status,
            ms,
        )

    app.add_hook('before_request', _on_request_start)
    app.add_hook('after_request', _on_request_end)

    def _err(status: int, message: str) -> dict[str, Any]:
        response.status = status
        response.content_type = 'application/json; charset=utf-8'
        return {'success': False, 'error': message}

    def _handle(action: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """执行 /ocr 的处理，把可能抛出的错误统一转成带状态码的 JSON 响应。"""
        try:
            return action()
        except _HttpError as e:
            return _err(e.status, e.message)
        except FileNotFoundError as e:
            return _err(404, str(e))
        except ValueError as e:
            return _err(400, str(e))
        except Exception as e:
            log.exception("OCR 识别失败")
            return _err(500, f"OCR 识别失败: {e}")

    # bottle 无类型标注，request / app 都按 Any 用，下面几处路由注册无需再逐行豁免
    @app.get('/')
    def index() -> dict[str, Any]:
        return {
            'service': 'baibao-ocr',
            'engines': registry.names(),
            'default': registry.default_name,
        }

    @app.get('/engines')
    def engines() -> dict[str, Any]:
        return {
            'engines': registry.names(),
            'default': registry.default_name,
        }

    @app.post('/ocr')
    def ocr() -> Any:
        def recognize() -> dict[str, Any]:
            # 请求体总量预检：只是「明显超限就早拒绝」的优化（content-length 可得时），
            # 精确校验由 _parse_ocr_request 按解码后的字节数完成。
            cl = request.content_length or 0
            if cl > max_image_bytes * 2:
                mb = max_image_bytes / (1024 * 1024)
                raise _HttpError(413, f"请求体过大（{cl} 字节），超过上限约 {mb:.1f} MB")

            engine, details, image_input = _parse_ocr_request(request, max_image_bytes)

            # 解析引擎，再加引擎锁串行化同引擎并发
            engine_type, loaded = registry.resolve(engine)
            with loaded.lock:
                if details:
                    results = loaded.engine.recognize_with_details(image_input)
                    return {
                        'success': True,
                        'engine': engine_type,
                        'text': '\n'.join(r.text for r in results),
                        'details': [result_to_dict(r) for r in results],
                    }
                return {
                    'success': True,
                    'engine': engine_type,
                    'text': loaded.engine.recognize(image_input),
                }

        return _handle(recognize)

    # 统一 JSON 错误输出，便于客户端解析
    def _json_error(get_message: Callable[[Any], str]) -> Callable[[Any], str]:
        def handler(error: Any) -> str:
            response.content_type = 'application/json; charset=utf-8'
            return json.dumps({'success': False, 'error': get_message(error)}, ensure_ascii=False)

        return handler

    app.error(404)(_json_error(lambda _: f"路由不存在: {request.path}"))
    app.error(405)(_json_error(lambda _: '请求方法不允许'))
    app.error(500)(_json_error(lambda error: str(error.exception) if error.exception else '内部错误'))

    return app
# endregion


# region ======== 多线程 WSGI 服务器 ========
def run_server(
    registry: OcrEngineRegistry,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    max_image_mb: int = DEFAULT_MAX_IMAGE_MB,
) -> None:
    """
    启动多线程 WSGI 服务并阻塞，直到收到 Ctrl+C。

    使用标准库 ``wsgiref`` + ``socketserver.ThreadingMixIn`` 提供多线程，无需额外
    依赖；不同引擎的请求可并行处理，同引擎请求由注册表的锁串行化。

    Args:
        registry: 已加载引擎的注册表。
        host: 监听地址。绑定到 ``0.0.0.0`` 时需注意：``image_path`` 选项允许读取
            服务所在机器上的本地文件，对外暴露会带来任意文件读取风险。
        port: 监听端口；传 ``0`` 由操作系统分配空闲端口（实际端口会写入日志）。
        max_image_mb: 单次请求图片大小上限（MB）。
    """
    from socketserver import ThreadingMixIn
    from wsgiref.simple_server import (
        WSGIRequestHandler,
        WSGIServer,
        make_server,
    )

    class _ThreadingServer(ThreadingMixIn, WSGIServer):
        # 守护线程：主进程退出时立即回收工作线程，避免卡在长连接上
        daemon_threads = True

    class _QuietHandler(WSGIRequestHandler):
        # 屏蔽反向 DNS 解析，加速请求处理
        def address_string(self) -> str:
            return self.client_address[0]

        # 关闭默认 access log（每行请求日志），关键事件由 baibao 日志接管
        def log_message(self, format: str, *args: Any) -> None:
            pass

    max_image_bytes = max_image_mb * 1024 * 1024
    app = build_app(registry, max_image_bytes=max_image_bytes)

    httpd = make_server(host, port, app, _ThreadingServer, _QuietHandler)
    actual_port = httpd.server_port

    log.info("=" * 60)
    log.info("BaiBao OCR HTTP 服务已启动")
    log.info("监听: http://%s:%d", host, actual_port)
    log.info(
        "已加载引擎: %s（默认: %s）",
        registry.names(), registry.default_name,
    )
    log.info("接口:")
    log.info("  GET  /          服务状态与已加载引擎")
    log.info("  GET  /engines   已加载引擎")
    log.info(
        "  POST /ocr       OCR 识别"
        "（multipart 上传 image / JSON image_base64 / JSON image_path）"
    )
    log.info("按 Ctrl+C 停止服务")
    log.info("=" * 60)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log.info("收到中断信号，正在关闭...")
    finally:
        httpd.server_close()
# endregion


# DEFAULT_HOST / DEFAULT_PORT 是从 server_ocr 导入再导出的，列进来才算本模块的公开名字
# （mypy --strict 不认隐式再导出）。
__all__ = [
    'DEFAULT_ENGINES',
    'DEFAULT_HOST',
    'DEFAULT_MAX_IMAGE_MB',
    'DEFAULT_PORT',
    'ENGINE_TYPES',
    'OcrEngineRegistry',
    'build_app',
    'preload_engines',
    'run_server',
]
