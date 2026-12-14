# 资料面试 V1 契约（M07/M08 受理与交互实施状态）

索引实现与实际验证见 [M03 记录](verification/interview-rag-v1-2026-11-17/m03-indexes.md)，内部检索/证据服务见 [M05/M06 记录](verification/interview-rag-v1-2026-11-17/m05-m06-retrieval.md)。当前资料列表读取真实构建状态，`can_start` 仍为 false。迁移头为 a019_interview_reports。`GET /api/interviews/materials/{attachment_id}/index` 和 `POST .../index/retry` 已实现，后者要求 result_version；partial 另需 accepted_partial_version。索引配置和完整性验证不代替会话白名单、证据及轮次约束。

日期：2026-11-17。已实现协议、准备/索引、资料专属任务受理、检索/证据/生成 Worker、显式重试/单轮降级、逐题报告及页面交互/历史。执行和报告入口默认关闭，真实链路未验收，不得据此宣布 G1/G2/G3 通过。本文明确标为“目标”的接口仍是开发目标。

## 已实现接口与配置

`GET /api/interviews/capabilities` 要求现有 Bearer 身份，响应 `Cache-Control: no-store`。默认返回：

```json
{"schema_version":"interview-v1","enabled":false,"code":"INTERVIEW_PROJECT_DISABLED","reason":"项目资料面试尚未启用","formats":["txt","md","pdf","docx"]}
```

`formats` 是本版目标格式，不能据此认定资料可用于检索。`INTERVIEW_PROJECT_ENABLED=true` 且数据库含两张准备表时可返回 `preparation_enabled=true`。新增 `INTERVIEW_RUNS_ENABLED=false` 独立执行开关；只有显式打开它，同时开启项目/索引/聊天任务、配置完整模型/Embedding/容量并安装 a018 所需表时，能力查询才返回 `enabled=true`、`INTERVIEW_READY`。这表示配置允许受理，不证明 Redis/Worker 在线、提供方容量已验证或发布门禁通过。每个会话另由 execution 查询及受理时复核资料与索引。当前用户环境未打开开关，目标主机真实验收仍待完成。

容量配置位于 `INTERVIEW_RETRIEVAL`，模型、Embedding 名称默认空、容量及维数默认 0；这些是未核验状态，不采用猜测容量。top-k/阈值为开发初值，M05 评测后再冻结。仅能力与历史读取不会调用真实模型。

向量服务支持独立 `EMBEDDING_BASE_URL` / `EMBEDDING_API_KEY`，须成对配置；只配置一项时索引与执行不可用，不能混用聊天密钥。两项都为空时兼容共用 `OPENAI_BASE_URL` / `OPENAI_API_KEY`。聊天、出题与报告仍使用原聊天提供方。索引身份绑定向量端点，准备快照分别绑定聊天及向量端点；缺少新字段的旧快照仍可历史读取，但须新建准备才能生成。密钥不进入索引/快照，单独轮换密钥不改变索引身份。默认向量批量为 10；百炼 `text-embedding-v4` 可配置 1024 维、每批最多 10 条。API、索引 Worker、聊天 Worker 须使用一致配置并在修改后重启。配置接入不等于真实向量服务验收。

任务接口 `/api/chat/runs` 及兼容流接口 `/api/chat/stream` 接收以下附加字段：

| 字段 | 默认值 | 语义 |
| --- | --- | --- |
| interview_mode | ordinary | ordinary / project，独立于原有 new/followup/update |
| interview_snapshot_id | null | 服务端创建的会话快照 ID |
| retry_of_run_id | null | 用户显式重试的失败任务 ID |
| retrieval_fallback | none | ordinary_once 仅表示本轮降级，不能改变会话模式 |

上述兼容聊天入口不受理 project：执行配置未开放时返回 503，开放后返回 422 并要求使用下述资料专属入口，不会回退普通模型。ordinary 携带后三项非默认值返回 422 `INTERVIEW_MODE_CONFLICT`。非面试 agent 使用 project 同样返回 422。旧请求及普通任务哈希保持兼容；资料专属请求使用独立哈希，包含请求和快照完整哈希。

错误体统一采用 `{"detail":{"code":"INTERVIEW_PROJECT_DISABLED","message":"项目资料面试尚未启用"}}`。准备服务已使用 `INTERVIEW_RESOURCE_UNAVAILABLE`（404）、`INTERVIEW_VERSION_CONFLICT`（409）、`INTERVIEW_NOT_READY`（409）、`INTERVIEW_REQUEST_CONFLICT`（409）。内部检索另有预算、配对、执行权和引用错误，见下节；不得把模型故障或检索故障报告为零命中。

## 准备与快照（已实现）

`POST /api/interviews/preparations`，示例：

```json
{
  "client_request_id":"browser-generated-uuid",
  "mode":"project",
  "resume_id":"resume-id",
  "resume_version":1,
  "jd_context":null,
  "materials":[{"attachment_id":"attachment-id","result_version":1,"accepted_partial_version":null}]
}
```

必选一个简历、1～5 个不重复文件；版本必须为正整数；partial 确认必须与选择版本相同；未知字段拒绝。用户 ID、简历正文、文件名、内容哈希、索引 ID 由服务端读取，不能信任客户端提交值。省略 JD 与 null 均表示按简历面试，不从其他会话补齐。

第二批将“准备确认”与“开始生成”拆开：确认仅要求本人资料已解析为 ready/partial、格式受支持、版本一致且 partial 已接受。短写事务创建会话、不可变快照、文件引用和幂等记录，不创建消息或任务；任何失败全部回滚。无网络调用持有写事务。相同用户/请求 ID + 相同规范化内容重放同一快照；不同内容返回 409。没有更新快照接口，更换简历、JD、文件集合或版本必须新建准备。索引完整发布与配置匹配检查留给 M03/M07 的开始阶段；当前确认结果始终 `can_start=false`，不放宽开始面试所需的可检索准入条件。

快照保存：schema_version、user_id、session_id、mode、resume（id/version/title/content/sha256）、jd_context/jd_sha256（可空）、materials（附件 ID/版本/原名/原件哈希/解析覆盖/警告/确认 partial 的服务器时间）、配置完整快照与哈希、created_at。确认时不绑定尚未发布的索引；后续开始时需以独立轮次输入绑定与准备配置一致的已发布构建，不能修改原准备输入。全文和 JSON 使用 UTF-8，JSON 键排序和固定分隔符；不裁切简历，不能用当前简历替换历史快照。

`GET /api/interviews/{session_id}/snapshot` 校验所有者，关闭功能仍可读取历史，返回原 payload 及当前 `invalid_material_ids`；版本失效时 state=invalidated，否则 awaiting_index。已实现准备面板：选模式 → 简历 → 可选 JD（缺失提示“按简历进行项目面试”）→ 选择本人已有资料 → 预览覆盖与 partial 确认 → 保存清单。保存后显示服务器快照，不能编辑；新建准备产生独立会话。普通聊天入口拒绝接续快照会话。

本页成功确认的 session_id 按认证身份保存在 sessionStorage，重新进入项目准备视图只读取快照，不重发请求。M02 已增加同标签页、同认证 sid 的草稿恢复：保存简历 ID、选择版本、partial 接受、可选 JD 和待确认结果的原请求，不保存文件或提取全文。响应丢失并刷新时先 GET 按请求查询；未找到也不自动重发，用户显式重试同一请求/同一输入。待核对期间锁定文件/JD 选择，放弃后才编辑新请求。存储失败时退化到页内重试。

准备页已接入上传、暂停/续传/取消、解析失败重试、3 秒串行刷新、分页文本预览。复用已有附件 Worker；上传能力独立于聊天模型容量。索引状态和建立/重试操作由 M03 独立服务提供。真实浏览器/四格式完整链路与键盘验收仍未完成，见 [M02 记录](verification/interview-rag-v1-2026-11-17/m02-materials.md)。

## M05/M06 内部服务

当前出题提示版本 `project-question-v4`：五个固定考察维度由服务端映射选择系统规则，介绍/澄清不强加技术维度；用户资料或自定义 focus 不提升为系统指令。未确认个人参与选型时不得预设其决策经历，引用集合须覆盖个人归属等全部资料事实。该约束仅为提示，不保证语义对齐，开发验证见 `verification/interview-rag-v1-2026-11-17/m10-quality-boundaries.md`。

新增准备快照绑定 `provider_endpoint`（不含密钥）。检索、提交与最终完成均核对完整 retrieval 配置和端点；旧快照缺少端点时只允许历史读取，新题须新建准备。不会修改或回填原快照。

`services/interview_retrieval.py` 的调用顺序为 `prepare → record_submission → commit_question`，由 M07 执行服务调用；对外写入口受独立开关控制。代码接通不能据此视为完整 M07 验收完成。

- `TurnInput`：project、project_attachment_ids（最多 5 个且不重复）、focus、purpose（question/introduction/clarification）、previous_question_id、answer_id。后两项必须同空或同时存在；后续题必须绑定最近完成题及当前 run 的用户消息。问题/回答归属同会话；同秒时间戳通过显式 ID 配对，不把结束命令当回答。已问主题来自完成题记录，保存问题 ID；失败/取消的尝试不计有效题号。
- 项目资料必须属于准备快照白名单，即使本人其他文件也不可读取。项目/文件范围未明确时跳过检索并要求澄清；介绍/明确澄清同样跳过。项目范围目前由调用方显式提供，尚无文件内自动项目分段或自动主题规划。
- 固定一次 query Embedding（有限超时），只读取白名单内当前解析版本、当前配置且完整发布的向量。按 cosine 降序，同分按附件 ID/块序号排序；阈值过滤、正文哈希去重、top-k，再按预算整块选入。保存候选分数、排除原因、实际选中块的原文/哈希/源位置/版本/索引 ID。无命中为 no_evidence；提供方错误为 failed，错误正文不存入记录。
- 全部简历、JD、显式配对的历史/回答、系统提示、完整证据 JSON 与输出预留统一估算；当前方法为 UTF-8 字节数加消息开销，不是已核验 tokenizer。必需输入或所有候选块都放不下时返回 `INTERVIEW_BUDGET_EXCEEDED`，不截断简历/回答/证据。完整 query 超 Embedding 字节限额返回 `INTERVIEW_QUERY_TOO_LARGE`。
- `interview_turns` 按 run+attempt 保存 retrieving/prepared/submitted/completed/failed/cancelled/interrupted、输入哈希、逻辑题号、预算、证据与允许引用集合。相同 prepared 输入重放同一记录；输入变化冲突。prepared 证据可回读，不表示已入模。`record_submission` 在调用方短写事务中校验执行权、版本、索引状态及实际消息哈希后登记 submitted，返回完全相同的消息。**该状态表示发送意图，不证明提供方已经收到；记录后崩溃的任务标记中断，不能自动重放模型调用。**
- `commit_question` 在短事务复核执行权/取消、快照版本、会话仍活跃及逻辑题唯一完成；校验 question/kind/evidence_ids、引用仅来自 submitted 集合、一个问号结尾。非法结构/引用把轮次及 run 标记 failed，助手消息保持空；不通过删除引用掩盖错误。成功时同事务提交有效题与 run。事实支持、职责归属和提示注入抵御仅有提示词约束，不能用结构验证代替真实语义验收。

内部错误还包括 `INTERVIEW_CONFIG_CHANGED`、`INTERVIEW_PAIRING_INVALID`、`INTERVIEW_RUN_SUPERSEDED`、`INTERVIEW_TURN_STATE_CONFLICT`、`INTERVIEW_INPUT_MISMATCH`、`INTERVIEW_INDEX_NOT_READY`（409），`INTERVIEW_INVALID_CITATION`/`INTERVIEW_INVALID_QUESTION`（422），`INTERVIEW_RETRIEVAL_FAILED`/`INTERVIEW_CAPACITY_UNVERIFIED`（503）。Worker 保存机器可读错误码；内部异常处理不等于已具备显式重试/单轮降级的端到端流程。

## M07 执行与 M08 历史

`services/interview_execution.py` 由共享 `worker.execute` 分派；任务冻结输入包含顶层 `interview_mode=project`、`agent_type=interview`、`interview_snapshot_id`、快照哈希和 `interview_turn`（上述 TurnInput），由专属受理服务构造。有资料标记但字段不完整也进入受限分支并失败，不回退普通模型；不允许客户端直接写冻结输入。

- 阶段依次 validating → retrieving → evidence_ready → generating → completed；数据库先保存阶段，随后尝试 Redis 通知，事件只带阶段/轮次 ID，不带证据原文。Redis 发布失败不重放模型，不覆盖已完成数据库结果；现有 GET/SSE 终态回读以数据库为准。普通任务的既有 Redis 失败策略不改变。
- 检索和生成等待期间按 `run_snapshot_seconds` 检查取消/执行权并续租；总执行受 `run_timeout` 限制，单提供方调用另有 `interview_retrieval.timeout_seconds`。先取消并等待本地在途协程结束，再记账失败/取消；不承诺提供方停止计算或计费。没有跨网络等待持有写事务。
- OpenAI 兼容生成适配器只提交冻结的完整 messages，采用非流式 JSON 输出、显式输出额度，关闭 SDK 隐式重试。输出不完整/无法解析/引用不合法均失败，未经校验的题目不通过 token 事件展示。提供方明确的 context_length_exceeded/max_tokens_exceeded 转为预算错误；兼容性及真实拒绝响应尚未联调。
- 取消标记同步为 cancelled，执行协程退出为 interrupted，普通失败为 failed；保留原证据与输入。领取任务时将过期 running 标记 interrupted，并同步未完成证据记录，不自动重新排队。旧执行权不能提交结果，重读完成任务也不再调用模型。新增 worker 错误码包括 INTERVIEW_CANCELLED/INTERRUPTED/TIMEOUT/GENERATION_FAILED/INPUT_INVALID。
- 准备页挂载 `InterviewHistory`：按 20 条分页读历史；列表只含题目/状态与证据文件、位置、版本、提交/引用标记，不含证据原文。默认折叠，展开才读取证据详情，全文按纯文本转义展示。完整文本分页预览与下载原件是独立鉴权请求；当前解析版本不符时不把新预览混作旧证据。
- 刷新/展开/读取更多只发 GET，不提交新任务。状态区分未检索、无证据、失败、取消、中断及版本失效；失败尝试不渲染为有效题目。组件按认证代次/会话隔离，身份切换清理旧显示并丢弃晚到响应。未进行真实浏览器键盘、窄屏与多账号验收。

M07/M08 的受理、有限显式重试、单轮降级、连续回答及观察/停止已按下节接入。真实 Redis/独立进程强杀/模型联调及浏览器验收仍待完成；默认配置下开始按钮禁用，完整 T07/T08 与 G2 不勾选。

## 资料专属受理、重试与恢复（已实现，默认关闭）

`POST /api/interviews/{session_id}/runs`：请求为 client_request_id、snapshot_id、可空 previous_question_id、content（最多 50000 字符）、可空 project（最多 200 字符）、project_attachment_ids（最多 5 个白名单子集）、可空 retry_of_run_id、retrieval_fallback（none/ordinary_once）；未知字段拒绝。

- 首次调用不提交回答及上一题 ID，服务端建立介绍轮；后续必须带最近有效问题 ID 和非空回答，防止两个标签页对旧题重复作答。结束指令不作为回答，报告尚未开放时明确拒绝。服务端按题号轮换个人职责、架构选择、可靠性、权衡、验证等初始考察点；不是已评测的自动主题规划。
- SQLite 短写事务检查归属、快照/配置/版本、全部选中文件索引完整性、单会话活动任务和全局/本人配额，然后原子创建消息与任务。开始介绍轮也要求全部资料索引就绪；无网络调用持有写事务。
- user+client_request_id 唯一；哈希包含 session、不可变快照哈希与规范化请求。相同 ID/相同输入返回原 run，不重复写消息；不同内容返回 409。已有未完成任务只能显式重试，不能重新提交回答。
- 重试只提交 snapshot_id、client_request_id、最近未完成的 retry_of_run_id 和可选降级标记，不允许修改原内容/项目/题号。新 run 保存 logical_turn_id（根 run ID）、retry_of_run_id、retry_sequence，复用原 user_message_id，创建新的助手占位消息；原失败证据保留。ChatRun.attempt 仍表示 Worker 执行权次数，与逻辑题 retry_sequence 分离。
- 重试、取消后重试及降级共同计入 `interview_retrieval.max_attempts`，默认含首试共 3 次；不允许从旧尝试分叉。当前任务按逻辑题号、尝试序号排序，时间戳只作末级顺序，时间回拨不会重置上限。达到上限需新建面试。
- ordinary_once 只允许最近任务在 retrieving 阶段以 INTERVIEW_RETRIEVAL_FAILED/INTERVIEW_TIMEOUT 失败后显式选择；权限、版本、索引完整性、预算、生成失败不可据此绕过。降级仍复核快照，使用完整简历/JD/真实回答，不调用 Embedding、不带资料证据，只允许 open 结果，并记录 fallback_ordinary_once。下一轮恢复正常检索；重试默认也重新检索并重新验证，不复用旧证据来跳过检查。

`GET /api/interviews/{session_id}/execution`：返回 enabled/reason、latest_run、can_retry、can_fallback、attempts_remaining 及当前项目范围；只读状态，未就绪/失效时禁用写操作。准备快照响应的 `can_start=false` 是旧准备接口保留字段，页面以此 execution 状态为准，受理仍作最终检查。

`GET /api/interviews/{session_id}/runs/by-request/{request_id}`：只查本人会话内原请求，返回 run 或 null。上述读取均 no-store、受现有认证保护；关闭执行开关仍可恢复历史与停止已有任务。观察/停止复用 `/api/chat/runs/{id}`、`/{id}/events`、`/{id}/cancel`。

`InterviewRunPanel` 在确认清单后接入开始/回答/观察/停止/重试；切页只 Abort 观察，停止才 POST cancel。未确认提交按认证 sid+快照 ID 保存在当前标签页 sessionStorage，包含原请求 ID、待提交回答和项目范围，不含附件全文、Access Token 或 refresh 凭证；存储失败提示留在本页。刷新只先查询原请求并恢复状态，查不到也不自动重发。用户可显式重试原请求或核对后放弃本次提交；放弃只读核对，不发替代请求，晚到提交仍受后端题号/尝试校验保护。身份切换清理旧暂存与显示、丢弃晚到响应。

新增错误包含 INTERVIEW_RUN_ACTIVE、INTERVIEW_RETRY_REQUIRED/CONFLICT/LIMIT、INTERVIEW_FALLBACK_NOT_ALLOWED、INTERVIEW_REPORT_UNAVAILABLE（409）、INTERVIEW_ANSWER_REQUIRED（422）、INTERVIEW_QUEUE_FULL（429）、INTERVIEW_DATABASE_BUSY（503）。同 ID 重放不占新尝试，SSE 重连不调用生成。

## M09 逐题评价与报告（默认关闭）

验证记录见 [M09 报告](verification/interview-rag-v1-2026-11-17/m09-reports.md)。新增 `INTERVIEW_REPORTS_ENABLED=false`；报告受理除该开关及 a019 表外，仍要求资料执行能力配置就绪。模型替身通过不代表 G3 通过，未修改用户环境开关。

- `POST /api/interviews/{session_id}/runs` 新增 `action=report`（省略仍为 question）；首次报告提交最近有效 `previous_question_id`，可附末题完整 `content`，不附回答则保留未回答状态。报告不能改项目范围或普通降级；结束指令不能作为回答。没有有效题目也可结束，得到无可评项报告。
- 受理时按实际 question_id/answer_id 冻结全部有效题答、原简历/JD和题目引用的历史证据。失败/取消的下一题不算有效题，但为上一有效题提交的真实回答仍保留；结束控制消息不计回答。提交报告后冻结问答；失败、取消、中断均只能显式重试报告，成功才结束会话。
- 报告沿用同 ID 幂等、共享任务/配额/观察/停止以及含首试共默认 3 次的上限。重试必须 `action=report` 加 `retry_of_run_id`，复用冻结输入和用户消息，不能补交或更换回答；原报告模型/端点/预算/版本配置变化时拒绝重试。报告任务在当前任务排序中优先于此前问题任务，其内部按尝试序号排列。
- `interview-report-v1` / `answer-only-report-v4` 分为两个独立模型调用：评分只收到有明确考察维度的完整问题及实际回答、固定量表；提示要求先检查题目是否实际考察指定维度，错配时 insufficient/null，原因指向题目未考察，不因未问内容扣分；简历、JD、资料证据不进入评分调用。资料建议收到全部题答、原简历/JD与历史已引用证据，不收到评分结果，其 schema 禁止分数字段。建议输入显式给出 `allowed_question_ids`（有本题历史证据的题目）；无证据题必须省略，每条建议至少引用一条本题证据，仍拒绝空引用或跨题引用。
- 个人职责、架构选择、可靠性、权衡、验证为固定维度，按生成轮次记录的 focus 映射；介绍/澄清轮不评分。模型必须完整覆盖可评题，每项 answer_id 对应真实回答。`answer-only-report-v4` 要求模型的 spans 只返回逐字 quote；服务端仅在本题回答中唯一精确命中时计算 Unicode 字符范围（0 起始、左闭右开），保存/响应仍含 start/end/quote。重复位置（包括重叠）、改写、空白归一化或跨题内容均拒绝；兼容显式 start/end 的旧输出，但必须精确匹配，错误位置不会被重新定位。范围校验不能证明评价语义合理，仍需人工/真实模型验收。提示版本变化使旧任务不能直接重试，新验收使用独立会话。
- 未回答、未考察、依据不足保留 `score=null` 及原因；明确有评分依据时允许 0。每个维度取其已评分题平均值，总分仅对非空维度等权平均，四舍五入 1 位；全部无可评项总分为 null，同时返回题目/回答/评分/维度覆盖数量。背景建议只能引用本题历史证据，不参与汇总，不能把资料当回答。
- 两阶段分别计算 UTF-8 字节加消息开销及输出预留，全部需要的调用在发起第一个模型请求前完成预算检查；不裁剪长回答/对话。无可评题跳过评分；无历史证据跳过建议。模型超时、非法 JSON、错配/伪造引用或超预算均失败，不能生成零分成功报告。
- `interview_reports` 保存冻结输入、模型/版本、两阶段消息/预算、状态与有效输出。Worker 每阶段及最终提交检查租约、身份、取消、输入哈希；成功报告、任务结果、助手消息和会话 completed 在同一事务提交。失败保留历史，会话保持 active；不自动重放模型。阶段为 feedback / feedback_context。
- 报告复盘只用历史证据，不重检索，也不要求当前附件索引/版本仍有效；附件重解析后允许完成原历史报告，并标记 `invalid_material_ids`。新问题仍严格要求当前资料和索引有效。
- `GET /api/interviews/{session_id}/report` 返回最新报告任务状态、错误码及成功结果，无有效结果时 result=null；受本人快照归属保护，Cache-Control: no-store，关闭开关仍可读取。`execution` 增加 action、report_enabled、last_question_id，报告冻结后禁用继续提问。
- 页面支持“提交当前回答并生成报告”或“结束并生成报告”、显式重试、完整回答与引用范围、历史资料建议、空分值和覆盖提示。原报告页先读取资料报告，仅不存在资料快照（404）时读取普通会话 feedback，网络/服务错误不回退评分。普通报告行为保留；新报告不写入旧 feedback schema。

## 已实现读取与题答、重试约束

- 已实现 `GET /api/interviews/upload-capabilities`：受认证，需项目/附件开关，提供四种资料格式的上传解析能力，context_modes 为空。
- 已实现 `GET /api/interviews/preparations/by-request/{request_id}`：只查询本人快照或返回 null，Cache-Control: no-store；查不到不能自动换请求 ID 重发。

- 已实现 `GET /api/interviews/materials?offset=0`：本人可复用资料、解析状态、覆盖与警告，每页 50 项；返回 next_offset、当前配置对应的索引状态与构建能力。不能从 parse ready 或 index ready 推断 can_start。
- 已实现 `GET /api/attachments/{attachment_id}/sessions`：本人附件关联的普通聊天及资料快照会话；越权与不存在均 404。
- `GET /api/interviews/materials/{attachment_id}/index`、`POST .../index/retry`：版本与配置绑定的索引状态及重试。
- 已实现 `GET /api/interviews/{session_id}/turns?offset=0`（每页 20 条、next_offset）及 `GET /api/interviews/{session_id}/turns/{turn_id}/evidence`：校验本人会话，404 不区分越权/不存在，Cache-Control: no-store。只读已存快照，不重检索；附当前 invalid_material_ids。列表包含逻辑题号、问题 ID、run/attempt、状态及结果；详情保留准备输入、原始证据及提交账本。关闭开关仍可读取。
- 已实现 `GET /api/interviews/{session_id}/report`：状态和版本化报告；失败不伪装成零分成功，见 M09。
- 生成 Q(n+1) 的输入记录 previous_question_id=Q(n)、answer_id=A(n)；报告将 A(n) 配回 Q(n)。首题二者可空；结束命令不能作为回答。取消/失败半题不能计有效题。
- 任务阶段 validating/retrieving/evidence_ready/generating/feedback；检索状态另记 retrieval_skipped/no_evidence/failed/降级原因，不挤占 ChatRun 终态。
- 显式失败重试创建新 run 和 attempt，保存 retry_of_run_id、logical_turn_id；同逻辑题只允许一个有效完成结果。网络重放沿用请求 ID，不能创建 attempt。最终提交复核 fencing、取消、版本、有效结果唯一约束。
- 证据状态 candidate → prepared → submitted → cited；prepared 可回读但不能显示为已参考。引用 ID 必须属于 submitted 集合。降级只允许检索故障后的用户显式选择，下一轮仍检索。

## 迁移与回退方案

迁移 `a016_interview_snapshots` 保存面试快照（session_id 唯一、user_id+client_request_id 唯一）和文件引用（snapshot_id+attachment_id 唯一）；`a017_interview_indexes` 新增索引构建和分块向量表；`a018_interview_turns` 保存轮次/证据 JSON；`a019_interview_reports` 保存报告输入、状态及输出 JSON，后两表均 run_id+attempt 唯一，关联快照与 ChatRun。不会回填旧会话。文件引用已从确认时参与删除保护、维护预览与执行；删除会话先删除报告及轮次证据，再解除引用、删除快照与任务，仅所有类型引用均解除才重算保留期，原件保留。

临时库已测试 upgrade、空准备表 downgrade/再 upgrade、有快照时拒绝 downgrade；真实用户库未迁移，备份恢复未验收。回退应用通过关闭新入口完成，保留历史表及读取代码；迁移会在有快照时拒绝破坏性 downgrade。普通会话在准备表未安装时仍兼容；用户库迁移须先确认目标。
