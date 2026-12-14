# B01 真实 DOC 转换冒烟验收

在有 Linux 容器引擎、Docker CLI 和 BuildKit 的 Windows 主机，从项目的 `backend` 目录运行以下 PowerShell 命令。首次构建需要访问 Debian 镜像和软件仓库。构建上下文仅使用本目录。测试从合成 RTF 生成 Word 97 二进制样本，转换运行时镜像只安装 antiword。

```powershell
docker build --target converter -t ai-career-doc:b01 ./converters/doc
if ($LASTEXITCODE -ne 0) { throw "转换镜像构建失败" }
$sampleDir = Join-Path ([IO.Path]::GetTempPath()) ("b01-" + [guid]::NewGuid())
docker build --target sample --output "type=local,dest=$sampleDir" ./converters/doc
if ($LASTEXITCODE -ne 0) { throw "合成 DOC 生成失败" }
$env:B01_TEST_IMAGE = docker image inspect --format '{{.Id}}' ai-career-doc:b01
if ($LASTEXITCODE -ne 0) { throw "无法读取本地镜像 ID" }
$env:B01_TEST_DOC = Join-Path $sampleDir 'synthetic.doc'
.\.venv\Scripts\python.exe -m pytest tests/test_doc_converter_runtime.py -q
```

记录本次使用的镜像 ID，以便复测使用同一镜像。未配置两个测试变量时四个用例跳过，只配置其中一个时失败。四项检查分别为：

1. 转换结果依次包含首段标记、中文“求职经历”和末段标记。
2. 将输出限制设为 8 字节，转换同一样本必须失败。
3. 在转换命令前注入延迟，观察运行中容器的网络模式、只读根文件系统、执行身份、CPU 配额、内存与进程数配置。主机侧 15 秒超时后，通过成功的 Docker 查询确认本次容器已移除。
4. 在临时库创建账号，通过上传接口分片提交合成 DOC，运行 Worker 的合并与解析任务，再通过预览接口检查版本、部分提取状态、中文和首尾标记。

第 3 项核对引擎实际采用的配置，未向内存或进程数上限施压。第 4 项通过 ASGI 测试客户端和 Worker 的单任务入口运行。独立 Worker 服务停机及强杀后的容器回收另行验收。

API 和附件 Worker 均读取 `ATTACHMENT_DOC_IMAGE`，默认留空。部署时应先完成上述镜像验收，再在两者配置同一完整本地镜像 ID；Worker 主机须已载入该镜像。能力查询沿用现有聊天附件和模型配置条件。成功转换后保存分版本正文片段，状态为 `partial`，提示用户原文布局、图像与嵌入对象未保留。
