"""Tests for PeachVault integration in module.organizer."""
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

from module import history_store, organizer
from module.peach import classifier as peach_classifier
from module.peach import service as peach_service
from module.peach.config import PeachConfig
from module.peach.transfer import run_undo


class PeachVaultOrganizerTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = self.temp_dir.name
        self.downloads = os.path.join(self.root, "downloads")
        self.sync_root = os.path.join(self.root, "asmr_library")
        self.peach_root = os.path.join(self.root, "PeachVault")
        self.peach_data_dir = os.path.join(self.root, "peach_data")
        os.makedirs(self.downloads, exist_ok=True)
        os.makedirs(self.sync_root, exist_ok=True)
        os.makedirs(self.peach_root, exist_ok=True)
        os.makedirs(self.peach_data_dir, exist_ok=True)

        self.peach_cfg = PeachConfig(
            enable=True,
            library_root=self.peach_root,
            external_sources_dir=self.downloads,
            data_dir=self.peach_data_dir,
            mounts={
                "/media/PeachVault": self.peach_root,
                "/media/other": self.downloads,
            },
            auto_dislike_seconds=0,
            auto_organize_minutes=0,
            auto_clean_tags_minutes=0,
            maintenance_hours=0,
        )
        self.svc = peach_service.configure(self.peach_cfg)

        self.config = organizer.OrganizeConfig()
        self.config.enable = True
        self.config.sync_root = self.sync_root
        self.config.download_root = self.downloads
        self.config.backup_dir = ".organize_backup"
        self.config.plan_file = os.path.join(self.root, "plan.json")
        self.config.meta_file = os.path.join(self.root, "meta.json")
        self.config.rules_file = os.path.join(self.root, "rules.json")
        self.config.scan_download_root = True
        self.config.scan_library_roots = True
        self.config.auto_learn_aliases = False
        history_store.configure(os.path.join(self.root, "history.db"))
        organizer.configure(self.config)
        organizer.reset()

    def tearDown(self):
        organizer.reset()
        peach_service.reset()
        history_store.close()
        self.temp_dir.cleanup()

    def _touch(self, path, content=b"media-data"):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(content)
        return path

    def _add_peach_rule(self, **overrides):
        raw = {
            "id": "peach_default",
            "name": "PeachVault 直通",
            "kind": "video",
            "layout": "peach_vault",
            "channels": ["PeachChan"],
            "target_root": self.peach_root,
            "peach_source_tag": "tg",
            "peach_clean_names": True,
            "peach_include_images": True,
            "peach_by_author": True,
        }
        raw.update(overrides)
        rule = organizer.normalize_media_rule(raw)
        self.config.media_rules.append(rule)
        return rule

    def test_extensions_and_normalize_media_rule_peach_fields(self):
        self.assertEqual(
            {ext.lstrip(".") for ext in peach_classifier.VIDEO_EXTS},
            organizer.VIDEO_EXTENSIONS,
        )
        self.assertEqual(
            {ext.lstrip(".") for ext in peach_classifier.IMAGE_EXTS},
            organizer.IMAGE_EXTENSIONS,
        )
        self.assertIn("peach_vault", organizer.VALID_RULE_LAYOUTS)

        defaults = organizer.normalize_media_rule(
            {"id": "p1", "name": "P1", "kind": "video", "layout": "peach_vault"}
        )
        self.assertEqual("peach_vault", defaults["layout"])
        self.assertEqual("", defaults["peach_source_tag"])
        self.assertTrue(defaults["peach_clean_names"])
        self.assertTrue(defaults["peach_include_images"])
        self.assertTrue(defaults["peach_by_author"])

        custom = organizer.normalize_media_rule(
            {
                "id": "p2",
                "name": "P2",
                "kind": "video",
                "layout": "peach_vault",
                "channels": ["ChanX"],
                "target_root": self.peach_root,
                "peach_source_tag": '  ../tg:bad*name  ',
                "peach_clean_names": "false",
                "peach_include_images": False,
                "peach_by_author": "0",
            }
        )
        self.assertEqual("tg_bad_name", custom["peach_source_tag"])
        self.assertFalse(custom["peach_clean_names"])
        self.assertFalse(custom["peach_include_images"])
        self.assertFalse(custom["peach_by_author"])

        self.config.media_rules = [custom]
        ctx = organizer._effective_rule_context(self.config, "ChanX", "", "video")
        self.assertEqual("peach_vault", ctx["layout"])
        self.assertEqual("tg_bad_name", ctx["peach_source_tag"])
        self.assertFalse(ctx["peach_clean_names"])
        self.assertFalse(ctx["peach_include_images"])
        self.assertFalse(ctx["peach_by_author"])

    def test_direct_classification_categories_cleaning_and_caption_hint(self):
        self._add_peach_rule(
            id="peach_tg",
            channels=["TG频道"],
            peach_source_tag="tg",
        )
        self._add_peach_rule(
            id="peach_auto",
            channels=["AutoChan"],
            peach_source_tag="",
        )
        self._add_peach_rule(
            id="peach_flat_tg",
            channels=["FlatTG"],
            peach_source_tag="tg",
            peach_by_author=False,
        )
        self._add_peach_rule(
            id="peach_raw",
            channels=["RawChan"],
            peach_source_tag="x",
            peach_clean_names=False,
        )

        # 01: code + ad prefix + date layer stripped
        v01 = self._touch(
            os.path.join(
                self.downloads,
                "TG频道",
                "2026_12",
                "www.example.com@SSIS-123.mp4",
            )
        )
        # 03: animation hint takes priority over source_tag="tg"
        v03 = self._touch(
            os.path.join(self.downloads, "TG频道", "2026-12-25", "Demo_MMD_Show.mp4")
        )
        # 02: platform tag fallback with channel folder
        v02 = self._touch(
            os.path.join(self.downloads, "TG频道", "2026_12", "daily_clip.mp4")
        )
        # 02: by_author=False omits channel folder
        v02_flat = self._touch(
            os.path.join(self.downloads, "FlatTG", "2026_12", "flat_clip.mp4")
        )
        # 04: empty source_tag and no hints -> Inbox review
        v04 = self._touch(
            os.path.join(self.downloads, "AutoChan", "mystery_video.mp4")
        )
        # Caption hint assists classification
        v_cap = self._touch(
            os.path.join(self.downloads, "AutoChan", "unnamed_clip.mp4")
        )
        organizer.enqueue_downloaded_file(v_cap, chat_title="AutoChan", caption="今日分享 ABP-456")
        # MeTube .info.json hint assists classification
        v_info = self._touch(
            os.path.join(self.downloads, "AutoChan", "metube_clip.ts")
        )
        self._touch(
            os.path.join(self.downloads, "AutoChan", "metube_clip.info.json"),
            b'{"title": "Blender 3D animation reel", "channel": "Studio"}',
        )
        # peach_clean_names=False preserves original stem in target
        v_raw = self._touch(
            os.path.join(self.downloads, "RawChan", "www.ad.com@IPX-789.mkv")
        )

        plan = organizer.build_plan(self.config)
        by_src = {entry["source"]: entry for entry in plan["entries"]}

        self.assertEqual("01_可刮削影视", by_src[v01]["peach_category"])
        self.assertEqual("SSIS-123", by_src[v01]["peach_code"])
        self.assertFalse(by_src[v01]["peach_review"])
        self.assertEqual(0.98, by_src[v01]["confidence"])
        self.assertIn("SSIS-123", by_src[v01]["reason"])
        self.assertEqual(
            os.path.join(self.peach_root, "01_可刮削影视", "SSIS-123.mp4"),
            by_src[v01]["target"],
        )

        self.assertEqual("03_动漫_3D", by_src[v03]["peach_category"])
        self.assertEqual(
            os.path.join(self.peach_root, "03_动漫_3D", "TG频道", "Demo_MMD_Show.mp4"),
            by_src[v03]["target"],
        )

        self.assertEqual("02_素人_社媒", by_src[v02]["peach_category"])
        self.assertEqual(
            os.path.join(self.peach_root, "02_素人_社媒", "tg", "TG频道", "daily_clip.mp4"),
            by_src[v02]["target"],
        )

        self.assertEqual("02_素人_社媒", by_src[v02_flat]["peach_category"])
        self.assertEqual(
            os.path.join(self.peach_root, "02_素人_社媒", "tg", "flat_clip.mp4"),
            by_src[v02_flat]["target"],
        )

        self.assertEqual("04_待整理_Inbox", by_src[v04]["peach_category"])
        self.assertTrue(by_src[v04]["peach_review"])
        self.assertEqual(0.5, by_src[v04]["confidence"])

        self.assertEqual("01_可刮削影视", by_src[v_cap]["peach_category"])
        self.assertEqual("ABP-456", by_src[v_cap]["peach_code"])
        self.assertIn("正文/简介", by_src[v_cap]["reason"])

        self.assertEqual("03_动漫_3D", by_src[v_info]["peach_category"])
        self.assertIn("正文/简介", by_src[v_info]["reason"])

        self.assertEqual("01_可刮削影视", by_src[v_raw]["peach_category"])
        self.assertEqual(
            os.path.join(self.peach_root, "01_可刮削影视", "www.ad.com@IPX-789.mkv"),
            by_src[v_raw]["target"],
        )

        self.assertIn("peach", plan["summary"])
        self.assertIn("review", plan["summary"])
        self.assertEqual(8, plan["summary"]["peach"])
        self.assertEqual(1, plan["summary"]["review"])

    def test_companions_images_and_asmr_image_isolation(self):
        self._add_peach_rule(channels=["PeachChan"], peach_include_images=True)
        self._add_peach_rule(
            id="peach_no_img",
            channels=["PeachNoImg"],
            peach_include_images=False,
        )

        # Video + companions (subtitle, poster, nfo.bak) + 1 loose image in channel root
        vid = self._touch(
            os.path.join(self.downloads, "PeachChan", "www.ad.com@MIDV-101.mp4"),
            b"video-bytes",
        )
        srt = self._touch(
            os.path.join(self.downloads, "PeachChan", "www.ad.com@MIDV-101.zh.srt"),
            b"subtitle-bytes",
        )
        poster = self._touch(
            os.path.join(self.downloads, "PeachChan", "www.ad.com@MIDV-101-poster.jpg"),
            b"poster-bytes",
        )
        nfo_bak = self._touch(
            os.path.join(self.downloads, "PeachChan", "www.ad.com@MIDV-101.nfo.bak"),
            b"nfo-bak-bytes",
        )
        loose_img = self._touch(
            os.path.join(self.downloads, "PeachChan", "loose.png"),
            b"loose-png-bytes",
        )
        # 3 unclaimed images inside subfolder -> 套图
        set_imgs = [
            self._touch(
                os.path.join(self.downloads, "PeachChan", "AlbumA", f"p{i}.jpg"),
                f"img-{i}".encode("utf-8"),
            )
            for i in range(3)
        ]

        # Enqueue a companion directly -> must not create standalone entry
        organizer.enqueue_downloaded_file(srt)

        # Disabled images on PeachNoImg
        no_img_pic = self._touch(
            os.path.join(self.downloads, "PeachNoImg", "ignored.jpg"),
            b"skip-me",
        )
        organizer.enqueue_downloaded_file(no_img_pic)

        # ASMR channel image must never enter plan or _pending_sources
        asmr_img = self._touch(
            os.path.join(self.downloads, "ASMRChan", "cover.jpg"),
            b"asmr-img",
        )
        organizer.enqueue_downloaded_file(asmr_img)
        self.assertIsNone(organizer._file_kind(asmr_img))
        self.assertTrue(organizer._is_image_file(asmr_img))
        self.assertNotIn(os.path.abspath(asmr_img), organizer._pending_sources)
        self.assertNotIn(os.path.abspath(no_img_pic), organizer._pending_sources)

        plan = organizer.build_plan(self.config)
        by_src = {entry["source"]: entry for entry in plan["entries"]}

        self.assertIn(vid, by_src)
        self.assertNotIn(srt, by_src)
        self.assertNotIn(poster, by_src)
        self.assertNotIn(nfo_bak, by_src)
        self.assertNotIn(no_img_pic, by_src)
        self.assertNotIn(asmr_img, by_src)

        self.assertEqual(
            sorted([srt, poster, nfo_bak]),
            sorted(by_src[vid]["peach_companions"]),
        )
        self.assertEqual(
            os.path.join(self.peach_root, "01_可刮削影视", "MIDV-101.mp4"),
            by_src[vid]["target"],
        )

        # Loose image -> 99_图片_图集/散图/<channel>/
        self.assertEqual("image", by_src[loose_img]["kind"])
        self.assertEqual("99_图片_图集", by_src[loose_img]["peach_category"])
        self.assertEqual(
            os.path.join(self.peach_root, "99_图片_图集", "散图", "PeachChan", "loose.png"),
            by_src[loose_img]["target"],
        )

        # Image preview works for kind=="image"
        thumb = organizer.get_entry_thumbnail(by_src[loose_img]["id"], config=self.config)
        self.assertEqual((b"loose-png-bytes", "image/png"), thumb)

        # Image set (>=3 in subfolder) -> 99_图片_图集/套图/<channel>/AlbumA/
        for img_path in set_imgs:
            self.assertEqual("image", by_src[img_path]["kind"])
            self.assertEqual(
                os.path.join(
                    self.peach_root,
                    "99_图片_图集",
                    "套图",
                    "PeachChan",
                    "AlbumA",
                    os.path.basename(img_path),
                ),
                by_src[img_path]["target"],
            )

    def test_strict_isolation_from_asmr_author_index_and_rescans(self):
        self._add_peach_rule(channels=["PeachChan"])
        for cat in organizer.PEACH_VAULT_CATEGORIES:
            self._touch(os.path.join(self.peach_root, cat, "already_in_peach.mp4"))
        # Also create Peach category names directly inside sync_root/mp4 as defense-in-depth test
        for cat in organizer.PEACH_VAULT_CATEGORIES:
            os.makedirs(os.path.join(self.sync_root, "mp4", cat), exist_ok=True)
        # Create a real ASMR author
        os.makedirs(os.path.join(self.sync_root, "mp3", "Alice"), exist_ok=True)

        # _all_target_roots preserves PeachVault for mount health, excludes it for ASMR scans
        self.assertIn(self.peach_root, organizer._all_target_roots(self.config, include_peach=True))
        self.assertNotIn(self.peach_root, organizer._all_target_roots(self.config, include_peach=False))

        # Shared root (also used by sync_root) is retained even with include_peach=False
        self.assertIn(self.sync_root, organizer._all_target_roots(self.config, include_peach=False))

        # _target_root_sub_dirs returns [] for peach-only root
        self.assertEqual([], organizer._target_root_sub_dirs(self.config, self.peach_root))

        # PeachVault categories never enter author index, known_authors, or trusted authors
        asmr_idx = organizer._build_author_index(self.config)
        self.assertIn("alice", asmr_idx.canonical)
        for cat in organizer.PEACH_VAULT_CATEGORIES:
            self.assertNotIn(cat.casefold(), asmr_idx.canonical)

        peach_idx = organizer._build_author_index(
            self.config,
            target_root=self.peach_root,
            sub_dirs=organizer._target_root_sub_dirs(self.config, self.peach_root),
        )
        self.assertEqual({}, peach_idx.canonical)

        known = organizer._known_authors(self.config, [])
        trusted = organizer._trusted_canonical_authors(self.config)
        for cat in organizer.PEACH_VAULT_CATEGORIES:
            self.assertNotIn(cat, known)
            self.assertNotIn(cat.casefold(), trusted)

        # Point extra_scan_dirs at PeachVault -> must never scan inside it
        self.config.extra_scan_dirs = [self.peach_root]
        self._touch(os.path.join(self.peach_root, "loose_inside_vault.mp4"))
        sources = [p for p, _ in organizer._iter_plan_sources(self.config)]
        self.assertFalse(any(p.startswith(self.peach_root) for p in sources))

    def test_hardlink_fast_move_undo_index_and_stale_flags(self):
        self._add_peach_rule(channels=["PeachChan"], peach_source_tag="tg")
        vid = self._touch(
            os.path.join(self.downloads, "PeachChan", "2026_12", "www.ad.com@STARS-555.mp4"),
            b"big-video-payload",
        )
        srt = self._touch(
            os.path.join(self.downloads, "PeachChan", "2026_12", "www.ad.com@STARS-555.srt"),
            b"sub-payload",
        )
        poster = self._touch(
            os.path.join(self.downloads, "PeachChan", "2026_12", "www.ad.com@STARS-555-poster.jpg"),
            b"poster-payload",
        )
        info = self._touch(
            os.path.join(self.downloads, "PeachChan", "2026_12", "www.ad.com@STARS-555.info.json"),
            b'{"title": "test"}',
        )

        orig_inode = os.stat(vid).st_ino
        plan = organizer.build_plan(self.config)
        self.assertEqual(1, len(plan["entries"]))
        entry_id = plan["entries"][0]["id"]

        with mock.patch.object(self.svc.file_index, "record_move") as mock_record_move, mock.patch.object(
            self.svc.task_store, "mark_stale"
        ) as mock_mark_stale:
            exec_res = organizer.execute_plan(self.config, entry_ids=[entry_id])

        self.assertTrue(exec_res["ok"])
        done_entry = exec_res["results"][0]
        self.assertEqual("done", done_entry["status"])

        dst_vid = os.path.join(self.peach_root, "01_可刮削影视", "STARS-555.mp4")
        dst_srt = os.path.join(self.peach_root, "01_可刮削影视", "STARS-555.srt")
        dst_poster = os.path.join(self.peach_root, "01_可刮削影视", "STARS-555-poster.jpg")

        self.assertFalse(os.path.exists(vid))
        self.assertFalse(os.path.exists(srt))
        self.assertFalse(os.path.exists(poster))
        self.assertFalse(os.path.exists(info))
        self.assertTrue(os.path.isfile(dst_vid))
        self.assertTrue(os.path.isfile(dst_srt))
        self.assertTrue(os.path.isfile(dst_poster))
        # Same inode confirms hardlink instant move without copying
        self.assertEqual(orig_inode, os.stat(dst_vid).st_ino)

        # No .organize_backup directory created for peach_vault-only batch
        self.assertFalse(os.path.exists(os.path.join(self.sync_root, ".organize_backup")))

        # Undo log written in svc.config.data_dir and rolls back video + companions
        undo_log = Path(done_entry["backup"])
        self.assertEqual(Path(self.peach_data_dir).resolve(), undo_log.parent.resolve())
        self.assertTrue(undo_log.name.startswith("undo_log_"))
        self.assertTrue(undo_log.is_file())

        # file_index.record_move and task_store.mark_stale invoked
        self.assertEqual(3, mock_record_move.call_count)
        mock_record_move.assert_any_call(Path(vid), Path(dst_vid))
        mock_mark_stale.assert_called_with(["cleanup:duplicate", "clean-tags", "maintenance"])

        # History recorded with Peach category
        history = history_store.query_organize_history()
        self.assertEqual(1, history["total"])
        self.assertEqual("01_可刮削影视", history["items"][0]["author"])

        # Rollback via run_undo restores video + companions to exact original paths
        restored, failed, errors = run_undo(
            undo_log,
            Path(self.downloads),
            Path(self.peach_root),
        )
        self.assertEqual(3, restored)
        self.assertEqual(0, failed, errors)
        self.assertTrue(os.path.isfile(vid))
        self.assertTrue(os.path.isfile(srt))
        self.assertTrue(os.path.isfile(poster))
        self.assertFalse(os.path.exists(dst_vid))

    def test_conflict_policies_skip_rename_and_dedupe_trash(self):
        self._add_peach_rule(channels=["PeachChan"], peach_source_tag="tg")
        existing = self._touch(
            os.path.join(self.peach_root, "01_可刮削影视", "MIDE-111.mp4"),
            b"existing-content",
        )
        vid_diff = self._touch(
            os.path.join(self.downloads, "PeachChan", "MIDE-111.mp4"),
            b"different-content",
        )
        srt_diff = self._touch(
            os.path.join(self.downloads, "PeachChan", "MIDE-111.srt"),
            b"srt-content",
        )

        # Skip keeps both untouched
        plan = organizer.build_plan(self.config)
        entry_id = plan["entries"][0]["id"]
        self.assertTrue(plan["entries"][0]["conflict"])
        res_skip = organizer.execute_plan(self.config, [entry_id], conflict_policy="skip")
        self.assertEqual("skipped", res_skip["results"][0]["status"])
        self.assertTrue(os.path.isfile(vid_diff))

        # Rename moves to unique filename and renames companion to match
        organizer.reset()
        plan = organizer.build_plan(self.config)
        entry_id = plan["entries"][0]["id"]
        res_rename = organizer.execute_plan(self.config, [entry_id], conflict_policy="rename")
        self.assertEqual("done", res_rename["results"][0]["status"])
        renamed_vid = res_rename["results"][0]["target"]
        self.assertTrue(renamed_vid.endswith("MIDE-111 (1).mp4"))
        self.assertTrue(os.path.isfile(renamed_vid))
        self.assertTrue(
            os.path.isfile(os.path.join(self.peach_root, "01_可刮削影视", "MIDE-111 (1).srt"))
        )
        self.assertTrue(os.path.isfile(existing))
        self.assertFalse(os.path.exists(srt_diff))

        # Dedupe identical file moves source into Peach 7-day trash
        vid_dup = self._touch(
            os.path.join(self.downloads, "PeachChan", "MIDE-111.mp4"),
            b"existing-content",
        )
        organizer.reset()
        plan = organizer.build_plan(self.config)
        entry_id = plan["entries"][0]["id"]
        self.assertTrue(plan["entries"][0]["duplicate"])
        res_dup = organizer.execute_plan(self.config, [entry_id], conflict_policy="dedupe")
        self.assertEqual("done", res_dup["results"][0]["status"])
        self.assertFalse(os.path.exists(vid_dup))
        trash_items = self.svc.cleanup.trash()
        self.assertEqual(1, len(trash_items))
        self.assertEqual(os.path.abspath(vid_dup), os.path.abspath(trash_items[0]["original"]))

        # Outside mounts: drop_source falls back to _backup_file + os.remove
        outside_dir = os.path.join(self.root, "outside_dl")
        outside_vid = self._touch(
            os.path.join(outside_dir, "PeachChan", "MIDE-111.mp4"),
            b"outside-content",
        )
        self.config.extra_scan_dirs = [outside_dir]
        organizer.reset()
        plan = organizer.build_plan(self.config)
        out_entry = next(e for e in plan["entries"] if e["source"] == outside_vid)
        res_out = organizer.execute_plan(
            self.config, [out_entry["id"]], conflict_policy="drop_source"
        )
        self.assertEqual("done", res_out["results"][0]["status"])
        self.assertFalse(os.path.exists(outside_vid))
        self.assertTrue(os.path.isfile(res_out["results"][0]["backup"]))

    def test_main_video_failure_skips_companions(self):
        self._add_peach_rule(channels=["PeachChan"], peach_source_tag="tg")
        vid = self._touch(
            os.path.join(self.downloads, "PeachChan", "JUFE-222.mp4"),
            b"vid-bytes",
        )
        srt = self._touch(
            os.path.join(self.downloads, "PeachChan", "JUFE-222.srt"),
            b"srt-bytes",
        )
        plan = organizer.build_plan(self.config)
        entry_id = plan["entries"][0]["id"]

        with mock.patch(
            "module.peach.transfer.move_exclusive",
            side_effect=OSError("disk error"),
        ) as mock_move:
            exec_res = organizer.execute_plan(self.config, [entry_id])

        self.assertFalse(exec_res["ok"])
        self.assertEqual("failed", exec_res["results"][0]["status"])
        self.assertEqual(1, mock_move.call_count)
        self.assertTrue(os.path.isfile(vid))
        self.assertTrue(os.path.isfile(srt))

    def test_update_entry_peach_category_and_auto_organize_selection(self):
        self._add_peach_rule(channels=["AutoChan"], peach_source_tag="")
        self._add_peach_rule(channels=["TGChan"], peach_source_tag="tg")

        v_inbox = self._touch(os.path.join(self.downloads, "AutoChan", "www.ad.com@mystery.mp4"))
        v_multi = self._touch(
            os.path.join(self.downloads, "AutoChan", "ABC-123_DEF-456.mp4")
        )
        v_01 = self._touch(os.path.join(self.downloads, "AutoChan", "IPX-100.mp4"))
        v_02 = self._touch(os.path.join(self.downloads, "TGChan", "vlog_day.mp4"))
        v_03 = self._touch(os.path.join(self.downloads, "TGChan", "cool_mmd.mp4"))
        v_99 = self._touch(os.path.join(self.downloads, "TGChan", "snap.jpg"))

        plan = organizer.build_plan(self.config)
        by_src = {e["source"]: e for e in plan["entries"]}

        selected = set(organizer.select_auto_organize_entry_ids(plan, self.config))
        self.assertIn(by_src[v_01]["id"], selected)
        self.assertIn(by_src[v_02]["id"], selected)
        self.assertIn(by_src[v_03]["id"], selected)
        self.assertIn(by_src[v_99]["id"], selected)
        self.assertNotIn(by_src[v_inbox]["id"], selected)
        self.assertNotIn(by_src[v_multi]["id"], selected)

        # Invalid category rejected
        bad = organizer.update_entry_peach_category(by_src[v_inbox]["id"], "invalid_cat", config=self.config)
        self.assertFalse(bad["ok"])

        # Manual override moves cleaned filename to selected category and clears review
        upd = organizer.update_entry_peach_category(
            by_src[v_inbox]["id"], "03_动漫_3D", config=self.config
        )
        self.assertTrue(upd["ok"])
        updated_entry = upd["entry"]
        self.assertEqual("03_动漫_3D", updated_entry["peach_category"])
        self.assertFalse(updated_entry["peach_review"])
        self.assertEqual(1.0, updated_entry["confidence"])
        self.assertEqual("手动指定 Peach 分类：03_动漫_3D", updated_entry["reason"])
        self.assertEqual(
            os.path.join(self.peach_root, "03_动漫_3D", "AutoChan", "mystery.mp4"),
            updated_entry["target"],
        )
        self.assertIn(
            updated_entry["id"],
            organizer.select_auto_organize_entry_ids(upd["plan"], self.config),
        )

        # Manual override to 04_待整理_Inbox is still blocked from auto-organize
        upd_inbox = organizer.update_entry_peach_category(
            updated_entry["id"], "04_待整理_Inbox", config=self.config
        )
        self.assertTrue(upd_inbox["ok"])
        self.assertNotIn(
            upd_inbox["entry"]["id"],
            organizer.select_auto_organize_entry_ids(upd_inbox["plan"], self.config),
        )

    def test_asmr_by_author_backward_compatibility(self):
        self._add_peach_rule(channels=["PeachChan"])
        song = self._touch(os.path.join(self.downloads, "ASMRChan", "song.mp3"), b"asmr-audio")
        peach_vid = self._touch(os.path.join(self.downloads, "PeachChan", "SSIS-999.mp4"), b"vid")

        with mock.patch.object(
            organizer, "_read_audio_tags", return_value={"artist": "Alice"}
        ), mock.patch.object(
            organizer, "_write_audio_tags", return_value=(True, "")
        ), mock.patch.object(
            organizer, "_verify_audio", return_value=(True, "")
        ):
            plan = organizer.build_plan(self.config)

            by_src = {e["source"]: e for e in plan["entries"]}
            self.assertEqual("by_author", by_src[song]["rule_layout"])
            self.assertEqual("Alice", by_src[song]["author"])
            self.assertEqual(
                os.path.join(self.sync_root, "mp3", "Alice", "song.mp3"),
                by_src[song]["target"],
            )
            self.assertEqual("peach_vault", by_src[peach_vid]["rule_layout"])

            exec_res = organizer.execute_plan(self.config, [by_src[song]["id"]])
            self.assertTrue(exec_res["ok"])
        self.assertTrue(os.path.isfile(os.path.join(self.sync_root, "mp3", "Alice", "song.mp3")))
        self.assertTrue(os.path.isdir(os.path.join(self.sync_root, ".organize_backup")))

    # ==================== 审核问题针对性回归测试 ====================

    def test_remote_mount_mode_never_misclassifies_peach_same_size_videos_as_duplicates(self):
        self._add_peach_rule(channels=["PeachChan"], peach_source_tag="tg")
        # remote_mount_mode 需要 ASMR sync_root 存在媒体子目录以通过挂载哨兵检查
        os.makedirs(os.path.join(self.sync_root, "mp3"), exist_ok=True)
        self.config.remote_mount_mode = True
        self.config.conflict_policy = "rename"
        organizer.configure(self.config)

        src = self._touch(os.path.join(self.downloads, "PeachChan", "same.mp4"), b"AAAA")
        existing = self._touch(
            os.path.join(self.peach_root, "02_素人_社媒", "tg", "PeachChan", "same.mp4"),
            b"BBBB",
        )
        plan = organizer.build_plan(self.config)
        entry = next(e for e in plan["entries"] if e["source"] == src)
        self.assertTrue(entry["conflict"])
        self.assertFalse(entry["duplicate"])

        exec_res = organizer.execute_plan(self.config, [entry["id"]], conflict_policy="rename")
        self.assertTrue(exec_res["ok"], exec_res["message"])
        self.assertTrue(os.path.isfile(existing))
        self.assertEqual(b"BBBB", open(existing, "rb").read())
        renamed_dst = exec_res["results"][0]["target"]
        self.assertNotEqual(existing, renamed_dst)
        self.assertTrue(os.path.isfile(renamed_dst))
        self.assertEqual(b"AAAA", open(renamed_dst, "rb").read())

    def test_rollback_allows_tg_x_metube_downloads_when_external_source_is_other(self):
        other_dir = os.path.join(self.root, "other")
        os.makedirs(other_dir, exist_ok=True)
        peach_cfg = PeachConfig(
            enable=True,
            library_root=self.peach_root,
            external_sources_dir=other_dir,
            data_dir=self.peach_data_dir,
        )
        svc = peach_service.get_service()
        svc.configure(peach_cfg)
        svc.register_extra_source_roots_provider(lambda: [self.downloads])
        svc.startup()

        self._add_peach_rule(channels=["TGChan"], peach_source_tag="tg")
        vid = self._touch(os.path.join(self.downloads, "TGChan", "clip.mp4"), b"tg-video-bytes")
        plan = organizer.build_plan(self.config)
        exec_res = organizer.execute_plan(self.config)
        self.assertTrue(exec_res["ok"])
        self.assertFalse(os.path.exists(vid))
        log_name = os.path.basename(exec_res["results"][0]["backup"])

        rb = svc.run_undo_log(log_name)
        self.assertEqual(1, rb["restored"])
        self.assertEqual(0, rb["failed"], rb["errors"])
        self.assertTrue(os.path.isfile(vid))

        # 拒绝越界目录的伪造回滚记录
        evil_src = os.path.join(self.root, "outside", "evil.mp4")
        archived = self._touch(os.path.join(self.peach_root, "02_素人_社媒", "tg", "TGChan", "evil.mp4"), b"x")
        evil_log = os.path.join(self.peach_data_dir, "undo_log_evil.csv")
        with open(evil_log, "w", encoding="utf-8", newline="") as fh:
            fh.write("current_path,original_path\n")
            fh.write(f"{archived},{evil_src}\n")
        evil_rb = svc.run_undo_log("undo_log_evil.csv")
        self.assertEqual(0, evil_rb["restored"])
        self.assertEqual(1, evil_rb["failed"])

    def test_direct_peach_move_keeps_journal_on_undo_log_failure_and_blocks_swapped_source(self):
        self._add_peach_rule(channels=["PeachChan"], peach_source_tag="tg")
        svc = peach_service.get_service()

        # 1. 预览后源文件被替换，执行必须拦截
        swapped = self._touch(os.path.join(self.downloads, "PeachChan", "swap.mp4"), b"original")
        plan = organizer.build_plan(self.config)
        entry = next(e for e in plan["entries"] if e["source"] == swapped)
        with open(swapped, "wb") as fh:
            fh.write(b"replaced-with-different-length")
        res_swap = organizer.execute_plan(self.config, [entry["id"]])
        self.assertFalse(res_swap["ok"])
        self.assertEqual("failed", res_swap["results"][0]["status"])
        self.assertTrue(os.path.isfile(swapped))
        self.assertFalse(os.path.exists(entry["target"]))

        # 2. 移动后写入 CSV 回滚日志失败，move_journal 保留 published 且可被 reconcile 补齐恢复
        vid = self._touch(os.path.join(self.downloads, "PeachChan", "tx.mp4"), b"tx-payload")
        plan2 = organizer.build_plan(self.config)
        entry2 = next(e for e in plan2["entries"] if e["source"] == vid)
        with mock.patch(
            "module.peach.transfer.append_undo_row_dedup",
            side_effect=OSError("simulated disk full"),
        ):
            res_tx = organizer.execute_plan(self.config, [entry2["id"]])
        self.assertFalse(res_tx["ok"])
        self.assertTrue(os.path.isfile(entry2["target"]))
        incomplete = svc.task_store.list_incomplete_journal()
        self.assertTrue(any(r["dst"] == entry2["target"] and r["stage"] == "published" for r in incomplete))

        from module.peach.transfer import reconcile_interrupted_moves
        rec = reconcile_interrupted_moves(svc.task_store, svc.file_index)
        self.assertEqual(1, rec["committed"])
        tx_undo = res_tx["results"][0]["backup"]
        self.assertTrue(os.path.isfile(tx_undo))
        rb = svc.run_undo_log(os.path.basename(tx_undo))
        self.assertEqual(1, rb["restored"])
        self.assertTrue(os.path.isfile(vid))

    def test_same_second_batches_generate_distinct_undo_logs(self):
        self._add_peach_rule(channels=["PeachChan"], peach_source_tag="tg")
        v1 = self._touch(os.path.join(self.downloads, "PeachChan", "one.mp4"), b"111")
        v2 = self._touch(os.path.join(self.downloads, "PeachChan", "two.mp4"), b"222")
        plan = organizer.build_plan(self.config)
        by_src = {e["source"]: e for e in plan["entries"]}

        with mock.patch("module.organizer.time.strftime", return_value="20261226-120000"):
            r1 = organizer.execute_plan(self.config, [by_src[v1]["id"]])
            r2 = organizer.execute_plan(self.config, [by_src[v2]["id"]])
        log1 = r1["results"][0]["backup"]
        log2 = r2["results"][0]["backup"]
        self.assertNotEqual(log1, log2)
        self.assertTrue(os.path.isfile(log1) and os.path.isfile(log2))

        svc = peach_service.get_service()
        rb1 = svc.run_undo_log(os.path.basename(log1))
        self.assertEqual(1, rb1["restored"])
        self.assertTrue(os.path.isfile(v1))
        self.assertFalse(os.path.isfile(v2))

    def test_companion_failure_surfaces_failed_status(self):
        self._add_peach_rule(channels=["PeachChan"], peach_source_tag="tg")
        vid = self._touch(os.path.join(self.downloads, "PeachChan", "movie.mp4"), b"movie")
        srt = self._touch(os.path.join(self.downloads, "PeachChan", "movie.zh.srt"), b"subs")
        plan = organizer.build_plan(self.config)
        entry = next(e for e in plan["entries"] if e["source"] == vid)
        self.assertIn(srt, entry["peach_companions"])

        # 执行前删除配套文件模拟缺失失败
        os.unlink(srt)
        res = organizer.execute_plan(self.config, [entry["id"]])
        self.assertFalse(res["ok"])
        self.assertEqual("failed", res["results"][0]["status"])
        self.assertIn("配套文件失败", res["results"][0]["message"])
        # 主视频已安全移入并有回滚日志
        self.assertTrue(os.path.isfile(res["results"][0]["target"]))
        self.assertTrue(os.path.isfile(res["results"][0]["backup"]))

    def test_hot_reconfigure_blocks_structural_change_during_running_task(self):
        import copy

        svc = peach_service.get_service()
        svc.task_lock.acquire()
        try:
            # 非结构化字段变更（如 peach_url）允许热更新且不打断任务
            same_paths = copy.deepcopy(svc.config)
            same_paths.peach_url = "http://127.0.0.1:8901"
            svc.configure(same_paths)
            svc.ensure_initialized()

            # 变更 library_root 等结构化路径必须拒绝
            changed_paths = copy.deepcopy(svc.config)
            changed_paths.library_root = os.path.join(self.root, "other_vault")
            with self.assertRaises(RuntimeError):
                svc.configure(changed_paths)
        finally:
            svc.task_lock.release()

    def test_caption_mmd_beats_tg_channel_and_x_uses_author_subdir(self):
        self._add_peach_rule(channels=["tg-news"], peach_source_tag="tg")
        self.config.media_rules.append({
            "id": "peach_x_rule",
            "name": "Peach X",
            "kind": "video",
            "layout": "peach_vault",
            "target_root": self.peach_root,
            "peach_source_tag": "x",
            "peach_clean_names": True,
            "peach_include_images": True,
            "peach_by_author": True,
            "channels": ["x-likes"],
        })
        organizer.configure(self.config)

        tg_clip = self._touch(os.path.join(self.downloads, "tg-news", "clip.mp4"), b"tg-mmd")
        organizer.enqueue_downloaded_file(tg_clip, "tg-news", caption="#MMD 渲染测试")

        x_clip = self._touch(
            os.path.join(self.downloads, "x-likes", "20261226_sampleAuthor_demo_1999999999999999999_1.mp4"),
            b"x-vid",
        )
        organizer.enqueue_downloaded_file(x_clip, "@sampleAuthor", caption="日常分享")

        plan = organizer.build_plan(self.config)
        by_src = {e["source"]: e for e in plan["entries"]}

        self.assertEqual("03_动漫_3D", by_src[tg_clip]["peach_category"])
        self.assertFalse(by_src[tg_clip]["peach_review"])

        self.assertEqual("02_素人_社媒", by_src[x_clip]["peach_category"])
        self.assertEqual(
            os.path.join(
                self.peach_root,
                "02_素人_社媒",
                "x",
                "@sampleAuthor",
                "20261226_sampleAuthor_demo_1999999999999999999_1.mp4",
            ),
            by_src[x_clip]["target"],
        )

        # update_entry_peach_category 也保持 @sampleAuthor 子目录
        upd = organizer.update_entry_peach_category(
            by_src[x_clip]["id"], "03_动漫_3D", config=self.config
        )
        self.assertTrue(upd["ok"])
        self.assertEqual(
            os.path.join(
                self.peach_root,
                "03_动漫_3D",
                "@sampleAuthor",
                "20261226_sampleAuthor_demo_1999999999999999999_1.mp4",
            ),
            upd["entry"]["target"],
        )

    # ==================== 第二轮审核（a0c06b0）回归测试 ====================

    def test_old_undo_log_cannot_move_replacement_file_or_replay(self):
        self._add_peach_rule(channels=["PeachChan"], peach_source_tag="tg")
        svc = peach_service.get_service()
        orig = os.path.join(self.downloads, "PeachChan", "same_name.mp4")

        # 1. 视频 A 入库并回滚
        self._touch(orig, b"video-A-original")
        organizer.build_plan(self.config)
        res_a = organizer.execute_plan(self.config)
        self.assertTrue(res_a["ok"])
        dst = res_a["results"][0]["target"]
        log1_name = os.path.basename(res_a["results"][0]["backup"])

        rb1 = svc.run_undo_log(log1_name)
        self.assertEqual(1, rb1["restored"])
        self.assertEqual(0, rb1["failed"])
        self.assertEqual(b"video-A-original", open(orig, "rb").read())

        # 2. 原路径换入同名但内容不同的视频 B 并再次入库
        os.unlink(orig)
        self._touch(orig, b"video-B-replacement-different-content")
        organizer.build_plan(self.config)
        res_b = organizer.execute_plan(self.config)
        self.assertTrue(res_b["ok"])
        self.assertEqual(dst, res_b["results"][0]["target"])

        # 3. 再次执行第一次的回滚日志 -> 必须拒绝，视频 B 留在媒体库
        rb1_again = svc.run_undo_log(log1_name)
        self.assertEqual(0, rb1_again["restored"])
        self.assertGreaterEqual(rb1_again["failed"], 1)
        self.assertTrue(rb1_again.get("already_undone"))
        self.assertTrue(os.path.isfile(dst))
        self.assertEqual(b"video-B-replacement-different-content", open(dst, "rb").read())

        # 4. 即使删除 .state.json 状态文件，文件身份校验仍必须拒绝移出视频 B
        state_file = os.path.join(self.peach_data_dir, f"{log1_name}.state.json")
        self.assertTrue(os.path.isfile(state_file))
        os.unlink(state_file)
        rb1_identity = svc.run_undo_log(log1_name)
        self.assertEqual(0, rb1_identity["restored"])
        self.assertEqual(1, rb1_identity["failed"])
        self.assertTrue(os.path.isfile(dst))
        self.assertEqual(b"video-B-replacement-different-content", open(dst, "rb").read())

    def test_archive_review_preserves_caption_code_and_manual_override(self):
        from module.peach.transfer import ScanProgress, review_archived_codes

        self._add_peach_rule(channels=["tg-news"], peach_source_tag="tg")
        svc = peach_service.get_service()

        clip = self._touch(os.path.join(self.downloads, "tg-news", "clip.mp4"), b"ssis-clip")
        organizer.enqueue_downloaded_file(clip, "tg-news", caption="SSIS-123")

        manual = self._touch(os.path.join(self.downloads, "tg-news", "manual_clip.mp4"), b"manual-clip")
        organizer.enqueue_downloaded_file(manual, "tg-news", caption="普通日常")

        plan = organizer.build_plan(self.config)
        by_src = {e["source"]: e for e in plan["entries"]}
        self.assertEqual("01_可刮削影视", by_src[clip]["peach_category"])

        upd = organizer.update_entry_peach_category(
            by_src[manual]["id"], "03_动漫_3D", config=self.config
        )
        self.assertTrue(upd["ok"])

        exec_res = organizer.execute_plan(self.config)
        self.assertTrue(exec_res["ok"])

        # 归档复核必须保留原始正文与人工修正结果，不得推翻回 04_待整理_Inbox 或 02_素人_社媒
        review_plans = review_archived_codes(
            Path(self.peach_data_dir),
            Path(self.downloads),
            Path(self.peach_root),
            ScanProgress(),
            task_store=svc.task_store,
        )
        self.assertEqual([], review_plans)

    def test_multi_code_caption_routes_to_inbox_review(self):
        self._add_peach_rule(channels=["tg-news"], peach_source_tag="tg")
        clip = self._touch(os.path.join(self.downloads, "tg-news", "clip.mp4"), b"multi")
        organizer.enqueue_downloaded_file(clip, "tg-news", caption="SSIS-123 ABP-888")

        plan = organizer.build_plan(self.config)
        entry = next(e for e in plan["entries"] if e["source"] == clip)
        self.assertEqual("04_待整理_Inbox", entry["peach_category"])
        self.assertTrue(entry["peach_review"])

    def test_companion_nfo_conflict_renames_whole_video_group(self):
        self._add_peach_rule(channels=["PeachChan"], peach_source_tag="tg")
        scrap_dir = os.path.join(self.peach_root, "01_可刮削影视")
        old_nfo = self._touch(os.path.join(scrap_dir, "SSIS-123.nfo"), b"<old/>")

        # 场景 1：仅目标 NFO 已存在，视频与新 NFO 必须作为一个组整体顺延为 SSIS-123_1.*
        vid = self._touch(os.path.join(self.downloads, "PeachChan", "SSIS-123.mp4"), b"new-video")
        new_nfo = self._touch(os.path.join(self.downloads, "PeachChan", "SSIS-123.nfo"), b"<new/>")
        plan = organizer.build_plan(self.config)
        entry = next(e for e in plan["entries"] if e["source"] == vid)
        self.assertEqual(os.path.join(scrap_dir, "SSIS-123_1.mp4"), entry["target"])
        self.assertEqual(
            os.path.join(scrap_dir, "SSIS-123_1.nfo"),
            entry["peach_companion_targets"][new_nfo],
        )

        exec_res = organizer.execute_plan(self.config, [entry["id"]])
        self.assertTrue(exec_res["ok"], exec_res["message"])
        self.assertEqual(b"<old/>", open(old_nfo, "rb").read())
        self.assertFalse(os.path.exists(os.path.join(scrap_dir, "SSIS-123.mp4")))
        self.assertEqual(b"new-video", open(os.path.join(scrap_dir, "SSIS-123_1.mp4"), "rb").read())
        self.assertEqual(b"<new/>", open(os.path.join(scrap_dir, "SSIS-123_1.nfo"), "rb").read())

        # 场景 2：主视频与 NFO 都已存在且内容不同，policy='rename' 时也必须成组重命名
        old_vid = self._touch(os.path.join(scrap_dir, "SSIS-123.mp4"), b"old-video")
        vid2 = self._touch(os.path.join(self.downloads, "PeachChan", "SSIS-123.mp4"), b"third-video")
        nfo2 = self._touch(os.path.join(self.downloads, "PeachChan", "SSIS-123.nfo"), b"<third/>")
        plan2 = organizer.build_plan(self.config)
        entry2 = next(e for e in plan2["entries"] if e["source"] == vid2)
        res2 = organizer.execute_plan(self.config, [entry2["id"]], conflict_policy="rename")
        self.assertTrue(res2["ok"], res2["message"])
        self.assertEqual(b"old-video", open(old_vid, "rb").read())
        self.assertEqual(b"<old/>", open(old_nfo, "rb").read())
        self.assertEqual(b"third-video", open(os.path.join(scrap_dir, "SSIS-123 (1).mp4"), "rb").read())
        self.assertEqual(b"<third/>", open(os.path.join(scrap_dir, "SSIS-123 (1).nfo"), "rb").read())

    def test_x_archive_by_author_toggle_controls_author_subdir(self):
        from module import x_likes

        self.config.media_rules.append({
            "id": "peach_x_rule",
            "name": "Peach X",
            "kind": "video",
            "layout": "peach_vault",
            "target_root": self.peach_root,
            "peach_source_tag": "x",
            "peach_clean_names": True,
            "peach_include_images": True,
            "peach_by_author": True,
            "channels": ["x-likes"],
        })
        organizer.configure(self.config)
        x_clip = self._touch(
            os.path.join(self.downloads, "x-likes", "20261226_sampleAuthor_demo_1999999999999999999_1.mp4"),
            b"x-vid",
        )
        organizer.enqueue_downloaded_file(x_clip, "@sampleAuthor", caption="日常分享")

        old_cfg = x_likes.get_config()
        try:
            off_cfg = x_likes.XLikesConfig()
            off_cfg.archive_by_author = False
            x_likes.configure(off_cfg)
            plan_off = organizer.build_plan(self.config)
            e_off = next(e for e in plan_off["entries"] if e["source"] == x_clip)
            self.assertEqual(
                os.path.join(
                    self.peach_root,
                    "02_素人_社媒",
                    "x",
                    "20261226_sampleAuthor_demo_1999999999999999999_1.mp4",
                ),
                e_off["target"],
            )

            on_cfg = x_likes.XLikesConfig()
            on_cfg.archive_by_author = True
            x_likes.configure(on_cfg)
            plan_on = organizer.build_plan(self.config)
            e_on = next(e for e in plan_on["entries"] if e["source"] == x_clip)
            self.assertEqual(
                os.path.join(
                    self.peach_root,
                    "02_素人_社媒",
                    "x",
                    "@sampleAuthor",
                    "20261226_sampleAuthor_demo_1999999999999999999_1.mp4",
                ),
                e_on["target"],
            )
        finally:
            x_likes.configure(old_cfg)

    def test_recommended_config_archives_duplicates_to_peach_trash_not_asmr_backup(self):
        other_dir = os.path.join(self.root, "other")
        metube_dir = os.path.join(self.downloads, "metube")
        x_dir = os.path.join(self.downloads, "x-likes")
        os.makedirs(other_dir, exist_ok=True)
        os.makedirs(metube_dir, exist_ok=True)
        os.makedirs(x_dir, exist_ok=True)

        # 复现 docs/peach-and-x-migration.md 推荐配置：mounts 不含 downloads，但 rollback_roots 含之
        rec_cfg = PeachConfig(
            enable=True,
            library_root=self.peach_root,
            external_sources_dir=other_dir,
            rollback_roots=[self.downloads, metube_dir, x_dir],
            data_dir=self.peach_data_dir,
            mounts={
                "/media/PeachVault": self.peach_root,
                "/media/other": other_dir,
            },
            auto_dislike_seconds=0,
            auto_organize_minutes=0,
            auto_clean_tags_minutes=0,
            maintenance_hours=0,
        )
        svc = peach_service.get_service()
        svc.configure(rec_cfg)

        self.config.extra_scan_dirs = [metube_dir, x_dir]
        self._add_peach_rule(channels=["TGChan"], peach_source_tag="tg")

        dup_src = self._touch(os.path.join(self.downloads, "TGChan", "dup.mp4"), b"same-content-xyz")
        self._touch(
            os.path.join(self.peach_root, "02_素人_社媒", "tg", "TGChan", "dup.mp4"),
            b"same-content-xyz",
        )
        plan = organizer.build_plan(self.config)
        entry = next(e for e in plan["entries"] if e["source"] == dup_src)
        self.assertTrue(entry["duplicate"])

        res = organizer.execute_plan(self.config, [entry["id"]], conflict_policy="dedupe")
        self.assertTrue(res["ok"], res["message"])
        self.assertFalse(os.path.exists(os.path.join(self.sync_root, ".organize_backup")))
        self.assertTrue(os.path.isdir(os.path.join(self.downloads, ".peach-tidy-trash")))
        trash_items = svc.get_trash_payload()["items"]
        self.assertEqual(1, len(trash_items))
        self.assertEqual(str(Path(dup_src).resolve()), trash_items[0]["original"])

        svc.restore_trash(trash_items[0]["id"])
        self.assertTrue(os.path.isfile(dup_src))
        self.assertEqual(b"same-content-xyz", open(dup_src, "rb").read())


if __name__ == "__main__":
    unittest.main()
