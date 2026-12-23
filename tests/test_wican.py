"""The WiCAN Pro flash script against the pretend ECU, faults included.

The real script (nodice/data/wican/p1_me9_flash.be) runs in the script
language the WiCAN uses, and talks to the REAL loader code running in the
pretend ECU. Skipped until `make -C firmware/wican` has fetched the language.
"""

import json
import random
import struct
import unittest

from nodice import fastloader as fl
from nodice import wican

from tests.fastloader_sim import SimEcu, build_sim
from tests.test_fastloader import MARKER, make_image
from nodice.platforms import p1
from nodice.protocols.d2 import bootloader as bl
from tests.wican_host import STOCK, Car, PretendWican, Raise, StockEcu, Unplugged, build_host

READY = build_sim() is not None and build_host() is not None
VALID = b"\x12\x34\x56\x78"
OLD = make_image(12)


def changed(*addrs, old=OLD):
    new = bytearray(old)
    for a in addrs:
        new[a:a + 4] = bytes(b ^ 0xFF for b in new[a:a + 4])
    return bytes(new)


def small(image):
    """Mostly blank blocks, so a run is quick but still has several pieces."""
    img = bytearray(image)
    for lo in (0x40000, 0x50000, 0x1F0000):
        img[lo + 0x3000:lo + 0xF000] = b"\xFF" * 0xC000
    return bytes(img)


SMALL_OLD = small(OLD)
SMALL_NEW = changed(0x40010, 0x50020, old=SMALL_OLD)


def tiny(image):
    """The same for Volvo's loader, which writes everything: 24 KB of data in all."""
    img = bytearray(b"\xFF" * len(image))
    for lo in (0x20000, 0x40000, 0x8FC00, 0xA0000, 0x1E0000, 0x1E8000, 0x1FC000):
        img[lo:lo + 0x1000] = image[lo:lo + 0x1000]
    img[0x1E1000:0x1E4000] = image[0x1E1000:0x1E4000]
    img[0x90000:0xA0000] = b"\xFF" * 0x10000
    img[MARKER:MARKER + 4] = VALID
    return bytes(img)


TINY_OLD = tiny(OLD)
TINY_NEW = changed(0x40010, 0xA0020, old=TINY_OLD)


class JobFileTest(unittest.TestCase):
    def test_layout(self):
        job = wican.build_job(OLD)
        self.assertEqual(job[:4], b"NWJ1")
        mlen, size, a, b = struct.unpack(">IIII", job[4:20])
        self.assertEqual(size, len(job))
        self.assertEqual((a, b), wican.word_sums(job[20:]))
        man = json.loads(job[20:20 + mlen])
        frames = job[20 + mlen:]
        self.assertEqual(len(man["blocks"]), 29)
        image = bytearray(OLD)
        for lo, hi, crc, writes in man["blocks"]:
            self.assertFalse(fl.is_protected(lo, hi))
            block = bytearray(b"\xFF" * (hi - lo))
            for addr, length, off in writes:
                for pos in range(0, length, 4096):
                    n = min(4096, length - pos)
                    data = b""
                    for i in range((n + 6) // 7):
                        self.assertEqual(frames[off], i % 0x70)
                        data += frames[off + 1:off + 8]
                        off += 8
                    self.assertEqual(frames[off:off + 6], b"\x7A\x39" + struct.pack(">I", fl.crc32(data[:n])))
                    off += 8
                    block[addr - lo + pos:addr - lo + pos + n] = data[:n]
            self.assertEqual(fl.crc32(block), crc)
            image[lo:hi] = block
        self.assertEqual(bytes(image), OLD)

    def test_refuses_wrong_images(self):
        with self.assertRaises(ValueError):
            wican.build_job(OLD[:-1])
        with self.assertRaises(ValueError):
            wican.build_job(b"\xFF" * 0x200000)


@unittest.skipUnless(READY, "needs Linux/macOS, a C compiler and `make -C firmware/wican`")
class ScriptTest(unittest.TestCase):
    def ecu(self, flash=SMALL_OLD, **env):
        ecu = SimEcu(flash, env={k: str(v) for k, v in env.items()})
        self.addCleanup(ecu.close)
        return ecu

    def wican(self, ecu, image=SMALL_NEW):
        return PretendWican(ecu, wican.build_job(image))

    def flash(self, w, wake=True):
        """True = it says that everything has been written. wake: ten seconds
        later the WiCAN has woken the car, and with it the ECU."""
        ok = w.run(mode="flash")
        if w.phases[-1] in ("written", "failed"):            # it ended, so the car can be woken
            self.assertTrue(w.committed)
            self.assertEqual((ok, w.lock), (not w.abort, "failed" if w.abort else "idle"))
        written = ok and w.phases[-1] == "written"
        if written and wake:
            self.assertTrue(w.tick())
        return written

    def assertAwake(self, car, w):
        """Both buses slept and were woken once, and there's nothing left to do."""
        self.assertGreater(car.sleeps, 100)
        self.assertGreater(car.body_sleeps, 3)
        self.assertEqual((car.asleep, car.wakes), (False, 1))
        self.assertEqual((car.body_asleep, car.body_wakes), (False, 2))
        self.assertFalse(car.body_alone)
        self.assertEqual(w.sd["/sd/nodice/asleep"], b"0")
        self.assertTrue(w.tick())
        self.assertEqual((car.wakes, car.body_wakes), (1, 2))

    @staticmethod
    def power_off(ecu):
        """Cut the ECU's power; returns what its flash holds."""
        ecu.proc.stdin.close()
        return ecu.flash()

    def assertBlocked(self, flash):
        """The ECU would stay in its bootloader, not start half a program."""
        self.assertNotEqual(flash[MARKER:MARKER + 4], VALID)

    # ---- when all goes well ------------------------------------------------

    def test_flash(self):
        new = changed(0x1C9000, 0x0A0010)
        ecu = self.ecu(OLD, SIM_REORDER=1)
        w = self.wican(ecu, new)
        self.assertTrue(self.flash(w), w.log)
        self.assertEqual(ecu.flash(), new)
        self.assertEqual(ecu.uploaded, fl.load_image())
        self.assertEqual(w.lock, "idle")
        self.assertEqual(w.progress[0], w.progress[1])
        erased = [int.from_bytes(d[2:6], "big") for d in w.sent if d[:2] == b"\x7A\x3E"]
        self.assertEqual(erased[0], 0x1F0000)                # marker block: erased first...
        writes = [int.from_bytes(d[2:6], "big") for d in w.sent if d[:2] == b"\x7A\x38"]
        self.assertEqual(writes[-1] & ~0xFFFF, 0x1F0000)     # ...written last
        self.assertEqual({a & ~0xFFFF for a in writes}, {0x1C0000, 0x0A0000, 0x1F0000})

    def test_second_marker_block(self):
        # Erasing 0x1E0000 clears marker 2, so its block must be written again
        # too: when 0x1E0000 differs, and when it only holds marker 1.
        for new, env in ((changed(0x1E0010), {}),
                         (changed(0x40010), {"SIM_MARKER": 0x1E8000})):
            with self.subTest(env=env):
                ecu = self.ecu(OLD, SIM_MARKER2=0x60004, **env)
                w = self.wican(ecu, new)
                self.assertTrue(self.flash(w), w.log)
                self.assertEqual(ecu.flash(), new)

    def test_compare_is_the_default_and_changes_nothing(self):
        ecu = self.ecu()
        w = self.wican(ecu)
        self.assertTrue(w.run(), w.log)
        self.assertEqual(ecu.flash(), SMALL_OLD)
        self.assertFalse(w.committed)
        self.assertIn("2 of 29 blocks differ", w.log)

    def test_nothing_to_write(self):
        ecu = self.ecu()
        w = self.wican(ecu, SMALL_OLD)
        w.lock = "recovery"                                  # an earlier run was cut short
        self.assertTrue(self.flash(w), w.log)
        self.assertEqual(ecu.flash(), SMALL_OLD)
        self.assertEqual(w.lock, "idle")

    def test_boot_area_is_left_alone(self):
        new = changed(0x100, 0x90100, 0x40010, old=SMALL_OLD)
        ecu = self.ecu()
        w = self.wican(ecu, new)
        self.assertTrue(self.flash(w), w.log)
        self.assertEqual(ecu.flash(), changed(0x40010, old=SMALL_OLD))

    def test_boot_area_when_the_user_allows_it(self):
        new = changed(0x100, 0x90100, 0x40010, old=SMALL_OLD)
        ecu = self.ecu()
        car = Car(ecu)
        w = PretendWican(ecu, wican.build_job(new, allow_boot=True))
        w.may_unlock = True
        self.assertTrue(self.flash(w, "car"), w.log)
        self.assertEqual(ecu.flash(), new)
        self.assertAwake(car, w)
        self.assertEqual(sum(d[:2] == b"\x7A\x3B" for d in w.sent), 1)

    def test_boot_area_stays_locked_when_it_is_the_same(self):
        ecu = self.ecu()
        w = PretendWican(ecu, wican.build_job(changed(0x40010, old=SMALL_OLD), allow_boot=True))
        self.assertTrue(self.flash(w), w.log)           # the pretend WiCAN minds an unlock
        self.assertEqual(ecu.flash(), changed(0x40010, old=SMALL_OLD))

    def test_file_with_a_blank_boot_area(self):
        blank = b"\xFF" * 0x20000 + SMALL_NEW[0x20000:]
        ecu = self.ecu()
        w = PretendWican(ecu, wican.build_job(blank, allow_boot=True))
        self.refused(w, ecu, "blank in the boot area")

    # ---- refusals, before anything is touched --------------------------------

    def refused(self, w, ecu, text, **params):
        self.assertFalse(w.run(**dict({"mode": "flash"}, **params)))
        self.assertIn(text, w.error)
        self.assertFalse(w.committed)
        if ecu.proc is not None:
            self.assertEqual(ecu.flash(), SMALL_OLD)

    # ---- reading -------------------------------------------------------------

    def read(self, ecu, regions, **params):
        w = PretendWican(ecu, wican.build_read_job())
        ok = w.run(**dict({"mode": "read", "regions": regions, "out": "/sd/read"}, **params))
        crcs = [line.split()[1:] for line in w.log if line.startswith("#part ")]
        parts = [w.sd[f"/sd/read.{i}"] for i in range(len(crcs))]
        self.assertEqual([[str(i), f"{fl.crc32(p):08X}"] for i, p in enumerate(parts)], crcs)
        return w, ok, parts

    def test_read(self):
        ecu = self.ecu()
        car = Car(ecu)
        regions = [[0x1BF00, 0x1BF00 + wican.PART + 0x300], [0x1FF100, 0x200000], [0, 0x100]]
        w, ok, parts = self.read(ecu, regions)
        self.assertTrue(ok, w.log)
        want = [SMALL_OLD[0x1BF00:0x3BF00], SMALL_OLD[0x3BF00:0x3C200], SMALL_OLD[0x1FF100:], SMALL_OLD[:0x100]]
        self.assertEqual(parts, want)
        self.assertEqual(w.progress, (sum(map(len, want)),) * 2)
        self.assertFalse(w.committed)
        self.assertAwake(car, w)
        self.assertEqual(ecu.flash(), SMALL_OLD)

    def test_read_overwrites_an_older_one(self):
        ecu = self.ecu()
        w = PretendWican(ecu, wican.build_read_job())
        w.sd["/sd/read.0"] = b"x" * 5000
        self.assertTrue(w.run(mode="read", regions=[[0x40000, 0x40600]], out="/sd/read"), w.log)
        self.assertEqual(w.sd["/sd/read.0"], SMALL_OLD[0x40000:0x40600])

    def test_read_with_lost_frames(self):
        ecu, rnd = self.ecu(), random.Random(3)
        w = PretendWican(ecu, wican.build_read_job())
        # Any frame but those that say what the bootloader and HELLO want.
        # At most 4 of the script's 6 tries at a piece lose something: which frames the dice
        # hit depends on timing, and now and then they'd hit all 6.
        asked = {}

        def lossy():
            return not asked or max(asked.values()) <= 4

        def on_send(d):
            if d[:2] == b"\x7A\x34":                   # read this piece
                tries = asked.get(d[2:6], 0) + 1
                asked.clear(); asked[d[2:6]] = tries
            return "lose" if d[:2] in (b"\x7A\x34", b"\x7A\x36") and lossy() and rnd.random() < 0.05 else None
        w.on_send = on_send
        w.on_reply = lambda d: "lose" if ((d[0] < 0x70 or d[1] in (0x74, 0x76)) and lossy()
                                          and rnd.random() < 0.004) else None
        self.assertTrue(w.run(mode="read", regions=[[0x40000, 0x48000]], out="/sd/read"), w.log)
        self.assertEqual(w.sd["/sd/read.0"], SMALL_OLD[0x40000:0x48000])
        self.assertNotIn("(0 pieces", w.log[-1])

    def test_read_when_the_ecu_goes_away(self):
        ecu = self.ecu()
        car, w = Car(ecu), PretendWican(ecu, wican.build_read_job())
        n = [0]

        def lose(d):
            n[0] += d[0] < 0x70
            return "lose" if n[0] > 500 else None
        w.on_reply = lose
        self.assertFalse(w.run(mode="read", regions=[[0x40000, 0x48000]], out="/sd/read"))
        self.assertIn("no complete answer while reading", w.error)
        self.assertAwake(car, w)

    # ---- Volvo's loader ------------------------------------------------------

    def read_stock(self, ecu, regions, **params):
        self.addCleanup(ecu.close)
        w = PretendWican(ecu, wican.build_read_job(stock=STOCK.chunks))
        ok = w.run(**dict({"mode": "read", "regions": regions, "out": "/sd/read"}, **params))
        said = [line.split()[1:] for line in w.log if line.startswith("#part ")]
        first = params.get("first", 0)
        parts = [w.sd[f"/sd/read.{first + i}"] for i in range(len(said))]
        sums = ["%08X%08X" % wican.word_sums(p + bytes(-len(p) % 4)) for p in parts]
        self.assertEqual([[str(first + i), s] for i, s in enumerate(sums)], said)
        return w, ok, parts

    # Every awkward neighbour: 0x00 and 0xFF alone, in runs, first and last.
    AWKWARD = bytes([0, 0, 0xFF, 0xFF, 0, 1, 0xFF, 0, 0, 0xFE, 1, 0, 0xFF, 1, 0x80, 0x7F, 0, 0, 0xFF])

    def test_read_with_volvos_loader(self):
        mem = bytearray(TINY_OLD)
        mem[0x20000:0x20000 + 19] = mem[0x20FED:0x21000] = self.AWKWARD
        ecu = StockEcu(bytes(mem))
        car = Car(ecu)
        w, ok, parts = self.read_stock(ecu, [[0x20000, 0x21203], [0x1FFFFF, 0x200000]])
        self.assertTrue(ok, w.log)
        self.assertEqual(parts, [bytes(mem[0x20000:0x21203]), bytes(mem[0x1FFFFF:])])
        self.assertEqual(w.progress, (0x1204, 0x1204))
        self.assertIn("(0 pieces", w.log[-1])
        self.assertFalse(w.committed)
        self.assertAwake(car, w)
        self.assertEqual((ecu.flash(), ecu.resets), (bytes(mem), 1))
        # Not one question for each byte more than it takes: the wired tool's trick works here too.
        self.assertLess(sum(d[1] == 0xB4 for d in w.sent if d[0] == 0x7A), 1.4 * 0x1204)

    def test_read_with_volvos_loader_and_lost_frames(self):
        ecu, rnd = StockEcu(TINY_OLD), random.Random(5)
        self.addCleanup(ecu.close)
        w = PretendWican(ecu, wican.build_read_job(stock=STOCK.chunks))
        w.on_reply = lambda d: "lose" if d[1] == 0xB1 and w.phases[-1] == "read" and rnd.random() < 1e-4 else None
        w.on_send = lambda d: "lose" if d[1] == 0x9C and w.phases[-1] == "read" and rnd.random() < 2e-3 else None
        ok = w.run(mode="read", regions=[[0x20000, 0x23000]], out="/sd/read")
        self.assertTrue(ok, w.log)
        self.assertEqual(w.sd["/sd/read.0"], TINY_OLD[0x20000:0x23000])
        self.assertNotIn("(0 pieces", w.log[-1])

    def test_read_that_takes_too_long_for_one_run(self):
        regions = [[0x20000, 0x20100], [0x40000, 0x40100]]
        w, ok, parts = self.read_stock(StockEcu(TINY_OLD), regions, max_ms=0)
        self.assertTrue(ok, w.log)
        self.assertEqual(len(parts), 1)
        self.assertIn("#more", w.log)
        w, ok, parts = self.read_stock(StockEcu(TINY_OLD), regions[1:], first=1, max_ms=0)
        self.assertTrue(ok, w.log)
        self.assertEqual(parts, [TINY_OLD[0x40000:0x40100]])
        self.assertNotIn("#more", w.log)

    def stock(self, start=0x20000, new=TINY_NEW, old=TINY_OLD):
        ecu = StockEcu(old)
        self.addCleanup(ecu.close)
        w = PretendWican(ecu, self.stock_job(new, start))
        return ecu, w

    @staticmethod
    def stock_job(new, start=0x20000):
        chunks = [(lo, new[lo:hi]) for lo, hi in p1.ME9_ERASE_TARGETS.get(start, ((start, start + 0x100),))]
        return wican.build_stock_job(chunks, STOCK.chunks, start)

    def test_stock_loader(self):
        ecu, w = self.stock(new=changed(0x100, 0x90100, old=TINY_NEW))
        car = Car(ecu)
        self.assertTrue(self.flash(w, wake=False), w.log)
        self.assertFalse(ecu.overrun)
        self.assertEqual(w.phases[-4:], ["erase", "write", "verify", "written"])
        self.assertGreater(ecu.writes, 1000)
        self.assertTrue(w.tick())
        self.assertAwake(car, w)
        self.assertEqual((ecu.resets, ecu.sbl), (1, False))
        self.assertEqual(ecu.flash(), TINY_NEW)             # the boot area is as it was
        self.assertEqual(w.progress[0], w.progress[1])
        # Nothing but what the wired tool sends too.
        self.assertLessEqual({d[1] for d in w.sent if d[0] == 0x7A},
                             {0xC0, 0x9C, 0xB4, 0xA0, 0xF8, *range(0xA9, 0xAF)})

    def test_stock_loader_sends_what_the_wired_tool_sends(self):
        ecu, w = self.stock(0x1E0000, new=changed(0x1E0010, 0x1E8003, old=TINY_OLD))
        self.assertTrue(self.flash(w), w.log)
        wired = StockEcu(TINY_OLD)
        self.addCleanup(wired.close)
        chunks = [(0x1E0000, changed(0x1E0010, 0x1E8003, old=TINY_OLD)[0x1E0000:0x1F0000])]
        bl.start_pbl(wired, 0x7A)
        bl.transfer_data(wired, 0x7A, STOCK.chunks)
        bl.start_routine(wired, 0x7A, STOCK.call)
        bl.erase_me9(wired, 0x7A, 0x1E0000)
        bl.write_me9(wired, 0x7A, chunks)
        self.assertEqual([d for d in w.sent if d[0] == 0x7A], wired.sent)
        self.assertEqual(ecu.flash(), wired.flash())

    def test_stock_loader_refuses_another_address(self):
        ecu, w = self.stock(0x1C0000)
        self.assertFalse(self.flash(w, wake=False))
        self.assertIn("refused to erase at 0x1C0000. Nothing was erased", w.log[-1])
        self.assertTrue(w.tick())
        self.assertEqual(ecu.flash(), TINY_OLD)

    def test_stock_loader_flash_that_did_not_take(self):
        ecu, w = self.stock(0x1E0000, new=changed(0x1E0010, old=TINY_OLD))
        ecu.bad_byte = 0x1E1234
        self.assertFalse(self.flash(w, wake=False))
        self.assertIn("0x1E0000-0x1EFFFF does not match the file", w.log[-1])
        # The markers were in already, so the last one was taken away again.
        self.assertEqual(ecu.flash()[bl.ME9_MARKER_2:bl.ME9_MARKER_2 + 4], b"\xFF" * 4)

    # ---- catching an ECU at power-up ---------------------------------------

    def catch(self, on_after, seconds=20):
        """An ECU that gets its power after `on_after` sleep messages and only
        answers in its bootloader when it hears one within 20 ms."""
        ecu = self.ecu()
        real, state = ecu._pbl, {"sleeps": 0, "caught": False}

        def pbl(d):
            if d[:2] == b"\xFF\x86":
                state["sleeps"] += 1
                state["caught"] |= state["sleeps"] == on_after
            elif state["caught"]:
                real(d)
        ecu._pbl = pbl
        w, car = self.wican(ecu), Car(ecu)
        w.sd["/sd/nodice/asleep"] = b"3"                      # left over from an earlier job
        with open(wican.CATCH_SCRIPT_PATH, encoding="utf-8") as fh:
            self.assertLess(len(fh.read()), 7000)             # the WiCAN takes 8 KB at most
        self.assertTrue(w.run(wican.CATCH_SCRIPT_PATH, seconds=seconds), w.error)
        return w, car

    def test_catch_at_power_up(self):
        w, car = self.catch(on_after=130)
        self.assertEqual(w.phases[-1], "caught")
        self.assertFalse(w.committed)
        self.assertLessEqual({d[:2] for d in w.sent}, {b"\xFF\x86", b"\x7A\xC0"})
        # The wake-up message would restart the ECU: the WiCAN's own rule stays quiet.
        self.assertTrue(w.tick())
        self.assertEqual((car.wakes, car.body_wakes, car.body_asleep, car.body_alone), (0, 0, True, False))

    def test_catch_that_misses(self):
        w, car = self.catch(on_after=10 ** 9, seconds=3)
        self.assertEqual(w.phases[-1], "missed")
        self.assertEqual((car.asleep, car.body_asleep, car.body_alone), (True, True, False))   # NoDiCE wakes both

    def test_stock_loader_frame_that_does_not_go_out(self):
        ecu, w = self.stock(0x1E0000, new=changed(0x1E0010, old=TINY_OLD))
        n = [0]

        def refuse(d):
            n[0] += 0xA8 < d[1] <= 0xAE and w.committed
            if n[0] in (400, 2000):
                n[0] += 1
                raise Raise("flash_error", "ESP_FAIL")
        w.on_send = refuse
        self.assertTrue(self.flash(w), w.log)
        self.assertEqual(ecu.flash(), changed(0x1E0010, old=TINY_OLD))

    def test_stock_loader_cut_short_then_again(self):
        ecu, w = self.stock()
        self.cut_at(w, 3000, w.stop)
        self.assertFalse(self.flash(w))
        self.assertIn("stopped on request", w.log[-1])
        w.lock, w.on_send = "idle", lambda d: None           # NoDiCE opens it
        self.assertTrue(self.flash(w), w.log)
        self.assertEqual(ecu.flash(), TINY_NEW)

    def test_changing_loaders_after_a_flash_that_was_cut_short(self):
        def unplug():
            raise Unplugged
        # Volvo's first, then NoDiCE's.
        ecu, w = self.stock()
        self.cut_at(w, 3000, unplug)
        self.assertFalse(self.flash(w))
        w.lock, w.on_send = "idle", lambda d: None
        w.put_job(wican.build_job(TINY_NEW))
        self.assertTrue(self.flash(w), w.log)
        self.assertEqual(ecu.flash(), TINY_NEW)
        # NoDiCE's loader is still running: Volvo's needs a restart first.
        ecu = StockEcu(TINY_OLD)
        self.addCleanup(ecu.close)
        w = self.wican(ecu, TINY_NEW)
        self.cut_at(w, 1500, unplug)
        self.assertFalse(self.flash(w))
        w.lock, w.on_send = "idle", lambda d: None
        w.put_job(self.stock_job(TINY_NEW))
        self.assertTrue(self.flash(w), w.log)
        self.assertIn("another loader is still running: restarting the ECU", w.log)
        self.assertEqual(ecu.flash(), TINY_NEW)

    def test_stock_job_that_wants_the_boot_area(self):
        for addr in (0x1FF00, 0x8FF00, 0x1FFF00):
            ecu, w = self.stock()
            w.put_job(wican.build_stock_job([(addr, b"x" * 0x200)], STOCK.chunks, 0x20000))
            self.assertFalse(self.flash_quietly(w))
            self.assertIn("boot area", w.error)
            self.assertEqual(w.sent, [])

    def flash_quietly(self, w):
        return w.run(mode="flash")

    # ---- in a car --------------------------------------------------------

    def test_flash_in_a_car(self):
        ecu = self.ecu()
        car, w = Car(ecu), self.wican(ecu)
        self.assertTrue(self.flash(w, wake=False), w.log)
        # Asleep before anything else, and until the end: the WiCAN still has
        # the body bus locked, and that one must never be the only one asleep.
        first = next(i for i, d in enumerate(w.sent) if d[:2] != b"\xFF\x86")
        self.assertEqual(first, car.sleeps)
        self.assertEqual((car.asleep, car.body_asleep, car.wakes, car.body_wakes), (True, True, 0, 0))
        self.assertTrue(w.tick())                            # no PC needed
        self.assertAwake(car, w)
        self.assertEqual(ecu.flash(), SMALL_NEW)

    def test_a_flash_that_fails_wakes_the_car_too(self):
        ecu = self.ecu(SIM_FAIL_PROGRAM=0x50020)
        car, w = Car(ecu), self.wican(ecu)
        self.assertFalse(self.flash(w, wake=False))
        self.assertEqual(w.phases[-1], "failed")
        self.assertTrue(w.tick())
        self.assertAwake(car, w)

    def test_waking_is_tried_again(self):
        ecu = self.ecu()
        car, w = Car(ecu), self.wican(ecu)
        self.assertTrue(self.flash(w, wake=False), w.log)
        w.body_deaf = 2
        for left in (b"4", b"3", b"0"):
            self.assertTrue(w.tick())
            self.assertEqual(w.sd["/sd/nodice/asleep"], left)
        self.assertEqual((car.asleep, car.body_asleep), (False, False))

    def test_compare_that_cannot_wake_the_body_bus(self):
        ecu = self.ecu()
        car, w = Car(ecu), self.wican(ecu)
        w.on_send = lambda d: setattr(w, "body_deaf", int(d[:2] != b"\xFF\x86"))
        self.assertTrue(w.run(), w.log)
        self.assertTrue(car.body_asleep)
        w.body_deaf = 0
        self.assertTrue(w.tick())
        self.assertEqual((car.body_asleep, w.sd["/sd/nodice/asleep"]), (False, b"0"))

    def test_no_body_bus_on_the_bench(self):
        ecu = self.ecu()
        w = self.wican(ecu)
        self.assertTrue(self.flash(w, wake=False), w.log)
        self.assertIn("only the engine bus is asleep: nobody answered on the body bus", w.log)
        self.assertIsNone(ecu.proc.poll())                   # still in the loader
        self.assertTrue(w.tick())
        self.assertEqual(ecu.proc.wait(5), 0)                # restarted, with its own software
        for _ in range(6):
            self.assertTrue(w.tick())
        self.assertEqual(w.sd["/sd/nodice/asleep"], b"0")    # and then it gives up

    def test_waking_waits_for_the_lock(self):
        w = self.wican(self.ecu())
        for w.lock in ("committed", "failed", "recovery"):
            self.assertFalse(w.tick())

    def test_compare_in_a_car_wakes_it_again(self):
        ecu = self.ecu()
        car, w = Car(ecu), self.wican(ecu)
        self.assertTrue(w.run(), w.log)
        self.assertAwake(car, w)
        self.assertEqual(ecu.flash(), SMALL_OLD)

    def test_failing_before_the_first_write_wakes_the_car(self):
        ecu = self.ecu()
        car, w = Car(ecu), self.wican(ecu)
        w.on_send = lambda d: "lose" if d[:2] == b"\x7A\xC0" else None
        self.refused(w, ecu, "did not start its bootloader")
        self.assertAwake(car, w)

    def test_cut_short_in_a_car_then_again(self):
        ecu = self.ecu()
        car, w = Car(ecu), self.wican(ecu)
        n = [0]

        def unplug(_d):
            n[0] += 1
            if n[0] == 2500:
                raise Unplugged
        w.on_send = unplug
        self.assertFalse(w.run(mode="flash"))
        self.assertTrue(w.committed)
        self.assertEqual((car.asleep, car.wakes), (True, 0))
        w.on_send = lambda d: None
        self.assertTrue(self.flash(w), w.log)
        self.assertAwake(car, w)
        self.assertEqual(ecu.flash(), SMALL_NEW)

    def test_damaged_or_cut_job_file(self):
        good = wican.build_job(SMALL_NEW)
        flipped = bytearray(good)
        flipped[-1000] ^= 1
        swapped = bytearray(good)                            # two words traded places
        swapped[-800:-796], swapped[-400:-396] = good[-400:-396], good[-800:-796]
        self.assertNotEqual(swapped, good)
        for bad in (flipped, swapped, good[:-8], good[:10], b"", b"x" * 400):
            ecu = self.ecu()
            w = self.wican(ecu)
            w.put_job(bad)
            self.refused(w, ecu, "job file")
            self.assertEqual(w.sent, [])
        for part in ("/sd/job.0", "/sd/job.1"):
            w = self.wican(ecu)
            self.assertGreater(len(w.sd), 2)
            del w.sd[part]
            self.refused(w, ecu, "job file")

    def test_job_that_wants_the_boot_area(self):
        for lo in (0x10000, 0x90000):
            good = wican.build_job(SMALL_NEW)
            mlen = struct.unpack(">I", good[4:8])[0]
            man = json.loads(good[20:20 + mlen])
            man["blocks"][0][0:2] = [lo, lo + 0x10000]
            text = json.dumps(man, separators=(",", ":")).encode()
            body = text + b" " * (-len(text) % 4) + good[20 + mlen:]
            ecu = self.ecu()
            w = self.wican(ecu)
            w.put_job(b"NWJ1" + struct.pack(
                ">IIII", len(text) + -len(text) % 4, 20 + len(body), *wican.word_sums(body)) + body)
            self.refused(w, ecu, "boot area")

    def test_marker_somewhere_unexpected(self):
        ecu = self.ecu(SIM_MARKER=0x10000)
        self.refused(self.wican(ecu), ecu, "marker")

    def test_no_ecu(self):
        ecu = self.ecu()
        ecu.send = lambda *a, **k: None
        self.refused(self.wican(ecu), ecu, "check its power")

    def test_stop_before_the_commit(self):
        ecu = self.ecu()
        w = self.wican(ecu)
        w.on_send = lambda d: w.stop() if d[:2] == b"\x7A\x3C" else None
        self.assertFalse(self.flash(w))
        self.assertEqual(w.lock, "idle")
        self.assertEqual(self.power_off(ecu), SMALL_OLD)

    # ---- things that get lost on the way ---------------------------------------

    def lossy(self, sent=None, reply=None):
        """Flash while losing one frame: the first that `sent` / `reply` picks."""
        ecu = self.ecu()
        w = self.wican(ecu)
        lost = []

        def pick(test):
            def hook(d):
                if test is not None and not lost and test(d):
                    lost.append(d)
                    return "lose"
            return hook
        w.on_send, w.on_reply = pick(sent), pick(reply)
        self.assertTrue(self.flash(w), w.log)
        self.assertEqual(len(lost), 1)
        self.assertEqual(ecu.flash(), SMALL_NEW)
        return w

    def test_lost_questions(self):
        for code in (0xC0, 0x9C, 0xB4, 0xA0, 0x31, 0x33, 0x32, 0x3C, 0x3E, 0x38, 0x39):
            with self.subTest(code=hex(code)):
                self.lossy(sent=lambda d: d[0] == 0x7A and d[1] == code)

    def test_lost_answers(self):
        for code in (0xC6, 0x9C, 0xB1, 0xA0, 0x71, 0x73, 0x72, 0x7C, 0x78):
            with self.subTest(code=hex(code)):
                self.lossy(reply=lambda d: d[0] == 0x7A and d[1] == code)

    def test_lost_erase_done(self):
        self.lossy(reply=lambda d: d[:3] == b"\x7A\x7E\x00")

    def test_lost_loader_upload_frame(self):
        w = self.lossy(sent=lambda d: d[:2] == b"\x7A\xAE")
        self.assertIn("the loader arrived damaged, sending it again", w.log)

    def test_lost_data_frame(self):
        w = self.lossy(sent=lambda d: d[0] == 0x05)
        self.assertIn("(1 pieces sent again)", w.log[-1])

    def test_lost_written_answer(self):
        # The piece IS written: sending it again would put it in the next place.
        w = self.lossy(reply=lambda d: d[:2] == b"\x7A\x79" and d[3] == 0)
        self.assertIn("(0 pieces sent again)", w.log[-1])

    def test_lost_last_written_answer(self):
        # 0x40000 holds 0x3000 bytes at its start: pieces 0, 1 and 2.
        w = self.lossy(reply=lambda d: d[:2] == b"\x7A\x79" and d[3] == 2 and d[4] == 0)
        self.assertIn("(0 pieces sent again)", w.log[-1])

    def test_noisy_wire(self):
        rnd = random.Random(5)
        ecu = self.ecu(SIM_REORDER=1)
        w = self.wican(ecu)
        w.on_send = lambda d: "lose" if w.committed and rnd.random() < 0.0004 else None
        w.on_reply = lambda d: "lose" if w.committed and rnd.random() < 0.05 else None
        self.assertTrue(self.flash(w), w.log)
        self.assertEqual(ecu.flash(), SMALL_NEW)

    def test_frames_that_dont_go_out(self):
        ecu = self.ecu()
        w = self.wican(ecu)
        count = [0]

        def hook(d):
            if w.committed:
                count[0] += 1
                if 1000 < count[0] < 1004:
                    raise Raise("flash_error", "ESP_ERR_TIMEOUT")
        w.on_send = hook
        self.assertTrue(self.flash(w), w.log)
        self.assertEqual(ecu.flash(), SMALL_NEW)

    # ---- cut short, then started again -------------------------------------------

    def cut_at(self, w, n, action):
        """Do `action` at the n-th frame after the commit."""
        count = [0]

        def hook(d):
            if w.committed:
                count[0] += 1
                if count[0] == n:
                    return action()
        w.on_send = hook

    def frames_after_commit(self):
        ecu = self.ecu()
        w = self.wican(ecu)
        count = [0]

        def hook(d):
            count[0] += w.committed
        w.on_send = hook
        self.assertTrue(self.flash(w))
        return count[0]

    def points(self):
        n = self.frames_after_commit()
        rnd = random.Random(8)
        return [1, 2, 3, 4, 5] + sorted(rnd.randrange(6, n - 32) for _ in range(8)) + list(range(n - 31, n + 1, 6)) + [n]

    def test_wican_restarts_at_any_moment(self):
        def unplug():
            raise Unplugged()
        for n in self.points():
            with self.subTest(frame=n):
                ecu = self.ecu()
                w = self.wican(ecu)
                self.cut_at(w, n, unplug)
                self.assertFalse(self.flash(w))
                self.assertEqual(w.lock, "recovery")
                w.on_send = lambda d: None
                self.assertTrue(self.flash(w), w.log)        # the ECU kept its power
                self.assertEqual(w.lock, "idle")
                self.assertIn("the loader is still running from an earlier try", w.log)
                self.assertEqual(ecu.flash(), SMALL_NEW)

    def test_ecu_loses_power_at_any_moment(self):
        for n in self.points():
            with self.subTest(frame=n):
                ecu = self.ecu()
                w = self.wican(ecu)
                left = []
                self.cut_at(w, n, lambda: left.append(self.power_off(ecu)))
                ok = self.flash(w)
                flash = left[0]
                if flash not in (SMALL_OLD, SMALL_NEW):
                    self.assertBlocked(flash)
                if not ok:
                    self.assertEqual(w.phases[-1], "failed")
                w.ecu = again = self.ecu(flash)
                w.on_send = lambda d: None
                self.assertTrue(self.flash(w), w.log)
                self.assertEqual(again.flash(), SMALL_NEW)

    def test_stop_while_writing(self):
        ecu = self.ecu()
        w = self.wican(ecu)
        self.cut_at(w, 1200, w.stop)
        self.assertFalse(self.flash(w))
        self.assertEqual(w.lock, "failed")
        self.assertIn("stopped on request", w.log[-1])
        self.assertTrue(self.flash(w), w.log)
        self.assertEqual(ecu.flash(), SMALL_NEW)

    def test_flash_chip_that_wont_program(self):
        ecu = self.ecu(SIM_FAIL_PROGRAM=0x50020)
        w = self.wican(ecu)
        self.assertFalse(self.flash(w))
        self.assertEqual(w.phases[-1], "failed")
        self.assertIn("programming failed at 0x50020", " ".join(w.log))
        self.assertIn("block 0x50000 could not be written", w.log[-1])
        self.assertBlocked(self.power_off(ecu))


if __name__ == "__main__":
    unittest.main()
