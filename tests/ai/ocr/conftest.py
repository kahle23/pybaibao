"""tests/ai/ocr 共用夹具：一张最小的真实 PNG（需要 opencv，没装则跳过用到它的测试）。"""

import pytest


@pytest.fixture(scope="session")
def png_bytes() -> bytes:
    """8×8 的纯黑 PNG 图片字节。"""
    cv2 = pytest.importorskip("cv2")
    numpy = pytest.importorskip("numpy")
    ok, buf = cv2.imencode(".png", numpy.zeros((8, 8, 3), numpy.uint8))
    assert ok
    data: bytes = buf.tobytes()
    return data
