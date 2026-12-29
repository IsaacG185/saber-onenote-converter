"""A minimal read-only BSON decoder covering the types Saber writes."""

import struct


class BsonError(ValueError):
    pass


_double = struct.Struct("<d").unpack_from
_int32 = struct.Struct("<i").unpack_from
_int64 = struct.Struct("<q").unpack_from


def loads(data):
    try:
        value, end = _document(data, 0, False, 0)
    except (struct.error, IndexError, UnicodeDecodeError) as e:
        raise BsonError(f"corrupt BSON: {e}") from e
    return value


def _document(data, pos, is_array, depth):
    if depth > 100:
        raise BsonError("BSON is nested too deeply")
    size = _int32(data, pos)[0]
    end = pos + size
    if size < 5 or end > len(data):
        raise BsonError("BSON document is truncated")
    pos += 4
    out = [] if is_array else {}
    while True:
        kind = data[pos]
        pos += 1
        if kind == 0:
            if pos != end:
                raise BsonError("BSON document has the wrong length")
            return out, end
        name_end = data.index(b"\0", pos, end)
        name = data[pos:name_end]
        pos = name_end + 1
        if kind == 0x01:
            value, pos = _double(data, pos)[0], pos + 8
        elif kind == 0x02:
            length = _int32(data, pos)[0]
            if length < 1 or pos + 4 + length > end:
                raise BsonError("BSON string is truncated")
            value = data[pos + 4 : pos + 3 + length].decode("utf-8")
            pos += 4 + length
        elif kind in (0x03, 0x04):
            value, pos = _document(data, pos, kind == 0x04, depth + 1)
        elif kind == 0x05:
            length = _int32(data, pos)[0]
            if length < 0 or pos + 5 + length > end:
                raise BsonError("BSON binary is truncated")
            value = data[pos + 5 : pos + 5 + length]
            pos += 5 + length
        elif kind == 0x08:
            value, pos = data[pos] != 0, pos + 1
        elif kind in (0x06, 0x0A):
            value = None
        elif kind == 0x10:
            value, pos = _int32(data, pos)[0], pos + 4
        elif kind in (0x09, 0x11, 0x12):
            value, pos = _int64(data, pos)[0], pos + 8
        else:
            raise BsonError(f"unsupported BSON type 0x{kind:02x}")
        if is_array:
            out.append(value)
        else:
            out[name.decode("utf-8")] = value


# --- writing ---------------------------------------------------------------------


def dumps(document):
    return _encode(document)[1]


def _encode(value):
    # Saber's fields are strictly typed, so int and float must stay distinct.
    if value is None:
        return 0x0A, b""
    if isinstance(value, bool):
        return 0x08, b"\x01" if value else b"\x00"
    if isinstance(value, float):
        return 0x01, struct.pack("<d", value)
    if isinstance(value, int):
        if -(2**31) <= value < 2**31:
            return 0x10, struct.pack("<i", value)
        return 0x12, struct.pack("<q", value)
    if isinstance(value, str):
        data = value.encode("utf-8", "replace") + b"\0"
        return 0x02, struct.pack("<i", len(data)) + data
    if isinstance(value, bytes):
        return 0x05, struct.pack("<i", len(value)) + b"\0" + value
    if isinstance(value, (list, tuple)):
        kind, items = 0x04, enumerate(value)
    elif isinstance(value, dict):
        kind, items = 0x03, value.items()
    else:
        raise TypeError(f"cannot store {type(value).__name__} in BSON")
    body = bytearray()
    for key, item in items:
        code, data = _encode(item)
        body.append(code)
        body += str(key).encode("utf-8") + b"\0" + data
    return kind, struct.pack("<i", len(body) + 5) + bytes(body) + b"\0"
