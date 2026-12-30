<div align="center">

<img src="docs/images/banner.png" alt="点声 DotVoice：用翻页笔说话，文字直接打进光标处" width="100%">

<p>
<a href="https://github.com/Francis-Zxp/DotVoice/releases/latest"><img src="docs/images/btn-download.png" height="46" alt="下载 Windows 版"></a>&nbsp;&nbsp;<a href="#开始使用"><img src="docs/images/btn-start.png" height="46" alt="开始使用"></a>
</p>

**简体中文** · [English](#english) · [版本历史](docs/版本历史.md)

[![最新版本](https://img.shields.io/github/v/release/Francis-Zxp/DotVoice?color=5b4ff0&label=release&style=flat-square)](https://github.com/Francis-Zxp/DotVoice/releases/latest)
[![Windows 10 / 11](https://img.shields.io/badge/Windows-10%20%2F%2011-3478c8?labelColor=454550&style=flat-square)](#需要什么)
[![GPL-3.0](https://img.shields.io/badge/license-GPL--3.0-39856b?labelColor=454550&style=flat-square)](LICENSE)
[![设备：BS-OH085 · PV60 · Tidepool](https://img.shields.io/badge/%E8%AE%BE%E5%A4%87-BS--OH085%20%C2%B7%20PV60%20%C2%B7%20Tidepool-5b4ff0?labelColor=454550&style=flat-square)](#支持的设备)
[![语音引擎：豆包语音 · 阿里云百炼 · OpenLess · 热键桥接](https://img.shields.io/badge/%E8%AF%AD%E9%9F%B3-%E8%B1%86%E5%8C%85%20%C2%B7%20%E7%99%BE%E7%82%BC%20%C2%B7%20OpenLess%20%C2%B7%20%E7%83%AD%E9%94%AE%E6%A1%A5%E6%8E%A5-3d2fc7?labelColor=454550&style=flat-square)](#语音引擎与配置向导)

</div>

讲到一半想记下一句话，还得放下翻页笔，回到键盘前。点声 DotVoice 用翻页笔自带的麦克风收音，把你说的话写进 Windows 上当前的编辑框，也能把整段话存成笔记。

**最新 0.14.16**：笔记中断时保留已经出现的文字，OpenLess 启动慢时不再晚几秒出字，页面崩溃和升级失败后能自己恢复。外观、按键和设置都不变 · [更新说明](docs/releases/RELEASE_0.14.16.md) · [验收记录](docs/VALIDATION.md)

> [!NOTE]
> **已完成的硬件验证：BS-OH085 电量实读与长短按转写；0.14.6 中用户确认 BS-OH085 和 PV60 均可向管理员窗口输入文字，Tidepool 暂停和恢复收音正常。各版本自动检查、实测结果与待验收事项见 [实测记录](docs/VALIDATION.md)。**
>
> 0.14.14 至 0.14.16 未重新实测长短按、管理员窗口输入和实体显示器热插拔。

## 功能一览

<table>
<tr>
<td width="50%" valign="top">
<a href="design/screenshots/0.11.6/home-light.png"><img src="docs/images/thumbs/home-light.jpg" width="100%" alt="浅色首页的启用语音按钮"></a><br>
<strong>把话写到光标处</strong><br>
启用语音后，按笔上的录音键说话，识别完成后文字就出现在光标处。
</td>
<td width="50%" valign="top">
<a href="design/screenshots/0.11.6/home-dark.png"><img src="docs/images/thumbs/home-dark.jpg" width="100%" alt="深色首页的输入到光标、留作笔记和演示模式"></a><br>
<strong>用笔切换模式</strong><br>
长按 BS-OH085 的翻译键 ⑦，在输入、笔记和演示之间切换，短按可记闪念笔记。
</td>
</tr>
<tr>
<td width="50%" valign="top">
<a href="design/screenshots/0.11.6/capsule-note.png"><img src="docs/images/thumbs/capsule-note.jpg" width="100%" alt="已保存的示例便签，右下角可复制或打开"></a><br>
<strong>边说边看便签</strong><br>
引擎支持实时转写时，胶囊会显示你正在说的话，说完可固定便签、复制或打开笔记。
</td>
<td width="50%" valign="top">
<a href="design/screenshots/0.11.6/settings-capsule.png"><img src="docs/images/thumbs/settings-capsule.jpg" width="100%" alt="胶囊的屏幕选择和九宫格位置设置"></a><br>
<strong>多屏显示胶囊</strong><br>
选主屏、指定屏幕或所有屏幕，用九宫格定位，再拖到不挡内容的地方。
</td>
</tr>
<tr>
<td width="50%" valign="top">
<strong>演示工具和飞鼠</strong><br>
BS-OH085 可在演示时开数码激光、放大或画标注，平时用飞鼠点击、拖动和滚动。
</td>
<td width="50%" valign="top">
<strong>电量与续航</strong><br>
除了 BS-OH085 的电量和上报时间，还能看到满电后录了多久、其中约有多久在说话。
</td>
</tr>
<tr>
<td width="50%" valign="top">
<strong>兼容管理员窗口</strong><br>
需要向管理员窗口输入文字、点击或滚动时，可在设置中启用管理员组件。
</td>
<td width="50%" valign="top">
<strong>控制 Tidepool</strong><br>
在设备页查看连接状态、暂停或恢复收音，也可以取消当前录音。
</td>
</tr>
</table>

<sub>截图来自 0.11.6 版，点击可看正常大小的 Windows 原生窗口。隔离演示保留实际的暂停和未连接状态，便签为示例，未使用个人笔记或调用真实语音服务。</sub>

## 支持的设备

| 设备 | 怎么用 | 验证情况 |
| --- | --- | --- |
| BS-OH085 | 按住 ⑥ 说话，松开结束。也可短按开始，再按结束。 | 电量实读、长短按转写已验证。0.14.6 实测管理员窗口输入及左右键。 |
| PV60 | 用语音键单击切换，长按是飞鼠。 | 0.11.10 实测拾音和转写，0.14.6 实测管理员窗口输入。电量为估算值。 |
| Tidepool OS | 原接收器把语音交给 OpenLess，在点声里控制收音。 | 0.14.6 实测暂停和恢复收音。USB 屏幕指令的效果需看实机确认。 |

## 需要什么

- **Windows 10 / 11（x64）** 和 WebView2 运行时。
- **翻页笔用户**需要一支受支持的笔、对应的 USB 接收器和一种[语音引擎](#语音引擎与配置向导)。
- **Tidepool 用户**沿用原接收器和 OpenLess。要在点声里控制收音，接收器需支持[本机控制接口](integrations/tidepool/README.md)。

## 开始使用

1. **准备语音引擎。** 推荐豆包语音（火山引擎 API Key），也可用阿里云百炼、已开启“远程输入”的本机 OpenLess，或闪电说等听写软件。首次安装可跟着[配置向导](#语音引擎与配置向导)设置。
2. **下载并安装。** 在[最新正式版](https://github.com/Francis-Zxp/DotVoice/releases/latest)下载 `DotVoice-<版本>-windows-x64.zip`，完整解压，双击 `Install.cmd`，从桌面“点声 DotVoice”打开。便携使用可直接运行 `DotVoice/DotVoice.exe`。
3. **接上翻页笔。** 插入接收器，打开笔的电源开关。
4. **核对设备。** 在“设备”页确认 BS-OH085 或 PV60 已连接。要取消旧版首选型号，先暂停语音再点“改为自动”。PV60 从 [0.12.0](docs/releases/RELEASE_0.12.0.md) 起只保留“单击切换”。
5. **放好光标。** 到“语音”页点“启用语音”，等到就绪，选择“输入”，把光标放进目标编辑框。
6. **说一句。** BS-OH085 按住 ⑥ 说话、松开结束，或短按开始、再次短按结束。PV60 按语音键开始，听到提示音再说话，说完再按一次。
7. **等文字出现。** 保持目标编辑框的焦点，等文字输入完成再开始下一段。用豆包或百炼时，文字只输入到结束录音时所在的窗口，中途换了窗口会改为复制到剪贴板。

程序不自动发送、不注入回车、不重复粘贴结果。飞鼠移动、翻页由系统继续处理（点击与抓起见下方“按键”），激光照常。没有刷固件、更换驱动或恢复原厂翻译/聚光灯。

第一次可以先在配置向导里“试一句”，再到不会直接发送消息的编辑框核对输入位置和回车次数。OpenLess 或其他听写软件自行输入时，按相应软件的设置处理。

## 语音引擎与配置向导

首次安装后，向导会带你检查设备、选引擎、试说一句，最后给出按键速查。升级时不自动弹出，原有 OpenLess 配置保持不变。要重新设置，打开“设置 → 通用 → 配置向导”。

- **豆包语音（推荐）和阿里云百炼** 支持点声直连、实时转写和可选的文字润色。
- **OpenLess** 使用本机的“远程输入”，沿用它的识别服务、润色风格和词典。
- **热键桥接（实验）** 适用于其他听写软件。点声代按快捷键，对方软件收音并输入文字。此方式不能记点声笔记，也不适用于管理员窗口。

<details>
<summary><strong>配置向导的四步与引擎切换</strong></summary>

1. **设备。** 检查接收器。用 BS-OH085 时，对着笔说话看麦克风电平，再按 ⑥ 确认。用 PV60 时，按语音键确认，这支笔只在启用语音并开始录音时开麦，可到第三步试说。
2. **语音引擎。** 可当场填写豆包语音的密钥并测试，或选百炼、已安装的 OpenLess、检测到的听写软件，也可跳过此步。
3. **试一句。** 按住 ⑥ 说一句再松开，PV60 用语音键开始和结束。结果只显示在向导里，不会输入其他窗口或存成笔记。热键桥接时，先点向导内的试说输入框，让对方软件把文字填在这里。
4. **完成。** 查看按键速查。向导在前台时，每段录音都是试说，关闭后恢复正常。

在“设置 → 语音 → 语音引擎”可以点“重新运行配置向导”。四张卡片里标有“正在使用”的是当前引擎。点卡片只打开设置，点“使用…”才切换。录音或识别中会提示等本段结束。空闲时切换会先暂停语音，换好后自动启用。

</details>

<details>
<summary><strong>密钥、地域、润色和热键设置</strong></summary>

**豆包语音。** 开通火山引擎大模型流式语音识别，使用新版控制台的 API Key，或旧版控制台的 App ID 和 Access Token。资源 ID 要和已开通的流式语音识别模型 2.0 一致，小时版用 `volc.seedasr.sauc.duration`（默认），并发版用 `volc.seedasr.sauc.concurrent`。“高级”可切换接口，默认 `bigmodel_async` 优化版。按设置页的说明，松开后约半秒定稿，文字由点声直接输入光标处。

**阿里云百炼。** 选 Fun-ASR 实时识别（默认）或 Paraformer v2。地域可选北京（默认）或新加坡，两地的 API Key 不通用，Paraformer 只在北京提供。请在对应百炼控制台的“API Key”页面创建密钥。

**可选润色。** 豆包与百炼共用设置。“原文”最快，跳过大模型。“轻度润色”去口头禅、补标点，尽量保留原意。也可自定义提示词，接入 OpenAI 兼容接口，Base URL 通常以 `/v1` 结尾，公网必须用 HTTPS。润色失败时点声会提示并输入识别原文。

**OpenLess。** 设置页显示安装、运行和远程输入状态。点声只读配对码等连接信息，不修改 OpenLess 文件。“原文”仍使用 OpenLess 选择的识别服务，只跳过润色。点声不会切换到本机识别。

**热键桥接。** 可选闪电说、Typeless、豆包输入法、微信语音输入或 Windows 语音输入等，检测到的软件排在前面。按 ⑥ 后稍等半拍再说。点声看不到对方输入的文字，完成后显示“已交给…”。要记笔记时，按提示改用豆包、百炼或 OpenLess。

- 快捷键可以录制或手动输入。含 Win 的组合请手动输入，例如 `Ctrl+Win`。闪电说和微信的默认组合都是 `Ctrl+Win`，同时运行会冲突。
- 按麦克风提示中的实际名称，在对方软件里选择笔的麦克风。如果软件只用系统默认麦克风，按提示检查 Windows 的默认输入设备。

**测试连接。** 只有点“测试连接”才会发送对应的短静音或测试文字，结果显示在按钮旁。第一次填写的 Key 会自动保存，更换已有的 Key 要点“保存”。

</details>

## 更新

从 0.11.5 起，点声在启动时自动检查正式发行版，运行中每 6 小时检查一次。也可在“设置 → 通用”手动检查和下载。网络不通时可能收不到即时提醒。

0.11.4 及更早版本需先手动安装本版一次。下载后解压完整 ZIP，从托盘退出点声并运行 `Install.cmd`。点声不会自动中断录音或执行安装器，原有设置、笔记和使用记录会保留。

[全部版本](https://github.com/Francis-Zxp/DotVoice/releases) · [版本历史](docs/版本历史.md) · [问题反馈](https://github.com/Francis-Zxp/DotVoice/issues)

> [!WARNING]
> “兼容管理员权限窗口”默认关闭。启用或更新管理员组件需要确认 Windows 管理员提示。文件清单和 SHA-256 不能证明发布者身份，普通安装目录若已遭篡改，确认后恶意文件也可能进入管理员副本。请核实安装包来源后再确认。

## 数据与隐私

- **录音。** 默认不保存音频。启用语音后，点声会采集麦克风声音并缓冲句首。关闭主窗口会留在托盘，暂停或退出才会释放麦克风。
- **识别与润色。** 选豆包或百炼时，录音实时发给对应云服务。启用大模型润色还会把识别原文发给你配置的接口。OpenLess 和其他听写软件按各自设置处理音频和历史。
- **文字。** 普通输入的最近结果留在内存，笔记模式将原文、整理稿和笔记信息保存在本机。打开调试录音后，本机会额外保存最近 3 段音频及识别结果，超过 24 小时自动清理。
- **连接和密钥。** API Key 由 Windows 数据保护（DPAPI）在本机加密。OpenLess 的远程输入会在局域网监听，使用 6 位配对码保护，点声只连接本机。

<details>
<summary><strong>按键（BS-OH085）</strong></summary>

| 按键 | 操作 |
| --- | --- |
| ⑥ 录音 | 按住说话、松开结束，或短按开始、再短按结束。 |
| ⑦ 翻译 | 长按在输入、笔记、演示之间循环。短按记闪念笔记，第一次开始，第二次保存。 |
| ⑤ 飞鼠 | 按住移动光标。输入和笔记模式下，单击是左键，双击就是双击，第一下立即生效。演示时按住使用激光等工具，双击换工具，单击无动作。 |
| ③④ 短按 | 所有模式下都翻页，刚用过飞鼠也一样。 |
| ③ 长按 | 在输入和笔记模式下按住左键“抓起”。按住 ⑤ 移动即可框选或拖动，再短按或长按 ③ 放下。演示时开始放映。 |
| ④ 长按 | 在输入和笔记模式下点右键。演示模式和 PowerPoint / WPS 放映时保留黑屏功能。 |
| 按住 ⑤ 加音量 + / − | 上下滚动，按一下约 9 行，按住超过半秒连续滚动。演示用放大镜时改为放大或缩小。 |
| ⑧ 标注 | 按住相当于 Ctrl，配合单击 ⑤ 多选。演示时按住画标注，短按撤销。 |
| ② 激光 | 演示时按一下让数码激光常亮，再按一下关闭。 |

- 抓起前无需先用飞鼠。点声会拦下笔同时发出的 Shift+F5、Win 和 Enter，20 秒不用飞鼠会自动放下。长按 ④ 默认即可用（实测键码 `6D`），无需录制。普通窗口里会拦下同时发出的 PowerPoint 黑屏键 B，避免打出 b。
- 笔一次只上报一个键码，同时按两个键不可靠。唯一的组合是按住 ⑤ 再按音量键，没有“刚用过飞鼠”的隐藏时间窗口。笔的音量键直接发送键码 `78` / `79`，不经过键盘。电脑键盘音量键不受影响，单独按笔的音量键也保留原功能。
- 开启“放映时保持原样”后，PowerPoint / WPS 全屏放映时不点击、不抓起、不弹右键菜单、不滚动，放大镜调倍数除外。
- 在“设置 → 飞鼠与演示 → 飞鼠”可以重新录制飞鼠按键或恢复默认。录音量键时可先按住 ⑤，⑤ 本身不会录进去。

</details>

<details>
<summary><strong>Tidepool OS</strong></summary>

- **接收和控制。** “设备”页显示接收器、链路和语音状态。接入统一控制后可恢复收音、暂停收音、取消本段，在 USB 连接时还可唤醒屏幕或让屏幕休眠。点声不代你开始录音，不另外打开串口、UDP 端口或音频转发连接。
- **和翻页笔一起用。** “随拿随用”默认开启，启用另一设备时不会相互暂停。关闭后才在切换时交接设备。暂停收音会取消当前会话，同时阻止新的 USB 和 Wi-Fi 会话。
- **屏幕和电量。** 屏幕指令仅在 USB 已连接时即时执行，有超时，断线后不会留到重连再发。固件缺少与指令对应的状态确认，接收器收到指令后仍需看屏幕核对。电量、充电状态和更新时间来自固件或接收器，没有电量数据时显示“未上报”。
- **旧接收器。** 缺少控制 API 时按钮禁用并提示更新，见[接收器升级候选和说明](integrations/tidepool/README.md)。进程在运行不能证明设备在线，点声不会用旧日志判断在线。退出点声不会结束原接收器。

</details>

<details>
<summary><strong>电量与续航</strong></summary>

**电量从哪里来。** BS-OH085 的电量是接收器 HID 输入报告的第 4 个字节，已核实原厂字段。收到报告就更新百分比和时间，暂停时也可更新。没有新报告就显示上一次的读数。[最初核对 BS-OH085 电量协议](design/BATTERY-PROTOCOL.md)时还没有 PV60 实机。后来有了 [PV60 实测记录](design/PV60.md)，这支笔的电量显示为估算值，不能套用 BS-OH085 的字段。

**怎样算一轮。** BS-OH085 首次上报 100% 时自动开始记录，降至 10% 时完成观察，再次充到 100% 会保留上一轮。10% 是软件的观察终点，固件的低电量报警值尚未验证。

**录音和说话时长。** 使用 OpenLess 时，按实际传给它的 PCM 样本数统计录音时长，包括停顿。说话时长由本机 WebRTC VAD 估计，噪声会影响结果，无法逐字对齐。续航记录只存电量和时长等数字，默认不存音频，调试录音见“数据、异常与升级”。旧版没有采样统计的录音不会倒算。

**两支笔分开记。** BS-OH085 和 PV60 各记一本账（`runtime/usage.json`、`runtime/usage-pv60.json`）。录音记在录音的那支笔名下，充电周期跟着开始时的那个接收器。0.14.12 之前两支笔的录音可能混在同一本里，分不开，保留原样。

点声退出后的使用和激光、飞鼠的耗电无法完整观测。记录跨了几天不能说明还可用几天，也不能用 300 mAh 直接换算天数。Tidepool 的使用时间不计入翻页笔统计。

</details>

<details>
<summary><strong>界面与效率</strong></summary>

- **主窗口。** 深色和浅色首页布局相同，可集中查看设备与识别状态。切换模式时提示音不同，可在“设置 → 声音与胶囊”试听并调节音量。
- **细声线。** 点声参考 Oil UI「应声」在文字上方画单线的节奏，独立实现了细声线。聆听时线条由真实音量驱动，识别时显示等待状态，结果文字和细线逐步呈现。线条不表示音高、声纹身份或逐词时间戳。四态预览使用模拟数据，不接麦克风。
- **实时文字。** 豆包和百炼提供流式结果。OpenLess 有实时文字时由它转发，否则录音中只显示声线与计时，结束后显示定稿。0.11.6 已移除本机识别旁路、预览模型和“原文极速落字”，点声不再读取或加载 SenseVoice。OpenLess 自用的模型仍由它的设置决定。
- **绘制。** 待机时没有动画循环，活动绘制上限为 30 fps，隐藏、最小化或减少动态时停绘。主窗口收进托盘 10 秒后整个停止绘制并归还一部分内存，再打开时先画好当前内容再出现。
- **麦克风。** 启用语音后持续采集所选麦克风，保留句首缓冲。选用 OpenLess 时只在录音期间传给它。暂停时释放电脑麦克风，并停止 PV60 保活。点声会向 PV60 发送关麦指令，无法据此保证笔的耗电降为零。

<a href="design/screenshots/0.11.6/settings-feedback.png"><img src="docs/images/thumbs/settings-feedback.jpg" width="440" alt="0.11.6 版声音与胶囊设置中的音量和提示音试听按钮"></a>

</details>

<details>
<summary><strong>胶囊与多屏</strong></summary>

在“设置 → 声音与胶囊”选择主屏、指定屏幕或所有屏幕，再用九宫格选屏内位置。每块屏幕都可单独拖动调整，点“恢复预设位置”清除手动位置。

指定屏幕断开时，胶囊临时回到主屏，接回后恢复。选择所有屏幕时，胶囊随显示器增减。各屏共享同一段转写，固定、收起同步，不会重复输入或保存。

</details>

<details>
<summary><strong>数据、异常与升级</strong></summary>

**录音和文字**

点声默认不保存录音。普通输入不会自动存成笔记，窗口最近结果保留在内存中。笔记模式把原文、整理稿和笔记信息保存在本机。OpenLess 的识别服务和历史由 OpenLess 管理。

轻声识别不准时，可在“设置 → 语音 → 语音识别”开启“保存最近 3 段录音用于调试”（默认关闭）。之后每段录音会在 `runtime\diagnostics` 留下三个文件。

| 文件 | 内容 |
| --- | --- |
| `时间-raw.wav` | 翻页笔麦克风采集的原始声音 |
| `时间-sent.wav` | 经过气声处理后实际发给语音引擎的声音 |
| `时间.json` | 气声处理的电平、底噪、增益与判定，以及引擎、模式和识别结果 |

调试文件只在本机，点声不会上传这些文件。只保留最近 3 段，启动时、每小时以及每次新录音时清理超过 24 小时的文件。要取出文件，请先点开关旁的“打开文件夹”。关闭调试录音会删除已保存的调试录音，之后不再保存。

**密钥和本机连接**

- API Key 用 DPAPI 加密保存在 `runtime/secrets.json`，只有本机当前 Windows 用户能解开。界面只显示掩码和末几位，完整密钥不会写入 `prefs.json`、`status.json`、日志或界面数据。
- 点声从 `%APPDATA%\com.openless.app\remote-input-pin.txt` 读取配对码，不输出配对码。OpenLess 2.0.5 起从它的数据库 `openless.sqlite3` 只读读取远程输入端口和词典，更早的版本读 `preferences.json`，端口缺失时用 `8443`。每次重连都重读端口与配对码，只通过 WSS 连接本机回环地址 `127.0.0.1`。
- 保持启用时，连接失败每 5 秒重试。协议版本不兼容会明确报错，未来版本仍可能需要适配。Tidepool 控制凭据不进入页面或发布包。

**安装、升级和卸载**

- 安装位置为 `%LOCALAPPDATA%\Programs\DotVoice`。安装器会登记 Windows“已安装的应用”，创建桌面和开始菜单快捷方式。默认不开机自启。
- 安装版的统计和偏好独立存放在 `%LOCALAPPDATA%\DotVoice\runtime`，便携版放在与 EXE 同级的 `runtime`。升级成功后删除旧版本自己的文件，你放进去的其他文件留在旁边的 `DotVoice-backup-…` 文件夹里；升级失败时恢复原来的版本。卸载保留用户记录，只删除清单中的程序文件。
- [0.14.16](docs/releases/RELEASE_0.14.16.md) 修复笔记中断丢字、OpenLess 启动慢时文字迟到、页面崩溃后一直空白、升级失败时旧版本恢复不了等问题，并删掉不再使用的代码。
- [0.14.15](docs/releases/RELEASE_0.14.15.md) 修复启动后顶部胶囊可能一直不出现的问题。
- [0.14.14](docs/releases/RELEASE_0.14.14.md) 保留原有界面和设备交互，减轻空闲时的负担，修复刚插上的翻页笔被当成两支、非中文系统装不上的问题。它包含没有单独发布的 [0.14.11](docs/releases/RELEASE_0.14.11.md) 至 [0.14.13](docs/releases/RELEASE_0.14.13.md)，其中有开机启动、输入窗口、笔记和 OpenLess 2.0.5 适配等修复。

**兼容管理员权限窗口（默认关闭）**

以管理员权限运行的窗口（例如 Androws.exe 中的红果短剧）可能受 Windows UIPI 限制，拦截普通程序模拟的点击、滚动、文字输入和热键。遇到这类前台窗口时，点声仍尝试输入，每个窗口提示一次。点声云端引擎没能输入的文字会保留在本次结果中并复制到剪贴板，可按 Ctrl+V 粘贴。

1. 在“设置 → 通用”开启，确认一次 Windows 管理员提示（UAC）。点声按安装清单将文件复制到受保护的 `%ProgramFiles%\DotVoice`，逐项校验 SHA-256，并登记计划任务“DotVoice (管理员)”。
2. 该任务只针对当前用户，登录时以最高权限在后台启动管理员代理（`--hidden --elevated-task`）。它会等 Windows 桌面出现再打开界面，过程记在 `%ProgramFiles%\DotVoice\Temp\agent.log`。这是点声唯一的开机启动项。由快捷方式打开的界面使用普通权限，通过代理连接管理员核心，详见[管理员模式说明](docs/releases/RELEASE_0.14.4.md)。
3. 旧版任务首次启动会提示加固。每次升级后按提示确认一次 UAC 更新管理员组件。暂不更新时保留旧副本，组件版本不匹配时界面可用普通核心继续工作。清单和哈希无法验证发布者，请留意上方的更新警告。
4. 关闭功能或卸载时，一次管理员操作会同时删除计划任务和受保护副本。

**托盘和运行状态**

- 关闭主窗口会留在托盘，保持当前的启用或暂停状态。再次启动快捷方式或双击托盘可恢复窗口。右键托盘可以启用、暂停或彻底退出。退出释放麦克风，不结束 OpenLess 或 Tidepool 接收器。托盘异常时关闭窗口会直接退出并提示。
- 界面始终配合文字。绿色表示连接就绪，靛蓝声波表示录音，灰色表示暂停或未插入（启用后没插接收器时显示“等待插入翻页笔”，插上几秒后自动接通），琥珀色配图标表示需要留意，红色只表示出错。设备绿点仅表示接收器存在，不能证明笔已唤醒。
- 托盘图标绿为就绪、灰为暂停、红为出错、白为未运行。运行中的任务栏按钮与托盘同步。窗口隐藏到托盘后，固定的快捷方式无法持续显示任务栏叠加标记。

**掉线和排查**

- 翻页笔掉线时取消并清空本段，恢复后等新操作，不重放旧音频。豆包或百炼识别中途断线时，笔记保存已识别的部分，输入模式把它复制到剪贴板，不输入半句话。忙时按键不补录。普通输入单段最长 10 分钟，笔记最长 30 分钟，识别等待上限为 2 分钟。OpenLess 已插入的文字不会被撤销。HID 关闭失败时禁止创建第二个会话。
- 启动异常记录在 `%LOCALAPPDATA%\DotVoice\startup-error.log`。0.3.0 的 ZIP 漏打 Python.NET 运行时依赖，解压后无法启动。0.4.0 修复后改用最终 ZIP 解压自检验收，请使用新版入口。
- 0.5 修复充电后语音键失效的问题。旧代码把电量 `0x4c` 写死在按键报文里，充满变成 `0x64` 后报告被丢弃。OpenLess 2.0.0-Beta.4 本机认证已验证。
- 旧版使用说明提到在“设置 → 安全测试框”核对输入位置和 Return 次数，备用手动开始会留出三秒切换光标，不能代替笔的拾音开关。当前版本请用配置向导试说。人工语音验收等本人准备好后再开始。

</details>

<details>
<summary><strong>开发与发布</strong></summary>

从 0.7 起，点声将界面和核心分成两个进程。`shell/` 是 Tauri 2 外壳，负责 React + Motion 界面、托盘、单实例、全局快捷键和灵动胶囊窗口。`core_main.py` 与 `bridge/` 是 Python 核心，负责 HID、麦克风、OpenLess、笔记和续航。普通模式下外壳通过 stdin/stdout 上的 JSON 行协议启动并控制核心，不开端口。外壳退出时核心读到 EOF，自行释放麦克风与 HID。

**构建和测试**需要 Windows 10/11 x64、Python 3.12、Node 24、pnpm、Rust（MSVC）和 WebView2。在仓库根目录执行以下命令。

```powershell
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements-build.txt
.venv/Scripts/python.exe -m unittest discover -s tests -v
pnpm --dir shell install
pnpm --dir shell test
pnpm --dir shell typecheck
pnpm --dir shell build
pnpm --dir shell qa
pnpm --dir shell tauri dev          # 开发时外壳直接运行 .venv 中的 core_main.py
.\build.ps1
$version = (Get-Content -Raw shell/package.json | ConvertFrom-Json).version
& ".\dist\$version\DotVoice\DotVoice.exe" --smoke
.venv/Scripts/python.exe tools/package_release.py
```

- **打包。** `build.ps1` 使用 `pnpm tauri build` 生成发布用的 `DotVoice.exe`。单独运行 `cargo build --release` 无法嵌入页面，窗口会空白。`dist/<版本>/DotVoice/` 中的 EXE 和整个 `core/`（含 `core/_internal`）须一起保留，便携版无需本机预览模型。旧版示例目录为 `dist/0.11.6/DotVoice/`。
- **原生自检。** `--smoke` 不打开麦克风或 HID，检查核心握手、胶囊不抢焦点与可点穿、托盘、关闭留在后台、二次启动恢复与退出。结果写入 `runtime/smoke/runtime/ui-smoke.json`，截图与临时数据放在 `%TEMP%\dotvoice-smoke-<pid>`，默认运行结束即删除。
- **界面和实机。** `pnpm --dir shell qa` 在浏览器中模拟核心，检查各页和胶囊状态。截图默认在 `design/qa-0.13`（旧示例为 `design/qa-0.8`）。实机按键探测可用 `.venv/Scripts/python.exe tools/probe_keys.py --audio`，只读，麦克风只记录音量数字。旧 pywebview 外壳的备份名为 `backups/dotvoice-0.6-before-tauri-*.zip`。
- **负担测量。** `.venv/Scripts/python.exe tools/measure_load.py` 只读统计点声各进程每秒被唤醒的次数、CPU、内存和显存。
- **识别后端。** `bridge/backend.py` 将设备与识别后端分开。除 `OpenLessBackend` 外，`bridge/engines/` 提供豆包和百炼流式识别（`cloud.py`、`volc.py`、`dashscope.py`、`stream.py`）、OpenAI 兼容润色（`llm.py`）和热键桥接（`hotkey.py`）。密钥存取在 `bridge/secrets.py`。核心按偏好的 `engine` 段构建后端，空闲时切换。
- **协议和许可。** PV60 协议来自 Remote Bridge Hub，点声改进了接口过滤、握手确认、生命周期、取消和按键隔离，见 [PV60 第三方说明](THIRD_PARTY_PV60.md)。集成代码按 [GPL-3.0](LICENSE) 提供，二进制随附源码、构建方式与许可，依赖保留各自许可。
- **旧包处理。** 旧版本构建、安装包与源码快照已清理，只保留当前版本。`build.ps1` 在构建后把 `dist` 中其他版本送进回收站，`package_release.py` 也只保留当前版本的发布包。发版流程见[发布指南](docs/RELEASING.md)。
- **按键协议。** 0.5.1 补齐 BS-OH085 短按结束报告。短按 `74` 开始、`75` 结束，对应原厂 `resolveKey` 的 Start Record / Stop Record 分支。长按 `76` 开始、`77` 结束。短按开关状态由固件决定，软件不再自行反转 `74`。

</details>

<a id="english"></a>

<details>
<summary>English</summary>

DotVoice turns speech from a presentation remote’s built-in microphone into text at the cursor on Windows. In note mode, you can save a thought locally without typing it into the active window.

**Requirements.** Use Windows 10 or 11 (x64), WebView2, a BS-OH085 or PV60 with its USB receiver, and a speech engine. Choose Doubao Speech, Alibaba Cloud Bailian, or OpenLess with Remote Input enabled. The experimental hotkey bridge lets another dictation app handle input and cannot save DotVoice notes. Tidepool OS uses its own receiver and OpenLess.

**Installation.** Download the Windows x64 ZIP from the [latest release](https://github.com/Francis-Zxp/DotVoice/releases/latest), extract it in full and run `Install.cmd`. For portable use, run `DotVoice/DotVoice.exe` from the extracted folder. Follow the setup wizard, enable voice input and place the cursor in a text field. Hold ⑥ on the BS-OH085 and release to finish, or tap to start and tap again to stop. On the PV60, use the voice key in tap-to-toggle mode.

**Privacy.** DotVoice does not save audio by default. Notes stay on this computer. Doubao and Bailian receive live audio when selected. Optional text polishing sends the transcript to the configured service. OpenLess and other dictation apps use their own settings. Windows DPAPI protects locally stored API keys. If enabled, local diagnostic recording keeps the last three clips and clears files older than 24 hours.

</details>
