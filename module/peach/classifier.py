#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Peach 媒体库分类与整理计划生成引擎（纯标准库）。"""

from __future__ import annotations

import csv
import os
import re
import stat
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

from .scrape_codes import identify_code
from .transfer import (
    DuplicateIndex,
    MovePlan,
    ScanCancelled,
    ScanProgress,
    TargetNames,
    append_undo_row_dedup,
    execute_plans,
    file_sha256,
    move_exclusive,
    probe_move_capability,
    reconcile_interrupted_moves,
    remap_legacy_path,
    review_archived_codes,
    run_undo,
)

VIDEO_EXTS: Set[str] = {
    ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm",
    ".m4v", ".ts", ".m2ts", ".mpg", ".mpeg", ".rmvb", ".3gp",
}

IMAGE_EXTS: Set[str] = {
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif", ".heic", ".tiff",
}

COMPANION_EXTS: Set[str] = {
    ".nfo", ".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx", ".sup",
}

IMAGE_SET_THRESHOLD = 3
MEDIA_EXTS = VIDEO_EXTS | IMAGE_EXTS | COMPANION_EXTS

SCRAPABLE = "01_可刮削影视"
SOCIAL = "02_素人_社媒"
ANIMATION = "03_动漫_3D"
INBOX = "04_待整理_Inbox"
IMAGE_LIBRARY = "99_图片_图集"
VIDEO_CATEGORIES = (SCRAPABLE, SOCIAL, ANIMATION, INBOX)

AD_CLEAN_PATTERNS = [
    re.compile(r"(?i)^(?:https?://)?(?:www\.)?[a-z0-9-]+\.(?:com|net|org|xyz|tv|cc|me|io|top|vip|club|info|site|app|la|pw|cn|jp)[@_\-\s]+"),
    re.compile(r"(?i)[\[\(【（][^\]\)】）]*\.(?:com|net|org|xyz|tv|cc|me|io|top|vip|club|info|site|la|pw)[^\]\)】）]*[\]\)】）]"),
    re.compile(r"[\[\(【（][^\]\)】）]*(?:最新地址|永久域名|扫码|公众号|防走丢|免费看|资源群|合集整理|点击收藏)[^\]\)】）]*[\]\)】）]"),
    re.compile(r"^[\s\-_@\.]+"),
]

INVALID_WIN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

# 英文缩写按完整词匹配，避免账号、编码和普通单词中的片段触发分类。
ANIMATION_HINT = re.compile(
    r"(?<![a-z0-9])(?:3d(?:cg|动画)?|mmd|sfm|vam|virt-a-mate|iwara|cg|blender|"
    r"anime|hentai|koikatsu|hs2|honeyselect2?)(?![a-z0-9])"
    r"|动漫|动画|二次元|里番|建模|三维渲染|恋活"
)
SOCIAL_HINT = re.compile(
    r"(?<![a-z0-9])(?:onlyfans|fansly|instagram|tiktok|douyin|vlog|cosplay|pornhub)(?![a-z0-9])"
    r"|社媒|自拍|私拍|素人|网红|网黄|主播|博主|福利姬|直播|抖音|快手|小红书|微博"
)
PLATFORM_HINT = re.compile(
    r"(?<![a-z0-9])(?:tg|telegram|twitter|youtube|youtu\.be)(?![a-z0-9])|推特|电报|油管"
)
_YOUTUBE_TOKENS = frozenset({"youtube", "youtu.be", "油管"})


@dataclass(frozen=True)
class VideoType:
    category: str
    reason: str
    code: str = ""
    review: bool = False


def clean_filename_stem(stem: str) -> str:
    cleaned = stem.strip()
    for pat in AD_CLEAN_PATTERNS:
        cleaned = pat.sub("", cleaned).strip()
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    cleaned = INVALID_WIN_CHARS.sub("_", cleaned).strip(" ._-")
    return cleaned if cleaned else stem


def index_companions(videos: List[Path], files: List[Path]) -> Dict[str, List[Path]]:
    """优先匹配完整片名，再去掉字幕语言或封面后缀。"""
    stems = {video.stem.lower() for video in videos}
    companions: Dict[str, List[Path]] = defaultdict(list)
    for file in files:
        stem = file.stem.lower()
        ext = file.suffix.lower()
        if ext in COMPANION_EXTS:
            while stem not in stems and "." in stem:
                stem = stem.rsplit(".", 1)[0]
        elif ext in IMAGE_EXTS:
            if stem not in stems:
                stem = re.sub(r"(?:-poster|-fanart|-thumb|\.poster)$", "", stem)
        elif file.name.lower().endswith(".nfo.bak"):
            stem = stem.removesuffix(".nfo")
        else:
            continue
        if stem in stems:
            companions[stem].append(file)
    return companions


def _platform_label(token: str) -> str:
    return "youtube" if token in _YOUTUBE_TOKENS else token


def _sanitize_segment(value: str) -> str:
    """过滤路径分隔符与 '..' 等越界片段，保证单级目录名安全。"""
    if not value:
        return ""
    parts: List[str] = []
    for chunk in re.split(r"[/\\]+", value):
        cleaned = INVALID_WIN_CHARS.sub("_", chunk).strip(" .")
        if not cleaned or cleaned in {".", ".."}:
            continue
        cleaned = cleaned.replace("..", "_")
        if cleaned:
            parts.append(cleaned)
    return "_".join(parts)


def video_type(
    stem: str,
    directories: Tuple[str, ...],
    *,
    archived_category: str = "",
    extra_hint: str = "",
) -> VideoType:
    """按统一优先级判定视频分类：冲突复核 > 有效番号 > 动漫/3D/MMD > 社媒内容 > 平台来源兜底 > 待整理。"""
    stem = clean_filename_stem(stem)
    match = identify_code(stem)
    if match.review and "多个番号" in match.reason:
        return VideoType(INBOX, match.reason, review=True)

    hint_raw = (extra_hint or "").strip()
    hint_code = identify_code(hint_raw) if hint_raw else None
    if hint_code is not None and hint_code.review and "多个番号" in hint_code.reason:
        return VideoType(INBOX, "正文/简介含多个番号，待核对", review=True)

    if match.code:
        if hint_code is not None and hint_code.code and hint_code.code != match.code:
            return VideoType(
                INBOX,
                f"文件名番号 {match.code} 与正文番号 {hint_code.code} 冲突，待核对",
                review=True,
            )
        return VideoType(SCRAPABLE, match.reason, match.code)

    name = unicodedata.normalize("NFKC", stem).casefold()
    folders = [unicodedata.normalize("NFKC", d).casefold() for d in reversed(directories)]
    hint_text = unicodedata.normalize("NFKC", hint_raw).casefold() if hint_raw else ""

    # TG、X、YouTube 等平台也会分发动画/社媒，作品内容特征（文件名、目录、正文）均优先于发布平台。
    for pattern, category in ((ANIMATION_HINT, ANIMATION), (SOCIAL_HINT, SOCIAL)):
        for index, part in enumerate([name, *folders]):
            hit = pattern.search(part)
            if hit:
                location = "文件名" if index == 0 else "目录"
                reason = f"{match.reason} · {location}含「{hit[0]}」"
                return VideoType(category, reason, review=match.review)
        if hint_text:
            hit = pattern.search(hint_text)
            if hit:
                return VideoType(
                    category,
                    f"{match.reason} · 正文/简介含「{hit[0]}」",
                    review=match.review,
                )

    # 正文/简介包含单个明确番号（且主文件名不含多个冲突番号）时归为可刮削
    if hint_code is not None and hint_code.code:
        return VideoType(SCRAPABLE, f"正文/简介含番号 {hint_code.code}", hint_code.code)

    # 平台来源仅作为兜底依据，且不推翻原有动漫归档分类。
    if archived_category != ANIMATION:
        for part in folders:
            if part in {"x", "x-v"}:
                return VideoType(SOCIAL, f"{match.reason} · 来源目录 X", review=match.review)
        platform = PLATFORM_HINT.search(" ".join([name, *folders]))
        if platform:
            label = _platform_label(platform[0])
            return VideoType(SOCIAL, f"{match.reason} · 来源平台 {label}", review=match.review)
        if hint_text:
            platform = PLATFORM_HINT.search(hint_text)
            if platform:
                label = _platform_label(platform[0])
                return VideoType(
                    SOCIAL,
                    f"{match.reason} · 正文/简介含平台 {label}",
                    review=match.review,
                )

    return VideoType(INBOX, f"{match.reason} · 缺少明确的类型线索", review=True)


def video_folder(
    target: Path,
    category: str,
    source_name: str,
    relative: Path,
    *,
    source_tag: str = "",
    by_author: bool = True,
) -> Path:
    if ".." in relative.parts:
        raise ValueError("相对路径包含非法越界组件")
    root = target / category
    if category == SCRAPABLE:
        return root

    clean_tag = _sanitize_segment(source_tag)
    clean_source = _sanitize_segment(source_name)

    if clean_tag:
        if category == SOCIAL:
            if not by_author:
                return root / clean_tag / relative
            return (root / clean_tag / clean_source / relative) if clean_source else (root / clean_tag / relative)
        if category in (ANIMATION, INBOX):
            if not by_author:
                return (root / relative) if relative.parts else root
            return (root / clean_source / relative) if clean_source else (root / relative)
        return (root / clean_source / relative) if clean_source else (root / relative)

    # source_tag 为空时保持原 peach-tidy 行为
    if category == ANIMATION and relative.parts:
        return root / relative
    if clean_source:
        return root / clean_source / relative
    return root / relative


def classify_video(
    video: Path,
    source: Path,
    target: Path,
    *,
    source_tag: str = "",
    extra_hint: str = "",
    by_author: bool = True,
) -> Tuple[str, Path, str, str, bool]:
    relative = video.parent.relative_to(source)
    result = video_type(video.stem, (source.name, *relative.parts), extra_hint=extra_hint)
    folder = video_folder(
        target,
        result.category,
        source.name,
        relative,
        source_tag=source_tag,
        by_author=by_author,
    )
    return result.category, folder, result.code, result.reason, result.review


def build_plans(
    sources: List[Path],
    target_root: Path,
    clean_names: bool = True,
    skip_exact_dups: bool = True,
    root_files_only: bool = False,
    progress: ScanProgress | None = None,
    file_index: Any = None,
    force_recheck: bool = False,
) -> List[MovePlan]:
    progress = progress or ScanProgress()
    plans: List[MovePlan] = []
    targets = TargetNames()
    video_dups = (
        DuplicateIndex(progress, file_index=file_index, kind="video", force_recheck=force_recheck)
        if skip_exact_dups
        else None
    )
    image_dups = (
        DuplicateIndex(progress, file_index=file_index, kind="image", force_recheck=force_recheck)
        if skip_exact_dups
        else None
    )

    target_resolved = target_root.resolve()

    for src_root in sources:
        progress.check_cancelled()
        if not src_root.exists():
            continue
        src_root_resolved = src_root.resolve()

        for dirpath_str, dirnames, filenames in os.walk(src_root_resolved):
            progress.check_cancelled()
            dirpath = Path(dirpath_str)
            if target_resolved == dirpath or target_resolved in dirpath.parents:
                dirnames[:] = []
                continue
            dirnames[:] = [] if root_files_only else [
                d for d in sorted(dirnames)
                if not d.startswith(".") and d.lower() not in {"$recycle.bin", "system volume information", "@eadir", "peach-tidy", "peachvault"}
            ]

            progress.directories += 1
            progress.stage = "读取文件属性"
            metadata: Dict[Path, Tuple[int, int]] = {}
            videos: List[Path] = []
            images: List[Path] = []
            sidecar_files: List[Path] = []
            for name in sorted(filenames):
                if name.startswith("."):
                    continue
                file = dirpath / name
                ext = file.suffix.lower()
                if ext not in MEDIA_EXTS and not name.lower().endswith(".nfo.bak"):
                    continue
                attrs = file.stat(follow_symlinks=False)
                if not stat.S_ISREG(attrs.st_mode):
                    continue
                metadata[file] = (attrs.st_size, attrs.st_mtime_ns)
                if ext in VIDEO_EXTS:
                    videos.append(file)
                else:
                    sidecar_files.append(file)
                    if ext in IMAGE_EXTS:
                        images.append(file)
            progress.stage = "分类与查重"
            start = len(plans)
            companions = index_companions(videos, sidecar_files) if videos else {}
            claimed_files: Set[Path] = set()

            for vid in videos:
                progress.check_cancelled()
                progress.files += 1
                sidecars = companions.pop(vid.stem.lower(), [])
                claimed_files.update(sidecars)

                dup_of = video_dups.find(vid, metadata[vid][0]) if video_dups else None
                if dup_of is not None:
                    plans.append(MovePlan(
                        src=vid,
                        dst=vid,
                        category="重复跳过",
                        reason=f"与 {dup_of.name} 内容完全一致",
                        status="DUPLICATE_SKIPPED",
                    ))
                    continue

                orig_stem = vid.stem
                new_stem = clean_filename_stem(orig_stem) if clean_names else orig_stem
                category, dst_dir, code, reason, review = classify_video(vid, src_root_resolved, target_root)
                comp_suffixes = [comp.name[len(vid.stem):] for comp in sidecars]
                dst_vid, comp_dsts = targets.reserve_group(
                    dst_dir / f"{new_stem}{vid.suffix.lower()}",
                    comp_suffixes,
                )
                plans.append(MovePlan(
                    src=vid,
                    dst=dst_vid,
                    category=category,
                    reason=reason,
                    detected_code=code,
                    review=review,
                    video_group=str(vid),
                ))

                for comp, comp_dst in zip(sidecars, comp_dsts):
                    progress.files += 1
                    plans.append(MovePlan(
                        src=comp,
                        dst=comp_dst,
                        category=category,
                        reason=f"配套文件 ({vid.name})",
                        detected_code=code or "",
                        video_group=str(vid),
                    ))

            remaining_images = [img for img in images if img not in claimed_files]
            is_image_set = len(remaining_images) >= IMAGE_SET_THRESHOLD and dirpath != src_root_resolved
            rel_parent = dirpath.relative_to(src_root_resolved)
            if is_image_set:
                dst_dir = target_root / IMAGE_LIBRARY / "套图" / src_root_resolved.name / rel_parent
                reason = f"套图 ({len(remaining_images)}张)"
            else:
                dst_dir = target_root / IMAGE_LIBRARY / "散图" / src_root_resolved.name
                reason = "散图剥离出 Peach"

            for img in remaining_images:
                progress.check_cancelled()
                progress.files += 1
                dup_of = image_dups.find(img, metadata[img][0]) if image_dups else None
                if dup_of is not None:
                    plans.append(MovePlan(
                        src=img,
                        dst=img,
                        category="重复跳过",
                        reason=f"与 {dup_of.name} 内容完全一致",
                        status="DUPLICATE_SKIPPED",
                    ))
                    continue

                dst_img = targets.reserve(dst_dir / img.name)
                plans.append(MovePlan(
                    src=img,
                    dst=dst_img,
                    category=IMAGE_LIBRARY,
                    reason=reason,
                ))
            for plan in plans[start:]:
                plan.size, plan.mtime_ns = metadata[plan.src]

    return plans


def summarize_plans(plans: List[MovePlan]) -> Dict[str, int]:
    counter = Counter(f"{p.category} ({p.status})" for p in plans)
    return dict(sorted(counter.items()))


def write_csv_report(report_path: Path, plans: List[MovePlan]) -> None:
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with report_path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["status", "category", "detected_code", "reason", "src", "dst"])
        for p in plans:
            writer.writerow([p.status, p.category, p.detected_code, p.reason, str(p.src), str(p.dst)])


__all__ = [
    "ANIMATION",
    "ANIMATION_HINT",
    "COMPANION_EXTS",
    "DuplicateIndex",
    "IMAGE_EXTS",
    "IMAGE_LIBRARY",
    "IMAGE_SET_THRESHOLD",
    "INBOX",
    "MEDIA_EXTS",
    "MovePlan",
    "PLATFORM_HINT",
    "SCRAPABLE",
    "SOCIAL",
    "SOCIAL_HINT",
    "ScanCancelled",
    "ScanProgress",
    "TargetNames",
    "VIDEO_CATEGORIES",
    "VIDEO_EXTS",
    "VideoType",
    "append_undo_row_dedup",
    "build_plans",
    "classify_video",
    "clean_filename_stem",
    "execute_plans",
    "file_sha256",
    "index_companions",
    "move_exclusive",
    "probe_move_capability",
    "reconcile_interrupted_moves",
    "remap_legacy_path",
    "review_archived_codes",
    "run_undo",
    "summarize_plans",
    "video_folder",
    "video_type",
    "write_csv_report",
]
