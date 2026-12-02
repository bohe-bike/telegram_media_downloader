"""Unit tests for safe post-download archive extraction and organizer handoff."""
import os
import tempfile
import unittest
import zipfile

from module import archive, organizer


class ArchiveExtractorTestCase(unittest.TestCase):
    def setUp(self):
        self._orig_org = organizer.get_config()
        self._orig_arc = archive.get_config()

    def tearDown(self):
        organizer.configure(self._orig_org)
        organizer.reset()
        archive.configure(self._orig_arc)

    def test_is_archive_file_handles_multipart_safely(self):
        self.assertTrue(archive.is_archive_file("album.zip"))
        self.assertTrue(archive.is_archive_file("pack.7z"))
        self.assertTrue(archive.is_archive_file("bundle.part1.rar"))
        self.assertTrue(archive.is_archive_file("bundle.7z.001"))
        self.assertFalse(archive.is_archive_file("bundle.part2.rar"))
        self.assertFalse(archive.is_archive_file("bundle.7z.002"))
        self.assertFalse(archive.is_archive_file("bundle.r00"))
        self.assertFalse(archive.is_archive_file("track.mp3"))

    def test_extract_zip_blocks_zipslip_and_enqueues_media_to_organizer(self):
        with tempfile.TemporaryDirectory() as tmp:
            downloads = os.path.join(tmp, "downloads", "ChanA")
            library = os.path.join(tmp, "library")
            os.makedirs(downloads, exist_ok=True)
            os.makedirs(library, exist_ok=True)

            zip_path = os.path.join(downloads, "pack01.zip")
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("sub/[Alice] track01.mp3", b"fake-mp3-data")
                zf.writestr("../../evil_escape.mp3", b"malicious")

            org_cfg = organizer.OrganizeConfig()
            org_cfg.enable = True
            org_cfg.sync_root = library
            org_cfg.download_root = os.path.join(tmp, "downloads")
            org_cfg.plan_file = os.path.join(tmp, "plan.json")
            org_cfg.scan_download_root = False
            org_cfg.scan_library_roots = False
            organizer.configure(org_cfg)
            organizer.reset()

            arc_cfg = archive.ArchiveConfig()
            arc_cfg.enable = True
            arc_cfg.enqueue_to_organizer = True
            arc_cfg.delete_after_extract = True

            res = archive.extract_archive(
                zip_path,
                chat_title="ChanA",
                caption="作者: Alice",
                config=arc_cfg,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(1, len(res["extracted_media"]))
            self.assertEqual(1, res["enqueued"])
            self.assertTrue(res["deleted"])
            self.assertFalse(os.path.exists(zip_path))
            # ZipSlip path must not escape into parent directories
            self.assertFalse(os.path.exists(os.path.join(tmp, "evil_escape.mp3")))

            plan = organizer.build_plan()
            self.assertEqual(1, len(plan["entries"]))
            self.assertEqual("Alice", plan["entries"][0]["author"])

    def test_scan_and_extract_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            sub = os.path.join(tmp, "ChanB")
            os.makedirs(sub, exist_ok=True)
            zip_path = os.path.join(sub, "set.zip")
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("clip.mp4", b"video-bytes")

            arc_cfg = archive.ArchiveConfig()
            arc_cfg.enable = True
            arc_cfg.enqueue_to_organizer = False
            arc_cfg.delete_after_extract = False

            res = archive.scan_and_extract_directory(tmp, config=arc_cfg)
            self.assertTrue(res["ok"])
            self.assertEqual(1, res["processed"])
            self.assertEqual(1, res["succeeded"])
            self.assertEqual(1, res["extracted_media_count"])
            self.assertTrue(os.path.isfile(os.path.join(sub, "set", "clip.mp4")))


if __name__ == "__main__":
    unittest.main()
