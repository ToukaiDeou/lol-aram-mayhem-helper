"""Shop visual evidence, debouncing and asynchronous official item artwork."""
from io import BytesIO
from queue import Queue, Empty
import threading
import time

import cv2
import numpy as np
import requests
from PIL import Image, ImageGrab

from data_engine import atomic_write

MODES = ("打开商店时自动显示", "局内常驻贴边", "仅手动快捷键")


def shop_visible(image):
    """Normalize the middle 60% × 70% crop; require dark panes, rails and colored item art."""
    rgb = cv2.resize(np.asarray(image)[:, :, :3], (384, 252), interpolation=cv2.INTER_AREA)
    r, g, b = cv2.split(rgb.astype(np.int16))
    dark = (r < 48) & (g < 72) & (b < 88) & (b > r+5) & (g >= r)
    if dark[42:204, 52:332].mean() < .46:
        return False
    # A narrow vertical divider between the catalogue and build tree, and a
    # horizontal search/tab rail. Allow gold, blue and muted grey separators.
    luma = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(luma, 25, 65) > 0
    trim = ((r > b+12) & (g > b+6) & (r > 72)) | ((b > r+16) & (g > 53) & (r < 130))
    line = edges | trim
    vertical = line[64:188, 188:310].mean(axis=0).max()
    horizontal = line[4:94, 54:310].mean(axis=1).max()
    if vertical < .58 or horizontal < .53:
        return False
    # At least three spatially distinct icon-sized blocks in the catalogue.
    art = (rgb.max(axis=2) > 108) & (rgb.max(axis=2) - rgb.min(axis=2) > 44)
    blocks = art[66:210, 36:216].reshape(8, 18, 10, 18).mean(axis=(1, 3))
    return 3 <= np.count_nonzero(blocks > .14) <= 62


def capture_shop(layout):
    x, y, w, h = layout.content
    bounds = x+w//5, y+int(.15*h), x+4*w//5, y+int(.85*h)
    return shop_visible(ImageGrab.grab(bbox=bounds, all_screens=True))


class Debounce:
    def __init__(self):
        self.open = False
        self.streak = 0

    def feed(self, detected):
        self.streak = 0 if detected == self.open else self.streak + 1
        if self.streak >= 2:
            self.open, self.streak = bool(detected), 0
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
