"""VAG (TP2.0 / KWP) flash helpers: Bosch and LZSS (de)compression, and the
hook that prepares a firmware image before the download.

The old VolvoTools packed an ECU's flash data with one of two schemes, chosen
per ECU (``CompressionType`` in its config): a simple Bosch RLE scheme or an
LZSS scheme. Both are reimplemented here from the format alone (not copied from
the old C++), with round-trip tests. A real VAG flash also needs the ECU's
internal (map/program) checksums corrected; that part is NOT built -- see
``prepare_chunks`` and the note there -- so the VAG flash stays refused.

NOTHING here has been run on a car.
"""

__all__ = [
    "bosch_compress", "bosch_decompress",
    "lzss_compress", "lzss_decompress",
    "prepare_chunks",
]

# -- Bosch RLE --------------------------------------------------------------
# Layout: header 1A 01, then blocks, then a trailer. A block starts with a
# 2-byte big-endian command. If bit 0x4000 is set it is an RLE run: the low 14
# bits are the count, followed by one value byte. Otherwise the command is a
# raw-run length, followed by that many literal bytes. The trailer is
# C0 00 <sum>>16 <sum>>8 <sum>, where sum is the 32-bit total of the input bytes
# (its top byte is dropped, matching the old writer).
_BOSCH_HEADER = bytes((0x1A, 0x01))
_RLE_FLAG = 0x4000
_MAX_RUN = 0x3FFF
_RLE_THRESHOLD = 5
_SAFE_RAW = 0x3FF0
_CHECKSUM_MARKER = 0xC0


def _run_length(data, pos):
    value = data[pos]
    n = 1
    while pos + n < len(data) and data[pos + n] == value and n < _MAX_RUN:
        n += 1
    return n


def bosch_compress(data):
    """Compress `data` (bytes) with the Bosch RLE scheme. Reimplemented from the
    format; `bosch_decompress(bosch_compress(x)) == x` for any bytes x."""
    data = bytes(data)
    out = bytearray(_BOSCH_HEADER)
    raw_start = i = 0

    def flush_raw(end):
        nonlocal raw_start
        length = end - raw_start
        while length > 0:
            take = min(length, _MAX_RUN)
            out.append((take >> 8) & 0xFF)
            out.append(take & 0xFF)
            out.extend(data[raw_start:raw_start + take])
            raw_start += take
            length -= take

    while i < len(data):
        if i - raw_start >= _SAFE_RAW:
            flush_raw(i)
        run = _run_length(data, i)
        if run >= _RLE_THRESHOLD:
            flush_raw(i)
            out.append(((_RLE_FLAG | run) >> 8) & 0xFF)
            out.append((_RLE_FLAG | run) & 0xFF)
            out.append(data[i])
            i += run
            raw_start = i
        else:
            i += 1
    flush_raw(i)

    total = sum(data) & 0xFFFFFF
    out.append(_CHECKSUM_MARKER)
    out.append(0x00)
    out.extend(total.to_bytes(3, "big"))
    return bytes(out)


def bosch_decompress(data):
    """Reverse bosch_compress. Raises ValueError on a bad header/trailer."""
    data = bytes(data)
    if len(data) < 7 or data[:2] != _BOSCH_HEADER:
        raise ValueError("not a Bosch-compressed block")
    out = bytearray()
    i, end = 2, len(data) - 5                 # the last 5 bytes are the trailer
    while i < end:
        command = (data[i] << 8) | data[i + 1]
        i += 2
        if command & _RLE_FLAG:
            count = command & _MAX_RUN
            out.extend(bytes([data[i]]) * count)
            i += 1
        else:
            out.extend(data[i:i + command])
            i += command
    stored = int.from_bytes(data[-3:], "big")
    if data[-5] != _CHECKSUM_MARKER or stored != (sum(out) & 0xFFFFFF):
        raise ValueError("Bosch trailer checksum does not match")
    return bytes(out)


# -- LZSS -------------------------------------------------------------------
# Layout: a 2-byte big-endian flag-byte count, then that many flag bytes, then
# the token stream. Each flag bit (MSB first) says whether the next item is a
# 2-byte back-reference (bit set) or one literal byte (bit clear). A reference
# token is ((offset-1) << 4) | (length-3), offset up to 4096, length 3..18.
_LZSS_WINDOW = 4096
_LZSS_LOOKAHEAD = 18
_LZSS_MIN_MATCH = 3


def _lzss_find_match(data, pos):
    start = max(0, pos - _LZSS_WINDOW)
    best_off = best_len = 0
    for i in range(start, pos):
        length = 0
        while (length < _LZSS_LOOKAHEAD and pos + length < len(data)
               and data[i + length] == data[pos + length]):
            length += 1
        if length > best_len:
            best_off, best_len = pos - i, length
    return best_off, best_len


def lzss_compress(data):
    """Compress `data` with the LZSS scheme. Reimplemented from the format;
    `lzss_decompress(lzss_compress(x)) == x` for any bytes x."""
    data = bytes(data)
    body = bytearray()
    flags = bytearray()
    flag = 0
    bit = 0
    pos = 0
    while pos < len(data):
        off, length = _lzss_find_match(data, pos)
        if length >= _LZSS_MIN_MATCH and off <= _LZSS_WINDOW:
            flag |= 1 << (7 - bit)
            token = ((off - 1) << 4) | (length - _LZSS_MIN_MATCH)
            body.append((token >> 8) & 0xFF)
            body.append(token & 0xFF)
            pos += length
        else:
            body.append(data[pos])
            pos += 1
        bit = (bit + 1) % 8
        if bit == 0:
            flags.append(flag)
            flag = 0
    if bit != 0:
        flags.append(flag)
    return len(flags).to_bytes(2, "big") + bytes(flags) + bytes(body)


def lzss_decompress(data):
    """Reverse lzss_compress."""
    data = bytes(data)
    if len(data) < 2:
        raise ValueError("not an LZSS block")
    flag_bytes = (data[0] << 8) | data[1]
    if len(data) < 2 + flag_bytes:
        raise ValueError("LZSS flag table is truncated")
    flags = data[2:2 + flag_bytes]
    out = bytearray()
    pos = 2 + flag_bytes
    flag_idx = bit = 0
    while pos < len(data) and flag_idx < len(flags):
        if flags[flag_idx] & (1 << (7 - bit)):
            token = (data[pos] << 8) | data[pos + 1]
            offset = (token >> 4) + 1
            length = (token & 0x0F) + _LZSS_MIN_MATCH
            copy = len(out) - offset
            for k in range(length):
                out.append(out[copy + (k % offset)])
            pos += 2
        else:
            out.append(data[pos])
            pos += 1
        bit = (bit + 1) % 8
        if bit == 0:
            flag_idx += 1
    return bytes(out)


# -- flash preparation ------------------------------------------------------
def prepare_chunks(chunks, on_status=lambda _m: None):
    """Return `(chunks, notes)` ready for the VAG download.

    The (de)compression above packs/unpacks an image to the ECU's stored format
    offline; the old tool transferred the already-packed VBF data as-is, so a
    VBF the user supplies needs no packing here. What a raw tuned image still
    needs is the ECU's INTERNAL (map/program) checksums corrected -- the piece
    WinOLS does. That checksum is NOT built: it is the ECU's own routine and
    isn't safely derivable from a handful of sample reads (it needs the ECU's
    checksum code, read out with Ghidra, or WinOLS's definitions). So nothing is
    changed here and the flash stays refused until that exists and is checked.
    """
    return list(chunks), [
        "VAG: the image is sent as-is. Its internal checksums are NOT corrected "
        "yet (the ECU's own routine), so this flash stays refused until that is "
        "built and checked."
    ]
