# 上游和修改范围

项目基于 [Freefall](https://github.com/walidboulanouar/freefall/tree/8fc22dd0255aebf05d1aa777dd2920ebdcdd472a)，保留 [MIT 许可](../LICENSE) 和署名。源代码基线、合入的 PR 快照与本地版本标识记录在 [UPSTREAM.json](../UPSTREAM.json)。

- 以 Windows 客户端 0.3.0 和 Python 包为基础。合入 [键盘焦点报告 #1295](https://github.com/walidboulanouar/freefall/pull/1295) 与 [独立 UIA 线程 #1782](https://github.com/walidboulanouar/freefall/pull/1782) 的相关实现，并整合原有 Windows 窗口捕获、菜单、控件缓存与刷新改动。下游版本号仅用于本项目。
- `clients/` 保留 Rust 工作区及其锁文件。工业版构建入口是根目录下的 `scripts/build.ps1`，上游的 macOS 应用、整仓 Makefile 和通用安装器不属于本发行目标。
- `adapter/freefall/` 包含与此版本配套的 Python 代码，stdio 关闭时回收本地资源。`adapter/` 另有工程绑定、树与菜单焦点、后台采样缓存和 MCP 适配器。
- 发布时替换了原工作站的固定路径、案例和依赖发现方式。第三方工程工具与商业软件由使用者独立安装。参考 [Windows-MCP](https://github.com/CursorTouch/Windows-MCP)、[Microsoft WinApp CLI](https://github.com/microsoft/WinAppCli)、[Siemens TIA Portal MCP](https://github.com/qocfick-dotcom/siemens-tia-portal-mcp)。
- 原始工程、调试日志、证书、网络清单、屏幕截图和语音记录均不在发布范围。Rust 测试夹具沿用上游样本。
