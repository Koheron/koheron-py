"""In-memory serial ports shared by discovery and controller tests."""

from functools import cached_property

from koheron.controller import PySerialTransport, discovery


class SerialBuffer:
    def __init__(self, payload: bytes = b""):
        self.payload = bytearray(payload)
        self.writes = []
        self.flushed = 0

    def read(self, size):
        if not self.payload:
            return b""
        chunk = bytes(self.payload[:size])
        del self.payload[:size]
        return chunk

    def write(self, payload):
        self.writes.append(payload)

    def flush(self):
        self.flushed += 1


class QuerySerial(SerialBuffer):
    def __init__(self, replies):
        super().__init__()
        self.replies = replies
        self.sent_lines = []
        self.closed = False
        self.reset_input_count = 0
        self.reset_output_count = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()

    def close(self):
        self.closed = True

    def reset_input_buffer(self):
        self.reset_input_count += 1

    def reset_output_buffer(self):
        self.reset_output_count += 1

    @cached_property
    def transport(self):
        return PySerialTransport("test", serial_instance=self)

    def write(self, payload):
        super().write(payload)
        command = payload.decode("ascii").strip()
        self.sent_lines.append(command)
        reply = self.reply(command)
        if reply is None:
            return  # No response before the read timeout.
        if isinstance(reply, str):
            reply = reply.encode()
        if command.startswith("%"):
            self.payload.extend(reply)
        else:
            self.payload.extend(payload + reply + discovery.PROMPT)

    def reply(self, command):
        return self.replies.get(command, "")
