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
from .. import checksums, checksums_me7
from .. import elm_test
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
from .. import presets
from . import theme
from .liveplot import LivePlotSlot
from .param_dialog import ParamDialog
from .a2l_dialog import A2LPicker, A2LState
from ..logging_params import a2l_corrections, clash, clash_text, duplicates
from .flash_warning import FlashWarningDialog, GO_TO_READ, PROCEED
from .widgets import (Grip, MessageBox, SplitButton, SplitPane, card, columns, heading, menu_button, quiet_scrollbar, saved_height,
                      save_height, second_button, wrap_to_width)
from .vbatt_dialog import VoltageDialog, INFO as VB_INFO, PRESTART as VB_PRESTART, DURING as VB_DURING

from .treeutil import autohide as enable_autohide, enable_autosize, fit_all, remember_widths
from ..wican_link import WirelessAdapter
from .. import elm_link
from ..elm_link import ElmAdapter
from .wireless import COMPARE, FLASH, WIRED, WIRELESS, WirelessMixin
from .tcu import TCU_READ_AREAS, TcuMixin
from .icons import icon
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


class NoDiceApp(WirelessMixin, TcuMixin, ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode(Settings().get("appearance") or theme.APPEARANCE)
        ctk.AppearanceModeTracker.add(theme.changed)   # re-color tables and plots on a switch
        ctk.set_default_color_theme(theme.COLOR_THEME)
        theme.widget_colors()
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

        self._chips = []                 # the "adapter, car    Change" buttons
        self._gates, self._gates_due = [], None     # buttons some adapters can't do (limits.py)
        # Wired (J2534) or Wireless (WiCAN Pro, other Bluetooth adapters), see wireless.py.
        self.link_var = tk.StringVar(value=WIRELESS if self.settings.get("link") == WIRELESS else WIRED)
        self.wireless_var = tk.StringVar()
        self._record_when_connected = False
        self._load_wireless()

        self._build()
        self._refresh_devices()
        self._apply_link()
        for var, key in ((self.device_var, "device"), (self.pins_var, "pins"), (self.ecu_var, "ecu"),
                         (self.platform_var, "platform"), (self.wireless_var, "wireless")):
            var.trace_add("write", lambda *_a, v=var, k=key: self._remember(k, v.get()))
        for var in (self.device_var, self.wireless_var, self.link_var, self.ecu_var, self.platform_var,
                    self.pins_var, self.baud_var):
            var.trace_add("write", lambda *_a: (self._refresh_chips(), self._refresh_conn_summary()))
        self._refresh_chips()
        self._refresh_conn_summary()
        self.baud_var.trace_add("write", lambda *_a: self._on_baud_change())
        self._on_baud_change()
        self.device_var.trace_add("write", lambda *_a: self._on_wireless_pick())
        self.wireless_var.trace_add("write", lambda *_a: self._on_wireless_pick())
        # Nothing opens a wireless adapter just for its voltage: that takes seconds.
        self.vbatt = vbatt.VoltageMonitor(
            lambda: self._vbatt_dll, lambda v: self._post("vbatt", v),
            reader=lambda dll: vbatt.read_once(dll, open_if_idle=not isinstance(dll, (WirelessAdapter, ElmAdapter))))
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
        """The adapter to use: the driver's device, or the wireless one while Wireless is picked."""
        if self.wireless_on:
            return self.selected_wireless()
        label = self.device_var.get()
        for i, d in enumerate(self.devices):
            if d.label == label:
                break
        else:
            d = self.devices[0] if self.devices else None
        return self._elm_with_result(d) if isinstance(d, ElmAdapter) else d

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
        ctk.CTkLabel(sb, text="NoDiCE", height=26, font=ctk.CTkFont(size=18, weight="bold")).pack(
            anchor="w", padx=20, pady=(18, 0))
        ctk.CTkLabel(sb, text=f"v{__version__}", height=18, font=ctk.CTkFont(size=12),
                     text_color=theme.MUTED).pack(anchor="w", padx=20, pady=(0, 12))

        self._nav, self._nav_heads = {}, {}
        for group, pages in self._NAV_GROUPS:
            if group:
                self._nav_heads[group] = ctk.CTkLabel(sb, text=group, height=20, text_color=theme.MUTED,
                                                      font=ctk.CTkFont(size=12, weight="bold"))
            for key, text in pages:
                self._nav[key] = self._nav_btn(sb, key, text)
        # Settings (updates, error log) sits apart at the bottom of the sidebar.
        self._nav["settings"] = self._nav_btn(sb, "settings", "Settings")
        self._nav["settings"].pack(side="bottom", fill="x", padx=10, pady=(2, 16))
        # Battery voltage, visible on every page; click for the meter.
        self._vbatt_btn = ctk.CTkButton(sb, text="-- V", image=icon("battery"), anchor="w", height=36,
                                        fg_color="transparent", hover_color=("gray75", "gray28"),
                                        text_color=("gray40", "gray55"), font=ctk.CTkFont(size=15, weight="bold"),
                                        command=self._show_vbatt)
        self._vbatt_btn.pack(side="bottom", fill="x", padx=10, pady=(2, 6))

        self._view = ctk.CTkFrame(self, corner_radius=0, fg_color="transparent")
        self._view.pack(side="right", fill="both", expand=True)

        self.frames = {}
        self._build_connection()
        self._build_flasher()
        self._build_logger()
        self._build_pin()
        from .canbus_page import CanBusPage
        self.canbus = CanBusPage(self._view, self)
        self.frames["canbus"] = self.canbus
        from .dtc_page import DtcPage
        self.dtc = DtcPage(self._view, self)
        self.frames["dtc"] = self.dtc
        from .carconfig_page import CarConfigPage
        self.carconfig = CarConfigPage(self._view, self)
        self.frames["carconfig"] = self.carconfig
        from .dash_page import DashPage
        self.dash = DashPage(self._view, self)
        self.frames["dash"] = self.dash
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

    def _nav_btn(self, parent, key, label):
        return ctk.CTkButton(parent, text=label, image=icon(key), anchor="w", height=40,
                             fg_color="transparent", hover_color=("gray75", "gray28"),
                             text_color=("gray10", "gray90"), command=lambda: self._show(key),
                             font=ctk.CTkFont(size=14))

    # The sidebar: pages for the car, then tools that work on any car or none.
    _NAV_GROUPS = (
        (None, (("connection", "Connection"),)),
        ("Car", (("flasher", "Flasher"), ("logger", "Logger"), ("dtc", "DTCs"),
                 ("carconfig", "Car config"), ("dash", "Dash and buses"), ("pin", "PIN"))),
        ("Tools", (("canbus", "CAN bus"), ("convert", "Convert"))),
    )
    # Which capability a page needs to be visible (not listed = always).
    _NAV_CAP = {"logger": ("logger",), "dtc": ("obd", "d2dtc"), "carconfig": ("carconfig",), "pin": ("pin",)}

    def _nav_visible(self, key, plat):
        caps = self._NAV_CAP.get(key)
        return True if caps is None else any(platforms.has_cap(plat, c) for c in caps)

    def _apply_feature_gating(self):
        """Show only the sidebar pages that apply to the selected platform
        (Gordon: pick P1 and the P2/P3-only things shouldn't appear). Connection,
        Flasher, Dash and buses, CAN and Settings are always available."""
        if not getattr(self, "_nav", None):
            return
        plat = self.selected_platform()
        for w in list(self._nav_heads.values()) + [b for k, b in self._nav.items() if k != "settings"]:
            w.pack_forget()                  # repack in order so nothing jumps
        for group, pages in self._NAV_GROUPS:
            if group:
                self._nav_heads[group].pack(anchor="w", padx=20, pady=(12, 2))
            for key, _text in pages:
                if self._nav_visible(key, plat):
                    self._nav[key].pack(fill="x", padx=10, pady=1)
        if self._page in self._NAV_CAP and not self._nav_visible(self._page, plat):
            self._show("connection")         # current page was hidden
        if hasattr(self, "dash"):
            self.dash.refresh_platform(plat)
        if hasattr(self, "carconfig"):
            self.carconfig.refresh_platform(plat)
        # Checksum tools only where NoDiCE knows the tables.
        cs_box = getattr(self, "_cs_box", None)
        if cs_box is not None:
            if platforms.has_cap(plat, "checksum"):
                cs_box.pack(fill="x", padx=14, pady=(0, 10))
            else:
                cs_box.pack_forget()
        ford_row = getattr(self, "_ford_row", None)
        if ford_row is not None:
            if platforms.protocol(plat) == "ford":
                ford_row.pack(fill="x", pady=(0, 6), after=self._ford_row_anchor)
            else:
                ford_row.pack_forget()
        add = [("New parameter…", self._add_param), ("From A2L…", self._add_from_a2l)]
        if platforms.has_cap(plat, "haldex"):
            add += [None, ("Haldex (AWD) channels, listen only", self._haldex_add)]
        if platforms.has_cap(plat, "tcu"):
            add += [("Transmission (TCU) channels, automatics", self._tcu_add)]
        if platforms.protocol(plat) == "subaru":
            add += [None, ("Subaru standard channels (SSM)", self._subaru_add_standard),
                    ("Subaru extended channels (need a tuned ROM)", self._subaru_add_extended)]
        if hasattr(self, "_add_btn"):
            self._add_btn.menu_entries = add
        # Security-access inputs only for the non-D2 platforms that need them.
        sec_row = getattr(self, "_sec_row", None)
        if sec_row is not None:
            if platforms.protocol(plat) not in ("d2", "ford", "subaru"):
                sec_row.pack(fill="x", pady=(0, 4), after=self._sec_row_anchor)
            else:
                sec_row.pack_forget()
        # P3's built-in loader engine picker (Denso / ME9) -- P3 only.
        p3_row = getattr(self, "_p3_loader_row", None)
        if p3_row is not None:
            if plat == "P3":
                p3_row.pack(fill="x", padx=0, pady=(0, 3), after=self._p3_loader_anchor)
            else:
                p3_row.pack_forget()

    def _show(self, name):
        opened = name != getattr(self, "_page", None)
        self._page = name
        for f in self.frames.values():
            f.pack_forget()
        for key, btn in self._nav.items():
            btn.configure(fg_color=("gray75", "gray28") if key == name else "transparent")
        self.frames[name].pack(fill="both", expand=True, padx=16, pady=16)
        if opened and name == "flasher" and self.tcu_picked():
            self.after_idle(self._tcu_page_warning)      # over the page, once it's drawn

    # ---- which adapter / car (shown on the car pages) -------------------------
    def car_chip(self, parent, height=32):
        """A small button saying which adapter and car are picked; click to change."""
        chip = ctk.CTkButton(parent, text="", height=height, fg_color="transparent", border_width=1,
                             border_color=theme.GRIP, hover_color=("gray80", "gray28"),
                             text_color=("gray10", "gray90"), command=lambda: self._show("connection"))
        placed = parent.pack_slaves()     # first in line, so a long subtitle can't squash it
        chip.pack(side="right", padx=(12, 0), **({"before": placed[0]} if placed else {}))
        self._chips.append(chip)
        self._refresh_chips()
        return chip

    def _refresh_chips(self):
        d = self.selected_device()
        adapter = d.name if d is not None else "No adapter picked" if self.wireless_on else "No adapter"
        if len(adapter) > 26:
            adapter = adapter[:25] + "…"
        plat = platforms.label(self.selected_platform()).split(" (")[0]
        for chip in self._chips:
            chip.configure(text=f"{adapter}  •  {plat}  •  0x{self.selected_ecu():02X}    Change")

    # ---- Connection ---------------------------------------------------------
    def _build_connection(self):
        f = ctk.CTkFrame(self._view, corner_radius=12)
        self.frames["connection"] = f
        heading(f, "Connection", "The adapter you plug in, and the car on the other end.")
        pane = SplitPane(f, self.settings, "conn", scroll=True)
        pane.pack(fill="both", expand=True, padx=14, pady=(8, 12))
        cols = columns(pane.top, padx=0, pady=0)

        def fields(box):
            grid = ctk.CTkFrame(box, fg_color="transparent")
            grid.pack(fill="x", padx=10, pady=(4, 0))
            grid.columnconfigure(1, weight=1)
            return grid

        # Adapter card. One row: the list and its button follow Wired / Wireless.
        box, _sub = card(cols, "Adapter")
        box.grid(row=0, column=0, sticky="nsew", padx=4, pady=4)
        ctk.CTkSegmentedButton(box, values=[WIRED, WIRELESS], variable=self.link_var,
                               command=self._on_link_change).pack(anchor="w", padx=14, pady=(6, 0))
        grid = fields(box)
        self._row_label(grid, 0, "Adapter")
        self._dev_om = self._option(grid, 0, self.device_var, [])
        self._wl_om = self._option(grid, 0, self.wireless_var, [])
        self._refresh_btn = second_button(grid, "Refresh", self._refresh_devices, width=80)
        self._refresh_btn.grid(row=0, column=2, padx=4)
        brow = ctk.CTkFrame(box, fg_color="transparent")
        brow.pack(fill="x", padx=14, pady=(6, 12))
        self._adapter_btns = brow
        self._elm_line = ctk.CTkLabel(box, text="", anchor="w", justify="left", wraplength=400)
        wrap_to_width(self._elm_line, box, 32)
        ctk.CTkButton(brow, text="Detect adapter", width=130, command=self._on_detect).pack(side="left")
        test = second_button(brow, "Test connection", self._on_test, width=130)
        test.pack(side="left", padx=8)
        second_button(brow, "Supported adapters", self._on_adapters, width=145).pack(side="left")

        # Car card.
        from .grouped_menu import GroupedOptionMenu
        box, _sub = card(cols, "Car")
        box.grid(row=0, column=1, sticky="nsew", padx=4, pady=4)
        grid = fields(box)
        self._row_label(grid, 0, "Platform")
        self._plat_om = GroupedOptionMenu(grid, self.platform_var, platforms.GROUPS,
                                          label=platforms.label, width=200)
        self._plat_om.grid(row=0, column=1, sticky="we", padx=4, pady=5)
        self._row_label(grid, 1, "Target ECU")
        self._ecu_om = self._option(grid, 1, self.ecu_var, [])
        self._plat_note = ctk.CTkLabel(box, text="", text_color=theme.AMBER, anchor="w", justify="left", wraplength=400)
        self.platform_var.trace_add("write", lambda *_a: self._on_platform_change())
        self._car_btns = brow = ctk.CTkFrame(box, fg_color="transparent")
        brow.pack(fill="x", padx=14, pady=(6, 12))
        identify = ctk.CTkButton(brow, text="Identify car", width=120, command=self._on_identify)
        identify.pack(side="left")
        self.auto_platform_var = tk.BooleanVar(value=self.settings.get("auto_platform") is not False)
        ctk.CTkCheckBox(brow, text="Auto-select platform", variable=self.auto_platform_var,
                        command=lambda: self._remember("auto_platform", bool(self.auto_platform_var.get()))
                        ).pack(side="left", padx=12)

        # Advanced: closed, but its line always says what's set.
        box = ctk.CTkFrame(pane.top, corner_radius=10, fg_color=theme.CARD)
        box.pack(fill="x", padx=4, pady=4)
        line = ctk.CTkFrame(box, fg_color="transparent")
        line.pack(fill="x", padx=8, pady=6)
        self._conn_adv_btn = ctk.CTkButton(line, text="▸  Advanced", width=110, anchor="w", fg_color="transparent",
                                           hover_color=("gray80", "gray28"), text_color=("gray10", "gray90"),
                                           font=ctk.CTkFont(size=14, weight="bold"), command=self._toggle_conn_advanced)
        self._conn_adv_btn.pack(side="left")
        self._conn_adv_text = ctk.CTkLabel(line, text="")
        self._conn_adv_text.pack(side="left", padx=6)
        self._conn_adv = ctk.CTkFrame(box, fg_color="transparent")
        self._conn_adv_open = False
        grid = fields(self._conn_adv)
        grid.columnconfigure(3, weight=1)
        self._row_label(grid, 0, "CAN pins")
        self._pins_om = self._option(grid, 0, self.pins_var, [])
        baud_label = ctk.CTkLabel(grid, text="Baud rate", width=80, anchor="w")
        baud_label.grid(row=0, column=2, sticky="w", padx=(16, 4), pady=5)
        self._baud_om = ctk.CTkOptionMenu(grid, variable=self.baud_var, values=[""], width=200)
        self._baud_om.grid(row=0, column=3, sticky="we", padx=4, pady=5)
        tests = ctk.CTkFrame(self._conn_adv, fg_color="transparent")
        tests.pack(anchor="w", padx=12, pady=(6, 4))
        timing = second_button(tests, "Adapter timing test", lambda: self.canbus.timing_test(), width=150)
        timing.pack(side="left")
        second_button(tests, "Check K-line", self._on_kline, width=120).pack(side="left", padx=8)
        self._gate(timing, "log")
        self._apply_sort()

        self.conn_log = self._log_box(pane.bottom)

    def _toggle_conn_advanced(self):
        self._conn_adv_open = not self._conn_adv_open
        self._conn_adv_btn.configure(text=("▾" if self._conn_adv_open else "▸") + "  Advanced")
        if self._conn_adv_open:
            self._conn_adv.pack(fill="x", padx=2, pady=(0, 8))
        else:
            self._conn_adv.pack_forget()

    def _refresh_conn_summary(self):
        """The closed Advanced line says the pins and speed; amber if you changed them."""
        changed = self.selected_pins() != p1.PINS_DEFAULT or self.baud_var.get().isdigit()
        pins = self.pins_var.get().split(" (")[0]
        pins = "CAN pins: adapter decides" if self.selected_pins() == p1.PINS_DEFAULT else pins
        text = f"{pins}.  Baud rate: {self.selected_baud()}{'' if self.baud_var.get().isdigit() else ' (default)'}."
        self._conn_adv_text.configure(text=text, text_color=theme.AMBER if changed else theme.MUTED)

    @staticmethod
    def _row_label(parent, row, text):
        lb = ctk.CTkLabel(parent, text=text, width=84, anchor="w")
        lb.grid(row=row, column=0, sticky="w", padx=4, pady=5)
        return lb

    @staticmethod
    def _option(parent, row, var, values):
        om = ctk.CTkOptionMenu(parent, variable=var, values=values or [""], width=200,
                               dynamic_resizing=False)
        om.grid(row=row, column=1, sticky="we", padx=4, pady=5)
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
        if self.baud_var.get().isdigit():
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
        self._gates_soon()                    # a 250k car needs a K-line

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
        if platforms.supported(plat):
            self._plat_note.pack_forget()
        else:
            self._plat_note.configure(text="Never tested on a car: only P1 has been. The CAN bus page works on any car."
                                      + (" This one also needs an adapter with a K-line (Advanced, Check K-line)."
                                         if platforms.default_baud(plat) == 250000 and platforms.protocol(plat) == "d2"
                                         else ""))
            self._plat_note.pack(anchor="w", padx=14, before=self._car_btns)
        st = getattr(self, "_a2l_state", None)
        if st is not None and st.platform != plat:
            self._a2l_state = A2LState(plat)      # each platform has its own A2L
        if hasattr(self, "dtc"):
            self.dtc.refresh_modules()            # module picker follows the platform
        self._apply_feature_gating()
        self._gates_soon()
        if hasattr(self, "_flash_start_choices"):
            self._on_target()                     # areas, loader and checksums follow the platform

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
            messagebox.showinfo("The CAN bus page is connected", parent=self,
                                message="The CAN bus page is using the adapter right now.\n\n"
                                        "Disconnect it there, then try again.")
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
        if self._keep_logger_changes("Save them before closing?"):
            self._shutdown()

    def _keep_logger_changes(self, question):
        """Offer to save unsaved logger changes. False = don't close after all."""
        if self.params and self._logger_dirty():
            ans = messagebox.askyesnocancel(
                "Unsaved logger changes", parent=self,
                message="Your logger parameters or plot layout have changed "
                        f"since you last saved.\n\n{question}")
            if ans is None:
                return False         # Cancel -> stay open
            if ans:                  # Yes -> save first
                self._save_params()
                if self.params and self._logger_dirty():
                    return False     # save was cancelled at the file dialog
            # No -> close without saving
        return True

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

    # ---- Checksums (Flasher > Advanced, and corrected on every flash) ----------
    def _cs_load(self):
        path = self.flash_fw.get().strip()
        if not path:
            self._status("Pick a .bin file on the Flash card first."); return None, None
        try:
            with open(path, "rb") as fh:
                return path, fh.read()
        except OSError as exc:
            self._log(self.flasher_log, f"Couldn't open the file: {exc}"); return None, None

    def _flash_regions(self):
        """The [start, end) areas a flash writes with the choices on the page now."""
        if self._fast_loader():
            return (fast_ops.FULL,) if self.allow_boot_var.get() else fast_ops.NORMAL_AREA
        if self.me7_picked():
            return operations.me7.flash_regions()
        return p1.me9_regions_for(self._flash_start() or 0x020000)

    def _fix_checksums(self, image, regions):
        """(image to flash, corrected blocks), or None after saying why this
        file can't be flashed. The file on disk is never changed."""
        try:
            return self._cs.correct_for_flash(image, regions)
        except ValueError as exc:
            messagebox.showwarning("Checksums can't be corrected", parent=self, message=(
                f"{exc}\n\nThe car may not start with wrong checksums, so NoDiCE won't flash this file. "
                "Nothing was sent to the car."))
            self._status("Flash not started -- checksums.")
            return None

    @staticmethod
    def _fixed_text(fixed):
        """For the confirm question: what gets corrected."""
        if not fixed:
            return "Checksums: OK\n"
        return (f"Checksums: {len(fixed)} wrong block(s) will be corrected as it flashes "
                "(your file stays as it is)\n")

    def _post_fixed(self, fixed):
        if fixed:
            self._post("log", ("flasher", f"  Correcting {len(fixed)} checksum block(s) for this flash "
                                          "(your file isn't changed):"))
            for line in self._cs.describe_fixed(fixed):
                self._post("log", ("flasher", "    " + line))

    def _cs_report(self, path, data):
        res = self._cs.check(data)
        self._log(self.flasher_log, f"\n{os.path.basename(path)}  ({len(data):,} bytes)")
        if res["problem"]:
            self._log(self.flasher_log, "  " + res["problem"])
            self._status("Checksums not checked."); return res
        for b in res["blocks"]:
            self._log(self.flasher_log, "  " + b.describe())
        summary = self._cs.summary(res)
        self._log(self.flasher_log, "  " + summary)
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
            self._log(self.flasher_log, "  Nothing to correct.")
            return
        try:
            fixed = self._cs.correct(data)
        except ValueError as exc:
            self._log(self.flasher_log, f"  {exc}"); self._status("Nothing saved."); return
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
            self._log(self.flasher_log, f"  Couldn't save: {exc}"); return
        again = self._cs.check(fixed)
        self._log(self.flasher_log, f"  Saved {out}  (re-checked: {'ALL OK' if again['ok'] else 'STILL WRONG'})")
        self._status("Corrected copy saved." if again["ok"] else "Re-check failed -- don't flash it.")

    def _build_pin(self):
        # The PIN page only appears on the Volvo UDS platforms (registry CAPS),
        # which are all NEVER TESTED on a car, so it carries the same red caution
        # the other untested features use.
        f = ctk.CTkFrame(self._view, corner_radius=12)
        self.frames["pin"] = f

        row, _sub = heading(f, "PIN", "Recover a module's 5-byte security PIN by trying each one against its "
                                      "seed/key login.")
        self.car_chip(row)

        ctk.CTkButton(f, text="\u26a0  Never tested on a car -- only use with a backup ECU or a recovery plan",
                      height=40, corner_radius=8, fg_color="#b3261e", hover_color="#8c1d18",
                      text_color="white", font=ctk.CTkFont(size=14, weight="bold"),
                      command=self._explain_untested).pack(fill="x", padx=18, pady=(12, 0))

        pane = SplitPane(f, self.settings, "pin", scroll=True)
        pane.pack(fill="both", expand=True, padx=14, pady=(10, 12))
        box, _sub = card(pane.top, "Find PIN")
        box.pack(fill="x", padx=4)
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
        self._pin_start_btn = ctk.CTkButton(btns, text="Find PIN", height=36,
                                            command=self._crack_pin)
        self._pin_start_btn.pack(side="left")
        self._gate(self._pin_start_btn, "log")
        second_button(btns, "Stop", self._on_stop, height=36, width=80).pack(side="left", padx=8)

        self.pin_result = ctk.CTkLabel(pane.top, text="", font=ctk.CTkFont(size=14, weight="bold"))
        self.pin_result.pack(anchor="w", padx=18, pady=(10, 0))

        self.pin_log = self._log_box(pane.bottom)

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
            self.pin_result.configure(text=f"PIN found: 0x{pin:010X}", text_color=theme.OK_TEXT)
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
                                   scrollbar_button_color=theme.GRIP)
        quiet_scrollbar(f)
        self.frames["settings"] = f
        heading(f, "Settings", "Appearance, updates, logs and reminders.")
        cols = columns(f)
        place = {"n": 0}

        def section(title, note=""):
            """The next card, left then right; returns the row for its controls."""
            box, _sub = card(cols, title, note)
            box.grid(row=place["n"] // 2, column=place["n"] % 2, sticky="nsew", padx=4, pady=4)
            place["n"] += 1
            row = ctk.CTkFrame(box, fg_color="transparent")
            row.pack(fill="x", padx=14, pady=(8, 12))
            return row

        row = section("Appearance", "System follows Windows' light / dark setting.")
        self.appearance_var = tk.StringVar(value=self.settings.get("appearance") or theme.APPEARANCE)
        ctk.CTkSegmentedButton(row, values=list(theme.APPEARANCE_CHOICES), variable=self.appearance_var,
                               command=self._on_appearance).pack(side="left")

        row = section("Updates", f"You have NoDiCE v{__version__}.")
        self._update_btn = ctk.CTkButton(row, text="Check for Updates", height=32, command=self._on_check_updates)
        self._update_btn.pack(side="left")

        row = section("Lists", "The order of the adapter, platform, ECU, pins and baud rate lists.")
        ctk.CTkSegmentedButton(row, values=["Most used", "A–Z"], variable=self.sort_var,
                               command=self._on_sort_change).pack(side="left")

        row = section("Flash warning", "The \"Flashing failures can happen\" reminder shown when you click Flash.")
        self.flash_warning_var = tk.BooleanVar(value=bool(self.settings.get("flash_warning")))
        ctk.CTkSwitch(row, text="Show the warning before every flash", variable=self.flash_warning_var,
                      command=lambda: self._remember("flash_warning", bool(self.flash_warning_var.get()))
                      ).pack(side="left")

        row = section("Error log", f"Details of anything that went wrong are saved to:\n{error_log_path()}")
        second_button(row, "View Error Log", self._on_error_log).pack(side="left")
        second_button(row, "Open folder", lambda: open_in_explorer(log_dir()), width=110).pack(side="left", padx=8)

        row = section("CAN traffic logs",
                      "Every CAN frame sent and received during each Read and Flash, with the step it belongs to. "
                      f"The newest {traffic.KEEP} are kept (a whole-flash read can be a few hundred MB):\n" + can_log_dir())
        second_button(row, "View CAN Logs", self._on_can_logs).pack(side="left")
        second_button(row, "Open folder", lambda: open_in_explorer(can_log_dir()), width=110).pack(side="left", padx=8)
        self.record_traffic_var = tk.BooleanVar(value=bool(self.settings.get("record_traffic")))
        operations.RECORD_TRAFFIC = bool(self.record_traffic_var.get())
        ctk.CTkSwitch(row, text="Record", variable=self.record_traffic_var,
                      command=self._on_record_traffic).pack(side="left", padx=8)

        row = section("Remembered settings",
                      "Your adapter, CAN pins, target ECU, list order and window layout are remembered here:\n"
                      + self.settings.path)
        second_button(row, "Open folder", lambda: open_in_explorer(self.settings.path), width=110).pack(side="left")

    def _on_appearance(self, choice):
        ctk.set_appearance_mode(choice)
        self._remember("appearance", choice)
        theme.changed()

    # ---- Flasher ------------------------------------------------------------
    LOADERS = ("Volvo (stock)", "NoDiCE fast (experimental)")

    READ_AREAS = (
        ("Whole flash, both areas (2 MB file)", "whole"),
        ("Maps only 0x1C2000-0x1DFFFF", (0x1C2000, 0x1E0000)),
        ("EEPROM data, 1 KB (NoDiCE fast loader)", "eeprom"),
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
        self._flasher_title, self._flasher_sub = heading(f, "Flasher")
        self.car_chip(self._flasher_title)
        pane = SplitPane(f, self.settings, "flasher", scroll=True)
        pane.pack(fill="both", expand=True, padx=14, pady=(6, 12))

        # One loader choice for both Read and Flash (not over Wireless).
        self.loader_var = tk.StringVar(value=self.LOADERS[0])
        self._loader_row = ctk.CTkFrame(pane.top, fg_color="transparent")
        self._loader_row.pack(fill="x", padx=4, pady=(4, 2))
        ctk.CTkLabel(self._loader_row, text="Loader", text_color=theme.MUTED).pack(side="left", padx=(0, 10))
        ctk.CTkSegmentedButton(self._loader_row, values=list(self.LOADERS), variable=self.loader_var,
                               command=lambda _v: self._on_loader()).pack(side="left")
        self._fast_note = ctk.CTkLabel(pane.top, text="NoDiCE fast reads all 2 MB; flashing only rewrites the blocks "
                                       "that differ from the file.\nProven over a cable: read, Compare, flashing changed "
                                       "blocks. Not proven yet: rewriting the whole program.",
                                       text_color=theme.AMBER, justify="left")

        cols = columns(pane.top, padx=0, pady=0)
        self._flasher_cols = cols

        def flash_card(col, title, sub):
            box, label = card(cols, title, sub)
            box.grid(row=0, column=col, sticky="nsew", padx=4, pady=4)
            return box, label

        def row(c, label):
            r = ctk.CTkFrame(c, fg_color="transparent")
            r.pack(fill="x", padx=14, pady=3)
            ctk.CTkLabel(r, text=label, width=64, anchor="w").pack(side="left")
            return r

        def file_entry(r, save, types, on_pick=None):
            e = ctk.CTkEntry(r)
            e.pack(side="left", fill="x", expand=True, padx=(0, 6))
            key = f"flasher:{'save' if save else 'open'}:{types[0][0]}"
            def browse():
                path = (self._ask_save(key, filetypes=types, defaultextension=".bin") if save
                        else self._ask_open(key, filetypes=types))
                if path:
                    e.delete(0, "end"); e.insert(0, path)
                    if on_pick:
                        on_pick()
            second_button(r, "Browse", browse, width=80).pack(side="left")
            return e

        # Read card
        rd, _sub = flash_card(0, "Read (backup)", "Safe: nothing is written to the car.")
        r = row(rd, "Area")
        self.read_area_var = tk.StringVar(value=self.READ_AREAS[0][0])
        self.read_area_om = ctk.CTkOptionMenu(r, variable=self.read_area_var, values=[t for t, _ in self.READ_AREAS],
                                              command=lambda _v: self._on_read_area())
        self.read_area_om.pack(side="left", fill="x", expand=True)
        self._read_custom = ctk.CTkFrame(rd, fg_color="transparent")
        cr = ctk.CTkFrame(self._read_custom, fg_color="transparent"); cr.pack(fill="x", padx=14, pady=3)
        ctk.CTkLabel(cr, text="Start", width=64, anchor="w").pack(side="left")
        self.read_addr = ctk.CTkEntry(cr, width=110); self.read_addr.insert(0, "0x20000"); self.read_addr.pack(side="left")
        ctk.CTkLabel(cr, text="Size", width=40, anchor="e").pack(side="left", padx=(8, 4))
        self.read_size = ctk.CTkEntry(cr, width=110); self.read_size.insert(0, "0x1000"); self.read_size.pack(side="left")
        self._read_save_row = row(rd, "Save to")
        self.read_out = file_entry(self._read_save_row, True, [("Binary", "*.bin")])
        self._read_btn = ctk.CTkButton(rd, text="Read ECU", width=120, command=self._on_read)
        self._read_btn.pack(anchor="w", padx=14, pady=(8, 12))

        # Flash card
        fl, _sub = flash_card(1, "Flash", "Writes to the car. Checks the file first.")
        r = row(fl, "File")
        self.flash_fw = file_entry(r, False, [("Firmware", "*.bin *.vbf"), ("All files", "*.*")],
                                   on_pick=self._update_flash_file_info)
        self.flash_fw.bind("<FocusOut>", lambda _e: self._update_flash_file_info(), add="+")
        srow = row(fl, "Start")
        self.flash_start_var = tk.StringVar()
        self._flash_start_om = ctk.CTkOptionMenu(srow, variable=self.flash_start_var, values=[""],
                                                 command=lambda _v: (self._on_start_choice(),
                                                                    self._update_flash_file_info()))
        self._flash_start_om.pack(side="left", fill="x", expand=True)
        self.flash_custom = ctk.CTkEntry(srow, width=110, placeholder_text="0x1C0000")
        self._flash_start_row = srow
        self.allow_boot_var = tk.BooleanVar(value=False)
        self._boot_box = ctk.CTkCheckBox(fl, text="Allow boot area writes (0x0-0x1FFFF, 0x90000-0x9FFFF)",
                                         variable=self.allow_boot_var, text_color=theme.BAD_TEXT,
                                         command=self._on_allow_boot)
        self._wl_note = ctk.CTkLabel(fl, text="", text_color=("#9a6700", "#e5a50a"), wraplength=420, justify="left")
        self._flash_info = ctk.CTkLabel(fl, text="", height=16, anchor="w", justify="left", wraplength=420)
        wrap_to_width(self._wl_note, fl, 32)
        wrap_to_width(self._flash_info, fl, 32)
        self._flash_info.pack(anchor="w", padx=14, pady=(2, 0))
        brow = ctk.CTkFrame(fl, fg_color="transparent")
        brow.pack(anchor="w", padx=14, pady=(8, 12))
        self._flash_btns = brow
        self._flash_btn = ctk.CTkButton(brow, text="Flash ECU (writes)", width=150,
                                        fg_color=theme.RED, hover_color=theme.RED_HOVER,
                                        command=self._on_flash)
        self._flash_btn.pack(side="left")
        self._compare_btn = second_button(brow, "Compare ECU to file", self._on_compare, width=160)

        # EEPROM / clone (Subaru only): the immobiliser/VIN/adaptation live in a
        # separate external EEPROM, so a true clone onto a spare ECU copies it
        # too. Shown only for the Subaru platform (see _on_loader).
        self._eeprom_frame = ctk.CTkFrame(fl, fg_color="transparent")
        ctk.CTkLabel(self._eeprom_frame, text="EEPROM (immobiliser / VIN) — for cloning onto a spare ECU",
                     anchor="w", justify="left").pack(anchor="w", padx=14, pady=(2, 0))
        erow = row(self._eeprom_frame, "EEPROM file")
        self.eeprom_file = file_entry(erow, True, [("Binary", "*.bin")])
        ebrow = ctk.CTkFrame(self._eeprom_frame, fg_color="transparent")
        ebrow.pack(anchor="w", padx=14, pady=(6, 10))
        self._eeprom_read_btn = second_button(ebrow, "Read EEPROM", self._on_read_eeprom, width=130)
        self._eeprom_read_btn.pack(side="left")
        self._eeprom_write_btn = ctk.CTkButton(ebrow, text="Write EEPROM (writes)", width=170,
                                               fg_color=theme.RED, hover_color=theme.RED_HOVER,
                                               command=self._on_write_eeprom)
        self._eeprom_write_btn.pack(side="left", padx=(10, 0))
        self._clone_btn = ctk.CTkButton(ebrow, text="Clone to spare (writes)", width=180,
                                        fg_color=theme.RED, hover_color=theme.RED_HOVER,
                                        command=self._on_clone)
        self._clone_btn.pack(side="left", padx=(10, 0))

        for widget, need in ((self._read_btn, "read"), (self._flash_btn, "flash"), (self._compare_btn, "read"),
                             (self._boot_box, "boot"),
                             (self._eeprom_read_btn, "read"), (self._eeprom_write_btn, "flash"),
                             (self._clone_btn, "flash")):
            self._gate(widget, need)

        # Tools row + Advanced
        tools = ctk.CTkFrame(pane.top, fg_color="transparent")
        tools.pack(fill="x", padx=4, pady=(4, 2))
        second_button(tools, "Stop", self._on_stop, width=80).pack(side="left")
        wake = second_button(tools, "Wake buses", self._on_wakeup, width=110)
        wake.pack(side="left", padx=8)
        self._gate(wake, "log")
        self._catch_btn = second_button(tools, "Wait for power-up", self._on_wait_for_power_up, width=150)
        self._catch_btn.pack(side="left")
        self._adv_btn = second_button(tools, "Advanced  ▸", self._toggle_advanced, width=120)
        self._adv_btn.pack(side="right")

        self._adv, _sub = card(pane.top, "Advanced", "Leave these empty / 0x0 for the engine ECU: NoDiCE uses its "
                                                     "built-in bootloader for it.")
        a1 = ctk.CTkFrame(self._adv, fg_color="transparent"); a1.pack(fill="x", padx=14, pady=(6, 3))
        ctk.CTkLabel(a1, text="Own bootloader (SBL .vbf):", width=190, anchor="w").pack(side="left")
        self.flash_sbl = file_entry(a1, False, [("VBF", "*.vbf"), ("All files", "*.*")],
                                    on_pick=self._refresh_start_choices)
        self.read_sbl = self.flash_sbl          # one SBL choice for both Read and Flash
        # P3 carries its own loader for each engine (Denso / ME9), so a P3 flash
        # needs no file above. Pick the engine here; the file above still wins if set.
        self._p3_loader_anchor = a1
        self._p3_loader_row = ctk.CTkFrame(self._adv, fg_color="transparent")
        ctk.CTkLabel(self._p3_loader_row, text="P3 built-in loader (engine):", width=190,
                     anchor="w").pack(side="left", padx=(14, 0))
        saved_p3l = self.settings.get("p3_loader")
        self.p3_loader_var = tk.StringVar(value=saved_p3l if saved_p3l in ("Denso", "ME9") else "Denso")
        ctk.CTkSegmentedButton(self._p3_loader_row, values=["Denso", "ME9"], variable=self.p3_loader_var,
                               command=lambda _v: self._remember("p3_loader", self.p3_loader_var.get())
                               ).pack(side="left")
        a2 = ctk.CTkFrame(self._adv, fg_color="transparent"); a2.pack(fill="x", padx=14, pady=3)
        ctk.CTkLabel(a2, text="Base address (for .bin):", width=190, anchor="w").pack(side="left")
        self.flash_base = ctk.CTkEntry(a2, width=110); self.flash_base.insert(0, "0x0"); self.flash_base.pack(side="left")
        self.flash_base.bind("<FocusOut>", lambda _e: self._gates_soon(), add="+")
        self.flash_custom.bind("<FocusOut>", lambda _e: self._gates_soon(), add="+")
        self._sec_row_anchor = a2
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
        # What's in the file picked on the Flash card, and what a flash corrects.
        self._cs_box = ctk.CTkFrame(self._adv, fg_color="transparent")
        ctk.CTkLabel(self._cs_box, text="Checksums", font=ctk.CTkFont(size=14, weight="bold")).pack(anchor="w")
        ctk.CTkLabel(self._cs_box, text="Wrong checksums are corrected by themselves on every flash. Here you can see "
                     "every block of the file picked above, or save the corrected version as a new file.",
                     text_color=theme.MUTED, justify="left").pack(anchor="w")
        crow = ctk.CTkFrame(self._cs_box, fg_color="transparent")
        crow.pack(anchor="w", pady=(4, 0))
        second_button(crow, "Show checksum blocks", self._on_cs_check, width=170).pack(side="left")
        second_button(crow, "Save corrected copy…", self._on_cs_fix, width=170).pack(side="left", padx=8)
        self._adv_open = False

        self.flasher_log = self._log_box(pane.bottom)
        self._flash_start_choices = []
        self.flash_sbl.bind("<FocusOut>", lambda _e: self._refresh_start_choices(), add="+")
        self.ecu_var.trace_add("write", lambda *_a: self._on_target())
        self._on_target()

    ME7_READ_AREAS = (
        ("Whole flash without the boot area (1 MB or 512 KB file)", "whole"),
        ("Custom address and size...", "custom"),
    )

    def me7_picked(self):
        """The car's engine ECU is a Bosch ME7 (P2, P80)."""
        return operations.me7.is_me7(self.selected_platform(), self.selected_ecu())

    @property
    def _cs(self):
        """The checksum rules of the picked ECU."""
        return operations.checksum_rules(self.selected_platform(), self.selected_ecu())

    def _read_areas(self):
        if self.tcu_picked():
            return TCU_READ_AREAS
        return self.ME7_READ_AREAS if self.me7_picked() else self.READ_AREAS

    def _on_target(self):
        """The target ECU changed: show the choices that fit it."""
        self._refresh_start_choices()
        areas = [t for t, _ in self._read_areas()]
        self.read_area_om.configure(values=areas)
        if self.read_area_var.get() not in areas:
            self.read_area_var.set(areas[0])
        self._on_read_area()
        what = "TCU" if self.tcu_picked() else "ECU"
        self._read_btn.configure(text=f"Read {what}")
        self._flash_btn.configure(text=f"Flash {what} (writes)")
        if self.tcu_picked() or self.me7_picked():        # the loaders are the P1 engine ECU's
            self._loader_row.pack_forget()
        else:
            self._loader_row.pack(fill="x", padx=4, pady=(4, 2), before=self._flasher_cols)
        self._on_loader()

    def _toggle_advanced(self):
        self._adv_open = not self._adv_open
        if self._adv_open:
            self._adv.pack(fill="x", padx=4, pady=4)
            self._adv_btn.configure(text="Advanced  ▾")
        else:
            self._adv.pack_forget()
            self._adv_btn.configure(text="Advanced  ▸")

    def _fast_loader(self):
        """True when the Flasher page's Loader is NoDiCE's own fast loader."""
        return self.loader_var.get() == self.LOADERS[1] and not self.tcu_picked() and not self.me7_picked()

    def _on_loader(self):
        """Show the choices that fit the loader, the same ones Wired and Wireless."""
        for w in (self._fast_note, self._flash_start_row, self._boot_box, self._wl_note,
                  self._compare_btn, self._eeprom_frame):
            w.pack_forget()
        if self._fast_loader():
            self._fast_note.pack(anchor="w", padx=4, before=self._flasher_cols)
            self._boot_box.configure(text="Allow boot area writes (0x0-0x1FFFF, 0x90000-0x9FFFF)")
            self._boot_box.pack(anchor="w", padx=14, pady=(4, 0), before=self._flash_info)
            self._compare_btn.pack(side="left", padx=(10, 0))
        elif platforms.protocol(self.selected_platform()) == "subaru":
            # The Subaru kernel CAN erase the boot area, so it needs the same
            # opt-in: off by default, the boot loader (first 8 KB) is left alone.
            self._flash_start_row.pack(fill="x", padx=14, pady=3, before=self._flash_info)
            self._boot_box.configure(text="Allow boot area writes (0x0-0x1FFF, the stock boot loader)")
            self._boot_box.pack(anchor="w", padx=14, pady=(4, 0), before=self._flash_info)
            self.allow_boot_var.set(False)
            self._eeprom_frame.pack(fill="x", pady=(8, 0))
        else:
            self._flash_start_row.pack(fill="x", padx=14, pady=3, before=self._flash_info)
            self.allow_boot_var.set(False)
        # (The WiCAN does only the engine ECU by itself, so its note is about that one.)
        if self.selected_elm() is not None or self.wireless_on and not self.tcu_picked():
            self._wl_note.configure(text=self._wireless_note())
            self._wl_note.pack(anchor="w", padx=14, pady=(2, 0), before=self._flash_info)
        self._update_flash_file_info()

    def _on_allow_boot(self):
        self._ask_allow_boot()
        self._update_flash_file_info()       # which checksums can be corrected depends on it

    def _ask_allow_boot(self):
        if not self.allow_boot_var.get() or not self._boot_area_ok():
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
        for text, value in self._read_areas():
            if text == self.read_area_var.get():
                return value
        return self._read_areas()[0][1]

    def go_to_read(self):
        """Used by the flash warning's "Go to Read"."""
        self._show("flasher")
        self.read_area_var.set(self._read_areas()[0][0]); self._on_read_area()
        self.read_out.focus_set()

    def _update_flash_file_info(self):
        self._gates_soon()
        path = self.flash_fw.get().strip()
        if not path:
            self._flash_info.configure(text=""); return
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError:
            self._flash_info.configure(text="Can't open that file.", text_color=theme.BAD_TEXT); return
        if self.tcu_picked():
            text, color = self._tcu_file_info(path, data)
            self._flash_info.configure(text=text, text_color=color); return
        if self.me7_picked():
            self._me7_file_info(path, data); return
        if not path.lower().endswith(".bin") or len(data) != checksums.IMAGE_SIZE:
            self._flash_info.configure(text=f"{len(data):,} bytes. (Checksums are checked for 2 MB P1 ME9.0 .bin files.)",
                                       text_color=("gray38", "gray60")); return
        res = checksums.check(data)
        if res["problem"]:
            self._flash_info.configure(text="⚠  " + res["problem"], text_color=("#9a6700", "#e5a50a"))
        elif res["ok"]:
            n = len(res["blocks"]) - res["unchecked"]
            self._flash_info.configure(text=f"✔  2 MB P1 ME9.0 file  •  checksums OK ({n} blocks)", text_color=theme.OK_TEXT)
        else:
            self._show_fix_info(data)

    def _me7_file_info(self, path, data):
        """The line under the Flash card's file, for a P2 / P80 engine ECU."""
        me7 = operations.me7
        grey, amber = ("gray38", "gray60"), ("#9a6700", "#e5a50a")
        if not path.lower().endswith(".bin"):
            self._flash_info.configure(text=f"{len(data):,} bytes. (Checksums are checked for .bin files.)",
                                       text_color=grey); return
        res = checksums_me7.check(data)
        fam = me7.family(data) or "unknown kind of"
        kind = f"{len(data) // 1024:,} KB {fam} software" + (
            f" ({me7.SPEEDS[fam] // 1000}k network)" if fam in me7.SPEEDS else "")
        if why := me7.image_problem(data) or res["problem"]:
            self._flash_info.configure(text="⚠  " + why, text_color=amber)
        elif fam in me7.SPEEDS and me7.SPEEDS[fam] != self.selected_baud():
            self._flash_info.configure(text=f"✖  {kind}: this car's network is {self.selected_baud() // 1000}k, so "
                                            "NoDiCE won't flash it.", text_color=theme.BAD_TEXT)
        elif res["ok"]:
            n = len(res["blocks"]) - res["unchecked"]
            self._flash_info.configure(text=f"✔  {kind}  •  checksums OK ({n} blocks)", text_color=theme.OK_TEXT)
        else:
            self._show_fix_info(data, kind)

    def _show_fix_info(self, data, kind="2 MB P1 ME9.0 file"):
        """The file's checksums are wrong: will a flash correct them?"""
        try:
            _image, fixed = self._cs.correct_for_flash(data, self._flash_regions())
        except ValueError as exc:
            self._flash_info.configure(text="✖  Wrong checksums that this flash can't correct: "
                                            + str(exc).split("\n")[0], text_color=theme.BAD_TEXT)
        else:
            self._flash_info.configure(text=f"✔  {kind}  •  {len(fixed)} wrong checksum block(s), "
                                            "corrected as it flashes. Your file isn't changed.",
                                       text_color=theme.OK_TEXT)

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
        tabs.pack(fill="both", expand=True, padx=14, pady=(14, 4))
        chip_row = ctk.CTkFrame(f, fg_color="transparent")       # above the tabs' box, on the right
        chip_row.place(relx=1.0, x=-20, y=3, anchor="ne")
        self.car_chip(chip_row, height=26)
        tabs.add("Parameters"); tabs.add("Graphs")
        self._build_params_tab(tabs.tab("Parameters"))
        self._build_plot_tab(tabs.tab("Graphs"))

        bottom = ctk.CTkFrame(f, fg_color="transparent")
        bottom.pack(fill="x", padx=18, pady=(0, 10), side="bottom", before=tabs)
        # Messages (was the Live Log tab): closed until you want it, and it
        # opens by itself when something goes wrong.
        self._msg_btn = ctk.CTkButton(bottom, text="▸  Messages", width=120, height=24, anchor="w",
                                      fg_color="transparent", hover_color=("gray80", "gray25"),
                                      text_color=("gray30", "gray70"), command=self._toggle_messages)
        self._msg_btn.pack(anchor="w")
        self._msg_frame = ctk.CTkFrame(bottom, fg_color="transparent")
        self._msg_grip = Grip(self._msg_frame, lambda: self.live_log.winfo_height(), self._set_msg_height,
                              lambda: self._set_msg_height(None, True))
        self._msg_grip.pack(fill="x")
        self.live_log = ctk.CTkTextbox(self._msg_frame, height=saved_height(self.settings, "logger") or self.MSG_HEIGHT,
                                       font=ctk.CTkFont(family="Consolas", size=12))
        self.live_log.pack(fill="x")
        self._msg_open = False
        ctrl = ctk.CTkFrame(bottom, fg_color="transparent"); ctrl.pack(fill="x", pady=(4, 0))
        self._msg_anchor = ctrl
        # Connect, Start/Stop and Save Log side by side (Space toggles logging,
        # for logging on the road).
        self._connect_btn = ctk.CTkButton(ctrl, text="Connect ECU", width=170, height=46,
                                           font=ctk.CTkFont(size=15),
                                           fg_color=theme.BLUE, hover_color=theme.BLUE_HOVER,
                                           command=self._toggle_connection)
        self._connect_btn.pack(side="left", padx=(0, 10))
        self._gate(self._connect_btn, "log")
        # Big label, with a small "Space bar" line under it on the button itself.
        from .twoline import TwoLineButton
        self._log_btn = TwoLineButton(ctrl, text="", subtext="Space bar", width=260, height=46,
                                      font=ctk.CTkFont(size=17, weight="bold"), command=self._toggle_logging)
        self._log_btn.pack(side="left")
        from .tooltip import Tooltip
        Tooltip(self._log_btn, "Space starts / stops logging (when you're not typing in a box)")
        self._save_log_btn = SplitButton(ctrl, "Save Log…", self._save_log,
                                         [("Save Log…", self._save_log), ("Discard log…", self._discard_log)],
                                         width=110, height=46, above=True)
        self._save_log_btn.pack(side="left", padx=10)
        self._saving_log = False
        info = ctk.CTkFrame(ctrl, fg_color="transparent"); info.pack(side="right", padx=6, fill="x", expand=True)
        self._log_status = ctk.CTkLabel(info, text="Disconnected • No log started", text_color=("gray40", "gray55"),
                                        anchor="e", justify="right")
        self._log_status.pack(anchor="e")
        wrap_to_width(self._log_status, info, 4)
        self._poll_info = ctk.CTkLabel(info, text="", text_color=("gray40", "gray55"), anchor="e")
        self._poll_info.pack(anchor="e")
        self._update_log_button()
        self.bind_all("<KeyPress-space>", self._on_space, add="+")

    def _search_box(self, parent):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        ctk.CTkLabel(row, text="Search", text_color=theme.MUTED).pack(side="left", padx=(2, 6))
        ctk.CTkEntry(row, textvariable=self._param_q, width=260).pack(side="left")
        second_button(row, "✕", lambda: self._param_q.set(""), width=28).pack(side="left", padx=4)
        return row

    def _build_params_tab(self, tab):
        # Row 1: search and file name on the left, Load and Save on the right.
        top = self._search_box(tab)
        top.pack(fill="x", pady=(4, 6))
        self._params_status = ctk.CTkLabel(top, text="No preset loaded", text_color=theme.MUTED)
        self._params_status.pack(side="left", padx=8)
        SplitButton(top, "Save", self._save_params, [("Save", self._save_params), ("Save As…", self._save_params_as)],
                    fg_color=theme.GREEN, hover_color=theme.GREEN_HOVER, width=70,
                    outside=self._logger_tabs.cget("fg_color")).pack(side="right")
        ctk.CTkButton(top, text="Load", width=76, height=30, command=self._load_params).pack(side="right", padx=8)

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

        # Row 2: what you do with the parameters. Rarely used ones are in More.
        act = ctk.CTkFrame(tab, fg_color="transparent"); act.pack(fill="x", pady=(0, 6))
        self._add_btn = menu_button(act, "Add", [], width=80)       # filled in by _apply_feature_gating()
        self._add_btn.pack(side="left")
        second_button(act, "Edit", self._edit_param, width=70).pack(side="left", padx=6)
        self._units_btn = second_button(act, "Units ▾", self._units_menu_btn, width=80)
        self._units_btn.pack(side="left")
        second_button(act, "Remove", self._remove_param, width=80, text_color=theme.BAD_TEXT).pack(side="left", padx=6)
        menu_button(act, "More", [
            ("Match to A2L…", self._match_to_a2l), None,
            ("Enable all", lambda: self._set_all(True)), ("Disable all", lambda: self._set_all(False)), None,
            ("Clear the whole list", self._clear_params)], width=80).pack(side="right")
        second_button(act, "Reset Min/Max", self._reset_minmax, width=120).pack(side="right", padx=6)

        ctk.CTkLabel(tab, height=18, text_color=theme.MUTED, font=ctk.CTkFont(size=12),
                     text="Double-click a row to edit it, right-click for units. Drag a column's edge to resize it, "
                          "double-click the edge to fit it.").pack(side="bottom", anchor="w", padx=4)
        tree_frame = ctk.CTkFrame(tab, corner_radius=8); tree_frame.pack(fill="both", expand=True, pady=(0, 4))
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
        remember_widths(self.tree, self.settings, "logger")
        self._fit_columns()
        self.tree.bind("<B1-Motion>", self._on_tree_drag, add="+")
        self.tree.bind("<ButtonRelease-1>", self._on_tree_drop, add="+")


    def _fit_columns(self):
        """Each column as wide as its heading and contents need (columns you
        resized yourself keep your width)."""
        fit_all(self.tree, dict(zip(theme.TREE_COLS, theme.TREE_WIDTHS)), self.settings, "logger",
                samples={"live": "-12345.678", "minmax": "-1234.56/12345.67"})

    def _build_plot_tab(self, tab):
        self._search_box(tab).pack(fill="x", pady=(4, 2))
        toolbar = ctk.CTkFrame(tab, fg_color="transparent"); toolbar.pack(fill="x", pady=(4, 6))
        ctk.CTkLabel(toolbar, text="Plots:", text_color=("gray30", "gray70")).pack(side="left", padx=(2, 6))
        second_button(toolbar, "−", lambda: self._set_plot_count(self._plot_count - 1), width=28, height=26).pack(side="left")
        self._plot_count_lbl = ctk.CTkLabel(toolbar, text="1", width=24, font=ctk.CTkFont(size=13, weight="bold"))
        self._plot_count_lbl.pack(side="left", padx=2)
        second_button(toolbar, "+", lambda: self._set_plot_count(self._plot_count + 1), width=28, height=26).pack(side="left")
        ctk.CTkLabel(toolbar, text="Window:", text_color=("gray30", "gray70")).pack(side="left", padx=(16, 4))
        self._plot_win = ctk.CTkOptionMenu(toolbar, values=theme.WINDOW_CHOICES, width=78, height=26,
                                           command=self._on_window_change)
        self._plot_win.set("30s"); self._plot_win.pack(side="left")
        self._pause_var = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(toolbar, text="Pause", variable=self._pause_var, width=70).pack(side="left", padx=(16, 4))
        second_button(toolbar, "Clear Traces", self._clear_traces, width=95, height=26).pack(side="left", padx=(8, 0))
        self._only_plotted_var = tk.BooleanVar(value=False)
        self._only_btn = second_button(toolbar, "Hide unselected", self._toggle_only_plotted, width=130, height=26)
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

    MSG_HEIGHT = 110

    def _set_msg_height(self, px, final):
        """The Messages box was dragged to a new height (None = back to normal)."""
        s = ctk.ScalingTracker.get_widget_scaling(self)
        if px is None:
            height = None
        else:
            most = self.frames["logger"].winfo_height() / s - 380      # leave the table some room
            height = round(max(50, min(px / s, max(most, self.MSG_HEIGHT))))
        self.live_log.configure(height=height or self.MSG_HEIGHT)
        if final:
            save_height(self.settings, "logger", height)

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
    def _log_box(self, parent):
        box = MessageBox(parent)
        box.pack(fill="both", expand=True)
        return box.text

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

    _STEP_LOGS = ("flasher", "dash")      # these list every step of a job, with its time

    def _log_for(self, which):
        """The Messages box for a job's `log` name."""
        return {"conn": self.conn_log, "dash": self.dash.log, "live": self.live_log,
                "pin": self.pin_log}.get(which, self.flasher_log)

    def _log(self, box, text):
        box.insert("end", text + "\n"); box.see("end")

    def _status(self, text):
        self.status_var.set(text)

    # -- worker plumbing ------------------------------------------------------
    def _post(self, kind, payload=None):
        self.events.put((kind, payload))

    def _run(self, fn, log="flasher", car=True, kind=None, wireless=False, need=None):
        """Run `fn` on a worker thread. Errors go to the Messages of the page
        that started it (`log` = "conn" | "flasher" | "dash" | "live" | "pin" | "dtc"). Returns False if
        it couldn't start. While Wireless is picked, that adapter is used;
        `wireless` = this is one of the wireless jobs' own (wireless.py, elm_ui.py).
        `need`: what the adapter has to be good for, if that isn't `kind` (limits.py)."""
        if self.busy:
            self._status("Busy -- wait for the current action to finish."); return False
        if self._update_starting():
            return False
        if self.selected_device() is None:
            self._status(f"No adapter selected (Connection page → {'Search' if self.wireless_on else 'Refresh'}).")
            return False
        if self._can_tab_connected():
            return False
        if car and not wireless and not self._platform_ok():
            return False
        if not wireless and self.selected_elm() is not None:
            if car and not self._adapter_allows(need or kind or "log"):
                return False
            return self._through_elm(fn, log, kind)
        if not wireless and self.wireless_on:
            return self._through_wican(fn, log, kind)
        if self._connected and not self.release_logger(self):
            # The Logger holds the adapter open; a second open fails instantly.
            return False
        if car and not wireless:
            fn = self._kline_first(fn, log)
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
        if self._job_log in self._STEP_LOGS:
            self._log(self._log_for(self._job_log), f"  (finished after {took})")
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
        where = "Messages"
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
        self.devices = operations.detect_adapters() + elm_link.usb_adapters()
        labels = self.settings.sort_labels("device", [d.label for d in self.devices])
        self._dev_om.configure(values=labels or [""])
        if labels:
            saved = self.settings.get("device")
            current = self.device_var.get()
            pick = current if current in labels else (saved if saved in labels else labels[0])
            self.device_var.set(pick); self._status(f"Found {len(self.devices)} adapter(s).")
        else:
            self.device_var.set(""); self._status("No wired adapter found. Plug it in, install its driver, then Refresh.")

    def _on_adapters(self):
        from .adapters_dialog import AdaptersDialog
        AdaptersDialog(self)

    def _on_detect(self):
        if self.wireless_on or self.selected_elm() is not None:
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
        platform = self.selected_platform()
        def work():
            res = operations.identify_car(device, pins, self._cb_status(), platform=platform)
            out = lambda t: self._post("log", ("conn", t))
            if res.get("lines"):          # platforms that format their own report (Ford S197)
                for line in res["lines"]:
                    out(line)
                self._post("identified", res)
                return
            if res.get("silent"):
                out("  " + res["silent"])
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
                       else "engine ECU at 0x7A answered (petrol engines of this platform have a Bosch ME7 there; "
                            "NoDiCE checks that before it reads or writes)"
                       if operations.me7.is_me7(res.get("platform")) else "engine ECU at 0x7A answered")
                out(f"  ECU:        {ecu}")
                parts = res.get("ecu_parts") or []
                out("  ECU part / software numbers: " + (", ".join(parts) if parts else "none found in the reply"))
                if res.get("ecu_text"):
                    out(f"  ECU text:   {res['ecu_text']}")
                out("  ECU reply (raw): " + hexs(res["ecu_raw"]))
            else:
                out(f"  ECU:        no answer at 0x7A -- {res.get('ecu_error')}")
                if "vin_raw" in res and operations.me7.is_me7(res.get("platform")):
                    out("  NoDiCE only knows the Bosch ME7 engine ECU on this platform, and that one answers at 0x7A. "
                        "This car may have another make of ECU: don't read or flash it with NoDiCE.")
            plat = res.get("platform")
            if res.get("baudrate"):
                out(f"  Network:    {res['baudrate'] // 1000}k (found by listening)")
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
            if res.get("hint"):
                out("  " + res["hint"])
            self._post("identified", res)
        # car=False: works whatever platform is selected (that's what it's for).
        if self._run(work, log="conn", car=False):
            self._log(self.conn_log, f"Identify via {device.name} (read-only: listens first, then asks the central module and engine ECU) ...")

    def _on_identified(self, res):
        if res.get("silent"):
            self._status("Nothing heard from the car. Is the ignition ON? Nothing was asked."); return
        plat = res.get("platform")
        car = res.get("car") or {}
        what = " ".join(x for x in (str(car.get("year") or ""), car.get("model") or "") if x).strip()
        if plat and self.auto_platform_var.get() and plat in platforms.PLATFORMS:
            if self.baud_var.get().isdigit() and self.selected_baud() != res.get("baudrate", self.selected_baud()):
                self.baud_var.set("")               # the speed that was picked isn't this car's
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
        if self.wireless_on and self.selected_elm() is None:
            self._wireless_wake(); return
        d, p = self.selected_device(), self.selected_pins()
        self._run(lambda: operations.wakeup(d, p, self._cb_status()),
                  log="dash" if self._page == "dash" else "flasher")

    def _on_wait_for_power_up(self):
        """For an ECU whose software crashes, so that Flash gets no answer."""
        if platforms.protocol(self.selected_platform()) == "subaru" and not self.tcu_picked():
            self._on_subaru_recover(); return
        if self.selected_platform() != platforms.DEFAULT or self.tcu_picked():
            self._status("Wait for power-up works on the P1 Bosch ME9.0 engine "
                         "ECU and the Subaru WRX only."); return
        if self.wireless_on and self.selected_elm() is None and not self.wican_does_it():
            self._status("Not started: set CAN pins and speed on the Connection page back to the P1's first."); return
        if not messagebox.askokcancel(
                "Wait for power-up", parent=self,
                message="Use this when a flash finished but the engine ECU doesn't answer any more. It catches the ECU's "
                        "bootloader in the short moment before the software starts. It writes nothing.\n\n"
                        "1. Switch the ECU's power off: key off for a minute, or its fuse out, or the bench supply off. "
                        "Leave the adapter powered.\n"
                        "2. Press OK.\n"
                        "3. Switch the ECU's power on.\n\n"
                        "If it isn't caught, switch the power off and on again while NoDiCE keeps trying. Once it is, "
                        "leave the power on and flash a good file.\n\n"
                        "In the car, the dash goes dark or shows warning lights until that flash has finished.\n\n"
                        + self._catch_speed() + "This hasn't been tried on a real ECU yet."):
            return
        d, p, ecu = self.selected_device(), self.selected_pins(), self.selected_ecu()
        if self.wican_does_it():
            self._wireless_run(self._wireless_catch, "flasher", card=False)
            return
        def work():
            operations.last_traffic_log = None
            try:
                operations.wait_for_power_up(d, ecu, p, self._cb_status(), self.stop_flag.is_set)
            finally:
                self._note_traffic_log()
        self._run(work)

    def _on_subaru_recover(self):
        """WRX recovery: catch the ECU at power-up (stage-1 handshake), then
        flash the chosen file. Use when a flash was interrupted and the ECU no
        longer answers."""
        if not self._adapter_allows("flash"):
            return
        d, p, ecu = self.selected_device(), self.selected_pins(), self.selected_ecu()
        fw = self.flash_fw.get().strip()
        if not fw:
            self._status("Choose the firmware file to flash (Flasher page) first."); return
        allow_boot = bool(self.allow_boot_var.get())
        if not messagebox.askokcancel(
                "Recover the WRX ECU", parent=self,
                message="Use this if a flash was interrupted and the ECU no longer answers. "
                        "The ECU can be left jumping into a half-written program and hanging; "
                        "the only way back is to catch it in the brief moment it powers up.\n\n"
                        f"It will then flash the chosen file:\n{os.path.basename(fw)}\n\n"
                        "1. Switch the ECU's power off (key off for a minute, or pull its fuse, "
                        "or the bench supply off). Leave the adapter powered.\n"
                        "2. Press OK.\n"
                        "3. Switch the ECU's power on.\n\n"
                        "If it isn't caught, switch the power off and on again while NoDiCE keeps "
                        "trying. The dash stays dark until the flash has finished.\n\n"
                        "This hasn't been tried on a real car yet. Proceed?"):
            return
        def work():
            inc = self._cb_progress(0x100000)        # WRX flash is 1 MB
            operations.last_traffic_log = None
            try:
                operations.flash_firmware(
                    d, ecu, fw, None, pins=p, on_status=self._cb_status(),
                    on_state=self._cb_state(), on_progress=inc,
                    should_stop=self._should_stop_or_pause,
                    platform=self.selected_platform(),
                    allow_boot=allow_boot, recover=True)
            finally:
                self._note_traffic_log()
        self._run(work)

    def _on_read_eeprom(self):
        """Read the external EEPROM (immobiliser/VIN/adaptation) and save it."""
        if platforms.protocol(self.selected_platform()) != "subaru":
            self._status("EEPROM read is for the Subaru platform only."); return
        if not self._adapter_allows("read"):
            return
        out = self.eeprom_file.get().strip()
        if not out:
            self._status("Choose where to save the EEPROM (the 'EEPROM file' box) first."); return
        d, p = self.selected_device(), self.selected_pins()
        plat = self.selected_platform()
        def work():
            operations.last_traffic_log = None
            try:
                operations.read_eeprom(d, plat, None, out, pins=p,
                                       on_status=self._cb_status(),
                                       should_stop=self.stop_flag.is_set)
                self._cb_status()(f"EEPROM saved to {os.path.basename(out)}.")
            finally:
                self._note_traffic_log()
        self._run(work)

    def _on_write_eeprom(self):
        """Write an EEPROM image back to the connected ECU (writes)."""
        if platforms.protocol(self.selected_platform()) != "subaru":
            self._status("EEPROM write is for the Subaru platform only."); return
        if not self._adapter_allows("flash"):
            return
        src = self.eeprom_file.get().strip()
        if not src:
            self._status("Choose the EEPROM file to write (the 'EEPROM file' box) first."); return
        backup = filedialog.asksaveasfilename(
            parent=self, title="Save this ECU's current EEPROM first (recommended)",
            defaultextension=".bin", filetypes=[("Binary", "*.bin")])
        if not messagebox.askokcancel(
                "Write EEPROM", parent=self, icon="warning",
                message=("This writes the EEPROM file to the connected ECU's external EEPROM "
                         "(immobiliser / VIN / adaptation). Every byte is read back and checked.\n\n"
                         f"File:\n{os.path.basename(src)}\n\n"
                         + (f"The ECU's current EEPROM will be saved first to:\n{os.path.basename(backup)}\n\n"
                            if backup else "No backup of the ECU's current EEPROM will be saved.\n\n")
                         + "Use a spare/donor ECU. This hasn't been tried on a real car yet. Proceed?")):
            return
        d, p = self.selected_device(), self.selected_pins()
        plat = self.selected_platform()
        def work():
            operations.last_traffic_log = None
            try:
                operations.write_eeprom(d, plat, None, src, out_backup_path=backup or None,
                                        pins=p, on_status=self._cb_status())
            finally:
                self._note_traffic_log()
        self._run(work)

    def _on_clone(self):
        """Clone a good ECU onto the connected spare: flash + EEPROM (writes)."""
        if platforms.protocol(self.selected_platform()) != "subaru":
            self._status("Cloning is for the Subaru platform only."); return
        if not self._adapter_allows("flash"):
            return
        fw = self.flash_fw.get().strip()
        eep = self.eeprom_file.get().strip()
        if not fw or not eep:
            self._status("Pick the flash file (Flash box) and the EEPROM file, both read "
                         "from the good ECU, first."); return
        allow_boot = bool(self.allow_boot_var.get())
        eep_backup = filedialog.asksaveasfilename(
            parent=self, title="Save the spare's current EEPROM first (recommended)",
            defaultextension=".bin", filetypes=[("Binary", "*.bin")])
        if not messagebox.askokcancel(
                "Clone onto the spare ECU", parent=self, icon="warning",
                message=("This writes BOTH the flash and the EEPROM, read from the good ECU, onto "
                         "the connected spare, so the spare becomes a clone.\n\n"
                         f"Flash:  {os.path.basename(fw)}\n"
                         f"EEPROM: {os.path.basename(eep)}\n\n"
                         + (f"The spare's current EEPROM is saved first to:\n{os.path.basename(eep_backup)}\n\n"
                            if eep_backup else "No backup of the spare's current EEPROM will be saved.\n\n")
                         + "The spare's boot area is left untouched unless 'Allow boot area writes' is on.\n\n"
                         "This hasn't been tried on a real car yet. Proceed?")):
            return
        d, p = self.selected_device(), self.selected_pins()
        plat = self.selected_platform()
        def work():
            inc = self._cb_progress(0x100000)        # WRX flash is 1 MB
            operations.last_traffic_log = None
            try:
                operations.clone_ecu(d, plat, None, fw, eep,
                                     eeprom_backup_path=eep_backup or None,
                                     pins=p, on_state=self._cb_state(),
                                     on_status=self._cb_status(), on_progress=inc,
                                     should_stop=self._should_stop_or_pause,
                                     allow_boot=allow_boot)
            finally:
                self._note_traffic_log()
        self._run(work)

    def _on_set_clock(self):
        d, p = self.selected_device(), self.selected_pins()
        def work():
            operations.last_traffic_log = None
            try:
                operations.set_clock(d, p, self._cb_status())
            finally:
                self._note_traffic_log()
        self._run(work, log="dash", need="body")

    def _on_find_body_bus(self):
        d, p = self.selected_device(), self.selected_pins()
        def work():
            operations.last_traffic_log = None
            try:
                operations.find_body_bus(d, p, self._cb_status())
            finally:
                self._note_traffic_log()
        self._run(work, log="dash", need="body")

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
        self._run(work, log="dash", need="body")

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
        self._run(work, log="dash", need="body")

    def _on_test(self):
        if self.selected_elm() is not None:
            self._elm_test(); return
        d, p = self.selected_device(), self.selected_pins()
        def work():
            res = operations.test_connection(d, p, self._cb_status())
            if res.get("ok"):
                self._post("log", ("conn", "  Test OK. Reply: " + " ".join(f"{b:02X}" for b in res["vin_raw"])))
            else:
                self._post("log", ("conn", f"  Test failed: {res.get('error')}"))
                self._post("log", ("conn", "  (If nothing replies, try the other CAN pins under Advanced.)"))
        if self._run(work, log="conn"):
            self._log(self.conn_log, f"Testing the connection via {d.name} ...")

    def _not_built_here(self):
        """Platforms whose Read/Flash aren't built yet (Ford S197 step 1) say so
        plainly instead of trying, before anything is sent to the car."""
        if platforms.protocol(self.selected_platform()) != "ford":
            return False
        from ..platforms import ford_s197
        messagebox.showinfo("Not built yet", parent=self, message=ford_s197.NOT_BUILT_TEXT)
        self._status("Not built yet for this platform -- nothing was sent to the car.")
        return True

    def _loader_ok(self, sbl=None):
        """False (and says why) when the loader isn't one for the selected platform's ECU."""
        try:
            why = operations.loader_problem(self.selected_platform(), self.selected_ecu(), sbl, self._fast_loader())
        except (ValueError, OSError) as exc:
            why = f"The bootloader file under Advanced can't be used: {exc}"
        if why:
            messagebox.showwarning("Wrong bootloader for this ECU", parent=self, message=why)
            self._status("Not started -- see the message.")
        return not why

    def _on_read(self):
        if self._not_built_here() or not self._adapter_allows("read"):
            return
        d, p, ecu = self.selected_device(), self.selected_pins(), self.selected_ecu()
        out = self.read_out.get().strip()
        if not out:
            self._status("Choose where to save the read (Save to)."); return
        if self.tcu_picked():
            self._tcu_read(d, p, out); return
        if not self._loader_ok(self.read_sbl.get().strip() or None):
            return
        area = self._read_area()
        if area == "eeprom":
            self._read_eeprom(d, p, ecu, out); return
        image_size = None
        if area == "whole":
            regions, image_size = (operations.whole_flash(self.selected_platform(), ecu)
                                   or (list(p1.ME9_FLASH_REGIONS), p1.ME9_FULL_IMAGE_SIZE))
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
        if self.wican_does_it():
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
                                                platform=self.selected_platform(),
                                                security=self._security_inputs())
                self._post("log", ("flasher", f"  Read {n} bytes -> {out}"))
            finally:
                self._note_traffic_log()
        if not self._read_time_ok(total, fast=fast):
            self._status("Read not started."); return
        if not self._battery_ok_to_start("read"):
            self._status("Read not started."); return
        self._run(work, kind="read")

    def _read_eeprom(self, d, p, ecu, out):
        """P1 ME9.0 EEPROM (a separate 1 KB chip) into its own file. Read-only."""
        if not self._fast_loader():
            messagebox.showinfo(
                "EEPROM needs the fast loader", parent=self,
                message="Volvo's loader can't read the EEPROM (it is a separate chip next to the "
                        "main flash). Set Loader to \"NoDiCE fast (experimental)\" and try again.")
            self._status("EEPROM read not started -- choose the NoDiCE fast loader."); return
        total = fast_ops.fl.EE_SIZE
        def work():
            inc = self._cb_progress(total)
            operations.last_traffic_log = None
            try:
                n = fast_ops.fast_read_eeprom(d, ecu, out, pins=p, on_status=self._cb_status(),
                                              on_progress=inc, should_stop=self._should_stop_or_pause)
                self._post("log", ("flasher", f"  Read {n} bytes of EEPROM data -> {out}"))
            finally:
                self._note_traffic_log()
        if not self._battery_ok_to_start("read"):
            self._status("Read not started."); return
        self._run(work, kind="read")

    def _on_flash(self):
        if self._not_built_here() or not self._adapter_allows("flash") or not self._boot_area_ok():
            return
        d, p, ecu = self.selected_device(), self.selected_pins(), self.selected_ecu()
        fw = self.flash_fw.get().strip()
        if not fw:
            self._status("Choose a firmware file (Flasher page)."); return
        sbl = self.flash_sbl.get().strip() or None
        try:
            base = int(self.flash_base.get(), 0)
        except ValueError:
            self._status("Base address must be a number (e.g. 0x0)."); return
        if self.tcu_picked():
            if not self._slow_flash_ok(elm_test.TCU_BYTES):
                return
            self._tcu_flash(d, p, fw, sbl, base); return
        if not self._loader_ok(sbl):
            return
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
        by_itself = self.wican_does_it()
        if self._fast_loader():
            if not self._slow_flash_ok(elm_test.FLASH_BYTES):
                return
            if by_itself:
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
            plan = operations.flash_plan(ecu, fw, base, sbl, start, self.selected_platform())
            why = plan.get("me7") and operations.me7.speed_problem(plan["chunks"], self.selected_baud())
            if why:
                raise ValueError(why)
        except (ValueError, OSError) as exc:
            messagebox.showwarning("Can't flash this file", parent=self, message=str(exc))
            self._status("Flash not started -- see the message."); return
        if why := self._plan_why_not(plan):
            self._say_why_not("flash", why); return
        if not self._slow_flash_ok(plan["bytes"]):
            return
        cs, fixed, image = plan.get("checksum"), [], None
        if cs is not None and not cs["ok"]:
            # Wrong checksums: flash a corrected copy, your file stays as it is.
            with open(fw, "rb") as fh:
                got = self._fix_checksums(fh.read(), plan["regions"])
            if got is None:
                return
            image, fixed = got
        by_itself = by_itself and plan["me9"]       # with another bootloader, NoDiCE does it through the WiCAN
        backup = None
        regions = ", ".join(f"0x{a:X}-0x{b - 1:X}" for a, b in plan["regions"])
        warn = ("\n\nThe bootloader ERASES these areas first. If the flash stops part-way, "
                "the ECU won't start until a flash finishes (the boot area isn't touched, so you can "
                "simply try again)." if plan["me9"] or plan.get("me7") else "")
        if plan.get("me7"):
            warn += ("\n\nNoDiCE has NEVER flashed this kind of ECU, on any car. Read and save the whole flash first, and "
                     "have a second ECU or a way to recover this one.")
        if plan.get("expect_refusal"):
            warn += ("\n\nHeads up: the stock P1 ME9.0 bootloader only erases at 0x020000 or 0x1E0000, "
                     f"so it will most likely refuse 0x{start:X}. If it does, NoDiCE stops and tells you; "
                     "nothing is erased.")
        if not messagebox.askyesno("Confirm flash", parent=self, message=(
                f"This WRITES firmware to ECU 0x{ecu:02X}.\n\n"
                f"File: {os.path.basename(fw)}\n"
                f"Writes: {regions} (0x{plan['bytes']:X} bytes)\n"
                + ((self._fixed_text(fixed) if fixed else
                    f"Checksums: {len(cs['blocks']) - cs['unchecked']} blocks OK"
                    + (f" ({cs['unchecked']} over unread areas not checked; flashing doesn't touch those)"
                       if cs['unchecked'] else "") + "\n") if cs else "")
                + f"{warn}"
                + (self.WIRELESS_FLASH_TEXT if by_itself else
                   (self.STAY_CLOSE_TEXT if self.wireless_on else "") + "\n\nNot yet tested on your car. Proceed?"))):
            self._status("Flash cancelled."); return
        copy = None
        if image is not None:
            copy = self._corrected_copy(image, fw)
            if copy is None:
                return
            again = operations.flash_plan(ecu, copy.path, base, sbl, start, self.selected_platform())
            if not (again["checksum"] or {}).get("ok") or again["regions"] != plan["regions"]:
                copy.remove()
                self._status("Flash not started: the corrected copy didn't check out."); return
            plan = again                 # what gets written is the corrected copy
        if by_itself:
            if copy:
                copy.remove()            # the plan already holds its bytes
            self._wireless_stock_flash(plan, fixed); return
        source = copy.path if copy else fw
        def work():
            inc = self._cb_progress(plan["bytes"])
            operations.last_traffic_log = None
            self._post_fixed(fixed)
            try:
                res = operations.flash_firmware(d, ecu, source, backup, base_address=base, pins=p, sbl_path=sbl,
                                                start=start, on_status=self._cb_status(),
                                                on_state=self._cb_state(),
                                                on_progress=inc, should_stop=self._should_stop_or_pause,
                                                pause_point=self._flash_pause_point,
                                                platform=self.selected_platform(),
                                                security=self._security_inputs(),
                                                on_address=self._cb_address(),
                                                loader_variant=self._p3_loader_variant(),
                                                allow_boot=bool(self.allow_boot_var.get()))
                self._post("log", ("flasher", f"  Flash finished: wrote 0x{res.get('bytes', 0):X} bytes"
                                              + (f", backup in {res['backup']}" if res.get("backup") else "")))
            finally:
                if copy is not None:
                    copy.remove()
                self._note_traffic_log()
        ready = self._battery_ok_to_start("flash")
        if not ready:
            self._status("Flash not started.")
        if not (ready and self._run(work, kind="flash")) and copy is not None:
            copy.remove()

    def _corrected_copy(self, image, fw):
        """The corrected image as a temporary file (caller removes it), or None."""
        try:
            return checksums.CorrectedCopy(image, fw)
        except OSError as exc:
            messagebox.showwarning("Can't make the corrected copy", parent=self, message=(
                f"NoDiCE couldn't save the corrected copy to flash from:\n{exc}\n\nNothing was sent to the car."))
            self._status("Flash not started -- see the message.")
            return None

    def _on_compare(self):
        if not self._adapter_allows("read"):
            return
        d, p, ecu = self.selected_device(), self.selected_pins(), self.selected_ecu()
        if not self._loader_ok():
            return
        fw = self.flash_fw.get().strip()
        if not fw:
            self._status("Choose a firmware file (Flasher page)."); return
        if self.wican_does_it():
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
        fixed = []
        if compare_only:
            # Compare with what a flash would write: the corrected version, if it can be made.
            try:
                image, fixed = checksums.correct_for_flash(image, fast_ops.NORMAL_AREA)
            except ValueError:
                pass
        else:
            got = self._fix_checksums(image, (fast_ops.FULL,) if allow_boot else fast_ops.NORMAL_AREA)
            if got is None:
                return
            image, fixed = got
            if not messagebox.askyesno("Confirm fast flash", parent=self, message=(
                    f"This WRITES to ECU 0x{ecu:02X} with NoDiCE's own fast loader.\n\n"
                    f"File: {os.path.basename(fw)}\n" + self._fixed_text(fixed) + "\n"
                    "NoDiCE first compares every flash block with the file, then erases and rewrites "
                    "only the blocks that differ (and the block holding the 'software valid' marker, last). "
                    + ("Boot area writes are ALLOWED for this flash.\n\n" if allow_boot else
                       "The boot area and the 0x90000 block are never touched.\n\n")
                    + "If the flash stops part-way, the ECU waits in its bootloader: just flash again.\n\n"
                    + (self.STAY_CLOSE_TEXT.strip() + "\n\n" if self.wireless_on else "") +
                    "Proven on a real P1 ME9.0, over a MongoosePro: reading, Compare, and flashing the blocks that "
                    "changed.\nNot proven yet: rewriting the whole program, boot area writes, recovering from a flash "
                    "that was cut short, and flashing over a wireless adapter.\n\nProceed?")):
                self._status("Flash cancelled."); return
        copy = None
        if fixed:
            copy = self._corrected_copy(image, fw)
            if copy is None:
                return
        source = copy.path if copy else fw
        def work():
            if compare_only and fixed:
                self._post("log", ("flasher", f"  {len(fixed)} checksum block(s) in this file are wrong: comparing "
                                              "with the corrected version, as a flash would write it."))
            elif fixed:
                self._post_fixed(fixed)
            bar = {"inc": lambda n: None}
            def planned(total):
                bar["inc"] = self._cb_progress(total)
            operations.last_traffic_log = None
            try:
                res = fast_ops.fast_flash(d, ecu, source, pins=p, allow_boot=allow_boot,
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
                if copy is not None:
                    copy.remove()
                self._note_traffic_log()
        kind = "read" if compare_only else "flash"
        ready = self._battery_ok_to_start(kind)
        if not ready:
            self._status("Not started.")
        started = ready and self._run(work, kind=kind)
        if not started and copy is not None:
            copy.remove()
        if started and allow_boot:
            self.allow_boot_var.set(False)      # boot writes are allowed for one flash only
            self._update_flash_file_info()

    # -- battery voltage -----------------------------------------------------------
    def _on_device_for_vbatt(self):
        d = self.selected_device()
        self._vbatt_dll = d.function_library if d is not None else None
        if hasattr(self, "vbatt"):
            self.vbatt.poke()

    def _on_vbatt(self, volts):
        z = vbatt.zone(volts)
        from .vbatt_dialog import ZONE_COLORS, fmt
        self._vbatt_btn.configure(text=fmt(volts) if volts is not None else "-- V",
                                  text_color=ZONE_COLORS[z])
        # Over Wireless (and an ELM327-type adapter) the popup shows the job's own reading; there's no other then.
        if self._vbatt_dialog is not None and (volts is not None or not self.wireless_on and self.selected_elm() is None):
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

    def _read_time_ok(self, nbytes, fast=False, took=None):
        """Before every read: say it's long (with a measured time where we have one,
        or `took`) and strongly recommend a battery charger."""
        plat = self.selected_platform()
        mins = None if fast else platforms.estimate_read_minutes(plat, nbytes)
        if took:
            pass
        elif self.selected_elm() is not None:
            took = self._elm_read_time(nbytes, fast)
        elif fast:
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
            self._post("log", (self._job_log, f"  CAN traffic saved to {operations.last_traffic_log} "
                                          "(Settings → CAN traffic logs)"))

    # -- Flash start address ----------------------------------------------------
    def _refresh_start_choices(self):
        sbl = self.flash_sbl.get().strip() or None
        self._flash_start_choices = operations.start_choices(self.selected_ecu(), sbl, self.selected_platform())
        if not self.tcu_picked() and not self.me7_picked():       # those are always flashed whole
            self._flash_start_choices.append((p1.CUSTOM_LABEL, "custom"))
        builtin = self._flash_start_choices[0][1] == 0x020000
        self._flasher_sub.configure(text=f"Read a backup, then flash.  ECU 0x{self.selected_ecu():02X}  •  "
                                         + ("built-in P1 ME9.0 bootloader" if builtin and not sbl else
                                            "built-in ME7 bootloader (never tried on a car)"
                                            if self.me7_picked() and not sbl else
                                            "the TCU's own bootloader" if self.tcu_picked() and not sbl else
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

    def _subaru_add_standard(self):
        """Subaru: add the standard SSM logger channels (work on any software)."""
        if self._params_locked():
            return
        from ..platforms import subaru
        have = {(p.addr, p.size) for p in self.params}
        new = [p for p in subaru.standard_parameters() if (p.addr, p.size) not in have]
        self.params.extend(new)
        self._refill_tree()
        self._status(f"Added {len(new)} standard Subaru SSM channel(s). Never tested on a car yet.")

    def _subaru_add_extended(self):
        """Subaru: add extended RAM channels (need the read-addresses patch a
        tuned ROM carries). Added switched off."""
        if self._params_locked():
            return
        from ..platforms import subaru
        have = {(p.addr, p.size) for p in self.params}
        new = [p for p in subaru.extended_parameters() if (p.addr, p.size) not in have]
        self.params.extend(new)
        self._refill_tree()
        self._status(f"Added {len(new)} extended Subaru channel(s), switched off. When logging starts NoDiCE "
                     "turns them on only if the ROM carries the read-addresses patch (most Tactrix/COBB/"
                     "RomRaider tunes do) AND its code matches the traced AE5L600L labels; otherwise it leaves "
                     "them off and says why.")

    def _haldex_add(self):
        """P1: add the passive Haldex (AWD) channels (listen-only)."""
        if self._params_locked():
            return
        from ..platforms import haldex_p1
        have = {p.name for p in self.params}
        new = [p for p in haldex_p1.log_parameters() if p.name not in have]
        self.params.extend(new)
        self._refill_tree()
        self._status(f"Added {len(new)} Haldex channel(s). Listen only: nothing is sent to the car. Never tested, "
                     "and the ones switched off are raw or estimated values.")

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
        path = self._ask_open("ecu", filetypes=[(presets.PRESET_LABEL, f"*{presets.PRESET_EXT} *.ecu *.csv"),
                                                ("All files", "*.*")])
        if not path:
            return
        try:
            self.params, graphs = presets.load(path)
        except Exception as exc:
            self._status(f"Could not load {os.path.basename(path)}: {exc}"); return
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
        self._apply_graphs(graphs)   # restore the saved Graphs setup, if any
        self._fit_columns()
        self._mark_logger_saved()
        if changed:
            self._saved_sig = None       # fixed/removed rows: ask to save on close

    A2L_KEEP = ("manual",)    # typed in yourself: no A2L label to follow

    def _check_against_a2l(self, notes=()):
        """Make every label follow the A2L's Size / Signed / Factor / Offset /
        Bitmask / Unit, except properties you changed by hand (Edit). Gordon:
        always use the A2L unless I changed it (an old file had misopl1_w as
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
                                message="\n\n".join(notes) + "\n\nSave to keep these changes.")
        return diffs

    def _save_params(self):
        """Save over the loaded preset. A file of the older type is left as it
        is: it's saved as a new preset instead."""
        if not presets.is_preset_name(self.ecu_path):
            return self._save_params_as()
        self._write_preset(self.ecu_path)

    def _save_params_as(self):
        path = self._ask_save("ecu", initialfile=presets.new_name_for(self.ecu_path or "Log setup"),
                              defaultextension=presets.PRESET_EXT,
                              filetypes=[(presets.PRESET_LABEL, f"*{presets.PRESET_EXT}")])
        if not path:
            return
        if not presets.is_preset_name(path):         # another ending was typed: don't write over that file
            path += presets.PRESET_EXT
            if os.path.exists(path) and not messagebox.askyesno(
                    "File exists", parent=self,
                    message=f"“{os.path.basename(path)}” already exists.\nDo you want to save over it?"):
                return
        self._write_preset(path)

    def _write_preset(self, path):
        try:
            presets.save(path, self.params, self._plot_layout())
        except OSError as exc:
            messagebox.showerror("Not saved", parent=self, message=f"Couldn't save the preset:\n{exc}")
            return
        self.ecu_path = path
        self._mark_logger_saved()
        self._params_status.configure(text=os.path.basename(path)); self._status("Saved.")

    def _clear_params(self):
        if self._params_locked():
            return
        if self.params and not messagebox.askyesno(
                "Clear the whole list?", parent=self, default="no",
                message=f"This takes all {len(self.params)} parameter(s) off the list. Your saved file isn't changed."):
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
            self._fit_columns()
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
        self._status(f"{prm.name} now shown in {prm.shown_unit or 'its own unit'}. Save to keep it.")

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
        "edited"), keep their address. With auto=True (after loading a preset)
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
        self._status(text + ". Save to keep it.")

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
            slot.grid_forget()
        box = self._plots_container
        box.grid_columnconfigure(0, weight=1)
        for i, slot in enumerate(self._plot_slots):
            shown = i < self._plot_count
            box.grid_rowconfigure(i, weight=1 if shown else 0, uniform="plots" if shown else "")   # equal heights
            if shown:
                slot.grid(row=i, column=0, sticky="nsew", pady=(0 if i == 0 else 4, 0))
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
        """A stable snapshot of everything a preset save would persist: the
        parameter list and the live-plot layout. Compared at close time to
        decide whether to offer to save."""
        params = [
            (p.name, p.addr, p.size, p.data_type, p.bitmask, p.unit,
             p.is_signed, p.is_inverse, p.factor, p.offset, p.description,
             bool(p.enabled), p.source_addr, p.match, p.display_unit)
            for p in self.params
        ]
        graphs = self._plot_layout()
        try:
            return json.dumps({"params": params, "graphs": graphs}, sort_keys=True, default=str)
        except TypeError:
            return repr((params, graphs))

    def _mark_logger_saved(self):
        """Call after load / save / clear: the current state is now the
        baseline, so closing won't prompt until something changes again."""
        self._saved_sig = self._logger_signature()

    def _logger_dirty(self):
        return getattr(self, "_saved_sig", None) != self._logger_signature()

    # -- the Graphs setup, saved inside the preset ------------------------------
    def _plot_layout(self):
        """The Graphs tab setup: how many plots, which parameters are plotted
        on which axis (per plot), the manual axis ranges, the window length, and
        the Hide-unselected state. Saved inside the preset (Gordon: one file)."""
        try:
            return {
                "count": self._plot_count,
                "hide_unselected": bool(self._only_plotted_var.get()),
                "window": self._plot_win.get(),
                "plots": [slot.get_config() for slot in self._plot_slots],
            }
        except Exception:  # noqa: BLE001 - never block saving the parameters
            return None

    def _apply_graphs(self, cfg):
        """Restore the Graphs setup saved in a preset."""
        if not isinstance(cfg, dict):
            return
        plots = cfg.get("plots") or []
        for i, slot in enumerate(self._plot_slots):
            slot.apply_config(plots[i] if i < len(plots) else {})
        self._set_plot_count(presets.plot_count(cfg, theme.MAX_PLOTS))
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
                                 fg_color=theme.BLUE if on else theme.SECOND["fg_color"],
                                 text_color="white" if on else theme.SECOND["text_color"])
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
        self._connect_btn.configure(text="Connect ECU", fg_color=theme.BLUE)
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
        device = self.selected_device()
        if device is None:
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
        if self._update_starting() or self._can_tab_connected():
            return
        if not self._platform_ok():
            return
        # The WiCAN polls the ECU's memory by itself. Channels that are heard on
        # the bus (Haldex), the TCU's values and other ECUs go through it like a wired adapter.
        by_itself = self.wican_does_it() and not any(p.enabled and p.kind != "mem" for p in self.params)
        if self.wireless_on or self.selected_elm() is not None:
            self._wireless_check(lambda: self._connect_logger(device, by_itself), "live"); return
        self._count_use()
        self._connect_logger(device)

    def _connect_logger(self, device, by_itself=False):
        """Start the Logger over this adapter. `by_itself`: with the WiCAN's own script."""
        self._logger_stop.clear()
        self._connected = True
        self._plot_start = time.time()
        self._plot_history = {}
        self._sync_plots()
        self._connect_btn.configure(text="Disconnect ECU", fg_color="#8b0000")
        if by_itself:
            session = self._wireless_logger_session(device)
        else:
            session = operations.logger_session(device, self.params, self.selected_pins(),
                                                platform=self.selected_platform(),
                                                on_status=lambda m: self._post("loggerstatus", m),
                                                security=self._security_inputs())
        self._logger_session = session
        self._rate = {"t": time.time(), "polls": 0, "hz": None}
        kline = self._kline_first(lambda: None, "live")
        def work():
            try:
                kline()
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
        self._log(self.live_log, f"Connecting via {device.name} ...")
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
            self._log_btn.configure(text="Stop Logging", fg_color=theme.RED, hover_color=theme.RED_HOVER)
        else:
            self._log_btn.configure(text="Start Logging", fg_color=theme.GREEN, hover_color=theme.GREEN_HOVER)

    def _param_problem(self):
        """A plain message if an enabled parameter can't be logged, else None."""
        enabled = [p for p in self.params if p.enabled]
        kinds = {getattr(p, "kind", "mem") for p in enabled}
        if "can" in kinds and len(kinds) > 1:
            return ("Can't connect: the Haldex (AWD) channels are logged passively on their own. "
                    "Disable the other parameters, or disable the Haldex channels, and connect again.")
        if "tcu" in kinds and len(kinds) > 1:
            return ("Can't connect: the transmission (TCU) channels are logged on their own. "
                    "Disable the other parameters, or disable the TCU channels, and connect again.")
        bad = []
        for p in self.params:
            if not p.enabled:
                continue
            if getattr(p, "kind", "mem") != "mem":
                # Haldex channels (addr = a 29-bit frame id) and TCU ones (addr =
                # a value's id): not RAM, so the RAM-address limits don't apply.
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
        self._save_log_btn.set_main(state="disabled", text="Saving…")
        self._log_status.configure(text=f"Saving {os.path.basename(path)}…")

        def work():
            try:
                merge_csv_files(sessions, path)
                self._post("log_saved", {"path": path, "sessions": sessions})
            except Exception as exc:  # noqa: BLE001 - shown to the user
                self._post("log_saved", {"path": path, "error": str(exc)})
        threading.Thread(target=work, daemon=True).start()

    def _discard_log(self):
        """Throw away what was recorded since the last Save Log (asks first)."""
        if self._saving_log:
            self._status("Still saving the last log: one moment."); return
        if self._recording:
            messagebox.showwarning("Still recording", parent=self, message="Stop logging before discarding the log.")
            return
        sessions = [f for f in self._log_temp_files if os.path.exists(f)]
        if not sessions:
            messagebox.showinfo("No data", parent=self, message="There's no unsaved log to discard.")
            return
        n = len(sessions)
        if not messagebox.askyesno("Discard this log?", parent=self, icon="warning", default="no", message=(
                f"This deletes {'the recording' if n == 1 else f'all {n} recordings'} you haven't saved yet. "
                "It can't be undone.\n\nLogs you already saved aren't touched.")):
            return
        left = self._delete_files(sessions)
        self._log_temp_files = []
        if left:
            # Just stopped: the Logger can hold the file open for a moment longer.
            self.after(1500, lambda: self._delete_files([f for f in left if f not in self._log_temp_files]))
        else:
            self._log_session_n = 0          # names can start over only when they're all free
        self._update_log_status()
        self._status("Log discarded.")

    @staticmethod
    def _delete_files(paths):
        """Delete files; returns the ones that couldn't be."""
        left = []
        for path in paths:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            except OSError:
                left.append(path)
        return left

    def _log_saved(self, res):
        self._saving_log = False
        self._save_log_btn.set_main(state="normal", text="Save Log…")
        path = res["path"]
        if "error" in res:
            self._update_log_status()
            messagebox.showerror("Save error", parent=self, message=f"Could not save log:\n{res['error']}")
            return
        self._delete_files(res["sessions"])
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
    # purpose, e.g. the Logger's Load and Save As both use "ecu".)
    def _dir_for(self, key):
        d = (self.settings.get("browse_dirs") or {}).get(key) if key else None
        if d and os.path.isdir(d):
            return d
        return self._last_dir() if not key else DEFAULT_LOG_FOLDER

    @staticmethod
    def _free_name(folder, initialfile):
        """If `initialfile` already exists in `folder`, bump a trailing number
        (foo.csv -> foo_002.csv, bar_001.csv -> bar_002.csv) until it's free."""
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

    def _p3_loader_variant(self):
        """Which bundled P3 loader a flash uses: "me9" or "denso" (the default).
        Only meaningful for P3; harmless elsewhere."""
        return "me9" if getattr(self, "p3_loader_var", None) and self.p3_loader_var.get() == "ME9" else "denso"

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
    UPDATE_RETRY_MS = 5000
    _closing = False
    _installing = False              # an update's installer is starting, which closes NoDiCE

    def check_updates_at_start(self):
        """Look for a newer NoDiCE without a word (Gordon 2026-12-31): offline,
        or nothing newer = nothing happens. A copy run from source is left
        alone, since git could ask for a sign-in."""
        if not updater.is_frozen():
            return

        def work():
            try:
                res = updater.check_for_updates(timeout=15)
            except Exception:  # noqa: BLE001 - never worth bothering anyone at start
                return
            if res.get("status") == "available":
                self._post("update_found", res)
        threading.Thread(target=work, daemon=True).start()

    def _offer_update(self, res):
        """Update now or later? Waits while the car is being talked to or another popup is up."""
        if self._closing or self._installing or self._update_btn.cget("state") == "disabled":
            return                   # closing, or Check for Updates was clicked meanwhile
        try:
            other = self.grab_current() is not None
        except (KeyError, tk.TclError):
            other = True
        if other or self._needs_awake():
            self.after(self.UPDATE_RETRY_MS, lambda: self._offer_update(res))
            return
        if messagebox.askaction("Update found", parent=self, action="Update now", cancel="Later",
                                message=self._update_text(res)):
            self._install_update(res)
        else:
            self._status("Update not installed. It's in Settings > Check for Updates whenever you're ready.")

    @staticmethod
    def _update_text(res):
        ver = res.get("version")
        what = f"NoDiCE {ver} is available (you have v{__version__})." if ver else "A new version is available."
        return (f"{what}\n\nNoDiCE closes, installs it quietly in the background, and "
                "reopens by itself in about half a minute. (Windows may ask "
                "you to allow the install first.)")

    def _ready_for_installer(self):
        """The download is done. The installer closes NoDiCE, so it must not
        start during a job, and no job may start after this says yes."""
        self._installing = True      # first, so a job can't slip in between
        if self._needs_awake():
            self._installing = False
        return self._installing

    def _update_starting(self):
        if self._installing:
            self._status("NoDiCE is installing an update and restarts in a moment.")
        return self._installing

    def _install_update(self, res):
        if not self._keep_logger_changes("Save them before NoDiCE restarts?"):
            self._status("Update not installed.")
            self._update_btn.configure(state="normal", text="Check for Updates")
            return
        self._update_btn.configure(state="disabled", text="Installing…")
        self._status(res.get("message", "Update found, installing…"))

        def work():
            try:
                ar = updater.apply_update(res, ready=self._ready_for_installer)
            except Exception as exc:
                ar = {"status": "error", "message": str(exc)}
            self._post("update_applied", ar)
        threading.Thread(target=work, daemon=True).start()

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
            self._update_btn.configure(state="normal", text="Check for Updates")
            self._status("Update found. It will install when you check again after the current job.")
            return
        if status == "available":
            if not messagebox.askaction("Update found", parent=self, action="Update now", cancel="Later",
                                        message=self._update_text(res)):
                self._update_btn.configure(state="normal", text="Check for Updates")
                self._status("Update not installed. Check for Updates again whenever you're ready.")
                return
            self._install_update(res)
            return

        self._update_btn.configure(state="normal", text="Check for Updates")
        if status == "up_to_date":
            self._status("You're up to date.")
            messagebox.showinfo("NoDiCE", parent=self, message="You're up to date. \U0001f389")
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
        self._installing = False
        if res.get("status") == "not_now":
            # A job, the Logger or the CAN page started during the download.
            self._update_btn.configure(state="normal", text="Check for Updates")
            self._post("log", (self._job_log, "Update not installed: NoDiCE is talking to the car. "
                                              "Check for Updates again when it's done."))
            return
        if res.get("status") == "ok":
            self._status("Updated, restarting.")
            messagebox.showinfo("NoDiCE", parent=self, message="Update installed. NoDiCE will now restart.")
            updater.relaunch()
            self.destroy()
        else:
            self._update_btn.configure(state="normal", text="Check for Updates")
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
                        if self._job_log in self._STEP_LOGS:
                            t = self._fmt_elapsed(time.time() - self._job_start)
                            self._log(self._log_for(self._job_log), f"  [{t}] {payload}")
                        self.status_var.set(self._job_text())
                    else:
                        self._status(payload)
                elif kind == "loggerstatus":
                    self._status(payload); self._log(self.live_log, payload)
                elif kind == "log":
                    which, text = payload
                    if which == "dtc":
                        self.dtc.log(text.strip())
                    elif which == "carconfig":
                        self.carconfig.log(text.strip())
                    else:
                        self._log(self._log_for(which), text)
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
                elif kind == "dtc_software_result":
                    self.dtc.show_software(payload)
                elif kind == "dtc_haldex_live":
                    self.dtc.show_haldex_live(payload)
                elif kind == "dtc_haldex_sweep":
                    self.dtc.show_haldex_sweep(payload)
                elif kind == "dtc_haldex_flash":
                    self.dtc.show_haldex_flash(payload)
                elif kind == "carconfig_result":
                    self.carconfig.show(payload)
                elif kind == "identified":
                    self._on_identified(payload)
                elif kind == "wireless_found":
                    self._on_wireless_found(payload)
                elif kind == "elm_tested":
                    self._keep_elm_result(*payload)
                    self._on_loader()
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
                elif kind == "update_found":
                    self.after(0, lambda res=payload: self._offer_update(res))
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
        import faulthandler
        import tempfile
        from .. import ble_http
        # If loading it hangs, say where and give up (the build prints this file).
        trace = open(os.path.join(tempfile.gettempdir(), "nodice-check.txt"), "w", encoding="utf-8")
        faulthandler.dump_traceback_later(60, exit=True, file=trace)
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
    app.after(2500, app.check_updates_at_start)
    rescue.run_mainloop(app)
    rescue.mark_clean_exit()


if __name__ == "__main__":
    main()
