"""Tests for the notification dispatcher (Webhook, Bark, Feishu, Telegram)."""
import unittest
from unittest import mock

from module import notifier


class NotifierTestCase(unittest.TestCase):
    def setUp(self):
        self.original = notifier.get_config()
        notifier.reset_cooldowns()

    def tearDown(self):
        notifier.configure(self.original)
        notifier.reset_cooldowns()

    def test_disabled_or_unconfigured_notifier_skips_cleanly(self):
        cfg = notifier.NotifyConfig()
        cfg.enable = False
        res = notifier.send_notification("title", "body", config=cfg)
        self.assertFalse(res["ok"])
        self.assertEqual(0, res["sent"])

        res_force = notifier.send_notification("title", "body", force=True, config=cfg)
        self.assertFalse(res_force["ok"])
        self.assertIn("尚未配置", res_force["message"])

    def test_sends_to_multiple_channels_and_respects_cooldown(self):
        cfg = notifier.NotifyConfig()
        cfg.enable = True
        cfg.bark_url = "https://api.day.app/testkey"
        cfg.feishu_webhook = "https://open.feishu.cn/open-apis/bot/v2/hook/test"
        cfg.webhook_url = "https://example.com/hook"
        cfg.telegram_bot_token = "123:abc"
        cfg.telegram_chat_id = "999"

        with mock.patch.object(notifier, "_post_json") as post_mock:
            res = notifier.send_notification(
                "CD2 掉挂载",
                "sentinel missing",
                event="mount_blocked",
                cooldown_key="mount:test",
                config=cfg,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(4, res["sent"])
            self.assertEqual(4, post_mock.call_count)

            # Same cooldown key within cooldown window is suppressed
            suppressed = notifier.send_notification(
                "CD2 掉挂载",
                "sentinel missing",
                event="mount_blocked",
                cooldown_key="mount:test",
                config=cfg,
            )
            self.assertFalse(suppressed["ok"])
            self.assertEqual(0, suppressed["sent"])
            self.assertEqual(4, post_mock.call_count)
