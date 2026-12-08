# 正式交付判据与边界

## 裁决出口（`_check/verdict.json`）

* **5 条布尔**全为 `true` 才算判据通过：`text_ok`、`text_is_text`、`in_canvas`、`no_missing`、`renders`。
* `deliverable`（`ready` / `rework` / `reject`）和退出码记录自动检查结果。五条布尔主要核验 PPT 与制作配置是否一致。用 `_check/cycle.json` 的 `reference_review` 查看覆盖状态，并对照原图目检。
* `--only` 分段跑**不写 `verdict.json`**，且会把已有 `verdict.json` 改名为 `verdict.stale.json`，分段结果绝不能充当交付结论。

## 关键检查与已知边界

* **整页贴图兜底（`editability`）**：代码同时检测单张图覆盖画布 ≥85%、多图并集覆盖画布 ≥85%（防分块拼贴绕过）及原生表格可编辑性。
* **漏块检查（`coverage`）**：基于参考图墨迹减去**成品 PPTX 里实际存在**的 `spec` 对象框（读取 `--spec` 与 `--pptx`）及人工白名单 `coverage_whitelist.json`。
  * 四态：`pass`（无残差）/ `fail`（有白名单仍有残差，阻塞）/ `unproven`（无白名单或未覆盖，显示「待确认」，不阻塞）/ `error`（执行错误或显式成品不可读，阻塞）。
  * 白名单内容变更会使旧的 `page_inputs_digest` 失效，正式合并时必须重验。
  * 背景取样会避开成品中的前景对象框。白名单只用于已核实的背景残差。
* **仅重建前景**：不生成/校验画布背景，独立素材统一要求透明底抠图。
* **硬边界**：
  1. 不调用生图模型、不生成/导入 SVG、不做像素相似度判据（SSIM / MAE）。
  2. 不还原画布背景。参与构图的照片或插画单独从原图分离为透明底并放到内容下方，清除旧文字、卡片和其他重建对象的残影。
  3. 明显的近似可在 `inventory` 记录 `approx_of` 与 `gaps`，其中 `gaps` 为字符串数组。

## 常见阻塞开关

* 新增或修改手工素材后，先目检，再用 `--adopt-assets` 采纳当前文件和摘要。缺失的手工文件应恢复；有意改走自动抠图时移除该素材的 `src`。
* 需要忽略所有缓存强制重建：加 `--force`；若修改了 `spec.json` 中已有素材的 `mask` 或 `bbox` 参数，`asset_gen_key` 会自动检测参数变化并重抠该素材，无需手动删除 `override.json`。
* 仅在 `--mode delivery` 整跑且 `state == "ready"` 结束时，自动把 `override.json` 的收敛值原子写回 `spec.json`（原文件另存一次 `spec.baseline.json`）。

## 多页正式合并与对齐

* `deck.json` 与 `visual.json` 必须放在整套根目录（技能内无默认配置兜底）。
* 多页项目须先锁 `visual.json` 与母版骨架，再分批（每批 4~6 页，单批 ≤8 页）为每一页开独立子任务逐一通过 `delivery` 整跑与 `rendered.png`/`overlay.png` 双图目检；全部过关后依次运行 `roles.py --deck <整套>/deck.json --root <整套> --sync --check`、`impose.py --deck <整套>/deck.json --visual <整套>/visual.json --root <整套> --check`，再由 `deck.py --root <整套> --out <目标.pptx>` 正式合并（已移除 `--draft` 与 `--pages` 绕过入口）。
* 交付说明写清原生对象、独立图片和可见的近似或省略。
