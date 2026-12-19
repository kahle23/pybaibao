"""rdb_dump 备份相关的单元测试。

不连任何真实的 MySQL / PostgreSQL：只检查拼出来的转储命令、恢复命令和选项文件。
rdb_dump 命令整体的运行，用临时目录里的 SQLite 库走一遍。
"""

import contextlib
import gzip
import io
import json
import os
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path
from typing import Any, cast
from unittest import mock

from pykunlun.cli import CliContext
from pykunlun.db import RdbDumpOptions, RdbDumpProgress

import baibao.db.rdb as rdb_pkg
from baibao.cli import rdb_dump_command as rdc
from baibao.db.rdb import RdbCfg, SqliteClient, mysql_backup, postgresql_backup, rdb_mgr

#: 故意带上双引号、反斜杠和 # 的密码，用来检查选项文件里的转义
PASSWORD = 'p@ss"word\\x#1'

MYSQL_57_VERSION = 'mysqldump  Ver 10.13 Distrib 5.7.44, for Win64 (x86_64)\n'
MYSQL_80_VERSION = 'mysqldump  Ver 8.0.36 for Win64 on x86_64 (MySQL Community Server - GPL)\n'
MARIADB_VERSION = 'mysqldump  Ver 10.19 Distrib 10.11.8-MariaDB, for Linux (x86_64)\n'


def _mysql_cfg(**overrides: Any) -> RdbCfg:
    """一份字段齐全的 MySQL 配置，关键字参数用来覆盖其中几项。"""
    data: dict[str, Any] = {'db_type': 'mysql', 'host': '10.0.0.1', 'port': 3306, 'username': 'backup',
                            'password': PASSWORD, 'database': 'core_serv'}
    data.update(overrides)
    return RdbCfg(**data)


class _MySqlCommandTest(unittest.TestCase):
    """mysqldump / mysql 命令拼装的公共部分：一个当临时目录用的工作目录。"""

    work_dir: Path

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work_dir = Path(tmp.name, 'work')
        self.work_dir.mkdir()

    def build_dump(self, options: RdbDumpOptions | None = None,
                   version: mysql_backup.ClientVersion | None = None, **overrides: Any) -> list[str]:
        """拼出转储命令。version 是打桩的客户端版本，None 表示认不出。"""
        service = mysql_backup.MysqlBackupService()
        with mock.patch.object(mysql_backup, '_client_version', return_value=version):
            return service._build_dump_command(_mysql_cfg(**overrides), options or RdbDumpOptions(),
                                               str(self.work_dir))

    @staticmethod
    def option_file_of(command: list[str]) -> Path:
        """从命令里取出选项文件的路径。"""
        return Path(command[1].split('=', 1)[1])


class TestMysqlDumpCommand(_MySqlCommandTest):
    """mysqldump 的转储命令。"""

    V57 = mysql_backup.ClientVersion(5, 7, False)
    V80 = mysql_backup.ClientVersion(8, 0, False)

    def test_credentials_file_is_first_and_password_off_command_line(self) -> None:
        command = self.build_dump(version=self.V57)
        joined = ' '.join(command)

        self.assertEqual(command[0], 'mysqldump')
        self.assertTrue(command[1].startswith('--defaults-extra-file='))
        option_file = self.option_file_of(command)
        self.assertEqual(option_file.parent, self.work_dir)
        # 密码只出现在选项文件里，命令行上找不到
        self.assertNotIn('password', joined)
        self.assertIn('password=', option_file.read_text(encoding='utf-8'))

    def test_credentials_file_content(self) -> None:
        command = self.build_dump(version=self.V57)
        lines = self.option_file_of(command).read_text(encoding='utf-8').splitlines()

        self.assertEqual(lines, [
            '[client]',
            'host=10.0.0.1',
            'port=3306',
            'user="backup"',
            'password="p@ss\\"word\\\\x#1"',
        ])

    def test_option_file_private(self) -> None:
        """选项文件一创建就只有本人可读（Windows 不区分，不测）。"""
        if os.name == 'nt':
            self.skipTest('Windows 上没有这类权限位')
        option_file = self.option_file_of(self.build_dump(version=self.V57))
        self.assertEqual(stat.S_IMODE(option_file.stat().st_mode), 0o600)

    def test_default_flags(self) -> None:
        command = self.build_dump(version=self.V57)

        for flag in ('--single-transaction', '--quick', '--hex-blob', '--no-tablespaces',
                     '--max-allowed-packet=1G', '--default-character-set=utf8mb4'):
            self.assertIn(flag, command)
        # 只读账号跑不了的参数默认不带
        for flag in ('--routines', '--triggers', '--all-databases'):
            self.assertNotIn(flag, command)
        # 没指定表时，库名是最后一个参数
        self.assertEqual(command[-1], 'core_serv')

    def test_flags_by_client_version(self) -> None:
        """MySQL 8 的客户端多一个关闭列统计的参数；MariaDB 的客户端两个都不加。"""
        v57 = self.build_dump(version=self.V57)
        self.assertIn('--set-gtid-purged=OFF', v57)
        self.assertNotIn('--column-statistics=0', v57)

        v80 = self.build_dump(version=self.V80)
        self.assertIn('--set-gtid-purged=OFF', v80)
        self.assertIn('--column-statistics=0', v80)

        for version in (mysql_backup.ClientVersion(10, 11, True), None):
            with self.subTest(version=version):
                command = self.build_dump(version=version)
                self.assertNotIn('--set-gtid-purged=OFF', command)
                self.assertNotIn('--column-statistics=0', command)
                # 单行大小的上限跟客户端版本无关，都带上
                self.assertIn('--max-allowed-packet=1G', command)

    def test_charset_and_port(self) -> None:
        command = self.build_dump(version=self.V57, charset='utf8', port=None)
        self.assertIn('--default-character-set=utf8', command)
        self.assertNotIn('port=', self.option_file_of(command).read_text(encoding='utf-8'))

    def test_no_password(self) -> None:
        command = self.build_dump(version=self.V57, password=None)
        self.assertNotIn('password=', self.option_file_of(command).read_text(encoding='utf-8'))

    def test_tables(self) -> None:
        command = self.build_dump(RdbDumpOptions(tables=['a', 'b']), self.V57)
        self.assertEqual(command[-3:], ['core_serv', 'a', 'b'])

    def test_exclude_tables(self) -> None:
        command = self.build_dump(RdbDumpOptions(exclude_tables=['base_op_log', 'base_change_log']),
                                  self.V57)
        self.assertIn('--ignore-table=core_serv.base_op_log', command)
        self.assertIn('--ignore-table=core_serv.base_change_log', command)
        self.assertEqual(command[-1], 'core_serv')

    def test_excluded_table_dropped_from_tables(self) -> None:
        """同一张表既在 --tables 里又在 --exclude-tables 里时，以排除为准。"""
        command = self.build_dump(RdbDumpOptions(tables=['a', 'base_op_log'],
                                                exclude_tables=['base_op_log']), self.V57)
        # 只剩 --ignore-table 那一处
        self.assertEqual(' '.join(command).count('base_op_log'), 1)
        self.assertEqual(command[-2:], ['core_serv', 'a'])

    def test_schema_only(self) -> None:
        self.assertIn('--no-data', self.build_dump(RdbDumpOptions(schema_only=True), self.V57))

    def test_extra_args_last(self) -> None:
        """追加的参数排在内置参数之后，这样才能覆盖内置的。"""
        command = self.build_dump(RdbDumpOptions(extra_args=['--routines', '--set-gtid-purged=ON']),
                                  self.V57)
        self.assertEqual(command[-2:], ['--routines', '--set-gtid-purged=ON'])
        # 内置的那个在前
        self.assertLess(command.index('--set-gtid-purged=OFF'), command.index('--set-gtid-purged=ON'))

    def test_bad_table_name(self) -> None:
        for name in ('--all-databases', 'a b', ' '):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.build_dump(RdbDumpOptions(tables=[name]), self.V57)

    def test_missing_required_config(self) -> None:
        for field in ('host', 'username', 'database'):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field):
                self.build_dump(version=self.V57, **{field: None})

    def test_is_dump_complete(self) -> None:
        service = mysql_backup.MysqlBackupService()
        tail = b'INSERT INTO t VALUES (1);\n-- Dump completed on 2026-12-20  3:00:00\n'

        self.assertTrue(service._is_dump_complete(tail, RdbDumpOptions()))
        self.assertFalse(service._is_dump_complete(b'INSERT INTO t VALUES (1);\n', RdbDumpOptions()))
        # 这些参数让 mysqldump 不写完成标记，这时只看退出码
        for arg in ('--compact', '--skip-comments', '--xml'):
            self.assertTrue(service._is_dump_complete(b'no marker', RdbDumpOptions(extra_args=[arg])))

    def test_restore_command(self) -> None:
        service = mysql_backup.MysqlBackupService()
        command = service._build_restore_command(_mysql_cfg(), str(self.work_dir))

        self.assertEqual(command[0], 'mysql')
        self.assertTrue(command[1].startswith('--defaults-extra-file='))
        self.assertEqual(command[-1], 'core_serv')
        self.assertNotIn('password', ' '.join(command))
        self.assertTrue(self.option_file_of(command).is_file())


class TestParseClientVersion(unittest.TestCase):
    """从 mysqldump --version 的输出里认版本。"""

    def test_mysql_57(self) -> None:
        self.assertEqual(mysql_backup._parse_client_version(MYSQL_57_VERSION),
                         mysql_backup.ClientVersion(5, 7, False))

    def test_mysql_80(self) -> None:
        self.assertEqual(mysql_backup._parse_client_version(MYSQL_80_VERSION),
                         mysql_backup.ClientVersion(8, 0, False))

    def test_mariadb(self) -> None:
        self.assertEqual(mysql_backup._parse_client_version(MARIADB_VERSION),
                         mysql_backup.ClientVersion(10, 11, True))

    def test_unknown(self) -> None:
        self.assertIsNone(mysql_backup._parse_client_version('something else'))


class TestPostgresqlCommand(unittest.TestCase):
    """pg_dump / psql 的命令拼装。"""

    def setUp(self) -> None:
        self.service = postgresql_backup.PostgresqlBackupService()
        self.cfg = RdbCfg(db_type='postgresql', host='10.0.0.2', port=5432,
                          username='backup', password='secret', database='app')

    def test_dump_defaults(self) -> None:
        command = self.service._build_dump_command(self.cfg, RdbDumpOptions(), '.')
        self.assertEqual(command[0], 'pg_dump')
        self.assertIn('--dbname=app', command)
        self.assertIn('--format=plain', command)
        self.assertNotIn('secret', ' '.join(command))

    def test_tables_excludes_schema_only(self) -> None:
        options = RdbDumpOptions(tables=['a'], exclude_tables=['big_log'], schema_only=True,
                                 extra_args=['--inserts'])
        command = self.service._build_dump_command(self.cfg, options, '.')
        self.assertEqual(command[-6:], ['--schema-only', '--table', 'a', '--exclude-table', 'big_log',
                                        '--inserts'])

    def test_restore_stops_on_error(self) -> None:
        """psql 默认遇到 SQL 报错也返回 0，必须让它遇错就停。"""
        command = self.service._build_restore_command(self.cfg, '.')
        self.assertEqual(command[0], 'psql')
        self.assertIn('--set=ON_ERROR_STOP=1', command)

    def test_password_in_env(self) -> None:
        env = self.service._get_env(self.cfg)
        assert env is not None
        self.assertEqual(env['PGPASSWORD'], 'secret')
        self.assertIsNone(self.service._get_env(RdbCfg(db_type='postgresql', password=None)))

    def test_missing_required_config(self) -> None:
        with self.assertRaisesRegex(ValueError, 'port'):
            self.service._build_dump_command(RdbCfg(db_type='postgresql'), RdbDumpOptions(), '.')


class TestLoadConfig(unittest.TestCase):
    """rdb_dump 命令取配置：先看配置文件，没有再按实例名取已注册的实例。"""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        # 不去读机器上的 .baibao/rdb.config
        patcher = mock.patch.object(rdb_pkg, '_config_loaded', True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _write(self, content: str, name: str = 'db.config') -> str:
        path = self.dir / name
        path.write_text(content, encoding='utf-8')
        return str(path)

    def test_single_instance_file(self) -> None:
        path = self._write('{"db_type": "mysql", "host": "h", "database": "d"}')
        cfg = rdc._load_config('whatever', path)
        assert cfg is not None
        self.assertEqual((cfg.host, cfg.database), ('h', 'd'))

    def test_grouped_file_picks_named_instance(self) -> None:
        """rdb.config 那样按实例名分组的文件，取 -c 指定的那个。"""
        path = self._write(json.dumps({
            'dev': {'db_type': 'mysql', 'host': 'dev-host', 'database': 'devdb'},
            'pre': {'db_type': 'mysql', 'host': 'pre-host', 'database': 'predb'},
        }))
        cfg = rdc._load_config('pre', path)
        assert cfg is not None
        self.assertEqual((cfg.host, cfg.database), ('pre-host', 'predb'))

    def test_grouped_file_without_named_instance(self) -> None:
        path = self._write('{"dev": {"database": "devdb"}}')
        self.assertIsNone(rdc._load_config('pre', path))

    def test_bad_file(self) -> None:
        for content in ('not json', '[1, 2]', '{"no_such_field": 1}'):
            with self.subTest(content=content):
                self.assertIsNone(rdc._load_config('default', self._write(content)))

    def test_registered_instance(self) -> None:
        for name in list(rdb_mgr.get_registered_names()):
            rdb_mgr.unregister(name)
        self.addCleanup(lambda: [rdb_mgr.unregister(n) for n in list(rdb_mgr.get_registered_names())])
        rdb_mgr.register('pre', SqliteClient(RdbCfg(db_type='sqlite', database='pre.db')))

        cfg = rdc._load_config('pre', str(self.dir / 'no-such-file'))
        assert cfg is not None
        self.assertEqual(cfg.database, 'pre.db')
        self.assertIsNone(rdc._load_config('nope', str(self.dir / 'no-such-file')))


class TestMergeOptions(unittest.TestCase):
    """命令行参数合到实例配置的备份设置上。"""

    def _merge(self, cfg: RdbCfg, *args: str) -> RdbDumpOptions:
        ns = rdc.RdbDumpCommand()._build_parser().parse_args(list(args))
        return rdc._merge_options(cfg, ns)

    def test_defaults(self) -> None:
        self.assertEqual(self._merge(RdbCfg()), RdbDumpOptions())

    def test_file_stem(self) -> None:
        """库名用在备份文件名里：路径只取文件名，特殊字符换成下划线。"""
        self.assertEqual(rdc._file_stem('core_serv'), 'core_serv')
        self.assertEqual(rdc._file_stem('/data/db/core_serv.db'), 'core_serv')
        self.assertEqual(rdc._file_stem(r'C:\data\db\core_serv.db'), 'core_serv')
        self.assertEqual(rdc._file_stem('a b/c:d'), 'c_d')
        self.assertEqual(rdc._file_stem('///'), 'db')

    def test_cli_overrides(self) -> None:
        cfg = RdbCfg(dump_options={'compress': 'xz', 'timeout': 100, 'exclude_tables': ['a']})
        # 以 - 开头的追加参数要写成 --extra-arg=--routines，否则 argparse 会把它当成另一个选项
        options = self._merge(cfg, '--compress', '7z', '--tables', ' x , y ', '--schema-only',
                              '--timeout', '50', '--extra-arg=--routines')
        self.assertEqual(options.compress, '7z')
        self.assertEqual(options.timeout, 50)
        self.assertEqual(options.tables, ['x', 'y'])
        self.assertEqual(options.exclude_tables, ['a'])  # 命令行没写，保持实例配置
        self.assertTrue(options.schema_only)
        self.assertEqual(options.extra_args, ['--routines'])

    def test_untouched_fields_keep_instance_config(self) -> None:
        cfg = RdbCfg(dump_options={'compress': 'xz', 'schema_only': True, 'extra_args': ['--compact']})
        options = self._merge(cfg, '--timeout', '5')
        self.assertEqual(options.compress, 'xz')
        self.assertTrue(options.schema_only)
        self.assertEqual(options.extra_args, ['--compact'])

    def test_no_compress(self) -> None:
        self.assertEqual(self._merge(RdbCfg(dump_options={'compress': '7z'}), '--no-compress').compress,
                         'none')

    def test_bad_dump_options(self) -> None:
        with self.assertRaises(ValueError):
            self._merge(RdbCfg(dump_options={'no_such_key': 1}))


class TestProgressLogger(unittest.TestCase):
    """进度日志：隔够 30 秒才打一条。"""

    def test_logged_at_interval(self) -> None:
        logger = rdc._ProgressLogger()
        with self.assertLogs(rdc.log, level='INFO') as captured:
            logger.report(RdbDumpProgress(raw_size=1, elapsed_seconds=5))
            logger.report(RdbDumpProgress(raw_size=2, elapsed_seconds=29))
            logger.report(RdbDumpProgress(raw_size=3, elapsed_seconds=31))
            logger.report(RdbDumpProgress(raw_size=4, elapsed_seconds=45))
            logger.report(RdbDumpProgress(raw_size=5, elapsed_seconds=62))
        self.assertEqual(len(captured.records), 2)
        self.assertIn('3.0 B', captured.records[0].getMessage())
        self.assertIn('31 秒', captured.records[0].getMessage())
        self.assertIn('5.0 B', captured.records[1].getMessage())


class TestRdbDumpCommand(unittest.TestCase):
    """rdb_dump 命令整体的运行，用临时目录里的 SQLite 库。"""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.db_path = self.dir / 'source.db'
        conn = sqlite3.connect(self.db_path)
        conn.executescript(
            'CREATE TABLE a (id INTEGER);'
            'CREATE TABLE b (id INTEGER);'
            'INSERT INTO a VALUES (1), (2);'
            'INSERT INTO b VALUES (9);'
        )
        conn.commit()
        conn.close()
        self.out_dir = self.dir / 'backups'
        self.out_dir.mkdir()

    def _config(self, **extra: Any) -> str:
        """写一份单实例的配置文件，返回路径。"""
        data: dict[str, Any] = {'db_type': 'sqlite', 'database': str(self.db_path)}
        data.update(extra)
        path = self.dir / 'db.config'
        path.write_text(json.dumps(data), encoding='utf-8')
        return str(path)

    def _run(self, config: str, *args: str) -> tuple[bool, str]:
        """执行命令，返回（是否成功，stdout 的内容）。"""
        ctx = CliContext([])
        ctx.current_args = ['-f', config, *args]
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            ok = rdc.RdbDumpCommand().execute(ctx)
        return bool(ok), stdout.getvalue()

    def _result(self, path: Path) -> dict[str, Any]:
        return cast('dict[str, Any]', json.loads(path.read_text(encoding='utf-8')))

    def test_success(self) -> None:
        ok, stdout = self._run(self._config(), '-o', str(self.out_dir))

        self.assertTrue(ok)
        # stdout 只有一行，是备份文件的路径
        lines = stdout.splitlines()
        self.assertEqual(len(lines), 1)
        output = Path(lines[0])
        self.assertRegex(output.name, r'^sqlite_source_\d{8}_\d{6}\.sql\.gz$')
        self.assertEqual(output.parent, self.out_dir.resolve())
        # 正式文件在，临时文件不在
        self.assertTrue(output.is_file())
        self.assertEqual([p.name for p in self.out_dir.iterdir()], [output.name])
        content = gzip.decompress(output.read_bytes()).decode('utf-8')
        self.assertIn('CREATE TABLE a ', content)
        self.assertRegex(content, r'INSERT INTO "?a"? VALUES\(1\);')

    def test_output_file_and_result_file(self) -> None:
        output = self.out_dir / 'fixed.sql'
        result_file = self.out_dir / 'result.json'
        ok, stdout = self._run(self._config(), '-O', str(output), '--compress', 'none',
                               '--result-file', str(result_file))

        self.assertTrue(ok)
        self.assertEqual(stdout.strip(), str(output.resolve()))
        result = self._result(result_file)
        self.assertTrue(result['success'])
        self.assertEqual(result['output_path'], str(output.resolve()))
        self.assertEqual(result['file_size'], output.stat().st_size)
        self.assertEqual(result['raw_size'], result['file_size'])
        self.assertEqual(result['error_message'], '')
        self.assertGreaterEqual(result['duration'], 0)

    def test_dump_options_in_config_and_cli_override(self) -> None:
        xz = self.out_dir / 'xz.sql.xz'
        self.assertTrue(self._run(self._config(dump_options={'compress': 'xz'}),
                                  '-O', str(xz))[0])
        self.assertEqual(xz.read_bytes()[:6], b'\xfd7zXZ\x00')

        gz = self.out_dir / 'gz.sql.gz'
        ok, _ = self._run(self._config(dump_options={'compress': 'xz'}), '-O', str(gz),
                          '--compress', 'gz')
        self.assertTrue(ok)
        self.assertEqual(gz.read_bytes()[:2], b'\x1f\x8b')

    def test_tables_and_schema_only(self) -> None:
        output = self.out_dir / 'schema.sql'
        ok, _ = self._run(self._config(), '-O', str(output), '--compress', 'none',
                          '--tables', 'a', '--schema-only')
        self.assertTrue(ok)
        content = output.read_text(encoding='utf-8')
        self.assertIn('CREATE TABLE a ', content)
        self.assertNotIn('CREATE TABLE b', content)
        self.assertNotIn('INSERT INTO', content)

    def test_exclude_tables(self) -> None:
        output = self.out_dir / 'no_b.sql'
        ok, _ = self._run(self._config(), '-O', str(output), '--compress', 'none',
                          '--exclude-tables', 'b')
        self.assertTrue(ok)
        content = output.read_text(encoding='utf-8')
        self.assertIn('CREATE TABLE a ', content)
        self.assertNotIn('CREATE TABLE b', content)

    def test_missing_database_writes_failure_result(self) -> None:
        missing = self.dir / 'nope.db'
        path = self.dir / 'missing.config'
        path.write_text(json.dumps({'db_type': 'sqlite', 'database': str(missing)}), encoding='utf-8')
        output = self.out_dir / 'out.sql.gz'
        result_file = self.out_dir / 'result.json'

        ok, stdout = self._run(str(path), '-O', str(output), '--result-file', str(result_file))

        self.assertFalse(ok)
        self.assertEqual(stdout, '')
        self.assertFalse(output.exists())
        self.assertEqual([p.name for p in self.out_dir.iterdir()], ['result.json'])
        result = self._result(result_file)
        self.assertFalse(result['success'])
        self.assertIn('不存在', result['error_message'])

    def test_bad_timeout(self) -> None:
        result_file = self.out_dir / 'result.json'
        ok, _ = self._run(self._config(), '-o', str(self.out_dir), '--timeout', '0',
                          '--result-file', str(result_file))
        self.assertFalse(ok)
        self.assertIn('超时秒数', self._result(result_file)['error_message'])
        self.assertEqual([p.name for p in self.out_dir.iterdir()], ['result.json'])

    def test_bad_dump_options_in_config(self) -> None:
        result_file = self.out_dir / 'result.json'
        ok, _ = self._run(self._config(dump_options={'no_such_key': 1}), '-o', str(self.out_dir),
                          '--result-file', str(result_file))
        self.assertFalse(ok)
        self.assertIn('no_such_key', self._result(result_file)['error_message'])

    def test_result_file_cannot_be_written(self) -> None:
        """备份成功但结果文件写不进去：按失败退出，但备份文件留着。"""
        output = self.out_dir / 'kept.sql'
        # 父路径是个文件，建不出目录来
        bad_result = self.db_path / 'result.json'
        ok, _ = self._run(self._config(), '-O', str(output), '--compress', 'none',
                          '--result-file', str(bad_result))
        self.assertFalse(ok)
        self.assertTrue(output.is_file())

    def test_help(self) -> None:
        ctx = CliContext([])
        ctx.current_args = ['-h']
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            ok = rdc.RdbDumpCommand().execute(ctx)
        self.assertTrue(ok)
        self.assertIn('rdb_dump', stdout.getvalue())
        self.assertIn('--exclude-tables', stdout.getvalue())

    def test_bad_option(self) -> None:
        ctx = CliContext([])
        ctx.current_args = ['--compress', 'zip']
        with contextlib.redirect_stderr(io.StringIO()):
            ok = rdc.RdbDumpCommand().execute(ctx)
        self.assertFalse(ok)

    def test_config_not_found(self) -> None:
        with mock.patch.object(rdb_pkg, '_config_loaded', True):
            ok, _ = self._run(str(self.dir / 'no-such-file'), '-c', 'nope')
        self.assertFalse(ok)
