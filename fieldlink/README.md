# Skydive FieldLink R7 0.4.2 · 手机接入

电脑负责运行 Codex 和工程工具，QQ 用于本人私聊。手机上可以问问题、选项目对话、传资料和看结果。公开版保留工作站端的人工接管和逐项确认，默认使用 Codex 的 `workspace-write` 模式。手机发来的语音和附件走独立只读会话。

## 连接前

1. 使用普通 Windows x64 账号，解压 [Windows 发布包](https://github.com/qocfick-dotcom/skydive-fieldlink/releases/tag/v0.4.2) 到独立目录。先按[安装指南](../docs/setup.md)完成 Freefall MCP 配置，确认 `freefall_status` 返回 `0.4.2`。源码包需先构建原生程序。
2. 安装并登录提供 `codex.exe` 和 App Server 的 Codex 客户端。把可执行文件加入 PATH 或设置 `CODEX_APP_RUNTIME_CLI_PATH`。在当前用户的 `.codex/config.toml` 中使用 `[mcp_servers.freefall]`。工程 MCP 和软件许可需单独准备。
3. 准备支持 C2C 私聊和媒体的 QQ 机器人、AppID、AppSecret 和本人在该应用下的 C2C 用户标识。标识必须来自可信的机器人管理流程，不使用昵称或 QQ 数字账号。停掉同一机器人的其他接收器。
4. 准备一个不含客户信息的测试项目，放在仓库外。下列命令都从发布包根目录运行。

```powershell
uv pip install --python .\.venv\Scripts\python.exe -r fieldlink\requirements.txt
.\.venv\Scripts\python.exe -I -B -X utf8 fieldlink\configure.py
.\.venv\Scripts\python.exe -I -B -X utf8 fieldlink\src\panel.py
```

配置程序仅在本机交互输入，已有绑定不会被覆盖。首次运行创建项目清单和私有共享目录。面板中先核对完整工程路径，点击「开启接收」，连接成功后由本人点击「授权本班」。接收上限为 8 小时或 240 个任务。一次只跑一个任务，忙碌时不排队。

## 建议第一次这样试

| 发送给机器人 | 验证点 |
| --- | --- |
| `后台状态` | 所选项目、授权、活动任务和剩余额度 |
| `确认测试` | 用当次短码确认或拒绝，仅演练，不调用工程工具 |
| `对话列表`，再发 `进入对话 1` | 在当前项目中选择已完成的对话。也可发 `新对话` |
| `概括这个项目的 README，列出测试命令，不改文件` | 电脑显示过程，手机收到摘要。用 `详情` 和 `继续显示` 查看更多 |
| 发送一张虚构测试图，再发 `分析附件 图中有几个工位` | 只读会话处理最近的附件 |
| `进度`、`停止`、`停止接收` | 查询、中断当前任务、结束接收。中断不撤销已完成的操作 |

收到专项确认时核对任务、操作、目标与参数，按消息中的格式回复「确认 短码」或「拒绝 短码」。90 秒有效，只对应这一项。语音、转发材料和旧的短码都不能批准请求。其他系统或工程平台弹窗仍须本人处理。

## 语音和资料

- QQ 提供可用的短语音转写时优先使用。需要本地转写时，另装 `fieldlink/requirements-voice.txt`，在私有目录下的 `models/faster-whisper-small` 放置兼容模型。模型不随包分发。实时语音和相机预览见独立的 [FieldCall](../docs/fieldcall.md)。
- 每条一个附件，上限 4 MiB。支持图片、UTF-8 文本及简单 DOCX、XLSX。简单 Office 文件上限 2 MiB，活动表最多 240 格。分析文本不超过 32,000 字。视频等其他附件仅核验收件。
- `共享文件` 可列出本地 shared 目录的简单文档。用 `发文件 共享/示例.txt` 或 `发文件 相对路径` 回传获准外发的资料。请先核实内容与接收者。
- 希望拿到普通截图时明确说「截图发给我」。应在当前项目生成新图片并在最终答复引用唯一目标。旧图、歧义或无效链接不会被当作新图。图片和文字分开记回执。平台确认不代表手机已读。

## HMI 接入条件

快捷指令使用特定的本机 Web HMI 接口，需要项目方适配。发布包不含现场网页、PLC 配置或厂商驱动。适配前可先测试通用截图回传。

- 工作站人员先启动只读或待机服务。公开版只访问绑定到 IPv4 回环地址的本机 Node.js 服务，核实进程、项目目录、版本和设备身份。不会根据聊天内容启动 PLC 驱动或更改连接目标。
- 本地 `hmi.json` 中的 `root` 指向当前项目，`folder` 是项目内的服务工作目录。`readonly_port` 和 `standby_port` 分别指定两个本地端口。`app`、`scope`、`version`、`target` 要与 `/api/health` 返回值一致。目标字段为 host、port、rack、slot。只保存在工作站。
- 浏览器使用本机 Edge。适配页面需要提供 `/hmi/`、`/plc` 以及对应的界面状态。接入请逐项对照 [hmi.py](src/hmi.py) 中的 `source`、`READ_PAGE`、`STANDBY_PAGE` 和 `verified`。仅设置端口不能适配任意 HMI。
- `HMI 报警页截图` 要求实时只读数据、连续更新的读数、有效质量和一致的报警列表。无法核实时返回原因。`离线主页截图` 与 `离线报警页截图` 要求待机服务没有建立 PLC 连接，画面仅供看布局。离线页上的零值不能用于判断现场。`原图` 返回本班最近一次核实的 HMI 画面，附原始时间。

## 本机配置

为兼容已保存的 QQ 绑定和项目清单，私有目录沿用 `%LOCALAPPDATA%\Freefall-FieldLink`。每个工作站独立配置，不能复制其他账号的绑定。

| 文件或目录 | 用途 |
| --- | --- |
| `projects.json` | 可信本地项目绝对路径组成的 JSON 数组。不要选择整个磁盘、安装目录或用户资料目录 |
| `qq.bound` | 当前 Windows 用户加密的机器人绑定，切勿提交或分享 |
| `shared/` | 获准分析和外发的资料 |
| `monitor_targets.json` | 可选的本地程序块映射。字段见 [monitor_plan.py](src/monitor_plan.py)，实际操作仍需核实在线状态 |
| `hmi.json` | 可选的本机只读服务清单 |
| `service.json`、`task-*.json`、`thread-*.json` | 运行状态、任务与回执、对话索引。请按现场规定管理和清理 |

## 离线验证

在安装依赖后执行以下命令。测试用临时文件、合成图片和模拟回执，不需要绑定账号。

```powershell
.\.venv\Scripts\python.exe -I -B -X utf8 -m unittest discover -s fieldlink/tests -v
```

工程软件操作和实际手机收件需要在获准环境中单独验收。请阅读[隐私与操作边界](../SECURITY.md)。
