"""PRTS-inspired desktop and HUD visual primitives."""
import ctypes
from ctypes import wintypes
import tkinter as tk
from tkinter import ttk

BG_DEEP = "#111214"
BG_HEADER = "#17191C"
BG_SURFACE = "#1A1C20"
BG_CARD = "#212429"
BG_CARD_ALT = "#262A30"
BG_INPUT = "#15171A"
BG_BUTTON = "#2A2E35"
BG_BUTTON_HOVER = "#353B44"
BG_BUTTON_PRESS = "#1C1F24"
BG_SELECTED = "#154460"

AK_BLUE = BG_CTA = CYAN = "#0098DC"
AK_CYAN = CYAN_BRIGHT = "#22BBFF"
AK_YELLOW = BORDER_GOLD = GOLD_BRIGHT = "#FFD200"
AK_ORANGE = WARN_BORDER = "#FF5A1F"
AK_GREEN = "#4CE08A"
BG_CTA_HOVER = "#00A7EF"
BG_GOLD_BTN = "#38321B"
BG_GOLD_HOVER = "#51451A"
GOLD_DIM = "#B89600"
BORDER_SUBTLE = "#30353E"
BORDER_ACCENT = "#464E5A"
TEXT_PRIMARY = "#F2F4F7"
TEXT_SECONDARY = "#A4ACB6"
TEXT_DIM = "#6E7681"
GRADE_COLORS = {
    "S+": AK_YELLOW, "SS": AK_YELLOW, "S": AK_CYAN, "A": AK_GREEN,
    "B": "#8AB4E8", "C": "#87909B", "—": TEXT_DIM,
}
WARN_BG = "#321F1A"
WARN_FG = "#FF6E4A"
FONT_FAMILY = "Microsoft YaHei UI"
FONT_MONO = "Consolas"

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


def style_titlebar(window, caption_rgb=(23, 25, 28), border_rgb=(62, 68, 78)):
    """Enable dark native title bar & graphite caption tint on Win10/11."""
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


def _notebook_tabs(root, style):
    """Stretch only the middle of each tab, preserving the square 3px rule."""
    def face(fill, rule):
        image = tk.PhotoImage(master=root, width=12, height=12)
        image.put(fill, to=(0, 0, 11, 12))
        image.put(rule, to=(0, 9, 11, 12))
        return image

    if "Terminal.tab" not in style.element_names():
        root._tab_faces = normal, hover, selected = (
            face(BG_HEADER, BORDER_SUBTLE), face(BG_BUTTON_HOVER, AK_CYAN), face(BG_BUTTON, AK_YELLOW))
        style.element_create("Terminal.tab", "image", normal, ("selected", selected), ("active", hover),
                             border=(1, 1, 2, 3), sticky="nsew")
    style.layout("TNotebook.Tab", [
        ("Terminal.tab", {"sticky": "nsew", "children": [
            ("Notebook.padding", {"sticky": "nsew", "children": [
                ("Notebook.label", {"sticky": ""})]})]})])
    style.configure("TNotebook", background=BG_DEEP, borderwidth=0, tabmargins=0,
                    lightcolor=BG_SURFACE, darkcolor=BG_SURFACE, bordercolor=BG_SURFACE)
    style.configure("TNotebook.Tab", padding=(32, 5, 32, 6), font=(FONT_FAMILY, -15, "bold"),
                    foreground=TEXT_SECONDARY)
    style.map("TNotebook.Tab", foreground=[("selected", "#FFFFFF"), ("active", AK_CYAN)],
              padding=[], expand=[("selected", (0, 0, 0, 0))])


def configure_theme(root):
    """Keep the desktop controls in physical pixels like the 880 × 680 client."""
    root.configure(bg=BG_DEEP)
    for key, value in (("background", BG_CARD), ("foreground", TEXT_PRIMARY),
                       ("selectBackground", BG_SELECTED), ("selectForeground", "#FFFFFF"),
                       ("font", (FONT_FAMILY, -14))):
        root.option_add("*TCombobox*Listbox."+key, value)
    root.option_add("*TCombobox.font", (FONT_FAMILY, -14))
    root.option_add("*TEntry.font", (FONT_FAMILY, -14))
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", font=(FONT_FAMILY, -14), background=BG_SURFACE, foreground=TEXT_PRIMARY,
                    bordercolor=BORDER_SUBTLE, darkcolor=BORDER_SUBTLE, lightcolor=BORDER_SUBTLE,
                    troughcolor=BG_DEEP, focuscolor=AK_CYAN)
    for prefix, bg in (("", BG_SURFACE), ("Deep.", BG_DEEP), ("Header.", BG_HEADER),
                       ("Card.", BG_CARD), ("Warn.", WARN_BG)):
        style.configure(prefix+"TFrame", background=bg)
        style.configure(prefix+"TLabel", background=bg, foreground=WARN_FG if prefix == "Warn." else TEXT_PRIMARY)
    for prefix, bg in (("", BG_SURFACE), ("Card", BG_CARD), ("Header", BG_HEADER)):
        style.configure(prefix+"Muted.TLabel", background=bg, foreground=TEXT_SECONDARY)
    style.configure("CardTitle.TLabel", background=BG_CARD, foreground=TEXT_PRIMARY,
                    font=(FONT_FAMILY, -16, "bold"))
    style.configure("Gold.TLabel", background=BG_SURFACE, foreground=AK_YELLOW, font=(FONT_FAMILY, -16, "bold"))
    style.configure("Cyan.TLabel", background=BG_CARD, foreground=AK_CYAN, font=(FONT_FAMILY, -14, "bold"))

    for name, fill, edge, ink, hover, pressed, padding in (
        ("TButton", BG_BUTTON, BORDER_ACCENT, TEXT_PRIMARY, BG_BUTTON_HOVER, BG_BUTTON_PRESS, (10, 4)),
        ("Accent.TButton", AK_BLUE, AK_BLUE, "#FFFFFF", BG_CTA_HOVER, "#0076AC", (12, 4)),
        ("Gold.TButton", BG_GOLD_BTN, GOLD_DIM, AK_YELLOW, BG_GOLD_HOVER, BG_DEEP, (11, 4)),
        ("Ghost.TButton", BG_HEADER, BORDER_SUBTLE, TEXT_SECONDARY, BG_BUTTON_HOVER, BG_DEEP, (9, 4)),
    ):
        bold = name in ("Accent.TButton", "Gold.TButton")
        style.configure(name, background=fill, foreground=ink, bordercolor=edge,
                        lightcolor=fill, darkcolor=fill, borderwidth=1, relief="solid",
                        padding=padding, font=(FONT_FAMILY, -14, "bold" if bold else "normal"))
        states = [("disabled", BG_SURFACE), ("pressed", pressed), ("active", hover)]
        style.map(name, background=states, lightcolor=states, darkcolor=states,
                  foreground=[("disabled", TEXT_DIM), ("active", "#FFFFFF")],
                  bordercolor=[("disabled", BORDER_SUBTLE), ("active", AK_YELLOW if ink == AK_YELLOW else AK_CYAN)],
                  relief=[("pressed", "solid"), ("active", "solid")])

    style.configure("TCheckbutton", background=BG_CARD, foreground=TEXT_PRIMARY,
                    indicatorbackground=BG_INPUT, indicatorforeground="#FFFFFF",
                    bordercolor=BORDER_ACCENT, padding=(2, 2))
    style.map("TCheckbutton", background=[("active", BG_CARD)], foreground=[("active", AK_CYAN)],
              indicatorbackground=[("selected", AK_BLUE), ("active", BG_CARD_ALT)],
              indicatorforeground=[("selected", "#FFFFFF")])
    for name in ("TEntry", "TCombobox"):
        style.configure(name, fieldbackground=BG_INPUT, background=BG_BUTTON, foreground=TEXT_PRIMARY,
                        insertcolor=AK_CYAN, arrowcolor=TEXT_SECONDARY, bordercolor=BORDER_ACCENT,
                        lightcolor=BG_INPUT, darkcolor=BG_INPUT, padding=(6, 4),
                        selectbackground=BG_SELECTED, selectforeground="#FFFFFF")
        style.map(name, fieldbackground=[("disabled", BG_SURFACE), ("readonly", BG_INPUT)],
                  foreground=[("disabled", TEXT_SECONDARY), ("readonly", TEXT_PRIMARY)],
                  background=[("active", BG_BUTTON_HOVER), ("readonly", BG_BUTTON)],
                  arrowcolor=[("active", AK_CYAN), ("disabled", TEXT_DIM)],
                  bordercolor=[("focus", AK_CYAN), ("active", AK_BLUE)])

    _notebook_tabs(root, style)
    style.configure("Treeview", background=BG_CARD, fieldbackground=BG_CARD, foreground=TEXT_PRIMARY,
                    bordercolor=BORDER_SUBTLE, lightcolor=BG_CARD, darkcolor=BG_CARD,
                    borderwidth=0, relief="flat", rowheight=30, font=(FONT_FAMILY, -14))
    style.map("Treeview", background=[("selected", BG_SELECTED)], foreground=[("selected", "#FFFFFF")])
    style.configure("Treeview.Heading", background=BG_HEADER, foreground=TEXT_SECONDARY,
                    bordercolor=BORDER_SUBTLE, lightcolor=BG_HEADER, darkcolor=BG_HEADER,
                    relief="flat", padding=(4, 5), font=(FONT_FAMILY, -13, "bold"))
    style.map("Treeview.Heading", background=[("active", BG_BUTTON)], foreground=[("active", TEXT_PRIMARY)])
    style.configure("Vertical.TScrollbar", background=BORDER_ACCENT, troughcolor=BG_INPUT,
                    bordercolor=BG_INPUT, arrowcolor=TEXT_SECONDARY, lightcolor=BORDER_ACCENT,
                    darkcolor=BORDER_ACCENT, gripcount=0, arrowsize=12)
    style.map("Vertical.TScrollbar", background=[("pressed", AK_BLUE), ("active", TEXT_DIM)],
              arrowcolor=[("active", "#FFFFFF")])
    style.configure("TPanedwindow", background=BG_SURFACE)
    style.configure("Sash", sashthickness=6, sashrelief="flat", background=BORDER_SUBTLE)
    return style


def make_card(parent, pad=(12, 10), border=BORDER_SUBTLE, bg=BG_CARD, *, accent=AK_CYAN):
    """Square 1px frame with an optional inset identification stripe."""
    outer = tk.Frame(parent, bg=border, bd=0, highlightthickness=0)
    if accent:
        tk.Frame(outer, width=3, bg=accent).pack(side="left", fill="y", padx=(1, 0), pady=1)
    if bg == BG_CARD:
        inner = ttk.Frame(outer, style="Card.TFrame", padding=pad)
    else:
        inner = tk.Frame(outer, bg=bg, bd=0, highlightthickness=0, padx=pad[0], pady=pad[1])
    inner.pack(fill="both", expand=True, padx=(0 if accent else 1, 1), pady=1)
    return outer, inner


def style_treeview_tags(tree):
    """Register alternating row & semantic color tags on a Treeview."""
    tree.tag_configure("even", background=BG_CARD)
    tree.tag_configure("odd", background=BG_CARD_ALT)
    tree.tag_configure("me", background=BG_SELECTED, foreground=AK_CYAN)
    tree.tag_configure("pinned", background=BG_GOLD_BTN, foreground=GOLD_BRIGHT)
    tree.tag_configure("hidden_row", background=BG_CARD, foreground=TEXT_SECONDARY)
    for grade, color in GRADE_COLORS.items():
        tree.tag_configure(f"grade_{grade}", foreground=color)
