"""A big button with a small second line of text under its label."""

import customtkinter as ctk


class TwoLineButton(ctk.CTkFrame):
    def __init__(self, master, text="", subtext="", command=None, width=260, height=50,
                 fg_color=None, hover_color=None, font=None, subfont=None):
        super().__init__(master, width=width, height=height, corner_radius=6, fg_color=fg_color)
        self.pack_propagate(False)
        self._command = command
        self._fg, self._hover = fg_color, hover_color
        inner = ctk.CTkFrame(self, fg_color="transparent")
        inner.place(relx=0.5, rely=0.5, anchor="center")
        self._main = ctk.CTkLabel(inner, text=text, font=font, text_color="white", height=22)
        self._main.pack()
        self._sub = ctk.CTkLabel(inner, text=subtext, font=subfont or ctk.CTkFont(size=10),
                                 text_color="#eaeaea", height=12)
        self._sub.pack()
        for w in (self, inner, self._main, self._sub):
            w.bind("<Button-1>", self._click)
            w.bind("<Enter>", lambda _e: self._paint(self._hover))
            w.bind("<Leave>", lambda _e: self._paint(self._fg))
            w.configure(cursor="hand2")

    def _paint(self, color):
        if color is not None:
            ctk.CTkFrame.configure(self, fg_color=color)

    def _click(self, _e=None):
        if self._command:
            self._command()

    def configure(self, text=None, subtext=None, fg_color=None, hover_color=None, **kw):
        if text is not None:
            self._main.configure(text=text)
        if subtext is not None:
            self._sub.configure(text=subtext)
        if hover_color is not None:
            self._hover = hover_color
        if fg_color is not None:
            self._fg = fg_color
            self._paint(fg_color)
        if kw:
            ctk.CTkFrame.configure(self, **kw)
