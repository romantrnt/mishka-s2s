[English](README.md) | [Русский](README.ru.md) | [**简体中文**](README.zh-CN.md)

<img align="right" width="96" height="96" src="docs/readme/mascot.png" alt="">

<div align="center">


# MISHKA

<img src="docs/images/showcase/partners.png" width="490" alt="Наше Здоровье × ARCHIDIGITAL">

**为儿童诊所设计的语音电话。**

[![Expo: Phone](https://img.shields.io/badge/Expo-Phone-007D79?style=flat-square&logo=githubpages&logoColor=white)](https://romantrnt.github.io/mishka-s2s/docs/expo/) [![Expo: Operator](https://img.shields.io/badge/Expo-Operator-365B82?style=flat-square&logo=githubpages&logoColor=white)](https://romantrnt.github.io/mishka-s2s/docs/expo/operator.html) [![Python: 3.12](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)](https://github.com/romantrnt/mishka-s2s/blob/mishka/requirements.txt)

</div>

孩子拿起听筒或按键开始。MISHKA 用俄语打招呼，并提供聊天、游戏和故事。七个带灯光的按键也可用于导航。工作人员可以在独立的面板上查看设备状态和会话。

网页展示的是展览版本的界面，不连实体设备。实体原型在 MedTravelExpo 2026 展出。

[试用电话](https://romantrnt.github.io/mishka-s2s/docs/expo/) · [打开操作员面板](https://romantrnt.github.io/mishka-s2s/docs/expo/operator.html) · [展览源码](https://github.com/romantrnt/mishka-s2s/tree/mishka-expo) · [MedTravelExpo 2026，展位 11B045](https://www.zdravo-expo.ru/common/img/uploaded/exhibitions/zdravookhraneniye/doc_2026/guide_rnz26.pdf#page=24)

README 的三种语言仅用于文档，电话仍说俄语。

## 功能

- **聊天与游戏：** 询问、选择活动，用语音或按键回答。
- **故事：** 播放录制的故事，也可按孩子提出的主题生成故事。
- **会话：** 支持访客模式或使用已有档案调整内容。
- **操作员：** 查看会话表现和设备状态；设备设置在电话面板内。

[交互指南](docs/product-guide.md) · [操作员面板](docs/operator-console.md) · [会话日志](docs/session-journal.md)

**拿起 → 听 → 说话或按键。** 游戏会开始交互、接受语音或按键回答，并用灯光指出当前控件。明确的请求可从引导活动切换到另一模式。访客不需要档案；识别到档案后可调整问候和活动。

## 工作流程

`听筒麦克风 → Whisper → 场景与对话模型 → 俄语语音合成 → 听筒扬声器`

Python 程序管理场景状态。对话模型生成回复，设备层处理听筒、按键与灯光。网页面板使用 HTTP 和 WebSocket。文档中的本地配置使用 Whisper large-v3-turbo、Ollama 与 Shtorm VoxCPM2-RU。

[架构](docs/architecture.md) · [语音流程](docs/experimental-voice.md) · [设备接口](docs/remote-device-contract.md)

```text
麦克风 → Whisper → 会话路由 → 对话或场景
                                  ↓
听筒 ← 播放 ← 录制提示或合成回复
听筒开关 + 键盘 → 会话路由 → 灯光控制器
电话 + 操作员控制台 ← HTTP / WebSocket → 运行时
```

录制提示和合成回复共用会话播放路径。Whisper 提供转录，由会话判断其在当前场景中的含义；语言模型不直接驱动硬件。

## 启动设备

准备 Python 3.12、兼容的 PyTorch 与 GPU 驱动、本地模型及 `.env` 后执行 `./start.sh`。见[部署指南](docs/OPERATIONS.md)与[环境模板](.env.example)。`mishka` 是主分支；[`mishka-expo`](https://github.com/romantrnt/mishka-s2s/tree/mishka-expo) 保存展览版本的源码。

电话控制台路径为 `/console`，操作员控制台为 `/console/operator`。`/ready` 只报告软件状态；声音、听筒、灯光和 RFID 应在实体设备检查。`mishka` 同时是 GitHub Pages 源分支。

## 界面预览

<table>
<tr>
<td width="50%"><a href="https://romantrnt.github.io/mishka-s2s/docs/expo/"><img width="480" src="docs/images/showcase/phone.webp" alt="电话面板"></a></td>
<td width="50%"><a href="https://romantrnt.github.io/mishka-s2s/docs/expo/operator.html"><img width="480" src="docs/images/showcase/operator.webp" alt="操作员面板"></a></td>
</tr>
<tr>
<td><a href="https://romantrnt.github.io/mishka-s2s/docs/expo/"><strong>电话面板</strong></a></td>
<td><a href="https://romantrnt.github.io/mishka-s2s/docs/expo/operator.html"><strong>操作员面板</strong></a></td>
</tr>
</table>
