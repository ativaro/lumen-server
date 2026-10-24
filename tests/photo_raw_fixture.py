"""Tiny synthetic Bayer DNG; no personal camera files are required by edit tests."""
import struct


def dng(width=96, height=64):
    def short(*values):
        return struct.pack("<" + "H" * len(values), *values)

    def long(*values):
        return struct.pack("<" + "I" * len(values), *values)
    tags = {
        254: (4, 1, long(0)), 256: (4, 1, long(width)), 257: (4, 1, long(height)),
        258: (3, 1, short(16)), 259: (3, 1, short(1)), 262: (3, 1, short(32803)),
        273: (4, 1, long(0)), 277: (3, 1, short(1)), 278: (4, 1, long(height)),
        279: (4, 1, long(width * height * 2)), 284: (3, 1, short(1)),
        33421: (3, 2, short(2, 2)), 33422: (1, 4, bytes((0, 1, 1, 2))),
        50706: (1, 4, bytes((1, 4, 0, 0))), 50707: (1, 4, bytes((1, 1, 0, 0))),
        50708: (2, 15, b"LumenSynthetic\0"), 50711: (3, 1, short(1)),
        50714: (3, 1, short(0)), 50717: (4, 1, long(65535)),
        50721: (10, 9, b"".join(struct.pack("<ii", int(i % 4 == 0), 1) for i in range(9))),
        50728: (5, 3, b"".join(long(1, 1) for _ in range(3))),
        50778: (3, 1, short(21)), 50829: (4, 4, long(0, 0, height, width)),
    }
    offset = 8 + 2 + 12 * len(tags) + 4
    payload, entries = bytearray(), []
    for tag, (kind, count, data) in sorted(tags.items()):
        value = data.ljust(4, b"\0") if len(data) <= 4 else long(offset + len(payload))
        entries.append(struct.pack("<HHI", tag, kind, count) + value)
        if len(data) > 4:
            payload.extend(data)
            if len(payload) % 2:
                payload.append(0)
    entries[sorted(tags).index(273)] = struct.pack("<HHI", 273, 4, 1) + long(offset + len(payload))
    pixels = b"".join(short(1000 + (x * 500 + y * 30) % 60000) for y in range(height) for x in range(width))
    return b"II*\0" + long(8) + short(len(tags)) + b"".join(entries) + long(0) + payload + pixels
