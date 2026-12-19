"""
原型壳脚手架的数据模型：入参、结果、异常和常量。

本模块不依赖包内其他模块，:mod:`~baibao.ai_agent.skill.prototype.engine` 从这里取类型。
"""

import re
from dataclasses import dataclass
from pathlib import Path

# region ======== 常量 ========
ASSETS_REL_DIR = Path('references') / 'assets'
"""资产目录相对技能根目录的位置；资产的事实源在技能仓库，本包只读。"""

TEMPLATES_REL_DIR = ASSETS_REL_DIR / 'templates'
"""模板目录：其下每个子目录是一种壳的模板。"""

MANIFEST_NAME = 'manifest.json'
"""模板清单的文件名，说明这种壳用哪些 CSS / JS、支持哪些选项。"""

TEMPLATE_NAME = 'template.html'
"""壳骨架的文件名，Jinja2 语法。"""

DEFAULT_PAGES = 4
"""模板声明了页数、而调用方没有传 ``--pages`` 时用的页数。"""

DEFAULT_KIND = '交互原型'
"""清单没有写 ``kind`` 时，标题里的档位词。"""

TODO_MARK = 'TODO(AI 填充)'
"""壳里所有待填位置的统一标记；交付前全文检索它，必须清零。"""

_TEMPLATE_NAME_RE = re.compile(r'[\w-]+')
"""模板名即目录名：字母、数字、下划线、连字符，不可能是路径。"""
# endregion


# region ======== 异常与数据类 ========
class PrototypeAssetError(Exception):
    """
    技能侧的模板目录缺失，或内容与约定的格式不符。

    调用方收到后应退回技能文档里的手工流程，不要尝试继续生成。
    """


@dataclass(frozen=True, kw_only=True)
class PrototypeSpec:
    """
    一次原型壳生成的入参。

    Attributes:
        template: 模板名，即技能 ``references/assets/templates/`` 下的目录名；只差几行的变体也是目录。
        title: 功能名，写入 ``<title>`` 与面包屑。
        version: 版本号，如 ``V1.9.0``；None 表示标题里不带版本。
        requirement_id: 需求号；None 表示标题里不带需求号。
        pages: 页数，含义由模板清单决定；None 表示用默认值，模板没有页数概念时不能传。
    """

    template: str
    title: str
    version: str | None = None
    requirement_id: str | None = None
    pages: int | None = None

    def validate(self) -> None:
        """
        校验字段取值；与模板清单有关的组合在引擎读到清单后再校验。

        Raises:
            ValueError: 模板名不是合法的目录名、标题去掉首尾空白后为空、页数小于 1 时抛出。
        """
        if not _TEMPLATE_NAME_RE.fullmatch(self.template):
            raise ValueError(f"模板名只能是字母、数字、下划线和连字符: {self.template!r}")
        if not self.title.strip():
            raise ValueError("title 不能为空")
        if self.pages is not None and self.pages < 1:
            raise ValueError(f"pages 不能小于 1: {self.pages}")
# endregion


@dataclass(frozen=True, kw_only=True)
class TemplateManifest:
    """
    模板清单（``manifest.json``）读进来的样子。

    一个目录一种壳。只差几行的变体（如同一种壳的科技风版）另成一个目录：骨架用 ``{% extends %}``
    继承基础壳的，清单里把多出来的 CSS 列上。

    Attributes:
        name: 模板名，须与所在目录同名。
        description: 一句话说明，列出可用模板时展示。
        kind: 标题里的档位词，如 ``交互原型``。
        pages: 页数的含义，如 ``视图数``；None 表示这种壳不按页数生成。
        css: 按顺序内联进 css 槽位的文件，路径相对模板目录。
        js: 按顺序内联进 js 槽位的文件，路径相对模板目录。
    """

    name: str
    description: str
    kind: str = DEFAULT_KIND
    pages: str | None = None
    css: tuple[str, ...] = ()
    js: tuple[str, ...] = ()


@dataclass(frozen=True)
class PrototypeShell:
    """
    原型壳生成结果。

    Attributes:
        html: 原型壳 HTML 全文。
        todo_count: 待填位置（:data:`~baibao.ai_agent.skill.prototype.model.TODO_MARK`）的处数；交付前须清零。
        sources: 实际内联的资产清单，每项是相对资产目录的路径加内容指纹，同时写进了文件头注释。
    """

    html: str
    todo_count: int
    sources: tuple[str, ...]
