# M02 资料准备与恢复执行记录

日期：2026-11-17，Asia/Shanghai；Windows PowerShell，沿用原有未提交工作区，保留此前改动。未修改真实 `.env`、用户数据库、全局环境；未启动真实模型/Redis/Worker，未提交、推送或部署。

## 本批变更

- 准备页新增 `InterviewUploads`，以 `useAttachments('interview')` 复用分片、校验、暂停、续传与取消；恢复上传需重选原文件，继续复用既有哈希校验。复用文件选择不复制原件。
- 新增受认证的 `GET /api/interviews/upload-capabilities`：需要项目开关与附件开关，允许 TXT/MD/PDF/DOCX；上传/解析能力不依赖聊天全文模型容量，不开放模型上下文或索引能力。普通聊天的附件能力查询不变。
- 本人资料列表每次请求结束后 3 秒刷新，无并发轮询；卸载或认证变化时中止。清单显示解析状态、覆盖与警告，失败可重试解析。预览支持逐页前进和从第一页重读，显示纯文本；分页响应版本必须与所选版本相同。
- 版本变化后清理旧预览/partial 接受状态，旧选择保持旧版本并提示重新选择，不静默接受新版本。parse ready 仍不代表 index ready。
- `interviewDraft.ts` 按认证 sid 与浏览器标签页保存简历 ID、文件/版本选择、partial 接受、可选 JD 以及未确认结果的原请求。不会保存附件文件、提取全文、简历正文或 Token；存储不可用时留在本页重试，并提示刷新恢复限制。
- 新增 `GET /api/interviews/preparations/by-request/{request_id}`，仅查询本人记录，关闭新功能后仍可回读已有结果。未找到返回 null，不证明正在提交的事务一定失败。
- 刷新后先读取成功快照或按原请求 ID 查询，绝不自动 POST。未查到时用户显式重试原请求/原输入；放弃后编辑不会删除可能已经保存的快照。简历列表完成初次加载后才恢复草稿，避免默认选中项覆盖恢复选择。认证恢复期间不发起准备请求。

主要文件：`backend/app/routers/interview.py`、`frontend/src/components/chat/InterviewPreparation.tsx`、`InterviewUploads.tsx`、`hooks/useAttachments.ts`、`hooks/InterviewPage/useInterviewPage.ts`、`pages/InterviewPage.tsx`、`lib/interviewDraft.ts`、`interviewApi.ts`、`attachmentsApi.ts`。

## 检查结果

| 检查 | 命令（相应目录执行） | 最终结果 |
| --- | --- | --- |
| 后端 | `.\.venv\Scripts\python.exe -m pytest -q tests/test_interview_preparation.py tests/test_interview_upload_capabilities.py tests/test_interview_contracts.py tests/test_attachment_capabilities.py tests/test_attachment_uploads.py` | 53 passed，56.49s，退出码 0 |
| 前端 | `pnpm exec vitest run src/components/chat/InterviewPreparation.test.tsx src/components/chat/InterviewUploads.test.tsx src/lib/interviewDraft.test.ts src/components/chat/ChatInput.test.tsx src/lib/attachmentTransfer.test.ts` | 5 文件、16 passed，最终 5.45s，退出码 0 |
| 构建 | `pnpm run build` | TypeScript/生产构建成功，退出码 0 |
| ESLint | `pnpm exec eslint src/components/chat/InterviewPreparation.tsx src/components/chat/InterviewPreparation.test.tsx src/components/chat/InterviewUploads.tsx src/components/chat/InterviewUploads.test.tsx src/hooks/InterviewPage/useInterviewPage.ts src/hooks/useAttachments.ts src/lib/interviewDraft.ts src/lib/interviewDraft.test.ts src/lib/interviewApi.ts src/lib/attachmentsApi.ts src/pages/InterviewPage.tsx` | 无输出，退出码 0 |

首次 ESLint 发现给解构后的 jd 参数重新赋值违反不可变性规则；改成独立状态后复测通过。Vite 既有 `__dirname` 的未来兼容提示仍在。pytest/Vitest 经工具审批在沙箱外执行；构建和 ESLint 沙箱内执行。

新增测试覆盖：上传开关组合与无模型容量时准入、接口认证、按请求查询权限隔离、刷新找回已提交快照且不再 POST、未找到时只显式重试原 ID、草稿选择恢复、后续预览页、身份键隔离、损坏/不可用存储、文件上传与续传交互。保留原有快照与附件上传/分片回归。后端使用临时库/测试目录；前端为组件及请求替身，上传组件测试不等于真实浏览器上传联调。

## 未验收范围与接续

M02 的准备代码已推进，T02 完整验收尚未完成：四格式真实浏览器端到端、状态轮询的长时故障/多标签测试、账号切换/复制标签页完整矩阵、移动宽度与键盘可访问性记录均未运行。测试没有证明 Worker 生产存活、索引可用或模型容量。

索引状态目前固定 not_built；索引失败/重试属于 M03 实际构建流程接入后再实现。下一模块进入 M03 分块/索引作业及发布，同时补齐 M04 对索引的版本与权限约束。G1 尚未通过，资料面试生成继续禁用。
