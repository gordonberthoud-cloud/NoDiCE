"""Find a RAM label's address in another ME9.0 binary ("cross-reference").

An A2L gives RAM addresses for ONE software version (the "master" binary).
Other versions keep the same code but move variables around. So for a label:

1. find every instruction in the master that reads or writes its address;
2. take the code around each one as a fingerprint, with the parts that hold
   addresses or jump distances blanked out (those change between versions);
3. look for the same fingerprint in the other binary, and read the address
   the matching instruction uses there;
4. count votes: the address most matches agree on wins.

The ECU is a PowerPC (MPC56x, big-endian). RAM is reached two ways:
* small-data access: ``lwz rD, d(r13)`` / ``d(r2)`` with r13 / r2 set once at
  start-up (found automatically, e.g. r13 = 0x7FFFF0 on Volvo P010D600);
* ``lis rX, hi`` followed by ``lwz rD, lo(rX)`` (address = hi<<16 + lo).

This is a helper, not proof: always check a ported value on the car.
"""

import numpy as np

# D-form instructions whose 16-bit field is an address offset:
# addi(14) lwz..stmw(32-47) lfs..stfdu(48-55)
_DFORM = np.array([14] + list(range(32, 56)), dtype=np.uint32)
# Opcodes whose low 16 bits are blanked in the fingerprint.
_MASK16 = np.array([14, 15, 24, 25] + list(range(32, 56)), dtype=np.uint32)
WINDOWS = (7, 4)        # fingerprint half-widths (instructions each side), tried largest first
LIS_LOOKAHEAD = 8
RAM_RANGE = (0x7F0000, 0x810000)


def _sext16(v):
    v = v.astype(np.int64)
    return np.where(v & 0x8000, v - 0x10000, v)


class Binary:
    """One 2 MB image, decoded once so lookups are fast."""

    def __init__(self, data):
        n = len(data) // 4
        self.data = bytes(data[:n * 4])
        w = np.frombuffer(self.data, dtype=">u4").astype(np.uint32)
        self.w = w
        op = w >> 26
        rd = (w >> 21) & 31
        ra = (w >> 16) & 31
        d = _sext16(w & 0xFFFF)
        self.bases = self._find_bases(w, op, rd, ra, d)

        ea = np.full(n, -1, dtype=np.int64)
        dform = np.isin(op, _DFORM)
        for reg in (13, 2):
            base = self.bases.get(reg)
            if base is not None:
                sel = dform & (ra == reg)
                ea[sel] = base + d[sel]
        # lis rX,hi ... D-form lo(rX)
        lis = np.nonzero((op == 15) & (ra == 0))[0]
        hi = (w[lis] & 0xFFFF).astype(np.int64) << 16
        for k in range(1, LIS_LOOKAHEAD + 1):
            j = lis + k
            ok = j < n
            jj, ii, hh = j[ok], lis[ok], hi[ok]
            sel = dform[jj] & (ra[jj] == rd[ii]) & (ra[jj] != 0) & (ea[jj] < 0)
            ea[jj[sel]] = (hh[sel] + d[jj[sel]]) & 0xFFFFFFFF
        self.ea = ea

        m = w.copy()
        m[np.isin(op, _MASK16)] &= np.uint32(0xFFFF0000)
        m[op == 18] &= np.uint32(0xFC000003)      # b / bl
        m[op == 16] &= np.uint32(0xFFFF0003)      # bc
        self.masked = m.astype(np.uint64)
        self.hashes = {k: self._window_hash(self.masked, k) for k in WINDOWS}

    @staticmethod
    def _find_bases(w, op, rd, ra, d):
        """r13 / r2 from 'lis rN,hi' + 'addi rN,rN,lo' (or ori) at start-up."""
        bases = {}
        for reg in (13, 2):
            votes = {}
            idx = np.nonzero((op == 15) & (rd == reg) & (ra == 0))[0]
            for i in idx:
                for k in range(1, 4):
                    if i + k >= len(w):
                        break
                    o, t, a = int(op[i + k]), int(rd[i + k]), int(ra[i + k])
                    hi = (int(w[i]) & 0xFFFF) << 16
                    if o == 14 and t == reg and a == reg:
                        val = (hi + int(d[i + k])) & 0xFFFFFFFF
                    elif o == 24 and t == reg and a == reg:   # ori rA,rS: fields swapped, rS==rA here
                        val = hi | (int(w[i + k]) & 0xFFFF)
                    else:
                        continue
                    votes[val] = votes.get(val, 0) + 1
                    break
            if votes:
                bases[reg] = max(votes, key=votes.get)
        return bases

    @staticmethod
    def _window_hash(m, k):
        n = len(m)
        h = np.zeros(n, dtype=np.uint64)
        mult = np.uint64(1099511628211)
        with np.errstate(over="ignore"):
            for off in range(-k, k + 1):
                shifted = np.zeros(n, dtype=np.uint64)
                if off < 0:
                    shifted[-off:] = m[:n + off]
                else:
                    shifted[:n - off] = m[off:]
                h = h * mult + shifted + np.uint64(off + 64)
        h[:k] = 0
        h[n - k:] = 0
        return h

    def refs(self, address):
        """Instruction indexes that use `address`."""
        return np.nonzero(self.ea == address)[0]


def find(master, target, address):
    """Where is master's RAM `address` in target?

    Returns {"address": best or None, "votes": n, "refs": master refs,
    "candidates": [(address, votes), ...]}.
    """
    refs = master.refs(address)
    votes = {}
    for r in refs:
        for k in WINDOWS:
            q = master.hashes[k][r]
            if q == 0:
                continue
            hits = np.nonzero(target.hashes[k] == q)[0]
            if len(hits) == 0:
                continue
            weight = 2 if k == WINDOWS[0] else 1
            seen = set()
            for t in hits[:20]:
                a = int(target.ea[t])
                if a >= 0 and a not in seen:
                    seen.add(a)
                    votes[a] = votes.get(a, 0) + weight
            break
    cands = sorted(votes.items(), key=lambda kv: -kv[1])
    best = cands[0] if cands else (None, 0)
    return {"address": best[0], "votes": best[1], "refs": len(refs), "candidates": cands[:5],
            "total": sum(votes.values())}


def confidence(result):
    """Plain-English confidence for a find() result."""
    if result["address"] is None:
        if result["refs"] == 0:
            return "not found: the master code never uses this address directly"
        return "not found: the code around it changed in the other binary"
    total = result.get("total") or sum(v for _, v in result["candidates"])
    share = result["votes"] / total if total else 0.0
    if result["votes"] >= 6 and share >= 0.8:
        return "high"
    if result["votes"] >= 3 and share >= 0.6:
        return "medium"
    return "low: few matches or they disagree"
