# -*- coding: utf-8 -*-
"""impose.py — 把"一套的规范"施加到每一页上（**唯一的写入口**）。

为什么要有这个文件：字号和全局件位置以前是"每页照着参考图测出来的"，于是 9 页 57 种字号、
导航条左边缘差 51px。事后修过两次（`typescale.py` / `deckalign --apply`），但那是**修复器**——
新做一页还是会长回原样，而且两套规则并存（一套写死在脚本里，一套在数据里）就是新的坑。

现在规则只有一份：`visual.json` 的 `type.scale`（字号档位）与 `global.nav/footer`（位置）。
本文件负责把它落到每页 spec 上，**幂等**：已经是规范的样子就什么都不改，报告 0 处改动。

三条自我约束（都来自踩过的坑）：
  1. **只改必要的**：字号只在 `|Δ| ≤ max_snap_pt` 时吸附，超了报"离群"让人看，不硬拽。
  2. **只动位置，不动尺寸**：导航条的宽高随标签文字与高亮胶囊变，拉平它只能改字号字距凑字宽。
  3. **改完写回 spec**：不写回的话，闸门看的是旧值、出稿用的是新值——同一条坑这个仓库踩过两次。

用法：
    python scripts/impose.py --deck <整套>/deck.json --visual <整套>/visual.json --root <整套>          # 演练
    python scripts/impose.py ... --write                                                              # 落盘
    python scripts/impose.py ... --check                                                              # 规范符合性（0 改动=PASS）
"""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path

import roles

DEFAULT_CAP_PT = 33.0
DEFAULT_MAX_SNAP = 2.0
DEFAULT_FOOTER_MOVE = 20.0


def load_visual(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def consts(visual: dict) -> dict:
    """从 visual.json 取规则，缺了就报错——默认值是"第二套规则"，宁可缺了停。"""
    t = visual.get("type") or {}
    g = visual.get("global") or {}
    if not t.get("scale"):
        raise ValueError("visual.json 缺 type.scale（字号档位表）：规范必须显式声明，不猜")
    nav_cfg = g.get("nav") or {}
    if visual.get("nav_template") and nav_cfg.get("x0") is None:
        raise ValueError("visual.json 缺 global.nav.x0：已声明 nav_template 时导航条位置必须显式声明，不猜")
    return {
        "scale": [float(s) for s in t["scale"]],
        "cap_pt": float(t.get("cap_pt") or DEFAULT_CAP_PT),
        "max_snap": float(t.get("max_snap_pt") or DEFAULT_MAX_SNAP),
        "nav": nav_cfg,
        "footer": g.get("footer") or {},
        "title": g.get("title") or {},
        "subtitle": g.get("subtitle") or {},
        "font": (g.get("font") or visual.get("font") or "").strip(),
        "nav_template": visual.get("nav_template") or {},
        "shared_objects": visual.get("shared_objects") or [],
    }

DEFAULT_TITLE_IDS = ("title", "main_title", "page_title", "slide_title", "header_title")
DEFAULT_SUBTITLE_IDS = ("subtitle", "subtitle_text", "sub_title", "page_subtitle", "subtitle_pill_text")


def _bbox_map(spec: dict) -> dict:
    out = {}
    for seg in ("containers", "elements"):
        for it in spec.get(seg) or []:
            if it.get("id") and it.get("bbox"):
                out[str(it["id"])] = it
    return out


def _inside(box, outer, pad: float = 2.0) -> bool:
    return (box[0] >= outer[0] - pad and box[1] >= outer[1] - pad
            and box[2] <= outer[2] + pad and box[3] <= outer[3] + pad)


def normalize(spec: dict, decl: dict, c: dict, page_name: str | None = None) -> tuple[dict, list[dict], list[str]]:
    """把一页吸附到规范。返回 (新的 spec, 改动清单, 例外清单)。不改入参。

    改动清单里每条都能反推：`{kind, id, old, new}`。
    """
    out = json.loads(json.dumps(spec, ensure_ascii=False))
    changes, notes = [], []
    els = out.get("elements") or []

    # 预判受专用规范锁定字号的元素集合，避免步骤 ① 吸档后又被 ②b/④ 改回导致幂等死循环
    def _page_in_skip(skip_seq) -> bool:
        if page_name is None or not skip_seq:
            return False
        s = {str(x) for x in skip_seq}
        return page_name in s or page_name.removeprefix("page_") in s

    size_owned_ids: set[str] = set()
    _nt_pre = c.get("nav_template") or {}
    if (_nt_pre.get("item_style") or {}).get("size_pt") is not None and not _page_in_skip(_nt_pre.get("skip_pages")):
        _nt_texts = {str(it.get("text") or "").strip() for it in (_nt_pre.get("items") or []) if it.get("text")}
        for _e in els:
            if str(_e.get("text") or "").strip() in _nt_texts and _e.get("id"):
                size_owned_ids.add(str(_e["id"]))
    # ⓪ 整套字体锁定（global.font）
    if c.get("font") and str(out.get("font") or "").strip() != c["font"]:
        old_f = out.get("font")
        out["font"] = c["font"]
        changes.append({"kind": "font", "id": "_canvas", "old": old_f, "new": c["font"]})

    _gt_pre = c.get("title") or {}
    _title_ids = set(str(x) for x in (_gt_pre.get("ids") or DEFAULT_TITLE_IDS))
    if _gt_pre.get("size_pt") is not None and not _page_in_skip(_gt_pre.get("skip_pages")):
        size_owned_ids.update(_title_ids)
    _gs_pre = c.get("subtitle") or {}
    _subtitle_ids = set(str(x) for x in (_gs_pre.get("ids") or DEFAULT_SUBTITLE_IDS))
    if _gs_pre.get("size_pt") is not None and not _page_in_skip(_gs_pre.get("skip_pages")):
        size_owned_ids.update(_subtitle_ids)
    _gf_pre = c.get("footer") or {}
    if _gf_pre.get("size_pt") is not None:
        size_owned_ids.update(str(x) for x in (decl.get("footer") or []))
    for _sh in (c.get("shared_objects") or []):
        if isinstance(_sh, dict) and not _page_in_skip(_sh.get("skip_pages")):
            if (_sh.get("lock") or {}).get("size_pt") is not None:
                _sids = _sh.get("ids") or ([_sh["id"]] if _sh.get("id") else [])
                size_owned_ids.update(str(x) for x in _sids)

    # ① 字号吸附
    for el in els:
        if str(el.get("id", "")) in size_owned_ids:
            continue
        v = el.get("size_pt")
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            continue                     # token（字符串）由 build 展开，不在这里动
        if float(v) > c["cap_pt"]:
            notes.append(f"{el.get('id')}: {v}pt > {c['cap_pt']:g}pt，标题级不吸")
            continue
        target = min(c["scale"], key=lambda s: (abs(s - float(v)), s))
        if target == float(v):
            continue
        if abs(target - float(v)) > c["max_snap"]:
            notes.append(f"{el.get('id')}: {v}pt 最近档 {target:g} 差 {abs(target-float(v)):.1f}pt > "
                         f"{c['max_snap']:g}，不吸")
            continue
        el["size_pt"] = float(target)
        changes.append({"kind": "size", "id": el.get("id"), "old": float(v), "new": float(target)})

    bb = _bbox_map(out)

    # ② 导航条整组平移（位置只认 x0/y0；宽高由内容决定，见文件头）
    nav_ids = [i for i in (decl.get("nav") or []) if i in bb]
    if nav_ids and c["nav"].get("x0") is not None and c["nav"].get("y0") is not None:
        nav = [float(x) for x in bb[nav_ids[0]]["bbox"]]
        dx = round(float(c["nav"]["x0"]) - nav[0], 1)
        dy = round(float(c["nav"]["y0"]) - nav[1], 1)
        if dx or dy:
            group = list(nav_ids)
            for part in ("nav_pill", "div"):
                for i in (decl.get(part) or []):
                    if i not in bb or i in group:
                        continue
                    if part == "div":
                        db = [float(x) for x in bb[i]["bbox"]]
                        if abs(db[2] - db[0]) > 2.0 or not _inside(db, nav, pad=4.0):
                            continue
                    group.append(i)
            for i, it in bb.items():
                if i in group:
                    continue
                if _inside([float(x) for x in it["bbox"]], nav):
                    group.append(i)          # 条里的标签：不跟着走就会跑出去
            for i in group:
                it = bb[i]
                old = [float(x) for x in it["bbox"]]
                it["bbox"] = [round(old[0] + dx, 1), round(old[1] + dy, 1),
                              round(old[2] + dx, 1), round(old[3] + dy, 1)]
                changes.append({"kind": "nav", "id": i, "old": old, "new": it["bbox"]})

    # ②b 锁定 nav_template 外框、胶囊、分隔线与导航文字坐标（防跨页抖动与横向漂移）
    nt = c.get("nav_template") or {}
    bar_box = nt.get("bar_bbox") or ((nt.get("nav_bar") or {}).get("bbox") if isinstance(nt.get("nav_bar"), dict) else None)
    if nav_ids and isinstance(bar_box, list) and len(bar_box) == 4:
        nav_it = bb[nav_ids[0]]
        old = [float(x) for x in nav_it["bbox"]]
        target_nav = [round(float(bar_box[0]), 1), round(float(bar_box[1]), 1),
                      round(float(bar_box[2]), 1), round(float(bar_box[3]), 1)]
        if old != target_nav:
            nav_it["bbox"] = target_nav
            changes.append({"kind": "nav_lock", "id": nav_ids[0], "old": old, "new": target_nav})

        # 若声明了 items，按文字内容锁定各导航标签横纵坐标，并联动锁定激活胶囊 nav_pill 的全框
        def _is_light_hex(hx: object) -> bool:
            s = str(hx or "").strip().lstrip("#")
            if len(s) != 6:
                return False
            try:
                r, g, b = int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
                return (0.299 * r + 0.587 * g + 0.114 * b) >= 210.0
            except ValueError:
                return False

        nt_items = nt.get("items") or []
        item_by_text = {str(it.get("text", "")).strip(): it for it in nt_items if it.get("text") and it.get("bbox")}
        active_pill_box = None
        matched_nav_els = []
        if item_by_text:
            for el in els:
                eb = el.get("bbox")
                if not eb or len(eb) != 4:
                    continue
                if _inside([float(x) for x in eb], target_nav, pad=20.0):
                    txt = str(el.get("text", "")).strip()
                    tmpl = item_by_text.get(txt)
                    if tmpl:
                        eold = [float(x) for x in eb]
                        is_act_item = _is_light_hex(el.get("color")) and bool(nt.get("item_style")) and bool(tmpl.get("pill_bbox"))
                        enew = [round(float(x), 1) for x in (tmpl["pill_bbox"] if is_act_item else tmpl["bbox"])]
                        if eold != enew:
                            el["bbox"] = enew
                            changes.append({"kind": "nav_item_lock", "id": el.get("id"), "old": eold, "new": enew})
                        matched_nav_els.append((el, tmpl))
                        if _is_light_hex(el.get("color")) and tmpl.get("pill_bbox"):
                            active_pill_box = [round(float(x), 1) for x in tmpl["pill_bbox"]]
            if active_pill_box is None and matched_nav_els:
                cur_pids = [pid for pid in (decl.get("nav_pill") or []) if pid in bb]
                if cur_pids:
                    pb = [float(x) for x in bb[cur_pids[0]]["bbox"]]
                    best_ov = 0.0
                    for el, tmpl in matched_nav_els:
                        if not tmpl.get("pill_bbox"):
                            continue
                        eb = [float(x) for x in el["bbox"]]
                        ov = max(0.0, min(eb[2], pb[2]) - max(eb[0], pb[0]))
                        if ov > best_ov:
                            best_ov = ov
                            active_pill_box = [round(float(x), 1) for x in tmpl["pill_bbox"]]

        # 锁定 nav_bar 样式（capsule/radius_px/fill/gradient/line）
        bar_style = nt.get("bar_style") or {}
        if bar_style:
            for sk, sv in bar_style.items():
                if sv is None:
                    if sk in nav_it:
                        old_sv = nav_it.pop(sk)
                        changes.append({"kind": "nav_style", "id": nav_ids[0], "old": old_sv, "new": None})
                elif nav_it.get(sk) != sv:
                    old_sv = nav_it.get(sk)
                    nav_it[sk] = copy.deepcopy(sv) if isinstance(sv, (dict, list)) else sv
                    changes.append({"kind": "nav_style", "id": nav_ids[0], "old": old_sv, "new": sv})
            if bar_style.get("capsule") is True and "radius_px" in nav_it:
                old_sv = nav_it.pop("radius_px", None)
                changes.append({"kind": "nav_style", "id": nav_ids[0], "old": old_sv, "new": None})
            if "fill" in bar_style and "gradient" in nav_it and "gradient" not in bar_style:
                old_sv = nav_it.pop("gradient", None)
                changes.append({"kind": "nav_style", "id": nav_ids[0], "old": old_sv, "new": None})
            if "gradient" in bar_style and "fill" in nav_it and "fill" not in bar_style:
                old_sv = nav_it.pop("fill", None)
                changes.append({"kind": "nav_style", "id": nav_ids[0], "old": old_sv, "new": None})

        pill_style = nt.get("pill_style") or {}
        for pid in (decl.get("nav_pill") or []):
            if pid in bb:
                pit = bb[pid]
                pold = [float(x) for x in pit["bbox"]]
                if active_pill_box and len(active_pill_box) == 4:
                    pnew = active_pill_box
                elif nt.get("pill_y0") is not None and nt.get("pill_y1") is not None:
                    pnew = [pold[0], round(float(nt["pill_y0"]), 1), pold[2], round(float(nt["pill_y1"]), 1)]
                else:
                    pnew = pold
                if pold != pnew:
                    pit["bbox"] = pnew
                    changes.append({"kind": "pill_lock", "id": pid, "old": pold, "new": pnew})
                for sk, sv in pill_style.items():
                    if sv is None:
                        if sk in pit:
                            old_sv = pit.pop(sk)
                            changes.append({"kind": "pill_style", "id": pid, "old": old_sv, "new": None})
                    elif pit.get(sk) != sv:
                        old_sv = pit.get(sk)
                        pit[sk] = copy.deepcopy(sv) if isinstance(sv, (dict, list)) else sv
                        changes.append({"kind": "pill_style", "id": pid, "old": old_sv, "new": sv})
                if pill_style.get("capsule") is True and "radius_px" in pit:
                    old_sv = pit.pop("radius_px", None)
                    changes.append({"kind": "pill_style", "id": pid, "old": old_sv, "new": None})
                if "fill" in pill_style and "gradient" in pit and "gradient" not in pill_style:
                    old_sv = pit.pop("gradient", None)
                    changes.append({"kind": "pill_style", "id": pid, "old": old_sv, "new": None})
                if "gradient" in pill_style and "fill" in pit and "fill" not in pill_style:
                    old_sv = pit.pop("fill", None)
                    changes.append({"kind": "pill_style", "id": pid, "old": old_sv, "new": None})

        item_style = nt.get("item_style") or {}
        if item_style and matched_nav_els:
            for el, tmpl in matched_nav_els:
                is_act = _is_light_hex(el.get("color")) or (
                    active_pill_box is not None and tmpl.get("pill_bbox") == active_pill_box
                )
                for attr in ("size_pt", "align", "valign", "weight"):
                    if attr in item_style and el.get(attr) != item_style[attr]:
                        old_a = el.get(attr)
                        el[attr] = item_style[attr]
                        changes.append({"kind": f"nav_item_{attr}", "id": el.get("id"), "old": old_a, "new": el[attr]})
                if is_act and item_style.get("active_weight") and el.get("weight") != item_style["active_weight"]:
                    old_w = el.get("weight")
                    el["weight"] = item_style["active_weight"]
                    changes.append({"kind": "nav_item_weight", "id": el.get("id"), "old": old_w, "new": el["weight"]})
                elif not is_act and item_style.get("inactive_weight") and el.get("weight") != item_style["inactive_weight"]:
                    old_w = el.get("weight")
                    el["weight"] = item_style["inactive_weight"]
                    changes.append({"kind": "nav_item_weight", "id": el.get("id"), "old": old_w, "new": el["weight"]})
                if is_act and active_pill_box is not None:
                    eb = [float(x) for x in el["bbox"]]
                    if eb != active_pill_box:
                        el["bbox"] = list(active_pill_box)
                        changes.append({"kind": "nav_active_center", "id": el.get("id"), "old": eb, "new": active_pill_box})
                    if item_style.get("active_color") and str(el.get("color", "")).upper() != str(item_style["active_color"]).upper():
                        old_c = el.get("color")
                        el["color"] = item_style["active_color"]
                        changes.append({"kind": "nav_item_color", "id": el.get("id"), "old": old_c, "new": el["color"]})
                elif not is_act and item_style.get("inactive_color"):
                    if str(el.get("color", "")).upper() != str(item_style["inactive_color"]).upper():
                        old_c = el.get("color")
                        el["color"] = item_style["inactive_color"]
                        changes.append({"kind": "nav_item_color", "id": el.get("id"), "old": old_c, "new": el["color"]})

        bar_h = float(bar_box[3]) - float(bar_box[1])
        div_pad = min(18.0, max(2.0, bar_h * 0.22))
        div_y0 = round(float(nt["div_y0"]) if nt.get("div_y0") is not None else float(bar_box[1]) + div_pad, 1)
        div_y1 = round(float(nt["div_y1"]) if nt.get("div_y1") is not None else float(bar_box[3]) - div_pad, 1)
        div_by_id = {str(d.get("id")): d for d in (nt.get("dividers") or []) if d.get("id")}
        for did in (decl.get("div") or []):
            if did in bb:
                dit = bb[did]
                dold = [float(x) for x in dit["bbox"]]
                dtmpl = div_by_id.get(did)
                if dtmpl and dtmpl.get("x") is not None:
                    dx_val = round(float(dtmpl["x"]), 1)
                    dy0 = round(float(dtmpl.get("y1", div_y0)), 1)
                    dy1 = round(float(dtmpl.get("y2", div_y1)), 1)
                    dnew = [dx_val, dy0, dx_val, dy1]
                else:
                    is_vertical = abs(dold[2] - dold[0]) <= 2.0
                    in_nav = _inside([float(x) for x in dold], [float(x) for x in bar_box], pad=4.0)
                    if not (is_vertical and in_nav):
                        notes.append(f"{did}: div 仅锁定导航栏内竖线，已跳过 {dold}")
                        continue
                    dnew = [dold[0], div_y0, dold[2], div_y1]
                if dold != dnew:
                    dit["bbox"] = dnew
                    changes.append({"kind": "div_lock", "id": did, "old": dold, "new": dnew})

    # ③ 页脚：只动 y；若 visual.json 声明 footer.force=true 则强制对齐
    footer = [i for i in (decl.get("footer") or []) if i in bb]
    fy = (c["footer"] or {}).get("y0")
    if footer and fy is not None:
        cur = float(bb[footer[0]]["bbox"][1])
        dy = round(float(fy) - cur, 1)
        lim = float((c["footer"] or {}).get("max_move_px") or DEFAULT_FOOTER_MOVE)
        force_footer = bool((c["footer"] or {}).get("force"))
        if dy and (force_footer or abs(dy) <= lim):
            for i in footer:
                it = bb[i]
                old = [float(x) for x in it["bbox"]]
                it["bbox"] = [old[0], round(old[1] + dy, 1), old[2], round(old[3] + dy, 1)]
                changes.append({"kind": "footer", "id": i, "old": old, "new": it["bbox"]})
        elif dy:
            notes.append(f"页脚 y={round(cur,1)} → 规范 {fy} 需移动 {dy}pt > {lim:g}，"
                         f"不硬动（这一页页脚本来就靠上，需人判断）")
    gf = c.get("footer") or {}
    if footer and any(gf.get(k) is not None for k in ("size_pt", "color", "weight", "align")):
        for fid in footer:
            fit = bb[fid]
            if gf.get("size_pt") is not None and float(fit.get("size_pt") or 0) != float(gf["size_pt"]):
                old_v = fit.get("size_pt")
                fit["size_pt"] = float(gf["size_pt"])
                changes.append({"kind": "footer_size", "id": fid, "old": old_v, "new": fit["size_pt"]})
            if gf.get("color") and str(fit.get("color", "")).upper() != str(gf["color"]).upper():
                old_c = fit.get("color")
                fit["color"] = str(gf["color"])
                changes.append({"kind": "footer_color", "id": fid, "old": old_c, "new": fit["color"]})
            for attr in ("weight", "align"):
                if gf.get(attr) and fit.get(attr) != gf[attr]:
                    old_a = fit.get(attr)
                    fit[attr] = gf[attr]
                    changes.append({"kind": f"footer_{attr}", "id": fid, "old": old_a, "new": fit[attr]})

    # ④ 内页主标题与副标题（仅当 visual.json 显式声明 global.title / global.subtitle 时执行，跳过 skip_pages）
    gt = c.get("title") or {}
    if gt and not _page_in_skip(gt.get("skip_pages")):
        for el in els:
            if str(el.get("id", "")) in _title_ids:
                if gt.get("size_pt") is not None and float(el.get("size_pt") or 0) != float(gt["size_pt"]):
                    old_v = el.get("size_pt")
                    el["size_pt"] = float(gt["size_pt"])
                    changes.append({"kind": "title_size", "id": el["id"], "old": old_v, "new": el["size_pt"]})
                if gt.get("color") and str(el.get("color", "")).upper() != str(gt["color"]).upper():
                    old_c = el.get("color")
                    el["color"] = str(gt["color"])
                    changes.append({"kind": "title_color", "id": el["id"], "old": old_c, "new": el["color"]})
                if gt.get("bbox") and isinstance(gt["bbox"], list) and len(gt["bbox"]) == 4:
                    old_b = [float(x) for x in el["bbox"]]
                    new_b = [round(float(x), 1) for x in gt["bbox"]]
                    if old_b != new_b:
                        el["bbox"] = new_b
                        changes.append({"kind": "title_bbox", "id": el["id"], "old": old_b, "new": new_b})
                elif gt.get("y0") is not None:
                    old_b = [float(x) for x in el["bbox"]]
                    dy_t = round(float(gt["y0"]) - old_b[1], 1)
                    if dy_t:
                        el["bbox"] = [old_b[0], round(old_b[1] + dy_t, 1), old_b[2], round(old_b[3] + dy_t, 1)]
                        changes.append({"kind": "title_y0", "id": el["id"], "old": old_b, "new": el["bbox"]})
                for attr in ("weight", "align", "valign"):
                    if gt.get(attr) and el.get(attr) != gt[attr]:
                        old_a = el.get(attr)
                        el[attr] = gt[attr]
                        changes.append({"kind": f"title_{attr}", "id": el["id"], "old": old_a, "new": el[attr]})

    gs = c.get("subtitle") or {}
    if gs and not _page_in_skip(gs.get("skip_pages")):
        for el in els:
            if str(el.get("id", "")) in _subtitle_ids:
                if gs.get("size_pt") is not None and float(el.get("size_pt") or 0) != float(gs["size_pt"]):
                    old_v = el.get("size_pt")
                    el["size_pt"] = float(gs["size_pt"])
                    changes.append({"kind": "subtitle_size", "id": el["id"], "old": old_v, "new": el["size_pt"]})
                if gs.get("color") and str(el.get("color", "")).upper() != str(gs["color"]).upper():
                    old_c = el.get("color")
                    el["color"] = str(gs["color"])
                    changes.append({"kind": "subtitle_color", "id": el["id"], "old": old_c, "new": el["color"]})
                if gs.get("bbox") and isinstance(gs["bbox"], list) and len(gs["bbox"]) == 4:
                    old_b = [float(x) for x in el["bbox"]]
                    new_b = [round(float(x), 1) for x in gs["bbox"]]
                    if old_b != new_b:
                        el["bbox"] = new_b
                        changes.append({"kind": "subtitle_bbox", "id": el["id"], "old": old_b, "new": new_b})
                elif gs.get("y0") is not None:
                    old_b = [float(x) for x in el["bbox"]]
                    dy_s = round(float(gs["y0"]) - old_b[1], 1)
                    if dy_s:
                        el["bbox"] = [old_b[0], round(old_b[1] + dy_s, 1), old_b[2], round(old_b[3] + dy_s, 1)]
                        changes.append({"kind": "subtitle_y0", "id": el["id"], "old": old_b, "new": el["bbox"]})
                for attr in ("weight", "align", "valign"):
                    if gs.get(attr) and el.get(attr) != gs[attr]:
                        old_a = el.get(attr)
                        el[attr] = gs[attr]
                        changes.append({"kind": f"subtitle_{attr}", "id": el["id"], "old": old_a, "new": el[attr]})

    # ⑤ 公共母版对象锁定（可选 visual.json shared_objects：跨页统一页眉/Logo/摘要卡/底栏等坐标、色值或共享素材）
    for sh in (c.get("shared_objects") or []):
        if not isinstance(sh, dict) or _page_in_skip(sh.get("skip_pages")):
            continue
        sec = str(sh.get("section") or "").strip()
        if sec not in ("containers", "assets", "elements"):
            continue
        want_ids = {str(x) for x in (sh.get("ids") or ([sh["id"]] if sh.get("id") else []))}
        lock = sh.get("lock") or {}
        if not want_ids or not lock:
            continue
        for item in (out.get(sec) or []):
            if not isinstance(item, dict) or str(item.get("id", "")) not in want_ids:
                continue
            for lk, lv in lock.items():
                if lv is None:
                    if lk in item:
                        old_v = item.pop(lk)
                        changes.append({"kind": f"shared_{lk}", "id": item["id"], "old": old_v, "new": None})
                else:
                    target_v = [round(float(x), 1) for x in lv] if lk == "bbox" and isinstance(lv, list) and len(lv) == 4 else copy.deepcopy(lv)
                    cur_v = [round(float(x), 1) for x in item[lk]] if lk == "bbox" and isinstance(item.get(lk), list) and len(item.get(lk)) == 4 else item.get(lk)
                    if isinstance(target_v, str) and isinstance(cur_v, str) and lk in ("color", "fill"):
                        if cur_v.upper() == target_v.upper():
                            continue
                    elif cur_v == target_v:
                        continue
                    item[lk] = target_v
                    changes.append({"kind": f"shared_{lk}", "id": item["id"], "old": cur_v, "new": target_v})

    return out, changes, notes


def apply_page(page_dir: Path, decl: dict, c: dict) -> tuple[list, list]:
    """读 spec → 归一到规范 → 有改动就写回。**这是全库唯一写 spec 的地方**。

    放在这里而不是 cycle 里：写入口只有一个，才谈得上"一套规则"。
    """
    sp = Path(page_dir) / "spec.json"
    spec = json.loads(sp.read_text(encoding="utf-8"))
    new, changes, notes = normalize(spec, decl, c, page_name=Path(page_dir).name)
    if changes:
        sp.write_text(json.dumps(new, ensure_ascii=False, indent=1), encoding="utf-8")
    return changes, notes


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--deck", required=True)
    ap.add_argument("--visual", required=True)
    ap.add_argument("--root", required=True)
    ap.add_argument("--page", default=None, help="只处理一页（给 cycle 用）")
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--check", action="store_true", help="有改动即 rc=1（规范符合性）")
    args = ap.parse_args()

    deck = roles.load_deck(Path(args.deck))
    c = consts(load_visual(Path(args.visual)))
    root = Path(args.root)
    pages = [args.page] if args.page else deck["pages"]

    total = 0
    for page in pages:
        sp = root / page / "spec.json"
        if not sp.exists():
            print(f"  ! {page}: 缺 spec.json")
            continue
        spec = json.loads(sp.read_text(encoding="utf-8"))
        decl = roles.infer_page_roles(roles.spec_ids(spec), (deck.get("roles") or {}).get(page) or {})
        new, changes, notes = normalize(spec, decl, c, page_name=page)
        total += len(changes)
        head = f"{page[:26]:28s} 改动 {len(changes):3d}"
        if notes:
            head += f"，例外 {len(notes)}"
        print(head)
        for ch in changes[:6]:
            print(f"    {ch['kind']:6s} {ch['id']:10s} {ch['old']} → {ch['new']}")
        if len(changes) > 6:
            print(f"    … 另 {len(changes)-6} 处")
        for nt in notes[:3]:
            print(f"    例外 {nt}")
        if args.write and changes:
            sp.write_text(json.dumps(new, ensure_ascii=False, indent=1), encoding="utf-8")

    verb = "已写入" if args.write else "演练（未写）"
    print(f"\n{verb}：共 {total} 处" + ("；全部符合规范" if total == 0 else ""))
    if args.check:
        return 0 if total == 0 else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
