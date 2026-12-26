"""Desktop GUI for automating lecture-by-lecture OBS recording."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, simpledialog, ttk

from pynput import keyboard as pynput_keyboard

from recorder_engine import (
    ActionStep,
    AutomationConfig,
    LectureRecorderEngine,
    compute_changed_percent,
    format_duration,
    grab_pixel,
    grab_pixel_with_reveal,
    grab_region,
    parse_duration_list,
    rgb_matches,
    run_action_step,
    send_hotkey,
)

CONFIG_PATH = Path(__file__).parent / "config.json"


def enable_dpi_awareness() -> None:
    """Ensure screen coordinates match physical pixels on Windows."""
    if sys.platform == "win32":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


def rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"


class ScreenPointPicker(tk.Toplevel):
    """Fullscreen translucent overlay to pick a single (x, y) point and its RGB color."""

    def __init__(self, master: tk.Misc, prompt: str, on_picked) -> None:
        super().__init__(master)
        self._on_picked = on_picked

        self.attributes("-fullscreen", True)
        self.attributes("-topmost", True)
        self.attributes("-alpha", 0.25)
        self.configure(bg="black", cursor="crosshair")

        label = tk.Label(
            self,
            text=f"{prompt}  (Click anywhere, or press Esc to cancel)",
            fg="white",
            bg="#111111",
            font=("Segoe UI", 13, "bold"),
            padx=16,
            pady=8,
        )
        label.place(relx=0.5, rely=0.05, anchor="n")

        self.bind("<Button-1>", self._handle_click)
        self.bind("<Escape>", lambda _e: self.destroy())

    def _handle_click(self, event: tk.Event) -> None:
        x, y = int(event.x_root), int(event.y_root)
        self.destroy()
        self.master.update_idletasks()
        time.sleep(0.08)
        rgb = grab_pixel((x, y))
        self._on_picked((x, y), rgb)


class ScreenRegionPicker(tk.Toplevel):
    """Fullscreen translucent overlay to drag-select a (x1, y1, x2, y2) region."""

    def __init__(self, master: tk.Misc, prompt: str, on_picked) -> None:
        super().__init__(master)
        self._on_picked = on_picked
        self._start_x = 0
        self._start_y = 0
        self._rect_id: int | None = None

        self.attributes("-fullscreen", True)
        self.attributes("-topmost", True)
        self.attributes("-alpha", 0.25)
        self.configure(bg="black", cursor="crosshair")

        self._canvas = tk.Canvas(self, bg="black", highlightthickness=0)
        self._canvas.pack(fill="both", expand=True)

        self._canvas.create_text(
            self.winfo_screenwidth() // 2,
            40,
            text=f"{prompt}  (Drag a box, or press Esc to cancel)",
            fill="white",
            font=("Segoe UI", 13, "bold"),
        )

        self._canvas.bind("<ButtonPress-1>", self._on_press)
        self._canvas.bind("<B1-Motion>", self._on_drag)
        self._canvas.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Escape>", lambda _e: self.destroy())

    def _on_press(self, event: tk.Event) -> None:
        self._start_x = int(event.x_root)
        self._start_y = int(event.y_root)
        if self._rect_id is not None:
            self._canvas.delete(self._rect_id)
        self._rect_id = self._canvas.create_rectangle(
            event.x, event.y, event.x, event.y, outline="#00e5ff", width=3
        )

    def _on_drag(self, event: tk.Event) -> None:
        if self._rect_id is not None:
            self._canvas.coords(
                self._rect_id,
                self._start_x - self.winfo_rootx(),
                self._start_y - self.winfo_rooty(),
                event.x,
                event.y,
            )

    def _on_release(self, event: tk.Event) -> None:
        x1, y1 = self._start_x, self._start_y
        x2, y2 = int(event.x_root), int(event.y_root)
        self.destroy()
        if abs(x2 - x1) >= 5 and abs(y2 - y1) >= 5:
            region = (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
            self._on_picked(region)


class StepListEditor(ttk.LabelFrame):
    """Editable ordered list of ActionStep items."""

    def __init__(
        self,
        master: tk.Misc,
        title: str,
        app: LectureRecorderApp,
        **kwargs,
    ) -> None:
        super().__init__(master, text=title, padding=8, **kwargs)
        self._app = app
        self.steps: list[ActionStep] = []

        self._listbox = tk.Listbox(self, height=6, font=("Consolas", 9))
        self._listbox.pack(fill="both", expand=True, pady=(0, 6))

        row1 = ttk.Frame(self)
        row1.pack(fill="x", pady=(0, 4))
        ttk.Button(row1, text="+ Pick Click", command=self._add_click).pack(side="left", padx=(0, 4))
        ttk.Button(row1, text="+ Pick Hover", command=self._add_hover).pack(side="left", padx=(0, 4))
        ttk.Button(row1, text="+ Key", command=self._add_key).pack(side="left", padx=(0, 4))
        ttk.Button(row1, text="+ Wait", command=self._add_wait).pack(side="left")

        row2 = ttk.Frame(self)
        row2.pack(fill="x")
        ttk.Button(row2, text="Up", width=6, command=self._move_up).pack(side="left", padx=(0, 4))
        ttk.Button(row2, text="Down", width=6, command=self._move_down).pack(side="left", padx=(0, 4))
        ttk.Button(row2, text="Remove", width=8, command=self._remove).pack(side="left", padx=(0, 4))
        ttk.Button(row2, text="Test Steps (2s)", command=self._test_steps).pack(side="right")

    def set_steps(self, steps: list[ActionStep]) -> None:
        self.steps = list(steps)
        self._refresh()

    def _refresh(self) -> None:
        self._listbox.delete(0, "end")
        for i, step in enumerate(self.steps, start=1):
            self._listbox.insert("end", f"{i}. {step.describe()}")

    def _add_click(self) -> None:
        self._app.pick_point(
            "Click the target position to record a CLICK step",
            lambda pos, _rgb: self._append_step(ActionStep(kind="click", x=pos[0], y=pos[1])),
        )

    def _add_hover(self) -> None:
        self._app.pick_point(
            "Click the target position to record a HOVER step (e.g. reveal controls)",
            lambda pos, _rgb: self._append_step(ActionStep(kind="move", x=pos[0], y=pos[1])),
        )

    def _add_key(self) -> None:
        key = simpledialog.askstring(
            "Add Key Step",
            "Enter key or hotkey (e.g. space, f, esc, shift+n):",
            parent=self._app,
        )
        if key and key.strip():
            self._append_step(ActionStep(kind="key", key=key.strip()))

    def _add_wait(self) -> None:
        sec = simpledialog.askfloat(
            "Add Wait Step",
            "Seconds to wait:",
            initialvalue=1.5,
            minvalue=0.1,
            maxvalue=300.0,
            parent=self._app,
        )
        if sec is not None:
            self._append_step(ActionStep(kind="wait", seconds=float(sec)))

    def _append_step(self, step: ActionStep) -> None:
        self.steps.append(step)
        self._refresh()

    def _move_up(self) -> None:
        sel = self._listbox.curselection()
        if not sel or sel[0] == 0:
            return
        idx = sel[0]
        self.steps[idx - 1], self.steps[idx] = self.steps[idx], self.steps[idx - 1]
        self._refresh()
        self._listbox.selection_set(idx - 1)

    def _move_down(self) -> None:
        sel = self._listbox.curselection()
        if not sel or sel[0] >= len(self.steps) - 1:
            return
        idx = sel[0]
        self.steps[idx + 1], self.steps[idx] = self.steps[idx], self.steps[idx + 1]
        self._refresh()
        self._listbox.selection_set(idx + 1)

    def _remove(self) -> None:
        sel = self._listbox.curselection()
        if not sel:
            return
        del self.steps[sel[0]]
        self._refresh()

    def _test_steps(self) -> None:
        if not self.steps:
            messagebox.showinfo("No Steps", "Add at least one step first.", parent=self._app)
            return
        hold_ms = int(self._app.var_key_hold.get())
        steps_copy = list(self.steps)
        self._app.append_log(f"Testing {len(steps_copy)} step(s) in 2s — switch to your lecture window...")

        def worker() -> None:
            time.sleep(2.0)
            for i, step in enumerate(steps_copy, start=1):
                self._app.after(0, self._app.append_log, f"  Test [{i}/{len(steps_copy)}]: {step.describe()}")
                run_action_step(step, key_hold_ms=hold_ms)
                time.sleep(0.25)
            self._app.after(0, self._app.append_log, "Step test finished.")

        threading.Thread(target=worker, daemon=True).start()


class LectureRecorderApp(tk.Tk):
    """Main desktop GUI window."""

    def __init__(self) -> None:
        super().__init__()
        self.title("Lecture Auto-Recorder v2 (Windows Game Bar / OBS)")
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        win_w = max(860, min(1320, int(sw * 0.48)))
        win_h = max(760, min(1050, int(sh * 0.70)))
        self.geometry(f"{win_w}x{win_h}")
        self.minsize(780, 620)

        self._engine: LectureRecorderEngine | None = None
        self._hotkey_listener: pynput_keyboard.GlobalHotKeys | None = None

        self._watch_region: tuple[int, int, int, int] | None = None
        self._watch_pixel: tuple[int, int] | None = None
        self._target_rgb: tuple[int, int, int] = (46, 174, 83)
        self._reveal_pos: tuple[int, int] | None = None

        self._build_ui()
        self._load_initial_config()
        self._start_global_hotkey()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self) -> None:
        root = ttk.Frame(self, padding=10)
        root.pack(fill="both", expand=True)

        # --- Top Action Bar (packed FIRST so it can never be clipped) ---
        toolbar = ttk.Frame(root)
        toolbar.pack(side="top", fill="x", pady=(0, 8))

        self.btn_start = tk.Button(
            toolbar,
            text="▶ Start Recording",
            command=self._start,
            bg="#16a34a",
            fg="white",
            activebackground="#15803d",
            activeforeground="white",
            font=("Segoe UI", 10, "bold"),
            padx=14,
            pady=5,
            relief="flat",
            cursor="hand2",
        )
        self.btn_start.pack(side="left", padx=(0, 6))
        self.btn_pause = ttk.Button(toolbar, text="Pause", command=self._toggle_pause, state="disabled")
        self.btn_pause.pack(side="left", padx=(0, 6))
        self.btn_stop = ttk.Button(toolbar, text="Stop (F12)", command=self._stop, state="disabled")
        self.btn_stop.pack(side="left", padx=(0, 12))

        ttk.Button(toolbar, text="Save Config", command=self._save_dialog).pack(side="right", padx=(6, 0))
        ttk.Button(toolbar, text="Load Config", command=self._load_dialog).pack(side="right")

        # --- Bottom Status Bar (packed BEFORE notebook so it can never be clipped) ---
        status_bar = ttk.Frame(root)
        status_bar.pack(side="bottom", fill="x", pady=(6, 0))

        self.progress = ttk.Progressbar(status_bar, mode="determinate")
        self.progress.pack(fill="x", pady=(0, 4))
        self.lbl_status = ttk.Label(
            status_bar,
            text="Ready. Emergency stop: F12 or move mouse to top-left corner.",
        )
        self.lbl_status.pack(anchor="w")

        # --- Main Tabs ---
        notebook = ttk.Notebook(root)
        notebook.pack(side="top", fill="both", expand=True)

        tab_run = ttk.Frame(notebook, padding=10)
        tab_detect = ttk.Frame(notebook, padding=10)
        tab_steps = ttk.Frame(notebook, padding=10)

        notebook.add(tab_run, text="  1. Run & Recorder  ")
        notebook.add(tab_detect, text="  2. End Detection  ")
        notebook.add(tab_steps, text="  3. Start & Next Steps  ")

        self._build_run_tab(tab_run)
        self._build_detect_tab(tab_detect)
        self._build_steps_tab(tab_steps)

    def _build_run_tab(self, parent: ttk.Frame) -> None:
        pad = {"padx": 6, "pady": 4}

        obs_frame = ttk.LabelFrame(parent, text="Screen Recorder Hotkeys (Default: Windows Game Bar)", padding=8)
        obs_frame.pack(fill="x", pady=(0, 8))

        self.var_preset = tk.StringVar(value="Windows Game Bar (win+alt+r)")
        self.var_obs_start = tk.StringVar(value="win+alt+r")
        self.var_obs_stop = tk.StringVar(value="win+alt+r")
        self.var_key_hold = tk.IntVar(value=150)
        self.var_startup = tk.DoubleVar(value=4.0)
        self.var_between = tk.DoubleVar(value=3.0)

        ttk.Label(obs_frame, text="Preset:").grid(row=0, column=0, sticky="w", **pad)
        preset_box = ttk.Combobox(
            obs_frame,
            textvariable=self.var_preset,
            values=["Windows Game Bar (win+alt+r)", "OBS Studio (f9 / f10)"],
            state="readonly",
            width=28,
        )
        preset_box.grid(row=0, column=1, columnspan=2, sticky="w", **pad)
        preset_box.bind("<<ComboboxSelected>>", self._on_preset_selected)

        ttk.Label(obs_frame, text="Start Hotkey:").grid(row=1, column=0, sticky="w", **pad)
        ttk.Entry(obs_frame, textvariable=self.var_obs_start, width=14).grid(row=1, column=1, sticky="w", **pad)
        ttk.Button(obs_frame, text="Test Start (2s)", command=lambda: self._test_hotkey(self.var_obs_start.get(), "Start Recording")).grid(
            row=1, column=2, **pad
        )

        ttk.Label(obs_frame, text="Stop Hotkey:").grid(row=2, column=0, sticky="w", **pad)
        ttk.Entry(obs_frame, textvariable=self.var_obs_stop, width=14).grid(row=2, column=1, sticky="w", **pad)
        ttk.Button(obs_frame, text="Test Stop (2s)", command=lambda: self._test_hotkey(self.var_obs_stop.get(), "Stop Recording")).grid(
            row=2, column=2, **pad
        )

        ttk.Label(obs_frame, text="Key Hold (ms):").grid(row=1, column=3, sticky="w", **pad)
        ttk.Spinbox(obs_frame, from_=40, to=500, increment=20, textvariable=self.var_key_hold, width=7).grid(
            row=1, column=4, sticky="w", **pad
        )

        ttk.Label(obs_frame, text="Startup delay (s):").grid(row=2, column=3, sticky="w", **pad)
        ttk.Spinbox(obs_frame, from_=0, to=60, textvariable=self.var_startup, width=7).grid(
            row=2, column=4, sticky="w", **pad
        )

        ttk.Label(obs_frame, text="Next load delay (s):").grid(row=3, column=0, sticky="w", **pad)
        ttk.Spinbox(obs_frame, from_=0, to=60, textvariable=self.var_between, width=7).grid(
            row=3, column=1, sticky="w", **pad
        )

        self.var_still_sec = tk.DoubleVar(value=10.0)
        ttk.Label(obs_frame, text="Stop if no change (s):").grid(row=3, column=2, sticky="w", **pad)
        ttk.Spinbox(obs_frame, from_=1, to=300, increment=1, textvariable=self.var_still_sec, width=7).grid(
            row=3, column=3, sticky="w", **pad
        )

        tip_frame = ttk.LabelFrame(parent, text="Windows Game Bar & ArivuPro Checklist", padding=8)
        tip_frame.pack(fill="x", pady=(0, 8))
        ttk.Label(
            tip_frame,
            text=(
                "• Default hotkey is Win+Alt+R (Windows Game Bar toggles recording on/off with the same shortcut).\n"
                "• Game Bar saves videos to: Videos\\Captures\\  — click 'Test Start (2s)' and focus your browser to verify.\n"
                "• Use 'Duration Queue' in Tab 2 for static-slide lectures (e.g. enter 1:58:40 from the player bar).\n"
                "• If recording shows a BLACK screen, turn OFF 'Use graphics acceleration' in your browser settings."
            ),
            justify="left",
        ).pack(anchor="w")

        log_frame = ttk.LabelFrame(parent, text="Live Log", padding=6)
        log_frame.pack(fill="both", expand=True)
        self.txt_log = scrolledtext.ScrolledText(log_frame, height=11, state="disabled", font=("Consolas", 9))
        self.txt_log.pack(fill="both", expand=True)

    def _build_detect_tab(self, parent: ttk.Frame) -> None:
        pad = {"padx": 6, "pady": 4}

        mode_frame = ttk.LabelFrame(parent, text="How should the app know when a lecture ends?", padding=8)
        mode_frame.pack(fill="x", pady=(0, 8))

        self.var_mode = tk.StringVar(value="duration_queue")
        ttk.Radiobutton(
            mode_frame,
            text="Duration Queue (Recommended — exact times like 1:58:40)",
            variable=self.var_mode,
            value="duration_queue",
            command=self._update_mode_ui,
        ).pack(anchor="w", pady=2)
        ttk.Radiobutton(
            mode_frame,
            text="Pixel Color Match (e.g. right end of green progress bar)",
            variable=self.var_mode,
            value="pixel_match",
            command=self._update_mode_ui,
        ).pack(anchor="w", pady=2)
        ttk.Radiobutton(
            mode_frame,
            text="Still Screen (% pixels changed — avoid full-screen region)",
            variable=self.var_mode,
            value="still_screen",
            command=self._update_mode_ui,
        ).pack(anchor="w", pady=2)

        # --- Duration Queue panel ---
        self.panel_duration = ttk.LabelFrame(parent, text="Duration Queue (one per line, e.g. 1:58:40 or 45:20)", padding=8)
        self.txt_durations = scrolledtext.ScrolledText(self.panel_duration, height=6, font=("Consolas", 10))
        self.txt_durations.pack(fill="x", pady=(0, 6))
        self.txt_durations.bind("<KeyRelease>", lambda _e: self._update_duration_summary())

        dur_row = ttk.Frame(self.panel_duration)
        dur_row.pack(fill="x")
        self.var_dur_buffer = tk.DoubleVar(value=5.0)
        ttk.Label(dur_row, text="Extra buffer after each lecture (s):").pack(side="left", padx=(0, 6))
        ttk.Spinbox(dur_row, from_=0, to=120, textvariable=self.var_dur_buffer, width=7).pack(side="left")
        self.lbl_dur_summary = ttk.Label(dur_row, text="")
        self.lbl_dur_summary.pack(side="right")

        # --- Pixel Match panel ---
        self.panel_pixel = ttk.LabelFrame(parent, text="Pixel Color Match (with optional Hover-to-Reveal)", padding=8)
        self.lbl_pixel = ttk.Label(self.panel_pixel, text="Watch Pixel: Not set | Target RGB: (46, 174, 83)")
        self.lbl_pixel.grid(row=0, column=0, columnspan=2, sticky="w", **pad)
        self.swatch = tk.Label(self.panel_pixel, text="   ", bg=rgb_to_hex(self._target_rgb), relief="solid", bd=1)
        self.swatch.grid(row=0, column=2, **pad)
        ttk.Button(self.panel_pixel, text="Pick Pixel & Color", command=self._pick_pixel).grid(row=0, column=3, **pad)

        self.lbl_reveal = ttk.Label(self.panel_pixel, text="Hover-to-Reveal Point: Not set (optional)")
        self.lbl_reveal.grid(row=1, column=0, columnspan=2, sticky="w", **pad)
        ttk.Button(self.panel_pixel, text="Pick Reveal Point", command=self._pick_reveal).grid(row=1, column=2, **pad)
        ttk.Button(self.panel_pixel, text="Clear", command=self._clear_reveal).grid(row=1, column=3, **pad)

        self.var_color_tol = tk.IntVar(value=28)
        ttk.Label(self.panel_pixel, text="Color tolerance:").grid(row=2, column=0, sticky="w", **pad)
        ttk.Spinbox(self.panel_pixel, from_=0, to=100, textvariable=self.var_color_tol, width=7).grid(
            row=2, column=1, sticky="w", **pad
        )
        ttk.Button(self.panel_pixel, text="Test Pixel Now (2s)", command=self._test_pixel).grid(row=2, column=3, **pad)

        # --- Still Screen panel ---
        self.panel_still = ttk.LabelFrame(parent, text="Still Screen Detection (% pixels changed)", padding=8)
        self.lbl_region = ttk.Label(self.panel_still, text="Watch Region: Not set")
        self.lbl_region.grid(row=0, column=0, columnspan=2, sticky="w", **pad)
        ttk.Button(self.panel_still, text="Pick Watch Region", command=self._pick_region).grid(row=0, column=2, **pad)
        ttk.Button(self.panel_still, text="Test Motion (3s)", command=self._test_still).grid(row=0, column=3, **pad)

        self.var_still_pct = tk.DoubleVar(value=0.25)
        self.var_pixel_delta = tk.IntVar(value=12)

        ttk.Label(self.panel_still, text="No display change for (s):").grid(row=1, column=0, sticky="w", **pad)
        ttk.Spinbox(self.panel_still, from_=2, to=300, textvariable=self.var_still_sec, width=7).grid(
            row=1, column=1, sticky="w", **pad
        )
        ttk.Label(self.panel_still, text="Changed % threshold:").grid(row=1, column=2, sticky="w", **pad)
        ttk.Spinbox(self.panel_still, from_=0.05, to=20.0, increment=0.05, textvariable=self.var_still_pct, width=7).grid(
            row=1, column=3, sticky="w", **pad
        )

        # --- Shared count & timeout ---
        shared = ttk.LabelFrame(parent, text="Lecture Count & Safety Limits", padding=8)
        shared.pack(fill="x", side="bottom")
        self.var_count = tk.IntVar(value=1)
        self.var_min_sec = tk.DoubleVar(value=10.0)
        self.var_max_sec = tk.DoubleVar(value=10800.0)
        self.var_poll = tk.DoubleVar(value=2.0)

        ttk.Label(shared, text="Lectures (Pixel/Still modes):").grid(row=0, column=0, sticky="w", **pad)
        ttk.Spinbox(shared, from_=1, to=500, textvariable=self.var_count, width=7).grid(row=0, column=1, **pad)
        ttk.Label(shared, text="Min lecture (s):").grid(row=0, column=2, sticky="w", **pad)
        ttk.Spinbox(shared, from_=0, to=3600, textvariable=self.var_min_sec, width=7).grid(row=0, column=3, **pad)
        ttk.Label(shared, text="Max timeout (s):").grid(row=1, column=0, sticky="w", **pad)
        ttk.Spinbox(shared, from_=10, to=43200, textvariable=self.var_max_sec, width=9).grid(row=1, column=1, **pad)
        ttk.Label(shared, text="Check interval (s):").grid(row=1, column=2, sticky="w", **pad)
        ttk.Spinbox(shared, from_=0.5, to=30.0, increment=0.5, textvariable=self.var_poll, width=7).grid(
            row=1, column=3, **pad
        )

        self.lbl_detect_result = ttk.Label(parent, text="", foreground="#0a66c2")
        self.lbl_detect_result.pack(anchor="w", pady=(6, 0))

        self._update_mode_ui()

    def _build_steps_tab(self, parent: ttk.Frame) -> None:
        ttk.Label(
            parent,
            text=(
                "Define exact mouse/keyboard actions to run BEFORE each lecture and BETWEEN lectures.\n"
                "Example Next steps for ArivuPro: Hover control bar → Click Next (>) → Wait 1.5s → Click Play."
            ),
            justify="left",
        ).pack(anchor="w", pady=(0, 8))

        self.editor_start = StepListEditor(parent, "Start Lecture Steps (after OBS starts recording)", self)
        self.editor_start.pack(fill="both", expand=True, pady=(0, 8))

        self.editor_next = StepListEditor(parent, "Next Lecture Steps (after OBS stops recording)", self)
        self.editor_next.pack(fill="both", expand=True)

    def _update_mode_ui(self) -> None:
        for panel in (self.panel_duration, self.panel_pixel, self.panel_still):
            panel.pack_forget()
        mode = self.var_mode.get()
        if mode == "duration_queue":
            self.panel_duration.pack(fill="x", pady=(0, 6))
            self._update_duration_summary()
        elif mode == "pixel_match":
            self.panel_pixel.pack(fill="x", pady=(0, 6))
        else:
            self.panel_still.pack(fill="x", pady=(0, 6))

    def _update_duration_summary(self) -> None:
        raw = self.txt_durations.get("1.0", "end").strip()
        try:
            items = parse_duration_list(raw)
            if not items:
                self.lbl_dur_summary.config(text="0 lectures")
            else:
                total = sum(items) + len(items) * float(self.var_dur_buffer.get() or 0)
                self.lbl_dur_summary.config(text=f"{len(items)} lecture(s) | total ~{format_duration(total)}")
        except Exception as exc:
            self.lbl_dur_summary.config(text=f"Invalid: {exc}")

    def pick_point(self, prompt: str, on_picked) -> None:
        self.iconify()
        self.after(200, lambda: ScreenPointPicker(self, prompt, lambda pos, rgb: self._finish_pick(on_picked, pos, rgb)))

    def _finish_pick(self, callback, pos, rgb) -> None:
        self.deiconify()
        callback(pos, rgb)

    def _pick_pixel(self) -> None:
        self.pick_point(
            "Click the pixel to watch (e.g. right end of progress bar)",
            self._on_pixel_picked,
        )

    def _on_pixel_picked(self, pos: tuple[int, int], rgb: tuple[int, int, int]) -> None:
        self._watch_pixel = pos
        self._target_rgb = rgb
        self.lbl_pixel.config(text=f"Watch Pixel: {pos} | Target RGB: {rgb}")
        self.swatch.config(bg=rgb_to_hex(rgb))

    def _pick_reveal(self) -> None:
        self.pick_point(
            "Click a spot near the bottom bar to hover & reveal hidden controls",
            self._on_reveal_picked,
        )

    def _on_reveal_picked(self, pos: tuple[int, int], _rgb: tuple[int, int, int]) -> None:
        self._reveal_pos = pos
        self.lbl_reveal.config(text=f"Hover-to-Reveal Point: {pos}")

    def _clear_reveal(self) -> None:
        self._reveal_pos = None
        self.lbl_reveal.config(text="Hover-to-Reveal Point: Not set (optional)")

    def _pick_region(self) -> None:
        self.iconify()
        self.after(
            200,
            lambda: ScreenRegionPicker(
                self,
                "Drag over a SMALL moving area (NOT the whole screen!)",
                self._on_region_picked,
            ),
        )

    def _on_region_picked(self, region: tuple[int, int, int, int]) -> None:
        self.deiconify()
        self._watch_region = region
        w = abs(region[2] - region[0])
        h = abs(region[3] - region[1])
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        warn = "  [WARNING: very large region!]" if (w * h) > 0.75 * (sw * sh) else ""
        self.lbl_region.config(text=f"Watch Region: {region} ({w}x{h}){warn}")

    def _on_preset_selected(self, _event=None) -> None:
        choice = self.var_preset.get()
        if "Game Bar" in choice:
            self.var_obs_start.set("win+alt+r")
            self.var_obs_stop.set("win+alt+r")
            self.var_key_hold.set(150)
            self.append_log("Preset set to Windows Game Bar (win+alt+r).")
        else:
            self.var_obs_start.set("f9")
            self.var_obs_stop.set("f10")
            self.var_key_hold.set(120)
            self.append_log("Preset set to OBS Studio (f9 / f10).")

    def _test_hotkey(self, hotkey: str, label: str) -> None:
        hk = hotkey.strip()
        if not hk:
            return
        hold_ms = int(self.var_key_hold.get())
        self.append_log(f"Sending test {label} hotkey '{hk}' ({hold_ms}ms) in 2s...")

        def worker() -> None:
            time.sleep(2.0)
            send_hotkey(hk, hold_ms=hold_ms)
            self.after(0, self.append_log, f"Sent {label} hotkey '{hk}'. Check OBS!")

        threading.Thread(target=worker, daemon=True).start()

    def _test_pixel(self) -> None:
        if self._watch_pixel is None:
            messagebox.showwarning("No Pixel", "Pick a Watch Pixel first.")
            return
        tol = int(self.var_color_tol.get())
        self.lbl_detect_result.config(text="Sampling pixel in 2s...")

        def worker() -> None:
            time.sleep(2.0)
            actual = grab_pixel_with_reveal(self._watch_pixel, reveal_pos=self._reveal_pos)
            matched = rgb_matches(actual, self._target_rgb, tol)
            msg = f"Pixel at {self._watch_pixel}: RGB={actual} vs target={self._target_rgb} → {'MATCH' if matched else 'NO MATCH'}"
            self.after(0, self.lbl_detect_result.config, {"text": msg})
            self.after(0, self.append_log, msg)

        threading.Thread(target=worker, daemon=True).start()

    def _test_still(self) -> None:
        if self._watch_region is None:
            messagebox.showwarning("No Region", "Pick a Watch Region first.")
            return
        region = self._watch_region
        delta = int(self.var_pixel_delta.get())
        self.lbl_detect_result.config(text="Measuring motion in 2s...")

        def worker() -> None:
            time.sleep(2.0)
            img1 = grab_region(region)
            time.sleep(1.0)
            img2 = grab_region(region)
            pct = compute_changed_percent(img1, img2, delta)
            msg = f"Motion test (1s gap): {pct:.2f}% of pixels changed (threshold: {self.var_still_pct.get():.2f}%)"
            self.after(0, self.lbl_detect_result.config, {"text": msg})
            self.after(0, self.append_log, msg)

        threading.Thread(target=worker, daemon=True).start()

    def _build_config(self) -> AutomationConfig:
        return AutomationConfig(
            lecture_count=int(self.var_count.get()),
            obs_start_hotkey=self.var_obs_start.get().strip(),
            obs_stop_hotkey=self.var_obs_stop.get().strip(),
            key_hold_ms=int(self.var_key_hold.get()),
            start_steps=list(self.editor_start.steps),
            next_steps=list(self.editor_next.steps),
            detection_mode=self.var_mode.get(),  # type: ignore[arg-type]
            durations_text=self.txt_durations.get("1.0", "end").strip(),
            duration_buffer_seconds=float(self.var_dur_buffer.get()),
            watch_pixel=self._watch_pixel,
            target_rgb=self._target_rgb,
            color_tolerance=int(self.var_color_tol.get()),
            reveal_pos=self._reveal_pos,
            watch_region=self._watch_region,
            pixel_delta=int(self.var_pixel_delta.get()),
            still_percent_threshold=float(self.var_still_pct.get()),
            still_seconds=float(self.var_still_sec.get()),
            min_lecture_seconds=float(self.var_min_sec.get()),
            max_lecture_seconds=float(self.var_max_sec.get()),
            poll_interval=float(self.var_poll.get()),
            startup_delay=float(self.var_startup.get()),
            between_delay=float(self.var_between.get()),
        )

    def _apply_config(self, cfg: AutomationConfig) -> None:
        self.var_count.set(cfg.lecture_count)
        self.var_obs_start.set(cfg.obs_start_hotkey)
        self.var_obs_stop.set(cfg.obs_stop_hotkey)
        if cfg.obs_start_hotkey.lower() == "win+alt+r":
            self.var_preset.set("Windows Game Bar (win+alt+r)")
        elif cfg.obs_start_hotkey.lower() == "f9":
            self.var_preset.set("OBS Studio (f9 / f10)")
        self.var_key_hold.set(cfg.key_hold_ms)
        self.var_mode.set(cfg.detection_mode)
        self.txt_durations.delete("1.0", "end")
        self.txt_durations.insert("1.0", cfg.durations_text)
        self.var_dur_buffer.set(cfg.duration_buffer_seconds)
        self.var_color_tol.set(cfg.color_tolerance)
        self.var_pixel_delta.set(cfg.pixel_delta)
        self.var_still_pct.set(cfg.still_percent_threshold)
        self.var_still_sec.set(cfg.still_seconds)
        self.var_min_sec.set(cfg.min_lecture_seconds)
        self.var_max_sec.set(cfg.max_lecture_seconds)
        self.var_poll.set(cfg.poll_interval)
        self.var_startup.set(cfg.startup_delay)
        self.var_between.set(cfg.between_delay)

        self.editor_start.set_steps(cfg.start_steps)
        self.editor_next.set_steps(cfg.next_steps)

        self._watch_region = cfg.watch_region
        self.lbl_region.config(
            text=f"Watch Region: {cfg.watch_region}" if cfg.watch_region else "Watch Region: Not set"
        )
        self._watch_pixel = cfg.watch_pixel
        self._target_rgb = cfg.target_rgb
        self.swatch.config(bg=rgb_to_hex(cfg.target_rgb))
        self.lbl_pixel.config(
            text=f"Watch Pixel: {cfg.watch_pixel} | Target RGB: {cfg.target_rgb}"
            if cfg.watch_pixel
            else f"Watch Pixel: Not set | Target RGB: {cfg.target_rgb}"
        )
        self._reveal_pos = cfg.reveal_pos
        self.lbl_reveal.config(
            text=f"Hover-to-Reveal Point: {cfg.reveal_pos}"
            if cfg.reveal_pos
            else "Hover-to-Reveal Point: Not set (optional)"
        )
        self._update_mode_ui()

    def _load_initial_config(self) -> None:
        if CONFIG_PATH.exists():
            try:
                self._apply_config(AutomationConfig.load(CONFIG_PATH))
                self.append_log(f"Loaded config from {CONFIG_PATH.name}.")
            except Exception as exc:
                self.append_log(f"Could not load {CONFIG_PATH.name}: {exc}")
        else:
            self.txt_durations.insert("1.0", "1:58:40")
            self._update_duration_summary()

    def _save_dialog(self) -> None:
        path = filedialog.asksaveasfilename(
            defaultextension=".json",
            filetypes=[("JSON files", "*.json")],
            initialfile="config.json",
        )
        if path:
            self._build_config().save(path)
            self.append_log(f"Saved config to {path}.")

    def _load_dialog(self) -> None:
        path = filedialog.askopenfilename(filetypes=[("JSON files", "*.json")])
        if path:
            self._apply_config(AutomationConfig.load(path))
            self.append_log(f"Loaded config from {path}.")

    def append_log(self, msg: str) -> None:
        self.txt_log.configure(state="normal")
        self.txt_log.insert("end", msg + "\n")
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")

    def _start(self) -> None:
        cfg = self._build_config()
        if cfg.detection_mode == "duration_queue":
            try:
                durations = parse_duration_list(cfg.durations_text)
            except Exception as exc:
                messagebox.showwarning("Invalid Durations", f"Fix your Duration Queue:\n{exc}")
                return
            if not durations:
                messagebox.showwarning("Missing Durations", "Enter at least one duration like 1:58:40.")
                return
            total_lectures = len(durations)
        elif cfg.detection_mode == "pixel_match":
            if cfg.watch_pixel is None:
                messagebox.showwarning("Missing Pixel", "Pick a Watch Pixel in Tab 2.")
                return
            total_lectures = cfg.lecture_count
        else:
            if cfg.watch_region is None:
                messagebox.showwarning("Missing Region", "Pick a Watch Region in Tab 2.")
                return
            total_lectures = cfg.lecture_count

        cfg.save(CONFIG_PATH)
        self.progress.configure(maximum=total_lectures, value=0)

        self._engine = LectureRecorderEngine(
            config=cfg,
            on_log=lambda m: self.after(0, self.append_log, m),
            on_status=lambda s: self.after(0, self.lbl_status.config, {"text": s}),
            on_progress=lambda cur, _tot: self.after(0, self.progress.configure, {"value": cur}),
            on_finished=lambda ok, msg: self.after(0, self._on_finished, ok, msg),
        )
        self.btn_start.config(state="disabled")
        self.btn_pause.config(state="normal", text="Pause")
        self.btn_stop.config(state="normal")
        self._engine.start()

    def _toggle_pause(self) -> None:
        if self._engine and self._engine.is_running:
            paused = self._engine.toggle_pause()
            self.btn_pause.config(text="Resume" if paused else "Pause")

    def _stop(self) -> None:
        if self._engine and self._engine.is_running:
            self._engine.stop()
            self.append_log("Stop requested...")

    def _on_finished(self, ok: bool, msg: str) -> None:
        self.btn_start.config(state="normal")
        self.btn_pause.config(state="disabled", text="Pause")
        self.btn_stop.config(state="disabled")
        self.lbl_status.config(text=msg)

    def _start_global_hotkey(self) -> None:
        try:
            self._hotkey_listener = pynput_keyboard.GlobalHotKeys({"<f12>": lambda: self.after(0, self._stop)})
            self._hotkey_listener.start()
        except Exception as exc:
            self.append_log(f"Global F12 hotkey unavailable: {exc}")

    def _on_close(self) -> None:
        try:
            self._build_config().save(CONFIG_PATH)
        except Exception:
            pass
        if self._engine and self._engine.is_running:
            self._engine.stop()
        if self._hotkey_listener is not None:
            self._hotkey_listener.stop()
        self.destroy()


if __name__ == "__main__":
    enable_dpi_awareness()
    app = LectureRecorderApp()
    app.mainloop()
