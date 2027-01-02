import unittest

from nodice.platforms import registry


class Platforms(unittest.TestCase):
    def test_old_ui_list_and_p1_default(self):
        for p in ("P2", "P80", "P1", "P1_UDS", "P2_250", "P2_UDS", "P3", "SPA", "Ford_KWP",
                  "Ford_UDS", "Haval_UDS", "VAG", "VAG_MED91", "VAG_MED912"):
            self.assertIn(p, registry.PLATFORMS)
        self.assertEqual(registry.DEFAULT, "P1")
        self.assertTrue(registry.supported("P1"))
        self.assertFalse(registry.supported("P3"))
        self.assertIn("P3", registry.unsupported_message("P3"))
        self.assertEqual(registry.BUILTIN_A2L, {"P1"})

    def test_capabilities_gating(self):
        # P1 has the D2 features and checksum tables.
        for cap in ("read", "flash", "checksum", "logger", "obd", "d2dtc",
                    "dimclock", "dimset", "config"):
            self.assertTrue(registry.has_cap("P1", cap), cap)
        # NoDiCE knows the checksums of the ME9 (P1) and the ME7 (P2, P80); D2 trouble codes are D2-platform-only.
        for p in ("P2", "P2_250", "P80"):
            self.assertTrue(registry.has_cap(p, "checksum"), p)
            self.assertTrue(registry.has_cap(p, "logger"), p)
        self.assertFalse(registry.has_cap("P3", "checksum"))
        self.assertFalse(registry.has_cap("P3", "d2dtc"))
        self.assertTrue(registry.has_cap("P2", "d2dtc"))
        # A UDS platform still has OBD + config, not the D2-only dashboard bits.
        self.assertTrue(registry.has_cap("P3", "obd"))
        self.assertFalse(registry.has_cap("P3", "dimclock"))

    def test_carconfig_page_only_on_d2(self):
        # The Car Config page (full CEM config decode over D2 B9 FC) shows on
        # the D2 Volvo platforms and nowhere else (UDS reads config a different
        # way; Ford/VAG have no CEM config block).
        for p in ("P1", "P2", "P2_250"):
            self.assertTrue(registry.has_cap(p, "carconfig"), p)
        # P80 keeps its own narrower cap set (its config block differs), and the
        # UDS/Ford/VAG platforms don't read a CEM config block this way.
        for p in ("P80", "P1_UDS", "P2_UDS", "P3", "SPA", "Ford_KWP", "Ford_UDS",
                  "Ford_S197", "Haval_UDS", "VAG", "VAG_MED91", "VAG_MED912"):
            self.assertFalse(registry.has_cap(p, "carconfig"), p)

    def test_pin_page_only_on_volvo_uds(self):
        # The PIN page (brute-force the Volvo seed/key PIN) shows ONLY on the
        # Volvo UDS platforms -- never on D2 cars (no seed/key login) and never
        # on Ford/Haval UDS or VAG (different, unknown key maths).
        for p in ("P1_UDS", "P2_UDS", "P3", "SPA"):
            self.assertTrue(registry.has_cap(p, "pin"), p)
            self.assertTrue(registry.pin_crackable(p), p)
        for p in ("P1", "P2", "P2_250", "P80", "Ford_KWP", "Ford_UDS",
                  "Ford_S197", "Haval_UDS", "VAG", "VAG_MED91", "VAG_MED912"):
            self.assertFalse(registry.has_cap(p, "pin"), p)
            self.assertFalse(registry.pin_crackable(p), p)
        # has_cap('pin') and pin_crackable() must agree for every platform.
        for p in registry.PLATFORMS:
            self.assertEqual(registry.has_cap(p, "pin"), registry.pin_crackable(p), p)

    def test_dtc_modules(self):
        mods = registry.dtc_modules("P1")
        addrs = {a for a, _, _ in mods}
        self.assertIn(0x7A, addrs)   # engine
        self.assertIn(0x1A, addrs)   # Haldex / DEM (AWD)
        self.assertIn(0x50, addrs)   # CEM
        # Buses per the old tool's data.yaml (P1x Elsys 1): ECM, DEM, CEM on HS;
        # SRS, CCM, DIM on MS. DEM on MS was why the DTC page hung on it.
        bybus = {a: bus for a, _, bus in mods}
        self.assertEqual(bybus[0x7A], "hs")
        self.assertEqual(bybus[0x1A], "hs")
        self.assertEqual(bybus[0x50], "hs")
        self.assertEqual({bybus[a] for a in (0x58, 0x29, 0x51)}, {"ms"})
        self.assertEqual(registry.dtc_modules("P3"), [])

    def test_protocol_map(self):
        self.assertEqual(registry.protocol("P1"), "d2")
        self.assertEqual(registry.protocol("P80"), "d2")
        self.assertEqual(registry.protocol("P1_UDS"), "uds")
        self.assertEqual(registry.protocol("P3"), "uds")
        self.assertEqual(registry.protocol("Ford_KWP"), "kwp")
        self.assertEqual(registry.protocol("VAG"), "tp20")
        self.assertEqual(registry.protocol("Subaru"), "subaru")
        # Every listed platform has a protocol, and only P1 is proven.
        for p in registry.PLATFORMS:
            self.assertIn(registry.protocol(p), {"d2", "uds", "kwp", "tp20", "ford", "subaru"})
        self.assertEqual(registry.SUPPORTED, {"P1"})


if __name__ == "__main__":
    unittest.main()


class FlashRefusesIncompletePaths(unittest.TestCase):
    """A flash path that can't finish must refuse BEFORE any car traffic, so it
    never erases (UDS) or unlocks (VAG) an ECU it can't finish writing."""

    def test_reason_messages(self):
        from nodice import operations
        # Other UDS platforms stay gated (path can't complete).
        uds = operations.flash_incomplete_reason("SPA")
        self.assertIn("won't", uds.lower())
        self.assertIn("secondary bootloader", uds)
        vag = operations.flash_incomplete_reason("VAG")
        self.assertIn("compress", vag.lower())
        # P3 is ungated at Gordon's request (its "needs a loader" check lives in
        # flash_firmware), and P1 (complete D2 path) is not judged here.
        self.assertIsNone(operations.flash_incomplete_reason("P3"))
        self.assertIsNone(operations.flash_incomplete_reason("P1"))

    def test_flash_firmware_refuses_before_touching_the_car(self):
        import tempfile, os
        from nodice import operations

        class Boom:
            """Any use of the 'device' blows up -- proves we refused earlier."""
            def __getattr__(self, _):
                raise AssertionError("flash_firmware touched the device before refusing")

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "fw.bin")
            with open(path, "wb") as fh:
                fh.write(b"\x00" * 0x100)
            for plat in ("SPA", "P1_UDS", "VAG"):
                with self.assertRaises(ValueError) as cm:
                    operations.flash_firmware(Boom(), 0x10, path, platform=plat)
                self.assertIn("isn't finished", str(cm.exception))
            # P3 is ungated AND ships its own Denso loader, so it does NOT
            # refuse for a missing loader -- it gets past the pre-traffic gate
            # and reaches the car (here Boom blows up once traffic starts).
            self.assertIsNotNone(operations.default_uds_loader("P3", 0x10))
            with self.assertRaises(AssertionError) as cm:
                operations.flash_firmware(Boom(), 0x10, path, platform="P3",
                                          security={"pin": "0x1"})
            self.assertIn("touched the device", str(cm.exception))
