#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第七轮审核安全回归测试：身份锁定、批次不可覆盖根绑定、CSV 完整性重建与失败事务收口。"""

from __future__ import annotations

import csv
import os
import sys
import tempfile
import types
import unittest
from contextlib import closing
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
from module.peach import transfer
from module.peach.config import PeachConfig


class Round7SafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.downloads = self.root / "downloads"
        self.other = self.root / "other"
        self.asmr = self.root / "asmr_library"
        self.library = self.root / "PeachVault"
        self.data_dir = self.root / "peach_data"
        for d in (self.downloads, self.other, self.asmr, self.library, self.data_dir):
            d.mkdir(parents=True)

        self.peach_cfg = PeachConfig(
            enable=True,
            library_root=str(self.library),
            external_sources_dir=str(self.other),
            rollback_roots=[str(self.downloads)],
            data_dir=str(self.data_dir),
            mounts={
                "/media/PeachVault": str(self.library),
                "/media/other": str(self.other),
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
                    "channels": ["PeachChan"],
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

    def _plan(self, filename: str = "clip.mp4", nfo: bool = True) -> tuple[Path, Path, dict]:
        src = self.downloads / "PeachChan" / filename
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(b"AAAA")
        if nfo:
            src.with_suffix(".nfo").write_bytes(b"<movie/>")
        entry = next(
            e for e in organizer.build_plan(self.org_cfg)["entries"]
            if Path(e["source"]) == src
        )
        return src, Path(entry["target"]), entry

    # --- P0 #1: 去重哈希期间源件/保留件替换或删除，以及严禁降级备份删除 ---

    def test_dedup_source_replaced_while_hashing(self) -> None:
        src, dst, _ = self._plan(nfo=False)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(b"AAAA")
        entry = organizer.build_plan(self.org_cfg)["entries"][0]
        real_sha = organizer._sha256

        def _swap_src(p):
            h = real_sha(p)
            if Path(p) == src and src.read_bytes() == b"AAAA":
                src.rename(src.with_suffix(".prev"))
                src.write_bytes(b"UNIQUE VIDEO")
            return h

        with mock.patch.object(organizer, "_sha256", _swap_src):
            res = organizer.execute_plan(self.org_cfg, [entry["id"]], conflict_policy="dedupe")

        self.assertFalse(res["ok"])
        self.assertEqual(res["results"][0]["status"], "failed")
        self.assertEqual(src.read_bytes(), b"UNIQUE VIDEO")
        self.assertEqual(len(self.svc.cleanup.trash()), 0)

    def test_dedup_keeper_replaced_or_deleted_while_hashing_and_no_fallback(self) -> None:
        # 场景 A：保留件在哈希后被替换
        src, dst, _ = self._plan("k_swap.mp4", nfo=False)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(b"AAAA")
        entry = organizer.build_plan(self.org_cfg)["entries"][0]
        real_sha = organizer._sha256

        def _swap_keeper(p):
            h = real_sha(p)
            if Path(p) == dst and dst.read_bytes() == b"AAAA":
                dst.write_bytes(b"DIFFERENT-KEEPER")
            return h

        with mock.patch.object(organizer, "_sha256", _swap_keeper):
            res = organizer.execute_plan(self.org_cfg, [entry["id"]], conflict_policy="dedupe")

        self.assertFalse(res["ok"])
        self.assertTrue(src.is_file())
        self.assertEqual(src.read_bytes(), b"AAAA")
        self.assertEqual(len(self.svc.cleanup.trash()), 0)

        # 场景 B：保留件在哈希后被删除
        dst.write_bytes(b"AAAA")
        entry = organizer.build_plan(self.org_cfg)["entries"][0]

        def _delete_keeper(p):
            h = real_sha(p)
            if Path(p) == dst:
                dst.unlink()
            return h

        with mock.patch.object(organizer, "_sha256", _delete_keeper):
            res2 = organizer.execute_plan(self.org_cfg, [entry["id"]], conflict_policy="dedupe")

        self.assertFalse(res2["ok"])
        self.assertTrue(src.is_file())
        self.assertEqual(len(self.svc.cleanup.trash()), 0)

        # 场景 C：cleanup.archive 报 ValueError 时禁止降级 _backup_file + os.remove
        dst.write_bytes(b"AAAA")
        entry = organizer.build_plan(self.org_cfg)["entries"][0]
        with mock.patch.object(self.svc.cleanup, "archive", side_effect=ValueError("保留文件已变化")), \
             mock.patch.object(organizer, "_backup_file") as mock_bak:
            res3 = organizer.execute_plan(self.org_cfg, [entry["id"]], conflict_policy="dedupe")
        self.assertFalse(res3["ok"])
        mock_bak.assert_not_called()
        self.assertTrue(src.is_file())

    def test_cleanup_archive_detects_keeper_deleted_during_link(self) -> None:
        from module.peach.cleanup import Candidate, signature

        src = self.downloads / "PeachChan" / "link_race.mp4"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(b"AAAA")
        keeper = self.library / "02_素人_社媒" / "tg" / "PeachChan" / "link_race.mp4"
        keeper.parent.mkdir(parents=True, exist_ok=True)
        keeper.write_bytes(b"AAAA")
        cand = Candidate(
            path=src.resolve(),
            fingerprint=signature(src.lstat()),
            size=4,
            keeper=keeper.resolve(),
            keeper_fingerprint=signature(keeper.lstat()),
        )
        real_link = os.link

        def _link_and_delete_keeper(a, b, *args, **kwargs):
            real_link(a, b, *args, **kwargs)
            keeper.unlink()

        with mock.patch("module.peach.cleanup.os.link", side_effect=_link_and_delete_keeper):
            with closing(self.svc.cleanup.connect()) as db:
                with self.assertRaises((ValueError, FileNotFoundError)):
                    self.svc.cleanup.archive(db, cand)
        self.assertTrue(src.is_file())
        self.assertEqual(len(self.svc.cleanup.trash()), 0)

    # --- P0 #2: 直通整理失败撤回严格校验发布身份 ---

    def test_direct_move_compensation_refuses_swapped_video(self) -> None:
        src, dst, entry = self._plan()
        real_move = transfer.move_exclusive

        def _fail_nfo(a, b, *args, **kwargs):
            if a.suffix == ".nfo":
                dst.rename(dst.with_suffix(".prev"))
                dst.write_bytes(b"NEW VIDEO")
                raise OSError("busy NFO")
            return real_move(a, b, *args, **kwargs)

        with mock.patch.object(transfer, "move_exclusive", _fail_nfo):
            res = organizer.execute_plan(self.org_cfg, [entry["id"]])
        self.assertFalse(res["ok"])
        self.assertEqual(dst.read_bytes(), b"NEW VIDEO")
        self.assertFalse(src.exists())
        self.assertTrue(src.with_suffix(".nfo").is_file())
        self.assertEqual(self.svc.task_store.journal_summary().get("manual_review"), 1)

    # --- P0 #3: 回滚预检后移动前逐个重检身份 ---

    def test_undo_rechecks_member_identity_after_preflight(self) -> None:
        src, dst, entry = self._plan()
        res = organizer.execute_plan(self.org_cfg, [entry["id"]])
        self.assertTrue(res["ok"])
        log_name = Path(res["results"][0]["backup"]).name
        real_move = transfer.move_exclusive

        def _swap_video_after_nfo(a, b, *args, **kwargs):
            out = real_move(a, b, *args, **kwargs)
            if a == dst.with_suffix(".nfo") and dst.exists():
                dst.rename(dst.with_suffix(".prev"))
                dst.write_bytes(b"NEW VIDEO")
            return out

        with mock.patch.object(transfer, "move_exclusive", _swap_video_after_nfo):
            undo = self.svc.run_undo_log(log_name)
        self.assertEqual(undo["status"], "needs_review")
        self.assertEqual(dst.read_bytes(), b"NEW VIDEO")
        self.assertFalse(src.exists())
        self.assertTrue(dst.with_suffix(".nfo").is_file())

    # --- P1 #4 & #5: 批次根身份不可覆盖 & 外部源登记根身份 ---

    def test_batch_root_identity_immutable_and_external_source_protected(self) -> None:
        s1, d1, e1 = self._plan("first.mp4", nfo=False)
        r1 = organizer.execute_plan(self.org_cfg, [e1["id"]])
        log1 = Path(r1["results"][0]["backup"]).name
        self.downloads.rename(self.root / "downloads_offline")
        self.downloads.mkdir()
        self.assertEqual(self.svc.run_undo_log(log1)["status"], "waiting_retry")

        _, _, e2 = self._plan("second.mp4", nfo=False)
        r2 = organizer.execute_plan(self.org_cfg, [e2["id"]])
        self.assertTrue(r2["ok"])
        # 新批次不得覆盖旧批次根身份，旧批次重试仍停在 waiting_retry
        self.assertEqual(self.svc.run_undo_log(log1)["status"], "waiting_retry")
        self.assertTrue(d1.is_file() and not s1.exists())

        # 外部源整理同样登记不可覆盖根身份快照
        ext_src = self.other / "tg" / "ext.mp4"
        ext_src.parent.mkdir(parents=True, exist_ok=True)
        ext_src.write_bytes(b"EXT")
        prev = self.svc.organize({"selected_sources": ["tg"]})
        ex = self.svc.organize({"selected_sources": ["tg"], "execute": True, "preview_id": prev["preview_id"]})
        self.assertEqual(ex["moved"], 1)
        ext_log = Path(ex["undo_log"]).name
        self.other.rename(self.root / "other_offline")
        self.other.mkdir()
        u_ext = self.svc.run_undo_log(ext_log)
        self.assertEqual(u_ext["status"], "waiting_retry")
        self.assertFalse(ext_src.exists())

    # --- P1 #6: CSV 截断、缺失、重复、乱序与旧无记录 CSV ---

    def test_csv_integrity_truncated_missing_duplicate_reordered_and_legacy(self) -> None:
        # 截断 CSV（仅留视频行）-> 启动修复补回 NFO 后整组回滚
        src, dst, e = self._plan("trunc.mp4")
        res = organizer.execute_plan(self.org_cfg, [e["id"]])
        log = Path(res["results"][0]["backup"])
        lines = log.read_bytes().splitlines(keepends=True)
        self.assertEqual(len(lines), 3)
        log.write_bytes(b"".join(lines[:2]))
        svc2 = peach_service.PeachService(self.svc.config)
        svc2.startup()
        u = svc2.run_undo_log(log.name)
        self.assertEqual((u["restored"], u["failed"], u["status"]), (2, 0, "completed"))
        self.assertTrue(src.is_file() and src.with_suffix(".nfo").is_file())

        # 整份 CSV 被删除（尚无回滚提交记录）-> 从 SQLite 重建并完整回滚
        s2, d2, e2 = self._plan("gone.mp4")
        res2 = organizer.execute_plan(self.org_cfg, [e2["id"]])
        log2 = Path(res2["results"][0]["backup"])
        log2.unlink()
        svc2.startup()
        self.assertTrue(log2.is_file())
        u2 = svc2.run_undo_log(log2.name)
        self.assertEqual((u2["restored"], u2["failed"], u2["status"]), (2, 0, "completed"))
        self.assertTrue(s2.is_file() and s2.with_suffix(".nfo").is_file())

        # CSV 含重复行 -> 原子去重并正常整组回滚
        s3, d3, e3 = self._plan("dup_row.mp4")
        res3 = organizer.execute_plan(self.org_cfg, [e3["id"]])
        log3 = Path(res3["results"][0]["backup"])
        raw3 = log3.read_bytes().splitlines(keepends=True)
        log3.write_bytes(b"".join(raw3 + [raw3[1]]))
        u3 = svc2.run_undo_log(log3.name)
        self.assertEqual((u3["restored"], u3["failed"], u3["status"]), (2, 0, "completed"))
        self.assertTrue(s3.is_file() and s3.with_suffix(".nfo").is_file())

        # CSV 顺序颠倒 -> 不拆分文件组，完整回滚
        s4, d4, e4 = self._plan("reorder.mp4")
        res4 = organizer.execute_plan(self.org_cfg, [e4["id"]])
        log4 = Path(res4["results"][0]["backup"])
        raw4 = log4.read_bytes().splitlines(keepends=True)
        log4.write_bytes(raw4[0] + raw4[2] + raw4[1])
        u4 = svc2.run_undo_log(log4.name)
        self.assertEqual((u4["restored"], u4["failed"], u4["status"]), (2, 0, "completed"))
        self.assertTrue(s4.is_file() and s4.with_suffix(".nfo").is_file())

        # 缺失整份 CSV 且已有部分回滚记录 -> 拒绝盲猜索引，转 needs_review
        s5, d5, e5 = self._plan("partial_gone.mp4")
        res5 = organizer.execute_plan(self.org_cfg, [e5["id"]])
        log5 = Path(res5["results"][0]["backup"])
        svc2.task_store.record_undo_group_plan(
            log5.name, "g-0",
            [{"row_key": "0", "src_cur": str(d5), "dst_orig": str(s5), "is_video": True}],
        )
        svc2.task_store.finalize_undo_group(log5.name, "g-0", "committed", row_keys=["0"], total_csv_rows=2)
        log5.unlink()
        u5 = svc2.run_undo_log(log5.name)
        self.assertEqual(u5["status"], "needs_review")
        self.assertEqual(u5["restored"], 0)
        self.assertTrue(d5.is_file() and d5.with_suffix(".nfo").is_file())

        # 无 SQLite 记录的旧 2 列 CSV 保持原安全拦截行为
        legacy_dst = self.library / "02_素人_社媒" / "tg" / "PeachChan" / "legacy_only.mp4"
        legacy_dst.parent.mkdir(parents=True, exist_ok=True)
        legacy_dst.write_bytes(b"LEGACY")
        legacy_log = self.data_dir / "undo_log_old_no_db.csv"
        with legacy_log.open("w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(["current_path", "original_path"])
            w.writerow([str(legacy_dst), str(self.downloads / "PeachChan" / "legacy_only.mp4")])
        u_leg = svc2.run_undo_log(legacy_log.name)
        self.assertEqual(u_leg["restored"], 0)
        self.assertEqual(u_leg["failed"], 1)
        self.assertEqual(u_leg["status"], "needs_review")

    # --- P2 #7: 首项失败后未尝试成员原子标为 not_started，重试与重启无虚假待核对 ---

    def test_failed_group_marks_unattempted_not_started_and_retry_is_clean(self) -> None:
        src, dst, entry = self._plan("retry3.mp4")
        src.with_suffix(".srt").write_bytes(b"subs")
        entry = organizer.build_plan(self.org_cfg)["entries"][0]
        with mock.patch.object(transfer, "move_exclusive", side_effect=OSError("video busy")):
            self.assertFalse(organizer.execute_plan(self.org_cfg, [entry["id"]])["ok"])

        with closing(self.svc.task_store._connect()) as conn:
            stages = [r["stage"] for r in conn.execute("SELECT stage FROM move_journal ORDER BY seq").fetchall()]
        self.assertEqual(stages.count("failed"), 1)
        self.assertEqual(stages.count("not_started"), 2)

        entry = organizer.build_plan(self.org_cfg)["entries"][0]
        self.assertTrue(organizer.execute_plan(self.org_cfg, [entry["id"]])["ok"])
        self.svc.startup()
        self.svc.startup()
        self.assertEqual(len(self.svc.task_store.list_incomplete_journal()), 0)
        self.assertTrue(dst.is_file() and dst.with_suffix(".nfo").is_file() and dst.with_suffix(".srt").is_file())


if __name__ == "__main__":
    unittest.main()
