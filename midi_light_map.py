"""MIDI-to-light mapping — converts Exquis key zones and expression to HSB colors.

Maps the 61-key Exquis layout into 5 spatial zones (one per light), plus an
"all lights" zone. Converts velocity, pressure, pitch bend, and CC74 into
HSB color parameters for the Hue lights.
"""


def map_range(value, in_min, in_max, out_min, out_max):
    """Linear interpolation from one range to another."""
    t = (value - in_min) / max(in_max - in_min, 1)
    t = max(0.0, min(1.0, t))
    return out_min + t * (out_max - out_min)


# Palette hue ranges — each maps note position within a zone to a hue range
PALETTE_HUE_RANGES = {
    "rainbow":    (0, 65535),
    "warm":       (0, 10000),       # red → amber
    "cool":       (32768, 54613),   # cyan → blue-violet
    "neon":       (43691, 65535),    # blue → magenta → red
    "monochrome": (0, 0),           # all same hue, varies by brightness only
}


# Default zone boundaries (MIDI note numbers)
# Exquis default: C2 (36) to C7 (96) = 61 keys
# Zone 0 (all lights): C1-B1 (24-35)
DEFAULT_ZONES = [
    {"note_range": [36, 47], "light": None},   # Zone 1: far left
    {"note_range": [48, 59], "light": None},   # Zone 2: left
    {"note_range": [60, 71], "light": None},   # Zone 3: center
    {"note_range": [72, 83], "light": None},   # Zone 4: right
    {"note_range": [84, 96], "light": None},   # Zone 5: far right
]

DEFAULT_ALL_LIGHTS_RANGE = [24, 35]  # C1-B1


class MidiLightMap:
    """Maps MIDI note zones to lights and expression data to HSB colors.

    The Exquis keyboard is split into 5 zones matching the spatial layout
    of the room's lights (far-left to far-right). An additional low-octave
    zone triggers all lights simultaneously.
    """

    def __init__(self, light_ids, zones=None, all_lights_range=None,
                 palette="rainbow", expression_config=None):
        """
        Args:
            light_ids: list of 5 int light IDs [far-left, left, center, right, far-right]
            zones: list of 5 dicts with "note_range" and optional "light" override
            all_lights_range: [low_note, high_note] for all-lights zone
            palette: palette name for hue mapping
            expression_config: dict of expression sensitivity settings
        """
        self.light_ids = list(light_ids)

        # Build zone list with light IDs assigned
        self.zones = []
        src_zones = zones or DEFAULT_ZONES
        for i, z in enumerate(src_zones):
            lo, hi = z["note_range"]
            lid = z.get("light")
            if lid is None and i < len(light_ids):
                lid = light_ids[i]
            elif lid is not None:
                lid = int(lid)
            self.zones.append({"lo": lo, "hi": hi, "light": lid})

        # All-lights zone
        all_range = all_lights_range or DEFAULT_ALL_LIGHTS_RANGE
        self.all_lo = all_range[0]
        self.all_hi = all_range[1]

        # Palette
        self.palette = palette
        self.hue_range = PALETTE_HUE_RANGES.get(palette, (0, 65535))

        # Expression config
        expr = expression_config or {}
        self.velocity_curve = expr.get("velocity_curve", "linear")
        self.pressure_response = expr.get("pressure_response", 0.8)
        self.pitch_bend_range = expr.get("pitch_bend_range", 5000)
        self.release_fade_max = expr.get("release_fade_max", 2.0)

        # Per-light live state: {light_id: {"hue": h, "sat": s, "bri": b,
        #                                    "hue_offset": 0, "active": False}}
        self.light_state = {}
        for lid in light_ids:
            self.light_state[lid] = {
                "hue": 0, "sat": 254, "bri": 0,
                "hue_offset": 0, "active": False,
                "fade_start": None, "fade_duration": 0,
                "fade_from_bri": 0,
            }

    def set_palette(self, palette_name):
        """Change the active palette."""
        self.palette = palette_name
        self.hue_range = PALETTE_HUE_RANGES.get(palette_name, (0, 65535))

    def get_zone(self, note):
        """Get the zone index and light ID for a MIDI note.

        Returns:
            (light_ids, zone_index) where light_ids is a list (single or all)
            Returns (None, None) if note is outside all zones.
        """
        # Check all-lights zone first
        if self.all_lo <= note <= self.all_hi:
            return (list(self.light_ids), -1)

        for i, z in enumerate(self.zones):
            if z["lo"] <= note <= z["hi"]:
                return ([z["light"]], i)

        return (None, None)

    def note_to_hue(self, note, zone_idx):
        """Map a note within its zone to a hue value.

        Lower notes in the zone → lower end of palette hue range.
        Higher notes → higher end.
        """
        if zone_idx < 0:
            # All-lights zone: use note position within that range
            lo, hi = self.all_lo, self.all_hi
        else:
            z = self.zones[zone_idx]
            lo, hi = z["lo"], z["hi"]

        position = (note - lo) / max(hi - lo, 1)
        hue_lo, hue_hi = self.hue_range
        return int(hue_lo + position * (hue_hi - hue_lo)) % 65536

    def velocity_to_brightness(self, velocity):
        """Map velocity (0-127) to brightness (min_bri..254).

        Supports linear, logarithmic, and exponential curves.
        """
        t = velocity / 127.0
        if self.velocity_curve == "logarithmic":
            import math
            t = math.log1p(t * 9) / math.log1p(9)  # log curve 0..1
        elif self.velocity_curve == "exponential":
            t = t * t  # quadratic
        # linear: t stays as-is

        return int(20 + t * (254 - 20))

    def pressure_to_saturation(self, pressure):
        """Map pressure/aftertouch (0-127) to saturation.

        Light press = desaturated (white), deep press = fully saturated.
        """
        min_sat = int(254 * (1.0 - self.pressure_response))
        return int(map_range(pressure, 0, 127, min_sat, 254))

    def pitch_to_hue_offset(self, pitch_bend):
        """Map pitch bend (-8192..+8191) to hue offset."""
        return int(map_range(pitch_bend, -8192, 8191,
                             -self.pitch_bend_range, self.pitch_bend_range))

    def release_velocity_to_fade(self, velocity):
        """Map note-off velocity to fade duration.

        Soft release (low vel) = slow fade, hard release (high vel) = instant.
        """
        return map_range(velocity, 0, 127, self.release_fade_max, 0.0)

    def handle_note_on(self, note, velocity, channel):
        """Process a note-on event. Updates light state.

        Returns:
            list of (light_id, hue, sat, bri) tuples, or empty list
        """
        lights, zone_idx = self.get_zone(note)
        if lights is None:
            return []

        hue = self.note_to_hue(note, zone_idx)
        bri = self.velocity_to_brightness(velocity)
        sat = 254  # full saturation on initial press

        results = []
        for lid in lights:
            state = self.light_state.get(lid)
            if state:
                state["hue"] = hue
                state["sat"] = sat
                state["bri"] = bri
                state["hue_offset"] = 0
                state["active"] = True
                state["fade_start"] = None
            results.append((lid, hue, sat, bri))

        return results

    def handle_note_off(self, note, velocity, channel):
        """Process a note-off event. Starts fade-out.

        Returns:
            list of (light_id, fade_duration) tuples, or empty list
        """
        lights, zone_idx = self.get_zone(note)
        if lights is None:
            return []

        fade_time = self.release_velocity_to_fade(velocity)
        import time
        now = time.perf_counter()

        results = []
        for lid in lights:
            state = self.light_state.get(lid)
            if state and state["active"]:
                if fade_time < 0.02:
                    # Instant off
                    state["bri"] = 0
                    state["active"] = False
                    state["fade_start"] = None
                else:
                    state["fade_start"] = now
                    state["fade_duration"] = fade_time
                    state["fade_from_bri"] = state["bri"]
                results.append((lid, fade_time))

        return results

    def handle_aftertouch(self, pressure, channel):
        """Process channel aftertouch. Modulates saturation on active lights.

        Returns:
            list of (light_id, new_saturation) tuples
        """
        sat = self.pressure_to_saturation(pressure)
        results = []

        # In MPE mode, channel maps to a specific zone (ch 2-6 → zones 0-4)
        # Channel 1 (0) = all lights
        if channel == 0:
            target_lights = self.light_ids
        elif 1 <= channel <= len(self.zones):
            zone = self.zones[channel - 1]
            target_lights = [zone["light"]]
        else:
            target_lights = self.light_ids

        for lid in target_lights:
            state = self.light_state.get(lid)
            if state and state["active"]:
                state["sat"] = sat
                results.append((lid, sat))

        return results

    def handle_pitchwheel(self, pitch, channel):
        """Process pitch bend. Shifts hue on active lights.

        Returns:
            list of (light_id, hue_offset) tuples
        """
        offset = self.pitch_to_hue_offset(pitch)
        results = []

        if channel == 0:
            target_lights = self.light_ids
        elif 1 <= channel <= len(self.zones):
            zone = self.zones[channel - 1]
            target_lights = [zone["light"]]
        else:
            target_lights = self.light_ids

        for lid in target_lights:
            state = self.light_state.get(lid)
            if state and state["active"]:
                state["hue_offset"] = offset
                results.append((lid, offset))

        return results

    def update_fades(self):
        """Advance fade-outs for all lights. Call once per frame.

        Returns:
            dict of {light_id: (hue, sat, bri)} for all lights
        """
        import time
        now = time.perf_counter()

        for lid, state in self.light_state.items():
            if state["fade_start"] is not None:
                elapsed = now - state["fade_start"]
                if elapsed >= state["fade_duration"]:
                    state["bri"] = 0
                    state["active"] = False
                    state["fade_start"] = None
                else:
                    progress = elapsed / state["fade_duration"]
                    state["bri"] = int(
                        state["fade_from_bri"] * (1.0 - progress)
                    )

    def get_colors_hsb(self):
        """Get current HSB state for all lights.

        Returns:
            {light_id: (hue, sat, bri)} — HSB format matching effects.py
        """
        self.update_fades()
        colors = {}
        for lid, state in self.light_state.items():
            hue = (state["hue"] + state["hue_offset"]) % 65536
            colors[lid] = (hue, state["sat"], state["bri"])
        return colors

    def get_active_lights(self):
        """Return set of light IDs currently being played (non-zero brightness)."""
        return {lid for lid, state in self.light_state.items()
                if state["active"] or state["bri"] > 0}

    def all_off(self):
        """Blackout — set all lights to zero."""
        for state in self.light_state.values():
            state["bri"] = 0
            state["active"] = False
            state["fade_start"] = None
            state["hue_offset"] = 0
