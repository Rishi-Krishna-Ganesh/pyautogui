"""Unit and smoke tests for recorder_engine v2 and app v2."""

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from recorder_engine import (
    ActionStep,
    AutomationConfig,
    LectureRecorderEngine,
    compute_changed_percent,
    compute_image_diff,
    format_duration,
    parse_duration_list,
    parse_hotkey,
    rgb_matches,
)


class TestRecorderEngineV2(unittest.TestCase):
    def test_config_roundtrip_and_v1_migration(self) -> None:
        cfg = AutomationConfig(
            lecture_count=3,
            obs_start_hotkey="ctrl+shift+f9",
            obs_stop_hotkey="ctrl+shift+f10",
            key_hold_ms=150,
            start_steps=[ActionStep(kind="click", x=100, y=200, label="Play")],
            next_steps=[
                ActionStep(kind="move", x=500, y=1700, label="Reveal"),
                ActionStep(kind="click", x=550, y=1750, label="Next"),
                ActionStep(kind="wait", seconds=1.5),
            ],
            detection_mode="duration_queue",
            durations_text="1:58:40\n45:20",
            duration_buffer_seconds=5.0,
            watch_region=(10, 20, 300, 400),
            watch_pixel=(50, 60),
            target_rgb=(46, 174, 83),
            reveal_pos=(500, 1700),
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cfg.json"
            cfg.save(path)
            loaded = AutomationConfig.load(path)
        self.assertEqual(cfg, loaded)

        # v1 migration
        v1 = {
            "lecture_count": 5,
            "play_pos": [1441, 904],
            "next_pos": [1442, 958],
            "next_hotkey": "shift+n",
            "detection_mode": "fixed_duration",
            "max_lecture_seconds": 3600,
        }
        migrated = AutomationConfig.from_dict(v1)
        self.assertEqual(migrated.detection_mode, "duration_queue")
        self.assertEqual(migrated.durations_text, "1:00:00")
        self.assertEqual(len(migrated.start_steps), 1)
        self.assertEqual(len(migrated.next_steps), 2)

    def test_duration_parsing(self) -> None:
        self.assertEqual(parse_duration_list("1:58:40\n45:20, 90"), [7120.0, 2720.0, 90.0])
        self.assertEqual(parse_duration_list("1h 2m 3s"), [3723.0])
        self.assertEqual(format_duration(7120), "1:58:40")
        self.assertEqual(format_duration(125), "2:05")

    def test_parse_hotkey(self) -> None:
        self.assertEqual(parse_hotkey("Control + Shift + F9"), ["ctrl", "shift", "f9"])
        self.assertEqual(parse_hotkey("F10"), ["f10"])

    def test_image_diff_changed_pct_and_rgb(self) -> None:
        a = Image.new("RGB", (20, 20), (10, 20, 30))
        b = Image.new("RGB", (20, 20), (10, 20, 30))
        c = Image.new("RGB", (20, 20), (110, 120, 130))
        self.assertEqual(compute_image_diff(a, b), 0.0)
        self.assertAlmostEqual(compute_image_diff(a, c), 100.0)
        self.assertEqual(compute_changed_percent(a, b, 12), 0.0)
        self.assertAlmostEqual(compute_changed_percent(a, c, 12), 100.0)
        self.assertTrue(rgb_matches((46, 174, 83), (50, 170, 90), 10))
        self.assertFalse(rgb_matches((46, 174, 83), (200, 174, 83), 20))

    @patch("recorder_engine.send_hotkey")
    @patch("recorder_engine.run_action_step")
    def test_duration_queue_loop(self, mock_step, mock_hotkey) -> None:
        results: list[tuple[bool, str]] = []
        cfg = AutomationConfig(
            obs_start_hotkey="f9",
            obs_stop_hotkey="f10",
            start_steps=[ActionStep(kind="click", x=10, y=10, label="Play")],
            next_steps=[ActionStep(kind="click", x=20, y=20, label="Next")],
            detection_mode="duration_queue",
            durations_text="0.1\n0.1",
            duration_buffer_seconds=0.0,
            startup_delay=0.0,
            between_delay=0.0,
        )
        engine = LectureRecorderEngine(
            cfg,
            on_finished=lambda ok, msg: results.append((ok, msg)),
        )
        engine.start()
        deadline = time.monotonic() + 8.0
        while engine.is_running and time.monotonic() < deadline:
            time.sleep(0.05)

        self.assertFalse(engine.is_running)
        self.assertEqual(results, [(True, "Completed 2 lecture(s).")])
        self.assertEqual(mock_hotkey.call_count, 4)
        self.assertEqual(mock_step.call_count, 3)

    @patch("recorder_engine.send_hotkey")
    @patch("recorder_engine.run_action_step")
    @patch("recorder_engine.grab_region")
    def test_still_screen_loop(self, mock_grab, mock_step, mock_hotkey) -> None:
        still_img = Image.new("RGB", (20, 20), (0, 0, 0))
        mock_grab.return_value = still_img

        results: list[tuple[bool, str]] = []
        cfg = AutomationConfig(
            lecture_count=2,
            obs_start_hotkey="f9",
            obs_stop_hotkey="f10",
            start_steps=[ActionStep(kind="click", x=10, y=10)],
            next_steps=[ActionStep(kind="click", x=20, y=20)],
            detection_mode="still_screen",
            watch_region=(0, 0, 20, 20),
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
        deadline = time.monotonic() + 8.0
        while engine.is_running and time.monotonic() < deadline:
            time.sleep(0.05)

        self.assertFalse(engine.is_running)
        self.assertEqual(results, [(True, "Completed 2 lecture(s).")])
        self.assertEqual(mock_hotkey.call_count, 4)
        self.assertEqual(mock_step.call_count, 3)

    def test_gui_smoke(self) -> None:
        from app import LectureRecorderApp

        app = LectureRecorderApp()
        app.update_idletasks()
        app.destroy()


if __name__ == "__main__":
    unittest.main()
