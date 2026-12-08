#!/usr/bin/env python3
"""charts.py — 数据驱动图表构建器（原生 PPT 图表 + 纯矢量双模式）。

支持 7 类图表（consts.CHART_KINDS）：
  radar   雷达图（支持填充/标记/多系列对比）
  pareto  柏拉图（双轴柱状 + 累计百分比折线 + 80% 参考线）
  column  柱状图（簇状 / 堆叠 / 百分比堆叠）
  bar     条形图（簇状 / 堆叠 / 百分比堆叠）
  line    折线图 / 推移控制图（支持目标线与 UCL/LCL 参考线）
  pie     饼图 / 环形图（支持中心 KPI 文本）
  scatter 散点图 / 气泡图

两种渲染模式（render_mode）：
  native（默认）：真实 OOXML 图表（c:chart + 内嵌 Excel），PowerPoint 中双击可改数
  vector        ：参数化原生矢量编组（GroupShape），100% 像素可控、零渲染漂移
"""
from __future__ import annotations

import math
from lxml import etree
from pptx.chart.data import BubbleChartData, CategoryChartData, XyChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_LEGEND_POSITION, XL_MARKER_STYLE
from pptx.enum.dml import MSO_LINE
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Pt

import style
from consts import CHART_KINDS, CHART_RENDER_MODES, parse_hex_color

DEFAULT_PALETTE = [
    "#0B5ED7", "#0EA5E9", "#10B981", "#F59E0B",
    "#EF4444", "#8B5CF6", "#EC4899", "#64748B",
]

_LEGEND_MAP = {
    "top": XL_LEGEND_POSITION.TOP,
    "bottom": XL_LEGEND_POSITION.BOTTOM,
    "right": XL_LEGEND_POSITION.RIGHT,
    "left": XL_LEGEND_POSITION.LEFT,
}

_DASH_MAP = {
    "solid": "solid",
    "dash": "dash",
    "sysDot": "sysDot",
    "lgDash": "lgDash",
    "dashDot": "dashDot",
}

_DASH_MSO = {
    "solid": MSO_LINE.SOLID,
    "dash": MSO_LINE.DASH,
    "sysDot": MSO_LINE.ROUND_DOT,
    "lgDash": MSO_LINE.LONG_DASH,
    "dashDot": MSO_LINE.DASH_DOT,
}

A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
C_NS = "http://schemas.openxmlformats.org/drawingml/2006/chart"


def _P(v: float, dpi: float) -> Emu:
    return Emu(int(round(float(v) / dpi * 914400)))


def _hex6(val, what: str = "图表颜色") -> str:
    try:
        return parse_hex_color(val, what)
    except ValueError as exc:
        raise SystemExit(f"REFUSED: {exc}") from None


def _rgb(val, what: str = "图表颜色") -> RGBColor:
    return RGBColor.from_string(_hex6(val, what))


def _palette(el: dict, n: int) -> list[str]:
    raw = el.get("colors") or DEFAULT_PALETTE
    cols = [_hex6(c, f"{el.get('id')} colors[{i}]") for i, c in enumerate(raw)]
    if not cols:
        cols = [_hex6(c) for c in DEFAULT_PALETTE]
    return [cols[i % len(cols)] for i in range(max(n, 1))]


def _set_name_and_id(sp, el: dict) -> None:
    name = str(el.get("name") or el["id"])
    sp.name = name
    if name != str(el["id"]):
        found = sp._element.xpath(
            "./p:nvGrpSpPr/p:cNvPr | ./p:nvSpPr/p:cNvPr | ./p:nvGraphicFramePr/p:cNvPr"
        )
        if not found:
            found = sp._element.xpath(".//p:cNvPr")
        if found:
            found[0].set("title", str(el["id"]))


def _set_ea_font(rPr_or_defRPr, typeface: str, size_pt: float, hex6: str, bold: bool = False) -> None:
    rPr_or_defRPr.set("sz", str(int(round(size_pt * 100))))
    rPr_or_defRPr.set("b", "1" if bold else "0")
    for tag in ("a:solidFill", "a:latin", "a:ea", "a:cs"):
        old = rPr_or_defRPr.find(qn(tag))
        if old is not None:
            rPr_or_defRPr.remove(old)
    sf = etree.SubElement(rPr_or_defRPr, qn("a:solidFill"))
    etree.SubElement(sf, qn("a:srgbClr")).set("val", hex6)
    etree.SubElement(rPr_or_defRPr, qn("a:latin")).set("typeface", typeface)
    etree.SubElement(rPr_or_defRPr, qn("a:ea")).set("typeface", typeface)
    etree.SubElement(rPr_or_defRPr, qn("a:cs")).set("typeface", typeface)


def _apply_txPr(parent_el, typeface: str, size_pt: float, hex6: str, bold: bool = False) -> None:
    old = parent_el.find(qn("c:txPr"))
    if old is not None:
        parent_el.remove(old)
    txPr = etree.SubElement(parent_el, qn("c:txPr"))
    etree.SubElement(txPr, qn("a:bodyPr"))
    etree.SubElement(txPr, qn("a:lstStyle"))
    p = etree.SubElement(txPr, qn("a:p"))
    pPr = etree.SubElement(p, qn("a:pPr"))
    defRPr = etree.SubElement(pPr, qn("a:defRPr"))
    _set_ea_font(defRPr, typeface, size_pt, hex6, bold)
    etree.SubElement(p, qn("a:endParaRPr"), lang="zh-CN")


def _set_spPr_solid_fill(parent_el, hex6: str, alpha: float | None = None) -> None:
    spPr = parent_el.find(qn("c:spPr"))
    if spPr is None:
        spPr = etree.SubElement(parent_el, qn("c:spPr"))
    for tag in ("a:noFill", "a:solidFill", "a:gradFill"):
        old = spPr.find(qn(tag))
        if old is not None:
            spPr.remove(old)
    sf = etree.Element(qn("a:solidFill"))
    clr = etree.SubElement(sf, qn("a:srgbClr"))
    clr.set("val", hex6)
    if alpha is not None:
        v = float(alpha)
        aval = int(round(v * 100000)) if 0.0 <= v <= 1.0 else int(round(v * 1000))
        etree.SubElement(clr, qn("a:alpha")).set("val", str(max(0, min(100000, aval))))
    spPr.insert(0, sf)


def _set_spPr_line(parent_el, hex6: str, width_pt: float = 1.5, dash: str | None = None) -> None:
    spPr = parent_el.find(qn("c:spPr"))
    if spPr is None:
        spPr = etree.SubElement(parent_el, qn("c:spPr"))
    old = spPr.find(qn("a:ln"))
    if old is not None:
        spPr.remove(old)
    ln = etree.SubElement(spPr, qn("a:ln"))
    ln.set("w", str(int(round(width_pt * 12700))))
    sf = etree.SubElement(ln, qn("a:solidFill"))
    etree.SubElement(sf, qn("a:srgbClr")).set("val", hex6)
    if dash and dash in _DASH_MAP and dash != "solid":
        etree.SubElement(ln, qn("a:prstDash")).set("val", _DASH_MAP[dash])


def _set_spPr_no_line(parent_el) -> None:
    spPr = parent_el.find(qn("c:spPr"))
    if spPr is None:
        spPr = etree.SubElement(parent_el, qn("c:spPr"))
    old = spPr.find(qn("a:ln"))
    if old is not None:
        spPr.remove(old)
    ln = etree.SubElement(spPr, qn("a:ln"))
    etree.SubElement(ln, qn("a:noFill"))


def _set_series_marker(ser_el, sym: str = "circle", size: int = 6, fill_hex: str | None = None, line_hex: str | None = None) -> None:
    old = ser_el.find(qn("c:marker"))
    if old is not None:
        ser_el.remove(old)
    mk = etree.SubElement(ser_el, qn("c:marker"))
    etree.SubElement(mk, qn("c:symbol")).set("val", sym)
    if sym != "none":
        etree.SubElement(mk, qn("c:size")).set("val", str(size))
        if fill_hex or line_hex:
            spPr = etree.SubElement(mk, qn("c:spPr"))
            if fill_hex:
                sf = etree.SubElement(spPr, qn("a:solidFill"))
                etree.SubElement(sf, qn("a:srgbClr")).set("val", fill_hex)
            if line_hex:
                ln = etree.SubElement(spPr, qn("a:ln"))
                ln.set("w", "12700")
                sf2 = etree.SubElement(ln, qn("a:solidFill"))
                etree.SubElement(sf2, qn("a:srgbClr")).set("val", line_hex)


def _normalize_pareto(el: dict) -> tuple[list[str], list[float], list[float], str, str]:
    """Return (categories, bar_values, cum_percents, bar_name, cum_name)."""
    cats = [str(c) for c in (el.get("categories") or [])]
    vals = el.get("values")
    bar_name = str(el.get("bar_name") or "频数")
    cum_name = str(el.get("cum_name") or "累计百分比")
    if vals is None and el.get("series"):
        s0 = el["series"][0]
        vals = s0.get("values") or []
        bar_name = str(s0.get("name") or bar_name)
    vals = [float(v) for v in (vals or [])]
    if not cats or not vals or len(cats) != len(vals):
        raise SystemExit(f"REFUSED: {el.get('id')} 柏拉图需要等长的 categories 与 values")
    cum = el.get("cumulative")
    if el.get("auto_sort"):
        order = sorted(range(len(vals)), key=lambda i: vals[i], reverse=True)
        cats = [cats[i] for i in order]
        vals = [vals[i] for i in order]
        if cum and len(cum) == len(vals):
            cum = [float(cum[i]) for i in order]
    if cum is None:
        total = sum(vals) or 1.0
        running = 0.0
        cum = []
        for v in vals:
            running += v
            cum.append(round(running / total * 100.0, 1))
    else:
        cum = [float(v) for v in cum]
    return cats, vals, cum, bar_name, cum_name


def _style_chart_common(chart, el: dict, typeface: str, size_pt: float, text_hex: str) -> None:
    """Apply title, legend, font, and clean border to a native python-pptx chart."""
    chart_space = chart._chartSpace
    # Remove default outer border & set transparent chart area
    spPr = chart_space.find(qn("c:spPr"))
    if spPr is None:
        spPr = etree.SubElement(chart_space, qn("c:spPr"))
    for tag in ("a:noFill", "a:solidFill"):
        old = spPr.find(qn(tag))
        if old is not None:
            spPr.remove(old)
    fill_val = el.get("fill")
    if fill_val and str(fill_val).lower() != "none":
        sf = etree.SubElement(spPr, qn("a:solidFill"))
        etree.SubElement(sf, qn("a:srgbClr")).set("val", _hex6(fill_val, f"{el['id']} fill"))
    else:
        etree.SubElement(spPr, qn("a:noFill"))
    old_ln = spPr.find(qn("a:ln"))
    if old_ln is not None:
        spPr.remove(old_ln)
    ln = etree.SubElement(spPr, qn("a:ln"))
    if isinstance(el.get("line"), dict) and el["line"].get("color"):
        ln.set("w", str(int(round(float(el["line"].get("width_pt", 1.0)) * 12700))))
        sf = etree.SubElement(ln, qn("a:solidFill"))
        etree.SubElement(sf, qn("a:srgbClr")).set("val", _hex6(el["line"]["color"], f"{el['id']} line.color"))
    else:
        etree.SubElement(ln, qn("a:noFill"))

    # Global chart text properties
    _apply_txPr(chart_space, typeface, size_pt, text_hex, bold=False)

    # Title
    title_str = str(el.get("title") or "").strip()
    if title_str:
        chart.has_title = True
        tf = chart.chart_title.text_frame
        tf.clear()
        p = tf.paragraphs[0]
        r = p.add_run()
        r.text = title_str
        rPr = r._r.get_or_add_rPr()
        title_pt = float(el.get("title_size_pt") or (size_pt + 3.0))
        title_hex = _hex6(el.get("title_color") or text_hex, f"{el['id']} title_color")
        _set_ea_font(rPr, typeface, title_pt, title_hex, bold=True)
    else:
        chart.has_title = False

    # Legend
    show_leg = el.get("show_legend")
    if show_leg is None:
        show_leg = len(el.get("series") or []) > 1 or el.get("kind") in ("pie", "pareto", "radar")
    chart.has_legend = bool(show_leg)
    if chart.has_legend:
        pos = str(el.get("legend_pos") or "bottom").lower()
        chart.legend.position = _LEGEND_MAP.get(pos, XL_LEGEND_POSITION.BOTTOM)
        chart.legend.include_in_layout = False
        _apply_txPr(chart.legend._element, typeface, max(8.0, size_pt - 0.5), text_hex, bold=False)


def _style_axis(axis, typeface: str, size_pt: float, text_hex: str, grid_hex: str,
                show_grid: bool = True, min_val=None, max_val=None,
                title: str = "", num_fmt: str | None = None) -> None:
    axis.has_major_gridlines = bool(show_grid)
    if show_grid and axis.major_gridlines is not None:
        _set_spPr_line(axis.major_gridlines._element, grid_hex, width_pt=0.6)
    _set_spPr_line(axis._element, grid_hex, width_pt=0.75)
    _apply_txPr(axis._element, typeface, max(8.0, size_pt - 0.5), text_hex, bold=False)
    if min_val is not None:
        axis.minimum_scale = float(min_val)
    if max_val is not None:
        axis.maximum_scale = float(max_val)
    if num_fmt:
        axis.tick_labels.number_format = num_fmt
        axis.tick_labels.number_format_is_linked = False
    if title:
        axis.has_title = True
        tf = axis.axis_title.text_frame
        tf.clear()
        r = tf.paragraphs[0].add_run()
        r.text = str(title)
        _set_ea_font(r._r.get_or_add_rPr(), typeface, size_pt, text_hex, bold=False)


def _add_native_chart(slide, el: dict, dpi: float, default_font: str | None):
    kind = str(el.get("kind") or "").strip().lower()
    x0, y0, x1, y1 = [float(v) for v in el["bbox"]]
    left, top, width, height = _P(x0, dpi), _P(y0, dpi), _P(x1 - x0, dpi), _P(y1 - y0, dpi)
    size_pt = float(el["size_pt"])
    typeface = style.resolve_typeface("regular", el.get("font") or default_font)
    text_hex = _hex6(el.get("text_color") or el.get("color") or "#1E293B", f"{el['id']} text_color")
    grid_hex = _hex6(el.get("grid_color") or "#CBD5E1", f"{el['id']} grid_color")
    show_grid = bool(el.get("gridlines", True))
    show_labels = bool(el.get("show_data_labels", False))

    if kind == "pareto":
        return _add_native_pareto(slide, el, left, top, width, height, typeface, size_pt, text_hex, grid_hex, show_grid)

    if kind == "scatter":
        is_bubble = bool(el.get("bubble"))
        slist = el.get("series") or []
        if not slist:
            raise SystemExit(f"REFUSED: {el['id']} scatter/bubble 缺少 series")
        cols = _palette(el, len(slist))
        if is_bubble:
            cd = BubbleChartData()
            for s in slist:
                ser = cd.add_series(str(s.get("name") or "系列"))
                for pt in (s.get("points") or []):
                    ser.add_data_point(float(pt[0]), float(pt[1]), float(pt[2]) if len(pt) > 2 else 10.0)
            ctype = XL_CHART_TYPE.BUBBLE
        else:
            cd = XyChartData()
            for s in slist:
                ser = cd.add_series(str(s.get("name") or "系列"))
                for pt in (s.get("points") or []):
                    ser.add_data_point(float(pt[0]), float(pt[1]))
            ctype = XL_CHART_TYPE.XY_SCATTER
        gf = slide.shapes.add_chart(ctype, left, top, width, height, cd)
        _set_name_and_id(gf, el)
        ch = gf.chart
        _style_chart_common(ch, el, typeface, size_pt, text_hex)
        for idx, ser in enumerate(ch.series):
            c_hex = _hex6(slist[idx].get("color"), f"{el['id']} series[{idx}].color") if slist[idx].get("color") else cols[idx]
            if is_bubble:
                _set_spPr_solid_fill(ser._element, c_hex, alpha=float(el.get("fill_alpha", 0.65)))
                _set_spPr_line(ser._element, c_hex, width_pt=1.0)
            else:
                _set_spPr_no_line(ser._element)
                _set_series_marker(ser._element, "circle", size=7, fill_hex=c_hex, line_hex="FFFFFF")
        _style_axis(ch.category_axis, typeface, size_pt, text_hex, grid_hex, show_grid,
                    el.get("x_min"), el.get("x_max"), str(el.get("x_title") or ""))
        _style_axis(ch.value_axis, typeface, size_pt, text_hex, grid_hex, show_grid,
                    el.get("y_min"), el.get("y_max"), str(el.get("y_title") or ""))
        return gf

    # Category-based charts: radar, column, bar, line, pie
    cats = [str(c) for c in (el.get("categories") or [])]
    slist = list(el.get("series") or [])
    if not slist and el.get("values") is not None:
        slist = [{"name": str(el.get("series_name") or el.get("title") or "数值"), "values": el["values"]}]
    if not cats or not slist:
        raise SystemExit(f"REFUSED: {el['id']} ({kind}) 缺少 categories 或 series/values")

    # Line reference lines (target / UCL / LCL) appended as extra series
    ref_lines = list(el.get("reference_lines") or []) if kind == "line" else []

    cd = CategoryChartData()
    cd.categories = cats
    for s in slist:
        cd.add_series(str(s.get("name") or ""), [float(v) for v in (s.get("values") or [])])
    for rl in ref_lines:
        val = float(rl["value"])
        cd.add_series(str(rl.get("label") or f"参考线 {val:g}"), [val] * len(cats))

    if kind == "radar":
        rstyle = str(el.get("radar_style") or "filled").lower()
        ctype = {
            "filled": XL_CHART_TYPE.RADAR_FILLED,
            "markers": XL_CHART_TYPE.RADAR_MARKERS,
            "standard": XL_CHART_TYPE.RADAR,
        }.get(rstyle, XL_CHART_TYPE.RADAR_FILLED)
    elif kind == "column":
        stk = el.get("stacked")
        ctype = (XL_CHART_TYPE.COLUMN_STACKED_100 if stk == "percent"
                 else XL_CHART_TYPE.COLUMN_STACKED if stk
                 else XL_CHART_TYPE.COLUMN_CLUSTERED)
    elif kind == "bar":
        stk = el.get("stacked")
        ctype = (XL_CHART_TYPE.BAR_STACKED_100 if stk == "percent"
                 else XL_CHART_TYPE.BAR_STACKED if stk
                 else XL_CHART_TYPE.BAR_CLUSTERED)
    elif kind == "line":
        ctype = XL_CHART_TYPE.LINE_MARKERS if el.get("markers", True) else XL_CHART_TYPE.LINE
    elif kind == "pie":
        ctype = XL_CHART_TYPE.DOUGHNUT if el.get("doughnut") else XL_CHART_TYPE.PIE
    else:
        raise SystemExit(f"REFUSED: {el['id']} 未知图表 kind={kind!r}")

    gf = slide.shapes.add_chart(ctype, left, top, width, height, cd)
    _set_name_and_id(gf, el)
    ch = gf.chart
    _style_chart_common(ch, el, typeface, size_pt, text_hex)

    cols = _palette(el, max(len(slist), len(cats)))

    if kind == "pie":
        plot = ch.plots[0]
        plot.has_data_labels = bool(el.get("show_data_labels", True))
        if plot.has_data_labels:
            dl = plot.data_labels
            dl.show_percentage = bool(el.get("show_percent", True))
            dl.show_value = bool(el.get("show_value", False))
            dl.show_category_name = bool(el.get("show_category", False))
            _apply_txPr(dl._element, typeface, max(8.0, size_pt - 1.0), text_hex, bold=False)
        if el.get("doughnut"):
            hole = int(el.get("hole_size", 55))
            d_el = plot._element
            hs = d_el.find(qn("c:holeSize"))
            if hs is None:
                hs = etree.SubElement(d_el, qn("c:holeSize"))
            hs.set("val", str(max(10, min(90, hole))))
        ser0 = ch.series[0]
        for i in range(len(cats)):
            pt = ser0.points[i]
            pt.format.fill.solid()
            pt.format.fill.fore_color.rgb = RGBColor.from_string(cols[i % len(cols)])
            _set_spPr_line(pt._element, "FFFFFF", width_pt=1.5)
        return gf

    # Style series for radar / column / bar / line
    n_real = len(slist)
    for idx, ser in enumerate(ch.series):
        if idx < n_real:
            scfg = slist[idx]
            c_hex = _hex6(scfg["color"], f"{el['id']} series[{idx}].color") if scfg.get("color") else cols[idx]
            if kind == "radar":
                if str(el.get("radar_style") or "filled").lower() == "filled":
                    _set_spPr_solid_fill(ser._element, c_hex, alpha=float(el.get("fill_alpha", 0.28)))
                    _set_spPr_line(ser._element, c_hex, width_pt=float(el.get("line_width_pt", 2.0)))
                else:
                    _set_spPr_line(ser._element, c_hex, width_pt=float(el.get("line_width_pt", 2.2)))
                    if str(el.get("radar_style") or "").lower() == "markers":
                        _set_series_marker(ser._element, "circle", size=6, fill_hex=c_hex, line_hex="FFFFFF")
            elif kind in ("column", "bar"):
                _set_spPr_solid_fill(ser._element, c_hex)
                _set_spPr_no_line(ser._element)
                if el.get("vary_colors") and n_real == 1:
                    for pi in range(len(cats)):
                        pt = ser.points[pi]
                        pt.format.fill.solid()
                        pt.format.fill.fore_color.rgb = RGBColor.from_string(cols[pi % len(cols)])
            elif kind == "line":
                _set_spPr_line(ser._element, c_hex, width_pt=float(scfg.get("width_pt", el.get("line_width_pt", 2.2))),
                               dash=scfg.get("dash"))
                ser.smooth = bool(scfg.get("smooth", el.get("smooth", False)))
                if el.get("markers", True):
                    _set_series_marker(ser._element, "circle", size=6, fill_hex=c_hex, line_hex="FFFFFF")
                else:
                    _set_series_marker(ser._element, "none")
            if show_labels:
                ser.has_data_labels = True
                _apply_txPr(ser.data_labels._element, typeface, max(8.0, size_pt - 1.0), text_hex, bold=False)
        else:
            # Reference line series
            rl = ref_lines[idx - n_real]
            rc_hex = _hex6(rl.get("color") or "#DC2626", f"{el['id']} reference_lines.color")
            _set_spPr_line(ser._element, rc_hex, width_pt=float(rl.get("width_pt", 1.5)),
                           dash=str(rl.get("dash") or "dash"))
            _set_series_marker(ser._element, "none")

    if kind in ("column", "bar"):
        plot = ch.plots[0]
        plot.gap_width = int(el.get("gap_width", 80))

    # Axes styling
    try:
        _style_axis(ch.category_axis, typeface, size_pt, text_hex, grid_hex,
                    show_grid=(kind == "radar"), title=str(el.get("x_title") or ""))
    except Exception:
        pass
    try:
        _style_axis(ch.value_axis, typeface, size_pt, text_hex, grid_hex, show_grid,
                    el.get("y_min"), el.get("y_max"), str(el.get("y_title") or ""),
                    num_fmt=el.get("y_format"))
    except Exception:
        pass
    return gf


def _add_native_pareto(slide, el: dict, left, top, width, height,
                       typeface: str, size_pt: float, text_hex: str, grid_hex: str, show_grid: bool):
    """Build a true OOXML dual-axis Pareto combo chart (column + cumulative % line + optional 80% line)."""
    cats, vals, cum, bar_name, cum_name = _normalize_pareto(el)
    threshold = el.get("threshold", 80)
    cols = _palette(el, 3)
    bar_hex = _hex6(el.get("bar_color"), f"{el['id']} bar_color") if el.get("bar_color") else cols[0]
    line_hex = _hex6(el.get("line_color"), f"{el['id']} line_color") if el.get("line_color") else "#F59E0B"
    thr_hex = _hex6(el.get("threshold_color") or "#DC2626", f"{el['id']} threshold_color")

    cd = CategoryChartData()
    cd.categories = cats
    cd.add_series(bar_name, vals)
    cd.add_series(cum_name, cum)
    has_thr = threshold is not None and threshold is not False
    if has_thr:
        thr_val = float(threshold)
        cd.add_series(f"{thr_val:g}% 基准线", [thr_val] * len(cats))

    gf = slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, left, top, width, height, cd)
    _set_name_and_id(gf, el)
    ch = gf.chart
    _style_chart_common(ch, el, typeface, size_pt, text_hex)

    # Style primary bar series & axes first
    plot0 = ch.plots[0]
    plot0.gap_width = int(el.get("gap_width", 55))
    bar_ser = ch.series[0]
    _set_spPr_solid_fill(bar_ser._element, bar_hex)
    _set_spPr_no_line(bar_ser._element)
    if el.get("show_data_labels", True):
        bar_ser.has_data_labels = True
        _apply_txPr(bar_ser.data_labels._element, typeface, max(8.0, size_pt - 1.0), text_hex, bold=False)

    _style_axis(ch.category_axis, typeface, size_pt, text_hex, grid_hex, show_grid=False,
                title=str(el.get("x_title") or ""))
    _style_axis(ch.value_axis, typeface, size_pt, text_hex, grid_hex, show_grid=show_grid,
                min_val=el.get("y_min", 0), max_val=el.get("y_max"), title=str(el.get("y_title") or ""))

    # Convert series 1 (and optional threshold series 2) into a secondary-axis c:lineChart
    plotArea = ch._chartSpace.chart.plotArea
    barChart = plotArea.find(qn("c:barChart"))
    cat_ax_id = barChart.findall(qn("c:axId"))[0].get("val")
    val_ax2_id = "200202"

    all_sers = barChart.findall(qn("c:ser"))
    line_sers = all_sers[1:]
    for s in line_sers:
        barChart.remove(s)

    lineChart = etree.Element(qn("c:lineChart"))
    etree.SubElement(lineChart, qn("c:grouping")).set("val", "standard")
    etree.SubElement(lineChart, qn("c:varyColors")).set("val", "0")
    for idx, s in enumerate(line_sers):
        lineChart.append(s)
        if idx == 0:
            _set_spPr_line(s, line_hex, width_pt=2.4)
            _set_series_marker(s, "circle", size=6, fill_hex=line_hex, line_hex="FFFFFF")
            if el.get("show_data_labels", True):
                dLbls = etree.SubElement(s, qn("c:dLbls"))
                etree.SubElement(dLbls, qn("c:numFmt"), formatCode='0.0"%"', sourceLinked="0")
                _apply_txPr(dLbls, typeface, max(8.0, size_pt - 1.5), line_hex, bold=True)
                etree.SubElement(dLbls, qn("c:dLblPos")).set("val", "t")
                etree.SubElement(dLbls, qn("c:showLegendKey")).set("val", "0")
                etree.SubElement(dLbls, qn("c:showVal")).set("val", "1")
                etree.SubElement(dLbls, qn("c:showCatName")).set("val", "0")
                etree.SubElement(dLbls, qn("c:showSerName")).set("val", "0")
                etree.SubElement(dLbls, qn("c:showPercent")).set("val", "0")
        else:
            _set_spPr_line(s, thr_hex, width_pt=1.4, dash="dash")
            _set_series_marker(s, "none")
        # ensure smooth=0
        old_sm = s.find(qn("c:smooth"))
        if old_sm is not None:
            s.remove(old_sm)
        etree.SubElement(s, qn("c:smooth")).set("val", "0")

    etree.SubElement(lineChart, qn("c:marker")).set("val", "1")
    etree.SubElement(lineChart, qn("c:smooth")).set("val", "0")
    etree.SubElement(lineChart, qn("c:axId")).set("val", cat_ax_id)
    etree.SubElement(lineChart, qn("c:axId")).set("val", val_ax2_id)

    # Insert lineChart right after barChart (before axes)
    bar_idx = list(plotArea).index(barChart)
    plotArea.insert(bar_idx + 1, lineChart)

    # Append secondary value axis (0..100%) on the right
    valAx2 = etree.SubElement(plotArea, qn("c:valAx"))
    etree.SubElement(valAx2, qn("c:axId")).set("val", val_ax2_id)
    scaling = etree.SubElement(valAx2, qn("c:scaling"))
    etree.SubElement(scaling, qn("c:orientation")).set("val", "minMax")
    etree.SubElement(scaling, qn("c:max")).set("val", "100")
    etree.SubElement(scaling, qn("c:min")).set("val", "0")
    etree.SubElement(valAx2, qn("c:delete")).set("val", "0")
    etree.SubElement(valAx2, qn("c:axPos")).set("val", "r")
    etree.SubElement(valAx2, qn("c:numFmt"), formatCode='0"%"', sourceLinked="0")
    etree.SubElement(valAx2, qn("c:majorTickMark")).set("val", "out")
    etree.SubElement(valAx2, qn("c:minorTickMark")).set("val", "none")
    etree.SubElement(valAx2, qn("c:tickLblPos")).set("val", "nextTo")
    _set_spPr_line(valAx2, grid_hex, width_pt=0.75)
    _apply_txPr(valAx2, typeface, max(8.0, size_pt - 0.5), text_hex, bold=False)
    etree.SubElement(valAx2, qn("c:crossAx")).set("val", cat_ax_id)
    etree.SubElement(valAx2, qn("c:crosses")).set("val", "max")
    etree.SubElement(valAx2, qn("c:crossBetween")).set("val", "between")
    return gf


# ==============================================================================
# Vector Fallback Engine (render_mode="vector") — 100% native shapes in GroupShape
# ==============================================================================

class _VecBuilder:
    """Helper to emit crisp native shapes/connectors/textboxes into a GroupShape."""

    def __init__(self, slide, el: dict, dpi: float, default_font: str | None):
        self.grp = slide.shapes.add_group_shape()
        _set_name_and_id(self.grp, el)
        self.dpi = dpi
        self.eid = str(el["id"])
        self.font = el.get("font") or default_font
        self.seq = 0

    def _next_name(self, tag: str) -> str:
        self.seq += 1
        return f"{self.eid}__{tag}_{self.seq}"

    def P(self, v: float) -> Emu:
        return _P(v, self.dpi)

    def rect(self, x0, y0, x1, y1, fill=None, line_hex=None, line_pt=1.0,
             rounded=False, adj=0.15, alpha=None, tag="rect"):
        st = MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE
        sp = self.grp.shapes.add_shape(st, self.P(x0), self.P(y0), self.P(max(x1 - x0, 1)), self.P(max(y1 - y0, 1)))
        sp.name = self._next_name(tag)
        sp.shadow.inherit = False
        _er = sp._element.find(f"{qn('p:style')}/{qn('a:effectRef')}")
        if _er is not None:
            _er.set("idx", "0")
        if rounded:
            try:
                sp.adjustments[0] = adj
            except Exception:
                pass
        if fill and str(fill).lower() != "none":
            sp.fill.solid()
            sp.fill.fore_color.rgb = _rgb(fill)
            if alpha is not None:
                srgb = sp._element.spPr.find(qn("a:solidFill")).find(qn("a:srgbClr"))
                v = float(alpha)
                aval = int(round(v * 100000)) if 0.0 <= v <= 1.0 else int(round(v * 1000))
                etree.SubElement(srgb, qn("a:alpha")).set("val", str(max(0, min(100000, aval))))
        else:
            sp.fill.background()
        if line_hex:
            sp.line.color.rgb = _rgb(line_hex)
            sp.line.width = Pt(line_pt)
        else:
            sp.line.fill.background()
        return sp

    def oval(self, cx, cy, r, fill, line_hex=None, line_pt=1.0, tag="dot"):
        sp = self.grp.shapes.add_shape(MSO_SHAPE.OVAL, self.P(cx - r), self.P(cy - r), self.P(2 * r), self.P(2 * r))
        sp.name = self._next_name(tag)
        sp.shadow.inherit = False
        _er = sp._element.find(f"{qn('p:style')}/{qn('a:effectRef')}")
        if _er is not None:
            _er.set("idx", "0")
        sp.fill.solid()
        sp.fill.fore_color.rgb = _rgb(fill)
        if line_hex:
            sp.line.color.rgb = _rgb(line_hex)
            sp.line.width = Pt(line_pt)
        else:
            sp.line.fill.background()
        return sp

    def polygon(self, pts: list[tuple[float, float]], fill=None, alpha=None,
                line_hex=None, line_pt=1.5, tag="poly"):
        fb = self.grp.shapes.build_freeform(self.P(pts[0][0]), self.P(pts[0][1]), scale=1.0)
        fb.add_line_segments([(self.P(p[0]), self.P(p[1])) for p in pts[1:]], close=True)
        sp = fb.convert_to_shape()
        sp.name = self._next_name(tag)
        sp.shadow.inherit = False
        _er = sp._element.find(f"{qn('p:style')}/{qn('a:effectRef')}")
        if _er is not None:
            _er.set("idx", "0")
        if fill and str(fill).lower() != "none":
            sp.fill.solid()
            sp.fill.fore_color.rgb = _rgb(fill)
            if alpha is not None:
                srgb = sp._element.spPr.find(qn("a:solidFill")).find(qn("a:srgbClr"))
                v = float(alpha)
                aval = int(round(v * 100000)) if 0.0 <= v <= 1.0 else int(round(v * 1000))
                etree.SubElement(srgb, qn("a:alpha")).set("val", str(max(0, min(100000, aval))))
        else:
            sp.fill.background()
        if line_hex:
            sp.line.color.rgb = _rgb(line_hex)
            sp.line.width = Pt(line_pt)
        else:
            sp.line.fill.background()
        return sp

    def line(self, x0, y0, x1, y1, color="#94A3B8", width_pt=1.0, dash=None, tag="ln"):
        cn = self.grp.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, self.P(x0), self.P(y0), self.P(x1), self.P(y1))
        cn.name = self._next_name(tag)
        cn.shadow.inherit = False
        cn.line.color.rgb = _rgb(color)
        cn.line.width = Pt(width_pt)
        if dash and dash in _DASH_MSO:
            cn.line.dash_style = _DASH_MSO[dash]
        return cn

    def text(self, x0, y0, x1, y1, txt: str, size_pt: float, color="#1E293B",
             bold=False, align="center", valign="middle", tag="txt"):
        box = self.grp.shapes.add_textbox(self.P(x0), self.P(y0), self.P(max(x1 - x0, 4)), self.P(max(y1 - y0, 4)))
        box.name = self._next_name(tag)
        box.shadow.inherit = False
        tf = box.text_frame
        tf.word_wrap = True
        tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
        tf.vertical_anchor = {"top": MSO_ANCHOR.TOP, "bottom": MSO_ANCHOR.BOTTOM}.get(valign, MSO_ANCHOR.MIDDLE)
        al = {"left": PP_ALIGN.LEFT, "right": PP_ALIGN.RIGHT}.get(align, PP_ALIGN.CENTER)
        typeface = style.resolve_typeface("bold" if bold else "regular", self.font)
        hex6 = _hex6(color)
        for i, seg in enumerate(str(txt).split("\n")):
            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            p.alignment = al
            r = p.add_run()
            r.text = seg
            r.font.size = Pt(size_pt)
            r.font.bold = bold
            r.font.name = typeface
            r.font.color.rgb = RGBColor.from_string(hex6)
            rPr = r._r.get_or_add_rPr()
            ea = rPr.find(qn("a:ea"))
            if ea is None:
                ea = etree.SubElement(rPr, qn("a:ea"))
            ea.set("typeface", typeface)
        return box


def _add_vector_chart(slide, el: dict, dpi: float, default_font: str | None):
    """Vector fallback for all 7 chart kinds — renders crisp native shapes inside a GroupShape."""
    kind = str(el.get("kind") or "").strip().lower()
    x0, y0, x1, y1 = [float(v) for v in el["bbox"]]
    size_pt = float(el["size_pt"])
    text_hex = _hex6(el.get("text_color") or el.get("color") or "#1E293B")
    grid_hex = _hex6(el.get("grid_color") or "#CBD5E1")
    vb = _VecBuilder(slide, el, dpi, default_font)

    # Optional card background
    if el.get("fill") and str(el["fill"]).lower() != "none":
        ln_c = el["line"].get("color") if isinstance(el.get("line"), dict) else None
        vb.rect(x0, y0, x1, y1, fill=el["fill"], line_hex=ln_c, rounded=True, adj=0.03, tag="bg")

    pad_t = 12.0
    title_str = str(el.get("title") or "").strip()
    if title_str:
        vb.text(x0 + 12, y0 + 8, x1 - 12, y0 + 40, title_str, size_pt + 3.0, text_hex, bold=True, align="center", tag="title")
        pad_t = 46.0

    if kind == "radar":
        cats = [str(c) for c in (el.get("categories") or [])]
        slist = el.get("series") or []
        cols = _palette(el, len(slist))
        n = len(cats)
        if n < 3 or not slist:
            raise SystemExit(f"REFUSED: {el['id']} vector radar 需要 ≥3 个 categories 与 ≥1 个 series")
        max_v = float(el.get("y_max") or max((max(s.get("values") or [1]) for s in slist), default=5.0))
        min_v = float(el.get("y_min") or 0.0)
        span = max(max_v - min_v, 1e-6)
        leg_h = 30.0 if el.get("show_legend", len(slist) > 1) else 8.0
        cx = (x0 + x1) / 2.0
        cy = y0 + pad_t + (y1 - y0 - pad_t - leg_h) / 2.0
        rad = min(x1 - x0 - 150, y1 - y0 - pad_t - leg_h - 60) / 2.0
        rad = max(rad, 40.0)
        # Concentric grid polygons
        rings = int(el.get("rings", 5))
        for ri in range(1, rings + 1):
            rr = rad * ri / rings
            pts = [
                (cx + rr * math.cos(-math.pi / 2 + 2 * math.pi * k / n),
                 cy + rr * math.sin(-math.pi / 2 + 2 * math.pi * k / n))
                for k in range(n)
            ]
            vb.polygon(pts, fill=None, line_hex=grid_hex, line_pt=0.75, tag="ring")
        # Spokes + category labels
        for k, cat in enumerate(cats):
            ang = -math.pi / 2 + 2 * math.pi * k / n
            px = cx + rad * math.cos(ang)
            py = cy + rad * math.sin(ang)
            vb.line(cx, cy, px, py, color=grid_hex, width_pt=0.75, tag="spoke")
            lx = cx + (rad + 28) * math.cos(ang)
            ly = cy + (rad + 22) * math.sin(ang)
            vb.text(lx - 55, ly - 14, lx + 55, ly + 14, cat, size_pt, text_hex, bold=True, align="center", tag="cat")
        # Series polygons
        for si, s in enumerate(slist):
            c_hex = _hex6(s["color"]) if s.get("color") else cols[si]
            vals = [float(v) for v in (s.get("values") or [])]
            pts = []
            for k, v in enumerate(vals[:n]):
                frac = max(0.0, min(1.0, (v - min_v) / span))
                ang = -math.pi / 2 + 2 * math.pi * k / n
                pts.append((cx + rad * frac * math.cos(ang), cy + rad * frac * math.sin(ang)))
            vb.polygon(pts, fill=c_hex, alpha=float(el.get("fill_alpha", 0.25)), line_hex=c_hex, line_pt=2.0, tag="ser")
            for px, py in pts:
                vb.oval(px, py, 4.0, c_hex, line_hex="FFFFFF", line_pt=1.0, tag="pt")
        # Legend
        if el.get("show_legend", len(slist) > 1):
            lw = 110.0
            start_x = cx - lw * len(slist) / 2.0
            ly = y1 - 24.0
            for si, s in enumerate(slist):
                c_hex = _hex6(s["color"]) if s.get("color") else cols[si]
                sx = start_x + si * lw
                vb.rect(sx, ly, sx + 14, ly + 10, fill=c_hex, rounded=True, adj=0.2, tag="leg")
                vb.text(sx + 18, ly - 4, sx + lw - 4, ly + 14, str(s.get("name") or ""), max(8.5, size_pt - 1), text_hex, align="left", tag="legtxt")
        return vb.grp

    if kind == "pareto":
        cats, vals, cum, bar_name, cum_name = _normalize_pareto(el)
        cols = _palette(el, 3)
        bar_hex = _hex6(el["bar_color"]) if el.get("bar_color") else cols[0]
        line_hex = _hex6(el["line_color"]) if el.get("line_color") else "#F59E0B"
        thr_hex = _hex6(el.get("threshold_color") or "#DC2626")
        px0, py0, px1, py1 = x0 + 62, y0 + pad_t + 10, x1 - 62, y1 - 56
        pw, ph = max(px1 - px0, 60), max(py1 - py0, 60)
        max_v = max(float(el.get("y_max") or (max(vals) * 1.18 if vals else 10.0)), 1e-6)
        # Gridlines & axes
        for gi in range(5):
            gy = py1 - ph * gi / 4.0
            vb.line(px0, gy, px1, gy, color=grid_hex, width_pt=0.6 if gi else 1.0, tag="grid")
            vb.text(x0 + 4, gy - 10, px0 - 6, gy + 10, f"{max_v * gi / 4.0:g}", max(8.0, size_pt - 1.5), text_hex, align="right", tag="ylbl")
            vb.text(px1 + 6, gy - 10, x1 - 4, gy + 10, f"{int(round(25 * gi))}%", max(8.0, size_pt - 1.5), text_hex, align="left", tag="y2lbl")
        vb.line(px0, py0, px0, py1, color=grid_hex, width_pt=1.0, tag="yaxis")
        vb.line(px1, py0, px1, py1, color=grid_hex, width_pt=1.0, tag="y2axis")
        # Bars + x labels
        n = len(cats)
        slot = pw / n
        bw = slot * 0.56
        pts = []
        for i, (cat, v, cp) in enumerate(zip(cats, vals, cum)):
            cx = px0 + slot * (i + 0.5)
            bh = ph * (v / max_v)
            vb.rect(cx - bw / 2, py1 - bh, cx + bw / 2, py1, fill=bar_hex, rounded=False, tag="bar")
            vb.text(cx - bw / 2 - 4, py1 - bh - 20, cx + bw / 2 + 4, py1 - bh - 2, f"{v:g}", max(8.0, size_pt - 1.5), text_hex, align="center", tag="vlbl")
            vb.text(cx - slot / 2 + 2, py1 + 4, cx + slot / 2 - 2, py1 + 32, cat, max(8.0, size_pt - 1.0), text_hex, align="center", tag="xlbl")
            pts.append((cx, py1 - ph * (cp / 100.0)))
        # 80% threshold line
        thr = el.get("threshold", 80)
        if thr is not None and thr is not False:
            ty = py1 - ph * (float(thr) / 100.0)
            vb.line(px0, ty, px1, ty, color=thr_hex, width_pt=1.25, dash="dash", tag="thr")
            vb.text(px1 - 68, ty - 18, px1 - 4, ty - 2, f"{float(thr):g}%线", max(8.0, size_pt - 1.5), thr_hex, bold=True, align="right", tag="thrlbl")
        # Cumulative polyline
        for i in range(len(pts) - 1):
            vb.line(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], color=line_hex, width_pt=2.2, tag="cumln")
        for (px, py), cp in zip(pts, cum):
            vb.oval(px, py, 4.5, line_hex, line_hex="FFFFFF", line_pt=1.0, tag="cumpt")
            vb.text(px - 28, py - 20, px + 28, py - 4, f"{cp:.1f}%", max(8.0, size_pt - 1.5), line_hex, bold=True, align="center", tag="cumlbl")
        return vb.grp

    # Dedicated horizontal bar vector fallback
    if kind == "bar":
        cats = [str(c) for c in (el.get("categories") or [])]
        slist = list(el.get("series") or [])
        if not slist and el.get("values") is not None:
            slist = [{"name": "数值", "values": el["values"]}]
        cols = _palette(el, len(slist))
        px0, py0, px1, py1 = x0 + 96, y0 + pad_t + 10, x1 - 36, y1 - 40
        pw, ph = max(px1 - px0, 60), max(py1 - py0, 60)
        all_v = [float(v) for s in slist for v in (s.get("values") or [])] or [1.0]
        max_v = max(float(el.get("y_max") or max(all_v) * 1.15), 1e-6)
        min_v = float(el.get("y_min") or 0.0)
        span = max(max_v - min_v, 1e-6)
        for gi in range(5):
            gx = px0 + pw * gi / 4.0
            vb.line(gx, py0, gx, py1, color=grid_hex, width_pt=0.6 if gi else 1.0, tag="grid")
            vb.text(gx - 24, py1 + 4, gx + 24, py1 + 24, f"{min_v + span * gi / 4.0:g}", max(8.0, size_pt - 1.5), text_hex, align="center", tag="xlbl")
        n = max(len(cats), 1)
        slot = ph / n
        ns = max(len(slist), 1)
        bh = (slot * 0.68) / ns
        for i, cat in enumerate(cats):
            base_y = py0 + slot * i + slot * 0.16
            vb.text(x0 + 4, py0 + slot * i, px0 - 8, py0 + slot * (i + 1), cat, max(8.0, size_pt - 1.0), text_hex, align="right", tag="ylbl")
            for si, s in enumerate(slist):
                c_hex = _hex6(s["color"]) if s.get("color") else cols[si]
                v = float((s.get("values") or [0])[i])
                bw = pw * max(0.0, (v - min_v) / span)
                vb.rect(px0, base_y + si * bh, px0 + max(bw, 2.0), base_y + (si + 1) * bh - 2, fill=c_hex, tag="hbar")
        return vb.grp

    # Generic vector fallback for column / line
    if kind in ("column", "line"):
        cats = [str(c) for c in (el.get("categories") or [])]
        slist = list(el.get("series") or [])
        if not slist and el.get("values") is not None:
            slist = [{"name": "数值", "values": el["values"]}]
        cols = _palette(el, len(slist))
        px0, py0, px1, py1 = x0 + 58, y0 + pad_t + 10, x1 - 24, y1 - 54
        pw, ph = max(px1 - px0, 60), max(py1 - py0, 60)
        all_v = [float(v) for s in slist for v in (s.get("values") or [])] or [1.0]
        max_v = max(float(el.get("y_max") or max(all_v) * 1.15), 1e-6)
        min_v = float(el.get("y_min") or 0.0)
        span = max(max_v - min_v, 1e-6)
        for gi in range(5):
            gy = py1 - ph * gi / 4.0
            vb.line(px0, gy, px1, gy, color=grid_hex, width_pt=0.6 if gi else 1.0, tag="grid")
            vb.text(x0 + 4, gy - 10, px0 - 6, gy + 10, f"{min_v + span * gi / 4.0:g}", max(8.0, size_pt - 1.5), text_hex, align="right", tag="ylbl")
        n = max(len(cats), 1)
        slot = pw / n
        if kind == "line":
            for si, s in enumerate(slist):
                c_hex = _hex6(s["color"]) if s.get("color") else cols[si]
                pts = [(px0 + slot * (i + 0.5), py1 - ph * ((float(v) - min_v) / span)) for i, v in enumerate(s.get("values") or [])]
                for i in range(len(pts) - 1):
                    vb.line(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], color=c_hex, width_pt=2.2, tag="ln")
                for px, py in pts:
                    vb.oval(px, py, 4.0, c_hex, line_hex="FFFFFF", line_pt=1.0, tag="pt")
            for rl in (el.get("reference_lines") or []):
                ry = py1 - ph * ((float(rl["value"]) - min_v) / span)
                rc = _hex6(rl.get("color") or "#DC2626")
                vb.line(px0, ry, px1, ry, color=rc, width_pt=1.3, dash=str(rl.get("dash") or "dash"), tag="ref")
                if rl.get("label"):
                    vb.text(px1 - 95, ry - 18, px1 - 2, ry - 2, str(rl["label"]), max(8.0, size_pt - 1.5), rc, bold=True, align="right", tag="reflbl")
        else:
            ns = max(len(slist), 1)
            bw = (slot * 0.7) / ns
            for i in range(n):
                base_x = px0 + slot * i + slot * 0.15
                for si, s in enumerate(slist):
                    c_hex = _hex6(s["color"]) if s.get("color") else cols[si]
                    v = float((s.get("values") or [0])[i])
                    bh = ph * max(0.0, (v - min_v) / span)
                    vb.rect(base_x + si * bw, py1 - bh, base_x + (si + 1) * bw - 2, py1, fill=c_hex, tag="bar")
        for i, cat in enumerate(cats):
            cx = px0 + slot * (i + 0.5)
            vb.text(cx - slot / 2 + 2, py1 + 4, cx + slot / 2 - 2, py1 + 30, cat, max(8.0, size_pt - 1.0), text_hex, align="center", tag="xlbl")
        return vb.grp

    if kind == "pie":
        cats = [str(c) for c in (el.get("categories") or [])]
        vals = [float(v) for v in (el.get("values") or ((el.get("series") or [{}])[0].get("values") or []))]
        cols = _palette(el, len(cats))
        tot = sum(vals) or 1.0
        # Place pie on left 60% and crisp non-overlapping legend column on right 40%
        leg_w = min(max((x1 - x0) * 0.34, 150.0), 220.0)
        pie_w = max((x1 - x0) - leg_w - 16.0, 120.0)
        cx = x0 + 16.0 + pie_w / 2.0
        cy = y0 + pad_t + (y1 - y0 - pad_t - 12.0) / 2.0
        rad = max(min(pie_w, y1 - y0 - pad_t - 20.0) * 0.44, 42.0)
        ang = -math.pi / 2.0
        for i, (cat, v) in enumerate(zip(cats, vals)):
            sweep = 2 * math.pi * (v / tot)
            steps = max(8, int(round(sweep / (math.pi / 18))))
            pts = [(cx, cy)] + [(cx + rad * math.cos(ang + sweep * k / steps), cy + rad * math.sin(ang + sweep * k / steps)) for k in range(steps + 1)]
            vb.polygon(pts, fill=cols[i], line_hex="FFFFFF", line_pt=1.5, tag="slice")
            ang += sweep
        if el.get("doughnut"):
            hr = rad * (float(el.get("hole_size", 55)) / 100.0)
            vb.oval(cx, cy, hr, el.get("hole_fill") or "#FFFFFF", tag="hole")
            if el.get("center_text"):
                vb.text(cx - hr, cy - 22, cx + hr, cy + 6, str(el["center_text"]), size_pt + 6, text_hex, bold=True, align="center", tag="kpi")
            if el.get("center_subtext"):
                vb.text(cx - hr, cy + 6, cx + hr, cy + 28, str(el["center_subtext"]), max(8.5, size_pt - 1), "#64748B", align="center", tag="kpisub")
        # Right-side structured legend (zero overlap even for tiny 2% slices)
        lx = x1 - leg_w - 10.0
        row_h = min(30.0, (y1 - y0 - pad_t - 24.0) / max(len(cats), 1))
        start_y = cy - row_h * len(cats) / 2.0
        for i, (cat, v) in enumerate(zip(cats, vals)):
            ry = start_y + i * row_h
            vb.rect(lx, ry + row_h / 2 - 6, lx + 12, ry + row_h / 2 + 6, fill=cols[i], rounded=True, adj=0.3, tag="pleg")
            vb.text(lx + 18, ry, x1 - 12, ry + row_h, f"{cat}  {v / tot * 100:.1f}%", max(8.5, size_pt - 0.5), text_hex, align="left", tag="plbl")
        return vb.grp

    # Scatter vector fallback
    slist = el.get("series") or []
    cols = _palette(el, len(slist))
    px0, py0, px1, py1 = x0 + 56, y0 + pad_t + 10, x1 - 24, y1 - 46
    pw, ph = max(px1 - px0, 60), max(py1 - py0, 60)
    xs = [float(p[0]) for s in slist for p in (s.get("points") or [])] or [0.0, 1.0]
    ys = [float(p[1]) for s in slist for p in (s.get("points") or [])] or [0.0, 1.0]
    xmin, xmax = float(el.get("x_min", min(xs))), float(el.get("x_max", max(xs)))
    ymin, ymax = float(el.get("y_min", min(ys))), float(el.get("y_max", max(ys)))
    xspan, yspan = max(xmax - xmin, 1e-6), max(ymax - ymin, 1e-6)
    vb.line(px0, py1, px1, py1, color=grid_hex, width_pt=1.0, tag="xaxis")
    vb.line(px0, py0, px0, py1, color=grid_hex, width_pt=1.0, tag="yaxis")
    for si, s in enumerate(slist):
        c_hex = _hex6(s["color"]) if s.get("color") else cols[si]
        for pt in (s.get("points") or []):
            px = px0 + pw * ((float(pt[0]) - xmin) / xspan)
            py = py1 - ph * ((float(pt[1]) - ymin) / yspan)
            r = max(4.0, min(22.0, float(pt[2]) * 0.4)) if (el.get("bubble") and len(pt) > 2) else 5.0
            vb.oval(px, py, r, c_hex, line_hex="FFFFFF", line_pt=1.0, tag="pt")
    return vb.grp


def add_chart(slide, el: dict, dpi: float, default_font: str | None = None):
    """Unified entry point called by build.py for containers with type='chart'."""
    kind = str(el.get("kind") or "").strip().lower()
    if kind not in CHART_KINDS:
        raise SystemExit(f"REFUSED: {el.get('id')} 图表 kind={kind!r} 不在白名单 {sorted(CHART_KINDS)}")
    mode = str(el.get("render_mode") or "native").strip().lower()
    if mode not in CHART_RENDER_MODES:
        raise SystemExit(f"REFUSED: {el.get('id')} render_mode={mode!r} 不在白名单 {sorted(CHART_RENDER_MODES)}")
    if mode == "vector":
        return _add_vector_chart(slide, el, dpi, default_font)
    return _add_native_chart(slide, el, dpi, default_font)
