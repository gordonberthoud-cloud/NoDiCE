"""The sidebar's line icons, drawn here so there are no picture files to ship.

Each is a list of strokes on a 24 x 24 grid: a list of points is a line,
("arc", x0, y0, x1, y1, from, to) a piece of an oval (degrees, clockwise from
3 o'clock), ("box", x0, y0, x1, y1) a rectangle.
"""

import customtkinter as ctk
from PIL import Image, ImageDraw

SHAPES = {
    "connection": [[(9, 3), (9, 8)], [(15, 3), (15, 8)], [(6, 8), (18, 8), (18, 11)], [(6, 8), (6, 11)],
                   ("arc", 6, 5, 18, 17, 0, 180), [(12, 17), (12, 21)]],
    "flasher": [[(13, 3), (5, 14), (11, 14), (10, 21), (18, 10), (12, 10), (13, 3)]],
    "logger": [[(4, 4), (4, 20), (20, 20)], [(8, 16), (8, 12)], [(12, 16), (12, 8)], [(16, 16), (16, 10)]],
    "dtc": [[(12, 4), (3, 20), (21, 20), (12, 4)], [(12, 10), (12, 15)], [(12, 17.4), (12, 17.8)]],
    "carconfig": [("box", 6, 3, 18, 21), [(9, 8), (15, 8)], [(9, 12), (15, 12)], [(9, 16), (13, 16)]],
    "dash": [("arc", 3, 5, 21, 23, 154, 386), [(12, 14), (16, 9)]],
    "pin": [("box", 6, 11, 18, 20), ("arc", 9, 5, 15, 11, 180, 360), [(9, 8), (9, 11)], [(15, 8), (15, 11)]],
    "canbus": [[(3, 8), (21, 8)], [(3, 16), (21, 16)], [(7, 8), (7, 16)], [(17, 8), (17, 16)],
               [(12, 5), (12, 8)], [(12, 16), (12, 19)]],
    "convert": [[(4, 8), (19, 8), (15, 4)], [(20, 16), (5, 16), (9, 20)]],
    "battery": [("box", 3, 8, 19, 17), [(21.5, 11), (21.5, 14)], [(7, 11), (7, 14)], [(11, 11), (11, 14)]],
    "settings": [[(4, 7), (14, 7)], [(18, 7), (20, 7)], ("box", 14, 5, 18, 9),
                 [(4, 17), (6, 17)], [(10, 17), (20, 17)], ("box", 6, 15, 10, 19)],
}
DRAW = 6            # drawn this many times bigger, then shrunk: smooth edges


def _draw(name, color, px):
    k = px * DRAW / 24
    img = Image.new("RGBA", (px * DRAW, px * DRAW), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    w = max(1, round(1.8 * k))

    def line(points):
        pts = [(x * k, y * k) for x, y in points]
        d.line(pts, fill=color, width=w, joint="curve")
        for x, y in (pts[0], pts[-1]):
            d.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill=color)

    for shape in SHAPES[name]:
        if isinstance(shape, list):
            line(shape)
        elif shape[0] == "box":
            _kind, x0, y0, x1, y1 = shape
            line([(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)])
        else:
            _kind, x0, y0, x1, y1, a, b = shape
            half = 0.9                        # Pillow draws an arc's width inwards
            d.arc(((x0 - half) * k, (y0 - half) * k, (x1 + half) * k, (y1 + half) * k), a, b, fill=color, width=w)
    return img.resize((px, px), Image.LANCZOS)


def icon(name, size=18):
    """An icon that follows the light / dark theme."""
    px = size * 2                             # sharp on 125-200 % displays too
    return ctk.CTkImage(light_image=_draw(name, "#1a1a1a", px), dark_image=_draw(name, "#dce4ee", px),
                        size=(size, size))
