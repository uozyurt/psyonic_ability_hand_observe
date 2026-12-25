"""Bounded PPP framing; a delimiter always clears partial/escaped state."""


class FrameDecoder:
    def __init__(self, maximum=512):
        self.maximum = maximum
        self.buffer = bytearray()
        self.escaped = False
        self.started = False
        self.dropped = 0

    def unstuff_byte(self, byte):
        if byte == 0x7E:
            frame = (
                bytes(self.buffer)
                if self.started and self.buffer and not self.escaped
                else None
            )
            if self.escaped:
                self.dropped += 1
            self.buffer.clear()
            self.escaped = False
            self.started = True
            return frame
        if not self.started:
            return None
        if self.escaped:
            self.buffer.append(byte ^ 0x20)
            self.escaped = False
        elif byte == 0x7D:
            self.escaped = True
        else:
            self.buffer.append(byte)
        if len(self.buffer) > self.maximum:
            self.buffer.clear()
            self.escaped = False
            self.started = False
            self.dropped += 1
        return None
