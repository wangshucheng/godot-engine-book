#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""重建 Godot 类参考索引 tools/godot_api_index.json。

步骤：
  1. 通过 GitHub tree API 列出 godotengine/godot@<tag> 下所有类参考 XML；
  2. 并行下载（按 MIRRORS 列表顺序依次回落：首项 github.com raw，随后 gcore / fastly / cdn.jsdelivr CDN）；
  3. 解析成紧凑索引（类 → 方法 / 属性 / 信号及参数类型签名 sg / 常量 / 枚举 / 属性类型）。

用法:
    python tools/fetch_godot_api.py                # 用默认 tag 4.7.2-stable
    python tools/fetch_godot_api.py --tag 4.7-stable  # 换基线
    python tools/fetch_godot_api.py --index-only    # 只用已下载的 XML 重建索引

注意：raw.githubusercontent.com 在部分网络下不可达，本脚本镜像首项使用
      https://github.com/godotengine/godot/raw/refs/tags/<tag>/... ，不可达时再依次走 jsDelivr 镜像。
"""
import argparse
import io
import json
import os
import re
import sys
import tempfile
import time
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE_BASE = os.path.join(ROOT, ".audit-tmp", "classxml")
INDEX = os.path.join(ROOT, "tools", "godot_api_index.json")
MIN_MANIFEST_PATHS = 500


def _is_valid_manifest_paths(obj) -> bool:
    if not isinstance(obj, list) or len(obj) < MIN_MANIFEST_PATHS:
        return False
    seen = set()
    for p in obj:
        if not isinstance(p, str) or not p.endswith(".xml"):
            return False
        if not (p.startswith("doc/classes/") or "/doc_classes/" in p or p.startswith("editor/doc_classes/")):
            return False
        if p.startswith("/") or ".." in p.split("/") or "\\" in p:
            return False
        if p in seen:
            return False
        seen.add(p)
    return True


def _is_valid_explicit_paths(paths) -> bool:
    if not isinstance(paths, list) or not paths:
        return False
    if not all(isinstance(p, str) and p.endswith(".xml") for p in paths):
        return False
    return len(set(paths)) == len(paths)


def _atomic_write_text(path: str, text: str):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp_name = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=directory, delete=False) as f:
            tmp_name = f.name
            f.write(text)
        os.replace(tmp_name, path)
        tmp_name = None
    finally:
        if tmp_name and os.path.exists(tmp_name):
            try:
                os.remove(tmp_name)
            except OSError:
                pass


def _atomic_write_json(path: str, obj, compact: bool = False):
    if compact:
        text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    else:
        text = json.dumps(obj, ensure_ascii=False)
    _atomic_write_text(path, text + "\n")


def _atomic_write_bytes(path: str, data: bytes):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp_name = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=directory, delete=False) as f:
            tmp_name = f.name
            f.write(data)
        os.replace(tmp_name, path)
        tmp_name = None
    finally:
        if tmp_name and os.path.exists(tmp_name):
            try:
                os.remove(tmp_name)
            except OSError:
                pass


def _is_valid_class_xml_file(path: str) -> bool:
    if not os.path.isfile(path):
        return False
    try:
        root = ET.parse(path).getroot()
    except Exception:
        return False
    return root.tag == "class" and bool(root.get("name"))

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
        try:
            with io.open(cache, encoding="utf-8") as f:
                cached_obj = json.load(f)
        except Exception as e:  # noqa: BLE001
            print(f"  清单缓存 JSON 损坏（{type(e).__name__}），视为缓存未命中并重新拉取…")
        else:
            if _is_valid_manifest_paths(cached_obj):
                return list(cached_obj)
            print("  清单缓存内容无效（非列表、路径不合法、重复或不足 500 条），视为缓存未命中并重新拉取…")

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
    if not _is_valid_manifest_paths(want):
        raise RuntimeError(f"类参考清单数量或格式异常（{len(want)}），拒绝写入缓存")
    _atomic_write_json(cache, want)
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
    if _is_valid_class_xml_file(dest):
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
            _atomic_write_bytes(dest, data)
            return (path, "ok")
        except Exception as e:  # noqa: BLE001
            last = type(e).__name__
            time.sleep(0.5 * (attempt + 1))
    return (path, "ERR " + last)


def collect(root):
    out = {"m": set(), "p": set(), "s": set(), "c": set(), "e": {}, "t": {}, "sg": {}}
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
    sigs = root.find("signals")
    if sigs is not None:
        for s in sigs:
            sname = s.get("name")
            if not sname:
                continue
            ps = list(s.findall("param"))
            ps.sort(key=lambda prm: int(prm.get("index", "0") or 0))
            out["sg"][sname] = [prm.get("type") or "Variant" for prm in ps]
    return out


def build_index(tag: str, paths=None, cache_base: str = None, index_path: str = None):
    cache_base = CACHE_BASE if cache_base is None else cache_base
    index_path = INDEX if index_path is None else index_path
    cache = os.path.join(cache_base, tag)
    if paths is None:
        manifest_file = os.path.join(cache_base, tag + ".paths.json")
        manifest_in_dir = os.path.join(cache, "manifest.json")
        src = None
        if os.path.exists(manifest_file):
            src = manifest_file
        elif os.path.exists(manifest_in_dir):
            src = manifest_in_dir
        else:
            raise RuntimeError("缺少类参考清单缓存（paths.json / manifest.json），拒绝扫描目录猜测清单")
        try:
            with io.open(src, encoding="utf-8") as f:
                paths = json.load(f)
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"清单缓存 JSON 解析失败（{src}）：{e}") from e
        if not _is_valid_manifest_paths(paths):
            raise RuntimeError("类参考清单缓存无效（非列表、路径不合法、有重复或不足 500 条），拒绝构建残缺索引")
    elif not _is_valid_explicit_paths(paths):
        raise RuntimeError("显式传入的 paths 必须是非空、无重复路径的 .xml 字符串列表")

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
        if c.get("sg"):
            entry["sg"] = dict(sorted(c["sg"].items()))
        classes[cname] = entry

    if skipped:
        raise RuntimeError(
            f"{len(skipped)} 个 XML 解析失败，拒绝生成残缺索引；首个：{skipped[0]}")

    pseudo_entries = []
    for pseudo_key in [k for k in list(classes.keys()) if k.startswith("@")]:
        pseudo_entries.append(classes.pop(pseudo_key))
    gm_set, gc_set, ge_map = set(), set(), {}
    sg_map = {}
    for pe in pseudo_entries:
        sg_map.update(pe.get("sg") or {})
        gm_set.update(pe["m"].split())
        gc_set.update(pe["c"].split())
        for item in (pe.get("e") or "").split(";"):
            if not item or ":" not in item:
                continue
            ename, evals = item.split(":", 1)
            ge_map.setdefault(ename, set()).update(v for v in evals.split() if v)
    global_entry = {
        "m": " ".join(sorted(gm_set)),
        "c": " ".join(sorted(gc_set)),
        "e": ";".join(k + ":" + " ".join(sorted(v)) for k, v in sorted(ge_map.items())),
    }
    if sg_map:
        global_entry["sg"] = dict(sorted(sg_map.items()))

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
    _atomic_write_json(index_path, out, compact=True)
    print(f"索引已生成: {index_path}")
    print(f"  类数量: {len(classes)}  文件大小: {os.path.getsize(index_path)} 字节")
    return out


def run_selftest() -> int:
    """离线自检 collect、manifest 缓存完整性、XML 缓存校验、伪类合并与原子写入（不碰网络与正式索引）。"""
    import tempfile
    from unittest import mock

    failures = 0
    total = 0

    def check(desc, cond):
        nonlocal failures, total
        total += 1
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
        sentinel = '{"sentinel": true}\n'
        with io.open(idx_file, "w", encoding="utf-8") as f:
            f.write(sentinel)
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
              missing_raised and io.open(idx_file, encoding="utf-8").read() == sentinel)

        p2 = "doc/classes/Broken.xml"
        with io.open(os.path.join(cdir, p2.replace("/", "__")), "w", encoding="utf-8") as f:
            f.write("<class name='Broken'>")
        corrupt_raised = False
        try:
            build_index(tag, paths=[p1, p2], cache_base=td, index_path=idx_file)
        except RuntimeError:
            corrupt_raised = True
        check("坏 XML 时拒绝构建且不覆盖已有索引",
              corrupt_raised and io.open(idx_file, encoding="utf-8").read() == sentinel)

        out = build_index(tag, paths=[p1], cache_base=td, index_path=idx_file)
        raw = open(idx_file, "rb").read()
        check("按清单构建（忽略目录多余 XML）且输出 LF 原子写入",
              "OnlyGood" in out["classes"] and "StrayClass" not in out["classes"]
              and b"\r" not in raw and b"set_hp" in raw)

        # -- 新增：manifest 文件（paths=None）完整性强制 >=500 且坏 JSON 转 RuntimeError --
        manifest_path = os.path.join(td, tag + ".paths.json")
        try:
            with io.open(manifest_path, "w", encoding="utf-8") as f:
                json.dump([p1], f)
            one_item_raised = False
            try:
                build_index(tag, paths=None, cache_base=td, index_path=idx_file)
            except RuntimeError:
                one_item_raised = True
            check("paths=None 读 manifest 只有 1 条时拒绝构建且不覆盖原索引",
                  one_item_raised and io.open(idx_file, encoding="utf-8").read() != "")
            # 注意：out 上一次刚写过 OnlyGood 索引，先把哨兵写回再验证不被 1 条清单覆盖
            with io.open(idx_file, "w", encoding="utf-8") as f:
                f.write(sentinel)
            one_item_raised2 = False
            try:
                build_index(tag, paths=None, cache_base=td, index_path=idx_file)
            except RuntimeError:
                one_item_raised2 = True
            check("1 条 manifest 拒绝且保留哨兵索引原文",
                  one_item_raised2 and io.open(idx_file, encoding="utf-8").read() == sentinel)

            with io.open(manifest_path, "w", encoding="utf-8") as f:
                f.write('{"broken": ')
            bad_json_raised = False
            try:
                build_index(tag, paths=None, cache_base=td, index_path=idx_file)
            except RuntimeError:
                bad_json_raised = True
            except Exception:
                bad_json_raised = False
            check("坏 JSON manifest 抛 RuntimeError 且不覆盖原索引",
                  bad_json_raised and io.open(idx_file, encoding="utf-8").read() == sentinel)
        except Exception:
            check("manifest 缓存校验测试块可执行", False)

        # -- 新增：list_paths 对坏 JSON / 短清单缓存视为失效并联网重拉后原子重写缓存 --
        try:
            global CACHE_BASE
            with tempfile.TemporaryDirectory() as cbase:
                tag2 = "9.9.8-listtest"
                with io.open(os.path.join(cbase, tag2 + ".paths.json"), "w", encoding="utf-8") as f:
                    f.write('{"broken json')
                fake_paths = [f"doc/classes/C{i:04d}.xml" for i in range(600)]
                fake_tree = {"truncated": False, "tree": [{"type": "blob", "path": p} for p in fake_paths]}

                class FakeResp:
                    def __enter__(self):
                        return self

                    def __exit__(self, *a):
                        return False

                    def read(self):
                        return json.dumps(fake_tree).encode("utf-8")

                # json.load(r) 在 list_paths 使用；支持 read() 的字节流即可由 json.load 处理
                with mock.patch.object(sys.modules[__name__], "CACHE_BASE", cbase), \
                        mock.patch("urllib.request.urlopen", return_value=FakeResp()) as m_open:
                    got_paths = list_paths(tag2)
                    raw_cache = json.loads(io.open(os.path.join(cbase, tag2 + ".paths.json"), encoding="utf-8").read())
                check("坏 JSON 清单缓存不抛异常而触发联网重拉并原子重写",
                      len(got_paths) == 600 and raw_cache == fake_paths and m_open.called)
        except Exception as exc:
            check(f"list_paths 坏缓存自愈测试可执行（{type(exc).__name__}）", False)

        # -- 新增：fetch_one 缓存 XML 内容完整性校验（坏 XML 重下、好缓存直接命中） --
        try:
            with tempfile.TemporaryDirectory() as cbase:
                tag3 = "9.9.7-fetchtest"
                rel_xml = "doc/classes/CacheCheck.xml"
                cdir3 = os.path.join(cbase, tag3)
                os.makedirs(cdir3)
                dest3 = os.path.join(cdir3, rel_xml.replace("/", "__"))
                bad_cached = "<not_class>" + ("x" * 300) + "</not_class>"
                with io.open(dest3, "w", encoding="utf-8") as f:
                    f.write(bad_cached)

                class XmlResp:
                    def __enter__(self):
                        return self

                    def __exit__(self, *a):
                        return False

                    def read(self):
                        return b'<class name="CacheCheckReal" inherits="Node"></class>'

                with mock.patch.object(sys.modules[__name__], "CACHE_BASE", cbase), \
                        mock.patch("urllib.request.urlopen", return_value=XmlResp()) as m_dl:
                    st1 = fetch_one((rel_xml, tag3))
                parsed_after = ET.parse(dest3).getroot()
                # 现在缓存已是合法 XML，再调 fetch_one 应命中 cached 且不访问网络
                with mock.patch.object(sys.modules[__name__], "CACHE_BASE", cbase), \
                        mock.patch("urllib.request.urlopen", side_effect=AssertionError("不应访问网络")):
                    st2 = fetch_one((rel_xml, tag3))
                check("损坏 >200B 的 XML 缓存被识别并重下，修复后的合法缓存命中复用",
                      st1[1] == "ok" and parsed_after.tag == "class" and parsed_after.get("name") == "CacheCheckReal"
                      and st2[1] == "cached")
        except Exception as exc:
            check(f"fetch_one XML 缓存校验测试可执行（{type(exc).__name__}）", False)

        # -- 新增：@GDScript 伪类方法合并进 global.m 且 classes 不含任何 @ 伪类 --
        try:
            with tempfile.TemporaryDirectory() as cbase:
                tag4 = "9.9.6-pseudo"
                cdir4 = os.path.join(cbase, tag4)
                os.makedirs(cdir4)
                real_p = "doc/classes/RealNode.xml"
                gs_p = "modules/gdscript/doc_classes/@GDScript.xml"
                glob_p = "doc/classes/@GlobalScope.xml"
                docs = {
                    real_p: '<class name="RealNode" inherits="Node"><methods><method name="real_m"/></methods></class>',
                    gs_p: ('<class name="@GDScript"><methods>'
                           '<method name="print_debug"/><method name="get_stack"/>'
                           '<method name="is_instance_of"/><method name="type_exists"/>'
                           '</methods></class>'),
                    glob_p: '<class name="@GlobalScope"><methods><method name="global_fn"/></methods></class>',
                }
                for rel, xml_t in docs.items():
                    with io.open(os.path.join(cdir4, rel.replace("/", "__")), "w", encoding="utf-8") as f:
                        f.write(xml_t)
                out4 = build_index(tag4, paths=[real_p, gs_p, glob_p], cache_base=cbase,
                                   index_path=os.path.join(cbase, "idx4.json"))
                gm = set(out4["global"]["m"].split())
                check("@GDScript 与 @GlobalScope 方法并入 global.m",
                      {"print_debug", "get_stack", "is_instance_of", "type_exists", "global_fn"}.issubset(gm))
                check("@GDScript/@GlobalScope 伪类不留在 classes 且 class_count 只计真类",
                      not any(k.startswith("@") for k in out4["classes"])
                      and set(out4["classes"].keys()) == {"RealNode"}
                      and out4["class_count"] == 1)
        except Exception as exc:
            check(f"@GDScript 伪类合并测试可执行（{type(exc).__name__}）", False)

    # Boundary 推进自检：信号参数签名入索引（sg）
    sig_xml = ('<class name="SigOwner" inherits="Node"><signals>'
               '<signal name="moved"><param name="vel" type="Vector2" index="1"/>'
               '<param name="id" type="int" index="0"/></signal>'
               '<signal name="done"/></signals></class>')
    csig = collect(ET.fromstring(sig_xml))
    check("collect 按 index 顺序收集信号参数类型到 sg", csig.get("sg", {}).get("moved") == ["int", "Vector2"]
          and csig.get("sg", {}).get("done") == [])
    with tempfile.TemporaryDirectory() as tds:
        rel_s = "doc/classes/SigOwner.xml"
        sp = os.path.join(tds, "9.9.5-sig", rel_s.replace("/", "__"))
        os.makedirs(os.path.dirname(sp), exist_ok=True)
        with io.open(sp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(sig_xml)
        idx_s = os.path.join(tds, "idx_sig.json")
        try:
            out_s = build_index("9.9.5-sig", paths=[rel_s], cache_base=tds, index_path=idx_s)
            sg_out = out_s["classes"]["SigOwner"].get("sg", {}).get("moved")
        except Exception:
            sg_out = None
        check("build_index 输出类条目带信号签名 sg 且落盘可回读", sg_out == ["int", "Vector2"]
              and json.loads(io.open(idx_s, encoding="utf-8").read())["classes"]["SigOwner"].get("sg", {}).get("done") == [])

    print(f"\nfetch_godot_api 自检: {total - failures}/{total} 通过")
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
        try:
            paths = list_paths(args.tag)
        except Exception as exc:  # noqa: BLE001
            print(f"取类参考清单失败，拒绝构建索引：{exc}", file=sys.stderr)
            return 2
        if not _is_valid_manifest_paths(paths):
            print("类参考清单校验失败，拒绝构建索引", file=sys.stderr)
            return 2
        print(f"目标类参考 XML: {len(paths)} 个")
        _atomic_write_json(os.path.join(cache_dir(args.tag), "manifest.json"), paths)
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
