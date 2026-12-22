# Skydive FieldLink R10 · 把 QQ 和 Codex 接到同一个工程

先让本机 Codex 看到统一入口，再选择是否绑定 QQ。工程软件、项目、账号和模型均由工作站提供。以下命令在仓库或解压目录根部运行。

## 1　安装统一入口

1. 在普通 Windows x64 用户下解压 [R10 Windows x64 包](https://github.com/qocfick-dotcom/skydive-fieldlink/releases/tag/v10.0.0)。发布页提供 SHA-256，原生程序未签名。GitHub 自动生成的源码包需按[独立安装指南](../docs/setup.md)先执行 `.\scripts\build.ps1`。
2. 安装 [uv](https://docs.astral.sh/uv/)，安装并以 ChatGPT 账号登录支持 App Server 的 Codex。确认 `codex.exe` 在 PATH 中或用 `CODEX_APP_RUNTIME_CLI_PATH` 指定其绝对路径。工程 MCP 和应用授权按需另装。
3. 在 PowerShell 运行以下命令。默认建立 Python 3.13 与 UIA 所用的 3.14 环境，自动做离线检查，打印适配当前安装位置的 TOML。

```powershell
.\scripts\setup.ps1
```

将打印的 `[mcp_servers.skydive]` 配置加入当前用户的 `.codex/config.toml`。如已有同名节就更新原节。停用旧的 `freefall`、`freefall_lab`、`skydive_fieldlink` 独立入口，保留所需的工程 MCP。重载后先调用 `fieldlink_status`，应显示 `version=10.0.0`。尚未启动中枢时返回离线符合预期。`skydive_catalog` 可查看按需能力。内置 Freefall 的版本单独显示为 `9.0.0`。

已安装依赖时可以重新打印配置，无需覆盖本机的 Codex 设置。

```powershell
.\.venv\Scripts\python.exe -I -B -X utf8 fieldlink\configure.py --mcp-config
```

## 2　选一个测试项目

准备一个独立、无敏感内容的现有项目目录，位于安装目录之外。首次配置选择下列一种方式。已有公开版的项目清单和 QQ 绑定可继续使用，先停止旧接收器并核对项目。

**仅本机 Codex。** 交互输入项目路径，之后仍可用下一种方式补绑 QQ。

```powershell
.\.venv\Scripts\python.exe -I -B -X utf8 fieldlink\configure.py --local
```

**手机 QQ 与 Codex。** 先准备支持 C2C 私聊与媒体的机器人、AppID、AppSecret 和本人在该应用下的 C2C 用户标识。标识由可信的机器人管理流程取得，不使用昵称和 QQ 数字账号。只在本机交互输入。存在项目清单时保留原清单。

```powershell
.\.venv\Scripts\python.exe -I -B -X utf8 fieldlink\configure.py
```

## 3　启动与验证

```powershell
.\.venv\Scripts\python.exe -I -B -X utf8 fieldlink\src\panel.py --start
```

核对面板所选项目，点一次「授权本班」。多项目工作站可省去 `--start`，选定项目后再启动。关闭面板时可以保留中枢和本班授权。离开工作站前明确停止接收，确认后台已经停止。只关窗口可能保留接收能力。

| 想确认什么 | 实际操作 |
|---|---|
| 电脑与手机是否共用服务 | Codex 调用 `fieldlink_status` 查看中枢和 QQ 的独立状态。授权后用 `fieldlink_context` 取当前 `service_id`，手机发「状态」核对项目 |
| 能否依据实际窗口选分支 | 先手动打开字符映射表和记事本。发「只读，先看高级查看是否勾选。没勾选就核对记事本编辑区，否则看当前字体。不要点击，附总用时」 |
| 索引是否能用 | 配好下方映射后，指定工程里实际存在的多个程序，要求核对编号、路径与直接调用关系，只查离线索引 |
| 手机能否接续工作 | 发「对话列表」，按结果选择「进入对话 1」或「新对话」。再让它概括测试项目的 README |
| 语音或照片能否追问 | 发送获准使用的测试照片，收到回执后询问「看刚发的照片，指示灯亮了吗？」 |

## 4　按需要接入现场软件

### 博途与 SuperPLC

在同一 Codex 配置里启用 [SuperPLC 3.1.1](https://github.com/qocfick-dotcom/siemens-tia-portal-mcp/tree/v3.1.1)。把 `table_targets.json` 放到 `%LOCALAPPDATA%\Freefall-FieldLink`。以下示例工作目录名为 `Demo`，包含 `Demo.ap20` 与同级的 `Vci\PLC_TEST\程序块`、`Vci\PLC_TEST\PLC 变量`，请换成本机真实映射。

```json
[
  {
    "workspace": "Demo",
    "station": "OP10",
    "plc": "PLC_TEST",
    "project": "Demo.ap20",
    "folder": "PLC 变量",
    "cpu_label": "PLC_TEST",
    "tables": {}
  }
]
```

`workspace` 是所选项目目录名。`project` 相对于这个目录，`plc` 对应 VCI 子目录。首次先核对只读索引，再按需确认已打开工程的进程、项目和 PLC。查询不授权上线、下载、修改运行值或启停。

**受保护的 SCL 写回还依赖现场工程规范。** `project/vci*.yaml` 需有唯一匹配的 `plc_name`、`workspace_name`、`workspace_dir`、`local_path`。`project/project.yaml` 的 `platform.root` 指向包含该项目的可信平台根目录，平台需要提供 `tools/verify_vci_ready.py` 增量校验器。路径、输入参数和扫描范围回执见 [field_change.py](src/field_change.py)。发布包不内置现场校验器，缺少它时不能走这条自动写回路径。请保留校验并先用离线副本验收。

### 多厂商 MCP 与窗口操作

Codex 可以同时加载独立的工程、HMI、机器人、视觉与日志 MCP。QQ 侧普通开发会话以 [policy.py](src/policy.py) 和当前用户配置决定工具范围。专用接口能查询时先取工程数据，界面观察使用 `skydive_catalog` 查询签名，再由对应入口执行。跨应用步骤以 [windows.json](windows.json) 的应用、控件与动作范围为准。更换目标、人工接管或回读不确定时先停下核实。

### 本地 OCR 与可选外部视觉

```powershell
uv pip install --python .\.venv\Scripts\python.exe -r fieldlink\requirements-vision.txt
```

在授权的中枢里，用 `freefall_find` 所得窗口令牌和局部像素区域调用 `skydive_see`。OCR 只作文字观察。独立视觉服务需另装受信任且兼容的 Lab 组件，用 `SKYDIVE_VISUAL_ROUTER` 指向其 `router.py` 的本机绝对路径。配置前核对代码来源，启用外部服务前先取得共享同意和系统授权。未安装时仍可进行本机操作和本地 OCR。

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
| `table_targets.json` | 站名、工程和离线索引的本机映射，示例见上文 |
| `monitor_targets.json` | 可选的本地程序块映射。字段见 [monitor_plan.py](src/monitor_plan.py)，实际操作仍需核实在线状态 |
| `hmi.json` | 可选的本机只读服务清单 |
| `service.json`、`task-*.json`、`thread-*.json` | 运行状态、任务与回执、对话索引。请按现场规定管理和清理 |

## 离线验证

工作站安装依赖、加载上述 Codex 工具配置后，可执行下列命令。测试使用临时文件、合成图片和模拟回执，无需登录 QQ。部分用例会读取 Codex 配置文件的时间戳及工具可用范围。

在没有 Codex 配置的干净测试机上，请按 [Windows 离线工作流](../.github/workflows/offline.yml) 的 `Test FieldLink` 步骤，在临时目录创建隔离的测试用户配置。该步骤仅模拟工具声明，不含服务命令、账号或设备连接。请勿用测试配置替换工作站配置。

```powershell
.\.venv\Scripts\python.exe -I -B -X utf8 -m unittest discover -s fieldlink/tests -v
.\.venv\Scripts\python.exe -I -B -X utf8 -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -I -B -X utf8 scripts\smoke.py
```

工程软件操作和实际手机收件需要在获准环境中单独验收。请阅读[隐私与操作边界](../SECURITY.md)。
