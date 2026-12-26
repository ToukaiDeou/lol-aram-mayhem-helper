"""Unified Hextech visual design system for ARAM: Mayhem & TFT Helper."""
import ctypes
from ctypes import wintypes
import tkinter as tk
from tkinter import ttk

# ── Hextech Color Palette ────────────────────────────────────────────────────
BG_DEEP = "#070E18"         # Window canvas & recessed wells
BG_HEADER = "#0A1422"       # Top command bar & table headers
BG_SURFACE = "#0D1826"      # Active tab body & secondary containers
BG_CARD = "#112033"         # Elevated cards, table even rows, text boxes
BG_CARD_ALT = "#15263B"     # Table odd rows & hover surfaces
BG_INPUT = "#0A1522"        # Combobox / Entry background
BG_BUTTON = "#162A40"       # Default button fill
BG_BUTTON_HOVER = "#1F3B58" # Default button hover
BG_BUTTON_PRESS = "#112133" # Default button pressed
BG_CTA = "#164A56"          # Primary arcane teal button
BG_CTA_HOVER = "#1D6170"    # Primary arcane teal hover
BG_GOLD_BTN = "#3A2F18"     # Primary burnished gold button
BG_GOLD_HOVER = "#4E3F20"   # Primary burnished gold hover

BORDER_SUBTLE = "#1E344B"   # Subtle 1px structural hairline
BORDER_ACCENT = "#2D4C6B"   # Stronger interactive border
BORDER_GOLD = "#C8AA6E"     # Signature Hextech gold trim
GOLD_BRIGHT = "#F3D999"     # Headings, active accents, S+/SS grades
GOLD_DIM = "#8E7342"        # Muted gold dividers & icons
CYAN = "#0AC8B9"            # Arcane Hextech teal accent
CYAN_BRIGHT = "#6CE9DC"     # High-contrast teal metrics

TEXT_PRIMARY = "#ECF2F7"    # Main readable body copy
TEXT_SECONDARY = "#9BB1C2"  # Secondary labels & metadata
TEXT_DIM = "#6B8397"        # Footnotes & disabled text

# Semantic status & tier colors
GRADE_COLORS = {
    "S+": "#FFD86B",
    "SS": "#FFD86B",
    "S": "#6CE9DC",
    "A": "#86E2A8",
    "B": "#94B8DB",
    "C": "#8498AB",
    "—": "#6B8397",
}
WARN_BG = "#2A1816"
WARN_BORDER = "#B95D42"
WARN_FG = "#FFB494"

FONT_FAMILY = "Microsoft YaHei UI"

_dwmapi = getattr(ctypes, "windll", None)
if _dwmapi is not None:
    try:
        _dwm_set_attr = ctypes.windll.dwmapi.DwmSetWindowAttribute
        _user32 = ctypes.windll.user32
        _user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        _user32.GetAncestor.restype = wintypes.HWND
    except Exception:
        _dwm_set_attr = None
else:
    _dwm_set_attr = None


def style_titlebar(window, caption_rgb=(10, 20, 34), border_rgb=(30, 52, 75)):
    """Enable dark native title bar & custom Hextech caption tint on Win10/11."""
    if _dwm_set_attr is None:
        return
    try:
        window.update_idletasks()
        hwnd = wintypes.HWND(_user32.GetAncestor(window.winfo_id(), 2))
        if not hwnd.value:
            return
        dark = ctypes.c_int(1)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (Win11 / Win10 1903)
            _dwm_set_attr(hwnd, attr, ctypes.byref(dark), ctypes.sizeof(dark))
        # DWMWA_CAPTION_COLOR = 35, DWMWA_BORDER_COLOR = 34 (COLORREF = 0x00BBGGRR)
        r, g, b = caption_rgb
        cap = ctypes.c_int(r | (g << 8) | (b << 16))
        _dwm_set_attr(hwnd, 35, ctypes.byref(cap), ctypes.sizeof(cap))
        br, bg, bb = border_rgb
        bdr = ctypes.c_int(br | (bg << 8) | (bb << 16))
        _dwm_set_attr(hwnd, 34, ctypes.byref(bdr), ctypes.sizeof(bdr))
    except Exception:
        pass


def configure_theme(root):
    """Apply a cohesive Hextech dark-gold ttk theme and dark combobox popdowns."""
    root.configure(bg=BG_DEEP)
    # Dark styling for Tk Combobox dropdown listboxes
    root.option_add("*TCombobox*Listbox.background", BG_CARD)
    root.option_add("*TCombobox*Listbox.foreground", TEXT_PRIMARY)
    root.option_add("*TCombobox*Listbox.selectBackground", "#1B4658")
    root.option_add("*TCombobox*Listbox.selectForeground", GOLD_BRIGHT)
    root.option_add("*TCombobox*Listbox.font", (FONT_FAMILY, 9))

    style = ttk.Style(root)
    style.theme_use("clam")

    # Base defaults
    style.configure(
        ".",
        font=(FONT_FAMILY, 9),
        background=BG_SURFACE,
        foreground=TEXT_PRIMARY,
        bordercolor=BORDER_SUBTLE,
        darkcolor=BORDER_SUBTLE,
        lightcolor=BORDER_SUBTLE,
        troughcolor=BG_DEEP,
        focuscolor=CYAN,
    )

    # Frame variants
    style.configure("TFrame", background=BG_SURFACE)
    style.configure("Deep.TFrame", background=BG_DEEP)
    style.configure("Header.TFrame", background=BG_HEADER)
    style.configure("Card.TFrame", background=BG_CARD)
    style.configure("Warn.TFrame", background=WARN_BG)

    # Label variants
    style.configure("TLabel", background=BG_SURFACE, foreground=TEXT_PRIMARY)
    style.configure("Deep.TLabel", background=BG_DEEP, foreground=TEXT_PRIMARY)
    style.configure("Header.TLabel", background=BG_HEADER, foreground=GOLD_BRIGHT)
    style.configure("HeaderMuted.TLabel", background=BG_HEADER, foreground=TEXT_SECONDARY)
    style.configure("Card.TLabel", background=BG_CARD, foreground=TEXT_PRIMARY)
    style.configure("CardTitle.TLabel", background=BG_CARD, foreground=GOLD_BRIGHT,
                    font=(FONT_FAMILY, 10, "bold"))
    style.configure("CardMuted.TLabel", background=BG_CARD, foreground=TEXT_SECONDARY)
    style.configure("Muted.TLabel", background=BG_SURFACE, foreground=TEXT_SECONDARY)
    style.configure("Gold.TLabel", background=BG_SURFACE, foreground=GOLD_BRIGHT,
                    font=(FONT_FAMILY, 10, "bold"))
    style.configure("Cyan.TLabel", background=BG_CARD, foreground=CYAN_BRIGHT,
                    font=(FONT_FAMILY, 9, "bold"))
    style.configure("Warn.TLabel", background=WARN_BG, foreground=WARN_FG)

    # Buttons — crisp flat Hextech surfaces with hover & active feedback
    style.configure(
        "TButton",
        background=BG_BUTTON,
        foreground=TEXT_PRIMARY,
        bordercolor=BORDER_ACCENT,
        lightcolor=BORDER_ACCENT,
        darkcolor=BORDER_SUBTLE,
        borderwidth=1,
        relief="flat",
        padding=(10, 5),
        font=(FONT_FAMILY, 9),
    )
    style.map(
        "TButton",
        background=[("disabled", "#0E1B29"), ("pressed", BG_BUTTON_PRESS), ("active", BG_BUTTON_HOVER)],
        foreground=[("disabled", TEXT_DIM), ("active", "#FFFFFF")],
        bordercolor=[("active", BORDER_GOLD), ("disabled", BORDER_SUBTLE)],
    )

    style.configure(
        "Accent.TButton",
        background=BG_CTA,
        foreground="#EAFBF9",
        bordercolor=CYAN,
        lightcolor=CYAN,
        darkcolor="#0E6D68",
        borderwidth=1,
        relief="flat",
        padding=(12, 5),
        font=(FONT_FAMILY, 9, "bold"),
    )
    style.map(
        "Accent.TButton",
        background=[("disabled", "#0E242B"), ("pressed", "#113B45"), ("active", BG_CTA_HOVER)],
        foreground=[("disabled", TEXT_DIM), ("active", "#FFFFFF")],
        bordercolor=[("active", CYAN_BRIGHT), ("disabled", BORDER_SUBTLE)],
    )

    style.configure(
        "Gold.TButton",
        background=BG_GOLD_BTN,
        foreground=GOLD_BRIGHT,
        bordercolor=BORDER_GOLD,
        lightcolor=BORDER_GOLD,
        darkcolor=GOLD_DIM,
        borderwidth=1,
        relief="flat",
        padding=(12, 5),
        font=(FONT_FAMILY, 9, "bold"),
    )
    style.map(
        "Gold.TButton",
        background=[("disabled", "#1C1A16"), ("pressed", "#2C2312"), ("active", BG_GOLD_HOVER)],
        foreground=[("disabled", TEXT_DIM), ("active", "#FFF2C8")],
        bordercolor=[("active", GOLD_BRIGHT), ("disabled", BORDER_SUBTLE)],
    )

    style.configure(
        "Ghost.TButton",
        background=BG_HEADER,
        foreground=TEXT_SECONDARY,
        bordercolor=BORDER_SUBTLE,
        lightcolor=BORDER_SUBTLE,
        darkcolor=BORDER_SUBTLE,
        borderwidth=1,
        relief="flat",
        padding=(9, 4),
        font=(FONT_FAMILY, 9),
    )
    style.map(
        "Ghost.TButton",
        background=[("pressed", BG_DEEP), ("active", BG_CARD_ALT)],
        foreground=[("active", GOLD_BRIGHT)],
        bordercolor=[("active", BORDER_GOLD)],
    )

    # Checkbutton
    style.configure(
        "TCheckbutton",
        background=BG_CARD,
        foreground=TEXT_PRIMARY,
        indicatorbackground=BG_INPUT,
        indicatorforeground=CYAN_BRIGHT,
        bordercolor=BORDER_ACCENT,
        padding=(2, 3),
    )
    style.map(
        "TCheckbutton",
        background=[("active", BG_CARD)],
        foreground=[("active", GOLD_BRIGHT)],
        indicatorbackground=[("selected", "#13474D"), ("active", BG_CARD_ALT)],
        indicatorforeground=[("selected", CYAN_BRIGHT)],
    )

    # Entry & Combobox — crisp light text on dark obsidian input!
    style.configure(
        "TEntry",
        fieldbackground=BG_INPUT,
        foreground=TEXT_PRIMARY,
        insertcolor=GOLD_BRIGHT,
        bordercolor=BORDER_ACCENT,
        lightcolor=BORDER_ACCENT,
        darkcolor=BORDER_SUBTLE,
        padding=(6, 4),
    )
    style.map(
        "TEntry",
        bordercolor=[("focus", CYAN), ("active", BORDER_GOLD)],
        fieldbackground=[("disabled", BG_SURFACE)],
    )

    style.configure(
        "TCombobox",
        fieldbackground=BG_INPUT,
        background=BG_BUTTON,
        foreground=TEXT_PRIMARY,
        arrowcolor=GOLD_BRIGHT,
        bordercolor=BORDER_ACCENT,
        lightcolor=BORDER_ACCENT,
        darkcolor=BORDER_SUBTLE,
        selectbackground="#1B4658",
        selectforeground=GOLD_BRIGHT,
        padding=(6, 4),
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", BG_INPUT), ("disabled", BG_SURFACE)],
        foreground=[("readonly", TEXT_PRIMARY), ("disabled", TEXT_DIM)],
        background=[("active", BG_BUTTON_HOVER), ("readonly", BG_BUTTON)],
        arrowcolor=[("active", "#FFFFFF"), ("disabled", TEXT_DIM)],
        bordercolor=[("focus", CYAN), ("active", BORDER_GOLD)],
    )

    # Notebook — sleek dark Hextech tab bar with burnished gold active accent
    style.configure(
        "TNotebook",
        background=BG_DEEP,
        bordercolor=BORDER_SUBTLE,
        lightcolor=BORDER_SUBTLE,
        darkcolor=BG_DEEP,
        borderwidth=0,
        tabmargins=(0, 0, 0, 0),
    )
    style.configure(
        "TNotebook.Tab",
        background=BG_HEADER,
        foreground=TEXT_SECONDARY,
        bordercolor=BORDER_SUBTLE,
        lightcolor=BORDER_SUBTLE,
        darkcolor=BG_DEEP,
        padding=(18, 8),
        borderwidth=1,
        font=(FONT_FAMILY, 9, "bold"),
    )
    style.map(
        "TNotebook.Tab",
        background=[("selected", BG_SURFACE), ("active", BG_CARD)],
        foreground=[("selected", GOLD_BRIGHT), ("active", TEXT_PRIMARY)],
        bordercolor=[("selected", BORDER_GOLD), ("active", BORDER_ACCENT)],
        lightcolor=[("selected", BORDER_GOLD), ("active", BORDER_ACCENT)],
        darkcolor=[("selected", BORDER_SUBTLE), ("active", BG_DEEP)],
        expand=[("selected", (0, 2, 0, 0))],
    )

    # Treeview — generous row height, clean header, crisp selection highlight
    style.configure(
        "Treeview",
        background=BG_CARD,
        fieldbackground=BG_CARD,
        foreground=TEXT_PRIMARY,
        bordercolor=BORDER_SUBTLE,
        lightcolor=BORDER_SUBTLE,
        darkcolor=BORDER_SUBTLE,
        borderwidth=1,
        relief="flat",
        rowheight=30,
        font=(FONT_FAMILY, 9),
    )
    style.map(
        "Treeview",
        background=[("selected", "#194055")],
        foreground=[("selected", "#FFFFFF")],
    )
    style.configure(
        "Treeview.Heading",
        background=BG_HEADER,
        foreground=GOLD_BRIGHT,
        bordercolor=BORDER_SUBTLE,
        lightcolor=BORDER_SUBTLE,
        darkcolor=BORDER_SUBTLE,
        relief="flat",
        padding=(6, 6),
        font=(FONT_FAMILY, 9, "bold"),
    )
    style.map(
        "Treeview.Heading",
        background=[("active", "#15263B")],
        foreground=[("active", "#FFF0C2")],
    )

    # Dark slim scrollbars
    style.configure(
        "Vertical.TScrollbar",
        background="#213A52",
        troughcolor=BG_DEEP,
        bordercolor=BG_DEEP,
        arrowcolor=TEXT_SECONDARY,
        lightcolor="#213A52",
        darkcolor="#213A52",
        gripcount=0,
        arrowsize=11,
    )
    style.map(
        "Vertical.TScrollbar",
        background=[("pressed", CYAN), ("active", "#2E5070")],
        arrowcolor=[("active", GOLD_BRIGHT)],
    )

    # PanedWindow sash
    style.configure("TPanedwindow", background=BG_SURFACE)
    style.configure("Sash", sashthickness=5, sashrelief="flat", background=BORDER_SUBTLE)

    return style


def make_card(parent, pad=(12, 10), border=BORDER_SUBTLE, bg=BG_CARD):
    """Create a crisp 1px-bordered Hextech card container and return (outer, inner)."""
    outer = tk.Frame(parent, bg=border, bd=0, highlightthickness=0)
    inner = ttk.Frame(outer, style="Card.TFrame", padding=pad)
    if bg != BG_CARD:
        inner = tk.Frame(outer, bg=bg, bd=0, highlightthickness=0, padx=pad[0], pady=pad[1])
    inner.pack(fill="both", expand=True, padx=1, pady=1)
    return outer, inner


def style_treeview_tags(tree):
    """Register standard Hextech zebra & semantic color tags on a Treeview."""
    tree.tag_configure("even", background=BG_CARD)
    tree.tag_configure("odd", background=BG_CARD_ALT)
    tree.tag_configure("me", background="#1A3244", foreground=GOLD_BRIGHT)
    tree.tag_configure("pinned", background="#24291E", foreground=GOLD_BRIGHT)
    tree.tag_configure("hidden_row", background=BG_CARD, foreground=TEXT_DIM)
    for grade, color in GRADE_COLORS.items():
        tree.tag_configure(f"grade_{grade}", foreground=color)
