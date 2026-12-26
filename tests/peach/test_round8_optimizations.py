#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第八轮优化回归测试：预览哈希缓存复用与重复视频独有配套文件归入。"""

from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

if "loguru" not in sys.modules:
    _loguru_stub = types.ModuleType("loguru")

    class _DummyLogger:
        def add(self, *args, **kwargs):
            return 0

        def remove(self, *args, **kwargs):
            return None

        def __getattr__(self, _name):
            return lambda *args, **kwargs: None

    _loguru_stub.logger = _DummyLogger()
    sys.modules["loguru"] = _loguru_stub

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from module import history_store, organizer
from module.peach import service as peach_service
from module.peach.config import PeachConfig


class Round8OptimizationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.downloads = self.root / "downloads"
        self.asmr = self.root / "asmr_library"
        self.library = self.root / "PeachVault"
        self.data_dir = self.root / "peach_data"
        for d in (self.downloads, self.asmr, self.library, self.data_dir):
            d.mkdir(parents=True)

        self.peach_cfg = PeachConfig(
            enable=True,
            library_root=str(self.library),
            external_sources_dir=str(self.downloads),
            rollback_roots=[str(self.downloads)],
            data_dir=str(self.data_dir),
            mounts={
                "/media/PeachVault": str(self.library),
                "/media/other": str(self.downloads),
            },
            auto_dislike_seconds=0,
            auto_organize_minutes=0,
            auto_clean_tags_minutes=0,
            maintenance_hours=0,
        )
        self.svc = peach_service.configure(self.peach_cfg)
        self.svc.ensure_rules_file()

        self.org_cfg = organizer.OrganizeConfig()
        self.org_cfg.enable = True
        self.org_cfg.sync_root = str(self.asmr)
        self.org_cfg.download_root = str(self.downloads)
        self.org_cfg.backup_dir = ".organize_backup"
        self.org_cfg.plan_file = str(self.root / "plan.json")
        self.org_cfg.meta_file = str(self.root / "meta.json")
        self.org_cfg.rules_file = str(self.root / "rules.json")
        self.org_cfg.scan_download_root = True
        self.org_cfg.scan_library_roots = True
        self.org_cfg.auto_learn_aliases = False
        self.org_cfg.media_rules.append(
            organizer.normalize_media_rule(
                {
                    "id": "peach_tg",
                    "name": "Peach TG",
                    "kind": "video",
                    "layout": "peach_vault",
                    "channels": ["TGChan"],
                    "target_root": str(self.library),
                    "peach_source_tag": "tg",
                    "peach_clean_names": True,
                    "peach_include_images": True,
                    "peach_by_author": True,
                }
            )
        )
        history_store.configure(str(self.root / "history.db"))
        organizer.configure(self.org_cfg)
        organizer.reset()

    def tearDown(self) -> None:
        organizer.reset()
        peach_service.reset()
        history_store.close()
        self.tmp.cleanup()

    def test_preview_reuses_file_index_hash_cache_while_execute_rechecks(self) -> None:
        src = self.downloads / "TGChan" / "SSIS-888.mp4"
        dst = self.library / "01_可刮削影视" / "SSIS-888.mp4"
        src.parent.mkdir(parents=True, exist_ok=True)
        dst.parent.mkdir(parents=True, exist_ok=True)
        payload = b"DUP-VIDEO-PAYLOAD" * 1024
        src.write_bytes(payload)
        dst.write_bytes(payload)

        real_get_sha = self.svc.file_index.get_sha256
        real_open = Path.open
        file_reads = {"count": 0}

        def _count_reads(path_self, mode="r", *args, **kwargs):
            if "r" in mode and "b" in mode and path_self.resolve() in (src.resolve(), dst.resolve()):
                file_reads["count"] += 1
            return real_open(path_self, mode, *args, **kwargs)

        with mock.patch.object(Path, "open", _count_reads), \
             mock.patch.object(self.svc.file_index, "get_sha256", wraps=real_get_sha) as spy_sha:
            p1 = organizer.build_plan(self.org_cfg)
            self.assertTrue(p1["entries"][0]["duplicate"])
            self.assertEqual(file_reads["count"], 2)
            self.assertEqual(spy_sha.call_count, 2)

            p2 = organizer.build_plan(self.org_cfg)
            self.assertTrue(p2["entries"][0]["duplicate"])
            # 第二次预览完全命中 file_index 持久化缓存，磁盘读取次数保持为 2
            self.assertEqual(file_reads["count"], 2)
            self.assertEqual(spy_sha.call_count, 4)

        # 执行去重时仍保留实时 SHA-256 安全校验
        exec_res = organizer.execute_plan(self.org_cfg, [p2["entries"][0]["id"]], conflict_policy="dedupe")
        self.assertTrue(exec_res["ok"])
        self.assertFalse(src.exists())
        self.assertEqual(len(self.svc.cleanup.trash()), 1)

    def test_duplicate_video_carries_over_unique_companions_without_overwrite(self) -> None:
        src = self.downloads / "TGChan" / "SSIS-999.mp4"
        src_srt = self.downloads / "TGChan" / "SSIS-999.srt"
        src_nfo = self.downloads / "TGChan" / "SSIS-999.nfo"
        dst = self.library / "01_可刮削影视" / "SSIS-999.mp4"
        dst_nfo = self.library / "01_可刮削影视" / "SSIS-999.nfo"
        dst_srt = self.library / "01_可刮削影视" / "SSIS-999.srt"
        src.parent.mkdir(parents=True, exist_ok=True)
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(b"SAME-VIDEO")
        dst.write_bytes(b"SAME-VIDEO")
        src_srt.write_bytes(b"UNIQUE-SUB")
        src_nfo.write_bytes(b"<new-nfo/>")
        dst_nfo.write_bytes(b"<keep-existing/>")

        plan = organizer.build_plan(self.org_cfg)
        self.assertTrue(plan["entries"][0]["duplicate"])
        exec_res = organizer.execute_plan(self.org_cfg, [plan["entries"][0]["id"]], conflict_policy="dedupe")
        self.assertTrue(exec_res["ok"])
        msg = exec_res["results"][0]["message"]
        self.assertIn("独有配套文件 1 个", msg)
        self.assertIn("跳过目标已存在同名配套文件 1 个", msg)

        # 重复视频进回收站；独有字幕归入库内；已有 NFO 不覆盖
        self.assertFalse(src.exists())
        self.assertEqual(len(self.svc.cleanup.trash()), 1)
        self.assertTrue(dst_srt.is_file() and dst_srt.read_bytes() == b"UNIQUE-SUB")
        self.assertFalse(src_srt.exists())
        self.assertEqual(dst_nfo.read_bytes(), b"<keep-existing/>")
        self.assertTrue(src_nfo.is_file() and src_nfo.read_bytes() == b"<new-nfo/>")

        # 归入的独有字幕同样支持回滚
        logs = self.svc.get_undo_logs()["logs"]
        self.assertEqual(len(logs), 1)
        undo_res = self.svc.run_undo_log(logs[0])
        self.assertEqual((undo_res["restored"], undo_res["failed"], undo_res["status"]), (1, 0, "completed"))
        self.assertTrue(src_srt.is_file() and not dst_srt.exists())


if __name__ == "__main__":
    unittest.main()
