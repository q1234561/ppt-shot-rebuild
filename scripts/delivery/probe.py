#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""probe.py — 读边、读色、读分段：把"点不了画布"时的临时扫描脚本收成一个入口。

为什么要有
----------
S1 量测是人读参考图写 spec，但"这条线切在哪 / 这块底色是 #F7F9FC 还是 #F2F5FA"
眼睛读不准也说不清；没有视觉的执行侧（脚本 / agent）更没得读。过去每页都现写一次性
扫描脚本——同一个"读一条线"在不同页被重写十几次，而且每次都要重新决定容差、
平滑窗口、圆角怎么避开。

这个工具只做三件确定性的事，不给建议、不写 spec：

  scan    沿一条线切色段。找分隔线、找渐变台阶、看某一行到底有几块。
  edges   给一个粗框，吸附到四条真实边界。找卡片 / 条带 / 图片的外框。
  color   读一块区域的填充：中位色、上下端色、是否渐变。

输出都是页面像素与 hex，可径直抄进 spec / override。

用法
----
  python probe.py scan  --page page --axis row --at 300 --from 0 --to 800 --tol 8
  python probe.py edges --page page --box 20,150,780,840 --search 40
  python probe.py color --page page --box 30,168,753,824

判据
----
  scan   相邻两列（行）中位色距离 > tol 即切段；短于 --min-run 的段并进左邻。
         先在垂直方向取中位，一行上的文字/噪点压不掉，所以 --band 给一段厚度。
  edges  沿目标边取 band（默认去掉两端 15% 以避开圆角），按列取中位色剖面；
         阶跃分数 = 两侧各 --win 宽的中位色距离；取峰值位置。
         峰值 < --min-step 标 weak（说明这里没有明确边界，别信这个数）。
  color  框内按行取中位色 → 上/下三分位中位色；两者距离 ≥ --grad-min 判渐变。

退出码：0 正常 / 2 输入有问题（框越界、线在画布外）。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from consts import GRAD_MIN_DELTA as GRAD_MIN      # 判"是渐变"的最小端点差，只此一处定义
from consts import LINE_EM, px_to_pt, smooth_profile
DEFAULTS = dict(tol=8.0, min_run=6, band=24, win=6, search=40, min_step=15.0)


def _load(page: Path, image: str | None) -> np.ndarray:
    p = Path(image) if image else page / "reference.png"
    if not p.exists():
        raise SystemExit(f"REFUSED: 找不到参考图 {p}")
    return np.asarray(Image.open(p).convert("RGB")).astype(np.float32)


def _hex(c) -> str:
    return "#" + "".join("%02X" % int(round(min(255, max(0, v)))) for v in c)


def cmd_scan(a: np.ndarray, args) -> int:
    H, W = a.shape[:2]
    band = max(1, int(args.band))
    if args.axis == "row":
        y = int(args.at)
        if not 0 <= y < H:
            print(f"REFUSED: y={y} 在画布外（0..{H - 1}）")
            return 2
        y0, y1 = max(0, y - band // 2), min(H, y + band // 2 + 1)
        x0, x1 = max(0, int(args.frm)), min(W, int(args.to))
        prof = np.median(a[y0:y1, x0:x1], axis=0)
        base, head, width = x0, "x", W
    else:
        x = int(args.at)
        if not 0 <= x < W:
            print(f"REFUSED: x={x} 在画布外（0..{W - 1}）")
            return 2
        x0, x1 = max(0, x - band // 2), min(W, x + band // 2 + 1)
        y0, y1 = max(0, int(args.frm)), min(H, int(args.to))
        prof = np.median(a[y0:y1, x0:x1], axis=1)
        base, head, width = y0, "y", H

    prof = smooth_profile(prof, 3 if len(prof) > 8 else 1)
    n = len(prof)
    cuts = [0]
    for i in range(1, n):
        if float(np.linalg.norm(prof[i] - prof[i - 1])) > args.tol:
            cuts.append(i)
    cuts.append(n)

    runs = []
    for k in range(len(cuts) - 1):
        s, e = cuts[k], cuts[k + 1]
        if e - s < args.min_run and runs:      # 太短：并进左邻（抗锯齿/文字边缘）
            runs[-1][1] = e
            continue
        seg = prof[s:e]
        runs.append([s, e, seg])

    print(f"扫描 {'行' if args.axis == 'row' else '列'} {head}={args.at}  "
          f"范围 {base}..{base + n - 1}  tol={args.tol:g}  band={band}")
    print(f"{'起':>6s}{'止':>6s}{'宽':>6s}  {'中位色':9s}{'段内差':>7s}")
    for s, e, seg in runs:
        mid = np.median(seg, axis=0)
        d = float(np.linalg.norm(seg.max(0) - seg.min(0)))
        print(f"{base + s:>6d}{base + e - 1:>6d}{e - s:>6d}  {_hex(mid):9s}{d:7.1f}")
    if args.json:
        out = [{"start": base + s, "end": base + e - 1, "w": e - s,
                "hex": _hex(np.median(seg, axis=0)),
                "inner_delta": round(float(np.linalg.norm(seg.max(0) - seg.min(0))), 1)}
               for s, e, seg in runs]
        Path(args.json).write_text(json.dumps({"axis": args.axis, "at": args.at,
                                               "runs": out}, ensure_ascii=False, indent=1),
                                   encoding="utf-8")
        print(f"\n→ {args.json}")
    return 0


def edge_candidates(a: np.ndarray, box, side: str, win: int, search: int, topn: int = 3):
    """沿一条边搜阶跃候选。返回 [(坐标, 分数), ...]，已做非极大抑制。

    为什么要候选列表而不是一个数：一条带上常有两三条平行的强边界（卡右边、卡间背景、
    相邻卡的左边），分数几乎一样。自动只报一个数，等于替人猜"你想吸哪条"——
    而这个判断只能由看得见画面的人做。所以全列出来，附相距粗框边多远。
    """
    x0, y0, x1, y1 = [int(round(v)) for v in box]
    H, W = a.shape[:2]
    if side in ("left", "right"):
        # 取中间 70% 的行，避开圆角
        pad = int((y1 - y0) * 0.15)
        ys, ye = max(0, y0 + pad), min(H, y1 - pad)
        coord = x0 if side == "left" else x1
        lo, hi = max(0, coord - search), min(W, coord + search)
        band = np.median(a[ys:ye, lo:hi], axis=0) if ye > ys else None
        base = lo
    else:
        pad = int((x1 - x0) * 0.15)
        xs, xe = max(0, x0 + pad), min(W, x1 - pad)
        coord = y0 if side == "top" else y1
        lo, hi = max(0, coord - search), min(H, coord + search)
        band = np.median(a[lo:hi, xs:xe], axis=1) if xe > xs else None
        base = lo
    if band is None or len(band) < 2 * win + 3:
        return None

    scored = []
    for i in range(win, len(band) - win):
        left = np.median(band[i - win:i], axis=0)
        right = np.median(band[i:i + win], axis=0)
        scored.append((float(np.linalg.norm(left - right)), base + i))
    if not scored:
        return []
    scored.sort(reverse=True)
    picked = []
    for score, coord in scored:
        if any(abs(coord - c) <= max(2 * win, 6) for c, _ in picked):   # 同一个峰的平台，不是第二个峰
            continue
        picked.append((coord, score))
        if len(picked) >= topn:
            break
    # 距离加权：粗框是人给的近似，真边界更可能落在附近。
    # 只按分数排会让"隔壁那块更强的边"抢走位置（实卡顶会吸到导航条下沿，差 50px）。
    # 权重用高斯，σ 取搜索半径的一半：偏出半径就基本出局。
    sigma = max(search / 2.0, 1.0)
    anchor = box[0] if side == "left" else box[1] if side == "top" else box[2] if side == "right" else box[3]
    picked.sort(key=lambda cs: cs[1] * math.exp(-abs(cs[0] - anchor) / sigma), reverse=True)
    return picked


def cmd_edges(a: np.ndarray, args) -> int:
    box = [float(v) for v in args.box.split(",")]
    if len(box) != 4:
        raise SystemExit("REFUSED: --box 要 x0,y0,x1,y1")
    H, W = a.shape[:2]
    raw_sides = (args.sides or "left,top,right,bottom").strip()
    _short = {"t": "top", "b": "bottom", "l": "left", "r": "right"}
    if raw_sides and "," not in raw_sides and set(raw_sides) <= set(_short):
        want = [_short[c] for c in raw_sides]
    else:
        want = [s.strip() for s in raw_sides.split(",") if s.strip()]
    out = {"x0": box[0], "y0": box[1], "x1": box[2], "y1": box[3]}
    print(f"粗框 {[int(v) for v in box]}  搜索半径 ±{args.search}  窗口 ±{args.win}")
    weak = []
    pick = {}
    for kv in (args.pick or "").split(","):
        if "=" in kv:
            k, v = kv.split("=", 1)
            pick[k.strip()] = int(v) - 1
    print(f"{'边':8s}{'原值':>7s}  候选（坐标 / 阶跃 / 距原值），按分数排：判据 strong={args.min_step:g}")
    for side in ("left", "top", "right", "bottom"):
        if side not in want:
            continue
        r = edge_candidates(a, box, side, int(args.win), int(args.search))
        orig = box[0] if side == "left" else box[1] if side == "top" else box[2] if side == "right" else box[3]
        if not r:
            print(f"{side:8s}{orig:>7.0f}  weak（band 太窄，框可能太小）")
            continue
        cells = []
        for coord, score in r:
            cells.append(f"{coord}(s={score:.0f},{coord - orig:+.0f})")
        idx = pick.get(side, 0)
        idx = max(0, min(idx, len(r) - 1))
        coord, score = r[idx]
        key = {"left": "x0", "top": "y0", "right": "x1", "bottom": "y1"}[side]
        if score >= args.min_step or args.allow_weak:
            note = ""
            if len(r) > 1 and r[1][1] >= args.min_step:
                gap = abs(coord - r[1][0])
                # 两条平行强边之间的缝（卡与卡之间 20~30px 很常见）：粗框落进缝里就无从判断
                # 该吸哪条。这时明说"有歧义"，比给一个看起来很确定的数有用。
                note = (f"  ⚠ 平行边 {coord} 与 {r[1][0]}（相距 {gap}px），"
                        f"粗框可能落在缝里，用 --pick {side}=2 取另一条") if gap < 60 \
                    else "  另一条边界：" + str(r[1][0])
            print(f"{side:8s}{orig:>7.0f}  " + "  ".join(cells) + f"   → 取 {coord}  ok{note}")
            out[key] = coord
        else:
            # 低对比边界（卡与底色差 10~14）在像素上就没有阶跃，硬吸只会吸到隔壁的强边。
            # 这时候保留原值比给一个错的数有用——错的数会被当成测量结果写进 spec。
            print(f"{side:8s}{orig:>7.0f}  " + "  ".join(cells)
                  + f"   → 保留 {int(orig)}  weak（最高阶跃 {score:.0f} < {args.min_step:g}，此处无明确边界）")
            out[key] = orig
            weak.append(side)
    bbox = [out["x0"], out["y0"], out["x1"], out["y1"]]
    print(f"\nbbox = [{', '.join(str(int(round(v))) for v in bbox)}]  "
          f"({bbox[2] - bbox[0]:.0f}x{bbox[3] - bbox[1]:.0f})"
          + (f"   未吸附：{', '.join(weak)}（沿用粗框值）" if weak else ""))
    if weak:
        print("  这几条边在像素上没有阶跃（卡与底色差 10~14 就属于这种），"
              "用 scan 读剖面定，或按视觉判断。")
    if args.json:
        Path(args.json).write_text(json.dumps({"bbox": [int(round(v)) for v in bbox]},
                                              ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"→ {args.json}")
    return 0


def cmd_color(a: np.ndarray, args) -> int:
    x0, y0, x1, y1 = [int(round(float(v))) for v in args.box.split(",")]
    H, W = a.shape[:2]
    x0, x1 = max(0, min(x0, x1)), min(W, max(x0, x1))
    y0, y1 = max(0, min(y0, y1)), min(H, max(y0, y1))
    if x1 - x0 < 4 or y1 - y0 < 4:
        print("REFUSED: 框太小（至少 4x4）")
        return 2
    sub = a[y0:y1, x0:x1]
    rows = np.median(sub, axis=1)
    third = max(1, len(rows) // 3)
    top = np.median(rows[:third], axis=0)
    bot = np.median(rows[-third:], axis=0)
    mid = np.median(rows, axis=0)
    delta = float(np.linalg.norm(top - bot))
    kind = "gradient" if delta >= args.grad_min else "flat"
    print(f"区域 ({x0},{y0})-({x1},{y1})  {x1 - x0}x{y1 - y0}")
    print(f"  fill_mid  {_hex(mid)}")
    print(f"  top       {_hex(top)}")
    print(f"  bottom    {_hex(bot)}")
    luma = 0.299 * sub[:, :, 0] + 0.587 * sub[:, :, 1] + 0.114 * sub[:, :, 2]
    ink_dark = np.median(sub[luma <= np.percentile(luma, 8)], axis=0)
    ink_light = np.median(sub[luma >= np.percentile(luma, 92)], axis=0)
    print(f"  上下差    {delta:.1f}   → {kind}"
          + ("" if kind == "flat" else "（写 gradient 时用这组端点）"))
    print(f"  ink_dark  {_hex(ink_dark)}（浅底深字）")
    print(f"  ink_light {_hex(ink_light)}（深底浅字）")
    if args.json:
        Path(args.json).write_text(json.dumps(
            {"bbox": [x0, y0, x1, y1], "fill_mid": _hex(mid), "top": _hex(top),
             "bottom": _hex(bot), "delta": round(delta, 1), "kind": kind,
             "ink_dark": _hex(ink_dark), "ink_light": _hex(ink_light)},
            ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"→ {args.json}")
    return 0



def cmd_text(a: np.ndarray, args) -> int:
    x0, y0, x1, y1 = [int(round(float(v))) for v in args.box.split(",")]
    H, W = a.shape[:2]
    x0, x1 = max(0, min(x0, x1)), min(W, max(x0, x1))
    y0, y1 = max(0, min(y0, y1)), min(H, max(y0, y1))
    if x1 - x0 < 4 or y1 - y0 < 4:
        print("REFUSED: 框太小（至少 4x4）")
        return 2
    sub = a[y0:y1, x0:x1]
    h, w = sub.shape[:2]
    # 用四边像素中位数作局部底色，同时兼容浅底深字与深底浅字
    rim = np.concatenate([sub[0, :], sub[-1, :], sub[:, 0], sub[:, -1]], axis=0)
    bg = np.median(rim, axis=0)
    dist = np.linalg.norm(sub - bg, axis=2)
    thresh = max(24.0, float(dist.max()) * 0.35)
    fg = dist >= thresh
    row_cnt = fg.sum(axis=1)
    active = row_cnt >= max(3, int(math.ceil(w * 0.02)))

    # 切分文本行（允许 <=2px 的笔画断隙）
    raw_lines = []
    in_seg = False
    seg_s = 0
    for r in range(h):
        if active[r] and not in_seg:
            in_seg = True
            seg_s = r
        elif not active[r] and in_seg:
            in_seg = False
            raw_lines.append([seg_s, r])
    if in_seg:
        raw_lines.append([seg_s, h])

    lines = []
    for s, e in raw_lines:
        if lines and s - lines[-1][1] <= 1:
            lines[-1][1] = e
        else:
            lines.append([s, e])
    # 过滤 <=2px 的噪点条
    lines = [(s, e) for s, e in lines if e - s >= 3]
    if not lines:
        print(f"区域 ({x0},{y0})-({x1},{y1})  未检测到明显文字墨迹（thresh={thresh:.1f}）")
        return 0

    dpi = float(args.dpi)
    print(f"区域 ({x0},{y0})-({x1},{y1})  dpi={dpi:g}  检测到 {len(lines)} 行文字：")
    line_info = []
    for idx, (ls, le) in enumerate(lines, 1):
        xs = np.where(fg[ls:le].any(axis=0))[0]
        lx0, lx1 = x0 + int(xs.min()), x0 + int(xs.max()) + 1
        ly0, ly1 = y0 + ls, y0 + le
        ink_h = le - ls
        pt_lo = px_to_pt(ink_h / 0.85, dpi)
        pt_hi = px_to_pt(ink_h / 0.78, dpi)
        print(f"  行{idx}: bbox=[{lx0}, {ly0}, {lx1}, {ly1}]  ink_h={ink_h}px  单行参考字号≈{pt_lo:.1f}~{pt_hi:.1f}pt")
        line_info.append({"bbox": [lx0, ly0, lx1, ly1], "ink_h_px": ink_h,
                          "center_y": (ly0 + ly1) / 2.0,
                          "single_pt_range": [round(pt_lo, 1), round(pt_hi, 1)]})

    out = {"dpi": dpi, "lines": line_info}
    if len(line_info) >= 2:
        pitches = [line_info[i + 1]["center_y"] - line_info[i]["center_y"]
                   for i in range(len(line_info) - 1)]
        pitch_med = float(np.median(pitches))
        pt_by_em = px_to_pt(pitch_med / LINE_EM, dpi)
        pt_raw = px_to_pt(pitch_med, dpi)
        print(f"  行距 pitch={pitch_med:.1f}px  → 1.0倍行距参考字号≈{pt_by_em:.1f}pt（按 pitch*72/dpi={pt_raw:.1f}pt）")
        out["pitch_px"] = round(pitch_med, 1)
        out["est_size_pt_1x"] = round(pt_by_em, 1)
    else:
        print("  注：单行墨高受字体/中英文影响，仅供参考；同字号 >=2 行请用多行框测 pitch。")

    if args.json:
        Path(args.json).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"→ {args.json}")
    return 0




def _measure_color_box(a: np.ndarray, box, grad_min: float) -> dict | None:
    x0, y0, x1, y1 = [int(round(float(v))) for v in box]
    H, W = a.shape[:2]
    x0, x1 = max(0, min(x0, x1)), min(W, max(x0, x1))
    y0, y1 = max(0, min(y0, y1)), min(H, max(y0, y1))
    if x1 - x0 < 4 or y1 - y0 < 4:
        return None
    sub = a[y0:y1, x0:x1]
    rows = np.median(sub, axis=1)
    third = max(1, len(rows) // 3)
    top = np.median(rows[:third], axis=0)
    bot = np.median(rows[-third:], axis=0)
    mid = np.median(rows, axis=0)
    delta = float(np.linalg.norm(top - bot))
    kind = "gradient" if delta >= grad_min else "flat"
    luma = 0.299 * sub[:, :, 0] + 0.587 * sub[:, :, 1] + 0.114 * sub[:, :, 2]
    ink_dark = np.median(sub[luma <= np.percentile(luma, 8)], axis=0)
    ink_light = np.median(sub[luma >= np.percentile(luma, 92)], axis=0)
    return {
        "bbox": [x0, y0, x1, y1], "fill_mid": _hex(mid), "top": _hex(top),
        "bottom": _hex(bot), "delta": round(delta, 1), "kind": kind,
        "ink_dark": _hex(ink_dark), "ink_light": _hex(ink_light),
    }


def _measure_text_box(a: np.ndarray, box, dpi: float, expected_lines: int | None = None)-> dict | None:
    x0, y0, x1, y1 = [int(round(float(v))) for v in box]
    H, W = a.shape[:2]
    x0, x1 = max(0, min(x0, x1)), min(W, max(x0, x1))
    y0, y1 = max(0, min(y0, y1)), min(H, max(y0, y1))
    if x1 - x0 < 4 or y1 - y0 < 4:
        return None
    sub = a[y0:y1, x0:x1]
    h, w = sub.shape[:2]
    rim = np.concatenate([sub[0, :], sub[-1, :], sub[:, 0], sub[:, -1]], axis=0)
    bg = np.median(rim, axis=0)
    dist = np.linalg.norm(sub - bg, axis=2)
    thresh = max(24.0, float(dist.max()) * 0.35)
    fg = dist >= thresh
    active = fg.sum(axis=1) >= max(3, int(math.ceil(w * 0.02)))
    raw_lines, in_seg, seg_s = [], False, 0
    for r in range(h):
        if active[r] and not in_seg:
            in_seg, seg_s = True, r
        elif not active[r] and in_seg:
            in_seg = False
            raw_lines.append([seg_s, r])
    if in_seg:
        raw_lines.append([seg_s, h])
    gap_tol = max(2, int(h * 0.06)) if expected_lines == 1 else max(1, min(3, int(h * 0.03)))
    lines = []
    for s, e in raw_lines:
        if lines and s - lines[-1][1] <= gap_tol:
            lines[-1][1] = e
        else:
            lines.append([s, e])
    lines = [(s, e) for s, e in lines if e - s >= 3]
    if not lines:
        return {"dpi": dpi, "lines": []}
    # 若声明为单行文本，合并全部有效墨迹纵跨度，防止大字号汉字横画断隙被劈成多行导致字号雪崩
    if expected_lines == 1 and len(lines) > 1:
        lines = [(lines[0][0], lines[-1][1])]
    line_info = []
    for ls, le in lines:
        xs = np.where(fg[ls:le].any(axis=0))[0]
        lx0, lx1 = x0 + int(xs.min()), x0 + int(xs.max()) + 1
        ly0, ly1 = y0 + ls, y0 + le
        ink_h = le - ls
        line_info.append({
            "bbox": [lx0, ly0, lx1, ly1], "ink_h_px": ink_h,
            "center_y": (ly0 + ly1) / 2.0,
            "single_pt_range": [round(px_to_pt(ink_h / 0.85, dpi), 1),
                                round(px_to_pt(ink_h / 0.78, dpi), 1)],
        })
    out = {"dpi": dpi, "lines": line_info}
    if len(line_info) >= 2 and expected_lines != 1:
        pitches = [line_info[i + 1]["center_y"] - line_info[i]["center_y"]
                   for i in range(len(line_info) - 1)]
        pitch_med = float(np.median(pitches))
        est_1x = px_to_pt(pitch_med / LINE_EM, dpi)
        # 交叉校验：若 est_1x 与单行墨高估值的中值偏差过大，说明存在误劈行或大行距，给出标记
        med_single = float(np.median([(li["single_pt_range"][0] + li["single_pt_range"][1]) / 2.0 for li in line_info]))
        if med_single > 0 and est_1x < med_single * 0.6:
            out["pitch_warn"] = f"est_1x={est_1x:.1f}pt 远小于单行墨高≈{med_single:.1f}pt，疑似误劈行"
        else:
            out["pitch_px"] = round(pitch_med, 1)
            out["est_size_pt_1x"] = round(est_1x, 1)
    return out


def _luma_hex(hx: str) -> float:
    h = hx.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return 0.299 * r + 0.587 * g + 0.114 * b


def _snap_rect_box(a: np.ndarray, box, win: int, search: int, min_step: float):
    out = [float(v) for v in box]
    notes = []
    for idx, side in enumerate(("left", "top", "right", "bottom")):
        r = edge_candidates(a, out, side, win, search)
        if not r:
            continue
        coord, score = r[0]
        if score < min_step:
            notes.append(f"{side}:weak({score:.0f})")
            continue
        if len(r) > 1 and r[1][1] >= min_step and abs(coord - r[1][0]) < 60:
            notes.append(f"{side}:ambig({coord}/{r[1][0]})")
            continue
        out[idx] = int(round(coord))
    return [int(round(v)) for v in out], notes


def cmd_batch(a: np.ndarray, args) -> int:
    spec_path = Path(args.spec)
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    cv = spec.get("canvas") or {}
    inferred_dpi = float(cv.get("w_px") or a.shape[1]) / float(cv.get("width_in") or 13.3333333)
    dpi = float(cv.get("dpi") or (args.dpi if args.dpi != 96.0 else inferred_dpi))
    res = {"dpi": round(dpi, 2), "containers": {}, "elements": {}, "unresolved": []}
    updated = 0
    warn_notes = []

    for c in spec.get("containers", []):
        cid = str(c.get("id") or "")
        if c.get("type") == "chart":
            continue
        if not (cid and isinstance(c.get("bbox"), list) and len(c["bbox"]) == 4):
            continue
        if args.write and c.get("shape") in ("rect", "rounded_rect") and not cid.startswith("nav_"):
            snapped, notes = _snap_rect_box(a, c["bbox"], int(args.win), int(args.search), float(args.min_step))
            if snapped != [int(round(float(v))) for v in c["bbox"]]:
                c["bbox"] = snapped
                updated += 1
            if notes:
                warn_notes.append(f"{cid} 吸边保留: {','.join(notes)}")
        info = _measure_color_box(a, c["bbox"], args.grad_min)
        if info:
            res["containers"][cid] = info
            if args.write:
                has_fill = c.get("fill") not in (None, "", "auto")
                has_grad = isinstance(c.get("gradient"), list) and len(c["gradient"]) >= 2
                if not has_fill and not has_grad:
                    if info["kind"] == "gradient" and c.get("type") != "table":
                        c.pop("fill", None)
                        c["gradient"] = [info["top"], info["bottom"]]
                        c.setdefault("gradient_angle", 90)
                    else:
                        c["fill"] = info["fill_mid"]
                    updated += 1
        elif args.write and c.get("fill") == "auto":
            res["unresolved"].append(f"{cid}.fill(框过薄或无法测色)")

    for el in spec.get("elements", []):
        eid = str(el.get("id") or "")
        if not (eid and isinstance(el.get("bbox"), list) and len(el["bbox"]) == 4):
            continue
        exp_lines = str(el.get("text") or "").count("\n") + 1 if el.get("text") else None
        cinfo = _measure_color_box(a, el["bbox"], args.grad_min)
        tinfo = _measure_text_box(a, el["bbox"], dpi, expected_lines=exp_lines)
        res["elements"][eid] = {"color": cinfo, "text": tinfo}
        if args.write:
            if el.get("color") in (None, "", "auto"):
                if cinfo:
                    bg_luma = _luma_hex(cinfo["fill_mid"])
                    el["color"] = cinfo["ink_light"] if bg_luma < 140 else cinfo["ink_dark"]
                    updated += 1
                else:
                    res["unresolved"].append(f"{eid}.color(无法测色)")
            cur_pt = el.get("size_pt")
            need_pt = cur_pt in (None, "", "auto") or (isinstance(cur_pt, (int, float)) and cur_pt <= 0)
            if need_pt:
                if tinfo and tinfo.get("est_size_pt_1x"):
                    est = float(tinfo["est_size_pt_1x"])
                    if 9.0 <= est <= 72.0:
                        el["size_pt"] = est
                        updated += 1
                    else:
                        res["unresolved"].append(f"{eid}.size_pt(异常估测 {est}pt 已跳过)")
                elif tinfo and tinfo.get("lines"):
                    lo, hi = tinfo["lines"][0]["single_pt_range"]
                    est = round((lo + hi) / 2.0, 1)
                    if 9.0 <= est <= 72.0:
                        el["size_pt"] = est
                        updated += 1
                    else:
                        res["unresolved"].append(f"{eid}.size_pt(异常单行估测 {est}pt 已跳过)")
                else:
                    res["unresolved"].append(f"{eid}.size_pt(未检测到文字墨迹)")

    print(f"batch 实测完成：容器 {len(res['containers'])} 个，文字元素 {len(res['elements'])} 个（dpi={dpi:g}）")
    if args.write:
        spec_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"batch --write：回写 {updated} 处实测值 → {spec_path}")
        for w in warn_notes[:16]:
            print(f"  ! {w}")
        if len(warn_notes) > 16:
            print(f"  ! ... 共 {len(warn_notes)} 条吸边告警")
        if res["unresolved"]:
            print(f"UNRESOLVED ({len(res['unresolved'])} 处 auto 未能自动填充，需手工补测): {', '.join(res['unresolved'][:16])}")
    if args.json:
        Path(args.json).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"→ {args.json}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="读边 / 读色 / 读分段")
    ap.add_argument("cmd", choices=["scan", "edges", "color", "text", "batch"])
    ap.add_argument("--page", default="page")
    ap.add_argument("--image", default=None)
    ap.add_argument("--axis", default="row", choices=["row", "col"])
    ap.add_argument("--at", type=int, default=0)
    ap.add_argument("--from", dest="frm", type=int, default=0)
    ap.add_argument("--to", type=int, default=0)
    ap.add_argument("--tol", type=float, default=DEFAULTS["tol"])
    ap.add_argument("--min-run", type=int, default=DEFAULTS["min_run"])
    ap.add_argument("--band", type=int, default=DEFAULTS["band"])
    ap.add_argument("--box", default="")
    ap.add_argument("--sides", default="")
    ap.add_argument("--win", type=int, default=DEFAULTS["win"])
    ap.add_argument("--search", type=int, default=DEFAULTS["search"])
    ap.add_argument("--min-step", type=float, default=DEFAULTS["min_step"])
    ap.add_argument("--pick", default="", help="right=2 指定取该边的第 2 个候选")
    ap.add_argument("--allow-weak", action="store_true", help="连弱边也采信（默认保留粗框值）")
    ap.add_argument("--grad-min", type=float, default=GRAD_MIN)
    ap.add_argument("--dpi", type=float, default=96.0, help="text 子命令换算 pt 用的画布 dpi（默认 96）")
    ap.add_argument("--spec", default="", help="batch 子命令读取的 spec.json / spec.draft.json")
    ap.add_argument("--write", action="store_true", help="batch 子命令把实测吸边/色值/字号回写进 --spec（仅补全缺失或 auto 字段）")
    ap.add_argument("--json", default=None)
    args = ap.parse_args()

    page = Path(args.page).resolve()
    a = _load(page, args.image)
    H, W = a.shape[:2]
    if args.cmd == "scan":
        if not args.to:
            args.to = W if args.axis == "row" else H
        return cmd_scan(a, args)
    if args.cmd == "edges":
        if not args.box:
            raise SystemExit("REFUSED: edges 要给 --box x0,y0,x1,y1（粗框即可）")
        return cmd_edges(a, args)
    if args.cmd == "text":
        if not args.box:
            raise SystemExit("REFUSED: text 要给 --box x0,y0,x1,y1")
        return cmd_text(a, args)
    if args.cmd == "batch":
        if not args.spec:
            raise SystemExit("REFUSED: batch 要给 --spec <spec.json>")
        return cmd_batch(a, args)
    if not args.box:
        raise SystemExit("REFUSED: color 要给 --box x0,y0,x1,y1")
    return cmd_color(a, args)


if __name__ == "__main__":
    sys.exit(main())
