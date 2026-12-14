# M10 百炼向量与 DeepSeek 出题小样本验证

日期：2026-11-17。结论：真实百炼 `text-embedding-v4` 的 1024 维调用及四个合成查询通过；真实 DeepSeek 出题暴露一次多问题输出，补强提示后有证据/无证据各一例通过。不是完整 RAG、8 轮报告或 G1～G4 验收通过。

## 配置与边界

- 起初用户将 `INTERVIEW_RETRIEVAL` 写到 `backend/.env.example`；实际 `.env` 没有这一项，因此程序仍加载空向量模型与 0 维。地址与密钥已存在且为独立向量配置。
- 第一轮用显式 CLI 参数临时验证已确认的 `text-embedding-v4 / 1024`。随后仅向 `.env` 追加该非密钥配置行，保留所有已有字段；该文件被 Git 忽略。之后两轮直接加载实际配置，无 CLI 模型/维数覆盖。
- 使用 10 条合成项目简介与 4 个合成查询，不读取真实简历、附件或用户数据库。调用生产 `interview_index.embed`、向量校验、cosine、预算、消息构造、`interview_execution.generate` 及结果校验。
- 未运行数据库索引发布、真实资料解析、Worker/Redis/浏览器。无证据场景由探测程序显式提供空候选，并非对召回阈值的测试。
- `.env` 中面试 `model` 仍为空、`context_tokens=0`。仅探测进程临时使用现有聊天模型 `deepseek-flash`、12000 的请求预算、2048 输出额度，未将该预算宣称为提供方上下文上限或写入本地配置。
- 无 SDK 隐式重试。三轮实际探测合计 6 次 Embedding 请求（42 条输入）和 5 次聊天请求，另一次配置检查失败没有网络请求。未统计实际账单；运行开关、用户数据库和常驻服务均未变更。

## 实测结果

最终证据：[live-embedding-final-probe.json](live-embedding-final-probe.json)。

| 检查 | 结果 |
| --- | --- |
| 一次提交 10 条文档 | 返回 10 个有效、有限、非零的 1024 维向量，1.512 秒 |
| 一次提交 4 条查询 | 返回 4 个有效 1024 维向量，0.271 秒 |
| 缓存失效、PDF 提取、标签页身份、录音转换 | 4/4 第一名为预期文档；余弦分数分别 0.694310、0.754783、0.725206、0.692053 |
| 有证据出题 | 1.917 秒；单个问题，grounded，引用属于本次提交证据 |
| 无证据出题 | 1.342 秒；单个问题，open，引用为空 |

这四个问题是开发探测样本，非冻结标注验收集，不推断总体召回率。出题只完成两例结构检查和助手查看，不能推断语义正确率。最终有证据问题询问候选人在团队补偿机制中的具体职责；无证据问题基于合成简历中的读取接口询问处理方式，没有使用未提交资料 ID。

## 失败、修复与回归

保留第一轮 [live-embedding-probe.json](live-embedding-probe.json) 和第二轮 [live-embedding-configured-probe.json](live-embedding-configured-probe.json)。第一轮无证据出题返回 `INTERVIEW_INVALID_QUESTION`，初版探测未保存具体校验原因；第二轮有证据出题实际包含两个问句，并将“负责”扩大为“只负责”，后端拒绝该结果，未放宽校验。

将出题提示升级为 `project-question-v2`，明确单考察点/单个句末问号、检索状态与问题类型对应规则，禁止从“负责某项”推断“只负责某项”。新增多问句、无问号、无证据却声称 grounded 的拒绝回归。该提示改善通过本次小样本复测，不保证模型永远遵从。

后端五文件回归：**63 passed in 20.66s**，使用临时数据库及模拟模型；`git diff --check` 通过。未重跑前端或浏览器。

```powershell
# backend，真实接口；只发送合成文本，无数据库写入
.\.venv\Scripts\python.exe -m scripts.verify_embedding_provider --execute --output ../docs/verification/interview-rag-v1-2026-11-17/live-embedding-final-probe.json
# 回归
.\.venv\Scripts\python.exe -m pytest -q tests/test_embedding_provider.py tests/test_interview_retrieval.py tests/test_interview_execution.py tests/test_interview_runs.py tests/test_interview_reports.py --tb=short
```

后续仍须核定面试聊天容量、验证临时数据库中的真实索引与完整 8 轮/报告链路、建立冻结标注集并完成效果及运行门禁。真实向量服务已连通，不再因缺少向量密钥阻塞。
