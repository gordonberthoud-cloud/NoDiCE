"""Dash and buses page: the dashboard's clock and display settings, and the
tools that wake up, find and listen to the car's buses."""

import customtkinter as ctk

from ..platforms import registry as platforms
from . import theme
from .widgets import MessageBox, SplitPane, card, columns, heading, second_button, wrap_to_width


class DashPage(ctk.CTkFrame):
    def __init__(self, master, app):
        super().__init__(master, corner_radius=12)
        self.app = app
        row, _sub = heading(self, "Dash and buses", "Dashboard settings and body bus checks.")
        self.chip = app.car_chip(row)
        pane = SplitPane(self, app.settings, "dash", scroll=True)
        pane.pack(fill="both", expand=True, padx=14, pady=(8, 12))
        cols = columns(pane.top, padx=0, pady=0)

        clock, _sub = card(cols, "Clock")
        clock.grid(row=0, column=0, sticky="nsew", padx=4, pady=4)
        ctk.CTkButton(clock, text="Set clock to PC time", width=170, command=app._on_set_clock).pack(
            anchor="w", padx=14, pady=(6, 12))
        self._clock_format = self._choices(clock, "Format", (("12h", "clock_12"), ("24h", "clock_24")))

        self._display, _sub = card(cols, "Display")
        self._display.grid(row=0, column=1, sticky="nsew", padx=4, pady=4)
        self._choices(self._display, "Units", (("°C", "temp_c"), ("°F", "temp_f"))).pack(fill="x", padx=14, pady=(6, 0))
        self._choices(self._display, "Tests", (("Gauge sweep", "sweep"), ("Lamp test", "lamps"))).pack(
            fill="x", padx=14, pady=(6, 0))
        note = ctk.CTkLabel(self._display, text="Units, format and tests are experimental: not yet proven on a car.",
                            text_color=theme.AMBER, justify="left")
        note.pack(anchor="w", padx=14, pady=(4, 8))
        wrap_to_width(note, self._display, 28)

        buses, _sub = card(cols, "Buses", "Wake buses is also on the Flasher, for when a job was cut short.")
        buses.grid(row=1, column=0, columnspan=2, sticky="nsew", padx=4, pady=4)
        row = ctk.CTkFrame(buses, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(6, 12))
        for text, command in (("Wake buses", app._on_wakeup), ("Find body bus", app._on_find_body_bus),
                              ("Listen to body bus", app._on_listen_body_bus), ("Stop", app._on_stop)):
            second_button(row, text, command, width=120).pack(side="left", padx=(0, 8))

        messages = MessageBox(pane.bottom)
        messages.pack(fill="both", expand=True)
        self.log = messages.text

    def _choices(self, parent, label, items):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        ctk.CTkLabel(row, text=label, width=60, anchor="w", text_color=theme.MUTED).pack(side="left")
        for text, action in items:
            second_button(row, text, lambda a=action: self.app._on_dim(a), width=60).pack(side="left", padx=(0, 8))
        return row

    def wired_buttons(self):
        """The buttons that need the wired adapter (everything but Wake buses and Stop)."""
        either = (self.app._on_wakeup, self.app._on_stop)
        found, todo = [], [self]
        while todo:
            w = todo.pop()
            if isinstance(w, ctk.CTkButton) and w.cget("command") not in either and w is not self.chip:
                found.append(w)
            elif not isinstance(w, ctk.CTkButton):
                todo.extend(w.winfo_children())
        return found

    def refresh_platform(self, plat):
        """The display settings only where the platform has that dashboard."""
        if platforms.has_cap(plat, "dimset"):
            self._clock_format.pack(fill="x", padx=14, pady=(0, 12))
            self._display.grid()
        else:
            self._clock_format.pack_forget()
            self._display.grid_remove()
