"""Show engine — plays back timecoded .show.yaml cue lists synced to YTMD."""

from effects import hsb_to_rgb, FadeEffect, StrobeEffect, PulseEffect, BeatPulseEffect
from show_loader import resolve_cues


class ShowEngine:
    """Plays a timecoded show file. Full light ownership — no FFT mixing."""

    def __init__(self, show_data, light_ids, latency_offset=-0.080):
        """
        Args:
            show_data: ShowData instance
            light_ids: list of int light IDs [23, 21, 26, 22, 25]
            latency_offset: seconds to shift cue timing (negative = fire early)
        """
        self.show = show_data
        self.light_ids = light_ids
        self.latency_offset = latency_offset
        self.bpm = show_data.bpm or 120
        self.first_beat = show_data.first_beat or 0.0

        # Resolve all cues (expand presets + "all:" shorthands)
        self.cues = resolve_cues(show_data.raw_cues, show_data.presets, light_ids)

        # State
        self.cue_index = 0
        self.current_colors = {lid: (0, 0, 0) for lid in light_ids}  # HSB
        self.active_effects = []
        self._fade = None  # only one fade at a time
        self.last_cue_desc = ""  # human-readable description of last fired cue
        self.last_cue_time = 0.0

    def update(self, elapsed):
        """Advance the show to the given timestamp.

        Args:
            elapsed: playback position in seconds (from YTMD)

        Returns:
            {light_id: (R, G, B)} with 0-65535 RGB values
        """
        adjusted = elapsed + self.latency_offset

        # 1. Fire pending cues
        while (self.cue_index < len(self.cues) and
               self.cues[self.cue_index]["time"] <= adjusted):
            self._fire_cue(self.cues[self.cue_index], adjusted)
            self.cue_index += 1

        # 2. Update active fade
        if self._fade:
            if self._fade.is_expired(adjusted):
                # Fade finished — lock in final colors
                for lid, hsb in self._fade.to_colors.items():
                    self.current_colors[lid] = hsb
                self._fade = None
            else:
                fade_colors = self._fade.get_colors(adjusted)
                for lid, hsb in fade_colors.items():
                    self.current_colors[lid] = hsb

        # 3. Start from base colors
        output_hsb = dict(self.current_colors)

        # 4. Apply active effects on top
        expired = []
        for effect in self.active_effects:
            if effect.is_expired(adjusted):
                expired.append(effect)
                continue
            effect_colors = effect.get_colors(adjusted)
            for lid, hsb in effect_colors.items():
                output_hsb[lid] = hsb

        # 5. Remove expired effects
        for e in expired:
            self.active_effects.remove(e)

        # 6. Convert HSB → RGB
        output_rgb = {}
        for lid, (h, s, b) in output_hsb.items():
            output_rgb[lid] = hsb_to_rgb(h, s, b)

        return output_rgb

    def seek_to(self, elapsed):
        """Rebuild state from scratch up to the given timestamp."""
        self.cue_index = 0
        self.current_colors = {lid: (0, 0, 0) for lid in self.light_ids}
        self.active_effects.clear()
        self._fade = None

        adjusted = elapsed + self.latency_offset

        for i, cue in enumerate(self.cues):
            if cue["time"] > adjusted:
                self.cue_index = i
                break
            self._fire_cue_for_seek(cue, adjusted)
        else:
            self.cue_index = len(self.cues)

        # Finalize any active fade to current position
        if self._fade:
            if self._fade.is_expired(adjusted):
                for lid, hsb in self._fade.to_colors.items():
                    self.current_colors[lid] = hsb
                self._fade = None
            else:
                fade_colors = self._fade.get_colors(adjusted)
                for lid, hsb in fade_colors.items():
                    self.current_colors[lid] = hsb

    def _format_cue_desc(self, cue):
        """Build a short human-readable label for a cue."""
        ctype = cue["type"].upper()
        t = cue["time"]
        ts = f"{int(t)//60}:{int(t)%60:02d}.{int(t*10)%10}"
        if ctype == "FADE":
            dur = cue.get("transition_s", cue.get("transition", 0) / 1000 if "transition" in cue else 1.0)
            return f"{ts} FADE {dur:.1f}s"
        if ctype == "STROBE":
            return f"{ts} STROBE {cue.get('rate',10)}Hz {cue.get('duration',1.0):.1f}s"
        if ctype == "BEAT_PULSE":
            return f"{ts} BEAT_PULSE"
        if ctype == "PULSE":
            return f"{ts} PULSE"
        return f"{ts} {ctype}"

    def _fire_cue(self, cue, elapsed):
        """Dispatch a cue by type."""
        ctype = cue["type"]
        self.last_cue_desc = self._format_cue_desc(cue)
        self.last_cue_time = elapsed

        if ctype == "snap":
            self._fade = None  # kill any active fade
            for lid, hsb in cue.get("colors", {}).items():
                self.current_colors[lid] = hsb

        elif ctype == "fade":
            duration_s = cue.get("transition_s", 1.0)
            to_colors = cue.get("colors", {})
            from_colors = {lid: self.current_colors.get(lid, (0, 0, 0))
                           for lid in to_colors}
            self._fade = FadeEffect(from_colors, to_colors, elapsed, duration_s)

        elif ctype == "blackout":
            self._fade = None
            self.active_effects.clear()
            for lid in self.light_ids:
                self.current_colors[lid] = (0, 0, 0)

        elif ctype == "strobe":
            lights = cue.get("lights", self.light_ids)
            # Color can come from 'color' field or first value in 'colors' dict
            color = cue.get("color")
            if color is None and "colors" in cue:
                color = next(iter(cue["colors"].values()), (0, 0, 254))
            elif color is None:
                color = (0, 0, 254)
            rate = cue.get("rate", 10)
            duration = cue.get("duration", 1.0)
            self.active_effects.append(
                StrobeEffect(lights, color, rate, elapsed, duration)
            )

        elif ctype == "pulse":
            lights = cue.get("lights", self.light_ids)
            color = cue.get("color", (0, 0, 254))
            duration = cue.get("duration", 0.3)
            self.active_effects.append(
                PulseEffect(lights, color, elapsed, duration)
            )

        elif ctype == "beat_pulse":
            lights = cue.get("lights", self.light_ids)
            intensity = cue.get("intensity", 0.5)
            until = cue.get("until", elapsed + 30.0)
            # Use base colors for the targeted lights
            base_colors = {lid: self.current_colors.get(lid, (0, 0, 128))
                           for lid in lights}
            self.active_effects.append(
                BeatPulseEffect(lights, base_colors, intensity,
                                self.bpm, self.first_beat, elapsed, until)
            )

    def _fire_cue_for_seek(self, cue, current_elapsed):
        """Fire a cue during seek — skip effects that would already be expired."""
        ctype = cue["type"]
        cue_time = cue["time"]

        if ctype in ("snap", "blackout"):
            self._fire_cue(cue, cue_time)

        elif ctype == "fade":
            duration_s = cue.get("transition_s", 1.0)
            end_time = cue_time + duration_s
            if current_elapsed >= end_time:
                # Fade already complete — just set final colors
                for lid, hsb in cue.get("colors", {}).items():
                    self.current_colors[lid] = hsb
                self._fade = None
            else:
                # Fade still in progress
                self._fire_cue(cue, cue_time)

        elif ctype == "strobe":
            duration = cue.get("duration", 1.0)
            if current_elapsed < cue_time + duration:
                self._fire_cue(cue, cue_time)

        elif ctype == "pulse":
            duration = cue.get("duration", 0.3)
            if current_elapsed < cue_time + duration:
                self._fire_cue(cue, cue_time)

        elif ctype == "beat_pulse":
            until = cue.get("until", cue_time + 30.0)
            if current_elapsed < until:
                self._fire_cue(cue, cue_time)
