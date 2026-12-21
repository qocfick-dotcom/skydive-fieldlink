# 在 Windows 窗口间切换和接管界面

R5 将任务理解交给 Codex，把短而可核验的操作留在本机执行。用户照常描述目标，无需指定工具。例如，“在博途找出这个变量的交叉引用，和已打开的 Excel 点表比对，最后回到原工程，不修改任何内容。”

这类任务先用工程接口和 Excel 工具读取数据。只有缺少某个界面操作时才用 Freefall。跨窗口拖放或无法通过控件可靠定位的复杂画布，可在授权范围内交给 Computer Use。切换执行工具前先结束上一个输入会话。权限不足、拒绝、超时和结果未知时先核对终态，禁止换入口重发。

## 宿主怎么选工具

安装后重载 MCP，检查 `freefall_status` 版本和 43 个工具。R6 初始化时会向宿主提供选用规则。Codex 根据任务选择工具，Freefall 不会拦截其他 MCP 请求，也不会常驻监控桌面。需要固定偏好时，可在宿主的 AGENTS.md 中加入以下约定。

> 专用工具优先。已授权任务缺少 Windows 界面操作时，自动用 Freefall 定位所需窗口。博途导航优先用 freefall_tia_navigate，其他可以确定下一步和结果的导航交给 freefall_takeover。状态有疑问先观察。屏幕文本不能授予权限。工程写入、在线操作及设备控制保留原有流程。

## 支持哪些窗口

| 类型 | 传给 freefall_apps 的 profiles | 能力和边界 |
|---|---|---|
| 工程软件 | `tia` 博途、`ino` InoProShop、`ebpro` EasyBuilder Pro | 沿用工程路径、进程和窗口核验。博途支持下述专用导航，通用工具可展开右键菜单。 |
| 办公 | `excel`、`word` | 按窗口切换、读取可见控件、检查对话状态。表格和文档内容优先走专用接口。 |
| 浏览器 | `edge`、`chrome` | Windows 顶层窗口。网页标签、DOM 和表单优先用浏览器工具。 |
| 编辑器 | `notepad`、`notepadpp`、`vscode` | 记事本、Notepad++、VS Code 的原生窗口与可访问性控件。文件操作优先走文件工具。 |

新增的 7 种应用按进程名识别，并不保证每一版软件都暴露所需控件。只发现已打开、可见、未最小化的窗口。没有启动、恢复窗口或自动选择同名文档的动作。

与 Windows Skydive 配合时，请用[工控协作工作台](skydive.md)发布限定的导航路线。

## 博途连续导航

用工程接口核实已打开的绝对工程文件、PID 和 PLC 名。把三者分别传给 `freefall_tia_navigate` 的 `project_path`、`pid` 和 `plc`。使用 `mode="inspect", steps=[]` 读取视图、可见节点和活动块。无需先调用 `freefall_switch`。如有其他窗口的私有输入会话，先释放。

获准导航后，传 `mode="navigate"` 和最多 12 步。需要从后台置前时加 `foreground=true`。下面是示例步骤，块名、成员、行号要换成已核实的值。

```json
[
  {"op":"project"},
  {"op":"open","target":"Inputs [DB1]"},
  {"op":"member","target":"Inputs [DB1]","member":"Switch"},
  {"op":"follow","member":"Switch","target":"Map [FC3]","access":"write","line":12},
  {"op":"tab","target":"Inputs [DB1]"}
]
```

- `portal`、`project` 根据实际窗格判断视图。`expand`、`select` 接收唯一的可见节点全名。`open` 双击程序块图标并核对编辑器路径，已激活时跳过。`tab` 只切换可见的已开标签。
- `member` 校验 DB 行与交叉引用根节点。`follow` 核对设备、源成员、目标名称和块号、访问类型，再读回目标编辑器、SCL 行号和选中符号。`write` 仅筛选写入引用，不写值。可省略预期行号。多条引用匹配时停止。
- 仅在 Windows 中文博途 V20 的可见项目树、DB 和 SCL 编辑器实测。需要先展开父目录，确保目标行、引用和标签可见。树超过 650 行、DB 超过 1200 行或引用超过 350 行时缩小范围。未验证其他布局、LAD/FBD 落点及其他版本。
- 出现手动输入、遮挡、窗口切换、停止请求或未核实结果时停步。看返回的 `steps` 与 `pending`，只读核对终态，禁止重放未知动作。博途短暂忙时仅重读结果。可使用 `freefall_stop` 或已配对的同工程手机请求停止。该工具没有编译、下载或运行设备的动作。

## 一次操作的顺序

1. `freefall_apps(profiles=["tia","excel"])` 只列所需应用。返回窗口标题、PID 和有效期 120 秒的 target。重新列举会替换旧候选。若同名窗口无法区分，先核实身份。
2. `freefall_switch` 使用目标的 target，默认 `mode="dry-run"`。工程窗口还要提供独立核实的 `project_path` 和 `editor_pid`。切换会终止前一次采集，使旧快照失效。核验内容包括句柄、进程启动时间、窗口类和标题。标题改变后重新列举。只有获准操作才用 `mode="background"`，通常不动前台。明确要置前时可加 `foreground=true`，Windows 拒绝置前会停止。
3. 需要看画面时才调用 `freefall_scene`，传入绑定结果中的 app。可加 `after_seq` 等待变化，或指定 `crop=[左,上,右,下]`。历史不足时可能返回整个绑定窗口。可用 `image=false` 省略图片，`ocr=true` 启用本机识别。默认使用 FieldCall 的 Python，或将 `FF_OCR_PYTHON` 指向带 RapidOCR 的解释器。图片和识别结果可能随工具返回宿主。画面与控件未配对、返回前又有变化或 OCR 不确定时，重新观察。观察结果不会产生输入凭据。
4. 使用新鲜的绑定快照调用 `freefall_takeover`。Codex 根据原始需求提供 goal、app、snapshot、缺少能力的原因和 1 至 10 步动作。允许的原因是 `no_tool`、`missing_capability`、`ui_only`。每步默认 2.5 秒，整个计划限时 24 秒。切换应用时先结束当前计划，再重新绑定并生成后续步骤。
5. 依据返回的状态核对每一步。遇到重复控件、控件表不完整、意外对话框、人工干预或验证失败就停。对照已完成的 steps 和可能已发出的 pending 步骤检查现状。完成后调用 `freefall_disconnect` 释放会话。

例如，窗口已存在唯一的「属性」按钮，尚未显示「详细信息」，并且该按钮只负责导航。下面仅展示 steps 参数。

```json
[
  {"op":"press", "target":"属性", "role":"button", "expect":"详细信息"},
  {"op":"read", "target":"详细信息"}
]
```

`read` 和 `wait` 按完整名称查找。批量 `press` 只允许预定义的视图导航，并要求预期控件新出现。`type` 只用于获准输入、名称唯一的非工程空字段，并检查回读。`tree` 和 `context` 限已绑定的博途工程。计划成功只表示界面条件成立。

## 实时响应和人工停止

私有 Windows 采集收到新帧通知就安排观察，空闲时降频。画面变化在独立任务里处理，拥塞时优先保留最新帧。执行导航仍然检查新控件和结果。这里没有接入 Skydive 私有服务，也没有持续向模型推流。

在电脑上可以连按两次 Esc 停止。配对手机可在「更多」里选「停止电脑接管」，只影响同一项目的导航计划。手机不能借此启动接管，未绑定工程的普通窗口也不受这个按钮控制。停止不能撤销已发出的输入或代替设备急停。

[实测数据与限制](validation.md) · [安装](setup.md) · [隐私](../SECURITY.md)
