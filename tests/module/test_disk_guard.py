"""Unit tests for local disk watermark monitor and auto-pause/resume hysteresis."""
import collections
import unittest
from unittest import mock

from module import disk_guard, download_stat, notifier
from module.download_stat import DownloadState

_Usage = collections.namedtuple("usage", ["total", "used", "free"])


class DiskGuardTestCase(unittest.TestCase):
    def setUp(self):
        self._orig_cfg = disk_guard.get_config()
        self._orig_state = download_stat.get_download_state()
        disk_guard.clear_guard_pause()
        download_stat.set_download_state(DownloadState.Downloading)

    def tearDown(self):
        disk_guard.configure(self._orig_cfg)
        disk_guard.clear_guard_pause()
        download_stat.set_download_state(self._orig_state)

    def test_hysteresis_auto_pause_and_auto_resume(self):
        cfg = disk_guard.assign_disk_guard_config(
            disk_guard.DiskGuardConfig(),
            {
                "enable": True,
                "min_free_gb": 5.0,
                "resume_free_gb": 8.0,
                "auto_pause": True,
                "auto_resume": True,
            },
        )
        gb = 1024 ** 3

        with mock.patch.object(notifier, "send_notification_async") as mock_notify:
            # 1) Below min_free_gb -> pauses download and fires disk_low alert
            with mock.patch(
                "shutil.disk_usage",
                return_value=_Usage(100 * gb, 97 * gb, 3 * gb),
            ):
                st1 = disk_guard.check_once(path=".", config=cfg)
            self.assertTrue(st1["low"])
            self.assertTrue(st1["paused_by_guard"])
            self.assertEqual(DownloadState.StopDownload, download_stat.get_download_state())
            self.assertEqual("disk_low", mock_notify.call_args.kwargs["event"])

            # 2) Between min_free_gb and resume_free_gb -> remains paused (hysteresis)
            with mock.patch(
                "shutil.disk_usage",
                return_value=_Usage(100 * gb, 94 * gb, 6 * gb),
            ):
                st2 = disk_guard.check_once(path=".", config=cfg)
            self.assertTrue(st2["paused_by_guard"])
            self.assertEqual(DownloadState.StopDownload, download_stat.get_download_state())

            # 3) Above resume_free_gb -> auto-resumes
            with mock.patch(
                "shutil.disk_usage",
                return_value=_Usage(100 * gb, 90 * gb, 10 * gb),
            ):
                st3 = disk_guard.check_once(path=".", config=cfg)
            self.assertFalse(st3["paused_by_guard"])
            self.assertEqual(DownloadState.Downloading, download_stat.get_download_state())

    def test_manual_pause_is_not_overridden_by_disk_guard(self):
        cfg = disk_guard.DiskGuardConfig()
        cfg.enable = True
        cfg.min_free_gb = 5.0
        cfg.resume_free_gb = 8.0
        cfg.auto_resume = True
        download_stat.set_download_state(DownloadState.StopDownload)
        disk_guard.clear_guard_pause()

        gb = 1024 ** 3
        with mock.patch(
            "shutil.disk_usage",
            return_value=_Usage(100 * gb, 50 * gb, 50 * gb),
        ):
            st = disk_guard.check_once(path=".", config=cfg)
        self.assertFalse(st["paused_by_guard"])
        self.assertEqual(DownloadState.StopDownload, download_stat.get_download_state())


if __name__ == "__main__":
    unittest.main()
