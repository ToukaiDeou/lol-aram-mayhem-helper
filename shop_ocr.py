"""Read shop controls only after visual localization, on the shop worker."""
from dataclasses import replace
import re
import time
import unicodedata

import cv2
import numpy as np

from shop import Debounce


_CN = re.compile(r"全部装备|所有装备|全部物品|所有物品|装备方案|配装方案|推荐装备|热门装备|可用装备|撤销|出售")
_EN = re.compile(r"(?<![A-Z])(?:ALL\s*ITEMS|ITEM\s*SETS|RECOMMENDED|UNDO|SELL|PURCHASE)(?![A-Z])")
_VARIANTS = str.maketrans({"裝": "装", "備": "备", "銷": "销", "購": "购", "買": "买",
                           "薦": "荐", "熱": "热", "幣": "币", "撖": "撤"})
# Only fixed UI labels may enter diagnostics. Never store chat, names, search terms or numbers.
_LABELS = re.compile(_CN.pattern + r"|全部|推荐|装备|搜索|购买|金币|死亡回放|伤害|设置|取消|确定|英雄")


def shop_text(raw):
    text = unicodedata.normalize("NFKC", raw).upper().translate(_VARIANTS)
    compact = re.sub(r"\s+", "", text)
    compact = re.sub("装[各番]", "装备", compact).replace("撤消", "撤销").replace("金部装备", "全部装备")
    labels = list(dict.fromkeys(_LABELS.findall(compact) + _EN.findall(text)))
    matched = bool(_CN.search(compact) or _EN.search(text)
                   or ("全部" in compact and "装备" in compact)
                   or ("推荐" in compact and ("装备" in compact or "搜索" in compact))
                   or re.search(r"购买[:(]?(?:[0-9]|金币)", compact))
    return matched, " ".join(labels)[:64]


def _enhance(bands):
    # Keep small text legible without sending a 4K-width image over the pipe.
    h, w = bands.shape
    target = 1664
    scaled = cv2.resize(bands, (target, 2*round(h*target/w/2)), interpolation=cv2.INTER_CUBIC)
    # Dark text on white, with space above labels close to the fitted frame.
    gray = cv2.addWeighted(scaled, -1.15, scaled, 0, 280)
    top, bottom = np.vsplit(gray, 2)
    gap = np.full((24, target), 255, np.uint8)
    return np.vstack((gap, top, gap, bottom, gap))


def _fingerprint(bands):
    return cv2.resize(bands, (192, 64), interpolation=cv2.INTER_AREA)


def _unchanged(a, b):
    # Even one newly visible button can be significant.
    diff = cv2.absdiff(a, b)
    return diff.mean() < 2 and np.count_nonzero(diff > 24) < 10


def same_controls(first, second):
    return second is not None and _unchanged(_fingerprint(first), _fingerprint(second))


def _near(a, b):
    x, y, w, h = a
    l, t, u, v = b
    return abs(l-x) < .35*w and abs(t-y) < .35*h and .72*w < u < 1.4*w and .72*h < v < 1.4*h


class ShopDetector(Debounce):
    """Geometry alone can maintain a confirmed shop, but cannot fast-open one."""
    def __init__(self, engine):
        self.engine = engine
        self.last_review = None
        self.retry_at = 0.
        self.reset()

    def reset(self):
        super().__init__()
        self.rejected = None
        self.soft_frames = 0
        self.fallback_box = None

    def needs_review(self, sample):
        if not sample.box or sample.scoreboard:
            return False
        if not self.open:
            return sample.detected
        if self.rejected or (self.retry_at and time.monotonic() >= self.retry_at):
            return sample.detected or sample.keep
        return ((sample.detected and not _near(self.box, sample.box))
                or (sample.keep and not sample.detected and self.soft_frames >= 14))

    def review(self, sample, bands):
        now = time.monotonic()
        if now < self.retry_at:
            return "ocr_unavailable"
        fingerprint = _fingerprint(bands)
        if self.rejected:
            box, old, until = self.rejected
            if now < until and _near(box, sample.box) and _unchanged(old, fingerprint):
                self.last_review = {**self.last_review, "cached": True}
                return self.last_review["result"]

        start = time.perf_counter()
        self.rejected = None
        summary = ""
        try:
            self.engine.start()
        except (OSError, ValueError):
            self.engine.close()
            self.retry_at = time.monotonic() + 30
            status = "ocr_unavailable"
        else:
            self.retry_at = 0.
            try:
                raw, = self.engine.recognize([_enhance(bands)])
                verdict, summary = shop_text(raw)
                status = "accepted" if verdict else "rejected"
            except (OSError, ValueError, KeyError):
                self.engine.close()
                status = "ocr_error"
            if status != "accepted":
                self.rejected = sample.box, fingerprint, time.monotonic() + 1.
        self.last_review = {"result": status, "summary": summary, "cached": False,
                            "ms": round((time.perf_counter()-start)*1000, 1)}
        return status

    def observe(self, sample, verdict):
        if verdict is None:
            if not self.open and sample.detected:
                raise ValueError("unreviewed shop candidate")
            self.soft_frames = self.soft_frames + 1 if sample.keep and not sample.detected else 0
            self.fallback_box = None
            return super().observe(sample)

        if verdict == "ocr_unavailable" and not self.open:
            # Missing OCR language: require three consecutive, stable strong frames.
            if not sample.strong:
                self.fallback_box = None
                self.streak = 0
                return False
            if not self.fallback_box or not _near(self.fallback_box, sample.box):
                self.streak = 0
                self.fallback_box = sample.box
            self.streak += 1
            if self.streak < 3:
                return False
        elif verdict not in ("accepted", "ocr_unavailable"):
            if not self.feed(False, hard=True):
                self.box = None
            return self.open
        self.soft_frames = 0
        self.fallback_box = None
        return super().observe(replace(sample, strong=True))
