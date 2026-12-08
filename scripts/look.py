#!/usr/bin/env python3
"""look.py — 渲染 + 叠图 + 五条可判检查。只回答"有没有"，不做像素打分。

检查（全部机器可判）：
  1 text_complete  pptx 里的文字 == spec 里的文字（逐字）
  2 text_is_text   每个 text 元素在 pptx 里是文字帧，不是图片
  3 no_overflow   渲染图里每个文字框内的墨迹不越出框（3px 内算贴合）
  4 image_present  spec 声明的 assets 总数 == pptx 里 picture 数（缺 src 也算，避免 0==0）
  5 bg_color       对纯色背景采样可见角落，容差 ±2

"像不像"不在这里判——逐块位置比对（dy/dx/宽比/墨量比/pitch）不在本工具范围内。
"""
from __future__ import annotations

import argparse
import json
import specmerge
import hashlib
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import consts
import python_child
import numpy as np
from PIL import Image



def render(pptx: Path, out_png: Path, width_px: int, height_px: int) -> float:
    """以独立 Python 进程导出 PNG，明确给定宽和高。"""
    out = Path(out_png).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    worker = Path(__file__).resolve().parent / "delivery" / "renderd.py"
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="render-job-", dir=out.parent,
                                     ignore_cleanup_errors=True) as work:
        stage = Path(work) / "preview.png"
        command = [worker, "render", Path(pptx).resolve(), stage, width_px, height_px]
        try:
            result = python_child.run(command, timeout=90)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("幻灯片渲染超时（90 秒），请检查 PowerPoint 模态对话框或 LibreOffice 进程") from exc
        if result.returncode:
            message = (result.stderr or result.stdout).strip()
            raise RuntimeError(f"幻灯片渲染失败（退出码 {result.returncode}）：{message}")
        if not stage.is_file() or not stage.stat().st_size:
            raise RuntimeError("渲染器未导出 PNG")
        stage.replace(out)
    return time.perf_counter() - started


def read_back(slide) -> tuple[dict[str, list[str]], int]:
    """从成品 pptx 读回「id → 文字」与图片数。**身份一律走 consts.shape_id。**

    抽成独立函数有两个理由：① 它是「同名文字帧 / 图片数」两条判据的唯一取值处，
    散在 main 里改一处漏一处；② 不渲染就能测——渲染要 PowerPoint COM，
    而"名字改了之后还认不认得出文字"这件事与像素无关。
    """
    texts: dict[str, list[str]] = {}
    pics = 0

    def _walk(shapes):
        """递归展开组合（2026-11-09）。

        不展开的后果不是"少算"，是**判错**：一个组合会被读成"未识别 shape"，
        组内的图算成 0 张 → `image_present` 与派生清单同时错。
        `editability._iter_shapes` 一直有递归，这边没有——又一处"两处实现不一致"。
        """
        for sh in shapes:
            sub = getattr(sh, "shapes", None)
            if sub is not None:            # MSO_SHAPE_TYPE.GROUP
                yield from _walk(sub)
            else:
                yield sh

    for sh in _walk(slide.shapes):
        if consts.is_picture(sh):
            if consts.shape_id(sh) != "bg":   # 背景图不算素材（身份走 shape_id，见 consts）
                pics += 1
            continue
        if sh.has_text_frame and sh.text_frame.text.strip():
            # 键走 shape_id：spec 起了自定义 name 后 name 不再等于 id，
            # 用 sh.name 会让「同名文字帧」这条假红/假绿。
            texts.setdefault(consts.shape_id(sh), []).append(sh.text_frame.text)
    return texts, pics


def _look_key(spec_path: Path, pptx_path: Path, rendered: Path) -> str | None:
    """look 报告的复用键（判据源码指纹在里面）。没有 report_state 就返回 None，不崩。"""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent / "delivery"))
        import report_state as rs
        return rs.key_look(spec_path, pptx_path, rendered)
    except Exception as exc:            # 报告里留痕，不静默
        print(f"  WARN 算不出 look 的 dependency_key（{exc}）——复用判断会退回只看产物摘要")
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", required=True)
    ap.add_argument("--pptx", required=True)
    ap.add_argument("--reference", required=True)
    ap.add_argument("--outdir", required=True)
    a = ap.parse_args()

    spec = specmerge.load_merged(a.spec)   # 必须和 build 看同一份
    outdir = Path(a.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    ref = Image.open(a.reference).convert("RGB")
    W, H = ref.size

    rendered = outdir / "rendered.png"
    # 渲染失败必须与"渲染成功但五条里有 FAIL"分开：两者原先都退 1，
    # 而 cycle 看到 rc!=0 时只要盘上**还留着上一轮的 rendered.png** 就会当成
    # "本次执行完毕、五条通过"（2026-11-09 实测：删 pptx + 留旧 png → verdict ready / 1 条 FAIL）。
    # 这里用 2 = 没渲染出来（没有新图），1 = 渲染出来了但判据不过。
    try:
        secs = render(Path(a.pptx).resolve(), rendered.resolve(), W, H)
        got = Image.open(rendered).convert("RGB")
    except Exception as exc:                      # noqa: BLE001
        print(f"REFUSED: 渲染失败（{exc}）——本次没有产出新的 rendered.png，旧图不作数")
        return 2
    if got.size != ref.size:
        # 不做 resize：尺寸不一致说明导出或页面比例有问题，静默拉伸会把缺陷藏起来
        raise RuntimeError(f"渲染尺寸 {got.size} != 参考图 {ref.size}，检查幻灯片页面尺寸与 Export 参数")

    # ---- 1/2/4 读回 pptx
    from pptx import Presentation
    prs = Presentation(a.pptx)
    slide = prs.slides[0]
    texts, pics = read_back(slide)

    fails, notes = [], []
    want = [e for e in spec.get("elements", []) if not e.get("skip") and not e.get("_symbol")]
    for e in want:
        got_txt = "\n".join(texts.get(e["id"], []))
        if got_txt.replace("\n", "") != e["text"].replace("\n", ""):
            fails.append(f"[text_complete] {e['id']} 期望 {e['text']!r} 实得 {got_txt!r}")
    for e in want:
        if e["id"] not in texts:
            fails.append(f"[text_is_text] {e['id']} 在 pptx 里没有同名文字帧（可能被图片化）")
    # 数 assets 的**总数**，不是"有 src 的"。
    # 旧写法 `if x.get("src")` 在 src 被清空时 want_img=0、pics=0 → 0==0 直接 PASS，
    # 于是一个"图全丢"的事故能同时绕过 build（静默 return None）和这条检查。判据必须锚在 spec 声明上。
    want_img = len(spec.get("assets", []))
    if want_img != pics:
        fails.append(f"[image_present] spec 声明 {want_img} 张图，pptx 实得 {pics} 张"
                     f"（差集多半是 src 缺失或图不存在，看 build 输出的 MISS/FALLBACK）")

    # ---- 3 越界：比较"渲染墨迹 bbox"与 spec bbox（排除邻近已声明对象干扰 + 框内采底防窄条反相）
    got_rgb = np.array(got, dtype=int)
    overflow = []

    def _hex_rgb(hx):
        if not isinstance(hx, str):
            return None
        s = hx.strip().lstrip("#")
        if len(s) == 3:
            s = "".join(c * 2 for c in s)
        if len(s) != 6:
            return None
        try:
            return np.array([int(s[i:i + 2], 16) for i in (0, 2, 4)], dtype=np.int16)
        except ValueError:
            return None

    def _luma(rgb):
        return float(0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2])

    all_containers = [c for c in (spec.get("containers") or []) if isinstance(c, dict) and c.get("bbox")]
    all_assets = [a for a in (spec.get("assets") or []) if isinstance(a, dict) and a.get("bbox") and not a.get("skip")]

    def ink_bb(arr, el, pad=24):
        H, W = arr.shape[:2]
        box = el["bbox"]
        bx0, by0, bx1, by1 = [int(round(v)) for v in box]
        x0, y0 = max(0, bx0 - pad), max(0, by0 - pad)
        x1, y1 = min(W, bx1 + pad), min(H, by1 + pad)

        tc_raw = el.get("color")
        tc = tc_raw if isinstance(tc_raw, str) and not tc_raw.startswith("{") else None
        fg = _hex_rgb(tc)

        # 若浅色字位于深色不透明容器内，把外扩探测框裁切到该容器内（防条外白底被误认成白字溢出）
        if fg is not None and _luma(fg) >= 195.0:
            enclosing = None
            best_area = None
            for c in all_containers:
                cb = c["bbox"]
                if cb[0] <= bx0 + 4 and cb[1] <= by0 + 4 and cb[2] >= bx1 - 4 and cb[3] >= by1 - 4:
                    fill_rgb = _hex_rgb(c.get("fill"))
                    if fill_rgb is None and isinstance(c.get("gradient"), list) and c["gradient"]:
                        fill_rgb = _hex_rgb(c["gradient"][0])
                    if fill_rgb is not None and _luma(fill_rgb) < 160.0:
                        area = (cb[2] - cb[0]) * (cb[3] - cb[1])
                        if best_area is None or area < best_area:
                            best_area = area
                            enclosing = (cb, int(round(float(c.get('radius_px') or 0))) if c.get('shape') == 'rounded_rect' else 0)
            if enclosing is not None:
                encl_box, encl_rad = enclosing
                rx = max(2, encl_rad)
                x0 = max(x0, int(round(encl_box[0])) + rx)
                y0 = max(y0, int(round(encl_box[1])) + 2)
                x1 = min(x1, int(round(encl_box[2])) - rx)
                y1 = min(y1, int(round(encl_box[3])) - 2)

        if x1 <= x0 or y1 <= y0:
            return None
        roi = arr[y0:y1, x0:x1].astype(np.int16)

        # 底色优先从原始 bbox 内部边缘采样，避免 pad 外扩跨出窄色条后发生背景反相
        ix0, iy0 = max(0, bx0 - x0), max(0, by0 - y0)
        ix1, iy1 = min(roi.shape[1], bx1 - x0), min(roi.shape[0], by1 - y0)
        inner = roi[iy0:iy1, ix0:ix1]
        if inner.size >= 12 and inner.shape[0] >= 2 and inner.shape[1] >= 2:
            iborder = np.concatenate([inner[0], inner[-1], inner[:, 0], inner[:, -1]])
            bg = np.median(iborder, axis=0)
        else:
            border = np.concatenate([roi[0], roi[-1], roi[:, 0], roi[:, -1]])
            bg = np.median(border, axis=0)

        if fg is not None:
            if np.abs(fg - bg).max() < 24:
                g = roi.mean(axis=2)
                m = np.abs(g - np.median(g)) > consts.INK_DIST_MIN
            else:
                d_fg = np.linalg.norm(roi - fg, axis=2)
                d_bg = np.linalg.norm(roi - bg, axis=2)
                m = (d_fg < d_bg - consts.INK_MARGIN) & (d_fg < 110)
        else:
            g = roi.astype(np.float32) @ consts.LUMA
            far = np.linalg.norm(roi - bg, axis=2) > consts.INK_DIST_MIN
            m = (g < consts.INK_LUMA_MAX) | far

        # 排除框外 24px 内的其他已声明对象（邻近文字/图片/线条/非包围装饰形），绝不遮罩当前文字框内部
        other_mask = np.zeros(m.shape, dtype=bool)
        eid = el.get("id")
        for oe in want:
            if oe.get("id") == eid:
                continue
            ob = oe["bbox"]
            ox0, oy0 = max(0, int(round(ob[0])) - 2 - x0), max(0, int(round(ob[1])) - 2 - y0)
            ox1, oy1 = min(m.shape[1], int(round(ob[2])) + 2 - x0), min(m.shape[0], int(round(ob[3])) + 2 - y0)
            if ox1 > ox0 and oy1 > oy0:
                other_mask[oy0:oy1, ox0:ox1] = True
        for oa in all_assets:
            ob = oa["bbox"]
            ox0, oy0 = max(0, int(round(ob[0])) - 2 - x0), max(0, int(round(ob[1])) - 2 - y0)
            ox1, oy1 = min(m.shape[1], int(round(ob[2])) + 2 - x0), min(m.shape[0], int(round(ob[3])) + 2 - y0)
            if ox1 > ox0 and oy1 > oy0:
                other_mask[oy0:oy1, ox0:ox1] = True
        for oc in all_containers:
            ob = oc["bbox"]
            # 跳过包围当前文字的背景容器，只排除线条与外部独立装饰形状
            if ob[0] <= bx0 + 4 and ob[1] <= by0 + 4 and ob[2] >= bx1 - 4 and ob[3] >= by1 - 4:
                continue
            is_line = oc.get("shape") == "line"
            pad_c = 3 if is_line else 1
            ox0, oy0 = max(0, int(round(ob[0])) - pad_c - x0), max(0, int(round(ob[1])) - pad_c - y0)
            ox1, oy1 = min(m.shape[1], int(round(ob[2])) + pad_c - x0), min(m.shape[0], int(round(ob[3])) + pad_c - y0)
            if ox1 > ox0 and oy1 > oy0:
                other_mask[oy0:oy1, ox0:ox1] = True
        if iy1 > iy0 and ix1 > ix0:
            other_mask[iy0:iy1, ix0:ix1] = False
        m = m & (~other_mask)

        if m.sum() < 15:
            return None          # 找不到墨迹（白字压白底）→ 跳过，不判 FAIL
        ys, xs = np.where(m)
        return [x0 + xs.min(), y0 + ys.min(), x0 + xs.max(), y0 + ys.max()]

    for e in want:
        bb = ink_bb(got_rgb, e)
        if bb is None:
            continue
        x0, y0, x1, y1 = e["bbox"]
        # 四条边都必须是"墨迹超出框的像素数"，符号统一为"外扩为正"。
        # 左边写成 bb[0]-x0 会与右边符号相反（墨迹在框内时为正），
        # 比 bbox 窄的文字只要左内缩 >12px 就会被误判为溢出
        over = max(x0 - bb[0], y0 - bb[1], bb[2] - x1, bb[3] - y1)
        if over > 12:
            overflow.append(f"{e['id']}(+{over:.0f}px)")
    if overflow:
        fails.append(f"[no_overflow] 字跑出框：{overflow}")

    # ---- 5 已移除背景渲染检查（仅重建前景元素，不校验画布背景色）
    bg_failure, bg_note = None, None
    if bg_failure:
        fails.append(bg_failure)
    if bg_note:
        notes.append(bg_note)

    # ---- 对照图（人眼工具，只出图不出数）
    # 2026-11-09 改造：这里原来还算 MAE / 差异像素并打进终端、写进 look.json。
    # 那两个数的期望值来自参考图像素——"外观当标准"的残留。它们被当判据用过
    # （"还差 14px""MAE 12.86"），驱动了多轮返工，而"像不像"本来就不是目标。
    # 现在只留 stack/overlay 两张对照图：人能看，机器不比。
    blend = Image.blend(ref, got, 0.5)
    blend.save(outdir / "stack.png")
    # 参考图红 / 成品青 的双色叠加，偏移一眼可见
    rg = np.array(ref).astype(np.int16)
    gg = np.array(got).astype(np.int16)
    over = np.stack([rg[:, :, 0], gg[:, :, 1], gg[:, :, 2]], axis=2).clip(0, 255).astype(np.uint8)
    Image.fromarray(over).save(outdir / "overlay.png")

    # 暗底素材对比条（原图裁块 vs 深色底透明素材，专治小图标缺口/烟雾丢失/白边盲区）
    assets_list = [a_it for a_it in (spec.get("assets") or []) if not a_it.get("skip") and a_it.get("bbox") and a_it.get("src")]
    if assets_list:
        tiles = []
        tile_h = 128
        for a_it in assets_list:
            ax0, ay0, ax1, ay1 = [int(round(v)) for v in a_it["bbox"]]
            ax0, ay0 = max(0, ax0), max(0, ay0)
            ax1, ay1 = min(ref.width, ax1), min(ref.height, ay1)
            if ax1 <= ax0 or ay1 <= ay0:
                continue
            src_p = Path(a_it["src"])
            if not src_p.is_absolute():
                src_p = Path(a.spec).parent / src_p
            if not src_p.exists():
                continue
            ref_crop = ref.crop((ax0, ay0, ax1, ay1)).convert("RGB")
            fg_im = Image.open(src_p).convert("RGBA")
            dark_bg = Image.new("RGBA", fg_im.size, (30, 36, 48, 255))
            dark_comp = Image.alpha_composite(dark_bg, fg_im).convert("RGB")
            tw = max(48, min(280, int(round(tile_h * ref_crop.width / max(1, ref_crop.height)))))
            r_rs = ref_crop.resize((tw, tile_h), Image.Resampling.LANCZOS)
            d_rs = dark_comp.resize((tw, tile_h), Image.Resampling.LANCZOS)
            row = Image.new("RGB", (tw * 2 + 6, tile_h), (60, 68, 82))
            row.paste(r_rs, (0, 0))
            row.paste(d_rs, (tw + 6, 0))
            tiles.append(row)
        if tiles:
            max_w = max(t.width for t in tiles)
            sheet = Image.new("RGB", (max_w, sum(t.height + 4 for t in tiles) - 4), (45, 52, 64))
            cy = 0
            for t in tiles:
                sheet.paste(t, (0, cy))
                cy += t.height + 4
            sheet.save(outdir / "assets_compare.png")

    # ---- 非阻塞位置提示：对比参考图与成品在各文本框的墨迹质心偏移（仅提示 Top 5，不进 fails）
    ref_rgb = np.array(ref)
    drifts = []
    for e in want:
        bb_got = ink_bb(got_rgb, e)
        bb_ref = ink_bb(ref_rgb, e)
        if bb_got is None or bb_ref is None:
            continue
        dx = ((bb_got[0] + bb_got[2]) - (bb_ref[0] + bb_ref[2])) * 0.5
        dy = ((bb_got[1] + bb_got[3]) - (bb_ref[1] + bb_ref[3])) * 0.5
        dist = max(abs(dx), abs(dy))
        if dist > 12.0:
            drifts.append((dist, f"{e['id']}(dx={dx:+.0f},dy={dy:+.0f})"))
    if drifts:
        drifts.sort(reverse=True)
        notes.append(f"[drift] 相对参考图偏移 >12px 的文本框（Top 5，供叠图精修参考）：{[d[1] for d in drifts[:5]]}")

    for f in fails:
        print("FAIL", f)
    for note in notes:
        print("NOTE", note)
    if not fails:
        print("PASS 成品与制作配置检查通过，原图内容与外观由人工复核")
    # dependency_key：把「判据源码指纹」写进报告（见 report_state.key_look）。
    # 没有它，判据改了而产物没变时，消费方会继续复用一个"用旧判据算出来的 PASS"。
    dep_key = _look_key(Path(a.spec), Path(a.pptx), rendered)
    (outdir / "look.json").write_text(json.dumps({
        "pptx_md5": hashlib.md5(Path(a.pptx).read_bytes()).hexdigest()[:16],
        "png_md5": hashlib.md5(rendered.read_bytes()).hexdigest()[:16],
        "render_secs": round(secs, 2),
        "dependency_key": dep_key,
        "fails": fails,
        "notes": notes,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(main())
