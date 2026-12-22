"""
OCR 模块，提供多种 OCR 策略实现。

采用策略模式（结合模板方法）设计：基类 :class:`OcrEngine`（来自 :mod:`pykunlun.ai.ocr`）
统一负责图片加载、文本清洗与结果绘制，子类只需实现核心识别方法，专注于引擎适配。
支持 RapidOCR（轻量默认）、EasyOCR、PaddleOCR 2.x/3.x、以及转发给
``baibao ocr_server`` 的 server 引擎。

引擎无关配置 :class:`OcrCfg` 与抽象基类 :class:`OcrEngine` / 管理器 :class:`OcrManager`
收敛在 :mod:`pykunlun.ai.ocr`；本包提供 EasyOCR / PaddleOCR / ServerOcr 的具体实现
（EasyOCR / PaddleOCR 带重依赖，ServerOcr 仅依赖 Python 标准库）。轻量默认实现
:class:`RapidOcr`（rapidocr + onnxruntime，模型内置、恒 CPU、中英文）同样来自
:mod:`pykunlun.ai.ocr`。

两种使用风格：

1. 直接构造（推荐用于新代码）::

     from baibao.ai.ocr import EasyOcr, build_ocr_engine
     from pykunlun.ai.ocr import OcrCfg

     ocr = EasyOcr(OcrCfg())
     text = ocr.recognize("image.png")

     # 或用引擎类型工厂（引擎间参数差异由工厂内部映射）
     ocr = build_ocr_engine("paddle", OcrCfg(lang='en'))

2. 模块级具名实例（兼容旧 API，背后由一个 :class:`OcrManager` 单例托管）::

     from baibao.ai.ocr import set_ocr_engine, recognize

     set_ocr_engine("my", PaddleOcr(OcrCfg()))
     recognize("image.png", ocr_name="my")
"""

from typing import TYPE_CHECKING, Any

from pykunlun.ai.ocr import OcrCfg, OcrEngine, OcrManager, OcrResult, RapidOcr

from .easy_ocr import EasyOcr, langs_from_code
from .paddle_ocr import PaddleOcr, PaddleOcrV2, PaddleOcrV3, get_paddleocr_version
from .server_ocr import ServerOcr

if TYPE_CHECKING:
    import numpy as np

# region ======== 引擎类型 → 实现类 工厂 ========
# 引擎类型与实现类的映射。引擎间的参数差异（语言码、gpu/device、cpu_threads、角度分类）
# 由各实现类在构造时按 cfg 自行解释，工厂只负责按类型取类并构造。
_ENGINE_CLASSES: dict[str, type[OcrEngine]] = {
    'rapid': RapidOcr,
    'easy': EasyOcr,
    'paddle': PaddleOcr,
    'paddle2': PaddleOcrV2,
    'paddle3': PaddleOcrV3,
    'server': ServerOcr,
}

#: 支持的全部引擎类型。CLI 的 ``--engine``、ocr_server 可加载的引擎、/ocr 的 ``engine`` 参数
#: 都从这里取，新增引擎只改上面那张表。
ENGINE_TYPES: tuple[str, ...] = tuple(_ENGINE_CLASSES)

#: 默认引擎。命令行、ocr_server、模块级默认实例都用它：模型约 30MB、装得快，中文够用。
DEFAULT_ENGINE = 'rapid'


def build_ocr_engine(
    engine_type: str,
    cfg: OcrCfg,
    *,
    server_url: str | None = None,
    server_engine: str | None = None,
    server_timeout: float | None = None,
) -> OcrEngine:
    """
    按引擎类型 + 统一配置构造 :class:`OcrEngine` 实例。

    引擎间参数差异（语言码、gpu/device、cpu_threads、角度分类）由各实现类在构造时
    按 ``cfg`` 自行解释，调用方（CLI / 技能 / 业务代码）只需提供引擎无关的 :class:`OcrCfg`，
    无需关心 EasyOCR / PaddleOCR 2.x / 3.x 各自的构造参数。

    ``server`` 引擎的专属连接参数（地址 / 要求服务端使用的引擎 / 超时）不放入通用
    :class:`OcrCfg`，而由本函数的关键字参数透传给 :class:`ServerOcr`；非 server 引擎忽略之。

    Args:
        engine_type: 引擎类型，取值见 :data:`ENGINE_TYPES`。
            ``rapid`` 为轻量本地默认（rapidocr + onnxruntime，模型内置、恒 CPU、中英文）；
            ``paddle`` 为自动分发器，按已装 paddleocr 版本选 V2/V3；
            ``server`` 不加载本地模型，而是转发给运行中的 ``baibao ocr_server``。
        cfg: 引擎无关配置（``engine_type`` 字段无需设置，由所构造的实现类推导）。
        server_url: 仅 ``server`` 引擎生效：``ocr_server`` 根地址（缺省走环境变量 / 默认）。
        server_engine: 仅 ``server`` 引擎生效：要求服务端使用的引擎名（缺省用服务端默认）。
        server_timeout: 仅 ``server`` 引擎生效：HTTP 请求超时秒数（缺省用默认）。

    Raises:
        ValueError: 未知引擎类型。
    """
    cls = _ENGINE_CLASSES.get(engine_type)
    if cls is None:
        raise ValueError(
            f"未知 OCR 引擎: {engine_type}（可选: {', '.join(_ENGINE_CLASSES)}）"
        )
    if cls is ServerOcr:
        return ServerOcr(
            cfg,
            server_url=server_url,
            server_engine=server_engine,
            timeout=server_timeout,
        )
    return cls(cfg)


def result_to_dict(r: OcrResult) -> dict[str, Any]:
    """
    把一条识别结果转成可直接 JSON 序列化的字典（CLI 的 ``--details`` 与 ocr_server 共用这一个形状）。

    坐标统一转成原生 int：底层引擎可能返回 numpy 标量（如 np.int32 / np.float32），
    直接交给 json.dumps 会抛 ``... is not JSON serializable``。
    """
    return {
        'text': r.text,
        'confidence': round(float(r.confidence), 4),
        'bbox': [[int(p[0]), int(p[1])] for p in (r.bbox or [])],
    }
# endregion


# region ======== 模块级具名实例管理（兼容旧 API，背后由 OcrManager 单例托管） ========
def _create_default_engine(manager: OcrManager, name: str) -> None:
    """
    默认实例首次被取用时才创建（由 :class:`OcrManager` 在自己的锁内调用，并发下只建一次）。

    只接管默认名；其他名字没注册就是没注册，照旧由管理器抛 ``ValueError``。
    """
    if name == OcrManager.DEFAULT_NAME:
        manager.register_engine(name, build_ocr_engine(DEFAULT_ENGINE, OcrCfg()))


# 托管具名实例的默认管理器。类注册表留空（本模块直接 register_engine 实例），
# 仅用其实例注册表与 get/recognize 便捷能力。
_default_manager = OcrManager(config_loader=_create_default_engine)


def get_ocr_engine(ocr_name: str | None = None) -> OcrEngine:
    """
    获取指定配置名对应的 OcrEngine 实例。

    默认配置名尚未设置时，首次取用会自动创建默认引擎（:data:`DEFAULT_ENGINE`）。

    Args:
        ocr_name: OCR 配置名，如果不传则使用默认配置名。

    Returns:
        OcrEngine 实例。

    Raises:
        ValueError: 指定的配置名对应的 OcrEngine 不存在时抛出。
    """
    return _default_manager.get_engine(ocr_name)


def set_ocr_engine(ocr_name: str, engine: OcrEngine) -> None:
    """
    设置指定配置名对应的 OcrEngine 实例。

    Args:
        ocr_name: OCR 配置名。
        engine: OcrEngine 实例。

    Raises:
        TypeError: engine 不是 OcrEngine 类型时抛出。
    """
    if not isinstance(engine, OcrEngine):
        raise TypeError(f"engine 必须是 OcrEngine 类型，实际类型: {type(engine)}")
    _default_manager.register_engine(ocr_name, engine)


def remove_ocr_engine(ocr_name: str | None = None) -> None:
    """
    移除指定配置名对应的 OcrEngine 实例。

    Args:
        ocr_name: OCR 配置名，如果不传则移除默认配置名。
    """
    _default_manager.unregister_engine(ocr_name)


def recognize(image: "str | np.ndarray[Any, np.dtype[Any]]", ocr_name: str | None = None) -> str:
    """
    识别图片中的文字，返回纯文本结果。

    Args:
        image: 图片路径或 OpenCV 图像数组。
        ocr_name: OCR 配置名，如果不传则使用默认配置名。

    Returns:
        识别出的文本内容，多行文本以换行符分隔。
    """
    return get_ocr_engine(ocr_name).recognize(image)


def recognize_with_details(
    image: "str | np.ndarray[Any, np.dtype[Any]]", ocr_name: str | None = None
) -> list[OcrResult]:
    """
    识别图片中的文字，返回包含位置与置信度的详细结果。

    Args:
        image: 图片路径或 OpenCV 图像数组。
        ocr_name: OCR 配置名，如果不传则使用默认配置名。

    Returns:
        :class:`OcrResult` 对象列表。
    """
    return get_ocr_engine(ocr_name).recognize_with_details(image)


def recognize_and_draw(
    image: "str | np.ndarray[Any, np.dtype[Any]]",
    color: tuple[int, int, int] = (0, 255, 0),
    thickness: int | None = None,
    output_path: str | None = None,
    ocr_name: str | None = None,
) -> "np.ndarray[Any, np.dtype[Any]]":
    """
    识别图片中的文字，并在图片上绘制边界框与文本标签。

    Args:
        image: 图片路径或 OpenCV 图像数组。
        color: 边界框颜色，BGR 格式。
        thickness: 边界框线条粗细；为 ``None`` 时透传给 cv2、沿用其默认（1）。
        output_path: 结果保存路径；为 ``None`` 时不保存。
        ocr_name: OCR 配置名，如果不传则使用默认配置名。

    Returns:
        绘制了边界框的图像数组。
    """
    return get_ocr_engine(ocr_name).recognize_and_draw(
        image, output_path=output_path, color=color, thickness=thickness
    )
# endregion


__all__ = [
    'DEFAULT_ENGINE',
    'ENGINE_TYPES',
    'EasyOcr',
    'OcrCfg',
    'OcrEngine',
    'OcrManager',
    'OcrResult',
    'PaddleOcr',
    'PaddleOcrV2',
    'PaddleOcrV3',
    'RapidOcr',
    'ServerOcr',
    'build_ocr_engine',
    'get_ocr_engine',
    'get_paddleocr_version',
    'langs_from_code',
    'recognize',
    'recognize_and_draw',
    'recognize_with_details',
    'remove_ocr_engine',
    'result_to_dict',
    'set_ocr_engine',
]
