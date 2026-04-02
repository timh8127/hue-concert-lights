"""Song map loader — loads .songmap.yaml files and matches them to playing tracks."""

import os
import re
import yaml


SONGS_DIR = os.path.join(os.path.dirname(__file__), "songs")


def normalize_name(name):
    """Normalize a string for fuzzy matching: lowercase, strip feat/remix/parens."""
    name = name.lower().strip()
    # Remove feat., ft., featuring, etc.
    name = re.sub(r"\s*[\(\[](feat\.?|ft\.?|featuring)[^\)\]]*[\)\]]", "", name)
    # Remove (remix), (radio edit), etc.
    name = re.sub(r"\s*[\(\[](remix|radio edit|original mix|extended)[^\)\]]*[\)\]]", "", name)
    # Remove non-alphanumeric except spaces
    name = re.sub(r"[^a-z0-9 ]", "", name)
    # Collapse whitespace
    name = re.sub(r"\s+", " ", name).strip()
    return name


def match_score(query, candidate):
    """Simple word-overlap matching score (0.0 to 1.0)."""
    q_words = set(normalize_name(query).split())
    c_words = set(normalize_name(candidate).split())
    if not q_words or not c_words:
        return 0.0
    overlap = q_words & c_words
    return len(overlap) / max(len(q_words), len(c_words))


class SongMap:
    """A parsed song map with sections and events."""

    def __init__(self, data, filepath):
        self.filepath = filepath
        self.artist = data.get("artist", "")
        self.title = data.get("title", "")
        self.bpm = data.get("bpm")
        self.duration = data.get("duration")

        # Parse sections: list of {start, end, name, palette, smoothing, ...}
        self.sections = []
        for s in data.get("sections", []):
            section = {
                "start": _parse_time(s["start"]),
                "end": _parse_time(s["end"]),
                "name": s.get("name", ""),
                "palette": s.get("palette"),
                "smoothing": s.get("smoothing"),
                "min_brightness": s.get("min_brightness"),
                "max_brightness": s.get("max_brightness"),
                "band_weights": s.get("band_weights"),
            }
            self.sections.append(section)

        # Parse events: list of {time, type, params...}
        self.events = []
        for e in data.get("events", []):
            event = {
                "time": _parse_time(e["time"]),
                "type": e["type"],
                "duration": e.get("duration", 0.2),
                "lights": e.get("lights"),  # None = all lights
                "color": tuple(e["color"]) if "color" in e else None,
                "rate": e.get("rate"),  # for strobe
                "from_color": tuple(e["from_color"]) if "from_color" in e else None,
                "to_color": tuple(e["to_color"]) if "to_color" in e else None,
            }
            self.events.append(event)

        # Sort by time
        self.sections.sort(key=lambda s: s["start"])
        self.events.sort(key=lambda e: e["time"])

    def get_section(self, elapsed):
        """Return the active section at the given time, or None."""
        for s in self.sections:
            if s["start"] <= elapsed < s["end"]:
                return s
        return None

    def get_active_events(self, elapsed):
        """Return list of events that are active at the given time."""
        active = []
        for e in self.events:
            if e["time"] <= elapsed < e["time"] + e["duration"]:
                active.append(e)
        return active


def _parse_time(t):
    """Parse time value: number (seconds) or 'MM:SS' string."""
    if isinstance(t, (int, float)):
        return float(t)
    if isinstance(t, str) and ":" in t:
        parts = t.split(":")
        return float(parts[0]) * 60 + float(parts[1])
    return float(t)


class SongMapLibrary:
    """Manages a directory of songmap files and matches them to tracks."""

    def __init__(self, songs_dir=None):
        self.songs_dir = songs_dir or SONGS_DIR
        self._maps = {}  # key -> SongMap
        self._index = []  # [(artist, title, key)]
        self._load_all()

    def _load_all(self):
        if not os.path.isdir(self.songs_dir):
            os.makedirs(self.songs_dir, exist_ok=True)
            print(f"Created songs directory: {self.songs_dir}")
            return

        count = 0
        for fname in os.listdir(self.songs_dir):
            if not fname.endswith(".songmap.yaml"):
                continue
            path = os.path.join(self.songs_dir, fname)
            try:
                with open(path) as f:
                    data = yaml.safe_load(f)
                sm = SongMap(data, path)
                key = fname
                self._maps[key] = sm
                self._index.append((sm.artist, sm.title, key))
                count += 1
            except Exception as e:
                print(f"Warning: failed to load {fname}: {e}")

        print(f"Loaded {count} song map(s) from {self.songs_dir}")

    def find(self, artist, title):
        """Find the best matching songmap for artist+title. Returns SongMap or None."""
        if not self._index:
            return None

        best_score = 0
        best_key = None

        for map_artist, map_title, key in self._index:
            # Score both artist and title
            artist_score = match_score(artist, map_artist)
            title_score = match_score(title, map_title)
            # Title match is more important
            score = artist_score * 0.3 + title_score * 0.7

            if score > best_score:
                best_score = score
                best_key = key

        # Require at least 0.5 combined score
        if best_score >= 0.5 and best_key:
            sm = self._maps[best_key]
            print(f"Matched songmap: {sm.artist} - {sm.title} (score={best_score:.2f})")
            return sm

        return None

    def reload(self):
        """Reload all songmaps from disk."""
        self._maps.clear()
        self._index.clear()
        self._load_all()
