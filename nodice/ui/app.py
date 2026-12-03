"""No-DiCE desktop app -- the complete program window.

Tabs mirror the old wrapper UI:
  * Connection : adapter, CAN pins (dual-CAN), ECU address, Detect, Identify
  * Flasher    : Flash, Read, PIN, Wakeup, Test
  * Logger     : load parameters, live values, log to CSV

Uses tkinter (built into Python on Windows), so there is nothing to install.
All adapter work runs on background threads and reports back through a
thread-safe queue the UI drains on a timer (tkinter isn't thread-safe).

Everything that reads is safe. Flashing WRITES -- it asks for confirmation and
auto-backs-up the target regions first.
"""

import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .. import __version__
from .. import operations
from ..platforms import p1
from ..protocols import d2
from ..j2534 import J2534Error

ASSETS = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "assets")
ICON_PATH = os.path.join(ASSETS, "no-dice.ico")

# ECU address presets (D2 addresses).
ECU_PRESETS = [
    ("Engine ECM (petrol) 0x7A", 0x7A),
    ("TCM 0x6E", 0x6E),
    ("CEM 0x50", 0x50),
    ("DIM 0x51", 0x51),
    ("DEM 0x1A", 0x1A),
]


def _set_windows_app_id():
    """Make Windows show our taskbar icon instead of the generic Python one."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("NoDiCE.VolvoTool")
    except Exception:
        pass


class NoDiceApp:
    def __init__(self, root):
        self.root = root
        self.root.title(f"No-DiCE  v{__version__}")
        self.root.geometry("860x640")
        self.root.minsize(720, 560)
        self._apply_icon()

        self.devices = []
        self.events = queue.Queue()
        self.stop_flag = threading.Event()
        self.busy = False
        self.logger_params = []

        # Shared connection settings.
        self.device_var = tk.StringVar()
        self.pins_var = tk.StringVar(value=p1.PIN_CHOICES[0][0])
        self.ecu_var = tk.StringVar(value=ECU_PRESETS[0][0])

        self._build()
        self._refresh_devices()
        self.root.after(100, self._drain)

    # -- icon -----------------------------------------------------------------
    def _apply_icon(self):
        try:
            if os.path.exists(ICON_PATH):
                self.root.iconbitmap(ICON_PATH)
        except Exception:
            pass  # non-Windows or unsupported; harmless

    # -- selection helpers ----------------------------------------------------
    def selected_device(self):
        i = self._device_combo.current()
        return self.devices[i] if 0 <= i < len(self.devices) else None

    def selected_pins(self):
        label = self.pins_var.get()
        for text, value in p1.PIN_CHOICES:
            if text == label:
                return value
        return p1.PINS_DEFAULT

    def selected_ecu(self):
        label = self.ecu_var.get()
        for text, value in ECU_PRESETS:
            if text == label:
                return value
        return 0x7A

    # -- layout ---------------------------------------------------------------
    def _build(self):
        nb = ttk.Notebook(self.root)
        nb.pack(fill="both", expand=True, padx=6, pady=(6, 0))
        self._build_connection_tab(nb)
        self._build_flasher_tab(nb)
        self._build_logger_tab(nb)

        # Shared bottom bar: progress + status.
        bar = ttk.Frame(self.root)
        bar.pack(fill="x", side="bottom")
        self.progress = ttk.Progressbar(bar, mode="determinate", maximum=100)
        self.progress.pack(fill="x", padx=8, pady=4)
        self.status_var = tk.StringVar(value="Ready.")
        ttk.Label(bar, textvariable=self.status_var, relief="sunken", anchor="w").pack(fill="x")

    def _connection_row(self, parent):
        """A compact adapter+pins+ecu row reused at the top of action tabs."""
        row = ttk.LabelFrame(parent, text="Connection")
        ttk.Label(row, text="Adapter:").grid(row=0, column=0, sticky="w", padx=6, pady=4)
        combo = ttk.Combobox(row, textvariable=self.device_var, state="readonly", width=36)
        combo.grid(row=0, column=1, sticky="we", padx=4)
        ttk.Label(row, text="CAN pins:").grid(row=1, column=0, sticky="w", padx=6, pady=4)
        ttk.Combobox(row, textvariable=self.pins_var, state="readonly",
                     values=[t for t, _ in p1.PIN_CHOICES], width=34).grid(row=1, column=1, sticky="we", padx=4)
        ttk.Label(row, text="ECU:").grid(row=2, column=0, sticky="w", padx=6, pady=4)
        ttk.Combobox(row, textvariable=self.ecu_var, state="readonly",
                     values=[t for t, _ in ECU_PRESETS], width=34).grid(row=2, column=1, sticky="we", padx=4)
        row.columnconfigure(1, weight=1)
        return row, combo

    # ---- Connection tab -----------------------------------------------------
    def _build_connection_tab(self, nb):
        tab = ttk.Frame(nb)
        nb.add(tab, text="Connection")

        row, self._device_combo = self._connection_row(tab)
        row.pack(fill="x", padx=8, pady=8)

        btns = ttk.Frame(tab)
        btns.pack(fill="x", padx=8)
        ttk.Button(btns, text="Refresh list", command=self._refresh_devices).pack(side="left")
        ttk.Button(btns, text="Detect Adapter", command=self._on_detect).pack(side="left", padx=6)
        ttk.Button(btns, text="Identify ECU", command=self._on_identify).pack(side="left", padx=6)

        self.conn_log = self._log_box(tab)

    # ---- Flasher tab --------------------------------------------------------
    def _build_flasher_tab(self, nb):
        tab = ttk.Frame(nb)
        nb.add(tab, text="Flasher")

        inner = ttk.Notebook(tab)
        inner.pack(fill="both", expand=True, padx=6, pady=6)

        # Flash
        fl = ttk.Frame(inner); inner.add(fl, text="Flash")
        self.flash_fw = self._file_row(fl, "Firmware (.bin/.vbf):", save=False)
        self.flash_sbl = self._file_row(fl, "Bootloader SBL (.vbf, optional):", save=False)
        base_row = ttk.Frame(fl); base_row.pack(fill="x", pady=3)
        ttk.Label(base_row, text="Base address (for .bin):", width=26).pack(side="left")
        self.flash_base = ttk.Entry(base_row, width=16); self.flash_base.insert(0, "0x0"); self.flash_base.pack(side="left")
        ttk.Button(fl, text="⚡  Flash ECU (writes! backs up first)",
                   command=self._on_flash).pack(anchor="w", pady=6)

        # Read
        rd = ttk.Frame(inner); inner.add(rd, text="Read")
        self.read_out = self._file_row(rd, "Save to (.bin):", save=True, types=[("Binary", "*.bin")])
        self.read_sbl = self._file_row(rd, "Bootloader SBL (.vbf, optional):", save=False)
        ar = ttk.Frame(rd); ar.pack(fill="x", pady=3)
        ttk.Label(ar, text="Start address:", width=26).pack(side="left")
        self.read_addr = ttk.Entry(ar, width=16); self.read_addr.insert(0, "0x0"); self.read_addr.pack(side="left")
        sr = ttk.Frame(rd); sr.pack(fill="x", pady=3)
        ttk.Label(sr, text="Size (bytes):", width=26).pack(side="left")
        self.read_size = ttk.Entry(sr, width=16); self.read_size.insert(0, "0x80000"); self.read_size.pack(side="left")
        ttk.Button(rd, text="\U0001f4d6  Read ECU Memory", command=self._on_read).pack(anchor="w", pady=6)

        # PIN
        pn = ttk.Frame(inner); inner.add(pn, text="PIN")
        ttk.Label(pn, text="Brute-force PIN extraction.", justify="left").pack(anchor="w", pady=4)
        self.pin_down = tk.BooleanVar(value=False)
        ttk.Checkbutton(pn, text="Search downward", variable=self.pin_down).pack(anchor="w")
        ttk.Button(pn, text="\U0001f511  Run PIN Extraction", command=self._on_pin).pack(anchor="w", pady=6)

        # Wakeup
        wk = ttk.Frame(inner); inner.add(wk, text="Wakeup")
        ttk.Label(wk, text="Send CAN wakeup frames to restore bus activity.").pack(anchor="w", pady=4)
        ttk.Button(wk, text="▶  Send Wakeup", command=self._on_wakeup).pack(anchor="w", pady=6)

        # Test
        ts = ttk.Frame(inner); inner.add(ts, text="Test")
        ttk.Label(ts, text="Connectivity check: wake the bus and try an identity request.").pack(anchor="w", pady=4)
        ttk.Button(ts, text="▶  Run Test", command=self._on_test).pack(anchor="w", pady=6)

        brow = ttk.Frame(tab); brow.pack(fill="x", padx=6)
        ttk.Button(brow, text="Stop", command=self._on_stop).pack(side="left")
        self.flasher_log = self._log_box(tab)

    # ---- Logger tab ---------------------------------------------------------
    def _build_logger_tab(self, nb):
        tab = ttk.Frame(nb)
        nb.add(tab, text="Logger")

        top = ttk.Frame(tab); top.pack(fill="x", padx=8, pady=6)
        ttk.Button(top, text="Load parameters (.ecu/.csv)...", command=self._on_load_params).pack(side="left")
        self.params_lbl = ttk.Label(top, text="No parameters loaded.")
        self.params_lbl.pack(side="left", padx=10)

        cols = ("name", "addr", "value", "unit")
        self.param_tree = ttk.Treeview(tab, columns=cols, show="headings", height=12)
        for c, w in zip(cols, (260, 90, 120, 80)):
            self.param_tree.heading(c, text=c.capitalize())
            self.param_tree.column(c, width=w, anchor="w")
        self.param_tree.pack(fill="both", expand=True, padx=8, pady=4)

        lrow = ttk.Frame(tab); lrow.pack(fill="x", padx=8, pady=4)
        ttk.Button(lrow, text="▶  Start Logging", command=self._on_log_start).pack(side="left")
        ttk.Button(lrow, text="⏹  Stop", command=self._on_stop).pack(side="left", padx=6)
        self.log_to_csv = tk.BooleanVar(value=True)
        ttk.Checkbutton(lrow, text="Save to CSV", variable=self.log_to_csv).pack(side="left", padx=12)

    # -- generic widgets ------------------------------------------------------
    def _file_row(self, parent, label, save=False, types=None):
        types = types or [("All files", "*.*")]
        row = ttk.Frame(parent); row.pack(fill="x", pady=3)
        ttk.Label(row, text=label, width=26).pack(side="left")
        entry = ttk.Entry(row, width=44); entry.pack(side="left", padx=4, fill="x", expand=True)

        def browse():
            if save:
                path = filedialog.asksaveasfilename(filetypes=types, defaultextension=types[0][1].lstrip("*"))
            else:
                path = filedialog.askopenfilename(filetypes=types)
            if path:
                entry.delete(0, "end"); entry.insert(0, path)

        ttk.Button(row, text="Browse...", command=browse).pack(side="left")
        return entry

    def _log_box(self, parent):
        frame = ttk.LabelFrame(parent, text="Output")
        frame.pack(fill="both", expand=True, padx=8, pady=6)
        txt = tk.Text(frame, height=10, wrap="none", font=("Consolas", 9))
        ys = ttk.Scrollbar(frame, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=ys.set, state="disabled")
        txt.pack(side="left", fill="both", expand=True)
        ys.pack(side="right", fill="y")
        return txt

    def _log(self, box, text):
        box.configure(state="normal"); box.insert("end", text + "\n"); box.see("end"); box.configure(state="disabled")

    def _status(self, text):
        self.status_var.set(text)

    # -- worker plumbing ------------------------------------------------------
    def _post(self, kind, payload=None):
        self.events.put((kind, payload))

    def _run(self, fn):
        if self.busy:
            self._status("Busy -- wait for the current action to finish.")
            return
        if self.selected_device() is None:
            self._status("No adapter selected. Click Refresh list on the Connection tab.")
            return
        self.busy = True
        self.stop_flag.clear()
        self.progress.configure(value=0)
        threading.Thread(target=self._wrap(fn), daemon=True).start()

    def _wrap(self, fn):
        def runner():
            try:
                fn()
            except J2534Error as exc:
                self._post("log", ("flasher", f"Adapter/bus error: {exc}"))
                self._post("status", "Error.")
            except Exception as exc:
                self._post("log", ("flasher", f"Error: {exc}"))
                self._post("status", "Error.")
            finally:
                self._post("done", None)
        return runner

    # convenient callbacks bound to a target log box
    def _cb_status(self):
        return lambda m: self._post("status", m)

    def _cb_log(self, which):
        return lambda m: self._post("log", (which, m))

    def _cb_progress_max(self, maximum):
        self._post("progress_max", maximum)
        acc = {"n": 0}
        def inc(n):
            acc["n"] += n
            self._post("progress", acc["n"])
        return inc

    # -- actions: Connection --------------------------------------------------
    def _refresh_devices(self):
        self.devices = operations.detect_adapters()
        labels = [f"{d.name}  [{d.vendor}]" for d in self.devices]
        self._device_combo.configure(values=labels)
        if labels:
            self._device_combo.current(0)
            self._status(f"Found {len(self.devices)} adapter(s).")
        else:
            self.device_var.set("")
            self._status("No J2534 adapters found. Install the driver, then Refresh.")

    def _on_detect(self):
        device = self.selected_device()
        if device is None:
            self._status("No adapter selected."); return
        self._log(self.conn_log, f"Opening {device.name} ...")
        def work():
            info = operations.identify_adapter(device)
            self._post("log", ("conn", "  Opened OK."))
            if info.get("firmware"):
                self._post("log", ("conn", f"    firmware:  {info['firmware']}"))
                self._post("log", ("conn", f"    driver:    {info['driver']}"))
                self._post("log", ("conn", f"    J2534 API: {info['api']}"))
            self._post("status", "Adapter opened.")
        self._run(work)

    def _on_identify(self):
        device = self.selected_device()
        if device is None:
            self._status("No adapter selected."); return
        pins = self.selected_pins()
        def work():
            res = operations.read_identity(device, pins, self._cb_status())
            for key in ("vin_raw", "config_raw"):
                if key in res:
                    self._post("log", ("conn", f"  {key}: " + " ".join(f"{b:02X}" for b in res[key])))
            for key in ("vin_error", "config_error"):
                if key in res:
                    self._post("log", ("conn", f"  {key}: {res[key]}"))
        self._run(work)

    # -- actions: Flasher -----------------------------------------------------
    def _on_wakeup(self):
        device = self.selected_device(); pins = self.selected_pins()
        self._run(lambda: operations.wakeup(device, pins, self._cb_status()))

    def _on_test(self):
        device = self.selected_device(); pins = self.selected_pins()
        def work():
            res = operations.test_connection(device, pins, self._cb_status())
            if res.get("ok"):
                self._post("log", ("flasher", "  Test OK. Identity reply: " + " ".join(f"{b:02X}" for b in res["vin_raw"])))
            else:
                self._post("log", ("flasher", f"  Test failed: {res.get('error')}"))
                self._post("log", ("flasher", "  (If nothing replies, try the other CAN pins on the Connection tab.)"))
        self._run(work)

    def _on_pin(self):
        device = self.selected_device(); pins = self.selected_pins()
        self._run(lambda: operations.pin_crack(device, pins, self.pin_down.get(), self._cb_status(), self.stop_flag.is_set))

    def _on_read(self):
        device = self.selected_device(); pins = self.selected_pins(); ecu = self.selected_ecu()
        out = self.read_out.get().strip()
        if not out:
            self._status("Choose an output file on the Read tab."); return
        try:
            start = int(self.read_addr.get(), 0)
            size = int(self.read_size.get(), 0)
        except ValueError:
            self._status("Start address and size must be numbers (e.g. 0x0, 0x80000)."); return
        sbl = self.read_sbl.get().strip() or None
        def work():
            inc = self._cb_progress_max(size)
            n = operations.dump_memory(device, ecu, start, size, out, pins=pins, sbl_path=sbl,
                                       on_status=self._cb_status(), on_progress=inc, should_stop=self.stop_flag.is_set)
            self._post("log", ("flasher", f"  Read {n} bytes -> {out}"))
        self._run(work)

    def _on_flash(self):
        device = self.selected_device(); pins = self.selected_pins(); ecu = self.selected_ecu()
        fw = self.flash_fw.get().strip()
        if not fw:
            self._status("Choose a firmware file on the Flash tab."); return
        sbl = self.flash_sbl.get().strip() or None
        try:
            base = int(self.flash_base.get(), 0)
        except ValueError:
            self._status("Base address must be a number (e.g. 0x0)."); return
        backup = filedialog.asksaveasfilename(
            title="Where to save the automatic backup before writing",
            defaultextension=".bin", initialfile="ecu-backup.bin",
            filetypes=[("Binary", "*.bin")])
        if not backup:
            self._status("Flash cancelled (no backup location chosen)."); return
        if not messagebox.askyesno(
            "Confirm flash",
            "This WRITES firmware to the ECU.\n\n"
            f"Firmware: {os.path.basename(fw)}\n"
            f"ECU: 0x{ecu:02X}\n"
            f"A backup of the overwritten regions will be saved to:\n{backup}\n\n"
            "This sequence is ported from the old tool and is UNVERIFIED on your car.\n"
            "Proceed?"):
            self._status("Flash cancelled."); return
        def work():
            inc = self._cb_progress_max(0)  # unknown total; progress is advisory
            res = operations.flash_firmware(device, ecu, fw, backup, base_address=base, pins=pins, sbl_path=sbl,
                                            on_state=self._cb_log("flasher"), on_status=self._cb_status(),
                                            on_progress=inc, should_stop=self.stop_flag.is_set)
            self._post("log", ("flasher", f"  Flash result: {res}"))
        self._run(work)

    # -- actions: Logger ------------------------------------------------------
    def _on_load_params(self):
        path = filedialog.askopenfilename(filetypes=[("ECU/CSV", "*.ecu *.csv"), ("All files", "*.*")])
        if not path:
            return
        try:
            self.logger_params = operations.load_logger_parameters(path)
        except Exception as exc:
            self._status(f"Could not read parameters: {exc}"); return
        self.param_tree.delete(*self.param_tree.get_children())
        for prm in self.logger_params:
            self.param_tree.insert("", "end", iid=prm.name,
                                   values=(prm.name, f"0x{prm.addr:X}", "", prm.unit))
        enabled = sum(1 for p in self.logger_params if p.enabled)
        self.params_lbl.configure(text=f"{len(self.logger_params)} parameters ({enabled} enabled).")
        self._status("Parameters loaded.")

    def _on_log_start(self):
        device = self.selected_device(); pins = self.selected_pins()
        if not self.logger_params:
            self._status("Load a parameters file first."); return
        csv_path = None
        if self.log_to_csv.get():
            csv_path = filedialog.asksaveasfilename(defaultextension=".csv", initialfile="log.csv",
                                                    filetypes=[("CSV", "*.csv")])
            if not csv_path:
                self._status("Logging cancelled (no CSV chosen)."); return
        session = operations.LoggerSession(device, self.logger_params, pins=pins)
        def work():
            session.run(on_values=lambda vals: self._post("values", vals),
                        on_status=self._cb_status(), should_stop=self.stop_flag.is_set,
                        csv_path=csv_path, poll_interval_s=0.0)
        self._run(work)

    def _on_stop(self):
        self.stop_flag.set()
        self._status("Stopping...")

    # -- event pump -----------------------------------------------------------
    def _drain(self):
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "status":
                    self._status(payload)
                elif kind == "log":
                    which, text = payload
                    box = {"conn": self.conn_log, "flasher": self.flasher_log}.get(which, self.flasher_log)
                    self._log(box, text)
                elif kind == "progress_max":
                    self.progress.configure(maximum=max(1, payload))
                elif kind == "progress":
                    self.progress.configure(value=payload)
                elif kind == "values":
                    for name, val in payload.items():
                        if self.param_tree.exists(name):
                            cur = self.param_tree.item(name, "values")
                            self.param_tree.item(name, values=(cur[0], cur[1], f"{val:.3f}", cur[3]))
                elif kind == "done":
                    self.busy = False
        except queue.Empty:
            pass
        self.root.after(100, self._drain)


def main():
    _set_windows_app_id()
    root = tk.Tk()
    NoDiceApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
