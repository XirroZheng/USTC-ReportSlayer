# 中科大学术报告选课助手

在 Windows 的 WSL 2（Ubuntu）中运行的 Python 脚本。它通过 Linux 版 Microsoft Edge 查询中科大研究生综合服务平台的学术报告，按高新地点、截止时间和余量筛选。选课后按报告编号核对「已选报告」，核对成功后通过 QQ 邮箱发送通知。

## 运行环境

- 启用了 WSLg 图形应用支持的 WSL 2 Ubuntu。[微软 WSL 图形应用说明](https://learn.microsoft.com/windows/wsl/tutorials/gui-apps)
- WSL 内安装的 Linux 版 Microsoft Edge 稳定版。在 Ubuntu 中安装微软提供的 `.deb` 安装包后，可用 `microsoft-edge-stable --version` 检查。[Microsoft Edge 下载页](https://www.microsoft.com/edge/download)
- Python 3.12 或更新版本，以及可用的 Git 和 `venv`。Ubuntu 可通过 `sudo apt install git python3 python3-venv` 安装这些工具。
- 配置 QQ 邮件时，脚本通过 WSL 互操作调用 Windows 的 DPAPI，用当前 Windows 用户加密 SMTP 授权码。

## 安装与只读预览

在 Ubuntu 终端执行下列命令。Playwright 使用已安装的 Edge 稳定版通道。[Playwright 浏览器通道说明](https://playwright.dev/python/docs/browsers#google-chrome--microsoft-edge)

```bash
git clone https://github.com/XirroZheng/-.git ustc-academic-reports
cd ustc-academic-reports
python3 -m venv .venv
source .venv/bin/activate
python -m pip install 'playwright==1.65.2'
python ustc-academic-report-edge.py check
```

在打开的专用 Edge 窗口中完成学校统一身份认证和验证。若停在门户首页，打开「培养 → 学术报告管理 → 学术报告选课 → 未选报告」。`check` 只查询一轮，输出符合条件的报告，不提交选课，也无需配置邮箱。

## 配置邮件与正式运行

在 QQ 邮箱开启 SMTP 服务并生成授权码。运行 `configure`，按提示输入发件邮箱、收件邮箱和 SMTP 授权码。收件邮箱留空时使用发件邮箱。`test-mail` 会发送一封真实测试邮件。

```bash
python ustc-academic-report-edge.py configure
python ustc-academic-report-edge.py test-mail
```

**`start` 会自动提交符合条件的真实选课。** 启动前请先用 `check` 查看筛选结果。启动后保持 Windows 唤醒、WSL 运行以及专用 Edge 窗口打开。登录失效或出现未识别的弹窗时，在专用 Edge 窗口处理，脚本随后继续扫描。

```bash
python ustc-academic-report-edge.py dashboard-start
python ustc-academic-report-edge.py start
python ustc-academic-report-edge.py status
```

在本机打开 [运行状态页](http://127.0.0.1:8765/)，可查看登录状态、最近扫描时间和匹配场次。`tail -n 30 -f state/resident.log` 可查看扫描日志。`stop` 和 `dashboard-stop` 分别停止扫描和状态页。

```bash
python ustc-academic-report-edge.py stop
python ustc-academic-report-edge.py dashboard-stop
```

## 筛选与核对规则

- 每轮结束后默认等待 30 秒，按选课截止时间倒序浏览「未选报告」。倒序正常时，遇到完整一页的截止时间均可解析且均已到达，就结束本轮翻页。
- 地点须符合代码中的高新校区、高新区等前缀，报告须有编号、可用的选课按钮和明确余量。截止时间以北京时间判断。无法解析时沿用其余条件。
- 提交前再次检查报告编号、地点、余量与截止时间。只在「已选报告」中查到同一编号后才发送邮件。程序用 SQLite 跟踪待核对、已确认和已投递记录，发送失败可重试。

## 本机数据

默认数据目录为脚本旁的 `state/`，集中保存专用 Edge 配置、SQLite 记录、日志和加密邮箱配置。切换 Windows 用户后需要重新配置邮箱。部署到另一台电脑时，请重新完成学校登录和邮箱配置。发布代码时应将本机数据目录留在本机。

可用 `python ustc-academic-report-edge.py --help` 查看全部命令与选项。
