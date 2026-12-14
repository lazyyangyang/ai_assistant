# M07 内部执行 / M08 证据历史执行记录

日期：2026-11-17，Windows PowerShell。沿用已有工作区，保留此前未提交改动。本批没有修改真实 `.env`、迁移用户数据库、启动服务或真实模型、提交/推送/部署；没有新增迁移，继续使用 a018。

## 本批实现

| 范围 | 改动 | 文件 |
| --- | --- | --- |
| M07-A/C、部分 B/D | 共享 Worker 分派项目任务；校验、检索、证据就绪、生成阶段；短事务续租与取消；有限超时、执行中断和过期轮次记账 | `backend/app/worker.py`、`backend/app/services/interview_execution.py` |
| M06/M07 | 非流式 JSON 生成适配器使用冻结完整消息；无 SDK 隐式重试；引用验证后原子完成，不展示未经验证的 token；成功同步会话更新时间 | `backend/app/services/interview_execution.py`、`backend/app/services/interview_retrieval.py` |
| M08-A/B/C | 历史列表返回不含原文的证据摘要；默认折叠，按需读证据，显示来源位置/版本、引用与未完成状态 | `backend/app/routers/interview.py`、`frontend/src/lib/interviewApi.ts`、`frontend/src/components/chat/InterviewHistory.tsx` |
| M08 集成 | 准备快照下显示历史；完整文本预览/原件下载独立请求；纯文本展示，身份切换清空旧内容、丢弃晚到响应 | `frontend/src/components/chat/InterviewPreparation.tsx`、`InterviewHistory.tsx` |

执行服务使用内部冻结字段 `interview_mode`、`agent_type`、`interview_snapshot_id`、`interview_turn`，详见 [契约](../../interview-rag-v1-contract.md)。公开任务受理仍拒绝 project，开始按钮仍禁用；本批测试由临时库直接构造任务，不能当作真实用户已可发起连续面试。显式重试/单轮降级尚未实现，没有借用普通面试重试来绕过快照约束。

## 关键行为

- 先把阶段与证据保存到 SQLite，再尝试发布 Redis 事件；项目任务通知不可用不改变已保存结果，不触发模型重放。共享 SSE 的数据库终态分支保留。普通任务原有 Redis 失败策略不变。
- 生成前再次核对执行权、取消、资料/索引版本及消息哈希；生成等待期间按既有配置续租和检查取消；总执行与单次提供方调用均有限时。先结束本地在途协程，再记账终态。无法撤回已经发到提供方的数据，不承诺停止计算或计费。
- submitted 记录在调用前提交，表示发送意图；不是网络接收回执。该间隙崩溃或租约过期时保留证据并标记 interrupted，不自动发送第二次。完成任务再次进入执行函数不会调用模型。
- 只有 JSON 结构、问句和证据引用验证通过才保存题目；生成失败、超时、取消、非法引用及提交前版本失效均不发布有效题。有资料标记但缺字段的任务明确失败，不能落到普通全文模型。
- 历史 GET 不调用检索或生成；列表只传来源元数据，展开后才读取正文。DOCX 没有页码时展示真实章节/段落/字符位置。预览新解析版本不覆盖旧证据，下载原件仍由附件接口再次鉴权。

## 实际检查

| 检查 | 结果 |
| --- | --- |
| 后端最终七文件回归（下方命令） | **83 passed，15.98s，退出码 0** |
| 前端五文件专项（下方命令） | **20 passed，7.87s，退出码 0** |
| `pnpm run build`（frontend） | TypeScript/生产构建通过，退出码 0 |
| 改动前端文件 ESLint（下方命令） | 通过，无输出，退出码 0 |

```powershell
# backend
.\.venv\Scripts\python.exe -m pytest -q tests/test_interview_execution.py tests/test_interview_retrieval.py tests/test_interview_index.py tests/test_interview_preparation.py tests/test_interview_contracts.py tests/test_chat_runs.py tests/test_run_worker.py

# frontend
pnpm exec vitest run src/components/chat/InterviewHistory.test.tsx src/components/chat/InterviewPreparation.test.tsx src/components/chat/InterviewUploads.test.tsx src/lib/interviewDraft.test.ts src/hooks/useChatRun.test.tsx
pnpm run build
pnpm exec eslint src/components/chat/InterviewHistory.tsx src/components/chat/InterviewHistory.test.tsx src/components/chat/InterviewPreparation.tsx src/components/chat/InterviewPreparation.test.tsx src/lib/interviewApi.ts
```

后端和 Vitest 经工具审批在沙箱外运行；构建及 ESLint 在沙箱内执行。保留 Vite 关于既有配置 `__dirname` 的未来兼容提示。首轮 38 项、后续 82 项与最终 83 项为重叠回归，不累加统计。

新增 Worker 测试覆盖：保存的消息与适配器入参完全相同；数据库完成后才发完成通知；Redis 替身离线仍可由 DB 读取结果；检索前/证据就绪/生成前取消不调用后续模型；Embedding/生成在途取消结束协程；生成异常正文不入记录；非法引用、版本变化、超时、执行退出保留证据且不写题目；过期租约记账且不重放；生成适配器参数/隐式重试禁用；整体期限取消阻塞调用；已完成再次执行不重放；缺字段的资料任务不调用普通模型。历史列表另验证不返回证据原文。

新增前端测试覆盖：默认折叠和按需读取、DOCX 位置不伪造页码、恶意 HTML 按文本显示、版本失效保留证据、拒绝混入新版本全文、账号切换丢弃旧响应、分页与中断状态、证据读取失败只重试 GET。准备/上传/草稿/共享任务 Hook 原有专项一并通过。

## 未验证和接续

测试使用临时 SQLite、ASGI、确定性 Embedding/生成替身和事件发布替身；生成 SDK 也使用替身验证参数，没有调用真实接口。前端为组件测试，不是实际浏览器录屏/截图。未运行新链路的真实 Redis、独立 Worker 强杀/多进程接管、真实模型/容量和浏览器移动宽度/键盘/多账号验收；既有普通任务历史验收不能替代本批验证。

M07 仍需完成受门禁控制的公开受理、请求哈希与逻辑题重试关联、显式有限重试/单轮降级、队列与浏览器恢复的端到端验证。M08 仍需接入开放后的连续面试/观察/停止交互及真实浏览器验收。题目质量、资料事实支持与召回评测仍是 M05/M06/M10 的未验收项；M09 报告未实现。

本批不勾选完整 M07/M08 或 G1～G4。继续 M07/M08 剩余闭环后进入 M09。关闭开关保留历史读取与证据表，不通过删库回退。
