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
from module.peach.service import PeachService
from module.peach.transfer import ScanProgress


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

            # 模拟重启/刷新：新建 PeachService 实例，所有视图计数与预览 ID 一致
            svc2 = _make_service(lib, data_dir)
            preview_ids = set()
            for v in VALID_VIEWS:
                gp = svc2.get_inbox_groups(view=v)
                self.assertEqual(gp["counts"]["selected"], 17, f"view={v}")
                self.assertEqual(gp["counts"]["excluded"], 1, f"view={v}")
                pv = svc2.preview_inbox({"view": v})
                self.assertEqual(pv["video_count"], 17, f"view={v}")
                self.assertEqual(pv["companion_count"], 17, f"view={v}")
                self.assertTrue(pv["read_only"])
                self.assertFalse(pv["execution_enabled"])
                preview_ids.add(pv["preview_id"])
            self.assertEqual(len(preview_ids), 1)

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


if __name__ == "__main__":
    unittest.main()
