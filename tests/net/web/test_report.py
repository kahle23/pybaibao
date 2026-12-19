"""baibao.net.web.report 单元测试：可读格式化、Markdown 报告、终端摘要、落盘。"""

import json
from pathlib import Path

import pytest

from baibao.net.web._fmt import fmt_alpn, fmt_bs, fmt_bytes, fmt_control, fmt_s
from baibao.net.web.check import (
    THROUGHPUT_MAX_BYTES,
    THROUGHPUT_MAX_SECONDS,
    THROUGHPUT_RANGE_NOTE,
    AssetSummary,
    WebCheckResult,
)
from baibao.net.web.http_timing import USER_AGENT, HttpTiming
from baibao.net.web.probes import ConcurrentResult, GeoInfo, PingStats
from baibao.net.web.report import (
    conclusion_counts,
    render_report,
    render_summary,
    sort_conclusions,
    write_report,
)


def _timing(url: str, **extra: float) -> HttpTiming:
    """带固定阶段耗时的样本；额外字段按名覆盖（如 wire_total=1500）。"""
    timing = HttpTiming(url=url, url_final=url, ip="1.2.3.4", status=200, dns=0.002, tcp=0.05, tls=0.1,
                        server_phase=0.12, body_t=0.01, hop_total=0.282, total=0.282)
    for name, value in extra.items():
        setattr(timing, name, value)
    return timing


def _full() -> WebCheckResult:
    """数据齐全的一次检测：报告的每一节都有东西可渲染。"""
    home = _timing("https://x/", wire_total=1500, body_wire=1200, decoded_bytes=3000)
    home.headers = {"server": "nginx", "content-type": "text/html"}
    home.alpn, home.tls_version = "http/1.1", "TLSv1.3"
    single = _timing("https://x/assets/index-a.js", server_phase=0.1, body_t=0.2, hop_total=0.45,
                     total=0.45, wire_total=200_000, body_wire=199_600, decoded_bytes=600_000)
    return WebCheckResult(
        url="https://x/", host="x", tested_at="2026-12-18 10:00:00", python="3.13.12",
        platform="Windows", runs=1, streams=(2, 4), ip_all=["1.2.3.4"], alpn="h2",
        geo=GeoInfo(country="中国", region="上海", city="上海", org="电信", source="ip-api.com"),
        ping=PingStats(sent=4, recv=4, loss=0.0, times=[0.05, 0.052], min=0.05, avg=0.051, max=0.052),
        home_runs=[home], ttfb_med=0.272, page_med=0.282, server_phase_med=0.12, rtt=0.051,
        server_pure_med=0.069, tls_max=0.1, status=200, home_headers=home.headers,
        assets=AssetSummary(urls=["https://x/assets/index-a.js"], total=1, modulepreload=0,
                            sizes={"https://x/assets/index-a.js": 600_000}, sampled_bytes=600_000,
                            est_wire=200_000.0, target="https://x/assets/index-a.js",
                            est_firstload_sec=1.0, html_bytes=12_000),
        single_runs=[single], single_speed_med=200_000 / 0.45,
        conc=[ConcurrentResult(streams=2, wall=0.5, ok=2, fail=0, agg_speed=800_000, slowest=0.45,
                               per_stream_speed=[444_444, 444_444])],
        dom_speed=8_000_000.0, intl_speed=1_000_000.0,
        dom_speed_same=1_500_000.0, intl_speed_same=300_000.0,
        conclusions=["[正常] 示例结论。"], suggestions=["示例建议。"],
        errors={"ping": "FileNotFoundError: ping"},
    )


def test_fmt_bytes() -> None:
    """B 不带小数，KB 起一位小数；None 显示横线。"""
    assert fmt_bytes(None) == "-"
    assert [fmt_bytes(n) for n in (0, 512, 1024, 1536, 3 * 1024 ** 2, 1024 ** 3)] == [
        "0 B", "512 B", "1.0 KB", "1.5 KB", "3.0 MB", "1.0 GB",
    ]


def test_fmt_bs() -> None:
    """吞吐在字节量后加 /s；None 与 0 都显示横线（没测出来 / 没下到东西）。"""
    assert fmt_bs(None) == "-" and fmt_bs(0) == "-"
    assert fmt_bs(2048) == "2.0 KB/s"


def test_fmt_s() -> None:
    """不到 10 秒用毫秒整数，10 秒起用秒保留两位；None 显示横线。"""
    assert fmt_s(None) == "-"
    assert [fmt_s(s) for s in (0, 0.15, 1.5, 10, 12.5)] == ["0 ms", "150 ms", "1500 ms", "10.00 s", "12.50 s"]


def test_fmt_control() -> None:
    """有同尺寸速度时括号带出，没有就只给稳态速度。"""
    assert fmt_control(7_000_000, None) == fmt_bs(7_000_000)
    assert fmt_control(7_000_000, 6_100) == f"{fmt_bs(7_000_000)}（同尺寸 {fmt_bs(6_100)}）"


def test_fmt_alpn() -> None:
    """HTTP/2 探测结果：协议写全称，不露 ALPN 的内部代号（h2）；进度日志、摘要、报告共用这一份。"""
    assert fmt_alpn("h2") == "支持（协商到 HTTP/2）"
    assert fmt_alpn("http/1.1") == "未启用（仅 HTTP/1.1）"
    assert fmt_alpn("") == "探测失败/非 HTTPS"


def test_sort_conclusions_keeps_order_within_a_level() -> None:
    """结论按级别重排（前提 → 异常 → 注意 → 建议 → 正常 → 提示），同级保持原顺序；没标签的排最后。"""
    raw = ["[正常] a", "[注意] b", "没标签", "[前提] c", "[注意] d", "[异常] e", "[建议] f", "[提示] g"]
    assert sort_conclusions(raw) == ["[前提] c", "[异常] e", "[注意] b", "[注意] d", "[建议] f",
                                     "[正常] a", "[提示] g", "没标签"]
    assert raw[0] == "[正常] a"  # 不动原列表


def test_conclusion_counts_only_lists_levels_that_have_entries() -> None:
    """计数只列有条目的级别；没有异常和注意时以"无异常"开头，扫一眼就知道这份结果要不要细看。"""
    assert conclusion_counts(["[异常] a", "[注意] b", "[注意] c", "[正常] d"]) == "异常 1 · 注意 2 · 正常 1"
    assert conclusion_counts(["[前提] a", "[正常] b", "[提示] c"]) == "无异常 · 前提 1 · 正常 1 · 提示 1"
    assert conclusion_counts([]) == "无异常"


def test_render_report_full() -> None:
    """数据齐全：结论打头，其后关键指标、各明细小节与执行异常都在，关键数字落到了对应位置。"""
    md = render_report(_full())
    assert md.startswith("# 网站访问慢检测报告：https://x/")
    for expected in (
        "## 结论", "**无异常 · 正常 1**", "- [正常] 示例结论。", "**处置建议**", "- 示例建议。",
        "| 首字节时间（TTFB） | 272 ms |", "| 服务端处理（已扣网络往返） | 69 ms |",
        "| 网络往返 / 丢包 | 51 ms / 0% |", "| TLS 握手 | 100 ms |", "| 首页状态码 / HTTP/2 | 200 / 支持 |",
        (
            f"| 下载速度 | 单流 {fmt_bs(200_000 / 0.45)}（吞吐目标 {fmt_bytes(200_000)}，速度仅供参考），"
            f"2 并发 {fmt_bs(800_000)} |"
        ),
        f"| 对照（国内 / 国际，同尺寸） | {fmt_bs(1_500_000)} / {fmt_bs(300_000)} |",
        "| 域名 | x |", "| 解析 IP | 1.2.3.4 |", "中国 上海 / 电信（来源 ip-api.com）",
        "| HTTP/2 | 支持（协商到 HTTP/2） |", "| TLS 版本 | TLSv1.3 |", "| Server 头 | nginx |",
        "丢包 **0%**", "## 网络与首页计时", "扣除网络往返（51 ms，取自 ping 平均）后服务端处理 **69 ms**",
        "引用 JS/CSS **1** 个",
        f"- 吞吐目标：`https://x/assets/index-a.js`（同源资源），线上 {fmt_bytes(200_000)}",
        "### 单流", "### 并发", "| 2 | 2/0 |", "### 对照", "三角定位看**同尺寸速度**",
        "## 执行异常", "- ping: FileNotFoundError: ping",
    ):
        assert expected in md, expected
    assert md.count("\n## ") == 7  # 结论、关键指标、基本信息、网络与首页计时、首页与静态资源、下载吞吐、执行异常


def test_report_reading_order() -> None:
    """阅读顺序：标题 → 结论 → 关键指标 → 明细（基本信息、计时、资源、吞吐）→ 执行异常。"""
    md = render_report(_full())
    order = ["# 网站访问慢检测报告", "## 结论", "## 关键指标", "## 基本信息", "## 网络与首页计时",
             "## 首页与静态资源", "## 下载吞吐", "### 单流", "### 并发", "### 对照", "## 执行异常"]
    positions = [md.index(heading) for heading in order]
    assert positions == sorted(positions)


def test_report_leads_with_conclusions_sorted_by_severity() -> None:
    """结论按级别重排（要处理的排前面，前提 / 异常 / 注意加粗标签）并给出各级条数，其后才是处置建议和关键指标。"""
    d = _full()
    d.conclusions = ["[正常] a", "[建议] b", "[异常] c", "[提示] d", "[注意] e", "[前提] f"]
    md = render_report(d)
    lines = md.splitlines()
    assert lines[lines.index("## 结论") + 2:lines.index("**处置建议**")] == [
        "**前提 1 · 异常 1 · 注意 1 · 建议 1 · 正常 1 · 提示 1**",
        "",
        "- **[前提]** f",
        "- **[异常]** c",
        "- **[注意]** e",
        "- [建议] b",
        "- [正常] a",
        "- [提示] d",
        "",
    ]


def test_key_metrics_only_list_what_was_measured() -> None:
    """关键指标只列测到的项；什么都没测到就不出这一节，没有数据的明细小节也整节省略。"""
    d = WebCheckResult(url="https://x/", host="x", tested_at="t", python="3", platform="p", runs=1, streams=(4,))
    assert "## 关键指标" not in render_report(d)
    d.status = 200
    md = render_report(d)
    key = md[md.index("## 关键指标"):md.index("## 基本信息")].strip()
    assert key == "## 关键指标\n\n| 指标 | 数值 |\n|---|---|\n| 首页状态码 / HTTP/2 | 200 / - |"
    for missing in ("## 首页与静态资源", "## 下载吞吐", "## 执行异常"):
        assert missing not in md


def test_render_report_without_same_size_controls() -> None:
    """没开对照（或没测出同尺寸速度）：对照小节退回单列速度表，不出"同尺寸"字样。"""
    d = _full()
    d.dom_speed_same = d.intl_speed_same = None
    md = render_report(d)
    assert "| 方向 | 目标 | 速度 |" in md and "同尺寸速度" not in md
    assert f"| 对照（国内 / 国际） | {fmt_bs(8_000_000)} / {fmt_bs(1_000_000)} |" in md


def test_render_report_minimal_and_fatal() -> None:
    """检测没做成：缺的数据位置显示横线或跳过，报告照样能出（留档用）；中止原因与致命结论排在最前面。"""
    d = WebCheckResult(url="http://[::1]:8080/", host="::1", tested_at="t", python="3", platform="p",
                  runs=1, streams=(4,), fatal="域名无法解析: ::1",
                  conclusions=["[异常] 目标完全无法访问。"])
    md = render_report(d)
    assert "# 网站访问慢检测报告：http://[::1]:8080/" in md
    # 标题、测试信息之后紧跟结论：中止原因、各级条数、加粗的致命结论
    assert md.splitlines()[4:10] == [
        "## 结论", "", "**检测中止**：域名无法解析: ::1", "", "**异常 1**", "",
    ]
    assert "- **[异常]** 目标完全无法访问。" in md
    assert "| 域名 | ::1 |" in md and "| 解析 IP | - |" in md
    assert "IP 归属地" not in md  # 没做成就不占行
    assert "ping 未执行。" in md and "没有首页计时数据。" in md
    for missing in ("## 关键指标", "## 首页与静态资源", "## 下载吞吐", "**处置建议**", "## 执行异常"):
        assert missing not in md


def test_render_summary() -> None:
    """摘要顺序同报告：结论 → 处置建议 → 几行关键数字 → 报告路径；对照组带同尺寸速度。"""
    text = render_summary(_full(), Path("r.md"))
    lines = text.splitlines()
    assert lines[:6] == [
        "==== 检测摘要 ====",
        "结论（无异常 · 正常 1）:",
        "[正常] 示例结论。",
        "",
        "处置建议:",
        "- 示例建议。",
    ]
    assert lines[7] == "目标: https://x/  IP: 1.2.3.4  HTTP: 支持（协商到 HTTP/2）"
    assert "ping: 丢包 0% / 平均 51 ms" in lines
    assert "TTFB 中位 272 ms（扣除 RTT 后服务端约 69 ms），TLS 最长 100 ms" in lines
    assert f"单流 {fmt_bs(200_000 / 0.45)}，2并发 {fmt_bs(800_000)}（吞吐目标 {fmt_bytes(200_000)}，速度仅供参考）" in lines
    assert f"对照: 国内 {fmt_control(8_000_000, 1_500_000)} / 国际 {fmt_control(1_000_000, 300_000)}" in lines
    assert lines[-2:] == ["", "完整报告: r.md"]
    assert "完整报告" not in render_summary(_full())  # 没给路径就不加这一行


def test_render_summary_lists_conclusions_in_severity_order_with_counts() -> None:
    """摘要里的结论同样按级别排、带条数；检测中止那行永远第一；没有处置建议就不出这一块。"""
    d = _full()
    d.conclusions, d.suggestions = ["[正常] a", "[异常] b", "[注意] c"], []
    assert render_summary(d).splitlines()[1:5] == [
        "结论（异常 1 · 注意 1 · 正常 1）:", "[异常] b", "[注意] c", "[正常] a",
    ]
    assert "处置建议" not in render_summary(d)
    d.fatal = "首页完全打不开"
    lines = render_summary(d).splitlines()
    assert lines[1:3] == ["结论（异常 2 · 注意 1 · 正常 1）:", "[异常] 检测中止：首页完全打不开"]
    d.fatal = "首页完全打不开"
    lines = render_summary(d).splitlines()
    assert lines[lines.index("结论（异常 2 · 注意 1 · 正常 1）:") + 1] == "[异常] 检测中止：首页完全打不开"


def test_render_report_hides_transfer_speed_for_tiny_body() -> None:
    """body 不到 32 KB 时一次就收完，传输段速度测不准：表格里显示横线而不是离谱的大数。"""
    d = _full()
    d.single_runs = [_timing("https://x/tiny.js", wire_total=4500, body_wire=4000,
                             body_t=0.0001, decoded_bytes=7800)]
    md = render_report(d)
    row = next(line for line in md.splitlines() if line.startswith(f"| 1 | {fmt_bytes(4500)} |"))
    assert row.endswith("| - |")
    assert "body 不到 32 KB 时不显示" in md
    big = next(line for line in render_report(_full()).splitlines()
               if line.startswith(f"| 1 | {fmt_bytes(200_000)} |"))
    assert not big.endswith("| - |")  # 够大的 body 照常显示传输段速度


def test_render_summary_fatal() -> None:
    """检测中止时摘要点明原因。"""
    d = _full()
    d.fatal = "首页完全打不开"
    assert "[异常] 检测中止：首页完全打不开" in render_summary(d)


def test_render_summary_always_states_target_size_and_confidence() -> None:
    """速度行尾始终注明吞吐目标多大、可不可信：太小 → 无参考意义；偏低 → 仅供参考；可靠 → 大小合适。
    不加注的话"单流 20 KB/s"看着像链路出了大问题。"""

    def speed_line(d: WebCheckResult) -> str:
        return next(line for line in render_summary(d).splitlines() if line.startswith("单流 "))

    tiny = _full()
    tiny.single_runs = [_timing("https://x/", wire_total=1500, body_wire=1200)]
    assert speed_line(tiny).endswith(f"（吞吐目标仅 {fmt_bytes(1500)}，速度无参考意义）")

    low = _full()  # 195.3 KB，握手与等首字节占单流耗时 56%
    assert speed_line(low).endswith(f"（吞吐目标 {fmt_bytes(200_000)}，速度仅供参考）")

    ok = _full()
    ok.single_runs = [_timing("https://x/big.js", wire_total=2_000_000, body_wire=2_000_000,
                              total=1.0, hop_total=1.0, body_t=0.85)]
    assert speed_line(ok).endswith(f"（吞吐目标 {fmt_bytes(2_000_000)}，大小合适）")

    none = _full()
    none.single_runs = []
    assert "吞吐目标" not in speed_line(none)  # 没测就不说


def test_render_report_states_throughput_confidence() -> None:
    """吞吐目标一行下面写明速度可不可信及原因；可靠时也明说可信；太小时带上"多大才测得准"。"""
    md = render_report(_full())
    assert "  - 可信度：偏小（握手占耗时 56%），速度仅供参考" in md
    d = _full()
    d.single_runs = [_timing("https://x/big.js", wire_total=2_000_000, body_wire=2_000_000,
                             total=1.0, hop_total=1.0, body_t=0.85)]
    assert "  - 可信度：大小合适，速度数字可信" in render_report(d)
    d.single_runs = [_timing("https://x/", wire_total=1500, body_wire=1200)]
    assert f"  - 可信度：太小，速度数字没有参考意义（{THROUGHPUT_RANGE_NOTE}）" in render_report(d)


def test_render_report_marks_manual_target_and_truncated_download() -> None:
    """手动指定的吞吐目标标"手动指定"；读够上限即停时说明上面的字节数是实际读取量、不是文件大小。"""
    d = _full()
    d.assets.target, d.assets.target_manual = "https://x/static/big.zip", True
    md = render_report(d)
    assert "- 吞吐目标：`https://x/static/big.zip`（手动指定）" in md
    assert "文件较大" not in md

    d.single_runs = [_timing("https://x/static/big.zip", wire_total=16_777_216, body_wire=16_776_800,
                             decoded_bytes=45_000_000, total=2.1, hop_total=2.1, body_t=2.0)]
    d.single_runs[0].truncated = True
    md = render_report(d)
    assert (f"  - 文件较大，每次最多读 {fmt_bytes(THROUGHPUT_MAX_BYTES)} 或传 "
            f"{THROUGHPUT_MAX_SECONDS:g} 秒即停，上面是实际读取量") in md
    assert "| 方向 | 目标 | 稳态速度 | 同尺寸速度 |" in md


def test_render_report_records_user_agent_and_homepage_html_size() -> None:
    """基本信息里记下这次用的 UA（对比 --browser-ua 前后两次结果时要看）；首页 HTML 大小单独带出。"""
    md = render_report(_full())
    assert f"| User-Agent | {USER_AGENT} |" in md
    assert f"- 首页 HTML {fmt_bytes(12_000)}（解码后）" in md

    d = _full()
    d.user_agent = "Mozilla/5.0 (X|Y)"
    assert "| User-Agent | Mozilla/5.0 (X\\|Y) |" in render_report(d)  # 竖线转义，表格不被撑坏
    d.assets.html_bytes = 0
    assert "- 首页 HTML 大小未知" in render_report(d)


def test_render_report_labels_throughput_target() -> None:
    """吞吐目标不是同源资源时标明是首页本身还是跨域资源，免得把别家 CDN 的速度当成本站的。"""
    d = _full()
    d.assets.target = d.url
    assert f"- 吞吐目标：`{d.url}`（首页本身）" in render_report(d)
    d.assets.target = "https://cdn.other.com/a.js"
    assert "- 吞吐目标：`https://cdn.other.com/a.js`（跨域资源）" in render_report(d)


def test_write_report_pairs_md_and_json(tmp_path: Path) -> None:
    """落盘：Markdown 与原始数据 JSON 成对、同一时间戳；JSON 能读回、结构与结果对象一致。"""
    out = tmp_path / "nested" / "out"
    md_path = write_report(_full(), out)
    assert md_path.parent == out and out.is_dir()
    assert md_path.name.startswith("report_x_") and md_path.name.endswith(".md")
    json_path = out / (md_path.name.replace("report_", "data_", 1).removesuffix(".md") + ".json")
    assert sorted(p.name for p in out.iterdir()) == [json_path.name, md_path.name]

    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert data["url"] == "https://x/" and data["fatal"] is None
    assert data["home_runs"][0]["tcp"] == 0.05 and data["conc"][0]["streams"] == 2
    assert data["streams"] == [2, 4] and data["errors"] == {"ping": "FileNotFoundError: ping"}
    assert md_path.read_text(encoding="utf-8").startswith("# 网站访问慢检测报告")


@pytest.mark.parametrize("host", ["::1", "2400:cb00::1", "my host", "a/b"])
def test_write_report_sanitizes_host_in_filename(tmp_path: Path, host: str) -> None:
    """主机名是 IPv6 字面量或含非法字符时，文件名里的冒号/斜杠被替换（Windows 下冒号是数据流分隔符）。"""
    d = WebCheckResult(url=f"http://[{host}]/", host=host, tested_at="t", python="3", platform="p",
                  runs=1, streams=(4,))
    md_path = write_report(d, tmp_path)
    assert md_path.exists()
    assert all(ch not in md_path.name for ch in ":/ ") and md_path.name.startswith("report_")
