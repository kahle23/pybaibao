"""
译文标注：在原 PDF 上叠加译文的几何与绘制。

分两层：:class:`Placer` 只管几何——量宽、断行、找位、避让，不碰 PDF，放不下返回 None 由调用方换招；
:class:`Annotator` 管文档——每页一个摆放器、把摆好的译文画上去、加宽页面出右栏、插入译文附页、保存，
另有一组按显示坐标直接作画的方法（画框、画线、贴图、写字），译文也可以按任意角度或竖排写。
断行（:func:`~pykunlun.text.layout.wrap_text`、:class:`~pykunlun.text.layout.WrapRules`）是纯文字处理，
和文字框的归格、合并一起放在 :mod:`pykunlun.text.layout`，本模块只导入使用。
坐标统一为**显示坐标**：页面 pt、左上角原点、按页面旋转之后看到的样子，矩形写作 ``[x0, y0, x1, y1]``，
与 :mod:`~baibao.office.pdf.extract` 的输出、预览图用的是同一套；页面带旋转时由 :class:`Annotator` 负责换算。
"""

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, fields
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeAlias, cast

from pykunlun.text.layout import WrapRules, wrap_text
from pykunlun.util import logutil

from ._deps import get_pymupdf
from .fonts import find_font, load_font

if TYPE_CHECKING:
    import pymupdf

# PyMuPDF 自带 py.typed，但不少属性、方法的类型信息不完整（save、insert_font 没有注解，rotation、Rect.x0、
# Shape.draw_*、insert_text 的注解里带未知类型），带类型使用时 Unknown 沿调用链级联；这类对象进入函数时统一按 Any 用。
# 字体交给量宽、断行时同理按 Any 传：Font.text_length 没有注解，和 pykunlun 的 TextMeasurer 协议对不上

log = logutil.getLogger(__name__)

_FONT_RESOURCE = "baibao_zh"  # 译文字体嵌入 PDF 时用的资源名前缀，用了多个字体时后面追加序号
_LINE_CLEAR = 0.7             # 格内摆放时底衬离格子边线至少留的距离（pt）：格线有粗细，判定压线还有容差
APPENDIX_GRAY = (0.35, 0.35, 0.35)  # 译文附页里编号与原文默认的灰色
Ink: TypeAlias = Sequence[float] | Callable[[], Sequence[float] | None]
"""原文字迹的给法：现成的外框，或者一个量字迹的函数（用到才调，量不出来返回 None）。"""


def _font_resource(index: int) -> str:
    """
    取第几个译文字体在 PDF 里的资源名。

    Args:
        index: 字体链里的序号，从 0 起。

    Returns:
        资源名。
    """
    return _FONT_RESOURCE if index == 0 else f"{_FONT_RESOURCE}{index}"


def _pick_font(fonts: Sequence["pymupdf.Font"], text: str, chosen: int | None = None) -> int:
    """
    挑写字要用的字体：指定了就用指定的；没指定就用链上第一个能写出这段字的，都不行退回第一个。

    Args:
        fonts: 字体链。
        text: 要写的文字。
        chosen: 指定的序号；为 None 时按文字自动挑。

    Returns:
        字体链里的序号。

    Raises:
        IndexError: 指定的序号超出字体链的范围时抛出。
    """
    if chosen is not None:
        if not 0 <= chosen < len(fonts):
            raise IndexError(f"字体链里没有第 {chosen} 个字体（共 {len(fonts)} 个）")
        return chosen
    for index, font in enumerate(fonts):
        if all(char.isspace() or cast(Any, font).has_glyph(ord(char)) for char in text):
            return index
    return 0


def _known_fields(cls: type, values: Mapping[str, Any]) -> dict[str, Any]:
    """
    从字典里挑出某个数据类认识的字段，不认识的键忽略。

    Args:
        cls: 数据类。
        values: 字典，比如从 JSON 读出来的配置。

    Returns:
        可以直接传给 ``cls(**...)`` 的关键字参数。
    """
    known = {f.name for f in fields(cls)}
    return {k: v for k, v in values.items() if k in known}


def _as_chain(fonts: "pymupdf.Font | Sequence[pymupdf.Font]") -> "list[pymupdf.Font]":
    """
    把一个字体或者一组字体统一成字体链。

    Args:
        fonts: 字体对象，或者字体对象的序列。

    Returns:
        字体列表。
    """
    return list(fonts) if isinstance(fonts, Sequence) else [fonts]


# region ======== 样式与数据 ========
@dataclass
class AnnotateStyle:
    """
    译文标注的样式。

    Attributes:
        color: 译文颜色，RGB 三元组，各分量 0~1。
        font_size: 起始字号（pt）。
        min_font_size: 自动缩字号的下限（pt）。
        font_step: 自动缩字号的步长（pt）。
        line_height: 行距，字号倍数。
        halo: 文字描边光晕的宽度（pt），0 关闭。开了之后描边那层也是文字，成品里复制、搜索译文每行会出现两遍；
            默认靠底衬（``chip``）保证可读。
        chip: 是否给译文垫底衬。
        chip_color: 底衬颜色，RGB 三元组。
        chip_opacity: 底衬不透明度，0~1。
        chip_radius: 底衬圆角占短边的比例（0~0.5），0.5 是胶囊形。
        chip_pad: 底衬向左、上、右、下外扩的宽度（pt）。
        margin: 译文与页面可用区域边缘的最小间距（pt）。
        font_path: 译文字体文件路径；给一组时是字体链，每段译文用链上第一个能写出它的，
            摆放时也可以用 ``font`` 参数指定用第几个。为 None 时自动找系统中文字体。
    """

    color: tuple[float, float, float] = (0.87, 0.07, 0.07)
    font_size: float = 5.7
    min_font_size: float = 4.3
    font_step: float = 0.3
    line_height: float = 1.18
    halo: float = 0.0
    chip: bool = True
    chip_color: tuple[float, float, float] = (1.0, 1.0, 1.0)
    chip_opacity: float = 0.9
    chip_radius: float = 0.28
    chip_pad: tuple[float, float, float, float] = (0.9, 0.7, 0.9, 0.8)
    margin: float = 2.0
    font_path: str | Path | Sequence[str | Path] | None = None

    @classmethod
    def from_mapping(cls, values: Mapping[str, Any]) -> "AnnotateStyle":
        """
        从字典里挑出本类认识的字段构造样式，不认识的键忽略。

        Args:
            values: 样式字典，比如从 JSON 读出来的配置。

        Returns:
            样式实例。
        """
        return cls(**_known_fields(cls, values))


@dataclass
class AppendixStyle:
    """
    译文附页的版式。

    Attributes:
        columns: 栏数；一栏排满换下一栏，各栏都满了另起一页。
        show_source: 条目里带不带原文。
        number_format: 编号怎么写，可以填 ``{label}``（条目自带的编号）和 ``{n}``（条目的顺序号）；空串不写编号。
        indent: 译文相对编号缩进多少（pt）。
        column_gap: 栏与栏的间距（pt）。
        entry_gap: 条目与条目的间距，正文字号的倍数。
        margin: 页边距（pt）。
        font_size: 正文字号（pt）；为 None 时用样式的起始字号放大到不小于 9 pt。
        source_scale: 原文字号是正文字号的多少倍。
        title_size: 标题字号（pt）；为 None 时是正文字号的 1.2 倍。
        size: 附页的页面尺寸 ``(宽, 高)``（pt）；为 None 时和原来那页一样大。
        label_color: 编号的颜色，RGB 三元组，各分量 0~1。
        source_color: 原文的颜色。
        text_color: 译文的颜色；为 None 时用 :attr:`AnnotateStyle.color`。
        title_color: 标题的颜色；为 None 时用 :attr:`AnnotateStyle.color`。
    """

    columns: int = 1
    show_source: bool = True
    number_format: str = "[{label}]"
    indent: float = 12.0
    column_gap: float = 18.0
    entry_gap: float = 0.8
    margin: float = 36.0
    font_size: float | None = None
    source_scale: float = 0.85
    title_size: float | None = None
    size: tuple[float, float] | None = None
    label_color: tuple[float, float, float] = APPENDIX_GRAY
    source_color: tuple[float, float, float] = APPENDIX_GRAY
    text_color: tuple[float, float, float] | None = None
    title_color: tuple[float, float, float] | None = None

    @classmethod
    def from_mapping(cls, values: Mapping[str, Any]) -> "AppendixStyle":
        """
        从字典里挑出本类认识的字段构造版式，不认识的键忽略。

        Args:
            values: 版式字典，比如从 JSON 读出来的配置。

        Returns:
            版式实例。
        """
        return cls(**_known_fields(cls, values))


@dataclass
class PlacedBox:
    """
    摆好位置的一块译文。

    Attributes:
        rect: 外框 ``[x0, y0, x1, y1]``（pt），垫底衬时即底衬的外框；斜排时是转之后的外接矩形。
        lines: 每行的落位 ``(x, 基线 y, 文字, 字号)``。
        text: 完整译文。
        font_size: 实际使用的字号（pt）。
        strategy: 摆放方式名，如 ``below`` / ``right`` / ``area`` / ``explicit`` / ``centered`` /
            ``outbelow`` / ``stack`` / ``forced``。
        chip: 是否垫底衬。
        chip_opacity: 这一块底衬的不透明度；为 None 时用样式的。压过格线的底衬是不透明的，免得格线从字后面透出来。
        halo: 这一块文字的光晕宽度（pt）；为 None 时用样式的。硬塞时字压到了别的字的不垫底衬、靠光晕分清。
        font: 用字体链里的第几个字体，从 0 起。
        angle: 每行基线的方向角（度）。0 是从左到右；90 是从上到下；显示坐标下 ``cos``、``sin`` 就是基线方向的
            横、纵分量，和 :func:`~baibao.office.pdf.extract.text_items` 给的 ``dir`` 对得上。
        spill: 底衬伸出自己格子边线多少（pt），0 是没出格。表头这种上下只剩几 pt 的格子，译文挤在原文上、下方时允许伸出去一点。
    """

    rect: list[float]
    lines: list[tuple[float, float, str, float]]
    text: str
    font_size: float
    strategy: str
    chip: bool = True
    font: int = 0
    angle: float = 0.0
    chip_opacity: float | None = None
    spill: float = 0.0
    halo: float | None = None

    def as_dict(self) -> dict[str, Any]:
        """
        转成可直接 JSON 序列化的字典。

        Returns:
            含 ``rect`` / ``lines`` / ``text`` / ``font_size`` / ``strategy`` / ``font`` / ``angle`` 的字典，坐标保留两位小数；
            伸出格子的另有 ``spill``。
        """
        data: dict[str, Any] = {
            "rect": [round(v, 2) for v in self.rect],
            "lines": [[round(x, 2), round(y, 2), text, size] for x, y, text, size in self.lines],
            "text": self.text,
            "font_size": self.font_size,
            "strategy": self.strategy,
            "font": self.font,
            "angle": self.angle,
        }
        if self.spill > 0:
            data["spill"] = round(self.spill, 2)
        return data


def _rotated_rect(x: float, baseline: float, width: float, size: float, angle: float) -> list[float]:
    """
    求一行字转过角度之后的外接矩形。

    Args:
        x: 基线起点横坐标（pt）。
        baseline: 基线起点纵坐标（pt）。
        width: 行宽（pt）。
        size: 字号（pt）。
        angle: 基线方向角（度）。

    Returns:
        外接矩形 ``[x0, y0, x1, y1]``（pt）。
    """
    rad = math.radians(angle)
    along = (math.cos(rad), math.sin(rad))  # 基线方向
    across = (-along[1], along[0])  # 字身向下的方向
    points = [(x + run * along[0] + drop * across[0], baseline + run * along[1] + drop * across[1])
              for run in (0.0, width) for drop in (-size * 0.88, size * 0.22)]
    xs, ys = [point[0] for point in points], [point[1] for point in points]
    return [min(xs), min(ys), max(xs), max(ys)]
# endregion


# region ======== 摆放器 ========
class Placer:
    """
    译文摆放器：只管几何，不碰 PDF。

    一页一个实例。障碍物（原文文字框、图片、已放的译文）由调用方登记；
    每种摆法返回 :class:`PlacedBox`，放不下返回 None，由调用方决定下一步。
    所有摆法都不自动登记，放好了要调 :meth:`add`。
    """

    def __init__(
        self,
        fonts: "pymupdf.Font | Sequence[pymupdf.Font]",
        style: AnnotateStyle | None = None,
        *,
        obstacles: Sequence[Sequence[float]] = (),
        bounds: Sequence[float] | None = None,
    ) -> None:
        """
        Args:
            fonts: 量宽用的字体；给一组时是字体链，每段译文用链上第一个能写出它的。
            style: 样式；为 None 时用默认样式。
            obstacles: 初始障碍物（原文文字框、图片区域等），每个 ``[x0, y0, x1, y1]``（pt）。
            bounds: 页面可用区域（pt）；为 None 时不限边界。
        """
        self.fonts = _as_chain(fonts)
        self.font = self.fonts[0]  # 字体链的第一个字体
        self.style = style if style is not None else AnnotateStyle()
        self.obstacles: list[list[float]] = [[float(v) for v in rect] for rect in obstacles]
        self.bounds: list[float] | None = [float(v) for v in bounds] if bounds is not None else None
        self.placed: list[PlacedBox] = []

    # region ======== 量宽与查询 ========
    def font_index(self, text: str, font: int | None = None) -> int:
        """
        挑写字要用的字体在链里的序号。

        Args:
            text: 要写的文字。
            font: 指定的序号；为 None 时按文字自动挑。

        Returns:
            序号，从 0 起。

        Raises:
            IndexError: 指定的序号超出字体链的范围时抛出。
        """
        return _pick_font(self.fonts, text, font)

    def font_for(self, text: str, font: int | None = None) -> "pymupdf.Font":
        """
        取写字要用的字体对象，挑法和 :meth:`font_index` 一样。

        Args:
            text: 要写的文字。
            font: 指定的序号；为 None 时按文字自动挑。

        Returns:
            字体对象。
        """
        return self.fonts[self.font_index(text, font)]

    def text_width(self, text: str, font_size: float | None = None, *, font: int | None = None) -> float:
        """
        量一段文字的宽度。

        Args:
            text: 文字。
            font_size: 字号（pt）；为 None 时用样式的起始字号。
            font: 用字体链里的第几个字体量；为 None 时按文字自动挑。

        Returns:
            宽度（pt）。
        """
        measurer = cast(Any, self.font_for(text, font))
        return float(measurer.text_length(text, fontsize=self._size(font_size)))

    def wrap_text(self, text: str, font_size: float | None = None, max_width: float = 1e9, *,
                  rules: WrapRules | None = None) -> list[str]:
        """
        用摆放器的字体和样式断行。

        Args:
            text: 待断行的文字。
            font_size: 字号（pt）；为 None 时用样式的起始字号。
            max_width: 最大行宽（pt）。
            rules: 断行规则；为 None 时用默认规则。

        Returns:
            行列表；空文本返回空列表。
        """
        return wrap_text(text, cast(Any, self.font_for(text)), self._size(font_size), max_width, rules=rules)

    def blocked(self, rect: Sequence[float], *, ignore: Sequence[Sequence[float]] = (), tol: float = 0.3) -> bool:
        """
        判断一个框是否压到了障碍物或已放的译文。

        Args:
            rect: 待检查的框（pt）。
            ignore: 不算障碍的框（通常是译文对应的原文自身），与障碍物四边相差不到 0.5 pt 即视为同一个。
            tol: 判定相交时障碍物向外扩的容差（pt）。

        Returns:
            压到了返回 True。
        """
        for obstacle in self.obstacles:
            if any(_close(obstacle, skip) for skip in ignore):
                continue
            if _intersects(rect, obstacle, tol):
                return True
        return any(_intersects(rect, box.rect, tol) for box in self.placed)

    def within_bounds(self, rect: Sequence[float]) -> bool:
        """
        判断一个框是否完整落在可用区域内（留出样式里的边距）。

        Args:
            rect: 待检查的框（pt）。

        Returns:
            在区域内返回 True；没设可用区域时恒为 True。
        """
        if self.bounds is None:
            return True
        margin = self.style.margin
        return (rect[0] >= self.bounds[0] + margin and rect[1] >= self.bounds[1] + margin
                and rect[2] <= self.bounds[2] - margin and rect[3] <= self.bounds[3] - margin)

    def add(self, box: PlacedBox) -> None:
        """
        登记一块摆好的译文，之后的避让会把它算作障碍。

        Args:
            box: 摆好的译文。
        """
        self.placed.append(box)

    def add_obstacles(self, rects: Iterable[Sequence[float]]) -> None:
        """
        追加障碍物。

        Args:
            rects: 障碍物框（pt）。
        """
        self.obstacles.extend([float(v) for v in rect] for rect in rects)

    def report(self) -> list[dict[str, Any]]:
        """
        汇总已登记的译文。

        Returns:
            每块译文一个字典，见 :meth:`PlacedBox.as_dict`。
        """
        return [box.as_dict() for box in self.placed]
    # endregion

    # region ======== 摆放 ========
    def below(
        self,
        text: str,
        anchor: Sequence[float],
        *,
        gap: float = 1.6,
        x: float | None = None,
        max_width: float | None = None,
        bottom: float | None = None,
        centered: bool = False,
        font_size: float | None = None,
        min_font_size: float | None = None,
        font: int | None = None,
    ) -> PlacedBox | None:
        """
        译文放在原文正下方，可多行，放不下时逐级缩小字号。

        Args:
            text: 译文。
            anchor: 原文框 ``[x0, y0, x1, y1]``（pt）。
            gap: 译文顶边与原文底边的间距（pt）。
            x: 译文左边界（pt）；为 None 时与原文左对齐。
            max_width: 折行宽度（pt）；为 None 时从译文左边界到可用区域右缘。
            bottom: 译文底边上限（pt）；为 None 时只受可用区域约束。
            centered: 是否以原文的水平中心为中心。按排出来的实际宽度算，短译文不会偏到一边；原文很窄、译文比它宽时用。
                贴到页面边上会往里收。``x`` 给了值时不起作用。
            font_size: 起始字号（pt）；为 None 时用样式默认值。
            min_font_size: 字号下限（pt）；为 None 时用样式默认值。
            font: 用字体链里的第几个字体；为 None 时按文字自动挑。

        Returns:
            摆好的译文；压到障碍或超出边界返回 None。
        """
        left = anchor[0] if x is None else x
        center = None if x is not None or not centered else (anchor[0] + anchor[2]) / 2
        return self._block(text, left, anchor[3] + gap, max_width, bottom, font_size, min_font_size, [anchor], "below",
                           center=center, font=font)

    def above(
        self,
        text: str,
        anchor: Sequence[float],
        *,
        gap: float = 1.6,
        x: float | None = None,
        max_width: float | None = None,
        top: float | None = None,
        centered: bool = False,
        font_size: float | None = None,
        min_font_size: float | None = None,
        font: int | None = None,
    ) -> PlacedBox | None:
        """
        译文放在原文正上方，可多行，放不下时逐级缩小字号；译文的底边贴着原文的顶边。

        原文在页面最底下（页脚、页码）、下方没有地方时用。

        Args:
            text: 译文。
            anchor: 原文框 ``[x0, y0, x1, y1]``（pt）。
            gap: 译文底边与原文顶边的间距（pt）。
            x: 译文左边界（pt）；为 None 时与原文左对齐。
            max_width: 折行宽度（pt）；为 None 时从译文左边界到可用区域右缘。
            top: 译文顶边下限（pt）；为 None 时只受可用区域约束。
            centered: 是否以原文的水平中心为中心，含义同 :meth:`below`。
            font_size: 起始字号（pt）；为 None 时用样式默认值。
            min_font_size: 字号下限（pt）；为 None 时用样式默认值。
            font: 用字体链里的第几个字体；为 None 时按文字自动挑。

        Returns:
            摆好的译文；压到障碍或超出边界返回 None。
        """
        left = anchor[0] if x is None else x
        width = self._limit(None, 2) - left if max_width is None else max_width
        if width <= 0:
            return None
        center = None if x is not None or not centered else (anchor[0] + anchor[2]) / 2
        chosen = self.font_index(text, font)
        for size in self._ladder(font_size, min_font_size):
            lines = wrap_text(text, cast(Any, self.fonts[chosen]), size, width)
            if not lines:
                return None
            height = size * 1.10 + size * self.style.line_height * (len(lines) - 1) + self.style.chip_pad[3]
            box = self._paragraph(lines, self._start(left, lines, size, center, chosen), anchor[1] - gap - height, size, "above",
                                  font=chosen)
            if (top is None or box.rect[1] >= top) and self.within_bounds(box.rect) and not self.blocked(box.rect, ignore=[anchor]):
                return box
        return None

    def right(
        self,
        text: str,
        anchor: Sequence[float],
        *,
        gap: float = 3.0,
        right_limit: float | None = None,
        font_size: float | None = None,
        min_font_size: float | None = None,
        font: int | None = None,
    ) -> PlacedBox | None:
        """
        译文单行贴在原文右侧同一行，放不下时逐级缩小字号，不折行。

        Args:
            text: 译文。
            anchor: 原文框 ``[x0, y0, x1, y1]``（pt）。
            gap: 译文左缘与原文右缘的间距（pt）。
            right_limit: 译文右缘上限（pt）；为 None 时取可用区域右缘。
            font_size: 起始字号（pt）；为 None 时用样式默认值。
            min_font_size: 字号下限（pt）；为 None 时用样式默认值。
            font: 用字体链里的第几个字体；为 None 时按文字自动挑。

        Returns:
            摆好的译文；压到障碍或超出边界返回 None。
        """
        left, center_y = anchor[2] + gap, (anchor[1] + anchor[3]) / 2
        limit = self._limit(right_limit, 2)
        for size in self._ladder(font_size, min_font_size):
            baseline = center_y + size * 0.36
            box = self._single_line(text, left, baseline, size, "right", font=font)
            if box.rect[2] <= limit and self.within_bounds(box.rect) and not self.blocked(box.rect, ignore=[anchor]):
                return box
        return None

    def area(
        self,
        text: str,
        origin: Sequence[float],
        max_width: float,
        *,
        bottom: float | None = None,
        font_size: float | None = None,
        min_font_size: float | None = None,
        ignore_obstacles: bool = False,
        font: int | None = None,
    ) -> PlacedBox | None:
        """
        译文排进指定区域：从左上角起点开始、按给定宽度折行，放不下时逐级缩小字号。

        适合长句子：由调用方指定放在哪块空白里。

        Args:
            text: 译文。
            origin: 区域左上角 ``[x, y]``（pt）。
            max_width: 折行宽度（pt）。
            bottom: 译文底边上限（pt）；为 None 时只受可用区域约束。
            font_size: 起始字号（pt）；为 None 时用样式默认值。
            min_font_size: 字号下限（pt）；为 None 时用样式默认值。
            ignore_obstacles: 是否跳过避让检查；调用方确信区域是空白时用。
            font: 用字体链里的第几个字体；为 None 时按文字自动挑。

        Returns:
            摆好的译文；压到障碍或超出边界返回 None。
        """
        return self._block(text, origin[0], origin[1], max_width, bottom, font_size, min_font_size, (), "area",
                           ignore_obstacles=ignore_obstacles, font=font)

    def explicit(
        self,
        text: str,
        x: float,
        baseline: float,
        *,
        font_size: float | None = None,
        angle: float = 0.0,
        vertical: bool = False,
        font: int | None = None,
    ) -> PlacedBox:
        """
        译文按绝对坐标落位，不折行、不避让，也不垫底衬；位置、方向由调用方全权负责。

        Args:
            text: 译文；``\\n`` 分的多行按行距顺排。
            x: 第一行基线起点的横坐标（pt）。
            baseline: 第一行基线起点的纵坐标（pt）。
            font_size: 字号（pt）；为 None 时用样式默认值。
            angle: 基线方向角（度）。0 是从左到右，90 是从上到下，-90 是从下到上，可以取任意角度；
                要跟着倾斜的原文走，取它的 ``dir`` 用 ``atan2`` 算出来即可。多行时沿基线的垂直方向顺排。
            vertical: 是否竖排：一个字占一行，自上而下；空白字符不占位。不能和 ``angle`` 同时用。
            font: 用字体链里的第几个字体；为 None 时按文字自动挑。

        Returns:
            摆好的译文；``rect`` 是转过之后的外接矩形。

        Raises:
            ValueError: ``vertical`` 和 ``angle`` 同时给了时抛出。
        """
        if vertical and angle:
            raise ValueError("vertical 和 angle 只能选一个：竖排的字本来就是正的")
        size = self._size(font_size)
        chosen = self.font_index(str(text), font)
        pitch = size * self.style.line_height
        if vertical:
            chars = [char for char in str(text) if not char.isspace()]
            lines = [(x, baseline + i * pitch, char, size) for i, char in enumerate(chars)]
            width = max((self.text_width(char, size, font=chosen) for char in chars), default=0.0)
            rect = [x, baseline - size * 0.88, x + width, baseline + pitch * max(len(chars) - 1, 0) + size * 0.22]
            return PlacedBox(rect, lines, text, size, "explicit", chip=False, font=chosen)
        rows = str(text).split("\n")
        rad = math.radians(angle)
        step = (-math.sin(rad) * pitch, math.cos(rad) * pitch)  # 下一行相对这一行的位移
        lines = [(x + i * step[0], baseline + i * step[1], row, size) for i, row in enumerate(rows)]
        frames = [_rotated_rect(line[0], line[1], self.text_width(line[2], size, font=chosen), size, angle) for line in lines]
        rect = [min(f[0] for f in frames), min(f[1] for f in frames), max(f[2] for f in frames), max(f[3] for f in frames)]
        return PlacedBox(rect, lines, text, size, "explicit", chip=False, font=chosen, angle=angle)

    def centered(self, text: str, cx: float, baseline: float, *, font_size: float | None = None,
                 font: int | None = None) -> PlacedBox:
        """
        译文单行以 ``cx`` 为中心水平居中落在指定基线上，不折行、不避让。

        Args:
            text: 译文。
            cx: 水平中心点（pt）。
            baseline: 基线 y（pt）。
            font_size: 字号（pt）；为 None 时用样式默认值。
            font: 用字体链里的第几个字体；为 None 时按文字自动挑。

        Returns:
            摆好的译文。
        """
        size = self._size(font_size)
        left = cx - self.text_width(text, size, font=font) / 2
        return self._single_line(text, left, baseline, size, "centered", font=font)

    def auto(
        self,
        text: str,
        anchor: Sequence[float],
        *,
        cell: Sequence[float] | None = None,
        try_right: bool = True,
        try_inside: bool = True,
        allow_overflow: bool = True,
        gap: float = 1.5,
        inset: float = 1.4,
        bottom_inset: float = 0.5,
        right_gap: float = 2.6,
        single_line_factor: float = 1.95,
        soft: Sequence[Sequence[float]] = (),
        max_cover: float = 0.35,
        tight_min_font: float | None = None,
        tight_gap: float = 0.8,
        spill: float = 0.0,
        cross: Sequence[Sequence[float]] = (),
        ink: Ink | None = None,
        force: bool = False,
        light: Sequence[Sequence[float]] = (),
        font_size: float | None = None,
        min_font_size: float | None = None,
        font: int | None = None,
    ) -> PlacedBox | None:
        """
        表格格子的自动找位：依次试"同格原文正下方""同格原文右侧""格内贴着原文的空位""压住格内图片的一条"
        "紧贴原文的上、下方""向格下溢出"；``force`` 时最后还有"硬塞"。

        Args:
            text: 译文。
            anchor: 原文框 ``[x0, y0, x1, y1]``（pt）。
            cell: 格子边界 ``[x0, y0, x1, y1]``（pt）；为 None 时把可用区域当格子。
            try_right: 原文是单行时是否尝试放在右侧。
            try_inside: 前两种都放不下时，是否在格子里另找空位：原文下方被图片占着时放到图片下面、原文上方这类
                贴着原文的空当。译文不出格，读的人不会认错是哪一格的。
            allow_overflow: 以上都放不下时，是否允许译文溢出到格子下方（可能贴近下一行）。
            gap: 下方方案里译文与原文的间距（pt）。
            inset: 译文与格右缘的间距（pt）；比底衬的外扩加一点余量还小的话，按后者算，免得底衬压到格线。
            bottom_inset: 下方方案里译文与格底的间距（pt）；同样不会小于底衬的外扩加余量。
            right_gap: 右侧方案里译文与原文的间距（pt）。
            single_line_factor: 判定"原文是单行"的阈值：原文框高不超过起始字号乘以它。
            soft: 可以让位的东西（格子里的色块、小图）。前面的招都不用压它们；格子里实在没有空位时，
                允许译文压住它上面或下面的一条。
            max_cover: 最多让译文盖住 ``soft`` 里每样东西多大比例（按面积）。盖不住这么少的，还是放不下。0 表示一点都不能盖。
            tight_min_font: "紧贴原文的上、下方"这一招的字号下限（pt）；为 None 时和 ``min_font_size`` 一样。
                表头这种上下只剩几 pt 的格子，英文和中文都要在，只能让中文更小一点。
            tight_gap: 这一招里底衬与原文的间距（pt），比 ``gap`` 小。
            spill: 这一招里底衬最多伸出自己格子的边线多少（pt），默认 0：和平时一样不碰格线。
                给 3 就是最多压过格线 3pt，这时底衬改成不透明的，把格线盖住一小截。
            cross: 底衬伸到格线上时允许压过去的障碍，通常是这一格上、下边的格线；别的障碍（下一行的文字、图片）照旧不能压。
            ink: 原文实际字迹的外框 ``[x0, y0, x1, y1]``（pt）；为 None 时当字迹和 ``anchor`` 一样大。
                字框里没字的那一截（字母下面留给 g、j、p 的那一截、字母顶上的那一截）"紧贴原文的上、下方"这一招可以让给译文。
                也可以给一个量字迹的函数：轮到这一招才调用，前面的招放得下就不用量；它返回 None 当字迹和 ``anchor`` 一样大。
            force: 以上都放不下时是否硬塞：译文贴着原文的上、下方摆，允许压住别的障碍，挑压住得最少的（见 :meth:`_force`）。
                要配合 ``allow_overflow``。硬塞的 ``strategy`` 是 ``forced``，调用方好在报告里点出来。
            light: 压了也不要紧的障碍（表格线），硬塞时几乎不计。
            font_size: 起始字号（pt）；为 None 时用样式默认值。
            min_font_size: 字号下限（pt）；为 None 时用样式默认值。
            font: 用字体链里的第几个字体；为 None 时按文字自动挑。

        Returns:
            摆好的译文，``strategy`` 记录用了哪一招；全放不下返回 None。
        """
        frame = [float(v) for v in cell] if cell is not None else self._frame()
        start = self._size(font_size)
        floor = self.style.min_font_size if min_font_size is None else min_font_size
        if frame is not None:
            pad = self.style.chip_pad
            reach = max(inset, pad[2] + _LINE_CLEAR)                  # 右缘留给格线的余量
            left = max(anchor[0], frame[0] + pad[0] + _LINE_CLEAR)   # 底衬离格线留一点：原文紧贴左边线时译文往右挪
            box = self._block(text, left, anchor[3] + gap, frame[2] - reach - left, frame[3] - max(bottom_inset, pad[3] + _LINE_CLEAR),
                              start, floor, [anchor], "below", font=font)
            if box is not None:
                return box
            if try_right and anchor[3] - anchor[1] <= start * single_line_factor:
                box = self.right(text, anchor, gap=right_gap, right_limit=frame[2] - reach, min_font_size=floor, font=font)
                if box is not None:
                    return box
            if try_inside:
                box = self._inside(text, anchor, frame, start, floor, gap, soft=soft, max_cover=max_cover, font=font)
                if box is not None:
                    return box
            box = self._tight(text, anchor, frame, start, floor if tight_min_font is None else tight_min_font,
                              gap=tight_gap, spill=spill, cross=cross, ink=ink, inset=inset, font=font)
            if box is not None:
                return box
        if not allow_overflow:
            return None
        width = frame[2] - inset - anchor[0] if frame is not None else None
        box = self._block(text, anchor[0], anchor[3] + gap, width, None, start, floor, [anchor], "outbelow", font=font)
        if box is not None or not force:
            return box
        return self._force(text, anchor, frame, start, floor if tight_min_font is None else tight_min_font,
                           gap=tight_gap, ink=ink, inset=inset, soft=soft, light=light, font=font)

    def _inside(
        self, text: str, anchor: Sequence[float], frame: Sequence[float], font_size: float, min_font_size: float, gap: float, *,
        soft: Sequence[Sequence[float]], max_cover: float, font: int | None,
    ) -> PlacedBox | None:
        """
        格内找空位：在格子里挑一个放得下、又贴着原文的位置（贴格顶、贴格底、原文上方、格内图片的下面或上面）。

        分两轮：第一轮什么都不压；实在没有空位，第二轮允许压住 ``soft`` 里的图片一条（每样盖住的比例不超过
        ``max_cover``）。两轮都是离原文越近越好，一样近挑盖得最少的：原文在上、图片在下的格子，译文贴着原文压在图片的
        上沿；盖不住这么多再退到图片的下沿、格底。只试这几排位置，不来回扫格子：格子小、里面的东西少，够用了。
        只认贴着原文的位置——正上方、正下方、右侧、右上角；左边的、右下角的不要，那样读着像旁边、下一行的东西，不如收进右栏。

        Args:
            text: 译文。
            anchor: 原文框 ``[x0, y0, x1, y1]``（pt）；译文不压它。
            frame: 格子边界 ``[x0, y0, x1, y1]``（pt）。
            font_size: 起始字号（pt）。
            min_font_size: 字号下限（pt）。
            gap: 译文与原文、图片的间距（pt）。
            soft: 可以让位的图片 ``[x0, y0, x1, y1]``；它们也算障碍，只是第二轮可以压一条。
            max_cover: 每样图片最多让译文盖住多大比例（按面积）。
            font: 用字体链里的第几个字体；为 None 时按文字自动挑。

        Returns:
            摆好的译文；都没有空位返回 None。
        """
        pad = self.style.chip_pad
        chosen = self.font_index(text, font)
        things = [o for o in [*self.obstacles, *soft] if o[3] - o[1] > 1.5 and _intersects(o, frame, gap)]   # 格子里成块的东西
        for cover in (False, True):
            if cover and (not soft or max_cover <= 0):
                break
            skip = [anchor, *soft] if cover else [anchor]
            for size in self._ladder(font_size, min_font_size):
                pitch = size * self.style.line_height
                lines = wrap_text(text, cast(Any, self.fonts[chosen]), size,
                                  frame[2] - frame[0] - pad[0] - pad[2] - 2 * _LINE_CLEAR)
                if not lines:
                    return None
                need_w = max(self.text_width(line, size, font=chosen) for line in lines) + pad[0] + pad[2]
                need_h = size * 1.10 + pitch * (len(lines) - 1) + pad[1] + pad[3]
                xs = sorted({frame[0] + pad[0] + _LINE_CLEAR, anchor[0] - pad[0], frame[2] - pad[2] - _LINE_CLEAR - need_w})
                ys = sorted({frame[1] + pad[1] + _LINE_CLEAR, anchor[1] - gap - need_h, anchor[3] + gap - pad[1],
                             frame[3] - pad[3] - _LINE_CLEAR - need_h}
                            | {o[3] + gap - pad[1] for o in things} | {o[1] - gap - need_h for o in things}
                            | {s[1] - pad[1] for s in soft} | {s[3] - need_h + pad[3] for s in soft})
                best: tuple[tuple[float, float, float], list[float]] | None = None
                for top in ys:
                    for left in xs:
                        rect = [left, top, left + need_w, top + need_h]
                        inside = (frame[0] + _LINE_CLEAR <= rect[0] and rect[2] <= frame[2] - _LINE_CLEAR
                                  and frame[1] + _LINE_CLEAR <= rect[1] and rect[3] <= frame[3] - _LINE_CLEAR)
                        if not inside or _intersects(rect, anchor, 0.3) or self.blocked(rect, ignore=skip):
                            continue
                        hidden = [_overlap(rect, s) for s in soft]
                        if not cover and any(hidden):
                            continue                              # 第一轮：图片一点都不能压
                        if any(h > max_cover * (s[2] - s[0]) * (s[3] - s[1]) for s, h in zip(soft, hidden, strict=True)):
                            continue                              # 要盖住太多了
                        side = "right" if rect[0] >= anchor[2] - 0.3 else "left" if rect[2] <= anchor[0] + 0.3 else ""
                        level = "below" if rect[1] >= anchor[3] - 0.3 else "above" if rect[3] <= anchor[1] + 0.3 else ""
                        if side == "left" or (side == "right" and level == "below"):
                            continue                              # 左边的、右下角的位置不要：读着像旁边、下一行的东西
                        # 先看贴不贴着原文，一样近看盖住图片多少（盖得一样的两个位置只差小数的尾巴，按一样算），再看字和原文左边缘齐不齐
                        score = (_apart(rect, anchor), round(sum(hidden), 3), abs(rect[0] + pad[0] - anchor[0]))
                        if best is None or score < best[0]:
                            best = (score, rect)
                if best is not None:
                    return self._paragraph(lines, best[1][0] + pad[0], best[1][1] + pad[1], size,
                                          "cover" if cover else "inside", font=chosen)
        return None

    def _tight(
        self, text: str, anchor: Sequence[float], frame: Sequence[float], font_size: float, min_font_size: float, *,
        gap: float, spill: float, cross: Sequence[Sequence[float]], ink: Ink | None, inset: float,
        font: int | None,
    ) -> PlacedBox | None:
        """
        紧贴原文的下方、上方：底衬和原文只隔 ``gap``，字号可以缩到 ``min_font_size``；``spill`` 大于 0 时底衬可以伸出格子边线。

        表头这种文字上下居中、上下只剩几 pt 的格子用：正下方、右侧、格内空位都放不下，可英文和中文都得在，那就挤一点。
        先试下方，这一侧放不下再试上方。``spill`` 是 0 时和平时一样不碰格线；大了，底衬伸到格线上时改成不透明的，
        格线从字后面透出来就看不清了。``cross`` 里的障碍允许压（自己格子上、下边的格线），别的照旧不能压：
        下一行的文字、图片顶着格线的话，这一侧就不放。
        间距从 ``ink``（原文实际字迹的外框）留，不给就是 ``anchor``：字框里没字的那一截（字母下面留给 g、j、p 的那一截）
        空着也是空着，让给译文。避让照旧整个 ``anchor`` 都不算障碍。

        Args:
            text: 译文。
            anchor: 原文框 ``[x0, y0, x1, y1]``（pt）。
            frame: 格子边界 ``[x0, y0, x1, y1]``（pt）。
            font_size: 起始字号（pt）。
            min_font_size: 字号下限（pt）。
            gap: 底衬与原文的间距（pt）。
            spill: 底衬最多伸出格子边线多少（pt）；0 是不碰格线。
            cross: 允许压过去的障碍框。
            ink: 原文字迹的外框，或者量字迹的函数（见 :data:`Ink`）；为 None 时当字迹和 ``anchor`` 一样大。
            inset: 译文与格右缘的间距（pt）。
            font: 用字体链里的第几个字体；为 None 时按文字自动挑。

        Returns:
            摆好的译文，``strategy`` 是 ``below`` 或 ``above``，伸出格线的 ``spill`` 大于 0；放不下返回 None。
        """
        pad = self.style.chip_pad
        chosen = self.font_index(text, font)
        reach = max(inset, pad[2] + _LINE_CLEAR)
        left = max(anchor[0], frame[0] + pad[0] + _LINE_CLEAR)
        room = frame[2] - reach - left
        seen = _ink_box(ink, anchor)                                     # 留间距时认的字迹
        for size in self._ladder(font_size, min_font_size):
            lines = wrap_text(text, cast(Any, self.fonts[chosen]), size, room - pad[0] - pad[2])
            if not lines:
                return None
            need_w = max(self.text_width(line, size, font=chosen) for line in lines) + pad[0] + pad[2]
            need_h = size * 1.10 + size * self.style.line_height * (len(lines) - 1) + pad[1] + pad[3]
            if need_w > room:
                continue                                              # 太宽，再缩一号
            under = seen[3] + gap                                     # 下方：底衬的顶边
            over = seen[1] - gap - need_h                             # 上方：底衬的顶边
            edge = spill if spill > 0 else -_LINE_CLEAR               # 底衬伸出格线的上限：不给就是平时的余量
            for top, beyond, side in ((under, under + need_h - frame[3], "below"), (over, frame[1] - over, "above")):
                if beyond > edge:
                    continue                                          # 伸出格线太多了
                rect = [left, top, left + need_w, top + need_h]
                if self.blocked(rect, ignore=[anchor, *cross]):
                    continue                                          # 下一行（上一行）的文字、图片顶着格线，这一侧不放
                box = self._paragraph(lines, left + pad[0], top + pad[1], size, side, font=chosen)
                if beyond > -_LINE_CLEAR:                             # 底衬碰到了格线：改成不透明，把格线盖住
                    box.spill, box.chip_opacity = max(0.0, beyond), 1.0
                return box
        return None

    def _force(
        self, text: str, anchor: Sequence[float], frame: Sequence[float] | None, font_size: float, min_font_size: float, *,
        gap: float, ink: Ink | None, inset: float, soft: Sequence[Sequence[float]],
        light: Sequence[Sequence[float]], font: int | None,
    ) -> PlacedBox | None:
        """
        硬塞：前面的招都放不下时，译文贴着原文的下方（或上方）摆，允许压住别的障碍，几个候选里挑压住得最少的。

        候选是各个字号、折行或不折行，位置有原文的下方、上方、右侧（和原文顶边对齐）。压住文字按面积算，压住已放的译文
        算两倍——两句译文叠在一起两句都读不成；压住 ``soft`` 里的图片只算四分之一，压住 ``light`` 里的表格线几乎不算；
        字号每小 1pt 也算压住了 0.3 pt² 的字——压得住的东西一样多时取字号大的。
        字本身压到别的字、已放译文的，不垫底衬、字加白边：底衬会把底下的原文盖住，读的人就少了一句。
        只压到格线的底衬是不透明的。译文自己的原文框永远不压。

        Args:
            text: 译文。
            anchor: 原文框 ``[x0, y0, x1, y1]``（pt）。
            frame: 格子边界 ``[x0, y0, x1, y1]``（pt）；为 None 时不限宽度。
            font_size: 起始字号（pt）。
            min_font_size: 字号下限（pt）。
            gap: 译文与原文字迹的间距（pt）。
            ink: 原文字迹的外框，或者量字迹的函数（见 :data:`Ink`）；为 None 时当字迹和 ``anchor`` 一样大。
            inset: 译文与格右缘的间距（pt）。
            soft: 压了也不要紧的图片。
            light: 压了也不要紧的表格线。
            font: 用字体链里的第几个字体；为 None 时按文字自动挑。

        Returns:
            硬塞好的译文，``strategy`` 是 ``forced``；译文是空的返回 None。
        """
        pad = self.style.chip_pad
        chosen = self.font_index(text, font)
        reach = max(inset, pad[2] + _LINE_CLEAR)
        left = anchor[0] if frame is None else max(anchor[0], frame[0] + pad[0] + _LINE_CLEAR)
        room = math.inf if frame is None else frame[2] - reach - left
        beside, beside_room = anchor[2] + gap, (math.inf if frame is None else frame[2] - reach - anchor[2] - gap)
        spots = [(left, room, False)]                                    # (左边, 折行宽度, 是不是原文右侧)
        if beside_room >= 2 * min_font_size:                             # 右侧放得下两个字以上才当候选：上下都被占着的时候那儿常常是空的
            spots.append((beside, beside_room, True))
        seen = _ink_box(ink, anchor)                        # 留间距时认的字迹，不给就是外框
        free = [anchor, *soft, *light]
        weights: list[tuple[Sequence[float], float]] = [(o, 1.0) for o in self.obstacles if not any(_close(o, skip) for skip in free)]
        weights += [(s, 0.25) for s in soft] + [(o, 0.02) for o in light] + [(box.rect, 2.0) for box in self.placed]
        best: tuple[float, PlacedBox, list[float]] | None = None
        for size in self._ladder(font_size, min_font_size):
            for x, width, at_side in spots:
                variants = [wrap_text(text, cast(Any, self.fonts[chosen]), size, width - pad[0] - pad[2])]
                if not variants[0]:
                    return None
                if len(variants[0]) > 1:
                    variants.append([text.replace("\n", " ")])         # 不折行、伸到格子右边的：往往比一摞行压住的东西少
                for lines in variants:
                    need_w = max(self.text_width(line, size, font=chosen) for line in lines) + pad[0] + pad[2]
                    need_h = size * 1.10 + size * self.style.line_height * (len(lines) - 1) + pad[1] + pad[3]
                    for top in (anchor[1],) if at_side else (seen[3] + gap, seen[1] - gap - need_h):   # 右侧的和原文顶边对齐
                        rect = [x, top, x + need_w, top + need_h]
                        if self.bounds is not None and not self.within_bounds(rect):
                            continue                                          # 出了页面可用范围的不要：字写到页外就没了
                        cost = (sum(weight * _overlap(rect, other) for other, weight in weights)
                                + 0.3 * (self._size(font_size) - size))       # 字每小 1pt，算压住了 0.3 pt² 的字
                        if best is None or cost < best[0]:
                            best = (cost, self._paragraph(lines, x + pad[0], top + pad[1], size, "forced", font=chosen), rect)
        if best is None:
            return None
        _, box, rect = best
        glyphs = [rect[0] + pad[0], rect[1] + pad[1], rect[2] - pad[2], rect[3] - pad[3]]      # 不含底衬外扩的字的外框
        if any(_overlap(glyphs, other) > 0 for other, weight in weights if weight >= 1.0):
            box.chip, box.halo = False, max(self.style.halo, box.font_size * 0.08)   # 字压到了别的字：不垫底衬，字加白边
        elif any(_overlap(rect, other) > 0 for other in light):
            box.chip_opacity = 1.0                                                  # 只压到格线：底衬不透明，格线别从字后面透出来
        if frame is not None:
            box.spill = max(0.0, frame[0] - rect[0], frame[1] - rect[1], rect[2] - frame[2], rect[3] - frame[3])
        return box

    def stack(
        self,
        entries: Sequence[tuple[str, float] | tuple[str, float, float | None]],
        region: Sequence[float],
        *,
        gap: float = 4.0,
        pad: float = 4.0,
        font_size: float | None = None,
        min_font_size: float | None = None,
        font: int | None = None,
    ) -> list[PlacedBox | None]:
        """
        把多条译文自上而下排进一个区域，每条尽量贴近自己原文的纵向位置。

        用来把放不进原位的译文收进右栏。后一条不会压到前一条。

        Args:
            entries: ``(译文, 锚点 y)`` 序列；锚点 y 是对应原文的纵坐标（pt）。
                也可写成 ``(译文, 锚点 y, 起始字号)`` 让这一条用自己的字号，第三项为 None 时用 ``font_size``。
            region: 可用区域 ``[x0, y0, x1, y1]``（pt）。
            gap: 相邻两条的最小间距（pt）。
            pad: 区域内边距（pt）。
            font_size: 起始字号（pt）；为 None 时用样式默认值。
            min_font_size: 字号下限（pt）；为 None 时用样式默认值。
            font: 用字体链里的第几个字体；为 None 时按文字自动挑。

        Returns:
            与 ``entries`` 一一对应的结果；区域装不下的那条为 None。
        """
        cursor = region[1] + pad
        results: list[PlacedBox | None] = []
        for entry in entries:
            text, anchor_y = entry[0], entry[1]
            size = font_size if len(entry) < 3 or entry[2] is None else entry[2]
            box = self._block(text, region[0] + pad, max(cursor, anchor_y), region[2] - region[0] - pad * 2,
                              region[3] - pad, size, min_font_size, (), "stack", font=font)
            results.append(box)
            if box is not None:
                cursor = box.rect[3] + gap
        return results
    # endregion

    # region ======== 内部工具 ========
    def _block(
        self,
        text: str,
        left: float,
        top: float,
        max_width: float | None,
        bottom: float | None,
        font_size: float | None,
        min_font_size: float | None,
        ignore: Sequence[Sequence[float]],
        strategy: str,
        *,
        ignore_obstacles: bool = False,
        font: int | None = None,
        center: float | None = None,
    ) -> PlacedBox | None:
        """
        从 ``(left, top)`` 起排一段可折行的译文，字号逐级缩小，取第一个放得下的。

        Args:
            text: 译文。
            left: 左边界（pt）。
            top: 顶边（pt）。
            max_width: 折行宽度（pt）；为 None 时从左边界到可用区域右缘（没设可用区域则不限）。
            bottom: 底边上限（pt）；为 None 不限。
            font_size: 起始字号（pt）；为 None 时用样式默认值。
            min_font_size: 字号下限（pt）；为 None 时用样式默认值。
            ignore: 避让时不算障碍的框。
            strategy: 记到结果里的摆放方式名。
            ignore_obstacles: 是否跳过避让检查。
            font: 用字体链里的第几个字体；为 None 时按文字自动挑。
            center: 给了就以这个横坐标为中心（见 :meth:`_start`）。

        Returns:
            摆好的译文；没有一种字号放得下返回 None。
        """
        if max_width is None:
            reach = self._limit(None, 2) - self.style.margin if self.bounds is not None else 1e9
            max_width = reach - left
        if max_width <= 0:
            return None
        chosen = self.font_index(text, font)
        for size in self._ladder(font_size, min_font_size):
            lines = wrap_text(text, cast(Any, self.fonts[chosen]), size, max_width)
            if not lines:
                return None
            box = self._paragraph(lines, self._start(left, lines, size, center, chosen), top, size, strategy, font=chosen)
            fits = (bottom is None or box.rect[3] <= bottom) and self.within_bounds(box.rect)
            if fits and (ignore_obstacles or not self.blocked(box.rect, ignore=ignore)):
                return box
        return None

    def _start(self, left: float, lines: Sequence[str], size: float, center: float | None, font: int) -> float:
        """
        译文左边界：给了 ``center`` 就按排出来的实际宽度以它为中心，贴到页面边上时往里收；没给就用 ``left``。

        Args:
            left: 不居中时的左边界（pt）。
            lines: 排好的几行。
            size: 字号（pt）。
            center: 中心的横坐标（pt）；为 None 不居中。
            font: 用字体链里的第几个字体。

        Returns:
            译文左边界（pt）。
        """
        if center is None:
            return left
        span = max(self.text_width(line, size, font=font) for line in lines)
        at = center - span / 2
        if self.bounds is not None:
            pad = self.style.chip_pad
            at = min(max(at, self.bounds[0] + self.style.margin + pad[0]), self._limit(None, 2) - span - pad[2])
        return at

    def _paragraph(self, lines: Sequence[str], left: float, top: float, size: float, strategy: str,
                   font: int = 0) -> PlacedBox:
        """
        把已断行的几行文字排成一块，算出每行基线与外框。

        Args:
            lines: 已断行的行。
            left: 左边界（pt）。
            top: 顶边（pt）。
            size: 字号（pt）。
            strategy: 摆放方式名。
            font: 用字体链里的第几个字体。

        Returns:
            摆好的译文。
        """
        pitch = size * self.style.line_height
        placed = [(left, top + size * 0.88 + i * pitch, line, size) for i, line in enumerate(lines)]
        width = max(self.text_width(line, size, font=font) for line in lines)
        height = size * 0.88 + pitch * (len(lines) - 1) + size * 0.22
        return PlacedBox(self._padded([left, top, left + width, top + height]), placed, "\n".join(lines), size,
                         strategy, font=font)

    def _single_line(self, text: str, left: float, baseline: float, size: float, strategy: str,
                     font: int | None = None) -> PlacedBox:
        """
        排一行不折行的文字。

        Args:
            text: 文字。
            left: 左边界（pt）。
            baseline: 基线 y（pt）。
            size: 字号（pt）。
            strategy: 摆放方式名。
            font: 用字体链里的第几个字体；为 None 时按文字自动挑。

        Returns:
            摆好的译文。
        """
        chosen = self.font_index(text, font)
        rect = self._padded([left, baseline - size * 0.88, left + self.text_width(text, size, font=chosen), baseline + size * 0.22])
        return PlacedBox(rect, [(left, baseline, text, size)], text, size, strategy, font=chosen)

    def _padded(self, rect: Sequence[float]) -> list[float]:
        """
        给文字外框垫上底衬的外扩。

        Args:
            rect: 文字外框（pt）。

        Returns:
            底衬外框（pt）。
        """
        pad = self.style.chip_pad
        return [rect[0] - pad[0], rect[1] - pad[1], rect[2] + pad[2], rect[3] + pad[3]]

    def _size(self, font_size: float | None) -> float:
        """
        取实际字号：给了就用给的，没给用样式的起始字号。

        Args:
            font_size: 字号（pt），可为 None。

        Returns:
            字号（pt）。
        """
        return self.style.font_size if font_size is None else font_size

    def _ladder(self, font_size: float | None, min_font_size: float | None) -> list[float]:
        """
        取本次摆放的字号序列。

        Args:
            font_size: 起始字号（pt）；为 None 时用样式默认值。
            min_font_size: 字号下限（pt）；为 None 时用样式默认值。

        Returns:
            从起始字号递减到下限的字号列表。
        """
        return _font_ladder(self._size(font_size), self.style.min_font_size if min_font_size is None else min_font_size,
                            self.style.font_step)

    def _limit(self, limit: float | None, index: int) -> float:
        """
        取某方向的边界：给了就用给的，没给取可用区域对应边（留出边距），没设可用区域则不限。

        Args:
            limit: 显式给的边界（pt），可为 None。
            index: 取可用区域的哪一边：2 为右缘，3 为下缘。

        Returns:
            边界坐标（pt）。
        """
        if limit is not None:
            return limit
        return self.bounds[index] - self.style.margin if self.bounds is not None else 1e9

    def _frame(self) -> list[float] | None:
        """
        取可用区域留出边距后的框。

        Returns:
            可用框（pt）；没设可用区域返回 None。
        """
        if self.bounds is None:
            return None
        margin = self.style.margin
        return [self.bounds[0] + margin, self.bounds[1] + margin, self.bounds[2] - margin, self.bounds[3] - margin]
    # endregion


# region ======== 字号、矩形与加宽工具 ========
def _font_ladder(start: float, stop: float, step: float) -> list[float]:
    """
    生成从起始字号递减到下限的字号序列，两端都含。

    Args:
        start: 起始字号（pt）。
        stop: 字号下限（pt）。
        step: 步长（pt），不大于 0 时按 1 处理。

    Returns:
        字号列表；下限不低于起始字号时只有起始字号一个。
    """
    step = step if step > 0 else 1.0
    if stop >= start:
        return [start]
    count = math.ceil((start - stop) / step - 1e-9) + 1
    sizes = [round(start - i * step, 4) for i in range(count)]
    sizes[-1] = stop
    return sizes


def _ink_box(ink: Ink | None, anchor: Sequence[float]) -> Sequence[float]:
    """
    取留间距时认的原文字迹外框。

    Args:
        ink: 现成的字迹外框，或者量字迹的函数；为 None 表示没有。
        anchor: 原文框，没有字迹、量不出来时用它。

    Returns:
        字迹外框 ``[x0, y0, x1, y1]``（pt）。
    """
    if ink is None:
        return anchor
    found = ink() if callable(ink) else ink                              # 给的是函数：到这儿才量
    return anchor if found is None else found


def _close(left: Sequence[float], right: Sequence[float], tol: float = 0.5) -> bool:
    """
    判断两个矩形是不是同一个（四边都在容差内）。

    Args:
        left: 矩形 ``[x0, y0, x1, y1]``。
        right: 矩形 ``[x0, y0, x1, y1]``。
        tol: 容差（pt）。

    Returns:
        视为同一个返回 True。
    """
    return all(abs(a - b) <= tol for a, b in zip(left, right))


def _intersects(left: Sequence[float], right: Sequence[float], tol: float = 0.0) -> bool:
    """
    判断两个矩形是否相交；``tol`` 大于 0 时把 ``right`` 四边外扩后再判。

    Args:
        left: 矩形 ``[x0, y0, x1, y1]``。
        right: 矩形 ``[x0, y0, x1, y1]``。
        tol: ``right`` 的外扩量（pt）。

    Returns:
        相交返回 True。
    """
    return (left[0] < right[2] + tol and left[2] > right[0] - tol
            and left[1] < right[3] + tol and left[3] > right[1] - tol)


def _apart(left: Sequence[float], right: Sequence[float]) -> float:
    """
    两个矩形之间的最近距离；有重叠的轴不计距离。

    Args:
        left: 矩形 ``[x0, y0, x1, y1]``。
        right: 矩形 ``[x0, y0, x1, y1]``。

    Returns:
        距离（pt）。
    """
    dx = max(right[0] - left[2], left[0] - right[2], 0.0)
    dy = max(right[1] - left[3], left[1] - right[3], 0.0)
    return math.hypot(dx, dy)


def _overlap(left: Sequence[float], right: Sequence[float]) -> float:
    """
    两个矩形重叠部分的面积。

    Args:
        left: 矩形 ``[x0, y0, x1, y1]``。
        right: 矩形 ``[x0, y0, x1, y1]``。

    Returns:
        重叠面积（pt²），不相交为 0。
    """
    return max(0.0, min(left[2], right[2]) - max(left[0], right[0])) * max(0.0, min(left[3], right[3]) - max(left[1], right[1]))


def _grow_page(page: "pymupdf.Page", side: float) -> None:
    """
    把页面加宽 ``side``，新空白出现在"看起来的"右侧，原有内容在屏幕上的位置不变。

    加宽改的是 mediabox，用的是 PDF 原始坐标。页面带旋转时，显示的右侧对应的是不同的边：
    不转加 x1，转 90° 加 y1，转 180° 减 x0，转 270° 减 y0。
    原来带裁切框（可视范围比 mediabox 小）的页，裁切框按同样的量加宽，可视范围只多出这一栏。

    Args:
        page: 页面对象。
        side: 增加的宽度（pt）。
    """
    fitz = get_pymupdf()
    target: Any = page  # rotation 带未知类型，set_mediabox / set_cropbox 的参数没有注解
    box = fitz.Rect(page.mediabox)  # PDF 原始坐标
    crop = fitz.Rect(page.cropbox)  # x 是原始坐标，y 是从 mediabox 上边往下量
    raw_crop = fitz.Rect(crop.x0, box.y1 - crop.y1, crop.x1, box.y1 - crop.y0)
    grown = _extend_raw(box, target.rotation, side)
    target.set_mediabox(grown)  # 会连带删掉裁切框
    if raw_crop != box:
        raw = _extend_raw(raw_crop, target.rotation, side)
        target.set_cropbox(fitz.Rect(raw.x0, grown.y1 - raw.y1, raw.x1, grown.y1 - raw.y0))


def _extend_raw(box: "pymupdf.Rect", rotation: int, side: float) -> Any:
    """
    把 PDF 原始坐标里的外框朝"显示的右侧"外扩 ``side``。

    Args:
        box: 外框，PDF 原始坐标。
        rotation: 页面旋转角度。
        side: 外扩量（pt）。

    Returns:
        外扩后的外框。
    """
    fitz = get_pymupdf()
    # (左, 下, 右, 上) 各边的外扩量：不转加右边，转 90° 加上边，转 180° 减左边，转 270° 减下边
    left, bottom, right, top = {90: (0, 0, 0, side), 180: (-side, 0, 0, 0), 270: (0, -side, 0, 0)}.get(
        rotation, (0, 0, side, 0)
    )
    raw: Any = box  # Rect 的 x0 / y0 / x1 / y1 带未知类型
    return fitz.Rect(raw.x0 + left, raw.y0 + bottom, raw.x1 + right, raw.y1 + top)
# endregion


# region ======== 按显示坐标作画 ========
class _Painter:
    """
    按显示坐标在页面上作画。

    PyMuPDF 的坐标有三层：PDF 原始坐标（左下角原点）、页面坐标（未旋转，以裁切框左上角为原点）、显示坐标（转正之后的样子）。
    本类只收显示坐标，自己算到原始坐标，再按 PyMuPDF 各接口的规则换算成它要的输入。
    页面原点不为 0、带裁切框、带旋转、加宽出右栏，这几种情况搭在一起时 PyMuPDF 自己的换算会对不上，所以不能直接把显示坐标交给它。

    - 显示 → 页面坐标：``derotation_matrix``，与取字、裁图一致。
    - 页面 → 原始：裁切框左上角在原始坐标里的位置是 ``(crop.x0, mediabox.y1 - crop.y0)``，y 轴方向相反。
    - 画图：:class:`~pymupdf.Shape` 落笔时会把输入乘一次 ``~page.transformation_matrix``，所以喂给它之前先乘回这个矩阵。
    - 写字：``insert_text`` 把输入点写成 ``(x + shape.x, shape.height - y - shape.y)``，这里反着算回去；
      并按页面旋转角转同样的角度，页面转正之后字就是正的。
    """

    def __init__(self, page: "pymupdf.Page", fonts: "pymupdf.Font | Sequence[pymupdf.Font]") -> None:
        """
        Args:
            page: 要画的页；加宽之类的改动要先做完再建本类的实例。
            fonts: 写字用的字体，给一组时是字体链；哪个字体第一次用到时才登记到这页上。
        """
        fitz = get_pymupdf()
        # 页对象按 Any 用：rotation、transformation_matrix 带未知类型，insert_font / insert_image 没有注解，insert_text
        # 和 new_shape 返回的 Shape（draw_* / finish、x / y / height）也带未知类型
        self._page: Any = page
        self._fonts = _as_chain(fonts)
        self._fonted: set[int] = set()
        self._rotate: int = self._page.rotation
        self._to_page: Any = self._page.derotation_matrix if self._rotate else None
        box, crop = fitz.Rect(self._page.mediabox), fitz.Rect(self._page.cropbox)
        # 先翻 y 轴，再平移到裁切框左上角；PyMuPDF 的矩阵相乘是先乘前一个、再乘后一个
        self._page_to_raw: Any = fitz.Matrix(1, 0, 0, -1, 0, 0) * fitz.Matrix(1, 0, 0, 1, crop.x0, box.y1 - crop.y0)
        self._raw_to_shape: Any = self._page.transformation_matrix
        probe = self._page.new_shape()
        self._text_origin = (probe.x, probe.height - probe.y)

    def fill_rects(
        self,
        rects: Sequence[Sequence[float]],
        *,
        fill: Sequence[float],
        opacity: float = 1.0,
        radius: float = 0.0,
    ) -> None:
        """
        给一组矩形填色，不描边。

        Args:
            rects: 矩形列表（pt，显示坐标）。
            fill: 填充色，RGB 三元组，各分量 0~1。
            opacity: 不透明度，0~1。
            radius: 圆角占矩形短边的比例，0~0.5；0 为直角。
        """
        if not rects:
            return
        corners = [[self._shape_point(corner) for corner in _corners(rect)] for rect in rects]
        shape = self._page.new_shape()
        for points in corners:
            if radius > 0:
                shape.draw_rect(_hull(points), radius=radius)
            else:
                shape.draw_polyline(points)
        shape.finish(fill=tuple(float(v) for v in fill[:3]), color=None, fill_opacity=opacity, width=0)
        shape.commit()

    def line(self, start: Sequence[float], end: Sequence[float], *, color: Sequence[float], width: float) -> None:
        """
        画一条线段。

        Args:
            start: 起点 ``(x, y)``（pt，显示坐标）。
            end: 终点 ``(x, y)``（pt，显示坐标）。
            color: 线色，RGB 三元组，各分量 0~1。
            width: 线宽（pt）。
        """
        shape = self._page.new_shape()
        shape.draw_line(self._shape_point(start), self._shape_point(end))
        shape.finish(color=tuple(float(v) for v in color[:3]), width=width)
        shape.commit()

    def polygon(
        self,
        points: Sequence[Sequence[float]],
        *,
        fill: Sequence[float] | None = None,
        stroke: Sequence[float] | None = None,
        width: float = 0.5,
        radius: float = 0.0,
        opacity: float = 1.0,
        dashes: str | None = None,
        close: bool = True,
    ) -> None:
        """
        画一个多边形，或者一串首尾相连的线段。

        Args:
            points: 顶点 ``(x, y)`` 列表（pt，显示坐标），至少两个。
            fill: 填充色，RGB 三元组，各分量 0~1；None 不填充。
            stroke: 描边色；None 不描边。
            width: 线宽（pt）。
            radius: 圆角占外接矩形短边的比例，0~0.5，只在四个顶点恰好是矩形时有用；0 为直角。
            opacity: 不透明度，0~1。
            dashes: 虚线写法，同 PDF，如 ``"[3 2] 0"``（画 3、空 2）；None 画实线。
            close: 是否首尾相连。
        """
        if len(points) < 2:
            raise ValueError("画多边形至少要两个顶点")
        fed = [self._shape_point(point) for point in points]
        if close and len(fed) > 2 and fed[0] != fed[-1]:
            fed.append(fed[0])
        shape = self._page.new_shape()
        if radius > 0:
            shape.draw_rect(_hull(fed), radius=radius)
        else:
            shape.draw_polyline(fed)
        shape.finish(
            width=width,
            color=None if stroke is None else tuple(float(v) for v in stroke[:3]),
            fill=None if fill is None else tuple(float(v) for v in fill[:3]),
            fill_opacity=opacity,
            stroke_opacity=opacity,
            dashes=dashes,
            closePath=close,
        )
        shape.commit()

    def image(
        self,
        image: str | Path | bytes,
        rect: Sequence[float],
        *,
        keep_proportion: bool = True,
        overlay: bool = True,
    ) -> None:
        """
        把一张图贴进显示坐标的矩形里，页面上看起来是正的。

        Args:
            image: 图片文件路径，或者图片内容的字节。
            rect: 目标矩形 ``[x0, y0, x1, y1]``（pt，显示坐标）。
            keep_proportion: 是否保持图片原来的宽高比（在矩形里居中，空出的部分不铺满）。
            overlay: 是否盖在原有内容之上；False 垫在下面。
        """
        raw = [self._raw_point(x, y) for x, y in _corners(rect)]
        xs, ys = [point.x for point in raw], [point.y for point in raw]
        hull = get_pymupdf().Rect(min(xs), min(ys), max(xs), max(ys))  # 这块地方在 PDF 原始坐标里的位置
        # PyMuPDF 会把传给它的矩形再乘一次页面变换矩阵，这里先反着乘回去，带裁切框偏移、带旋转时才落得准；
        # 图片自转的角度取页面旋转角，页面转正之后图就是正的
        target = hull * self._page.transformation_matrix
        source: dict[str, Any] = {"stream": image} if isinstance(image, bytes) else {"filename": str(image)}
        self._page.insert_image(target, keep_proportion=keep_proportion, rotate=self._rotate, overlay=overlay, **source)

    def text(
        self,
        x: float,
        baseline: float,
        text: str,
        *,
        size: float,
        color: Sequence[float],
        halo: float = 0.0,
        font: int = 0,
        angle: float = 0.0,
    ) -> None:
        """
        写一行字，基线起点在 ``(x, baseline)``。

        Args:
            x: 基线起点的横坐标（pt，显示坐标）。
            baseline: 基线起点的纵坐标（pt，显示坐标）。
            text: 文字。
            size: 字号（pt）。
            color: 字色，RGB 三元组，各分量 0~1。
            halo: 文字描边光晕的宽度（pt），0 关闭。
            font: 用字体链里的第几个字体。
            angle: 基线方向角（度），0 是从左到右，可以取任意角度。
        """
        fitz = get_pymupdf()
        name = _font_resource(font)
        if font not in self._fonted:
            self._page.insert_font(fontname=name, fontbuffer=cast(Any, self._fonts[font]).buffer)  # Font.buffer 没有注解
            self._fonted.add(font)
        raw = self._raw_point(x, baseline)
        at = fitz.Point(raw.x - self._text_origin[0], self._text_origin[1] - raw.y)
        tint = tuple(float(v) for v in color[:3])
        # 转角度靠 morph：它排在页面旋转补偿之后，绕基线起点转。原始坐标的 y 轴朝上，正角度是逆时针，
        # 换到显示坐标正好反过来，所以这里取负
        morph = (at, fitz.Matrix(-angle)) if angle else None
        if halo > 0:
            # PyMuPDF 的 border_width 是字号的倍数，不是 pt：这里换回去，调用方给的才是真正的线宽
            self._page.insert_text(at, text, fontsize=size, fontname=name, render_mode=1, border_width=halo / size,
                                   color=(1, 1, 1), fill=(1, 1, 1), rotate=self._rotate, morph=morph)
        self._page.insert_text(at, text, fontsize=size, fontname=name, color=tint, fill=tint, rotate=self._rotate,
                               morph=morph)

    def _raw_point(self, x: float, y: float) -> Any:
        """
        把显示坐标的点换成 PDF 原始坐标。

        Args:
            x: 横坐标（pt，显示坐标）。
            y: 纵坐标（pt，显示坐标）。

        Returns:
            原始坐标的点（PyMuPDF 的 ``Point``；其 x / y 带未知类型，按 Any 用）。
        """
        fitz = get_pymupdf()
        dot = fitz.Point(x, y)
        if self._to_page is not None:
            dot = dot * self._to_page
        return dot * self._page_to_raw

    def _shape_point(self, point: Sequence[float]) -> Any:
        """
        把显示坐标的点换成画图时该给 :class:`~pymupdf.Shape` 的坐标。

        Args:
            point: 点 ``(x, y)``（pt，显示坐标）。

        Returns:
            可以直接交给 Shape 的点（同 :meth:`_raw_point`，按 Any 用）。
        """
        return self._raw_point(point[0], point[1]) * self._raw_to_shape
# endregion


def _corners(rect: Sequence[float]) -> list[tuple[float, float]]:
    """
    取矩形的四个角：左上、右上、右下、左下。

    Args:
        rect: 矩形 ``[x0, y0, x1, y1]``。

    Returns:
        四个角点。
    """
    return [(rect[0], rect[1]), (rect[2], rect[1]), (rect[2], rect[3]), (rect[0], rect[3])]


def _hull(points: Sequence[Any]) -> "pymupdf.Rect":
    """
    求一组点的外接矩形。

    Args:
        points: 点列表（:meth:`_Painter._shape_point` 的结果，按 Any 用）。

    Returns:
        外接矩形。
    """
    fitz = get_pymupdf()
    xs, ys = [p.x for p in points], [p.y for p in points]
    hull: pymupdf.Rect = fitz.Rect(min(xs), min(ys), max(xs), max(ys))
    return hull
# endregion


# region ======== 标注器 ========
class Annotator:
    """
    译文标注器：管文档级的动作。

    每页一个 :class:`Placer`；把摆好的译文画到页上；加宽页面腾出右栏；插入译文附页；保存；
    另有按显示坐标直接作画的几个方法（:meth:`draw_rect`、:meth:`draw_line`、:meth:`draw_polyline`、
    :meth:`draw_image`、:meth:`draw_text`）。
    文档一旦插入新页，之前取到的页对象都会失效，所以本类不缓存页对象，每次按页号现取。
    """

    def __init__(self, doc: "pymupdf.Document", style: AnnotateStyle | None = None) -> None:
        """
        Args:
            doc: 已打开的 PDF 文档。
            style: 样式；为 None 时用默认样式。

        Raises:
            ValueError: 样式没指定字体、系统里也找不到可嵌入的中文字体时抛出。
        """
        self.doc = doc
        self.style = style if style is not None else AnnotateStyle()
        self.fonts = self._load_fonts(self.style.font_path)
        self.font = self.fonts[0]  # 字体链的第一个字体
        self._placers: dict[int, Placer] = {}

    # region ======== 摆放器 ========
    def placer(self, pno: int, *, obstacles: Sequence[Sequence[float]] = (),
               bounds: Sequence[float] | None = None) -> Placer:
        """
        取某页的摆放器，第一次取时创建。

        Args:
            pno: 页码，从 1 起。
            obstacles: 初始障碍物（原文文字框、图片区域等，pt）。
            bounds: 页面可用区域（pt）；为 None 时取整页。

        Returns:
            该页的摆放器。

        Raises:
            IndexError: 页码越界时抛出。
        """
        if pno not in self._placers:
            area = [float(v) for v in (bounds if bounds is not None else self.doc[pno - 1].rect)]
            self._placers[pno] = Placer(self.fonts, self.style, obstacles=obstacles, bounds=area)
        return self._placers[pno]

    def font_index(self, text: str, font: int | None = None) -> int:
        """
        挑写字要用的字体在链里的序号，挑法同 :meth:`Placer.font_index`。

        Args:
            text: 要写的文字。
            font: 指定的序号；为 None 时按文字自动挑。

        Returns:
            序号，从 0 起。

        Raises:
            IndexError: 指定的序号超出字体链的范围时抛出。
        """
        return _pick_font(self.fonts, text, font)

    def font_for(self, text: str, font: int | None = None) -> "pymupdf.Font":
        """
        取写字要用的字体对象。

        Args:
            text: 要写的文字。
            font: 指定的序号；为 None 时按文字自动挑。

        Returns:
            字体对象。
        """
        return self.fonts[self.font_index(text, font)]

    def text_width(self, text: str, font_size: float | None = None, *, font: int | None = None) -> float:
        """
        量一段文字的宽度，用的字体和写字时一样。

        Args:
            text: 文字。
            font_size: 字号（pt）；为 None 时用样式的起始字号。
            font: 用字体链里的第几个字体量；为 None 时按文字自动挑。

        Returns:
            宽度（pt）。
        """
        size = self.style.font_size if font_size is None else font_size
        measurer = cast(Any, self.font_for(text, font))
        return float(measurer.text_length(text, fontsize=size))
    # endregion

    # region ======== 绘制 ========
    def draw(self, pno: int) -> list[PlacedBox]:
        """
        把某页摆放器里登记的译文画到页上：先垫底衬，再写字。同一页只应画一次，重复调用会叠字。
        底衬不透明度和样式不一样的（压过格线的那种是不透明的）按各自的不透明度画；光晕宽度单独设了的
        （硬塞时压到别的字的那种）按各自的画。

        Args:
            pno: 页码，从 1 起。

        Returns:
            画上去的译文块。
        """
        style, boxes = self.style, self.placer(pno).placed
        if not boxes:
            return []
        painter = _Painter(self.doc[pno - 1], self.fonts)
        chips = [box for box in boxes if box.chip and style.chip]
        special: dict[float, list[Sequence[float]]] = {}
        for box in chips:
            if box.chip_opacity is not None:
                special.setdefault(box.chip_opacity, []).append(box.rect)
        painter.fill_rects(
            [box.rect for box in chips if box.chip_opacity is None],
            fill=style.chip_color,
            opacity=style.chip_opacity,
            radius=style.chip_radius,
        )
        for opacity, rects in special.items():
            painter.fill_rects(rects, fill=style.chip_color, opacity=opacity, radius=style.chip_radius)
        for box in boxes:
            for x, baseline, line, size in box.lines:
                painter.text(x, baseline, line, size=size, color=style.color,
                             halo=style.halo if box.halo is None else box.halo, font=box.font, angle=box.angle)
        return boxes
    # endregion

    # region ======== 直接作画 ========
    # 这几个方法不走摆放器，调用完毕立即画到页上，坐标都是显示坐标。
    def draw_rect(
        self,
        pno: int,
        rect: Sequence[float],
        *,
        fill: Sequence[float] | None = None,
        stroke: Sequence[float] | None = None,
        width: float = 0.5,
        radius: float = 0.0,
        opacity: float = 1.0,
        dashes: str | None = None,
    ) -> None:
        """
        画一个矩形：可以填色（比如把原文盖住）、描边（框出某块地方），或者都做。

        Args:
            pno: 页码，从 1 起。
            rect: 矩形 ``[x0, y0, x1, y1]``（pt，显示坐标）。
            fill: 填充色，RGB 三元组，各分量 0~1；None 不填充。
            stroke: 描边色；None 不描边。
            width: 线宽（pt）。
            radius: 圆角占短边的比例，0~0.5；0 为直角。
            opacity: 不透明度，0~1。
            dashes: 虚线写法，同 PDF，如 ``"[3 2] 0"``；None 画实线。
        """
        _Painter(self.doc[pno - 1], self.fonts).polygon(
            _corners(rect), fill=fill, stroke=stroke, width=width, radius=radius, opacity=opacity, dashes=dashes
        )

    def draw_line(
        self,
        pno: int,
        start: Sequence[float],
        end: Sequence[float],
        *,
        color: Sequence[float] = (0.0, 0.0, 0.0),
        width: float = 0.5,
        dashes: str | None = None,
        opacity: float = 1.0,
    ) -> None:
        """
        画一条线段。

        Args:
            pno: 页码，从 1 起。
            start: 起点 ``(x, y)``（pt，显示坐标）。
            end: 终点 ``(x, y)``（pt，显示坐标）。
            color: 线色，RGB 三元组，各分量 0~1。
            width: 线宽（pt）。
            dashes: 虚线写法，同 PDF；None 画实线。
            opacity: 不透明度，0~1。
        """
        _Painter(self.doc[pno - 1], self.fonts).polygon(
            [start, end], stroke=color, width=width, dashes=dashes, opacity=opacity, close=False
        )

    def draw_polyline(
        self,
        pno: int,
        points: Sequence[Sequence[float]],
        *,
        stroke: Sequence[float] | None = None,
        fill: Sequence[float] | None = None,
        width: float = 0.5,
        close: bool = True,
        opacity: float = 1.0,
        dashes: str | None = None,
    ) -> None:
        """
        画折线或多边形：``close`` 为 True 时首尾相连，可以填色。

        Args:
            pno: 页码，从 1 起。
            points: 顶点 ``(x, y)`` 列表（pt，显示坐标），至少两个。
            stroke: 描边色，RGB 三元组；None 不描边。
            fill: 填充色；None 不填充。
            width: 线宽（pt）。
            close: 是否首尾相连。
            opacity: 不透明度，0~1。
            dashes: 虚线写法，同 PDF；None 画实线。
        """
        _Painter(self.doc[pno - 1], self.fonts).polygon(
            points, stroke=stroke, fill=fill, width=width, close=close, opacity=opacity, dashes=dashes
        )

    def draw_image(
        self,
        pno: int,
        image: str | Path | bytes,
        rect: Sequence[float],
        *,
        keep_proportion: bool = True,
        overlay: bool = True,
    ) -> None:
        """
        把一张图贴到页面上指定的位置，页面上看起来是正的。

        Args:
            pno: 页码，从 1 起。
            image: 图片文件路径，或者图片内容的字节。
            rect: 目标矩形 ``[x0, y0, x1, y1]``（pt，显示坐标）。
            keep_proportion: 是否保持图片原来的宽高比。
            overlay: 是否盖在原有内容之上；False 垫在下面。
        """
        _Painter(self.doc[pno - 1], self.fonts).image(image, rect, keep_proportion=keep_proportion, overlay=overlay)

    def draw_text(
        self,
        pno: int,
        x: float,
        baseline: float,
        text: str,
        *,
        size: float,
        color: Sequence[float],
        halo: float = 0.0,
        angle: float = 0.0,
        font: int | None = None,
    ) -> None:
        """
        在指定位置写一行字：不折行、不避让、不垫底衬，位置、颜色、大小由调用方全权负责。

        适合写编号、角标这类小标记。带了 ``halo`` 时先描一层白边再写字，压在深色内容上也看得清；
        描边那一层也是文字，成品里复制、搜索这一行会出现两遍。

        Args:
            pno: 页码，从 1 起。
            x: 基线起点的横坐标（pt，显示坐标）。
            baseline: 基线起点的纵坐标（pt，显示坐标）。
            text: 要写的文字。
            size: 字号（pt）。
            color: 字色，RGB 三元组，各分量 0~1。
            halo: 文字描边的宽度（pt），0 关闭。
            angle: 基线方向角（度），0 是从左到右，可以取任意角度。
            font: 用字体链里的第几个字体；为 None 时按文字自动挑。

        Raises:
            IndexError: 指定的字体序号超出字体链的范围时抛出。
        """
        chosen = self.font_index(text, font)
        _Painter(self.doc[pno - 1], self.fonts).text(x, baseline, text, size=size, color=color, halo=halo, font=chosen,
                                                     angle=angle)
    # endregion

    # region ======== 右栏与附页 ========
    def widen(
        self,
        pno: int,
        *,
        width: float | None = None,
        ratio: float = 0.42,
        min_width: float = 180.0,
        background: tuple[float, float, float] | None = (0.96, 0.96, 0.96),
        divider: bool = True,
        divider_color: Sequence[float] = (0.6, 0.6, 0.6),
        divider_width: float = 0.8,
    ) -> list[float]:
        """
        把页面加宽，腾出一块空白栏，返回这块栏的区域；原有内容在屏幕上的位置不变。

        不管页面带不带旋转，栏都加在"看起来的"右侧，页面显示宽度增加指定值。
        栏里铺底色、在栏与原页交界处画分隔线。该页摆放器的可用区域同步放大。
        返回的是显示坐标，之前按显示坐标取好的原文位置在加宽后不用改。

        Args:
            pno: 页码，从 1 起。
            width: 栏宽（pt）；为 None 时取原页宽乘 ``ratio``，且不小于 ``min_width``。
            ratio: 栏宽占原页宽的比例。
            min_width: 栏宽下限（pt）。
            background: 栏的底色，RGB 三元组；None 不铺底色。
            divider: 是否画分隔线。
            divider_color: 分隔线的颜色，RGB 三元组。
            divider_width: 分隔线的线宽（pt）。

        Returns:
            栏的区域 ``[x0, y0, x1, y1]``（pt，显示坐标）。

        Raises:
            ValueError: 栏宽不是正数时抛出。
        """
        fitz = get_pymupdf()
        page = self.doc[pno - 1]
        shown = fitz.Rect(page.rect)
        side = width if width is not None else max(min_width, shown.width * ratio)
        if side <= 0:
            raise ValueError(f"栏宽必须是正数，实际: {side}")
        _grow_page(page, side)
        after = fitz.Rect(self.doc[pno - 1].rect)
        sidebar = fitz.Rect(shown.x1, shown.y0, after.x1, shown.y1)

        painter = _Painter(self.doc[pno - 1], self.fonts)
        if background is not None:
            painter.fill_rects([sidebar], fill=background)
        if divider:
            painter.line((sidebar.x0, sidebar.y0), (sidebar.x0, sidebar.y1), color=divider_color, width=divider_width)
        if pno in self._placers:
            self._placers[pno].bounds = [after.x0, after.y0, after.x1, after.y1]
        return [sidebar.x0, sidebar.y0, sidebar.x1, sidebar.y1]

    def append_translation_page(
        self,
        after_pno: int,
        entries: Sequence[Mapping[str, Any]],
        *,
        title: str | None = None,
        style: AppendixStyle | None = None,
        font: int | None = None,
    ) -> list[int]:
        """
        在某页后面插入"译文附页"，把原位放不下的译文按条列出来；一栏排满换下一栏，各栏都满了自动续页。

        只能在所有页都画完之后调用：插入新页会让之前取到的页对象失效。

        Args:
            after_pno: 插在第几页之后，从 1 起。
            entries: 条目列表，每项含 ``text``（译文，必有）、``source``（原文，可选）、``label``（编号，缺省按顺序的序号）。
            title: 附页标题；为 None 时用"第 N 页译文"，续页自动加"（续）"。
            style: 附页版式；为 None 时用默认版式。
            font: 用字体链里的第几个字体；为 None 时按每行文字自动挑。

        Returns:
            新插入的页码列表（从 1 起，以插入当时为准）；没有条目时不插页，返回空列表。

        Raises:
            ValueError: 栏数小于 1、编号写法里有不认识的花括号字段，或者页边距、栏间距大到算不出栏宽时抛出。
        """
        if not entries:
            return []
        look = style if style is not None else AppendixStyle()
        if look.columns < 1:
            raise ValueError(f"附页栏数至少是 1，实际: {look.columns}")
        base = self.doc[after_pno - 1].rect
        page_width, page_height = look.size if look.size is not None else (base.width, base.height)
        body = look.font_size if look.font_size is not None else max(self.style.font_size, 9.0)
        caption_size = body * 1.2 if look.title_size is None else look.title_size
        heading = title if title is not None else f"第 {after_pno} 页译文"
        span = page_width - look.margin * 2
        column = (span - look.column_gap * (look.columns - 1)) / look.columns
        if span <= 0 or column <= 0:
            raise ValueError(f"附页算不出栏宽：页宽 {page_width}，页边距 {look.margin}，栏间距 {look.column_gap}")
        leading, floor = self.style.line_height, page_height - look.margin
        top = look.margin + caption_size * leading + body  # 标题下方第一行的顶边
        created: list[int] = []
        cursor = after_pno  # 下一张附页插在这页之后（页码，从 1 起）
        # 排进当前这张附页的各行：(栏的序号, 缩进, 文字, 字号, 颜色, 字体序号)
        rows: list[tuple[int, float, str, float, Sequence[float], int]] = []
        column_now, used = 0, top  # 排到第几栏、这一栏排到的纵坐标

        def write_page() -> None:
            """
                把攒下的一页内容写成一张新附页。
                """
            nonlocal cursor
            page = self.doc.new_page(pno=cursor, width=page_width, height=page_height)
            cursor += 1
            created.append(cursor)
            caption = heading if len(created) == 1 else f"{heading}（续）"
            painter = _Painter(page, self.fonts)
            tint = look.title_color if look.title_color is not None else self.style.color
            painter.text(look.margin, look.margin + caption_size, caption, size=caption_size, color=tint,
                         font=self.font_index(caption, font))
            offsets = [top] * look.columns  # 每一栏排到的纵坐标
            for index, indent, line, size, color, chosen in rows:
                painter.text(look.margin + index * (column + look.column_gap) + indent, offsets[index] + size * 0.88,
                             line, size=size, color=color, font=chosen)
                offsets[index] += size * leading

        for number, entry in enumerate(entries, 1):
            try:
                tag = look.number_format.format(label=entry.get("label", number), n=number) if look.number_format else ""
            except (KeyError, IndexError, ValueError) as exc:
                raise ValueError(f"附页编号写法不对: {look.number_format!r}（只能用 {{label}} 和 {{n}}）") from exc
            parts: list[tuple[float, str, float, Sequence[float]]] = []
            if tag:
                parts.append((0.0, tag, body, look.label_color))
            if look.show_source and entry.get("source"):
                parts.append((0.0, str(entry["source"]), body * look.source_scale, look.source_color))
            text_color = look.text_color if look.text_color is not None else self.style.color
            parts.append((look.indent, str(entry.get("text", "")), body, text_color))
            laid = [(indent, line, size, color, self.font_index(line, font)) for indent, text, size, color in parts
                    for line in wrap_text(text, cast(Any, self.font_for(text, font)), size, column - indent)]
            height = sum(size * leading for _, _, size, _, _ in laid)
            if laid and used > top and used + height > floor:  # 这一栏放不下这条了
                if column_now + 1 < look.columns:
                    column_now, used = column_now + 1, top
                else:
                    write_page()
                    rows, column_now, used = [], 0, top
            rows.extend((column_now, *line) for line in laid)
            used += height + body * look.entry_gap
        if rows:
            write_page()
        return created

    def save(self, path: str | Path, *, garbage: int = 3, deflate: bool = True) -> Path:
        """
        把字体子集化后保存文档；子集化失败不影响保存。

        Args:
            path: 输出路径，父目录不存在会自动创建；不能与原文件相同。
            garbage: PyMuPDF 的垃圾回收级别。
            deflate: 是否压缩。

        Returns:
            输出文件的路径。
        """
        try:
            self.doc.subset_fonts(verbose=False)
        except Exception:  # 字体子集化失败只是文件大一点，不该让整次输出作废
            log.warning("字体子集化失败，按完整字体保存", exc_info=True)
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        document: Any = self.doc  # save 的参数没有注解
        document.save(out, garbage=garbage, deflate=deflate)
        return out
    # endregion

    @staticmethod
    def _load_fonts(font_path: str | Path | Sequence[str | Path] | None) -> "list[pymupdf.Font]":
        """
        加载译文字体链。

        Args:
            font_path: 字体文件路径，或者一组路径；为 None 时在系统常见中文字体里找第一个能用的。

        Returns:
            字体对象列表，至少一个。

        Raises:
            ValueError: 一个字体文件都没给，或者系统里找不到可用的中文字体时抛出。
        """
        if font_path is None:
            found = find_font()
            if found is None:
                raise ValueError("找不到可嵌入的中文字体：请在样式里用 font_path 指定字体文件")
            return [load_font(found)]
        paths = [font_path] if isinstance(font_path, (str, Path)) else list(font_path)
        if not paths:
            raise ValueError("font_path 至少要给一个字体文件")
        return [load_font(path) for path in paths]
# endregion
