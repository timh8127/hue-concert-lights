"""Tap-to-cue tool — place cues by ear while listening via YTMD.

Usage:
    python create_show.py tap "Artist" "Title" [--bpm 128] [--output file.show.yaml]
    python create_show.py overdub existing.show.yaml

Key mapping (press while music plays):
    SPACE   = snap (flash all lights to current preset color)
    B       = blackout
    D       = drop combo (blackout → white snap → strobe)
    S       = strobe (2s, rate 12)
    F       = fade to next preset color (1.5s transition)
    P       = pulse (center light)
    T       = beat_pulse (all lights, until next cue or +30s)
    1-5     = snap single light (1=far-left … 5=far-right)
    DELETE  = undo last cue
    Q       = quit and save
"""

import sys
import os
import time
import threading
import argparse
import yaml

# Windows keyboard input
if sys.platform == "win32":
    import msvcrt


def _get_key_win():
    """Non-blocking key read on Windows. Returns key char or None."""
    if msvcrt.kbhit():
        ch = msvcrt.getch()
        # Handle special keys (arrows etc) — skip the second byte
        if ch in (b'\x00', b'\xe0'):
            msvcrt.getch()
            return None
        return ch.decode('utf-8', errors='ignore').lower()
    return None


def _get_key_unix():
    """Non-blocking key read on Unix. Returns key char or None."""
    import select
    import tty
    import termios
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        if select.select([sys.stdin], [], [], 0)[0]:
            ch = sys.stdin.read(1)
            return ch.lower()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
    return None


get_key = _get_key_win if sys.platform == "win32" else _get_key_unix


# Default preset color cycle for snaps/fades
DEFAULT_COLORS = [
    ("full_white", [0, 0, 254]),
    ("deep_blue", [43691, 254, 200]),
    ("warm_amber", [5000, 254, 220]),
    ("hot_pink", [56000, 254, 240]),
    ("purple_haze", [50000, 200, 180]),
    ("red_hot", [0, 254, 254]),
    ("green_glow", [21845, 254, 200]),
    ("cyan_wash", [32768, 254, 220]),
]


def format_time(seconds):
    """Format seconds as M:SS.mmm for display and MM:SS for YAML."""
    m = int(seconds) // 60
    s = seconds - m * 60
    return f"{m}:{s:06.3f}"


def format_time_yaml(seconds):
    """Format seconds for YAML cue time field."""
    m = int(seconds) // 60
    s = seconds - m * 60
    # Use raw seconds for sub-minute, MM:SS.x for longer
    if m == 0:
        return round(seconds, 3)
    return f"{m}:{s:06.3f}"


class TapSession:
    """Interactive tap-to-cue recording session."""

    def __init__(self, artist, title, duration=None, bpm=None, first_beat=0.0,
                 light_ids=None, existing_cues=None):
        self.artist = artist
        self.title = title
        self.duration = duration
        self.bpm = bpm
        self.first_beat = first_beat
        self.light_ids = light_ids or [23, 21, 26, 22, 25]
        self.cues = list(existing_cues) if existing_cues else []
        self.color_index = 0
        self._last_beat_pulse_idx = None

    def current_color_name(self):
        return DEFAULT_COLORS[self.color_index % len(DEFAULT_COLORS)][0]

    def current_color(self):
        return DEFAULT_COLORS[self.color_index % len(DEFAULT_COLORS)][1]

    def next_color(self):
        self.color_index = (self.color_index + 1) % len(DEFAULT_COLORS)
        return self.current_color()

    def add_cue(self, t, cue_dict):
        """Add a cue at timestamp t."""
        cue_dict["time"] = round(t, 3)
        self.cues.append(cue_dict)
        return cue_dict

    def undo(self):
        """Remove last added cue."""
        if self.cues:
            removed = self.cues.pop()
            return removed
        return None

    def handle_key(self, key, t):
        """Process a keypress at timestamp t. Returns description string or None."""
        if key == ' ':
            color = self.current_color()
            self.add_cue(t, {
                "type": "snap",
                "all": list(color),
            })
            return f"SNAP {self.current_color_name()}"

        elif key == 'b':
            self.add_cue(t, {"type": "blackout"})
            return "BLACKOUT"

        elif key == 'd':
            # Drop combo: blackout at t-0.5, white snap at t, strobe at t+0.1
            self.add_cue(max(0, t - 0.5), {"type": "blackout"})
            self.add_cue(t, {
                "type": "snap",
                "all": [0, 0, 254],
            })
            self.add_cue(t + 0.100, {
                "type": "strobe",
                "color": [0, 254, 254],
                "rate": 12,
                "duration": 2.0,
            })
            return "DROP COMBO (blackout→white→strobe)"

        elif key == 's':
            color = self.current_color()
            self.add_cue(t, {
                "type": "strobe",
                "color": list(color),
                "rate": 12,
                "duration": 2.0,
            })
            return f"STROBE {self.current_color_name()} 2s"

        elif key == 'f':
            next_c = self.next_color()
            self.add_cue(t, {
                "type": "fade",
                "transition": 1500,
                "all": list(next_c),
            })
            return f"FADE → {self.current_color_name()} 1.5s"

        elif key == 'p':
            color = self.current_color()
            self.add_cue(t, {
                "type": "pulse",
                "lights": [str(self.light_ids[2])],  # center light
                "color": list(color),
                "duration": 0.4,
            })
            return f"PULSE center"

        elif key == 't':
            # Beat pulse all lights for 30s (or until next T press)
            # End previous beat_pulse if active
            if self._last_beat_pulse_idx is not None:
                idx = self._last_beat_pulse_idx
                if idx < len(self.cues):
                    self.cues[idx]["until"] = round(t, 3)

            color = self.current_color()
            cue = self.add_cue(t, {
                "type": "beat_pulse",
                "lights": "all",
                "color": list(color),
                "intensity": 0.5,
                "until": round(t + 30.0, 3),
            })
            self._last_beat_pulse_idx = len(self.cues) - 1
            return "BEAT_PULSE all 30s"

        elif key in ('1', '2', '3', '4', '5'):
            idx = int(key) - 1
            if idx < len(self.light_ids):
                lid = self.light_ids[idx]
                color = self.current_color()
                self.add_cue(t, {
                    "type": "snap",
                    "colors": {str(lid): list(color)},
                })
                return f"SNAP light {lid} (pos {key})"

        elif key == '\x7f' or key == '\x08':  # delete/backspace
            removed = self.undo()
            if removed:
                return f"UNDO (removed {removed.get('type', '?')} @ {removed.get('time', '?')})"
            return "UNDO (nothing to undo)"

        return None

    def build_show_yaml(self):
        """Build the final .show.yaml dict."""
        # Sort cues by time
        sorted_cues = sorted(self.cues, key=lambda c: c["time"])

        # Convert times to YAML format
        yaml_cues = []
        for cue in sorted_cues:
            c = dict(cue)
            t = c["time"]
            c["time"] = format_time_yaml(t)
            if "until" in c:
                c["until"] = format_time_yaml(c["until"])
            yaml_cues.append(c)

        show = {
            "song": {
                "artist": self.artist,
                "title": self.title,
            },
        }
        if self.duration:
            show["song"]["duration"] = self.duration
        if self.bpm:
            show["song"]["bpm"] = self.bpm
            show["song"]["first_beat"] = self.first_beat

        # Build presets from used colors
        used_presets = set()
        for cue in sorted_cues:
            if "all" in cue and isinstance(cue["all"], list):
                for name, color in DEFAULT_COLORS:
                    if cue["all"] == color:
                        used_presets.add(name)
        if used_presets:
            show["presets"] = {}
            for name, color in DEFAULT_COLORS:
                if name in used_presets:
                    show["presets"][name] = {"all": list(color)}

        show["cues"] = yaml_cues
        return show


def run_tap_session(artist, title, output_path, bpm=None, first_beat=0.0,
                    existing_cues=None, config_path="config.yaml",
                    use_midi=False):
    """Run interactive tap-to-cue session synced with YTMD."""
    from song_detector import SongDetector
    from bridge import load_config

    config = load_config(config_path)
    ytmd_cfg = config.get("ytmd", {})
    token = ytmd_cfg.get("token")
    if not token:
        print("ERROR: No YTMD token in config.yaml. Cannot sync to music.")
        sys.exit(1)

    light_ids = [int(v) for v in config.get("mapping", {}).values() if v]

    detector = SongDetector(token)
    detector.start()

    # Wait for YTMD to report a track
    print("\nWaiting for YTMD to report a playing track...")
    for _ in range(100):
        info = detector.current
        if info and info.get("playing"):
            break
        time.sleep(0.1)
    else:
        print("No track detected from YTMD. Make sure music is playing.")
        detector.stop()
        sys.exit(1)

    info = detector.current
    detected_artist = info["artist"]
    detected_title = info["title"]
    duration = info.get("duration", 0)

    # Use detected info if not provided
    if not artist:
        artist = detected_artist
    if not title:
        title = detected_title

    print(f"\n{'='*60}")
    print(f"  TAP-TO-CUE SESSION")
    print(f"  Track: {artist} - {title} ({duration}s)")
    if bpm:
        print(f"  BPM: {bpm}  First beat: {first_beat}s")
    print(f"  Lights: {light_ids}")
    print(f"  Output: {output_path}")
    if existing_cues:
        print(f"  Overdub: {len(existing_cues)} existing cues loaded")
    print(f"{'='*60}")
    print()
    print("  KEY MAP:")
    print("  SPACE = snap/flash    B = blackout      D = drop combo")
    print("  S = strobe (2s)       F = fade (1.5s)   P = pulse (center)")
    print("  T = beat_pulse (30s)  1-5 = snap light  DEL = undo last")
    print("  Q = save & quit       C = cycle color")

    # MIDI setup
    midi = None
    if use_midi:
        try:
            from midi_input import MidiInput
            midi = MidiInput()
            if midi.start():
                print("\n  MIDI ENABLED — Exquis buttons also place cues:")
                print("  blackout=B  strobe=S  beat_pulse=T  record=D  undo=DEL")
            else:
                print("  MIDI: no device found, keyboard only")
                midi = None
        except Exception as e:
            print(f"  MIDI init failed: {e}, keyboard only")
            midi = None

    print()
    print("  Listening... tap keys in time with the music!")
    print()

    session = TapSession(
        artist=artist, title=title, duration=duration, bpm=bpm,
        first_beat=first_beat, light_ids=light_ids,
        existing_cues=existing_cues,
    )

    cue_count_start = len(session.cues)
    log_lines = []

    # Map Exquis button names → keyboard keys for handle_key()
    BUTTON_TO_KEY = {
        "blackout": "b",
        "strobe": "s",
        "beat_pulse": "t",
        "record": "d",    # drop combo
        "undo": "\x08",   # backspace = undo
        "freeze": " ",    # space = snap
        "save_quit": "q",
    }

    # Shared state for MIDI button presses (thread-safe via simple queue)
    midi_queue = []

    if midi:
        def _on_midi_button(name, pressed):
            if pressed and name in BUTTON_TO_KEY:
                midi_queue.append(BUTTON_TO_KEY[name])

        def _on_midi_note(note, velocity, channel):
            # Any note-on on the hex grid → snap (like SPACE)
            midi_queue.append(' ')

        midi.on_button = _on_midi_button
        midi.on_note_on = _on_midi_note

    try:
        while True:
            # Check keyboard
            key = get_key()

            # Check MIDI queue
            if key is None and midi_queue:
                key = midi_queue.pop(0)

            if key is None:
                time.sleep(0.005)  # 5ms poll — low latency
                continue

            t = detector.get_progress()

            if key == 'q':
                break

            if key == 'c':
                session.next_color()
                sys.stdout.write(f"\r  [{format_time(t)}]  Color → {session.current_color_name()}        ")
                sys.stdout.flush()
                continue

            desc = session.handle_key(key, t)
            if desc:
                line = f"  [{format_time(t)}]  {desc}"
                log_lines.append(line)
                sys.stdout.write(f"\r{line}        \n")
                sys.stdout.flush()

    except KeyboardInterrupt:
        pass

    if midi:
        midi.stop()
    detector.stop()

    new_cues = len(session.cues) - cue_count_start
    print(f"\n\nSession ended. {new_cues} new cues added ({len(session.cues)} total).")

    if len(session.cues) == 0:
        print("No cues recorded. Nothing to save.")
        return

    show_data = session.build_show_yaml()

    # Write YAML
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    with open(output_path, "w") as f:
        f.write(f"# {artist} — {title}\n")
        f.write("# Generated by tap-to-cue tool\n\n")
        yaml.dump(show_data, f, default_flow_style=None, sort_keys=False,
                  allow_unicode=True)

    print(f"Saved to: {output_path}")
    print(f"\nCue log:")
    for line in log_lines:
        print(line)


def run_overdub(show_path, config_path="config.yaml", use_midi=False):
    """Load an existing show file and add cues on top (overdub mode)."""
    if not os.path.exists(show_path):
        print(f"ERROR: Show file not found: {show_path}")
        sys.exit(1)

    with open(show_path) as f:
        data = yaml.safe_load(f)

    song = data.get("song", data)
    artist = song.get("artist", "")
    title = song.get("title", "")
    bpm = song.get("bpm")
    first_beat = song.get("first_beat", 0.0)

    # Keep raw cues as-is (they'll be merged with new ones)
    existing_cues = data.get("cues", [])

    # Normalize existing cue times to float seconds
    for cue in existing_cues:
        t = cue["time"]
        if isinstance(t, str) and ":" in t:
            parts = t.split(":")
            cue["time"] = float(parts[0]) * 60 + float(parts[1])
        else:
            cue["time"] = float(t)
        if "until" in cue:
            u = cue["until"]
            if isinstance(u, str) and ":" in u:
                parts = u.split(":")
                cue["until"] = float(parts[0]) * 60 + float(parts[1])
            else:
                cue["until"] = float(u)

    # Generate output path (overwrite the input or append _overdub)
    output_path = show_path

    print(f"OVERDUB mode: {artist} - {title}")
    print(f"Loaded {len(existing_cues)} existing cues from {show_path}")

    run_tap_session(
        artist=artist, title=title, output_path=output_path,
        bpm=bpm, first_beat=first_beat,
        existing_cues=existing_cues, config_path=config_path,
        use_midi=use_midi,
    )


def main():
    parser = argparse.ArgumentParser(
        description="Tap-to-cue show file creator for Hue Music Visualizer"
    )
    sub = parser.add_subparsers(dest="command")

    # tap subcommand
    tap_p = sub.add_parser("tap", help="Start a new tap-to-cue session")
    tap_p.add_argument("artist", nargs="?", default="",
                       help="Artist name (auto-detected from YTMD if omitted)")
    tap_p.add_argument("title", nargs="?", default="",
                       help="Track title (auto-detected from YTMD if omitted)")
    tap_p.add_argument("--bpm", type=float, default=None, help="BPM of the track")
    tap_p.add_argument("--first-beat", type=float, default=0.0,
                       help="Time of first downbeat in seconds")
    tap_p.add_argument("--output", "-o", default=None,
                       help="Output .show.yaml path (default: shows/<artist>--<title>.show.yaml)")
    tap_p.add_argument("--midi", action="store_true",
                       help="Enable Exquis MIDI controller for cue input")
    tap_p.add_argument("--config", default="config.yaml", help="Config file path")

    # overdub subcommand
    over_p = sub.add_parser("overdub", help="Add cues to an existing show file")
    over_p.add_argument("show_file", help="Path to existing .show.yaml file")
    over_p.add_argument("--midi", action="store_true",
                        help="Enable Exquis MIDI controller for cue input")
    over_p.add_argument("--config", default="config.yaml", help="Config file path")

    args = parser.parse_args()

    if args.command == "tap":
        artist = args.artist
        title = args.title
        if args.output:
            output_path = args.output
        else:
            # Auto-generate filename
            safe_artist = (artist or "unknown").lower().replace(" ", "-").replace(",", "")
            safe_title = (title or "unknown").lower().replace(" ", "-").replace(",", "")
            output_path = f"shows/{safe_artist}--{safe_title}.show.yaml"

        run_tap_session(
            artist=artist, title=title, output_path=output_path,
            bpm=args.bpm, first_beat=args.first_beat,
            config_path=args.config, use_midi=args.midi,
        )

    elif args.command == "overdub":
        run_overdub(args.show_file, config_path=args.config,
                    use_midi=args.midi)

    else:
        parser.print_help()


if __name__ == "__main__":
    main()
