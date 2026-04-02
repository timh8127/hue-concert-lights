"""Show file loader — loads .show.yaml files and matches them to playing tracks."""

import os
import yaml
from song_map import normalize_name, match_score


SHOWS_DIR = os.path.join(os.path.dirname(__file__), "shows")


def _parse_time(t):
    """Parse time: number (seconds) or 'MM:SS' string."""
    if isinstance(t, (int, float)):
        return float(t)
    if isinstance(t, str) and ":" in t:
        parts = t.split(":")
        return float(parts[0]) * 60 + float(parts[1])
    return float(t)


def _resolve_preset(value, presets):
    """Resolve a color value: if string, look up preset; if list, return as tuple."""
    if isinstance(value, str):
        if value not in presets:
            raise ValueError(f"Unknown preset: '{value}'")
        return presets[value]
    return tuple(value)


def resolve_cues(cues, presets, light_ids):
    """Resolve all preset references and 'all:' shorthands in cue list.

    Returns cues with 'colors' as {int_light_id: (H, S, B)} dicts.
    """
    resolved = []
    for cue in cues:
        c = dict(cue)  # shallow copy
        c["time"] = _parse_time(c["time"])

        # Resolve 'colors' field (per-light or 'all:' shorthand)
        if "colors" in c:
            raw = c["colors"]
            colors = {}

            # Expand 'all:' to all lights
            if "all" in raw:
                hsb = _resolve_preset(raw["all"], presets)
                for lid in light_ids:
                    colors[lid] = hsb

            # Per-light overrides (can override 'all')
            for key, val in raw.items():
                if key == "all":
                    continue
                colors[int(key)] = _resolve_preset(val, presets)

            c["colors"] = colors

        # Resolve 'all:' top-level shorthand (snap/set with 'all' key)
        elif "all" in c:
            hsb = _resolve_preset(c["all"], presets)
            c["colors"] = {lid: hsb for lid in light_ids}

        # Resolve 'preset' reference
        elif "preset" in c:
            preset_val = presets.get(c["preset"])
            if preset_val is None:
                raise ValueError(f"Unknown preset: '{c['preset']}'")

            if isinstance(preset_val, dict):
                # Spatial preset: {light_id_str: [H,S,B], ...} or {"all": ...}
                colors = {}
                if "all" in preset_val:
                    hsb = tuple(preset_val["all"])
                    for lid in light_ids:
                        colors[lid] = hsb
                for key, val in preset_val.items():
                    if key == "all":
                        continue
                    colors[int(key)] = tuple(val)
                c["colors"] = colors
            else:
                # Simple preset: [H, S, B] tuple for all lights
                hsb = tuple(preset_val)
                c["colors"] = {lid: hsb for lid in light_ids}

        # Resolve single 'color' field (for effects targeting specific lights)
        if "color" in c and isinstance(c["color"], str):
            c["color"] = _resolve_preset(c["color"], presets)
        elif "color" in c and isinstance(c["color"], list):
            c["color"] = tuple(c["color"])

        # Resolve 'lights' field
        if "lights" in c:
            if c["lights"] == "all":
                c["lights"] = list(light_ids)
            else:
                c["lights"] = [int(lid) for lid in c["lights"]]

        # Parse sub-timestamps
        if "until" in c:
            c["until"] = _parse_time(c["until"])
        if "transition" in c:
            c["transition_s"] = c["transition"] / 1000.0  # ms → seconds

        resolved.append(c)

    resolved.sort(key=lambda c: c["time"])
    return resolved


class ShowData:
    """Parsed show file."""

    def __init__(self, data, filepath):
        self.filepath = filepath
        song = data.get("song", data)  # support both top-level and nested 'song:' key
        self.artist = song.get("artist", "")
        self.title = song.get("title", "")
        self.bpm = song.get("bpm")
        self.first_beat = song.get("first_beat", 0.0)
        self.duration = song.get("duration")

        # Parse presets
        self.presets = {}
        for name, val in data.get("presets", {}).items():
            if isinstance(val, dict):
                self.presets[name] = val  # spatial preset, resolve later
            else:
                self.presets[name] = tuple(val)

        # Store raw cues (resolved later by ShowEngine with light IDs)
        self.raw_cues = data.get("cues", [])


class ShowLibrary:
    """Manages a directory of .show.yaml files and matches them to tracks."""

    def __init__(self, shows_dir=None):
        self.shows_dir = shows_dir or SHOWS_DIR
        self._shows = {}
        self._index = []
        self._load_all()

    def _load_all(self):
        if not os.path.isdir(self.shows_dir):
            os.makedirs(self.shows_dir, exist_ok=True)
            return

        count = 0
        for fname in os.listdir(self.shows_dir):
            if not fname.endswith(".show.yaml"):
                continue
            path = os.path.join(self.shows_dir, fname)
            try:
                with open(path) as f:
                    data = yaml.safe_load(f)
                sd = ShowData(data, path)
                self._shows[fname] = sd
                self._index.append((sd.artist, sd.title, fname))
                count += 1
            except Exception as e:
                print(f"Warning: failed to load show {fname}: {e}")

        if count:
            print(f"Loaded {count} show(s) from {self.shows_dir}")

    def find(self, artist, title):
        """Find best matching show for artist+title. Returns ShowData or None."""
        if not self._index:
            return None

        best_score = 0
        best_key = None

        for show_artist, show_title, key in self._index:
            artist_score = match_score(artist, show_artist)
            title_score = match_score(title, show_title)
            score = artist_score * 0.3 + title_score * 0.7

            if score > best_score:
                best_score = score
                best_key = key

        if best_score >= 0.5 and best_key:
            sd = self._shows[best_key]
            print(f"Matched show: {sd.artist} - {sd.title} (score={best_score:.2f})")
            return sd

        return None
