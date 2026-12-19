"""
原型壳脚手架：对应技能 ui-prototype-doc-workflow。

技能文档回答"何时画、画成什么样"，本子包负责其中适合交给程序的部分：
按技能里的模板把 CSS 与通用 JS 原样内联、渲染出可双击打开的单文件原型壳，
业务内容留给 AI 在壳上续写。AI 因此不必把几十 KB 的 CSS 和模板读进上下文再手工复制。

一种壳就是技能 ``references/assets/templates/`` 下的一个模板目录（清单 ``manifest.json``
+ 壳骨架 ``template.html``）。baibao 不认识任何具体的壳：技能里新增一个目录，
命令就多一种壳，不用改这里的代码。模板与资产在运行时从技能根目录读取，本子包不保存副本，
技能目录是唯一事实源。

模板与约定对不上时抛 :class:`PrototypeAssetError`，调用方应退回技能文档里的手工流程。
约定见 :mod:`~baibao.ai_agent.skill.prototype.engine` 的模块说明。
"""

from .engine import build_prototype, find_templates, init_prototype, load_manifest
from .model import (
    TEMPLATES_REL_DIR,
    TODO_MARK,
    PrototypeAssetError,
    PrototypeShell,
    PrototypeSpec,
    TemplateManifest,
)

__all__ = [
    'TEMPLATES_REL_DIR',
    'TODO_MARK',
    'PrototypeAssetError',
    'PrototypeShell',
    'PrototypeSpec',
    'TemplateManifest',
    'build_prototype',
    'find_templates',
    'init_prototype',
    'load_manifest',
]
