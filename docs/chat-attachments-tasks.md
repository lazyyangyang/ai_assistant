# 聊天附件模块待办

A11 验证：backend 下使用项目虚拟环境运行 `-m pytest -q`，79 项通过。专项 `tests/test_attachment_chat.py` 通过 ASGI、临时 SQLite 和 JD Worker 验证仅附件发送、错版本回滚、重放、历史关联、普通会话续问、JD 分析和结构化提取。使用模型及事件发布替身，真实模型、Redis 重连和浏览器未在本轮联调。

A09 验证：前端生产构建成功，Vitest 14 个文件、51 项通过。组件测试覆盖拖放、输入法确认回车、失败附件阻止纯文字发送、预览并确认部分结果后提交仅附件消息。测试替换了传输与元数据接口，真实浏览器、服务端与模型的附件发送闭环仍待联调。

状态：A01—A12 已接入相应模块。A13 已按 T01—T12 逐项核对，当前阻断与实测见[逐项验收](verification/chat-attachments-a13-2026-11-02.md)。发布验收仍开放。见[实测记录](verification/chat-attachments-2026-11-01.md)。范围与参数见[详细设计](chat-attachments-design.md)，验收编号见[测试方案](chat-attachments-test-plan.md)。

A12：共享聊天面板将文件 ID、版本、部分文本确认与请求 ID 提交至普通聊天流或 JD 异步任务；通过 attachment_context 和历史消息展示文件名、版本、字符数、来源和警告，可选择已保存消息的附件追问。能力接口仅在附件开关打开、已核验端点及模型与当前配置匹配、上下文容量大于输出预留时开放四种文本格式。配置检查不检测 Worker 存活。生产构建成功，前端 Vitest 52 项通过，改动文件 ESLint 0 错误、1 条现有虚拟列表兼容性警告。后端能力与聊天专项 8 项通过；未在本阶段运行真实浏览器或模型。

A11：简历/面试使用 `POST /api/chat/stream`，JD 沿用 `POST /api/chat/runs`。上传完成后以 `attachment_ids`、`attachment_versions`（ID 到版本号）、可选 `accepted_partial_versions` 和 `client_request_id` 提交本轮附件。允许仅附件发送。同会话续问可单独传 `history_attachment_message_id`，由后端读取当时的附件关联并复核版本。普通附件请求重放返回 409；相同载荷附原 session_id、message_id 与 generation_status，供读取历史。JD 重放返回原任务。结果范围经 `attachment_context` 或历史消息的 `context_usage` 获取；JD 结构化阶段也使用完整附件输入并检查预算。结束面试指令须与附件分开发送。前端尚未接线。

A10：先用 `build_agent_messages` 构造当前请求实际使用的系统提示、历史、简历和 JD，再由 `services/attachments/context.py` 按本人附件 ID、指定版本和 ordinal 读取数据库文本。full_text 仅在提取字符数、片段顺序和预算检查通过后返回。附件正文以用户数据消息提供，来源清单包含版本、页码、章节、片段序号和警告。预算使用 UTF-8 字节数加消息开销的保守估算，并保留输出空间。超限返回 `CONTEXT_BUDGET_EXCEEDED`。A11 负责在写事务内复核并持久化关联及使用记录。

部署验收后才设置 `ATTACHMENT_VERIFIED_BASE_URL`、`ATTACHMENT_VERIFIED_MODEL` 和 `ATTACHMENT_CONTEXT_TOKENS`；后者默认 0。端点或模型与当前配置不符会拒绝附件上下文。现有聊天路由尚未提交附件，不在此阶段开放选择按钮。

A09 输入框：共享 ChatInput 支持选择、拖放、粘贴文件、按本人上传清单续传；卡片显示服务端确认字节、校验与解析状态、警告、分页纯文本预览。移除草稿不删除原件；暂停和取消上传为独立操作。失败或处理中附件阻止按钮和回车发送。partial 需查看预览并接受对应版本。输入法组合期间回车不发送。组件可向附件回调提交无文字消息；实际页面待 A10—A12 接入，服务端当前继续禁用选择入口。

A08 前端传输：`useAttachments` 读取服务端能力，按开关决定能否发起上传。文件哈希由独立 Worker 每次读取 1 MiB 并增量计算 SHA-256，分片哈希使用 Web Crypto。每个聊天输入实例最多同时处理两个文件，每文件最多并发两片。进度取服务器已确认字节，complete 返回后进入已提交状态。暂停保留服务端分片；恢复时重新校验文件并读取服务器清单。刷新后由当前账号的可续传列表恢复，浏览器不保存文件内容或凭证。A09 接线前页面没有上传入口；浏览器断网、内存峰值、身份切换及真实 HTTP 联调仍待验收。

A07 维护：在 backend 目录运行 `.\.venv\Scripts\python.exe -m scripts.maintain_attachments`，默认以只读 SQLite 连接预览，输出目标路径、过期数、预留修复数、缺失原件数和拟删除文件量。确认数据库和附件目录属于同一部署，再追加 `--execute --confirm-database "<数据库路径>" --confirm-root "<附件根目录>"`。先持久化过期标记并释放预留，再复核关联和任务、删除识别出的文件；中断后可重跑。缺失原件只报告。维护扫描期间会占用 SQLite 写锁，宜在低流量时执行；未知文件保留。

2026-11-01 · A06：Worker 在受限子进程内解析 TXT/MD、PDF 和 DOCX，提交时复核租约并在同一事务保存状态、覆盖统计和版本化片段。文字保留 UTF-8/BOM、换行和空格；PDF 记录页码，含图片、空白页或页提取错误时给出提示；DOCX 按正文块、表格行编号，页眉页脚等遗漏内容有警告。每段不超过 16384 字符，最多 4096 段，达到提取限制会标记 partial。仅附件所有者能读取元数据和分页纯文本预览。解析失败保留已校验原件。OCR、浏览器交互、模型上下文和真实容量仍待后续模块验证。

2026-11-01 · A05：独立附件 Worker 每次领取一个 finalize 任务，在子进程校验整文件，短事务复核 token、generation、有效期及上传状态，再发布原件并排队 parse。哈希不符直接失败；超时和暂时性故障允许初次执行后最多三次重试。发布后事务中断时，接手者会重新核对原件大小与哈希。超时、失去租约和正常停机均回收本次子进程；强杀后遗留的临时文件由 A07 对账。Windows 子进程设置内存上限和单进程 Job Object，实际生产负载与资源上限仍待 T11 验收。

**本地启动与停止**：从 backend 目录使用与 API 相同的 SQLite URL 和附件根目录，确认目标库已迁移至 `a015_upload_media_type`，配置 `CHAT_ATTACHMENTS_ENABLED=true` 后执行 `.\.venv\Scripts\python.exe -m app.workers.attachments`。在该 Worker 终端按 Ctrl+C 停止；正在执行的任务在 30 秒租约到期后可由重启的 Worker 领取。该 Worker 依次消费校验与解析任务；聊天文件选择入口待前端与模型上下文接入。

A06 验证：从 backend 使用项目虚拟环境执行 `-m pytest -q`，71 项通过、0 项失败。真实文件用例见 `backend/tests/test_attachment_parsers.py`，上传、子进程与预览权限用例见 `backend/tests/test_attachment_uploads.py`。覆盖混合空白页 PDF、DOCX 正文与表格顺序、页眉警告、ZIP 限额、非法编码、字符限额、伪 PDF 保留原件和跨账号预览拒绝。尚未完成 T06 全矩阵或浏览器联调。

A05 验证：Windows 项目虚拟环境、临时 SQLite 和临时附件目录，backend 下运行 `.\.venv\Scripts\python.exe -m pytest -q`，62 项通过、0 项失败。专项见 `backend/tests/test_attachment_uploads.py`。实际子进程验证合并、哈希失败与超时回收；租约接管和发布后恢复使用构造的中断状态；尚未执行整台 Worker 强杀和容量压测。

2026-11-01 · A04：上传初始化、本人可续传列表、状态、二进制分片、complete 与取消已接入。SQLite 短写事务串行预留配额，接收请求体期间不持有写锁，发布分片前重新核对状态。过期上传返回 410，配额计算排除过期预留，过期文件的定期物理回收待 A07。迁移 `a015_upload_media_type` 保存幂等比较用的声明类型。当前只按后缀与声明类型准入，内容检测待 A06。

A04 专项：`backend/tests/test_attachment_uploads.py` 使用真实 ASGI 路由、临时 SQLite 和临时文件，覆盖并发配额争抢、乱序与重复片、哈希/长度错误、越权、过期、取消与重复 complete。浏览器断网、多进程故障和反向代理限制仍待联调。

2026-11-01 · A02/A03：新增七张附件相关表，旧消息无需回填。迁移和回退在含合成用户、简历、会话及消息的临时 SQLite 库验证。回退到 `a013_chat_runs` 将删除七张新表；已保存附件的部署应先关闭开关并保留表和文件，需要降级数据库时先备份并验证恢复。

本地存储按服务端 ID 定位、流式校验、在同一文件系统以硬链接原子发布；部署卷必须支持硬链接。磁盘容量检查接受已有预留量，跨请求的配额预留事务在 A04 接入；中断后可按清单复核文件，孤儿扫描及回收在 A07 接入。

验证：在 backend 使用项目虚拟环境运行 `-m pytest tests/test_attachment_migration.py tests/test_attachment_storage.py tests/test_attachment_capabilities.py tests/test_auth_migration.py tests/test_chat_stream.py -q`，13 项通过。未迁移用户库，尚未验收进程强杀、真实磁盘满、HTTP 上传或端到端聊天。

2026-10-31 · A01：新增受认证的 `GET /api/attachments/capabilities`、默认关闭的开关、限额配置、附件状态及错误协议。上传和解析链路接入之前，所有格式均返回禁用原因。专项测试位于 `backend/tests/test_attachment_capabilities.py`；T01 的上传边界与配额竞争、T10 的浏览器验收待后续模块。

## 第一阶段：可验证的上传与文本聊天闭环

| 编号 | 模块与预计文件 | 待办与完成标准 | 依赖 / 测试 |
|---|---|---|---|
| A01 | 配置与协议：`backend/app/config.py`、`.env.example`、`schemas.py` | 定义限额、状态、错误码、能力与附件 DTO；增加开关；实际依赖不可用时 capability 禁用 | 无；T01/T10 |
| A02 | 数据与迁移：`models/attachment.py`、`models/chat.py`、`models/__init__.py`、`alembic/versions/` | 新表/索引/外键/请求幂等记录；旧消息兼容；迁移升级及回退方案；不直接迁移用户库 | A01；T02/T12 |
| A03 | 存储：`services/attachments/storage.py` | 流式写入、临时与最终路径、原子发布、大小/哈希检查、空间预留与对账；禁止用户路径 | A01；T03/T09 |
| A04 | 上传：`routers/attachments.py`、`services/attachments/uploads.py`、`main.py` | 初始化、上传片、状态、complete、取消；配额原子检查；幂等、越权检查、过期；complete 排队不阻塞请求 | A02/A03；T01—T04 |
| A05 | Worker：`workers/attachments.py`、`services/attachments/jobs.py` | 持久任务、租约心跳、generation 防旧写、失败重试、取消、子进程回收；提供启动/停止说明 | A02/A03；T05/T11 |
| A06 | 解析：`services/attachments/parsers/` | TXT/MD/PDF/DOCX；正文表格顺序、页段来源、覆盖与警告、格式检测/资源限制；复用解析不引入简历副作用 | A05；T06/T09 |
| A07 | 维护：`backend/scripts/maintain_attachments.py` | 默认 dry-run，明确目标后 --execute；清过期/孤儿、释放配额、避免删除关联文件；故障对账 | A03—A05；T05/T12 |
| A08 | 前端传输：`lib/attachmentsApi.ts`、`workers/fileHash.worker.ts`、`hooks/useAttachments.ts` | 能力加载、增量哈希、分片并发、已确认进度、暂停/重试/取消、重选文件续传；复用 http/auth/operation guard，不新增 Token 存储 | A04；T03/T04/T08 |
| A09 | 输入框：`components/chat/ChatInput.tsx`、新增 `AttachmentCard.tsx`、`hooks/ChatInput/useChatInput.ts`、`lib/i18n.ts` | 文件选择/拖拽/粘贴图片入口、卡片、错误与预览、发送门槛、仅附件消息；未支持图片时说明原因；不影响语音和中文输入法 | A08；T07/T10 |
| A10 | 模型上下文：`services/attachments/context.py`、`agents.py` | full_text 预算、附件数据隔离、来源与版本记录；长文档显式拒绝，不静默截断；核验当前提供方容量 | A06；T06/T07 |
| A11 | 聊天后端：`routers/chat.py`、`schemas.py` | 发送前验证、同事务关联、请求幂等、空文本附件发送、新 SSE 事件、历史 DTO；历史附件由数据库加载；保留 JD/面试流程 | A02/A10；T07/T08 |
| A12 | 聊天前端：`hooks/useStreamChat.ts`、`hooks/ChatPanel/useChatPanel.ts`、`components/chat/ChatPanel.tsx`、`types/chat.ts`、`lib/api.ts`、面试页面 Hook | 传递附件/请求 ID、SSE 范围展示、历史卡片、流中止与失败重试；所有入口一致，不能只完成一个页面 | A09/A11；T07/T08/T10 |
| A13 | 联调发布：测试目录、README、architecture、AGENTS.md | 运行完整验收、记录证据和缺陷；按实际实现更新架构条目；部署配置、Worker 运维、备份与回滚说明 | 全部；T01—T12 |

实施顺序：A01 → A02/A03 → A04/A05 → A06/A07/A08 → A09/A10/A11 → A12 → A13。表格表示依赖关系，不代表授权后台自动并行代理。

## 第二阶段：完成其余格式及长文档体验

- [ ] B01 DOC 转换：实现受控转换适配器，验证 Windows 进程回收、宏/网络禁用与字体依赖；T06/T09/T11。
  - 补测 Worker 失去租约后丢弃迟到的转换结果。后端全量回归 107 项通过、3 项因缺容器跳过。随后加入真实上传至预览的专项用例，最终 DOC 专项 4 项通过、4 项因缺容器跳过。目标主机可执行转换、输出限额、超时回收及 Worker 预览四项检查。
  - 当前进度：已接入上传、能力查询、独立 Worker 与分版本文本预览。默认关闭。使用替身转换器及真实临时数据库验证分片上传、合并、DOC 任务处理与预览，相关后端回归 32 项通过，真实容器用例 1 项跳过。目标主机的容器验收及真实端到端测试仍开放。
  - 已启动。独立适配器 `backend/app/services/attachments/doc_converter.py` 使用固定本地镜像 ID，通过标准输入交给 antiword 提取文字。专项 `tests/test_doc_converter.py` 的 3 个模拟用例通过，覆盖无效签名、隔离参数与超时清理调用。本机未找到 Docker CLI，真实 DOC 中文提取、容器回收和资源限制待验。上传能力保持关闭，后续需准备镜像和样本，并接入独立 Worker。
  - 已提供[转换镜像、合成 Word 97 样本构建步骤与真实冒烟用例](../backend/converters/doc/README.md)。真实用例使用首段、中文及末段标记校验提取结果；本机缺少 Linux 容器运行时，实测待执行。
- [ ] B02 扫描 PDF 与图片 OCR：逐页任务、失败页重试、原页与识别文本对照；T06/T10。
- [ ] B03 图片理解：针对实际模型接口实现视觉输入、像素与请求大小预算、历史图片恢复；以真实接口验收，不把 OCR 当作理解图片；T07/T13。
- [ ] B04 长文档：片段检索、来源引用、分段摘要及聚合任务、上下文预览和明确模式选择；T07/T13。
- [ ] B05 参数校准：根据负载测试调整 100 MiB/500 页等默认值，说明支持容量；T11。

第一阶段通过只表示文本格式与可靠传输闭环，不表示用户要求的 DOC/图片/扫描件全部完成。完整需求交付需要 B01—B05 完成，或用户明确调整范围。

## 每项交付记录模板

`任务编号 / 实际文件 / 实现范围 / 检查命令 / 通过与失败数量 / 测试环境 / 未验证项 / 证据路径 / 剩余缺陷`。未运行不得勾选通过，Mock 与真实解析、浏览器、模型验证分列。实现前保留现有工作区改动，不默认提交、部署或迁移。
