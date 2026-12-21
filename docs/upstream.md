# 上游和修改范围

项目基于 [Freefall](https://github.com/walidboulanouar/freefall/tree/8fc22dd0255aebf05d1aa777dd2920ebdcdd472a)，保留 [MIT 许可](../LICENSE) 和署名。源代码基线、合入的 PR 快照与本地版本标识记录在 [UPSTREAM.json](../UPSTREAM.json)。

- 以 Windows 客户端 0.3.0 和 Python 包为基础。合入 [键盘焦点报告 #1295](https://github.com/walidboulanouar/freefall/pull/1295) 与 [独立 UIA 线程 #1782](https://github.com/walidboulanouar/freefall/pull/1782) 的相关实现，并整合原有 Windows 窗口捕获、菜单、控件缓存与刷新改动。下游版本号仅用于本项目。
- R3 选取[上游截至 67d3757 的改动](https://github.com/walidboulanouar/freefall/compare/8fc22dd0255aebf05d1aa777dd2920ebdcdd472a...67d375713405aab12cea4bc5eadab121d822af71)，同步操作规则、卡住时的退出处理和滚动反馈。参考 [Windows 分支 e30e189](https://github.com/hyy829119/freefall/tree/e30e1892e1aa6b2b95c7b3c6fbd89667861d535e) 改进线程恢复和显示布局校验。
- 根据工业版的窗口绑定、树缓存和通话流程适配了[后台输入回读 #1215](https://github.com/walidboulanouar/freefall/pull/1215)、[控件树限时读取 #1845](https://github.com/walidboulanouar/freefall/pull/1845)和[千问音视频发送顺序 #1254](https://github.com/walidboulanouar/freefall/pull/1254)。慢窗口的截断结果有明确标记，输入无法确认时返回不确定状态，避免重复键入。
- `clients/` 保留 Rust 工作区及其锁文件。工业版构建入口是根目录下的 `scripts/build.ps1`，上游的 macOS 应用、整仓 Makefile 和通用安装器不属于本发行目标。
- `adapter/freefall/` 包含与此版本配套的 Python 代码，stdio 关闭时回收本地资源。`adapter/` 另有工程绑定、树与菜单焦点、后台采样缓存和 MCP 适配器。
- 发布时替换了原工作站的固定路径、案例和依赖发现方式。第三方工程工具与商业软件由使用者独立安装。参考 [Windows-MCP](https://github.com/CursorTouch/Windows-MCP)、[Microsoft WinApp CLI](https://github.com/microsoft/WinAppCli)、[Siemens TIA Portal MCP](https://github.com/qocfick-dotcom/siemens-tia-portal-mcp)。
- 原始工程、调试日志、证书、网络清单、屏幕截图和语音记录均不在发布范围。Rust 测试夹具沿用上游样本。

## R4 选择性移植

仍以官方 67d3757 为基线。以下是来自官方仓库贡献者的 PR 和社区实现。编号与源差异摘要见 UPSTREAM.json，不代表上游已发布。

- [#1754](https://github.com/walidboulanouar/freefall/pull/1754) 给抓帧附上原始采集时间，在工业版保留窗口缓存、博途菜单和目标复核。复合画面采用保守时间，重用 JPEG 不推进其采集时间。Rust 共享帧结构的 Linux 构造点同步更新，未在 Linux 构建。
- Windows 社区 hyy829119 的 [#2135](https://github.com/walidboulanouar/freefall/pull/2135) 处理迟到的元数据，并在工业版限制丢失采集时刻的画面作为成功证据。
- [#2400](https://github.com/walidboulanouar/freefall/pull/2400) 仅在明确写入前拒绝时允许规划器重新定位，截断的控件表不作为恢复依据。后台输入结果未知时禁止重放。
- [#2461](https://github.com/walidboulanouar/freefall/pull/2461) 处理虚拟显示器编号碰撞。[#2505](https://github.com/walidboulanouar/freefall/pull/2505) 改进 Python 抓帧的局部变化检测和心跳基准。界面变化不能替代 IO 或字段回读。
- 参考 [#1254](https://github.com/walidboulanouar/freefall/pull/1254) 后续改动，给千问通用及手机通话路径增加连接身份复核与编码失败处理。保留原有 Codex 通话、原对话转交和手机媒体传输。

## R6 Windows 与博途

- 参考 [Windows 社区分支](https://github.com/hyy829119/freefall/commit/61fc5e9a8d1fde0b9ae41d840145728747626f84)，按本地 Rust 结构适配 [#2548](https://github.com/walidboulanouar/freefall/pull/2548) 抓帧失败清理与 [#2584](https://github.com/walidboulanouar/freefall/pull/2584) 后台 UIA 焦点设置，移植 [#2561](https://github.com/walidboulanouar/freefall/pull/2561) 缩放取样及回归。
- 适配 [#2609](https://github.com/walidboulanouar/freefall/pull/2609) 的弹窗上下文复核。参考 [#2635](https://github.com/walidboulanouar/freefall/pull/2635) 的行归属思路，在博途重新核对引用的设备、父级、成员、目标块和访问类型。没有移植通用行 ID 表。
- R6 工作台是本地新增功能。以上 PR 为贡献者快照，未整体替换上游。Windows Skydive 通过可见页面协作，无私有接口依赖。
