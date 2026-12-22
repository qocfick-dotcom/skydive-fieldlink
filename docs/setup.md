# Windows 安装与接入

**使用 R10 统一入口时，请直接按 [QQ 与 Codex 配置指南](../fieldlink/README.md) 操作。** 本页介绍独立 Freefall 和可选组件。两种入口只启用一种。

## 先选安装方式

| 需求 | 准备 |
|---|---|
| 先看输入变化、设备清单差异 | Python 3.11+，按 [README](../README.md) 直接运行两个脚本 |
| 只把调试经验交给助手 | 将仓库内整个 `skills/plc-commissioning` 目录放到宿主的技能目录。已有同名技能时先比较，避免覆盖自定义规则。 |
| 使用 Windows 工程窗口 | Windows x64、[uv](https://docs.astral.sh/uv/)、已安装并授权的工程软件。优先下载 Release 的 Windows x64 压缩包。 |
| 自行构建 | 另需 Rust stable MSVC、Visual Studio C++ Build Tools 和 Windows SDK |

## 启动 MCP

R4 支持独立启动[工位诊断页](station.md)，无需先启动 MCP 或手机通话。页面使用现场通话的 Python 环境。

1. 解压 [Windows 发行包](https://github.com/qocfick-dotcom/skydive-fieldlink/releases) 到可写目录，核对发布页的 SHA-256。二进制未签名，源码可审查和重建。GitHub 自动生成的 Source code 不含 EXE。从源码使用时在仓库根目录先执行 `.\scripts\build.ps1`。
2. 在该目录打开 PowerShell，执行 `.\scripts\setup.ps1 -Standalone`。脚本使用 uv 创建 Python 3.13 的 `.venv` 和 Python 3.14 的 `.venv-uia`。未使用工程界面时可用 `-WithoutUIA` 仅安装基础服务。脚本只打印示例配置，不会改写宿主配置。
3. 需要窗口捕获时，使用交互终端运行下面的首次连接测试。它启动一个临时测试窗口，只请求这个进程的私有干运行会话，由上游原生客户端展示接收方。按提示决定是否同意。不会连接 PLC。拒绝后仍可使用本地离线脚本。

```powershell
.\.venv\Scripts\python.exe -I -B -X utf8 scripts\first_use.py
```

4. 把安装脚本输出的 TOML 加到 Codex 配置中的一个 `[mcp_servers.freefall]` 节。其他宿主按相同的 Python 路径、参数、工作目录和环境变量配置 stdio。重新加载服务后调用 `freefall_status`，预期 `release` 为 `9.0.0`。若显示其他版本，检查宿主是否仍绑定旧进程。
5. 若要自动置前后台窗口或调用 `winapp_find`，另行安装支持 `winapp ui` 的 Microsoft WinApp CLI。在 `[mcp_servers.freefall.env]` 下增加 `FF_WINAPP_EXE`，值为本机 winapp.exe 的绝对路径。默认查找 `tools/winapp.exe`。未安装时可以手动将目标置前，项目树读写仍要遵守窗口绑定。已有独立 Windows-MCP 运行环境时，`FF_UIA_PYTHON` 可指定其 Python 绝对路径。

仅把已授权、必要的窗口数据交给宿主。回环桥接并不控制宿主模型的数据去向。参见[隐私说明](../SECURITY.md)。

R6 的[协作工作台](skydive.md)和博途导航需要默认安装的 UIA 环境。只有后台置前需要 WinApp CLI。确认宿主已加载 49 个工具后，可使用[应用切换与自动接管](takeover.md)。画面识别可选本机 OCR，基础窗口定位和控件导航无需语音模型。

## 常用操作

- **读控件**　先用对应工程工具确认项目与 PID。在同一个项目树内用 `windows_mcp_batch` 批查名称，最多 32 项。只等某一项出现可用 `freefall_editor_find`。
- **选择项目**　`winapp_focus_editor` 支持 `fit=true` 处理超出工作区的窗口。`freefall_editor_open` 可切到项目视图并查 PLC。已有项目视图直接查。
- **选择行和菜单**　`freefall_tia_tree` 使用完整可见行名及 `select` 或 `context`。选中同一行可跳过重复输入。`freefall_editor_focus` 可分别报告窗口、树行和菜单焦点，内部资源名可能与显示文字不同。
- **连续操作**　`freefall_bind_editor` 绑定工程，默认 dry-run。需要已授权的实际界面输入时才选择 background。`freefall_step` 发送一次输入并等待界面条件，下一步使用返回的新快照。`freefall_wait_for` 仅等待。切换工程后不要使用旧快照。操作不确定时先看实际终态，不自动重试。
- **本地记录**　`freefall_io_start` 支持本机 JSONL 文件和兼容的本机 HMI。用返回的 watch_id 调 `freefall_io_poll`，将 next_after 作为下次 after。结束用 `freefall_io_stop`。不要把回放当实时状态。每路最多 256 个点、4096 条事件，最长 3600 秒。
- **工程变更**　另装相应的工程 MCP，按工程规则完成预览、授权、执行和结果核对。该发行包没有授予厂商软件的操作权限。

## 接入本地数据

- [事件示例](../examples/events.jsonl) 的时间戳需带时区，质量良好时只接受 0/1 或布尔。读取已有行需显式设置 `history=true`。格式和断序处理见[事件分析说明](../skills/plc-commissioning/references/offline-tools.md)。
- HMI 适配器要求本机回环地址、可识别的 `/api/health`、`/api/hmi-config` 和 `/plc` WebSocket。仅兼容已约定的完整稀疏映像，采用其他协议时先转换为 JSONL。实机数据还要匹配目标主机。记录器不会自行创建 PLC 订阅。
- `freefall_field_guide` 默认从 [虚构案例](../examples/field-guide.json) 查找项目 DEMO、工位 A、报警 17。可在版本库外建立自己的 JSON 并配置绝对路径 `FF_FIELD_CATALOG`，将 example 设为 false。站点可另配 `hmi` 对象，含相对目录内的离线文件 file、sha256 和页号到可见标题的映射 pages。仅使用可信目录。`freefall_field_page` 只在有效离线引用和正确的已开编辑器上定位页面。

## 本地验证

```powershell
.\.venv\Scripts\python.exe -I -B -X utf8 -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -I -B -X utf8 scripts\smoke.py
cargo test --manifest-path clients/Cargo.toml --release --locked -p freefall-client-core -p freefall-windows --lib --test session_fake --test spec --test hanging_app -j 2
```

退出时先结束记录器，断开私有连接，再停用宿主中的 Freefall 条目。多版本并存时只切换脚本路径，保留旧目录便于回退。
