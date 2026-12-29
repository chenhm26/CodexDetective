"""Compact snapshots and framing for opt-in device sync."""

import struct
from typing import NamedTuple

HEADER = struct.Struct(">B32s12s8s")
REPLY = struct.Struct(">8sBH")
ENTRY = struct.Struct(">12sB")
MAX_BOX = 192


class Quota(NamedTuple):
    at: int
    short: float | None
    short_reset: int | None
    weekly: float | None
    week_reset: int | None
    balance: float | None


# A full record carries Unix seconds. A delta carries seconds since the agreed base.
FULL_HEADER = struct.Struct(">BI")
DELTA_HEADER = struct.Struct(">BH")
WIDTHS = (1, 2, 1, 3, 2)
FULL = (1 << len(WIDTHS)) - 1


def validate(item):
    if type(item.at) is not int or not 0 < item.at < 2**32:
        raise ValueError("invalid observation time")
    for used, reset in ((item.short, item.short_reset), (item.weekly, item.week_reset)):
        if used is None and reset is None:
            continue
        if type(used) not in (int, float) or not 0 <= used <= 100:
            raise ValueError("invalid usage percentage")
        if type(reset) is not int or reset <= item.at:
            raise ValueError("missing or expired reset")
    if item.balance is not None and (type(item.balance) not in (int, float)
                                     or not 0 <= item.balance <= 2**53):
        raise ValueError("invalid balance")


def encode(item, base=None):
    validate(item)
    if base is not None:
        if item.at < base.at:
            raise ValueError("older observation")
        if item[1:] == base[1:]:
            return b""
        if item.at - base.at > 65535:
            base = None
    mask = 0
    body = bytearray()
    for i, (value, width) in enumerate(zip(item[1:], WIDTHS)):
        if base and value == base[i+1]:
            continue
        mask |= 1 << i
        if i in (1, 3):
            # The remaining seconds of a five-hour or seven-day window fit in 2/3 bytes.
            seconds = value - item.at if value is not None else 0
            if seconds >= 1 << (8 * width):
                raise ValueError("reset outside the supported window")
            body.extend(seconds.to_bytes(width, "big"))
            continue
        missing = (1 << (8 * width)) - 1
        if value is None:
            body.extend(missing.to_bytes(width, "big"))
        elif value == int(value) and value < missing - 1:
            body.extend(int(value).to_bytes(width, "big"))
        else:
            # Preserve fractional readings and large balances without rounding.
            body.extend((missing - 1).to_bytes(width, "big"))
            body.extend(struct.pack(">d", value))
    if mask == FULL:
        return FULL_HEADER.pack(mask, item.at) + body
    return DELTA_HEADER.pack(mask, item.at - base.at) + body


def decode(payload, base=None):
    if not payload or not 0 < payload[0] <= FULL:
        raise ValueError("invalid quota mask")
    header = FULL_HEADER if payload[0] == FULL else DELTA_HEADER
    if len(payload) < header.size:
        raise ValueError("missing quota header")
    mask, at = header.unpack_from(payload)
    if mask != FULL:
        if base is None:
            raise ValueError("missing base")
        at += base.at
    elif base and at < base.at:
        raise ValueError("older observation")
    values = []
    pos = header.size
    for i, width in enumerate(WIDTHS):
        if not mask & (1 << i):
            values.append(base[i+1])
            continue
        if pos + width > len(payload):
            raise ValueError("truncated quota")
        value = int.from_bytes(payload[pos:pos+width], "big")
        pos += width
        missing = (1 << (8 * width)) - 1
        if i in (1, 3):
            value = at + value if value else None
        elif value == missing:
            value = None
        elif value == missing - 1:
            if pos + 8 > len(payload):
                raise ValueError("truncated decimal")
            value, = struct.unpack_from(">d", payload, pos)
            pos += 8
        values.append(value)
    if pos != len(payload):
        raise ValueError("trailing data")
    item = Quota(at, *values)
    validate(item)
    return item
