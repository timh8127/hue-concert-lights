"""Live performance mode — play lights in real-time with the Exquis MIDI controller.

Supports three sub-modes:
  "live"   — MIDI controls all lights, FFT is ignored
  "hybrid" — MIDI overrides specific lights, FFT fills the rest
  "off"    — MIDI disabled (default visualizer behavior)

Also handles encoder (palette/brightness/smoothing/BPM) and button
(blackout/strobe/beat_pulse/freeze) actions.
"""

import time
from effects import hsb_to_rgb, StrobeEffect, BeatPulseEffect
from midi_input import MidiInput
from midi_light_map import MidiLightMap


class LivePerformance:
    """Engine for live MIDI-controlled light performance.

    Wires MidiInput callbacks to MidiLightMap, manages global effects
    (strobe, beat pulse) triggered by action buttons, and provides
    per-frame color output in RGB format for the DTLS streamer.
    """

    def __init__(self, light_ids, midi_config=None):
        """
        Args:
            light_ids: list of 5 int light IDs [far-left .. far-right]
            midi_config: dict from config.yaml "midi" section
        """
        cfg = midi_config or {}
        self.light_ids = list(light_ids)
        self.mode = cfg.get("mode", "live")  # "live", "hybrid", "off"

        # MIDI input
        device_id = cfg.get("device")
        encoder_ccs = cfg.get("encoders")
        button_notes = cfg.get("buttons")
        self.midi = MidiInput(
            device_id=device_id,
            encoder_ccs=encoder_ccs,
            button_notes=button_notes,
        )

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
        self.master_brightness = 1.0   # 0.0 - 1.0 multiplier
        self.frozen = False
        self.bpm = 120
        self.first_beat = 0.0

        # Active global effects
        self.active_effects = []
        self._strobe_active = False
        self._beat_pulse_active = False

        # Wire callbacks
        self.midi.on_note_on = self._on_note_on
        self.midi.on_note_off = self._on_note_off
        self.midi.on_aftertouch = self._on_aftertouch
        self.midi.on_polytouch = self._on_polytouch
        self.midi.on_pitchwheel = self._on_pitchwheel
        self.midi.on_control_change = self._on_cc
        self.midi.on_encoder = self._on_encoder
        self.midi.on_button = self._on_button

    def start(self):
        """Start MIDI input. Returns True if device opened successfully."""
        return self.midi.start()

    def stop(self):
        """Stop MIDI input."""
        self.midi.stop()

    # ── MIDI Callbacks ──

    def _on_note_on(self, note, velocity, channel):
        if self.frozen:
            return
        self.light_map.handle_note_on(note, velocity, channel)

    def _on_note_off(self, note, velocity, channel):
        if self.frozen:
            return
        self.light_map.handle_note_off(note, velocity, channel)

    def _on_aftertouch(self, pressure, channel):
        if self.frozen:
            return
        self.light_map.handle_aftertouch(pressure, channel)

    def _on_polytouch(self, note, pressure, channel):
        if self.frozen:
            return
        # Treat poly aftertouch like channel aftertouch for the note's zone
        lights, zone_idx = self.light_map.get_zone(note)
        if lights:
            sat = self.light_map.pressure_to_saturation(pressure)
            for lid in lights:
                state = self.light_map.light_state.get(lid)
                if state and state["active"]:
                    state["sat"] = sat

    def _on_pitchwheel(self, pitch, channel):
        if self.frozen:
            return
        self.light_map.handle_pitchwheel(pitch, channel)

    def _on_cc(self, control, value, channel):
        # CC74 = Y-axis tilt → effect intensity (future use)
        if control == 74:
            pass  # TODO: modulate effect intensity

    def _on_encoder(self, name, value):
        if name == "palette":
            palettes = ["rainbow", "warm", "cool", "neon", "monochrome"]
            idx = int(value / 127 * (len(palettes) - 1))
            self.light_map.set_palette(palettes[idx])
            print(f"[midi] Palette: {palettes[idx]}")

        elif name == "brightness":
            self.master_brightness = value / 127.0
            print(f"[midi] Master brightness: {self.master_brightness:.0%}")

        elif name == "smoothing":
            # Will be passed to audio capture if in hybrid mode
            pass

        elif name == "bpm":
            # Map 0-127 → 60-200 BPM
            self.bpm = int(60 + (value / 127) * 140)
            print(f"[midi] BPM: {self.bpm}")

    def _on_button(self, name, pressed):
        if not pressed:
            return  # Only act on press, not release

        if name == "blackout":
            self.light_map.all_off()
            self.active_effects.clear()
            self._strobe_active = False
            self._beat_pulse_active = False
            print("[midi] BLACKOUT")

        elif name == "strobe":
            self._strobe_active = not self._strobe_active
            if self._strobe_active:
                # Start strobe on all lights
                colors = self.light_map.get_colors_hsb()
                # Use current color of first active light, or white
                color = (0, 0, 254)
                for lid in self.light_ids:
                    h, s, b = colors[lid]
                    if b > 0:
                        color = (h, s, min(b, 254))
                        break
                now = time.perf_counter()
                self.active_effects.append(
                    StrobeEffect(self.light_ids, color, 12, now, 999999)
                )
                print("[midi] STROBE ON")
            else:
                self.active_effects = [
                    e for e in self.active_effects
                    if not isinstance(e, StrobeEffect)
                ]
                print("[midi] STROBE OFF")

        elif name == "beat_pulse":
            self._beat_pulse_active = not self._beat_pulse_active
            if self._beat_pulse_active:
                now = time.perf_counter()
                base_colors = self.light_map.get_colors_hsb()
                self.active_effects.append(
                    BeatPulseEffect(
                        self.light_ids, base_colors, 0.5,
                        self.bpm, self.first_beat, now, now + 999999
                    )
                )
                print("[midi] BEAT PULSE ON")
            else:
                self.active_effects = [
                    e for e in self.active_effects
                    if not isinstance(e, BeatPulseEffect)
                ]
                print("[midi] BEAT PULSE OFF")

        elif name == "freeze":
            self.frozen = not self.frozen
            print(f"[midi] FREEZE {'ON' if self.frozen else 'OFF'}")

        elif name == "rainbow":
            # Trigger a rainbow sweep: snap each light to a spaced hue
            hue_step = 65535 // max(len(self.light_ids), 1)
            for i, lid in enumerate(self.light_ids):
                state = self.light_map.light_state.get(lid)
                if state:
                    state["hue"] = (i * hue_step) % 65536
                    state["sat"] = 254
                    state["bri"] = 200
                    state["active"] = True
                    state["fade_start"] = None
            print("[midi] RAINBOW SWEEP")

    # ── Per-Frame Output ──

    def get_colors_rgb(self, fft_colors=None):
        """Get current light colors as RGB for streaming.

        Args:
            fft_colors: optional {light_id: (R,G,B)} from FFT mode.
                        Used in hybrid mode as fallback for inactive lights.

        Returns:
            {light_id: (R, G, B)} with 0-65535 values
        """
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
            # Also count lights with active effects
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

        # Live mode: MIDI only
        return midi_rgb

    @property
    def is_active(self):
        """True if any lights are being controlled by MIDI."""
        if self.mode == "off":
            return False
        active = self.light_map.get_active_lights()
        return len(active) > 0 or len(self.active_effects) > 0
