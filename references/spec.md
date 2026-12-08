# `spec.json` 与字号规范

## 基本字段

* **文字块**放在 `elements`，填 `type: "text"`、`bbox`、`text`、`color`、`size_pt`。
* **字体与字距**：默认字体为**微软雅黑**（防 Windows 打开回退宋体），可在 `spec.json` 顶层 `font` 指定目标环境可用的通用黑体；`letter_spacing_pt` 默认 0，允许在 `[-0.8, +2.0]pt` 安全区间内微调字宽贴合原图（超界会被 `spec_lint` 拦截）。
* **层序**：默认 容器 100 / 图片 200 / 文字 300，同层按 `spec` 数组先后渲染；需覆盖时显式写 `z_index`。
* **容器预设形状**（字段名 `shape`，共 20 种预设 + 2 类）：`rect` / `rounded_rect` / `ellipse` / `chevron` / `right_arrow` / `left_arrow` / `up_arrow` / `down_arrow` / `diamond` / `parallelogram` / `trapezoid` / `donut` / `block_arc` / `pie` / `triangle` / `pentagon` / `hexagon` / `left_brace` / `right_brace` / `callout`，另加 `freeform`（`points`）与 `line`（`p:cxnSp`）。倒梯形可配 `flip_v: true`（只翻几何不反转渐变）；连线写 `line`，不拿 0 高矩形凑；斜线（如鱼骨大骨）加 `allow_diagonal: true`；正式验收会拒绝未知形状。
* **原生表格三前提**：① 放在 `containers` 段；② 必须给 `size_pt`；③ 写 `type: "table"`（字段 `rows`/`cols`/`cells`，默认无框线，需框线写 `borders: true`；支持表/列/行/单元格级 `fill`、`col_fills`、`row_fills`、`align`、`col_aligns`、`valign`）。
* **数据图表（`type: "chart"`）**：放在 `containers` 段，必填 `bbox`、`size_pt`、`kind`（7 种：`radar` / `pareto` / `column` / `bar` / `line` / `pie` / `scatter`）。所有颜色、字号、字体、坐标范围均按原图实测传入覆盖。可选 `render_mode`：`"native"`（默认，真实 OOXML 图表 + 内嵌 Excel，双击可改数，支持 `deck.py` 多页合并）或 `"vector"`（原生矢量编组，遇到异形样式或 LibreOffice 边距偏差时切换以 1:1 贴边）。
  * `radar`：支持 `radar_style`（`filled` / `markers` / `standard`）、`fill_alpha`、`y_min` / `y_max`。
  * `pareto`：传 `categories` + `values`（可选 `auto_sort: true`、自定义 `cumulative`、`threshold: 80` 基准线、`bar_color` / `line_color` / `threshold_color`），自动生成双轴柱状 + 累计百分比折线组合图。
  * `column` / `bar`：支持 `stacked: true | "percent"`、`gap_width`、`vary_colors`。
  * `line`：支持 `smooth`、`markers`、`reference_lines: [{"value", "label", "color", "dash"}]`（可作推移图 / SPC 控制图目标线与 UCL/LCL）。
  * `pie`：支持 `doughnut: true`、`hole_size`、`show_percent`、`center_text` / `center_subtext`（矢量模式支持中心 KPI）。
  * `scatter`：传 `series: [{"name", "points": [[x, y], ...]}]`，设 `bubble: true` 且点为 `[x, y, r]` 即为气泡图。
* **鱼骨图 / 甘特图 / PDCA / 仪表盘 1:1 照图复刻写法**（严禁套固定模板改变客户原图版式，一律按原图实测坐标拼原生对象）：
  * **鱼骨图**：主骨用 连线 `line`（加 `tail: "triangle"`）或 `right_arrow`，鱼头用 `rounded_rect` / `chevron` / `freeform`，倾斜大骨用 连线 `line` + `allow_diagonal: true`，水平中小骨用 `line`，所有文字放在 `elements` 按实测坐标精准对齐。
  * **甘特图**：底板用 `type: "table"`（或 `rect` + `line` 网格），进度条用 `rounded_rect`（`capsule: true`，设 `z_index: 150` 叠在表格之上），里程碑用 `diamond`。
  * **PDCA 闭环 / 半圆仪表盘**：直接用 `shape: "block_arc"`（或 `pie`）并传入原图实测的 `start_deg`、`end_deg`、`thickness`，配合 `elements` 文本与外围卡片 1:1 复刻。
* **`gradient_angle`**：0=左→右，90=上→下，45=左上→右下，315=左下→右上。

## 同一文本框里的不同样式

`runs` 可选。各段的 `text` 按顺序拼接，必须与文字块的 `text` 完全一致。行内可覆盖 `color`、`weight`、`size_pt`，其余样式继承文字块。用 `\n` 表示换行。溢出检查按各段样式估宽，混合样式的溢出由制作者调整版式或字号。

```json
{
  "id": "goal", "type": "text", "bbox": [288, 152, 1030, 182],
  "text": "构建个体化护理模式", "size_pt": 14.8, "color": "#0B2C5C",
  "runs": [
    {"text": "构建"},
    {"text": "个体化", "weight": "bold", "color": "#007DF3"},
    {"text": "护理模式"}
  ]
}
```

## 字号定稿口径

字号是**排版决策**，不按墨高、墨宽或总宽反解（反解会把中英文墨高差与字距差算进字号）：

1. **换算公式**：`size_pt = (pitch_px / 1.20) × 72 / dpi`（`LINE_EM = 1.20`，`dpi` 取自 `spec.canvas`）。
2. **多字块校验**：同字号 ≥ 2 行的块可用 `pitch` 校验，与参考差 ≤ 3% 即过。
3. **正文吸档**：整套视觉规范写在根目录 `visual.json`（`type.scale`、`type.cap_pt`、`type.max_snap_pt`、`global.nav`、`global.footer`）。`cycle` 的 `normalize` 阶段会在 `plan` 前自动把 ≤ `cap_pt` 的正文字号吸到最近档位（超 `max_snap_pt` 报离群），之后由 `spec_lint` 检查是否溢出。

## `token` 写法

* 值写成**整串** `"{组.名}"`（如 `"{palette.ink}"`），禁止拼串（如 `"{size}/2"`），未知 token 直接报错。
* `spec_lint --bare` 只读 raw（`expand=False`），`build` 才消费展开视图，防止闸门自毁。

## 常用字段速查

| 字段 | 作用 | 取值 / 内部换算 |
|---|---|---|
| `capsule` | 圆角矩形变胶囊 | `true` → `adjustments[0]=0.5`，此时 `radius_px` 失效 |
| `radius_px` | 圆角半径（页面像素） | `adj = min(0.5, radius_px / min(w, h))`，默认 0.08 |
| `start_deg` / `end_deg` / `thickness` | `block_arc` / `pie` 弧形角度与环宽 | 角度单位为度（顺时针 0=3点/90=6点/180=9点/270=12点），`thickness` 取 `0.02~0.5` |
| `allow_diagonal` | 放行斜线（如鱼骨大骨） | 连线 `line` 设为 `true` 时不被 `spec_lint` 报歪斜 |
| `gradient` + `gradient_pos` | 多档渐变 | ≥3 档必须给递增 `0~1` 的 `gradient_pos` |
| `glow` / `shadow` | 可选特效（**默认省略不写**） | 常规卡片用渐变 + 细描边 `line` 即可；默认清空 `effectRef` 防止渲染出灰影 |
| `adj` | 形状比例调整 | `right_arrow`/`left_arrow`/`up_arrow`/`down_arrow` 用 `[尾高÷总高, 头长÷总宽]`；`parallelogram`/`trapezoid`/`donut` 用单值 `0~0.5` |
| `flip_v` / `flip_h` | 几何翻转 | `true` 时写入 `flipV`/`flipH`（只翻转几何，不反转渐变方向，适合倒梯形） |
| `z_index` | 覆盖层序 | 越小越靠下 |
| `letter_spacing_pt` | 字距 | 默认 0，安全区间 `[-0.8, +2.0]pt` |
| `covers_text` | 经确认的前景图压字豁免 | 在 `inventory.json` 对应行写 `locked` + `locked_reason`。位于文字下方的图片直接按层序处理 |
| `line` | 描边 | `{color, width_pt, alpha, dash, head, tail}`，`alpha` 推荐 `0~1`（兼容 `1~100`）；`dash` 常用 `dash` / `sysDot` / `lgDash`（支持 8 种 OOXML 原值） |

## 画布与旋转框约定

* **`canvas`**：填 `w_px`、`h_px`、`dpi`（`width_in` / `height_in` 可选，缺省由 `build.py` 自动按 `w_px / dpi` 推算）。
* **画布背景**：本技能仅重建前景元素，不生成幻灯片背景（默认纯白无填充，便于套用母版）；旧 `spec.json` 若含 `background` 字段将被忽略。
* **`rotation`**：单位为度（顺时针 `0~360`）。对旋转 `90` / `270` 度的竖排文字，`bbox` 需写**未旋转前的横向文本框**（居中于目标位置），否则 `spec_lint` 会按窄宽误报溢出。

## 多页 `visual.json` 导航模板约定

`impose.py` 读取根目录 `visual.json` 时，除 `type.scale` 与 `global.nav`（`x0`/`y0`）、`global.footer`（`y0`）外，还支持通过 `nav_template` 跨页锁定整套导航坐标：
- `nav_template.bar_bbox`（或 `nav_template.nav_bar.bbox`）：锁定 `nav_bar` 四边。
- `nav_template.items`（含 `text`、`bbox`、`pill_bbox`）：按导航文字匹配锁定各标签坐标及激活态 `nav_pill` 横纵坐标。
- `nav_template.dividers`（含 `id`、`x`、`y1`、`y2`）或 `div_y0`/`div_y1`：锁定每条分隔线坐标。

- `global.font`（推荐多页必填）：锁定整套默认字体族（如 `"Microsoft YaHei"`），自动回写每页顶层 `font`。
- `global.title` / `global.subtitle`（推荐多页必填，支持 `skip_pages` 豁免封面页，兼容 `01` 与 `page_01`，默认匹配 `title`/`main_title`/`page_title`/`slide_title`/`header_title` 及 `subtitle`/`subtitle_text`/`sub_title`/`page_subtitle`/`subtitle_pill_text`，也可通过 `ids` 自定义）：锁定内页主标题与副标题的 `size_pt`、`color`、`bbox`/`y0`、`weight`、`align`、`valign`。
- `global.footer`（可选）：除 `y0`（支持 `force: true` 强制对齐）外，还支持锁定 `size_pt`、`color`、`weight`、`align`。
- `nav_template.bar_style` / `pill_style` / `item_style`（推荐多页必填）：跨页锁定导航外框与激活胶囊样式（`capsule`、`fill`/`gradient`、`line: null` 去描边），以及导航文字的 `size_pt`、`weight`（或 `active_weight`/`inactive_weight`）、`align`、`valign`、`active_color`、`inactive_color`。
