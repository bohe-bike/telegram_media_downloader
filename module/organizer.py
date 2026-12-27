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
from contextlib import closing
import fnmatch
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import threading
import time
import unicodedata
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4

from module import history_store, media_server, notifier

try:
    from mutagen import File as MutagenFile
except Exception:  # pragma: no cover - mutagen is an optional runtime dependency
    MutagenFile = None

logger = logging.getLogger(__name__)

AUDIO_EXTENSIONS = {"mp3", "m4a", "flac", "aac", "mp4a", "wav", "ogg", "opus"}
VIDEO_EXTENSIONS = {
    "mp4",
    "mkv",
    "avi",
    "mov",
    "wmv",
    "flv",
    "webm",
    "m4v",
    "ts",
    "m2ts",
    "mpg",
    "mpeg",
    "rmvb",
    "3gp",
}
IMAGE_EXTENSIONS = {
    "jpg",
    "jpeg",
    "png",
    "webp",
    "gif",
    "bmp",
    "avif",
    "heic",
    "tiff",
}
PEACH_VAULT_CATEGORIES = (
    "01_可刮削影视",
    "02_素人_社媒",
    "03_动漫_3D",
    "04_待整理_Inbox",
    "99_图片_图集",
)
_PEACH_VAULT_CATEGORIES_SET = frozenset(PEACH_VAULT_CATEGORIES)
PEACH_AUTO_ORGANIZE_CATEGORIES = frozenset(
    {
        "01_可刮削影视",
        "02_素人_社媒",
        "03_动漫_3D",
        "99_图片_图集",
    }
)
_PEACH_DATE_DIR_RE = re.compile(r"^\d{4}[_-]\d{2}(?:[_-]\d{2})?$")
_PEACH_EXCLUDED_DIR_NAMES = {name.casefold() for name in PEACH_VAULT_CATEGORIES} | {
    "peachvault",
    "peach-tidy",
}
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
    "未知",
    "无名",
    "佚名",
    "待定",
    "待确认",
    "求出处",
    "求名",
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
    "hi_res",
    "hires",
    "hires无损",
    "hires无损4k",
    "hi_res无损音质",
    "ku100",
    "3dio",
    "r_e_studio",
    "rplay",
    "fc2",
    "vip",
    "svip",
    "full",
    "new",
    "cos",
    "rp",
    "ntr",
    "bgm",
    "无bgm",
    "無bgm",
    "无损",
    "無損",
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
    "音頻",
    "视频",
    "視頻",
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
    "会限",
    "會限",
    "会限asmr",
    "會限asmr",
    "二阶会限",
    "二階會限",
    "会员限定",
    "會員限定",
    "舰限",
    "艦限",
    "舰礼",
    "艦禮",
    "充电专属",
    "上舰视频",
    "情境式asmr",
    "情境式语音",
    "情境式語音",
    "情景",
    "剧情",
    "劇情",
    "asmr剧情",
    "asmr自用",
    "中文音声",
    "中文音聲",
    "口腔音",
    "舔耳",
    "耳舐",
    "掏耳",
    "哄睡",
    "助眠",
    "无人声",
    "無人聲",
    "双声道",
    "雙聲道",
    "补档",
    "補檔",
    "缩混",
    "縮混",
    "限定動画",
    "直播结束转会限",
    "直播結束轉會限",
    "无广告",
    "無廣告",
    "広告なし",
}
_GENERIC_COMPOUND_STOPWORDS = {
    "baby",
    "sweet",
    "angel",
    "girl",
    "asmr",
    "audio",
    "video",
    "studio",
    "live",
    "chan",
    "sama",
    "sensei",
    "music",
    "voice",
    "sleep",
    "老师",
    "老師",
    "学姐",
    "學姐",
    "姐姐",
    "姊姊",
    "宝宝",
    "寶寶",
    "宝贝",
    "寶貝",
    "同学",
    "同學",
    "女仆",
    "女僕",
    "小猫",
    "小貓",
    "小姐姐",
    "日记",
    "日記",
    "助眠",
    "哄睡",
    "小屋",
    "音声",
    "音聲",
    "音声社",
    "音聲社",
    "工作室",
    "触发音",
    "觸發音",
}
_EXCLUDED_DIR_NAMES = {
    "tag-backup-organizer",
    "backup",
    "backups",
    "未整理",
    "重复待删",
    "重複待刪",
}
_DOMAIN_DIR_RE = re.compile(r"\.(?:org|com|net|cn|cc|me|tv|xyz|io)$", re.I)
_BRACKET_NOISE_HINT_RE = re.compile(
    r"(?:会限|會限|限定|触发音|觸發音|无损|無損|字幕|hires|hi_res|asmr|语音|語音|视频|視頻|"
    r"剧场|劇場|剧情|劇情|白巧|黑巧|白丝|黑丝|肉丝|银丝|旗袍|女仆|女僕|常服|泳装|兔女郎|"
    r"足音|足控|膝枕|按摩|哄睡|助眠|贴贴|貼貼|舔耳|掏耳|口腔音|丝足|絲足|无人声|無人聲|"
    r"上舰|舰长|艦長|充电|定制|回馈|回饋|养护|養護|手册|手冊|学妹|學妹|女友|"
    r"侍奉|调教|調教|骑乘|騎乘|双飞|雙飛|"
    r"無廣告|広告なし|崩坏|星穹铁道|胜利女神|碧蓝航线|绝区零|\bcos\b|cos(?=[0-9a-zA-Z\u4e00-\u9fff]))",
    re.I,
)
_TRAD_TO_SIMP_TABLE = str.maketrans(
    "淵銀烏絲禮車貓瑩葉織無來語會階愛戀聲聽夢風雲櫻蘭藝蘇寶兒師姊為與這個們對時間從開關點氣體覺邊裏裡親撫輕溫濕潤潔純廣錄視頻號萬樂歡獨異畫書學實專屬網線紅藍綠黃華國東曉陽陰靈雙單複雜檔補課試請說讀談讓誰變謝買賣貴費贈賞贊贏負財質購貨貧貪貼轉輪軟較載輝輩輯輸辦達違遠適選遺還邁郵鄰鄭釋針釣鈴鐵銅銘銷鎖鍋鍵鐘鏡長門閉問閒悶聞閨閣閱闊隊際陸陳險隨隱難霧靜響頁頂項順須預領頭顆題顏願類顧顯飛飯飲飾飽餅養餘館馬駐駕驗騎騙騷驚驟髮鬆鬧魚魯鮮鳴鳳鴨鴻鵝鶴鷹鹹麗麥麵黨齊齒齡龍龜",
    "渊银乌丝礼车猫莹叶织无来语会阶爱恋声听梦风云樱兰艺苏宝儿师姐为与这个们对时间从开关点气体觉边里里亲抚轻温湿润洁纯广录视频号万乐欢独异画书学实专属网线红蓝绿黄华国东晓阳阴灵双单复杂档补课试请说读谈让谁变谢买卖贵费赠赏赞赢负材质购货贫贪贴转轮软较载辉辈辑输办达违远适选遗还迈邮邻郑释针钓铃铁铜铭销锁锅键钟镜长门闭问闲闷闻闺阁阅阔队际陆陈险随隐难雾静响页顶项顺须预领头颗题颜愿类顾显飞饭饮饰饱饼养余馆马驻驾验骑骗骚惊骤发松闹鱼鲁鲜鸣凤鸭鸿鹅鹤鹰咸丽麦面党齐齿龄龙龟",
)
_RE_STUDIO_RE = re.compile(
    r"^(?:(?:asmr|record)[\s\-–—_·.|]+)*(.{1,60}?)[\s\-–—_·.|]+r_e_studio(?:$|[\s\-–—_·.|])",
    re.I,
)
_TRAILING_DASH_AUTHOR_RE = re.compile(r"[—–]{2,}\s*([^\s\-–—_·.|/\\\[\]【】()（）]{2,30})$")
_TRAILING_BRACKET_RE = re.compile(r"[\[【]\s*([^\]】]{2,50})\s*[\]】]\s*$")
_HEX_HASH_STEM_RE = re.compile(r"^[0-9a-f]{16,}(?:_raw)?$", re.I)
_UUID_STEM_RE = re.compile(r"^(?:copy_)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_VIDEO_TIMESTAMP_RE = re.compile(r"^video[_-]?\d{4}[-_]\d{2}[-_]\d{2}", re.I)
_SERIES_CHAPTER_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_ -]{2,40}?)[_\s\-]+(?:ch|ep|part)[_\s\-]*\d+", re.I)
_MONTH_DAY_RE = re.compile(r"^(?:\d{1,2}\.\d{1,2}|\d{1,2}月\d{1,2}日?|\d{4}(?:舰限|艦限))$")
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
    r"(?:^|[\s\n])(?:cv|作者|主播|声优|歌手|演唱|演播|画师|up主|artist|author)\s*[:：=]\s*#?([^\s#【\[\]|｜/]{1,40}(?:[ \t]+[^\s#【\[\]|｜/]{1,30})?)",
    re.I,
)
_CAPTION_HASHTAG_RE = re.compile(r"#([^\s#\[\]【】()（）/]{2,40})")
VALID_CONFLICT_POLICIES = {"skip", "rename", "dedupe"}
VALID_EXEC_CONFLICT_POLICIES = {"skip", "rename", "dedupe", "drop_source"}
VALID_VERIFY_MODES = {"sha256", "size"}
VALID_RULE_LAYOUTS = {"by_author", "by_channel", "flat", "skip", "peach_vault"}
VALID_RULE_RESOLVERS = (
    "pattern",
    "tag",
    "sidecar",
    "filename",
    "caption",
    "channel_default",
    "cluster",
)
MAX_CAPTION_LENGTH = 500
MAX_STORED_META_ENTRIES = 5000


def _as_bool_default(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in {"1", "true", "yes", "on"}:
            return True
        if low in {"0", "false", "no", "off"}:
            return False
        return default
    return bool(value)


def _sanitize_peach_source_tag(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    parts: List[str] = []
    for chunk in re.split(r"[/\\]+", raw):
        cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", chunk).strip(" .")
        if not cleaned or cleaned in {".", ".."}:
            continue
        cleaned = cleaned.replace("..", "_")
        if cleaned:
            parts.append(cleaned)
    return "_".join(parts)


def _is_path_within_root(path: str, root: str) -> bool:
    if not path or not root:
        return False
    norm_root = os.path.normcase(os.path.realpath(root))
    norm_path = os.path.normcase(os.path.realpath(path))
    try:
        return os.path.commonpath([norm_root, norm_path]) == norm_root
    except ValueError:
        return False


def _is_same_or_under_keys(path: str, root_keys: set) -> bool:
    if not path or not root_keys:
        return False
    norm_path = os.path.normcase(os.path.abspath(path))
    for root_key in root_keys:
        try:
            if os.path.commonpath([root_key, norm_path]) == root_key:
                return True
        except ValueError:
            continue
    return False


def _peach_companion_suffix(comp_name: str, orig_stem: str, fallback_suffix: str) -> str:
    if (
        orig_stem
        and len(comp_name) >= len(orig_stem)
        and comp_name[: len(orig_stem)].lower() == orig_stem.lower()
    ):
        return comp_name[len(orig_stem) :]
    return fallback_suffix


def normalize_media_rule(raw: dict) -> Optional[dict]:
    """Validate and normalize one reusable audio/video organizing rule."""
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or "").strip().lower()
    if kind not in ("audio", "video"):
        return None
    name = str(raw.get("name") or "").strip()
    raw_id = str(raw.get("id") or "").strip()
    if not raw_id:
        slug_base = re.sub(r"[^a-zA-Z0-9_-]+", "_", name).strip("_").lower()
        if not slug_base:
            slug_base = hashlib.sha1(f"{kind}:{name}".encode("utf-8")).hexdigest()[:8]
        raw_id = f"{kind}_{slug_base}"
    if not name:
        name = raw_id
    layout = str(raw.get("layout") or "by_author").strip().lower()
    if layout not in VALID_RULE_LAYOUTS:
        layout = "by_author"

    # sub_dir: None -> inherit global audio_dir/video_dir; "" -> root of target_root
    sub_dir_raw = raw.get("sub_dir")
    sub_dir: Optional[str] = None
    if sub_dir_raw is not None:
        sub_dir = str(sub_dir_raw).strip().strip("/\\")

    resolvers: List[str] = []
    if isinstance(raw.get("resolvers"), list):
        for r in raw["resolvers"]:
            r_clean = str(r or "").strip().lower()
            if r_clean in VALID_RULE_RESOLVERS and r_clean not in resolvers:
                resolvers.append(r_clean)

    write_audio_tags: Optional[bool] = None
    if kind == "audio" and "write_audio_tags" in raw and raw["write_audio_tags"] is not None:
        write_audio_tags = bool(raw["write_audio_tags"])

    fixed_author = str(raw.get("fixed_author") or "").strip()
    source_markers: List[str] = []
    if isinstance(raw.get("source_markers"), list):
        source_markers = [str(m).strip() for m in raw["source_markers"] if str(m).strip()]

    channels: List[str] = []
    raw_channels = raw.get("channels")
    if isinstance(raw_channels, str):
        raw_channels = [
            line.strip() for line in re.split(r"[\r\n,，]+", raw_channels) if line.strip()
        ]
    if isinstance(raw_channels, list):
        seen_cf = set()
        for ch in raw_channels:
            c = str(ch or "").strip()
            if c and c.casefold() not in seen_cf:
                seen_cf.add(c.casefold())
                channels.append(c)

    target_root = str(raw.get("target_root") or "").strip()
    pending_dir = str(raw.get("pending_dir") or "").strip()
    peach_source_tag = _sanitize_peach_source_tag(raw.get("peach_source_tag", ""))
    peach_clean_names = _as_bool_default(raw.get("peach_clean_names"), True)
    peach_include_images = _as_bool_default(raw.get("peach_include_images"), True)
    peach_by_author = _as_bool_default(raw.get("peach_by_author"), True)

    return {
        "id": raw_id,
        "name": name,
        "kind": kind,
        "layout": layout,
        "sub_dir": sub_dir,
        "resolvers": resolvers,
        "write_audio_tags": write_audio_tags,
        "fixed_author": fixed_author,
        "source_markers": source_markers,
        "channels": channels,
        "target_root": target_root,
        "pending_dir": pending_dir,
        "peach_source_tag": peach_source_tag,
        "peach_clean_names": peach_clean_names,
        "peach_include_images": peach_include_images,
        "peach_by_author": peach_by_author,
    }


def find_media_rule_channel_conflicts(rules: List[dict]) -> List[dict]:
    """Detect channels bound to more than one rule of the same media kind.

    Binding the same channel to an ``audio`` rule and a ``video`` rule is valid
    and does not conflict.
    """
    conflicts: List[dict] = []
    seen: Dict[Tuple[str, str], dict] = {}
    for rule in rules or []:
        if not isinstance(rule, dict):
            continue
        kind = str(rule.get("kind") or "").strip().lower()
        if kind not in ("audio", "video"):
            continue
        for ch in rule.get("channels") or []:
            key = _normalize(str(ch or "")).casefold()
            if not key:
                continue
            slot = (kind, key)
            if slot in seen:
                prev = seen[slot]
                conflicts.append(
                    {
                        "kind": kind,
                        "channel": str(ch),
                        "rule_a_id": prev.get("id", ""),
                        "rule_a_name": prev.get("name", prev.get("id", "")),
                        "rule_b_id": rule.get("id", ""),
                        "rule_b_name": rule.get("name", rule.get("id", "")),
                    }
                )
            else:
                seen[slot] = rule
    return conflicts


def normalize_channel_profile(raw: dict) -> Optional[dict]:
    """Validate and normalize one channel -> target_root + audio/video rule routing profile."""
    if not isinstance(raw, dict):
        return None
    name = str(raw.get("name") or "").strip()
    raw_id = str(raw.get("id") or "").strip()
    if not raw_id:
        slug_base = re.sub(r"[^a-zA-Z0-9_-]+", "_", name).strip("_").lower()
        if not slug_base:
            slug_base = hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]
        raw_id = f"profile_{slug_base}"
    if not name:
        name = raw_id

    channels: List[str] = []
    raw_channels = raw.get("channels")
    if isinstance(raw_channels, str):
        raw_channels = [line.strip() for line in re.split(r"[\r\n,，]+", raw_channels) if line.strip()]
    if isinstance(raw_channels, list):
        seen_cf = set()
        for ch in raw_channels:
            c = str(ch or "").strip()
            if c and c.casefold() not in seen_cf:
                seen_cf.add(c.casefold())
                channels.append(c)

    return {
        "id": raw_id,
        "name": name,
        "channels": channels,
        "target_root": str(raw.get("target_root") or "").strip(),
        "pending_dir": str(raw.get("pending_dir") or "").strip(),
        "audio_rule": str(raw.get("audio_rule") or "").strip(),
        "video_rule": str(raw.get("video_rule") or "").strip(),
    }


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
        self.extra_scan_dirs: List[str] = []
        self.cleanup_sidecar_info_json = True
        self.source_markers = list(DEFAULT_SOURCE_MARKERS)
        self.author_aliases: Dict[str, str] = {}
        self.channel_authors: Dict[str, str] = {}
        self.pattern_rules: Dict[str, str] = {}
        self.media_rules: List[dict] = []
        self.channel_profiles: List[dict] = []
        self.write_audio_tags = True
        self.fallback_move_on_tag_error = False
        self.conflict_policy = "skip"
        self.remote_mount_mode = False
        self.verify_target_mode = "sha256"
        self.mount_sentinel = ""
        self.auto_learn_aliases = True
        self.scan_library_roots = True
        self.scan_download_root = True
        self.auto_organize_enable = False
        self.auto_organize_interval_minutes = 60
        self.auto_organize_min_confidence = 0.95
        self.auto_organize_existing_only = True
        self.auto_backup_cleanup_enable = False
        self.auto_backup_retention_days = 7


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
    if isinstance(raw.get("extra_scan_dirs"), list):
        config.extra_scan_dirs = [
            str(d).strip() for d in raw["extra_scan_dirs"] if str(d).strip()
        ]
    config.cleanup_sidecar_info_json = bool(
        raw.get("cleanup_sidecar_info_json", config.cleanup_sidecar_info_json)
    )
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
    if isinstance(raw.get("pattern_rules"), dict):
        config.pattern_rules = {
            str(pattern): str(canonical)
            for pattern, canonical in raw["pattern_rules"].items()
            if pattern and canonical
        }
    if isinstance(raw.get("media_rules"), list):
        parsed_rules: List[dict] = []
        seen_rule_ids = set()
        for item in raw["media_rules"]:
            norm = normalize_media_rule(item)
            if norm and norm["id"] not in seen_rule_ids:
                seen_rule_ids.add(norm["id"])
                parsed_rules.append(norm)
        config.media_rules = parsed_rules
    if isinstance(raw.get("channel_profiles"), list):
        parsed_profiles: List[dict] = []
        seen_profile_ids = set()
        for item in raw["channel_profiles"]:
            norm = normalize_channel_profile(item)
            if norm and norm["id"] not in seen_profile_ids:
                seen_profile_ids.add(norm["id"])
                parsed_profiles.append(norm)
        config.channel_profiles = parsed_profiles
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
    config.auto_organize_enable = bool(
        raw.get("auto_organize_enable", config.auto_organize_enable)
    )
    if "auto_organize_interval_minutes" in raw:
        try:
            config.auto_organize_interval_minutes = max(
                5, min(int(raw["auto_organize_interval_minutes"]), 1440)
            )
        except (TypeError, ValueError):
            pass
    if "auto_organize_min_confidence" in raw:
        try:
            config.auto_organize_min_confidence = round(
                max(0.5, min(float(raw["auto_organize_min_confidence"]), 1.0)), 2
            )
        except (TypeError, ValueError):
            pass
    config.auto_organize_existing_only = bool(
        raw.get("auto_organize_existing_only", config.auto_organize_existing_only)
    )
    config.auto_backup_cleanup_enable = bool(
        raw.get("auto_backup_cleanup_enable", config.auto_backup_cleanup_enable)
    )
    if "auto_backup_retention_days" in raw:
        try:
            config.auto_backup_retention_days = max(
                1, min(int(raw["auto_backup_retention_days"]), 365)
            )
        except (TypeError, ValueError):
            pass
    return config


def _profile_peach_flags(config: OrganizeConfig, profile: dict) -> Tuple[bool, bool]:
    """Return ``(has_peach, has_non_peach_active)`` for a channel profile."""
    a_id = str(profile.get("audio_rule") or "").strip()
    v_id = str(profile.get("video_rule") or "").strip()
    a_rule = _find_media_rule(config, a_id, "audio") if a_id else None
    v_rule = _find_media_rule(config, v_id, "video") if v_id else None
    has_peach = (
        (a_rule is not None and a_rule.get("layout") == "peach_vault")
        or (v_rule is not None and v_rule.get("layout") == "peach_vault")
    )
    if not has_peach:
        return False, True
    has_non_peach_active = (
        (a_rule is not None and a_rule.get("layout") not in ("peach_vault", "skip"))
        or (v_rule is not None and v_rule.get("layout") not in ("peach_vault", "skip"))
    )
    return True, has_non_peach_active


def _peach_target_roots(config: OrganizeConfig) -> List[str]:
    """Return unique target roots referenced by ``peach_vault`` rules or profiles."""
    roots: List[str] = []
    seen = set()

    def _add(raw_root: str) -> None:
        clean = str(raw_root or "").strip()
        if not clean:
            return
        key = os.path.normcase(os.path.abspath(clean))
        if key not in seen:
            seen.add(key)
            roots.append(clean)

    for rule in config.media_rules or []:
        if isinstance(rule, dict) and rule.get("layout") == "peach_vault":
            _add(str(rule.get("target_root") or "").strip() or config.sync_root)

    for profile in config.channel_profiles or []:
        if not isinstance(profile, dict):
            continue
        has_peach, _ = _profile_peach_flags(config, profile)
        if has_peach:
            _add(str(profile.get("target_root") or "").strip() or config.sync_root)

    return roots


def _all_target_roots(config: OrganizeConfig, *, include_peach: bool = True) -> List[str]:
    """Return unique non-empty target root paths across global sync_root, media rules and profiles."""
    roots: List[str] = []
    seen = set()
    candidates: List[str] = [config.sync_root]
    for r in config.media_rules or []:
        if not isinstance(r, dict):
            continue
        if not include_peach and r.get("layout") == "peach_vault":
            continue
        candidates.append(str(r.get("target_root") or "").strip())
    for p in config.channel_profiles or []:
        if not isinstance(p, dict):
            continue
        if not include_peach:
            has_peach, has_non_peach_active = _profile_peach_flags(config, p)
            if has_peach and not has_non_peach_active:
                continue
        candidates.append(str(p.get("target_root") or "").strip())
    for candidate in candidates:
        clean = str(candidate or "").strip()
        if not clean:
            continue
        key = os.path.normcase(os.path.abspath(clean))
        if key not in seen:
            seen.add(key)
            roots.append(clean)
    return roots


def _has_any_target_root(config: OrganizeConfig) -> bool:
    """Return True if global sync_root or any channel profile specifies a target_root."""
    return bool(_all_target_roots(config))


def _find_media_rule(
    config: OrganizeConfig, rule_id: str, kind: str
) -> Optional[dict]:
    """Find a configured audio/video rule by ID and media kind."""
    clean_id = str(rule_id or "").strip()
    if not clean_id:
        return None
    for rule in config.media_rules or []:
        if (
            isinstance(rule, dict)
            and rule.get("id") == clean_id
            and rule.get("kind") == kind
        ):
            return rule
    return None


def _target_root_sub_dirs(config: OrganizeConfig, target_root: str) -> List[str]:
    """Collect sub_dirs used for author libraries under a specific ``target_root``."""
    sub_dirs: List[str] = []
    seen = set()

    def _add(val: Optional[str]) -> None:
        if val is None:
            return
        clean = str(val).strip().strip("/\\")
        if clean not in seen:
            seen.add(clean)
            sub_dirs.append(clean)

    target_key = os.path.normcase(os.path.abspath(target_root)) if target_root else ""
    sync_key = (
        os.path.normcase(os.path.abspath(config.sync_root)) if config.sync_root else ""
    )

    saw_peach_only = False
    saw_non_peach = False

    if target_key and target_key == sync_key:
        saw_non_peach = True
        _add(config.audio_dir)
        _add(config.video_dir)

    for rule in config.media_rules or []:
        if not isinstance(rule, dict):
            continue
        r_root = str(rule.get("target_root") or "").strip() or (
            config.sync_root if rule.get("channels") else ""
        )
        if not r_root:
            continue
        if os.path.normcase(os.path.abspath(r_root)) != target_key:
            continue
        layout = rule.get("layout", "by_author")
        if layout == "peach_vault":
            saw_peach_only = True
            continue
        saw_non_peach = True
        if layout == "by_author":
            default_dir = config.audio_dir if rule.get("kind") == "audio" else config.video_dir
            _add(rule["sub_dir"] if rule.get("sub_dir") is not None else default_dir)

    for profile in config.channel_profiles or []:
        if not isinstance(profile, dict):
            continue
        p_root = str(profile.get("target_root") or "").strip() or config.sync_root
        if not p_root:
            continue
        if os.path.normcase(os.path.abspath(p_root)) != target_key:
            continue
        has_peach, _ = _profile_peach_flags(config, profile)
        for kind, rule_key, default_dir in (
            ("audio", "audio_rule", config.audio_dir),
            ("video", "video_rule", config.video_dir),
        ):
            rule_id = str(profile.get(rule_key, "") or "").strip()
            rule = _find_media_rule(config, rule_id, kind) if rule_id else None
            if rule is not None and rule.get("layout") == "peach_vault":
                saw_peach_only = True
                continue
            if rule is None:
                if has_peach and not rule_id:
                    continue
                saw_non_peach = True
                _add(default_dir)
            else:
                saw_non_peach = True
                if rule.get("layout", "by_author") == "by_author":
                    _add(rule["sub_dir"] if rule.get("sub_dir") is not None else default_dir)

    if not sub_dirs and not (saw_peach_only and not saw_non_peach):
        _add(config.audio_dir)
        _add(config.video_dir)
    return sub_dirs


def _is_wildcard_pattern(pattern: str) -> bool:
    return any(ch in pattern for ch in ("*", "?", "["))


def _match_channel_pattern(pattern: str, candidate: str) -> bool:
    pat = _normalize(pattern).casefold()
    cand = _normalize(candidate).casefold()
    if not pat:
        return False
    if _is_wildcard_pattern(pat):
        if pat == "*":
            return True
        return bool(cand) and fnmatch.fnmatchcase(cand, pat)
    return bool(cand) and cand == pat


def _match_channel_profile(
    config: OrganizeConfig, channel_folder: str, chat_title: str = ""
) -> Optional[dict]:
    """Match a channel folder / chat title against configured channel profiles.

    Exact channel matches always take priority over wildcard patterns (e.g. ``*``),
    preserving declaration order within each tier.
    """
    profiles = config.channel_profiles or []
    if not profiles:
        return None
    candidates = [c for c in (channel_folder, chat_title) if _normalize(c)]

    # Pass 1: exact matches
    for profile in profiles:
        if not isinstance(profile, dict):
            continue
        for pat in profile.get("channels") or []:
            if not pat or _is_wildcard_pattern(pat):
                continue
            if any(_match_channel_pattern(pat, cand) for cand in candidates):
                return profile

    # Pass 2: wildcard matches
    for profile in profiles:
        if not isinstance(profile, dict):
            continue
        for pat in profile.get("channels") or []:
            if not pat or not _is_wildcard_pattern(pat):
                continue
            if pat.strip() == "*" or any(
                _match_channel_pattern(pat, cand) for cand in candidates
            ):
                return profile

    return None


def _match_media_rule(
    config: OrganizeConfig,
    channel_folder: str,
    chat_title: str,
    kind: str,
) -> Optional[dict]:
    """Match a channel directly against media_rules of the given kind.

    Exact channel matches take priority over wildcard patterns (e.g. ``*``),
    preserving declaration order within each tier.
    """
    rules = [
        r
        for r in (config.media_rules or [])
        if isinstance(r, dict) and r.get("kind") == kind and (r.get("channels") or [])
    ]
    if not rules:
        return None
    candidates = [c for c in (channel_folder, chat_title) if _normalize(c)]

    # Pass 1: exact matches
    for rule in rules:
        for pat in rule.get("channels") or []:
            if not pat or _is_wildcard_pattern(pat):
                continue
            if any(_match_channel_pattern(pat, cand) for cand in candidates):
                return rule

    # Pass 2: wildcard matches
    for rule in rules:
        for pat in rule.get("channels") or []:
            if not pat or not _is_wildcard_pattern(pat):
                continue
            if pat.strip() == "*" or any(
                _match_channel_pattern(pat, cand) for cand in candidates
            ):
                return rule

    return None


def _effective_rule_context(
    config: OrganizeConfig,
    channel_folder: str,
    chat_title: str,
    kind: str,
) -> dict:
    """Resolve effective target_root, layout, sub_dir, resolvers, and tag policy for an item."""
    direct_rule = _match_media_rule(config, channel_folder, chat_title, kind)
    profile = (
        None
        if direct_rule is not None
        else _match_channel_profile(config, channel_folder, chat_title)
    )
    if direct_rule is not None:
        rule: Optional[dict] = direct_rule
        target_root = str(direct_rule.get("target_root") or "").strip() or config.sync_root
        pending_dir = str(direct_rule.get("pending_dir") or "").strip() or config.pending_dir
    else:
        target_root = (
            str(profile.get("target_root") or "").strip() if profile else ""
        ) or config.sync_root
        pending_dir = (
            str(profile.get("pending_dir") or "").strip() if profile else ""
        ) or config.pending_dir
        rule_id = (
            str(profile.get("audio_rule" if kind == "audio" else "video_rule") or "").strip()
            if profile
            else ""
        )
        rule = _find_media_rule(config, rule_id, kind) if rule_id else None

    default_sub = config.audio_dir if kind == "audio" else config.video_dir
    layout = str(rule.get("layout") or "by_author") if rule else "by_author"
    if layout not in VALID_RULE_LAYOUTS:
        layout = "by_author"
    sub_dir = (
        rule["sub_dir"]
        if (rule is not None and rule.get("sub_dir") is not None)
        else default_sub
    )
    resolvers = (
        list(rule["resolvers"])
        if (rule is not None and rule.get("resolvers"))
        else list(VALID_RULE_RESOLVERS)
    )
    if kind == "audio":
        write_audio_tags = (
            bool(rule["write_audio_tags"])
            if (rule is not None and rule.get("write_audio_tags") is not None)
            else bool(config.write_audio_tags)
        )
    else:
        write_audio_tags = False

    fixed_author = str(rule.get("fixed_author") or "").strip() if rule else ""
    markers = list(config.source_markers or [])
    if rule and rule.get("source_markers"):
        for marker in rule["source_markers"]:
            if marker and marker not in markers:
                markers.append(marker)

    resolved_profile_id = (
        str(profile.get("id") or "")
        if profile
        else (str(direct_rule.get("id") or "") if direct_rule else "")
    )
    resolved_profile_name = (
        str(profile.get("name") or "")
        if profile
        else (str(direct_rule.get("name") or "") if direct_rule else "")
    )

    return {
        "profile_id": resolved_profile_id,
        "profile_name": resolved_profile_name,
        "rule_id": str(rule.get("id") or "") if rule else "",
        "rule_name": str(rule.get("name") or "") if rule else "",
        "layout": layout,
        "target_root": target_root,
        "pending_dir": pending_dir,
        "sub_dir": sub_dir,
        "resolvers": resolvers,
        "write_audio_tags": write_audio_tags,
        "fixed_author": fixed_author,
        "source_markers": markers,
        "peach_source_tag": _sanitize_peach_source_tag(rule.get("peach_source_tag", ""))
        if rule
        else "",
        "peach_clean_names": _as_bool_default(rule.get("peach_clean_names"), True)
        if rule
        else True,
        "peach_include_images": _as_bool_default(rule.get("peach_include_images"), True)
        if rule
        else True,
        "peach_by_author": _as_bool_default(rule.get("peach_by_author"), True)
        if rule
        else True,
    }


def list_available_channels(
    config: Optional[OrganizeConfig] = None,
    configured_channels: Optional[List[str]] = None,
) -> List[str]:
    """Collect discoverable channel folder names for UI profile binding."""
    config = config or _config
    found: Dict[str, str] = {}

    def _add(name: str) -> None:
        clean = str(name or "").strip()
        if not clean or clean.startswith(".") or _is_wildcard_pattern(clean):
            return
        found.setdefault(clean.casefold(), clean)

    for ch in configured_channels or []:
        _add(ch)

    if config.download_root and os.path.isdir(config.download_root):
        try:
            for name in sorted(os.listdir(config.download_root)):
                if not name.startswith(".") and os.path.isdir(
                    os.path.join(config.download_root, name)
                ):
                    _add(name)
        except OSError:
            pass

    for extra in config.extra_scan_dirs or []:
        if not extra or not os.path.isdir(extra):
            continue
        base = os.path.basename(os.path.abspath(extra))
        if base:
            _add(base)
        try:
            for name in sorted(os.listdir(extra)):
                if not name.startswith(".") and os.path.isdir(os.path.join(extra, name)):
                    _add(name)
        except OSError:
            pass

    with _plan_lock:
        for entry in _plan_entries:
            _add(entry.get("channel_folder", ""))
            _add(entry.get("chat_title", ""))

    saved_rules = _load_rules(config)
    for mapping in (config.channel_authors or {}, saved_rules.get("channel_authors", {})):
        for ch in mapping.keys():
            _add(ch)

    for rule in config.media_rules or []:
        if isinstance(rule, dict):
            for ch in rule.get("channels") or []:
                _add(ch)

    for profile in config.channel_profiles or []:
        if isinstance(profile, dict):
            for ch in profile.get("channels") or []:
                _add(ch)

    return sorted(found.values(), key=lambda v: v.casefold())


class _AuthorIndex:
    """Canonical author names, learned alias mappings, channel defaults, and regex rules."""

    def __init__(self):
        self.canonical: Dict[str, str] = {}
        self.sc_canonical: Dict[str, str] = {}
        self.aliases: Dict[str, str] = {}
        self.sc_aliases: Dict[str, str] = {}
        self.channel_authors: Dict[str, str] = {}
        self.pattern_rules: List[Tuple[re.Pattern, str, str]] = []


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
_scheduler_lock = threading.RLock()
_scheduler_stop = threading.Event()
_scheduler_thread: Optional[threading.Thread] = None


def _empty_scheduler_state() -> dict:
    return {
        "scheduler_active": False,
        "running": False,
        "last_run_at": 0.0,
        "last_organize_at": 0.0,
        "last_cleanup_at": 0.0,
        "last_ok": True,
        "last_message": "",
        "last_organized": 0,
        "last_held_for_review": 0,
        "last_cleaned_batches": 0,
        "last_freed_size": "0 B",
    }


_scheduler_state: dict = _empty_scheduler_state()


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
    global _plan_entries, _plan_generated_at, _plan_dirty, _exec_state, _scheduler_state
    with _plan_lock:
        _pending_sources.clear()
        _plan_entries = []
        _plan_generated_at = 0.0
        _plan_dirty = True
    with _exec_lock:
        _exec_state = _empty_exec_state()
    with _scheduler_lock:
        was_active = _scheduler_state.get("scheduler_active", False)
        _scheduler_state = _empty_scheduler_state()
        _scheduler_state["scheduler_active"] = was_active


def enqueue_downloaded_file(
    file_path: str, chat_title: str = "", caption: str = ""
) -> None:
    """Remember a freshly downloaded file and optional message caption for planning."""
    if not file_path:
        return
    source = os.path.abspath(file_path)
    if _is_image_file(source):
        channel_folder = _channel_folder(_config, source, chat_title)
        ctx = _effective_rule_context(_config, channel_folder, chat_title, "video")
        if ctx["layout"] != "peach_vault" or not ctx.get("peach_include_images", True):
            return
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


def _sc_fold(text: str) -> str:
    """Normalize text and fold common Traditional Chinese characters to Simplified."""
    return _normalize(text).translate(_TRAD_TO_SIMP_TABLE).casefold()


def _strip_source_markers(value: str, markers: List[str]) -> str:
    value = _normalize(value)
    for marker in markers or []:
        if marker:
            value = re.sub(re.escape(marker), " ", value, flags=re.I)
    # Only strip the Telegram handle itself (e.g. TG@ASMRLNGC-pitiful -> pitiful),
    # never consume the author name following a hyphen or underscore.
    value = re.sub(r"(?:^|[\s\-–—_·.|])tg@[A-Za-z0-9_]+(?:[\-_·.|]+)?", " ", value, flags=re.I)
    value = re.sub(r"\bkongque\.org\b", " ", value, flags=re.I)
    value = re.sub(r"(?:^|[\s_])#(?:RPLAY|FC2|中文音[声聲]|口腔音|asmr)\b", " ", value, flags=re.I)
    return re.sub(r"\s+", " ", value).strip(" -_·.|")


def clean_author(value: str, markers: List[str]) -> str:
    """Remove source markers and normalize an author candidate."""
    value = _strip_source_markers(value, markers)
    value = re.sub(r"[\[\]【】()（）]", " ", value)
    return re.sub(r"\s+", " ", value).strip(" -_·.|#")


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
    folded = _sc_fold(value)
    if (
        lowered in _INVALID_AUTHORS
        or lowered in _NOISE_TAGS
        or folded in _NOISE_TAGS
    ):
        return False
    if (
        _NUMBER_RE.match(value)
        or _DATE_RE.match(value)
        or _MONTH_DAY_RE.match(value)
        or _QUALITY_RE.match(value)
    ):
        return False
    if (
        _URL_RE.match(value)
        or _EPISODE_RE.match(value)
        or _RECORD_RE.match(value)
        or _HEX_HASH_STEM_RE.match(value)
        or _UUID_STEM_RE.match(value)
        or _VIDEO_TIMESTAMP_RE.match(value)
    ):
        return False
    if _DOMAIN_DIR_RE.search(value) or re.match(r"^tg@", value, re.I):
        return False
    return len(value) <= 80


def _is_excluded_author_dir(name: str, config: OrganizeConfig) -> bool:
    """Return True if a library subdirectory is a system/temp/watermark folder, not an author."""
    raw = (name or "").strip()
    if not raw or raw.startswith(".") or raw.startswith("_"):
        return True
    lowered = _normalize(raw).casefold()
    folded = _sc_fold(raw)
    if (
        lowered in _EXCLUDED_DIR_NAMES
        or lowered in _PEACH_EXCLUDED_DIR_NAMES
        or folded in _PEACH_EXCLUDED_DIR_NAMES
        or lowered in _INVALID_AUTHORS
        or lowered in _NOISE_TAGS
        or folded in _NOISE_TAGS
    ):
        return True
    if config.pending_dir and lowered == _normalize(config.pending_dir).casefold():
        return True
    if re.match(r"^tg@", raw, re.I) or _DOMAIN_DIR_RE.search(raw):
        return True
    if "(待确认" in raw or "（待确认" in raw or "(待確認" in raw or "（待確認" in raw:
        return True
    return False


def _derive_compound_aliases(canonical_name: str) -> List[str]:
    """Extract unambiguous script/parenthetical sub-aliases from compound folder names.

    Examples::
        ``阿软Aruan`` -> ``['阿软', 'Aruan']``
        ``真妲(灰妲)`` -> ``['真妲', '灰妲']``
        ``露姆ルム`` -> ``['露姆', 'ルム']``
    """
    norm = _normalize(canonical_name)
    if not norm:
        return []
    raw_parts: List[str] = []
    # 1) Parenthetical aliases: 真妲(灰妲) -> 真妲, 灰妲
    paren_match = re.match(r"^(.+?)\s*[(（]([^)）]{2,30})[)）]\s*$", norm)
    if paren_match:
        raw_parts.extend([paren_match.group(1).strip(), paren_match.group(2).strip()])

    # 2) Script boundary split: CJK Han / Kana / Hangul / Latin-alphanumeric
    segments = re.findall(
        r"[\u4e00-\u9fff]+|[\u3040-\u30ff]+|[\uac00-\ud7af]+|[A-Za-z][A-Za-z0-9]*",
        norm,
    )
    if len(segments) >= 2:
        raw_parts.extend(segments)

    derived: List[str] = []
    seen = {norm.casefold()}
    for part in raw_parts:
        clean = part.strip(" -_·.|")
        if not clean:
            continue
        key = clean.casefold()
        if key in seen or key in _GENERIC_COMPOUND_STOPWORDS or _sc_fold(clean) in _GENERIC_COMPOUND_STOPWORDS:
            continue
        is_latin = bool(re.fullmatch(r"[A-Za-z0-9]+", clean))
        if is_latin and len(clean) < 3:
            continue
        if not is_latin and len(clean) < 2:
            continue
        if not _is_valid_author(clean):
            continue
        seen.add(key)
        derived.append(clean)
    return derived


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
        updated = re.sub(
            r"^(?:ku100|3dio)(?:[\s\-–—_·.|]+|(?=[\u4e00-\u9fff]))",
            "",
            current,
            count=1,
            flags=re.I,
        ).strip(" -_·.|")
        if updated != current and updated:
            current = updated
            continue
        bracket = _LEADING_BRACKET_RE.match(current)
        if bracket:
            inner = clean_author(bracket.group(1), markers)
            rest = current[bracket.end() :].strip(" -_·.|")
            if rest and (not _is_valid_author(inner) or _BRACKET_NOISE_HINT_RE.search(inner)):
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
    """Map an extracted candidate to canonical/alias if known (including Trad/Simp fold)."""
    key = _normalize(candidate).casefold()
    if key in index.canonical:
        return index.canonical[key], 1.0, "匹配已有作者目录"
    if key in index.aliases:
        return index.aliases[key], 0.95, "命中作者别名"
    sc_key = _sc_fold(candidate)
    if sc_key in index.sc_canonical:
        return index.sc_canonical[sc_key], 0.98, "繁简归一化匹配已有作者目录"
    if sc_key in index.sc_aliases:
        return index.sc_aliases[sc_key], 0.95, "繁简归一化命中作者别名"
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


def _is_image_file(path: str) -> bool:
    return _file_extension(path) in IMAGE_EXTENSIONS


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
    rules: Dict[str, Dict[str, str]] = {
        "author_aliases": {},
        "channel_authors": {},
        "pattern_rules": {},
    }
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
    for section in ("author_aliases", "channel_authors", "pattern_rules"):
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


def _build_author_index(
    config: OrganizeConfig,
    *,
    target_root: Optional[str] = None,
    sub_dirs: Optional[List[str]] = None,
) -> _AuthorIndex:
    index = _AuthorIndex()
    effective_root = target_root if target_root is not None else config.sync_root
    effective_subs = (
        list(sub_dirs)
        if sub_dirs is not None
        else ([config.audio_dir, config.video_dir])
    )
    roots = (
        [
            os.path.join(effective_root, sub) if sub else effective_root
            for sub in effective_subs
        ]
        if effective_root
        else []
    )

    for root in roots:
        if not os.path.isdir(root):
            continue
        for name in sorted(os.listdir(root)):
            if _is_excluded_author_dir(name, config):
                continue
            if os.path.isdir(os.path.join(root, name)):
                norm_key = _normalize(name).casefold()
                index.canonical.setdefault(norm_key, name)
                index.sc_canonical.setdefault(_sc_fold(name), name)

    # Derive unambiguous sub-aliases from compound directory names (e.g. 阿软Aruan -> 阿软, Aruan).
    compound_counts: Dict[str, List[str]] = {}
    for canonical in index.canonical.values():
        for sub in _derive_compound_aliases(canonical):
            sub_key = _normalize(sub).casefold()
            if sub_key in index.canonical:
                continue
            targets = compound_counts.setdefault(sub_key, [])
            if canonical not in targets:
                targets.append(canonical)
    for sub_key, targets in compound_counts.items():
        if len(targets) == 1:
            index.aliases.setdefault(sub_key, targets[0])
            index.sc_aliases.setdefault(_sc_fold(sub_key), targets[0])

    saved_rules = _load_rules(config)
    merged_aliases = dict(config.author_aliases or {})
    merged_aliases.update(saved_rules.get("author_aliases", {}))
    for alias, canonical in merged_aliases.items():
        alias_key = _normalize(alias).casefold()
        canonical_name = _normalize(canonical)
        if alias_key and canonical_name:
            index.aliases[alias_key] = canonical_name
            index.sc_aliases[_sc_fold(alias)] = canonical_name

    merged_channels = dict(config.channel_authors or {})
    merged_channels.update(saved_rules.get("channel_authors", {}))
    for channel, canonical in merged_channels.items():
        channel_key = _normalize(channel).casefold()
        canonical_name = _normalize(canonical)
        if channel_key and canonical_name:
            index.channel_authors[channel_key] = canonical_name

    merged_patterns = dict(config.pattern_rules or {})
    merged_patterns.update(saved_rules.get("pattern_rules", {}))
    for raw_pattern, canonical in merged_patterns.items():
        canonical_name = _normalize(canonical)
        if not raw_pattern or not canonical_name:
            continue
        try:
            compiled = re.compile(raw_pattern, re.I)
            index.pattern_rules.append((compiled, raw_pattern, canonical_name))
        except re.error as exc:
            logger.warning("Invalid organize pattern_rule %r: %s", raw_pattern, exc)

    if config.auto_learn_aliases and not config.remote_mount_mode and MutagenFile is not None:
        _learn_aliases_from_directories(
            config, index, target_root=effective_root, sub_dirs=effective_subs
        )
    return index


def _known_authors(config: OrganizeConfig, entries: List[dict]) -> List[str]:
    """Collect sorted canonical author names from library dirs, rules, and plan."""
    known: Dict[str, str] = {}
    for target_root in _all_target_roots(config, include_peach=False):
        for sub_dir in _target_root_sub_dirs(config, target_root):
            root = os.path.join(target_root, sub_dir) if sub_dir else target_root
            if not os.path.isdir(root):
                continue
            for name in sorted(os.listdir(root)):
                if not _is_excluded_author_dir(name, config) and os.path.isdir(
                    os.path.join(root, name)
                ):
                    known.setdefault(_normalize(name).casefold(), name)

    saved_rules = _load_rules(config)
    for mapping in (
        config.author_aliases or {},
        config.channel_authors or {},
        config.pattern_rules or {},
        saved_rules.get("author_aliases", {}),
        saved_rules.get("channel_authors", {}),
        saved_rules.get("pattern_rules", {}),
    ):
        for canonical in mapping.values():
            name = _normalize(canonical)
            if name:
                known.setdefault(name.casefold(), name)

    for rule in config.media_rules or []:
        if isinstance(rule, dict):
            fixed = _normalize(rule.get("fixed_author", ""))
            if fixed:
                known.setdefault(fixed.casefold(), fixed)

    for entry in entries:
        author = _normalize(entry.get("author", ""))
        if author:
            known.setdefault(author.casefold(), author)

    return sorted(known.values(), key=lambda value: value.casefold())


_learned_dir_alias_cache: Dict[str, Tuple[float, List[str]]] = {}


def _learn_aliases_from_directories(
    config: OrganizeConfig,
    index: _AuthorIndex,
    *,
    target_root: Optional[str] = None,
    sub_dirs: Optional[List[str]] = None,
) -> None:
    """Learn alias -> canonical pairs from already classified author folders."""
    effective_root = target_root if target_root is not None else config.sync_root
    if not effective_root:
        return
    effective_subs = (
        list(sub_dirs)
        if sub_dirs is not None
        else [config.audio_dir, config.video_dir]
    )
    roots = [
        os.path.join(effective_root, sub) if sub else effective_root
        for sub in effective_subs
    ]
    for root in roots:
        if not os.path.isdir(root):
            continue
        for canonical in list(index.canonical.values()):
            author_dir = os.path.join(root, canonical)
            if not os.path.isdir(author_dir):
                continue
            try:
                dir_mtime = os.path.getmtime(author_dir)
            except OSError:
                continue
            cached = _learned_dir_alias_cache.get(author_dir)
            if cached is not None and cached[0] == dir_mtime:
                for candidate in cached[1]:
                    if candidate.casefold() != canonical.casefold():
                        index.aliases.setdefault(candidate.casefold(), canonical)
                continue
            learned = 0
            dir_candidates: List[str] = []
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
                    dir_candidates.append(candidate)
                    index.aliases.setdefault(candidate.casefold(), canonical)
            _learned_dir_alias_cache[author_dir] = (dir_mtime, dir_candidates)


def _resolve_audio_author(
    tags: Dict[str, str], index: _AuthorIndex, markers: List[str]
) -> Tuple[str, float, str]:
    candidates = _audio_author_candidates(tags, markers)
    for candidate in candidates:
        resolved, conf, reason = _resolve_canonical(candidate, index, 0.8, "使用标签作者")
        if conf >= 0.95:
            return resolved, conf, reason
    if candidates:
        return candidates[0], 0.8, "使用标签作者"
    return "", 0.0, "标签中没有可用作者"


def _get_author_lookup(
    index: _AuthorIndex,
) -> List[Tuple[str, str, str, bool, str, float, str]]:
    """Build and cache sorted (norm, norm_cf, folded, is_latin, canonical, conf, reason) entries."""
    sig = (len(index.canonical), len(index.aliases))
    cached = getattr(index, "_lookup_cache", None)
    if cached is not None and cached[0] == sig:
        return cached[1]
    lookup: List[Tuple[str, str, str, bool, str, float, str]] = []
    for canonical in index.canonical.values():
        norm_c = _normalize(canonical)
        if norm_c:
            lookup.append(
                (
                    norm_c,
                    norm_c.casefold(),
                    _sc_fold(canonical),
                    bool(re.fullmatch(r"[A-Za-z0-9]+", norm_c)),
                    canonical,
                    1.0,
                    "匹配已有作者目录",
                )
            )
    for alias_key, canonical in index.aliases.items():
        if alias_key and alias_key not in index.canonical:
            lookup.append(
                (
                    alias_key,
                    alias_key.casefold(),
                    _sc_fold(alias_key),
                    bool(re.fullmatch(r"[A-Za-z0-9]+", alias_key)),
                    canonical,
                    0.95,
                    "文件名命中作者别名",
                )
            )
    # Match longer names first so short names do not shadow longer ones.
    lookup.sort(key=lambda item: (len(item[0]), item[5]), reverse=True)
    setattr(index, "_lookup_cache", (sig, lookup))
    return lookup


def _match_existing_author(
    stem: str, index: _AuthorIndex
) -> Optional[Tuple[str, float, str]]:
    normalized_stem = _normalize(stem).lstrip("#")
    if not normalized_stem:
        return None
    norm_stem_cf = normalized_stem.casefold()
    folded_stem = _sc_fold(normalized_stem)

    lookup = _get_author_lookup(index)
    for pattern_text, pattern_cf, folded_pat, is_latin_only, canonical, confidence, reason in lookup:
        for target_stem, target_cf, pat, pat_cf in (
            (normalized_stem, norm_stem_cf, pattern_text, pattern_cf),
            (folded_stem, folded_stem, folded_pat, folded_pat),
        ):
            # Fast C-level substring check skips 99.8% of non-matching authors
            # without touching regex compilation / Python's 512-entry re cache.
            if not pat_cf or pat_cf not in target_cf:
                continue
            name = re.escape(pat)
            # 1) Start of stem (also supports Author25_9_25 date suffix and natural script boundaries)
            if target_cf.startswith(pat_cf):
                if re.match(
                    name + r"(?:$|[\s\-–—_·.|\[【(（]|\d{2,4}[_\-.]\d{1,2})",
                    target_stem,
                    re.I,
                ):
                    return canonical, confidence, reason
                if not is_latin_only and len(pat) >= 2:
                    # CJK author followed by Latin/digit/Chinese month (e.g. 阮糖honey, 阮糖8月, 阮糖九月, 周童潼ASMR)
                    if re.match(
                        name + r"(?:[A-Za-z0-9]|[一二三四五六七八九十]+月)",
                        target_stem,
                        re.I,
                    ):
                        return canonical, confidence, reason
                    # 3+ char CJK author directly at start of stem (e.g. 兔儿星黑色qq服, 二见原莉莉子妈妈剧情)
                    if len(pat) >= 3:
                        return canonical, confidence, reason
                elif is_latin_only and len(pat) >= 3:
                    # Latin author immediately followed by CJK title (e.g. Angel闭上眼睛...)
                    if re.match(name + r"[\u4e00-\u9fff]", target_stem, re.I):
                        return canonical, confidence, reason
            # 2) Inside brackets (exact or prefix like 【黑銀夜烏_Karasu_Ch_】)
            if re.search(
                r"[\[【(（]\s*" + name + r"(?:[\s_／/|]|[\]】)）])",
                target_stem,
                re.I,
            ):
                return canonical, confidence, reason
            # 3) Trailing author after separator (e.g. 兔女郎——轩子, ... 露姆ルム)
            if target_cf.endswith(pat_cf) and re.search(
                r"[\s\-–—_·.|]" + name + r"$", target_stem, re.I
            ):
                return canonical, confidence, reason
            # 4) Mid-string bounded token (require >=2 CJK or >=3 Latin to avoid false positives)
            if (is_latin_only and len(pat) >= 3) or (not is_latin_only and len(pat) >= 2):
                if re.search(
                    r"(?:^|[\s\-–—_·.|#\[【(（:：《])" + name + r"(?:$|[\s\-–—_·.|\]】)）:：《》])",
                    target_stem,
                    re.I,
                ):
                    return canonical, confidence, reason
    return None


def _resolve_filename_author(
    path: str, index: _AuthorIndex, markers: List[str]
) -> Tuple[str, float, str]:
    filename = os.path.basename(path)
    raw_stem = os.path.splitext(filename)[0]

    # 0) Explicit user-defined regex pattern rules (highest priority for style templates).
    for compiled, _, canonical in index.pattern_rules:
        if compiled.search(filename) or compiled.search(raw_stem):
            return _resolve_canonical(canonical, index, 0.95, "命中命名模板规则")

    # Keep brackets while parsing: they carry the author marker structure.
    stem = _strip_source_markers(raw_stem, markers)
    cleaned_stem = _strip_leading_noise(stem, markers)

    # 1) Existing canonical authors / aliases anywhere in filename.
    # Strip studio watermark token (R_E_STUDIO) before existing-author lookup so
    # an author folder like "ASMR R" never matches the "ASMR R_" prefix of "ASMR R_E_STUDIO".
    for probe in (stem, cleaned_stem):
        probe_no_studio = re.sub(r"(?:^|[\s\-–—_·.|])r_e_studio(?:$|[\s\-–—_·.|])", " ", probe, flags=re.I).strip(" -_·.|")
        matched = _match_existing_author(probe_no_studio or probe, index)
        if matched:
            return matched

    # 2) R_E_STUDIO template: "ASMR <Author> R_E_STUDIO <Title>" or "Record <Author> R_E_STUDIO ..."
    for probe in (cleaned_stem, stem):
        re_studio = _RE_STUDIO_RE.match(probe)
        if re_studio:
            raw_cand = re.sub(
                r"(?:^|[\s\-_]+)(?:record|asmr)(?:$|[\s\-_]+)",
                " ",
                re_studio.group(1),
                flags=re.I,
            )
            raw_cand = _LEADING_INDEX_RE.sub("", raw_cand.strip(), count=1)
            raw_cand = re.sub(r"[\s\-_]+asmr$", "", raw_cand.strip(), flags=re.I)
            candidate = clean_author(raw_cand, markers)
            if (
                _is_valid_author(candidate)
                and len(candidate) <= 25
                and not re.search(r"[,，。！？!?]", candidate)
            ):
                return _resolve_canonical(candidate, index, 0.9, "命中 R_E_STUDIO 模板")

    # 3) Trailing "——Author" (e.g. "兔女郎&耳边禁区——轩子")
    trailing_dash = _TRAILING_DASH_AUTHOR_RE.search(stem)
    if trailing_dash:
        candidate = clean_author(trailing_dash.group(1), markers)
        if _is_valid_author(candidate):
            return _resolve_canonical(candidate, index, 0.8, "文件名末尾破折号作者")

    # 4) Trailing bracket "【Author】" or "【Author／Group】" (when not a noise/title tag)
    trailing_br = _TRAILING_BRACKET_RE.search(stem)
    if trailing_br and trailing_br.start() > 0:
        inner_raw = trailing_br.group(1)
        prefix_before = stem[: trailing_br.start()].strip(" -_·.|")
        looks_like_title_bracket = (
            bool(_BRACKET_NOISE_HINT_RE.search(inner_raw))
            or (
                bool(prefix_before)
                and " " not in prefix_before
                and len(prefix_before) <= 20
                and len(inner_raw) > len(prefix_before)
            )
            or (len(inner_raw) >= 10 and bool(re.search(r"[\u4e00-\u9fff]", inner_raw)))
        )
        if not looks_like_title_bracket:
            first_part = re.split(r"[／/|]", inner_raw)[0]
            candidate = clean_author(first_part, markers)
            if _is_valid_author(candidate):
                return _resolve_canonical(candidate, index, 0.8, "文件名末尾括号作者")

    # 5) Scan remaining bracketed blocks and skip noise/cosplay-tag/title brackets.
    for match in _ANY_BRACKET_RE.finditer(stem):
        remainder = (stem[: match.start()] + " " + stem[match.end() :]).strip(" -_·.|")
        if not remainder:
            continue
        inner_raw = match.group(1)
        if _BRACKET_NOISE_HINT_RE.search(inner_raw):
            continue
        if len(inner_raw) >= 10 and re.search(r"[\u4e00-\u9fff]", inner_raw):
            continue
        # Skip cosplay/costume tag brackets in "【白贞德】嗷呜+甜耳+足音" multi-plus templates.
        if match.start() == 0 and remainder.count("+") >= 2:
            continue
        candidate = clean_author(inner_raw, markers)
        if _is_valid_author(candidate):
            return _resolve_canonical(candidate, index, 0.8, "文件名作者标记")

    # 6) Leading "#Author ..." hashtag prefix (e.g. "#酥酥学姐 充电专属 ...")
    hash_prefix = re.match(r"^#([^\s\-–—_·.|/\\\[\]【】()（）]{2,24})[\s\-–—_]+", cleaned_stem)
    if hash_prefix:
        candidate = clean_author(hash_prefix.group(1), markers)
        if _is_valid_author(candidate):
            resolved, conf, reason = _resolve_canonical(
                candidate, index, 0.75, "文件名标签作者前缀"
            )
            if conf >= 0.9:
                return resolved, conf, reason
            # Check wrapped existing author: #其实是椰子啦 -> 椰子, #是甜菜小怡 -> 甜菜小怡, #aki秋水 -> 秋水
            unwrapped = re.sub(r"^(?:其实是|其實是|是)", "", candidate)
            unwrapped = re.sub(r"[啦呀喔哦啊]+$", "", unwrapped).strip()
            if unwrapped and unwrapped != candidate:
                u_res, u_conf, u_reason = _resolve_canonical(unwrapped, index, 0.0, "")
                if u_conf >= 0.9:
                    return u_res, u_conf, f"{u_reason} (标签归一)"
            cjk_tail = re.match(r"^[A-Za-z0-9_]+([\u4e00-\u9fff]{2,})$", candidate)
            if cjk_tail:
                t_res, t_conf, t_reason = _resolve_canonical(cjk_tail.group(1), index, 0.0, "")
                if t_conf >= 0.9:
                    return t_res, t_conf, f"{t_reason} (标签归一)"
            return resolved, conf, reason

    # 6b) Leading "<Author>ASMR" filename pattern (e.g. "柔柔ASMR.mp4", "苏恩惠ASMR .mp4", "困薯啦ASMR 波点...")
    asmr_prefix = re.match(
        r"^([^\s\-–—_·.|/\\\[\]【】()（）#]{2,16}?)asmr(?:$|[\s\-–—_·.|])",
        cleaned_stem,
        re.I,
    )
    if asmr_prefix:
        raw_cand = clean_author(asmr_prefix.group(1), markers)
        if _is_valid_author(raw_cand):
            resolved, conf, reason = _resolve_canonical(
                raw_cand, index, 0.8, "文件名 ASMR 作者前缀"
            )
            if conf < 0.9:
                unwrapped = re.sub(r"^(?:其实是|其實是|是)", "", raw_cand)
                unwrapped = re.sub(r"[啦呀喔哦啊]+$", "", unwrapped).strip()
                if unwrapped and unwrapped != raw_cand:
                    u_res, u_conf, u_reason = _resolve_canonical(unwrapped, index, 0.0, "")
                    if u_conf >= 0.9:
                        return u_res, u_conf, f"{u_reason} (ASMR 前缀归一)"
            return resolved, conf, reason

    # 7) Standard "Author - Title" prefix
    dashed = re.match(r"^(.{1,60}?)\s*[-–—]\s+\S", cleaned_stem)
    if dashed:
        candidate = clean_author(dashed.group(1), markers)
        if _is_valid_author(candidate):
            return _resolve_canonical(candidate, index, 0.7, "文件名作者前缀")

    return "", 0.0, "文件名中无法确认作者"


def _classify_style_group(filename: str, markers: List[str]) -> Tuple[str, str]:
    """Return ``(style_group_label, suggested_regex_pattern)`` for grouping unresolved media."""
    stem = os.path.splitext(os.path.basename(filename))[0]
    cleaned = _strip_leading_noise(_strip_source_markers(stem, markers), markers)

    if re.search(r"^音频[_\s\-]+(?:ASMR|KU100).*Hi_?Res", stem, re.I) or "Hi_Res无损音质" in stem:
        return "模板: 音频_ASMR｜Hi_Res无损", r"^音频[_\s\-]+(?:ASMR|KU100).*Hi_?Res"
    if re.match(r"^ASMR(?:剧情|自用)", stem, re.I):
        return "模板: ASMR剧情/自用【Hires】", r"^ASMR(?:剧情|自用)"
    if re.match(r"^第[一二三四五六七八九十\d]+弹[_\s]*上舰视频", stem):
        return "模板: 第N弹_上舰视频", r"^第[一二三四五六七八九十\d]+弹[_\s]*上舰视频"
    if re.match(r"^【[^】]+】.+\+.+", stem):
        return "模板: 【角色/穿搭】+触发合集", r"^【[^】]+】.+\+.+"
    series_match = _SERIES_CHAPTER_RE.match(cleaned)
    if series_match:
        prefix = series_match.group(1).strip(" -_")
        return f"系列: {prefix}", rf"^{re.escape(prefix)}[_\s\-]+(?:ch|ep|part)"
    if (
        _HEX_HASH_STEM_RE.match(cleaned)
        or _UUID_STEM_RE.match(cleaned)
        or _VIDEO_TIMESTAMP_RE.match(cleaned)
        or _NUMBER_RE.match(cleaned)
        or _MONTH_DAY_RE.match(cleaned)
    ):
        return "无序哈希/日期录屏", ""
    if re.match(r"^(?:抓挠|🖤|🩵|🩶)", stem):
        return "纯触发词短标题", ""
    return "", ""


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
        tag_no_asmr = re.sub(r"asmr$", "", tag, flags=re.I).strip(" -_·.|")
        candidates = [tag]
        if tag_no_asmr and len(tag_no_asmr) >= 2 and tag_no_asmr != tag:
            candidates.append(tag_no_asmr)
        for cand in list(candidates):
            unwrapped = re.sub(r"^(?:其实是|其實是|是)", "", cand)
            unwrapped = re.sub(r"[啦呀喔哦啊]+$", "", unwrapped).strip()
            if unwrapped and len(unwrapped) >= 2 and unwrapped != cand:
                candidates.append(unwrapped)
        for cand in candidates:
            key = _normalize(cand).casefold()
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
    caption_cf = normalized_caption.casefold()
    for pattern_text, canonical, conf, reason in lookup:
        if pattern_text.casefold() not in caption_cf:
            continue
        escaped = re.escape(pattern_text)
        if re.search(
            r"(?:^|[\s#\[【(（\-–—_·.|/:：,，、])"
            + escaped
            + r"(?:$|[\s\]】)）\-–—_·.|/,，、!！?？])",
            normalized_caption,
            re.I,
        ):
            return canonical, conf, reason

    # 4) Leading "#Author ..." hashtag in Telegram caption for new authors not yet in library.
    # Skips noise tags / invalid placeholders (e.g. "#未知", "#ASMR").
    lead_tag_match = re.match(r"^\s*#([^\s#\[\]【】()（）/]{2,30})(?:$|\s)", caption)
    if lead_tag_match:
        tag = clean_author(lead_tag_match.group(1), markers)
        tag_no_asmr = re.sub(r"asmr$", "", tag, flags=re.I).strip(" -_·.|")
        if tag_no_asmr and len(tag_no_asmr) >= 2:
            tag = tag_no_asmr
        if _is_valid_author(tag):
            return _resolve_canonical(tag, index, 0.85, "消息首行标签作者")

    return "", 0.0, ""


def _target_path(
    config: OrganizeConfig,
    kind: str,
    author: str,
    filename: str,
    *,
    target_root: Optional[str] = None,
    sub_dir: Optional[str] = None,
    pending_dir: Optional[str] = None,
    layout: str = "by_author",
    channel_folder: str = "",
) -> str:
    effective_root = (target_root if target_root is not None else config.sync_root) or ""
    if not effective_root or layout == "skip":
        return ""

    effective_pending = (pending_dir or config.pending_dir or "未整理").strip()
    effective_sub = (
        sub_dir
        if sub_dir is not None
        else (config.audio_dir if kind == "audio" else config.video_dir)
    )

    parts: List[str] = [effective_root]
    if layout == "flat":
        if effective_sub:
            parts.append(effective_sub)
        parts.append(filename)
        target = os.path.join(*parts)
    elif layout == "by_channel":
        if effective_sub:
            parts.append(effective_sub)
        safe_channel = _safe_path_component(channel_folder) if channel_folder else ""
        if safe_channel:
            parts.append(safe_channel)
        parts.append(filename)
        target = os.path.join(*parts)
    else:
        if not author:
            return os.path.join(effective_root, effective_pending, filename)
        if effective_sub:
            parts.append(effective_sub)
        parts.append(_safe_path_component(author))
        parts.append(filename)
        target = os.path.join(*parts)

    # Never let a crafted tag or channel name escape the configured target root.
    abs_root = os.path.abspath(effective_root)
    try:
        if os.path.commonpath([abs_root, os.path.abspath(target)]) != abs_root:
            return os.path.join(effective_root, effective_pending, filename)
    except ValueError:
        return os.path.join(effective_root, effective_pending, filename)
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
    for extra in config.extra_scan_dirs or []:
        if not extra:
            continue
        abs_extra = os.path.abspath(extra)
        try:
            relative = os.path.relpath(path, abs_extra)
        except ValueError:
            relative = ""
        if relative and not relative.startswith(".."):
            parts = relative.split(os.sep)
            if len(parts) > 1:
                return parts[0]
            return os.path.basename(abs_extra) or "MeTube"
    return chat_title or ""


def _find_sidecar_info_json(media_path: str) -> Optional[str]:
    """Locate a yt-dlp ``.info.json`` sidecar file next to ``media_path``."""
    stem, _ = os.path.splitext(media_path)
    for candidate in (f"{stem}.info.json", f"{media_path}.info.json"):
        if os.path.isfile(candidate):
            return candidate
    return None


def _read_sidecar_info_json(media_path: str) -> dict:
    """Read yt-dlp metadata from a companion ``.info.json`` file (if present)."""
    sidecar = _find_sidecar_info_json(media_path)
    if not sidecar:
        return {}
    try:
        if os.path.getsize(sidecar) > 5 * 1024 * 1024:
            return {}
        with open(sidecar, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _resolve_sidecar_author(
    info: dict, index: _AuthorIndex, markers: List[str]
) -> Tuple[str, float, str]:
    """Resolve author from yt-dlp ``.info.json`` (artist / creator / channel / uploader)."""
    if not info:
        return "", 0.0, ""
    fallback: Optional[Tuple[str, float, str]] = None
    for field in ("artist", "creator", "channel", "uploader"):
        raw_val = info.get(field)
        if not raw_val or not isinstance(raw_val, str):
            continue
        raw_norm = _normalize(raw_val)
        if not raw_norm:
            continue
        # 1) Exact / alias match on raw value first (preserves trailing dots like "Ch.")
        resolved, conf, reason = _resolve_canonical(
            raw_norm, index, 0.0, ""
        )
        if conf >= 0.95:
            return resolved, conf, f"{reason} (yt-dlp info.json)"
        # 2) Bounded existing-author match (e.g. "黑銀夜烏 Ch." -> existing "黑銀夜烏")
        matched = _match_existing_author(raw_norm, index)
        if matched:
            return matched[0], matched[1], f"{matched[2]} (yt-dlp info.json)"
        # 3) Cleaned candidates & fallback
        cleaned = clean_author(raw_val, markers)
        for candidate in (cleaned, *_split_authors(cleaned)):
            candidate = clean_author(candidate, markers)
            if not _is_valid_author(candidate):
                continue
            resolved, conf, reason = _resolve_canonical(
                candidate, index, 0.9, f"命中 yt-dlp info.json ({field})"
            )
            if conf >= 0.95:
                return resolved, conf, f"{reason} (yt-dlp info.json)"
            if fallback is None:
                fallback = (resolved, conf, reason)
    return fallback or ("", 0.0, "")


def _cleanup_sidecar_info_json(config: OrganizeConfig, source: str) -> None:
    """Remove companion yt-dlp ``.info.json`` after the media file has been archived."""
    if not getattr(config, "cleanup_sidecar_info_json", True):
        return
    sidecar = _find_sidecar_info_json(source)
    if sidecar:
        try:
            os.remove(sidecar)
        except OSError:
            pass


def _effective_verify_mode(config: OrganizeConfig) -> str:
    if config.verify_target_mode in VALID_VERIFY_MODES:
        if config.remote_mount_mode and config.verify_target_mode == "sha256":
            return "size"
        return config.verify_target_mode
    return "size" if config.remote_mount_mode else "sha256"


def check_mount_health(config: Optional[OrganizeConfig] = None) -> dict:
    """Verify that sync_root and all profile target roots are mounted and safe to write."""
    config = config or _config
    roots = _all_target_roots(config)
    if not config.enable or not roots:
        return {"ok": True, "checked": False, "error": "", "warnings": []}

    warnings: List[str] = []
    backup_inside_warned = False
    backup_base = os.path.abspath(_backup_base_dir(config)) if config.remote_mount_mode else ""

    for target_root in roots:
        if not os.path.isdir(target_root):
            return {
                "ok": False,
                "checked": True,
                "error": f"同步库目录不存在：{target_root}，请检查路径或确认 CD2 挂载已就绪",
                "warnings": warnings,
            }

        if config.mount_sentinel:
            sentinel_path = os.path.join(target_root, config.mount_sentinel)
            if not os.path.exists(sentinel_path):
                return {
                    "ok": False,
                    "checked": True,
                    "error": (
                        f"未检测到挂载哨兵「{config.mount_sentinel}」（目录：{target_root}），"
                        "疑似 CD2 掉挂载，已阻止写入以防止写穿本地磁盘"
                    ),
                    "warnings": warnings,
                }
        elif config.remote_mount_mode:
            expected_sub = list(_target_root_sub_dirs(config, target_root))
            if config.pending_dir:
                expected_sub.append(config.pending_dir)
            expected_dirs = [
                os.path.join(target_root, d) for d in expected_sub if d
            ]
            has_sub = any(os.path.isdir(path) for path in expected_dirs)
            try:
                has_any = bool(os.listdir(target_root))
            except OSError:
                has_any = False
            if not has_sub and not has_any:
                return {
                    "ok": False,
                    "checked": True,
                    "error": (
                        f"远程挂载目录为空且未找到媒体子目录（{target_root}），疑似 CD2 尚未挂载"
                        "（若是全新空库，请先在网盘中新建子目录或配置挂载哨兵）"
                    ),
                    "warnings": warnings,
                }

        if config.remote_mount_mode and not backup_inside_warned:
            abs_target = os.path.abspath(target_root)
            try:
                inside_sync = os.path.commonpath([abs_target, backup_base]) == abs_target
            except ValueError:
                inside_sync = False
            if inside_sync:
                backup_inside_warned = True
                warnings.append(
                    "当前为 CD2 / 远程挂载模式，但备份目录位于同步库内部，建议将 backup_dir 改为 NAS 本地绝对路径以避免双倍上传"
                )

    return {"ok": True, "checked": True, "error": "", "warnings": warnings}


def _mp3_audio_span(path: str) -> Optional[Tuple[int, int]]:
    """Return ``(start, end)`` byte span of raw MP3 audio payload excluding ID3v2/ID3v1 tags."""
    try:
        size = os.path.getsize(path)
        start = 0
        end = size
        with open(path, "rb") as fh:
            # Skip up to 3 stacked ID3v2 headers.
            for _ in range(3):
                if size - start < 10:
                    break
                fh.seek(start)
                hdr = fh.read(10)
                if len(hdr) < 10 or hdr[:3] != b"ID3":
                    break
                tag_size = (
                    ((hdr[6] & 0x7F) << 21)
                    | ((hdr[7] & 0x7F) << 14)
                    | ((hdr[8] & 0x7F) << 7)
                    | (hdr[9] & 0x7F)
                )
                footer = 10 if (hdr[5] & 0x10) else 0
                start += 10 + tag_size + footer
            if size - start >= 128:
                fh.seek(size - 128)
                if fh.read(3) == b"TAG":
                    end = size - 128
        if 0 <= start < end <= size:
            return (start, end)
        return None
    except OSError:
        return None


def _span_sha256(path: str, start: int, end: int) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        fh.seek(start)
        remaining = end - start
        while remaining > 0:
            chunk = fh.read(min(1024 * 1024, remaining))
            if not chunk:
                break
            digest.update(chunk)
            remaining -= len(chunk)
    return digest.hexdigest()


def _compare_media_content(
    left: str, right: str, *, size_only: bool = False
) -> Tuple[bool, str]:
    """Compare two media files; returns ``(is_identical, mode)``.

    For MP3 files whose sizes differ (typically because ID3 tags or cover art
    were written to the archived library copy), compares the raw audio frame
    payload after stripping ID3v2 headers and ID3v1 footers.
    """
    try:
        left_size = os.path.getsize(left)
        right_size = os.path.getsize(right)
        if left_size == right_size:
            if size_only:
                return True, "size"
            if _sha256(left) == _sha256(right):
                return True, "sha256"
            return False, ""
        if (
            not size_only
            and _file_extension(left) == "mp3"
            and _file_extension(right) == "mp3"
        ):
            left_span = _mp3_audio_span(left)
            right_span = _mp3_audio_span(right)
            if (
                left_span is not None
                and right_span is not None
                and (left_span[1] - left_span[0]) == (right_span[1] - right_span[0])
                and _span_sha256(left, left_span[0], left_span[1])
                == _span_sha256(right, right_span[0], right_span[1])
            ):
                return True, "mp3_audio"
        return False, ""
    except OSError:
        return False, ""


def _stat_identity_tuple(path: str) -> Optional[Tuple[int, int, int, int]]:
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    return (int(st.st_dev), int(st.st_ino), int(st.st_size), int(st.st_mtime_ns))


def _compare_media_content_cached(
    left: str,
    right: str,
    *,
    kind: str = "video",
    file_index: Any = None,
) -> Tuple[bool, str]:
    """Compare media content reusing Peach FileIndex SHA-256 cache for previews."""
    if file_index is None:
        return _compare_media_content(left, right, size_only=False)
    try:
        left_size = os.path.getsize(left)
        right_size = os.path.getsize(right)
        if left_size != right_size:
            return False, ""
        left_hash = file_index.get_sha256(Path(left), kind)
        right_hash = file_index.get_sha256(Path(right), kind)
        if left_hash and right_hash:
            return left_hash == right_hash, "sha256" if left_hash == right_hash else ""
    except (OSError, ValueError, sqlite3.Error):
        pass
    return _compare_media_content(left, right, size_only=False)


def _compare_media_content_verified(
    left: str, right: str, *, size_only: bool = False
) -> Tuple[bool, str, Optional[Tuple[int, int, int, int]], Optional[Tuple[int, int, int, int]]]:
    """Compare media content while verifying neither source nor keeper changed during hashing."""
    left_before = _stat_identity_tuple(left)
    right_before = _stat_identity_tuple(right)
    if left_before is None or right_before is None:
        return False, "changed", None, None
    is_identical, match_mode = _compare_media_content(left, right, size_only=size_only)
    left_after = _stat_identity_tuple(left)
    right_after = _stat_identity_tuple(right)
    if left_after != left_before or right_after != right_before:
        return False, "changed", None, None
    return is_identical, match_mode, left_before, right_before


def _files_have_identical_content(
    left: str, right: str, *, size_only: bool = False
) -> bool:
    """Return True if two distinct paths match by content (ignoring MP3 ID3 tag diffs)."""
    is_dup, _ = _compare_media_content(left, right, size_only=size_only)
    return is_dup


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
    *,
    manual_override: bool = False,
) -> None:
    """Apply an author decision and recompute target-dependent fields."""
    layout = str(entry.get("rule_layout") or "by_author")
    if manual_override and author and layout != "by_author":
        layout = "by_author"
        entry["rule_layout"] = "by_author"

    if layout == "skip":
        entry["author"] = ""
        entry["confidence"] = round(confidence, 2)
        entry["target"] = ""
        entry["tag_changes"] = {}
        entry["conflict"] = False
        entry["duplicate"] = False
        entry["action"] = "skip"
        entry["reason"] = reason or "规则设置为跳过整理"
        entry["id"] = _entry_id(entry["source"], "")
        return

    effective_root = entry.get("target_root") or config.sync_root
    entry["author"] = author
    entry["confidence"] = round(confidence, 2)
    entry["target"] = _target_path(
        config,
        entry["kind"],
        author,
        entry["filename"],
        target_root=effective_root,
        sub_dir=entry.get("rule_sub_dir"),
        pending_dir=entry.get("rule_pending_dir"),
        layout=layout,
        channel_folder=entry.get("channel_folder", ""),
    )

    write_tags = entry.get("write_audio_tags")
    if write_tags is None:
        write_tags = config.write_audio_tags
    if (
        entry["kind"] == "audio"
        and write_tags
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

    if not entry["target"]:
        entry["conflict"] = False
        entry["duplicate"] = False
        entry["action"] = "skip"
        entry["reason"] = f"{reason}；未配置目标目录" if reason else "未配置目标目录"
        entry["id"] = _entry_id(entry["source"], "")
        return

    already_in_place = _same_file(entry["source"], entry["target"])
    entry["conflict"] = os.path.exists(entry["target"]) and not already_in_place
    entry["duplicate"] = False
    if already_in_place:
        entry["action"] = "skip"
        entry["reason"] = f"{reason}；文件已在目标位置"
    elif entry["conflict"]:
        is_dup, match_mode = _compare_media_content(
            entry["source"], entry["target"], size_only=config.remote_mount_mode
        )
        entry["duplicate"] = is_dup
        entry["action"] = "skip"
        if is_dup:
            if match_mode == "mp3_audio":
                entry["reason"] = f"{reason}；与库内文件音频内容完全一致（仅 ID3 标签/封面不同，可安全去重）"
            elif config.remote_mount_mode:
                entry["reason"] = f"{reason}；与库内同名文件大小一致（远程挂载模式未回源校验哈希）"
            else:
                entry["reason"] = f"{reason}；与库内文件完全重复"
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
    *,
    ctx: Optional[dict] = None,
) -> Optional[dict]:
    kind = _file_kind(source)
    if kind is None:
        return None

    filename = os.path.basename(source)
    channel_folder = _channel_folder(config, source, meta.get("chat_title", ""))
    if ctx is None:
        ctx = _effective_rule_context(
            config, channel_folder, meta.get("chat_title", ""), kind
        )
    markers = ctx["source_markers"]
    resolvers = ctx["resolvers"]
    layout = ctx["layout"]

    style_group, suggested_pattern = _classify_style_group(filename, markers)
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
        "reason": "",
        "conflict": False,
        "duplicate": False,
        "tag_changes": {},
        "chat_title": meta.get("chat_title", ""),
        "channel_folder": channel_folder,
        "style_group": style_group,
        "suggested_pattern": suggested_pattern,
        "profile_id": ctx["profile_id"],
        "profile_name": ctx["profile_name"],
        "rule_id": ctx["rule_id"],
        "rule_name": ctx["rule_name"],
        "rule_layout": layout,
        "rule_sub_dir": ctx["sub_dir"],
        "rule_pending_dir": ctx["pending_dir"],
        "target_root": ctx["target_root"],
        "write_audio_tags": ctx["write_audio_tags"],
        "backup": "",
        "message": "",
    }

    if layout == "skip":
        reason = (
            f"命中规则「{ctx['rule_name']}」：跳过整理"
            if ctx["rule_name"]
            else "规则设置为跳过整理"
        )
        _apply_author(config, entry, "", 1.0, reason)
        return entry

    if layout == "flat":
        reason = (
            f"命中规则「{ctx['rule_name']}」：平铺归档"
            if ctx["rule_name"]
            else "平铺归档"
        )
        _apply_author(config, entry, "", 1.0, reason)
        return entry

    if layout == "by_channel":
        reason = (
            f"命中规则「{ctx['rule_name']}」：按频道归档"
            if ctx["rule_name"]
            else "按频道归档"
        )
        _apply_author(config, entry, "", 1.0, reason)
        return entry

    author, confidence, reason = "", 0.0, ""
    if ctx["fixed_author"]:
        author = ctx["fixed_author"]
        confidence = 1.0
        reason = f"命中规则固定作者「{author}」"
    else:
        # 1) Explicit user regex pattern rules always win first.
        if "pattern" in resolvers:
            raw_stem = os.path.splitext(filename)[0]
            for compiled, _, canonical in index.pattern_rules:
                if compiled.search(filename) or compiled.search(raw_stem):
                    author, confidence, reason = _resolve_canonical(
                        canonical, index, 0.95, "命中命名模板规则"
                    )
                    break

        # 2) Embedded audio tags (for audio)
        if not author and kind == "audio" and "tag" in resolvers:
            tags = _read_audio_tags(source)
            author, confidence, reason = _resolve_audio_author(tags, index, markers)

        # 3) Authoritative yt-dlp / MeTube .info.json sidecar metadata
        if not author and "sidecar" in resolvers:
            sidecar_info = _read_sidecar_info_json(source)
            if sidecar_info:
                sc_author, sc_conf, sc_reason = _resolve_sidecar_author(
                    sidecar_info, index, markers
                )
                if sc_author:
                    author, confidence, reason = sc_author, sc_conf, sc_reason

        # 4) Filename resolution
        if not author and "filename" in resolvers:
            fn_author, fn_conf, fn_reason = _resolve_filename_author(
                source, index, markers
            )
            if fn_author:
                author, confidence, reason = fn_author, fn_conf, fn_reason
            elif not reason:
                reason = fn_reason

        # 5) Telegram caption resolution
        if not author and "caption" in resolvers and meta.get("caption"):
            cap_author, cap_conf, cap_reason = _resolve_caption_author(
                meta.get("caption", ""), index, markers
            )
            if cap_author:
                author, confidence, reason = cap_author, cap_conf, cap_reason

        # 6) Channel default author
        if not author and "channel_default" in resolvers:
            for channel_key in (channel_folder, meta.get("chat_title", "")):
                normalized_key = _normalize(channel_key).casefold()
                if normalized_key and normalized_key in index.channel_authors:
                    author = index.channel_authors[normalized_key]
                    confidence = 0.9
                    reason = "命中频道默认作者"
                    break

    _apply_author(config, entry, author, confidence, reason)
    return entry


def _peach_relative_parent(
    config: OrganizeConfig, path: str, channel_folder: str
) -> Tuple[str, ...]:
    """Return directory segments between a file's channel folder and its parent directory."""
    parent = os.path.abspath(os.path.dirname(path))
    base_candidates: List[str] = []
    if config.download_root:
        base_candidates.append(os.path.abspath(config.download_root))
    for extra in config.extra_scan_dirs or []:
        if extra:
            base_candidates.append(os.path.abspath(extra))

    for base in base_candidates:
        try:
            rel = os.path.relpath(parent, base)
        except ValueError:
            continue
        if rel == "." or rel.startswith(".."):
            continue
        parts = [p for p in rel.split(os.sep) if p and p != "."]
        if not parts:
            continue
        if channel_folder and parts[0] == channel_folder:
            return tuple(parts[1:])
        if os.path.basename(base) == channel_folder:
            return tuple(parts)
        return tuple(parts[1:]) if len(parts) > 1 else ()
    return ()


def _build_peach_extra_hint(source: str, meta: dict) -> str:
    """Combine Telegram caption and MeTube .info.json metadata as low-priority hints."""
    parts: List[str] = []
    caption = str(meta.get("caption") or "").strip()
    if caption:
        parts.append(caption)
    info = _read_sidecar_info_json(source)
    if info:
        for key in ("title", "channel", "uploader", "description"):
            val = info.get(key)
            if isinstance(val, str) and val.strip():
                parts.append(val.strip())
    return "\n".join(parts)


_X_FILENAME_AUTHOR_RE = re.compile(
    r"^\d{8}_([A-Za-z0-9_]{1,30})_.*_\d{15,25}_\d+\.[A-Za-z0-9]{1,8}$"
)


def _snapshot_file_stat(path: str) -> Optional[Dict[str, Any]]:
    """Capture immutable file identity at plan time for pre-move verification."""
    try:
        st = os.stat(path, follow_symlinks=False)
    except OSError:
        return None
    return {
        "dev": str(st.st_dev),
        "ino": str(st.st_ino),
        "size": int(st.st_size),
        "mtime_ns": int(st.st_mtime_ns),
    }


def _verify_file_stat(
    path: str, expected: Optional[Dict[str, Any]]
) -> Tuple[bool, str]:
    """Verify source file still matches the planned identity and timestamp."""
    if not expected:
        return True, ""
    try:
        st = os.stat(path, follow_symlinks=False)
    except OSError as exc:
        return False, f"无法读取源文件状态: {exc}"
    if (
        str(st.st_dev) != str(expected.get("dev", st.st_dev))
        or str(st.st_ino) != str(expected.get("ino", st.st_ino))
        or int(st.st_size) != int(expected.get("size", st.st_size))
        or int(st.st_mtime_ns) != int(expected.get("mtime_ns", st.st_mtime_ns))
    ):
        return False, "预览后源文件已被替换或修改，请重新生成计划"
    return True, ""


def _is_x_peach_source(channel_folder: str, peach_source_tag: str) -> bool:
    return (
        peach_source_tag.lower() == "x"
        or channel_folder.lower() == "x-likes"
    )


def _effective_peach_by_author(
    channel_folder: str,
    peach_source_tag: str,
    rule_by_author: bool,
) -> bool:
    if not rule_by_author:
        return False
    if _is_x_peach_source(channel_folder, peach_source_tag):
        try:
            from module import x_likes

            return bool(x_likes.get_config().archive_by_author)
        except Exception:
            return True
    return True


def _resolve_peach_source_name(
    source: str,
    meta: dict,
    channel_folder: str,
    peach_source_tag: str,
    peach_by_author: bool,
) -> str:
    """Resolve the archive subdirectory name; prefers X @author when applicable."""
    if not peach_by_author:
        return ""
    is_x_source = _is_x_peach_source(channel_folder, peach_source_tag)
    if is_x_source:
        chat_title = str(meta.get("chat_title") or "").strip()
        if chat_title.startswith("@") and len(chat_title) > 1:
            handle = chat_title[1:].strip()
            if handle and _sanitize_peach_source_tag(handle):
                return f"@{_sanitize_peach_source_tag(handle)}"
        try:
            from module import x_likes

            record = x_likes.lookup_tweet_for_path(source)
            author = str((record or {}).get("author") or "").strip().lstrip("@")
            if author and _sanitize_peach_source_tag(author):
                return f"@{_sanitize_peach_source_tag(author)}"
        except Exception:
            pass
        match = _X_FILENAME_AUTHOR_RE.match(os.path.basename(source))
        if match:
            handle = _sanitize_peach_source_tag(match.group(1))
            if handle:
                return f"@{handle}"
    return channel_folder or peach_source_tag or "未分类"


def _finalize_peach_entry_target(
    config: OrganizeConfig, entry: dict, base_reason: str
) -> None:
    """Update conflict/duplicate/action/reason/id fields for a ``peach_vault`` entry.

    PeachVault ALWAYS performs full SHA-256 verification and never honors
    ``config.remote_mount_mode`` size-only shortcuts.
    """
    target = entry.get("target", "")
    effective_root = entry.get("target_root") or config.sync_root
    entry["tag_changes"] = {}
    if not target:
        entry["conflict"] = False
        entry["duplicate"] = False
        entry["action"] = "skip"
        entry["reason"] = base_reason or "未配置目标目录"
        entry["id"] = _entry_id(entry["source"], "")
        return
    if effective_root and not _is_path_within_root(target, effective_root):
        entry["target"] = ""
        entry["conflict"] = False
        entry["duplicate"] = False
        entry["action"] = "skip"
        entry["reason"] = "目标路径超出 PeachVault 根目录，已拦截"
        entry["id"] = _entry_id(entry["source"], "")
        return
    already_in_place = _same_file(entry["source"], target)
    entry["conflict"] = os.path.exists(target) and not already_in_place
    entry["duplicate"] = False
    if already_in_place:
        entry["action"] = "skip"
        entry["reason"] = f"{base_reason}；文件已在目标位置" if base_reason else "文件已在目标位置"
    elif entry["conflict"]:
        peach_index = None
        try:
            from module.peach.service import get_service

            peach_index = getattr(get_service(), "file_index", None)
        except Exception:
            peach_index = None
        is_dup, _ = _compare_media_content_cached(
            entry["source"],
            target,
            kind=str(entry.get("kind") or "video"),
            file_index=peach_index,
        )
        entry["duplicate"] = is_dup
        entry["action"] = "skip"
        if is_dup:
            entry["reason"] = (
                f"{base_reason}；与库内文件完全重复" if base_reason else "与库内文件完全重复"
            )
        else:
            entry["reason"] = (
                f"{base_reason}；目标文件已存在，默认不覆盖"
                if base_reason
                else "目标文件已存在，默认不覆盖"
            )
    else:
        entry["action"] = "move"
        entry["reason"] = base_reason
    entry["id"] = _entry_id(entry["source"], target)


def _reserve_peach_target(source: str, raw_dst: Path, targets: Any) -> Path:
    """Reserve a destination path while preserving on-disk conflict detection."""
    if raw_dst not in targets.reserved and raw_dst.exists() and not _same_file(source, str(raw_dst)):
        targets.reserved.add(raw_dst)
        return raw_dst
    return targets.reserve(raw_dst)


def _reserve_peach_group_targets(
    source: str,
    raw_dst: Path,
    sidecars: List[Path],
    orig_stem: str,
    targets: Any,
) -> Tuple[Path, List[Path]]:
    """把主视频和配套文件作为完整文件组分配无冲突路径，同时保留主视频磁盘冲突检测。"""
    suffixes = [
        _peach_companion_suffix(comp.name, orig_stem, comp.suffix)
        for comp in sidecars
    ]
    if (
        raw_dst not in targets.reserved
        and raw_dst.exists()
        and not _same_file(source, str(raw_dst))
    ):
        targets.reserved.add(raw_dst)
        return raw_dst, [raw_dst.with_name(f"{raw_dst.stem}{sfx}") for sfx in suffixes]
    return targets.reserve_group(raw_dst, suffixes)


def _unique_group_target_paths(
    target: str,
    companions: List[str],
    orig_stem: str,
) -> Tuple[str, Dict[str, str]]:
    """为 policy='rename' 选择对主视频及全部配套文件都无冲突的统一文件主干（与 _unique_target_path 同为 ' (1)' 规则）。"""
    dst_path = Path(target)
    suffix_map = {
        comp: _peach_companion_suffix(Path(comp).name, orig_stem, Path(comp).suffix)
        for comp in companions
    }
    counter = 1
    while True:
        cand_stem = f"{dst_path.stem} ({counter})"
        cand_vid = dst_path.with_name(f"{cand_stem}{dst_path.suffix}")
        cand_comps = {
            comp: dst_path.with_name(f"{cand_stem}{sfx}")
            for comp, sfx in suffix_map.items()
        }
        if not os.path.lexists(str(cand_vid)) and all(
            not os.path.lexists(str(cp)) for cp in cand_comps.values()
        ):
            return str(cand_vid), {k: str(v) for k, v in cand_comps.items()}
        counter += 1


def _build_peach_entries(
    config: OrganizeConfig,
    peach_items: List[Tuple[str, dict, dict]],
    *,
    targets: Optional[Any] = None,
) -> List[dict]:
    """Plan ``peach_vault`` video, companion, and standalone image entries grouped by parent dir."""
    if not peach_items:
        return []
    from module.peach.classifier import (
        COMPANION_EXTS,
        IMAGE_EXTS,
        IMAGE_LIBRARY,
        IMAGE_SET_THRESHOLD,
        clean_filename_stem,
        index_companions,
        video_folder,
        video_type,
    )
    from module.peach.transfer import TargetNames

    if targets is None:
        targets = TargetNames()

    by_parent: Dict[str, Tuple[str, List[Tuple[str, dict, dict]]]] = {}
    for source, meta, ctx in peach_items:
        parent_str = os.path.dirname(source)
        parent_key = os.path.normcase(os.path.abspath(parent_str))
        if parent_key not in by_parent:
            by_parent[parent_key] = (parent_str, [])
        by_parent[parent_key][1].append((source, meta, ctx))

    entries: List[dict] = []
    for parent_key in sorted(by_parent):
        parent_str, group = by_parent[parent_key]
        video_items = sorted(
            [item for item in group if _file_kind(item[0]) == "video"],
            key=lambda item: os.path.basename(item[0]).casefold(),
        )
        image_items = sorted(
            [item for item in group if _is_image_file(item[0])],
            key=lambda item: os.path.basename(item[0]).casefold(),
        )

        # Collect all candidate sidecars (subtitles, nfo, covers, images) in this parent dir.
        sidecar_files: List[Path] = []
        seen_sidecars = set()
        if os.path.isdir(parent_str):
            try:
                dir_names = sorted(os.listdir(parent_str))
            except OSError:
                dir_names = []
            for name in dir_names:
                if name.startswith("."):
                    continue
                full = os.path.join(parent_str, name)
                if os.path.islink(full) or not os.path.isfile(full):
                    continue
                low_name = name.lower()
                ext = os.path.splitext(low_name)[1]
                if ext in COMPANION_EXTS or ext in IMAGE_EXTS or low_name.endswith(".nfo.bak"):
                    key = os.path.normcase(os.path.abspath(full))
                    if key not in seen_sidecars:
                        seen_sidecars.add(key)
                        sidecar_files.append(Path(full))
        for img_src, _, _ in image_items:
            key = os.path.normcase(os.path.abspath(img_src))
            if key not in seen_sidecars and os.path.isfile(img_src):
                seen_sidecars.add(key)
                sidecar_files.append(Path(img_src))

        video_paths = [Path(src) for src, _, _ in video_items]
        companions_map = index_companions(video_paths, sidecar_files) if video_paths else {}
        claimed_keys = set()

        for source, meta, ctx in video_items:
            vid_path = Path(source)
            filename = os.path.basename(source)
            channel_folder = _channel_folder(config, source, meta.get("chat_title", ""))
            effective_root = ctx["target_root"] or config.sync_root
            peach_source_tag = _sanitize_peach_source_tag(ctx.get("peach_source_tag", ""))
            peach_clean_names = _as_bool_default(ctx.get("peach_clean_names"), True)
            peach_include_images = _as_bool_default(ctx.get("peach_include_images"), True)
            peach_by_author = _effective_peach_by_author(
                channel_folder,
                peach_source_tag,
                _as_bool_default(ctx.get("peach_by_author"), True),
            )

            raw_rel_parts = _peach_relative_parent(config, source, channel_folder)
            rel_parts = tuple(p for p in raw_rel_parts if not _PEACH_DATE_DIR_RE.match(p))
            rel_parent = Path(*rel_parts) if rel_parts else Path(".")

            raw_sidecars = companions_map.pop(vid_path.stem.lower(), [])
            sidecars: List[Path] = []
            seen_comp = set()
            for comp in sorted(raw_sidecars, key=lambda p: p.name.lower()):
                ckey = os.path.normcase(os.path.abspath(str(comp)))
                if ckey not in seen_comp:
                    seen_comp.add(ckey)
                    claimed_keys.add(ckey)
                    sidecars.append(comp)

            extra_hint = _build_peach_extra_hint(source, meta)
            new_stem = clean_filename_stem(vid_path.stem) if peach_clean_names else vid_path.stem
            directories = tuple(d for d in (channel_folder, *rel_parts) if d)
            vt = video_type(new_stem, directories, extra_hint=extra_hint)
            if (
                vt.category == "04_待整理_Inbox"
                and peach_source_tag
                and "多个番号" not in vt.reason
                and "冲突" not in vt.reason
            ):
                vt = video_type(
                    new_stem,
                    (peach_source_tag, *directories),
                    extra_hint=extra_hint,
                )
            source_name = _resolve_peach_source_name(
                source, meta, channel_folder, peach_source_tag, peach_by_author
            )
            planned_src_stat = _snapshot_file_stat(source)
            planned_comp_stats: Dict[str, Dict[str, Any]] = {}

            dst_vid_str = ""
            companion_targets: Dict[str, str] = {}
            reason = vt.reason
            if effective_root:
                try:
                    dst_dir = video_folder(
                        Path(effective_root),
                        vt.category,
                        source_name=source_name,
                        relative=rel_parent,
                        source_tag=peach_source_tag,
                        by_author=peach_by_author,
                    )
                    if not _is_path_within_root(str(dst_dir), effective_root):
                        reason = "目标路径超出 PeachVault 根目录，已拦截"
                    else:
                        raw_dst = dst_dir / f"{new_stem}{vid_path.suffix.lower()}"
                        dst_vid, comp_dsts = _reserve_peach_group_targets(
                            source, raw_dst, sidecars, vid_path.stem, targets
                        )
                        if _is_path_within_root(str(dst_vid), effective_root):
                            dst_vid_str = str(dst_vid)
                            for comp, comp_dst in zip(sidecars, comp_dsts):
                                if _is_path_within_root(str(comp_dst), effective_root):
                                    companion_targets[str(comp)] = str(comp_dst)
                                    comp_stat = _snapshot_file_stat(str(comp))
                                    if comp_stat is not None:
                                        planned_comp_stats[str(comp)] = comp_stat
                        else:
                            reason = "目标路径超出 PeachVault 根目录，已拦截"
                except ValueError as exc:
                    reason = f"目标路径非法：{exc}"

            entry = {
                "id": "",
                "source": source,
                "filename": filename,
                "kind": "video",
                "author": "",
                "confidence": 0.5 if vt.review else 0.98,
                "target": dst_vid_str,
                "action": "move",
                "status": "planned",
                "reason": reason,
                "conflict": False,
                "duplicate": False,
                "tag_changes": {},
                "chat_title": meta.get("chat_title", ""),
                "channel_folder": channel_folder,
                "style_group": "",
                "suggested_pattern": "",
                "profile_id": ctx["profile_id"],
                "profile_name": ctx["profile_name"],
                "rule_id": ctx["rule_id"],
                "rule_name": ctx["rule_name"],
                "rule_layout": "peach_vault",
                "rule_sub_dir": ctx["sub_dir"],
                "rule_pending_dir": ctx["pending_dir"],
                "target_root": effective_root,
                "write_audio_tags": False,
                "backup": "",
                "message": "",
                "peach_category": vt.category,
                "peach_code": vt.code,
                "peach_review": bool(vt.review),
                "peach_source_tag": peach_source_tag,
                "peach_extra_hint": extra_hint,
                "peach_base_reason": vt.reason,
                "peach_manual_override": False,
                "peach_companions": [
                    str(comp) for comp in sidecars if str(comp) in companion_targets
                ],
                "peach_companion_targets": companion_targets,
                "peach_companion_stats": planned_comp_stats,
                "peach_src_stat": planned_src_stat,
                "peach_source_name": source_name,
                "peach_by_author": peach_by_author,
                "peach_clean_names": peach_clean_names,
                "peach_include_images": peach_include_images,
                "peach_rel_parent": "" if rel_parent == Path(".") else str(rel_parent),
            }
            _finalize_peach_entry_target(config, entry, reason)
            entries.append(entry)

        remaining_images = [
            item
            for item in image_items
            if _as_bool_default(item[2].get("peach_include_images"), True)
            and os.path.normcase(os.path.abspath(item[0])) not in claimed_keys
        ]
        if remaining_images:
            first_src, first_meta, first_ctx = remaining_images[0]
            channel_folder = _channel_folder(
                config, first_src, first_meta.get("chat_title", "")
            )
            raw_rel_parts = _peach_relative_parent(config, first_src, channel_folder)
            is_image_set = len(remaining_images) >= IMAGE_SET_THRESHOLD and bool(
                raw_rel_parts
            )
            source_name = (
                channel_folder
                or _sanitize_peach_source_tag(first_ctx.get("peach_source_tag", ""))
                or "未分类"
            )
            safe_source_name = _sanitize_peach_source_tag(source_name) or "未分类"
            img_reason = (
                f"套图 ({len(remaining_images)}张)" if is_image_set else "散图剥离出 Peach"
            )

            for source, meta, ctx in remaining_images:
                filename = os.path.basename(source)
                effective_root = ctx["target_root"] or config.sync_root
                peach_source_tag = _sanitize_peach_source_tag(
                    ctx.get("peach_source_tag", "")
                )
                peach_clean_names = _as_bool_default(ctx.get("peach_clean_names"), True)
                peach_by_author = _as_bool_default(ctx.get("peach_by_author"), True)
                dst_img_str = ""
                reason = img_reason
                if effective_root:
                    if is_image_set:
                        dst_dir = (
                            Path(effective_root)
                            / IMAGE_LIBRARY
                            / "套图"
                            / safe_source_name
                            / Path(*raw_rel_parts)
                        )
                    else:
                        dst_dir = (
                            Path(effective_root)
                            / IMAGE_LIBRARY
                            / "散图"
                            / safe_source_name
                        )
                    if not _is_path_within_root(str(dst_dir), effective_root):
                        reason = "目标路径超出 PeachVault 根目录，已拦截"
                    else:
                        dst_img = _reserve_peach_target(source, dst_dir / filename, targets)
                        if _is_path_within_root(str(dst_img), effective_root):
                            dst_img_str = str(dst_img)
                        else:
                            reason = "目标路径超出 PeachVault 根目录，已拦截"

                entry = {
                    "id": "",
                    "source": source,
                    "filename": filename,
                    "kind": "image",
                    "author": "",
                    "confidence": 0.98,
                    "target": dst_img_str,
                    "action": "move",
                    "status": "planned",
                    "reason": reason,
                    "conflict": False,
                    "duplicate": False,
                    "tag_changes": {},
                    "chat_title": meta.get("chat_title", ""),
                    "channel_folder": channel_folder,
                    "style_group": "",
                    "suggested_pattern": "",
                    "profile_id": ctx["profile_id"],
                    "profile_name": ctx["profile_name"],
                    "rule_id": ctx["rule_id"],
                    "rule_name": ctx["rule_name"],
                    "rule_layout": "peach_vault",
                    "rule_sub_dir": ctx["sub_dir"],
                    "rule_pending_dir": ctx["pending_dir"],
                    "target_root": effective_root,
                    "write_audio_tags": False,
                    "backup": "",
                    "message": "",
                    "peach_category": IMAGE_LIBRARY,
                    "peach_code": "",
                    "peach_review": False,
                    "peach_source_tag": peach_source_tag,
                    "peach_companions": [],
                    "peach_companion_targets": {},
                    "peach_companion_stats": {},
                    "peach_src_stat": _snapshot_file_stat(source),
                    "peach_source_name": safe_source_name,
                    "peach_by_author": peach_by_author,
                    "peach_clean_names": peach_clean_names,
                    "peach_include_images": True,
                    "peach_rel_parent": os.path.join(*raw_rel_parts)
                    if is_image_set
                    else "",
                    "peach_image_set": is_image_set,
                }
                _finalize_peach_entry_target(config, entry, reason)
                entries.append(entry)

    return entries


def _build_group_entries(
    config: OrganizeConfig,
    index: Any,
    items: List[Tuple[str, dict]],
    *,
    peach_targets: Optional[Any] = None,
) -> List[dict]:
    """Apply organizing rules inside a single channel folder."""

    def _get_index(target_root: str) -> _AuthorIndex:
        if callable(index):
            return index(target_root)
        return index

    entries: List[dict] = []
    entry_ctxs: Dict[int, dict] = {}
    peach_items: List[Tuple[str, dict, dict]] = []
    for source, meta in items:
        if _is_image_file(source):
            channel_folder = _channel_folder(config, source, meta.get("chat_title", ""))
            ctx = _effective_rule_context(
                config, channel_folder, meta.get("chat_title", ""), "video"
            )
            if ctx["layout"] == "peach_vault" and ctx.get("peach_include_images", True):
                peach_items.append((source, meta, ctx))
            continue
        kind = _file_kind(source)
        if kind is None:
            continue
        channel_folder = _channel_folder(config, source, meta.get("chat_title", ""))
        ctx = _effective_rule_context(
            config, channel_folder, meta.get("chat_title", ""), kind
        )
        if kind == "video" and ctx["layout"] == "peach_vault":
            peach_items.append((source, meta, ctx))
            continue
        entry = _build_entry(
            config, _get_index(ctx["target_root"]), source, meta, ctx=ctx
        )
        if entry is not None:
            entry_ctxs[id(entry)] = ctx
            entries.append(entry)

    if peach_items:
        entries.extend(
            _build_peach_entries(config, peach_items, targets=peach_targets)
        )

    for kind in ("video", "audio"):
        # Group cluster-eligible by_author entries by target_root so each root
        # resolves canonical names against its own isolated author index.
        root_buckets: Dict[str, List[Tuple[dict, dict]]] = {}
        for entry in entries:
            if entry["kind"] != kind:
                continue
            ctx = entry_ctxs.get(id(entry))
            if not ctx or ctx["layout"] != "by_author" or "cluster" not in ctx["resolvers"]:
                continue
            root_buckets.setdefault(ctx["target_root"], []).append((entry, ctx))

        for target_root, bucket in root_buckets.items():
            if not any(not entry["author"] for entry, _ in bucket):
                continue
            bucket_index = _get_index(target_root)

            # 1) Prefix clustering / voting: immune to single outlier files and supports
            # multiple authors coexisting in the same channel folder.
            clusters: Dict[str, Tuple[str, List[dict]]] = {}
            cleaned_stems: List[Tuple[dict, str]] = []
            for entry, ctx in bucket:
                markers = ctx["source_markers"]
                cleaned = _strip_leading_noise(
                    _strip_source_markers(
                        os.path.splitext(entry["filename"])[0], markers
                    ),
                    markers,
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
                    representative, bucket_index, 0.6, "同频道文件夹内前缀聚类"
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
                        shared_author, bucket_index, 0.6, "同频道文件夹内文件名共享前缀"
                    )
                    for entry, _ in still_unresolved:
                        _apply_author(config, entry, resolved_author, conf, reason)
    return entries


def _iter_plan_sources(config: OrganizeConfig) -> List[Tuple[str, dict]]:
    sources: Dict[str, dict] = {}
    stored_meta = _load_source_meta(config)
    peach_root_keys = {
        os.path.normcase(os.path.abspath(root)) for root in _peach_target_roots(config)
    }

    def _is_allowed_peach_image(path: str, meta: dict) -> bool:
        channel_folder = _channel_folder(config, path, meta.get("chat_title", ""))
        ctx = _effective_rule_context(
            config, channel_folder, meta.get("chat_title", ""), "video"
        )
        return ctx["layout"] == "peach_vault" and bool(
            ctx.get("peach_include_images", True)
        )

    with _plan_lock:
        for path, meta in _pending_sources.items():
            if not os.path.isfile(path):
                continue
            if _is_same_or_under_keys(path, peach_root_keys):
                continue
            if _is_image_file(path) and not _is_allowed_peach_image(path, meta):
                continue
            sources[path] = dict(meta)

    if config.scan_library_roots:
        roots: List[str] = []
        seen_roots = set()

        def _add_lib_root(base: str, sub: str) -> None:
            if not base:
                return
            candidate = os.path.join(base, sub) if sub else base
            if _is_same_or_under_keys(candidate, peach_root_keys):
                return
            key = os.path.normcase(os.path.abspath(candidate))
            if key not in seen_roots:
                seen_roots.add(key)
                roots.append(candidate)

        for target_root in _all_target_roots(config, include_peach=False):
            for sub in _target_root_sub_dirs(config, target_root):
                if sub:
                    _add_lib_root(target_root, sub)
            if config.pending_dir:
                _add_lib_root(target_root, config.pending_dir)

        for rule in config.media_rules or []:
            if not isinstance(rule, dict):
                continue
            if rule.get("layout") == "peach_vault":
                continue
            r_root = str(rule.get("target_root") or "").strip() or config.sync_root
            r_pending = str(rule.get("pending_dir") or "").strip()
            if r_root and r_pending:
                _add_lib_root(r_root, r_pending)

        for profile in config.channel_profiles or []:
            if not isinstance(profile, dict):
                continue
            has_peach, has_non_peach_active = _profile_peach_flags(config, profile)
            if has_peach and not has_non_peach_active:
                continue
            p_root = str(profile.get("target_root") or "").strip() or config.sync_root
            p_pending = str(profile.get("pending_dir") or "").strip()
            if p_root and p_pending:
                _add_lib_root(p_root, p_pending)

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

    scan_dirs: List[str] = []
    if config.scan_download_root and config.download_root:
        scan_dirs.append(config.download_root)
    for extra in config.extra_scan_dirs or []:
        if extra and extra not in scan_dirs:
            scan_dirs.append(extra)

    found = 0
    for scan_dir in scan_dirs:
        abs_scan = os.path.abspath(scan_dir)
        if not os.path.isdir(abs_scan):
            continue
        if (
            _is_same_or_under_keys(abs_scan, peach_root_keys)
            or os.path.basename(abs_scan).lower() in {"peachvault", "peach-tidy"}
        ):
            continue
        for current, dirs, files in os.walk(abs_scan):
            if _is_same_or_under_keys(current, peach_root_keys):
                dirs[:] = []
                continue
            dirs[:] = sorted(
                name
                for name in dirs
                if not name.startswith(".")
                and name.lower() not in {"peachvault", "peach-tidy"}
                and not _is_same_or_under_keys(
                    os.path.join(current, name), peach_root_keys
                )
            )
            for name in sorted(files):
                if found >= MAX_SCAN_FILES:
                    break
                path = os.path.join(current, name)
                default_meta = stored_meta.get(
                    os.path.abspath(path), {"chat_title": "", "caption": "", "added_at": 0}
                )
                if _file_kind(path):
                    pass
                elif _is_image_file(path) and _is_allowed_peach_image(path, default_meta):
                    pass
                else:
                    continue
                found += 1
                sources.setdefault(path, dict(default_meta))
            if found >= MAX_SCAN_FILES:
                break
    return list(sources.items())


def build_plan(config: Optional[OrganizeConfig] = None) -> dict:
    """Rebuild the organize plan from pending downloads and library roots."""
    global _plan_entries, _plan_generated_at, _plan_dirty
    config = config or _config
    if not config.enable or not _has_any_target_root(config):
        with _plan_lock:
            _plan_entries = []
            _plan_generated_at = time.time()
            _plan_dirty = False
        return get_plan(config)

    index_cache: Dict[str, _AuthorIndex] = {}

    def _index_for_root(target_root: str) -> _AuthorIndex:
        key = os.path.normcase(os.path.abspath(target_root)) if target_root else ""
        if key not in index_cache:
            index_cache[key] = _build_author_index(
                config,
                target_root=target_root,
                sub_dirs=_target_root_sub_dirs(config, target_root),
            )
        return index_cache[key]

    groups: Dict[str, List[Tuple[str, dict]]] = {}
    for source, meta in _iter_plan_sources(config):
        folder = _channel_folder(config, source, meta.get("chat_title", ""))
        groups.setdefault(folder, []).append((source, meta))

    has_peach_rule = any(
        isinstance(r, dict) and r.get("layout") == "peach_vault"
        for r in (config.media_rules or [])
    )
    peach_targets = None
    if has_peach_rule:
        from module.peach.transfer import TargetNames

        peach_targets = TargetNames()

    entries: List[dict] = []
    seen = set()
    for folder in sorted(groups):
        for entry in _build_group_entries(
            config, _index_for_root, groups[folder], peach_targets=peach_targets
        ):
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
    if rebuild and _plan_dirty and config.enable and _has_any_target_root(config):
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
            if (entry.get("rule_layout") or "by_author") == "by_author"
            and not entry["author"]
            and entry["status"] == "planned"
        ),
        "done": sum(1 for entry in entries if entry["status"] == "done"),
        "failed": sum(1 for entry in entries if entry["status"] == "failed"),
        "peach": sum(
            1
            for entry in entries
            if entry.get("rule_layout") == "peach_vault"
            and entry["status"] == "planned"
        ),
        "review": sum(
            1
            for entry in entries
            if entry.get("peach_review") and entry["status"] == "planned"
        ),
    }
    warning_parts: List[str] = []
    any_tag_write = config.write_audio_tags or any(
        isinstance(r, dict) and r.get("kind") == "audio" and r.get("write_audio_tags") is True
        for r in (config.media_rules or [])
    )
    if any_tag_write and MutagenFile is None:
        warning_parts.append("mutagen 未安装，音频标签不会写入；请执行 pip install mutagen")
    mount_health = check_mount_health(config)
    if not mount_health["ok"] and mount_health["error"]:
        warning_parts.append(mount_health["error"])
    warning_parts.extend(mount_health.get("warnings", []))
    warning = "；".join(warning_parts)

    return {
        "enabled": bool(config.enable and _has_any_target_root(config)),
        "sync_root": config.sync_root,
        "target_roots": _all_target_roots(config),
        "generated_at": generated_at,
        "warning": warning,
        "mount_health": mount_health,
        "summary": summary,
        "options": {
            "conflict_policy": config.conflict_policy,
            "fallback_move_on_tag_error": config.fallback_move_on_tag_error,
            "remote_mount_mode": config.remote_mount_mode,
            "verify_target_mode": _effective_verify_mode(config),
            "ffmpeg_available": bool(shutil.which("ffmpeg")),
        },
        "known_authors": _known_authors(config, entries),
        "media_rules": list(config.media_rules or []),
        "channel_profiles": list(config.channel_profiles or []),
        "available_channels": list_available_channels(config),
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
    base_root = config.sync_root
    if not base_root:
        roots = _all_target_roots(config)
        base_root = roots[0] if roots else os.path.abspath(".")
    return os.path.join(base_root, config.backup_dir)


def _backup_root(config: OrganizeConfig) -> str:
    base = _backup_base_dir(config)
    peach_data_dir = ""
    try:
        from module.peach.service import get_service

        peach_data_dir = str(
            getattr(getattr(get_service(), "config", None), "data_dir", "") or ""
        )
    except Exception:
        peach_data_dir = ""

    while True:
        batch_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid4().hex[:8]}"
        candidate = os.path.join(base, batch_id)
        if os.path.exists(candidate):
            continue
        if peach_data_dir and os.path.exists(
            os.path.join(peach_data_dir, f"undo_log_{batch_id}.csv")
        ):
            continue
        return candidate


def _write_backup_manifest(backup_root: str, results: List[dict]) -> None:
    items = []
    abs_backup_root = os.path.abspath(backup_root)
    for entry in results:
        backup_path = entry.get("backup", "")
        if entry.get("status") != "done" or not backup_path:
            continue
        if entry.get("rule_layout") == "peach_vault":
            try:
                if (
                    os.path.commonpath(
                        [abs_backup_root, os.path.abspath(backup_path)]
                    )
                    != abs_backup_root
                ):
                    continue
            except ValueError:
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


def _execute_peach_entry(
    config: OrganizeConfig,
    entry: dict,
    backup_root: str,
    *,
    policy: str,
) -> dict:
    """Execute a ``peach_vault`` entry using same-volume hardlink instant move with journal safety."""
    from module.peach.cleanup import Candidate, signature as peach_signature
    from module.peach.service import get_service
    from module.peach.transfer import MovePlan, append_undo_row_dedup, move_exclusive

    source = entry["source"]
    planned_target = entry["target"]
    target = planned_target
    effective_root = entry.get("target_root") or config.sync_root
    batch_id = os.path.basename(backup_root)

    if effective_root and not _is_path_within_root(target, effective_root):
        entry["status"] = "failed"
        entry["message"] = "目标路径超出 PeachVault 根目录，已拦截"
        return entry

    svc = get_service()
    raw_data_dir = getattr(getattr(svc, "config", None), "data_dir", "") or os.path.join(
        "log", "peach"
    )
    undo_log_path = Path(raw_data_dir) / f"undo_log_{batch_id}.csv"
    journal_task_id = f"direct-{batch_id}"

    with svc.task_lock:
        if not os.path.isfile(source):
            entry["status"] = "failed"
            entry["message"] = "源文件不存在"
            return entry

        stat_ok, stat_err = _verify_file_stat(source, entry.get("peach_src_stat"))
        if not stat_ok:
            entry["status"] = "failed"
            entry["message"] = stat_err
            return entry

        if os.path.exists(target):
            if _same_file(source, target):
                entry["status"] = "skipped"
                entry["message"] = "文件已在目标位置"
                return entry

            # PeachVault 严禁受 ASMR 远程挂载 size_only 影响，且必须在哈希前后锁定源件与保留件身份
            is_identical, match_mode, src_id_tuple, dst_id_tuple = _compare_media_content_verified(
                source, target, size_only=False
            )
            if match_mode == "changed" or src_id_tuple is None or dst_id_tuple is None:
                entry["status"] = "failed"
                entry["message"] = "去重比对期间源文件或目标保留件发生变化，已中止清理并保留双方文件"
                return entry
            entry["duplicate"] = is_identical
            if policy == "drop_source" or (
                is_identical and policy in ("dedupe", "rename")
            ):
                src_size = src_id_tuple[2]
                src_fp = f"{src_id_tuple[0]}:{src_id_tuple[1]}:{src_id_tuple[2]}:{src_id_tuple[3]}"
                dst_fp = f"{dst_id_tuple[0]}:{dst_id_tuple[1]}:{dst_id_tuple[2]}:{dst_id_tuple[3]}"
                src_path = Path(source)
                target_path = Path(target)
                archived_to_trash = False
                identity_changed_err = ""
                backup_ref = ""
                try:
                    src_resolved = src_path.resolve(strict=True)
                    dst_resolved = target_path.resolve(strict=True)
                except OSError as exc:
                    entry["status"] = "failed"
                    entry["message"] = f"清理前源文件或保留件已消失或不可访问，已中止清理: {exc}"
                    return entry

                try:
                    trash_root = svc.cleanup.root(src_resolved)
                    svc.cleanup.root(dst_resolved)
                    in_peach_mounts = True
                except ValueError:
                    trash_root = None
                    in_peach_mounts = False

                if in_peach_mounts and trash_root is not None:
                    try:
                        cand = Candidate(
                            path=src_resolved,
                            fingerprint=src_fp,
                            size=src_size,
                            keeper=dst_resolved,
                            keeper_fingerprint=dst_fp,
                        )
                        with closing(svc.cleanup.connect()) as db:
                            svc.cleanup.archive(db, cand)
                        archived_to_trash = True
                        backup_ref = str(trash_root / ".peach-tidy-trash")
                    except (ValueError, FileNotFoundError) as exc:
                        identity_changed_err = str(exc)
                    except (OSError, sqlite3.Error):
                        archived_to_trash = False

                if identity_changed_err:
                    entry["status"] = "failed"
                    entry["message"] = f"清理前身份校验未通过，已中止清理并保留现场: {identity_changed_err}"
                    return entry

                if not archived_to_trash:
                    # 回退本地备份前再次核对源件与保留件身份，严禁降级删除已替换文件
                    if _stat_identity_tuple(source) != src_id_tuple or _stat_identity_tuple(target) != dst_id_tuple:
                        entry["status"] = "failed"
                        entry["message"] = "清理回退前源文件或保留件发生变化，已中止清理并保留双方文件"
                        return entry
                    try:
                        # 避免 PeachVault 重复文件回退写入 ASMR sync_root/.organize_backup
                        dup_backup_root = backup_root
                        if effective_root and os.path.normcase(
                            os.path.abspath(effective_root)
                        ) != os.path.normcase(os.path.abspath(config.sync_root or "")):
                            dup_backup_root = os.path.join(
                                effective_root, config.backup_dir, batch_id
                            )
                        backup_ref = _backup_file(source, dup_backup_root)
                        if _stat_identity_tuple(source) != src_id_tuple or _stat_identity_tuple(target) != dst_id_tuple:
                            entry["status"] = "failed"
                            entry["message"] = "移除前源文件或保留件发生变化，已保留双方文件"
                            return entry
                        os.remove(source)
                    except Exception as exc:
                        entry["status"] = "failed"
                        entry["message"] = f"清理重复源文件失败: {exc}"
                        return entry

                # 若重复视频附带独有配套文件（如字幕/封面），且目标旁无同名文件，则按完整事务自动归入并支持回滚
                moved_unique_companions = 0
                skipped_dup_companions = 0
                unique_comp_errors: List[str] = []
                if is_identical and entry.get("kind") == "video" and entry.get("peach_companions"):
                    planned_comp_stats = entry.get("peach_companion_stats") or {}
                    orig_stem = src_path.stem
                    dst_stem = target_path.stem
                    dst_parent = target_path.parent
                    matched_roots = []
                    for r_root in svc.allowed_rollback_roots():
                        try:
                            src_path.resolve().relative_to(r_root)
                            matched_roots.append(r_root)
                        except ValueError:
                            continue
                    owning_root = max(matched_roots, key=lambda r: len(r.parts)) if matched_roots else None
                    for comp_str in entry.get("peach_companions") or []:
                        comp_src = Path(comp_str)
                        if not comp_src.is_file():
                            continue
                        c_ok, c_err = _verify_file_stat(comp_str, planned_comp_stats.get(comp_str))
                        if not c_ok:
                            unique_comp_errors.append(f"{comp_src.name}: {c_err}")
                            continue
                        suffix_part = _peach_companion_suffix(comp_src.name, orig_stem, comp_src.suffix)
                        comp_dst = dst_parent / f"{dst_stem}{suffix_part}"
                        if effective_root and not _is_path_within_root(str(comp_dst), effective_root):
                            unique_comp_errors.append(f"{comp_src.name}: 目标越界")
                            continue
                        if os.path.lexists(str(comp_dst)):
                            skipped_dup_companions += 1
                            continue
                        try:
                            comp_st = comp_src.stat(follow_symlinks=False)
                            if owning_root is not None and owning_root.is_dir():
                                rst = owning_root.stat(follow_symlinks=False)
                                if hasattr(svc.task_store, "record_batch_root_identity"):
                                    svc.task_store.record_batch_root_identity(
                                        undo_log_path.name, str(owning_root), dev=str(rst.st_dev), ino=str(rst.st_ino)
                                    )
                            c_seq = svc.task_store.next_journal_seq(journal_task_id)
                            svc.task_store.journal_intent(
                                journal_task_id,
                                c_seq,
                                src=str(comp_src),
                                dst=str(comp_dst),
                                src_dev=str(comp_st.st_dev),
                                src_ino=str(comp_st.st_ino),
                                src_size=int(comp_st.st_size),
                                src_mtime_ns=int(comp_st.st_mtime_ns),
                                undo_log=str(undo_log_path),
                                group_key=f"dup-comp-{journal_task_id}-{c_seq}",
                            )
                            comp_pub: Dict[str, Any] = {}

                            def _comp_hook(**kw: Any) -> None:
                                if kw.get("stage") == "published":
                                    comp_pub.update(kw)
                                svc.task_store.journal_update(journal_task_id, c_seq, **kw)

                            move_exclusive(
                                comp_src,
                                comp_dst,
                                expected_dev=str(comp_st.st_dev),
                                expected_ino=str(comp_st.st_ino),
                                expected_size=int(comp_st.st_size),
                                expected_mtime_ns=int(comp_st.st_mtime_ns),
                                journal_hook=_comp_hook,
                            )
                            d_dev = str(comp_pub.get("dst_dev") or "")
                            d_ino = str(comp_pub.get("dst_ino") or "")
                            d_size = int(comp_pub["dst_size"]) if comp_pub.get("dst_size") is not None else None
                            d_mtime = int(comp_pub["dst_mtime_ns"]) if comp_pub.get("dst_mtime_ns") is not None else None
                            if not d_dev or not d_ino:
                                c_after = comp_dst.stat(follow_symlinks=False)
                                d_dev, d_ino = str(c_after.st_dev), str(c_after.st_ino)
                                d_size, d_mtime = int(c_after.st_size), int(c_after.st_mtime_ns)
                            append_undo_row_dedup(
                                undo_log_path,
                                str(comp_dst),
                                str(comp_src),
                                dst_dev=d_dev,
                                dst_ino=d_ino,
                                dst_size=d_size,
                                dst_mtime_ns=d_mtime,
                            )
                            svc.task_store.commit_journal_and_metadata(journal_task_id, c_seq)
                            try:
                                svc.file_index.record_move(comp_src, comp_dst)
                            except Exception:
                                pass
                            moved_unique_companions += 1
                        except Exception as exc:
                            unique_comp_errors.append(f"{comp_src.name}: {exc}")

                try:
                    svc.task_store.mark_stale(
                        ["cleanup:duplicate", "clean-tags", "maintenance"]
                    )
                except Exception:
                    pass
                entry["backup"] = backup_ref
                entry["status"] = "done"
                if archived_to_trash:
                    if policy == "drop_source" and not is_identical:
                        entry["message"] = "已保留库内文件并将源文件移入 Peach 回收站（7 天内可恢复）"
                    elif match_mode == "mp3_audio":
                        entry["message"] = "与目标文件音频内容一致，已将重复源文件移入 Peach 回收站（7 天内可恢复）"
                    else:
                        entry["message"] = "与目标文件内容一致，已将重复源文件移入 Peach 回收站（7 天内可恢复）"
                else:
                    if policy == "drop_source" and not is_identical:
                        entry["message"] = f"已保留库内文件并移除待整理源文件（备份至 {backup_ref}）"
                    else:
                        entry["message"] = f"与目标文件内容一致，已清理重复源文件（备份至 {backup_ref}）"
                if moved_unique_companions:
                    entry["message"] += f"（同步归入独有配套文件 {moved_unique_companions} 个）"
                if skipped_dup_companions:
                    entry["message"] += f"（跳过目标已存在同名配套文件 {skipped_dup_companions} 个）"
                if unique_comp_errors:
                    entry["message"] += f"；配套文件未归入 {len(unique_comp_errors)} 个：{'，'.join(unique_comp_errors[:3])}"
                with _plan_lock:
                    _pending_sources.pop(source, None)
                history_store.record_organize(
                    batch_id=batch_id,
                    filename=entry.get("filename", ""),
                    kind=entry.get("kind", "video"),
                    author=entry.get("peach_category", ""),
                    channel_folder=entry.get("channel_folder", ""),
                    source=source,
                    target=target,
                    status="done",
                    message=entry["message"],
                    file_size=src_size,
                )
                return entry

            if not is_identical and policy == "rename":
                renamed_target, renamed_comp_map = _unique_group_target_paths(
                    target,
                    list(entry.get("peach_companions") or []),
                    Path(source).stem,
                )
                target = renamed_target
                entry["target"] = target
                entry["conflict"] = False
                if renamed_comp_map:
                    entry["peach_companion_targets"] = renamed_comp_map
            else:
                entry["status"] = "skipped"
                entry["message"] = (
                    "目标文件已存在且内容一致（可切换去重策略清理）"
                    if is_identical
                    else "目标文件已存在，未覆盖"
                )
                return entry

        if effective_root and not _is_path_within_root(target, effective_root):
            entry["status"] = "failed"
            entry["message"] = "目标路径超出 PeachVault 根目录，已拦截"
            return entry

        src_path = Path(source)
        dst_path = Path(target)
        try:
            before_st = src_path.stat(follow_symlinks=False)
        except OSError as exc:
            entry["status"] = "failed"
            entry["message"] = f"无法读取源文件属性: {exc}"
            return entry

        planned_stat = entry.get("peach_src_stat") or {}
        expected_plan = MovePlan(
            src=src_path,
            dst=dst_path,
            category=str(entry.get("peach_category") or ""),
            reason=str(entry.get("reason") or ""),
            size=int(planned_stat.get("size", before_st.st_size)),
            mtime_ns=int(planned_stat.get("mtime_ns", before_st.st_mtime_ns)),
        )

        # 第一阶段：整组预校验所有配套文件（任一缺失、变化、越界或预览后出现同名冲突，均在移动主视频前中止）
        orig_stem = src_path.stem
        dst_stem = dst_path.stem
        dst_parent = dst_path.parent
        target_changed = os.path.abspath(target) != os.path.abspath(planned_target)
        planned_comp_map = entry.get("peach_companion_targets") or {}
        planned_comp_stats = entry.get("peach_companion_stats") or {}
        companion_plans: List[Tuple[Path, Path, MovePlan, Any]] = []
        companion_precheck_errors: List[str] = []
        for comp_str in entry.get("peach_companions") or []:
            comp_src = Path(comp_str)
            if not comp_src.is_file():
                companion_precheck_errors.append(f"{comp_src.name}: 文件已不存在")
                continue
            c_ok, c_err = _verify_file_stat(comp_str, planned_comp_stats.get(comp_str))
            if not c_ok:
                companion_precheck_errors.append(f"{comp_src.name}: {c_err}")
                continue
            if not target_changed and comp_str in planned_comp_map:
                comp_dst = Path(planned_comp_map[comp_str])
            else:
                suffix_part = _peach_companion_suffix(
                    comp_src.name, orig_stem, comp_src.suffix
                )
                comp_dst = dst_parent / f"{dst_stem}{suffix_part}"
            if effective_root and not _is_path_within_root(
                str(comp_dst), effective_root
            ):
                companion_precheck_errors.append(f"{comp_src.name}: 目标越界")
                continue
            if os.path.lexists(str(comp_dst)):
                companion_precheck_errors.append(
                    f"{comp_src.name}: 目标已存在同名文件（{comp_dst.name}）"
                )
                continue
            try:
                comp_st = comp_src.stat(follow_symlinks=False)
            except OSError as exc:
                companion_precheck_errors.append(f"{comp_src.name}: {exc}")
                continue
            comp_plan_stat = planned_comp_stats.get(comp_str) or {}
            comp_expected = MovePlan(
                src=comp_src,
                dst=comp_dst,
                category=str(entry.get("peach_category") or ""),
                reason="配套文件",
                size=int(comp_plan_stat.get("size", comp_st.st_size)),
                mtime_ns=int(comp_plan_stat.get("mtime_ns", comp_st.st_mtime_ns)),
            )
            companion_plans.append((comp_src, comp_dst, comp_expected, comp_st))

        if companion_precheck_errors:
            entry["status"] = "failed"
            entry["message"] = (
                f"配套文件失败 {len(companion_precheck_errors)} 个（已中止整组移动，主视频保留在原处）："
                f"{'，'.join(companion_precheck_errors[:3])}"
            )
            return entry

        # 先持久化整组移动意图日志（统一 group_key，主视频含分类依据），再执行移动
        archive_meta_payload = (
            {
                "source_tag": str(entry.get("peach_source_tag") or ""),
                "channel_folder": str(entry.get("channel_folder") or ""),
                "source_name": str(entry.get("peach_source_name") or ""),
                "extra_hint": str(entry.get("peach_extra_hint") or ""),
                "detected_code": str(entry.get("peach_code") or ""),
                "category": str(entry.get("peach_category") or ""),
                "reason": str(entry.get("peach_base_reason") or entry.get("reason") or ""),
                "manual_override": bool(entry.get("peach_manual_override")),
            }
            if entry.get("kind") == "video"
            else None
        )
        seq = svc.task_store.next_journal_seq(journal_task_id)
        forward_group_key = f"fwd-{journal_task_id}-{seq}"
        group_journal_rows: List[Tuple[int, Path, Path, MovePlan, Optional[Dict[str, Any]]]] = []
        try:
            # 记录来源根目录卷身份（选择最长匹配根目录，与回滚侧 _owning_allowed_root 保持一致）
            src_resolved = src_path.resolve()
            matched_roots = []
            for r_root in svc.allowed_rollback_roots():
                try:
                    src_resolved.relative_to(r_root)
                    matched_roots.append(r_root)
                except ValueError:
                    continue
            if matched_roots:
                owning_root = max(matched_roots, key=lambda r: len(r.parts))
                if owning_root.is_dir():
                    try:
                        rst = owning_root.stat(follow_symlinks=False)
                        if hasattr(svc.task_store, "record_batch_root_identity"):
                            svc.task_store.record_batch_root_identity(
                                undo_log_path.name,
                                str(owning_root),
                                dev=str(rst.st_dev),
                                ino=str(rst.st_ino),
                            )
                        else:
                            svc.task_store.record_root_identity(
                                str(owning_root), dev=str(rst.st_dev), ino=str(rst.st_ino)
                            )
                    except OSError:
                        pass
            svc.task_store.journal_intent(
                journal_task_id,
                seq,
                src=str(src_path),
                dst=str(dst_path),
                src_dev=str(before_st.st_dev),
                src_ino=str(before_st.st_ino),
                src_size=int(before_st.st_size),
                src_mtime_ns=int(before_st.st_mtime_ns),
                undo_log=str(undo_log_path),
                group_key=forward_group_key,
                meta=archive_meta_payload,
            )
            group_journal_rows.append((seq, src_path, dst_path, expected_plan, before_st, archive_meta_payload))
            for comp_src, comp_dst, comp_expected, comp_st in companion_plans:
                comp_seq = svc.task_store.next_journal_seq(journal_task_id)
                svc.task_store.journal_intent(
                    journal_task_id,
                    comp_seq,
                    src=str(comp_src),
                    dst=str(comp_dst),
                    src_dev=str(comp_st.st_dev),
                    src_ino=str(comp_st.st_ino),
                    src_size=int(comp_st.st_size),
                    src_mtime_ns=int(comp_st.st_mtime_ns),
                    undo_log=str(undo_log_path),
                    group_key=forward_group_key,
                )
                group_journal_rows.append((comp_seq, comp_src, comp_dst, comp_expected, comp_st, None))
        except Exception as exc:
            entry["status"] = "failed"
            entry["message"] = f"写入移动日志失败，已中止移动以保护源文件: {exc}"
            return entry

        published_ids: Dict[int, Dict[str, Any]] = {}

        def _make_journal_hook(row_seq: int):
            def _hook(**kw: Any) -> None:
                if kw.get("stage") == "published":
                    published_ids[row_seq] = {
                        "dst_dev": str(kw.get("dst_dev") or ""),
                        "dst_ino": str(kw.get("dst_ino") or ""),
                        "dst_size": kw.get("dst_size"),
                        "dst_mtime_ns": kw.get("dst_mtime_ns"),
                    }
                svc.task_store.journal_update(journal_task_id, row_seq, **kw)
            return _hook

        # 第二阶段：成组移动；任一成员失败立即核验发布身份后反向撤回，原子结束未尝试成员
        from module.peach.transfer import _item_matches_undo_dst_identity

        moved_forward: List[Tuple[int, Path, Path, Dict[str, Any]]] = []
        failed_seq: Optional[int] = None
        move_mode = "fast"
        move_error = ""
        for idx_row, (row_seq, m_src, m_dst, m_expected, m_st, _) in enumerate(group_journal_rows):
            try:
                cur_mode = move_exclusive(
                    m_src,
                    m_dst,
                    expected=m_expected,
                    expected_dev=str(m_st.st_dev),
                    expected_ino=str(m_st.st_ino),
                    expected_size=int(m_st.st_size),
                    expected_mtime_ns=int(m_st.st_mtime_ns),
                    journal_hook=_make_journal_hook(row_seq),
                )
                if idx_row == 0:
                    move_mode = cur_mode
                pub_id = published_ids.get(row_seq) or {}
                moved_forward.append((row_seq, m_dst, m_src, dict(pub_id)))
            except (OSError, ValueError) as exc:
                failed_seq = row_seq
                move_error = f"{m_src.name}: {exc}"
                break

        if move_error:
            revert_errors: List[str] = []
            stage_map: Dict[int, Tuple[str, str]] = {}
            for r_seq, r_dst, r_src, pub_id in reversed(moved_forward):
                if not _item_matches_undo_dst_identity(r_dst, pub_id):
                    revert_errors.append(f"撤回前目标身份不符，已保留现场 {r_dst.name}")
                    stage_map[r_seq] = ("manual_review", "撤回前目标身份不符，已保留现场")
                    continue
                try:
                    move_exclusive(
                        r_dst,
                        r_src,
                        expected_dev=str(pub_id.get("dst_dev") or ""),
                        expected_ino=str(pub_id.get("dst_ino") or ""),
                        expected_size=int(pub_id["dst_size"]) if pub_id.get("dst_size") is not None else None,
                        expected_mtime_ns=int(pub_id["dst_mtime_ns"]) if pub_id.get("dst_mtime_ns") is not None else None,
                    )
                    stage_map[r_seq] = ("reverted", "同组其他文件失败，已自动撤回")
                except Exception as rev_exc:
                    revert_errors.append(f"撤回失败 {r_dst.name}: {rev_exc}")
                    stage_map[r_seq] = ("manual_review", str(rev_exc))

            # 同一事务内原子结束全组成员：区分 failed / reverted / manual_review / not_started
            updates: List[Tuple[int, str, str]] = []
            for row_seq, _, _, _, _, _ in group_journal_rows:
                if row_seq in stage_map:
                    updates.append((row_seq, stage_map[row_seq][0], stage_map[row_seq][1]))
                elif row_seq == failed_seq:
                    updates.append((row_seq, "failed", move_error))
                else:
                    updates.append((row_seq, "not_started", f"同组前序文件失败，未执行：{move_error}"))
            if hasattr(svc.task_store, "update_journal_stages_atomic"):
                try:
                    svc.task_store.update_journal_stages_atomic(journal_task_id, updates)
                except Exception:
                    pass
            else:
                for row_seq, st_name, st_err in updates:
                    try:
                        svc.task_store.journal_update(journal_task_id, row_seq, stage=st_name, error=st_err)
                    except Exception:
                        pass

            entry["status"] = "failed"
            msg = f"移动失败: {move_error}"
            if moved_forward and not revert_errors:
                msg += "（已自动撤回同组已移动文件，保留原处）"
            elif revert_errors:
                msg += "；" + "；".join(revert_errors)
            entry["message"] = msg
            return entry

        # 第三阶段：整组移动成功后写入回滚 CSV，并在单一 SQLite 事务内原子提交 journal + archive_metadata
        row_stats: Dict[int, Tuple[str, str, Optional[int], Optional[int]]] = {}
        for row_seq, _, m_dst, _, _, _ in group_journal_rows:
            pub_id = published_ids.get(row_seq) or {}
            if pub_id.get("dst_dev") and pub_id.get("dst_ino"):
                row_stats[row_seq] = (
                    str(pub_id["dst_dev"]),
                    str(pub_id["dst_ino"]),
                    int(pub_id["dst_size"]) if pub_id.get("dst_size") is not None else None,
                    int(pub_id["dst_mtime_ns"]) if pub_id.get("dst_mtime_ns") is not None else None,
                )
            else:
                try:
                    m_st = m_dst.stat(follow_symlinks=False)
                    row_stats[row_seq] = (
                        str(m_st.st_dev),
                        str(m_st.st_ino),
                        int(m_st.st_size),
                        int(m_st.st_mtime_ns),
                    )
                except OSError:
                    row_stats[row_seq] = ("", "", None, None)

        undo_error = ""
        for row_seq, m_src, m_dst, _, _, _ in group_journal_rows:
            d_dev, d_ino, d_size, d_mtime = row_stats[row_seq]
            try:
                append_undo_row_dedup(
                    undo_log_path,
                    str(m_dst),
                    str(m_src),
                    dst_dev=d_dev,
                    dst_ino=d_ino,
                    dst_size=d_size,
                    dst_mtime_ns=d_mtime,
                )
            except Exception as exc:
                # 保留 move_journal 的 published 记录（含 meta_json），供启动/人工核对自动补齐 CSV 与分类元数据
                undo_error = str(exc)
                break

        if undo_error:
            entry["backup"] = str(undo_log_path)
            entry["status"] = "failed"
            entry["message"] = (
                f"文件已移动至 {target}，但写入回滚日志失败（已保留移动事务记录待恢复）：{undo_error}"
            )
            return entry

        commit_errors: List[str] = []
        for row_seq, m_src, m_dst, _, _, meta_payload in group_journal_rows:
            d_dev, d_ino, d_size, d_mtime = row_stats[row_seq]
            try:
                if meta_payload is not None:
                    commit_meta = dict(meta_payload)
                    commit_meta["current_path"] = str(m_dst)
                    commit_meta["original_path"] = str(m_src)
                    svc.task_store.commit_journal_and_metadata(
                        journal_task_id,
                        row_seq,
                        archive_meta=commit_meta,
                        dst_dev=d_dev,
                        dst_ino=d_ino,
                        dst_size=d_size or 0,
                        dst_mtime_ns=d_mtime or 0,
                    )
                else:
                    svc.task_store.commit_journal_and_metadata(journal_task_id, row_seq)
            except Exception as exc:
                # 严禁静默吞掉数据库提交异常：保留 published 日志并明确报错，阻止错误复核
                commit_errors.append(f"{m_dst.name}: {exc}")
                continue
            try:
                svc.file_index.record_move(m_src, m_dst)
            except Exception:
                pass

        if commit_errors:
            entry["backup"] = str(undo_log_path)
            entry["status"] = "failed"
            entry["message"] = (
                f"文件已移动至 {target}，但分类元数据/事务提交失败（已保留恢复日志，请重启或核对恢复）："
                f"{'，'.join(commit_errors[:3])}"
            )
            return entry

        moved_companions = len(companion_plans)
        companion_errors: List[str] = []

        try:
            svc.task_store.mark_stale(["cleanup:duplicate", "clean-tags", "maintenance"])
        except Exception:
            pass

    _cleanup_sidecar_info_json(config, source)
    try:
        file_size = os.path.getsize(target)
    except OSError:
        file_size = 0

    mode_label = "同卷硬链接秒移" if move_mode == "fast" else "跨卷独占复制移动"
    msg = f"已{mode_label}至 {target}"
    if moved_companions:
        msg += f"（同步移动配套文件 {moved_companions} 个）"
    if companion_errors:
        msg += f"；配套文件失败 {len(companion_errors)} 个：{'，'.join(companion_errors[:3])}"
        entry["status"] = "failed"
    else:
        entry["status"] = "done"
    entry["backup"] = str(undo_log_path)
    entry["message"] = msg
    with _plan_lock:
        _pending_sources.pop(source, None)
    history_store.record_organize(
        batch_id=batch_id,
        filename=entry.get("filename", ""),
        kind=entry.get("kind", "video"),
        author=entry.get("peach_category", ""),
        channel_folder=entry.get("channel_folder", ""),
        source=source,
        target=target,
        status=entry["status"],
        message=entry["message"],
        file_size=file_size,
        sha256="",
    )
    return entry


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
    if policy not in VALID_EXEC_CONFLICT_POLICIES:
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

    if not target or entry.get("rule_layout") == "skip":
        entry["status"] = "skipped"
        entry["message"] = entry.get("reason") or "规则设置为跳过整理"
        return entry

    if entry.get("rule_layout") == "peach_vault":
        return _execute_peach_entry(config, entry, backup_root, policy=policy)

    if os.path.exists(target):
        if _same_file(source, target):
            entry["status"] = "skipped"
            entry["message"] = "文件已在目标位置"
            return entry

        is_identical, match_mode = _compare_media_content(
            source, target, size_only=config.remote_mount_mode
        )
        entry["duplicate"] = is_identical
        if policy == "drop_source" or (is_identical and policy in ("dedupe", "rename")):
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
            if policy == "drop_source" and not is_identical:
                entry["message"] = f"已保留库内文件并移除待整理源文件（备份至 {backup}）"
            elif match_mode == "mp3_audio":
                entry["message"] = f"与目标文件音频内容一致（仅 ID3 标签/封面不同），已清理重复源文件（备份至 {backup}）"
            else:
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
    entry_write_tags = entry.get("write_audio_tags")
    if entry_write_tags is None:
        entry_write_tags = config.write_audio_tags
    if (
        entry["kind"] == "audio"
        and entry_write_tags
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

    _cleanup_sidecar_info_json(config, source)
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


def _peach_undo_log_for_batch(backup_root: str) -> Optional[Path]:
    try:
        from module.peach.service import get_service

        raw_data_dir = getattr(getattr(get_service(), "config", None), "data_dir", "") or os.path.join(
            "log", "peach"
        )
        return Path(raw_data_dir) / f"undo_log_{os.path.basename(backup_root)}.csv"
    except Exception:
        return None


def _begin_peach_batch(selected: List[dict], backup_root: str) -> Optional[Path]:
    if not any(item.get("rule_layout") == "peach_vault" for item in selected):
        return None
    undo_log_path = _peach_undo_log_for_batch(backup_root)
    if undo_log_path is None:
        return None
    try:
        from module.peach.service import get_service
        from module.peach.transfer import mark_undo_batch_status

        mark_undo_batch_status(
            undo_log_path,
            "running",
            task_store=get_service().task_store,
            extra={"batch_id": os.path.basename(backup_root)},
        )
    except Exception:
        return None
    return undo_log_path


def _finish_peach_batch(undo_log_path: Optional[Path]) -> None:
    if undo_log_path is None:
        return
    try:
        from module.peach.service import get_service
        from module.peach.transfer import mark_undo_batch_status

        svc = get_service()
        incomplete = svc.task_store.journal_incomplete_counts_for_undo_log(str(undo_log_path))
        if incomplete:
            mark_undo_batch_status(undo_log_path, "needs_review", task_store=svc.task_store)
        elif undo_log_path.is_file() and undo_log_path.stat().st_size > 0:
            mark_undo_batch_status(undo_log_path, "ready", task_store=svc.task_store)
        else:
            state_path = undo_log_path.with_name(f"{undo_log_path.name}.state.json")
            state_path.unlink(missing_ok=True)
            svc.task_store.delete_undo_batch(undo_log_path.name)
    except Exception:
        pass


def execute_plan(
    config: Optional[OrganizeConfig] = None,
    entry_ids: Optional[List[str]] = None,
    *,
    conflict_policy: Optional[str] = None,
    fallback_move_on_tag_error: Optional[bool] = None,
) -> dict:
    """Execute planned entries synchronously and return per-entry results."""
    config = config or _config
    if not config.enable or not _has_any_target_root(config):
        return {
            "ok": False,
            "message": "整理功能未启用或未配置目标同步库",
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
            and (entry_ids is None or entry["id"] in entry_ids)
        ]
    if not selected:
        return {
            "ok": True,
            "message": "没有待执行的整理项",
            "results": [],
            "plan": get_plan(config, rebuild=False),
        }

    backup_root = _backup_root(config)
    peach_undo_log = _begin_peach_batch(selected, backup_root)
    try:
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
    finally:
        _finish_peach_batch(peach_undo_log)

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
    if executed > 0:
        media_server.trigger_refresh_async()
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
    if not config.enable or not _has_any_target_root(config):
        return {
            "ok": False,
            "started": False,
            "message": "整理功能未启用或未配置目标同步库",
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
                and (entry_ids is None or entry["id"] in entry_ids)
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
        peach_undo_log = _begin_peach_batch(selected, backup_root)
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
            _finish_peach_batch(peach_undo_log)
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
                final_done = _exec_state["done"]
            if final_done > 0:
                media_server.trigger_refresh_async()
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
    if not config.enable or not _has_any_target_root(config):
        return {
            "ok": False,
            "message": "整理功能未启用或未配置目标同步库",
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
            _apply_author(
                config,
                target_entry,
                new_author,
                1.0,
                "手动指定作者",
                manual_override=True,
            )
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
                if (
                    other is target_entry
                    or other["status"] != "planned"
                    or (other.get("rule_layout") or "by_author") != "by_author"
                ):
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


def bulk_update_entries_author(
    entry_ids: List[str],
    author: str,
    *,
    save_pattern: str = "",
    save_channel_rule: bool = False,
    config: Optional[OrganizeConfig] = None,
) -> dict:
    """Batch-assign an author to multiple planned entries and optionally save a pattern rule."""
    config = config or _config
    if not config.enable or not _has_any_target_root(config):
        return {
            "ok": False,
            "message": "整理功能未启用或未配置目标同步库",
            "updated": 0,
            "propagated": 0,
            "plan": get_plan(config, rebuild=False),
        }

    id_set = {str(eid).strip() for eid in (entry_ids or []) if str(eid).strip()}
    if not id_set:
        return {
            "ok": False,
            "message": "请至少选择一个待整理条目",
            "updated": 0,
            "propagated": 0,
            "plan": get_plan(config, rebuild=False),
        }

    new_author = _normalize(author)
    pattern_clean = (save_pattern or "").strip()
    compiled_pat = None
    if pattern_clean:
        try:
            compiled_pat = re.compile(pattern_clean, re.I)
        except re.error as exc:
            return {
                "ok": False,
                "message": f"命名模板正则无效: {exc}",
                "updated": 0,
                "propagated": 0,
                "plan": get_plan(config, rebuild=False),
            }

    updated = 0
    propagated = 0
    touched_channels = set()
    saved_notes: List[str] = []

    with _plan_lock:
        for item in _plan_entries:
            if item["id"] in id_set and item["status"] == "planned":
                if new_author:
                    _apply_author(
                        config,
                        item,
                        new_author,
                        1.0,
                        "批量手动指定作者",
                        manual_override=True,
                    )
                else:
                    _apply_author(config, item, "", 0.0, "已重置为未整理")
                updated += 1
                if item.get("channel_folder"):
                    touched_channels.add(item["channel_folder"])

        if updated == 0:
            return {
                "ok": False,
                "message": "未找到可修改的待执行条目",
                "updated": 0,
                "propagated": 0,
                "plan": get_plan(config, rebuild=False),
            }

        rules_changed = False
        if new_author and (pattern_clean or (save_channel_rule and len(touched_channels) == 1)):
            rules = _load_rules(config)
            if pattern_clean:
                rules["pattern_rules"][pattern_clean] = new_author
                rules_changed = True
                saved_notes.append(f"命名模板 {pattern_clean} → {new_author}")
            if save_channel_rule and len(touched_channels) == 1:
                ch_folder = next(iter(touched_channels))
                rules["channel_authors"][ch_folder] = new_author
                rules_changed = True
                saved_notes.append(f"频道「{ch_folder}」默认作者")
            if rules_changed:
                _save_rules(config, rules)

        if compiled_pat is not None and new_author:
            for other in _plan_entries:
                if (
                    other["status"] != "planned"
                    or other["author"]
                    or (other.get("rule_layout") or "by_author") != "by_author"
                ):
                    continue
                fname = other.get("filename", "")
                stem = os.path.splitext(fname)[0]
                if compiled_pat.search(fname) or compiled_pat.search(stem):
                    _apply_author(config, other, new_author, 0.95, "命中命名模板规则")
                    propagated += 1

    _persist_plan(config)
    msg = (
        f"已将 {updated} 项归类到「{new_author}」"
        if new_author
        else f"已将 {updated} 项重置为未整理"
    )
    if saved_notes:
        msg += f"（已保存：{'、'.join(saved_notes)}）"
    if propagated:
        msg += f"，并自动同步命中其余 {propagated} 项"

    return {
        "ok": True,
        "message": msg,
        "updated": updated,
        "propagated": propagated,
        "plan": get_plan(config, rebuild=False),
    }


def update_entry_peach_category(
    entry_id: str,
    category: str,
    *,
    config: Optional[OrganizeConfig] = None,
) -> dict:
    """Manually override a planned ``peach_vault`` entry's target category."""
    config = config or _config
    if not config.enable or not _has_any_target_root(config):
        return {
            "ok": False,
            "message": "整理功能未启用或未配置目标同步库",
            "entry": None,
            "plan": get_plan(config, rebuild=False),
        }

    clean_category = str(category or "").strip()
    if clean_category not in _PEACH_VAULT_CATEGORIES_SET:
        return {
            "ok": False,
            "message": f"无效的 Peach 分类：{clean_category}",
            "entry": None,
            "plan": get_plan(config, rebuild=False),
        }

    from module.peach.classifier import IMAGE_LIBRARY, video_folder

    with _plan_lock:
        target_entry = next(
            (
                item
                for item in _plan_entries
                if item["id"] == entry_id
                and item["status"] == "planned"
                and item.get("rule_layout") == "peach_vault"
            ),
            None,
        )
        if target_entry is None:
            return {
                "ok": False,
                "message": "未找到可修改的待执行 Peach 条目",
                "entry": None,
                "plan": get_plan(config, rebuild=False),
            }

        effective_root = target_entry.get("target_root") or config.sync_root
        source_tag = _sanitize_peach_source_tag(
            target_entry.get("peach_source_tag", "")
        )
        by_author = _as_bool_default(target_entry.get("peach_by_author"), True)
        source_name = (
            target_entry.get("peach_source_name")
            if "peach_source_name" in target_entry
            else (target_entry.get("channel_folder") or source_tag or "未分类")
        )
        rel_str = str(target_entry.get("peach_rel_parent") or "").strip()
        rel_parent = Path(rel_str) if rel_str else Path(".")
        dst_name = os.path.basename(
            target_entry.get("target")
            or target_entry.get("filename")
            or target_entry["source"]
        )

        if clean_category == IMAGE_LIBRARY:
            safe_source = _sanitize_peach_source_tag(source_name) or "未分类"
            if target_entry.get("peach_image_set") and rel_str:
                dst_dir = Path(effective_root) / IMAGE_LIBRARY / "套图" / safe_source / rel_parent
            else:
                dst_dir = Path(effective_root) / IMAGE_LIBRARY / "散图" / safe_source
        else:
            try:
                dst_dir = video_folder(
                    Path(effective_root),
                    clean_category,
                    source_name=source_name,
                    relative=rel_parent,
                    source_tag=source_tag,
                    by_author=by_author,
                )
            except ValueError as exc:
                return {
                    "ok": False,
                    "message": f"目标路径非法：{exc}",
                    "entry": None,
                    "plan": get_plan(config, rebuild=False),
                }

        new_target = str(dst_dir / dst_name)
        if not _is_path_within_root(new_target, effective_root):
            return {
                "ok": False,
                "message": "目标路径超出 PeachVault 根目录，已拦截",
                "entry": None,
                "plan": get_plan(config, rebuild=False),
            }

        target_entry["peach_category"] = clean_category
        target_entry["peach_review"] = False
        target_entry["peach_manual_override"] = True
        target_entry["peach_base_reason"] = f"手动指定 Peach 分类：{clean_category}"
        target_entry["confidence"] = 1.0
        target_entry["target"] = new_target

        orig_stem = Path(target_entry["source"]).stem
        dst_stem = Path(new_target).stem
        new_comp_map: Dict[str, str] = {}
        for comp_str in target_entry.get("peach_companions") or []:
            comp_name = Path(comp_str).name
            suffix_part = _peach_companion_suffix(
                comp_name, orig_stem, Path(comp_str).suffix
            )
            new_comp_map[comp_str] = str(Path(new_target).parent / f"{dst_stem}{suffix_part}")
        target_entry["peach_companion_targets"] = new_comp_map

        _finalize_peach_entry_target(
            config, target_entry, f"手动指定 Peach 分类：{clean_category}"
        )
        updated_snapshot = dict(target_entry)

    _persist_plan(config)
    return {
        "ok": True,
        "message": f"已更新 Peach 分类为「{clean_category}」",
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


def _thumb_cache_dir(config: OrganizeConfig) -> str:
    return os.path.join(os.path.dirname(_plan_file_path(config)), "thumb_cache")


def _extract_audio_cover(path: str) -> Optional[Tuple[bytes, str]]:
    """Extract embedded cover image from MP3/FLAC/M4A files via mutagen."""
    if MutagenFile is None:
        return None
    try:
        audio = MutagenFile(path)
    except Exception:
        return None
    if audio is None:
        return None

    # 1) FLAC pictures
    pictures = getattr(audio, "pictures", None)
    if pictures:
        pic = pictures[0]
        if getattr(pic, "data", None):
            return bytes(pic.data), (getattr(pic, "mime", "") or "image/jpeg")

    tags = getattr(audio, "tags", None)
    if tags is None:
        return None

    # 2) ID3 APIC frames (MP3 / AIFF)
    for key in list(tags.keys()):
        if str(key).startswith("APIC"):
            frame = tags.get(key)
            if frame is not None and getattr(frame, "data", None):
                return bytes(frame.data), (getattr(frame, "mime", "") or "image/jpeg")

    # 3) MP4/M4A covr atom
    covr = tags.get("covr")
    if covr:
        first = covr[0]
        raw = bytes(first)
        if raw:
            mime = "image/png" if raw[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
            return raw, mime

    return None


def _probe_video_duration(path: str) -> Optional[float]:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                path,
            ],
            capture_output=True,
            text=True,
            timeout=6,
            check=False,
        )
        val = float((proc.stdout or "").strip())
        return val if val > 0 else None
    except Exception:
        return None


_THUMB_FFMPEG_SEMAPHORE = threading.Semaphore(2)
MAX_THUMB_CACHE_FILES = 500


def _prune_thumb_cache(cache_dir: str, max_files: int = MAX_THUMB_CACHE_FILES) -> None:
    """Evict oldest cached thumbnails when cache exceeds ``max_files``."""
    try:
        entries = []
        with os.scandir(cache_dir) as it:
            for de in it:
                if de.is_file() and de.name.endswith((".jpg", ".png")):
                    try:
                        entries.append((de.stat().st_mtime, de.path))
                    except OSError:
                        pass
        if len(entries) <= max_files:
            return
        entries.sort(key=lambda item: item[0])
        target_keep = max(100, int(max_files * 0.8))
        for _, path in entries[: len(entries) - target_keep]:
            try:
                os.remove(path)
            except OSError:
                pass
    except OSError:
        pass


def _extract_video_keyframe(path: str, slot: int = 0) -> Optional[bytes]:
    """Extract a 320px-wide JPEG keyframe from a video using ffmpeg fast-seek."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None

    slot = max(0, min(int(slot), 2))
    duration = _probe_video_duration(path)
    if duration and duration > 4:
        ratios = (0.04, 0.22, 0.55)
        seek_sec = max(0.5, min(duration - 1.0, duration * ratios[slot]))
    else:
        fallbacks = (1.5, 25.0, 90.0)
        seek_sec = fallbacks[slot]

    def _run_ffmpeg(ts: float) -> Optional[bytes]:
        try:
            with _THUMB_FFMPEG_SEMAPHORE:
                proc = subprocess.run(
                    [
                        ffmpeg,
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-ss",
                        f"{ts:.2f}",
                        "-i",
                        path,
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

    data = _run_ffmpeg(seek_sec)
    if data is None and seek_sec > 0:
        data = _run_ffmpeg(0.0)
    return data


def get_entry_thumbnail(
    entry_id: str,
    slot: int = 0,
    config: Optional[OrganizeConfig] = None,
) -> Optional[Tuple[bytes, str]]:
    """Return cached or freshly extracted ``(image_bytes, mime_type)`` for a plan entry."""
    config = config or _config
    found = get_entry_source_path(entry_id)
    if not found:
        return None
    file_path, kind = found
    slot = max(0, min(int(slot), 2)) if kind == "video" else 0

    try:
        st = os.stat(file_path)
        sig = f"{os.path.abspath(file_path)}|{st.st_size}|{int(st.st_mtime)}|{slot}"
    except OSError:
        return None

    cache_dir = _thumb_cache_dir(config)
    cache_key = hashlib.sha1(sig.encode("utf-8")).hexdigest()[:20]
    cache_jpg = os.path.join(cache_dir, f"{cache_key}.jpg")
    cache_png = os.path.join(cache_dir, f"{cache_key}.png")
    for cached_path, mime in ((cache_jpg, "image/jpeg"), (cache_png, "image/png")):
        if os.path.isfile(cached_path) and os.path.getsize(cached_path) > 0:
            try:
                with open(cached_path, "rb") as fh:
                    return fh.read(), mime
            except OSError:
                pass

    extracted: Optional[Tuple[bytes, str]] = None
    if kind == "image":
        ext = _file_extension(file_path)
        mime_map = {
            "jpg": "image/jpeg",
            "jpeg": "image/jpeg",
            "png": "image/png",
            "webp": "image/webp",
            "gif": "image/gif",
            "bmp": "image/bmp",
            "avif": "image/avif",
            "heic": "image/heic",
            "tiff": "image/tiff",
        }
        try:
            with open(file_path, "rb") as fh:
                return fh.read(), mime_map.get(ext, "application/octet-stream")
        except OSError:
            return None
    if kind == "audio":
        extracted = _extract_audio_cover(file_path)
    else:
        raw_jpg = _extract_video_keyframe(file_path, slot=slot)
        if raw_jpg:
            extracted = (raw_jpg, "image/jpeg")

    if not extracted:
        return None

    img_bytes, mime = extracted
    target_cache = cache_png if "png" in mime.lower() else cache_jpg
    try:
        os.makedirs(cache_dir, exist_ok=True)
        tmp_path = target_cache + ".tmp"
        with open(tmp_path, "wb") as fh:
            fh.write(img_bytes)
        os.replace(tmp_path, target_cache)
        _prune_thumb_cache(cache_dir)
    except OSError:
        pass
    return img_bytes, mime


def get_rules(config: Optional[OrganizeConfig] = None) -> dict:
    """Return saved user rules alongside config.yaml defaults."""
    config = config or _config
    saved = _load_rules(config)
    return {
        "author_aliases": saved.get("author_aliases", {}),
        "channel_authors": saved.get("channel_authors", {}),
        "pattern_rules": saved.get("pattern_rules", {}),
        "config_author_aliases": dict(config.author_aliases or {}),
        "config_channel_authors": dict(config.channel_authors or {}),
        "config_pattern_rules": dict(config.pattern_rules or {}),
        "source_markers": list(config.source_markers or []),
        "media_rules": list(config.media_rules or []),
        "channel_profiles": list(config.channel_profiles or []),
        "available_channels": list_available_channels(config),
    }


def upsert_rule(
    rule_type: str,
    key: str,
    value: str,
    config: Optional[OrganizeConfig] = None,
) -> dict:
    """Add or update an author alias, channel default author, or filename regex rule."""
    config = config or _config
    section_map = {
        "author_alias": "author_aliases",
        "author_aliases": "author_aliases",
        "channel_author": "channel_authors",
        "channel_authors": "channel_authors",
        "pattern_rule": "pattern_rules",
        "pattern_rules": "pattern_rules",
    }
    section = section_map.get((rule_type or "").strip())
    clean_key = (key or "").strip() if section == "pattern_rules" else _normalize(key)
    clean_value = _normalize(value)
    if not section:
        return {"ok": False, "message": "无效的规则类型", "rules": get_rules(config)}
    if not clean_key or not clean_value:
        return {"ok": False, "message": "规则键和目标作者不能为空", "rules": get_rules(config)}
    if section == "author_aliases" and clean_key.casefold() == clean_value.casefold():
        return {"ok": False, "message": "别名与正式作者不能相同", "rules": get_rules(config)}
    if section == "pattern_rules":
        try:
            re.compile(clean_key, re.I)
        except re.error as exc:
            return {
                "ok": False,
                "message": f"正则表达式语法错误: {exc}",
                "rules": get_rules(config),
            }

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
    """Delete a persisted author alias, channel default author, or regex pattern rule."""
    config = config or _config
    section_map = {
        "author_alias": "author_aliases",
        "author_aliases": "author_aliases",
        "channel_author": "channel_authors",
        "channel_authors": "channel_authors",
        "pattern_rule": "pattern_rules",
        "pattern_rules": "pattern_rules",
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
    if not _has_any_target_root(config) and not os.path.isabs(config.backup_dir):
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


def _trusted_canonical_authors(config: OrganizeConfig) -> set:
    """Return lowercased canonical authors that already exist in library dirs or explicit rules."""
    trusted = set()
    for target_root in _all_target_roots(config, include_peach=False):
        for sub_dir in _target_root_sub_dirs(config, target_root):
            root = os.path.join(target_root, sub_dir) if sub_dir else target_root
            if not os.path.isdir(root):
                continue
            for name in os.listdir(root):
                if not _is_excluded_author_dir(name, config) and os.path.isdir(
                    os.path.join(root, name)
                ):
                    norm = _normalize(name).casefold()
                    if norm:
                        trusted.add(norm)

    saved_rules = _load_rules(config)
    for mapping in (
        config.author_aliases or {},
        config.channel_authors or {},
        config.pattern_rules or {},
        saved_rules.get("author_aliases", {}),
        saved_rules.get("channel_authors", {}),
        saved_rules.get("pattern_rules", {}),
    ):
        for canonical in mapping.values():
            norm = _normalize(canonical).casefold()
            if norm:
                trusted.add(norm)

    for rule in config.media_rules or []:
        if isinstance(rule, dict):
            norm = _normalize(rule.get("fixed_author", "")).casefold()
            if norm:
                trusted.add(norm)
    return trusted


def select_auto_organize_entry_ids(
    plan: dict,
    config: Optional[OrganizeConfig] = None,
) -> List[str]:
    """Select only high-confidence, conflict-free planned entries safe for auto-organizing.

    By default (``auto_organize_existing_only=True``), entries whose author does
    not match an existing library directory or explicit saved rule are held back
    for manual review to avoid creating spurious folders for untagged media.
    Deterministic channel/flat rules (``by_channel`` / ``flat``) are always eligible.
    """
    config = config or _config
    min_conf = float(getattr(config, "auto_organize_min_confidence", 0.95))
    existing_only = bool(getattr(config, "auto_organize_existing_only", True))
    trusted = _trusted_canonical_authors(config) if existing_only else set()

    selected: List[str] = []
    for entry in plan.get("entries") or []:
        if entry.get("status") != "planned":
            continue
        if entry.get("action") != "move":
            continue
        if entry.get("conflict"):
            continue
        if float(entry.get("confidence") or 0.0) < min_conf:
            continue
        layout = entry.get("rule_layout") or "by_author"
        if layout == "peach_vault":
            if (
                not entry.get("peach_review")
                and entry.get("peach_category") in PEACH_AUTO_ORGANIZE_CATEGORIES
            ):
                selected.append(entry["id"])
            continue
        if layout in ("by_channel", "flat"):
            selected.append(entry["id"])
            continue
        author = _normalize(entry.get("author", ""))
        if not author:
            continue
        if existing_only and author.casefold() not in trusted:
            continue
        selected.append(entry["id"])
    return selected


def get_scheduler_status() -> dict:
    """Return a snapshot of the auto-organize / backup-cleanup scheduler."""
    with _scheduler_lock:
        return dict(_scheduler_state)


def run_scheduled_maintenance(
    *,
    config: Optional[OrganizeConfig] = None,
    force_organize: bool = False,
    force_cleanup: bool = False,
) -> dict:
    """Execute one cycle of conservative auto-organizing and/or expired backup cleanup."""
    config = config or _config
    now = time.time()

    with _exec_lock:
        if _exec_state["running"]:
            return {
                "ok": False,
                "message": "已有手动整理任务正在执行，本次自动维护已跳过",
                "organized": 0,
                "held_for_review": 0,
                "cleaned_batches": 0,
                "freed_size": "0 B",
                "status": get_scheduler_status(),
            }

    if not _scheduler_lock.acquire(blocking=False):
        return {
            "ok": False,
            "message": "自动维护任务正在执行中，请稍候",
            "organized": 0,
            "held_for_review": 0,
            "cleaned_batches": 0,
            "freed_size": "0 B",
            "status": get_scheduler_status(),
        }

    organized_count = 0
    held_for_review = 0
    cleaned_batches = 0
    freed_size = "0 B"
    notes: List[str] = []
    overall_ok = True

    try:
        _scheduler_state["running"] = True
        do_organize = force_organize or bool(config.auto_organize_enable)
        do_cleanup = force_cleanup or bool(config.auto_backup_cleanup_enable)

        if do_organize:
            if not config.enable or not _has_any_target_root(config):
                overall_ok = False
                notes.append("整理功能未启用或未配置目标同步库")
            else:
                mount_health = check_mount_health(config)
                if not mount_health["ok"]:
                    overall_ok = False
                    notes.append(f"挂载异常已阻断：{mount_health['error']}")
                    notifier.send_notification_async(
                        "CD2 挂载异常阻断自动整理",
                        mount_health["error"],
                        event="mount_blocked",
                        level="error",
                        cooldown_key=f"mount_blocked:{config.sync_root or _all_target_roots(config)[0]}",
                    )
                else:
                    plan = build_plan(config)
                    planned_moves = [
                        e
                        for e in plan.get("entries") or []
                        if e.get("status") == "planned" and e.get("action") == "move"
                    ]
                    eligible_ids = select_auto_organize_entry_ids(plan, config)
                    held_for_review = max(0, len(planned_moves) - len(eligible_ids))
                    if eligible_ids:
                        exec_res = execute_plan(config, entry_ids=eligible_ids)
                        organized_count = sum(
                            1
                            for item in exec_res.get("results") or []
                            if item.get("status") == "done"
                        )
                        failed_count = sum(
                            1
                            for item in exec_res.get("results") or []
                            if item.get("status") == "failed"
                        )
                        if failed_count > 0:
                            overall_ok = False
                        note = f"自动归档 {organized_count} 项高置信媒体"
                        if failed_count:
                            note += f"（失败 {failed_count} 项）"
                        if held_for_review:
                            note += f"，保留 {held_for_review} 项待人工确认"
                        notes.append(note)
                        if organized_count > 0 or failed_count > 0:
                            notifier.send_notification_async(
                                "高置信自动整理完成" if failed_count == 0 else "自动整理完成（存在失败）",
                                note,
                                event="organize_complete",
                                level="info" if failed_count == 0 else "warning",
                            )
                    else:
                        notes.append(
                            f"无满足高置信条件的可归档项（保留 {held_for_review} 项待人工确认）"
                            if held_for_review
                            else "无待整理媒体"
                        )
            _scheduler_state["last_organize_at"] = now

        if do_cleanup:
            if _has_any_target_root(config) or os.path.isabs(config.backup_dir):
                clean_res = cleanup_backups(
                    older_than_days=config.auto_backup_retention_days,
                    config=config,
                )
                cleaned_batches = int(clean_res.get("removed_batches") or 0)
                freed_size = str(clean_res.get("freed_size") or "0 B")
                if cleaned_batches > 0:
                    notes.append(f"清理 {cleaned_batches} 个过期备份（释放 {freed_size}）")
                elif force_cleanup:
                    notes.append(
                        f"无超过 {config.auto_backup_retention_days} 天的过期备份"
                    )
            _scheduler_state["last_cleanup_at"] = now

        summary_msg = "；".join(notes) if notes else "未启用自动整理或自动清理"
        _scheduler_state.update(
            {
                "last_run_at": now,
                "last_ok": overall_ok,
                "last_message": summary_msg,
                "last_organized": organized_count,
                "last_held_for_review": held_for_review,
                "last_cleaned_batches": cleaned_batches,
                "last_freed_size": freed_size,
            }
        )
        return {
            "ok": overall_ok,
            "message": summary_msg,
            "organized": organized_count,
            "held_for_review": held_for_review,
            "cleaned_batches": cleaned_batches,
            "freed_size": freed_size,
            "status": dict(_scheduler_state),
            "plan": get_plan(config, rebuild=False),
        }
    finally:
        _scheduler_state["running"] = False
        _scheduler_lock.release()


def start_scheduler(poll_seconds: float = 60.0) -> None:
    """Start the background daemon scheduler for auto-organize & backup cleanup."""
    global _scheduler_thread
    with _scheduler_lock:
        if _scheduler_thread is not None and _scheduler_thread.is_alive():
            return
        _scheduler_stop.clear()
        _scheduler_state["scheduler_active"] = True

    def _loop() -> None:
        interval = max(5.0, float(poll_seconds))
        while not _scheduler_stop.wait(interval):
            try:
                cfg = get_config()
                now = time.time()
                with _scheduler_lock:
                    last_org = _scheduler_state["last_organize_at"]
                    last_clean = _scheduler_state["last_cleanup_at"]

                org_due = (
                    bool(cfg.enable)
                    and _has_any_target_root(cfg)
                    and bool(cfg.auto_organize_enable)
                    and (now - last_org >= max(5, int(cfg.auto_organize_interval_minutes)) * 60)
                )
                cleanup_due = (
                    bool(cfg.auto_backup_cleanup_enable)
                    and (_has_any_target_root(cfg) or os.path.isabs(cfg.backup_dir))
                    and (now - last_clean >= 6 * 3600)
                )
                if org_due or cleanup_due:
                    run_scheduled_maintenance(
                        config=cfg,
                        force_organize=org_due,
                        force_cleanup=cleanup_due,
                    )
            except Exception as exc:
                logger.warning("Auto-organize scheduler tick error: %s", exc)

    _scheduler_thread = threading.Thread(
        target=_loop, name="organize_scheduler", daemon=True
    )
    _scheduler_thread.start()


def stop_scheduler() -> None:
    """Stop the background auto-organize scheduler."""
    global _scheduler_thread
    _scheduler_stop.set()
    with _scheduler_lock:
        _scheduler_state["scheduler_active"] = False
        _scheduler_thread = None
