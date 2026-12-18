"""A dropdown whose list is split into headed groups (Car Platform, by maker).

Looks like every other dropdown (a CTkOptionMenu), but the list shows a
greyed-out heading per group with its choices under it. `variable` holds the
KEY (e.g. "VAG"), the box shows its label (e.g. "VAG TP2.0 (EDC17 diesel)").
"""

import customtkinter as ctk

INDENT = "    "


class GroupedOptionMenu(ctk.CTkOptionMenu):
    def __init__(self, master, variable, groups, label=str, **kwargs):
        self._key_var = variable
        self._label = label
        self._groups = []
        self._by_label = {}
        super().__init__(master, values=[""], command=self._picked, **kwargs)
        # Build the list ourselves: headings + indented choices.
        self._dropdown_menu._add_menu_commands = self._build_menu
        self.set_groups(groups)
        variable.trace_add("write", lambda *_a: self._show_key())
        self._show_key()

    # -- what's in the list ----------------------------------------------------
    def set_groups(self, groups):
        """groups: [(heading, [key, ...]), ...] in the order to show."""
        self._groups = [(h, list(keys)) for h, keys in groups if keys]
        self._by_label = {self._label(k): k for _h, keys in self._groups for k in keys}
        self.configure(values=list(self._by_label))      # rebuilds the list

    def _build_menu(self):
        menu = self._dropdown_menu
        menu.delete(0, "end")
        for i, (heading, keys) in enumerate(self._groups):
            if i:
                menu.add_separator()
            menu.add_command(label=heading, state="disabled")
            for k in keys:
                text = self._label(k)
                menu.add_command(label=INDENT + text,
                                 command=lambda t=text: menu._button_callback(t))

    # -- picking / showing -------------------------------------------------------
    def _picked(self, text):
        key = self._by_label.get(text)
        if key is not None and self._key_var.get() != key:
            self._key_var.set(key)
        self._show_key()

    def _show_key(self):
        try:
            ctk.CTkOptionMenu.set(self, self._label(self._key_var.get()))
        except Exception:
            pass
