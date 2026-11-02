# PV60 协议适配来源

`bridge/pv60.py` 的协议常量与动态 challenge 算法适配自 **Remote Bridge Hub**：

- 作者/仓库维护者：`xxb26553663-star`
- https://github.com/xxb26553663-star/remote-bridge-hub
- 固定提交：`8a93f321ac71a602300c6cd77f7256fa4b63068e`
- 来源文件：`source/bridges/hanvon/voice_typing_hid.py`
- 许可证：GNU GPL version 3，随包全文 `licenses/remote-bridge-hub-GPL-3.0.txt`
- DotVoice 改动：严格接口白名单、必须确认握手、单线程生命周期、故障关闭、仅语音键按下/松开回调、不注入键盘事件、麦克风只在录音时打开（不再握手开麦与周期刷新）；2026-10-25 起另有诊断记录（`bridge/pv60_trace.py`）、与上游一致的按键帧匹配、写入返回值 ≥ 报文长度视为成功、中文错误与冲突程序提示（`bridge/pv60_conflicts.py`）。

协议事实另参考 **hanwang-pv60-pen-hack** 的协议笔记：

- 仓库：`gxsj/hanwang-pv60-pen-hack`（本地只读笔记于 2026-10-25 取得，未固定提交）
- 许可证：GNU GPL version 3
- 采用的事实：语音键长按键码 `0x0D`（飞鼠）、电压 / 拿起放下 / 低电事件与原厂换算公式、固件长按宏、原厂 penAI（`pen.exe`，DosMono）同样占用 MI_05、`setAudioEnable(false)` 的关麦帧、开麦后 1 秒内每 300 ms 补发两次、保活读的应答由笔回复（带会话 ID、状态 11）。只采用这些事实，未复制其代码。

对应的适配源码与测试随 DotVoice 源码包提供。未使用该项目 `2655 AI` 名称、Logo、品牌资产、广告或安装器；品牌资产不在其代码 GPL 授权范围内。

hidapi 是运行时依赖，另保留其自身许可证。本适配不包含原厂闭源 DLL，不下载或安装虚拟声卡驱动。
