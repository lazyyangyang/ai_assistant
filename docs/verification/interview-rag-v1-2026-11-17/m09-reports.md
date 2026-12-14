# M09 逐题评价与报告实施记录

日期：2026-11-17。范围：M09 代码、临时库/模型替身验证及页面测试；不表示 T09 全层次或 G3 通过。没有启动真实服务、调用真实模型、修改本地 .env 或迁移用户数据库。

## 实现及调用链

`InterviewRunPanel` 结束/提交末题回答 → `interviewApi.submitInterviewRun(action=report)` → `routers/interview.py` 认证 → `services/interview_runs.py` 短事务绑定有效问题/回答与历史证据 → 共享 Worker → `interview_execution.py` 两阶段调用 → `interview_reports.py` 校验及原子提交 → SSE/GET 恢复 → `ProjectInterviewReport` 复盘。

- `INTERVIEW_REPORTS_ENABLED=false` 独立控制报告受理，仍要求资料执行能力配置就绪。a019 新增 `interview_reports`，保留输入/消息/预算/模型版本/阶段和结果。
- 冻结所有有效题答，显式 ID 配对；失败下一题的真实用户回答仍属于上一有效题，失败半题不评分。末题可另交回答或保留未回答；结束控制消息不作答。SQLite 新建对象与已加载对象时间统一为 UTC 后比较。
- 先评分：仅完整实际问题/回答、固定维度和量表，排除简历/JD/附件正文；介绍/澄清不评分。再建议：独立完整题答、简历/JD和历史已引用证据，不传评分，禁止分数字段。资料充实不改变评分请求。
- 每条评分恰好对应一个可评问题和真实 answer_id；引用必须是本题原文及精确字符范围。建议只能引用对应题的证据 ID；无资料不扣分。不完整/重复/伪造输出失败。
- 空分值与有效 0 分分离：未回答/未考察/依据不足不计入总分；维度取已评分题均值，总分取非空维度均值，显示覆盖情况，无可评项总分 null。评分仅针对表达/论证，不提供权威技术判分。
- 每次需要的调用都先计算完整消息及输出预留；任一阶段超预算则第一阶段也不调用，不裁剪长回答。不需要的评分/建议阶段跳过。
- 报告受理后冻结问答。失败、取消、中断保持会话 active，显式重试沿用冻结输入/原回答，含首次默认最多 3 次；不自动重放模型或从旧尝试分叉。合法报告、run 成功、助手消息与会话 completed 同事务提交；新报告不写旧 feedback。
- 历史复盘不重检索，附件后来重解析不阻止原报告重试，读取附失效标记。新问题仍执行完整当前版本校验。关闭开关保留本人历史；删除会话先清理报告并保留原附件。
- 页面区分评分依据与背景建议，支持完整回答、字符范围和资料定位；纯文本显示模型/用户内容，身份变化丢弃旧请求。旧报告页仅在无资料快照的 404 时回读普通 feedback，网络错误或失败资料报告不回退成旧分数。

## 本轮实际运行

后端（backend 目录，项目虚拟环境；数据库和模型均为测试替身）：

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_interview_reports.py tests/test_interview_runs.py tests/test_interview_execution.py tests/test_interview_retrieval.py tests/test_interview_preparation.py tests/test_interview_retention.py tests/test_interview_contracts.py tests/test_interview_index.py tests/test_run_worker.py tests/test_chat_runs.py --tb=short
```

结果：**109 passed，47.13 秒**。其中报告专项 19 项，覆盖末题完整长回答、无题/无可评回答、未回答有证据末题、失败下一题配对、错 answer/question ID、伪造原文/资料引用、建议夹带分数、非法 JSON、提供方错误、评分/建议阶段取消、超预算无调用、有效 0 与 null、关闭入口、并发同 ID 幂等、冲突哈希、有限重试、过租约拒绝提交及不重放、本人/他人/未认证读取、关闭后读取、会话删除和迁移。

迁移仅在 pytest 临时 SQLite 验证 a018 → a019 → 空表降至 a018 → a019；插入报告历史后拒绝降级。未对用户库运行迁移。

前端（frontend 目录）：

```powershell
pnpm exec vitest run src/components/chat/InterviewRunPanel.test.tsx src/components/chat/ProjectInterviewReport.test.tsx src/hooks/InterviewEndPage/useInterviewEndPage.test.tsx src/components/chat/InterviewHistory.test.tsx src/components/chat/InterviewPreparation.test.tsx src/components/chat/InterviewUploads.test.tsx src/hooks/useChatRun.test.tsx src/lib/interviewDraft.test.ts
pnpm run build
pnpm exec eslint src/components/chat/InterviewRunPanel.tsx src/components/chat/InterviewRunPanel.test.tsx src/components/chat/ProjectInterviewReport.tsx src/components/chat/ProjectInterviewReport.test.tsx src/hooks/InterviewEndPage/useInterviewEndPage.ts src/hooks/InterviewEndPage/useInterviewEndPage.test.tsx src/pages/InterviewEndPage.tsx src/lib/interviewApi.ts
```

结果：**8 文件、36 tests passed，10.22 秒**；构建和上述 ESLint 通过。Vite 提示未来默认 native loader 不支持现有 `__dirname`，不影响本次结果。页面测试覆盖末题报告请求、报告重试不重复提交回答、空/零/失败分数、纯文本安全展示、账号切换晚响应和普通报告兼容。

初次报告专项发现末题新消息使用带时区时间、SQLite 读出题目使用无时区时间，受理抛 TypeError；修复后上述最终回归通过。前期 16 项报告专项及 46 项兼容测试与最终 109 项重叠，不累加。

## 对应 T09 的覆盖与剩余项

| 用例 | 已覆盖 | 尚未覆盖 |
| --- | --- | --- |
| T09-01 | 显式题答绑定、末题回答/未回答、失败半题、引用原文 | 真实多轮语义及浏览器完整链路 |
| T09-02 | 丰富资料不改变评分输入；评分与建议隔离 | 真实模型盲评、题目中资料前提不冒充回答 |
| T09-03 | 未考察/无可评项为 null，合法 0 保留 | 真实模型对维度和依据不足的判断 |
| T09-04 | 建议 schema 无分数字段，引用必须同题，提示词限定差异核对 | 真实数字差异/缺方案输出是否越界 |
| T09-05 | 超过 2000 字符尾部完整入模、超预算拒绝且无调用 | 真实 tokenizer/提供方容量、长多轮实际效果 |
| T09-06 | JSON/模型/错配/引用失败、取消、重试、原子完成与回读 | Windows 独立 Worker/Redis/浏览器真实故障组合 |

字符引用真实性不能证明评价合理；focus 是按题序设置的初始维度，不能证明每题语义实际覆盖了该维度。输入隔离不能消除模型对问题前提的误读。G3 保持未通过，入口保持关闭。

接续 M10：建立冻结开发/验收资料与可审计评测入口、观测统计和真实链路验收，补齐 T09 语义审查。不能把模拟结果宣称为真实召回、评分准确率或容量结论。
