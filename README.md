# he2midi

Lightweight application (desktop GUI + ultra-light CLI) that converts **Hall Effect magnetic switch travel** into smooth, jitter-resistant **0–127 MIDI CC** signals for DAWs, synths, expression pedals, amp sims, and FX plugins.

---

## Features

- **Multivendor Direct HID (Tier 1):** Plug-and-play native analog HID support for Wooting, SayoDevice, DrunkDeer, NuPhy, Keychron / Lemokey HE, Madlions, and Razer Huntsman Analog — zero extra drivers or DLLs to install.
- **Smart Bind Key:** Press any Hall Effect key firmly and `he2midi` locks on automatically (swallowing OS keystrokes inside the Bind modal), with optional **Calibrate Range** for raw/uncalibrated axes.
- **Customizable DSP Response:** Built-in presets, `Linear` / `Exp` / `Log` / `S-Curve` shaping, deadzones, continuous-time EMA smoothing, optional spike filter, rate-limited MIDI CC (with endpoint bypass), hysteresis anti-jitter, `Continuous` / `Latch` peak-hold modes, invert, and **Auto-Gate CC** (e.g. auto-engage wah).
- **One-Click MIDI Learn Sweep:** Emits a clean `0 → 127 → 0` CC sweep so your DAW or VST binds the target parameter reliably.
- **Low Overhead & Diagnostics Toolkit:** Minimizes to the Windows System Tray while keeping the 500 Hz engine running in the background, plus a zero-GUI CLI (`he2midi-cli`) with `devices`, `diagnose`, and privacy-sanitized `capture` subcommands.

---

## Quick Start (Windows `.exe`)

1. Install and open [**loopMIDI**](https://www.tobias-erichsen.de/software/loopmidi.html) and click **`+`** to create a virtual MIDI port.
2. Download and run `he2midi.exe` (GUI) or `he2midi-cli.exe` (CLI) from **Releases**.
3. Click **Bind Key** (or press **`[B]`** in CLI) and press your Hall Effect switch firmly — it locks automatically at 35% travel.
   - *(Optional)* Click **Calibrate Range** (`[C]` in CLI) if you want a custom travel min/max range or are using a raw gamepad axis.
4. In your DAW / VST, enable MIDI Learn on the target parameter and click **Send MIDI Learn Sweep** (`[L]` in CLI).

Optional startup flags:
- `--cli` — launch terminal CLI mode from `he2midi.exe` / `main.py`
- `--no-wooting-sdk` — disable optional Tier 2 host Wooting Analog SDK probing
- `--reset-config` — delete saved `config.json` and start with factory defaults

---

## Hardware Compatibility Matrix

`he2midi` uses a three-tier input architecture (prioritized automatically from Tier 1 → Tier 2 → Tier 3):

### Tier A — Native Direct HID (Plug-and-Play)

| Vendor | Supported Models | Transport | Notes |
|---|---|---|---|
| **Wooting** | 60HE, 60HE+, 80HE, Two HE, UwU, Wooting One / Two | Direct HID Push (v2 10-bit / v1 8-bit) | Best-in-class latency; close Wootility WebHID tab if busy. |
| **SayoDevice** | O3C & Sayo v2 HE keypads | Direct HID Polled | Reads firmware full-travel range directly; close `sayodevice.com` tab if busy. |
| **DrunkDeer** | A75, G65, G60, G75, G75 JP | Direct HID Polled | Full ANSI + ISO matrix map; close DrunkDeer Antler WebHID tab if busy. |
| **NuPhy** | Field75 HE / V2, Air60 HE, Air75 HE, Halo65 HE | Direct HID Push | Close NuPhyIO WebHID tab if busy. |
| **Madlions** | MAD60HE, MAD68HE, MAD68R (+ newer PIDs) | Direct HID Polled | Unrecognized PIDs fall back cleanly to `matrix:<idx>` so keys stay bindable. |

### Tier B — Supported with Caveats

| Vendor / Bridge | Supported Models | Caveat / Requirement |
|---|---|---|
| **Keychron HE / Lemokey HE** | Q1 HE, Q3 HE, Q5 HE, K2 HE, Lemokey P1 HE (ANSI & ISO) | Works out of the box on stock polled QMK firmware (`POLLING_STOCK_WARNING`). For lowest latency, flash the optional [AnalogSense Custom QMK Firmware](https://analogsense.org/firmware/) — `he2midi` auto-detects and upgrades to full-matrix mode. |
| **Razer** | Huntsman V2 Analog, Huntsman Mini Analog, Huntsman V3 Pro / TKL / Mini | **Windows only.** Requires **Razer Synapse** installed and running in the background to enable HID analog reports (`NEEDS_VENDOR_SOFTWARE` shown if Synapse is stopped). |
| **Wooting Analog SDK (Optional Tier 2)** | Any third-party keyboard with a host-installed Wooting Analog SDK plugin | Automatically probed **only** if `wooting_analog_wrapper` is already installed on your system (never bundled into `he2midi`). Strictly deduplicated against Tier 1 VID/PIDs. Pass `--no-wooting-sdk` to disable probing. |

### Tier C — Universal Gamepad Fallback

| Input Type | Supported Hardware | Notes |
|---|---|---|
| **OS Gamepad (Tier 3)** | Any HE keyboard, keypad, or controller exposing XInput or DirectInput analog axes | Ranked below Tier 1 Direct HID automatically; useful for budget clones with controller/gamepad mode. |

### Known Unsupported / Fundamentally Limited Hardware

| Hardware | Reason |
|---|---|
| **SteelSeries Apex Pro** (all generations) | Firmware does not expose raw per-key analog travel over HID. |
| **Corsair K70 MAX** | Firmware does not expose raw per-key analog travel over HID. |
| **Logitech G PRO X TKL RAPID** | Firmware only reports the single deepest key rather than full per-key analog travel. |
| **Akko MOD 007 HE / MonsGeek HE** | Analog query mode disables normal digital typing; `he2midi` intentionally does not auto-enable it. |
| **Keydous HE** | Analog HID reports omit key identifiers. |

> **Tip — Digital Keystroke Coexistence:** Reading raw analog HID does **not** suppress normal OS digital typing. To prevent a bound key from triggering DAW shortcuts while playing, bind an unused key (such as **Right Ctrl**, **Menu**, or **F13–F24**), or unbind that key's digital output on a dedicated profile/layer in your keyboard configurator (Wootility, NuPhyIO, Keychron Launcher, etc).

---

## Diagnostics & Contributing New Keyboards (`capture`)

`he2midi-cli` includes built-in troubleshooting and community hardware capture commands:

```powershell
# List all discovered HE keyboards, keypads, and gamepad inputs
he2midi-cli devices
he2midi-cli devices --json

# Run full HIDAPI, Wooting SDK, MIDI port, and config diagnostics
he2midi-cli diagnose
he2midi-cli diagnose --json
```

### Submitting a Capture Fixture for an Unsupported / New Board

Want to add support for a new Hall Effect keyboard or PID? Record a 5-second **privacy-sanitized** HID packet fixture (OS device paths are replaced and serial numbers are redacted automatically):

1. Run `he2midi-cli diagnose` and note your keyboard's `VID` (and optionally `PID` / `UP` usage page) under **Vendor-Defined HID Interfaces**.
2. Close any vendor WebHID configurator tab (Wootility, NuPhyIO, Keychron Launcher, etc.).
3. Run `capture` and slowly press and release 2–3 known keys (for example, `A`, `Space`, and `Left Ctrl`):
   ```powershell
   he2midi-cli capture --vid 0x31e3 --duration 5 --out my_keyboard.jsonl
   ```
   *(Optional filters: `--pid 0x1312`, `--usage-page 0xff53`, `--interface 2`.)*
4. Open a GitHub issue or PR attaching `my_keyboard.jsonl` along with the exact keyboard model, firmware version, and which keys you pressed. You can also contact me on [Discord](https://discord.com/users/361093658478510080) (@kolaschiii6) if you have any feedback or need help.

---

## Running from Source

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -e ".[gui]"

# Launch GUI (default)
.\.venv\Scripts\python main.py

# Launch lightweight CLI
.\.venv\Scripts\python main.py --cli

# Run diagnostics without probing host Wooting SDK
.\.venv\Scripts\python main.py --cli --no-wooting-sdk diagnose
```

### Building Windows Executables

```powershell
.\.venv\Scripts\pip install -e ".[gui,dev]"
powershell -ExecutionPolicy Bypass -File .\build_exe.ps1
```

Outputs `dist/he2midi.exe` and `dist/he2midi-cli.exe` (built with `--noupx`), automatically auditing the build manifests (zero `rtmidi`, `pytest`, fixtures, or bundled Wooting SDK DLLs) and smoke-testing the frozen `he2midi-cli.exe diagnose`.

### Running Tests

```powershell
# With pytest (recommended; used in CI)
.\.venv\Scripts\python -m pytest -v

# Or with stdlib unittest (zero extra test deps)
.\.venv\Scripts\python -m unittest discover -s tests -v
```

---

## License & Third-Party Notices

Released under the [MIT License](LICENSE). See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for MIT protocol attributions (AnalogSense / Soup) and icon artwork IP credits.
