"""Main visualizer: ties audio capture to Hue Entertainment Streaming."""

import sys
import time
from audio import AudioCapture, BANDS, list_audio_devices
from bridge import load_config, save_config, discover_and_setup
from streaming import HueStream
from song_detector import SongDetector
from song_map import SongMapLibrary
from choreography import ChoreographyEngine, PALETTES
from show_loader import ShowLibrary
from show_engine import ShowEngine
from live_performance import LivePerformance
from debug_log import VisualLogger


class HueVisualizer:
    """Orchestrates audio capture -> frequency analysis -> streaming light updates."""

    def __init__(self, config=None):
        if config is None:
            config = load_config()
        self.config = config

        # Bridge / streaming settings
        self.bridge_ip = config["bridge"]["ip"]
        self.username = config["bridge"]["username"]
        self.clientkey = config["bridge"]["clientkey"]
        self.group_id = config["entertainment_group_id"]

        # Light mapping: band -> light ID (int)
        self.mapping = {}
        for band, lid in config.get("mapping", {}).items():
            if lid:
                self.mapping[band] = int(lid)

        # All light IDs in order
        self.light_ids = list(self.mapping.values())

        # Default palette
        self.palette_name = config.get("palette", "rainbow")
        self.palette = PALETTES.get(self.palette_name, PALETTES["rainbow"])

        # Brightness limits
        self.min_bri = config.get("min_brightness", 10) / 254.0
        self.max_bri = config.get("max_brightness", 254) / 254.0

        # Update rate
        self.update_rate = config.get("update_rate", 25)

        # Show settings
        show_cfg = config.get("show", {})
        self.latency_offset = show_cfg.get("latency_offset", -0.080)

        # Audio capture
        audio_cfg = config.get("audio", {})
        self.capture = AudioCapture(
            device=audio_cfg.get("device"),
            sample_rate=audio_cfg.get("sample_rate", 44100),
            fft_size=audio_cfg.get("fft_size", 2048),
            smoothing=audio_cfg.get("smoothing", 0.3),
            gain=audio_cfg.get("gain", 1.0),
            auto_gain=audio_cfg.get("auto_gain", True),
        )

        # Streaming connection
        self.stream = HueStream(
            self.bridge_ip, self.username, self.clientkey, self.group_id
        )

        # Song detection (optional — requires YTMD token)
        self.detector = None
        self.library = None
        self.show_library = None
        self.engine = None       # v1 ChoreographyEngine
        self.show_engine = None  # v2 ShowEngine

        ytmd_cfg = config.get("ytmd", {})
        token = ytmd_cfg.get("token")
        if token:
            self.detector = SongDetector(token)
            self.library = SongMapLibrary()
            self.show_library = ShowLibrary()

        # MIDI live performance (optional — requires midi controller)
        self.midi_perf = None
        midi_cfg = config.get("midi", {})
        if midi_cfg.get("enabled"):
            midi_cfg.setdefault("palette", self.palette_name)
            self.midi_perf = LivePerformance(self.light_ids, midi_cfg)

        # Diagnostic logger (enabled via debug_logging: true in config or --debug flag)
        self.logger = VisualLogger(config)

    def _on_song_change(self, artist, title, duration):
        """Called when YTMD reports a new track."""
        print(f"\n\n>>> Now playing: {artist} - {title} ({duration}s)")

        # Priority 1: v2 show file (.show.yaml)
        if self.show_library:
            show_data = self.show_library.find(artist, title)
            if show_data:
                self.show_engine = ShowEngine(
                    show_data, self.light_ids, self.latency_offset
                )
                self.engine = None
                print(f"    Show active: {len(self.show_engine.cues)} cues")
                return

        self.show_engine = None

        # Priority 2: v1 songmap (.songmap.yaml)
        if self.library:
            song_map = self.library.find(artist, title)
            if song_map:
                self.engine = ChoreographyEngine(
                    song_map, self.mapping,
                    default_palette=self.palette_name,
                    default_min_bri=self.min_bri,
                    default_max_bri=self.max_bri,
                )
                print(f"    Songmap active: {len(song_map.sections)} sections, "
                      f"{len(song_map.events)} events")
                return

        self.engine = None
        print("    No show/songmap found, using FFT mode")

    def _on_seek(self, new_position):
        """Called when YTMD detects a seek."""
        if self.show_engine:
            self.show_engine.seek_to(new_position)

    def _fft_colors(self, energies):
        """Default FFT-only color computation (no songmap)."""
        light_colors = {}
        for band, light_id in self.mapping.items():
            energy = energies.get(band, 0.0)
            base_r, base_g, base_b = self.palette.get(band, (65535, 65535, 65535))
            brightness = self.min_bri + energy * (self.max_bri - self.min_bri)
            light_colors[light_id] = (
                min(65535, int(base_r * brightness)),
                min(65535, int(base_g * brightness)),
                min(65535, int(base_b * brightness)),
            )
        return light_colors

    def run(self):
        """Main loop: capture audio, analyze, stream colors to lights."""
        self.capture.start()
        time.sleep(0.3)

        print("Connecting to Hue Entertainment Streaming...")
        self.stream.connect()

        if self.detector:
            self.detector.on_song_change(self._on_song_change)
            self.detector.on_seek(self._on_seek)
            self.detector.start()

        # Start MIDI if enabled
        midi_active = False
        if self.midi_perf:
            midi_active = self.midi_perf.start()
            if not midi_active:
                print("MIDI: no device found, disabled")
                self.midi_perf = None

        interval = 1.0 / self.update_rate

        print(f"\nVisualizer running at {self.update_rate} Hz")
        print(f"Default palette: {self.palette_name}")
        print(f"Mapping: { {b: str(l) for b, l in self.mapping.items()} }")
        if self.detector:
            print("Song detection: ENABLED (YTMD)")
        else:
            print("Song detection: DISABLED (no YTMD token)")
        if self.midi_perf:
            print(f"MIDI: ENABLED ({self.midi_perf.mode} mode)")
        print("Press Ctrl+C to stop\n")

        try:
            while True:
                loop_start = time.perf_counter()

                energies = self.capture.get_band_energies()

                # Priority: MIDI live > show engine > v1 engine > FFT
                if self.midi_perf and self.midi_perf.mode == "live" and self.midi_perf.is_active:
                    light_colors = self.midi_perf.get_colors_rgb()
                elif self.midi_perf and self.midi_perf.mode == "hybrid":
                    fft_colors = self._fft_colors(energies)
                    light_colors = self.midi_perf.get_colors_rgb(fft_colors)
                elif self.show_engine and self.detector:
                    elapsed = self.detector.get_progress()
                    light_colors = self.show_engine.update(elapsed)
                elif self.engine and self.detector:
                    elapsed = self.detector.get_progress()
                    light_colors = self.engine.get_colors(elapsed, energies)
                else:
                    light_colors = self._fft_colors(energies)

                # In live MIDI mode, still allow show/map when MIDI is idle
                if self.midi_perf and self.midi_perf.mode == "live" and not self.midi_perf.is_active:
                    if self.show_engine and self.detector:
                        elapsed = self.detector.get_progress()
                        light_colors = self.show_engine.update(elapsed)
                    elif self.engine and self.detector:
                        elapsed = self.detector.get_progress()
                        light_colors = self.engine.get_colors(elapsed, energies)
                    else:
                        light_colors = self._fft_colors(energies)

                self.stream.send_colors(light_colors)

                # VU meter + status
                BAR_W = 20
                band_names = {"bass": "BASS ", "low_mid": "LMID ", "mid": "MID  ",
                              "high_mid": "HMID ", "treble": "TREB "}
                bar_chars = " ░▒▓█"
                parts = []
                for band in BANDS:
                    e = energies.get(band, 0.0)
                    filled = int(e * BAR_W)
                    # Use gradient block characters
                    frac = (e * BAR_W) - filled
                    bar = "█" * filled
                    if filled < BAR_W:
                        ci = min(int(frac * 4), 3)
                        bar += bar_chars[ci]
                        bar += " " * (BAR_W - filled - 1)
                    label = band_names.get(band, band[:5])
                    parts.append(f"{label}│{bar}│{e:4.0%}")

                line = "  ".join(parts)

                # Mode + timestamp
                if self.show_engine and self.detector:
                    p = self.detector.get_progress()
                    cue_info = self.show_engine.last_cue_desc
                    fx_count = len(self.show_engine.active_effects)
                    fx_tag = f" +{fx_count}fx" if fx_count else ""
                    line += f"  ▶ {int(p)//60}:{int(p)%60:02d} [SHOW] ┃ {cue_info}{fx_tag}"
                elif self.engine and self.detector:
                    p = self.detector.get_progress()
                    line += f"  ▶ {int(p)//60}:{int(p)%60:02d} [MAP]"
                elif self.detector:
                    info = self.detector.current
                    if info:
                        p = self.detector.get_progress()
                        line += f"  ▶ {int(p)//60}:{int(p)%60:02d} [FFT]"

                if self.midi_perf and self.midi_perf.is_active:
                    active_count = len(self.midi_perf.light_map.get_active_lights())
                    mode_tag = self.midi_perf.mode.upper()
                    line += f"  🎹 MIDI:{mode_tag} {active_count}L"

                sys.stdout.write("\r" + line + "  ")
                sys.stdout.flush()

                # ── Frame timing + diagnostics ─────────────────────────────────
                elapsed_loop = time.perf_counter() - loop_start
                sleep_time   = interval - elapsed_loop
                dropped      = sleep_time < -0.005   # >5 ms over budget

                # Determine active mode string for log
                if self.midi_perf and self.midi_perf.is_active:
                    _log_mode = "MIDI"
                elif self.show_engine and self.detector:
                    _log_mode = "SHOW"
                elif self.engine and self.detector:
                    _log_mode = "MAP"
                else:
                    _log_mode = "FFT"

                self.logger.log_frame(
                    rms            = self.capture.last_rms,
                    raw_bands      = self.capture.last_raw_energies,
                    smoothed_bands = energies,
                    light_colors   = light_colors,
                    frame_ms       = elapsed_loop * 1000,
                    dropped        = dropped,
                    mode           = _log_mode,
                )

                if sleep_time > 0:
                    time.sleep(sleep_time)

        except KeyboardInterrupt:
            print("\n\nStopping...")
        finally:
            self.capture.stop()
            self.stream.disconnect()
            if self.detector:
                self.detector.stop()
            if self.midi_perf:
                self.midi_perf.stop()
            self.logger.close()


def main():
    import argparse

    parser = argparse.ArgumentParser(description="Hue Music Visualizer")
    parser.add_argument("--setup", action="store_true",
                        help="Run bridge discovery and setup")
    parser.add_argument("--list-devices", action="store_true",
                        help="List available audio devices")
    parser.add_argument("--palette", choices=list(PALETTES.keys()),
                        help="Color palette to use")
    parser.add_argument("--offset", type=float, default=None,
                        help="Latency offset in seconds (e.g. -0.150)")
    parser.add_argument("--midi", nargs="?", const="live", default=None,
                        choices=["live", "hybrid", "off"],
                        help="Enable MIDI controller (live, hybrid, or off)")
    parser.add_argument("--list-midi", action="store_true",
                        help="List available MIDI devices")
    parser.add_argument("--config", default="config.yaml",
                        help="Path to config file")
    parser.add_argument("--debug", action="store_true",
                        help="Enable per-frame diagnostic logging to logs/visualizer.log")
    args = parser.parse_args()

    if args.list_devices:
        list_audio_devices()
        return

    if args.list_midi:
        from midi_input import list_midi_devices
        list_midi_devices()
        return

    if args.setup:
        discover_and_setup()
        return

    config = load_config(args.config)

    if not config["bridge"].get("clientkey"):
        print("No clientkey configured. Run --setup first.")
        return

    if args.palette:
        config["palette"] = args.palette

    if args.offset is not None:
        config.setdefault("show", {})["latency_offset"] = args.offset

    if args.midi:
        config.setdefault("midi", {})["enabled"] = True
        config["midi"]["mode"] = args.midi

    if args.debug:
        config["debug_logging"] = True

    viz = HueVisualizer(config)
    viz.run()


if __name__ == "__main__":
    main()
