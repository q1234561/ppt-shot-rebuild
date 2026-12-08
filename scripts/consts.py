#!/usr/bin/env python3
"""consts.py — px/pt 换算与行高常量的唯一真值。

任何脚本需要「字号 → 行距 / 框高」的比例，都必须 import 这里，
不要在各自文件里再写一遍数字。

LINE_EM 的含义
--------------
PowerPoint 的「多倍行距 n」不是 n×字号，而是 n×**字体自然行高**。
微软雅黑 bold/regular 的自然行高实测 ≈1.20em（见下方实测记录）。
所以：给定目标行距 pitch_px，要写进 pptx 的倍数 = pitch_px / (字号px × LINE_EM)。

实测记录（2026-11-06，本机 PowerPoint，微软雅黑，125.4dpi 定稿三块）
  c1sub  size 19.7pt=34.31px  spacing 1.181 → pitch 48px → 反解 1.185
  c2sub  size 18.7pt=32.57px  spacing 1.224 → pitch 48px → 反解 1.204
  c3     size 26.1pt=45.46px  spacing 1.093 → pitch 59.5px → 反解 1.198
中值 1.20，散差 ±0.01（像素测量噪声量级）。
旧值 1.32 是错的，会让行距紧约 10%。
"""
from __future__ import annotations

# 字体自然行高 / 字号。换字体或换渲染器（WPS / LibreOffice）必须重标，否则必偏。
LINE_EM = 1.20

def px_to_pt(px: float, dpi: float) -> float:
    return px * 72.0 / dpi


def pt_to_px(pt: float, dpi: float) -> float:
    return pt * dpi / 72.0


def spacing_for_pitch(pitch_px: float, size_pt: float, dpi: float) -> float:
    """目标行距(px) → 写进 pptx 的行距倍数。"""
    return pitch_px / max(pt_to_px(size_pt, dpi) * LINE_EM, 1e-6)

# ---------------------------------------------------------------- 共用判据（唯一真值）
# 这些数字以前散在 4~6 个文件里各写一遍，同一个问题在不同脚本得到不同结论
# （2026-11-07 审计）。现在只在这里定义。

import numpy as _np

LUMA = _np.array([0.299, 0.587, 0.114], dtype=_np.float32)   # 灰度口径（= 原包 compare_reference）
INK_LUMA_MAX = 150          # 不知道文字色时：灰度 < 150 视为墨迹（深字压浅底）
INK_DIST_MIN = 55           # 不知道文字色时：与局部底色距离 > 55 视为墨迹（浅字压深底）
INK_MARGIN = 25             # 知道文字色时："比底色更接近文字色"至少要领先这么多
GRAD_MIN_DELTA = 12.0       # 判"是渐变"的最小端点色差（三处旧值 3 / 10 / 12，取最严）
BOX_PAD_RATIO = 1.06        # 文字框宽 = bbox 宽 × 此值 + BOX_PAD_EM×字号（build 与 spec_lint 共用）
BOX_PAD_EM = 0.20
CANVAS_W, CANVAS_H = 1672, 941   # 只作缺省；真实画布必须读 spec.canvas
DPI_DEFAULT = 125.4

DRAW_LAYERS = {"containers": 100.0, "assets": 200.0, "elements": 300.0}


def draw_order(section: str, el: dict) -> tuple[float, float]:
    """Effective layer, then the default layer as a tie breaker."""
    layer = DRAW_LAYERS[section]
    z = el.get("z_index")
    return (layer if z is None else float(z), layer)


def canvas_bleed_sides(bbox, canvas: dict) -> set[str]:
    """Edges of an object's box that coincide with a valid canvas edge."""
    w, h = float(canvas.get("w_px") or 0), float(canvas.get("h_px") or 0)
    if w <= 0 or h <= 0 or not bbox or len(bbox) != 4:
        return set()
    return {side for side, value, edge in zip(
        ("left", "top", "right", "bottom"), bbox, (0, 0, w, h))
        if abs(float(value) - edge) <= 0.001}

# elements 段里「会不会被画成文字」的**唯一判据**（本库只有一条，不要再造第二条）。
NON_TEXT_KINDS = frozenset({"shape", "image", "table", "line", "chart", "picture"})

# containers 段允许的 `type` 取值（非普通预设形状时使用）。
CONTAINER_TYPES = frozenset({"table", "chart"})

# containers 段允许的 `shape` 取值。**不含 `table`/`chart`**——那些是 `type` 的取值。
# build.SHAPES 是同一份事实的另一个副本，由用例钉住两边相等（spec_lint 不能 import build：
# 那会把 pptx/PIL 拖进 lint 层）。
SHAPE_NAMES = frozenset({
    "rect", "rounded_rect", "ellipse", "chevron", "right_arrow", "left_arrow", "diamond",
    "parallelogram", "trapezoid", "freeform", "line",
    "donut", "block_arc", "pie", "triangle", "pentagon", "hexagon",
    "up_arrow", "down_arrow", "left_brace", "right_brace", "callout",
})

# 数据图表（type: "chart"）允许的 kind 与渲染模式（唯一真值，charts.py 与 spec_lint.py 共用）
CHART_KINDS = frozenset({
    "radar", "pareto", "column", "bar", "line", "pie", "scatter",
})
CHART_RENDER_MODES = frozenset({"native", "vector"})



def is_picture(sh) -> bool:
    """「这个形状是不是图片」——**全库唯一判据**。"""
    if getattr(sh, "shape_type", None) == 13:
        return True
    return sh.__class__.__name__ == "Picture"


def is_text_el(el) -> bool:
    """**已降级**：只回答"它自报属于哪一类内容"（分组 / 归属用），**不用于**判断画不画文字。"""
    t = (el or {}).get("type")
    return str(t if t is not None else "text").strip().lower() not in NON_TEXT_KINDS


def drawn_as_text(el) -> bool:
    """build 会不会把它画成文字框 —— 判据是**段位**（elements 段的元素恒为 True）。"""
    return isinstance(el, dict)


# ---------------------------------------------------------------- 颜色解析（唯一实现）
HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


def parse_hex_color(value, what: str = "color") -> str:
    """'#RRGGBB' / '#RGB' → 'RRGGBB'（6 位大写）；认不出抛 ValueError，带人话。"""
    raw = str("" if value is None else value).strip()
    h = raw[1:] if raw.startswith("#") else raw
    if len(h) == 3 and all(c in HEX_DIGITS for c in h):
        h = "".join(c * 2 for c in h)
    if len(h) != 6 or any(c not in HEX_DIGITS for c in h):
        raise ValueError(f"颜色写法不认识：{raw or '(空)'}"
                         f"（要 #RRGGBB 或 #RGB；位置：{what}）")
    return h.upper()


# ---------------------------------------------------------------- 线型 / 箭头（唯一实现）
LINE_DASH = ("solid", "dash", "dashDot", "lgDash", "lgDashDot", "lgDashDotDot",
             "sysDot", "sysDash")
LINE_HEAD = ("none", "triangle", "stealth", "oval", "diamond", "arrow")
LINE_HEAD_SIZE = ("sm", "med", "lg")


def parse_line_style(cfg: dict, eid: str = "line") -> dict:
    """校验并规范化 `line` 段的 `dash` / `head` / `tail`。不合法抛 ValueError（人话）。"""
    out: dict = {"dash": None, "head": None, "tail": None}
    dash = cfg.get("dash")
    if dash not in (None, ""):
        key = str(dash).strip()
        if key not in LINE_DASH:
            raise ValueError(f"{eid}: line.dash={dash!r} 不认识（只认 {list(LINE_DASH)}；"
                             f"虚线写 'dash'，点线写 'sysDot'，长划线写 'lgDash'）")
        out["dash"] = key
    for side, label in (("head", "起点"), ("tail", "终点")):
        raw = cfg.get(side)
        if raw in (None, ""):
            continue
        if isinstance(raw, dict):
            kind = str(raw.get("type", "none")).strip()
            wide = str(raw.get("w", "med")).strip()
            leng = str(raw.get("len", "med")).strip()
        else:
            kind, wide, leng = str(raw).strip(), "med", "med"
        if kind not in LINE_HEAD:
            raise ValueError(f"{eid}: line.{side}.type={kind!r} 不认识"
                             f"（只认 {list(LINE_HEAD)}；箭头一般写 'triangle'）")
        if wide not in LINE_HEAD_SIZE or leng not in LINE_HEAD_SIZE:
            raise ValueError(f"{eid}: line.{side} 的 w/len={wide!r}/{leng!r} 不认识"
                             f"（只认 {list(LINE_HEAD_SIZE)}）")
        out[side] = {"type": kind, "w": wide, "len": leng}
    return out


def shape_id(sh) -> str:
    """成品 pptx 里「这个形状是谁」的**唯一取值处**：`cNvPr@title` 优先，否则 `name`。"""
    try:
        found = sh._element.xpath(
            "./p:nvGrpSpPr/p:cNvPr | ./p:nvSpPr/p:cNvPr | ./p:nvPicPr/p:cNvPr | "
            "./p:nvGraphicFramePr/p:cNvPr | ./p:nvCxnSpPr/p:cNvPr"
        )
        if not found:
            found = sh._element.xpath(".//p:cNvPr")
        if found:
            return found[0].get("title") or sh.name
    except Exception:               # 非 DrawingML 元素（不该出现）：退回 name，不崩
        pass
    return sh.name


def ink_mask(rgb, text_color=None):
    """墨迹掩膜：全流程唯一实现。"""
    roi = _np.asarray(rgb).astype(_np.int16)
    border = _np.concatenate([roi[0], roi[-1], roi[:, 0], roi[:, -1]])
    bg = _np.median(border, axis=0)
    if isinstance(text_color, str) and text_color.strip():
        h = text_color.strip().lstrip("#")
        if len(h) == 6:
            fg = _np.array([int(h[i:i + 2], 16) for i in (0, 2, 4)], dtype=_np.int16)
            if _np.abs(fg - bg).max() < 24:
                g = roi.mean(axis=2)
                return _np.abs(g - _np.median(g)) > INK_DIST_MIN
            d_fg = _np.linalg.norm(roi - fg, axis=2)
            d_bg = _np.linalg.norm(roi - bg, axis=2)
            return (d_fg < d_bg - INK_MARGIN) & (d_fg < 110)
    g = roi.astype(_np.float32) @ LUMA
    far = _np.linalg.norm(roi - bg, axis=2) > INK_DIST_MIN
    return (g < INK_LUMA_MAX) | far


def smooth_profile(a: _np.ndarray, k: int = 3) -> _np.ndarray:
    """一维剖面的 k 点均值平滑（_np.repeat 端部延拓），供 probe 与 measure 共用一份实现。"""
    if k <= 1 or len(a) < k:
        return a
    pad = k // 2
    padded = _np.concatenate([_np.repeat(a[:1], pad, 0), a, _np.repeat(a[-1:], pad, 0)])
    return _np.stack([_np.convolve(padded[:, i], _np.ones(k) / k, "valid") for i in range(a.shape[1])], 1)
