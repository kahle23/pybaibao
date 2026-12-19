"""
原型壳的组装：找模板、读清单、渲染壳骨架、内联资产、校验、写盘。

baibao 不认识任何具体的壳。一种壳就是技能 ``references/assets/templates/`` 下的一个目录，
里面两份文件：``manifest.json`` 说明用哪些 CSS / JS、支持哪些选项，``template.html`` 是壳骨架
（Jinja2 语法）。技能里新增一个目录，命令就多一种壳，baibao 不用改。
只差几行的变体（比如同一种壳的科技风版）不另抄一份骨架：变体目录里的骨架用 ``{% extends %}``
继承基础壳的骨架，只写不同的那几块，清单里列上多出来的 CSS 即可。

资产一律在运行时从技能根目录（``--base-dir``）读取，这里不保存任何 CSS / JS 副本。
下面任何一处对不上都抛 :class:`~baibao.ai_agent.skill.prototype.model.PrototypeAssetError`，
由调用方退回技能文档里的手工流程：

  - 清单是合法 JSON、字段齐全，``name`` 与目录同名，列的文件都读得到且在资产目录内；
  - 壳骨架渲染得出结果：语法正确，只用命令提供的变量，继承的模板读得到；
  - 清单列了 CSS / JS，骨架里就得有对应的槽位 ``<!-- @slot css -->`` / ``<!-- @slot js -->``；
  - 骨架用到的 class 在内联的 CSS 里有定义，或是内联 JS 用到的挂钩类；
    事件属性里调用的函数在内联的 JS 里有声明；
  - 内联完之后 style 块里的 CSS 注释成对闭合，style / script 块没有被资产里的闭合标签截断。
"""

import hashlib
import json
import re
from dataclasses import fields
from pathlib import Path
from typing import Any, cast

from pykunlun.util import modutil

from .model import (
    ASSETS_REL_DIR,
    DEFAULT_PAGES,
    MANIFEST_NAME,
    TEMPLATE_NAME,
    TEMPLATES_REL_DIR,
    TODO_MARK,
    PrototypeAssetError,
    PrototypeShell,
    PrototypeSpec,
    TemplateManifest,
)

# region ======== 常量 ========
_SLOT_RE = re.compile(r'<!--\s*@slot\s+([\w-]+)\s*-->')
"""槽位标记：整条注释被替换成清单列的文件内容。"""

_SLOT_COMMENT_RE = re.compile(r'<!--[^>]*@slot[^>]*-->')
"""填完之后不该再出现的槽位样子的注释，用来发现写坏了的标记。"""

_CLASS_ATTR_RE = re.compile(r'class\s*=\s*["\']([^"\']*)["\']')

_STYLE_BLOCK_RE = re.compile(r'<style\b[^>]*>(.*?)</style>', re.IGNORECASE | re.DOTALL)
"""style 块：起止标签之间的内容是要查注释配对的 CSS。"""

_DEFINED_CLASS_RE = re.compile(r'\.(-?[A-Za-z_][\w-]*)')

_HANDLER_RE = re.compile(r'\bon[a-z]+\s*=\s*(?:"([^"]*)"|\'([^\']*)\')', re.IGNORECASE)
"""HTML 事件属性，如 ``onclick="closeModal('mask-x')"``。"""

_CALL_RE = re.compile(r'(?<![\w$.])([A-Za-z_$][\w$]*)\s*\(')
"""函数调用：标识符后面跟左括号，且前面不是点（排除 ``obj.method()``）。"""

_HOOK_RE = re.compile(
    r'''['"]\.(-?[A-Za-z_][\w-]*)|classList\.(?:add|remove|toggle|contains|replace)\(\s*['"]([\w-]+)['"]''')
"""JS 里当挂钩用的 class：选择器字符串里点号后面的名字，或 classList 增删的名字。"""

_JS_RESERVED: frozenset[str] = frozenset({
    'if', 'else', 'for', 'while', 'do', 'switch', 'case', 'catch', 'try', 'with', 'return',
    'typeof', 'instanceof', 'new', 'delete', 'void', 'in', 'of', 'await', 'async', 'yield',
    'function', 'class', 'const', 'let', 'var', 'throw',
})
"""事件属性里后面会跟括号、但不是函数调用的 JS 关键字。"""

_JS_BUILTINS: frozenset[str] = frozenset({
    'alert', 'confirm', 'prompt', 'setTimeout', 'setInterval', 'clearTimeout', 'clearInterval',
    'requestAnimationFrame', 'parseInt', 'parseFloat', 'isNaN', 'isFinite', 'encodeURIComponent',
    'decodeURIComponent', 'Number', 'String', 'Boolean', 'Array', 'Object', 'JSON',
})
"""浏览器自带、不必在内联 JS 里声明的函数。"""

_CIRCLED_DIGITS = '①②③④⑤⑥⑦⑧⑨⑩'
# endregion


# region ======== 公开入口 ========
def find_templates(base_dir: Path) -> dict[str, str]:
    """
    列出技能里的全部模板。

    Args:
        base_dir: 技能根目录。

    Returns:
        模板名到一句话说明的映射，按名字排序；清单读不出来的模板，说明写「清单有问题」。
    """
    templates_dir = base_dir / TEMPLATES_REL_DIR
    if not templates_dir.is_dir():
        return {}
    found: dict[str, str] = {}
    for path in sorted(templates_dir.iterdir(), key=lambda item: item.name):
        if not (path / MANIFEST_NAME).is_file():
            continue
        try:
            found[path.name] = _read_manifest(path).description
        except PrototypeAssetError:
            found[path.name] = '（清单有问题，暂不可用）'
    return found


def load_manifest(base_dir: Path, name: str) -> TemplateManifest:
    """
    读一个模板的清单并校验。

    Args:
        base_dir: 技能根目录。
        name: 模板名，即模板目录名。

    Returns:
        读好的清单。

    Raises:
        ValueError: 技能里没有这个名字的模板，报错信息里列出可用的模板。
        PrototypeAssetError: 技能目录下没有模板目录，或清单本身有问题。
    """
    templates_dir = base_dir / TEMPLATES_REL_DIR
    if not templates_dir.is_dir():
        raise PrototypeAssetError(
            f"技能目录下没有模板目录：{templates_dir}。"
            f"请确认 --base-dir 指向的是技能根目录，其下应有 {TEMPLATES_REL_DIR.as_posix()}/")
    template_dir = templates_dir / name
    if not template_dir.is_dir():
        available = '、'.join(f"{key}（{text}）" for key, text in find_templates(base_dir).items())
        raise ValueError(
            f"技能里没有模板「{name}」。可用模板：{available or '无'}。"
            f"新增一种壳就是在技能的 {TEMPLATES_REL_DIR.as_posix()}/ 下加一个模板目录")
    if not (template_dir / MANIFEST_NAME).is_file():
        raise PrototypeAssetError(f"模板目录里缺清单 {MANIFEST_NAME}：{template_dir}")
    return _read_manifest(template_dir)


def build_prototype(spec: PrototypeSpec, base_dir: Path) -> PrototypeShell:
    """
    生成原型壳 HTML 全文，不写盘。

    Args:
        spec: 生成入参。
        base_dir: 技能根目录，其下须有 ``references/assets/templates/``。

    Returns:
        生成结果，含 HTML 全文、待填处数和内联资产清单。

    Raises:
        ValueError: 入参取值非法，或与模板清单声明的选项冲突（模板不按页数生成却传了页数）。
        PrototypeAssetError: 技能侧的模板或资产缺失，或内容与约定不符。
    """
    spec.validate()
    manifest = load_manifest(base_dir, spec.template)
    pages = _resolve_pages(spec, manifest)
    template_dir = base_dir / TEMPLATES_REL_DIR / manifest.name

    # 清单列的 CSS / JS 按顺序原样内联
    css, css_sources = _read_assets(base_dir, template_dir, manifest.css)
    js, js_sources = _read_assets(base_dir, template_dir, manifest.js)

    shell = _render(base_dir, manifest.name, _context(spec, manifest, pages, (*css_sources, *js_sources)))

    # 骨架与资产对不对得上，在填入资产之前校验
    _check_classes(shell, css, js)
    _check_functions(shell, js)

    content = _fill_slots(shell, {'css': css, 'js': js}, manifest, template_dir)
    _check_inline_blocks(shell, content, manifest.name)
    return PrototypeShell(
        html=content, todo_count=content.count(TODO_MARK), sources=(*css_sources, *js_sources))


def init_prototype(spec: PrototypeSpec, base_dir: Path, out: Path, force: bool = False) -> PrototypeShell:
    """
    生成原型壳并写入文件。

    Args:
        spec: 生成入参。
        base_dir: 技能根目录，其下须有 ``references/assets/templates/``。
        out: 输出的 HTML 路径，父目录不存在时一并创建。
        force: 目标文件已存在时是否覆盖；默认不覆盖，防止把评审过多轮的原型冲成空壳。

    Returns:
        生成结果，含 HTML 全文、待填处数和内联资产清单。

    Raises:
        FileExistsError: 目标文件已存在且 force 为 False。
        OSError: 目标路径写不进去。
        ValueError: 入参取值非法，或与模板清单声明的选项冲突。
        PrototypeAssetError: 技能侧的模板或资产缺失，或内容与约定不符。
    """
    if out.exists() and not force:
        raise FileExistsError(f"目标文件已存在，没有覆盖（确认要重建成空壳请加 --force）：{out}")

    result = build_prototype(spec, base_dir)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(result.html.encode('utf-8'))
    return result
# endregion


# region ======== 页数与渲染变量 ========
def _resolve_pages(spec: PrototypeSpec, manifest: TemplateManifest) -> int | None:
    """
    确认入参里的页数是这种模板支持的，并定下页数。

    Args:
        spec: 生成入参。
        manifest: 模板清单。

    Returns:
        传给壳骨架的页数；模板不按页数生成时为 None。

    Raises:
        ValueError: 模板不按页数生成却传了 ``pages``。
    """
    if spec.pages is not None and manifest.pages is None:
        raise ValueError(f"模板 {manifest.name} 不按页数生成，不能传 --pages")
    if manifest.pages is None:
        return None
    return DEFAULT_PAGES if spec.pages is None else spec.pages


def _context(
    spec: PrototypeSpec, manifest: TemplateManifest, pages: int | None, sources: tuple[str, ...],
) -> dict[str, Any]:
    """
    组装渲染壳骨架用的变量。

    模板里能用的变量只有这些，用到别的按报错处理：
    ``name`` ``title`` ``kind`` ``doc_title`` ``version`` ``requirement_id`` ``pages``
    ``todo`` ``sources``，外加函数 ``circled(序号)``，把序号写成带圈数字。

    Args:
        spec: 生成入参。
        manifest: 模板清单。
        pages: 页数；模板不按页数生成时为 None。
        sources: 内联资产清单，写进文件头注释用。

    Returns:
        传给 Jinja2 的变量。
    """
    return {
        'name': manifest.name,
        'title': spec.title.strip(),
        'kind': manifest.kind,
        'doc_title': _doc_title(spec, manifest.kind),
        'version': spec.version,
        'requirement_id': spec.requirement_id,
        'pages': pages,
        'todo': TODO_MARK,
        'sources': sources,
        'circled': _circled,
    }


def _doc_title(spec: PrototypeSpec, kind: str) -> str:
    """
    生成 ``doc_title``，格式沿用技能画廊的约定：功能名 · 档位（版本 / 需求#号），缺哪项少哪段。

    Args:
        spec: 生成入参。
        kind: 标题里的档位词，来自模板清单。

    Returns:
        ``doc_title`` 文本；HTML 转义交给模板引擎的自动转义。
    """
    requirement = f'需求#{spec.requirement_id}' if spec.requirement_id else None
    kept = [part for part in (spec.version, requirement) if part]
    suffix = f"（{' / '.join(kept)}）" if kept else ''
    return f"{spec.title.strip()} · {kind}{suffix}"


def _circled(index: int) -> str:
    """
    把序号写成带圈数字，用来给视图和屏幕编号。

    Args:
        index: 从 1 开始的序号。

    Returns:
        1 到 10 返回 ``①`` 到 ``⑩``，更大的序号返回 ``(11)`` 这种形式。
    """
    if 1 <= index <= len(_CIRCLED_DIGITS):
        return _CIRCLED_DIGITS[index - 1]
    return f'({index})'
# endregion


# region ======== 读清单与资产 ========
def _read_manifest(template_dir: Path) -> TemplateManifest:
    """
    读模板目录里的清单文件并校验。

    Args:
        template_dir: 模板目录。

    Returns:
        读好的清单。

    Raises:
        PrototypeAssetError: 清单文件读不出来、不是合法 JSON、字段不对，或 ``name`` 与目录名不一致。
    """
    path = template_dir / MANIFEST_NAME
    try:
        raw = json.loads(_read_text(path))
    except json.JSONDecodeError as error:
        raise PrototypeAssetError(f"{path} 不是合法的 JSON：{error}") from error
    manifest = _parse_manifest(raw, path)
    if manifest.name != template_dir.name:
        raise PrototypeAssetError(
            f"{path} 里的 name 是「{manifest.name}」，与所在目录名「{template_dir.name}」不一致")
    return manifest


def _parse_manifest(raw: object, path: Path) -> TemplateManifest:
    """
    把清单的 JSON 内容校验成 :class:`TemplateManifest`。

    Args:
        raw: ``json.loads`` 的结果。
        path: 清单文件路径，只用于报错。

    Returns:
        清单。

    Raises:
        PrototypeAssetError: 顶层不是对象、有不认识的字段，或字段的类型不对。
    """
    if not isinstance(raw, dict):
        raise PrototypeAssetError(f"{path} 的顶层须是一个 JSON 对象")
    # isinstance 收窄出的裸 dict 在 pyright 下是 dict[Unknown, Unknown]，转成字典类型再取值
    data = cast('dict[str, Any]', raw)
    known = sorted(field.name for field in fields(TemplateManifest))
    unknown = sorted(str(key) for key in data if key not in known)
    if unknown:
        raise PrototypeAssetError(
            f"{path} 里有不认识的字段：{', '.join(unknown)}。可用字段：{', '.join(known)}")

    values: dict[str, Any] = {}
    for key in ('name', 'description', 'kind', 'pages'):
        value = data.get(key)
        if value is None and key not in ('name', 'description'):
            continue
        if not isinstance(value, str) or not value.strip():
            raise PrototypeAssetError(f"{path} 的 {key} 须是一个非空字符串")
        values[key] = value.strip()
    for key in ('css', 'js'):
        value = data.get(key)
        if value is None:
            continue
        # isinstance 收窄出的裸 list 在 pyright 下是 list[Unknown]，转成 Any 再逐项校验
        if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in cast(Any, value)):
            raise PrototypeAssetError(f"{path} 的 {key} 须是字符串数组，写相对模板目录的文件路径")
        values[key] = tuple(str(item) for item in cast(Any, value))
    return TemplateManifest(**values)


def _read_text(path: Path) -> str:
    """
    读一份技能侧文件的全文，行尾统一成 LF。

    Args:
        path: 文件路径。

    Returns:
        文件全文，去掉 BOM，CRLF 和 CR 都换成 LF。

    Raises:
        PrototypeAssetError: 文件不存在、读不出来，或不是 UTF-8 编码。
    """
    try:
        data = path.read_bytes()
    except FileNotFoundError as error:
        raise PrototypeAssetError(f"技能资产不存在：{path}") from error
    except OSError as error:
        raise PrototypeAssetError(f"技能资产读不出来：{path}（{error}）") from error
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError as error:
        raise PrototypeAssetError(f"技能资产不是 UTF-8 编码：{path}") from error
    return text.lstrip('\ufeff').replace('\r\n', '\n').replace('\r', '\n')


def _read_assets(
    base_dir: Path, template_dir: Path, rel_paths: tuple[str, ...] | list[str],
) -> tuple[str, tuple[str, ...]]:
    """
    按清单列的顺序读取要内联的文件。

    Args:
        base_dir: 技能根目录。
        template_dir: 模板目录，清单里的路径相对它。
        rel_paths: 清单列的文件路径。

    Returns:
        二元组 ``(内容, 资产清单)``：各文件内容用空行隔开拼成的一段文本；
        资产清单每项是相对资产目录的路径加内容指纹。

    Raises:
        PrototypeAssetError: 有文件不在技能的资产目录内，或读不出来。
    """
    assets_dir = (base_dir / ASSETS_REL_DIR).resolve()
    blocks: list[str] = []
    sources: list[str] = []
    for rel in rel_paths:
        path = (template_dir / rel).resolve()
        if not path.is_relative_to(assets_dir):
            raise PrototypeAssetError(
                f"模板清单列的文件须在技能的 {ASSETS_REL_DIR.as_posix()}/ 目录内：{template_dir / rel}")
        text = _read_text(path)
        blocks.append(text.strip())
        sources.append(f"{path.relative_to(assets_dir).as_posix()}@{_fingerprint(text)}")
    return '\n\n'.join(blocks), tuple(sources)


def _fingerprint(text: str) -> str:
    """
    计算资产内容的指纹。

    Args:
        text: 资产全文。

    Returns:
        SHA-1 摘要的前 8 位十六进制字符。
    """
    return hashlib.sha1(text.encode('utf-8')).hexdigest()[:8]
# endregion


# region ======== 渲染与校验 ========
def _render(base_dir: Path, name: str, context: dict[str, Any]) -> str:
    """
    用 Jinja2 渲染壳骨架。

    用的是 jinja2 库本身而不是 :class:`baibao.render.template.Jinja2Engine`：
    这里要把语法错误报到具体文件和行号，引擎会把它们包成不带行号的 ValueError。

    模板从技能的资产目录读，``{% extends %}`` / ``{% include %}`` 里的路径相对资产目录
    （如 ``templates/crud/template.html``），所以变体目录的骨架可以继承另一个目录的骨架。
    读法和资产文件一致：去 BOM、行尾统一成 LF。

    Args:
        base_dir: 技能根目录，其下须有 ``references/assets/``。
        name: 模板名，即模板目录名。
        context: 渲染变量。

    Returns:
        渲染后的壳骨架，资产的位置还是槽位标记。

    Raises:
        PrototypeAssetError: 骨架读不出来、有语法错误、继承的模板不存在、用到了没提供的变量，
            或 jinja2 装不上。
    """
    assets_dir = (base_dir / ASSETS_REL_DIR).resolve()
    # 模板名相对资产目录：templates/<名字>/template.html
    where = (TEMPLATES_REL_DIR.relative_to(ASSETS_REL_DIR) / name / TEMPLATE_NAME).as_posix()
    if not (assets_dir / where).is_file():
        raise PrototypeAssetError(f"模板目录里缺骨架 {TEMPLATE_NAME}：{assets_dir / where}")

    try:
        modutil.import_module('jinja2')
    except ImportError as error:
        raise PrototypeAssetError(f"模板引擎 jinja2 不可用：{error}。装上后重试，或退回手工流程") from error
    import jinja2

    class _SkillTemplates(jinja2.BaseLoader):
        """从技能的资产目录读模板，路径相对资产目录，不许读到目录外面去。"""

        def get_source(self, environment: jinja2.Environment, template: str) -> tuple[str, str | None, Any]:
            path = (assets_dir / template).resolve()
            if not path.is_relative_to(assets_dir) or not path.is_file():
                raise jinja2.TemplateNotFound(template)
            return _read_text(path), template, lambda: False

    environment = jinja2.Environment(
        loader=_SkillTemplates(),
        autoescape=True,
        undefined=jinja2.StrictUndefined,
        keep_trailing_newline=True,
    )
    # 加载和渲染放在一起接：骨架里 extends 的父模板是渲染时才去读的，找不到或有语法错误都从渲染这一步抛出来
    try:
        return environment.get_template(where).render(context)
    except jinja2.TemplateNotFound as error:
        raise PrototypeAssetError(
            f"{where} 继承或包含的模板不存在：{error.message}。"
            f"路径相对技能的 {ASSETS_REL_DIR.as_posix()}/ 目录写，如 templates/crud/template.html") from error
    except jinja2.TemplateSyntaxError as error:
        raise PrototypeAssetError(
            f"{error.filename or where} 第 {error.lineno} 行模板语法错误：{error.message}") from error
    except jinja2.UndefinedError as error:
        raise PrototypeAssetError(
            f"{where} 用到了命令没有提供的变量（{error}）。"
            "可用变量见技能 04-html-assets.md「模板目录」一节") from error
    except jinja2.TemplateError as error:
        raise PrototypeAssetError(f"{where} 渲染失败：{error}") from error


def _check_classes(shell: str, css: str, js: str) -> None:
    """
    确认壳骨架用到的 class，在内联的 CSS 里有定义，或是内联 JS 里用到的挂钩类。

    多视图壳的 ``page`` 这类 class 没有样式，只给 ``switchTab`` 当选择器用，
    所以 JS 选择器字符串里出现的 class 也算数。

    Args:
        shell: 渲染后的壳骨架。
        css: 内联的 CSS 全文。
        js: 内联的 JS 全文。

    Raises:
        PrototypeAssetError: 有 class 既没有样式定义，也不是 JS 挂钩。
    """
    used = {name for value in _CLASS_ATTR_RE.findall(shell) for name in value.split()}
    defined = {*_DEFINED_CLASS_RE.findall(css), *_hook_classes(js)}
    missing = sorted(used - defined)
    if missing:
        raise PrototypeAssetError(
            f"壳骨架用到的 class 既不在模板内联的 CSS 里，也不是内联 JS 用到的挂钩类：{', '.join(missing)}。"
            "把缺的样式补进清单列的 CSS，或改掉骨架里的 class")


def _hook_classes(js: str) -> set[str]:
    """
    收集一段 JS 里当挂钩用的 class 名。

    Args:
        js: JS 全文。

    Returns:
        class 名的集合。
    """
    return {dotted.rstrip('-') or toggled for dotted, toggled in _HOOK_RE.findall(js)}


def _check_functions(shell: str, js: str) -> None:
    """
    确认壳骨架的事件属性里调用的函数，在内联的 JS 里都有声明（浏览器自带的除外）。

    Args:
        shell: 渲染后的壳骨架。
        js: 内联的 JS 全文。

    Raises:
        PrototypeAssetError: 有函数没有声明。
    """
    missing: set[str] = set()
    for quoted, singly in _HANDLER_RE.findall(shell):
        for name in _CALL_RE.findall(quoted or singly):
            if name not in _JS_RESERVED and name not in _JS_BUILTINS and not _declares(js, name):
                missing.add(name)
    if missing:
        raise PrototypeAssetError(
            f"壳骨架的事件属性调用了内联 JS 里没有声明的函数：{', '.join(sorted(missing))}。"
            "把函数补进清单列的 JS，或改掉骨架里的调用")


def _declares(js: str, name: str) -> bool:
    """
    判断一段 JS 里是否声明了某个函数：``function`` 声明，或 ``const`` / ``let`` / ``var`` 赋值。

    Args:
        js: JS 全文。
        name: 函数名。

    Returns:
        声明了返回 True。
    """
    escaped = re.escape(name)
    return re.search(rf'\bfunction\s+{escaped}\s*\(|\b(?:const|let|var)\s+{escaped}\s*=', js) is not None


def _check_inline_blocks(shell: str, content: str, name: str) -> None:
    """
    确认内联完的产物里 style / script 块是完整的，AI 往里续写的内容不会被悄悄吞掉。

    查两样。一是起止标签：内联前后 style / script 的起止标签数量得一样，多了或少了说明骨架或资产的
    注释里带了闭合标签字样，内联后会把块从那里截断。二是 style 块里的 CSS 注释都成对闭合：
    没闭合的注释会把它后面写的业务样式全吞掉，页面不报错、只是样式不生效，肉眼和断言都难查。

    Args:
        shell: 渲染后的壳骨架，资产的位置还是槽位标记。
        content: 填入资产后的 HTML 全文。
        name: 模板名，只用于报错。

    Raises:
        PrototypeAssetError: style / script 的起止标签在内联前后数量不一样，或 style 块里有没闭合的 CSS 注释。
    """
    for tag, label in (('style', 'style 块'), ('script', 'script 块')):
        opening = re.compile(rf'<{tag}\b', re.IGNORECASE)
        closing = re.compile(rf'</{tag}\s*>', re.IGNORECASE)
        before = (len(opening.findall(shell)), len(closing.findall(shell)))
        after = (len(opening.findall(content)), len(closing.findall(content)))
        if before != after:
            raise PrototypeAssetError(
                f"模板 {name} 内联资产后{label}的起止标签变了（内联前 {before[0]} 开 {before[1]} 收，"
                f"内联后 {after[0]} 开 {after[1]} 收）：多半是骨架或资产的注释里带了这对标签的字样，内联后会把块截断")

    for block in _STYLE_BLOCK_RE.finditer(content):
        body = block.group(1)
        start = 0
        while (opener := body.find('/*', start)) >= 0:
            closer = body.find('*/', opener + 2)
            if closer < 0:
                line = content.count('\n', 0, block.start(1) + opener) + 1
                text = content.splitlines()[line - 1].strip()
                raise PrototypeAssetError(
                    f"模板 {name} 内联资产后 style 块里有没闭合的 CSS 注释（产物第 {line} 行：{text[:60]}）："
                    "从那一行往后写的业务样式都会被它吞掉，把它补成 */")
            start = closer + 2


def _fill_slots(
    shell: str, blocks: dict[str, str], manifest: TemplateManifest, template_dir: Path,
) -> str:
    """
    把槽位标记换成资产内容，并确认清单列的文件都有处可放。

    用回调做替换，资产里的反斜杠不会被当成转义。

    Args:
        shell: 渲染后的壳骨架。
        blocks: 槽位名到填入内容的映射。
        manifest: 模板清单，用来核对列了的文件都有槽位。
        template_dir: 模板目录，只用于报错。

    Returns:
        原型壳 HTML 全文。

    Raises:
        PrototypeAssetError: 有不认识的槽位、同一槽位出现多次、清单列了文件却没有对应槽位，
            或填完还剩槽位样子的标记。
    """
    where = f"模板 {manifest.name} 的 {TEMPLATE_NAME}"
    seen: set[str] = set()

    def fill(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in blocks:
            raise PrototypeAssetError(f"{where} 里有不认识的槽位「{name}」，可用：{', '.join(blocks)}")
        if name in seen:
            raise PrototypeAssetError(f"{where} 里的槽位 {name} 出现了不止一次")
        seen.add(name)
        return blocks[name]

    content = _SLOT_RE.sub(fill, shell)
    leftover = _SLOT_COMMENT_RE.search(content)
    if leftover is not None:
        raise PrototypeAssetError(f"{where} 里有没认出来的槽位标记：{leftover.group(0)}")
    for name, listed in (('css', manifest.css), ('js', manifest.js)):
        if listed and name not in seen:
            raise PrototypeAssetError(f"{where} 里没有槽位 <!-- @slot {name} -->，清单列的文件没处放")
    return content
# endregion
