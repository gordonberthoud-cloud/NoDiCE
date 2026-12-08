import unittest

from nodice.logging_params import LogParameter, clash, clash_text


def P(name, addr, size=1, bitmask=0):
    return LogParameter(name=name, addr=addr, size=size, bitmask=bitmask)


class Clash(unittest.TestCase):
    def test_same_address_blocked(self):
        old = P("rpm", 0x7FB1C4, 2)
        self.assertIs(clash(P("rpm2", 0x7FB1C4, 2), [old]), old)

    def test_overlapping_bytes_blocked(self):
        old = P("word", 0x100, 2)
        self.assertIs(clash(P("byte", 0x101, 1), [old]), old)
        self.assertIs(clash(P("long", 0x0FE, 4), [old]), old)

    def test_neighbours_allowed(self):
        old = P("word", 0x100, 2)
        self.assertIsNone(clash(P("next", 0x102, 1), [old]))
        self.assertIsNone(clash(P("prev", 0x0FF, 1), [old]))

    def test_flags_on_different_bits_allowed(self):
        a, b = P("flagA", 0x200, 1, 0x01), P("flagB", 0x200, 1, 0x02)
        self.assertIsNone(clash(P("flagC", 0x200, 1, 0x80), [a, b]))

    def test_flag_on_same_bit_blocked(self):
        a = P("flagA", 0x200, 1, 0x01)
        self.assertIs(clash(P("again", 0x200, 1, 0x01), [a]), a)

    def test_flag_vs_whole_value_blocked(self):
        whole = P("byte", 0x200, 1)
        self.assertIs(clash(P("flag", 0x200, 1, 0x04), [whole]), whole)

    def test_editing_itself_is_not_a_clash(self):
        p = P("rpm", 0x100, 2)
        self.assertIsNone(clash(p, [p]))

    def test_message_names_both(self):
        text = clash_text(P("new", 0x100), P("old", 0x100))
        self.assertIn("new", text)
        self.assertIn("old", text)
        self.assertIn("0x000100", text)


class FakeSettings:
    def __init__(self, data=None):
        self.data = dict(data or {})
        self.saves = 0

    def get(self, k):
        return self.data.get(k)

    def set(self, k, v):
        self.data[k] = v

    def save(self):
        self.saves += 1


class FakeOwner:
    def __init__(self, settings, x=2000, y=100, w=1200, h=800):
        self.settings = settings
        self.master = None
        self._g = (x, y, w, h)

    def winfo_toplevel(self):
        return self

    def winfo_rootx(self):
        return self._g[0]

    def winfo_rooty(self):
        return self._g[1]

    def winfo_width(self):
        return self._g[2]

    def winfo_height(self):
        return self._g[3]


class FakeTop:
    """A popup 400x200 on a 2-monitor desktop 0..3840 x 0..1080."""
    def __init__(self, resizable=False):
        self.geo = None
        self.binds = {}
        self.pos = (0, 0)
        self._res = resizable

    def update_idletasks(self): pass
    def lift(self): pass
    def winfo_width(self): return 400
    def winfo_height(self): return 200
    def winfo_reqwidth(self): return 400
    def winfo_reqheight(self): return 200
    def winfo_vrootx(self): return 0
    def winfo_vrooty(self): return 0
    def winfo_vrootwidth(self): return 3840
    def winfo_vrootheight(self): return 1080
    def winfo_exists(self): return True
    def winfo_viewable(self): return True
    def resizable(self, *a):
        # CustomTkinter's resizable() hides/re-shows the window on Windows;
        # calling it from the move tracker froze NoDiCE. Must never be used.
        raise AssertionError("placement must not call CTk resizable()")

    @property
    def tk(self):
        res = self._res

        class _Tk:
            @staticmethod
            def call(*args):
                assert args[:2] == ("wm", "resizable")
                return ("1", "1") if res else ("0", "0")

            @staticmethod
            def splitlist(v):
                return v
        return _Tk()

    _w = ".popup"

    def geometry(self, g=None):
        if g is None:
            return f"400x200+{self.pos[0]}+{self.pos[1]}"
        self.geo = g
        import re
        m = re.search(r"\+(-?\d+)\+(-?\d+)$", g)
        if m:
            self.pos = (int(m.group(1)), int(m.group(2)))

    def wm_geometry(self):
        return f"400x200+{self.pos[0]}+{self.pos[1]}"

    def bind(self, ev, fn, add=None):
        self.binds[ev] = fn


class Ev:
    def __init__(self, w):
        self.widget = w


class Placement(unittest.TestCase):
    def setUp(self):
        import sys
        from nodice.ui import placement
        self.placement = placement
        self._plat = sys.platform
        placement.sys = type("S", (), {"platform": "linux"})()

    def tearDown(self):
        import sys
        self.placement.sys = sys

    def test_first_time_centres_over_main_window(self):
        s = FakeSettings()
        top = FakeTop()
        self.placement.place(top, FakeOwner(s), "message")
        self.assertEqual(top.pos, (2000 + (1200 - 400) // 2, 100 + (800 - 200) // 2))

    def test_remembers_where_it_was_closed(self):
        s = FakeSettings()
        top = FakeTop()
        self.placement.place(top, FakeOwner(s), "error_log")
        top.pos = (2500, 300)                    # dragged
        top.binds["<Configure>"](Ev(top))
        top.binds["<Destroy>"](Ev(top))
        self.assertEqual(s.data["popup_pos"]["error_log"], {"x": 2500, "y": 300})
        again = FakeTop()
        self.placement.place(again, FakeOwner(s), "error_log")
        self.assertEqual(again.pos, (2500, 300))

    def test_unplugged_monitor_falls_back_to_main_window(self):
        s = FakeSettings({"popup_pos": {"message": {"x": 5000, "y": 300}}})
        top = FakeTop()
        self.placement.place(top, FakeOwner(s), "message")
        self.assertEqual(top.pos, (2400, 400))

    def test_left_hand_monitor_negative_position_kept(self):
        top = FakeTop()
        top.winfo_vrootx = lambda: -1920
        top.winfo_vrootwidth = lambda: 5760
        s = FakeSettings({"popup_pos": {"message": {"x": -1500, "y": 200}}})
        self.placement.place(top, FakeOwner(s), "message")
        self.assertEqual(top.pos, (-1500, 200))

    def test_resizable_popup_remembers_size(self):
        s = FakeSettings({"popup_pos": {"a2l_picker": {"x": 100, "y": 50, "w": 900, "h": 600}}})
        top = FakeTop(resizable=True)
        self.placement.place(top, FakeOwner(s), "a2l_picker")
        self.assertEqual(top.geo, "900x600+100+50")

    def test_moving_never_calls_ctk_resizable(self):
        s = FakeSettings()
        top = FakeTop(resizable=True)
        self.placement.place(top, FakeOwner(s), "can_logs")
        for _ in range(50):                      # Configure storm
            top.binds["<Configure>"](Ev(top))
        top.binds["<Destroy>"](Ev(top))
        self.assertEqual(s.data["popup_pos"]["can_logs"]["w"], 400)

    def test_child_events_ignored(self):
        s = FakeSettings()
        top = FakeTop()
        self.placement.place(top, FakeOwner(s), "message")
        top.binds["<Destroy>"](Ev(object()))
        self.assertNotIn("popup_pos", s.data)


if __name__ == "__main__":
    unittest.main()
