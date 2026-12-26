"""Small loopback-only WSS subscriber. Runs on the existing monitor thread."""
import base64
import hashlib
import json
import os
import socket
import ssl
import time

TOPIC = "OnJsonApiEvent_lol-champ-select_v1_session"
SESSION = "/lol-champ-select/v1/session"
MAX_BYTES = 1024 * 1024


def parse_event(raw):
    value = json.loads(raw)
    if not isinstance(value, list) or len(value) != 3 or value[:2] != [8, TOPIC]:
        return None
    event = value[2]
    if not isinstance(event, dict) or event.get("uri") != SESSION:
        return None
    if event.get("eventType") == "Delete":
        return {}
    if event.get("eventType") in ("Create", "Update") and isinstance(event.get("data"), dict):
        return event["data"]
    return None


class Subscription:
    def __init__(self, port, token):
        self.buffer = bytearray()
        self.fragments = None
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # LCU self-signed cert, fixed loopback origin only
        with socket.create_connection(("127.0.0.1", port), timeout=.45) as raw:
            self.sock = ctx.wrap_socket(raw, server_hostname="127.0.0.1")
        try:
            self._upgrade(port, token)
            self._send(1, json.dumps([5, TOPIC]).encode())
        except Exception:
            self.close()
            raise

    def _upgrade(self, port, token):
        key = base64.b64encode(os.urandom(16)).decode()
        auth = base64.b64encode(f"riot:{token}".encode()).decode()
        request = (f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n"
                   f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                   f"Authorization: Basic {auth}\r\n\r\n")
        self.sock.sendall(request.encode())
        deadline = time.monotonic() + .6
        while b"\r\n\r\n" not in self.buffer:
            if time.monotonic() > deadline or len(self.buffer) > 16384:
                raise ValueError("Invalid upgrade")
            self._read()
        headers, _, self.buffer = self.buffer.partition(b"\r\n\r\n")
        lines = headers.decode("latin1").split("\r\n")
        fields = {k.lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:])}
        digest = hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        if (lines[0].split()[1:2] != ["101"] or fields.get("upgrade", "").lower() != "websocket"
                or fields.get("sec-websocket-accept") != base64.b64encode(digest).decode()):
            raise ValueError("WSS rejected")

    def _send(self, opcode, payload):
        mask = os.urandom(4)
        self.sock.sendall(bytes([128 | opcode, 128 | len(payload)]) + mask +
                          bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def _read(self):
        data = self.sock.recv(65536)
        if not data:
            raise ConnectionError("WSS closed")
        self.buffer.extend(data)

    def _frame(self):
        buf = self.buffer
        if len(buf) < 2:
            return None
        first, length = buf[:2]
        opcode, final = first & 15, first & 128
        if first & 112 or length & 128 or (opcode >= 8 and (not final or length > 125)):
            raise ValueError("Invalid frame")
        offset = 2 if length < 126 else 4 if length == 126 else 10
        if len(buf) < offset:
            return None
        if offset > 2:
            length = int.from_bytes(buf[2:offset], "big")
        if length > MAX_BYTES:
            raise ValueError("Oversize frame")
        if len(buf) < offset + length:
            return None
        payload = buf[offset:offset+length]
        del buf[:offset+length]
        return opcode, final, payload

    def receive(self, timeout):
        deadline = time.monotonic() + timeout
        while (remaining := deadline - time.monotonic()) > 0:
            frame = self._frame()
            if frame is None:
                self.sock.settimeout(remaining)
                try:
                    self._read()
                except TimeoutError:
                    return None
                continue
            opcode, final, data = frame
            if opcode == 8:
                raise ConnectionError("WSS closed")
            if opcode == 9:
                self._send(10, data)
            elif opcode == 10:
                continue
            elif opcode in (0, 1) and (opcode == 1) == (self.fragments is None):
                if opcode == 1:
                    self.fragments = bytearray()
                self.fragments.extend(data)
                if len(self.fragments) > MAX_BYTES:
                    raise ValueError("Oversize event")
                if final:
                    raw, self.fragments = self.fragments, None
                    return parse_event(raw)
            else:
                raise ValueError("Unexpected opcode")

    def close(self):
        self.sock.close()
