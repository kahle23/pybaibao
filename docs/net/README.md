# web — 网站「打开慢」检测

> 回答"网站打开慢到底慢在哪一段"。把一次首页请求拆成 DNS / TCP / TLS / 等响应头 / body 几段分别计时，配上 ping、IP 归属地、首页静态资源概况、单流与并发下载吞吐、国内 / 国际对照，最后自动下结论。命令行入口是 `python -m baibao web_check`，写法见本篇[命令行：web_check](#命令行web_check)。

## 模块概述

| 子模块 | 功能 | 说明 |
|--------|------|------|
| `baibao.net.web.http_timing` | 分阶段计时的 HTTP 客户端 | 原始 socket 实现，走 HTTP/1.1；自动跟随重定向；可以按字节数或秒数提前停 |
| `baibao.net.web.probes` | 单项探测 | HTTP/2 握手探测、ping、IP 归属地、首页静态资源分析、并发下载 |
| `baibao.net.web.check` | 编排一整套检测并下结论 | 选项类 `WebCheckOptions`、结果类 `WebCheckResult` |
| `baibao.net.web.report` | 输出 | Markdown 报告、终端摘要、落盘 |

本文列出的函数与类都可以从 `baibao.net.web` 直接导入。

## 安装与依赖

- 只用标准库，没有必须安装的第三方包。
- HTTPS 证书校验用系统自带的根证书，另并入 certifi（requests 等库默认用的根证书包）。原因：Windows 只预装少量根证书，浏览器缺了会按需下载，Python 不会，于是一部分外网站点在 Python 里校验失败、浏览器却正常。
- certifi 没装时，第一次检测 HTTPS 站点之前自动安装（每个镜像站最多 30 秒，一个进程里只试一次）。装不上只写一条告警，证书校验只用系统自带的根证书，检测照常。`insecure=True` 时不校验证书，也就不装。
- ping 调的是系统自带的 `ping` 命令，中英文输出都能解析。系统里没有 ping（容器、精简系统）时这一步记为异常，其余步骤照常。
- IP 归属地查的是公开接口，先试 ip-api.com，失败再试 ipinfo.io，需要能上外网。查不到不影响其他步骤。

## 快速上手

检测一个站点，把结论打印出来：

```python
from baibao.net.web import WebCheckOptions, check_website

result = check_website("https://example.com/", WebCheckOptions(quick=True), on_progress=print)  # 进度逐行打印
for line in result.conclusions:               # 每条一句：判断加关键数字
    print(line)
if result.fatal:                              # 域名解析不了、首页完全打不开；正常是 None
    print(result.fatal)
```

报 `SSLCertVerificationError` 时不用关掉证书校验：结论里会写明原因和下一步，详见下方「已知坑与版本兼容」。

## 跑一整套检测

```text
check_website(url, options=None, *, on_progress=None) -> WebCheckResult
```

地址缺协议时按 `https` 补上。参数不合法时抛 `ValueError`，而且是在发第一个请求之前：地址不是 http / https、并发档位超限、`user_agent` 为空或含控制字符、`target_file` 不是合法地址。

`WebCheckOptions` 的字段（命令行选项与它一一对应，映射见本篇[命令行：web_check](#命令行web_check)）：

| 参数 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `runs` | int | 否 | `3` | 首页计时、单流吞吐各采样几次；并发的每个档位也测这么多轮 |
| `ping_count` | int | 否 | `10` | ping 次数 |
| `streams` | tuple[int, ...] | 否 | `(4, 8)` | 并发测试的流数档位；每档 1~16 路，最多 4 档 |
| `timeout` | float | 否 | `15.0` | 单请求超时秒数 |
| `quick` | bool | 否 | `False` | 快速模式：采样次数减半，只测 4 并发 |
| `no_geo` | bool | 否 | `False` | 跳过 IP 归属地查询 |
| `no_control` | bool | 否 | `False` | 跳过国内 / 国际对照测速 |
| `insecure` | bool | 否 | `False` | 跳过 HTTPS 证书校验（公司 TLS 解密网关场景） |
| `user_agent` | str | 否 | `USER_AGENT` | 发出的 User-Agent。默认如实标识工具自身（`baibao-web_check/1.0`） |
| `target_file` | str \| None | 否 | `None` | 手动指定吞吐测试用的文件；`None` 自动挑选 |

`on_progress` 每个步骤标题、每行明细各回调一次，不想看进度就不传。

单个步骤失败不会让整次检测失败：失败记在 `result.errors`（步骤名到报错），其余步骤照常。只有域名解析不了、或首页完全打不开时 `result.fatal` 才非空，这时后面的步骤没有意义，不会再跑。

## 看结果

`WebCheckResult` 里常用的字段。耗时单位是秒，吞吐单位是字节/秒。

| 字段 | 内容 |
|------|------|
| `ttfb_med`、`page_med` | 首字节时间、整页耗时的中位 |
| `server_pure_med` | 扣掉网络往返之后的服务端处理时间 |
| `rtt` | 网络往返时间：取 ping 平均；ping 没应答时取 TCP 握手 |
| `tls_max` | TLS 握手最长耗时 |
| `status`、`alpn` | 首页最终状态码；HTTP/2 探测结果（`"h2"`、`"http/1.1"`，没探测时是空串） |
| `assets` | 首页静态资源概况：个数、体积、选中的吞吐目标 `target`、是不是手动指定的 `target_manual` |
| `single_runs`、`single_speed_med` | 单流下载的各次采样、速度中位 |
| `conc` | 各并发档位的 `ConcurrentResult` |
| `dom_speed_same`、`intl_speed_same` | 国内、国际对照的同尺寸速度，三角定位比的是这两个 |
| `dom_speed`、`intl_speed` | 国内、国际对照的稳态速度，只用来看本地带宽 |
| `conclusions`、`suggestions` | 自动结论、处置建议 |
| `errors`、`fatal` | 各步骤的异常；检测没做成的原因 |

`result.to_dict()` 的结果可以直接 `json.dumps`。

### 自动结论

`conclusions` 每条一句话，判断加关键数字，以级别标签开头。展示时按下面的顺序排：

| 标签 | 含义 |
|------|------|
| `[前提]` | 这份结果可不可信：拿到的可能是壳页 / 验证页，或者吞吐目标是跨域资源 |
| `[异常]` | 要处理 |
| `[注意]` | 要留意 |
| `[建议]` | 可以优化 |
| `[正常]` | 没问题 |
| `[提示]` | 补充说明，比如吞吐目标多大、速度可不可信 |

链路没问题时不给处置建议，该往哪查已经写在结论里。手里已经有结果对象、想重算结论，调 `build_conclusions(result)`，返回 `(conclusions, suggestions)`。

### 报告、摘要、落盘

| 函数 | 用途 |
|------|------|
| `render_report(result)` | Markdown 报告 |
| `render_summary(result, report_path=None)` | 终端摘要；给了报告路径就在末尾带一行"完整报告" |
| `write_report(result, out_dir)` | 落盘，返回 Markdown 报告的路径 |

报告和摘要都按"先看结论、再看数字"排：结论（按级别排，第一行给各级条数，没有异常和注意时写"无异常"）、处置建议、关键指标、明细、执行异常。没有数据的小节整节不出。

落盘产生一对文件，共用一个时间戳：`report_<主机名>_<时间戳>.md` 是 Markdown 报告，`data_<主机名>_<时间戳>.json` 是原始数据。

## 检测步骤与判定口径

| 步骤 | 测什么 | 怎么判 |
|------|--------|--------|
| DNS 解析 | 解析出的全部 IP；另做一次握手 offer `h2` 探测 HTTP/2 | 协商到 HTTP/2 就算已启用；只有 HTTP/1.1 时建议开启 http2 |
| ping | 延迟 min/avg/max、丢包率 | 丢包 > 5% 要注意；全部无应答多半是目标禁了 ICMP；ping 发不出去时网络往返改看 TCP 握手 |
| 首页分阶段计时 | DNS / TCP / TLS / 请求→响应头 / body，采样 `runs` 次 | **服务端处理 = 请求→响应头 − 网络往返**：≤300ms 正常，≤1s 注意，>1s 异常；TLS 握手最长 > 1s 说明链路丢包重传；最终状态码非 2xx 说明拿到的不是正常页面（验证页、报错页、没跟完的重定向），结论直接说明 |
| IP 归属地 | **实际连上的**那个 IP 的国家 / 地区 / 运营商 | 源站在境外（含港澳台）且响应头里没有 CDN 特征时，建议静态资源上 CDN |
| 首页静态资源 | JS/CSS 个数、modulepreload 个数、HEAD 采样体积；选吞吐目标 | 采样资源按单流速度下载要 5 秒以上，说明首屏体积放大了链路问题；首页 HTML 不到 1 KB 又没引用 JS/CSS，可能是壳页 / 验证页，建议换浏览器 User-Agent 复测 |
| 单流下载吞吐 | 下载吞吐目标 `runs` 次（每次最多 16 MB 或 4 秒），取中位 | 怎么比见下方「吞吐三角定位」；数字可不可信按目标大小和握手占比分三档 |
| 并发下载吞吐 | 各档位 N 路同时完整下载，每档测 `runs` 轮取中位 | 最大档位的中位不到最小档位的 70%，判"并发越多越慢"（带宽是瓶颈）；高档位多数轮差但有轮正常，降为注意 |
| 对照组测速 | 国内（npmmirror）、国际（Cloudflare）的稳态速度和**同尺寸速度** | 怎么比见下方「吞吐三角定位」 |

几个要点：

- **吞吐目标优先同源、越大越好**。自动挑选的顺序：① 同源资源里 HEAD 采样最大的那个；② 同源资源没采到大小时，按名字找主入口 `index-*.js`，再找第一个 JS；③ 没有同源资源、而首页自己够大（≥ 32 KB），就用首页（一定同源）；④ 退而求其次用跨域资源里最大的，结论里会注明它走的是别家 CDN 的路径、不代表本站；⑤ 首页。文件越大越能压出带宽差异。也可以用 `target_file` 手动指定。
- **手动指定吞吐目标**（`target_file`）：指定后跳过自动挑选，输出里标"手动指定"。指到别的域名上会提示它不代表本站；地址返回非 2xx 时直接说明测到的是错误页。自动挑到的目标太小时，这是把吞吐测准的办法。
- **每次吞吐下载都有上限**：body 最多读 16 MB 或最多传 4 秒，先到为准，单流、各档并发、对照一视同仁。不设上限的话，大文件会被完整下载几十遍。传够几秒再停，读到的是稳定传输段的速度，慢链路上也不会被一个大文件拖住。
- **吞吐三角定位用同尺寸速度**。目标是几十到几百 KB 的主包，握手和等首字节占了不少时间，拿它去比 10 MB 级大文件的稳态速度，量的不是一回事，小目标的站会被误判成"链路受限"。所以对照组按**同样的采样次数**各测"只拿与目标等量的字节要多久"再取中位；主包小的时候单次抖动大，测一次结论会翻来覆去。对照地址会跳转时（npmmirror 的 registry 地址 302 到 cdn 域名），先跟到最终地址再测，和目标一样只付一次握手。
- **网络往返**取 ping 平均值；ping 没有应答时取 TCP 握手中位（SYN 到 SYN/ACK 恰好一个往返）。
- **TLS 握手耗时只算握手本身**。建 TLS 上下文（读系统根证书、并入 certifi 的根证书）要几十毫秒，放在计时开始之前做，整套检测只建一次、各请求共用。
- **请求默认如实标识工具身份**，不伪装浏览器。有的站点对非浏览器 User-Agent 只返回一个跳转壳页或反爬验证页（百度就是），测到的就不是真实首页。首页 HTML 不到 1 KB 又没引用任何 JS/CSS 时结论里会提示，这时把 `user_agent` 换成 `BROWSER_USER_AGENT` 复测。

### 吞吐三角定位

目标、国内对照、国际对照互比，条件自上而下匹配，命中一条即止：

| 条件（同尺寸速度） | 结论 |
|------|------|
| 目标 < 国际对照 × 0.5 | 目标吞吐远低于国际对照，多半是服务器带宽 / 路由问题 |
| 目标 ≤ 国际对照 × 1.3 且 国内对照 ≥ 目标 × 2 | 链路受限，卡点在出境 / 公网链路，不在目标服务器。目标与国际对照差 10% 以内写"≈"，否则照实写只有人家的百分之多少 |
| 目标 ≥ 国内对照 × 0.7 | 链路不慢，与国内对照相当（快 1.5 倍以上写"快于"），打开慢更可能在页面体积 / 请求数 |
| 以上都不是，且目标比国际对照快 | 目标介于国内对照与国际对照之间，没有明显瓶颈，建议错峰复测 |
| 以上都不是 | 目标、国内、国际都偏慢，更像本地网络此刻整体慢，建议错峰复测 |

只有一个对照测成时做不了三角定位，结论会说明缺了哪一边。

### 吞吐数字可不可信

输出里始终写明吞吐目标多大、速度可不可信，分三档：

| 吞吐目标 | 速度数字 | 处理 |
|----------|----------|------|
| 不到 32 KB | 一次请求几乎全是握手，没有参考意义 | 跳过吞吐对比，结论里说明原因 |
| 32 KB ~ 512 KB；或握手与等首字节占单流耗时的 1/4 以上（文件够大但链路往返长） | 低于真实带宽，仅供参考 | 与对照的同尺寸对比照做 |
| 512 KB 以上，且握手占比低 | 测得准 | 正常比 |

文件越大越准，没有上限，只影响耗时和流量。结论是测试时刻的快照，跨境链路高峰和低峰差别很大，建议早、中、晚各跑一次留着对比。

## 单项探测与 HTTP 客户端

整套检测用到的积木也能单独调：

| 函数 | 做什么 | 返回 |
|------|--------|------|
| `timed_get(url, *, timeout=15, insecure=False, method="GET", max_hops=4, capture_body=False, max_body=None, user_agent=USER_AGENT, max_seconds=None)` | 带分阶段计时的 HTTP 请求，自动跟随重定向（`max_hops` 是最多几跳，含首个请求） | `HttpTiming` |
| `resolve_host(host, port=None)` | 解析主机名，地址保持系统偏好顺序，第一个就是浏览器默认会连的 | `(地址列表, 耗时)` |
| `probe_h2(host, port=443, timeout=15, insecure=False)` | 只握手、不发请求，看服务端支不支持 HTTP/2 | `"h2"`、`"http/1.1"`；握手失败是空串 |
| `certifi_bundle(auto_install=False)` | certifi 的入口：这次能不能用它的根证书包。别的代码也想用"系统根证书 + certifi"做证书校验，从这里拿路径 | 根证书包的文件路径；用不上是 `None`。`auto_install=True` 时没装会自动装一次 |
| `ping_stats(host, count, timeout_s=2.0)` | 调系统 ping，解析延迟和丢包 | `PingStats` |
| `lookup_geo(ip, timeout=5.0, insecure=False)` | IP 归属地，ip-api.com 失败回退 ipinfo.io | `GeoInfo` |
| `extract_assets(html, base_url)` | 从首页 HTML 里找 JS/CSS 的绝对地址，数 modulepreload | `(地址列表, modulepreload 个数)` |
| `concurrent_download(url, streams, timeout, insecure, *, user_agent=USER_AGENT, max_body=None, max_seconds=None)` | N 路同时下载同一个资源 | `ConcurrentResult` |

`HttpTiming` 的字段：

| 字段 | 内容 |
|------|------|
| `dns`、`tcp`、`tls` | 建连各阶段的耗时 |
| `server_phase` | 发出请求到收完响应头，等于一个网络往返加服务端处理 |
| `body_t` | 收完响应头到 body 读完 |
| `hop_total`、`total` | 最后一跳的耗时；全程耗时（含重定向各跳） |
| `hops`、`url_final` | 实际发出的请求数；跟随重定向后的最终地址 |
| `wire_total`、`body_wire`、`decoded_bytes` | 线上字节（响应头加 body）；body 线上字节；body 解压后的大小 |
| `speed`、`transfer_speed` | 端到端速度（含握手和等首字节）；只算 body 下载那一段的速度 |
| `truncated` | body 没读完，触发了 `max_body` 或 `max_seconds` |
| `connect_failures` | 连上之前失败的其他地址 |

`ping_stats` 在系统没有 ping 命令时抛 `OSError`，ping 整体超时抛 `subprocess.TimeoutExpired`。

## 命令行：web_check

对指定 URL 跑一整套检测并自动下结论。只用标准库，没有必须装的依赖；certifi 没装时会在检测 HTTPS 站点前自动安装（装不上不影响检测）。

### 用法

```bash
python -m baibao web_check <url> [选项]
```

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `url` | str | 是 | — | 要检测的 URL（建议带 scheme，如 `https://...`；缺省按 `https`） |
| `--runs N` | int | 否 | `3` | 首页计时 / 单流吞吐的采样次数 |
| `--ping-count N` | int | 否 | `10` | ping 次数 |
| `--streams N[,N...]` | str | 否 | `4,8` | 并发测试的流数档位，逗号分隔；每档 1~16 路、最多 4 档，超出直接报参数错误 |
| `--timeout SEC` | float | 否 | `15` | 单请求超时秒数 |
| `--out DIR` | 路径 | 否 | `.baibao/tmp/web_check` | 报告输出目录（相对执行命令时的当前目录） |
| `--quick` | 开关 | 否 | 关 | 快速模式：采样次数减半，只测 4 并发 |
| `--no-geo` | 开关 | 否 | 关 | 跳过 IP 归属地查询 |
| `--no-control` | 开关 | 否 | 关 | 跳过国内 / 国际对照测速 |
| `--insecure` | 开关 | 否 | 关 | 跳过 HTTPS 证书校验（公司 TLS 解密网关场景） |
| `--browser-ua` | 开关 | 否 | 关 | 用浏览器 UA 发请求（站点对非浏览器 UA 只回跳转壳页 / 反爬验证页时用） |
| `--user-agent UA` | str | 否 | 工具自身标识 | 自定义 User-Agent（优先于 `--browser-ua`） |
| `--target-file URL` | str | 否 | 自动挑选 | 手动指定吞吐测试用的文件（建议同源、512 KB 以上）；不指定则自动挑选 |

### 示例

```bash
# 完整检测（3 次采样、4/8 并发、归属地、国内外对照）
python -m baibao web_check https://example.com/

# 快速模式，跳过归属地与对照
python -m baibao web_check https://example.com/ --quick --no-geo --no-control

# 站点对非浏览器 UA 只回壳页 / 验证页时（结论里会有提示），换浏览器 UA 复测
python -m baibao web_check https://example.com/ --browser-ua

# 自动挑到的吞吐目标太小时，手动指定一个同源的大文件（输出里标「手动指定」）
python -m baibao web_check https://example.com/ --target-file https://example.com/static/big.zip

# 只要干净的摘要（丢弃 stderr 的进度日志；--delim 便于夹杂日志时精准截取；PowerShell 用 2>$null）
python -m baibao web_check https://example.com/ --delim __WEB_CHECK__ 2>/dev/null
```

### 输出

- **检测摘要走 stdout**（结论 + 处置建议 + 几行关键数字 + 报告路径，顺序同报告），**探测进度走 stderr**（日志）；脚本化调用加 `2>$null` / `2>/dev/null` 即可拿干净输出。
- `--out` 目录（默认是当前目录下的 `.baibao/tmp/web_check/`）里成对落盘：`report_<主机名>_<时间戳>.md`（Markdown 报告）与 `data_<主机名>_<时间戳>.json`（原始数据）。
- 摘要第一行给各级结论的条数，结论按级别排序（没有异常和注意时写「无异常」），后面是处置建议、几行关键数字、报告路径。各级标签的含义见上文[自动结论](#自动结论)。
- 单个步骤失败只记进报告的「执行异常」一节，检测照常完成；只有域名解析不了或首页完全打不开才算检测没做成（同样留档）。
- 退出码遵循框架约定：失败 exit 1，检测跑完 exit 0。

> 选项和库参数的对应：除 `--out`、`--delim` 是命令行专属外，其余选项就是 `WebCheckOptions` 的同名字段，`--browser-ua` 对应 `user_agent=BROWSER_USER_AGENT`。

## 已知坑与版本兼容

| 现象 | 根因 | 解法 |
|------|------|------|
| 结论提示"拿到的可能是壳页 / 验证页"，或首页状态码不是 2xx | 站点对非浏览器 User-Agent 只回跳转壳页或反爬验证页，测到的不是真实首页 | `user_agent=BROWSER_USER_AGENT` 复测。状态码不是 2xx 时，后面的数字都不代表真实首页 |
| 速度只有几十 KB/s，看着像链路出了大问题 | 吞吐目标太小，一次请求里握手和等首字节占了大半 | 输出里标了"速度仅供参考"；`target_file` 指一个同源、512 KB 以上的文件再测 |
| 报 `SSLCertVerificationError`，检测中止，结论提示"certifi 没用上" | 本机根证书库偏小（Windows 只预装少量根证书，浏览器会按需下载，Python 不会），certifi 又自动安装失败，没补上 | 日志里有自动安装失败的告警。手动执行 `pip install certifi` 后重跑，校验照常进行 |
| 报 `SSLCertVerificationError`，检测中止，结论提示"certifi 和本机的根证书都不认它" | 网络上有 TLS 解密网关（公司代理），证书被换成了网关自己的；或站点用的是内网自签证书 | `insecure=True` 跳过校验。只有这种情况才跳过 |
| ping 全无应答，但网站能打开 | 目标禁了 ICMP | 不代表不通。网络往返改取 TCP 握手，结论里会注明 |
| 结论说首选 IP 连不上、回退备用地址才通 | 双栈站点的首选地址是 IPv6，而本机 IPv6 能解析却连不上 | 这是本机网络的问题，浏览器同样会先在这里耗时；结论里报出了那个地址 |
| 跑一次很慢、流量很大 | 默认设置下光目标站就要下载 39 次（单流 3 次，并发 4 路和 8 路各 3 轮共 36 次），对照另算，每次最多 16 MB | `quick=True`，或调小 `runs`、`streams`、`ping_count` |
| 自己拿 `timed_get` 的 `total` 做速度对比，结论和直觉相反 | 地址会 302 跳转时，`total` 含重定向各跳，比不跳转的一方多付一次握手 | 对比的双方都从最终地址起测：先请求一次拿到 `url_final`，再从它下载 |

输出里下面这几句是正常说明，不用处理：

| 输出里的话 | 含义 | 是否需处理 |
|------------|------|------------|
| 文件较大，每次最多读 16 MB 或传 4 秒即停 | 吞吐文件比单次下载的上限大，速度是按读到的那一段算的 | 否 |
| 吞吐目标 X KB，速度仅供参考 | 文件偏小，速度比真实带宽低；和对照的同尺寸对比照常有效 | 想要准数就换个大文件（`target_file`） |
| 结果只是此刻的快照，建议早 / 中 / 晚各测一次对比 | 跨境链路高峰和低峰差别很大 | 否 |
| certifi 未安装，自动安装 | 本机没有 certifi，正在自动装，每个镜像站最多 30 秒 | 否，等它装完 |
| certifi 自动安装失败 | 没网或没权限，装不上；证书校验只用系统自带的根证书 | 外网站点因此打不开时，手动执行 `pip install certifi` |

| 组件 | 要求 | 说明 |
|------|------|------|
| Python | ≥ 3.10 | 在 3.13、Windows 上验证过，其他版本和系统没跑过 |
| 第三方包 | 无必须的；certifi 可选 | 没装会自动安装，装不上不影响检测 |

## 完整示例

采样 5 次、并发 4 路和 8 路、手动指定吞吐文件，把报告落盘，只打印要处理的结论：

```python
from baibao.net.web import WebCheckOptions, check_website, render_summary, write_report

result = check_website(
    "https://example.com/",
    WebCheckOptions(runs=5, streams=(4, 8), target_file="https://example.com/static/big.zip"),
)
report = write_report(result, ".baibao/tmp/web_check")   # Markdown 报告加原始数据 JSON
print(render_summary(result, report))                    # 结论、处置建议、关键数字、报告路径
for line in result.conclusions:                          # 只要异常和注意
    if line.startswith(("[异常]", "[注意]")):
        print(line)
```
