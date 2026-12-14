# M01 第一批执行记录

日期：2026-11-16；环境 Windows / PowerShell；工作目录为项目现有工作区。开始时已有大量已修改与未跟踪文件，保留这些文件；本记录不将整个工作区差异归于本批。未提交、推送、部署，未修改真实 `.env`，未迁移用户数据库，未启动真实服务或调用模型。

## 实现范围

- M01-A 部分：`backend/app/interview_contracts.py` 定义准备 DTO、模式/阶段/证据状态；拒绝重复文件、非法版本及错版本 partial 确认。前端类型见 `frontend/src/lib/interviewApi.ts`、`chatRuns.ts`。完整持久化对象与目标接口在契约文档冻结，尚未实现全部 DTO。
- M01-C 基础：配置新增独立开关与有上限的检索参数；能力查询受认证并禁止缓存。即使手动打开开关，未完成的流水线仍返回不可用。
- 普通任务与兼容流新增资料模式守卫；拒绝资料字段误入普通模式；缺少依赖时在写入会话/任务之前返回机器错误。旧 ordinary 请求哈希保持兼容。
- 页面显示当前普通模式与服务端禁用原因；能力查询失败可见；身份改变后旧响应不能覆盖新状态。
- M10 仅新增资料定义文档，未生成/锁定 60 例，未完成人工标注或评测。

## 实际检查

| 检查 | 命令（在对应目录运行） | 结果 |
| --- | --- | --- |
| 后端 | `.\.venv\Scripts\python.exe -m pytest -q tests/test_interview_contracts.py tests/test_interview_enhancements.py tests/test_chat_runs.py tests/test_attachment_chat.py` | 30 passed，8.61s，退出码 0 |
| 前端 | `pnpm exec vitest run src/components/chat/InterviewModeNotice.test.tsx src/hooks/useChatRun.test.tsx` | 2 文件、7 passed，13.70s，退出码 0 |
| 构建 | `pnpm run build` | 成功，退出码 0 |
| 静态检查 | `pnpm exec eslint src/components/chat/InterviewModeNotice.tsx src/components/chat/InterviewModeNotice.test.tsx src/pages/InterviewPage.tsx src/lib/interviewApi.ts src/lib/chatRuns.ts` | 退出码 0，无输出 |
| 工作区空白检查 | `git diff --check` | 退出码 0，仅既有文件 LF/CRLF 提示 |

后端为 ASGI、真实临时 SQLite、测试账号；前端为组件/Hook 替身。新增测试验证准备 DTO、配置边界、能力接口认证、两条聊天入口拒绝 project、拒绝后无持久化副作用、ordinary 请求哈希与重放，以及前端延迟响应身份隔离。

首次前端沙箱运行出现临时文件 rename `EPERM`，2 个套件加载失败、0 tests，审批后在沙箱外重跑通过。首次后端沙箱运行持续无输出，主动中止（退出码 1），审批后沙箱外重跑通过，未定位首次停滞根因。构建仍有原有 Vite native config loader 对 `__dirname` 的兼容提示，以及插件耗时提示；没有为此修改配置。

## 验收状态与下一步

T01-02 的 DTO/未就绪拒绝子集、T01-05 的关闭开关和旧任务兼容子集、T01-06 的能力查询身份隔离子集已由上述测试覆盖，不能将这些子集等同整条 I/B 用例通过。T01-01～06 完整验收均未运行。

下一批继续 M01-B：不可变快照表、幂等创建/读取、准备与确认面板；按任务依赖同时接入 M02/M04 的本人资料准入与删除引用保护，再进入 M03 索引发布。没有索引就绪证据之前不得启用资料面试开始按钮。M01-D 迁移与端到端契约验收、M02～M10 实现/验收仍未完成。

未运行浏览器、真实 Redis、独立 Worker、真实模型/Embedding、迁移、并发/故障测试及全量应用测试。未宣称 RAG 可用或 G1 通过。
