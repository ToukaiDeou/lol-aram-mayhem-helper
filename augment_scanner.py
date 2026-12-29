"""Capture only the title strip of the foreground game's desktop image; no game hooks."""
import base64
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import lru_cache
import json
import io
import os
from pathlib import Path
import queue
import re
import subprocess
import threading
import time
import unicodedata

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageGrab

from data_engine import resource_path

CARD_LEFTS = {"hex_1": .2539, "hex_2": .4414, "hex_3": .625}
FOUR_CARD_LEFTS = {f"quad_{i+1}": round(.5 + (i-1.5)*.192-.0625, 4) for i in range(4)}
TFT_EXES = frozenset({"tfttencentclient.exe", "tfttencentclient-win64-shipping.exe"})


def enable_dpi():
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except AttributeError:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)


@dataclass(frozen=True)
class GameLayout:
    left: int
    top: int
    width: int
    height: int
    standalone: bool = field(default=False, kw_only=True)

    @property
    def content(self):
        w = min(self.width, round(self.height * 16/9))
        return self.left + (self.width-w)//2, self.top, w, self.height

    def titles(self, count, margin=True):
        x, y, w, h = self.content
        pad = int(h*.01) if margin else 0
        return [(x+int(w*k), y+int(h*.375)-pad, int(w*.125), int(h*.0417)+2*pad)
                for k in (CARD_LEFTS if count == 3 else FOUR_CARD_LEFTS).values()]

    def anchors(self, count, offset=0):
        x, y, w, h = self.content
        return [(x+int(w*(k+.0625)), y+int(h*.745)+offset)
                for k in (CARD_LEFTS if count == 3 else FOUR_CARD_LEFTS).values()]

    def expanded_titles(self, count):
        # The rim of each card sits just outside this wider region. Keep it out
        # while allowing two lines and vertical motion of about 2.5% of the client.
        _, _, w, h = self.content
        dx, dy = round(w*.016), round(h*.04)
        return [(x-dx, y-dy, width+2*dx, height+2*dy)
                for x, y, width, height in self.titles(count, False)]

    def strip(self):
        x, _, w, _ = self.content
        _, y, _, h = self.expanded_titles(3)[0]
        return x, y, x+w, y+h


def _game_image(pid):
    import psutil
    try:
        return psutil.Process(pid).name().casefold()
    except psutil.AccessDenied:
        # Some WeGame launches only permit PROCESS_QUERY_LIMITED_INFORMATION.
        kernel = ctypes.windll.kernel32
        kernel.OpenProcess.restype = wintypes.HANDLE
        proc = kernel.OpenProcess(0x1000, False, pid)
        if not proc:
            return ""
        try:
            path = ctypes.create_unicode_buffer(32768)
            length = wintypes.DWORD(len(path))
            if kernel.QueryFullProcessImageNameW(wintypes.HANDLE(proc), 0, path, ctypes.byref(length)):
                return Path(path.value).name.casefold()
        finally:
            kernel.CloseHandle(wintypes.HANDLE(proc))
    except psutil.NoSuchProcess:
        pass
    return ""


def _game_process(pid):
    return _game_image(pid) == "league of legends.exe"


def foreground_layout(*, require_process=False, sidebar=None, game=None):
    user = ctypes.windll.user32
    user.GetForegroundWindow.restype = wintypes.HWND
    hwnd = user.GetForegroundWindow()
    if not hwnd:
        return None
    if hwnd == sidebar:
        # A click on our own HUD may briefly activate it. Only reuse a known,
        # still visible game HWND and recheck its executable and client rect.
        if not game or not user.IsWindowVisible(wintypes.HWND(game)):
            return None
        hwnd, require_process = game, True
    hwnd = wintypes.HWND(hwnd)
    name = ctypes.create_unicode_buffer(256)
    user.GetClassNameW(hwnd, name, len(name))
    standalone = False
    if require_process or name.value.casefold() != "riotwindowclass":
        # Localized titles and borderless windows may have no English caption.
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        image = _game_image(pid.value) if pid.value else ""
        standalone = image in TFT_EXES
        if image != "league of legends.exe" and not standalone:
            return None
    rect, origin = wintypes.RECT(), wintypes.POINT()
    if (user.IsIconic(hwnd) or not user.GetClientRect(hwnd, ctypes.byref(rect))
            or not user.ClientToScreen(hwnd, ctypes.byref(origin)) or min(rect.right, rect.bottom) < 100):
        return None
    return GameLayout(origin.x, origin.y, rect.right, rect.bottom, standalone=standalone)


class WinOCR:
    """One engine per scanner thread. Bound startup, recognition and shutdown."""
    def __init__(self):
        self.process = None
        self.mail = None

    def _receive(self):
        try:
            line = self.mail.get(timeout=8)
        except queue.Empty:
            raise TimeoutError("WinRT OCR 响应超时") from None
        if not line:
            raise OSError("WinRT OCR 工作进程已退出，请检查简体中文 OCR 语言包")
        reply = json.loads(line)
        if not isinstance(reply, dict):
            raise ValueError("WinRT OCR 返回格式异常")
        if "error" in reply:
            raise OSError(reply["error"])
        return reply

    def start(self):
        if self.process and self.process.poll() is None:
            return
        self._stop()
        worker = resource_path("assets", "WinRTOcrWorker.exe")
        if worker.is_file():
            try:
                self._launch([str(worker)])
                return
            except (OSError, ValueError):
                # Missing language/runtime, invalid executable or failed handshake.
                self._stop()
        powershell = Path(os.environ.get("SystemRoot", r"C:\Windows"))/"System32/WindowsPowerShell/v1.0/powershell.exe"
        self._launch([str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                      "-File", str(resource_path("winrt_ocr.ps1"))])

    def _launch(self, command):
        self.mail = queue.Queue()
        proc = self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW)
        def read(pipe, inbox):
            try:
                for line in pipe:
                    inbox.put(line)
            finally:
                inbox.put(None)
        self.reader = threading.Thread(target=read, args=(proc.stdout, self.mail), daemon=True)
        self.reader.start()
        try:
            ready = self._receive()
            if ready.get("ready") is not True:
                raise OSError("WinRT OCR 初始化失败")
        except Exception:
            self._stop()
            raise

    def recognize(self, images):
        encoded = []
        for pixels in images:
            with io.BytesIO() as stream:
                Image.fromarray(pixels).save(stream, format="PNG", compress_level=1)
                encoded.append(base64.b64encode(stream.getvalue()).decode("ascii"))
        request = json.dumps({"images": encoded})+"\n"
        for attempt in range(2):
            try:
                self.start()
                self.process.stdin.write(request)
                self.process.stdin.flush()
                texts = self._receive()["texts"]
                if not isinstance(texts, list) or len(texts) != len(encoded):
                    raise ValueError("OCR 返回数量异常")
                return texts
            except (OSError, ValueError, KeyError):
                self._stop()
                if attempt:
                    raise

    def _stop(self):
        proc, self.process = self.process, None
        if proc:
            try:
                proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(.5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            self.reader.join(1)
            proc.stdout.close()

    def close(self):
        self._stop()


def normalize(text):
    return "".join(re.findall(r"[\u3400-\u9fffA-Za-z0-9]", unicodedata.normalize("NFKC", text))).casefold()


class Matcher:
    def __init__(self, catalog):
        self.printed = {}
        self.names = {}
        self.short_ids = set()
        self.candidates = []
        for aid, augment in catalog.items():
            printed = self.print_key(augment["name"])
            name = normalize(augment["name"])
            if len(name) <= 2:
                self.short_ids.add(aid)
            # Distinct IDs can differ by just an exclamation mark. A lossy key
            # shared by two entries cannot identify either one.
            self.printed[printed] = None if printed in self.printed else aid
            self.names[name] = None if name in self.names else aid
            self.candidates.append((name, self.fold(name), aid, False))
            prefix, separator, core = self.print_key(augment["name"]).partition(":")
            if separator and prefix in {"升级", "任务", "质变"} and len(normalize(core)) >= 3:
                core = normalize(core)
                self.candidates.append((core, self.fold(core), aid, True))

    # WinRT can interchange these strokes at small sizes. Fold only for scoring,
    # after literal lookup, so a correctly read name always keeps its own ID.
    confusion_table = str.maketrans("白太扩泡臣毛出秦", "的大护炮巨手击泰")

    @classmethod
    def fold(cls, text):
        return text.translate(cls.confusion_table)

    @staticmethod
    def print_key(text):
        return "".join(unicodedata.normalize("NFKC", text).casefold().split())

    @staticmethod
    def distance(left, right):
        row = list(range(len(right)+1))
        for i, a in enumerate(left, 1):
            following = [i]
            for j, b in enumerate(right, 1):
                following.append(min(row[j]+1, following[-1]+1, row[j-1]+(a != b)))
            row = following
        return row[-1]

    def exact(self, text):
        printed = self.print_key(text)
        literal = self.printed.get(printed)
        if literal is not None:
            return literal
        word = normalize(text)
        if word == "邦" and printed != "邦":
            return None
        return self.names.get(word)

    # Whole-title WinRT readings observed at 1080p / 1440p. A partial glyph
    # ("猪", "口") is never enough evidence, even inside a centered slot.
    short_readings = {
        "彖猪": "豪猪", "象猪": "豪猪", "决步": "快步", "夺全": "夺金",
        "冫益流": "溢流", "反冫中": "反冲", "庄魔": "注魔", "鞭哒": "鞭挞",
    }

    def match(self, text, *, short_slot=False):
        literal = self.exact(text)
        if literal is not None:
            return literal
        word = normalize(text)
        if short_slot:
            if re.fullmatch(r"邦[1l|丨]", self.print_key(text)):
                return self.names.get("邦")
            repaired = self.short_readings.get(word)
            if repaired and word not in self.names:
                return self.names.get(repaired)
        if word == "邦":
            return None
        # WinRT sometimes emits the two visible radicals as separate Han words.
        word = word.replace("忄曼", "慢").replace("火屯", "炖")
        if word in self.names:
            return self.names[word]
        # Border strokes and stray ASCII numerals are common around centered
        # short titles. Never look for two-character names inside ordinary prose.
        stripped = word.strip("0123456789il丨丿丶")
        if len(stripped) == 2 and len(word)-len(stripped) <= 2:
            word = stripped
            if word in self.names:
                return self.names[word]
        if len(word) < 2:
            return None
        folded = self.fold(word)
        scores = {}
        for name, candidate, aid, core in self.candidates:
            delta = abs(len(name)-len(word))
            if len(name) < 2 or delta > 2:
                continue
            if folded == candidate and (len(name) > 2 or short_slot):
                score = 1.0 if word == name else .96
            elif min(len(name), len(word)) < 3:
                continue
            elif name in word and delta == 1:
                score = .94
            else:
                if len(set(folded) & set(candidate)) < 2:
                    continue
                distance = self.distance(folded, candidate)
                if distance > (2 if len(name) >= 6 else 1):
                    continue
                overlap = SequenceMatcher(None, folded, candidate, autojunk=False).ratio()
                score = .5 * (1-distance/max(len(name), len(word))) + .5 * overlap
                if score < .75 or (core and score < .84):
                    continue
            scores[aid] = max(scores.get(aid, 0), score-(.02 if core else 0))
        ranking = sorted(scores.items(), key=lambda item: item[1], reverse=True)
        if ranking and (len(ranking) == 1 or ranking[0][1]-ranking[1][1] > .04):
            return ranking[0][0]


def title_light(rgb):
    # Saturated blue/purple glyphs can be dark in luminance but bright in value.
    return cv2.addWeighted(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), .5, rgb.max(axis=2), .5, 0)


def title_mask(rgb):
    light = title_light(rgb)
    # Remove the slowly varying card/halo background, then let the glyphs in
    # this crop determine the threshold. No required R/G/B channel or hue.
    k = max(5, (min(light.shape)//4) | 1)
    contrast = cv2.morphologyEx(light, cv2.MORPH_TOPHAT,
                                cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    # Antialiased glyph outlines are sensitive to a stroke's apparent width.
    # Use the upper tail instead of the brightest pixel so glints have little influence.
    peak = np.percentile(contrast, 99.5)
    _, mask = cv2.threshold(contrast, round(peak*.56), 255,
                            cv2.THRESH_BINARY if peak else cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    return mask


def ink_box(mask):
    height, width = mask.shape
    n, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    boxes = [(x, y, w, h) for x, y, w, h, area in stats[1:n]
             if area >= 3 and w < .75*width and h < .9*height]
    if not boxes:
        return 0, 0, width, height
    return (min(x for x, y, w, h in boxes), min(y for x, y, w, h in boxes),
            max(x+w for x, y, w, h in boxes), max(y+h for x, y, w, h in boxes))


def centered_ink(mask):
    left, _, right, _ = ink_box(mask)
    width = mask.shape[1]
    return right-left < width and abs(left+right-width) < .35*width


def compact_title(box):
    left, top, right, bottom = box
    height = bottom-top
    return height >= 7 and .6*height <= right-left <= 2.9*height


def framed_slot(strip, center):
    # The capture includes a tall slice of each card's two sides. A nameplate
    # or health bar can share a title center, but only spans a few of these rows.
    width = strip.shape[1]
    near, far = round(.068*width), round(.096*width)
    step = max(1, round(.001*width))
    for start, stop in ((center-far, center-near), (center+near, center+far)):
        band = strip[:, max(0, start):min(width, stop)]
        if band.shape[1] <= step:
            return False
        contrast = cv2.absdiff(band[:, step:], band[:, :-step]).max(axis=2)
        if (contrast >= 7).mean(axis=0).max() < .6:
            return False
    return True


def preprocess(mask, rgb=None):
    """Trim the binary or continuous-tone glyphs before scaling for WinRT."""
    height, _ = mask.shape
    box = ink_box(mask)
    left, top, right, bottom = box
    area = np.s_[top:bottom, left:right]
    if rgb is None:
        ink = mask[area]
        scale = max(.65, min(3., 135/height))
    else:
        ink = title_light(rgb)[area]
        ink = cv2.normalize(ink, None, 0, 255, cv2.NORM_MINMAX)
        scale = max(.55, min(4., 32/min(ink.shape[0], height*.43)))
    pad_x = 14
    if rgb is not None and compact_title(box):
        scale = 60/(bottom-top)
        pad_x = 48
    resized = cv2.resize(255-ink, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    return cv2.copyMakeBorder(resized, 10, 10, pad_x, pad_x, cv2.BORDER_CONSTANT, value=255)


@lru_cache(maxsize=2)
def short_anchor(height):
    # Use the local OS font. A missing font only disables this optional pass.
    directory = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for filename in ("msyh.ttc", "msyh.ttf", "simhei.ttf", "simsun.ttc"):
        try:
            font = ImageFont.truetype(str(directory / filename), height)
        except OSError:
            continue
        box = font.getbbox("符文")
        image = Image.new("L", (box[2]-box[0]+48, height+36), 255)
        draw = ImageDraw.Draw(image)
        draw.text((36-box[0], (image.height-box[1]-box[3])//2), "符文", font=font, fill=0)
        return np.asarray(image)


def anchored_short(rgb, box, height):
    prefix = short_anchor(height)
    if prefix is None:
        return None
    left, top, right, bottom = box
    ink = title_light(rgb[top:bottom, left:right])
    ink = cv2.normalize(ink, None, 0, 255, cv2.NORM_MINMAX)
    glyphs = cv2.resize(255-ink, (max(1, round(ink.shape[1]*height/ink.shape[0])), height),
                        interpolation=cv2.INTER_CUBIC)
    glyphs = cv2.copyMakeBorder(glyphs, 18, 18, 4, 48, cv2.BORDER_CONSTANT, value=255)
    return np.concatenate((prefix, glyphs), axis=1)


def raw_strip(rgb):
    # Avoid applying the mask's bounding box on the last attempt. A broken
    # glyph at the edge or adjacent lines may both have escaped segmentation.
    ink = title_light(rgb)
    scale = min(3., 150/max(1, ink.shape[0]))
    return cv2.resize(255-ink, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)


@dataclass(frozen=True)
class ScanEvent:
    kind: str
    ids: tuple = ()


@dataclass
class SlotResult:
    signature: np.ndarray
    checked: float
    aid: str | None = None
    attempts: dict = field(default_factory=dict)


class Scanner:
    def __init__(self, catalog, engine):
        self.engine = engine
        self.reset()
        self.set_catalog(catalog)

    def set_catalog(self, catalog):
        self.matcher = Matcher(catalog)
        names = {aid: normalize(row["name"]) for aid, row in catalog.items()}
        self.extensions = {aid: {other for other, longer in names.items()
                                 if name != longer and name in longer}
                           for aid, name in names.items()}
        self.cache.clear()

    def reset(self):
        self.layout = None
        self.cache = {}
        self.visible = ()
        self.pending = ()
        self.since = 0.
        self.misses = 0
        self.last_strip = None
        self.last_texts = {}

    @staticmethod
    def _ink_outside_standard(standard, expanded):
        mask = title_mask(expanded)
        h, w = standard.shape[:2]
        dy, dx = (mask.shape[0]-h)//2, (mask.shape[1]-w)//2
        mask[dy:dy+h, dx:dx+w] = 0
        return cv2.countNonZero(mask) >= max(5, h*.25)

    def _recognize(self, count, crops, now, force):
        fresh = []
        records = []
        diagnostics = []
        for idx, (standard, expanded, mask) in enumerate(crops):
            key = (count, idx)
            light = title_light(expanded)
            # Include the whole fallback box: rerolls and fades can change
            # continuous-tone strokes even if their thresholded masks agree.
            sig = cv2.resize(light, (max(1, light.shape[1]//2), max(1, light.shape[0]//2)),
                             interpolation=cv2.INTER_AREA)
            prev = self.cache.get(key)
            unchanged = False
            if prev is not None:
                delta = cv2.absdiff(sig, prev.signature)
                unchanged = np.count_nonzero(delta > 6) <= max(1, sig.size*.0006)
            cached = (not force and unchanged and (prev.aid is not None or now-prev.checked < .35))
            if cached:
                record = prev
            else:
                record = self.cache[key] = SlotResult(sig, now)
                # A genuinely uniform area has no glyphs. Anything else remains
                # eligible for grayscale and untrimmed OCR, even with no binary ink.
                if np.ptp(light) != 0:
                    fresh.append(idx)
            records.append(record)
            diagnostics.append({"slot": idx+1, "cached": cached, "attempts": record.attempts})
        self.last_texts[str(count)] = diagnostics

        # Always finish the fallback chain for fuzzy / missing titles. Exact
        # expanded reads take priority over a guess from a clipped standard box.
        for stage in ("标准二值", "标准灰度", "扩展灰度", "扩展原条带"):
            if not fresh:
                break
            batch = []
            current = [idx for idx in fresh if not (stage == "标准灰度" and records[idx].aid)]
            if not current:
                continue
            for idx in current:
                standard, expanded, mask = crops[idx]
                if stage == "标准二值":
                    image = preprocess(mask)
                elif stage == "标准灰度":
                    image = preprocess(mask, standard)
                elif stage == "扩展灰度":
                    image = preprocess(title_mask(expanded), expanded)
                else:
                    image = raw_strip(expanded)
                batch.append(image)
            texts = self.engine.recognize(batch)
            retry = [idx for idx in fresh if idx not in current]
            for idx, text in zip(current, texts):
                record = records[idx]
                record.attempts[stage] = text
                exact = self.matcher.exact(text)
                if exact is None:
                    retry.append(idx)
                    continue
                if record.aid and exact != record.aid and exact not in self.extensions[record.aid]:
                    retry.append(idx)
                    continue
                record.aid = exact
                if (stage.startswith("标准") and self.extensions[exact]
                        and self._ink_outside_standard(*crops[idx][:2])):
                    retry.append(idx)
            fresh = retry
        # Only a narrow glyph group near the middle of a real title slot may
        # use short-word repairs. Prefer the full box so clipping a longer line
        # cannot turn its middle two characters into an apparent short title.
        short_sources = {}
        for idx in fresh:
            standard, expanded, mask = crops[idx]
            wide_box = ink_box(title_mask(expanded))
            if compact_title(wide_box):
                source, box = expanded, wide_box
            elif self._ink_outside_standard(standard, expanded):
                continue
            else:
                source, box = standard, ink_box(mask)
            width = source.shape[1]
            if compact_title(box) and abs(box[0]+box[2]-width) < .25*width:
                short_sources[idx] = (source, box)

        anchor_votes = {}
        for height in (44, 60):
            indices, images = [], []
            for idx, (source, box) in short_sources.items():
                if records[idx].aid is None:
                    image = anchored_short(source, box, height)
                    if image is not None:
                        indices.append(idx)
                        images.append(image)
            if not indices:
                break
            for idx, text in zip(indices, self.engine.recognize(images)):
                records[idx].attempts[f"短词锚点{height}"] = text
                prefix = self.matcher.print_key(text)
                if not prefix.startswith("符文"):
                    continue
                word = prefix[2:]
                aid = self.matcher.exact(word)
                if aid and len(normalize(word)) <= 2:
                    records[idx].aid = aid
                else:
                    aid = self.matcher.match(word, short_slot=True)
                    if aid and aid in self.matcher.short_ids:
                        anchor_votes.setdefault(idx, []).append(aid)
        for idx in fresh:
            record = records[idx]
            votes = {}
            for aid in anchor_votes.get(idx, ()):
                if not record.aid:
                    votes[aid] = votes.get(aid, 0)+1
            for stage, text in record.attempts.items():
                if stage.startswith("短词锚点"):
                    continue
                aid = self.matcher.match(text, short_slot=idx in short_sources)
                if aid in self.matcher.short_ids and idx not in short_sources:
                    continue
                if aid and (not record.aid or
                            stage.startswith("扩展") and aid in self.extensions[record.aid]):
                    votes[aid] = votes.get(aid, 0)+1
            if votes:
                ordered = sorted(votes, key=votes.get, reverse=True)
                if len(ordered) == 1 or votes[ordered[0]] > votes[ordered[1]]:
                    record.aid = ordered[0]
        for record, diag in zip(records, diagnostics):
            diag["id"] = record.aid
        return tuple(record.aid for record in records)

    def scan(self, layout, strip=None, now=None, force=False, include_overlay=False):
        if layout != self.layout:
            self.reset()
            self.layout = layout
        bounds = layout.strip()
        # A failed desktop capture must never report an older frame as current.
        self.last_strip = None
        self.last_texts = {}
        if strip is None:
            strip = ImageGrab.grab(bbox=bounds, all_screens=True, include_layered_windows=include_overlay)
        self.last_strip = strip.convert("RGB")
        rgb = np.asarray(self.last_strip)
        now = time.monotonic() if now is None else now

        def crop(box):
            x, y, w, h = box
            left, top = x-bounds[0], y-bounds[1]
            return rgb[top:top+h, left:left+w]

        samples, centers = {}, {}
        for count in (3, 4):
            slots, centered = [], []
            for small, large in zip(layout.titles(count), layout.expanded_titles(count)):
                standard, expanded = crop(small), crop(large)
                mask = title_mask(standard)
                slots.append((standard, expanded, mask))
                centered.append(centered_ink(mask))
            samples[count], centers[count] = slots, centered

        def coverage(ids):
            valid = sum(map(bool, ids))
            # Two centered nicknames may both resemble short catalog entries.
            # Confirm the card sides when short reads are needed to open the HUD,
            # including manual rereads of an ordinary game frame.
            short_slots = [i for i, aid in enumerate(ids) if aid in self.matcher.short_ids]
            if short_slots and valid-len(short_slots) < 2:
                boxes = layout.titles(len(ids))
                if not any(framed_slot(rgb, boxes[i][0]+boxes[i][2]//2-bounds[0]) for i in short_slots):
                    return 0
            if force or valid != 2:
                return valid
            # Two scattered player/HUD labels can each be a real name. When
            # only two slots match, require a centered title in at least one.
            count = len(ids)
            aligned = any(centers[count][i] or centered_ink(title_mask(samples[count][i][1]))
                          for i, aid in enumerate(ids) if aid)
            return valid if aligned else 0

        first = len(self.visible or self.pending) or 3
        if sum(centers[7-first]) > sum(centers[first]):
            first = 7-first
        try:
            ids = self._recognize(first, samples[first], now, force)
            valid = coverage(ids)
            if valid < 2 or (len(self.visible) != first and valid < first):
                other = self._recognize(7-first, samples[7-first], now, force)
                other_valid = coverage(other)
                if other_valid > valid:
                    ids, valid = other, other_valid
        except Exception:
            self.cache.clear()
            raise
        if valid >= 2 or (valid == 1 and (force or ids == self.visible)):
            self.misses = 0
            if ids != self.pending:
                self.pending, self.since = ids, now
            if force or (now-self.since >= .08 and ids != self.visible):
                self.visible = ids
                return ScanEvent("SHOW", ids)
        else:
            self.pending = ()
            self.misses += 1
            if self.visible and (force or self.misses >= 2):
                self.visible = ()
                return ScanEvent("CLEAR")
        return ScanEvent("WAIT")
