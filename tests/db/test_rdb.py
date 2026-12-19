import contextlib
import io
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from typing import TYPE_CHECKING, cast
from unittest import mock

import baibao.db.rdb as rdb_pkg
from baibao.cli.rdb_command import RdbCommand
from baibao.db.rdb import RdbCfg, SqliteClient, rdb_mgr

if TYPE_CHECKING:
    from pykunlun.cli import CliContext


def _reset_registry() -> None:
    """清空模块级管理器的所有已注册实例。"""
    for name in list(rdb_mgr.get_registered_names()):
        rdb_mgr.unregister(name)


class _RdbTestBase(unittest.TestCase):
    """rdb 管理器测试基类：每个用例使用独立的临时 sqlite 文件库。"""

    def setUp(self) -> None:
        _reset_registry()
        self._fd, self._db_path = tempfile.mkstemp(suffix='.db')
        os.close(self._fd)
        # 注册为默认实例（SqliteClient 来自 pykunlun，connect-per-call）
        rdb_mgr.register("default", SqliteClient(RdbCfg(db_type='sqlite', database=self._db_path)))

    def tearDown(self) -> None:
        _reset_registry()
        try:
            os.remove(self._db_path)
        except OSError:
            pass


class TestExecute(_RdbTestBase):
    """测试 manager.execute - 执行 SQL 语句（INSERT、UPDATE、DELETE）"""

    def test_execute_success(self) -> None:
        """执行成功并返回受影响行数"""
        rdb_mgr.execute("CREATE TABLE test (id INTEGER)")
        n = rdb_mgr.execute("INSERT INTO test VALUES (1)")
        self.assertEqual(n, 1)
        self.assertEqual(rdb_mgr.query("SELECT COUNT(*) AS c FROM test"), [{'c': 1}])

    def test_execute_rollback_on_error(self) -> None:
        """出错时回滚，数据不残留"""
        rdb_mgr.execute("CREATE TABLE u (id INTEGER PRIMARY KEY)")
        rdb_mgr.execute("INSERT INTO u VALUES (1)")
        with self.assertRaises(sqlite3.IntegrityError):
            rdb_mgr.execute("INSERT INTO u VALUES (1)")  # 主键冲突
        # 回滚后仍为 1 行
        self.assertEqual(rdb_mgr.query("SELECT COUNT(*) AS c FROM u"), [{'c': 1}])


class TestQuery(_RdbTestBase):
    """测试 manager.query - 执行查询语句"""

    def test_query_success(self) -> None:
        """查询成功并返回 list[dict]"""
        rdb_mgr.execute("CREATE TABLE users (id INTEGER, name TEXT)")
        rdb_mgr.execute("INSERT INTO users VALUES (1, 'test')")
        result = rdb_mgr.query("SELECT * FROM users")
        self.assertEqual(result, [{'id': 1, 'name': 'test'}])

    def test_query_with_params(self) -> None:
        """带参数的查询"""
        rdb_mgr.execute("CREATE TABLE users (id INTEGER, name TEXT)")
        rdb_mgr.execute("INSERT INTO users VALUES (1, 'a')")
        rdb_mgr.execute("INSERT INTO users VALUES (2, 'b')")
        result = rdb_mgr.query("SELECT * FROM users WHERE id = ?", (1,))
        self.assertEqual(result, [{'id': 1, 'name': 'a'}])


class TestNamedInstances(_RdbTestBase):
    """测试按别名注册多个实例"""

    def test_named_instances_isolation(self) -> None:
        """不同别名的实例彼此隔离"""
        fd, p2 = tempfile.mkstemp(suffix='.db')
        os.close(fd)
        try:
            rdb_mgr.register("other", SqliteClient(RdbCfg(db_type='sqlite', database=p2)))
            rdb_mgr.execute("CREATE TABLE t (id INTEGER)", name="default")
            rdb_mgr.execute("INSERT INTO t VALUES (1)", name="default")
            # default 有 t 表，other 没有
            self.assertEqual(rdb_mgr.query("SELECT COUNT(*) AS c FROM t"), [{'c': 1}])
            tables = rdb_mgr.query(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='t'",
                name="other",
            )
            self.assertEqual(tables, [])
        finally:
            try:
                os.remove(p2)
            except OSError:
                pass


class _StubContext:
    """RdbCommand 测试用 CliContext 替身：只实现 print_delim（空操作）。"""

    def print_delim(self) -> None:
        pass


def _ctx() -> "CliContext":
    """
    取测试用的 CliContext 替身。

    替身没有继承真实的 CliContext，直接传给命令对不上参数类型，这里按真实类型转一下。
    """
    return cast("CliContext", _StubContext())


class TestAliases(_RdbTestBase):
    """测试实例别名：按别名 get_client / query，别名冲突跳过，注销清别名。"""

    def test_get_client_by_alias(self) -> None:
        """按别名拿到的是正确实例；--db 传别名的 query 路径等价于实例名。"""
        rdb_mgr.register("prod", SqliteClient(RdbCfg(db_type='sqlite', database=':memory:',
                                                     aliases=['生产库', '线上库'])))
        self.assertIs(rdb_mgr.get_client('生产库'), rdb_mgr.get_client('prod'))
        self.assertEqual(rdb_mgr.query("SELECT 1 AS x", name='线上库'), [{'x': 1}])

    def test_default_instance_unchanged(self) -> None:
        """不传 name 仍走默认实例，别名不影响原行为。"""
        self.assertEqual(rdb_mgr.query("SELECT 1 AS x"), [{'x': 1}])

    def test_alias_collisions_skipped(self) -> None:
        """别名撞实例名、撞其他实例的别名时都被跳过。"""
        rdb_mgr.register("dev", SqliteClient(RdbCfg(db_type='sqlite', database=':memory:')))
        # 撞实例名 dev
        rdb_mgr.register("prod", SqliteClient(RdbCfg(db_type='sqlite', database=':memory:',
                                                     aliases=['dev', '生产库'])))
        self.assertIs(rdb_mgr.get_client('dev'), rdb_mgr.get_client('dev'))
        self.assertNotIn('dev', rdb_mgr._alias_registry)
        # 撞其他实例的别名：先注册者优先
        rdb_mgr.register("other", SqliteClient(RdbCfg(db_type='sqlite', database=':memory:',
                                                      aliases=['生产库'])))
        self.assertIs(rdb_mgr.get_client('生产库'), rdb_mgr.get_client('prod'))

    def test_reregister_and_unregister_clear_aliases(self) -> None:
        """重复注册清旧别名；unregister 同时清别名。"""
        rdb_mgr.register("prod", SqliteClient(RdbCfg(db_type='sqlite', database=':memory:',
                                                     aliases=['旧别名'])))
        rdb_mgr.register("prod", SqliteClient(RdbCfg(db_type='sqlite', database=':memory:',
                                                     aliases=['新别名'])))
        self.assertNotIn('旧别名', rdb_mgr._alias_registry)
        rdb_mgr.unregister("prod")
        self.assertNotIn('新别名', rdb_mgr._alias_registry)
        self.assertEqual(rdb_mgr.get_alias_map().get('prod'), None)

    def test_get_alias_map(self) -> None:
        """get_alias_map 返回实例名到别名列表的映射，无别名的实例为空列表。"""
        rdb_mgr.register("prod", SqliteClient(RdbCfg(db_type='sqlite', database=':memory:',
                                                     aliases=['生产库'])))
        rdb_mgr.register("dev", SqliteClient(RdbCfg(db_type='sqlite', database=':memory:')))
        self.assertEqual(rdb_mgr.get_alias_map(),
                         {'default': [], 'prod': ['生产库'], 'dev': []})


class TestConfigLoader(unittest.TestCase):
    """测试配置加载器：逐实例容错、aliases 形状校验、加载后别名可解析。

    用临时目录自建 .baibao/rdb.config（sqlite 实例，无密码），绝不触碰真实配置。
    """

    def setUp(self) -> None:
        self._orig_cwd = os.getcwd()
        self._orig_flag = rdb_pkg._config_loaded
        self._tmp = tempfile.mkdtemp(prefix='baibao_rdb_loader_')
        os.makedirs(os.path.join(self._tmp, '.baibao'))
        config = {
            "prod": {"db_type": "sqlite", "database": ":memory:", "aliases": ["生产库", "线上库"]},
            "bad": {"db_type": "sqlite", "database": ":memory:", "unknown_field": 1},
            "dev": {"db_type": "sqlite", "database": ":memory:"},
            "weird": {"db_type": "sqlite", "database": ":memory:", "aliases": "not-a-list"},
            "items": {"db_type": "sqlite", "database": ":memory:", "aliases": ["ok别名", 123, "   "]},
        }
        with open(os.path.join(self._tmp, '.baibao', 'rdb.config'), 'w', encoding='utf-8') as f:
            json.dump(config, f, ensure_ascii=False)
        os.chdir(self._tmp)
        rdb_pkg._config_loaded = False
        self._mgr = rdb_pkg.RdbManager(config_loader=rdb_pkg._config_loader)

    def tearDown(self) -> None:
        os.chdir(self._orig_cwd)
        rdb_pkg._config_loaded = self._orig_flag
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_loader_registers_aliases_and_tolerates_errors(self) -> None:
        """坏实例只跳过自己，后续实例仍注册；aliases 形状不对被容忍；别名可解析。"""
        client = self._mgr.get_client('生产库')  # 首次调用：别名在 loader 跑完后才解析得出
        self.assertIs(client, self._mgr.get_client('prod'))
        self.assertIs(self._mgr.get_client('ok别名'), self._mgr.get_client('items'))
        names = self._mgr.get_registered_names()
        # bad（多出不认识字段）之后的 dev 等实例仍被注册
        self.assertIn('dev', names)
        self.assertIn('weird', names)
        self.assertIn('items', names)
        self.assertNotIn('bad', names)
        # aliases 非列表 → 当成空列表；非法项被跳过
        self.assertEqual(self._mgr.get_alias_map(), {
            'prod': ['生产库', '线上库'],
            'dev': [],
            'weird': [],
            'items': ['ok别名'],
        })


class TestRdbListOutput(_RdbTestBase):
    """测试 rdb list 输出格式（有别名/无别名）。

    临时把模块级管理器的 config_loader 置 None，避免触发真实配置加载。
    """

    def setUp(self) -> None:
        super().setUp()
        self._orig_loader = rdb_mgr.get_config_loader()
        rdb_mgr._config_loader = None

    def tearDown(self) -> None:
        rdb_mgr._config_loader = self._orig_loader
        super().tearDown()

    def test_list_with_and_without_aliases(self) -> None:
        rdb_mgr.register("prod", SqliteClient(RdbCfg(db_type='sqlite', database=':memory:',
                                                     aliases=['生产环境', '线上库'])))
        rdb_mgr.register("dev", SqliteClient(RdbCfg(db_type='sqlite', database=':memory:')))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertTrue(RdbCommand()._list_databases(_ctx()))
        out = buf.getvalue()
        self.assertIn("  - prod    别名: 生产环境、线上库", out)
        self.assertIn("  - dev\n", out)
        self.assertNotIn("dev    别名", out)


class TestAliasCommand(unittest.TestCase):
    """测试 rdb alias add/remove：临时目录建配置文件，验证只改目标实例的 aliases。"""

    def setUp(self) -> None:
        self._orig_cwd = os.getcwd()
        self._tmp = tempfile.mkdtemp(prefix='baibao_rdb_alias_')
        os.makedirs(os.path.join(self._tmp, '.baibao'))
        # 4 空格缩进 + 中文 + 末尾换行，覆盖格式保留逻辑
        self._config_path = os.path.join(self._tmp, '.baibao', 'rdb.config')
        self._original = (
            '{\n'
            '    "prod": {\n'
            '        "db_type": "sqlite",\n'
            '        "database": "./prod.db",\n'
            '        "aliases": ["生产库"]\n'
            '    },\n'
            '    "dev": {\n'
            '        "db_type": "sqlite",\n'
            '        "database": "./dev.db"\n'
            '    }\n'
            '}\n'
        )
        with open(self._config_path, 'w', encoding='utf-8') as f:
            f.write(self._original)
        os.chdir(self._tmp)
        self._cmd = RdbCommand()
        # 防御：确认定位到的是临时目录里的配置，绝不允许碰到真实配置
        located = self._cmd._locate_config_file()
        assert located is not None and located.startswith(self._tmp), located

    def tearDown(self) -> None:
        os.chdir(self._orig_cwd)
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _read_config(self) -> str:
        with open(self._config_path, encoding='utf-8') as f:
            return f.read()

    def _read_config_bytes(self) -> bytes:
        with open(self._config_path, 'rb') as f:
            return f.read()

    def test_add_writes_only_target_aliases(self) -> None:
        """add 只改目标实例的 aliases；缩进、其他实例、末尾换行、非 ASCII 保持不变。"""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ok = self._cmd._alias_command(_ctx(), ['add', 'dev', '开发库', '日常库'])
        self.assertTrue(ok)
        self.assertIn("已给实例 dev 添加别名: 开发库、日常库", buf.getvalue())
        out = self._read_config()
        self.assertEqual(
            out,
            '{\n'
            '    "prod": {\n'
            '        "db_type": "sqlite",\n'
            '        "database": "./prod.db",\n'
            '        "aliases": ["生产库"]\n'
            '    },\n'
            '    "dev": {\n'
            '        "db_type": "sqlite",\n'
            '        "database": "./dev.db",\n'
            '        "aliases": ["开发库", "日常库"]\n'
            '    }\n'
            '}\n',
        )

    def test_add_existing_alias_not_a_failure(self) -> None:
        """add 已存在的别名：提示跳过，不算失败，文件不变。"""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ok = self._cmd._alias_command(_ctx(), ['add', 'prod', '生产库'])
        self.assertTrue(ok)
        self.assertEqual(self._read_config(), self._original)

    def test_add_conflict_keeps_file(self) -> None:
        """别名撞实例名/撞其他实例别名：报错，文件不变。"""
        for args in (['add', 'dev', 'prod'], ['add', 'dev', '生产库']):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                ok = self._cmd._alias_command(_ctx(), args)
            self.assertFalse(ok, args)
            self.assertEqual(self._read_config(), self._original, args)

    def test_remove(self) -> None:
        """remove 删掉指定别名，其余不动；删空后保留空数组。"""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ok = self._cmd._alias_command(_ctx(), ['remove', 'prod', '生产库'])
        self.assertTrue(ok)
        self.assertIn("已从实例 prod 移除别名: 生产库", buf.getvalue())
        out = self._read_config()
        self.assertIn('"aliases": []', out)
        self.assertNotIn('生产库', out)

    def test_remove_missing_alias_not_a_failure(self) -> None:
        """remove 不存在的别名：提示跳过，不算失败，文件不变。"""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ok = self._cmd._alias_command(_ctx(), ['remove', 'dev', '不存在的别名'])
        self.assertTrue(ok)
        self.assertEqual(self._read_config(), self._original)

    def test_unknown_instance_keeps_file(self) -> None:
        """实例不存在：报错并列出已有实例名，文件不变。"""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            ok = self._cmd._alias_command(_ctx(), ['add', 'nope', '别名'])
        self.assertFalse(ok)
        self.assertEqual(self._read_config(), self._original)

    def test_add_to_crlf_file_keeps_line_endings(self) -> None:
        """CRLF 行尾文件：插入 aliases 字段后仍保持 CRLF，无混合行尾。"""
        crlf_text = (
            '{\n'
            '  "prod": {\n'
            '    "db_type": "sqlite",\n'
            '    "database": "./prod.db"\n'
            '  },\n'
            '  "dev": {\n'
            '    "db_type": "sqlite",\n'
            '    "database": "./dev.db"\n'
            '  }\n'
            '}\n'
        ).replace('\n', '\r\n')
        with open(self._config_path, 'w', encoding='utf-8', newline='') as f:
            f.write(crlf_text)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ok = self._cmd._alias_command(_ctx(), ['add', 'dev', '开发库'])
        self.assertTrue(ok)
        with open(self._config_path, 'rb') as f:
            raw = f.read()
        self.assertNotIn(b'\n', raw.replace(b'\r\n', b''))  # 无孤立 LF（无混合行尾）
        out = raw.decode('utf-8')
        self.assertIn('"aliases": ["开发库"]', out)
        self.assertIn('    "aliases": ["开发库"]', out)  # 2 空格基准下的内层 4 空格缩进

    def test_self_check_blocks_bad_new_text(self) -> None:
        """写回前自检：new_text 不是合法 JSON 或内容不符 → 命令失败且文件字节不变。"""
        original_bytes = self._read_config_bytes()
        # 场景一：自检文本不是合法 JSON
        with mock.patch.object(self._cmd, '_update_aliases_text', return_value='{"broken"'):
            ok = self._cmd._alias_command(_ctx(), ['add', 'dev', '新别名'])
        self.assertFalse(ok)
        self.assertEqual(self._read_config_bytes(), original_bytes)
        # 场景二：JSON 合法但内容不符（模拟定位错了对象、多改/漏改了别的实例）
        with mock.patch.object(self._cmd, '_update_aliases_text',
                               return_value='{"prod": {}, "dev": {}}'):
            ok = self._cmd._alias_command(_ctx(), ['add', 'dev', '新别名'])
        self.assertFalse(ok)
        self.assertEqual(self._read_config_bytes(), original_bytes)
        # remove 同样受自检保护
        with mock.patch.object(self._cmd, '_update_aliases_text', return_value='not json'):
            ok = self._cmd._alias_command(_ctx(), ['remove', 'prod', '生产库'])
        self.assertFalse(ok)
        self.assertEqual(self._read_config_bytes(), original_bytes)

    def test_update_text_targets_top_level_key(self) -> None:
        """嵌套同名键不干扰：_update_aliases_text 只改顶层实例的 aliases。"""
        text = (
            '{\n'
            '  "outer": {\n'
            '    "prod": {\n'
            '      "db_type": "sqlite"\n'
            '    }\n'
            '  },\n'
            '  "prod": {\n'
            '    "db_type": "sqlite",\n'
            '    "database": "./real.db"\n'
            '  }\n'
            '}\n'
        )
        new_text = self._cmd._update_aliases_text(text, 'prod', ['生产库'])
        cfg = json.loads(new_text)
        self.assertEqual(cfg['prod']['aliases'], ['生产库'])
        self.assertNotIn('aliases', cfg['outer']['prod'])

    def test_add_to_single_line_object_inline(self) -> None:
        """单行实例对象：插入 aliases 在行内完成，不把这一行拆开。"""
        text = '{\n  "e": {"db_type": "sqlite", "database": "e2e.db"}\n}\n'
        new_text = self._cmd._update_aliases_text(text, 'e', ['单行对象'])
        self.assertIn(
            '"e": {"db_type": "sqlite", "database": "e2e.db", "aliases": ["单行对象"]}',
            new_text,
        )
        self.assertEqual(len(new_text.splitlines()), 3)  # 行数不变（除首尾括号行）

    def test_multiline_aliases_style_preserved(self) -> None:
        """原 aliases 为多行数组：保持多行写法与元素缩进；删空时写成一行 []。"""
        text = (
            '{\n'
            '  "dev": {\n'
            '    "db_type": "sqlite",\n'
            '    "database": "./dev.db",\n'
            '    "aliases": [\n'
            '      "开发环境",\n'
            '      "开发库"\n'
            '    ]\n'
            '  }\n'
            '}\n'
        )
        new_text = self._cmd._update_aliases_text(text, 'dev', ['开发环境', '开发库', '新环境'])
        self.assertEqual(
            new_text,
            '{\n'
            '  "dev": {\n'
            '    "db_type": "sqlite",\n'
            '    "database": "./dev.db",\n'
            '    "aliases": [\n'
            '      "开发环境",\n'
            '      "开发库",\n'
            '      "新环境"\n'
            '    ]\n'
            '  }\n'
            '}\n',
        )
        removed = self._cmd._update_aliases_text(text, 'dev', [])
        self.assertIn('"aliases": []', removed)

    def test_cli_add_single_line_and_multiline_formats(self) -> None:
        """CLI 级：单行对象与多行数组两种格式各跑一遍 add。"""
        # 单行对象
        single = '{\n  "e": {"db_type": "sqlite", "database": "e2e.db"}\n}\n'
        with open(self._config_path, 'w', encoding='utf-8', newline='') as f:
            f.write(single)
        ok = self._cmd._alias_command(_ctx(), ['add', 'e', '单行对象'])
        self.assertTrue(ok)
        with open(self._config_path, encoding='utf-8', newline='') as f:
            out = f.read()
        self.assertIn('"e": {"db_type": "sqlite", "database": "e2e.db", "aliases": ["单行对象"]}', out)
        # 多行数组
        multi = (
            '{\n'
            '    "dev": {\n'
            '        "db_type": "sqlite",\n'
            '        "database": "./dev.db",\n'
            '        "aliases": [\n'
            '            "开发环境",\n'
            '            "开发库"\n'
            '        ]\n'
            '    }\n'
            '}\n'
        )
        with open(self._config_path, 'w', encoding='utf-8', newline='') as f:
            f.write(multi)
        ok = self._cmd._alias_command(_ctx(), ['add', 'dev', '新环境'])
        self.assertTrue(ok)
        with open(self._config_path, encoding='utf-8', newline='') as f:
            out = f.read()
        self.assertEqual(
            out,
            '{\n'
            '    "dev": {\n'
            '        "db_type": "sqlite",\n'
            '        "database": "./dev.db",\n'
            '        "aliases": [\n'
            '            "开发环境",\n'
            '            "开发库",\n'
            '            "新环境"\n'
            '        ]\n'
            '    }\n'
            '}\n',
        )
        # 再 remove 到空：写为一行 []
        ok = self._cmd._alias_command(_ctx(),
                                      ['remove', 'dev', '开发环境', '开发库', '新环境'])
        self.assertTrue(ok)
        with open(self._config_path, encoding='utf-8', newline='') as f:
            out = f.read()
        self.assertIn('"aliases": []', out)


if __name__ == '__main__':
    unittest.main()
