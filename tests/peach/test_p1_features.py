#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第二版 P1.1 & P1.2 + 配置/服务/NFO metadata_provider 单元测试。"""

import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

ROOT = str(Path(__file__).resolve().parents[2])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from module.peach.cleanup import duplicate_analysis
from module.peach.config import PeachConfig, assign_peach_config, peach_config_to_dict, resolve_mounts
from module.peach.file_index import FileIndex
from module.peach.service import PeachService
from module.peach.tag_cleaner import process_library_tags
from module.peach.transfer import ScanProgress


class P1FeatureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sources = self.root / "sources"
        self.library = self.root / "library"
        self.logs = self.root / "logs"
        (self.sources / "3D").mkdir(parents=True)
        (self.library / "03_动漫_3D").mkdir(parents=True)
        self.logs.mkdir(parents=True)
        self.index = FileIndex(self.logs / "file_index.sqlite3", [self.sources, self.library])

    def tearDown(self):
        self.tmp.cleanup()

    def test_duplicate_groups_keeper_override_and_skip_group(self):
        payload = b"Z" * 8192
        lib_file = self.library / "03_动漫_3D" / "keep_me.mp4"
        src_file = self.sources / "3D" / "dup_copy.mp4"
        lib_file.write_bytes(payload)
        src_file.write_bytes(payload)

        planned, groups, space = duplicate_analysis(
            [self.library, self.sources / "3D"],
            ScanProgress(),
            self.sources,
            target_root=self.library,
            file_index=self.index,
        )
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(planned), 1)
        self.assertEqual(planned[0].keeper, lib_file)
        self.assertEqual(planned[0].path, src_file)
        self.assertEqual(space["logical_bytes"], 8192)
        self.assertEqual(space["reclaimable_bytes"], 8192)
        gid = groups[0]["group_id"]

        planned2, groups2, _ = duplicate_analysis(
            [self.library, self.sources / "3D"],
            ScanProgress(),
            self.sources,
            target_root=self.library,
            file_index=self.index,
            keep_overrides={gid: str(src_file)},
        )
        self.assertEqual(len(planned2), 1)
        self.assertEqual(planned2[0].keeper, src_file)
        self.assertEqual(planned2[0].path, lib_file)
        self.assertEqual(groups2[0]["reason"], "用户指定保留项")

        planned3, groups3, space3 = duplicate_analysis(
            [self.library, self.sources / "3D"],
            ScanProgress(),
            self.sources,
            target_root=self.library,
            file_index=self.index,
            skip_groups={gid},
        )
        self.assertEqual(len(planned3), 0)
        self.assertTrue(groups3[0]["skipped"])
        self.assertEqual(space3["skipped_groups"], 1)

    def test_hardlink_space_estimation(self):
        lib_file = self.library / "03_动漫_3D" / "hl_orig.mp4"
        src_file = self.sources / "3D" / "hl_copy.mp4"
        lib_file.write_bytes(b"H" * 16384)
        os.link(lib_file, src_file)

        planned, _, space = duplicate_analysis(
            [self.library, self.sources / "3D"],
            ScanProgress(),
            self.sources,
            target_root=self.library,
            file_index=self.index,
        )
        self.assertEqual(len(planned), 1)
        self.assertEqual(space["logical_bytes"], 16384)
        self.assertEqual(space["reclaimable_bytes"], 0)
        self.assertEqual(space["shared_links"], 1)

    def test_tag_write_blocks_if_nfo_changed_after_preview(self):
        nfo = self.library / "03_动漫_3D" / "sample.nfo"
        nfo.write_text('<?xml version="1.0" encoding="utf-8"?><movie><tag>3d</tag></movie>', encoding="utf-8")
        rules = {
            "nfo_tag_element": "tag",
            "also_clean_genre": True,
            "keep_unmapped_tags": True,
            "blacklist_exact": [],
            "blacklist_regex": [],
            "synonym_map": {"形态/3D": ["3d"]},
            "path_auto_tags": [],
            "filename_auto_tags": [],
        }

        preview = process_library_tags(self.library, rules, execute=False, file_index=self.index)
        pid = preview["preview_id"]

        nfo.write_text('<?xml version="1.0" encoding="utf-8"?><movie><tag>3d</tag><tag>新增</tag></movie>', encoding="utf-8")
        st = nfo.stat()
        os.utime(nfo, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))

        with self.assertRaises(ValueError):
            process_library_tags(
                self.library,
                rules,
                execute=True,
                file_index=self.index,
                expected_preview_id=pid,
            )

    def test_tag_cleaner_metadata_provider_and_preview_id(self):
        yt_dir = self.library / "02_素人_社媒" / "youtube" / "@demo"
        yt_dir.mkdir(parents=True)
        vid = yt_dir / "demo_video.mp4"
        vid.write_bytes(b"vid")
        rules = {
            "nfo_tag_element": "tag",
            "also_clean_genre": True,
            "keep_unmapped_tags": True,
            "blacklist_exact": ["4K"],
            "blacklist_regex": [],
            "synonym_map": {"形态/素人自拍": ["素人"]},
            "path_auto_tags": [
                {"path_contains": "02_素人_社媒/youtube", "tags": ["形态/素人自拍", "来源/YouTube"]},
                {"path_contains": "02_素人_社媒", "tags": ["形态/素人自拍"]},
            ],
            "filename_auto_tags": [],
        }

        meta_state = {
            "title": "自定义标题",
            "plot": "简介文本",
            "studio": "@demo",
            "tags": ["作者/@demo", "4K", "素人"],
        }

        preview = process_library_tags(
            self.library,
            rules,
            create_missing_nfo=True,
            execute=False,
            metadata_provider=lambda p: meta_state if p == vid else None,
        )
        self.assertEqual(preview["stats"]["created_nfo"], 1)
        pid = preview["preview_id"]

        # plot 变化会导致 preview_id 改变并阻止过期写入
        changed_meta = dict(meta_state, plot="新的简介")
        with self.assertRaises(ValueError):
            process_library_tags(
                self.library,
                rules,
                create_missing_nfo=True,
                execute=True,
                expected_preview_id=pid,
                metadata_provider=lambda p: changed_meta if p == vid else None,
            )

        res = process_library_tags(
            self.library,
            rules,
            create_missing_nfo=True,
            execute=True,
            expected_preview_id=pid,
            metadata_provider=lambda p: meta_state if p == vid else None,
        )
        self.assertEqual(res["stats"]["created_nfo"], 1)
        nfo = vid.with_suffix(".nfo")
        self.assertTrue(nfo.exists())
        tree = ET.parse(nfo)
        root = tree.getroot()
        self.assertEqual(root.findtext("title"), "自定义标题")
        self.assertEqual(root.findtext("plot"), "简介文本")
        self.assertEqual(root.findtext("studio"), "@demo")
        tags = [el.text for el in root.findall("tag")]
        self.assertIn("作者/@demo", tags)
        self.assertIn("来源/YouTube", tags)
        self.assertIn("形态/素人自拍", tags)
        self.assertNotIn("4K", tags)

        # provider 抛出异常时安全回退
        vid2 = yt_dir / "fallback.mp4"
        vid2.write_bytes(b"vid2")

        def broken_provider(_path):
            raise RuntimeError("boom")

        res2 = process_library_tags(
            self.library,
            rules,
            create_missing_nfo=True,
            execute=True,
            metadata_provider=broken_provider,
        )
        self.assertEqual(res2["stats"]["created_nfo"], 1)
        root2 = ET.parse(vid2.with_suffix(".nfo")).getroot()
        self.assertEqual(root2.findtext("title"), "fallback")
        self.assertIsNone(root2.find("plot"))

    def test_config_assignment_env_and_mounts(self):
        cfg = PeachConfig()
        assign_peach_config(
            cfg,
            {
                "enable": "true",
                "library_root": "/srv/vault",
                "external_sources_dir": "/srv/ext",
                "external_sources": ["/srv/a", "/srv/b", "/srv/a"],
                "auto_organize_minutes": "15",
                "auto_dislike_seconds": 0,
            },
            apply_env=False,
        )
        self.assertTrue(cfg.enable)
        self.assertEqual(cfg.library_root, "/srv/vault")
        self.assertEqual(cfg.external_sources, ["/srv/a", "/srv/b"])
        self.assertEqual(cfg.auto_organize_minutes, 15)
        self.assertEqual(cfg.auto_dislike_seconds, 0)

        with patch.dict(
            os.environ,
            {
                "PEACH_LIBRARY_ROOT": "/env/vault",
                "SOURCES_DIR": "/env/src",
                "PEACH_LINK_DIR": "/env/link",
                "AUTO_DISLIKE_SECONDS": "30",
                "PEACH_MAINTENANCE_HOURS": "12",
            },
            clear=False,
        ):
            env_cfg = assign_peach_config(PeachConfig(), {"enable": True}, apply_env=False)
            self.assertEqual(env_cfg.library_root, "")
            assign_peach_config(env_cfg, {}, apply_env=True)
            self.assertEqual(env_cfg.library_root, "/env/vault")
            self.assertEqual(env_cfg.external_sources_dir, "/env/src")
            self.assertEqual(env_cfg.auto_dislike_seconds, 30)
            self.assertEqual(env_cfg.maintenance_hours, 12)
            mounts = resolve_mounts(env_cfg)
            self.assertEqual(mounts["/media/PeachVault"], Path("/env/vault"))
            self.assertEqual(mounts["/media/other"], Path("/env/src"))
            self.assertEqual(mounts["/media/link/teacher"], Path("/env/link"))

        dumped = peach_config_to_dict(cfg)
        dumped["external_sources"].append("/mutated")
        self.assertEqual(cfg.external_sources, ["/srv/a", "/srv/b"])

    def test_peach_service_unconfigured_rules_sources_and_cancel(self):
        data_dir = self.root / "peach_data"
        cfg = PeachConfig(
            enable=False,
            library_root="",
            external_sources_dir="",
            data_dir=str(data_dir),
            peach_db_path=str(self.root / "missing.db"),
            peach_config_path=str(self.root / "missing.toml"),
            auto_dislike_seconds=0,
            maintenance_hours=0,
        )
        svc = PeachService(cfg)
        svc.startup()

        # 未配置时状态、维护、回收站接口均不崩溃且标记 configured=False
        self.assertEqual(svc.list_source_subdirs(), [])
        self.assertFalse(svc.get_maintenance_payload()["configured"])
        self.assertEqual(svc.get_maintenance_payload()["cache"]["status"], "unconfigured")
        self.assertFalse(svc.get_trash_payload()["configured"])
        self.assertEqual(svc.get_status_payload()["target"], "")
        wb = svc.build_workbench_payload()
        self.assertFalse(wb["daily"]["configured"])

        # 默认规则中包含 YouTube 路径规则且位于通用 02_素人_社媒 之前
        rules = svc.get_rules()
        patterns = [entry["path_contains"] for entry in rules["path_auto_tags"]]
        self.assertIn("02_素人_社媒/youtube", patterns)
        self.assertLess(patterns.index("02_素人_社媒/youtube"), patterns.index("02_素人_社媒"))

        # 规则读写与校验
        rules["blacklist_exact"].append("测试噪点")
        self.assertEqual(svc.save_rules(rules), {"ok": True})
        self.assertIn("测试噪点", svc.get_rules()["blacklist_exact"])

        # 热更新配置：优先使用 external_sources 列表
        ext1 = self.root / "ext1"
        ext1.mkdir()
        svc.configure(PeachConfig(
            enable=True,
            library_root=str(self.library),
            external_sources=[str(ext1), str(self.root / "nonexistent")],
            data_dir=str(data_dir),
            auto_dislike_seconds=0,
            maintenance_hours=0,
        ))
        self.assertEqual(svc.list_source_subdirs(), [ext1])

        # 任务启动与取消
        started = threading.Event()

        def slow_action(_body, progress, *, task_id=""):
            started.set()
            for _ in range(50):
                progress.check_cancelled()
                time.sleep(0.02)
            return {"ok": True}

        tid, reused = svc.start_scan("organize", slow_action, {"selected_sources": [ext1.name]})
        self.assertIsNotNone(tid)
        self.assertFalse(reused)
        self.assertTrue(started.wait(2.0))
        self.assertTrue(svc.cancel_task(tid))

        deadline = time.time() + 3.0
        snap = None
        while time.time() < deadline:
            snap = svc.get_task_snapshot(tid)
            if snap and snap.get("status") != "running":
                break
            time.sleep(0.02)
        self.assertIsNotNone(snap)
        self.assertEqual(snap["status"], "cancelled")

        # 后台调度器可干净启停
        svc.start_scheduler()
        svc.stop_scheduler(timeout=2.0)


if __name__ == "__main__":
    unittest.main()
