"""Compact scoreboard with per-player details on hover."""
import tkinter as tk
from hud_ui import Hud, desktop
from post_game import Line, Report, evaluate, pct
from ui_theme import (AK_ORANGE, BG_CARD, BG_CARD_ALT, BG_CTA, BG_CTA_HOVER, BG_DEEP, BG_HEADER,
                      BORDER_ACCENT, CYAN_BRIGHT, GOLD_BRIGHT,
                      TEXT_PRIMARY, TEXT_SECONDARY, WARN_FG)


def demo_report():
    names = ("月下狙击", "冰可乐", "雾海", "满血开团", "今晚不加班",
             "青山", "日光", "一叶", "雨后", "听风")
    heroes = ("凯特琳", "阿利斯塔", "拉克丝", "亚索", "璐璐", "烬", "奥恩", "艾希", "安妮", "娑娜")
    stats = [(18,5,17,48200,16000,0,0,17900), (4,9,26,10540,46000,4100,0,11950),
             (12,7,16,32990,16000,0,4700,14000), (2,16,3,5640,19000,0,0,15700),
             (2,4,31,6900,12600,7100,15560,11980), (14,9,13,35400,18900,0,0,16100),
             (5,7,28,17100,39800,0,0,13900), (8,8,22,21400,17000,0,0,14100),
             (11,8,16,32000,21100,0,0,14700), (3,6,31,9100,14100,12900,8700,12500)]
    players = [Line(names[i], heroes[i], str(i//5), i == 0, *s) for i,s in enumerate(stats)]
    evaluate(players[5:], False)
    return Report("demo", "模拟战报", 1122, False, players[:5], players[5:], *evaluate(players[:5]))


def metric(value):
    return "—" if value is None else f"{value:,.0f}"


class ScoreWindow(Hud):
    timer = None

    def __init__(self, root):
        super().__init__(root)
        self.win.attributes("-alpha", .95)

    def show(self, report, timed=False):
        self.cancel()
        self.report = report
        self.full = False
        self.render()
        if timed:
            self.timer = self.win.after(30000, self.hide)

    def cancel(self):
        if self.timer:
            self.win.after_cancel(self.timer)
            self.timer = None

    def hide(self):
        self.cancel()
        super().hide()

    def toggle(self):
        self.full = not self.full
        self.render()

    def copy(self):
        try:
            self.win.clipboard_clear()
            self.win.clipboard_append(self.report.summary())
            self.canvas.itemconfigure("copytext", text="已复制战报")
        except tk.TclError:
            self.canvas.itemconfigure("copytext", text="剪贴板忙 · 重试")

    def render(self):
        r = self.report
        players = r.allies + (r.enemies if self.full else [])
        bounds = desktop(self.win.master)
        l,t,w,h = bounds
        self.details = 136+28*len(players)+(21 if self.full else 0)
        height = self.details+101
        self.begin(554, height, bounds)
        result = {True: "胜利", False: "惜败", None: "结算待定"}[r.win]
        signal = {True: CYAN_BRIGHT, False: AK_ORANGE, None: TEXT_SECONDARY}[r.win]
        hero = next((p.hero for p in r.allies if p.me), "我方")
        clock = f"{r.seconds//60:02}:{r.seconds%60:02}" if r.seconds else "—"
        other = sum(p.kills for p in r.enemies) if r.enemies else "—"
        self.box(1, 1, 553, 43, BG_CARD)
        self.strip(554, signal, 3)
        self.text(14, 23, result, 20, signal, True)
        self.text(112, 23, f"{sum(p.kills for p in r.allies)} : {other}", 22, TEXT_PRIMARY, True, mono=True)
        self.text(261, 23, hero, 13, TEXT_PRIMARY, True, 93)
        self.text(364, 23, clock, 14, TEXT_SECONDARY, mono=True)
        self.text(539, 23, r.source, 12, TEXT_SECONDARY, width=100, anchor="e")
        for y, p, label, color in ((60, r.star, r.award, GOLD_BRIGHT), (89, r.blame, "头号战犯", WARN_FG)):
            if p:
                self.box(14, y-11, 104, y+11, color)
                self.text(59, y, label, 13, BG_DEEP, True, anchor="center")
                self.text(116, y, p.name, 13, TEXT_PRIMARY, True, 135)
                self.text(538, y, f"{p.kda}    参团 {pct(p.kp)}    输出 {pct(p.damage_share)}", 13,
                          color, width=279, anchor="e")
            else:
                self.text(15, y, r.verdict, 13, TEXT_SECONDARY, True)
        self.box(1, 106, 553, 135, BG_HEADER)
        columns = ((15, "我方玩家"), (136, "英雄"), (220, "K/D/A"), (302, "参团"),
                   (354, "输出"), (405, "承伤"), (461, "本局标签"))
        for x, label in columns:
            self.text(x, 119, label, 11, TEXT_SECONDARY)
        for i, p in enumerate(players):
            y = 135 + i*28
            if i == len(r.allies):
                self.text(15, y+10, "对方队伍", 11, TEXT_SECONDARY)
            if i >= len(r.allies):
                y += 21
            tag = f"row{i}"
            self.box(1, y, 553, y+28, BG_CARD_ALT if i%2 else BG_CARD, tag=tag)
            if p.me:
                self.box(1, y, 4, y+28, CYAN_BRIGHT, tag=tag)
            label = r.award if p is r.star else "头号战犯" if p is r.blame else next(iter(p.tags), "稳住阵脚")
            values = (("我 · " if p.me else "")+p.name, p.hero, p.kda, pct(p.kp), pct(p.damage_share), pct(p.tank_share), label)
            for n, ((x,_), value, width) in enumerate(zip(columns, values, (114,78,76,47,45,47,88))):
                color = CYAN_BRIGHT if p.me else TEXT_PRIMARY
                if n == 6:
                    color = WARN_FG if p is r.blame else GOLD_BRIGHT if p is r.star else TEXT_SECONDARY
                self.text(x, y+14, value, 13 if 2 <= n <= 5 else 12, color, width=width,
                          tag=tag, mono=2 <= n <= 5)
            self.on(tag, "<Enter>", lambda _, person=p: self.detail(person))
        self.detail(next((p for p in r.allies if p.me), r.star))
        for n, (x, end, label, command) in enumerate(((14,222,"复制战报摘要",self.copy),
                (232,407,"仅我方" if self.full else "全场战绩", self.toggle), (417,539,"关闭",self.hide))):
            tag = f"action{n}"
            fill = BG_CARD if n else BG_CTA
            rect = self.box(x, height-42, end, height-12, fill, BORDER_ACCENT if n else BG_CTA, tag)
            hover = BORDER_ACCENT if n else BG_CTA_HOVER
            self.text((x+end)/2, height-27, label, 13, "#FFFFFF" if not n else TEXT_PRIMARY,
                      True, anchor="center", tag=(tag,"copytext") if not n else tag)
            self.bind(tag, command, rect, fill, hover)
        self.place(l+w-self.width-12, t+h-self.height-14)

    def detail(self, p):
        self.canvas.delete("detail")
        line = (f"{p.hero}   伤害 {metric(p.damage)}   承伤 {metric(p.taken)}   "
                f"治疗 {metric(p.healing)}   护盾 {metric(p.shield)}")
        extra = (f"经济 {metric(p.gold)}   每千金伤害 {metric(p.efficiency)}   补刀 {metric(p.cs)}"
                 f"   ·   {' / '.join(p.tags) or '悬停查看队员数据'}")
        self.text(15, self.details+15, line, 12, CYAN_BRIGHT, width=522, tag="detail")
        self.text(15, self.details+36, extra, 12, TEXT_SECONDARY, width=522, tag="detail")
