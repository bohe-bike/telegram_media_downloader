#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Peach 标签清洗与标准化引擎（基于 NFO 元数据，纯标准库）

功能：
1. 读取媒体库内所有 .nfo 文件，提取 <tag> 与 <genre> 标签。
2. 按 rules 配置执行黑名单过滤、同义词映射、路径自动补标、去重排序。
3. 可选：为尚无 .nfo 的无番号视频生成轻量 .nfo，支持通过 metadata_provider
   注入标题、简介 (<plot>)、制作方/作者 (<studio>) 与额外标签。
4. 默认 Dry-Run 仅返回差异预览；执行写入前自动备份原文件（可开关）。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from uuid import uuid4

from .classifier import VIDEO_EXTS
from .transfer import ScanProgress


@dataclass
class TagChangeItem:
    nfo_path: str
    action: str  # UPDATE_NFO / CREATE_NFO / NO_CHANGE / ERROR
    after_tags: List[str] = field(default_factory=list)
    added: List[str] = field(default_factory=list)
    removed: List[str] = field(default_factory=list)
    error: str = ""


def load_rules(rules_path: Path) -> Dict[str, Any]:
    with rules_path.open("r", encoding="utf-8") as f:
        return json.load(f)


def validate_rules(rules: Dict[str, Any]) -> None:
    def strings(items, field_name):
        if not isinstance(items, list) or not all(isinstance(t, str) for t in items):
            raise ValueError(f"{field_name} 应为字符串数组")

    def check_regex(pattern, field_name):
        try:
            re.compile(pattern, re.IGNORECASE)
        except (re.error, OverflowError) as exc:
            raise ValueError(f"{field_name} 正则表达式无效，{exc}") from exc

    if not isinstance(rules, dict) or not rules:
        raise ValueError("规则应为非空 JSON 对象")
    if rules.get("nfo_tag_element", "tag") not in ("tag", "genre"):
        raise ValueError("nfo_tag_element 应为 tag 或 genre")
    for name in ("also_clean_genre", "keep_unmapped_tags"):
        if not isinstance(rules.get(name, True), bool):
            raise ValueError(f"{name} 应为布尔值")
    for name in ("blacklist_exact", "blacklist_regex"):
        strings(rules.get(name, []), name)
    for index, pattern in enumerate(rules.get("blacklist_regex", [])):
        check_regex(pattern, f"blacklist_regex[{index}]")
    mapping = rules.get("synonym_map", {})
    if not isinstance(mapping, dict):
        raise ValueError("synonym_map 应为对象")
    for name, aliases in mapping.items():
        strings(aliases, f"synonym_map.{name}")
    for name, key in (("path_auto_tags", "path_contains"), ("filename_auto_tags", "regex")):
        entries = rules.get(name, [])
        if not isinstance(entries, list):
            raise ValueError(f"{name} 应为数组")
        for index, entry in enumerate(entries):
            field_name = f"{name}[{index}]"
            if not isinstance(entry, dict) or not isinstance(entry.get(key), str):
                raise ValueError(f"请检查 {field_name}.{key}")
            strings(entry.get("tags"), field_name + ".tags")
            if key == "regex":
                check_regex(entry[key].strip(), field_name)


def write_atomic(path: Path, content: bytes, *, create: bool = False, mode_from: Path | None = None) -> None:
    temp = path.with_name(f".peach-{uuid4().hex}.tmp")
    try:
        with temp.open("xb") as stream:
            stream.write(content)
        if mode_from:
            shutil.copymode(mode_from, temp)
        if create:
            os.link(temp, path)
        else:
            if path.exists():
                shutil.copymode(path, temp)
            temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def save_rules(rules_path: Path, rules: Dict[str, Any]) -> None:
    validate_rules(rules)
    rules_path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(rules_path, json.dumps(rules, ensure_ascii=False, indent=2).encode("utf-8"))


def _normalize_lookup(rules: Dict[str, Any]) -> Tuple[Set[str], List[re.Pattern], Dict[str, str]]:
    blacklist_exact = {t.strip().lower() for t in rules.get("blacklist_exact", []) if t.strip()}
    blacklist_regex = [re.compile(p, re.IGNORECASE) for p in rules.get("blacklist_regex", []) if p.strip()]
    synonym_map: Dict[str, str] = {}
    for canonical, aliases in rules.get("synonym_map", {}).items():
        canonical_clean = canonical.strip()
        if not canonical_clean:
            continue
        synonym_map[canonical_clean.lower()] = canonical_clean
        for alias in aliases:
            if alias.strip():
                synonym_map[alias.strip().lower()] = canonical_clean
    return blacklist_exact, blacklist_regex, synonym_map


def infer_tags_from_path(file_path: Path, library_root: Path, rules: Dict[str, Any]) -> List[str]:
    """根据文件在媒体库中的相对路径匹配预设的基础标签。"""
    try:
        rel = str(file_path.relative_to(library_root)).replace("\\", "/").lower()
    except ValueError:
        rel = str(file_path).replace("\\", "/").lower()

    inferred: List[str] = []
    for rule in rules.get("path_auto_tags", []):
        pattern = rule.get("path_contains", "").strip().lower()
        tags = rule.get("tags", [])
        if pattern and pattern in rel:
            for t in tags:
                if t not in inferred:
                    inferred.append(t)

    fname_lower = file_path.name.lower()
    for rule in rules.get("filename_auto_tags", []):
        regex = rule.get("regex", "").strip()
        tags = rule.get("tags", [])
        if regex and re.search(regex, fname_lower, re.IGNORECASE):
            for t in tags:
                if t not in inferred:
                    inferred.append(t)

    return inferred


def clean_tag_list(
    raw_tags: List[str],
    extra_tags: List[str],
    rules: Dict[str, Any],
    lookup=None,
) -> List[str]:
    blacklist_exact, blacklist_regex, synonym_map = lookup or _normalize_lookup(rules)
    keep_unmapped = bool(rules.get("keep_unmapped_tags", True))

    result: List[str] = []
    seen_lower: Set[str] = set()

    def add_tag(tag: str) -> None:
        t = tag.strip()
        if not t:
            return
        low = t.lower()
        if low in blacklist_exact:
            return
        if any(pat.search(t) for pat in blacklist_regex):
            return
        mapped = synonym_map.get(low)
        if mapped:
            final = mapped
        elif keep_unmapped:
            final = t
        else:
            return
        final_low = final.lower()
        if final_low not in seen_lower:
            seen_lower.add(final_low)
            result.append(final)

    for t in extra_tags:
        add_tag(t)
    for t in raw_tags:
        add_tag(t)

    result.sort(key=lambda x: (0 if "/" in x else 1, x.lower()))
    return result


def _indent_xml(elem: ET.Element, level: int = 0) -> None:
    i = "\n" + level * "  "
    if len(elem):
        if not elem.text or not elem.text.strip():
            elem.text = i + "  "
        for child in elem:
            _indent_xml(child, level + 1)
        if not child.tail or not child.tail.strip():
            child.tail = i
    if level and (not elem.tail or not elem.tail.strip()):
        elem.tail = i


def rules_fingerprint(rules: Dict[str, Any]) -> str:
    raw = json.dumps(rules, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _parse_nfo_tags(nfo_path: Path) -> Dict[str, Any]:
    try:
        tree = ET.parse(nfo_path)
        root = tree.getroot()
    except Exception as exc:
        return {"error": f"XML解析失败: {exc}", "tag": [], "genre": []}
    return {
        "error": "",
        "tag": [el.text.strip() for el in root.findall("tag") if el.text and el.text.strip()],
        "genre": [el.text.strip() for el in root.findall("genre") if el.text and el.text.strip()],
        "has_tag": root.find("tag") is not None,
        "has_genre": root.find("genre") is not None,
    }


def _safe_call_metadata_provider(
    provider: Callable[[Path], Optional[Dict[str, Any]]] | None,
    vid: Path,
) -> Optional[Dict[str, Any]]:
    if provider is None:
        return None
    try:
        data = provider(vid)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def process_library_tags(
    library_root: Path,
    rules: Dict[str, Any],
    create_missing_nfo: bool = False,
    execute: bool = False,
    backup_nfo: bool = True,
    progress: ScanProgress | None = None,
    file_index: Any = None,
    force_recheck: bool = False,
    collect_all: bool = False,
    expected_preview_id: str | None = None,
    metadata_provider: Callable[[Path], Optional[Dict[str, Any]]] | None = None,
    task_store: Any = None,
) -> Dict[str, Any]:
    """扫描媒体库，清洗已有 .nfo 的标签，并可选为无 .nfo 视频创建基础 .nfo。"""
    if execute and expected_preview_id:
        check = process_library_tags(
            library_root,
            rules,
            create_missing_nfo=create_missing_nfo,
            execute=False,
            backup_nfo=backup_nfo,
            progress=progress,
            file_index=file_index,
            force_recheck=force_recheck,
            collect_all=True,
            metadata_provider=metadata_provider,
        )
        if check.get("preview_id") != expected_preview_id:
            raise ValueError("规则或 NFO 文件已被修改，请重新预览后再写入")

    progress = progress or ScanProgress()
    progress.stage = "清洗标签" if execute else "预览标签"
    changes: List[TagChangeItem] = []
    nfo_fingerprints: List[str] = []
    meta_fingerprints: List[str] = []
    stats = {
        "scanned_nfo": 0,
        "updated_nfo": 0,
        "created_nfo": 0,
        "unchanged": 0,
        "errors": 0,
    }

    if not library_root.exists():
        return {"stats": stats, "changes": [], "error": f"媒体库目录不存在: {library_root}"}

    validate_rules(rules)
    rules_ver = rules_fingerprint(rules)
    lookup = _normalize_lookup(rules)
    skip_dirs = {"99_图片_图集", ".git", "@eadir", "$recycle.bin"}
    tag_field = rules.get("nfo_tag_element", "tag")
    fields = ("tag", "genre") if rules.get("also_clean_genre", True) else (tag_field,)
    stopped_early = False

    def record(change: TagChangeItem) -> None:
        key = {"CREATE_NFO": "created_nfo", "UPDATE_NFO": "updated_nfo", "ERROR": "errors"}[change.action]
        stats[key] += 1
        if collect_all or len(changes) < 300:
            changes.append(change)

    def apply_change(path: Path, root: ET.Element | None, change: TagChangeItem) -> None:
        if not execute:
            record(change)
            return
        create = change.action == "CREATE_NFO"
        try:
            prev_st = None
            if not create and path.exists():
                prev_st = path.stat(follow_symlinks=False)
            if root is None:
                tree = ET.parse(path)
                root = tree.getroot()
            created_backup = False
            backup_path = path.with_suffix(".nfo.bak")
            backup_st = None
            if backup_nfo and not create:
                if backup_path.is_symlink() or (backup_path.exists() and not backup_path.is_file()):
                    raise OSError("备份位置不是普通文件")
                if not backup_path.exists():
                    write_atomic(backup_path, path.read_bytes(), create=True, mode_from=path)
                    created_backup = True
                    try:
                        backup_st = backup_path.stat(follow_symlinks=False)
                    except OSError:
                        backup_st = None
            for name in fields:
                for el in root.findall(name):
                    root.remove(el)
            for tag in change.after_tags:
                ET.SubElement(root, tag_field).text = tag
            _indent_xml(root)
            write_atomic(path, ET.tostring(root, encoding="utf-8", xml_declaration=True), create=create)
            if task_store is not None:
                try:
                    new_st = path.stat(follow_symlinks=False)
                    if not create and prev_st is not None:
                        task_store.record_file_mutation(
                            path=str(path),
                            kind="tag_clean",
                            prev_dev=str(prev_st.st_dev),
                            prev_ino=str(prev_st.st_ino),
                            prev_size=int(prev_st.st_size),
                            prev_mtime_ns=int(prev_st.st_mtime_ns),
                            new_dev=str(new_st.st_dev),
                            new_ino=str(new_st.st_ino),
                            new_size=int(new_st.st_size),
                            new_mtime_ns=int(new_st.st_mtime_ns),
                            backup_path=str(backup_path) if created_backup else "",
                            backup_dev=str(backup_st.st_dev) if backup_st is not None else "",
                            backup_ino=str(backup_st.st_ino) if backup_st is not None else "",
                            backup_size=int(backup_st.st_size) if backup_st is not None else 0,
                            backup_mtime_ns=int(backup_st.st_mtime_ns) if backup_st is not None else 0,
                        )
                    elif create:
                        task_store.record_file_mutation(
                            path=str(path),
                            kind="tag_clean_create",
                            prev_dev="",
                            prev_ino="",
                            prev_size=0,
                            prev_mtime_ns=0,
                            new_dev=str(new_st.st_dev),
                            new_ino=str(new_st.st_ino),
                            new_size=int(new_st.st_size),
                            new_mtime_ns=int(new_st.st_mtime_ns),
                        )
                except Exception:
                    pass
            if file_index is not None:
                try:
                    file_index.record_nfo_write(path)
                except Exception:
                    pass
        except OSError as exc:
            record(TagChangeItem(str(path), "ERROR", error=f"写入失败: {exc}"))
            return
        record(change)

    for dirpath_str, dirnames, filenames in os.walk(library_root):
        if execute:
            if progress.is_cancelled():
                stopped_early = True
                break
        else:
            progress.check_cancelled()
        progress.directories += 1
        dirpath = Path(dirpath_str)
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d.lower() not in skip_dirs]

        files = [dirpath / fn for fn in filenames if not fn.startswith(".")]
        files = [f for f in files if (f.suffix.lower() == ".nfo" or f.suffix.lower() in VIDEO_EXTS) and not f.is_symlink()]
        nfo_files = {f.stem.lower(): f for f in files if f.suffix.lower() == ".nfo"}
        video_files = [f for f in files if f.suffix.lower() in VIDEO_EXTS]

        # 1) 清洗已有 NFO
        for nfo_path in nfo_files.values():
            if execute:
                if progress.is_cancelled():
                    stopped_early = True
                    break
            else:
                progress.check_cancelled()
            progress.files += 1
            stats["scanned_nfo"] += 1
            try:
                nst = nfo_path.stat(follow_symlinks=False)
                nfo_fingerprints.append(f"{nfo_path}|{nst.st_size}|{nst.st_mtime_ns}")
            except OSError:
                pass
            root = None
            if not execute and file_index is not None:
                parsed = file_index.get_nfo_parsed(
                    nfo_path,
                    _parse_nfo_tags,
                    force_recheck=force_recheck,
                    progress=progress,
                )
                if parsed.get("error"):
                    record(TagChangeItem(nfo_path=str(nfo_path), action="ERROR", error=parsed["error"]))
                    continue
                before_tags: List[str] = []
                for el_name in fields:
                    before_tags.extend(parsed.get(el_name, []))
                needs_merge = any(parsed.get(f"has_{name}", False) for name in fields if name != tag_field)
            else:
                try:
                    tree = ET.parse(nfo_path)
                    root = tree.getroot()
                except Exception as exc:
                    record(TagChangeItem(
                        nfo_path=str(nfo_path),
                        action="ERROR",
                        error=f"XML解析失败: {exc}",
                    ))
                    continue

                before_tags = []
                for el_name in fields:
                    for el in root.findall(el_name):
                        if el.text and el.text.strip():
                            before_tags.append(el.text.strip())
                needs_merge = any(root.find(name) is not None for name in fields if name != tag_field)

            extra_tags = infer_tags_from_path(nfo_path, library_root, rules)
            after_tags = clean_tag_list(before_tags, extra_tags, rules, lookup)

            before_set = set(before_tags)
            after_set = set(after_tags)
            added = [t for t in after_tags if t not in before_set]
            removed = [t for t in before_tags if t not in after_set]

            if not needs_merge and before_tags == after_tags:
                stats["unchanged"] += 1
                continue

            apply_change(nfo_path, root, TagChangeItem(
                nfo_path=str(nfo_path),
                action="UPDATE_NFO",
                after_tags=after_tags,
                added=added,
                removed=removed,
            ))

        if stopped_early:
            break

        # 2) 为无 NFO 的视频生成基础 NFO（跳过 01_可刮削影视，留给 Peach 刮削）
        if create_missing_nfo:
            rel_dir = str(dirpath.relative_to(library_root)).replace("\\", "/")
            if rel_dir.startswith("01_可刮削影视"):
                continue

            for vid in video_files:
                if execute:
                    if progress.is_cancelled():
                        stopped_early = True
                        break
                else:
                    progress.check_cancelled()
                if vid.stem.lower() in nfo_files:
                    continue
                progress.files += 1
                extra_tags = infer_tags_from_path(vid, library_root, rules)
                meta = _safe_call_metadata_provider(metadata_provider, vid)
                title = meta.get("title", "").strip() if meta and isinstance(meta.get("title"), str) else ""
                plot = meta.get("plot", "").strip() if meta and isinstance(meta.get("plot"), str) else ""
                studio = meta.get("studio", "").strip() if meta and isinstance(meta.get("studio"), str) else ""
                provider_tags = (
                    [t for t in meta.get("tags", []) if isinstance(t, str)]
                    if meta and isinstance(meta.get("tags"), list)
                    else []
                )
                merged_extra = list(extra_tags) + provider_tags
                if not merged_extra and not (title or plot or studio):
                    continue
                after_tags = clean_tag_list([], merged_extra, rules, lookup)
                nfo_path = vid.with_suffix(".nfo")
                nfo_files[vid.stem.lower()] = nfo_path
                root = ET.Element("movie")
                ET.SubElement(root, "title").text = title or vid.stem
                if plot:
                    ET.SubElement(root, "plot").text = plot
                if studio:
                    ET.SubElement(root, "studio").text = studio
                if meta:
                    meta_fingerprints.append(
                        f"{nfo_path}|{title}|{plot}|{studio}"
                    )
                apply_change(nfo_path, root, TagChangeItem(
                    nfo_path=str(nfo_path),
                    action="CREATE_NFO",
                    after_tags=after_tags,
                    added=after_tags,
                ))
            if stopped_early:
                break

    digest = hashlib.sha256()
    digest.update(f"{rules_ver}|{create_missing_nfo}|{backup_nfo}".encode("utf-8"))
    for fp in nfo_fingerprints:
        digest.update((fp + "\0").encode("utf-8"))
    for mp in meta_fingerprints:
        digest.update((mp + "\0").encode("utf-8"))
    for c in changes:
        digest.update(f"{c.nfo_path}|{c.action}|{c.after_tags}\0".encode("utf-8"))

    result: Dict[str, Any] = {
        "preview_id": digest.hexdigest(),
        "rules_version": rules_ver,
        "stats": stats,
        "changes": [
            {
                "nfo_path": c.nfo_path,
                "action": c.action,
                "added": c.added,
                "removed": c.removed,
                "after_tags": c.after_tags,
                "error": c.error,
            }
            for c in changes[:300]
        ],
        "total_changes": stats["created_nfo"] + stats["updated_nfo"] + stats["errors"],
    }
    if collect_all:
        result["_all_changes"] = [
            {
                "nfo_path": c.nfo_path,
                "action": c.action,
                "added": c.added,
                "removed": c.removed,
                "after_tags": c.after_tags,
                "error": c.error,
            }
            for c in changes
        ]
    if stopped_early:
        result["stopped_early"] = True
    return result
