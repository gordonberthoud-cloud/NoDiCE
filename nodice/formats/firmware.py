"""Load a firmware file for flashing, as chunks the flasher can write.

Accepts either a VBF (chunks come from the file) or a raw .bin (one chunk at a
user-supplied base address). The flasher only ever sees a list of
(write_offset, data_bytes) chunks, so both paths look the same downstream.
"""

from dataclasses import dataclass

from .vbf import parse_vbf


@dataclass
class FirmwareImage:
    chunks: list          # list of (write_offset, data_bytes)
    call: int = 0         # SBL entry point if this is a bootloader VBF
    source: str = ""      # "vbf" or "bin"

    @property
    def total_bytes(self):
        return sum(len(d) for _, d in self.chunks)


def load_firmware(path, base_address=0):
    """Load a .vbf or .bin file into a FirmwareImage.

    `base_address` is used only for raw .bin files (where to write them).
    """
    with open(path, "rb") as fh:
        raw = fh.read()

    lower = path.lower()
    looks_like_vbf = lower.endswith(".vbf") or raw[:64].lstrip()[:11] == b"vbf_version"
    if looks_like_vbf:
        vbf = parse_vbf(raw)
        return FirmwareImage(chunks=vbf.chunks, call=vbf.call, source="vbf")
    # Raw binary.
    return FirmwareImage(chunks=[(base_address, raw)], call=0, source="bin")
