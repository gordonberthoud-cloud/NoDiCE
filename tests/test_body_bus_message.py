import unittest

from nodice import operations


class BodyBusNoAnswer(unittest.TestCase):
    def test_body_bus_says_it_cannot_confirm(self):
        text = operations._no_answer("SRS", "ms")
        self.assertIn("can't hear", text)
        self.assertIn("scan tool", text)

    def test_engine_bus_unchanged(self):
        self.assertIn("No response from ECM", operations._no_answer("ECM", "hs"))


if __name__ == "__main__":
    unittest.main()
