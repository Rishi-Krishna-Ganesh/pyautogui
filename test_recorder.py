"""Unit and smoke tests for recorder_engine and app."""

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from recorder_engine import (
    AutomationConfig,
    LectureRecorderEngine,
    compute_image_diff,
    parse_hotkey,
    rgb_matches,
)


class TestRecorderEngine(unittest.TestCase):
    def test_config_roundtrip(self) -> None:
        cfg = AutomationConfig(
            lecture_count=3,
            obs_start_hotkey="ctrl+shift+f9",
            obs_stop_hotkey="ctrl+shift+f10",
            play_pos=(100, 200),
            next_pos=(500, 600),
            watch_region=(10, 20, 300, 400),
            watch_pixel=(50, 60),
            target_rgb=(12, 34, 56),
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cfg.json"
            cfg.save(path)
            loaded = AutomationConfig.load(path)
        self.assertEqual(cfg, loaded)

    def test_parse_hotkey(self) -> None:
        self.assertEqual(parse_hotkey("Control + Shift + F9"), ["ctrl", "shift", "f9"])
        self.assertEqual(parse_hotkey("F10"), ["f10"])

    def test_image_diff_and_rgb(self) -> None:
        a = Image.new("RGB", (20, 20), (10, 20, 30))
        b = Image.new("RGB", (20, 20), (10, 20, 30))
        c = Image.new("RGB", (20, 20), (110, 120, 130))
        self.assertEqual(compute_image_diff(a, b), 0.0)
        self.assertAlmostEqual(compute_image_diff(a, c), 100.0)
        self.assertTrue(rgb_matches((100, 105, 95), (100, 100, 100), 10))
        self.assertFalse(rgb_matches((100, 125, 95), (100, 100, 100), 10))

    @patch("recorder_engine.send_hotkey")
    @patch("recorder_engine.pyautogui.click")
    @patch("recorder_engine.grab_region")
    def test_still_screen_loop(self, mock_grab, mock_click, mock_hotkey) -> None:
        still_img = Image.new("RGB", (10, 10), (0, 0, 0))
        mock_grab.return_value = still_img

        results: list[tuple[bool, str]] = []
        cfg = AutomationConfig(
            lecture_count=2,
            obs_start_hotkey="f9",
            obs_stop_hotkey="f10",
            play_pos=(10, 10),
            next_pos=(20, 20),
            detection_mode="still_screen",
            watch_region=(0, 0, 10, 10),
            still_seconds=0.1,
            min_lecture_seconds=0.0,
            poll_interval=0.05,
            startup_delay=0.0,
            between_delay=0.0,
        )
        engine = LectureRecorderEngine(
            cfg,
            on_finished=lambda ok, msg: results.append((ok, msg)),
        )
        engine.start()
        deadline = time.monotonic() + 5.0
        while engine.is_running and time.monotonic() < deadline:
            time.sleep(0.05)

        self.assertFalse(engine.is_running)
        self.assertEqual(results, [(True, "Completed 2 lecture(s).")])
        self.assertEqual(mock_hotkey.call_count, 4)  # start/stop x 2
        self.assertEqual(mock_click.call_count, 3)  # play x 2 + next x 1

    def test_gui_smoke(self) -> None:
        from app import LectureRecorderApp

        app = LectureRecorderApp()
        app.update_idletasks()
        app._on_close()


if __name__ == "__main__":
    unittest.main()
