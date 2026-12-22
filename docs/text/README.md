# 文字处理（baibao.text）

`baibao.text` 目前提供源文件乱码的检测与修复（子模块 `baibao.text.mojibake`），针对中文项目最常见的一类乱码：**UTF-8 字节被当作 GBK/CP936 解读后又存成 UTF-8**。乱码看起来像一堆不常见的中文字符（如 `鎸囧畾闆嗙兢鍚嶇О`），可以用"往返还原"修复：把乱码文本按 GB18030 编码取回字节，再按 UTF-8 解码，得到原始中文。

## 公开 API 一览

| 函数 | 层级 | 做什么 |
|------|------|--------|
| `looks_mojibake(text)` | 文本 | 判断一段文本是否含乱码 |
| `fix_text(text)` | 文本 | 修复一段文本，返回 `(新文本, 替换处数)` |
| `scan_file(path)` | 文件 | 扫描一个文件，返回 `(可疑行列表, 总行数)` |
| `fix_file(path, dry_run=False)` | 文件 | 就地修复一个文件，返回替换处数 |
| `scan_tree(root, suffix=".java")` | 目录 | 扫描目录下指定后缀的文件 |
| `clean_fffd(text, mode="conservative")` | 文本 | 清理还原后残留的 U+FFFD 字符 |
| `clean_fffd_file(path, mode, dry_run=False)` | 文件 | 就地清理一个文件的 U+FFFD 残留 |

## 还原的原理与判据

按行处理，每行拆成若干"连续非 ASCII 段"（紧跟在非 ASCII 字符后的 `?` 也并入当前段——原始 UTF-8 的孤立尾字节被 CP936 替换后常落成 `?`，拆开就还原不了）。只处理含"怪字符"的段：怪字符指乱码经常落进的稀有 Unicode 区（片假名、注音、PUA 区等）。对每个段尝试 `GB18030 编码 → UTF-8 解码`，还原结果同时满足这三条才采用：

1. 怪字符数量严格减少（排除"摘要→噪勪"这类两边都是常用字的误判）；
2. 还原结果里有至少 2 个连续的常用汉字；
3. U+FFFD（替换符）不超过 2 个。

用 GB18030 而不是 GBK，是因为 GBK 编不了 PUA 区（U+E000–U+F8FF）字符，而 Windows CP936 恰好会把一些无映射的字节序列替换成 PUA 码点；GB18030 是 GBK 的超集，能把这些字符往返回原字节。

## Python API

### 文本级

```python
from baibao.text.mojibake import looks_mojibake, fix_text

looks_mojibake("鎸囧畾闆嗙兢鍚嶇О")            # True
new_text, count = fix_text("鎸囧畾闆嗙兢鍚嶇О")  # ('指定集群名称', 1)
```

### 文件级

```python
from pathlib import Path
from baibao.text.mojibake import scan_file, fix_file

# 造一个带乱码的示例文件（"指定集群名称"被 UTF-8 当 GBK 解读后的样子）
Path("src").mkdir(exist_ok=True)
Path("src/Foo.java").write_text('config.setClusterName("鎸囧畾闆嗙兢鍚嶇О");', encoding="utf-8")

# 只检测
sus, total = scan_file("src/Foo.java")
for lineno, line in sus:
    print(f"L{lineno}: {line[:120]}")

# 就地修复（先预览再写盘）
n = fix_file("src/Foo.java", dry_run=True)   # 预览，不写盘
n = fix_file("src/Foo.java")                 # 写盘
```

`scan_file` 以 UTF-8 读文件，读不了（编码不符、IO 错误）按"无可疑行"处理，不抛异常。

### 目录级

```python
from baibao.text.mojibake import scan_tree

# 返回 [(文件路径, 可疑行列表, 总行数), ...]，只含有乱码的文件
for path, sus, total in scan_tree("src/", suffix=".java"):
    print(path, len(sus), "/", total)
```

### 清理 U+FFFD 残留

孤立字节在乱码发生时已经被替换丢失（如 CP936 把孤立字节换成 `?`），这部分信息无法还原，往返还原后留下 U+FFFD 替换符。`clean_fffd` 负责清掉这个视觉残留：

```python
from baibao.text.mojibake import clean_fffd, clean_fffd_file

# conservative（默认）：只删孤立的 U+FFFD；U+FFFD+'?' 对保留（'?' 还标记着"这里丢过信息"）
clean_fffd("测试\ufffd文本")

# aggressive：把 U+FFFD+'?' 对替换成 '：'。这类对大多是全角冒号 '：' 的残留，
# 但约两成其实是 '！'、'。' 等，会标错——只在意观感时用
clean_fffd("测试\ufffd?文本", mode="aggressive")
```

## 命令行：mojibake

默认只检测不修改；加 `--fix` 就地修复，加 `--dry-run` 预览。

### 用法

```bash
python -m baibao mojibake [路径] [选项]    # 默认路径为当前目录
```

### 选项

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `路径` | 路径 | 否 | `.` | 要扫描的目录或文件 |
| `-f, --fix` | 开关 | 否 | 关 | 修复模式（就地修改原文件）；默认只检测 |
| `--clean-fffd MODE` | 枚举 | 否 | — | 清理 U+FFFD 残留：`conservative`（仅删孤立 U+FFFD）/ `aggressive`（U+FFFD+'?' 替换为 '：'，约 80% 准确） |
| `--dry-run` | 开关 | 否 | 关 | 预览模式（只打印将发生的改动，不写盘）；常与 `--fix` 搭配 |
| `-s, --suffix EXT` | str | 否 | `.java` | 扫描的文件后缀；可多次指定扫描多种类型 |

### 示例

```bash
# 检测当前目录下所有 .java
python -m baibao mojibake

# 检测指定目录
python -m baibao mojibake src/

# 检测单个文件
python -m baibao mojibake File.java

# 修复 src/ 下所有文件
python -m baibao mojibake --fix src/

# 修复 + 清理残留
python -m baibao mojibake --fix --clean-fffd aggressive src/

# 预览将要修复的内容（不写盘）
python -m baibao mojibake --fix --dry-run src/

# 扫描其他后缀（可多次 -s）
python -m baibao mojibake data/ -s .txt -s .md
```

### 输出

- 检测结果走 **stdout**（便于管道），日志走 **stderr**。
- 单文件无乱码输出 `[OK] <path>`；检测到输出 `[WARN]` 加行号与片段；修复输出 `[FIX]`/`[DRY-RUN-FIX]` 加 run 数。

## 边界

- 只修"UTF-8 被当 GBK 解读又存成 UTF-8"这一方向的乱码；反方向（GBK 文件被当 UTF-8 读）不适用。
- 已丢失的字节信息还原不回来，只能靠 `clean_fffd` 清理残留的 U+FFFD。
- 全角冒号的固定残留 `锛?` 直接映射回 `：`，不走向往返还原。
