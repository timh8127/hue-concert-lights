"""Per-frame diagnostic logger for the Hue visualizer.

Enable in config.yaml:
    debug_logging: true

or pass --debug on the CLI.

Output:
  - Rolling log file: logs/visualizer.log (5 MB × 3 files)
  - Console summary: one line per second to stderr showing fps/rms/bass/timing

Log line format (one per frame):
    HH:MM:SS.mmm | rms:0.0043 | raw B:0.912 L:0.231 M:0.156 H:0.089 T:0.043
                 | smo B:0.821 L:0.234 M:0.158 H:0.091 T:0.045
                 | 2.3ms [MODE] | L23:(125,0,0) ...  [DROPPED]
"""

import os
import sys
import time
import logging
import logging.handlers
from datetime import datetime


_BAND_ORDER = ("bass", "low_mid", "mid", "high_mid", "treble")
_BAND_KEYS  = ("B", "L", "M", "H", "T")   # compact single-char labels


class VisualLogger:
    """Frame-level logger for audio pipeline diagnostics.

    Usage::

        logger = VisualLogger(config)           # disabled if debug_logging not set
        # inside main loop:
        logger.log_frame(
            rms          = capture.last_rms,
            raw_bands    = capture.last_raw_energies,
            smoothed_bands = energies,
            light_colors = light_colors,
            frame_ms     = elapsed_ms,
            dropped      = sleep_time < -0.005,
            mode         = "FFT",               # "FFT" | "SHOW" | "MAP" | "MIDI"
        )
        # on exit:
        logger.close()
    """

    def __init__(self, config):
        self.enabled = config.get("debug_logging", False)
        if not self.enabled:
            return

        # ── Rolling file handler ───────────────────────────────────────────
        os.makedirs("logs", exist_ok=True)

        self._log = logging.getLogger("hue.visual")
        self._log.setLevel(logging.DEBUG)
        self._log.propagate = False  # don't leak to root logger

        fh = logging.handlers.RotatingFileHandler(
            "logs/visualizer.log",
            maxBytes=5 * 1024 * 1024,   # 5 MB
            backupCount=3,
            encoding="utf-8",
        )
        fh.setFormatter(logging.Formatter("%(message)s"))
        self._log.addHandler(fh)

        # ── Per-second accumulator ─────────────────────────────────────────
        self._sec_start    = time.perf_counter()
        self._frames       = 0
        self._drops        = 0
        self._rms_buf      = []
        self._band_bufs    = {b: [] for b in _BAND_ORDER}
        self._ms_buf       = []

        # ── Session header ─────────────────────────────────────────────────
        self._log.info(
            f"{'='*80}\n"
            f"  Hue Visualizer — debug log started "
            f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"{'='*80}"
        )
        self._log.info(
            "timestamp    | rms    | raw  B     L     M     H     T"
            "   | smo  B     L     M     H     T   | ms     mode"
            " | colors                              | flag"
        )
        self._log.info("-" * 120)

        print(f"[debug_log] logging to logs/visualizer.log  (5 MB × 3 rolling)")

    # ── Public API ─────────────────────────────────────────────────────────────

    def log_frame(
        self,
        rms: float,
        raw_bands: dict,
        smoothed_bands: dict,
        light_colors: dict,
        frame_ms: float,
        dropped: bool,
        mode: str = "FFT",
    ):
        """Log one rendered frame. No-op when disabled."""
        if not self.enabled:
            return

        # ── File log ──────────────────────────────────────────────────────
        now = datetime.now()
        ts = now.strftime("%H:%M:%S.") + f"{now.microsecond // 1000:03d}"

        raw_str = " ".join(
            f"{k}:{raw_bands.get(b, 0.0):.3f}"
            for b, k in zip(_BAND_ORDER, _BAND_KEYS)
        )
        smo_str = " ".join(
            f"{k}:{smoothed_bands.get(b, 0.0):.3f}"
            for b, k in zip(_BAND_ORDER, _BAND_KEYS)
        )

        # Light colors: convert 0-65535 → 0-255 for readability
        color_str = " ".join(
            f"L{lid}:({r>>8},{g>>8},{bv>>8})"
            for lid, (r, g, bv) in sorted(light_colors.items())
        )

        flag = " <<DROPPED>>" if dropped else ""

        self._log.info(
            f"{ts} | {rms:.4f} | raw {raw_str} | smo {smo_str}"
            f" | {frame_ms:5.1f}ms {mode:<4} | {color_str}{flag}"
        )

        # ── Accumulate per-second stats ────────────────────────────────────
        self._frames += 1
        if dropped:
            self._drops += 1
        self._rms_buf.append(rms)
        for b in _BAND_ORDER:
            self._band_bufs[b].append(smoothed_bands.get(b, 0.0))
        self._ms_buf.append(frame_ms)

        if time.perf_counter() - self._sec_start >= 1.0:
            self._flush_summary(mode)
            self._sec_start = time.perf_counter()

    def close(self):
        """Flush and close the log file."""
        if not self.enabled:
            return
        self._log.info("=" * 80 + "\n  Session ended\n" + "=" * 80)
        for h in self._log.handlers[:]:
            h.flush()
            h.close()
            self._log.removeHandler(h)

    # ── Internal ───────────────────────────────────────────────────────────────

    def _flush_summary(self, mode: str):
        """Print one-line per-second summary to stderr."""
        if not self._rms_buf:
            return

        fps   = self._frames
        rms_a = _avg(self._rms_buf)

        bass  = self._band_bufs["bass"]
        b_avg = _avg(bass)
        b_min = min(bass) if bass else 0.0
        b_max = max(bass) if bass else 0.0

        ms_a  = _avg(self._ms_buf)
        ms_x  = max(self._ms_buf) if self._ms_buf else 0.0
        drops = self._drops

        drop_tag = f"  ⚠ {drops} DROP{'S' if drops != 1 else ''}" if drops else ""

        sys.stderr.write(
            f"\r[DBG {datetime.now().strftime('%H:%M:%S')}] "
            f"fps:{fps:2d}  rms:{rms_a:.4f}  "
            f"bass avg:{b_avg:.2f} min:{b_min:.2f} max:{b_max:.2f}  "
            f"frame avg:{ms_a:.1f}ms max:{ms_x:.1f}ms  "
            f"mode:{mode}{drop_tag}\n"
        )
        sys.stderr.flush()

        # Reset
        self._frames = 0
        self._drops  = 0
        self._rms_buf.clear()
        for b in _BAND_ORDER:
            self._band_bufs[b].clear()
        self._ms_buf.clear()


def _avg(lst):
    return sum(lst) / len(lst) if lst else 0.0
