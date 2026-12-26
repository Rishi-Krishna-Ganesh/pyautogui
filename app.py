"""Desktop GUI for automating lecture-by-lecture OBS recording."""

from __future__ import annotations

import ctypes
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

from pynput import keyboard as pynput_keyboard

from recorder_engine import (
    AutomationConfig,
    LectureRecorderEngine,
    grab_pixel,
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


class LectureRecorderApp(tk.Tk):
    """Main desktop GUI window."""

    def __init__(self) -> None:
        super().__init__()
        self.title("Lecture Auto-Recorder (OBS + End Detection)")
        self.geometry("760x740")
        self.minsize(680, 660)

        self._engine: LectureRecorderEngine | None = None
        self._hotkey_listener: pynput_keyboard.GlobalHotKeys | None = None

        self._play_pos: tuple[int, int] | None = None
        self._next_pos: tuple[int, int] | None = None
        self._watch_region: tuple[int, int, int, int] | None = None
        self._watch_pixel: tuple[int, int] | None = None
        self._target_rgb: tuple[int, int, int] = (255, 255, 255)

        self._build_ui()
        self._load_initial_config()
        self._start_global_hotkey()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self) -> None:
        pad = {"padx": 8, "pady": 4}
        main = ttk.Frame(self, padding=10)
        main.pack(fill="both", expand=True)

        # --- OBS & Lecture Count ---
        obs_frame = ttk.LabelFrame(main, text="1. OBS Studio & Lecture Settings", padding=8)
        obs_frame.pack(fill="x", pady=(0, 8))

        self.var_count = tk.IntVar(value=5)
        self.var_obs_start = tk.StringVar(value="f9")
        self.var_obs_stop = tk.StringVar(value="f10")
        self.var_next_hotkey = tk.StringVar(value="")

        ttk.Label(obs_frame, text="Lectures to record:").grid(row=0, column=0, sticky="w", **pad)
        ttk.Spinbox(obs_frame, from_=1, to=500, textvariable=self.var_count, width=8).grid(
            row=0, column=1, sticky="w", **pad
        )

        ttk.Label(obs_frame, text="OBS Start Hotkey:").grid(row=0, column=2, sticky="w", **pad)
        ttk.Entry(obs_frame, textvariable=self.var_obs_start, width=16).grid(
            row=0, column=3, sticky="w", **pad
        )

        ttk.Label(obs_frame, text="OBS Stop Hotkey:").grid(row=1, column=2, sticky="w", **pad)
        ttk.Entry(obs_frame, textvariable=self.var_obs_stop, width=16).grid(
            row=1, column=3, sticky="w", **pad
        )

        ttk.Label(obs_frame, text="Next Hotkey (optional):").grid(row=1, column=0, sticky="w", **pad)
        ttk.Entry(obs_frame, textvariable=self.var_next_hotkey, width=16).grid(
            row=1, column=1, sticky="w", **pad
        )

        # --- Mouse Coordinates ---
        coord_frame = ttk.LabelFrame(main, text="2. Screen Click Targets (Optional if using hotkeys/autoplay)", padding=8)
        coord_frame.pack(fill="x", pady=(0, 8))

        self.lbl_play = ttk.Label(coord_frame, text="Play Button: Not set", width=32)
        self.lbl_play.grid(row=0, column=0, sticky="w", **pad)
        ttk.Button(coord_frame, text="Pick Play Point", command=self._pick_play).grid(row=0, column=1, **pad)
        ttk.Button(coord_frame, text="Clear", command=self._clear_play).grid(row=0, column=2, **pad)

        self.lbl_next = ttk.Label(coord_frame, text="Next Button: Not set", width=32)
        self.lbl_next.grid(row=1, column=0, sticky="w", **pad)
        ttk.Button(coord_frame, text="Pick Next Point", command=self._pick_next).grid(row=1, column=1, **pad)
        ttk.Button(coord_frame, text="Clear", command=self._clear_next).grid(row=1, column=2, **pad)

        # --- Video End Detection ---
        det_frame = ttk.LabelFrame(main, text="3. End-of-Lecture Detection", padding=8)
        det_frame.pack(fill="x", pady=(0, 8))

        self.var_mode = tk.StringVar(value="still_screen")
        mode_row = ttk.Frame(det_frame)
        mode_row.pack(fill="x", pady=(0, 6))
        ttk.Label(mode_row, text="Detection Mode:").pack(side="left", padx=(0, 10))
        ttk.Radiobutton(
            mode_row, text="Still Screen (Video Stops)", variable=self.var_mode,
            value="still_screen", command=self._update_mode_fields
        ).pack(side="left", padx=6)
        ttk.Radiobutton(
            mode_row, text="Pixel Color Match", variable=self.var_mode,
            value="pixel_match", command=self._update_mode_fields
        ).pack(side="left", padx=6)
        ttk.Radiobutton(
            mode_row, text="Fixed Duration", variable=self.var_mode,
            value="fixed_duration", command=self._update_mode_fields
        ).pack(side="left", padx=6)

        self.still_frame = ttk.Frame(det_frame)
        self.lbl_region = ttk.Label(self.still_frame, text="Watch Region: Not set", width=34)
        self.lbl_region.grid(row=0, column=0, sticky="w", **pad)
        ttk.Button(self.still_frame, text="Pick Watch Region", command=self._pick_region).grid(
            row=0, column=1, **pad
        )
        self.var_still_sec = tk.DoubleVar(value=5.0)
        self.var_still_thresh = tk.DoubleVar(value=1.5)
        ttk.Label(self.still_frame, text="Still seconds:").grid(row=1, column=0, sticky="w", **pad)
        ttk.Spinbox(self.still_frame, from_=1, to=120, increment=0.5, textvariable=self.var_still_sec, width=8).grid(
            row=1, column=1, sticky="w", **pad
        )
        ttk.Label(self.still_frame, text="Diff threshold (0-255):").grid(row=1, column=2, sticky="w", **pad)
        ttk.Spinbox(self.still_frame, from_=0.1, to=50.0, increment=0.5, textvariable=self.var_still_thresh, width=8).grid(
            row=1, column=3, sticky="w", **pad
        )

        self.pixel_frame = ttk.Frame(det_frame)
        self.lbl_pixel = ttk.Label(self.pixel_frame, text="Watch Pixel: Not set | RGB: (255, 255, 255)", width=42)
        self.lbl_pixel.grid(row=0, column=0, columnspan=2, sticky="w", **pad)
        ttk.Button(self.pixel_frame, text="Pick Pixel & Color", command=self._pick_pixel).grid(
            row=0, column=2, **pad
        )
        self.var_color_tol = tk.IntVar(value=20)
        ttk.Label(self.pixel_frame, text="Color tolerance:").grid(row=1, column=0, sticky="w", **pad)
        ttk.Spinbox(self.pixel_frame, from_=0, to=100, textvariable=self.var_color_tol, width=8).grid(
            row=1, column=1, sticky="w", **pad
        )

        # --- Timings ---
        time_frame = ttk.LabelFrame(main, text="4. Timings (seconds)", padding=8)
        time_frame.pack(fill="x", pady=(0, 8))

        self.var_min_sec = tk.DoubleVar(value=5.0)
        self.var_max_sec = tk.DoubleVar(value=7200.0)
        self.var_startup = tk.DoubleVar(value=3.0)
        self.var_between = tk.DoubleVar(value=3.0)

        ttk.Label(time_frame, text="Min lecture (s):").grid(row=0, column=0, sticky="w", **pad)
        ttk.Spinbox(time_frame, from_=0, to=3600, textvariable=self.var_min_sec, width=8).grid(row=0, column=1, **pad)
        ttk.Label(time_frame, text="Max / Fixed (s):").grid(row=0, column=2, sticky="w", **pad)
        ttk.Spinbox(time_frame, from_=5, to=43200, textvariable=self.var_max_sec, width=10).grid(row=0, column=3, **pad)

        ttk.Label(time_frame, text="Startup delay (s):").grid(row=1, column=0, sticky="w", **pad)
        ttk.Spinbox(time_frame, from_=0, to=60, textvariable=self.var_startup, width=8).grid(row=1, column=1, **pad)
        ttk.Label(time_frame, text="Next load delay (s):").grid(row=1, column=2, sticky="w", **pad)
        ttk.Spinbox(time_frame, from_=0, to=60, textvariable=self.var_between, width=10).grid(row=1, column=3, **pad)

        # --- Action Buttons ---
        btn_row = ttk.Frame(main)
        btn_row.pack(fill="x", pady=(0, 8))

        self.btn_start = ttk.Button(btn_row, text="Start Recording", command=self._start)
        self.btn_start.pack(side="left", padx=(0, 6))
        self.btn_pause = ttk.Button(btn_row, text="Pause", command=self._toggle_pause, state="disabled")
        self.btn_pause.pack(side="left", padx=(0, 6))
        self.btn_stop = ttk.Button(btn_row, text="Stop (F12)", command=self._stop, state="disabled")
        self.btn_stop.pack(side="left", padx=(0, 16))

        ttk.Button(btn_row, text="Save Config", command=self._save_dialog).pack(side="right", padx=(6, 0))
        ttk.Button(btn_row, text="Load Config", command=self._load_dialog).pack(side="right")

        # --- Progress & Status ---
        self.progress = ttk.Progressbar(main, mode="determinate")
        self.progress.pack(fill="x", pady=(0, 4))
        self.lbl_status = ttk.Label(main, text="Ready. Emergency Stop: press F12 or move mouse to top-left corner.")
        self.lbl_status.pack(anchor="w", pady=(0, 6))

        # --- Log Output ---
        self.txt_log = scrolledtext.ScrolledText(main, height=10, state="disabled", font=("Consolas", 9))
        self.txt_log.pack(fill="both", expand=True)

        self._update_mode_fields()

    def _update_mode_fields(self) -> None:
        self.still_frame.pack_forget()
        self.pixel_frame.pack_forget()
        mode = self.var_mode.get()
        if mode == "still_screen":
            self.still_frame.pack(fill="x")
        elif mode == "pixel_match":
            self.pixel_frame.pack(fill="x")

    def _pick_play(self) -> None:
        self.iconify()
        self.after(200, lambda: ScreenPointPicker(self, "Click the Play button", self._on_play_picked))

    def _on_play_picked(self, pos: tuple[int, int], _rgb: tuple[int, int, int]) -> None:
        self.deiconify()
        self._play_pos = pos
        self.lbl_play.config(text=f"Play Button: {pos}")

    def _clear_play(self) -> None:
        self._play_pos = None
        self.lbl_play.config(text="Play Button: Not set")

    def _pick_next(self) -> None:
        self.iconify()
        self.after(200, lambda: ScreenPointPicker(self, "Click the Next Lecture button", self._on_next_picked))

    def _on_next_picked(self, pos: tuple[int, int], _rgb: tuple[int, int, int]) -> None:
        self.deiconify()
        self._next_pos = pos
        self.lbl_next.config(text=f"Next Button: {pos}")

    def _clear_next(self) -> None:
        self._next_pos = None
        self.lbl_next.config(text="Next Button: Not set")

    def _pick_region(self) -> None:
        self.iconify()
        self.after(200, lambda: ScreenRegionPicker(self, "Drag over the video player area", self._on_region_picked))

    def _on_region_picked(self, region: tuple[int, int, int, int]) -> None:
        self.deiconify()
        self._watch_region = region
        self.lbl_region.config(text=f"Watch Region: {region}")

    def _pick_pixel(self) -> None:
        self.iconify()
        self.after(200, lambda: ScreenPointPicker(self, "Click the pixel to watch for end-of-video color", self._on_pixel_picked))

    def _on_pixel_picked(self, pos: tuple[int, int], rgb: tuple[int, int, int]) -> None:
        self.deiconify()
        self._watch_pixel = pos
        self._target_rgb = rgb
        self.lbl_pixel.config(text=f"Watch Pixel: {pos} | RGB: {rgb}")

    def _build_config(self) -> AutomationConfig:
        return AutomationConfig(
            lecture_count=int(self.var_count.get()),
            obs_start_hotkey=self.var_obs_start.get().strip(),
            obs_stop_hotkey=self.var_obs_stop.get().strip(),
            play_pos=self._play_pos,
            next_pos=self._next_pos,
            next_hotkey=self.var_next_hotkey.get().strip(),
            detection_mode=self.var_mode.get(),  # type: ignore[arg-type]
            watch_region=self._watch_region,
            watch_pixel=self._watch_pixel,
            target_rgb=self._target_rgb,
            color_tolerance=int(self.var_color_tol.get()),
            still_threshold=float(self.var_still_thresh.get()),
            still_seconds=float(self.var_still_sec.get()),
            min_lecture_seconds=float(self.var_min_sec.get()),
            max_lecture_seconds=float(self.var_max_sec.get()),
            startup_delay=float(self.var_startup.get()),
            between_delay=float(self.var_between.get()),
        )

    def _apply_config(self, cfg: AutomationConfig) -> None:
        self.var_count.set(cfg.lecture_count)
        self.var_obs_start.set(cfg.obs_start_hotkey)
        self.var_obs_stop.set(cfg.obs_stop_hotkey)
        self.var_next_hotkey.set(cfg.next_hotkey)
        self.var_mode.set(cfg.detection_mode)
        self.var_still_sec.set(cfg.still_seconds)
        self.var_still_thresh.set(cfg.still_threshold)
        self.var_color_tol.set(cfg.color_tolerance)
        self.var_min_sec.set(cfg.min_lecture_seconds)
        self.var_max_sec.set(cfg.max_lecture_seconds)
        self.var_startup.set(cfg.startup_delay)
        self.var_between.set(cfg.between_delay)

        self._play_pos = cfg.play_pos
        self.lbl_play.config(text=f"Play Button: {cfg.play_pos}" if cfg.play_pos else "Play Button: Not set")

        self._next_pos = cfg.next_pos
        self.lbl_next.config(text=f"Next Button: {cfg.next_pos}" if cfg.next_pos else "Next Button: Not set")

        self._watch_region = cfg.watch_region
        self.lbl_region.config(text=f"Watch Region: {cfg.watch_region}" if cfg.watch_region else "Watch Region: Not set")

        self._watch_pixel = cfg.watch_pixel
        self._target_rgb = cfg.target_rgb
        self.lbl_pixel.config(
            text=f"Watch Pixel: {cfg.watch_pixel} | RGB: {cfg.target_rgb}"
            if cfg.watch_pixel
            else f"Watch Pixel: Not set | RGB: {cfg.target_rgb}"
        )
        self._update_mode_fields()

    def _load_initial_config(self) -> None:
        if CONFIG_PATH.exists():
            try:
                self._apply_config(AutomationConfig.load(CONFIG_PATH))
                self._append_log(f"Loaded config from {CONFIG_PATH.name}.")
            except Exception as exc:
                self._append_log(f"Could not load {CONFIG_PATH.name}: {exc}")

    def _save_dialog(self) -> None:
        path = filedialog.asksaveasfilename(
            defaultextension=".json",
            filetypes=[("JSON files", "*.json")],
            initialfile="config.json",
        )
        if path:
            self._build_config().save(path)
            self._append_log(f"Saved config to {path}.")

    def _load_dialog(self) -> None:
        path = filedialog.askopenfilename(filetypes=[("JSON files", "*.json")])
        if path:
            self._apply_config(AutomationConfig.load(path))
            self._append_log(f"Loaded config from {path}.")

    def _append_log(self, msg: str) -> None:
        self.txt_log.configure(state="normal")
        self.txt_log.insert("end", msg + "\n")
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")

    def _start(self) -> None:
        cfg = self._build_config()
        if cfg.detection_mode == "still_screen" and cfg.watch_region is None:
            messagebox.showwarning("Missing Region", "Please pick a Watch Region for Still Screen mode.")
            return
        if cfg.detection_mode == "pixel_match" and cfg.watch_pixel is None:
            messagebox.showwarning("Missing Pixel", "Please pick a Watch Pixel for Pixel Color Match mode.")
            return
        if cfg.lecture_count > 1 and cfg.next_pos is None and not cfg.next_hotkey:
            if not messagebox.askyesno(
                "No Next Action",
                "Neither Next Button nor Next Hotkey is set. Continue anyway (e.g. if your player auto-plays)?",
            ):
                return

        cfg.save(CONFIG_PATH)
        self.progress.configure(maximum=cfg.lecture_count, value=0)

        self._engine = LectureRecorderEngine(
            config=cfg,
            on_log=lambda m: self.after(0, self._append_log, m),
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
            self._append_log("Stop requested...")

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
            self._append_log(f"Global F12 hotkey unavailable: {exc}")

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
