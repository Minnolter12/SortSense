"""
SortSense design system: palette, icons and the small widgets every screen is built from.

Every colour is a (light, dark) pair, so widgets follow the appearance mode by themselves.
Icons are drawn here on a 24x24 grid; they need no image files and stay sharp on any display.
"""

from functools import lru_cache

import customtkinter as ctk
from PIL import Image, ImageDraw

COLOR_BG = ("#f8f9fc", "#0f1319")
COLOR_SIDEBAR_BG = ("#eff2f7", "#0b0e13")
COLOR_CARD = ("#ffffff", "#171c25")
COLOR_BORDER = ("#e2e7ee", "#262e3b")
COLOR_FIELD = ("#f3f5f9", "#10151d")
COLOR_TEXT = ("#192231", "#f1f5f9")
COLOR_TEXT_SOFT = ("#5a6679", "#a3afc0")
COLOR_TEXT_FAINT = ("#66728a", "#8592a6")
COLOR_PRIMARY = ("#075dd8", "#2f7cf0")
COLOR_PRIMARY_HOVER = ("#064cb1", "#1f68d6")
COLOR_PRIMARY_TEXT = ("#075dd8", "#82b1ff")
COLOR_PRIMARY_SOFT = ("#eaf2ff", "#17294a")
COLOR_PRIMARY_SOFT_HOVER = ("#d8e7ff", "#1e3560")
COLOR_NAV_ACTIVE = ("#e2eaf5", "#182740")
COLOR_NAV_HOVER = ("#e6ebf3", "#151b25")
COLOR_MUTED = ("#e9edf4", "#222a36")
COLOR_MUTED_HOVER = ("#dde4ee", "#2c3645")
COLOR_BADGE = ("#dde5ef", "#263042")
COLOR_ON_PRIMARY = ("#ffffff", "#ffffff")
COLOR_GREEN = ("#16734c", "#5fd3a0")
COLOR_GREEN_SOFT = ("#e8f4ed", "#12312a")
COLOR_AMBER = ("#8f5600", "#f5c064")
COLOR_AMBER_SOFT = ("#fff2d8", "#3a2b10")
COLOR_RED = ("#b3202c", "#ff8f8f")
COLOR_RED_SOFT = ("#fdecec", "#3d1a1d")
COLOR_SWITCH_ON = ("#16734c", "#2a9d6c")
COLOR_SWITCH_OFF = ("#8995a6", "#4a5566")
COLOR_OVERLAY = ("#bcc2cc", "#07090d")

FONT = "Segoe UI"

# Longest text line, in pixels, that fits a card at the minimum window size
WRAP = 560

# tone -> (text, background)
TONES = {
    "blue": (COLOR_PRIMARY_TEXT, COLOR_PRIMARY_SOFT),
    "green": (COLOR_GREEN, COLOR_GREEN_SOFT),
    "amber": (COLOR_AMBER, COLOR_AMBER_SOFT),
    "red": (COLOR_RED, COLOR_RED_SOFT),
    "neutral": (COLOR_TEXT_SOFT, COLOR_FIELD),
}

# button kind -> (background, hover, text, border)
_BUTTONS = {
    "primary": (COLOR_PRIMARY, COLOR_PRIMARY_HOVER, COLOR_ON_PRIMARY, None),
    "soft": (COLOR_PRIMARY_SOFT, COLOR_PRIMARY_SOFT_HOVER, COLOR_PRIMARY_TEXT, None),
    "muted": (COLOR_MUTED, COLOR_MUTED_HOVER, COLOR_TEXT_SOFT, None),
    "outline": (COLOR_CARD, COLOR_MUTED, COLOR_TEXT, COLOR_BORDER),
    "danger": (COLOR_CARD, COLOR_RED_SOFT, COLOR_RED, COLOR_BORDER),
}

# Shapes: ("line", points) | ("circle", cx, cy, r) | ("rect", x0, y0, x1, y1, radius)
#         | ("arc", cx, cy, r, start, end)   angles in degrees, clockwise from 3 o'clock
_ICONS = {
    "folder": [("line", [(3, 18), (3, 6), (4, 5), (9, 5), (11, 8), (20, 8), (21, 9), (21, 18), (20, 19), (4, 19), (3, 18)])],
    "grid": [("rect", 3, 3, 10, 10, 1), ("rect", 14, 3, 21, 10, 1), ("rect", 3, 14, 10, 21, 1), ("rect", 14, 14, 21, 21, 1)],
    "clipboard": [("rect", 4, 4, 20, 22, 2), ("rect", 8, 2, 16, 6, 1), ("line", [(8, 12), (16, 12)]), ("line", [(8, 16), (14, 16)])],
    "sliders": [("line", [(3, 7), (6, 7)]), ("circle", 8, 7, 2), ("line", [(10, 7), (21, 7)]),
                ("line", [(3, 17), (14, 17)]), ("circle", 16, 17, 2), ("line", [(18, 17), (21, 17)])],
    "table": [("rect", 3, 4, 21, 20, 2), ("line", [(3, 9), (21, 9)]), ("line", [(12, 9), (12, 20)])],
    "history": [("arc", 12, 12, 9, 200, 510), ("line", [(3, 4), (3, 9), (8, 9)]), ("line", [(12, 7), (12, 12), (15, 14)])],
    "activity": [("line", [(2, 12), (6, 12), (9, 4), (15, 20), (18, 12), (22, 12)])],
    "gear": [("circle", 12, 12, 3), ("circle", 12, 12, 7)] + [
        ("line", [(12 + 7 * x, 12 + 7 * y), (12 + 10 * x, 12 + 10 * y)])
        for x, y in ((1, 0), (.71, .71), (0, 1), (-.71, .71), (-1, 0), (-.71, -.71), (0, -1), (.71, -.71))],
    "check": [("line", [(4, 12), (10, 18), (20, 6)])],
    "clock": [("circle", 12, 12, 9), ("line", [(12, 7), (12, 12), (15, 14)])],
    "shield": [("line", [(12, 2), (20, 5), (20, 12), (17, 18), (12, 22), (7, 18), (4, 12), (4, 5), (12, 2)]),
               ("line", [(8, 12), (11, 15), (16, 9)])],
    "arrow": [("line", [(4, 12), (20, 12)]), ("line", [(14, 6), (20, 12), (14, 18)])],
    "undo": [("line", [(9, 4), (4, 9), (9, 14)]), ("line", [(4, 9), (15, 9)]), ("arc", 15, 14, 5, 270, 450)],
    "refresh": [("arc", 12, 12, 9, 30, 330), ("line", [(21, 3), (21, 8), (16, 8)])],
    "file": [("line", [(14, 2), (5, 2), (5, 22), (19, 22), (19, 7), (14, 2), (14, 7), (19, 7)]),
             ("line", [(9, 12), (15, 12)]), ("line", [(9, 16), (15, 16)])],
    "sparkle": [("line", [(12, 3), (14, 10), (21, 12), (14, 14), (12, 21), (10, 14), (3, 12), (10, 10), (12, 3)])],
    "alert": [("circle", 12, 12, 9), ("line", [(12, 7), (12, 13)]), ("line", [(12, 16.5), (12, 17)])],
}


def _draw(name: str, color: str, pixels: int) -> Image.Image:
    size = pixels * 4  # drawn large, then reduced, for smooth edges
    unit, width = size / 24, max(1, round(size / 24 * 1.9))
    image = Image.new("RGBA", (size, size), color + "00")
    draw = ImageDraw.Draw(image)

    def dot(x, y):
        r = width / 2
        draw.ellipse((x - r, y - r, x + r, y + r), fill=color)

    for kind, *args in _ICONS[name]:
        if kind == "line":
            points = [(x * unit, y * unit) for x, y in args[0]]
            draw.line(points, fill=color, width=width)
            for point in points:
                dot(*point)
        elif kind == "rect":
            x0, y0, x1, y1, radius = (v * unit for v in args)
            h = width / 2
            draw.rounded_rectangle((x0 - h, y0 - h, x1 + h, y1 + h), radius + h, outline=color, width=width)
        else:
            cx, cy, r = (v * unit for v in args[:3])
            r += width / 2
            start, end = args[3:] or (0, 360)
            draw.arc((cx - r, cy - r, cx + r, cy + r), start, end, fill=color, width=width)
    return image.resize((pixels, pixels), Image.LANCZOS)


@lru_cache(maxsize=None)
def icon(name: str, color=COLOR_TEXT_SOFT, size: int = 16) -> ctk.CTkImage:
    return ctk.CTkImage(_draw(name, color[0], size * 3), _draw(name, color[1], size * 3), (size, size))


def font(size: int = 13, bold: bool = False) -> ctk.CTkFont:
    return ctk.CTkFont(family=FONT, size=size, weight="bold" if bold else "normal")


def label(parent, text: str = "", size: int = 13, bold: bool = False, color=COLOR_TEXT, **kw) -> ctk.CTkLabel:
    kw.setdefault("height", size + 7)
    kw.setdefault("anchor", "w")
    kw.setdefault("justify", "left")
    return ctk.CTkLabel(parent, text=text, font=font(size, bold), text_color=color, **kw)


def row(parent, **kw) -> ctk.CTkFrame:
    """Invisible container."""
    return ctk.CTkFrame(parent, fg_color="transparent", corner_radius=0, **kw)


def card(parent, **kw) -> ctk.CTkFrame:
    return ctk.CTkFrame(parent, fg_color=COLOR_CARD, border_color=COLOR_BORDER, border_width=1, corner_radius=10, **kw)


def line(parent) -> ctk.CTkFrame:
    return ctk.CTkFrame(parent, height=1, corner_radius=0, fg_color=COLOR_BORDER, bg_color=COLOR_BORDER)


def button(parent, text: str, command, kind: str = "outline", icon_name: str | None = None, **kw) -> ctk.CTkButton:
    kw = {"height": 32, "width": 20, "corner_radius": 7, "font": font(12, True), **kw}
    # CTkButton has no side padding of its own beyond the corner radius
    widget = ctk.CTkButton(parent, text=f" {text} ", command=command, **kw)
    style_button(widget, kind, icon_name)
    return widget


def style_button(widget: ctk.CTkButton, kind: str, icon_name: str | None = None) -> None:
    background, hover, text, border = _BUTTONS[kind]
    widget.configure(fg_color=background, hover_color=hover, text_color=text,
                     border_width=1 if border else 0, border_color=border or background)
    if icon_name:
        widget.configure(image=icon(icon_name, text, 14))


def pill(parent, text: str, tone: str = "neutral", dot: bool = False) -> ctk.CTkFrame:
    """Small status tag. Its text can be changed through ``.label``."""
    text_color, background = TONES[tone]
    frame = ctk.CTkFrame(parent, fg_color=background, corner_radius=7)
    frame.label = label(frame, f"●  {text}" if dot else text, 11, True, text_color, height=18)
    frame.label.pack(padx=9, pady=3)
    return frame


def tile(parent, icon_name: str, tone: str = "blue", size: int = 32) -> ctk.CTkFrame:
    """Icon on a tinted square."""
    text_color, background = TONES[tone]
    frame = ctk.CTkFrame(parent, width=size, height=size, corner_radius=7, fg_color=background)
    ctk.CTkLabel(frame, text="", image=icon(icon_name, text_color, size // 2), width=size // 2,
                 height=size // 2).place(relx=0.5, rely=0.5, anchor="center")
    return frame


def logo(parent, size: int = 36) -> ctk.CTkFrame:
    frame = ctk.CTkFrame(parent, width=size, height=size, corner_radius=8, fg_color=COLOR_PRIMARY)
    ctk.CTkLabel(frame, text="", image=icon("folder", COLOR_ON_PRIMARY, size // 2), width=size // 2,
                 height=size // 2).place(relx=0.5, rely=0.5, anchor="center")
    return frame


def field(parent, icon_name: str | None = None, **kw) -> tuple[ctk.CTkFrame, ctk.CTkEntry]:
    """Text box, optionally with an icon inside it. Lay out the frame; read the entry."""
    frame = ctk.CTkFrame(parent, fg_color=COLOR_FIELD, border_color=COLOR_BORDER, border_width=1, corner_radius=7)
    if icon_name:
        ctk.CTkLabel(frame, text="", image=icon(icon_name, COLOR_TEXT_SOFT, 15), width=15, height=15).pack(
            side="left", padx=(12, 0))
    entry = ctk.CTkEntry(frame, height=30, border_width=0, corner_radius=0, fg_color=COLOR_FIELD,
                         text_color=COLOR_TEXT, placeholder_text_color=COLOR_TEXT_FAINT, font=font(12), **kw)
    entry.pack(side="left", fill="x", expand=True, padx=(5, 8), pady=2)
    entry.bind("<FocusIn>", lambda _e: frame.configure(border_color=COLOR_PRIMARY), add="+")
    entry.bind("<FocusOut>", lambda _e: frame.configure(border_color=COLOR_BORDER), add="+")
    return frame, entry


def _draw_switch(on: bool, track: str) -> Image.Image:
    scale = 12  # 34x20, drawn large, then reduced
    image = Image.new("RGBA", (34 * scale, 20 * scale), track + "00")
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, 34 * scale - 1, 20 * scale - 1), 10 * scale, fill=track)
    left = 17 if on else 3
    draw.ellipse((left * scale, 3 * scale, (left + 14) * scale, 17 * scale), fill="#ffffff")
    return image.resize((34 * 3, 20 * 3), Image.LANCZOS)


@lru_cache(maxsize=None)
def _switch_image(on: bool) -> ctk.CTkImage:
    track = COLOR_SWITCH_ON if on else COLOR_SWITCH_OFF
    return ctk.CTkImage(_draw_switch(on, track[0]), _draw_switch(on, track[1]), (34, 20))


class Switch(ctk.CTkLabel):
    """On/off switch with the knob inside the track, which CTkSwitch cannot draw."""

    def __init__(self, parent, on: bool = False, command=None):
        super().__init__(parent, text="", image=_switch_image(on), width=34, height=20, cursor="hand2")
        self._on, self._command = on, command
        self.bind("<Button-1>", lambda _e: self.toggle())

    def get(self) -> bool:
        return self._on

    def toggle(self):
        self._on = not self._on
        self.configure(image=_switch_image(self._on))
        if self._command:
            self._command(self._on)


class Segmented(ctk.CTkFrame):
    """Row of choices with the current one raised."""

    def __init__(self, parent, values: list[str], variable: ctk.StringVar, command):
        super().__init__(parent, fg_color=COLOR_MUTED, corner_radius=8)
        self._variable, self._command = variable, command
        self._buttons = {}
        for value in values:
            self._buttons[value] = ctk.CTkButton(self, text=value, width=20, height=28, corner_radius=6,
                                                 font=font(12, True), command=lambda v=value: self._choose(v))
            self._buttons[value].pack(side="left", padx=3, pady=3)
        self._paint()

    def _choose(self, value: str):
        self._variable.set(value)
        self._paint()
        self._command(value)

    def _paint(self):
        for value, widget in self._buttons.items():
            on = value == self._variable.get()
            widget.configure(fg_color=COLOR_CARD if on else "transparent",
                             hover_color=COLOR_CARD if on else COLOR_MUTED_HOVER,
                             text_color=COLOR_PRIMARY_TEXT if on else COLOR_TEXT_SOFT)


class ScrollArea(ctk.CTkScrollableFrame):
    """Scrollable list whose scrollbar only shows when there is something to scroll."""

    def __init__(self, parent):
        super().__init__(parent, fg_color="transparent", corner_radius=0,
                         scrollbar_button_color=COLOR_MUTED_HOVER, scrollbar_button_hover_color=COLOR_SWITCH_OFF)
        self.grid_columnconfigure(0, weight=1)
        self._parent_canvas.configure(yscrollcommand=self._on_scroll)

    def _on_scroll(self, first, last):
        self._scrollbar.set(first, last)
        if float(first) <= 0 and float(last) >= 1:
            self._scrollbar.grid_remove()
        else:
            self._scrollbar.grid()

    def clear(self):
        for widget in self.winfo_children():
            widget.destroy()
