#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Peach 库内媒体整理与误归档复查引擎（P0-A 只读清单、历史批次核对与分组，纯标准库）。

严格约束：
- 仅枚举 ``01_可刮削影视``、``02_素人_社媒``、``03_动漫_3D`` 三个大类内的普通文件，
  严格忽略 ``04_待整理_Inbox``、隐藏目录、``.peach-tidy-trash``、``@eaDir`` 与符号链接。
- 扫描与浏览全程对媒体目录保持零写入，且不读取任何视频文件内容（``video_hash_bytes == 0``）。
- 历史批次关联读取全部 ``undo_log*.csv``（绝不截断），以 ``(current_path + dev/ino/size/mtime_ns)``
  核实对应关系，不单独凭文件名或 inode 下结论，也不擅自将来源不明批次判定为误归档。
- “糖心”等平台词仅记录为 ``clues["platform_candidate"]`` 建议线索，绝不自动改大类或自动标冲突。
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import os
import posixpath
import re
import stat
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple
from uuid import uuid4

from .classifier import (
    ANIMATION,
    ANIMATION_HINT,
    INBOX,
    SCRAPABLE,
    SOCIAL,
    SOCIAL_HINT,
    VIDEO_CATEGORIES,
    VIDEO_EXTS,
    _sanitize_segment,
)
from .inbox import (
    LOOSE_ROOT_LABEL,
    UNKNOWN_PLATFORM_DIR,
    VALID_CONFLICT_POLICIES,
    _companion_suffix,
    _detect_platform_hint,
    _estimate_move_mode,
    _extract_nickname_prefix,
    _scan_dir_files,
    _select_samples,
    anonymous_item_id,
    extract_account_clues,
    extract_inbox_thumbnail,
    is_generic_filename,
    normalize_collection_name,
    read_nfo_clues,
    suggest_target_rel_path,
)
from .scrape_codes import SERIAL_PREFIXES, identify_code
from .transfer import UNDO_CSV_FIELDS, MovePlan, TargetNames

LIBRARY_CATEGORIES: Tuple[str, ...] = (SCRAPABLE, SOCIAL, ANIMATION)
LIBRARY_VALID_VIEWS: Tuple[str, ...] = ("dir", "batch", "account", "collection", "actor", "loose")
LIBRARY_VALID_REVIEW_STATUSES: Tuple[str, ...] = (
    "",
    "pending",
    "keep",
    "defer",
    "suspicious_01",
    "conflict",
    "selected",
    "excluded",
)
LIBRARY_RULES_VERSION = 1

_IGNORE_DIR_NAMES = frozenset({"@eadir", ".peach-tidy-trash", "$recycle.bin", "system volume information"})
_ORIGIN_LABELS: Dict[str, str] = {
    "inbox": "待整理批次",
    "inbox_legacy": "待整理历史批次",
    "library": "库内整理",
    "code_review": "归档复核",
    "unknown": "历史待核实",
}
_PLATFORM_CANDIDATE_PATTERNS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"糖心|(?<![a-z0-9])tangxin(?![a-z0-9])", re.I), "糖心"),
    (re.compile(r"麻豆|(?<![a-z0-9])madou(?![a-z0-9])", re.I), "麻豆"),
    (re.compile(r"海角", re.I), "海角"),
    (re.compile(r"蜜桃", re.I), "蜜桃"),
    (re.compile(r"杏吧", re.I), "杏吧"),
    (re.compile(r"果冻", re.I), "果冻"),
    (re.compile(r"皇家华人", re.I), "皇家华人"),
    (re.compile(r"天美", re.I), "天美"),
    (re.compile(r"星空", re.I), "星空"),
)
_BATCH_TS_RE = re.compile(r"(\d{8})[_-]?(\d{6})")
_DATE_OR_PURE_DIGITS_RE = re.compile(r"^(?:\d+|\d{4}[-_.]\d{2}[-_.]\d{2}(?:[-_.]\d+)?)$")
_MANUAL_SERIAL_RE = re.compile(r"^([A-Z]{2,8})[-_ ]?\d+$", re.I)
_KNOWN_ROOT_CATS = (SCRAPABLE, SOCIAL, ANIMATION, INBOX)


def _norm_path(raw: str) -> str:
    """将任意 POSIX/Windows 路径归一化为正斜杠形式，仅用于只读字符串比较。"""
    text = str(raw or "").strip().replace("\\", "/")
    if not text:
        return ""
    drive_prefix = ""
    if len(text) >= 2 and text[1] == ":" and text[0].isalpha():
        drive_prefix = text[:2].lower()
        rest = text[2:]
        if not rest.startswith("/"):
            rest = "/" + rest
        norm_rest = posixpath.normpath(rest)
        return f"{drive_prefix}{norm_rest}"
    if text.startswith("//"):
        norm_tail = posixpath.normpath(text[1:])
        return "/" + norm_tail
    return posixpath.normpath(text)


def _path_match_key(raw: str) -> str:
    norm = _norm_path(raw)
    return norm.lower() if os.name == "nt" else norm


def _extract_rel_under_root(raw_path: str, library_root: Path) -> str:
    """提取路径相对于媒体库根目录的相对路径；不匹配时返回空字符串。"""
    norm_p = _norm_path(raw_path)
    norm_root = _norm_path(str(library_root))
    if not norm_p or not norm_root:
        return ""
    cmp_p = norm_p.lower() if os.name == "nt" else norm_p
    cmp_root = (norm_root.lower() if os.name == "nt" else norm_root).rstrip("/")
    if cmp_p.startswith(cmp_root + "/"):
        return norm_p[len(cmp_root) + 1 :]
    return ""


def _extract_category_tail(raw_path: str) -> str:
    """从遗留路径（如旧容器挂载前缀）中识别已知大类起始的相对尾部。"""
    norm_p = _norm_path(raw_path)
    if not norm_p:
        return ""
    parts = [p for p in norm_p.split("/") if p]
    for idx, part in enumerate(parts):
        if part in _KNOWN_ROOT_CATS and idx + 1 < len(parts):
            return "/".join(parts[idx:])
    return ""


def _is_path_in_inbox(raw_path: str, library_root: Path) -> bool:
    rel = _extract_rel_under_root(raw_path, library_root)
    if rel:
        return rel == INBOX or rel.startswith(f"{INBOX}/")
    tail = _extract_category_tail(raw_path)
    return bool(tail and (tail == INBOX or tail.startswith(f"{INBOX}/")))


def _parse_int_field(val: Any) -> Optional[int]:
    if val is None:
        return None
    text = str(val).strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _extract_identity_tuple(
    dev: Any,
    ino: Any,
    size: Any,
    mtime_ns: Any,
) -> Optional[Tuple[str, str, int, int]]:
    d = str(dev if dev is not None else "").strip()
    i = str(ino if ino is not None else "").strip()
    s = _parse_int_field(size)
    m = _parse_int_field(mtime_ns)
    if not d or not i or s is None or m is None or s < 0 or m <= 0:
        return None
    return (d, i, s, m)


def _item_identity_tuple(item: Dict[str, Any]) -> Optional[Tuple[str, str, int, int]]:
    return _extract_identity_tuple(
        item.get("dev"),
        item.get("ino"),
        item.get("size"),
        item.get("mtime_ns"),
    )


def _identity_matches(item: Dict[str, Any], expected: Optional[Tuple[str, str, int, int]]) -> bool:
    if expected is None:
        return False
    actual = _item_identity_tuple(item)
    return actual is not None and actual == expected


def _read_state_json_readonly(csv_path: Path) -> Dict[str, Any]:
    state_path = csv_path.with_name(f"{csv_path.name}.state.json")
    try:
        if state_path.is_symlink() or not state_path.is_file():
            return {}
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _infer_batch_created_at(csv_path: Path, state_json: Dict[str, Any]) -> float:
    raw_ts = state_json.get("created_at")
    if isinstance(raw_ts, (int, float)) and raw_ts > 0:
        return float(raw_ts)
    m = _BATCH_TS_RE.search(csv_path.stem)
    if m:
        try:
            parsed = dt.datetime.strptime(f"{m.group(1)}{m.group(2)}", "%Y%m%d%H%M%S")
            return float(parsed.timestamp())
        except ValueError:
            pass
    try:
        return float(csv_path.stat(follow_symlinks=False).st_mtime)
    except OSError:
        return 0.0


def _load_archive_meta_map(task_store: Any) -> Dict[str, Dict[str, Any]]:
    if task_store is None or not hasattr(task_store, "list_archive_metadata"):
        return {}
    try:
        raw = task_store.list_archive_metadata() or {}
    except Exception:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for k, v in raw.items():
        if not isinstance(v, dict):
            continue
        out[_path_match_key(str(k))] = v
    return out


def _detect_platform_candidate(
    stem: str,
    rel_parts: Tuple[str, ...],
    meta: Optional[Dict[str, Any]],
    nfo_data: Optional[Dict[str, Any]] = None,
) -> str:
    """识别“糖心”等平台候选词（仅作建议线索，绝不自动改变分类或标冲突）。"""
    chunks: List[str] = [stem, *rel_parts[:-1]]
    if meta:
        chunks.extend(
            str(meta.get(k) or "") for k in ("channel_folder", "source_name", "extra_hint", "reason")
        )
    if nfo_data:
        chunks.append(str(nfo_data.get("title") or ""))
        chunks.extend(str(t) for t in (nfo_data.get("tags") or []))
    text = unicodedata.normalize("NFKC", " ".join(chunks))
    for pat, label in _PLATFORM_CANDIDATE_PATTERNS:
        if pat.search(text):
            return label
    return ""


def _is_non_code_token(raw_code: str) -> bool:
    norm = unicodedata.normalize("NFKC", str(raw_code or "")).strip()
    if not norm:
        return True
    if _DATE_OR_PURE_DIGITS_RE.match(norm):
        return True
    if is_generic_filename(norm):
        return True
    m = _MANUAL_SERIAL_RE.match(norm)
    if m and m.group(1).upper() in SERIAL_PREFIXES:
        return True
    return False


def _category_sub_dir(category: str, parent_rel: str) -> str:
    """返回相对大类根目录的父目录（位于大类根目录散件时返回 ``"."``）。"""
    norm = str(parent_rel or "").replace("\\", "/").strip("/")
    if not norm or norm == category:
        return "."
    if norm.startswith(f"{category}/"):
        return norm[len(category) + 1 :]
    return norm


def _dir_tree_key(category: str, parent_rel: str) -> str:
    sub = _category_sub_dir(category, parent_rel)
    if sub == ".":
        return f"{category}/."
    top = sub.split("/", 1)[0]
    return f"{category}/{top}"


def _build_clue_summary(item: Dict[str, Any]) -> Dict[str, str]:
    clues = item.get("clues") if isinstance(item.get("clues"), dict) else {}
    return {
        "filename": str(clues.get("filename") or ""),
        "dir": str(clues.get("dir") or ""),
        "nfo": str(clues.get("nfo") or ""),
        "caption": str(clues.get("caption") or ""),
        "history": str(clues.get("history") or ""),
        "platform_candidate": str(clues.get("platform_candidate") or ""),
    }


def _meta_signature(meta: Optional[Dict[str, Any]]) -> str:
    if not meta:
        return ""
    return "|".join(
        str(meta.get(k) or "")
        for k in (
            "original_path",
            "source_tag",
            "channel_folder",
            "source_name",
            "extra_hint",
            "detected_code",
            "category",
            "reason",
            "manual_override",
            "dst_dev",
            "dst_ino",
            "dst_size",
            "dst_mtime_ns",
        )
    )


def _has_meta_identity_match(meta: Optional[Dict[str, Any]], v_st: os.stat_result) -> Optional[Dict[str, Any]]:
    if not meta:
        return None
    exp = _extract_identity_tuple(
        meta.get("dst_dev"),
        meta.get("dst_ino"),
        meta.get("dst_size"),
        meta.get("dst_mtime_ns"),
    )
    if exp is not None:
        actual = (str(v_st.st_dev), str(v_st.st_ino), int(v_st.st_size), int(v_st.st_mtime_ns))
        return meta if actual == exp else None
    return meta


def _parse_single_csv(csv_path: Path) -> Tuple[List[str], List[Dict[str, Any]], bool]:
    """只读读取完整 ``undo_log*.csv``，返回 ``(fieldnames, rows, parse_ok)``，绝不截断。"""
    try:
        with csv_path.open("r", newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            fieldnames = list(reader.fieldnames or [])
            rows: List[Dict[str, Any]] = []
            for idx, raw in enumerate(reader):
                if not isinstance(raw, dict):
                    continue
                cur = str(raw.get("current_path") or "").strip()
                orig = str(raw.get("original_path") or "").strip()
                if not cur and not orig:
                    continue
                rows.append({
                    "row_key": str(idx),
                    "current_path": cur,
                    "original_path": orig,
                    "dst_dev": str(raw.get("dst_dev") or "").strip(),
                    "dst_ino": str(raw.get("dst_ino") or "").strip(),
                    "dst_size": str(raw.get("dst_size") or "").strip(),
                    "dst_mtime_ns": str(raw.get("dst_mtime_ns") or "").strip(),
                })
            return fieldnames, rows, True
    except (OSError, csv.Error, UnicodeError):
        return [], [], False


def _match_current_item_by_path(
    raw_path: str,
    library_root: Path,
    item_by_rel_key: Dict[str, Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    rel = _extract_rel_under_root(raw_path, library_root)
    if rel:
        hit = item_by_rel_key.get(_path_match_key(rel))
        if hit is not None:
            return hit
    tail = _extract_category_tail(raw_path)
    if tail:
        return item_by_rel_key.get(_path_match_key(tail))
    return None


def _is_regular_file_under_lib(raw_path: str, library_root: Path) -> bool:
    rel = _extract_rel_under_root(raw_path, library_root)
    if not rel:
        return False
    parts = Path(rel).parts
    if not parts or ".." in parts or any(p.startswith(".") for p in parts):
        return False
    cand = library_root / rel
    try:
        cur = library_root
        for seg in parts:
            cur = cur / seg
            if cur.is_symlink():
                return False
        st = cand.stat(follow_symlinks=False)
        return stat.S_ISREG(st.st_mode)
    except OSError:
        return False


def reconcile_history_batches(
    library_root: Path,
    data_dir: Path,
    task_store: Any,
    current_items: List[Dict[str, Any]],
    archive_meta_map: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, List[Dict[str, Any]]]]:
    """只读核对全部历史 ``undo_log*.csv`` 批次与当前 01～03 清单的对应关系。

    返回 ``(batch_summaries, batch_links, item_batch_refs)``。
    """
    lib_root = library_root.resolve()
    data_root = data_dir.resolve() if data_dir.exists() else data_dir

    # 读取 TaskStore 辅助索引（均做兼容降级）
    undo_batches_map: Dict[str, Dict[str, Any]] = {}
    inbox_exec_map: Dict[str, Dict[str, Any]] = {}
    mj_committed_rows: List[Dict[str, Any]] = []
    uj_committed_keys_map: Dict[str, Set[str]] = {}
    incomplete_mj_rows: List[Dict[str, Any]] = []
    incomplete_uj_groups: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}

    if task_store is not None:
        if hasattr(task_store, "list_undo_batches_map"):
            try:
                undo_batches_map = dict(task_store.list_undo_batches_map() or {})
            except Exception:
                undo_batches_map = {}
        if hasattr(task_store, "get_inbox_executions_by_undo_log"):
            try:
                inbox_exec_map = dict(task_store.get_inbox_executions_by_undo_log() or {})
            except Exception:
                inbox_exec_map = {}
        if hasattr(task_store, "list_committed_move_journal_rows"):
            try:
                mj_committed_rows = list(task_store.list_committed_move_journal_rows() or [])
            except Exception:
                mj_committed_rows = []
        if hasattr(task_store, "list_committed_undo_row_keys_map"):
            try:
                uj_committed_keys_map = {
                    str(k): {str(rk) for rk in (v or set())}
                    for k, v in (task_store.list_committed_undo_row_keys_map() or {}).items()
                }
            except Exception:
                uj_committed_keys_map = {}
        if hasattr(task_store, "list_incomplete_journal"):
            try:
                incomplete_mj_rows = list(task_store.list_incomplete_journal() or [])
            except Exception:
                incomplete_mj_rows = []
        if hasattr(task_store, "list_incomplete_undo_groups"):
            try:
                incomplete_uj_groups = dict(task_store.list_incomplete_undo_groups() or {})
            except Exception:
                incomplete_uj_groups = {}

    if archive_meta_map is None:
        norm_arch_meta = _load_archive_meta_map(task_store)
    else:
        norm_arch_meta = {_path_match_key(str(k)): v for k, v in archive_meta_map.items() if isinstance(v, dict)}

    # 当前清单仅以路径键索引（身份必须二次比对）
    item_by_rel_key: Dict[str, Dict[str, Any]] = {
        _path_match_key(str(it["rel_path"])): it for it in current_items if it.get("rel_path")
    }

    # archive_metadata 按 original_path 建立候选索引（需与预期身份一致才视为 moved_later）
    arch_by_orig_key: Dict[str, List[Tuple[str, Dict[str, Any]]]] = defaultdict(list)
    for cur_key, meta in norm_arch_meta.items():
        orig_raw = str(meta.get("original_path") or "").strip()
        if orig_raw:
            arch_by_orig_key[_path_match_key(orig_raw)].append((cur_key, meta))

    # move_journal 按 (batch, dst, src) 建身份补充索引
    mj_identity_lookup: Dict[Tuple[str, str, str], Tuple[str, str, int, int]] = {}
    for row in mj_committed_rows:
        b_name = str(row.get("undo_log_name") or (Path(str(row.get("undo_log") or "")).name if row.get("undo_log") else ""))
        dst_k = _path_match_key(str(row.get("dst") or ""))
        src_k = _path_match_key(str(row.get("src") or ""))
        ident = _extract_identity_tuple(
            row.get("dst_dev"),
            row.get("dst_ino"),
            row.get("dst_size") if _parse_int_field(row.get("dst_size")) not in (None, 0) else row.get("src_size"),
            row.get("dst_mtime_ns") if _parse_int_field(row.get("dst_mtime_ns")) not in (None, 0) else row.get("src_mtime_ns"),
        )
        if b_name and dst_k and src_k and ident is not None:
            mj_identity_lookup[(b_name, dst_k, src_k)] = ident

    # 未完成事务索引
    incomplete_mj_batches: Set[str] = set()
    incomplete_mj_keys: Set[Tuple[str, str, str]] = set()
    for row in incomplete_mj_rows:
        b_name = str(row.get("undo_log_name") or (Path(str(row.get("undo_log") or "")).name if row.get("undo_log") else ""))
        if not b_name:
            continue
        incomplete_mj_batches.add(b_name)
        incomplete_mj_keys.add((
            b_name,
            _path_match_key(str(row.get("dst") or "")),
            _path_match_key(str(row.get("src") or "")),
        ))

    incomplete_uj_batches: Set[str] = set()
    incomplete_uj_row_keys: Dict[str, Set[str]] = defaultdict(set)
    for (b_name, _gk), u_rows in incomplete_uj_groups.items():
        if not b_name:
            continue
        incomplete_uj_batches.add(b_name)
        for ur in u_rows:
            rk = str(ur.get("row_key") or "").strip()
            if rk:
                incomplete_uj_row_keys[b_name].add(rk)

    # 第一遍：安全枚举并读取全部 undo_log*.csv（不跳过 >300 条、不跟随符号链接）
    parsed_batches: List[Dict[str, Any]] = []
    reverted_edges_by_batch: Dict[str, Set[Tuple[str, str]]] = defaultdict(set)
    fully_reverted_batches: Set[str] = set()

    if data_root.is_dir() and not data_root.is_symlink():
        for csv_path in sorted(data_root.glob("undo_log*.csv")):
            try:
                if csv_path.is_symlink():
                    continue
                st = csv_path.stat(follow_symlinks=False)
                if not stat.S_ISREG(st.st_mode):
                    continue
                if not csv_path.resolve(strict=True).is_relative_to(data_root):
                    continue
            except OSError:
                continue

            batch_name = csv_path.name
            state_json = _read_state_json_readonly(csv_path)
            fieldnames, all_rows, parse_ok = _parse_single_csv(csv_path)
            db_batch = undo_batches_map.get(batch_name) or {}
            restored_set: Set[str] = set()
            for src_list in (
                db_batch.get("restored_rows") or [],
                state_json.get("restored_rows") or [],
            ):
                if isinstance(src_list, (list, set, tuple)):
                    restored_set.update(str(x) for x in src_list if str(x) != "")
            restored_set.update(uj_committed_keys_map.get(batch_name, set()))

            for r in all_rows:
                if r["row_key"] in restored_set:
                    reverted_edges_by_batch[batch_name].add((
                        _path_match_key(r["current_path"]),
                        _path_match_key(r["original_path"]),
                    ))
            if bool(db_batch.get("completed")) or (
                all_rows and all(r["row_key"] in restored_set for r in all_rows)
            ):
                fully_reverted_batches.add(batch_name)

            primary_rows = [
                r for r in all_rows
                if Path(r["current_path"].replace("\\", "/")).suffix.lower() in VIDEO_EXTS
            ]
            csv_has_identity = (
                UNDO_CSV_FIELDS[2] in fieldnames
                and UNDO_CSV_FIELDS[3] in fieldnames
                and UNDO_CSV_FIELDS[4] in fieldnames
                and UNDO_CSV_FIELDS[5] in fieldnames
            )

            db_origin = str(db_batch.get("origin") or "").strip().lower()
            any_primary_orig_in_04 = any(_is_path_in_inbox(r["original_path"], lib_root) for r in primary_rows)
            if db_origin == "inbox" or batch_name in inbox_exec_map:
                origin = "inbox"
            elif db_origin == "library":
                origin = "library"
            elif not db_origin and any_primary_orig_in_04:
                origin = "inbox_legacy"
            elif batch_name.startswith("undo_log_codes_") and db_origin and db_origin != "inbox":
                origin = "code_review"
            else:
                origin = "unknown"

            parsed_batches.append({
                "batch_name": batch_name,
                "origin": origin,
                "origin_label": _ORIGIN_LABELS[origin],
                "db_batch": db_batch,
                "state_json": state_json,
                "created_at": _infer_batch_created_at(csv_path, state_json),
                "primary_rows": primary_rows,
                "restored_set": restored_set,
                "csv_has_identity": csv_has_identity,
                "parse_ok": parse_ok,
            })

    # 构建有效（未回滚）后续 move_journal 链路索引
    mj_later_by_src: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in mj_committed_rows:
        b_name = str(row.get("undo_log_name") or (Path(str(row.get("undo_log") or "")).name if row.get("undo_log") else ""))
        if not b_name or b_name in fully_reverted_batches:
            continue
        dst_k = _path_match_key(str(row.get("dst") or ""))
        src_k = _path_match_key(str(row.get("src") or ""))
        if not dst_k or not src_k:
            continue
        if (dst_k, src_k) in reverted_edges_by_batch.get(b_name, set()):
            continue
        mj_later_by_src[src_k].append(row)

    def _trace_later_move(
        start_batch: str,
        start_dst_key: str,
        start_ident: Optional[Tuple[str, str, int, int]],
    ) -> Tuple[Optional[Dict[str, Any]], List[str]]:
        """沿已提交且未回滚的 ``move_journal`` / ``archive_metadata`` 追踪后续移动。"""
        cur_key = start_dst_key
        cur_ident = start_ident
        visited: Set[str] = {cur_key}
        later_batches: List[str] = []
        moved_any = False

        for _ in range(16):
            candidates = mj_later_by_src.get(cur_key, [])
            next_row: Optional[Dict[str, Any]] = None
            for cand in candidates:
                c_batch = str(cand.get("undo_log_name") or (Path(str(cand.get("undo_log") or "")).name if cand.get("undo_log") else ""))
                if not c_batch or c_batch == start_batch:
                    continue
                c_dst_key = _path_match_key(str(cand.get("dst") or ""))
                if not c_dst_key or c_dst_key in visited:
                    continue
                c_src_ident = _extract_identity_tuple(
                    cand.get("src_dev"),
                    cand.get("src_ino"),
                    cand.get("src_size"),
                    cand.get("src_mtime_ns"),
                )
                if cur_ident is not None and c_src_ident is not None and c_src_ident != cur_ident:
                    continue
                if cur_ident is None and c_src_ident is None:
                    # 双方均无身份时，不能仅靠路径推断同一文件
                    continue
                next_row = cand
                break

            if next_row is None:
                break

            moved_any = True
            c_batch = str(next_row.get("undo_log_name") or (Path(str(next_row.get("undo_log") or "")).name if next_row.get("undo_log") else ""))
            if c_batch and c_batch not in later_batches:
                later_batches.append(c_batch)
            cur_key = _path_match_key(str(next_row.get("dst") or ""))
            visited.add(cur_key)
            next_ident = _extract_identity_tuple(
                next_row.get("dst_dev"),
                next_row.get("dst_ino"),
                next_row.get("dst_size") if _parse_int_field(next_row.get("dst_size")) not in (None, 0) else next_row.get("src_size"),
                next_row.get("dst_mtime_ns") if _parse_int_field(next_row.get("dst_mtime_ns")) not in (None, 0) else next_row.get("src_mtime_ns"),
            )
            if next_ident is not None:
                cur_ident = next_ident
            dest_item = _match_current_item_by_path(str(next_row.get("dst") or ""), lib_root, item_by_rel_key)
            if dest_item is not None:
                if cur_ident is not None and _identity_matches(dest_item, cur_ident):
                    return dest_item, later_batches
                if cur_ident is None:
                    continue
            # 继续沿链路追踪下一步

        if moved_any:
            return None, later_batches

        # 回退检查 archive_metadata.original_path（严格要求身份一致）
        if start_ident is not None:
            for dest_raw_key, meta in arch_by_orig_key.get(start_dst_key, []):
                dest_item = _match_current_item_by_path(dest_raw_key, lib_root, item_by_rel_key)
                if dest_item is not None and _identity_matches(dest_item, start_ident):
                    return dest_item, later_batches
        return None, []

    batch_summaries: List[Dict[str, Any]] = []
    batch_links_dedup: Dict[Tuple[str, str], Dict[str, Any]] = {}
    item_batch_refs: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    _link_rank = {"verified": 0, "moved_later": 1, "incomplete": 2}

    for pb in parsed_batches:
        batch_name = pb["batch_name"]
        origin = pb["origin"]
        origin_label = pb["origin_label"]
        db_batch = pb["db_batch"]
        restored_set = pb["restored_set"]
        primary_rows = pb["primary_rows"]

        verified_count = 0
        reverted_count = 0
        moved_later_count = 0
        replaced_count = 0
        missing_count = 0
        incomplete_count = 0
        in_01_count = 0
        in_01_no_code_manual_count = 0
        later_batches_set: Set[str] = set()

        for row in primary_rows:
            row_key = row["row_key"]
            raw_cur = row["current_path"]
            raw_orig = row["original_path"]
            dst_key = _path_match_key(raw_cur)
            src_key = _path_match_key(raw_orig)

            exp_ident = _extract_identity_tuple(
                row["dst_dev"],
                row["dst_ino"],
                row["dst_size"],
                row["dst_mtime_ns"],
            )
            if exp_ident is None:
                exp_ident = mj_identity_lookup.get((batch_name, dst_key, src_key))

            linked_item: Optional[Dict[str, Any]] = None
            status = "missing"

            if row_key in restored_set:
                status = "reverted"
                reverted_count += 1
            elif (
                (batch_name, dst_key, src_key) in incomplete_mj_keys
                or row_key in incomplete_uj_row_keys.get(batch_name, set())
            ):
                status = "incomplete"
                incomplete_count += 1
            else:
                cur_item = _match_current_item_by_path(raw_cur, lib_root, item_by_rel_key)
                if cur_item is not None:
                    if exp_ident is not None and _identity_matches(cur_item, exp_ident):
                        status = "verified"
                        verified_count += 1
                        linked_item = cur_item
                    else:
                        # 路径处文件身份不一致，或批次与日志均缺失可核对身份 -> 绝不误判为 verified
                        status = "replaced"
                        replaced_count += 1
                else:
                    moved_item, chain_batches = _trace_later_move(batch_name, dst_key, exp_ident)
                    if moved_item is not None or chain_batches:
                        status = "moved_later"
                        moved_later_count += 1
                        linked_item = moved_item
                        later_batches_set.update(chain_batches)
                    elif _is_regular_file_under_lib(raw_cur, lib_root):
                        status = "replaced"
                        replaced_count += 1
                    else:
                        status = "missing"
                        missing_count += 1

            if linked_item is not None:
                iid = str(linked_item["item_id"])
                if linked_item.get("category") == SCRAPABLE:
                    in_01_count += 1
                    if linked_item.get("manual_override") and linked_item.get("code_status") != "reliable":
                        in_01_no_code_manual_count += 1

                lk = (batch_name, iid)
                existing_link = batch_links_dedup.get(lk)
                if existing_link is None or _link_rank.get(status, 9) < _link_rank.get(existing_link["status"], 9):
                    batch_links_dedup[lk] = {
                        "batch_name": batch_name,
                        "item_id": iid,
                        "status": status,
                        "orig_path": raw_orig,
                        "current_path": str(linked_item["rel_path"]),
                    }
                    orig_rel = _extract_rel_under_root(raw_orig, lib_root) or _extract_category_tail(raw_orig)
                    item_batch_refs[iid] = [
                        ref for ref in item_batch_refs[iid] if ref["batch_name"] != batch_name
                    ]
                    item_batch_refs[iid].append({
                        "batch_name": batch_name,
                        "origin": origin,
                        "origin_label": origin_label,
                        "status": status,
                        "orig_path": raw_orig,
                        "original_rel": orig_rel,
                        "in_04": _is_path_in_inbox(raw_orig, lib_root),
                    })

        total_videos = len(primary_rows)
        db_status = str(db_batch.get("status") or "").strip().lower()
        has_batch_incomplete = (
            incomplete_count > 0
            or batch_name in incomplete_mj_batches
            or batch_name in incomplete_uj_batches
            or not pb["parse_ok"]
        )
        if has_batch_incomplete:
            batch_status = "needs_review"
        elif bool(db_batch.get("completed")) or (total_videos > 0 and reverted_count == total_videos):
            batch_status = "reverted"
        elif db_status in ("running", "undoing", "needs_review"):
            batch_status = db_status
        elif reverted_count > 0:
            batch_status = "partial_reverted"
        elif total_videos == 0:
            batch_status = "empty"
        else:
            batch_status = "ready"

        later_batches = sorted(later_batches_set)
        batch_summaries.append({
            "batch_name": batch_name,
            "origin": origin,
            "origin_label": origin_label,
            "status": batch_status,
            "created_at": pb["created_at"],
            "total_videos": total_videos,
            "verified_count": verified_count,
            "in_01_count": in_01_count,
            "in_01_no_code_manual_count": in_01_no_code_manual_count,
            "reverted_count": reverted_count,
            "moved_later_count": moved_later_count,
            "replaced_count": replaced_count,
            "missing_count": missing_count,
            "incomplete_count": incomplete_count,
            "has_later_changes": bool(moved_later_count > 0 or later_batches),
            "later_batches": later_batches,
            "csv_has_identity": bool(pb["csv_has_identity"]),
        })

    batch_summaries.sort(key=lambda b: (-float(b.get("created_at") or 0.0), str(b["batch_name"])))
    for iid, refs in item_batch_refs.items():
        refs.sort(key=lambda r: (0 if r["origin"] in ("inbox", "inbox_legacy") else 1, str(r["batch_name"])))
    return batch_summaries, list(batch_links_dedup.values()), dict(item_batch_refs)


def _prune_stale_library_draft(
    task_store: Any,
    stale_ids: Set[str],
    cur_items: List[Dict[str, Any]],
) -> int:
    """从库内草稿及其撤销历史中移除已消失或身份变更的旧条目。"""
    if (
        task_store is None
        or not hasattr(task_store, "get_library_draft")
        or not hasattr(task_store, "save_library_draft")
    ):
        return 0
    draft = task_store.get_library_draft()
    if not isinstance(draft, dict):
        return 0
    valid_ids = {str(it["item_id"]) for it in cur_items if it.get("item_id")}
    drop_ids = {str(x) for x in stale_ids if x}

    def _is_stale(iid: str) -> bool:
        return iid in drop_ids or iid not in valid_ids

    def _clean_snap(snap: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
        out = dict(snap)
        removed = 0
        sel_raw = [str(x) for x in (snap.get("selected_items") or []) if x]
        sel_clean = [x for x in sel_raw if not _is_stale(x)]
        removed += len(sel_raw) - len(sel_clean)
        excl_raw = [str(x) for x in (snap.get("excluded_items") or []) if x]
        excl_clean = [x for x in excl_raw if not _is_stale(x)]
        removed += len(excl_raw) - len(excl_clean)
        ov_raw = dict(snap.get("item_overrides") or {})
        ov_clean = {str(k): v for k, v in ov_raw.items() if not _is_stale(str(k))}
        removed += len(ov_raw) - len(ov_clean)
        sel_set = set(sel_clean)
        excl_set = set(excl_clean)
        groups_raw = [str(g) for g in (snap.get("selected_groups") or []) if g]
        groups_clean: List[str] = []
        for gk in dict.fromkeys(groups_raw):
            full_ids = resolve_library_group_item_ids(cur_items, gk) - excl_set
            if full_ids and full_ids.issubset(sel_set):
                groups_clean.append(gk)
        if len(groups_clean) != len(groups_raw):
            removed += max(0, len(groups_raw) - len(groups_clean))
        out["selected_items"] = sel_clean
        out["excluded_items"] = excl_clean
        out["item_overrides"] = ov_clean
        out["selected_groups"] = groups_clean
        return out, removed

    cleaned_draft, top_removed = _clean_snap(draft)
    hist_raw = list(draft.get("history") or [])
    cleaned_hist: List[Dict[str, Any]] = []
    hist_removed = 0
    for entry in hist_raw:
        if not isinstance(entry, dict):
            continue
        c_entry, r_cnt = _clean_snap(entry)
        hist_removed += r_cnt
        cleaned_hist.append(c_entry)
    if top_removed == 0 and hist_removed == 0:
        return 0
    cleaned_draft["history"] = cleaned_hist
    task_store.save_library_draft(cleaned_draft)
    return top_removed


def prune_stale_library_draft(
    task_store: Any,
    removed_ids: Set[str],
    remaining_items: List[Dict[str, Any]],
) -> None:
    """从 ``library_draft`` 及其历史快照中剔除已移除或不再存在的条目，并同步 ``selected_groups``。"""
    _prune_stale_library_draft(task_store, set(removed_ids or set()), remaining_items)


def _evaluate_code_and_clues(
    video: Path,
    category: str,
    parent_rel: str,
    rel_parts: Tuple[str, ...],
    nfo_data: Dict[str, Any],
    meta: Optional[Dict[str, Any]],
    accounts: List[str],
    platform_hint: str,
) -> Tuple[str, str, Dict[str, str], List[str]]:
    """计算 ``(detected_code, code_status, clues, conflict_reasons)``。"""
    stem = video.stem
    cm = identify_code(stem)
    extra_hint = str(meta.get("extra_hint") or "").strip() if meta else ""
    hint_cm = identify_code(extra_hint) if extra_hint else None
    nfo_num = str(nfo_data.get("num") or "").strip()
    nfo_cm = identify_code(nfo_num) if nfo_num else None
    meta_code = str(meta.get("detected_code") or "").strip() if meta else ""
    manual_override = bool(meta.get("manual_override")) if meta else False

    conflict_reasons: List[str] = []
    detected_code = ""
    code_status = "none"

    if cm.review and "多个番号" in cm.reason:
        code_status = "conflict"
        conflict_reasons.append(cm.reason)
    elif hint_cm is not None and hint_cm.review and "多个番号" in hint_cm.reason:
        code_status = "conflict"
        conflict_reasons.append("正文/简介含多个番号，待核对")
    elif cm.code:
        if hint_cm is not None and hint_cm.code and hint_cm.code != cm.code:
            detected_code = cm.code
            code_status = "conflict"
            conflict_reasons.append(f"文件名番号 {cm.code} 与正文番号 {hint_cm.code} 冲突")
        elif nfo_cm is not None and nfo_cm.code and nfo_cm.code != cm.code:
            detected_code = cm.code
            code_status = "conflict"
            conflict_reasons.append(f"文件名番号 {cm.code} 与 NFO 番号 {nfo_cm.code} 冲突")
        else:
            detected_code = cm.code
            code_status = "reliable"
    elif hint_cm is not None and hint_cm.code:
        detected_code = hint_cm.code
        code_status = "reliable"
    elif manual_override and meta_code and not _is_non_code_token(meta_code):
        detected_code = meta_code
        code_status = "manual"
    elif nfo_cm is not None and nfo_cm.code:
        # 仅 NFO 含编号而文件名未命中时保留线索，但不将自动刮削 NFO 直接视作已核实编号
        detected_code = nfo_cm.code
        code_status = "none"

    # 若强信号指向不同大类（不含“糖心”等平台候选词），拆出疑点
    stem_lower = unicodedata.normalize("NFKC", stem).casefold()
    sub_dirs_text = unicodedata.normalize("NFKC", " ".join(rel_parts[1:-1])).casefold()
    has_anim = bool(ANIMATION_HINT.search(stem_lower) or ANIMATION_HINT.search(sub_dirs_text))
    has_social = bool(SOCIAL_HINT.search(stem_lower) or SOCIAL_HINT.search(sub_dirs_text))
    if has_anim and has_social:
        conflict_reasons.append("同时出现动漫/3D 与社媒强线索，待核对")

    platform_candidate = _detect_platform_candidate(stem, rel_parts, meta, nfo_data)

    # 分层记录来源、目录、NFO、正文、历史决定与平台候选词
    fn_parts = [cm.reason]
    if accounts:
        fn_parts.append("含候选账号 " + " / ".join(f"@{a}" for a in accounts[:3]))
    if is_generic_filename(stem):
        fn_parts.append("通用/纯数字文件名")
    dir_parts = [parent_rel]
    if platform_hint:
        dir_parts.append(f"平台线索 {platform_hint}")

    nfo_parts: List[str] = []
    if nfo_data.get("error"):
        nfo_parts.append(str(nfo_data["error"]))
    else:
        if nfo_data.get("title"):
            nfo_parts.append(f"标题：{str(nfo_data['title'])[:60]}")
        if nfo_num:
            nfo_parts.append(f"编号：{nfo_num}")
        if nfo_data.get("actors"):
            nfo_parts.append("演员：" + "、".join(str(a) for a in nfo_data["actors"][:4]))
        if nfo_data.get("tags"):
            nfo_parts.append("标签：" + "、".join(str(t) for t in nfo_data["tags"][:4]))

    hist_parts: List[str] = []
    if meta:
        if manual_override:
            hist_parts.append("人工指定")
        if meta.get("reason"):
            hist_parts.append(str(meta["reason"]))
        if meta.get("source_tag"):
            hist_parts.append(f"渠道：{meta['source_tag']}")
        if meta.get("source_name"):
            hist_parts.append(f"来源：{meta['source_name']}")

    clues: Dict[str, str] = {
        "filename": "；".join(p for p in fn_parts if p),
        "dir": "；".join(p for p in dir_parts if p),
        "nfo": "；".join(p for p in nfo_parts if p),
        "caption": extra_hint[:160],
        "history": "；".join(p for p in hist_parts if p),
        "platform_candidate": platform_candidate,
    }
    return detected_code, code_status, clues, conflict_reasons


def _build_library_item_record(
    video: Path,
    lib_root: Path,
    *,
    category: str,
    parent_rel: str,
    is_loose: bool,
    stem_counts: Counter[str],
    exclusive_comps: List[str],
    shared_comps: List[str],
    nfo_path: Optional[Path],
    prev: Optional[Dict[str, Any]],
    archive_meta: Dict[str, Dict[str, Any]],
    force_full: bool,
    stats: Dict[str, Any],
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """构建单条库内媒体记录（无变化且规则版本一致时复用缓存，零视频内容哈希）。

    返回 ``(record, reused)``；文件消失无法 stat 时返回 ``(None, False)``。
    """
    rel_path = str(video.relative_to(lib_root)).replace("\\", "/")
    item_id = anonymous_item_id(rel_path)
    try:
        v_st = video.stat(follow_symlinks=False)
    except OSError:
        return None, False

    nfo_sig = ""
    if nfo_path is not None:
        try:
            nst = nfo_path.stat(follow_symlinks=False)
            nfo_sig = f"{nst.st_dev}:{nst.st_ino}:{nst.st_size}:{nst.st_mtime_ns}"
        except OSError:
            nfo_sig = ""

    raw_meta = archive_meta.get(_path_match_key(str(video)))
    meta = _has_meta_identity_match(raw_meta, v_st)
    meta_sig = _meta_signature(meta)
    cand_prev = None if force_full else prev

    if (
        cand_prev is not None
        and int(cand_prev.get("rules_version") or 0) == LIBRARY_RULES_VERSION
        and str(cand_prev.get("dev")) == str(v_st.st_dev)
        and str(cand_prev.get("ino")) == str(v_st.st_ino)
        and int(cand_prev.get("size") or 0) == int(v_st.st_size)
        and int(cand_prev.get("mtime_ns") or 0) == int(v_st.st_mtime_ns)
        and list(cand_prev.get("companions") or []) == exclusive_comps
        and list(cand_prev.get("shared_companions") or []) == shared_comps
        and str(cand_prev.get("nfo_sig") or "") == nfo_sig
        and str(cand_prev.get("_meta_sig") or "") == meta_sig
    ):
        record = dict(cand_prev)
        record["item_id"] = item_id
        record["category"] = category
        record["parent_rel"] = parent_rel
        record["is_loose"] = is_loose
        stats["reused_items"] = int(stats.get("reused_items") or 0) + 1
        if nfo_path is not None:
            stats["nfo_cache_hits"] = int(stats.get("nfo_cache_hits") or 0) + 1
        return record, True

    stats["changed_items"] = int(stats.get("changed_items") or 0) + 1
    # 仅当 nfo_sig 变化或无旧缓存时才重新读取 NFO XML
    nfo_data: Dict[str, Any] = {"title": "", "actors": [], "tags": [], "num": "", "error": ""}
    if nfo_path is not None:
        prev_nfo = cand_prev.get("nfo") if cand_prev is not None and isinstance(cand_prev.get("nfo"), dict) else None
        if prev_nfo is not None and str(cand_prev.get("nfo_sig") or "") == nfo_sig:
            nfo_data = dict(prev_nfo)
            stats["nfo_cache_hits"] = int(stats.get("nfo_cache_hits") or 0) + 1
        else:
            parsed_nfo, _ = read_nfo_clues(nfo_path)
            nfo_data.update(parsed_nfo)
            stats["nfo_parsed"] = int(stats.get("nfo_parsed") or 0) + 1

    rel_parts = tuple(video.relative_to(lib_root).parts)
    accounts, platform_hint, account_notes = extract_account_clues(video.stem, rel_parts, meta)
    if not platform_hint:
        platform_hint = _detect_platform_hint(rel_parts, meta)
    collection = "" if is_generic_filename(video.stem) else normalize_collection_name(video.stem)

    detected_code, code_status, clues, conflict_reasons = _evaluate_code_and_clues(
        video,
        category,
        parent_rel,
        rel_parts,
        nfo_data,
        meta,
        accounts,
        platform_hint,
    )
    if len(accounts) > 1:
        conflict_reasons.append("检测到多个候选 @账号")
    if stem_counts[video.stem.lower()] > 1:
        conflict_reasons.append("同目录存在同名不同格式视频")
    if shared_comps:
        conflict_reasons.append("存在归属不明/共用的旁车文件")
    if nfo_data.get("error"):
        conflict_reasons.append(str(nfo_data["error"]))
    if detected_code and code_status == "reliable" and is_generic_filename(video.stem):
        conflict_reasons.append("文件名疑似流水号，疑似误识别番号")

    original_path = str(meta.get("original_path") or "") if meta else ""
    source_tag = str(meta.get("source_tag") or "") if meta else ""
    channel_folder = str(meta.get("channel_folder") or "") if meta else ""
    source_name = str(meta.get("source_name") or "") if meta else ""
    extra_hint = str(meta.get("extra_hint") or "") if meta else ""
    manual_override = bool(meta.get("manual_override")) if meta else False

    record = {
        "item_id": item_id,
        "category": category,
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
        "actors": list(nfo_data.get("actors") or []),
        "nfo": nfo_data,
        "collection": collection,
        "is_loose": is_loose,
        "detected_code": detected_code,
        "code_status": code_status,
        "manual_override": manual_override,
        "original_path": original_path,
        "source_tag": source_tag,
        "channel_folder": channel_folder,
        "source_name": source_name,
        "extra_hint": extra_hint,
        "clues": clues,
        "conflict_reason": "；".join(dict.fromkeys(conflict_reasons)),
        "is_conflict": bool(conflict_reasons),
        "source_batches": [],
        "batch_names": [],
        "from_inbox": False,
        "is_suspicious_01": False,
        "review_decision": "",
        "review_note": "",
        "rules_version": LIBRARY_RULES_VERSION,
        "nfo_sig": nfo_sig,
        "_meta_sig": meta_sig,
    }
    return record, False


def scan_library(
    library_root: Path,
    data_dir: Path,
    task_store: Any,
    *,
    force_full: bool = False,
    cancel_check: Optional[Callable[[], bool]] = None,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """只读扫描 ``01_可刮削影视``、``02_素人_社媒``、``03_动漫_3D`` 并与历史批次关联。

    - 严格跳过 ``04_待整理_Inbox``、隐藏目录、``.peach-tidy-trash``、``@eaDir`` 与符号链接。
    - 无变化时复用先前索引与 NFO 解析缓存，零视频内容哈希读取。
    - 中途收到 ``cancel_check() == True`` 时立即返回，绝不覆盖旧快照或清理旧决定。
    """
    t0 = time.monotonic()
    lib_root = library_root.resolve()

    prev_version = 0
    prev_stats: Dict[str, Any] = {}
    prev_items: List[Dict[str, Any]] = []
    if task_store is not None and hasattr(task_store, "load_library_snapshot"):
        try:
            prev_version, _, prev_stats, prev_items = task_store.load_library_snapshot()
        except Exception:
            prev_version, prev_stats, prev_items = 0, {}, []

    prev_by_rel: Dict[str, Dict[str, Any]] = {str(it["rel_path"]): it for it in prev_items if it.get("rel_path")}
    prev_by_id: Dict[str, Dict[str, Any]] = {str(it["item_id"]): it for it in prev_items if it.get("item_id")}

    archive_meta = _load_archive_meta_map(task_store)
    review_decisions: Dict[str, Dict[str, Any]] = {}
    if task_store is not None and hasattr(task_store, "get_library_review_decisions"):
        try:
            review_decisions = dict(task_store.get_library_review_decisions() or {})
        except Exception:
            review_decisions = {}

    stats: Dict[str, Any] = {
        "scanned_dirs": 0,
        "total_videos": 0,
        "in_01": 0,
        "in_02": 0,
        "in_03": 0,
        "loose_videos": 0,
        "reused_items": 0,
        "changed_items": 0,
        "removed_items": 0,
        "stale_decisions_cleared": 0,
        "invalidated_draft_items": 0,
        "nfo_parsed": 0,
        "nfo_cache_hits": 0,
        "video_hash_bytes": 0,
        "conflict_items": 0,
        "shared_companion_items": 0,
        "suspicious_01": 0,
        "batch_count": 0,
        "elapsed_ms": 0,
        "rules_version": LIBRARY_RULES_VERSION,
    }

    def _is_cancelled() -> bool:
        return bool(cancel_check is not None and cancel_check())

    def _emit_progress(stage: str) -> None:
        if progress_cb is None:
            return
        try:
            progress_cb({
                "stage": stage,
                "directories": stats["scanned_dirs"],
                "files": stats["total_videos"],
                "reused": stats["reused_items"],
                "changed": stats["changed_items"],
            })
        except Exception:
            pass

    items: List[Dict[str, Any]] = []
    seen_rels: Set[str] = set()

    for category in LIBRARY_CATEGORIES:
        if _is_cancelled():
            return {"cancelled": True, "version": prev_version, "stats": prev_stats}
        cat_root = lib_root / category
        try:
            if not cat_root.is_dir() or cat_root.is_symlink():
                continue
            resolved_cat = cat_root.resolve(strict=True)
            if not resolved_cat.is_relative_to(lib_root):
                continue
        except OSError:
            continue

        for dirpath, dirnames, _filenames in os.walk(resolved_cat, followlinks=False):
            if _is_cancelled():
                return {"cancelled": True, "version": prev_version, "stats": prev_stats}
            dirnames[:] = sorted(
                d for d in dirnames
                if not d.startswith(".") and d.lower() not in _IGNORE_DIR_NAMES
            )
            parent = Path(dirpath)
            try:
                videos, stem_counts, comp_by_rel = _scan_dir_files(parent, lib_root)
            except (OSError, ValueError):
                dirnames[:] = []
                continue
            stats["scanned_dirs"] += 1
            if not videos:
                _emit_progress(f"扫描 {category}")
                continue

            parent_rel = str(parent.relative_to(lib_root)).replace("\\", "/")
            is_loose = parent_rel == category

            for video in videos:
                if _is_cancelled():
                    return {"cancelled": True, "version": prev_version, "stats": prev_stats}
                rel_path = str(video.relative_to(lib_root)).replace("\\", "/")
                seen_rels.add(rel_path)
                exclusive_comps, shared_comps, nfo_path = comp_by_rel[rel_path]
                record, _ = _build_library_item_record(
                    video,
                    lib_root,
                    category=category,
                    parent_rel=parent_rel,
                    is_loose=is_loose,
                    stem_counts=stem_counts,
                    exclusive_comps=exclusive_comps,
                    shared_comps=shared_comps,
                    nfo_path=nfo_path,
                    prev=prev_by_rel.get(rel_path),
                    archive_meta=archive_meta,
                    force_full=force_full,
                    stats=stats,
                )
                if record is None:
                    continue

                items.append(record)
                stats["total_videos"] += 1
                if category == SCRAPABLE:
                    stats["in_01"] += 1
                elif category == SOCIAL:
                    stats["in_02"] += 1
                elif category == ANIMATION:
                    stats["in_03"] += 1
                if is_loose:
                    stats["loose_videos"] += 1
                if shared_comps:
                    stats["shared_companion_items"] += 1
                if record.get("is_conflict"):
                    stats["conflict_items"] += 1

            _emit_progress(f"扫描 {category}")

    if _is_cancelled():
        return {"cancelled": True, "version": prev_version, "stats": prev_stats}

    _emit_progress("核对历史批次")
    batch_summaries, batch_links, item_batch_refs = reconcile_history_batches(
        lib_root,
        data_dir,
        task_store,
        items,
        archive_meta_map=archive_meta,
    )

    if _is_cancelled():
        return {"cancelled": True, "version": prev_version, "stats": prev_stats}

    cur_by_id: Dict[str, Dict[str, Any]] = {}
    for it in items:
        iid = str(it["item_id"])
        cur_by_id[iid] = it
        refs = item_batch_refs.get(iid, [])
        it["source_batches"] = refs
        it["batch_names"] = sorted({str(r["batch_name"]) for r in refs if r.get("batch_name")})
        from_inbox = any(
            r.get("origin") in ("inbox", "inbox_legacy") or bool(r.get("in_04"))
            for r in refs
        ) or bool(it.get("original_path") and _is_path_in_inbox(str(it["original_path"]), lib_root))
        it["from_inbox"] = from_inbox
        is_susp_01 = bool(
            it["category"] == SCRAPABLE
            and from_inbox
            and it.get("manual_override")
            and it.get("code_status") != "reliable"
        )
        it["is_suspicious_01"] = is_susp_01
        if is_susp_01:
            stats["suspicious_01"] += 1

        # 仅在身份完全匹配时挂载既有复查决定
        dec = review_decisions.get(iid)
        if dec and _identity_matches(
            it,
            _extract_identity_tuple(dec.get("dev"), dec.get("ino"), dec.get("size"), dec.get("mtime_ns")),
        ):
            it["review_decision"] = str(dec.get("decision") or "")
            it["review_note"] = str(dec.get("note") or "")
        else:
            it["review_decision"] = ""
            it["review_note"] = ""

    # 识别身份变化或已消失的旧条目，清理过期复查决定与草稿选区
    stale_decision_ids: Set[str] = set()
    for iid, dec in review_decisions.items():
        cur_it = cur_by_id.get(iid)
        if cur_it is None or not _identity_matches(
            cur_it,
            _extract_identity_tuple(dec.get("dev"), dec.get("ino"), dec.get("size"), dec.get("mtime_ns")),
        ):
            stale_decision_ids.add(iid)

    stale_draft_ids: Set[str] = set()
    for iid, prev_it in prev_by_id.items():
        cur_it = cur_by_id.get(iid)
        if cur_it is None or not _identity_matches(cur_it, _item_identity_tuple(prev_it)):
            stale_draft_ids.add(iid)

    if stale_decision_ids and task_store is not None and hasattr(task_store, "clear_stale_library_decisions"):
        stats["stale_decisions_cleared"] = int(
            task_store.clear_stale_library_decisions(sorted(stale_decision_ids)) or 0
        )

    stats["invalidated_draft_items"] = _prune_stale_library_draft(task_store, stale_draft_ids, items)
    stats["removed_items"] = max(0, len(set(prev_by_rel.keys()) - seen_rels))
    stats["batch_count"] = len(batch_summaries)
    stats["elapsed_ms"] = int((time.monotonic() - t0) * 1000)

    new_version = max(int(time.time() * 1000), int(prev_version or 0) + 1)
    if task_store is not None and hasattr(task_store, "save_library_snapshot"):
        task_store.save_library_snapshot(
            new_version,
            items,
            stats,
            batch_links=batch_links,
            batch_summaries=batch_summaries,
        )

    _emit_progress("完成")
    return {
        "cancelled": False,
        "version": new_version,
        "stats": stats,
        "batch_count": len(batch_summaries),
    }


def rescan_library_dirs(
    library_root: Path,
    data_dir: Path,
    task_store: Any,
    affected_dirs: Iterable[Path],
) -> Dict[str, Any]:
    """局部增量刷新受移动/回滚影响的 ``01``～``03`` 父目录，保持未变动条目原样不变。

    - 仅扫描 ``affected_dirs`` 中位于 ``01``～``03`` 内且非隐藏/忽略/符号链接的目录本身（不递归）。
    - 重新运行 ``reconcile_history_batches`` 并重挂有效 ``review_decisions``、重算完整 ``stats`` 与 ``version``。
    - 全程零视频内容哈希读取；目录已不存在时移除其下旧记录。
    """
    t0 = time.monotonic()
    lib_root = library_root.resolve()

    prev_version = 0
    prev_items: List[Dict[str, Any]] = []
    if task_store is not None and hasattr(task_store, "load_library_snapshot"):
        prev_version, _, _, prev_items = task_store.load_library_snapshot()

    prev_by_rel: Dict[str, Dict[str, Any]] = {
        str(it["rel_path"]): it for it in prev_items if it.get("rel_path")
    }
    affected_parent_rels: List[str] = []
    affected_set: Set[str] = set()
    for raw_dir in affected_dirs:
        if raw_dir is None:
            continue
        p = Path(raw_dir)
        rel = _extract_rel_under_root(str(p), lib_root)
        if not rel:
            try:
                rel = _extract_rel_under_root(str(p.resolve(strict=False)), lib_root)
            except OSError:
                continue
        if not rel:
            continue
        parts = tuple(seg for seg in rel.replace("\\", "/").split("/") if seg)
        if not parts or parts[0] not in LIBRARY_CATEGORIES:
            continue
        if any(seg in (".", "..") or seg.startswith(".") or seg.lower() in _IGNORE_DIR_NAMES for seg in parts):
            continue
        parent_rel = "/".join(parts)
        if parent_rel not in affected_set:
            affected_set.add(parent_rel)
            affected_parent_rels.append(parent_rel)

    archive_meta = _load_archive_meta_map(task_store)
    review_decisions: Dict[str, Dict[str, Any]] = {}
    if task_store is not None and hasattr(task_store, "get_library_review_decisions"):
        try:
            review_decisions = dict(task_store.get_library_review_decisions() or {})
        except Exception:
            review_decisions = {}

    stats: Dict[str, Any] = {
        "scanned_dirs": 0,
        "total_videos": 0,
        "in_01": 0,
        "in_02": 0,
        "in_03": 0,
        "loose_videos": 0,
        "reused_items": 0,
        "changed_items": 0,
        "removed_items": 0,
        "stale_decisions_cleared": 0,
        "invalidated_draft_items": 0,
        "nfo_parsed": 0,
        "nfo_cache_hits": 0,
        "video_hash_bytes": 0,
        "conflict_items": 0,
        "shared_companion_items": 0,
        "suspicious_01": 0,
        "batch_count": 0,
        "elapsed_ms": 0,
        "rules_version": LIBRARY_RULES_VERSION,
        "needs_rescan": False,
    }

    # 保留未受影响目录中的既有条目原样不变
    merged_items: List[Dict[str, Any]] = []
    for it in prev_items:
        p_rel = str(it.get("parent_rel") or "").replace("\\", "/").strip("/")
        if p_rel in affected_set:
            continue
        merged_items.append(dict(it))

    # 逐个轻量重扫受影响父目录（不递归）
    for parent_rel in sorted(affected_parent_rels):
        parts = tuple(parent_rel.split("/"))
        category = parts[0]
        is_loose = parent_rel == category
        cur = lib_root
        is_safe = True
        for seg in parts:
            cur = cur / seg
            if cur.is_symlink():
                is_safe = False
                break
        if not is_safe:
            continue
        try:
            if not cur.exists() or not cur.is_dir():
                continue
            resolved_dir = cur.resolve(strict=True)
            cat_root = (lib_root / category).resolve(strict=True)
            if not resolved_dir.is_relative_to(lib_root) or not resolved_dir.is_relative_to(cat_root):
                continue
            videos, stem_counts, comp_by_rel = _scan_dir_files(resolved_dir, lib_root)
        except (OSError, ValueError):
            continue
        stats["scanned_dirs"] += 1
        for video in videos:
            rel_path = str(video.relative_to(lib_root)).replace("\\", "/")
            exclusive_comps, shared_comps, nfo_path = comp_by_rel[rel_path]
            record, _ = _build_library_item_record(
                video,
                lib_root,
                category=category,
                parent_rel=parent_rel,
                is_loose=is_loose,
                stem_counts=stem_counts,
                exclusive_comps=exclusive_comps,
                shared_comps=shared_comps,
                nfo_path=nfo_path,
                prev=prev_by_rel.get(rel_path),
                archive_meta=archive_meta,
                force_full=False,
                stats=stats,
            )
            if record is not None:
                merged_items.append(record)

    batch_summaries, batch_links, item_batch_refs = reconcile_history_batches(
        lib_root,
        data_dir,
        task_store,
        merged_items,
        archive_meta_map=archive_meta,
    )

    for it in merged_items:
        iid = str(it["item_id"])
        cat = str(it.get("category") or "")
        stats["total_videos"] += 1
        if cat == SCRAPABLE:
            stats["in_01"] += 1
        elif cat == SOCIAL:
            stats["in_02"] += 1
        elif cat == ANIMATION:
            stats["in_03"] += 1
        if it.get("is_loose"):
            stats["loose_videos"] += 1
        if it.get("shared_companions"):
            stats["shared_companion_items"] += 1
        if it.get("is_conflict"):
            stats["conflict_items"] += 1

        refs = item_batch_refs.get(iid, [])
        it["source_batches"] = refs
        it["batch_names"] = sorted({str(r["batch_name"]) for r in refs if r.get("batch_name")})
        from_inbox = any(
            r.get("origin") in ("inbox", "inbox_legacy") or bool(r.get("in_04"))
            for r in refs
        ) or bool(it.get("original_path") and _is_path_in_inbox(str(it["original_path"]), lib_root))
        it["from_inbox"] = from_inbox
        is_susp_01 = bool(
            cat == SCRAPABLE
            and from_inbox
            and it.get("manual_override")
            and it.get("code_status") != "reliable"
        )
        it["is_suspicious_01"] = is_susp_01
        if is_susp_01:
            stats["suspicious_01"] += 1

        dec = review_decisions.get(iid)
        if dec and _identity_matches(
            it,
            _extract_identity_tuple(dec.get("dev"), dec.get("ino"), dec.get("size"), dec.get("mtime_ns")),
        ):
            it["review_decision"] = str(dec.get("decision") or "")
            it["review_note"] = str(dec.get("note") or "")
        else:
            it["review_decision"] = ""
            it["review_note"] = ""

    merged_items.sort(key=lambda r: str(r.get("rel_path") or ""))
    stats["batch_count"] = len(batch_summaries)
    stats["elapsed_ms"] = int((time.monotonic() - t0) * 1000)

    new_version = max(int(time.time() * 1000), int(prev_version or 0) + 1)
    if task_store is not None and hasattr(task_store, "save_library_snapshot"):
        task_store.save_library_snapshot(
            new_version,
            merged_items,
            stats,
            batch_links=batch_links,
            batch_summaries=batch_summaries,
        )

    return {
        "version": new_version,
        "stats": stats,
        "items": merged_items,
        "batch_count": len(batch_summaries),
    }


def _is_suspicious_01_item(item: Dict[str, Any]) -> bool:
    return bool(
        item.get("category") == SCRAPABLE
        and item.get("from_inbox")
        and item.get("manual_override")
        and item.get("code_status") != "reliable"
    )


def filter_library_items(
    items: List[Dict[str, Any]],
    *,
    category: str = "",
    dir_filter: str = "",
    batch_filter: str = "",
    review_status: str = "",
    code_status: str = "",
    manual: str = "",
    preset: str = "",
    selected_items: Optional[Set[str]] = None,
    excluded_items: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    """按大类、目录、历史批次、复查状态、番号状态、人工标记与预设过滤库内条目。"""
    norm_cat = "" if (not category or category == "all") else str(category).strip()
    norm_dir = "" if (not dir_filter or dir_filter == "all") else str(dir_filter).replace("\\", "/").strip("/")
    norm_batch = "" if (not batch_filter or batch_filter == "all") else str(batch_filter).strip()
    norm_review = str(review_status or "").strip().lower()
    norm_code = str(code_status or "").strip().lower()
    norm_manual = str(manual or "").strip().lower()
    norm_preset = str(preset or "").strip().lower()
    seld = selected_items or set()
    excl = excluded_items or set()

    out: List[Dict[str, Any]] = []
    for it in items:
        cat = str(it.get("category") or "")
        parent_rel = str(it.get("parent_rel") or "").replace("\\", "/").strip("/")
        if norm_cat and cat != norm_cat:
            continue

        if norm_dir:
            if norm_dir in LIBRARY_CATEGORIES:
                if cat != norm_dir:
                    continue
            elif norm_dir.endswith("/."):
                target_cat = norm_dir[:-2]
                if not (cat == target_cat and bool(it.get("is_loose"))):
                    continue
            else:
                if parent_rel != norm_dir and not parent_rel.startswith(f"{norm_dir}/"):
                    continue

        if norm_batch:
            bnames = list(it.get("batch_names") or [])
            if norm_batch == "__none__":
                if bnames:
                    continue
            elif norm_batch not in bnames:
                continue

        if norm_preset == "review_01" and not _is_suspicious_01_item(it):
            continue

        if norm_code and str(it.get("code_status") or "").lower() != norm_code:
            continue

        if norm_manual in ("true", "1", "yes"):
            if not it.get("manual_override"):
                continue
        elif norm_manual in ("false", "0", "no"):
            if it.get("manual_override"):
                continue

        iid = str(it.get("item_id") or "")
        decision = str(it.get("review_decision") or "")
        is_excl = iid in excl
        is_sel = iid in seld and not is_excl and decision not in ("keep", "defer")

        if norm_review == "pending" and decision != "":
            continue
        elif norm_review == "keep" and decision != "keep":
            continue
        elif norm_review == "defer" and decision != "defer":
            continue
        elif norm_review == "suspicious_01" and not _is_suspicious_01_item(it):
            continue
        elif norm_review == "conflict" and not it.get("is_conflict"):
            continue
        elif norm_review == "selected" and not is_sel:
            continue
        elif norm_review == "excluded" and not is_excl:
            continue

        out.append(it)
    return out


def group_key_for_library_item(item: Dict[str, Any], view: str) -> Tuple[str, str, str]:
    """按指定视图生成库内分组键 ``(group_key, label, reason)``。"""
    cat = str(item.get("category") or "")
    parent_rel = str(item.get("parent_rel") or cat)
    sub_dir = _category_sub_dir(cat, parent_rel)
    top_sub = "." if sub_dir == "." else sub_dir.split("/", 1)[0]
    scope_dir_label = f"{cat}/{LOOSE_ROOT_LABEL}" if top_sub == "." else f"{cat}/{top_sub}"
    stem = Path(str(item.get("filename") or "")).stem

    if view == "batch":
        refs = list(item.get("source_batches") or [])
        if not refs:
            return "batch::__none__", "无历史批次记录", "未关联到 undo_log 批次，仍可按当前目录主动整理"
        chosen = refs[0]
        bname = str(chosen.get("batch_name") or "")
        origin_label = str(chosen.get("origin_label") or _ORIGIN_LABELS.get(str(chosen.get("origin") or ""), "历史待核实"))
        return f"batch::{bname}", f"{origin_label} · {bname}", f"按关联批次 {bname}（{origin_label}）聚合"

    if view == "account":
        accounts = list(item.get("accounts") or [])
        if not accounts:
            return f"acc::none::{cat}::{top_sub}", f"未识别账号 · {scope_dir_label}", "未检测到稳定 @账号 或来源作者线索"
        if len(accounts) > 1:
            return f"acc::multi::{cat}::{top_sub}", f"多账号待确认 · {scope_dir_label}", "同一文件名含多个 @账号"
        acc = accounts[0]
        platform = str(item.get("platform_hint") or "").strip().lower()
        scope = platform if platform else f"dir:{cat}/{top_sub}"
        scope_label = platform if platform else f"{scope_dir_label}（未确认平台）"
        return (
            f"acc::{scope}::@{acc.lower()}",
            f"@{acc} · {scope_label}",
            f"平台范围 {platform} 下按账号聚合" if platform else "未知平台按当前目录隔离，防止跨平台同名误合并",
        )

    if view == "collection":
        col = str(item.get("collection") or "").strip()
        if not col:
            return f"col::generic::{parent_rel}", f"通用序号 · {parent_rel}", "纯数字或 IMG 通用序号不参与去序号合组"
        return f"col::{parent_rel}::{col}", f"{col} · {parent_rel}", "同目录内按全半角、空格及去末尾括号序号归一化"

    if view == "actor":
        actors = list(item.get("actors") or [])
        if len(actors) == 1:
            return (
                f"actor::{cat}::{top_sub}::{actors[0].lower()}",
                f"演员：{actors[0]} · {scope_dir_label}",
                "同名 NFO 含单个演员名（演员不等同于作者）",
            )
        if len(actors) > 1:
            return f"actor::multi::{cat}::{top_sub}", f"多演员 NFO · {scope_dir_label}", "同名 NFO 含多名演员，需结合样图核对"
        return f"actor::none::{cat}::{top_sub}", f"无演员线索 · {scope_dir_label}", "无可用 NFO 演员名"

    if view == "loose":
        if item.get("is_loose"):
            return f"loose::root::{cat}", f"{cat} · {LOOSE_ROOT_LABEL}", "直接位于大类根目录的散件视频"
        if is_generic_filename(stem):
            return f"loose::generic::{parent_rel}", f"通用/纯数字 · {parent_rel}", "文件名疑似纯数字或 IMG 通用序号"
        return f"loose::single::{parent_rel}", parent_rel, "按当前目录浏览"

    # 默认 view == "dir"
    if item.get("is_loose"):
        return f"dir::{cat}", f"{cat} · {LOOSE_ROOT_LABEL}", f"直接位于 {cat} 根目录"
    return f"dir::{parent_rel}", parent_rel, "按当前库内目录层级聚合"


def _view_for_library_group_key(group_key: str) -> str:
    prefix = str(group_key or "").split("::", 1)[0]
    if prefix == "batch":
        return "batch"
    if prefix == "acc":
        return "account"
    if prefix == "col":
        return "collection"
    if prefix == "actor":
        return "actor"
    if prefix == "loose":
        return "loose"
    return "dir"


def resolve_library_group_item_ids(
    items: List[Dict[str, Any]],
    group_key: str,
    *,
    category: str = "",
    dir_filter: str = "",
    batch_filter: str = "",
    review_status: str = "",
    code_status: str = "",
    manual: str = "",
    preset: str = "",
    selected_items: Optional[Set[str]] = None,
    excluded_items: Optional[Set[str]] = None,
) -> Set[str]:
    """解析指定筛选条件下某个 ``group_key`` 命中的全部 ``item_id`` 集合。"""
    target_view = _view_for_library_group_key(group_key)
    filtered = filter_library_items(
        items,
        category=category,
        dir_filter=dir_filter,
        batch_filter=batch_filter,
        review_status=review_status,
        code_status=code_status,
        manual=manual,
        preset=preset,
        selected_items=selected_items,
        excluded_items=excluded_items,
    )
    return {
        str(it["item_id"])
        for it in filtered
        if group_key_for_library_item(it, target_view)[0] == group_key
    }


def _sanitize_draft_for_payload(draft: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(draft or {})
    history = out.pop("history", None)
    out["can_undo"] = bool(isinstance(history, list) and len(history) > 0)
    return out


def build_library_groups_payload(
    items: List[Dict[str, Any]],
    draft: Dict[str, Any],
    batches: List[Dict[str, Any]],
    *,
    version: int,
    updated_at: float,
    stats: Dict[str, Any],
    view: str = "dir",
    category: str = "",
    dir_filter: str = "",
    batch_filter: str = "",
    review_status: str = "",
    code_status: str = "",
    manual: str = "",
    preset: str = "",
    sample_seed: int = 0,
    offset: int = 0,
    limit: int = 50,
) -> Dict[str, Any]:
    """纯粹基于本地 SQLite 快照组装库内整理页面所需的目录树、分组列表与统计。"""
    safe_view = view if view in LIBRARY_VALID_VIEWS else "dir"
    safe_review = review_status if review_status in LIBRARY_VALID_REVIEW_STATUSES else ""
    safe_offset = max(0, int(offset))
    safe_limit = max(1, min(int(limit), 200))

    draft_data = draft or {}
    all_ids = {str(it["item_id"]) for it in items if it.get("item_id")}
    selected_raw = {str(x) for x in (draft_data.get("selected_items") or []) if x}
    excluded_items = {str(x) for x in (draft_data.get("excluded_items") or []) if x}
    item_by_id = {str(it["item_id"]): it for it in items if it.get("item_id")}

    # 有效选中项排除已排除项和已处理（keep/defer）项
    effective_selected: Set[str] = {
        iid for iid in (selected_raw & all_ids)
        if iid not in excluded_items
        and str(item_by_id[iid].get("review_decision") or "") not in ("keep", "defer")
    }

    # 左侧目录树（按大类与顶层子目录聚合）
    dir_meta: Dict[str, Dict[str, Any]] = {}
    in_01 = in_02 = in_03 = 0
    suspicious_01 = manual_other_01 = conflict_cnt = 0
    deferred_cnt = kept_cnt = pending_cnt = 0

    for it in items:
        cat = str(it.get("category") or "")
        parent_rel = str(it.get("parent_rel") or cat)
        dkey = _dir_tree_key(cat, parent_rel)
        is_loose = bool(it.get("is_loose"))
        entry = dir_meta.get(dkey)
        if entry is None:
            sub = _category_sub_dir(cat, parent_rel)
            label = f"{cat} / {LOOSE_ROOT_LABEL}" if sub == "." else f"{cat} / {sub.split('/', 1)[0]}"
            entry = {
                "key": dkey,
                "label": label,
                "category": cat,
                "count": 0,
                "is_loose": sub == ".",
            }
            dir_meta[dkey] = entry
        entry["count"] += 1

        if cat == SCRAPABLE:
            in_01 += 1
            if _is_suspicious_01_item(it):
                suspicious_01 += 1
            elif it.get("manual_override"):
                manual_other_01 += 1
        elif cat == SOCIAL:
            in_02 += 1
        elif cat == ANIMATION:
            in_03 += 1

        if it.get("is_conflict"):
            conflict_cnt += 1
        dec = str(it.get("review_decision") or "")
        if dec == "defer":
            deferred_cnt += 1
        elif dec == "keep":
            kept_cnt += 1
        else:
            pending_cnt += 1

    dir_tree = sorted(
        dir_meta.values(),
        key=lambda d: (str(d["category"]), -int(d["count"]), str(d["label"])),
    )

    # unverified_01：历史待整理批次中未能核实的条目总数（缺失/替换/未完成）
    norm_batch_filter = "" if (not batch_filter or batch_filter == "all") else str(batch_filter).strip()
    if norm_batch_filter and norm_batch_filter != "__none__":
        unverified_01 = sum(
            int(b.get("replaced_count") or 0)
            + int(b.get("missing_count") or 0)
            + int(b.get("incomplete_count") or 0)
            for b in batches
            if str(b.get("batch_name") or "") == norm_batch_filter
        )
    else:
        unverified_01 = sum(
            int(b.get("replaced_count") or 0)
            + int(b.get("missing_count") or 0)
            + int(b.get("incomplete_count") or 0)
            for b in batches
            if str(b.get("origin") or "") in ("inbox", "inbox_legacy")
        )

    # 先统计每个 group_key 的全量数量，再按筛选条件建桶
    total_group_counts: Counter[str] = Counter()
    for it in items:
        g_key, _, _ = group_key_for_library_item(it, safe_view)
        total_group_counts[g_key] += 1

    filtered = filter_library_items(
        items,
        category=category,
        dir_filter=dir_filter,
        batch_filter=batch_filter,
        review_status=safe_review,
        code_status=code_status,
        manual=manual,
        preset=preset,
        selected_items=effective_selected,
        excluded_items=excluded_items,
    )
    filtered_ids = {str(it["item_id"]) for it in filtered}
    hidden_selected = len(effective_selected - filtered_ids)

    buckets: Dict[str, Dict[str, Any]] = {}
    for it in filtered:
        iid = str(it["item_id"])
        g_key, g_label, g_reason = group_key_for_library_item(it, safe_view)
        b = buckets.get(g_key)
        if b is None:
            b = {
                "group_key": g_key,
                "label": g_label,
                "reason": g_reason,
                "items": [],
                "category_counts": Counter(),
                "dirs": set(),
                "tags": Counter(),
                "platform_candidates": Counter(),
                "nicknames": set(),
                "companion_count": 0,
                "conflict_count": 0,
                "suspicious_01_count": 0,
                "deferred_count": 0,
                "kept_count": 0,
                "excluded_count": 0,
                "selected_count": 0,
            }
            buckets[g_key] = b
        b["items"].append(it)
        b["category_counts"][str(it.get("category") or "")] += 1
        b["dirs"].add(str(it.get("parent_rel") or ""))
        b["companion_count"] += len(it.get("companions") or [])
        if it.get("is_conflict"):
            b["conflict_count"] += 1
        if _is_suspicious_01_item(it):
            b["suspicious_01_count"] += 1
        dec = str(it.get("review_decision") or "")
        if dec == "defer":
            b["deferred_count"] += 1
        elif dec == "keep":
            b["kept_count"] += 1
        if iid in excluded_items:
            b["excluded_count"] += 1
        if iid in effective_selected:
            b["selected_count"] += 1
        for tg in (it.get("nfo") or {}).get("tags") or []:
            b["tags"][str(tg)] += 1
        cand = str((it.get("clues") or {}).get("platform_candidate") or "").strip()
        if cand:
            b["platform_candidates"][cand] += 1
        if safe_view == "account" and len(it.get("accounts") or []) == 1:
            nick = _extract_nickname_prefix(Path(str(it["filename"])).stem, it["accounts"][0])
            if nick:
                b["nicknames"].add(nick)

    all_groups: List[Dict[str, Any]] = []
    for g_key, b in buckets.items():
        g_items = b["items"]
        visible_count = len(g_items)
        selectable_count = sum(
            1
            for it in g_items
            if str(it["item_id"]) not in excluded_items
            and str(it.get("review_decision") or "") not in ("keep", "defer")
        )
        sel_count = b["selected_count"]
        notes: List[str] = []
        if len(b["nicknames"]) > 1:
            notes.append(f"同账号存在 {len(b['nicknames'])} 种昵称前缀（{' / '.join(sorted(b['nicknames'])[:3])}）")
        if b["suspicious_01_count"] > 0:
            notes.append(f"{b['suspicious_01_count']} 部为手动移入 01 且无可靠番号")
        if b["conflict_count"] > 0:
            notes.append(f"{b['conflict_count']} 部存在多番号、线索或旁车冲突")
        if b["platform_candidates"]:
            cand_text = " / ".join(p for p, _ in b["platform_candidates"].most_common(3))
            notes.append(f"发现平台候选词：{cand_text}（仅作提示，请抽样确认）")

        sample_ids = _select_samples(g_items, max_samples=3, seed_offset=sample_seed)
        rep_item = next((it for it in g_items if str(it["item_id"]) in sample_ids), g_items[0])
        clues_summary = _build_clue_summary(rep_item)

        all_groups.append({
            "group_key": g_key,
            "label": b["label"],
            "reason": b["reason"],
            "category_counts": dict(b["category_counts"]),
            "video_count": visible_count,
            "selectable_count": selectable_count,
            "total_video_count": int(total_group_counts.get(g_key, visible_count)),
            "companion_count": b["companion_count"],
            "conflict_count": b["conflict_count"],
            "suspicious_01_count": b["suspicious_01_count"],
            "deferred_count": b["deferred_count"],
            "kept_count": b["kept_count"],
            "excluded_count": b["excluded_count"],
            "selected_count": sel_count,
            "partial_selected": 0 < sel_count < selectable_count,
            "selected": selectable_count > 0 and sel_count == selectable_count,
            "dirs": sorted(b["dirs"])[:8],
            "top_tags": [t for t, _ in b["tags"].most_common(5)],
            "platform_candidates": [p for p, _ in b["platform_candidates"].most_common(5)],
            "clues_summary": clues_summary,
            "sample_ids": sample_ids,
            "notes": notes,
        })

    all_groups.sort(key=lambda g: (-int(g["video_count"]), str(g["label"])))
    paged_groups = all_groups[safe_offset : safe_offset + safe_limit]

    return {
        "version": int(version or 0),
        "updated_at": float(updated_at or 0.0),
        "view": safe_view,
        "category": category,
        "dir_filter": dir_filter,
        "batch_filter": batch_filter,
        "review_status": safe_review,
        "code_status": code_status,
        "manual": manual,
        "preset": preset,
        "stats": stats or {},
        "counts": {
            "total": len(items),
            "in_01": in_01,
            "in_02": in_02,
            "in_03": in_03,
            "suspicious_01": suspicious_01,
            "manual_other_01": manual_other_01,
            "unverified_01": unverified_01,
            "conflict": conflict_cnt,
            "selected": len(effective_selected),
            "hidden_selected": hidden_selected,
            "excluded": len(excluded_items & all_ids),
            "deferred": deferred_cnt,
            "kept": kept_cnt,
            "pending": pending_cnt,
        },
        "dir_tree": dir_tree,
        "batches": list(batches),
        "total_groups": len(all_groups),
        "offset": safe_offset,
        "limit": safe_limit,
        "groups": paged_groups,
        "draft": _sanitize_draft_for_payload(draft_data),
        "read_only": True,
        "execution_enabled": False,
    }


def resolve_library_item_file(library_root: Path, item: Dict[str, Any]) -> Path:
    """严格校验已登记库内条目位于 01～03 内、非符号链接且文件身份完全一致。"""
    lib_root = library_root.resolve()
    rel_text = str(item.get("rel_path") or "").replace("\\", "/")
    if not rel_text or "\x00" in rel_text or rel_text.startswith("/"):
        raise ValueError("条目相对路径非法")
    if len(rel_text) >= 2 and rel_text[1] == ":" and rel_text[0].isalpha():
        raise ValueError("拒绝访问绝对路径")
    parts = tuple(p for p in rel_text.split("/") if p != "")
    if len(parts) < 2:
        raise ValueError("条目路径缺少大类或文件名")
    if any(p in (".", "..") or p.startswith(".") or p.lower() in _IGNORE_DIR_NAMES for p in parts):
        raise ValueError("条目路径含非法或隐藏组件")
    category = parts[0]
    if category not in LIBRARY_CATEGORIES:
        raise ValueError(f"条目大类超出库内整理范围：{category}")

    cur = lib_root
    for seg in parts:
        cur = cur / seg
        if cur.is_symlink():
            raise ValueError("拒绝访问符号链接")

    cat_root = (lib_root / category).resolve(strict=True)
    resolved = cur.resolve(strict=True)
    if not resolved.is_relative_to(lib_root) or not resolved.is_relative_to(cat_root):
        raise ValueError("条目超出库内整理目录范围")

    st = resolved.stat(follow_symlinks=False)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("目标不是普通文件")

    exp_ident = _item_identity_tuple(item)
    if exp_ident is None:
        raise ValueError("条目缺少可核对的文件身份")
    actual_ident = (str(st.st_dev), str(st.st_ino), int(st.st_size), int(st.st_mtime_ns))
    if actual_ident != exp_ident:
        raise ValueError("文件身份已变化，请重新扫描库内清单")
    return resolved


def extract_library_thumbnail(
    file_path: Path,
    cache_dir: Path,
    *,
    dev: str,
    ino: str,
    size: int,
    mtime_ns: int,
    slot: int = 0,
) -> Optional[Tuple[bytes, str]]:
    """复用缩略图抽取逻辑（调用方传入独立的 ``library_thumbs`` 缓存目录）。"""
    return extract_inbox_thumbnail(
        file_path,
        cache_dir,
        dev=dev,
        ino=ino,
        size=size,
        mtime_ns=mtime_ns,
        slot=slot,
    )


def _resolve_library_rel_file(library_root: Path, rel_path: str) -> Path:
    """校验库内配套相对路径位于 01～03 内、非符号链接且为普通文件。"""
    lib_root = library_root.resolve()
    rel_text = str(rel_path or "").replace("\\", "/")
    if not rel_text or "\x00" in rel_text or rel_text.startswith("/"):
        raise ValueError("配套相对路径非法")
    if len(rel_text) >= 2 and rel_text[1] == ":" and rel_text[0].isalpha():
        raise ValueError("拒绝访问绝对路径")
    parts = tuple(p for p in rel_text.split("/") if p != "")
    if len(parts) < 2:
        raise ValueError("配套路径缺少大类或文件名")
    if any(p in (".", "..") or p.startswith(".") or p.lower() in _IGNORE_DIR_NAMES for p in parts):
        raise ValueError("配套路径含非法或隐藏组件")
    category = parts[0]
    if category not in LIBRARY_CATEGORIES:
        raise ValueError(f"配套大类超出库内整理范围：{category}")
    cur = lib_root
    for seg in parts:
        cur = cur / seg
        if cur.is_symlink():
            raise ValueError("拒绝访问符号链接")
    cat_root = (lib_root / category).resolve(strict=True)
    resolved = cur.resolve(strict=True)
    if not resolved.is_relative_to(lib_root) or not resolved.is_relative_to(cat_root):
        raise ValueError("配套文件超出库内整理目录范围")
    st = resolved.stat(follow_symlinks=False)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("配套目标不是普通文件")
    return resolved


def _resolve_library_selected_item_ids(items: List[Dict[str, Any]], draft: Dict[str, Any]) -> Set[str]:
    """解析库内草稿选中的主视频 ID 集合；优先使用冻结的 ``selected_items``，否则展开 ``selected_groups``。"""
    if "selected_items" in draft and isinstance(draft.get("selected_items"), (list, set, tuple)):
        return {str(x) for x in draft["selected_items"] if x}
    selected_groups = [str(x) for x in (draft.get("selected_groups") or []) if x]
    if not selected_groups:
        return set()
    out: Set[str] = set()
    for gk in selected_groups:
        out |= resolve_library_group_item_ids(items, gk)
    return out


_CATEGORY_SHORT_LABELS: Dict[str, str] = {
    SCRAPABLE: "刮削",
    SOCIAL: "社媒",
    ANIMATION: "动漫",
}


def build_library_move_plans(
    library_root: Path,
    items: List[Dict[str, Any]],
    draft: Dict[str, Any],
    *,
    view: str = "dir",
    conflict_policy: str = "skip",
    allow_conflicts: bool = False,
    exclude_copy: bool = False,
    frozen_item_ids: Optional[List[str]] = None,
    locked_dst_rels: Optional[Dict[str, str]] = None,
    context_held_counts: Optional[Dict[str, int]] = None,
) -> Tuple[List[MovePlan], Dict[str, Any], List[Dict[str, Any]]]:
    """根据库内草稿（或已锁定的预览成员）生成安全的 ``MovePlan`` 列表与预览汇总。

    - 支持 ``01/02/03`` 之间直接移动及同类子目录重排，禁止移回 ``04_待整理_Inbox``。
    - 严格保护 ``review_decision in ("keep", "defer")`` 的条目，绝不加入移动计划。
    - 若未传入 ``context_held_counts``，则统计涉及选区、逐片覆盖、已选分组或同父目录中的
      ``keep`` / ``defer`` 数量，否则直接采用调用方传入的计数。
    - 缺少可靠番号归入 ``01_可刮削影视`` 时默认拦截（即使 ``allow_conflicts=True`` 也不可绕过），
      仅逐片覆盖且填 ``manual_code`` 或勾选 ``confirm_no_code`` 时放行。
    """
    lib_root = library_root.resolve()
    safe_view = view if view in LIBRARY_VALID_VIEWS else "dir"
    safe_policy = conflict_policy if conflict_policy in VALID_CONFLICT_POLICIES else "skip"

    selected_item_ids = (
        {str(x) for x in frozen_item_ids if x}
        if frozen_item_ids is not None
        else _resolve_library_selected_item_ids(items, draft)
    )
    selected_groups = [str(g) for g in (draft.get("selected_groups") or []) if g]
    excluded_items = {str(x) for x in (draft.get("excluded_items") or []) if x}
    item_overrides = dict(draft.get("item_overrides") or {})
    base_choice = dict(draft.get("target_choice") or {})

    # 计算选区上下文内受保护的 keep / defer 统计
    if context_held_counts is not None:
        kept_count = int(context_held_counts.get("kept_count") or 0)
        deferred_count = int(context_held_counts.get("deferred_count") or 0)
    else:
        context_ids: Set[str] = set(selected_item_ids) | {str(k) for k in item_overrides.keys()}
        for gk in selected_groups:
            context_ids |= resolve_library_group_item_ids(items, gk)
        for hist_snap in (draft.get("history") or []):
            if isinstance(hist_snap, dict):
                context_ids |= {str(x) for x in (hist_snap.get("selected_items") or []) if x}
        selected_parents: Set[str] = set()
        selected_view_groups: Set[str] = set()
        selected_top_dirs: Set[str] = set()
        selected_batch_names: Set[str] = set()
        selected_categories: Set[str] = set()
        for it in items:
            iid = str(it.get("item_id") or "")
            if iid not in selected_item_ids:
                continue
            cat = str(it.get("category") or "")
            p_rel = str(it.get("parent_rel") or "")
            if cat:
                selected_categories.add(cat)
            if p_rel:
                selected_parents.add(p_rel)
                if cat and _category_sub_dir(cat, p_rel) != ".":
                    selected_top_dirs.add(_dir_tree_key(cat, p_rel))
            gk_cur, _, _ = group_key_for_library_item(it, safe_view)
            if gk_cur:
                selected_view_groups.add(gk_cur)
            for bn in (it.get("batch_names") or []):
                if bn:
                    selected_batch_names.add(str(bn))
        kept_count = 0
        deferred_count = 0
        for it in items:
            iid = str(it.get("item_id") or "")
            cat = str(it.get("category") or "")
            p_rel = str(it.get("parent_rel") or "")
            top_dir = _dir_tree_key(cat, p_rel) if (cat and p_rel and _category_sub_dir(cat, p_rel) != ".") else ""
            gk_cur, _, _ = group_key_for_library_item(it, safe_view)
            it_batches = {str(bn) for bn in (it.get("batch_names") or []) if bn}
            in_ctx = (
                iid in context_ids
                or p_rel in selected_parents
                or gk_cur in selected_view_groups
                or (bool(top_dir) and top_dir in selected_top_dirs)
                or bool(selected_batch_names and (it_batches & selected_batch_names))
            )
            if not in_ctx:
                continue
            dec = str(it.get("review_decision") or "")
            if dec == "keep":
                kept_count += 1
            elif dec == "defer":
                deferred_count += 1
        if kept_count == 0 and deferred_count == 0 and selected_categories:
            for it in items:
                if str(it.get("category") or "") not in selected_categories:
                    continue
                dec = str(it.get("review_decision") or "")
                if dec == "keep":
                    kept_count += 1
                elif dec == "defer":
                    deferred_count += 1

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
    noop_videos = 0
    fast_videos = 0
    copy_videos = 0
    copy_files = 0
    copy_bytes = 0
    category_counts: Counter[str] = Counter()
    source_batches_set: Set[str] = set()
    target_groups_map: Dict[str, Dict[str, Any]] = {}
    dir_comp_cache: Dict[Path, Tuple[Optional[Dict[str, Tuple[List[str], List[str], Optional[Path]]]], str]] = {}

    for it in items:
        iid = str(it.get("item_id") or "")
        if not iid or iid in seen_ids:
            continue
        # 严格保护 keep / defer：即使出现在 frozen_item_ids 中也绝不移动
        if str(it.get("review_decision") or "") in ("keep", "defer"):
            continue
        if frozen_item_ids is not None:
            if iid not in selected_item_ids:
                continue
        else:
            if iid in excluded_items or iid not in selected_item_ids:
                continue
        seen_ids.add(iid)

        has_override = iid in item_overrides
        choice = dict(item_overrides[iid]) if has_override else dict(base_choice)
        src_category = str(it.get("category") or "")
        src_rel = str(it.get("rel_path") or "").replace("\\", "/").strip("/")
        is_conflict = bool(it.get("is_conflict"))
        conflict_reason = str(it.get("conflict_reason") or "")
        comps_rel = list(it.get("companions") or [])
        shared_comps_rel = list(it.get("shared_companions") or [])
        effective_conflict = is_conflict or bool(shared_comps_rel)
        if effective_conflict:
            conflict_total += 1

        # 剥离源大类前缀后复用 suggest_target_rel_path，防止嵌套目录重复带入源大类名
        suggest_item = dict(it)
        suggest_item["parent_rel"] = _category_sub_dir(src_category, str(it.get("parent_rel") or ""))
        suggest_choice = dict(choice)
        manual_code_clean = ""
        if has_override and str(choice.get("category") or "") == SCRAPABLE:
            manual_code_clean = _sanitize_segment(str(choice.get("manual_code") or "").strip())
            if manual_code_clean:
                suggest_choice["manual_code"] = manual_code_clean
            else:
                suggest_choice.pop("manual_code", None)
        else:
            suggest_choice.pop("manual_code", None)

        choice_cat = str(choice.get("category") or "").strip()
        if locked_dst_rels and iid in locked_dst_rels:
            dst_rel = str(locked_dst_rels[iid]).replace("\\", "/").strip("/")
            reason = "已锁定预览目标路径"
        elif choice_cat == INBOX:
            dst_rel = f"{INBOX}/{src_rel}"
            reason = "库内整理不将影片移回 04 待整理"
        elif choice_cat and choice_cat not in LIBRARY_CATEGORIES:
            dst_rel = src_rel
            reason = f"非法目标大类：{choice_cat}"
        elif not choice_cat:
            dst_rel = src_rel
            reason = "请先选择目标大类"
        else:
            dst_rel, reason = suggest_target_rel_path(suggest_item, suggest_choice)

        dst_head = dst_rel.split("/", 1)[0] if dst_rel else ""
        derived_target_cat = (
            dst_head
            if dst_head in LIBRARY_CATEGORIES
            else (choice_cat if choice_cat in LIBRARY_CATEGORIES else "")
        )
        base_row: Dict[str, Any] = {
            "item_id": iid,
            "src_rel": src_rel,
            "dst_rel": dst_rel,
            "src_category": src_category,
            "category": derived_target_cat,
            "reason": reason,
            "companions": comps_rel,
            "shared_companions": shared_comps_rel,
            "is_conflict": effective_conflict,
            "conflict_reason": conflict_reason,
            "move_mode": "fast",
            "status": "SKIPPED",
            "size_bytes": int(it.get("size") or 0),
            "total_bytes": int(it.get("size") or 0),
            "renamed": False,
            "override_applied": has_override,
            "source_batches": sorted({str(b) for b in (it.get("batch_names") or []) if b}),
        }

        if src_category not in LIBRARY_CATEGORIES:
            base_row["status"] = "REVIEW"
            base_row["is_conflict"] = True
            base_row["reason"] = f"源大类超出库内整理范围：{src_category}"
            skipped_videos += 1
            preview_rows.append(base_row)
            continue

        # 拒绝移向 04 待整理目录
        if (not (locked_dst_rels and iid in locked_dst_rels) and choice_cat == INBOX) or dst_rel == INBOX or dst_rel.startswith(f"{INBOX}/"):
            base_row["status"] = "SKIPPED"
            base_row["reason"] = "库内整理不将影片移回 04 待整理"
            skipped_videos += 1
            preview_rows.append(base_row)
            continue

        if not (locked_dst_rels and iid in locked_dst_rels) and not choice_cat:
            base_row["status"] = "SKIPPED"
            base_row["reason"] = "请先选择目标大类"
            skipped_videos += 1
            preview_rows.append(base_row)
            continue

        if not (locked_dst_rels and iid in locked_dst_rels) and choice_cat not in LIBRARY_CATEGORIES:
            base_row["status"] = "REVIEW"
            base_row["is_conflict"] = True
            base_row["reason"] = f"非法目标大类：{choice_cat}"
            skipped_videos += 1
            preview_rows.append(base_row)
            continue

        # 源 == 目标路径：标 NOOP，不计入 planned 或 skipped
        if _path_match_key(src_rel) == _path_match_key(dst_rel):
            base_row["status"] = "NOOP"
            base_row["dst_rel"] = src_rel
            base_row["category"] = src_category
            base_row["reason"] = "已在目标路径，无需移动"
            noop_videos += 1
            preview_rows.append(base_row)
            continue

        # 无可靠番号归入 01 可刮削影视默认拦截，不允许 allow_conflicts 绕过，仅逐片覆盖放行
        targets_scrapable = dst_rel == SCRAPABLE or dst_rel.startswith(f"{SCRAPABLE}/")
        has_reliable_code = str(it.get("code_status") or "").lower() == "reliable"
        manual_01_confirmed = (
            has_override
            and choice_cat == SCRAPABLE
            and (bool(choice.get("confirm_no_code")) or bool(manual_code_clean))
        )
        if targets_scrapable and not has_reliable_code and not manual_01_confirmed:
            msg = "缺少可靠番号，归入 01 可刮削影视前需逐片填编号或人工确认（默认留在原处）"
            base_row["status"] = "REVIEW"
            base_row["is_conflict"] = True
            base_row["conflict_reason"] = msg if not conflict_reason else f"{conflict_reason}；{msg}"
            base_row["reason"] = base_row["conflict_reason"]
            if not effective_conflict:
                conflict_total += 1
            missing_code_01_total += 1
            skipped_videos += 1
            preview_rows.append(base_row)
            continue

        if effective_conflict and not allow_conflicts:
            base_row["status"] = "REVIEW"
            base_row["is_conflict"] = True
            base_row["reason"] = f"存在冲突或共用旁车，已默认原位保留：{conflict_reason or '待人工核对'}"
            skipped_videos += 1
            preview_rows.append(base_row)
            continue

        try:
            video_path = resolve_library_item_file(lib_root, it)
            v_st = video_path.stat(follow_symlinks=False)
        except (OSError, ValueError) as exc:
            base_row["status"] = "REVIEW"
            base_row["reason"] = f"源文件不可用或已变化：{exc}"
            skipped_videos += 1
            preview_rows.append(base_row)
            continue

        # 实时复核父目录旁车归属，防止晚到字幕遗留或新转共用旁车被误抢占
        parent_dir = video_path.parent
        cached_dir = dir_comp_cache.get(parent_dir)
        if cached_dir is None:
            try:
                _, _, live_map = _scan_dir_files(parent_dir, lib_root)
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
        live_entry = live_map.get(src_rel)
        if live_entry is None:
            base_row["status"] = "REVIEW"
            base_row["reason"] = "文件在复核时已不在原目录，请刷新库内清单后重试"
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

        # 仅锁定专属配套；共用旁车绝不随主视频移动（即使 allow_conflicts=True）
        comp_paths: List[Path] = []
        comp_stats: List[os.stat_result] = []
        comp_err = ""
        for cp_rel in comps_rel:
            try:
                cp_path = _resolve_library_rel_file(lib_root, cp_rel)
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

        raw_dst = lib_root / dst_rel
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
        if target_cat not in LIBRARY_CATEGORIES or target_cat not in VIDEO_CATEGORIES:
            base_row["status"] = "REVIEW"
            base_row["reason"] = f"非法目标大类：{target_cat}"
            skipped_videos += 1
            preview_rows.append(base_row)
            continue

        move_mode = _estimate_move_mode(int(v_st.st_dev), raw_dst.parent, lib_root)
        if exclude_copy and move_mode == "copy":
            base_row["status"] = "SKIPPED"
            base_row["move_mode"] = "copy"
            base_row["reason"] = "已按设置排除跨卷复制项"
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
                base_row["move_mode"] = move_mode
                base_row["reason"] = "目标位置已存在同名文件（已按默认策略整组跳过）"
                skipped_videos += 1
                preview_rows.append(base_row)
                continue
        else:
            namer.reserved.update(group_dsts)
            final_video_dst = cand_video_dst
            final_comp_dsts = cand_comp_dsts

        final_dst_rel = str(final_video_dst.relative_to(lib_root)).replace("\\", "/")
        group_total_bytes = int(v_st.st_size) + sum(int(s.st_size) for s in comp_stats)
        if move_mode == "copy":
            copy_videos += 1
            copy_files += 1 + len(comp_paths)
            copy_bytes += group_total_bytes
        else:
            fast_videos += 1
        planned_videos += 1
        companion_total += len(comp_paths)
        category_counts[target_cat] += 1
        item_batches = sorted({str(b) for b in (it.get("batch_names") or []) if b})
        source_batches_set.update(item_batches)

        src_hint_clean = {
            "source_tag": str(it.get("source_tag") or ""),
            "channel_folder": str(it.get("channel_folder") or ""),
            "source_name": str(it.get("source_name") or ""),
            "extra_hint": str(it.get("extra_hint") or ""),
        }
        detected_code = manual_code_clean or str(it.get("detected_code") or "")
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
            source_origin="library",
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
                source_origin="library",
                source_hint=src_hint_clean,
            ))

        comp_sig = "|".join(
            f"{str(cp.relative_to(lib_root)).replace(os.sep, '/')}:{s.st_dev}:{s.st_ino}:{s.st_size}:{s.st_mtime_ns}"
            for cp, s in zip(comp_paths, comp_stats)
        )
        digest.update(
            f"{iid}\0{v_st.st_dev}\0{v_st.st_ino}\0{v_st.st_size}\0{v_st.st_mtime_ns}\0"
            f"{comp_sig}\0{final_dst_rel}\0{safe_policy}\0".encode("utf-8")
        )
        base_row.update({
            "dst_rel": final_dst_rel,
            "category": target_cat,
            "reason": plan_reason,
            "move_mode": move_mode,
            "status": "PLANNED",
            "total_bytes": group_total_bytes,
            "renamed": renamed,
        })
        preview_rows.append(base_row)

        target_dir = final_dst_rel.rsplit("/", 1)[0] if "/" in final_dst_rel else target_cat
        tg = target_groups_map.get(target_dir)
        if tg is None:
            tg = {
                "category": target_cat,
                "target_dir": target_dir,
                "count": 0,
                "companion_count": 0,
                "copy_videos": 0,
                "copy_bytes": 0,
                "samples": [],
            }
            target_groups_map[target_dir] = tg
        tg["count"] += 1
        tg["companion_count"] += len(comp_paths)
        if move_mode == "copy":
            tg["copy_videos"] += 1
            tg["copy_bytes"] += group_total_bytes
        if len(tg["samples"]) < 3:
            tg["samples"].append({
                "item_id": iid,
                "src_rel": src_rel,
                "dst_rel": final_dst_rel,
                "renamed": renamed,
                "move_mode": move_mode,
            })

        locked_entries.append({
            "item_id": iid,
            "rel_path": src_rel,
            "category": target_cat,
            "src_category": src_category,
            "dst_rel": final_dst_rel,
            "dev": str(v_st.st_dev),
            "ino": str(v_st.st_ino),
            "size": int(v_st.st_size),
            "mtime_ns": int(v_st.st_mtime_ns),
            "shared_companions": list(shared_comps_rel),
            "companions": [
                {
                    "rel_path": str(cp.relative_to(lib_root)).replace("\\", "/"),
                    "dst_rel": str(cp_dst.relative_to(lib_root)).replace("\\", "/"),
                    "dev": str(s.st_dev),
                    "ino": str(s.st_ino),
                    "size": int(s.st_size),
                    "mtime_ns": int(s.st_mtime_ns),
                }
                for cp, s, cp_dst in zip(comp_paths, comp_stats, final_comp_dsts)
            ],
            "reason": plan_reason,
            "detected_code": detected_code,
            "source_hint": src_hint_clean,
            "source_batches": item_batches,
        })

    # 排序优先级：REVIEW/conflict → renamed → copy → skipped → noop → planned
    def _preview_sort_key(row: Dict[str, Any]) -> Tuple[int, str]:
        st = str(row.get("status") or "")
        if st == "REVIEW" or row.get("is_conflict"):
            rank = 0
        elif row.get("renamed"):
            rank = 1
        elif row.get("move_mode") == "copy" and st == "PLANNED":
            rank = 2
        elif st == "SKIPPED":
            rank = 3
        elif st == "NOOP":
            rank = 4
        else:
            rank = 5
        return (rank, str(row.get("src_rel") or ""))

    preview_rows.sort(key=_preview_sort_key)

    target_groups = sorted(
        target_groups_map.values(),
        key=lambda g: (-int(g["count"]), str(g["target_dir"])),
    )
    source_batches = sorted(source_batches_set)
    requires_scope_confirm = len(source_batches) > 1 or planned_videos > 100
    scope_reasons: List[str] = []
    if len(source_batches) > 1:
        scope_reasons.append(f"本次涉及 {len(source_batches)} 个历史批次，请额外核对移动范围")
    if planned_videos > 100:
        scope_reasons.append(f"本次移动超过 100 部（{planned_videos} 部），请额外核对移动范围")
    scope_confirm_reason = "；".join(scope_reasons)

    digest.update(
        f"policy={safe_policy};allow_conflicts={int(bool(allow_conflicts))};"
        f"exclude_copy={int(bool(exclude_copy))};n={len(locked_entries)}".encode("utf-8")
    )
    plan_digest = f"library-plan-{digest.hexdigest()}"
    preview_id = f"library-{uuid4().hex}"

    cat_summary_parts = [
        f"{_CATEGORY_SHORT_LABELS.get(cat, cat)} {category_counts[cat]}"
        for cat in LIBRARY_CATEGORIES
        if category_counts.get(cat, 0) > 0
    ]
    cat_summary = f"（{'、'.join(cat_summary_parts)}）" if cat_summary_parts else ""
    if planned_videos > 0:
        notice = (
            f"移动 {planned_videos} 部{cat_summary}，配套 {companion_total} 个；"
            + (f"已在目标位置 {noop_videos} 部；" if noop_videos > 0 else "")
            + (f"缺少可靠番号拦截 {missing_code_01_total} 部；" if missing_code_01_total > 0 else "")
            + (f"预计跨卷复制 {copy_files} 个文件。" if copy_files > 0 else "预计全部同卷快速移动。")
            + (f"{scope_confirm_reason}。" if scope_confirm_reason else "")
            + "确认后执行移动，可在「回滚记录」中整批恢复。"
        )
    elif missing_code_01_total > 0:
        notice = f"当前没有可直接移动的视频（{missing_code_01_total} 部因缺少可靠番号归入 01 已默认拦截）。"
    elif noop_videos > 0:
        notice = f"所选 {noop_videos} 部视频均已在目标路径，无需移动。"
    else:
        notice = "当前没有可直接移动的视频（请检查冲突项、目标大类、重名策略或筛选范围）。"

    review_video_count = sum(1 for r in preview_rows if r.get("status") == "REVIEW")

    summary: Dict[str, Any] = {
        "preview_id": preview_id,
        "plan_digest": plan_digest,
        "view": safe_view,
        "conflict_policy": safe_policy,
        "allow_conflicts": bool(allow_conflicts),
        "exclude_copy": bool(exclude_copy),
        "video_count": len(preview_rows),
        "total_items": len(preview_rows),
        "page_size": 100,
        "planned_video_count": planned_videos,
        "skipped_video_count": skipped_videos,
        "noop_video_count": noop_videos,
        "conflict_count": conflict_total,
        "review_video_count": review_video_count,
        "missing_code_01_count": missing_code_01_total,
        "companion_count": companion_total,
        "excluded_count": len(excluded_items),
        "kept_count": kept_count,
        "deferred_count": deferred_count,
        "fast_videos": fast_videos,
        "copy_videos": copy_videos,
        "copy_files": copy_files,
        "copy_bytes": copy_bytes,
        "category_counts": {k: int(v) for k, v in category_counts.items()},
        "target_groups": target_groups,
        "source_batches": source_batches,
        "requires_scope_confirm": requires_scope_confirm,
        "scope_confirm_reason": scope_confirm_reason,
        "read_only": False,
        "execution_enabled": planned_videos > 0,
        "notice": notice,
        "items": preview_rows[:300],
        "truncated": len(preview_rows) > 300,
        "_all_preview_rows": preview_rows,
    }
    return plans, summary, locked_entries


__all__ = [
    "LIBRARY_CATEGORIES",
    "LIBRARY_RULES_VERSION",
    "LIBRARY_VALID_REVIEW_STATUSES",
    "LIBRARY_VALID_VIEWS",
    "UNKNOWN_PLATFORM_DIR",
    "build_library_groups_payload",
    "build_library_move_plans",
    "extract_library_thumbnail",
    "filter_library_items",
    "group_key_for_library_item",
    "prune_stale_library_draft",
    "reconcile_history_batches",
    "rescan_library_dirs",
    "resolve_library_group_item_ids",
    "resolve_library_item_file",
    "scan_library",
]
