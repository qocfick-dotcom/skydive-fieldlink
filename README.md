# Skydive FieldLink · 工控现场助手

[![Windows 离线回归](https://github.com/qocfick-dotcom/skydive-fieldlink/actions/workflows/offline.yml/badge.svg)](https://github.com/qocfick-dotcom/skydive-fieldlink/actions/workflows/offline.yml)
[![R7](https://img.shields.io/badge/R7-0.4.2-087f72)](https://github.com/qocfick-dotcom/skydive-fieldlink/releases/tag/v0.4.2)
[![License MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

**站在设备旁提问，在工程电脑上核实，把结论和证据带回手机。**

一台设备停在某一步，现场人员关心的是“哪个条件还没满足”。工程师可能需要打开项目树、追踪程序块、对照传感器记录，再把结果解释给现场同事。FieldLink 把这几步接到同一个项目对话里，保留每一步的核对结果和接管入口。

**[下载 R7 Windows x64 发布包](https://github.com/qocfick-dotcom/skydive-fieldlink/releases/tag/v0.4.2)**　·　[手机接入与首次测试](fieldlink/README.md)　·　[工作站安装](docs/setup.md)　·　[测试记录](docs/validation.md)　·　[安全和隐私](SECURITY.md)

## 先看一个现场问题

> “刚刚光电亮了一下，程序收到信号了吗？”

用随仓库提供的虚构记录就能试。需要 Python 3.11 或以上版本，离线运行，无需连接控制器。

```powershell
python -X utf8 skills/plc-commissioning/scripts/io_edges.py examples/events.jsonl --point I10.2 --active 1
```

样例中有一次 **200 毫秒**的有效脉冲，另有一段采样缺口。看到脉冲能说明记录中出现过该信号。要判断顺控有没有接受它，还需核对当时的步序、联锁和扫描时序。缺口内的状态保持未知。

## R7 可以帮谁做什么

| 使用者 | 可以这样问 | 能拿到什么 | 必要条件 |
| --- | --- | --- | --- |
| 电工、装配与调试人员 | 哪个到位信号变化了，保持了多久？ | 边沿、持续时间、坏质量和记录缺口 | 已有采样记录或只读数据源 |
| PLC 工程师 | 打开指定功能块，找到这个变量的写入位置 | 项目树路径、活动块、交叉引用和落点核对 | 支持的 Windows 工程软件与已核实的工程 |
| 值班工程师 | 发一张报警页截图，再说一下主要报警 | 截图、采集时间和分类摘要。断线时说明原因 | [适配过的本机 HMI](fieldlink/README.md#hmi-接入条件) |
| 维护人员 | 根据我发的照片和交班单整理待查项 | 图片分析、文档摘要和需要继续核实的问题 | 已绑定的 QQ 私聊、获准处理的资料 |
| 自动化开发者 | 接着昨天的对话改解析脚本，跑完测试回结果 | 电脑面板显示进度，QQ 收摘要、详情和指定文件 | 本机 Codex、选定工作区和本班授权 |

## 哪些能力可以一起用

- **手机对话**　R7 将绑定用户的 QQ 私聊接入本机 Codex 原生对话。可以新建、选择已有对话、查进度和停止任务。桌面仍持有写入锁时，核对已完成的轮次后再创建手机分支。
- **图片与资料**　文字、语音条、照片、UTF-8 文本和简单 Office 文档各有处理路径。截图优先采用最终答复里唯一、有效且属于本次任务的图片。文字回执和图片回执分开记录。
- **工程电脑**　集成 R6 的 43 个 MCP 工具，支持[窗口导航与人工接管](docs/takeover.md)、[工位诊断](docs/station.md)和 [Skydive 只读协作](docs/skydive.md)。R7 在桥接层另提供博途状态检查。程序监视要核实在线状态及开关回读，单纯打开块不会报告监视成功。
- **现场通话**　[FieldCall](docs/fieldcall.md) 是独立可选组件，支持手机浏览器双向语音、相机预览、工位查询和[对接 Codex](docs/fieldcall-codex.md)。QQ 语音条与实时通话分别配置。
- **工程数据与变更**　通过另行安装并授权的工程 MCP 获取工程信息、在线状态和诊断。已支持的专项请求使用一次性确认，厂商工具的预演、审批与结果回读仍然有效。

```mermaid
flowchart LR
    Phone["绑定 QQ 私聊"] --> Desk["FieldLink 工作站面板"]
    Desk --> Chat["所选项目的 Codex 对话"]
    Chat --> Nav["Freefall · 窗口与导航"]
    Chat --> Tools["工程 MCP · 工程数据与诊断"]
    Desk --> View["可选 · 本机只读 HMI"]
    Nav --> Check["回读与核验"]
    Tools --> Check
    View --> Check
    Check --> Reply["结论、图片、未完成项"]
    Reply --> Phone
```

## 从哪里开始

| 目标 | 入口 |
| --- | --- |
| 先复现信号分析，或识别新增同型号设备 | [离线示例](examples) · [调试技能](skills/plc-commissioning/SKILL.md) |
| 把工作站接入 MCP 宿主 | [Windows 安装与源码构建](docs/setup.md) |
| 用 QQ 接续开发并回传结果 | [R7 配置、指令与测试](fieldlink/README.md) |
| 用手机浏览器做语音和视频协作 | [局域网](docs/fieldcall-codex.md) · [移动网络](docs/fieldcall-mobile.md) · [可选实时语音](docs/fieldcall-live.md) |

## 适用边界与开发目标

当前面向 **Windows x64 工程工作站上的有人值守调试**。优先验证博途操作，软件版本、语言、缩放、窗口布局和现场接口会影响可用性。发布包不含客户工程、现场地址、机器人密钥、工程软件授权、控制器驱动配置或语音模型。HMI 快捷截图需要按项目接入，无法直接覆盖任意品牌触摸屏。

“停止”只中止软件任务。设备是否停稳、下载是否生效、机构是否动作，都需要独立证据。遇到人工接管、明确拒绝或结果未明时，请先核对现场与记录。详见[操作边界](SECURITY.md)。

下一步将让不同项目更容易接入只读报警页，让照片和语音问题能关联到可核实的工程点位，让交接班时能分清已验证、待复核和未执行的工作。欢迎提交[脱敏后的复现步骤](https://github.com/qocfick-dotcom/skydive-fieldlink/issues/new/choose)。

原仓库名为 Freefall Industrial。本项目基于 [Freefall](https://github.com/walidboulanouar/freefall) 独立开发，保留上游 MIT 许可和贡献者署名。[上游与修改记录](docs/upstream.md)

**English** · Skydive FieldLink connects an operator’s QQ chat to a Windows engineering workstation and a project-bound Codex conversation. It combines verified TIA Portal navigation, I/O trace analysis and optional read-only HMI screenshots. Site integrations and credentials stay local.
