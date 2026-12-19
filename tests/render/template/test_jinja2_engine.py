"""Jinja2Engine 的报错口径：接口文档承诺「模板语法错误或变量缺失抛 ValueError」，这里守住它。"""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from baibao.render.template import Jinja2Engine, render_string_to_string


def _render(template: str, engine: Jinja2Engine | None = None, **variables: object) -> str:
    """
    用严格模式（默认配置）渲染一段模板字符串，返回渲染结果。
    """
    output = io.StringIO()
    (engine or Jinja2Engine(auto_escape=False)).render_stream_to_stream(
        io.StringIO(template), output, **variables)
    return output.getvalue()


def test_renders_variables_and_loops() -> None:
    """
    正常模板：变量、循环、条件都渲染出来，结果原样写进输出流。
    """
    template = '你好 {{ name }}：{% for item in items %}{{ item }}{% if not loop.last %}、{% endif %}{% endfor %}'

    assert _render(template, name='张三', items=['a', 'b']) == '你好 张三：a、b'


def test_syntax_error_raises_value_error_with_line_number() -> None:
    """
    语法错误抛 ValueError（不把 jinja2.TemplateSyntaxError 漏给调用方），信息里带出错的行号和原话。
    """
    with pytest.raises(ValueError, match=r"模板语法错误: 第 3 行 .*'end of print statement'") as info:
        _render('第一行\n第二行\n{{ name\n')

    assert type(info.value.__cause__).__name__ == 'TemplateSyntaxError'


def test_undefined_variable_raises_value_error() -> None:
    """
    模板里用了没传的变量：严格模式（默认）下抛 ValueError，信息里带变量名。
    变量缺失要到渲染那一步才报，以前漏出来的是 jinja2.UndefinedError，和接口文档对不上。
    """
    with pytest.raises(ValueError, match="模板变量缺失: 'name' is undefined") as info:
        _render('你好 {{ name }}')

    assert type(info.value.__cause__).__name__ == 'UndefinedError'


def test_undefined_variable_raises_value_error_at_every_entry(tmp_path: Path) -> None:
    """
    基类上的包装方法和模块级函数最终都走 render_stream_to_stream，几个入口的报错口径要一致。
    """
    engine = Jinja2Engine(auto_escape=False)
    template = tmp_path / 'tpl.html'
    template.write_text('你好 {{ name }}', encoding='utf-8')

    with pytest.raises(ValueError, match='模板变量缺失'):
        engine.render_string_to_string('你好 {{ name }}')
    with pytest.raises(ValueError, match='模板变量缺失'):
        engine.render_file_to_string(str(template))
    with pytest.raises(ValueError, match='模板变量缺失'):
        render_string_to_string('你好 {{ name }}')


def test_undefined_variable_renders_as_empty_when_not_strict() -> None:
    """
    undefined 配成 undefined（非严格）时，缺的变量渲染成空串、不报错：严格与否仍由构造参数决定。
    """
    engine = Jinja2Engine(auto_escape=False, undefined='undefined')

    assert _render('你好 {{ missing }}！', engine=engine) == '你好 ！'


def test_syntax_error_in_extended_template_names_that_file(tmp_path: Path) -> None:
    """
    父模板（extends）是渲染时才加载的，它的语法错误同样转成 ValueError，信息里带父模板的文件名和行号。
    """
    (tmp_path / 'base.html').write_text('第一行\n{% if %}\n', encoding='utf-8')
    engine = Jinja2Engine(template_dir=str(tmp_path), auto_escape=False)

    with pytest.raises(ValueError, match=r'模板语法错误: .*base\.html 第 2 行') as info:
        engine.render_string_to_string('{% extends "base.html" %}')

    assert type(info.value.__cause__).__name__ == 'TemplateSyntaxError'


def test_missing_included_template_is_not_wrapped(tmp_path: Path) -> None:
    """
    include 的模板文件不存在属于「文件找不到」：原样抛 jinja2.TemplateNotFound（它也是 OSError 的子类），
    不包成 ValueError。
    """
    engine = Jinja2Engine(template_dir=str(tmp_path), auto_escape=False)

    with pytest.raises(OSError, match='missing'):
        engine.render_string_to_string('{% include "missing.html" %}')
