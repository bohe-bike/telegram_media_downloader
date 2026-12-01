"""Post-download media organizer.

The organizer builds a reviewable plan that moves downloaded audio/video files
into a synchronized library::

    <sync_root>/mp3/<author>/<file>
    <sync_root>/mp4/<author>/<file>
    <sync_root>/未整理/<file>          # author cannot be confirmed

Nothing is moved until the plan is executed. Execution always keeps a backup,
never overwrites an existing target and verifies the result before reporting
success.
"""
import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
import unicodedata
from typing import Dict, List, Optional, Tuple

from module import history_store, notifier

try:
    from mutagen import File as MutagenFile
except Exception:  # pragma: no cover - mutagen is an optional runtime dependency
    MutagenFile = None

logger = logging.getLogger(__name__)

AUDIO_EXTENSIONS = {"mp3", "m4a", "flac", "aac", "mp4a", "wav", "ogg", "opus"}
VIDEO_EXTENSIONS = {"mp4", "mkv", "mov", "webm", "m4v"}
# AAC/WAV/OGG/OPUS are moved safely; easy tag writing is limited to well-tested formats.
TAG_WRITABLE_EXTENSIONS = {"mp3", "m4a", "flac", "mp4a"}
DEFAULT_SOURCE_MARKERS = ["TG@Jingluoasmr", "ASMR圖書館", "ASMR图书馆"]
MAX_LEARN_FILES_PER_AUTHOR = 20
MAX_SCAN_FILES = 5000

_INVALID_AUTHORS = {
    "",
    "unknown",
    "va",
    "various",
    "various artists",
    "n/a",
    "none",
    "null",
}
_NOISE_TAGS = {
    "asmr",
    "mp3",
    "mp4",
    "m4a",
    "flac",
    "aac",
    "wav",
    "ogg",
    "opus",
    "4k",
    "2k",
    "1080p",
    "720p",
    "480p",
    "2160p",
    "hd",
    "fhd",
    "uhd",
    "h264",
    "h265",
    "hevc",
    "hi-res",
    "hires",
    "vip",
    "svip",
    "full",
    "new",
    "无损",
    "高清",
    "超清",
    "蓝光",
    "原画",
    "中字",
    "中文字幕",
    "双语",
    "双语字幕",
    "字幕",
    "生肉",
    "熟肉",
    "汉化",
    "合集",
    "精选",
    "福利",
    "音频",
    "视频",
    "录音",
    "直播",
    "录播",
    "回放",
    "完整版",
    "纯享",
    "纯享版",
    "无水印",
    "未整理",
    "原创",
    "转载",
}
_NUMBER_RE = re.compile(r"^\d+$")
_DATE_RE = re.compile(
    r"^(?:\d{4}[-_.年/]?\d{1,2}(?:[-_.月/]?\d{1,2})?日?|"
    r"(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])|"
    r"\d{2}[-_.](?:0[1-9]|1[0-2])[-_.](?:0[1-9]|[12]\d|3[01]))$"
)
_QUALITY_RE = re.compile(r"^(?:\d{3,4}[pk]|\d{2,3}fps|\d{2,4}kbps?)$", re.I)
_URL_RE = re.compile(r"^(https?://|www\.)", re.I)
_EPISODE_RE = re.compile(r"^(ep|e|p|part|vol|第)\s*\d+", re.I)
_RECORD_RE = re.compile(r"^(record|video|video[_-]?\d+)$", re.I)
_AUTHOR_SPLIT_RE = re.compile(r"\s*(?:/|&|,|，|、|;|；|\bfeat\.?\b|\bft\.?\b)\s*", re.I)
_LEADING_DATE_RE = re.compile(
    r"^(?:(?:19|20)\d{2}[-_.年/]?(?:0?[1-9]|1[0-2])(?:[-_.月/]?(?:0?[1-9]|[12]\d|3[01])日?)?|"
    r"\d{2}[-_.](?:0[1-9]|1[0-2])[-_.](?:0[1-9]|[12]\d|3[01]))"
    r"(?:[\s\-–—_·.|]+|$)"
)
_LEADING_INDEX_RE = re.compile(r"^(?:#?\d{1,4})(?:[.\-_、\s]+)(?=\S)")
_LEADING_BRACKET_RE = re.compile(r"^[\[【(（]\s*([^\]】)）]{1,60})\s*[\]】)）]\s*")
_ANY_BRACKET_RE = re.compile(r"[\[【]\s*([^\]】]{1,60})\s*[\]】]")
_CAPTION_AUTHOR_RE = re.compile(
    r"(?:^|[\s\n])(?:cv|作者|主播|声优|歌手|演唱|演播|画师|up主|artist|author)\s*[:：=]\s*([^\n#【\[\]|｜/]{1,50})",
    re.I,
)
_CAPTION_HASHTAG_RE = re.compile(r"#([^\s#\[\]【】()（）/]{2,40})")
VALID_CONFLICT_POLICIES = {"skip", "rename", "dedupe"}
VALID_VERIFY_MODES = {"sha256", "size"}
MAX_CAPTION_LENGTH = 500
MAX_STORED_META_ENTRIES = 5000


class OrganizeConfig:
    """Configuration for the post-download organizer."""

    def __init__(self):
        self.enable = False
        self.sync_root = ""
        self.audio_dir = "mp3"
        self.video_dir = "mp4"
        self.pending_dir = "未整理"
        self.backup_dir = ".organize_backup"
        self.plan_file = os.path.join("log", "organize_plan.json")
        self.rules_file = ""
        self.meta_file = ""
        self.download_root = ""
        self.source_markers = list(DEFAULT_SOURCE_MARKERS)
        self.author_aliases: Dict[str, str] = {}
        self.channel_authors: Dict[str, str] = {}
        self.write_audio_tags = True
        self.fallback_move_on_tag_error = False
        self.conflict_policy = "skip"
        self.remote_mount_mode = False
        self.verify_target_mode = "sha256"
        self.mount_sentinel = ""
        self.auto_learn_aliases = True
        self.scan_library_roots = True
        self.scan_download_root = True


def assign_organize_config(config: OrganizeConfig, raw: dict) -> OrganizeConfig:
    """Apply a raw ``organize`` config section to ``config``."""
    if not isinstance(raw, dict):
        return config

    config.enable = bool(raw.get("enable", config.enable))
    if raw.get("sync_root") is not None:
        config.sync_root = str(raw["sync_root"])
    if raw.get("audio_dir"):
        config.audio_dir = str(raw["audio_dir"])
    if raw.get("video_dir"):
        config.video_dir = str(raw["video_dir"])
    if raw.get("pending_dir"):
        config.pending_dir = str(raw["pending_dir"])
    if raw.get("backup_dir"):
        config.backup_dir = str(raw["backup_dir"])
    if raw.get("plan_file"):
        config.plan_file = str(raw["plan_file"])
    if raw.get("rules_file"):
        config.rules_file = str(raw["rules_file"])
    if raw.get("meta_file"):
        config.meta_file = str(raw["meta_file"])
    if raw.get("download_root") is not None:
        config.download_root = str(raw["download_root"])
    if isinstance(raw.get("source_markers"), list):
        config.source_markers = [str(item) for item in raw["source_markers"] if item]
    if isinstance(raw.get("author_aliases"), dict):
        config.author_aliases = {
            str(alias): str(canonical)
            for alias, canonical in raw["author_aliases"].items()
            if alias and canonical
        }
    if isinstance(raw.get("channel_authors"), dict):
        config.channel_authors = {
            str(channel): str(canonical)
            for channel, canonical in raw["channel_authors"].items()
            if channel and canonical
        }
    config.write_audio_tags = bool(raw.get("write_audio_tags", config.write_audio_tags))
    config.fallback_move_on_tag_error = bool(
        raw.get("fallback_move_on_tag_error", config.fallback_move_on_tag_error)
    )
    policy = str(raw.get("conflict_policy", config.conflict_policy)).strip().lower()
    if policy in VALID_CONFLICT_POLICIES:
        config.conflict_policy = policy
    config.remote_mount_mode = bool(
        raw.get("remote_mount_mode", config.remote_mount_mode)
    )
    verify_mode = str(raw.get("verify_target_mode", config.verify_target_mode)).strip().lower()
    if verify_mode in VALID_VERIFY_MODES:
        config.verify_target_mode = verify_mode
    if raw.get("mount_sentinel") is not None:
        config.mount_sentinel = str(raw["mount_sentinel"]).strip()
    config.auto_learn_aliases = bool(
        raw.get("auto_learn_aliases", config.auto_learn_aliases)
    )
    config.scan_library_roots = bool(
        raw.get("scan_library_roots", config.scan_library_roots)
    )
    config.scan_download_root = bool(
        raw.get("scan_download_root", config.scan_download_root)
    )
    return config


class _AuthorIndex:
    """Canonical author names, learned alias mappings, and channel defaults."""

    def __init__(self):
        self.canonical: Dict[str, str] = {}
        self.aliases: Dict[str, str] = {}
        self.channel_authors: Dict[str, str] = {}


_config = OrganizeConfig()
_plan_lock = threading.RLock()
_exec_lock = threading.RLock()
_pending_sources: Dict[str, dict] = {}
_plan_entries: List[dict] = []
_plan_generated_at = 0.0
_plan_dirty = True


def _empty_exec_state() -> dict:
    return {
        "running": False,
        "total": 0,
        "completed": 0,
        "done": 0,
        "failed": 0,
        "skipped": 0,
        "current_file": "",
        "started_at": 0.0,
        "finished_at": 0.0,
        "ok": True,
        "message": "",
    }


_exec_state: dict = _empty_exec_state()


def configure(config: OrganizeConfig) -> None:
    """Bind the organizer to the application's organize config."""
    global _config, _plan_dirty
    _config = config or OrganizeConfig()
    with _plan_lock:
        _plan_dirty = True


def get_config() -> OrganizeConfig:
    """Return the currently bound organize config."""
    return _config


def reset() -> None:
    """Clear in-memory plan state (used by tests and manual refreshes)."""
    global _plan_entries, _plan_generated_at, _plan_dirty, _exec_state
    with _plan_lock:
        _pending_sources.clear()
        _plan_entries = []
        _plan_generated_at = 0.0
        _plan_dirty = True
    with _exec_lock:
        _exec_state = _empty_exec_state()


def enqueue_downloaded_file(
    file_path: str, chat_title: str = "", caption: str = ""
) -> None:
    """Remember a freshly downloaded file and optional message caption for planning."""
    if not file_path:
        return
    source = os.path.abspath(file_path)
    meta = {
        "chat_title": chat_title or "",
        "caption": (caption or "")[:MAX_CAPTION_LENGTH],
        "added_at": time.time(),
    }
    with _plan_lock:
        _pending_sources[source] = meta
        _mark_dirty_locked()
    if meta["chat_title"] or meta["caption"]:
        _persist_source_meta(_config, source, meta)


def _mark_dirty_locked() -> None:
    global _plan_dirty
    _plan_dirty = True


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = text.replace("　", " ")
    return re.sub(r"\s+", " ", text).strip()


def _strip_source_markers(value: str, markers: List[str]) -> str:
    value = _normalize(value)
    for marker in markers or []:
        if marker:
            value = re.sub(re.escape(marker), " ", value, flags=re.I)
    value = re.sub(r"tg@\S+", " ", value, flags=re.I)
    return re.sub(r"\s+", " ", value).strip(" -_·.|")


def clean_author(value: str, markers: List[str]) -> str:
    """Remove source markers and normalize an author candidate."""
    value = _strip_source_markers(value, markers)
    value = re.sub(r"[\[\]【】()（）]", " ", value)
    return re.sub(r"\s+", " ", value).strip(" -_·.|")


def _safe_path_component(value: str) -> str:
    """Make an author safe to use as a single directory name."""
    value = re.sub(r'[/\\:*?"<>|\x00-\x1f]', "_", value or "")
    value = value.strip(" .")
    return value or "未知作者"


def _split_authors(value: str) -> List[str]:
    return [
        part.strip() for part in _AUTHOR_SPLIT_RE.split(value or "") if part.strip()
    ]


def _is_valid_author(value: str) -> bool:
    if not value:
        return False
    lowered = _normalize(value).casefold()
    if lowered in _INVALID_AUTHORS or lowered in _NOISE_TAGS:
        return False
    if (
        _NUMBER_RE.match(value)
        or _DATE_RE.match(value)
        or _QUALITY_RE.match(value)
    ):
        return False
    if _URL_RE.match(value) or _EPISODE_RE.match(value) or _RECORD_RE.match(value):
        return False
    return len(value) <= 80


def _strip_leading_noise(stem: str, markers: List[str]) -> str:
    """Strip leading dates, track numbers, and non-author noise brackets."""
    current = _normalize(stem)
    while current:
        updated = _LEADING_DATE_RE.sub("", current, count=1).strip(" -_·.|")
        if updated != current and updated:
            current = updated
            continue
        updated = _LEADING_INDEX_RE.sub("", current, count=1).strip(" -_·.|")
        if updated != current and updated:
            current = updated
            continue
        bracket = _LEADING_BRACKET_RE.match(current)
        if bracket:
            inner = clean_author(bracket.group(1), markers)
            rest = current[bracket.end() :].strip(" -_·.|")
            if rest and not _is_valid_author(inner):
                current = rest
                continue
        break
    return current


def _resolve_canonical(
    candidate: str,
    index: _AuthorIndex,
    default_confidence: float,
    default_reason: str,
) -> Tuple[str, float, str]:
    """Map an extracted candidate to canonical/alias if known."""
    key = _normalize(candidate).casefold()
    if key in index.canonical:
        return index.canonical[key], 1.0, "匹配已有作者目录"
    if key in index.aliases:
        return index.aliases[key], 0.95, "命中作者别名"
    return candidate, default_confidence, default_reason


def _file_extension(path: str) -> str:
    return os.path.splitext(path)[1].lower().lstrip(".")


def _file_kind(path: str) -> Optional[str]:
    extension = _file_extension(path)
    if extension in AUDIO_EXTENSIONS:
        return "audio"
    if extension in VIDEO_EXTENSIONS:
        return "video"
    return None


def _read_audio_tags(path: str) -> Dict[str, str]:
    """Read artist/albumartist/album tags without failing on broken files."""
    if MutagenFile is None:
        return {}
    try:
        audio = MutagenFile(path, easy=True)
    except Exception:
        return {}
    if audio is None:
        return {}

    tags: Dict[str, str] = {}
    for key in ("artist", "albumartist", "album"):
        try:
            values = audio.get(key)
        except Exception:
            values = None
        if not values:
            continue
        if isinstance(values, (list, tuple)):
            tags[key] = " / ".join(str(value) for value in values if value)
        else:
            tags[key] = str(values)
    return tags


def _audio_author_candidates(tags: Dict[str, str], markers: List[str]) -> List[str]:
    candidates: List[str] = []
    for key in ("artist", "albumartist", "album"):
        cleaned = clean_author(tags.get(key, ""), markers)
        for part in _split_authors(cleaned):
            part = clean_author(part, markers)
            if _is_valid_author(part):
                candidates.append(part)
    return candidates


def _meta_file_path(config: OrganizeConfig) -> str:
    if config.meta_file:
        path = config.meta_file
        if not os.path.isabs(path):
            path = os.path.join(os.path.abspath("."), path)
        return path
    return os.path.join(os.path.dirname(_plan_file_path(config)), "organize_meta.json")


def _load_source_meta(config: OrganizeConfig) -> Dict[str, dict]:
    path = _meta_file_path(config)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as meta_file:
            raw = json.load(meta_file)
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        str(k): v
        for k, v in raw.items()
        if isinstance(v, dict)
    }


def _persist_source_meta(config: OrganizeConfig, source: str, meta: dict) -> None:
    try:
        stored = _load_source_meta(config)
        stored[source] = {
            "chat_title": str(meta.get("chat_title", "")),
            "caption": str(meta.get("caption", ""))[:MAX_CAPTION_LENGTH],
            "added_at": float(meta.get("added_at", time.time())),
        }
        if len(stored) > MAX_STORED_META_ENTRIES:
            ordered = sorted(
                stored.items(),
                key=lambda item: float(item[1].get("added_at", 0)),
                reverse=True,
            )[:MAX_STORED_META_ENTRIES]
            stored = dict(ordered)
        path = _meta_file_path(config)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp_path = path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as meta_file:
            json.dump(stored, meta_file, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
    except Exception as exc:
        logger.warning("Could not persist organize source meta: %s", exc)


def _prune_source_meta(config: OrganizeConfig, sources_to_remove: List[str]) -> None:
    if not sources_to_remove:
        return
    path = _meta_file_path(config)
    if not os.path.isfile(path):
        return
    try:
        stored = _load_source_meta(config)
        changed = False
        for src in sources_to_remove:
            if src in stored:
                stored.pop(src, None)
                changed = True
        if not changed:
            return
        tmp_path = path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as meta_file:
            json.dump(stored, meta_file, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
    except Exception:
        pass


def _rules_file_path(config: OrganizeConfig) -> str:
    if config.rules_file:
        path = config.rules_file
        if not os.path.isabs(path):
            path = os.path.join(os.path.abspath("."), path)
        return path
    return os.path.join(os.path.dirname(_plan_file_path(config)), "organize_rules.json")


def _load_rules(config: OrganizeConfig) -> Dict[str, Dict[str, str]]:
    path = _rules_file_path(config)
    rules: Dict[str, Dict[str, str]] = {"author_aliases": {}, "channel_authors": {}}
    if not os.path.isfile(path):
        return rules
    try:
        with open(path, "r", encoding="utf-8") as rules_file:
            raw = json.load(rules_file)
    except Exception as exc:
        logger.warning("Could not load organize rules %s: %s", path, exc)
        return rules
    if not isinstance(raw, dict):
        return rules
    for section in ("author_aliases", "channel_authors"):
        mapping = raw.get(section)
        if isinstance(mapping, dict):
            rules[section] = {
                str(k): str(v) for k, v in mapping.items() if str(k).strip() and str(v).strip()
            }
    return rules


def _save_rules(config: OrganizeConfig, rules: Dict[str, Dict[str, str]]) -> None:
    path = _rules_file_path(config)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as rules_file:
        json.dump(rules, rules_file, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def _build_author_index(config: OrganizeConfig) -> _AuthorIndex:
    index = _AuthorIndex()
    roots = [
        os.path.join(config.sync_root, config.audio_dir),
        os.path.join(config.sync_root, config.video_dir),
    ]

    for root in roots:
        if not os.path.isdir(root):
            continue
        for name in sorted(os.listdir(root)):
            if name.startswith("."):
                continue
            if os.path.isdir(os.path.join(root, name)):
                index.canonical.setdefault(_normalize(name).casefold(), name)

    saved_rules = _load_rules(config)
    merged_aliases = dict(config.author_aliases or {})
    merged_aliases.update(saved_rules.get("author_aliases", {}))
    for alias, canonical in merged_aliases.items():
        alias_key = _normalize(alias).casefold()
        canonical_name = _normalize(canonical)
        if alias_key and canonical_name:
            index.aliases[alias_key] = canonical_name

    merged_channels = dict(config.channel_authors or {})
    merged_channels.update(saved_rules.get("channel_authors", {}))
    for channel, canonical in merged_channels.items():
        channel_key = _normalize(channel).casefold()
        canonical_name = _normalize(canonical)
        if channel_key and canonical_name:
            index.channel_authors[channel_key] = canonical_name

    if config.auto_learn_aliases and not config.remote_mount_mode and MutagenFile is not None:
        _learn_aliases_from_directories(config, index)
    return index


def _known_authors(config: OrganizeConfig, entries: List[dict]) -> List[str]:
    """Collect sorted canonical author names from library dirs, rules, and plan."""
    known: Dict[str, str] = {}
    if config.sync_root:
        for sub_dir in (config.audio_dir, config.video_dir):
            root = os.path.join(config.sync_root, sub_dir)
            if not os.path.isdir(root):
                continue
            for name in sorted(os.listdir(root)):
                if not name.startswith(".") and os.path.isdir(os.path.join(root, name)):
                    known.setdefault(_normalize(name).casefold(), name)

    saved_rules = _load_rules(config)
    for mapping in (
        config.author_aliases or {},
        config.channel_authors or {},
        saved_rules.get("author_aliases", {}),
        saved_rules.get("channel_authors", {}),
    ):
        for canonical in mapping.values():
            name = _normalize(canonical)
            if name:
                known.setdefault(name.casefold(), name)

    for entry in entries:
        author = _normalize(entry.get("author", ""))
        if author:
            known.setdefault(author.casefold(), author)

    return sorted(known.values(), key=lambda value: value.casefold())


def _learn_aliases_from_directories(
    config: OrganizeConfig, index: _AuthorIndex
) -> None:
    """Learn alias -> canonical pairs from already classified author folders."""
    roots = [
        os.path.join(config.sync_root, config.audio_dir),
        os.path.join(config.sync_root, config.video_dir),
    ]
    for root in roots:
        if not os.path.isdir(root):
            continue
        for canonical in list(index.canonical.values()):
            author_dir = os.path.join(root, canonical)
            if not os.path.isdir(author_dir):
                continue
            learned = 0
            for filename in sorted(os.listdir(author_dir)):
                if learned >= MAX_LEARN_FILES_PER_AUTHOR:
                    break
                path = os.path.join(author_dir, filename)
                if not os.path.isfile(path) or _file_kind(path) != "audio":
                    continue
                learned += 1
                tags = _read_audio_tags(path)
                for candidate in _audio_author_candidates(tags, config.source_markers):
                    if candidate.casefold() == canonical.casefold():
                        continue
                    if not _is_valid_author(candidate):
                        continue
                    index.aliases.setdefault(candidate.casefold(), canonical)


def _resolve_audio_author(
    tags: Dict[str, str], index: _AuthorIndex, markers: List[str]
) -> Tuple[str, float, str]:
    candidates = _audio_author_candidates(tags, markers)
    for candidate in candidates:
        key = candidate.casefold()
        if key in index.canonical:
            return index.canonical[key], 1.0, "匹配已有作者目录"
        if key in index.aliases:
            return index.aliases[key], 0.95, "命中作者别名"
    if candidates:
        return candidates[0], 0.8, "使用标签作者"
    return "", 0.0, "标签中没有可用作者"


def _match_existing_author(
    stem: str, index: _AuthorIndex
) -> Optional[Tuple[str, float, str]]:
    normalized_stem = _normalize(stem)
    if not normalized_stem:
        return None

    lookup: List[Tuple[str, str, float, str]] = []
    for canonical in index.canonical.values():
        lookup.append((_normalize(canonical), canonical, 1.0, "匹配已有作者目录"))
    for alias_key, canonical in index.aliases.items():
        if alias_key not in index.canonical:
            lookup.append((alias_key, canonical, 0.95, "文件名命中作者别名"))

    # Match longer names first so short names do not shadow longer ones.
    lookup.sort(key=lambda item: (len(item[0]), item[2]), reverse=True)
    for pattern_text, canonical, confidence, reason in lookup:
        if not pattern_text:
            continue
        name = re.escape(pattern_text)
        if re.match(name + r"(?:$|[\s\-–—_·.|\[【(（])", normalized_stem, re.I):
            return canonical, confidence, reason
        if re.search(r"[\[【(（]\s*" + name + r"\s*[\]】)）]", normalized_stem, re.I):
            return canonical, confidence, reason
        if re.search(r"[\s\-–—_·.|]" + name + r"$", normalized_stem, re.I):
            return canonical, confidence, reason
    return None


def _resolve_filename_author(
    path: str, index: _AuthorIndex, markers: List[str]
) -> Tuple[str, float, str]:
    # Keep brackets while parsing: they carry the author marker structure.
    stem = _strip_source_markers(os.path.splitext(os.path.basename(path))[0], markers)
    cleaned_stem = _strip_leading_noise(stem, markers)

    for probe in (stem, cleaned_stem):
        matched = _match_existing_author(probe, index)
        if matched:
            return matched

    # Scan all bracketed blocks and skip noise tags like [1080P] / 【中字】.
    for match in _ANY_BRACKET_RE.finditer(stem):
        remainder = (stem[: match.start()] + " " + stem[match.end() :]).strip(" -_·.|")
        if not remainder:
            continue
        candidate = clean_author(match.group(1), markers)
        if _is_valid_author(candidate):
            return _resolve_canonical(candidate, index, 0.8, "文件名作者标记")

    dashed = re.match(r"^(.{1,60}?)\s*[-–—]\s+\S", cleaned_stem)
    if dashed:
        candidate = clean_author(dashed.group(1), markers)
        if _is_valid_author(candidate):
            return _resolve_canonical(candidate, index, 0.7, "文件名作者前缀")

    return "", 0.0, "文件名中无法确认作者"


def _resolve_video_author(
    path: str, index: _AuthorIndex, markers: List[str]
) -> Tuple[str, float, str]:
    return _resolve_filename_author(path, index, markers)


def _resolve_caption_author(
    caption: str, index: _AuthorIndex, markers: List[str]
) -> Tuple[str, float, str]:
    """Infer author from Telegram message caption (explicit labels, hashtags, or known authors)."""
    if not caption:
        return "", 0.0, ""
    cleaned_caption = _strip_source_markers(caption, markers)
    if not cleaned_caption:
        return "", 0.0, ""

    # 1) Explicit author/CV labels, e.g. "CV：Alice" or "作者: Bob"
    for match in _CAPTION_AUTHOR_RE.finditer(caption):
        raw_val = match.group(1)
        candidate = clean_author(raw_val, markers)
        for part in _split_authors(candidate):
            part = clean_author(part, markers)
            if _is_valid_author(part):
                return _resolve_canonical(part, index, 0.75, "消息正文作者标注")

    # 2) Hashtags matching known canonical authors or aliases (high precision).
    for match in _CAPTION_HASHTAG_RE.finditer(caption):
        tag = clean_author(match.group(1), markers)
        key = _normalize(tag).casefold()
        if key in index.canonical:
            return index.canonical[key], 0.95, "消息标签命中已有作者"
        if key in index.aliases:
            return index.aliases[key], 0.9, "消息标签命中作者别名"

    # 3) Known authors / aliases appearing as bounded tokens in the caption.
    lookup: List[Tuple[str, str, float, str]] = []
    for canonical in index.canonical.values():
        norm = _normalize(canonical)
        if len(norm) >= 2:
            lookup.append((norm, canonical, 0.9, "消息正文命中已有作者"))
    for alias_key, canonical in index.aliases.items():
        if len(alias_key) >= 2 and alias_key not in index.canonical:
            lookup.append((alias_key, canonical, 0.85, "消息正文命中作者别名"))
    lookup.sort(key=lambda item: (len(item[0]), item[2]), reverse=True)

    normalized_caption = _normalize(cleaned_caption)
    for pattern_text, canonical, conf, reason in lookup:
        escaped = re.escape(pattern_text)
        if re.search(
            r"(?:^|[\s#\[【(（\-–—_·.|/:：,，、])"
            + escaped
            + r"(?:$|[\s\]】)）\-–—_·.|/,，、!！?？])",
            normalized_caption,
            re.I,
        ):
            return canonical, conf, reason

    return "", 0.0, ""


def _target_path(config: OrganizeConfig, kind: str, author: str, filename: str) -> str:
    if not author:
        return os.path.join(config.sync_root, config.pending_dir, filename)

    sub_dir = config.audio_dir if kind == "audio" else config.video_dir
    target = os.path.join(
        config.sync_root, sub_dir, _safe_path_component(author), filename
    )
    # Never let a crafted tag escape the configured sync root.
    sync_root = os.path.abspath(config.sync_root)
    if os.path.commonpath([sync_root, os.path.abspath(target)]) != sync_root:
        return os.path.join(config.sync_root, config.pending_dir, filename)
    return target


def _same_file(left: str, right: str) -> bool:
    try:
        return os.path.samefile(left, right)
    except OSError:
        return False


def _entry_id(source: str, target: str) -> str:
    return hashlib.sha1(f"{source}|{target}".encode("utf-8")).hexdigest()[:12]


def _channel_folder(config: OrganizeConfig, path: str, chat_title: str = "") -> str:
    """Return the channel folder that owns a downloaded file."""
    download_root = config.download_root
    if download_root:
        try:
            relative = os.path.relpath(path, os.path.abspath(download_root))
        except ValueError:
            relative = ""
        if relative and not relative.startswith(".."):
            parts = relative.split(os.sep)
            # downloads/<频道>/<日期>/... -> 频道
            if len(parts) > 1:
                return parts[0]
    return chat_title or ""


def _effective_verify_mode(config: OrganizeConfig) -> str:
    if config.verify_target_mode in VALID_VERIFY_MODES:
        if config.remote_mount_mode and config.verify_target_mode == "sha256":
            return "size"
        return config.verify_target_mode
    return "size" if config.remote_mount_mode else "sha256"


def check_mount_health(config: Optional[OrganizeConfig] = None) -> dict:
    """Verify that sync_root (especially a CD2/FUSE mount) is mounted and safe to write."""
    config = config or _config
    if not config.enable or not config.sync_root:
        return {"ok": True, "checked": False, "error": "", "warnings": []}

    warnings: List[str] = []
    sync_root = config.sync_root

    if not os.path.isdir(sync_root):
        return {
            "ok": False,
            "checked": True,
            "error": f"同步库目录不存在：{sync_root}，请检查路径或确认 CD2 挂载已就绪",
            "warnings": warnings,
        }

    if config.mount_sentinel:
        sentinel_path = os.path.join(sync_root, config.mount_sentinel)
        if not os.path.exists(sentinel_path):
            return {
                "ok": False,
                "checked": True,
                "error": (
                    f"未检测到挂载哨兵「{config.mount_sentinel}」，疑似 CD2 掉挂载，"
                    "已阻止写入以防止写穿本地磁盘"
                ),
                "warnings": warnings,
            }
    elif config.remote_mount_mode:
        expected_dirs = [
            os.path.join(sync_root, d)
            for d in (config.audio_dir, config.video_dir, config.pending_dir)
            if d
        ]
        has_sub = any(os.path.isdir(path) for path in expected_dirs)
        try:
            has_any = bool(os.listdir(sync_root))
        except OSError:
            has_any = False
        if not has_sub and not has_any:
            return {
                "ok": False,
                "checked": True,
                "error": (
                    "远程挂载目录为空且未找到 mp3/mp4 子目录，疑似 CD2 尚未挂载"
                    "（若是全新空库，请先在网盘中新建 mp3 目录或配置挂载哨兵）"
                ),
                "warnings": warnings,
            }

    if config.remote_mount_mode:
        backup_base = os.path.abspath(_backup_base_dir(config))
        abs_sync = os.path.abspath(sync_root)
        try:
            inside_sync = os.path.commonpath([abs_sync, backup_base]) == abs_sync
        except ValueError:
            inside_sync = False
        if inside_sync:
            warnings.append(
                "当前为 CD2 / 远程挂载模式，但备份目录位于同步库内部，建议将 backup_dir 改为 NAS 本地绝对路径以避免双倍上传"
            )

    return {"ok": True, "checked": True, "error": "", "warnings": warnings}


def _files_have_identical_content(
    left: str, right: str, *, size_only: bool = False
) -> bool:
    """Return True if two distinct paths match by size (and SHA-256 unless size_only)."""
    try:
        if os.path.getsize(left) != os.path.getsize(right):
            return False
        if size_only:
            return True
        return _sha256(left) == _sha256(right)
    except OSError:
        return False


def _unique_target_path(target: str) -> str:
    """Append ' (1)', ' (2)', ... before extension until a free path is found."""
    base, ext = os.path.splitext(target)
    counter = 1
    candidate = f"{base} ({counter}){ext}"
    while os.path.exists(candidate):
        counter += 1
        candidate = f"{base} ({counter}){ext}"
    return candidate


def _apply_author(
    config: OrganizeConfig,
    entry: dict,
    author: str,
    confidence: float,
    reason: str,
) -> None:
    """Apply an author decision and recompute target-dependent fields."""
    entry["author"] = author
    entry["confidence"] = round(confidence, 2)
    entry["target"] = _target_path(config, entry["kind"], author, entry["filename"])
    if (
        entry["kind"] == "audio"
        and author
        and _file_extension(entry["source"]) in TAG_WRITABLE_EXTENSIONS
    ):
        entry["tag_changes"] = {
            "artist": author,
            "albumartist": author,
            "album": author,
        }
    else:
        entry["tag_changes"] = {}

    already_in_place = _same_file(entry["source"], entry["target"])
    entry["conflict"] = os.path.exists(entry["target"]) and not already_in_place
    entry["duplicate"] = False
    if already_in_place:
        entry["action"] = "skip"
        entry["reason"] = f"{reason}；文件已在目标位置"
    elif entry["conflict"]:
        is_dup = _files_have_identical_content(
            entry["source"], entry["target"], size_only=config.remote_mount_mode
        )
        entry["duplicate"] = is_dup
        entry["action"] = "skip"
        if is_dup:
            entry["reason"] = (
                f"{reason}；与库内同名文件大小一致（远程挂载模式未回源校验哈希）"
                if config.remote_mount_mode
                else f"{reason}；与库内文件完全重复"
            )
        else:
            entry["reason"] = f"{reason}；目标文件已存在，默认不覆盖"
    else:
        entry["action"] = "move"
        entry["reason"] = reason
    entry["id"] = _entry_id(entry["source"], entry["target"])


def _shared_author_prefix(stems: List[str]) -> str:
    """Find an author prefix shared by several files in one channel folder.

    Only a prefix that ends on a separator boundary is accepted; prefixes such
    as ``Alice01`` / ``Alice02`` are not treated as a reliable author signal.
    """
    if len(stems) < 2:
        return ""
    common = os.path.commonprefix(stems).strip()
    if len(common) < 2:
        return ""
    boundary = max(common.rfind(char) for char in " -–—_·.|")
    if boundary < 2:
        return ""
    prefix = clean_author(common[:boundary], [])
    if _is_valid_author(prefix):
        return prefix
    return ""


_STRONG_PREFIX_RE = re.compile(r"^(.{2,40}?)\s*[-–—_·.|]\s*\S")
_SPACE_PREFIX_RE = re.compile(r"^([^\s\-–—_·.|]{2,40})\s+\S")


def _extract_cluster_prefix(stem: str) -> str:
    """Extract a leading separator-bounded author prefix candidate from one stem."""
    if not stem:
        return ""
    strong = _STRONG_PREFIX_RE.match(stem)
    if strong:
        candidate = clean_author(strong.group(1), [])
        if len(candidate) >= 2 and _is_valid_author(candidate):
            return candidate
    spaced = _SPACE_PREFIX_RE.match(stem)
    if spaced:
        candidate = clean_author(spaced.group(1), [])
        if len(candidate) >= 2 and _is_valid_author(candidate):
            return candidate
    return ""


def _build_entry(
    config: OrganizeConfig,
    index: _AuthorIndex,
    source: str,
    meta: dict,
) -> Optional[dict]:
    kind = _file_kind(source)
    if kind is None:
        return None

    filename = os.path.basename(source)
    channel_folder = _channel_folder(config, source, meta.get("chat_title", ""))
    if kind == "audio":
        tags = _read_audio_tags(source)
        author, confidence, reason = _resolve_audio_author(
            tags, index, config.source_markers
        )
        if not author:
            fn_author, fn_conf, fn_reason = _resolve_filename_author(
                source, index, config.source_markers
            )
            if fn_author:
                author, confidence, reason = fn_author, fn_conf, fn_reason
    else:
        author, confidence, reason = _resolve_video_author(
            source, index, config.source_markers
        )

    if not author and meta.get("caption"):
        cap_author, cap_conf, cap_reason = _resolve_caption_author(
            meta.get("caption", ""), index, config.source_markers
        )
        if cap_author:
            author, confidence, reason = cap_author, cap_conf, cap_reason

    if not author:
        for channel_key in (channel_folder, meta.get("chat_title", "")):
            normalized_key = _normalize(channel_key).casefold()
            if normalized_key and normalized_key in index.channel_authors:
                author = index.channel_authors[normalized_key]
                confidence = 0.9
                reason = "命中频道默认作者"
                break

    entry = {
        "id": "",
        "source": source,
        "filename": filename,
        "kind": kind,
        "author": "",
        "confidence": 0,
        "target": "",
        "action": "move",
        "status": "planned",
        "reason": reason,
        "conflict": False,
        "duplicate": False,
        "tag_changes": {},
        "chat_title": meta.get("chat_title", ""),
        "channel_folder": channel_folder,
        "backup": "",
        "message": "",
    }
    _apply_author(config, entry, author, confidence, reason)
    return entry


def _build_group_entries(
    config: OrganizeConfig,
    index: _AuthorIndex,
    items: List[Tuple[str, dict]],
) -> List[dict]:
    """Apply organizing rules inside a single channel folder."""
    entries: List[dict] = []
    for source, meta in items:
        entry = _build_entry(config, index, source, meta)
        if entry is not None:
            entries.append(entry)

    for kind in ("video", "audio"):
        kind_entries = [entry for entry in entries if entry["kind"] == kind]
        if not any(not entry["author"] for entry in kind_entries):
            continue

        # 1) Prefix clustering / voting: immune to single outlier files and supports
        # multiple authors coexisting in the same channel folder.
        clusters: Dict[str, Tuple[str, List[dict]]] = {}
        cleaned_stems: List[Tuple[dict, str]] = []
        for entry in kind_entries:
            cleaned = _strip_leading_noise(
                _strip_source_markers(
                    os.path.splitext(entry["filename"])[0], config.source_markers
                ),
                config.source_markers,
            )
            cleaned_stems.append((entry, cleaned))
            prefix = _extract_cluster_prefix(cleaned)
            if not prefix:
                continue
            key = prefix.casefold()
            if key not in clusters:
                clusters[key] = (prefix, [])
            clusters[key][1].append(entry)

        for representative, members in clusters.values():
            if len(members) < 2:
                continue
            resolved_author, conf, reason = _resolve_canonical(
                representative, index, 0.6, "同频道文件夹内前缀聚类"
            )
            for member in members:
                if not member["author"]:
                    _apply_author(config, member, resolved_author, conf, reason)

        # 2) Fallback: multi-word shared prefix across still-unresolved entries.
        still_unresolved = [
            (entry, stem) for entry, stem in cleaned_stems if not entry["author"]
        ]
        if len(still_unresolved) >= 2:
            shared_author = _shared_author_prefix(
                [stem for _, stem in still_unresolved]
            )
            if shared_author:
                resolved_author, conf, reason = _resolve_canonical(
                    shared_author, index, 0.6, "同频道文件夹内文件名共享前缀"
                )
                for entry, _ in still_unresolved:
                    _apply_author(config, entry, resolved_author, conf, reason)
    return entries


def _iter_plan_sources(config: OrganizeConfig) -> List[Tuple[str, dict]]:
    sources: Dict[str, dict] = {}
    stored_meta = _load_source_meta(config)
    with _plan_lock:
        for path, meta in _pending_sources.items():
            if os.path.isfile(path):
                sources[path] = dict(meta)

    if config.scan_library_roots:
        roots = [
            os.path.join(config.sync_root, config.audio_dir),
            os.path.join(config.sync_root, config.video_dir),
            os.path.join(config.sync_root, config.pending_dir),
        ]
        for root in roots:
            if not os.path.isdir(root):
                continue
            for name in sorted(os.listdir(root)):
                path = os.path.join(root, name)
                # Only scan files sitting directly in the library roots. Author
                # folders are considered already classified and are left alone.
                if os.path.isfile(path) and _file_kind(path):
                    default_meta = stored_meta.get(
                        os.path.abspath(path), {"chat_title": "", "caption": "", "added_at": 0}
                    )
                    sources.setdefault(path, dict(default_meta))

    if config.scan_download_root and config.download_root:
        download_root = os.path.abspath(config.download_root)
        found = 0
        if os.path.isdir(download_root):
            for current, dirs, files in os.walk(download_root):
                dirs[:] = sorted(name for name in dirs if not name.startswith("."))
                for name in sorted(files):
                    if found >= MAX_SCAN_FILES:
                        break
                    path = os.path.join(current, name)
                    if not _file_kind(path):
                        continue
                    found += 1
                    default_meta = stored_meta.get(
                        os.path.abspath(path), {"chat_title": "", "caption": "", "added_at": 0}
                    )
                    sources.setdefault(path, dict(default_meta))
                if found >= MAX_SCAN_FILES:
                    break
    return list(sources.items())


def build_plan(config: Optional[OrganizeConfig] = None) -> dict:
    """Rebuild the organize plan from pending downloads and library roots."""
    global _plan_entries, _plan_generated_at, _plan_dirty
    config = config or _config
    if not config.enable or not config.sync_root:
        with _plan_lock:
            _plan_entries = []
            _plan_generated_at = time.time()
            _plan_dirty = False
        return get_plan(config)

    index = _build_author_index(config)
    groups: Dict[str, List[Tuple[str, dict]]] = {}
    for source, meta in _iter_plan_sources(config):
        folder = _channel_folder(config, source, meta.get("chat_title", ""))
        groups.setdefault(folder, []).append((source, meta))

    entries: List[dict] = []
    seen = set()
    for folder in sorted(groups):
        for entry in _build_group_entries(config, index, groups[folder]):
            if entry["source"] in seen:
                continue
            seen.add(entry["source"])
            entries.append(entry)

    entries.sort(
        key=lambda item: (
            item["kind"],
            item["channel_folder"].casefold(),
            item["filename"].casefold(),
        )
    )
    with _plan_lock:
        _plan_entries = entries
        _plan_generated_at = time.time()
        _plan_dirty = False
    _persist_plan(config)
    return get_plan(config)


def get_plan(config: Optional[OrganizeConfig] = None, rebuild: bool = True) -> dict:
    """Return the current plan, rebuilding it when pending files changed."""
    config = config or _config
    if rebuild and _plan_dirty and config.enable and config.sync_root:
        return build_plan(config)

    with _plan_lock:
        entries = [dict(entry) for entry in _plan_entries]
        generated_at = _plan_generated_at

    summary = {
        "total": len(entries),
        "move": sum(
            1
            for entry in entries
            if entry["action"] == "move" and entry["status"] == "planned"
        ),
        "conflict": sum(
            1 for entry in entries if entry["conflict"] and entry["status"] == "planned"
        ),
        "pending": sum(
            1
            for entry in entries
            if not entry["author"] and entry["status"] == "planned"
        ),
        "done": sum(1 for entry in entries if entry["status"] == "done"),
        "failed": sum(1 for entry in entries if entry["status"] == "failed"),
    }
    warning_parts: List[str] = []
    if config.write_audio_tags and MutagenFile is None:
        warning_parts.append("mutagen 未安装，音频标签不会写入；请执行 pip install mutagen")
    mount_health = check_mount_health(config)
    if not mount_health["ok"] and mount_health["error"]:
        warning_parts.append(mount_health["error"])
    warning_parts.extend(mount_health.get("warnings", []))
    warning = "；".join(warning_parts)

    return {
        "enabled": bool(config.enable and config.sync_root),
        "sync_root": config.sync_root,
        "generated_at": generated_at,
        "warning": warning,
        "mount_health": mount_health,
        "summary": summary,
        "options": {
            "conflict_policy": config.conflict_policy,
            "fallback_move_on_tag_error": config.fallback_move_on_tag_error,
            "remote_mount_mode": config.remote_mount_mode,
            "verify_target_mode": _effective_verify_mode(config),
        },
        "known_authors": _known_authors(config, entries),
        "entries": entries,
    }


def _plan_file_path(config: OrganizeConfig) -> str:
    path = config.plan_file or os.path.join("log", "organize_plan.json")
    if not os.path.isabs(path):
        path = os.path.join(os.path.abspath("."), path)
    return path


def _persist_plan(config: OrganizeConfig) -> None:
    path = _plan_file_path(config)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        data = get_plan(config, rebuild=False)
        tmp_path = path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as plan_file:
            json.dump(data, plan_file, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
    except Exception as exc:  # pragma: no cover - best effort audit trail
        logger.warning("Could not persist organize plan: %s", exc)


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _backup_base_dir(config: OrganizeConfig) -> str:
    if os.path.isabs(config.backup_dir):
        return config.backup_dir
    return os.path.join(config.sync_root, config.backup_dir)


def _backup_root(config: OrganizeConfig) -> str:
    base = _backup_base_dir(config)
    batch_id = time.strftime("%Y%m%d-%H%M%S")
    candidate = os.path.join(base, batch_id)
    counter = 1
    while os.path.exists(candidate):
        candidate = os.path.join(base, f"{batch_id}-{counter}")
        counter += 1
    return candidate


def _write_backup_manifest(backup_root: str, results: List[dict]) -> None:
    items = []
    for entry in results:
        if entry.get("status") != "done" or not entry.get("backup"):
            continue
        mode = "dedupe" if "清理重复源文件" in (entry.get("message") or "") else "move"
        items.append(
            {
                "filename": entry.get("filename", ""),
                "source": entry.get("source", ""),
                "target": entry.get("target", ""),
                "backup": entry.get("backup", ""),
                "author": entry.get("author", ""),
                "mode": mode,
            }
        )
    if not items:
        return
    try:
        os.makedirs(backup_root, exist_ok=True)
        manifest = {
            "batch_id": os.path.basename(backup_root),
            "created_at": time.time(),
            "items": items,
        }
        manifest_path = os.path.join(backup_root, "manifest.json")
        tmp_path = manifest_path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(manifest, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_path, manifest_path)
    except Exception as exc:
        logger.warning("Could not write backup manifest in %s: %s", backup_root, exc)


def _backup_file(source: str, backup_root: str) -> str:
    os.makedirs(backup_root, exist_ok=True)
    target = os.path.join(backup_root, os.path.basename(source))
    counter = 1
    while os.path.exists(target):
        name, extension = os.path.splitext(os.path.basename(source))
        target = os.path.join(backup_root, f"{name}-{counter}{extension}")
        counter += 1
    shutil.copy2(source, target)
    return target


def _write_audio_tags(path: str, author: str) -> Tuple[bool, str]:
    if MutagenFile is None:
        return False, "mutagen 未安装，无法写入音频标签"
    try:
        audio = MutagenFile(path, easy=True)
        if audio is None:
            return False, "无法识别音频格式"
        audio["artist"] = [author]
        audio["albumartist"] = [author]
        audio["album"] = [author]
        audio.save()
        return True, ""
    except Exception as exc:
        return False, f"写入标签失败: {exc}"


def _verify_audio(path: str) -> Tuple[bool, str]:
    if MutagenFile is None:
        return True, ""
    try:
        audio = MutagenFile(path, easy=True)
        if audio is None:
            return False, "写入后无法读取音频"
        if getattr(audio.info, "length", 0) <= 0:
            return False, "写入后音频时长异常"
        return True, ""
    except Exception as exc:
        return False, f"写入后校验失败: {exc}"


def _restore_backup(backup: str, source: str) -> None:
    try:
        os.makedirs(os.path.dirname(source), exist_ok=True)
        shutil.copy2(backup, source)
    except Exception:
        logger.exception("Could not restore %s from %s", source, backup)


def _execute_entry(
    config: OrganizeConfig,
    entry: dict,
    backup_root: str,
    *,
    conflict_policy: Optional[str] = None,
    fallback_move_on_tag_error: Optional[bool] = None,
) -> dict:
    source = entry["source"]
    target = entry["target"]
    policy = (conflict_policy or config.conflict_policy or "skip").strip().lower()
    if policy not in VALID_CONFLICT_POLICIES:
        policy = "skip"
    allow_tag_fallback = (
        config.fallback_move_on_tag_error
        if fallback_move_on_tag_error is None
        else bool(fallback_move_on_tag_error)
    )

    if not os.path.isfile(source):
        entry["status"] = "failed"
        entry["message"] = "源文件不存在"
        return entry

    if os.path.exists(target):
        if _same_file(source, target):
            entry["status"] = "skipped"
            entry["message"] = "文件已在目标位置"
            return entry

        is_identical = _files_have_identical_content(
            source, target, size_only=config.remote_mount_mode
        )
        entry["duplicate"] = is_identical
        if is_identical and policy in ("dedupe", "rename"):
            try:
                backup = _backup_file(source, backup_root)
            except Exception as exc:
                entry["status"] = "failed"
                entry["message"] = f"备份失败: {exc}"
                return entry
            entry["backup"] = backup
            try:
                os.remove(source)
            except OSError as exc:
                entry["status"] = "failed"
                entry["message"] = f"清理重复源文件失败: {exc}"
                return entry
            entry["status"] = "done"
            entry["message"] = f"与目标文件内容一致，已清理重复源文件（备份至 {backup}）"
            with _plan_lock:
                _pending_sources.pop(source, None)
            history_store.record_organize(
                batch_id=os.path.basename(backup_root),
                filename=entry.get("filename", ""),
                kind=entry.get("kind", "audio"),
                author=entry.get("author", ""),
                channel_folder=entry.get("channel_folder", ""),
                source=source,
                target=target,
                status="done",
                message=entry["message"],
                file_size=os.path.getsize(backup) if os.path.isfile(backup) else 0,
            )
            return entry

        if not is_identical and policy == "rename":
            target = _unique_target_path(target)
            entry["target"] = target
            entry["conflict"] = False
        else:
            entry["status"] = "skipped"
            entry["message"] = (
                "目标文件已存在且内容一致（可切换去重策略清理）"
                if is_identical
                else "目标文件已存在，未覆盖"
            )
            return entry

    os.makedirs(os.path.dirname(target), exist_ok=True)
    try:
        backup = _backup_file(source, backup_root)
    except Exception as exc:
        entry["status"] = "failed"
        entry["message"] = f"备份失败: {exc}"
        return entry
    entry["backup"] = backup

    verify_mode = _effective_verify_mode(config)
    if verify_mode == "sha256":
        entry["checksum_before"] = _sha256(source)
        if policy == "dedupe":
            cross_dup = history_store.find_duplicate_by_sha256(
                entry["checksum_before"], exclude_path=source
            )
            if cross_dup:
                try:
                    os.remove(source)
                except OSError as exc:
                    entry["status"] = "failed"
                    entry["message"] = f"清理跨文件名重复源文件失败: {exc}"
                    return entry
                entry["duplicate"] = True
                entry["status"] = "done"
                entry["message"] = (
                    f"跨文件名内容完全重复（已有：{cross_dup.get('save_path', '')}），"
                    f"已清理重复源文件（备份至 {backup}）"
                )
                with _plan_lock:
                    _pending_sources.pop(source, None)
                history_store.record_organize(
                    batch_id=os.path.basename(backup_root),
                    filename=entry.get("filename", ""),
                    kind=entry.get("kind", "audio"),
                    author=entry.get("author", ""),
                    channel_folder=entry.get("channel_folder", ""),
                    source=source,
                    target=cross_dup.get("save_path", target),
                    status="done",
                    message=entry["message"],
                    file_size=os.path.getsize(backup) if os.path.isfile(backup) else 0,
                    sha256=entry["checksum_before"],
                )
                return entry
    note = ""
    if (
        entry["kind"] == "audio"
        and config.write_audio_tags
        and entry["author"]
        and _file_extension(source) in TAG_WRITABLE_EXTENSIONS
    ):
        if MutagenFile is None:
            # Missing optional dependency must not block the move itself.
            note = "mutagen 未安装，已跳过标签写入"
        else:
            written, message = _write_audio_tags(source, entry["author"])
            if not written:
                _restore_backup(backup, source)
                if allow_tag_fallback:
                    note = f"标签写入失败已降级仅移动（{message}）"
                else:
                    entry["status"] = "failed"
                    entry["message"] = message
                    return entry
            else:
                verified, message = _verify_audio(source)
                if not verified:
                    _restore_backup(backup, source)
                    if allow_tag_fallback:
                        note = f"标签校验失败已降级仅移动（{message}）"
                    else:
                        entry["status"] = "failed"
                        entry["message"] = message
                        return entry

    expected_size = os.path.getsize(source)
    hash_after = _sha256(source) if verify_mode == "sha256" else ""
    if hash_after:
        entry["checksum_after"] = hash_after
    try:
        shutil.move(source, target)
    except Exception as exc:
        _restore_backup(backup, source)
        entry["status"] = "failed"
        entry["message"] = f"移动失败: {exc}"
        return entry

    if verify_mode == "size":
        try:
            move_ok = os.path.isfile(target) and os.path.getsize(target) == expected_size
        except OSError:
            move_ok = False
    else:
        move_ok = os.path.isfile(target) and _sha256(target) == hash_after

    if not move_ok:
        try:
            if os.path.isfile(target):
                os.remove(target)
        except OSError:
            pass
        _restore_backup(backup, source)
        entry["status"] = "failed"
        entry["message"] = "移动后校验失败，已恢复备份"
        return entry

    entry["status"] = "done"
    entry["message"] = f"已移动到 {target}" + (f"（{note}）" if note else "")
    with _plan_lock:
        _pending_sources.pop(source, None)
    history_store.record_organize(
        batch_id=os.path.basename(backup_root),
        filename=entry.get("filename", ""),
        kind=entry.get("kind", "audio"),
        author=entry.get("author", ""),
        channel_folder=entry.get("channel_folder", ""),
        source=source,
        target=target,
        status="done",
        message=entry["message"],
        file_size=expected_size,
        sha256=hash_after,
    )
    return entry


def execute_plan(
    config: Optional[OrganizeConfig] = None,
    entry_ids: Optional[List[str]] = None,
    *,
    conflict_policy: Optional[str] = None,
    fallback_move_on_tag_error: Optional[bool] = None,
) -> dict:
    """Execute planned entries synchronously and return per-entry results."""
    config = config or _config
    if not config.enable or not config.sync_root:
        return {
            "ok": False,
            "message": "整理功能未启用或未配置 sync_root",
            "results": [],
            "plan": get_plan(config, rebuild=False),
        }

    mount_health = check_mount_health(config)
    if not mount_health["ok"]:
        notifier.send_notification_async(
            "CD2 挂载异常阻断",
            mount_health["error"],
            event="mount_blocked",
            level="error",
            cooldown_key=f"mount_blocked:{config.sync_root}",
        )
        return {
            "ok": False,
            "message": mount_health["error"],
            "results": [],
            "plan": get_plan(config, rebuild=False),
        }

    with _plan_lock:
        selected = [
            dict(entry)
            for entry in _plan_entries
            if entry["status"] == "planned"
            and (not entry_ids or entry["id"] in entry_ids)
        ]
    if not selected:
        return {
            "ok": True,
            "message": "没有待执行的整理项",
            "results": [],
            "plan": get_plan(config, rebuild=False),
        }

    backup_root = _backup_root(config)
    results = [
        _execute_entry(
            config,
            entry,
            backup_root,
            conflict_policy=conflict_policy,
            fallback_move_on_tag_error=fallback_move_on_tag_error,
        )
        for entry in selected
    ]

    with _plan_lock:
        result_map = {entry["id"]: entry for entry in results}
        for entry in _plan_entries:
            if entry["id"] in result_map:
                entry.update(result_map[entry["id"]])
        _plan_dirty = False
    _write_backup_manifest(backup_root, results)
    _prune_source_meta(
        config, [entry["source"] for entry in results if entry["status"] == "done"]
    )
    _persist_plan(config)

    executed = sum(1 for entry in results if entry["status"] == "done")
    failed = sum(1 for entry in results if entry["status"] == "failed")
    skipped = sum(1 for entry in results if entry["status"] == "skipped")
    return {
        "ok": failed == 0,
        "message": f"执行完成：成功 {executed}，失败 {failed}，跳过 {skipped}",
        "results": results,
        "plan": get_plan(config, rebuild=False),
    }


def get_execute_status() -> dict:
    """Return a snapshot of the background organize execution job."""
    with _exec_lock:
        return dict(_exec_state)


def start_execute_plan(
    config: Optional[OrganizeConfig] = None,
    entry_ids: Optional[List[str]] = None,
    *,
    conflict_policy: Optional[str] = None,
    fallback_move_on_tag_error: Optional[bool] = None,
) -> dict:
    """Start executing planned entries in a background thread with live progress."""
    config = config or _config
    if not config.enable or not config.sync_root:
        return {
            "ok": False,
            "started": False,
            "message": "整理功能未启用或未配置 sync_root",
            "job": get_execute_status(),
            "plan": get_plan(config, rebuild=False),
        }

    mount_health = check_mount_health(config)
    if not mount_health["ok"]:
        notifier.send_notification_async(
            "CD2 挂载异常阻断",
            mount_health["error"],
            event="mount_blocked",
            level="error",
            cooldown_key=f"mount_blocked:{config.sync_root}",
        )
        return {
            "ok": False,
            "started": False,
            "message": mount_health["error"],
            "job": get_execute_status(),
            "plan": get_plan(config, rebuild=False),
        }

    with _exec_lock:
        if _exec_state["running"]:
            return {
                "ok": False,
                "started": False,
                "message": "已有整理任务正在执行中，请稍候",
                "job": dict(_exec_state),
                "plan": get_plan(config, rebuild=False),
            }

        with _plan_lock:
            selected = [
                dict(entry)
                for entry in _plan_entries
                if entry["status"] == "planned"
                and (not entry_ids or entry["id"] in entry_ids)
            ]

        if not selected:
            return {
                "ok": True,
                "started": False,
                "message": "没有待执行的整理项",
                "job": dict(_exec_state),
                "plan": get_plan(config, rebuild=False),
            }

        _exec_state.update(
            {
                "running": True,
                "total": len(selected),
                "completed": 0,
                "done": 0,
                "failed": 0,
                "skipped": 0,
                "current_file": selected[0]["filename"],
                "started_at": time.time(),
                "finished_at": 0.0,
                "ok": True,
                "message": f"正在执行整理（0 / {len(selected)}）…",
            }
        )
        job_snapshot = dict(_exec_state)

    def _worker() -> None:
        backup_root = _backup_root(config)
        done_sources: List[str] = []
        collected_results: List[dict] = []
        try:
            for item in selected:
                entry_id = item["id"]
                with _exec_lock:
                    _exec_state["current_file"] = item["filename"]
                result = _execute_entry(
                    config,
                    item,
                    backup_root,
                    conflict_policy=conflict_policy,
                    fallback_move_on_tag_error=fallback_move_on_tag_error,
                )
                collected_results.append(result)
                with _plan_lock:
                    for existing in _plan_entries:
                        if existing["id"] == entry_id:
                            existing.update(result)
                            break
                if result["status"] == "done":
                    done_sources.append(result["source"])
                with _exec_lock:
                    _exec_state["completed"] += 1
                    if result["status"] == "done":
                        _exec_state["done"] += 1
                    elif result["status"] == "failed":
                        _exec_state["failed"] += 1
                    else:
                        _exec_state["skipped"] += 1
                    _exec_state["message"] = (
                        f"正在执行整理（{_exec_state['completed']} / {_exec_state['total']}）…"
                    )
        except Exception as exc:
            logger.exception("Unexpected error during organize execution: %s", exc)
            with _exec_lock:
                _exec_state["failed"] += 1
                _exec_state["ok"] = False
                _exec_state["message"] = f"执行异常中断: {exc}"
        finally:
            _write_backup_manifest(backup_root, collected_results)
            _prune_source_meta(config, done_sources)
            _persist_plan(config)
            with _exec_lock:
                _exec_state["running"] = False
                _exec_state["current_file"] = ""
                _exec_state["finished_at"] = time.time()
                if not _exec_state["message"].startswith("执行异常中断"):
                    _exec_state["ok"] = _exec_state["failed"] == 0
                    _exec_state["message"] = (
                        f"执行完成：成功 {_exec_state['done']}，"
                        f"失败 {_exec_state['failed']}，跳过 {_exec_state['skipped']}"
                    )
                final_msg = _exec_state["message"]
                final_ok = _exec_state["ok"]
            notifier.send_notification_async(
                "媒体整理完成" if final_ok else "媒体整理完成（存在失败）",
                final_msg,
                event="organize_complete",
                level="info" if final_ok else "warning",
            )

    threading.Thread(target=_worker, daemon=True).start()
    return {
        "ok": True,
        "started": True,
        "message": f"已开始后台执行 {len(selected)} 项整理任务",
        "job": job_snapshot,
        "plan": get_plan(config, rebuild=False),
    }


def update_entry_author(
    entry_id: str,
    author: str,
    *,
    save_alias: str = "",
    save_channel_rule: bool = False,
    config: Optional[OrganizeConfig] = None,
) -> dict:
    """Manually override an entry's author and optionally persist alias/channel rules."""
    config = config or _config
    if not config.enable or not config.sync_root:
        return {
            "ok": False,
            "message": "整理功能未启用或未配置 sync_root",
            "entry": None,
            "plan": get_plan(config, rebuild=False),
        }

    new_author = _normalize(author)
    alias_clean = _normalize(save_alias)
    saved_notes: List[str] = []
    propagated = 0

    with _plan_lock:
        target_entry = next(
            (
                item
                for item in _plan_entries
                if item["id"] == entry_id and item["status"] == "planned"
            ),
            None,
        )
        if target_entry is None:
            return {
                "ok": False,
                "message": "未找到可修改的待执行条目",
                "entry": None,
                "plan": get_plan(config, rebuild=False),
            }

        if new_author:
            _apply_author(config, target_entry, new_author, 1.0, "手动指定作者")
        else:
            _apply_author(config, target_entry, "", 0.0, "已重置为未整理")

        channel_folder = target_entry.get("channel_folder", "")
        rules_changed = False
        if new_author and (alias_clean or (save_channel_rule and channel_folder)):
            rules = _load_rules(config)
            if alias_clean and alias_clean.casefold() != new_author.casefold():
                rules["author_aliases"][alias_clean] = new_author
                rules_changed = True
                saved_notes.append(f"别名 {alias_clean} → {new_author}")
            if save_channel_rule and channel_folder:
                rules["channel_authors"][channel_folder] = new_author
                rules_changed = True
                saved_notes.append(f"频道「{channel_folder}」默认作者")
            if rules_changed:
                _save_rules(config, rules)

        # Immediately propagate newly saved rules to matching planned entries.
        if rules_changed and new_author:
            mini_index = _AuthorIndex()
            if alias_clean and alias_clean.casefold() != new_author.casefold():
                mini_index.aliases[alias_clean.casefold()] = new_author

            for other in _plan_entries:
                if other is target_entry or other["status"] != "planned":
                    continue
                if (
                    alias_clean
                    and alias_clean.casefold() != new_author.casefold()
                ):
                    if other["author"] and _normalize(other["author"]).casefold() == alias_clean.casefold():
                        _apply_author(config, other, new_author, 0.95, "命中作者别名")
                        propagated += 1
                        continue
                    if not other["author"]:
                        stem = _strip_source_markers(
                            os.path.splitext(other["filename"])[0], config.source_markers
                        )
                        if _match_existing_author(stem, mini_index) or _match_existing_author(
                            _strip_leading_noise(stem, config.source_markers), mini_index
                        ):
                            _apply_author(config, other, new_author, 0.95, "文件名命中作者别名")
                            propagated += 1
                            continue
                if (
                    save_channel_rule
                    and channel_folder
                    and not other["author"]
                    and other.get("channel_folder") == channel_folder
                ):
                    _apply_author(config, other, new_author, 0.9, "命中频道默认作者")
                    propagated += 1

        updated_snapshot = dict(target_entry)

    _persist_plan(config)
    msg = f"已更新作者为「{new_author}」" if new_author else "已重置为未整理"
    if saved_notes:
        msg += f"（已保存：{'、'.join(saved_notes)}）"
    if propagated:
        msg += f"，并同步匹配了其余 {propagated} 项"

    return {
        "ok": True,
        "message": msg,
        "entry": updated_snapshot,
        "plan": get_plan(config, rebuild=False),
    }


def get_entry_source_path(entry_id: str) -> Optional[Tuple[str, str]]:
    """Return ``(file_path, kind)`` for an existing plan entry for safe preview streaming."""
    with _plan_lock:
        for entry in _plan_entries:
            if entry["id"] != entry_id:
                continue
            for candidate in (entry.get("source", ""), entry.get("target", "")):
                if candidate and os.path.isfile(candidate):
                    return candidate, entry.get("kind", "audio")
            return None
    return None


def get_rules(config: Optional[OrganizeConfig] = None) -> dict:
    """Return saved user rules alongside config.yaml defaults."""
    config = config or _config
    saved = _load_rules(config)
    return {
        "author_aliases": saved.get("author_aliases", {}),
        "channel_authors": saved.get("channel_authors", {}),
        "config_author_aliases": dict(config.author_aliases or {}),
        "config_channel_authors": dict(config.channel_authors or {}),
        "source_markers": list(config.source_markers or []),
    }


def upsert_rule(
    rule_type: str,
    key: str,
    value: str,
    config: Optional[OrganizeConfig] = None,
) -> dict:
    """Add or update an author alias or channel default author rule."""
    config = config or _config
    section_map = {
        "author_alias": "author_aliases",
        "author_aliases": "author_aliases",
        "channel_author": "channel_authors",
        "channel_authors": "channel_authors",
    }
    section = section_map.get((rule_type or "").strip())
    clean_key = _normalize(key)
    clean_value = _normalize(value)
    if not section:
        return {"ok": False, "message": "无效的规则类型", "rules": get_rules(config)}
    if not clean_key or not clean_value:
        return {"ok": False, "message": "规则键和目标作者不能为空", "rules": get_rules(config)}
    if section == "author_aliases" and clean_key.casefold() == clean_value.casefold():
        return {"ok": False, "message": "别名与正式作者不能相同", "rules": get_rules(config)}

    rules = _load_rules(config)
    rules[section][clean_key] = clean_value
    _save_rules(config, rules)
    with _plan_lock:
        _mark_dirty_locked()

    return {
        "ok": True,
        "message": f"已保存规则：{clean_key} → {clean_value}",
        "rules": get_rules(config),
    }


def delete_rule(
    rule_type: str,
    key: str,
    config: Optional[OrganizeConfig] = None,
) -> dict:
    """Delete a persisted author alias or channel default author rule."""
    config = config or _config
    section_map = {
        "author_alias": "author_aliases",
        "author_aliases": "author_aliases",
        "channel_author": "channel_authors",
        "channel_authors": "channel_authors",
    }
    section = section_map.get((rule_type or "").strip())
    if not section or not key:
        return {"ok": False, "message": "无效的规则参数", "rules": get_rules(config)}

    rules = _load_rules(config)
    removed = rules[section].pop(key, None)
    if removed is None:
        normalized = _normalize(key)
        removed = rules[section].pop(normalized, None)
    if removed is None:
        return {"ok": False, "message": "未找到该规则", "rules": get_rules(config)}

    _save_rules(config, rules)
    with _plan_lock:
        _mark_dirty_locked()
    return {
        "ok": True,
        "message": f"已删除规则：{key}",
        "rules": get_rules(config),
    }


def _format_size(num_bytes: int) -> str:
    size = float(max(num_bytes, 0))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.2f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{num_bytes} B"


def list_backups(config: Optional[OrganizeConfig] = None) -> dict:
    """List backup batches under backup_dir with disk usage and manifest items."""
    config = config or _config
    if not config.sync_root and not os.path.isabs(config.backup_dir):
        return {"batches": [], "total_bytes": 0, "total_size": "0 B"}

    base = _backup_base_dir(config)
    if not os.path.isdir(base):
        return {"batches": [], "total_bytes": 0, "total_size": "0 B"}

    batches: List[dict] = []
    grand_total = 0
    for name in sorted(os.listdir(base), reverse=True):
        batch_dir = os.path.join(base, name)
        if not os.path.isdir(batch_dir):
            continue
        batch_bytes = 0
        file_count = 0
        for root, _, files in os.walk(batch_dir):
            for fname in files:
                fpath = os.path.join(root, fname)
                try:
                    fsize = os.path.getsize(fpath)
                except OSError:
                    fsize = 0
                batch_bytes += fsize
                if fname != "manifest.json":
                    file_count += 1

        manifest_path = os.path.join(batch_dir, "manifest.json")
        manifest_items: List[dict] = []
        created_at = 0.0
        has_manifest = os.path.isfile(manifest_path)
        if has_manifest:
            try:
                with open(manifest_path, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
                if isinstance(raw, dict):
                    created_at = float(raw.get("created_at", 0.0))
                    if isinstance(raw.get("items"), list):
                        manifest_items = raw["items"]
            except Exception:
                has_manifest = False
        if not created_at:
            try:
                created_at = os.path.getmtime(batch_dir)
            except OSError:
                created_at = 0.0

        grand_total += batch_bytes
        batches.append(
            {
                "batch_id": name,
                "created_at": created_at,
                "file_count": file_count,
                "total_bytes": batch_bytes,
                "total_size": _format_size(batch_bytes),
                "has_manifest": has_manifest,
                "items": manifest_items,
            }
        )

    return {
        "batches": batches,
        "total_bytes": grand_total,
        "total_size": _format_size(grand_total),
    }


def _safe_batch_dir(config: OrganizeConfig, batch_id: str) -> Optional[str]:
    clean = (batch_id or "").strip()
    if not clean or "/" in clean or "\\" in clean or clean in (".", ".."):
        return None
    base = os.path.abspath(_backup_base_dir(config))
    candidate = os.path.abspath(os.path.join(base, clean))
    try:
        if os.path.commonpath([base, candidate]) != base or candidate == base:
            return None
    except ValueError:
        return None
    return candidate


def rollback_backup(
    batch_id: str,
    config: Optional[OrganizeConfig] = None,
) -> dict:
    """Restore files from a backup batch manifest back to their original sources."""
    config = config or _config
    batch_dir = _safe_batch_dir(config, batch_id)
    if not batch_dir or not os.path.isdir(batch_dir):
        return {
            "ok": False,
            "message": "未找到指定的备份批次",
            "restored": 0,
            "skipped": 0,
            "failed": 0,
            "backups": list_backups(config),
        }

    manifest_path = os.path.join(batch_dir, "manifest.json")
    if not os.path.isfile(manifest_path):
        return {
            "ok": False,
            "message": "该备份批次缺少 manifest.json，无法自动回滚",
            "restored": 0,
            "skipped": 0,
            "failed": 0,
            "backups": list_backups(config),
        }

    try:
        with open(manifest_path, "r", encoding="utf-8") as fh:
            manifest = json.load(fh)
        items = manifest.get("items") if isinstance(manifest, dict) else []
    except Exception as exc:
        return {
            "ok": False,
            "message": f"读取备份清单失败: {exc}",
            "restored": 0,
            "skipped": 0,
            "failed": 0,
            "backups": list_backups(config),
        }

    restored = 0
    skipped = 0
    failed = 0
    for item in items or []:
        backup = item.get("backup", "")
        source = item.get("source", "")
        target = item.get("target", "")
        mode = item.get("mode", "move")
        if not backup or not source or not os.path.isfile(backup):
            failed += 1
            continue
        if os.path.exists(source):
            skipped += 1
            continue
        try:
            os.makedirs(os.path.dirname(source), exist_ok=True)
            shutil.copy2(backup, source)
            if (
                mode == "move"
                and target
                and os.path.isfile(target)
                and not _same_file(source, target)
            ):
                os.remove(target)
            restored += 1
        except Exception as exc:
            logger.warning("Rollback failed for %s: %s", source, exc)
            failed += 1

    with _plan_lock:
        _mark_dirty_locked()

    return {
        "ok": failed == 0,
        "message": f"回滚完成：恢复 {restored}，跳过 {skipped}，失败 {failed}",
        "restored": restored,
        "skipped": skipped,
        "failed": failed,
        "backups": list_backups(config),
    }


def cleanup_backups(
    *,
    batch_id: str = "",
    older_than_days: Optional[int] = None,
    config: Optional[OrganizeConfig] = None,
) -> dict:
    """Delete a specific backup batch or all batches older than ``older_than_days``."""
    config = config or _config
    removed_batches = 0
    freed_bytes = 0

    if batch_id:
        batch_dir = _safe_batch_dir(config, batch_id)
        if not batch_dir or not os.path.isdir(batch_dir):
            return {
                "ok": False,
                "message": "未找到指定的备份批次",
                "removed_batches": 0,
                "freed_bytes": 0,
                "freed_size": "0 B",
                "backups": list_backups(config),
            }
        info = next(
            (b for b in list_backups(config)["batches"] if b["batch_id"] == batch_id),
            None,
        )
        shutil.rmtree(batch_dir)
        removed_batches = 1
        freed_bytes = info["total_bytes"] if info else 0
    elif older_than_days is not None:
        days = max(0, int(older_than_days))
        cutoff = time.time() - days * 86400
        for batch in list_backups(config)["batches"]:
            if days == 0 or batch["created_at"] <= cutoff:
                batch_dir = _safe_batch_dir(config, batch["batch_id"])
                if batch_dir and os.path.isdir(batch_dir):
                    shutil.rmtree(batch_dir)
                    removed_batches += 1
                    freed_bytes += batch["total_bytes"]
    else:
        return {
            "ok": False,
            "message": "请指定要清理的批次或保留天数",
            "removed_batches": 0,
            "freed_bytes": 0,
            "freed_size": "0 B",
            "backups": list_backups(config),
        }

    freed_size = _format_size(freed_bytes)
    return {
        "ok": True,
        "message": f"已清理 {removed_batches} 个备份批次，释放 {freed_size}",
        "removed_batches": removed_batches,
        "freed_bytes": freed_bytes,
        "freed_size": freed_size,
        "backups": list_backups(config),
    }
