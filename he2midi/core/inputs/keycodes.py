"""USB HID Usage Page 0x07 (ANSI + ISO) / 0x0C keycode labels and KeyId formatting."""

from __future__ import annotations

# Standard USB HID Usage Page 0x07 (Keyboard/Keypad) labels
HID_USAGE_PAGE_KEYBOARD = 0x07
HID_USAGE_PAGE_CONSUMER = 0x0C


class SC:
    """Shared USB HID / AnalogSense scancode constants for matrix layout tables."""

    NONE = 0x00
    ESC = 0x29
    F1, F2, F3, F4, F5, F6 = 0x3A, 0x3B, 0x3C, 0x3D, 0x3E, 0x3F
    F7, F8, F9, F10, F11, F12 = 0x40, 0x41, 0x42, 0x43, 0x44, 0x45
    PRTSCR, INS, HOME, PGUP, DEL, END, PGDN = 0x46, 0x49, 0x4A, 0x4B, 0x4C, 0x4D, 0x4E
    GRV = 0x35
    K1, K2, K3, K4, K5, K6, K7, K8, K9, K0 = 0x1E, 0x1F, 0x20, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27
    MINS, EQL, BSPC, TAB = 0x2D, 0x2E, 0x2A, 0x2B
    Q, W, E, R, T, Y, U, I, O, P = 0x14, 0x1A, 0x08, 0x15, 0x17, 0x1C, 0x18, 0x0C, 0x12, 0x13
    LBRC, RBRC, BSLS, NUHS = 0x2F, 0x30, 0x31, 0x32
    CAPS = 0x39
    A, S, D, F, G, H, J, K, L = 0x04, 0x16, 0x07, 0x09, 0x0A, 0x0B, 0x0D, 0x0E, 0x0F
    SCLN, QUOT, ENT = 0x33, 0x34, 0x28
    LSFT, NUBS = 0xE1, 0x64
    Z, X, C, V, B, N, M = 0x1D, 0x1B, 0x06, 0x19, 0x05, 0x11, 0x10
    COMM, DOT, SLSH, RSFT = 0x36, 0x37, 0x38, 0xE5
    LCTL, LGUI, LALT, SPC, RALT, RGUI, RCTL, CTX = 0xE0, 0xE3, 0xE2, 0x2C, 0xE6, 0xE7, 0xE4, 0x65
    UP, DOWN, LEFT, RIGHT = 0x52, 0x51, 0x50, 0x4F
    NLCK, PSLS, PAST, PMNS, PPLS, PENT = 0x53, 0x54, 0x55, 0x56, 0x57, 0x58
    P1, P2, P3, P4, P5, P6, P7, P8, P9, P0, PDOT = (
        0x59, 0x5A, 0x5B, 0x5C, 0x5D, 0x5E, 0x5F, 0x60, 0x61, 0x62, 0x63
    )
    OEM1, OEM2, OEM3, FN = 0x403, 0x404, 0x405, 0x409

HID_KEYBOARD_LABELS: dict[int, str] = {
    0x04: "A",
    0x05: "B",
    0x06: "C",
    0x07: "D",
    0x08: "E",
    0x09: "F",
    0x0A: "G",
    0x0B: "H",
    0x0C: "I",
    0x0D: "J",
    0x0E: "K",
    0x0F: "L",
    0x10: "M",
    0x11: "N",
    0x12: "O",
    0x13: "P",
    0x14: "Q",
    0x15: "R",
    0x16: "S",
    0x17: "T",
    0x18: "U",
    0x19: "V",
    0x1A: "W",
    0x1B: "X",
    0x1C: "Y",
    0x1D: "Z",
    0x1E: "1",
    0x1F: "2",
    0x20: "3",
    0x21: "4",
    0x22: "5",
    0x23: "6",
    0x24: "7",
    0x25: "8",
    0x26: "9",
    0x27: "0",
    0x28: "Enter",
    0x29: "Esc",
    0x2A: "Backspace",
    0x2B: "Tab",
    0x2C: "Space",
    0x2D: "-",
    0x2E: "=",
    0x2F: "[",
    0x30: "]",
    0x31: "Backslash",
    0x32: "ISO Hash",
    0x33: ";",
    0x34: "'",
    0x35: "`",
    0x36: ",",
    0x37: ".",
    0x38: "/",
    0x39: "Caps Lock",
    0x3A: "F1",
    0x3B: "F2",
    0x3C: "F3",
    0x3D: "F4",
    0x3E: "F5",
    0x3F: "F6",
    0x40: "F7",
    0x41: "F8",
    0x42: "F9",
    0x43: "F10",
    0x44: "F11",
    0x45: "F12",
    0x46: "Print Screen",
    0x47: "Scroll Lock",
    0x48: "Pause",
    0x49: "Insert",
    0x4A: "Home",
    0x4B: "Page Up",
    0x4C: "Delete",
    0x4D: "End",
    0x4E: "Page Down",
    0x4F: "Right Arrow",
    0x50: "Left Arrow",
    0x51: "Down Arrow",
    0x52: "Up Arrow",
    0x53: "Num Lock",
    0x54: "Num /",
    0x55: "Num *",
    0x56: "Num -",
    0x57: "Num +",
    0x58: "Num Enter",
    0x59: "Num 1",
    0x5A: "Num 2",
    0x5B: "Num 3",
    0x5C: "Num 4",
    0x5D: "Num 5",
    0x5E: "Num 6",
    0x5F: "Num 7",
    0x60: "Num 8",
    0x61: "Num 9",
    0x62: "Num 0",
    0x63: "Num .",
    0x64: "ISO Backslash",
    0x65: "Menu",
    0x66: "Power",
    0x67: "Num =",
    0x68: "F13",
    0x69: "F14",
    0x6A: "F15",
    0x6B: "F16",
    0x6C: "F17",
    0x6D: "F18",
    0x6E: "F19",
    0x6F: "F20",
    0x70: "F21",
    0x71: "F22",
    0x72: "F23",
    0x73: "F24",
    0x85: "Num ,",
    0x87: "Int'l 1 (Ro)",
    0x88: "Int'l 2 (Kana)",
    0x89: "Int'l 3 (Yen)",
    0x8A: "Int'l 4 (Henkan)",
    0x8B: "Int'l 5 (Muhenkan)",
    0x90: "Lang 1 (Hangul)",
    0x91: "Lang 2 (Hanja)",
    0xE0: "Left Ctrl",
    0xE1: "Left Shift",
    0xE2: "Left Alt",
    0xE3: "Left Meta",
    0xE4: "Right Ctrl",
    0xE5: "Right Shift",
    0xE6: "Right Alt",
    0xE7: "Right Meta",
}

# Standard USB HID Usage Page 0x0C (Consumer / Media) labels
HID_CONSUMER_LABELS: dict[int, str] = {
    0xB5: "Next Track",
    0xB6: "Prev Track",
    0xB7: "Stop",
    0xCD: "Play / Pause",
    0xE2: "Mute",
    0xE9: "Volume Up",
    0xEA: "Volume Down",
    0x183: "Media Player",
    0x18A: "Mail",
    0x192: "Calculator",
    0x194: "File Browser",
    0x221: "Search",
    0x223: "Browser Home",
    0x224: "Browser Back",
    0x225: "Browser Forward",
}

_GAMEPAD_AXIS_LABELS: dict[str, str] = {
    "lt": "LT",
    "rt": "RT",
    "lx": "Left Stick X",
    "ly": "Left Stick Y",
    "rx": "Right Stick X",
    "ry": "Right Stick Y",
    "x": "Axis X",
    "y": "Axis Y",
    "z": "Axis Z",
    "r": "Axis R",
    "u": "Axis U",
    "v": "Axis V",
}

_OEM_KEY_LABELS: dict[str, str] = {
    "brightness_up": "Brightness Up",
    "brightness_down": "Brightness Down",
    "profile1": "Profile 1",
    "profile2": "Profile 2",
    "profile3": "Profile 3",
    "profile_switch": "Profile Switch",
    "fn": "Fn",
}

# AnalogSense / Wooting 0x3XX consumer scancodes modulo 0x100 -> full HID Usage Page 0x0C usage IDs
_ANALOGSENSE_CONSUMER_OVERRIDES: dict[int, int] = {
    0x323: 0x223,  # Browser Home
    0x383: 0x183,  # Media Player
    0x38A: 0x18A,  # Mail
    0x392: 0x192,  # Calculator
    0x394: 0x194,  # File Browser
}

_ANALOGSENSE_OEM_NAMES: dict[int, str] = {
    0x401: "brightness_up",
    0x402: "brightness_down",
    0x403: "profile1",
    0x404: "profile2",
    0x405: "profile3",
    0x408: "profile_switch",
    0x409: "fn",
}


def analogsense_scancode_to_key_id(scancode: int) -> str | None:
    """Convert an AnalogSense / Wooting scancode (0x07, 0x3XX media, 0x4XX OEM) to canonical KeyId."""
    if scancode <= 0:
        return None
    hi = (scancode >> 8) & 0xFF
    lo = scancode & 0xFF
    if hi == 0:
        return hid_key_id(HID_USAGE_PAGE_KEYBOARD, lo)
    if hi == 0x03:
        usage_id = _ANALOGSENSE_CONSUMER_OVERRIDES.get(scancode, lo)
        return hid_key_id(HID_USAGE_PAGE_CONSUMER, usage_id)
    if hi == 0x04:
        oem_name = _ANALOGSENSE_OEM_NAMES.get(scancode)
        if oem_name is not None:
            return f"vendor:oem:{oem_name}"
        return f"vendor:oem:{scancode:03x}"
    return f"vendor:scancode:{scancode:04x}"


def hid_key_id(usage_page: int, usage_id: int) -> str:
    """Build canonical HID KeyId string such as 'hid:07:e0' or 'hid:0c:e2'."""
    return f"hid:{usage_page:02x}:{usage_id:02x}"


def format_hid_usage_label(usage_page: int, usage_id: int) -> str:
    """Return human-readable label for a USB HID (usage_page, usage_id) pair."""
    if usage_page == HID_USAGE_PAGE_KEYBOARD:
        return HID_KEYBOARD_LABELS.get(usage_id, f"HID 07:{usage_id:02X}")
    if usage_page == HID_USAGE_PAGE_CONSUMER:
        return HID_CONSUMER_LABELS.get(usage_id, f"Media 0C:{usage_id:02X}")
    return f"HID {usage_page:02X}:{usage_id:02X}"


def format_key_label(key_id: str) -> str:
    """Convert any canonical KeyId string into a human-readable UI/CLI label."""
    if not key_id:
        return ""

    parts = key_id.split(":")
    ns = parts[0]

    if ns == "hid" and len(parts) == 3:
        try:
            page = int(parts[1], 16)
            usage = int(parts[2], 16)
            return format_hid_usage_label(page, usage)
        except ValueError:
            return key_id

    if ns == "vendor" and len(parts) == 3:
        vendor, raw_idx = parts[1], parts[2]
        if vendor == "sayo":
            try:
                return f"Sayo Key {int(raw_idx) + 1}"
            except ValueError:
                return f"Sayo Key {raw_idx}"
        if vendor == "oem":
            return _OEM_KEY_LABELS.get(raw_idx, f"OEM {raw_idx.upper()}")
        return f"{vendor.capitalize()} {raw_idx}"

    if ns == "matrix" and len(parts) == 2:
        return f"Matrix Key {parts[1]}"

    if ns == "gamepad" and len(parts) == 4:
        api, raw_ctrl, axis = parts[1], parts[2], parts[3].lower()
        axis_label = _GAMEPAD_AXIS_LABELS.get(axis, axis.upper())
        try:
            ctrl_num = int(raw_ctrl) + 1
        except ValueError:
            ctrl_num = raw_ctrl  # type: ignore[assignment]
        if api == "xinput":
            return f"XInput {ctrl_num} · {axis_label}"
        if api == "dinput":
            return f"Joystick {ctrl_num} · {axis_label}"
        return f"Gamepad {ctrl_num} · {axis_label}"

    return key_id
