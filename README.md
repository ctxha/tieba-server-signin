# 贴吧服务器签到

在 Linux 服务器上定时为自己关注的百度贴吧签到。任务使用 Python 标准库和独立的 Chrome 临时配置，签完后关闭浏览器。默认由 systemd 每天北京时间 **09:00** 执行。

- 自动分页读取关注列表，区分本次签成功、今天已签和失败。
- 同一天保存逐吧结果，从中断处继续。遇到临时故障，最多在 30 分钟后补试一轮。
- 登录失效、站点限制或风控中止会记入日志。

## 环境

Linux、systemd、Python 3.9 或更新版本、系统时区数据，以及安装在 /usr/bin/google-chrome-stable 的 [Chrome 稳定版](https://www.google.com/chrome/)。如果 Chrome 安装在其他位置，可以修改 browser.py 中的路径。Chrome 应能以普通用户开启沙箱并运行无界面模式。

## 安装

在仓库根目录执行以下命令。已有同名服务用户或会话文件时，保留现有文件和归属。

```bash
if ! id tieba-signin >/dev/null 2>&1; then
  sudo useradd --system --user-group --home-dir /var/lib/tieba-signin \
    --no-create-home --shell /usr/sbin/nologin tieba-signin
fi
sudo install -d -m 0755 /opt/tieba-signin
sudo install -d -m 0700 -o tieba-signin -g tieba-signin /var/lib/tieba-signin
sudo install -m 0644 browser.py signin.py /opt/tieba-signin/
sudo install -m 0644 tieba-signin.service tieba-signin.timer /etc/systemd/system/
if ! sudo test -e /var/lib/tieba-signin/session.json; then
  sudo install -m 0600 -o tieba-signin -g tieba-signin session.example.json \
    /var/lib/tieba-signin/session.json
fi
sudo systemctl daemon-reload
```

## 配置贴吧登录

在自己的浏览器里完成百度官方登录，然后打开贴吧的「我关注的吧」，让贴吧建立站点会话。在浏览器开发者工具的 **应用 → Cookie** 中查看这次访问所用的 Cookie，按 [示例格式](session.example.json) 在自己的服务器上填写会话。保留条目的名称、域名和路径，expires 填 Unix 时间戳（秒），会话型 Cookie 填 -1。

项目读取百度账号的 BDUSS、BDUSS_BFESS 以及贴吧域的 STOKEN。真实值等同登录凭据，适合保存在服务用户可读的私有文件中，权限设为 0600。

```bash
sudoedit /var/lib/tieba-signin/session.json
sudo systemctl start tieba-signin.service
sudo journalctl -u tieba-signin.service -n 30 --no-pager
```

确认日志中有签到结果后，启用定时任务。

```bash
sudo systemctl enable --now tieba-signin.timer
systemctl list-timers tieba-signin.timer
```

任务日志可以用 journalctl 查看，逐吧结果保存在 /var/lib/tieba-signin/last-run.json。更换登录会话后，下一次任务会重新读取该文件夹下的 session.json。如果当天曾因登录失效中止，又需要当天立即重跑，可先确认服务已停止，备份当天的 last-run.json，再手动启动服务。

## 合规与免责声明

本项目为免费开源技术学习与个人日常签到辅助脚本，仅面向使用者**本人的合法账号**在自有设备上运行，不提供绕过验证、破解风控或批量操控他人账号的功能。

请妥善保管个人登录凭据（`BDUSS` / `STOKEN` 等），切勿泄露或提交至公开仓库，并严格遵守百度贴吧服务条款及相关法律法规。**严禁将本项目用于商业代签、黑产养号或任何违法违规用途。** 使用本项目产生的账号限制、风控或其他后果均由使用者自行承担；如平台方提出异议，请立即停止使用并联系移除。

## 许可证

[MIT](LICENSE)
