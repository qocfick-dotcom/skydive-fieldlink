# Skydive FieldLink R10 · 一句话，联调一条产线

[![Windows 离线回归](https://github.com/qocfick-dotcom/skydive-fieldlink/actions/workflows/offline.yml/badge.svg)](https://github.com/qocfick-dotcom/skydive-fieldlink/actions/workflows/offline.yml)
[![R10](https://img.shields.io/badge/R10-10.0.0-087f72)](https://github.com/qocfick-dotcom/skydive-fieldlink/releases/tag/v10.0.0)
[![License MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

**站在设备旁，把你看见的现象发给工程电脑。AI 顺着这件产品的信号，查程序、看画面、追记录，把判断依据带回手机。**

> 相机明明判了 OK，为什么这件料还是被剔除了？帮我查这一件。

这句话里最难的三个字是 **“这一件”**。此刻相机显示的 OK 可能已经属于下一件。要找出原因，得把相机的触发号、PLC 当时的步序、HMI 的报警和上位机的工件记录对齐。

Skydive FieldLink 把这些工程工具接到同一个任务里。现场可以用 QQ 发文字、语音或照片，工程师也可以直接在 Codex 里提问。两个入口共用一台 Windows 工作站上的常驻服务、工程索引和已核实的结果。AI 能根据刚刚读到的值选择下一步，遇到专用 MCP 覆盖不到的界面，再调用 Freefall 做窗口定位、操作和回读。

**[下载 R10 · Windows x64](https://github.com/qocfick-dotcom/skydive-fieldlink/releases/tag/v10.0.0)**　·　[首次配置](fieldlink/README.md)　·　[实测与计时](docs/validation.md)　·　[授权和隐私](SECURITY.md)

## 真实工作站上，一句话能走多远

![R10 实测，QQ 核查三个程序 4.15 秒，跨软件条件任务 8.06 秒，四窗口五步回验全部通过](docs/r10-results.svg)

| 发给工作站的任务 | 返回前做了什么 | 实测用时 |
|---|---|---:|
| 查三个程序的真实块号、相对路径和直接调用关系 | 复用同一份 215 个对象的离线索引，返回三块编号与路径，按证据说明是否查到直接调用 | **4.15 秒** |
| 先看一个开关的实际状态，再决定查哪个程序 | 读字符映射表，按未勾选分支检查记事本编辑区和 Windows 版本窗口，再返回对应工位程序路径 | **8.06 秒** |
| 在四个窗口之间完成五步操作 | 核对编辑区、读开关、在临时窗口输入中文、检查另一窗口、回到原目标逐字回读 | **0.811 秒** |

前两条从 R10 收到 QQ 消息计到腾讯接口回执，含模型思考与回传。第三条仅计已定位目标后的执行与核验。每条均为单次实测。用 Windows 测试窗口验证分支与输入，可以避免在生产界面试点按钮。

**工程修改也量到了最后一步。** 上一轮 FieldLink 9.2.1 与 [SuperPLC 3.1.1](https://github.com/qocfick-dotcom/siemens-tia-portal-mcp) 在真实博途 V20 离线工程上给三个程序各改一行注释，批量写回、编译、保存，三块全部回比通过。QQ 整单从同组旧版本的 **77.37 秒降到 39.07 秒**。另三个初始化程序用时 **20.77 秒**。六块均已恢复，未下载。[查看写回分段与版本差异](https://github.com/qocfick-dotcom/siemens-tia-portal-mcp/blob/v3.1.1/docs/FIELDLINK.md)

## 如果下一件已经到了，怎么追上一件

下面是一条可按现场接口组合的排查路径。需要相应厂商的 MCP、工程权限和历史记录。上面的实测没有覆盖整条视觉产线。

| 要核对的问题 | 去哪里找证据 | 这一步能排除什么误判 |
| --- | --- | --- |
| 这一件到底判了什么？ | 视觉任务号、原图、触发时间、判定和结果有效信号 | 把下一件的画面当成上一件的结果 |
| PLC 在判定窗口内收到了什么？ | 输入变化记录、握手位、步序和剔除条件 | 相机给出 OK 就等于 PLC 已采纳 OK |
| 操作员当时看到了什么？ | HMI 报警时间、标签绑定、画面刷新与通信质量 | 用当前画面推断故障发生时的状态 |
| 剔除命令对应哪一件？ | 上位机条码、配方、工件队列和剔除记录 | 把工件跟踪错位当作视觉误判 |

如果同一件产品的 OK 在 PLC 判定窗口关闭之后才到，下一步就查握手时序。若结果按时到达，转查剔除位还有哪些写入者。缺少触发号或采样区间有空档时，先给出缺口和下一次需要采集的信号。仅凭当前屏幕上的 OK 无法还原上一拍。

## 一台工程电脑，可以组合哪些 MCP

| 工程环节 | 可接入的工具 | 可以交给 AI 的工作 |
|---|---|---|
| 西门子 PLC 与博途 | [SuperPLC](https://github.com/qocfick-dotcom/siemens-tia-portal-mcp) + Freefall | 批读源码和引用、定位写入者、切到编辑器核对实际块、按范围写回并检查编译与回比 |
| 汇川控制系统 | InoPLC | 用已开放的工程接口核对程序、变量、工位状态和诊断结果 |
| 触摸屏与报警 | [SuperEBPro](https://github.com/qocfick-dotcom/weintek-easybuilder-mcp)、博途 HMI、项目 Web HMI | 对照报警文字、地址与 PLC 条件，核查画面并回传有时间标记的截图 |
| 机器视觉、机器人 | 厂商或自建 MCP、Windows 界面和本地 OCR | 按触发号核对图像与判定、配方和握手，复查调整前后的样本 |
| 上位机与电气图纸 | Codex、日志接口、[QElectroTech MCP](https://github.com/qocfick-dotcom/qelectrotech-mcp) | 把工件号、程序记录和图纸端子对应起来，追查信号在哪里丢失 |

**按工程自由组合。** 专用 MCP 可以独立安装在同一个 Codex 客户端。R10 的手机工程策略已识别 SuperPLC、InoPLC 和 SuperEBPro。新增厂商接口要配置工具范围、目标核对和回读方法。Codex 能看见某个工具，并不意味着 QQ 自动取得它的权限。当前公开的实测覆盖博途离线工程、Windows 多窗口与本地 OCR，其他组合按项目验收。

## 为什么第二句话还能接着查

```mermaid
flowchart TD
    Q["手机 QQ · 文字 / 语音 / 照片"] --> H["Skydive 常驻现场服务"]
    C["Codex · 统一 MCP 入口"] --> H
    H --> P["核对项目、工位、授权与上次证据"]
    P --> A["AI 选择下一步"]
    A --> T["工程 MCP · 查工程与运行数据"]
    A --> W["Freefall · 看窗口、操作、回读"]
    T --> V{"结果是否足以回答？"}
    W --> V
    V -->|仍需查证且允许继续| A
    V -->|已核实| R["返回结论、依据和整单用时"]
    V -->|接管、越界或操作结果不明| S["停止输入，标明已完成部分"]
```

- **共用上下文。** 关闭面板可保留中枢。手机和电脑接着同一项目工作，换工程时重新核实目标。历史快照保留采样时间。
- **按需读取。** 从索引定位对象，按调用关系展开源码、引用和依赖。用一次批读替代逐块往返。程序监控要核实在线状态与监视开关，打开编辑器只证明页面已打开。
- **按结果验收。** 文字投递、图片投递、界面核验、工程保存和控制器下载分别记录。人工接管后停止输入，未知结果先查原任务。
- **保留专用工具。** R10 在 Codex 里注册 20 个工具，通过 `skydive_catalog` 按需查看 49 项桌面和 8 项视觉相关能力。外部视觉组件需另配并获准共享。本地 OCR 可独立使用。

## 先用一条离线记录体验

> “刚刚光电亮了一下，程序收到信号了吗？”

用随仓库提供的虚构记录就能试。需要 Python 3.11 或以上版本，离线运行，无需连接控制器。

```powershell
python -X utf8 skills/plc-commissioning/scripts/io_edges.py examples/events.jsonl --point I10.2 --active 1
```

样例中有一次 **200 毫秒**的有效脉冲，另有一段采样缺口。看到脉冲能说明记录中出现过该信号。要判断顺控有没有接受它，还需核对当时的步序、联锁和扫描时序。缺口内的状态保持未知。

## 从哪里开始

| 我现在想做什么 | 从这里开始 |
|---|---|
| 让 Codex 和手机共用 R10，先做只读测试 | [工作站安装与首次配置](fieldlink/README.md) |
| 单独运行 Freefall，了解桌面接管与窗口验证 | [独立安装](docs/setup.md) · [接管保护](docs/takeover.md) |
| 开通现场通话、相机预览或工位诊断页 | [FieldCall](docs/fieldcall.md) · [连接 Codex](docs/fieldcall-codex.md) · [工位诊断](docs/station.md) |
| 查看实测条件、内存变化和限制 | [测试记录](docs/validation.md) · [可选视觉协作](docs/skydive.md) |

## 适用范围与方向

适合设备调试、联机排障、远程技术支持和工程交接。目标是让现场人员留在设备旁，把查证、调整、复测串成同一段对话。下一步优先把工件号、时间戳与触发记录带进更多视觉、机器人和上位机接口，让每一次判断都能追溯到当时的数据。

语音用于只读查询。工程修改、工程同步、设备下载与实时写值各有独立范围。软件任务停止不能代替设备急停。发布包不含客户工程、地址清单、账号密钥、厂商软件授权、语音模型或外部视觉服务。欢迎提交[脱敏后的复现步骤](https://github.com/qocfick-dotcom/skydive-fieldlink/issues/new/choose)。

原仓库名为 Freefall Industrial。本项目基于 [Freefall](https://github.com/walidboulanouar/freefall) 独立开发，保留上游 MIT 许可和贡献者署名。[上游与修改记录](docs/upstream.md)

**English** · Skydive FieldLink R10 connects QQ and Codex to one resident Windows commissioning service. Combine engineering MCP servers with verified desktop actions and local OCR to trace a part across PLC logic, HMI alarms, vision results and supervisory logs. [Benchmarks and scope](docs/validation.md) · [Getting started](fieldlink/README.md)
