"""Tests for the post-download organizer."""
import os
import tempfile
import time
import unittest
from unittest import mock

from module import history_store, organizer


class OrganizerTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = self.temp_dir.name
        self.downloads = os.path.join(self.root, "downloads")
        self.sync_root = os.path.join(self.root, "library")
        os.makedirs(self.downloads, exist_ok=True)
        os.makedirs(self.sync_root, exist_ok=True)

        self.config = organizer.OrganizeConfig()
        self.config.enable = True
        self.config.sync_root = self.sync_root
        self.config.backup_dir = ".backup"
        self.config.plan_file = os.path.join(self.root, "plan.json")
        self.config.scan_library_roots = False
        self.config.auto_learn_aliases = False
        history_store.configure(os.path.join(self.root, "history.db"))
        organizer.configure(self.config)
        organizer.reset()

    def tearDown(self):
        organizer.reset()
        history_store.close()
        self.temp_dir.cleanup()

    def _touch(self, path, content=b"data"):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as file:
            file.write(content)
        return path

    def test_clean_author_removes_source_markers(self):
        self.assertEqual(
            "Alice",
            organizer.clean_author(
                "TG@Jingluoasmr Alice ASMR圖書館",
                ["ASMR圖書館"],
            ),
        )

    def test_plan_uses_audio_tags(self):
        song = self._touch(os.path.join(self.downloads, "song.mp3"))
        organizer.enqueue_downloaded_file(song)

        with mock.patch.object(
            organizer,
            "_read_audio_tags",
            return_value={"artist": "TG@Jingluoasmr Alice", "album": "ASMR圖書館"},
        ):
            plan = organizer.build_plan()

        entry = plan["entries"][0]
        self.assertEqual("Alice", entry["author"])
        self.assertEqual(
            os.path.join(self.sync_root, "mp3", "Alice", "song.mp3"),
            entry["target"],
        )
        self.assertEqual("move", entry["action"])

    def test_unknown_author_goes_to_pending(self):
        song = self._touch(os.path.join(self.downloads, "mystery.mp3"))
        organizer.enqueue_downloaded_file(song)

        with mock.patch.object(organizer, "_read_audio_tags", return_value={}):
            plan = organizer.build_plan()

        entry = plan["entries"][0]
        self.assertEqual("", entry["author"])
        self.assertEqual(
            os.path.join(self.sync_root, "未整理", "mystery.mp3"),
            entry["target"],
        )

    def test_plan_scans_download_root_after_restart(self):
        self.config.scan_download_root = True
        self.config.download_root = self.downloads
        nested = self._touch(
            os.path.join(self.downloads, "频道A", "2026-11-10", "song.mp3")
        )

        with mock.patch.object(
            organizer, "_read_audio_tags", return_value={"artist": "Alice"}
        ):
            plan = organizer.build_plan()

        sources = [entry["source"] for entry in plan["entries"]]
        self.assertEqual([nested], sources)
        self.assertEqual("频道A", plan["entries"][0]["channel_folder"])

    def test_video_shared_prefix_is_scoped_per_channel_folder(self):
        self.config.scan_download_root = True
        self.config.download_root = self.downloads
        for name in ("Alice -01.mp4", "Alice -02.mp4"):
            self._touch(os.path.join(self.downloads, "频道A", name))
        for name in ("Bob -01.mp4", "Bob -02.mp4"):
            self._touch(os.path.join(self.downloads, "频道B", name))

        plan = organizer.build_plan()

        authors = {
            (entry["channel_folder"], entry["filename"]): entry["author"]
            for entry in plan["entries"]
        }
        self.assertEqual("Alice", authors[("频道A", "Alice -01.mp4")])
        self.assertEqual("Alice", authors[("频道A", "Alice -02.mp4")])
        self.assertEqual("Bob", authors[("频道B", "Bob -01.mp4")])
        self.assertEqual("Bob", authors[("频道B", "Bob -02.mp4")])

    def test_execute_plan_only_selected_entries(self):
        first = self._touch(os.path.join(self.downloads, "first.mp3"), b"first")
        second = self._touch(os.path.join(self.downloads, "second.mp3"), b"second")
        organizer.enqueue_downloaded_file(first)
        organizer.enqueue_downloaded_file(second)

        with mock.patch.object(organizer, "MutagenFile", object()), mock.patch.object(
            organizer, "_read_audio_tags", return_value={"artist": "Alice"}
        ), mock.patch.object(
            organizer, "_write_audio_tags", return_value=(True, "")
        ), mock.patch.object(
            organizer, "_verify_audio", return_value=(True, "")
        ):
            plan = organizer.build_plan()
            selected = plan["entries"][0]["id"]
            result = organizer.execute_plan(entry_ids=[selected])

        statuses = sorted(entry["status"] for entry in result["plan"]["entries"])
        self.assertEqual(["done", "planned"], statuses)
        self.assertTrue(
            os.path.isfile(os.path.join(self.sync_root, "mp3", "Alice", "first.mp3"))
        )

    def test_video_matches_existing_author_directory(self):
        os.makedirs(os.path.join(self.sync_root, "mp4", "Alice"))
        video = self._touch(os.path.join(self.downloads, "Alice - live.mp4"))
        organizer.enqueue_downloaded_file(video)

        plan = organizer.build_plan()

        entry = plan["entries"][0]
        self.assertEqual("Alice", entry["author"])
        self.assertEqual(
            os.path.join(self.sync_root, "mp4", "Alice", "Alice - live.mp4"),
            entry["target"],
        )

    def test_video_bracket_author_is_used(self):
        video = self._touch(os.path.join(self.downloads, "[Alice] live.mp4"))
        organizer.enqueue_downloaded_file(video)

        plan = organizer.build_plan()

        self.assertEqual("Alice", plan["entries"][0]["author"])

    def test_execute_moves_file_and_creates_backup(self):
        song = self._touch(os.path.join(self.downloads, "song.mp3"), b"audio-data")
        organizer.enqueue_downloaded_file(song)

        with mock.patch.object(organizer, "MutagenFile", object()), mock.patch.object(
            organizer, "_read_audio_tags", return_value={"artist": "Alice"}
        ), mock.patch.object(
            organizer, "_write_audio_tags", return_value=(True, "")
        ), mock.patch.object(
            organizer, "_verify_audio", return_value=(True, "")
        ):
            organizer.build_plan()
            result = organizer.execute_plan()

        self.assertTrue(result["ok"])
        target = os.path.join(self.sync_root, "mp3", "Alice", "song.mp3")
        self.assertTrue(os.path.isfile(target))
        self.assertFalse(os.path.exists(song))
        entry = result["plan"]["entries"][0]
        self.assertEqual("done", entry["status"])
        self.assertTrue(os.path.isfile(entry["backup"]))
        self.assertTrue(os.path.isfile(self.config.plan_file))

    def test_execute_does_not_overwrite_existing_target(self):
        song = self._touch(os.path.join(self.downloads, "song.mp3"), b"new")
        target = self._touch(
            os.path.join(self.sync_root, "mp3", "Alice", "song.mp3"), b"old"
        )
        organizer.enqueue_downloaded_file(song)

        with mock.patch.object(
            organizer, "_read_audio_tags", return_value={"artist": "Alice"}
        ):
            organizer.build_plan()
            result = organizer.execute_plan()

        entry = result["plan"]["entries"][0]
        self.assertEqual("skipped", entry["status"])
        self.assertTrue(os.path.isfile(song))
        with open(target, "rb") as existing:
            self.assertEqual(b"old", existing.read())

    def test_tag_failure_restores_source_file(self):
        song = self._touch(os.path.join(self.downloads, "song.mp3"), b"audio-data")
        organizer.enqueue_downloaded_file(song)

        with mock.patch.object(organizer, "MutagenFile", object()), mock.patch.object(
            organizer, "_read_audio_tags", return_value={"artist": "Alice"}
        ), mock.patch.object(
            organizer, "_write_audio_tags", return_value=(False, "boom")
        ):
            organizer.build_plan()
            result = organizer.execute_plan()

        entry = result["plan"]["entries"][0]
        self.assertEqual("failed", entry["status"])
        self.assertTrue(os.path.isfile(song))
        self.assertFalse(
            os.path.exists(os.path.join(self.sync_root, "mp3", "Alice", "song.mp3"))
        )

    def test_missing_mutagen_still_moves_with_warning(self):
        song = self._touch(os.path.join(self.downloads, "song.mp3"), b"audio-data")
        organizer.enqueue_downloaded_file(song)

        with mock.patch.object(organizer, "MutagenFile", None), mock.patch.object(
            organizer, "_read_audio_tags", return_value={"artist": "Alice"}
        ):
            plan = organizer.build_plan()
            self.assertTrue(plan["warning"])
            result = organizer.execute_plan()

        entry = result["plan"]["entries"][0]
        self.assertEqual("done", entry["status"])
        self.assertIn("mutagen", entry["message"])
        self.assertTrue(
            os.path.isfile(os.path.join(self.sync_root, "mp3", "Alice", "song.mp3"))
        )

    def test_audio_without_tags_falls_back_to_filename_and_sets_tag_changes(self):
        song = self._touch(os.path.join(self.downloads, "Alice - 雨声.mp3"))
        organizer.enqueue_downloaded_file(song)

        with mock.patch.object(organizer, "_read_audio_tags", return_value={}):
            plan = organizer.build_plan()

        entry = plan["entries"][0]
        self.assertEqual("Alice", entry["author"])
        self.assertEqual(0.7, entry["confidence"])
        self.assertEqual(
            os.path.join(self.sync_root, "mp3", "Alice", "Alice - 雨声.mp3"),
            entry["target"],
        )
        self.assertEqual(
            {"artist": "Alice", "albumartist": "Alice", "album": "Alice"},
            entry["tag_changes"],
        )

    def test_audio_shared_prefix_falls_back_within_channel_folder(self):
        self.config.scan_download_root = True
        self.config.download_root = self.downloads
        for name in ("Bob -01.flac", "Bob -02.flac"):
            self._touch(os.path.join(self.downloads, "频道C", name))

        with mock.patch.object(organizer, "_read_audio_tags", return_value={}):
            plan = organizer.build_plan()

        authors = {entry["filename"]: entry["author"] for entry in plan["entries"]}
        self.assertEqual("Bob", authors["Bob -01.flac"])
        self.assertEqual("Bob", authors["Bob -02.flac"])
        self.assertEqual("Bob", plan["entries"][0]["tag_changes"]["artist"])

    def test_filename_matches_configured_author_aliases(self):
        self.config.author_aliases = {"小A": "Alice"}
        video = self._touch(os.path.join(self.downloads, "【小A】夜雨.mp4"))
        audio = self._touch(os.path.join(self.downloads, "夜雨 - 小A.mp3"))
        organizer.enqueue_downloaded_file(video)
        organizer.enqueue_downloaded_file(audio)

        with mock.patch.object(organizer, "_read_audio_tags", return_value={}):
            plan = organizer.build_plan()

        by_name = {entry["filename"]: entry for entry in plan["entries"]}
        self.assertEqual("Alice", by_name["【小A】夜雨.mp4"]["author"])
        self.assertEqual(0.95, by_name["【小A】夜雨.mp4"]["confidence"])
        self.assertEqual("Alice", by_name["夜雨 - 小A.mp3"]["author"])
        self.assertEqual(0.95, by_name["夜雨 - 小A.mp3"]["confidence"])

    def test_skips_noise_brackets_and_leading_dates_when_resolving_author(self):
        v1 = self._touch(os.path.join(self.downloads, "【中字】【Alice】助眠.mp4"))
        v2 = self._touch(os.path.join(self.downloads, "2026-11-27_01. Bob - 篝火.mp4"))
        v3 = self._touch(os.path.join(self.downloads, "【1080P】雨声合集.mp4"))
        v4 = self._touch(os.path.join(self.downloads, "ASMR - 助眠雨声.mp4"))
        for path in (v1, v2, v3, v4):
            organizer.enqueue_downloaded_file(path)

        plan = organizer.build_plan()
        by_name = {entry["filename"]: entry["author"] for entry in plan["entries"]}
        self.assertEqual("Alice", by_name["【中字】【Alice】助眠.mp4"])
        self.assertEqual("Bob", by_name["2026-11-27_01. Bob - 篝火.mp4"])
        self.assertEqual("", by_name["【1080P】雨声合集.mp4"])
        self.assertEqual("", by_name["ASMR - 助眠雨声.mp4"])

    def test_pending_file_already_in_place_is_marked_skip_not_move(self):
        self.config.scan_library_roots = True
        pending_unknown = self._touch(
            os.path.join(self.sync_root, "未整理", "神秘录音.mp3")
        )
        pending_rescuable = self._touch(
            os.path.join(self.sync_root, "未整理", "Alice - 雨声.mp3")
        )

        with mock.patch.object(organizer, "_read_audio_tags", return_value={}):
            plan = organizer.build_plan()

        by_source = {entry["source"]: entry for entry in plan["entries"]}
        self.assertEqual("skip", by_source[pending_unknown]["action"])
        self.assertFalse(by_source[pending_unknown]["conflict"])
        self.assertEqual("move", by_source[pending_rescuable]["action"])
        self.assertEqual("Alice", by_source[pending_rescuable]["author"])
        self.assertEqual(1, plan["summary"]["move"])
        self.assertEqual(1, plan["summary"]["pending"])

    def test_prefix_clustering_handles_mixed_authors_and_outliers(self):
        self.config.scan_download_root = True
        self.config.download_root = self.downloads
        for name in (
            "Alice -01.mp4",
            "Alice -02.mp4",
            "Bob_01.mkv",
            "Bob_02.mkv",
            "mystery.mov",
        ):
            self._touch(os.path.join(self.downloads, "混杂频道", name))

        plan = organizer.build_plan()
        by_name = {entry["filename"]: entry["author"] for entry in plan["entries"]}
        self.assertEqual("Alice", by_name["Alice -01.mp4"])
        self.assertEqual("Alice", by_name["Alice -02.mp4"])
        self.assertEqual("Bob", by_name["Bob_01.mkv"])
        self.assertEqual("Bob", by_name["Bob_02.mkv"])
        self.assertEqual("", by_name["mystery.mov"])

    def test_extended_audio_and_video_extensions_are_supported(self):
        files = {
            "Alice - clip.mkv": "video",
            "Alice - clip.mov": "video",
            "Alice - clip.webm": "video",
            "Alice - clip.m4v": "video",
            "Alice - voice.opus": "audio",
            "Alice - voice.ogg": "audio",
            "Alice - voice.wav": "audio",
        }
        for name in files:
            organizer.enqueue_downloaded_file(
                self._touch(os.path.join(self.downloads, name))
            )

        with mock.patch.object(organizer, "_read_audio_tags", return_value={}):
            plan = organizer.build_plan()

        kinds = {entry["filename"]: entry["kind"] for entry in plan["entries"]}
        self.assertEqual(files, kinds)

    def test_update_entry_author_persists_alias_and_channel_rules(self):
        self.config.scan_download_root = True
        self.config.download_root = self.downloads
        f1 = self._touch(os.path.join(self.downloads, "单作者频道", "小A - 第一期.mp4"))
        f2 = self._touch(os.path.join(self.downloads, "单作者频道", "小A - 第二期.mp4"))
        f3 = self._touch(os.path.join(self.downloads, "单作者频道", "无名录音.mp3"))

        with mock.patch.object(organizer, "_read_audio_tags", return_value={}):
            plan = organizer.build_plan()
            first = next(e for e in plan["entries"] if e["source"] == f1)
            self.assertEqual("小A", first["author"])

            res = organizer.update_entry_author(
                first["id"],
                "Alice",
                save_alias="小A",
                save_channel_rule=True,
            )
            self.assertTrue(res["ok"])
            self.assertIn("Alice", res["plan"]["known_authors"])

            by_source = {e["source"]: e for e in res["plan"]["entries"]}
            self.assertEqual("Alice", by_source[f1]["author"])
            self.assertEqual("Alice", by_source[f2]["author"])
            self.assertEqual("Alice", by_source[f3]["author"])

            # Rebuilding from scratch after reset must remember both saved rules.
            organizer.reset()
            rebuilt = organizer.build_plan()
            rebuilt_by_source = {e["source"]: e for e in rebuilt["entries"]}
            self.assertEqual("Alice", rebuilt_by_source[f1]["author"])
            self.assertEqual("Alice", rebuilt_by_source[f2]["author"])
            self.assertEqual("Alice", rebuilt_by_source[f3]["author"])

    def test_caption_resolves_author_and_persists_across_restart(self):
        self.config.scan_download_root = True
        self.config.download_root = self.downloads
        os.makedirs(os.path.join(self.sync_root, "mp4", "Bob"))

        f1 = self._touch(os.path.join(self.downloads, "频道D", "video_001.mp4"))
        f2 = self._touch(os.path.join(self.downloads, "频道D", "video_002.mp4"))
        organizer.enqueue_downloaded_file(f1, "频道D", caption="今日更新\nCV：Alice\n#助眠")
        organizer.enqueue_downloaded_file(f2, "频道D", caption="夜间精选 #Bob #1080P")

        plan = organizer.build_plan()
        by_source = {e["source"]: e for e in plan["entries"]}
        self.assertEqual("Alice", by_source[f1]["author"])
        self.assertEqual("Bob", by_source[f2]["author"])

        # Simulate restart: clear in-memory state and rebuild from disk + meta cache.
        organizer.reset()
        rebuilt = organizer.build_plan()
        rebuilt_by_source = {e["source"]: e for e in rebuilt["entries"]}
        self.assertEqual("Alice", rebuilt_by_source[f1]["author"])
        self.assertEqual("Bob", rebuilt_by_source[f2]["author"])

    def test_tag_failure_fallback_still_moves_restored_file(self):
        song = self._touch(os.path.join(self.downloads, "song.mp3"), b"audio-data")
        organizer.enqueue_downloaded_file(song)

        with mock.patch.object(organizer, "MutagenFile", object()), mock.patch.object(
            organizer, "_read_audio_tags", return_value={"artist": "Alice"}
        ), mock.patch.object(
            organizer, "_write_audio_tags", return_value=(False, "corrupt header")
        ):
            organizer.build_plan()
            result = organizer.execute_plan(fallback_move_on_tag_error=True)

        self.assertTrue(result["ok"])
        target = os.path.join(self.sync_root, "mp3", "Alice", "song.mp3")
        self.assertTrue(os.path.isfile(target))
        self.assertFalse(os.path.exists(song))
        with open(target, "rb") as moved:
            self.assertEqual(b"audio-data", moved.read())
        entry = result["plan"]["entries"][0]
        self.assertEqual("done", entry["status"])
        self.assertIn("降级仅移动", entry["message"])

    def test_conflict_dedupe_and_rename_policies(self):
        dup_src = self._touch(os.path.join(self.downloads, "Alice - same.mp4"), b"identical")
        dup_dst = self._touch(
            os.path.join(self.sync_root, "mp4", "Alice", "Alice - same.mp4"), b"identical"
        )
        diff_src = self._touch(os.path.join(self.downloads, "Alice - diff.mp4"), b"new-ver")
        diff_dst = self._touch(
            os.path.join(self.sync_root, "mp4", "Alice", "Alice - diff.mp4"), b"old-ver"
        )
        organizer.enqueue_downloaded_file(dup_src)
        organizer.enqueue_downloaded_file(diff_src)

        plan = organizer.build_plan()
        by_src = {e["source"]: e for e in plan["entries"]}
        self.assertTrue(by_src[dup_src]["conflict"])
        self.assertTrue(by_src[dup_src]["duplicate"])
        self.assertTrue(by_src[diff_src]["conflict"])
        self.assertFalse(by_src[diff_src]["duplicate"])

        # Dedupe removes identical source (with backup) and skips different conflict.
        dedupe_res = organizer.execute_plan(
            entry_ids=[by_src[dup_src]["id"]], conflict_policy="dedupe"
        )
        self.assertTrue(dedupe_res["ok"])
        self.assertFalse(os.path.exists(dup_src))
        self.assertTrue(os.path.isfile(dup_dst))

        # Rename moves differing conflict to " (1)" without overwriting existing target.
        rename_res = organizer.execute_plan(
            entry_ids=[by_src[diff_src]["id"]], conflict_policy="rename"
        )
        self.assertTrue(rename_res["ok"])
        renamed_dst = os.path.join(self.sync_root, "mp4", "Alice", "Alice - diff (1).mp4")
        self.assertTrue(os.path.isfile(renamed_dst))
        with open(diff_dst, "rb") as existing:
            self.assertEqual(b"old-ver", existing.read())
        with open(renamed_dst, "rb") as renamed:
            self.assertEqual(b"new-ver", renamed.read())

    def test_start_execute_plan_runs_async_and_reports_progress(self):
        v1 = self._touch(os.path.join(self.downloads, "Alice - 01.mp4"), b"v1")
        v2 = self._touch(os.path.join(self.downloads, "Alice - 02.mp4"), b"v2")
        organizer.enqueue_downloaded_file(v1)
        organizer.enqueue_downloaded_file(v2)
        organizer.build_plan()

        started = organizer.start_execute_plan()
        self.assertTrue(started["ok"])
        self.assertTrue(started["started"])

        deadline = time.time() + 5.0
        status = organizer.get_execute_status()
        while status["running"] and time.time() < deadline:
            time.sleep(0.02)
            status = organizer.get_execute_status()

        self.assertFalse(status["running"])
        self.assertEqual(2, status["total"])
        self.assertEqual(2, status["done"])
        self.assertEqual(0, status["failed"])
        self.assertTrue(
            os.path.isfile(os.path.join(self.sync_root, "mp4", "Alice", "Alice - 01.mp4"))
        )
        self.assertTrue(
            os.path.isfile(os.path.join(self.sync_root, "mp4", "Alice", "Alice - 02.mp4"))
        )

    def test_rules_crud_and_preview_source_lookup(self):
        video = self._touch(os.path.join(self.downloads, "Alice - demo.mp4"), b"vid")
        organizer.enqueue_downloaded_file(video)
        plan = organizer.build_plan()
        entry_id = plan["entries"][0]["id"]

        found = organizer.get_entry_source_path(entry_id)
        self.assertEqual((video, "video"), found)
        self.assertIsNone(organizer.get_entry_source_path("nonexistent"))

        added = organizer.upsert_rule("author_alias", "小A", "Alice")
        self.assertTrue(added["ok"])
        self.assertEqual("Alice", added["rules"]["author_aliases"]["小A"])

        added_ch = organizer.upsert_rule("channel_author", "频道X", "Bob")
        self.assertTrue(added_ch["ok"])
        self.assertEqual("Bob", added_ch["rules"]["channel_authors"]["频道X"])

        deleted = organizer.delete_rule("author_alias", "小A")
        self.assertTrue(deleted["ok"])
        self.assertNotIn("小A", deleted["rules"]["author_aliases"])

    def test_backup_manifest_rollback_and_cleanup(self):
        v1 = self._touch(os.path.join(self.downloads, "Alice - clip.mp4"), b"hello-video")
        organizer.enqueue_downloaded_file(v1)
        organizer.build_plan()
        exec_res = organizer.execute_plan()
        self.assertTrue(exec_res["ok"])
        target = os.path.join(self.sync_root, "mp4", "Alice", "Alice - clip.mp4")
        self.assertTrue(os.path.isfile(target))
        self.assertFalse(os.path.exists(v1))

        backups = organizer.list_backups()
        self.assertEqual(1, len(backups["batches"]))
        batch = backups["batches"][0]
        self.assertTrue(batch["has_manifest"])
        self.assertEqual(1, batch["file_count"])

        # Rollback restores original file and removes moved target.
        rb = organizer.rollback_backup(batch["batch_id"])
        self.assertTrue(rb["ok"])
        self.assertEqual(1, rb["restored"])
        self.assertTrue(os.path.isfile(v1))
        self.assertFalse(os.path.exists(target))
        with open(v1, "rb") as fh:
            self.assertEqual(b"hello-video", fh.read())

        # Cleanup removes the backup batch folder.
        cleaned = organizer.cleanup_backups(batch_id=batch["batch_id"])
        self.assertTrue(cleaned["ok"])
        self.assertEqual(1, cleaned["removed_batches"])
        self.assertEqual([], cleaned["backups"]["batches"])

    def test_remote_mount_mode_uses_size_verify_and_sentinel_guard(self):
        local_backup = os.path.join(self.root, "local_backup")
        self.config.remote_mount_mode = True
        self.config.backup_dir = local_backup
        self.config.mount_sentinel = ".cd2_ready"

        video = self._touch(os.path.join(self.downloads, "Alice - stream.mp4"), b"123456789")
        organizer.enqueue_downloaded_file(video)
        plan = organizer.build_plan()

        # Without sentinel file, mount health blocks execution to prevent write-through.
        self.assertFalse(plan["mount_health"]["ok"])
        blocked = organizer.execute_plan()
        self.assertFalse(blocked["ok"])
        self.assertIn(".cd2_ready", blocked["message"])
        self.assertTrue(os.path.isfile(video))

        # Create sentinel file -> execution succeeds using size check without calling _sha256!
        self._touch(os.path.join(self.sync_root, ".cd2_ready"), b"ok")
        with mock.patch.object(
            organizer, "_sha256", side_effect=AssertionError("should not read remote target for sha256")
        ):
            res = organizer.execute_plan()

        self.assertTrue(res["ok"])
        target = os.path.join(self.sync_root, "mp4", "Alice", "Alice - stream.mp4")
        self.assertTrue(os.path.isfile(target))
        self.assertTrue(os.path.isdir(local_backup))

    def test_remote_mount_mode_warns_when_backup_is_inside_sync_root(self):
        self.config.remote_mount_mode = True
        self.config.backup_dir = ".organize_backup"
        os.makedirs(os.path.join(self.sync_root, "mp3"), exist_ok=True)
        health = organizer.check_mount_health(self.config)
        self.assertTrue(health["ok"])
        self.assertTrue(any("backup_dir" in w for w in health["warnings"]))

    def test_cross_filename_sha256_dedupe_during_organize(self):
        first = self._touch(os.path.join(self.downloads, "Alice - original.mp4"), b"same-payload-xyz")
        organizer.enqueue_downloaded_file(first)
        organizer.build_plan()
        res1 = organizer.execute_plan()
        self.assertTrue(res1["ok"])
        archived = os.path.join(self.sync_root, "mp4", "Alice", "Alice - original.mp4")
        self.assertTrue(os.path.isfile(archived))

        # Second file has a DIFFERENT filename, same content bytes.
        second = self._touch(os.path.join(self.downloads, "Alice - renamed_copy.mp4"), b"same-payload-xyz")
        organizer.enqueue_downloaded_file(second)
        organizer.build_plan()
        res2 = organizer.execute_plan(conflict_policy="dedupe")
        self.assertTrue(res2["ok"])
        self.assertFalse(os.path.exists(second))
        self.assertFalse(
            os.path.exists(os.path.join(self.sync_root, "mp4", "Alice", "Alice - renamed_copy.mp4"))
        )
        self.assertIn("跨文件名内容完全重复", res2["results"][0]["message"])

    def test_conservative_auto_organize_only_moves_existing_high_conf(self):
        # Pre-create existing canonical author directory "Alice".
        os.makedirs(os.path.join(self.sync_root, "mp4", "Alice"), exist_ok=True)
        # 1) High-conf existing author -> SHOULD be auto-moved.
        known_vid = self._touch(
            os.path.join(self.downloads, "Alice - midnight.mp4"), b"known-alice"
        )
        # 2) Unknown new author (no existing dir / rule) -> MUST stay for manual review.
        new_author_vid = self._touch(
            os.path.join(self.downloads, "NewCreator - trigger.mp4"), b"new-creator"
        )
        # 3) Untagged ASMR video with no author -> MUST stay for manual review.
        untagged_vid = self._touch(
            os.path.join(self.downloads, "耳语助眠测试视频.mp4"), b"untagged-asmr"
        )
        organizer.enqueue_downloaded_file(known_vid)
        organizer.enqueue_downloaded_file(new_author_vid)
        organizer.enqueue_downloaded_file(untagged_vid)

        self.config.auto_organize_enable = True
        self.config.auto_organize_min_confidence = 0.95
        self.config.auto_organize_existing_only = True

        with mock.patch.object(
            organizer.media_server, "trigger_refresh_async"
        ) as refresh_mock:
            res = organizer.run_scheduled_maintenance(force_organize=True)

        self.assertTrue(res["ok"])
        self.assertEqual(1, res["organized"])
        self.assertEqual(2, res["held_for_review"])
        self.assertTrue(
            os.path.isfile(os.path.join(self.sync_root, "mp4", "Alice", "Alice - midnight.mp4"))
        )
        # Untrusted / untagged files were NOT moved!
        self.assertTrue(os.path.isfile(new_author_vid))
        self.assertTrue(os.path.isfile(untagged_vid))
        self.assertEqual(1, refresh_mock.call_count)

    def test_scheduled_maintenance_cleans_expired_backups(self):
        old_batch = os.path.join(self.sync_root, self.config.backup_dir, "20200101_000000")
        os.makedirs(old_batch, exist_ok=True)
        self._touch(os.path.join(old_batch, "old.mp4"), b"old-backup")
        with open(os.path.join(old_batch, "manifest.json"), "w", encoding="utf-8") as fh:
            fh.write('{"created_at": 1000.0, "items": []}')

        self.config.auto_backup_cleanup_enable = True
        self.config.auto_backup_retention_days = 7

        res = organizer.run_scheduled_maintenance(force_organize=False, force_cleanup=True)
        self.assertTrue(res["ok"])
        self.assertEqual(1, res["cleaned_batches"])
        self.assertFalse(os.path.exists(old_batch))

    def test_asmr_real_world_patterns_and_compound_aliases(self):
        # Canonical dirs + excluded non-author dirs seen in real NAS libraries.
        for rel in (
            os.path.join("mp3", "露姆ルム"),
            os.path.join("mp3", "黑銀夜烏"),
            os.path.join("mp3", "九十九真渊"),
            os.path.join("mp3", "真妲(灰妲)"),
            os.path.join("mp3", "tag-backup-organizer"),
            os.path.join("mp4", "pitiful"),
            os.path.join("mp4", "轩子"),
            os.path.join("mp4", "婉儿别闹"),
            os.path.join("mp4", "音無来未"),
            os.path.join("mp4", "_重复待删"),
            os.path.join("mp4", "TG@ASMRLNGC"),
            os.path.join("mp4", "kongque.org"),
            os.path.join("mp4", "被耳边温柔哄睡(待确认作者)"),
        ):
            os.makedirs(os.path.join(self.sync_root, rel), exist_ok=True)

        samples = [
            ("TG@ASMRLNGC-pitiful 像哄宝宝一样.mp4", "pitiful"),
            ("ASMR  婉儿别闹     R_E_STUDIO   帮小妈洗澡.mp4", "婉儿别闹"),
            ("ASMR_Yayo_夜世_R_E_STUDIO_発情期兔女郎.mp4", "Yayo_夜世"),
            ("兔女郎&耳边禁区——轩子.mp4", "轩子"),
            ("【情境式語音】🎧與上司女友的甜蜜早晨【黑銀夜烏_Karasu_Ch_】#中文音聲.mp3", "黑銀夜烏"),
            ("22_和小狗的雨夜初尝_相依为命后续_露姆ルム_ASMR_–.mp3", "露姆ルム"),
            ("九十九真淵_你讓我感覺到你需要我.mp3", "九十九真渊"),
            ("灰妲_夜间耳语.mp3", "真妲(灰妲)"),
            ("4880 - 音無来未25_9_25【+限定動画】.mp4", "音無来未"),
            ("【白贞德】嗷呜+超爽甜耳+黑白巧足音.mp4", ""),
            ("音频_ASMR｜嗷呜裹住你的耳朵✦Hi_Res无损音质_2.flac", ""),
        ]
        for fname, _ in samples:
            p = self._touch(os.path.join(self.downloads, fname), b"asmr-sample")
            organizer.enqueue_downloaded_file(p)

        with mock.patch.object(organizer, "_read_audio_tags", return_value={}):
            plan = organizer.build_plan()

        # Excluded folders must never pollute known_authors.
        for bad in ("tag-backup-organizer", "_重复待删", "TG@ASMRLNGC", "kongque.org"):
            self.assertNotIn(bad, plan["known_authors"])

        by_name = {e["filename"]: e for e in plan["entries"]}
        for fname, expected_author in samples:
            self.assertEqual(
                expected_author,
                by_name[fname]["author"],
                f"Mismatch for {fname}: got {by_name[fname]['author']} ({by_name[fname]['reason']})",
            )

        self.assertEqual(
            "模板: 【角色/穿搭】+触发合集",
            by_name["【白贞德】嗷呜+超爽甜耳+黑白巧足音.mp4"]["style_group"],
        )
        self.assertEqual(
            "模板: 音频_ASMR｜Hi_Res无损",
            by_name["音频_ASMR｜嗷呜裹住你的耳朵✦Hi_Res无损音质_2.flac"]["style_group"],
        )

    def test_bulk_assign_with_pattern_rule_and_thumbnail_cache(self):
        v1 = self._touch(os.path.join(self.downloads, "ASMR剧情_高跟鞋妈咪【Hires无损4K】.mp4"), b"vid1")
        v2 = self._touch(os.path.join(self.downloads, "ASMR剧情_奈芙尔の深夜【Hires无损4K】.mp4"), b"vid2")
        organizer.enqueue_downloaded_file(v1)
        organizer.enqueue_downloaded_file(v2)
        plan = organizer.build_plan()
        e1 = next(e for e in plan["entries"] if "高跟鞋" in e["filename"])
        e2 = next(e for e in plan["entries"] if "奈芙尔" in e["filename"])
        self.assertEqual("", e1["author"])

        res = organizer.bulk_update_entries_author(
            [e1["id"]],
            "高跟妈咪社",
            save_pattern=r"^ASMR剧情",
        )
        self.assertTrue(res["ok"])
        self.assertEqual(1, res["updated"])
        self.assertEqual(1, res["propagated"])
        self.assertEqual("高跟妈咪社", organizer.get_rules()["pattern_rules"][r"^ASMR剧情"])

        # Thumbnail caching: second fetch hits disk cache without re-running ffmpeg.
        fake_jpeg = b"\xff\xd8\xff\xe0" + b"0" * 256
        updated_e1 = next(e for e in res["plan"]["entries"] if "高跟鞋" in e["filename"])
        with mock.patch.object(
            organizer, "_extract_video_keyframe", return_value=fake_jpeg
        ) as ext_mock:
            first = organizer.get_entry_thumbnail(updated_e1["id"], slot=0)
            second = organizer.get_entry_thumbnail(updated_e1["id"], slot=0)
        self.assertEqual((fake_jpeg, "image/jpeg"), first)
        self.assertEqual((fake_jpeg, "image/jpeg"), second)
        self.assertEqual(1, ext_mock.call_count)

    def test_extra_scan_dirs_and_ytdlp_info_json_sidecar(self):
        # Existing author folder + alias for YouTube channel name
        os.makedirs(os.path.join(self.sync_root, "mp4", "黑銀夜烏"), exist_ok=True)
        self.config.author_aliases = {"黑銀夜烏 Ch.": "黑銀夜烏"}

        metube_dir = os.path.join(self.root, "metube_downloads")
        os.makedirs(metube_dir, exist_ok=True)
        self.config.extra_scan_dirs = [metube_dir]
        self.config.cleanup_sidecar_info_json = True

        video = self._touch(os.path.join(metube_dir, "深夜耳语助眠.mp4"), b"yt-video-bytes")
        sidecar = os.path.join(metube_dir, "深夜耳语助眠.info.json")
        with open(sidecar, "w", encoding="utf-8") as fh:
            fh.write('{"channel": "黑銀夜烏 Ch.", "uploader": "Karasu"}')

        plan = organizer.build_plan()
        self.assertEqual(1, len(plan["entries"]))
        entry = plan["entries"][0]
        self.assertEqual("黑銀夜烏", entry["author"])
        self.assertGreaterEqual(entry["confidence"], 0.95)
        self.assertIn("info.json", entry["reason"])
        self.assertEqual("metube_downloads", entry["channel_folder"])

        res = organizer.execute_plan()
        self.assertTrue(res["ok"])
        self.assertTrue(
            os.path.isfile(os.path.join(self.sync_root, "mp4", "黑銀夜烏", "深夜耳语助眠.mp4"))
        )
        # Companion .info.json was cleaned up automatically after archiving.
        self.assertFalse(os.path.exists(sidecar))

    def test_channel_profiles_multi_rule_routing_and_execution(self):
        self.config.download_root = self.downloads
        folder1 = os.path.join(self.root, "folder1")
        folder2 = os.path.join(self.root, "folder2")
        os.makedirs(os.path.join(folder1, "mp3", "Alice"), exist_ok=True)
        os.makedirs(os.path.join(folder2, "asmr_vid", "Bob"), exist_ok=True)

        organizer.assign_organize_config(
            self.config,
            {
                "media_rules": [
                    {
                        "id": "audio_1",
                        "name": "音频规则1（按作者写标签）",
                        "kind": "audio",
                        "layout": "by_author",
                        "sub_dir": "mp3",
                        "write_audio_tags": True,
                    },
                    {
                        "id": "video_2",
                        "name": "视频规则2（按频道归档）",
                        "kind": "video",
                        "layout": "by_channel",
                        "sub_dir": "private_vid",
                    },
                    {
                        "id": "audio_2",
                        "name": "音频规则2（跳过）",
                        "kind": "audio",
                        "layout": "skip",
                        "write_audio_tags": False,
                    },
                    {
                        "id": "video_1",
                        "name": "视频规则1（按作者）",
                        "kind": "video",
                        "layout": "by_author",
                        "sub_dir": "asmr_vid",
                    },
                ],
                "channel_profiles": [
                    {
                        "id": "prof_1",
                        "name": "方案一",
                        "channels": ["频道1", "频道2"],
                        "target_root": folder1,
                        "audio_rule": "audio_1",
                        "video_rule": "video_2",
                    },
                    {
                        "id": "prof_2",
                        "name": "方案二",
                        "channels": ["频道3"],
                        "target_root": folder2,
                        "audio_rule": "audio_2",
                        "video_rule": "video_1",
                    },
                ],
            },
        )
        self.config.write_audio_tags = False  # audio_1 overrides to True

        f_ch1_aud = self._touch(
            os.path.join(self.downloads, "频道1", "Alice - 晚安耳语.mp3"), b"aud1"
        )
        f_ch2_vid = self._touch(
            os.path.join(self.downloads, "频道2", "random_clip_01.mp4"), b"vid2"
        )
        f_ch3_aud = self._touch(
            os.path.join(self.downloads, "频道3", "Bob - 语音.mp3"), b"aud3"
        )
        f_ch3_vid = self._touch(
            os.path.join(self.downloads, "频道3", "Bob - 助眠视频.mp4"), b"vid3"
        )
        f_ch4_vid = self._touch(
            os.path.join(self.downloads, "频道4", "Charlie - 普通视频.mp4"), b"vid4"
        )

        plan = organizer.build_plan()
        by_name = {e["filename"]: e for e in plan["entries"]}

        e1 = by_name["Alice - 晚安耳语.mp3"]
        self.assertEqual("prof_1", e1["profile_id"])
        self.assertEqual("audio_1", e1["rule_id"])
        self.assertEqual("Alice", e1["author"])
        self.assertEqual(
            os.path.join(folder1, "mp3", "Alice", "Alice - 晚安耳语.mp3"),
            e1["target"],
        )
        self.assertTrue(e1["write_audio_tags"])
        self.assertEqual("Alice", e1["tag_changes"]["artist"])

        e2 = by_name["random_clip_01.mp4"]
        self.assertEqual("prof_1", e2["profile_id"])
        self.assertEqual("by_channel", e2["rule_layout"])
        self.assertEqual("move", e2["action"])
        self.assertEqual(
            os.path.join(folder1, "private_vid", "频道2", "random_clip_01.mp4"),
            e2["target"],
        )

        e3 = by_name["Bob - 语音.mp3"]
        self.assertEqual("prof_2", e3["profile_id"])
        self.assertEqual("skip", e3["rule_layout"])
        self.assertEqual("skip", e3["action"])
        self.assertEqual("", e3["target"])
        self.assertEqual({}, e3["tag_changes"])

        e4 = by_name["Bob - 助眠视频.mp4"]
        self.assertEqual("prof_2", e4["profile_id"])
        self.assertEqual("Bob", e4["author"])
        self.assertEqual(
            os.path.join(folder2, "asmr_vid", "Bob", "Bob - 助眠视频.mp4"),
            e4["target"],
        )

        # Unmatched channel falls back to global sync_root
        e5 = by_name["Charlie - 普通视频.mp4"]
        self.assertEqual("", e5["profile_id"])
        self.assertEqual(
            os.path.join(self.sync_root, "mp4", "Charlie", "Charlie - 普通视频.mp4"),
            e5["target"],
        )

        # Deterministic by_channel rule is NOT counted as pending and IS eligible for auto-organize
        self.assertEqual(0, plan["summary"]["pending"])
        auto_ids = organizer.select_auto_organize_entry_ids(plan, self.config)
        self.assertIn(e1["id"], auto_ids)
        self.assertIn(e2["id"], auto_ids)
        self.assertIn(e4["id"], auto_ids)
        self.assertNotIn(e3["id"], auto_ids)

        # Execute plan (stub tag writer so dummy mp3 bytes succeed)
        with mock.patch.object(organizer, "_write_audio_tags", return_value=(True, "")), mock.patch.object(
            organizer, "_verify_audio", return_value=(True, "")
        ):
            res = organizer.execute_plan()
        self.assertTrue(res["ok"])
        self.assertTrue(os.path.isfile(e1["target"]))
        self.assertTrue(os.path.isfile(e2["target"]))
        self.assertTrue(os.path.isfile(e4["target"]))
        self.assertTrue(os.path.isfile(e5["target"]))
        # Skipped audio stayed untouched in source
        self.assertTrue(os.path.isfile(f_ch3_aud))
        self.assertFalse(os.path.exists(f_ch1_aud))
        self.assertFalse(os.path.exists(f_ch2_vid))
        self.assertFalse(os.path.exists(f_ch3_vid))
        self.assertFalse(os.path.exists(f_ch4_vid))

    def test_channel_profiles_isolated_author_indices_wildcards_and_health(self):
        self.config.download_root = self.downloads
        folder1 = os.path.join(self.root, "lib_asmr")
        folder2 = os.path.join(self.root, "lib_private")
        os.makedirs(os.path.join(folder1, "mp4", "小雪"), exist_ok=True)
        os.makedirs(folder2, exist_ok=True)

        organizer.assign_organize_config(
            self.config,
            {
                "media_rules": [
                    {
                        "id": "flat_vid",
                        "name": "平铺视频",
                        "kind": "video",
                        "layout": "flat",
                        "sub_dir": "",
                    },
                    {
                        "id": "fixed_asmr",
                        "name": "固定作者",
                        "kind": "video",
                        "layout": "by_author",
                        "sub_dir": "mp4",
                        "fixed_author": "合集作者",
                    },
                ],
                "channel_profiles": [
                    # Put wildcard FIRST to verify exact match still takes priority
                    {
                        "id": "wild_private",
                        "name": "私密通配",
                        "channels": ["*私密*"],
                        "target_root": folder2,
                        "video_rule": "flat_vid",
                    },
                    {
                        "id": "exact_special",
                        "name": "精准覆盖",
                        "channels": ["我的私密ASMR"],
                        "target_root": folder1,
                        "video_rule": "fixed_asmr",
                    },
                    {
                        "id": "isolated_target",
                        "name": "独立库",
                        "channels": ["独立频道"],
                        "target_root": folder2,
                    },
                ],
            },
        )

        # File in 独立频道 mentions 小雪 (who only exists in folder1, NOT folder2)
        self._touch(os.path.join(self.downloads, "独立频道", "随便什么小雪今天逛街.mp4"), b"v1")
        # File in 私密精选 hits wildcard *私密* -> flat under folder2 root
        self._touch(os.path.join(self.downloads, "私密精选", "clip99.mp4"), b"v2")
        # File in 我的私密ASMR hits exact match (beats wildcard) -> fixed_author in folder1
        self._touch(os.path.join(self.downloads, "我的私密ASMR", "track01.mp4"), b"v3")

        plan = organizer.build_plan()
        by_name = {e["filename"]: e for e in plan["entries"]}

        # Isolation check: folder1's "小雪" did NOT leak into folder2's author index
        iso = by_name["随便什么小雪今天逛街.mp4"]
        self.assertEqual("", iso["author"])
        self.assertEqual(os.path.join(folder2, "未整理", "随便什么小雪今天逛街.mp4"), iso["target"])

        # Manual author override preserves entry's profile target_root (folder2)
        upd = organizer.update_entry_author(iso["id"], "独立作者")
        self.assertTrue(upd["ok"])
        self.assertEqual(
            os.path.join(folder2, "mp4", "独立作者", "随便什么小雪今天逛街.mp4"),
            upd["entry"]["target"],
        )

        # Wildcard flat check
        priv = by_name["clip99.mp4"]
        self.assertEqual("wild_private", priv["profile_id"])
        self.assertEqual(os.path.join(folder2, "clip99.mp4"), priv["target"])

        # Exact match priority + fixed_author check
        exact = by_name["track01.mp4"]
        self.assertEqual("exact_special", exact["profile_id"])
        self.assertEqual("合集作者", exact["author"])
        self.assertEqual(os.path.join(folder1, "mp4", "合集作者", "track01.mp4"), exact["target"])

        # Mount health checks ALL profile target roots
        self.config.channel_profiles.append(
            organizer.normalize_channel_profile(
                {
                    "id": "missing_prof",
                    "name": "缺失目录",
                    "channels": ["不存在频道"],
                    "target_root": os.path.join(self.root, "does_not_exist"),
                }
            )
        )
        health = organizer.check_mount_health(self.config)
        self.assertFalse(health["ok"])
        self.assertIn("does_not_exist", health["error"])

    def test_direct_channel_binding_on_media_rules_and_conflict_detection(self):
        self.config.download_root = os.path.join(self.root, "downloads")
        asmr_root = os.path.join(self.root, "asmr_lib")
        private_root = os.path.join(self.root, "private_lib")
        os.makedirs(os.path.join(asmr_root, "mp3", "阮糖"), exist_ok=True)
        os.makedirs(os.path.join(asmr_root, "mp4", "阮糖"), exist_ok=True)
        os.makedirs(private_root, exist_ok=True)

        self.config.media_rules = [
            organizer.normalize_media_rule(
                {
                    "id": "asmr_audio",
                    "name": "ASMR 音频",
                    "kind": "audio",
                    "layout": "by_author",
                    "sub_dir": "mp3",
                    "target_root": asmr_root,
                    "channels": ["鲸落ASMR"],
                }
            ),
            organizer.normalize_media_rule(
                {
                    "id": "asmr_video",
                    "name": "ASMR 视频",
                    "kind": "video",
                    "layout": "by_author",
                    "sub_dir": "mp4",
                    "target_root": asmr_root,
                    "channels": ["鲸落ASMR"],
                }
            ),
            organizer.normalize_media_rule(
                {
                    "id": "private_video",
                    "name": "私密视频",
                    "kind": "video",
                    "layout": "by_channel",
                    "sub_dir": "",
                    "target_root": private_root,
                    "channels": ["私密频道A"],
                }
            ),
        ]
        # Same channel in audio rule + video rule does NOT conflict
        self.assertEqual([], organizer.find_media_rule_channel_conflicts(self.config.media_rules))

        # Same channel in two video rules DOES conflict
        conflicting = list(self.config.media_rules) + [
            organizer.normalize_media_rule(
                {
                    "id": "dup_video",
                    "name": "重复视频规则",
                    "kind": "video",
                    "layout": "flat",
                    "channels": ["鲸落ASMR"],
                }
            )
        ]
        conflicts = organizer.find_media_rule_channel_conflicts(conflicting)
        self.assertEqual(1, len(conflicts))
        self.assertEqual("video", conflicts[0]["kind"])
        self.assertEqual("鲸落ASMR", conflicts[0]["channel"])

        asmr_aud = self._touch(os.path.join(self.config.download_root, "鲸落ASMR", "阮糖 - 哄睡.mp3"))
        asmr_vid = self._touch(
            os.path.join(self.config.download_root, "鲸落ASMR", "阮糖honey 【皮衣的养护手册cos2b】.mp4")
        )
        priv_vid = self._touch(os.path.join(self.config.download_root, "私密频道A", "secret_01.mp4"))
        organizer.enqueue_downloaded_file(asmr_aud, chat_title="鲸落ASMR")
        organizer.enqueue_downloaded_file(asmr_vid, chat_title="鲸落ASMR")
        organizer.enqueue_downloaded_file(priv_vid, chat_title="私密频道A")

        plan = organizer.build_plan(self.config)
        by_name = {e["filename"]: e for e in plan["entries"]}

        self.assertEqual(
            os.path.join(asmr_root, "mp3", "阮糖", "阮糖 - 哄睡.mp3"),
            by_name["阮糖 - 哄睡.mp3"]["target"],
        )
        self.assertEqual("asmr_audio", by_name["阮糖 - 哄睡.mp3"]["rule_id"])

        self.assertEqual("阮糖", by_name["阮糖honey 【皮衣的养护手册cos2b】.mp4"]["author"])
        self.assertEqual(
            os.path.join(asmr_root, "mp4", "阮糖", "阮糖honey 【皮衣的养护手册cos2b】.mp4"),
            by_name["阮糖honey 【皮衣的养护手册cos2b】.mp4"]["target"],
        )
        self.assertEqual("asmr_video", by_name["阮糖honey 【皮衣的养护手册cos2b】.mp4"]["rule_id"])

        self.assertEqual(
            os.path.join(private_root, "私密频道A", "secret_01.mp4"),
            by_name["secret_01.mp4"]["target"],
        )
        self.assertEqual("private_video", by_name["secret_01.mp4"]["rule_id"])

    def test_real_world_script_boundary_noise_dir_and_title_brackets(self):
        for name in (
            "阮糖",
            "亭子ww",
            "菲比啾比",
            "Puffin",
            "Soly",
            "ASMR R",
            "周童潼",
            "椰子",
            "甜菜小怡",
            "秋水",
            "枣子姐",
            "Angel",
            "温舒蕾",
            "兔儿星",
            "小一熟了",
            "Ku100",
        ):
            os.makedirs(os.path.join(self.sync_root, "mp4", name), exist_ok=True)

        idx = organizer._build_author_index(self.config)
        self.assertNotIn("ku100", idx.canonical)

        cases = [
            ("阮糖honey 【皮衣的养护手册cos2b】.mp4", "阮糖"),
            ("阮糖honey 【蕾米埃尔cos无人声贴贴】.mp4", "阮糖"),
            ("阮糖8月 jk学妹的课间嬉弄.mp4", "阮糖"),
            ("阮糖九月 阮兔兔的特别回馈.mp4", "阮糖"),
            ("#亭子ww【Ku100】白夜凛音 推荐巨制！.mp4", "亭子ww"),
            ("3544 - 菲比啾比让你看个够①+②【Ku100】.mp4", "菲比啾比"),
            ("ASMR    R_E_STUDIO Puffin  小心半夜鬼壓床 p2.mp4", "Puffin"),
            ("Soly-ASMR      R_E_STUDIO  事前清晨.mp4", "Soly"),
            ("周童潼_ASMR_R_E_STUDIO_答谢会.mp4", "周童潼"),
            ("#其实是椰子啦 ku回归掏耳舔耳口腔音.mp4", "椰子"),
            ("#是甜菜小怡  私人定制 内衣揉胸刮擦.mp4", "甜菜小怡"),
            ("#ASMR    #aki秋水    纳西妲小视频.mp4", "秋水"),
            ("KU100枣子姐的腿，唇+限定.mp4", "枣子姐"),
            ("4245 - Angel闭上眼睛，很快就能睡着.mp4", "Angel"),
            ("温舒蕾ASMR剧情.mp4", "温舒蕾"),
            ("兔儿星黑色qq服 .mp4", "兔儿星"),
            ("超火：小一熟了《上门回收》.mp4", "小一熟了"),
        ]
        for filename, expected in cases:
            author, _, _ = organizer._resolve_filename_author(
                filename, idx, self.config.source_markers
            )
            self.assertEqual(expected, author, f"Failed for {filename}")

    def test_mp3_id3_tag_diff_detected_as_duplicate_and_drop_source(self):
        def make_id3v2(payload: bytes) -> bytes:
            size = len(payload)
            synchsafe = bytes(
                [
                    (size >> 21) & 0x7F,
                    (size >> 14) & 0x7F,
                    (size >> 7) & 0x7F,
                    size & 0x7F,
                ]
            )
            return b"ID3\x03\x00\x00" + synchsafe + payload

        audio_frames = b"\xff\xfb\x90\x64" + (b"\x11\x22\x33\x44" * 200)
        src_path = os.path.join(self.config.download_root, "ch", "Alice - track.mp3")
        dst_path = os.path.join(self.sync_root, "mp3", "Alice", "Alice - track.mp3")
        os.makedirs(os.path.dirname(src_path), exist_ok=True)
        os.makedirs(os.path.dirname(dst_path), exist_ok=True)

        # Source has small ID3v2; library copy has much larger ID3v2 (cover art) + ID3v1 tail
        with open(src_path, "wb") as fh:
            fh.write(make_id3v2(b"small-tag") + audio_frames)
        with open(dst_path, "wb") as fh:
            fh.write(make_id3v2(b"X" * 4096) + audio_frames + b"TAG" + b"\x00" * 125)

        is_dup, mode = organizer._compare_media_content(src_path, dst_path)
        self.assertTrue(is_dup)
        self.assertEqual("mp3_audio", mode)

        # Different audio bytes must NOT match
        diff_path = os.path.join(self.root, "diff.mp3")
        with open(diff_path, "wb") as fh:
            fh.write(make_id3v2(b"small-tag") + b"\xff\xfb\x90\x64" + (b"\x99" * 800))
        self.assertFalse(organizer._files_have_identical_content(src_path, diff_path))

        # Dedupe executes safely with backup
        organizer.enqueue_downloaded_file(src_path, chat_title="ch")
        plan = organizer.build_plan(self.config)
        entry = [e for e in plan["entries"] if e["filename"] == "Alice - track.mp3"][0]
        self.assertTrue(entry["conflict"])
        self.assertTrue(entry["duplicate"])
        self.assertIn("音频内容完全一致", entry["reason"])

        exec_res = organizer.execute_plan(self.config, entry_ids=[entry["id"]], conflict_policy="dedupe")
        self.assertTrue(exec_res["ok"])
        self.assertFalse(os.path.exists(src_path))
        self.assertTrue(os.path.exists(dst_path))
        self.assertTrue(os.path.isfile(exec_res["results"][0]["backup"]))

        # drop_source backs up and removes even a non-duplicate conflicting source
        src2 = os.path.join(self.config.download_root, "ch", "Alice - track.mp3")
        with open(src2, "wb") as fh:
            fh.write(make_id3v2(b"small-tag") + b"\xff\xfb\x90\x64" + (b"\x77" * 500))
        organizer.enqueue_downloaded_file(src2, chat_title="ch")
        plan2 = organizer.build_plan(self.config)
        entry2 = [e for e in plan2["entries"] if e["filename"] == "Alice - track.mp3"][0]
        self.assertTrue(entry2["conflict"])
        self.assertFalse(entry2["duplicate"])

        exec_res2 = organizer.execute_plan(
            self.config, entry_ids=[entry2["id"]], conflict_policy="drop_source"
        )
        self.assertTrue(exec_res2["ok"])
        self.assertFalse(os.path.exists(src2))
        self.assertTrue(os.path.exists(dst_path))
        self.assertTrue(os.path.isfile(exec_res2["results"][0]["backup"]))

    def test_caption_leading_hashtag_hash_author_and_asmr_filename_prefix(self):
        os.makedirs(os.path.join(self.sync_root, "mp4", "Nana困薯"), exist_ok=True)
        idx = organizer._build_author_index(self.config)

        # Filename "<Author>ASMR" pattern works even without captions
        self.assertEqual(
            "柔柔",
            organizer._resolve_filename_author("柔柔ASMR.mp4", idx, self.config.source_markers)[0],
        )
        self.assertEqual(
            "苏恩惠",
            organizer._resolve_filename_author("苏恩惠ASMR .mp4", idx, self.config.source_markers)[0],
        )
        self.assertEqual(
            "Nana困薯",
            organizer._resolve_filename_author(
                "困薯啦ASMR   波点灰丝 刮擦 脚尖弹丝.mp4", idx, self.config.source_markers
            )[0],
        )

        # Leading "#Author" captions resolve brand-new authors & existing aliases, ignoring "#未知"
        cap_cases = [
            ("#贝拉   含住你的耳朵不松开", "贝拉"),
            ("#小喵煮面  刺激鼓膜的深海口腔音21min", "小喵煮面"),
            ("#小灿助眠    12.15教学亲亲", "小灿助眠"),
            ("#柔柔ASMR    节奏拍手控制", "柔柔"),
            ("#困薯啦    波点灰丝 刮擦", "Nana困薯"),
            ("#一色雨   便利店小偷", "一色雨"),
            ("#蛇蛇   魅魔姐姐的激烈舔耳", "蛇蛇"),
            ("#richyaya鸭鸭   舌头舔墨镜", "richyaya鸭鸭"),
            ("#抽象美味蛋黄派   指尖触发", "抽象美味蛋黄派"),
            ("作者：#Vast3D #Vastt3D\n期数：2026.12.22", "Vast3D"),
            ("#未知   女友 叫宝宝", ""),
        ]
        for caption, expected in cap_cases:
            author, _, _ = organizer._resolve_caption_author(
                caption, idx, self.config.source_markers
            )
            self.assertEqual(expected, author, f"Failed for caption: {caption}")
