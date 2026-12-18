import subprocess
import unittest
from unittest.mock import patch

from host_ble_bridge import macos_host as host


@patch.object(host.sys, "platform", "darwin")
class ForegroundTests(unittest.TestCase):
    @patch.object(host.subprocess, "run")
    def test_each_poll_reads_new_process_and_never_reuses_last_on_error(self, run):
        run.side_effect = [
            subprocess.CompletedProcess([], 0, '["Gemini","com.google.GeminiMacOS",11,"Chat"]'),
            subprocess.CompletedProcess([], 0, '["每日英语听力","com.eusoft.ting.en",22,""]'),
            subprocess.TimeoutExpired("osascript", 1),
        ]
        self.assertEqual(host.get_macos_active_window()["app_name"], "Gemini")
        self.assertEqual(host.get_macos_active_window()["bundle_id"], "com.eusoft.ting.en")
        failed = host.get_macos_active_window()
        self.assertFalse(failed["ok"])
        self.assertNotIn("app_name", failed)

    @patch.object(host, "get_macos_browser_tab", return_value=("Old tab", "https://example.com/"))
    @patch.object(host, "_frontmost_app")
    def test_switch_during_tab_read_discards_previous_browser_data(self, front, tab):
        front.side_effect = [("Safari", "com.apple.Safari", 1, "Browser"), ("每日英语听力", "com.eusoft.ting.en", 2, "Lesson")]
        win = host.get_macos_active_window()
        self.assertEqual((win["app_name"], win["tab_title"], win["tab_url"]), ("每日英语听力", "", ""))
        self.assertEqual(win["window_title"], "Lesson")
        tab.assert_called_once_with("Safari")

    @patch.object(host, "get_macos_browser_tab", return_value=("Lesson", "https://ting.eudic.net/"))
    @patch.object(host, "_frontmost_app", return_value=("Safari", "com.apple.Safari", 1, "Browser"))
    def test_stable_browser_keeps_tab(self, front, tab):
        self.assertEqual(host.get_macos_active_window()["tab_title"], "Lesson")
