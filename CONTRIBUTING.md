# 贡献与写作规范（CONTRIBUTING）

本文约定《深入理解 Godot 引擎》的书稿体例、版本口径、代码示例要求、统计与性能标注纪律、API 白名单使用规则以及提交与合并流程。自动门禁实现在 [tools/verify_book.py](tools/verify_book.py)（工具说明见 [tools/README.md](tools/README.md)），多数规则由脚本强制检查；修改规范时请同步更新门禁判据与自检。

---

## 1. 版本口径（先分清三件事）

1. **全书固定核对基线：Godot 4.7.2**
   - API 存在性一律对照 `tools/godot_api_index.json`（由 `tools/fetch_godot_api.py` 抓取 Godot 官方 4.7.2 类参考 XML 生成）。
   - 正文里的源码路径与行号引用按 Godot **4.7.2** 源码核对。
   - 篇末「Godot 版本」尾注统一写 `4.x（基线 4.7.2；本文涉及的版本差异已在行内标注）`（可附具体差异说明）。
2. **官方当前最新稳定版不等于本书基线**
   - 截至 2026 年 12 月，官方当前最新稳定版为 **Godot 4.8**（4.8-stable 于 2026-12-10 发布）。
   - 正文介绍版本历史或现状时应写明日期口径（如「截至 2026 年 12 月」），不得把基线版本写成「当前最新稳定版」，也不得残留「本书基线是 4.3 / 本文基线是 4.3」之类过时声明。
   - 涉及其它版本的差异，用行内版本注记说明（例如「该接口自 4.4 起提供，4.3 中不存在；本书基线 4.7.2 已包含」）。历史版本对比中正常提及 4.3/4.4 不受限制。
3. **`compatibility_minimum` 与基线是两个概念**
   - `compatibility_minimum` 是写在 `.gdextension` 里给**运行引擎**看的最低兼容版本下限：引擎版本低于它时拒绝加载扩展。
   - GDExtension 的 ABI 兼容方向是**向后兼容**：用较早小版本的 godot-cpp 构建的扩展可在较晚小版本引擎运行，反之不保证。
   - 示例按本书 4.7.2 基线构建时写 `compatibility_minimum = "4.7.2"`，正文代码值与解释必须一致；若要声明支持更低版本运行引擎（例如只用到 4.3 时代 API 并以 `api_version=4.3` 构建），必须写清构建目标 `api_version`、最低运行下限与本书基线 4.7.2 三者的区别。
4. **godot-cpp v10 独立版本与 `api_version`**
   - godot-cpp 自 **v10** 起独立版本编号，官方仓库**没有** `4.x` 或 `4.7` 小版本分支。本书 4.7.2 基线示例使用固定 tag **`10.0.1-stable`**（`git clone -b 10.0.1-stable` 或 submodule 检出该 tag / 锁定提交 SHA），禁止指引读者克隆不存在的 `4.x` / `4.7` 分支。
   - `api_version` 是 SCons **构建目标 API 参数**，两段小版本格式（godot-cpp `10.0.1-stable` 支持 `4.3` / `4.4` / `4.5` / `4.6` / `4.7` / `4.8`），不能写三段 `4.7.2`；未显式传 `custom_api_file` 时缺省 `api_version` 会报 `UserError`。
   - 扩展 `SConstruct` 写 `env = SConscript("godot-cpp/SConstruct", {"api_version": "4.7"})`（官方 README 推荐），命令行构建传 `scons ... api_version=4.7`；引擎本体自定义模块构建（`custom_modules=...`）不走 godot-cpp，不传 `api_version`。

---

## 2. 篇数、卷册与阅读顺序

- 仓库共 **76 个 Markdown 内容文件**：`articles/` 下 **72 篇编号文章 + 4 个附录（A–D）**。
- **`_sidebar.md` 是全书唯一阅读顺序来源**：
  - 卷组顺序为九卷正文 + `全书总结`（第 68 篇）+ `附录`（A–D），共 11 个分组。
  - 文件名前缀数字是**编号**，阅读顺序以 `_sidebar.md` 列表顺序为准（例如第 53 篇排在第一卷、第 42 篇排在第四卷末尾、第 68 篇《项目总结》放在正文之后与附录之前）。历史上第 42 篇文件名保留为 `42-particle-system.md`，但内容标题固定为「第 42 篇：动画性能优化」，与第二卷第 20 篇《粒子系统》分工不同，引用时以 H1 标题为准。
  - 每篇文末 `**上一篇**` / `**下一篇**` 链接目标必须与 `_sidebar.md` 前后相邻项一致，且各出现恰好 1 次；首篇（当前第 1 篇）无 `上一篇` 链接，全链最后一篇（当前附录 D）无 `下一篇` 链接。附录之间同样保持链式衔接。
  - 根目录 `README.md` 的「目录」各 `###` 分组标题中的 `（N 篇）` 必须与该分组列表条数一致，并与 `_sidebar.md` 分组对应（`附录` 组可不写篇数，但列表条数仍须一致）。
- 新增、移动或重命名文章时：同步修改文件名或标题、`_sidebar.md` 分组与顺序、`README.md` 目录、全部受影响篇目的 `prev/next` 链接与相邻篇「下一章预告」，并运行全量门禁核对。

---

## 3. 文件、编码与链接

- **编码与行尾**：UTF-8、纯 **LF** 行尾，禁止任何 `\r` 字符。根目录 `.gitattributes` 配置 `* text=auto eol=lf`，Windows 本地也请开启自动换行规范化或直接用编辑器保存 LF。
- **内部链接**：
  - 可写根路径（如 `/articles/01-godot-overview.md`）或相对于当前文件的正确相对路径（根目录文件直接写 `tools/verify_book.py`）。
  - 目标必须在 `git ls-files` 结果中（或为其目录）：**只存在本地但被 `.gitignore` 忽略的文件不能作为链接目标**，否则线上阅读是死链（无 git 环境的回退分支同样按 `.gitignore` 排除被忽略路径）。
  - 支持 `[文字](路径)`、`[文字](<含空格路径>)` 与 `<本地文件.md>` 自动链接；行内代码与代码围栏中的方括号语法不会被误判为链接，但仍不要在里面放假链接误导读者。
  - 指向本地文章的链接若把文字写成书名号标题（`《...》`），书名号内文字须为目标文章真实 H1 的子串（写标题部分或完整「第 N 篇：标题」均可）。

---

## 4. 篇首体例（非附录 72 篇，含第 68 篇）

非附录篇目前 40 行必须包含以下信息（代码围栏内的文字不计）：

1. **H1 一级标题**：全文恰好 1 个 `# ` 标题。
   - 编号文章：`# 第 N 篇：标题`，其中 `N` 必须与文件名前缀数字一致（如 `01-...` 对应 `# 第 1 篇：...`，不强制两位补零）。
   - 附录：`# 附录 X：标题`（`X` 为 A–D）。
2. **`本章导读`**：可用 `> **本章导读**：...` 引用块形式，或 `## 📖 本章导读` 小节形式，前 40 行内能看到 `本章导读` 标识。
3. **`本卷定位`**：格式 `> **本卷定位**: 第X卷 卷名（N 篇）`，卷名与 `_sidebar.md` 分组标题对应、篇数 `N` 与该组实际篇数一致；第 68 篇写 `> **本卷定位**: 全书总结`。
4. **`前置知识`**：格式 `> **前置知识**：...`（全角或半角冒号均可），冒号后内容不能为空。
   - 引用其它文章用「**第 N 篇**」，标题用书名号时写目标真实 H1 去掉「第 N 篇：」后的名称或其主要部分，门禁会校验书名号标题是目标 H1 的子串。
   - **首处文章引用不得写成「第 N 章」**；只有引用某篇文章内部章节时才在其后写「第 8 章」「第 5.5 ~ 5.7 节」（例如 `第 11 篇《Godot 渲染架构概述》第 8 章「渲染线程模型与帧管线」`）。
   - 引用篇号必须在 1～72 范围内。跨卷并列前置、无前置（写「无」）或建议通读某卷均可。
5. **`难度`**：格式 `> **难度**：...`（门禁兼容现有 `> **难度等级**：...` 写法），冒号后不能为空；新增或修订篇目优先统一用 `难度`。
6. 附录不强制要求上述前置元信息与篇末导航块，但 H1、LF 行尾、链接有效性与统计口径同样受门禁检查。

---

## 5. 标题层级、表格与篇末结构

- **标题层级**：`#` 到 `######` 不得跳级（例如 `##` 后直接 `####` 判为错误）。代码围栏内的 `#` 注释不算标题。
- **Markdown 表格**：
  - 表格行统一以 `|` 开头并以 `|` 结尾，同一表格块各行列数一致。
  - 单元格内竖线必须写成行内代码 `` `a|b` `` 或转义 `\|`；门禁统计列数时会忽略这两类竖线，裸写 `a|b` 会被判列数不一致。
- **篇末四要素**（非附录篇目最后 300 行内）：
  - `## 🔗 延伸阅读`（或 `###` 等含「延伸阅读」的小节标题——必须是真标题，正文提一句「延伸阅读」不算）。
  - 官方文档 / 类参考链接（使用可访问的真实 URL，不得编造 docs 路径或虚构博客文章链接）。
  - 唯一的粗体尾注 `**Godot 版本**: 4.x（基线 4.7.2；本文涉及的版本差异已在行内标注）`（可在末尾附具体差异说明；门禁按基线 4.7.2 校验该格式）。
  - 符合第 2 节规则的 `**上一篇**` / `**下一篇**` 导航链接。

---

## 6. GDScript / C# / C++ / GDShader 代码示例规则

1. **围栏标注语言**：代码围栏必须带语言标记（`gdscript`、`cpp`、`csharp`、`glsl`、`ini`、`bash` 等），不带语言标记的围栏会漏出「代码行数」统计口径。
2. **完整脚本片段（含顶层 `extends` 或 `class_name` 的 `gdscript` 块）**：
   - 脚本级 `extends` 至多一条，位置在 `@tool` 与 `class_name` 之后、所有变量与函数语句之前（`class_name` 写在 `extends` 前后在 Godot 4.7 均可解析，但推荐 `@tool` → `class_name` → `extends` 顺序）。
   - 一个围栏至多一个顶层 `class_name`；多个独立类拆成独立围栏，或使用缩进的内层类 `class Foo:`（内层 `class Foo extends Bar:` 或下一行缩进 `extends Bar` 均支持）。**不要使用 GDScript 不存在的 `interface` 关键字**，用抽象基类方法约定接口。
   - 同一类作用域内不得重名定义两个 `func`；不同内层类之间同名方法是正常的。
   - 类成员 `var` 不得遮蔽父类属性（例如 `Node` 子类里 `var name`）；`@export_range(0, 10)` 等带参注解（括号前可有空格）同样参与检查。
   - 生命周期回调 `_ready` / `_process` 与 `$` 取节点、`get_tree()`、`get_node()` 只用于 Node 派生类。`class_name` 不写 `extends` 时默认继承 `RefCounted`，不能在里面调 `get_tree()` 或 `$`。
   - 注解与节点类型匹配：`@export var x: SomeNodeClass` 的类必须继承 `Node`；`RefCounted` 子类不能作为 `@export` 类型。
3. **换行与缩进**：
   - 括号外不允许以二元运算符（`+`、`-`、`*`、`and`、`or` 等）结尾后直接换行——要么用 `(...)` 把表达式包起来，要么行尾加 `\` 续行。
   - 括号外不允许下一行以 `.method()` 开头做链式换行。
   - 同一行缩进不要混用 tab 与空格；同一脚本文件内统一缩进风格（避免拼接片段时出现一半 tab 一半空格）。
   - 字符串模板（`"""..."""`）里的内容不会被当成 GDScript 语法检查；普通字符串里的转义引号也不会泄漏成符号。
4. **API 真实性（基线 4.7.2）**：
   - 方法、属性、信号、枚举常量、全局类名以 4.7.2 官方类参考索引为准；`getter/setter` 背后的属性也在索引内。
   - Godot 3 残留写法判错：数组/字典清空判断用 `.is_empty()`，不写 `.empty()`；信号连接用 `signal.connect(callable)`，不用 `connect("sig", self, "...")` 旧式签名除非显式说明版本差异。
   - `Input`、`Vector3` 等 Godot 类型不会因为是 Unity 同名词而被豁免。
   - C# 示例调用 Godot 已知类型方法时按官方成员核对（C# 为 PascalCase 方法名）；全部 `csharp` 围栏须通过 Roslyn 编译器语法树解析（注意顶层语句必须放在类型声明之前 `CS8803`、局部函数不能带 `private` 修饰符 `CS0106`、字段初始化器中即使写在 lambda 内也不能引用实例字段 `CS0236`——闭包捕获变量放到方法体内最稳），完整非 Unity 类还须通过 `dotnet build`（警告视为错误）。
   - C++ `godot::` 命名空间类名、`memnew(...)` 类名须在官方索引或当前示例已声明的自定义类中；`#include <godot_cpp/...>` 路径以固定版本 `godot-cpp`（4.7 示例对应官方 tag `10.0.1-stable`）的静态头与 `gdextension/extension_api-4-7.json` 生成头清单（`tools/godot_cpp_headers_4.7.txt`）为准。
   - GDShader 按 `shader_type`（`spatial` / `canvas_item` / `particles` 等）检查内建变量合法性；不把 GLSL 原生写法直接混进 Godot `Shader` 内建输出名。
   - 常用 API 的精确签名别凭习惯猜（均已由真编译验证过）：
     - GDScript `Array` 没有 `.sum()` 方法（用循环求和）；`CanvasItem` 重绘用 `queue_redraw()`（`update()` 是 Godot 3 已移除旧名）。
     - `var_to_bytes` / `bytes_to_var` 只收 1 个参数；要序列化 `InputEvent` 等对象用 `var_to_bytes_with_objects` / `bytes_to_var_with_objects`。
     - 鼠标键常量是 `MOUSE_BUTTON_LEFT` / `MOUSE_BUTTON_RIGHT`（不写 Godot 3 的 `BUTTON_LEFT`）；车辆轮子下标用 `get_child(i)`（`$Wheels[0]` 是对 Node 按下标索引，编译报错）。
     - `EditorSettings.get_setting()` 只收 1 个参数（默认值用 `has_setting()` 先判断，与 `ProjectSettings.get_setting(path, default)` 不同）；`EditorResourcePreview.queue_resource_preview` 收 4 个参数 `(path, receiver, receiver_func: StringName, userdata)`。
     - `EditorImportPlugin._import` 后两个参数类型是 `Array[String]`（不是 `PackedStringArray`，否则报签名与父类不匹配）。
     - `ResourceLoader.load_threaded_request()` 返回 `Error` 错误码而不是加载器对象；轮询用 `load_threaded_get_status(path)`，协程内递归调用自身必须加 `await`（更推荐用 `while` 循环替代递归协程）。
     - GDScript 不允许函数内定义带名字的嵌套 `func`（只允许匿名 lambda 赋给变量），也不允许参数命名为关键字 `class_name`；运行时 `GDScript.new()` 动态拼源码不要写 `class_name`。
     - 自定义方法不要覆盖 `Object` 或引擎原生方法/setter 名（如 `get`、`disconnect`、`is_connected`、`set_attenuation_model`、`set_max_distance`）：轻则 native override 警告视为错误，重则签名不匹配。改名为 `get_json` / `get_object` / `disconnect_network` / `is_tcp_connected` / `apply_*` 并同步改内部调用。
     - 声明基类与属性类型要匹配：`@export` Node 类型必须放在 Node 派生类里（`RefCounted` 默认基类不行）；赋给 `MultiMesh.mesh` 的应是 `Mesh` 资源而不是 `.tscn` `PackedScene`；`Compositor` 挂在 `WorldEnvironment` / `Camera3D` 的 `compositor` 属性上，不在 `Environment` 资源上。
     - GDExtension / 自定义 C++ 模块注册的类（如示例里的 `Summator`、`WaveEmitter`、`AudioFXPlayer`）不在引擎二进制里：GDScript 示例用 `ClassDB.instantiate("类名")`（配合不标静态类型的变量或 `call`）演示运行期获取，避免未加载扩展时静态编译失败。
5. **真实引擎编译门禁（`tools/check_gdscript_syntax.py`）**：
   - **GDScript 脚本级块**（列 0 含 `extends` 或 `class_name` 的围栏）：CI 阻断范围，100% 通过 Godot 4.7.2 `--check-only`。本地复跑：`python tools/check_gdscript_syntax.py --godot <二进制> --script-blocks --strict`。
     - 引用跨块自定义 `class_name` 时，门禁先写全库 `class_name` 脚本并跑 `--import` 生成全局类缓存再编译；同篇其它代码块才定义的裸函数/变量引用不会自动豁免，应补全方法实现或改为参数传入。
     - **信号发射实参与 `--check-only` 边界**：`Signal.emit(...)` 在 GDScript 里是可变参数方法，`.emit(1, 2)`、`.emit()` 漏参或类型不符**不**在 `--check-only` 报解析错误（运行期调用已连接回调时才报错，且进程退出码常为 0，引擎输出 `ERROR: Error calling from signal ...`）；发射未声明信号名 `typo_sig.emit(...)` 在编译期报 `Identifier not declared`。因此书内静态门禁另用 `signal_emit` 在能解析签名时核对 `.emit` 与字面量 `emit_signal` 的实参个数和简单字面量类型，CI 另用 `--signal-runtime` 8 个真实发射探针验证回调投递与运行期报错契约；无监听者时的业务信号逻辑、函数体运行期逻辑与 `load()` 运行时资源是否存在仍需在具体场景里运行验证。
     - 非脚本级教学片段（其余约 400 个围栏）100% 由 `verify_book.py` 静态 `api` / `syntax` 检查；`--wrap-fragments` 提供确定性 `extends Node` 类体/函数体包装试编译统计（只加外壳不编造跨片段变量/函数实现，CI 仅作报告统计，不加 `--strict` 不阻断）。
   - **外部路径与 `preload`**：`preload("res://...")` 要求文件在解析期就存在；书稿示例中读者工程自建的脚本/场景/贴图/音频路径一律改用 `load(...) as <具体类型>` 并做 `null` 判空（或 `@export` 让编辑器拖入），在正文说明路径需按工程替换。
   - **GDShader 编译门禁**（`--shader-check`，CI 阻断）：对含 `shader_type ...;` 语句的独立 `glsl` 围栏与 `gdscript` 三引号内嵌着色器，在 `--headless` 下把 `Shader` 赋给 `ShaderMaterial` 触发 Godot `ShaderLanguage` 完整语法与语义编译。
     - 判定看输出里的 `SHADER ERROR` / `Shader compilation failed`（Godot 报 shader 编译错误时进程退出码仍可能是 0，绝只看退出码）。
     - 边界与真实后端补充：`--headless` 走 dummy RenderingServer，不生成驱动二进制；CI 除 headless 外还在 `xvfb-run` 下用 Mesa **lavapipe** 软件 Vulkan 跑真实 Vulkan RHI 编译门禁（全 28 段在 lavapipe 与 NVIDIA Vulkan/D3D12 均实测 28/28）。OpenGL3（GLES3）不支持 `compute`/`fog` 两类着色器，故 OpenGL3 报告为 26/26 通过并单列跳过 2 段后端不支持类型（不计入通过也不计失败）。工具 RHI 模式强制断言适配器名非空且驱动匹配，防止 dummy RS 假回退（不能只看 `get_current_rendering_driver_name()`）。
     - 常见 GDShader 错误：注释只用 `//` 不写 `#`；没有 `vec3(int)` 构造（写 `vec3(float(i))`）；`TEXTURE` 只在 `canvas_item` 有（`spatial` 材质写显式 `uniform sampler2D`）；粒子着色器没有 `randf()`（用 `INDEX`/`RANDOM_SEED` 加整数哈希函数）也没有 `POSITION`/`ROTATION` 变量（粒子位置写 `TRANSFORM[3].xyz`）；节点常量 `GPUParticles3D.EMIT_FLAG_*`（给 `emit_particle` 用）与着色器内建 `FLAG_EMIT_*`（给 `emit_subparticle` 用，注意是 `ROT_SCALE`）不要混为一谈。
   - **C++ `godot_cpp` 头路径门禁**（`--cpp-headers`，CI 阻断）：所有 `#include <godot_cpp/...>` 必须存在于 `tools/godot_cpp_headers_4.7.txt`（git 静态头 + 按官方仓库根 `binding_generator.py` 规则从 `extension_api-4-7.json` 生成的完整类/内建类型头集合，共 1,150 个；注意 `classes/*.hpp` 是构建时生成的，不在 git 源码树里，不能只用 git tree 判断它们不存在）。第 69 篇自包含示例（`Summator`/`MotionSprite`）另由 `tools/verify_gdextension_build.py` 在 CI 做真实 SCons 全量编译并在 Godot 中加载运行断言（依赖完整引擎源码树的自定义模块和示意第三方库 `libsoundfx` 片段不做全量链接，如实写明）。
   - **C# 编译门禁**（`--cs-check`，CI 阻断）：
     - 对非 Unity、含完整类声明的 `csharp` 块逐个建独立临时工程 `dotnet build`（`Godot.NET.Sdk/4.7.2`、`net8.0`、`TreatWarningsAsErrors=true`，当前 6/6）；同时用 Roslyn（NuGet 固定 `Microsoft.CodeAnalysis.CSharp` `4.11.0`，跨 SDK 版本依赖一致）对**全部 18 个** `csharp` 围栏（含 Unity 对照与片段）做编译器语法树解析（当前 18/18 0 语法错误）。分类按剥离注释后的代码区分：Unity 类块 5、纯 Unity API 片段 5（`GameObject` 等）、非完整非 Unity 片段 2；Unity 对照依赖 Unity 程序集，不在 Godot.NET.Sdk 下做语义 `dotnet build`。
     - C# 侧已验证的硬规则：继承 `GodotObject`（如 `Node`）的类必须加 `partial`（否则分析器报 `GD0001`）；`Vector2`/`Vector3` 是值类型，`Velocity` 返回的是副本，要先 `var velocity = Velocity;` 在局部变量上改再 `Velocity = velocity;`（直接 `Velocity += ...` 或 `Velocity.X = ...` 报 `CS1612`）；`GDScript.New()` 返回 `Variant`，要 `.As<Node>()`（或 `.As<GodotObject>()`）转成对象引用后才能 `.Call` / `.Get`；缺 `using System;` 时 `Func<,>` 等类型直接编译失败；C# 顶层语句示例必须把执行语句放在类型声明之前（`CS8803`），局部函数不带 `private` 等访问修饰符（`CS0106`），闭包捕获的局部变量写在方法体内（避免字段初始化器引用实例成员 `CS0236`）。

---

## 7. 性能数字标注（`perf` 规则）

- 正文中出现 `FPS` / `fps` / `ms` / `毫秒` / `帧/秒` / `MB` / `GB` 等带数值的性能读数时，必须在其邻近窗口内标注口径：
  - 普通段落：读数行上下各约 8 行内出现 `示意数据`、`测试条件`、`测试环境`、`实测`、`基准` 或 `Benchmark`（不区分大小写）之一。
  - 表格：从该表表头往前 6 行到当前行之间能找到上述标注词（表前说明测试平台/场景/帧率上限，或明确写「示意数据，非实测承诺」）。
- 标题里的「FPS 游戏」这类题材词不触发规则。不要把编造的精确性能百分比伪装成实测结论；未在固定硬件与场景实测的数字标为「示意数据」。

---

## 8. 统计口径与 `--update-stats`

门禁实测口径（`compute_stats`）：

| 指标 | 精确定义 |
|------|----------|
| 文章篇数 | `articles/` 下 `.md` 文件数（72 编号 + 4 附录 = 76 文件） |
| 正文中文字数 | 剔除代码围栏后的 CJK 汉字数（`U+4E00`–`U+9FFF`） |
| 代码行数 | **带语言标记**代码块内的非空行数（不含围栏本身） |
| 代码块数 | 全部 ```` ``` ```` 围栏个数（其中带语言标记的另计） |
| 示意图 | 含制表符画框线（或 `+--` 框线）的连续行块（连续 ≥3 行计 1 张） |
| 表格 | 正文中以 `|` 开头且以 `|` 结尾的连续表格块 |

要求：

- `README.md` 简介与统计表、`_cover.md`、`articles/68-project-summary.md` 统计数据块与分类统计表必须与实测一致；「约 X 万字」与「约 X,XXX 字」两种写法都会检查（不互相短路）。
- 有自报字数尾注 `*字数：约 N 字（不含代码块）*` 的篇目：恰好 1 处、`（不含代码块）` 标签不重复、数值与实测该篇正文 CJK 偏差不超过 10%。
- **改稿后同步命令**：运行 `python tools/verify_book.py --update-stats` 自动写回 README、`_cover`、68 与自报字数尾注。
- **只读纪律**：默认的 `python tools/verify_book.py`（含 `--strict`）是只读检查，绝不修改仓库文件；不要在 CI 门禁步骤里跑 `--update-stats`。

---

## 9. API 索引、白名单纪律与自检

- **索引构建**（`tools/fetch_godot_api.py`）：
  - 下载的 XML 必须解析完整且根标签为 `<class>`，失败会重试；下载失败数不为 0 或清单不完整时直接拒绝构建索引。
  - 属性 `<member>` 的 getter/setter 也会纳入方法/成员表；只按官方清单原子替换 `tools/godot_api_index.json`（先写临时文件再替换），损坏输入绝不覆盖旧索引。
- **白名单（[tools/api_allowlist.txt](tools/api_allowlist.txt)）**：
  - 每行格式：`规则名|精确token@文件名.md|理由`（例如 `unknown_class|AnimationController@37-animation-system-basics.md|正文明确说明引擎无此类`）。
  - **必须带 `@文件名` 限定**：不允许裸成员名跨类通配，也不允许把 `@file` 省略后对全书放行。
  - **只允许放行已逐行核实的内容性说明**：例如正文明确写「引擎不存在 X」的反例解释、C++ 引擎内部未暴露给脚本层的符号说明等。
  - **代码真实错误一律改书，绝不进白名单**；不要用白名单掩盖编错类名、调错方法或写错版本 API。
  - 新增白名单后运行 `python tools/verify_book.py --rules api` 与 `--selftest`，确认放行范围仅限目标文件与 token。
- **判据自检（`--selftest`）**：
  - 修改 `verify_book.py` 的任何判据（正则、作用域推断、白名单逻辑、统计口径、结构检查）时，必须先在 `run_selftest` 中补「应当报错的正例」和「不得误报的负例」并看到 RED，再实现到 GREEN。
  - 提交前必须通过：
    ```bash
    python tools/verify_book.py --selftest
    python tools/fetch_godot_api.py --selftest
    python tools/verify_book.py --strict
    ```

---

## 10. 本地预览与 PR / CI 流程

### 本地预览

docsify 需要 HTTP 访问（双击 `index.html` 走 `file://` 会空白）：

```bash
python -m http.server 3000
# 然后浏览器打开 http://localhost:3000
```

站点脚本与样式放在仓库 `vendor/` 本地目录中（随仓库一起发布，不依赖外部 CDN 可用性），封面 logo 在 `assets/logo.svg`。

### 分支、提交与合并

- **禁止直接推 `main`**：`main` 开启分支保护，必须经 Pull Request 合并，且必需的状态检查（门禁 CI）全部通过后才允许合并，管理员同样受限；禁止强推（force push）与删除 `main`。
- 从 `main` 切功能分支（如 `fix/...`、`feat/...`），每个逻辑任务一个小步提交，提交信息用简洁中文前缀（如 `fix(物理): ...`、`feat(门禁): ...`、`chore(许可证): ...`）。
- PR 描述写清：改动动机、改了哪些文件/规则、是否新增白名单及理由、本地门禁与自检结果。
- CI 至少执行：
  1. `python tools/verify_book.py --selftest` 与 `python tools/fetch_godot_api.py --selftest`；
  2. `python tools/verify_book.py --strict`（要求 `error 0 条, warning 0 条`，退出码 0）；
  3. Godot 4.7.2 引擎真实编译检查 `python tools/check_gdscript_syntax.py --godot <godot二进制> --strict`。
- CI 全绿后再合并；合并后删除远端功能分支，保持分支列表整洁。

---

## 11. 许可证

向本仓库贡献内容即表示同意按仓库现有许可证授权：

- 教程正文：[CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/)（全文见 `LICENSE`）；
- 代码示例：MIT 许可证（全文见 `LICENSE-MIT`）。

引用第三方资料请给出真实来源链接，不要大段复制受限制第三方文本。
