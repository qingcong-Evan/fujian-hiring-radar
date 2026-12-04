# 阿里云 Ubuntu/Debian 独立部署

仓库公开，避免安装公开仓库的持久自托管 Runner。国内服务器是唯一的监测数据写入者；GitHub Actions 继续发布 Pages。初始保持云端抓取，只有服务器准备完毕才在仓库 Actions variables 中设置 RADAR_SERVER_MODE=true。必须等正在执行的云端 refresh 结束后，才能运行服务器抓取，防止两个写入者冲突。服务器未上线时不要切换变量。

安装（具有 sudo 权限的管理员）：

    sudo apt-get update
    sudo apt-get install -y git python3 python3-venv ca-certificates openssh-client
    sudo adduser --disabled-password --gecos "" radar
    sudo install -d -o radar -g radar /opt/fujian-hiring-radar
    sudo -iu radar
    git clone https://github.com/qingcong-Evan/fujian-hiring-radar.git /opt/fujian-hiring-radar
    cd /opt/fujian-hiring-radar
    python3 -m venv .venv
    .venv/bin/python -m pip install -r requirements.txt
    .venv/bin/python -m unittest discover -s tests -v
    git config user.name "Fujian Hiring Radar"
    git config user.email "radar@users.noreply.github.com"
    ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519 -N '' -C fujian-radar
    cat ~/.ssh/id_ed25519.pub

只复制公钥到仓库 Settings → Deploy keys → Add deploy key → Allow write access。不要上传私钥。校对 GitHub 官方 SSH 主机指纹，执行 ssh -T git@github.com 接受正确指纹；若 22 端口不通，可测试 ssh -T -p 443 git@ssh.github.com 并使用 ssh://git@ssh.github.com:443/qingcong-Evan/fujian-hiring-radar.git 作为 origin。确认身份后设置：

    git remote set-url origin git@github.com:qingcong-Evan/fujian-hiring-radar.git
    git push --dry-run origin HEAD:main
    .venv/bin/python scripts/network_probe.py
    exit

network_probe.py 只探测上次失败入口，不修改数据。服务器实测可能与手机/家庭网络不同。

使用管理员账号创建 /etc/fujian-radar.env（root 所有、0600）：
    SERVERCHAN_SENDKEY=你原来的SendKey

可选 TELEGRAM_BOT_TOKEN 和 TELEGRAM_CHAT_ID。不要将真实值写进仓库或聊天。GitHub secrets 不会自动传到独立服务器。切换仓库变量、确认云端运行全部结束后：

    sudo install -m 644 /opt/fujian-hiring-radar/deploy/fujian-radar.service /etc/systemd/system/
    sudo install -m 644 /opt/fujian-hiring-radar/deploy/fujian-radar.timer /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl start fujian-radar.service
    sudo journalctl -u fujian-radar.service -n 100 --no-pager
    sudo systemctl enable --now fujian-radar.timer
    systemctl list-timers fujian-radar.timer

GitHub push 更新 docs/data 自动触发 Pages 工作流。断网时本地 Git 提交保留，下次尝试同步。如果本地只改了监测快照且远端只改了其他文件，脚本会正常合并后推送。如果两边都改了快照，脚本会停止，请检查两边的差异并人工合并。更新依赖时以 radar 用户执行 .venv/bin/python -m pip install -r requirements.txt。

回退：先 sudo systemctl disable --now fujian-radar.timer，确认正在执行的 service 完成且本地提交已同步，然后删除 RADAR_SERVER_MODE 变量或置 false，手动运行 GitHub workflow。严禁两端同时抓取写入。
