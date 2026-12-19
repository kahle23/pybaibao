"""
原型壳脚手架（ai_agent.skill.prototype）的单元测试。

合成技能目录下的找模板、读清单、组装、各失败路径、写盘保护和命令冒烟；
另有一组用本机真实技能目录的集成用例，找不到 ui-prototype-doc-workflow 时自动跳过。

真实技能目录的位置可用环境变量 BAIBAO_TEST_UI_PROTOTYPE_SKILL_DIR 指定。
"""

import json
import logging
import os
import re
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from pykunlun.cli import CliContext
from pykunlun.util import modutil

from baibao.ai_agent.skill.prototype import (
    TODO_MARK,
    PrototypeAssetError,
    PrototypeSpec,
    build_prototype,
    find_templates,
    init_prototype,
    load_manifest,
)
from baibao.ai_agent.skill.prototype.model import (
    ASSETS_REL_DIR,
    DEFAULT_KIND,
    TEMPLATES_REL_DIR,
)
from baibao.cli.prototype_init_command import PrototypeInitCommand

pytest.importorskip('jinja2', reason='壳骨架用 Jinja2 渲染')

_STYLE_RE = re.compile(r'<style>(.*?)</style>', re.DOTALL)
_SCRIPT_RE = re.compile(r'<script>(.*?)</script>', re.DOTALL)

_LIB_CSS = '.frame{display:block}\n.tabs{display:flex}\n.tab{display:inline-block}\n'
_SKIN_CSS = '/* 科技风皮肤 */\n.glow{text-shadow:0 0 8px #0ff}\n'
_COMMON_JS = (
    "function pickTab(i, el){document.querySelectorAll('.page').forEach(p=>p.style.display='none')}\n"
    'function openPanel(id, e){}\n'
    'const closePanel = (id) => {};'
)

_DEMO_MANIFEST = {
    'name': 'demo',
    'description': '演示壳：顶部 Tab 切换多个页',
    'pages': '页数',
    'css': ['../../lib.css'],
    'js': ['../../common.js'],
}
_SKIN_MANIFEST = {
    'name': 'demo-skin',
    'description': '演示壳的皮肤版：骨架继承 demo，多内联一份皮肤',
    'pages': '页数',
    'css': ['../../lib.css', '../../skin.css'],
    'js': ['../../common.js'],
}
_BARE_MANIFEST = {'name': 'bare', 'description': '极简壳', 'kind': '高保真原型', 'css': ['own.css']}

_DEMO_TEMPLATE = '''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<title>{{ doc_title }}</title>
<style>
<!-- @slot css -->
{%- block skin_note %}{% endblock %}
</style>
</head>
<body>
<!-- 内联资产：{{ sources|join('、') }} -->
<div class="frame">{{ title }}｜{{ kind }}｜{{ name }}｜{{ todo }}</div>
<div class="page">
  <div class="tabs">
    {%- for i in range(pages) %}
    <div class="tab" onclick="pickTab({{ i }},this)">{{ circled(i + 1) }} {{ todo }} 页名</div>
    {%- endfor %}
  </div>
</div>
<button onclick="closePanel('panel-x')">关闭</button>
<button onclick="if(event.target===this)openPanel('panel-x',event);alert(event.type);this.blur()">条件</button>
<script>
<!-- @slot js -->
</script>
</body>
</html>
'''
_SKIN_TEMPLATE = '''{# 演示壳的皮肤版：只写和基础壳不同的那一块 #}
{%- extends "templates/demo/template.html" %}
{%- block skin_note %}
/* 科技风皮肤已叠加 */
{%- endblock %}
'''
_BARE_TEMPLATE = '''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<title>{{ doc_title }}</title>
<style>
<!-- @slot css -->
</style>
</head>
<body>
<div class="own">{{ title }} / {{ todo }}</div>
</body>
</html>
'''

_REAL_SKILL_DIRS = (
    Path.home() / '.zcode' / 'skills' / 'ui-prototype-doc-workflow',
    Path.home() / '.claude' / 'skills' / 'ui-prototype-doc-workflow',
    Path.home() / '.agents' / 'skills' / 'ui-prototype-doc-workflow',
)


# region ======== 合成技能目录 ========
def _template_dir(root: Path, name: str) -> Path:
    """
    技能根目录下某个模板的目录。
    """
    return root / TEMPLATES_REL_DIR / name


def _make_skill(root: Path) -> Path:
    """
    在 root 下造一套最小的技能目录，返回技能根目录。

    三个模板：demo 是完整的（页数、JS 都有），demo-skin 是它的皮肤版（骨架继承 demo，多内联一份样式），
    bare 只有自己的一份样式。
    """
    assets = root / ASSETS_REL_DIR
    for name in ('demo', 'demo-skin', 'bare'):
        _template_dir(root, name).mkdir(parents=True)
    (assets / 'lib.css').write_text(_LIB_CSS, encoding='utf-8')
    (assets / 'skin.css').write_text(_SKIN_CSS, encoding='utf-8')
    (assets / 'common.js').write_text(_COMMON_JS, encoding='utf-8')
    (_template_dir(root, 'demo') / 'manifest.json').write_text(
        json.dumps(_DEMO_MANIFEST, ensure_ascii=False), encoding='utf-8')
    (_template_dir(root, 'demo') / 'template.html').write_text(_DEMO_TEMPLATE, encoding='utf-8')
    (_template_dir(root, 'demo-skin') / 'manifest.json').write_text(
        json.dumps(_SKIN_MANIFEST, ensure_ascii=False), encoding='utf-8')
    (_template_dir(root, 'demo-skin') / 'template.html').write_text(_SKIN_TEMPLATE, encoding='utf-8')
    (_template_dir(root, 'bare') / 'manifest.json').write_text(
        json.dumps(_BARE_MANIFEST, ensure_ascii=False), encoding='utf-8')
    (_template_dir(root, 'bare') / 'template.html').write_text(_BARE_TEMPLATE, encoding='utf-8')
    (_template_dir(root, 'bare') / 'own.css').write_text('.own{color:red}\n', encoding='utf-8')
    return root


def _rewrite(path: Path, old: str, new: str) -> None:
    """
    改写文件里的一段文本，改之前确认它确实在。
    """
    text = path.read_text(encoding='utf-8')
    assert old in text, f'{path.name} 里没有 {old!r}'
    path.write_text(text.replace(old, new), encoding='utf-8')


def _write_manifest(root: Path, name: str, manifest: object) -> None:
    """
    重写某个模板的清单。
    """
    (_template_dir(root, name) / 'manifest.json').write_text(
        json.dumps(manifest, ensure_ascii=False), encoding='utf-8')


def _real_skill_dir() -> Path | None:
    """
    找本机的真实技能根目录：环境变量优先，其次几个常见的技能安装位置；找不到返回 None。
    """
    override = os.environ.get('BAIBAO_TEST_UI_PROTOTYPE_SKILL_DIR')
    candidates = [Path(override)] if override else list(_REAL_SKILL_DIRS)
    return next((path for path in candidates if (path / TEMPLATES_REL_DIR).is_dir()), None)
# endregion


# region ======== 找模板与读清单 ========
def test_find_templates_lists_only_dirs_with_manifest(tmp_path: Path) -> None:
    """
    只列带 manifest.json 的目录，按名字排序；没有清单的目录和零散文件不算模板。
    """
    root = _make_skill(tmp_path)
    (root / TEMPLATES_REL_DIR / 'notes').mkdir()
    (root / TEMPLATES_REL_DIR / 'README.md').write_text('说明', encoding='utf-8')

    found = find_templates(root)

    assert list(found) == ['bare', 'demo', 'demo-skin']
    assert found['demo'] == _DEMO_MANIFEST['description']
    assert found['demo-skin'] == _SKIN_MANIFEST['description']


def test_find_templates_is_empty_without_templates_dir(tmp_path: Path) -> None:
    """
    技能根目录下没有模板目录时返回空，不报错。
    """
    assert find_templates(tmp_path) == {}


def test_unknown_template_is_a_usage_error_listing_the_available_ones(tmp_path: Path) -> None:
    """
    模板名不存在按用法错误处理，报错里列出可用的模板，方便照着改。
    """
    with pytest.raises(ValueError, match='没有模板「spa」.*bare.*demo'):
        load_manifest(_make_skill(tmp_path), 'spa')


@pytest.mark.parametrize('name', ['../demo', 'demo/x', 'demo x', '.'])
def test_template_name_must_be_a_plain_directory_name(name: str) -> None:
    """
    模板名只能是目录名，带路径分隔符或空格的直接判非法，不会被拼进路径里。
    """
    with pytest.raises(ValueError, match='模板名'):
        PrototypeSpec(template=name, title='示例').validate()


# 用例表写明类型，表里 lambda 的 root 才有类型；不写的话 pyright strict 下每个 lambda 都报参数类型未知
_BROKEN_MANIFESTS: list[tuple[Callable[[Path], object], str]] = [
    (lambda root: shutil.rmtree(root / TEMPLATES_REL_DIR), r'references/assets/templates'),
    (lambda root: (_template_dir(root, 'demo') / 'manifest.json').unlink(), 'manifest.json'),
    (lambda root: (_template_dir(root, 'demo') / 'template.html').unlink(), '缺骨架 template.html'),
    (lambda root: (_template_dir(root, 'demo') / 'manifest.json').write_text('{oops', encoding='utf-8'),
     'JSON'),
    (lambda root: _write_manifest(root, 'demo', ['demo']), 'JSON 对象'),
    (lambda root: _write_manifest(root, 'demo', {**_DEMO_MANIFEST, 'style': []}), 'style.*可用字段'),
    (lambda root: _write_manifest(root, 'demo', {**_DEMO_MANIFEST, 'name': 'other'}), 'other.*不一致'),
    (lambda root: _write_manifest(root, 'demo', {key: value for key, value in _DEMO_MANIFEST.items()
                                                 if key != 'description'}), 'description'),
    (lambda root: _write_manifest(root, 'demo', {**_DEMO_MANIFEST, 'css': '../../lib.css'}), 'css'),
    (lambda root: _write_manifest(root, 'demo', {**_DEMO_MANIFEST, 'js': [42]}), 'js'),
    (lambda root: _write_manifest(root, 'demo', {**_DEMO_MANIFEST, 'pages': ' '}), 'pages'),
]


@pytest.mark.parametrize(('break_manifest', 'match'), _BROKEN_MANIFESTS)
def test_broken_manifest_is_reported(
    tmp_path: Path, break_manifest: Callable[[Path], object], match: str,
) -> None:
    """
    模板目录缺失、清单缺失、不是合法 JSON、字段不认识或类型不对、name 与目录不一致，都拒绝生成并点明原因。
    """
    root = _make_skill(tmp_path)
    break_manifest(root)

    with pytest.raises(PrototypeAssetError, match=match):
        build_prototype(PrototypeSpec(template='demo', title='示例'), root)


def test_manifest_defaults(tmp_path: Path) -> None:
    """
    清单里没写的项有默认值：档位是交互原型，页数、CSS、JS 都当作没有。
    """
    root = _make_skill(tmp_path)
    _write_manifest(root, 'bare', {'name': 'bare', 'description': '极简壳'})

    manifest = load_manifest(root, 'bare')

    assert manifest.kind == DEFAULT_KIND
    assert manifest.pages is None
    assert manifest.css == () and manifest.js == ()
# endregion


# region ======== 组装 ========
def test_assets_are_inlined_in_manifest_order_and_slots_removed(tmp_path: Path) -> None:
    """
    清单列的 CSS / JS 按顺序原样进 style / script，各只有一块，槽位标记不残留，资产清单带内容指纹。
    """
    result = build_prototype(PrototypeSpec(template='demo', title='示例'), _make_skill(tmp_path))

    assert _STYLE_RE.findall(result.html) == [f'\n{_LIB_CSS.strip()}\n']
    assert _SCRIPT_RE.findall(result.html) == [f'\n{_COMMON_JS}\n']
    assert '@slot' not in result.html and '{%' not in result.html
    assert [re.sub(r'@.*', '', source) for source in result.sources] == ['lib.css', 'common.js']
    assert all(re.fullmatch(r'\w+\.\w+@[0-9a-f]{8}', source) for source in result.sources)
    assert f"内联资产：{'、'.join(result.sources)}" in result.html


@pytest.mark.parametrize(('pages', 'expected'), [(1, ['①']), (None, ['①', '②', '③', '④']), (12, ['(11)', '(12)'])])
def test_pages_drive_loops(tmp_path: Path, pages: int | None, expected: list[str]) -> None:
    """
    pages 传进模板驱动循环：不传用默认的 4；超过 10 的序号退化成 (12) 这种形式。
    """
    html = build_prototype(PrototypeSpec(template='demo', title='示例', pages=pages), _make_skill(tmp_path)).html

    numbers = re.findall(r'class="tab" onclick="pickTab\(\d+,this\)">(\S+)', html)
    assert numbers[-len(expected):] == expected
    assert len(re.findall(r'class="tab"', html)) == (pages or 4)


def test_variant_template_extends_the_base_skeleton(tmp_path: Path) -> None:
    """
    变体模板用 extends 继承基础壳的骨架，只写不同的那几块：清单列的 CSS 按顺序内联，
    补的内容出现在继承来的骨架里，骨架本身还是基础壳的那一份。
    """
    root = _make_skill(tmp_path)
    variant = build_prototype(PrototypeSpec(template='demo-skin', title='示例'), root)
    base = build_prototype(PrototypeSpec(template='demo', title='示例'), root)

    match = _STYLE_RE.search(variant.html)
    assert match is not None
    style = match.group(1)
    assert style.index(_LIB_CSS) < style.index(_SKIN_CSS)
    assert '科技风皮肤已叠加' in variant.html
    assert [re.sub(r'@.*', '', source) for source in variant.sources] == ['lib.css', 'skin.css', 'common.js']
    assert len(re.findall(r'class="tab"', variant.html)) == 4
    assert _SKIN_CSS not in base.html and '科技风皮肤已叠加' not in base.html


def test_pages_for_a_template_without_pages_is_rejected(tmp_path: Path) -> None:
    """
    模板清单没有页数却传了 --pages，判用法错误。
    """
    root = _make_skill(tmp_path)

    with pytest.raises(ValueError, match='bare 不按页数生成'):
        build_prototype(PrototypeSpec(template='bare', title='示例', pages=3), root)


@pytest.mark.parametrize(
    ('version', 'requirement_id', 'expected'),
    [
        ('V1.9.0', '1234', '示例 · 交互原型（V1.9.0 / 需求#1234）'),
        ('V1.9.0', None, '示例 · 交互原型（V1.9.0）'),
        (None, '1234', '示例 · 交互原型（需求#1234）'),
        (None, None, '示例 · 交互原型'),
    ],
)
def test_doc_title_follows_skill_convention(
    tmp_path: Path, version: str | None, requirement_id: str | None, expected: str,
) -> None:
    """
    doc_title 的四种组合：版本与需求号缺哪个就少哪一段。
    """
    spec = PrototypeSpec(template='demo', title='示例', version=version, requirement_id=requirement_id)

    assert f'<title>{expected}</title>' in build_prototype(spec, _make_skill(tmp_path)).html


def test_kind_comes_from_manifest(tmp_path: Path) -> None:
    """
    标题里的档位词取自清单的 kind。
    """
    html = build_prototype(PrototypeSpec(template='bare', title='示例'), _make_skill(tmp_path)).html

    assert '<title>示例 · 高保真原型</title>' in html


def test_user_text_is_html_escaped(tmp_path: Path) -> None:
    """
    功能名、版本和需求号里的 HTML 特殊字符都会被模板引擎转义。
    """
    spec = PrototypeSpec(
        template='demo', title='库存<查询>&"x"', version='<V1>', requirement_id='1&2')

    html = build_prototype(spec, _make_skill(tmp_path)).html

    assert '<title>库存&lt;查询&gt;&amp;&#34;x&#34; · 交互原型（&lt;V1&gt; / 需求#1&amp;2）</title>' in html
    assert '<V1>' not in html and '<查询>' not in html


def test_hook_class_without_styles_passes_when_js_selects_it(tmp_path: Path) -> None:
    """
    没有样式、只给 JS 当选择器的 class（如 page）不算缺失：骨架用了它，内联 JS 里也引用了它。
    """
    result = build_prototype(PrototypeSpec(template='demo', title='示例'), _make_skill(tmp_path))

    assert 'class="page"' in result.html


def test_class_unknown_to_both_css_and_js_is_reported(tmp_path: Path) -> None:
    """
    骨架用了 CSS 里没有、JS 里也没引用的 class 时拒绝生成，报错里点名这个 class。
    """
    root = _make_skill(tmp_path)
    _rewrite(root / ASSETS_REL_DIR / 'lib.css', '.tab{', '.tab-renamed{')

    with pytest.raises(PrototypeAssetError, match='tab'):
        build_prototype(PrototypeSpec(template='demo', title='示例'), root)


def test_handler_function_missing_from_js_is_reported(tmp_path: Path) -> None:
    """
    事件属性里调用的函数在内联 JS 里没有声明时拒绝生成；浏览器自带的函数、关键字、对象方法不算。
    """
    root = _make_skill(tmp_path)
    _rewrite(root / ASSETS_REL_DIR / 'common.js', 'const closePanel = ', 'const shutPanel = ')

    with pytest.raises(PrototypeAssetError, match='closePanel'):
        build_prototype(PrototypeSpec(template='demo', title='示例'), root)
# endregion


# region ======== 资产与模板的问题 ========
def test_missing_asset_names_the_path(tmp_path: Path) -> None:
    """
    清单列的文件不存在时，报错里带出完整路径。
    """
    root = _make_skill(tmp_path)
    (root / ASSETS_REL_DIR / 'skin.css').unlink()

    with pytest.raises(PrototypeAssetError, match='技能资产不存在.*skin.css'):
        build_prototype(PrototypeSpec(template='demo-skin', title='示例'), root)


def test_asset_outside_assets_dir_is_rejected(tmp_path: Path) -> None:
    """
    清单里的路径写到了技能的资产目录之外，即使文件存在也拒绝。
    """
    root = _make_skill(tmp_path)
    (root / 'SKILL.md').write_text('# 技能说明', encoding='utf-8')
    _write_manifest(root, 'demo', {**_DEMO_MANIFEST, 'js': ['../../../SKILL.md']})

    with pytest.raises(PrototypeAssetError, match='references/assets/ 目录内'):
        build_prototype(PrototypeSpec(template='demo', title='示例'), root)


def test_non_utf8_asset_is_reported(tmp_path: Path) -> None:
    """
    资产不是 UTF-8 编码时拒绝生成，报错指向文件。
    """
    root = _make_skill(tmp_path)
    (root / ASSETS_REL_DIR / 'common.js').write_bytes('function pickTab(){} // 注释'.encode('gbk'))

    with pytest.raises(PrototypeAssetError, match='UTF-8.*common.js'):
        build_prototype(PrototypeSpec(template='demo', title='示例'), root)


def test_template_syntax_error_reports_the_line(tmp_path: Path) -> None:
    """
    模板有语法错误时报出模板文件和行号。
    """
    root = _make_skill(tmp_path)
    _rewrite(_template_dir(root, 'demo') / 'template.html', '{%- endfor %}', '')

    with pytest.raises(PrototypeAssetError, match=r'demo/template\.html 第 \d+ 行模板语法错误'):
        build_prototype(PrototypeSpec(template='demo', title='示例'), root)


def test_syntax_error_in_an_extended_template_names_that_file(tmp_path: Path) -> None:
    """
    变体模板继承的基础壳有语法错误时，报错点名基础壳那个文件，不是变体自己的。
    """
    root = _make_skill(tmp_path)
    _rewrite(_template_dir(root, 'demo') / 'template.html', '{%- endfor %}', '')

    with pytest.raises(PrototypeAssetError, match=r'templates/demo/template\.html 第 \d+ 行模板语法错误'):
        build_prototype(PrototypeSpec(template='demo-skin', title='示例'), root)


def test_extending_a_missing_template_is_reported(tmp_path: Path) -> None:
    """
    extends 指向的模板不存在时报错，带上那个路径，并提示路径相对资产目录写。
    """
    root = _make_skill(tmp_path)
    _rewrite(_template_dir(root, 'demo-skin') / 'template.html',
             'templates/demo/template.html', 'templates/nope/template.html')

    with pytest.raises(PrototypeAssetError, match='继承或包含的模板不存在.*templates/nope/template\\.html'):
        build_prototype(PrototypeSpec(template='demo-skin', title='示例'), root)


def test_extended_template_cannot_escape_the_assets_dir(tmp_path: Path) -> None:
    """
    extends 指到资产目录外面时，文件明明存在也当找不到，不会把技能目录外的文件读进来渲染。
    """
    root = _make_skill(tmp_path)
    (root / 'SKILL.md').write_text('# 技能说明', encoding='utf-8')
    _rewrite(_template_dir(root, 'demo-skin') / 'template.html',
             'templates/demo/template.html', '../../SKILL.md')

    with pytest.raises(PrototypeAssetError, match='继承或包含的模板不存在.*SKILL\\.md'):
        build_prototype(PrototypeSpec(template='demo-skin', title='示例'), root)


def test_undefined_variable_is_reported(tmp_path: Path) -> None:
    """
    模板用到命令没有提供的变量时报错点名这个变量。
    """
    root = _make_skill(tmp_path)
    _rewrite(_template_dir(root, 'demo') / 'template.html', '{{ kind }}', '{{ flavour }}')

    with pytest.raises(PrototypeAssetError, match='flavour'):
        build_prototype(PrototypeSpec(template='demo', title='示例'), root)


def test_missing_template_engine_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    模板引擎 jinja2 自动安装失败时，报模板引擎不可用并提示退回手工流程，不抛原始的导入错误。
    """
    def refuse(name: str, *args: object, **kwargs: object) -> object:
        raise ImportError(f'安装 {name} 失败')

    monkeypatch.setattr(modutil, 'import_module', refuse)

    with pytest.raises(PrototypeAssetError, match='jinja2 不可用.*手工流程'):
        build_prototype(PrototypeSpec(template='demo', title='示例'), _make_skill(tmp_path))


@pytest.mark.parametrize(
    ('old', 'new', 'match'),
    [
        ('@slot js -->', '@slot style -->', 'style'),
        ('@slot css -->', '@slot css -->\n<!-- @slot css -->', 'css 出现了不止一次'),
        ('@slot css -->\n', '', '没有槽位 <!-- @slot css -->'),
        ('@slot css -->', '@slotcss -->', '没认出来的槽位标记'),
    ],
)
def test_slot_problems_are_reported(tmp_path: Path, old: str, new: str, match: str) -> None:
    """
    不认识的槽位、重复的槽位、清单列了文件却没有对应槽位、写坏的槽位标记，都拒绝生成。
    """
    root = _make_skill(tmp_path)
    _rewrite(_template_dir(root, 'demo') / 'template.html', old, new)

    with pytest.raises(PrototypeAssetError, match=match):
        build_prototype(PrototypeSpec(template='demo', title='示例'), root)


def test_unclosed_css_comment_in_style_block_is_reported(tmp_path: Path) -> None:
    """
    骨架里业务补充样式区的注释没闭合时拒绝生成，报错点明产物里的行号：
    不拦的话，AI 往那一行后面写的业务样式全被注释吞掉，页面不报错只是样式不生效。
    """
    root = _make_skill(tmp_path)
    _rewrite(_template_dir(root, 'demo') / 'template.html', '</style>',
             '/* 业务补充样式（故意不闭合） -->\n</style>')

    with pytest.raises(PrototypeAssetError, match=r'没闭合的 CSS 注释.*产物第 \d+ 行.*业务补充样式'):
        build_prototype(PrototypeSpec(template='demo', title='示例'), root)


def test_closed_css_comments_in_style_block_pass(tmp_path: Path) -> None:
    """
    style 块里有多段注释、注释跨行时都算闭合，照常生成。
    """
    root = _make_skill(tmp_path)
    _rewrite(root / ASSETS_REL_DIR / 'lib.css', '.frame{',
             '/* 第一段\n   跨行的注释 */\n.tabs{display:flex} /* 第二段 */\n.frame{')

    html = build_prototype(PrototypeSpec(template='demo', title='示例'), root).html

    assert '第二段' in html


@pytest.mark.parametrize(
    ('asset', 'addition', 'match'),
    [
        ('lib.css', '/* 复制进原型后，后面不要再写 </style> */', 'style 块的起止标签变了'),
        ('common.js', "const END_TAG = '</script>';", 'script 块的起止标签变了'),
    ],
)
def test_closing_tag_brought_in_by_asset_is_reported(tmp_path: Path, asset: str, addition: str, match: str) -> None:
    """
    资产里带了所属块的闭合标签字样时拒绝生成：内联后浏览器会在那里把 style / script 块截断，后面的内容全丢。
    """
    root = _make_skill(tmp_path)
    path = root / ASSETS_REL_DIR / asset
    path.write_text(path.read_text(encoding='utf-8') + addition + '\n', encoding='utf-8')

    with pytest.raises(PrototypeAssetError, match=match):
        build_prototype(PrototypeSpec(template='demo', title='示例'), root)


def test_tag_names_mentioned_in_template_comments_are_fine(tmp_path: Path) -> None:
    """
    骨架的 HTML 注释里提到 style / script 标签不算错：注释里的标签不参与配对，内联前后数量一样。
    """
    root = _make_skill(tmp_path)
    _rewrite(_template_dir(root, 'demo') / 'template.html', '<body>',
             '<body>\n<!-- 说明：样式贴进上面的 <style> 块，交互 JS 写在末尾的 <script> 块 -->')

    html = build_prototype(PrototypeSpec(template='demo', title='示例'), root).html

    assert '样式贴进上面的 <style> 块' in html


def test_crlf_and_bom_are_normalised(tmp_path: Path) -> None:
    """
    技能侧文件带 BOM、行尾是 CRLF 时，产物里统一成无 BOM 的 LF，内容逐字保留；被继承的模板也一样。
    """
    root = _make_skill(tmp_path)
    for path in (root / ASSETS_REL_DIR).rglob('*'):
        if path.is_file():
            lf_only = path.read_bytes().replace(b'\r\n', b'\n')
            path.write_bytes(b'\xef\xbb\xbf' + lf_only.replace(b'\n', b'\r\n'))

    html = build_prototype(PrototypeSpec(template='demo', title='示例'), root).html
    variant = build_prototype(PrototypeSpec(template='demo-skin', title='示例'), root).html

    assert '\r' not in html and '\ufeff' not in html
    assert _STYLE_RE.findall(html) == [f'\n{_LIB_CSS.strip()}\n']
    assert '\r' not in variant and '\ufeff' not in variant and '科技风皮肤已叠加' in variant
# endregion


# region ======== 写盘与命令冒烟 ========
def test_init_refuses_to_overwrite_without_force(tmp_path: Path) -> None:
    """
    目标文件已存在时拒绝覆盖，文件内容保持不变。
    """
    out = tmp_path / 'out.html'
    out.write_text('评审到第 12 轮的原型', encoding='utf-8')

    with pytest.raises(FileExistsError):
        init_prototype(PrototypeSpec(template='demo', title='示例'), _make_skill(tmp_path / 'skill'), out)

    assert out.read_text(encoding='utf-8') == '评审到第 12 轮的原型'


def test_init_overwrites_with_force(tmp_path: Path) -> None:
    """
    加 force 后覆盖旧文件，写下去的就是返回的 HTML。
    """
    out = tmp_path / 'out.html'
    out.write_text('旧内容', encoding='utf-8')

    result = init_prototype(
        PrototypeSpec(template='demo', title='示例'), _make_skill(tmp_path / 'skill'), out, force=True)

    assert out.read_bytes() == result.html.encode('utf-8')


def _run_command(*args: str) -> bool:
    """
    用最小上下文桩直接调命令，返回命令结果。
    """
    return PrototypeInitCommand().execute(CliContext(list(args))) is True


def test_command_writes_file_and_creates_parent_dirs(tmp_path: Path) -> None:
    """
    命令冒烟：参数齐全时落盘成功，输出所在的 .asset 目录不存在也一并建出来。
    """
    base_dir = _make_skill(tmp_path / 'skill')
    out = tmp_path / '需求.asset' / '库存查询-交互原型.html'

    assert _run_command('--base-dir', str(base_dir), '--tpl', 'demo', '--title', '库存查询',
                        '--ver', 'V1.9.0', '--requirement-id', '1234', '--pages', '3', '--out', str(out))
    text = out.read_text(encoding='utf-8')
    assert '<title>库存查询 · 交互原型（V1.9.0 / 需求#1234）</title>' in text
    assert len(re.findall(r'class="tab"', text)) == 3


def test_command_lists_templates_when_tpl_is_omitted(tmp_path: Path) -> None:
    """
    命令冒烟：不传 --tpl 时只列出可用模板，成功返回，不要求标题和输出路径。
    """
    assert _run_command('--base-dir', str(_make_skill(tmp_path)))


def test_command_lists_templates_aligned_by_the_longest_name(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    """
    列模板时名字按最长的一个对齐：名字比别的长（如 multiview-tech）时，它的说明不会顶上去错位。
    """
    root = tmp_path / 'skill'
    base_dir = _make_skill(root)
    name = 'a-much-longer-name'
    _template_dir(root, name).mkdir()
    _write_manifest(root, name, {**_DEMO_MANIFEST, 'name': name})

    with caplog.at_level(logging.INFO):
        assert _run_command('--base-dir', str(base_dir))

    listed = [record.getMessage() for record in caplog.records if record.getMessage().startswith('  ')]
    starts = {row.index(text) for row, (_, text) in zip(listed, find_templates(base_dir).items(), strict=True)}
    assert len(listed) == 4
    assert len(starts) == 1


# 用例表写明类型，表里 lambda 的 root 才有类型；不写的话 pyright strict 下每个 lambda 都报参数类型未知
_FAILING_COMMANDS: list[tuple[tuple[str, ...], Callable[[Path], object]]] = [
    (('--tpl', 'demo-skin', '--title', '示例', '--out', '{out}'),
     lambda root: (root / ASSETS_REL_DIR / 'skin.css').unlink()),
    (('--tpl', 'spa', '--title', '示例', '--out', '{out}'), lambda root: None),
    (('--tpl', 'bare', '--title', '示例', '--pages', '3', '--out', '{out}'), lambda root: None),
]


@pytest.mark.parametrize(('args', 'prepare'), _FAILING_COMMANDS)
def test_command_fails_without_writing_a_file(
    tmp_path: Path, args: tuple[str, ...], prepare: Callable[[Path], object],
) -> None:
    """
    命令冒烟：技能资产缺失、模板名不存在、模板不支持所传选项时返回失败，不产生文件。
    """
    base_dir = _make_skill(tmp_path / 'skill')
    prepare(base_dir)
    out = tmp_path / 'out.html'

    assert not _run_command('--base-dir', str(base_dir), *(arg.format(out=out) for arg in args))
    assert not out.exists()


def test_command_fails_when_skill_has_no_templates(tmp_path: Path) -> None:
    """
    命令冒烟：--base-dir 指向的目录下没有模板目录时返回失败。
    """
    out = tmp_path / 'out.html'

    assert not _run_command('--base-dir', str(tmp_path), '--tpl', 'demo', '--title', '示例', '--out', str(out))
    assert not _run_command('--base-dir', str(tmp_path))
    assert not out.exists()


def test_command_fails_instead_of_overwriting(tmp_path: Path) -> None:
    """
    命令冒烟：目标已存在且没加 --force 时返回失败，旧内容还在。
    """
    out = tmp_path / 'out.html'
    out.write_text('旧内容', encoding='utf-8')

    assert not _run_command('--base-dir', str(_make_skill(tmp_path / 'skill')), '--tpl', 'demo',
                            '--title', '示例', '--out', str(out))
    assert out.read_text(encoding='utf-8') == '旧内容'


def test_command_requires_title_and_out_when_tpl_is_given(tmp_path: Path) -> None:
    """
    命令冒烟：传了 --tpl 却缺 --title 或 --out，按参数错误退出。
    """
    base_dir = _make_skill(tmp_path)

    with pytest.raises(SystemExit) as error:
        _run_command('--base-dir', str(base_dir), '--tpl', 'demo', '--title', '示例')
    assert error.value.code == 2


def test_variant_is_chosen_by_template_name_not_by_a_flag(tmp_path: Path) -> None:
    """
    变体靠 --tpl 选目录名，命令上没有叠加样式的开关：传 --tech 按不认识的参数退出。
    """
    base_dir = _make_skill(tmp_path)

    with pytest.raises(SystemExit) as error:
        _run_command('--base-dir', str(base_dir), '--tpl', 'demo', '--title', '示例',
                    '--out', str(tmp_path / 'out.html'), '--tech')
    assert error.value.code == 2
    assert not (tmp_path / 'out.html').exists()
# endregion


# region ======== 真实技能目录 ========
def test_real_skill_templates_generate() -> None:
    """
    用本机真实的 ui-prototype-doc-workflow 目录把它现有的每个模板都生成一遍：
    清单列的文件逐字在内，标记不残留，标题带档位、版本和需求号。
    """
    base_dir = _real_skill_dir()
    if base_dir is None:
        pytest.skip('本机没有 ui-prototype-doc-workflow 技能目录')

    generated = 0
    for name in find_templates(base_dir):
        manifest = load_manifest(base_dir, name)
        result = build_prototype(
            PrototypeSpec(template=name, title='冒烟', version='V1.9.0', requirement_id='1234'), base_dir)
        html = result.html

        assert '@slot' not in html and '{%' not in html
        assert html.count(TODO_MARK) == result.todo_count > 0
        assert len(_STYLE_RE.findall(html)) == 1
        assert len(_SCRIPT_RE.findall(html)) == 1
        assert f'<title>冒烟 · {manifest.kind}（V1.9.0 / 需求#1234）</title>' in html
        for rel in manifest.css:
            source = (_template_dir(base_dir, name) / rel).read_bytes().decode('utf-8').replace('\r\n', '\n')
            assert source.strip() in html, rel
        generated += 1
    assert generated > 0


def test_real_skill_documented_templates_generate_expected_structure() -> None:
    """
    技能文档点名的那八个模板目录都在，并且各自的关键结构成立：多视图的 Tab 数等于页数，
    手机壳角色一的二级页数等于页数减一，单页壳带弹窗骨架，SPA 壳和看板壳的视图页数等于页数，
    SPA 的视图 Tab 条是静态页签、菜单带分组和摆设项、角色切换在顶栏，数据大屏壳不带页数、外链图表库；
    两个科技风版是在基础壳上多内联皮肤、声明多一行视觉风格，基础壳自己不带皮肤。
    """
    base_dir = _real_skill_dir()
    if base_dir is None:
        pytest.skip('本机没有 ui-prototype-doc-workflow 技能目录')

    assert {'crud', 'crud-tech', 'multiview', 'multiview-tech', 'mobile', 'spa', 'dashboard',
            'screen'} <= set(find_templates(base_dir))

    multiview = build_prototype(PrototypeSpec(template='multiview', title='冒烟', pages=5), base_dir).html
    assert len(re.findall(r'class="tab( active)?"', multiview)) == 5

    multiview_tech = build_prototype(PrototypeSpec(template='multiview-tech', title='冒烟', pages=5), base_dir).html
    assert len(re.findall(r'class="tab( active)?"', multiview_tech)) == 5
    assert '--bg-deep' in multiview_tech and '视觉风格（科技风皮肤）' in multiview_tech
    assert '--bg-deep' not in multiview and '视觉风格（科技风皮肤）' not in multiview

    mobile = build_prototype(PrototypeSpec(template='mobile', title='冒烟', pages=6), base_dir).html
    assert len(re.findall(r"^  'r1-screen-\d+':\{title:", mobile, re.MULTILINE)) == 5
    assert 'function renderScreen(id)' in mobile

    crud = build_prototype(PrototypeSpec(template='crud', title='冒烟'), base_dir).html
    assert "onclick=\"closeModal('mask-edit')\"" in crud
    assert '.modal.wide{width:1080px' in crud
    assert '--bg-deep' not in crud and '⑤ 视觉风格' not in crud

    crud_tech = build_prototype(PrototypeSpec(template='crud-tech', title='冒烟'), base_dir).html
    assert '--bg-deep' in crud_tech and '⑤ 视觉风格（科技风皮肤）' in crud_tech
    assert "onclick=\"closeModal('mask-edit')\"" in crud_tech

    spa = build_prototype(PrototypeSpec(template='spa', title='冒烟', pages=5), base_dir).html
    assert len(re.findall(r'class="view( active)?" id="view-\d+"', spa)) == 5
    assert len(re.findall(r'class="view-tab( active)?"', spa)) == 5
    assert len(re.findall(r'class="menu-item child( active)?" data-view="\d+"', spa)) == 5
    assert 'class="menu-group-title"' in spa and 'class="menu-item"' in spa
    assert 'id="roleSwitch"' in spa and 'tab-close' not in spa
    assert 'function openView(n)' in spa and 'function switchRole(r)' in spa

    dashboard = build_prototype(PrototypeSpec(template='dashboard', title='冒烟', pages=3), base_dir).html
    assert len(re.findall(r'class="view( active)?" id="view-\d+"', dashboard)) == 3
    assert len(re.findall(r'class="sidebar-item( active)?" data-view="\d+"', dashboard)) == 3
    assert '--bg-deep' in dashboard and 'function openView(n)' in dashboard

    screen = build_prototype(PrototypeSpec(template='screen', title='冒烟'), base_dir).html
    assert 'echarts.min.js' in screen and 'function bindSeg(' in screen and 'function chart(' in screen
    with pytest.raises(ValueError, match='不能传 --pages'):  # 大屏没有页数
        build_prototype(PrototypeSpec(template='screen', title='冒烟', pages=3), base_dir)
# endregion
