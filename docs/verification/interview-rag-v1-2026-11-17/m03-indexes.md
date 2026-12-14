# M03 分块与索引执行记录

日期：2026-11-17，Windows PowerShell。沿用原工作区并保留已有改动；未改真实 `.env`、未迁移用户库、未启动生产 Worker、未调用真实 Embedding/聊天模型，未提交或部署。

## 实现及选择

新增 `a017_interview_indexes`、`models/interview_index.py`、`services/interview_index.py`、`workers/interview_indexes.py`。SQLite 保存构建记录和分块 JSON 向量，不增加外部索引副本或向量库。该选择用于当前规模的事务/授权验证，尚不是生产容量结论。

- `source-slices-v1` 按已有解析片段的顺序分块，不跨源片段合并；因此不会产生跨页块。保留源片段 ID/ordinal、真实页码（DOCX 为 null）、章节、片段内 Unicode 字符起止偏移、块原文和 SHA-256。纯空白块不嵌入，原解析内容仍保留。长段按字符界限切开；术语/事实跨块召回效果留给 M05 评测，不声称这种初始策略最优。
- 构建唯一键为 user/attachment/result_version/config_hash；配置哈希包含策略、配置版本、Embedding 模型/维数、端点、块长度及输入/块数限额，不含密钥。同配置重复排队返回同一记录；改变配置产生新构建。旧配置/解析版本对当前状态查询视为 stale，历史构建保留。
- queued → building → ready/failed；过期租约可接管，token+generation 防旧 Worker 提交。每次领取及发布复核所有者、文件状态和解析版本；每批调用前和写入后复核租约/版本。没有持有数据库事务等待提供方响应。
- 每批保存未发布块；仅完整源码哈希、块清单、向量数量/维数/有限数值与非零向量检查通过后，短事务原子发布 ready 和 manifest_hash。内部 `read_ready` 检查所有者/当前版本/配置/状态/块数/清单哈希，拒绝 building/stale/损坏构建。
- 解析 coverage 字符数与片段总字符数不符时拒绝构建。可识别失败清理未发布块；普通提供方失败自动重试至上限，日志/错误字段不保存提供方异常正文。取消进程任务会留待租约过期接管；接管重建未发布块，不复用不完整产物。显式失败重试重开一个有限尝试周期。
- `GET /api/interviews/materials/{id}/index`、`POST .../index/retry` 受本人权限约束，排队必须提交当前 result_version；partial 还需 accepted_partial_version 匹配。列表/前端显示独立索引状态及建立/重试按钮，不将索引就绪等同面试生成就绪。
- 永久删除未引用附件时同时清理派生索引；已有快照引用继续阻止删除。维护扫描保护 queued/building 构建使用的原件，过期原件清理时同步清除派生表。所有清理仍遵守原有确认数据库/根目录边界。

## 参数与运行

默认 `INTERVIEW_INDEX_ENABLED=false`，还需 `INTERVIEW_PROJECT_ENABLED=true` 及显式 `INTERVIEW_RETRIEVAL.embedding_model`、正数 `embedding_dimensions`。API 与索引 Worker 必须使用相同数据库及模型/端点配置。SDK 复用已安装的 OpenAI 兼容客户端和现有密钥配置；本批只检查本地 SDK 签名，没有运行真实调用。SDK 隐式重试关闭，重试交给持久构建。

默认块长 1200 字符、最多 512 块（可配置 1～2048）、最多 4096 维、每批 16（1～64）块、单块最多 16000 UTF-8 字节、单请求 30 秒、全构建 600 秒、自动尝试最多 3 次。租约为单请求超时+15 秒，每批调用前续租。超过限额明确失败，不截掉资料来伪造成功。单块字节限制不是已验证的提供方 Token 限额，真实提供方可能仍拒绝。

部署前确认目标数据库并执行迁移；本批未对用户库执行。完成提供方配置与容量核验后，从 backend 启动：`.\.venv\Scripts\python.exe -m app.workers.interview_indexes`。Worker 单次领取一个作业；SQLite 锁冲突退避 1 秒。Ctrl+C 取消当前本地协程，未发布工作在租约到期后由重启 Worker 接管；不保证提供方停止计算或计费。

关闭索引开关阻止新排队/领取和内部读取；已经在运行的单次构建使用领取时配置，可能完成保存旧构建，但不会被当前不同配置当作可用结果。关闭资料面试开关仍保留已授权历史快照读取。有构建记录时迁移拒绝破坏性 downgrade；回退通过关闭入口并保留表完成。

## 实际验证

| 范围 | 命令 | 结果 |
| --- | --- | --- |
| 后端回归（backend） | `.\.venv\Scripts\python.exe -m pytest -q tests/test_interview_index.py tests/test_interview_preparation.py tests/test_interview_retention.py tests/test_attachment_migration.py tests/test_attachment_maintenance.py tests/test_interview_contracts.py` | 43 passed，16.72s，退出码 0；当时尚未加入末尾存储样本 |
| 最终索引专项（backend） | `.\.venv\Scripts\python.exe -m pytest -q -s tests/test_interview_index.py` | 16 passed，3.58s，退出码 0；与回归有重叠，不累加成独立 59 项 |
| 前端专项（frontend） | `pnpm exec vitest run src/components/chat/InterviewPreparation.test.tsx src/components/chat/InterviewUploads.test.tsx src/lib/interviewDraft.test.ts` | 3 文件、11 passed，6.40s，退出码 0 |
| 构建（frontend） | `pnpm run build` | 退出码 0；TypeScript/生产打包通过 |
| ESLint（frontend） | `pnpm exec eslint src/components/chat/InterviewPreparation.tsx src/components/chat/InterviewPreparation.test.tsx src/lib/interviewApi.ts` | 退出码 0，无输出 |

测试使用真实临时 SQLite、ASGI（索引路由权限测试替换身份依赖）、确定性 Embedding 替身。覆盖来源映射、输入/块限额、非有限/错维/零向量拒绝、分批半成品不可读、模型回调期间另一 SQLite 写事务成功、配置变化、过期租约旧写者拒绝、重解析时丢弃结果、协程取消后接管、有限失败重试、异常正文不入库、缺源文本拒绝、partial API 准入、越权和迁移回退保护。

迁移仅指向 pytest 明确创建的临时文件，验证 a016→a017→a016（空索引表）→a017；有构建记录时拒绝回退。首轮后端 23 项通过，追加检查后得到上述结果。测试沙箱外执行经过工具审批；构建/ESLint 在沙箱内。保留既有 Vite `__dirname` 未来兼容提示。

存储样本：16,384 个合成汉字、128 块、每块 128 维常量向量、每批 16 块；SQLite 构建（含替身）0.2302 秒，读取并验证清单 0.0295 秒。无真实网络等待，仅一次样本，不是 P95、峰值内存或并发容量数据。它说明当前实现可在本地持久化并校验小样本，不能据此声称检索质量或生产吞吐达标。

## 剩余工作

M03 实现已接入，完整 T03/G1 验收仍开放：未运行真实独立进程强杀/跨进程发布竞态、真实 Embedding、四格式完整索引链路、默认最大容量、1/5/10 并发、内存和锁等待压测。向量查询尚未接入面试，缺少语义召回评测；M05 决定是否需要重叠块/混合检索/重排。

下一模块 M05/M06：会话文件白名单及快照配置约束、多轮查询与召回、证据快照及预算；同时继续 M04 的索引读取/失效时序矩阵。资料面试生成仍禁用，不标记全部模块完成。
