# Third-Party Notices

`he2midi` adapts and vendors HID analog keyboard protocol definitions, matrix-to-HID
scancode tables, and report parsers originally documented and implemented by the
following MIT-licensed open-source projects.

---

## AnalogSense JavaScript SDK (`AnalogSense.js`)

- **Repository:** https://github.com/AnalogSense/JavaScript-SDK
- **License:** MIT License
- **Used in:** `he2midi/core/inputs/hid_protocols/` (`wooting.py`, `drunkdeer.py`,
  `nuphy.py`, `keychron.py`, `madlions.py`, `razer_hid.py`) and
  `he2midi/core/inputs/keycodes.py`

```text
MIT License

Copyright (c) 2024 Calamity, Inc.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## Soup (`AnalogueKeyboard`)

- **Repository:** https://github.com/calamity-inc/Soup
- **License:** MIT License
- **Used in:** `he2midi/core/inputs/hid_protocols/` (native USB HID report ID
  offsets, per-PID scaling constants, Keychron/Lemokey ISO & custom QMK
  firmware detection, and Razer Huntsman V2/V3 protocol handling)

```text
MIT License

Copyright (c) 2021-2026 Calamity, Inc.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## AnalogSense Python SDK (`AnalogSensePy`)

- **Repository:** https://github.com/girlglock/AnalogSense-Python-SDK
- **License:** MIT License
- **Used in:** Reference for Python `hidapi` interface matching and key-release
  tracking patterns across Tier 1 HID protocol adapters

```text
MIT License

Copyright (c) 2024 Calamity, Inc.
Copyright (c) 2025 Deana Brcka

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## Application Icon Artwork (`assets/icon.ico`, `assets/icon.png`)

- **Character:** Lyrica Prismriver depicted on the application icon
- **Rights Holder:** ZUN / Team Shanghai Alice

Special thanks to **ZUN** and **Team Shanghai Alice** for their generous, fan-friendly Touhou Project IP guidelines, which make it possible for community and open-source projects like `he2midi` to feature Touhou-inspired artwork!
