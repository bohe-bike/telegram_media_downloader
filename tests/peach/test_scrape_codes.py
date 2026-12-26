import csv
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = str(Path(__file__).resolve().parents[2])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from module.peach.classifier import (
    ANIMATION,
    INBOX,
    SCRAPABLE,
    SOCIAL,
    ScanProgress,
    build_plans,
    classify_video,
    execute_plans,
    review_archived_codes,
    run_undo,
    video_folder,
    video_type,
)
from module.peach.scrape_codes import detect_scrape_code, identify_code


class CodeTests(unittest.TestCase):
    def test_video_categories_use_content_before_distribution_channel(self):
        for name, folders, expected in (
            ("SSIS-123", ("tg",), SCRAPABLE),
            ("MMD demo", ("tg",), ANIMATION),
            ("ＶＡＭ_123", ("x",), ANIMATION),
            ("clip", ("Telegram", "Iwara"), ANIMATION),
            ("short-123", ("主播",), SOCIAL),
            ("VIDEO_1000", ("X",), SOCIAL),
            ("直播片段", ("杂项",), SOCIAL),
            ("mix x 1080", ("杂项",), INBOX),
            ("vampire", ("杂项",), INBOX),
            ("PH-123", ("杂项",), INBOX),
        ):
            with self.subTest(name=name, folders=folders):
                self.assertEqual(video_type(name, folders).category, expected)

    def test_youtube_platform_hint_and_priority(self):
        for name, folders in (
            ("clip", ("youtube",)),
            ("clip", ("油管搬运",)),
            ("youtu.be demo", ("杂项",)),
        ):
            with self.subTest(name=name, folders=folders):
                res = video_type(name, folders)
                self.assertEqual(res.category, SOCIAL)
                self.assertIn("来源平台 youtube", res.reason)

        # 动漫优先级高于 youtube
        self.assertEqual(video_type("MMD clip", ("youtube",)).category, ANIMATION)
        # 已归档动漫不被 youtube 推翻
        self.assertEqual(
            video_type("clip", ("youtube",), archived_category=ANIMATION).category,
            INBOX,
        )

    def test_extra_hint_low_priority_and_safety(self):
        # 主文件名/目录都未命中时，extra_hint 可补充识别
        r_code = video_type("clip_001", ("misc",), extra_hint="今日分享 SSIS-123 中文字幕")
        self.assertEqual(r_code.category, SCRAPABLE)
        self.assertEqual(r_code.code, "SSIS-123")
        self.assertIn("正文/简介含", r_code.reason)

        r_anim = video_type("clip_002", ("misc",), extra_hint="作者用 Blender 做的 3D 短片")
        self.assertEqual(r_anim.category, ANIMATION)
        self.assertIn("正文/简介含", r_anim.reason)

        r_social = video_type("clip_003", ("misc",), extra_hint="今日自拍 vlog")
        self.assertEqual(r_social.category, SOCIAL)
        self.assertIn("正文/简介含", r_social.reason)

        r_yt = video_type("clip_004", ("misc",), extra_hint="搬运自 youtu.be/abc")
        self.assertEqual(r_yt.category, SOCIAL)
        self.assertIn("正文/简介含平台 youtube", r_yt.reason)

        # 平台目录不覆盖正文中的动漫/MMD或社媒特征
        r_tg_mmd = video_type("clip", ("tg-news",), extra_hint="#MMD")
        self.assertEqual(r_tg_mmd.category, ANIMATION)
        self.assertIn("正文/简介含", r_tg_mmd.reason)
        self.assertFalse(r_tg_mmd.review)

        r_tg_code = video_type("clip", ("tg-news",), extra_hint="分享 SSIS-777")
        self.assertEqual(r_tg_code.category, SCRAPABLE)
        self.assertEqual(r_tg_code.code, "SSIS-777")

        # 不推翻已有明确分类
        self.assertEqual(
            video_type("MMD demo", ("misc",), extra_hint="推荐 SSIS-123").category,
            ANIMATION,
        )
        # 正文含多个杂乱番号时不强行归为 SCRAPABLE，且必须进入待核对而非落入 TG 平台兜底
        r_multi = video_type("clip_005", ("misc",), extra_hint="SSIS-123 和 SONE-321 混剪")
        self.assertEqual(r_multi.category, INBOX)
        self.assertTrue(r_multi.review)

        r_tg_multi = video_type("clip", ("tg",), extra_hint="SSIS-123 ABP-888")
        self.assertEqual(r_tg_multi.category, INBOX)
        self.assertTrue(r_tg_multi.review)

        # 主文件名含多个番号时不采信正文单个番号，也不被平台目录自动放行
        r_fn_multi = video_type("SSIS-123 SONE-321", ("tg",), extra_hint="SSIS-123")
        self.assertEqual(r_fn_multi.category, INBOX)
        self.assertTrue(r_fn_multi.review)

        # 主文件名与正文番号冲突时进入待核对
        r_conflict = video_type("SSIS-123", ("tg",), extra_hint="ABP-888")
        self.assertEqual(r_conflict.category, INBOX)
        self.assertTrue(r_conflict.review)

    def test_video_folder_source_tag_by_author_and_traversal_guard(self):
        target = Path("/lib")
        rel = Path("2026")
        self.assertEqual(
            video_folder(target, SCRAPABLE, "@alice", rel, source_tag="tg"),
            target / SCRAPABLE,
        )
        self.assertEqual(
            video_folder(target, SOCIAL, "@alice", rel, source_tag="tg", by_author=True),
            target / SOCIAL / "tg" / "@alice" / rel,
        )
        self.assertEqual(
            video_folder(target, SOCIAL, "@alice", rel, source_tag="x", by_author=False),
            target / SOCIAL / "x" / rel,
        )
        self.assertEqual(
            video_folder(target, ANIMATION, "@alice", Path(), source_tag="youtube", by_author=False),
            target / ANIMATION,
        )
        self.assertEqual(
            video_folder(target, ANIMATION, "@alice", rel, source_tag="youtube", by_author=True),
            target / ANIMATION / "@alice" / rel,
        )
        self.assertEqual(
            video_folder(target, INBOX, "@alice", rel, source_tag="tg", by_author=True),
            target / INBOX / "@alice" / rel,
        )
        self.assertEqual(
            video_folder(target, INBOX, "@alice", rel, source_tag="tg", by_author=False),
            target / INBOX / rel,
        )

        # 防止 .. 越界
        safe_dst = video_folder(target, SOCIAL, "../../evil", Path(), source_tag="../tg")
        self.assertNotIn("..", safe_dst.parts)
        with self.assertRaises(ValueError):
            video_folder(target, SOCIAL, "@alice", Path("../escape"), source_tag="tg")

        # classify_video 透传 source_tag / extra_hint / by_author
        with tempfile.TemporaryDirectory() as tmp:
            src_root = Path(tmp) / "channel_a"
            src_root.mkdir()
            vid = src_root / "clip.mp4"
            vid.touch()
            cat, folder, code, reason, _ = classify_video(
                vid,
                src_root,
                Path(tmp) / "vault",
                source_tag="tg",
                extra_hint="今日自拍分享",
                by_author=True,
            )
            self.assertEqual(cat, SOCIAL)
            self.assertEqual(code, "")
            self.assertIn("正文/简介含", reason)
            self.assertEqual(folder, Path(tmp) / "vault" / SOCIAL / "tg" / "channel_a")

    def test_archive_review_compares_all_three_categories(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            library = root / "library"
            for category, name in (
                (SOCIAL, "tg/MMD-clip.mp4"), (SOCIAL, "tg/MMD-clip.zh.srt"),
                (SOCIAL, "SSIS-123.mp4"), (ANIMATION, "主播直播.mp4"),
                (ANIMATION, "tg/clip.mp4"), (ANIMATION, "manual.mp4"),
                (INBOX, "微博/short-123.mp4"), (INBOX, "unknown.mp4"),
                (SCRAPABLE, "Iwara demo.mp4"),
            ):
                path = library / category / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            plans = review_archived_codes(root, root / "sources", library, ScanProgress())
            self.assertEqual({p.src.name: p.category for p in plans}, {
                "MMD-clip.mp4": ANIMATION, "MMD-clip.zh.srt": ANIMATION,
                "SSIS-123.mp4": SCRAPABLE, "主播直播.mp4": SOCIAL,
                "short-123.mp4": SOCIAL, "Iwara demo.mp4": ANIMATION,
            })
            self.assertTrue(all(p.src.exists() and not p.dst.exists() for p in plans))

    def test_known_series_and_formats(self):
        for name, expected in {
            "ＳＳＩＳ－１２３-C": "SSIS-123",
            "【sone456】": "SONE-456",
            "VIDEO_2024 ipx.123": "IPX-123",
            "300mium_1234": "300MIUM-1234",
            "fc2 ppv 1234567": "FC2-PPV-1234567",
            "1pondo-010123_001": "1PONDO-010123-001",
            "HEYZO_1234": "HEYZO-1234",
            "T28-123": "T28-123",
            "JUL-123": "JUL-123",
            "SSIS-123 SSIS_123": "SSIS-123",
        }.items():
            with self.subTest(name=name):
                self.assertEqual(detect_scrape_code(name), expected)

    def test_serials_and_ambiguous_names(self):
        for name in ("SHORT-101", "self_12345", "xyz_1234", "clip VIDEO_1234",
                     "AV1-1080p", "IMG_2024", "xxxSSIS-123", "SSIS-123abc",
                     "2024-123", "JUL-2024", "300FAKE-1234", "FC2-PPV-123"):
            with self.subTest(name=name):
                self.assertIsNone(detect_scrape_code(name))
        self.assertTrue(identify_code("UNKNOWN-123").review)
        self.assertTrue(identify_code("SSIS-123 SONE-321").review)
        self.assertIsNone(detect_scrape_code("SSIS-123 SONE-321"))

    def test_ordinary_import_separates_ads_from_codes(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "tg"
            source.mkdir()
            for name in ("video_1234.mp4", "SSIS-123.com@SELF_12345.mp4", "SSIS-456.mp4", "SSIS-456.nfo"):
                (source / name).touch()
            plans = build_plans([source], Path(temp) / "library", clean_names=False, skip_exact_dups=False)
            self.assertEqual({p.src.name for p in plans if p.category == SCRAPABLE},
                             {"SSIS-456.mp4", "SSIS-456.nfo"})
            self.assertEqual(sum(p.category == "02_素人_社媒" for p in plans), 2)

    def test_archive_review_in_both_directions_and_undo(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            library = root / "library"
            numbered = library / SCRAPABLE
            inbox = library / "04_待整理_Inbox"
            numbered.mkdir(parents=True)
            inbox.mkdir()
            for name in ("SELF_12345.mp4", "SELF_12345.nfo", "SELF_12345.nfo.bak",
                         "SELF_12345.zh.srt", "SELF_12345-poster.jpg", "SSIS-123.mp4",
                         "SSIS-123.mkv", "manual.mp4"):
                (numbered / name).touch()
            (inbox / "SSIS-123.mp4").touch()
            (inbox / "IPX123.mkv").touch()
            source = root / "sources"
            with (root / "undo_log_old.csv").open("w", newline="", encoding="utf-8") as stream:
                writer = csv.writer(stream)
                writer.writerow(["current_path", "original_path"])
                writer.writerow([str(numbered / "SELF_12345.mp4"), str(source / "tg" / "SELF_12345.mp4")])
            plans = review_archived_codes(root, source, library, ScanProgress())
            self.assertEqual(sum(p.status == "REVIEW" for p in plans), 1)
            self.assertEqual(sum(p.category == SCRAPABLE for p in plans), 1)
            group = [p for p in plans if p.video_group == str(numbered / "SELF_12345.mp4")]
            self.assertEqual(len(group), 5)
            self.assertTrue(all(p.category == "02_素人_社媒" for p in group))
            log = root / "undo_log_codes_test.csv"
            self.assertEqual(execute_plans(group, log, cleanup_empty_subdirs=False)[:2], (5, 0))
            self.assertTrue((numbered / "manual.mp4").exists())
            self.assertTrue(all(p.dst.exists() for p in group))
            self.assertEqual(run_undo(log, source, library)[:2], (5, 0))
            self.assertTrue(all(p.src.exists() for p in group))


if __name__ == "__main__":
    unittest.main()
