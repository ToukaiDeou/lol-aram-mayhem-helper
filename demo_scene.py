"""Render reproducible dark cards in physical game coordinates for demo and OCR tests."""
from PIL import Image, ImageDraw, ImageFont

from augment_scanner import GameLayout

DEMO_IDS = ("1389", "1030", "1053")


def scene(width, height, names):
    layout = GameLayout(0, 0, width, height)
    frame = Image.new("RGB", (width, height), "#131f2d")
    draw = ImageDraw.Draw(frame)
    for y in range(height):
        t = y/height
        draw.line((0, y, width, y), fill=(int(15+13*t), int(24+17*t), int(37+19*t)))
    font = ImageFont.truetype("C:/Windows/Fonts/msyhbd.ttc", max(13, round(height*.024)))
    for i, ((x, y, w, h), name) in enumerate(zip(layout.titles(len(names), False), names)):
        cx = x+w//2
        bounds = (x-int(w*.16), int(height*.19), x+int(w*1.16), int(height*.735))
        draw.rounded_rectangle(bounds, radius=8, fill="#182a3b", outline="#ae925c", width=2)
        diamond = int(height*.035)
        cy = int(height*.29)
        draw.polygon([(cx,cy-diamond),(cx+diamond,cy),(cx,cy+diamond),(cx-diamond,cy)],
                     fill=["#4f8789", "#9d8254", "#78669b", "#537d9b"][i], outline="#edce88")
        if name:
            box = draw.textbbox((0, 0), name, font=font)
            draw.text((cx-(box[0]+box[2])/2, y+(h-box[1]-box[3])/2),
                      name, font=font, fill="#fff6df")
    return frame
