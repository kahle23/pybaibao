"""baibao.ai.ocr 包级接口的单元测试：工厂、引擎清单、默认实例、语言码、结果序列化。

除默认实例那一组（要加载 rapid 模型）外，都不加载任何模型。
"""

import json
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any, cast

import pytest
from pykunlun.ai.ocr import OcrCfg, OcrEngine, OcrResult, RapidOcr

import baibao.ai.ocr as ocr_pkg
from baibao.ai.ocr import (
    DEFAULT_ENGINE,
    ENGINE_TYPES,
    ServerOcr,
    build_ocr_engine,
    get_ocr_engine,
    langs_from_code,
    remove_ocr_engine,
    result_to_dict,
    set_ocr_engine,
)
from baibao.ai.ocr.server import ENGINE_TYPES as SERVER_ENGINE_TYPES
from baibao.ai.ocr.server_ocr import DEFAULT_HOST, DEFAULT_PORT


class _StubOcr(OcrEngine):
    """最小引擎：识别恒返回空；具体 engine_type 由 _stub_class 指定。"""

    def _recognize_array(self, image: object) -> list[OcrResult]:
        return []


def _stub_class(engine_type: str) -> type[OcrEngine]:
    """造一个 engine_type 为指定值的引擎类，不加载任何模型。"""
    return type(f"_Stub_{engine_type}", (_StubOcr,), {"engine_type": engine_type})


# region ======== 工厂与引擎清单 ========
class TestBuildEngine:
    def test_unknown_engine_lists_choices(self) -> None:
        """未知引擎报 ValueError，提示里带全部可选项。"""
        with pytest.raises(ValueError, match="未知 OCR 引擎") as err:
            build_ocr_engine("nope", OcrCfg())
        assert "rapid" in str(err.value) and "server" in str(err.value)

    def test_server_engine_gets_connection_params(self) -> None:
        """server 引擎不加载本地模型，连接参数由工厂的关键字参数透传。"""
        engine = build_ocr_engine(
            "server",
            OcrCfg(),
            server_url="http://10.0.0.5:9000",
            server_engine="paddle3",
            server_timeout=3,
        )
        assert isinstance(engine, ServerOcr)
        assert engine.server_url == "http://10.0.0.5:9000"
        assert engine.server_engine == "paddle3"
        assert engine.timeout == 3


def test_engine_types_have_single_source() -> None:
    """引擎清单只定义一处：包级清单 = 工厂的键；服务端清单 = 去掉 server。"""
    assert set(ENGINE_TYPES) == set(ocr_pkg._ENGINE_CLASSES)
    assert DEFAULT_ENGINE in ENGINE_TYPES
    assert set(SERVER_ENGINE_TYPES) == set(ENGINE_TYPES) - {"server"}


def test_server_address_has_single_source() -> None:
    """服务端默认监听地址和客户端默认连接地址取同一对常量。"""
    assert ServerOcr.DEFAULT_URL == f"http://{DEFAULT_HOST}:{DEFAULT_PORT}"
    assert ocr_pkg.DEFAULT_ENGINE == "rapid"
# endregion


# region ======== 模块级默认实例 ========
class TestDefaultEngine:
    """不带名字取到的默认实例：首次取用才建、建的是 rapid、并发下只建一次。"""

    @pytest.fixture(autouse=True)
    def _clean_default(self) -> Iterator[None]:
        remove_ocr_engine()
        yield
        remove_ocr_engine()

    @staticmethod
    def _count_builds(monkeypatch: pytest.MonkeyPatch, built: list[str], delay: float = 0.0) -> None:
        real = ocr_pkg.build_ocr_engine

        def counting(engine_type: str, cfg: OcrCfg, **kwargs: Any) -> OcrEngine:
            built.append(engine_type)
            time.sleep(delay)
            return real(engine_type, cfg, **kwargs)

        monkeypatch.setattr(ocr_pkg, "build_ocr_engine", counting)

    def test_default_is_rapid_and_cached(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """默认建的是 rapid（不是要下载约 1GB 模型的 easyocr），而且只建一次。"""
        pytest.importorskip("rapidocr")
        built: list[str] = []
        self._count_builds(monkeypatch, built)
        first = get_ocr_engine()
        assert isinstance(first, RapidOcr)
        assert get_ocr_engine() is first
        assert built == [DEFAULT_ENGINE]

    def test_concurrent_first_access_builds_once(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """多个线程同时首次取默认实例，只建一个引擎。"""
        pytest.importorskip("rapidocr")
        built: list[str] = []
        self._count_builds(monkeypatch, built, delay=0.2)
        start = threading.Barrier(6)

        def worker(_: int) -> OcrEngine:
            start.wait()
            return get_ocr_engine()

        with ThreadPoolExecutor(max_workers=6) as pool:
            engines = list(pool.map(worker, range(6)))
        assert built == [DEFAULT_ENGINE]
        assert len({id(engine) for engine in engines}) == 1

    def test_named_instance_round_trip(self) -> None:
        engine = _stub_class("stub")(OcrCfg())
        set_ocr_engine("mine", engine)
        assert get_ocr_engine("mine") is engine
        remove_ocr_engine("mine")
        with pytest.raises(ValueError, match="未找到实例"):
            get_ocr_engine("mine")

    def test_unknown_name_is_not_created_implicitly(self) -> None:
        """只有默认名会自动创建；别的名字没注册就是没注册。"""
        remove_ocr_engine("never-registered")
        with pytest.raises(ValueError, match="未找到实例"):
            get_ocr_engine("never-registered")

    def test_set_rejects_non_engine(self) -> None:
        with pytest.raises(TypeError, match="必须是 OcrEngine"):
            set_ocr_engine("bad", "not an engine")  # type: ignore[arg-type]
# endregion


# region ======== 语言码与结果序列化 ========
def test_langs_from_code_accepts_both_spellings() -> None:
    """PaddleOCR 的写法（korean / chinese_cht）和 EasyOCR 的写法映射到同一门语言。"""
    assert langs_from_code("korean") == langs_from_code("ko") == ["ko", "en"]
    assert langs_from_code("chinese_cht") == langs_from_code("ch_tra") == ["ch_tra", "en"]
    assert langs_from_code("ch") == ["ch_sim", "en"]
    assert langs_from_code("whatever") == ["whatever"]  # 未知码原样透传，交给 EasyOCR 自己报错


def test_result_to_dict_is_json_ready() -> None:
    """坐标里的 numpy 标量要转成原生数值，否则 json.dumps 不认。"""
    numpy = pytest.importorskip("numpy")
    numpy_bbox = [(numpy.int32(1), numpy.float32(2.5))]
    result = OcrResult(text="x", bbox=cast("list[tuple[int, int]]", numpy_bbox), confidence=0.123456)
    assert result_to_dict(result) == {"text": "x", "confidence": 0.1235, "bbox": [[1, 2]]}
    json.dumps(result_to_dict(result))
# endregion
