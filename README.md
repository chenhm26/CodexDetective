# Codex 侦探姬 · Codex Detective

[下载最新版本](https://github.com/chenhm26/CodexDetective/releases/latest) · [数据与联网说明](PRIVACY.md) · [从源码构建](BUILD.md) · [报告问题](https://github.com/chenhm26/CodexDetective/issues)

同时跑着几个 Codex 任务时，用悬浮窗看哪条还在输出、哪条已经结束，以及这周还剩多少额度。点进主窗口，能按项目查看用量，或核对某一批请求与回包中的模型名。

Codex Detective is an unofficial desktop monitor for Codex sessions. It shows live output speed, task status and usage across paired devices. It is independent of OpenAI.

**30 秒演示**　查看单个任务的速度曲线，再用悬浮窗切换任务。画面使用模拟会话。

![从「全部会话」切到「跟随选中」，沿曲线查看每批的输出速度，在悬浮窗中换任务后返回主窗口。](docs/product/session-demo.gif)

## 选择下载文件

[0.2.31 更新说明与校验文件](https://github.com/chenhm26/CodexDetective/releases/tag/v0.2.31) · Windows 上点放大镜或仪表盘的左箭头，主窗口会回到前台。主窗口和悬浮窗的置顶设置相互独立。

| 平台 | 在发布页中选择 | 打开方式 |
| --- | --- | --- |
| Windows x64 安装版 | [CodexDetective-Setup-x64.exe](https://github.com/chenhm26/CodexDetective/releases/latest/download/CodexDetective-Setup-x64.exe) | 运行安装向导，从开始菜单打开 |
| Windows x64 免安装版 | [CodexDetective-Windows-x64.zip](https://github.com/chenhm26/CodexDetective/releases/latest/download/CodexDetective-Windows-x64.zip) | 全部解压，保留 `_internal` 文件夹，打开 `CodexDetective.exe` |
| Mac（Apple 芯片） | [CodexDetective-0.2.31-macOS-arm64.dmg](https://github.com/chenhm26/CodexDetective/releases/download/v0.2.31/CodexDetective-0.2.31-macOS-arm64.dmg) | 将应用拖入「应用程序」，推出磁盘映像后打开 |
| Linux amd64 | [CodexDetective-0.2.31-Linux-amd64.deb](https://github.com/chenhm26/CodexDetective/releases/download/v0.2.31/CodexDetective-0.2.31-Linux-amd64.deb) | 适用于 Debian 12、Ubuntu 24.04 的 x86_64 图形桌面，安装后在应用菜单打开 |

Windows 需要 Windows 10 1809 或更高版本、.NET Framework 4.8 和 WebView2 运行时。Windows 版未签名，可对照同一版本的 `SHA256SUMS.txt` 检查下载内容。请勿将用过的免安装目录转发给别人，其中可能包含设备同步记录。

Mac 需要 Apple 芯片和 macOS 14.4 或更高版本。DMG 内的应用采用本地临时签名，未使用 Developer ID 签名，也未通过 Apple 公证。系统可能提示无法验证开发者。可对照磁盘映像旁的 `.dmg.sha256` 文件检查下载内容。

### 安装 Linux 版

将 DEB 和同名的 `.deb.sha256` 放在一起，在该目录中运行以下命令。第一条显示「成功」或 `OK` 后再安装。安装包未签名。

```sh
sha256sum -c CodexDetective-0.2.31-Linux-amd64.deb.sha256
sudo apt install ./CodexDetective-0.2.31-Linux-amd64.deb
```

用运行 Codex 的普通用户打开「Codex 侦探姬」，也可运行 `codex-detective`。默认读取 `~/.codex`，自定义目录时请在设有相同 `CODEX_HOME` 的终端启动。窗口置顶取决于桌面环境。关闭窗口或按 Ctrl-Q 退出。卸载可运行 `sudo apt remove codex-detective`，个人历史和偏好会保留。

## 第一次使用

1. 在 Codex 中运行一个任务，再打开侦探姬。主窗口显示最近 60 秒的平均输出速度。找不到刚结束的任务时，切换到「近 24 小时」。
2. 选中任务，点「跟随选中」，再点右上角的[悬浮窗](docs/product/ios-mini.png)按钮。切回「全部会话」可查看合计速度。Windows 上可右键点托盘图标彻底退出。
3. 打开「统计分析」按项目或模型查看用量。「订阅额度」展示本机读到的额度回报。按 API 价格换算的金额只供比较，实际费用以账单为准。

在支持单会话纪录的版本中，实时列表和跟随任务的悬浮窗都会显示该会话的最高速度。点「排行榜」或悬浮窗里的奖杯，可查看合计速度、单会话速度和同时可测会话数的历史最高值。在「单会话」中还可查看达成纪录时的模型，比较本机各模型的最高速度。选择「匿名参榜」后仅同步三项最高值和随机凭证，模型名称和逐条纪录留在本机。详见[会话排行榜](PRIVACY.md#会话排行榜)。

![主窗口使用模拟数据对照深色和浅色外观，显示速度、模型名和会话列表。](docs/product/ios-monitor.png)

**哪些数据会离开本机？** 桌面版会读取 Codex 本地日志，可能通过已启用且匹配的 SSH 连接读取配对设备的用量。它还会获取重置预告和检查软件更新。只有选择参与设备统计后，预告请求才会附带统计编号和系统类型。「多设备同步」另设开关，默认关闭。手动创建或加入同步组后，才会发送加密的额度和今日用量摘要。详见[数据与联网说明](PRIVACY.md)。

**模型名对不上时怎么查？** 日常测速无需开启回包采集。Linux 版可在「核对模型名」中导入已有回包，不自动重启 Codex。独立检测需要在启动环境的 PATH 中找到已安装的 Codex CLI，确认后会发送新请求。使用 Windows 或 Mac 时，先保存工作，点「核对模型名（可选）」，按指引重启 Codex，再查看新请求。模型别名、快照和路由都可能导致名称不同。只凭名称或速度无法确认底层模型。

## 在线更新

「偏好设置」中的「自动检查更新」默认开启。启动时检查一次，之后每小时检查一次，收起到 Windows 托盘也会检查。发现新版时，可右键点托盘图标，选「查看新版本」，或点仪表盘底部的「新版」或放大镜左侧的下载箭头。开启系统通知后，同一版本只弹窗提醒一次。

0.2.24 仅在启动时自动检查。要手动检查，打开「会话工具」点「检查更新」，选定文件和保存位置。下载校验通过后，退出侦探姬再手动安装。免安装版请解压到新目录。旧版本没有检查入口时，直接从[发布页](https://github.com/chenhm26/CodexDetective/releases)下载。

## 参与项目

提交问题时请附上版本号、操作系统、复现步骤和脱敏截图。请勿上传会话、账单、原始 ID、密钥或同步目录。安全问题请按[报告指南](SECURITY.md)私下反馈。

客户端代码采用 [MIT 许可](LICENSE)。角色、图标、图集与截图适用[单独的素材说明](ARTWORK.md)。本仓库只包含客户端，重置预告服务独立运行。
