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
        self.op = op.astype(np.uint8)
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


ANCHOR_REACH = 400       # instructions: how far an anchor may be from the use it helps place
ANCHOR_SLACK = 3         # look this many instructions either side of the predicted spot
LAYOUT_SPAN = 0x40       # bytes: how far apart two neighbours may be to bracket a label


def _anchors(master, target):
    """Code positions that appear exactly once in each binary (same 15-instruction
    fingerprint), as two arrays sorted by master position. They line the two
    binaries up, so code between two anchors can be compared one-to-one."""
    k = WINDOWS[0]
    hm, ht = master.hashes[k], target.hashes[k]
    um, im, cm = np.unique(hm, return_index=True, return_counts=True)
    ut, it, ct = np.unique(ht, return_index=True, return_counts=True)
    um, im = um[cm == 1], im[cm == 1]
    ut, it = ut[ct == 1], it[ct == 1]
    common, a, b = np.intersect1d(um, ut, assume_unique=True, return_indices=True)
    keep = common != 0
    mi, ti = im[a][keep], it[b][keep]
    order = np.argsort(mi)
    return mi[order], ti[order]


def _same_instr(master, target, r, q):
    """Same instruction apart from the address/offset bits?"""
    if master.masked[r] == target.masked[q]:
        return True
    mw, tw = int(master.w[r]), int(target.w[q])
    return (mw >> 26) == (tw >> 26) and ((mw >> 16) & 31) == ((tw >> 16) & 31)  # same op, same base reg


FUZZY_MIN = 11           # of 15 instructions around a use, how many must be the same kind
FUZZY_SPAN = 600
CONFIRMED_MIN = 5        # a proven pair's uses must share this much surrounding code         # instructions: largest stretch searched between two anchors


def _fuzzy_score(master, target, r, q):
    k = WINDOWS[0]
    if r < k or q < k or r + k >= len(master.op) or q + k >= len(target.op):
        return 0
    return int(np.count_nonzero(master.op[r - k:r + k + 1] == target.op[q - k:q + k + 1]))


def _anchor_spot(master, target, anchors, r):
    """Where master instruction r sits in target, using the nearest anchors on
    each side (code that appears once in both binaries).

    If both anchors point to the same spot, the instruction there is taken.
    If code was added or removed in between, the stretch between them is
    searched for the most similar code: the same kind of instruction on the
    same base register, with at least FUZZY_MIN of the 15 instructions around
    it of the same kind, and clearly better than any other spot."""
    am, at = anchors
    pos = int(np.searchsorted(am, r))
    spots = []
    for j in (pos - 1, pos):
        if 0 <= j < len(am) and abs(int(am[j]) - int(r)) <= ANCHOR_REACH:
            spots.append(int(at[j]) + int(r) - int(am[j]))
    if len(spots) < 2:
        return None
    if abs(spots[0] - spots[1]) <= ANCHOR_SLACK:
        for off in sorted(range(-ANCHOR_SLACK, ANCHOR_SLACK + 1), key=abs):
            q = spots[0] + off
            if 0 <= q < len(target.ea) and target.ea[q] >= 0 and _same_instr(master, target, r, q):
                return q
    lo, hi = min(spots) - ANCHOR_SLACK, max(spots) + ANCHOR_SLACK
    if hi - lo > FUZZY_SPAN or lo < 0 or hi >= len(target.ea):
        return None
    scored = sorted(((_fuzzy_score(master, target, r, q), q) for q in range(lo, hi + 1)
                     if target.ea[q] >= 0 and _same_instr(master, target, r, q)), reverse=True)
    if not scored or scored[0][0] < FUZZY_MIN:
        return None
    if len(scored) > 1 and scored[1][0] >= scored[0][0] - 1 and \
            target.ea[scored[1][1]] != target.ea[scored[0][1]]:
        return None
    return scored[0][1]


class Porter:
    """Ports RAM addresses from master to target, remembering what it worked out."""

    def __init__(self, master, target, confirmed=None):
        """`confirmed`: {master address: target address} the user has proven
        (e.g. logged on the car). They are taken as given, and the code that
        uses them lines the two binaries up there too."""
        self.master, self.target = master, target
        self.confirmed = dict(confirmed or {})
        self._anchors = None
        self._cache = {}

    @property
    def anchors(self):
        if self._anchors is None:
            am, at = _anchors(self.master, self.target)
            extra = self.pairs(self.confirmed.items())
            if extra:
                em, et = (np.array(x, dtype=am.dtype) for x in zip(*extra))
                am, at = np.concatenate([am, em]), np.concatenate([at, et])
                order = np.argsort(am, kind="stable")
                am, at = am[order], at[order]
            self._anchors = (am, at)
        return self._anchors

    def pairs(self, address_pairs):
        """Instruction pairs (master, target) that use two addresses known to
        be the same variable: each master use is paired with the target use
        whose surrounding code is most alike."""
        out = []
        for a, b in address_pairs:
            trefs = self.target.refs(b)
            if len(trefs) == 0:
                continue
            for r in self.master.refs(a):
                best = max(((_fuzzy_score(self.master, self.target, r, q), int(q)) for q in trefs
                            if _same_instr(self.master, self.target, r, q)), default=None)
                if best is not None and best[0] >= CONFIRMED_MIN:
                    out.append((int(r), best[1]))
        return out

    def learn(self, address_pairs):
        """Use more proven pairs as anchors (e.g. a first pass's high results)."""
        extra = self.pairs(address_pairs)
        if not extra:
            return 0
        am, at = self.anchors
        em, et = (np.array(x, dtype=am.dtype) for x in zip(*extra))
        am, at = np.concatenate([am, em]), np.concatenate([at, et])
        order = np.argsort(am, kind="stable")
        self._anchors = (am[order], at[order])
        self._cache = {a: r for a, r in self._cache.items()
                       if confidence(r).split(":")[0] in ("high", "confirmed")}
        return len(extra)

    def find(self, address):
        if address in self.confirmed:
            return {"address": self.confirmed[address], "votes": 0, "refs": len(self.master.refs(address)),
                    "candidates": [], "total": 0, "confirmed": True}
        if address not in self._cache:
            res = find(self.master, self.target, address, self.anchors)
            self._cache[address] = self._not_taken(res)
        return self._cache[address]

    def _not_taken(self, res):
        """A target address proven to belong to another label can't be this one."""
        taken = set(self.confirmed.values())
        if res["address"] is None or res["address"] not in taken:
            return res
        cands = [(a, v) for a, v in res["candidates"] if a not in taken]
        out = dict(res)
        out["candidates"] = cands
        out["address"], out["votes"] = cands[0] if cands else (None, 0)
        out["total"] = sum(v for _, v in cands)
        out["taken"] = True
        return out

    def port(self, address, known):
        """find(), plus a layout guess when the code can't place it.

        `known` is every label address in the A2L, sorted. Variables of one
        software module sit together and move together, so if the nearest
        well-placed labels on both sides moved by the same amount, this one
        very likely moved by that amount too.
        """
        res = self.find(address)
        if confidence(res).split(":")[0] in ("high", "medium", "confirmed"):
            return res
        if res["address"] is not None:
            # Code found it, but weakly. If the nearest placed labels on both
            # sides moved by exactly the same amount, the answer fits the layout.
            near = self._sides(address, known, strong=False)
            d = res["address"] - address
            if near and all(delta == d for _a, delta, _s in near):
                out = dict(res)
                out["layout"] = (near[0][0], near[1][0])
                out["agrees"] = True
                return out
            return res
        for strong in (True, False):
            near = self._sides(address, known, strong)
            if near and near[0][1] == near[1][1] and any(s for _a, _d, s in near):
                out = dict(res)
                out.update(address=address + near[0][1], votes=0,
                           layout=(near[0][0], near[1][0]), agrees=False)
                return out
        return res

    def _sides(self, address, known, strong):
        """Nearest placed label below and above (within LAYOUT_SPAN) as
        [(address, delta, is_strong), ...], or None if a side has none.
        strong=True only accepts high / medium / confirmed ones."""
        import bisect
        i = bisect.bisect_left(known, address)
        sides = []
        for rng in (range(i - 1, -1, -1), range(i + 1, len(known))):
            found = None
            for j in rng:
                a = known[j]
                if a == address:
                    continue
                if abs(a - address) > LAYOUT_SPAN:
                    break
                r = self.find(a)
                level = confidence(r).split(":")[0]
                is_strong = level in ("high", "medium", "confirmed")
                if r["address"] is not None and (is_strong or not strong):
                    found = (a, r["address"] - a, is_strong)
                    break
            if found is None:
                return None
            sides.append(found)
        return sides


def find(master, target, address, anchors=None):
    """Where is master's RAM `address` in target?

    Returns {"address": best or None, "votes": n, "refs": master refs,
    "candidates": [(address, votes), ...]}.
    Each use of the address in master votes for the address the same code
    uses in target. A use whose surrounding code changed can still vote when
    `anchors` (from Porter) line the two binaries up around it.
    """
    refs = master.refs(address)
    votes = {}
    for r in refs:
        placed = False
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
            placed = True
            break
        if not placed and anchors is not None:
            q = _anchor_spot(master, target, anchors, r)
            if q is not None:
                a = int(target.ea[q])
                votes[a] = votes.get(a, 0) + 1
    cands = sorted(votes.items(), key=lambda kv: -kv[1])
    best = cands[0] if cands else (None, 0)
    return {"address": best[0], "votes": best[1], "refs": len(refs), "candidates": cands[:5],
            "total": sum(votes.values())}


def confidence(result):
    """Plain-English confidence for a find() / Porter.port() result."""
    if result.get("confirmed"):
        return "confirmed: you proved this one"
    if result.get("layout") and result.get("agrees") is False:
        return "layout: no code match; placed between neighbours that moved together"
    if result["address"] is None:
        if result.get("taken"):
            return "not found: the code points to an address you proved is another label"
        if result["refs"] == 0:
            return "not found: the master code never uses this address directly"
        return "not found: the code around it changed in the other binary"
    total = result.get("total") or sum(v for _, v in result["candidates"])
    share = result["votes"] / total if total else 0.0
    if result["votes"] >= 6 and share >= 0.8:
        return "high"
    if result["votes"] >= 3 and share >= 0.6:
        return "medium"
    if result.get("agrees") and share >= 0.6:
        return "medium: few code matches, but its neighbours moved the same way"
    return "low: few matches or they disagree"


def parse_proven(text):
    """'name address' per line -> ({name: address}, [lines it couldn't read])."""
    out, bad = {}, []
    for line in text.splitlines():
        parts = line.replace("=", " ").replace(",", " ").split()
        if not parts:
            continue
        try:
            if len(parts) != 2:
                raise ValueError
            out[parts[0]] = int(parts[1], 16)
        except ValueError:
            bad.append(line.strip())
    return out, bad
