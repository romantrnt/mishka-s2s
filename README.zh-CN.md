# MISHKA

[Русский](README.md) · [English](README.en.md) · [简体中文](README.zh-CN.md)

<img src="docs/images/showcase/cover.webp" width="1280" alt="MISHKA 电话模型，按键亮起。Nashe Zdorovye × ARCHIDIGITAL">

**为儿童诊所设计的语音电话.** MISHKA 以俄语与孩子聊天，也可以玩游戏、听故事。工作人员使用单独的管理面板。展览原型在 MedTravelExpo 2026 展出。

<table><tr>
<td width="33%"><a href="https://romantrnt.github.io/mishka-s2s/docs/expo/"><img src="docs/images/showcase/phone.webp" width="480" alt="电话面板"></a></td>
<td width="33%"><a href="https://romantrnt.github.io/mishka-s2s/docs/expo/operator.html"><img src="docs/images/showcase/operator.webp" width="480" alt="管理面板"></a></td>
<td width="33%"><a href="https://romantrnt.github.io/mishka-s2s/docs/phone/"><img src="docs/images/showcase/model.webp" width="480" alt="3D 模型"></a></td>
</tr><tr>
<td align="center"><a href="https://romantrnt.github.io/mishka-s2s/docs/expo/">电话面板</a></td>
<td align="center"><a href="https://romantrnt.github.io/mishka-s2s/docs/expo/operator.html">管理面板</a></td>
<td align="center"><a href="https://romantrnt.github.io/mishka-s2s/docs/phone/">3D 模型</a></td>
</tr></table>

[文档](docs/product-guide.md) · [Architecture](docs/architecture.md)

## 功能

- 聊天和“说一说或问一问”，支持语音导航和返回菜单。
- 摘机时提供五种语音或灯光游戏，挂机时提供另一组无声游戏。
- 播放经过目录校验的故事录音。
- 每次使用提供五个预先编写的故事情节，也可以根据孩子提出的主题生成故事。
- “我的一天”：提供已有的信息、日期和天气，不编造缺失的信息。
- 支持访客使用，也可接收外部 Max 客户端提供的 JSON 资料进行个性化处理。

[电话使用指南](docs/product-guide.md)介绍按钮、暂停、退出和错误恢复，正文为俄语。没有麦克风也可以通过按钮完成普通导航；自由聊天和词语游戏需要语音输入。

## 不安装语音模型也能查看外观

静态演示使用同一个 Three.js 电话外壳，可以拿起听筒、按按钮、切换灯光和调整视角。演示界面为俄语，不连接音频、ASR 或 LLM。在仓库根目录运行：

```bash
python3 -m http.server 4173 --bind 127.0.0.1
```

然后打开[本地模型](http://127.0.0.1:4173/docs/phone/)。

## 启动

已完成配置的设备：

```bash
cd ~/mishka
./start.sh
```

需要 Python 3.12、独立的 `.venv`、与 GPU 匹配的 `torch==2.8.0` / `torchaudio==2.8.0`、[requirements.txt](requirements.txt) 中的依赖、本地模型，以及配置好的私有 `.env`。新检出的代码可按以下步骤建立环境：

```bash
python3.12 -m venv .venv
# 先安装与 GPU 匹配的 torch/torchaudio。
.venv/bin/python -m pip install -r requirements.txt
cp .env.example .env
chmod 600 .env
```

启动前需配置操作员令牌、模型路径和实际设备参数。[模板](.env.example)不能直接覆盖运行中设备的配置。当前语音链路使用 Shtorm VoxCPM2-RU、C21 `continuation_only` 配方、Whisper `large-v3-turbo` 和 Ollama `qwen3:14b`，RVC 关闭。输入、模型输出和上下文操作均须经过验证。环境、硬件和恢复说明见 [OPERATIONS](docs/OPERATIONS.md)，语音配置见 [experimental-voice](docs/experimental-voice.md)。

端口来自 `.env`，模板默认值为 `8000`。`/console` 是电话界面，`/console/operator` 是操作员控制台；控制操作需要身份验证。`/ready` 表示软件已就绪，不代表听筒音质通过验证。启动器只允许一个实例，并且不会修改 ALSA mixer。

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
