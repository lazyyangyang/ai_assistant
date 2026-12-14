# M01 准备快照与 M02/M04 前置实现

实施时间：2026-11-16～17（Asia/Shanghai）。Windows PowerShell，现有未提交工作区；保留此前全部改动。本批未提交/推送/部署，未改真实 `.env`，未迁移用户数据库，未启动真实模型、Redis 或 Worker。

## 变更

- `backend/app/models/interview.py`、`alembic/versions/a016_interview_snapshots.py`：不可变输入快照和文件引用表，用户+请求 ID 唯一、会话唯一；有历史时拒绝 downgrade。
- `services/interview_preparation.py`、`routers/interview.py`：本人资料分页、准备确认、快照读取、完整简历/可空 JD/原件哈希/解析版本/partial 时间/配置快照；短写事务内校验并保存，重放返回同一快照，不同内容冲突。读取显示版本失效但不重写历史。
- `routers/chat.py`、`chat_runs.py`：拒绝快照会话被普通入口接续；删除会话解除引用，只有最后一个消息或快照引用解除才重新计算保留期。
- `routers/attachments.py`、`scripts/maintain_attachments.py`：附件删除保护、关联会话读取、维护预览及执行均识别准备引用，未命中检索的选中文件同样保护。
- `InterviewPreparation.tsx`、`InterviewPage.tsx`、`interviewApi.ts`：显式模式、本人文件清单、首批文本预览、partial 按版本确认、可选 JD、确认清单、页内失败重试、已确认快照恢复。成功后按页内认证身份保存 session_id；恢复只读取。JD 不继续保留 Hook 初始化时的旧身份结果。

准备确认与开始生成分离：准备要求解析可用，返回 awaiting_index / can_start=false；将来开始仍必须通过真实索引发布及版本/配置复核。当前 project 生成请求继续拒绝，普通面试保留。数据库缺准备表时 capability 不开放准备。关闭功能仍可读取本人历史。

## 实测

| 检查 | 命令 | 最终结果 |
| --- | --- | --- |
| 后端，backend 目录 | `.\.venv\Scripts\python.exe -m pytest -q tests/test_interview_preparation.py tests/test_interview_retention.py tests/test_interview_contracts.py tests/test_attachment_migration.py tests/test_attachment_maintenance.py tests/test_attachment_chat.py tests/test_chat_runs.py` | 38 passed，16.32s，退出码 0 |
| 前端，frontend 目录 | `pnpm exec vitest run src/components/chat/InterviewPreparation.test.tsx src/components/chat/InterviewModeNotice.test.tsx src/hooks/useChatRun.test.tsx` | 3 文件、11 passed，最终复测 5.38s，退出码 0 |
| 构建，frontend 目录 | `pnpm run build` | 退出码 0，TypeScript 与生产打包通过 |
| ESLint，frontend 目录 | `pnpm exec eslint src/components/chat/InterviewPreparation.tsx src/components/chat/InterviewPreparation.test.tsx src/pages/InterviewPage.tsx src/hooks/InterviewPage/useInterviewPage.ts src/lib/interviewApi.ts` | 退出码 0，无输出 |

后端首轮 37 项通过，补充关联会话和最后引用解除检查后最终 38 项通过。pytest/Vitest 使用已审批的沙箱外执行；数据库为测试临时目录，不是用户库。构建和静态检查沙箱内执行。最终构建工具报告约 1184 秒墙钟耗时、Vite 实际打包 946ms，原因未定位，不将墙钟等待归于应用编译。原有 Vite `__dirname` 未来兼容提示仍在。

后端新增验证包含：同请求并发确认只创建一份快照、同 ID 不同内容冲突、完整简历尾部和哈希、无 JD、越权资料/快照/关联会话拒绝、未就绪/错版本/旧 DOC/partial 未确认拒绝且不留会话、历史不随源简历变化、重解析后失效标记、普通入口绕过拒绝、关闭开关历史可读、引用阻止删除、多个快照中最后引用才刷新保留期、维护不清理受引用原件。维护测试只在合成临时目录执行。

迁移测试在明确指定的临时 SQLite 上运行 a015 → head → a015（空表）→ head；插入合成历史后验证拒绝 downgrade，数据保留；旧附件迁移/回退测试也通过。不是用户库部署或备份恢复验收。

前端使用接口替身，验证确认清单、开始按钮保持禁用、页内响应丢失后请求 ID 不变、已确认快照恢复不重发、partial 预览后接受。不是浏览器与真实后端联调。

## 未完成与接续

M01-B 的快照与准备界面已接入，M02/M04 的必要引用/权限子集已接入；不勾选完整模块验收。T01/T02/T04 只覆盖上述子集，完整 I/B 矩阵未运行。

继续 M02：未确认草稿刷新恢复、响应丢失且立即刷新后的请求恢复、一体化上传、状态轮询、完整分页预览和失败重试入口；准备页当前复用已有附件上传入口并手动刷新。继续 M04：完整权限/失效时序矩阵与备份恢复。随后 M03 分块及索引发布，M05～M10 尚未实现。

尚未运行真实浏览器/键盘与移动端验收、Redis、多进程故障、真实模型/Embedding、四格式完整准备链路或性能压测。没有声称 G1 通过或资料面试可开始。
