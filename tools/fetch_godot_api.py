#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""重建 Godot 类参考索引 tools/godot_api_index.json。

步骤：
  1. 通过 GitHub tree API 列出 godotengine/godot@<tag> 下所有类参考 XML；
  2. 并行下载（优先 jsDelivr CDN，失败回落 github.com/raw）；
  3. 解析成紧凑索引（类 → 方法 / 属性 / 信号 / 常量 / 枚举 / 属性类型）。

用法:
    python tools/fetch_godot_api.py                # 用默认 tag 4.7.2-stable
    python tools/fetch_godot_api.py --tag 4.7-stable  # 换基线
    python tools/fetch_godot_api.py --index-only    # 只用已下载的 XML 重建索引

注意：raw.githubusercontent.com 在部分网络下不可达，本脚本优先走
      https://cdn.jsdelivr.net/gh/godotengine/godot@<tag>/... 这条 CDN。
"""
import argparse
import io
import json
import os
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE_BASE = os.path.join(ROOT, ".audit-tmp", "classxml")
INDEX = os.path.join(ROOT, "tools", "godot_api_index.json")

# 镜像列表：按「当前实测最快」排序，逐个回落。
# 实测（2026-10-21，4.7.2）：github.com raw 1.5s ✓ / gcore.jsdelivr 3.0s ✓ /
# cdn.jsdelivr.net 不通 / raw.githubusercontent.com 超时。
# 镜像可达性会变，所以不写死单条路径，每轮换一条重试。
MIRRORS = [
    "https://github.com/godotengine/godot/raw/refs/tags/{tag}/{path}",
    "https://gcore.jsdelivr.net/gh/godotengine/godot@{tag}/{path}",
    "https://fastly.jsdelivr.net/gh/godotengine/godot@{tag}/{path}",
    "https://cdn.jsdelivr.net/gh/godotengine/godot@{tag}/{path}",
]


def list_paths(tag: str):
    """列出该 tag 下的全部类参考 XML。

    清单落盘到 .audit-tmp/classxml/<tag>.paths.json：
    GitHub tree API 的响应有 1MB+，本机网络经常在传输中途断掉
    （http.client.IncompleteRead），没有缓存 + 重试的话，
    换一次基线就要重赌一次网络运气。
    """
    cache = os.path.join(CACHE_BASE, tag + ".paths.json")
    if os.path.exists(cache):
        with open(cache, encoding="utf-8") as f:
            return json.load(f)

    url = (f"https://api.github.com/repos/godotengine/godot/git/trees/{tag}"
           "?recursive=1")
    data = None
    last = ""
    for attempt in range(5):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "curl/8",
                                                       "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=180) as r:
                data = json.load(r)
            break
        except Exception as e:  # noqa: BLE001
            last = type(e).__name__
            print(f"  取清单第 {attempt + 1} 次失败（{last}），重试…")
            time.sleep(2 * (attempt + 1))
    if data is None:
        raise RuntimeError(f"取类参考清单失败：{last}")
    if data.get("truncated"):
        raise RuntimeError("GitHub tree 响应被截断，拒绝使用不完整类参考清单")

    paths = [t["path"] for t in data.get("tree", []) if t["type"] == "blob"]
    want = [p for p in paths
            if p.endswith(".xml")
            and (p.startswith("doc/classes/")
                 or "/doc_classes/" in p
                 or p.startswith("editor/doc_classes/"))]
    want = sorted(want)
    if len(want) < 500:
        raise RuntimeError(f"类参考清单数量异常（{len(want)}），拒绝写入缓存")
    os.makedirs(CACHE_BASE, exist_ok=True)
    with open(cache, "w", encoding="utf-8") as f:
        json.dump(want, f)
    return want


def cache_dir(tag: str):
    """缓存目录按 tag 隔离。

    历史坑：缓存原本只按「路径」命名（.audit-tmp/classxml/doc__classes__Node.xml），
    换基线时旧版本的 XML 会被当成 "cached" 直接命中，于是两个版本的类参考
    混进同一个索引 —— 判据底座静默失真。
    """
    return os.path.join(CACHE_BASE, tag)


def fetch_one(args):
    path, tag = args
    dest = os.path.join(cache_dir(tag), path.replace("/", "__"))
    if os.path.exists(dest) and os.path.getsize(dest) > 200:
        return (path, "cached")
    last = ""
    for attempt in range(4):
        base = MIRRORS[attempt % len(MIRRORS)]
        url = base.format(tag=tag, path=path)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "curl/8"})
            with urllib.request.urlopen(req, timeout=45) as r:
                data = r.read()
            try:
                parsed = ET.fromstring(data)
                if parsed.tag != "class" or not parsed.get("name"):
                    raise ValueError("XML root is not <class name=...>")
            except ET.ParseError as pe:
                raise ValueError(f"XML parse failed (truncated?): {pe}") from pe
            os.makedirs(cache_dir(tag), exist_ok=True)
            with open(dest, "wb") as f:
                f.write(data)
            return (path, "ok")
        except Exception as e:  # noqa: BLE001
            last = type(e).__name__
            time.sleep(0.5 * (attempt + 1))
    return (path, "ERR " + last)


def collect(root):
    out = {"m": set(), "p": set(), "s": set(), "c": set(), "e": {}, "t": {}}
    for tag, key in (("methods", "m"), ("signals", "s")):
        node = root.find(tag)
        if node is None:
            continue
        for child in node:
            n = child.get("name")
            if n:
                out[key].add(n)
    # Godot 4.3 的类 XML 把「枚举成员」也放在 <constants> 里，
    # 用 enum="枚举名" 属性标注所属枚举（4.3 并没有 <enums> 段）
    consts = root.find("constants")
    if consts is not None:
        for child in consts:
            n = child.get("name")
            if not n:
                continue
            out["c"].add(n)
            ename = child.get("enum")
            if ename:
                out["e"].setdefault(ename, []).append(n)
    enums = root.find("enums")
    if enums is not None:  # 兼容 4.4+
        for en in enums:
            ename = en.get("name")
            if not ename:
                continue
            vals = [c.get("name") for c in en if c.get("name")]
            out["e"][ename] = sorted(set(out["e"].get(ename, [])) | set(vals))
    mem = root.find("members")
    if mem is not None:
        for child in mem:
            n = child.get("name")
            if n:
                out["p"].add(n)
                t = child.get("type") or ""
                if t:
                    out["t"][n] = t
            # Godot 文档生成器会把作为属性 getter/setter 的方法从 <methods> 中省略，
            # 只在 <member getter=... setter=...> 上标注；它们都是可调用的脚本方法。
            for acc in (child.get("getter"), child.get("setter")):
                if acc:
                    out["m"].add(acc)
    return out


def build_index(tag: str, paths=None, cache_base: str = CACHE_BASE, index_path: str = INDEX):
    cache = os.path.join(cache_base, tag)
    if paths is None:
        manifest_file = os.path.join(cache_base, tag + ".paths.json")
        manifest_in_dir = os.path.join(cache, "manifest.json")
        if os.path.exists(manifest_file):
            with io.open(manifest_file, encoding="utf-8") as f:
                paths = json.load(f)
        elif os.path.exists(manifest_in_dir):
            with io.open(manifest_in_dir, encoding="utf-8") as f:
                paths = json.load(f)
        else:
            raise RuntimeError("缺少类参考清单缓存（paths.json / manifest.json），拒绝扫描目录猜测清单")
    if not paths:
        raise RuntimeError("类参考清单为空，拒绝构建索引")

    paths = list(paths)
    missing = [p for p in paths
               if not os.path.exists(os.path.join(cache, p.replace("/", "__")))]
    if missing:
        raise RuntimeError(
            f"清单中有 {len(missing)} 个 XML 缓存缺失，拒绝构建残缺索引；首个缺失：{missing[0]}")

    classes = {}
    skipped = []
    for p in sorted(paths):
        path = os.path.join(cache, p.replace("/", "__"))
        try:
            root = ET.parse(path).getroot()
            if root.tag != "class" or not root.get("name"):
                raise ValueError("XML root is not <class name=...>")
        except Exception as e:  # noqa: BLE001
            skipped.append((p, f"{type(e).__name__}: {e}"))
            continue
        cname = root.get("name")
        if cname in classes:
            raise RuntimeError(f"不同 XML 解析出重复类名 {cname}（{p}），拒绝覆盖")
        c = collect(root)
        entry = {
            "inherits": root.get("inherits") or "",
            "m": " ".join(sorted(c["m"])),
            "p": " ".join(sorted(c["p"])),
            "s": " ".join(sorted(c["s"])),
            "c": " ".join(sorted(c["c"])),
        }
        if c["t"]:
            entry["t"] = " ".join(f"{k}:{v}" for k, v in sorted(c["t"].items()))
        if c["e"]:
            entry["e"] = ";".join(k + ":" + " ".join(sorted(v))
                                 for k, v in sorted(c["e"].items()))
        classes[cname] = entry

    if skipped:
        raise RuntimeError(
            f"{len(skipped)} 个 XML 解析失败，拒绝生成残缺索引；首个：{skipped[0]}")

    glob = classes.pop("@GlobalScope", None)
    global_entry = {"m": "", "c": "", "e": ""}
    if glob:
        global_entry = {"m": glob["m"], "c": glob["c"], "e": glob.get("e", "")}

    singletons = {
        "Input": "Input", "IP": "IP", "OS": "OS", "Engine": "Engine",
        "ProjectSettings": "ProjectSettings", "Performance": "Performance",
        "Time": "Time", "TranslationServer": "TranslationServer",
        "DisplayServer": "DisplayServer", "RenderingServer": "RenderingServer",
        "PhysicsServer2D": "PhysicsServer2D", "PhysicsServer3D": "PhysicsServer3D",
        "NavigationServer2D": "NavigationServer2D",
        "NavigationServer3D": "NavigationServer3D", "AudioServer": "AudioServer",
        "ResourceLoader": "ResourceLoader", "ResourceSaver": "ResourceSaver",
        "JavaScriptBridge": "JavaScriptBridge", "NativeMenu": "NativeMenu",
        "WorkerThreadPool": "WorkerThreadPool", "Geometry2D": "Geometry2D",
        "Geometry3D": "Geometry3D", "Marshalls": "Marshalls",
    }

    out = {
        "version": tag.replace("-stable", ""),
        "source": (f"godotengine/godot @ {tag}: doc/classes/*.xml + "
                   "modules/*/doc_classes/*.xml + platform/*/doc_classes/*.xml"),
        "class_count": len(classes),
        "classes": classes,
        "global": global_entry,
        "singletons": singletons,
    }
    os.makedirs(os.path.dirname(os.path.abspath(index_path)), exist_ok=True)
    tmp_index = index_path + ".tmp"
    with io.open(tmp_index, "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
        f.write("\n")
    os.replace(tmp_index, index_path)
    print(f"索引已生成: {index_path}")
    print(f"  类数量: {len(classes)}  文件大小: {os.path.getsize(index_path)} 字节")
    return out


def run_selftest() -> int:
    """离线自检 collect 解析与 build_index 完整性/原子替换保证（不访问网络、不碰正式索引）。"""
    import tempfile
    failures = 0

    def check(desc, cond):
        nonlocal failures
        if cond:
            print(f"[ ok ] {desc}")
        else:
            print(f"[FAIL] {desc}")
            failures += 1

    xml_str = """<class name="DemoNode" inherits="Node">
      <methods><method name="real_method"/></methods>
      <members>
        <member name="hp" type="int" getter="get_hp" setter="set_hp"/>
      </members>
      <constants><constant name="MODE_A" value="0" enum="Mode"/></constants>
    </class>"""
    c = collect(ET.fromstring(xml_str))
    check("getter/setter 收进方法集合 m", {"get_hp", "set_hp", "real_method"}.issubset(c["m"]))
    check("属性名与类型仍正确记录", "hp" in c["p"] and c["t"].get("hp") == "int")
    check("枚举常量同时进 c 与 e", "MODE_A" in c["c"] and "MODE_A" in c["e"].get("Mode", []))

    with tempfile.TemporaryDirectory() as td:
        tag = "9.9.9-selftest"
        cdir = os.path.join(td, tag)
        os.makedirs(cdir)
        idx_file = os.path.join(td, "index.json")
        with io.open(idx_file, "w", encoding="utf-8") as f:
            f.write("{\"sentinel\": true}\n")
        p1 = "doc/classes/OnlyGood.xml"
        good_xml = ('<?xml version="1.0" encoding="utf-8"?>\n'
                    '<class name="OnlyGood" inherits="RefCounted">'
                    '<members><member name="hp" getter="get_hp" setter="set_hp"/></members></class>')
        with io.open(os.path.join(cdir, p1.replace("/", "__")), "w", encoding="utf-8") as f:
            f.write(good_xml)
        with io.open(os.path.join(cdir, "doc__classes__Stray.xml"), "w", encoding="utf-8") as f:
            f.write('<class name="StrayClass"></class>')

        missing_raised = False
        try:
            build_index(tag, paths=[p1, "doc/classes/Missing.xml"], cache_base=td, index_path=idx_file)
        except RuntimeError:
            missing_raised = True
        check("清单缺文件时拒绝构建且不覆盖已有索引",
              missing_raised and io.open(idx_file, encoding="utf-8").read() == '{"sentinel": true}\n')

        p2 = "doc/classes/Broken.xml"
        with io.open(os.path.join(cdir, p2.replace("/", "__")), "w", encoding="utf-8") as f:
            f.write("<class name='Broken'>")
        corrupt_raised = False
        try:
            build_index(tag, paths=[p1, p2], cache_base=td, index_path=idx_file)
        except RuntimeError:
            corrupt_raised = True
        check("坏 XML 时拒绝构建且不覆盖已有索引",
              corrupt_raised and io.open(idx_file, encoding="utf-8").read() == '{"sentinel": true}\n')

        out = build_index(tag, paths=[p1], cache_base=td, index_path=idx_file)
        raw = open(idx_file, "rb").read()
        check("按清单构建（忽略目录多余 XML）且输出 LF 原子写入",
              "OnlyGood" in out["classes"] and "StrayClass" not in out["classes"]
              and b"\r" not in raw and b"set_hp" in raw)

    print(f"\nfetch_godot_api 自检: {6 - failures}/6 通过")
    return 1 if failures else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="4.7.2-stable")
    ap.add_argument("--index-only", action="store_true")
    ap.add_argument("--selftest", action="store_true",
                    help="离线运行解析与构建完整性自检（不访问网络）")
    args = ap.parse_args()

    if args.selftest:
        return run_selftest()

    paths = None
    if not args.index_only:
        paths = list_paths(args.tag)
        print(f"目标类参考 XML: {len(paths)} 个")
        os.makedirs(cache_dir(args.tag), exist_ok=True)
        with io.open(os.path.join(cache_dir(args.tag), "manifest.json"), "w", encoding="utf-8", newline="\n") as mf:
            json.dump(paths, mf)
        ok = bad = 0
        errors = []
        with ThreadPoolExecutor(max_workers=12) as ex:
            for p, st in ex.map(fetch_one, [(x, args.tag) for x in paths]):
                if st in ("ok", "cached"):
                    ok += 1
                else:
                    bad += 1
                    errors.append((p, st))
        print(f"下载完成: {ok} 成功 / {bad} 失败")
        for p, st in errors[:10]:
            print("   ", st, p)
        if bad > 0 or ok != len(paths):
            print("存在下载失败项，拒绝构建并覆盖正式索引；请网络恢复后重跑（已有缓存会命中复用）。")
            return 2
    build_index(args.tag, paths=paths)
    return 0


if __name__ == "__main__":
    sys.exit(main())
