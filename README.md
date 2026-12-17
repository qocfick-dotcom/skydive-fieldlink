# Freefall Industrial · 工控现场调试特化版

[![Windows 离线回归](https://github.com/qocfick-dotcom/freefall-industrial/actions/workflows/offline.yml/badge.svg)](https://github.com/qocfick-dotcom/freefall-industrial/actions/workflows/offline.yml)
[![Release](https://img.shields.io/github/v/release/qocfick-dotcom/freefall-industrial?include_prereleases&label=Windows)](https://github.com/qocfick-dotcom/freefall-industrial/releases)
[![License MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

**让电工、钳工用现场语言描述现象，让电脑负责查工程、找信号、对图纸。**

这是基于 [Freefall](https://github.com/walidboulanouar/freefall) 的 Windows 工控调试特化开发版，面向 PLC、触摸屏和自动化设备的现场联调。当前持续测试、更新，优先解决博途多工程定位、窗口焦点、连续操作和语音对点。

**长期目标**是让电工、钳工站在设备旁，通过语音和视频通话完成设备诊断、调试和经授权的修改，逐步减少他们在不同专业软件间切换、查找变量和记忆菜单的负担。工程软件仍在工作站上处理组态、编译与传输。

[下载开发版](https://github.com/qocfick-dotcom/freefall-industrial/releases) · [安装与接入](docs/setup.md) · [调试技能](skills/plc-commissioning/SKILL.md) · [现场经验](docs/field-notes.md) · [测试记录与路线图](docs/validation.md)

## 现场可以怎么说

> **电工**　我刚按了一下停止，程序收到没有？<br>
> **助手**　停止输入有完整的按下和松开，持续 200 毫秒。还没看到机构停止反馈。

> **钳工**　阀岛地址已经对了，最后一槽为什么还红？<br>
> **助手**　先核对实物输出容量和组态槽位。我查这一段 Q 地址有哪些气缸在用，先不动阀。

> **调试员**　两个工程都开着，帮我选中这台 PLC，展开右键菜单。<br>
> **助手**　已定位目标工程，PLC 行已选中，菜单已打开。还没有选中菜单项。

以上是交互示例。第一段可用仓库里的模拟事件重放。实际结论取决于当前接入的数据源和时间戳。

## 目前能做什么

| 能力 | 实现 |
|---|---|
| 博途焦点 | 工程路径、进程和窗口共同定位。分别识别前台窗口、项目树当前行、菜单是否打开和具体条目焦点。 |
| 连续操作 | 同一窗口复用会话。一次操作等待指定结果，拿到新快照再继续。已经选中就跳过，超时先看实际结果。 |
| 跨项目复用 | 批量查询项目树可见控件。换项目重新绑定，不把上个工位的地址、设备或权限带过去。 |
| IO 对点 | 后台记录已有数据源的变化、持续时间、坏质量和记录缺口。支持 JSONL、兼容的本机 HMI 以及导出的 SuperPLC 监视事件。 |
| 对接工程软件 | Freefall 处理工程界面，SuperPLC 等独立 MCP 处理厂商工程数据、在线诊断和授权变更。按任务选最短路径。 |
| 现场经验 | 自带跨项目 Skill、同型号设备差集工具、输入变化分析工具和可替换的离线案例。 |

本版包含 **35 个 MCP 工具**。语音入口由宿主提供。视频通话、用现场画面辅助定位实物和完整的远程修改闭环属于后续计划。本仓库没有捆绑博途、厂商授权、远程通话服务或可直接部署的现场工程。

## 两分钟离线体验

只需要 Python 3.11 或更高版本，无需 PLC、博途、网络扫描或管理员权限。在仓库根目录运行以下命令。

```powershell
python -X utf8 skills/plc-commissioning/scripts/io_edges.py examples/events.jsonl --point I10.2 --active 1
python -X utf8 skills/plc-commissioning/scripts/pn_delta.py examples/devices.json
```

第一条处理一次 200 毫秒的输入脉冲和一个采样缺口。第二条在两份虚构的设备清单里找出唯一新增的同型号设备，只输出候选。完整 MCP 安装见[Windows 安装指南](docs/setup.md)。

## 怎么配合

```mermaid
flowchart LR
    A["现场人员 · 语音 / 文字"] --> B["MCP 宿主 + 现场调试 Skill"]
    B --> C["Freefall Industrial"]
    B --> D["独立工程 MCP"]
    C --> E["工程窗口 · 项目树 · 焦点"]
    C --> F["已有 IO 记录或本机 HMI"]
    D --> G["工程数据 · 诊断 · 授权变更"]
    H["视频通话 · 规划中"] -.-> B
```

调试时优先复用有效连接和证据。目标、范围和必要授权已明确就直接执行。只在目标不明、影响扩大、结果不确定或工具要求独立确认时停下来问。禁止用空写、强制信号、反复下发或短接安全回路来试通信。窗口确认、PLC 回读和机械动作需要各自的证据。

## 参与测试

欢迎提交[脱敏后的复现步骤](https://github.com/qocfick-dotcom/freefall-industrial/issues/new/choose)，尤其是不同博途版本、分辨率、焦点丢失、菜单超时和短脉冲漏采。请不要上传客户工程、真实地址、现场视频、证书、密钥或未处理的屏幕截图。

本项目是独立维护的下游版本，保留上游 MIT 许可与署名。[上游版本与修改说明](docs/upstream.md) · [安全与隐私](SECURITY.md)

**English** · A Windows Freefall derivative for industrial commissioning. It adds project-scoped TIA Portal navigation, keyboard and menu focus checks, event capture and reusable PLC troubleshooting skills. Voice comes from the host. Video-assisted field commissioning is a development goal.
