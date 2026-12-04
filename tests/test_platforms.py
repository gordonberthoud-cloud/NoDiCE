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


if __name__ == "__main__":
    unittest.main()
