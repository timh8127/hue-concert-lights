"""MIDI input handler — Exquis MPE controller detection and message parsing.

Uses pygame.midi as the backend (Windows MMSystem, no C compiler needed).
Supports Note On/Off, Aftertouch, Pitch Bend, CC, and Exquis encoders/buttons.
"""

import threading
import time

# Suppress pygame welcome message
import os
os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
import pygame.midi


# Default Exquis encoder CC numbers (adjust in config if different)
DEFAULT_ENCODER_CCS = {
    "palette": 16,
    "brightness": 17,
    "smoothing": 18,
    "bpm": 19,
}

# Default Exquis button note numbers (channel 1, low octave)
DEFAULT_BUTTON_NOTES = {
    "blackout": 0,
    "strobe": 1,
    "beat_pulse": 2,
    "freeze": 3,
    "chase": 4,
    "rainbow": 5,
    "fft_blend": 6,
    "record": 7,
    "undo": 8,
    "save_quit": 9,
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


def find_exquis():
    """Auto-detect the Exquis MIDI input device. Returns device ID or None."""
    pygame.midi.init()
    count = pygame.midi.get_count()
    for i in range(count):
        interf, name, is_input, is_output, opened = pygame.midi.get_device_info(i)
        if is_input:
            name_str = name.decode("utf-8", errors="replace").lower()
            if "exquis" in name_str:
                pygame.midi.quit()
                return i
    pygame.midi.quit()
    return None


def find_first_midi_input():
    """Find the first available MIDI input device. Returns device ID or None."""
    pygame.midi.init()
    count = pygame.midi.get_count()
    for i in range(count):
        interf, name, is_input, is_output, opened = pygame.midi.get_device_info(i)
        if is_input:
            pygame.midi.quit()
            return i
    pygame.midi.quit()
    return None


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
    """Parse raw MIDI bytes into a MidiMessage.

    Args:
        status: status byte (includes message type + channel)
        data1: first data byte
        data2: second data byte
        timestamp: pygame timestamp in ms

    Returns:
        MidiMessage or None if unrecognized
    """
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
        # Pitch bend: 14-bit value, center = 8192
        pitch = (data2 << 7) | data1 - 8192
        return MidiMessage(type="pitchwheel", channel=channel,
                           pitch=pitch, timestamp=timestamp)

    return None


class MidiInput:
    """Threaded MIDI input reader for the Exquis controller.

    Callbacks:
        on_note_on(note, velocity, channel)
        on_note_off(note, velocity, channel)
        on_aftertouch(pressure, channel)
        on_polytouch(note, pressure, channel)
        on_pitchwheel(pitch, channel)      # pitch: -8192 to +8191
        on_control_change(control, value, channel)
        on_encoder(name, value)            # name: palette/brightness/smoothing/bpm
        on_button(name, pressed)           # name: blackout/strobe/etc, pressed: bool
    """

    def __init__(self, device_id=None, encoder_ccs=None, button_notes=None):
        """
        Args:
            device_id: pygame MIDI device ID, or None for auto-detect
            encoder_ccs: dict mapping encoder names to CC numbers
            button_notes: dict mapping button names to note numbers
        """
        self.device_id = device_id
        self.encoder_ccs = encoder_ccs or dict(DEFAULT_ENCODER_CCS)
        self.button_notes = button_notes or dict(DEFAULT_BUTTON_NOTES)

        # Reverse lookups
        self._cc_to_encoder = {v: k for k, v in self.encoder_ccs.items()}
        self._note_to_button = {v: k for k, v in self.button_notes.items()}

        # Callbacks
        self.on_note_on = None
        self.on_note_off = None
        self.on_aftertouch = None
        self.on_polytouch = None
        self.on_pitchwheel = None
        self.on_control_change = None
        self.on_encoder = None
        self.on_button = None

        self._running = False
        self._thread = None
        self._midi_input = None

    def start(self):
        """Open MIDI device and start reading in background thread."""
        pygame.midi.init()

        # Auto-detect if no device specified (search while init is active)
        if self.device_id is None:
            count = pygame.midi.get_count()
            # First pass: look for Exquis
            for i in range(count):
                interf, name, is_input, is_output, opened = pygame.midi.get_device_info(i)
                if is_input and b"exquis" in name.lower():
                    self.device_id = i
                    break
            # Second pass: any MIDI input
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
                events = self._midi_input.read(64)  # read up to 64 events
                for event in events:
                    data, timestamp = event
                    status, d1, d2, d3 = data
                    msg = parse_midi_event(status, d1, d2, timestamp)
                    if msg:
                        self._dispatch(msg)
            else:
                time.sleep(0.001)  # 1ms polling

    def _dispatch(self, msg):
        """Route a parsed MIDI message to the appropriate callback."""
        if msg.type == "note_on":
            # Check if it's a button
            if msg.note in self._note_to_button and msg.channel == 0:
                btn_name = self._note_to_button[msg.note]
                if self.on_button:
                    self.on_button(btn_name, True)
                return
            if self.on_note_on:
                self.on_note_on(msg.note, msg.velocity, msg.channel)

        elif msg.type == "note_off":
            # Check if it's a button release
            if msg.note in self._note_to_button and msg.channel == 0:
                btn_name = self._note_to_button[msg.note]
                if self.on_button:
                    self.on_button(btn_name, False)
                return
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
            # Check if it's an encoder
            if msg.control in self._cc_to_encoder:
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

    # Print everything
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
    midi.on_button = lambda name, pressed: print(
        f"  BUTTON    {name} {'PRESSED' if pressed else 'RELEASED'}")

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
