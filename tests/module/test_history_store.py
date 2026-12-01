"""Tests for SQLite persistent history, analytics, and global deduplication."""
import os
import tempfile
import unittest

from module import history_store


class HistoryStoreTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "history.db")
        history_store.configure(self.db_path)

    def tearDown(self):
        history_store.close()
        self.tmp.cleanup()

    def test_record_download_dedup_lookup_and_delete_fingerprint(self):
        history_store.record_download(
            chat_id=-1001,
            chat_title="频道A",
            message_id=10,
            filename="Alice - rain.mp3",
            save_path="/downloads/Alice - rain.mp3",
            media_type="audio",
            file_size=2048,
            file_unique_id="AgAD_UNIQUE_1",
            status="success",
        )

        dup = history_store.find_duplicate_by_unique_id("AgAD_UNIQUE_1")
        self.assertIsNotNone(dup)
        self.assertEqual("Alice - rain.mp3", dup["filename"])
        self.assertEqual("频道A", dup["chat_title"])

        # Record a deduplicated skip for analytics savings
        history_store.record_download(
            chat_id=-1002,
            chat_title="频道B",
            message_id=99,
            filename="renamed.mp3",
            media_type="audio",
            file_size=2048,
            file_unique_id="AgAD_UNIQUE_1",
            status="duplicate",
            reason="全局去重跳过",
        )

        fps = history_store.list_fingerprints(query="UNIQUE_1")
        self.assertEqual(1, fps["total"])

        deleted = history_store.delete_fingerprint("AgAD_UNIQUE_1")
        self.assertTrue(deleted["ok"])
        self.assertIsNone(history_store.find_duplicate_by_unique_id("AgAD_UNIQUE_1"))

    def test_query_history_and_analytics(self):
        history_store.record_download(
            chat_id=-1001,
            chat_title="频道A",
            message_id=1,
            filename="track1.mp3",
            file_size=1024,
            file_unique_id="UID_1",
            status="success",
        )
        history_store.record_download(
            chat_id=-1001,
            chat_title="频道A",
            message_id=2,
            filename="track2.mp4",
            file_size=4096,
            file_unique_id="UID_2",
            status="failed",
            reason="TimeoutError",
        )
        history_store.record_download(
            chat_id=-1002,
            chat_title="频道B",
            message_id=3,
            filename="dup.mp3",
            file_size=1024,
            file_unique_id="UID_1",
            status="duplicate",
            reason="全局去重跳过",
        )
        history_store.record_organize(
            batch_id="20261201-150000",
            filename="track1.mp3",
            kind="audio",
            author="Alice",
            channel_folder="频道A",
            source="/downloads/track1.mp3",
            target="/lib/mp3/Alice/track1.mp3",
            status="done",
            file_size=1024,
            sha256="abc123",
        )

        dl = history_store.query_download_history(status="failed", query="track2")
        self.assertEqual(1, dl["total"])
        self.assertEqual("track2.mp4", dl["items"][0]["filename"])

        org = history_store.query_organize_history(query="Alice")
        self.assertEqual(1, org["total"])
        self.assertEqual("Alice", org["items"][0]["author"])

        analytics = history_store.get_analytics(days=7)
        self.assertEqual(7, len(analytics["daily"]))
        self.assertEqual(1, analytics["totals"]["success"])
        self.assertEqual(1, analytics["totals"]["failed"])
        self.assertEqual(1, analytics["totals"]["dedup_saved_count"])
        self.assertEqual(1024, analytics["totals"]["dedup_saved_bytes"])
        self.assertEqual(1, analytics["totals"]["organized_done"])
        self.assertEqual("频道A", analytics["top_channels"][0]["chat_title"])
