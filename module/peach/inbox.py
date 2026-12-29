#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Peach 待整理工作台（P0-A 只读分组与草稿引擎，纯标准库）。

严格约束：
- 仅枚举 ``<library_root>/04_待整理_Inbox`` 内的普通文件（跳过隐藏目录、回收站、符号链接）。
- P0-A 阶段对媒体目录保持零写入，绝不移动、删除、改名或补写 NFO。
- 默认不计算视频完整哈希，NFO 通过 ``FileIndex.get_nfo_parsed()`` 按文件身份缓存复用。
- 对外只暴露匿名 ``item_id`` 与库内相对路径，禁止暴露或接收任意绝对路径。
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
import threading
import time
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from uuid import uuid4

from .classifier import (
    ANIMATION,
    COMPANION_EXTS,
    IMAGE_EXTS,
    INBOX,
    SCRAPABLE,
    SOCIAL,
    VIDEO_CATEGORIES,
    VIDEO_EXTS,
    _sanitize_segment,
    index_companions,
    video_type,
)
from .transfer import MovePlan, ScanProgress, TargetNames

UNKNOWN_PLATFORM_DIR = "其他来源"
LOOSE_ROOT_LABEL = "根目录散件"

VALID_VIEWS = ("dir", "account", "collection", "actor", "loose")
VALID_TARGET_MODES = ("keep_collection", "split_by_account", "direct")
VALID_ANIME_SUBCATEGORIES = ("", "MMD", "3D", "2D", "游戏动画")
VALID_CONFLICT_POLICIES = ("skip", "rename")

_IGNORE_DIR_NAMES = {"@eadir", ".peach-tidy-trash", "$recycle.bin", "system volume information"}

_PURE_DIGIT_RE = re.compile(r"^\d+$")
_GENERIC_SEQ_RE = re.compile(
    r"^(?:img|dsc|mov|vid|mvi|dcim|clip|video|pxl|wp|screen|record|rec|file|c)[_\-\s]*\d+(?:[_\-\s]*\(\d+\))?$",
    re.I,
)
_TRAILING_SEQ_RE = re.compile(
    r"(?:[\s_\-]*[\(\[（【]\s*\d+\s*[\)\]）】]|[\s_\-]+\d{1,3})$"
)
_ACCOUNT_RE = re.compile(r"(?<![A-Za-z0-9._%+-])@([A-Za-z0-9_.\-]{2,40})")
_DOMAIN_LIKE_RE = re.compile(
    r"^(?:www|http|https|t\.me|twitter\.com|x\.com|[a-z0-9-]+\.(?:com|net|org|xyz|tv|cc|vip|top|site|io|me|cn|jp))$",
    re.I,
)
_WATERMARK_ACCOUNTS = frozenset({"gmail", "qq", "163", "outlook", "hotmail", "telegram", "bot"})

_PLATFORM_KEYWORDS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?<![a-z0-9])(?:twitter|x-v|x-likes)(?![a-z0-9])|推特", re.I), "x"),
    (re.compile(r"(?<![a-z0-9])(?:onlyfans|fansly)(?![a-z0-9])", re.I), "onlyfans"),
    (re.compile(r"(?<![a-z0-9])(?:tg|telegram|tg-v)(?![a-z0-9])|电报", re.I), "tg"),
    (re.compile(r"(?<![a-z0-9])(?:youtube|youtu\.be)(?![a-z0-9])|油管", re.I), "youtube"),
)

_THUMB_SEMAPHORE = threading.Semaphore(2)
MAX_INBOX_THUMB_CACHE = 800


def anonymous_item_id(rel_path: str) -> str:
    norm = str(rel_path).replace("\\", "/").strip("/")
    return hashlib.sha256(f"inbox:{norm}".encode("utf-8")).hexdigest()[:20]


def normalize_collection_name(stem: str) -> str:
    """仅用于分组比较的名称归一化（全半角、空格、去末尾括号/数字流水号），不修改真实文件名。"""
    text = unicodedata.normalize("NFKC", str(stem or "")).strip()
    if not text:
        return ""
    prev = None
    while prev != text:
        prev = text
        text = _TRAILING_SEQ_RE.sub("", text).strip(" _-.")
    text = re.sub(r"\s+", " ", text)
    return text.lower()


def is_generic_filename(stem: str) -> bool:
    norm = unicodedata.normalize("NFKC", str(stem or "")).strip()
    return bool(not norm or _PURE_DIGIT_RE.match(norm) or _GENERIC_SEQ_RE.match(norm))


def _detect_platform_hint(
    rel_parts: Tuple[str, ...],
    meta: Optional[Dict[str, Any]],
) -> str:
    if meta:
        src_tag = str(meta.get("source_tag") or "").strip().lower()
        if src_tag in {"tg", "x", "youtube", "onlyfans"}:
            return src_tag
        hint_text = " ".join(
            str(meta.get(k) or "") for k in ("channel_folder", "source_name", "extra_hint")
        )
        for pat, label in _PLATFORM_KEYWORDS:
            if pat.search(hint_text):
                return label
    joined_dirs = " ".join(rel_parts[:-1])
    for pat, label in _PLATFORM_KEYWORDS:
        if pat.search(joined_dirs):
            return label
    return ""


def extract_account_clues(
    stem: str,
    rel_parts: Tuple[str, ...],
    meta: Optional[Dict[str, Any]] = None,
) -> Tuple[List[str], str, List[str]]:
    """提取候选账号（优先下载元数据，其次稳定 ``@账号`` 结构），排除水印与孤立 ``@``。"""
    notes: List[str] = []
    platform = _detect_platform_hint(rel_parts, meta)
    accounts: List[str] = []

    if meta:
        src_name = str(meta.get("source_name") or "").strip()
        if src_name.startswith("@") and len(src_name) >= 3:
            cleaned = src_name[1:].strip(" ._-")
            if cleaned and not _DOMAIN_LIKE_RE.match(cleaned) and cleaned.lower() not in _WATERMARK_ACCOUNTS:
                accounts.append(cleaned)

    norm_stem = unicodedata.normalize("NFKC", stem)
    for m in _ACCOUNT_RE.finditer(norm_stem):
        raw_acc = m.group(1).strip(" ._-")
        if len(raw_acc) < 2:
            continue
        if _DOMAIN_LIKE_RE.match(raw_acc) or raw_acc.lower() in _WATERMARK_ACCOUNTS:
            continue
        if raw_acc.lower() in {"com", "net", "org"} or _PURE_DIGIT_RE.match(raw_acc):
            continue
        if raw_acc not in accounts:
            accounts.append(raw_acc)

    # 检测同 stem 内是否含多个 @账号 线索
    if len(accounts) > 1:
        notes.append(f"含多个候选账号（{' / '.join('@' + a for a in accounts[:3])}），待人工确认")
    elif accounts and not platform:
        notes.append("仅在文件名发现 @账号，未确认所属平台（按原目录隔离，不推断为 X）")
    return accounts, platform, notes


def _parse_nfo_xml(nfo_path: Path) -> Dict[str, Any]:
    """只读解析同名 NFO 中的标题、演员、标签与已有编号，损坏 XML 返回错误信息而不抛异常。"""
    result: Dict[str, Any] = {
        "title": "",
        "actors": [],
        "tags": [],
        "num": "",
        "error": "",
    }
    try:
        raw = nfo_path.read_text(encoding="utf-8-sig", errors="replace")
        root = ET.fromstring(raw)
    except (OSError, ET.ParseError) as exc:
        result["error"] = f"NFO 解析失败: {type(exc).__name__}"
        return result

    title = (root.findtext("title") or "").strip()
    result["title"] = title[:160]

    actors: List[str] = []
    for actor_el in root.findall("actor"):
        name = (actor_el.findtext("name") or "").strip()
        if name and name not in actors:
            actors.append(name)
    result["actors"] = actors[:20]

    tags: List[str] = []
    for tag_name in ("tag", "genre"):
        for el in root.findall(tag_name):
            val = (el.text or "").strip()
            if val and val not in tags:
                tags.append(val)
    result["tags"] = tags[:30]

    num = (
        root.findtext("num")
        or root.findtext("id")
        or ""
    ).strip()
    if not num:
        for uid_el in root.findall("uniqueid"):
            val = (uid_el.text or "").strip()
            if val:
                num = val
                break
    result["num"] = num[:64]
    return result


def read_nfo_clues(
    nfo_path: Path,
    *,
    file_index: Any = None,
    progress: ScanProgress | None = None,
) -> Tuple[Dict[str, Any], bool]:
    """读取 NFO 线索并优先命中 FileIndex 缓存；返回 ``(data, cache_hit)``。"""
    before_hits = int(getattr(progress, "cache_hits", 0) or 0) if progress is not None else 0
    if file_index is not None and hasattr(file_index, "get_nfo_parsed"):
        try:
            data = file_index.get_nfo_parsed(nfo_path, _parse_nfo_xml, progress=progress)
            after_hits = int(getattr(progress, "cache_hits", 0) or 0) if progress is not None else 0
            return dict(data), (after_hits > before_hits)
        except Exception:
            pass
    return _parse_nfo_xml(nfo_path), False


def _top_dir_of(parent_rel: str) -> str:
    if not parent_rel or parent_rel == ".":
        return "."
    return parent_rel.replace("\\", "/").split("/", 1)[0]


def _extract_nickname_prefix(stem: str, account: str) -> str:
    """尝试提取 `@账号` 前的稳定昵称片段，用于提示同账号多昵称不一致。"""
    norm = unicodedata.normalize("NFKC", stem)
    idx = norm.lower().find(f"@{account.lower()}")
    if idx <= 0:
        return ""
    prefix = norm[:idx].strip(" _-·|,，[]()【】（）")
    if len(prefix) > 32:
        prefix = prefix[-32:].strip()
    return prefix


def _scan_dir_files(
    parent: Path,
    inbox_root: Path,
) -> Tuple[List[Path], Counter[str], Dict[str, Tuple[List[str], List[str], Optional[Path]]]]:
    """只读枚举单个目录内的普通文件并计算专属/共用旁车映射。

    返回 ``(videos, stem_counts, {rel_path: (exclusive_rels, shared_rels, nfo_path)})``。
    """
    if parent.is_symlink():
        raise ValueError("拒绝访问符号链接目录")
    resolved_parent = parent.resolve(strict=True)
    resolved_inbox = inbox_root.resolve()
    if resolved_parent != parent.resolve() or not resolved_parent.is_relative_to(resolved_inbox):
        raise ValueError("目录超出待整理范围")
    files: List[Path] = []
    for name in sorted(os.listdir(resolved_parent)):
        if name.startswith("."):
            continue
        cand = resolved_parent / name
        try:
            st = cand.stat(follow_symlinks=False)
            if not stat.S_ISREG(st.st_mode):
                continue
            if cand.resolve(strict=True) != cand:
                continue
        except OSError:
            continue
        files.append(cand)

    videos = [f for f in files if f.suffix.lower() in VIDEO_EXTS]
    if not videos:
        return [], Counter(), {}
    non_videos = [f for f in files if f.suffix.lower() not in VIDEO_EXTS]
    stem_counts = Counter(v.stem.lower() for v in videos)
    comp_map = index_companions(videos, non_videos)

    comp_claimants: Dict[Path, List[str]] = defaultdict(list)
    for v in videos:
        for cp in comp_map.get(v.stem.lower(), []):
            comp_claimants[cp].append(v.name)

    out: Dict[str, Tuple[List[str], List[str], Optional[Path]]] = {}
    for video in videos:
        rel_path = str(video.relative_to(resolved_inbox)).replace("\\", "/")
        all_comps = comp_map.get(video.stem.lower(), [])
        exclusive_comps: List[str] = []
        shared_comps: List[str] = []
        nfo_path: Optional[Path] = None
        for cp in all_comps:
            cp_rel = str(cp.relative_to(resolved_inbox)).replace("\\", "/")
            if stem_counts[video.stem.lower()] > 1 or len(comp_claimants.get(cp, ())) > 1:
                shared_comps.append(cp_rel)
            else:
                exclusive_comps.append(cp_rel)
            if nfo_path is None and cp.suffix.lower() == ".nfo" and cp.stem.lower() == video.stem.lower():
                nfo_path = cp
        out[rel_path] = (exclusive_comps, shared_comps, nfo_path)
    return videos, stem_counts, out


def _build_inbox_item_record(
    video: Path,
    inbox_root: Path,
    *,
    parent_rel: str,
    stem_counts: Counter[str],
    exclusive_comps: List[str],
    shared_comps: List[str],
    nfo_path: Optional[Path],
    prev: Optional[Dict[str, Any]],
    archive_meta: Dict[str, Dict[str, Any]],
    file_index: Any,
    progress: ScanProgress,
    force_full: bool,
    stats: Dict[str, Any],
) -> Dict[str, Any]:
    rel_path = str(video.relative_to(inbox_root)).replace("\\", "/")
    item_id = anonymous_item_id(rel_path)
    is_loose = parent_rel == "."
    v_st = video.stat(follow_symlinks=False)
    if shared_comps:
        stats["shared_companion_items"] += 1

    nfo_sig = ""
    if nfo_path is not None:
        try:
            nst = nfo_path.stat(follow_symlinks=False)
            nfo_sig = f"{nst.st_dev}:{nst.st_ino}:{nst.st_size}:{nst.st_mtime_ns}"
        except OSError:
            nfo_sig = ""

    if (
        not force_full
        and prev is not None
        and str(prev.get("dev")) == str(v_st.st_dev)
        and str(prev.get("ino")) == str(v_st.st_ino)
        and int(prev.get("size") or 0) == int(v_st.st_size)
        and int(prev.get("mtime_ns") or 0) == int(v_st.st_mtime_ns)
        and list(prev.get("companions") or []) == exclusive_comps
        and list(prev.get("shared_companions") or []) == shared_comps
        and str((prev.get("nfo") or {}).get("_sig") or "") == nfo_sig
    ):
        reused = dict(prev)
        reused["item_id"] = item_id
        stats["reused_items"] += 1
        if nfo_path is not None:
            stats["nfo_cache_hits"] += 1
        if reused.get("is_conflict"):
            stats["conflict_items"] += 1
        if is_loose:
            stats["loose_videos"] += 1
        return reused

    stats["changed_items"] += 1
    nfo_data: Dict[str, Any] = {"title": "", "actors": [], "tags": [], "num": "", "error": "", "_sig": nfo_sig}
    if nfo_path is not None:
        parsed_nfo, hit = read_nfo_clues(nfo_path, file_index=file_index, progress=progress)
        nfo_data.update(parsed_nfo)
        nfo_data["_sig"] = nfo_sig
        if hit:
            stats["nfo_cache_hits"] += 1
        else:
            stats["nfo_parsed"] += 1

    raw_meta = archive_meta.get(str(video))
    meta: Optional[Dict[str, Any]] = None
    if raw_meta:
        m_dev = str(raw_meta.get("dst_dev") or "")
        m_ino = str(raw_meta.get("dst_ino") or "")
        m_size = raw_meta.get("dst_size")
        m_mtime = raw_meta.get("dst_mtime_ns")
        has_identity = bool(m_dev or m_ino or m_size or m_mtime)
        if has_identity:
            if (
                m_dev == str(v_st.st_dev)
                and m_ino == str(v_st.st_ino)
                and int(m_size or 0) == int(v_st.st_size)
                and int(m_mtime or 0) == int(v_st.st_mtime_ns)
            ):
                meta = raw_meta
        else:
            meta = raw_meta
    source_hint = {
        "source_tag": str(meta.get("source_tag") or "") if meta else "",
        "channel_folder": str(meta.get("channel_folder") or "") if meta else "",
        "source_name": str(meta.get("source_name") or "") if meta else "",
        "extra_hint": str(meta.get("extra_hint") or "") if meta else "",
        "manual_override": bool(meta.get("manual_override")) if meta else False,
    }
    rel_parts = tuple(video.relative_to(inbox_root).parts)
    accounts, platform_hint, account_notes = extract_account_clues(video.stem, rel_parts, meta)
    extra_dirs = rel_parts[:-1]
    if meta:
        extra_dirs += tuple(
            d for d in (
                source_hint["source_tag"],
                source_hint["channel_folder"],
                source_hint["source_name"],
            ) if d
        )
    vt = video_type(
        video.stem,
        extra_dirs,
        archived_category=INBOX,
        extra_hint=source_hint["extra_hint"],
    )
    collection_key = ""
    if not is_generic_filename(video.stem):
        collection_key = normalize_collection_name(video.stem)

    conflict_reasons: List[str] = []
    vt_reason = str(vt.reason or "")
    if vt.review and (
        "多个番号" in vt_reason
        or "冲突" in vt_reason
        or "待核对" in vt_reason
        or (vt_reason and "缺少明确的类型线索" not in vt_reason)
    ):
        conflict_reasons.append(vt_reason or "存在多番号或分类冲突")
    if len(accounts) > 1:
        conflict_reasons.append("检测到多个候选 @账号")
    if stem_counts[video.stem.lower()] > 1:
        conflict_reasons.append("同目录存在同名不同格式视频")
    if shared_comps:
        conflict_reasons.append("存在归属不明/共用的旁车文件")
    if nfo_data.get("error"):
        conflict_reasons.append(str(nfo_data["error"]))
    if vt.code and vt.category == SCRAPABLE and is_generic_filename(video.stem):
        conflict_reasons.append("文件名疑似流水号，疑似误识别番号")

    is_conflict = bool(conflict_reasons)
    if is_conflict:
        stats["conflict_items"] += 1
    if is_loose:
        stats["loose_videos"] += 1

    return {
        "item_id": item_id,
        "rel_path": rel_path,
        "parent_rel": parent_rel,
        "filename": video.name,
        "dev": str(v_st.st_dev),
        "ino": str(v_st.st_ino),
        "size": int(v_st.st_size),
        "mtime_ns": int(v_st.st_mtime_ns),
        "companions": exclusive_comps,
        "shared_companions": shared_comps,
        "accounts": accounts,
        "platform_hint": platform_hint,
        "account_notes": account_notes,
        "collection_key": collection_key,
        "actors": list(nfo_data.get("actors") or []),
        "nfo": nfo_data,
        "nfo_error": str(nfo_data.get("error") or ""),
        "classifier_category": vt.category,
        "classifier_reason": vt.reason,
        "detected_code": vt.code,
        "source_hint": source_hint,
        "conflict_reason": "；".join(conflict_reasons),
        "is_conflict": is_conflict,
        "is_loose": is_loose,
        "is_generic": is_generic_filename(video.stem),
    }


def _load_archive_meta_map(task_store: Any) -> Dict[str, Dict[str, Any]]:
    archive_meta: Dict[str, Dict[str, Any]] = {}
    if task_store is not None and hasattr(task_store, "list_archive_metadata"):
        try:
            raw_meta = task_store.list_archive_metadata() or {}
            for k, v in raw_meta.items():
                try:
                    archive_meta[str(Path(k).resolve())] = v
                except OSError:
                    archive_meta[str(k)] = v
        except Exception:
            archive_meta = {}
    return archive_meta


def rescan_inbox_dirs(
    library_root: Path,
    parent_rels: Set[str],
    *,
    file_index: Any = None,
    task_store: Any = None,
) -> int:
    """仅增量刷新回滚涉及的 ``04_待整理_Inbox`` 子目录，避免同步全量遍历大库。"""
    if task_store is None or not hasattr(task_store, "upsert_inbox_parent_items"):
        return 0
    lib_root = library_root.resolve()
    inbox_root = (lib_root / INBOX).resolve()
    if not inbox_root.is_dir() or inbox_root.is_symlink():
        return 0
    prev_items_by_rel: Dict[str, Dict[str, Any]] = {}
    if hasattr(task_store, "load_inbox_snapshot"):
        try:
            _, _, _, prev_list = task_store.load_inbox_snapshot()
            for row in prev_list:
                prev_items_by_rel[str(row["rel_path"])] = row
        except Exception:
            prev_items_by_rel = {}
    archive_meta = _load_archive_meta_map(task_store)
    progress = ScanProgress()
    dummy_stats: Dict[str, Any] = {
        "reused_items": 0,
        "changed_items": 0,
        "nfo_parsed": 0,
        "nfo_cache_hits": 0,
        "conflict_items": 0,
        "shared_companion_items": 0,
        "loose_videos": 0,
    }
    updated_dirs = 0
    for raw_rel in sorted(parent_rels):
        norm_rel = _sanitize_rel_dir(raw_rel)
        parent_key = norm_rel if norm_rel else "."
        if parent_key == ".":
            parent_dir = inbox_root
        else:
            cand = inbox_root / parent_key
            if not cand.is_dir() or cand.is_symlink():
                task_store.upsert_inbox_parent_items(parent_key, [])
                updated_dirs += 1
                continue
            parent_dir = cand
        try:
            videos, stem_counts, comp_by_rel = _scan_dir_files(parent_dir, inbox_root)
        except (OSError, ValueError):
            continue
        new_items: List[Dict[str, Any]] = []
        for video in videos:
            rel_path = str(video.relative_to(inbox_root)).replace("\\", "/")
            exclusive_comps, shared_comps, nfo_path = comp_by_rel[rel_path]
            new_items.append(
                _build_inbox_item_record(
                    video,
                    inbox_root,
                    parent_rel=parent_key,
                    stem_counts=stem_counts,
                    exclusive_comps=exclusive_comps,
                    shared_comps=shared_comps,
                    nfo_path=nfo_path,
                    prev=prev_items_by_rel.get(rel_path),
                    archive_meta=archive_meta,
                    file_index=file_index,
                    progress=progress,
                    force_full=False,
                    stats=dummy_stats,
                )
            )
        task_store.upsert_inbox_parent_items(parent_key, new_items)
        updated_dirs += 1
    return updated_dirs


def _prune_stale_inbox_draft(
    task_store: Any,
    stale_ids: Set[str],
    cur_items: List[Dict[str, Any]],
) -> int:
    """从当前草稿与历史撤销栈中移除已删除/已替换（同路径不同身份）的旧条目决定。"""
    if (
        not stale_ids
        or task_store is None
        or not hasattr(task_store, "get_inbox_draft")
        or not hasattr(task_store, "save_inbox_draft")
    ):
        return 0
    draft = task_store.get_inbox_draft()
    if not isinstance(draft, dict):
        return 0

    def _clean_snap(snap: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
        out = dict(snap)
        removed = 0
        sel_raw = [str(x) for x in (snap.get("selected_items") or []) if x]
        sel_clean = [x for x in sel_raw if x not in stale_ids]
        removed += len(sel_raw) - len(sel_clean)
        excl_raw = [str(x) for x in (snap.get("excluded_items") or []) if x]
        excl_clean = [x for x in excl_raw if x not in stale_ids]
        removed += len(excl_raw) - len(excl_clean)
        def_raw = [str(x) for x in (snap.get("deferred_items") or []) if x]
        def_clean = [x for x in def_raw if x not in stale_ids]
        removed += len(def_raw) - len(def_clean)
        ov_raw = dict(snap.get("item_overrides") or {})
        ov_clean = {str(k): v for k, v in ov_raw.items() if str(k) not in stale_ids}
        removed += len(ov_raw) - len(ov_clean)
        sel_set = set(sel_clean)
        excl_set = set(excl_clean)
        def_set = set(def_clean)
        groups_raw = [str(g) for g in (snap.get("selected_groups") or []) if g]
        groups_clean: List[str] = []
        for gk in dict.fromkeys(groups_raw):
            full_ids = resolve_group_item_ids(cur_items, gk) - excl_set - def_set
            if full_ids and full_ids.issubset(sel_set):
                groups_clean.append(gk)
        if len(groups_clean) != len(groups_raw):
            removed += max(0, len(groups_raw) - len(groups_clean))
        out["selected_items"] = sel_clean
        out["excluded_items"] = excl_clean
        out["deferred_items"] = def_clean
        out["item_overrides"] = ov_clean
        out["selected_groups"] = groups_clean
        return out, removed

    cleaned_draft, top_removed = _clean_snap(draft)
    history_raw = list(draft.get("history") or [])
    cleaned_history: List[Dict[str, Any]] = []
    hist_removed = 0
    for entry in history_raw:
        if not isinstance(entry, dict):
            continue
        c_entry, r_cnt = _clean_snap(entry)
        hist_removed += r_cnt
        cleaned_history.append(c_entry)
    if top_removed == 0 and hist_removed == 0:
        return 0
    cleaned_draft["history"] = cleaned_history
    task_store.save_inbox_draft(cleaned_draft)
    if hasattr(task_store, "mark_stale"):
        task_store.mark_stale(["inbox"])
    return top_removed


def scan_inbox(
    library_root: Path,
    *,
    file_index: Any = None,
    task_store: Any = None,
    progress: ScanProgress | None = None,
    force_full: bool = False,
) -> Dict[str, Any]:
    """只读枚举 ``04_待整理_Inbox``，生成分组清单与统计并保存至 SQLite。"""
    t0 = time.monotonic()
    progress = progress or ScanProgress()
    progress.stage = "扫描待整理目录"
    lib_root = library_root.resolve()
    inbox_root = lib_root / INBOX
    stats: Dict[str, Any] = {
        "scanned_dirs": 0,
        "total_videos": 0,
        "loose_videos": 0,
        "reused_items": 0,
        "changed_items": 0,
        "removed_items": 0,
        "invalidated_draft_items": 0,
        "nfo_parsed": 0,
        "nfo_cache_hits": 0,
        "video_hash_bytes": 0,
        "conflict_items": 0,
        "shared_companion_items": 0,
        "needs_rescan": False,
        "elapsed_ms": 0,
    }
    prior_snapshot_by_rel: Dict[str, Dict[str, Any]] = {}
    if task_store is not None and hasattr(task_store, "load_inbox_snapshot"):
        try:
            _, _, _, prev_list = task_store.load_inbox_snapshot()
            for row in prev_list:
                prior_snapshot_by_rel[str(row["rel_path"])] = row
        except Exception:
            prior_snapshot_by_rel = {}

    if not inbox_root.is_dir() or inbox_root.is_symlink():
        stale_ids = {str(r["item_id"]) for r in prior_snapshot_by_rel.values() if r.get("item_id")}
        stats["removed_items"] = len(prior_snapshot_by_rel)
        version = int(time.time() * 1000)
        if task_store is not None and hasattr(task_store, "save_inbox_snapshot"):
            task_store.save_inbox_snapshot(version, [], stats)
        stats["invalidated_draft_items"] = _prune_stale_inbox_draft(task_store, stale_ids, [])
        return {"version": version, "stats": stats, "items": []}

    prev_items_by_rel: Dict[str, Dict[str, Any]] = {} if force_full else prior_snapshot_by_rel

    archive_meta = _load_archive_meta_map(task_store)
    items: List[Dict[str, Any]] = []
    seen_rels: Set[str] = set()

    for dirpath, dirnames, _filenames in os.walk(inbox_root, followlinks=False):
        progress.check_cancelled()
        dirnames[:] = sorted(
            d for d in dirnames
            if not d.startswith(".") and d.lower() not in _IGNORE_DIR_NAMES
        )
        parent = Path(dirpath)
        try:
            videos, stem_counts, comp_by_rel = _scan_dir_files(parent, inbox_root)
        except (OSError, ValueError):
            dirnames[:] = []
            continue
        stats["scanned_dirs"] += 1
        progress.directories += 1
        if not videos:
            continue

        rel_parent_path = parent.relative_to(inbox_root)
        parent_rel = "." if not rel_parent_path.parts else str(rel_parent_path).replace("\\", "/")

        for video in videos:
            progress.check_cancelled()
            progress.files += 1
            rel_path = str(video.relative_to(inbox_root)).replace("\\", "/")
            seen_rels.add(rel_path)
            exclusive_comps, shared_comps, nfo_path = comp_by_rel[rel_path]
            items.append(
                _build_inbox_item_record(
                    video,
                    inbox_root,
                    parent_rel=parent_rel,
                    stem_counts=stem_counts,
                    exclusive_comps=exclusive_comps,
                    shared_comps=shared_comps,
                    nfo_path=nfo_path,
                    prev=prev_items_by_rel.get(rel_path),
                    archive_meta=archive_meta,
                    file_index=file_index,
                    progress=progress,
                    force_full=force_full,
                    stats=stats,
                )
            )

    cur_by_rel = {str(it["rel_path"]): it for it in items}
    stale_ids: Set[str] = set()
    for rel_path, prev_it in prior_snapshot_by_rel.items():
        iid = str(prev_it.get("item_id") or "")
        if not iid:
            continue
        cur_it = cur_by_rel.get(rel_path)
        if (
            cur_it is None
            or str(cur_it.get("dev")) != str(prev_it.get("dev"))
            or str(cur_it.get("ino")) != str(prev_it.get("ino"))
            or int(cur_it.get("size") or 0) != int(prev_it.get("size") or 0)
            or int(cur_it.get("mtime_ns") or 0) != int(prev_it.get("mtime_ns") or 0)
        ):
            stale_ids.add(iid)

    stats["total_videos"] = len(items)
    stats["removed_items"] = max(0, len(set(prior_snapshot_by_rel.keys()) - seen_rels))
    stats["invalidated_draft_items"] = _prune_stale_inbox_draft(task_store, stale_ids, items)
    stats["elapsed_ms"] = int((time.monotonic() - t0) * 1000)

    version = int(time.time() * 1000)
    if task_store is not None and hasattr(task_store, "save_inbox_snapshot"):
        task_store.save_inbox_snapshot(version, items, stats)
    return {"version": version, "stats": stats, "items": items}


def _select_samples(group_items: List[Dict[str, Any]], max_samples: int = 3, seed_offset: int = 0) -> List[str]:
    """抽取首、中、尾各一部；跨多子目录时优先覆盖不同子目录。"""
    if not group_items:
        return []
    ordered = sorted(group_items, key=lambda it: str(it.get("rel_path") or ""))
    if len(ordered) <= max_samples:
        return [str(it["item_id"]) for it in ordered]

    by_dir: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for it in ordered:
        by_dir[str(it.get("parent_rel") or ".")].append(it)
    if len(by_dir) > 1:
        dirs = sorted(by_dir.keys())
        shifted_dirs = dirs[seed_offset % len(dirs) :] + dirs[: seed_offset % len(dirs)]
        picks: List[str] = []
        for d in shifted_dirs:
            bucket = by_dir[d]
            pick_idx = (seed_offset // len(dirs)) % len(bucket)
            picks.append(str(bucket[pick_idx]["item_id"]))
            if len(picks) >= max_samples:
                return picks
        for it in ordered:
            iid = str(it["item_id"])
            if iid not in picks:
                picks.append(iid)
                if len(picks) >= max_samples:
                    break
        return picks

    n = len(ordered)
    if seed_offset > 0:
        indices = sorted({(seed_offset + k * max(1, n // max_samples)) % n for k in range(max_samples)})
        while len(indices) < max_samples:
            nxt = (indices[-1] + 1) % n
            if nxt not in indices:
                indices.append(nxt)
    else:
        indices = [0, n // 2, n - 1]
    out: List[str] = []
    for idx in indices:
        iid = str(ordered[idx]["item_id"])
        if iid not in out:
            out.append(iid)
    return out


def _group_key_for_item(item: Dict[str, Any], view: str) -> Tuple[str, str, str]:
    """返回 ``(group_key, label, reason)``。"""
    parent_rel = str(item.get("parent_rel") or ".")
    top_dir = _top_dir_of(parent_rel)
    if view == "loose":
        if item.get("is_loose"):
            return "loose::root", LOOSE_ROOT_LABEL, "位于待整理根目录的散件视频"
        if item.get("is_generic"):
            return f"loose::generic::{parent_rel}", f"通用/纯数字 · {parent_rel}", "文件名疑似纯数字或 IMG 通用序号"
        return f"loose::single::{parent_rel}", parent_rel, "按原目录浏览"
    if view == "account":
        accounts = list(item.get("accounts") or [])
        if not accounts:
            return f"acc::none::{top_dir}", f"未识别账号 · {LOOSE_ROOT_LABEL if top_dir == '.' else top_dir}", "未检测到稳定 @账号 或来源作者线索"
        if len(accounts) > 1:
            return f"acc::multi::{top_dir}", f"多账号待确认 · {top_dir}", "同一文件名含多个 @账号"
        acc = accounts[0]
        platform = str(item.get("platform_hint") or "").strip().lower()
        scope = platform if platform else f"dir:{top_dir}"
        scope_label = platform if platform else f"{LOOSE_ROOT_LABEL if top_dir == '.' else top_dir}（未确认平台）"
        return f"acc::{scope}::@{acc.lower()}", f"@{acc} · {scope_label}", (
            f"平台范围 {platform} 下按账号聚合" if platform else "未知平台按原目录隔离，防止跨平台同名误合并"
        )
    if view == "collection":
        col = str(item.get("collection_key") or "").strip()
        if not col:
            return f"col::generic::{parent_rel}", f"通用序号 · {LOOSE_ROOT_LABEL if parent_rel == '.' else parent_rel}", "纯数字或 IMG 通用序号不参与去序号合组"
        return f"col::{parent_rel}::{col}", f"{col} · {LOOSE_ROOT_LABEL if parent_rel == '.' else parent_rel}", "同目录内按全半角、空格及去末尾括号序号归一化"
    if view == "actor":
        actors = list(item.get("actors") or [])
        if len(actors) == 1:
            return f"actor::{top_dir}::{actors[0].lower()}", f"演员：{actors[0]} · {top_dir}", "同名 NFO 中含单个演员名（仅作聚合线索，不直接当发布账号）"
        if len(actors) > 1:
            return f"actor::multi::{top_dir}", f"多演员 NFO · {top_dir}", "同名 NFO 含多名演员，需结合封面判断"
        return f"actor::none::{top_dir}", f"无演员线索 · {LOOSE_ROOT_LABEL if top_dir == '.' else top_dir}", "无可用 NFO 演员名"
    # 默认 view == "dir"
    if parent_rel == ".":
        return "dir::.", LOOSE_ROOT_LABEL, "直接位于 04_待整理_Inbox 根目录"
    return f"dir::{parent_rel}", parent_rel, "按原目录层级聚合"


def view_for_group_key(group_key: str) -> str:
    prefix = str(group_key or "").split("::", 1)[0]
    if prefix == "acc":
        return "account"
    if prefix == "col":
        return "collection"
    if prefix == "actor":
        return "actor"
    if prefix == "loose":
        return "loose"
    return "dir"


def resolve_group_item_ids(
    items: List[Dict[str, Any]],
    group_key: str,
    *,
    dir_filter: str = "",
    status_filter: str = "",
    excluded_items: Optional[Set[str]] = None,
    deferred_items: Optional[Set[str]] = None,
    selected_items: Optional[Set[str]] = None,
) -> Set[str]:
    target_view = view_for_group_key(group_key)
    norm_dir = "" if (not dir_filter or dir_filter == "all") else str(dir_filter).strip()
    norm_status = str(status_filter or "").strip()
    excl = excluded_items or set()
    defr = deferred_items or set()
    seld = selected_items or set()
    out: Set[str] = set()
    for it in items:
        if _group_key_for_item(it, target_view)[0] != group_key:
            continue
        top = _top_dir_of(str(it.get("parent_rel") or "."))
        if norm_dir and top != norm_dir:
            continue
        iid = str(it["item_id"])
        is_def = iid in defr
        is_conf = bool(it.get("is_conflict"))
        is_sel = iid in seld and iid not in excl and not is_def
        if norm_status == "conflict" and not is_conf:
            continue
        if norm_status == "deferred" and not is_def:
            continue
        if norm_status == "pending" and is_def:
            continue
        if norm_status == "selected" and not is_sel:
            continue
        out.add(iid)
    return out


def resolve_selected_item_ids(items: List[Dict[str, Any]], draft: Dict[str, Any]) -> Set[str]:
    """返回草稿中选中的主视频 ID 集合；优先使用冻结的 ``selected_items``，兼容旧草稿的 ``selected_groups``。"""
    if "selected_items" in draft and isinstance(draft.get("selected_items"), (list, set, tuple)):
        return {str(x) for x in draft["selected_items"] if x}
    selected_groups = [str(x) for x in (draft.get("selected_groups") or []) if x]
    if not selected_groups:
        return set()
    out: Set[str] = set()
    for gk in selected_groups:
        out |= resolve_group_item_ids(items, gk)
    return out


def build_inbox_groups_payload(
    items: List[Dict[str, Any]],
    *,
    view: str = "dir",
    dir_filter: str = "",
    status_filter: str = "",
    draft: Optional[Dict[str, Any]] = None,
    version: int = 0,
    updated_at: float = 0.0,
    stats: Optional[Dict[str, Any]] = None,
    sample_seed: int = 0,
) -> Dict[str, Any]:
    """纯粹基于 SQLite 本地清单快照组装左侧目录树、分组列表与顶部统计（零磁盘遍历）。"""
    safe_view = view if view in VALID_VIEWS else "dir"
    draft_data = draft or {}
    selected_groups = set(str(x) for x in (draft_data.get("selected_groups") or []))
    selected_item_ids = resolve_selected_item_ids(items, draft_data)
    excluded_items = set(str(x) for x in (draft_data.get("excluded_items") or []))
    deferred_items = set(str(x) for x in (draft_data.get("deferred_items") or []))
    item_overrides = dict(draft_data.get("item_overrides") or {})

    # 左侧原目录树（按数量降序，根目录散件单独标记）
    dir_counts: Counter[str] = Counter()
    for it in items:
        top = _top_dir_of(str(it.get("parent_rel") or "."))
        dir_counts[top] += 1
    dir_tree = [
        {"key": k, "label": LOOSE_ROOT_LABEL if k == "." else k, "count": cnt, "is_loose": k == "."}
        for k, cnt in sorted(dir_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    # 按视图先构建全量组以统计顶部四项数量（按主视频去重计数）
    buckets: Dict[str, Dict[str, Any]] = {}
    total_group_counts: Counter[str] = Counter()
    total_group_top_dirs: Dict[str, Set[str]] = defaultdict(set)
    selected_video_ids: Set[str] = set()
    conflict_video_ids: Set[str] = set()
    deferred_video_ids: Set[str] = set()
    pending_video_ids: Set[str] = set()

    for it in items:
        iid = str(it["item_id"])
        is_def = iid in deferred_items
        is_conf = bool(it.get("is_conflict"))
        is_sel = iid in selected_item_ids and iid not in excluded_items and not is_def
        if is_def:
            deferred_video_ids.add(iid)
        else:
            pending_video_ids.add(iid)
        if is_conf and not is_def:
            conflict_video_ids.add(iid)

        g_key, g_label, g_reason = _group_key_for_item(it, safe_view)
        top = _top_dir_of(str(it.get("parent_rel") or "."))
        total_group_counts[g_key] += 1
        total_group_top_dirs[g_key].add(top)
        if is_sel:
            selected_video_ids.add(iid)

        if dir_filter and dir_filter != "all" and top != dir_filter:
            continue
        if status_filter == "conflict" and not is_conf:
            continue
        if status_filter == "deferred" and not is_def:
            continue
        if status_filter == "pending" and is_def:
            continue
        if status_filter == "selected" and not is_sel:
            continue

        b = buckets.get(g_key)
        if b is None:
            b = {
                "group_key": g_key,
                "label": g_label,
                "reason": g_reason,
                "items": [],
                "nicknames": set(),
                "dirs": set(),
                "tags": Counter(),
                "suggested_categories": Counter(),
                "companion_count": 0,
                "conflict_count": 0,
                "deferred_count": 0,
                "excluded_count": 0,
                "selected_count": 0,
            }
            buckets[g_key] = b
        b["items"].append(it)
        b["dirs"].add(str(it.get("parent_rel") or "."))
        b["companion_count"] += len(it.get("companions") or [])
        if is_conf:
            b["conflict_count"] += 1
        if is_def:
            b["deferred_count"] += 1
        if iid in excluded_items:
            b["excluded_count"] += 1
        if is_sel:
            b["selected_count"] += 1
        if it.get("classifier_category"):
            b["suggested_categories"][str(it["classifier_category"])] += 1
        for tg in (it.get("nfo") or {}).get("tags") or []:
            b["tags"][str(tg)] += 1
        if safe_view == "account" and len(it.get("accounts") or []) == 1:
            nick = _extract_nickname_prefix(Path(str(it["filename"])).stem, it["accounts"][0])
            if nick:
                b["nicknames"].add(nick)

    groups_out: List[Dict[str, Any]] = []
    for g_key, b in buckets.items():
        g_items = b["items"]
        notes: List[str] = []
        if len(b["nicknames"]) > 1:
            notes.append(f"同账号存在 {len(b['nicknames'])} 种昵称前缀（{' / '.join(sorted(b['nicknames'])[:3])}）")
        if b["conflict_count"] > 0:
            notes.append(f"{b['conflict_count']} 部存在分类/账号/旁车冲突")
        top_cat = b["suggested_categories"].most_common(1)[0][0] if b["suggested_categories"] else INBOX
        visible_count = len(g_items)
        selectable_count = sum(
            1
            for it in g_items
            if str(it["item_id"]) not in excluded_items and str(it["item_id"]) not in deferred_items
        )
        sel_count = b["selected_count"]
        total_in_group = int(total_group_counts.get(g_key, visible_count))
        cross_dir_cnt = len(total_group_top_dirs.get(g_key, set()))
        is_group_checked = selectable_count > 0 and sel_count == selectable_count
        groups_out.append({
            "group_key": g_key,
            "label": b["label"],
            "reason": b["reason"],
            "video_count": visible_count,
            "selectable_count": selectable_count,
            "total_video_count": total_in_group,
            "cross_dir_count": cross_dir_cnt,
            "companion_count": b["companion_count"],
            "conflict_count": b["conflict_count"],
            "deferred_count": b["deferred_count"],
            "excluded_count": b["excluded_count"],
            "selected_count": sel_count,
            "partial_selected": sel_count > 0 and sel_count < selectable_count,
            "selected": is_group_checked,
            "dirs": sorted(b["dirs"])[:8],
            "nicknames": sorted(b["nicknames"])[:6],
            "top_tags": [t for t, _ in b["tags"].most_common(5)],
            "suggested_category": top_cat,
            "notes": notes,
            "sample_ids": _select_samples(g_items, max_samples=3, seed_offset=sample_seed),
        })

    groups_out.sort(key=lambda g: (-int(g["video_count"]), str(g["label"])))

    return {
        "version": int(version or 0),
        "updated_at": float(updated_at or 0.0),
        "view": safe_view,
        "dir_filter": dir_filter,
        "status_filter": status_filter,
        "stats": stats or {},
        "counts": {
            "total": len(items),
            "pending": len(pending_video_ids),
            "selected": len(selected_video_ids),
            "conflict": len(conflict_video_ids),
            "deferred": len(deferred_video_ids),
            "loose": sum(1 for it in items if it.get("is_loose")),
            "excluded": len(excluded_items & {str(it["item_id"]) for it in items}),
            "override": len(set(item_overrides.keys()) & {str(it["item_id"]) for it in items}),
        },
        "dir_tree": dir_tree,
        "groups": groups_out,
        "draft": draft_data,
        "unknown_platform_dir": UNKNOWN_PLATFORM_DIR,
        "needs_rescan": bool((stats or {}).get("needs_rescan")),
    }


def _companion_suffix(video_stem: str, comp_name: str) -> str:
    if comp_name.lower().startswith(video_stem.lower()):
        return comp_name[len(video_stem) :]
    return Path(comp_name).suffix


def _estimate_move_mode(src_dev: int, dst_parent: Path, library_root: Path) -> str:
    probe = dst_parent
    lib_res = library_root.resolve()
    while probe != lib_res and not probe.exists():
        parent = probe.parent
        if parent == probe:
            probe = lib_res
            break
        probe = parent
    try:
        return "fast" if int(probe.stat().st_dev) == int(src_dev) else "copy"
    except OSError:
        return "fast"


def build_inbox_move_plans(
    library_root: Path,
    items: List[Dict[str, Any]],
    draft: Dict[str, Any],
    *,
    view: str = "dir",
    conflict_policy: str = "skip",
    allow_conflicts: bool = False,
    frozen_item_ids: Optional[List[str]] = None,
    locked_dst_rels: Optional[Dict[str, str]] = None,
) -> Tuple[List[MovePlan], Dict[str, Any], List[Dict[str, Any]]]:
    """根据当前草稿（或已锁定的预览成员）生成安全的 ``MovePlan`` 列表与预览汇总。"""
    lib_root = library_root.resolve()
    inbox_root = (lib_root / INBOX).resolve()
    safe_view = view if view in VALID_VIEWS else "dir"
    safe_policy = conflict_policy if conflict_policy in VALID_CONFLICT_POLICIES else "skip"

    selected_item_ids = (
        {str(x) for x in frozen_item_ids if x}
        if frozen_item_ids is not None
        else resolve_selected_item_ids(items, draft)
    )
    excluded_items = set(str(x) for x in (draft.get("excluded_items") or []))
    deferred_items = set(str(x) for x in (draft.get("deferred_items") or []))
    item_overrides = dict(draft.get("item_overrides") or {})
    base_choice = dict(draft.get("target_choice") or {})

    namer = TargetNames()
    plans: List[MovePlan] = []
    preview_rows: List[Dict[str, Any]] = []
    locked_entries: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()
    digest = hashlib.sha256()
    companion_total = 0
    conflict_total = 0
    missing_code_01_total = 0
    planned_videos = 0
    skipped_videos = 0
    fast_videos = 0
    copy_videos = 0
    copy_files = 0
    copy_bytes = 0
    dir_comp_cache: Dict[Path, Tuple[Optional[Dict[str, Tuple[List[str], List[str], Optional[Path]]]], str]] = {}

    for it in items:
        iid = str(it["item_id"])
        if iid in seen_ids:
            continue
        has_override = iid in item_overrides
        if frozen_item_ids is not None:
            if iid not in selected_item_ids:
                continue
        else:
            if iid in excluded_items or iid in deferred_items:
                continue
            if iid not in selected_item_ids:
                continue
        seen_ids.add(iid)

        choice = dict(item_overrides[iid]) if has_override else base_choice
        if locked_dst_rels and iid in locked_dst_rels:
            dst_rel = str(locked_dst_rels[iid]).replace("\\", "/").strip("/")
            reason = "已锁定预览目标路径"
        else:
            dst_rel, reason = suggest_target_rel_path(it, choice)

        is_conflict = bool(it.get("is_conflict"))
        conflict_reason = str(it.get("conflict_reason") or "")
        comps_rel = list(it.get("companions") or [])
        shared_comps_rel = list(it.get("shared_companions") or [])
        if is_conflict:
            conflict_total += 1

        src_rel = f"{INBOX}/{it.get('rel_path')}"
        base_row: Dict[str, Any] = {
            "item_id": iid,
            "src_rel": src_rel,
            "dst_rel": dst_rel,
            "reason": reason,
            "companions": comps_rel,
            "shared_companions": shared_comps_rel,
            "is_conflict": is_conflict,
            "conflict_reason": conflict_reason,
            "move_mode": "fast",
            "status": "SKIPPED",
            "size_bytes": int(it.get("size") or 0),
            "total_bytes": int(it.get("size") or 0),
            "renamed": False,
            "override_applied": has_override,
        }

        if dst_rel.startswith(f"{INBOX}/") or dst_rel == INBOX:
            base_row["status"] = "SKIPPED"
            base_row["reason"] = "目标仍为 04_待整理_Inbox，未产生移动"
            skipped_videos += 1
            preview_rows.append(base_row)
            continue

        # 无可靠番号归入 01 可刮削影视时默认拦截，不允许靠批量选择或 allow_conflicts 绕过，仅接受逐片覆盖确认
        targets_scrapable = dst_rel == SCRAPABLE or dst_rel.startswith(f"{SCRAPABLE}/")
        has_reliable_code = bool(str(it.get("detected_code") or "").strip()) and not bool(it.get("is_generic"))
        manual_code_clean = _sanitize_segment(str(choice.get("manual_code") or "").strip())
        manual_01_confirmed = (
            has_override
            and str(choice.get("category") or "") == SCRAPABLE
            and (
                bool(choice.get("confirm_no_code"))
                or bool(manual_code_clean)
            )
        )
        if targets_scrapable and not has_reliable_code and not manual_01_confirmed:
            msg = "缺少可靠番号，归入 01 可刮削影视前需逐片填编号或人工确认（默认留在原处）"
            base_row["status"] = "REVIEW"
            base_row["is_conflict"] = True
            base_row["conflict_reason"] = msg if not conflict_reason else f"{conflict_reason}；{msg}"
            base_row["reason"] = base_row["conflict_reason"]
            if not is_conflict:
                conflict_total += 1
            missing_code_01_total += 1
            skipped_videos += 1
            preview_rows.append(base_row)
            continue

        if is_conflict and not allow_conflicts:
            base_row["status"] = "REVIEW"
            base_row["reason"] = f"存在冲突或共用旁车，已默认原位保留：{conflict_reason or '待人工核对'}"
            skipped_videos += 1
            preview_rows.append(base_row)
            continue

        try:
            video_path = resolve_inbox_item_file(lib_root, it)
            v_st = video_path.stat(follow_symlinks=False)
        except (OSError, ValueError) as exc:
            base_row["status"] = "REVIEW"
            base_row["reason"] = f"源文件不可用或越界：{exc}"
            skipped_videos += 1
            preview_rows.append(base_row)
            continue

        if (
            str(v_st.st_dev) != str(it.get("dev") or "")
            or str(v_st.st_ino) != str(it.get("ino") or "")
            or int(v_st.st_size) != int(it.get("size") or 0)
            or int(v_st.st_mtime_ns) != int(it.get("mtime_ns") or 0)
        ):
            base_row["status"] = "REVIEW"
            base_row["reason"] = "文件自上次扫描后已变化，请重新「检查变化」后再预览"
            skipped_videos += 1
            preview_rows.append(base_row)
            continue

        # 按父目录一次性复核实时旁车归属，防止晚到字幕遗留或新转共用旁车被误抢占
        parent_dir = video_path.parent
        cached_dir = dir_comp_cache.get(parent_dir)
        if cached_dir is None:
            try:
                _, _, live_map = _scan_dir_files(parent_dir, inbox_root)
                cached_dir = (live_map, "")
            except (OSError, ValueError) as exc:
                cached_dir = (None, f"复核目录旁车失败：{exc}")
            dir_comp_cache[parent_dir] = cached_dir
        live_map, live_dir_err = cached_dir
        if live_dir_err or live_map is None:
            base_row["status"] = "REVIEW"
            base_row["reason"] = live_dir_err or "复核目录旁车失败，请刷新后重试"
            skipped_videos += 1
            preview_rows.append(base_row)
            continue
        live_entry = live_map.get(str(it.get("rel_path") or ""))
        if live_entry is None:
            base_row["status"] = "REVIEW"
            base_row["reason"] = "文件在复核时已不在原目录，请刷新待整理清单后重试"
            skipped_videos += 1
            preview_rows.append(base_row)
            continue
        live_excl, live_shared, _ = live_entry
        if set(live_excl) != set(comps_rel) or set(live_shared) != set(shared_comps_rel):
            base_row["status"] = "REVIEW"
            base_row["reason"] = "配套文件自上次扫描后已变化（新增或转为共用），已暂缓该组，请刷新后重新预览"
            skipped_videos += 1
            preview_rows.append(base_row)
            continue

        # 校验专属旁车文件（共用/归属不明旁车绝不抢占移动）
        comp_paths: List[Path] = []
        comp_stats: List[os.stat_result] = []
        comp_err = ""
        for cp_rel in comps_rel:
            try:
                cp_path = resolve_inbox_item_file(lib_root, {"rel_path": cp_rel})
                cp_st = cp_path.stat(follow_symlinks=False)
                comp_paths.append(cp_path)
                comp_stats.append(cp_st)
            except (OSError, ValueError) as exc:
                comp_err = f"配套文件不可用（{Path(cp_rel).name}）：{exc}"
                break
        if comp_err:
            base_row["status"] = "REVIEW"
            base_row["reason"] = comp_err
            skipped_videos += 1
            preview_rows.append(base_row)
            continue

        raw_dst = (lib_root / dst_rel)
        try:
            dst_resolved_parent = raw_dst.parent.resolve()
        except OSError as exc:
            base_row["status"] = "REVIEW"
            base_row["reason"] = f"目标路径异常：{exc}"
            skipped_videos += 1
            preview_rows.append(base_row)
            continue
        if not dst_resolved_parent.is_relative_to(lib_root):
            base_row["status"] = "REVIEW"
            base_row["reason"] = "目标路径超出媒体库范围"
            skipped_videos += 1
            preview_rows.append(base_row)
            continue
        target_cat = dst_rel.split("/", 1)[0]
        if target_cat not in VIDEO_CATEGORIES or target_cat == INBOX:
            base_row["status"] = "REVIEW"
            base_row["reason"] = f"非法目标大类：{target_cat}"
            skipped_videos += 1
            preview_rows.append(base_row)
            continue

        comp_suffixes = [_companion_suffix(video_path.stem, cp.name) for cp in comp_paths]
        cand_video_dst = lib_root / dst_rel
        cand_comp_dsts = [
            cand_video_dst.with_name(f"{cand_video_dst.stem}{sfx}") for sfx in comp_suffixes
        ]
        group_dsts = [cand_video_dst, *cand_comp_dsts]
        has_collision = any(
            g in namer.reserved or (namer._dir_exists(g.parent) and os.path.lexists(g))
            for g in group_dsts
        )
        renamed = False
        if has_collision:
            if safe_policy == "rename":
                final_video_dst, final_comp_dsts = namer.reserve_group(cand_video_dst, comp_suffixes)
                renamed = final_video_dst != cand_video_dst
            else:
                base_row["status"] = "SKIPPED"
                base_row["reason"] = "目标位置已存在同名文件（已按默认策略整组跳过）"
                skipped_videos += 1
                preview_rows.append(base_row)
                continue
        else:
            namer.reserved.update(group_dsts)
            final_video_dst = cand_video_dst
            final_comp_dsts = cand_comp_dsts

        final_dst_rel = str(final_video_dst.relative_to(lib_root)).replace("\\", "/")
        move_mode = _estimate_move_mode(int(v_st.st_dev), final_video_dst.parent, lib_root)
        group_total_bytes = int(v_st.st_size) + sum(int(s.st_size) for s in comp_stats)
        if move_mode == "copy":
            copy_videos += 1
            copy_files += 1 + len(comp_paths)
            copy_bytes += group_total_bytes
        else:
            fast_videos += 1
        planned_videos += 1
        companion_total += len(comp_paths)

        src_hint_raw = it.get("source_hint") if isinstance(it.get("source_hint"), dict) else {}
        src_hint_clean = {
            "source_tag": str(src_hint_raw.get("source_tag") or ""),
            "channel_folder": str(src_hint_raw.get("channel_folder") or ""),
            "source_name": str(src_hint_raw.get("source_name") or ""),
            "extra_hint": str(src_hint_raw.get("extra_hint") or ""),
        }
        manual_code_val = _sanitize_segment(str(choice.get("manual_code") or "").strip()) if has_override and str(choice.get("category") or "") == SCRAPABLE else ""
        detected_code = manual_code_val or str(it.get("detected_code") or "")
        group_key = str(video_path)
        plan_reason = f"{reason}（重名已整组加后缀保留）" if renamed else reason
        plans.append(MovePlan(
            src=video_path,
            dst=final_video_dst,
            category=target_cat,
            reason=plan_reason,
            detected_code=detected_code,
            status="PLANNED",
            size=int(v_st.st_size),
            mtime_ns=int(v_st.st_mtime_ns),
            video_group=group_key,
            manual_override=True,
            source_origin="inbox",
            source_hint=src_hint_clean,
        ))
        for cp_path, cp_st, cp_dst in zip(comp_paths, comp_stats, final_comp_dsts):
            plans.append(MovePlan(
                src=cp_path,
                dst=cp_dst,
                category=target_cat,
                reason="随主视频整组移动" + ("（同后缀改名）" if renamed else ""),
                detected_code=detected_code,
                status="PLANNED",
                size=int(cp_st.st_size),
                mtime_ns=int(cp_st.st_mtime_ns),
                video_group=group_key,
                manual_override=True,
                source_origin="inbox",
                source_hint=src_hint_clean,
            ))

        comp_sig = "|".join(
            f"{str(cp.relative_to(inbox_root)).replace(os.sep, '/')}:{s.st_dev}:{s.st_ino}:{s.st_size}:{s.st_mtime_ns}"
            for cp, s in zip(comp_paths, comp_stats)
        )
        digest.update(
            f"{iid}\0{v_st.st_dev}\0{v_st.st_ino}\0{v_st.st_size}\0{v_st.st_mtime_ns}\0"
            f"{comp_sig}\0{final_dst_rel}\0{safe_policy}\0".encode("utf-8")
        )
        base_row.update({
            "dst_rel": final_dst_rel,
            "reason": plan_reason,
            "move_mode": move_mode,
            "status": "PLANNED",
            "total_bytes": group_total_bytes,
            "renamed": renamed,
        })
        preview_rows.append(base_row)
        locked_entries.append({
            "item_id": iid,
            "rel_path": str(it.get("rel_path") or ""),
            "dst_rel": final_dst_rel,
            "dev": str(v_st.st_dev),
            "ino": str(v_st.st_ino),
            "size": int(v_st.st_size),
            "mtime_ns": int(v_st.st_mtime_ns),
            "shared_companions": list(shared_comps_rel),
            "companions": [
                {
                    "rel_path": str(cp.relative_to(inbox_root)).replace("\\", "/"),
                    "dst_rel": str(cp_dst.relative_to(lib_root)).replace("\\", "/"),
                    "dev": str(s.st_dev),
                    "ino": str(s.st_ino),
                    "size": int(s.st_size),
                    "mtime_ns": int(s.st_mtime_ns),
                }
                for cp, s, cp_dst in zip(comp_paths, comp_stats, final_comp_dsts)
            ],
            "category": target_cat,
            "reason": plan_reason,
            "detected_code": detected_code,
            "source_hint": src_hint_clean,
        })

    # 优先展示冲突/保留、改名、跨卷复制与跳过项，便于在大批次首页优先核对风险项
    def _preview_sort_key(row: Dict[str, Any]) -> Tuple[int, str]:
        st = str(row.get("status") or "")
        if st == "REVIEW" or row.get("is_conflict"):
            rank = 0
        elif row.get("renamed"):
            rank = 1
        elif row.get("move_mode") == "copy":
            rank = 2
        elif st == "SKIPPED":
            rank = 3
        else:
            rank = 4
        return (rank, str(row.get("src_rel") or ""))

    preview_rows.sort(key=_preview_sort_key)

    # plan_digest 用于跨视图一致性校验；preview_id 每次预览独立签发，避免回滚后无法再次执行
    digest.update(f"policy={safe_policy};allow_conflicts={int(bool(allow_conflicts))};n={len(locked_entries)}".encode("utf-8"))
    plan_digest = f"inbox-plan-{digest.hexdigest()}"
    preview_id = f"inbox-{uuid4().hex}"
    summary: Dict[str, Any] = {
        "preview_id": preview_id,
        "plan_digest": plan_digest,
        "view": safe_view,
        "conflict_policy": safe_policy,
        "allow_conflicts": bool(allow_conflicts),
        "video_count": len(preview_rows),
        "total_items": len(preview_rows),
        "page_size": 100,
        "planned_video_count": planned_videos,
        "skipped_video_count": skipped_videos,
        "companion_count": companion_total,
        "conflict_count": conflict_total,
        "missing_code_01_count": missing_code_01_total,
        "excluded_count": len(excluded_items),
        "deferred_count": len(deferred_items),
        "fast_videos": fast_videos,
        "copy_videos": copy_videos,
        "copy_files": copy_files,
        "copy_bytes": copy_bytes,
        "read_only": False,
        "execution_enabled": planned_videos > 0,
        "notice": (
            f"已锁定 {planned_videos} 部主视频（配套 {companion_total} 个）；"
            + (f"其中 {missing_code_01_total} 部因缺少可靠番号已拦截留在原处；" if missing_code_01_total > 0 else "")
            + (f"预计跨卷复制 {copy_files} 个文件。" if copy_files > 0 else "预计全部同卷快速移动。")
            + "确认后执行移动，可在「回滚记录」中整批恢复。"
            if planned_videos > 0
            else (
                f"当前没有可直接移动的视频（{missing_code_01_total} 部因缺少可靠番号归入 01 已默认拦截）。"
                if missing_code_01_total > 0
                else "当前没有可直接移动的视频（请检查冲突项、重名策略或筛选范围）。"
            )
        ),
        "items": preview_rows[:300],
        "truncated": len(preview_rows) > 300,
        "_all_preview_rows": preview_rows,
    }
    return plans, summary, locked_entries


def _sanitize_rel_dir(parent_rel: str) -> str:
    raw = str(parent_rel or ".").replace("\\", "/").strip("/")
    if not raw or raw == ".":
        return ""
    segs: List[str] = []
    for part in raw.split("/"):
        p = part.strip()
        if not p or p in (".", ".."):
            continue
        safe = _sanitize_segment(p)
        if safe and safe not in (".", ".."):
            segs.append(safe)
    return "/".join(segs)


def suggest_target_rel_path(item: Dict[str, Any], choice: Dict[str, Any]) -> Tuple[str, str]:
    """根据用户右侧目标选择计算只读目标相对路径示例（不创建目录，不触碰磁盘）。"""
    category = str(choice.get("category") or "").strip()
    if category not in VIDEO_CATEGORIES:
        category = INBOX
    filename = str(item.get("filename") or Path(str(item.get("rel_path") or "video.mp4")).name)
    if category == INBOX:
        return f"{INBOX}/{item.get('rel_path')}", "保留在待整理目录"

    mode = str(choice.get("mode") or "keep_collection").strip()
    if mode not in VALID_TARGET_MODES:
        mode = "keep_collection"
    source_label = _sanitize_segment(str(choice.get("source") or "").strip())
    custom_name = _sanitize_segment(str(choice.get("folder_name") or "").strip())
    subcategory = str(choice.get("subcategory") or "").strip()
    parent_rel = str(item.get("parent_rel") or ".")
    rel_coll = _sanitize_rel_dir(parent_rel)

    if category == SCRAPABLE:
        manual_code = _sanitize_segment(str(choice.get("manual_code") or "").strip())
        code = _sanitize_segment(str(manual_code or item.get("detected_code") or custom_name or "").strip())
        if manual_code:
            folder = f"{SCRAPABLE}/{manual_code}"
            return f"{folder}/{filename}", f"人工确认番号归入可刮削影视（{manual_code}）"
        if mode == "direct":
            folder = f"{SCRAPABLE}/{custom_name}" if custom_name else SCRAPABLE
        elif code:
            folder = f"{SCRAPABLE}/{code}"
        elif rel_coll:
            folder = f"{SCRAPABLE}/{rel_coll}"
        else:
            folder = SCRAPABLE
        return f"{folder}/{filename}", "可刮削影视（仅建议路径，保留原文件名）"

    if category == SOCIAL:
        platform = str(item.get("platform_hint") or "").strip().lower()
        base_source = source_label or (platform if platform else UNKNOWN_PLATFORM_DIR)
        base_source = _sanitize_segment(base_source) or UNKNOWN_PLATFORM_DIR
        accounts = list(item.get("accounts") or [])
        if mode == "split_by_account" and len(accounts) == 1:
            acc_seg = _sanitize_segment(f"@{accounts[0]}")
            return f"{SOCIAL}/{base_source}/{acc_seg}/{filename}", f"按账号拆分（来源：{base_source}）"
        if mode == "direct":
            folder = f"{SOCIAL}/{base_source}"
            if custom_name:
                folder = f"{folder}/{custom_name}"
            return f"{folder}/{filename}", "直接归入社媒所选目录"
        coll = custom_name or rel_coll
        folder = f"{SOCIAL}/{base_source}/{coll}" if coll else f"{SOCIAL}/{base_source}"
        return f"{folder}/{filename}", "保留合集归入社媒目录"

    # category == ANIMATION
    sub = _sanitize_segment(subcategory) if subcategory in VALID_ANIME_SUBCATEGORIES else ""
    parts = [ANIMATION]
    if sub:
        parts.append(sub)
    if mode != "direct":
        coll = custom_name or rel_coll
        if coll:
            parts.append(coll)
    elif custom_name:
        parts.append(custom_name)
    return f"{'/'.join(parts)}/{filename}", "动漫 / 3D（保留原文件名）"


def resolve_inbox_item_file(library_root: Path, item: Dict[str, Any]) -> Path:
    """严格校验已登记条目仍位于 ``<library_root>/04_待整理_Inbox`` 内且非符号链接。"""
    lib_root = library_root.resolve()
    inbox_root = (lib_root / INBOX).resolve()
    rel_text = str(item.get("rel_path") or "").replace("\\", "/")
    if not rel_text or rel_text.startswith("/") or ".." in Path(rel_text).parts:
        raise ValueError("条目相对路径非法")
    candidate = inbox_root / rel_text
    if candidate.is_symlink():
        raise ValueError("拒绝访问符号链接")
    resolved = candidate.resolve(strict=True)
    if not resolved.is_relative_to(inbox_root):
        raise ValueError("条目超出待整理目录范围")
    st = resolved.stat(follow_symlinks=False)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("目标不是普通文件")
    return resolved


def _prune_inbox_thumb_cache(cache_dir: Path, max_files: int = MAX_INBOX_THUMB_CACHE) -> None:
    try:
        entries = []
        with os.scandir(cache_dir) as it:
            for de in it:
                if de.is_file() and de.name.endswith(".jpg"):
                    try:
                        entries.append((de.stat().st_mtime, de.path))
                    except OSError:
                        pass
        if len(entries) <= max_files:
            return
        entries.sort(key=lambda x: x[0])
        keep = max(100, int(max_files * 0.8))
        for _, p in entries[: len(entries) - keep]:
            try:
                os.remove(p)
            except OSError:
                pass
    except OSError:
        pass


def extract_inbox_thumbnail(
    file_path: Path,
    cache_dir: Path,
    *,
    dev: str,
    ino: str,
    size: int,
    mtime_ns: int,
    slot: int = 0,
) -> Optional[Tuple[bytes, str]]:
    """按文件身份缓存并低并发抽取 320px JPEG 样图（不依赖下载计划条目 ID）。"""
    safe_slot = max(0, min(int(slot), 2))
    key = hashlib.sha256(
        f"{dev}:{ino}:{size}:{mtime_ns}:{safe_slot}".encode("utf-8")
    ).hexdigest()
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_path = cache_dir / f"{key}.jpg"
    if cache_path.is_file():
        try:
            data = cache_path.read_bytes()
            if data:
                return data, "image/jpeg"
        except OSError:
            pass

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    fallbacks = (1.5, 25.0, 90.0)
    seek_sec = fallbacks[safe_slot]

    def _run_at(ts: float) -> Optional[bytes]:
        try:
            with _THUMB_SEMAPHORE:
                proc = subprocess.run(
                    [
                        ffmpeg,
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-ss",
                        f"{ts:.2f}",
                        "-i",
                        str(file_path),
                        "-frames:v",
                        "1",
                        "-vf",
                        "scale=320:-2",
                        "-q:v",
                        "6",
                        "-f",
                        "image2pipe",
                        "-vcodec",
                        "mjpeg",
                        "pipe:1",
                    ],
                    capture_output=True,
                    timeout=12,
                    check=False,
                )
            if proc.returncode == 0 and proc.stdout and len(proc.stdout) > 200:
                return proc.stdout
        except Exception:
            return None
        return None

    img = _run_at(seek_sec) or (_run_at(0.0) if seek_sec > 0 else None)
    if not img:
        return None
    try:
        tmp = cache_path.with_name(f".{cache_path.name}.{os.getpid()}.tmp")
        tmp.write_bytes(img)
        os.replace(tmp, cache_path)
        _prune_inbox_thumb_cache(cache_dir)
    except OSError:
        pass
    return img, "image/jpeg"
