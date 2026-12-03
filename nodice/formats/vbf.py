"""Minimal VBF (Volvo Binary Format) parser.

A VBF file is a text header followed by a binary body:

    vbf_version = 2.6;
    header {
        ... key = value; ...
        call = 0x...;        (the SBL entry point, if present)
    }
    <binary body>

The binary body is a sequence of blocks, each:
    offset   : 4 bytes, big-endian
    length   : 4 bytes, big-endian
    data     : <length> bytes
    crc      : 2 bytes (vbf_version >= 2) or 1 byte (older)

This is a from-scratch parser (the old tool used Boost Spirit). It extracts
what flashing needs: the `call` address and the data chunks. It is UNVERIFIED
against real Volvo VBFs until we test with one of Gordon's files.
"""

import re
from dataclasses import dataclass, field


@dataclass
class VBF:
    version: float
    call: int  # SBL entry point (0 if absent)
    chunks: list  # list of (write_offset, data_bytes)
    header_text: str = ""
    header_fields: dict = field(default_factory=dict)


def _find_body_start(raw):
    """Return the byte index just after the top-level `header { ... }` block."""
    # Find 'header' then the matching brace for the first '{' after it.
    m = re.search(rb"header", raw)
    if not m:
        raise ValueError("VBF has no 'header' section")
    i = raw.find(b"{", m.end())
    if i < 0:
        raise ValueError("VBF header has no opening brace")
    depth = 0
    j = i
    while j < len(raw):
        c = raw[j : j + 1]
        if c == b"{":
            depth += 1
        elif c == b"}":
            depth -= 1
            if depth == 0:
                k = j + 1
                # Skip formatting whitespace between the header and the body.
                while k < len(raw) and raw[k] in (0x20, 0x09, 0x0A, 0x0D):
                    k += 1
                return k
        j += 1
    raise ValueError("VBF header braces never close")


def _parse_header_fields(header_text):
    fields = {}
    for key, val in re.findall(r"(\w+)\s*=\s*([^;{]+);", header_text):
        fields[key.strip()] = val.strip().strip('"')
    return fields


def _as_int(text):
    text = text.strip().strip('"')
    return int(text, 16) if text.lower().startswith("0x") else int(text, 10)


def parse_vbf(raw):
    """Parse VBF bytes. `raw` is bytes. Returns a VBF."""
    if isinstance(raw, str):
        raw = raw.encode("latin-1")
    body_start = _find_body_start(raw)
    header_text = raw[:body_start].decode("latin-1", errors="replace")
    fields = _parse_header_fields(header_text)

    version = 1.0
    m = re.search(r"vbf_version\s*=\s*([0-9.]+)", header_text)
    if m:
        version = float(m.group(1))

    call = 0
    for key in ("call", "jmp", "jsr"):
        if key in fields:
            try:
                call = _as_int(fields[key])
                break
            except ValueError:
                pass

    chunks = []
    i = body_start
    n = len(raw)
    crc_len = 2 if version >= 2 else 1
    while i + 8 <= n:
        write_offset = int.from_bytes(raw[i : i + 4], "big")
        length = int.from_bytes(raw[i + 4 : i + 8], "big")
        i += 8
        if length == 0 or i + length > n:
            break
        data = raw[i : i + length]
        i += length
        i += crc_len  # skip CRC (not verified yet)
        chunks.append((write_offset, data))

    return VBF(version=version, call=call, chunks=chunks,
               header_text=header_text, header_fields=fields)
