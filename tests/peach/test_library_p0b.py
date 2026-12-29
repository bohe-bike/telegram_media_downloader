#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Peach 库内整理工作台 P0-B 核心与事务层单元测试。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from module.peach.classifier import ANIMATION, INBOX, SCRAPABLE, SOCIAL
from module.peach.library import (
    build_library_move_plans,
    prune_stale_library_draft,
    rescan_library_dirs,
    scan_library,
)
from module.peach.task_store import TaskStore
from module.peach.transfer import (
    MovePlan,
    derive_undo_batch_status,
    execute_plans,
    find_undo_dependent_batches,
    reconcile_interrupted_moves,
    run_undo,
)


def _touch(path: Path, data: bytes = b"video-bytes") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _stat_id(path: Path) -> tuple[str, str, int, int]:
    st = path.stat(follow_symlinks=False)
    return (str(st.st_dev), str(st.st_ino), int(st.st_size), int(st.st_mtime_ns))


def _scan_items(lib: Path, data_dir: Path, store: TaskStore) -> list[dict]:
    scan_library(lib, data_dir, store)
    _, _, _, items = store.load_library_snapshot()
    return items


class PeachLibraryP0BCoreTests(unittest.TestCase):
    def test_twenty_video_mixed_routing_with_keep_and_defer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            store = TaskStore(data_dir / "tasks.sqlite3")

            # 在 01_可刮削影视/糖心合集/子集 下构造 20 部无可靠番号视频
            for idx in range(20):
                _touch(
                    lib / SCRAPABLE / "糖心合集" / "子集" / f"clip_{idx:02d}.mp4",
                    f"video-{idx:02d}".encode("utf-8"),
                )

            items = _scan_items(lib, data_dir, store)
            self.assertEqual(len(items), 20)
            by_name = {it["filename"]: it for it in items}

            keep_it = by_name["clip_18.mp4"]
            defer_it = by_name["clip_19.mp4"]
            store.set_library_review_decision(
                keep_it["item_id"],
                "keep",
                dev=keep_it["dev"],
                ino=keep_it["ino"],
                size=keep_it["size"],
                mtime_ns=keep_it["mtime_ns"],
            )
            store.set_library_review_decision(
                defer_it["item_id"],
                "defer",
                dev=defer_it["dev"],
                ino=defer_it["ino"],
                size=defer_it["size"],
                mtime_ns=defer_it["mtime_ns"],
            )
            items = _scan_items(lib, data_dir, store)
            by_name = {it["filename"]: it for it in items}

            # 全选 20 部（含 keep/defer）：16 部社媒糖心保留嵌套合集，2 部逐片覆盖为动漫 MMD
            all_ids = [it["item_id"] for it in items]
            override_mmd = {
                by_name["clip_16.mp4"]["item_id"]: {
                    "category": ANIMATION,
                    "mode": "keep_collection",
                    "subcategory": "MMD",
                },
                by_name["clip_17.mp4"]["item_id"]: {
                    "category": ANIMATION,
                    "mode": "keep_collection",
                    "subcategory": "MMD",
                },
            }
            draft = {
                "selected_items": all_ids,
                "excluded_items": [],
                "item_overrides": override_mmd,
                "target_choice": {
                    "category": SOCIAL,
                    "mode": "keep_collection",
                    "source": "糖心",
                },
            }
            plans, summary, locked = build_library_move_plans(lib, items, draft, view="dir")

            self.assertEqual(summary["planned_video_count"], 18)
            self.assertEqual(summary["skipped_video_count"], 0)
            self.assertEqual(summary["noop_video_count"], 0)
            self.assertEqual(summary["kept_count"], 1)
            self.assertEqual(summary["deferred_count"], 1)
            self.assertEqual(summary["category_counts"], {SOCIAL: 16, ANIMATION: 2})
            self.assertTrue(summary["execution_enabled"])
            self.assertFalse(summary["read_only"])
            self.assertEqual(len(plans), 18)
            self.assertEqual(len(locked), 18)

            # 校验嵌套目录保留、不重复包含源大类 01、不经过 04、keep/defer 绝不在计划中
            moved_names = {p.src.name for p in plans}
            self.assertNotIn("clip_18.mp4", moved_names)
            self.assertNotIn("clip_19.mp4", moved_names)
            for p in plans:
                rel_dst = str(p.dst.relative_to(lib)).replace("\\", "/")
                self.assertNotIn(SCRAPABLE, rel_dst)
                self.assertNotIn(INBOX, rel_dst)
                self.assertTrue(p.manual_override)
                self.assertEqual(p.source_origin, "library")
                if p.src.name in ("clip_16.mp4", "clip_17.mp4"):
                    self.assertEqual(rel_dst, f"{ANIMATION}/MMD/糖心合集/子集/{p.src.name}")
                else:
                    self.assertEqual(rel_dst, f"{SOCIAL}/糖心/糖心合集/子集/{p.src.name}")

            # 即使通过 frozen_item_ids 显式传入 keep/defer 也绝不移动
            plans_f, summary_f, _ = build_library_move_plans(
                lib,
                items,
                draft,
                frozen_item_ids=all_ids,
            )
            self.assertEqual(len(plans_f), 18)
            self.assertEqual(summary_f["planned_video_count"], 18)

            # 校验 target_groups 聚合与样本上限
            self.assertEqual(len(summary["target_groups"]), 2)
            self.assertEqual(summary["target_groups"][0]["count"], 16)
            self.assertEqual(summary["target_groups"][0]["target_dir"], f"{SOCIAL}/糖心/糖心合集/子集")
            self.assertEqual(len(summary["target_groups"][0]["samples"]), 3)
            self.assertEqual(summary["target_groups"][1]["count"], 2)
            self.assertEqual(summary["target_groups"][1]["target_dir"], f"{ANIMATION}/MMD/糖心合集/子集")

    def test_no_code_to_01_blocked_even_allow_conflicts_and_manual_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            store = TaskStore(data_dir / "tasks.sqlite3")

            _touch(lib / SOCIAL / "misc" / "no_code_1.mp4", b"n1")
            _touch(lib / SOCIAL / "misc" / "no_code_2.mp4", b"n2")
            _touch(lib / SOCIAL / "misc" / "no_code_3.mp4", b"n3")
            _touch(lib / SOCIAL / "misc" / "SSIS-777.mp4", b"n4")
            items = _scan_items(lib, data_dir, store)
            by_name = {it["filename"]: it for it in items}

            # 1) 即使 allow_conflicts=True 也默认拦截无可靠番号进 01
            draft_block = {
                "selected_items": [by_name["no_code_1.mp4"]["item_id"]],
                "target_choice": {"category": SCRAPABLE, "mode": "keep_collection"},
            }
            plans, summary, _ = build_library_move_plans(
                lib, items, draft_block, allow_conflicts=True
            )
            self.assertEqual(plans, [])
            self.assertEqual(summary["planned_video_count"], 0)
            self.assertEqual(summary["missing_code_01_count"], 1)
            self.assertEqual(summary["skipped_video_count"], 1)
            self.assertFalse(summary["execution_enabled"])
            self.assertEqual(summary["items"][0]["status"], "REVIEW")

            # 2) 逐片 manual_code / confirm_no_code / 可靠番号 分别放行
            draft_ok = {
                "selected_items": [
                    by_name["no_code_1.mp4"]["item_id"],
                    by_name["no_code_2.mp4"]["item_id"],
                    by_name["no_code_3.mp4"]["item_id"],
                    by_name["SSIS-777.mp4"]["item_id"],
                ],
                "item_overrides": {
                    by_name["no_code_1.mp4"]["item_id"]: {
                        "category": SCRAPABLE,
                        "manual_code": "MIDA-849",
                    },
                    by_name["no_code_2.mp4"]["item_id"]: {
                        "category": SCRAPABLE,
                        "confirm_no_code": True,
                    },
                },
                "target_choice": {"category": SCRAPABLE, "mode": "keep_collection"},
            }
            plans2, summary2, locked2 = build_library_move_plans(lib, items, draft_ok)
            self.assertEqual(summary2["planned_video_count"], 3)
            self.assertEqual(summary2["missing_code_01_count"], 1)
            self.assertEqual(summary2["skipped_video_count"], 1)
            plan_by_name = {p.src.name: p for p in plans2}
            locked_by_name = {Path(e["rel_path"]).name: e for e in locked2}

            self.assertEqual(
                str(plan_by_name["no_code_1.mp4"].dst.relative_to(lib)).replace("\\", "/"),
                f"{SCRAPABLE}/MIDA-849/no_code_1.mp4",
            )
            self.assertEqual(plan_by_name["no_code_1.mp4"].detected_code, "MIDA-849")
            self.assertEqual(locked_by_name["no_code_1.mp4"]["detected_code"], "MIDA-849")
            self.assertIn("no_code_2.mp4", plan_by_name)
            self.assertIn("SSIS-777.mp4", plan_by_name)
            self.assertNotIn("no_code_3.mp4", plan_by_name)

    def test_same_category_reorg_noop_and_reject_04(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            store = TaskStore(data_dir / "tasks.sqlite3")

            _touch(lib / SOCIAL / "a" / "v.mp4", b"move-me")
            _touch(lib / SOCIAL / "糖心" / "a" / "same.mp4", b"stay-here")
            _touch(lib / ANIMATION / "MMD" / "to_inbox.mp4", b"no-04")
            items = _scan_items(lib, data_dir, store)
            by_name = {it["filename"]: it for it in items}

            # 同类重排：02/a/v.mp4 -> 02/糖心/a/v.mp4；
            # 02/糖心/a/same.mp4 用 direct + source="糖心" + folder_name="a" 命中原路径 -> NOOP；
            # 03/MMD/to_inbox.mp4 目标 04 -> SKIPPED
            draft = {
                "selected_items": [
                    by_name["v.mp4"]["item_id"],
                    by_name["same.mp4"]["item_id"],
                    by_name["to_inbox.mp4"]["item_id"],
                ],
                "item_overrides": {
                    by_name["same.mp4"]["item_id"]: {
                        "category": SOCIAL,
                        "mode": "direct",
                        "source": "糖心",
                        "folder_name": "a",
                    },
                    by_name["to_inbox.mp4"]["item_id"]: {
                        "category": INBOX,
                        "mode": "direct",
                    },
                },
                "target_choice": {
                    "category": SOCIAL,
                    "mode": "keep_collection",
                    "source": "糖心",
                },
            }
            plans, summary, _ = build_library_move_plans(lib, items, draft)
            self.assertEqual(summary["planned_video_count"], 1)
            self.assertEqual(summary["noop_video_count"], 1)
            self.assertEqual(summary["skipped_video_count"], 1)
            self.assertEqual(
                str(plans[0].dst.relative_to(lib)).replace("\\", "/"),
                f"{SOCIAL}/糖心/a/v.mp4",
            )
            rows_by_name = {Path(r["src_rel"]).name: r for r in summary["items"]}
            self.assertEqual(rows_by_name["same.mp4"]["status"], "NOOP")
            self.assertEqual(rows_by_name["same.mp4"]["reason"], "已在目标路径，无需移动")
            self.assertEqual(rows_by_name["to_inbox.mp4"]["status"], "SKIPPED")
            self.assertEqual(rows_by_name["to_inbox.mp4"]["reason"], "库内整理不将影片移回 04 待整理")

    def test_companions_shared_cover_collisions_and_exclude_copy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            store = TaskStore(data_dir / "tasks.sqlite3")

            # 1) 专属配套视频 + 重名冲突文件
            _touch(lib / SOCIAL / "src" / "dup.mp4", b"new-video")
            _touch(lib / SOCIAL / "src" / "dup.srt", b"new-sub")
            _touch(lib / ANIMATION / "MMD" / "src" / "dup.mp4", b"existing-video")

            # 2) 共用封面视频（同名不同格式共享 poster/nfo）
            _touch(lib / SOCIAL / "shared" / "pair.mp4", b"mp4-body")
            _touch(lib / SOCIAL / "shared" / "pair.mkv", b"mkv-body")
            _touch(lib / SOCIAL / "shared" / "pair.jpg", b"shared-cover")
            _touch(lib / SOCIAL / "shared" / "pair.nfo", b"<movie><title>Pair</title></movie>")

            items = _scan_items(lib, data_dir, store)
            by_rel = {it["rel_path"]: it for it in items}
            dup_it = by_rel[f"{SOCIAL}/src/dup.mp4"]
            pair_mp4 = by_rel[f"{SOCIAL}/shared/pair.mp4"]
            self.assertTrue(pair_mp4["shared_companions"])

            # 默认 conflict_policy="skip"：重名整组跳过，共用封面标 REVIEW
            draft = {
                "selected_items": [dup_it["item_id"], pair_mp4["item_id"]],
                "target_choice": {
                    "category": ANIMATION,
                    "mode": "keep_collection",
                    "subcategory": "MMD",
                },
            }
            plans_skip, sum_skip, _ = build_library_move_plans(lib, items, draft, conflict_policy="skip")
            self.assertEqual(plans_skip, [])
            self.assertEqual(sum_skip["skipped_video_count"], 2)
            skip_rows = {r["item_id"]: r for r in sum_skip["items"]}
            self.assertEqual(skip_rows[dup_it["item_id"]]["status"], "SKIPPED")
            self.assertEqual(skip_rows[pair_mp4["item_id"]]["status"], "REVIEW")
            self.assertTrue(skip_rows[pair_mp4["item_id"]]["is_conflict"])

            # conflict_policy="rename" + allow_conflicts=True：
            # dup.mp4 与 dup.srt 整组改名为 dup_1.mp4 / dup_1.srt（不覆盖）；
            # pair.mp4 虽被放行但共用封面/nfo 绝不随主视频移动！
            plans_ren, sum_ren, _ = build_library_move_plans(
                lib, items, draft, conflict_policy="rename", allow_conflicts=True
            )
            self.assertEqual(sum_ren["planned_video_count"], 2)
            self.assertEqual(sum_ren["companion_count"], 1)
            dst_names = sorted(p.dst.name for p in plans_ren)
            self.assertEqual(dst_names, ["dup_1.mp4", "dup_1.srt", "pair.mp4"])
            ren_rows = {r["item_id"]: r for r in sum_ren["items"]}
            self.assertTrue(ren_rows[dup_it["item_id"]]["renamed"])
            self.assertEqual(ren_rows[pair_mp4["item_id"]]["shared_companions"], [
                f"{SOCIAL}/shared/pair.jpg",
                f"{SOCIAL}/shared/pair.nfo",
            ])

            # 跨卷复制检测与 exclude_copy=True
            with mock.patch("module.peach.library._estimate_move_mode", return_value="copy"):
                plans_c, sum_c, _ = build_library_move_plans(
                    lib, items, draft, conflict_policy="rename", exclude_copy=False
                )
                self.assertEqual(sum_c["planned_video_count"], 1)
                self.assertEqual(sum_c["copy_videos"], 1)
                self.assertEqual(sum_c["copy_files"], 2)
                self.assertEqual(sum_c["copy_bytes"], len(b"new-video") + len(b"new-sub"))
                self.assertEqual(len(plans_c), 2)

                plans_ex, sum_ex, _ = build_library_move_plans(
                    lib, items, draft, conflict_policy="rename", exclude_copy=True
                )
                self.assertEqual(plans_ex, [])
                self.assertEqual(sum_ex["planned_video_count"], 0)
                ex_rows = {r["item_id"]: r for r in sum_ex["items"]}
                self.assertEqual(ex_rows[dup_it["item_id"]]["status"], "SKIPPED")
                self.assertEqual(ex_rows[dup_it["item_id"]]["reason"], "已按设置排除跨卷复制项")

    def test_requires_scope_confirm_multi_batch_and_over_100(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            store = TaskStore(data_dir / "tasks.sqlite3")

            # 跨 2 个批次触发 requires_scope_confirm
            _touch(lib / SOCIAL / "b1" / "a.mp4", b"a")
            _touch(lib / SOCIAL / "b2" / "b.mp4", b"b")
            items = _scan_items(lib, data_dir, store)
            items[0]["batch_names"] = ["undo_log_1.csv"]
            items[1]["batch_names"] = ["undo_log_2.csv"]
            draft = {
                "selected_items": [it["item_id"] for it in items],
                "target_choice": {"category": ANIMATION, "mode": "direct"},
            }
            _, sum_multi, _ = build_library_move_plans(lib, items, draft)
            self.assertTrue(sum_multi["requires_scope_confirm"])
            self.assertEqual(sum_multi["source_batches"], ["undo_log_1.csv", "undo_log_2.csv"])
            self.assertIn("2 个历史批次", sum_multi["scope_confirm_reason"])

            # 超过 100 部触发 requires_scope_confirm
            lib2 = base / "PeachVault2"
            data2 = base / "data2"
            store2 = TaskStore(data2 / "tasks.sqlite3")
            for idx in range(101):
                _touch(lib2 / SOCIAL / "bulk" / f"v_{idx:03d}.mp4", b"x")
            items2 = _scan_items(lib2, data2, store2)
            draft2 = {
                "selected_items": [it["item_id"] for it in items2],
                "target_choice": {"category": ANIMATION, "mode": "direct"},
            }
            _, sum_bulk, _ = build_library_move_plans(lib2, items2, draft2)
            self.assertEqual(sum_bulk["planned_video_count"], 101)
            self.assertTrue(sum_bulk["requires_scope_confirm"])
            self.assertIn("超过 100 部", sum_bulk["scope_confirm_reason"])

    def test_task_store_preview_pagination_and_execution_claim(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(Path(tmp) / "tasks.sqlite3")
            rows = [
                {"item_id": "1", "status": "REVIEW", "is_conflict": True, "renamed": False, "move_mode": "fast"},
                {"item_id": "2", "status": "PLANNED", "is_conflict": False, "renamed": True, "move_mode": "fast"},
                {"item_id": "3", "status": "PLANNED", "is_conflict": False, "renamed": False, "move_mode": "copy"},
                {"item_id": "4", "status": "SKIPPED", "is_conflict": False, "renamed": False, "move_mode": "fast"},
                {"item_id": "5", "status": "NOOP", "is_conflict": False, "renamed": False, "move_mode": "fast"},
                {"item_id": "6", "status": "PLANNED", "is_conflict": False, "renamed": False, "move_mode": "fast"},
            ]
            store.save_library_preview_rows("library-p1", rows, keep_latest=2)
            store.save_library_preview_rows("library-p2", rows[:2], keep_latest=2)
            store.save_library_preview_rows("library-p3", rows[:1], keep_latest=2)

            # keep_latest=2 自动淘汰最早的 p1
            miss = store.get_library_preview_items("library-p1")
            self.assertFalse(miss["found"])
            self.assertEqual(miss["total"], 0)
            self.assertEqual(miss["created_at"], 0.0)

            store.save_library_preview_rows("library-full", rows, keep_latest=10)
            self.assertEqual(store.get_library_preview_items("library-full", status_filter="all")["total"], 6)
            self.assertEqual(store.get_library_preview_items("library-full", status_filter="conflict")["total"], 1)
            self.assertEqual(store.get_library_preview_items("library-full", status_filter="review")["total"], 1)
            self.assertEqual(store.get_library_preview_items("library-full", status_filter="renamed")["total"], 1)
            self.assertEqual(store.get_library_preview_items("library-full", status_filter="copy")["total"], 1)
            self.assertEqual(store.get_library_preview_items("library-full", status_filter="skipped")["total"], 1)
            self.assertEqual(store.get_library_preview_items("library-full", status_filter="noop")["total"], 1)
            self.assertEqual(store.get_library_preview_items("library-full", status_filter="same")["total"], 1)
            self.assertEqual(store.get_library_preview_items("library-full", status_filter="planned")["total"], 3)

            page = store.get_library_preview_items("library-full", offset=1, limit=2, status_filter="planned")
            self.assertTrue(page["found"])
            self.assertEqual(page["total"], 3)
            self.assertEqual([r["item_id"] for r in page["items"]], ["3", "6"])

            # 幂等抢占执行权
            claimed1, ex1 = store.claim_library_execution("library-exec-1", "task-a")
            self.assertTrue(claimed1)
            self.assertIsNone(ex1)
            claimed2, ex2 = store.claim_library_execution("library-exec-1", "task-b")
            self.assertFalse(claimed2)
            self.assertEqual(ex2["task_id"], "task-a")
            self.assertEqual(ex2["status"], "running")

            store.update_library_execution(
                "library-exec-1",
                status="completed",
                undo_log_name="undo_log_codes_library_1.csv",
                result={"moved": 2},
            )
            got = store.get_library_execution("library-exec-1")
            self.assertEqual(got["status"], "completed")
            self.assertEqual(got["result"], {"moved": 2})
            by_log = store.get_library_executions_by_undo_log()
            self.assertIn("undo_log_codes_library_1.csv", by_log)
            self.assertEqual(by_log["undo_log_codes_library_1.csv"]["preview_id"], "library-exec-1")

    def test_ab_reverse_undo_dependency_guard_and_metadata_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            inbox = lib / INBOX
            data_dir = base / "data"
            store = TaskStore(data_dir / "tasks.sqlite3")

            # 批次 A (04 -> 01) 移动 3 部视频
            f1_src = _touch(inbox / "a1.mp4", b"video-1")
            f2_src = _touch(inbox / "a2.mp4", b"video-2")
            f3_src = _touch(inbox / "a3.mp4", b"video-3")
            f1_mid = lib / SCRAPABLE / "A1" / "a1.mp4"
            f2_mid = lib / SCRAPABLE / "A2" / "a2.mp4"
            f3_mid = lib / SCRAPABLE / "A3" / "a3.mp4"

            # 给 f1 预置原始 archive_metadata（source_tag="tg", manual_override=False）
            s1 = f1_src.stat()
            store.record_archive_metadata(
                current_path=str(f1_src),
                original_path=str(base / "tg_raw" / "a1.mp4"),
                source_tag="tg",
                channel_folder="chan_a",
                source_name="@alpha",
                extra_hint="orig-hint",
                detected_code="A1",
                category=INBOX,
                reason="download",
                manual_override=False,
                dst_dev=str(s1.st_dev),
                dst_ino=str(s1.st_ino),
                dst_size=int(s1.st_size),
                dst_mtime_ns=int(s1.st_mtime_ns),
            )

            log_a = data_dir / "undo_log_20261229_100000.csv"
            plans_a = [
                MovePlan(
                    f1_src, f1_mid, SCRAPABLE, "batch A",
                    detected_code="A1", size=f1_src.stat().st_size, mtime_ns=f1_src.stat().st_mtime_ns,
                    video_group=str(f1_src), manual_override=False, source_origin="inbox",
                    source_hint={"source_tag": "tg", "channel_folder": "chan_a", "source_name": "@alpha", "extra_hint": "orig-hint"},
                ),
                MovePlan(
                    f2_src, f2_mid, SCRAPABLE, "batch A",
                    detected_code="A2", size=f2_src.stat().st_size, mtime_ns=f2_src.stat().st_mtime_ns,
                    video_group=str(f2_src), manual_override=False, source_origin="inbox",
                ),
                MovePlan(
                    f3_src, f3_mid, SCRAPABLE, "batch A",
                    detected_code="A3", size=f3_src.stat().st_size, mtime_ns=f3_src.stat().st_mtime_ns,
                    video_group=str(f3_src), manual_override=False, source_origin="inbox",
                ),
            ]
            moved_a, failed_a, errs_a, _ = execute_plans(
                plans_a, log_a, protected_roots=[inbox], task_store=store, task_id="task-a", batch_origin="inbox"
            )
            self.assertEqual((moved_a, failed_a, errs_a), (3, 0, []))

            # 覆盖 f1 在 01 处的 archive_metadata，确认带 source_tag="tg" 且 manual_override=False
            f1_mid_st = f1_mid.stat()
            store.record_archive_metadata(
                current_path=str(f1_mid),
                original_path=str(f1_src),
                source_tag="tg",
                channel_folder="chan_a",
                source_name="@alpha",
                extra_hint="orig-hint",
                detected_code="A1",
                category=SCRAPABLE,
                reason="batch A",
                manual_override=False,
                dst_dev=str(f1_mid_st.st_dev),
                dst_ino=str(f1_mid_st.st_ino),
                dst_size=int(f1_mid_st.st_size),
                dst_mtime_ns=int(f1_mid_st.st_mtime_ns),
            )
            # 同时删掉 f2 的 archive_metadata，以验证 B 新建记录回滚后会被删除
            store.delete_archive_metadata(str(f2_mid))

            # 批次 B (library, 01 -> 02, manual_override=True) 移动 f1 和 f2
            f1_dst = lib / SOCIAL / "糖心" / "a1.mp4"
            f2_dst = lib / SOCIAL / "糖心" / "a2.mp4"
            log_b = data_dir / "undo_log_codes_library_20261229_100500.csv"
            plans_b = [
                MovePlan(
                    f1_mid, f1_dst, SOCIAL, "library move",
                    detected_code="A1", size=f1_mid.stat().st_size, mtime_ns=f1_mid.stat().st_mtime_ns,
                    video_group=str(f1_mid), manual_override=True, source_origin="library",
                    source_hint={"source_tag": "tg", "channel_folder": "chan_a", "source_name": "@alpha", "extra_hint": "orig-hint"},
                ),
                MovePlan(
                    f2_mid, f2_dst, SOCIAL, "library move",
                    detected_code="A2", size=f2_mid.stat().st_size, mtime_ns=f2_mid.stat().st_mtime_ns,
                    video_group=str(f2_mid), manual_override=True, source_origin="library",
                ),
            ]
            moved_b, failed_b, errs_b, _ = execute_plans(
                plans_b, log_b, task_store=store, task_id="task-b", batch_origin="library"
            )
            self.assertEqual((moved_b, failed_b, errs_b), (2, 0, []))

            # 核实 B 移动后 f1 保留原始 source_tag="tg" 且更新 manual_override=True；f2 新建了 manual_override=True 记录
            meta_f1_b = store.get_archive_metadata(str(f1_dst))
            self.assertIsNotNone(meta_f1_b)
            self.assertTrue(meta_f1_b["manual_override"])
            self.assertEqual(meta_f1_b["source_tag"], "tg")
            self.assertEqual(meta_f1_b["original_path"], str(f1_src))
            meta_f2_b = store.get_archive_metadata(str(f2_dst))
            self.assertIsNotNone(meta_f2_b)
            self.assertTrue(meta_f2_b["manual_override"])

            # 1) 直接回滚 A -> 必须被依赖守卫阻断，0 文件移动，A 状态保持 ready
            deps = find_undo_dependent_batches(log_a, lib, store)
            self.assertEqual(len(deps), 1)
            self.assertEqual(deps[0]["batch_name"], log_b.name)
            self.assertEqual(deps[0]["origin"], "library")
            self.assertEqual(deps[0]["count"], 2)

            res_a, fail_a, err_a = run_undo(log_a, inbox, lib, task_store=store)
            self.assertEqual(res_a, 0)
            self.assertEqual(fail_a, 2)
            self.assertTrue(err_a and log_b.name in err_a[0])
            self.assertTrue(f1_dst.is_file() and f2_dst.is_file() and f3_mid.is_file())
            self.assertFalse(f1_src.exists() or f2_src.exists() or f3_src.exists())
            status_a = derive_undo_batch_status(log_a, store)
            self.assertEqual(status_a["status"], "ready")
            self.assertFalse(status_a["completed"])

            # 2) 先回滚 B -> 仅 B 的 2 部回到 01，f1 元数据精确恢复，f2 新建元数据被删除，origin="library" 保留
            res_b, fail_b, err_b = run_undo(log_b, inbox, lib, task_store=store)
            self.assertEqual((res_b, fail_b, err_b), (2, 0, []))
            self.assertTrue(f1_mid.is_file() and f2_mid.is_file() and f3_mid.is_file())
            self.assertFalse(f1_dst.exists() or f2_dst.exists())
            self.assertEqual(store.get_undo_batch(log_b.name)["origin"], "library")

            meta_f1_restored = store.get_archive_metadata(str(f1_mid))
            self.assertIsNotNone(meta_f1_restored)
            self.assertFalse(meta_f1_restored["manual_override"])
            self.assertEqual(meta_f1_restored["source_tag"], "tg")
            self.assertEqual(meta_f1_restored["category"], SCRAPABLE)
            self.assertEqual(meta_f1_restored["original_path"], str(f1_src))
            self.assertIsNone(store.get_archive_metadata(str(f1_dst)))
            self.assertIsNone(store.get_archive_metadata(str(f2_dst)))
            self.assertIsNone(store.get_archive_metadata(str(f2_mid)))

            # 3) 再回滚 A -> 依赖已解除，全部 3 部安全回到 04
            self.assertEqual(find_undo_dependent_batches(log_a, lib, store), [])
            res_a2, fail_a2, err_a2 = run_undo(log_a, inbox, lib, task_store=store)
            self.assertEqual((res_a2, fail_a2, err_a2), (3, 0, []))
            self.assertTrue(f1_src.is_file() and f2_src.is_file() and f3_src.is_file())
            self.assertEqual(derive_undo_batch_status(log_a, store)["status"], "completed")

    def test_dependency_guard_ignores_mismatched_identity_and_reverted_edge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            inbox = lib / INBOX
            data_dir = base / "data"
            store = TaskStore(data_dir / "tasks.sqlite3")

            src = _touch(inbox / "m1.mp4", b"original-m1")
            mid = lib / SCRAPABLE / "M1" / "m1.mp4"
            log_a = data_dir / "undo_log_20261229_110000.csv"
            execute_plans(
                [MovePlan(src, mid, SCRAPABLE, "A", detected_code="M1", size=src.stat().st_size, mtime_ns=src.stat().st_mtime_ns, video_group=str(src), source_origin="inbox")],
                log_a, task_store=store, task_id="ta", batch_origin="inbox",
            )
            # 模拟同路径被另一个身份完全不同的文件占用并被后续批次 B 移走
            log_b = data_dir / "undo_log_codes_library_20261229_110500.csv"
            dst_b = lib / SOCIAL / "x" / "m1.mp4"
            store.journal_intent(
                "tb", 1,
                src=str(mid), dst=str(dst_b),
                src_dev="999", src_ino="888888", src_size=1234, src_mtime_ns=999999999,
                undo_log=str(log_b), group_key=str(mid),
            )
            store.journal_update("tb", 1, stage="published", dst_dev="999", dst_ino="888888", dst_size=1234, dst_mtime_ns=999999999)
            store.commit_journal_and_metadata("tb", 1)
            self.assertEqual(find_undo_dependent_batches(log_a, lib, store), [])

            # 模拟 B 部分回滚的场景：2 条边中仅回滚第 1 条，第 2 条未回滚仍应阻断 A
            s2 = _touch(inbox / "p1.mp4", b"p1-data")
            s3 = _touch(inbox / "p2.mp4", b"p2-data")
            m2 = lib / SCRAPABLE / "P1" / "p1.mp4"
            m3 = lib / SCRAPABLE / "P2" / "p2.mp4"
            d2 = lib / SOCIAL / "s" / "p1.mp4"
            d3 = lib / SOCIAL / "s" / "p2.mp4"
            log_pa = data_dir / "undo_log_20261229_111000.csv"
            execute_plans(
                [
                    MovePlan(s2, m2, SCRAPABLE, "PA", detected_code="P1", size=s2.stat().st_size, mtime_ns=s2.stat().st_mtime_ns, video_group=str(s2), source_origin="inbox"),
                    MovePlan(s3, m3, SCRAPABLE, "PA", detected_code="P2", size=s3.stat().st_size, mtime_ns=s3.stat().st_mtime_ns, video_group=str(s3), source_origin="inbox"),
                ],
                log_pa, task_store=store, task_id="tpa", batch_origin="inbox",
            )
            log_pb = data_dir / "undo_log_codes_library_20261229_111500.csv"
            execute_plans(
                [
                    MovePlan(m2, d2, SOCIAL, "PB", size=m2.stat().st_size, mtime_ns=m2.stat().st_mtime_ns, video_group=str(m2), manual_override=True, source_origin="library"),
                    MovePlan(m3, d3, SOCIAL, "PB", size=m3.stat().st_size, mtime_ns=m3.stat().st_mtime_ns, video_group=str(m3), manual_override=True, source_origin="library"),
                ],
                log_pb, task_store=store, task_id="tpb", batch_origin="library",
            )
            # 仅标记 B 的第 0 行已回滚，第 1 行仍活跃 -> count 应为 1
            store.upsert_undo_batch(
                log_pb.name,
                status="waiting_retry",
                completed=False,
                restored_rows=["0"],
                missing_rows=[],
                needs_review_rows=[],
                restored=1,
                failed=0,
                origin="library",
            )
            deps_partial = find_undo_dependent_batches(log_pa, lib, store)
            self.assertEqual(len(deps_partial), 1)
            self.assertEqual(deps_partial[0]["batch_name"], log_pb.name)
            self.assertEqual(deps_partial[0]["count"], 1)

    def test_remove_items_delete_decisions_prune_draft_and_interrupted_library_move(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            store = TaskStore(data_dir / "tasks.sqlite3")

            v1 = _touch(lib / SCRAPABLE / "X" / "v1.mp4", b"v1")
            v2 = _touch(lib / SOCIAL / "Y" / "v2.mp4", b"v2")
            items = _scan_items(lib, data_dir, store)
            by_name = {it["filename"]: it for it in items}
            id1, id2 = by_name["v1.mp4"]["item_id"], by_name["v2.mp4"]["item_id"]

            store.set_library_review_decision(
                id1, "keep",
                dev=by_name["v1.mp4"]["dev"], ino=by_name["v1.mp4"]["ino"],
                size=by_name["v1.mp4"]["size"], mtime_ns=by_name["v1.mp4"]["mtime_ns"],
            )
            store.set_library_review_decision(
                id2, "defer",
                dev=by_name["v2.mp4"]["dev"], ino=by_name["v2.mp4"]["ino"],
                size=by_name["v2.mp4"]["size"], mtime_ns=by_name["v2.mp4"]["mtime_ns"],
            )
            store.save_library_draft({
                "selected_items": [id1, id2],
                "excluded_items": [id1],
                "item_overrides": {id1: {"category": SOCIAL}},
                "selected_groups": [f"dir::{SCRAPABLE}/X"],
                "history": [{"selected_items": [id1, id2], "excluded_items": [], "item_overrides": {}, "selected_groups": []}],
            })

            # remove_library_items 同步更新 stats
            store.remove_library_items([id1])
            _, _, stats, rem = store.load_library_snapshot()
            self.assertEqual(stats["total_videos"], 1)
            self.assertEqual(stats["in_01"], 0)
            self.assertEqual(stats["in_02"], 1)
            self.assertEqual(stats["in_03"], 0)
            self.assertEqual([r["item_id"] for r in rem], [id2])

            # set_library_needs_rescan
            store.set_library_needs_rescan(True)
            _, _, stats_r, _ = store.load_library_snapshot()
            self.assertTrue(stats_r["needs_rescan"])
            store.set_library_needs_rescan(False)
            _, _, stats_r2, _ = store.load_library_snapshot()
            self.assertFalse(stats_r2["needs_rescan"])

            # delete_library_review_decisions
            deleted = store.delete_library_review_decisions([id1, "nonexistent"])
            self.assertEqual(deleted, 1)
            self.assertEqual(list(store.get_library_review_decisions().keys()), [id2])

            # prune_stale_library_draft 同时清理当前草稿、history 与 selected_groups
            prune_stale_library_draft(store, {id1}, rem)
            draft_after = store.get_library_draft()
            self.assertEqual(draft_after["selected_items"], [id2])
            self.assertEqual(draft_after["excluded_items"], [])
            self.assertEqual(draft_after["item_overrides"], {})
            self.assertEqual(draft_after["selected_groups"], [])
            self.assertEqual(draft_after["history"][0]["selected_items"], [id2])

            # 中断恢复：library 移动已完成 os.link+unlink 但未 commit move_journal
            v2_dst = lib / ANIMATION / "MMD" / "v2.mp4"
            v2_dst.parent.mkdir(parents=True, exist_ok=True)
            v2_st = v2.stat()
            os.link(v2, v2_dst)
            v2.unlink()
            dst_st = v2_dst.stat()
            rec_log = data_dir / "undo_log_codes_library_20261229_120000.csv"
            store.journal_intent(
                "task-int", 1,
                src=str(v2), dst=str(v2_dst),
                src_dev=str(v2_st.st_dev), src_ino=str(v2_st.st_ino),
                src_size=int(v2_st.st_size), src_mtime_ns=int(v2_st.st_mtime_ns),
                undo_log=str(rec_log),
                group_key=str(v2),
                meta={
                    "detected_code": "",
                    "category": ANIMATION,
                    "reason": "lib-interrupted",
                    "is_code_review": True,
                    "manual_override": True,
                    "source_origin": "library",
                    "create_if_missing": True,
                    "source_tag": "x",
                    "channel_folder": "",
                    "source_name": "@demo",
                    "extra_hint": "",
                    "had_prev_meta": True,
                    "prev_meta": None,
                },
            )
            store.journal_update(
                "task-int", 1,
                stage="published",
                dst_dev=str(dst_st.st_dev), dst_ino=str(dst_st.st_ino),
                dst_size=int(dst_st.st_size), dst_mtime_ns=int(dst_st.st_mtime_ns),
                move_mode="fast",
            )
            rec = reconcile_interrupted_moves(store)
            self.assertEqual(rec["committed"], 1)
            self.assertTrue(rec_log.is_file())
            meta_rec = store.get_archive_metadata(str(v2_dst))
            self.assertIsNotNone(meta_rec)
            self.assertTrue(meta_rec["manual_override"])
            self.assertEqual(meta_rec["source_tag"], "x")
            self.assertTrue(v1.is_file())

    def test_cross_subdir_held_counts_and_preview_row_categories(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            store = TaskStore(data_dir / "tasks.sqlite3")

            # 16 部社媒 + 2 部动漫分布在合集子目录 A；1 部 keep 在独立子目录 B；1 部 defer 在独立子目录 C
            for idx in range(18):
                _touch(lib / SCRAPABLE / "糖心" / "合集A" / f"v_{idx:02d}.mp4", f"va-{idx}".encode())
            _touch(lib / SCRAPABLE / "糖心" / "子目录B" / "keep_me.mp4", b"vb")
            _touch(lib / SCRAPABLE / "糖心" / "子目录C" / "defer_me.mp4", b"vc")

            items = _scan_items(lib, data_dir, store)
            by_name = {it["filename"]: it for it in items}
            for fname, dec in (("keep_me.mp4", "keep"), ("defer_me.mp4", "defer")):
                it = by_name[fname]
                store.set_library_review_decision(
                    it["item_id"],
                    dec,
                    dev=it["dev"],
                    ino=it["ino"],
                    size=it["size"],
                    mtime_ns=it["mtime_ns"],
                )
            items = _scan_items(lib, data_dir, store)
            by_name = {it["filename"]: it for it in items}

            selected_18 = [by_name[f"v_{idx:02d}.mp4"]["item_id"] for idx in range(18)]
            overrides = {
                by_name["v_16.mp4"]["item_id"]: {"category": ANIMATION, "mode": "keep_collection", "subcategory": "MMD"},
                by_name["v_17.mp4"]["item_id"]: {"category": ANIMATION, "mode": "keep_collection", "subcategory": "MMD"},
            }
            draft = {
                "selected_items": selected_18,
                "excluded_items": [],
                "item_overrides": overrides,
                "target_choice": {"category": SOCIAL, "mode": "keep_collection", "source": "糖心"},
            }
            _, summary, _ = build_library_move_plans(lib, items, draft, view="dir")
            self.assertEqual(summary["planned_video_count"], 18)
            self.assertEqual(summary["kept_count"], 1)
            self.assertEqual(summary["deferred_count"], 1)
            self.assertEqual(summary["review_video_count"], 0)
            self.assertEqual(summary["category_counts"], {SOCIAL: 16, ANIMATION: 2})
            for row in summary["_all_preview_rows"]:
                self.assertIn(row["category"], (SOCIAL, ANIMATION))

            # 混合场景含无番号进 01 REVIEW 行时，category 与 review_video_count 均正确
            nocode_override = {
                by_name["v_00.mp4"]["item_id"]: {"category": SCRAPABLE, "mode": "direct"},
            }
            _, summary_rev, _ = build_library_move_plans(
                lib,
                items,
                {
                    "selected_items": selected_18[:3],
                    "excluded_items": [],
                    "item_overrides": nocode_override,
                    "target_choice": {"category": SOCIAL, "mode": "keep_collection", "source": "糖心"},
                },
                view="dir",
                allow_conflicts=False,
            )
            self.assertEqual(summary_rev["review_video_count"], 1)
            rev_row = next(r for r in summary_rev["_all_preview_rows"] if r["status"] == "REVIEW")
            self.assertEqual(rev_row["category"], SCRAPABLE)

    def test_rescan_library_dirs_preserves_total_and_skips_unchanged_nfo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            store = TaskStore(data_dir / "tasks.sqlite3")

            for idx in range(3):
                _touch(lib / SCRAPABLE / "待移" / f"m_{idx}.mp4", f"m-{idx}".encode())
            _touch(lib / SCRAPABLE / "未动" / "stay_0.mp4", b"s0")
            _touch(lib / SCRAPABLE / "未动" / "stay_0.nfo", b"<movie><title>Stay0</title></movie>")
            _touch(lib / SOCIAL / "原有" / "stay_1.mp4", b"s1")

            scan_library(lib, data_dir, store, force_full=True)
            _, _, stats0, items0 = store.load_library_snapshot()
            self.assertEqual(stats0["total_videos"], 5)

            # 实际移动 3 部视频至 02_素人_社媒/糖心/待移
            plans = []
            for idx in range(3):
                src = lib / SCRAPABLE / "待移" / f"m_{idx}.mp4"
                dst = lib / SOCIAL / "糖心" / "待移" / f"m_{idx}.mp4"
                st = src.stat()
                plans.append(MovePlan(
                    src=src,
                    dst=dst,
                    category=SOCIAL,
                    reason="test move",
                    status="PLANNED",
                    size=int(st.st_size),
                    mtime_ns=int(st.st_mtime_ns),
                    video_group=str(src),
                    manual_override=True,
                    source_origin="library",
                ))
            undo_log = data_dir / "undo_log_codes_20261229_150000.csv"
            moved, failed, errs, _ = execute_plans(
                plans,
                undo_log,
                cleanup_empty_subdirs=False,
                protected_roots=[lib / SCRAPABLE],
                task_store=store,
                batch_origin="library",
            )
            self.assertEqual((moved, failed, errs), (3, 0, []))

            with mock.patch("module.peach.library.read_nfo_clues", wraps=lambda p: ({}, False)) as mock_nfo:
                res = rescan_library_dirs(
                    lib,
                    data_dir,
                    store,
                    {lib / SCRAPABLE / "待移", lib / SOCIAL / "糖心" / "待移"},
                )
            self.assertEqual(mock_nfo.call_count, 0)
            self.assertEqual(res["stats"]["total_videos"], 5)
            self.assertEqual(res["stats"]["in_01"], 1)
            self.assertEqual(res["stats"]["in_02"], 4)
            self.assertFalse(res["stats"].get("needs_rescan"))
            # 确认历史批次汇总已更新
            batches = store.load_library_batch_summaries()
            self.assertTrue(any(b["batch_name"] == undo_log.name for b in batches))
            # 确认移动后的 3 部已在快照中登记新路径
            _, _, _, items1 = store.load_library_snapshot()
            rels = {it["rel_path"] for it in items1}
            self.assertEqual(len(rels), 5)
            self.assertIn(f"{SOCIAL}/糖心/待移/m_0.mp4", rels)
            self.assertIn(f"{SCRAPABLE}/未动/stay_0.mp4", rels)
            self.assertEqual(len(items0), 5)

    def test_unrelated_dirs_held_counts_do_not_leak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            store = TaskStore(data_dir / "tasks.sqlite3")

            _touch(lib / SCRAPABLE / "dirA" / "pick.mp4", b"va")
            _touch(lib / SCRAPABLE / "dirB" / "kept.mp4", b"vb")
            _touch(lib / SCRAPABLE / "dirC" / "deferred.mp4", b"vc")

            items = _scan_items(lib, data_dir, store)
            by_name = {it["filename"]: it for it in items}
            for fname, dec in (("kept.mp4", "keep"), ("deferred.mp4", "defer")):
                it = by_name[fname]
                store.set_library_review_decision(
                    it["item_id"],
                    dec,
                    dev=it["dev"],
                    ino=it["ino"],
                    size=it["size"],
                    mtime_ns=it["mtime_ns"],
                )
            items = _scan_items(lib, data_dir, store)
            by_name = {it["filename"]: it for it in items}

            # 含一段已清空且与 dirA 无交集的旧历史快照，不应泄露 keep/defer 统计
            draft = {
                "selected_items": [by_name["pick.mp4"]["item_id"]],
                "excluded_items": [],
                "item_overrides": {},
                "target_choice": {"category": SOCIAL, "mode": "keep_collection", "source": "糖心"},
                "history": [
                    {"selected_items": [by_name["kept.mp4"]["item_id"], by_name["deferred.mp4"]["item_id"]]},
                ],
            }
            _, summary, _ = build_library_move_plans(lib, items, draft, view="dir")
            self.assertEqual(summary["planned_video_count"], 1)
            self.assertEqual(summary["kept_count"], 0)
            self.assertEqual(summary["deferred_count"], 0)


if __name__ == "__main__":
    unittest.main()
