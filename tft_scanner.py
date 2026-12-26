"""Recognize the TFT choice screen from foreground client pixels."""
from dataclasses import dataclass
import time

import cv2
import numpy as np
from PIL import ImageGrab

from augment_scanner import GameLayout, Matcher, ScanEvent, SlotResult, centered_ink, normalize, preprocess, title_mask


# Title text is used as affirmative evidence, including on manual rereads.
HEADINGS = frozenset(map(normalize, (
    "选择一个强化符文", "选择一项强化符文", "选择强化符文", "选择你的强化符文",
    "选取一个强化符文", "选取强化符文", "选取一项强化符文",
    "强化符文选择", "强化符文三选一", "选择一个海克斯强化", "选择一个海克斯强化符文",
)))
BLOCKERS = tuple(map(normalize, ("武器库", "援助", "赠礼", "礼物", "装备", "物品", "传送", "军械库")))
GENERIC_HEADING = normalize("选择一个")


@dataclass(frozen=True)
class TFTCalibration:
    heading_y: int = 0
    title_y: int = 0
    spacing: int = 0
    reroll_y: int = 0
    badge_y: int = 0

    @classmethod
    def from_settings(cls, values):
        values = values if isinstance(values, dict) else {}
        result = {}
        for key in cls.__dataclass_fields__:
            try:
                result[key] = max(-120, min(120, int(values.get(key, 0))))
            except (TypeError, ValueError):
                continue
        return cls(**result)


@dataclass(frozen=True)
class TFTLayout(GameLayout):
    calibration: TFTCalibration = TFTCalibration()

    @classmethod
    def for_game(cls, layout, calibration=TFTCalibration()):
        return cls(layout.left, layout.top, layout.width, layout.height, calibration, standalone=layout.standalone)

    @property
    def client(self):
        return GameLayout(self.left, self.top, self.width, self.height, standalone=self.standalone)

    def heading(self):
        x, y, w, h = self.content
        return x+round(w*.39), y+round(h*(.175+self.calibration.heading_y/1000)), round(w*.22), round(h*.065)

    def centers(self):
        step = .212 + self.calibration.spacing/1000
        return (.5-step, .5, .5+step)

    def titles(self, count=3, margin=True):
        x, y, w, h = self.content
        center_y = .502 + self.calibration.title_y/1000
        half_height = .024 if margin else .019
        width = min(.146, (.212 + self.calibration.spacing/1000)*.88)
        return [(x+round(w*(center-width/2)), y+round(h*(center_y-half_height)),
                 round(w*width), round(h*half_height*2)) for center in self.centers()]

    def anchors(self, count=3, offset=0):
        x, y, w, h = self.content
        return [(x+round(w*center), y+round(h*(.826+self.calibration.badge_y/1000))+offset)
                for center in self.centers()]

    def rerolls(self):
        x, y, w, h = self.content
        return [(x+round(w*(center-.029)), y+round(h*(.766+self.calibration.reroll_y/1000)),
                 round(w*.058), round(h*.063)) for center in self.centers()]

    def strip(self):
        x, _, w, _ = self.content
        boxes = [self.heading(), *self.titles(), *self.rerolls()]
        return x, max(self.top, min(box[1] for box in boxes)), x+w, min(
            self.top+self.height, max(y+h for _, y, _, h in boxes))


def _reroll_present(rgb):
    """Check for the outlined button and clockwise arrow, including the dimmed state."""
    if rgb.shape[0] < 20:
        return False
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    gray = cv2.resize(gray, (112, 68), interpolation=cv2.INTER_AREA)
    edges = cv2.absdiff(gray[1:], gray[:-1])
    horizontal = (edges[:, 7:-7] > 12).mean(axis=1)
    if horizontal[:22].max() < .64 or horizontal[-22:].max() < .64:
        return False
    icon = gray[17:50, 38:74].astype(float)
    baseline = np.median(gray[16:51, 16:33])
    ink = icon > baseline+23
    return bool(.12 <= ink.mean() <= .59 and ink[2:11, 8:25].mean() >= .25
            and ink[11:22, 2:10].mean() >= .22 and ink[24:31, 9:27].mean() >= .2
            and ink[14:22, 13:21].mean() <= .25 and ink[3:16, 24:33].mean() >= .22)


class TFTScanner:
    def __init__(self, names, engine):
        self.engine = engine
        self.reset()
        self.set_catalog(names)

    def set_catalog(self, names):
        # Duplicate localized names can be confirmed as names. Their ID-specific
        # statistics and lineup stars remain unavailable.
        self.matcher = Matcher({name: {"name": name} for name in names})
        self.cache.clear()

    def match_title(self, text, retry=False):
        name = self.matcher.exact(text)
        key = normalize(text)
        if name or not retry or len(key) < 4:
            return name
        candidate = self.matcher.match(text)
        if candidate:
            full = normalize(candidate)
            if len(key) == len(full) and sum(a != b for a, b in zip(key, full)) <= 1:
                return candidate

    def reset(self):
        self.layout = None
        self.cache = {}
        self.visible = self.pending = ()
        self.since = 0.
        self.misses = 0
        self.last_strip = None
        self.last_texts = {}

    def scan(self, layout, strip=None, now=None, force=False, include_overlay=False):
        if layout != self.layout:
            self.reset()
            self.layout = layout
        self.last_strip = None
        self.last_texts = {}
        bounds = layout.strip()
        if strip is None:
            strip = ImageGrab.grab(bbox=bounds, all_screens=True, include_layered_windows=include_overlay)
        self.last_strip = strip.convert("RGB")
        rgb = np.asarray(self.last_strip)
        now = time.monotonic() if now is None else now
        queued = []
        boxes = [layout.heading(), *layout.titles()]

        def identify(index, text, retry=False):
            key = normalize(text)
            if index:
                return self.match_title(text, retry)
            if (key in HEADINGS or key == GENERIC_HEADING) and not any(word in key for word in BLOCKERS):
                return key
            return None

        def region(box):
            x, y, w, h = box
            x, y = x-bounds[0], y-bounds[1]
            if x < 0 or y < 0 or x+w > rgb.shape[1] or y+h > rgb.shape[0]:
                return None
            return rgb[y:y+h, x:x+w]

        for index, box in enumerate(boxes):
            crop = region(box)
            if crop is None or min(crop.shape[:2]) < 10:
                self.pending = ()
                if self.visible:
                    self.visible = ()
                    return ScanEvent("CLEAR")
                return ScanEvent("WAIT")
            mask = title_mask(crop)
            cached = self.cache.get(index)
            if (cached is not None and not force and np.array_equal(cached.signature, mask)
                    and (cached.aid or now-cached.checked < .7)):
                continue
            record = self.cache[index] = SlotResult(mask, now)
            if centered_ink(mask):
                queued.append((index, record, crop))
        if queued:
            texts = self.engine.recognize([preprocess(record.signature, crop) for _, record, crop in queued])
            retry = []
            for (index, record, crop), text in zip(queued, texts):
                record.attempts["灰度"] = text
                record.aid = identify(index, text)
                if not record.aid and (index or not any(word in normalize(text) for word in BLOCKERS)):
                    retry.append((index, record, crop))
            if retry:
                raw = [cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_LANCZOS4)
                       for _, _, crop in retry]
                for (index, record, _), text in zip(retry, self.engine.recognize(raw)):
                    record.attempts["原图放大"] = text
                    record.aid = identify(index, text, retry=True)
        self.last_texts = {"TFT": [{"box": box, "attempts": dict(self.cache[i].attempts),
                                   "match": self.cache[i].aid} for i, box in enumerate(boxes)]}
        ids = tuple(self.cache[i].aid for i in range(1, 4))
        heading = self.cache[0].aid
        rerolls = tuple(region(box) for box in layout.rerolls())
        buttons = tuple(crop is not None and _reroll_present(crop) for crop in rerolls)
        self.last_texts["界面证据"] = [{"attempts": {}, "reroll_buttons": buttons}]
        confirmed = (heading and None not in ids and len(set(ids)) == 3
                     and (heading != GENERIC_HEADING or all(buttons)))
        if not confirmed:
            self.pending = ()
            if self.visible:
                self.visible = ()
                return ScanEvent("CLEAR")
            return ScanEvent("WAIT")
        if ids != self.pending:
            self.pending, self.since = ids, now
            if self.visible and not force:
                self.visible = ()
                return ScanEvent("CLEAR")
        if force or (now-self.since >= .08 and self.visible != ids):
            self.visible = ids
            return ScanEvent("SHOW", ids)
        return ScanEvent("WAIT")


def demo_frame(layout, names, heading="选择一个", buttons=True):
    from PIL import Image, ImageDraw, ImageFont
    width, height = layout.width, layout.height
    frame = Image.new("RGB", (width, height), "#101e2b")
    draw = ImageDraw.Draw(frame)
    font = ImageFont.truetype("C:/Windows/Fonts/msyhbd.ttc", round(height*.023))
    for i, ((x, y, w, h), title) in enumerate(zip([layout.heading(), *layout.titles()], (heading, *names))):
        cx, cy = x-layout.left+w//2, y-layout.top+h//2
        if i:
            half = min(round(width*.084), round(width*(.212+layout.calibration.spacing/1000)*.45))
            draw.rounded_rectangle((cx-half, cy-round(height*.128), cx+half,
                                    round(height*.757)), radius=8, fill="#26324d", outline="#c4a275", width=2)
            r = round(height*.021)
            icon_y = cy-round(height*.073)
            draw.polygon(((cx-r, icon_y), (cx, icon_y-r), (cx+r, icon_y), (cx, icon_y+r)),
                         fill="#578b93", outline="#ebcd8b")
        draw.text((cx, cy), title, font=font, fill="#fff6dd", anchor="mm")
    if buttons:
        for x, y, w, h in layout.rerolls():
            x, y = x-layout.left, y-layout.top
            sx, sy = w/112, h/68
            p = lambda a, b: (round(x+a*sx), round(y+b*sy))
            draw.rectangle((*p(5, 7), *p(107, 60)), fill="#222c35", outline="#7f8a8f", width=max(2, round(3*sy)))
            draw.arc((*p(42, 18), *p(70, 48)), 23, 315, fill="#d0b76e", width=max(3, round(5*sy)))
            draw.polygon((p(62, 27), p(71, 18), p(71, 30), p(60, 30)), fill="#d0b76e")
    return frame
