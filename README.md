# Spark · 火花助手

一款独立的 Windows 桌面工具，用于查看和筛选抖音好友的火花天数，并在确认名单和内容后通过本机 Chrome 发送消息。支持原生续火花表情和自定义文字。

**使用限制**　项目与抖音没有官方合作关系。[抖音社区自律公约](https://trust.douyin.com/article/15175?channel=safety&enter_from=channel_page)限制未经允许的自动化私信。[用户服务协议](https://www.douyin.com/draft/douyin_agreement/douyin_agreement_user.html?id=6773906068725565448)对自动化接入和信息处理有明确约定。仅在取得相应许可、账号及接收方授权的情况下使用相关功能。手动确认后仍由程序自动操作网页，账号可能受限。请勿用于骚扰、群发营销或代管他人账号。

![使用虚构联系人演示的好友列表](docs/preview.png)

[观看 21 秒动效演示](docs/demo.mp4) · [查看数据存储和清理说明](PRIVACY.md) · [第三方许可](THIRD_PARTY_NOTICES.md)

## 界面和行为

- 直接显示本地名单。只有点“刷新”才会同步好友。
- 支持搜索和“全部”“待续”“失败”筛选。全选、预览和本次发送只覆盖当前列表，隐藏好友保留勾选。
- 点击底部已选人数预览名单。发送前确认一次，逐个核对会话标识和昵称，跳过当天已记录成功的好友。
- 发送前遇到错误会先短暂重试，仍未提交的排到队尾再试一次。已经尝试提交但结果不明时不自动补发，请先核实聊天记录。界面上的成功依据网页反馈判断，不能证明对方已收到或已读。
- 任务进行时可点“停止”或关闭窗口。已发出的消息无法撤回。支持 Windows 的减少动画设置。

## 从源码运行

建议使用 Windows 10/11 x64 和 Python 3.12。正常使用需已安装 Google Chrome。以下命令在项目根目录的 PowerShell 中运行。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m spark_standalone.desktop --self-check
.\.venv\Scripts\python.exe -m spark_standalone.desktop
```

打开窗口不会自动登录、读取线上名单或发送。首次使用时点击“登录”，在专用浏览器中完成操作，再手动刷新。无需将 Cookie 粘贴到任何配置文件。

## 测试和打包

离线检查使用临时目录和模拟好友。命令行备用入口支持 `--self-check`、`--preview` 和 `--dry-run`。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m spark_standalone.launch --dry-run
$env:QT_QPA_PLATFORM = 'offscreen'
.\.venv\Scripts\python.exe -B -m pytest -q tests
```

安装 Inno Setup 6 后，可在新 PowerShell 窗口构建本地安装包。构建脚本会检查依赖许可和常见隐私文件，并运行离线启动检查。

```powershell
.\scripts\build_spark_installer.ps1 -PythonExe .\.venv\Scripts\python.exe
```

安装包输出在 `release/`。分发二进制时应同时提供项目源码、所用 Qt 及 PySide 对应源码和许可材料。具体版本、下载地址和校验值见 [第三方声明](THIRD_PARTY_NOTICES.md)。如更改依赖版本，请重新核对材料。

## 许可

自有代码沿用 Mooner 的 [MIT 许可证](LICENSE)。第三方组件、商标以及平台内容分别受其原有许可或权利约束。
