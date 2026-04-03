"""MIDI input handler — Exquis MPE controller detection and message parsing.

Uses pygame.midi as the backend (Windows MMSystem, no C compiler needed).

The Exquis sends:
  - Hex grid: Note On/Off on MPE channels 1-10 (rotating), notes ~34-55
    Each note includes: velocity, channel aftertouch (pressure),
    pitch bend (X-axis slide), CC74 (Y-axis slide)
  - 4 rotary encoders: CC 41-44 on channel 0
  - No dedicated buttons — all input is from the hex grid or encoders
"""

import threading
import time

# Suppress pygame welcome message
import os
os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
import pygame.midi


# Exquis encoder CC numbers on channel 0
DEFAULT_ENCODER_CCS = {
    "palette": 41,      # leftmost encoder
    "brightness": 42,   # second encoder
    "effect": 43,       # third encoder
    "bpm": 44,          # rightmost encoder
}


def list_midi_devices():
    """List all available MIDI devices."""
    pygame.midi.init()
    count = pygame.midi.get_count()
    print(f"\nMIDI devices ({count}):")
    inputs = []
    for i in range(count):
        interf, name, is_input, is_output, opened = pygame.midi.get_device_info(i)
        direction = "IN" if is_input else "OUT"
        status = " [OPEN]" if opened else ""
        name_str = name.decode("utf-8", errors="replace")
        print(f"  [{i}] {direction} {name_str}{status}")
        if is_input:
            inputs.append((i, name_str))
    pygame.midi.quit()
    return inputs


class MidiMessage:
    """Parsed MIDI message with type-specific fields."""

    __slots__ = ["type", "channel", "note", "velocity", "pressure",
                 "control", "value", "pitch", "timestamp"]

    def __init__(self, **kwargs):
        for slot in self.__slots__:
            setattr(self, slot, kwargs.get(slot))

    def __repr__(self):
        fields = {s: getattr(self, s) for s in self.__slots__
                  if getattr(self, s) is not None}
        return f"MidiMessage({fields})"


def parse_midi_event(status, data1, data2, timestamp):
    """Parse raw MIDI bytes into a MidiMessage."""
    msg_type = status & 0xF0
    channel = status & 0x0F

    if msg_type == 0x90 and data2 > 0:
        return MidiMessage(type="note_on", channel=channel,
                           note=data1, velocity=data2, timestamp=timestamp)
    elif msg_type == 0x80 or (msg_type == 0x90 and data2 == 0):
        return MidiMessage(type="note_off", channel=channel,
                           note=data1, velocity=data2, timestamp=timestamp)
    elif msg_type == 0xA0:
        return MidiMessage(type="polytouch", channel=channel,
                           note=data1, pressure=data2, timestamp=timestamp)
    elif msg_type == 0xD0:
        return MidiMessage(type="aftertouch", channel=channel,
                           pressure=data1, timestamp=timestamp)
    elif msg_type == 0xB0:
        return MidiMessage(type="control_change", channel=channel,
                           control=data1, value=data2, timestamp=timestamp)
    elif msg_type == 0xE0:
        pitch = ((data2 << 7) | data1) - 8192
        return MidiMessage(type="pitchwheel", channel=channel,
                           pitch=pitch, timestamp=timestamp)

    return None


class MidiInput:
    """Threaded MIDI input reader for the Exquis controller.

    The Exquis is a pure MPE controller with no dedicated buttons.
    All musical input comes from the hex grid (notes on channels 1-10).
    Four rotary encoders send CC 41-44 on channel 0.

    Callbacks:
        on_note_on(note, velocity, channel)
        on_note_off(note, velocity, channel)
        on_aftertouch(pressure, channel)
        on_polytouch(note, pressure, channel)
        on_pitchwheel(pitch, channel)      # pitch: -8192 to +8191
        on_control_change(control, value, channel)
        on_encoder(name, value)            # name: palette/brightness/effect/bpm
    """

    def __init__(self, device_id=None, encoder_ccs=None):
        self.device_id = device_id
        self.encoder_ccs = encoder_ccs or dict(DEFAULT_ENCODER_CCS)
        self._cc_to_encoder = {v: k for k, v in self.encoder_ccs.items()}

        # Callbacks
        self.on_note_on = None
        self.on_note_off = None
        self.on_aftertouch = None
        self.on_polytouch = None
        self.on_pitchwheel = None
        self.on_control_change = None
        self.on_encoder = None

        self._running = False
        self._thread = None
        self._midi_input = None

    def start(self):
        """Open MIDI device and start reading in background thread."""
        pygame.midi.init()

        # Auto-detect if no device specified
        if self.device_id is None:
            count = pygame.midi.get_count()
            for i in range(count):
                interf, name, is_input, is_output, opened = pygame.midi.get_device_info(i)
                if is_input and b"exquis" in name.lower():
                    self.device_id = i
                    break
            if self.device_id is None:
                for i in range(count):
                    interf, name, is_input, is_output, opened = pygame.midi.get_device_info(i)
                    if is_input:
                        self.device_id = i
                        break
        if self.device_id is None:
            print("[midi] No MIDI input device found")
            pygame.midi.quit()
            return False

        interf, name, is_input, is_output, opened = pygame.midi.get_device_info(
            self.device_id
        )
        device_name = name.decode("utf-8", errors="replace")
        print(f"[midi] Opening: {device_name} (device {self.device_id})")

        try:
            self._midi_input = pygame.midi.Input(self.device_id)
        except pygame.midi.MidiException as e:
            print(f"[midi] Failed to open device: {e}")
            return False

        self._running = True
        self._thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._thread.start()
        print(f"[midi] Listening on: {device_name}")
        return True

    def stop(self):
        """Stop reading MIDI and close device."""
        self._running = False
        if self._thread:
            self._thread.join(timeout=2)
            self._thread = None
        if self._midi_input:
            self._midi_input.close()
            self._midi_input = None
        pygame.midi.quit()
        print("[midi] Stopped")

    def _poll_loop(self):
        """Background thread: poll MIDI input at ~1ms resolution."""
        while self._running:
            if self._midi_input and self._midi_input.poll():
                events = self._midi_input.read(64)
                for event in events:
                    data, timestamp = event
                    status, d1, d2, d3 = data
                    msg = parse_midi_event(status, d1, d2, timestamp)
                    if msg:
                        self._dispatch(msg)
            else:
                time.sleep(0.001)

    def _dispatch(self, msg):
        """Route a parsed MIDI message to the appropriate callback."""
        if msg.type == "note_on":
            if self.on_note_on:
                self.on_note_on(msg.note, msg.velocity, msg.channel)

        elif msg.type == "note_off":
            if self.on_note_off:
                self.on_note_off(msg.note, msg.velocity, msg.channel)

        elif msg.type == "aftertouch":
            if self.on_aftertouch:
                self.on_aftertouch(msg.pressure, msg.channel)

        elif msg.type == "polytouch":
            if self.on_polytouch:
                self.on_polytouch(msg.note, msg.pressure, msg.channel)

        elif msg.type == "pitchwheel":
            if self.on_pitchwheel:
                self.on_pitchwheel(msg.pitch, msg.channel)

        elif msg.type == "control_change":
            # Encoders are CC 41-44 on channel 0
            if msg.channel == 0 and msg.control in self._cc_to_encoder:
                enc_name = self._cc_to_encoder[msg.control]
                if self.on_encoder:
                    self.on_encoder(enc_name, msg.value)
                return
            if self.on_control_change:
                self.on_control_change(msg.control, msg.value, msg.channel)


if __name__ == "__main__":
    """Debug mode: print all incoming MIDI messages."""
    print("=== MIDI Input Debug ===\n")

    inputs = list_midi_devices()
    if not inputs:
        print("\nNo MIDI input devices found. Plug in your controller and retry.")
        exit(1)

    midi = MidiInput()

    midi.on_note_on = lambda n, v, ch: print(
        f"  NOTE ON   ch={ch:2d}  note={n:3d}  vel={v:3d}")
    midi.on_note_off = lambda n, v, ch: print(
        f"  NOTE OFF  ch={ch:2d}  note={n:3d}  vel={v:3d}")
    midi.on_aftertouch = lambda p, ch: print(
        f"  AFTERTOUCH ch={ch:2d}  pressure={p:3d}")
    midi.on_polytouch = lambda n, p, ch: print(
        f"  POLY AT   ch={ch:2d}  note={n:3d}  pressure={p:3d}")
    midi.on_pitchwheel = lambda p, ch: print(
        f"  PITCH     ch={ch:2d}  value={p:+6d}")
    midi.on_control_change = lambda c, v, ch: print(
        f"  CC        ch={ch:2d}  cc={c:3d}  value={v:3d}")
    midi.on_encoder = lambda name, v: print(
        f"  ENCODER   {name}={v}")

    if not midi.start():
        print("Failed to start MIDI input.")
        exit(1)

    print("\nPlaying... press Ctrl+C to stop.\n")
    try:
        while True:
            time.sleep(0.1)
    except KeyboardInterrupt:
        pass
    finally:
        midi.stop()
