# 书稿质量门禁与引擎编译检查工具

本仓库是纯内容书稿（docsify 静态站点，正文 + 附录 Markdown + 少量静态资源），`tools/` 下的脚本负责把体例、语法、API 存在性、统计读数、性能数字标注和真实引擎/编译器检查固化成可重复执行的门禁。体例规范与贡献流程见仓库根目录的 [CONTRIBUTING.md](../CONTRIBUTING.md)。

## 规则组总览（`verify_book.py`）

| 规则组 | 检查内容 | 严重级别口径 |
|---|---|---|
| `structure` | 围栏闭合、表格列数（忽略 `` `a|b` `` 与 `\|`）、内部链接目标在 `git ls-files` 中（无 git 回退时也按 `.gitignore` 排除忽略路径）、指向本地文章链接的 `《...》` 文字与目标 H1 子串匹配、根文件与文章无 CR（统一 LF）、H1 唯一与编号/附录格式、标题不跳级、非附录前 40 行含 `本章导读`/`本卷定位`/`前置知识`/`难度` 且值非空、`本卷定位` 卷名与篇数同 `_sidebar` 分组一致（全书总结篇写「全书总结」）、前置知识「第 N 篇」与书名号标题核对、过时 4.3 基线/4.7.2 最新版残留检查、`prev/next` 链接目标与 `_sidebar.md` 线性顺序精确一致、篇末真实「延伸阅读」小节标题与唯一粗体「Godot 版本」尾注（`4.x（基线 4.7.2；…）` 格式）、`_sidebar` 收录集合与 `articles/` 一致 | 全部 `error` |
| `syntax` | GDScript 解析期错误（全部 `error`）：① 脚本级多条 `extends` 或 `extends` 前有非注解/`class_name` 语句、顶层多个 `class_name`；② 同一缩进作用域内 `func` 重名（含无 `extends` 块与内层类）；③ 类成员 `var` 遮蔽父类属性（支持 `@export_range(...)` 等带参/带空格注解与多行内层 `extends`）；④ 括号不配对、同行缩进 tab 与空格混用；⑤ 括号外以二元运算符结尾换行（无 `\`）、括号外行首 `.method` 换行；已知非 Node 基类（含 `class_name` 默认 `RefCounted`）脚本内直接用 `self` 的 `get_tree()`/`get_node()`/`$` | 全部 `error` |
| `api` | 代码块与正文反引号里的 Godot 类、方法（含 `<member>` 的 getter/setter）、属性、常量、枚举成员、信号是否存在；含转义感知的注释/字符串剥离（保留字符串供类型字面量核对）、缩进作用域变量类型推断（局部变量、参数、`for`、内层类成员隔离）、自定义 `class_name` 成员与基类链、`@file` 精确白名单（解析强制三段 rule / token@文件名.md / 非空理由，拒绝无 @file、空理由与重复键）；另含 `.empty()` 已移除检查、类型字面量赋值冲突（`type_mismatch`）、C++ `godot::`/`memnew` 类与 C# 成员静态核对、`shader`（GDShader 内建输出与全局裸变量） | 主要为 `error`，个别版本差异提示为 `warning`（当前书稿为 0 warning） |
| `stats` | README、`_cover.md`、`articles/68-project-summary.md`（含分类统计表）与文章自报字数尾注是否和书稿实测一致；README 目录各分组 `（N 篇）` 与列表条数及 `_sidebar` 一致性；自报字数偏差 ≤10% 且标签唯一 | 全部 `error` |
| `perf` | 正文 `FPS`/`fps`/`ms`/`毫秒`/`帧/秒`/`MB`/`GB` 读数附近是否有 `示意数据`/`测试条件`/`测试环境`/`实测`/`基准`/`Benchmark` 标注 | `warning`（`--strict` 下也会判失败；当前书稿为 0 warning） |

## 快速使用与退出码

```bash
# 书稿门禁（默认只读，绝不修改仓库文件）
python tools/verify_book.py                    # 跑全部规则（有 error 返回 1；warning 默认不阻断）
python tools/verify_book.py --strict           # error 或 warning 任一非零即返回 1（CI 门禁用法）
python tools/verify_book.py --rules api,syntax # 只跑指定规则组
python tools/verify_book.py --selftest         # 判据自检（阳性+阴性对照），不跑书稿门禁
python tools/verify_book.py --report out.txt   # 把报告另存为 LF 文本
python tools/verify_book.py --update-stats     # 显式把实测统计写回 README/_cover/68 与自报字数尾注后退出

# API 索引工具自检
python tools/fetch_godot_api.py --selftest

# 真实引擎 / 编译器检查工具自检与执行（见下文详表）
python tools/check_gdscript_syntax.py --selftest
```

退出码约定：

- `verify_book.py`：`0` 通过；`1` 有 `error`（或 `--strict` 下有 `warning`）；`2` 门禁自身异常（缺 `godot_api_index.json`、白名单格式错误或运行抛错）或 `--rules` 参数错误（未知规则名、空白或空列表，此时 stderr 给出原因并返回 2）。
- `fetch_godot_api.py`：正常结束 `0`；下载失败数 `bad > 0` 或清单校验失败返回 `2`（拒绝生成索引）；`--selftest` 失败返回 `1`。
- `check_gdscript_syntax.py`：基础设施异常（缺所需 Godot/dotnet 二进制、`godot --import` 非零退出或超时、临时工程/类缓存生成异常、`--strict` 空目标拒绝 0/0 假绿、C++ 清单读取异常）**无论是否 `--strict` 一律返回 `2`**；无基础设施异常时，不加 `--strict` 为报告模式返回 `0`（有检查失败项也不阻断），加 `--strict` 后全部通过返回 `0`、有检查失败项返回 `1`。

## 文件清单

| 文件 | 作用 |
|---|---|
| `tools/verify_book.py` | 书稿静态门禁本体（含 `--selftest` 与 `--update-stats`） |
| `tools/fetch_godot_api.py` | 抓取官方类参考 XML、完整性校验并原子重建 API 索引（含 `--selftest`） |
| `tools/godot_api_index.json` | Godot **4.7.2** 官方类参考索引（基线 `4.7.2`，`class_count = 1076`） |
| `tools/api_allowlist.txt` | API 精确白名单（当前 137 条，**全部**带 `@文件名` 限定且经全量核对有实际命中） |
| `tools/check_gdscript_syntax.py` | 真实 Godot/GDShader 编译检查、C++ 头路径核对与 C# `dotnet build` 检查 |
| `tools/godot_cpp_headers_4.7.txt` | Godot 4.7 对应的 `godot_cpp/` 可用头文件完整快照（1,150 个头路径，来源固定 tag `10.0.1-stable`） |
| `tools/README.md` | 本说明文档 |

---

## 引擎与编译器真实验证（`check_gdscript_syntax.py`）

### 模式参数

默认不带模式参数时只跑 `--script-blocks`。显式给出任意模式参数后可自由组合：

| 参数 | 作用 | CI 是否阻断 |
|---|---|---|
| `--script-blocks` | 把全库顶层 `class_name` 写入临时工程并 `--import` 生成全局类缓存，然后对每个脚本级块（列 0 有 `extends` 或 `class_name`，兼容 tab 分隔）跑 `godot --headless --check-only --script res://...`；跨块重复顶层 `class_name` 直接判冲突失败而非静默剥除 | **阻断**（`--strict`） |
| `--shader-check` | 提取含 `shader_type ...;` 语句的 `glsl` 围栏与 `gdscript` 三引号内嵌着色器，在 `--headless` 下逐个把 `Shader` 赋给 `ShaderMaterial` 触发 `ShaderLanguage` 完整语法与语义编译 | **阻断**（`--strict`） |
| `--cpp-headers` | 先剥除 C++ 注释并匹配行首 `#include` / `# include` 预处理指令，核对所有 `#include <godot_cpp/...>` 是否存在于 1,150 个官方头文件清单内（注释里的示例 include 不计入） | **阻断**（`--strict`） |
| `--cs-check` | 对非 Unity、含完整类声明的 `csharp` 块逐个建独立 `Godot.NET.Sdk/4.7.2` 工程执行 `dotnet build`（`net8.0`，`TreatWarningsAsErrors=true`）；先剥离 C# 注释/字符串再按 `using UnityEngine...;` 或继承 `MonoBehaviour` 判 Unity、按 `class` 声明判完整类，避免注释里提 `MonoBehaviour` 导致漏编译 | **阻断**（`--strict`） |
| `--wrap-fragments` | 非脚本级教学片段按确定性规则包装（首句为声明类语句 → `extends Node` 类体；其余 → `extends Node` 的 `_fragment_check()` 函数体并加 4 空格缩进）后试编译 | **不阻断**（CI 不加 `--strict`，仅出统计报告） |

通用参数：

- `--godot <路径>` 或环境变量 `GODOT_BIN`（未传时回退 PATH 上的 `godot` / `godot4`）。
- `--strict`：所选模式任一失败即返回非零退出码。
- `--jobs N`：Godot 并行检查进程数（默认 `min(8, CPU 核数)`）；C# `dotnet build` 为串行逐块执行避免 NuGet/编译缓存锁冲突。
- `--articles-dir <目录>`：指定读取的文章目录（默认仓库 `articles/`，供测试夹具使用）。
- `--report <文件>`：把汇总报告写为 LF 文本。
- `--rendering-driver vulkan|opengl3|d3d12`：配合 `--shader-check` 使用。默认空为纯 `--headless`；指定后用离屏窗口（位置 `-32000,-32000`，尺寸 `64x64`）+ 真实渲染驱动编译着色器，用于有 GPU 本机的额外 RHI 后端验证。
- 所有临时工程都放在 `tempfile.TemporaryDirectory()` 下，检查结束（无论通过或异常）自动删除，不污染仓库也不残留临时目录。

### 当前实测覆盖数字（基线 Godot 4.7.2）

| 项目 | 实测结果 | 覆盖口径说明 |
|---|---|---|
| GDScript 围栏总数 | **992** 个 | 由行首锚定的 `split_blocks` 精确解析（不是把字符串里/缩进的 ```` ``` ```` 误算的粗略计数） |
| 脚本级 GDScript 块 | **597 / 597 通过 `--check-only`** | CI 阻断主项；Windows 本机与 Linux Godot 4.7.2 二进制（WSL）实测结果一致 |
| 非脚本级教学片段 | **395** 个；`--wrap-fragments` 原样包装后 **118 / 395** 通过 | 其余 277 个引用了同篇其它片段才定义的变量/函数或缺类上下文；包装只加外壳不编造实现，CI 仅作报告。**全部 992 个围栏 100% 由 `verify_book.py` 静态 `api`/`syntax` 检查覆盖** |
| GDShader 段数 | **28 / 28 通过编译**（26 个 `glsl` 围栏 + 2 个内嵌字符串着色器） | CI 用 `--headless` `ShaderMaterial` 触发 `ShaderLanguage` 语法与语义编译；本机另在 Vulkan（Forward+）、OpenGL3（Compatibility）、D3D12 三个真实 GPU 后端离屏编译也均为 **28/28** |
| C++ `godot_cpp` 头路径 | 书内 **41 处** `godot_cpp/` `#include`，**0 处非法**（23 个不同头路径） | 有效清单 **1,150** 个头（72 个 git 静态头 + 按官方 `binding_generator.py` 规则从 `extension_api-4-7.json` 生成的类/内建类型头） |
| C# `dotnet build` | **6 / 6 通过**（0 错误、0 警告，警告视为错误） | `csharp` 围栏共 **18** 个：按剥离注释后的真实代码识别出 Unity 对照 **5** 个（含 `using UnityEngine...;` 或继承 `MonoBehaviour`）、非完整类教学语句/接口片段 **7** 个（其中 2 个纯 API 片段无 `using`/继承标注，归为片段而非靠首行注释归类）；完整非 Unity 类仍为 **6** 个逐块独立工程编译 |

### 真实编译检查的诚实边界（必读，不虚报）

1. **`Signal.emit(...)` 是可变参数方法**：实测 `hit.emit(1, 2)` 或 `hit.emit("abc")` 在 `--check-only` 下返回码仍为 0（实参个数/类型属运行期检查）；发射未声明的信号名 `typo_sig.emit(...)` 会在编译期报 `Identifier ... not declared`。信号实参正确性需运行场景验证。
2. **GDShader 退出码不可靠**：Godot 报 `SHADER ERROR` / `Shader compilation failed` 时进程退出码仍可能为 `0`，工具因此**扫描输出文本标志**判错（`--selftest` 有专门回归用例）。同理 GDScript 判据同时检查 `returncode == 0` 和 `SCRIPT ERROR`/`Parse Error`/`Compile Error`/`ERROR:` 输出。
3. **dummy RenderingServer 边界**：`--headless` 走 dummy RS，执行完整 `ShaderLanguage` 编译但不生成后端驱动 SPIR-V/HLSL 二进制；驱动层后端编译由本机真实 GPU 三驱动验证补证（本机已跑），CI 用无需 GPU 的 `--headless` 保持确定性。
4. **C++ 未做 SCons 全量编译**：C++ 检查覆盖静态 API 类名、`#include <godot_cpp/...>` 路径与文档级说明，不等于把每个 C++ 示例用 `scons` 全量编成 `.dll`（引擎内自定义模块与 GDExtension 示例依赖各自的 SConstruct 上下文）。自定义模块自建的相对头（如 `modules/summator/summator.h`）不在上游树中属正常。文档中的 GDExtension 构建说明已按 godot-cpp v10 修正：固定 tag `10.0.1-stable`（无 `4.x`/`4.7` 分支），`SConstruct` 传 `{"api_version": "4.7"}` 与命令行 `api_version=4.7`（两段格式，可选 `4.3`–`4.8`；指定 `custom_api_file` 时除外），并把运行加载下限 `compatibility_minimum`（本例 `"4.7.2"`）与之区分；引擎模块构建（`custom_modules=` 等）不走 godot-cpp 不传该参数。
5. **C# 逐块隔离编译**：书稿不同小节重复展示同名 `PlayerController` partial 片段（含各节独立的 `Die()` 示例），因此每个完整类块在独立临时工程编译，避免跨小节合并产生非作者意图的同名冲突。
6. **GDExtension/模块自定义类**：GDScript 示例中引用尚未编译进引擎的扩展类时，书内用 `ClassDB.instantiate("...")` 或不标静态类型的变量演示运行期实例化，保证脚本在引擎编译门禁中可通过，运行期需先构建加载对应扩展。

### C++ 头文件清单（`tools/godot_cpp_headers_4.7.txt`）怎么来的

`godot_cpp/classes/*.hpp` 等大量头文件是 **godot-cpp 构建时生成**的，不在 git 源码树里——只拿 `git/trees` 会把本来正确的生成头误判成「不存在」。本清单 = 官方 `godot-cpp` 固定 tag **`10.0.1-stable`**（commit `7d69bf214ce5f4bd2a75ce9047f606bdd536e679`，与 `master` 该提交同点，清单文件头注释已记录 tag 与 commit）下静态头 + 按该 tag 官方 `binding_generator.py` 的 `camel_to_snake` 与 `_get_file_list` 规则从该 tag `gdextension/extension_api-4-7.json` 计算的生成头（含 `ClassDB` → `classdb_singleton.hpp`、`native_structures` 去掉 `ObjectID` 等细节）合并而成，离线可校验，CI 不需要访问 GitHub API 拉目录树。

---

## `syntax` 规则组细节与作用域约定

- 只把**列 0** 的 `extends` 当作脚本级 `extends`（内层类 `class Foo:` 下缩进的 `extends` 属于内层类）。
- 在 Godot 4.7.2 实测中，`@export_range (0, 10)`（注解名与左括号之间有空格）是**合法语法**，本门禁不把它当语法错误；但成员遮蔽正则会同时兼容带参数和带空格注解（`@\w+(?:\s*\([^)]*\))?\s*`）。
- `func` 重名按缩进作用域分组：根脚本、每个内层 `class` 以及 `if`/`for`/`match` 等块各自独立字典，所以不同内层类同名方法、顶层与内层类同名方法不会误报。
- 字符串与注释先用单遍状态机 `strip_code()` 清空（保留行列宽，支持三引号多行串与 `\"` 转义引号），再做 token/括号判定，避免注释或字符串里的括号、引号、`extends` 造成误判。

---

## 行尾规则（全平台统一 LF）

仓库根目录 `.gitattributes` 配置 `* text=auto eol=lf`，Git 在仓库与所有平台工作区统一使用 LF。门禁 `structure` 对所有平台（不分 Windows / Linux）统一检查 `articles/*.md` 与根目录 `README.md`、`_cover.md`、`_sidebar.md`、`CONTRIBUTING.md`、`index.html`：任何 `CR`（包括 CRLF 或裸 CR）都判为 `error`。内部链接存在性按 `git ls-files` 结果判断，只存在本地但被 `.gitignore` 忽略的文件不能当链接目标。

---

## 索引从哪来（`fetch_godot_api.py` 原子与完整性保证）

`tools/godot_api_index.json` 由 `tools/fetch_godot_api.py` 生成：

1. 列出 `godotengine/godot@4.7.2-stable` 下全部类参考 XML 清单（**1,078** 条路径：官方目录树汇总，落盘缓存 `.audit-tmp/classxml/<tag>.paths.json` 按 tag 隔离）。其中 `@GlobalScope` 与 `@GDScript` 两个伪类文档的 `m`/`c`/`e` 合并进索引顶层 `global` 条目（`ApiIndex.builtins` 自动并入 `global.m`，含 `print_debug`、`get_stack`、`is_instance_of`、`type_exists` 等全局函数），`classes` 只保留 **1,076** 个真实类（`class_count = 1076`，不含任何 `@` 开头键）。
2. 下载与缓存命中的每个 XML 都必须能被 `ElementTree` 解析且根标签为 `<class>` 且 `name` 非空（坏缓存视为未命中重下，合法下载先写随机临时文件再 `os.replace`）。清单缓存（`.paths.json`）命中前与 `build_index(paths=None)` 读清单时都强制校验：JSON 可解析、为列表、每项为符合目录规则的 `.xml` 路径、无重复路径且条数 `>= 500`；`list_paths` 遇坏清单缓存视为未命中联网重拉并用随机临时文件 + `os.replace` 原子重写；`build_index` 遇坏清单抛 `RuntimeError` 且绝不覆盖原索引。显式传 `paths=[...]` 的小列表仅作自检/受控调用入口，同样要求非空、无重复。
3. 下载结束后若失败数 `bad > 0`，直接返回退出码 `2` **不重建索引**，保留原有好索引。
4. `build_index(tag, ...)` 只按官方清单逐个构建：清单内 XML 缺失、XML 损坏或出现重复类名立即抛错，**绝不覆盖原索引文件**；全部成功后写临时文件再 `os.replace` **原子替换**，统一 LF 行尾写出。
5. 属性 `<member>` 的 `getter`/`setter` 名称也纳入类的方法表 `m`（这样 `ENetMultiplayerPeer.get_host` 等属性访问器能被识别，同时 `Curve.get_point_count` 等真实方法正确收录）。
6. `<member>` / 枚举注意：Godot 4.7.2 的类 XML 枚举成员主要写在 `<constants>` 里并用 `enum="枚举名"` 属性归属枚举，而不是单独的 `<enums>` 段；解析器保留 `<enums>` 分支仅作向前兼容。
7. 下载镜像：脚本内置 `github.com/.../raw` → `gcore.jsdelivr.net` → `fastly.jsdelivr.net` → `cdn.jsdelivr.net` 逐个回落；`raw.githubusercontent.com` 在部分网络下超时，不作为唯一来源。若网络长时间拉不动，可用稀疏克隆 `git clone --depth 1 --filter=blob:none --sparse --branch <tag>` 取官方 `doc/classes` 与 `modules/*/doc_classes` XML 后离线 `--index-only` 构建，并用 `bad == 0` 与原子逻辑保护。

索引命令：

```bash
python tools/fetch_godot_api.py                   # 默认 tag 4.7.2-stable，完整下载并原子建索引
python tools/fetch_godot_api.py --tag 4.6-stable  # 指定其它官方 tag（换基线时）
python tools/fetch_godot_api.py --index-only      # 只按本地已下载缓存 XML 离线建索引
python tools/fetch_godot_api.py --selftest        # 跑完整性/原子性自检（当前 13/13）
```

---

## 判据自检（`--selftest`）

判据必须先用「已知会错的正例」与「绝不能误报的负例」自证有牙，且自检一律使用**空白名单**（避免白名单把自检正例放行）：

- `python tools/verify_book.py --selftest`：当前 **143 / 143** 通过。覆盖 API 历史 P0（`LOD3D`、`shadow_max_distance`、`bake_mode`、类型不匹配、`.empty()`、参数/返回值类型标注、`self` 成员、跨函数局部变量类型隔离与作用域恢复、三引号字符串泄漏、`C#` 方法核对、GDShader 内建变量与全局变量等）+ `syntax` 25 条 + `structure` 28 条 + `stats` 17 条 + 版本/前置知识/基线 11 条 + 白名单作用域 4 条 + 终审新增 14 条（C/C++/C# 注释与字符串剥离后核对、注释/字符串假 `class_name` 不污染 `user_classes`、`--rules` 参数校验）+ 延后项收口新增 13 条（白名单三段/@file/非空理由/重复键格式校验、无 git 回退按 `.gitignore` 拒绝忽略链接、`本卷定位` 卷名与篇数、粗体 `Godot 版本` 尾注与内部链接书名号核对）。
- `python tools/fetch_godot_api.py --selftest`：**13 / 13** 通过（getter/setter 入 `m`、坏 XML/缺文件拒绝且不覆盖原索引、坏 JSON 或 1 条短 manifest 拒绝、坏清单缓存触发联网重拉并原子重写、坏 XML 缓存重下且好缓存命中复用、`@GDScript`/`@GlobalScope` 合并进 `global` 等）。
- `python tools/check_gdscript_syntax.py --selftest`：**27 / 27** 通过（脚本级识别排除内层缩进 extends 与三引号字符串、`wrap_fragment` 两类包装、错误输出判据含 `shader rc=0` 回归保护、GDShader 源码提取排除纯 GLSL 与注释干扰、C++ 头匹配与行号、C# 分类排除 Unity 与非类片段，以及终审新增 7 条：C# 注释/字符串里 MonoBehaviour 与 using 不误判 Unity、tab 分隔 `class` 仍入选、`--strict` 空目标保护、`--import` 非零抛 `RuntimeError`），以及延后项收口新增 5 条（`extends` 后 tab 判脚本级、`class_name` 后 tab 剥除、跨块重复 `class_name` 冲突失败结果、C++ `# include` 空格识别、注释内 include 排除与行号精确）。

此外 `task` 级的端到端验证还包含在临时夹具目录上调用真实 Godot/dotnet 的 CLI 测试：故意放入信号名拼错、类型赋值错、调用不存在方法、坏着色器、错 C++ 头、错 C# 方法时 `--strict` 必须返回非零退出码，缺二进制时返回 `2`。

---

## 白名单纪律（`tools/api_allowlist.txt`）

格式与解析规则（`Allowlist`）：

```text
rule|精确token@文件名.md|依据理由
```

- **`@文件名` 强制限定**：代码层 `allows(rule, token, filename)` **只查** `rule|token@当前文件名` 键——即使有人写了一条不带 `@文件名` 的全局条目，也不会生效（`--selftest` 有专门用例拦截无 `@file` 放行与空文件名匹配）。成员级 token 必须写精确 `Class.member`，不允许裸成员名跨类通配。
- 当前文件共 **137** 条有效条目，**137 条全部带 `@文件名`**（`unknown_class` 109 条、`unknown_member` 28 条），且经空白名单全量比对**无未命中死条目**；`Allowlist` 解析时遇到非三段、无 `@file`、空理由或重复键立即抛 `ValueError`（门禁退出码 2），不静默跳过。
- 只允许收**已逐行核实的内容性提及**，典型类别：
  - 正文明确写「引擎/本版本没有这个 API 或类」的**反例说明**（如某句专门指出 `X` 不存在）。
  - 引擎 C++ 内部未导出到脚本层的类型/符号说明（正文解释实现机制）。
  - 迁移对照或对比文字里有明确语境的特定标识符。
- **严禁**用白名单掩盖真实代码错误：代码里调错方法、写错类名、用错参数一律改书稿代码。符号一旦进入当前基线官方索引，必须删除对应条目（`--selftest` 与全量 `api` 复核同步检查）。
- 白名单文件里的 `#` / `##` 开头行是注释（分组标题不计入解析条目）。修改白名单后必须跑 `python tools/verify_book.py --selftest` 和 `python tools/verify_book.py --rules api --strict`。

---

## 换基线流程要点（升 Godot 版本时）

1. 先确认 GitHub 官方 release tag 名（如 `4.7.2-stable`，而书内版本号写 `4.7.2`）：`gh api repos/godotengine/godot/tags`。
2. 缓存目录必须按 tag 隔离（`.audit-tmp/classxml/<tag>/`），避免不同基线 XML 混入同一索引。
3. 网络拉取不稳定时可用 `git clone --depth 1 --filter=blob:none --sparse` 稀疏取官方 XML，再核对与 CDN 版一致后离线 `--index-only` 重建；始终依赖脚本内建的 `bad == 0`、XML 完整性校验与 `os.replace` 原子写入。
4. 换基线后顺序执行：
   - `python tools/fetch_godot_api.py --selftest`
   - 重建索引（确认 `bad == 0`、`class_count` 等于去除 `@` 伪类后的真类数）
   - `python tools/verify_book.py --selftest`（阳性对照在新基线仍成立；若某「不存在」正例在新基线已存在，先核对官方 XML 后更新自检用例并记录理由）
   - 全量 `--strict` 修书 → 重对账并精简白名单（进基线的条目立即删）
   - 用对应版本的真实 Godot 二进制跑 `check_gdscript_syntax.py` 全模式 `--strict`（Godot 二进制版本、`tools/godot_api_index.json` 版本、C# `Godot.NET.Sdk` 版本与 CI 下载版本保持同步；C# 版本对应在 `check_gdscript_syntax.py` 的 `CS_SDK_VERSION` 常量，头快照 `godot_cpp_headers_4.7.txt` 也要按新基线重新生成）。
5. 若升级 Godot 基线，还要同步检查 `README.md`、`_cover.md`、书内基线说明和 CI 中的下载 URL、SHA-256 与官方 SHA-512/SHA256 校验值。

---

## 统计口径（`stats`）

| 指标 | 精确定义 |
|---|---|
| 文章文件数 | `articles/` 下 `.md` 文件数（当前 **76**：72 篇编号 + 4 个附录） |
| 正文中文字数 | 剔除代码围栏后的 CJK 汉字（`U+4E00`–`U+9FFF`）计数（当前实测 **212,591**；门面写「约 21.3 万字」容差 ±0.06 万，精确表格「约 212,591 字」查精确值） |
| 代码行数 | **带语言标记**的代码块内非空行数（不含围栏本身；当前 **32,197**） |
| 代码块数 | 全部 ```` ``` ```` 围栏个数（当前 **1,547**，其中带语言标记 **1,265**） |
| 示意图 | 含制表符画框线（或 `+--` 框线）的连续 ≥3 行图示块（当前 **231**） |
| 表格 | 正文中以 `|` 开头且以 `|` 结尾的连续 Markdown 表格块（当前 **725**） |

校验位置：

- `README.md` 简介和统计表：检查篇数（总数/编号数/附录数）、代码行、代码块数、正文中文字（「约 X 万字」与精确字数两种写法**都查，不短路**）、示意图（`N 张示意图` 或 `N 张 ASCII 示意图` 以及表格 `A / B` 列）与表格数。
- `_cover.md`：同样核对封面上的篇数、代码行、代码块数、万字读数与示意图/表格。
- `articles/68-project-summary.md`：核对「总文章数 / 总字数 / 代码量 / 图表」与「分类统计」各行及合计行和 `_sidebar` 分组篇数一致。
- 有自报字数尾注的文章：恰好 1 处 `字数：约 N 字（不含代码块）`、`（不含代码块）` 不重复、与实测该篇正文 CJK 偏差 ≤10%。
- `README.md`「目录」：各 `###` 分组声明的 `（N 篇）` 等于该分组列表条数，并与 `_sidebar` 对应分组条数一致（`附录` 组不强制写篇数声明，但列表条数仍核对）。
- `--update-stats` 会把上述读数按精确规则写回门面、68 与自报尾注（自报尾注取整到百位）；默认门禁只读不写。

---

## CI 与分支保护

`.github/workflows/book-check.yml` 触发条件（Task 12 配置）：

- `push` 仅对 `main` 分支触发（功能分支推送不重复触发 push CI，统一由 PR 触发）；
- `pull_request`（所有面向 `main` 等目标的 PR）；
- `workflow_dispatch`（手动触发）；
- `concurrency`：`group` 为工作流名 + `github.ref`，`cancel-in-progress: true`（同一分支新提交自动取消过时的旧运行）。

包含两个始终运行、无手动开关跳过的阻断 job：

1. **`书稿静态门禁（strict）`**（job id `verify`）：
   - `python tools/verify_book.py --selftest`
   - `python tools/fetch_godot_api.py --selftest`
   - `python tools/verify_book.py --strict --report gate-report.txt`
   - 无论成败（`if: always()`）上传 `gate-report` artifact。
2. **`引擎编译门禁（Godot 4.7.2）`**（job id `godot-engine`）：
   - `continue-on-error: false`，超时上限 30 分钟。
   - 用 `actions/setup-dotnet@v4` 安装 .NET 8 SDK。
   - `curl --fail -sSL --retry 3` 下载 `Godot_v4.7.2-stable_linux.x86_64.zip`（77,860,424 字节）和官方 `SHA512-SUMS.txt`；解压前先通过固定 SHA-256（`sha256sum -c`）与官方 SHA-512（`grep ... | sha512sum -c -`）**双重校验**（Godot 4.7.2 release 不发布 `SHA256SUMS` 文件，官方校验文件为 `SHA512-SUMS.txt`）。
   - 运行 `check_gdscript_syntax.py --selftest`（15/15）。
   - 4 个阻断检查步骤（`if: ${{ !cancelled() }}`，前一步失败也会跑完其余检查并把步骤判红，方便一次看全问题）：
     - `--script-blocks --strict`
     - `--shader-check --strict`
     - `--cpp-headers --strict`
     - `--cs-check --strict`
   - 1 个非阻断报告步骤：`--wrap-fragments`（不加 `--strict`，输出片段包装通过率统计）。
   - 全部报告 `report-*.txt` 通过 `upload-artifact@v4`（`if: always()`）上传为 `godot-engine-reports`。

合并纪律：`main` 分支保护要求必须经 Pull Request 且上述 CI 检查通过才可合并（分支保护在合并后按 PR 上实际 check-run 名称配置），并要求管理员同样遵守。
