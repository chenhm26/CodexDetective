# 从源码构建桌面版

先在仓库根目录安装 Node.js 24、npm 11 和 Go 1.26，再生成桌面界面。桌面版使用 Framework7 React 9.4.0。请保留锁文件和 `preview/public` 下的图集。

```sh
npm --prefix preview ci
npm --prefix preview run offline
npm --prefix preview test
go test ./capture/main.go ./capture/main_test.go
```

构建后可以直接打开 `preview/exports/白发龙娘-调速预览.html`，用示例会话查看界面。桌面程序会单独加载脚本和图集。

## Windows x64

使用 CPython 3.12 x64 和 PowerShell。制作安装版需要 Inno Setup 6.6 或更高版本，以支持跟随系统切换深浅色。编译器不在默认位置时，可通过环境变量 `ISCC` 指定可执行文件路径。

```powershell
python -m venv .tokki-build\venv
$py = ".\.tokki-build\venv\Scripts\python.exe"
& $py -m pip install -r windows\requirements.txt
go test ./windows/relaunch.go ./windows/relaunch_test.go
& $py -B -m unittest -q
& $py -B -m unittest -q preview.test_history preview.test_live preview.test_cycles preview.test_monthly preview.test_pricing
$version = & $py -c "from updates import VERSION; print(VERSION)"
& $py windows\build.py --setup --output "release\$version"
```

只需免安装包时省略 `--setup`。构建脚本会下载指定版本的 WebView2 SDK，制作安装版时还会获取向导语言文件，二者均按固定摘要校验。脚本运行无浏览器的 `--check-package` 自检，生成 ZIP、可选的安装程序和 `SHA256SUMS.txt`。请在空目录中构建新版本。

## macOS · Apple 芯片

在 Apple 芯片 Mac 上使用 Python 3.13，安装 Xcode 命令行工具。在已登录的图形会话中运行以下命令。

```sh
python3.13 -m venv .tokki-build/mac-venv
py=.tokki-build/mac-venv/bin/python
"$py" -m pip install -r macos/requirements.txt
"$py" -B -m unittest -q test_macos test_macos_build test_updates test_desktop_update
"$py" macos/build.py
```

磁盘映像和校验文件位于 `release/<版本号>/macOS/`。构建包含本地临时签名和模拟会话自检，不包含 Developer ID 签名或公证。

## Linux amd64

在 Debian 12 或 Ubuntu 24.04 的 x86_64 环境中使用系统 Python。先按本文开头的步骤生成桌面界面，保留 `preview/node_modules` 以收集第三方许可。安装构建与测试依赖后，以普通用户身份运行测试和构建脚本。

```sh
sudo apt update
sudo apt install python3 python3-cryptography python3-gi zstd gir1.2-gtk-3.0 gir1.2-webkit2-4.1 gir1.2-notify-0.7 ca-certificates pkexec desktop-file-utils xvfb xauth dbus-x11 fonts-wqy-microhei
/usr/bin/python3 -B -m unittest -q test_linux test_linux_build test_updates test_desktop_update test_tokki test_desktop_actions test_ssh_sync preview.test_history
dbus-run-session -- xvfb-run -a -s "-screen 0 1440x1000x24" /usr/bin/python3 -B linux/build.py
```

脚本调用 `dpkg-deb` 制作安装包，核对版本、架构和依赖，再从包中解出文件，验证桌面入口、`--check-package` 和 `--check`。这两项自检使用临时模拟会话。已有图形桌面时可直接运行 `/usr/bin/python3 -B linux/build.py`。

成品与 SHA-256 文件保存在 `release/<版本号>/linux/`。安装验收请使用一次性测试环境。按[安装说明](README.md#安装-linux-版)安装后，从应用菜单或终端打开，检查悬浮窗和明细。退出后用 `sudo apt install --reinstall ./文件名.deb` 覆盖安装，核对偏好和历史，再用 `sudo apt remove codex-detective` 卸载。程序文件应已移除，个人数据应保留。

## 更新来源

默认地址为 [chenhm26/CodexDetective 的最新正式版](https://api.github.com/repos/chenhm26/CodexDetective/releases/latest)。客户端读取 [GitHub Release](https://docs.github.com/en/rest/releases/releases#get-the-latest-release) 中的版本标签、文件名、大小和 [SHA-256 摘要](https://docs.github.com/en/rest/releases/assets#get-a-release-asset)。下载后校验并暂存。用户确认重启时再核对文件。Windows 的临时助手等本实例退出后静默运行安装程序或替换免安装版文件。Mac 在原位置交换应用。Linux 通过系统授权调用安装在系统目录中的校验程序，用 APT 升级。校验值与安装包来自同一发布渠道，不能代替发布者的代码签名。

独立发行衍生版本前，请更换 `updates.py` 的 `REPOSITORY`、测试样例、应用标识与[品牌素材](ARTWORK.md)。使用 `v主版本.次版本.修订号` 标签。在同一条正式发布记录中上传对应平台的原始文件，避免重命名。草稿和预发布版不会触发升级。
