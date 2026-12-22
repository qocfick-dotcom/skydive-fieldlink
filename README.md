# Skydive FieldLink R10

[![Skydive FieldLink R10 技术路线与现场价值。QQ 和 Codex 共用常驻工程上下文，AI 调用工程 MCP 与 Freefall，根据回读结果继续查证。](docs/r10-architecture.png)](https://raw.githubusercontent.com/qocfick-dotcom/skydive-fieldlink/main/docs/r10-architecture.png)

<p align="center">
  <strong><a href="https://github.com/qocfick-dotcom/skydive-fieldlink/releases/tag/v10.0.0">下载 R10</a></strong>
  · <a href="fieldlink/README.md">首次配置</a>
  · <a href="docs/validation.md">实测记录</a>
  · <a href="SECURITY.md">授权与隐私</a>
</p>

**现场人员用 QQ 发来一句话、一张照片或一段语音，工程师在 Codex 里接着查。** 两个入口共用 Windows 工程站上的 Skydive 常驻服务，交接时能沿用同一份工程索引和已核实的结果。

AI 优先从工程 MCP 读取数据。遇到只有软件界面才能完成的步骤，Freefall R9 负责定位窗口、操作控件和回读结果。每一步拿到的证据，决定下一步查什么。

## 一件产品，四套软件

> 相机明明判了 OK，为什么这件料还是被剔除了？

关键在于找准**同一件产品**。操作员走到屏幕前时，画面上的 OK 可能已经属于下一件。

1. **视觉系统**　按工件号和触发时间找到原图，确认判定结果何时有效。
2. **PLC**　对照步序、握手信号和判定窗口，检查控制器收到 OK 的时刻。
3. **HMI**　核对当时的报警、通信状态和画面刷新时间。
4. **上位机**　沿工件队列追到剔除记录，确认这条命令对应哪一件产品。

如果 OK 到得太晚，就查握手时序。如果按时到达，就追查还有哪些程序写了剔除位。缺少关键记录时，先列出证据缺口和下一次要采集的信号。

*这是按项目组合的联调示例，需要相应接口、权限和历史记录。以下实测分别验证工程查询、跨软件判断和连续操作。*

## R10 实机表现

| 实测任务 | 工作站核实了什么 | 用时 |
|---|---|---:|
| QQ 查询三个程序 | 从同一份离线索引核对块号、路径和直接调用关系 | **4.15 秒** |
| QQ 跨软件条件查询 | 确认「高级查看」未勾选后，检查另外两个窗口，再查对应的程序路径 | **8.06 秒** |
| 四个窗口连续操作 | 在临时窗口输入中文，切换窗口后回来逐字核对，**5 步全部通过** | **0.811 秒** |

两条 QQ 任务从机器人收件计到平台回执，包含模型判断与结果回传。四窗口任务只计目标定位后的执行与核验。以上均为单次实测。

[查看同题对照、模型等待与内存变化 →](docs/validation.md)

<details>
<summary><strong>上轮博途写回实测 · R9.2.1</strong>　三个程序从修改到回比，QQ 整单 39.07 秒</summary>

这组数据来自上一轮 **FieldLink 9.2.1 与 SuperPLC 3.1.1**。在 TIA Portal V20 离线工程中，三个程序各改一行注释，一次写回、编译、保存，三块回比全部通过。同组旧版本用时 77.37 秒，主要差异出在博途同步阶段。

另三个初始化程序用时 20.77 秒。测试后已恢复并核对六块原文，全程未下载。R10 本轮未重做写回测试。

[查看两组任务的分段计时与恢复记录](https://github.com/qocfick-dotcom/siemens-tia-portal-mcp/blob/v3.1.1/docs/FIELDLINK.md)

</details>

## 按现场需要组合 MCP

把各厂商的工具接入同一个 Codex 客户端，让它们围绕同一台设备、同一个工件或同一个信号协作。

| 工程工具 | 联合调试场景 |
|---|---|
| [SuperPLC](https://github.com/qocfick-dotcom/siemens-tia-portal-mcp) 与 Freefall | 在博途中追查变量写入者，定位实际程序块，按授权写回并检查编译和回比结果 |
| InoPLC | 对照汇川 PLC 的程序、变量和工位状态，追踪未满足的运行条件 |
| [SuperEBPro](https://github.com/qocfick-dotcom/weintek-easybuilder-mcp)、博途 HMI、项目 Web HMI | 对照报警文字、标签地址和 PLC 条件，核对画面并回传带采集时间的截图 |
| 视觉、机器人厂商或自建 MCP | 按触发号关联图像、配方和握手信号，用同一批样本复查调整效果 |
| 上位机日志接口与 [QElectroTech MCP](https://github.com/qocfick-dotcom/qelectrotech-mcp) | 把工件记录、程序信号和图纸端子对应起来，定位信号丢失的环节 |

R10 的 QQ 工程策略已识别 SuperPLC、InoPLC 和 SuperEBPro。新增工具需按现场配置调用范围、目标核对和回读方式。Codex 中已安装的工具仍需单独核对 QQ 侧权限。

<details>
<summary><strong>技术细节</strong>　两个入口如何共享工程上下文</summary>

- **同一现场服务**　关闭面板可保留中枢。换工程时重新核实目标，历史快照保留采样时间。
- **按依赖批读**　先从索引定位对象，再沿调用关系读取源码和引用，减少逐块往返。
- **按结果验收**　打开编辑器后，还要回读在线状态和监视开关，才能报告程序监视已开启。人工接管或结果不明时停止输入，先核对原任务。
- **按需加载能力**　Codex 只需注册一个入口、20 个工具。通过 `skydive_catalog` 查看 49 项桌面和 8 项视觉相关能力。本地 OCR 可单独使用，外部视觉服务需另配并获准共享。

</details>

## 不接设备，先试一次

> 刚才光电传感器亮了一下，程序收到信号了吗？

用 Python 3.11 或更高版本，在仓库根目录分析随附的虚构采样记录。

```powershell
python -X utf8 skills/plc-commissioning/scripts/io_edges.py examples/events.jsonl --point I10.2 --active 1
```

你会看到一个 **200 毫秒**的有效脉冲和一段采样缺口。要判断顺控程序有没有采纳这个信号，还需核对当时的步序、联锁和扫描时序。缺口内的状态保持未知。

## 安装与使用

Windows x64 发布包包含本机组件。现场工程、厂商软件授权、语音模型和外部视觉服务需自行准备。

- **现场与电脑协作**　[首次配置和只读测试](fieldlink/README.md) · [现场通话与相机预览](docs/fieldcall.md) · [通话接入 Codex](docs/fieldcall-codex.md)
- **Windows 工程站**　[独立安装 Freefall](docs/setup.md) · [人工接管](docs/takeover.md) · [工位诊断](docs/station.md) · [可选视觉协作](docs/skydive.md)
- **测试与反馈**　[测试记录](docs/validation.md) · [提交脱敏后的复现步骤](https://github.com/qocfick-dotcom/skydive-fieldlink/issues/new/choose)

> [!IMPORTANT]
> 语音用于只读查询。工程修改、同步、下载和实时写值分别核对授权。停止软件任务不能代替设备急停。分享截图或日志前，请先移除账号、凭据、工程路径和设备地址。[查看操作边界与隐私说明](SECURITY.md)

---

**English** · Skydive FieldLink R10 connects QQ and Codex to one Windows commissioning service. Combine engineering MCP servers, desktop controls and local OCR to trace a workpiece across PLC logic, HMI alarms, vision results and production logs.

原仓库名为 Freefall Industrial。项目基于 [Freefall](https://github.com/walidboulanouar/freefall) 独立开发，保留上游 MIT 许可和贡献者署名。[上游与修改记录](docs/upstream.md)

[![Windows 离线回归](https://github.com/qocfick-dotcom/skydive-fieldlink/actions/workflows/offline.yml/badge.svg)](https://github.com/qocfick-dotcom/skydive-fieldlink/actions/workflows/offline.yml)
[![R10](https://img.shields.io/badge/R10-10.0.0-087f72)](https://github.com/qocfick-dotcom/skydive-fieldlink/releases/tag/v10.0.0)
[![License MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
