"""Audio capture using WASAPI loopback (soundcard) and FFT frequency band analysis."""

import threading
import numpy as np
import soundcard as sc


# Frequency bands (Hz)
BANDS = {
    "bass":     (20, 150),
    "low_mid":  (150, 500),
    "mid":      (500, 2000),
    "high_mid": (2000, 6000),
    "treble":   (6000, 20000),
}

# ── Window function ────────────────────────────────────────────────────────────

def _blackman_harris(n):
    """4-term Blackman-Harris window.

    Provides ~92 dB sidelobe rejection vs Hanning's ~32 dB.  The much lower
    sidelobes prevent strong bass/kick energy from bleeding into treble/high-mid
    bins and false-triggering those bands.

    Coefficients from Harris (1978), "On the Use of Windows for Harmonic
    Analysis with the Discrete Fourier Transform", Proc. IEEE.
    """
    t  = 2 * np.pi * np.arange(n) / (n - 1)
    return (0.35875
            - 0.48829 * np.cos(t)
            + 0.14128 * np.cos(2 * t)
            - 0.01168 * np.cos(3 * t))

# Per-band minimum normalization reference (absolute floor).
# Prevents max_energy[band] from decaying to near-zero during long silence,
# which would catastrophically amplify any residual leakage signal.
# Upper bands need a higher floor because their natural signal level is lower
# and the auto-gain would otherwise make tiny leakage look full-scale.
_BAND_ENERGY_FLOORS = {
    "bass":     0.0005,
    "low_mid":  0.0008,
    "mid":      0.0010,
    "high_mid": 0.0020,   # ← key: was decaying to ~1e-5, leakage hit 100%
    "treble":   0.0030,   # ← same
}


def list_audio_devices():
    """Print all available speakers (loopback sources)."""
    print("\nAvailable speakers (loopback sources):")
    for i, spk in enumerate(sc.all_speakers()):
        default = " [DEFAULT]" if spk == sc.default_speaker() else ""
        print(f"  [{i}] {spk.name}{default}")


class AudioCapture:
    """Captures system audio via WASAPI loopback and computes frequency band energies."""

    def __init__(self, device=None, sample_rate=44100, fft_size=2048,
                 smoothing=0.3, gain=1.0, auto_gain=True):
        self.sample_rate = sample_rate
        self.fft_size = fft_size
        self.smoothing = smoothing
        self.gain = gain
        self.auto_gain = auto_gain

        # Find loopback device
        if device is None:
            speaker = sc.default_speaker()
        else:
            speakers = sc.all_speakers()
            speaker = speakers[device] if isinstance(device, int) else sc.default_speaker()

        self.loopback_mic = sc.get_microphone(speaker.id, include_loopback=True)
        self.speaker_name = speaker.name
        print(f"Loopback source: {self.speaker_name}")

        # Audio buffer
        self.buffer = np.zeros(fft_size, dtype=np.float32)
        self._lock = threading.Lock()

        # Smoothed band energies
        self.band_energies = {band: 0.0 for band in BANDS}

        # Per-band auto-gain tracking (each band normalizes independently)
        self.max_energy = {band: 0.01 for band in BANDS}
        self.max_energy_decay = 0.995

        # Per-band gain multipliers (compensate for natural high-frequency rolloff)
        self.band_gain = {
            "bass": 1.0,
            "low_mid": 1.2,
            "mid": 1.5,
            "high_mid": 2.0,
            "treble": 3.0,
        }

        # Precompute FFT frequency bins for each band
        freqs = np.fft.rfftfreq(fft_size, d=1.0 / sample_rate)
        self.band_indices = {}
        for band, (lo, hi) in BANDS.items():
            mask = (freqs >= lo) & (freqs < hi)
            self.band_indices[band] = mask

        # Precompute Blackman-Harris window (avoids reallocation every frame)
        self._window = _blackman_harris(fft_size)

        # Per-band normalization floor — see _BAND_ENERGY_FLOORS comment above
        self._band_energy_floor = dict(_BAND_ENERGY_FLOORS)

        # Exposed for external consumers (e.g. debug logger)
        self.last_rms = 0.0          # RMS of raw audio buffer, updated each get_band_energies()
        self.last_raw_energies = {}  # Pre-smoothing energies (post auto-gain), same keys as BANDS

        # WASAPI reconnect state
        self.device_ok = True          # False while the capture device is missing / reconnecting
        self.reconnect_count = 0       # total reconnects since start

        self._recorder = None
        self._capture_thread = None
        self._running = False

    def _capture_loop(self):
        """Background thread: capture audio, with robust WASAPI reconnect.

        Device-loss strategy:
          1. Zero the shared buffer immediately → visualizer sees silence, not
             stale audio data.  Lights fade out gracefully.
          2. Enter an inner retry loop with exponential backoff (0.5 → 1 → 2 → 4 → 8 s)
             so we never rapid-spin on a dead device.
          3. Only re-enter _capture_inner() after sc.get_microphone() succeeds,
             which avoids tight-looping RuntimeErrors on the same dead handle.
        """
        import time as _time

        backoff = 0.5  # seconds; doubles after each failed reconnect, max 8 s

        while self._running:
            self.device_ok = True
            try:
                self._capture_inner()
                # clean exit (self._running was cleared) — reset backoff
                backoff = 0.5

            except RuntimeError as e:
                # WASAPI 0x88890007 — device removed / switched
                self.device_ok = False
                self.reconnect_count += 1

                # Zero the buffer so the visualizer reads silence, not frozen audio
                with self._lock:
                    self.buffer = np.zeros(self.fft_size, dtype=np.float32)

                print(f"\n[audio] Device lost ({e})"
                      f" — reconnect #{self.reconnect_count}, backoff {backoff:.1f}s")

                # Inner retry loop: keep trying until we have a valid device handle,
                # with exponential backoff.  Only exit when the handle is acquired
                # (not just when _capture_inner starts — that's the outer loop's job).
                while self._running:
                    _time.sleep(backoff)
                    try:
                        speaker = sc.default_speaker()
                        self.loopback_mic = sc.get_microphone(
                            speaker.id, include_loopback=True
                        )
                        print(f"[audio] Device acquired: {speaker.name}"
                              f" (after {self.reconnect_count} reconnect(s))")
                        backoff = 0.5  # reset on success
                        break         # exit inner loop → outer loop calls _capture_inner
                    except Exception as re_err:
                        backoff = min(backoff * 2, 8.0)
                        print(f"[audio] Reconnect failed ({re_err})"
                              f", retry in {backoff:.0f}s")

            except Exception as e:
                self.device_ok = False
                print(f"\n[audio] Capture error: {e}, retrying in 0.5 s")
                _time.sleep(0.5)

    def _capture_inner(self):
        """Run the recording loop. Raises RuntimeError on device loss."""
        with self.loopback_mic.recorder(
            samplerate=self.sample_rate,
            blocksize=self.fft_size,
        ) as rec:
            while self._running:
                try:
                    data = rec.record(numframes=self.fft_size)
                except ValueError:
                    # soundcard occasionally returns read-only buffer;
                    # skip this chunk and retry
                    continue
                # Stereo to mono
                if data.ndim > 1:
                    mono = np.mean(data, axis=1).astype(np.float32)
                else:
                    mono = data.astype(np.float32)
                with self._lock:
                    self.buffer = mono[-self.fft_size:]

    def start(self):
        """Start capturing audio in a background thread."""
        self._running = True
        self._capture_thread = threading.Thread(target=self._capture_loop, daemon=True)
        self._capture_thread.start()
        print(f"Audio capture started (rate={self.sample_rate}, fft={self.fft_size})")

    def stop(self):
        """Stop capturing audio."""
        self._running = False
        if self._capture_thread:
            self._capture_thread.join(timeout=2)
            self._capture_thread = None
        print("Audio capture stopped")

    def get_band_energies(self):
        """Compute current frequency band energies from the audio buffer.

        Returns dict of band_name -> energy (0.0 to 1.0, normalized).
        """
        with self._lock:
            buf = self.buffer.copy()

        # RMS of raw buffer (signal presence indicator for diagnostics)
        self.last_rms = float(np.sqrt(np.mean(buf ** 2)))

        # Apply Blackman-Harris window and compute FFT.
        # Blackman-Harris gives ~92 dB sidelobe rejection (vs Hanning's ~32 dB),
        # which is the primary fix for kick energy bleeding into treble/high-mid.
        windowed = buf * self._window
        spectrum = np.abs(np.fft.rfft(windowed))

        # Compute energy per band
        raw_energies = {}
        for band, mask in self.band_indices.items():
            band_spectrum = spectrum[mask]
            if len(band_spectrum) > 0:
                energy = np.mean(band_spectrum ** 2)
            else:
                energy = 0.0
            raw_energies[band] = energy * self.gain * self.band_gain.get(band, 1.0)

        # Per-band auto-gain: each band normalizes independently.
        # The energy floor prevents max_energy from decaying to near-zero during
        # silent passages, which would otherwise amplify any residual leakage to
        # full scale once music resumes.  With Blackman-Harris the leakage is
        # already ~60 dB lower, so this is mainly a safety net for edge cases
        # (e.g. 60 s of silence) and a graceful warm-up period at startup.
        if self.auto_gain:
            for band in raw_energies:
                if raw_energies[band] > self.max_energy[band]:
                    self.max_energy[band] = raw_energies[band]        # instant attack
                else:
                    # Decay, but never below per-band floor
                    decayed = self.max_energy[band] * self.max_energy_decay
                    self.max_energy[band] = max(decayed, self._band_energy_floor[band])

                raw_energies[band] = raw_energies[band] / self.max_energy[band]

        # Snapshot pre-smoothing values for diagnostics
        self.last_raw_energies = dict(raw_energies)

        # Temporal smoothing (exponential moving average)
        alpha = 1.0 - self.smoothing
        for band in BANDS:
            target = min(raw_energies[band], 1.0)
            self.band_energies[band] = (
                alpha * target + self.smoothing * self.band_energies[band]
            )

        return dict(self.band_energies)


if __name__ == "__main__":
    import time
    import sys

    print("=== Audio Capture Test ===\n")
    list_audio_devices()
    print()

    capture = AudioCapture()
    capture.start()

    try:
        print("Listening... Play some music! (Ctrl+C to stop)\n")
        time.sleep(0.5)  # let buffer fill
        while True:
            energies = capture.get_band_energies()
            bars = []
            for band, energy in energies.items():
                bar_len = int(energy * 40)
                bar = "#" * bar_len + "-" * (40 - bar_len)
                bars.append(f"  {band:>8s} |{bar}| {energy:.3f}")
            sys.stdout.write("\033[2J\033[H" + "\n".join(bars) + "\n")
            sys.stdout.flush()
            time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    finally:
        capture.stop()
