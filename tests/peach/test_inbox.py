#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Peach 待整理工作台（P0-A 只读分组、草稿与缩略图缓存）单元测试。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from module.peach.classifier import ANIMATION, INBOX, SCRAPABLE, SOCIAL
from module.peach.config import PeachConfig
from module.peach.inbox import (
    UNKNOWN_PLATFORM_DIR,
    VALID_VIEWS,
    extract_inbox_thumbnail,
    is_generic_filename,
    resolve_inbox_item_file,
    scan_inbox,
    suggest_target_rel_path,
)
from module.peach.routes import SCAN_ACTION_METHODS, dispatch_scan_action
from module.peach.service import PeachService, PreviewChanged
from module.peach.transfer import (
    ScanProgress,
    reconcile_interrupted_moves,
    reconcile_interrupted_undos,
    review_archived_codes,
)


def _touch(path: Path, data: bytes = b"video-data") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    snap: dict[str, bytes] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and not p.is_symlink():
            rel = str(p.relative_to(root)).replace("\\", "/")
            snap[rel] = p.read_bytes()
    return snap


def _make_service(lib_root: Path, data_dir: Path) -> PeachService:
    cfg = PeachConfig(
        enable=True,
        library_root=str(lib_root),
        data_dir=str(data_dir),
    )
    return PeachService(cfg)


class PeachInboxTests(unittest.TestCase):
    def test_mixed_sample_grouping_and_readonly_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            inbox = lib / INBOX
            data_dir = base / "data"

            # 根目录散件
            _touch(inbox / "loose_root.mp4", b"root")
            # 未知平台目录 A：多昵称 @alice + 纯数字 + IMG 流水号 + 可归一化合集
            _touch(inbox / "sub_a" / "[nick1] @alice clip1.mp4", b"a1")
            _touch(inbox / "sub_a" / "[nick2] @alice clip2.mp4", b"a2")
            _touch(inbox / "sub_a" / "@alice clip3.mp4", b"a3")
            _touch(inbox / "sub_a" / "@alice clip3.srt", b"sub")
            _touch(inbox / "sub_a" / "12345.mp4", b"num")
            _touch(inbox / "sub_a" / "IMG_001.mp4", b"img")
            _touch(inbox / "sub_a" / "series (1).mp4", b"s1")
            _touch(inbox / "sub_a" / "series (2).mp4", b"s2")
            # 未知平台目录 B：同名 @alice，必须与 sub_a 隔离，且不得推断为 x
            _touch(inbox / "sub_b" / "@alice other.mp4", b"b1")
            # 明确平台目录：twitter_mix -> x
            _touch(inbox / "twitter_mix" / "@bob v1.mp4", b"t1")
            _touch(inbox / "twitter_mix" / "@bob v2.mp4", b"t2")
            # 明确番号 + 单演员 NFO
            _touch(inbox / "jav_dir" / "SSIS-123.mp4", b"j1")
            _touch(
                inbox / "jav_dir" / "SSIS-123.nfo",
                (
                    "<movie><title>Sample</title><num>SSIS-123</num>"
                    "<actor><name>ActorA</name></actor>"
                    "<tag>剧情</tag></movie>"
                ).encode("utf-8"),
            )
            # 多演员 NFO
            _touch(inbox / "actor_dir" / "pair.mp4", b"p1")
            _touch(
                inbox / "actor_dir" / "pair.nfo",
                "<movie><actor><name>A</name></actor><actor><name>B</name></actor></movie>".encode("utf-8"),
            )
            # 损坏 XML NFO
            _touch(inbox / "bad_nfo" / "broken.mp4", b"br")
            _touch(inbox / "bad_nfo" / "broken.nfo", b"<movie><title>unclosed")
            # 动漫关键词
            _touch(inbox / "anime_dir" / "#MMD test.mp4", b"mmd")
            # 共用/归属不明旁车（同 stem 双视频）
            _touch(inbox / "shared_dir" / "dup.mp4", b"d1")
            _touch(inbox / "shared_dir" / "dup.mkv", b"d2")
            _touch(inbox / "shared_dir" / "dup.nfo", b"<movie><title>dup</title></movie>")
            _touch(inbox / "shared_dir" / "dup.srt", b"srt")
            # 应忽略的隐藏目录与回收站
            _touch(inbox / ".hidden" / "secret.mp4", b"hid")
            _touch(inbox / ".peach-tidy-trash" / "trashed.mp4", b"tr")

            before_tree = _snapshot_tree(inbox)
            svc = _make_service(lib, data_dir)
            scan_res = svc.scan_inbox({}, ScanProgress())
            after_tree = _snapshot_tree(inbox)

            # 零写入与零视频哈希
            self.assertEqual(before_tree, after_tree)
            self.assertEqual(scan_res["stats"]["video_hash_bytes"], 0)
            self.assertEqual(scan_res["stats"]["total_videos"], 17)
            self.assertEqual(scan_res["stats"]["loose_videos"], 1)

            # dir 视图保留根目录散件
            dir_payload = svc.get_inbox_groups(view="dir")
            self.assertEqual(dir_payload["counts"]["total"], 17)
            self.assertEqual(dir_payload["counts"]["loose"], 1)
            dir_keys = {g["group_key"] for g in dir_payload["groups"]}
            self.assertIn("dir::.", dir_keys)

            # loose 视图单列根目录散件
            loose_payload = svc.get_inbox_groups(view="loose")
            loose_keys = {g["group_key"] for g in loose_payload["groups"]}
            self.assertIn("loose::root", loose_keys)

            # account 视图：两个未知目录的 @alice 彼此隔离，且不推断为 x；twitter_mix 为 x
            acc_payload = svc.get_inbox_groups(view="account")
            acc_keys = {g["group_key"]: g for g in acc_payload["groups"]}
            self.assertIn("acc::dir:sub_a::@alice", acc_keys)
            self.assertIn("acc::dir:sub_b::@alice", acc_keys)
            self.assertIn("acc::x::@bob", acc_keys)
            self.assertEqual(acc_keys["acc::dir:sub_a::@alice"]["video_count"], 3)
            self.assertEqual(acc_keys["acc::dir:sub_b::@alice"]["video_count"], 1)
            self.assertEqual(len(acc_keys["acc::dir:sub_a::@alice"]["nicknames"]), 2)
            self.assertTrue(any("昵称前缀" in n for n in acc_keys["acc::dir:sub_a::@alice"]["notes"]))

            # collection 视图：纯数字与 IMG_001 不合组，series (1)/(2) 合并
            col_payload = svc.get_inbox_groups(view="collection")
            col_keys = {g["group_key"]: g for g in col_payload["groups"]}
            self.assertIn("col::sub_a::series", col_keys)
            self.assertEqual(col_keys["col::sub_a::series"]["video_count"], 2)
            self.assertIn("col::generic::sub_a", col_keys)
            self.assertEqual(col_keys["col::generic::sub_a"]["video_count"], 2)
            self.assertTrue(is_generic_filename("12345"))
            self.assertTrue(is_generic_filename("IMG_001"))

            # actor 视图：单演员不直接当账号；多演员归入 multi
            actor_payload = svc.get_inbox_groups(view="actor")
            actor_keys = {g["group_key"] for g in actor_payload["groups"]}
            self.assertIn("actor::jav_dir::actora", actor_keys)
            self.assertIn("actor::multi::actor_dir", actor_keys)

            # 细项检查：番号、动画、损坏 NFO、共用旁车、Actor 不污染 accounts
            _, _, _, items = svc.task_store.load_inbox_snapshot()
            by_rel = {it["rel_path"]: it for it in items}

            jav_item = by_rel["jav_dir/SSIS-123.mp4"]
            self.assertEqual(jav_item["detected_code"], "SSIS-123")
            self.assertEqual(jav_item["classifier_category"], SCRAPABLE)
            self.assertEqual(jav_item["accounts"], [])

            mmd_item = by_rel["anime_dir/#MMD test.mp4"]
            self.assertEqual(mmd_item["classifier_category"], ANIMATION)

            bad_item = by_rel["bad_nfo/broken.mp4"]
            self.assertTrue(bad_item["is_conflict"])
            self.assertIn("NFO", bad_item["nfo_error"])

            for rel in ("shared_dir/dup.mp4", "shared_dir/dup.mkv"):
                self.assertTrue(by_rel[rel]["is_conflict"])
                self.assertTrue(len(by_rel[rel]["shared_companions"]) >= 1)

            # 未知平台默认落入 UNKNOWN_PLATFORM_DIR，明确平台落入 x
            unknown_dst, _ = suggest_target_rel_path(
                by_rel["sub_a/@alice clip3.mp4"],
                {"category": SOCIAL, "mode": "split_by_account", "source": ""},
            )
            self.assertEqual(unknown_dst, f"{SOCIAL}/{UNKNOWN_PLATFORM_DIR}/@alice/@alice clip3.mp4")

            bob_dst, _ = suggest_target_rel_path(
                by_rel["twitter_mix/@bob v1.mp4"],
                {"category": SOCIAL, "mode": "split_by_account", "source": ""},
            )
            self.assertEqual(bob_dst, f"{SOCIAL}/x/@bob/@bob v1.mp4")

    def test_incremental_scan_reuses_unchanged_and_nfo_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            inbox = lib / INBOX
            data_dir = base / "data"

            _touch(inbox / "sub" / "SSIS-100.mp4", b"v1")
            _touch(inbox / "sub" / "SSIS-100.nfo", b"<movie><title>T1</title></movie>")
            _touch(inbox / "sub" / "clip.mp4", b"v2")

            svc = _make_service(lib, data_dir)
            r1 = svc.scan_inbox({}, ScanProgress())
            self.assertEqual(r1["stats"]["total_videos"], 2)
            self.assertEqual(r1["stats"]["changed_items"], 2)
            self.assertEqual(r1["stats"]["reused_items"], 0)
            self.assertEqual(r1["stats"]["nfo_parsed"], 1)
            self.assertEqual(r1["stats"]["video_hash_bytes"], 0)

            # 无变化再次增量扫描：全部复用，NFO 不重解析
            r2 = svc.scan_inbox({}, ScanProgress())
            self.assertEqual(r2["stats"]["total_videos"], 2)
            self.assertEqual(r2["stats"]["changed_items"], 0)
            self.assertEqual(r2["stats"]["reused_items"], 2)
            self.assertEqual(r2["stats"]["nfo_parsed"], 0)
            self.assertEqual(r2["stats"]["nfo_cache_hits"], 1)
            self.assertEqual(r2["stats"]["video_hash_bytes"], 0)

            # 新增 1 部视频 + NFO：仅重算新增项
            _touch(inbox / "sub" / "SSIS-101.mp4", b"v3")
            _touch(inbox / "sub" / "SSIS-101.nfo", b"<movie><title>T2</title></movie>")
            r3 = svc.scan_inbox({}, ScanProgress())
            self.assertEqual(r3["stats"]["total_videos"], 3)
            self.assertEqual(r3["stats"]["changed_items"], 1)
            self.assertEqual(r3["stats"]["reused_items"], 2)
            self.assertEqual(r3["stats"]["nfo_parsed"], 1)

            # 手动全量重扫：changed_items == 3，未改 NFO 仍命中 FileIndex 缓存
            r4 = svc.scan_inbox({"force_recheck": True}, ScanProgress())
            self.assertEqual(r4["stats"]["changed_items"], 3)
            self.assertEqual(r4["stats"]["reused_items"], 0)
            self.assertEqual(r4["stats"]["nfo_cache_hits"], 2)

    def test_draft_frozen_selection_cross_view_persistence_and_undo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            inbox = lib / INBOX
            data_dir = base / "data"

            for idx in range(1, 19):
                _touch(inbox / "twitter_batch" / f"@alice {idx:02d}.mp4", f"v{idx}".encode("utf-8"))
                _touch(inbox / "twitter_batch" / f"@alice {idx:02d}.srt", f"s{idx}".encode("utf-8"))

            svc = _make_service(lib, data_dir)
            svc.scan_inbox({}, ScanProgress())

            acc_groups = svc.get_inbox_groups(view="account")["groups"]
            self.assertEqual(len(acc_groups), 1)
            gkey = acc_groups[0]["group_key"]
            self.assertEqual(gkey, "acc::x::@alice")

            # 勾选 18 部，排除 1 部，覆盖另 1 部为 03_动漫_3D/MMD
            items = svc.get_inbox_items(view="account", group_key=gkey, offset=0, limit=50)["items"]
            self.assertEqual(len(items), 18)
            excluded_id = items[0]["item_id"]
            override_id = items[1]["item_id"]

            saved = svc.save_inbox_draft({
                "selected_groups": [gkey],
                "excluded_items": [excluded_id],
                "item_overrides": {
                    override_id: {
                        "category": ANIMATION,
                        "mode": "keep_collection",
                        "subcategory": "MMD",
                        "folder_name": "override_pack",
                    }
                },
                "target_choice": {
                    "category": SOCIAL,
                    "mode": "split_by_account",
                    "source": "x",
                    "subcategory": "",
                    "folder_name": "",
                },
            })
            self.assertTrue(saved["ok"])
            self.assertTrue(saved["draft"]["can_undo"])
            self.assertEqual(len(saved["draft"]["selected_items"]), 18)

            # 模拟重启/刷新：新建 PeachService 实例，所有视图计数与 plan_digest 一致，每次预览签发独立 preview_id
            svc2 = _make_service(lib, data_dir)
            preview_ids = set()
            plan_digests = set()
            for v in VALID_VIEWS:
                gp = svc2.get_inbox_groups(view=v)
                self.assertEqual(gp["counts"]["selected"], 17, f"view={v}")
                self.assertEqual(gp["counts"]["excluded"], 1, f"view={v}")
                pv = svc2.preview_inbox({"view": v})
                self.assertEqual(pv["video_count"], 17, f"view={v}")
                self.assertEqual(pv["planned_video_count"], 17, f"view={v}")
                self.assertEqual(pv["companion_count"], 17, f"view={v}")
                self.assertFalse(pv["read_only"])
                self.assertTrue(pv["execution_enabled"])
                preview_ids.add(pv["preview_id"])
                plan_digests.add(pv["plan_digest"])
            self.assertEqual(len(plan_digests), 1)
            self.assertEqual(len(preview_ids), len(VALID_VIEWS))

            # 单片覆盖优先于组目标选择
            pv_rows = {r["item_id"]: r for r in svc2.preview_inbox({"view": "account"})["items"]}
            self.assertNotIn(excluded_id, pv_rows)
            self.assertTrue(pv_rows[override_id]["dst_rel"].startswith(f"{ANIMATION}/MMD/override_pack/"))

            # 在选中后新增第 19 部并重扫，冻结成员不应将第 19 部卷入旧选择
            _touch(inbox / "twitter_batch" / "@alice 19.mp4", b"v19")
            svc2.scan_inbox({}, ScanProgress())
            svc2.save_inbox_draft({"deferred_items": []})
            gp_after = svc2.get_inbox_groups(view="dir")
            self.assertEqual(gp_after["counts"]["total"], 19)
            self.assertEqual(gp_after["counts"]["selected"], 17)
            pv_after = svc2.preview_inbox({"view": "dir"})
            self.assertEqual(pv_after["video_count"], 17)

            # 撤销上一步恢复上一个草稿（undo 两次回到初始空白草稿）
            u1 = svc2.save_inbox_draft({"action": "undo"})
            self.assertTrue(u1["undone"])
            u2 = svc2.save_inbox_draft({"action": "undo"})
            self.assertTrue(u2["undone"])
            self.assertEqual(svc2.get_inbox_groups(view="account")["counts"]["selected"], 0)

            # 拒绝越界路径与非法大类
            with self.assertRaises(ValueError):
                svc2.save_inbox_draft({"target_choice": {"source": "../escape"}})
            with self.assertRaises(ValueError):
                svc2.save_inbox_draft({"target_choice": {"folder_name": "C:\\evil"}})
            with self.assertRaises(ValueError):
                svc2.save_inbox_draft({"target_choice": {"category": "bad_cat"}})

            # SCAN_ACTION_METHODS 已注册 inbox
            self.assertEqual(SCAN_ACTION_METHODS.get("inbox"), "scan_inbox")
            payload, code = dispatch_scan_action(svc2, "inbox", {"force_recheck": False})
            self.assertEqual(code, 200)
            self.assertEqual(payload["total"], 19)

    def test_path_security_and_symlink_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            inbox = lib / INBOX
            outside = _touch(base / "outside.mp4", b"secret")
            _touch(inbox / "ok" / "a.mp4", b"ok")

            with self.assertRaises(ValueError):
                resolve_inbox_item_file(lib, {"rel_path": "../outside.mp4"})
            with self.assertRaises(ValueError):
                resolve_inbox_item_file(lib, {"rel_path": str(outside)})

            valid = resolve_inbox_item_file(lib, {"rel_path": "ok/a.mp4"})
            self.assertEqual(valid, (inbox / "ok" / "a.mp4").resolve())

            link_path = inbox / "ok" / "link.mp4"
            try:
                os.symlink(outside, link_path)
            except (OSError, NotImplementedError):
                self.skipTest("当前系统不允许创建符号链接")

            with self.assertRaises(ValueError):
                resolve_inbox_item_file(lib, {"rel_path": "ok/link.mp4"})
            res = scan_inbox(lib)
            rels = {it["rel_path"] for it in res["items"]}
            self.assertEqual(rels, {"ok/a.mp4"})

    def test_thumbnail_cache_and_graceful_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            video = _touch(base / "clip.mp4", b"fake-mp4")
            cache_dir = base / "thumbs"

            with mock.patch("module.peach.inbox.shutil.which", return_value=None):
                self.assertIsNone(
                    extract_inbox_thumbnail(video, cache_dir, dev="1", ino="2", size=8, mtime_ns=100, slot=0)
                )

            fake_jpg = b"\xff\xd8\xff" + b"0" * 300
            fake_proc = mock.Mock(returncode=0, stdout=fake_jpg)
            with (
                mock.patch("module.peach.inbox.shutil.which", return_value="ffmpeg"),
                mock.patch("module.peach.inbox.subprocess.run", return_value=fake_proc) as run_mock,
            ):
                t1 = extract_inbox_thumbnail(video, cache_dir, dev="1", ino="2", size=8, mtime_ns=100, slot=0)
                t2 = extract_inbox_thumbnail(video, cache_dir, dev="1", ino="2", size=8, mtime_ns=100, slot=0)
                self.assertEqual(t1, (fake_jpg, "image/jpeg"))
                self.assertEqual(t2, (fake_jpg, "image/jpeg"))
                self.assertEqual(run_mock.call_count, 1)

    def test_p0b_execute_frozen_override_metadata_and_undo_to_inbox(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            inbox = lib / INBOX
            data_dir = base / "data"

            for idx in range(1, 19):
                _touch(inbox / "mixed_src" / f"@alice {idx:02d}.mp4", f"vid-{idx}".encode("utf-8"))
                _touch(inbox / "mixed_src" / f"@alice {idx:02d}.zh.srt", f"srt-{idx}".encode("utf-8"))
                _touch(inbox / "mixed_src" / f"@alice {idx:02d}-poster.jpg", f"img-{idx}".encode("utf-8"))
                _touch(inbox / "mixed_src" / f"@alice {idx:02d}.nfo", f"<movie><title>T{idx}</title></movie>".encode("utf-8"))

            svc = _make_service(lib, data_dir)
            svc.scan_inbox({}, ScanProgress())

            # 给第 2 部预设一条旧 archive_metadata（验证保留来源并升级 manual_override，回滚后恢复原 manual_override=False）
            prior_video = (inbox / "mixed_src" / "@alice 02.mp4").resolve()
            pst = prior_video.stat()
            svc.task_store.record_archive_metadata(
                current_path=str(prior_video),
                original_path=str(base / "tg_dl" / "@alice 02.mp4"),
                source_tag="tg",
                channel_folder="chanA",
                source_name="@orig",
                extra_hint="legacy caption",
                detected_code="",
                category=INBOX,
                reason="old reason",
                manual_override=False,
                dst_dev=str(pst.st_dev),
                dst_ino=str(pst.st_ino),
                dst_size=int(pst.st_size),
                dst_mtime_ns=int(pst.st_mtime_ns),
            )

            acc_groups = svc.get_inbox_groups(view="account")["groups"]
            gkey = acc_groups[0]["group_key"]
            items = svc.get_inbox_items(view="account", group_key=gkey, offset=0, limit=50)["items"]
            by_name = {it["filename"]: it for it in items}
            excluded_id = by_name["@alice 01.mp4"]["item_id"]
            override_id = by_name["@alice 03.mp4"]["item_id"]

            svc.save_inbox_draft({
                "selected_groups": [gkey],
                "excluded_items": [excluded_id],
                "item_overrides": {
                    override_id: {
                        "category": ANIMATION,
                        "mode": "keep_collection",
                        "subcategory": "MMD",
                        "folder_name": "manual_mmd",
                    }
                },
                "target_choice": {
                    "category": SOCIAL,
                    "mode": "split_by_account",
                    "source": "",
                    "subcategory": "",
                    "folder_name": "",
                },
            })
            pv = svc.preview_inbox({"view": "account", "conflict_policy": "skip"})
            self.assertEqual(pv["planned_video_count"], 17)
            self.assertEqual(pv["companion_count"], 51)
            self.assertTrue(pv["execution_enabled"])

            # 预览后新增第 19 部，执行冻结预览不得卷入第 19 部或被排除的第 1 部
            new_19 = _touch(inbox / "mixed_src" / "@alice 19.mp4", b"vid-19")
            res = svc.execute_inbox({"preview_id": pv["preview_id"]}, ScanProgress(), task_id="exec-1")
            self.assertEqual(res["succeeded_groups"], 17)
            self.assertEqual(res["moved"], 68)
            self.assertEqual(res["failed_groups"], 0)
            self.assertTrue(res["undo_log_name"].startswith("undo_log_codes_"))
            self.assertTrue((inbox / "mixed_src" / "@alice 01.mp4").exists())
            self.assertTrue(new_19.exists())
            self.assertTrue((inbox / "mixed_src").is_dir())

            # 重复提交同 preview_id 返回 already_executed，不会再次移动
            dup_res = svc.execute_inbox({"preview_id": pv["preview_id"]}, ScanProgress(), task_id="exec-2")
            self.assertTrue(dup_res["already_executed"])

            # 验证默认未知平台落入 其他来源，且单片覆盖进入 03_动漫_3D/MMD/manual_mmd
            moved_02 = (lib / SOCIAL / UNKNOWN_PLATFORM_DIR / "@alice" / "@alice 02.mp4").resolve()
            moved_03 = (lib / ANIMATION / "MMD" / "manual_mmd" / "@alice 03.mp4").resolve()
            moved_04 = (lib / SOCIAL / UNKNOWN_PLATFORM_DIR / "@alice" / "@alice 04.mp4").resolve()
            self.assertTrue(moved_02.exists())
            self.assertTrue(moved_02.with_name("@alice 02.zh.srt").exists())
            self.assertTrue(moved_03.exists())
            self.assertTrue(moved_04.exists())

            # 验证旧元数据保留来源并标 manual_override=True，原无记录项新建并标 manual_override=True
            meta_02 = svc.task_store.get_archive_metadata(str(moved_02))
            self.assertIsNotNone(meta_02)
            self.assertTrue(meta_02["manual_override"])
            self.assertEqual(meta_02["source_tag"], "tg")
            self.assertEqual(meta_02["channel_folder"], "chanA")
            self.assertEqual(meta_02["source_name"], "@orig")
            self.assertEqual(meta_02["extra_hint"], "legacy caption")

            meta_04 = svc.task_store.get_archive_metadata(str(moved_04))
            self.assertIsNotNone(meta_04)
            self.assertTrue(meta_04["manual_override"])

            # 再次归档复核不会推翻人工决定
            review_plans = review_archived_codes(
                svc.data_dir,
                svc._fallback_source_root(),
                lib,
                ScanProgress(),
                task_store=svc.task_store,
            )
            review_srcs = {p.src.resolve() for p in review_plans}
            self.assertNotIn(moved_02, review_srcs)
            self.assertNotIn(moved_03, review_srcs)
            self.assertNotIn(moved_04, review_srcs)

            # 回滚列表标记来源为 inbox
            undo_info = svc.get_undo_logs()
            log_name = res["undo_log_name"]
            self.assertIn(log_name, undo_info["logs"])
            self.assertEqual(undo_info["statuses"][log_name]["origin"], "inbox")

            # 执行回滚：全部 17 部 + 配套回到原 04_待整理_Inbox（未注册 04 为外部下载根）
            self.assertNotIn(inbox.resolve(), svc.allowed_rollback_roots())
            undo_res = svc.run_undo_log(log_name)
            self.assertEqual(undo_res["failed"], 0)
            self.assertEqual(undo_res["restored"], 68)
            self.assertEqual(undo_res["status"], "completed")
            self.assertTrue(prior_video.exists())
            self.assertTrue((inbox / "mixed_src" / "@alice 03.nfo").exists())

            # 回滚后：原有 metadata 恢复为 manual_override=False 且保留来源；新建 metadata 被清理
            restored_02 = svc.task_store.get_archive_metadata(str(prior_video))
            self.assertIsNotNone(restored_02)
            self.assertFalse(restored_02["manual_override"])
            self.assertEqual(restored_02["source_tag"], "tg")
            self.assertEqual(restored_02["extra_hint"], "legacy caption")
            self.assertIsNone(svc.task_store.get_archive_metadata(str((inbox / "mixed_src" / "@alice 04.mp4").resolve())))

    def test_p0b_conflict_skip_rename_and_shared_companions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            inbox = lib / INBOX
            data_dir = base / "data"

            # 构造目标同名冲突 + 复合后缀旁车
            _touch(inbox / "cdir" / "dup.mp4", b"new-video")
            _touch(inbox / "cdir" / "dup.zh.srt", b"new-srt")
            _touch(inbox / "cdir" / "dup.nfo", b"<new/>")
            _touch(inbox / "cdir" / "dup-poster.jpg", b"new-img")
            old_vid = _touch(lib / SOCIAL / UNKNOWN_PLATFORM_DIR / "cdir" / "dup.mp4", b"old-video")
            old_nfo = _touch(lib / SOCIAL / UNKNOWN_PLATFORM_DIR / "cdir" / "dup.nfo", b"<old/>")

            # 共用旁车冲突组
            _touch(inbox / "amb" / "same.mp4", b"v1")
            _touch(inbox / "amb" / "same.mkv", b"v2")
            _touch(inbox / "amb" / "same.nfo", b"<shared/>")

            svc = _make_service(lib, data_dir)
            svc.scan_inbox({}, ScanProgress())
            svc.save_inbox_draft({
                "selected_groups": ["dir::cdir", "dir::amb"],
                "target_choice": {"category": SOCIAL, "mode": "keep_collection", "source": "", "subcategory": "", "folder_name": ""},
            })

            # 1) 默认 skip + allow_conflicts=False：两类都不移动
            pv_skip = svc.preview_inbox({"view": "dir", "conflict_policy": "skip", "allow_conflicts": False})
            self.assertEqual(pv_skip["planned_video_count"], 0)
            self.assertFalse(pv_skip["execution_enabled"])

            # 2) rename + allow_conflicts=False：dup 整组同后缀改名为 _1，amb 仍保留为 REVIEW
            pv_ren = svc.preview_inbox({"view": "dir", "conflict_policy": "rename", "allow_conflicts": False})
            self.assertEqual(pv_ren["planned_video_count"], 1)
            self.assertEqual(pv_ren["skipped_video_count"], 2)
            res_ren = svc.execute_inbox({"preview_id": pv_ren["preview_id"]}, ScanProgress(), task_id="ren-1")
            self.assertEqual(res_ren["succeeded_groups"], 1)
            self.assertEqual(old_vid.read_bytes(), b"old-video")
            self.assertEqual(old_nfo.read_bytes(), b"<old/>")
            dst_dir = lib / SOCIAL / UNKNOWN_PLATFORM_DIR / "cdir"
            self.assertEqual((dst_dir / "dup_1.mp4").read_bytes(), b"new-video")
            self.assertEqual((dst_dir / "dup_1.zh.srt").read_bytes(), b"new-srt")
            self.assertEqual((dst_dir / "dup_1.nfo").read_bytes(), b"<new/>")
            self.assertEqual((dst_dir / "dup_1-poster.jpg").read_bytes(), b"new-img")
            self.assertTrue((inbox / "amb" / "same.mp4").exists())
            self.assertTrue((inbox / "amb" / "same.nfo").exists())

            # 回滚 rename 组，恢复原名且不覆盖目标旧文件
            u_res = svc.run_undo_log(res_ren["undo_log_name"])
            self.assertEqual(u_res["failed"], 0)
            self.assertEqual(u_res["restored"], 4)
            self.assertEqual((inbox / "cdir" / "dup.mp4").read_bytes(), b"new-video")
            self.assertEqual((inbox / "cdir" / "dup.zh.srt").read_bytes(), b"new-srt")
            self.assertEqual(old_vid.read_bytes(), b"old-video")

            # 3) allow_conflicts=True 处理 amb：主视频移出，共用旁车 same.nfo 留在 04 不被抢占
            # P0-A 要求：上一批执行完毕后必须重新确认去向，否则预览应被拒绝
            svc.scan_inbox({}, ScanProgress())
            svc.save_inbox_draft({"selected_groups": ["dir::amb"]})
            with self.assertRaises(ValueError):
                svc.preview_inbox({"view": "dir", "conflict_policy": "skip", "allow_conflicts": True})
            svc.save_inbox_draft({"target_choice": {"category": SOCIAL, "mode": "keep_collection"}})
            pv_amb = svc.preview_inbox({"view": "dir", "conflict_policy": "skip", "allow_conflicts": True})
            self.assertEqual(pv_amb["planned_video_count"], 2)
            self.assertEqual(pv_amb["companion_count"], 0)
            res_amb = svc.execute_inbox({"preview_id": pv_amb["preview_id"]}, ScanProgress(), task_id="amb-1")
            self.assertEqual(res_amb["succeeded_groups"], 2)
            self.assertTrue((inbox / "amb" / "same.nfo").exists())

    def test_p0b_crash_recovery_swapped_file_and_cancel_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            inbox = lib / INBOX
            data_dir = base / "data"

            _touch(inbox / "g1" / "one.mp4", b"one")
            _touch(inbox / "g1" / "one.nfo", b"<one/>")
            _touch(inbox / "g2" / "two.mp4", b"two")
            _touch(inbox / "g2" / "two.nfo", b"<two/>")

            svc = _make_service(lib, data_dir)
            svc.scan_inbox({}, ScanProgress())
            svc.save_inbox_draft({
                "selected_groups": ["dir::g1", "dir::g2"],
                "target_choice": {"category": SOCIAL, "mode": "keep_collection", "source": "", "subcategory": "", "folder_name": ""},
            })
            pv = svc.preview_inbox({"view": "dir"})

            # 预览后替换 g2 文件内容，验证执行前身份校验跳过被替换组而不影响 g1
            _touch(inbox / "g2" / "two.mp4", b"two-replaced-different")
            res = svc.execute_inbox({"preview_id": pv["preview_id"]}, ScanProgress(), task_id="swap-1")
            self.assertEqual(res["succeeded_groups"], 1)
            self.assertEqual(res["skipped_groups"], 1)
            self.assertTrue((inbox / "g2" / "two.mp4").exists())
            self.assertTrue((lib / SOCIAL / UNKNOWN_PLATFORM_DIR / "g1" / "one.mp4").exists())

            # 模拟待整理正向移动中断（已 published，未写 CSV/metadata），验证重启恢复补齐 manual_override=True
            crash_src = _touch(inbox / "g3" / "crash.mp4", b"crash")
            crash_dst = lib / SOCIAL / UNKNOWN_PLATFORM_DIR / "g3" / "crash.mp4"
            crash_dst.parent.mkdir(parents=True, exist_ok=True)
            s_st = crash_src.stat()
            os.replace(crash_src, crash_dst)
            d_st = crash_dst.stat()
            crash_log = svc.data_dir / "undo_log_codes_20261226_235959_000001.csv"
            crash_log.parent.mkdir(parents=True, exist_ok=True)
            svc.task_store.journal_intent(
                "crash-task", 1,
                src=str(crash_src), dst=str(crash_dst),
                src_dev=str(s_st.st_dev), src_ino=str(s_st.st_ino),
                src_size=int(s_st.st_size), src_mtime_ns=int(s_st.st_mtime_ns),
                undo_log=str(crash_log), group_key="fwd-crash",
                meta={
                    "detected_code": "",
                    "category": SOCIAL,
                    "reason": "inbox manual",
                    "is_code_review": True,
                    "manual_override": True,
                    "source_origin": "inbox",
                    "create_if_missing": True,
                    "had_prev_meta": True,
                    "prev_meta": None,
                },
            )
            svc.task_store.journal_update(
                "crash-task", 1,
                stage="published", move_mode="fast",
                dst_dev=str(d_st.st_dev), dst_ino=str(d_st.st_ino),
                dst_size=int(d_st.st_size), dst_mtime_ns=int(d_st.st_mtime_ns),
            )
            reconcile_interrupted_moves(svc.task_store, svc.file_index)
            reconcile_interrupted_undos(svc.data_dir, svc.task_store, svc.file_index)
            crash_meta = svc.task_store.get_archive_metadata(str(crash_dst.resolve()))
            self.assertIsNotNone(crash_meta)
            self.assertTrue(crash_meta["manual_override"])
            u_crash = svc.run_undo_log(crash_log.name)
            self.assertEqual(u_crash["restored"], 1)
            self.assertEqual(u_crash["failed"], 0)
            self.assertIsNone(svc.task_store.get_archive_metadata(str(crash_src.resolve())))

            # 验证失效预览不可执行
            with self.assertRaises(PreviewChanged):
                svc.execute_inbox({"preview_id": "inbox-stale-id"}, ScanProgress(), task_id="stale-1")

    def test_p0b_cancel_finishes_current_group_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            inbox = lib / INBOX
            data_dir = base / "data"

            _touch(inbox / "c1" / "a.mp4", b"a")
            _touch(inbox / "c1" / "a.nfo", b"<a/>")
            _touch(inbox / "c2" / "b.mp4", b"b")
            _touch(inbox / "c2" / "b.nfo", b"<b/>")

            svc = _make_service(lib, data_dir)
            svc.scan_inbox({}, ScanProgress())
            svc.save_inbox_draft({
                "selected_groups": ["dir::c1", "dir::c2"],
                "target_choice": {"category": SOCIAL, "mode": "keep_collection", "source": "", "subcategory": "", "folder_name": ""},
            })
            pv = svc.preview_inbox({"view": "dir"})

            import threading
            cancel_ev = threading.Event()
            prog = ScanProgress(cancel_event=cancel_ev)
            orig_touch = prog.touch

            def _cancel_after_first_move(copied_delta: int = 0) -> None:
                orig_touch(copied_delta)
                if prog.succeeded_files >= 2:
                    cancel_ev.set()

            prog.touch = _cancel_after_first_move  # type: ignore[method-assign]
            res = svc.execute_inbox({"preview_id": pv["preview_id"]}, prog, task_id="cancel-1")
            self.assertTrue(res.get("stopped_early"))
            self.assertEqual(res["succeeded_groups"], 1)
            self.assertEqual(res["moved"], 2)
            # 第二组保持完整未拆散
            self.assertTrue((inbox / "c2" / "b.mp4").exists())
            self.assertTrue((inbox / "c2" / "b.nfo").exists())
            # 可回滚第一组
            u_res = svc.run_undo_log(res["undo_log_name"])
            self.assertEqual(u_res["restored"], 2)
            self.assertEqual(u_res["failed"], 0)

    def test_review_filter_account_group_selection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            inbox = lib / INBOX
            data_dir = base / "data"

            a = _touch(inbox / "DL1" / "twitter" / "@alice (1).mp4", b"a")
            b = _touch(inbox / "DL2" / "twitter" / "@alice (2).mp4", b"b")
            svc = _make_service(lib, data_dir)
            scan_res = svc.scan_inbox({}, ScanProgress())
            ver = scan_res["version"]

            gp_dl1 = svc.get_inbox_groups(view="account", dir_filter="DL1")
            self.assertEqual(len(gp_dl1["groups"]), 1)
            g = gp_dl1["groups"][0]
            self.assertEqual(g["video_count"], 1)
            self.assertEqual(g["total_video_count"], 2)
            self.assertEqual(g["cross_dir_count"], 2)

            # 按当前筛选勾选，仅冻结 DL1 中的 1 部，不能带出 DL2 的隐藏文件
            svc.save_inbox_draft({
                "version": ver,
                "action": "select_group",
                "group_key": g["group_key"],
                "selected": True,
                "dir_filter": "DL1",
                "status_filter": "",
            })
            # 视图核对：DL1 已选、DL2 未选、全部目录显示部分选中
            self.assertTrue(svc.get_inbox_groups(view="account", dir_filter="DL1")["groups"][0]["selected"])
            self.assertFalse(svc.get_inbox_groups(view="account", dir_filter="DL2")["groups"][0]["selected"])
            g_all = svc.get_inbox_groups(view="account")["groups"][0]
            self.assertFalse(g_all["selected"])
            self.assertTrue(g_all["partial_selected"])
            self.assertEqual(g_all["selected_count"], 1)

            svc.save_inbox_draft({"target_choice": {"category": SOCIAL, "mode": "split_by_account"}})
            pv = svc.preview_inbox({"view": "account"})
            self.assertEqual(pv["planned_video_count"], 1)
            res = svc.execute_inbox({"preview_id": pv["preview_id"]}, ScanProgress(), task_id="flt-1")
            self.assertEqual(res["moved"], 1)
            self.assertFalse(a.exists())
            self.assertTrue(b.exists())

            # 传 selected_groups + dir_filter 同样受筛选范围约束
            svc.scan_inbox({}, ScanProgress())
            with self.assertRaises(ValueError):
                svc.save_inbox_draft({"version": ver - 1, "selected_groups": [g["group_key"]]})

    def test_review_draft_change_invalidates_old_preview(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            inbox = lib / INBOX
            data_dir = base / "data"

            a = _touch(inbox / "a.mp4", b"video-a")
            svc = _make_service(lib, data_dir)
            svc.scan_inbox({}, ScanProgress())
            gk = svc.get_inbox_groups(view="dir")["groups"][0]["group_key"]
            svc.save_inbox_draft({
                "selected_groups": [gk],
                "target_choice": {"category": SOCIAL, "mode": "keep_collection", "source": "", "subcategory": "", "folder_name": ""},
            })
            pv = svc.preview_inbox({"view": "dir"})
            item_id = pv["items"][0]["item_id"]

            # 另一会话排除该视频 -> 原预览必须被拒绝
            svc.save_inbox_draft({"excluded_items": [item_id]})
            with self.assertRaises(PreviewChanged):
                svc.execute_inbox({"preview_id": pv["preview_id"]}, ScanProgress(), task_id="stale-excl")
            self.assertTrue(a.exists())

            # 即使撤销草稿恢复原选择，草稿修订号已推进，旧预览依然必须拒绝
            svc.save_inbox_draft({"action": "undo"})
            with self.assertRaises(PreviewChanged):
                svc.execute_inbox({"preview_id": pv["preview_id"]}, ScanProgress(), task_id="stale-undo")
            self.assertTrue(a.exists())

            # 重新预览即可正常执行
            pv2 = svc.preview_inbox({"view": "dir"})
            self.assertNotEqual(pv2["preview_id"], pv["preview_id"])
            res = svc.execute_inbox({"preview_id": pv2["preview_id"]}, ScanProgress(), task_id="fresh-1")
            self.assertEqual(res["moved"], 1)
            self.assertFalse(a.exists())

    def test_review_undo_allows_reexecute_and_refreshes_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            inbox = lib / INBOX
            data_dir = base / "data"

            a = _touch(inbox / "folder" / "a.mp4", b"video-a")
            sub = _touch(inbox / "folder" / "a.zh.srt", b"sub-a")
            svc = _make_service(lib, data_dir)
            svc.scan_inbox({}, ScanProgress())
            gk = svc.get_inbox_groups(view="dir")["groups"][0]["group_key"]
            svc.save_inbox_draft({
                "selected_groups": [gk],
                "target_choice": {"category": SOCIAL, "mode": "keep_collection", "source": "", "subcategory": "", "folder_name": ""},
            })
            pv1 = svc.preview_inbox({"view": "dir"})
            r1 = svc.execute_inbox({"preview_id": pv1["preview_id"]}, ScanProgress(), task_id="exec-r1")
            self.assertEqual(r1["moved"], 2)
            self.assertTrue(svc.execute_inbox({"preview_id": pv1["preview_id"]}, ScanProgress(), task_id="exec-r1-dup").get("already_executed"))
            self.assertEqual(svc.get_inbox_groups(view="dir")["counts"]["total"], 0)

            u1 = svc.run_undo_log(r1["undo_log_name"])
            self.assertEqual(u1["restored"], 2)
            self.assertTrue(u1.get("inbox_refreshed"))
            self.assertTrue(a.exists() and sub.exists())
            # 回滚后无需手动重扫即可看到恢复的数量
            gp_after = svc.get_inbox_groups(view="dir")
            self.assertEqual(gp_after["counts"]["total"], 1)
            self.assertFalse(gp_after["needs_rescan"])

            # 重新勾选相同文件与去向，签发独立 preview_id，可再次执行并产生独立回滚日志
            svc.save_inbox_draft({
                "selected_groups": [gp_after["groups"][0]["group_key"]],
                "target_choice": {"category": SOCIAL, "mode": "keep_collection", "source": "", "subcategory": "", "folder_name": ""},
            })
            pv2 = svc.preview_inbox({"view": "dir"})
            self.assertNotEqual(pv2["preview_id"], pv1["preview_id"])
            self.assertEqual(pv2["plan_digest"], pv1["plan_digest"])
            r2 = svc.execute_inbox({"preview_id": pv2["preview_id"]}, ScanProgress(), task_id="exec-r2")
            self.assertFalse(r2.get("already_executed"))
            self.assertEqual(r2["moved"], 2)
            self.assertNotEqual(r2["undo_log_name"], r1["undo_log_name"])
            self.assertFalse(a.exists() or sub.exists())

    def test_review_keep_collection_preserves_nested_subcollections(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            inbox = lib / INBOX
            data_dir = base / "data"

            # 两个不同合集下存在同名分集 1.mp4
            _touch(inbox / "author" / "setA" / "1.mp4", b"setA-ep1")
            _touch(inbox / "author" / "setB" / "1.mp4", b"setB-ep1")
            svc = _make_service(lib, data_dir)
            svc.scan_inbox({}, ScanProgress())
            gks = [g["group_key"] for g in svc.get_inbox_groups(view="dir")["groups"]]
            svc.save_inbox_draft({
                "selected_groups": gks,
                "target_choice": {"category": SOCIAL, "mode": "keep_collection", "source": "", "subcategory": "", "folder_name": ""},
            })
            pv = svc.preview_inbox({"view": "dir", "conflict_policy": "skip"})
            self.assertEqual(pv["planned_video_count"], 2)
            dst_parents = sorted({Path(it["dst_rel"]).parent.as_posix() for it in pv["items"]})
            self.assertEqual(
                dst_parents,
                [
                    f"{SOCIAL}/{UNKNOWN_PLATFORM_DIR}/author/setA",
                    f"{SOCIAL}/{UNKNOWN_PLATFORM_DIR}/author/setB",
                ],
            )
            res = svc.execute_inbox({"preview_id": pv["preview_id"]}, ScanProgress(), task_id="nest-1")
            self.assertEqual(res["moved"], 2)
            self.assertEqual((lib / SOCIAL / UNKNOWN_PLATFORM_DIR / "author" / "setA" / "1.mp4").read_bytes(), b"setA-ep1")
            self.assertEqual((lib / SOCIAL / UNKNOWN_PLATFORM_DIR / "author" / "setB" / "1.mp4").read_bytes(), b"setB-ep1")

            # 动漫/3D 同样保留子合集；显式填写 folder_name 时才按用户意愿合并
            _, _, _, items = svc.task_store.load_inbox_snapshot()
            sample_item = {"parent_rel": "author/setA", "filename": "1.mp4", "platform_hint": "", "accounts": []}
            dst_anim, _ = suggest_target_rel_path(
                sample_item,
                {"category": ANIMATION, "mode": "keep_collection", "subcategory": "3D", "folder_name": ""},
            )
            self.assertEqual(dst_anim, f"{ANIMATION}/3D/author/setA/1.mp4")
            dst_merged, _ = suggest_target_rel_path(
                sample_item,
                {"category": SOCIAL, "mode": "keep_collection", "source": "", "folder_name": "merged_pack"},
            )
            self.assertEqual(dst_merged, f"{SOCIAL}/{UNKNOWN_PLATFORM_DIR}/merged_pack/1.mp4")

    def test_review_late_subtitle_and_newly_shared_companion_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            inbox = lib / INBOX
            data_dir = base / "data"

            a = _touch(inbox / "a.mp4", b"video-a")
            svc = _make_service(lib, data_dir)
            svc.scan_inbox({}, ScanProgress())
            gk = svc.get_inbox_groups(view="dir")["groups"][0]["group_key"]
            svc.save_inbox_draft({
                "selected_groups": [gk],
                "target_choice": {"category": SOCIAL, "mode": "keep_collection", "source": "", "subcategory": "", "folder_name": ""},
            })
            pv = svc.preview_inbox({"view": "dir"})
            # 预览后新增字幕，执行时必须整组暂缓，不让字幕遗留
            sub = _touch(a.with_suffix(".zh.srt"), b"late-sub")
            res = svc.execute_inbox({"preview_id": pv["preview_id"]}, ScanProgress(), task_id="late-sub-1")
            self.assertEqual(res["succeeded_groups"], 0)
            self.assertEqual(res["skipped_groups"], 1)
            self.assertTrue(a.exists() and sub.exists())

            # 扫描后新增字幕再生成预览，预览阶段也必须标记为 REVIEW 暂缓
            b = _touch(inbox / "sub2" / "b.mp4", b"video-b")
            _touch(inbox / "sub2" / "b.nfo", b"<movie><title>B</title></movie>")
            svc.scan_inbox({}, ScanProgress())
            svc.save_inbox_draft({"selected_groups": ["dir::sub2"]})
            _touch(inbox / "sub2" / "b.mkv", b"video-b-dup")
            pv2 = svc.preview_inbox({"view": "dir"})
            self.assertEqual(pv2["planned_video_count"], 0)
            self.assertEqual(pv2["items"][0]["status"], "REVIEW")
            self.assertTrue(b.exists())

    def test_review_large_batch_preview_pagination_and_priority(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            inbox = lib / INBOX
            data_dir = base / "data"

            for n in range(2020):
                _touch(inbox / "clips" / f"sample ({n}).mp4", b"x")
            # 1 个目标重名（rename）+ 2 个冲突（同 stem 共用旁车）
            _touch(inbox / "clips" / "dup_name.mp4", b"new")
            _touch(lib / SOCIAL / UNKNOWN_PLATFORM_DIR / "clips" / "dup_name.mp4", b"old")
            _touch(inbox / "clips" / "shared.mp4", b"s1")
            _touch(inbox / "clips" / "shared.mkv", b"s2")
            _touch(inbox / "clips" / "shared.nfo", b"<shared/>")

            svc = _make_service(lib, data_dir)
            svc.scan_inbox({}, ScanProgress())
            gk = svc.get_inbox_groups(view="dir")["groups"][0]["group_key"]
            svc.save_inbox_draft({
                "selected_groups": [gk],
                "target_choice": {"category": SOCIAL, "mode": "keep_collection", "source": "", "subcategory": "", "folder_name": ""},
            })
            pv = svc.preview_inbox({"view": "dir", "conflict_policy": "rename", "allow_conflicts": False})
            self.assertEqual(pv["total_items"], 2023)
            self.assertEqual(pv["planned_video_count"], 2021)
            self.assertEqual(pv["skipped_video_count"], 2)
            # 优先级排序：REVIEW 冲突项在前，随后 rename 项
            self.assertEqual(pv["items"][0]["status"], "REVIEW")
            self.assertEqual(pv["items"][1]["status"], "REVIEW")
            self.assertTrue(pv["items"][2]["renamed"])

            # 分页拉取全部 2,023 条，无遗漏无重复
            seen_ids = set()
            offset = 0
            while True:
                page = svc.get_inbox_preview_items(pv["preview_id"], offset=offset, limit=250)
                self.assertEqual(page["total"], 2023)
                if not page["items"]:
                    break
                for row in page["items"]:
                    self.assertNotIn(row["item_id"], seen_ids)
                    seen_ids.add(row["item_id"])
                offset += len(page["items"])
                if offset >= page["total"]:
                    break
            self.assertEqual(len(seen_ids), 2023)

            # 状态筛选接口核对
            rev_page = svc.get_inbox_preview_items(pv["preview_id"], status_filter="review")
            self.assertEqual(rev_page["total"], 2)
            ren_page = svc.get_inbox_preview_items(pv["preview_id"], status_filter="renamed")
            self.assertEqual(ren_page["total"], 1)

    def test_review2_override_does_not_bypass_deselect(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            inbox = lib / INBOX
            data_dir = base / "data"

            a = _touch(inbox / "first" / "a.mp4", b"video-a")
            b = _touch(inbox / "second" / "b.mp4", b"video-b")
            svc = _make_service(lib, data_dir)
            svc.scan_inbox({}, ScanProgress())

            svc.save_inbox_draft({"action": "select_group", "group_key": "dir::first", "selected": True})
            a_id = svc.get_inbox_items(group_key="dir::first")["items"][0]["item_id"]
            svc.save_inbox_draft({"item_overrides": {a_id: {"category": ANIMATION, "mode": "keep_collection"}}})
            svc.save_inbox_draft({"action": "select_group", "group_key": "dir::first", "selected": False})
            svc.save_inbox_draft({"action": "select_group", "group_key": "dir::second", "selected": True})

            self.assertEqual(svc.get_inbox_groups()["counts"]["selected"], 1)
            svc.save_inbox_draft({"target_choice": {"category": SOCIAL, "mode": "split_by_account"}})
            pv = svc.preview_inbox({})
            self.assertEqual(pv["planned_video_count"], 1)
            res = svc.execute_inbox({"preview_id": pv["preview_id"]}, ScanProgress(), task_id="ov-deselect-1")
            self.assertEqual(res["moved"], 1)
            self.assertTrue(a.exists())
            self.assertFalse(b.exists())

            # 重新勾选 A 后，上一批已执行完成故需重新确认去向；此前保存的覆盖草稿仍然生效并归入动漫目录
            svc.save_inbox_draft({"action": "select_group", "group_key": "dir::first", "selected": True})
            with self.assertRaises(ValueError):
                svc.preview_inbox({})
            svc.save_inbox_draft({"target_choice": {"category": SOCIAL, "mode": "split_by_account"}})
            pv2 = svc.preview_inbox({})
            self.assertEqual(pv2["planned_video_count"], 1)
            self.assertTrue(pv2["items"][0]["dst_rel"].startswith(f"{ANIMATION}/"))

    def test_review2_after_exclusion_checkbox_unchecks_remaining(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            inbox = lib / INBOX
            data_dir = base / "data"

            _touch(inbox / "first" / "a.mp4", b"video-a")
            _touch(inbox / "first" / "b.mp4", b"video-b")
            svc = _make_service(lib, data_dir)
            svc.scan_inbox({}, ScanProgress())
            gk = svc.get_inbox_groups()["groups"][0]["group_key"]
            svc.save_inbox_draft({"action": "select_group", "group_key": gk, "selected": True})
            items = svc.get_inbox_items(group_key=gk)["items"]
            excl_id = items[0]["item_id"]
            svc.save_inbox_draft({"excluded_items": [excl_id]})

            g = svc.get_inbox_groups()["groups"][0]
            self.assertEqual(g["selectable_count"], 1)
            self.assertEqual(g["selected_count"], 1)
            self.assertTrue(g["selected"])
            self.assertFalse(g["partial_selected"])

            # 点击复选框取消剩余选择 -> selected_count 必须归 0
            svc.save_inbox_draft({"action": "select_group", "group_key": gk, "selected": not g["selected"]})
            g_after_uncheck = svc.get_inbox_groups()["groups"][0]
            self.assertEqual(g_after_uncheck["selected_count"], 0)
            self.assertFalse(g_after_uncheck["selected"])

            # 重新勾选不得把已排除项重新加入 selected_items
            saved = svc.save_inbox_draft({"action": "select_group", "group_key": gk, "selected": True})
            self.assertNotIn(excl_id, saved["draft"]["selected_items"])
            g_rechecked = svc.get_inbox_groups()["groups"][0]
            self.assertEqual(g_rechecked["selected_count"], 1)
            self.assertTrue(g_rechecked["selected"])

            # 暂缓一部时行为一致
            def_id = items[1]["item_id"]
            svc.save_inbox_draft({"excluded_items": [], "deferred_items": [def_id]})
            g_def = svc.get_inbox_groups()["groups"][0]
            self.assertEqual(g_def["selectable_count"], 1)
            self.assertEqual(g_def["selected_count"], 0)
            saved2 = svc.save_inbox_draft({"action": "select_group", "group_key": gk, "selected": True})
            self.assertNotIn(def_id, saved2["draft"]["selected_items"])
            g_def2 = svc.get_inbox_groups()["groups"][0]
            self.assertEqual(g_def2["selected_count"], 1)
            self.assertTrue(g_def2["selected"])

    def test_recheck_replaced_file_clears_stale_draft_and_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            inbox = lib / INBOX
            data_dir = base / "data"

            a = _touch(inbox / "DL" / "001.mp4", b"old")
            b = _touch(inbox / "DL" / "002.mp4", b"untouched")
            svc = _make_service(lib, data_dir)
            svc.scan_inbox({}, ScanProgress())
            a_id = svc.get_inbox_items()["items"][0]["item_id"]
            svc.save_inbox_draft({"action": "select_group", "group_key": "dir::DL", "selected": True})
            svc.save_inbox_draft({"item_overrides": {a_id: {"category": ANIMATION, "mode": "keep_collection"}}})
            svc.save_inbox_draft({"deferred_items": []})  # 推动历史栈包含带 001 覆盖与选择的快照

            # 替换 001.mp4 为新视频；002.mp4 不变
            a.rename(a.with_suffix(".old"))
            _touch(a, b"new video")

            scan = svc.scan_inbox({}, ScanProgress())
            self.assertEqual(scan["stats"]["changed_items"], 1)
            self.assertGreater(scan["stats"]["invalidated_draft_items"], 0)
            counts = svc.get_inbox_groups()["counts"]
            self.assertEqual(counts["selected"], 1)
            self.assertEqual(counts["override"], 0)

            # 撤销草稿也不得复活被替换文件的旧选择或旧覆盖
            svc.save_inbox_draft({"action": "undo"})
            counts_after_undo = svc.get_inbox_groups()["counts"]
            self.assertEqual(counts_after_undo["selected"], 1)
            self.assertEqual(counts_after_undo["override"], 0)

            # 预览与执行仅移动未变的 002.mp4，替换后的 001.mp4 留在 04
            svc.save_inbox_draft({"target_choice": {"category": SOCIAL, "mode": "keep_collection"}})
            pv = svc.preview_inbox({})
            self.assertEqual(pv["planned_video_count"], 1)
            res = svc.execute_inbox({"preview_id": pv["preview_id"]}, ScanProgress(), task_id="replace-1")
            self.assertEqual(res["moved"], 1)
            self.assertTrue(a.exists())
            self.assertFalse(b.exists())
            self.assertFalse((lib / ANIMATION / "DL" / "001.mp4").exists())

            # force_recheck=True 同样会清理已替换文件的旧草稿决定
            b_restored = _touch(inbox / "DL" / "002.mp4", b"untouched-v2")
            svc.scan_inbox({}, ScanProgress())
            b_id = next(it["item_id"] for it in svc.get_inbox_items()["items"] if it["filename"] == "002.mp4")
            svc.save_inbox_draft({"action": "select_group", "group_key": "dir::DL", "selected": True})
            svc.save_inbox_draft({"item_overrides": {b_id: {"category": ANIMATION, "mode": "keep_collection"}}})
            b_restored.unlink()
            _touch(b_restored, b"replaced-for-full-scan")
            svc.scan_inbox({"force_recheck": True}, ScanProgress())
            # 001.mp4 未变仍保留选中，被替换的 002.mp4 已清除选择与覆盖
            after_full = svc.get_inbox_groups()
            self.assertEqual(after_full["counts"]["selected"], 1)
            self.assertEqual(after_full["counts"]["override"], 0)
            self.assertNotIn(b_id, after_full["draft"]["selected_items"])

    def test_audit_identity_vs_source_and_cleanup_and_reused_filename(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "PeachVault"
            inbox = lib / INBOX
            data_dir = base / "data"

            # 1) 同路径替换后不得继承旧作者与旧分类提示，未替换同批文件保留来源
            a = _touch(inbox / "DL" / "001.mp4", b"previous clip")
            keep = _touch(inbox / "DL" / "keep.mp4", b"unchanged clip")
            for p, acc in ((a, "@oldAuthor"), (keep, "@keepAuthor")):
                st = p.stat()
                svc = _make_service(lib, data_dir) if p is a else svc
                svc.task_store.record_archive_metadata(
                    current_path=str(p.resolve()),
                    source_tag="x",
                    source_name=acc,
                    extra_hint="MMD",
                    category=INBOX,
                    dst_dev=str(st.st_dev),
                    dst_ino=str(st.st_ino),
                    dst_size=st.st_size,
                    dst_mtime_ns=st.st_mtime_ns,
                )
            svc.scan_inbox({}, ScanProgress())
            a.rename(a.with_suffix(".old"))
            _touch(a, b"fresh video with no clues")
            svc.scan_inbox({}, ScanProgress())
            by_name = {it["filename"]: it for it in svc.get_inbox_items()["items"]}
            self.assertEqual(by_name["001.mp4"]["accounts"], [])
            self.assertEqual(by_name["001.mp4"]["platform_hint"], "")
            self.assertNotEqual(by_name["001.mp4"]["classifier_category"], ANIMATION)
            self.assertEqual(by_name["keep.mp4"]["accounts"], ["keepAuthor"])
            self.assertEqual(by_name["keep.mp4"]["platform_hint"], "x")

            # 2) 媒体去重清理及回收站恢复同步刷新待整理列表
            dup1 = _touch(inbox / "DEDUP" / "d1.mp4", b"identical-payload")
            dup2 = _touch(inbox / "DEDUP" / "d2.mp4", b"identical-payload")
            svc.scan_inbox({}, ScanProgress())
            self.assertEqual(svc.get_inbox_groups()["counts"]["total"], 4)
            dup_pv = svc.clean_media({"mode": "duplicate"})
            dup_res = svc.clean_media({"mode": "duplicate", "execute": True, "preview_id": dup_pv["preview_id"]})
            self.assertEqual(dup_res["removed"], 1)
            self.assertEqual(svc.get_inbox_groups()["counts"]["total"], 3)
            self.assertFalse(svc.get_inbox_groups()["needs_rescan"])
            self.assertTrue(dup1.exists() or dup2.exists())
            trash_items = svc.get_trash_payload()["items"]
            self.assertEqual(len(trash_items), 1)
            svc.restore_trash(trash_items[0]["id"])
            self.assertEqual(svc.get_inbox_groups()["counts"]["total"], 4)

            # 3) 移动后复用同名文件，撤销草稿不得复活已移走文件的选择或覆盖
            f = _touch(inbox / "REUSE" / "r1.mp4", b"old-r1")
            svc.scan_inbox({}, ScanProgress())
            svc.save_inbox_draft({"action": "select_group", "group_key": "dir::REUSE", "selected": True})
            r_id = next(it["item_id"] for it in svc.get_inbox_items()["items"] if it["filename"] == "r1.mp4")
            svc.save_inbox_draft({"item_overrides": {r_id: {"category": ANIMATION, "mode": "keep_collection"}}})
            svc.save_inbox_draft({"target_choice": {"category": SOCIAL}})
            pv = svc.preview_inbox({})
            self.assertEqual(svc.execute_inbox({"preview_id": pv["preview_id"]}, ScanProgress(), task_id="reuse-1")["moved"], 1)
            _touch(f, b"brand-new-r1-arrived")
            svc.scan_inbox({}, ScanProgress())
            svc.save_inbox_draft({"action": "undo"})
            counts = svc.get_inbox_groups()["counts"]
            self.assertEqual(counts["selected"], 0)
            self.assertEqual(counts["override"], 0)
            with self.assertRaises(ValueError):
                svc.preview_inbox({})
            svc.save_inbox_draft({"target_choice": {"category": SOCIAL, "mode": "keep_collection"}})
            self.assertEqual(svc.preview_inbox({})["planned_video_count"], 0)
            self.assertEqual(svc.preview_inbox({"conflict_policy": "rename"})["planned_video_count"], 0)


if __name__ == "__main__":
    unittest.main()
