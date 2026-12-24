"""The WiCAN as an ordinary adapter (nodice/wican_j2534.py): the same jobs as
with a wired one, over real sockets, against a pretend WiCAN and car."""

import asyncio
import os
import random
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from nodice import ble_http, obd, operations, vbatt, wican_j2534, wican_link
from nodice.can.frame import CanFrame
from nodice.j2534 import constants as c
from nodice.j2534 import shared
from nodice.j2534.errors import J2534Error
from nodice.platforms import haldex_p1, p1, registry
from nodice.wican_link import Wican, WirelessAdapter

from tests.wican_host import StockEcu
from tests.wican_adapter_host import REPLY_ID, AdapterServer, BusCar, ChipSide, J2534Side
from tests.wican_server import DEVICE_ID, BlePipe, PretendDevice

VIN = b"YV1MW682X72123456"


def d2_car():
    car = BusCar()
    car.modules["hs"] = {0x50: {b"\xB9\xFB": VIN},
                         0x7A: {b"\xAE\x11": bytes.fromhex("740C"), b"\xAF\x11": b"\0", b"\xB9\xF0": b"30711111"}}
    car.modules["ms"] = {0x51: {b"\xB9\xF0": b"DIM 1", b"\xB0\x07\x01\xFF": b"", b"\xAE\x11": bytes.fromhex("E001")}}
    car.chatter = {"hs": [(0x01A0600A, bytes(range(8)))], "ms": [(0x02104136, bytes(8)), (0x00400066, b"\1\2\3")]}
    return car


class Base(unittest.TestCase):
    def setUp(self):
        self.car = d2_car()
        self.server = AdapterServer(self.car)
        self.server.device.set_up()
        self.addCleanup(self.server.close)
        self.adapter = WirelessAdapter("wifi", DEVICE_ID, self.server.host)
        self.addCleanup(wican_link.PASSWORDS.clear)
        self.addCleanup(wican_link.chip_free_at.clear)
        self.addCleanup(lambda: self.assertFalse(shared.is_open(self.adapter)))
        self.said = []
        patch = mock.patch.object(operations, "_new_recorder", lambda *a, **k: None)
        patch.start(); self.addCleanup(patch.stop)


class EngineBus(Base):
    def test_every_d2_button(self):
        a = self.adapter
        self.assertTrue(operations.test_connection(a)["ok"])
        res = operations.read_identity(a, on_status=self.said.append, platform="P1")
        self.assertEqual(res["vin"], VIN.decode())
        self.assertIn("ecu_raw", res)
        self.assertTrue(operations.read_volvo_dtcs(a))
        operations.clear_volvo_dtcs(a)
        self.assertIn(("hs", 0xFFFFE, bytes.fromhex("CB7AAF1100000000"), True), self.car.got)
        info = operations.identify_adapter(a)
        self.assertEqual((info["firmware"], info["api"]), ("6.0.0", "04.04"))
        self.assertEqual(self.server.sessions[-1].channels, {})

    def test_haldex_checksum_read(self):
        """The whole job over this adapter: only these commands, and the car is woken at the end."""
        memory, usual, at = bytes([0xFA] + list(range(1, 64))), self.car.frame, [0]

        def frame(bus, can_id, data, wide):
            out = usual(bus, can_id, data, wide)
            if out is None or bus != "hs" or data[0] != 0x1A:
                return out
            if data[1] == 0x9C:
                at[0] = int.from_bytes(data[2:6], "big")
            answer = {0xC0: b"\xC6", 0x9C: b"\x9C", 0xB4: b"\xB1" + memory[at[0]:at[0] + 1]}[data[1]]
            return [(0x00C00021, (b"\x1A" + answer).ljust(8, b"\0"))]
        self.car.frame = frame
        a = self.adapter
        res = operations.read_haldex_flash(a, on_status=self.said.append)
        self.assertEqual((res["data"], res["bailed"]), (memory, False))
        sent = [d[:2] for _b, _i, d, _w in self.car.got]
        self.assertEqual({d for d in sent if d[0] == 0x1A}, {b"\x1A\xC0", b"\x1A\x9C", b"\x1A\xB4"})
        first, last = sent.index(b"\x1A\xC0"), len(sent) - sent[::-1].index(b"\x1A\xB4")
        self.assertIn(b"\xFF\x86", sent[:first])
        self.assertNotIn(b"\xFF\xC8", sent[:last])
        self.assertIn(b"\xFF\xC8", sent[last:])

    def test_haldex_scan_only_asks(self):
        dem = {b"\xA6\x00\x02\x01": b"\x14", b"\xA6\x00\x06\x01": bytes(range(8)), b"\xA6\x00\x15\x01": b"\x12\x34"}
        a = self.adapter
        self.car.modules["hs"][0x1A] = dem
        res = operations.sweep_haldex_ids(a, ids=[1, 2, 3, 6, 0x15], on_status=self.said.append)
        self.assertEqual([i for i, _raw, _label in res["found"]], [2, 6, 0x15])
        self.assertEqual((res["empty"], res["errors"], res["tried"]), ([1, 3], [], 5))
        self.assertEqual({(d[0] & 0xC0, d[1:4], d[5]) for _b, _i, d, _w in self.car.got if d[1] == 0x1A},
                         {(0xC0, b"\x1A\xA6\x00", 1)})

    def test_obd_codes_with_11_bit_ids(self):
        self.car.obd = {(0x7DF, b"\2\1\0"): [(0x7E8, bytes.fromhex("0641 00FFFFFFFFAA".replace(" ", "")))],
                        (0x7E0, b"\2\1\0"): [(0x7E8, bytes.fromhex("064100FFFFFFFFAA"))]}
        lib = shared.acquire(self.adapter)
        try:
            ch = lib.connect(c.CAN, 0, 500000)
            ch.start_pass_filter([0, 0, 7, 0xF8], [0, 0, 7, 0xE8])
            ch.write(0x7DF, bytes.fromhex("0201000000000000"), extended=False)
            self.assertEqual(ch.read(timeout=500)[0][0], 0x7E8)
            self.assertEqual(self.car.got[-1][3], False)
            ch.disconnect()
        finally:
            shared.release(lib)
        self.assertIsInstance(obd.read_all(self.adapter), dict)

    def test_haldex_channels_are_logged_by_listening(self):
        pressure = haldex_p1.BY_NAME["Haldex clutch pressure"]
        self.car.chatter["hs"] = [(pressure.can_id, bytes([0, 0, 0, 0, 0, 0, 2, 0x1C]))]
        session = operations.logger_session(self.adapter, haldex_p1.log_parameters(), None, platform="P1")
        self.assertIsInstance(session, operations.HaldexLoggerSession)
        seen, end = [], time.monotonic() + 10
        session.run(on_values=seen.append, on_status=self.said.append, csv_control=lambda: None,
                    should_stop=lambda: len(seen) > 5 or time.monotonic() > end)
        self.assertGreater(len(seen), 5)
        self.assertGreater(seen[-1]["Haldex clutch pressure"], 0)
        self.assertEqual(self.car.got, [], "it only listens")

    def test_the_gearbox_computer_the_wired_way(self):
        from nodice.platforms import tcu_aw55 as tcu
        from tests.test_tcu import FakeTcu, image
        box, usual = FakeTcu(image(1), biggest=64), self.car.frame

        def frame(bus, can_id, data, wide):
            if bus != "hs" or can_id != 0xFFFFE or not (data[0] == tcu.TCM or data[1] == tcu.TCM):
                return usual(bus, can_id, data, wide)
            box.queue.clear(); box.send(CanFrame(can_id, data, extended=True))
            return [(0x01200021, bytes(d)) for d in box.queue]
        self.car.frame = frame
        with tempfile.TemporaryDirectory() as folder:
            out = os.path.join(folder, "tcu.bin")
            res = operations.read_tcu(self.adapter, [(0x8000, 0x8200)], out, platform="P1")
            with open(res["path"], "rb") as fh:
                self.assertEqual(fh.read(), bytes(box.mem[0x8000:0x8200]))
            session = operations.logger_session(self.adapter, tcu.log_parameters(), None, "P1")
            with session._open() as conn:
                session._register(conn.can)
                raw = dict(zip((p.name for p in session.parameters), session._poll(conn.can)))
            self.assertEqual((raw["TCU gear"], raw["TCU selector"], raw["TCU gear ratio"]), (1, 3, 2600))
            new = image(2)
            with open(out, "wb") as fh:
                fh.write(new)
            with mock.patch.object(operations.tcu_aw55, "flash_chunks", return_value=[(0x8000, new[0x8000:0x8100])]), \
                    mock.patch.object(operations, "_wake_buses"):
                operations.flash_firmware(self.adapter, tcu.TCM, out, platform="P1")
        self.assertEqual(box.erased, [0x8000])
        self.assertEqual(bytes(box.mem[0x8000:0x8100]), new[0x8000:0x8100])

    def test_big_batches_are_cut_up(self):
        with shared.acquire(self.adapter) as lib:
            _ch, can = p1.open_d2_channel(lib)
            can.send_many([CanFrame(0xFFFFE, bytes([0x88, i & 0xFF]), extended=True) for i in range(250)])
            self.assertEqual([d[1] for _b, _i, d, _w in self.car.got], [i & 0xFF for i in range(250)])
            self.assertEqual(self.server.sessions[-1].kinds.count(0x10), 3)
            shared.release(lib)

    def test_time_stamps_are_the_wicans(self):
        with mock.patch.object(operations, "TIMING_SECONDS", 1, create=True):
            lib = shared.acquire(self.adapter)
            ch, _can = p1.open_d2_channel(lib, pass_all=True)
            time.sleep(0.2)
            stamps = [t for _i, _d, t in ch.read_timed(timeout=500)]
            shared.release(lib)
        self.assertTrue(len(stamps) > 1 and all(b - a == 1000 for a, b in zip(stamps, stamps[1:])))

    def test_battery_is_read_only_while_open(self):
        self.assertIsNone(vbatt.read_once(self.adapter, open_if_idle=False))
        lib = shared.acquire(self.adapter)
        try:
            self.assertEqual(vbatt.read_once(self.adapter, open_if_idle=False), 12.35)
        finally:
            shared.release(lib)

    def test_other_speeds_pins_and_protocols_say_so(self):
        lib = shared.acquire(self.adapter)
        try:
            for go, code in ((lambda: lib.connect(c.CAN, 0, 250000), 0x19),
                             (lambda: lib.connect(c.CAN_CH1, 0, 125000), 0x03),
                             (lambda: lib.connect(c.CAN, c.PHYSICAL_CHANNEL, 125000), 0x06),
                             (lambda: lib.connect(c.CAN_PS, 0, 125000).set_config([(c.J1962_PINS, 0x0B03)]), 0x13)):
                with self.assertRaises(J2534Error) as e:
                    go()
                self.assertEqual(e.exception.code, code)
            self.assertEqual(lib.connect(c.CAN, 0, 500000).channel_id, 1)
        finally:
            shared.release(lib)

    def test_link_drops_in_the_middle(self):
        with self.assertRaisesRegex(J2534Error, "Lost the WiCAN"), \
                operations.D2Connection(self.adapter, pass_all=True) as conn:
            conn.can.receive(timeout_ms=500)
            self.server.drop()
            end = time.monotonic() + 5
            while time.monotonic() < end:
                conn.can.receive(timeout_ms=50)
        self.assertTrue(operations.test_connection(self.adapter)["ok"], "and it opens again")

    def test_password(self):
        self.server.device.password = "abc"
        with self.assertRaisesRegex(J2534Error, "password"):
            operations.test_connection(self.adapter)
        wican_link.PASSWORDS[self.adapter] = "abc"
        self.assertTrue(operations.test_connection(self.adapter)["ok"])
        self.assertEqual(operations.read_module_dtcs(self.adapter, None, (0x51, "Dash", "ms"))["raw"],
                         bytes.fromhex("E001"))

    def test_the_wican_stays_awake_while_its_open(self):
        lib = shared.acquire(self.adapter)
        self.assertEqual(self.server.device.awake_s, wican_link.AWAKE_S)
        self.server.device.awake_s = 0
        ch, _can = p1.open_d2_channel(lib)
        ch.read(timeout=1)
        self.assertEqual(self.server.device.awake_s, 0)
        lib._renew = 0
        ch.read(timeout=1)
        self.assertEqual(self.server.device.awake_s, wican_link.AWAKE_S)
        shared.release(lib)
        self.assertEqual(self.server.device.awake_s, 60)

    def test_stock_read_the_wired_way(self):
        """The wired tool's own code, for when the WiCAN's script isn't used."""
        flash = (b"\xFF" * 0x20000 + random.Random(1).randbytes(0x400)).ljust(p1.ME9_FULL_IMAGE_SIZE, b"\xFF")
        ecu = StockEcu(flash)
        real = self.car.frame

        def frame(bus, can_id, data, wide):
            out = real(bus, can_id, data, wide)
            if bus == "hs" and out == []:
                ecu.send(CanFrame(can_id, data, extended=wide))
                out = [(f.can_id, bytes(f.data)) for f in ecu.receive(64, 0)]
            return out
        self.car.frame, self.car.chatter = frame, {"hs": [], "ms": []}
        with tempfile.TemporaryDirectory() as home:
            path = os.path.join(home, "read.bin")
            operations.dump_regions(self.adapter, 0x7A, [(0x20000, 0x20100)], path, None, platform="P1",
                                    on_status=self.said.append)
            with open(path, "rb") as fh:
                self.assertEqual(fh.read(), flash[0x20000:0x20100])

    def test_a_lent_connection_is_used_and_kept(self):
        client = self.adapter.open()
        with mock.patch.object(WirelessAdapter, "connect", side_effect=AssertionError("opened twice")):
            with wican_j2534.lent(self.adapter, client):
                self.assertTrue(operations.test_connection(self.adapter)["ok"])
        self.assertEqual(client.info()["device_id"], DEVICE_ID)
        with mock.patch.object(client, "close") as closed:
            with self.assertRaises(ZeroDivisionError), wican_j2534.lent(self.adapter, client):
                1 / 0
            self.assertFalse(closed.called)


class BodyBus(Base):
    def test_set_clock_hears_the_dash(self):
        diag = operations.set_clock(self.adapter, None, self.said.append)
        self.assertEqual(diag["dim_ident"][0], "ok")
        self.assertEqual([r[0] for r in diag["time_replies"]], ["ok"] * 3)
        self.assertGreater(diag["chatter_before_wake"], 10)
        self.assertEqual(diag["ids_heard"], 2)
        sent = [(b, d) for b, _i, d, _w in self.car.got]
        self.assertIn(("ms", bytes.fromhex("FFC8000000000000")), sent)
        self.assertIn(("hs", bytes.fromhex("FFC8000000000000")), sent)
        self.assertEqual(sum(b == "ms" and d[:5] == bytes.fromhex("CF51B00701") for b, d in sent), 3)

    def test_the_chip_is_left_as_it_was(self):
        operations.read_module_dtcs(self.adapter, None, (0x51, "Dash", "ms"))
        end = time.monotonic() + 2
        while self.server.chips[0].words[-1] != "VTSET_CAN B" and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual(self.server.chips[0].words[-4:], ["ATCAF1", "ATCRA", "ATTP6", "VTSET_CAN B"])
        self.assertEqual(self.server.pongs, [b"ping"])
        # It stays ours for a while, so the WiCAN's own sends have to wait.
        client, waited = self.adapter.open(), []
        client._sleep = waited.append
        client.wake(); client.wake()
        self.assertEqual(len(waited), 1)
        self.assertTrue(9 < waited[0] <= wican_link.CHIP_HOLD_S)

    def test_module_that_isnt_there(self):
        self.car.chatter["ms"] = []
        with self.assertRaisesRegex(RuntimeError, "No response from Seat on the body"):
            operations.read_module_dtcs(self.adapter, None, (0x2E, "Seat", "ms"))

    def test_bus_that_has_to_wake_up_and_no_bus(self):
        self.car.asleep = 2
        self.assertTrue(operations.read_module_dtcs(self.adapter, None, (0x51, "Dash", "ms"))["raw"])
        self.car.dead = {"ms"}
        with self.assertRaisesRegex(J2534Error, "acknowledged"):
            operations.read_module_dtcs(self.adapter, None, (0x51, "Dash", "ms"))

    def test_listen_and_find_body_bus(self):
        from nodice import bus_finder
        got = bus_finder.listen_body_bus(self.adapter, seconds=1.5, on_status=self.said.append)
        self.assertGreater(got["frames"], 60)
        self.assertEqual(got["ids"][0x00400066]["last"], b"\1\2\3")
        self.assertTrue(any("WORKS" in s for s in self.said), self.said)
        found = bus_finder.find_body_bus(self.adapter, on_status=self.said.append, listen_s=0.4)
        self.assertGreater(found[1]["frames"], 30)
        self.assertIn('WORKS when opened as "MS alone', self.said[-1])

    def test_can_bus_page_on_both_buses(self):
        session, seen, stop = operations.BusSession(self.adapter), [], threading.Event()
        t = threading.Thread(target=session.run, args=(seen.extend, stop.is_set, self.said.append))
        t.start()
        session.send(0xFFFFE, bytes.fromhex("CB51B9F000000000"), bus="MS")
        session.send(0x1FFFFFFE, b"\1", bus="MS")
        time.sleep(2)
        stop.set(); t.join(10)
        self.assertFalse(t.is_alive())
        self.assertEqual(session.ms_error, None)
        self.assertEqual([g[1:] for g in self.car.got],
                         [(0xFFFFE, bytes.fromhex("CB51B9F000000000"), True),
                          (0x1FFFFFFE, b"\1", True)])
        heard = {(bus, i) for _t, bus, way, i, _d, _x in seen if way == "RX"}
        self.assertTrue({("HS", 0x01A0600A), ("MS", 0x02104136), ("MS", REPLY_ID)} <= heard, heard)

    def test_11_bit_ids_and_other_speeds(self):
        lib = shared.acquire(self.adapter)
        try:
            ch = lib.connect(c.CAN_PS, 0, 125000)
            ch.set_config([(c.J1962_PINS, p1.PINS_3_11), (c.DATA_RATE, 125000)])
            self.assertEqual(ch.get_config(c.J1962_PINS), 0x030B)
            self.car.chatter["ms"] = [(0x123, b"\7\7")]
            ch.write(0x7DF, b"\2\1\0", extended=False)
            self.assertEqual(self.car.got[-1], ("ms", 0x7DF, b"\2\1\0", False))
            self.assertEqual(ch.read(timeout=1000)[0], (0x123, b"\7\7"))
            with self.assertRaises(J2534Error) as e:         # one channel on these pins
                lib.connect(c.CAN_PS, 0, 125000).set_config([(c.J1962_PINS, p1.PINS_3_11)])
            self.assertEqual(e.exception.code, 0x14)
            ch.disconnect()
            fast = lib.connect(c.CAN_PS, 0, 500000)
            fast.set_config([(c.J1962_PINS, p1.PINS_3_11)])
            self.assertTrue(fast.read(timeout=1000))
            fast.disconnect()
        finally:
            shared.release(lib)

    def test_cut_lines_are_never_frames(self):
        body, heard = wican_j2534.BodyBus(), []
        body._channel = types.SimpleNamespace(heard=lambda i, d, _t: heard.append((i, d)))
        body._stream = types.SimpleNamespace(send=lambda data: body._feed(b"000FFFFE51\r\rSTOPPED\r\r>"), close=lambda: None)
        body._done, body._hearing = False, True
        body._feed(b"00 0F FF FE 51 02\r7E8 01 02\r<RX ERROR\r12\r")
        body._quiet()
        self.assertEqual(heard, [(0xFFFFE, b"\x51\2"), (0x7E8, b"\1\2")])


class Settings(unittest.TestCase):
    def test_what_is_asked_for(self):
        server = AdapterServer(d2_car())
        self.addCleanup(server.close)
        client = Wican(wican_link.WifiLink(server.host), sleep=lambda s: None)
        text = " / ".join(client.wrong_settings())
        self.assertIn("J2534 adapter: on", text)
        self.assertIn("home Wi-Fi", text)
        client.speed = "250"
        client.fix_settings(lambda m: None)
        self.assertEqual(client.wrong_settings(), [])
        self.assertEqual(server.device.applied["can_manager"]["baud"], "250")
        self.assertTrue(server.device.applied["j2534_server"]["allow_lan"])
        client.speed = None
        self.assertEqual(client.wrong_settings(), [])
        client.speed = "500"
        self.assertEqual(client.wrong_settings(), ["CAN speed: 500 kbit/s"])

    def test_home_wifi_is_only_asked_for_on_the_home_wifi(self):
        with mock.patch("socket.gethostbyname", return_value=wican_link.ACCESS_POINT):
            self.assertFalse(wican_link.WifiLink("wican_x.local").over_lan)
        client = Wican(types.SimpleNamespace(where="Bluetooth"))
        self.assertNotIn("allow_lan", client._settings()["j2534_server"])
        self.assertIsNone(client.j2534_port())


class FakeBleak:
    """What BleLink needs of a connected BleakClient, with the WiCAN behind it."""
    UNIT = 120

    def __init__(self, device, car):
        self.car, self.loop, self.notify = car, asyncio.get_running_loop(), {}
        self.pipe = BlePipe(device, self.UNIT)
        self.sides = {}
        self.services = self

    def get_characteristic(self, uuid):
        return types.SimpleNamespace(uuid=uuid, properties=["write-without-response"],
                                     max_write_without_response_size=self.UNIT)

    async def start_notify(self, out, callback):
        def send(data):
            try:
                self.loop.call_soon_threadsafe(callback, None, bytearray(data))
            except RuntimeError:
                pass                    # the connection is closed
        for name, (theirs, ours) in ble_http.STREAMS.items():
            if theirs == out:
                self.sides[ours] = (J2534Side if name == "j2534" else ChipSide)(self.car, send, unit=self.UNIT)

    async def stop_notify(self, out):
        pass

    async def write_gatt_char(self, pipe, data, response):
        assert len(data) <= self.UNIT and response is False
        self.sides[pipe.uuid].feed(bytes(data))

    async def disconnect(self):
        for s in self.sides.values():
            s.alive = False


class OverBluetooth(unittest.TestCase):
    def test_both_buses_and_the_web_api_on_one_connection(self):
        device, car = PretendDevice(), d2_car()
        device.set_up()

        async def connect(link):
            link._client = FakeBleak(device, car)
            pipe = link._client.pipe
            link._tunnel = ble_http.Tunnel(pipe.write, pipe.unit)
            pipe.notify = link._tunnel.feed
        adapter = WirelessAdapter("ble", DEVICE_ID)
        with mock.patch.object(ble_http.BleLink, "_connect", connect):
            self.assertEqual(operations.identify_adapter(adapter)["firmware"], "6.0.0")
            with operations.D2Connection(adapter, with_ms=True, ms_pass_all=True) as conn:
                self.assertIsNone(conn.ms_error)
                vin = operations.d2.request.process(conn.can, 0x50, [0xB9, 0xFB])
                self.assertIn(VIN, vin)
                self.assertIn(b"DIM 1", operations.d2.request.process(conn.ms, 0x51, [0xB9, 0xF0]))
                link = conn._lib._client.link
                link._loop.call_soon_threadsafe(link._dropped, link._client)
                with self.assertRaisesRegex(J2534Error, "Bluetooth connection dropped"):
                    for _ in range(50):
                        conn.can.receive(timeout_ms=100)
        self.assertFalse(shared.is_open(adapter))


if __name__ == "__main__":
    unittest.main()
