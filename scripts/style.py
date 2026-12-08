#!/usr/bin/env python3
"""style.py — 文字样式的唯一真值：字体、粗细、字号、字距、墨迹判据。

一个决策一个量，顺序不可逆：
  粗细 ← 墨量（墨迹/墨迹框面积，与字号无关）
  字号 ← 墨迹宽（用已定粗细的字体反解）
  字距 ← 剩余宽差（见 autocorrect），不碰字号

字体固定微软雅黑，三档：light / regular / bold。
extract（求解）、build（渲染）、verify（验收）都只从这里取，不要在别处另写字体常量。
"""
from __future__ import annotations

import math

import numpy as np
from PIL import Image, ImageDraw, ImageFont

import consts

# 唯一字体来源：extract 求解、build 渲染都从这里取
FONT_FAMILY = "微软雅黑"
FONT_FILES = {
    "light": r"C:\Windows\Fonts\msyhl.ttc",
    "regular": r"C:\Windows\Fonts\msyh.ttc",
    "bold": r"C:\Windows\Fonts\msyhbd.ttc",
}
# 写进 pptx 的 typeface：bold 用同名 + bold=True（PowerPoint 会取 msyhbd）
FONT_TYPEFACE = {"light": "微软雅黑 Light", "regular": "微软雅黑", "bold": "微软雅黑"}


def resolve_typeface(weight: str, font_family: str | None = None) -> str:
    """解析实际写入 pptx 的字体名。缺省或微软雅黑沿用 FONT_TYPEFACE（保留 Light 特例），其他字体直接用字体族名。"""
    fam = (font_family or "").strip()
    if not fam or fam in (FONT_FAMILY, "Microsoft YaHei"):
        return FONT_TYPEFACE[weight]
    return fam

WEIGHTS = ("regular", "bold", "light")

# ── 逐字前进宽（2.6.0）：字号由墨迹宽解析反解，不再用 PIL 二分拟合。
# 旧 _fit_px 只能给整数 px，量化误差 0.57pt（实测 8 块中位偏 0.40pt）；
# 解析式连续，同样 8 块中位偏 0.14pt。按"每字 1em"算会让 (病因预防) 偏 29%，
# 因为 ASCII 括号只有 0.334em、数字 0.586em、大写拉丁 0.690em（bold 各不同）。
ADV = {
    "regular": {"cjk": 1.000, "digit": 0.586, "cap": 0.690, "lower": 0.540, "paren": 0.334, "apunct": 0.380, "space": 0.300},
    "bold":    {"cjk": 1.000, "digit": 0.617, "cap": 0.752, "lower": 0.585, "paren": 0.390, "apunct": 0.410, "space": 0.310},
    "light":   {"cjk": 1.000, "digit": 0.580, "cap": 0.684, "lower": 0.530, "paren": 0.330, "apunct": 0.370, "space": 0.300},
}
BEARING_EM = 0.114          # 首末字左右旁白


def _char_class(ch: str) -> str:
    if ch == " " or ch == "\t":
        return "space"
    if ord(ch) > 0x2E80 or ch in "，。、：；？！（）【】《》“”‘’—…":
        return "cjk"
    if ch.isdigit() or ch in "+-.":
        return "digit"
    if ch in "()[]{}":
        return "paren"
    if ch.isascii() and ch.isalpha():
        return "cap" if ch.isupper() else "lower"
    if ch.isascii():
        return "apunct"
    return "cjk"


def sum_adv(line: str, weight: str) -> float:
    t = ADV.get(weight, ADV["regular"])
    return sum(t[_char_class(c)] for c in line if c not in "\r\n")


def size_from_ink(ink_w: float, line: str, weight: str, dpi: float) -> float:
    """墨迹宽 → 字号（pt）。px_per_pt = dpi/72；墨迹宽 = px_per_pt × (Σadv − 旁白) × pt。"""
    adv = sum_adv(line, weight)
    if adv <= BEARING_EM or ink_w <= 0:
        return 0.0
    return ink_w / ((dpi / 72.0) * (adv - BEARING_EM))


def resolve_weight(v) -> str:
    """weight 归一：接受 light/regular/bold 或布尔 bold，其余回落到 regular。"""
    if isinstance(v, bool):
        return "bold" if v else "regular"
    s = str(v or "regular").lower()
    return s if s in FONT_FILES else "regular"


def text_lines(el: dict) -> list[list[dict]]:
    """Split editable inline runs into paragraphs, preserving the declared text."""
    text = el["text"]
    runs = el.get("runs", [{"text": text}])
    if not isinstance(runs, list) or not runs:
        raise ValueError("runs 必须是非空数组")
    lines: list[list[dict]] = [[]]
    pieces = []
    for run in runs:
        if not isinstance(run, dict) or not isinstance(run.get("text"), str) or not run["text"]:
            raise ValueError("runs 每项必须有非空 text 字符串")
        unknown = set(run) - {"text", "color", "weight", "size_pt", "font"}
        if unknown:
            raise ValueError(f"runs 字段不认识：{', '.join(sorted(unknown))}")
        if "color" in run:
            consts.parse_hex_color(run["color"], "runs.color")
        if "weight" in run and not isinstance(run["weight"], bool) and run["weight"] not in WEIGHTS:
            raise ValueError("runs.weight 必须是 light / regular / bold 或布尔值")
        if "size_pt" in run:
            value = run["size_pt"]
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError("runs.size_pt 必须是大于零的数值")
        if "font" in run and (not isinstance(run["font"], str) or not run["font"].strip()):
            raise ValueError("runs.font 必须是非空字符串")
        pieces.append(run["text"])
        for i, part in enumerate(run["text"].split("\n")):
            if i:
                lines.append([])
            if part:
                lines[-1].append({**run, "text": part})
    if "".join(pieces) != text:
        raise ValueError("runs 拼接后的文字必须与 text 完全一致")
    return [line or [{"text": ""}] for line in lines]


def _resolve_font_path(weight: str) -> str:
    import os
    fp = FONT_FILES[weight]
    if not os.path.exists(fp):
        fb = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc" if weight == "bold" else "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
        fp = fb if os.path.exists(fb) else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    return fp


def _render(line: str, weight: str, px: int):
    """用 PIL 渲染一行，返回 (墨迹宽, 墨迹高, 墨量%)。"""
    fp = _resolve_font_path(weight)
    f = ImageFont.truetype(fp, max(int(px), 6))
    canvas = Image.new("L", (int(px * (len(line) + 4) * 1.4) + 80, px * 3 + 60), 0)
    ImageDraw.Draw(canvas).text((20, 20), line, fill=255, font=f)
    a = np.array(canvas) > 128
    ys, xs = np.where(a)
    if len(xs) == 0:
        return 0, 0, 0.0
    m = a[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    return int(m.shape[1]), int(m.shape[0]), float(m.mean() * 100.0)


def _fit_px(line: str, weight: str, target_w: float) -> int:
    """整数二分像素字号（<=8 步收敛），使渲染墨迹宽贴近 target_w。"""
    lo, hi = 6, 220
    while lo < hi:
        mid = (lo + hi) // 2
        w = _render(line, weight, mid)[0]
        if w < target_w:
            lo = mid + 1
        else:
            hi = mid
    return max(6, lo)


def solve(line: str, ink_w: float, ink_density: float, dpi: float) -> dict:
    """粗细 → 字号。

    line        取该块最宽的一行（多行块的字号由最宽行决定）
    ink_w       该行墨迹宽（px）
    ink_density 该行墨量 = 墨迹像素 / 墨迹框面积（%）。同字号下字越粗墨量越大，
                且与字号无关，所以能先于字号定档。
    """
    cands = []
    seen_fonts: set[str] = set()
    for w in WEIGHTS:
        fp = _resolve_font_path(w)
        if fp in seen_fonts:
            continue
        seen_fonts.add(fp)
        px = _fit_px(line, w, ink_w)
        wpx, hpx, dens = _render(line, w, px)
        cands.append((abs(dens - ink_density), w, px, wpx, hpx, dens))
    err, weight, px, wpx, hpx, dens = min(cands, key=lambda t: t[0])
    return {
        "weight": weight,
        "size_pt": round(size_from_ink(ink_w, line, weight, dpi), 1),
        "letter_spacing_pt": 0.0,     # 首轮不猜；由 autocorrect 按渲染实测补
        "_weight_err": round(err, 1),  # 墨量差（百分点），>6 说明三档都不像，需人看
        "_dens": round(dens, 1),
    }
