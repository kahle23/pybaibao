"""
检测结果的呈现：Markdown 报告、终端摘要、落盘。

只做渲染不碰网络；数据结构见 :mod:`baibao.net.web.check`。

报告按"先看结论、再看数字"排：结论 → 关键指标 → 明细。文字尽量少，要看的数字加粗。
"""

import json
import re
from datetime import datetime
from pathlib import Path

from . import _fmt
from .check import (
    CONF_LOW,
    CONF_OK,
    CONF_TOO_SMALL,
    THROUGHPUT_MAX_BYTES,
    THROUGHPUT_MAX_SECONDS,
    THROUGHPUT_RANGE_NOTE,
    TRIAGE_MIN_BYTES,
    WebCheckResult,
    describe_target,
    throughput_confidence,
    throughput_size,
)

# 文件名里只留这些字符（主机名是 IPv6 字面量时带冒号，Windows 下会被当成数据流分隔符）
_UNSAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9.-]")

#: 结论级别的展示顺序：要人先看的排前面。"前提"说明这份结果可不可信（拿到的可能不是真实页面、
#: 吞吐目标是跨域资源），必须最先看到
_SEVERITY_ORDER = ("[前提]", "[异常]", "[注意]", "[建议]", "[正常]", "[提示]")

#: 这些级别的标签在报告里加粗，一眼能扫到
_BOLD_TAGS = frozenset({"[前提]", "[异常]", "[注意]"})


def _alpn_short(alpn: str) -> str:
    """HTTP/2 探测结果的简短描述（报告的关键指标表用）。"""
    if alpn == "h2":
        return "支持"
    if alpn == "http/1.1":
        return "不支持"
    return "-"


def _tag(conclusion: str) -> str | None:
    """取结论行开头的级别标签（如 ``[异常]``）；没有标签返回 None。"""
    close = conclusion.find("]")
    return conclusion[:close + 1] if conclusion.startswith("[") and 0 < close <= 6 else None


def sort_conclusions(conclusions: list[str]) -> list[str]:
    """
    按级别重排结论：前提 → 异常 → 注意 → 建议 → 正常 → 提示，同级保持原顺序。

    Args:
        conclusions: :attr:`WebCheckResult.conclusions`。

    Returns:
        重排后的新列表；没有级别标签的行排在最后。
    """
    rank = {tag: i for i, tag in enumerate(_SEVERITY_ORDER)}
    return sorted(conclusions, key=lambda c: rank.get(_tag(c) or "", len(rank)))


def conclusion_counts(conclusions: list[str]) -> str:
    """
    各级别有几条，形如 ``异常 1 · 注意 2 · 正常 3``：只列有条目的级别，没有异常和注意时以"无异常"开头。

    Args:
        conclusions: 结论列表。

    Returns:
        计数串。
    """
    tags = [_tag(c) or "" for c in conclusions]
    parts = [f"{tag[1:-1]} {tags.count(tag)}" for tag in _SEVERITY_ORDER if tag in tags]
    if "[异常]" not in tags and "[注意]" not in tags:
        parts.insert(0, "无异常")
    return " · ".join(parts)


def _conclusion_line(conclusion: str) -> str:
    """报告里的一行结论：要关注的级别（前提 / 异常 / 注意）把标签加粗。"""
    tag = _tag(conclusion)
    if tag in _BOLD_TAGS:
        return f"- **{tag}**{conclusion[len(tag):]}"
    return f"- {conclusion}"


def _speed_note(d: WebCheckResult) -> str:
    """
    速度数字后面的可信度注记，如 ``（吞吐目标 43.3 KB，速度仅供参考）``。

    目标小或握手慢时速度不能当带宽看，所以只要测了吞吐就注明目标多大、可不可信。

    Args:
        d: 检测结果。

    Returns:
    带括号的注记；没有吞吐数据时为空串。
    """
    if not d.single_runs:
        return ""
    level = throughput_confidence(d)[0]
    verdict = {CONF_TOO_SMALL: "速度无参考意义", CONF_LOW: "速度仅供参考", CONF_OK: "大小合适"}[level]
    only = "仅" if level == CONF_TOO_SMALL else ""
    return f"（吞吐目标{only} {_fmt.fmt_bytes(throughput_size(d))}，{verdict}）"


def _conclusions(d: WebCheckResult) -> list[str]:
    conclusions = sort_conclusions(d.conclusions)
    lines = ["## 结论", ""]
    if d.fatal:
        lines += [f"**检测中止**：{d.fatal}", ""]
    if conclusions:
        lines += [f"**{conclusion_counts(conclusions)}**", ""]
        lines.extend(_conclusion_line(c) for c in conclusions)
    else:
        lines.append("- 没有结论。")
    if d.suggestions:
        lines += ["", "**处置建议**", ""]
        lines.extend(f"- {s}" for s in d.suggestions)
    return lines


def _key_metrics(d: WebCheckResult) -> list[str]:
    rows: list[str] = []
    ping = d.ping
    if d.home_runs:
        rows.append(f"| 首字节时间（TTFB） | {_fmt.fmt_s(d.ttfb_med)} |")
        rows.append(f"| 服务端处理（已扣网络往返） | {_fmt.fmt_s(d.server_pure_med)} |")
    if ping is not None and ping.error is None:
        rows.append(f"| 网络往返 / 丢包 | {_fmt.fmt_s(ping.avg)} / {ping.loss * 100:.0f}% |")
    if d.tls_max:
        rows.append(f"| TLS 握手 | {_fmt.fmt_s(d.tls_max)} |")
    if d.status or d.alpn:
        rows.append(f"| 首页状态码 / HTTP/2 | {d.status or '-'} / {_alpn_short(d.alpn)} |")
    if d.single_runs:
        conc = "，".join(f"{c.streams} 并发 {_fmt.fmt_bs(c.agg_speed)}" for c in d.conc)
        speed = f"单流 {_fmt.fmt_bs(d.single_speed_med)}{_speed_note(d)}" + (f"，{conc}" if conc else "")
        rows.append(f"| 下载速度 | {speed} |")
    if d.dom_speed is not None or d.intl_speed is not None:
        has_same = d.dom_speed_same is not None or d.intl_speed_same is not None
        label = "对照（国内 / 国际，同尺寸）" if has_same else "对照（国内 / 国际）"
        domestic = d.dom_speed_same if has_same and d.dom_speed_same is not None else d.dom_speed
        international = d.intl_speed_same if has_same and d.intl_speed_same is not None else d.intl_speed
        rows.append(f"| {label} | {_fmt.fmt_bs(domestic)} / {_fmt.fmt_bs(international)} |")
    if not rows:
        return []
    return ["## 关键指标", "", "| 指标 | 数值 |", "|---|---|", *rows]


def _basic_info(d: WebCheckResult) -> list[str]:
    last = d.home_runs[-1] if d.home_runs else None
    geo = d.geo
    rows = [
        f"| 域名 | {d.host} |",
        f"| 解析 IP | {', '.join(d.ip_all) or '-'} |",
    ]
    if last and last.ip:
        rows.append(f"| 实际连上的 IP | {last.ip} |")
    if geo:
        rows.append(f"| IP 归属地 | {geo.location} / {geo.org or '-'}（来源 {geo.source}） |")
    elif d.fatal is None:
        # 没查到的原因（跳过 / 查询失败）在"执行异常"里
        rows.append("| IP 归属地 | 未查询 |")
    if d.status or d.alpn or last:
        rows.append(f"| 最终状态码 | {d.status or '-'} |")
        rows.append(f"| HTTP/2 | {_fmt.fmt_alpn(d.alpn)} |")
    if last and last.tls_version:
        rows.append(f"| TLS 版本 | {last.tls_version} |")
    if last:
        rows.append(f"| Server 头 | {d.home_headers.get('server', '-')} |")
    # 表格单元格里的竖线要转义，自定义 UA 带竖线时才不会把表格撑坏
    ua_cell = d.user_agent.replace("|", "\\|")
    rows.append(f"| User-Agent | {ua_cell} |")
    return ["## 基本信息", "", "| 项目 | 值 |", "|---|---|", *rows]


def _timing(d: WebCheckResult) -> list[str]:
    lines = ["## 网络与首页计时", ""]
    ping = d.ping
    if ping is None:
        lines.append("ping 未执行。")
    elif ping.error is not None:
        lines.append(f"ping 没能发出：{ping.error}")
    else:
        lines.append(
            f"ping {ping.sent} 次：丢包 **{ping.loss * 100:.0f}%**，"
            f"延迟 min / avg / max = **{_fmt.fmt_s(ping.min)} / {_fmt.fmt_s(ping.avg)} / {_fmt.fmt_s(ping.max)}**"
        )
    if not d.home_runs:
        lines += ["", "没有首页计时数据。"]
        return lines
    rtt_from = "ping 平均" if ping is not None and ping.times else "TCP 握手"
    lines += [
        "",
        "| 次数 | DNS | TCP | TLS | 请求→响应头 | body | 末跳总耗时 | 状态码 | 线上字节 |",
        "|---|---|---|---|---|---|---|---|---|",
        *(
            f"| {i} | {_fmt.fmt_s(r.dns)} | {_fmt.fmt_s(r.tcp)} | {_fmt.fmt_s(r.tls if r.tls_version else None)} | "
            f"{_fmt.fmt_s(r.server_phase)} | {_fmt.fmt_s(r.body_t)} | {_fmt.fmt_s(r.hop_total)} | {r.status} | "
            f"{_fmt.fmt_bytes(r.wire_total)} |"
            for i, r in enumerate(d.home_runs, 1)
        ),
        "",
        (
            f"- 首字节 **{_fmt.fmt_s(d.ttfb_med)}**，整页 **{_fmt.fmt_s(d.page_med)}**；"
            f"扣除网络往返（{_fmt.fmt_s(d.rtt)}，取自 {rtt_from}）后服务端处理 **{_fmt.fmt_s(d.server_pure_med)}**"
        ),
        f"- TLS 握手最长 **{_fmt.fmt_s(d.tls_max)}**（波动大说明链路有丢包重传）",
    ]
    return lines


def _assets(d: WebCheckResult) -> list[str]:
    a = d.assets
    if not (a.html_bytes or a.total or a.target):
        return []
    lines = ["## 首页与静态资源", ""]
    page = f"首页 HTML {_fmt.fmt_bytes(a.html_bytes)}（解码后）" if a.html_bytes else "首页 HTML 大小未知"
    lines.append(f"- {page}；引用 JS/CSS **{a.total}** 个（modulepreload {a.modulepreload} 个）")
    if a.sampled_bytes:
        lines.append(f"- 资源体积：原始 {_fmt.fmt_bytes(a.sampled_bytes)}，gzip 后约 {_fmt.fmt_bytes(a.est_wire)}")
    elif a.urls:
        lines.append("- 资源体积：HEAD 没采到大小")
    if a.target:
        size = f"，线上 {_fmt.fmt_bytes(d.single_runs[0].wire_total)}" if d.single_runs else ""
        lines.append(f"- 吞吐目标：`{a.target}`（{describe_target(a.target, d.url, a.target_manual)}）{size}")
        if d.single_runs:
            if d.single_runs[0].truncated:
                # 读够上限就停了：上面是实际读取量，不是文件大小，得说明白
                lines.append(
                    f"  - 文件较大，每次最多读 {_fmt.fmt_bytes(THROUGHPUT_MAX_BYTES)} 或传 "
                    f"{THROUGHPUT_MAX_SECONDS:g} 秒即停，上面是实际读取量"
                )
            level, why = throughput_confidence(d)
            confidence = {
                CONF_TOO_SMALL: f"太小，速度数字没有参考意义（{THROUGHPUT_RANGE_NOTE}）",
                CONF_LOW: f"{why}，速度仅供参考",
                CONF_OK: "大小合适，速度数字可信",
            }[level]
            lines.append(f"  - 可信度：{confidence}")
    return lines


def _throughput(d: WebCheckResult) -> list[str]:
    lines: list[str] = []
    if d.single_runs:
        # 端到端含握手与等首字节；body 不到 32 KB 时一次就收完，传输耗时测不准，传输段速度不显示
        single_note = (
            f"- 端到端速度中位 **{_fmt.fmt_bs(d.single_speed_med)}**（含握手与等首字节）；"
            "传输段速度只算 body 下载，body 不到 32 KB 时不显示"
        )
        lines += [
            "### 单流",
            "",
            "| 次数 | 线上字节 | 耗时 | 端到端速度 | 传输段速度 |",
            "|---|---|---|---|---|",
            *(
                f"| {i} | {_fmt.fmt_bytes(r.wire_total)} | {_fmt.fmt_s(r.total)} | **{_fmt.fmt_bs(r.speed)}** | "
                f"{_fmt.fmt_bs(r.transfer_speed) if r.body_wire >= TRIAGE_MIN_BYTES else '-'} |"
                for i, r in enumerate(d.single_runs, 1)
            ),
            "",
            single_note,
        ]
    if d.conc:
        lines += [
            "",
            "### 并发",
            "",
            "| 并发数 | 成功/失败 | 合计吞吐 | 最慢单流 |",
            "|---|---|---|---|",
            *(f"| {run.streams} | {run.ok}/{run.fail} | **{_fmt.fmt_bs(run.agg_speed)}** | {_fmt.fmt_s(run.slowest)} |"
              for run in d.conc),
        ]
    if d.dom_speed is not None or d.intl_speed is not None:
        has_same = d.dom_speed_same is not None or d.intl_speed_same is not None
        lines += ["", "### 对照", ""]
        if has_same:
            lines += [
                "| 方向 | 目标 | 稳态速度 | 同尺寸速度 |",
                "|---|---|---|---|",
                f"| 目标站 | {d.host} | - | **{_fmt.fmt_bs(d.single_speed_med)}** |",
                f"| 国内对照 | npmmirror（阿里国内 CDN） | **{_fmt.fmt_bs(d.dom_speed)}** | **{_fmt.fmt_bs(d.dom_speed_same)}** |",
                f"| 国际对照 | Cloudflare speed | **{_fmt.fmt_bs(d.intl_speed)}** | **{_fmt.fmt_bs(d.intl_speed_same)}** |",
                "",
                "> 三角定位看**同尺寸速度**（三条路径拿一样多的字节）；稳态速度只反映本地带宽。",
            ]
        else:
            lines += [
                "| 方向 | 目标 | 速度 |",
                "|---|---|---|",
                f"| 目标站 | {d.host} | **{_fmt.fmt_bs(d.single_speed_med)}** |",
                f"| 国内对照 | npmmirror（阿里国内 CDN） | **{_fmt.fmt_bs(d.dom_speed)}** |",
                f"| 国际对照 | Cloudflare speed | **{_fmt.fmt_bs(d.intl_speed)}** |",
            ]
    if not lines:
        return []
    return ["## 下载吞吐", "", *lines]


def _errors(d: WebCheckResult) -> list[str]:
    if not d.errors:
        return []
    return ["## 执行异常", "", *(f"- {k}: {v}" for k, v in d.errors.items())]


def render_report(d: WebCheckResult) -> str:
    """
    把一次检测渲染成 Markdown 报告。

    阅读顺序是"先看结论、再看数字"：标题 → 结论与处置建议 → 关键指标 → 基本信息 → 网络与首页计时 →
    首页与静态资源 → 下载吞吐 → 执行异常；没有数据的小节整节省略。

    Args:
        d: 检测结果；某一步没数据时对应位置显示 ``-`` 或跳过。

    Returns:
        Markdown 文本。
    """
    head = [
        f"# 网站访问慢检测报告：{d.url}",
        "",
        f"> 测试时间 {d.tested_at}　·　环境 Python {d.python} / {d.platform}",
    ]
    sections = [s for s in (_conclusions(d), _key_metrics(d), _basic_info(d), _timing(d), _assets(d),
                            _throughput(d), _errors(d)) if s]
    return "\n\n".join("\n".join(part) for part in [head, *sections]) + "\n"


def render_summary(d: WebCheckResult, report_path: Path | None = None) -> str:
    """
    渲染终端摘要，命令结束时打到 stdout。顺序同报告：结论 → 处置建议 → 几行关键数字 → 报告路径。

    Args:
        d: 检测结果。
        report_path: 报告路径；给了就在末尾加一行"完整报告"。

    Returns:
        摘要文本。
    """
    lines = ["==== 检测摘要 ===="]
    conclusions = sort_conclusions(d.conclusions)
    if d.fatal:
        # 要人先看的排前面（前提 → 异常 → 注意 …），并给出各级别条数
        conclusions.insert(0, f"[异常] 检测中止：{d.fatal}")
    if conclusions:
        lines.append(f"结论（{conclusion_counts(conclusions)}）:")
        lines.extend(conclusions)
    if d.suggestions:
        lines += ["", "处置建议:", *(f"- {s}" for s in d.suggestions)]
    lines += [
        "",
        f"目标: {d.url}  IP: {', '.join(d.ip_all) or '-'}  HTTP: {_fmt.fmt_alpn(d.alpn)}",
    ]
    if d.ping is not None:
        lines.append(f"ping: 丢包 {d.ping.loss * 100:.0f}% / 平均 {_fmt.fmt_s(d.ping.avg)}")
    lines.append(
        f"TTFB 中位 {_fmt.fmt_s(d.ttfb_med)}（扣除 RTT 后服务端约 {_fmt.fmt_s(d.server_pure_med)}），"
        f"TLS 最长 {_fmt.fmt_s(d.tls_max)}"
    )
    conc = "，".join(f"{c.streams}并发 {_fmt.fmt_bs(c.agg_speed)}" for c in d.conc)
    lines.append(f"单流 {_fmt.fmt_bs(d.single_speed_med)}" + (f"，{conc}" if conc else "") + _speed_note(d))
    if d.dom_speed is not None or d.intl_speed is not None:
        domestic = _fmt.fmt_control(d.dom_speed, d.dom_speed_same)
        international = _fmt.fmt_control(d.intl_speed, d.intl_speed_same)
        lines.append(f"对照: 国内 {domestic} / 国际 {international}")
    if report_path is not None:
        lines += ["", f"完整报告: {report_path}"]
    return "\n".join(lines)


def write_report(d: WebCheckResult, out_dir: str | Path) -> Path:
    """
    落盘 Markdown 报告与原始数据 JSON（同一时间戳成对命名）。

    Args:
        d: 检测结果。
        out_dir: 输出目录，不存在会创建。

    Returns:
        Markdown 报告路径；同名 ``data_*.json`` 是原始数据。
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    # md 与 json 共用一个时间戳：两次取时间可能跨秒，成对文件名就对不上了
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    stem = f"{_UNSAFE_FILENAME_RE.sub('_', d.host)}_{stamp}"
    md_path = out / f"report_{stem}.md"
    md_path.write_text(render_report(d), encoding="utf-8")
    json_path = out / f"data_{stem}.json"
    json_path.write_text(json.dumps(d.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return md_path
