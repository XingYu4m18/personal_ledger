# 个人账本维护与接手指南（AGENTS.md）

> 本文档合并了早期需求演进总结与项目接手维护规范，作为每次需求变更、问题排查与 AI 接手开发的唯一入口文档。

---

## 一、项目概况与本地运行

- **技术栈**：Windows、Python 3.12、PySide6、openpyxl、SQLite（Qt 自绘图表，无 matplotlib/pandas/numpy 运行时依赖）。
- **页面结构**：左侧固定侧边栏 + 右侧页面栈，包含「数据导入」「账单明细」「规则管理」「统计分析」四个核心页面，以及导入前核对弹窗（`ImportPreview`）。
- **首次配置**：详见 [README.md](README.md)。
- **开发运行**：
  ```powershell
  .\.venv312\Scripts\python.exe main.py
  ```
- **快速启动**：`双击运行.bat` 会自动优先启动 `output/` 中最新构建目录的 `个人账本.exe`（跳过编译过程，启动迅速），若 `output/` 下无可执行文件则退回运行 `main.py`。

---

## 二、目录结构与数据约定（重要）

```text
记账/
├─ src/                  # 全部应用源代码（原 app/）
├─ data/                 # 唯一本地数据目录（账本 SQLite、规则 custom_rules.json、列配置 table-layout.ini）
├─ output/               # 各版本构建结果目录与发布归档（原 dist/ 与 releases/ 合并）
├─ 原始账单/             # 用户导出的微信 (.xlsx) 与支付宝 (.csv) 原始账单归档
├─ .venv312/             # Python 3.12 虚拟环境
├─ main.py               # 程序入口
├─ build.ps1             # PyInstaller 打包脚本（输出到 output/）
└─ 双击运行.bat          # 跳过编译快速启动脚本
```

1. **统一本地账本机制（`src/portable.py`）**：
   - 在项目仓库内运行（无论是源码 `main.py` 还是 `output/<版本>/个人账本.exe`），统一读写项目根目录下的 `data/`，账本（`ledger.sqlite3`）、规则（`custom_rules.json`）与列配置（`table-layout.ini`）集中存放，不再分裂为多份账本。
   - 若将构建目录或 ZIP 解压发布到项目外部任意独立目录，程序会自动降级为便携模式，读写可执行文件同级的 `data/`。
2. **安全红线**：`原始账单/`、`data/`、`output/` 均留在用户本地（已在 `.gitignore` 中忽略）。清理或重命名旧目录前务必核实是否仍有未迁出的用户账本。

---

## 三、代码架构与入口

- **`main.py`**：程序入口；配置 `QSS` 样式与 `light_palette()`，安装全局滚轮缓动 `ScrollInstaller`，准备 `data/` 并启动 `MainWindow`。
- **`src/models.py`**：定义 `Transaction` 数据模型、默认消费分类 `DEFAULT_CATEGORIES`、合并去重键 `unique_key()`、退款判定 `is_refund_record`、统计方向 `accounting_direction` 与净额 `net_amount`。
- **`src/parser/`**：`base.py` 自动识别平台并分发；`wechat_parser.py` 解析微信支付 `.xlsx`；`alipay_parser.py` 解析支付宝 `.csv`（含编码探测与撤销/取消/失败状态预处理）。
- **`src/ledger.py`**：账单导入汇总（`import_bills`，重复流水保留既有手动分类与人工退款关联）、日期区间过滤（`in_period`）与支出分组统计（`expense_totals`）。
- **`src/refunds.py`**：退款关联（`reconcile`、`manual_candidates`），保留付款与退款各自原始记录；支持单号关联、微信等额+文字佐证匹配，歧义候选保留待核对状态并允许人工匹配。
- **`src/transfers.py`**：本人银行卡与微信/支付宝钱包划转识别（`apply_transfers`、`transfer_card`），识别后标记 `own_card` 并从收支统计中排除。
- **`src/database.py` / `src/storage.py` / `src/portable.py`**：
  - `LedgerDatabase` 使用 SQLite 单事务保存流水与规则配置（含 `revision` 乐观并发检查）。
  - `storage.py` 提供流水去重排序（`merge_transactions`）、概览统计（`summary_stats`）以及 CSV / 多 Sheet Excel 导出。
  - `portable.py` 统一解析工作区根目录或独立发布目录下的 `data/` 路径。
- **`src/rules/`**：
  - `schema.py` 定义规则结构与配置读写（新用户默认仅含基础分类名，规则与映射为空，个人关键词、银行卡及分类映射只写入用户数据）。
  - `engine.py` 实现分类兜底链：**手动指定 > 启用规则（按优先级降序） > 微信交易类型映射 > 支付宝平台分类映射**。
- **`src/ai/`**（可选 AI 助手层，纯标准库 `urllib`，零额外依赖，不替代规则引擎）：
  - `config.py`：`AIConfig`（含 `provider`: `openai` / `anthropic`）、`AI_PRESETS`（Claude 原生 / OpenAI / DeepSeek / Gemini / OpenRouter / 通义千问 / Ollama / 自定义）及 `data/ai_config.json` 独立读写（与 `custom_rules.json` 分离，避免导出规则泄露密钥）。
  - `client.py`：双协议客户端——OpenAI 兼容 `/chat/completions` 与 Anthropic 原生 `/v1/messages`（`x-api-key`、`anthropic-version: 2023-06-01`、顶层 `system` 字段与 `content` 文本块拼接）、`response_format` 400 自动回退、错误脱敏与连接测试。
  - `classifier.py`：仅筛选未被本地规则/平台映射/手动分类命中的支出，分批请求并严格校验 JSON 建议；提供 `promote_suggestion_to_rule` 一键提升为持久化本地规则。
  - `analyzer.py`：构建脱敏月度/区间聚合摘要（分类占比、Top 商家、异常大额/涨幅分类、疑似订阅与环比变化，剔除卡号/单号/账号），生成可读 Markdown 分析报告。
- **`src/ui/`**：
  - `ai_dialog.py`：`AIWorker` 后台请求线程、`AISettingsDialog`（预设/测试连接/显隐密钥）与 `AIAnalysisDialog`（Markdown 报告与可展开聚合摘要透明核对）。
  - `main_window.py`：主窗口、侧边导航与核心数据流（导入预览入账、重分类、删除、保存规则、导出）。
  - `import_page.py` / `import_preview.py`：拖拽/选择文件入队；`ImportPreview` 在独立流水与规则副本上实时核对分类并确认入账。
  - `table_page.py`：账单明细表（`TransactionModel`）、关键字/分类/方向/双月日期/高级正则与金额区间筛选、多选同步、批量归类与带确认删除、右键快捷建规与微信退款人工匹配。
  - `rules_page.py`：规则增删改查、启用勾选即时重分类、顺序调整与快捷键（`Alt+Up`/`Alt+Down`/`Delete`）、右键菜单、命中查看弹窗（`MatchViewDialog`）、规则测试、分类与银行卡管理、未分类支出对照表与高亮动画。
  - `stats_page.py` / `charts.py`：统计分析页与 Qt 自绘图表（`Chart`：月度支出折线图与支出占比环形图），支持悬停提示、按时间段筛选分类与商家排行，以及点击数字卡/图表/分类跳转明细页。
  - `date_range.py`：双月并排日期区间选择器（`DateRangeDialog`，支持整月选择与悬停区间预览）。
  - `widgets.py`：`RowSelection` / `RowDelegate`（整行框选、拖选、`Ctrl`/`Shift` 区间反选、复选框同步）与 `FittedColumns`（自适应填满可用宽度、表头右键列显隐与 `table-layout.ini` 持久化）。
  - `theme.py` / `icons.py` / `scroll_motion.py`：浅色配色与 QSS、高分屏 SVG 线性图标渲染、滚轮缓动与滚动条淡入淡出。

---

## 四、修改后验证清单

1. **导入、退款与统计改动**：
   - 用临时账本重复导入同一批模拟流水，确认总笔数与净额幂等，且既有手动分类和人工退款关联不丢失。
   - 覆盖支付宝未付款关闭、跨月退款和部分退款场景。
   - 微信等额退款需验证文字或单号佐证；存在多笔候选时检查是否保留待核对状态并可右键人工匹配。
   - 验证本人银行卡划转已从收支统计中排除。
2. **表格、规则与图表改动**：
   - 测试窄窗口（如 `< 800px` / `< 540px`）和高 DPI 缩放。
   - 检查日期数字展示、图表悬停标注与标签防重叠、列宽拖动及重开应用后的列设置持久化。
   - 实际操作日期筛选、规则增删改/排序即时重分类，以及从统计卡片和图表跳转账单明细的联动。
3. **基础烟雾检查与单元测试**：
   ```powershell
   .\.venv312\Scripts\python.exe -B -m unittest discover -s tests -v
   ```

---

## 五、打包与发布

在项目根目录执行以下命令，生成 `output/` 下的 Windows 目录版：

```powershell
uv pip install --python .venv312\Scripts\python.exe pyinstaller
.\build.ps1
```

1. `build.ps1` 会使用临时构建目录并排除 `pandas`、`numpy`、`matplotlib`、`PIL`、`QtWebEngine` 等未用包，输出至 `output/个人账本-<时间戳>/`，自动剔除 `icuuc.dll`、`icudt78.dll` 并附带 `LICENSE`。
2. 直接将 `output/个人账本-<时间戳>/` 制作 ZIP（其中不含 `data/` 用户数据），解压到另一个可写目录并双击 EXE 确认主窗口正常启动（独立目录运行会自动在 EXE 旁生成便携 `data/`）。
3. 发布时将 ZIP 附到对应提交的 GitHub Release，并核对 SHA-256。项目原创内容使用 CC BY-NC-SA 4.0。

---

## 六、项目演进与需求变更记录

### 第一～三阶段（2026-10 · GLM 构建初始原型）
早期基于 `PySide6 + matplotlib + 深色 QSS` 完成原型并迭代了三轮界面与交互需求（早期会话记录整理自原 `账单分析软件_需求与修改总结.md`）：
- **第一阶段**：完成 13 项基础界面与交互增强；修复规则页表格末列留白（`stretchLastSection(True)`）、账单明细第 0 列复选框点击与多选冲突、统计模块网格排布与均分。
- **第二阶段（4 项需求）**：商家消费排行取消 Top 15 截断并占满宽度；统计页底部新增拖放新建行；取消模块悬浮改用纵向滚动；彻底修复复选框多选/取消并新增带 `QMessageBox` 二次确认的「删除选中」按钮。
- **第三阶段（8 项需求）**：新增全局调色板修复页面白色边框与控件色块问题；行间拖放新建行；修正高 DPI 拖拽预览放大；移除滑轨令模块随窗口自适应占满；饼图改为折线引出线与纵向去重避让；收支概览支持横/竖排切换；柱状图悬浮取消放大改为白框描边。

### 第四阶段（2026-11 · Codex 接手重构并发布）
- **2026-11-12（`f7de4aa`）**：全面重构架构并发布个人账本桌面版 v1.0.0：
  - 将持久化迁移至本地 SQLite 单事务存储（`database.py`）与可携带 `data/`（`portable.py`），并拆出 `ledger.py`、`refunds.py`、`transfers.py`。
  - 界面由深色主题 + `matplotlib` + 拖拽网格，重构为现代化浅色主题（`theme.py`）、Qt 原生自绘折线/环形图（`charts.py`）、响应式 `QGridLayout`、双月日期选择器（`date_range.py`）、SVG 图标（`icons.py`）与滚轮缓动（`scroll_motion.py`）。
  - 新增 `build.ps1`、`双击运行.bat` 与 CC BY-NC-SA 4.0 `LICENSE`。
- **2026-11-15（`d7b58ec` ~ `0e3333d`）**：
  - 完善明细表与规则表多选交互（`RowSelection` 拖选、`Ctrl`/`Shift` 区间反选、`FittedColumns` 列宽与列显隐持久化）。
  - 规则页增加快捷键（`Alt+Up`/`Alt+Down`/`Delete`）、右键菜单、未分类支出对照高亮。
  - 新增导入前实时核对分类弹窗（`ImportPreview`），统一规则引擎与目录分类一致性。

### 第五阶段（2026-12-14 · Antigravity / Gemini 接手整理与完善）
- 合并原 `账单分析软件_需求与修改总结.md` 与 `AGENTS.md` 为本文件，清理废弃总结与历史 `rules/` 目录。
- 重构项目目录结构：`app/` 重命名为 `src/`，`dist/` 与 `releases/` 合并为 `output/`，用户正式账本迁回统一根目录 `data/`；调整 `src/portable.py` 使源码运行与 `output/` 构建版共用根目录 `data/`，同时保留独立分发目录的便携性。
- 更新 `build.ps1` 输出至 `output/`（支持 `-Keep` 可选清理旧版本）、更新 `双击运行.bat` 自动启动 `output/` 中最新构建版本以跳过编译。
- 重建并精简 `.venv312`（`requirements.txt` 收敛为 `PySide6-Essentials>=6.5` 与 `openpyxl>=3.1`，移除冗余组件），清理 `main.py` 与 `src/ui/theme.py` 中遗留符号及重复样式。
- 功能与可靠性完善：
  1. 过滤支付宝/微信非退款类关闭/撤销/失败收入记录（`alipay_parser.py`、`wechat_parser.py`、`models.py`），同时保留支出「交易关闭」供跨月退款关联；修复 `WechatParser` 未及时关闭 `.xlsx` 句柄的问题。
  2. 为 `LedgerDatabase.save()` 增加 SQLite 在线滚动备份（存放在 `data/backups/`，最多保留 5 份）。
  3. 统计页「商家消费排行」支持点击下钻至明细页并同步导出时间范围提示；明细表「方向」列展示/配色与筛选逻辑统一并保留归类后的滚动条位置；环形图支持宽/窄自适应防图例遮挡。
  4. 新增 `tests/test_ledger.py` 核心单元与界面烟雾测试集。

---

## 七、后续需求与 AI 接手记录模板

> 每次新增需求或修复问题后，请按以下格式在此追加记录：
> - **YYYY-MM-DD · 需求/问题摘要**：说明背景与目标 → 改动文件列表 → 验证结果。

- **2026-12-29 · 扩展 AI 助手原生 Anthropic/Claude 支持与线程安全清理**：在 `src/ai/` 增加 `openai` / `anthropic` 双协议支持（原生 `POST /v1/messages`、`x-api-key`、`anthropic-version: 2023-06-01`、顶层 `system` 提取与文本块解析），扩展 8 组快捷预设（Claude / OpenAI / DeepSeek / Gemini / OpenRouter / 通义千问 / Ollama / 自定义），强化带前缀/代码块的 JSON 容错解析，并完善 `AIWorker` 与 `StatsPage` 关闭清理 → `src/ai/config.py`、`src/ai/client.py`、`src/ai/classifier.py`、`src/ai/__init__.py`、`src/ui/ai_dialog.py`、`src/ui/import_preview.py`、`src/ui/stats_page.py`、`src/ui/main_window.py`、`tests/test_ai.py`、`README.md` → 单元测试与 `build.ps1` 构建验证通过。
