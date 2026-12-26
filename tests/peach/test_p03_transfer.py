#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P0.3 单元测试：大文件复制实时进度、停滞检测、回退统计、空间预检、中断恢复、追加回滚日志与同卷探测。"""

import csv
import errno
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = str(Path(__file__).resolve().parents[2])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from module.peach.file_index import FileIndex
from module.peach.task_store import TaskStore
from module.peach.transfer import (
    MovePlan,
    ScanProgress,
    execute_plans,
    file_sha256,
    move_exclusive,
    probe_move_capability,
    reconcile_interrupted_moves,
    run_undo,
)


class P03TransferTests(unittest.TestCase):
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
        self.store = TaskStore(self.logs / "tasks.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def test_fast_link_zero_copy_and_same_inode(self):
        src = self.sources / "3D" / "fast.mp4"
        dst = self.library / "03_动漫_3D" / "fast.mp4"
        src.write_bytes(b"F" * 4096)
        orig_ino = src.stat().st_ino

        progress = ScanProgress()
        mode = move_exclusive(src, dst, progress=progress)
        self.assertEqual(mode, "fast")
        self.assertFalse(src.exists())
        self.assertTrue(dst.exists())
        self.assertEqual(dst.stat().st_ino, orig_ino)
        self.assertEqual(progress.fast_moves, 1)
        self.assertEqual(progress.copy_moves, 0)
        self.assertEqual(progress.copied_bytes, 0)
        self.assertEqual(progress.archived_bytes, 4096)

    def test_exdev_fallback_copy_progress_and_temp_cleanup(self):
        src = self.sources / "3D" / "big.mp4"
        dst = self.library / "03_动漫_3D" / "big.mp4"
        payload = os.urandom(3 * 1024 * 1024 + 123)
        src.write_bytes(payload)
        orig_hash = file_sha256(src)

        real_link = os.link

        def link_exdev_for_src(a, b, *args, **kwargs):
            if Path(a) == src:
                raise OSError(errno.EXDEV, "Cross-device link")
            return real_link(a, b, *args, **kwargs)

        progress = ScanProgress()
        with patch("module.peach.transfer.os.link", side_effect=link_exdev_for_src):
            mode = move_exclusive(src, dst, progress=progress)

        self.assertEqual(mode, "copy")
        self.assertFalse(src.exists())
        self.assertTrue(dst.exists())
        self.assertEqual(file_sha256(dst), orig_hash)
        self.assertEqual(progress.copy_moves, 1)
        self.assertEqual(progress.copied_bytes, len(payload))
        self.assertEqual(progress.current_bytes, len(payload))
        self.assertEqual(progress.fallback_errors.get("EXDEV"), 1)
        leftovers = [p for p in dst.parent.iterdir() if p.name.startswith(".peach-move-")]
        self.assertEqual(leftovers, [])

    def test_insufficient_disk_space_preserves_source(self):
        src = self.sources / "3D" / "huge.mp4"
        dst = self.library / "03_动漫_3D" / "huge.mp4"
        src.write_bytes(b"X" * 8192)

        def link_exdev(a, b, *args, **kwargs):
            raise OSError(errno.EXDEV, "Cross-device link")

        fake_usage = shutil._ntuple_diskusage(10000, 9000, 1000)
        with (
            patch("module.peach.transfer.os.link", side_effect=link_exdev),
            patch("module.peach.transfer.shutil.disk_usage", return_value=fake_usage),
        ):
            with self.assertRaises(OSError):
                move_exclusive(src, dst)

        self.assertTrue(src.exists())
        self.assertFalse(dst.exists())

    def test_stall_detection_thresholds_and_recovery(self):
        p = ScanProgress()
        self.assertEqual(p.snapshot()["stall_state"], "")
        p.last_progress_at = time.time() - 75
        self.assertEqual(p.snapshot()["stall_state"], "waiting_disk")
        p.last_progress_at = time.time() - 320
        self.assertEqual(p.snapshot()["stall_state"], "stalled")
        p.touch()
        self.assertEqual(p.snapshot()["stall_state"], "")

    def test_reconcile_interrupted_moves_all_cases_and_idempotent(self):
        undo_csv = self.logs / "undo_log_rec.csv"

        src1 = self.sources / "3D" / "c1.mp4"
        dst1 = self.library / "03_动漫_3D" / "c1.mp4"
        dst1.write_bytes(b"1111")
        st1 = dst1.stat()
        self.store.journal_intent("t1", 1, src=str(src1), dst=str(dst1), src_dev="0", src_ino="0", src_size=4, src_mtime_ns=st1.st_mtime_ns, undo_log=str(undo_csv))
        self.store.journal_update("t1", 1, stage="published", dst_dev=str(st1.st_dev), dst_ino=str(st1.st_ino), dst_size=4, dst_mtime_ns=st1.st_mtime_ns, move_mode="copy")

        src2 = self.sources / "3D" / "c2.mp4"
        dst2 = self.library / "03_动漫_3D" / "c2.mp4"
        tmp2 = self.library / "03_动漫_3D" / ".peach-move-abc.tmp"
        src2.write_bytes(b"2222")
        tmp2.write_bytes(b"22")
        st2 = src2.stat()
        self.store.journal_intent("t1", 2, src=str(src2), dst=str(dst2), src_dev=str(st2.st_dev), src_ino=str(st2.st_ino), src_size=4, src_mtime_ns=st2.st_mtime_ns, undo_log=str(undo_csv))
        self.store.journal_update("t1", 2, stage="copying", temp_path=str(tmp2), move_mode="copy")

        src3 = self.sources / "3D" / "c3.mp4"
        dst3 = self.library / "03_动漫_3D" / "c3.mp4"
        src3.write_bytes(b"3333")
        dst3.write_bytes(b"3333")
        st3 = src3.stat()
        self.store.journal_intent("t1", 3, src=str(src3), dst=str(dst3), src_dev=str(st3.st_dev), src_ino=str(st3.st_ino), src_size=4, src_mtime_ns=st3.st_mtime_ns, undo_log=str(undo_csv))
        self.store.journal_update("t1", 3, stage="published", move_mode="copy")

        src4 = self.sources / "3D" / "c4.mp4"
        dst4 = self.library / "03_动漫_3D" / "c4.mp4"
        src4.write_bytes(b"4444")
        dst4.write_bytes(b"9999")
        st4 = src4.stat()
        self.store.journal_intent("t1", 4, src=str(src4), dst=str(dst4), src_dev=str(st4.st_dev), src_ino=str(st4.st_ino), src_size=4, src_mtime_ns=st4.st_mtime_ns, undo_log=str(undo_csv))
        self.store.journal_update("t1", 4, stage="published", move_mode="copy")

        r1 = reconcile_interrupted_moves(self.store, self.index)
        self.assertEqual(r1["committed"], 1)
        self.assertEqual(r1["cleaned_temp"], 1)
        self.assertEqual(r1["both_exist_matched"], 1)
        self.assertEqual(r1["manual_review"], 1)
        self.assertFalse(tmp2.exists())

        reconcile_interrupted_moves(self.store, self.index)
        with undo_csv.open("r", newline="", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["current_path"], str(dst1))

    def test_probe_and_legacy_undo_remap(self):
        probe = probe_move_capability(self.sources, self.library)
        self.assertTrue(probe["same_device"])
        self.assertTrue(probe["archive_fast"])
        self.assertTrue(probe["undo_fast"])

        dst = self.library / "03_动漫_3D" / "legacy.mp4"
        orig = self.sources / "3D" / "legacy.mp4"
        dst.write_bytes(b"L" * 1024)
        undo_csv = self.logs / "undo_log_legacy.csv"
        with undo_csv.open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["current_path", "original_path"])
            w.writerow([str(Path("/old_lib/03_动漫_3D/legacy.mp4")), str(Path("/old_src/3D/legacy.mp4"))])

        # 默认安全策略：缺少文件身份信息且无 move_journal 记录的旧 2 列 CSV 必须拒绝自动回滚
        blocked_r, blocked_f, blocked_errs = run_undo(
            undo_csv,
            self.sources,
            self.library,
            legacy_source_root=Path("/old_src"),
            legacy_target_root=Path("/old_lib"),
        )
        self.assertEqual(blocked_r, 0)
        self.assertEqual(blocked_f, 1)
        self.assertTrue(any("人工核对" in e for e in blocked_errs))
        self.assertTrue(dst.exists())

        # 显式 allow_unverified_legacy=True 时仍支持人工确认后按旧路径映射回滚
        restored, failed, errors = run_undo(
            undo_csv,
            self.sources,
            self.library,
            legacy_source_root=Path("/old_src"),
            legacy_target_root=Path("/old_lib"),
            allow_unverified_legacy=True,
        )
        self.assertEqual(restored, 1)
        self.assertEqual(failed, 0)
        self.assertEqual(errors, [])
        self.assertTrue(orig.exists())

    def test_execute_plans_undo_append_reuses_csv_without_duplicate_header_or_bom(self):
        undo_csv = self.logs / "undo_log_batch.csv"
        s1 = self.sources / "3D" / "a.mp4"
        s2 = self.sources / "3D" / "b.mp4"
        d1 = self.library / "03_动漫_3D" / "a.mp4"
        d2 = self.library / "03_动漫_3D" / "b.mp4"
        s1.write_bytes(b"aaa")
        s2.write_bytes(b"bbb")

        m1, f1, _, _ = execute_plans(
            [MovePlan(s1, d1, "03_动漫_3D", "first")],
            undo_csv,
            cleanup_empty_subdirs=False,
            undo_append=True,
        )
        m2, f2, _, _ = execute_plans(
            [MovePlan(s2, d2, "03_动漫_3D", "second")],
            undo_csv,
            cleanup_empty_subdirs=False,
            undo_append=True,
        )
        self.assertEqual((m1, f1, m2, f2), (1, 0, 1, 0))

        raw = undo_csv.read_text(encoding="utf-8-sig")
        self.assertNotIn("\ufeff", raw)
        self.assertEqual(raw.count("current_path,original_path"), 1)
        restored, failed, errors = run_undo(undo_csv, self.sources, self.library)
        self.assertEqual((restored, failed, errors), (2, 0, []))
        self.assertTrue(s1.exists() and s2.exists())

        with self.assertRaises(FileExistsError):
            s3 = self.sources / "3D" / "c.mp4"
            s3.write_bytes(b"ccc")
            execute_plans(
                [MovePlan(s3, self.library / "03_动漫_3D" / "c.mp4", "03_动漫_3D", "default")],
                undo_csv,
                cleanup_empty_subdirs=False,
                undo_append=False,
            )


if __name__ == "__main__":
    unittest.main()
