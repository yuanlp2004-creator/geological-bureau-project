# 06 样品队列模块导读（`sample-queues`）

> **TL;DR**：`sample-queues` 模块负责采集前的样号预录、长度模式管理、重复次数校验、`.sam`/`.xlsx` 导入导出与差异确认，以及队列项与采集结果的事务内关联和采后重命名；它不执行 CCD 采集，也不负责已采集谱图的查看编号维护。

## 速查卡片

| 项目 | 内容 |
| --- | --- |
| 清单键 / 版本 | `sample-queues` / `0.1.0`（权限：`samples.read` / `samples.write`；依赖：`core`, `auth`） |
| 对应步骤 | 准备阶段 — 样号与样品队列（导航入口 `/samples`） |
| 后端入口 | [`app/backend/api/sample_queues.py`](../../app/backend/api/sample_queues.py)（`/api/v1/sample-queues`） |
| 前端入口 | [`SampleQueuePage.tsx`](../../app/frontend/src/pages/sampleQueues/SampleQueuePage.tsx) |
| 核心数据表 | `sample_queues`、`sample_queue_items`、`sample_queue_options`、`sample_queue_runtime_state`、`audit_events`（采集边界确认样号见 v38 表 `acquisition_sample_numbers`） |
| 核心验证测试 | [`test_sample_queues.py`](../../app/tests/test_sample_queues.py) |

## 1. 模块定位与边界

`sample-queues` 是采集前后的样号清单真相源，服务于样品摄谱页与 `.sam`/`.xlsx` 交换：

- 维护**当前活动队列**（`sample_queue_runtime_state`）及各队列的样号长度规则（`10` 字节旧版 / `12` 位 / `20` 位）。
- 解析与导出旧版 `.sam` 文本（GB18030 / UTF-8-SIG 自动判定与歧义确认）以及现代 `.xlsx` 工作簿。
- 向采集模块暴露带 `connection` 参数的事务内方法（`attach_acquisition`、`rename_linked_item`、`release_acquisition`），确保队列关联与采集状态同提交、同回滚。

**模块边界**：

- **负责**：样号规范化、标准样别名归一化（`S0–S9` / `SA–SF`）、重复次数（`0–10`）、队列项顺序维护与使用中防删保护。
- **不负责**：自动执行激发或遍历队列；维护已采集样品的独立确认标签（v38 迁移 [`v38_capture_sample_numbers.py`](../../app/backend/migrations/v38_capture_sample_numbers.py) 将确认样号移入采集边界表 `acquisition_sample_numbers`，与旧版查看记录隔离）。

## 2. 代码入口总览

| 层级 | 文件 | 核心职责 |
| --- | --- | --- |
| API 边界 | [`api/sample_queues.py`](../../app/backend/api/sample_queues.py) | 队列 CRUD、当前队列选择、采后重命名、`.sam`/`.xlsx` 导入导出（Base64/文本二选一）与导出审计 |
| 队列服务 | [`modules/sample_queues.py`](../../app/backend/modules/sample_queues.py) | `SampleQueueService`：队列生命周期、差异确认导入、`_replace_items`、事务内采集关联/释放与 `_queue_mutation` 守卫 |
| 样号与 SAM | [`modules/sample_numbers.py`](../../app/backend/modules/sample_numbers.py) | `OLD_STANDARDS`、`normalize_name()`、`_parse_lines()`、`_resolve_sam()` 双编码歧义检测、`write_sample_numbers()` |
| Excel 交换 | [`modules/sample_workbook.py`](../../app/backend/modules/sample_workbook.py) | `read_sample_workbook()` / `write_sample_workbook()`：ZIP 大小防护、隐藏 `样号设置` 工作表与单元格类型校验 |
| 边界迁移 | [`migrations/v38_capture_sample_numbers.py`](../../app/backend/migrations/v38_capture_sample_numbers.py) | 新建 `acquisition_sample_numbers`，将 v36 `spectrum_viewer_sample_numbers` 的 `sample:*` 标签隔离迁入采集边界 |
| 前端页面 | [`SampleQueuePage.tsx`](../../app/frontend/src/pages/sampleQueues/SampleQueuePage.tsx) | 样号录入（按 `S`/`D`/普通样前缀继承当前方法默认重复次数）、脏守卫、队列切换与导入导出交互 |

## 3. 核心对象与数据表

- **`sample_queues`**：队列主表，含 `name`、`status`（`draft`/`ready`/`completed`）、`source_sha256`、`created_by` 及时间戳。
- **`sample_queue_items`**：队列项表，通过 `position` 和 `_renumber()` 维持连续顺序。关键字段：
  - `source_name`：导入或录入时的原始样号。
  - `pre_name`：采集前名称（导出 `.sam`/`.xlsx` 使用此列）。
  - `post_name`：采集后确认名称（通过 `rename` 或 `rename_linked_item` 写入）。
  - `repeats`：`0–10` 重复次数；`repeats == 0` 的行在 `pending()` 中会被跳过，不自动激发。
  - `expanded_bands`：`repeats if repeats else 1`（用于兼容旧版谱带展开计数）。
  - `spectrum_hash`：64 位小写十六进制 SHA-256，关联完成后非空，作为防删防改锁。
- **`sample_queue_options`**：保存每个队列的 `name_length`（`10` / `12` / `20`，默认回退为 `10`）。
- **`sample_queue_runtime_state`**：单行表（`id=1`）记录当前选中队列 `queue_id`。
- **`acquisition_sample_numbers`（v38）**：采集边界确认样号表，主键 `sample_id`，含 `number_name`、`number_position`、`number_group`；从 v36 迁移的历史标签统一归入 `legacy:task:<task_id>` 分组，避免跨任务误合并。

## 4. 主流程与关键机制

```text
录入 / 导入（.sam 或 .xlsx）
  ├─ 解析与全量校验（先校验再开写事务，非法文件绝不污染现有队列）
  │    ├─ .sam：_resolve_sam()（BOM / ASCII / GB18030 vs UTF-8-SIG 双候选对比）
  │    └─ .xlsx：read_sample_workbook()（≤5MB、解压 ≤25MB、读 样号 / 样号设置 表）
  └─ _import_items()  [BEGIN IMMEDIATE]
       ├─ 无匹配队列 -> 新建队列并写 sample_queue_options + audit
       ├─ 同 source_sha256 且无差异 -> 幂等返回现有队列
       └─ 存在差异
            ├─ 无 replace_revision -> 返回 409 queue_import_confirmation_required + differences
            └─ 携带匹配 revision -> 替换队列项、更新 source_sha256 与审计

采集关联与状态推进（由采集模块在自身写事务内调用）
  ├─ attach_acquisition(conn) -> 写入 spectrum_hash，刷新状态为 ready / completed
  ├─ rename_linked_item(conn) -> 校验全队列长度兼容性后同步更新 post_name 与审计
  └─ release_acquisition(conn) -> 仅在指纹匹配时清空 spectrum_hash 并刷新状态
```

1. **SAM 双编码歧义确认**：`_resolve_sam()` 优先识别 UTF-8 BOM（`utf-8-sig`）和纯 ASCII（`gb18030`）；否则同时尝试 `gb18030` 和 `utf-8-sig`。若两种编码均合法但样号结果不同，抛出 409 `sam_encoding_ambiguous` 并列出逐行差异供用户确认；同一 SHA-256 再次导入时，`import_bytes()` 会从最近一条 `sample_queue.sam_import` 审计记录中复用已确认的编码。
2. **差异确认与防竞态**：`_import_items()` 计算包含队列行、现有项、文件哈希、新项与 `name_length` 的 `revision` 指纹；未确认或 `revision` 过期时返回 409，避免静默覆盖。
3. **仅 SAM 合并同名草稿**：按 `source_sha256` 查不到已有队列时，仅 `file_type == 'sam'` 会尝试复用同名 `status='draft'` 队列；`.xlsx` 导入在文件名冲突时始终创建新队列。
4. **队列状态推导**：`_status()` 以 `pending(item)`（未关联且 `repeats > 0`）判定是否仍有待采项：无待采项且已有采集结果 → `completed`；无待采项且未采集 → `draft`；有待采项且已有采集或非 `draft` → `ready`。
5. **位置安全重排**：`_replace_items()` 先将保留行的 `position` 整体平移至目标范围之外（`+offset`），再按新顺序写回，避免唯一约束冲突。

## 5. 关键约束与避坑点

- **字节长度 vs 字符长度**：`normalize_name()` 中 `name_length=10` 校验的是 **GB18030 字节数 ≤ 10**（兼容旧版 SAM 10 字节槽位），而 `name_length=12/20` 校验的是 **字符数 `len(value) ≤ name_length`**。导出 `.sam` 时强制按 `10` 字节校验，超长新版样号不能强行写入旧 `.sam`。
- **标准样别名映射**：`OLD_STANDARDS` 将 `S0–S9`、`SA–SF` 统一归一化为 `S0–S15`；逗号 `","` 和空白字符串会被归一为空样号 `""`。禁止控制字符与 `\/:*?<>|`。
- **缩短长度模式必须核对全队列**：`rename_linked_item()` 和 `update()` 在切换 `name_length` 前会检查队列中**所有**现有 `pre_name` 与 `post_name`，防止截断其他样号。
- **已关联项不可删不可改采前参数**：拥有 `spectrum_hash` 的队列项在 `_assert_removable()` 和 `_replace_items()` 中禁止删除、清空或修改 `pre_name`/`repeats`（仅允许排序和采后命名）。此外 `@_queue_mutation` 还会捕获数据库触发器抛出的 `IntegrityError("queue item in use")` 并转为 409 `queue_item_in_use`。
- **Excel 安全限制**：`.xlsx` 导入限制文件 `≤ 5 MB`、ZIP 成员 `≤ 512` 个、解压总大小 `≤ 25 MB`、最多 `1000` 条记录；公式单元格会被拒绝，样号须为文本或不超过 15 位的整数。
- **API 输入二选一**：`POST /api/v1/sample-queues/import` 要求 `content` 与 `content_base64` 必须且只能提供其一；`.xlsx` 强制要求 `content_base64`。
- **导出审计在 API 层完成**：`export_sam()` / `export_workbook()` 本身只返回字节与 SHA-256；审计事件 `sample_queue.sam_export` / `sample_queue.xlsx_export` 由路由层写入。

## 6. 推荐阅读顺序与修改自检

**推荐阅读链**：`sample_numbers.py`（`normalize_name` / `_resolve_sam`）→ `sample_workbook.py` → `sample_queues.py`（`pending` / `_status` → `create` / `update` → `_import_items` → `_replace_items` → `attach_acquisition` / `rename_linked_item`）→ `api/sample_queues.py` → `migrations/v38_capture_sample_numbers.py` → `SampleQueuePage.tsx`。

**修改自检清单**：

- [ ] `name_length` 为 `10`（字节）与 `12/20`（字符）的边界及旧 `.sam` 导出拦截是否一致？
- [ ] `.sam` 同内容重复导入是否幂等，双编码冲突是否仍返回 `sam_encoding_ambiguous`？
- [ ] 导入存在差异时是否要求 `replace_revision` 确认且未在校验失败时修改原队列？
- [ ] 删除/清空/替换是否拒绝破坏已关联 `spectrum_hash` 的队列项？
- [ ] 采集调用 `attach_acquisition` / `rename_linked_item` / `release_acquisition` 是否复用调用方 `connection` 而不自行提交？
- [ ] 队列项与采集界面显示的重复次数是否保持同一来源？

**最小验证命令**（在 `E:\地质局\app` 下执行）：

```powershell
pytest tests/test_sample_queues.py -q
```

← 上一篇：[05 旧方法与配置迁移](05_旧方法与配置迁移_legacy-migration.md) | [返回代码导读索引](README.md) | [项目阅读指南](项目阅读指南.md) | 下一篇：[07 旧光谱迁移](07_旧光谱迁移_spectrum-migration.md) →
