"""Live performance mode — play lights in real-time with the Exquis MIDI controller.

The Exquis is a pure MPE hex grid controller with 4 rotary encoders.
No dedicated buttons — all light control comes from playing notes on
the grid plus the encoders.

Hex grid (notes ~34-55, MPE channels 1-10):
  - Press a key → light up the corresponding zone
  - Velocity → brightness
  - Aftertouch (pressure) → saturation (light press = white, deep = vivid)
  - Pitch bend (X-axis slide) → hue shift
  - CC74 (Y-axis slide) → reserved for future use

4 Encoders (CC 41-44, channel 0):
  - Encoder 1 (CC41): Palette selection
  - Encoder 2 (CC42): Master brightness
  - Encoder 3 (CC43): Effect toggle (low=off, mid=strobe, high=beat_pulse)
  - Encoder 4 (CC44): BPM (for beat_pulse)

Modes:
  "live"   — MIDI controls all lights, FFT is ignored
  "hybrid" — MIDI overrides active lights, FFT fills the rest
  "off"    — MIDI disabled
"""

import time
from effects import hsb_to_rgb, StrobeEffect, BeatPulseEffect
from midi_input import MidiInput
from midi_light_map import MidiLightMap


class LivePerformance:
    """Engine for live MIDI-controlled light performance."""

    def __init__(self, light_ids, midi_config=None):
        cfg = midi_config or {}
        self.light_ids = list(light_ids)
        self.mode = cfg.get("mode", "live")

        # MIDI input
        device_id = cfg.get("device")
        encoder_ccs = cfg.get("encoders")
        self.midi = MidiInput(device_id=device_id, encoder_ccs=encoder_ccs)

        # Light mapping
        zones = cfg.get("zones")
        all_notes = cfg.get("all_lights_notes")
        all_range = [min(all_notes), max(all_notes)] if all_notes else None
        expr_cfg = cfg.get("expression")
        palette = cfg.get("palette", "rainbow")

        self.light_map = MidiLightMap(
            light_ids=light_ids,
            zones=zones,
            all_lights_range=all_range,
            palette=palette,
            expression_config=expr_cfg,
        )

        # Global state
        self.master_brightness = 1.0
        self.bpm = 120
        self.first_beat = 0.0

        # Active global effects
        self.active_effects = []
        self._effect_mode = "off"  # "off", "strobe", "beat_pulse"

        # Wire callbacks
        self.midi.on_note_on = self._on_note_on
        self.midi.on_note_off = self._on_note_off
        self.midi.on_aftertouch = self._on_aftertouch
        self.midi.on_polytouch = self._on_polytouch
        self.midi.on_pitchwheel = self._on_pitchwheel
        self.midi.on_control_change = self._on_cc
        self.midi.on_encoder = self._on_encoder

    def start(self):
        return self.midi.start()

    def stop(self):
        self.midi.stop()

    # ── MIDI Callbacks ──

    def _on_note_on(self, note, velocity, channel):
        self.light_map.handle_note_on(note, velocity, channel)

    def _on_note_off(self, note, velocity, channel):
        self.light_map.handle_note_off(note, velocity, channel)

    def _on_aftertouch(self, pressure, channel):
        self.light_map.handle_aftertouch(pressure, channel)

    def _on_polytouch(self, note, pressure, channel):
        lights, zone_idx = self.light_map.get_zone(note)
        if lights:
            sat = self.light_map.pressure_to_saturation(pressure)
            for lid in lights:
                state = self.light_map.light_state.get(lid)
                if state and state["active"]:
                    state["sat"] = sat

    def _on_pitchwheel(self, pitch, channel):
        self.light_map.handle_pitchwheel(pitch, channel)

    def _on_cc(self, control, value, channel):
        pass  # CC74 on MPE channels — reserved for future Y-axis effects

    def _on_encoder(self, name, value):
        if name == "palette":
            palettes = ["rainbow", "warm", "cool", "neon", "monochrome"]
            idx = int(value / 127 * (len(palettes) - 1))
            self.light_map.set_palette(palettes[idx])

        elif name == "brightness":
            self.master_brightness = max(0.05, value / 127.0)

        elif name == "effect":
            # Low third = off, middle third = strobe, high third = beat_pulse
            old_mode = self._effect_mode
            if value < 43:
                self._effect_mode = "off"
            elif value < 85:
                self._effect_mode = "strobe"
            else:
                self._effect_mode = "beat_pulse"

            if self._effect_mode != old_mode:
                self.active_effects.clear()
                now = time.perf_counter()
                if self._effect_mode == "strobe":
                    self.active_effects.append(
                        StrobeEffect(self.light_ids, (0, 0, 254), 12, now, 999999)
                    )
                elif self._effect_mode == "beat_pulse":
                    base = self.light_map.get_colors_hsb()
                    self.active_effects.append(
                        BeatPulseEffect(
                            self.light_ids, base, 0.5,
                            self.bpm, self.first_beat, now, now + 999999
                        )
                    )

        elif name == "bpm":
            self.bpm = int(60 + (value / 127) * 140)

    # ── Per-Frame Output ──

    def get_colors_rgb(self, fft_colors=None):
        """Get current light colors as RGB for streaming."""
        if self.mode == "off":
            return fft_colors or {}

        # Get base HSB from MIDI key state
        hsb_colors = self.light_map.get_colors_hsb()

        # Apply global effects on top
        now = time.perf_counter()
        expired = []
        for effect in self.active_effects:
            if effect.is_expired(now):
                expired.append(effect)
                continue
            effect_colors = effect.get_colors(now)
            for lid, hsb in effect_colors.items():
                hsb_colors[lid] = hsb
        for e in expired:
            self.active_effects.remove(e)

        # Convert HSB → RGB with master brightness
        midi_rgb = {}
        for lid, (h, s, b) in hsb_colors.items():
            scaled_b = int(b * self.master_brightness)
            midi_rgb[lid] = hsb_to_rgb(h, s, scaled_b)

        # Hybrid mode: MIDI overrides active lights, FFT fills the rest
        if self.mode == "hybrid" and fft_colors:
            active = self.light_map.get_active_lights()
            for effect in self.active_effects:
                if hasattr(effect, "light_ids"):
                    active.update(effect.light_ids)

            output = {}
            for lid in self.light_ids:
                if lid in active:
                    output[lid] = midi_rgb.get(lid, (0, 0, 0))
                else:
                    output[lid] = fft_colors.get(lid, (0, 0, 0))
            return output

        return midi_rgb

    @property
    def is_active(self):
        """True if any lights are being controlled by MIDI."""
        if self.mode == "off":
            return False
        active = self.light_map.get_active_lights()
        return len(active) > 0 or len(self.active_effects) > 0
