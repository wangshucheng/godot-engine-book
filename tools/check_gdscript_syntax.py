#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""书稿引擎侧真实编译检查工具（Godot 4.7.2 基线）。

默认（不带任何模式选择参数）只检查「脚本级 GDScript 块」：含列 0 的 `extends` 或 `class_name`
的 ```gdscript 围栏。先把全库顶层 class_name 写入临时工程并用 `--import` 生成全局类缓存，
再对每个脚本级块执行 `godot --headless --check-only --script res://...`：
  - 判据同时看 returncode == 0 与输出无 SCRIPT ERROR / Parse Error / Compile Error / ERROR: 行
  - 临时目录用 tempfile.TemporaryDirectory() 自动清理
  - --strict 时任一失败即返回退出码 1；缺 Godot 二进制等导致无法执行返回 2（绝不静默假绿）

可选模式（可任意组合；显式给出任意模式参数后按给定模式执行）：
  --script-blocks   脚本级 GDScript 块 --check-only（CI 阻断主项）
  --wrap-fragments  非脚本级教学片段按确定性规则包装后试编译（报告口径见下）
  --shader-check    GDShader 逐着色器编译检查（--headless 下赋给 ShaderMaterial 触发
                    Godot ShaderLanguage 语法与语义编译；注意退出码在 shader 失败时仍可能为 0，
                    因此必须扫描输出里的 SHADER ERROR / Shader compilation failed 标志。
                    若传 --rendering-driver vulkan|opengl3|d3d12 则去掉 --headless 改在离屏窗口
                    真实渲染后端编译，适合有 GPU 的本机做额外 RHI 后端验证）
  --cpp-headers     校验代码块里所有 #include <godot_cpp/...> 是否存在于官方头文件清单
                    （tools/godot_cpp_headers_4.7.txt = git 静态头 + 官方生成规则完整集合）
  --cs-check        对非 Unity 的完整 C# 类块逐块建独立 Godot.NET.Sdk 工程执行 `dotnet build`
                    （TreatWarningsAsErrors=true；纯教学语句片段与 Unity 对照代码不计入编译数）

用法示例：
  python tools/check_gdscript_syntax.py --selftest
  python tools/check_gdscript_syntax.py --godot /path/to/godot --strict
  python tools/check_gdscript_syntax.py --godot /path/to/godot --script-blocks --shader-check --cpp-headers --strict
  python tools/check_gdscript_syntax.py --cs-check --strict
  python tools/check_gdscript_syntax.py --godot /path/to/godot --wrap-fragments   # 片段包装统计（不加 --strict 只报告）
"""
from __future__ import annotations

import argparse
import concurrent.futures
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ARTICLES_DIR = os.path.join(ROOT, "articles")
DEFAULT_CPP_HEADER_LIST = os.path.join(ROOT, "tools", "godot_cpp_headers_4.7.txt")

sys.path.insert(0, os.path.join(ROOT, "tools"))
from verify_book import split_blocks, strip_code  # noqa: E402

BASELINE_VERSION = "4.7.2"
CS_SDK_VERSION = "4.7.2"

GD_ERROR_MARKERS = ("SCRIPT ERROR", "Parse Error", "Compile Error", "ERROR:")
SHADER_ERROR_MARKERS = (
    "SHADER ERROR", "Shader compilation failed", "SHADER_LOAD_NULL", "SCRIPT ERROR",
)


# --------------------------------------------------------------------------- #
# 纯函数：块解析、分类、包装与判据（供 --selftest 与主流程共用）
# --------------------------------------------------------------------------- #
def is_script_level(code: str) -> bool:
    """列 0 处有 extends 或 class_name 即为脚本级块（缩进的内层类 extends 不算）。"""
    clean = strip_code(code)
    for raw in clean.split("\n"):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw[0] in " \t":
            continue
        st = raw.strip()
        if re.match(r"^extends(?:\s|$)", st) or re.match(r"^class_name\s+[A-Za-z_]\w*", st):
            return True
    return False


def top_class_name(code: str) -> str:
    clean = strip_code(code)
    m = re.search(r"^class_name\s+([A-Za-z_]\w*)", clean, re.M)
    return m.group(1) if m else ""


def load_articles(articles_dir: str = ARTICLES_DIR):
    out = []
    for fn in sorted(os.listdir(articles_dir)):
        if fn.endswith(".md"):
            with io.open(os.path.join(articles_dir, fn), encoding="utf-8", newline="") as f:
                out.append((fn, f.read().replace("\r\n", "\n")))
    return out


def collect_gdscript_blocks(articles=None, articles_dir: str = ARTICLES_DIR):
    """返回 [{file, line, code, script_level, class_name}]，行号取围栏起始行号（1-based）。"""
    if articles is None:
        articles = load_articles(articles_dir)
    out = []
    for fn, text in articles:
        for lang, code, start in split_blocks(text):
            if lang == "gdscript":
                out.append({
                    "file": fn,
                    "line": start,
                    "code": code,
                    "script_level": is_script_level(code),
                    "class_name": top_class_name(code),
                })
    return out


def strip_class_name_line(code: str) -> str:
    out = []
    done = False
    for raw in code.split("\n"):
        if not done and re.match(r"^class_name(?:[ \t]+|$)", raw):
            done = True
            continue
        out.append(raw)
    return "\n".join(out)


def wrap_fragment(code: str):
    """确定性包装非脚本级片段，返回 (wrap_kind, wrapped_code)。

    - 首条非空代码语句是 var/const/func/signal/enum/class/@注解 等类体声明 → 包在 `extends Node` 类体下；
    - 其余（for/if/表达式语句等）视为函数体语句 → 包进 `extends Node` 的 `func _fragment_check() -> void:` 内。
    片段若引用同篇其它片段才定义的变量/函数，包装本身不会替它们编造实现，失败会如实计入报告。
    """
    clean_lines = strip_code(code).split("\n")
    first = next((l.strip() for l in clean_lines if l.strip()), "")
    is_class_body = bool(re.match(r"^(?:var\b|const\b|func\b|static\b|signal\b|enum\b|class\b|@\w+)", first))
    if is_class_body:
        return "class", "extends Node\n\n" + code.strip("\n") + "\n"
    body_lines = [("    " + ln) if ln.strip() else "" for ln in code.strip("\n").split("\n")]
    wrapped = "extends Node\n\nfunc _fragment_check() -> void:\n" + "\n".join(body_lines) + "\n"
    return "func", wrapped


def has_gdscript_errors(returncode: int, output: str) -> bool:
    if returncode != 0:
        return True
    for ln in output.split("\n"):
        if any(m in ln for m in GD_ERROR_MARKERS):
            return True
    return False


def has_shader_errors(returncode: int, output: str) -> bool:
    if returncode != 0:
        return True
    for ln in output.split("\n"):
        if any(m in ln for m in SHADER_ERROR_MARKERS):
            return True
    return False


def is_gdshader_source(code: str) -> bool:
    """剥离 // 注释后存在正式的 `shader_type <类型>;` 语句才算 GDShader。"""
    no_comment = re.sub(r"//[^\n]*", "", code)
    return re.search(r"(?m)^\s*shader_type\s+[a-z_]+\s*;", no_comment) is not None


def extract_gdshader_sources(articles=None, articles_dir: str = ARTICLES_DIR):
    """收集独立 glsl/gdshader 围栏与 gdscript 三引号字符串里含 shader_type 的 GDShader 源码。"""
    if articles is None:
        articles = load_articles(articles_dir)
    out = []
    for fn, text in articles:
        for lang, code, start in split_blocks(text):
            if lang in ("glsl", "gdshader", "shader") and is_gdshader_source(code):
                out.append({"file": fn, "line": start + 1, "origin": "fence:" + lang, "code": code})
            elif lang == "gdscript":
                for m in re.finditer(r'"""(.*?)"""', code, re.S):
                    body = m.group(1).strip("\n")
                    if is_gdshader_source(body):
                        rel_line = code[:m.start()].count("\n") + 1
                        out.append({
                            "file": fn,
                            "line": start + rel_line,
                            "origin": "inline_string",
                            "code": body,
                        })
    return out


def strip_c_comments(code: str) -> str:
    """剥除 C/C++ 的 // 与 /* */ 注释（保留字符串/字符字面量内容与所有换行、字符位置）。"""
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
        elif ch in ('"', "'"):
            q = ch
            out.append(ch)
            i += 1
            while i < n:
                if code[i] == "\\" and i + 1 < n:
                    out.append(code[i])
                    out.append(code[i + 1] if code[i + 1] != "\n" else "\n")
                    i += 2
                    continue
                out.append(code[i])
                i += 1
                if code[i - 1] == q:
                    break
        else:
            out.append(ch)
            i += 1
    return "".join(out)


CPP_INC_RE = re.compile(r'(?m)^[ \t]*#[ \t]*include[ \t]*[<"](godot_cpp/[^>"]+)[>"]')


def find_bad_cpp_includes(code: str, valid_headers: set, filename: str = "?", fence_start: int = 1):
    """返回 [(line_no, include_path)]，只检查 godot_cpp/ 前缀；先剥注释、只认行首预处理 include。"""
    bad = []
    clean = strip_c_comments(code)
    for m in CPP_INC_RE.finditer(clean):
        inc = m.group(1)
        if inc not in valid_headers:
            line_no = fence_start + 1 + code[:m.start()].count("\n")
            bad.append((line_no, inc))
    return bad


def strip_csharp_code(code: str) -> str:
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
        elif ch == '"':
            out.append(" ")
            i += 1
            while i < n:
                if code[i] == "\\":
                    out.append(" ")
                    if i + 1 < n and code[i + 1] != "\n":
                        out.append(" ")
                    elif i + 1 < n:
                        out.append("\n")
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
                    out.extend("  ")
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


def _is_unity_clean(clean: str) -> bool:
    return bool(re.search(r"\busing\s+UnityEngine(?:\.[A-Za-z0-9_]+)*\s*;", clean)
                or re.search(r":\s*[A-Za-z0-9_.]*MonoBehaviour\b", clean))


def is_unity_cs_block(code: str) -> bool:
    return _is_unity_clean(strip_csharp_code(code))


def _is_unity_api_fragment(clean: str) -> bool:
    return bool(re.search(r"\bGameObject\b|\bGraphicsSettings\b|\bUniversalRenderPipeline\b|\bDebug\.Log\b|\bMonoBehaviour\b", clean))


def classify_cs_blocks(articles=None, articles_dir: str = ARTICLES_DIR):
    if articles is None:
        articles = load_articles(articles_dir)
    total = 0
    unity = 0
    unity_frag = 0
    nonclass = 0
    selected = []
    for fn, text in articles:
        for lang, code, start in split_blocks(text):
            if lang not in ("csharp", "cs"):
                continue
            total += 1
            clean = strip_csharp_code(code)
            if _is_unity_clean(clean):
                unity += 1
            elif _is_unity_api_fragment(clean):
                unity_frag += 1
            elif not re.search(r"\bclass\s+[A-Za-z_]\w*", clean):
                nonclass += 1
            else:
                selected.append({"file": fn, "line": start + 1, "code": code})
    return {"total": total, "unity": unity, "unity_frag": unity_frag,
            "nonclass": nonclass, "selected": selected}


def strict_empty_guard_fails(strict: bool, count: int) -> bool:
    return bool(strict and count == 0)


def judge_signal_runtime_case(expect_ok: bool, rc: int, out: str) -> bool:
    if expect_ok:
        return rc == 0 and "SIG_CALLBACK_OK" in out and "ERROR:" not in out
    return ("Error calling from signal" in out or "non-existing signal" in out) and "SIG_CALLBACK_OK" not in out


def judge_shader_rhi_output(rc: int, out: str) -> bool:
    if rc != 0 or "FRAME_DONE" not in out or "RHI_DEVICE_FALLBACK" in out or "SHADER_LOAD_NULL" in out:
        return False
    if not re.search(r"(?m)^RHI_DEVICE=\S[^\n]*$", out):
        return False
    if has_shader_errors(rc, out) or "SCRIPT ERROR" in out or "ERROR:" in out:
        return False
    return True


def parse_cs_syntax_summary(out: str):
    m = re.search(r"CS_SYNTAX_SUMMARY\s+total=(\d+)\s+bad=(\d+)", out or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def _collect_all_cs_blocks(articles_dir: str):
    out = []
    for fn, text in load_articles(articles_dir):
        for lang, code, start in split_blocks(text):
            if lang in ("csharp", "cs"):
                out.append({"file": fn, "line": start + 1, "code": code})
    return out


def load_cpp_header_set(path: str = DEFAULT_CPP_HEADER_LIST) -> set:
    headers = set()
    with io.open(path, encoding="utf-8") as f:
        for ln in f:
            s = ln.strip()
            if s and not s.startswith("#"):
                headers.add(s)
    return headers


# --------------------------------------------------------------------------- #
# 真实引擎 / 编译器调用
# --------------------------------------------------------------------------- #
def find_godot_binary(explicit: str = "") -> str:
    cand = explicit or os.environ.get("GODOT_BIN", "")
    if cand and os.path.isfile(cand):
        return cand
    for name in ("godot", "godot4", f"godot-{BASELINE_VERSION}"):
        found = shutil.which(name)
        if found:
            return found
    return ""


def _write_text(path: str, content: str):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with io.open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)


def _run_cmd(cmd: list, timeout: int = 120):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
        return r.returncode, (r.stdout or "") + "\n" + (r.stderr or ""), False
    except subprocess.TimeoutExpired as exc:
        out = ((exc.stdout or "") if isinstance(exc.stdout, str) else "") + "\n[TIMEOUT]"
        return -1, out, True


def _build_gd_project(proj_dir: str, blocks: list):
    _write_text(os.path.join(proj_dir, "project.godot"),
                'config_version=5\n\n[application]\nconfig/name="BookScriptCheck"\n')
    os.makedirs(os.path.join(proj_dir, "classes"), exist_ok=True)
    os.makedirs(os.path.join(proj_dir, "blocks"), exist_ok=True)

    cn_first = {}
    for idx, b in enumerate(blocks):
        b["_idx"] = idx
        if b["script_level"] and b["class_name"] and b["class_name"] not in cn_first:
            cn_first[b["class_name"]] = idx
            _write_text(os.path.join(proj_dir, f"classes/{b['class_name']}.gd"), b["code"].strip("\n") + "\n")

    return cn_first


def _check_one_script(godot: str, proj_dir: str, rel: str, timeout: int = 60):
    rc, out, timed_out = _run_cmd(
        [godot, "--headless", "--path", proj_dir, "--check-only", "--script", "res://" + rel],
        timeout=timeout,
    )
    if timed_out:
        return False, ["检查超时（60s）"]
    err_lines = [l for l in out.split("\n") if any(m in l for m in GD_ERROR_MARKERS)]
    return (not has_gdscript_errors(rc, out)), err_lines[:12]


def class_name_conflict_results(script_blocks: list) -> list:
    """检测脚本级块之间重复的非空 class_name：首个保留正常编译，后续重复块直接判失败并指明首个位置。"""
    first_seen = {}
    out = []
    for b in script_blocks:
        cn = b.get("class_name") or ""
        if not cn:
            continue
        if cn in first_seen:
            fb = first_seen[cn]
            out.append({
                "file": b["file"], "line": b["line"], "ok": False,
                "errors": [f"重复的全局 class_name '{cn}'（与 {fb['file']}:{fb['line']} 冲突）"],
                "extra": "class_name_conflict",
            })
        else:
            first_seen[cn] = b
    return out


def run_gdscript_checks(godot: str, blocks: list, do_scripts: bool, do_fragments: bool, jobs: int):
    """在单个自动清理的临时工程里执行所选 GDScript 检查，返回 (script_res, fragment_res)。"""
    with tempfile.TemporaryDirectory(prefix="godot_gd_check_") as tmp:
        proj_dir = os.path.join(tmp, "proj")
        cn_first = _build_gd_project(proj_dir, blocks)

        script_blocks = [b for b in blocks if b["script_level"]]
        conflicts = class_name_conflict_results(script_blocks) if do_scripts else []
        conflict_keys = {(r["file"], r["line"]) for r in conflicts}
        script_targets = []
        if do_scripts:
            for b in script_blocks:
                if (b["file"], b["line"]) in conflict_keys:
                    continue
                cn = b["class_name"]
                if cn and cn_first.get(cn) == b["_idx"]:
                    rel = f"classes/{cn}.gd"
                else:
                    rel = f"blocks/sl_{b['_idx']}.gd"
                    _write_text(os.path.join(proj_dir, rel),
                                strip_class_name_line(b["code"]).strip("\n") + "\n")
                script_targets.append((b, rel))

        fragment_targets = []
        if do_fragments:
            for b in blocks:
                if b["script_level"]:
                    continue
                kind, wrapped = wrap_fragment(b["code"])
                b["_wrap_kind"] = kind
                rel = f"blocks/fr_{b['_idx']}.gd"
                _write_text(os.path.join(proj_dir, rel), wrapped)
                fragment_targets.append((b, rel))

        # 生成全局脚本类缓存，跨块 class_name 引用才能解析
        rc_imp, out_imp, timed_out_imp = _run_cmd(
            [godot, "--headless", "--path", proj_dir, "--import"], timeout=300
        )
        if timed_out_imp or rc_imp != 0:
            print(f"godot --import 首次未成功（rc={rc_imp}，timeout={timed_out_imp}），重试一次…", file=sys.stderr)
            rc_imp, out_imp, timed_out_imp = _run_cmd(
                [godot, "--headless", "--path", proj_dir, "--import"], timeout=300
            )
        if timed_out_imp:
            raise RuntimeError("godot --import 生成类缓存超时（重试后仍超时）")
        if rc_imp != 0:
            raise RuntimeError(f"godot --import 返回非零退出码（rc={rc_imp}）：\n{out_imp[-1000:]}")
        cache_file = os.path.join(proj_dir, ".godot", "global_script_class_cache.cfg")
        if not os.path.isfile(cache_file):
            raise RuntimeError(f"godot --import 未生成全局类缓存（rc={rc_imp}）：\n{out_imp[-1000:]}")

        def run_batch(targets):
            results = []
            with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as ex:
                fut_map = {ex.submit(_check_one_script, godot, proj_dir, rel): (b, rel) for b, rel in targets}
                for fut in concurrent.futures.as_completed(fut_map):
                    b, rel = fut_map[fut]
                    ok, errs = fut.result()
                    results.append({"file": b["file"], "line": b["line"], "ok": ok, "errors": errs,
                                    "extra": b.get("_wrap_kind", "")})
            results.sort(key=lambda r: (r["file"], r["line"]))
            return results

        script_res = sorted((run_batch(script_targets) if script_targets else []) + conflicts, key=lambda r: (r["file"], r["line"]))
        frag_res = run_batch(fragment_targets) if fragment_targets else []
        return script_res, frag_res


def is_backend_unsupported_shader(code: str, rendering_driver: str) -> bool:
    """引擎特定渲染后端本身不支持某 shader_type 时的精确识别（目前仅 GLES3/OpenGL3 不支持 compute 与 fog）。"""
    if rendering_driver != "opengl3":
        return False
    no_line_comment = re.sub(r"//[^\n]*", "", code)
    m = re.search(r"(?m)^\s*shader_type\s+([a-z_]+)\s*;", no_line_comment)
    return bool(m and m.group(1) in ("compute", "fog"))


def run_shader_checks(godot: str, sources: list, jobs: int, rendering_driver: str = ""):
    runner_rhi = (
        'extends SceneTree\n'
        'func _init() -> void:\n'
        '\tvar args := OS.get_cmdline_user_args()\n'
        '\tvar ad := RenderingServer.get_video_adapter_name()\n'
        '\tvar dr := RenderingServer.get_current_rendering_driver_name()\n'
        '\tprint("RHI_DEVICE=", ad)\n'
        '\tprint("RHI_DRIVER=", dr)\n'
        '\tif ad.strip_edges() == "" or (args.size() > 1 and dr != args[1]):\n'
        '\t\tprint("RHI_DEVICE_FALLBACK")\n'
        '\t\tquit(4)\n'
        '\t\treturn\n'
        '\tif args.is_empty():\n'
        '\t\tquit(2)\n'
        '\t\treturn\n'
        '\tvar sh := load(args[0]) as Shader\n'
        '\tif sh == null:\n'
        '\t\tprint("SHADER_LOAD_NULL")\n'
        '\t\tquit(3)\n'
        '\t\treturn\n'
        '\tvar mat := ShaderMaterial.new()\n'
        '\tmat.shader = sh\n'
        '\tvar mi := MeshInstance3D.new()\n'
        '\tvar qm := QuadMesh.new()\n'
        '\tmi.mesh = qm\n'
        '\tmi.material_override = mat\n'
        '\troot.add_child(mi)\n'
        '\tfor _i in range(4):\n'
        '\t\tawait process_frame\n'
        '\tprint("FRAME_DONE")\n'
        '\tquit(0)\n')
    runner_headless = (
        'extends SceneTree\n'
        'func _init() -> void:\n'
        '\tvar args := OS.get_cmdline_user_args()\n'
        '\tif args.is_empty():\n'
        '\t\tquit(2)\n'
        '\t\treturn\n'
        '\tvar sh := load(args[0]) as Shader\n'
        '\tif sh == null:\n'
        '\t\tprint("SHADER_LOAD_NULL")\n'
        '\t\tquit(3)\n'
        '\t\treturn\n'
        '\tvar mat := ShaderMaterial.new()\n'
        '\tmat.shader = sh\n'
        '\tfor _i in range(3):\n'
        '\t\tawait process_frame\n'
        '\tquit(0)\n')

    with tempfile.TemporaryDirectory(prefix="godot_shader_check_") as tmp:
        shared_proj = os.path.join(tmp, "proj")
        os.makedirs(os.path.join(shared_proj, "shaders"), exist_ok=True)
        _write_text(os.path.join(shared_proj, "project.godot"),
                    'config_version=5\n\n[application]\nconfig/name="ShaderCheck"\n')
        _write_text(os.path.join(shared_proj, "runner.gd"), runner_rhi if rendering_driver else runner_headless)

        jobs_def = []
        for i, s in enumerate(sources):
            if rendering_driver:
                pdir = os.path.join(tmp, f"task_{i}")
                os.makedirs(os.path.join(pdir, "shaders"), exist_ok=True)
                _write_text(os.path.join(pdir, "project.godot"),
                            f'config_version=5\n\n[application]\nconfig/name="ShaderCheck{i}"\n')
                _write_text(os.path.join(pdir, "runner.gd"), runner_rhi)
                _write_text(os.path.join(pdir, "shaders", "s.gdshader"), s["code"].strip("\n") + "\n")
                jobs_def.append((s, pdir, "res://shaders/s.gdshader"))
            else:
                rel = f"res://shaders/s_{i}.gdshader"
                _write_text(os.path.join(shared_proj, f"shaders/s_{i}.gdshader"), s["code"].strip("\n") + "\n")
                jobs_def.append((s, shared_proj, rel))

        def check_one(job_tuple):
            s, pdir, rel = job_tuple
            if rendering_driver and is_backend_unsupported_shader(s["code"], rendering_driver):
                return {"file": s["file"], "line": s["line"], "origin": s["origin"], "ok": False,
                        "skipped": True, "adapter": "", "errors": []}
            if rendering_driver:
                cmd = [godot, "--rendering-driver", rendering_driver, "--position", "-32000,-32000",
                       "--resolution", "64x64", "--audio-driver", "Dummy",
                       "--path", pdir, "--script", "res://runner.gd", "--", rel, rendering_driver]
                rc, out, timed_out = _run_cmd(cmd, timeout=120)
                if timed_out:
                    return {"file": s["file"], "line": s["line"], "origin": s["origin"], "ok": False,
                            "adapter": "", "errors": ["真实 RHI 着色器检查超时"]}
                err_lines = [l for l in out.split("\n") if any(m in l for m in SHADER_ERROR_MARKERS)
                             or "RHI_DEVICE_FALLBACK" in l or "SCRIPT ERROR" in l]
                ok = judge_shader_rhi_output(rc, out)
                ad_line = next((l.split("=", 1)[1].strip() for l in out.split("\n") if l.startswith("RHI_DEVICE=")), "")
                if not ok and not err_lines:
                    err_lines = [l for l in out.split("\n") if l.strip()][-6:]
                return {"file": s["file"], "line": s["line"], "origin": s["origin"], "ok": ok,
                        "adapter": ad_line, "errors": err_lines[:12]}
            cmd = [godot, "--headless", "--path", pdir, "--script", "res://runner.gd", "--", rel]
            rc, out, timed_out = _run_cmd(cmd, timeout=90)
            if timed_out:
                return {"file": s["file"], "line": s["line"], "origin": s["origin"], "ok": False,
                        "adapter": "", "errors": ["着色器检查超时"]}
            err_lines = [l for l in out.split("\n") if any(m in l for m in SHADER_ERROR_MARKERS)]
            ok = (not has_shader_errors(rc, out)) and "SHADER_LOAD_NULL" not in out
            return {"file": s["file"], "line": s["line"], "origin": s["origin"], "ok": ok,
                    "adapter": "", "errors": err_lines[:12] or (["returncode=" + str(rc)] if rc != 0 else [])}

        with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as ex:
            results = list(ex.map(check_one, jobs_def))
        results.sort(key=lambda r: (r["file"], r["line"]))
        return results


def run_cpp_header_check(header_list_path: str, articles_dir: str = ARTICLES_DIR):
    valid = load_cpp_header_set(header_list_path)
    if not valid:
        raise RuntimeError(f"C++ 头文件清单为空或不存在：{header_list_path}")
    total_incs = 0
    bad_items = []
    for fn, text in load_articles(articles_dir):
        for lang, code, start in split_blocks(text):
            clean_code = strip_c_comments(code)
            if "godot_cpp/" not in clean_code:
                continue
            total_incs += len(CPP_INC_RE.findall(clean_code))
            for ln, inc in find_bad_cpp_includes(code, valid, fn, start):
                bad_items.append({"file": fn, "line": ln, "include": inc})
    distinct_bad = sorted({b["include"] for b in bad_items})
    return {
        "valid_headers_in_set": len(valid),
        "total_includes": total_incs,
        "bad_count": len(bad_items),
        "distinct_bad": distinct_bad,
        "items": bad_items,
    }


def run_signal_runtime_checks(godot: str):
    """在真实 Godot 中逐探针运行信号发射，验证正确投递与运行期错误文本（回调参数错进程 rc 常为 0）。"""
    cases_spec = [
        ("signal.emit 正确单实参投递", "hit.emit(5)", True),
        ("signal.emit 正确双实参投递", 'pair2.emit(3, "hi")', True),
        ("emit_signal 正确实参投递", 'emit_signal("hit", 7)', True),
        (".emit 少参触发运行期报错", "hit.emit()", False),
        (".emit 多参触发运行期报错", "hit.emit(1, 2)", False),
        (".emit 错误类型触发转换报错", 'hit.emit("abc")', False),
        ("emit_signal 少参触发运行期报错", 'emit_signal("hit")', False),
        ("emit_signal 不存在信号触发运行期报错", 'emit_signal("no_such_sig_xyz")', False),
    ]
    with tempfile.TemporaryDirectory(prefix="godot_sig_runtime_") as tmp:
        _write_text(os.path.join(tmp, "project.godot"),
                    'config_version=5\n\n[application]\nconfig/name="SigRuntimeCheck"\n')
        results = []
        for i, (label, body, expect_ok) in enumerate(cases_spec):
            rel = f"probe_{i}.gd"
            script_txt = (
                'extends SceneTree\n'
                'signal hit(damage: int)\n'
                'signal pair2(a: int, b: String)\n'
                'func _init() -> void:\n'
                '\thit.connect(_on_hit)\n'
                '\tpair2.connect(_on_pair)\n'
                '\t' + body + '\n'
                '\tquit(0)\n'
                'func _on_hit(d: int) -> void:\n'
                '\tprint("SIG_CALLBACK_OK hit ", d)\n'
                'func _on_pair(a: int, b: String) -> void:\n'
                '\tprint("SIG_CALLBACK_OK pair ", a, " ", b)\n')
            _write_text(os.path.join(tmp, rel), script_txt)
            rc, out, timed_out = _run_cmd(
                [godot, "--headless", "--path", tmp, "--audio-driver", "Dummy", "--script", "res://" + rel],
                timeout=40,
            )
            ok = (not timed_out) and judge_signal_runtime_case(expect_ok, rc, out)
            lines = [l for l in out.split("\n") if l.strip()][-6:] if not ok else []
            results.append({"file": f"signal_runtime#{i + 1} ({label})", "line": 1, "ok": ok,
                            "errors": (["超时"] if timed_out else lines), "extra": ""})
        return results


def _find_roslyn_bincore(dotnet_bin: str) -> str:
    real_dotnet = os.path.realpath(dotnet_bin)
    root = os.path.dirname(real_dotnet)
    rc, out, _ = _run_cmd([dotnet_bin, "--version"], timeout=30)
    if rc != 0:
        return ""
    ver = out.strip().splitlines()[-1].strip() if out.strip() else ""
    cand = os.path.join(root, "sdk", ver, "Roslyn", "bincore")
    if os.path.isfile(os.path.join(cand, "Microsoft.CodeAnalysis.CSharp.dll")):
        return cand
    sdk_dir = os.path.join(root, "sdk")
    if os.path.isdir(sdk_dir):
        for v in sorted(os.listdir(sdk_dir), reverse=True):
            b2 = os.path.join(sdk_dir, v, "Roslyn", "bincore")
            if os.path.isfile(os.path.join(b2, "Microsoft.CodeAnalysis.CSharp.dll")):
                return b2
    return ""


def run_cs_syntax_checks(cs_blocks: list, dotnet_bin: str):
    """用 .NET SDK 自带 Roslyn（Microsoft.CodeAnalysis.CSharp）对全部 C# 块做真实编译器语法树解析。"""
    if not cs_blocks:
        return []
    bincore = _find_roslyn_bincore(dotnet_bin)
    if not bincore:
        raise RuntimeError("未找到 .NET SDK 自带 Roslyn bincore（Microsoft.CodeAnalysis.CSharp.dll）")

    with tempfile.TemporaryDirectory(prefix="godot_cs_syntax_") as tmp:
        tool_dir = os.path.join(tmp, "tool")
        in_dir = os.path.join(tmp, "inputs")
        os.makedirs(tool_dir, exist_ok=True)
        os.makedirs(in_dir, exist_ok=True)
        rdir_xml = bincore.replace("&", "&amp;")
        csproj = (
            '<Project Sdk="Microsoft.NET.Sdk">\n'
            '  <PropertyGroup>\n'
            '    <OutputType>Exe</OutputType>\n'
            '    <TargetFramework>net8.0</TargetFramework>\n'
            '    <Nullable>disable</Nullable>\n'
            '    <ImplicitUsings>enable</ImplicitUsings>\n'
            '  </PropertyGroup>\n'
            '  <ItemGroup>\n'
            f'    <Reference Include="Microsoft.CodeAnalysis"><HintPath>{rdir_xml}/Microsoft.CodeAnalysis.dll</HintPath></Reference>\n'
            f'    <Reference Include="Microsoft.CodeAnalysis.CSharp"><HintPath>{rdir_xml}/Microsoft.CodeAnalysis.CSharp.dll</HintPath></Reference>\n'
            '  </ItemGroup>\n'
            '</Project>\n'
        )
        program_cs = (
            'using System;\n'
            'using System.IO;\n'
            'using Microsoft.CodeAnalysis;\n'
            'using Microsoft.CodeAnalysis.CSharp;\n'
            '\n'
            'var files = Directory.GetFiles(args[0], "block_*.cs");\n'
            'Array.Sort(files);\n'
            'int bad = 0;\n'
            'foreach (var f in files) {\n'
            '    int idx = int.Parse(Path.GetFileNameWithoutExtension(f).Substring("block_".Length));\n'
            '    var text = File.ReadAllText(f);\n'
            '    var tree = CSharpSyntaxTree.ParseText(text, new CSharpParseOptions(LanguageVersion.Latest));\n'
            '    var diags = tree.GetDiagnostics();\n'
            '    int errs = 0;\n'
            '    foreach (var d in diags) {\n'
            '        if (d.Severity == DiagnosticSeverity.Error) {\n'
            '            if (errs == 0) bad++;\n'
            '            errs++;\n'
            '            var ln = d.Location.GetLineSpan().StartLinePosition.Line + 1;\n'
            '            Console.WriteLine($"DIAG block={idx} line={ln} id={d.Id}");\n'
            '        }\n'
            '    }\n'
            '}\n'
            'Console.WriteLine($"CS_SYNTAX_SUMMARY total={files.Length} bad={bad}");\n'
        )
        _write_text(os.path.join(tool_dir, "CsSyntaxCheck.csproj"), csproj)
        _write_text(os.path.join(tool_dir, "Program.cs"), program_cs)
        rc_b, out_b, to_b = _run_cmd([dotnet_bin, "build", os.path.join(tool_dir, "CsSyntaxCheck.csproj"),
                                      "-c", "Release", "--nologo", "-v", "minimal"], timeout=300)
        if rc_b != 0 or to_b:
            raise RuntimeError(f"Roslyn 语法检查小工具 dotnet build 失败（rc={rc_b}）：{out_b[-800:]}")
        for i, b in enumerate(cs_blocks):
            _write_text(os.path.join(in_dir, f"block_{i}.cs"), b["code"].strip("\n") + "\n")
        dll = os.path.join(tool_dir, "bin", "Release", "net8.0", "CsSyntaxCheck.dll")
        rc_r, out_r, to_r = _run_cmd([dotnet_bin, dll, in_dir], timeout=120)
        summary = parse_cs_syntax_summary(out_r)
        if rc_r != 0 or to_r or summary is None or summary[0] != len(cs_blocks):
            raise RuntimeError(f"Roslyn 语法解析器执行异常（rc={rc_r}, summary={summary}）：{out_r[-800:]}")

        errs_by_block = {}
        for ln in out_r.split("\n"):
            m = re.match(r"^DIAG\s+block=(\d+)\s+line=(\d+)\s+id=(\S+)", ln.strip())
            if m:
                idx, rel_ln, did = int(m.group(1)), int(m.group(2)), m.group(3)
                errs_by_block.setdefault(idx, []).append(f"C# 语法错误 {did}（块内第 {rel_ln} 行）")
        results = []
        for i, b in enumerate(cs_blocks):
            errs = errs_by_block.get(i, [])
            results.append({"file": b["file"], "line": b["line"], "ok": not errs,
                            "errors": errs[:10], "extra": "roslyn_syntax"})
        return results


def run_cs_checks(cs_info: dict, dotnet_bin: str, sdk_version: str = CS_SDK_VERSION):
    with tempfile.TemporaryDirectory(prefix="godot_cs_check_") as tmp:
        results = []
        for i, item in enumerate(cs_info["selected"]):
            d = os.path.join(tmp, f"b{i}")
            os.makedirs(d, exist_ok=True)
            _write_text(os.path.join(d, "Check.csproj"),
                        f'<Project Sdk="Godot.NET.Sdk/{sdk_version}">\n'
                        '  <PropertyGroup>\n'
                        '    <TargetFramework>net8.0</TargetFramework>\n'
                        '    <EnableDynamicLoading>true</EnableDynamicLoading>\n'
                        '    <Nullable>disable</Nullable>\n'
                        '    <TreatWarningsAsErrors>true</TreatWarningsAsErrors>\n'
                        '  </PropertyGroup>\n'
                        '</Project>\n')
            _write_text(os.path.join(d, "Snippet.cs"), item["code"].strip("\n") + "\n")
            rc, out, timed_out = _run_cmd([dotnet_bin, "build", os.path.join(d, "Check.csproj"),
                                          "--nologo", "-v", "minimal"], timeout=300)
            # dotnet 在 Windows 本地化环境下 stdout 可能被编码，error 代码（CS/GD/MSB 数字码）始终为 ASCII
            err_lines = [l for l in out.split("\n") if ("error CS" in l or "error GD" in l or "error MSB" in l)]
            ok = (rc == 0) and (not timed_out) and (not err_lines)
            if not ok and not err_lines:
                err_lines = [l for l in out.split("\n") if l.strip()][-6:]
            results.append({"file": item["file"], "line": item["line"], "ok": ok,
                            "errors": err_lines[:10]})
        return results


# --------------------------------------------------------------------------- #
# 离线自检（不调用 Godot / dotnet / 网络，验证判据与分类本身有牙且不误报）
# --------------------------------------------------------------------------- #
def run_selftest() -> int:
    cases = []  # (desc, actual, expected)

    cases.append(("列 0 extends 判为脚本级", is_script_level("extends Node\nvar a = 1\n"), True))
    cases.append(("列 0 class_name 判为脚本级", is_script_level("class_name FooZ\nextends Node\n"), True))
    cases.append(("缩进内层类 extends 不算脚本级", is_script_level("class Inner:\n\textends Node\n\tpass\n"), False))
    cases.append(("三引号字符串里的 extends 不算脚本级",
                  is_script_level('var t := """\nextends Node\n"""\n'), False))

    kind_c, wc = wrap_fragment("var hp: int = 10\n")
    cases.append(("类体声明片段包装为 extends Node 类体", kind_c == "class" and wc.startswith("extends Node\n") and "\nvar hp: int = 10\n" in wc, True))
    kind_f, wf = wrap_fragment("for i in range(3):\n    print(i)\n")
    cases.append(("语句片段包装进函数体并增加缩进",
                  kind_f == "func" and "func _fragment_check() -> void:\n    for i in range(3):\n        print(i)" in wf, True))

    clean_out = "Godot Engine v4.7.2.stable.official - https://godotengine.org\n"
    parse_err_out = ("Godot Engine\nSCRIPT ERROR: Parse Error: Function \"foo()\" not found in base self.\n"
                     "ERROR: Failed to load script \"res://a.gd\" with error \"Parse error\".\n")
    cases.append(("干净输出 rc=0 不判错", has_gdscript_errors(0, clean_out), False))
    cases.append(("SCRIPT ERROR + ERROR 文本判错", has_gdscript_errors(0, parse_err_out), True))
    cases.append(("非零退出码判错", has_gdscript_errors(1, clean_out), True))

    shader_bad_out = ("E   3-> \tALBEDO = bad;\nSHADER ERROR: Unknown identifier in expression: 'bad'.\n"
                      "ERROR: Shader compilation failed.\n")
    cases.append(("shader rc=0 但有 SHADER ERROR 仍判错（回归保护）", has_shader_errors(0, shader_bad_out), True))
    cases.append(("合法 shader 输出不误判", has_shader_errors(0, clean_out + "SHADER_DONE\n"), False))

    mini_arts = [("t.md", "```glsl\nshader_type spatial;\nvoid fragment() { ALBEDO = vec3(1.0); }\n```\n"
                         "```glsl\n#version 450\n// pure glsl compute source\n```\n"
                         "```gdscript\nextends Node\nvar code := \"\"\"\nshader_type particles;\nvoid process() {}\n\"\"\"\n```\n")]
    srcs = extract_gdshader_sources(mini_arts)
    cases.append(("GDShader 收集含围栏与内嵌三引号串、排除纯 GLSL", len(srcs) == 2, True))

    vh = {"godot_cpp/classes/sprite2d.hpp", "godot_cpp/core/class_db.hpp"}
    bad1 = find_bad_cpp_includes("#include <godot_cpp/classes/sprite2d.hpp>\n#include <vector>\n", vh, "t.md", 10)
    bad2 = find_bad_cpp_includes("#include <godot_cpp/classes/not_a_header_xyz.hpp>\n", vh, "t.md", 20)
    cases.append(("存在的 godot_cpp 与标准库 include 不报", bad1 == [], True))
    cases.append(("不存在的 godot_cpp 头路径被抓且行号正确", bad2 == [(21, "godot_cpp/classes/not_a_header_xyz.hpp")], True))

    mini_cs = [("c.md", "```csharp\npublic class A : MonoBehaviour {}\n```\n"
                      "```csharp\nusing UnityEngine;\nvar x = new GameObject();\n```\n"
                      "```csharp\nvar list = new List<int>();\n```\n"
                      "```csharp\nusing Godot;\npublic partial class GoodCs : Node { }\n```\n")]
    cs_info = classify_cs_blocks(mini_cs)
    cases.append(("C# 分类区分 Unity / 非类片段 / Godot 类",
                  cs_info["total"] == 4 and cs_info["unity"] == 2 and cs_info["nonclass"] == 1 and len(cs_info["selected"]) == 1, True))

    # Task Final 新增：C# 注释/字符串剥离与分类、tab 类声明、空目标 strict 保护、--import rc 检查
    cases.append(("C# 注释里提 MonoBehaviour 不把 Godot 类误判为 Unity 跳过",
                  is_unity_cs_block('// 与 Unity MonoBehaviour 生命周期对比\npublic partial class G : Node { }'), False))
    cases.append(("C# 字符串里含 using UnityEngine/MonoBehaviour 不误判 Unity",
                  is_unity_cs_block('public partial class G : Node { string s = "using UnityEngine; MonoBehaviour"; }'), False))
    cases.append(("真实 Unity 继承与 using UnityEngine 仍识别为 Unity",
                  is_unity_cs_block('using UnityEngine;\npublic class U : MonoBehaviour {}'), True))
    cases.append(("Unity 注释掉的 using 不影响真实 Godot 类",
                  is_unity_cs_block('// using UnityEngine;\n/* MonoBehaviour */\npublic partial class G2 : Node {}'), False))
    try:
        mini_cs2 = [("c.md",
                     "```csharp\n// 对比 MonoBehaviour\npublic partial class\tFooTabZ : Godot.Node { void M() { } }\n```\n")]
        ci2 = classify_cs_blocks(mini_cs2)
        cases.append(("tab 分隔 class 声明且有 MonoBehaviour 注释的 Godot 类仍入选编译",
                      ci2["unity"] == 0 and ci2["nonclass"] == 0 and len(ci2["selected"]) == 1, True))
    except Exception:
        cases.append(("tab 分隔 class 声明分类测试可执行", False, True))

    def _strict_empty_ok(strict, count):
        # 新增纯策略函数：--strict 且目标数为 0 应视为失败（不允许 0/0 假绿）
        try:
            return strict_empty_guard_fails(strict, count) == (strict and count == 0)
        except Exception:
            return False

    cases.append(("--strict 空目标保护判据（0 个目标判失败，非 strict 或目标非空不误判）",
                  _strict_empty_ok(True, 0) and _strict_empty_ok(False, 0) and _strict_empty_ok(True, 5) and _strict_empty_ok(False, 5), True))

    try:
        # --import 返回非零必须抛 RuntimeError（即使不检查后续文件也拒绝继续）
        from unittest import mock as _mock
        with _mock.patch.object(sys.modules[__name__], "_run_cmd", return_value=(1, "import failed", False)):
            import_raised = False
            try:
                run_gdscript_checks("fake_godot_bin", [], True, False, 1)
            except RuntimeError:
                import_raised = True
            except Exception:
                import_raised = False
        cases.append(("godot --import 返回非零时按基础设施异常抛 RuntimeError 拒绝继续", import_raised, True))
    except Exception:
        cases.append(("godot --import 非零测试可执行", False, True))

    def _try_bool(fn):
        try:
            return bool(fn())
        except Exception:
            return False

    # Deferred minors 收口自检（M3/M4/M5）
    cases.append(("M3 extends<TAB>Node 判为脚本级且不误判 extends_foo",
                  _try_bool(lambda: is_script_level("extends\tNode\nvar a = 1\n") and not is_script_level("extends_foo = 1\n")), True))
    cases.append(("M3 strip_class_name_line 剥除 class_name<TAB>Foo 行且保留其余内容",
                  _try_bool(lambda: strip_class_name_line("class_name\tFooTabZ\nextends Node\n") == "extends Node\n"), True))

    def _m4_ok():
        blocks = [
            {"file": "a.md", "line": 10, "class_name": "DupGlobalZ"},
            {"file": "b.md", "line": 20, "class_name": "OtherZ"},
            {"file": "c.md", "line": 30, "class_name": "DupGlobalZ"},
        ]
        cr = class_name_conflict_results(blocks)
        clean = class_name_conflict_results(blocks[:2])
        return (isinstance(cr, list) and len(cr) == 1 and cr[0]["ok"] is False
                and cr[0]["file"] == "c.md" and "DupGlobalZ" in cr[0]["errors"][0] and "a.md" in cr[0]["errors"][0]
                and clean == [])
    cases.append(("M4 跨块重复顶层 class_name 产出明确失败结果（不静默剥除放行）", _try_bool(_m4_ok), True))

    _vh1 = {"godot_cpp/classes/sprite2d.hpp"}
    cases.append(("M5 C++ '# include'（# 后带空格）错误头路径仍被抓且行号正确",
                  _try_bool(lambda: find_bad_cpp_includes("# include <godot_cpp/classes/not_a_header_tab1.hpp>\n", _vh1, "t.md", 20) == [(21, "godot_cpp/classes/not_a_header_tab1.hpp")]), True))
    cases.append(("M5 C++ 注释里的 #include 不计入检查而真实坏 include 行号准确",
                  _try_bool(lambda: find_bad_cpp_includes("// #include <godot_cpp/classes/bad_c1.hpp>\n/* #include <godot_cpp/classes/bad_c2.hpp> */\n#include <godot_cpp/classes/real_bad_c3.hpp>\n", _vh1, "t.md", 20) == [(23, "godot_cpp/classes/real_bad_c3.hpp")]), True))

    def _cb(fn):
        try:
            return bool(fn())
        except Exception:
            return False

    # Boundary 推进自检：运行期信号探针判据、真实 RHI 设备判据、Roslyn 摘要解析、C# Unity 片段细分
    cases.append(("信号运行期判据：正确调用须有回调成功标记且无 ERROR",
                  _cb(lambda: judge_signal_runtime_case(True, 0, "SIG_CALLBACK_OK\n") and
                      not judge_signal_runtime_case(True, 0, "ERROR: failed\n") and
                      not judge_signal_runtime_case(True, 1, "SIG_CALLBACK_OK\n") and
                      not judge_signal_runtime_case(True, 0, "no marker\n")), True))
    cases.append(("信号运行期判据：负例须有引擎信号报错文本而非看退出码（rc=0 也判预期内）",
                  _cb(lambda: judge_signal_runtime_case(False, 0, "ERROR: Error calling from signal 'hit' ...\n") and
                      judge_signal_runtime_case(False, 0, "ERROR: Can't emit non-existing signal \"x\".\n") and
                      not judge_signal_runtime_case(False, 0, "clean no error\n")), True))
    cases.append(("真实 RHI 输出判据：适配器非空+FRAME_DONE+rc=0 才通过，防 dummy 回退",
                  _cb(lambda: judge_shader_rhi_output(0, "RHI_DEVICE=llvmpipe (LLVM)\nFRAME_DONE\n") and
                      not judge_shader_rhi_output(0, "RHI_DEVICE=\nFRAME_DONE\n") and
                      not judge_shader_rhi_output(0, "RHI_DEVICE_FALLBACK\nFRAME_DONE\n") and
                      not judge_shader_rhi_output(0, "RHI_DEVICE=NVIDIA\n") and
                      not judge_shader_rhi_output(0, "RHI_DEVICE=NVIDIA\nFRAME_DONE\nSHADER ERROR: x\n")), True))
    cases.append(("C# Unity API 片段（无 using 但用 GameObject）单列 unity_frag 而非混入 Godot 片段",
                  _cb(lambda: (lambda ci: ci["unity"] == 0 and ci["unity_frag"] == 2 and ci["nonclass"] == 1 and len(ci["selected"]) == 0)(
                      classify_cs_blocks([("c.md",
                          "```csharp\nGameObject player = new GameObject();\n```\n"
                          "```csharp\nGraphicsSettings.defaultScriptableRenderPipelineType = typeof(UniversalRenderPipeline);\n```\n"
                          "```csharp\nGetNode(\"Sprite\").Set(\"x\", 1);\n```\n")]))), True))
    cases.append(("Roslyn 摘要解析：提取 total/bad 且坏文本返回 None",
                  _cb(lambda: parse_cs_syntax_summary("CS_SYNTAX_SUMMARY total=18 bad=0\n") == (18, 0)
                      and parse_cs_syntax_summary("FILE=block_1.cs ID=CS1026\nCS_SYNTAX_SUMMARY total=2 bad=1\n") == (2, 1)
                      and parse_cs_syntax_summary("build failed no summary") is None), True))

    cases.append(("OpenGL3 仅对 compute/fog shader_type 判后端不支持，其余类型不判",
                  _cb(lambda: is_backend_unsupported_shader("shader_type compute;\n", "opengl3")
                      and is_backend_unsupported_shader("shader_type fog;\n", "opengl3")
                      and not is_backend_unsupported_shader("shader_type spatial;\n", "opengl3")
                      and not is_backend_unsupported_shader("// shader_type compute;\nshader_type spatial;\n", "opengl3")), True))
    cases.append(("Vulkan / D3D12 / headless 绝不因 compute/fog 跳过（全量真编）",
                  _cb(lambda: not any(is_backend_unsupported_shader(st, d)
                                      for st in ("shader_type compute;", "shader_type fog;")
                                      for d in ("vulkan", "d3d12", ""))), True))

    failures = 0
    for desc, got, exp in cases:
        if got == exp:
            print("[ ok ] " + desc)
        else:
            print(f"[FAIL] {desc}：got={got!r} expected={exp!r}")
            failures += 1
    print(f"\ncheck_gdscript_syntax 自检: {len(cases) - failures}/{len(cases)} 通过")
    return 1 if failures else 0


def _format_block_failures(title: str, results: list) -> list:
    lines = [title]
    for r in results:
        if not r["ok"]:
            lines.append(f"  - {r['file']}:{r['line']}" + (f" [{r.get('extra')}]" if r.get("extra") else ""))
            for e in r["errors"]:
                lines.append(f"      {e}")
    return lines


def main() -> int:
    ap = argparse.ArgumentParser(description=f"书稿引擎真实编译检查（基线 Godot {BASELINE_VERSION}）")
    ap.add_argument("--godot", default=os.environ.get("GODOT_BIN", ""),
                    help="Godot 可执行文件路径（默认取环境变量 GODOT_BIN 或 PATH 上的 godot/godot4）")
    ap.add_argument("--strict", action="store_true",
                    help="阻断模式：所选检查任一失败返回 1，或 --strict 空目标判失败；缺所需二进制等基础设施异常无论 strict 与否均返回 2")
    ap.add_argument("--script-blocks", action="store_true", help="检查脚本级 GDScript 块")
    ap.add_argument("--wrap-fragments", action="store_true", help="包装检查非脚本级教学片段")
    ap.add_argument("--shader-check", action="store_true", help="检查 GDShader 编译状态")
    ap.add_argument("--rendering-driver", default="", choices=["", "vulkan", "opengl3", "d3d12"],
                    help="配合 --shader-check：指定后用离屏真实渲染驱动编译（默认空 = 纯 --headless 语言编译）")
    ap.add_argument("--cpp-headers", action="store_true", help="核对 #include <godot_cpp/...> 头路径")
    ap.add_argument("--cpp-header-list", default=DEFAULT_CPP_HEADER_LIST)
    ap.add_argument("--cs-check", action="store_true", help="逐块 dotnet build 检查非 Unity 完整 C# 类，并用 Roslyn 做全部 C# 围栏语法解析")
    ap.add_argument("--signal-runtime", action="store_true",
                    help="用真实 Godot 运行信号发射探针，验证正确回调投递与错误实参的运行期报错行为")
    ap.add_argument("--dotnet", default=os.environ.get("DOTNET_BIN", "dotnet"), help="dotnet CLI 路径")
    ap.add_argument("--cs-sdk-version", default=CS_SDK_VERSION)
    ap.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 4))
    ap.add_argument("--articles-dir", default=ARTICLES_DIR, help="文章目录（默认仓库 articles/，可用于测试夹具）")
    ap.add_argument("--report", default="", help="把检查报告写入指定文本文件（LF）")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--selftest", action="store_true", help="只跑纯离线判据自检")
    args = ap.parse_args()

    if args.selftest:
        return run_selftest()

    any_mode = (args.script_blocks or args.wrap_fragments or args.shader_check
                or args.cpp_headers or args.cs_check or args.signal_runtime)
    do_scripts = args.script_blocks or not any_mode

    report_lines = []
    failures = 0
    infra_errors = 0

    need_godot = do_scripts or args.wrap_fragments or args.shader_check or args.signal_runtime
    godot = find_godot_binary(args.godot) if need_godot else ""
    if need_godot and not godot:
        msg = "未找到 Godot 可执行文件（基础设施异常）：请用 --godot 指定或设置 GODOT_BIN 环境变量。"
        print(msg, file=sys.stderr)
        return 2

    if need_godot and (do_scripts or args.wrap_fragments):
        blocks = collect_gdscript_blocks(articles_dir=args.articles_dir)
        try:
            s_res, f_res = run_gdscript_checks(godot, blocks, do_scripts, args.wrap_fragments, max(1, args.jobs))
        except Exception as exc:
            msg = f"GDScript 临时工程构建或类缓存生成失败（基础设施异常）：{exc}"
            print(msg, file=sys.stderr)
            return 2
        if do_scripts:
            if strict_empty_guard_fails(args.strict, len(s_res)):
                msg = "[GDScript 脚本级] --strict 下脚本级目标数为 0，拒绝 0/0 假绿（基础设施异常）。"
                report_lines.append(msg)
                infra_errors += 1
            s_ok = sum(1 for r in s_res if r["ok"])
            report_lines.append(
                f"[GDScript 脚本级] 全书 gdscript 围栏 {len(blocks)} 个，其中脚本级 {len(s_res)} 个；"
                f"--check-only 通过 {s_ok}/{len(s_res)}，失败 {len(s_res) - s_ok}。")
            report_lines += _format_block_failures("脚本级失败明细：", s_res)
            failures += len(s_res) - s_ok
        if args.wrap_fragments:
            if strict_empty_guard_fails(args.strict, len(f_res)):
                report_lines.append("[GDScript 教学片段] --strict 下片段目标数为 0，拒绝 0/0 假绿（基础设施异常）。")
                infra_errors += 1
            f_ok = sum(1 for r in f_res if r["ok"])
            by_kind = {}
            for r in f_res:
                by_kind.setdefault(r["extra"], []).append(r)
            report_lines.append(
                f"[GDScript 教学片段包装试编译] 非脚本级片段 {len(f_res)} 个（extends Node 类体包装 "
                f"{len(by_kind.get('class', []))} 个、函数体包装 {len(by_kind.get('func', []))} 个）；"
                f"包装后通过 {f_ok}/{len(f_res)}，失败 {len(f_res) - f_ok}。")
            report_lines.append(
                "  口径说明：包装只补 extends Node / 函数外壳，不替片段编造跨片段未定义的变量或函数实现；"
                "全部片段均由 verify_book.py 的静态 api/syntax 规则 100% 检查。")
            report_lines += _format_block_failures("片段包装失败明细：", f_res)
            failures += (len(f_res) - f_ok) if args.strict else 0
            # 非 strict 的片段包装报告不阻断，上面只有 strict 才计入 failures

    if need_godot and args.shader_check:
        sources = extract_gdshader_sources(articles_dir=args.articles_dir)
        if strict_empty_guard_fails(args.strict, len(sources)):
            report_lines.append("[GDShader 编译] --strict 下着色器目标数为 0，拒绝 0/0 假绿（基础设施异常）。")
            infra_errors += 1
        sh_res = run_shader_checks(godot, sources, max(1, args.jobs), args.rendering_driver) if sources else []
        active_sh = [r for r in sh_res if not r.get("skipped")]
        sh_skip = len(sh_res) - len(active_sh)
        if strict_empty_guard_fails(args.strict, len(active_sh)):
            report_lines.append("[GDShader 编译] --strict 下可编译着色器目标数为 0（全部被后端不支持跳过），拒绝 0/0 假绿。")
            infra_errors += 1
        sh_ok = sum(1 for r in active_sh if r["ok"])
        if args.rendering_driver:
            sample_ad = next((r.get("adapter", "") for r in active_sh if r.get("adapter")), "")
            mode_desc = f"真实渲染驱动 {args.rendering_driver} 真实后端设备编译（设备: {sample_ad}；断言适配器非空防 dummy 回退）"
        else:
            mode_desc = "纯 --headless ShaderMaterial 挂载（ShaderLanguage 语法/语义编译）"
        skip_note = f"；另跳过 {sh_skip} 段后端不支持类型（OpenGL3 不支持 compute/fog，非编译通过也不计失败）" if sh_skip else ""
        report_lines.append(f"[GDShader 编译] 共收集 {len(sources)} 段 GDShader（围栏 + gdscript 内嵌字符串），方式：{mode_desc}；通过 {sh_ok}/{len(active_sh)}，失败 {len(active_sh) - sh_ok}{skip_note}。")
        if not args.rendering_driver:
            report_lines.append("  边界说明：--headless 走 dummy RenderingServer，会执行 Godot ShaderLanguage 完整语法与语义编译，但不生成后端驱动 SPIR-V/HLSL 二进制；本机可用 --rendering-driver vulkan/opengl3/d3d12 追加真实后端编译验证。")
        report_lines += _format_block_failures("GDShader 失败明细：", active_sh)
        failures += len(active_sh) - sh_ok

    if need_godot and args.signal_runtime:
        try:
            sr_res = run_signal_runtime_checks(godot)
        except Exception as exc:
            report_lines.append(f"[Signal 运行期契约] 运行异常（基础设施异常）：{exc}")
            infra_errors += 1
            sr_res = []
        if sr_res or strict_empty_guard_fails(args.strict, len(sr_res)):
            sr_ok = sum(1 for r in sr_res if r["ok"])
            report_lines.append(
                f"[Signal 运行期契约] 真实 Godot 运行 {len(sr_res)} 个信号发射探针（验证回调投递与错误实参运行期报错；"
                f"Godot 对回调参数错进程 rc 仍为 0，按 ERROR 输出判据判定）；符合预期 {sr_ok}/{len(sr_res)}，失败 {len(sr_res) - sr_ok}。")
            report_lines += _format_block_failures("信号运行期失败明细：", sr_res)
            failures += len(sr_res) - sr_ok

    if args.cpp_headers:
        try:
            cpp_res = run_cpp_header_check(args.cpp_header_list, articles_dir=args.articles_dir)
            report_lines.append(
                f"[C++ godot_cpp 头路径] 有效清单 {cpp_res['valid_headers_in_set']} 个头；书稿中 godot_cpp/ include "
                f"共 {cpp_res['total_includes']} 处，非法 {cpp_res['bad_count']} 处（去重路径 {len(cpp_res['distinct_bad'])} 个）。")
            for b in cpp_res["items"]:
                report_lines.append(f"  - {b['file']}:{b['line']} 不存在：#include <{b['include']}>")
            failures += cpp_res["bad_count"]
            if strict_empty_guard_fails(args.strict, cpp_res["total_includes"]):
                report_lines.append("[C++ godot_cpp 头路径] --strict 下 include 目标数为 0，拒绝 0/0 假绿（基础设施异常）。")
                infra_errors += 1
        except Exception as exc:
            report_lines.append(f"[C++ godot_cpp 头路径] 检查无法执行：{exc}")
            infra_errors += 1

    if args.cs_check:
        cs_info = classify_cs_blocks(articles_dir=args.articles_dir)
        dotnet_bin = shutil.which(args.dotnet) if not os.path.isfile(args.dotnet) else args.dotnet
        if not dotnet_bin:
            report_lines.append("[C# dotnet build] 未找到 dotnet CLI（基础设施异常，需安装 .NET 8 SDK）。")
            infra_errors += 1
        else:
            cs_res = run_cs_checks(cs_info, dotnet_bin, args.cs_sdk_version) if cs_info["selected"] else []
            if strict_empty_guard_fails(args.strict, len(cs_res)):
                report_lines.append("[C# dotnet build] --strict 下完整 C# 类目标数为 0，拒绝 0/0 假绿（基础设施异常）。")
                infra_errors += 1
            cs_ok = sum(1 for r in cs_res if r["ok"])
            unity_skip = cs_info["unity"] + cs_info.get("unity_frag", 0)
            report_lines.append(
                f"[C# dotnet build] C# 围栏共 {cs_info['total']} 个：跳过 Unity 对照 {unity_skip} 个"
                f"（含 using/继承类块 {cs_info['unity']} 个、Unity API 片段 {cs_info.get('unity_frag', 0)} 个，需 Unity 程序集）、"
                f"非完整类教学片段 {cs_info['nonclass']} 个（由 Roslyn 语法解析与 verify_book.py 静态规则覆盖）；"
                f"实际用 Godot.NET.Sdk/{args.cs_sdk_version} 逐块 dotnet build（警告视为错误）编译完整类 "
                f"{len(cs_res)} 个，通过 {cs_ok}/{len(cs_res)}，失败 {len(cs_res) - cs_ok}。")
            report_lines += _format_block_failures("C# 编译失败明细：", cs_res)
            failures += len(cs_res) - cs_ok

            try:
                cs_all = _collect_all_cs_blocks(args.articles_dir)
                syn_res = run_cs_syntax_checks(cs_all, dotnet_bin)
                syn_ok = sum(1 for r in syn_res if r["ok"])
                report_lines.append(
                    f"[C# Roslyn 语法解析] 用 .NET SDK 自带 Microsoft.CodeAnalysis.CSharp 对全部 C# 围栏 "
                    f"（含 Unity 对照与教学片段）做编译器语法树解析：通过 {syn_ok}/{len(syn_res)}，失败 {len(syn_res) - syn_ok}。")
                report_lines += _format_block_failures("C# 语法解析失败明细：", syn_res)
                failures += len(syn_res) - syn_ok
            except Exception as exc:
                report_lines.append(f"[C# Roslyn 语法解析] 无法执行（基础设施异常）：{exc}")
                infra_errors += 1

    report_lines.append("")
    report_lines.append(f"模式：{'strict（阻断）' if args.strict else 'advisory（只报告）'}；严格判据失败项合计 {failures}，检查基础设施异常 {infra_errors}。")
    out_text = "\n".join(report_lines) + "\n"
    print(out_text, end="")

    if args.report:
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
        with io.open(args.report, "w", encoding="utf-8", newline="\n") as f:
            f.write(out_text)

    if infra_errors:
        return 2
    if not args.strict:
        return 0
    return 1 if failures else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        import traceback
        traceback.print_exc()
        sys.exit(2)
