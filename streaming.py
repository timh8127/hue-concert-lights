"""Hue Entertainment Streaming API via DTLS-PSK."""

import struct
import socket
import time
import subprocess
import requests


def build_packet(light_colors):
    """Build a HueStream binary packet.

    Args:
        light_colors: dict of {light_id (int): (R, G, B)} where R/G/B are 0-65535

    Returns:
        bytes: the complete packet
    """
    # Header (16 bytes)
    header = b"HueStream"       # 9 bytes
    header += struct.pack("BB", 0x01, 0x00)  # API version 1.0
    header += struct.pack("B", 0x00)          # sequence (unused)
    header += struct.pack("BB", 0x00, 0x00)   # reserved
    header += struct.pack("B", 0x00)          # color mode: RGB
    header += struct.pack("B", 0x00)          # reserved

    # Per-light data (9 bytes each)
    body = b""
    for light_id, (r, g, b) in light_colors.items():
        body += struct.pack("B", 0x00)                    # device type: light
        body += struct.pack(">H", int(light_id))          # light ID, big-endian
        body += struct.pack(">HHH", int(r), int(g), int(b))  # RGB, big-endian

    return header + body


def activate_streaming(bridge_ip, username, group_id):
    """Activate Entertainment streaming mode on the bridge."""
    url = f"http://{bridge_ip}/api/{username}/groups/{group_id}"
    resp = requests.put(url, json={"stream": {"active": True}}, timeout=5)
    print(f"Activate streaming: {resp.status_code} {resp.text[:100]}")
    return resp.ok


def deactivate_streaming(bridge_ip, username, group_id):
    """Deactivate Entertainment streaming mode on the bridge."""
    url = f"http://{bridge_ip}/api/{username}/groups/{group_id}"
    try:
        resp = requests.put(url, json={"stream": {"active": False}}, timeout=5)
        print(f"Deactivate streaming: {resp.status_code}")
    except requests.RequestException:
        pass


class HueStreamCffi:
    """DTLS-PSK connection using cryptography's cffi OpenSSL bindings + pyOpenSSL."""

    def __init__(self, bridge_ip, username, clientkey):
        self.bridge_ip = bridge_ip
        self.username = username
        self.clientkey_bytes = bytes.fromhex(clientkey)
        self.conn = None
        self.sock = None
        # Keep references to prevent GC of cffi callbacks
        self._psk_callback = None

    def connect(self):
        from OpenSSL import SSL
        from cryptography.hazmat.bindings.openssl import binding

        b = binding.Binding()
        lib = b.lib
        ffi = b.ffi

        # Create DTLS context via pyOpenSSL
        ctx = SSL.Context(SSL.DTLS_CLIENT_METHOD)

        # Set PSK cipher suites
        ctx.set_cipher_list(b"PSK-AES128-GCM-SHA256:PSK-AES256-GCM-SHA384")

        # Get the raw OpenSSL SSL_CTX pointer from pyOpenSSL context
        ctx_ptr = ffi.cast("SSL_CTX *", ctx._context)

        # Create PSK callback
        psk_identity = self.username.encode("utf-8")
        psk_key = self.clientkey_bytes

        @ffi.callback(
            "unsigned int(SSL *, const char *, char *, unsigned int, unsigned char *, unsigned int)"
        )
        def psk_client_callback(ssl, hint, identity, max_identity_len, psk, max_psk_len):
            # Copy identity
            id_bytes = psk_identity + b"\x00"
            if len(id_bytes) > max_identity_len:
                return 0
            ffi.memmove(identity, id_bytes, len(id_bytes))

            # Copy PSK
            if len(psk_key) > max_psk_len:
                return 0
            ffi.memmove(psk, psk_key, len(psk_key))

            return len(psk_key)

        # Store reference to prevent GC
        self._psk_callback = psk_client_callback

        # Set the callback on the context
        lib.SSL_CTX_set_psk_client_callback(ctx_ptr, psk_client_callback)

        # Create UDP socket and connect
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.connect((self.bridge_ip, 2100))
        self.sock.settimeout(5)

        # Wrap with pyOpenSSL DTLS connection
        self.conn = SSL.Connection(ctx, self.sock)
        self.conn.set_connect_state()

        # DTLS handshake with retransmission handling
        ssl_ptr = ffi.cast("SSL *", self.conn._ssl)
        for attempt in range(10):
            try:
                self.conn.do_handshake()
                break
            except SSL.WantReadError:
                lib.DTLSv1_handle_timeout(ssl_ptr)
                time.sleep(0.5)
        else:
            raise RuntimeError("DTLS handshake failed after 10 retries")

        print("DTLS-PSK connection established")

    def send(self, data):
        if self.conn:
            self.conn.send(data)

    def close(self):
        if self.conn:
            try:
                self.conn.shutdown()
            except Exception:
                pass
            self.conn = None
        if self.sock:
            self.sock.close()
            self.sock = None


class HueStreamSubprocess:
    """Fallback: DTLS-PSK via openssl s_client subprocess."""

    def __init__(self, bridge_ip, username, clientkey):
        self.bridge_ip = bridge_ip
        self.username = username
        self.clientkey = clientkey
        self.proc = None

    def connect(self):
        self.proc = subprocess.Popen(
            [
                "C:/Program Files/Git/mingw64/bin/openssl.exe",
                "s_client", "-dtls1_2",
                "-psk", self.clientkey,
                "-psk_identity", self.username,
                "-connect", f"{self.bridge_ip}:2100",
                "-quiet",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        # Give openssl time to handshake
        time.sleep(1)
        if self.proc.poll() is not None:
            raise RuntimeError("openssl s_client exited unexpectedly")
        print("DTLS-PSK connection established (subprocess)")

    def send(self, data):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            except BrokenPipeError:
                pass

    def close(self):
        if self.proc:
            try:
                self.proc.stdin.close()
                self.proc.terminate()
                self.proc.wait(timeout=2)
            except Exception:
                pass
            self.proc = None


class HueStream:
    """High-level wrapper: tries cffi DTLS, falls back to subprocess."""

    def __init__(self, bridge_ip, username, clientkey, group_id):
        self.bridge_ip = bridge_ip
        self.username = username
        self.clientkey = clientkey
        self.group_id = group_id
        self._transport = None

    def connect(self):
        # Activate streaming on the bridge
        activate_streaming(self.bridge_ip, self.username, self.group_id)
        time.sleep(0.5)

        # Try cffi DTLS first (native, faster)
        try:
            transport = HueStreamCffi(self.bridge_ip, self.username, self.clientkey)
            transport.connect()
            self._transport = transport
            return
        except Exception as e:
            print(f"cffi DTLS failed: {e}")
            print("Falling back to openssl subprocess...")

        transport = HueStreamSubprocess(self.bridge_ip, self.username, self.clientkey)
        transport.connect()
        self._transport = transport

    def send_colors(self, light_colors):
        """Send color update for all lights.

        Args:
            light_colors: dict of {light_id (int): (R, G, B)} where R/G/B are 0-65535
        """
        packet = build_packet(light_colors)
        self._transport.send(packet)

    def disconnect(self):
        if self._transport:
            self._transport.close()
            self._transport = None
        deactivate_streaming(self.bridge_ip, self.username, self.group_id)


if __name__ == "__main__":
    import yaml

    with open("config.yaml") as f:
        config = yaml.safe_load(f)

    bridge_ip = config["bridge"]["ip"]
    username = config["bridge"]["username"]
    clientkey = config["bridge"]["clientkey"]
    group_id = config["entertainment_group_id"]

    # Light IDs from mapping
    light_ids = [int(v) for v in config["mapping"].values() if v]

    print("=== Streaming Test ===\n")

    stream = HueStream(bridge_ip, username, clientkey, group_id)
    try:
        stream.connect()
        print(f"\nFlashing {len(light_ids)} lights through RGB colors...")

        # Cycle through colors
        colors_sequence = [
            ("Red", (65535, 0, 0)),
            ("Green", (0, 65535, 0)),
            ("Blue", (0, 0, 65535)),
            ("White", (65535, 65535, 65535)),
        ]

        for name, (r, g, b) in colors_sequence:
            print(f"  {name}...")
            light_colors = {lid: (r, g, b) for lid in light_ids}
            for _ in range(25):  # hold for 1 second at 25fps
                stream.send_colors(light_colors)
                time.sleep(1 / 25)

        print("\nDone! Disconnecting...")
    finally:
        stream.disconnect()
