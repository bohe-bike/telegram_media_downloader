"""Safe post-download archive extraction (ZIP / TAR / 7z / RAR) with organizer handoff."""
import logging
import os
import re
import shutil
import subprocess
import tarfile
import threading
import zipfile
from typing import List, Optional, Tuple

from module import organizer, web_log

logger = logging.getLogger(__name__)

ARCHIVE_EXTENSIONS = {"zip", "7z", "rar", "tar", "tgz"}
_MULTI_PART_SKIP_RE = re.compile(
    r"(?:\.part(?!0*1\.rar$)\d+\.rar$|\.r\d{2}$|\.z\d{2}$|\.7z\.(?!001$)\d{3}$|\.zip\.(?!001$)\d{3}$)",
    re.I,
)
_FIRST_PART_RE = re.compile(r"(?:\.part0*1\.rar$|\.7z\.001$|\.zip\.001$)", re.I)
_TAR_GZ_SUFFIXES = (".tar.gz", ".tar.bz2", ".tar.xz")


class ArchiveConfig:
    """Configuration for post-download archive extraction."""

    def __init__(self):
        self.enable: bool = False
        self.passwords: List[str] = []
        self.delete_after_extract: bool = False
        self.enqueue_to_organizer: bool = True
        self.max_extract_size_mb: int = 10240


def assign_archive_config(config: ArchiveConfig, raw: dict) -> ArchiveConfig:
    """Apply a raw ``archive`` config section to ``config``."""
    if not isinstance(raw, dict):
        return config
    if "enable" in raw:
        config.enable = bool(raw["enable"])
    if isinstance(raw.get("passwords"), list):
        config.passwords = [str(p).strip() for p in raw["passwords"] if str(p).strip()]
    if "delete_after_extract" in raw:
        config.delete_after_extract = bool(raw["delete_after_extract"])
    if "enqueue_to_organizer" in raw:
        config.enqueue_to_organizer = bool(raw["enqueue_to_organizer"])
    if "max_extract_size_mb" in raw:
        try:
            config.max_extract_size_mb = max(
                100, min(int(raw["max_extract_size_mb"]), 102400)
            )
        except (TypeError, ValueError):
            pass
    return config


_lock = threading.RLock()
_config = ArchiveConfig()


def configure(config: Optional[ArchiveConfig]) -> None:
    global _config
    with _lock:
        _config = config or ArchiveConfig()


def get_config() -> ArchiveConfig:
    with _lock:
        return _config


def _find_7z_binary() -> Optional[str]:
    for candidate in ("7z", "7zz", "7za"):
        found = shutil.which(candidate)
        if found:
            return found
    return None


def is_7z_available() -> bool:
    return _find_7z_binary() is not None


def is_archive_file(path: str) -> bool:
    """Return True if ``path`` looks like a primary archive file eligible for extraction."""
    name = os.path.basename(path or "").strip()
    if not name:
        return False
    lower = name.lower()
    if _MULTI_PART_SKIP_RE.search(lower):
        return False
    if _FIRST_PART_RE.search(lower):
        return True
    if any(lower.endswith(sfx) for sfx in _TAR_GZ_SUFFIXES):
        return True
    _, ext = os.path.splitext(lower)
    return ext.lstrip(".") in ARCHIVE_EXTENSIONS


def _archive_stem(path: str) -> str:
    name = os.path.basename(path)
    lower = name.lower()
    for sfx in _TAR_GZ_SUFFIXES:
        if lower.endswith(sfx):
            return name[: -len(sfx)] or "extracted"
    m = re.match(r"^(.*)\.part0*1\.rar$", name, re.I)
    if m and m.group(1):
        return m.group(1)
    m = re.match(r"^(.*)\.(?:7z|zip)\.001$", name, re.I)
    if m and m.group(1):
        return m.group(1)
    stem, _ = os.path.splitext(name)
    return stem or "extracted"


def _is_safe_member_path(dest_dir: str, member_name: str) -> Optional[str]:
    cleaned = (member_name or "").replace("\\", "/").lstrip("/")
    if not cleaned or cleaned.startswith(".."):
        return None
    parts = [p for p in cleaned.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    dest_abs = os.path.abspath(dest_dir)
    target_abs = os.path.abspath(os.path.join(dest_abs, *parts))
    try:
        if os.path.commonpath([dest_abs, target_abs]) != dest_abs:
            return None
    except ValueError:
        return None
    return target_abs


def _collect_extracted_media(dest_dir: str) -> List[str]:
    media_exts = organizer.AUDIO_EXTENSIONS | organizer.VIDEO_EXTENSIONS
    found: List[str] = []
    for root, _, files in os.walk(dest_dir):
        for fname in sorted(files):
            ext = os.path.splitext(fname)[1].lstrip(".").lower()
            if ext in media_exts:
                found.append(os.path.join(root, fname))
    return found


def _extract_zip_stdlib(
    archive_path: str,
    dest_dir: str,
    passwords: List[str],
    max_bytes: int,
) -> Tuple[bool, str]:
    try:
        with zipfile.ZipFile(archive_path, "r") as zf:
            infos = [info for info in zf.infolist() if not info.is_dir()]
            total_uncompressed = sum(max(0, info.file_size) for info in infos)
            if total_uncompressed > max_bytes:
                return False, f"压缩包解压后体积超限（{total_uncompressed // (1024 * 1024)} MB）"

            candidates: List[Optional[bytes]] = [None] + [
                pwd.encode("utf-8") for pwd in passwords if pwd
            ]
            last_err = "需要解压密码或压缩方式不受支持"
            for pwd_bytes in candidates:
                try:
                    for info in infos:
                        target_path = _is_safe_member_path(dest_dir, info.filename)
                        if not target_path:
                            continue
                        os.makedirs(os.path.dirname(target_path), exist_ok=True)
                        with zf.open(info, "r", pwd=pwd_bytes) as src, open(
                            target_path, "wb"
                        ) as dst:
                            shutil.copyfileobj(src, dst)
                    return True, ""
                except RuntimeError as exc:
                    last_err = str(exc)
                    # Wrong password or unsupported encryption (e.g. AES -> try 7z)
                    continue
                except zipfile.BadZipFile as exc:
                    return False, f"ZIP 文件损坏: {exc}"
            return False, last_err
    except zipfile.BadZipFile as exc:
        return False, f"无效 ZIP 文件: {exc}"
    except Exception as exc:
        return False, str(exc)


def _extract_tar_stdlib(
    archive_path: str, dest_dir: str, max_bytes: int
) -> Tuple[bool, str]:
    try:
        with tarfile.open(archive_path, "r:*") as tf:
            members = [m for m in tf.getmembers() if m.isfile()]
            total_size = sum(max(0, m.size) for m in members)
            if total_size > max_bytes:
                return False, f"压缩包解压后体积超限（{total_size // (1024 * 1024)} MB）"
            for member in members:
                target_path = _is_safe_member_path(dest_dir, member.name)
                if not target_path:
                    continue
                os.makedirs(os.path.dirname(target_path), exist_ok=True)
                src = tf.extractfile(member)
                if src is None:
                    continue
                with src, open(target_path, "wb") as dst:
                    shutil.copyfileobj(src, dst)
        return True, ""
    except Exception as exc:
        return False, str(exc)


def _extract_with_7z(
    archive_path: str, dest_dir: str, passwords: List[str]
) -> Tuple[bool, str]:
    seven_z = _find_7z_binary()
    if not seven_z:
        return False, "系统未安装 7z 工具，无法解压该格式或加密压缩包"

    os.makedirs(dest_dir, exist_ok=True)
    candidates = [""] + [p for p in passwords if p]
    last_err = "7z 解压失败"
    for pwd in candidates:
        cmd = [
            seven_z,
            "x",
            "-y",
            "-aoa",
            f"-p{pwd}",
            f"-o{dest_dir}",
            archive_path,
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
            if proc.returncode == 0:
                return True, ""
            stderr = (proc.stderr or proc.stdout or "").strip()
            last_err = stderr.splitlines()[-1] if stderr else f"7z exit {proc.returncode}"
        except subprocess.TimeoutExpired:
            return False, "7z 解压超时"
        except Exception as exc:
            last_err = str(exc)
    return False, last_err


def _find_related_parts(archive_path: str) -> List[str]:
    """Return all volume files belonging to ``archive_path`` for optional cleanup."""
    parts = [archive_path]
    parent = os.path.dirname(archive_path)
    name = os.path.basename(archive_path)
    m_rar = re.match(r"^(.*)\.part0*1\.rar$", name, re.I)
    m_num = re.match(r"^(.*\.(?:7z|zip))\.001$", name, re.I)
    if not m_rar and not m_num:
        return parts
    try:
        for entry in os.listdir(parent):
            full = os.path.join(parent, entry)
            if full == archive_path or not os.path.isfile(full):
                continue
            if m_rar and re.match(
                rf"^{re.escape(m_rar.group(1))}\.part\d+\.rar$", entry, re.I
            ):
                parts.append(full)
            elif m_num and re.match(
                rf"^{re.escape(m_num.group(1))}\.\d{{3}}$", entry, re.I
            ):
                parts.append(full)
    except OSError:
        pass
    return parts


def extract_archive(
    archive_path: str,
    *,
    chat_title: str = "",
    caption: str = "",
    config: Optional[ArchiveConfig] = None,
) -> dict:
    """Safely extract ``archive_path`` and optionally hand off extracted media to organizer."""
    cfg = config or get_config()
    if not archive_path or not os.path.isfile(archive_path):
        return {
            "ok": False,
            "archive": archive_path,
            "extracted_media": [],
            "message": "压缩包文件不存在",
        }
    if not is_archive_file(archive_path):
        return {
            "ok": False,
            "archive": archive_path,
            "extracted_media": [],
            "message": "非支持的压缩包主文件",
        }

    parent_dir = os.path.dirname(os.path.abspath(archive_path))
    dest_dir = os.path.join(parent_dir, _archive_stem(archive_path))
    os.makedirs(dest_dir, exist_ok=True)
    max_bytes = max(100, int(cfg.max_extract_size_mb or 10240)) * 1024 * 1024
    lower = os.path.basename(archive_path).lower()

    ok = False
    err = ""
    if lower.endswith(".zip"):
        ok, err = _extract_zip_stdlib(archive_path, dest_dir, cfg.passwords, max_bytes)
        if not ok and is_7z_available():
            ok, err = _extract_with_7z(archive_path, dest_dir, cfg.passwords)
    elif lower.endswith(".tar") or lower.endswith(".tgz") or any(
        lower.endswith(sfx) for sfx in _TAR_GZ_SUFFIXES
    ):
        ok, err = _extract_tar_stdlib(archive_path, dest_dir, max_bytes)
    else:
        ok, err = _extract_with_7z(archive_path, dest_dir, cfg.passwords)

    if not ok:
        web_log.append_log(
            "WARNING",
            f"Archive extraction failed ({os.path.basename(archive_path)}): {err}",
            "module.archive:extract_archive",
        )
        return {
            "ok": False,
            "archive": archive_path,
            "dest_dir": dest_dir,
            "extracted_media": [],
            "message": f"解压失败: {err}",
        }

    media_files = _collect_extracted_media(dest_dir)
    org_cfg = organizer.get_config()
    enqueued = 0
    if cfg.enqueue_to_organizer and org_cfg.enable:
        for media_path in media_files:
            organizer.enqueue_downloaded_file(
                media_path,
                chat_title=chat_title,
                caption=caption,
            )
            enqueued += 1

    deleted = False
    if cfg.delete_after_extract and media_files:
        for part_path in _find_related_parts(archive_path):
            try:
                os.remove(part_path)
                deleted = True
            except OSError as exc:
                logger.warning("Failed to delete archive %s: %s", part_path, exc)

    msg = f"解压成功：{os.path.basename(archive_path)} -> {len(media_files)} 个音视频文件"
    if enqueued:
        msg += f"（已入整理队列 {enqueued} 项）"
    if deleted:
        msg += "，已清理原压缩包"
    web_log.append_log("INFO", msg, "module.archive:extract_archive")
    return {
        "ok": True,
        "archive": archive_path,
        "dest_dir": dest_dir,
        "extracted_media": media_files,
        "enqueued": enqueued,
        "deleted": deleted,
        "message": msg,
    }


def scan_and_extract_directory(
    root_dir: str,
    *,
    config: Optional[ArchiveConfig] = None,
) -> dict:
    """Scan ``root_dir`` for archive files and extract them safely."""
    cfg = config or get_config()
    if not root_dir or not os.path.isdir(root_dir):
        return {
            "ok": False,
            "processed": 0,
            "succeeded": 0,
            "failed": 0,
            "extracted_media_count": 0,
            "message": f"下载目录不存在：{root_dir}",
        }

    archives: List[Tuple[str, str]] = []
    abs_root = os.path.abspath(root_dir)
    for cur_root, dirs, files in os.walk(abs_root):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for fname in sorted(files):
            full = os.path.join(cur_root, fname)
            if is_archive_file(full):
                rel = os.path.relpath(cur_root, abs_root)
                ch_title = "" if rel == "." else rel.split(os.sep)[0]
                archives.append((full, ch_title))

    if not archives:
        return {
            "ok": True,
            "processed": 0,
            "succeeded": 0,
            "failed": 0,
            "extracted_media_count": 0,
            "message": "未在下载目录发现待解压的压缩包",
        }

    succeeded = 0
    failed = 0
    media_total = 0
    for arch_path, ch_title in archives:
        res = extract_archive(arch_path, chat_title=ch_title, config=cfg)
        if res["ok"]:
            succeeded += 1
            media_total += len(res.get("extracted_media") or [])
        else:
            failed += 1

    return {
        "ok": failed == 0,
        "processed": len(archives),
        "succeeded": succeeded,
        "failed": failed,
        "extracted_media_count": media_total,
        "message": f"扫描压缩包 {len(archives)} 个：成功 {succeeded}（产出 {media_total} 个音视频），失败 {failed}",
    }
