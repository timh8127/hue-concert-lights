"""Effect classes and HSB→RGB conversion for the show engine."""

import math


def hsb_to_rgb(h, s, b):
    """Convert Hue HSB to streaming RGB.

    Input:  h=0-65535, s=0-254, b=0-254
    Output: (R, G, B) each 0-65535
    """
    hue = (h % 65536) / 65535.0
    sat = min(s, 254) / 254.0
    bri = min(b, 254) / 254.0

    if sat == 0.0:
        v = int(bri * 65535)
        return (v, v, v)

    hue6 = hue * 6.0
    sector = int(hue6) % 6
    f = hue6 - int(hue6)

    p = bri * (1.0 - sat)
    q = bri * (1.0 - sat * f)
    t = bri * (1.0 - sat * (1.0 - f))

    if sector == 0:
        r, g, bl = bri, t, p
    elif sector == 1:
        r, g, bl = q, bri, p
    elif sector == 2:
        r, g, bl = p, bri, t
    elif sector == 3:
        r, g, bl = p, q, bri
    elif sector == 4:
        r, g, bl = t, p, bri
    else:
        r, g, bl = bri, p, q

    return (int(r * 65535), int(g * 65535), int(bl * 65535))


class FadeEffect:
    """Smooth transition between two color states over a duration."""

    def __init__(self, from_colors, to_colors, start_time, duration_s):
        """
        Args:
            from_colors: {light_id: (H, S, B)}
            to_colors: {light_id: (H, S, B)}
            start_time: seconds
            duration_s: seconds
        """
        self.from_colors = from_colors
        self.to_colors = to_colors
        self.start_time = start_time
        self.duration = duration_s
        self.end_time = start_time + duration_s

    def is_expired(self, elapsed):
        return elapsed >= self.end_time

    def get_colors(self, elapsed):
        """Returns {light_id: (H, S, B)} interpolated."""
        if self.duration <= 0:
            return dict(self.to_colors)

        progress = (elapsed - self.start_time) / self.duration
        progress = max(0.0, min(1.0, progress))

        result = {}
        for lid in self.to_colors:
            fh, fs, fb = self.from_colors.get(lid, (0, 0, 0))
            th, ts, tb = self.to_colors[lid]
            result[lid] = (
                int(fh + (th - fh) * progress),
                int(fs + (ts - fs) * progress),
                int(fb + (tb - fb) * progress),
            )
        return result


class StrobeEffect:
    """Rapid on/off flashing at specified rate."""

    def __init__(self, light_ids, color, rate_hz, start_time, duration):
        """
        Args:
            light_ids: list of int
            color: (H, S, B) tuple
            rate_hz: flashes per second
            start_time: seconds
            duration: seconds
        """
        self.light_ids = light_ids
        self.color = color
        self.rate = rate_hz
        self.start_time = start_time
        self.end_time = start_time + duration

    def is_expired(self, elapsed):
        return elapsed >= self.end_time

    def get_colors(self, elapsed):
        t = elapsed - self.start_time
        # Quantize to ~15fps max effective rate to avoid overwhelming Zigbee
        MAX_TOGGLE_HZ = 15
        t_quantized = int(t * MAX_TOGGLE_HZ) / MAX_TOGGLE_HZ
        on = int(t_quantized * self.rate * 2) % 2 == 0
        c = self.color if on else (0, 0, 0)
        return {lid: c for lid in self.light_ids}


class PulseEffect:
    """Single sine-wave brightness spike."""

    def __init__(self, light_ids, color, start_time, duration=0.3):
        self.light_ids = light_ids
        self.color = color
        self.start_time = start_time
        self.duration = duration
        self.end_time = start_time + duration

    def is_expired(self, elapsed):
        return elapsed >= self.end_time

    def get_colors(self, elapsed):
        progress = (elapsed - self.start_time) / self.duration
        progress = max(0.0, min(1.0, progress))
        intensity = math.sin(progress * math.pi)

        h, s, b = self.color
        boosted_b = int(b * intensity)
        return {lid: (h, s, boosted_b) for lid in self.light_ids}


class BeatPulseEffect:
    """Repeating brightness pulse synced to BPM grid."""

    def __init__(self, light_ids, base_colors, intensity, bpm, first_beat,
                 start_time, until):
        """
        Args:
            light_ids: list of int
            base_colors: {light_id: (H, S, B)} — base state to pulse from
            intensity: 0.0-1.0 — how much to boost brightness on beat
            bpm: beats per minute
            first_beat: time of first downbeat (seconds)
            start_time: when this effect starts
            until: when this effect expires (seconds)
        """
        self.light_ids = light_ids
        self.base_colors = base_colors
        self.intensity = intensity
        self.beat_interval = 60.0 / bpm
        self.first_beat = first_beat
        self.start_time = start_time
        self.until = until

    def is_expired(self, elapsed):
        return elapsed >= self.until

    def get_colors(self, elapsed):
        # Position within current beat (0.0 = on beat, 1.0 = next beat)
        beat_phase = ((elapsed - self.first_beat) % self.beat_interval) / self.beat_interval

        # Sharp attack, fast decay over 30% of beat
        if beat_phase < 0.3:
            pulse = 1.0 - (beat_phase / 0.3)
        else:
            pulse = 0.0

        boost = pulse * self.intensity

        colors = {}
        for lid in self.light_ids:
            h, s, b = self.base_colors.get(lid, (0, 0, 128))
            boosted_b = min(254, int(b + (254 - b) * boost))
            colors[lid] = (h, s, boosted_b)
        return colors
