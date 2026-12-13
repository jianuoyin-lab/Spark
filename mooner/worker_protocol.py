"""Shared NDJSON protocol for Mooner helper processes (Spark / Douyin Live).

One JSON object per line. The wire encoding is pure ASCII (`ensure_ascii=True`)
so Windows code pages cannot corrupt Chinese text between the GUI process and a
child interpreter; consumers receive the original Unicode strings after
``json.loads``.

Protocol v1 (compatible with the historical Spark / Live wire format):

* worker -> host events: ``{"event": "<name>", ...fields}``
* host -> worker commands: ``{"command": "<name>", ...fields}``
* unknown, blank, oversized or non-object lines are skipped, never fatal.

This module only defines the transport. Spark and Live keep their own domain
handlers and command validation.
"""
from __future__ import annotations

import json

PROTOCOL_VERSION = 1
# A bounded line keeps a broken/hostile child from exhausting the GUI process.
MAX_MESSAGE_BYTES = 65536


class ProtocolError(ValueError):
    """Raised when a message cannot be encoded for the protocol stream."""


def encode_message(message: dict) -> bytes:
    """Encode one protocol message as an ASCII NDJSON line (with newline)."""
    if not isinstance(message, dict):
        raise ProtocolError('protocol message must be a JSON object')
    try:
        # Keep the historical default separators so both worker event streams stay
        # byte-compatible with earlier releases and their existing consumers.
        body = json.dumps(message, ensure_ascii=True)
    except (TypeError, ValueError) as exc:  # Non-serializable payload.
        raise ProtocolError(f'protocol message is not JSON serializable: {exc}') from exc
    encoded = body.encode('ascii')
    if len(encoded) > MAX_MESSAGE_BYTES:
        raise ProtocolError('protocol message is too large')
    return encoded + b'\n'


def emit_event(stream, event: str, **data) -> None:
    """Write one worker event to a text stream and flush it immediately."""
    if not isinstance(event, str) or not event:
        raise ProtocolError('protocol event name must be a non-empty string')
    emit_message(stream, {'event': event, **data})


def emit_message(stream, message: dict) -> None:
    """Write one already complete protocol message to a text stream."""
    stream.write(encode_message(message).decode('ascii'))
    stream.flush()


def decode_message(line: bytes | str) -> dict | None:
    """Decode one line; return ``None`` for blank, invalid or non-object input."""
    if isinstance(line, (bytes, bytearray)):
        try:
            text = bytes(line).decode('utf-8')
        except UnicodeDecodeError:
            return None
    elif isinstance(line, str):
        text = line
    else:
        return None
    text = text.strip()
    if not text or len(text) > MAX_MESSAGE_BYTES:
        return None
    try:
        value = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def decode_command(line: bytes | str) -> dict | None:
    """Decode a host->worker command; require a non-empty string ``command``."""
    message = decode_message(line)
    if message is None or not isinstance(message.get('command'), str) or not message['command']:
        return None
    return message


def is_cancel(message: dict) -> bool:
    return isinstance(message, dict) and message.get('command') == 'cancel'


class LineDecoder:
    """Incremental byte-stream decoder shared by the QProcess wrappers.

    Tolerates partial lines and split multi-byte UTF-8. When the pending buffer
    grows past the limit the buffer is dropped and ``overflowed`` is set so the
    owner can report a protocol error and stop the child instead of hanging.
    """

    def __init__(self, limit: int = MAX_MESSAGE_BYTES):
        self.limit = int(limit)
        self._buffer = b''
        self.overflowed = False

    def reset(self) -> None:
        self._buffer = b''
        self.overflowed = False

    @property
    def pending_bytes(self) -> int:
        return len(self._buffer)

    def feed(self, data: bytes | bytearray | memoryview) -> list[dict]:
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError('protocol decoder expects bytes')
        self._buffer += bytes(data)
        if len(self._buffer) > self.limit:
            self._buffer = b''
            self.overflowed = True
            return []
        messages: list[dict] = []
        while b'\n' in self._buffer:
            line, self._buffer = self._buffer.split(b'\n', 1)
            message = decode_message(line)
            if message is not None:
                messages.append(message)
        return messages
