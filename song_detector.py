"""YTMD song detection via REST API polling with sub-second interpolation."""

import threading
import time
import requests


class SongDetector:
    """Polls YTMD for current track info with interpolated timing."""

    def __init__(self, token, poll_interval=0.1):
        self.token = token
        self.poll_interval = poll_interval
        self._current = None
        self._lock = threading.Lock()
        self._running = False
        self._thread = None
        self._on_song_change = None
        self._on_seek = None

        # Interpolation state
        self._last_progress = 0.0
        self._last_poll_time = time.perf_counter()
        self._is_playing = False

    @property
    def current(self):
        with self._lock:
            return self._current

    def on_song_change(self, callback):
        """Register callback: callback(artist, title, duration_s)"""
        self._on_song_change = callback

    def on_seek(self, callback):
        """Register callback: callback(new_position_seconds)"""
        self._on_seek = callback

    def _poll(self):
        session = requests.Session()
        session.headers["Authorization"] = self.token
        last_id = None

        while self._running:
            try:
                resp = session.get(
                    "http://127.0.0.1:9863/api/v1/state", timeout=3
                )
                if resp.status_code != 200:
                    time.sleep(self.poll_interval)
                    continue

                data = resp.json()
                video = data.get("video", {})
                player = data.get("player", {})

                track_id = video.get("id")
                new_progress = float(player.get("videoProgress", 0))
                is_playing = player.get("trackState") == 1

                info = {
                    "artist": video.get("author", ""),
                    "title": video.get("title", ""),
                    "album": video.get("album", ""),
                    "duration": video.get("durationSeconds", 0),
                    "progress": new_progress,
                    "playing": is_playing,
                    "video_id": track_id,
                }

                with self._lock:
                    # Seek detection: compare actual vs expected
                    now = time.perf_counter()
                    if self._is_playing:
                        expected = self._last_progress + (now - self._last_poll_time)
                    else:
                        expected = self._last_progress

                    if abs(new_progress - expected) > 1.5:
                        if self._on_seek:
                            self._on_seek(new_progress)

                    self._last_progress = new_progress
                    self._last_poll_time = now
                    self._is_playing = is_playing
                    self._current = info

                if track_id != last_id:
                    last_id = track_id
                    with self._lock:
                        self._last_progress = new_progress
                        self._last_poll_time = time.perf_counter()
                    if self._on_song_change:
                        self._on_song_change(
                            info["artist"], info["title"], info["duration"]
                        )

            except requests.RequestException:
                pass

            time.sleep(self.poll_interval)

    def start(self):
        self._running = True
        self._thread = threading.Thread(target=self._poll, daemon=True)
        self._thread.start()
        print("Song detector started (YTMD polling @ 100ms)")

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=3)
        print("Song detector stopped")

    def get_progress(self):
        """Return interpolated playback position in seconds (float)."""
        with self._lock:
            if not self._is_playing:
                return self._last_progress
            now = time.perf_counter()
            dt = now - self._last_poll_time
            return self._last_progress + dt

    def is_playing(self):
        with self._lock:
            return self._is_playing


if __name__ == "__main__":
    import yaml

    with open("config.yaml") as f:
        config = yaml.safe_load(f)

    token = config["ytmd"]["token"]
    detector = SongDetector(token)

    def on_change(artist, title, duration):
        print(f"\n*** Song changed: {artist} - {title} ({duration}s) ***\n")

    def on_seek(pos):
        print(f"\n*** Seek detected: {pos:.1f}s ***\n")

    detector.on_song_change(on_change)
    detector.on_seek(on_seek)
    detector.start()

    try:
        while True:
            progress = detector.get_progress()
            info = detector.current
            if info:
                state = "PLAYING" if info["playing"] else "PAUSED"
                print(
                    f"\r[{state}] {info['artist']} - {info['title']} "
                    f"{int(progress)//60}:{int(progress)%60:02d}.{int(progress*10)%10}"
                    f"/{info['duration']}s",
                    end="", flush=True,
                )
            time.sleep(0.05)
    except KeyboardInterrupt:
        detector.stop()
