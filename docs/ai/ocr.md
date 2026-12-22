# OCR 文字识别（baibao.ai.ocr）

`baibao.ai.ocr` 提供图片文字识别：内置 RapidOCR（默认，轻量本地）/ EasyOCR / PaddleOCR 三类引擎，可转发给常驻的 `ocr_server` 服务，支持自定义引擎扩展。API 与 `python -m baibao ocr` 命令的用法都在本篇。

## 引擎一览

| 引擎 | 类名 | 特点 |
|------|------|------|
| RapidOCR（默认） | `RapidOcr` | rapidocr + onnxruntime，约 30MB 内置模型，恒 CPU，中英文；命令行、`ocr_server` 和模块级默认实例都用它 |
| EasyOCR | `EasyOcr` | 基于 PyTorch，支持 80+ 语言，支持 GPU 加速（首次需下载约 1GB 模型） |
| PaddleOCR（自动分发） | `PaddleOcr` | 按已装 paddleocr 版本自动委托 `PaddleOcrV2`/`PaddleOcrV3`，中文精度高 |
| PaddleOCR 2.x | `PaddleOcrV2` | 显式 2.x API（`use_angle_cls` + `.ocr()`） |
| PaddleOCR 3.x | `PaddleOcrV3` | 显式 3.x API（`use_textline_orientation` + `.predict()`） |
| 转发到 ocr_server | `ServerOcr` | 本地不加载模型，把图片发给运行中的 `baibao ocr_server`；客户端只依赖标准库 |

## 快速上手

```python
import base64
from pathlib import Path

from baibao.ai.ocr import recognize

# 造一张示例图（真实场景直接传你的图片路径）
Path("invoice.png").write_bytes(base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="))

# 识别图片文字（默认使用 RapidOCR：轻量本地引擎，模型约 30MB、随包自带）
text = recognize("invoice.png")
print(text)
```

## 切换 OCR 引擎

```python
from baibao.ai.ocr import recognize, set_ocr_engine
from baibao.ai.ocr.paddle_ocr import PaddleOcr
from pykunlun.ai.ocr import OcrCfg

# 切换为 PaddleOCR
set_ocr_engine("paddle", PaddleOcr(OcrCfg(lang='ch')))

# 使用指定引擎
text = recognize("image.png", ocr_name="paddle")
```

## 统一配置构造（OcrCfg + build_ocr_engine）

各引擎构造参数不同（EasyOCR 的 `langs`/`gpu`、PaddleOCR 的 `lang`/`device`/`cpu_threads` 等），
直接构造需记住每个引擎的差异。`OcrCfg` + `build_ocr_engine` 提供引擎无关的统一入口，
参数映射在各实现类内部完成：

```python
from baibao.ai.ocr import OcrCfg, build_ocr_engine

# 统一配置：语言 / GPU / CPU 线程 / 角度分类
cfg = OcrCfg(lang='en', gpu=False, cpu_threads=8, use_angle_cls=True)

# 按引擎名 + 配置构造（引擎差异由各实现类吸收）：rapid / easy / paddle / paddle2 / paddle3 / server
ocr = build_ocr_engine('paddle', cfg)
text = ocr.recognize("image.png")
```

`OcrCfg` 字段（只收录各引擎通用的；`server` 的连接参数不在此，见下）：

| 字段 | 说明 |
|------|------|
| `lang` | 语言码：`ch`（中英，默认）、`en`、`japan`、`ko`、`ch_tra`；PaddleOCR 的写法 `korean`、`chinese_cht` 也认，EasyOCR 内部映射到同一门语言 |
| `gpu` | 启用 GPU（easyocr→`gpu`；paddleocr 2.x→`use_gpu`，3.x→`device='gpu:0'`；需 GPU 版依赖） |
| `cpu_threads` | CPU 推理线程数（目前只有 paddleocr 3.x 生效；2.x 要开了 mkldnn 才起作用） |
| `use_angle_cls` | 方向/角度分类（paddle 2.x→`use_angle_cls`，3.x→`use_textline_orientation`；easyocr 忽略） |

> `OcrCfg`、抽象基类 `OcrEngine`、管理器 `OcrManager` 都在 `pykunlun.ai.ocr`，
> baibao 在此之上提供 EasyOCR / PaddleOCR 的具体实现（带重依赖）和转发给 `ocr_server` 的 `ServerOcr`，并再导出。
> 不想用统一配置时，也可直接构造各引擎类（`EasyOcr(cfg)` / `PaddleOcr(cfg)` 等），
> 或用 `set_ocr_engine` 注册具名实例后 `recognize(path, ocr_name=...)`。

> `server` 引擎的专属参数（服务端地址 `server_url`、要求服务端使用的引擎 `server_engine`、
> 超时 `timeout`）**不放入通用 `OcrCfg`**，而由 `ServerOcr` 自身构造参数表达：
> `ServerOcr(cfg, server_url=..., server_engine=..., timeout=...)`；走工厂时用
> `build_ocr_engine('server', cfg, server_url=..., server_engine=..., server_timeout=...)`。
> 命令行 `ocr --engine server` 对应的选项是 `--server-url`、`--server-engine`、`--server-timeout`（默认 60 秒）。
> `server_url` 缺省时取环境变量 `BAIBAO_OCR_SERVER_URL`，再退回默认 `http://127.0.0.1:8000`。
> 服务地址在本机（`127.0.0.1`、`localhost`、`::1`）时不走系统代理（`HTTP_PROXY` 等），其他地址照常走代理。

## EasyOCR 配置

```python
from baibao.ai.ocr.easy_ocr import EasyOcr
from pykunlun.ai.ocr import OcrCfg

# 默认配置（中文 + 英文）
ocr = EasyOcr(OcrCfg())

# 多语言配置（lang 码由 EasyOcr 内部映射为语言列表，如 'japan' -> ['ja','en']）
ocr = EasyOcr(OcrCfg(lang='japan'))

# 启用 GPU 加速
ocr = EasyOcr(OcrCfg(gpu=True))
```

## PaddleOCR 配置

`PaddleOcr` 是**自动分发器**：实例化时按本地已装的 paddleocr 主版本号，自动委托 `PaddleOcrV2`（2.x）或 `PaddleOcrV3`（3.x）。构造参数对两版都兼容——`use_angle_cls` 在 V3 内部映射为 `use_textline_orientation`；`gpu` 在 V2 传 `use_gpu`、V3 传 `device`，默认都是 CPU。

```python
from baibao.ai.ocr.paddle_ocr import PaddleOcr
from pykunlun.ai.ocr import OcrCfg

ocr = PaddleOcr(OcrCfg())                      # 自动选 V2/V3，默认中英文
ocr = PaddleOcr(OcrCfg(use_angle_cls=False))   # 关角度/行方向分类（更快）
ocr = PaddleOcr(OcrCfg(lang='en'))             # 英文
print(ocr.impl)                                # 'paddle3' 或 'paddle2'，便于排查
```

也可直接指定版本（需对应 paddleocr 已装）：

```python
from baibao.ai.ocr import OcrCfg
from baibao.ai.ocr.paddle_ocr import PaddleOcrV2, PaddleOcrV3
ocr = PaddleOcrV3(OcrCfg())   # 强制 3.x
ocr = PaddleOcrV2(OcrCfg())   # 强制 2.x
```

## PaddleOCR 版本与已知坑（重要）

PaddleOCR 依赖 paddlepaddle（CPU 版 `paddlepaddle`），在新版 Python（3.13）/ Windows 上踩过的坑：

| 现象 | 原因 | 处理 |
|------|------|------|
| `import torch` 报 `c10.dll 初始化失败`（WinError 1114） | 缺微软 VC++ 运行库，或 torch wheel 与 Python 不匹配 | 装 **Visual C++ Redistributable 2015-2022 (x64)**；或 `pip install --force-reinstall torch` |
| 推理报 `ConvertPirateAttribute2RuntimeAttribute not support ...` | paddlepaddle 3.3.x 在 CPU + mkldnn 下的 PIR bug | **baibao 已内置绕过**：`PaddleOcr` / `PaddleOcrV3` 构造时传 `enable_mkldnn=False`（关 mkldnn 走纯 CPU），调用方无感；CPU 慢可用 `--cpu-threads N` 或 `OcrCfg(cpu_threads=N)` 提速 |
| 模型加载阶段报 `strides` 属性类型不对 | paddlepaddle **3.0.0** 与 PP-OCRv6 不兼容 | paddlepaddle **用 3.3.x，别用 3.0.0** |

> 关闭 mkldnn 后 CPU 推理会比开 mkldnn 慢一些，但功能正常。注意 easy 引擎也依赖 torch——torch 修不好，easy 同样跑不了，届时只能换 Python 3.11/3.12 环境。

**CPU 环境下的良性告警**：paddleocr / paddlex / torch 在无 GPU 时会打印若干 `UserWarning`，属第三方库内部行为，**不影响识别结果**，baibao 不做拦截（也没有可改的开关）：

| 告警 | 含义 | 是否需处理 |
|------|------|-----------|
| `'pin_memory' argument is set as true but no accelerator is found` | torch 的 DataLoader 默认开 `pin_memory`（本意加速 CPU→GPU 拷贝），无 GPU 时自动退化为普通内存 | 否，纯 CPU 跑结果完全正常 |
| `No ccache found. Please be aware that recompilation ...` | paddle 未找到 C/C++ 编译缓存工具 ccache，仅影响即时编译（JIT）源码的编译耗时，**纯推理不触发** | 否 |
| `Creating model: (...)` / 模型下载进度条 | paddlex 加载子模型（检测 / 识别 / 方向分类）的正常日志 | 否，属正常输出 |

> 若一定要消掉 `pin_memory` 告警，可构造引擎后自行设 `import warnings; warnings.filterwarnings('ignore', message='.*pin_memory.*')`，但更推荐直接忽略。

## 详细识别结果

获取文字位置和置信度：

```python
import base64
from pathlib import Path

from baibao.ai.ocr import recognize_with_details

# 造一张示例图（真实场景直接传你的图片路径）
Path("image.png").write_bytes(base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="))

results = recognize_with_details("image.png")

for item in results:
    print(f"文本: {item.text}")
    print(f"位置: {item.bbox}")      # [(x1,y1), (x2,y2), (x3,y3), (x4,y4)]
    print(f"置信度: {item.confidence:.2f}")
    print("---")
```

## 可视化绘制

在图片上绘制识别结果：

```python
import base64
from pathlib import Path

from baibao.ai.ocr import recognize_and_draw

# 造一张示例图（真实场景直接传你的图片路径）
Path("image.png").write_bytes(base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="))

# 识别并绘制边界框，保存结果图
img = recognize_and_draw(
    "image.png",
    output_path="result.png",     # 保存路径
    color=(0, 255, 0),            # 绿色边界框
    thickness=2,                  # 线条粗细
)
```

识别结果已经拿到（比如调过 `recognize_with_details`）时，用引擎的 `draw_results(image, results, output_path=...)` 只画框，同一张图不会再识别一遍。`ocr` 命令的 `--draw` 就是这样做的。

## 使用 OpenCV 图像数组

支持直接传入 OpenCV 图像数组：

```python
import base64

import cv2
from pathlib import Path

from baibao.ai.ocr import recognize

# 造一张示例图（真实场景直接传你的图片路径）
Path("image.png").write_bytes(base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="))

# 读取图片
img = cv2.imread("image.png")

# 直接传入图像数组
text = recognize(img)
```

传入的图像数组会被内部复制，**不会修改原图**；识别接口同时也支持直接传入图片路径（字符串）。

## OCR 管理函数

```python
from baibao.ai.ocr import get_ocr_engine, set_ocr_engine, remove_ocr_engine
from baibao.ai.ocr.paddle_ocr import PaddleOcr
from pykunlun.ai.ocr import OcrCfg

# 设置引擎
set_ocr_engine("my_ocr", PaddleOcr(OcrCfg()))

# 获取引擎
ocr = get_ocr_engine("my_ocr")

# 移除引擎
remove_ocr_engine("my_ocr")
```

管理函数背后由一个 `OcrManager` 单例（来自 `pykunlun.ai.ocr`）托管，内部加锁保护，是**线程安全**的，可在多线程环境下并发调用。默认配置（不传 `ocr_name`）在首次访问时会自动创建默认引擎（`RapidOcr`，即 `baibao.ai.ocr.DEFAULT_ENGINE`）的实例，并发下也只建一次。

> 需要多管理器实例、或按引擎类型工厂化创建时，可直接使用 `OcrManager`：
> `register_engine_class(EasyOcr)` 注册实现类后，`register_engine("default", OcrCfg(engine_type='easy'))`
> 即可按 `cfg.engine_type` 自动 new 实例。详见 `pykunlun.ai.ocr.OcrManager`。

## 自定义 OCR 引擎

`OcrEngine` 采用模板方法设计：扩展自定义引擎只需继承并实现核心方法 `_recognize_array`，图片加载、文本清洗与结果绘制均由基类统一负责，对外行为与内置引擎完全一致。

```python
import base64
from pathlib import Path

from baibao.ai.ocr import OcrEngine, OcrResult, set_ocr_engine, recognize
from pykunlun.ai.ocr import OcrCfg

class MyOcr(OcrEngine):
    engine_type = 'my'  # 类级常量：标识本引擎类型

    def __init__(self, cfg: OcrCfg):
        super().__init__(cfg)  # 绑定并校验配置（构造即校验）

    def _recognize_array(self, image):
        # image 是已校验的 OpenCV 图像数组（BGR），无需自行读取文件或校验路径；
        # 这里换成你的引擎的识别结果
        raw = [([(0, 0, 10, 10)], "你好", 0.98)]   # (bbox, text, confidence)
        return [
            OcrResult(text=t, bbox=b, confidence=c)
            for b, t, c in raw
        ]

# 注册后即可像内置引擎一样使用
set_ocr_engine("mine", MyOcr(OcrCfg()))
Path("image.png").write_bytes(base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="))
text = recognize("image.png", ocr_name="mine")
```

## 命令行：ocr

识别图片中的文字，结果输出到 stdout。默认 RapidOCR，可切 EasyOCR、PaddleOCR（按已装版本自动选 V2/V3），也可转发给常驻的 `ocr_server`。

### 用法

```bash
python -m baibao ocr <图片路径> [选项]
```

### 选项

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `<图片路径>` | 路径 | 是 | — | 待识别图片 |
| `-e, --engine` | 枚举 | 否 | `rapid` | 引擎：`rapid`（轻量本地）/ `easy` / `paddle`（按已装版本自动选 V2/V3）/ `paddle2` / `paddle3` / `server`（转发给 ocr_server） |
| `--lang CODE` | str | 否 | `ch` | 识别语言：`ch`（中英）/ `en` / `japan` / `ko` / `ch_tra` |
| `--gpu` | 开关 | 否 | 关 | 启用 GPU（easyocr 需 CUDA 版 torch；paddle 需 `paddlepaddle-gpu`；rapid 恒 CPU） |
| `--cpu-threads N` | int | 否 | — | CPU 推理线程数（装的是 paddleocr 3.x 时生效）。建议取核数一半以上 |
| `--server-url URL` | str | 否 | `http://127.0.0.1:8000` | 仅 `server` 引擎：ocr_server 地址；也可用环境变量 `BAIBAO_OCR_SERVER_URL`。本机地址不走系统代理 |
| `--server-engine NAME` | str | 否 | 服务端默认 | 仅 `server` 引擎：要求服务端使用的引擎，如 `paddle3` |
| `--server-timeout SEC` | float | 否 | `60` | 仅 `server` 引擎：等待 ocr_server 返回结果的时限（秒）；图片大或服务端忙时调大 |
| `-d, --details` | 开关 | 否 | 关 | 输出 JSON 数组，每项一行紧凑输出：`text` / `confidence`(0~1) / `bbox` |
| `--delim STR` | str | 否 | — | 结果分隔符：设则在结果前后各占一行包裹，便于精准截取 |
| `--draw PATH` | 路径 | 否 | — | 将识别框绘制到图片并保存到 PATH（只识别一次，输出和画框共用结果） |
| `--output-charset ENC` | str | 否 | 运行时默认 | 输出编码（baibao 命令行的全局开关）。结果里有韩文等当前编码写不出的文字时加 `--output-charset utf-8` |

### 示例

```bash
# 默认 rapid 引擎（轻量本地，中英文）
python -m baibao ocr image.png

# PaddleOCR（中文精度更高，自动按已装版本选 V2/V3）
python -m baibao ocr image.png --engine paddle

# 指定语言 + 多线程 CPU
python -m baibao ocr image.png --engine paddle --lang en --cpu-threads 8

# 启用 GPU
python -m baibao ocr image.png --engine paddle --gpu

# 强制指定版本
python -m baibao ocr image.png --engine paddle3   # 3.x API

# 转发给常驻的 ocr_server（本机不加载模型）
python -m baibao ocr image.png --engine server --server-engine paddle3

# 服务端响应慢：等待时限从默认 60 秒调到 120 秒
python -m baibao ocr image.png --engine server --server-timeout 120

# 结果含韩文等文字：指定输出编码
python -m baibao ocr image.png --lang korean --output-charset utf-8

# 输出含坐标与置信度的 JSON 详情
python -m baibao ocr image.png --engine paddle --details

# 用分隔符包裹结果（防日志混入 stdout，配合 2>$null 最稳）
python -m baibao ocr image.png --engine paddle --delim __OCR__ 2>$null

# 把识别框画到图上另存
python -m baibao ocr image.png --engine paddle --draw out.png
```

### 输出

- 识别文字走 **stdout**，日志/下载进度走 **stderr**，两路分离。
- Windows 上输出被别的程序接走时（管道、重定向），stdout 默认是 GBK。结果里有韩文等 GBK 写不出的文字时命令会失败，并提示加 `--output-charset utf-8`；这种情况直接带上这个参数。
- 想要干净输出（只留文字），命令末尾加 `2>$null` 丢弃 stderr；担心 OCR 框架偶发把日志写到 stdout 时，加 `--delim <STR>` 包裹结果，取两个分隔符行之间的内容。
- 失败时 stdout 输出 `(OCR 失败：…)` 标记；首次运行会自动下载引擎依赖与模型（一次性）。
- PaddleOCR 在 Python 3.13 / Windows 上的版本兼容与已知坑见上文 [PaddleOCR 版本与已知坑](#paddleocr-版本与已知坑重要)。

## 命令行：ocr_server — OCR HTTP 服务

启动常驻内存的 OCR HTTP 服务：模型在启动时按 `--engines` 预加载一次并驻留内存，避免每次 OCR 都重新加载模型。请求时通过 `engine` 参数选择已加载的引擎。引擎参数语义见上文各节。

### 用法

```bash
python -m baibao ocr_server [选项]    # Ctrl+C 退出
```

### 选项

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `--host HOST` | str | 否 | `127.0.0.1` | 监听地址 |
| `-p, --port PORT` | int | 否 | `8000` | 监听端口；传 `0` 由系统分配空闲端口 |
| `--engines LIST` | str | 否 | `rapid` | 预加载引擎，逗号分隔（`rapid` / `easy` / `paddle` / `paddle2` / `paddle3`） |
| `--lang CODE` | str | 否 | `ch` | 识别语言，作用于所有预加载引擎 |
| `--gpu` | 开关 | 否 | 关 | 启用 GPU |
| `--cpu-threads N` | int | 否 | — | CPU 推理线程数（装的是 paddleocr 3.x 时生效） |
| `--no-angle-cls` | 开关 | 否 | 关 | 关闭角度/方向分类（更快，但倾斜文本识别变差） |
| `--default-engine NAME` | str | 否 | `--engines` 第一个 | 请求未指定 engine 时使用的默认引擎 |
| `--max-image-mb N` | int | 否 | `16` | 单次请求图片大小上限（MB） |

### 示例

```bash
# 默认加载 rapid
python -m baibao ocr_server

# 同时加载两个引擎
python -m baibao ocr_server --engines rapid,paddle3

# PaddleOCR + 英文 + GPU + 自定义端口
python -m baibao ocr_server --engines paddle --lang en --gpu --port 9000
```

### 调用方式

服务启动后阻塞运行直到 Ctrl+C。启动后这样调用：

```bash
# 1) multipart 上传文件（最常用）
curl -F "image=@shot.png" -F "engine=paddle" http://127.0.0.1:8000/ocr

# 2) JSON base64（适合跨机器调用）
curl -H "Content-Type: application/json" \
     -d "{\"image_base64\":\"$(base64 -w0 shot.png)\",\"details\":true}" \
     http://127.0.0.1:8000/ocr

# 3) JSON 本地路径（仅适合服务所在机器，省去上传开销）
curl -H "Content-Type: application/json" \
     -d "{\"image_path\":\"C:/shots/shot.png\"}" http://127.0.0.1:8000/ocr
```

- 首次启动若未装 `bottle` 会自动安装（与 OCR 引擎的自动安装策略一致）。
- 未在启动时加载的引擎会被拒绝，从而尊重"哪些模型加载、哪些不加载"的配置意图。

## 依赖说明

| 依赖包 | 说明 | 安装方式 |
|--------|------|----------|
| rapidocr + onnxruntime | 默认引擎 RapidOCR | 首次使用自动安装 |
| easyocr | EasyOCR 引擎 | 首次使用自动安装 |
| opencv-python | 图像处理 | easyocr/paddleocr 依赖 |
| paddleocr | PaddleOCR 引擎 | 首次使用自动安装 |
| bottle | ocr_server 的 HTTP 框架 | 首次启动自动安装 |

## 完整示例

### OCR 批量识别

```python
import base64
import os
from pathlib import Path

from baibao.ai.ocr import recognize

# 造两张示例图（真实场景换成你的图片目录）
Path("images").mkdir(exist_ok=True)
for name in ("a.png", "b.png"):
    Path(f"images/{name}").write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="))

# 批量识别目录下的图片
image_dir = "./images"
for filename in os.listdir(image_dir):
    if filename.endswith(('.png', '.jpg', '.jpeg')):
        path = os.path.join(image_dir, filename)
        text = recognize(path)
        print(f"{filename}: {text}")
```

### OCR 结果筛选高置信度

```python
import base64
from pathlib import Path

from baibao.ai.ocr import recognize_with_details

# 造一张示例图（真实场景直接传你的图片路径）
Path("image.png").write_bytes(base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="))

results = recognize_with_details("image.png")

# 只保留置信度大于 0.8 的结果
high_confidence = [r for r in results if r.confidence > 0.8]

for item in high_confidence:
    print(f"{item.text} ({item.confidence:.1%})")
```
