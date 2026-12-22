"""NoDiCE desktop app -- styled to match the v1.5.0 wrapper UI.

Dark theme, left sidebar (Connection / Flasher / Logger), colored action
buttons, and the full Logger (parameters table with live values + min/max,
Graphs, and a Messages strip). Built with customtkinter + matplotlib, which the launcher
installs automatically on first run.

All adapter work runs on background threads and reports back through a
thread-safe queue drained on a timer. Everything reads safely; Flash writes and
asks for confirmation + auto-backup first.
"""

import json
import os
import queue
import re
import shutil
import sys
import threading
import time
import traceback
from collections import deque

import tkinter as tk
from tkinter import filedialog, ttk

from . import dialogs as messagebox

import customtkinter as ctk

from .. import __version__
from .. import checksums
from .. import operations
from .. import fast_ops
from .. import updater
from ..platforms import p1
from ..platforms import registry as platforms
from ..a2l import split_index as a2l_split_index
from .. import power
from .. import vbatt
from ..j2534 import J2534Error
from ..j2534.dllinfo import process_bits
from ..logging_params import load_plot_layout, save_parameters
from . import theme
from .liveplot import LivePlotSlot
from .param_dialog import ParamDialog
from .key_dialog import GitHubKeyDialog
from .a2l_dialog import A2LPicker, A2LState
from ..logging_params import a2l_corrections, clash, clash_text, duplicates
from .flash_warning import FlashWarningDialog, GO_TO_READ, PROCEED
from .vbatt_dialog import VoltageDialog, INFO as VB_INFO, PRESTART as VB_PRESTART, DURING as VB_DURING

from .treeutil import autohide as enable_autohide, enable_autosize
from ..wican_link import WirelessAdapter
from .wireless import COMPARE, FLASH, WIRED, WIRELESS, WirelessMixin
from .icon import apply_main_icon  # noqa: E402  (shared with popups)
from ..settings import Settings, SORT_USED, SORT_AZ  # noqa: E402

ECU_PRESETS = [
    ("Engine ECM (petrol) 0x7A", 0x7A),
    ("TCM 0x6E", 0x6E),
    ("CEM 0x50", 0x50),
    ("DIM 0x51", 0x51),
    ("DEM 0x1A", 0x1A),
]


from ..can import traffic  # noqa: E402
from ..paths import can_log_dir, error_log_path, log_dir, default_datalog_folder, open_in_explorer, temp_log_dir  # noqa: E402

DEFAULT_LOG_FOLDER = default_datalog_folder()


def merge_csv_files(sources, dest):
    """Join session CSVs into one file, keeping only the first header (old UI)."""
    header = None
    with open(dest, "w", newline="", encoding="utf-8") as out:
        first = True
        for src in sources:
            if not os.path.exists(src):
                continue
            with open(src, newline="", encoding="utf-8") as inp:
                line = inp.readline()
                if not line:
                    continue                    # empty session file
                if first or line != header:
                    if not first:
                        out.write("\n")        # parameters changed: new header block
                    header = line
                    out.write(line)
                shutil.copyfileobj(inp, out, 1 << 20)   # the rest in 1 MB blocks
            first = False


def _write_error_log(exc):
    """Append the error + traceback to the error log; return its path."""
    path = error_log_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8", errors="replace") as fh:
            fh.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')}  NoDiCE v{__version__} "
                     f"({process_bits()}-bit) ===\n")
            fh.write("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
            cause = exc.__cause__
            if cause is not None:
                fh.write(f"caused by: {type(cause).__name__}: {cause}\n")
        return path
    except Exception:
        return None


CLOSE_TIMEOUT_S = 5.0     # tearing the window down longer than this: just end the process


def _set_windows_app_id():
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("NoDiCE.VolvoTool")
    except Exception:
        pass


class NoDiceApp(WirelessMixin, ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode(Settings().get("appearance") or theme.APPEARANCE)
        ctk.AppearanceModeTracker.add(theme.changed)   # re-color tables and plots on a switch
        ctk.set_default_color_theme(theme.COLOR_THEME)
        self.title(f"NoDiCE  v{__version__}")
        self.geometry(theme.WINDOW_SIZE)
        self.minsize(*theme.WINDOW_MIN)
        self._apply_icon()

        self.devices = []
        self.events = queue.Queue()
        self.busy = False
        self._progress_max = 0
        self._job_start = 0.0
        self._job_log = "flasher"
        self._job_status = ""
        self._job_done_n = 0
        self._job_addr = None

        # Flasher / general stop flag.
        self.stop_flag = threading.Event()
        # Pause (from the battery popup): a Read/Flash waits between blocks while set.
        self.pause_flag = threading.Event()
        self._job_kind = None            # "read" | "flash" while one runs
        self._vbatt_ignored = False      # "Ignore -RISKY" pressed during this job
        self._vbatt_dialog = None
        self._vbatt_dll = None           # selected adapter's driver (read by the voltage thread)

        # Logger state.
        self.params = []                 # list[LogParameter]
        self.ecu_path = ""
        self._logger_stop = threading.Event()
        self._logger_thread = None
        self._connected = False
        self._recording = False
        self._logger_session = None      # running LoggerSession while connected
        self._ui_refresh_pending = None
        self._row_cache = {}
        self._rate = None                # polls-per-second measurement
        self._page = None
        self._matching = False
        self._csv_active = None          # temp session file while recording
        self._log_temp_files = []        # recorded sessions not yet saved
        self._log_session_n = 0
        self._log_save_counter = 1
        self._live = {}                  # name -> latest value
        self._minmax = {}                # name -> (min, max)
        self._plot_history = {}          # name -> deque[(t, value)]
        self._plot_start = None
        self._plot_count = 1
        self._show_selected_only = False
        self._row_by_name = {}

        # Remembered between sessions (adapter, pins, ECU, sort order).
        self.settings = Settings()
        pin_labels = [t for t, _ in p1.PIN_CHOICES]
        ecu_labels = [t for t, _ in ECU_PRESETS]
        saved_pins, saved_ecu = self.settings.get("pins"), self.settings.get("ecu")
        self.device_var = tk.StringVar()
        self.pins_var = tk.StringVar(value=saved_pins if saved_pins in pin_labels else pin_labels[0])
        self.ecu_var = tk.StringVar(value=saved_ecu if saved_ecu in ecu_labels else ecu_labels[0])
        saved_plat = self.settings.get("platform")
        self.platform_var = tk.StringVar(value=saved_plat if saved_plat in platforms.PLATFORMS else platforms.DEFAULT)
        self.sort_var = tk.StringVar(value="Most used" if self.settings.get("sort") == SORT_USED else "A–Z")
        self.baud_var = tk.StringVar(value=self.settings.get("baud") or "")

        # Wired (J2534) or Wireless (WiCAN Pro), see wireless.py.
        self.link_var = tk.StringVar(value=WIRELESS if self.settings.get("link") == WIRELESS else WIRED)
        self.wireless_var = tk.StringVar()
        self._record_when_connected = False
        self._wl_passwords = {}          # adapter -> admin password, for this session only
        self._load_wireless()

        self._build()
        self._refresh_devices()
        self._apply_link()
        for var, key in ((self.device_var, "device"), (self.pins_var, "pins"), (self.ecu_var, "ecu"),
                         (self.platform_var, "platform"), (self.wireless_var, "wireless")):
            var.trace_add("write", lambda *_a, v=var, k=key: self._remember(k, v.get()))
        self.baud_var.trace_add("write", lambda *_a: self._on_baud_change())
        self._on_baud_change()
        self.device_var.trace_add("write", lambda *_a: self._on_device_for_vbatt())
        self.vbatt = vbatt.VoltageMonitor(lambda: self._vbatt_dll, lambda v: self._post("vbatt", v))
        self._on_device_for_vbatt()
        self.vbatt.start()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._mark_logger_saved()        # baseline for the unsaved-changes prompt
        self._awake_held = False
        self.after(1000, self._awake_tick)
        self.after(120, self._drain)

    # -- icon -----------------------------------------------------------------
    def _apply_icon(self):
        # Also the default for every popup/messagebox, so they all show NoDiCE's icon.
        apply_main_icon(self)

    # -- selection helpers ----------------------------------------------------
    def selected_device(self):
        """The wired adapter to use (None while Wireless is picked)."""
        if self.wireless_on:
            return None
        label = self.device_var.get()
        for i, d in enumerate(self.devices):
            if d.label == label:
                return d
        return self.devices[0] if self.devices else None

    def selected_pins(self):
        for text, value in p1.PIN_CHOICES:
            if text == self.pins_var.get():
                return value
        return p1.PINS_DEFAULT

    def selected_ecu(self):
        for text, value in ECU_PRESETS:
            if text == self.ecu_var.get():
                return value
        return 0x7A

    # -- layout ---------------------------------------------------------------
    def _build(self):
        sb = ctk.CTkFrame(self, width=theme.SIDEBAR_WIDTH, corner_radius=0)
        sb.pack(side="left", fill="y")
        sb.pack_propagate(False)
        ctk.CTkLabel(sb, text="\U0001f527 NoDiCE",
                     font=ctk.CTkFont(size=17, weight="bold")).pack(pady=(22, 2))
        ctk.CTkLabel(sb, text=f"v{__version__}", font=ctk.CTkFont(size=11),
                     text_color=("gray40", "gray55")).pack()
        ctk.CTkLabel(sb, text="").pack(pady=6)

        self._nav = {}
        self._nav["connection"] = self._nav_btn(sb, "\U0001f50c  Connection", lambda: self._show("connection"))
        self._nav["flasher"] = self._nav_btn(sb, "⚡  Flasher", lambda: self._show("flasher"))
        self._nav["logger"] = self._nav_btn(sb, "\U0001f4ca  Logger", lambda: self._show("logger"))
        self._nav["dtc"] = self._nav_btn(sb, "\U0001f6a8  DTCs", lambda: self._show("dtc"))
        self._nav["checksum"] = self._nav_btn(sb, "\u2714  Checksum", lambda: self._show("checksum"))
        self._nav["pin"] = self._nav_btn(sb, "\U0001f510  PIN", lambda: self._show("pin"))
        self._nav["canbus"] = self._nav_btn(sb, "\U0001f4e1  CAN", lambda: self._show("canbus"))
        self._nav["convert"] = self._nav_btn(sb, "\U0001f9ee  Convert", lambda: self._show("convert"))
        # Settings (updates, error log) sits apart at the bottom of the sidebar.
        self._nav["settings"] = self._nav_btn(sb, "⚙  Settings", lambda: self._show("settings"))
        self._nav["settings"].pack_configure(side="bottom", pady=(2, 16))
        # Battery voltage, visible on every page; click for the meter.
        self._vbatt_btn = ctk.CTkButton(sb, text="\U0001f50b  -- V", anchor="w", height=36,
                                        fg_color="transparent", hover_color=("gray70", "gray30"),
                                        text_color=("gray40", "gray55"), font=ctk.CTkFont(size=15, weight="bold"),
                                        command=self._show_vbatt)
        self._vbatt_btn.pack(side="bottom", fill="x", padx=10, pady=(2, 6))

        self._view = ctk.CTkFrame(self, corner_radius=0, fg_color="transparent")
        self._view.pack(side="right", fill="both", expand=True)

        self.frames = {}
        self._build_connection()
        self._build_flasher()
        self._build_logger()
        self._build_checksum()
        self._build_pin()
        from .canbus_page import CanBusPage
        self.canbus = CanBusPage(self._view, self)
        self.frames["canbus"] = self.canbus
        from .dtc_page import DtcPage
        self.dtc = DtcPage(self._view, self)
        self.frames["dtc"] = self.dtc
        from .convert_page import ConvertPage
        self.convert = ConvertPage(self._view, self)
        self.frames["convert"] = self.convert
        self._build_settings()

        # Shared progress + status at the very bottom.
        bar = ctk.CTkFrame(self._view, fg_color="transparent")
        bar.pack(fill="x", side="bottom", padx=16, pady=(0, 8))
        self.progress = ctk.CTkProgressBar(bar)
        self.progress.set(0)
        self.status_var = tk.StringVar(value="Ready.")
        self._status_label = ctk.CTkLabel(bar, textvariable=self.status_var, anchor="w",
                                           text_color=("gray38", "gray60"))
        self._status_label.pack(fill="x")
        # The bar only appears while a job runs (see _run / _job_finished); when
        # nothing is happening it stays hidden so the bottom row is just status.

        self._update_untested_banner()
        self._apply_feature_gating()
        self._show("connection")
        self._resize_after = None
        self._last_size = None
        self._last_resize_t = 0.0
        self._frozen = False
        self.bind("<Configure>", self._on_root_configure, add="+")

    # -- fast resizing -------------------------------------------------------
    RESIZE_SETTLE_MS = 140

    def _on_root_configure(self, event):
        """Lay the content out once when resizing stops, not on every step.

        While the window edge is being dragged, Tk would re-layout and redraw
        every rounded widget dozens of times a second (slow on Windows). We
        hide the page during the drag and show it again at the final size.
        A single jump (maximize / restore) is laid out straight away.
        """
        if event.widget is not self:
            return
        size = (event.width, event.height)
        if size == self._last_size:
            return
        self._last_size = size
        now = time.monotonic()
        dragging = (now - self._last_resize_t) * 1000 < self.RESIZE_SETTLE_MS
        self._last_resize_t = now
        if dragging and not self._frozen:
            self._frozen = True
            self._view.pack_forget()
        if self._resize_after is not None:
            self.after_cancel(self._resize_after)
        self._resize_after = self.after(self.RESIZE_SETTLE_MS, self._thaw)

    def _thaw(self):
        self._resize_after = None
        if self._frozen:
            self._frozen = False
            self._view.pack(side="right", fill="both", expand=True)

    def _nav_btn(self, parent, label, cmd):
        b = ctk.CTkButton(parent, text=label, anchor="w", height=42,
                          fg_color="transparent", hover_color=("gray70", "gray30"),
                          text_color=("gray10", "gray90"), command=cmd,
                          font=ctk.CTkFont(size=14))
        b.pack(fill="x", padx=10, pady=2)
        return b

    # Which capability each sidebar page needs to be visible (None = always).
    _NAV_ORDER = ["connection", "flasher", "logger", "dtc", "checksum", "pin", "canbus", "convert"]
    _NAV_CAP = {"logger": ("logger",), "dtc": ("obd", "d2dtc"),
                "checksum": ("checksum",), "pin": ("pin",)}

    def _nav_visible(self, key, plat):
        caps = self._NAV_CAP.get(key)
        return True if caps is None else any(platforms.has_cap(plat, c) for c in caps)

    def _apply_feature_gating(self):
        """Show only the sidebar pages that apply to the selected platform
        (Gordon: pick P1 and the P2/P3-only things shouldn't appear). Connection,
        Flasher, CAN and Settings are always available."""
        if not getattr(self, "_nav", None):
            return
        plat = self.selected_platform()
        for key in self._NAV_ORDER:          # repack in order so nothing jumps
            self._nav[key].pack_forget()
        for key in self._NAV_ORDER:
            if self._nav_visible(key, plat):
                self._nav[key].pack(fill="x", padx=10, pady=2)
        if self._page in self._NAV_CAP and not self._nav_visible(self._page, plat):
            self._show("connection")         # current page was hidden
        # Experimental dashboard controls only where the platform has a DIM.
        dim_row = getattr(self, "_dim_row", None)
        if dim_row is not None:
            if platforms.has_cap(plat, "dimset"):
                dim_row.pack(fill="x", pady=(0, 4))
            else:
                dim_row.pack_forget()
        ford_row = getattr(self, "_ford_row", None)
        if ford_row is not None:
            if platforms.protocol(plat) == "ford":
                ford_row.pack(fill="x", pady=(0, 6), after=self._ford_row_anchor)
            else:
                ford_row.pack_forget()
        # Security-access inputs only for the non-D2 platforms that need them.
        sec_row = getattr(self, "_sec_row", None)
        if sec_row is not None:
            if platforms.protocol(plat) not in ("d2", "ford"):
                sec_row.pack(fill="x", pady=(0, 4))
            else:
                sec_row.pack_forget()

    def _show(self, name):
        self._page = name
        for f in self.frames.values():
            f.pack_forget()
        for key, btn in self._nav.items():
            btn.configure(fg_color=("gray75", "gray28") if key == name else "transparent")
        self.frames[name].pack(fill="both", expand=True, padx=16, pady=16)

    # ---- Connection ---------------------------------------------------------
    def _build_connection(self):
        f = ctk.CTkFrame(self._view, corner_radius=12)
        self.frames["connection"] = f
        ctk.CTkLabel(f, text="Connection Settings",
                     font=ctk.CTkFont(size=19, weight="bold")).pack(anchor="w", padx=18, pady=(14, 2))
        ctk.CTkLabel(f, text="Adapter, car platform, CAN pins (dual-CAN) and target ECU used by Flasher and Logger.",
                     text_color=("gray38", "gray60")).pack(anchor="w", padx=18)

        grid = ctk.CTkFrame(f, fg_color="transparent")
        grid.pack(fill="x", padx=18, pady=10)
        self._row_label(grid, 0, "Connection:")
        ctk.CTkSegmentedButton(grid, values=[WIRED, WIRELESS], variable=self.link_var,
                               command=self._on_link_change).grid(row=0, column=1, sticky="w", padx=4, pady=6)
        # One adapter row: the list and its button follow the choice above.
        self._dev_label = self._row_label(grid, 1, "J2534 adapter:")
        self._dev_om = self._option(grid, 1, self.device_var, [])
        self._wl_om = self._option(grid, 1, self.wireless_var, [])
        self._refresh_btn = ctk.CTkButton(grid, text="\U0001f504 Refresh", width=95, command=self._refresh_devices)
        self._refresh_btn.grid(row=1, column=2, padx=6)
        from .grouped_menu import GroupedOptionMenu
        self._row_label(grid, 2, "Car Platform:")
        self._plat_om = GroupedOptionMenu(grid, self.platform_var, platforms.GROUPS,
                                          label=platforms.label, width=320)
        self._plat_om.grid(row=2, column=1, sticky="we", padx=4, pady=6)
        self._plat_note = ctk.CTkLabel(grid, text="", text_color=("#9a6700", "#e5a50a"), anchor="w", justify="left", wraplength=360)
        self._plat_note.grid(row=2, column=2, sticky="w", padx=6)
        self.platform_var.trace_add("write", lambda *_a: self._on_platform_change())
        pins_label = self._row_label(grid, 3, "CAN pins:")
        self._pins_om = self._option(grid, 3, self.pins_var, [])
        self._row_label(grid, 4, "Target ECU:")
        self._ecu_om = self._option(grid, 4, self.ecu_var, [])
        baud_label = self._row_label(grid, 5, "CAN Baud Rate:")
        self._baud_om = self._option(grid, 5, self.baud_var, [])
        # A wireless adapter always uses pins 6+14 at 500k: nothing to pick.
        self._wired_rows = [pins_label, self._pins_om, baud_label, self._baud_om]
        self._row_label(grid, 6, "Sort lists:")
        ctk.CTkSegmentedButton(grid, values=["Most used", "A–Z"], variable=self.sort_var,
                               command=self._on_sort_change).grid(row=6, column=1, sticky="w", padx=4, pady=6)
        grid.columnconfigure(1, weight=1)
        self._apply_sort()

        brow = ctk.CTkFrame(f, fg_color="transparent")
        brow.pack(fill="x", padx=18)
        ctk.CTkButton(brow, text="Detect Adapter", command=self._on_detect).pack(side="left")
        identify = ctk.CTkButton(brow, text="\U0001f50d  Identify", command=self._on_identify)
        identify.pack(side="left", padx=8)
        self._wired_btns = [identify]    # greyed out while Wireless is picked
        self.auto_platform_var = tk.BooleanVar(value=self.settings.get("auto_platform") is not False)
        ctk.CTkCheckBox(brow, text="Auto-select platform", variable=self.auto_platform_var,
                        command=lambda: self._remember("auto_platform", bool(self.auto_platform_var.get()))
                        ).pack(side="left", padx=8)

        self.conn_log = self._log_box(f)

    @staticmethod
    def _row_label(parent, row, text):
        lb = ctk.CTkLabel(parent, text=text, width=120, anchor="w")
        lb.grid(row=row, column=0, sticky="w", padx=4, pady=6)
        return lb

    @staticmethod
    def _option(parent, row, var, values):
        om = ctk.CTkOptionMenu(parent, variable=var, values=values or [""], width=320)
        om.grid(row=row, column=1, sticky="we", padx=4, pady=6)
        return om

    # ---- remembered settings + list sorting --------------------------------
    def _remember(self, key, value):
        self.settings.set(key, value)
        self.settings.save()

    def _on_sort_change(self, value):
        self.settings.set("sort", SORT_USED if value == "Most used" else SORT_AZ)
        self.settings.save()
        self._apply_sort()

    def _apply_sort(self):
        st = self.settings
        self._dev_om.configure(values=st.sort_labels("device", [d.label for d in self.devices]) or [""])
        self._show_wireless_list()
        self._pins_om.configure(values=st.sort_labels("pins", [t for t, _ in p1.PIN_CHOICES]))
        self._ecu_om.configure(values=st.sort_labels("ecu", [t for t, _ in ECU_PRESETS]))
        # Grouped by maker; Most used / A-Z sorts within each group (A-Z by the shown name).
        groups = []
        for head, keys in platforms.GROUPS:
            if st.get("sort") == SORT_USED:
                order = st.sort_labels("platform", keys)
            else:
                order = sorted(keys, key=lambda k: platforms.label(k).lower())
            groups.append((head, order))
        self._plat_om.set_groups(groups)
        self._baud_om.configure(values=[self._baud_default_label()]
                                + st.sort_labels("baud", [str(b) for b in p1.CAN_BAUDRATES]))

    def _count_use(self):
        """Called when an action actually uses the current choices."""
        if self.wireless_on:
            self.settings.count_use("wireless", self.wireless_var.get())
        else:
            self.settings.count_use("device", self.device_var.get())
            self.settings.count_use("pins", self.pins_var.get())
        self.settings.count_use("ecu", self.ecu_var.get())
        self.settings.count_use("platform", self.platform_var.get())
        if self.baud_var.get().isdigit() and not self.wireless_on:
            self.settings.count_use("baud", self.baud_var.get())
        self.settings.save()
        if self.settings.get("sort") == SORT_USED:
            self._apply_sort()

    def selected_platform(self):
        return self.platform_var.get() or platforms.DEFAULT

    # -- CAN Baud Rate --------------------------------------------------------
    def _baud_default_label(self):
        return f"Default ({platforms.default_baud(self.selected_platform())})"

    def selected_baud(self):
        """HS CAN speed in bit/s: the picked number, or the platform's default."""
        v = self.baud_var.get().strip()
        return int(v) if v.isdigit() else platforms.default_baud(self.selected_platform())

    def _on_baud_change(self):
        v = self.baud_var.get()
        if not v.isdigit() and v != self._baud_default_label():
            self.baud_var.set(self._baud_default_label())    # also fires this again
            return
        operations.HS_BAUDRATE = self.selected_baud()
        self._remember("baud", v if v.isdigit() else "")

    def _update_untested_banner(self):
        banner = getattr(self, "_untested_banner", None)
        if banner is None:
            return
        plat = self.selected_platform()
        if platforms.tested(plat):
            banner.pack_forget()
        else:
            banner.configure(text=f"\u26a0  NEVER BEFORE TESTED on {platforms.label(plat)}   \u24d8")
            banner.pack(fill="x", padx=14, pady=(12, 0), before=self._flasher_title)

    def _explain_untested(self):
        plat = self.selected_platform()
        messagebox.showwarning(f"{platforms.label(plat)}: never before tested", parent=self,
                               message=platforms.UNTESTED_TEXT.format(p=platforms.label(plat)))

    def _on_platform_change(self):
        plat = self.selected_platform()
        self._update_untested_banner()
        if hasattr(self, "_baud_om"):
            if not self.baud_var.get().isdigit():
                self.baud_var.set(self._baud_default_label())
            self._apply_sort()
        self._plat_note.configure(text="" if platforms.supported(plat) else
                                  "Not supported yet: car actions only work on P1. The CAN tab works on any car.")
        st = getattr(self, "_a2l_state", None)
        if st is not None and st.platform != plat:
            self._a2l_state = A2LState(plat)      # each platform has its own A2L
        if hasattr(self, "dtc"):
            self.dtc.refresh_modules()            # module picker follows the platform
        self._apply_feature_gating()

    def _platform_ok(self):
        """Gate before any car action. P1 runs as proven. Every other platform
        is allowed now too (Gordon enabled them), but it has NEVER been tested
        on a car, so it goes ahead only after a clear one-time confirmation each
        session; the flash itself still shows its own warning on top of this."""
        plat = self.selected_platform()
        if platforms.tested(plat):
            return True
        if plat in getattr(self, "_untested_ok", set()):
            return True
        if not messagebox.askyesno(
                f"{plat}: never tested on a car", parent=self, icon="warning", default="no",
                message=platforms.UNTESTED_TEXT.format(p=platforms.label(plat))
                + "\n\nNoDiCE will still try. Go ahead on " + platforms.label(plat) + "?"):
            return False
        self._untested_ok = getattr(self, "_untested_ok", set()) | {plat}
        return True

    def _can_tab_connected(self):
        """The CAN tab holds the adapter open; say so instead of failing."""
        if getattr(self, "canbus", None) is not None and self.canbus.connected:
            messagebox.showinfo("CAN tab is connected", parent=self,
                                message="The CAN tab is using the adapter right now.\n\n"
                                        "Disconnect it on the CAN page, then try again.")
            return True
        return False

    # -- crash safety ------------------------------------------------------------
    def report_callback_exception(self, exc_type, exc, tb):
        """An error in any button, timer or event: log it, say so on the status
        line, and keep going (Tk's default just prints it where nobody sees)."""
        from .. import rescue
        if exc is None:
            exc = exc_type()
        if exc.__traceback__ is None:
            exc = exc.with_traceback(tb)
        rescue.log_exception(exc, "a button or screen update")
        if isinstance(exc, MemoryError):
            self._free_memory()
        now = time.time()
        if now - getattr(self, "_last_error_note", 0) > 5:
            self._last_error_note = now
            try:
                self._status("Something went wrong there and was skipped "
                             "(details in Settings > Error Log). NoDiCE is still running.")
            except Exception:
                pass

    def _free_memory(self):
        """Out of memory: drop what can be rebuilt (plot history) and collect."""
        import gc
        try:
            for h in getattr(self, "_plot_history", {}).values():
                h.clear()
        except Exception:
            pass
        gc.collect()

    def _after_unclean_exit(self, previous):
        from .. import rescue
        recovered = []
        try:
            recovered = rescue.recover_temp_logs(temp_log_dir(), self._current_log_folder())
        except Exception as exc:  # noqa: BLE001
            rescue.log_exception(exc, "recovering datalogs")
        msg = ("NoDiCE closed unexpectedly last time"
               + (f" (v{previous.get('version')})" if previous.get("version") else "") + ". "
               + ("Python recorded where it was; " if previous.get("crash") else
                  "Nothing inside NoDiCE recorded an error, so the PC or Windows most likely ended it; ")
               + "the details are in Settings > Error Log.")
        if recovered:
            msg += ("\n\nThe datalog that was recording was saved as:\n"
                    + "\n".join(os.path.basename(p) for p in recovered)
                    + f"\nin {os.path.dirname(recovered[0])}")
        try:
            messagebox.showinfo("NoDiCE closed unexpectedly", parent=self, message=msg)
        except Exception:
            pass

    def _on_close(self):
        if self.busy and not messagebox.askyesno(
                "A job is still running", parent=self, default="no", icon="warning",
                message="NoDiCE is still talking to the car.\n\nClosing now stops it. Stopping a FLASH part-way "
                        "can leave the ECU unable to start until it's flashed again.\n\nClose anyway?"):
            return
        if self.params and self._logger_dirty():
            ans = messagebox.askyesnocancel(
                "Unsaved logger changes", parent=self,
                message="Your logger parameters or plot layout have changed "
                        "since you last saved.\n\nSave them before closing?")
            if ans is None:
                return               # Cancel -> stay open
            if ans:                  # Yes -> save, then close
                self._save_params()
                if self.params and self._logger_dirty():
                    return           # save was cancelled at the file dialog
            # No -> fall through and close without saving
        self._shutdown()

    def _shutdown(self):
        """Close for good. Every step is guarded so one failing can't stop the
        close, and the window disappears at once. Gordon's Error Log (v0.5.12)
        showed Tk's own destroy hanging 20+ s twice, so if tearing the window
        down takes more than a few seconds NoDiCE simply ends the process
        (settings are saved first)."""
        from .. import rescue
        self._closing = True              # the freeze watchdog stands down
        steps = [
            ("CAN page", lambda: self.canbus.shutdown() if getattr(self, "canbus", None) is not None else None),
            ("settings", self._save_connection_settings),
            ("battery meter", self.vbatt.stop),
            ("background jobs", self.pause_flag.clear),
        ]
        for name, step in steps:
            try:
                step()
            except Exception as exc:  # noqa: BLE001 - keep closing
                rescue.log_exception(exc, f"closing ({name})")
        rescue.mark_clean_exit()
        rescue.exit_if_stuck(CLOSE_TIMEOUT_S)
        try:
            g = self.grab_current()
            if g is not None:
                g.grab_release()
        except Exception:
            pass
        try:
            self.withdraw()
        except Exception:
            pass
        try:
            self.destroy()
        except Exception as exc:  # noqa: BLE001
            rescue.log_exception(exc, "closing the window")

    def _save_connection_settings(self):
        self.settings.set("device", self.device_var.get())
        self.settings.set("pins", self.pins_var.get())
        self.settings.set("ecu", self.ecu_var.get())
        self.settings.set("platform", self.platform_var.get())
        self.settings.save()

    # ---- Checksum page ------------------------------------------------------
    def _build_checksum(self):
        f = ctk.CTkFrame(self._view, corner_radius=12)
        self.frames["checksum"] = f
        ctk.CTkLabel(f, text="Checksums", font=ctk.CTkFont(size=19, weight="bold")).pack(anchor="w", padx=18, pady=(14, 2))
        ctk.CTkLabel(f, text="Check and correct the checksums of a full 2 MB P1 ME9.0 file. "
                     "Works on the file only; nothing is sent to the car.",
                     text_color=("gray38", "gray60")).pack(anchor="w", padx=18)
        body = ctk.CTkFrame(f, fg_color="transparent")
        body.pack(fill="x", padx=18, pady=(10, 0))
        self.cs_file = self._file_row(body, "File (.bin):", types=[("Binary", "*.bin"), ("All files", "*.*")])
        ctk.CTkLabel(body, text="The ECU checks two tables when it starts: the code table at 0x0A0000 and the "
                     "calibration table inside the maps. Edited maps need both corrected, or the car "
                     "won't start. Your original file is never changed: corrections go to a new file.",
                     text_color=("gray38", "gray60"), wraplength=900, justify="left").pack(anchor="w", pady=(4, 0))
        row = ctk.CTkFrame(body, fg_color="transparent")
        row.pack(anchor="w", pady=8)
        ctk.CTkButton(row, text="\U0001f50d  Check", command=self._on_cs_check).pack(side="left")
        ctk.CTkButton(row, text="\U0001f4be  Save corrected copy…", fg_color=theme.GREEN,
                      hover_color=theme.GREEN_HOVER, command=self._on_cs_fix).pack(side="left", padx=8)
        self.cs_log = self._log_box(f)

    def _cs_load(self):
        path = self.cs_file.get().strip()
        if not path:
            self._status("Choose a .bin file (Checksum page)."); return None, None
        try:
            with open(path, "rb") as fh:
                return path, fh.read()
        except OSError as exc:
            self._log(self.cs_log, f"Couldn't open the file: {exc}"); return None, None

    def _cs_report(self, path, data):
        res = checksums.check(data)
        self._log(self.cs_log, f"\n{os.path.basename(path)}  ({len(data):,} bytes)")
        if res["problem"]:
            self._log(self.cs_log, "  " + res["problem"])
            self._status("Checksums not checked."); return res
        for b in res["blocks"]:
            self._log(self.cs_log, "  " + b.describe())
        summary = checksums.summary(res)
        self._log(self.cs_log, "  " + summary)
        self._status(summary)
        return res

    def _on_cs_check(self):
        path, data = self._cs_load()
        if data is not None:
            self._cs_report(path, data)

    def _on_cs_fix(self):
        path, data = self._cs_load()
        if data is None:
            return
        res = self._cs_report(path, data)
        if res["problem"]:
            return
        if res["ok"]:
            self._log(self.cs_log, "  Nothing to correct.")
            return
        try:
            fixed = checksums.correct(data)
        except ValueError as exc:
            self._log(self.cs_log, f"  {exc}"); self._status("Nothing saved."); return
        stem, ext = os.path.splitext(os.path.basename(path))
        out = self._ask_save("checksum:save", title="Save the corrected copy",
                                           initialfile=f"{stem}_checksum{ext or '.bin'}",
                                           defaultextension=".bin", filetypes=[("Binary", "*.bin")])
        if not out:
            self._status("Not saved."); return
        if os.path.abspath(out) == os.path.abspath(path):
            messagebox.showwarning("Pick a new name", parent=self,
                                   message="Save the corrected copy under a new name, so your original stays as it was.")
            return
        try:
            with open(out, "wb") as fh:
                fh.write(fixed)
        except OSError as exc:
            self._log(self.cs_log, f"  Couldn't save: {exc}"); return
        again = checksums.check(fixed)
        self._log(self.cs_log, f"  Saved {out}  (re-checked: {'ALL OK' if again['ok'] else 'STILL WRONG'})")
        self._status("Corrected copy saved." if again["ok"] else "Re-check failed -- don't flash it.")

    @staticmethod
    def _slim_ctk(frame):
        """Slim the CustomTkinter scrollable-frame scrollbar to match the ttk
        ones (thin, subtle). Best-effort -- its scrollbar is a private attr."""
        try:
            frame._scrollbar.configure(width=8)
        except Exception:  # noqa: BLE001 - CTk internals changed; keep the default
            pass
        return frame

    def _build_pin(self):
        # The PIN page only appears on the Volvo UDS platforms (registry CAPS),
        # which are all NEVER TESTED on a car, so it carries the same red caution
        # the other untested features use.
        f = ctk.CTkFrame(self._view, corner_radius=12)
        self.frames["pin"] = f

        ctk.CTkLabel(f, text="PIN / Security", font=ctk.CTkFont(size=19, weight="bold")).pack(anchor="w", padx=18, pady=(14, 2))
        ctk.CTkLabel(f, text="Recover a module's 5-byte security PIN by trying each one against its seed/key login.",
                     text_color=("gray38", "gray60")).pack(anchor="w", padx=18)

        ctk.CTkButton(f, text="\u26a0  Never tested on a car -- only use with a backup ECU or a recovery plan",
                      height=40, corner_radius=8, fg_color="#b3261e", hover_color="#8c1d18",
                      text_color="white", font=ctk.CTkFont(size=14, weight="bold"),
                      command=self._explain_untested).pack(fill="x", padx=18, pady=(12, 0))

        box = ctk.CTkFrame(f, corner_radius=10)
        box.pack(fill="x", padx=18, pady=(14, 0))
        grid = ctk.CTkFrame(box, fg_color="transparent")
        grid.pack(fill="x", padx=14, pady=12)

        ctk.CTkLabel(grid, text="Module address (hex):").grid(row=0, column=0, sticky="w", pady=4)
        self.pin_module = ctk.CTkEntry(grid, width=100, placeholder_text="0x50")
        self.pin_module.grid(row=0, column=1, sticky="w", padx=8)
        ctk.CTkLabel(grid, text="the module you want to unlock (e.g. CEM for car config)",
                     text_color=("gray45", "gray55")).grid(row=0, column=2, sticky="w", padx=8)

        ctk.CTkLabel(grid, text="PIN range:").grid(row=1, column=0, sticky="w", pady=4)
        rr = ctk.CTkFrame(grid, fg_color="transparent")
        rr.grid(row=1, column=1, columnspan=2, sticky="w")
        self.pin_start = ctk.CTkEntry(rr, width=130)
        self.pin_start.insert(0, "0x0000000000")
        self.pin_start.pack(side="left", padx=(8, 4))
        ctk.CTkLabel(rr, text="to").pack(side="left")
        self.pin_end = ctk.CTkEntry(rr, width=130)
        self.pin_end.insert(0, "0x0000FFFFFF")
        self.pin_end.pack(side="left", padx=4)
        ctk.CTkLabel(grid, text="each guess is a full seed/key round-trip, so a wide range can take many hours.",
                     text_color=("gray45", "gray55")).grid(row=2, column=1, columnspan=2, sticky="w", padx=8)

        btns = ctk.CTkFrame(box, fg_color="transparent")
        btns.pack(anchor="w", padx=14, pady=(0, 12))
        self._pin_start_btn = ctk.CTkButton(btns, text="\U0001f513  Find PIN", height=36,
                                            fg_color=theme.GREEN, hover_color=theme.GREEN_HOVER,
                                            command=self._crack_pin)
        self._pin_start_btn.pack(side="left")
        ctk.CTkButton(btns, text="\u25a0  Stop", height=36, fg_color=("gray52", "gray35"),
                      hover_color=("gray45", "gray45"), command=self._on_stop).pack(side="left", padx=8)

        self.pin_result = ctk.CTkLabel(f, text="", font=ctk.CTkFont(size=14, weight="bold"))
        self.pin_result.pack(anchor="w", padx=18, pady=(10, 0))

        self.pin_log = self._log_box(f)

    def _crack_pin(self):
        """Brute-force the selected Volvo UDS module's security PIN."""
        plat = self.selected_platform()
        if not platforms.pin_crackable(plat):
            self._status("The PIN finder is only for Volvo UDS platforms."); return
        d, p = self.selected_device(), self.selected_pins()
        try:
            module = int((self.pin_module.get().strip() or "0x50"), 0)
            start = int(self.pin_start.get().strip(), 0)
            end = int(self.pin_end.get().strip(), 0)
        except ValueError:
            self._status("Module address and PIN range must be numbers (e.g. 0x50, 0x0)."); return
        if end < start:
            self._status("The end of the PIN range is below the start."); return
        self.pin_result.configure(text="")
        total = end - start + 1
        self._post("progress_max", total)

        def work():
            # the driver reports the cumulative count tried, which the progress
            # event takes as an absolute value.
            res = operations.crack_volvo_uds_pin(
                d, plat, module, pins=p, start=start, end=end,
                on_status=lambda m: self._post("log", ("pin", "  " + m)),
                on_progress=lambda n: self._post("progress", n),
                should_stop=self.stop_flag.is_set)
            self._post("pin_result", res)

        self._run(work, log="pin", car=True)

    def _on_pin_result(self, res):
        """Show the outcome of a PIN search on the main thread."""
        if res.get("found") is not None:
            pin = res["found"]
            self.pin_result.configure(text=f"PIN found: 0x{pin:010X}", text_color=theme.GREEN)
            if hasattr(self, "sec_pin"):
                self.sec_pin.delete(0, "end")
                self.sec_pin.insert(0, f"0x{pin:010X}")
            messagebox.showinfo("PIN found", parent=self,
                                message=f"The module's security PIN is 0x{pin:010X}.\n\n"
                                        "It's been filled into the Flasher's Security access box so you can use it.")
        elif res.get("already_open"):
            self.pin_result.configure(text="Module isn't asking for a key (already unlocked).",
                                      text_color=("gray38", "gray60"))
        elif res.get("stopped"):
            self.pin_result.configure(text=f"Stopped after {res.get('tried', 0):,} tries.",
                                      text_color=("gray38", "gray60"))
        elif res.get("locked"):
            self.pin_result.configure(text=f"Module locked out after {res.get('tried', 0):,} tries; "
                                           "it needs a cooldown before trying again.", text_color="#b3261e")
        else:
            self.pin_result.configure(text=f"No PIN found in that range ({res.get('tried', 0):,} tried).",
                                      text_color="#b3261e")

    # ---- Settings page ------------------------------------------------------
    def _build_settings(self):
        f = ctk.CTkScrollableFrame(self._view, corner_radius=12,   # grows as sections are added
                                   scrollbar_button_color=("gray72", "gray45"),
                                   scrollbar_button_hover_color=("gray60", "gray60"))
        self._slim_ctk(f)
        self.frames["settings"] = f
        ctk.CTkLabel(f, text="Settings", font=ctk.CTkFont(size=19, weight="bold")).pack(anchor="w", padx=18, pady=(14, 2))
        ctk.CTkLabel(f, text="Updates, the error log, and where NoDiCE keeps its files.",
                     text_color=("gray38", "gray60")).pack(anchor="w", padx=18)

        def section(title, note):
            box = ctk.CTkFrame(f, corner_radius=10)
            box.pack(fill="x", padx=18, pady=(14, 0))
            ctk.CTkLabel(box, text=title, font=ctk.CTkFont(size=15, weight="bold")).pack(anchor="w", padx=14, pady=(10, 0))
            ctk.CTkLabel(box, text=note, text_color=("gray38", "gray60"), justify="left").pack(anchor="w", padx=14)
            row = ctk.CTkFrame(box, fg_color="transparent")
            row.pack(anchor="w", padx=14, pady=10)
            return row

        row = section("Appearance", "Light, Dark, or System (follows Windows' light / dark setting).")
        self.appearance_var = tk.StringVar(value=self.settings.get("appearance") or theme.APPEARANCE)
        ctk.CTkSegmentedButton(row, values=list(theme.APPEARANCE_CHOICES), variable=self.appearance_var,
                               command=self._on_appearance).pack(side="left")

        row = section("Updates", f"You have NoDiCE v{__version__}.")
        self._update_btn = ctk.CTkButton(
            row, text="⭳  Check for Updates", height=36,
            fg_color=theme.GREEN, hover_color=theme.GREEN_HOVER, command=self._on_check_updates)
        self._update_btn.pack(side="left")

        row = section("Error log", f"Details of anything that went wrong are saved to:\n{error_log_path()}")
        ctk.CTkButton(row, text="\U0001f4c4  View Error Log", command=self._on_error_log).pack(side="left")
        ctk.CTkButton(row, text="\U0001f4c2  Open log folder", fg_color=("gray52", "gray35"), hover_color=("gray45", "gray45"),
                      command=lambda: open_in_explorer(log_dir())).pack(side="left", padx=8)

        row = section("CAN traffic logs (Read and Flash)",
                      "Every CAN frame sent and received during each Read and Flash, with the step it\n"
                      f"belongs to. The newest {traffic.KEEP} are kept (a whole-flash read can be a few hundred MB):\n"
                      + can_log_dir())
        ctk.CTkButton(row, text="\U0001f4c4  View CAN Logs", command=self._on_can_logs).pack(side="left")
        ctk.CTkButton(row, text="\U0001f4c2  Open log folder", fg_color=("gray52", "gray35"), hover_color=("gray45", "gray45"),
                      command=lambda: open_in_explorer(can_log_dir())).pack(side="left", padx=8)
        self.record_traffic_var = tk.BooleanVar(value=bool(self.settings.get("record_traffic")))
        operations.RECORD_TRAFFIC = bool(self.record_traffic_var.get())
        ctk.CTkSwitch(row, text="Record", variable=self.record_traffic_var,
                      command=self._on_record_traffic).pack(side="left", padx=8)

        row = section("Flash warning",
                      "The \"Flashing failures can happen\" reminder shown when you click Flash.")
        self.flash_warning_var = tk.BooleanVar(value=bool(self.settings.get("flash_warning")))
        ctk.CTkSwitch(row, text="Show the warning before every flash", variable=self.flash_warning_var,
                      command=lambda: self._remember("flash_warning", bool(self.flash_warning_var.get()))
                      ).pack(side="left")

        row = section("Remembered settings",
                      "Your adapter, CAN pins, target ECU and list order are remembered here:\n"
                      + self.settings.path)
        ctk.CTkButton(row, text="\U0001f4c2  Open folder", fg_color=("gray52", "gray35"), hover_color=("gray45", "gray45"),
                      command=lambda: open_in_explorer(self.settings.path)).pack(side="left")

    def _on_appearance(self, choice):
        ctk.set_appearance_mode(choice)
        self._remember("appearance", choice)
        theme.changed()

    # ---- Flasher ------------------------------------------------------------
    LOADERS = ("Volvo (stock)", "NoDiCE fast (experimental)")

    READ_AREAS = (
        ("Whole flash, both areas (2 MB file)", "whole"),
        ("Maps only 0x1C2000-0x1DFFFF", (0x1C2000, 0x1E0000)),
        ("Custom address and size...", "custom"),
    )

    def _build_flasher(self):
        f = ctk.CTkFrame(self._view, corner_radius=12)
        self.frames["flasher"] = f
        # Big, hard-to-miss banner for platforms never tested on a car (click for why).
        self._untested_banner = ctk.CTkButton(
            f, text="", height=46, corner_radius=8, fg_color="#b3261e", hover_color="#8c1d18",
            text_color="white", font=ctk.CTkFont(size=18, weight="bold"),
            command=self._explain_untested)
        self._flasher_title = ctk.CTkLabel(f, text="ECU Flasher", font=ctk.CTkFont(size=19, weight="bold"))
        self._flasher_title.pack(anchor="w", padx=18, pady=(14, 2))
        self._flasher_sub = ctk.CTkLabel(f, text="", text_color=("gray38", "gray60"))
        self._flasher_sub.pack(anchor="w", padx=18)

        cols = ctk.CTkFrame(f, fg_color="transparent")
        cols.pack(fill="x", padx=14, pady=8)
        cols.grid_columnconfigure((0, 1), weight=1, uniform="c")

        def card(col, title, sub):
            c = ctk.CTkFrame(cols, corner_radius=10)
            c.grid(row=0, column=col, sticky="nsew", padx=4)
            ctk.CTkLabel(c, text=title, font=ctk.CTkFont(size=16, weight="bold")).pack(anchor="w", padx=14, pady=(10, 0))
            sl = ctk.CTkLabel(c, text=sub, text_color=("gray38", "gray60"))
            sl.pack(anchor="w", padx=14)
            return c, sl

        def row(c, label):
            r = ctk.CTkFrame(c, fg_color="transparent")
            r.pack(fill="x", padx=14, pady=3)
            ctk.CTkLabel(r, text=label, width=70, anchor="w").pack(side="left")
            return r

        def file_entry(r, save, types, on_pick=None):
            e = ctk.CTkEntry(r)
            e.pack(side="left", fill="x", expand=True, padx=(0, 4))
            key = f"flasher:{'save' if save else 'open'}:{types[0][0]}"
            def browse():
                path = (self._ask_save(key, filetypes=types, defaultextension=".bin") if save
                        else self._ask_open(key, filetypes=types))
                if path:
                    e.delete(0, "end"); e.insert(0, path)
                    if on_pick:
                        on_pick()
            ctk.CTkButton(r, text="Browse…", width=80, command=browse).pack(side="left")
            return e

        # Read card
        rd, _sub = card(0, "\U0001f4d6  Read (backup)", "Safe: nothing is written to the car.")
        r = row(rd, "Area:")
        self.read_area_var = tk.StringVar(value=self.READ_AREAS[0][0])
        self.read_area_om = ctk.CTkOptionMenu(r, variable=self.read_area_var, values=[t for t, _ in self.READ_AREAS],
                                              command=lambda _v: self._on_read_area())
        self.read_area_om.pack(side="left", fill="x", expand=True)
        self._read_custom = ctk.CTkFrame(rd, fg_color="transparent")
        cr = ctk.CTkFrame(self._read_custom, fg_color="transparent"); cr.pack(fill="x", padx=14, pady=3)
        ctk.CTkLabel(cr, text="Start:", width=70, anchor="w").pack(side="left")
        self.read_addr = ctk.CTkEntry(cr, width=110); self.read_addr.insert(0, "0x20000"); self.read_addr.pack(side="left")
        ctk.CTkLabel(cr, text="Size:", width=40, anchor="e").pack(side="left", padx=(8, 4))
        self.read_size = ctk.CTkEntry(cr, width=110); self.read_size.insert(0, "0x1000"); self.read_size.pack(side="left")
        self._read_loader_row = lr = row(rd, "Loader:")
        self.loader_var = tk.StringVar(value=self.LOADERS[0])
        ctk.CTkOptionMenu(lr, variable=self.loader_var, values=list(self.LOADERS),
                          command=lambda _v: self._on_loader()).pack(side="left", fill="x", expand=True)
        self._read_save_row = row(rd, "Save to:")
        self.read_out = file_entry(self._read_save_row, True, [("Binary", "*.bin")])
        self._read_btn = ctk.CTkButton(rd, text="\U0001f4d6  Read ECU", width=160, command=self._on_read)
        self._read_btn.pack(anchor="w", padx=14, pady=(8, 12))

        # Flash card
        fl, _sub = card(1, "⚡  Flash", "Writes to the car. Checks the file first.")
        r = row(fl, "File:")
        self.flash_fw = file_entry(r, False, [("Firmware", "*.bin *.vbf"), ("All files", "*.*")],
                                   on_pick=self._update_flash_file_info)
        self.flash_fw.bind("<FocusOut>", lambda _e: self._update_flash_file_info(), add="+")
        srow = row(fl, "Start:")
        self.flash_start_var = tk.StringVar()
        self._flash_start_om = ctk.CTkOptionMenu(srow, variable=self.flash_start_var, values=[""],
                                                 command=lambda _v: self._on_start_choice())
        self._flash_start_om.pack(side="left", fill="x", expand=True)
        self.flash_custom = ctk.CTkEntry(srow, width=110, placeholder_text="0x1C0000")
        self._flash_start_row = srow
        lr = row(fl, "Loader:")
        self._flash_loader_row = lr
        ctk.CTkOptionMenu(lr, variable=self.loader_var, values=list(self.LOADERS),
                          command=lambda _v: self._on_loader()).pack(side="left", fill="x", expand=True)
        self._fast_opts = ctk.CTkFrame(fl, fg_color="transparent")
        self.allow_boot_var = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(self._fast_opts, text="Allow boot area writes (0x0-0x1FFFF, 0x90000-0x9FFFF)",
                        variable=self.allow_boot_var, text_color=theme.RED,
                        command=self._on_allow_boot).pack(anchor="w", padx=14, pady=(2, 0))
        ctk.CTkLabel(self._fast_opts, text="NoDiCE fast: reads all 2 MB; flashing only rewrites the blocks "
                     "that differ from the file. Experimental -- try it on a spare ECU first.",
                     text_color=("#9a6700", "#e5a50a"), wraplength=420, justify="left").pack(anchor="w", padx=14)
        self._wl_note = ctk.CTkLabel(fl, text="Wireless: the WiCAN keeps the file on its memory card and flashes by "
                                     "itself, so a dropped connection doesn't matter. Never tried on a real ECU "
                                     "yet: read first, then flash a spare one.", text_color=("#9a6700", "#e5a50a"), wraplength=420, justify="left")
        self._flash_info = ctk.CTkLabel(fl, text="", anchor="w", justify="left", wraplength=420)
        self._flash_info.pack(anchor="w", padx=14, pady=(2, 0))
        brow = ctk.CTkFrame(fl, fg_color="transparent")
        brow.pack(anchor="w", padx=14, pady=(8, 12))
        self._flash_btns = brow
        ctk.CTkButton(brow, text="⚡  Flash ECU (writes)", width=160,
                      fg_color=theme.RED, hover_color=theme.RED_HOVER,
                      command=self._on_flash).pack(side="left")
        self._compare_btn = ctk.CTkButton(brow, text="⇄  Compare ECU to file", width=170,
                                          fg_color=("gray52", "gray35"), hover_color=("gray45", "gray45"),
                                          command=self._on_compare)

        # Tools row + Advanced
        tools = ctk.CTkFrame(f, fg_color="transparent")
        tools.pack(fill="x", padx=18, pady=(2, 0))
        ctk.CTkButton(tools, text="⏹  Stop", width=90, fg_color=theme.GREY, command=self._on_stop).pack(side="left")
        ctk.CTkButton(tools, text="▶  Wake buses", width=120, fg_color=("gray52", "gray35"), hover_color=("gray45", "gray45"),
                      command=self._on_wakeup).pack(side="left", padx=(14, 6))
        ctk.CTkButton(tools, text="\U0001f552  Set clock", width=110, fg_color=("gray52", "gray35"),
                      hover_color=("gray45", "gray45"), command=self._on_set_clock).pack(side="left", padx=(0, 6))
        ctk.CTkButton(tools, text="\U0001f50e  Find body bus", width=130, fg_color=("gray52", "gray35"),
                      hover_color=("gray45", "gray45"), command=self._on_find_body_bus).pack(side="left", padx=(0, 6))
        ctk.CTkButton(tools, text="\U0001f442  Listen to body bus", width=150, fg_color=("gray52", "gray35"),
                      hover_color=("gray45", "gray45"), command=self._on_listen_body_bus).pack(side="left", padx=(0, 6))
        # Sleep test button REMOVED (v0.5.11): it proved the body bus transmit
        # works, but sleeping only one bus left the airbag (SRS) light on.
        ctk.CTkButton(tools, text="✓  Test connection", width=140, fg_color=("gray52", "gray35"), hover_color=("gray45", "gray45"),
                      command=self._on_test).pack(side="left")
        self._wired_btns += [b for b in tools.winfo_children()
                             if b.cget("command") not in (self._on_stop, self._on_wakeup)]
        self._adv_btn = ctk.CTkButton(tools, text="⚙  Advanced ▸", width=130, fg_color="transparent",
                                      border_width=1, command=self._toggle_advanced)
        self._adv_btn.pack(side="right")

        self._adv = ctk.CTkFrame(f, corner_radius=10)
        a1 = ctk.CTkFrame(self._adv, fg_color="transparent"); a1.pack(fill="x", padx=14, pady=(10, 3))
        ctk.CTkLabel(a1, text="Own bootloader (SBL .vbf):", width=190, anchor="w").pack(side="left")
        self.flash_sbl = file_entry(a1, False, [("VBF", "*.vbf"), ("All files", "*.*")],
                                    on_pick=self._refresh_start_choices)
        self.read_sbl = self.flash_sbl          # one SBL choice for both Read and Flash
        a2 = ctk.CTkFrame(self._adv, fg_color="transparent"); a2.pack(fill="x", padx=14, pady=3)
        ctk.CTkLabel(a2, text="Base address (for .bin):", width=190, anchor="w").pack(side="left")
        self.flash_base = ctk.CTkEntry(a2, width=110); self.flash_base.insert(0, "0x0"); self.flash_base.pack(side="left")
        ctk.CTkLabel(self._adv, text="Leave these empty / 0x0 for the engine ECU: NoDiCE uses its built-in P1 ME9.0 "
                     "bootloader. No PIN is needed to read, log or flash the engine ECU on a P1 -- see the PIN "
                     "page for why, and where a PIN does matter.",
                     text_color=("gray38", "gray60"), wraplength=900, justify="left").pack(anchor="w", padx=14, pady=(4, 10))

        # Experimental dashboard (DIM) controls -- writes to the cluster on the
        # body bus. Command bytes come from a VIDA capture, not yet car-proven.
        self._dim_row = ctk.CTkFrame(self._adv, fg_color="transparent")
        ctk.CTkLabel(self._dim_row, text="Dashboard (experimental, not yet car-proven):",
                     anchor="w").pack(anchor="w", padx=14)
        dbtns = ctk.CTkFrame(self._dim_row, fg_color="transparent")
        dbtns.pack(anchor="w", padx=14, pady=(2, 10))
        for text, action in (("°C", "temp_c"), ("°F", "temp_f"), ("12h", "clock_12"),
                             ("24h", "clock_24"), ("Gauge sweep", "sweep"), ("Lamp test", "lamps")):
            ctk.CTkButton(dbtns, text=text, width=70, fg_color=("gray52", "gray35"),
                          hover_color=("gray45", "gray45"),
                          command=lambda a=action: self._on_dim(a)).pack(side="left", padx=(0, 6))
        self._dim_row.pack(fill="x", pady=(0, 4))

        # Security access for the non-P1 platforms (NEVER TESTED). Volvo UDS
        # needs the car's 5-digit PIN; VAG needs the ECU's SA2 bytecode file.
        self._sec_row = ctk.CTkFrame(self._adv, fg_color="transparent")
        ctk.CTkLabel(self._sec_row, text="Security access (other platforms, never car-proven):",
                     anchor="w").pack(anchor="w", padx=14)
        srow = ctk.CTkFrame(self._sec_row, fg_color="transparent")
        srow.pack(anchor="w", padx=14, pady=(2, 10))
        ctk.CTkLabel(srow, text="Volvo UDS PIN:").pack(side="left")
        self.sec_pin = ctk.CTkEntry(srow, width=140, placeholder_text="e.g. 0x1234567890")
        self.sec_pin.pack(side="left", padx=(4, 12))
        ctk.CTkLabel(srow, text="VAG SA2 file:").pack(side="left")
        self.sec_sa2 = ctk.CTkEntry(srow, width=220, placeholder_text="ECU SA2 bytecode (.bin)")
        self.sec_sa2.pack(side="left", padx=4)
        ctk.CTkButton(srow, text="…", width=32,
                      command=lambda: self._browse_into(self.sec_sa2, "sa2",
                                                        [("SA2 bytecode", "*.bin *.sa2 *.txt"), ("All files", "*.*")])
                      ).pack(side="left")
        self._sec_row.pack(fill="x", pady=(0, 4))
        self._adv_open = False

        self.flasher_log = self._log_box(f)
        self._flash_start_choices = []
        self.flash_sbl.bind("<FocusOut>", lambda _e: self._refresh_start_choices(), add="+")
        self.ecu_var.trace_add("write", lambda *_a: self._refresh_start_choices())
        self._refresh_start_choices()
        self._on_read_area()
        self._on_loader()

    def _toggle_advanced(self):
        self._adv_open = not self._adv_open
        if self._adv_open:
            self._adv.pack(fill="x", padx=18, pady=(8, 0), before=self.flasher_log)
            self._adv_btn.configure(text="⚙  Advanced ▾")
        else:
            self._adv.pack_forget()
            self._adv_btn.configure(text="⚙  Advanced ▸")

    def _fast_loader(self):
        """True when the Flasher page's Loader is NoDiCE's own fast loader."""
        return self.loader_var.get() == self.LOADERS[1]

    def _on_loader(self):
        """Show the choices that fit the loader, the same ones Wired and Wireless."""
        for w in (self._read_loader_row, self._flash_start_row, self._flash_loader_row, self._fast_opts,
                  self._wl_note, self._compare_btn):
            w.pack_forget()
        fast = self._fast_loader()
        self._read_loader_row.pack(fill="x", padx=14, pady=3, before=self._read_save_row)
        self._flash_loader_row.pack(fill="x", padx=14, pady=3, before=self._flash_info)
        if fast:
            self._fast_opts.pack(anchor="w", fill="x", before=self._flash_info)
            self._compare_btn.pack(side="left", padx=(10, 0))
        else:
            self._flash_start_row.pack(fill="x", padx=14, pady=3, before=self._flash_loader_row)
            self.allow_boot_var.set(False)
        if self.wireless_on:
            self._wl_note.pack(anchor="w", padx=14, pady=(2, 0), before=self._flash_info)

    def _on_allow_boot(self):
        if not self.allow_boot_var.get():
            return
        ok = messagebox.askyesno("Allow boot area writes?", parent=self, icon="warning", message=(
            "The boot area (0x0-0x1FFFF) holds the ECU's own bootloader, and the 0x90000 block holds "
            "flash code the boot area uses.\n\n"
            "If writing either one goes wrong or is cut short, the ECU can't be reached over OBD "
            "again. It then has to be opened and fixed on the bench.\n\n"
            "Only blocks that differ from your file are written, and only if your file really "
            "contains them (a read made with the Volvo loader doesn't).\n\n"
            "Use this on a spare ECU on the bench first. Allow boot area writes for the next flash?"))
        if not ok:
            self.allow_boot_var.set(False)

    def _on_read_area(self):
        if self._read_area() == "custom":
            self._read_custom.pack(fill="x", before=self._read_save_row)
        else:
            self._read_custom.pack_forget()

    def _read_area(self):
        for text, value in self.READ_AREAS:
            if text == self.read_area_var.get():
                return value
        return "whole"

    def go_to_read(self):
        """Used by the flash warning's "Go to Read"."""
        self._show("flasher")
        self.read_area_var.set(self.READ_AREAS[0][0]); self._on_read_area()
        self.read_out.focus_set()

    def _update_flash_file_info(self):
        path = self.flash_fw.get().strip()
        if not path:
            self._flash_info.configure(text=""); return
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError:
            self._flash_info.configure(text="Can't open that file.", text_color=theme.RED); return
        if not path.lower().endswith(".bin") or len(data) != checksums.IMAGE_SIZE:
            self._flash_info.configure(text=f"{len(data):,} bytes. (Checksums are checked for 2 MB P1 ME9.0 .bin files.)",
                                       text_color=("gray38", "gray60")); return
        res = checksums.check(data)
        if res["problem"]:
            self._flash_info.configure(text="⚠  " + res["problem"], text_color=("#9a6700", "#e5a50a"))
        elif res["ok"]:
            n = len(res["blocks"]) - res["unchecked"]
            self._flash_info.configure(text=f"✔  2 MB P1 ME9.0 file  •  checksums OK ({n} blocks)", text_color=theme.GREEN)
        else:
            bad = sum(1 for b in res["blocks"] if not b.ok and not b.unknown)
            self._flash_info.configure(text=f"✖  {bad} checksum block(s) wrong: fix them on the Checksum page",
                                       text_color=theme.RED)

    # ---- Logger -------------------------------------------------------------
    def _build_logger(self):
        f = ctk.CTkFrame(self._view, corner_radius=12)
        self.frames["logger"] = f

        # No page title: the sidebar already says Logger, and the rows are
        # worth more to the table.

        # One search, shown at the top of both tabs (same text in each).
        self._param_q = tk.StringVar()
        self._search_after = None
        self._param_q.trace_add("write", lambda *_a: self._schedule_param_search())

        tabs = ctk.CTkTabview(f, anchor="nw", command=lambda: self._refresh_live_ui())
        self._logger_tabs = tabs
        tabs.pack(fill="both", expand=True, padx=14, pady=(8, 4))
        tabs.add("Parameters"); tabs.add("Graphs")
        self._build_params_tab(tabs.tab("Parameters"))
        self._build_plot_tab(tabs.tab("Graphs"))

        bottom = ctk.CTkFrame(f, fg_color="transparent")
        bottom.pack(fill="x", padx=18, pady=(0, 10))
        # Messages (was the Live Log tab): closed until you want it, and it
        # opens by itself when something goes wrong.
        self._msg_btn = ctk.CTkButton(bottom, text="▸  Messages", width=120, height=24, anchor="w",
                                      fg_color="transparent", hover_color=("gray80", "gray25"),
                                      text_color=("gray30", "gray70"), command=self._toggle_messages)
        self._msg_btn.pack(anchor="w")
        self._msg_frame = ctk.CTkFrame(bottom, fg_color="transparent")
        self.live_log = ctk.CTkTextbox(self._msg_frame, height=110, font=ctk.CTkFont(family="Consolas", size=12))
        self.live_log.pack(fill="x")
        self._msg_open = False
        ctrl = ctk.CTkFrame(bottom, fg_color="transparent"); ctrl.pack(fill="x", pady=(4, 0))
        self._msg_anchor = ctrl
        # Connect, Start/Stop and Save Log side by side (Space toggles logging,
        # for logging on the road).
        self._connect_btn = ctk.CTkButton(ctrl, text="\U0001f50c  Connect ECU", width=170, height=46,
                                           font=ctk.CTkFont(size=15),
                                           fg_color=theme.BLUE, hover_color=theme.BLUE_HOVER,
                                           command=self._toggle_connection)
        self._connect_btn.pack(side="left", padx=(0, 10))
        # Big label, with a small "Space bar" line under it on the button itself.
        from .twoline import TwoLineButton
        self._log_btn = TwoLineButton(ctrl, text="", subtext="Space bar", width=260, height=46,
                                      font=ctk.CTkFont(size=17, weight="bold"), command=self._toggle_logging)
        self._log_btn.pack(side="left")
        from .tooltip import Tooltip
        Tooltip(self._log_btn, "Space starts / stops logging (when you're not typing in a box)")
        self._save_log_btn = ctk.CTkButton(ctrl, text="\U0001f4be  Save Log…", width=120, height=46,
                                           command=self._save_log)
        self._save_log_btn.pack(side="left", padx=10)
        self._saving_log = False
        info = ctk.CTkFrame(ctrl, fg_color="transparent"); info.pack(side="right", padx=6)
        self._log_status = ctk.CTkLabel(info, text="Disconnected • No log started", text_color=("gray40", "gray55"), anchor="e")
        self._log_status.pack(anchor="e")
        self._poll_info = ctk.CTkLabel(info, text="", text_color=("gray40", "gray55"), anchor="e")
        self._poll_info.pack(anchor="e")
        self._update_log_button()
        self.bind_all("<KeyPress-space>", self._on_space, add="+")

    def _search_box(self, parent):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        ctk.CTkLabel(row, text="\U0001f50e").pack(side="left")
        ctk.CTkEntry(row, textvariable=self._param_q, width=300,
                     placeholder_text="Search parameters (name, description, unit)").pack(side="left", padx=6)
        ctk.CTkButton(row, text="✕", width=28, height=26, fg_color=("gray52", "gray35"), hover_color=("gray45", "gray45"),
                      command=lambda: self._param_q.set("")).pack(side="left")
        return row

    def _build_params_tab(self, tab):
        # One row: search on the left, then the file buttons, then the file name.
        top = self._search_box(tab)
        top.pack(fill="x", pady=(4, 6))
        ctk.CTkButton(top, text="\U0001f4c2  Load .ecu/.csv", width=130, command=self._load_params).pack(side="left", padx=(18, 0))
        ctk.CTkButton(top, text="\U0001f4be  Save", width=80, command=self._save_params).pack(side="left", padx=6)
        ctk.CTkButton(top, text="Save As…", width=90, command=self._save_params_as).pack(side="left")
        ctk.CTkButton(top, text="\U0001f5d1  Clear All", width=100, fg_color=("gray55", "gray40"),
                      command=self._clear_params).pack(side="left", padx=6)
        self._params_status = ctk.CTkLabel(top, text="No file loaded", text_color=("gray40", "gray55"))
        self._params_status.pack(side="left", padx=6)

        # Mustang (Ford_S197) only: built-in OBD-II set + Ford mode 22 scan.
        self._ford_row = ctk.CTkFrame(tab, fg_color="transparent")
        ctk.CTkLabel(self._ford_row, text="Mustang:").pack(side="left")
        ctk.CTkButton(self._ford_row, text="Add standard OBD-II set", width=170,
                      command=self._ford_add_standard).pack(side="left", padx=6)
        ctk.CTkButton(self._ford_row, text="\U0001f50d  Scan Ford PIDs", width=150,
                      command=self._ford_scan).pack(side="left")
        ctk.CTkLabel(self._ford_row, text_color=("gray40", "gray55"),
                     text="Read-only. Found IDs are added switched off: their scaling is unknown."
                     ).pack(side="left", padx=8)
        self._ford_row_anchor = top

        tree_frame = ctk.CTkFrame(tab, corner_radius=8); tree_frame.pack(fill="both", expand=True, pady=(0, 6))
        theme.follow(self._style_tree)
        # The On column is the tree column (#0) so it can show a toggle switch
        # image: a plain ☑/☐ character was tiny and hard to hit.
        self.tree = ttk.Treeview(tree_frame, columns=theme.TREE_COLS, show="tree headings",
                                 displaycolumns=theme.TREE_COLS[1:],
                                 selectmode="browse", style="Volvo.Treeview")
        self.tree.heading("#0", text="On", command=lambda: self._sort_by("enabled"))
        self.tree.column("#0", width=64, minwidth=64, anchor="center", stretch=False)
        for col, hdr, w in zip(theme.TREE_COLS[1:], theme.TREE_HDRS[1:], theme.TREE_WIDTHS[1:]):
            self.tree.heading(col, text=hdr, command=lambda c=col: self._sort_by(c))
            self.tree.column(col, width=w, minwidth=30, anchor="w", stretch=False)
        self._toggle_img = {}
        theme.follow(self._draw_toggles)
        def tree_tags():
            self.tree.tag_configure("disabled", foreground=theme.pal()["disabled"])
            self.tree.tag_configure("match_low", foreground=theme.pal()["warn"])  # low-confidence port: check it
        theme.follow(tree_tags)
        vsb = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview,
                            style="Volvo.Vertical.TScrollbar")
        hsb = ttk.Scrollbar(tree_frame, orient="horizontal", command=self.tree.xview,
                            style="Volvo.Horizontal.TScrollbar")
        self.tree.grid(row=0, column=0, sticky="nsew"); vsb.grid(row=0, column=1, sticky="ns"); hsb.grid(row=1, column=0, sticky="ew")
        self.tree.configure(yscrollcommand=enable_autohide(vsb), xscrollcommand=enable_autohide(hsb))
        tree_frame.grid_rowconfigure(0, weight=1); tree_frame.grid_columnconfigure(0, weight=1)
        self.tree.bind("<Button-1>", self._on_tree_click)
        self.tree.bind("<Double-Button-1>", self._on_tree_double)
        self.tree.bind("<Button-3>", self._on_tree_right_click)
        enable_autosize(self.tree)
        self.tree.bind("<B1-Motion>", self._on_tree_drag, add="+")
        self.tree.bind("<ButtonRelease-1>", self._on_tree_drop, add="+")

        act = ctk.CTkFrame(tab, fg_color="transparent"); act.pack(fill="x", pady=(0, 4))
        ctk.CTkButton(act, text="＋  Add", width=90, command=self._add_param).pack(side="left")
        ctk.CTkButton(act, text="\U0001f50e  Add from A2L…", width=140, command=self._add_from_a2l).pack(side="left", padx=(6, 0))
        ctk.CTkButton(act, text="\U0001f517  Match to A2L…", width=140, command=self._match_to_a2l).pack(side="left", padx=(6, 0))
        ctk.CTkButton(act, text="✏  Edit", width=90, command=self._edit_param).pack(side="left", padx=6)
        self._units_btn = ctk.CTkButton(act, text="\U0001f4d0  Units ▾", width=95, command=self._units_menu_btn)
        self._units_btn.pack(side="left", padx=(0, 6))
        ctk.CTkButton(act, text="✕  Remove", width=100, fg_color="#8b0000", hover_color="#600000", command=self._remove_param).pack(side="left")
        ctk.CTkButton(act, text="Enable All", width=90, fg_color=("gray52", "gray35"), command=lambda: self._set_all(True)).pack(side="left", padx=(14, 4))
        ctk.CTkButton(act, text="Disable All", width=90, fg_color=("gray52", "gray35"), command=lambda: self._set_all(False)).pack(side="left")
        ctk.CTkButton(act, text="↺  Reset Min/Max", width=125, fg_color=("gray52", "gray35"),
                      hover_color=("gray42", "gray25"), command=self._reset_minmax).pack(side="left", padx=(4, 0))
        ctk.CTkLabel(act, text="Double-click to edit  •  right-click for units",
                     text_color=("gray40", "gray55")).pack(side="right", padx=6)

    def _build_plot_tab(self, tab):
        self._search_box(tab).pack(fill="x", pady=(4, 2))
        toolbar = ctk.CTkFrame(tab, fg_color="transparent"); toolbar.pack(fill="x", pady=(4, 6))
        ctk.CTkLabel(toolbar, text="Plots:", text_color=("gray30", "gray70")).pack(side="left", padx=(2, 6))
        ctk.CTkButton(toolbar, text="−", width=28, height=26, fg_color=("gray52", "gray35"),
                      command=lambda: self._set_plot_count(self._plot_count - 1)).pack(side="left")
        self._plot_count_lbl = ctk.CTkLabel(toolbar, text="1", width=24, font=ctk.CTkFont(size=13, weight="bold"))
        self._plot_count_lbl.pack(side="left", padx=2)
        ctk.CTkButton(toolbar, text="+", width=28, height=26, fg_color=("gray52", "gray35"),
                      command=lambda: self._set_plot_count(self._plot_count + 1)).pack(side="left")
        ctk.CTkLabel(toolbar, text="Window:", text_color=("gray30", "gray70")).pack(side="left", padx=(16, 4))
        self._plot_win = ctk.CTkOptionMenu(toolbar, values=theme.WINDOW_CHOICES, width=78, height=26,
                                           command=self._on_window_change)
        self._plot_win.set("30s"); self._plot_win.pack(side="left")
        self._pause_var = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(toolbar, text="Pause", variable=self._pause_var, width=70).pack(side="left", padx=(16, 4))
        ctk.CTkButton(toolbar, text="Clear Traces", width=95, height=26, fg_color=("gray52", "gray35"),
                      command=self._clear_traces).pack(side="left", padx=(8, 0))
        self._only_plotted_var = tk.BooleanVar(value=False)
        self._only_btn = ctk.CTkButton(toolbar, text="Hide unselected", width=130, height=26, fg_color=("gray52", "gray35"),
                                       command=self._toggle_only_plotted)
        self._only_btn.pack(side="left", padx=(8, 0))
        ctk.CTkLabel(toolbar, text="Click a name: off → Y1 → Y2  •  double-click an axis to set its range",
                     text_color=("gray40", "gray55")).pack(side="right", padx=6)

        self._plots_container = ctk.CTkFrame(tab, fg_color="transparent")
        self._plots_container.pack(fill="both", expand=True)
        self._plot_slots = [
            LivePlotSlot(self._plots_container, i, lambda: self._plot_history,
                         on_selection_change=self._on_plot_pick)
            for i in range(theme.MAX_PLOTS)
        ]
        self._apply_plot_layout()

    def _toggle_messages(self, show=None):
        show = (not self._msg_open) if show is None else show
        if show == self._msg_open:
            return
        self._msg_open = show
        if show:
            self._msg_frame.pack(fill="x", before=self._msg_anchor)
            self.live_log.see("end")
        else:
            self._msg_frame.pack_forget()
        self._msg_btn.configure(text=("▾  Messages" if show else "▸  Messages"))

    # -- generic widgets ------------------------------------------------------
    def _file_row(self, parent, label, save=False, types=None):
        types = types or [("All files", "*.*")]
        row = ctk.CTkFrame(parent, fg_color="transparent"); row.pack(fill="x", pady=3)
        ctk.CTkLabel(row, text=label, width=210, anchor="w").pack(side="left")
        entry = ctk.CTkEntry(row, width=360); entry.pack(side="left", padx=4, fill="x", expand=True)
        key = f"row:{label}"
        def browse():
            path = (self._ask_save(key, filetypes=types) if save
                    else self._ask_open(key, filetypes=types))
            if path:
                entry.delete(0, "end"); entry.insert(0, path)
        ctk.CTkButton(row, text="Browse…", width=80, command=browse).pack(side="left")
        return entry

    def _entry_row(self, parent, label, default=""):
        row = ctk.CTkFrame(parent, fg_color="transparent"); row.pack(fill="x", pady=3)
        ctk.CTkLabel(row, text=label, width=210, anchor="w").pack(side="left")
        entry = ctk.CTkEntry(row, width=160); entry.insert(0, default); entry.pack(side="left", padx=4)
        return entry

    def _log_box(self, parent):
        box = ctk.CTkTextbox(parent, font=ctk.CTkFont(family="Consolas", size=12))
        box.pack(fill="both", expand=True, padx=14, pady=8)
        return box

    def _style_tree(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        p = theme.pal()
        import tkinter.font as tkfont
        body = theme.table_font(10)
        # Row height from the font's real height, so rows aren't cramped when
        # Windows display scaling is 125 % / 150 % (a fixed 24 px squashed them).
        row_h = int(tkfont.Font(font=body).metrics("linespace") * 1.55) + 2
        style.configure("Volvo.Treeview", background=p["tree_bg"], foreground=p["tree_fg"],
                        fieldbackground=p["tree_bg"], borderwidth=0, rowheight=row_h, font=body,
                        bordercolor=p["tree_bg"], lightcolor=p["tree_bg"], darkcolor=p["tree_bg"])
        style.configure("Volvo.Treeview.Heading", background=p["head_bg"], foreground=p["tree_fg"],
                        borderwidth=1, relief="flat", font=theme.table_font(10, "bold"), padding=(4, 3))
        style.map("Volvo.Treeview", background=[("selected", p["sel"])], foreground=[("selected", "white")])
        self._style_scrollbars(style, p)

    @staticmethod
    def _style_scrollbars(style, p):
        """Slim, flat, Claude-style scrollbars: no arrow buttons, a thin rounded
        thumb that brightens on hover, trough blended into the background. Re-run
        on every light/dark switch. Used via style="Volvo.Vertical.TScrollbar"."""
        for orient in ("Vertical", "Horizontal"):
            name = f"Volvo.{orient}.TScrollbar"
            # A layout with only the thumb -- drops the up/down (left/right) arrows.
            thumb = f"{orient}.Scrollbar.thumb"
            try:
                style.layout(name, [(thumb, {"expand": "1", "sticky": "nswe"})])
            except Exception:  # noqa: BLE001 - theme without a thumb element; keep default layout
                pass
            style.configure(name, troughcolor=p["sb_trough"], background=p["sb_thumb"],
                            borderwidth=0, relief="flat", arrowsize=0,
                            width=8, gripcount=0, bordercolor=p["sb_trough"],
                            lightcolor=p["sb_thumb"], darkcolor=p["sb_thumb"])
            style.map(name, background=[("active", p["sb_thumb_hover"]),
                                        ("!active", p["sb_thumb"])])

    def _log(self, box, text):
        box.insert("end", text + "\n"); box.see("end")

    def _status(self, text):
        self.status_var.set(text)

    # -- worker plumbing ------------------------------------------------------
    def _post(self, kind, payload=None):
        self.events.put((kind, payload))

    def _run(self, fn, log="flasher", car=True, kind=None, wireless=False):
        """Run `fn` on a worker thread. Errors go to the Output box of the tab
        that started it (`log` = "conn" | "flasher" | "live"). Returns False if
        it couldn't start. `wireless` jobs leave the wired adapter alone."""
        if self.busy:
            self._status("Busy -- wait for the current action to finish."); return False
        if not wireless:
            if self.needs_wire():
                return False
            if self.selected_device() is None:
                self._status("No adapter selected (Connection tab → Refresh)."); return False
            if self._can_tab_connected():
                return False
            if car and not self._platform_ok():
                return False
        if self._connected and not self.release_logger(self):
            # The Logger holds the adapter open; a second open fails instantly.
            return False
        self._count_use()
        self.busy = True
        self._update_awake()             # PC sleep would cut the adapter mid-job
        self.stop_flag.clear()
        self.pause_flag.clear()
        self._job_kind = kind
        self._vbatt_ignored = False
        self._job_start = time.time()
        self._job_log = log
        self._job_status = "Working..."
        self._progress_max = 0
        self._job_done_n = 0
        self._job_addr = None
        # Show the bar (hidden while idle) and keep it moving until real
        # progress numbers arrive.
        self.progress.pack(fill="x", pady=4, before=self._status_label)
        self.progress.configure(mode="indeterminate")
        self.progress.set(0)
        self.progress.start()
        self._tick_job()
        threading.Thread(target=self._wrap(fn, log), daemon=True).start()
        return True

    @staticmethod
    def _fmt_elapsed(seconds):
        seconds = int(seconds)
        return f"{seconds // 60}:{seconds % 60:02d}"

    def _job_text(self):
        elapsed = self._fmt_elapsed(time.time() - self._job_start)
        extra = ""
        if self._progress_max and self._job_done_n:
            pct = min(100.0, 100.0 * self._job_done_n / self._progress_max)
            extra = f"  -  {pct:.1f}%"
        addr = getattr(self, "_job_addr", None)
        if addr is not None:
            extra += f"  -  writing 0x{addr:06X}"
        return f"\u23f3 {self._job_status}   (working {elapsed}{extra})"

    # -- keep the PC awake ----------------------------------------------------------
    AWAKE_REFRESH_MS = 30000

    def _needs_awake(self):
        can = getattr(self, "canbus", None)
        return bool(self.busy or self._connected or (can is not None and can.connected))

    def _update_awake(self):
        """Hold the PC (and screen) awake while anything talks to the car."""
        need = self._needs_awake()
        if need or self._awake_held:
            power.keep_awake(need)
        self._awake_held = need

    def _awake_tick(self):
        # Re-asserted every 30 s: some laptops forget a request made long ago.
        self._update_awake()
        self.after(self.AWAKE_REFRESH_MS, self._awake_tick)

    def _tick_job(self):
        """Once a second while a job runs: show what it's doing + elapsed time."""
        if not self.busy:
            return
        self.status_var.set(self._job_text())
        self.after(1000, self._tick_job)

    def _job_finished(self):
        self.busy = False
        self.after(50, self._update_awake)
        self._job_kind = None
        self.pause_flag.clear()
        if self._vbatt_dialog is not None:
            self._vbatt_dialog.set_paused(False)
            self._vbatt_dialog.set_can_pause(False)
            self._vbatt_dialog.set_mode(VB_INFO)
        self.progress.stop()
        self.progress.configure(mode="determinate")
        self.progress.set(0)
        self.progress.pack_forget()      # back to hidden while idle
        took = self._fmt_elapsed(time.time() - self._job_start)
        if self._job_log == "flasher":
            self._log(self.flasher_log, f"  (finished after {took})")
        self.status_var.set(f"{self._job_status}   (took {took})")

    def _wrap(self, fn, log="flasher"):
        def runner():
            try:
                fn()
            except J2534Error as exc:
                self._report_error(log, "Adapter error", exc)
            except Exception as exc:
                self._report_error(log, "Error", exc)
            finally:
                self._post("done", None)
        return runner

    def _report_error(self, log, prefix, exc):
        """Show the full error text where the user is looking, and keep a copy
        (with traceback) in an error log they can send over."""
        self._post("log", (log, f"  {prefix}: {exc}"))
        if log == "live":
            self._post("show_messages")
        path = _write_error_log(exc)
        if path:
            self._post("log", (log, f"  (details saved to {path})"))
        first = (str(exc).strip().splitlines() or [""])[0]
        if len(first) > 160:
            first = first[:157] + "..."
        where = "Messages" if log == "live" else "the Output box"
        self._post("status", f"{prefix}: {first}  (full text in {where})" if first
                   else f"{prefix} -- see {where}.")

    # Flash/read phases where there's no number to show (one long blocking
    # step): the bar runs its moving "busy" animation instead of sitting still.
    _BUSY_STATES = {"fall_asleep", "start_pbl", "load_sbl", "start_sbl",
                    "backup", "erase", "compare"}

    def _cb_status(self):
        return lambda m: self._post("status", m)

    def _cb_state(self):
        return lambda s: self._post("state", s)

    def _cb_progress(self, maximum):
        self._post("progress_max", maximum)
        acc = {"n": 0}
        def inc(n):
            acc["n"] += n
            self._post("progress", acc["n"])
        return inc

    def _cb_address(self):
        """Tell the loading bar which flash address is being written."""
        return lambda addr: self._post("write_addr", addr)

    # -- Connection actions ---------------------------------------------------
    def _refresh_devices(self):
        self.devices = operations.detect_adapters()
        labels = self.settings.sort_labels("device", [d.label for d in self.devices])
        self._dev_om.configure(values=labels or [""])
        if labels:
            saved = self.settings.get("device")
            current = self.device_var.get()
            pick = current if current in labels else (saved if saved in labels else labels[0])
            self.device_var.set(pick); self._status(f"Found {len(self.devices)} adapter(s).")
        else:
            self.device_var.set(""); self._status("No J2534 adapters found. Install the driver, then Refresh.")

    def _on_detect(self):
        if self.wireless_on:
            self._wireless_detect(); return
        device = self.selected_device()
        if device is None:
            self._status("No adapter selected."); return
        def work():
            info = operations.identify_adapter(device)
            self._post("log", ("conn", "  Opened OK."))
            if info.get("firmware"):
                self._post("log", ("conn", f"    firmware:  {info['firmware']}"))
                self._post("log", ("conn", f"    driver:    {info['driver']}"))
                self._post("log", ("conn", f"    J2534 API: {info['api']}"))
            self._post("status", "Adapter opened.")
        if not self._run(work, log="conn", car=False):
            return
        drv_bits = f"{device.bits}-bit" if device.bits else "unknown bitness"
        self._log(self.conn_log, f"Opening {device.name} ...")
        self._log(self.conn_log, f"  driver: {device.function_library}  ({drv_bits})")
        self._log(self.conn_log, f"  NoDiCE: v{__version__}, {process_bits()}-bit")

    def _on_identify(self):
        """Identify (read-only): VIN, car, engine ECU part numbers, platform."""
        device = self.selected_device(); pins = self.selected_pins()
        if device is None:
            self._status("No adapter selected."); return
        hexs = lambda b: " ".join(f"{x:02X}" for x in b)
        def work():
            res = operations.read_identity(device, pins, self._cb_status(),
                                           platform=self.selected_platform())
            out = lambda t: self._post("log", ("conn", t))
            if res.get("lines"):          # platforms that format their own report (Ford S197)
                for line in res["lines"]:
                    out(line)
                self._post("identified", res)
                return
            car = res.get("car") or {}
            out("  ---------------- Identify ----------------")
            if res.get("vin"):
                out(f"  VIN:        {res['vin']}")
                out(f"  Make:       {car.get('make') or 'unknown'}")
                year = f"{car['year']} " if car.get("year") else ""
                body = f"  ({car['body']})" if car.get("body") else ""
                out(f"  Model:      {year}{car.get('model') or 'unknown'}{body}")
                eng = car.get("engine") or f"unknown (code {car.get('engine_code')})"
                out(f"  Engine:     {eng}")
            elif "vin_raw" in res:
                out("  VIN:        the CEM answered, but no VIN was in it: " + hexs(res["vin_raw"]))
            else:
                out(f"  VIN:        no answer -- {res.get('vin_error')}")
            if "ecu_raw" in res:
                ecu = ("engine ECU at 0x7A answered (Bosch ME9.0 is what this engine uses)" if car.get("me9")
                       else "engine ECU at 0x7A answered")
                out(f"  ECU:        {ecu}")
                parts = res.get("ecu_parts") or []
                out("  ECU part / software numbers: " + (", ".join(parts) if parts else "none found in the reply"))
                if res.get("ecu_text"):
                    out(f"  ECU text:   {res['ecu_text']}")
                out("  ECU reply (raw): " + hexs(res["ecu_raw"]))
            else:
                out(f"  ECU:        no answer at 0x7A -- {res.get('ecu_error')}")
            plat = res.get("platform")
            out(f"  Platform:   {plat or 'not sure'}" + ("  (D2, not UDS: the CEM answered in D2)" if plat == "P1" else ""))
            cfg = res.get("config")
            if cfg:
                tyre = cfg.get("tyre") or {}
                if tyre.get("mm"):
                    out(f"  Tyre circumference: ~{tyre['mm']} mm (option {tyre['index']}; "
                        "best-effort, not yet confirmed on a car)")
                elif tyre.get("index") is not None:
                    out(f"  Tyre circumference: option byte {tyre['index']} "
                        "(not a known factory step; check the raw bytes)")
                out("  Vehicle configuration (raw, from the CEM): " + cfg["hex"])
                out("  (Volvo's full option list is private; NoDiCE reads the raw config and the one "
                    "mapping that's public, tyre size. VIDA/VDASH decode the rest against their own tables.)")
            elif "config_raw" in res:
                out("  Vehicle configuration (raw, from the CEM): " + hexs(res["config_raw"]))
            elif "config_error" in res:
                out(f"  Vehicle configuration: no answer -- {res.get('config_error')}")
            if "vin_error" in res and "ecu_error" in res:
                out("  (Nothing answered. Check the ignition is ON; if it is, try other CAN pins.)")
            self._post("identified", res)
        # car=False: works whatever platform is selected (that's what it's for).
        if self._run(work, log="conn", car=False):
            self._log(self.conn_log, f"Identify via {device.name} (read-only: asks the central module and engine ECU) ...")

    def _on_identified(self, res):
        plat = res.get("platform")
        car = res.get("car") or {}
        what = " ".join(x for x in (str(car.get("year") or ""), car.get("model") or "") if x).strip()
        if plat and self.auto_platform_var.get() and plat in platforms.PLATFORMS:
            if self.platform_var.get() != plat:
                self.platform_var.set(plat)
                self._status(f"Identified {what or 'the car'}: platform set to {plat}.")
            else:
                self._status(f"Identified {what or 'the car'}: platform {plat} (already selected).")
        elif plat:
            self._status(f"Identified {what or 'the car'}: suggested platform {plat}.")
        elif res.get("vin"):
            self._status("Identified the VIN, but couldn't tell the platform from it.")

    # -- Flasher actions ------------------------------------------------------
    def _on_wakeup(self):
        if self.wireless_on:
            self._wireless_wake(); return
        d, p = self.selected_device(), self.selected_pins()
        self._run(lambda: operations.wakeup(d, p, self._cb_status()))

    def _on_set_clock(self):
        d, p = self.selected_device(), self.selected_pins()
        def work():
            operations.last_traffic_log = None
            try:
                operations.set_clock(d, p, self._cb_status())
            finally:
                self._note_traffic_log()
        self._run(work)

    def _on_find_body_bus(self):
        d, p = self.selected_device(), self.selected_pins()
        def work():
            operations.last_traffic_log = None
            try:
                operations.find_body_bus(d, p, self._cb_status())
            finally:
                self._note_traffic_log()
        self._run(work)

    def _on_listen_body_bus(self):
        if not messagebox.askokcancel(
                "Listen to body bus", parent=self,
                message="Key in position II, engine off.\n\nNoDiCE listens to the body bus for 60 seconds "
                        "and sends nothing. While it listens: turn the clock knob, open and close a door, "
                        "lock and unlock, switch the lights on and off.\n\nThen send me the lines it shows."):
            return
        d = self.selected_device()
        def work():
            operations.last_traffic_log = None
            try:
                operations.listen_body_bus(d, self._cb_status())
            finally:
                self._note_traffic_log()
        self._run(work)

    def _on_sleep_test(self):
        which = messagebox.askchoice(
            "Sleep test", parent=self,
            message="Key in position II, engine off, and watch the dashboard.\n\n"
                    "NoDiCE sends 'go to sleep' on ONE bus for 6 seconds, then wakes everything "
                    "again (the same messages every read and flash send).\n\n"
                    "Which bus?",
            choices=[("Engine bus only", "hs"), ("Body bus only", "ms")])
        if not which:
            return
        d, p = self.selected_device(), self.selected_pins()
        def work():
            operations.last_traffic_log = None
            try:
                operations.sleep_test(d, p, which, self._cb_status())
            finally:
                self._note_traffic_log()
        self._run(work)

    def _on_dim(self, action):
        d, p = self.selected_device(), self.selected_pins()
        def work():
            operations.last_traffic_log = None
            try:
                operations.dim_action(d, p, action, self._cb_status())
            finally:
                self._note_traffic_log()
        self._run(work)

    def _on_test(self):
        d, p = self.selected_device(), self.selected_pins()
        def work():
            res = operations.test_connection(d, p, self._cb_status())
            if res.get("ok"):
                self._post("log", ("flasher", "  Test OK. Reply: " + " ".join(f"{b:02X}" for b in res["vin_raw"])))
            else:
                self._post("log", ("flasher", f"  Test failed: {res.get('error')}"))
                self._post("log", ("flasher", "  (If nothing replies, try the other CAN pins on Connection.)"))
        self._run(work)


    def _not_built_here(self):
        """Platforms whose Read/Flash aren't built yet (Ford S197 step 1) say so
        plainly instead of trying, before anything is sent to the car."""
        if platforms.protocol(self.selected_platform()) != "ford":
            return False
        from ..platforms import ford_s197
        messagebox.showinfo("Not built yet", parent=self, message=ford_s197.NOT_BUILT_TEXT)
        self._status("Not built yet for this platform -- nothing was sent to the car.")
        return True

    def _on_read(self):
        if self._not_built_here():
            return
        d, p, ecu = self.selected_device(), self.selected_pins(), self.selected_ecu()
        out = self.read_out.get().strip()
        if not out:
            self._status("Choose where to save the read (Save to)."); return
        area = self._read_area()
        image_size = None
        if area == "whole":
            regions, image_size = list(p1.ME9_FLASH_REGIONS), p1.ME9_FULL_IMAGE_SIZE
        elif area == "custom":
            try:
                start = int(self.read_addr.get(), 0); size = int(self.read_size.get(), 0)
            except ValueError:
                self._status("Start address and size must be numbers (e.g. 0x20000, 0x1000)."); return
            regions = [(start, start + size)]
        else:
            regions = [area]
        total = sum(hi - lo for lo, hi in regions)
        sbl = self.read_sbl.get().strip() or None
        fast = self._fast_loader()
        if fast:
            if area == "whole":
                regions = [fast_ops.FULL]          # all 2 MB, boot + 0x90000 included
            elif any(lo % 0x100 or hi % 0x100 or hi > 0x200000 for lo, hi in regions):
                self._status("With NoDiCE fast, read inside the 2 MB flash in 0x100-byte steps "
                             "(e.g. start 0x20000, size 0x1000)."); return
            total = sum(hi - lo for lo, hi in regions)
        if self.wireless_on:
            if not self._wireless_ecu_ok():
                return
            stock = None
            if not fast:
                try:
                    stock = operations.me9_read_loader(ecu, regions, sbl)
                except (ValueError, OSError) as exc:
                    messagebox.showwarning("Can't read this", parent=self, message=str(exc))
                    self._status("Read not started -- see the message."); return
            if not self._read_time_ok(total, fast=fast):
                self._status("Read not started."); return
            self._wireless_read(regions, out, stock, p1.ME9_FULL_IMAGE_SIZE if fast else image_size)
            return
        def work():
            inc = self._cb_progress(total)
            operations.last_traffic_log = None
            try:
                if fast:
                    n = fast_ops.fast_read(d, ecu, out, regions, pins=p, on_status=self._cb_status(),
                                           on_progress=inc, should_stop=self._should_stop_or_pause)
                else:
                    n = operations.dump_regions(d, ecu, regions, out, image_size, pins=p, sbl_path=sbl,
                                                on_status=self._cb_status(), on_progress=inc,
                                                should_stop=self._should_stop_or_pause,
                                                platform=self.selected_platform())
                self._post("log", ("flasher", f"  Read {n} bytes -> {out}"))
            finally:
                self._note_traffic_log()
        if not self._read_time_ok(total, fast=fast):
            self._status("Read not started."); return
        if not self._battery_ok_to_start("read"):
            self._status("Read not started."); return
        self._run(work, kind="read")

    def _on_flash(self):
        if self._not_built_here():
            return
        d, p, ecu = self.selected_device(), self.selected_pins(), self.selected_ecu()
        fw = self.flash_fw.get().strip()
        if not fw:
            self._status("Choose a firmware file (Flash tab)."); return
        sbl = self.flash_sbl.get().strip() or None
        try:
            base = int(self.flash_base.get(), 0)
        except ValueError:
            self._status("Base address must be a number (e.g. 0x0)."); return
        if self.settings.get("flash_warning"):
            choice, dont_show = FlashWarningDialog(self).show()
            if choice is not None and dont_show:
                self.flash_warning_var.set(False)
                self._remember("flash_warning", False)
            if choice == GO_TO_READ:
                self.go_to_read()
                self._status("Flash cancelled -- read a backup first.")
                return
            if choice != PROCEED:
                self._status("Flash cancelled."); return
        if self.wireless_on and not self._wireless_ecu_ok():
            return
        if self._fast_loader():
            if self.wireless_on:
                self._wireless_flash(FLASH)
            else:
                self._fast_flash(d, p, ecu, fw, compare_only=False)
            return
        try:
            start = self._flash_start()
        except ValueError as exc:
            self._status(str(exc)); return
        # Check the file first, so problems show up before anything is erased.
        try:
            plan = operations.flash_plan(ecu, fw, base, sbl, start)
        except (ValueError, OSError) as exc:
            messagebox.showwarning("Can't flash this file", parent=self, message=str(exc))
            self._status("Flash not started -- see the message."); return
        cs = plan.get("checksum")
        if cs is not None and not cs["ok"]:
            if cs["problem"]:
                messagebox.showwarning("Checksums not checked", parent=self, message=(
                    cs["problem"] + "\n\nNoDiCE won't flash a P1 ME9.0 file whose checksums it can't check."))
            else:
                bad = sum(1 for b in cs["blocks"] if not b.ok and not b.unknown)
                messagebox.showwarning("Checksums are wrong", parent=self, message=(
                    f"{bad} checksum block(s) in this file are wrong, so the car would not start.\n\n"
                    "Open the Checksum page, check this file and save a corrected copy, "
                    "then flash the corrected copy."))
            self._status("Flash not started -- checksums."); return
        if self.wireless_on and not plan["me9"]:
            messagebox.showinfo("Not over Wireless", parent=self, message=(
                "Over Wireless, NoDiCE only knows Volvo's own P1 ME9.0 bootloader. Clear the bootloader file "
                "under Advanced, or pick Wired on the Connection page."))
            self._status("Flash not started -- see the message."); return
        backup = None
        regions = ", ".join(f"0x{a:X}-0x{b - 1:X}" for a, b in plan["regions"])
        warn = ("\n\nThe bootloader ERASES these areas first. If the flash stops part-way, "
                "the ECU won't start until a flash finishes (the boot area isn't touched, so you can "
                "simply try again)." if plan["me9"] else "")
        if plan.get("expect_refusal"):
            warn += ("\n\nHeads up: the stock P1 ME9.0 bootloader only erases at 0x020000 or 0x1E0000, "
                     f"so it will most likely refuse 0x{start:X}. If it does, NoDiCE stops and tells you; "
                     "nothing is erased.")
        if not messagebox.askyesno("Confirm flash", parent=self, message=(
                f"This WRITES firmware to ECU 0x{ecu:02X}.\n\n"
                f"File: {os.path.basename(fw)}\n"
                f"Writes: {regions} (0x{plan['bytes']:X} bytes)\n"
                + (f"Checksums: {len(cs['blocks']) - cs['unchecked']} blocks OK"
                   + (f" ({cs['unchecked']} over unread areas not checked; flashing doesn't touch those)"
                      if cs['unchecked'] else "") + "\n" if cs else "")
                + f"{warn}"
                + (self.WIRELESS_FLASH_TEXT if self.wireless_on else "\n\nNot yet tested on your car. Proceed?"))):
            self._status("Flash cancelled."); return
        if self.wireless_on:
            self._wireless_stock_flash(plan); return
        def work():
            inc = self._cb_progress(plan["bytes"])
            operations.last_traffic_log = None
            try:
                res = operations.flash_firmware(d, ecu, fw, backup, base_address=base, pins=p, sbl_path=sbl,
                                                start=start, on_status=self._cb_status(),
                                                on_state=self._cb_state(),
                                                on_progress=inc, should_stop=self._should_stop_or_pause,
                                                pause_point=self._flash_pause_point,
                                                platform=self.selected_platform(),
                                                security=self._security_inputs(),
                                                on_address=self._cb_address())
                self._post("log", ("flasher", f"  Flash finished: wrote 0x{res.get('bytes', 0):X} bytes"
                                              + (f", backup in {res['backup']}" if res.get("backup") else "")))
            finally:
                self._note_traffic_log()
        if not self._battery_ok_to_start("flash"):
            self._status("Flash not started."); return
        self._run(work, kind="flash")

    def _on_compare(self):
        d, p, ecu = self.selected_device(), self.selected_pins(), self.selected_ecu()
        fw = self.flash_fw.get().strip()
        if not fw:
            self._status("Choose a firmware file (Flash tab)."); return
        if self.wireless_on:
            self._wireless_flash(COMPARE); return
        self._fast_flash(d, p, ecu, fw, compare_only=True)

    def _fast_flash(self, d, p, ecu, fw, compare_only):
        """Flash (or just compare) with NoDiCE's fast loader."""
        try:
            image = fast_ops.load_full_image(fw)
        except (ValueError, OSError) as exc:
            messagebox.showwarning("Can't use this file", parent=self, message=str(exc))
            self._status("Not started -- see the message."); return
        allow_boot = bool(self.allow_boot_var.get()) and not compare_only
        if not compare_only:
            cs = checksums.check(image)
            if not cs["ok"]:
                messagebox.showwarning("Checksums", parent=self, message=(
                    (cs["problem"] or "Some checksum blocks in this file are wrong, so the car would not start.")
                    + "\n\nOpen the Checksum page, check this file and save a corrected copy, then flash that."))
                self._status("Flash not started -- checksums."); return
            if not messagebox.askyesno("Confirm fast flash", parent=self, message=(
                    f"This WRITES to ECU 0x{ecu:02X} with NoDiCE's own fast loader.\n\n"
                    f"File: {os.path.basename(fw)}\n\n"
                    "NoDiCE first compares every flash block with the file, then erases and rewrites "
                    "only the blocks that differ (and the block holding the 'software valid' marker, last). "
                    + ("Boot area writes are ALLOWED for this flash.\n\n" if allow_boot else
                       "The boot area and the 0x90000 block are never touched.\n\n")
                    + "If the flash stops part-way, the ECU waits in its bootloader: just flash again.\n\n"
                    "The fast loader is experimental and hasn't run on a car yet. Proceed?")):
                self._status("Flash cancelled."); return
        def work():
            bar = {"inc": lambda n: None}
            def planned(total):
                bar["inc"] = self._cb_progress(total)
            operations.last_traffic_log = None
            try:
                res = fast_ops.fast_flash(d, ecu, fw, pins=p, allow_boot=allow_boot,
                                          compare_only=compare_only, on_status=self._cb_status(),
                                          on_state=self._cb_state(),
                                          on_progress=lambda n: bar["inc"](n), on_plan=planned,
                                          should_stop=self._should_stop_or_pause,
                                          pause_point=self._flash_pause_point,
                                          on_address=self._cb_address())
                if compare_only:
                    self._post("log", ("flasher", f"  Compare finished: {len(res['steps'])} block(s) differ."))
                else:
                    self._post("log", ("flasher", f"  Fast flash finished: wrote 0x{res['bytes']:X} bytes "
                                                  f"in {len(res['steps'])} block(s)."))
            finally:
                self._note_traffic_log()
        kind = "read" if compare_only else "flash"
        if not self._battery_ok_to_start(kind):
            self._status("Not started."); return
        if self._run(work, kind=kind) and allow_boot:
            self.allow_boot_var.set(False)      # boot writes are allowed for one flash only

    # -- battery voltage -----------------------------------------------------------
    def _on_device_for_vbatt(self):
        d = self.selected_device()
        self._vbatt_dll = d.function_library if d is not None else None
        if hasattr(self, "vbatt"):
            self.vbatt.poke()

    def _on_vbatt(self, volts):
        z = vbatt.zone(volts)
        from .vbatt_dialog import ZONE_COLORS, fmt
        self._vbatt_btn.configure(text=f"\U0001f50b  {fmt(volts) if volts is not None else '-- V'}",
                                  text_color=ZONE_COLORS[z])
        # Over Wireless the popup shows the WiCAN's reading; there's no other then.
        if self._vbatt_dialog is not None and (volts is not None or not self.wireless_on):
            self._vbatt_dialog.update_voltage(volts)
        low = volts is not None and volts < vbatt.LOW
        if (low and self.busy and self._job_kind in ("read", "flash") and not self._vbatt_ignored
                and self._vbatt_dialog is None):
            self._open_vbatt_dialog(VB_DURING, volts)

    def _open_vbatt_dialog(self, mode, volts=None):
        dlg = VoltageDialog(self, mode=mode, job=self._job_kind or "flash",
                            volts=volts if volts is not None else self.vbatt.last,
                            can_pause=self.busy and self._job_kind in ("read", "flash"),
                            on_ignore=self._vbatt_ignore, on_pause=self._set_paused,
                            on_close=self._vbatt_dialog_closed)
        dlg.set_paused(self.pause_flag.is_set())
        self._vbatt_dialog = dlg
        return dlg

    def _show_vbatt(self):
        if self._vbatt_dialog is not None:
            self._vbatt_dialog.lift(); self._vbatt_dialog.focus_force(); return
        self._open_vbatt_dialog(VB_INFO)
        self.vbatt.poke()

    def _vbatt_ignore(self):
        self._vbatt_ignored = True       # don't pop up again during this job

    def _vbatt_dialog_closed(self):
        self._vbatt_dialog = None

    def _read_time_ok(self, nbytes, fast=False):
        """Before every read: say it's long (with a measured time where we have one)
        and strongly recommend a battery charger."""
        plat = self.selected_platform()
        mins = None if fast else platforms.estimate_read_minutes(plat, nbytes)
        if fast:
            took = ("NoDiCE's fast loader should read the whole ECU in a few minutes, but it hasn't "
                    "been timed on a real car yet, so it may take longer.")
        elif mins is not None:
            took = (f"On {plat} this read takes about {mins} minutes"
                    + (f" (a whole read took {platforms.READ_MINUTES[plat]} minutes on a real car)."
                       if nbytes < platforms.READ_BYTES.get(plat, 0) else ".")
                    + (" That's with a wired adapter: it hasn't been timed through a WiCAN yet and may well "
                       "take longer." if self.wireless_on else ""))
        else:
            took = "Reading an ECU is a long process: expect it to take a long time."
        return messagebox.askokcancel(
            "Reading takes a long time", parent=self, icon="info",
            message=(f"{took}\n\n"
                     "CONNECT A BATTERY CHARGER before you start. The ignition stays on the whole time "
                     "and the battery drains; if the voltage drops too far the read fails and must be "
                     "started again.\n\n"
                     "Keep the laptop plugged in. NoDiCE keeps it awake while it reads.\n\n"
                     "Start the read?"))

    def _battery_ok_to_start(self, job):
        """Before a Read/Flash: suggest a charger if the battery is below the threshold."""
        volts = self.vbatt.fresh()
        if volts is None and self._vbatt_dll:
            volts = self.vbatt.poll()        # a quick reading right now
        return volts is None or volts >= vbatt.LOW or self._ask_low_battery(job, volts)

    def _ask_low_battery(self, job, volts):
        """The voltage popup before a job. True = go on (also with "Ignore")."""
        if self._vbatt_dialog is not None:
            self._vbatt_dialog.destroy(); self._vbatt_dialog = None
        dlg = VoltageDialog(self, mode=VB_PRESTART, job=job, volts=volts)
        self._vbatt_dialog = dlg
        try:
            return dlg.show_modal()
        finally:
            self._vbatt_dialog = None

    def _set_paused(self, paused):
        if paused:
            self.pause_flag.set()
            self._post("status", "Pausing after the current block…")
        else:
            self.pause_flag.clear()
            self._post("status", "Resumed.")
        if self._vbatt_dialog is not None:
            self._vbatt_dialog.set_paused(paused)

    def _wait_while_paused(self):
        """Worker thread: block while Pause is on. Returns True if Stop was pressed."""
        if not self.pause_flag.is_set():
            return self.stop_flag.is_set()
        self._post("status", "Paused. The ECU is waiting. Click the battery voltage to Resume.")
        while self.pause_flag.is_set() and not self.stop_flag.is_set():
            time.sleep(0.2)
        if not self.stop_flag.is_set():
            self._post("status", "Resumed.")
        return self.stop_flag.is_set()

    def _should_stop_or_pause(self):
        return self._wait_while_paused()

    def _flash_pause_point(self):
        if self._wait_while_paused():
            raise RuntimeError("Flash stopped while paused, part-way through writing. The ECU won't start "
                               "until a flash finishes: connect power and flash again.")

    def _note_traffic_log(self):
        if operations.last_traffic_log:
            self._post("log", ("flasher", f"  CAN traffic saved to {operations.last_traffic_log} "
                                          "(Settings → CAN traffic logs)"))

    # -- Flash start address ----------------------------------------------------
    def _refresh_start_choices(self):
        sbl = self.flash_sbl.get().strip() or None
        self._flash_start_choices = operations.start_choices(self.selected_ecu(), sbl) + [(p1.CUSTOM_LABEL, "custom")]
        builtin = self._flash_start_choices[0][1] == 0x020000
        self._flasher_sub.configure(text=f"Read a backup, then flash.  ECU 0x{self.selected_ecu():02X}  •  "
                                         + ("built-in P1 ME9.0 bootloader" if builtin and not sbl else
                                            "bootloader: " + (os.path.basename(sbl) if sbl else "none")))
        labels = [t for t, _ in self._flash_start_choices]
        self._flash_start_om.configure(values=labels)
        if self.flash_start_var.get() not in labels:
            self.flash_start_var.set(labels[0])
        self._on_start_choice()

    def _on_start_choice(self):
        if self.flash_start_var.get() == p1.CUSTOM_LABEL:
            self.flash_custom.pack(side="left", padx=4)
        else:
            self.flash_custom.pack_forget()

    def _flash_start(self):
        """The chosen start address (int), None for "from the file"; raises ValueError."""
        label = self.flash_start_var.get()
        for text, value in self._flash_start_choices:
            if text == label and value != "custom":
                return value
        raw = self.flash_custom.get().strip()
        if not raw:
            raise ValueError("Type a custom start address (for example 0x1C0000).")
        try:
            return int(raw, 0)
        except ValueError:
            raise ValueError(f"\"{raw}\" isn't an address. Use hex like 0x1C0000.") from None

    def _on_stop(self):
        self.stop_flag.set(); self._status("Stopping...")

    # -- Logger: parameters ---------------------------------------------------
    def _ford_add_standard(self):
        """Mustang: add the standard OBD-II PIDs (rpm, load, timing, trims...)."""
        if self._params_locked():
            return
        from ..platforms import ford_s197
        have = {(p.addr, p.size) for p in self.params}
        new = [p for p in ford_s197.standard_parameters() if (p.addr, p.size) not in have]
        self.params.extend(new)
        self._refill_tree()
        self._status(f"Added {len(new)} standard OBD-II parameter(s).")

    def _ford_scan(self):
        """Mustang: ask the PCM which Ford mode 22 identifiers it answers."""
        if self._params_locked():
            return
        from ..platforms import ford_s197
        device, pins = self.selected_device(), self.selected_pins()
        def work():
            found = ford_s197.scan(device, pins, on_status=self._cb_status(),
                                   on_progress=self._cb_progress(ford_s197.scan_total()),
                                   should_stop=self.stop_flag.is_set)
            self._post("ford_scan", found)
        if self._run(work, log="live"):
            self._log(self.live_log, "Scanning Ford mode 22 identifiers (read-only; about a minute)...")

    def _on_ford_scan(self, found):
        from ..platforms import ford_s197
        have = {(p.addr, p.size) for p in self.params}
        new = [p for p in ford_s197.scan_parameters(found) if (p.addr, p.size) not in have]
        self.params.extend(new)
        self._refill_tree()
        for did, data in found:
            self._log(self.live_log, f"  0x{did:04X}: {data.hex(' ').upper()}")
        skipped = len(found) - len(ford_s197.scan_parameters(found))
        msg = f"Scan found {len(found)} identifier(s); added {len(new)} (switched off)."
        if skipped:
            msg += f" {skipped} longer record(s) listed in Messages only."
        self._log(self.live_log, msg)
        self._status(msg)

    def _load_params(self):
        if self._params_locked():
            return
        path = self._ask_open("ecu", filetypes=[("ECU/CSV", "*.ecu *.csv"), ("All files", "*.*")])
        if not path:
            return
        try:
            self.params = operations.load_logger_parameters(path)
        except Exception as exc:
            self._status(f"Could not read parameters: {exc}"); return
        self.ecu_path = path
        # No RAM logged twice (Gordon): drop rows listed twice, flag clashes.
        self.params, dropped, clashes = duplicates(self.params)
        notes = []
        if dropped:
            notes.append(f"Removed {len(dropped)} row(s) listed twice (same label, same RAM): "
                         + ", ".join(p.name for p in dropped) + ".")
        if clashes:
            notes.append("These read the same RAM as another row (kept, please check): "
                         + "; ".join(f"{a.name} / {b.name}" for a, b in clashes) + ".")
        changed = bool(self._check_against_a2l(notes) or notes)
        self._refill_tree()
        self._params_status.configure(text=os.path.basename(path))
        self._status("Parameters loaded." + (" Some rows were fixed or removed: save to keep it." if notes else ""))
        # Every label the A2L knows is looked up there and found in your .bin;
        # labels you typed in yourself ("manual" / "edited") keep their address.
        self._match_to_a2l(auto=True)
        self._load_plot_config()     # restore the saved live-plot layout, if any
        self._mark_logger_saved()
        if changed:
            self._saved_sig = None       # fixed/removed rows: ask to save on close

    A2L_KEEP = ("manual",)    # typed in yourself: no A2L label to follow

    def _check_against_a2l(self, notes=()):
        """Make every label follow the A2L's Size / Signed / Factor / Offset /
        Bitmask / Unit, except properties you changed by hand (Edit). Gordon:
        always use the A2L unless I changed it (an old .ecu had misopl1_w as
        Signed, capping it near 50%). Says what changed, with any `notes`."""
        notes = list(notes)
        diffs = []
        try:
            st = getattr(self, "_a2l_state", None)
            if st is None or st.platform != self.selected_platform():
                st = A2LState(self.selected_platform())
                self._a2l_state = st
            if st.load_saved_a2l(self.settings):
                diffs = a2l_corrections(self.params, st.a2l, keep=self.A2L_KEEP, apply=True)
        except Exception:  # noqa: BLE001 - the check is a helper, never blocks loading
            diffs = []
        if diffs:
            lines = "\n".join(f"  {n}: {f} {o} -> {w}" for n, f, o, w in diffs[:14])
            if len(diffs) > 14:
                lines += f"\n  ... and {len(diffs) - 14} more"
            notes.insert(0, "Updated to match the A2L (anything you changed by hand with Edit is kept):\n"
                         + lines)
        if notes:
            messagebox.showinfo("Parameters checked", parent=self,
                                message="\n\n".join(notes) + "\n\nSave the .ecu to keep these changes.")
        return diffs

    def _save_params(self):
        if not self.ecu_path:
            return self._save_params_as()
        save_parameters(self.ecu_path, self.params, self._plot_layout())
        self._save_plot_config()
        self._mark_logger_saved()
        self._status("Saved.")

    def _save_params_as(self):
        path = self._ask_save("ecu", defaultextension=".ecu", filetypes=[("ECU/CSV", "*.ecu *.csv")])
        if not path:
            return
        self.ecu_path = path; save_parameters(path, self.params, self._plot_layout())
        self._save_plot_config()
        self._mark_logger_saved()
        self._params_status.configure(text=os.path.basename(path)); self._status("Saved.")

    def _clear_params(self):
        if self._params_locked():
            return
        self.params = []; self._refill_tree(); self._mark_logger_saved(); self._status("Cleared.")

    def _schedule_param_search(self):
        if self._search_after is not None:
            self.after_cancel(self._search_after)
        self._search_after = self.after(200, self._apply_param_search)

    def _apply_param_search(self):
        self._search_after = None
        self._refill_tree(push=False)
        self._sync_plots()

    def _matches_search(self, prm):
        q = (self._param_q.get() if hasattr(self, "_param_q") else "").strip().lower()
        if not q:
            return True
        hay = f"{prm.name} {prm.description} {prm.unit} {prm.shown_unit}".lower()
        return all(w in hay for w in q.split())

    def _draw_toggles(self):
        """On/off switch pictures for the On column, drawn for the current
        theme and row height (updated in place, so every row follows)."""
        from PIL import Image, ImageDraw, ImageTk
        import tkinter.font as tkfont
        p = theme.pal()
        h = max(14, int(tkfont.Font(font=theme.table_font(10)).metrics("linespace") * 1.05))
        w = int(h * 1.9)
        k = 4                                   # draw big, shrink: smooth edges
        for on in (True, False):
            img = Image.new("RGBA", (w * k, h * k), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)
            track = "#2ea043" if on else ("#5a5f66" if theme.mode() == "dark" else "#c4c8cc")
            d.rounded_rectangle((0, 0, w * k - 1, h * k - 1), radius=h * k // 2, fill=track)
            pad = 2 * k
            r_ = h * k - 2 * pad
            x0 = w * k - pad - r_ if on else pad
            d.ellipse((x0, pad, x0 + r_, pad + r_), fill="#ffffff" if on else
                      ("#c9ced3" if theme.mode() == "dark" else "#ffffff"))
            img = img.resize((w, h), Image.LANCZOS)
            if on in self._toggle_img:
                self._toggle_img[on].paste(img)
            else:
                self._toggle_img[on] = ImageTk.PhotoImage(img, master=self)

    def _row_tags(self, prm):
        if not prm.enabled:
            return ("disabled",)
        return ("match_low",) if prm.match in ("low", "layout", "edited") else ()

    def _refill_tree(self, push=True):
        self.tree.delete(*self.tree.get_children())
        self._row_by_name = {}
        self._row_cache = {}
        for idx, prm in enumerate(self.params):
            if not self._matches_search(prm):
                continue
            iid = f"row{idx}"
            self._row_by_name[prm.name] = iid
            self.tree.insert("", "end", iid=iid, values=self._row_values(prm), tags=self._row_tags(prm),
                             image=self._toggle_img[bool(prm.enabled)])
        if push:
            self._push_params_live()

    def _push_params_live(self):
        """While connected, hand parameter changes to the running session: it
        re-registers with the ECU between polls, no reconnect needed."""
        session = getattr(self, "_logger_session", None)
        if not self._connected or session is None:
            return
        if self._recording:
            return                      # params are locked while recording anyway
        problem = self._param_problem()
        if problem:
            self._status(problem.replace("Can't connect", "Not sent to the ECU"))
            return
        if not any(p.enabled for p in self.params):
            self._status("No parameters enabled: still polling the old list. Enable one, or Disconnect.")
            return
        if session.set_parameters(self.params):
            self._status("Sending your parameter changes to the ECU (no reconnect needed)...")
        self._sync_plots()
        self._update_poll_info()

    def _row_values(self, prm):
        live = self._live.get(prm.name, "")
        mm = self._minmax.get(prm.name)
        mmtxt = f"{mm[0]:.2f}/{mm[1]:.2f}" if mm else ""
        return (
            "☑" if prm.enabled else "☐", prm.name,
            f"{live:.3f}" if isinstance(live, float) else live, mmtxt, prm.shown_unit,
            f"0x{prm.addr:X}",
            f"0x{prm.source_addr:X}" if prm.source_addr is not None else "",
            prm.match, prm.size, f"0x{prm.bitmask:X}",
            1 if prm.is_signed else 0, 1 if prm.is_inverse else 0,
            prm.factor, prm.offset, prm.description,
        )

    def _param_index_from_iid(self, iid):
        try:
            return int(str(iid)[3:]) if str(iid).startswith("row") else None
        except ValueError:
            return None

    def _set_row_enabled(self, iid, state):
        """Switch one row on/off in place (no rebuild of the list)."""
        idx = self._param_index_from_iid(iid)
        if idx is None or not 0 <= idx < len(self.params):
            return
        prm = self.params[idx]
        if prm.enabled == state:
            return
        prm.enabled = state
        vals = self._row_values(prm)
        self._row_cache[iid] = vals
        self.tree.item(iid, values=vals, tags=self._row_tags(prm), image=self._toggle_img[bool(state)])

    def _on_tree_click(self, event):
        self._drag = None
        self._paint = None
        region, column = self.tree.identify_region(event.x, event.y), self.tree.identify_column(event.x)
        on_col = column == "#0" and region in ("tree", "cell")
        if region == "cell" and not on_col:
            iid = self.tree.identify_row(event.y)
            if iid and not self._param_q.get().strip():
                self._drag = {"iid": iid, "moved": False,
                              "by_iid": {i: self.params[self._param_index_from_iid(i)]
                                         for i in self.tree.get_children()}}
        if on_col:                                # the On switch: anywhere in that cell
            iid = self.tree.identify_row(event.y)
            idx = self._param_index_from_iid(iid) if iid else None
            if idx is not None and 0 <= idx < len(self.params):
                if self._params_locked():
                    return "break"
                state = not self.params[idx].enabled
                self._set_row_enabled(iid, state)
                # Keep the button down and drag up/down: every row passed over
                # gets the same state, like painting.
                self._paint = {"state": state, "last": self.tree.index(iid)}
                self._push_params_live()
                return "break"

    # Drag a row up or down to reorder the list (not while recording).
    def _on_tree_drag(self, event):
        paint = getattr(self, "_paint", None)
        if paint:
            kids = self.tree.get_children()
            if not kids:
                return "break"
            inside = 0 <= event.y < self.tree.winfo_height()
            target = self.tree.identify_row(event.y) if inside else ""
            if target:
                pos = self.tree.index(target)
            else:                                 # dragged past the top / bottom edge
                step = -1 if event.y < self.tree.winfo_height() / 2 else 1
                pos = min(max(paint["last"] + step, 0), len(kids) - 1)
            lo, hi = sorted((paint["last"], pos))
            for iid in kids[lo:hi + 1]:            # fill rows a fast drag skipped
                self._set_row_enabled(iid, paint["state"])
            paint["last"] = pos
            paint["moved"] = True
            self.tree.see(kids[pos])               # scrolls when you drag off the edge
            return "break"
        d = getattr(self, "_drag", None)
        if not d:
            return
        target = self.tree.identify_row(event.y)
        if not target or target == d["iid"]:
            return
        if not d["moved"]:
            if self._recording:
                self._drag = None
                self._params_locked()
                return
            self.tree.configure(cursor="sb_v_double_arrow")
        d["moved"] = True
        self.tree.move(d["iid"], "", self.tree.index(target))
        self.tree.selection_set(d["iid"])

    def _on_tree_drop(self, event):
        paint, self._paint = getattr(self, "_paint", None), None
        if paint:
            if paint.get("moved"):
                self._push_params_live()
            return "break"
        d, self._drag = getattr(self, "_drag", None), None
        self.tree.configure(cursor="")
        if not d or not d["moved"]:
            return
        order = [d["by_iid"][i] for i in self.tree.get_children() if i in d["by_iid"]]
        if len(order) == len(self.params):
            self.params = order
        moved = d["by_iid"].get(d["iid"])
        self._refill_tree()
        if moved is not None:
            self.tree.selection_set(self._row_by_name.get(moved.name, ""))

    def _on_tree_double(self, event):
        if self.tree.identify_column(event.x) == "#0":
            return "break"                       # quick clicks on the switch just toggle it
        if self.tree.identify_region(event.x, event.y) in ("cell", "tree"):
            self._edit_param()

    # -- "Show as" units (Gordon 2026-12-08: tef_w in ms, °C -> °F, lambda -> AFR, Nm -> ft·lb)
    def _units_menu(self, idx, x, y):
        from .. import units
        prm = self.params[idx]
        opts = units.targets(prm.unit, prm.name)
        menu = tk.Menu(self, tearoff=0)
        if not opts:
            menu.add_command(label=f"No other units for {prm.name} ({prm.unit or 'no unit'})", state="disabled")
        else:
            menu.add_command(label=f"Show {prm.name} as:", state="disabled")
            current = prm.shown_unit if prm.display_unit else opts[0]
            for i, u in enumerate(opts):
                label = f"{u}   (A2L unit)" if i == 0 else u
                menu.add_command(label=("●  " if u == current else "     ") + label,
                                 command=lambda u=u, i=i: self._set_display_unit(idx, "" if i == 0 else u))
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _on_tree_right_click(self, event):
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        self.tree.selection_set(iid)
        idx = self._param_index_from_iid(iid)
        if idx is not None:
            self._units_menu(idx, event.x_root, event.y_root)

    def _units_menu_btn(self):
        sel = self.tree.selection()
        if not sel:
            self._status("Select a row, then pick the unit to show it in."); return
        idx = self._param_index_from_iid(sel[0])
        if idx is not None:
            b = self._units_btn
            self._units_menu(idx, b.winfo_rootx(), b.winfo_rooty() + b.winfo_height())

    def _set_display_unit(self, idx, unit):
        """Show (and log) one label in another unit. Live value, min/max,
        plots and the datalog all switch; the old min/max and plot trace are
        cleared because they're in the old unit."""
        if self._params_locked():
            return
        prm = self.params[idx]
        if prm.display_unit == unit:
            return
        prm.display_unit = unit
        self._minmax.pop(prm.name, None)
        self._live.pop(prm.name, None)
        hist = getattr(self, "_plot_history", None)
        if hist is not None:
            hist.pop(prm.name, None)
        self._refill_tree()
        self._status(f"{prm.name} now shown in {prm.shown_unit or 'its own unit'}. Save the .ecu to keep it.")

    def _add_param(self):
        if self._params_locked():
            return
        prm = ParamDialog(self, title="Add Parameter").show()
        if prm:
            old = clash(prm, self.params)
            if old is not None:
                messagebox.showwarning("Already logged", parent=self, message=clash_text(prm, old))
                return
            self.params.append(prm); self._refill_tree()

    def _add_from_a2l(self):
        if self._params_locked():
            return
        plat = self.selected_platform()
        # EDC17 (VAG TP2.0) has no A2L; its RAM channels are bundled, already
        # ported, each with a confidence tier. Use the EDC17 channel picker.
        if platforms.protocol(plat) == "tp20":
            from ..platforms import edc17
            if not edc17.channels_available():
                self._status("No EDC17 channel list is bundled with this build."); return
            from .edc17_dialog import Edc17Picker
            picked = Edc17Picker(self, existing=self.params, platform=plat).show()
            if picked:
                self.params.extend(picked); self._refill_tree()
                self._status(f"Added {len(picked)} EDC17 channel(s).")
            return
        if getattr(self, "_a2l_state", None) is None or self._a2l_state.platform != self.selected_platform():
            self._a2l_state = A2LState(self.selected_platform())
        picked = A2LPicker(self, self._a2l_state, existing=self.params).show()
        if picked:
            self.params.extend(picked); self._refill_tree()
            self._status(f"Added {len(picked)} parameter(s) from the A2L.")

    KEEP_OWN = ("manual", "edited")

    def _match_to_a2l(self, auto=False):
        """Look up every loaded label by name in the A2L and find it in your .bin.

        Labels the A2L doesn't have, and ones you typed yourself ("manual" /
        "edited"), keep their address. With auto=True (after loading a .ecu)
        found addresses are used without asking."""
        if self._params_locked() or self._matching:
            return
        if not self.params:
            self._status("Load or add some parameters first."); return
        from .. import xref as xref_mod
        st = getattr(self, "_a2l_state", None)
        if st is None or st.platform != self.selected_platform():
            st = A2LState(self.selected_platform())
        self._a2l_state = st
        try:
            has_a2l = st.load_saved_a2l(self.settings)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            self._status(f"Couldn't read this platform's A2L: {exc}"); return
        if not has_a2l:
            self._status(f"No A2L for {st.platform} yet: add one with Add from A2L… → Load A2L…, "
                         "then labels can be matched."); return
        if not auto:
            # Also check each label's Signed / Factor / Size against the A2L.
            if self._check_against_a2l():
                self._refill_tree()
        if not st.proven:
            saved = self.settings.get("xref_proven")
            if isinstance(saved, dict):
                st.proven, _bad = xref_mod.parse_proven("\n".join(f"{k} {v}" for k, v in saved.items()))
        if st.target is None:
            path = self.settings.get("xref_target") or ""
            if not os.path.isfile(path):
                messagebox.showinfo("Your .bin", parent=self,
                                    message="Pick a read of YOUR ECU (.bin). NoDiCE looks up each label by name "
                                            "in the A2L and finds where it lives in your software.")
                path = self._ask_open("logger:match_bin", filetypes=[("Binary", "*.bin *.bdc *.m01 *.ori"), ("All files", "*.*")])
                if not path:
                    return
            try:
                with open(path, "rb") as fh:
                    data = fh.read()
            except OSError as exc:
                self._status(f"Couldn't read that binary: {exc}"); return
            st.target, st.target_path, st.target_data = xref_mod.Binary(data[:0x200000]), path, data
            self._remember("xref_target", path)
        if st.engine() is None:
            self._status("This A2L needs its master .bin: set it in Add from A2L… first."); return
        self._matching = True
        box = {"done": False, "error": None, "msg": "Finding labels in your binary…"}

        def work():
            try:
                if not st.engine().prepared:
                    st.prepare(lambda m: box.update(msg=m + " (about 30 s, only the first time)"))
            except Exception as exc:  # noqa: BLE001 - shown to the user
                box["error"] = exc
            finally:
                box["done"] = True

        def poll():
            self._status(box["msg"])
            if not box["done"]:
                self.after(300, poll); return
            self._matching = False
            if box["error"] is not None:
                self._status(f"Finding labels failed: {box['error']}"); return
            self._apply_a2l_matches(st, auto)
        threading.Thread(target=work, daemon=True).start()
        poll()

    def _apply_a2l_matches(self, st, auto=False):
        found, differ, missing, manual = [], [], [], 0
        for prm in self.params:
            if prm.match in self.KEEP_OWN:
                manual += 1
                continue
            m, idx = st.a2l.get(prm.name), None
            if m is None:
                # wkr[2]: one value of an array label, found from its base.
                base, idx = a2l_split_index(prm.name)
                m = st.a2l.get(base) if idx is not None else None
                if m is not None and idx >= m.array_size:
                    m = None
            if m is None:
                prm.match, prm.source_addr = "manual", None
                manual += 1
                continue
            res = st.find(m) if idx is None else st.find_element(m, idx)
            src = None if m.address is None else m.address + (idx or 0) * m.size
            if res["address"] is None:
                missing.append(prm.name)
                prm.source_addr = src
                continue
            found.append((prm, src, res))
            if res["address"] != prm.addr:
                differ.append((prm, res))
        use_found = True
        if differ and not auto:
            sample = "\n".join(f"  {p.name}: yours 0x{p.addr:06X}, found 0x{r['address']:06X} ({r['match']})"
                               for p, r in differ[:8]) + ("\n  …" if len(differ) > 8 else "")
            use_found = messagebox.askyesno(
                "Use the found addresses?", parent=self,
                message=f"{len(differ)} label(s) in your list have a different address than NoDiCE found:\n\n"
                        f"{sample}\n\nYes: use the found addresses.\n"
                        "No: keep your addresses (they're marked \"edited\").")
        changed = 0
        for prm, src, res in found:
            prm.source_addr = src
            if res["address"] == prm.addr:
                prm.match = res["match"]
            elif use_found:
                prm.addr, prm.match = res["address"], res["match"]
                changed += 1
            else:
                prm.match = "edited"
        self._refill_tree()
        text = f"Matched {len(found)} label(s) to the A2L"
        if changed:
            text += f", {changed} address(es) updated"
        if missing:
            text += f"; {len(missing)} not found in your .bin (kept as they were)"
        if manual:
            text += f"; {manual} typed in by you or not in the A2L (kept as they were)"
        self._status(text + ". Save the .ecu to keep it.")

    def _edit_param(self):
        sel = self.tree.selection()
        if not sel:
            self._status("Select a row to edit."); return
        if self._params_locked():
            return
        idx = self._param_index_from_iid(sel[0])
        if idx is None:
            return
        prm = ParamDialog(self, param=self.params[idx], title="Edit Parameter").show()
        if prm:
            old = clash(prm, [p for i, p in enumerate(self.params) if i != idx])
            if old is not None:
                messagebox.showwarning("Already logged", parent=self, message=clash_text(prm, old))
                return
            if prm.display_unit != self.params[idx].display_unit or prm.unit != self.params[idx].unit:
                self._minmax.pop(prm.name, None)     # old min/max/plot are in the old unit
                self._plot_history.pop(prm.name, None)
            self.params[idx] = prm; self._refill_tree()

    def _remove_param(self):
        sel = self.tree.selection()
        if not sel or self._params_locked():
            return
        idx = self._param_index_from_iid(sel[0])
        if idx is not None:
            del self.params[idx]; self._refill_tree()

    def _set_all(self, value):
        if self._params_locked():
            return
        for prm in self.params:
            prm.enabled = value
        self._refill_tree()

    def _sort_by(self, col):
        key_map = {"name": lambda p: p.name.lower(), "address": lambda p: p.addr,
                   "source": lambda p: p.source_addr if p.source_addr is not None else -1,
                   "match": lambda p: ("low", "layout", "medium", "high", "confirmed", "as A2L", "edited", "manual", "").index(p.match) if p.match in ("low", "layout", "medium", "high", "confirmed", "as A2L", "edited", "manual", "") else 9,
                   "unit": lambda p: p.shown_unit, "enabled": lambda p: not p.enabled}
        key = key_map.get(col)
        if key:
            self.params.sort(key=key); self._refill_tree()

    # -- Logger: plot ---------------------------------------------------------
    def _set_plot_count(self, n):
        self._plot_count = max(1, min(theme.MAX_PLOTS, n))
        self._plot_count_lbl.configure(text=str(self._plot_count))
        self._apply_plot_layout()

    def _apply_plot_layout(self):
        for slot in self._plot_slots:
            slot.pack_forget()
        for i in range(self._plot_count):
            self._plot_slots[i].pack(fill="both", expand=True, pady=(0 if i == 0 else 4, 0))
        self._sync_plots()

    def _sync_plots(self):
        names = [p.name for p in self.params if p.enabled]
        q = self._param_q.get() if hasattr(self, "_param_q") else ""
        shown = {p.name for p in self.params if p.enabled and self._matches_search(p)} if q.strip() else None
        only_sel = bool(self._only_plotted_var.get()) if hasattr(self, "_only_plotted_var") else False
        for i in range(self._plot_count):
            self._plot_slots[i].sync_parameters(names, visible=shown, only_plotted=only_sel)
            self._plot_slots[i].update_values(self._live)

    def _on_plot_pick(self):
        if self._only_plotted_var.get():
            self.after(10, self._sync_plots)       # a row switched off disappears

    # -- unsaved-changes tracking (params + live-plot layout) -----------------
    def _logger_signature(self):
        """A stable snapshot of everything a .ecu save would persist: the
        parameter list and the live-plot layout. Compared at close time to
        decide whether to offer to save."""
        params = [
            (p.name, p.addr, p.size, p.data_type, p.bitmask, p.unit,
             p.is_signed, p.is_inverse, p.factor, p.offset, p.description,
             bool(p.enabled), p.source_addr, p.match, p.display_unit)
            for p in self.params
        ]
        try:
            plots = [slot.get_config() for slot in self._plot_slots]
            hide = bool(self._only_plotted_var.get())
            window = self._plot_win.get()
        except Exception:  # noqa: BLE001 — UI not built yet / torn down
            plots, hide, window = [], False, ""
        try:
            return json.dumps({"params": params, "plots": plots,
                               "hide": hide, "window": window},
                              sort_keys=True, default=str)
        except TypeError:
            return repr((params, plots, hide, window))

    def _mark_logger_saved(self):
        """Call after load / save / clear: the current state is now the
        baseline, so closing won't prompt until something changes again."""
        self._saved_sig = self._logger_signature()

    def _logger_dirty(self):
        return getattr(self, "_saved_sig", None) != self._logger_signature()

    # -- live-plot settings, saved inside the .ecu ------------------------------
    @staticmethod
    def _plot_sidecar(ecu_path):
        """Where v0.4.8-v0.5.10 kept the plot layout (a second file next to
        the .ecu). Read once for old files, then removed on the next Save."""
        return (ecu_path + ".plot.json") if ecu_path else None

    def _plot_layout(self):
        """The Graphs tab setup: which parameters are plotted on which axis
        (per plot), the manual axis ranges, the window length, and the
        Hide-unselected state. Saved inside the .ecu (Gordon: one file)."""
        try:
            return {
                "hide_unselected": bool(self._only_plotted_var.get()),
                "window": self._plot_win.get(),
                "plots": [slot.get_config() for slot in self._plot_slots],
            }
        except Exception:  # noqa: BLE001 - never block saving the parameters
            return None

    def _save_plot_config(self):
        """The layout now lives in the .ecu itself: remove the old second file."""
        side = self._plot_sidecar(self.ecu_path)
        if side and os.path.exists(side):
            try:
                os.remove(side)
            except OSError:
                pass

    def _load_plot_config(self):
        """Restore the live-plot layout saved in the .ecu (or its old .plot.json)."""
        if not self.ecu_path:
            return
        cfg = load_plot_layout(self.ecu_path)
        if not isinstance(cfg, dict):
            return
        plots = cfg.get("plots") or []
        for i, slot in enumerate(self._plot_slots):
            slot.apply_config(plots[i] if i < len(plots) else {})
        win = cfg.get("window")
        if win:
            try:
                self._plot_win.set(win)
                self._on_window_change(win)
            except Exception:  # noqa: BLE001
                pass
        hide = bool(cfg.get("hide_unselected"))
        if hide != bool(self._only_plotted_var.get()):
            self._toggle_only_plotted()   # flips the var and re-syncs
        else:
            self._sync_plots()

    def _toggle_only_plotted(self):
        on = not self._only_plotted_var.get()
        self._only_plotted_var.set(on)
        self._only_btn.configure(text="Show all" if on else "Hide unselected",
                                 fg_color=theme.BLUE if on else ("gray52", "gray35"))
        self._sync_plots()

    def _on_window_change(self, val):
        sec = float(val.rstrip("s"))
        for slot in self._plot_slots:
            slot.set_window_sec(sec)

    def _clear_traces(self):
        self._plot_history.clear()
        for slot in self._plot_slots:
            slot.redraw()

    # -- Logger: connection + recording ---------------------------------------
    def _logger_disconnected(self):
        """Reset the Logger UI to 'not connected' (user stop or session ended)."""
        self._logger_stop.set()
        self._connected = False
        self._csv_active = None
        self._recording = False
        self._connect_btn.configure(text="\U0001f50c  Connect ECU", fg_color=theme.BLUE)
        self._logger_session = None
        self._update_log_status()
        self._update_awake()

    # How long to wait for the Logger's worker to let go of the adapter.
    LOGGER_RELEASE_S = 5.0

    def release_logger(self, parent=None):
        """The Logger holds the adapter. Offer to disconnect it right here.
        Returns True once it's disconnected (the caller then carries on with
        what was clicked), False if the user kept it connected."""
        if not self._connected:
            return True
        msg = "The Logger is connected and using the adapter.\n\nWould you like to disconnect the logger?"
        if self._recording:
            msg += ("\n\nRecording stops; what's recorded so far is kept until you press Save Log "
                    "on the Logger page.")
        if not messagebox.askaction("Logger is connected", parent=parent or self, message=msg,
                                    action="Disconnect logger"):
            return False
        self._logger_disconnected()
        thread = self._logger_thread
        if thread is not None and thread.is_alive():
            self._status("Disconnecting the logger…")
            self.update_idletasks()
            thread.join(self.LOGGER_RELEASE_S)
            if thread.is_alive():
                self._status("The logger is still letting go of the adapter. Try again in a moment.")
                return False
        self._log(self.live_log, "Disconnected (to free the adapter).")
        return True

    def _toggle_connection(self):
        self._record_when_connected = False
        if self._connected:
            self._logger_disconnected()
            return
        device = None if self.wireless_on else self.selected_device()
        if device is None and not self.wireless_on:
            self._status("No adapter selected."); return
        if not any(p.enabled for p in self.params):
            self._status("Load/enable some parameters first."); return
        problem = self._param_problem()
        if problem:
            self._status(problem)
            self._log(self.live_log, problem); self._toggle_messages(True)
            messagebox.showwarning("Check your parameters", parent=self, message=problem)
            return
        if self.busy:
            self._status("Busy -- wait for the current action to finish."); return
        if self._can_tab_connected():
            return
        if self.wireless_on:
            if self._wireless_ecu_ok():
                self._wireless_logger_check()        # goes on in _connect_logger()
            return
        if not self._platform_ok():
            return
        self._count_use()
        self._connect_logger(device)

    def _connect_logger(self, device):
        """Start the Logger over this adapter, wired or wireless."""
        wireless = isinstance(device, WirelessAdapter)
        self._logger_stop.clear()
        self._connected = True
        self._plot_start = time.time()
        self._plot_history = {}
        self._sync_plots()
        self._connect_btn.configure(text="\U0001f50c  Disconnect ECU", fg_color="#8b0000")
        if wireless:
            session = self._wireless_logger_session(device)
        else:
            session = operations.logger_session(device, self.params, self.selected_pins(),
                                                platform=self.selected_platform(),
                                                on_status=lambda m: self._post("loggerstatus", m))
        self._logger_session = session
        self._rate = {"t": time.time(), "polls": 0, "hz": None}
        def work():
            try:
                session.run(on_values=lambda vals: self._post("values", vals),
                            on_status=lambda m: self._post("loggerstatus", m),
                            should_stop=self._logger_stop.is_set,
                            csv_control=lambda: self._csv_active)
            except J2534Error as exc:
                self._report_error("live", "Adapter error", exc)
            except Exception as exc:
                self._report_error("live", "Logger error", exc)
            finally:
                self._post("logger_ended", None)
        self._log(self.live_log, f"Connecting via {device.label if wireless else device.name} ...")
        self._logger_thread = threading.Thread(target=work, daemon=True)
        self._logger_thread.start()
        self._update_log_status()
        self._update_awake()
        if self._record_when_connected:
            self._start_logging()

    # Works like the v1.5.0 wrapper: Connect shows live values only (min/max in
    # memory). Start Logging records a session to tempLog_NNN.csv (connecting
    # first if needed), Stop pauses, and Save Log merges every session into one
    # Datalog_NNN.csv and removes the temp files.
    def _current_log_folder(self):
        return self._dir_for("logger:datalog")

    def _next_temp_path(self):
        self._log_session_n += 1
        folder = temp_log_dir()
        os.makedirs(folder, exist_ok=True)
        return os.path.join(folder, f"tempLog_{self._log_session_n:03d}.csv")

    def _next_datalog_name(self):
        folder = self._current_log_folder()
        highest = 0
        try:
            for name in os.listdir(folder):
                if name.startswith("Datalog_") and name.lower().endswith(".csv"):
                    try:
                        highest = max(highest, int(name[len("Datalog_"):-4]))
                    except ValueError:
                        pass
        except OSError:
            pass
        return f"Datalog_{max(highest + 1, self._log_save_counter):03d}"

    def _start_logging(self):
        if getattr(self, "_saving_log", False):
            self._status("Still saving the last log: one moment.")
            return
        if self._recording:
            messagebox.showinfo("Already recording", parent=self, message="Logging is already running.")
            return
        if not self._connected:
            self._toggle_connection()
            if not self._connected:
                self._record_when_connected = self.wireless_on and self.busy    # it's still connecting
                return
        try:
            path = self._next_temp_path()
        except OSError as exc:
            messagebox.showerror("File error", parent=self, message=f"Could not create the temporary log file:\n{exc}")
            return
        self._log_temp_files.append(path)
        self._csv_active = path
        self._recording = True
        self._update_log_status()

    def _stop_logging(self):
        if not self._recording:
            return
        self._csv_active = None
        self._recording = False
        self._update_log_status()

    def _toggle_logging(self):
        if self._recording:
            self._stop_logging()
        else:
            self._start_logging()

    def _on_space(self, event):
        """Space toggles logging on the Logger page, unless you're typing."""
        if getattr(self, "_page", None) != "logger":
            return None
        w = event.widget
        try:
            if w.winfo_toplevel() is not self:
                return None             # a popup has focus
            cls = w.winfo_class()
        except Exception:
            return None
        if cls in ("Entry", "TEntry", "Text", "TCombobox", "Spinbox", "TSpinbox", "Listbox"):
            return None
        now = time.monotonic()
        if now - getattr(self, "_last_space", 0.0) < 0.4:
            return "break"              # held key: ignore the auto-repeat
        self._last_space = now
        self._toggle_logging()
        return "break"

    def _update_log_button(self):
        if self._recording:
            self._log_btn.configure(text="⏹  Stop Logging", fg_color=theme.RED, hover_color=theme.RED_HOVER)
        else:
            self._log_btn.configure(text="▶  Start Logging", fg_color=theme.GREEN, hover_color=theme.GREEN_HOVER)

    def _param_problem(self):
        """A plain message if an enabled parameter can't be logged, else None."""
        bad = []
        for p in self.params:
            if not p.enabled:
                continue
            if p.addr <= 0:
                bad.append(f"{p.name}: address is 0x0")
            elif p.addr > 0xFFFFFF:
                bad.append(f"{p.name}: address 0x{p.addr:X} is too long (max 6 hex digits)")
            elif p.size not in (1, 2, 4):
                bad.append(f"{p.name}: size {p.size} (must be 1, 2 or 4 bytes)")
        if not bad:
            return None
        more = f" (+{len(bad) - 3} more)" if len(bad) > 3 else ""
        return ("Can't connect: fix or disable " + ("this parameter" if len(bad) == 1 else "these parameters")
                + ": " + "; ".join(bad[:3]) + more + ".")

    def _save_log(self):
        if self._recording:
            messagebox.showwarning("Still recording", parent=self, message="Stop logging before saving the log file.")
            return
        sessions = [f for f in self._log_temp_files if os.path.exists(f)]
        if not sessions:
            messagebox.showinfo("No data", parent=self, message="No log data to save yet.")
            return
        path = self._ask_save("logger:datalog", title="Save log as…",
                                            initialfile=self._next_datalog_name(),
                                            defaultextension=".csv",
                                            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")])
        if not path:
            return
        # Joining an hour of logging can be tens of MB: do it on a worker
        # thread so the window keeps responding (it froze for a while before).
        self._saving_log = True
        self._save_log_btn.configure(state="disabled", text="Saving…")
        self._log_status.configure(text=f"Saving {os.path.basename(path)}…")

        def work():
            try:
                merge_csv_files(sessions, path)
                self._post("log_saved", {"path": path, "sessions": sessions})
            except Exception as exc:  # noqa: BLE001 - shown to the user
                self._post("log_saved", {"path": path, "error": str(exc)})
        threading.Thread(target=work, daemon=True).start()

    def _log_saved(self, res):
        self._saving_log = False
        self._save_log_btn.configure(state="normal", text="\U0001f4be  Save Log…")
        path = res["path"]
        if "error" in res:
            self._update_log_status()
            messagebox.showerror("Save error", parent=self, message=f"Could not save log:\n{res['error']}")
            return
        for f in res["sessions"]:
            try:
                os.remove(f)
            except OSError:
                pass
        self._log_temp_files = [f for f in self._log_temp_files if f not in res["sessions"]]
        self._log_session_n = 0
        self._log_save_counter += 1
        self._log_status.configure(text=f"\u2705  Saved → {os.path.basename(path)}", text_color=("#2e7d32", "#4CAF50"))

    def _on_record_traffic(self):
        on = bool(self.record_traffic_var.get())
        operations.RECORD_TRAFFIC = on
        self._remember("record_traffic", on)

    def _on_can_logs(self):
        from .canlog_dialog import CanLogDialog
        CanLogDialog(self)

    def _on_error_log(self):
        from .errorlog_dialog import ErrorLogDialog
        ErrorLogDialog(self, error_log_path(), log_dir())

    def _params_locked(self):
        """Old UI rule: no parameter changes while a log is recording."""
        if self._recording:
            messagebox.showwarning("Recording active", parent=self,
                                   message="Stop logging before modifying or toggling parameters.")
            return True
        return False

    # -- file dialogs that remember the last folder ------------------------------
    def _last_dir(self):
        d = self.settings.get("last_dir")
        return d if d and os.path.isdir(d) else DEFAULT_LOG_FOLDER

    # Every Browse button remembers ITS OWN folder, keyed by "key". Buttons do
    # not share: one that has never been used starts in the default folder, not
    # wherever another button last pointed. (Related buttons share a key on
    # purpose, e.g. Load .ecu and Save As .ecu both use "ecu".)
    def _dir_for(self, key):
        d = (self.settings.get("browse_dirs") or {}).get(key) if key else None
        if d and os.path.isdir(d):
            return d
        return self._last_dir() if not key else DEFAULT_LOG_FOLDER

    @staticmethod
    def _free_name(folder, initialfile):
        """If `initialfile` already exists in `folder`, bump a trailing number
        (foo.csv -> foo_002.csv, bar_001.ecu -> bar_002.ecu) until it's free."""
        if not initialfile or not os.path.isdir(folder):
            return initialfile
        if not os.path.exists(os.path.join(folder, initialfile)):
            return initialfile
        stem, ext = os.path.splitext(initialfile)
        m = re.search(r"^(.*?)(\d+)$", stem)
        if m:
            base, width = m.group(1), len(m.group(2))
            n = int(m.group(2)) + 1
        else:
            base, width, n = stem + "_", 3, 2
        for _ in range(10000):
            cand = f"{base}{n:0{width}d}{ext}"
            if not os.path.exists(os.path.join(folder, cand)):
                return cand
            n += 1
        return initialfile

    def _ask(self, save, key=None, **kw):
        initialdir = kw.setdefault("initialdir", self._dir_for(key))
        if save:
            try:
                os.makedirs(initialdir, exist_ok=True)
            except OSError:
                pass
            # Pre-fill a non-colliding default name to help avoid overwrites.
            if kw.get("initialfile"):
                kw["initialfile"] = self._free_name(initialdir, kw["initialfile"])
            # We run our own themed overwrite prompt below, so suppress the
            # native one (it ignores dark mode).
            kw["confirmoverwrite"] = False
        parent = kw.pop("parent", self)
        chooser = filedialog.asksaveasfilename if save else filedialog.askopenfilename
        while True:
            path = chooser(parent=parent, **kw)
            if not path:
                return ""  # user cancelled the file dialog itself
            if save and os.path.exists(path):
                name = os.path.basename(path)
                ans = messagebox.askyesnocancel(
                    "File exists", parent=parent,
                    message=f"“{name}” already exists.\nDo you want to save over it?")
                if ans is None:      # Cancel -> abort the whole operation
                    return ""
                if ans is False:     # No -> reopen the dialog, same folder
                    kw["initialdir"] = os.path.dirname(path)
                    kw.pop("initialfile", None)
                    continue
                # Yes -> fall through and use this path
            folder = os.path.dirname(path)
            if key:
                dirs = dict(self.settings.get("browse_dirs") or {})
                dirs[key] = folder
                self.settings.set("browse_dirs", dirs)
            self._remember("last_dir", folder)
            return path

    def _security_inputs(self):
        """PIN (Volvo UDS) / SA2 bytecode (VAG) from the Flasher's security row,
        for a non-P1 flash. Returns {} when nothing is entered or not relevant."""
        sec = {}
        pin = (self.sec_pin.get() if hasattr(self, "sec_pin") else "").strip()
        if pin:
            sec["pin"] = pin
        sa2_path = (self.sec_sa2.get() if hasattr(self, "sec_sa2") else "").strip()
        if sa2_path and os.path.exists(sa2_path):
            try:
                with open(sa2_path, "rb") as fh:
                    raw = fh.read()
                # Accept raw bytes, or a hex-text listing like "68 03 81 ...".
                text = raw.decode("ascii", "ignore").strip()
                hex_tokens = text.replace(",", " ").replace("0x", " ").split()
                if hex_tokens and all(len(t) <= 2 and all(c in "0123456789abcdefABCDEF" for c in t)
                                      for t in hex_tokens):
                    sec["sa2"] = bytes(int(t, 16) for t in hex_tokens)
                else:
                    sec["sa2"] = raw
            except OSError:
                pass
        return sec

    def _browse_into(self, entry, key, filetypes):
        """Open a file picker and put the chosen path into a CTkEntry."""
        path = self._ask_open(key, filetypes=filetypes)
        if path:
            entry.delete(0, "end")
            entry.insert(0, path)

    def _ask_open(self, key=None, **kw):
        return self._ask(False, key, **kw)

    def _ask_save(self, key=None, **kw):
        return self._ask(True, key, **kw)

    def _reset_minmax(self):
        self._minmax = {}
        self._refill_tree()

    def _update_log_status(self):
        conn = "Connected" if self._connected else "Disconnected"
        color = ("#2e7d32", "#4CAF50") if self._connected else ("gray40", "gray55")
        sessions = len(self._log_temp_files)
        if self._recording and sessions:
            name = os.path.basename(self._log_temp_files[-1])
            rec = f"● Recording → {name} ({sessions} session{'s' if sessions > 1 else ''})"
            color = ("#2e7d32", "#4CAF50")
        elif sessions:
            last = os.path.basename(self._log_temp_files[-1])
            rec = f"■ Paused — {sessions} session{'s' if sessions > 1 else ''} ({last}) — not saved"
            if not self._connected:
                color = ("#b85c00", "#e67e22")
        else:
            rec = "No log started"
        self._log_status.configure(text=f"{conn} • {rec}", text_color=color)
        self._update_log_button()
        self._update_poll_info()

    def _update_poll_info(self):
        session = getattr(self, "_logger_session", None)
        if not self._connected or session is None:
            self._poll_info.configure(text="")
            return
        params = session.parameters
        nbytes = sum(p.size for p in params)
        hz = (getattr(self, "_rate", None) or {}).get("hz")
        rate = "measuring…" if hz is None else f"{hz:.1f} samples/s ({hz * nbytes:.0f} bytes/s)"
        self._poll_info.configure(
            text=f"Polling {len(params)} parameter{'s' if len(params) != 1 else ''} "
                 f"({nbytes} bytes) • {rate}")

    # -- updater --------------------------------------------------------------
    def _on_check_updates(self):
        if self.busy:
            messagebox.showinfo("Wait for the job to finish", parent=self,
                                message="Installing an update restarts NoDiCE, which would stop the read or "
                                        "flash that's running. Check again when it's done.")
            return
        self._update_btn.configure(state="disabled", text="Checking…")
        self._status("Checking for updates…")
        def work():
            try:
                res = updater.check_for_updates()
            except Exception as exc:
                res = {"status": "error", "message": str(exc)}
            self._post("update_result", res)
        threading.Thread(target=work, daemon=True).start()

    def _handle_update_result(self, res):
        status = res.get("status")
        if status == "available" and self.busy:
            self._update_btn.configure(state="normal", text="⭳  Check for Updates")
            self._status("Update found. It will install when you check again after the current job.")
            return
        if status == "available":
            ver = res.get("version")
            what = f"NoDiCE {ver} is available (you have v{__version__})." if ver else "A new version is available."
            if not messagebox.askyesno("Update found", parent=self,
                                       message=f"Update found, would you like to install now?\n\n{what}\n"
                                               "NoDiCE closes, installs it quietly in the background, and "
                                               "reopens by itself in about half a minute. (Windows may ask "
                                               "you to allow the install first.)"):
                self._update_btn.configure(state="normal", text="⭳  Check for Updates")
                self._status("Update not installed. Check for Updates again whenever you're ready.")
                return
            # Install it, then relaunch.
            self._update_btn.configure(state="disabled", text="Installing…")
            self._status(res.get("message", "Update found, installing…"))
            def work():
                try:
                    ar = updater.apply_update(res)
                except Exception as exc:
                    ar = {"status": "error", "message": str(exc)}
                self._post("update_applied", ar)
            threading.Thread(target=work, daemon=True).start()
            return

        self._update_btn.configure(state="normal", text="⭳  Check for Updates")
        if status == "up_to_date":
            self._status("You're up to date.")
            messagebox.showinfo("NoDiCE", parent=self, message="You're up to date. \U0001f389")
        elif status in ("no_auth", "bad_key"):
            # Private repo: ask for the GitHub key once, save it, check again.
            self._status("Updates need your GitHub key (one-time).")
            key = GitHubKeyDialog(self, reason=res.get("message", "")).show()
            if key:
                updater.save_token(key)
                self._on_check_updates()
            else:
                self._status("Update check cancelled.")
        elif status == "no_git":
            self._status("Auto-update isn't available.")
            messagebox.showwarning("NoDiCE", parent=self, message=res.get("message", ""))
        else:  # error
            self._status("Update check failed.")
            messagebox.showwarning("NoDiCE", parent=self, message="Couldn't check for updates.\n\n"
                                   + res.get("message", ""))

    def _handle_update_applied(self, res):
        if res.get("status") == "installer_started":
            # The installer closes us, installs, and starts the new version.
            self._status("Installing the update…")
            self.after(300, self.destroy)
            return
        if res.get("status") == "ok":
            self._status("Updated, restarting.")
            messagebox.showinfo("NoDiCE", parent=self, message="Update installed. NoDiCE will now restart.")
            updater.relaunch()
            self.destroy()
        else:
            self._update_btn.configure(state="normal", text="⭳  Check for Updates")
            self._status("Update failed.")
            messagebox.showwarning("NoDiCE", parent=self, message="Couldn't install the update automatically.\n\n"
                                   + res.get("message", "")
                                   + ("\n\nYou can download the newest NoDiCE-Setup.exe from the "
                                      "project's Releases page on GitHub instead."
                                      if updater.is_frozen() else
                                      "\n\nYou can still update with GitHub Desktop."))

    # -- event pump -----------------------------------------------------------
    def _drain(self):
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "status":
                    if self.busy:
                        self._job_status = payload
                        if self._job_log == "flasher":
                            t = self._fmt_elapsed(time.time() - self._job_start)
                            self._log(self.flasher_log, f"  [{t}] {payload}")
                        self.status_var.set(self._job_text())
                    else:
                        self._status(payload)
                elif kind == "loggerstatus":
                    self._status(payload); self._log(self.live_log, payload)
                elif kind == "log":
                    which, text = payload
                    if which == "dtc":
                        self.dtc.log(text.strip())
                    else:
                        box = {"conn": self.conn_log, "flasher": self.flasher_log,
                               "live": self.live_log, "pin": getattr(self, "pin_log", None)}.get(
                                   which, self.flasher_log) or self.flasher_log
                        self._log(box, text)
                elif kind == "show_messages":
                    self._toggle_messages(True)
                elif kind == "pin_result":
                    self._on_pin_result(payload)
                elif kind == "state":
                    if payload != "write":
                        self._job_addr = None      # address shows only while writing
                    # Entering a phase we can't measure (e.g. the erase): make
                    # the bar move again even if an earlier phase left it filling.
                    if payload in self._BUSY_STATES and self.busy \
                            and self.progress.cget("mode") != "indeterminate":
                        self.progress.configure(mode="indeterminate")
                        self.progress.set(0)
                        self.progress.start()
                elif kind == "progress_max":
                    self._progress_max = max(1, payload)
                elif kind == "write_addr":
                    self._job_addr = payload
                elif kind == "progress":
                    self._job_done_n = payload
                    if self._progress_max:
                        if self.progress.cget("mode") == "indeterminate":
                            self.progress.stop()
                            self.progress.configure(mode="determinate")
                        self.progress.set(min(1.0, payload / self._progress_max))
                elif kind == "dtc_result":
                    self.dtc.show(payload)
                elif kind == "dtc_cleared":
                    self.dtc.cleared(payload)
                elif kind == "dtc_module_result":
                    self.dtc.show_module(payload)
                elif kind == "dtc_module_cleared":
                    self.dtc.module_cleared(payload)
                elif kind == "identified":
                    self._on_identified(payload)
                elif kind == "wireless_found":
                    self._on_wireless_found(payload)
                elif kind == "wireless_ask":
                    self._on_wireless_ask(payload)
                elif kind == "ford_scan":
                    self._on_ford_scan(payload)
                elif kind == "values":
                    self._apply_values(payload)
                elif kind == "logger_ended":
                    if self._connected:
                        self._logger_disconnected()
                elif kind == "update_result":
                    self._handle_update_result(payload)
                elif kind == "log_saved":
                    self._log_saved(payload)
                elif kind == "update_applied":
                    self._handle_update_applied(payload)
                elif kind == "vbatt":
                    self._on_vbatt(payload)
                elif kind == "done":
                    self._job_finished()
        except queue.Empty:
            pass
        self.after(120, self._drain)

    def _apply_values(self, values):
        r = getattr(self, "_rate", None)
        if r is not None:
            r["polls"] += 1
            dt = time.time() - r["t"]
            if dt >= 1.0:
                r["hz"] = r["polls"] / dt
                r["t"], r["polls"] = time.time(), 0
                self._update_poll_info()
        now = time.time() - (self._plot_start or time.time())
        for name, val in values.items():
            self._live[name] = val
            if isinstance(val, float):
                mn, mx = self._minmax.get(name, (val, val))
                self._minmax[name] = (min(mn, val), max(mx, val))
                self._plot_history.setdefault(name, deque(maxlen=4000)).append((now, val))
        # Values arrive ~20 times a second. Redrawing everything that often
        # made scrolling stutter, so the screen is refreshed on a timer instead,
        # and only the part you're looking at.
        if self._ui_refresh_pending is None:
            self._ui_refresh_pending = self.after(self.UI_REFRESH_MS, self._refresh_live_ui)

    UI_REFRESH_MS = 150

    def _refresh_live_ui(self):
        self._ui_refresh_pending = None
        if self._page != "logger":
            return
        tab = self._logger_tabs.get()
        if tab == "Parameters":
            first, last = self.tree.yview()
            kids = self.tree.get_children()
            n = len(kids)
            lo, hi = int(first * n), min(n, int(last * n) + 2)
            for iid in kids[lo:hi]:
                idx = self._param_index_from_iid(iid)
                if idx is None or idx >= len(self.params):
                    continue
                vals = self._row_values(self.params[idx])
                if self._row_cache.get(iid) != vals:
                    self._row_cache[iid] = vals
                    self.tree.item(iid, values=vals)
        elif tab == "Graphs":
            for i in range(self._plot_count):
                self._plot_slots[i].update_values(self._live)
            if not self._pause_var.get():
                for i in range(self._plot_count):
                    self._plot_slots[i].redraw()


def main():
    from .. import rescue
    if "--repair" in sys.argv[1:]:      # Start Menu "Repair NoDiCE": no window needed
        rescue.run_repair()
        return
    if "--check-bluetooth" in sys.argv[1:]:     # the build runs this on the finished .exe
        from .. import ble_http
        sys.exit(0 if ble_http.check_windows_parts() else 1)
    _set_windows_app_id()
    # Crash safety (Gordon 2026-12-14): log every error instead of closing,
    # and notice (next start) if NoDiCE was killed outright.
    rescue.trim_crash_file()
    previous = rescue.mark_running()
    rescue.install_crash_logging()
    try:
        updater.cleanup_old_exe()   # remove leftover from a previous self-update
    except Exception as exc:  # noqa: BLE001 - never worth not starting over
        rescue.log_exception(exc, "start-up clean-up")
    try:
        app = NoDiceApp()
    except Exception as exc:     # never just vanish: log it and offer a repair
        rescue.startup_crash(exc)
        rescue.mark_clean_exit()
        return
    from . import watchdog
    watchdog.start(app)          # freeze -> Error Log + reinstall / close / wait
    if previous is not None:
        app.after(1200, lambda: app._after_unclean_exit(previous))
    rescue.run_mainloop(app)
    rescue.mark_clean_exit()


if __name__ == "__main__":
    main()
