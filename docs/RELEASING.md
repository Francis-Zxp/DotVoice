# 发布点声

客户端从 `https://api.github.com/repos/Francis-Zxp/DotVoice/releases/latest` 读取正式发行版。推送源码本身不会通知用户；发布完成且有对应 Windows 下载包后才会触发更新提醒。

1. 更新应用版本：Python Core、前端 package.json / mock、Tauri Cargo.toml / Cargo.lock 的 dotvoice 项、tauri.conf.json、build.ps1、package_release.py、安装器。不要替换依赖项的版本。把本版说明写到 `docs/releases/RELEASE_<版本>.md`，在 `build.ps1` 中更新复制来源，安装包内仍放在 `DotVoice/` 根目录。保留历版说明（`tools/package_release.py` 会自动收入全部说明）。
2. 安装锁定依赖后运行 `tools/collect_licenses.py`，检查第三方版本与原文清单。运行 Python、前端、Rust 和相关界面回归；构建后运行 `DotVoice.exe --smoke` 和 `node shell/tools/crash-check.mjs <DotVoice.exe>`（先后运行，两者共用自检的单实例标识）。真实设备验收与模拟测试分开记录。
3. 运行 `build.ps1` 和 `tools/package_release.py`。确认 Windows ZIP 内 `installed-files.json` 的所有 SHA-256，确认没有 runtime、笔记、密钥、调试录音或用户参考图片。
4. 推送代码并等待 GitHub Checks 通过。创建版本标签 `v<版本>`，先创建草稿 Release，上传以下三个完整资产，再取消草稿并设为 Latest：
   - `DotVoice-<版本>-windows-x64.zip`
   - `DotVoice-<版本>-source.zip`
   - `SHA256-<版本>.txt`
5. 匿名下载公开 Windows ZIP，对照本地 SHA-256；运行 `python tools/verify_update_channel.py --installed-version <上一版> --expected-version <本版>`，确认较旧版本能看到更新。

安装前从系统托盘退出点声。升级不会覆盖 `%LOCALAPPDATA%\DotVoice` 内的用户数据；安装前仍应保留可恢复的备份。不要把 GitHub Release 的校验和当作 Windows 发布者签名。

启用管理员兼容后，计划任务应指向 `%ProgramFiles%\DotVoice\DotVoice.exe`。管理员副本维护脚本在构建时嵌入原生程序，卸载器通过已安装的点声程序请求同一次管理员清理。普通安装器（包括 `-Silent`）不请求管理员权限，由运行中的点声在检测到严格更新的版本并验证普通安装清单后，提示一次管理员副本更新；拒绝后旧副本继续运行。原生验收需分别检查旧任务迁移、两侧发现更新、取消不重复提示、一次 UAC、校验/ACL 失败回滚、任务重启，以及关闭和卸载清理；自动化测试不得代替这些人工检查。

0.11.4 及更早客户端没有此更新机制，必须先手动升级一次。之后启动会检查，并在运行时每 6 小时轮询；网络不通时不保证即时收到提醒。客户端提供下载提示，不会静默安装或中断录音。

## 首页 README 的结构

- 首页只放产品简介、上手步骤和最新版本摘要，详细用法收进对应的折叠块。
- 每次发版更新首页“最新”一行，链接到 `docs/releases/RELEASE_<版本>.md`。在[版本历史](版本历史.md)顶部添加对应的 `releases/RELEASE_<版本>.md` 链接。
- 功能、按键或设置有变化时，同步修改相关折叠块的操作说明和限制，核对上手步骤及英文摘要。
