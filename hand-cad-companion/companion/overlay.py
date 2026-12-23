"""Shows the hands on the screen: one small window per hand that mouse clicks go through.

Blender does not need this, because its add-on draws in the view.
"""
import time
import tkinter as tk

from .winutil import WINDOWS, let_clicks_through

KEY = "#010203"                 # this colour is transparent


class HandOverlay:
    def __init__(self, root, scale, colors, font):
        self.scale, self.colors = scale, colors
        self.size = int(60 * scale)
        self.windows = [self._window(root, font) for _ in range(2)] if WINDOWS else []

    def _window(self, root, font):
        top = tk.Toplevel(root, bg=KEY)
        top.withdraw()
        top.overrideredirect(True)
        top.attributes("-topmost", True, "-transparentcolor", KEY)
        width = self.size + int(200 * self.scale)
        c = tk.Canvas(top, width=width, height=self.size, bg=KEY, highlightthickness=0)
        c.pack()
        ring = c.create_oval(0, 0, 1, 1, width=3 * self.scale)
        back = c.create_rectangle(0, 0, 0, 0, fill="#20242a", outline="")
        text = c.create_text(self.size, self.size / 2, anchor="w", font=font, fill="#ffffff")
        top.update_idletasks()
        let_clicks_through(int(top.frame(), 16))
        return top, c, ring, back, text

    def update(self, link):
        """link: the active link with cursors and area(), or None."""
        hands, rect = [], None
        if link and link.connected and time.monotonic() - link.cursors[0] < 0.4:
            rect = link.area()
            hands = link.cursors[1] if rect else []
        for i, (top, c, ring, back, text) in enumerate(self.windows):
            if i >= len(hands):
                top.withdraw()
                continue
            u, v, shape = hands[i]
            held = shape == "grab" and link.holding
            mark = shape == "point" and not link.cad        # large, so that an agent sees it
            r = {"open": 22, "grab": 15, "pinch": 9, "point": 6}.get(shape, 18) * self.scale
            r = 20 * self.scale if mark else r
            m, color = self.size / 2, self.colors[shape]
            c.coords(ring, m - r, m - r, m + r, m + r)
            c.itemconfigure(ring, outline=color, fill=color if shape in ("grab", "point") and not mark else "")
            c.itemconfigure(text, text=link.part if held else "")
            x0, y0, x1, y1 = c.bbox(text) if held and link.part else (4, 2, -4, -2)
            c.coords(back, x0 - 4, y0 - 2, x1 + 4, y1 + 2)
            x, y, w, h = rect
            top.geometry("+%d+%d" % (x + u * w - m, y + (1 - v) * h - m))
            if top.state() == "withdrawn":
                top.deiconify()
