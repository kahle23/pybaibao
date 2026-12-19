"""
prototype_init 命令 - 按技能里的模板生成 HTML 原型壳，对应技能 ui-prototype-doc-workflow。

技能目录下一种壳一个模板目录（清单 + 壳骨架）。本命令按 ``--tpl`` 指定的目录名读清单，
把清单列的 CSS / JS 原样内联、渲染壳骨架，产出可双击打开的单文件原型壳；
AI 再在壳上写业务内容，不必把几十 KB 的资产读进上下文手工复制。
技能里新增一个模板目录，命令就多一种壳，不用改 baibao；只差几行的变体（如科技风版）也是一个目录，
骨架可以继承另一个目录的。

模板与资产从 ``--base-dir`` 指向的技能根目录读取，baibao 不保存副本。读不到、
或模板与约定不符时命令报错退出，调用方退回技能文档里的手工流程。
"""

import argparse
from pathlib import Path
from typing import Any

from pykunlun.cli import CliContext, Command
from pykunlun.util import logutil

from baibao.ai_agent.skill.prototype import (
    TEMPLATES_REL_DIR,
    TODO_MARK,
    PrototypeAssetError,
    PrototypeSpec,
    find_templates,
    init_prototype,
)

log = logutil.getLogger(__name__)

_MANUAL_HINT = '退回手工流程：按技能 ui-prototype-doc-workflow 的 04-html-assets.md「用法」节里的手工步骤起壳。'


class PrototypeInitCommand(Command):
    """
    按技能里的模板生成 HTML 原型壳。

    模板、清单列的 CSS 与 JS 都来自技能根目录；生成后由 AI 在待填标记处写业务内容。
    """

    # region ======== 参数解析 ========
    def _parse_args(self, args: list[str]) -> argparse.Namespace:
        """
        解析命令行参数。

        Args:
            args: 去掉命令名之后的参数列表。

        Returns:
            解析结果，字段与命令行选项同名（连字符换成下划线）。
        """
        parser = argparse.ArgumentParser(
            prog=f"python -m baibao {self.name}",
            description=self.description,
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        parser.add_argument(
            '--base-dir', required=True,
            help='技能 ui-prototype-doc-workflow 的根目录，其下须有 references/assets/templates/',
        )
        parser.add_argument(
            '--tpl', default=None,
            help='模板名，即技能 references/assets/templates/ 下的目录名；不传则列出可用模板',
        )
        parser.add_argument(
            '--title', default=None,
            help='功能名，写进 <title> 与面包屑',
        )
        parser.add_argument(
            '--out', default=None,
            help='输出 HTML 路径；文件已存在时不覆盖，除非加 --force',
        )
        parser.add_argument(
            '--ver', default=None, dest='version',
            help='原型版本号，如 V1.9.0（不能写成 --version：那是框架级查询 baibao 自身版本号的标记）',
        )
        parser.add_argument(
            '--requirement-id', default=None,
            help='需求号',
        )
        parser.add_argument(
            '--pages', type=int, default=None,
            help='页数，含义由模板清单决定；默认 4，模板没有页数概念时不能传',
        )
        parser.add_argument(
            '--force', action='store_true',
            help='目标文件已存在时覆盖',
        )
        ns = parser.parse_args(args)
        if ns.tpl is not None and not (ns.title and ns.out):
            parser.error('指定 --tpl 时，--title 与 --out 必填')
        return ns
    # endregion

    # region ======== 命令接口 ========
    @property
    def name(self) -> str:
        """
        命令名。
        """
        return 'prototype_init'

    @property
    def description(self) -> str:
        """
        命令的一句话描述，显示在命令清单里。
        """
        return '按技能 ui-prototype-doc-workflow 里的模板生成 HTML 原型壳（CSS / JS 内联 + 壳结构 + 保真度声明占位）'

    @property
    def usage(self) -> str:
        """
        命令的完整用法说明。
        """
        return (
            "python -m baibao prototype_init --base-dir <技能根目录> [--tpl <模板名> --title <功能名> --out <输出.html> [选项]]\n"
            "\n"
            "选项:\n"
            "      --base-dir DIR        技能 ui-prototype-doc-workflow 的根目录（其下须有 references/assets/templates/）\n"
            "      --tpl NAME            模板名，即技能 references/assets/templates/ 下的目录名；不传则列出可用模板\n"
            "      --title STR           功能名，写进 <title> 与面包屑\n"
            "      --out FILE            输出 HTML 路径（已存在时不覆盖，除非 --force）\n"
            "      --ver STR             原型版本号，如 V1.9.0（不要写 --version，那是框架级查询 baibao 自身版本号的标记）\n"
            "      --requirement-id STR  需求号\n"
            "      --pages N             页数，含义由模板清单决定；默认 4，模板没有页数概念时不能传\n"
            "      --force               目标文件已存在时覆盖\n"
            "  -h, --help                显示帮助信息\n"
            "\n"
            "示例:\n"
            "  # 列出技能里可用的模板\n"
            "  python -m baibao prototype_init --base-dir ~/.zcode/skills/ui-prototype-doc-workflow\n"
            "\n"
            "  # 用 multiview 模板生成 4 个视图的原型壳\n"
            "  python -m baibao prototype_init --base-dir ~/.zcode/skills/ui-prototype-doc-workflow \\\n"
            "      --tpl multiview --title \"库存查询\" --ver V1.9.0 --requirement-id 1234 \\\n"
            "      --pages 4 --out \"库存查询-交互原型.html\"\n"
        )

    def execute(self, ctx: CliContext) -> Any:
        """
        按模板生成原型壳并写盘；不传 ``--tpl`` 时只列出可用模板。

        Args:
            ctx: 当前命令行上下文，命令参数经 ``ctx.current_args`` 获取。

        Returns:
            成功返回 True；参数非法、技能侧的模板不可用或写盘失败返回 False。
        """
        ns = self._parse_args(ctx.current_args)
        base_dir = Path(ns.base_dir).expanduser()

        # 找模板、读资产、渲染、写盘
        try:
            if ns.tpl is None:
                return self._list_templates(base_dir)
            result = init_prototype(
                PrototypeSpec(
                    template=ns.tpl, title=ns.title, version=ns.version,
                    requirement_id=ns.requirement_id, pages=ns.pages,
                ),
                base_dir, Path(ns.out).expanduser(), force=ns.force,
            )
        except PrototypeAssetError as error:
            log.error("%s", error)
            log.error(_MANUAL_HINT)
            return False
        except ValueError as error:
            log.error("%s", error)
            self.show_usage()
            return False
        except OSError as error:
            log.error("没有生成原型壳：%s", error)
            return False

        # 回显结果
        log.info("[OK] 已生成原型壳：%s（%.1f KB）", ns.out, len(result.html.encode('utf-8')) / 1024)
        log.info("    模板：%s｜内联资产：%s", ns.tpl, '、'.join(result.sources))
        log.info("    待填「%s」共 %d 处，交付前全文检索清零", TODO_MARK, result.todo_count)
        return True

    def _list_templates(self, base_dir: Path) -> bool:
        """
        列出技能里可用的模板。

        Args:
            base_dir: 技能根目录。

        Returns:
            列出来了返回 True；技能目录下没有模板目录时抛 :class:`PrototypeAssetError`，由调用方处理。

        Raises:
            PrototypeAssetError: 技能目录下没有模板目录。
        """
        templates = find_templates(base_dir)
        if not templates:
            raise PrototypeAssetError(
                f"技能目录下没有找到模板，其下应有 {TEMPLATES_REL_DIR.as_posix()}/<模板名>/：{base_dir}")
        log.info("技能 ui-prototype-doc-workflow 里可用的模板：")
        width = max(len(name) for name in templates)
        for name, description in templates.items():
            log.info("  %-*s %s", width, name, description)
        return True
    # endregion
