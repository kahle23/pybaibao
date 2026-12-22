# 源码文件工具（baibao.code）

`baibao.code` 目前提供 Java 源文件迁移（子模块 `baibao.code.java_move`）：把一个 `.java` 文件搬到新包，自动改写它的 `package` 声明，并把整个源码树里引用它的 `import` 语句同步改过来。典型场景：整理散落的 Demo 类到统一子包、把类从 main 源根挪到 test 源根、修正测试类包路径与被测类不一致。

## 公开 API 一览

| 名称 | 做什么 |
|------|--------|
| `JavaMove` | 一次迁移的三元组 `NamedTuple`：`src_relpath`、`dest_relpath`、`dest_root`（可选） |
| `move_java_file(...)` | 迁移单个文件 |
| `move_java_batch(moves, src_roots, dry_run=False)` | 批量迁移，返回 `(迁移数, 跳过数)` |
| `path_to_fqcn(relpath)` | `store/code/csv/A.java` → `store.code.csv.A` |
| `derive_package(dest_relpath)` | `store/code/demo/csv/A.java` → `store.code.demo.csv` |
| `update_package_declaration(file_path, new_package)` | 只改一个文件的 `package` 声明 |
| `update_imports_in_tree(src_root, old_fqcn, new_fqcn)` | 扫一个源根，替换所有 `import` 语句 |

## Python API

### 迁移单个文件

```python
from baibao.code.java_move import move_java_file

move_java_file(
    src_relpath="store/code/csv/ApacheCsvDemo.java",
    dest_relpath="store/code/demo/csv/ApacheCsvDemo.java",
    src_roots=["src/main/java", "src/test/java"],
)
```

迁移做了三件事：把源文件内容按 `dest_relpath` 派生的新包名改写 `package` 声明，写到目标路径，删掉源文件；然后在 `src_roots` 的每个源根里扫描全部 `.java`，把 `import 旧全限定名;` 替换成新名字。源文件找不到、或 src 与 dest 是同一路径时不动任何文件，返回 `False`。

### 跨源根迁移

`dest_root` 指定目标源根（如从 `src/main/java` 挪到 `src/test/java`）。不传时目标在源文件所在的源根。

```python
from baibao.code.java_move import move_java_file

move_java_file(
    src_relpath="store/code/barcode/QRCodeDemo.java",
    dest_relpath="store/code/demo/barcode/QRCodeDemo.java",
    src_roots=["src/main/java", "src/test/java"],
    dest_root="src/test/java",
    dry_run=True,   # 预演：只判断会不会迁，不写盘
)
```

### 批量迁移

```python
from baibao.code.java_move import JavaMove, move_java_batch

moves = [
    JavaMove("store/code/csv/ApacheCsvDemo.java",
             "store/code/demo/csv/ApacheCsvDemo.java"),
    JavaMove("store/code/barcode/QRCodeDemo.java",
             "store/code/demo/barcode/QRCodeDemo.java",
             dest_root="src/test/java"),
]
moved, skipped = move_java_batch(moves, src_roots=["src/main/java", "src/test/java"])
```

## 命令行：move_java

### 用法

```bash
python -m baibao move_java <src_relpath> <dest_relpath> [--dest-root ROOT]    # 单文件
python -m baibao move_java --map <csv_file>                                   # 批量
```

### 选项

| 选项 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `src` | 路径 | 与 `--map` 二选一 | — | 源文件相对路径（相对源根） |
| `dest` | 路径 | 与 `--map` 二选一 | — | 目标文件相对路径 |
| `--map FILE` | 路径 | 与单文件二选一 | — | 批量迁移 CSV 映射文件，每行 `src\|dest[\|dest_root]`，`#` 开头为注释 |
| `--dest-root ROOT` | 路径 | 否 | `src/main/java` | 目标源根（跨根迁移用，如 `src/test/java`） |
| `--src-roots ROOTS` | str | 否 | `src/main/java,src/test/java` | 扫描 import 的源根列表，逗号分隔 |
| `--dry-run` | 开关 | 否 | 关 | 预演模式（不写盘） |

### 示例

```bash
# 单文件迁移
python -m baibao move_java store/code/csv/ApacheCsvDemo.java store/code/demo/csv/ApacheCsvDemo.java

# 跨源根迁移（main -> test）
python -m baibao move_java store/code/barcode/QRCodeDemo.java \
                         store/code/demo/barcode/QRCodeDemo.java \
                         --dest-root src/test/java

# 批量迁移（CSV 映射文件）
python -m baibao move_java --map moves.csv

# 预演（不写盘）
python -m baibao move_java --map moves.csv --dry-run
```

CSV 文件示例（`moves.csv`）：

```text
# 普通迁移
store/code/csv/ApacheCsvDemo.java|store/code/demo/csv/ApacheCsvDemo.java
# 跨源根迁移（第三列为 dest_root）
store/code/barcode/QRCodeDemo.java|store/code/demo/barcode/QRCodeDemo.java|src/test/java
```

### 输出

- 成功日志输出 `[OK] src -> dest`；源不存在或 src==dest 输出 `[SKIP]`。
- 批量模式从 CSV 加载条目数，完成后汇总成功/跳过数。

## 注意

- 迁移直接写盘、删除源文件。拿不准时先 `--dry-run` 预演，或在 git 干净的工作区里跑，方便回退。
- 文件读写按 UTF-8。迁移前先修好乱码（见 [text](../text/README.md)），否则改写可能被解码错误打断。
