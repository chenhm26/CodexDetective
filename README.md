# Codex 侦探姬 · Codex Detective

[下载最新正式版](https://github.com/chenhm26/CodexDetective/releases/latest) · [安装与升级](#安装与升级) · [数据与联网](PRIVACY.md) · [从源码构建](BUILD.md) · [English](#english)

**三个 Codex 任务一起跑，哪条还在输出？** 在一个窗口里看每条会话的速度。选中正在等的那条，再把它缩成悬浮窗，继续写代码。

Track parallel Codex tasks, follow one session or keep its speed in a mini window while you work.

![Linux 桌面实录。从三个合成任务切换到单条会话，查看本机周期纪录，再浏览仪表盘、放大镜、云朵、状态条和圆形仪表五种悬浮窗。](docs/product/session-demo.gif)

**30 秒实录** · Linux 0.3.1 候选版，使用合成会话与虚拟桌面。画面中的数字只用于演示。公开下载以[发布页](https://github.com/chenhm26/CodexDetective/releases)列出的版本为准。

## 从三条会话到一个小窗

1. **看谁还在输出。** 用运行 Codex 的同一系统用户打开侦探姬。「实时监控」显示近 60 秒的平均输出速度，单位是每秒输出的 token 数。点一行，再点「跟随选中」，仪表就会跟着这条任务走。刚结束的任务可以在「近 24 小时」里找。
2. **看本周最高速度。** 打开「排行榜」，点「历史总榜」切换日、周、月、季、年或上一期。可以分别看合计速度、单会话速度和同时可测会话数。本机纪录从新版实际观测时开始，旧总榜的最高值不会补进本期。
3. **把读数留在眼前。** 点右上角的悬浮窗按钮。把鼠标移到小窗上，点调色板切换风格。想看更多信息，选「仪表盘」。想少占空间，试试「状态条」。也可以换成「放大镜」「云朵」或「圆形仪表」。鼠标停留时可展开任务列表。

想看用量，打开「统计分析」，按项目或模型查看。速度来自日志中能识别的输出计数。日志不完整时，可核对提示和已读到的批次。计数缺失时，不能仅凭文本推算真实用量。API 金额是估算，实际费用请看服务商账单。

## 安装与升级

下表列出 0.3.1 的文件名。请在[0.3.1 正式发布页](https://github.com/chenhm26/CodexDetective/releases/tag/v0.3.1)下载对应文件和**同一版本**的校验清单。新版使用 Rust、React 和系统 WebView，安装后无需另装 Rust、Python 或 Node.js。

| 系统 | 选择的文件 | 如何打开 |
| --- | --- | --- |
| Windows x64 安装版 | `CodexDetective-Setup-x64.exe` | 运行安装向导，再从开始菜单打开 |
| Windows x64 便携版 | `CodexDetective-Windows-x64.zip` | 完整解压，保留 `_internal`，运行 `CodexDetective.exe` |
| Apple 芯片 Mac | `CodexDetective-0.3.1-macOS-arm64.dmg` | 将应用拖入「应用程序」，推出磁盘映像后打开 |
| Linux amd64 | `CodexDetective-0.3.1-Linux-amd64.deb` | 在有图形桌面的 Debian 系统安装后，从应用菜单打开 |

**Windows** 需要 Windows 10 1809 或更高版本和 WebView2 运行时。安装器与应用未签名。随附的 WebView2 加载器保留 Microsoft 原签名。两个下载文件共用 `SHA256SUMS.txt`。请勿转发用过的便携目录，其中可能有同步资料。

**Mac** 需要 Apple 芯片和 macOS 14.4 或更高版本。应用使用本地临时签名，未使用 Developer ID，也未经 Apple 公证。系统可能无法验证开发者。使用同名 `.dmg.sha256` 文件核对镜像。

**Linux** 需要 GTK 3、WebKitGTK 4.1 和 libcairo2 1.14 或更高版本。演示使用 Debian 12 的虚拟 X11 桌面。悬浮窗是否能透明和置顶取决于桌面环境。DEB 未签名，也不含自动采集回包的助手。可在「核对模型名」中导入已有回包。

将 DEB 与同名 `.deb.sha256` 放在一起。只在第一条命令校验通过后执行安装。

```sh
sha256sum -c CodexDetective-0.3.1-Linux-amd64.deb.sha256
sudo apt install ./CodexDetective-0.3.1-Linux-amd64.deb
```

SHA-256 可以检查文件是否与清单一致。遇到来源不明、校验失败或系统安全提示，请先停下核对来源。

**升级时**，先退出旧版侦探姬，Codex 可以继续运行。保留原系统用户、`CODEX_HOME`、历史目录和便携版的 `sync` 文件夹。旧版网页中保存的外观可能需要重新选择。从 0.2.34 起，开启自动检查后，侦探姬会在后台准备更新。点「确认重启」才会安装。Linux 可能请求管理员授权。

<details>
<summary>仍在用 0.2.35？查看旧版安装文件与校验方法</summary>

以下文件只适用于 0.2.35。使用[该版本的校验清单](https://github.com/chenhm26/CodexDetective/releases/tag/v0.2.35)，请勿与新版混用。

- Windows x64 可选[安装版](https://github.com/chenhm26/CodexDetective/releases/download/v0.2.35/CodexDetective-Setup-x64.exe)或[便携版](https://github.com/chenhm26/CodexDetective/releases/download/v0.2.35/CodexDetective-Windows-x64.zip)。旧版还需要 .NET Framework 4.8。
- [Apple 芯片 Mac 的磁盘映像](https://github.com/chenhm26/CodexDetective/releases/download/v0.2.35/CodexDetective-0.2.35-macOS-arm64.dmg) 使用临时签名。
- [Linux amd64 的 DEB](https://github.com/chenhm26/CodexDetective/releases/download/v0.2.35/CodexDetective-0.2.35-Linux-amd64.deb) 需要匹配的 `.deb.sha256`。在下载目录依次运行下列命令，第一条命令校验失败时，请勿安装。

```sh
sha256sum -c CodexDetective-0.2.35-Linux-amd64.deb.sha256
sudo apt install ./CodexDetective-0.2.35-Linux-amd64.deb
```

</details>

## 数据与分享

- **本机读取。** 会话与用量保存在本机。启用且通过主机验证的 Codex SSH 连接也可读取配对电脑的用量。更新、额度核对和重置预告会访问网络。多设备同步需另行开启。
- **模型与渠道。** 搜索「自定义」查看渠道依据。接口地址或模型名称只能提供线索，不能证明哪个模型实际作答。已识别的自定义渠道不参与订阅额度推算。
- **可选参榜。** 查看榜单会联网查询，不会自动分享成绩。周期以 UTC 零点划分，周一开始新的一周。在线周期榜依赖服务端支持。即使已经参加历史榜，分享周期和模型系列也需分别确认。加入周期榜会分享最近 7 个 UTC 日（含今天）和之后每天的日期及已授权的最高值，可能透露活跃日期。具体型号和别名留在本机。详见[会话排行榜](PRIVACY.md#会话排行榜)。

## English

**Which task is still producing output?** [Watch the 30-second recording](docs/product/session-demo.gif) from the 0.3.1 Linux candidate on a virtual X11 desktop. It uses synthetic sessions. The figures are illustrative. Codex Detective is an independent project with no affiliation to OpenAI.

1. Open the app under the same OS account as Codex. The dashboard shows average output tokens per second over the last 60 seconds. Select a row and choose **跟随选中** to follow that session.
2. Open **排行榜** and select **历史总榜** to switch to a day, week, month, quarter or year, including the previous period. Local records start when the new app observes activity. Online period rankings require server support.
3. Hover over the mini window to see the task list. Select the palette icon to change styles. The five styles are dashboard, magnifier, cloud, status bar and round gauge.

### Install or upgrade

[Get the latest published release](https://github.com/chenhm26/CodexDetective/releases/latest). The [file table above](#安装与升级) describes [version 0.3.1](https://github.com/chenhm26/CodexDetective/releases/tag/v0.3.1). The links in the expandable section are for 0.2.35 only. Match each download to the checksums from the same release. Checksums alone cannot identify the publisher.

- **Windows x64** needs Windows 10 1809 or later and WebView2. Run the installer or extract the full ZIP, including `_internal`. The installer and app are unsigned. The WebView2 loader retains Microsoft's signature.
- **Apple silicon** requires macOS 14.4 or later. Drag the app into Applications. It has an ad hoc signature, no Developer ID signature and no Apple notarization.
- **Linux amd64** needs a graphical desktop, GTK 3, WebKitGTK 4.1 and libcairo2 1.14 or later. Verify the unsigned DEB and install it with the commands above. Transparency and always-on-top behavior depend on the desktop. Linux supports importing existing replies and omits the automatic capture helper.

Quit the older monitor before upgrading. Keep Codex running under the same account and retain `CODEX_HOME`, local history and the portable `sync` folder. Confirm the monitor restart when an update is ready.

### Privacy

Usage comes from recorded output counters. Missing counts cannot be recovered from text alone. API costs are estimates. Updates, subscription checks and reset notices use the network. Verified, enabled SSH connections can supply usage from paired computers. Device sync and score sharing are opt-in. Opening rankings requests data. Sharing daily records and model families requires separate consent. Daily records may reveal activity dates and include the current UTC day and the preceding six days when you join. Weeks start on Monday UTC. [Data and network details](PRIVACY.md).

## 参与项目

[报告问题](https://github.com/chenhm26/CodexDetective/issues)时请附上版本、系统和复现步骤。截图请先脱敏，勿上传会话、密钥、账单或同步目录。安全问题请按[报告指南](SECURITY.md)私下反馈。

客户端代码采用 [MIT 许可](LICENSE)。角色、图标和演示素材请参阅[素材说明](ARTWORK.md)。本项目由社区独立开发，与 OpenAI 无隶属关系。
