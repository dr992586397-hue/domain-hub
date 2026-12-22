# 域名管家（Domain Hub）

一个把多家免费域名服务商集中到一页管理的轻量面板：自动拉取域名和到期时间、手动续期、到期前自动续期、手工补录，支持插件式扩展新网站。

## 功能

- **聚合视图**：所有网站的域名合到一张表，按剩余天数升序，红色（≤30 天）/ 橙色（≤90 天）/ 绿色一目了然
- **自动拉取**：填好密钥后自动获取域名列表、到期日、剩余天数
- **手动续期**：进入续期窗口即可点续期；窗口外的域名按钮自动禁用
- **自动续期**：每个域名独立开关，后台定时检查，进入窗口自动续
- **手工补录**：不能通过 API 获取的网站，手动录入域名、网站、到期日、备注，到期日可一键顺延
- **备注**：任意域名可加本地备注，不改动网站数据
- **数据概览**：域名总数、30 天内到期、已开启自动续期、接入网站数实时统计
- **一个网站多个 API 账号**：在「🔑 配置密钥」里为同一家服务商添加多个账号，各自独立成组、独立缓存/续期/备注
- **展示分组自选**：「⚙ 全局设置」勾选要展示的账号，未勾选的不出现在标签栏与「全部域名」聚合
- **插件式扩展**：在 `providers/` 下加一个适配器文件即自动被发现，无需改主程序

## 飞牛 fnOS 应用

仓库内含 `fnos-build/domainhub/`（fnpack Docker 模板改造的 FPK 工程）与 `fnos-store/`（上架材料）。签名包用 `fnpack build` 生成，桌面入口为 iframe 窗口模式。当前 FPK 引用 NAS 本地镜像 `domainhub:local`，仅可本机安装；上架前需先解决镜像分发，详见 `fnos-store/上架材料.md` 第八节。

## 已支持的服务商

| 服务商 | 凭证 | 续期窗口 |
| --- | --- | --- |
| DNSHE | API Key + API Secret | 到期前 180 天 |
| DigitalPlat | API Token（`dp_live_...`） | 到期前 120 天 |
| 手工录入 | 无 | — |

## 快速开始

### Docker Compose（推荐）

```bash
git clone https://github.com/dr992586397-hue/domain-hub.git domain-hub
cd domain-hub
mkdir -p data
cp config.example.json data/config.json
# 编辑 data/config.json 填入你的密钥
docker compose up -d --build
```

访问 `http://<NAS IP>:5000`，在页面上「🔑 配置密钥」里也可以直接填，会自动写回 `data/config.json`。

### 本地运行

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp config.example.json data/config.json
python app.py
```

访问 `http://127.0.0.1:5000`。

## 如何获取密钥

- **DNSHE**：登录后头像 → API 密钥管理，生成 API Key 和 API Secret
- **DigitalPlat**：后台 API Keys 页面生成 `dp_live_...` 开头的 Token（模拟账号登录需要过 Cloudflare 人机验证，不建议）

> 密钥只保存在你自己的 `data/config.json`，不会上传到任何地方。该文件已在 `.gitignore` 中排除。

## 全局设置

在页面右上角「⚙ 全局设置」中可配置：

- 自动续期总开关
- 检查间隔（默认 12 小时）
- 续期窗口覆盖（默认 0 = 用各服务商自己的窗口）
- 展示的接入账号（勾选哪些账号出现在分组标签与「全部域名」中）

## 目录结构

```
domain-hub/
├── app.py                  # Flask 后端、API、定时续期调度器
├── providers/
│   ├── base.py             # Provider 基类
│   ├── __init__.py         # 注册表自动发现
│   ├── dnshe.py            # DNSHE 适配器
│   ├── digitalplat.py      # DigitalPlat 适配器
│   └── manual.py           # 手工录入适配器
├── templates/index.html    # 单页前端
├── config.example.json     # 示例配置（复制为 data/config.json）
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
├── fnos-build/domainhub/  # 飞牛 FPK 工程（manifest / cmd / config / app）
└── fnos-store/           # 上架材料与图标
```

## 新增一个网站

1. 在 `providers/` 下新建 `yourprovider.py`，继承 `BaseProvider`
2. 实现 `key`、`name`、`fields`、`default_window`、`list_domains()`、`renew()`
3. 重启应用，新网站会自动出现在标签栏

参考 `providers/dnshe.py` 或 `providers/digitalplat.py`。

## 许可证

MIT License，详见 [LICENSE](LICENSE)。

> 本项目逆向使用各服务商的公开 API，仅供个人管理自己的域名使用。服务商接口可能变动，导致的续期失败请自行留意页面日志。
