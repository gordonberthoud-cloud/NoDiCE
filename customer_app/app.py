"""The customer app's window: Tunes, Gauges and My car.

One thing to do per screen, in plain words. Slow work runs in a thread that
only puts messages in a queue; the window picks them up (Tk may only be used
from its own thread).
"""

import os
import pathlib
import queue
import sys
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import filedialog

import customtkinter as ctk

from nodice.ui import theme
from nodice.ui.widgets import quiet_scrollbar, second_button, wrap_to_width

from . import APP_NAME, package
from .car import GAUGES, SITUATIONS, CarError, PretendCar
from .session import Recording, Session
from .store import PretendStore, StoreError

STEPS = ("Check car", "Choose", "Pay", "Flash")
CARD = ("#ffffff", "gray21")
DEMO = ("#fff3cd", "#4a3b10")
DEMO_TEXT = ("#664d03", "#ffe69c")

HELP = {      # what to do about it: (title, steps)
    "adapter": ("Adapter not found", ["Plug the adapter into this laptop's USB port.",
                                      "Plug the other end into the car, under the dash on the driver's side.",
                                      "Turn the ignition on. Leave the engine off."]),
    "battery": ("The battery is too low", ["Connect a battery charger to the car.",
                                           "Wait until it shows at least 12.0 V, then try again."]),
    "cable": ("The connection was lost", ["Leave the ignition on.",
                                          "Push both ends of the cable in firmly.",
                                          "Click Finish now. It starts over from the beginning."]),
    "verify": ("The car needs another try", ["Leave the ignition on.",
                                             "Click Finish now. It starts over from the beginning."]),
    "store": ("Can't reach the store", ["Check that this laptop is on the internet.", "Then try again."]),
}


def data_folder():
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return pathlib.Path(base) / "TuneAppDemo"


def icon_path():
    root = pathlib.Path(getattr(sys, "_MEIPASS", pathlib.Path(__file__).resolve().parent.parent))
    return root / "assets" / "nodice.ico"


class App(ctk.CTk):
    def __init__(self, folder=None, pace=1.0, open_page=webbrowser.open):
        super().__init__()
        self.folder = pathlib.Path(folder or data_folder())
        self.folder.mkdir(parents=True, exist_ok=True)
        self._pace, self._open_page = pace, open_page
        self.car = PretendCar(self.folder, pace)
        self.store = PretendStore(self.folder)
        self.session = Session(self.folder, self.car, self.store)
        self._queue = queue.Queue()
        self.busy = False            # a thread is working
        self.writing = False         # ... and it's writing to the car
        self.order = None
        self.recording = None
        self.unsaved = None
        self._live = False
        self._live_since = 0.0
        self._after = None

        self.title(f"{APP_NAME} (demo)")
        self.geometry("1080x780")
        self.minsize(900, 660)
        if sys.platform == "win32" and icon_path().exists():
            self.iconbitmap(str(icon_path()))
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self._build()
        self.show_start()
        self._pump()

    # -- frame of the window -------------------------------------------------------
    def _build(self):
        demo = ctk.CTkFrame(self, corner_radius=0, fg_color=DEMO)
        demo.pack(side="bottom", fill="x")
        ctk.CTkLabel(demo, text="DEMO  ·  pretend car, store and payment", text_color=DEMO_TEXT,
                     font=ctk.CTkFont(size=13, weight="bold")).pack(side="left", padx=(18, 12), pady=8)
        self.reset_btn = second_button(demo, "Start over", self.start_over, width=100)
        self.reset_btn.pack(side="right", padx=(8, 18))
        self.situation = ctk.CTkOptionMenu(demo, values=[s[1] for s in SITUATIONS], width=310,
                                           command=self.pick_situation)
        self.situation.pack(side="right")
        ctk.CTkLabel(demo, text="Pretend that:", text_color=DEMO_TEXT).pack(side="right", padx=8)

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=26, pady=(18, 0))
        ctk.CTkLabel(top, text=APP_NAME, font=ctk.CTkFont(size=22, weight="bold")).pack(side="left")
        self.tabs = ctk.CTkSegmentedButton(top, values=["Tunes", "Gauges", "My car"], height=36, width=300,
                                           dynamic_resizing=False,
                                           font=ctk.CTkFont(size=14), command=self.show_tab)
        self.tabs.set("Tunes")
        self.tabs.pack(side="left", padx=28)
        self.status = ctk.CTkLabel(top, text="", text_color=theme.MUTED)
        self.status.pack(side="right")

        self.pages = {}
        for name in ("Tunes", "Gauges", "My car"):
            self.pages[name] = ctk.CTkFrame(self, fg_color="transparent")
        self._build_tunes(self.pages["Tunes"])
        self._build_gauges(self.pages["Gauges"])
        self.my_car = ctk.CTkFrame(self.pages["My car"], fg_color="transparent")
        self.my_car.pack(fill="both", expand=True)
        self.tab = "Tunes"
        self.pages["Tunes"].pack(fill="both", expand=True, padx=26, pady=(10, 14))

    def _build_tunes(self, page):
        bar = ctk.CTkFrame(page, fg_color="transparent")
        bar.pack(fill="x", pady=(8, 10))
        self.step_labels = []
        for n, name in enumerate(STEPS):
            bar.grid_columnconfigure(n, weight=1, uniform="s")
            label = ctk.CTkLabel(bar, text=f"{n + 1}  {name}", height=32, corner_radius=8)
            label.grid(row=0, column=n, sticky="ew", padx=(0 if n == 0 else 6, 0))
            self.step_labels.append(label)
        self.body = ctk.CTkFrame(page, fg_color="transparent")
        self.body.pack(fill="both", expand=True)

    def _step(self, now):
        for n, label in enumerate(self.step_labels):
            label.configure(fg_color=theme.BLUE if n == now else CARD,
                            text_color="white" if n == now else (theme.OK_TEXT if n < now else theme.MUTED),
                            text=f"{'✓' if n < now else n + 1}  {STEPS[n]}")

    def show_tab(self, name):
        if self.busy and name != self.tab:      # finish what's running first
            self.tabs.set(self.tab)
            return
        self.pages[self.tab].pack_forget()
        self.tab = name
        self.tabs.set(name)
        self.pages[name].pack(fill="both", expand=True, padx=26, pady=(10, 14))
        if name != "Gauges":
            self.stop_live()
        if name == "My car":
            self.show_my_car()

    # -- bits of a screen ------------------------------------------------------------
    def _clear(self, frame=None):
        frame = frame or self.body
        if frame is self.body and self.order:        # leaving the waiting screen ends the wait
            self.store.cancel(self.order)
            self.order = None
        for child in frame.winfo_children():
            child.destroy()
        return frame

    def _text(self, parent, text, size=15, bold=False, color=None, pady=(0, 0), padx=24):
        kw = {"text_color": color} if color else {}
        label = ctk.CTkLabel(parent, text=text, justify="left", anchor="w",
                             font=ctk.CTkFont(size=size, weight="bold" if bold else "normal"), **kw)
        label.pack(fill="x", padx=padx, pady=pady)
        wrap_to_width(label, parent, 2 * padx + 10)
        return label

    def _panel(self, parent=None):
        box = ctk.CTkFrame(parent or self.body, corner_radius=12, fg_color=CARD)
        box.pack(fill="x", pady=(0, 12))
        return box

    def _buttons(self, box):
        row = ctk.CTkFrame(box, fg_color="transparent")
        row.pack(fill="x", padx=24, pady=(16, 22))
        return row

    def _main_button(self, row, text, command, color=None):
        kw = dict(fg_color=theme.GREEN, hover_color=theme.GREEN_HOVER) if color == "green" else {}
        btn = ctk.CTkButton(row, text=text, command=command, height=44, width=190,
                            font=ctk.CTkFont(size=16, weight="bold"), **kw)
        btn.pack(side="left", padx=(0, 10))
        return btn

    def _other_button(self, row, text, command):
        btn = second_button(row, text, command, height=44, width=130, font=ctk.CTkFont(size=15))
        btn.pack(side="left", padx=(0, 10))
        return btn

    # -- work in the background ----------------------------------------------------------
    def _work(self, job, done, failed):
        """Run job() in a thread; then done() or failed(error) in the window."""
        self.busy = True
        self.situation.configure(state="disabled")
        self.reset_btn.configure(state="disabled")

        def run():
            try:
                job()
            except Exception as exc:  # noqa: BLE001 - every failure gets a screen
                self._queue.put(("end", failed, (exc,)))
            else:
                self._queue.put(("end", done, ()))
        threading.Thread(target=run, daemon=True).start()

    def _progress(self, text, fraction):
        self._queue.put(("progress", text, fraction))

    def _pump(self):
        while True:
            try:
                kind, a, b = self._queue.get_nowait()
            except queue.Empty:
                break
            if kind == "progress":
                self.progress_text.configure(text=a)
                self.progress_bar.set(b)
                self.progress_pct.configure(text=f"{round(b * 100)}%")
            else:
                self.busy = self.writing = False
                self.situation.configure(state="normal")
                self.reset_btn.configure(state="normal")
                self._show_status()
                a(*b)
        self._after = self.after(40, self._pump)

    def _show_status(self):
        info = self.session.info
        self.status.configure(text=f"●  {info['name']}   {self.car.voltage():.1f} V" if info else "No car checked yet",
                              text_color=theme.OK_TEXT if info else theme.MUTED)

    def _show_progress(self, title, note, warn=False):
        self._clear()
        box = self._panel()
        self._text(box, title, 22, True, pady=(24, 6))
        self._text(box, note, 15, color=theme.AMBER if warn else theme.MUTED)
        row = ctk.CTkFrame(box, fg_color="transparent")
        row.pack(fill="x", padx=24, pady=(28, 6))
        self.progress_text = ctk.CTkLabel(row, text="Starting", font=ctk.CTkFont(size=16))
        self.progress_text.pack(side="left")
        self.progress_pct = ctk.CTkLabel(row, text="0%", font=ctk.CTkFont(size=16, weight="bold"))
        self.progress_pct.pack(side="right")
        self.progress_bar = ctk.CTkProgressBar(box, height=16)
        self.progress_bar.set(0)
        self.progress_bar.pack(fill="x", padx=24, pady=(0, 30))

    def _show_problem(self, exc, retry, retry_text="Try again"):
        kind = getattr(exc, "kind", "store" if isinstance(exc, StoreError) else None)
        title, steps = HELP.get(kind, ("Something went wrong", []))
        self._clear()
        box = self._panel()
        self._text(box, title, 22, True, theme.BAD_TEXT, pady=(24, 6))
        self._text(box, str(exc))
        for n, step in enumerate(steps):
            self._text(box, f"{n + 1}.  {step}", pady=(12 if n == 0 else 4, 0))
        row = self._buttons(box)
        self._main_button(row, retry_text, retry)
        return row

    # -- 1. check my car -------------------------------------------------------------------
    def show_start(self):
        self._step(0)
        self._show_status()
        self._clear()
        box = self._panel()
        self._text(box, "Let's see which tunes fit your car", 24, True, pady=(26, 14))
        for n, step in enumerate(HELP["adapter"][1]):
            self._text(box, f"{n + 1}.  {step}", 16, pady=(0, 8))
        self._text(box, "This only reads from the car. Nothing is changed.", 14, color=theme.MUTED, pady=(6, 0))
        self._main_button(self._buttons(box), "Check my car", self.check_car)

    def check_car(self):
        self._step(0)
        self._show_progress("Checking your car",
                            "The app reads your car's software and saves a copy, so you can always go back to it.")
        self._work(lambda: self.session.check(self._progress), self._checked, self._check_failed)

    def _check_failed(self, exc):
        if isinstance(exc, StoreError):         # the car was read: only ask the store again
            self._show_problem(exc, self.ask_store_again)
        else:
            self._show_problem(exc, self.check_car)

    def ask_store_again(self):
        self._show_progress("Looking up tunes", "This takes a moment.")
        self._work(lambda: self.session.ask_store(self._progress), self._checked, self._check_failed)

    def _checked(self):
        job = self.session.unfinished()
        if job:
            self.show_unfinished(job)
        else:
            self.show_choose()

    # -- 2. choose ----------------------------------------------------------------------------
    def _software_line(self):
        words = []
        for part, state in self.session.found["parts"].items():
            words.append(f"{package.PART_NAMES[part].capitalize()} software: {state['software'] or 'not recognised'}")
        if "tcu" not in self.session.found["parts"]:
            words.append("Manual gearbox")
        return "     ".join(words)

    def show_choose(self):
        self._step(1)
        self._clear()
        found = self.session.found
        box = self._panel()
        self._text(box, self.session.info["name"], 21, True, pady=(16, 0))
        self._text(box, self._software_line(), 14, color=theme.MUTED, pady=(0, 14))
        if not found["tunes"]:
            box = self._panel()
            self._text(box, "No tunes for this car yet", 20, True, pady=(22, 6))
            self._text(box, "The software in this car isn't a version we sell tunes for. It may be newer or older, or "
                            "someone may have tuned the car before. A tune made for other software could stop the "
                            "engine, so the app won't sell you one.")
            self._other_button(self._buttons(box), "Check again", self.check_car)
            return
        area = ctk.CTkScrollableFrame(self.body, fg_color="transparent", corner_radius=0)
        area.pack(fill="both", expand=True)
        quiet_scrollbar(area)
        self.tune_buttons = {}
        for tune in found["tunes"]:
            card = self._panel(area)
            right = ctk.CTkFrame(card, fg_color="transparent")
            right.pack(side="right", padx=24, pady=18)
            left = ctk.CTkFrame(card, fg_color="transparent")
            left.pack(side="left", fill="both", expand=True, pady=16)
            self._text(left, tune["name"], 19, True)
            self._text(left, tune["text"], 15)
            self._text(left, tune["needs"], 13, color=theme.MUTED)
            word = "In your car now" if tune["installed"] else "Yours" if tune["owned"] else f"${tune['price']}"
            ctk.CTkLabel(right, text=word, font=ctk.CTkFont(size=20, weight="bold"),
                         **({"text_color": theme.OK_TEXT} if tune["owned"] else {})).pack(pady=(0, 6))
            if not tune["installed"]:
                btn = ctk.CTkButton(right, text="Flash" if tune["owned"] else "Buy", width=130, height=40,
                                    font=ctk.CTkFont(size=16, weight="bold"),
                                    command=lambda t=tune: self.pick(t))
                btn.pack()
                self.tune_buttons[tune["id"]] = btn
        self._text(area, "Sample tunes with made-up names, words and prices.", 13, color=theme.MUTED, padx=6)

    def pick(self, tune):
        if tune["owned"]:
            self.show_ready(tune)
        else:
            self.show_buy(tune)

    # -- 3. pay ----------------------------------------------------------------------------------
    def show_buy(self, tune, note=None):
        self._step(2)
        self._clear()
        box = self._panel()
        self._text(box, f"{tune['name']}   ${tune['price']}", 24, True, pady=(24, 4))
        self._text(box, tune["text"] + " " + tune["needs"])
        if note:
            self._text(box, note, 15, True, theme.BAD_TEXT, pady=(14, 0))
        self._text(box, f"•  Works only on this car: {self.session.info['name']}, {self.session.info['vin']}.",
                   pady=(16, 0))
        self._text(box, "•  You can flash it again, or go back to the original, as often as you like.", pady=(4, 0))
        self._text(box, "•  You pay in your web browser. This app never sees your card.", pady=(4, 14))
        self.agree = ctk.CTkCheckBox(box, text="I agree to the terms of sale (sample)", font=ctk.CTkFont(size=15),
                                     command=lambda: self.pay_btn.configure(
                                         state="normal" if self.agree.get() else "disabled"))
        self.agree.pack(anchor="w", padx=24)
        row = self._buttons(box)
        self.pay_btn = self._main_button(row, "Go to payment", lambda: self.pay(tune))
        self.pay_btn.configure(state="disabled")
        self._other_button(row, "Back", self.show_choose)

    def pay(self, tune):
        info = self.session.info
        try:
            order, page = self.store.start_payment(info["vin"], info["serial"], tune["id"])
        except StoreError as exc:
            self._show_problem(exc, lambda: self.show_buy(tune))
            return
        self._clear()
        box = self._panel()
        self._text(box, "Waiting for your payment", 24, True, pady=(24, 6))
        self._text(box, "Finish paying in your web browser. This screen moves on by itself.")
        bar = ctk.CTkProgressBar(box, mode="indeterminate", height=10)
        bar.pack(fill="x", padx=24, pady=(26, 6))
        bar.start()
        row = self._buttons(box)
        self._main_button(row, "Open the page again", lambda: self._open_page(page))
        self._other_button(row, "Cancel", lambda: self.show_buy(tune))
        self.order = order
        self._open_page(page)
        self._wait_for_payment(tune, order)

    def _wait_for_payment(self, tune, order):
        if self.order != order:
            return
        state = self.store.payment_state(order)
        if state == "waiting":
            self.after(300, lambda: self._wait_for_payment(tune, order))
            return
        self.order = None
        if state == "paid":
            tune["owned"] = True
            self.show_ready(tune, bought=True)
        else:
            self.show_buy(tune, "The card was declined. Nothing was charged.")

    # -- 4. flash -----------------------------------------------------------------------------------
    def show_ready(self, tune, bought=False):
        """tune, or None for the original software."""
        self.show_tab("Tunes")
        self._step(3)
        self._clear()
        box = self._panel()
        if bought:
            self._text(box, "Paid. The tune is yours.", 16, True, theme.OK_TEXT, pady=(20, 0))
        title = f"Flash {tune['name']}" if tune else "Go back to the original software"
        self._text(box, title, 24, True, pady=(20 if not bought else 4, 6))
        self._text(box, "Check these first. They keep the car safe while it's being written.", pady=(0, 12))
        self.ready_checks = []
        for text in ("A battery charger is connected to the car", "This laptop is plugged in",
                     "The ignition is on and the engine is off"):
            check = ctk.CTkCheckBox(box, text=text, font=ctk.CTkFont(size=16), command=self._ready_changed)
            check.pack(anchor="w", padx=24, pady=6)
            self.ready_checks.append(check)
        row = self._buttons(box)
        self.flash_btn = self._main_button(row, "Start flashing", lambda: self.flash(tune), "green")
        self.flash_btn.configure(state="disabled")
        self._other_button(row, "Not now", self.show_choose)

    def _ready_changed(self):
        self.flash_btn.configure(state="normal" if all(c.get() for c in self.ready_checks) else "disabled")

    def _show_writing(self):
        self._step(3)
        self._show_progress("Flashing your car", "Don't unplug anything, turn the key or close the laptop.", warn=True)

    def flash(self, tune):
        self._show_writing()
        name = tune["name"] if tune else "Original software"

        def job():
            self._progress("Downloading and checking the tune" if tune else "Checking the saved original", 0)
            plan = self.session.prepare_tune(tune) if tune else self.session.prepare_original()
            self.writing = True
            self.session.flash(plan, self._progress)
        self._work(job, lambda: self._flashed(name),
                   lambda exc: self._flash_failed(exc, lambda: self.show_ready(tune)))

    def finish(self, job):
        self._show_writing()

        def work():
            self.writing = True
            self.session.flash(job, self._progress)
        self._work(work, lambda: self._flashed(job["name"]),
                   lambda exc: self._flash_failed(exc, lambda: self.show_unfinished(job)))

    def _flash_failed(self, exc, again):
        job = self.session.unfinished()
        if job:                              # writing had started: only finishing makes sense
            self._show_problem(exc, lambda: self.finish(job), "Finish now")
        else:
            self._show_problem(exc, again)

    def show_unfinished(self, job):
        self._step(3)
        self._clear()
        box = self._panel()
        self._text(box, "Let's finish flashing your car", 24, True, theme.AMBER, pady=(24, 6))
        self._text(box, f"Last time, writing \"{job['name']}\" stopped before it was done. The car won't start until "
                        "it's finished. Everything needed is saved on this laptop, so you don't need the internet.")
        self._text(box, "Connect a battery charger, turn the ignition on and leave the engine off.", pady=(12, 0))
        self._main_button(self._buttons(box), "Finish now", lambda: self.finish(job), "green")

    def _flashed(self, name):
        self._clear()
        box = self._panel()
        self._text(box, "Done", 26, True, theme.OK_TEXT, pady=(24, 6))
        self._text(box, f"{name} is in your car. The app read it back and it matches.", 16)
        self._text(box, "Turn the ignition off, wait 30 seconds, then start the engine.", 16, pady=(8, 0))
        row = self._buttons(box)
        self._main_button(row, "See live gauges", lambda: self.show_tab("Gauges"))
        self._other_button(row, "Back to tunes", self.check_car)

    # -- my car ---------------------------------------------------------------------------------------
    def show_my_car(self):
        page = self._clear(self.my_car)
        s = self.session
        box = self._panel(page)
        if not s.info or not s.found:
            job = s.info and s.unfinished()
            self._text(box, "Let's finish flashing your car" if job else "Check your car first", 22, True,
                       pady=(24, 6))
            self._text(box, "Then you can see what's in it and go back to the original software here.")

            def go():
                self.show_tab("Tunes")
                self.show_unfinished(job) if job else self.check_car()
            self._main_button(self._buttons(box), "Finish flashing" if job else "Check my car", go)
            return
        self._text(box, s.info["name"], 21, True, pady=(18, 0))
        self._text(box, f"VIN: {s.info['vin']}", 14, color=theme.MUTED)
        self._text(box, self._software_line(), 14, color=theme.MUTED, pady=(0, 16))
        box = self._panel(page)
        tune = s.installed()
        known = all(p["software"] for p in s.found["parts"].values())
        self._text(box, "Software in the car", 18, True, pady=(18, 4))
        self._text(box, tune["name"] if tune else "Original" if known and not s.is_tuned() else
                   "Tuned" if s.is_tuned() else "Not recognised", 17)
        row = self._buttons(box)
        self.restore_btn = self._other_button(row, "Return to original", lambda: self.show_ready(None))
        if not s.is_tuned():
            self.restore_btn.configure(state="disabled")

    # -- gauges -----------------------------------------------------------------------------------------
    def _build_gauges(self, page):
        bar = ctk.CTkFrame(page, fg_color="transparent")
        bar.pack(fill="x", pady=(8, 10))
        self.live_btn = ctk.CTkButton(bar, text="Connect", width=130, height=40, command=self.toggle_live,
                                      font=ctk.CTkFont(size=15, weight="bold"))
        self.live_btn.pack(side="left", padx=(0, 10))
        self.rec_btn = second_button(bar, "Start recording", self.toggle_recording, width=150, height=40,
                                     state="disabled")
        self.rec_btn.pack(side="left", padx=(0, 10))
        self.save_btn = second_button(bar, "Save", self.save_recording, width=100, height=40, state="disabled")
        self.save_btn.pack(side="left")
        self.gauge_note = ctk.CTkLabel(bar, text="Turn the ignition on, then click Connect.", text_color=theme.MUTED)
        self.gauge_note.pack(side="left", padx=16)
        grid = ctk.CTkFrame(page, fg_color="transparent")
        grid.pack(fill="both", expand=True)
        self.tiles = []
        for n, (name, unit, *_rest) in enumerate(GAUGES):
            r, c = divmod(n, 4)
            grid.grid_columnconfigure(c, weight=1, uniform="g")
            grid.grid_rowconfigure(r, weight=1, uniform="g")
            tile = ctk.CTkFrame(grid, corner_radius=12, fg_color=CARD)
            tile.grid(row=r, column=c, sticky="nsew", padx=(0 if c == 0 else 10, 0), pady=(0, 10))
            ctk.CTkLabel(tile, text=name, text_color=theme.MUTED, font=ctk.CTkFont(size=14)).pack(
                anchor="w", padx=16, pady=(12, 0))
            line = ctk.CTkFrame(tile, fg_color="transparent")
            line.pack(anchor="w", padx=16)
            value = ctk.CTkLabel(line, text="–", font=ctk.CTkFont(size=34, weight="bold"))
            value.pack(side="left")
            ctk.CTkLabel(line, text=f" {unit}", text_color=theme.MUTED, font=ctk.CTkFont(size=14)).pack(
                side="left", anchor="s", pady=(0, 6))
            minmax = ctk.CTkLabel(tile, text="", text_color=theme.MUTED, font=ctk.CTkFont(size=12), height=18)
            minmax.pack(side="bottom", anchor="w", padx=16, pady=(0, 10))
            plot = tk.Canvas(tile, height=40, width=60, highlightthickness=0, borderwidth=0)
            plot.pack(fill="both", expand=True, padx=16, pady=4)
            self.tiles.append(dict(value=value, minmax=minmax, plot=plot, seen=[], low=None, high=None))
        theme.follow(lambda: [t["plot"].configure(bg=self._apply_appearance_mode(self._hex(CARD)))
                              for t in self.tiles])

    def _hex(self, pair):
        return ["#{:02x}{:02x}{:02x}".format(*(v // 256 for v in self.winfo_rgb(c))) for c in pair]

    def _set_appearance_mode(self, mode):
        super()._set_appearance_mode(mode)
        theme.changed()

    def toggle_live(self):
        if self._live:
            self.stop_live()
            return
        if self.busy:
            return
        self._live, self._live_since = True, time.monotonic()
        for tile in self.tiles:
            tile.update(seen=[], low=None, high=None)
        self.live_btn.configure(text="Disconnect")
        self.rec_btn.configure(state="normal")
        self.gauge_note.configure(text="Live from the car (pretend values)", text_color=theme.MUTED)
        self._tick()

    def stop_live(self, note="Turn the ignition on, then click Connect."):
        if not self._live:
            return
        if self.recording:
            self.toggle_recording()
        self._live = False
        self.live_btn.configure(text="Connect")
        self.rec_btn.configure(state="disabled")
        if not self.unsaved:
            self.gauge_note.configure(text=note, text_color=theme.MUTED)

    def _tick(self):
        if not self._live:
            return
        t = time.monotonic() - self._live_since
        try:
            values = self.car.live(t)
        except CarError as exc:
            self.stop_live()
            self.gauge_note.configure(text=f"{exc} Check the cable, then click Connect.", text_color=theme.BAD_TEXT)
            return
        if self.recording:
            self.recording.add(t, values)
            self.gauge_note.configure(text=f"●  Recording  {t - self.recording.rows[0][0]:.0f} s",
                                      text_color=theme.BAD_TEXT)
        for tile, value, (_n, _u, digits, lo, hi) in zip(self.tiles, values, GAUGES):
            tile["low"] = value if tile["low"] is None else min(tile["low"], value)
            tile["high"] = value if tile["high"] is None else max(tile["high"], value)
            tile["seen"] = (tile["seen"] + [value])[-120:]
            tile["value"].configure(text=self._number(value, digits))
            tile["minmax"].configure(text=f"min {self._number(tile['low'], digits)}   "
                                          f"max {self._number(tile['high'], digits)}")
            plot = tile["plot"]
            w, h = plot.winfo_width(), plot.winfo_height()
            plot.delete("all")
            if len(tile["seen"]) > 1 and h > 8:
                points = []
                for i, v in enumerate(tile["seen"]):
                    points += [i * w / 119, h - 3 - (min(max(v, lo), hi) - lo) / (hi - lo) * (h - 6)]
                plot.create_line(points, fill=theme.pal()["tx"], width=2)
        self.after(100, self._tick)

    @staticmethod
    def _number(value, digits):
        text = f"{value:.{digits}f}"
        return text.lstrip("-") if float(text) == 0 else text

    def toggle_recording(self):
        if self.recording:
            self.unsaved, self.recording = self.recording, None
            self.rec_btn.configure(text="Start recording")
            self.save_btn.configure(state="normal")
            self.gauge_note.configure(text="Recording stopped. Click Save to keep it.", text_color=theme.MUTED)
        else:
            if self.unsaved and not self._ask("Start a new recording?",
                                              "The last recording isn't saved. Starting a new one throws it away.",
                                              "Start new"):
                return
            self.recording, self.unsaved = Recording(), None
            t = time.monotonic() - self._live_since
            self.recording.add(t, self.car.live(t))
            self.rec_btn.configure(text="Stop recording")
            self.save_btn.configure(state="disabled")

    def save_recording(self):
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".csv", initialfile=Recording.file_name(),
                                            filetypes=[("Datalog", "*.csv")])
        if not path:
            return
        try:
            self.unsaved.save(path)
        except OSError as exc:
            self.gauge_note.configure(text=f"Couldn't save: {exc.strerror}", text_color=theme.BAD_TEXT)
            return
        self.unsaved = None
        self.save_btn.configure(state="disabled")
        self.gauge_note.configure(text=f"Saved {os.path.basename(path)}", text_color=theme.OK_TEXT)

    # -- closing, the demo bar --------------------------------------------------------------------------
    def _ask(self, title, text, yes):
        """A small question in our own look. True if they pick `yes`."""
        win = ctk.CTkToplevel(self)
        win.title(title)
        win.resizable(False, False)          # once, before it shows (never from an event)
        if sys.platform == "win32" and icon_path().exists():
            win.after(250, lambda: win.winfo_exists() and win.iconbitmap(str(icon_path())))
        ctk.CTkLabel(win, text=text, wraplength=380, justify="left", font=ctk.CTkFont(size=15)).pack(
            padx=24, pady=(22, 16))
        answer = []

        def pick(value):
            answer.append(value)
            win.destroy()
        row = ctk.CTkFrame(win, fg_color="transparent")
        row.pack(padx=24, pady=(0, 20), anchor="e")
        second_button(row, "Cancel", lambda: pick(False), width=100).pack(side="left", padx=(0, 10))
        ctk.CTkButton(row, text=yes, width=120, command=lambda: pick(True)).pack(side="left")
        win.update_idletasks()
        win.geometry(f"+{self.winfo_rootx() + max(0, (self.winfo_width() - win.winfo_reqwidth()) // 2)}"
                     f"+{self.winfo_rooty() + max(0, (self.winfo_height() - win.winfo_reqheight()) // 3)}")
        win.transient(self)
        win.wait_visibility()
        win.grab_set()
        self.wait_window(win)
        return bool(answer and answer[0])

    def on_close(self):
        if self.writing:                    # closing now would leave the car half written
            self.progress_text.configure(text="Please wait: the app can close when the car is finished")
            return
        if (self.unsaved or self.recording) and not self._ask(
                "Close without saving?", "Your recording isn't saved yet.", "Close anyway"):
            return
        self._live = False
        if self._after:
            self.after_cancel(self._after)
        self.destroy()

    def pick_situation(self, label):
        if self.busy:
            return
        key = next(k for k, text in SITUATIONS if text == label)
        self.stop_live()
        self.car.set_situation(key)
        self.store.online = key != "no_internet"
        self._fresh()

    def _fresh(self):
        self.session = Session(self.folder, self.car, self.store)
        self.show_tab("Tunes")
        self.show_start()

    def start_over(self):
        """Forget every pretend purchase, copy and flash."""
        if self.busy:
            return
        self.stop_live()
        for path in sorted(self.folder.rglob("*"), reverse=True):
            if path.is_file() and path.suffix in (".bin", ".json", ".tmp"):
                path.unlink()
        self.store.forget()
        label = SITUATIONS[0][1]
        self.situation.set(label)
        self.store.online = True
        self.car = PretendCar(self.folder, self._pace)
        self._fresh()


def self_check():
    """For the build: open the window in the finished program and check the pretend car."""
    import tempfile
    with tempfile.TemporaryDirectory() as folder:
        app = App(folder, pace=0, open_page=lambda page: None)
        app.check_car()
        end = time.monotonic() + 60
        while app.busy and time.monotonic() < end:
            app.update()
            time.sleep(0.01)
        ok = not app.busy and len(app.session.found["tunes"]) == 3
        app.on_close()
    return 0 if ok else 1


def main():
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("TuneApp.Demo")
    ctk.set_appearance_mode(theme.APPEARANCE)
    ctk.set_default_color_theme(theme.COLOR_THEME)
    theme.widget_colors()
    if "--check" in sys.argv:
        sys.exit(self_check())
    App().mainloop()


if __name__ == "__main__":
    main()
