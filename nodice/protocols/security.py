"""Security-access key derivation for the non-P1 platforms.

Two mechanisms, matching what the old VolvoTools did (reimplemented from the
algorithms, not copied):

* Volvo UDS (P3, SPA, the *_UDS platforms): request a 3-byte seed, then compute
  the key from a known fixed hash and a 5-byte PIN (the per-car secret). See
  `volvo_uds_key`.

* VAG (VW/Audi group): the ECU answers with a seed and expects a key computed by
  running the ECU's own little "SA2" challenge program over that seed. The SA2
  bytecode ships inside the ECU's software/flash file. See `sa2_key`.

None of this has run on a car. The platforms that use it are flagged NEVER
TESTED, and flashing those ECUs needs more than the key (see the flasher).
"""

MASK32 = 0xFFFFFFFF


# ---------------------------------------------------------------------------
# VAG "SA2" seed->key: a tiny stack machine run over the seed.
# ---------------------------------------------------------------------------
# Opcodes (one byte, some with operands):
#   0x81 RSL   rotate the 32-bit register left  (top bit -> carry and bit 0)
#   0x82 RSR   rotate the register right        (bit 0 -> carry and top bit)
#   0x93 ADD   register += next 4 bytes (big-endian); carry = overflow
#   0x84 SUB   register -= next 4 bytes;           carry = borrow
#   0x87 XOR   register ^= next 4 bytes;           carry = 0
#   0x68 LOOP  push (count = next byte, body start) onto the loop stack
#   0x49 NEXT  if loop count <= 1 pop, else decrement and jump to body start
#   0x4A BCC   branch by the next byte's offset if carry is clear
#   0x6B BRA   branch by the next byte's offset unconditionally
#   0x4C READY stop; the register holds the key

class SA2Error(Exception):
    pass


def sa2_key(program, seed):
    """Run an SA2 challenge `program` (bytes) over a 32-bit `seed`; return the
    32-bit key. Raises SA2Error on a bad opcode or a program that won't stop."""
    prog = list(bytes(program))
    reg = seed & MASK32
    pc = 0
    carry = 0
    loops = []                      # [count, body_start_pc]

    def op4(i):
        return (prog[i] << 24) | (prog[i + 1] << 16) | (prog[i + 2] << 8) | prog[i + 3]

    for _ in range(1_000_000):
        if pc < 0 or pc >= len(prog):
            raise SA2Error(f"SA2 ran off the end of the program (pc={pc})")
        op = prog[pc]
        if op == 0x81:                          # RSL
            top = reg & 0x80000000
            reg = (reg << 1) & MASK32
            if top:
                reg |= 1
            carry = 1 if top else 0
            pc += 1
        elif op == 0x82:                        # RSR
            bit = reg & 1
            reg >>= 1
            if bit:
                reg |= 0x80000000
            carry = bit
            pc += 1
        elif op == 0x93:                        # ADD
            val = op4(pc + 1)
            old = reg
            reg = (reg + val) & MASK32
            carry = 1 if reg < old else 0
            pc += 5
        elif op == 0x84:                        # SUB
            val = op4(pc + 1)
            carry = 1 if reg < val else 0
            reg = (reg - val) & MASK32
            pc += 5
        elif op == 0x87:                        # XOR
            reg = (reg ^ op4(pc + 1)) & MASK32
            carry = 0
            pc += 5
        elif op == 0x68:                        # LOOP
            count = prog[pc + 1]
            pc += 2
            loops.append([count, pc])
        elif op == 0x49:                        # NEXT
            if not loops:
                raise SA2Error("SA2 NEXT without a matching LOOP")
            top = loops[-1]
            if top[0] <= 1:
                loops.pop()
                pc += 1
            else:
                top[0] -= 1
                pc = top[1]
        elif op == 0x4A:                        # BCC (branch if carry clear)
            off = prog[pc + 1]
            pc += 2 if carry else 2 + off
        elif op == 0x6B:                        # BRA
            pc += 2 + prog[pc + 1]
        elif op == 0x4C:                        # READY
            return reg
        else:
            raise SA2Error(f"SA2 illegal opcode 0x{op:02X} at pc={pc}")
    raise SA2Error("SA2 program did not finish (looping?)")


def sa2_key_bytes(program, seed_bytes):
    """Convenience: seed as big-endian bytes -> key as 4 big-endian bytes."""
    seed = int.from_bytes(bytes(seed_bytes), "big")
    return sa2_key(program, seed).to_bytes(4, "big")


# ---------------------------------------------------------------------------
# Volvo UDS seed->key: a fixed 32-round hash keyed by a 5-byte PIN.
# ---------------------------------------------------------------------------

def _volvo_round(hash_, value):
    for _ in range(32):
        bit = (hash_ ^ value) & 1
        value >>= 1
        hash_ >>= 1
        if bit:
            hash_ = (hash_ | 0x800000) ^ 0x109028
    return hash_


def volvo_uds_key(pin, seed):
    """Compute the Volvo UDS security key. `pin` is 5 bytes (the per-car
    secret), `seed` is the 3 seed bytes from the ECU. Returns 3 key bytes."""
    pin = bytes(pin)
    seed = bytes(seed)
    if len(pin) != 5 or len(seed) != 3:
        raise ValueError("Volvo UDS needs a 5-byte PIN and a 3-byte seed")
    high = (pin[4] << 24) | (pin[3] << 16) | (pin[2] << 8) | pin[1]
    low = (pin[0] << 24) | (seed[2] << 16) | (seed[1] << 8) | seed[0]
    h = 0xC541A9
    h = _volvo_round(h, low)
    h = _volvo_round(h, high)
    result = (((h & 0xF00000) >> 12) | (h & 0xF000) | ((16 * h) & 0xFF)
              | ((h & 0xFF0) << 12) | ((h & 0xF0000) >> 16)) & MASK32
    # The reply key is 3 bytes on Volvo UDS (low 24 bits of the shuffle).
    return (result & 0xFFFFFF).to_bytes(3, "big")


def vag_kwp_fixed_key(seed):
    """VAG (VW/Audi, TP2.0/KWP2000) default seed->key, matching the old
    VolvoTools' `generateKeyCommon` exactly (reimplemented from the algorithm,
    not copied).

    The old tool's KWP flasher authorised with this fixed algorithm, NOT with a
    PIN and NOT with the ECU's SA2 program: 5 rounds of "rotate the 32-bit seed
    left by one; if the bit that rotated out of the top was set, XOR with
    0x5FBD5DBD". `seed` is the 4 seed bytes the ECU returns (big-endian); the
    result is 4 key bytes (big-endian), as the old tool sent them.

    SA2 (sa2_key) stays available for ECUs that use it; this is the default that
    reproduces what the old tool did on a VAG car. NEVER TESTED here on a car.
    """
    seed = bytes(seed)
    s = int.from_bytes(seed.rjust(4, b"\x00")[-4:], "big") & MASK32
    for _ in range(5):
        top = s & 0x80000000
        s = ((s << 1) | (s >> 31)) & MASK32
        if top:
            s ^= 0x5FBD5DBD
    return (s & MASK32).to_bytes(4, "big")


def pin_to_bytes(pin):
    """A PIN given as an int or hex/decimal string -> 5 bytes (big-endian)."""
    if isinstance(pin, (bytes, bytearray)):
        return bytes(pin).rjust(5, b"\x00")[-5:]
    if isinstance(pin, str):
        pin = pin.strip()
        value = int(pin, 16) if pin.lower().startswith("0x") else int(pin)
    else:
        value = int(pin)
    return value.to_bytes(5, "big")


# ---------------------------------------------------------------------------
# Picking the right seed->key for a platform's security unlock.
# ---------------------------------------------------------------------------

def build_key_fn(protocol, pin=None, sa2_program=None):
    """Return a `key_fn(seed_bytes) -> key_bytes` for a platform's security
    access, or None if the secret it needs hasn't been supplied.

    * Volvo UDS needs the car's 5-byte PIN.
    * VAG (tp20/kwp): if an SA2 challenge program is supplied (from the ECU's
      software file), use it; otherwise fall back to the old tool's fixed
      `generateKeyCommon` algorithm, which is what the old VolvoTools KWP flash
      actually used -- so a VAG flash gets a key the same way the old tool did,
      with no extra input, and SA2 is still there for ECUs that need it.
    """
    if protocol == "uds" and pin is not None:
        pin_bytes = pin_to_bytes(pin)
        return lambda seed: volvo_uds_key(pin_bytes, seed)
    if protocol in ("tp20", "kwp"):
        if sa2_program:
            prog = bytes(sa2_program)
            return lambda seed: sa2_key_bytes(prog, seed)
        return vag_kwp_fixed_key
    return None


# ---------------------------------------------------------------------------
# Flash-data scrambling (what the old tool called "encryption").
# ---------------------------------------------------------------------------

def repeating_xor(data, key):
    """Repeating-key XOR, matching the old tool's XOREncryptor (used by some
    VAG ECUs). `key` is bytes; it is reused cyclically over `data`.

    NOTE: this is only the XOR layer. Those ECUs also Bosch-compress the image
    and carry internal checksums, which the old tool never implemented and this
    rewrite does not either -- so a full VAG flash is not complete here."""
    key = bytes(key)
    if not key:
        raise ValueError("XOR needs a non-empty key")
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(bytes(data)))
