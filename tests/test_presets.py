"""The preset file: everything comes back, and older files still load."""

import json
import os
import tempfile
import unittest

from nodice import presets
from nodice.logging_params import LogParameter, save_parameters

GRAPHS = {"count": 3, "window": "60s", "hide_unselected": True,
          "plots": [{"axes": {"rpm_w": "Y1"}, "ylim": {"Y1": [0, 7000], "Y2": None}}, {}, {}, {}]}


def params():
    return [
        LogParameter("rpm_w", 0x7FB1C4, 2, unit="rpm", factor=0.25, description="Engine speed, ±1",
                     source_addr=0x7FAB10, match="high", display_unit="Hz"),
        LogParameter("tmot", 0x804451, 1, unit="°C", factor=0.75, offset=-48.0, enabled=False,
                     edited=frozenset({"factor", "offset"})),
        LogParameter("B_x", 0x7FA8BB, 1, bitmask=0x20, is_signed=False, match="manual"),
        LogParameter("tq", 0x100, 4, data_type="float", is_inverse=True, is_signed=True),
    ]


class Presets(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def path(self, name):
        return os.path.join(self.dir, name)

    def test_everything_comes_back(self):
        path = self.path("a" + presets.PRESET_EXT)
        presets.save(path, params(), GRAPHS)
        back, graphs = presets.load(path)
        self.assertEqual(back, params())
        self.assertEqual(graphs, GRAPHS)
        self.assertEqual(os.listdir(self.dir), [os.path.basename(path)])   # no leftovers

    def test_older_files_still_load(self):
        for name in ("old.ecu", "old.csv"):
            save_parameters(self.path(name), params(), {"window": "30s", "plots": []})
            back, graphs = presets.load(self.path(name))
            self.assertEqual(back, params())
            self.assertEqual(graphs["window"], "30s")

    def test_the_name_does_not_matter(self):
        presets.save(self.path("renamed.ecu"), params(), GRAPHS)
        self.assertEqual(presets.load(self.path("renamed.ecu"))[0], params())

    def test_unknown_properties_from_a_newer_version_are_skipped(self):
        path = self.path("new" + presets.PRESET_EXT)
        presets.save(path, params(), GRAPHS)
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        doc["parameters"][0]["something_new"] = 5
        doc["also_new"] = True
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        self.assertEqual(presets.load(path)[0], params())

    def test_damaged_or_foreign_files_are_refused(self):
        for text in ('{"format": "nodice-log-setup", "param', '{"a": 1}',
                     '{"format": "nodice-log-setup", "parameters": [{"addr": "0x1"}]}',
                     '{"format": "nodice-log-setup", "parameters": [{"name": "x"}]}',
                     '{"format": "nodice-log-setup", "parameters": [{"name": "x", "addr": "zz"}]}'):
            with open(self.path("bad"), "w") as fh:
                fh.write(text)
            with self.assertRaises(presets.PresetError):
                presets.load(self.path("bad"))

    def test_a_failed_save_keeps_the_old_file(self):
        path = self.path("a" + presets.PRESET_EXT)
        presets.save(path, params(), GRAPHS)
        with self.assertRaises(TypeError):
            presets.save(path, params(), {"bad": object()})
        self.assertEqual(presets.load(path)[0], params())
        self.assertEqual(len(os.listdir(self.dir)), 1)

    def test_new_name_keeps_the_stem(self):
        self.assertEqual(presets.new_name_for("/x/boost log.ecu"), "boost log" + presets.PRESET_EXT)


class PlotCount(unittest.TestCase):
    def test_saved_count_wins(self):
        self.assertEqual(presets.plot_count(GRAPHS, 4), 3)
        self.assertEqual(presets.plot_count({"count": 99}, 4), 4)
        self.assertEqual(presets.plot_count({"count": 0}, 4), 1)

    def test_older_files_use_the_last_plot_with_something_on_it(self):
        plots = [{"axes": {"a": "Y1"}}, {"axes": {}}, {"axes": {"b": "Y2"}}, {"axes": {}}]
        self.assertEqual(presets.plot_count({"plots": plots}, 4), 3)
        self.assertEqual(presets.plot_count({"plots": []}, 4), 1)
        self.assertEqual(presets.plot_count(None, 4), 1)


if __name__ == "__main__":
    unittest.main()
