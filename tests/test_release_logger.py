"""'Logger is connected' popup: Disconnect logger frees the adapter and carries on."""

import threading
import types
import unittest
from unittest import mock

try:
    from nodice.ui import app as app_mod
except Exception:  # noqa: BLE001 - no Tk on this machine
    app_mod = None


@unittest.skipIf(app_mod is None, "UI not importable here")
class ReleaseLogger(unittest.TestCase):
    def _fake(self, thread=None, recording=False):
        stop = threading.Event()
        fake = types.SimpleNamespace(_connected=True, _recording=recording, _logger_thread=thread,
                                     LOGGER_RELEASE_S=1.0, live_log=None, stopped=stop,
                                     _status=lambda t: None, update_idletasks=lambda: None,
                                     _log=lambda box, t: None)

        def disconnected():
            fake._connected = False
            stop.set()
        fake._logger_disconnected = disconnected
        return fake

    def test_disconnect_button_frees_and_continues(self):
        stop = threading.Event()
        worker = threading.Thread(target=stop.wait)
        worker.start()
        fake = self._fake(worker)
        fake._logger_disconnected = lambda: (setattr(fake, "_connected", False), stop.set())
        with mock.patch.object(app_mod.messagebox, "askaction", return_value=True) as ask:
            self.assertTrue(app_mod.NoDiceApp.release_logger(fake))
        self.assertEqual(ask.call_args.kwargs["action"], "Disconnect logger")
        self.assertIn("Would you like to disconnect the logger?", ask.call_args.kwargs["message"])
        self.assertFalse(fake._connected)
        self.assertFalse(worker.is_alive())

    def test_cancel_keeps_logger(self):
        fake = self._fake()
        with mock.patch.object(app_mod.messagebox, "askaction", return_value=False):
            self.assertFalse(app_mod.NoDiceApp.release_logger(fake))
        self.assertTrue(fake._connected)


if __name__ == "__main__":
    unittest.main()
