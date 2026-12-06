"""CAN page: watch the bus live and build / send your own frames, on one tab."""

import csv
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk

from . import dialogs as messagebox

import customtkinter as ctk

from .. import operations
from . import theme
from .treeutil import enable_autosize

MAX_ROWS = 3000          # rows kept on screen in "Every frame" mode (all are kept for Save)
MAX_KEEP = 2_000_000     # frames kept in memory for Save


def _hex(data):
    return " ".join(f"{b:02X}" for b in data)


class CanBusPage(ctk.CTkFrame):
    def __init__(self, master, app):
        super().__init__(master, corner_radius=12)
        self.app = app
        self._session = None
        self._stop = threading.Event()
        self._q = queue.Queue()
        self._frames = []                 # (t, bus, dir, id, data, ext)
        self._by_id = {}                  # (bus, dir, id) -> [iid, count, last_t, period]
        self._paused = False
        self._repeat_n = 0
        self.connected = False

        ctk.CTkLabel(self, text="CAN Bus", font=ctk.CTkFont(size=19, weight="bold")).pack(anchor="w", padx=18, pady=(14, 2))
        ctk.CTkLabel(self, text="Watch every frame on the bus and send your own. Uses the adapter and pins "
                                "from the Connection page. Sending can make modules react, so only send what you understand.",
                     text_color=("gray38", "gray60"), wraplength=900, justify="left").pack(anchor="w", padx=18)

        # -- watch controls
        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=18, pady=(10, 4))
        self._conn_btn = ctk.CTkButton(top, text="\U0001f50c  Connect", width=120, command=self._toggle)
        self._conn_btn.pack(side="left")
        self._ms_var = tk.BooleanVar(value=True)
        ctk.CTkCheckBox(top, text="MS bus too", variable=self._ms_var, width=100).pack(side="left", padx=(10, 4))
        self._pause_btn = ctk.CTkButton(top, text="⏸  Pause", width=90, fg_color=("gray52", "gray35"), hover_color=("gray45", "gray45"),
                                        command=self._toggle_pause)
        self._pause_btn.pack(side="left", padx=4)
        ctk.CTkButton(top, text="Clear", width=70, fg_color=("gray52", "gray35"), hover_color=("gray45", "gray45"),
                      command=self._clear).pack(side="left", padx=4)
        ctk.CTkButton(top, text="\U0001f4be  Save…", width=90, command=self._save).pack(side="left", padx=4)
        ctk.CTkButton(top, text="⏱  Timing test", width=120, fg_color="gray35", hover_color="gray45",
                      command=self._timing_test).pack(side="left", padx=4)
        ctk.CTkLabel(top, text="Filter ID:").pack(side="left", padx=(14, 4))
        self._filter = tk.StringVar()
        ctk.CTkEntry(top, textvariable=self._filter, width=110, placeholder_text="e.g. FFFFE").pack(side="left")
        self._filter.trace_add("write", lambda *_a: self._redraw())
        self._mode = tk.StringVar(value="Every frame")
        ctk.CTkSegmentedButton(top, values=["Every frame", "One row per ID"], variable=self._mode,
                               command=lambda _v: self._redraw()).pack(side="left", padx=(14, 0))
        self._count_lbl = ctk.CTkLabel(top, text="", text_color=("gray38", "gray60"))
        self._count_lbl.pack(side="right")

        # -- frame list
        box = ctk.CTkFrame(self, corner_radius=8)
        box.pack(fill="both", expand=True, padx=18, pady=4)
        cols = ("time", "bus", "dir", "id", "len", "data", "count", "period")
        heads = ("Time (s)", "Bus", "Dir", "ID", "Len", "Data", "Count", "Period (ms)")
        widths = (90, 45, 40, 95, 40, 260, 70, 90)
        self.tree = ttk.Treeview(box, columns=cols, show="headings", style="Volvo.Treeview")
        for c, h, w in zip(cols, heads, widths):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=w, minwidth=30, stretch=(c == "data"), anchor="w")
        theme.follow(lambda: self.tree.tag_configure("tx", foreground=theme.pal()["tx"]))
        vsb = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview,
                            style="Volvo.Vertical.TScrollbar")
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        from .treeutil import autohide
        self.tree.configure(yscrollcommand=autohide(vsb))
        box.grid_rowconfigure(0, weight=1)
        box.grid_columnconfigure(0, weight=1)
        self.tree.bind("<Double-Button-1>", self._copy_to_send)
        enable_autosize(self.tree)

        # -- send
        send = ctk.CTkFrame(self, corner_radius=8)
        send.pack(fill="x", padx=18, pady=(6, 12))
        ctk.CTkLabel(send, text="Send a frame", font=ctk.CTkFont(size=14, weight="bold")).grid(
            row=0, column=0, columnspan=8, sticky="w", padx=10, pady=(8, 2))
        ctk.CTkLabel(send, text="ID (hex)").grid(row=1, column=0, sticky="w", padx=(10, 4))
        self._id = tk.StringVar(value="000FFFFE")
        ctk.CTkEntry(send, textvariable=self._id, width=110).grid(row=1, column=1, padx=4)
        self._ext = tk.BooleanVar(value=True)
        ctk.CTkCheckBox(send, text="29-bit", variable=self._ext, width=70).grid(row=1, column=2, padx=4)
        ctk.CTkLabel(send, text="Data (hex bytes)").grid(row=1, column=3, sticky="w", padx=(10, 4))
        self._data = tk.StringVar()
        ctk.CTkEntry(send, textvariable=self._data, width=240, placeholder_text="e.g. 7A 9C 00 02 00 00").grid(row=1, column=4, padx=4)
        self._bus = tk.StringVar(value="HS")
        ctk.CTkSegmentedButton(send, values=["HS", "MS"], variable=self._bus, width=90).grid(row=1, column=5, padx=8)
        ctk.CTkButton(send, text="➤  Send", width=90, command=self._send_once).grid(row=1, column=6, padx=4)
        self._every = tk.StringVar(value="100")
        rep = ctk.CTkFrame(send, fg_color="transparent")
        rep.grid(row=2, column=0, columnspan=8, sticky="w", padx=10, pady=(6, 10))
        ctk.CTkLabel(rep, text="Repeat every").pack(side="left")
        ctk.CTkEntry(rep, textvariable=self._every, width=60).pack(side="left", padx=4)
        ctk.CTkLabel(rep, text="ms").pack(side="left")
        ctk.CTkButton(rep, text="↻  Start repeating", width=140, command=self._send_repeat).pack(side="left", padx=8)
        ctk.CTkButton(rep, text="■  Stop all repeats", width=140, fg_color="#a33", hover_color="#c44",
                      command=self._stop_repeats).pack(side="left", padx=4)
        self._send_msg = ctk.CTkLabel(rep, text="Double-click a frame above to copy it here.", text_color=("gray38", "gray60"))
        self._send_msg.pack(side="left", padx=12)

    # -- connect -------------------------------------------------------------------
    def _toggle(self):
        if self.connected:
            self._stop.set()
            self._conn_btn.configure(state="disabled", text="Disconnecting…")
            return
        app = self.app
        if app.busy:
            app._status("Busy -- wait for the current action to finish.")
            return
        if app._connected:
            messagebox.showinfo("Logger is connected", parent=self,
                                message="The Logger is using the adapter right now.\n\nDisconnect it first.")
            return
        device = app.selected_device()
        if device is None:
            app._status("No adapter selected (Connection tab → Refresh).")
            return
        self._session = operations.BusSession(device, app.selected_pins(), with_ms=bool(self._ms_var.get()))
        self._stop.clear()
        self.connected = True
        self._conn_btn.configure(text="⏏  Disconnect", fg_color="#a33", hover_color="#c44")
        session = self._session

        def work():
            try:
                session.run(self._q.put, self._stop.is_set,
                            on_status=lambda m: self._q.put(("status", m)))
            except Exception as exc:  # noqa: BLE001 - shown to the user
                self._q.put(("error", exc))
            finally:
                self._q.put(("ended", None))
        threading.Thread(target=work, daemon=True).start()
        self.after(100, self._drain)

    def _ended(self):
        self.connected = False
        self._session = None
        self._conn_btn.configure(state="normal", text="\U0001f50c  Connect",
                                 fg_color=ctk.ThemeManager.theme["CTkButton"]["fg_color"],
                                 hover_color=ctk.ThemeManager.theme["CTkButton"]["hover_color"])

    # -- incoming ------------------------------------------------------------------
    def _drain(self):
        rows = []
        try:
            while True:
                item = self._q.get_nowait()
                if isinstance(item, tuple) and item and item[0] in ("status", "error", "ended"):
                    kind, val = item
                    if kind == "status":
                        self.app._status(val)
                    elif kind == "error":
                        self.app._report_error("live", "CAN", val)
                        self.app._status(f"CAN: {val}")
                    else:
                        self._ended()
                else:
                    rows.extend(item)
        except queue.Empty:
            pass
        if rows:
            self._add(rows)
        if self.connected or not self._q.empty():
            self.after(100, self._drain)

    def _match(self, can_id):
        f = self._filter.get().strip().lower().removeprefix("0x")
        return not f or f in f"{can_id:08x}"

    def _add(self, rows):
        if len(self._frames) + len(rows) > MAX_KEEP:
            del self._frames[:len(rows)]
        self._frames.extend(rows)
        for t, bus, d, cid, data, ext in rows:
            key = (bus, d, cid)
            st = self._by_id.get(key)
            if st is None:
                self._by_id[key] = st = [None, 0, t, None]
            else:
                st[3] = (t - st[2]) * 1000.0
            st[1] += 1
            st[2] = t
        self._count_lbl.configure(text=f"{len(self._frames):,} frames, {len(self._by_id)} IDs")
        if self._paused:
            return
        if self._mode.get() == "Every frame":
            for r in rows:
                if self._match(r[3]):
                    self._insert_frame(r)
            kids = self.tree.get_children()
            if len(kids) > MAX_ROWS:
                self.tree.delete(*kids[:len(kids) - MAX_ROWS])
            self.tree.yview_moveto(1.0)
        else:
            last = {}
            for r in rows:
                last[(r[1], r[2], r[3])] = r
            for key, r in last.items():
                if self._match(r[3]):
                    self._update_id_row(key, r)

    def _values(self, r, count="", period=""):
        t, bus, d, cid, data, ext = r
        return (f"{t:.4f}", bus, d, f"{cid:08X}" if ext else f"{cid:03X}", len(data), _hex(data), count, period)

    def _insert_frame(self, r):
        self.tree.insert("", "end", values=self._values(r), tags=("tx",) if r[2] == "TX" else ())

    def _update_id_row(self, key, r):
        st = self._by_id[key]
        vals = self._values(r, st[1], f"{st[3]:.0f}" if st[3] is not None else "")
        if st[0] is not None and self.tree.exists(st[0]):
            self.tree.item(st[0], values=vals)
        else:
            st[0] = self.tree.insert("", "end", values=vals, tags=("tx",) if r[2] == "TX" else ())

    def _redraw(self):
        self.tree.delete(*self.tree.get_children())
        for st in self._by_id.values():
            st[0] = None
        if self._mode.get() == "Every frame":
            for r in [r for r in self._frames[-MAX_ROWS * 3:] if self._match(r[3])][-MAX_ROWS:]:
                self._insert_frame(r)
            self.tree.yview_moveto(1.0)
        else:
            last = {}
            for r in self._frames:
                last[(r[1], r[2], r[3])] = r
            for key in sorted(last, key=lambda k: (k[0], k[2], k[1])):
                if self._match(last[key][3]):
                    self._update_id_row(key, last[key])

    def _toggle_pause(self):
        self._paused = not self._paused
        self._pause_btn.configure(text="▶  Resume" if self._paused else "⏸  Pause")
        if not self._paused:
            self._redraw()

    def _clear(self):
        self._frames.clear()
        self._by_id.clear()
        self.tree.delete(*self.tree.get_children())
        self._count_lbl.configure(text="")

    def _save(self):
        if not self._frames:
            self.app._status("Nothing to save yet.")
            return
        path = self.app._ask_save("can:export", parent=self, defaultextension=".csv",
                                  initialfile=f"CAN_{time.strftime('%Y-%m-%d_%H-%M-%S')}.csv",
                                  filetypes=[("CSV", "*.csv"), ("All files", "*.*")])
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["time_s", "bus", "dir", "can_id_hex", "ext", "len", "data_hex"])
            for t, bus, d, cid, data, ext in self._frames:
                w.writerow([f"{t:.6f}", bus, d, f"{cid:X}", int(bool(ext)), len(data), _hex(data)])
        self.app._status(f"Saved {len(self._frames):,} frames to {path}")

    # -- send ----------------------------------------------------------------------
    def _frame(self):
        try:
            can_id, data = operations.parse_frame_text(self._id.get(), self._data.get())
        except ValueError as exc:
            self._send_msg.configure(text=str(exc), text_color=("#9a6700", "#e5a50a"))
            return None
        if not self._ext.get() and can_id > 0x7FF:
            self._send_msg.configure(text="An 11-bit ID is at most 7FF. Tick 29-bit for bigger IDs.",
                                     text_color=("#9a6700", "#e5a50a"))
            return None
        if not self.connected or self._session is None:
            self._send_msg.configure(text="Connect first.", text_color=("#9a6700", "#e5a50a"))
            return None
        return can_id, data

    def _send_once(self):
        f = self._frame()
        if f:
            self._session.send(f[0], f[1], extended=bool(self._ext.get()), bus=self._bus.get())
            self._send_msg.configure(text=f"Sent {f[0]:X}  {_hex(f[1])}", text_color=("gray38", "gray60"))

    def _send_repeat(self):
        f = self._frame()
        if not f:
            return
        try:
            ms = int(self._every.get())
            if ms < 5:
                raise ValueError
        except ValueError:
            self._send_msg.configure(text="Repeat time must be a whole number of ms, 5 or more.",
                                     text_color=("#9a6700", "#e5a50a"))
            return
        self._repeat_n += 1
        self._session.repeat(self._repeat_n, f[0], f[1], ms, extended=bool(self._ext.get()), bus=self._bus.get())
        self._send_msg.configure(text=f"Repeating {f[0]:X}  {_hex(f[1])} every {ms} ms "
                                      "(Stop all repeats to end)", text_color=("gray38", "gray60"))

    def _stop_repeats(self):
        if self._session is not None:
            self._session.stop_repeat()
        self._send_msg.configure(text="All repeats stopped.", text_color=("gray38", "gray60"))

    def _copy_to_send(self, _event):
        sel = self.tree.selection()
        if not sel:
            return
        vals = self.tree.item(sel[0], "values")
        self._id.set(vals[3])
        self._data.set(vals[5])
        self._ext.set(len(vals[3]) > 3)
        self._bus.set(vals[1])

    # -- adapter timing-quality probe (safe, listen only) --------------------------
    def _timing_test(self):
        """Measure the adapter's RX-timestamp quality -- the first go/no-go for a
        Mongoose-only CEM crack. Passive: nothing is sent, nothing touches the CEM."""
        app = self.app
        if self.connected:
            messagebox.showinfo("Stop the live watch first", parent=self,
                                message="The timing test needs the adapter to itself.\n\n"
                                        "Disconnect the live watch, then run it again.")
            return

        def work():
            res = operations.timing_steadiness_test(
                app.selected_device(), app.selected_pins(),
                on_status=app._cb_status(), should_stop=app.stop_flag.is_set)
            self.after(0, lambda: self._show_timing(res))

        app._run(work, log="live", car=True)

    def _timing_report(self, res):
        heads = {"promising": "Looks promising", "marginal": "Borderline",
                 "no_go": "Not viable with this adapter", "too_few": "Not enough data"}
        lines = [heads.get(res.get("verdict"), "Result"), "", res.get("message", "")]
        if "step_us" in res:
            lines += [
                "",
                f"Frames seen:      {res['frames']:,}",
                f"Reference frame:  ID {res['ref_id']:X}  ({res['ref_count']:,} times)",
                f"Timestamp step:   ~{res['step_us']} us  (finer is better)",
                f"Typical spacing:  {res['period_us'] / 1000:.2f} ms",
                f"Spacing jitter:   ~{res['jitter_us']:.0f} us  (includes the sender's own jitter)",
            ]
        return "\n".join(lines)

    def _show_timing(self, res):
        messagebox.showinfo("Adapter timing test", parent=self, message=self._timing_report(res))
        self.app._status("Timing test done.")

    def shutdown(self):
        self._stop.set()
