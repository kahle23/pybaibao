"""web_check 命令的单元测试：注册、帮助、参数校验、执行（打本地服务 + ping 桩，不依赖外网）。

放在 tests/net/web/ 下是为了共用本地 HTTP 服务夹具。
"""

import argparse
import json
import socket
from pathlib import Path

import pytest
from pykunlun.cli import CliContext

import baibao.net.web.check as wc
from baibao.cli import command_manager
from baibao.cli.argtypes import positive_float, positive_int
from baibao.cli.web_check_command import (
    DEFAULT_OUT_DIR,
    WebCheckCommand,
    _parse_streams,
    _pick_user_agent,
)
from baibao.net.web.http_timing import BROWSER_USER_AGENT, USER_AGENT
from baibao.net.web.probes import PingStats


def test_registered_without_abbr() -> None:
    """按命令名可取到（大小写不敏感）；新命令默认不加缩写，wc 这类短名解析不到它。"""
    cmd = command_manager.get_command("web_check")
    assert isinstance(cmd, WebCheckCommand) and cmd.abbr is None
    assert command_manager.get_command("WEB_CHECK") is cmd
    assert command_manager.get_command("wc") is None


def test_no_args_shows_usage_and_fails(capsys: pytest.CaptureFixture[str]) -> None:
    """不带参数：打印用法并按失败返回（框架 exit 1）。"""
    assert WebCheckCommand().execute(CliContext([])) is False
    assert "用法: python -m baibao web_check <url> [选项]" in capsys.readouterr().out


def test_help_flag_shows_usage_and_succeeds(capsys: pytest.CaptureFixture[str]) -> None:
    """-h / --help：打印用法并按成功返回。"""
    for flag in ("-h", "--help"):
        assert WebCheckCommand().execute(CliContext([flag])) is True
    assert "--streams" in capsys.readouterr().out


@pytest.mark.parametrize(
    "raw, expected",
    [("4,8", (4, 8)), ("8,4,8", (8, 4)), (" 16 ", (16,)), ("4,8,16", (4, 8, 16))],
)
def test_parse_streams(raw: str, expected: tuple[int, ...]) -> None:
    """并发档位：逗号分隔，重复的去掉；16 路、3 档都还在上限内。"""
    assert _parse_streams(raw) == expected


@pytest.mark.parametrize(
    "raw", ["", "4,x", "0", "-1", ",", "80", "4,80", "17", "1,2,4,8,16"]
)
def test_parse_streams_rejects(raw: str) -> None:
    """并发档位为空、含非整数、含非正数，或超出上限（每档 16 路、最多 4 档）：报参数错误。"""
    with pytest.raises(argparse.ArgumentTypeError):
        _parse_streams(raw)


def test_parse_streams_error_message_names_the_limit() -> None:
    """超限的报错要说清上限在哪、哪一档超了，而不是只说"非法"。"""
    with pytest.raises(argparse.ArgumentTypeError) as over:
        _parse_streams("4,80")
    assert "1~16" in str(over.value) and "80" in str(over.value)
    with pytest.raises(argparse.ArgumentTypeError, match="并发档位最多 4 档"):
        _parse_streams("1,2,4,8,16")


@pytest.mark.parametrize("bad", ["0", "-3", "x"])
def test_positive_types_reject(bad: str) -> None:
    """次数、超时必须是正数。"""
    with pytest.raises(argparse.ArgumentTypeError):
        positive_int(bad)
    with pytest.raises(argparse.ArgumentTypeError):
        positive_float(bad)


def test_positive_types_accept() -> None:
    assert positive_int("5") == 5 and positive_float("2.5") == 2.5


def test_bad_arg_is_unsuccessful(capsys: pytest.CaptureFixture[str]) -> None:
    """argparse 报错（已自己打印用法到 stderr）→ 命令按失败返回。"""
    assert WebCheckCommand().execute(CliContext(["https://example.com", "--runs", "0"])) is False
    assert "--runs" in capsys.readouterr().err


def test_rejects_unsupported_scheme(capsys: pytest.CaptureFixture[str]) -> None:
    """协议不是 http/https：发请求之前就拦下。"""
    assert WebCheckCommand().execute(CliContext(["ftp://example.com/"])) is False


def test_execute_local_site(site: str, tmp_path: Path, no_ping: PingStats,
                            capsys: pytest.CaptureFixture[str],
                            caplog: pytest.LogCaptureFixture) -> None:
    """完整跑一遍：返回成功；摘要在 stdout、探测进度走日志（stderr）；报告与原始数据成对落进 --out 目录。"""
    out = tmp_path / "nested" / "报告"
    ctx = CliContext([f"{site}/", "--quick", "--no-geo", "--no-control", "--out", str(out)])
    assert WebCheckCommand().execute(ctx) is True

    captured = capsys.readouterr()
    assert "==== 检测摘要 ====" in captured.out and "完整报告:" in captured.out
    assert "[异常]" not in captured.out  # 本地服务一切正常，不该有异常级结论
    # 进度不混进 stdout，而是逐行走日志（logutil 的 handler 指向 stderr）
    assert "[3/6] 首页分阶段计时 x1" not in captured.out
    progress = [record.getMessage() for record in caplog.records]
    assert "[1/6] DNS 解析" in progress and "[3/6] 首页分阶段计时 x1" in progress

    names = sorted(p.name for p in out.iterdir())
    assert len(names) == 2
    assert names[0].startswith("data_127.0.0.1_") and names[1].startswith("report_127.0.0.1_")
    data = json.loads((out / names[0]).read_text(encoding="utf-8"))
    assert data["url"] == f"{site}/" and data["fatal"] is None
    assert len(data["home_runs"]) == 1 and [c["streams"] for c in data["conc"]] == [4]


def test_execute_wraps_summary_in_delim(site: str, tmp_path: Path, no_ping: PingStats,
                                        capsys: pytest.CaptureFixture[str]) -> None:
    """框架的 --delim：设了就用它把 stdout 摘要包起来，便于夹杂日志时精准截取。"""
    ctx = CliContext([f"{site}/", "--quick", "--no-geo", "--no-control", "--out", str(tmp_path)])
    ctx.delim_str = "__WEB_CHECK__"  # 框架负责从参数里剥出 --delim 并写入 ctx
    assert WebCheckCommand().execute(ctx) is True
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "__WEB_CHECK__" and lines[-1] == "__WEB_CHECK__"
    assert "==== 检测摘要 ====" in lines[1]


def test_execute_dns_failure_is_unsuccessful(site: str, tmp_path: Path, no_ping: PingStats,
                                             monkeypatch: pytest.MonkeyPatch,
                                             capsys: pytest.CaptureFixture[str]) -> None:
    """域名解析不了：按失败返回；原因在 stdout 摘要里，没做成也留档。"""

    def boom(host: str, port: int | None = None) -> list[str]:
        raise socket.gaierror(11001, "getaddrinfo failed")

    monkeypatch.setattr(wc, "resolve_host", boom)
    ctx = CliContext(["https://nope.invalid/", "--out", str(tmp_path)])
    assert WebCheckCommand().execute(ctx) is False
    out = capsys.readouterr().out
    assert "[异常] 检测中止：域名无法解析: nope.invalid" in out
    assert len(list(tmp_path.iterdir())) == 2  # 没做成也留档


def test_default_out_dir() -> None:
    """默认输出目录在当前目录的 .baibao/tmp/web_check 下（baibao 运行时产物目录，已被 .gitignore 忽略）。"""
    assert DEFAULT_OUT_DIR == ".baibao/tmp/web_check"


def test_pick_user_agent() -> None:
    """默认如实标识工具；--browser-ua 换浏览器 UA；--user-agent 优先于 --browser-ua。"""
    assert _pick_user_agent(None, False) == USER_AGENT
    assert _pick_user_agent(None, True) == BROWSER_USER_AGENT
    assert _pick_user_agent("MyTool/2.0", False) == "MyTool/2.0"
    assert _pick_user_agent("MyTool/2.0", True) == "MyTool/2.0"


@pytest.mark.parametrize(
    "args, expected",
    [
        ([], USER_AGENT),
        (["--browser-ua"], BROWSER_USER_AGENT),
        (["--user-agent", "  MyTool/2.0  "], "MyTool/2.0"),
        (["--browser-ua", "--user-agent", "MyTool/2.0"], "MyTool/2.0"),
    ],
)
def test_execute_user_agent_options(site: str, tmp_path: Path, no_ping: PingStats,
                                    args: list[str], expected: str) -> None:
    """选定的 UA 进到检测结果里（随原始数据落盘）。"""
    ctx = CliContext([f"{site}/", "--quick", "--no-geo", "--no-control", "--out", str(tmp_path), *args])
    assert WebCheckCommand().execute(ctx) is True
    data = json.loads(next(tmp_path.glob("data_*.json")).read_text(encoding="utf-8"))
    assert data["user_agent"] == expected


@pytest.mark.parametrize("bad", ["", "   ", "a\r\nX-Fake: 1"])
def test_rejects_bad_user_agent_before_any_request(site: str, tmp_path: Path, bad: str,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    """UA 为空或含控制字符：发请求之前就报参数错误，不留报告。"""
    ctx = CliContext([f"{site}/", "--out", str(tmp_path), "--user-agent", bad])
    assert WebCheckCommand().execute(ctx) is False
    assert "User-Agent" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


def test_execute_target_file(site: str, tmp_path: Path, no_ping: PingStats) -> None:
    """--target-file：透传为手动指定的吞吐目标，记入结果与原始数据。"""
    chosen = f"{site}/assets/chunk-1.js"
    ctx = CliContext([f"{site}/", "--quick", "--no-geo", "--no-control", "--out", str(tmp_path),
                      "--target-file", chosen])
    assert WebCheckCommand().execute(ctx) is True
    data = json.loads(next(tmp_path.glob("data_*.json")).read_text(encoding="utf-8"))
    assert data["assets"]["target"] == chosen and data["assets"]["target_manual"] is True


def test_rejects_bad_target_file_before_any_request(site: str, tmp_path: Path, no_ping: PingStats,
                                                     caplog: pytest.LogCaptureFixture) -> None:
    """--target-file 不是 http / https 地址：发请求之前就报错，不留报告。"""
    ctx = CliContext([f"{site}/", "--out", str(tmp_path), "--target-file", "ftp://x/big.zip"])
    assert WebCheckCommand().execute(ctx) is False
    assert "仅支持 http / https" in caplog.text
    assert not list(tmp_path.iterdir())
