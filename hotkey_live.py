"""Keyboard-driven live light performance mode.

Keys 1-5 flash the corresponding room light:
  - Key-down: instantly snap the light to full brightness
  - After flash_sustain_ms: begin fade-out over flash_fade_ms
  - Key-up: no effect (flash completes regardless of hold time)

Global effect keys (also available):
  SPACE  = flash all lights
  B      = blackout
  S      = strobe toggle (all lights)
  D      = drop combo (blackout → white → strobe)
  F      = cycle palette
  Q      = quit

Run standalone:
    python hotkey_live.py

Or wire into visualizer via --hotkeys flag (mode appended to priority chain).
"""

import sys
import time
import threading
import msvcrt

from effects import hsb_to_rgb, StrobeEffect
from streaming import HueStream
from bridge import load_config


# ── Palette definitions (HSB hue values for each light position) ──────────────

PALETTES = {
    "rainbow": [0, 13107, 26214, 43691, 56000],    # red, orange, green, blue, magenta
    "warm":    [0, 4000, 7000, 10000, 14000],        # red → amber
    "cool":    [32768, 38000, 43691, 49000, 54613],  # cyan → blue-violet
    "neon":    [0, 21845, 43691, 54613, 65535],      # red, green, blue, purple, pink
    "white":   [0, 0, 0, 0, 0],                     # all white (sat=0)
}
PALETTE_NAMES = list(PALETTES.keys())


class FlashState:
    """Tracks the sustain/fade lifecycle for a single light."""

    __slots__ = ["active", "hue", "sat", "bri", "phase",
                 "phase_start", "sustain_s", "fade_s", "from_bri"]

    def __init__(self):
        self.active = False
        self.hue = 0
        self.sat = 254
        self.bri = 0
        self.phase = "idle"       # idle | sustain | fade
        self.phase_start = 0.0
        self.sustain_s = 0.15
        self.fade_s = 0.20
        self.from_bri = 0

    def trigger(self, hue, sat, sustain_s, fade_s):
        """Fire a new flash, interrupting any in-progress flash."""
        self.hue = hue
        self.sat = sat
        self.bri = 254
        self.phase = "sustain"
        self.phase_start = time.perf_counter()
        self.sustain_s = sustain_s
        self.fade_s = fade_s
        self.from_bri = 254
        self.active = True

    def update(self):
        """Advance the state machine. Returns current (h, s, b)."""
        if not self.active:
            return (self.hue, self.sat, 0)

        now = time.perf_counter()
        elapsed = now - self.phase_start

        if self.phase == "sustain":
            if elapsed >= self.sustain_s:
                self.phase = "fade"
                self.phase_start = now
                self.from_bri = self.bri
            else:
                self.bri = 254

        if self.phase == "fade":
            if self.fade_s <= 0 or elapsed >= self.fade_s:
                self.bri = 0
                self.active = False
                self.phase = "idle"
            else:
                progress = elapsed / self.fade_s
                self.bri = int(self.from_bri * (1.0 - progress))

        return (self.hue, self.sat, self.bri)

    def force_off(self):
        self.active = False
        self.bri = 0
        self.phase = "idle"


class HotkeyLive:
    """Keyboard-driven live light controller.

    Reads keyboard input in the main thread at ~5ms polling.
    Updates flash states and global effects, streams to Hue at update_rate fps.
    """

    def __init__(self, config):
        cfg_hl = config.get("hotkey_live", {})

        self.sustain_ms = cfg_hl.get("flash_sustain_ms", 150)
        self.fade_ms    = cfg_hl.get("flash_fade_ms", 200)
        self.update_rate = config.get("update_rate", 25)

        # Light IDs in order: [far-left, left, center, right, far-right]
        mapping = config.get("mapping", {})
        band_order = ["bass", "low_mid", "mid", "high_mid", "treble"]
        self.light_ids = [int(mapping[b]) for b in band_order if b in mapping]

        # Streaming
        self.stream = HueStream(
            config["bridge"]["ip"],
            config["bridge"]["username"],
            config["bridge"]["clientkey"],
            config["entertainment_group_id"],
        )

        # Per-light flash state
        self.flash = {lid: FlashState() for lid in self.light_ids}

        # Global effects
        self.active_effects = []
        self._strobe_on = False

        # Palette
        self.palette_idx = 0
        palette_cfg = cfg_hl.get("palette", config.get("palette", "rainbow"))
        if palette_cfg in PALETTE_NAMES:
            self.palette_idx = PALETTE_NAMES.index(palette_cfg)
        self._palette_hues = PALETTES[PALETTE_NAMES[self.palette_idx]]
        self._palette_sat = 0 if PALETTE_NAMES[self.palette_idx] == "white" else 254

        self._running = False

    # ── Color helpers ──────────────────────────────────────────────────────────

    def _light_hue(self, light_idx):
        """Return the current palette hue for light index 0-4."""
        return self._palette_hues[light_idx % len(self._palette_hues)]

    def _cycle_palette(self):
        self.palette_idx = (self.palette_idx + 1) % len(PALETTE_NAMES)
        name = PALETTE_NAMES[self.palette_idx]
        self._palette_hues = PALETTES[name]
        self._palette_sat = 0 if name == "white" else 254
        return name

    # ── Key actions ───────────────────────────────────────────────────────────

    def _flash_light(self, light_idx):
        """Trigger flash on a single light by index (0-4)."""
        if light_idx >= len(self.light_ids):
            return
        lid = self.light_ids[light_idx]
        h = self._light_hue(light_idx)
        s = self._palette_sat
        self.flash[lid].trigger(h, s, self.sustain_ms / 1000.0, self.fade_ms / 1000.0)

    def _flash_all(self):
        """Flash all 5 lights simultaneously."""
        for idx in range(len(self.light_ids)):
            self._flash_light(idx)

    def _blackout(self):
        """Instant blackout — stop all flashes and effects."""
        for state in self.flash.values():
            state.force_off()
        self.active_effects.clear()
        self._strobe_on = False

    def _toggle_strobe(self):
        """Toggle global strobe effect."""
        self._strobe_on = not self._strobe_on
        self.active_effects = [e for e in self.active_effects
                               if not isinstance(e, StrobeEffect)]
        if self._strobe_on:
            color = (self._palette_hues[0], self._palette_sat, 254)
            self.active_effects.append(
                StrobeEffect(self.light_ids, color, 12, time.perf_counter(), 999999)
            )

    def _drop_combo(self):
        """Blackout → white flash all → strobe."""
        self._blackout()
        for lid in self.light_ids:
            self.flash[lid].trigger(0, 0, self.sustain_ms / 1000.0, self.fade_ms / 1000.0)
        color = (0, 254, 254)
        self.active_effects.append(
            StrobeEffect(self.light_ids, color, 12, time.perf_counter(), 2.0)
        )

    def _handle_key(self, key):
        """Dispatch a keypress to an action. Returns status string or None."""
        if key in ('1', '2', '3', '4', '5'):
            idx = int(key) - 1
            self._flash_light(idx)
            lid = self.light_ids[idx] if idx < len(self.light_ids) else "?"
            return f"FLASH light {lid} ({PALETTE_NAMES[self.palette_idx]})"

        if key == ' ':
            self._flash_all()
            return "FLASH all"

        if key == 'b':
            self._blackout()
            return "BLACKOUT"

        if key == 's':
            self._toggle_strobe()
            return f"STROBE {'ON' if self._strobe_on else 'OFF'}"

        if key == 'd':
            self._drop_combo()
            return "DROP COMBO"

        if key == 'f':
            name = self._cycle_palette()
            return f"PALETTE → {name}"

        if key == 'q':
            self._running = False
            return "QUIT"

        return None

    # ── Per-frame rendering ────────────────────────────────────────────────────

    def _render_frame(self):
        """Compute current RGB for all lights and send to bridge."""
        now = time.perf_counter()

        # Base: per-light flash states → HSB
        hsb = {}
        for lid, state in self.flash.items():
            hsb[lid] = state.update()

        # Overlay: global effects (strobe etc.)
        expired = []
        for effect in self.active_effects:
            if effect.is_expired(now):
                expired.append(effect)
                continue
            for lid, color in effect.get_colors(now).items():
                hsb[lid] = color
        for e in expired:
            self.active_effects.remove(e)

        # Convert HSB → RGB
        return {lid: hsb_to_rgb(h, s, b) for lid, (h, s, b) in hsb.items()}

    def _render_vu(self):
        """Single-line status bar."""
        parts = []
        for i, lid in enumerate(self.light_ids):
            state = self.flash[lid]
            h, s, b = state.update()
            bar_w = 8
            filled = int(b / 254 * bar_w)
            bar = "█" * filled + "░" * (bar_w - filled)
            parts.append(f"L{i+1}│{bar}│")
        palette_name = PALETTE_NAMES[self.palette_idx]
        status = "  ".join(parts)
        effects = ""
        if self._strobe_on:
            effects += " ⚡STROBE"
        status += f"  [{palette_name}]{effects}"
        status += "  1-5=flash  B=blackout  S=strobe  D=drop  F=palette  Q=quit"
        return status

    # ── Main loop ──────────────────────────────────────────────────────────────

    def run(self):
        self.stream.connect()
        self._running = True

        interval = 1.0 / self.update_rate

        print("\nHotkey Live Mode")
        print(f"  Lights: {self.light_ids}")
        print(f"  Flash: sustain={self.sustain_ms}ms  fade={self.fade_ms}ms")
        print(f"  Palette: {PALETTE_NAMES[self.palette_idx]}")
        print()

        try:
            while self._running:
                loop_start = time.perf_counter()

                # Non-blocking key read (Windows)
                if msvcrt.kbhit():
                    ch = msvcrt.getch()
                    # Skip extended key prefix bytes
                    if ch in (b'\x00', b'\xe0'):
                        msvcrt.getch()
                    else:
                        key = ch.decode('utf-8', errors='ignore').lower()
                        desc = self._handle_key(key)
                        if desc:
                            sys.stdout.write(f"\n  ▶ {desc}\n")

                # Render and stream
                colors = self._render_frame()
                self.stream.send_colors(colors)

                # VU bar
                sys.stdout.write("\r" + self._render_vu() + "  ")
                sys.stdout.flush()

                # Pace to update_rate
                elapsed = time.perf_counter() - loop_start
                wait = interval - elapsed
                if wait > 0:
                    time.sleep(wait)

        except KeyboardInterrupt:
            pass
        finally:
            print("\n\nStopping...")
            self.stream.disconnect()


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Hotkey Live — keyboard-driven light flash")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--sustain", type=int, default=None,
                        help="Flash sustain in ms (overrides config)")
    parser.add_argument("--fade", type=int, default=None,
                        help="Flash fade in ms (overrides config)")
    parser.add_argument("--palette", choices=PALETTE_NAMES, default=None)
    args = parser.parse_args()

    config = load_config(args.config)

    # CLI overrides
    hl = config.setdefault("hotkey_live", {})
    if args.sustain is not None:
        hl["flash_sustain_ms"] = args.sustain
    if args.fade is not None:
        hl["flash_fade_ms"] = args.fade
    if args.palette is not None:
        hl["palette"] = args.palette

    controller = HotkeyLive(config)
    controller.run()


if __name__ == "__main__":
    main()
