# 福建公办高校招聘雷达

一个可部署到 **GitHub Pages** 的静态招聘汇总网站，搭配 **GitHub Actions** 自动访问各校官方招聘栏目，并可选 **Telegram 手机推送**。**电脑关机后仍可由 GitHub 云端检查。**

## 当前数据范围

- 高校导航：根据 2026 年高校名单整理的 **25 所公办本科＋27 所公办高职专科＝52 所**。
- 官方监测栏目：当前配置 **16 个**（其中 **13 个高校招聘栏目 + 3 个省级招聘栏目**）；**不等于自动监测了全部 52 所学校**。
- 职位类别：教师科研、辅导员、行政管理、教辅技术、博士后、其他招聘。排除面试、体检、拟聘公示、校招会等非新增招聘。
- 建议所有报名截止时间以学校 **原文** 复核：自动识别仅为提示，可能出现遗漏或误判。
- 初始页面预置了 3 条截至 2026-12-04 核实的官方教师招聘方案作为参考，不代表当日新增或确保仍有名额。
- 首次成功执行仅建立**历史基线**，不会把旧公告当成新增招聘推送；第二次开始增量推送。
- 由于部分官网含 JS 渲染、访问限制或人机验证，无法保证每个来源都抓取成功；网站「监测源状态」会显示实际检查结果。

## 电脑关机也监测：上线操作（约 5 步）

1. 登录 GitHub，点击 `New repository` 新建**公开仓库**，例如 `fujian-hiring-radar`，建议使用 `main` 默认分支。
2. 将**压缩包内的文件和目录本身**上传至该仓库根目录，包括隐藏目录 `.github/workflows/monitor.yml`。网页版上传可以把内容拖放到文件上传页面；也可以使用 GitHub Desktop。
3. 进入仓库 `Settings → Pages → Build and deployment → Source`，选 **GitHub Actions**。
4. 在仓库 `Actions → 福建高校招聘监测与网站更新 → Run workflow` 手动运行一次，等待完成。首页将在 `https://你的GitHub用户名.github.io/fujian-hiring-radar/`（如果仓库名称不同，替换为实际名称）。**以 Pages 发布成功时显示的 URL 为准。**
5. 后续 GitHub Actions 将按北京时间 **09:13 / 18:13** 计划检查（云端计划任务可能延后，不保证准点）。网站自动更新，无需本地开机。

> **注意** GitHub Pages 网站公开可见，但用于通知的 Bot Token、Chat ID 等只能放在 GitHub Secrets；绝对不要提交到仓库的代码或 JSON。GitHub 免费额度、Pages、Actions 可用性与官方政策有关。

## 开通 Telegram 手机推送（可选）

这套代码提供 Telegram 推送，**需要用户手动配置自己的机器人账号密钥**，网站包不会读取或拥有你的私人通知凭证。

1. 手机 Telegram 与 `@BotFather` 聊天，发送 `/newbot`，按提示创建机器人，获得 Bot Token。
2. 找到新机器人并点 `Start`，然后访问 `https://api.telegram.org/bot<你的Token>/getUpdates`，从返回的 `message.chat.id` 获取个人 Chat ID（首次需先给机器人发一条消息）。**Token 不要发给别人。**
3. 在 GitHub 仓库 `Settings → Secrets and variables → Actions → New repository secret`，分别添加：`TELEGRAM_BOT_TOKEN` 和 `TELEGRAM_CHAT_ID`。
4. 在 `Actions` 中手动运行一次确认网页成功生成；首次成功运行会建立基线，不会发历史消息。之后发现新公告才推送。
5. 手机 Telegram 开启系统通知。Telegram 在部分网络环境下可能无法直接访问；没有配置 Telegram 密钥时不会保留历史消息待发送；若已配置但 API 发送失败，则暂存待发送消息并在后续检查重试。

**另一种已配置的提醒**：ChatGPT 内的“福建公办高校招聘监测”任务可独立执行网页查询，在 ChatGPT 手机端接收通知。它与此 GitHub 代码不是同一个去重数据库，也不会自动同步提醒历史。

## 本地调试

```bash
python -m pip install -r requirements.txt
python scripts/monitor.py
python -m http.server 8000 -d docs
```

浏览 `http://localhost:8000/`。在运行 `monitor.py` 前检查数据源 URL、网站访问权限及各校政策。只有本地 `file://` 直接打开网页可能因为浏览器限制而无法 `fetch()` JSON，因此建议使用 HTTP server 或正式 Pages 地址。

## 修改监测范围

- `data/schools.json`：52 所公办高校清单与官网招聘入口；`recruitment_url: null` 表示专属官网招聘入口尚未核验。
- `data/sources.json`：**真正运行的自动检查源**。确认招聘页面可访问后，按现有对象添加新学校网址。首次加入新来源，若页面包含当前公告，将依发布时间过滤（日期缺失的公告需人工复核）。
- `scripts/monitor.py`：标题筛选、分类、去重、截止时间提取、状态维护和 Telegram 通知。
- `docs/index.html`：网站页面。
- `docs/data/`：网站显示的数据快照。
- `.github/workflows/monitor.yml`：定时执行、提交数据和部署网站。

## 数据处理与说明

- 检查失败时保留旧公告和数据；监测源状态记录失败，但 **不会说“没有新公告”**。
- 同一学校相同标准化标题只通知一次，并优先使用学校原始公告地址；对于标题略有修改的重复通告，可能仍需人工复核。
- 新公告的发布日期可能在列表中缺失，页面显示“待核实”，不自动使用抓取日期冒充发布时间。
- 通知只表示官网出现相关招聘公告，**不表示已核查专业匹配、编制类型、报名资格、当前仍在招**。
- 本系统只汇总公开网页，不需要上传简历/身份信息，也不会自动报名。

## 官方来源与院校名单核对

- 2026 年福建省普通高校名单（90 所）：https://www.xinshinet.com/zcjh/18189.html
- 2026 公办本科（25 所）：https://www.dxsbb.com/news/51281.html
- 2026 公办高职专科（27 所）：https://www.dxsbb.com/news/51282.html
- 福建省人社厅高层次人才招聘：https://rst.fj.gov.cn/zw/ztzl/zxzt/sydwrczp/gccrczpfa/
- 福建省教育厅人事信息：https://jyt.fj.gov.cn/xxgk/rsxx/index.htm

这些高校名单整理页不是政府官网原始数据源，**正式办学属性与学校更名应以教育部当年公开名单为准**。


## 网络排查与国内对照

监测状态记录 DNS、TCP、TLS、HTTP 错误分类；探测为直连，不代表使用代理的 HTTP 请求路径。保留 TLS 证书校验，不绕过访问控制。新增校方与地方政府入口是补充来源，不代表已在 Actions 验证成功。国内电脑安装依赖后可运行 `python scripts/network_probe.py`（仅检查上次失败入口），或 `python scripts/network_probe.py --all`；只输出 JSONL，不修改公告、不发送通知。对照同一 URL 的 Actions 诊断，确认 DNS、TCP 或 TLS 差异。当前没有配置国内自托管 runner。


## 阿里云国内服务器独立部署

见 [部署文档](deploy/ALIYUN.md)。准备好服务器后再切换 RADAR_SERVER_MODE=true，避免并发写入。
