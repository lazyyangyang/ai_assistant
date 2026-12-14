# M05/M06 检索与证据内部服务执行记录

日期：2026-11-17，Windows PowerShell。保留已有工作区改动；未修改真实 `.env`、未迁移用户数据库、未启动服务、未调用真实模型、未提交或部署。本批为内部服务与历史 API 实现，不是资料面试上线或模块完整验收。

## 变更与任务对应

| 任务 | 本批实现 | 主要文件 |
| --- | --- | --- |
| M05-A/B、M04-A/C | 会话白名单、显式项目文件范围、完整索引读取；保存 JD、上一题/本轮回答、考察点和有来源的已问主题；单次向量查询、排序/阈值/去重/top-k；跳过、无命中、故障分离 | `backend/app/services/interview_retrieval.py` |
| M06-A/C | 先存 prepared 证据，消息哈希绑定的提交账本；完整输入预算与整块筛选，超限明确失败 | 同上；`backend/app/models/interview.py` |
| M06-B/D | 提问提示词、结构化引用校验；非法引用原子失败；同逻辑题最多一个有效结果、晚到/取消/旧 attempt 拒绝 | 同上 |
| M04-D、M08 前置读取 | a018 轮次表；空表回退与有记录拒绝回退；本人轮次/证据 API、失效标记、会话删除证据清理 | `backend/alembic/versions/a018_interview_turns.py`、`backend/app/routers/interview.py`、`backend/app/routers/chat.py` |
| 配置冻结 | 新准备快照绑定提供方端点；检索/提交/完成复核完整配置及版本 | `backend/app/services/interview_preparation.py` |

具体字段、状态和调用边界见 [契约](../../interview-rag-v1-contract.md)。未改前端。资料面试开始入口仍拒绝创建生成任务；普通面试保留。

## 实际验证

从 backend 执行，工具审批后在沙箱外运行。pytest 配置创建唯一临时 SQLite，覆盖真实 ORM、事务和 ASGI；Embedding 使用确定性替身，模型结果由测试显式给出。历史接口的本人/越权测试替换认证依赖，同时验证无认证请求返回 401；这不是浏览器真实登录验收。

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_interview_retrieval.py tests/test_interview_index.py tests/test_interview_preparation.py tests/test_interview_retention.py tests/test_interview_contracts.py tests/test_interview_upload_capabilities.py tests/test_chat_runs.py tests/test_run_worker.py
```

最终结果：**70 passed，12.34s，退出码 0**。此前首轮六文件回归为 49 passed、19.48s；后补消息同秒配对修正、同逻辑题唯一完成、证据删除和入口兼容测试后运行上述最终八文件检查，两组有重叠，不累加计数。本批未改前端，未重跑前端构建或浏览器测试。

新增检索专项覆盖：

- 选中项目范围内取证，本人未选文件也拒绝；完整 9000 字符简历及尾标记保留；相同 prepared 输入复用记录。
- 下一题使用上一有效题和本 run 的回答；SQLite 同秒时间戳不误拒绝，错误配对在 Embedding 前失败。
- 项目不明不调用 Embedding；负相似度无命中为 no_evidence；提供方异常为 failed，不保存异常正文。
- 必需输入超限保存明确失败；超大证据块整块排除，可容纳的后续完整块保留并记录排除原因。
- Embedding 回调期间改解析版本，证据不发布；旧 attempt、配置变化不能交接 prepared 内容。
- 编造 evidence_id 导致 run/轮次原子失败且不填助手消息；提交后取消阻止完成；两个准备好的同题结果只能完成一个。
- 本人授权回读原证据，解析版本变化只附失效标记、不改快照；越权 404、未登录 401、no-store；删除失败任务的会话清理轮次并保留附件记录。
- 临时库 a017 → a018 → a017（空表）→ a018；有证据行时拒绝破坏性 downgrade。没有对用户库执行迁移，未验证用户库备份恢复。

回归同时覆盖原有索引完整性/租约、准备与引用、默认关闭准入、上传能力，以及普通 chat_runs/Worker 的自动测试。检查通过不代表真实 Worker 已运行新链路。

## 当前限制与后续接续

1. 尚无真实生成适配器、Worker/SSE 阶段集成或证据页面。`record_submission` 仅登记内部发送交接，不是提供方接收回执；M07 必须保证记录与实际发送内容一致，处理发送前取消、网络失败、租约接管及晚到结果。协程取消留下的 retrieving、提交冲突留下的 submitted 记录也需由编排层最终记账；失败不能视为有效题。
2. 项目范围依赖调用方明确提供白名单子集；文件内多项目尚无语义分段，自动选择项目/考察点未实现，不能声称已消除跨项目事实拼接。
3. 未做约 60 案例标注集、语义召回/重复主题率、事实支持与提示注入评测；结构有效的引用不保证问题确实被原文支持。一个问号校验也不是问题质量评测。混合检索/重排尚无实测选择结论。
4. 预算采用 UTF-8 字节与固定消息开销估算，完整序列化输入可回读；未验证真实 tokenizer、提供方容量/拒绝响应、延迟或最大内存。长历史超限明确失败，未实现有来源的压缩摘要。
5. 新准备快照保存端点绑定，旧快照缺字段不能生成，须新建准备；旧历史仍可读。没有静默升级旧快照。a018 有记录拒绝破坏性回退，关闭功能应保留表及历史读取。
6. M05/M06 完整 T05/T06 及 G1～G4 均不勾选。接续 M07/M08 的真实任务集成、恢复/取消/降级与展示，同时补足权限/版本矩阵；随后 M09 报告与 M10 效果总验收。
