"""Choreography engine — applies songmap sections and events on top of FFT data."""


# Default RGB palettes (same as visualizer.py)
PALETTES = {
    "rainbow": {
        "bass":     (65535, 0, 0),
        "low_mid":  (65535, 40000, 0),
        "mid":      (0, 65535, 0),
        "high_mid": (0, 20000, 65535),
        "treble":   (40000, 0, 65535),
    },
    "warm": {
        "bass":     (65535, 0, 0),
        "low_mid":  (65535, 20000, 0),
        "mid":      (65535, 45000, 0),
        "high_mid": (65535, 55000, 10000),
        "treble":   (65535, 65535, 20000),
    },
    "cool": {
        "bass":     (0, 0, 65535),
        "low_mid":  (0, 30000, 65535),
        "mid":      (0, 65535, 65535),
        "high_mid": (0, 65535, 40000),
        "treble":   (30000, 65535, 65535),
    },
    "neon": {
        "bass":     (65535, 0, 40000),
        "low_mid":  (65535, 0, 0),
        "mid":      (65535, 65535, 0),
        "high_mid": (0, 65535, 0),
        "treble":   (0, 40000, 65535),
    },
}


class ChoreographyEngine:
    """Combines FFT band energies with songmap sections and events to produce light colors."""

    def __init__(self, song_map, mapping, default_palette="rainbow",
                 default_min_bri=0.08, default_max_bri=0.98):
        """
        Args:
            song_map: SongMap instance
            mapping: dict of {band_name: light_id (int)}
            default_palette: fallback palette name
            default_min_bri: 0.0-1.0 range
            default_max_bri: 0.0-1.0 range
        """
        self.song_map = song_map
        self.mapping = mapping  # {band: light_id}
        self.default_palette_name = default_palette
        self.default_palette = PALETTES.get(default_palette, PALETTES["rainbow"])
        self.default_min_bri = default_min_bri
        self.default_max_bri = default_max_bri

        # Reverse mapping: light_id -> band
        self.light_to_band = {lid: band for band, lid in mapping.items()}
        self.all_light_ids = list(mapping.values())

    def get_colors(self, elapsed, energies):
        """Compute light colors for the current timestamp.

        Args:
            elapsed: playback position in seconds
            energies: dict of {band_name: energy (0.0-1.0)}

        Returns:
            dict of {light_id: (R, G, B)} where R/G/B are 0-65535
        """
        # Get active section settings
        section = self.song_map.get_section(elapsed)
        palette = self._get_palette(section)
        min_bri = self.default_min_bri
        max_bri = self.default_max_bri
        band_weights = None

        if section:
            if section.get("min_brightness") is not None:
                min_bri = section["min_brightness"] / 254.0
            if section.get("max_brightness") is not None:
                max_bri = section["max_brightness"] / 254.0
            band_weights = section.get("band_weights")

        # Compute FFT-driven base colors
        light_colors = {}
        for band, light_id in self.mapping.items():
            energy = energies.get(band, 0.0)

            # Apply band weight if specified
            if band_weights and band in band_weights:
                energy = min(1.0, energy * band_weights[band])

            base_r, base_g, base_b = palette.get(band, (65535, 65535, 65535))
            brightness = min_bri + energy * (max_bri - min_bri)

            light_colors[light_id] = (
                min(65535, int(base_r * brightness)),
                min(65535, int(base_g * brightness)),
                min(65535, int(base_b * brightness)),
            )

        # Apply active events on top
        active_events = self.song_map.get_active_events(elapsed)
        for event in active_events:
            self._apply_event(event, elapsed, light_colors)

        return light_colors

    def _get_palette(self, section):
        """Get the palette for the current section."""
        if section and section.get("palette"):
            return PALETTES.get(section["palette"], self.default_palette)
        return self.default_palette

    def _apply_event(self, event, elapsed, light_colors):
        """Apply an event to the light_colors dict, modifying in place."""
        etype = event["type"]
        target_lights = event.get("lights") or self.all_light_ids
        # Convert string IDs to int if needed
        target_lights = [int(lid) for lid in target_lights]

        t = elapsed - event["time"]  # time since event start
        dur = event["duration"]
        progress = min(1.0, t / dur) if dur > 0 else 1.0

        if etype == "flash":
            color = event.get("color", (65535, 65535, 65535))
            # Flash: full color then fade out
            intensity = 1.0 - progress
            for lid in target_lights:
                if lid in light_colors:
                    light_colors[lid] = (
                        int(color[0] * intensity),
                        int(color[1] * intensity),
                        int(color[2] * intensity),
                    )

        elif etype == "blackout":
            for lid in target_lights:
                light_colors[lid] = (0, 0, 0)

        elif etype == "strobe":
            rate = event.get("rate", 10)  # flashes per second
            color = event.get("color", (65535, 65535, 65535))
            # Toggle on/off based on rate
            on = int(t * rate * 2) % 2 == 0
            if on:
                for lid in target_lights:
                    light_colors[lid] = color
            else:
                for lid in target_lights:
                    light_colors[lid] = (0, 0, 0)

        elif etype == "fade":
            from_color = event.get("from_color", (0, 0, 0))
            to_color = event.get("to_color", (65535, 65535, 65535))
            # Linear interpolation
            r = int(from_color[0] + (to_color[0] - from_color[0]) * progress)
            g = int(from_color[1] + (to_color[1] - from_color[1]) * progress)
            b = int(from_color[2] + (to_color[2] - from_color[2]) * progress)
            for lid in target_lights:
                light_colors[lid] = (r, g, b)

        elif etype == "set":
            color = event.get("color", (65535, 65535, 65535))
            for lid in target_lights:
                light_colors[lid] = color

        elif etype == "pulse":
            color = event.get("color", (65535, 65535, 65535))
            # Sine pulse: ramp up then down
            import math
            intensity = math.sin(progress * math.pi)
            for lid in target_lights:
                light_colors[lid] = (
                    int(color[0] * intensity),
                    int(color[1] * intensity),
                    int(color[2] * intensity),
                )
