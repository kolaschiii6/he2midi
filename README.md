# he2midi

Lightweight Windows application (GUI + ultra-light CLI) that converts **Hall Effect magnetic switch travel** into smooth, customizable **0–127 MIDI CC** signals for DAWs, synths, expression pedals, amp sims, and FX plugins.

## Features

- **Plug-and-play calibration:** Auto-detects your active switch and maps physical travel directly to 0–127 MIDI CC.
- **Customizable response:** Built-in presets, `Linear` / `Exp` / `Log` / `S-Curve` shaping, deadzones, EMA smoothing, hysteresis anti-jitter, `Continuous` / `Latch` modes, invert, and optional **Auto-Gate CC** (e.g., auto-engage wah).
- **One-click MIDI Learn Sweep:** Emits a clean `0 → 127 → 0` CC sweep so your DAW or VST binds the control reliably.
- **Clean UI & low overhead:** Minimizes to the Windows System Tray while keeping the 500 Hz MIDI engine active in the background, plus a standalone zero-GUI CLI (`--cli`).

## Currently Supported Hardware

- **SayoDevice O3C** (direct read-only HID — works out of the box with no controller remapping required)
- **Any Hall Effect keyboard/keypad** with analog gamepad/XInput/DirectInput mode enabled

## Quick Start (Windows `.exe`)

1. Install and open [**loopMIDI**](https://www.tobias-erichsen.de/software/loopmidi.html) and click **`+`** to create a virtual MIDI port.
2. Download and run `he2midi.exe` (GUI) or `he2midi-cli.exe` (CLI) from **Releases**.
3. Click **Detect & Calibrate Switch**, press your switch all the way down, and release.
4. In your DAW / VST, enable MIDI Learn on the target parameter and click **Send MIDI Learn Sweep**.

## Running from Source

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -e ".[gui]"

# Launch GUI (default)
.\.venv\Scripts\python main.py

# Launch lightweight CLI
.\.venv\Scripts\python main.py --cli

# Reset saved config
.\.venv\Scripts\python main.py --reset-config
```

### Building Windows Executables

```powershell
.\.venv\Scripts\pip install -e ".[gui,dev]"
powershell -ExecutionPolicy Bypass -File .\build_exe.ps1
```

Outputs `dist/he2midi.exe` and `dist/he2midi-cli.exe` (built with `--noupx`).

### Running Tests

```powershell
.\.venv\Scripts\python -m unittest discover -s tests -v
```

## License

Released under the [MIT License](LICENSE).
