"""Core automation and video-end detection engine for lecture recording."""

from __future__ import annotations

import ctypes
import json
import re
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Literal

import pyautogui
from PIL import Image, ImageChops, ImageGrab, ImageStat
from pynput import keyboard as pynput_keyboard

pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.05

DetectionMode = Literal["duration_queue", "pixel_match", "still_screen"]
StepKind = Literal["click", "move", "key", "wait"]

_KEY_CONTROLLER = pynput_keyboard.Controller()

_PYNPUT_SPECIAL_KEYS: dict[str, pynput_keyboard.Key] = {
    "ctrl": pynput_keyboard.Key.ctrl,
    "control": pynput_keyboard.Key.ctrl,
    "shift": pynput_keyboard.Key.shift,
    "alt": pynput_keyboard.Key.alt,
    "win": pynput_keyboard.Key.cmd,
    "winleft": pynput_keyboard.Key.cmd,
    "cmd": pynput_keyboard.Key.cmd,
    "esc": pynput_keyboard.Key.esc,
    "escape": pynput_keyboard.Key.esc,
    "enter": pynput_keyboard.Key.enter,
    "return": pynput_keyboard.Key.enter,
    "space": pynput_keyboard.Key.space,
    "spacebar": pynput_keyboard.Key.space,
    "tab": pynput_keyboard.Key.tab,
    "backspace": pynput_keyboard.Key.backspace,
    "delete": pynput_keyboard.Key.delete,
    "up": pynput_keyboard.Key.up,
    "down": pynput_keyboard.Key.down,
    "left": pynput_keyboard.Key.left,
    "right": pynput_keyboard.Key.right,
    "home": pynput_keyboard.Key.home,
    "end": pynput_keyboard.Key.end,
    "pageup": pynput_keyboard.Key.page_up,
    "pagedown": pynput_keyboard.Key.page_down,
    **{f"f{i}": getattr(pynput_keyboard.Key, f"f{i}") for i in range(1, 21)},
}


@dataclass
class ActionStep:
    """A single mouse/keyboard/wait action executed before or between lectures."""

    kind: StepKind = "click"
    x: int = 0
    y: int = 0
    key: str = ""
    seconds: float = 1.0
    label: str = ""

    def describe(self) -> str:
        prefix = f"{self.label}: " if self.label else ""
        if self.kind == "click":
            return f"{prefix}Click ({self.x}, {self.y})"
        if self.kind == "move":
            return f"{prefix}Hover ({self.x}, {self.y})"
        if self.kind == "key":
            return f"{prefix}Key '{self.key}'"
        return f"{prefix}Wait {self.seconds:.1f}s"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> ActionStep:
        valid = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in data.items() if k in valid})


@dataclass
class AutomationConfig:
    """Configuration for automated lecture-by-lecture recording."""

    lecture_count: int = 1
    obs_start_hotkey: str = "win+alt+r"
    obs_stop_hotkey: str = "win+alt+r"
    key_hold_ms: int = 150

    # Ordered action sequences
    start_steps: list[ActionStep] = field(default_factory=list)
    next_steps: list[ActionStep] = field(default_factory=list)

    # End-of-lecture detection
    detection_mode: DetectionMode = "duration_queue"

    # Mode 1: duration_queue (most reliable for static-slide / DRM lectures like ArivuPro)
    durations_text: str = "1:58:40"
    duration_buffer_seconds: float = 5.0

    # Mode 2: pixel_match (e.g. right edge of green progress bar or Replay icon)
    watch_pixel: tuple[int, int] | None = None
    target_rgb: tuple[int, int, int] = (46, 174, 83)
    color_tolerance: int = 28
    reveal_pos: tuple[int, int] | None = None
    reveal_wait_seconds: float = 0.6

    # Mode 3: still_screen (uses % changed pixels, not diluted whole-screen mean)
    watch_region: tuple[int, int, int, int] | None = None
    pixel_delta: int = 12
    still_percent_threshold: float = 0.25
    still_seconds: float = 10.0

    # Shared timings
    min_lecture_seconds: float = 10.0
    max_lecture_seconds: float = 10800.0
    poll_interval: float = 2.0
    startup_delay: float = 4.0
    between_delay: float = 3.0

    def to_dict(self) -> dict:
        data = asdict(self)
        data["start_steps"] = [s.to_dict() for s in self.start_steps]
        data["next_steps"] = [s.to_dict() for s in self.next_steps]
        return data

    @classmethod
    def from_dict(cls, data: dict) -> AutomationConfig:
        valid_fields = set(cls.__dataclass_fields__)
        filtered = {k: v for k, v in data.items() if k in valid_fields}

        for key in ("watch_region", "watch_pixel", "target_rgb", "reveal_pos"):
            if key in filtered and filtered[key] is not None:
                filtered[key] = tuple(filtered[key])

        if "start_steps" in filtered:
            filtered["start_steps"] = [
                s if isinstance(s, ActionStep) else ActionStep.from_dict(s)
                for s in filtered["start_steps"]
            ]
        if "next_steps" in filtered:
            filtered["next_steps"] = [
                s if isinstance(s, ActionStep) else ActionStep.from_dict(s)
                for s in filtered["next_steps"]
            ]

        # Backwards compatibility with v1 config.json
        if filtered.get("detection_mode") == "fixed_duration":
            filtered["detection_mode"] = "duration_queue"
            max_s = float(data.get("max_lecture_seconds", 3600))
            filtered["durations_text"] = format_duration(max_s)

        if not filtered.get("start_steps") and data.get("play_pos"):
            px, py = data["play_pos"]
            filtered["start_steps"] = [
                ActionStep(kind="click", x=int(px), y=int(py), label="Play")
            ]

        if not filtered.get("next_steps"):
            migrated_next: list[ActionStep] = []
            if data.get("next_pos"):
                nx, ny = data["next_pos"]
                migrated_next.append(
                    ActionStep(kind="click", x=int(nx), y=int(ny), label="Next")
                )
            if data.get("next_hotkey"):
                migrated_next.append(
                    ActionStep(kind="key", key=str(data["next_hotkey"]), label="Next key")
                )
            if migrated_next:
                filtered["next_steps"] = migrated_next

        return cls(**filtered)

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> AutomationConfig:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_dict(data)


def parse_duration(text: str) -> float:
    """Parse a duration string like '1:58:40', '45:10', '90', or '1h 20m 5s' into seconds."""
    cleaned = text.strip().lower()
    if not cleaned:
        raise ValueError("Empty duration")

    # H:M:S or M:S
    if ":" in cleaned:
        parts = [p.strip() for p in cleaned.split(":")]
        if len(parts) == 2:
            m, s = float(parts[0]), float(parts[1])
            return m * 60 + s
        if len(parts) == 3:
            h, m, s = float(parts[0]), float(parts[1]), float(parts[2])
            return h * 3600 + m * 60 + s
        raise ValueError(f"Invalid duration format: {text!r}")

    # 1h 20m 30s
    match = re.fullmatch(
        r"(?:(\d+(?:\.\d+)?)\s*h)?\s*(?:(\d+(?:\.\d+)?)\s*m)?\s*(?:(\d+(?:\.\d+)?)\s*s?)?",
        cleaned,
    )
    if match and any(match.groups()):
        h = float(match.group(1) or 0)
        m = float(match.group(2) or 0)
        s = float(match.group(3) or 0)
        return h * 3600 + m * 60 + s

    raise ValueError(f"Could not parse duration: {text!r}")


def parse_duration_list(text: str) -> list[float]:
    """Parse newline- or comma-separated durations into a list of seconds."""
    tokens = re.split(r"[\n,;]+", text)
    durations: list[float] = []
    for tok in tokens:
        tok = tok.strip()
        if not tok:
            continue
        val = parse_duration(tok)
        if val <= 0:
            raise ValueError(f"Duration must be > 0: {tok!r}")
        durations.append(val)
    return durations


def format_duration(seconds: float) -> str:
    """Format seconds as H:MM:SS (or M:SS if under an hour)."""
    total = max(0, int(round(seconds)))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def parse_hotkey(hotkey_str: str) -> list[str]:
    """Parse a hotkey string like 'ctrl+shift+f9' into normalized key names."""
    aliases = {
        "control": "ctrl",
        "escape": "esc",
        "return": "enter",
        "spacebar": "space",
        "win": "winleft",
    }
    parts = [p.strip().lower() for p in hotkey_str.split("+") if p.strip()]
    return [aliases.get(p, p) for p in parts]


def _resolve_pynput_key(name: str):
    if name in _PYNPUT_SPECIAL_KEYS:
        return _PYNPUT_SPECIAL_KEYS[name]
    if len(name) == 1:
        return name
    return None


_WIN32_VK_MAP: dict[str, int] = {
    "ctrl": 0x11,
    "lctrl": 0xA2,
    "rctrl": 0xA3,
    "shift": 0x10,
    "lshift": 0xA0,
    "rshift": 0xA1,
    "alt": 0xA4,
    "lalt": 0xA4,
    "ralt": 0xA5,
    "win": 0x5B,
    "winleft": 0x5B,
    "lwin": 0x5B,
    "rwin": 0x5C,
    "esc": 0x1B,
    "enter": 0x0D,
    "space": 0x20,
    "tab": 0x09,
    "backspace": 0x08,
    "delete": 0x2E,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    **{f"f{i}": 0x6F + i for i in range(1, 21)},
    **{chr(c): c - 32 for c in range(ord("a"), ord("z") + 1)},
    **{chr(c): c for c in range(ord("0"), ord("9") + 1)},
}

_WIN32_EXTENDED_KEYS = {"win", "winleft", "lwin", "rwin", "rctrl", "ralt", "delete", "up", "down", "left", "right", "home", "end", "pageup", "pagedown"}


def _send_hotkey_win32(keys: list[str], hold_ms: int) -> bool:
    """Send a hotkey using native Win32 SendInput with scan codes & extended flags.

    Required for Windows Shell / Xbox Game Bar shortcuts like Win+Alt+R.
    """
    if sys.platform != "win32":
        return False

    vks: list[tuple[int, bool]] = []
    for name in keys:
        vk = _WIN32_VK_MAP.get(name)
        if vk is None:
            return False
        vks.append((vk, name in _WIN32_EXTENDED_KEYS))

    user32 = ctypes.windll.user32
    INPUT_KEYBOARD = 1
    KEYEVENTF_EXTENDEDKEY = 0x0001
    KEYEVENTF_KEYUP = 0x0002

    ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", ctypes.c_long),
            ("dy", ctypes.c_long),
            ("mouseData", ctypes.c_ulong),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", ctypes.c_ushort),
            ("wScan", ctypes.c_ushort),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", ctypes.c_ulong),
            ("wParamL", ctypes.c_ushort),
            ("wParamH", ctypes.c_ushort),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("mi", MOUSEINPUT),
            ("ki", KEYBDINPUT),
            ("hi", HARDWAREINPUT),
        ]

    class INPUT(ctypes.Structure):
        _fields_ = [
            ("type", ctypes.c_ulong),
            ("u", _INPUT_UNION),
        ]

    def emit(vk: int, extended: bool, key_up: bool) -> None:
        scan = user32.MapVirtualKeyW(vk, 0)
        flags = 0
        if extended:
            flags |= KEYEVENTF_EXTENDEDKEY
        if key_up:
            flags |= KEYEVENTF_KEYUP
        inp = INPUT(
            type=INPUT_KEYBOARD,
            u=_INPUT_UNION(ki=KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)),
        )
        sent = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
        if sent != 1:
            raise RuntimeError(f"SendInput failed for VK 0x{vk:02X} (err={ctypes.get_last_error()})")

    pressed: list[tuple[int, bool]] = []
    try:
        for vk, ext in vks:
            emit(vk, ext, False)
            pressed.append((vk, ext))
            time.sleep(0.03)
        time.sleep(max(0.05, hold_ms / 1000.0))
    finally:
        for vk, ext in reversed(pressed):
            emit(vk, ext, True)
            time.sleep(0.02)
    return True


def send_hotkey(hotkey_str: str, hold_ms: int = 120) -> None:
    """Send a hotkey held for `hold_ms` ms so Game Bar / OBS reliably registers it."""
    keys = parse_hotkey(hotkey_str)
    if not keys:
        return

    if sys.platform == "win32":
        if _send_hotkey_win32(keys, hold_ms=hold_ms):
            return

    resolved = [_resolve_pynput_key(k) for k in keys]
    if all(r is not None for r in resolved):
        pressed: list = []
        try:
            for k in resolved:
                _KEY_CONTROLLER.press(k)
                pressed.append(k)
                time.sleep(0.025)
            time.sleep(max(0.04, hold_ms / 1000.0))
        finally:
            for k in reversed(pressed):
                _KEY_CONTROLLER.release(k)
                time.sleep(0.015)
        return

    # Fallback for any exotic key name
    if len(keys) == 1:
        pyautogui.keyDown(keys[0])
        time.sleep(max(0.04, hold_ms / 1000.0))
        pyautogui.keyUp(keys[0])
    else:
        pyautogui.hotkey(*keys)


def compute_image_diff(img_a: Image.Image, img_b: Image.Image) -> float:
    """Return mean absolute channel difference (0-255) between two same-size RGB images."""
    diff = ImageChops.difference(img_a.convert("RGB"), img_b.convert("RGB"))
    stat = ImageStat.Stat(diff)
    return sum(stat.mean) / len(stat.mean)


def compute_changed_percent(
    img_a: Image.Image,
    img_b: Image.Image,
    pixel_delta: int = 12,
) -> float:
    """Return percentage (0-100) of pixels whose grayscale intensity changed by > pixel_delta."""
    gray_a = img_a.convert("L")
    gray_b = img_b.convert("L")
    # Downscale very large regions for fast real-time checks
    max_dim = 480
    if gray_a.width > max_dim or gray_a.height > max_dim:
        scale = max_dim / max(gray_a.width, gray_a.height)
        size = (max(1, int(gray_a.width * scale)), max(1, int(gray_a.height * scale)))
        gray_a = gray_a.resize(size, Image.Resampling.BILINEAR)
        gray_b = gray_b.resize(size, Image.Resampling.BILINEAR)

    diff = ImageChops.difference(gray_a, gray_b)
    lut = [255 if i > pixel_delta else 0 for i in range(256)]
    mask = diff.point(lut)
    mean_mask = ImageStat.Stat(mask).mean[0]
    return (mean_mask / 255.0) * 100.0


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


def grab_pixel_with_reveal(
    pos: tuple[int, int],
    reveal_pos: tuple[int, int] | None = None,
    reveal_wait: float = 0.6,
) -> tuple[int, int, int]:
    """Optionally hover at `reveal_pos` to unhide player controls, then sample `pos`."""
    if reveal_pos is not None:
        pyautogui.moveTo(reveal_pos[0], reveal_pos[1], duration=0.1)
        time.sleep(max(0.1, reveal_wait))
    return grab_pixel(pos)


def run_action_step(step: ActionStep, key_hold_ms: int = 120) -> None:
    """Execute a single ActionStep immediately."""
    if step.kind == "click":
        pyautogui.click(step.x, step.y)
    elif step.kind == "move":
        pyautogui.moveTo(step.x, step.y, duration=0.15)
    elif step.kind == "key":
        send_hotkey(step.key, hold_ms=key_hold_ms)
    elif step.kind == "wait":
        time.sleep(max(0.0, step.seconds))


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

    def _execute_steps(self, steps: list[ActionStep], phase: str) -> bool:
        for i, step in enumerate(steps, start=1):
            if self._stop_event.is_set():
                return False
            self._log(f"{phase} [{i}/{len(steps)}]: {step.describe()}")
            if step.kind == "wait":
                if not self._sleep_interruptible(step.seconds):
                    return False
            else:
                run_action_step(step, key_hold_ms=self.config.key_hold_ms)
                if not self._sleep_interruptible(0.25):
                    return False
        return True

    def _resolve_durations(self) -> list[float]:
        durations = parse_duration_list(self.config.durations_text)
        if not durations:
            raise ValueError("Add at least one lecture duration (e.g. 1:58:40) for Duration Queue mode.")
        return durations

    def _wait_for_lecture_end(self, lecture_idx: int, total: int, planned_duration: float | None) -> str:
        """Block until the current lecture finishes or stop/timeout occurs."""
        cfg = self.config
        start_time = time.monotonic()

        if cfg.detection_mode == "duration_queue":
            target_sec = (planned_duration or 0.0) + max(0.0, cfg.duration_buffer_seconds)
            self._log(
                f"Recording for {format_duration(target_sec)} "
                f"(lecture {format_duration(planned_duration or 0)} + {cfg.duration_buffer_seconds:.0f}s buffer)."
            )
            while not self._stop_event.is_set():
                while self._pause_event.is_set():
                    if self._stop_event.is_set():
                        return "stopped"
                    time.sleep(0.1)
                    start_time += 0.1
                elapsed = time.monotonic() - start_time
                remaining = target_sec - elapsed
                if remaining <= 0:
                    return "duration_elapsed"
                self._on_status(
                    f"Lecture {lecture_idx}/{total}: recording "
                    f"{format_duration(elapsed)} / {format_duration(target_sec)} "
                    f"(remaining {format_duration(remaining)})"
                )
                if not self._sleep_interruptible(min(1.0, remaining)):
                    return "stopped"
            return "stopped"

        if cfg.min_lecture_seconds > 0:
            self._on_status(
                f"Lecture {lecture_idx}/{total}: waiting {cfg.min_lecture_seconds:.0f}s before detection..."
            )
            if not self._sleep_interruptible(cfg.min_lecture_seconds):
                return "stopped"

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
                    changed_pct = compute_changed_percent(prev_img, curr_img, cfg.pixel_delta)
                    if changed_pct <= cfg.still_percent_threshold:
                        still_elapsed += cfg.poll_interval
                        self._on_status(
                            f"Lecture {lecture_idx}/{total}: still "
                            f"{still_elapsed:.1f}/{cfg.still_seconds:.1f}s "
                            f"(changed={changed_pct:.2f}% <= {cfg.still_percent_threshold:.2f}%)"
                        )
                        if still_elapsed >= cfg.still_seconds:
                            return "screen_still"
                    else:
                        still_elapsed = 0.0
                        self._on_status(
                            f"Lecture {lecture_idx}/{total}: playing "
                            f"(changed={changed_pct:.2f}%, elapsed={format_duration(elapsed)})"
                        )
                prev_img = curr_img

            elif cfg.detection_mode == "pixel_match":
                if cfg.watch_pixel is None:
                    raise ValueError("Watch pixel must be set for 'pixel_match' mode.")
                actual_rgb = grab_pixel_with_reveal(
                    cfg.watch_pixel,
                    reveal_pos=cfg.reveal_pos,
                    reveal_wait=cfg.reveal_wait_seconds,
                )
                if rgb_matches(actual_rgb, cfg.target_rgb, cfg.color_tolerance):
                    self._log(f"Pixel matched {actual_rgb} ≈ target {cfg.target_rgb}!")
                    return "pixel_matched"
                self._on_status(
                    f"Lecture {lecture_idx}/{total}: pixel={actual_rgb}, "
                    f"target={cfg.target_rgb} (elapsed={format_duration(elapsed)})"
                )

            if not self._sleep_interruptible(cfg.poll_interval):
                return "stopped"

        return "stopped"

    def _run(self) -> None:
        cfg = self.config
        recording_active = False
        try:
            durations: list[float] = []
            if cfg.detection_mode == "duration_queue":
                durations = self._resolve_durations()
                total = len(durations)
            else:
                total = cfg.lecture_count

            self._log(
                f"Starting automation: {total} lecture(s), mode={cfg.detection_mode}, "
                f"OBS start='{cfg.obs_start_hotkey}' stop='{cfg.obs_stop_hotkey}' (hold {cfg.key_hold_ms}ms)."
            )
            if cfg.startup_delay > 0:
                self._on_status(
                    f"Starting in {cfg.startup_delay:.0f}s — switch to your ArivuPro lecture window..."
                )
                self._log(f"Countdown: {cfg.startup_delay:.0f}s...")
                if not self._sleep_interruptible(cfg.startup_delay):
                    self._on_finished(False, "Stopped during startup countdown.")
                    return

            for idx in range(1, total + 1):
                if self._stop_event.is_set():
                    break

                self._on_progress(idx - 1, total)
                self._log(f"=== Lecture {idx} of {total} ===")

                # 1. Start OBS recording
                if cfg.obs_start_hotkey:
                    self._log(f"Sending OBS Start hotkey: '{cfg.obs_start_hotkey}' ({cfg.key_hold_ms}ms hold)")
                    send_hotkey(cfg.obs_start_hotkey, hold_ms=cfg.key_hold_ms)
                    recording_active = True
                    if not self._sleep_interruptible(0.8):
                        break

                # 2. Execute Start Lecture steps (e.g. Click Play, press f)
                if cfg.start_steps:
                    if not self._execute_steps(cfg.start_steps, "Start step"):
                        break

                # 3. Wait until lecture finishes
                planned = durations[idx - 1] if durations else None
                reason = self._wait_for_lecture_end(idx, total, planned)
                if reason == "stopped":
                    break
                self._log(f"Lecture {idx} finished ({reason}).")

                # 4. Stop OBS recording
                if cfg.obs_stop_hotkey:
                    self._log(f"Sending OBS Stop hotkey: '{cfg.obs_stop_hotkey}' ({cfg.key_hold_ms}ms hold)")
                    send_hotkey(cfg.obs_stop_hotkey, hold_ms=cfg.key_hold_ms)
                    recording_active = False
                    if not self._sleep_interruptible(1.2):
                        break

                self._on_progress(idx, total)

                # 5. Advance to next lecture (if more remain)
                if idx < total:
                    if cfg.next_steps:
                        if not self._execute_steps(cfg.next_steps, "Next step"):
                            break

                    if cfg.between_delay > 0:
                        self._on_status(f"Waiting {cfg.between_delay:.1f}s for next lecture to load...")
                        if not self._sleep_interruptible(cfg.between_delay):
                            break

            if self._stop_event.is_set():
                if recording_active and cfg.obs_stop_hotkey:
                    self._log("Stopping active OBS recording before exit...")
                    send_hotkey(cfg.obs_stop_hotkey, hold_ms=cfg.key_hold_ms)
                self._on_status("Stopped by user.")
                self._on_finished(False, "Automation stopped.")
            else:
                self._on_status(f"Completed all {total} lecture(s)!")
                self._log(f"Completed all {total} lecture(s) successfully.")
                self._on_finished(True, f"Completed {total} lecture(s).")

        except pyautogui.FailSafeException:
            self._log("ABORTED: PyAutoGUI fail-safe triggered (mouse moved to screen corner).")
            if recording_active and cfg.obs_stop_hotkey:
                send_hotkey(cfg.obs_stop_hotkey, hold_ms=cfg.key_hold_ms)
            self._on_status("Aborted (fail-safe).")
            self._on_finished(False, "Aborted by fail-safe.")
        except Exception as exc:
            self._log(f"ERROR: {exc}")
            if recording_active and cfg.obs_stop_hotkey:
                send_hotkey(cfg.obs_stop_hotkey, hold_ms=cfg.key_hold_ms)
            self._on_status(f"Error: {exc}")
            self._on_finished(False, f"Error: {exc}")
