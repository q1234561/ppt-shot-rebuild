---
name: ppt-shot-rebuild
description: 把 PPT 截图和已栅格化的幻灯片重建为可编辑 PowerPoint。用于用户提供单页或多页截图并要求保留原有内容、版式与对象级编辑能力的任务。
---

# 截图转可编辑 PPT（单页精做 + 子任务隔离线路）

**目标**：把 PPT 截图逐页重建为对象级可编辑、边缘干净、排版精准对齐原图的 `.pptx`（默认字体**微软雅黑**，可在 `spec.json` 顶层 `font` 指定安全黑体）。
**素材边界**：**仅重建前景元素（文字、表格、矢量形状与透明独立素材），不还原画布背景**（背景留白供套用母版）。带圆底的图标必须拆为「原生 `ellipse` 圆底 + 透明内部图形」，禁止用 `circle` 整圆抠图替代可拆层图标；整页截图及其分块拼贴禁止作为成品。
**线路约束**：**只保留单页精做线路，严禁在一个上下文里批量生成多页 `spec.json` 或跳过逐页实测与叠图目检。** 多页任务必须先锁母版、再为每一页派发独立子任务完成单页精做与双图目检，最后经跨页校验合并。

> **跑单页前先读 [`验收口径速查.md`](验收口径速查.md)**（判据细节按需查阅下方参考文档）。

```bash
# 跨平台运行约定（Windows 可替换为 venv 的 python.exe）
python3 "$SKILL_ROOT/scripts/..."
```

---

## 单页精做流程（4 步）

| 步 | 目标 | 核心命令 | 过关条件 / 产物 |
|---|---|---|---|
| **1. 实测源图** | 逐页获取精确 `bbox`、字号与十六进制色值 | `probe.py batch`（`extract.py` 可选） | 写入 `$PAGE_DIR/spec.json`（禁止肉眼估色/估框） |
| **2. 预检与渲染** | 消除文本溢出、缺字段并生成首次成品 | `spec_lint.py` + `cycle.py --mode preview` | 0 条溢出/错误，生成 `look/rendered.png` 与 `overlay.png` |
| **3. 叠图精修与验收** | 对照原图逐项修正错位、字宽与抠图残边 | 改 `spec.json` + `cycle.py --mode delivery` | `ready`（`5/5` 全过）且**目检 `rendered.png` 与 `overlay.png` 无误** |
| **4. 合并交付（多页）** | 全部单页子任务过关后先查对齐再正式合并 | `roles.py --sync --check` + `impose.py --check` + `deck.py --root` | 角色与规范零冲突，合并后在桌面 PowerPoint 逐页复核 |

---

### 多页前置（仅多页任务）：先锁母版，再派发单页子任务

多页项目开工前，主任务必须先完成以下两件事，再为每一页开独立子任务：

1. **抽样固化全局规范与导航/标题模板**：取 1~2 页代表页，用 `probe.py` 实测并在根目录 `visual.json` 锁死整套共用规范：`global.font`、字号档位 `type.scale`、内页主/副标题统一规格（`global.title` / `global.subtitle`，显式写 `size_pt`/`color`/`y0` 或 `bbox`/`weight`，可配 `skip_pages` 豁免封面）、通用顶部导航条坐标与样式（含 `bar_style`、`pill_style` 与 `item_style` 的 `size_pt`/`weight`/`active_color`/`inactive_color`；独立标签导航可用 `bar_style: {"fill": "none", "line": null}` 作透明对齐框）以及页脚样式（`global.footer` 的 `y0`/`size_pt`/`color`）与跨页复用件（`shared_objects`；`deck.json` 的 `div` 角色仅限导航栏内竖向分隔线），并在根目录创建 `deck.json`（`cycle.py` 会按标准命名自动推断角色）。
2. **一页一子任务隔离执行（分批并发）**：严禁在主任务或单个子任务里同时处理多页；超 8 页的整套任务须**按每批 4~6 页（单批 ≤8 页）分批派发**，避免触达云端并发上限与回调丢包。每个子任务只接收「当前页 `reference.png` + 只读的 `visual.json` / 母版坐标」，独立走完下方步骤 1~3，并将**双图目检结论**随单页 `out.pptx` 一并交回主任务。

---

### 步骤 1　逐页实测坐标、字号与色值

对当前页源图通看一遍，明确阅读顺序、原生对象（文字/表格/形状/线条）与必须保留为独立透明素材的复杂主体（页眉/页脚「徽标 + 品牌字」组合 Logo 可整体抠成单个透明底素材，详见 [`references/assets.md`](references/assets.md)）。行内高亮用同一文本框的 `runs`。独立素材统一放在 `spec.json` 的 `assets` 段（`type: "image"`）。

* **全页骨架 + 一次批量实测（推荐主路，严禁对全页数十个元素逐个调单框 CLI）**：
  1. 对照 `reference.png`（可选先跑 `scripts/extract.py --image "$PAGE_DIR/reference.png" --out "$PAGE_DIR/spec.draft.json"` 拿画布与初稿；若沙盒未装 `rapidocr_onnxruntime` 可直接跳过，按图写全页骨架），一次性把本页所有 `containers`（含圆底拆层 `ellipse` 与 `nav_template`）、`assets`（含 `mask` 与粗框）及 `elements`（准确中文与粗框）写入 `$PAGE_DIR/spec.json`；需自动实测的色值/字号可填 `"auto"` 或留空。
  2. 运行一次 `probe.py batch --write` 批量完成容器吸边、十六进制色值与字号实测并回写 `spec.json`：
     ```bash
     python3 "$SKILL_ROOT/scripts/delivery/probe.py" batch --image "$PAGE_DIR/reference.png" --spec "$PAGE_DIR/spec.json" --write --json "$PAGE_DIR/probe.batch.json"
     ```
  3. **仅对告警项做局部补测**：只对 `batch` 提示弱边/双峰歧义或 `overlay.png` 目检发现偏框的少数对象，再调用 `probe.py edges`、`probe.py color` 或 `probe.py text` 精调（禁止肉眼估色或凭印象写框）。
* **写 `spec.json` 规范**：按需查阅 [`references/spec.md`](references/spec.md)（必填字段、20 种预设形状与弧形角度参数、表格三前提、7 类数据图表 `type:"chart"`、鱼骨图/甘特图/PDCA 1:1 复刻写法、字号公式）与 [`references/assets.md`](references/assets.md)（8 种 `mask` 选型、圆底拆层规则与 `assetcheck` 判据）。

### 步骤 2　预检与渲染

* **写完 `spec.json` 先做 0.2s 预检**：单行文本框右边界按容器安全内边距留足余量（勿紧贴原图墨迹右缘）；跑 `cycle.py` 前先执行 `spec_lint.py` 一次消除文本溢出：
  ```bash
  python3 "$SKILL_ROOT/scripts/delivery/spec_lint.py" --spec "$PAGE_DIR/spec.json"
  python3 "$SKILL_ROOT/scripts/delivery/cycle.py" --page "$PAGE_DIR" --mode preview
  ```
* **跨平台渲染**：`renderd.py` 在 Windows 下优先调用 PowerPoint COM（`pywin32`），在 Linux/macOS 或无 COM 环境下自动回落到 LibreOffice（`soffice`） + `pdftoppm` 导出同尺寸 PNG。
* **字距微调边界**：`letter_spacing_pt` 默认 0，允许在 `[-0.8, +2.0]pt` 安全区间内微调标题/胶囊字宽以贴合原图（超界会被 `spec_lint` 拦截，禁止靠极端字距硬凑）。

### 步骤 3　叠图精修与单页正式验收

```bash
python3 "$SKILL_ROOT/scripts/delivery/cycle.py" --page "$PAGE_DIR" --mode delivery
```

* **`ready` 只是必要条件，不是充分条件**：每次跑完后**必须同时打开 `look/rendered.png` 与 `look/overlay.png`（红青双色叠图）**对照 `reference.png` 逐项目检：
  1. 独立素材是否真实渲染出来（严禁出现 `verdict` 通过但漏图的情况）；
  2. 容器几何外形（斜边 `parallelogram` / 梯形 `trapezoid` / 圆角不得降级为普通矩形）与相对位置比例（结合终端 `[drift]` 提示修正 >12px 偏移）；
  3. 独立素材主体完整性（无切边、`asset_guard` I2 边界 α 不饱和、无原底色残边）；
  4. 渐变填充（`gradient`）与圆底图标是否已拆层（**默认不生成 `shadow` 与 `glow`，无需估算阴影与光晕参数**）；
  5. 中英混排紧密度与页脚/正文是否异常折行或压图。
* 发现偏差按故障来源直接修该页 `spec.json`（修改已有素材的 `mask` 或 `bbox` 后直接重跑即可自动按参数哈希重抠；仅手工替换外部图片时需加 `--adopt-assets`）。**分段重跑（`--only`）不写 `verdict.json`，禁止把分段结果当作交付结论。**

### 步骤 4　合并与交付

* **单页任务**：直接交付当前页通过 `delivery` 验收且完成双图目检的 `out.pptx`。
* **多页任务**：仅在全部单页子任务都已完成 `delivery` 验收与双图目检后，先校验跨页角色对齐，再由 `deck.py --root` 正式合并：
  ```bash
  python3 "$SKILL_ROOT/scripts/roles.py" --deck "$DELIVERY_ROOT/deck.json" --root "$DELIVERY_ROOT" --sync --check
  python3 "$SKILL_ROOT/scripts/impose.py" --deck "$DELIVERY_ROOT/deck.json" --visual "$DELIVERY_ROOT/visual.json" --root "$DELIVERY_ROOT" --check
  python3 "$SKILL_ROOT/scripts/delivery/deck.py" --root "$DELIVERY_ROOT" --out "$FINAL_PPTX" --strict
  ```
* 交付时必须说明原生对象、独立图片及明显的近似或省略；若在 Linux 沙盒下渲染预览，提示用户在桌面 PowerPoint 中最终复核微软雅黑字体宽度。
