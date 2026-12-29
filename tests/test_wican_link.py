"""The PC's side of a WiCAN Pro flash, against a pretend WiCAN.

The Bluetooth framing runs without any Bluetooth, the Wi-Fi side over real
HTTP. The last tests go all the way: PC code, web API, the real script and
the real loader code in the pretend ECU.
"""

import asyncio
import os
import sys
import tempfile
import unittest
from unittest import mock

from nodice import ble_http as bh
from nodice import elm_link, operations, wican, wican_link
from nodice.wican_link import LinkError, PasswordNeeded, Wican, WicanError, WifiLink, WirelessAdapter

from tests.fastloader_sim import SimEcu, build_sim
from tests.test_fastloader import MARKER
from tests.test_wican import SMALL_NEW, SMALL_OLD, TINY_NEW, TINY_OLD
from tests.wican_host import STOCK, Car, StockEcu, build_host
from tests.wican_server import DEVICE_ID, BlePipe, PretendDevice, Server

READY = build_sim() is not None and build_host() is not None


def quiet(_m):
    pass


class PipeLink:
    """A link over the Bluetooth framing, without Bluetooth."""
    where = "Bluetooth"

    def __init__(self, pipe, silence=5.0):
        self.pipe, self.silence = pipe, silence

    def request(self, *args):
        async def go():
            t = bh.Tunnel(self.pipe.write, self.pipe.unit, self.silence)
            self.pipe.notify = t.feed
            return await t.request(*args)
        return asyncio.run(go())

    def close(self):
        pass


class BluetoothFramingTest(unittest.TestCase):
    def setUp(self):
        self.device = PretendDevice()
        self.pipe = BlePipe(self.device)
        self.link = PipeLink(self.pipe)

    def upload(self, data, on_sent=None):
        return self.link.request("POST", "/api/fs/upload?path=/sd/x", data, "application/octet-stream", on_sent)

    def test_documented_example(self):
        """The headers of the example in MeatPi's description, byte for byte."""
        sent = []

        async def write(chunk):
            sent.append(chunk)
            head = b'{"s":200,"ct":"application/json","len":1093}'
            t.feed(bytes.fromhex("570203000100") + len(head).to_bytes(2, "little") + head)
            t.feed(bytes.fromhex("5702040001004504") + bytes(1093))
            t.feed(bytes.fromhex("5702041101000000"))
        t = bh.Tunnel(write)
        self.assertEqual(asyncio.run(t.request("GET", "/api/status")), (200, bytes(1093)))
        self.assertEqual(sent[0][:6], bytes.fromhex("570201000100"))
        self.assertIn(b'"m":"GET","p":"/api/status"', sent[0])

    def test_sizes_both_ways(self):
        for n in (1, 4095, 4096, 4097, 16384, 16385, 70000, 300001):
            data = os.urandom(n)
            for unit in (20, 244, 490) if n < 20000 else (490,):
                with self.subTest(n=n, unit=unit):
                    self.pipe.unit = unit
                    seen = []
                    self.assertEqual(self.upload(data, seen.append)[0], 200)
                    self.assertEqual(self.device.files["/sd/x"], data)
                    self.assertEqual(seen, sorted(seen))
                    self.assertEqual(self.link.request("GET", "/api/fs/download?path=/sd/x"), (200, data))

    def test_fills_the_window_and_no_more(self):
        self.pipe.pay_every = bh.WINDOW                      # BlePipe checks "no more"
        self.assertEqual(self.upload(bytes(100000))[0], 200)
        self.assertEqual(self.pipe.most, bh.WINDOW)

    def test_lost_pieces_are_noticed(self):
        self.pipe.lose = lambda kind, n: kind == bh.T_REQ_BODY and n == 3
        with self.assertRaises(LinkError):
            self.upload(bytes(50000))
        self.assertNotIn("/sd/x", self.device.files)
        self.device.files["/sd/x"] = bytes(9000)
        self.pipe.lose = lambda kind, n: kind == "out" and n == 2
        with self.assertRaises(LinkError):
            self.link.request("GET", "/api/fs/download?path=/sd/x")

    def test_silence_and_a_dropped_link(self):
        self.pipe.stall, self.link.silence = True, 0.05
        with self.assertRaisesRegex(LinkError, "stopped answering"):
            self.upload(bytes(50000))

        async def drop():
            async def write(_c):
                t.lost()
            t = bh.Tunnel(write)
            await t.request("GET", "/api/info")
        with self.assertRaisesRegex(LinkError, "dropped"):
            asyncio.run(drop())

    def test_refusal_passes_through(self):
        self.assertEqual(self.link.request("GET", "/api/nothing")[0], 404)

    def test_stray_bytes_and_old_answers(self):
        d = bh.Deframer()
        good = bh.frame(3, 0, 7, b"hello")
        self.assertEqual(d.feed(b"\x00W\x09" + good[:5]), [])
        self.assertEqual(d.feed(good[5:] + b"\x57"), [(3, 0, 7, b"hello")])

    @unittest.skipUnless(sys.platform == "win32" and bh.available(), "Windows with bleak only")
    def test_windows_part_loads(self):
        self.assertTrue(bh.check_windows_parts())


class WicanTest(unittest.TestCase):
    """Over HTTP, without running a script."""

    def setUp(self):
        self.device = PretendDevice()
        self.server = Server(self.device)
        self.addCleanup(self.server.close)
        self.c = Wican(WifiLink(self.server.host, timeout=5), sleep=lambda s: None)
        self.said = []

    def test_find(self):
        with mock.patch.object(wican_link, "ACCESS_POINT", self.server.host), \
                mock.patch.object(bh, "available", lambda: True), \
                mock.patch.object(bh, "nearby", lambda s: [("AA:BB:CC:DD:EE:01", "WiC_" + DEVICE_ID, [])]), \
                mock.patch.object(wican_link, "_wifi_id", lambda h, real=wican_link._wifi_id:
                                  real(h) if h == self.server.host else None):
            found, note = elm_link.find()
        self.assertEqual([a.label for a in found], ["WiCAN Pro E349 (Bluetooth)", "WiCAN Pro E349 (Wi-Fi)"])
        self.assertEqual(note, "")
        for a in found:
            self.assertEqual(WirelessAdapter.from_saved(a.saved()), a)
        self.assertIsNone(WirelessAdapter.from_saved({"kind": "x"}))

    def test_find_without_bluetooth(self):
        def broken(_s):
            raise LinkError("Bluetooth is off")
        with mock.patch.object(wican_link, "ACCESS_POINT", self.server.host), \
                mock.patch.object(bh, "available", lambda: True), mock.patch.object(bh, "nearby", broken):
            found, note = elm_link.find()
        self.assertEqual([a.kind for a in found], ["wifi"])
        self.assertIn("Bluetooth is off", note)

    def test_settings(self):
        self.assertEqual(self.c.wrong_settings(), [
            "Script engine: on", "Allow ECU flashing: on", "Longest script run: 1 hour", "CAN: on",
            "A 10 second timer for the rule below",
            "A rule that wakes the car after a job, also when this PC is gone",
            "J2534 adapter: on, for everything besides reading, flashing and logging",
            "J2534 adapter over your home Wi-Fi: on. Anything on that network can then reach the car through the WiCAN"])
        self.c.fix_settings(self.said.append)
        self.assertEqual(self.device.boots, 2)
        self.assertEqual(self.c.wrong_settings(), [])
        self.assertIs(self.device.applied["script_engine"]["exclusive"], True)       # the rest is kept
        rules = self.device.applied["event_manager"]
        self.assertEqual([r["name"] for r in rules["rules"]], ["mine", "NoDiCE wake"])     # the user's too
        self.assertEqual([t["name"] for t in rules["timers"]], ["beat", "nodice"])

    def test_a_rule_that_was_changed_is_put_right(self):
        self.device.set_up()
        for page in (self.device.stored, self.device.applied):
            page["event_manager"]["rules"] = [dict(wican_link.RULE, enabled=False)]
        self.assertEqual(len(self.c.wrong_settings()), 1)
        self.c.fix_settings(self.said.append)
        self.assertEqual(self.device.applied["event_manager"]["rules"], [wican_link.RULE])

    def test_settings_saved_but_not_in_use_yet(self):
        self.device.set_up()
        self.device.applied["can_manager"]["enabled"] = False
        self.assertEqual(self.c.wrong_settings(), ["Restart, so that saved settings take effect"])
        self.c.fix_settings(self.said.append)
        self.assertEqual(self.device.boots, 2)

    def test_only_what_is_wrong_is_changed(self):
        self.device.set_up()
        for page in (self.device.stored, self.device.applied):
            page["script_engine"]["max_runtime_ms"] = 900000
            page["can_manager"]["baud"] = "250"
        self.c.fix_settings(self.said.append)
        self.assertEqual(self.device.applied["script_engine"]["max_runtime_ms"], 3600000)
        self.assertIs(self.device.applied["script_engine"]["cli"], True)
        self.assertEqual(self.device.applied["can_manager"]["baud"], "500")

    def test_password(self):
        self.device.password = "secret"
        with self.assertRaises(PasswordNeeded):
            self.c.status()
        with self.assertRaises(PasswordNeeded):
            self.c.login("wrong")
        self.c.login("secret")
        self.assertFalse(self.c.status()["running"])
        self.c.fix_settings(self.said.append)                # the restart ends the login
        self.assertEqual(self.c.wrong_settings(), [])
        self.assertEqual(wican_link._wifi_id(self.server.host), "")

    def test_old_firmware(self):
        self.device.handle = lambda *a: (404, b"{}", None)
        with self.assertRaisesRegex(WicanError, "beta.17"):
            self.c.status()

    def job(self):
        n = sum(p.startswith(wican_link.JOB + ".") and p != wican_link.STAMP for p in self.device.files)
        return b"".join(self.device.files[f"{wican_link.JOB}.{i}"] for i in range(n))

    def test_send(self):
        seen = []
        self.assertTrue(self.c.send_job(SMALL_NEW, self.said.append, lambda d, t: seen.append((d, t))))
        self.assertEqual(self.job(), wican.build_job(SMALL_NEW))
        self.assertEqual(seen, sorted(seen))
        self.assertEqual(*seen[-1])
        # the same file again: nothing to send. Another one: everything.
        n = len(self.device.uploads)
        self.c.send_job(SMALL_NEW, self.said.append, lambda d, t: None)
        self.assertEqual(len(self.device.uploads), n)
        self.c.send_job(SMALL_OLD, self.said.append, lambda d, t: None)
        self.assertGreater(len(self.device.uploads), n + 3)

    def test_full_image_stays_under_the_file_limit(self):
        job = wican.build_job(os.urandom(0x200000))
        self.assertGreater(len(job), 2 * 1024 * 1024)        # why it goes in parts
        self.assertTrue(self.c.send_job(os.urandom(0x200000), quiet, lambda d, t: None))

    def test_send_with_a_bad_connection(self):
        n = [0]

        def cut(method, path):
            n[0] += 1
            return {0: True, 3: "after"}.get(n[0] % 5, False)
        self.server.cut = cut
        self.assertTrue(self.c.send_job(SMALL_NEW, self.said.append, lambda d, t: None))
        self.server.cut = lambda m, p: False
        self.assertTrue(any("Trying again" in s for s in self.said))
        self.assertEqual(self.job(), wican.build_job(SMALL_NEW))

    def test_send_cut_off_is_not_taken_for_complete(self):
        self.c.send_job(SMALL_NEW, quiet, lambda d, t: None)
        self.server.cut = lambda m, p: p.endswith("job.2")
        with self.assertRaises(LinkError):
            self.c.send_job(SMALL_OLD, quiet, lambda d, t: None)
        self.server.cut = lambda m, p: False
        n = len(self.device.uploads)
        self.c.send_job(SMALL_NEW, quiet, lambda d, t: None)
        self.assertGreater(len(self.device.uploads), n + 3)

    def test_stop_while_sending(self):
        self.assertFalse(self.c.send_job(SMALL_NEW, quiet, lambda d, t: None, lambda: True))


@unittest.skipUnless(READY, "needs a C compiler and the script language (make -C firmware/wican)")
class WholeWayTest(unittest.TestCase):
    def begin(self, link=None):
        self.ecu = SimEcu(SMALL_OLD)
        self.addCleanup(self.ecu.close)
        self.device = PretendDevice(self.ecu)
        self.device.set_up()
        self.server = Server(self.device)
        self.addCleanup(self.server.close)
        self.c = Wican(link(self.device) if link else WifiLink(self.server.host, timeout=5))
        self.c.POLL_S = self.c.RETRY_S = 0.02
        self.said, self.bar = [], []

    def go(self, mode="flash", stop=lambda: False):
        self.assertTrue(self.c.send_job(SMALL_NEW, quiet, lambda d, t: None))
        run = self.c.start(mode)
        self.c.follow(run, self.said.append, quiet, lambda d, t: self.bar.append((d, t)), stop)

    def test_flash(self):
        for name, link in (("Wi-Fi", None), ("Bluetooth", lambda d: PipeLink(BlePipe(d)))):
            with self.subTest(name):
                self.begin(link)
                self.go()
                self.assertEqual(self.ecu.flash(), SMALL_NEW)
                self.assertIn("2 of 29 blocks differ", self.said)
                self.assertIn("Writing", self.said)
                self.assertEqual(*self.bar[-1])

    def test_flash_with_volvos_loader(self):
        self.begin()
        self.ecu = self.device.ecu = StockEcu(TINY_OLD)
        self.addCleanup(self.ecu.close)
        car = Car(self.ecu)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "tune.bin")
            with open(path, "wb") as fh:
                fh.write(TINY_NEW)
            plan = operations.flash_plan(0x7A, path, start=0x20000)
        job = wican.build_stock_job(plan["chunks"], plan["sbl"].chunks, plan["start"])
        self.assertTrue(self.c.send_job(None, quiet, lambda d, t: None, job=job))
        self.c.follow(self.c.start("flash"), self.said.append, quiet,
                      lambda d, t: self.bar.append((d, t)))
        self.assertIn("done: written and verified", self.said)
        self.assertEqual(self.ecu.flash(), TINY_NEW)
        self.assertAwake(car)
        # The other loader's job for the same file is another job.
        n = len(self.device.uploads)
        self.c.send_job(TINY_NEW, quiet, lambda d, t: None)
        self.assertGreater(len(self.device.uploads), n)

    def catch(self, power_on, stop=lambda: False, seconds=2):
        """Wait for power-up, with an ECU that is there (or not)."""
        self.begin()
        self.c._put_wake_script()
        if not power_on:
            self.ecu._pbl = lambda d: None
        car = Car(self.ecu)
        with mock.patch.object(operations, "POWER_UP_S", seconds):
            return self.c.wait_for_power_up(self.said.append, stop), car

    def test_wait_for_power_up(self):
        got, car = self.catch(True)
        self.assertTrue(got)
        self.assertIn("Caught it", self.said[-1])
        self.device.tick()
        self.assertEqual((car.wakes, car.body_wakes), (0, 0))      # that would restart the ECU

    def test_wait_for_power_up_missed_or_stopped(self):
        got, car = self.catch(False)
        self.assertFalse(got)
        self.assertIn("didn't answer", self.said[-1])
        self.assertEqual((car.asleep, car.body_asleep, car.body_alone), (False, False, False))
        got, car = self.catch(False, stop=lambda: True, seconds=10 ** 6)
        self.assertFalse(got)
        self.assertEqual(self.said[-1], "Stopped.")
        self.assertFalse(car.asleep)

    def test_compare_changes_nothing(self):
        self.begin()
        self.go("compare")
        self.assertIn("nothing was changed", self.said)
        self.assertEqual(self.ecu.flash(), SMALL_OLD)

    def test_in_a_car(self):
        self.begin()
        car = Car(self.ecu)
        self.go()                                            # just like that: no second question
        self.assertEqual(self.ecu.flash(), SMALL_NEW)
        self.assertAwake(car)
        self.assertIn("Woke the buses (HS + MS).", self.said)
        self.assertRegex(" ".join(self.said), r"Set the dashboard clock to \d\d:\d\d\.")
        self.assertEqual([d[:4] for b, d in self.device.can_sent if b == "ms"][-3:], [b"\xCF\x51\xB0\x07"] * 3)

    def restarted_ecu(self):
        """The wake-up also restarted the ECU: half written, so it stays in its own bootloader."""
        half = self.ecu.flash()
        self.assertNotIn(half, (SMALL_OLD, SMALL_NEW))
        self.assertNotEqual(half[MARKER:MARKER + 4], b"\x12\x34\x56\x78")
        self.ecu = self.device.ecu = SimEcu(half)
        self.addCleanup(self.ecu.close)
        return Car(self.ecu)

    def assertAwake(self, car):
        self.assertGreater(car.body_sleeps, 0)
        self.assertEqual((car.asleep, car.body_asleep, car.body_alone), (False, False, False))

    def test_the_pc_goes_away_and_the_car_wakes_all_the_same(self):
        self.begin()
        car = Car(self.ecu)
        self.c.send_job(SMALL_NEW, quiet, lambda d, t: None)
        run = self.c.start("flash")
        self.assertFalse(self.device.tick())                 # not while it works
        self.device.thread.join(60)
        self.assertTrue(car.asleep and car.body_asleep)
        self.assertTrue(self.device.tick())
        self.assertAwake(car)
        self.assertEqual(self.ecu.flash(), SMALL_NEW)
        self.c.follow(run, self.said.append, quiet, lambda d, t: None)      # back again: it still says how it went
        self.assertIn("2 of 29 blocks differ", self.said)

    def test_a_flash_that_fails_wakes_the_car(self):
        self.begin()
        self.ecu.close()
        self.ecu = self.device.ecu = SimEcu(SMALL_OLD, env={"SIM_FAIL_PROGRAM": str(0x50020)})
        self.addCleanup(self.ecu.close)
        car = Car(self.ecu)
        with self.assertRaisesRegex(WicanError, "^The WiCAN stopped: block 0x50000 could not be written"):
            self.go()
        self.assertAwake(car)

    def test_start_while_the_wake_rule_runs(self):
        self.begin()
        real, times = self.device._start, []

        def start(doc):
            times.append(1)
            return (409, {"error": "busy or script_engine disabled"}) if len(times) < 3 else real(doc)
        self.device._start = start
        self.c._sleep = lambda s: None
        self.c.start("compare") if self.c.send_job(SMALL_NEW, quiet, lambda d, t: None) else None
        self.assertEqual((len(times), self.device.run), (3, 1))
        self.device.thread.join(20)

    def read(self, regions, stop=lambda: False):
        return self.c.read_ecu(regions, self.said.append, quiet, lambda d, t: self.bar.append((d, t)), stop)

    def test_read(self):
        for name, link in (("Wi-Fi", None), ("Bluetooth", lambda d: PipeLink(BlePipe(d)))):
            with self.subTest(name):
                self.begin(link)
                got = self.read([(0x1000, 0x2000), (0x30000, 0x30000 + wican.PART + 0x700)])
                self.assertEqual(got, {0x1000: SMALL_OLD[0x1000:0x2000], 0x30000: SMALL_OLD[0x30000:0x50000],
                                       0x50000: SMALL_OLD[0x50000:0x50700]})
                self.assertEqual(*self.bar[-1])
                self.assertFalse(any("#part" in s for s in self.said))
                self.assertEqual(self.ecu.flash(), SMALL_OLD)

    def test_read_with_volvos_loader(self):
        for name, limit in (("in one go", wican_link.READ_MS), ("in more runs", 0)):
            with self.subTest(name), mock.patch.object(wican_link, "READ_MS", limit):
                self.begin()
                self.said.clear()
                self.ecu = self.device.ecu = StockEcu(TINY_OLD)
                self.addCleanup(self.ecu.close)
                car = Car(self.ecu)
                got = self.c.read_ecu([(0x20000, 0x20203), (0x40000, 0x40100)], self.said.append, quiet,
                                      lambda d, t: self.bar.append((d, t)), stock=STOCK.chunks)
                self.assertEqual(got, {0x20000: TINY_OLD[0x20000:0x20203], 0x40000: TINY_OLD[0x40000:0x40100]})
                self.assertEqual(self.bar[-1], (0x303, 0x303))
                self.assertFalse(any(s.startswith("#") for s in self.said))
                self.assertEqual(any("starts again" in s for s in self.said), limit == 0)
                self.assertAwake(car)

    def test_read_leaves_a_flash_job_alone(self):
        self.begin()
        self.c.send_job(SMALL_NEW, quiet, lambda d, t: None)
        self.read([(0, 0x100)])
        n = len(self.device.uploads)
        self.c.send_job(SMALL_NEW, self.said.append, lambda d, t: None)
        self.assertEqual(len(self.device.uploads), n)        # still there, still complete
        self.assertIn("The WiCAN already has this file.", self.said)

    def test_read_that_arrives_damaged(self):
        self.begin()
        real, times = self.device.handle, []

        def handle(method, target, *a):
            status, out, cookie = real(method, target, *a)
            if "read.0" in target:
                times.append(1)
                if len(times) == 1:
                    out = b"\0" + out[1:]
            return status, out, cookie
        self.device.handle = handle
        self.assertEqual(self.read([(0x1000, 0x1100)]), {0x1000: SMALL_OLD[0x1000:0x1100]})
        self.assertEqual(len(times), 2)

    def test_stopping_a_read_wakes_the_car(self):
        self.begin()
        car = Car(self.ecu)
        with self.assertRaisesRegex(WicanError, "^Stopped. Nothing was changed on the ECU.$"):
            self.read([(0, 0x100000)], lambda: self.device.running and self.device.wican.progress[0] > 5000)
        self.assertAwake(car)
        self.assertEqual({b for b, _d in self.device.can_sent}, {"can", "ms"})
        self.assertEqual(self.ecu.proc.wait(5), 0)           # out of the loader: it restarted

    def test_wake(self):
        self.begin()
        self.assertEqual(self.c.wake(), ["HS", "MS"])
        self.assertEqual([d[:2] for b, d in self.device.can_sent if b == "ms"], [b"\xFF\xC8"] * 2)
        self.assertEqual(self.device.can_sent[0][0], "ms")   # the body bus is never the last one asleep
        self.c._sleep = lambda s: None
        self.device.bus_ok = False
        with self.assertRaisesRegex(WicanError, "ignition"):
            self.c.wake()

    def test_power_saving_is_held_off(self):
        self.begin()
        self.c.send_job(SMALL_NEW, quiet, lambda d, t: None)
        self.assertGreaterEqual(self.device.awake_s, 3600)
        self.device.awake_s = 0
        self.c.start("compare")
        self.assertGreaterEqual(self.device.awake_s, 3600)
        self.device.thread.join(20)

    def test_battery_voltage(self):
        self.begin()
        self.assertEqual(self.c.volts(), 13.6)
        self.device.volts = 0                                # not measured yet
        self.assertIsNone(self.c.volts())

    def test_connection_drops_during_the_flash(self):
        self.begin()
        n = [0]

        def cut(_method, path):
            n[0] += "status" in path
            return "status" in path and 3 < n[0] < 12
        self.server.cut = cut
        self.go()
        self.assertTrue(any("carries on by itself" in s for s in self.said))
        self.assertIn("Connected again.", self.said)
        self.assertEqual(self.ecu.flash(), SMALL_NEW)

    def test_answer_to_start_gets_lost(self):
        self.begin()
        self.server.cut = lambda m, p: "after" if p == "/api/scripts/run" else False
        self.go()
        self.assertEqual(self.device.run, 1)                 # started once, not twice
        self.assertEqual(self.ecu.flash(), SMALL_NEW)

    def test_start_never_arrives(self):
        self.begin()
        self.server.cut = lambda m, p: p == "/api/scripts/run"
        with self.assertRaises(LinkError):
            self.go()
        self.assertEqual(self.device.run, 0)

    def test_restart_part_way_then_again(self):
        self.begin()
        car = Car(self.ecu)
        n = [0]

        def hook(w):
            def on_send(data):
                # Counted from the first write (the erase before it is done), so the
                # length of the loader that is uploaded first doesn't matter.
                n[0] += bool(n[0]) or bytes(data[:2]) == b"\x7A\x38"
                if n[0] == 250:
                    self.device.restart()
                    raise wican_host_unplugged()
            w.on_send = on_send
        self.device.hook = hook
        with self.assertRaisesRegex(WicanError, "restarted"):
            self.go()
        self.device.thread.join(20)
        self.assertAwake(car)                                # it was locked, so NoDiCE opened it
        self.device.hook = lambda w: None
        car = self.restarted_ecu()
        self.go()
        self.assertAwake(car)
        self.assertEqual(self.ecu.flash(), SMALL_NEW)

    def test_damaged_job_is_sent_again(self):
        self.begin()
        self.c.send_job(SMALL_NEW, quiet, lambda d, t: None)
        self.device.files[wican_link.JOB + ".1"] = bytes(wican.PART)
        with self.assertRaisesRegex(WicanError, "send it again"):
            self.go()
        self.go()
        self.assertEqual(self.ecu.flash(), SMALL_NEW)

    def test_stop(self):
        self.begin()
        car = Car(self.ecu)
        with self.assertRaisesRegex(WicanError, "stopped on request"):
            self.go(stop=lambda: bool(self.device.running and self.device.wican.committed))
        self.assertAwake(car)
        self.restarted_ecu()
        self.go()                                            # and it can be finished
        self.assertEqual(self.ecu.flash(), SMALL_NEW)


def wican_host_unplugged():
    from tests.wican_host import Unplugged
    return Unplugged()


if __name__ == "__main__":
    unittest.main()
