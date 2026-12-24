# MISHKA

[Русский](README.md) · [English](README.en.md) · [简体中文](README.zh-CN.md)

MISHKA 是一款带有七个按钮、灯光和俄语语音的儿童电话。孩子可以聊天、玩游戏、听录音故事，也可以选择新的故事。成人通过独立的网页控制台管理设备。内容和交互会考虑孩子的年龄。文档提供三种语言；电话的语音和内容仍为俄语。

![MISHKA 电话交互模型](docs/images/phone-demo-desktop.png)

[打开电话模型](https://romantrnt.github.io/mishka-s2s/docs/phone/) ·
[手机版视图](docs/images/phone-demo-mobile.png) ·
[模型源码](docs/phone/) ·
[架构](docs/architecture.md) ·
[在 GitDiagram 中打开仓库](https://gitdiagram.com/romantrnt/mishka-s2s)

模型展示设备外形和操作方式，不连接正在运行的实体设备，也不能验证真实麦克风、RFID 或灯光。

## 功能

- 聊天和“说一说或问一问”，支持语音导航和返回菜单。
- 摘机时提供五种语音或灯光游戏，挂机时提供另一组无声游戏。
- 播放经过目录校验的故事录音。
- 每次使用提供五个预先编写的故事情节。自定义主题需单独验证后才能启用。
- “我的一天”：提供已有的信息、日期和天气，不编造缺失的信息。
- 支持访客使用，也可接收外部 Max 客户端提供的 JSON 资料进行个性化处理。

[电话使用指南](docs/product-guide.md)介绍按钮、暂停、退出和错误恢复，正文为俄语。没有麦克风也可以通过按钮完成普通导航；自由聊天和词语游戏需要语音输入。

## 不安装语音模型也能查看外观

静态演示使用同一个 Three.js 电话外壳，可以拿起听筒、按按钮、切换灯光和调整视角。演示界面为俄语，不连接音频、ASR 或 LLM。在仓库根目录运行：

```bash
python3 -m http.server 4173 --bind 127.0.0.1
```

然后打开[本地模型](http://127.0.0.1:4173/docs/phone/)。

## 当前工作站
当前工作分支和安装目录均为 `mishka-clinical`。已验证的 AG 版本已迁入；此前 Clinical 版本保留在提交历史和备份中。运行不依赖归档 AG 目录。在已配置的 Windows 工作站上，服务器由计划任务 **MISHKA-Clinical-Boot** 启动，与操作面板分开运行。[核对运行版本](docs/OPERATIONS.md#clinical-workstation)。[服务器终端：语音、USB 和 GPU](docs/server-desk.md)。

## 早期 mishka-clinical 版本

历史[第二阶段候选版本](docs/clinical-product-ru.md)基于 `c4587ba`，更新了访客自我介绍、话题、求助优先级、静音故事菜单及两个面板的状态显示。[语音对比工具](docs/clinical-voice-quality.md)沿用 VoxCPM RU / C21。[Clinical 验证矩阵与操作说明](docs/clinical-baseline-ru.md)及[十一组测试](tests/clinical-baseline.txt)使用模拟硬件和服务，覆盖访客与刷卡进入、语音、按键、灯光、游戏、故事及求助流程。

早期记录的安装版本为 `742507a`，时间为莫斯科时间 2026 年 12 月 19 日 03:39。当前电话运行的版本需单独核实。验收前需要核对运行进程、实测设备并由操作员观察控制台。自编故事菜单中的第 6 项仍需单独授权。

## 启动

`mishka-clinical` 分支请先阅读 [Clinical 操作指南](docs/clinical-baseline-ru.md)。在已配置的设备上先检查配置。以下命令不会启动服务。由一个 Windows 计划任务负责启动。

```bash
cd ~/mishka-clinical
.venv/bin/python deploy/clinical/boot.py plan
```

需要 Python 3.12、独立的 `.venv`、与 GPU 匹配的 `torch==2.8.0` / `torchaudio==2.8.0`、[requirements.txt](requirements.txt) 中的依赖、本地模型，以及配置好的私有 `.env`。新检出的代码可按以下步骤建立环境：

```bash
python3.12 -m venv .venv
# 先安装与 GPU 匹配的 torch/torchaudio。
.venv/bin/python -m pip install -r requirements.txt
cp -n .env.example .env
chmod 600 .env
```

启动前需配置操作员令牌、模型路径和实际设备参数。[模板](.env.example)不能直接覆盖运行中设备的配置。当前语音链路使用 Shtorm VoxCPM2-RU、C21 `continuation_only` 配方、Whisper `large-v3-turbo` 和 Ollama `qwen3:14b`，RVC 关闭。输入、模型输出和上下文操作均须经过验证。环境、硬件和恢复说明见 [OPERATIONS](docs/OPERATIONS.md)，语音配置见 [experimental-voice](docs/experimental-voice.md)。

通用模板使用端口 `8000` 和配置 `production_candidate`。Clinical 需要现场专用配置和端口 `18025`。保留已安装的 `.env`，并核实运行进程实际监听的地址。

`/console` 是电话界面，`/console/operator` 是操作员控制台。控制操作需要身份验证。`/ready` 表示软件已就绪，不代表听筒音质通过验证。启动器只允许一个实例，并且不会修改 ALSA mixer。

## 文档与检查

[使用指南（俄语）](docs/product-guide.md) · [代码架构](docs/architecture.md) ·
[语音导航](docs/voice-navigation.md) ·
[操作员设置](docs/operator-runtime-settings.md) ·
[外部 JSON 资料](docs/MAX_JSON_RUNTIME_RU.md) ·
[录音目录](docs/recorded-audio.md) · [网页电话](docs/remote-phone-ui.md)

根据修改的场景选择测试：

```bash
.venv/bin/python -m pytest -q tests/test_personal_story_terminal_fence.py
.venv/bin/python scripts/validate_audio_catalog.py
```

本地 Mermaid 源码位于 [docs/architecture.mmd](docs/architecture.mmd)。GitDiagram 是另一种通过外部服务为公开仓库生成概览的方式；提供链接并不表示该服务已经生成了最新架构图。

密钥、模型权重、UID 和访客数据不提交到 Git。不保存访客原始录音（`NO_VOICE_RECORDING=true`）；可单独启用的私有文本日志见 [session-journal](docs/session-journal.md)。

原生软件流程测试不能代替孩子手持电话的实际体验。儿童语音识别、听筒声音、RFID 和真实灯光仍需单独进行实体设备验收。声学链路仍可能把设备自身的声音识别为输入；`AEC.ready` 只表示时间轴同步，不表示回声已消除。MISHKA 不作诊断，也不向成人发送消息；本地求助功能会提示孩子找身边的成人。
