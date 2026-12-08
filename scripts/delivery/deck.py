# -*- coding: utf-8 -*-
"""deck.py — 多页：把 N 页合成一份 pptx。

为什么不用 PowerPoint 的 `Slides.InsertFromFile`（2.6.0 踩过）：
它**不搬幻灯片背景**，合并后每页底色变白（同页实测 MAE 5.9）。补救得逐页重设背景，
而重设就要知道每页的 spec——那还不如一开始就在 python-pptx 里搬。

**唯一正式入口**：

  正式合并  `--root <整套> --out <目标.pptx>`
            只读**本轮验过的单页 out.pptx**，不重新 build，已移除 `--draft` 与 `--pages` 绕过路线。
            页数与顺序来自 `<整套>/deck.json` 的 `pages`（不是目录名排序）。
            每页先过身份闸：delivery 模式、非分段、verdict.deliverable=ready、
            成品摘要与结论一致、当前输入摘要与结论一致。任一不满足就**点名拒绝**，
            不自动退回重建（"自动重建"会让一份过期报告看起来像刚验过）。

背景一律整段搬 `p:bg`（纯色/渐变/图片填充都在里面）。旧实现只按 spec 重设纯色，
渐变页合成后会变白——那是**静默降级**，比报错危险。

用法：
  python deck.py --root <整套目录> --out deck.pptx
"""
from __future__ import annotations

import argparse
import copy
import io
import json
import os
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # scripts/，取 specmerge
import specmerge
import python_child
import report_state as rs
import impose
import roles

from pptx import Presentation
from pptx.oxml.ns import qn

SKILL = Path(__file__).resolve().parent.parent.parent

R_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def _spec_of(page: Path) -> Path:
    c = page / "spec.json"
    if c.exists():
        return c
    raise SystemExit(f"REFUSED: {page} 下没有 spec.json")


def _read_json(p: Path):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:                     # noqa: BLE001——坏文件按"缺"处理，由调用方点名
        return None


# ---------------------------------------------------------------- 身份闸（正式入口）
def _verify_page(page: Path) -> tuple[Path | None, str]:
    """这一页能不能进正式合并。返回 (成品路径, "") 或 (None, 不能并入的原因)。

    判据全部来自盘上报告，不重算判据本身——重算一遍等于把 cycle 的判断复制成第二份实现
    （本库最大的事故来源）。这里只回答一个问题：**这些结论还属于当前这份成品与这版输入吗**。
    """
    check = page / "_check"
    cyc = _read_json(check / "cycle.json")
    if not cyc:
        return None, "缺 _check/cycle.json（这页没跑过 cycle）"
    if cyc.get("partial"):
        return None, "只有分段结论（cycle.json partial=true，未写交付结论）"
    if str(cyc.get("mode")) != "delivery":
        return None, f"最近一次是 {cyc.get('mode')} 模式；正式合并只认 delivery 整跑"
    if str(cyc.get("state")) != "ready":
        return None, f"cycle 状态 {cyc.get('state')}（不是 ready）"

    vdoc = _read_json(check / "verdict.json")
    if not vdoc:
        return None, "缺 _check/verdict.json（分段跑会把它改名成 verdict.stale.json）"
    if str(vdoc.get("mode")) == "preview":
        return None, "verdict 是 preview 快照，不参与交付裁决"
    dv = str(vdoc.get("deliverable") or "")
    if dv != "ready":
        why = "; ".join(str(w) for w in (vdoc.get("deliverable_why") or []))
        return None, f"交付结论 {dv or '(缺)'}" + (f"：{why}" if why else "")

    out = page / "out.pptx"
    if not out.exists():
        return None, "缺 out.pptx"
    cur = rs.file_digest(out)
    rec = str(cyc.get("out_md5") or "")
    if not rec or not cur or str(cur)[:16] != rec[:16]:
        return None, (f"成品摘要 {str(cur)[:16]} 与结论记录的 {rec[:16] or '(缺)'} 不一致"
                      f"（成品被改过，或这份结论不是对它出的）")

    try:
        spec_p = _spec_of(page)
        cur_in = rs.page_inputs_digest(page, spec_p)
    except SystemExit as exc:
        return None, str(exc)
    rec_in = str(cyc.get("inputs_md5") or "")
    if not rec_in:
        return None, "结论里没有输入摘要（旧版 cycle.json）→ 重跑该页"
    if cur_in != rec_in:
        return None, "输入已变化（源图/spec/素材/项目规范）→ 结论属于旧输入，重跑该页"
    return out, ""


# ---------------------------------------------------------------- 背景与形状
def _next_partname(pkg, tmpl: str) -> "PackURI":
    from pptx.opc.packuri import PackURI
    existing = {str(p.partname) for p in pkg.iter_parts()}
    idx = 1
    while tmpl.format(idx) in existing:
        idx += 1
    return PackURI(tmpl.format(idx))


def _clone_chart_part(src_chart_part, dst_slide):
    """深拷贝 ChartPart 及其内嵌 Excel/样式部件到目标包，返回新部件。"""
    from lxml import etree
    from pptx.opc.package import Part
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    pkg = dst_slide.part.package
    new_chart_uri = _next_partname(pkg, "/ppt/charts/chart{}.xml")
    chart_xml = etree.fromstring(src_chart_part.blob)
    new_chart_part = Part(new_chart_uri, src_chart_part.content_type, pkg, blob=src_chart_part.blob)
    rid_map: dict[str, str] = {}
    for r_id, rel in src_chart_part.rels.items():
        if rel.is_external:
            new_r = new_chart_part.relate_to(rel.target_ref, rel.reltype, is_external=True)
            rid_map[r_id] = new_r
            continue
        sub = rel.target_part
        if rel.reltype == RT.PACKAGE or str(sub.partname).endswith(".xlsx"):
            sub_uri = _next_partname(pkg, "/ppt/embeddings/Microsoft_Excel_Worksheet{}.xlsx")
        elif "chartStyle" in str(sub.partname):
            sub_uri = _next_partname(pkg, "/ppt/charts/style{}.xml")
        elif "chartColorStyle" in str(sub.partname) or "colors" in str(sub.partname):
            sub_uri = _next_partname(pkg, "/ppt/charts/colors{}.xml")
        else:
            ext = Path(str(sub.partname)).suffix or ".bin"
            sub_uri = _next_partname(pkg, f"/ppt/charts/sub{{}}{ext}")
        new_sub = Part(sub_uri, sub.content_type, pkg, blob=sub.blob)
        new_r = new_chart_part.relate_to(new_sub, rel.reltype)
        rid_map[r_id] = new_r
    if rid_map:
        for nd in chart_xml.iter():
            for ak, av in list(nd.attrib.items()):
                if ak.startswith(R_NS) and av in rid_map:
                    nd.set(ak, rid_map[av])
        new_chart_part._blob = etree.tostring(chart_xml, xml_declaration=True, encoding="UTF-8", standalone=True)
    return new_chart_part


def _remap_rels(root_el, src_slide, dst_slide, page_name: str = "") -> None:
    """重映射克隆 XML 树中的图片、原生图表与外部超链接关系，按 (id(node), attr) 精确校验不撞号。"""
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    migrated: set[tuple[int, str]] = set()
    for node in root_el.iter():
        if node.tag.endswith("}blip"):
            attr = R_NS + "embed"
            rid = node.get(attr)
            if rid:
                try:
                    part = src_slide.part.related_part(rid)
                except KeyError:
                    raise SystemExit(f"REFUSED: {page_name} 的图片关系 {rid} 在源包里找不到——"
                                     f"这一页的单页 pptx 不完整，重跑该页")
                _, new_rid = dst_slide.part.get_or_add_image_part(io.BytesIO(part.blob))
                node.set(attr, new_rid)
                migrated.add((node, attr))
        elif node.tag.endswith("}chart"):
            attr = R_NS + "id"
            rid = node.get(attr)
            if rid:
                try:
                    src_chart = src_slide.part.related_part(rid)
                except KeyError:
                    raise SystemExit(f"REFUSED: {page_name} 的图表关系 {rid} 在源包里找不到——"
                                     f"这一页的单页 pptx 不完整，重跑该页")
                new_chart = _clone_chart_part(src_chart, dst_slide)
                new_rid = dst_slide.part.relate_to(new_chart, RT.CHART)
                node.set(attr, new_rid)
                migrated.add((node, attr))
        elif node.tag.endswith("}hlinkClick"):
            attr = R_NS + "id"
            rid = node.get(attr)
            if rid and rid in src_slide.part.rels:
                rel = src_slide.part.rels[rid]
                if rel.is_external:
                    new_rid = dst_slide.part.relate_to(rel.target_ref, RT.HYPERLINK, is_external=True)
                    node.set(attr, new_rid)
                    migrated.add((node, attr))
    for node in root_el.iter():
        for k, v in node.attrib.items():
            if k.startswith(R_NS) and (node, k) not in migrated:
                raise SystemExit(
                    f"REFUSED: {page_name} 里有本合并器搬不了的关系"
                    f"（<{node.tag.split('}')[-1]} {k.split('}')[-1]}={v}>）——"
                    f"内部跳转/未知关系暂不支持整树搬；请检查该对象")


def _copy_bg(src_slide, dst_slide, page_name: str = "") -> str:
    """整段搬 `p:bg`（纯色/渐变/图片填充都在里面），同步重映射图片关系。返回 none/copied。"""
    s_csld = src_slide._element.find(qn("p:cSld"))
    s_bg = s_csld.find(qn("p:bg")) if s_csld is not None else None
    d_csld = dst_slide._element.find(qn("p:cSld"))
    old = d_csld.find(qn("p:bg"))
    if old is not None:
        d_csld.remove(old)
    if s_bg is None:
        return "none"
    new_bg = copy.deepcopy(s_bg)
    _remap_rels(new_bg, src_slide, dst_slide, page_name)
    d_csld.insert(0, new_bg)     # p:bg 必须是 cSld 的第一个子元素
    return "copied"


def _copy_shapes(src_slide, dst_slide, page_name: str = "") -> int:
    """把源页的形状整树搬过来；图片按字节重建部件，重排 cNvPr@id 防冲突。"""
    src_tree = src_slide.shapes._spTree
    dst_tree = dst_slide.shapes._spTree
    existing_ids = []
    for node in dst_tree.iter():
        if node.tag.endswith("}cNvPr") and node.get("id", "").isdigit():
            existing_ids.append(int(node.get("id")))
    next_id = max(existing_ids, default=1) + 1
    n = 0
    for el in list(src_tree):
        tag = el.tag.split("}")[-1]
        if tag in ("nvGrpSpPr", "grpSpPr"):     # 形状树的根属性，目标页已有
            continue
        new_el = copy.deepcopy(el)
        _remap_rels(new_el, src_slide, dst_slide, page_name)
        for node in new_el.iter():
            if node.tag.endswith("}cNvPr") and node.get("id") is not None:
                node.set("id", str(next_id))
                next_id += 1
        dst_tree.append(new_el)
        n += 1
    return n


# ---------------------------------------------------------------- 页清单
def _pages_from_deck(root: Path) -> list[Path]:
    """正式入口的唯一页序来源：`<root>/deck.json` 的 pages。

    目录名排序看着"自然"，但 `P01, P10, P02` 会被排成 `P01, P02, P10`——
    顺序错了没人报错，翻页时才发现。声明式页序把这件事变成可校验的。
    """
    dj = root / "deck.json"
    if not dj.exists():
        raise SystemExit(f"REFUSED: 正式合并要 {dj}（页数与页序的唯一来源，不按目录名排序）")
    deck = _read_json(dj)
    if not deck or not isinstance(deck.get("pages"), list) or not deck["pages"]:
        raise SystemExit(f"REFUSED: {dj} 里的 pages 缺失或为空")
    names = [str(x) for x in deck["pages"]]
    dup = [n for n, c in Counter(names).items() if c > 1]
    if dup:
        raise SystemExit(f"REFUSED: deck.json 的 pages 有重复页：{', '.join(dup)}"
                         f"——一页只能出现一次，否则成品里会有两张同名幻灯片")

    pages, bad = [], []
    for n in names:
        p = root / n
        if not p.is_dir():
            bad.append(f"{n}（目录不存在）")
            continue
        try:
            _spec_of(p)
        except SystemExit:
            bad.append(f"{n}（缺 spec.json）")
            continue
        pages.append(p)
    if bad:
        raise SystemExit("REFUSED: 正式合并缺页/缺 spec：\n  " + "\n  ".join(bad))
    return pages


# ---------------------------------------------------------------- 合并
def _assemble(entries: list[tuple[str, Path]], out_path: Path) -> int:
    """entries = [(页名, 单页 pptx 路径)]，按给定顺序合并。

    先写临时文件，成功后再发布到目标路径：失败时**已存在的正式文件不能被半成品覆盖**。
    """
    first = Presentation(str(entries[0][1]))
    deck = Presentation()
    deck.slide_width, deck.slide_height = first.slide_width, first.slide_height
    total = 0
    for name, path in entries:
        src = Presentation(str(path))
        if [src.slide_width, src.slide_height] != [deck.slide_width, deck.slide_height]:
            raise SystemExit(
                f"REFUSED: {name} 的画布 {src.slide_width}x{src.slide_height} 与其他页"
                f" {deck.slide_width}x{deck.slide_height} 不一致——整套必须同一画布")
        if len(src.slides) != 1:
            raise SystemExit(f"REFUSED: {name} 含 {len(src.slides)} 页（单页文件必须恰有 1 页）")
        src_slide = src.slides[0]
        dst_slide = deck.slides.add_slide(deck.slide_layouts[6])
        how = _copy_bg(src_slide, dst_slide, name)
        n = _copy_shapes(src_slide, dst_slide, name)
        total += n
        print(f"  + {name}: {n} 个形状，背景 {how if how != 'none' else '未声明'}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="deck.", suffix=".pptx", dir=str(out_path.parent))
    os.close(fd)
    try:
        deck.save(tmp)
        # 结构自检：合并件必须能被重新打开、页数对得上
        chk = Presentation(tmp)
        if len(chk.slides) != len(entries):
            raise SystemExit(f"REFUSED: 合并后页数 {len(chk.slides)} ≠ 期望 {len(entries)}")
        os.replace(tmp, out_path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    print(f"saved {out_path}  slides={len(deck.slides)}  shapes={total}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True, help="整套目录：正式入口按 deck.json 的 pages 取页")
    ap.add_argument("--out", required=True)
    ap.add_argument("--strict", action="store_true", help="跨页视觉一致性告警（字体/导航/主标题/页脚漂移）升级为拒绝合并")
    a = ap.parse_args()

    pages = _pages_from_deck(Path(a.root))
    if not pages:
        raise SystemExit("REFUSED: 没有找到任何页面")
    out_path = Path(a.out)

    entries: list[tuple[str, Path]] = []
    print(f"正式合并：校验 {len(pages)} 页的交付结论")
    bad = []
    deck_json_p = Path(a.root) / "deck.json"
    deck_meta = _read_json(deck_json_p) or {}
    vis_rel = deck_meta.get("visual") or "visual.json"
    vis_p = Path(a.root) / str(vis_rel)
    imp_consts = None
    if vis_p.exists():
        try:
            imp_consts = impose.consts(impose.load_visual(vis_p))
        except Exception as exc:
            raise SystemExit(f"REFUSED: visual.json 校验失败：{exc}")

    for page in pages:
        pptx, why = _verify_page(page)
        if pptx is None:
            bad.append(f"{page.name}：{why}")
            continue
        if imp_consts is not None:
            sdata = _read_json(_spec_of(page)) or {}
            decl = roles.infer_page_roles(roles.spec_ids(sdata), (deck_meta.get("roles") or {}).get(page.name) or {})
            _out, changes, _notes = impose.normalize(sdata, decl, imp_consts, page_name=page.name)
            if changes:
                bad.append(f"{page.name}：存在 {len(changes)} 处未按 visual.json 归一的偏差（请先运行 impose.py --write 并重跑该页 cycle.py）")
                continue
        entries.append((page.name, pptx))
    if bad:
        raise SystemExit(
            "REFUSED: 以下页不能并入正式交付（逐页修好再合并，不会自动重建）：\n  "
            + "\n  ".join(bad))

    rect_assets, unproven_cov = [], []
    for page in pages:
        try:
            sp = _spec_of(page)
        except SystemExit:
            sp = None
        if sp and sp.exists():
            sdata = _read_json(sp) or {}
            for asset in (sdata.get("assets") or []):
                if (asset.get("mask") or "cutout") == "rect":
                    rect_assets.append(f"{page.name}/{asset.get('id')}")
        cyc = _read_json(page / "_check" / "cycle.json") or {}
        cov = (cyc.get("reference_review") or {}).get("coverage") if isinstance(cyc.get("reference_review"), dict) else {}
        cstate = cov.get("state") if isinstance(cov, dict) else cov
        if cstate and cstate != "pass":
            unproven_cov.append(f"{page.name}({cstate})")
    if rect_assets:
        print(f"AUDIT WARN: 发现 {len(rect_assets)} 处 mask=rect 硬边贴图：{', '.join(rect_assets)}")
    if unproven_cov:
        print(f"AUDIT WARN: 以下页 coverage 未 pass：{', '.join(unproven_cov)}")

    # 跨页视觉一致性核验（nav_bar / nav_pill 圆角与位置、内页主标题纵坐标）
    title_skip = {"01", "page_01"}
    # 复用前面按 deck.json 解析出的 vis_p，避免自定义 visual 路径时读空
    vis_d = {}
    if vis_p.is_file():
        vis_d = _read_json(vis_p) or {}
        sk = ((vis_d.get("global") or {}).get("title") or {}).get("skip_pages")
        if sk:
            title_skip = {str(x) for x in sk}
    nav_skip = {str(x) for x in ((vis_d.get('nav_template') or {}).get('skip_pages') or ((vis_d.get('global') or {}).get('nav') or {}).get('skip_pages') or [])}
    nav_sigs, pill_sigs, title_ys, title_sizes, title_colors = [], [], [], [], []
    nav_text_sigs, font_families = [], set()
    footer_pages = []
    for name, pptx_p in entries:
        is_nav_skip = (name in nav_skip or name.removeprefix('page_') in nav_skip)
        is_title_skip = (name in title_skip or name.removeprefix('page_') in title_skip)
        has_footer = False
        try:
            pr = Presentation(str(pptx_p))
            sl = pr.slides[0]
            sw, sh = pr.slide_width.pt, pr.slide_height.pt
            for sh_obj in sl.shapes:
                if sh_obj.has_table:
                    for row in sh_obj.table.rows:
                        for cell in row.cells:
                            for p in cell.text_frame.paragraphs:
                                for r in p.runs:
                                    if r.font.name:
                                        font_families.add(r.font.name)
                has_txt = sh_obj.has_text_frame and bool(sh_obj.text_frame.text.strip())
                if has_txt:
                    for p in sh_obj.text_frame.paragraphs:
                        for r in p.runs:
                            if r.font.name:
                                font_families.add(r.font.name)
                t_pt, w_pt, h_pt = sh_obj.top.pt, sh_obj.width.pt, sh_obj.height.pt
                if not is_nav_skip and not has_txt and t_pt < sh * 0.14 and w_pt > sw * 0.70 and h_pt < sh * 0.16:
                    adj = round(float(sh_obj.adjustments[0]), 2) if hasattr(sh_obj, 'adjustments') and len(sh_obj.adjustments) else None
                    nav_sigs.append((name, (round(sh_obj.left.pt, 1), round(t_pt, 1), round(w_pt, 1), round(h_pt, 1), adj)))
                elif not is_nav_skip and not has_txt and t_pt < sh * 0.14 and sw * 0.08 < w_pt < sw * 0.30 and sh * 0.05 < h_pt < sh * 0.15:
                    adj = round(float(sh_obj.adjustments[0]), 2) if hasattr(sh_obj, 'adjustments') and len(sh_obj.adjustments) else None
                    pill_sigs.append((name, (round(t_pt, 1), round(h_pt, 1), adj)))
                elif not is_nav_skip and has_txt and t_pt < sh * 0.12 and h_pt < sh * 0.12:
                    runs = [r for p in sh_obj.text_frame.paragraphs for r in p.runs if r.text.strip()]
                    if runs:
                        sz = round(runs[0].font.size.pt, 1) if runs[0].font.size else None
                        bd = bool(runs[0].font.bold)
                        nav_text_sigs.append((name, (sz, bd)))
                elif not is_title_skip and has_txt and sh * 0.11 <= t_pt <= sh * 0.24:
                    runs = [r for p in sh_obj.text_frame.paragraphs for r in p.runs if r.text.strip()]
                    m_pt = max([r.font.size.pt for r in runs if r.font.size] or [0.0])
                    if m_pt >= 26.0:
                        title_ys.append((name, round(t_pt, 1)))
                        title_sizes.append((name, round(m_pt, 1)))
                        col = None
                        for r in runs:
                            try:
                                if r.font.color and r.font.color.rgb:
                                    col = str(r.font.color.rgb).upper()
                                    break
                            except Exception:
                                pass
                        if col:
                            title_colors.append((name, col))
                if has_txt and t_pt > sh * 0.88:
                    has_footer = True
        except Exception:
            pass
        if has_footer:
            footer_pages.append(name)

    audit_issues = []
    has_nav = bool((vis_d.get('nav_template') or {}) or ((vis_d.get('global') or {}).get('nav') or {}))
    if len(font_families) > 1:
        audit_issues.append(f"跨页字体族分裂（{sorted(font_families)}），建议在 visual.json 配置 global.font")
    if has_nav and len({sig for _, sig in nav_sigs}) > 1:
        audit_issues.append(f"跨页 nav_bar 几何/圆角存在差异（{len({sig for _, sig in nav_sigs})} 种），建议在 visual.json 配置 nav_template.bar_style")
    if has_nav and len({sig for _, sig in pill_sigs}) > 1:
        audit_issues.append(f"跨页 nav_pill 高度/圆角存在差异（{len({sig for _, sig in pill_sigs})} 种），建议在 visual.json 配置 nav_template.pill_style")
    if has_nav and len({sig for _, sig in nav_text_sigs}) > 1:
        audit_issues.append(f"跨页导航文字字号/字重分裂（{sorted({sig for _, sig in nav_text_sigs})}），建议在 visual.json 配置 nav_template.item_style（含 size_pt 与 weight）")
    if len(title_ys) >= 2 and (max(y for _, y in title_ys) - min(y for _, y in title_ys)) > 6.0:
        audit_issues.append(f"内页主标题纵坐标跨页极差 {max(y for _, y in title_ys) - min(y for _, y in title_ys):.1f}pt，建议在 visual.json 配置 global.title.y0")
    if len(title_sizes) >= 2 and (max(s for _, s in title_sizes) - min(s for _, s in title_sizes)) > 2.0:
        audit_issues.append(f"内页主标题字号跨页极差 {max(s for _, s in title_sizes) - min(s for _, s in title_sizes):.1f}pt（{min(s for _, s in title_sizes)}~{max(s for _, s in title_sizes)}pt），建议在 visual.json 配置 global.title.size_pt")
    if len({c for _, c in title_colors}) > 1:
        audit_issues.append(f"内页主标题颜色跨页分裂（{sorted({c for _, c in title_colors})}），建议在 visual.json 配置 global.title.color")
    if 0 < len(footer_pages) < len(entries):
        audit_issues.append(f"页脚跨页不一致（仅 {len(footer_pages)}/{len(entries)} 页存在页脚），请核对是否漏建页脚")
    for msg in audit_issues:
        print(f"AUDIT WARN: {msg}")
    if a.strict and audit_issues:
        raise SystemExit("REFUSED (--strict): 跨页视觉一致性未通过：\n  " + "\n  ".join(audit_issues))

    for i, (name, path) in enumerate(entries, 1):
        print(f"[{i}/{len(entries)}] {name}")
    return _assemble(entries, out_path)


if __name__ == "__main__":
    raise SystemExit(main())
