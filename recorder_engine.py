"""Core automation and video-end detection engine for lecture recording."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Literal

import pyautogui
from PIL import Image, ImageChops, ImageGrab, ImageStat

pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.05

DetectionMode = Literal["still_screen", "pixel_match", "fixed_duration"]


@dataclass
class AutomationConfig:
    """Configuration for automated lecture-by-lecture recording."""

    lecture_count: int = 5
    obs_start_hotkey: str = "f9"
    obs_stop_hotkey: str = "f10"
    play_pos: tuple[int, int] | None = None
    next_pos: tuple[int, int] | None = None
    next_hotkey: str = ""
    detection_mode: DetectionMode = "still_screen"
    watch_region: tuple[int, int, int, int] | None = None
    watch_pixel: tuple[int, int] | None = None
    target_rgb: tuple[int, int, int] = (255, 255, 255)
    color_tolerance: int = 20
    still_threshold: float = 1.5
    still_seconds: float = 5.0
    min_lecture_seconds: float = 5.0
    max_lecture_seconds: float = 7200.0
    poll_interval: float = 1.0
    startup_delay: float = 3.0
    between_delay: float = 3.0

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> AutomationConfig:
        valid_fields = set(cls.__dataclass_fields__)
        filtered = {k: v for k, v in data.items() if k in valid_fields}
        for key in ("play_pos", "next_pos", "watch_region", "watch_pixel", "target_rgb"):
            if key in filtered and filtered[key] is not None:
                filtered[key] = tuple(filtered[key])
        return cls(**filtered)

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> AutomationConfig:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_dict(data)


def parse_hotkey(hotkey_str: str) -> list[str]:
    """Parse a hotkey string like 'ctrl+shift+f9' into pyautogui key names."""
    aliases = {
        "control": "ctrl",
        "escape": "esc",
        "return": "enter",
        "spacebar": "space",
        "win": "winleft",
    }
    parts = [p.strip().lower() for p in hotkey_str.split("+") if p.strip()]
    return [aliases.get(p, p) for p in parts]


def send_hotkey(hotkey_str: str) -> None:
    """Press a keyboard shortcut using pyautogui."""
    keys = parse_hotkey(hotkey_str)
    if not keys:
        return
    if len(keys) == 1:
        pyautogui.press(keys[0])
    else:
        pyautogui.hotkey(*keys)


def compute_image_diff(img_a: Image.Image, img_b: Image.Image) -> float:
    """Return mean absolute channel difference (0-255) between two same-size RGB images."""
    diff = ImageChops.difference(img_a.convert("RGB"), img_b.convert("RGB"))
    stat = ImageStat.Stat(diff)
    return sum(stat.mean) / len(stat.mean)


def rgb_matches(
    actual: tuple[int, int, int],
    target: tuple[int, int, int],
    tolerance: int,
) -> bool:
    """Check if two RGB colors match within per-channel tolerance."""
    return all(abs(a - t) <= tolerance for a, t in zip(actual, target))


def grab_region(region: tuple[int, int, int, int]) -> Image.Image:
    """Capture a screen region (x1, y1, x2, y2)."""
    x1, y1, x2, y2 = region
    bbox = (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
    return ImageGrab.grab(bbox=bbox)


def grab_pixel(pos: tuple[int, int]) -> tuple[int, int, int]:
    """Capture RGB color of a single screen pixel (x, y)."""
    x, y = pos
    img = ImageGrab.grab(bbox=(x, y, x + 1, y + 1))
    r, g, b = img.convert("RGB").getpixel((0, 0))
    return (int(r), int(g), int(b))


class LectureRecorderEngine:
    """Runs the lecture-by-lecture recording loop in a controllable background thread."""

    def __init__(
        self,
        config: AutomationConfig,
        on_log: Callable[[str], None] | None = None,
        on_status: Callable[[str], None] | None = None,
        on_progress: Callable[[int, int], None] | None = None,
        on_finished: Callable[[bool, str], None] | None = None,
    ) -> None:
        self.config = config
        self._on_log = on_log or (lambda msg: None)
        self._on_status = on_status or (lambda msg: None)
        self._on_progress = on_progress or (lambda cur, total: None)
        self._on_finished = on_finished or (lambda ok, msg: None)

        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def is_paused(self) -> bool:
        return self._pause_event.is_set()

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        self._pause_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._pause_event.clear()

    def toggle_pause(self) -> bool:
        if self._pause_event.is_set():
            self._pause_event.clear()
            self._log("Resumed automation.")
            return False
        self._pause_event.set()
        self._log("Paused automation.")
        return True

    def _log(self, message: str) -> None:
        timestamp = time.strftime("%H:%M:%S")
        self._on_log(f"[{timestamp}] {message}")

    def _sleep_interruptible(self, seconds: float) -> bool:
        """Sleep for `seconds`, returning False if stop was requested."""
        end_time = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < end_time:
            if self._stop_event.is_set():
                return False
            while self._pause_event.is_set():
                if self._stop_event.is_set():
                    return False
                time.sleep(0.1)
                end_time += 0.1
            time.sleep(min(0.2, max(0.0, end_time - time.monotonic())))
        return not self._stop_event.is_set()

    def _wait_for_lecture_end(self, lecture_idx: int) -> str:
        """Block until the current lecture finishes or stop/timeout occurs."""
        cfg = self.config
        start_time = time.monotonic()

        if cfg.min_lecture_seconds > 0:
            self._on_status(
                f"Lecture {lecture_idx}/{cfg.lecture_count}: waiting {cfg.min_lecture_seconds:.0f}s before detection..."
            )
            if not self._sleep_interruptible(cfg.min_lecture_seconds):
                return "stopped"

        if cfg.detection_mode == "fixed_duration":
            remaining = max(0.0, cfg.max_lecture_seconds - cfg.min_lecture_seconds)
            self._on_status(
                f"Lecture {lecture_idx}/{cfg.lecture_count}: recording for {cfg.max_lecture_seconds:.0f}s..."
            )
            if not self._sleep_interruptible(remaining):
                return "stopped"
            return "duration_elapsed"

        prev_img: Image.Image | None = None
        still_elapsed = 0.0

        while not self._stop_event.is_set():
            while self._pause_event.is_set():
                if self._stop_event.is_set():
                    return "stopped"
                time.sleep(0.1)

            elapsed = time.monotonic() - start_time
            if elapsed >= cfg.max_lecture_seconds:
                return "max_timeout"

            if cfg.detection_mode == "still_screen":
                if cfg.watch_region is None:
                    raise ValueError("Watch region must be set for 'still_screen' mode.")
                curr_img = grab_region(cfg.watch_region)
                if prev_img is not None:
                    diff = compute_image_diff(prev_img, curr_img)
                    if diff <= cfg.still_threshold:
                        still_elapsed += cfg.poll_interval
                        self._on_status(
                            f"Lecture {lecture_idx}/{cfg.lecture_count}: screen still "
                            f"({still_elapsed:.1f}/{cfg.still_seconds:.1f}s, diff={diff:.2f})"
                        )
                        if still_elapsed >= cfg.still_seconds:
                            return "screen_still"
                    else:
                        still_elapsed = 0.0
                        self._on_status(
                            f"Lecture {lecture_idx}/{cfg.lecture_count}: playing (diff={diff:.2f}, elapsed={elapsed:.0f}s)"
                        )
                prev_img = curr_img

            elif cfg.detection_mode == "pixel_match":
                if cfg.watch_pixel is None:
                    raise ValueError("Watch pixel must be set for 'pixel_match' mode.")
                actual_rgb = grab_pixel(cfg.watch_pixel)
                if rgb_matches(actual_rgb, cfg.target_rgb, cfg.color_tolerance):
                    return "pixel_matched"
                self._on_status(
                    f"Lecture {lecture_idx}/{cfg.lecture_count}: pixel={actual_rgb}, "
                    f"target={cfg.target_rgb} (elapsed={elapsed:.0f}s)"
                )

            if not self._sleep_interruptible(cfg.poll_interval):
                return "stopped"

        return "stopped"

    def _run(self) -> None:
        cfg = self.config
        recording_active = False
        try:
            self._log(
                f"Starting automation: {cfg.lecture_count} lecture(s), mode={cfg.detection_mode}."
            )
            if cfg.startup_delay > 0:
                self._on_status(f"Starting in {cfg.startup_delay:.0f}s — switch to your lecture window...")
                self._log(f"Countdown: {cfg.startup_delay:.0f}s...")
                if not self._sleep_interruptible(cfg.startup_delay):
                    self._on_finished(False, "Stopped during startup countdown.")
                    return

            for idx in range(1, cfg.lecture_count + 1):
                if self._stop_event.is_set():
                    break

                self._on_progress(idx - 1, cfg.lecture_count)
                self._log(f"--- Lecture {idx} of {cfg.lecture_count} ---")

                # 1. Start OBS recording
                if cfg.obs_start_hotkey:
                    self._log(f"Sending OBS Start hotkey: {cfg.obs_start_hotkey}")
                    send_hotkey(cfg.obs_start_hotkey)
                    recording_active = True
                    if not self._sleep_interruptible(0.8):
                        break

                # 2. Optional Play click
                if cfg.play_pos is not None:
                    self._log(f"Clicking Play at {cfg.play_pos}")
                    pyautogui.click(cfg.play_pos[0], cfg.play_pos[1])

                # 3. Wait until lecture finishes
                reason = self._wait_for_lecture_end(idx)
                if reason == "stopped":
                    break
                self._log(f"Lecture {idx} ended ({reason}).")

                # 4. Stop OBS recording
                if cfg.obs_stop_hotkey:
                    self._log(f"Sending OBS Stop hotkey: {cfg.obs_stop_hotkey}")
                    send_hotkey(cfg.obs_stop_hotkey)
                    recording_active = False
                    if not self._sleep_interruptible(1.0):
                        break

                self._on_progress(idx, cfg.lecture_count)

                # 5. Advance to next lecture (if more remain)
                if idx < cfg.lecture_count:
                    if cfg.next_pos is not None:
                        self._log(f"Clicking Next at {cfg.next_pos}")
                        pyautogui.click(cfg.next_pos[0], cfg.next_pos[1])
                    if cfg.next_hotkey:
                        self._log(f"Sending Next hotkey: {cfg.next_hotkey}")
                        send_hotkey(cfg.next_hotkey)

                    if cfg.between_delay > 0:
                        self._on_status(f"Waiting {cfg.between_delay:.1f}s for next lecture to load...")
                        if not self._sleep_interruptible(cfg.between_delay):
                            break

            if self._stop_event.is_set():
                if recording_active and cfg.obs_stop_hotkey:
                    self._log("Stopping active OBS recording before exit...")
                    send_hotkey(cfg.obs_stop_hotkey)
                self._on_status("Stopped by user.")
                self._on_finished(False, "Automation stopped.")
            else:
                self._on_status("All lectures recorded!")
                self._log("All lectures completed successfully.")
                self._on_finished(True, f"Completed {cfg.lecture_count} lecture(s).")

        except pyautogui.FailSafeException:
            self._log("ABORTED: PyAutoGUI fail-safe triggered (mouse moved to screen corner).")
            if recording_active and cfg.obs_stop_hotkey:
                send_hotkey(cfg.obs_stop_hotkey)
            self._on_status("Aborted (fail-safe).")
            self._on_finished(False, "Aborted by fail-safe.")
        except Exception as exc:
            self._log(f"ERROR: {exc}")
            if recording_active and cfg.obs_stop_hotkey:
                send_hotkey(cfg.obs_stop_hotkey)
            self._on_status(f"Error: {exc}")
            self._on_finished(False, f"Error: {exc}")
