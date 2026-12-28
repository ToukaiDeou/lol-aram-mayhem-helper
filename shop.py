"""Shop visual evidence, debouncing and asynchronous official item artwork."""
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from io import BytesIO
from queue import Queue, Empty
import threading
import time

import cv2
import numpy as np
import requests
from PIL import Image, ImageGrab

from data_engine import atomic_write
from shop_capture import capture_rgb

MODES = ("打开商店时自动显示", "局内常驻贴边", "仅手动快捷键")


FRAME = (640, 360)
FOCUS_GRACE = .75


@dataclass(frozen=True)
class Evidence:
    box: tuple | None = None  # x, y, width, height in FRAME coordinates
    dark: float = 0.
    flat: float = 0.
    horizontal: float = 0.
    vertical: float = 0.
    icons: int = 0
    detected: bool = False
    keep: bool = False
    scoreboard: bool = False
    strong: bool = False


def _panels(flat):
    # Remove isolated pixels, then bridge text and thin seams between panes.
    mask = cv2.morphologyEx(flat.astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((11, 13), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if w < 166 or h < 112 or cv2.contourArea(contour) < w*h*.42:
            continue
        # Dark terrain can touch the frame. Trim sparse projections before
        # looking for the search bar, especially in a corner of the map.
        panel = mask[y:y+h, x:x+w]
        ys = np.flatnonzero(panel.mean(axis=1) >= .56)
        xs = np.flatnonzero(panel.mean(axis=0) >= .59)
        if len(ys) and len(xs):
            ys = max(np.split(ys, np.flatnonzero(np.diff(ys) > h*.12)+1), key=len)
            xs = max(np.split(xs, np.flatnonzero(np.diff(xs) > w*.12)+1), key=len)
            x, y = x+int(xs[0]), y+int(ys[0])
            w, h = int(np.ptp(xs))+1, int(np.ptp(ys))+1
        if w >= 166 and h >= 112 and 1.06 <= w/h <= 2.18:
            yield x, y, w, h


def _frames(lines):
    # On a dark death screen the map, recap and a large item tooltip can all
    # merge into one component. Match the shop's long top and bottom edges.
    rows = cv2.morphologyEx(lines, cv2.MORPH_OPEN, np.ones((1, 161), np.uint8),
                            borderType=cv2.BORDER_CONSTANT, borderValue=0)
    bars = sorted((cv2.boundingRect(c) for c in cv2.findContours(
        rows, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]), key=lambda b: -b[2])[:16]
    for x, y, w, t in bars:
        for a, b, u, v in bars:
            h = b+v//2-y-t//2
            if (h >= 112 and 1.19 <= w/h <= 1.85 and abs(x-a) <= .1*w
                    and abs(x+w-a-u) <= .11*w and t < 10 and v < 10):
                yield max(x, a), y+t//2, min(x+w, a+u)-max(x, a), h


def _regular_rows(mask, min_height=1):
    # Collapse thick strokes / item bands. Allow an extra header or footer.
    idx = np.flatnonzero(mask)
    if len(idx) < 4:
        return False
    groups = np.split(idx, np.flatnonzero(np.diff(idx) > 2)+1)
    centers = [(group[0]+group[-1])/2 for group in groups if len(group) >= min_height]
    h = len(mask)
    for i in range(len(centers)-3):
        if centers[i+3] < .55*h:
            continue
        steps = np.diff(centers[i:i+4])
        if .11*h <= steps.mean() <= .23*h and np.ptp(steps) <= .045*h:
            return True
    return False


def _scoreboard(lines, art, cols, rgb):
    h, w = lines.shape
    left, right = slice(int(.04*w), int(.48*w)), slice(int(.52*w), int(.96*w))
    # Short runs survive interrupted player separators. Require matching
    # heights on both sides, unlike an item grid ending at the build tree.
    short = cv2.morphologyEx(lines, cv2.MORPH_OPEN, np.ones((1, int(.075*w)), np.uint8))

    def paired(mask, fraction):
        a = mask[:, left].mean(axis=1) >= fraction
        b = mask[:, right].mean(axis=1) >= fraction
        return a & b

    separators = paired(short, .39)
    items = paired(art, .105)
    ruled = _regular_rows(separators)
    equipped = _regular_rows(items, max(3, h//40))
    if not (ruled or equipped):
        return False
    # Symmetric team headers can be dim or entirely absent. Also accept
    # a centre divider / gutter or both independent repeating structures.
    head = rgb[:h//4].astype(np.int16)
    tint = head[:, :, 2] - head[:, :, 0]
    teams = ((tint[:, left] > 48).mean(axis=1) > .3) & ((tint[:, right] < -48).mean(axis=1) > .3)
    middle = slice(int(.48*w), int(.52*w))
    axis = cols[:, middle].mean(axis=0).max() >= .47
    gutter = (items.sum() >= .12*h and art[items, middle].mean() < .05)
    return bool(teams.any() or axis or gutter or (ruled and equipped))


def _score(box, valid, dark, flat, lines, art, rgb, tracking):
    x, y, w, h = box
    roi = np.s_[y:y+h, x:x+w]
    seen = valid[roi]
    count = int(seen.sum())
    if count < .35*w*h:
        return Evidence(box)
    opacity = float(dark[roi].sum()/count)
    smooth = float(flat[roi].sum()/count)
    # Relative to the candidate, not to the monitor. Count straight runs only,
    # so rows of text, terrain detail and item art cannot act as separators.
    local = lines[roi]
    rows = cv2.morphologyEx(local, cv2.MORPH_OPEN, np.ones((1, int(w*.35)), np.uint8))
    cols = cv2.morphologyEx(local, cv2.MORPH_OPEN, np.ones((max(9, h//16), 1), np.uint8))
    row_scores = rows.sum(axis=1) / np.maximum(w*.45, seen.sum(axis=1))
    col_scores = cols.sum(axis=0) / np.maximum(h*.45, seen.sum(axis=0))
    rail = float(row_scores[h//20:h//3].max())
    split = float(col_scores[int(w*.43):int(w*.86)].max())
    # Scoreboard rows span the whole table. Shop rows stop at the build tree.
    bands = rows[h//4:9*h//10].sum(axis=1) > .70*w
    table = np.count_nonzero(np.diff(bands.astype(np.int8)) == 1) >= 4
    shapes, _ = cv2.findContours(art[roi], cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    icons = sum(1 for contour in shapes for _, _, a, b in [cv2.boundingRect(contour)]
                if .025*h <= min(a, b) and max(a, b) <= .24*h and .53 <= a/b <= 1.9
                and cv2.contourArea(contour) > .22*a*b)
    if not table and opacity >= .39 and smooth >= .23:
        table = _scoreboard(local, art[roi], cols, rgb[roi])
    # Recommended cards and item sets need no vertical tree. Empty searches
    # need a strong tree + search bar on an otherwise very plain catalogue.
    catalogue = icons >= 3 or (split >= .54 and (icons >= 1 or smooth >= .68))
    detected = bool(not table and opacity >= .48 and smooth >= .29 and rail >= .35 and catalogue)
    # Only a previously confirmed panel (or its new position during a drag)
    # can use the weaker evidence.
    # Require some contrast with the surroundings even on a blank search page.
    outer = np.s_[max(0, y-10):y+h+10, max(0, x-10):x+w+10]
    outside = int(valid[outer].sum()) - count
    contrast = outside > 0 and smooth - (int(flat[outer].sum())-int(flat[roi].sum()))/outside > .15
    keep = bool(tracking and not table and opacity >= .39 and smooth >= .23
                and (contrast or rail >= .23 or split >= .30))
    # Fast path needs a left-aligned search rail plus the off-centre tree
    # divider or a card catalogue concentrated on the left.
    top = rows[h//20:h//4]
    search = (top[:, :int(.68*w)].sum(axis=1) >= .39*w) & (top[:, int(.73*w):].sum(axis=1) < .1*w)
    tree = col_scores[int(.55*w):int(.76*w)].max() >= .5
    cards = icons >= 3 and art[roi][:, :w//2].sum() > 2*art[roi][:, w//2:].sum()
    strong = bool(detected and opacity >= .64 and smooth >= .40 and search.any() and (tree or cards))
    return Evidence(box, opacity, smooth, rail, split, icons, detected, keep, bool(table), strong)


def shop_evidence(image, previous=None, exclude=None):
    """Analyze a game client. Exclusion is a client-relative (left, top, right, bottom)."""
    rgb = cv2.resize(np.asarray(image)[:, :, :3], FRAME, interpolation=cv2.INTER_AREA)
    return _analyze(rgb, previous, exclude, image.size)


def _analyze(rgb, previous, exclude, size):
    valid = np.ones(rgb.shape[:2], bool)
    if exclude:
        l, t, r, b = exclude
        sx, sy = FRAME[0]/size[0], FRAME[1]/size[1]
        valid[max(0, int(t*sy)-2):max(0, int(b*sy)+3),
              max(0, int(l*sx)-2):max(0, int(r*sx)+3)] = False
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    channels = cv2.split(rgb)
    high = np.maximum.reduce(channels)
    low = np.minimum.reduce(channels)
    dark = (gray < 69) & (high < 99) & valid
    gradient = cv2.morphologyEx(gray, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
    flat = dark & (gradient < 13)
    # Search trim can be only ten luma levels above the night-filtered panel.
    lines = ((gradient >= 10) & valid).astype(np.uint8)
    art = ((high > 96) & (high-low > 38) & valid).astype(np.uint8)
    art = cv2.morphologyEx(art, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    frames = set(_frames(lines))
    candidates = frames | set(_panels(flat))
    scores = []
    for box in candidates:
        nearby = False
        if previous:
            x, y, w, h = previous
            a, b, u, v = box
            nearby = (abs(a-x) < .45*w and abs(b-y) < .45*h
                      and .75*w <= u <= 1.3*w and .75*h <= v <= 1.3*h)
        scores.append(_score(box, valid, dark, flat, lines, art, rgb, nearby))
    # Follow a newly located rectangle before falling back to the last
    # position, which may now be partly hidden by a tooltip or our own HUD.
    def rank(s):
        # Prefer a fitted frame, but not a small rectangle inside a larger
        # confirmed shop (e.g. the borders of the three recommended cards).
        width = s.box[2]
        return s.detected, s.keep, width*(1.8 if s.box in frames else 1), s.horizontal+s.vertical

    best = max(scores, key=rank, default=Evidence())
    # Repeated borders inside the left-hand recommended cards can resemble
    # a table. A centred scoreboard, even against a merged dark background,
    # must veto any weaker rectangle inside or surrounding it.
    table = max((s for s in scores if s.scoreboard), key=lambda s: s.box[2], default=None)
    if table:
        x, y, w, h = table.box

        def in_catalogue(box):
            if not box:
                return False
            a, b, u, v = box
            return a <= x <= a+.16*u and x+w <= a+.75*u and b <= y and y+h <= b+v

        if not (in_catalogue(previous) or ((best.detected or best.keep) and in_catalogue(best.box))):
            return table
    # A moving HUD cuts holes in the component mask. Don't let those holes
    # drag our tracking box into a tooltip while the old panel still fits.
    covered = False
    if previous and exclude:
        x, y, w, h = previous
        covered = not valid[y:y+h, x:x+w].all()
    if previous and (not (best.detected or best.keep) or (covered and (best.box not in frames or not best.keep))):
        old = _score(previous, valid, dark, flat, lines, art, rgb, True)
        if old.detected or old.keep or old.scoreboard or not (best.detected or best.keep):
            return old
    return best


def shop_visible(image):
    return shop_evidence(image).detected


def sidebar_rect(hwnd):
    rect = wintypes.RECT()
    if hwnd and ctypes.windll.user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
        return rect.left, rect.top, rect.right, rect.bottom
    return None


def _shop_bands(source, box, exclude, *, bgra):
    # Copy just the top and bottom of this exact frame, before releasing GDI.
    height, width = source.shape[:2]
    x, y, w, h = box
    left, right = round(x*width/FRAME[0]), round((x+w)*width/FRAME[0])
    top, bottom = round(y*height/FRAME[1]), round((y+h)*height/FRAME[1])
    depth = max(1, round((bottom-top)*.18))
    bands = []
    for start in (top, bottom-depth):
        strip = source[start:start+depth, left:right]
        gray = cv2.cvtColor(strip, cv2.COLOR_BGRA2GRAY if bgra else cv2.COLOR_RGB2GRAY)
        if exclude:
            l, t, r, b = exclude
            gray[max(0, t-start):max(0, b-start), max(0, l-left):max(0, r-left)] = 0
        bands.append(gray)
    return np.vstack(bands)


def capture_shop_frame(layout, previous, exclude, needs_review):
    x, y, w, h = layout.left, layout.top, layout.width, layout.height
    if exclude:
        l, t, r, b = exclude
        exclude = l-x, t-y, r-x, b-y

    def analyze(rgb, source, bgra=True):
        sample = _analyze(rgb, previous, exclude, (w, h))
        bands = _shop_bands(source, sample.box, exclude, bgra=bgra) if needs_review(sample) else None
        return sample, bands

    try:
        return capture_rgb(x, y, w, h, FRAME, analyze=analyze)
    except OSError:
        image = ImageGrab.grab(bbox=(x, y, x+w, y+h), all_screens=True)
        source = np.asarray(image)
        rgb = cv2.resize(source[:, :, :3], FRAME, interpolation=cv2.INTER_AREA)
        return analyze(rgb, source, bgra=False)


def capture_shop(layout, previous=None, exclude=None):
    return capture_shop_frame(layout, previous, exclude, lambda sample: False)[0]


def tab_down():
    return bool(ctypes.windll.user32.GetAsyncKeyState(0x09) & 0x8000)


class Debounce:
    def __init__(self):
        self.open = False
        self.streak = self.hard_misses = 0
        self.box = None

    def feed(self, detected, *, strong=False, hard=False):
        self.streak = 0 if detected == self.open else self.streak + 1
        self.hard_misses = self.hard_misses + 1 if self.open and hard and not detected else 0
        threshold = 5 if self.open else (1 if strong else 2)
        if self.hard_misses >= 2 or self.streak >= threshold:
            self.open = bool(detected)
            self.streak = self.hard_misses = 0
        return self.open

    def observe(self, sample):
        present = sample.detected or (self.open and sample.keep)
        hard = sample.scoreboard or sample.dark < .31 or sample.flat < .15
        if not self.feed(present, strong=sample.strong, hard=hard):
            self.box = None
        elif present:
            self.box = sample.box
        return self.open


def decode(raw):
    with Image.open(BytesIO(raw), formats=["PNG", "JPEG", "WEBP"]) as image:
        if max(image.size) > 512:
            raise ValueError("oversized item art")
        return image.convert("RGBA")


def load_icon(folder, key, url):
    if not key.isdecimal() or url != f"https://game.gtimg.cn/images/lol/act/img/item/{key}.png":
        return None
    path = folder / (key + ".png")
    try:
        return decode(path.read_bytes())
    except (OSError, ValueError, Image.DecompressionBombError):
        pass
    with requests.get(url, stream=True, timeout=(2, 4), allow_redirects=False) as response:
        if response.status_code != 200:
            return None
        raw = response.raw.read(524289, decode_content=True)
        if len(raw) > 524288:
            return None
        image = decode(raw)
    try:
        atomic_write(path, raw)
    except OSError:
        pass
    return image


class Icons:
    """Workers own PIL data only. Tk owns all PhotoImages and drawing."""
    def __init__(self, folder):
        self.folder = folder
        self.jobs, self.results = Queue(), Queue()
        self.ready, self.retry = {}, {}
        self.started = False
        self.done = threading.Event()

    def request(self, key, url):
        if key in self.ready:
            return self.ready[key]
        if time.monotonic() >= self.retry.get(key, 0):
            if not self.started:
                self.started = True
                for _ in range(3):
                    threading.Thread(target=self.worker, daemon=True).start()
            self.retry[key] = float("inf")
            self.jobs.put((key, url))
        return None

    def worker(self):
        while not self.done.is_set():
            job = self.jobs.get()
            if job is None:
                return
            try:
                image = load_icon(self.folder, *job)
            except Exception:
                image = None
            self.results.put((job[0], image))

    def drain(self):
        updated = False
        while True:
            try:
                key, image = self.results.get_nowait()
            except Empty:
                return updated
            if image is None:
                self.retry[key] = time.monotonic() + 60
            else:
                self.ready[key] = image
                updated = True

    def close(self):
        self.done.set()
        for _ in range(3):
            self.jobs.put(None)
