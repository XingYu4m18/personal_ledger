# 个人账本（personal_ledger）全量重写规范（REWRITE_SPEC）

> 本文档面向后续执行干净重写的 AI 或开发者，汇总现有代码审计、实机 UI 缺陷根因、必须无损保留的数据与业务契约、推荐技术栈与分层架构、强制视觉避坑规范以及分阶段验收标准。
>
> **状态说明**：本规范仅做设计与约束定义，尚未修改任何应用代码或用户数据。当前代码基线为 `main` 分支（含双协议 AI 助手层，提交 `eac5252`）。

---

## 一、为什么重写：旧版架构与 UI 缺陷审计

现有实现历经多轮跨模型叠加迭代（GLM 原型 → Codex/GPT 架构重构 → Gemini 整理与 AI 接入），虽核心记账语义稳定，但 UI 层与工程结构已积累较多修补痕迹、样式碎片化与显示瑕疵。重写目标是**保留全部已验证业务语义与本地账本数据兼容性，彻底重建现代、干净、可长期演进的界面与工程骨架**。

### 1.1 实机截图缺陷逐项定位

| 截图 / 模块 | 观察到的缺陷 | 旧代码位置 | 根因分析 |
| --- | --- | --- | --- |
| **账单明细页**<br>（工具栏与表头） | 1. 筛选栏下方单独空出一整行右侧放置「批量归类选中」「删除选中」，产生大块尴尬空白。<br>2. 表头最左侧只露出微小的下拉/排序箭头 `⌄`，底部文字沿水平线被截断/贴边。<br>3. `全部分类`、`全部方向` 下拉框完全看不到倒三角指示符，外观像普通按钮。<br>4. 标题 `账单明细` 的中文笔画偏粗重发黑、边缘略显生硬。 | `src/ui/table_page.py:486,526-531`<br>`src/ui/table_page.py:545-546`<br>`src/ui/theme.py:21-25,170-173,201-209,331` | 1. `TablePage._build_ui` 在 `filter_bar` 下方硬塞独立 `actions = QHBoxLayout()`（配合 `spacing=14`），即使 0 行选中也常驻占位。<br>2. `QHeaderView::section` 仅设 `padding: 8px`，未显式约束 `min-height`/`fixedHeight` 与垂直居中对齐；复选框列表头返回空串 `""`，缺少清晰全选复选框。<br>3. `theme.py:170-173` 用 `QComboBox::drop-down { border: none; width: 22px; }` 清除了原生样式箭头，却未提供 `QComboBox::down-arrow` SVG/图标。<br>4. 全局 `* { font-family: "Microsoft YaHei UI"; }` 且 `pageTitle`、`sectionTitle`、主按钮直接叠加 `font-weight: 700/600`，在 Windows Qt 光栅化/ClearType 下中文易出现伪粗体发糊发黑。 |
| **表格滚动条**<br>（轨道纹理） | 圆角灰色滑块上方与下方露出经典的 Windows 棋盘格/点阵抖动槽底纹（复古 Win95/XP 质感）。 | `src/ui/theme.py:216-243`<br>`src/ui/scroll_motion.py:15-17` | 1. QSS 仅定制了 `QScrollBar:vertical`、`::handle` 和 `::add-line/sub-line`，**遗漏了 `::add-page` 与 `::sub-page`**（以及水平方向与 `QAbstractScrollArea::corner`），Qt 在 Windows 样式下自动回退至内置 50% 棋盘格点阵画刷。<br>2. `ScrollMotion` 对滚动条本体挂接 `QGraphicsOpacityEffect`（0.50↔1.0），触发离屏软件栅格化并可能产生高分屏发虚与重绘残影；且仅作用于垂直滚动条，忽略水平滚动条。 |
| **月度支出趋势**<br>（折线图） | 1. 卡片标题 `月度支出趋势` 笔画厚重拥挤。<br>2. 最右侧 X 轴标签 `2026-11` 的末位 `1` 在卡片右缘被裁切/淡出。<br>3. Y 轴刻度出现 `0 / 2164 / 4329 / 6493 / 8658` 这类难读的非整数。<br>4. 月份增多后无法横向滚动（缺少固定 Y 轴 + 可横滚图表区），只能挤窄或跳标。 | `src/ui/charts.py:73-91`<br>`src/ui/stats_page.py:99-103`<br>`src/ui/theme.py:332` | 1. `sectionTitle` 使用 `16px / 600` 的 `Microsoft YaHei UI`，卡片内边距紧促。<br>2. `charts.py:73` 右侧仅留 `22px`（`width - 80` 减 `left = 58`），而 `charts.py:91` 在最末点绘制宽 `76px` 居中标签（`x - 38`），向右溢出 `16px` 直接被控件边界裁掉。<br>3. `charts.py:74,81` 直接取 `max_val * 1.1` 再按 `j / 4` 等分四舍五入，未使用 Nice-Numbers（1/2/2.5/5×10^k）取整步长，也无千分位或金额单位。<br>4. 全部月份压缩进固定宽度绘图区，仅靠 `step` 抽稀标签；且 `mouseMoveEvent` 仅命中 `24px` 窄竖条，缺少 `leaveEvent` 清理、十字准线与面积渐层。 |

### 1.2 其他代码级架构债（必须一并根除）

1. **巨型耦合视图文件**：`src/ui/table_page.py`（826 行）、`src/ui/rules_page.py`（677 行）把数据模型、筛选逻辑、右键菜单、弹窗、INI 持久化与布局揉在一起。
2. **视图复用靠 `.hide()` 补丁**：`src/ui/import_preview.py:267-269` 直接嵌入完整 `RulesPage` 再隐藏 `uncat_box`、`btn_save`、`btn_save_as`、`file_label`。
3. **散落的内联样式与直接文件耦合**：`src/ui/date_range.py:93` 悬停时逐按钮调用 `setStyleSheet(...)`；`widgets.py` 与 `rules_page.py` 直接读取 `default_path().with_name("table-layout.ini")`，污染测试隔离性。
4. **状态标识脆弱**：`MainWindow.delete_transactions`（`main_window.py:226-232`）和表格勾选使用 `id(txn)` 内存地址而非稳定的 `entry_key`。
5. **浮点数金额风险**：`Transaction.amount` 使用 `float`，各处散落 `round(x * 100)`；新版内部应统一采用**整数分（`amount_cents`）**计算与汇总，仅在兼容旧表读写与展示边界做转换。
6. **平台识别只看文件名**：`src/parser/base.py:24-35` 未嗅探文件内容表头，用户重命名 `.xlsx`/`.csv` 后会误派发解析器。
7. **双份规则配置易漂移**：SQLite `settings.config` 与 `data/custom_rules.json` 双写同步，缺乏单一真相源定义。
8. **时间筛选状态割裂**：主窗口 `period`、`TablePage` 日期条件与 `StatsPage.breakdown_period` 各自维护，易出现展示与导出范围不一致。
9. **隐私细节清理**：旧版 `src/parser/alipay_parser.py` 注释内遗留示例个人姓名，重写时一律使用合成占位名。
10. **Python 虚拟环境脆弱**：历史 `uv` venv 曾在迁移盘符后出现 trampoline 路径失效；重写项目须提供锁文件与可复现构建脚本。

---

## 二、必须无损保留的核心业务与数据兼容契约

### 2.1 数据目录与便携模式契约（`portable.py` 语义）

- **仓库开发/本地构建态**：运行目录符合 `.../output/<版本目录>/个人账本.exe` 且上两级存在项目根标志时，统一读写项目根目录 `data/`，避免多版本分裂多份账本。
- **独立分发便携态**：ZIP 解压到任意外部可写目录后，读写可执行文件同级的 `data/`。
- **本地文件清单（均在 `data/` 内，禁止提交 Git）**：
  - `ledger.sqlite3`：唯一主账本数据库。
  - `custom_rules.json`：规则与分类导出镜像（**不含 AI 密钥**）。
  - `ai_config.json`：AI 服务商、协议、模型、超时、批大小与 API Key（独立存放，绝不随规则导出）。
  - `backups/`：在线滚动备份目录，保留最近 `5` 份 `<stem>-YYYYMMDD-HHMMSS-ffffff.sqlite3`。
  - 界面布局偏好文件（如 `ui-layout.json` 或兼容读取 `table-layout.ini`），不得硬编码全局路径。

### 2.2 SQLite 表结构与无缝迁移契约

必须**直接打开并兼容用户现有 `data/ledger.sqlite3`**（读写前自动触发在线备份，且严禁用测试覆盖真实库）。

**现有 `transactions` 表（保持字段语义兼容）：**

| 列名 | SQLite 类型 | 说明 |
| --- | --- | --- |
| `entry_key` | `TEXT PRIMARY KEY` | 去重主键（规则见 2.3） |
| `time` | `TEXT` | ISO-8601 本地时间字符串（如 `2026-11-05T12:00:00`），可空 |
| `amount` | `REAL` | 原始绝对金额（元）；内部计算统一转整数分 `round(amount * 100)` |
| `direction` | `TEXT` | 原始方向：`支出` / `收入` / `不计收支` |
| `counterparty` | `TEXT` | 交易对方 / 商家 |
| `goods` | `TEXT` | 商品说明 / 商品 |
| `txn_type` | `TEXT` | 微信交易类型（支付宝通常为空） |
| `platform` | `TEXT` | `wechat` / `alipay` |
| `original_category` | `TEXT` | 支付宝自带「交易分类」 |
| `payment_method` | `TEXT` | 收/付款方式（可能含卡尾号，**AI 请求严禁发送**） |
| `status` | `TEXT` | 平台原始交易状态 |
| `txn_id` | `TEXT` | 交易单号 / 订单号 |
| `category` | `TEXT` | 规则引擎归类结果（空串 = 未分类） |
| `platform_label` | `TEXT` | 展示名：`微信` / `支付宝` |
| `remark` | `TEXT` | 备注 |
| `manual_category` | `TEXT` (nullable) | 用户手动指定分类（`NULL` 表示未手动指定） |
| `merchant_id` | `TEXT NOT NULL DEFAULT ''` | 商户单号 |
| `original_order_id` | `TEXT NOT NULL DEFAULT ''` | 原支付单号 |
| `refund_id` | `TEXT NOT NULL DEFAULT ''` | 退款单号 |
| `manual_payment_key` | `TEXT NOT NULL DEFAULT ''` | 微信歧义退款人工关联的原付款 `entry_key` |

索引：`CREATE INDEX IF NOT EXISTS transaction_time ON transactions(time)`。

**现有 `settings` 表：**
- `id INTEGER PRIMARY KEY CHECK(id=1)`
- `revision INTEGER NOT NULL`（**保留乐观并发检查**：保存时在 `BEGIN IMMEDIATE` 事务中校验 `revision`，防止多开窗口相互覆盖）
- `config TEXT NOT NULL`（JSON，结构见 2.5）
- `config_path TEXT`

**滚动备份触发条件**：
1. 当前会话首次保存且旧库非空；
2. 任意发生记录删减（`current_count < previous_count`）的保存前；
3. 任何 Schema 升级迁移执行前。使用 SQLite Online Backup API 写入临时文件再原子 `replace`，最多保留 5 份。

**迁移原则**：若新版需引入新表或 `schema_version`（如独立 `rules` 表或 `amount_cents`），必须以**向后兼容的增量迁移**执行，或者提供一键无损导入旧版 `ledger.sqlite3` 并生成迁移前备份的流程；迁移测试必须覆盖空库、旧版无 `merchant_id/original_order_id/refund_id/manual_payment_key` 四列的老库以及含完整数据的合成库。

### 2.3 核心账单模型、去重、退款与划转契约

1. **默认消费分类（11 项）**：`吃喝`、`购物`、`娱乐`、`交通`、`医疗健康`、`教育培训`、`人际往来`、`生活服务`、`数码电器`、`家居家装`、`其他`；未归类展示文案为 `未分类`。
2. **微信账单（`.xlsx`）解析要点**：
   - 使用只读模式打开并确保句柄在 `finally` 中关闭。
   - 动态定位包含 `交易时间` 的表头行；兼容列名：`交易时间`、`交易类型`、`交易对方`、`商品`、`收/支`、`金额(元)`/`金额`、`支付方式`、`当前状态`、`交易单号`、`商户单号`、`原交易单号`/`原交易订单号`/`原支付订单号`、`退款单号`/`退款订单号`、`备注`。
   - 占位符 `/`、`-` 清洗为空串；金额去除千分位逗号后取绝对值。
   - 预处理：支出状态含 `关闭/撤销/取消/失败/已过期` 设为 `不计收支`；非退款类收入含上述状态同样设为 `不计收支`（若 `status` 含 `退` 则保留供退款关联）。
   - 支持时间格式：`datetime` 对象或 `%Y-%m-%d %H:%M:%S`、`%Y/%m/%d %H:%M:%S`、`%Y-%m-%d %H:%M`。
3. **支付宝账单（`.csv`）解析要点**：
   - 按 `utf-8-sig` → `gbk` → `gb18030` → `utf-8(replace)` 探测编码。
   - 动态定位 `交易时间` 表头行；去除订单号前导制表符 `\t` 与金额逗号。
   - **关键差异**：支出状态含 `撤销/取消/失败` 设为 `不计收支`，但**保留支出的「交易关闭」状态**（支付宝发生跨月全额退款后会把原支出改为 `交易关闭`，必须保留原支出用于关联退款并抵扣至净额 0）；收入状态含 `关闭/撤销/取消/失败` 设为 `不计收支`。
4. **增强嗅探**：重写版 `detect_platform` 除文件名外，须尝试读取表头关键词（`微信支付账单明细`/`当前状态`/`交易类型` vs `支付宝交易明细`/`交易分类`/`商品说明`）做可靠识别。
5. **去重主键 `entry_key`**：
   - `kind = "退款" if is_refund_record else "交易"`
   - `number = (refund_id or txn_id) if is_refund_record else txn_id`
   - 若 `number.strip() not in ("", "/", "-")` → `f"{platform}|{kind}|{number.strip()}"`
   - 否则退回复合键 → `f"{platform}|{kind}|{time}|{amount}|{counterparty}|{goods}|{direction}"`
   - 重复导入时必须**幂等**：保留既有 `manual_category`、`manual_payment_key`、`category`，并补全缺失的 `merchant_id` / `original_order_id`。
6. **退款关联（`reconcile`）**：
   - 保留付款与退款各自原始记录，绝不删行。
   - 退款判定（非支出记录）：`refund_id` 或 `original_order_id` 非空，或 `txn_type` 含 `退款`，或 `original_category == "退款"`，或 `goods` 以 `退款` 开头，或 `status` 含 `退款`。
   - 跳过状态含 `失败/处理中/申请中/退款中/关闭/取消/拒绝` 的未完成退款（标记 `退款未完成`）。
   - 关联顺序：**人工指定 `manual_payment_key` > 单号/商户单号精确引用（含支付宝 `txn_id` 的 `_`/`*` 前缀） > 微信无引用等额模糊匹配（须满足商家名或非通用商品/备注词佐证，且最高分候选唯一）**。
   - 多笔候选或无佐证时保留 `退款待匹配`，并允许右键「人工匹配原付款」（展示满足剩余可退金额的候选列表）。
   - 部分退款扣减原支出 `net_amount = (round(amount*100) - refunded_cents) / 100`；全额退清后原支出统计方向归为 `不计收支`（净额 0）。
   - 兼容支付宝 0 元订单关联 0 元退款；异常超退标记 `退款金额待核对`。
7. **本人银行卡内部划转识别（`transfers.py`）**：
   - `own_cards` 存储为 `[[银行名, 四位尾号], ...]`，内置简称归一化（`工行/招行/建行/农行/中行` → 全称，NFKC 去空格）。
   - 含 `手续费`/`服务费` 的记录**不得**判定为本人划转（须正常计入支出）。
   - 仅核对与钱包充值/提现或转账相关的交易，且尾号需按非数字边界正则匹配（`(?<!\d)tail(?!\d)`）。命中后标记 `own_card = "{银行}（{尾号}）"`，展示为 `本人账户划转` 并从收支统计中排除。

### 2.4 导入导出契约

- **导入预览流**：所有账单先在**隔离副本**上完成解析、合并、划转与规则分类，打开核对界面，用户确认后才写入主账本；取消则零副作用。
- **导出（按当前筛选时间范围）**：
  - CSV（UTF-8 BOM）：原始列 + `统计方向`、`计入金额`、`本人账户划转`、`退款关联`。
  - Excel（`.xlsx` 多 Sheet）：`全部明细`、`分类汇总`（含笔数、金额合计、占比）、`商家排行`（笔数、金额合计）、`月度汇总`（月份、收入、支出、结余）。

### 2.5 规则引擎与 JSON Schema 契约

- `config` 结构（`version: 1`）：
  ```json
  {
    "version": 1,
    "categories": ["吃喝", "购物", "..."],
    "rules": [
      {
        "name": "示例规则",
        "enabled": true,
        "priority": 100,
        "match_field": "counterparty",
        "match_mode": "contains",
        "keyword": "瑞幸",
        "category": "吃喝"
      }
    ],
    "type_mapping": {},
    "platform_category_mapping": {},
    "own_cards": [["工商银行", "1234"]]
  }
  ```
- **匹配字段**：`counterparty`（交易对方）、`goods`（商品说明）、`type`（交易类型）、`any`（三者拼接）。
- **匹配方式**：`contains`（包含）、`exact`（完全等于）、`regex`（正则，无效正则须安全跳过不崩溃）。
- **严格分类兜底链（仅作用于有效支出）**：
  1. 手动指定 `manual_category`（须存在于 `categories`）
  2. 启用规则（按 `priority` 降序取首个命中项）
  3. 微信 `type_mapping`（`txn_type`）
  4. 支付宝 `platform_category_mapping`（`original_category`）
  5. 否则为空（展示 `未分类`）
- **交互能力**：启用勾选即时重算、上下移调整优先级（`Alt+Up`/`Alt+Down`）、删除（`Delete`）、双击编辑、查看命中明细（支持按月筛选）、规则测试框、分类增删（被规则引用时阻止删除）、我的银行卡管理、未分类支出对照与高亮定位、导入/导出/另存为规则 JSON。

### 2.6 多协议 AI 助手契约（`src/ai/` 现有能力完整保留）

**核心原则**：AI **永远是可选辅助层**，默认关闭、仅用户显式点击触发、**绝不替代本地规则引擎**，任何未配置/断网/超时/HTTP 错误均以非阻塞内联状态降级，零影响导入/规则/统计主流程。

1. **双协议客户端（零外部 SDK，原生 HTTP 客户端实现）**：
   - `openai`（OpenAI 兼容 `POST {base_url}/chat/completions`，`Authorization: Bearer <key>`；`json_mode` 遇 HTTP 400 不支持 `response_format` 时自动去参数重试一次）。
   - `anthropic`（原生 Messages API `POST {base_url}/v1/messages`，`x-api-key: <key>`、`anthropic-version: 2023-06-01`，合并 `system` 消息为顶层 `system` 字段，`max_tokens` 默认 `4096`，拼接 `content` 中 `type=="text"` 块；本地地址也必须填写 Key；加载旧配置无 `provider` 时若 host 为 `api.anthropic.com` 自动推断为 `anthropic`）。
2. **8 组内置快捷预设**（切换时自动回填协议、Base URL 与默认模型，保留可手动编辑）：
   - `Claude (Anthropic)` → `anthropic` / `https://api.anthropic.com` / `claude-sonnet-4-5`
   - `OpenAI` → `openai` / `https://api.openai.com/v1` / `gpt-4o-mini`
   - `DeepSeek` → `openai` / `https://api.deepseek.com/v1` / `deepseek-chat`
   - `Gemini (Google)` → `openai` / `https://generativelanguage.googleapis.com/v1beta/openai` / `gemini-2.5-flash`
   - `OpenRouter` → `openai` / `https://openrouter.ai/api/v1` / `anthropic/claude-sonnet-4.5`
   - `通义千问 (Qwen)` → `openai` / `https://dashscope.aliyuncs.com/compatible-mode/v1` / `qwen-plus`
   - `Ollama (本地免 Key)` → `openai` / `http://localhost:11434/v1` / `qwen2.5:7b`
   - `自定义 (OpenAI 兼容)` → `openai` / 自定义
3. **配置安全与隔离**：保存于 `data/ai_config.json`（原子写 + POSIX `0o600`），`repr` 与全部错误消息均须对 `api_key` 脱敏（替换为 `***`）；UI 密码输入框支持「显示/隐藏」切换，测试连接与所有请求**必须在后台线程/异步任务中执行**，且窗口/弹窗关闭时安全 detach，绝不崩溃或卡死界面。
4. **导入预览 AI 归类**：
   - 仅筛选 `is_expense && manual_category is None && 未命中规则/映射` 的支出，按 `batch_size`（1..100，默认 25）分批请求。
   - **脱敏字段**：仅发 `id/amount/counterparty/goods/type/platform/original_category`，**剔除 `txn_id`、`merchant_id`、`original_order_id`、`refund_id`、`payment_method`（含银行卡尾号）、精确时间戳**，并对 6 位以上连续数字及 `****1234` 打码。
   - 容错提取前缀文字或 Markdown 代码块内的 JSON，但**严格校验**：拒收布尔/越界 `id` 与不在 `categories` 中的幻觉分类，置信度钳位 `[0,1]`；支持部分批次失败保留已成功结果并附警告。
   - **不自动覆盖**：展示 `AI 建议`、`置信度`（高≥80% 绿 / 中≥55% 蓝 / 低红）、`AI 理由` 三列，用户显式点击「应用选中建议」或「应用高置信建议（≥75%）」才写入 `manual_category`，且跳过已有规则或手动分类行。
5. **一键「保存为本地规则」**：优先使用 AI 推荐关键字（须确认子串实际命中该行 `counterparty` 或 `goods`），幂等去重写入 `rules`（沿用标准 schema 并重排优先级），立即重分类，后续导入零 AI 成本命中本地规则。
6. **统计页「生成本月分析」**：
   - 严格只发送**脱敏聚合 JSON**（目标周期与对比周期总收支/结余/日均/未分类笔数、环比差值与涨幅、分类占比、Top 12 脱敏商家、大额异常阈值及明细 `>= max(200, 3*中位数)`、环比暴涨分类 `>=100元 && >=30%`、近 6 个月疑似订阅 `>=2个月 && 月笔数<=2 && 波动<=15%`）。
   - 报告弹窗以可读 Markdown 渲染，提供「复制报告」和「查看发送的聚合摘要」折叠 JSON 透明核对面板。

---

## 三、推荐的目标技术栈与干净分层架构

### 3.1 方案对比

| 维度 | 方案 A：Tauri 2 + Rust + React/TS + ECharts（或 Recharts） | 方案 B：Flutter Desktop（Win32 Runner + Dart + fl_chart） | 方案 C：干净重构 PySide6（Qt6 + QML/自绘图表） |
| --- | --- | --- | --- |
| **视觉与滚动条** | Web CSS 原生掌控现代字体、极简 `overlay` 滚动条、响应式工具栏、动画与暗/亮主题，彻底告别 Qt QSS 棋盘格与假粗体。 | 自绘引擎（Skia/Impeller）跨平台一致，无 Win32 控件底纹瑕疵，已有 `聆汐` 成功经验。 | 仍受 Qt Widgets QSS 子控件坑与 Windows ClearType 假粗体影响，需大量底层避坑。 |
| **图表能力** | **最强**：ECharts 原生支持固定 Y 轴 + `dataZoom` 横向滚动、Nice ticks、响应式防裁切、丝滑十字准线 Tooltip、环形图自动避让。 | 中上：`fl_chart` 定制固定 Y 轴 + 横滚需手写布局联动与 Tooltip 避让。 | 弱：需继续手写 `QPainter` 坐标、刻度、滚动与命中检测。 |
| **解析与性能** | Rust（`rusqlite` + `calamine` 解析 xlsx + `csv` + `encoding_rs` + `reqwest`），毫秒级导入导出、强类型整数分、内存极低。 | Dart 解析 `.xlsx`（`excel` 包）在大数据量与 GBK CSV 兼容性上弱于 Python `openpyxl` / Rust `calamine`。 | 依赖 Python 生态，启动慢且 PyInstaller 打包体积达 `~100 MB`（200+ 文件）。 |
| **安装包体积** | 极小（约 `8–15 MB` 单安装包/绿色目录，复用系统 WebView2）。 | 中等（约 `30–40 MB`，含 Flutter 运行时）。 | 大（约 `100 MB`）。 |
| **迁移成本** | 中等（核心业务约 800 行 Python 逻辑，非常规整，直接用 Rust 逐条重写并对照测试向量即可）。 | 中高（Dart 生态处理 Excel/GBK/SQLite 备份较繁琐）。 | 低，但易再次滑回旧 UI 泥潭。 |

**明确推荐：方案 A（Tauri 2 + Rust 后端 + React/TypeScript + Tailwind CSS v4 + ECharts 前端）**。
- 彻底根除 Qt QSS、Win32 滚动条棋盘格、假粗体、手写 `QPainter` 折线图这 4 类核心痛点。
- `rusqlite`（带 `bundled` + `backup` feature）+ `calamine` + `csv` + `encoding_rs` + `rust_xlsxwriter` 完美覆盖 SQLite 在线备份、微信 `.xlsx`、支付宝 GBK `.csv` 与多 Sheet Excel 导出；核心金额直接用 `i64` 分彻底杜绝浮点误差。
- 若未来用户希望与 `聆汐` 统一技术栈或需要移动端，则方案 B（Flutter Desktop）为次选；无论选 A 或 B，**下方第二、四、五章契约均完全适用**。

### 3.2 推荐分层架构与目录结构（以方案 A 为例）

```mermaid
flowchart LR
    UI["frontend/ (React + TS + Tailwind + ECharts)<br/>纯展示与交互，无业务计算"] -->|Tauri Commands / DTO| APP["src-tauri/src/app/<br/>用例编排与状态锁（revision / 预览会话）"]
    APP --> DOMAIN["src-tauri/src/domain/<br/>模型(i64分)、去重、退款关联、划转、规则引擎"]
    APP --> PARSER["src-tauri/src/parser/<br/>内容嗅探、微信xlsx、支付宝csv、导出"]
    APP --> STORE["src-tauri/src/storage/<br/>SQLite兼容读写、滚动备份、ai_config.json、便携路径"]
    APP --> AI["src-tauri/src/ai/<br/>OpenAI/Anthropic双协议、脱敏分批归类、月度聚合"]
```

```text
记账/
├─ src-tauri/
│  ├─ src/
│  │  ├─ domain/           # 纯函数领域层（零 IO、零 UI，100% 单元测试覆盖）
│  │  │  ├─ model.rs       # Transaction(amount_cents: i64), unique_key, accounting_direction
│  │  │  ├─ refunds.rs     # 退款关联、人工候选排序
│  │  │  ├─ transfers.rs   # 本人卡归一化与划转识别
│  │  │  └─ rules.rs       # RuleEngine、优先级、测试与命中来源
│  │  ├─ parser/           # wechat.rs / alipay.rs / detect.rs / export.rs
│  │  ├─ storage/          # sqlite.rs (兼容旧表+在线备份+乐观锁) / portable.rs / ai_config.rs
│  │  ├─ ai/               # client.rs / classifier.rs / analyzer.rs / sanitizer.rs
│  │  ├─ app/              # commands.rs / preview_session.rs（导入预览隔离副本）
│  │  └─ main.rs
│  └─ tests/               # 领域回归与旧库兼容性集成测试（仅用合成数据）
├─ frontend/
│  ├─ src/
│  │  ├─ design/           # tokens.css（亮/暗色语义变量）、scrollbar.css、typography.css
│  │  ├─ components/       # DataTable、TrendChart、RingChart、DateRangePicker、Toast、Badge
│  │  ├─ pages/            # ImportPage、TransactionsPage、RulesPage、StatsPage、SettingsDialog
│  │  ├─ modals/           # ImportPreviewModal、AiAnalysisModal、ManualRefundModal、OwnCardsModal
│  │  └─ lib/              # api.ts（强类型 IPC 封装）、format.ts（整数分→¥千分位）
├─ fixtures/               # 脱敏/全合成账单样本与黄金预期 JSON（严禁放入真实账单）
└─ REWRITE_SPEC.md
```

**分层铁律**：
1. 领域层（`domain/`）绝不依赖 UI 框架或文件路径，所有金额计算使用整数分。
2. 全局时间范围、分类字典与规则版本由单一 Store 托管，切换页面与导出保持完全一致。
3. 列表勾选与删除一律基于稳定的 `entry_key`，禁用对象引用/内存地址。
4. AI 请求全链路异步可取消，UI 线程永不阻塞，密钥绝不进入前端状态日志或错误提示。

---

## 四、UI 与视觉设计规范（强制避坑清单）

### 4.1 字体栈与字重（彻底解决中文粗重发糊）

- **Windows 优先字体栈**（禁用单一 `Microsoft YaHei UI` + 伪粗体）：
  ```css
  font-family: "Inter", "Segoe UI Variable Text", "Segoe UI", "MiSans",
               "HarmonyOS Sans SC", "PingFang SC", "Microsoft YaHei UI", sans-serif;
  ```
- **数字必须等宽对齐**：所有金额、表格数值、Y 轴刻度与统计卡片启用 `font-variant-numeric: tabular-nums;`。
- **字重克制原则**：
  - 页面大标题：`24px / font-weight: 600`（禁用 `700`/`800` 加重中文笔画），`letter-spacing: -0.01em`。
  - 卡片小标题：`15px / font-weight: 600`，`line-height: 1.4`。
  - 正文与表格单元格：`13px / font-weight: 400`，`line-height: 1.5`。
  - 表头与按钮：`12.5–13px / font-weight: 500`。
- 若未来仍采用 Qt 方案：须设置 `QFont::HintingPreference::PreferNoHinting` 或启用 DirectWrite 渲染，仅对英文数字加粗，中文标题不超过 `QFont::DemiBold`（600）且禁止全局 `* { font-family: ... }` 粗暴覆盖。

### 4.2 色彩 Token（默认浅色，预留暗色语义切换）

沿用现有用户已习惯的柔和米白 + 冰蓝侧边栏气质，但提升文字对比度与卡片层次（对比度全部 ≥ 4.5:1）：

| 语义 Token | 浅色模式 | 暗色模式（可选） | 用途 |
| --- | --- | --- | --- |
| `--bg-canvas` | `#f6f7f9`（微暖 `#f7f6f2`） | `#0f1419` | 主画布底色 |
| `--bg-sidebar` | `#e6eef5` | `#161e26` | 左侧导航栏 |
| `--bg-surface` | `#ffffff` | `#1a232d` | 卡片 / 表格 / 弹窗 |
| `--bg-subtle` | `#f2f5f8` | `#222d38` | 表头 / 输入框 / 斑马纹 |
| `--border-default` | `#dce3e8` | `#2c3a47` | 卡片描边 / 分隔线 |
| `--text-primary` | `#182934` | `#e6edf3` | 主文本 |
| `--text-secondary` | `#526674` | `#8ea0b0` | 次文本 / 刻度 / 提示 |
| `--accent` | `#2463a4` | `#4c93db` | 主色 / 折线 / 聚焦态 |
| `--income` | `#147560` | `#34b092` | 收入 / 高置信度 |
| `--expense` | `#b34532` | `#e2725b` | 支出 / 未分类警示 / 删除 |
| `--pending` | `#6c4a9c` | `#a682d6` | 待核对 / 未分类数字卡 |

### 4.3 现代极简滚动条（严禁棋盘格轨道）

- **Web / Tauri（推荐）**：
  - 宽度 `8px`（水平高 `8px`），轨道背景完全透明，无上下箭头按钮，圆角胶囊滑块 `border-radius: 9999px`，默认 `rgba(82, 102, 116, 0.24)`，悬停 `rgba(82, 102, 116, 0.45)`，留 `2px` 透明内边距（`background-clip: content-box`）。
  - 同步覆盖垂直与水平滚动条及 `::-webkit-scrollbar-corner { background: transparent; }`。
- **若采用 Qt（强制底线）**：
  - **必须显式清零** `QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical, QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: transparent; border: none; }` 以及 `add-line/sub-line { width: 0; height: 0; background: none; }` 与 `QAbstractScrollArea::corner { background: transparent; }`。
  - **严禁**给 `QScrollBar` 挂 `QGraphicsOpacityEffect`；淡入淡出只能通过滑块自身 `rgba` 颜色插值或原生 overlay scrollbar 实现。

### 4.4 `账单明细` 工具栏、下拉框与表头规范

1. **禁止常驻空行**：
   - 筛选栏为单行（窄窗口自动 `flex-wrap`）：`[分类下拉] [方向下拉] [时间范围] [高级筛选] [搜索框（自适应伸缩）]`。
   - **批量操作栏变为上下文浮动/条件条**：仅当 `selectedCount > 0` 时在表格上方（或底部浮层）平滑显示「已选 N 笔 · 净支出 ¥X.XX | 批量归类 | 取消选择 | 删除选中」，未选中时高度为 `0`，零空白浪费！
2. **所有下拉框必带清晰右侧 Chevron 箭头图标**（SVG `14px`），且点击区域与文本垂直居中，留足右侧 `28px` 内边距防文字压图标。
3. **固定表头与清晰列对齐**：
   - 表头固定高度 `40px`，文字垂直居中（`display: flex; align-items: center;`），背景 `--bg-subtle`，底边 `1px solid --border-default`，**滚动时 sticky 吸顶**，排序指示箭头清晰居中，绝不出现半截裁切文字。
   - 首列复选框表头必须提供真实可用的「全选/半选当前筛选结果」复选框（禁止留空白箭头）。
   - 行高 `42px`（可提供紧凑 `36px` 选项）；金额右对齐等宽，时间/平台/方向/状态居中，商家与商品左对齐并带 `overflow: ellipsis` + Hover 完整 Tooltip。
   - 支持拖拽调整列宽、右键列显隐持久化、虚拟滚动（万级记录无卡顿）。

### 4.5 `月度支出趋势` 折线图规范（强制全部满足）

1. **固定 Y 轴 + 横向滚动视口**：
   - 左侧固定宽 `68–76px` 的 Y 轴面板（渲染刻度文字、单位 `元` 或 `¥` 与 Y 轴底线），**不随横向滚动移动**。
   - 右侧独立绘图视口：每月默认占 `72–92px` 槽宽；当 `months.length * slotWidth <= viewportWidth` 时自动均分撑满且无滚动条；**当月份增多超出视口宽度时自动出现极简横向滚动条，且默认滚动到最右侧最新月份**！
   - 若使用 ECharts：可通过双 Grid（或固定左侧独立 Y 轴 Canvas + 右侧可滚动 `dataZoom`/容器）实现，严禁强行压缩所有月份挤在一屏导致跳标。
2. **整洁取整刻度算法（Nice-Numbers Algorithm）**：
   - 严禁 `max * 1.1 / 4` 直接取整产生 `2164 / 4329 / 6493 / 8658`。
   - 必须使用标准取整步长（目标 `4–5` 个区间）：
     ```text
     rawStep = maxValue / 4
     exp     = floor(log10(rawStep))
     frac    = rawStep / 10^exp
     nice    = frac <= 1 ? 1 : (frac <= 2 ? 2 : (frac <= 2.5 ? 2.5 : (frac <= 5 ? 5 : 10)))
     step    = nice * 10^exp
     yMax    = ceil(maxValue / step) * step     // 例：max=7871 → step=2000, yMax=8000 → 0 / 2,000 / 4,000 / 6,000 / 8,000
     ```
   - 当 `maxValue == 0` 时默认展示 `0 / 500 / 1,000`。刻度数字带千分位分隔符（≥ 10,000 可选用 `1万 / 1.2万` 或完整 `10,000`，保持统一）。
3. **四周安全留白防裁切**：
   - 绘图区左右至少保留 `halfLabelWidth + 12px`（对 `2026-11` 约 **`40px`**）的安全内边距；确保首月标签左边缘、末月标签右边缘完整落在画布内，零裁切、零淡出！
   - 顶部留 `18px`，底部留 `36px` 放置完整 X 轴标签。
4. **视觉与交互增强**：
   - 水平网格线为极淡虚线或 `1px #e8edf1`；曲线线宽 `2.2px` 圆角连接，下方填充主色 12%→0% 垂直渐变面积；数据点默认 `4px` 实心圆带白色描边。
   - **整列 Hover 吸附**（按最近 X 坐标命中，不再限制 `24px` 窄条）：显示垂直虚线准线、放大激活点、弹出跟随卡片式 Tooltip（月份 + 支出总额 + 环比涨跌 + 笔数），`pointerleave` 时立即清除；点击跳转对应月份的 `账单明细`。

### 4.6 环形图、日期选择器、窗口尺寸与样式纪律

- **支出占比环形图**：宽屏左环右图例、窄屏上环下图例，图例项超宽省略并附 Tooltip；默认显示 Top 5 + `其余分类`，点击下钻明细。
- **双月日期选择器**：用统一语义样式类（如 `data-state="selected|in-range|today"`）控制高亮，**禁止在 Hover 时逐按钮拼接内联样式**。
- **最小窗口尺寸与高分屏**：支持 `900×600` 流畅使用（侧边栏在 `< 1024px` 可折叠为图标栏），完整适配 Windows `100% / 125% / 150% / 200%` DPI 缩放。
- **禁止碎片化补丁**：禁止在业务组件内堆积 `.hide()` 复用、魔法像素偏移或覆盖全局样式的局部 Hack。

---

## 五、分阶段重写里程碑、测试验收与数据安全红线

### 5.1 分阶段里程碑（每阶段独立提交、独立可验证）

| 阶段 | 交付内容 | 退出条件 |
| --- | --- | --- |
| **M0 · 脚手架与黄金样本** | 初始化新工程骨架、主题 Token、字体栈与滚动条样式；在 `fixtures/` 构造覆盖全部边界的**纯合成**微信 `.xlsx`、支付宝 GBK/UTF-8 `.csv`、含老版列缺省的合成 `.sqlite3`。 | 构建通过；设计系统组件预览页（含滚动条、下拉框、表头、空态）截图达标。 |
| **M1 · 核心领域与兼容层** | 实现 `model(i64分)`、`parser`（含内容嗅探）、`refunds`、`transfers`、`rules`、`sqlite`（兼容旧表 + 乐观锁 + 在线滚动备份）与 `portable` 路径策略。 | 全量领域单测与旧库只读副本迁移回归 100% 通过。 |
| **M2 · 主页面重构** | 按第四章规范实现侧边导航、「数据导入」+ 隔离预览弹窗（**干净组件，无 `.hide()` Hack**）、「账单明细」（条件批量条 + 全选表头 + 虚拟滚动 + 右键建规与人工退款匹配）、「规则管理」、「统计分析」（固定 Y 轴横滚 Nice-Ticks 折线图 + 环形图 + 下钻联动）与 CSV/Excel 导出。 | 全部交互联动可用；无控制台警告；窄窗 `900×600` 与 `1280×820` 布局无溢出/裁切。 |
| **M3 · 多协议 AI 助手层** | 实现 `openai` + `anthropic` 原生双协议客户端、8 组预设设置弹窗（异步测试连接 + 退出安全取消）、导入预览仅归类未匹配项 + 一键保存本地规则、统计页脱敏月度分析弹窗（含 JSON 透明核对）。 | Mock HTTP 单测全通过（含脱敏断言、401 掩码、400 回退、前缀 JSON 解析、离线降级）。 |
| **M4 · 打包、文档与切换** | 编写一键构建脚本（产出于 `output/` 且不含 `data/`）、更新 `README.md`/`AGENTS.md`，验证便携模式与老账本只读备份副本实机启动无误，再由用户确认切换。 | 新包独立解压可启动并建便携 `data/`；所有验收清单勾选完毕。 |

### 5.2 自动化测试矩阵

1. **解析与幂等**：支付宝未付款关闭收入排除、跨月关闭支出全额退款关联、部分退款净额、GBK 编码、重命名文件头嗅探、微信 `.xlsx` 句柄关闭、重复导入幂等且保留手动分类与人工退款关联。
2. **退款与划转**：微信等额歧义退款保持 `退款待匹配` 并支持人工关联；支付宝 0 元单；本人卡划转识别、尾号边界防误伤、手续费不误判为划转。
3. **规则引擎**：优先级降序、正则无效不崩溃、禁用规则跳过、兜底链顺序（手动 > 规则 > 微信类型 > 支付宝分类）、整数分汇总无 `0.1+0.2` 精度误差。
4. **数据库与便携**：旧版缺列 `ledger.sqlite3` 增量迁移无数据丢失、`revision` 乐观并发冲突报错、删减前滚动备份最多 5 份、仓库 `output/` 态 vs 独立分发便携态路径分流。
5. **AI 协议与隐私**：OpenAI 请求格式与 400 `response_format` 回退、Anthropic 原生 `POST /v1/messages`（`x-api-key`、`anthropic-version`、顶层 `system`、无 `Authorization`、`max_tokens` 默认值）、密钥掩码防泄露、8 预设切换、前缀文字/代码块 JSON 提取、幻觉分类/布尔 ID 拒绝、分批请求与聚合摘要**零卡号/零单号/零账号/长数字打码**断言、一键转规则幂等并命中后续导入。
6. **图表数学测试**：Nice-Numbers 刻度单测覆盖 `0`、`57`、`7871`（→ `0/2000/4000/6000/8000`）、`123456`、`0.8`，验证标签无溢出边界条件。

### 5.3 实机截图验收标准（必拍并人工肉眼复核）

必须在 `1280×820` 与窄窗 `900×600`（以及 Windows `125%` 或 `150%` 缩放）下截取以下界面：
1. **账单明细页（0 选中）**：无冗余空白批量条；下拉框带清晰倒三角；表头文字完整垂直居中无裁切；中文标题笔画细腻匀称。
2. **账单明细页（多选 ≥ 2 行）**：条件批量操作条平滑出现并显示净额汇总；全选复选框处于半选态。
3. **滚动条特写（垂直 + 水平）**：圆角滑块轨道透明纯净，**零棋盘格/点阵底纹**。
4. **月度支出趋势图（13+ 个月样本与 24+ 个月样本）**：最右侧 `2026-11` 等标签完整无裁切；Y 轴为整洁取整刻度；24 个月样本展示固定 Y 轴 + 极简横向滚动条，且默认停在最新月份；Hover 弹出跟随提示。
5. **导入预览弹窗**：结构干净无多余留白；触发模拟 AI 后清晰显示建议、置信度徽章、理由及一键「保存为本地规则」反馈。
6. **AI 设置与月度分析报告弹窗**：8 预设切换正确；API Key 默认掩码；分析报告可读且可展开查看发送的脱敏 JSON。

### 5.4 数据安全红线（不可逾越）

1. **开发、调试、单元测试与截图验收期间，严禁读取、修改、复制入库或覆盖用户真实的 `原始账单/` 和 `data/`（含 `ledger.sqlite3`、`custom_rules.json`、`ai_config.json`）。** 全部测试与截图一律使用 `fixtures/` 中的纯合成账单与临时目录。
2. 仅在最终交付前，由用户本人（或经用户明确授权后在**先做完整备份副本**的前提下）用新版对旧账本副本做只读打开验证，确认总笔数、净支出、净收入、未分类笔数、规则数量与人工退款关联 100% 一致。
3. Git `.gitignore` 必须始终排除 `data/`、`原始账单/`、`output/`、`*.sqlite*`、`*.db`、`*.csv`、`*.xlsx`、`*.xls`、`ai_config.json`、`.env*`、构建产物与虚拟环境；每次提交前核查暂存区与测试样本绝无真实账单或 API Key。
4. 未经用户确认，**禁止**强推、删除旧版代码/目录或发布 GitHub Release。
