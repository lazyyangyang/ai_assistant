# M07/M08 任务受理、恢复与显式重试执行记录

日期：2026-11-17，Windows PowerShell。保留既有工作区改动；没有修改真实 `.env`、迁移用户数据库、启动真实服务、调用真实模型、提交/推送/部署。本批不新增表，使用 a018 及已有 ChatRun 输入 JSON 保存逻辑题与尝试关联。

## 实现范围

- 新增 `backend/app/services/interview_runs.py`，由资料专属 `POST /api/interviews/{session_id}/runs` 受理。检查本人快照、配置/版本、全部资料索引、单会话活动任务和容量；原子保存消息、请求哈希和任务。同一 ID/同一内容返回同一个任务，不再插入回答。
- 重试必须关联最近未完成尝试，复用原回答和范围，只新增 run 及助手占位消息；记录 logical_turn_id/retry_of_run_id/retry_sequence，首试和后续重试/降级共用有限次数。逻辑顺序按题号和尝试号计算，避免系统时间回拨使旧任务重新成为可无限重试的根。
- 只有检索服务失败/检索超时可显式普通提问一次；降级保留会话快照及题答输入，不携带资料证据、不调用 Embedding，结果必须为 open。下一轮恢复检索。版本/权限/预算/生成失败不能通过此操作绕过；正常重试重新检索并验证当前版本，保留旧证据历史。
- 新增执行状态和按请求 ID 查询接口；共享 Worker 继续执行实际分支，执行前检查快照哈希及执行开关。普通聊天入口仍拒绝资料会话，防止通过旧流绕过。
- `frontend/src/components/chat/InterviewRunPanel.tsx` 接入开始、回答、恢复观察、停止、重试和单轮降级；复用现有 SSE/数据库状态恢复。确认资料后挂载任务面板及证据历史。
- 未确认请求按 sid+快照 ID 保存到本标签页 sessionStorage（含待提交回答、请求 ID、项目范围，不含附件全文/凭证）；刷新仅 GET 核对。原请求未找到时由用户选择原样重试或只读核对后放弃；不会自动 POST。后端问题游标和尝试关联防止晚到提交导致重复回答。身份切换丢弃旧响应，切页只断开观察，停止才取消任务。

首题为自我介绍；后续按逻辑题号轮换职责、架构、可靠性、权衡、验证的初始考察点。当前项目及文件子集由用户明确选择；不明确时进入澄清。该策略尚未做真实重复主题/质量评测，不称为自动项目识别或成熟面试规划。完整协议见 [契约](../../interview-rag-v1-contract.md)。

## 开关与发布边界

新增 `INTERVIEW_RUNS_ENABLED=false`，默认和 `.env.example` 均关闭。受理还要求项目/索引/聊天任务开关、模型/Embedding/容量配置、a018 所需表及每个会话的索引就绪。能力 enabled 仅表示配置允许，不代表 Redis、Worker 在线或模型容量、真实验收已通过。

本批测试在隔离配置中打开开关；用户环境未启用。真实主机开启前仍须完成对应门禁。关闭开关阻止新受理及之后领取到的资料任务开始调用，保留历史查询和取消；已运行任务持有开始时配置，不能把关闭开关当作已取消所有在途提供方请求。

准备快照旧 `can_start=false` 保留为兼容字段，任务面板按 execution 响应判断当前准入，服务端受理再次校验。资料报告未实现，结束指令不作为回答，页面明确说明报告尚未开放。

## 实际验证

| 检查 | 结果 |
| --- | --- |
| 后端八文件回归（下方） | **89 passed，16.47s，退出码 0** |
| 最终受理专项：`python -m pytest -q tests/test_interview_runs.py`（使用虚拟环境 Python） | **6 passed，2.11s，退出码 0**；在回归后补充时间回拨保护，再复测受影响模块 |
| 前端六文件专项（下方） | **28 passed，4.32s，退出码 0** |
| `pnpm run build`（frontend） | TypeScript 与生产构建通过，退出码 0 |
| 改动前端文件 ESLint（下方） | 通过，无输出，退出码 0 |

```powershell
# backend
.\.venv\Scripts\python.exe -m pytest -q tests/test_interview_runs.py tests/test_interview_execution.py tests/test_interview_retrieval.py tests/test_interview_index.py tests/test_interview_preparation.py tests/test_interview_contracts.py tests/test_chat_runs.py tests/test_run_worker.py
.\.venv\Scripts\python.exe -m pytest -q tests/test_interview_runs.py

# frontend
pnpm exec vitest run src/components/chat/InterviewRunPanel.test.tsx src/components/chat/InterviewHistory.test.tsx src/components/chat/InterviewPreparation.test.tsx src/components/chat/InterviewUploads.test.tsx src/lib/interviewDraft.test.ts src/hooks/useChatRun.test.tsx
pnpm run build
pnpm exec eslint src/components/chat/InterviewRunPanel.tsx src/components/chat/InterviewRunPanel.test.tsx src/components/chat/InterviewPreparation.tsx src/components/chat/InterviewPreparation.test.tsx src/lib/interviewApi.ts
```

后端及 Vitest 经工具审批在沙箱外执行；构建/ESLint 在沙箱内。保留 Vite 关于既有 `__dirname` 的未来兼容提示。后端首轮 51 项与最终回归/专项重叠，不累加计数；前端首轮 26 通过、1 失败，失败是错误提示实际带 `Error:` 前缀而断言使用精确文本，修正断言并新增只读放弃测试后最终 28 项通过。

后端新受理测试使用真实临时 SQLite/ASGI 与实际共享 Worker 执行函数；用户依赖被替换以覆盖本人/越权，移除替换后检查未登录 401；Embedding、生成及事件发布使用替身。覆盖：

- 两个并发同 ID 请求返回同 run；同 ID 改内容冲突，活动会话拒绝另一任务，成功后旧问题游标拒绝重答。
- POST 介绍轮 → Worker 完成 → POST 回答 → 检索生成下一题，核对原回答、文件范围和有效题号；按请求 ID 恢复同一任务。
- 检索失败后显式降级复用同一用户消息，保留失败记录和逻辑题关联；降级不调用仍故障的 Embedding，下一轮恢复正常检索。
- 取消后有限重试、旧尝试不可分叉、达到上限拒绝；用户回答记录仍只有一条；时间回拨不绕过上限。
- 默认关闭、越权、未登录、非法重试载荷、无失败来源降级与版本变化均拒绝；拒绝后无任务副作用。
- 生成失败不可普通降级；版本失效阻止重试；关闭执行开关后不开始模型，按请求/执行状态历史恢复和取消接口仍可读写原任务状态。

前端新测试覆盖默认关闭、快速双击单次提交、问题 ID 与回答绑定、丢失响应原样显式重试、刷新只查询不重发、离页不取消、主动停止、显式降级不重传答案、身份切换丢弃旧响应并清理暂存、查不到原请求时保持锁定直到显式核对放弃。旧准备/证据历史/上传/草稿/任务 Hook 专项一并运行。

## 仍未验收

未运行真实 Redis/多进程 Worker 强杀、真实 Embedding/生成接口、真实浏览器双标签/断网/关闭恢复、窄屏/键盘操作、目标容量压力及提供方超限拒绝场景。组件/替身通过不能替代这些检查；开启开关也不能代替 G1/G2 验收。权限/版本/引用的完整矩阵、召回/事实支持/重复主题评测仍开放。

M07/M08 的主要受理交互代码已接通，完整 T07/T08 和 G1～G4 仍不勾选。下一模块为 M09 逐题报告与评分边界，随后 M10 效果和真实链路总验收。用户库、真实密钥和运行服务保持原状。
