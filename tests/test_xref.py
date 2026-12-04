"""Cross-referencing RAM addresses between two (synthetic) PowerPC binaries."""

import random
import struct
import unittest

from nodice import xref


def lis(rd, imm): return (15 << 26) | (rd << 21) | (0 << 16) | (imm & 0xFFFF)
def addi(rd, ra, imm): return (14 << 26) | (rd << 21) | (ra << 16) | (imm & 0xFFFF)
def lhz(rd, ra, d): return (40 << 26) | (rd << 21) | (ra << 16) | (d & 0xFFFF)
def stw(rs, ra, d): return (36 << 26) | (rs << 21) | (ra << 16) | (d & 0xFFFF)
def bl(off): return (18 << 26) | (off & 0x03FFFFFC) | 1
def add(rd, ra, rb): return (31 << 26) | (rd << 21) | (ra << 16) | (rb << 11) | (266 << 1)


def build(r13, var_addr, shift, seed=7, filler=None):
    """Code with r13 set-up, then a few functions touching variables.

    var_addr maps variable name -> RAM address. `shift` inserts extra words
    before the functions (code moved), like a newer software version.
    """
    rnd = random.Random(seed)
    words = [lis(13, (r13 + 0x8000) >> 16), addi(13, 13, r13 & 0xFFFF)]
    words += [add(3, 4, 5)] * shift
    for fn in range(40):
        for name in ("nmot_w", "rl_w", "tmot"):
            if rnd.random() < 0.5:
                continue
            body = [add(rnd.randrange(3, 12), rnd.randrange(3, 12), rnd.randrange(3, 12)) for _ in range(6)]
            ref = lhz(3, 13, var_addr[name] - r13) if fn % 2 else stw(3, 13, var_addr[name] - r13)
            words += body + [ref] + [bl(rnd.randrange(0, 0x1000) * 4)] + body[::-1]
        # an absolute (lis/lo) access too
        a = var_addr["tmot"]
        words += [lis(9, (a + 0x8000) >> 16), add(4, 5, 6), lhz(3, 9, a & 0xFFFF), add(7, 8, 9)]
    words += filler or []
    words += [0] * (0x4000 - len(words))
    return struct.pack(">%dI" % len(words), *words)


class Xref(unittest.TestCase):
    def setUp(self):
        self.master_vars = {"nmot_w": 0x7FB79E, "rl_w": 0x7FBC6C, "tmot": 0x804576}
        self.target_vars = {"nmot_w": 0x7FB3AA, "rl_w": 0x7FB90A, "tmot": 0x8045ED}
        self.master = xref.Binary(build(0x7FFFF0, self.master_vars, 0))
        self.target = xref.Binary(build(0x7FFFF8, self.target_vars, 37))

    def test_finds_small_data_base(self):
        self.assertEqual(self.master.bases.get(13), 0x7FFFF0)
        self.assertEqual(self.target.bases.get(13), 0x7FFFF8)

    def test_ports_each_variable(self):
        for name, addr in self.master_vars.items():
            res = xref.find(self.master, self.target, addr)
            self.assertEqual(res["address"], self.target_vars[name], name)
            self.assertGreater(res["refs"], 0)
            self.assertIn(xref.confidence(res).split(":")[0], ("high", "medium"))

    def test_unknown_address(self):
        res = xref.find(self.master, self.target, 0x7FA000)
        self.assertIsNone(res["address"])
        self.assertIn("never uses", xref.confidence(res))


class Layout(unittest.TestCase):
    """A label the code never uses is placed by its neighbours' move."""

    def test_bracketed_label_follows_neighbours(self):
        master_vars = {"nmot_w": 0x7FB79E, "rl_w": 0x7FB7AC, "tmot": 0x804576}
        target_vars = {"nmot_w": 0x7FB3BC, "rl_w": 0x7FB3CA, "tmot": 0x804451}
        master = xref.Binary(build(0x7FFFF0, master_vars, 0))
        target = xref.Binary(build(0x7FFFF0, target_vars, 37))
        porter = xref.Porter(master, target)
        known = sorted([0x7FB79E, 0x7FB7A4, 0x7FB7AC, 0x804576])
        res = porter.port(0x7FB7A4, known)          # unused, between nmot_w and rl_w
        self.assertEqual(res["address"], 0x7FB7A4 - 0x7FB79E + 0x7FB3BC)
        self.assertTrue(xref.confidence(res).startswith("layout"))
        self.assertEqual(porter.port(0x7FB79E, known)["address"], 0x7FB3BC)

    def test_unbracketed_label_stays_unfound(self):
        master = xref.Binary(build(0x7FFFF0, {"nmot_w": 0x7FB79E, "rl_w": 0x7FBC6C, "tmot": 0x804576}, 0))
        target = xref.Binary(build(0x7FFFF0, {"nmot_w": 0x7FB3BC, "rl_w": 0x7FB992, "tmot": 0x804451}, 37))
        res = xref.Porter(master, target).port(0x7FA000, [0x7FA000, 0x7FB79E])
        self.assertIsNone(res["address"])


class Proven(unittest.TestCase):
    def test_proven_label_is_used_as_given_and_blocks_its_address(self):
        mv = {"nmot_w": 0x7FB79E, "rl_w": 0x7FBC6C, "tmot": 0x804576}
        tv = {"nmot_w": 0x7FB3BC, "rl_w": 0x7FB992, "tmot": 0x804451}
        master = xref.Binary(build(0x7FFFF0, mv, 0))
        target = xref.Binary(build(0x7FFFF0, tv, 37))
        porter = xref.Porter(master, target, {0x7FBC6C: 0x7FB3BC})   # user says rl_w is at nmot_w's spot
        res = porter.find(0x7FBC6C)
        self.assertEqual(res["address"], 0x7FB3BC)
        self.assertTrue(xref.confidence(res).startswith("confirmed"))
        other = porter.find(0x7FB79E)                               # nmot_w can't take that address now
        self.assertNotEqual(other["address"], 0x7FB3BC)

    def test_parse_proven(self):
        got, bad = xref.parse_proven("rpm_w 0x7FB1C4\ncluana = 7fb196\n\nnonsense")
        self.assertEqual(got, {"rpm_w": 0x7FB1C4, "cluana": 0x7FB196})
        self.assertEqual(bad, ["nonsense"])


class Cache(unittest.TestCase):
    def test_second_porter_loads_instead_of_rebuilding(self):
        import tempfile
        mv = {"nmot_w": 0x7FB79E, "rl_w": 0x7FBC6C, "tmot": 0x804576}
        tv = {"nmot_w": 0x7FB3BC, "rl_w": 0x7FB992, "tmot": 0x804451}
        master = xref.Binary(build(0x7FFFF0, mv, 0))
        target = xref.Binary(build(0x7FFFF0, tv, 37))
        known = sorted(mv.values())
        folder = tempfile.mkdtemp()
        p1 = xref.Porter(master, target)
        self.assertFalse(p1.load_cache(folder, known))
        p1.prepare(known)
        p1.save_cache(folder, known)
        p2 = xref.Porter(master, target)
        self.assertTrue(p2.load_cache(folder, known))
        for a in known:
            self.assertEqual(p2.port(a, known)["address"], p1.port(a, known)["address"])
        self.assertFalse(xref.Porter(master, target, {0x7FB79E: 0x7FB3BC}).load_cache(folder, known))


class BaseOffset(unittest.TestCase):
    def test_struct_field_through_address_of(self):
        lbz = lambda rd, ra, d: (34 << 26) | (rd << 21) | (ra << 16) | (d & 0xFFFF)
        words = [lis(13, (0x7FFFF0 + 0x8000) >> 16), addi(13, 13, 0x7FFFF0 & 0xFFFF)]
        words += [add(3, 4, 5)] * 10 + [addi(9, 13, 0x7FB580 - 0x7FFFF0), add(3, 4, 5), lbz(3, 9, 5)]
        words += [0] * (0x400 - len(words))
        b = xref.Binary(struct.pack(">%dI" % len(words), *words))
        self.assertEqual(len(b.refs(0x7FB585)), 1)     # struct base 0x7FB580 + field 5
        self.assertEqual(len(b.refs(0x7FB580)), 1)     # the address-of itself


if __name__ == "__main__":
    unittest.main()
