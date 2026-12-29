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

使用 CPython 3.12 x64 和 PowerShell。制作安装版需要 Inno Setup 6。编译器不在默认位置时，可通过环境变量 `ISCC` 指定可执行文件路径。

```powershell
python -m venv .tokki-build\venv
$py = ".\.tokki-build\venv\Scripts\python.exe"
& $py -m pip install -r windows\requirements.txt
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
"$py" -B -m unittest -q test_macos test_macos_build test_updates
"$py" macos/build.py
```

磁盘映像和校验文件位于 `release/<版本号>/macOS/`。构建包含本地临时签名和模拟会话自检，不包含 Developer ID 签名或公证。

## 更新来源

默认地址为 [chenhm26/CodexDetective 的最新正式版](https://api.github.com/repos/chenhm26/CodexDetective/releases/latest)。客户端读取 [GitHub Release](https://docs.github.com/en/rest/releases/releases#get-the-latest-release) 中的版本标签、文件名、大小和 [SHA-256 摘要](https://docs.github.com/en/rest/releases/assets#get-a-release-asset)。下载到临时文件并校验通过后，才写入用户选定的位置。校验值与安装包来自同一发布渠道，不能代替发布者的代码签名。

独立发行衍生版本前，请更换 `updates.py` 的 `REPOSITORY`、测试样例、应用标识与[品牌素材](ARTWORK.md)。使用 `v主版本.次版本.修订号` 标签。在同一条正式发布记录中上传对应平台的原始文件，避免重命名。草稿和预发布版不会触发升级。
