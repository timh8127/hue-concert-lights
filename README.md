# Hue Concert Lights

Real-time music visualizer that drives Philips Hue lights from system audio. Captures audio via WASAPI loopback, performs FFT frequency analysis across 5 bands, and streams color data to Hue lights at 25fps over the Entertainment Streaming API (DTLS/UDP).

Supports three playback modes — from fully automatic FFT-reactive lighting to hand-choreographed concert-style light shows synced to individual songs.

## Playback Modes (Priority Order)

| Mode | Source | Description |
|------|--------|-------------|
| **Show** `[SHOW]` | `.show.yaml` | Timecoded cue list — snaps, fades, strobes, beat-synced pulses. Full light ownership, no FFT. Like a DMX console timeline. |
| **Songmap** `[MAP]` | `.songmap.yaml` | Per-section FFT overrides — changes palette, smoothing, brightness, and band weights at specific timestamps. |
| **FFT** `[FFT]` | Live audio | Pure frequency-reactive. Each light maps to a frequency band; brightness follows energy. |

When a song is detected via [YouTube Music Desktop](https://github.com/th-ch/youtube-music) (YTMD), the system checks for a matching show file first, then a songmap. If neither exists, it falls back to FFT mode.

## Light Layout

5 lights arranged left to right, each mapped to a frequency band:

```
 [Door]    [Closet]   [Standing]  [Center]   [Window]
  BASS      LOW-MID      MID      HIGH-MID    TREBLE
 20-150Hz  150-500Hz  500-2kHz    2-6kHz     6-20kHz
   ◀ far left                              far right ▶
```

## Setup

### Prerequisites

- **Windows 10/11** (WASAPI loopback audio capture)
- **Python 3.10+**
- **Philips Hue Bridge** with Entertainment Area configured (5 lights)
- **YouTube Music Desktop** app with API enabled (optional, for song detection)

### Install

```bash
cd hue-music-visualizer
python -m venv venv
.\venv\Scripts\pip.exe install soundcard sounddevice numpy requests pyyaml rich pyOpenSSL cryptography
```

### Configure

```bash
cp config.example.yaml config.yaml
```

Edit `config.yaml` with your Hue Bridge credentials. To discover and pair with your bridge:

```bash
.\venv\Scripts\python.exe bridge.py
```

This will find your bridge on the network, create an API user, and generate the Entertainment API client key. You'll need to press the physical button on your bridge when prompted.

### Test

Verify DTLS streaming works (flashes your lights through RGB):

```bash
.\venv\Scripts\python.exe streaming.py
```

## Usage

### Run the Visualizer

```bash
.\venv\Scripts\python.exe visualizer.py
```

Options:

```bash
.\venv\Scripts\python.exe visualizer.py --offset -0.200    # tune cue timing (seconds)
.\venv\Scripts\python.exe visualizer.py --palette neon      # rainbow, warm, cool, neon, monochrome
.\venv\Scripts\python.exe visualizer.py --list-devices      # show audio devices
```

Press `Ctrl+C` to stop.

### Tap-to-Cue (Record Show Files)

Play a song in YTMD and tap keyboard keys to place light cues at exact timestamps:

```bash
# New session (auto-detects track from YTMD)
.\venv\Scripts\python.exe create_show.py tap

# With explicit metadata
.\venv\Scripts\python.exe create_show.py tap "Artist" "Title" --bpm 128 --first-beat 0.468

# Add cues to an existing show file (overdub)
.\venv\Scripts\python.exe create_show.py overdub shows/artist--title.show.yaml
```

**Key mapping during recording:**

| Key | Action |
|-----|--------|
| `SPACE` | **Snap** — flash all lights to current color |
| `B` | **Blackout** — all lights off, clears effects |
| `D` | **Drop combo** — blackout (t-0.5s) → white snap (t) → strobe (t+0.1s) |
| `S` | **Strobe** — 2 seconds at 12Hz |
| `F` | **Fade** — crossfade to next color over 1.5s |
| `P` | **Pulse** — center light brightness spike |
| `T` | **Beat pulse** — all lights pulse on BPM grid for 30s |
| `1-5` | **Single light snap** — 1=far-left ... 5=far-right |
| `C` | Cycle preset color (doesn't place a cue) |
| `DEL` | Undo last cue |
| `Q` | Save and quit |

### MIDI Live Performance (Exquis Controller)

Play your Hue lights like an instrument with an Exquis MPE hex grid controller. The grid is split into 5 zones matching the room's light layout — press keys to light up zones, use pressure and slide to modulate color.

```bash
# Live mode — MIDI takes full control of lights
.\venv\Scripts\python.exe visualizer.py --midi

# Hybrid mode — MIDI overrides active lights, FFT fills the rest
.\venv\Scripts\python.exe visualizer.py --midi hybrid

# List MIDI devices
.\venv\Scripts\python.exe visualizer.py --list-midi

# Debug — print all raw MIDI messages
.\venv\Scripts\python.exe midi_input.py
```

**Hex grid expression (per-note MPE):**

| Input | Controls | Range |
|-------|----------|-------|
| Which key you press | Which light zone activates | 5 zones, left→right |
| Note position in zone | Hue (color) | Low notes = warm, high = cool |
| Velocity (how hard) | Brightness | Soft = dim, hard = full |
| Aftertouch (pressure) | Saturation | Light press = white, deep = vivid |
| Pitch bend (X-axis slide) | Hue shift | Slide through colors |
| Release velocity | Fade-out speed | Soft release = slow fade |

**4 Rotary encoders (CC 41-44, channel 0):**

| Encoder | CC | Function |
|---------|----|----------|
| Leftmost | CC 41 | Palette (rainbow, warm, cool, neon, mono) |
| Second | CC 42 | Master brightness (0-100%) |
| Third | CC 43 | Effect mode (low=off, mid=strobe, high=beat_pulse) |
| Rightmost | CC 44 | BPM for beat_pulse (60-200) |

**Zone layout (note ranges):**

```
 Zone 1      Zone 2      Zone 3      Zone 4      Zone 5
 ~34-39      ~40-45      ~46-51      ~52-57      ~58-63
 far left    left        center      right       far right
```

Notes below Zone 1 trigger all 5 lights simultaneously.

Tap-to-cue also supports MIDI — add `--midi` to use the hex grid as a tap surface (any key press = snap cue):

```bash
.\venv\Scripts\python.exe create_show.py tap --midi
.\venv\Scripts\python.exe create_show.py overdub shows/file.show.yaml --midi
```

### Other Tools

```bash
.\venv\Scripts\python.exe audio.py           # test audio capture + FFT
.\venv\Scripts\python.exe song_detector.py   # test YTMD song detection
.\venv\Scripts\python.exe streaming.py       # test DTLS light streaming
.\venv\Scripts\python.exe midi_input.py      # debug MIDI input messages
```

## Show File Format

Show files live in `shows/` and use the `.show.yaml` extension. They contain timecoded cue lists with presets:

```yaml
song:
  artist: "Artist Name"
  title: "Track Title"
  duration: 180
  bpm: 128
  first_beat: 0.468

presets:
  full_white:
    all: [0, 0, 254]         # HSB: [hue 0-65535, sat 0-254, bri 0-254]
  drop_spread:                # spatial preset (different color per light)
    "23": [0, 254, 254]      # light 23: red
    "26": [0, 0, 254]        # light 26: white

cues:
  - time: 0.0
    type: fade
    transition: 3000          # ms
    preset: full_white

  - time: "1:00"
    type: snap
    preset: drop_spread

  - time: "1:00.1"
    type: strobe
    color: [0, 254, 254]
    rate: 12
    duration: 2.0

  - time: "1:02"
    type: beat_pulse
    lights: "all"
    intensity: 0.5
    until: "1:30"
```

**Cue types:** `snap`, `fade`, `blackout`, `strobe`, `pulse`, `beat_pulse`

**Color format:** HSB as `[hue, saturation, brightness]` where hue is 0-65535, saturation and brightness are 0-254.

## Architecture

```
WASAPI Loopback ──▶ FFT (5 bands) ──▶ ┐
                                        │
YTMD Polling (100ms) ──▶ Song Detect ──▶ ├──▶ Visualizer ──▶ DTLS Stream ──▶ Hue Bridge
                              │          │        │                         (25fps UDP)
Exquis MIDI ──▶ LivePerformance ───────▶ ┘        │
                                                   ▼
                                            Priority chain:
                                            MIDI live > Show > Map > FFT
```

- **streaming.py** — DTLS-PSK over UDP using pyOpenSSL + cryptography cffi bindings. All 5 lights packed into a single HueStream binary packet per frame.
- **show_engine.py** — Timecoded cue playback with persistent effect objects (strobe, fade, beat_pulse). Supports seek via state rebuild.
- **song_detector.py** — Polls YTMD at 100ms, interpolates position between polls using `perf_counter()` for sub-frame accuracy. Detects seeks when `|actual - expected| > 1.5s`.
- **audio.py** — Per-band auto-gain with independent rolling max per frequency band. Compensates for natural high-frequency rolloff with band-specific gain multipliers.
- **midi_input.py** — MIDI input via pygame.midi (Windows MMSystem). Auto-detects Exquis, parses Note On/Off, aftertouch, pitch bend, CC, routes to callbacks.
- **midi_light_map.py** — Maps 61-key hex grid into 5 spatial zones. Converts velocity→brightness, pressure→saturation, pitch→hue shift.
- **live_performance.py** — Wires MIDI to lights with live/hybrid modes. Handles encoder knobs and action buttons (blackout, strobe, beat pulse, freeze).

## Config Reference

See [`config.example.yaml`](config.example.yaml) for all available settings with descriptions.

Key settings to tune:

| Setting | Default | Description |
|---------|---------|-------------|
| `show.latency_offset` | `-0.150` | Seconds to shift cue timing. More negative = cues fire earlier. Tune with `--offset`. |
| `audio.smoothing` | `0.65` | FFT smoothing (0 = raw, 1 = frozen). Higher = less flickering. |
| `min_brightness` | `20` | Minimum light brightness in FFT mode (0-254). |
| `max_brightness` | `250` | Maximum light brightness (0-254). |
| `update_rate` | `25` | Frames per second streamed to bridge. |

## License

MIT
