# Lecture Auto-Recorder (`pygui`)

Desktop GUI application for automating lecture-by-lecture screen recording with **OBS Studio** and automatic end-of-lecture detection.

## Features
- **OBS Studio Hotkey Integration**: Automatically triggers Start/Stop recording hotkeys for each lecture.
- **3 End-of-Lecture Detection Modes**:
  - **Still Screen**: Watches a selected screen region and stops recording when frames stop changing.
  - **Pixel Color Match**: Watches a single pixel until its RGB color matches a target color.
  - **Fixed Duration**: Records for a fixed duration per lecture.
- **Visual Screen Pickers**: Translucent fullscreen overlays to click Play/Next buttons or drag-select a watch region.
- **Safety Controls**: Global `F12` emergency stop hotkey, Pause/Resume, and PyAutoGUI corner fail-safe.

## Setup & Run
Requires Python 3.12+ and [`uv`](https://docs.astral.sh/uv/):

```powershell
uv sync
uv run python app.py
```

## Tests
```powershell
uv run python -m unittest -v test_recorder.py
```
