#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_book.py —— 《深入理解 Godot 引擎》书稿自动门禁

用法:
    python tools/verify_book.py                # 跑全部规则
    python tools/verify_book.py --rules api    # 只跑 API 存在性
    python tools/verify_book.py --selftest     # 跑判据自检（阳性对照）
    python tools/verify_book.py --report out.txt
    python tools/verify_book.py --update-stats   # 显式把实测统计写回门面文件（默认门禁只读）

规则组:
    structure  围栏闭合 / 表格列数 / git 跟踪内部链接 / LF 行尾 / H1 与标题层级 /
               篇首前置元信息 / prev-next 与 _sidebar 顺序一致 / 篇末小节
    syntax     GDScript 解析期错误（脚本级 extends、class_name 数量、同作用域 func 重名、
               成员遮蔽、括号配对、缩进混用、非法换行续行、非 Node 基类用 self 节点 API）
    api        代码块与正文里的 Godot API 是否真实存在（比对基线版本的官方类参考），含 signal_emit 信号实参个数/字面量类型核对
    stats      README / 封面 / 68 / 自报字数尾注的统计读数是否与书稿实测一致
    perf       性能数字是否带测试条件或「示意数据」标注

退出码: 0 = 全通过；1 = 有 error 级问题（或 --strict 下有 warning）；2 = 门禁自身出错或 --rules 参数错误。
"""
from __future__ import annotations

import argparse
import fnmatch
import io
import json
import os
import posixpath
import re
import subprocess
import sys
import urllib.parse
from dataclasses import dataclass, field

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ARTICLES = os.path.join(ROOT, "articles")
INDEX_PATH = os.path.join(ROOT, "tools", "godot_api_index.json")
ALLOW_PATH = os.path.join(ROOT, "tools", "api_allowlist.txt")

FENCE_RE = re.compile(r"^```([A-Za-z0-9_+#.-]*)\s*$", re.M)
INLINE_RE = re.compile(r"`([^`\n]{1,80})`")
LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
CLASS_TOKEN_RE = re.compile(r"^[A-Z][A-Za-z0-9]*$")
UPPER_CONST_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")

# 行尾约定：仓库根目录 .gitattributes 配置 `* text=auto eol=lf`，
# 因此所有平台（Windows 工作区与 Linux CI）统一要求 LF 行尾，不允许任何 CR。


# GDScript 语言层内建函数（不在官方类参考的 @GlobalScope 里）
LANG_BUILTINS = set(
    """
    assert bool dict float int len load preload range str type
    """.split()
)

# GDScript 关键字（不是调用）
GDSCRIPT_KEYWORDS = set(
    """
    if elif else for while match when break continue pass return await
    and or not in is as self super class class_name extends signal enum
    func static const var export onready tool rpc rpc_id annotation
    abstract breakpoint preload
    """.split()
)

# GDScript 注解（`@export_group(...)` 之类，不是方法调用）
GDSCRIPT_ANNOTATIONS = set(
    """
    export export_category export_group export_subgroup export_range export_file
    export_enum export_flags export_flags_2d_navigation export_storage
    export_custom onready tool icon rpc rpc_id static_unload warning_ignore
    abstract noshadows
    """.split()
)

# Unity 侧 API：书稿里用于对比，不是 Godot 类
UNITY_API = {
    "MonoBehaviour", "GameObject", "Transform", "Vector3", "Vector2", "Quaternion",
    "Awake", "Start", "Update", "FixedUpdate", "LateUpdate", "OnDestroy",
    "OnEnable", "OnDisable", "SceneManager", "DontDestroyOnLoad", "Resources",
    "Destroy", "Instantiate", "Set", "Get", "GetComponent", "AddComponent",
    "Find", "FindObjectOfType", "Camera", "Light", "Renderer", "Material",
    "Shader", "Texture2D", "Animator", "Animation", "Coroutine", "WaitForSeconds",
    "Debug", "Time", "Input", "PlayerPrefs", "Application", "Object", "Component",
    "ScriptableObject", "SerializeField", "RequireComponent", "ExecuteInEditMode",
    "LayerMask", "Physics", "Rigidbody", "Collider", "MeshRenderer",
    "MeshFilter", "BoxCollider", "SphereCollider", "Rigidbody2D",
    "BoxCollider2D", "SpriteRenderer", "Sprite", "AudioSource", "AudioClip",
    "Canvas", "CanvasGroup", "Image", "Text", "Button", "Toggle", "Slider",
    "InputField", "ScrollRect", "AnimationClip", "QualitySettings",
    "Screen", "UnityEngine", "System", "Mathf", "Editor", "MenuItem",
    "SerializeReference", "Header", "Tooltip", "Space", "Range", "ContextMenu",
    "RuntimeInitializeOnLoadMethod", "Scene", "BuildPipeline", "PlayerSettings",
    "EditorUtility", "AssetDatabase", "Prefab", "Mesh", "Renderer2D",
}

# 看起来像文件名/路径的词尾
FILE_EXTS = {
    "xml", "gd", "tscn", "scn", "res", "tres", "cs", "cpp", "h", "hpp", "json",
    "yml", "yaml", "ini", "cfg", "conf", "txt", "md", "png", "jpg", "svg", "webp",
    "wav", "ogg", "mp3", "pck", "so", "dll", "gdextension", "import", "godot",
    "shader", "gdshader", "glsl", "hlsl", "bat", "ps1", "zip", "sub",
    "plist", "framework", "dylib", "bundle", "app", "xcconfig", "pbxproj",
    "entitlements", "a", "lib", "exe", "apk", "aab", "ipa", "wasm",
}

BUILTIN_TYPE_NAMES = {
    "Variant", "Nil", "bool", "int", "float", "String", "StringName", "NodePath",
    "Object", "Callable", "Signal", "RID", "Array", "Dictionary", "PackedByteArray",
    "PackedInt32Array", "PackedInt64Array", "PackedFloat32Array",
    "PackedFloat64Array", "PackedStringArray", "PackedVector2Array",
    "PackedVector3Array", "PackedColorArray", "PackedVector4Array",
    "Error", "Dictionary", "PackedStringArray",
}

# 裸属性访问只校验这一组高频属性，避免把局部变量误判成引擎成员
COMMON_PROPERTIES = {
    "position", "global_position", "rotation", "rotation_degrees", "scale",
    "visible", "hidden", "name", "owner", "modulate", "self_modulate",
    "z_index", "texture", "size", "global_rotation", "global_scale",
    "process_mode", "material_override", "mesh", "skeleton", "animation",
    "autoplay", "volume_db", "pitch_scale", "loop", "playing", "energy",
    "shadow_enabled", "light_energy", "light_color", "text", "pressed",
    "disabled", "min_value", "max_value", "step", "albedo", "roughness",
    "metallic", "emission_enabled", "emission", "cull_mask", "cast_shadow",
    "light_size", "omni_range", "spot_range", "spot_angle", "shadow_bias",
    "shadow_normal_bias", "light_bake_mode", "gi_mode", "texture_normal",
    "texture_albedo", "distance_fade_enabled",
}


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #
def strip_comment(line: str) -> str:
    out = []
    in_str = False
    quote = ""
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(line[i + 1])
                i += 2
                continue
            if ch == quote:
                in_str = False
            i += 1
            continue
        if ch in "\"'":
            in_str = True
            quote = ch
            out.append(ch)
        elif ch == "#":
            break
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def strip_strings(line: str) -> str:
    out = []
    in_str = False
    quote = ""
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if in_str:
            if ch == "\\" and i + 1 < n:
                out.append(" ")
                out.append(" ")
                i += 2
                continue
            if ch == quote:
                in_str = False
                out.append(ch)
            else:
                out.append(" ")
            i += 1
            continue
        if ch in "\"'":
            in_str = True
            quote = ch
            out.append(ch)
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def strip_code(code: str) -> str:
    """整块地去掉**注释内容**与**字符串内容**，保留行数与列宽。

    必须单遍扫描：注释与字符串会互相干扰（`#` 在字符串里不是注释，
    而注释里的引号又不该开启字符串状态）。同时支持三引号多行串
    （书稿里常见 `var t := ...` 的代码模板）。
    """
    out = []
    i = 0
    n = len(code)
    state = None  # None | '"' | "'" | '"""' | "'''"
    while i < n:
        ch = code[i]
        if state is None:
            if code.startswith('"""', i) or code.startswith("'''", i):
                state = code[i:i + 3]
                out.append("   ")
                i += 3
                continue
            if ch in "\"'":
                state = ch
                out.append(" ")
                i += 1
                continue
            if ch == "#":
                j = code.find("\n", i)
                if j < 0:
                    j = n
                out.append(" " * (j - i))
                i = j
                continue
            out.append(ch)
            i += 1
            continue
        if len(state) == 3:
            if code.startswith(state, i):
                out.append("   ")
                i += 3
                state = None
                continue
        else:
            if ch == "\\":
                nxt = code[i + 1:i + 2]
                out.append("\n" if nxt == "\n" else " ")
                out.append("\n" if nxt == "\n" else " ")
                i += 2
                continue
            if ch == state:
                out.append(" ")
                i += 1
                state = None
                continue
        out.append("\n" if ch == "\n" else " ")
        i += 1
    return "".join(out)


def strip_code_keep_strings(code: str) -> str:
    """去掉注释（含多行字符串相邻行之间的注释处理），保留字符串字面量内容，支持三引号与转义。"""
    out = []
    i = 0
    n = len(code)
    state = None
    while i < n:
        ch = code[i]
        if state is None:
            if code.startswith('"""', i) or code.startswith("'''", i):
                state = code[i:i + 3]
                out.append(state)
                i += 3
                continue
            if ch in "\"'":
                state = ch
                out.append(ch)
                i += 1
                continue
            if ch == "#":
                j = code.find("\n", i)
                if j < 0:
                    j = n
                out.append(" " * (j - i))
                i = j
                continue
            out.append(ch)
            i += 1
            continue
        if len(state) == 3:
            if code.startswith(state, i):
                out.append(state)
                i += 3
                state = None
                continue
            out.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            out.append(code[i:i + 2])
            i += 2
            continue
        out.append(ch)
        if ch == state:
            state = None
        i += 1
    return "".join(out)


def strip_strings_and_comments(line: str) -> str:
    return strip_strings(strip_comment(line))


def strip_c_family(code: str) -> str:
    """剥 C/C++/C# 的 //、/* */ 注释与普通/verbatim/字符字面量，保留换行与列宽。"""
    out = []
    i, n = 0, len(code)
    while i < n:
        ch = code[i]
        nxt = code[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            out.extend("  ")
            i += 2
            while i < n and code[i] != "\n":
                out.append(" ")
                i += 1
        elif ch == "/" and nxt == "*":
            out.extend("  ")
            i += 2
            while i < n:
                if code[i] == "*" and i + 1 < n and code[i + 1] == "/":
                    out.extend("  ")
                    i += 2
                    break
                out.append("\n" if code[i] == "\n" else " ")
                i += 1
        elif ch in "@$" and nxt in "@$" and i + 2 < n and code[i + 2] == '"':
            out.extend("   ")
            i += 3
            while i < n:
                if code[i] == '"' and i + 1 < n and code[i + 1] == '"':
                    out.extend("  ")
                    i += 2
                    continue
                if code[i] == '"':
                    out.append(" ")
                    i += 1
                    break
                out.append("\n" if code[i] == "\n" else " ")
                i += 1
        elif ch == "@" and nxt == '"':
            out.extend("  ")
            i += 2
            while i < n:
                if code[i] == '"' and i + 1 < n and code[i + 1] == '"':
                    out.extend("  ")
                    i += 2
                    continue
                if code[i] == '"':
                    out.append(" ")
                    i += 1
                    break
                out.append("\n" if code[i] == "\n" else " ")
                i += 1
        elif ch == '"':
            out.append(" ")
            i += 1
            while i < n:
                if code[i] == "\\" and i + 1 < n:
                    out.append(" ")
                    out.append("\n" if code[i + 1] == "\n" else " ")
                    i += 2
                    continue
                if code[i] == '"':
                    out.append(" ")
                    i += 1
                    break
                out.append("\n" if code[i] == "\n" else " ")
                i += 1
        elif ch == "'":
            out.append(" ")
            i += 1
            while i < n:
                if code[i] == "\\" and i + 1 < n:
                    out.append(" ")
                    out.append("\n" if code[i + 1] == "\n" else " ")
                    i += 2
                    continue
                if code[i] == "'":
                    out.append(" ")
                    i += 1
                    break
                out.append("\n" if code[i] == "\n" else " ")
                i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


@dataclass
class Finding:
    rule: str
    severity: str
    file: str
    line: int
    message: str
    token: str = ""

    def key(self) -> str:
        return f"{self.rule}|{self.token}"


@dataclass
class Book:
    finding_list: list = field(default_factory=list)

    def add(self, rule, severity, file, line, message, token=""):
        self.finding_list.append(
            Finding(rule, severity, file, line, message, token)
        )


# --------------------------------------------------------------------------- #
# 索引
# --------------------------------------------------------------------------- #
class ApiIndex:
    def __init__(self, path: str):
        with io.open(path, encoding="utf-8") as f:
            raw = json.load(f)
        self.version = raw.get("version", "?")
        self.classes = raw["classes"]
        self.global_members = set(raw.get("global", {}).get("m", "").split())
        self.global_constants = set(raw.get("global", {}).get("c", "").split())
        self.singletons = raw.get("singletons", {})
        self._cache: dict = {}
        # 语言层内建 ∪ 官方 @GlobalScope 方法
        self.builtins = LANG_BUILTINS | self.global_members

    def has_class(self, name: str) -> bool:
        return name in self.classes or name in self.singletons

    def chain(self, name: str) -> list:
        out = []
        cur = self.singletons.get(name, name)
        guard = 0
        while cur and guard < 32:
            guard += 1
            e = self.classes.get(cur)
            if e is None:
                break
            out.append(cur)
            cur = e.get("inherits") or ""
        return out

    def _members(self, cls: str, key: str) -> set:
        acc = set()
        for c in self.chain(cls):
            e = self.classes.get(c)
            if not e:
                continue
            acc.update(e.get(key, "").split())
        return acc

    def methods(self, cls: str) -> set:
        return self._members(cls, "m")

    def properties(self, cls: str) -> set:
        return self._members(cls, "p")

    def signals(self, cls: str) -> set:
        return self._members(cls, "s")

    def signal_signature(self, cls: str, name: str):
        """返回内置信号按声明顺序的参数类型列表；信号不存在返回 None。"""
        if not cls:
            return None
        for c in self.chain(cls):
            e = self.classes.get(c)
            if not e:
                continue
            sg = e.get("sg") or {}
            if name in sg:
                return list(sg[name])
        return None

    def constants(self, cls: str) -> set:
        acc = set()
        for c in self.chain(cls):
            e = self.classes.get(c)
            if not e:
                continue
            acc.update(e.get("c", "").split())
            for part in e.get("e", "").split(";"):
                if not part:
                    continue
                _, _, vals = part.partition(":")
                acc.update(vals.split())
        return acc

    def enum_names(self, cls: str) -> set:
        acc = set()
        for c in self.chain(cls):
            e = self.classes.get(c)
            if not e:
                continue
            for part in e.get("e", "").split(";"):
                if not part:
                    continue
                name, _, _ = part.partition(":")
                acc.add(name)
        return acc

    def has_member(self, cls: str, name: str) -> bool:
        return (
            name in self.methods(cls)
            or name in self.properties(cls)
            or name in self.signals(cls)
            or name in self.constants(cls)
            or name in self.enum_names(cls)
        )

    def property_types(self, cls: str) -> dict:
        acc = {}
        for c in self.chain(cls):
            e = self.classes.get(c)
            if not e:
                continue
            for pair in e.get("t", "").split():
                if ":" in pair:
                    k, _, v = pair.partition(":")
                    acc[k] = v
        return acc

    def is_object_type(self, typename: str) -> bool:
        if not typename or typename in BUILTIN_TYPE_NAMES:
            return False
        return typename in self.classes


class Allowlist:
    """每行: rule|精确token@文件名.md|理由（# 开头为注释，含 ## 分组注释行）。强制 @文件名 限定，无 @file 条目不生效。"""

    def __init__(self, path: str):
        self.entries: dict = {}
        if not os.path.exists(path):
            return
        with io.open(path, encoding="utf-8") as f:
            for lineno, raw in enumerate(f, 1):
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split("|", 2)
                if len(parts) != 3:
                    raise ValueError(f"白名单第 {lineno} 行格式错误（应为 rule|token@文件名.md|依据理由）：{line[:60]}")
                rule = parts[0].strip()
                tok_part = parts[1].strip()
                reason = parts[2].strip()
                tok, at, fn = tok_part.rpartition("@")
                if not rule or not tok or not at or not fn or not fn.endswith(".md") or " " in tok_part:
                    raise ValueError(f"白名单第 {lineno} 行 rule/token@文件名 不合法（须含精确 token@文件名.md 与非空 rule）：{line[:60]}")
                if not reason:
                    raise ValueError(f"白名单第 {lineno} 行缺少依据理由：{line[:60]}")
                key = f"{rule}|{tok_part}"
                if key in self.entries:
                    raise ValueError(f"白名单第 {lineno} 行重复条目键 {key}")
                self.entries[key] = reason

    def allows(self, rule: str, token: str, filename: str = "") -> bool:
        # 纪律强制在代码层生效：只认精确到当前文件的 rule|token@filename 键；
        # 省略 @file 的全局条目即使存在也不放行，空文件名不匹配任何条目。
        if not filename:
            return False
        return f"{rule}|{token}@{filename}" in self.entries


# --------------------------------------------------------------------------- #
# 读取书稿
# --------------------------------------------------------------------------- #
def read_articles(folder: str):
    out = []
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".md"):
            continue
        path = os.path.join(folder, name)
        with io.open(path, encoding="utf-8", newline="") as f:
            text = f.read()
        out.append((name, text))
    return out


def split_blocks(text: str):
    """返回 (lang, code, start_line) 列表；start_line 为代码块首行的 1-based 行号。"""
    lines = text.split("\n")
    blocks = []
    i = 0
    while i < len(lines):
        line = lines[i].rstrip("\r")
        m = re.match(r"^```([A-Za-z0-9_+#.-]*)\s*$", line)
        if m:
            lang = m.group(1)
            start = i + 1
            j = i + 1
            body = []
            while j < len(lines):
                if re.match(r"^```\s*$", lines[j].rstrip("\r")):
                    break
                body.append(lines[j].rstrip("\r"))
                j += 1
            blocks.append((lang, "\n".join(body), start))
            i = j + 1
        else:
            i += 1
    return blocks


def strip_fenced(text: str) -> str:
    lines = text.split("\n")
    out = []
    inside = False
    for line in lines:
        s = line.rstrip("\r")
        if re.match(r"^```", s):
            inside = not inside
            out.append("")
            continue
        out.append("" if inside else s)
    return "\n".join(out)


# --------------------------------------------------------------------------- #
# 文件作用域
# --------------------------------------------------------------------------- #
@dataclass
class Scope:
    """一个 .md 文件里所有代码块的符号汇总——书稿常把同一个脚本拆成多个围栏，
    跨围栏定义的函数/枚举必须能被识别，否则会误报「该类没有这个方法」。"""
    classes: set = field(default_factory=set)
    enums: set = field(default_factory=set)
    enum_members: set = field(default_factory=set)
    funcs: set = field(default_factory=set)
    signals: set = field(default_factory=set)
    declared: set = field(default_factory=set)
    sig_specs: dict = field(default_factory=dict)


FUNC_RE = re.compile(r"^\s*(?:@\w+\s+)*(?:static\s+)?func\s+([A-Za-z_]\w*)\s*\(", re.M)
FUNC_FULL_RE = re.compile(r"\bfunc\s+([A-Za-z_]\w*)\s*\(([^)]*)\)", re.S)
ENUM_RE = re.compile(r"^\s*enum\s+([A-Za-z_]\w*)\s*\{([^}]*)\}", re.M)
CLASS_RE = re.compile(r"^\s*(?:class_name\s+|class\s+)([A-Za-z_]\w*)", re.M)
VAR_RE = re.compile(r"^\s*(?:@\w+\s+)*var\s+([A-Za-z_]\w*)", re.M)
CONST_RE = re.compile(r"^\s*const\s+([A-Za-z_]\w*)", re.M)
FOR_RE = re.compile(r"^\s*for\s+([A-Za-z_]\w*)\s+in\b", re.M)


def _split_top_level_commas(s: str) -> list:
    parts = []
    start = 0
    d = 0
    for i, ch in enumerate(s):
        if ch in "([{":
            d += 1
        elif ch in ")]}":
            d -= 1
        elif ch == "," and d == 0:
            parts.append(s[start:i])
            start = i + 1
    parts.append(s[start:])
    return parts


def parse_custom_signal_defs(code: str) -> dict:
    """解析 GDScript 自定义信号声明，返回 {信号名: [(参数类型, 是否有默认值), ...]}。"""
    clean = strip_code(code)
    out = {}
    pat = re.compile(r"(?m)^[ \t]*signal[ \t]+([A-Za-z_]\w*)[ \t]*(?:\(([^)\n]*)\))?")
    for m in pat.finditer(clean):
        name = m.group(1)
        inner = (m.group(2) or "").strip()
        params = []
        if inner:
            for seg in _split_top_level_commas(inner):
                seg = seg.strip()
                if not seg:
                    continue
                has_default = "=" in seg
                head = seg.split("=", 1)[0].strip() if has_default else seg
                pm = re.match(r"([A-Za-z_]\w*)\s*(?::\s*([A-Za-z_]\w*(?:\[[^\]]*\])?))?", head)
                if pm:
                    params.append((pm.group(2) or "Variant", has_default))
        out[name] = params
    return out


def _iter_call_arg_spans(clean: str, raw: str, pattern: str):
    """在 clean（注释/字符串已置空格、保留位置）里按括号配对找调用实参，返回 (match, [(raw起,raw止),...]) 非空实参跨度。"""
    for m in re.finditer(pattern, clean):
        p0 = clean.rfind("(", m.start(), m.end())
        if p0 < 0:
            continue
        depth = 0
        close = None
        for i in range(p0, len(clean)):
            ch = clean[i]
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
                if depth == 0:
                    if ch == ")":
                        close = i
                    break
        if close is None:
            continue
        inner_c = clean[p0 + 1:close]
        cuts = [0]
        d = 0
        for j, ch in enumerate(inner_c):
            if ch in "([{":
                d += 1
            elif ch in ")]}":
                d -= 1
            elif ch == "," and d == 0:
                cuts.append(j)
        cuts.append(len(inner_c))
        spans = []
        for a, b in zip(cuts, cuts[1:]):
            sa, sb = p0 + 1 + a, p0 + 1 + b
            if raw[sa:sb].strip():
                spans.append((sa, sb))
        yield m, spans


def build_scope(code_blocks) -> Scope:
    sc = Scope()
    for _, code, _ in code_blocks:
        clean = strip_code(code)
        for m in CLASS_RE.finditer(clean):
            sc.classes.add(m.group(1))
        for m in ENUM_RE.finditer(clean):
            sc.enums.add(m.group(1))
            for member in m.group(2).split(","):
                member = member.split("#")[0].split("=")[0].strip()
                if member and re.match(r"^[A-Za-z_]\w*$", member):
                    sc.enum_members.add(member)
        for m in FUNC_RE.finditer(clean):
            sc.funcs.add(m.group(1))
        for m in re.finditer(r"^[ \t]*signal[ \t]+([A-Za-z_]\w*)", clean, re.M):
            sc.signals.add(m.group(1))
        for m in FUNC_FULL_RE.finditer(clean):
            sc.funcs.add(m.group(1))
            for raw_param in m.group(2).split(","):
                raw_param = raw_param.split("=")[0]
                part = raw_param.split(":")[0].strip()
                if part and re.match(r"^[A-Za-z_]\w*$", part):
                    sc.declared.add(part)
        for rx in (VAR_RE, CONST_RE, FOR_RE):
            for m in rx.finditer(clean):
                sc.declared.add(m.group(1))
        sc.sig_specs.update(parse_custom_signal_defs(code))
    return sc


# --------------------------------------------------------------------------- #
# 规则一：结构
# --------------------------------------------------------------------------- #
def git_tracked_files():
    """返回 git 跟踪文件的仓库相对 POSIX 路径集合；git 不可用时返回 None。"""
    try:
        p = subprocess.run(
            ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, timeout=30
        )
        if p.returncode != 0:
            return None
        out = set()
        for part in p.stdout.split(b"\0"):
            if part:
                out.add(part.decode("utf-8").replace("\\", "/"))
        return out
    except Exception:
        return None


MD_LINK_RE = re.compile(
    r"\[[^\]\n]*\]\(\s*(?:<([^>\n]+)>|([^)\s]+))(?:\s+['\"][^'\"]*['\"])?\s*\)"
)
AUTOLINK_RE = re.compile(
    r"<([A-Za-z0-9_./-]+\.(?:md|markdown|html|png|jpg|jpeg|svg|gif|webp)(?:#[^<>\s]*)?)>",
    re.I,
)


def _resolve_local_target(rel_base: str, target: str):
    """把链接目标解析成仓库相对 POSIX 路径；外部链接或纯锚点返回 None。"""
    target = target.strip()
    if target.startswith(("http://", "https://", "#", "mailto:", "tel:", "data:", "//")):
        return None
    path = urllib.parse.unquote(target.split("#")[0].split("?")[0]).strip()
    if not path:
        return None
    if path.startswith("/"):
        rel_t = posixpath.normpath(path.lstrip("/"))
    else:
        rel_dir = posixpath.dirname(rel_base)
        rel_t = posixpath.normpath(posixpath.join(rel_dir, path)) if rel_dir else posixpath.normpath(path)
    if rel_t.startswith("../"):
        return rel_t
    return rel_t


def _is_gitignored_path(rel_posix: str, root: str = ROOT) -> bool:
    """无 git ls-files 时的保守 .gitignore 匹配：命中忽略文件/目录模式即视为不可链接目标。"""
    gi_path = os.path.join(root, ".gitignore")
    if not os.path.isfile(gi_path):
        return False
    p = rel_posix.strip("/")
    if not p or p == ".":
        return False
    segs = p.split("/")
    ignored = False
    with io.open(gi_path, encoding="utf-8", errors="replace") as f:
        for raw in f:
            s = raw.strip()
            if not s or s.startswith("#"):
                continue
            neg = s.startswith("!")
            if neg:
                s = s[1:].strip()
            if s.startswith("\\"):
                s = s[1:]
            anchored = s.startswith("/")
            s = s.lstrip("/")
            dir_only = s.endswith("/")
            s = s.rstrip("/")
            if not s:
                continue
            matched = False
            if anchored or "/" in s:
                if fnmatch.fnmatch(p, s) or p.startswith(s + "/") or p == s:
                    matched = True
            if not matched:
                for seg in segs:
                    if fnmatch.fnmatch(seg, s):
                        matched = True
                        break
            if matched:
                ignored = not neg
    return ignored


def check_local_links(book: Book, filename: str, text: str, base_dir: str = "", tracked=None, h1_by_file=None):
    """校验内部链接目标是否存在于受控文件集合（默认 git ls-files）中。

    先去掉代码围栏与行内代码，避免 GDScript 数组转换或示例 Markdown 被当成链接。
    `filename` 应为仓库相对路径（或配合 `base_dir`），如 `articles/01-xxx.md`。
    """
    if base_dir:
        rel_base = posixpath.normpath(base_dir.rstrip("/") + "/" + filename)
    else:
        rel_base = filename.replace("\\", "/")
    if tracked is None:
        tracked = git_tracked_files()
    dirs = set()
    if tracked is not None:
        for f in tracked:
            d = posixpath.dirname(f)
            while d:
                dirs.add(d)
                d = posixpath.dirname(d)

    prose = re.sub(r"`[^`\n]*`", "", strip_fenced(text))
    matches = []
    md_spans = []
    for m in MD_LINK_RE.finditer(prose):
        target = m.group(1) if m.group(1) is not None else m.group(2)
        link_text = m.group(0)[1:m.group(0).index("](")]
        matches.append((m.start(), target, link_text))
        md_spans.append((m.start(), m.end()))
    for m in AUTOLINK_RE.finditer(prose):
        if any(s <= m.start() and m.end() <= e for s, e in md_spans):
            continue
        matches.append((m.start(), m.group(1), ""))
    matches.sort(key=lambda x: x[0])

    for pos, target, link_text in matches:
        if not target:
            continue
        rel_t = _resolve_local_target(rel_base, target)
        if rel_t is None:
            continue
        line_no = prose[:pos].count("\n") + 1
        if tracked is not None:
            key = rel_t.rstrip("/")
            ok = rel_t in tracked or key in dirs or rel_t == "."
        else:
            ok = os.path.exists(os.path.join(ROOT, rel_t.replace("/", os.sep))) and not _is_gitignored_path(rel_t)
        if not ok:
            book.add("structure", "error", filename, line_no,
                     f"内部链接目标不存在或未纳入 git 跟踪：{target}")
        if h1_by_file and rel_t in h1_by_file and link_text:
            for bm in re.finditer(r"《([^》]+)》", link_text):
                title = bm.group(1).strip()
                if title and title not in h1_by_file[rel_t]:
                    book.add("structure", "error", filename, line_no,
                             f"链接文字书名号《{title}》与目标篇 H1 不符（目标 H1：{h1_by_file[rel_t]}）")


def parse_sidebar(sidebar_text: str):
    """解析 _sidebar.md，返回 (有序文章文件名列表, [(组标题, [文件名...])...])。"""
    files = []
    groups = []
    for ln in sidebar_text.split("\n"):
        mg = re.match(r"^\s*\*\s+\*\*([^*]+)\*\*\s*$", ln)
        if mg:
            groups.append((mg.group(1).strip(), []))
            continue
        ml = re.search(r"\]\(\s*(?:/)?(articles/[^)\s#]+)", ln)
        if ml:
            fn = ml.group(1).split("/")[-1]
            files.append(fn)
            if groups:
                groups[-1][1].append(fn)
    return files, groups


def _table_pipe_count(s: str) -> int:
    """统计表格行分隔竖线：忽略行内代码 `` `a|b` `` 与反斜杠转义 `\\|` 内的竖线。"""
    s2 = re.sub(r"`[^`]*`", lambda m: " " * len(m.group(0)), s)
    s2 = re.sub(r"\\\|", "  ", s2)
    return s2.count("|")


def check_table_columns(book: Book, name: str, text: str):
    lines = strip_fenced(text).split("\n")
    block = []
    for idx, ln in enumerate(lines, 1):
        s = ln.strip()
        if s.startswith("|") and s.endswith("|") and _table_pipe_count(s) >= 2:
            block.append((idx, _table_pipe_count(s)))
        else:
            if len(block) >= 2:
                counts = {c for _, c in block}
                if len(counts) > 1:
                    bad = [i for i, c in block if c != block[0][1]]
                    book.add("structure", "error", name, bad[0],
                             f"表格列数不一致：期望 {block[0][1] - 1} 列，"
                             f"第 {bad[0]} 行起有 {len(bad)} 行列数不同")
            block = []
    if len(block) >= 2:
        counts = {c for _, c in block}
        if len(counts) > 1:
            bad = [i for i, c in block if c != block[0][1]]
            book.add("structure", "error", name, bad[0],
                     f"表格列数不一致：期望 {block[0][1] - 1} 列，"
                     f"第 {bad[0]} 行起有 {len(bad)} 行列数不同")


def check_article_h1_headings(book: Book, name: str, text: str):
    prose_lines = strip_fenced(text).split("\n")
    h1s = [(i, l) for i, l in enumerate(prose_lines, 1) if re.match(r"^#\s+\S", l)]
    if len(h1s) != 1:
        line0 = h1s[0][0] if h1s else 1
        book.add("structure", "error", name, line0,
                 f"一级标题（H1）应恰好 1 个，实际 {len(h1s)} 个")
    if h1s:
        ln_no, h1 = h1s[0]
        mnum = re.match(r"^(\d+)-", name)
        if mnum:
            mh = re.match(r"^# 第 (\d+) 篇：\S", h1)
            if not mh:
                book.add("structure", "error", name, ln_no,
                         f"编号文章 H1 应为「# 第 N 篇：标题」，实际为：{h1[:40]}")
            elif int(mh.group(1)) != int(mnum.group(1)):
                book.add("structure", "error", name, ln_no,
                         f"H1 篇号 {mh.group(1)} 与文件名编号 {mnum.group(1)} 不一致")
        elif name.startswith("appendix-"):
            if not re.match(r"^# 附录 [A-D](?:[：\s]|$)", h1):
                book.add("structure", "error", name, ln_no,
                         f"附录 H1 应为「# 附录 X：标题」，实际为：{h1[:40]}")

    prev_lvl = 0
    for i, l in enumerate(prose_lines, 1):
        m = re.match(r"^(#{1,6})\s+\S", l)
        if m:
            lvl = len(m.group(1))
            if prev_lvl and lvl > prev_lvl + 1:
                book.add("structure", "error", name, i,
                         f"标题层级跳级：H{prev_lvl} 直接跳到 H{lvl}")
            prev_lvl = lvl


def check_front_matter(book: Book, name: str, text: str):
    if name.startswith("appendix-"):
        return
    head = "\n".join(strip_fenced(text).split("\n")[:40])
    if "本章导读" not in head:
        book.add("structure", "error", name, 1, "篇首 40 行内缺少「本章导读」")
    if "本卷定位" not in head:
        book.add("structure", "error", name, 1, "篇首 40 行内缺少「本卷定位」")
    m_pre = re.search(r"\*\*前置知识\*\*[ \t]*[:：][ \t]*([^\n]*)", head)
    if not m_pre or not m_pre.group(1).strip(" >*\t"):
        book.add("structure", "error", name, 1, "篇首缺少「前置知识」或内容为空")
    m_diff = re.search(r"\*\*难度(?:等级)?\*\*[ \t]*[:：][ \t]*([^\n]*)", head)
    if not m_diff or not m_diff.group(1).strip(" >*\t"):
        book.add("structure", "error", name, 1, "篇首缺少「难度」或内容为空")


def _extract_nav_url(text: str, label: str) -> list:
    urls = []
    pat = re.compile(
        r"\*\*" + re.escape(label) + r"\*\*\s*[:：]\s*\[[^\]]*\]\(\s*(?:<([^>]+)>|([^)\s]+))"
    )
    for m in pat.finditer(text):
        urls.append(m.group(1) if m.group(1) is not None else m.group(2))
    return urls


def check_prev_next(book: Book, name: str, text: str, sidebar_files: list):
    if name not in sidebar_files or not sidebar_files:
        return
    pos = sidebar_files.index(name)
    exp_prev = sidebar_files[pos - 1] if pos > 0 else None
    exp_next = sidebar_files[pos + 1] if pos + 1 < len(sidebar_files) else None

    for label, exp in (("上一篇", exp_prev), ("下一篇", exp_next)):
        raw_cnt = len(re.findall(r"\*\*" + label + r"\*\*", text))
        exp_cnt = 1 if exp else 0
        if raw_cnt != exp_cnt:
            book.add("structure", "error", name, 1,
                     f"「{label}」导航标记应出现 {exp_cnt} 次，实际 {raw_cnt} 次")
        urls = _extract_nav_url(text, label)
        if exp:
            exp_rel = "articles/" + exp
            got_rel = _resolve_local_target("articles/" + name, urls[0]) if len(urls) == 1 else None
            if got_rel != exp_rel:
                book.add("structure", "error", name, 1,
                         f"「{label}」链接目标与 _sidebar 阅读顺序不一致：期望 {exp}，实际 {urls}")


def check_tail_sections(book: Book, name: str, text: str):
    if name.startswith("appendix-"):
        return
    tail = "\n".join(strip_fenced(text).split("\n")[-300:])
    if not re.search(r"^#{2,4}\s+.*延伸阅读", tail, re.M):
        book.add("structure", "error", name, 1, "篇末缺少「延伸阅读」小节标题")
    if "Godot 版本" not in tail:
        book.add("structure", "error", name, 1, "篇末缺少「Godot 版本」尾注")


def check_volume_placement(book: Book, name: str, text: str, sidebar_groups):
    """核对篇首「本卷定位」的卷名与篇数与 _sidebar 分组一致（第 68 篇/全书总结组写「全书总结」）。"""
    if name.startswith("appendix-") or not sidebar_groups:
        return
    head = "\n".join(strip_fenced(text).split("\n")[:40])
    m = re.search(r"\*\*本卷定位\*\*[ \t]*[:：][ \t]*([^\n]*)", head)
    val = m.group(1).strip() if m else ""
    g = next((grp for grp in sidebar_groups if name in grp[1]), None)
    if name.startswith("68-") or (g is not None and g[0].strip() == "全书总结"):
        exp = "全书总结"
    elif g is not None:
        exp = re.sub(r"[:：]\s*", " ", g[0].strip(), count=1) + f"（{len(g[1])} 篇）"
    else:
        return
    if val != exp:
        book.add("structure", "error", name, 1,
                 f"本卷定位与 _sidebar 分组不一致：期望「{exp}」，实际「{val}」")


def check_version_footer_format(book: Book, name: str, text: str):
    """核对非附录篇末唯一的粗体「Godot 版本」尾注格式与本书基线 4.7.2 一致。"""
    if name.startswith("appendix-"):
        return
    tail = "\n".join(strip_fenced(text).split("\n")[-300:])
    pat = re.compile(r"^\*\*Godot 版本\*\*[ \t]*[:：][ \t]*4\.x（基线 4\.7\.2[；;].*）[^\n]*$", re.M)
    if len(pat.findall(tail)) != 1:
        book.add("structure", "error", name, 1,
                 "篇末须有唯一的粗体尾注「**Godot 版本**: 4.x（基线 4.7.2；…）」（可附具体差异说明）")


def check_prereq_refs(book: Book, name: str, text: str, h1_by_num: dict):
    """校验非附录篇目前置知识里的「第 N 篇/章」引用：
       - 首处文章引用必须用「第 N 篇」，不能用「第 N 章」；
         其后指向该文内部小节的「第 X 章 / X.Y 节」允许保留；
       - 篇号必须存在于 1～72；
       - 「第 N 篇《标题》」中的书名号标题须是目标 H1 标题的子串。
    """
    if name.startswith("appendix-") or not h1_by_num:
        return
    head_lines = strip_fenced(text).split("\n")[:40]
    for ln in head_lines:
        if "前置知识" not in ln:
            continue
        refs = list(re.finditer(r"第\s*(\d+)\s*(篇|章)", ln))
        if not refs:
            continue
        if refs[0].group(2) == "章":
            book.add("structure", "error", name, 1,
                     f"前置知识首处文章引用应写「第 N 篇」而非「第 N 章」：{refs[0].group(0)}")
        for m in refs:
            if m.group(2) != "篇":
                continue
            num = int(m.group(1))
            if num not in h1_by_num:
                book.add("structure", "error", name, 1,
                         f"前置知识引用了不存在的篇号「第 {num} 篇」")
                continue
            after = ln[m.end():]
            mt = re.match(r"\s*《([^》]+)》", after)
            if mt:
                title = mt.group(1)
                if title not in h1_by_num[num]:
                    book.add("structure", "error", name, 1,
                             f"前置知识书名号标题《{title}》与第 {num} 篇真实标题"
                             f"「{h1_by_num[num]}」不符")


BASELINE_STALE_RE = re.compile(
    r"(?:本书|本文|全书|版本)?基线(?:是|为|：)\s*(?:Godot\s*)?4\.3\b"
)
LATEST_STALE_RE = re.compile(r"4\.7\.2\s*(?:为|是)\s*(?:当前)?最新稳定版")


def check_baseline_consistency(book: Book, name: str, text: str):
    """拦截过时的 4.3 基线声明与把 4.7.2 误称为当前最新稳定版的表述（正文去围栏后检查）。"""
    prose = strip_fenced(text)
    for m in BASELINE_STALE_RE.finditer(prose):
        book.add("structure", "error", name, prose[:m.start()].count("\n") + 1,
                 f"残留过时的 4.3 基线声明：{m.group(0)}（全书固定基线为 Godot 4.7.2）")
    for m in LATEST_STALE_RE.finditer(prose):
        book.add("structure", "error", name, prose[:m.start()].count("\n") + 1,
                 f"过时最新版表述：{m.group(0)}（截至 2026-12 官方最新稳定版为 Godot 4.8，本书固定基线为 4.7.2）")


ROOT_LINK_FILES = ("README.md", "_cover.md", "_sidebar.md", "CONTRIBUTING.md", "index.html")


def rule_structure(book: Book, articles):
    tracked = git_tracked_files()
    h1_by_file = {}
    for _n, _t in articles:
        for _l in _t.split("\n"):
            if _l.startswith("# "):
                h1_by_file["articles/" + _n] = _l[2:].strip()
                break
    for root_file in ROOT_LINK_FILES:
        path = os.path.join(ROOT, root_file)
        if os.path.exists(path):
            content = io.open(path, encoding="utf-8", newline="").read()
            check_local_links(book, root_file, content, tracked=tracked, h1_by_file=h1_by_file)
            if root_file in ("README.md", "_cover.md"):
                check_baseline_consistency(book, root_file, content)
            cr_count = content.count("\r")
            if cr_count:
                book.add("structure", "error", root_file, 1,
                         f"文件含 {cr_count} 处 CR 行尾字符（项目由 .gitattributes eol=lf 统一要求 LF 行尾）")

    sb_files, sb_groups = parse_sidebar(io.open(os.path.join(ROOT, "_sidebar.md"), encoding="utf-8").read()) \
        if os.path.exists(os.path.join(ROOT, "_sidebar.md")) else ([], [])
    art_names = [n for n, _ in articles]
    h1_by_num = {}
    for _n, _t in articles:
        for _l in _t.split("\n"):
            _m = re.match(r"# 第 (\d+) 篇：(.*)", _l)
            if _m:
                h1_by_num[int(_m.group(1))] = _m.group(2)
                break
    if sb_files and (len(sb_files) != len(set(sb_files)) or set(sb_files) != set(art_names)):
        book.add("structure", "error", "_sidebar.md", 1,
                 "_sidebar.md 收录的文章文件集合与实际 articles/ 文件不一致或有重复")

    for name, text in articles:
        markers = len(re.findall(r"^```", text, re.M))
        if markers % 2:
            book.add("structure", "error", name, 1,
                     f"代码围栏不闭合：` ``` ` 标记 {markers} 个（奇数）")
        else:
            inside = False
            for ln in text.split("\n"):
                if re.match(r"^```", ln.rstrip("\r")):
                    inside = not inside
            if inside:
                book.add("structure", "error", name, 1,
                         "代码围栏不闭合：存在未闭合的 ``` 起始标记")
        check_table_columns(book, name, text)
        check_local_links(book, "articles/" + name, text, tracked=tracked, h1_by_file=h1_by_file)
        if text.count("\r"):
            book.add("structure", "error", name, 1,
                     f"文件含 {text.count(chr(13))} 处 CR 行尾字符（统一要求 LF 行尾）")
        check_article_h1_headings(book, name, text)
        check_front_matter(book, name, text)
        check_volume_placement(book, name, text, sb_groups)
        check_prereq_refs(book, name, text, h1_by_num)
        check_baseline_consistency(book, name, text)
        check_prev_next(book, name, text, sb_files)
        check_tail_sections(book, name, text)
        check_version_footer_format(book, name, text)


# --------------------------------------------------------------------------- #
# 规则二：API 存在性
# --------------------------------------------------------------------------- #
class ApiChecker:
    def __init__(self, index: ApiIndex, allow: Allowlist, book: Book):
        self.ix = index
        self.allow = allow
        self.book = book
        self.user_classes: set = set()
        self.custom_classes: dict = {}
        self.cpp_custom_names: set = set()
        self._cs_method_cache: dict = {}

    # -- 全书预扫描（只收真实代码里的 class_name 与自定义类成员表） ----------- #
    def prepass(self, articles):
        self.custom_classes = {}
        extra_custom_names = set()
        cpp_custom_names = set()
        for _, text in articles:
            for lang, code, _ in split_blocks(text):
                if lang == "gdscript":
                    clean = strip_code(code)
                    m_cn = re.search(r"^class_name\s+([A-Za-z_]\w*)", clean, re.M)
                    if not m_cn:
                        continue
                    cname = m_cn.group(1)
                    extra_custom_names.add(cname)
                    m_ex = re.search(r"^extends\s+([A-Za-z_]\w*)", clean, re.M)
                    base = m_ex.group(1) if m_ex else "RefCounted"
                    members = set()
                    for raw in clean.split("\n"):
                        if not raw.strip() or raw[0] in " \t":
                            continue
                        st = raw.strip()
                        while st.startswith("@"):
                            s2 = re.sub(r"^@\w+(?:\([^)]*\))?\s*", "", st, count=1)
                            if s2 == st:
                                break
                            st = s2
                        for pat in (
                            r"^(?:static\s+)?func\s+([A-Za-z_]\w*)",
                            r"^(?:var|const)\s+([A-Za-z_]\w*)",
                            r"^signal\s+([A-Za-z_]\w*)",
                            r"^class\s+([A-Za-z_]\w*)",
                            r"^enum\s+([A-Za-z_]\w*)",
                        ):
                            mm = re.match(pat, st)
                            if mm:
                                members.add(mm.group(1))
                    for em in ENUM_RE.finditer(clean):
                        for part in em.group(2).split(","):
                            part = part.split("=")[0].split("#")[0].strip()
                            if re.match(r"^[A-Za-z_]\w*$", part):
                                members.add(part)
                    sigs_map = parse_custom_signal_defs(code)
                    if cname in self.custom_classes:
                        self.custom_classes[cname]["members"].update(members)
                        self.custom_classes[cname].setdefault("signals", {}).update(sigs_map)
                        if m_ex:
                            self.custom_classes[cname]["base"] = base
                    else:
                        self.custom_classes[cname] = {"base": base, "members": members, "signals": sigs_map}
                elif lang == "cpp":
                    clean_cpp = strip_c_family(code)
                    for m in re.finditer(r"\bGDCLASS\(\s*([A-Za-z_]\w*)", clean_cpp):
                        cpp_custom_names.add(m.group(1))
                    for m in re.finditer(r"\bclass\s+([A-Z][A-Za-z0-9_]*)\s*(?::[^\{;]+)?\{", clean_cpp):
                        cpp_custom_names.add(m.group(1))
                    for m in re.finditer(r"\bstruct\s+([A-Z][A-Za-z0-9_]*)\s*\{", clean_cpp):
                        cpp_custom_names.add(m.group(1))
        self.cpp_custom_names = cpp_custom_names
        self.user_classes = set(self.custom_classes.keys()) | extra_custom_names | cpp_custom_names

    def report(self, rule, name, line, message, token):
        if self.allow.allows(rule, token, name):
            return
        self.book.add(rule, "error", name, line, message, token)

    # -- 自定义类成员查询 ---------------------------------------------------- #
    def has_custom_member(self, cls: str, attr: str, extra_allowed=None, _depth: int = 0) -> bool:
        if _depth > 20:
            return False
        extra = extra_allowed or set()
        info = self.custom_classes.get(cls)
        if info is None:
            return self.ix.has_member(cls, attr)
        if attr in info["members"] or attr in extra:
            return True
        base = info.get("base") or "RefCounted"
        if base in self.custom_classes:
            return self.has_custom_member(base, attr, extra, _depth + 1)
        return self.ix.has_member(base, attr)

    def has_member_any(self, cls: str, attr: str, extra_allowed=None) -> bool:
        if cls in self.custom_classes:
            return self.has_custom_member(cls, attr, extra_allowed)
        if self.ix.has_class(cls):
            return self.ix.has_member(cls, attr)
        return True  # 未在书内定义的非引擎类型：不做无依据成员判定

    def _put_type_dict(self, out: dict, var: str, cls: str, local_classes: set):
        if cls in local_classes or cls in BUILTIN_TYPE_NAMES:
            return
        if cls in self.custom_classes:
            out[var] = cls
            return
        if self.ix.has_class(cls) and "Object" in self.ix.chain(cls):
            out[var] = cls

    # -- 变量类型作用域跟踪 -------------------------------------------------- #
    @staticmethod
    def compute_inner_class_flags(raw_lines) -> list:
        flags = []
        inner_stack = []
        for raw in raw_lines:
            clean = strip_strings_and_comments(raw)
            s = clean.strip()
            ind = len(raw) - len(raw.lstrip(" \t"))
            if s:
                while inner_stack and ind <= inner_stack[-1]:
                    inner_stack.pop()
            flags.append(bool(inner_stack))
            if s and re.match(r"^class\s+[A-Za-z_]\w*\b", s):
                inner_stack.append(ind)
        return flags

    def infer_var_types_by_line(self, code, local_classes):
        raw_lines = code.split("\n")
        clean_lines = strip_code(code).split("\n")
        snapshots = []
        stack = [(-1, {})]

        def merged_now():
            merged = {}
            for _, d in stack:
                merged.update(d)
            return merged

        for raw, clean in zip(raw_lines, clean_lines):
            s = clean.strip()
            ind = len(raw) - len(raw.lstrip(" \t"))
            if not s:
                snapshots.append(merged_now())
                continue
            while len(stack) > 1 and ind <= stack[-1][0]:
                stack.pop()
            snapshots.append(merged_now())

            decl_s = s
            while decl_s.startswith("@"):
                nxt = re.sub(r"^@\w+(?:\([^)]*\))?\s*", "", decl_s, count=1)
                if nxt == decl_s:
                    break
                decl_s = nxt
            m_decl = re.match(r"^(?:var|const)\s+([A-Za-z_]\w*)\s*(.*)$", decl_s)
            if m_decl:
                vname, rest = m_decl.group(1), m_decl.group(2)
                tp = None
                tm = re.match(r":(?!=)\s*([A-Za-z_]\w*)", rest)
                if tm:
                    tp = tm.group(1)
                if not tp:
                    nm = re.search(r"\b([A-Z][A-Za-z0-9]*)\s*\.\s*new\s*\(", rest)
                    if nm:
                        tp = nm.group(1)
                if not tp:
                    am = re.search(r"\bas\s+([A-Z][A-Za-z0-9]*)\b", rest)
                    if am:
                        tp = am.group(1)
                if tp:
                    self._put_type_dict(stack[-1][1], vname, tp, local_classes)

            is_opener = bool(re.match(
                r"^(?:if|elif|else|for|while|match|func|static\s+func|class)\b.*:\s*$", s))
            if is_opener:
                scope_dict = {}
                if re.match(r"^(?:static\s+)?func\b", s):
                    fm = re.search(r"\bfunc\s+[A-Za-z_]\w*\s*\(([^)]*)\)", s)
                    if fm:
                        for part in fm.group(1).split(","):
                            pm = re.match(r"\s*([A-Za-z_]\w*)\s*:\s*([A-Za-z_]\w*)", part)
                            if pm:
                                self._put_type_dict(scope_dict, pm.group(1), pm.group(2), local_classes)
                stack.append((ind, scope_dict))
        return snapshots

    def infer_var_types(self, code, local_classes):
        snaps = self.infer_var_types_by_line(code, local_classes)
        return snaps[-1] if snaps else {}

    def _lookup_signal_on_class(self, cls, sig_name):
        if not cls:
            return None
        cur = cls
        g = 0
        while cur and cur in self.custom_classes and g < 32:
            g += 1
            ce = self.custom_classes[cur]
            if sig_name in (ce.get("signals") or {}):
                return list(ce["signals"][sig_name])
            cur = ce.get("base") or "RefCounted"
        btypes = self.ix.signal_signature(cur, sig_name) if cur else None
        if btypes is not None:
            return [(tp, False) for tp in btypes]
        return None

    def _check_sig_args(self, name, line_no, label, spec, raw, spans):
        min_args = sum(1 for _, hd in spec if not hd)
        max_args = len(spec)
        n = len(spans)
        if n < min_args or n > max_args:
            exp_desc = f"{min_args}" if min_args == max_args else f"{min_args}～{max_args}"
            self.report("signal_emit", name, line_no,
                        f"信号 `{label}` 发射实参个数错误：传了 {n} 个，声明要求 {exp_desc} 个",
                        f"signal:{label}")
            return
        for i, (sa, sb) in enumerate(spans):
            if i >= len(spec):
                break
            exp_t = spec[i][0]
            raw_arg = raw[sa:sb].strip()
            vk = self.literal_kind(raw_arg)
            if vk and self.type_conflict(exp_t, vk):
                self.report("signal_emit", name, line_no,
                            f"信号 `{label}` 第 {i + 1} 个实参类型冲突：字面量为 {vk}，参数声明类型为 {exp_t}",
                            f"signal:{label}:{i}")

    def check_signal_emits(self, name, code, start_line, scope: Scope, extends, line_types):
        """对已能确定信号签名的 .emit(...) 与 emit_signal(...) 调用静态核对实参个数与简单字面量类型。"""
        clean = strip_code(code)
        raw = code
        for m, spans in _iter_call_arg_spans(clean, raw, r"(?<![\w.])(?:self\s*\.\s*)?emit_signal\s*\("):
            if not spans:
                continue
            line_no = start_line + 1 + clean[:m.start()].count("\n")
            raw0 = raw[spans[0][0]:spans[0][1]].strip()
            sm = re.match(r'&?"([^"]+)"$', raw0)
            if not sm:
                continue
            sname = sm.group(1)
            spec = None
            if sname in scope.sig_specs:
                spec = list(scope.sig_specs[sname])
            else:
                spec = self._lookup_signal_on_class(extends, sname)
            if spec is not None:
                self._check_sig_args(name, line_no, sname, spec, raw, spans[1:])

        for m, spans in _iter_call_arg_spans(
                clean, raw, r"(?<![\w.])((?:([A-Za-z_]\w*)\s*\.\s*)?([A-Za-z_]\w*))\s*\.\s*emit\s*\("):
            obj = m.group(2)
            sig_name = m.group(3)
            line_no = start_line + 1 + clean[:m.start()].count("\n")
            spec = None
            if obj is None or obj == "self":
                if sig_name in scope.sig_specs:
                    spec = list(scope.sig_specs[sig_name])
                else:
                    spec = self._lookup_signal_on_class(extends, sig_name)
            else:
                lo = clean.count("\n", 0, m.start())
                if lo < len(line_types):
                    tp = line_types[lo].get(obj)
                    if tp and tp != "Signal":
                        spec = self._lookup_signal_on_class(tp, sig_name)
            if spec is not None:
                label = f"{obj}.{sig_name}" if obj and obj != "self" else sig_name
                self._check_sig_args(name, line_no, label, spec, raw, spans)

    # -- GDScript ------------------------------------------------------------ #
    def check_gdscript(self, name, code, start_line, scope: Scope):
        local_classes = set(scope.classes)
        local_funcs = set(scope.funcs)
        local_enums = set(scope.enums)
        declared = set(scope.declared)
        clean_token_lines = strip_code(code).split("\n")
        extends = None
        for clean_l in clean_token_lines:
            m = re.match(r"^extends\s+([A-Za-z_]\w*)", clean_l)
            if m:
                extends = m.group(1)
                break

        raw_lines = code.split("\n")
        clean_block = strip_code(code)
        own_members = set()
        for l in clean_block.split("\n"):
            if not l.strip() or l[0] in " \t":
                continue
            ls = l.strip()
            while ls.startswith("@"):
                nxt = re.sub(r"^@\w+(?:\([^)]*\))?\s*", "", ls, count=1)
                if nxt == ls:
                    break
                ls = nxt
            om = re.match(r"^(?:var|const|signal|func|enum)\s+(?:static\s+)?([A-Za-z_]\w*)", ls)
            if om:
                own_members.add(om.group(1))
        own_members |= local_funcs | scope.signals
        line_types = self.infer_var_types_by_line(code, local_classes)
        self.check_signal_emits(name, code, start_line, scope, extends, line_types)
        inner_flags = self.compute_inner_class_flags(clean_token_lines)
        self.check_assignment_types(name, code, start_line, line_types,
                                    extends, local_classes)
        custom_extra = local_funcs | scope.signals | declared
        builtin_type_names = BUILTIN_TYPE_NAMES | {
            "String", "Array", "Dictionary", "Variant", "NodePath", "StringName",
        }

        def check_type_name(tn, line_no):
            if (tn in builtin_type_names or tn in local_classes or tn in local_enums
                    or tn in self.user_classes or tn in ("void", "bool", "int", "float")):
                return
            if not self.ix.has_class(tn):
                self.report("unknown_class", name, line_no,
                            f"类型标注 `{tn}`：{self.ix.version} 官方类参考与书内自定义类中都不存在",
                            f"type:{tn}")

        for offset in range(len(clean_token_lines)):
            line_no = start_line + 1 + offset
            line = clean_token_lines[offset]
            if not line.strip():
                continue
            in_inner = inner_flags[offset]

            # extends（包含内层类 extends 的类存在性检查）
            m = re.search(r"\bextends\s+([A-Za-z_]\w*)", line)
            if m:
                cls = m.group(1)
                if (cls not in local_classes and cls not in self.user_classes
                        and not self.ix.has_class(cls)):
                    self.report("unknown_class", name, line_no,
                                f"`extends {cls}`：{self.ix.version} 官方类参考中没有这个类",
                                f"extends:{cls}")

            # class_name 撞引擎类
            m = re.search(r"\bclass_name\s+([A-Za-z_]\w*)", line)
            if m and self.ix.has_class(m.group(1)):
                self.report("shadowed_class", name, line_no,
                            f"`class_name {m.group(1)}` 与引擎类同名，会遮蔽引擎 API",
                            m.group(1))

            # .empty() 在 Godot 4 已全面改名 is_empty()（0 个类有 empty 方法）
            if re.search(r"\.empty\s*\(", line):
                self.report("unknown_member", name, line_no,
                            "`.empty()` 在 Godot 4 已移除，数组/字典/字符串请用 `is_empty()`",
                            "Variant.empty")

            # 类型标注类存在性
            for tn in re.findall(r"\bvar\s+[A-Za-z_]\w*\s*:(?!=)\s*([A-Z][A-Za-z0-9]*)", line):
                check_type_name(tn, line_no)
            for tn in re.findall(r"\bArray\s*\[\s*([A-Z][A-Za-z0-9]*)\s*\]", line):
                check_type_name(tn, line_no)
            for k_tn, v_tn in re.findall(
                    r"\bDictionary\s*\[\s*([A-Z][A-Za-z0-9]*)\s*,\s*([A-Z][A-Za-z0-9]*)\s*\]", line):
                check_type_name(k_tn, line_no)
                check_type_name(v_tn, line_no)
            for fm in re.finditer(r"\bfunc\s+[A-Za-z_]\w*\s*\(", line):
                p0 = fm.end()
                depth, j = 1, p0
                while j < len(line) and depth > 0:
                    if line[j] == "(":
                        depth += 1
                    elif line[j] == ")":
                        depth -= 1
                    j += 1
                params_str = line[p0:j - 1] if depth == 0 else line[p0:]
                for tm in re.finditer(r":\s*(?!=)\s*([A-Z][A-Za-z0-9]*)", params_str):
                    check_type_name(tm.group(1), line_no)
                if depth == 0:
                    rm = re.match(r"\s*->\s*([A-Z][A-Za-z0-9]*)", line[j:])
                    if rm:
                        check_type_name(rm.group(1), line_no)

            # 静态调用 / 常量 / 枚举：PascalCase 接收者
            for m in re.finditer(
                    r"(?<![$@\"'/.\w])([A-Z][A-Za-z0-9]*)\s*\.\s*([A-Za-z_][A-Za-z0-9_]*)",
                    line):
                recv, attr = m.group(1), m.group(2)
                if attr == "empty":
                    continue
                if recv in local_classes or recv in local_enums:
                    continue
                if recv in BUILTIN_TYPE_NAMES:
                    continue
                if recv in self.custom_classes:
                    if attr == "new":
                        continue
                    if not self.has_custom_member(recv, attr, local_funcs | scope.signals):
                        self.report("unknown_member", name, line_no,
                                    f"书内自定义类 `{recv}.{attr}` 不存在对应成员",
                                    f"{recv}.{attr}")
                    continue
                if recv in self.user_classes:
                    continue
                if not self.ix.has_class(recv):
                    self.report("unknown_class", name, line_no,
                                f"`{recv}`：{self.ix.version} 官方类参考里没有这个类", recv)
                    continue
                if attr == "new":
                    continue
                if not self.ix.has_member(recv, attr):
                    kind = "常量/枚举" if UPPER_CONST_RE.match(attr) else "成员"
                    self.report("unknown_member", name, line_no,
                                f"`{recv}.{attr}`：{recv} 上没有这个{kind}",
                                f"{recv}.{attr}")

            # 实例成员：已知类型的变量（self 走 extends 类）
            var_types = line_types[offset]
            for m in re.finditer(
                    r"(?<![$@\"'/.\w])([a-z_][a-z0-9_]*)\s*\.\s*([A-Za-z_][A-Za-z0-9_]*)",
                    line):
                var, attr = m.group(1), m.group(2)
                if attr == "empty":
                    continue
                if var == "self":
                    if in_inner:
                        continue
                    if attr in own_members:
                        continue
                    cls = extends
                else:
                    cls = var_types.get(var)
                if not cls or cls in local_classes:
                    continue
                if cls in self.custom_classes:
                    ok = self.has_custom_member(cls, attr, custom_extra)
                else:
                    ok = self.ix.has_member(cls, attr)
                if not ok:
                    self.report("unknown_member", name, line_no,
                                f"`{var}.{attr}`：{cls} 上没有这个成员",
                                f"{cls}.{attr}")

            # 裸方法调用（self 方法；跳过内层类体内，避免拿外层 extends 误判内层类方法）
            if not in_inner and line.lstrip().startswith("signal ") is False:
                for m in re.finditer(r"(?<![.\w])([a-z_][a-z0-9_]*)\s*\(", line):
                    fn = m.group(1)
                    if fn in local_funcs or fn in scope.signals or fn in self.ix.builtins:
                        continue
                    if fn in GDSCRIPT_KEYWORDS or fn in declared:
                        continue
                    if fn in GDSCRIPT_ANNOTATIONS:
                        continue
                    if not extends or extends in local_classes:
                        continue
                    if extends in self.custom_classes:
                        ok = self.has_custom_member(extends, fn, custom_extra)
                    elif self.ix.has_class(extends):
                        ok = fn in self.ix.methods(extends)
                    else:
                        ok = True
                    if not ok:
                        self.report("unknown_member", name, line_no,
                                    f"`{fn}()`：{extends} 上没有这个方法",
                                    f"{extends}.{fn}")

            # 裸属性访问：只校验高频属性（内层类体内跳过外层 extends 判定）
            if not in_inner:
                for m in re.finditer(r"(?<![.\w\"'])([a-z_][a-z0-9_]*)(?!\s*\()", line):
                    prop = m.group(1)
                    if prop not in COMMON_PROPERTIES:
                        continue
                    if prop in own_members or prop in declared:
                        continue
                    if not extends or extends in local_classes:
                        continue
                    if not self.has_member_any(extends, prop):
                        self.report("unknown_member", name, line_no,
                                    f"`{prop}`：{extends} 上没有这个属性",
                                    f"{extends}.{prop}")

    # -- 赋值类型规则 ------------------------------------------------------- #
    def literal_kind(self, value: str):
        v = value.strip()
        if not v or v == "null":
            return None
        if v[0] in "\"'":
            return "String"
        if v[0] == "[":
            return "Array"
        if v[0] == "{":
            return "Dictionary"
        if v in ("true", "false"):
            return "bool"
        if re.match(r"^-?\d+$", v):
            return "int"
        if re.match(r"^-?\d*\.\d+$", v):
            return "float"
        return None

    def type_conflict(self, declared: str, vkind: str) -> bool:
        if declared in ("Variant", "StringName", "NodePath"):
            return False
        if declared == "String":
            return vkind != "String"
        if declared in ("int", "float"):
            return vkind in ("String", "Array", "Dictionary")
        if declared == "bool":
            return vkind in ("String", "Array", "Dictionary")
        if declared.startswith("Packed"):
            return vkind == "Array"
        if declared in ("Array", "Dictionary"):
            return vkind != declared
        if self.ix.is_object_type(declared):
            return vkind in ("String", "Array", "Dictionary", "bool", "int", "float")
        return False

    def check_assignment_types(self, name, code, start_line, line_types,
                               extends, local_classes):
        keep_lines = strip_code_keep_strings(code).split("\n")
        for offset, _raw in enumerate(keep_lines):
            line_no = start_line + 1 + offset
            line = keep_lines[offset]
            if not line.strip():
                continue
            var_types = line_types[offset] if isinstance(line_types, list) and offset < len(line_types) else {}
            m = re.match(
                r"^\s*([A-Za-z_]\w*)\s*\.\s*([A-Za-z_]\w*)\s*=\s*([^=].*?)\s*$", line)
            if m:
                var, prop, value = m.group(1), m.group(2), m.group(3)
                cls = extends if var == "self" else var_types.get(var)
                if cls and cls not in local_classes and self.ix.has_class(cls):
                    t = self.ix.property_types(cls).get(prop)
                    vkind = self.literal_kind(value)
                    if t and vkind and self.type_conflict(t, vkind):
                        self.report("type_mismatch", name, line_no,
                                    f"`{var}.{prop}` 的声明类型是 {t}，"
                                    f"不能直接赋 {vkind} 字面量",
                                    f"{cls}.{prop}")
            m = re.match(
                r"^\s*var\s+([A-Za-z_]\w*)\s*:\s*([A-Z][A-Za-z0-9]*)\s*=\s*([^=].*?)\s*$",
                line)
            if m:
                declared_type, value = m.group(2), m.group(3)
                if declared_type in local_classes:
                    continue
                vkind = self.literal_kind(value)
                if vkind and self.type_conflict(declared_type, vkind):
                    self.report("type_mismatch", name, line_no,
                                f"变量声明类型是 {declared_type}，不能直接赋 {vkind} 字面量",
                                f"var:{declared_type}")

    @staticmethod
    def _to_pascal(snake: str) -> str:
        return "".join(part[:1].upper() + part[1:] for part in snake.split("_") if part)

    def _cs_methods(self, cls: str) -> set:
        if cls not in self._cs_method_cache:
            base = self.ix.methods(cls)
            pascal = {self._to_pascal(m) for m in base}
            self._cs_method_cache[cls] = pascal | set(base) | {
                "GetType", "ToString", "Equals", "GetHashCode", "Dispose",
                "Invoke", "InvokeAsync", "BeginInvoke", "EndInvoke",
            }
        return self._cs_method_cache[cls]

    def check_csharp(self, name, code, start_line, scope: Scope):
        cs_types = {}
        keywords = {"Return", "New", "Class", "Public", "Private", "Static", "Using", "Namespace"}
        clean_cs = strip_c_family(code)
        for line in clean_cs.split("\n"):
            for m in re.finditer(r"\bvar\s+([A-Za-z_]\w*)\s*=\s*new\s+([A-Z][A-Za-z0-9]*)\s*\(", line):
                if self.ix.has_class(m.group(2)):
                    cs_types[m.group(1)] = m.group(2)
            for m in re.finditer(r"\b([A-Z][A-Za-z0-9]*)\s+([a-z_]\w*)\s*(?=[=,;)])", line):
                tp, vn = m.group(1), m.group(2)
                if tp not in keywords and self.ix.has_class(tp):
                    cs_types[vn] = tp

        for offset, line in enumerate(clean_cs.split("\n")):
            line_no = start_line + 1 + offset
            for m in re.finditer(r"\bGodot\.([A-Z][A-Za-z0-9]*)", line):
                cls = m.group(1)
                if not self.ix.has_class(cls):
                    self.report("unknown_class", name, line_no,
                                f"`Godot.{cls}`：{self.ix.version} 官方类参考里没有这个类", cls)
            for m in re.finditer(r"class\s+\w+\s*:\s*([A-Z][A-Za-z0-9]*)", line):
                base = m.group(1)
                if base in ("Exception", "Object", "Reference", "RefCounted"):
                    continue
                if (base in UNITY_API and not self.ix.has_class(base)) or base in scope.classes:
                    continue
                if not self.ix.has_class(base):
                    self.report("unknown_class", name, line_no,
                                f"C# 基类 `{base}` 不存在于 {self.ix.version} 类参考", base)
            for m in re.finditer(r"(?<![.\w])([a-z_]\w*)\.([A-Z][A-Za-z0-9_]*)\s*\(", line):
                vn, method_name = m.group(1), m.group(2)
                cls = cs_types.get(vn)
                if not cls or not self.ix.has_class(cls):
                    continue
                if method_name not in self._cs_methods(cls):
                    self.report("unknown_member", name, line_no,
                                f"C# `{vn}.{method_name}()`：{cls} 在 {self.ix.version} 类参考中没有对应方法",
                                f"{cls}.{method_name}")

    # -- C++ ---------------------------------------------------------------- #
    def check_cpp(self, name, code, start_line, scope: Scope):
        clean_cpp = strip_c_family(code)
        local_names = set()
        for m in re.finditer(r"\bGDCLASS\(\s*([A-Za-z_]\w*)", clean_cpp):
            local_names.add(m.group(1))
        for m in re.finditer(r"\bclass\s+([A-Z][A-Za-z0-9_]*)\s*(?::[^\{;]+)?\{", clean_cpp):
            local_names.add(m.group(1))
        for m in re.finditer(r"\bstruct\s+([A-Z][A-Za-z0-9_]*)\s*\{", clean_cpp):
            local_names.add(m.group(1))
        allowed_custom = local_names | self.user_classes
        for offset, _raw in enumerate(clean_cpp.split("\n")):
            line_no = start_line + 1 + offset
            line = clean_cpp.split("\n")[offset]
            for m in re.finditer(r"\bgodot::([A-Z][A-Za-z0-9]*)", line):
                cls = m.group(1)
                if cls not in allowed_custom and not self.ix.has_class(cls):
                    self.report("unknown_class", name, line_no,
                                f"`godot::{cls}`：{self.ix.version} 官方类参考里没有这个类", cls)
            for m in re.finditer(r"\bmemnew\(\s*([A-Z][A-Za-z0-9]*)", line):
                cls = m.group(1)
                if cls not in allowed_custom and not self.ix.has_class(cls):
                    self.report("unknown_class", name, line_no,
                                f"`memnew({cls})`：{self.ix.version} 官方类参考里没有这个类", cls)


    # -- GDShader / glsl ---------------------------------------------------- #
    def check_shader(self, name, code, start_line):
        no_block = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), code, flags=re.S)
        clean_lines = []
        for l in no_block.split("\n"):
            pos = l.find("//")
            if pos >= 0:
                l = l[:pos]
            clean_lines.append(l)
        clean_all = "\n".join(clean_lines)
        stype_m = re.search(r"\bshader_type\s+(\w+)\s*;", clean_all)
        if not stype_m:
            return  # 原生 Vulkan GLSL（无 shader_type）不按 GDShader 规则判定
        stype = stype_m.group(1)
        decl_types = r"(?:float|double|int|uint|bool|vec[234]|ivec[234]|uvec[234]|dvec[234]|mat[234](?:x[234])?|sampler\w+)"

        depth = 0
        for offset, l in enumerate(clean_lines):
            line_no = start_line + 1 + offset
            s = l.strip()
            depth_before = depth
            depth += l.count("{") - l.count("}")
            if depth_before != 0 or not s:
                continue
            if s.startswith(("shader_type", "render_mode", "uniform", "varying", "const",
                             "group_uniforms", "global", "#", "struct", "}")):
                if re.match(r"^uniform\s+sampler\w+\s+texture\b", s):
                    self.report("shader", name, line_no,
                                "`uniform sampler... texture` 与内置函数 `texture()` 同名冲突",
                                "shader:uniform_texture")
                continue
            if re.match(r"^" + decl_types + r"\s+[A-Za-z_]\w*\s*(?:=|;|\[)", s):
                self.report("shader", name, line_no,
                            f"GDShader 全局作用域不允许声明非 uniform/varying/const 裸变量：{s[:40]}",
                            "shader:global_var")

        user_declared_color = bool(re.search(r"\b(?:uniform|varying|const|vec4)\s+COLOR\b", clean_all))
        user_declared_albedo = bool(re.search(r"\b(?:uniform|varying|const|vec3)\s+ALBEDO\b", clean_all))
        for offset, l in enumerate(clean_lines):
            line_no = start_line + 1 + offset
            if stype == "spatial" and not user_declared_color and re.search(r"(?<![.\w])COLOR(?:\.\w+)?\s*=", l):
                self.report("shader", name, line_no,
                            "spatial 着色器不能用 `COLOR` 作为片元输出（canvas_item 内置量）；spatial 用 `ALBEDO`",
                            "shader:COLOR_in_spatial")
            if stype == "canvas_item" and not user_declared_albedo and re.search(r"(?<![.\w])ALBEDO(?:\.\w+)?\s*=", l):
                self.report("shader", name, line_no,
                            "canvas_item 着色器不能用 `ALBEDO` 输出（spatial 内置量）；canvas_item 用 `COLOR`",
                            "shader:ALBEDO_in_canvas_item")

    # -- 正文里的行内代码 ---------------------------------------------------- #
    def check_prose(self, name, text, scope: Scope):
        prose = strip_fenced(text)
        for m in INLINE_RE.finditer(prose):
            token = m.group(1).strip()
            if not token or " " in token:
                continue
            base = token.split("(")[0].strip()
            if not base:
                continue
            parts = base.split(".")
            head = parts[0]
            if not CLASS_TOKEN_RE.match(head) or head.isupper():
                continue
            if head in self.user_classes or head in scope.classes or head in scope.enums or head == "Godot":
                continue
            if head in BUILTIN_TYPE_NAMES:
                continue
            if len(parts) == 1:
                if head in UNITY_API or not re.search(r"[a-z][A-Z]", head):
                    continue
            elif len(parts) > 1:
                attr0 = parts[1]
                # 与 Unity 重名的类（Input/Vector3/Material 等）：仅对 snake_case 风格属性做 Godot 检查
                if head in UNITY_API and ("_" not in attr0 or re.search(r"[A-Z]", attr0)):
                    continue
                if head in UNITY_API and "_" not in attr0:
                    continue
            if len(parts) > 1 and parts[-1].lower() in FILE_EXTS:
                continue
            if len(parts) == 1 and head.lower() in FILE_EXTS:
                continue
            line_no = prose[: m.start()].count("\n") + 1
            if len(parts) == 1:
                if not self.ix.has_class(head):
                    self.report("unknown_class", name, line_no,
                                f"正文提到的 `{head}` 不在 {self.ix.version} 官方类参考中", head)
            else:
                attr = parts[1]
                if attr == "new" or attr == "empty":
                    continue
                if not self.ix.has_class(head):
                    self.report("unknown_class", name, line_no,
                                f"正文提到的 `{head}` 不在 {self.ix.version} 官方类参考中", head)
                    continue
                if not self.ix.has_member(head, attr):
                    self.report("unknown_member", name, line_no,
                                f"正文提到的 `{head}.{attr}` 在 {self.ix.version} 中不存在",
                                f"{head}.{attr}")

    # -- 入口 --------------------------------------------------------------- #
    def check_file(self, name, text):
        blocks = split_blocks(text)
        scope = build_scope([b for b in blocks if b[0] == "gdscript"])
        for lang, code, start in blocks:
            if lang == "gdscript":
                self.check_gdscript(name, code, start, scope)
            elif lang == "csharp":
                self.check_csharp(name, code, start, scope)
            elif lang == "cpp":
                self.check_cpp(name, code, start, scope)
            elif lang in ("glsl", "gdshader"):
                self.check_shader(name, code, start)
        self.check_prose(name, text, scope)


# --------------------------------------------------------------------------- #
# 规则组：syntax —— GDScript 解析期错误（不需要 Godot 可执行文件）
# --------------------------------------------------------------------------- #
GDSCRIPT_KEYWORDS_STMT = {
    "if", "elif", "else", "for", "while", "match", "when", "break", "continue",
    "pass", "return", "await", "assert", "class", "class_name", "extends",
    "signal", "enum", "const", "var", "func", "static", "export", "onready",
    "tool", "rpc", "abstract",
}
IDENT_START = re.compile(r"^[A-Za-z_]\w*$")


def _strip_blanks(code: str):
    """返回去掉注释与空行后的 (行号, 文本) 序列（行号为 1-based，块内相对行）。"""
    out = []
    for i, raw in enumerate(code.split("\n"), 1):
        line = strip_comment(raw).rstrip()
        if not line.strip():
            continue
        out.append((i, line.strip()))
    return out


def check_syntax_block(book: Book, name: str, code: str, start: int, index: ApiIndex):
    clean = strip_code(code)
    orig_lines = code.split("\n")
    lines = clean.split("\n")
    base = start + 1

    stmts = []
    for i, raw in enumerate(lines, 1):
        if not raw.strip():
            continue
        indent = len(raw) - len(raw.lstrip(" \t"))
        stmts.append((i, indent, raw.strip()))

    ext = [(i, l) for i, ind, l in stmts if ind == 0 and re.match(r"^extends\s+\w", l)]
    if len(ext) > 1:
        book.add("syntax", "error", name, base + ext[1][0] - 1,
                 f"同一代码块出现 {len(ext)} 条脚本级 extends（脚本级 extends 只能有一条；内层类 extends 须缩进）")
    script_ext_cls = None
    if ext:
        ext_idx, ext_line = ext[0]
        m_e = re.match(r"^extends\s+(\w+)", ext_line)
        script_ext_cls = m_e.group(1) if m_e else None
        for i, ind, l in stmts:
            if i >= ext_idx:
                break
            if l.startswith("class_name "):
                continue
            if l.startswith("@"):
                rest_ann = re.sub(r"^@\w+(?:\s*\([^)]*\))?\s*", "", l, count=1)
                if not rest_ann.strip():
                    continue
            book.add("syntax", "error", name, base + i - 1,
                     f"脚本级 extends 之前不能出现语句（{l[:40]}）；extends 必须在 class_name 之后、其它语句之前")
            break

    cns = [(i, l) for i, ind, l in stmts if ind == 0 and re.match(r"^class_name\s+\w+", l)]
    if len(cns) > 1:
        book.add("syntax", "error", name, base + cns[1][0] - 1,
                 f"同一围栏出现 {len(cns)} 个顶层 class_name（每个脚本文件只能有一个 class_name）")

    re_class = re.compile(r"^class\s+([A-Za-z_]\w*)\s*(?:extends\s+(\w+))?\s*:\s*$")
    re_func = re.compile(r"^(?:@\w+(?:\s*\([^)]*\))?\s*)*(?:static\s+)?func\s+([A-Za-z_]\w*)\s*\(")
    re_var = re.compile(r"^(?:@\w+(?:\s*\([^)]*\))?\s*)*var\s+([A-Za-z_]\w*)")

    # 预计算内层 class 的基类（支持 class X extends Y: 与 class X:\n extends Y 两种写法）
    class_base_by_line = {}
    for i, ind, l in stmts:
        mc = re_class.match(l)
        if mc:
            cb = mc.group(2)
            if not cb:
                for j in range(i, len(lines)):
                    if not lines[j].strip():
                        continue
                    ind_j = len(lines[j]) - len(lines[j].lstrip(" \t"))
                    if ind_j <= ind:
                        break
                    me2 = re.match(r"^extends\s+(\w+)", lines[j].strip())
                    if me2:
                        cb = me2.group(1)
                    break
            class_base_by_line[i] = cb or "RefCounted"

    # ① 同作用域 func 重名（所有围栏按缩进作用域检查；根作用域与每个内层类独立）
    stack = [(-1, "root", {})]
    for i, ind, l in stmts:
        while len(stack) > 1 and ind <= stack[-1][0]:
            stack.pop()
        mc = re_class.match(l)
        mf = re_func.match(l)
        if mc:
            stack.append((ind, "class", {}))
        elif mf:
            fn = mf.group(1)
            cur_funcs = stack[-1][2]
            if fn in cur_funcs:
                book.add("syntax", "error", name, base + i - 1,
                         f"函数 `{fn}` 在同一作用域内重复定义（首次在第 {base + cur_funcs[fn] - 1} 行）")
            else:
                cur_funcs[fn] = i
            stack.append((ind, "func", {}))
        elif l.endswith(":"):
            stack.append((ind, "block", {}))

    # ② 成员遮蔽父类属性（支持带参数/空格的 @export 注解与多行内层 extends）+ 记录每行所属类基类
    root_base = script_ext_cls if script_ext_cls else ("RefCounted" if cns else None)
    mstack = [(-1, "class", root_base)]
    line_enclosing_base = {}
    for i, ind, l in stmts:
        while len(mstack) > 1 and ind <= mstack[-1][0]:
            mstack.pop()
        mc = re_class.match(l)
        mf = re_func.match(l)
        mv = re_var.match(l)
        if mc:
            mstack.append((ind, "class", class_base_by_line.get(i, "RefCounted")))
        elif mf:
            mstack.append((ind, "block", None))
        elif mv:
            if mstack[-1][1] == "class":
                base_cls = mstack[-1][2]
                vname = mv.group(1)
                if base_cls and index.has_class(base_cls):
                    parent_props = index.property_types(base_cls)
                    if vname in parent_props:
                        book.add("syntax", "error", name, base + i - 1,
                                 f"`var {vname}` 遮蔽了父类 {base_cls} 的同名属性"
                                 f"（声明类型 {parent_props[vname]}）——"
                                 f"脚本会报 \"Member {vname} already exists in parent class\" 而加载失败")
        elif l.endswith(":"):
            mstack.append((ind, "block", None))

        enclosing = None
        for entry in reversed(mstack):
            if entry[1] == "class":
                enclosing = entry[2]
                break
        line_enclosing_base[i] = enclosing

    # ③ 非 Node 基类脚本里使用 self 的 get_tree/get_node/$（Node 专属方法，解析期报错）
    def _is_nonnode_builtin(cls_name):
        if not cls_name:
            return False
        if index.has_class(cls_name):
            return "Node" not in index.chain(cls_name)
        return False

    for i, raw in enumerate(lines, 1):
        if not raw.strip():
            continue
        s_raw = raw.strip()
        bcls = line_enclosing_base.get(i)
        if _is_nonnode_builtin(bcls):
            if (re.search(r"(?<![\w.])get_tree\s*\(", s_raw)
                    or re.search(r"(?<![\w.])get_node\s*\(", s_raw)
                    or re.search(r"(?<![\w.])\$[A-Za-z_\"/]", s_raw)):
                book.add("syntax", "error", name, base + i - 1,
                         f"非 Node 基类（{bcls}）脚本内直接调用 get_tree()/get_node()/$：{s_raw[:40]}")
                break

    # ④ 括号配对与同一行缩进 tab/空格混用
    depth = {"(": 0, "[": 0, "{": 0}
    pairs = {")": "(", "]": "[", "}": "{"}
    for i, (raw_orig, raw_clean) in enumerate(zip(orig_lines, lines), 1):
        for ch in raw_clean:
            if ch in depth:
                depth[ch] += 1
            elif ch in pairs:
                depth[pairs[ch]] -= 1
                if depth[pairs[ch]] < 0:
                    book.add("syntax", "error", name, base + i - 1,
                             f"括号不配对：多余的 `{ch}`")
                    depth[pairs[ch]] = 0
        ind_str = raw_orig[: len(raw_orig) - len(raw_orig.lstrip(" \t"))]
        if "\t" in ind_str and " " in ind_str:
            book.add("syntax", "error", name, base + i - 1,
                     "缩进里 tab 与空格混用（GDScript 只认一种）")
    for ch, n in depth.items():
        if n > 0:
            book.add("syntax", "error", name, base,
                     f"括号不配对：`{ch}` 多出 {n} 个")

    # ⑤ 续行错误：括号外以二元运算符结尾换行（无 \ 续行）、括号外以 .method 开头换行
    bdepth = 0
    ml_delim = None
    op_end_re = re.compile(r"([-+*/%]|==|!=|<=|>=|<<|>>|\band\b|\bor\b)$")
    for i, (orig, cl) in enumerate(zip(orig_lines, lines), 1):
        in_ml_start = ml_delim is not None
        if ml_delim is not None:
            if ml_delim in orig and orig.count(ml_delim) % 2 == 1:
                ml_delim = None
        elif ('"""' in orig and orig.count('"""') % 2 == 1) or ("'''" in orig and orig.count("'''") % 2 == 1):
            ml_delim = '"""' if orig.count('"""') % 2 == 1 else "'''"

        s_orig = strip_comment(orig).rstrip()
        st = s_orig.strip()
        start_depth = bdepth
        bdepth += sum(cl.count(c) for c in "([{") - sum(cl.count(c) for c in ")]}")
        end_depth = bdepth
        if bdepth < 0:
            bdepth = 0

        has_triple = ('"""' in orig) or ("'''" in orig)
        if not in_ml_start and not has_triple and start_depth == 0 and end_depth == 0 and st:
            if op_end_re.search(s_orig) and not s_orig.endswith("\\"):
                book.add("syntax", "error", name, base + i - 1,
                         f"括号外以二元运算符结尾换行（GDScript 需用括号包裹表达式或行尾加 \\ 续行）：{st[-30:]}")
            if re.match(r"^\.\w", st):
                book.add("syntax", "error", name, base + i - 1,
                         f"括号外以 . 开头换行做链式调用（GDScript 解析错误，请放在同一行或括号内）：{st[:30]}")


def rule_syntax(book: Book, articles, index):
    """抓 GDScript 常见的**解析期**错误（脚本根本加载不了的那一类）。

    覆盖（全部 error 级）：
      ① 脚本级 extends 多于一条、不在 class_name/注解之后的首位；
         同一围栏出现多个顶层 class_name
      ② 同一作用域内 func 重名（按缩进作用域区分根脚本与各个内层类）
      ③ 类成员 var 遮蔽父类属性（含 @export_range(...) 等带参/带空格注解与多行内层 extends）
      ④ 括号不配对；同一行缩进 tab 与空格混用
      ⑤ 括号外尾随二元运算符换行、括号外行首 `.method` 链式换行；
         已知非 Node 基类脚本内直接用 self 的 get_tree()/get_node()/$

    无 `class_name` 也无 `extends` 的教学片段默认不强制脚本级类声明约束（如 `$`/`get_tree`），
    但仍检查其作用域内的 func 重名、括号配对与非法换行。
    """
    for name, text in articles:
        for lang, code, start in split_blocks(text):
            if lang == "gdscript":
                check_syntax_block(book, name, code, start, index)


# --------------------------------------------------------------------------- #
# 规则三：统计读数
# --------------------------------------------------------------------------- #
def compute_stats(articles):
    """统计口径（与 README / 封面一致）：
       - 正文中文字 = 剔除代码围栏后的 CJK 汉字数（U+4E00–U+9FFF）
       - 代码行   = 带语言标记的代码块内的非空行数（不含围栏本身）
       - 代码块   = 所有 ``` 代码围栏数量（其中带语言标记的另计）
       - 表格     = 正文中连续的、以 | 开头且以 | 结尾的表格块
       - 示意图   = 含制表符画框线的连续行块（≥3 行）
    """
    code_lines = 0
    cjk = 0
    fences = 0
    fences_lang = 0
    boxes = 0
    tables = 0
    numbered = 0
    appendices = 0
    for name, text in articles:
        if name.startswith("appendix-"):
            appendices += 1
        else:
            numbered += 1
        prose = strip_fenced(text)
        cjk += sum(1 for ch in prose if "\u4e00" <= ch <= "\u9fff")
        for lang, code, _ in split_blocks(text):
            fences += 1
            if lang:
                fences_lang += 1
                code_lines += sum(1 for ln in code.split("\n") if ln.strip())
        in_table = False
        box_run = 0
        for ln in text.split("\n"):
            s = ln.strip().rstrip("\r")
            is_box = bool(re.search(r"[─-╿┌-┿╭-╯▏▕]", s)) or (
                s.startswith("+") and "-" in s)
            if is_box:
                box_run += 1
            else:
                if box_run >= 3:
                    boxes += 1
                box_run = 0
        if box_run >= 3:
            boxes += 1
        for ln in prose.split("\n"):
            s = ln.strip()
            is_table = s.startswith("|") and s.endswith("|") and s.count("|") >= 3
            if is_table:
                if not in_table:
                    tables += 1
                    in_table = True
                continue
            in_table = False
    return {
        "articles": len(articles),
        "numbered": numbered,
        "appendices": appendices,
        "cjk": cjk,
        "code_lines": code_lines,
        "blocks": fences,
        "blocks_lang": fences_lang,
        "ascii_box": boxes,
        "tables": tables,
    }


def _expect_vals(book, fname, text, desc, patterns, expected, tol=0.0, required=True, is_float=False):
    found = []
    for pat in patterns:
        for m in re.finditer(pat, text):
            raw = m.group(1)
            val = float(raw) if is_float else int(raw.replace(",", "").replace("，", ""))
            if not any(abs(v - val) < 1e-9 for v in found):
                found.append(val)
    if required and not found:
        book.add("stats", "error", fname, 1, f"缺少{desc}读数（未匹配到规定格式）")
        return
    for got in found:
        if abs(got - expected) > tol:
            disp_got = f"{got:.1f}" if is_float else f"{got:,}"
            disp_exp = f"{expected:.1f}" if is_float else f"{expected:,}"
            book.add("stats", "error", fname, 1,
                     f"{desc}读数漂移：文中 {disp_got}，实测 {disp_exp}")


def check_stats_readings(book, st, readme_text, cover_text, sidebar_groups=None):
    if readme_text is not None:
        fname = "README.md"
        _expect_vals(book, fname, readme_text, "文章篇数",
                     [r"\*\*文章数\*\*[:：]\s*(\d+)\s*篇", r"\*\*文章篇数\*\*\s*\|\s*(\d+)"],
                     st["articles"])
        _expect_vals(book, fname, readme_text, "编号文章篇数", [r"(\d+)\s*篇编号文章"], st["numbered"])
        _expect_vals(book, fname, readme_text, "附录篇数", [r"(\d+)\s*个附录"], st["appendices"])
        _expect_vals(book, fname, readme_text, "代码行",
                     [r"代码[^\n]{0,20}?(\d[\d,]*)\s*行", r"(\d[\d,]*)\s*行[^\n]{0,12}?代码"],
                     st["code_lines"])
        _expect_vals(book, fname, readme_text, "代码块数",
                     [r"代码块数[^\n|]*\|\s*([\d,]+)\s*个", r"([\d,]+)\s*个代码块"],
                     st["blocks"])
        _expect_vals(book, fname, readme_text, "正文中文字（万字）", [r"约\s*([\d.]+)\s*万字"],
                     st["cjk"] / 10000.0, tol=0.06, is_float=True)
        _expect_vals(book, fname, readme_text, "正文中文字（精确字数）",
                     [r"约\s*([\d]{1,3}(?:,\d{3})+)\s*字"], st["cjk"])
        _expect_vals(book, fname, readme_text, "示意图",
                     [r"(\d+)\s*张(?:\s*ASCII)?\s*示意图",
                      r"\*\*示意图\s*/\s*表格\*\*\s*\|\s*(\d+)\s*/\s*\d+"], st["ascii_box"])
        _expect_vals(book, fname, readme_text, "表格",
                     [r"(\d+)\s*张表格", r"\*\*示意图\s*/\s*表格\*\*\s*\|\s*\d+\s*/\s*(\d+)"],
                     st["tables"])

        prose_rm = strip_fenced(readme_text)
        mtoc = re.search(r"^##\s+.*目录", prose_rm, re.M)
        if not mtoc:
            book.add("stats", "error", fname, 1, "README 缺少目录章节（## 目录）")
        else:
            rest = prose_rm[mtoc.end():]
            mend = re.search(r"^##\s+", rest, re.M)
            toc = rest[:mend.start()] if mend else rest
            base_line = prose_rm[:mtoc.end()].count("\n") + 1
            subsections = []
            cur_title = None
            cur_body = []
            cur_line = base_line
            for off, ln in enumerate(toc.split("\n")):
                mh = re.match(r"^###\s+(.+)$", ln)
                if mh:
                    if cur_title is not None:
                        subsections.append((cur_title, cur_body, cur_line))
                    cur_title = mh.group(1).strip()
                    cur_body = []
                    cur_line = base_line + off + 1
                elif cur_title is not None:
                    cur_body.append(ln)
            if cur_title is not None:
                subsections.append((cur_title, cur_body, cur_line))

            pmap = {}
            for title, body_lines, ln_no in subsections:
                items = [l for l in body_lines if re.match(r"^\s*(?:\d+\.|[-*])\s+\S", l)]
                mc = re.search(r"[（(]\s*(\d+)\s*篇\s*[)）]", title)
                if mc and int(mc.group(1)) != len(items):
                    book.add("stats", "error", fname, ln_no,
                             f"目录分组「{title}」声明 {mc.group(1)} 篇，实际列表 {len(items)} 条")
                clean_title = re.sub(r"[（(].*?[)）]", "", title).strip(" ⭐#")
                pmap[clean_title] = (len(items), title, ln_no)
            if sidebar_groups:
                for gtitle, gfiles in sidebar_groups:
                    if gtitle not in pmap:
                        book.add("stats", "error", fname, 1,
                                 f"README 目录缺少与 _sidebar 对应的分组「{gtitle}」")
                    else:
                        cnt, raw_t, ln_no = pmap[gtitle]
                        if cnt != len(gfiles):
                            book.add("stats", "error", fname, ln_no,
                                     f"目录分组「{raw_t}」列出 {cnt} 条，_sidebar 该组 {len(gfiles)} 篇")

    if cover_text is not None:
        fname = "_cover.md"
        _expect_vals(book, fname, cover_text, "文章篇数",
                     [r"(\d+)\s*篇技术文档", r"\*\*文章数\*\*[:：]\s*(\d+)\s*篇"], st["articles"])
        _expect_vals(book, fname, cover_text, "编号文章篇数", [r"(\d+)\s*篇编号文章"], st["numbered"])
        _expect_vals(book, fname, cover_text, "附录篇数", [r"(\d+)\s*个附录"], st["appendices"])
        _expect_vals(book, fname, cover_text, "代码行",
                     [r"代码[^\n]{0,20}?(\d[\d,]*)\s*行", r"(\d[\d,]*)\s*行[^\n]{0,12}?代码"],
                     st["code_lines"])
        _expect_vals(book, fname, cover_text, "代码块数",
                     [r"([\d,]+)\s*个代码块", r"代码块数[^\n|]*\|\s*([\d,]+)\s*个"], st["blocks"])
        _expect_vals(book, fname, cover_text, "正文中文字（万字）", [r"约\s*([\d.]+)\s*万字"],
                     st["cjk"] / 10000.0, tol=0.06, is_float=True)
        _expect_vals(book, fname, cover_text, "正文中文字（精确字数）",
                     [r"约\s*([\d]{1,3}(?:,\d{3})+)\s*字"], st["cjk"], required=False)
        _expect_vals(book, fname, cover_text, "示意图", [r"(\d+)\s*张(?:\s*ASCII)?\s*示意图"],
                     st["ascii_box"])
        _expect_vals(book, fname, cover_text, "表格", [r"(\d+)\s*张表格"], st["tables"])


def check_68_stats(book, t68_text, st, sidebar_groups=None):
    fname = "68-project-summary.md"
    prose = strip_fenced(t68_text)

    m_art = re.search(r"\*\*总文章数\*\*[:：]\s*(\d+)\s*篇编号文章\s*\+\s*(\d+)\s*个附录（共\s*(\d+)\s*个文件）", t68_text)
    if not m_art:
        book.add("stats", "error", fname, 1, "68 统计数据缺少「总文章数」标准行")
    else:
        got = tuple(int(m_art.group(i)) for i in (1, 2, 3))
        exp = (st["numbered"], st["appendices"], st["articles"])
        if got != exp:
            book.add("stats", "error", fname, 1, f"68 总文章数漂移：文中 {got}，实测 {exp}")

    m_wan = re.search(r"\*\*总字数\*\*[:：]\s*正文中文约\s*([\d.]+)\s*万字", t68_text)
    if not m_wan:
        book.add("stats", "error", fname, 1, "68 统计数据缺少「总字数」行")
    elif abs(float(m_wan.group(1)) - st["cjk"] / 10000.0) > 0.06:
        book.add("stats", "error", fname, 1, f"68 总字数漂移：文中 {m_wan.group(1)} 万，实测 {st['cjk'] / 10000.0:.1f} 万")

    m_code = re.search(r"\*\*代码量\*\*[:：]\s*([\d,]+)\s*行", t68_text)
    if not m_code:
        book.add("stats", "error", fname, 1, "68 统计数据缺少「代码量」行")
    elif int(m_code.group(1).replace(",", "")) != st["code_lines"]:
        book.add("stats", "error", fname, 1, f"68 代码量漂移：文中 {m_code.group(1)}，实测 {st['code_lines']}")

    m_fig = re.search(r"\*\*图表\*\*[:：]\s*(\d+)\s*张\s*ASCII\s*示意图\s*\+\s*(\d+)\s*张表格", t68_text)
    if not m_fig:
        book.add("stats", "error", fname, 1, "68 统计数据缺少「图表」行")
    else:
        got_f = (int(m_fig.group(1)), int(m_fig.group(2)))
        exp_f = (st["ascii_box"], st["tables"])
        if got_f != exp_f:
            book.add("stats", "error", fname, 1, f"68 图表读数漂移：文中 {got_f}，实测 {exp_f}")

    m_cs = re.search(r"^###\s+分类统计", prose, re.M)
    if not m_cs:
        book.add("stats", "error", fname, 1, "68 缺少「分类统计」小节")
        return
    rest = prose[m_cs.end():]
    m_next = re.search(r"^#{2,3}\s+", rest, re.M)
    sec = rest[:m_next.start()] if m_next else rest
    gmap = {t: len(fs) for t, fs in (sidebar_groups or [])}
    seen_g = set()
    seen_total = False
    for ln in sec.split("\n"):
        s = ln.strip()
        if not s.startswith("|") or set(s) <= set("|-: "):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if len(cells) != 2:
            continue
        c0 = cells[0].replace("*", "").strip()
        c1 = cells[1].replace("*", "").strip()
        if not c1.isdigit():
            continue
        if c0.startswith("合计"):
            seen_total = True
            if int(c1) != st["articles"]:
                book.add("stats", "error", fname, 1,
                         f"68 分类统计合计漂移：文中 {c1}，实测 {st['articles']}")
        elif c0 in gmap:
            seen_g.add(c0)
            if int(c1) != gmap[c0]:
                book.add("stats", "error", fname, 1,
                         f"68 分类统计「{c0}」篇数 {c1} 与 _sidebar 该组 {gmap[c0]} 篇不一致")
    if not seen_total:
        book.add("stats", "error", fname, 1, "68 分类统计缺少合计行")
    if gmap:
        missing = sorted(set(gmap) - seen_g)
        if missing:
            book.add("stats", "error", fname, 1, f"68 分类统计缺少分组行：{missing}")


def check_article_self_wordcount(book, name, text):
    n_tags = len(re.findall(r"字数：约", text))
    if n_tags == 0:
        return
    ms = list(re.finditer(r"字数：约\s*([\d,]+)\s*字（不含代码块）", text))
    if len(ms) != 1 or n_tags != 1:
        book.add("stats", "error", name, 1,
                 f"自报字数「字数：约 N 字（不含代码块）」应恰好 1 处且格式完整，实际匹配 {len(ms)} 处、标记 {n_tags} 处")
        return
    m = ms[0]
    line_start = text.rfind("\n", 0, m.start()) + 1
    line_end = text.find("\n", m.end())
    if line_end < 0:
        line_end = len(text)
    line = text[line_start:line_end]
    if line.count("（不含代码块）") != 1:
        book.add("stats", "error", name, text[:m.start()].count("\n") + 1,
                 "自报字数的「（不含代码块）」标签重复")
    val = int(m.group(1).replace(",", ""))
    cjk = sum(1 for ch in strip_fenced(text) if "\u4e00" <= ch <= "\u9fff")
    if abs(val - cjk) / max(1, cjk) > 0.10:
        book.add("stats", "error", name, text[:m.start()].count("\n") + 1,
                 f"自报字数偏差超过 10%：文中约 {val:,} 字，实测正文 CJK {cjk:,} 字")


def rule_stats(book: Book, articles):
    st = compute_stats(articles)
    texts = {}
    for fname in ("README.md", "_cover.md"):
        p = os.path.join(ROOT, fname)
        if os.path.exists(p):
            texts[fname] = io.open(p, encoding="utf-8").read()
    sidebar_groups = []
    sb_p = os.path.join(ROOT, "_sidebar.md")
    if os.path.exists(sb_p):
        _, sidebar_groups = parse_sidebar(io.open(sb_p, encoding="utf-8").read())
    check_stats_readings(book, st, texts.get("README.md"), texts.get("_cover.md"), sidebar_groups)
    for name, text in articles:
        if name.startswith("68-"):
            check_68_stats(book, text, st, sidebar_groups)
        check_article_self_wordcount(book, name, text)
    return st


def _replace_line_row(text, start_regex, new_row_func):
    return re.sub(r"^" + start_regex + r".*$", lambda m: new_row_func(m.group(0)), text, flags=re.M)


def update_stats_files(st, articles, sidebar_groups=None):
    """仅在显式传入 --update-stats 时调用：把实测统计写回 README/_cover/68 与自报字数尾注。"""
    changed = []

    def save_lf(rel_path, new_text, old_text):
        old_norm = old_text.replace("\r\n", "\n")
        if new_text != old_norm:
            with io.open(os.path.join(ROOT, rel_path), "w", encoding="utf-8", newline="\n") as f:
                f.write(new_text)
            changed.append(rel_path)

    cjk_wan = f"{st['cjk'] / 10000.0:.1f}"

    rm_p = os.path.join(ROOT, "README.md")
    if os.path.exists(rm_p):
        t = io.open(rm_p, encoding="utf-8", newline="").read().replace("\r\n", "\n")
        t = re.sub(r"正文中文字约\s*[\d.]+\s*万字", lambda _: f"正文中文字约 {cjk_wan} 万字", t)
        t = re.sub(r"(\*\*代码量\*\*[:：]\s*)[\d,]+\s*行", lambda m: m.group(1) + f"{st['code_lines']:,} 行", t)
        t = re.sub(r"(\*\*图表数\*\*[:：]\s*)\d+\s*张\s*ASCII\s*示意图\s*\+\s*\d+\s*张表格",
                   lambda m: m.group(1) + f"{st['ascii_box']} 张 ASCII 示意图 + {st['tables']} 张表格", t)
        t = re.sub(r"(\*\*文章数\*\*[:：]\s*)\d+\s*篇（\d+\s*篇编号文章\s*\+\s*\d+\s*个附录）",
                   lambda m: m.group(1) + f"{st['articles']} 篇（{st['numbered']} 篇编号文章 + {st['appendices']} 个附录）", t)
        t = _replace_line_row(t, r"\| \*\*正文中文字数\*\* \|",
                              lambda _: f"| **正文中文字数** | 约 {st['cjk']:,} 字 | 剔除代码围栏后的 CJK 汉字（U+4E00–U+9FFF） |")
        t = _replace_line_row(t, r"\| \*\*代码行数\*\* \|",
                              lambda _: f"| **代码行数** | {st['code_lines']:,} 行 | **带语言标记**的代码块内的非空行（不含围栏本身） |")
        t = _replace_line_row(t, r"\| \*\*代码块数\*\* \|",
                              lambda _: f"| **代码块数** | {st['blocks']:,} 个 | 全部 ``` 代码围栏（其中带语言标记的另计） |")
        t = _replace_line_row(t, r"\| \*\*示意图 / 表格\*\* \|",
                              lambda _: f"| **示意图 / 表格** | {st['ascii_box']} / {st['tables']} | 示意图=含制表符画框线的图示块；表格=正文中的 Markdown 表格 |")
        t = _replace_line_row(t, r"\| \*\*文章篇数\*\* \|",
                              lambda _: f"| **文章篇数** | {st['articles']}（{st['numbered']} 编号 + {st['appendices']} 附录） | — |")
        t = _replace_line_row(t, r"\| \*\*文件数量\*\* \|",
                              lambda _: f"| **文件数量** | {st['articles']} | — |")
        save_lf("README.md", t, io.open(rm_p, encoding="utf-8", newline="").read())

    cv_p = os.path.join(ROOT, "_cover.md")
    if os.path.exists(cv_p):
        t = io.open(cv_p, encoding="utf-8", newline="").read().replace("\r\n", "\n")
        t = re.sub(r"\d+\s*篇技术文档（\d+\s*篇编号文章\s*\+\s*\d+\s*个附录）",
                   lambda _: f"{st['articles']} 篇技术文档（{st['numbered']} 篇编号文章 + {st['appendices']} 个附录）", t)
        t = re.sub(r"正文中文字约\s*[\d.]+\s*万字", lambda _: f"正文中文字约 {cjk_wan} 万字", t)
        t = re.sub(r"[\d,]+\s*行代码（[\d,]+\s*个代码块）",
                   lambda _: f"{st['code_lines']:,} 行代码（{st['blocks']:,} 个代码块）", t)
        t = re.sub(r"\d+\s*张示意图\s*\+\s*\d+\s*张表格",
                   lambda _: f"{st['ascii_box']} 张示意图 + {st['tables']} 张表格", t)
        save_lf("_cover.md", t, io.open(cv_p, encoding="utf-8", newline="").read())

    def update_footer(t, cjk_i):
        rounded = int(round(cjk_i / 100.0)) * 100
        out_lines = []
        for ln in t.split("\n"):
            if "字数：约" in ln:
                ln = re.sub(r"字数：约\s*[\d,]+\s*字（不含代码块）",
                            lambda _: f"字数：约 {rounded:,} 字（不含代码块）", ln)
                while "（不含代码块）（不含代码块）" in ln:
                    ln = ln.replace("（不含代码块）（不含代码块）", "（不含代码块）")
            out_lines.append(ln)
        return "\n".join(out_lines)

    for name, text in articles:
        if name.startswith("68-") or "字数：约" in text:
            t = text.replace("\r\n", "\n")
            if name.startswith("68-"):
                t = re.sub(r"(\*\*总文章数\*\*[:：]\s*)[^\n]+",
                           lambda m: m.group(1) + f"{st['numbered']} 篇编号文章 + {st['appendices']} 个附录（共 {st['articles']} 个文件）", t)
                t = re.sub(r"(\*\*总字数\*\*[:：]\s*)[^\n]+",
                           lambda m: m.group(1) + f"正文中文约 {cjk_wan} 万字（剔除代码围栏后的 CJK 汉字）", t)
                t = re.sub(r"(\*\*代码量\*\*[:：]\s*)[^\n]+",
                           lambda m: m.group(1) + f"{st['code_lines']:,} 行（带语言标记代码块内的非空行）", t)
                t = re.sub(r"(\*\*图表\*\*[:：]\s*)[^\n]+",
                           lambda m: m.group(1) + f"{st['ascii_box']} 张 ASCII 示意图 + {st['tables']} 张表格", t)
                if sidebar_groups:
                    for gtitle, gfiles in sidebar_groups:
                        pat = r"(\|\s*" + re.escape(gtitle) + r"\s*\|\s*)\d+(\s*\|)"
                        t = re.sub(pat, lambda m, n=len(gfiles): m.group(1) + str(n) + m.group(2), t)
                t = _replace_line_row(
                    t, r"\| \*\*合计",
                    lambda _: f"| **合计（{st['numbered']} 编号 + {st['appendices']} 附录 = {st['articles']} 文件）** | **{st['articles']}** |")
            cjk_i = sum(1 for ch in strip_fenced(t) if "\u4e00" <= ch <= "\u9fff")
            t = update_footer(t, cjk_i)
            p = os.path.join(ROOT, "articles", name)
            save_lf("articles/" + name, t, io.open(p, encoding="utf-8", newline="").read())

    return changed


# --------------------------------------------------------------------------- #
# 规则四：性能数字标注
# --------------------------------------------------------------------------- #
PERF_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:FPS|fps|ms|毫秒|帧/秒|MB|GB)")
PERF_MARK_RE = re.compile(r"示意数据|测试条件|测试环境|实测|基准|Benchmark", re.I)


def rule_perf(book: Book, articles):
    for name, text in articles:
        prose = strip_fenced(text)
        lines = prose.split("\n")
        for i, ln in enumerate(lines, 1):
            s = ln.strip()
            if not s or s.startswith("#"):
                continue  # 标题里的 "FPS 游戏" 不是性能读数
            if not PERF_RE.search(s):
                continue
            # 表格行：看该表表头之前有没有标注；非表格行：看上下各 8 行
            if s.startswith("|"):
                j = i - 1
                while j > 0 and lines[j - 1].strip().startswith("|"):
                    j -= 1
                window = "\n".join(lines[max(0, j - 6): i + 1])
            else:
                window = "\n".join(lines[max(0, i - 9): i + 8])
            if PERF_MARK_RE.search(window):
                continue
            book.add("perf", "warning", name, i,
                     f"性能读数未见测试条件/示意数据标注：{s[:60]}")


# --------------------------------------------------------------------------- #
# 自检（阳性对照）：判据必须能抓到已知的历史 P0，且不能对正确写法误报
# --------------------------------------------------------------------------- #
SELFTEST_CASES = [
    ("unknown_class", "extends LOD3D\n", "LOD3D 在基线官方类参考中不存在", True),
    ("unknown_member", "var light = DirectionalLight3D.new()\nlight.shadow_max_distance = 100\n",
     "DirectionalLight3D 没有 shadow_max_distance", True),
    ("unknown_member", "var light = DirectionalLight3D.new()\nlight.shadow_orthogonal_size = 10\n",
     "DirectionalLight3D 没有 shadow_orthogonal_size", True),
    ("unknown_member", "var gi = LightmapGI.new()\ngi.bake_mode = 1\n",
     "LightmapGI 没有 bake_mode", True),
    ("type_mismatch", "var gi = LightmapGI.new()\ngi.light_data = \"res://x.gi\"\n",
     "light_data 是 LightmapGIData，不能赋字符串", True),
    ("unknown_class", "var x = EditorResourceImporter.new()\n",
     "EditorResourceImporter 在基线官方类参考中不存在", True),
    ("unknown_member", "print(Performance.RENDER_TOTAL_DRAW_CALLS)\n",
     "Performance 常量名错", True),
    ("unknown_member", "var rs = ResourceSaver.new()\nrs.save_to_buffer(x)\n",
     "ResourceSaver.save_to_buffer 不存在", True),
    ("syntax", "extends Node\n\n@export var name: StringName = &\"x\"\n",
     "成员 var name 遮蔽父类 Node.name（脚本加载失败）", True),
    ("syntax", "extends Node\n\nfunc _ready():\n\tvar name = get_name()\n\tprint(name)\n",
     "函数内局部变量 name 遮蔽成员（只是 warning，不算错）", False),
    ("syntax", "extends Area3D\n\n@export var gravity_direction: Vector3 = Vector3.DOWN\n",
     "成员 var gravity_direction 遮蔽父类 Area3D 同名属性", True),
    ("syntax", "extends Node\n\nfunc a():\n\tprint(1)\n",
     "正常脚本（阳性对照，应通过）", False),
    ("unknown_member", "var l = DirectionalLight3D.new()\nl.directional_shadow_mode = DirectionalLight3D.SHADOW_PARALLEL_4_SPLITS\n",
     "directional_shadow_mode 存在（阳性对照，应通过）", False),
    ("unknown_member", "print(Performance.RENDER_TOTAL_DRAW_CALLS_IN_FRAME)\n",
     "Performance.RENDER_TOTAL_DRAW_CALLS_IN_FRAME 存在（阳性对照，应通过）", False),
    ("type_mismatch", "var l = DirectionalLight3D.new()\nl.light_color = \"warm\"\n",
     "light_color 是 Color，不能赋字符串", True),
    ("type_mismatch", "var l = DirectionalLight3D.new()\nl.light_color = Color(1, 0.9, 0.8)\n",
     "light_color = Color(...) 合法（阳性对照，应通过）", False),
    ("unknown_member", "extends Node\nfunc _ready():\n\tvar v = Vector2.ZERO\n\tprint(v)\n",
     "块顶层 var + 内建常量合法（阳性对照，应通过）", False),
    ("unknown_member", "extends Node\nsignal custom_tick(count: int)\n",
     "带参数列表的信号声明不是方法调用（阳性对照，应通过）", False),
]


def _make_allow(entries_dict):
    a = Allowlist.__new__(Allowlist)
    a.entries = dict(entries_dict)
    return a


def run_selftest(index: ApiIndex, allow: Allowlist) -> int:
    """自检用**空白名单**：这里验证的是判据本身的能力，
    而不是在书稿语境下某个符号该不该被放行。
    （若用真白名单，正例里的 EditorResourceImporter / ResourceSaver.save_to_buffer
      会被放行，导致判据看起来「没牙」。）"""
    empty_allow = Allowlist(os.devnull)
    book = Book()
    checker = ApiChecker(index, empty_allow, book)
    failures = 0
    for rule, code, desc, expect_hit in SELFTEST_CASES:
        book.finding_list = []
        scope = build_scope([("gdscript", code, 1)])
        checker.check_gdscript("selftest.md", code, 1, scope)
        if rule == "syntax":
            rule_syntax(book, [("selftest.md", "```gdscript\n" + code + "```")], index)
        hits = [f for f in book.finding_list if f.rule == rule]
        if expect_hit and not hits:
            print(f"[FAIL] 判据无牙：{desc} —— 没报出 {rule}")
            failures += 1
        elif not expect_hit and hits:
            print(f"[FAIL] 假阳性：{desc} —— 报了 {hits[0].message}")
            failures += 1
        else:
            print(f"[ ok ] {desc}")

    extra_cases = [
        ("unknown_member", "gdscript",
         "extends Node\nfunc _ready():\n\tvar l := LightmapGI.new()\n\tl.nonexistent_fn_xyz()\n",
         "函数内局部变量调用不存在方法", True),
        ("unknown_member", "gdscript",
         "extends Node\nfunc _ready():\n\tInput.nonexistent_input_xyz()\n",
         "GDScript 中 Input 不被 UNITY_API 豁免", True),
        ("unknown_class", "gdscript",
         "extends Node\nfunc f(x: NonexistentTypeParamZ) -> void:\n\tpass\n",
         "函数参数类型标注中的不存在类被抓", True),
        ("unknown_member", "gdscript",
         "extends Node\nvar s := \"a \\\" X.nonexistent_in_str \\\" b\"\n",
         "转义引号内字符串不泄漏为成员调用", False),
        ("unknown_member", "gdscript",
         "extends Node\nfunc f(x: int) -> void:\n\tx.empty()\n",
         "Godot 4 已移除的 .empty() 方法被抓", True),
        ("unknown_member", "csharp",
         "using Godot;\npublic class P : Node { void M() { var gi = new LightmapGI(); gi.NonexistentCsM(); } }",
         "C# 已知类型变量调用不存在方法被抓", True),
        ("unknown_member", "csharp",
         "using Godot;\npublic class P : Node { void M() { var l = new DirectionalLight3D(); var p = l.GetParent(); } }",
         "C# 已知类型合法方法调用不误报", False),
        ("shader", "glsl",
         "shader_type spatial;\nvoid fragment() {\n\tCOLOR = vec4(1.0);\n}\n",
         "spatial 中误写 COLOR 被抓", True),
        ("shader", "glsl",
         "shader_type spatial;\nfloat bad_global = 1.0;\n",
         "GDShader 全局裸变量被抓", True),
        ("shader", "glsl",
         "shader_type spatial;\nuniform sampler2D albedo_tex;\nvoid fragment() { ALBEDO = texture(albedo_tex, UV).rgb; }\n",
         "合法 spatial 着色器不误报", False),
    ]
    for rule, lang, code, desc, expect_hit in extra_cases:
        book.finding_list = []
        checker.check_file("selftest.md", f"```{lang}\n{code}\n```")
        hits = [f for f in book.finding_list if f.rule == rule]
        if expect_hit and not hits:
            print(f"[FAIL] 判据无牙：{desc} —— 没报出 {rule}")
            failures += 1
        elif not expect_hit and hits:
            print(f"[FAIL] 假阳性：{desc} —— 报了 {hits[0].message}")
            failures += 1
        else:
            print(f"[ ok ] {desc}")

    tqd = chr(34) * 3
    tpl_code = "extends Node\nvar tpl := " + tqd + "\nvar bad: NonexistentInTplZ = A.b\n" + tqd + "\n"
    extra_ml = [
        ("unknown_class", tpl_code, "三引号模板字符串类型标注不泄漏", False),
        ("unknown_member", tpl_code, "三引号模板字符串成员访问不泄漏", False),
        ("unknown_member", "extends Node\nvar own_port: int = 1\nfunc f():\n\tself.own_port = 2\n", "self 访问脚本自身成员变量不误报", False),
    ]
    for rule, code, desc, expect_hit in extra_ml:
        book.finding_list = []
        checker.check_file("selftest.md", "```gdscript\n" + code + "\n```")
        hits = [f for f in book.finding_list if f.rule == rule]
        if (expect_hit and not hits) or (not expect_hit and hits):
            print("[FAIL] " + desc)
            failures += 1
        else:
            print("[ ok ] " + desc)
    allow_cases = [
        ("白名单 @file 限定只对指定文件生效", lambda: (
            (lambda a: a.allows("unknown_member", "Curve.foo", "a.md") and not a.allows("unknown_member", "Curve.foo", "b.md"))(
                _make_allow({"unknown_member|Curve.foo@a.md": "t"})))),
        ("白名单不允许裸成员名跨类通配", lambda: (
            not _make_allow({"unknown_member|Curve.bar": "t"}).allows("unknown_member", "Other.bar", "a.md"))),
        ("白名单禁止省略 @file 的全局条目", lambda: (
            not _make_allow({"unknown_member|Curve.global_ban_xyz": "t"}).allows("unknown_member", "Curve.global_ban_xyz", "a.md"))),
        ("白名单空文件名时不匹配任何条目", lambda: (
            not _make_allow({"unknown_member|Curve.foo@a.md": "t"}).allows("unknown_member", "Curve.foo", ""))),
    ]
    for desc, fn in allow_cases:
        if fn():
            print(f"[ ok ] {desc}")
        else:
            print(f"[FAIL] 白名单作用域判据失效：{desc}")
            failures += 1
    syntax_self_cases = [
        ("extends Node\nextends Node3D\n", "多条脚本级 extends 判为 error", True, "error"),
        ("var x = 1\nextends Node\n", "extends 前有普通语句判为 error", True, "error"),
        ("class_name OkOrderZ\n@export var a: int = 1\nextends Node\n", "class_name 后接变量再 extends 判为 error", True, "error"),
        ("@tool\nclass_name OkOrder2Z\nextends Node\n", "tool/class_name/extends 合法顺序不误报", False, "error"),
        ("func a():\n\tpass\nfunc a():\n\tpass\n", "无 extends 块顶层 func 重名被抓", True, "error"),
        ("extends Node\nclass A:\n\tfunc f():\n\t\tpass\n\tfunc f():\n\t\tpass\n", "内层类内 func 重名被抓", True, "error"),
        ("extends Node\nclass A:\n\tfunc f():\n\t\tpass\nclass B:\n\tfunc f():\n\t\tpass\n", "不同内层类同名方法不误报", False, "error"),
        ("extends Node\nfunc f():\n\tpass\nclass A:\n\tfunc f():\n\t\tpass\n", "顶层与内层类同名方法不误报", False, "error"),
        ("extends Node\nclass_name TwoNamesZ\n", "extends 后单条 class_name 合法不误报", False, "error"),
        ("class_name AaaZ\nclass_name BbbZ\n", "同一围栏两个顶层 class_name 被抓", True, "error"),
        ("extends Node\n@export_range(0, 10) var name: int = 1\n", "带参 @export_range 成员遮蔽父类属性被抓", True, "error"),
        ("extends Node\n@export_range (0, 10) var name: int = 1\n", "注解括号前带空格的合法写法同样参与遮蔽检查", True, "error"),
        ("class A:\n\textends Node\n\tvar name: String = \"x\"\n", "多行 extends 的内层类成员遮蔽被抓", True, "error"),
        ("extends Node\nfunc f():\n\tvar name = \"local\"\n", "函数内局部变量同名只是 shadow 警告不报 error", False, "error"),
        ("extends Node\nfunc f():\n\tvar x = 1 +\n\t\t2\n", "括号外以二元运算符结尾换行（无反斜杠）被抓", True, "error"),
        ("extends Node\nvar s = \"abc\" +\n\t\"def\"\n", "字符串 + 结尾括号外换行被抓", True, "error"),
        ("extends Node\nvar x = (1 +\n\t2)\n", "括号内运算符换行合法不误报", False, "error"),
        ("extends Node\nvar x = 1 + \\\n\t2\n", "反斜杠续行合法不误报", False, "error"),
        ("extends Node\nfunc f():\n\tpush_warning(\"a\" +\n\t\t\"b\")\n", "函数括号内字符串拼接换行不误报", False, "error"),
        ("extends Node\nfunc f():\n\tvar t = \"ab\"\n\t\t.length()\n", "括号外点号链式换行被抓", True, "error"),
        ("class_name RefFooZ\nfunc f():\n\tget_tree()\n", "class_name 无 extends 默认 RefCounted 调 get_tree() 被抓", True, "error"),
        ("extends Resource\nfunc f():\n\t$n\n", "Resource 子类用 $ 取子节点被抓", True, "error"),
        ("class_name RefFoo2Z\nfunc f(j: Node):\n\tj.get_tree()\n\tj.queue_free()\n", "限定接收者的 j.get_tree() 在 RefCounted 脚本中不误报", False, "error"),
        ("func f():\n\tget_tree()\n", "无 class_name/extends 的教学片段用 get_tree() 不误报", False, "error"),
        ("extends Node\nfunc f():\n\tget_tree()\n", "Node 子类 get_tree() 不误报", False, "error"),
    ]
    for code, desc, expect_hit, sev in syntax_self_cases:
        try:
            book.finding_list = []
            rule_syntax(book, [("selftest.md", "```gdscript\n" + code + "\n```")], index)
            hits = [f for f in book.finding_list if f.rule == "syntax" and f.severity == sev]
            bad = (expect_hit and not hits) or (not expect_hit and hits)
        except Exception as exc:
            bad = True
            hits = []
            desc = desc + " (异常: " + str(exc) + ")"
        if bad:
            print("[FAIL] syntax 自检: " + desc + (" -> " + hits[0].message if hits else ""))
            failures += 1
        else:
            print("[ ok ] " + desc)

    sb_mini = ["01-a.md", "02-b.md", "03-c.md"]

    def _run_struct(fn):
        b = Book()
        fn(b)
        return b.finding_list

    struct_self_cases = [
        ("git ls-files 口径拦截本地存在但未跟踪链接", lambda: _run_struct(lambda b: check_local_links(b, "README.md", "[x](.audit-tmp/untracked_target_xyz.md)", tracked={"README.md"})), True),
        ("行内代码中的伪链接不检查", lambda: _run_struct(lambda b: check_local_links(b, "README.md", "`[x](missing_inline.md)`", tracked={"README.md"})), False),
        ("围栏代码中的伪链接不检查", lambda: _run_struct(lambda b: check_local_links(b, "README.md", "```\n[x](missing_fence.md)\n```", tracked={"README.md"})), False),
        ("尖括号包裹链接目标合法解析", lambda: _run_struct(lambda b: check_local_links(b, "README.md", "[x](<articles/01-a.md>)", tracked={"README.md", "articles/01-a.md"})), False),
        ("尖括号自动链接本地文件不存在被抓", lambda: _run_struct(lambda b: check_local_links(b, "README.md", "<articles/missing_auto.md>", tracked={"README.md"})), True),
        ("尖括号自动链接外部 URL 不检查", lambda: _run_struct(lambda b: check_local_links(b, "README.md", "<https://example.com/missing_auto.md>", tracked={"README.md"})), False),
        ("URL 编码路径解码后核对", lambda: _run_struct(lambda b: check_local_links(b, "README.md", "[x](articles/01%2Da.md)", tracked={"README.md", "articles/01-a.md"})), False),
        ("表格行内代码含竖线不计列", lambda: _run_struct(lambda b: check_table_columns(b, "01-a.md", "| A | B |\n| --- | --- |\n| `x|y` | 2 |")), False),
        ("表格转义竖线不计列", lambda: _run_struct(lambda b: check_table_columns(b, "01-a.md", "| A | B |\n| --- | --- |\n| x \\| y | 2 |")), False),
        ("表格真实少列被抓", lambda: _run_struct(lambda b: check_table_columns(b, "01-a.md", "| A | B |\n| --- | --- |\n| only_one |")), True),
        ("正常 H1 与层级不误报", lambda: _run_struct(lambda b: check_article_h1_headings(b, "01-a.md", "# 第 1 篇：A\n\n## 一、X\n\n### 1.1 Y\n")), False),
        ("缺 H1 被抓", lambda: _run_struct(lambda b: check_article_h1_headings(b, "01-a.md", "## 一、X\n")), True),
        ("两个 H1 被抓", lambda: _run_struct(lambda b: check_article_h1_headings(b, "01-a.md", "# 第 1 篇：A\n# 第二个标题\n")), True),
        ("H1 篇号与文件名不一致被抓", lambda: _run_struct(lambda b: check_article_h1_headings(b, "01-a.md", "# 第 2 篇：A\n")), True),
        ("附录 H1 格式合法", lambda: _run_struct(lambda b: check_article_h1_headings(b, "appendix-a-glossary.md", "# 附录 A：术语表\n")), False),
        ("标题跳级被抓", lambda: _run_struct(lambda b: check_article_h1_headings(b, "01-a.md", "# 第 1 篇：A\n\n## 一、X\n\n#### 跳级\n")), True),
        ("代码块内井号注释不算标题跳级", lambda: _run_struct(lambda b: check_article_h1_headings(b, "01-a.md", "# 第 1 篇：A\n\n## 一、X\n\n```gdscript\n# 注释\n### 注释\n```\n")), False),
        ("前置元信息齐全不误报", lambda: _run_struct(lambda b: check_front_matter(b, "01-a.md", "> **本章导读**：导读\n> **本卷定位**: 第一卷\n> **前置知识**：无\n> **难度**：入门\n")), False),
        ("前置知识为空被抓", lambda: _run_struct(lambda b: check_front_matter(b, "01-a.md", "> **本章导读**：导读\n> **本卷定位**: 第一卷\n> **前置知识**：\n> **难度**：入门\n")), True),
        ("缺本章导读被抓", lambda: _run_struct(lambda b: check_front_matter(b, "01-a.md", "> **本卷定位**: 第一卷\n> **前置知识**：无\n> **难度**：入门\n")), True),
        ("难度等级写法同样认可且值非空", lambda: _run_struct(lambda b: check_front_matter(b, "01-a.md", "> **本章导读**：导读\n> **本卷定位**: 第一卷\n> **前置知识**：无\n> **难度等级**：进阶\n")), False),
        ("附录不要求前置元信息", lambda: _run_struct(lambda b: check_front_matter(b, "appendix-a-glossary.md", "# 附录 A\n")), False),
        ("prev/next 与侧边栏顺序一致不误报", lambda: _run_struct(lambda b: check_prev_next(b, "02-b.md", "**上一篇**: [1](/articles/01-a.md)\n**下一篇**: [3](03-c.md)\n", sb_mini)), False),
        ("prev/next 指向错误邻居被抓", lambda: _run_struct(lambda b: check_prev_next(b, "02-b.md", "**上一篇**: [3](/articles/03-c.md)\n**下一篇**: [3](/articles/03-c.md)\n", sb_mini)), True),
        ("首篇不应有上一篇链接", lambda: _run_struct(lambda b: check_prev_next(b, "01-a.md", "**上一篇**: [0](00-x.md)\n**下一篇**: [2](02-b.md)\n", sb_mini)), True),
        ("篇末真实小节标题检查（纯文字提及不算）", lambda: _run_struct(lambda b: check_tail_sections(b, "02-b.md", "正文提到延伸阅读\n**Godot 版本**: 4.x\n")), True),
        ("篇末小节齐全不误报", lambda: _run_struct(lambda b: check_tail_sections(b, "02-b.md", "## 🔗 延伸阅读\n- x\n\n**Godot 版本**: 4.x\n")), False),
        ("parse_sidebar 解析卷标题与文章顺序", lambda: parse_sidebar("* [首页](/README.md)\n* **第一卷：A**\n* [1. x](/articles/01-a.md)\n* **附录**\n* [附录 A](/articles/appendix-a-glossary.md)\n")[1] == [("第一卷：A", ["01-a.md"]), ("附录", ["appendix-a-glossary.md"])], True),
    ]
    for desc, fn, expect_hit in struct_self_cases:
        try:
            res = fn()
            got_hit = (len(res) > 0) if isinstance(res, list) else bool(res)
            bad = (got_hit != expect_hit)
        except Exception as exc:
            bad = True
            desc = desc + " (异常: " + str(exc) + ")"
        if bad:
            print("[FAIL] structure 自检: " + desc)
            failures += 1
        else:
            print("[ ok ] " + desc)

    st_s = {"articles": 3, "numbered": 2, "appendices": 1, "cjk": 212131, "code_lines": 12345, "blocks": 40, "blocks_lang": 38, "ascii_box": 12, "tables": 34}
    sg_s = [("第一卷：测试卷", ["01-a.md", "02-a.md"]), ("附录", ["appendix-a-x.md"])]
    rm_s = "\n".join([
        "**总字数**: 正文中文字约 21.2 万字",
        "**代码量**: 12,345 行",
        "**图表数**: 12 张 ASCII 示意图 + 34 张表格",
        "**文章数**: 3 篇（2 篇编号文章 + 1 个附录）",
        "| **正文中文字数** | 约 212,131 字 |",
        "| **代码行数** | 12,345 行 |",
        "| **代码块数** | 40 个 |",
        "| **示意图 / 表格** | 12 / 34 |",
        "| **文章篇数** | 3 |",
        "## 目录",
        "### 第一卷：测试卷（2 篇）",
        "1. A",
        "2. B",
        "### 附录",
        "- 附录 A",
    ])
    cv_s = "\n".join([
        "- 3 篇技术文档（2 篇编号文章 + 1 个附录）",
        "- 正文中文字约 21.2 万字",
        "- 12,345 行代码（40 个代码块）",
        "- 12 张示意图 + 34 张表格",
    ])
    t68_s = "\n".join([
        "- **总文章数**: 2 篇编号文章 + 1 个附录（共 3 个文件）",
        "- **总字数**: 正文中文约 21.2 万字",
        "- **代码量**: 12,345 行",
        "- **图表**: 12 张 ASCII 示意图 + 34 张表格",
        "### 分类统计",
        "| 部分 | 篇数 |",
        "|------|-----:|",
        "| 第一卷：测试卷 | 2 |",
        "| 附录 | 1 |",
        "| **合计（2 编号 + 1 附录 = 3 文件）** | **3** |",
    ])
    stats_self_cases = [
        ("合法 README 与封面统计不误报", lambda: _run_struct(lambda b: check_stats_readings(b, st_s, rm_s, cv_s, sg_s)), False),
        ("约 X 万字与精确字数都查（不短路）", lambda: _run_struct(lambda b: check_stats_readings(b, st_s, rm_s.replace("21.2 万", "21.1 万"), cv_s, sg_s)), True),
        ("表格精确字数偏差被抓", lambda: _run_struct(lambda b: check_stats_readings(b, st_s, rm_s.replace("212,131", "212,130"), cv_s, sg_s)), True),
        ("封面示意图无 ASCII 字样也检查", lambda: _run_struct(lambda b: check_stats_readings(b, st_s, rm_s, cv_s.replace("12 张示意图", "13 张示意图"), sg_s)), True),
        ("代码块数 blocks 偏差被抓", lambda: _run_struct(lambda b: check_stats_readings(b, st_s, rm_s.replace("40 个", "41 个"), cv_s, sg_s)), True),
        ("封面缺代码块数读数被抓", lambda: _run_struct(lambda b: check_stats_readings(b, st_s, rm_s, cv_s.replace("（40 个代码块）", ""), sg_s)), True),
        ("README 卷标题声明篇数与列表条数不符被抓", lambda: _run_struct(lambda b: check_stats_readings(b, st_s, rm_s.replace("（2 篇）", "（3 篇）"), cv_s, sg_s)), True),
        ("README 附录组无篇数声明允许通过", lambda: _run_struct(lambda b: check_stats_readings(b, st_s, rm_s, cv_s, sg_s)), False),
        ("68 统计块合法不误报", lambda: _run_struct(lambda b: check_68_stats(b, t68_s, st_s, sg_s)), False),
        ("68 分类统计行与侧边栏不符被抓", lambda: _run_struct(lambda b: check_68_stats(b, t68_s.replace("第一卷：测试卷 | 2", "第一卷：测试卷 | 3"), st_s, sg_s)), True),
        ("68 合计与文章总数不符被抓", lambda: _run_struct(lambda b: check_68_stats(b, t68_s.replace("**3**", "**4**"), st_s, sg_s)), True),
        ("68 代码量漂移被抓", lambda: _run_struct(lambda b: check_68_stats(b, t68_s.replace("12,345", "12,340"), st_s, sg_s)), True),
        ("自报字数偏差 10% 内通过", lambda: _run_struct(lambda b: check_article_self_wordcount(b, "a.md", ("字" * 2000) + "\n*字数：约 2,100 字（不含代码块）*")), False),
        ("自报字数偏差超 10% 被抓", lambda: _run_struct(lambda b: check_article_self_wordcount(b, "a.md", ("字" * 2000) + "\n*字数：约 3,000 字（不含代码块）*")), True),
        ("自报字数标签重复被抓", lambda: _run_struct(lambda b: check_article_self_wordcount(b, "a.md", ("字" * 2000) + "\n*字数：约 2,000 字（不含代码块）（不含代码块）*")), True),
        ("两条自报字数被抓", lambda: _run_struct(lambda b: check_article_self_wordcount(b, "a.md", ("字" * 2000) + "\n*字数：约 2,000 字（不含代码块）*\n*字数：约 2,000 字（不含代码块）*")), True),
        ("无自报字数尾注不强制要求", lambda: _run_struct(lambda b: check_article_self_wordcount(b, "a.md", ("字" * 2000))), False),
    ]
    for desc, fn, expect_hit in stats_self_cases:
        try:
            res = fn()
            got_hit = (len(res) > 0)
            bad = (got_hit != expect_hit)
        except Exception as exc:
            bad = True
            desc = desc + " (异常: " + str(exc) + ")"
        if bad:
            print("[FAIL] stats 自检: " + desc)
            failures += 1
        else:
            print("[ ok ] " + desc)

    t9_h1_map = {1: "Godot 引擎概述", 11: "Godot 渲染架构概述", 23: "Godot 物理架构概述"}
    t9_self_cases = [
        ("前置知识首处写第 23 章被抓",
         lambda: _run_struct(lambda b: check_prereq_refs(b, "24-a.md", "> **前置知识**: 第 23 章 Godot 物理架构概述\n", t9_h1_map)), True),
        ("前置知识篇引用正确且内部小节保留章不误报",
         lambda: _run_struct(lambda b: check_prereq_refs(b, "14-a.md", "> **前置知识**：第 11 篇《Godot 渲染架构概述》第 8 章「渲染线程模型与帧管线」。\n", t9_h1_map)), False),
        ("前置知识书名号标题与目标 H1 不符被抓",
         lambda: _run_struct(lambda b: check_prereq_refs(b, "14-a.md", "> **前置知识**：第 11 篇《Godot 渲染架构总览》第 8 章\n", t9_h1_map)), True),
        ("前置知识引用不存在篇号被抓",
         lambda: _run_struct(lambda b: check_prereq_refs(b, "14-a.md", "> **前置知识**：第 99 篇《不存在》\n", t9_h1_map)), True),
        ("无前置知识行时不由该函数重复报（由 check_front_matter 负责）",
         lambda: _run_struct(lambda b: check_prereq_refs(b, "14-a.md", "# 第 14 篇：X\n", t9_h1_map)), False),
        ("本书基线是 4.3 被抓",
         lambda: _run_struct(lambda b: check_baseline_consistency(b, "a.md", "本书基线是 4.3，所以写 4.3。")), True),
        ("本文基线是 4.3 被抓",
         lambda: _run_struct(lambda b: check_baseline_consistency(b, "a.md", "**本文基线是 4.3**；后续看编辑器。")), True),
        ("版本基线 Godot 4.3 被抓",
         lambda: _run_struct(lambda b: check_baseline_consistency(b, "a.md", "*本表对应全书版本基线：Godot 4.3（4.x 通用）*")), True),
        ("4.7.2 冒充当前最新稳定版被抓",
         lambda: _run_struct(lambda b: check_baseline_consistency(b, "a.md", "4.7.2 为当前最新稳定版")), True),
        ("固定基线 4.7.2 与 4.8 最新稳定版区分不误报",
         lambda: _run_struct(lambda b: check_baseline_consistency(b, "a.md", "本书基线固定为 4.7.2；截至 2026-12 官方当前最新稳定版为 Godot 4.8（2026 年 12 月发布）。")), False),
        ("历史版本 ABI 对比提 4.3 不误报",
         lambda: _run_struct(lambda b: check_baseline_consistency(b, "a.md", "针对 4.3 编译的扩展可在 4.4 运行；本书基线 4.7.2 已包含该接口。")), False),
    ]
    for desc, fn, expect_hit in t9_self_cases:
        try:
            res = fn()
            bad = ((len(res) > 0) != expect_hit)
        except Exception as exc:
            bad = True
            desc = desc + " (异常: " + str(exc) + ")"
        if bad:
            print("[FAIL] Task 9 自检: " + desc)
            failures += 1
        else:
            print("[ ok ] " + desc)

    # Task Final 新增判据自检（评审修复项）
    extra_final_cases = []

    def _prepass_clean_names():
        c_local = ApiChecker(index, empty_allow, Book())
        c_local.prepass([
            ("a.md", '```gdscript\nextends Node\n# class_name FakeFromCommentZ\nvar s := "class_name FakeFromStrZ"\n```\n'),
            ("b.md", '```gdscript\nclass_name RealCustomClassZ\nextends Node\n```\n'),
        ])
        return c_local.user_classes

    try:
        u_names = _prepass_clean_names()
        extra_final_cases.append(("prepass 忽略注释与字符串里的假 class_name",
                                  "FakeFromCommentZ" not in u_names and "FakeFromStrZ" not in u_names and "RealCustomClassZ" in u_names, True))
    except Exception:
        extra_final_cases.append(("prepass 忽略注释与字符串里的假 class_name", False, True))

    def _run_api_on_blocks(articles_txt):
        b_local = Book()
        c_local = ApiChecker(index, empty_allow, b_local)
        c_local.prepass(articles_txt)
        for nm, tx in articles_txt:
            c_local.check_file(nm, tx)
        return [f for f in b_local.finding_list if f.rule == "unknown_class"]

    try:
        hits_ext = _run_api_on_blocks([
            ("a.md", '```gdscript\nextends Node\n# class_name FakeFromCommentZ\n```\n'),
            ("b.md", '```gdscript\nvar x: FakeFromCommentZ = null\n```\n'),
        ])
        extra_final_cases.append(("注释里提过的类名在另一文件类型标注仍按未知类报错", len(hits_ext) >= 1, True))
    except Exception:
        extra_final_cases.append(("注释里提过的类名在另一文件类型标注仍按未知类报错", False, True))

    def _cpp_hits(code):
        b_local = Book()
        c_local = ApiChecker(index, empty_allow, b_local)
        c_local.prepass([])
        sc = build_scope([("cpp", code, 1)])
        c_local.check_cpp("cpp_self.md", code, 1, sc)
        return [f for f in b_local.finding_list if f.rule == "unknown_class"]

    try:
        extra_final_cases.append(("C++ // 行注释里的 godot:: 假类名不报 unknown_class",
                                  len(_cpp_hits("// godot::FakeCppInLineComment\nint x = 0;\n")) == 0, True))
        extra_final_cases.append(("C++ /* */ 块注释里的 godot:: 假类名不报 unknown_class",
                                  len(_cpp_hits("/* godot::FakeCppInBlockComment */\nint x = 0;\n")) == 0, True))
        extra_final_cases.append(("C++ 真实代码里的 godot:: 假类名仍报 unknown_class",
                                  len(_cpp_hits("godot::FakeCppRealCodeType z;\n")) >= 1, True))
        extra_final_cases.append(("C++ 行字符串字面量里含 // 不把后续代码误当注释截断",
                                  len(_cpp_hits('const char* u = "http://example"; godot::FakeAfterStringType w;\n')) >= 1, True))
    except Exception:
        extra_final_cases.append(("C++ 注释/字符串剥离自检可执行", False, True))

    def _cs_hits(code):
        b_local = Book()
        c_local = ApiChecker(index, empty_allow, b_local)
        c_local.prepass([])
        sc = build_scope([("csharp", code, 1)])
        c_local.check_csharp("cs_self.md", code, 1, sc)
        return [f for f in b_local.finding_list if f.rule == "unknown_member"]

    try:
        extra_final_cases.append(("C# 注释里调不存在方法不报 unknown_member",
                                  len(_cs_hits("// var l = new DirectionalLight3D();\n// l.NoSuchCsInComment();\nclass P : Node { }\n")) == 0, True))
        extra_final_cases.append(("C# 字符串里调不存在方法文本不泄漏报错",
                                  len(_cs_hits('class P : Node { string s = "l.NoSuchCsInString()"; }\n')) == 0, True))
        extra_final_cases.append(("C# 真实代码调不存在方法仍报 unknown_member",
                                  len(_cs_hits("class P : Node { void M() { var l = new DirectionalLight3D(); l.NoSuchCsRealCode(); } }\n")) >= 1, True))
    except Exception:
        extra_final_cases.append(("C# 注释/字符串剥离自检可执行", False, True))

    def _rules_ok(arg, expected):
        try:
            return parse_rules_arg(arg) == expected
        except Exception:
            return False

    def _rules_raises(arg):
        try:
            parse_rules_arg(arg)
            return False
        except ValueError:
            return True
        except Exception:
            return False

    extra_final_cases.append(("--rules 合法列表解析正确", _rules_ok("api, syntax", {"api", "syntax"}), True))
    extra_final_cases.append(("--rules all 返回全部 5 组规则", _rules_ok("all", {"structure", "syntax", "api", "stats", "perf"}), True))
    extra_final_cases.append(("--rules 拼错规则名抛 ValueError", _rules_raises("not_a_rule"), True))
    extra_final_cases.append(("--rules 空串或空白列表抛 ValueError", _rules_raises("  ,  "), True))
    extra_final_cases.append(("--rules 部分正确部分拼错仍拒绝", _rules_raises("api,not_a_rule"), True))

    # Deferred minors 收口自检（M1/M7/M8）
    def _mc(desc, fn):
        try:
            got = bool(fn())
        except Exception:
            got = False
        extra_final_cases.append(("DeferredMinor: " + desc, got, True))

    def _al_parse_text(txt):
        import tempfile
        fd, p = tempfile.mkstemp(suffix=".txt")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(txt)
            return Allowlist(p)
        finally:
            try:
                os.remove(p)
            except OSError:
                pass

    def _al_bad_raises(txt):
        try:
            _al_parse_text(txt)
            return False
        except ValueError:
            return True
        except Exception:
            return False

    _mc("M1 白名单缺理由列或单列格式错误抛 ValueError 而非静默跳过",
        lambda: _al_bad_raises("unknown_class|Foo@a.md\n") and _al_bad_raises("unknown_class\n"))
    _mc("M1 白名单 token 缺 @文件名 或空文件名抛 ValueError",
        lambda: _al_bad_raises("unknown_class|Foo|理由\n") and _al_bad_raises("unknown_class|Foo@|理由\n"))
    _mc("M1 白名单理由为空或重复键抛 ValueError",
        lambda: _al_bad_raises("unknown_class|Foo@a.md|\n") and _al_bad_raises("unknown_class|Foo@a.md|r1\nunknown_class|Foo@a.md|r2\n"))
    _mc("M1 合法带分组注释的白名单正常解析且带 @file 生效",
        lambda: _al_parse_text("# 注释\n## 分组（1 条）\nunknown_class|Foo@a.md|依据说明\n").allows("unknown_class", "Foo", "a.md"))

    def _m7_fallback_checks():
        from unittest import mock as _m
        probe_rel = ".audit-tmp/m7_fallback_probe_ignored.md"
        probe_abs = os.path.join(ROOT, probe_rel)
        os.makedirs(os.path.dirname(probe_abs), exist_ok=True)
        try:
            with io.open(probe_abs, "w", encoding="utf-8", newline="\n") as f:
                f.write("probe\n")
            with _m.patch.object(sys.modules[__name__], "git_tracked_files", return_value=None):
                b1 = Book()
                check_local_links(b1, "README.md", f"[x]({probe_rel})", tracked=None)
                b2 = Book()
                check_local_links(b2, "README.md", f"[x]({os.path.dirname(probe_rel)})", tracked=None)
                b3 = Book()
                check_local_links(b3, "README.md", "[x](tools/verify_book.py)", tracked=None)
            return len(b1.finding_list) > 0 and len(b2.finding_list) > 0 and len(b3.finding_list) == 0
        finally:
            if os.path.exists(probe_abs):
                os.remove(probe_abs)
    _mc("M7 无 git ls-files 回退时本地存在但被 gitignore 的文件/目录链接仍判死链", _m7_fallback_checks)

    _mc_sb = [("第一卷：A卷", ["01-a.md", "02-b.md"]), ("全书总结", ["68-project-summary.md"])]
    _mc("M8 本卷定位与卷名/篇数一致时不误报",
        lambda: len(_run_struct(lambda b: check_volume_placement(b, "01-a.md", "> **本卷定位**: 第一卷 A卷（2 篇）\n", _mc_sb))) == 0)
    _mc("M8 本卷定位篇数或卷名与侧边栏不符被抓",
        lambda: len(_run_struct(lambda b: check_volume_placement(b, "01-a.md", "> **本卷定位**: 第一卷 A卷（3 篇）\n", _mc_sb))) > 0
        and len(_run_struct(lambda b: check_volume_placement(b, "01-a.md", "> **本卷定位**: 第二卷 B卷（2 篇）\n", _mc_sb))) > 0)
    _mc("M8 第 68 篇本卷定位必须为全书总结",
        lambda: len(_run_struct(lambda b: check_volume_placement(b, "68-project-summary.md", "> **本卷定位**: 全书总结\n", _mc_sb))) == 0
        and len(_run_struct(lambda b: check_volume_placement(b, "68-project-summary.md", "> **本卷定位**: 第八卷 X卷（7 篇）\n", _mc_sb))) > 0)
    _mc("M8 Godot 版本粗体尾注符合基线格式不误报且附录跳过",
        lambda: len(_run_struct(lambda b: check_version_footer_format(b, "02-b.md", "## 延伸阅读\n- x\n\n**Godot 版本**: 4.x（基线 4.7.2；本文涉及的版本差异已在行内标注）\n"))) == 0
        and len(_run_struct(lambda b: check_version_footer_format(b, "appendix-a-glossary.md", "无尾注"))) == 0)
    _mc("M8 Godot 版本只有文字提及、非粗体、旧短格式或错基线均被抓",
        lambda: all(len(_run_struct(lambda b, t=t: check_version_footer_format(b, "02-b.md", t))) > 0 for t in (
            "## 延伸阅读\nGodot 版本相关说明\n",
            "## 延伸阅读\nGodot 版本: 4.x（基线 4.7.2；说明）\n",
            "## 延伸阅读\n**Godot 版本**: 4.x\n",
            "## 延伸阅读\n**Godot 版本**: 4.x（基线 4.3；说明）\n",
        )))

    _h1_map = {"articles/02-b.md": "第 2 篇：场景树架构"}
    _trk = {"articles/01-a.md", "articles/02-b.md", "tools/verify_book.py"}
    _mc("M8 本地文章链接文字《...》与目标 H1 相符不误报",
        lambda: len(_run_struct(lambda b: check_local_links(b, "articles/01-a.md", "[《场景树架构》](02-b.md) [《第 2 篇：场景树架构》](02-b.md)", tracked=_trk, h1_by_file=_h1_map))) == 0)
    _mc("M8 本地文章链接文字《...》与目标 H1 不符被抓",
        lambda: len(_run_struct(lambda b: check_local_links(b, "articles/01-a.md", "[《另一本书名》](02-b.md)", tracked=_trk, h1_by_file=_h1_map))) > 0)
    _mc("M8 外部链接或非文章文件链接的书名号文字不强行比对 H1",
        lambda: len(_run_struct(lambda b: check_local_links(b, "articles/01-a.md", "[《外部书名》](https://example.com/x) [《工具脚本》](../tools/verify_book.py)", tracked=_trk, h1_by_file=_h1_map))) == 0)

    # Boundary 推进自检：Signal.emit / emit_signal 参数个数与字面量类型静态核对
    def _sig_hits(blocks_txt):
        b_s = Book()
        c_s = ApiChecker(index, empty_allow, b_s)
        c_s.prepass(blocks_txt)
        for nm_s, tx_s in blocks_txt:
            c_s.check_file(nm_s, tx_s)
        return [f for f in b_s.finding_list if f.rule == "signal_emit"]

    def _sc(desc, fn):
        try:
            got = bool(fn())
        except Exception:
            got = False
        extra_final_cases.append(("SignalEmit: " + desc, got, True))

    _sc("parse_custom_signal_defs 解析类型与默认参数及无参信号",
        lambda: (lambda d: d.get("a") == [("int", False), ("String", True)] and d.get("b") == [])(
            parse_custom_signal_defs('signal a(x: int, s: String = "v")\nsignal b\n')))

    _sc("自定义信号正确参数调用不误报（含字符串实参防清空误判）",
        lambda: len(_sig_hits([("s.md", "```gdscript\nextends Node\nsignal hit(d: int)\nsignal st(s: String)\nfunc _ready():\n    hit.emit(5)\n    st.emit(\"connecting\")\n```\n")])) == 0)

    _sc("自定义信号 .emit 少参与多参均被抓",
        lambda: len(_sig_hits([("s.md", "```gdscript\nextends Node\nsignal hit(d: int)\nfunc f():\n    hit.emit()\n    hit.emit(1, 2)\n```\n")])) == 2)

    _sc("自定义信号 .emit 字符串字面量传给 int 参数判类型冲突",
        lambda: len(_sig_hits([("s.md", "```gdscript\nextends Node\nsignal hit(d: int)\nfunc f():\n    hit.emit(\"abc\")\n```\n")])) >= 1)

    _sc("带默认参数的信号按最小/最大实参范围判定",
        lambda: len(_sig_hits([("s.md", "```gdscript\nextends Node\nsignal mv(a: int, b: int = 2)\nfunc f():\n    mv.emit(1)\n    mv.emit(1, 3)\n    mv.emit()\n```\n")])) == 1)

    _sc("emit_signal 首参字面量信号名按签名核对个数",
        lambda: len(_sig_hits([("s.md", "```gdscript\nextends Node\nsignal hit(d: int)\nfunc f():\n    emit_signal(\"hit\", 5)\n    emit_signal(\"hit\")\n```\n")])) == 1)

    _sc("内置信号 timeout 无参数签名可静态核对（传 1 参报错、0 参合法）",
        lambda: len(_sig_hits([("s.md", "```gdscript\nextends Node\nfunc f():\n    var t := Timer.new()\n    t.timeout.emit(1)\n    t.timeout.emit()\n```\n")])) == 1)

    _sc("自定义 class_name 实例信号的 obj.sig.emit 参数个数可核对",
        lambda: len(_sig_hits([
            ("a.md", "```gdscript\nclass_name SigOwnerClsZ\nextends Node\nsignal took(n: int)\n```\n"),
            ("b.md", "```gdscript\nextends Node\nfunc f():\n    var o := SigOwnerClsZ.new()\n    o.took.emit(1, 2)\n    o.took.emit(3)\n```\n"),
        ])) == 1)

    _sc("无法确定签名的接收者 .emit 不乱报（精度保护）",
        lambda: len(_sig_hits([("s.md", "```gdscript\nextends Node\nfunc f():\n    unknown_obj.sig_x.emit(1, 2)\n```\n")])) == 0)

    for desc, got, exp in extra_final_cases:
        if got == exp:
            print("[ ok ] " + desc)
        else:
            print("[FAIL] Final 自检: " + desc)
            failures += 1

    total_checks = len(SELFTEST_CASES) + len(extra_cases) + len(extra_ml) + len(allow_cases) + len(syntax_self_cases) + len(struct_self_cases) + len(stats_self_cases) + len(t9_self_cases) + len(extra_final_cases)

    print(f"\n自检: {total_checks - failures}/{total_checks} 通过")
    return 1 if failures else 0


VALID_RULES = frozenset({"structure", "syntax", "api", "stats", "perf"})


def parse_rules_arg(arg: str) -> set:
    if not isinstance(arg, str):
        raise ValueError("--rules 参数必须是字符串")
    if arg.strip() == "all":
        return set(VALID_RULES)
    parts = [p.strip() for p in arg.split(",") if p.strip()]
    if not parts:
        raise ValueError("--rules 不能为空（可选 all 或 structure,syntax,api,stats,perf 的逗号分隔组合）")
    unknown = sorted(set(parts) - VALID_RULES)
    if unknown:
        raise ValueError(f"--rules 含未知规则组 {unknown}（可选 all 或 {sorted(VALID_RULES)}）")
    return set(parts)


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rules", default="all",
                    help="逗号分隔: structure,syntax,api,stats,perf")
    ap.add_argument("--selftest", action="store_true", help="只跑判据自检")
    ap.add_argument("--report", default="", help="把结果写入文件")
    ap.add_argument("--strict", action="store_true", help="warning 也算失败（error 或 warning 非 0 即返回退出码 1）")
    ap.add_argument("--update-stats", action="store_true",
                    help="把实测统计写回 README/_cover/68 与自报字数尾注后退出（默认门禁只读不写）")
    args = ap.parse_args()

    if args.update_stats:
        arts_u = read_articles(ARTICLES)
        st_u = compute_stats(arts_u)
        sb_u = os.path.join(ROOT, "_sidebar.md")
        sg_u = parse_sidebar(io.open(sb_u, encoding="utf-8").read())[1] if os.path.exists(sb_u) else []
        changed_u = update_stats_files(st_u, arts_u, sg_u)
        print("统计读数已同步：" + ("、".join(changed_u) if changed_u else "无需修改（已是最新）"))
        return 0

    if not os.path.exists(INDEX_PATH):
        print(f"缺少类参考索引: {INDEX_PATH}", file=sys.stderr)
        return 2
    index = ApiIndex(INDEX_PATH)
    allow = Allowlist(ALLOW_PATH)

    if args.selftest:
        return run_selftest(index, allow)

    try:
        rules = parse_rules_arg(args.rules)
    except ValueError as exc:
        print(f"--rules 参数错误：{exc}", file=sys.stderr)
        return 2
    articles = read_articles(ARTICLES)
    book = Book()
    stats = None

    if "structure" in rules:
        rule_structure(book, articles)
    if "syntax" in rules:
        rule_syntax(book, articles, index)
    if "api" in rules:
        checker = ApiChecker(index, allow, book)
        checker.prepass(articles)
        for name, text in articles:
            checker.check_file(name, text)
    if "stats" in rules:
        stats = rule_stats(book, articles)
    if "perf" in rules:
        rule_perf(book, articles)

    errors = [f for f in book.finding_list if f.severity == "error"]
    warnings = [f for f in book.finding_list if f.severity == "warning"]

    lines = []
    lines.append("=" * 68)
    lines.append(f"书稿门禁报告  (Godot 类参考基线 {index.version})")
    lines.append("=" * 68)
    if stats:
        lines.append(
            f"实测: {stats['articles']} 篇 / 正文 {stats['cjk']} 汉字 / "
            f"代码 {stats['code_lines']} 行 / 围栏 {stats['blocks']} 个 / "
            f"框图 {stats['ascii_box']} / 表格 {stats['tables']}"
        )
    lines.append(f"结果: error {len(errors)} 条, warning {len(warnings)} 条")
    lines.append("")
    for sev, items in (("ERROR", errors), ("WARN", warnings)):
        if not items:
            continue
        lines.append(f"--- {sev} ({len(items)}) ---")
        by_file = {}
        for f in items:
            by_file.setdefault(f.file, []).append(f)
        for fname in sorted(by_file):
            lines.append(f"  {fname}")
            for f in by_file[fname][:60]:
                lines.append(f"    L{f.line:<5} [{f.rule}] {f.message}")
            if len(by_file[fname]) > 60:
                lines.append(f"    ... 其余 {len(by_file[fname])-60} 条省略")
    out = "\n".join(lines)
    print(out)
    if args.report:
        with io.open(args.report, "w", encoding="utf-8", newline="\n") as f:
            f.write(out + "\n")

    if errors:
        return 1
    if args.strict and warnings:
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        sys.exit(2)
