#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P0.1 + P0.2 共享持久化索引、任务持久化、取消信号与分页预览单元测试。"""

import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest

ROOT = str(Path(__file__).resolve().parents[2])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from module.peach.classifier import build_plans
from module.peach.cleanup import duplicate_files
from module.peach.file_index import FileIndex
from module.peach.tag_cleaner import process_library_tags
from module.peach.task_store import TaskStore
from module.peach.transfer import ScanCancelled, ScanProgress, execute_plans


class IndexAndTaskTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sources = self.root / "sources"
        self.library = self.root / "library"
        self.logs = self.root / "logs"
        (self.sources / "3D").mkdir(parents=True)
        self.library.mkdir(parents=True)
        self.logs.mkdir(parents=True)
        self.index = FileIndex(self.logs / "file_index.sqlite3", [self.sources, self.library])

    def tearDown(self):
        self.tmp.cleanup()

    def test_shared_hash_cache_reused_between_organize_and_cleanup(self):
        payload = b"x" * (2 * 1024 * 1024 + 512)
        f1 = self.sources / "3D" / "clip_a.mp4"
        f2 = self.sources / "3D" / "clip_b.mp4"
        f1.write_bytes(payload)
        f2.write_bytes(payload)

        p1 = ScanProgress()
        plans1 = build_plans([self.sources / "3D"], self.library, progress=p1, file_index=self.index)
        self.assertEqual(len(plans1), 2)
        self.assertGreater(p1.bytes_read, 0)

        p2 = ScanProgress()
        dups = duplicate_files([self.library, self.sources / "3D"], p2, self.sources, file_index=self.index)
        self.assertEqual(len(dups), 1)
        self.assertEqual(p2.bytes_read, 0)
        self.assertGreater(p2.cache_hits, 0)

        p3 = ScanProgress()
        dups_force = duplicate_files(
            [self.library, self.sources / "3D"], p3, self.sources, file_index=self.index, force_recheck=True
        )
        self.assertEqual(len(dups_force), 1)
        self.assertGreater(p3.bytes_read, 0)

    def test_same_size_modified_file_invalidates_cache(self):
        f1 = self.sources / "3D" / "a.mp4"
        f2 = self.sources / "3D" / "b.mp4"
        f1.write_bytes(b"A" * 4096)
        f2.write_bytes(b"A" * 4096)

        p1 = ScanProgress()
        dups1 = duplicate_files([self.sources / "3D"], p1, self.sources, file_index=self.index)
        self.assertEqual(len(dups1), 1)

        f2.write_bytes(b"B" * 4096)
        st = f2.stat()
        os.utime(f2, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))

        p2 = ScanProgress()
        dups2 = duplicate_files([self.sources / "3D"], p2, self.sources, file_index=self.index)
        self.assertEqual(len(dups2), 0)

    def test_move_preserves_cached_hash(self):
        payload = b"M" * 8192
        f1 = self.sources / "3D" / "vid1.mp4"
        f2 = self.sources / "3D" / "vid2.mp4"
        f1.write_bytes(payload)
        f2.write_bytes(payload)

        plans = build_plans([self.sources / "3D"], self.library, file_index=self.index)
        moved, failed, errors, _ = execute_plans(
            plans,
            self.logs / "undo_log_test.csv",
            protected_roots=[self.sources, self.sources / "3D"],
            file_index=self.index,
        )
        self.assertEqual(moved, 1)
        self.assertEqual(failed, 0)
        self.assertEqual(errors, [])

        p = ScanProgress()
        dups = duplicate_files([self.library, self.sources / "3D"], p, self.sources, file_index=self.index)
        self.assertEqual(len(dups), 1)
        self.assertEqual(p.bytes_read, 0)

    def test_nfo_parse_cache(self):
        nfo_dir = self.library / "03_动漫_3D"
        nfo_dir.mkdir(parents=True)
        nfo = nfo_dir / "demo.nfo"
        nfo.write_text('<?xml version="1.0" encoding="utf-8"?><movie><tag>3d</tag></movie>', encoding="utf-8")
        rules = {
            "nfo_tag_element": "tag",
            "also_clean_genre": True,
            "keep_unmapped_tags": True,
            "blacklist_exact": [],
            "blacklist_regex": [],
            "synonym_map": {"形态/3D": ["3d", "3D"]},
            "path_auto_tags": [],
            "filename_auto_tags": [],
        }

        p1 = ScanProgress()
        r1 = process_library_tags(self.library, rules, execute=False, progress=p1, file_index=self.index)
        self.assertEqual(r1["stats"]["updated_nfo"], 1)
        self.assertEqual(p1.cache_hits, 0)

        p2 = ScanProgress()
        r2 = process_library_tags(self.library, rules, execute=False, progress=p2, file_index=self.index)
        self.assertEqual(r2["stats"]["updated_nfo"], 1)
        self.assertEqual(p2.cache_hits, 1)

    def test_cancellation_stops_scan(self):
        (self.sources / "3D" / "x.mp4").write_bytes(b"1234")
        cancel = threading.Event()
        cancel.set()
        progress = ScanProgress(cancel_event=cancel)
        with self.assertRaises(ScanCancelled):
            build_plans([self.sources / "3D"], self.library, progress=progress, file_index=self.index)

    def test_task_store_persistence_recovery_and_pagination(self):
        store = TaskStore(self.logs / "tasks.sqlite3")
        store.create_task("t1", kind="organize", mode="", execute=False, scope_key="k1", options={})
        store.create_task("t2", kind="organize", mode="", execute=True, scope_key="k2", options={})

        recovered = store.recover_on_startup()
        self.assertEqual(recovered, 2)
        self.assertEqual(store.get_task("t1")["status"], "interrupted")
        self.assertEqual(store.get_task("t2")["status"], "interrupted")

        big_items = [{"src": f"/sources/3D/{i}.mp4", "dst": f"/library/{i}.mp4", "status": "PLANNED"} for i in range(150)]
        for item in big_items[100:]:
            item["category"] = "03_动漫_3D"
        store.save_preview(
            slot="organize",
            task_id="t1",
            preview_id="pid1",
            scope_key="k1",
            options={"selected_sources": ["3D"]},
            index_versions={"/sources": 1},
            rules_version="",
            summary={"total": 150, "planned": 150},
            items=big_items,
        )
        store.save_preview(
            slot="cleanup:duplicate",
            task_id="t3",
            preview_id="pid0",
            scope_key="k3",
            options={"mode": "duplicate"},
            index_versions={"/sources": 1},
            rules_version="",
            summary={"mode": "duplicate", "planned": 0, "bytes": 0, "items": []},
            items=[],
        )

        previews = store.list_previews()
        self.assertIn("organize", previews)
        self.assertIn("cleanup:duplicate", previews)
        self.assertEqual(previews["cleanup:duplicate"]["result"]["planned"], 0)

        page2 = store.get_preview_items("organize", offset=100, limit=50)
        self.assertEqual(page2["total"], 150)
        self.assertEqual(len(page2["items"]), 50)
        self.assertEqual(page2["items"][0]["src"], "/sources/3D/100.mp4")
        filtered = store.get_preview_items("organize", offset=10, limit=5, category="03_动漫_3D")
        self.assertEqual(filtered["total"], 50)
        self.assertEqual(filtered["items"], big_items[110:115])

    def test_get_preview_video_groups_filters_planned_main_videos(self):
        store = TaskStore(self.logs / "tasks.sqlite3")
        items = [
            {"status": "PLANNED", "category": "01_可刮削影视", "src": "/lib/a.mp4", "video_group": "/lib/a.mp4"},
            {"status": "PLANNED", "category": "01_可刮削影视", "src": "/lib/a.zh.srt", "video_group": "/lib/a.mp4"},
            {"status": "REVIEW", "category": "待核对", "src": "/lib/conflict.mp4", "video_group": ""},
            {"status": "PLANNED", "category": "03_动漫_3D", "src": "/lib/b.mp4", "video_group": "/lib/b.mp4"},
            {"status": "PLANNED", "category": "03_动漫_3D", "src": "/lib/b.mp4", "video_group": "/lib/b.mp4"},
            {"status": "PLANNED", "category": "02_素人_社媒", "src": "/lib/c.mp4", "video_group": "/lib/c.mp4"},
        ]
        store.save_preview(
            slot="organize",
            task_id="tr",
            preview_id="codes-pid",
            scope_key="kr",
            options={"review_codes": True},
            index_versions={},
            rules_version="",
            summary={"review_codes": True, "candidate_videos": 3},
            items=items,
        )
        all_groups = store.get_preview_video_groups("organize")
        self.assertEqual(all_groups["preview_id"], "codes-pid")
        self.assertEqual(all_groups["videos"], ["/lib/a.mp4", "/lib/b.mp4", "/lib/c.mp4"])
        self.assertEqual(all_groups["total"], 3)

        only_3d = store.get_preview_video_groups("organize", category="03_动漫_3D")
        self.assertEqual(only_3d["videos"], ["/lib/b.mp4"])
        self.assertEqual(only_3d["total"], 1)

        missing = store.get_preview_video_groups("cleanup:duplicate")
        self.assertEqual(missing["total"], 0)
        self.assertTrue(missing["stale"])


if __name__ == "__main__":
    unittest.main()
