#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用 SCons 真实编译 godot-cpp 与第 69 篇自包含 GDExtension 示例，并用 Godot 加载执行冒烟断言。

覆盖范围与诚实边界：
  - 使用第 69 篇最终的 Summator + MotionSprite 示例源码（方法、属性、信号绑定与 register_types）、
    书内 SConstruct（含 {"api_version": "4.7"}）与 .gdextension 配置原样组装构建；
  - 先编译（或增量复用）godot-cpp 静态库，再链接出扩展共享库；
  - 通过 Godot 4.7.2 的 GDExtensionManager.load_extension 运行期加载共享库，实例化类并断言方法返回值、
    导出属性 getter/setter、引擎帧驱动 _process 位移与 position_changed 信号实参投递；
  - 其余 C++ 教学代码含引擎自定义模块（依赖完整引擎源码树）与跨片段语句片段，不在本脚本链接范围内，如实声明。

用法:
    python tools/verify_gdextension_build.py --selftest
    python tools/verify_gdextension_build.py --godot <Godot二进制> --godot-cpp-dir <godot-cpp源码目录> --strict
"""
from __future__ import annotations

import argparse
import glob
import importlib.util
import io
import os
import re
import shutil
import subprocess
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ART69 = os.path.join(ROOT, "articles", "69-gdextension-basics.md")


def _split_blocks(text: str):
    lines = text.split("\n")
    out = []
    i = 0
    while i < len(lines):
        m = re.match(r"^```([A-Za-z0-9_+#.-]*)\s*$", lines[i].rstrip("\r"))
        if m:
            lang = m.group(1)
            start = i + 1
            j = i + 1
            body = []
            while j < len(lines) and not re.match(r"^```\s*$", lines[j].rstrip("\r")):
                body.append(lines[j].rstrip("\r"))
                j += 1
            out.append((lang, "\n".join(body), start))
            i = j + 1
        else:
            i += 1
    return out


def _pick_one(blocks, desc: str, pred) -> str:
    hits = [(lang, code, st) for lang, code, st in blocks if pred(lang, code)]
    if len(hits) != 1:
        raise RuntimeError(f"提取示例文件失败：{desc} 应有 1 个匹配代码块，实际 {len(hits)} 个")
    return hits[0][1].strip("\n") + "\n"


def extract_book_extension_files(articles_text: str) -> dict:
    blocks = _split_blocks(articles_text)
    files = {
        "src/summator.h": _pick_one(blocks, "src/summator.h",
                                    lambda l, c: l == "cpp" and "// src/summator.h" in c and "class Summator" in c),
        "src/summator.cpp": _pick_one(blocks, "src/summator.cpp",
                                      lambda l, c: l == "cpp" and '#include "summator.h"' in c and "Summator::add" in c),
        "src/motion_sprite.h": _pick_one(blocks, "src/motion_sprite.h",
                                         lambda l, c: l == "cpp" and "// src/motion_sprite.h" in c and "class MotionSprite" in c),
        "src/motion_sprite.cpp": _pick_one(blocks, "src/motion_sprite.cpp",
                                           lambda l, c: l == "cpp" and '#include "motion_sprite.h"' in c and "MotionSprite::_process" in c),
        "src/register_types.h": _pick_one(blocks, "src/register_types.h",
                                          lambda l, c: l == "cpp" and "#ifndef GDEXAMPLE_REGISTER_TYPES_H" in c),
        "src/register_types.cpp": _pick_one(
            blocks, "src/register_types.cpp（Summator/MotionSprite 版）",
            lambda l, c: l == "cpp" and '#include "summator.h"' in c and "GDREGISTER_RUNTIME_CLASS(Summator)" in c
            and "MotionSprite" in c),
        "SConstruct": _pick_one(blocks, "SConstruct",
                                lambda l, c: l == "python" and 'SConscript("godot-cpp/SConstruct"' in c and "libgdexample" in c),
        "demo/bin/gdexample.gdextension": _pick_one(
            blocks, "gdexample.gdextension",
            lambda l, c: l == "ini" and 'entry_symbol = "example_library_init"' in c and "linux.debug.x86_64" in c),
    }
    if "api_version" not in files["SConstruct"]:
        raise RuntimeError("提取的 SConstruct 未传 api_version")
    return files


def judge_scons_build(rc: int, lib_exists: bool, out: str) -> bool:
    return rc == 0 and bool(lib_exists)


def judge_gdextension_smoke(rc: int, out: str) -> bool:
    if rc != 0 or "EXT_SMOKE_OK" not in out:
        return False
    return not any(m in out for m in ("SCRIPT ERROR", "Parse Error", "Compile Error", "ERROR:"))


def build_smoke_script() -> str:
    return '''extends SceneTree
func _init() -> void:
    var ext_path := "res://bin/gdexample.gdextension"
    var err := GDExtensionManager.load_extension(ext_path)
    print("LOAD_EXT_ERR=", err, " (OK=", OK, ")")
    if err != OK:
        quit(10)
        return
    _run.call_deferred()

func _run() -> void:
    if not ClassDB.class_exists("Summator") or not ClassDB.class_exists("MotionSprite"):
        print("MISSING_REGISTERED_CLASS")
        quit(11)
        return
    var s = ClassDB.instantiate("Summator")
    s.add(5)
    s.add(7)
    var total_ok: bool = s.get_total() == 12
    s.reset()
    var reset_ok: bool = s.get_total() == 0

    var ms = ClassDB.instantiate("MotionSprite")
    root.add_child(ms)
    var got: Array = []
    ms.position_changed.connect(func(n, pos): got.append([n, pos]))
    var default_amp_ok: bool = abs(ms.get_amplitude() - 10.0) < 0.001
    ms.set_amplitude(25.0)
    ms.speed = 4.0
    var props_ok: bool = default_amp_ok and abs(ms.amplitude - 25.0) < 0.001 and abs(ms.get_speed() - 4.0) < 0.001
    for _i in range(3):
        await process_frame
    var pos_moved: bool = ms.position != Vector2(0, 0)
    var waited := 0.0
    while got.is_empty() and waited < 3.0:
        await create_timer(0.1).timeout
        waited += 0.1
    var sig_ok: bool = got.size() >= 1 and got[0][0] == ms and typeof(got[0][1]) == TYPE_VECTOR2
    ms.queue_free()
    print("SMOKE_CHECKS total_ok=", total_ok, " reset_ok=", reset_ok, " props_ok=", props_ok,
          " pos_moved=", pos_moved, " sig_ok=", sig_ok)
    if total_ok and reset_ok and props_ok and pos_moved and sig_ok:
        print("EXT_SMOKE_OK")
        quit(0)
    else:
        quit(12)
'''


def policy_exit_code(strict: bool, infra: bool, ok: bool) -> int:
    if infra:
        return 2
    if not strict:
        return 0
    return 0 if ok else 1


def _write_if_changed(path: str, content: str):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.isfile(path):
        old = io.open(path, encoding="utf-8", newline="").read().replace("\r\n", "\n")
        if old == content:
            return
    with io.open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)


def _resolve_scons(scons_opt: str):
    if scons_opt and scons_opt != "auto":
        found = scons_opt if os.path.isfile(scons_opt) else shutil.which(scons_opt)
        if not found:
            raise RuntimeError(f"找不到指定的 SCons 可执行文件：{scons_opt}")
        return [found]
    if importlib.util.find_spec("SCons") is not None:
        return [sys.executable, "-m", "SCons"]
    found = shutil.which("scons")
    if found:
        return [found]
    raise RuntimeError("未找到 SCons（请 pip install scons 或用 --scons 指定）")


def _run_capture(cmd, cwd=None, timeout=600):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    return r.returncode, (r.stdout or "") + "\n" + (r.stderr or "")


def run_scons_and_smoke(godot: str, godot_cpp_dir: str, work_dir: str, platform: str = "linux",
                        target: str = "template_debug", api_version: str = "4.7",
                        scons_opt: str = "auto", jobs: int = 8, scons_timeout: int = 1500):
    t_start = time.time()
    if not godot or not os.path.isfile(godot):
        raise RuntimeError(f"Godot 二进制不存在：{godot}")
    if not godot_cpp_dir or not os.path.isdir(godot_cpp_dir):
        raise RuntimeError(f"godot-cpp 目录不存在：{godot_cpp_dir}")
    for req in ("SConstruct", "binding_generator.py", "gdextension/extension_api-4-7.json"):
        if not os.path.isfile(os.path.join(godot_cpp_dir, req)):
            raise RuntimeError(f"godot-cpp 目录缺少 {req}（不是完整 godot-cpp 源码根目录）")

    scons_base = _resolve_scons(scons_opt)
    work_dir = os.path.abspath(work_dir)
    os.makedirs(work_dir, exist_ok=True)
    work_cpp = os.path.join(work_dir, "godot-cpp")
    if not os.path.isdir(work_cpp):
        shutil.copytree(godot_cpp_dir, work_cpp, ignore=shutil.ignore_patterns(".git", "__pycache__"))

    art_text = io.open(ART69, encoding="utf-8").read()
    files = extract_book_extension_files(art_text)
    for rel, content in files.items():
        _write_if_changed(os.path.join(work_dir, rel.replace("/", os.sep)), content)
    _write_if_changed(os.path.join(work_dir, "demo", "project.godot"),
                      'config_version=5\n\n[application]\nconfig/name="BookGDExtensionVerify"\n')
    _write_if_changed(os.path.join(work_dir, "demo", "smoke.gd"), build_smoke_script())

    scons_cmd = scons_base + [
        f"platform={platform}", f"target={target}", f"api_version={api_version}", f"-j{jobs}",
    ]
    scons_t0 = time.time()
    rc_s, out_s = _run_capture(scons_cmd, cwd=work_dir, timeout=scons_timeout)
    scons_dt = time.time() - scons_t0

    ext_map = {"linux": ".so", "windows": ".dll", "macos": ".dylib"}
    ext_suffix = ext_map.get(platform, ".so")
    lib_glob = os.path.join(work_dir, "demo", "bin", "libgdexample*" + ext_suffix)
    libs = sorted(glob.glob(lib_glob))
    lib_exists = len(libs) == 1 and os.path.isfile(libs[0]) and os.path.getsize(libs[0]) > 0
    lib_path = libs[0] if libs else ""
    scons_ok = judge_scons_build(rc_s, lib_exists, out_s)

    godot_rc = -1
    godot_out = ""
    smoke_ok = False
    godot_dt = 0.0
    if scons_ok:
        g0 = time.time()
        godot_rc, godot_out = _run_capture(
            [godot, "--headless", "--path", os.path.join(work_dir, "demo"),
             "--audio-driver", "Dummy", "--script", "res://smoke.gd"],
            timeout=60,
        )
        godot_dt = time.time() - g0
        smoke_ok = judge_gdextension_smoke(godot_rc, godot_out)

    return {
        "ok": scons_ok and smoke_ok,
        "scons_ok": scons_ok, "scons_rc": rc_s, "scons_seconds": round(scons_dt, 2),
        "lib_path": lib_path, "lib_size": os.path.getsize(lib_path) if lib_path else 0,
        "godot_rc": godot_rc, "godot_seconds": round(godot_dt, 2), "smoke_ok": smoke_ok,
        "scons_tail": "\n".join((out_s or "").split("\n")[-25:]),
        "godot_tail": "\n".join((godot_out or "").split("\n")[-25:]),
        "platform": platform, "target": target, "api_version": api_version,
        "total_seconds": round(time.time() - t_start, 2),
    }


def run_selftest() -> int:
    art_path = os.path.join(ROOT, "articles", "69-gdextension-basics.md")
    text = io.open(art_path, encoding="utf-8").read()
    cases = []

    def add(desc, fn):
        try:
            cases.append((desc, bool(fn()), True))
        except Exception:
            cases.append((desc, False, True))

    add("从第 69 篇精确提取 8 个自包含扩展示例文件且内容对应",
        lambda: (lambda d: set(d.keys()) == {
            "src/summator.h", "src/summator.cpp", "src/motion_sprite.h", "src/motion_sprite.cpp",
            "src/register_types.h", "src/register_types.cpp", "SConstruct", "demo/bin/gdexample.gdextension",
        } and "class Summator" in d["src/summator.h"]
            and "GDREGISTER_RUNTIME_CLASS(Summator)" in d["src/register_types.cpp"]
            and "MotionSprite" in d["src/register_types.cpp"]
            and 'SConscript("godot-cpp/SConstruct"' in d["SConstruct"] and "api_version" in d["SConstruct"]
            and 'entry_symbol = "example_library_init"' in d["demo/bin/gdexample.gdextension"])(
            extract_book_extension_files(text)))

    def _missing_raises():
        try:
            extract_book_extension_files("```cpp\n// unrelated\nint x;\n```\n")
            return False
        except (RuntimeError, ValueError):
            return True
        except Exception:
            return False
    add("缺少必需示例块时提取函数明确抛 RuntimeError 而不静默拼残缺工程", _missing_raises)

    add("SCons 判据必须同时满足 rc=0 且产物共享库存在",
        lambda: judge_scons_build(0, True, "scons: done building targets.") is True
        and judge_scons_build(0, False, "scons: done building targets.") is False
        and judge_scons_build(2, True, "failed") is False)

    add("扩展冒烟判据要求 rc=0 与 EXT_SMOKE_OK 且无错误文本",
        lambda: judge_gdextension_smoke(0, "EXT_SMOKE_OK\n") is True
        and judge_gdextension_smoke(0, "SCRIPT ERROR: x\nEXT_SMOKE_OK") is False
        and judge_gdextension_smoke(0, "LOAD_EXT_ERR=1") is False
        and judge_gdextension_smoke(1, "EXT_SMOKE_OK") is False)

    add("冒烟脚本用 GDExtensionManager 加载且不直接调用虚函数 _process",
        lambda: (lambda s: "GDExtensionManager.load_extension" in s and "Summator" in s and "MotionSprite" in s
                 and "position_changed" in s and "EXT_SMOKE_OK" in s and "._process(" not in s)(build_smoke_script()))

    add("退出码策略：基础设施异常恒返回 2，非 strict 跑完返回 0，strict 失败返回 1",
        lambda: policy_exit_code(True, True, True) == 2
        and policy_exit_code(False, True, False) == 2
        and policy_exit_code(False, False, False) == 0
        and policy_exit_code(True, False, False) == 1
        and policy_exit_code(True, False, True) == 0)

    failures = sum(1 for _, got, exp in cases if got != exp)
    for desc, got, exp in cases:
        print(("[ ok ] " if got == exp else "[FAIL] ") + desc)
    print(f"\nverify_gdextension_build 自检: {len(cases) - failures}/{len(cases)} 通过")
    return 1 if failures else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--godot", default=os.environ.get("GODOT_BIN", ""), help="Godot 4.7.2 可执行文件路径")
    ap.add_argument("--godot-cpp-dir", default=os.environ.get("GODOT_CPP_DIR", ""),
                    help="godot-cpp 源码根目录（建议固定 tag 10.0.1-stable）")
    ap.add_argument("--work-dir", default=os.path.join(ROOT, ".audit-tmp", "gdextension-build"),
                    help="持久构建目录（增量 SCons 缓存目录，可交给 CI cache 复用）")
    ap.add_argument("--platform", default="", help="目标平台（默认按当前系统推断 linux/windows/macos）")
    ap.add_argument("--target", default="template_debug")
    ap.add_argument("--api-version", default="4.7", help="godot-cpp v10 两段构建目标 API（默认 4.7）")
    ap.add_argument("--scons", default="auto", help="SCons 可执行文件或 auto（优先 python -m SCons）")
    ap.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 4))
    ap.add_argument("--scons-timeout", type=int, default=1500)
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--report", default="")
    args = ap.parse_args()

    if args.selftest:
        return run_selftest()

    platform = args.platform or ("windows" if sys.platform.startswith("win") else
                                 ("macos" if sys.platform == "darwin" else "linux"))
    godot = args.godot or shutil.which("godot") or shutil.which("godot4") or ""
    infra = False
    res = None
    err_msg = ""
    try:
        res = run_scons_and_smoke(
            godot, args.godot_cpp_dir, args.work_dir, platform=platform, target=args.target,
            api_version=args.api_version, scons_opt=args.scons, jobs=max(1, args.jobs),
            scons_timeout=args.scons_timeout,
        )
    except Exception as exc:
        infra = True
        err_msg = f"{type(exc).__name__}: {exc}"

    lines = ["GDExtension SCons 全量构建与 Godot 加载冒烟报告"]
    if infra:
        lines.append(f"基础设施异常：{err_msg}")
    else:
        lines.append(
            f"构建参数：platform={res['platform']} target={res['target']} api_version={res['api_version']}"
            f"（godot-cpp 源码目录构建）")
        lines.append(
            f"[SCons 编译链接] rc={res['scons_rc']}，耗时 {res['scons_seconds']}s，"
            f"共享库={os.path.basename(res['lib_path']) if res['lib_path'] else '未生成'}（大小 {res['lib_size']} 字节）")
        if res["scons_ok"]:
            lines.append(
                f"[Godot 运行期加载与冒烟] rc={res['godot_rc']}，耗时 {res['godot_seconds']}s，"
                f"断言结果={'EXT_SMOKE_OK 通过' if res['smoke_ok'] else '未通过'}")
        lines.append(f"总体结论：{'通过' if res['ok'] else '失败'}（总耗时 {res['total_seconds']}s）")
        if not res["ok"]:
            lines.append("--- SCons 尾部日志 ---")
            lines.append(res["scons_tail"])
            lines.append("--- Godot 尾部日志 ---")
            lines.append(res["godot_tail"])

    out_text = "\n".join(lines) + "\n"
    print(out_text, end="")
    if args.report:
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
        with io.open(args.report, "w", encoding="utf-8", newline="\n") as f:
            f.write(out_text)

    ok = False if infra or res is None else bool(res["ok"])
    return policy_exit_code(args.strict, infra, ok)


if __name__ == "__main__":
    sys.exit(main())
