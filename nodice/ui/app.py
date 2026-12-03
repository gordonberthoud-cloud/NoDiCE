"""No-DiCE desktop app -- the main way to use No-DiCE.

A simple window with buttons. No typing commands. It uses tkinter, which comes
built in with Python on Windows, so there is nothing extra to install.

What it can do today (all listen-only / read-only on the car):
  * Detect Adapter  -- find and open your J2534 adapter.
  * Start Listening  -- capture live CAN traffic from the car and show it,
    then Save it to a CSV file.

Design notes for future maintainers:
  * All adapter work runs on a background thread so the window never freezes.
  * The worker talks back to the window through a thread-safe queue that the
    UI drains on a timer (tkinter is not thread-safe, so we never touch widgets
    from the worker).
"""

import queue
import threading
import tkinter as tk
from tkinter import filedialog, ttk

from .. import __version__
from .. import operations
from ..j2534 import J2534Error


class NoDiceApp:
    def __init__(self, root):
        self.root = root
        self.root.title(f"No-DiCE  v{__version__}")
        self.root.geometry("760x520")
        self.root.minsize(640, 440)

        self.devices = []
        self.events = queue.Queue()      # messages from worker -> UI
        self.stop_flag = threading.Event()
        self.worker = None
        self.capture = None

        self._build_widgets()
        self._refresh_devices()
        self.root.after(100, self._drain_events)

    # -- layout ---------------------------------------------------------------
    def _build_widgets(self):
        pad = {"padx": 8, "pady": 6}

        top = ttk.LabelFrame(self.root, text="Adapter")
        top.pack(fill="x", **pad)

        ttk.Label(top, text="J2534 adapter:").grid(row=0, column=0, sticky="w", padx=6, pady=6)
        self.device_var = tk.StringVar()
        self.device_combo = ttk.Combobox(top, textvariable=self.device_var, state="readonly", width=48)
        self.device_combo.grid(row=0, column=1, sticky="we", padx=6, pady=6)
        top.columnconfigure(1, weight=1)

        ttk.Button(top, text="Refresh list", command=self._refresh_devices).grid(row=0, column=2, padx=6)
        ttk.Button(top, text="Detect Adapter", command=self._on_detect).grid(row=0, column=3, padx=6)

        cap = ttk.LabelFrame(self.root, text="Listen to the car  (receive-only -- nothing is sent)")
        cap.pack(fill="x", **pad)

        ttk.Label(cap, text="Listen for (seconds):").grid(row=0, column=0, sticky="w", padx=6, pady=6)
        self.seconds_var = tk.StringVar(value="30")
        ttk.Entry(cap, textvariable=self.seconds_var, width=8).grid(row=0, column=1, sticky="w", padx=6)

        self.until_stop_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            cap, text="Keep listening until I click Stop", variable=self.until_stop_var
        ).grid(row=0, column=2, sticky="w", padx=12)

        self.start_btn = ttk.Button(cap, text="Start Listening", command=self._on_start)
        self.start_btn.grid(row=1, column=0, padx=6, pady=6, sticky="w")
        self.stop_btn = ttk.Button(cap, text="Stop", command=self._on_stop, state="disabled")
        self.stop_btn.grid(row=1, column=1, padx=6, pady=6, sticky="w")
        self.save_btn = ttk.Button(cap, text="Save capture to CSV...", command=self._on_save, state="disabled")
        self.save_btn.grid(row=1, column=2, padx=6, pady=6, sticky="w")

        logframe = ttk.LabelFrame(self.root, text="Output")
        logframe.pack(fill="both", expand=True, **pad)
        self.log = tk.Text(logframe, height=12, wrap="none", font=("Consolas", 9))
        yscroll = ttk.Scrollbar(logframe, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=yscroll.set)
        self.log.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")
        self.log.configure(state="disabled")

        self.status_var = tk.StringVar(value="Ready.")
        status = ttk.Label(self.root, textvariable=self.status_var, relief="sunken", anchor="w")
        status.pack(fill="x", side="bottom")

    # -- small helpers --------------------------------------------------------
    def _log(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _status(self, text):
        self.status_var.set(text)

    def _selected_device(self):
        idx = self.device_combo.current()
        if idx < 0 or idx >= len(self.devices):
            return None
        return self.devices[idx]

    def _busy(self, busy):
        self.start_btn.configure(state="disabled" if busy else "normal")
        self.stop_btn.configure(state="normal" if busy else "disabled")

    # -- device list ----------------------------------------------------------
    def _refresh_devices(self):
        self.devices = operations.detect_adapters()
        if self.devices:
            labels = [f"{d.name}  [{d.vendor}]" for d in self.devices]
            self.device_combo.configure(values=labels)
            self.device_combo.current(0)
            self._status(f"Found {len(self.devices)} adapter(s).")
        else:
            self.device_combo.configure(values=[])
            self.device_var.set("")
            self._status("No J2534 adapters found. Install the adapter driver, then Refresh.")

    # -- actions (each spins a short-lived worker thread) ---------------------
    def _on_detect(self):
        device = self._selected_device()
        if device is None:
            self._log("No adapter selected. Click 'Refresh list' first.")
            return
        self._log(f"Opening: {device.name} ...")
        self._status("Opening adapter...")

        def work():
            try:
                info = operations.identify_adapter(device)
                self.events.put(("log", "  Opened OK."))
                if info.get("firmware"):
                    self.events.put(("log", f"    firmware:  {info['firmware']}"))
                    self.events.put(("log", f"    driver:    {info['driver']}"))
                    self.events.put(("log", f"    J2534 API: {info['api']}"))
                else:
                    self.events.put(("log", "    (version not reported by this adapter -- that's fine)"))
                self.events.put(("status", "Adapter opened successfully."))
            except J2534Error as exc:
                self.events.put(("log", f"  Could not open adapter: {exc}"))
                self.events.put(("status", "Adapter could not be opened."))
            except Exception as exc:  # defensive: show anything unexpected
                self.events.put(("log", f"  Unexpected error: {exc}"))
                self.events.put(("status", "Error."))

        threading.Thread(target=work, daemon=True).start()

    def _on_start(self):
        device = self._selected_device()
        if device is None:
            self._log("No adapter selected. Click 'Refresh list' first.")
            return
        if self.until_stop_var.get():
            seconds = None
        else:
            try:
                seconds = float(self.seconds_var.get())
                if seconds <= 0:
                    raise ValueError
            except ValueError:
                self._log("Please enter a positive number of seconds (or tick 'until I click Stop').")
                return

        self.stop_flag.clear()
        self.capture = operations.CaptureSession(device)
        self.save_btn.configure(state="disabled")
        self._busy(True)
        self._log("")
        self._log("--- Listening (receive-only -- nothing is sent to the car) ---")

        def work():
            try:
                self.capture.run(
                    on_frame=lambda t, cid, data: self.events.put(
                        ("frame", (t, cid, data))
                    ),
                    on_status=lambda msg: self.events.put(("status", msg)),
                    should_stop=self.stop_flag.is_set,
                    seconds=seconds,
                )
                count = len(self.capture.frames)
                self.events.put(("log", f"--- Done. Heard {count} frame(s). ---"))
                if count == 0:
                    self.events.put(("log", "Heard nothing. Things to check:"))
                    self.events.put(("log", "  * ignition on? adapter seated in the OBD port?"))
                    self.events.put(("log", "  * your ECU may be on the adapter's OTHER CAN channel (dual-CAN)"))
                self.events.put(("done", count))
            except J2534Error as exc:
                self.events.put(("log", f"Adapter/bus error: {exc}"))
                self.events.put(("log", "If you saw no frames, the ECU may be on the adapter's other CAN channel."))
                self.events.put(("done", 0))
            except Exception as exc:
                self.events.put(("log", f"Unexpected error: {exc}"))
                self.events.put(("done", 0))

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def _on_stop(self):
        self.stop_flag.set()
        self._status("Stopping...")

    def _on_save(self):
        if not self.capture or not self.capture.frames:
            self._log("Nothing captured yet.")
            return
        path = filedialog.asksaveasfilename(
            title="Save capture",
            defaultextension=".csv",
            filetypes=[("CSV file", "*.csv"), ("All files", "*.*")],
            initialfile="mycar.csv",
        )
        if not path:
            return
        n = self.capture.save_csv(path)
        self._log(f"Saved {n} frame(s) to {path}")
        self._status(f"Saved {n} frame(s).")

    # -- queue pump -----------------------------------------------------------
    def _drain_events(self):
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "log":
                    self._log(payload)
                elif kind == "status":
                    self._status(payload)
                elif kind == "frame":
                    t, cid, data = payload
                    data_hex = " ".join(f"{b:02X}" for b in data)
                    self._log(f"  {t:7.3f}s  id=0x{cid:X}  {data_hex}")
                elif kind == "done":
                    self._busy(False)
                    self.save_btn.configure(
                        state="normal" if (self.capture and self.capture.frames) else "disabled"
                    )
        except queue.Empty:
            pass
        self.root.after(100, self._drain_events)


def main():
    root = tk.Tk()
    NoDiceApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
