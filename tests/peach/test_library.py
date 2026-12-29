#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Peach 库内媒体整理与误归档复查核心（P0-A）单元测试。"""

from __future__ import annotations

import csv
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from module.peach.classifier import ANIMATION, INBOX, SCRAPABLE, SOCIAL
from module.peach.library import (
    LIBRARY_CATEGORIES,
    LIBRARY_RULES_VERSION,
    build_library_groups_payload,
    extract_library_thumbnail,
    filter_library_items,
    group_key_for_library_item,
    reconcile_history_batches,
    resolve_library_group_item_ids,
    resolve_library_item_file,
    scan_library,
)
from module.peach.task_store import TaskStore
from module.peach.transfer import UNDO_CSV_FIELDS


def _touch(path: Path, data: bytes = b"video-bytes") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _stat_id(path: Path) -> tuple[str, str, int, int]:
    st = path.stat(follow_symlinks=False)
    return (str(st.st_dev), str(st.st_ino), int(st.st_size), int(st.st_mtime_ns))


def _write_undo_csv(
    csv_path: Path,
    rows: list[dict[str, object]],
    *,
    include_identity: bool = True,
) -> Path:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    fields = UNDO_CSV_FIELDS if include_identity else ("current_path", "original_path")
    with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in fields})
    return csv_path


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    snap: dict[str, bytes] = {}
    if not root.exists():
        return snap
    for p in sorted(root.rglob("*")):
        if p.is_file() and not p.is_symlink():
            snap[str(p.relative_to(root)).replace("\\", "/")] = p.read_bytes()
    return snap


def _record_committed_move(
    store: TaskStore,
    task_id: str,
    seq: int,
    *,
    undo_log_path: Path,
    src: Path,
    dst: Path,
    src_id: tuple[str, str, int, int],
    dst_id: tuple[str, str, int, int],
) -> None:
    store.journal_intent(
        task_id,
        seq,
        src=str(src),
        dst=str(dst),
        src_dev=src_id[0],
        src_ino=src_id[1],
        src_size=src_id[2],
        src_mtime_ns=src_id[3],
        undo_log=str(undo_log_path),
        group_key=str(src),
    )
    store.journal_update(
        task_id,
        seq,
        stage="published",
        dst_dev=dst_id[0],
        dst_ino=dst_id[1],
        dst_size=dst_id[2],
        dst_mtime_ns=dst_id[3],
        move_mode="fast",
    )
    store.commit_journal_and_metadata(task_id, seq)


class PeachLibraryStoreAndCoreTests(unittest.TestCase):
    def test_scan_isolation_readonly_and_zero_video_hash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            store = TaskStore(data_dir / "tasks.sqlite3")

            v1 = _touch(lib / SCRAPABLE / "SSIS-123" / "SSIS-123.mp4", b"a" * 64)
            _touch(
                lib / SCRAPABLE / "SSIS-123" / "SSIS-123.nfo",
                "<movie><title>T1</title><num>SSIS-123</num><actor><name>ActA</name></actor><tag>剧情</tag></movie>".encode("utf-8"),
            )
            _touch(lib / SOCIAL / "x" / "@alice" / "clip1.mp4", b"b" * 32)
            _touch(lib / ANIMATION / "MMD" / "mmd1.mp4", b"c" * 32)
            # 必须被严格忽略的目录与文件
            _touch(lib / INBOX / "pending" / "should_ignore.mp4", b"inbox")
            _touch(lib / "99_图片_图集" / "ignored_cat.mp4", b"imgcat")
            _touch(lib / SCRAPABLE / ".hidden" / "hid.mp4", b"hid")
            _touch(lib / SCRAPABLE / ".peach-tidy-trash" / "trashed.mp4", b"trash")
            _touch(lib / SCRAPABLE / "@eaDir" / "meta.mp4", b"ea")
            _touch(lib / SOCIAL / ".dotfile.mp4", b"dot")

            # 创建符号链接（若平台权限允许）
            sym_target = _touch(base / "outside.mp4", b"outside")
            sym_path = lib / SCRAPABLE / "sym_link.mp4"
            sym_created = False
            try:
                os.symlink(sym_target, sym_path)
                sym_created = True
            except OSError:
                pass

            before_tree = _snapshot_tree(lib)

            # 拦截任何试图打开视频文件的行为，验证零视频读取/零哈希
            real_open = Path.open

            def _guard_open(self_path: Path, *args: object, **kwargs: object):
                if self_path.suffix.lower() == ".mp4":
                    raise AssertionError(f"扫描过程不得打开视频文件内容: {self_path}")
                return real_open(self_path, *args, **kwargs)

            with mock.patch.object(Path, "open", _guard_open):
                res = scan_library(lib, data_dir, store)

            after_tree = _snapshot_tree(lib)
            self.assertFalse(res["cancelled"])
            self.assertEqual(before_tree, after_tree)
            self.assertEqual(res["stats"]["video_hash_bytes"], 0)
            self.assertEqual(res["stats"]["total_videos"], 3)
            self.assertEqual(res["stats"]["in_01"], 1)
            self.assertEqual(res["stats"]["in_02"], 1)
            self.assertEqual(res["stats"]["in_03"], 1)
            self.assertEqual(res["stats"]["nfo_parsed"], 1)
            self.assertEqual(res["stats"]["rules_version"], LIBRARY_RULES_VERSION)

            version, _, stats, items = store.load_library_snapshot()
            self.assertEqual(version, res["version"])
            self.assertEqual(stats["total_videos"], 3)
            rels = {it["rel_path"] for it in items}
            self.assertEqual(
                rels,
                {
                    f"{SCRAPABLE}/SSIS-123/SSIS-123.mp4",
                    f"{SOCIAL}/x/@alice/clip1.mp4",
                    f"{ANIMATION}/MMD/mmd1.mp4",
                },
            )
            if sym_created:
                self.assertNotIn(f"{SCRAPABLE}/sym_link.mp4", rels)

            # 验证 get_library_item & 默认草稿目标类别为空且未确认
            it1 = store.get_library_item(items[0]["item_id"])
            self.assertIsNotNone(it1)
            self.assertEqual(it1["rel_path"], items[0]["rel_path"])
            draft = store.get_library_draft()
            self.assertEqual(draft["target_choice"]["category"], "")
            self.assertFalse(draft["target_choice"]["confirmed"])
            # 确认 inbox 草稿未被改动
            inbox_draft = store.get_inbox_draft()
            self.assertEqual(inbox_draft["target_choice"]["category"], SOCIAL)

            # 确认 v1 路径仍在
            self.assertTrue(v1.is_file())

    def test_incremental_nfo_cache_reuse_and_cancel_preserves_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            store = TaskStore(data_dir / "tasks.sqlite3")

            _touch(lib / SCRAPABLE / "A" / "SSIS-001.mp4", b"v1")
            nfo1 = _touch(
                lib / SCRAPABLE / "A" / "SSIS-001.nfo",
                "<movie><title>First</title><actor><name>Act1</name></actor></movie>".encode("utf-8"),
            )
            _touch(lib / SOCIAL / "B" / "clip2.mp4", b"v2")

            res1 = scan_library(lib, data_dir, store)
            self.assertEqual(res1["stats"]["nfo_parsed"], 1)
            self.assertEqual(res1["stats"]["reused_items"], 0)

            # 第二次无变化扫描：NFO 不重解析，全部复用
            with mock.patch("module.peach.library.read_nfo_clues", side_effect=AssertionError("不应重新解析 NFO")):
                res2 = scan_library(lib, data_dir, store)
            self.assertEqual(res2["stats"]["reused_items"], 2)
            self.assertEqual(res2["stats"]["changed_items"], 0)
            self.assertEqual(res2["stats"]["nfo_parsed"], 0)
            self.assertEqual(res2["stats"]["nfo_cache_hits"], 1)

            # 中途取消：必须保留先前完整快照
            calls = {"n": 0}

            def _cancel_mid() -> bool:
                calls["n"] += 1
                return calls["n"] >= 3

            _touch(lib / ANIMATION / "C" / "new_during_cancel.mp4", b"v3")
            cancel_res = scan_library(lib, data_dir, store, cancel_check=_cancel_mid)
            self.assertTrue(cancel_res["cancelled"])
            self.assertEqual(cancel_res["version"], res2["version"])
            cur_ver, _, _, cur_items = store.load_library_snapshot()
            self.assertEqual(cur_ver, res2["version"])
            self.assertEqual(len(cur_items), 2)

            # 仅修改 NFO 属性后，只重算该条目并重解析该 NFO
            time.sleep(0.01)
            nfo1.write_text(
                "<movie><title>Updated</title><actor><name>Act2</name></actor></movie>",
                encoding="utf-8",
            )
            res3 = scan_library(lib, data_dir, store)
            self.assertEqual(res3["stats"]["nfo_parsed"], 1)
            self.assertEqual(res3["stats"]["reused_items"], 1)
            _, _, _, items3 = store.load_library_snapshot()
            hit = next(it for it in items3 if it["filename"] == "SSIS-001.mp4")
            self.assertEqual(hit["actors"], ["Act2"])

            # force_full=True 强制全量重算
            res4 = scan_library(lib, data_dir, store, force_full=True)
            self.assertEqual(res4["stats"]["reused_items"], 0)
            self.assertEqual(res4["stats"]["changed_items"], 3)

    def test_codes_platform_candidate_and_no_false_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            store = TaskStore(data_dir / "tasks.sqlite3")

            tx = _touch(lib / SCRAPABLE / "糖心合集" / "糖心vlog 01.mp4", b"tx")
            img = _touch(lib / SCRAPABLE / "misc" / "IMG_0012.mp4", b"img")
            digits = _touch(lib / SCRAPABLE / "misc" / "20250101.mp4", b"dt")
            serial = _touch(lib / SCRAPABLE / "misc" / "REC-123.mp4", b"rec")
            reliable = _touch(lib / SCRAPABLE / "SSIS-101" / "SSIS-101.mp4", b"rel")
            manual_mida = _touch(lib / SCRAPABLE / "MIDA-849" / "MIDA-849.mp4", b"mida")
            # 糖心文件模拟人工误入 01（来自 04 批次）
            tx_id = _stat_id(tx)
            img_id = _stat_id(img)
            digits_id = _stat_id(digits)
            serial_id = _stat_id(serial)
            mida_id = _stat_id(manual_mida)
            rel_id = _stat_id(reliable)

            for p, pid, code, manual in (
                (tx, tx_id, "", True),
                (img, img_id, "IMG_0012", True),
                (digits, digits_id, "20250101", True),
                (serial, serial_id, "REC-123", True),
                (manual_mida, mida_id, "MIDA-849", True),
                (reliable, rel_id, "SSIS-101", True),
            ):
                store.record_archive_metadata(
                    current_path=str(p),
                    original_path=str(lib / INBOX / p.name),
                    source_tag="tg",
                    manual_override=manual,
                    detected_code=code,
                    category=SCRAPABLE,
                    reason="人工确认移入 01",
                    dst_dev=pid[0],
                    dst_ino=pid[1],
                    dst_size=pid[2],
                    dst_mtime_ns=pid[3],
                )

            _write_undo_csv(
                data_dir / "undo_log_codes_20261201_100000.csv",
                [
                    {
                        "current_path": str(p),
                        "original_path": str(lib / INBOX / p.name),
                        "dst_dev": pid[0],
                        "dst_ino": pid[1],
                        "dst_size": pid[2],
                        "dst_mtime_ns": pid[3],
                    }
                    for p, pid in (
                        (tx, tx_id),
                        (img, img_id),
                        (digits, digits_id),
                        (serial, serial_id),
                        (manual_mida, mida_id),
                        (reliable, rel_id),
                    )
                ],
            )
            store.upsert_undo_batch(
                "undo_log_codes_20261201_100000.csv",
                status="ready",
                completed=False,
                restored_rows=[],
                missing_rows=[],
                needs_review_rows=[],
                restored=0,
                failed=0,
                origin="inbox",
            )

            scan_library(lib, data_dir, store)
            ver, updated_at, stats, items = store.load_library_snapshot()
            by_name = {it["filename"]: it for it in items}

            # “糖心”仅作为 platform_candidate 线索，绝不自动标冲突或改大类
            self.assertEqual(by_name["糖心vlog 01.mp4"]["category"], SCRAPABLE)
            self.assertEqual(by_name["糖心vlog 01.mp4"]["clues"]["platform_candidate"], "糖心")
            self.assertFalse(by_name["糖心vlog 01.mp4"]["is_conflict"])
            self.assertEqual(by_name["糖心vlog 01.mp4"]["code_status"], "none")
            self.assertTrue(by_name["糖心vlog 01.mp4"]["is_suspicious_01"])

            # IMG_、日期、流水号不得被视为可靠番号或有效人工番号
            for bad_name in ("IMG_0012.mp4", "20250101.mp4", "REC-123.mp4"):
                self.assertEqual(by_name[bad_name]["code_status"], "none")
                self.assertEqual(by_name[bad_name]["detected_code"], "")
                self.assertTrue(by_name[bad_name]["is_suspicious_01"])

            # 已知系列 SSIS-101 -> reliable（不命中 review_01）
            self.assertEqual(by_name["SSIS-101.mp4"]["code_status"], "reliable")
            self.assertEqual(by_name["SSIS-101.mp4"]["detected_code"], "SSIS-101")
            self.assertFalse(by_name["SSIS-101.mp4"]["is_suspicious_01"])

            # 人工确认但不在自动系列内的 MIDA-849 -> manual（默认排除在 review_01 误归档复查之外，仍可按 code_status="manual" 检索）
            self.assertEqual(by_name["MIDA-849.mp4"]["code_status"], "manual")
            self.assertEqual(by_name["MIDA-849.mp4"]["detected_code"], "MIDA-849")
            self.assertFalse(by_name["MIDA-849.mp4"]["is_suspicious_01"])

            # 验证 review_01 预设过滤、code_status="manual" 检索与 payload 计数
            susp = filter_library_items(items, preset="review_01")
            self.assertEqual(len(susp), 4)
            manual_hits = filter_library_items(items, code_status="manual")
            self.assertEqual([it["filename"] for it in manual_hits], ["MIDA-849.mp4"])
            batches = store.load_library_batch_summaries()
            payload = build_library_groups_payload(
                items,
                store.get_library_draft(),
                batches,
                version=ver,
                updated_at=updated_at,
                stats=stats,
                view="batch",
                preset="review_01",
            )
            self.assertEqual(payload["counts"]["suspicious_01"], 4)
            self.assertEqual(payload["counts"]["manual_other_01"], 2)
            self.assertTrue(payload["read_only"])
            self.assertFalse(payload["execution_enabled"])
            self.assertNotIn("history", payload["draft"])
            self.assertFalse(payload["draft"]["can_undo"])

    def test_reconcile_all_row_statuses_origins_and_large_batch_no_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            store = TaskStore(data_dir / "tasks.sqlite3")

            # 1) 批次 A（inbox）：覆盖 verified / reverted / moved_later / replaced / missing / incomplete
            f_verified = _touch(lib / SCRAPABLE / "A" / "ver.mp4", b"verified-content")
            f_reverted = lib / SCRAPABLE / "A" / "rev.mp4"
            f_moved_orig = lib / SCRAPABLE / "A" / "mov.mp4"
            f_moved_now = _touch(lib / SOCIAL / "糖心" / "mov.mp4", b"moved-content-12345")
            f_replaced = _touch(lib / SCRAPABLE / "A" / "rep.mp4", b"new-replaced-bytes-999")
            f_missing = lib / SCRAPABLE / "A" / "miss.mp4"
            f_incomplete = lib / SCRAPABLE / "A" / "inc.mp4"

            id_ver = _stat_id(f_verified)
            id_mov = _stat_id(f_moved_now)
            id_rep_wrong = (id_ver[0], id_ver[1], 111, 111111111)

            csv_a = _write_undo_csv(
                data_dir / "undo_log_codes_20261201_090000.csv",
                [
                    {"current_path": str(f_verified), "original_path": str(lib / INBOX / "ver.mp4"), "dst_dev": id_ver[0], "dst_ino": id_ver[1], "dst_size": id_ver[2], "dst_mtime_ns": id_ver[3]},
                    {"current_path": str(f_reverted), "original_path": str(lib / INBOX / "rev.mp4"), "dst_dev": "1", "dst_ino": "2", "dst_size": 10, "dst_mtime_ns": 1000},
                    {"current_path": str(f_moved_orig), "original_path": str(lib / INBOX / "mov.mp4"), "dst_dev": id_mov[0], "dst_ino": id_mov[1], "dst_size": id_mov[2], "dst_mtime_ns": id_mov[3]},
                    {"current_path": str(f_replaced), "original_path": str(lib / INBOX / "rep.mp4"), "dst_dev": id_rep_wrong[0], "dst_ino": id_rep_wrong[1], "dst_size": id_rep_wrong[2], "dst_mtime_ns": id_rep_wrong[3]},
                    {"current_path": str(f_missing), "original_path": str(lib / INBOX / "miss.mp4"), "dst_dev": "1", "dst_ino": "5", "dst_size": 10, "dst_mtime_ns": 5000},
                    {"current_path": str(f_incomplete), "original_path": str(lib / INBOX / "inc.mp4"), "dst_dev": "1", "dst_ino": "6", "dst_size": 10, "dst_mtime_ns": 6000},
                ],
            )
            store.upsert_undo_batch(
                csv_a.name,
                status="partial_reverted",
                completed=False,
                restored_rows=["1"],
                missing_rows=[],
                needs_review_rows=[],
                restored=1,
                failed=0,
                origin="inbox",
            )
            # 未完成 move_journal 记录（对应 row 5）
            store.journal_intent(
                "task-inc",
                1,
                src=str(lib / INBOX / "inc.mp4"),
                dst=str(f_incomplete),
                src_dev="1",
                src_ino="6",
                src_size=10,
                src_mtime_ns=6000,
                undo_log=str(csv_a),
            )

            # 批次 B（library）：将 mov.mp4 从 01 移入 02，形成已提交 move_journal 链路
            csv_b = _write_undo_csv(
                data_dir / "undo_log_codes_20261202_090000.csv",
                [
                    {"current_path": str(f_moved_now), "original_path": str(f_moved_orig), "dst_dev": id_mov[0], "dst_ino": id_mov[1], "dst_size": id_mov[2], "dst_mtime_ns": id_mov[3]},
                ],
            )
            store.upsert_undo_batch(
                csv_b.name,
                status="ready",
                completed=False,
                restored_rows=[],
                missing_rows=[],
                needs_review_rows=[],
                restored=0,
                failed=0,
                origin="library",
            )
            _record_committed_move(
                store,
                "task-lib-b",
                1,
                undo_log_path=csv_b,
                src=f_moved_orig,
                dst=f_moved_now,
                src_id=id_mov,
                dst_id=id_mov,
            )

            # 2) 批次 C（inbox_legacy）：origin 为空，但 original_path 位于 04_待整理_Inbox
            f_legacy = _touch(lib / SCRAPABLE / "L" / "legacy.mp4", b"legacy-file")
            id_leg = _stat_id(f_legacy)
            csv_c = _write_undo_csv(
                data_dir / "undo_log_codes_20261101_090000.csv",
                [
                    {"current_path": str(f_legacy), "original_path": str(lib / INBOX / "legacy.mp4"), "dst_dev": id_leg[0], "dst_ino": id_leg[1], "dst_size": id_leg[2], "dst_mtime_ns": id_leg[3]},
                ],
            )

            # 3) 批次 D（unknown）：origin 为空且 original_path 不在 04，绝不能误判为误归档
            f_unk = _touch(lib / SCRAPABLE / "U" / "unk.mp4", b"unk-file")
            id_unk = _stat_id(f_unk)
            csv_d = _write_undo_csv(
                data_dir / "undo_log_codes_20261102_090000.csv",
                [
                    {"current_path": str(f_unk), "original_path": str(base / "downloads" / "unk.mp4"), "dst_dev": id_unk[0], "dst_ino": id_unk[1], "dst_size": id_unk[2], "dst_mtime_ns": id_unk[3]},
                ],
            )

            # 4) 批次 E（code_review）：显式非 inbox origin
            csv_e = _write_undo_csv(
                data_dir / "undo_log_codes_20261103_090000.csv",
                [
                    {"current_path": str(f_unk), "original_path": str(base / "downloads" / "unk2.mp4"), "dst_dev": id_unk[0], "dst_ino": id_unk[1], "dst_size": id_unk[2], "dst_mtime_ns": id_unk[3]},
                ],
            )
            store.upsert_undo_batch(
                csv_e.name,
                status="ready",
                completed=False,
                restored_rows=[],
                missing_rows=[],
                needs_review_rows=[],
                restored=0,
                failed=0,
                origin="code_review",
            )

            # 5) 批次 F（605 部大批次，验证绝不截断在 300）
            big_rows: list[dict[str, object]] = []
            for idx in range(605):
                fp = _touch(lib / SCRAPABLE / "big" / f"vid_{idx:04d}.mp4", f"v{idx}".encode("ascii"))
                fid = _stat_id(fp)
                big_rows.append({
                    "current_path": str(fp),
                    "original_path": str(lib / INBOX / "big" / f"vid_{idx:04d}.mp4"),
                    "dst_dev": fid[0],
                    "dst_ino": fid[1],
                    "dst_size": fid[2],
                    "dst_mtime_ns": fid[3],
                })
            csv_f = _write_undo_csv(data_dir / "undo_log_codes_20261203_090000.csv", big_rows)
            store.claim_inbox_execution("prev-f", "task-f")
            store.update_inbox_execution("prev-f", status="completed", undo_log_name=csv_f.name)

            # 6) 无身份列旧 CSV（即使路径存在，也不能虚假判为 verified）
            csv_noid = _write_undo_csv(
                data_dir / "undo_log_legacy_noid.csv",
                [{"current_path": str(f_verified), "original_path": str(base / "old" / "ver.mp4")}],
                include_identity=False,
            )

            scan_library(lib, data_dir, store)
            summaries = {b["batch_name"]: b for b in store.load_library_batch_summaries()}

            # 核对批次 A
            ba = summaries[csv_a.name]
            self.assertEqual(ba["origin"], "inbox")
            self.assertEqual(ba["total_videos"], 6)
            self.assertEqual(ba["verified_count"], 1)
            self.assertEqual(ba["reverted_count"], 1)
            self.assertEqual(ba["moved_later_count"], 1)
            self.assertEqual(ba["replaced_count"], 1)
            self.assertEqual(ba["missing_count"], 1)
            self.assertEqual(ba["incomplete_count"], 1)
            self.assertTrue(ba["has_later_changes"])
            self.assertEqual(ba["later_batches"], [csv_b.name])
            self.assertEqual(ba["in_01_count"], 1)  # mov.mp4 已迁至 02，不再计入 01
            self.assertEqual(ba["status"], "needs_review")

            # 核对批次来源识别
            self.assertEqual(summaries[csv_b.name]["origin"], "library")
            self.assertEqual(summaries[csv_c.name]["origin"], "inbox_legacy")
            self.assertEqual(summaries[csv_d.name]["origin"], "unknown")
            self.assertEqual(summaries[csv_d.name]["origin_label"], "历史待核实")
            self.assertEqual(summaries[csv_e.name]["origin"], "code_review")

            # 核对 unknown 批次不会将文件标为 from_inbox
            _, _, _, all_items = store.load_library_snapshot()
            unk_item = next(it for it in all_items if it["filename"] == "unk.mp4")
            self.assertFalse(unk_item["from_inbox"])

            # 核对 605 部大批次无截断且通过 inbox_executions 识别为 inbox
            bf = summaries[csv_f.name]
            self.assertEqual(bf["origin"], "inbox")
            self.assertEqual(bf["total_videos"], 605)
            self.assertEqual(bf["verified_count"], 605)
            self.assertEqual(bf["in_01_count"], 605)

            # 核对无身份旧 CSV 不被误判为 verified
            bn = summaries[csv_noid.name]
            self.assertFalse(bn["csv_has_identity"])
            self.assertEqual(bn["verified_count"], 0)
            self.assertEqual(bn["replaced_count"], 1)

            # 核对 unverified_01（仅统计 inbox / inbox_legacy 批次：A 的 replaced + missing + incomplete = 3）
            ver, updated_at, stats, all_items = store.load_library_snapshot()
            payload = build_library_groups_payload(
                all_items,
                store.get_library_draft(),
                list(summaries.values()),
                version=ver,
                updated_at=updated_at,
                stats=stats,
                view="batch",
            )
            self.assertEqual(payload["counts"]["unverified_01"], 3)

    def test_stale_decision_cleared_and_draft_pruned_on_identity_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            store = TaskStore(data_dir / "tasks.sqlite3")

            f1 = _touch(lib / SCRAPABLE / "grp" / "one.mp4", b"original-1")
            f2 = _touch(lib / SCRAPABLE / "grp" / "two.mp4", b"original-2")

            scan_library(lib, data_dir, store)
            _, _, _, items1 = store.load_library_snapshot()
            it1 = next(it for it in items1 if it["filename"] == "one.mp4")
            it2 = next(it for it in items1 if it["filename"] == "two.mp4")

            # 非法决定值抛 ValueError
            with self.assertRaises(ValueError):
                store.set_library_review_decision(it1["item_id"], "invalid")

            # 记录 keep 与 defer
            rec1 = store.set_library_review_decision(
                it1["item_id"],
                "keep",
                dev=it1["dev"],
                ino=it1["ino"],
                size=it1["size"],
                mtime_ns=it1["mtime_ns"],
                note="已人工确认",
            )
            self.assertEqual(rec1["decision"], "keep")
            store.set_library_review_decision(
                it2["item_id"],
                "defer",
                dev=it2["dev"],
                ino=it2["ino"],
                size=it2["size"],
                mtime_ns=it2["mtime_ns"],
            )
            # 保存含两部影片的草稿
            gkey = group_key_for_library_item(it1, "dir")[0]
            saved = store.save_library_draft({
                "version": 1,
                "selected_items": [it1["item_id"], it2["item_id"]],
                "selected_groups": [gkey],
                "excluded_items": [],
                "item_overrides": {it1["item_id"]: {"category": SOCIAL}},
                "target_choice": {"category": SOCIAL, "confirmed": True},
                "history": [{"selected_items": [it1["item_id"], it2["item_id"]]}],
            })
            self.assertEqual(saved["revision"], 1)

            # 同路径替换 f1 内容（大小变化 -> 身份变更）
            time.sleep(0.01)
            f1.write_bytes(b"replaced-longer-content-9999")
            res2 = scan_library(lib, data_dir, store)
            self.assertEqual(res2["stats"]["stale_decisions_cleared"], 1)
            self.assertGreater(res2["stats"]["invalidated_draft_items"], 0)

            decs = store.get_library_review_decisions()
            self.assertNotIn(it1["item_id"], decs)
            self.assertIn(it2["item_id"], decs)

            draft_after = store.get_library_draft()
            self.assertNotIn(it1["item_id"], draft_after["selected_items"])
            self.assertNotIn(it1["item_id"], draft_after["item_overrides"])
            self.assertNotIn(gkey, draft_after["selected_groups"])
            self.assertEqual(draft_after["revision"], 2)

            # 重新打开 f2
            self.assertIsNone(store.set_library_review_decision(it2["item_id"], ""))
            self.assertEqual(store.get_library_review_decisions(), {})
            self.assertTrue(f2.is_file())

    def test_resolve_library_item_file_security_and_thumbnail_delegation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            cache_dir = base / "library_thumbs"
            v = _touch(lib / SOCIAL / "x" / "@demo" / "clip.mp4", b"clip-content")
            vid = _stat_id(v)
            valid_item = {
                "rel_path": f"{SOCIAL}/x/@demo/clip.mp4",
                "dev": vid[0],
                "ino": vid[1],
                "size": vid[2],
                "mtime_ns": vid[3],
            }
            resolved = resolve_library_item_file(lib, valid_item)
            self.assertEqual(resolved, v.resolve())

            # 拒绝 04 待整理、越界、隐藏文件、身份不一致
            _touch(lib / INBOX / "secret.mp4", b"secret")
            for bad_item in (
                {"rel_path": f"{INBOX}/secret.mp4", "dev": vid[0], "ino": vid[1], "size": vid[2], "mtime_ns": vid[3]},
                {"rel_path": f"{SCRAPABLE}/../{SOCIAL}/x/@demo/clip.mp4", "dev": vid[0], "ino": vid[1], "size": vid[2], "mtime_ns": vid[3]},
                {"rel_path": f"{SOCIAL}/.hidden/clip.mp4", "dev": vid[0], "ino": vid[1], "size": vid[2], "mtime_ns": vid[3]},
                {"rel_path": f"{SOCIAL}/x/@demo/clip.mp4", "dev": vid[0], "ino": vid[1], "size": vid[2] + 1, "mtime_ns": vid[3]},
                {"rel_path": f"{SOCIAL}/x/@demo/clip.mp4"},
            ):
                with self.assertRaises(ValueError):
                    resolve_library_item_file(lib, bad_item)

            # 若平台允许创建符号链接，验证拒绝符号链接
            ext_file = _touch(base / "outside.mp4", b"ext")
            sym = lib / SCRAPABLE / "link.mp4"
            try:
                os.symlink(ext_file, sym)
                eid = _stat_id(ext_file)
                with self.assertRaises(ValueError):
                    resolve_library_item_file(
                        lib,
                        {
                            "rel_path": f"{SCRAPABLE}/link.mp4",
                            "dev": eid[0],
                            "ino": eid[1],
                            "size": eid[2],
                            "mtime_ns": eid[3],
                        },
                    )
            except OSError:
                pass

            # 验证缩略图抽取直接委托给 extract_inbox_thumbnail
            with mock.patch("module.peach.library.extract_inbox_thumbnail", return_value=(b"jpg", "image/jpeg")) as m:
                out = extract_library_thumbnail(
                    resolved,
                    cache_dir,
                    dev=vid[0],
                    ino=vid[1],
                    size=vid[2],
                    mtime_ns=vid[3],
                    slot=1,
                )
            self.assertEqual(out, (b"jpg", "image/jpeg"))
            m.assert_called_once_with(
                resolved,
                cache_dir,
                dev=vid[0],
                ino=vid[1],
                size=vid[2],
                mtime_ns=vid[3],
                slot=1,
            )

    def test_views_group_resolution_samples_and_hidden_selected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            data_dir = base / "data"
            store = TaskStore(data_dir / "tasks.sqlite3")

            _touch(lib / SOCIAL / "dir1" / "@same_user clip (1).mp4", b"1")
            _touch(lib / SOCIAL / "dir1" / "@same_user clip (2).mp4", b"2")
            _touch(lib / SOCIAL / "dir2" / "@same_user clip (1).mp4", b"3")
            _touch(lib / SOCIAL / "loose_root.mp4", b"4")
            _touch(lib / ANIMATION / "MMD" / "anim1.mp4", b"5")
            _touch(lib / SCRAPABLE / "SSIS-200" / "SSIS-200.mp4", b"6")

            scan_library(lib, data_dir, store)
            ver, updated_at, stats, items = store.load_library_snapshot()

            # 未知平台同名 @same_user 在不同子目录中必须隔离
            acc_keys = {
                group_key_for_library_item(it, "account")[0]
                for it in items
                if it.get("accounts") == ["same_user"]
            }
            self.assertEqual(len(acc_keys), 2)

            # 按目录反查组 ID
            d1_key = f"dir::{SOCIAL}/dir1"
            d1_ids = resolve_library_group_item_ids(items, d1_key)
            self.assertEqual(len(d1_ids), 2)

            # 选中 dir1 后切换到 SCRAPABLE 筛选，hidden_selected == 2
            draft = store.save_library_draft({
                "version": ver,
                "selected_items": sorted(d1_ids),
                "selected_groups": [d1_key],
                "excluded_items": [],
                "item_overrides": {},
                "target_choice": {"category": "", "confirmed": False},
            })
            payload = build_library_groups_payload(
                items,
                draft,
                store.load_library_batch_summaries(),
                version=ver,
                updated_at=updated_at,
                stats=stats,
                view="dir",
                category=SCRAPABLE,
            )
            self.assertEqual(payload["counts"]["selected"], 2)
            self.assertEqual(payload["counts"]["hidden_selected"], 2)
            self.assertEqual(payload["total_groups"], 1)

            # 验证 task_store 新辅助查询接口
            self.assertEqual(store.list_committed_move_journal_rows(), [])
            self.assertEqual(store.list_committed_undo_row_keys_map(), {})
            self.assertEqual(store.list_undo_batches_map(), {})
            self.assertEqual(store.get_inbox_executions_by_undo_log(), {})


if __name__ == "__main__":
    unittest.main()
