# Freefall 实时通话

用 iPhone 通过 4G 或 5G 扫码，直接说话、连续追问，回答途中可以插话。电脑上的 [Qwen Audio Agent](https://github.com/QwenAudio/qwen-audio-agent) 负责实时会话，Freefall 提供当前工位的只读工程资料与采样。它使用独立会话，不继承 Codex 聊天历史。原有本机问答和转写问答仍可单独使用。

## 首次使用

1. Windows x64 先按[现场通话安装说明](fieldcall.md#第一次安装)装好独立 Python 环境。准备 npm 和系统 OpenSSH 客户端。仓库根目录执行以下命令。安装器从锁文件安装 Node 和网关到 `local/fieldcall/qwen`，无需更换系统 Node。
2. 打开通话台，核对顶部工程名。按[百炼密钥说明](https://help.aliyun.com/zh/model-studio/get-api-key)取得对应地域的 API Key。填写业务空间 ID 选用 Omni 3.8 Flash，留空选用 3.5 Plus。模型权限、地域及计费以[实时音视频服务](https://help.aliyun.com/zh/model-studio/realtime)为准。
3. 点击 **启用实时语音并生成 5G 码**。iPhone 用系统相机扫码，在 Safari 勾选千问通话同意框，点 **仅语音**。初次接通需要启动网关和验证密钥。听到提示音，看到“实时语音已接通”再讲话。
4. 先说“查复位按钮”，它回答时插话“只报地址”。再说“查这个点在哪段程序里使用”。需要看现场时点“开相机”，镜头对准线号后说“读一下线号”。手机页面保持前台。仅语音不开相机。
5. 挂断后，本次网关退出。若不再使用，在电脑端点 **结束服务**。关闭网页不会结束电脑服务。

```powershell
.\scripts\install_field_voice.ps1
$py = (Resolve-Path 'local/fieldcall/venv/Scripts/python.exe').Path
& $py -I -B -X utf8 scripts/fieldcall.py --open --voice-setup --project 'D:/Training/03_tia/Line_OP12/Line_OP12.ap20'
```

将示例路径替换为目标工程，也可省略路径让启动器识别当前工程。`--voice-setup` 默认只在回环地址监听，生成跨网码前不会开启公网入口。已有服务时复用现有通话台。要切换工程，先在通话台结束旧服务。

## 现场数据与权限

- 语音模型通过 `read_station` 查当前值、近期变化、报警和步骤，通过 `trace_io` 查工程点表、程序引用和图纸。较长的查询由本机 ACP 助手在后台执行，通话继续。播放回执来自手机 Web Audio。打断播报会清除待播放片段，后台只读查询可以继续。
- 默认读取本机 HMI 数据源。使用 `--source superplc` 可接收现有 Freefall MCP 的 `freefall_field_report` 推送的匹配工位的 SuperPLC 订阅批次。未连接、采样过期或点表有差异时，以工程资料为限，不把离线数据当实测。没有自动创建 TIA 或 PLC 连接、写值、下载或控制设备的接口。
- 密钥由电脑端接收，通过进程环境交给网关，网页、二维码、会话索引和工程均不保存该密钥。挂断后密钥留在本次电脑服务内，方便重新扫码。清除密钥或结束服务可移除它。网关的运行状态在临时目录中，正常退出清理。
- 手机明确选择后，百炼会收到语音、文字、工位标识、相关查询结果及开启相机时的抽帧。视频按网络条件稀疏取帧，送往模型最多每秒一帧。确认现场允许使用外部模型及[第三方中继](fieldcall-mobile.md)再使用。手机勾选前不会启动千问通话。
- 电脑端的“已配置”只表示已接收密钥。若连接失败，查看手机警告与通话台记录，核对地域、密钥、空间及额度。回退到本机问答后，挂断、更新配置、重新扫码。若无声音，轻点手机屏幕恢复音频，检查通话台收到的语音秒数。

## 离线验收

测试需要系统 Edge 和 Playwright。使用隔离的模拟工位、模拟麦克风与相机、回环 HTTPS 入口及模拟百炼端点。真实运行手机页面、通话服务、Node 网关、MCP 和 ACP，核验多轮语音、打断、后台任务回传、模拟订阅和挂断。此测试不验证公网延迟、iOS 音频策略或云端语义质量。

```powershell
uv pip install --python $py playwright==1.66.0
& $py -I -B -X utf8 scripts/smoke_field_voice.py
```
