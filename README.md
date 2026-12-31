# 俱乐部账本（动态版）

看板（`/`）+ 管理员录入（`/admin`）+ 用量申报（`/declare`）+ 申报管理（`/declare-admin`）
+ FastAPI 后端，用 Docker 部署。
账本数据保存在服务器上（`data/billing.json`，格式与静态时代完全一致），
管理员页面编辑后点「保存到看板」即时生效，不再需要导出文件、上传、Hexo 发布。

## 目录结构

```
├── billing/            # 前端静态文件
│   ├── app.css         # 四页共享的设计变量与基础组件（引用时带 ?v= 版本号）
│   ├── index.html      # 看板
│   ├── admin.html      # 账本录入（管理员）
│   ├── declare.html    # 用量申报（成员，21 根滑条 + PCHIP 插值预览）
│   ├── declare-admin.html  # 申报管理（账户、发布优化结果）
│   ├── billing.js      # 共享校验与计算库（与后端校验逐行为对齐）
│   ├── pchip.js        # PCHIP 插值（与 server/pchip.py 逐行对齐，供拖拽实时预览）
│   └── usage-csv.js    # 实际用量 CSV 解析（纯前端）
├── server/             # FastAPI 后端
│   ├── main.py         # 路由、静态托管、会话
│   ├── ledger.py       # 账本校验/规范化（提取自 export_request_events.py）
│   ├── store.py        # 原子写入 + 备份轮转 + revision 乐观锁
│   ├── auth.py         # 登录限速、常量时间比较
│   ├── users.py        # 账户系统（PBKDF2 口令哈希、引导、CRUD）
│   ├── pchip.py        # PCHIP 单调三次插值（与 scipy 逐行对齐）
│   ├── declare.py      # 申报校验 + 联合优化（动态规划精确求解）
│   ├── declare_store.py    # 申报数据持久化（declarations/published/history）
│   ├── cpa.py          # CPA 用量同步
│   └── sync_state.py   # 同步任务状态
├── data/               # 挂载卷：账本 + 账户 + 申报数据 + backups/
├── tests/              # pytest（含 PCHIP 与 scipy 的交叉验证 fixtures）
├── Dockerfile
├── docker-compose.yml
└── export_request_events.py   # 用量同步脚本（暂未接入 API，见下文）
```

## API

| 端点 | 说明 |
| --- | --- |
| `GET api/ledger` | 看板数据；若配置了 `VIEWER_PASSWORD` 需先解锁；附带上次同步时间 |
| `POST api/viewer/unlock` | 看板共享密码 → 会话 cookie |
| `POST api/auth/login` / `logout` | 统一账户登录（用户名+密码；连续 5 次失败锁定 60 秒），role 决定可见面板 |
| `GET api/admin/ledger` | `{revision, ledger}`，需管理员 |
| `PUT api/admin/ledger` | 整本保存：服务端校验 → 原子写入 → 自动备份 → revision+1；版本不一致返回 409 |
| `POST api/admin/sync` | 手动运行一次用量同步（`days` / `cycle` / `noNewCycle` 可选），后台执行 |
| `GET api/admin/sync` | 同步设置 + 上次运行状态 + 进度 |
| `PUT api/admin/sync/settings` | 自动同步设置（开关、间隔 ≥5 分钟、默认天数、是否顺延周期） |
| `GET api/declare/me` | 当前账户 + 自己的申报 + 最新公布结果（不含他人原始申报） |
| `PUT api/declare/me` | 提交申报：21 个 1-100 整数 |
| `GET api/admin/declare/overview` | 账户/申报一览 + 草稿优化结果 + 公布结果 + 历史，需管理员 |
| `POST api/admin/declare/publish` | 立即按当前申报计算并发布优化结果 |
| `PUT api/admin/declare/settings` | 每日自动发布时刻（本地时间 0-23） |
| `GET/POST api/admin/users` | 账户列表 / 新增账户（用户名、密码、角色、绑定成员） |
| `POST api/admin/users/{名}/password` | 重置密码（旧会话立即失效） |
| `POST api/admin/users/{名}/enabled` | 停用 / 启用账户 |
| `DELETE api/admin/users/{名}` | 删除账户（不能删自己/最后一个可用管理员） |
| `GET api/health` | 健康检查 |

保存走 revision 乐观锁：页面加载时记住版本号，保存时带回；期间若有其他修改
（同步脚本、另一个浏览器窗口）已保存，会收到 409 而不是静默覆盖。

## 账户系统

登录改用**用户名 + 密码**（`/admin`、`/declare`、`/declare-admin` 共用一套账户）：

- 账户存在 `data/users.json`，密码只存 **PBKDF2-HMAC-SHA256** 哈希
  （每账户独立随机盐，60 万次迭代），管理员也看不到旧密码，只能重置；
- 角色两种：`admin`（账本录入 + 申报管理）与 `member`（申报面板），
  成员账户必须绑定一位账本成员，管理员账户也可以绑定成员自己参与申报；
- **首次启动**若 `users.json` 不存在，用环境变量 `ADMIN_PASSWORD` 自动种出
  `admin` 账户；之后登录一律查账户文件，改环境变量不再影响已有账户；
  忘记密码时删除 `data/users.json` 重启即可重新引导；
- 重置密码 / 停用账户会使该账户现有登录立即失效；
- 登录按「IP + 用户名」限速（5 次失败锁 60 秒）；会话为签名 cookie，7 天有效；
- 建议把 `data/users.json` 权限收紧为 600（容器内用户 uid=1000）。

## 用量申报与联合优化（/declare、/declare-admin）

成员在 `/declare` 登录后申报自己的满意度曲线：

- 横轴是**自己的用量比例** 0%-100%，按 5% 粒度申报 21 个满意度（竖向粗条，
  电脑上鼠标拖动或键盘方向键调节，1%-100%）；粗条之间的细条是 PCHIP 单调三次插值
  补出的 101 个中间点，只读，仅供预览；窄屏或触屏上图只负责总览与点选，
  选中节点后用下方滑条、加减按钮或“上一档 / 下一档”调节；
- 提交后保存在服务器（`data/declare.json`），随时可以覆盖修改；
- 首次进入的默认曲线为「50% 用量处满意度 100%、其余 1%」；「清空申报」可一键把
  21 个节点全部恢复为 1%；提交时要求**至少有一个用量比例的满意度为 100%**；
- 公布结果以水平比例条展示，配色与看板的成员颜色保持一致（账本可读时按成员
  顺序取同款色板，否则按用户名排序着色）；
- 页面注明：**下个次要周期开始时，将使用此处最新公布的优化结果**；
  （当前阶段申报系统与账本完全解耦，发布结果不会自动写进账本。）

管理员在 `/declare-admin`：

- **随时**查看按当前申报实时计算的联合优化结果（草稿），无需等到发布；
- 点击「立即发布」把结果公布到成员的申报面板，或设置每日自动发布时刻
  （默认 12:00 本地时间；到点自动发布，当天已发布则不重复，服务器错过
  时刻后恢复也会补发）；
- 管理账户：新增（用户名/初始密码/绑定成员）、重置密码、停用、删除。

联合优化：最大化各人满意度之积 ∏x_i(q_i)，约束 Σq_i = 100%（各人比例之和）。
求解为动态规划精确解（O(n·101²)，无求解器依赖）；发布时报告**总体满意度**
（n 次根号下满意度之积，即几何平均）与**最小个人满意度**。有成员未申报时
只在已申报者之间优化，管理面板会标注谁没申报；发布时快照当时的全部申报输入，可追溯。

## 配置（环境变量）

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `SECRET_KEY` | 是 | 会话签名密钥，`openssl rand -hex 32` |
| `ADMIN_PASSWORD` | 是 | 初始管理员密码：仅在 `data/users.json` 不存在时用于种出 admin 账户；之后登录走账户文件，改此变量不影响已有账户 |
| `VIEWER_PASSWORD` | 否 | 看板共享密码；不设则看板公开 |
| `BILLING_PORT` | 否 | 宿主机端口，默认 `8000`（容器内部固定 8000） |
| `CPA_MANAGEMENT_KEY` | 否 | CPA 管理密钥；配置后管理面板才可用「用量同步」 |
| `CPA_BASE_URL` | 否 | CPA 接口地址，默认 `https://ai.gongxiangjiayuan.abrdns.com` |
| `COOKIE_SECURE` | 否 | 默认 `true`；本地 `http://IP:8000` 调试时设 `false` |
| `BILLING_DATA_DIR` | 否 | 数据目录，默认 `./data` |
| `BILLING_STATIC_DIR` | 否 | 静态目录，默认 `./billing` |

## Docker 部署

```bash
cp .env.example .env
# 编辑 .env：填入 SECRET_KEY（openssl rand -hex 32）和 ADMIN_PASSWORD

# 首次：准备数据目录（容器内用户 uid=1000）
mkdir -p data && sudo chown 1000:1000 data

# 可选：把现有账本作为初始数据（没有源码的部署机器可在管理页「导入账本」代替）
cp billing/billing.json data/billing.json

docker compose up -d --build
curl http://127.0.0.1:8000/api/health
```

端口只绑宿主机 `127.0.0.1:8000`，由你已有的反向代理对外提供 HTTPS。

### 反向代理示例

nginx（子域名）：

```nginx
server {
    server_name billing.example.com;
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
    # listen 443 ssl; ... 证书部分按你现有配置
}
```

caddy（Caddyfile）：

```
billing.example.com {
    reverse_proxy 127.0.0.1:8000
}
```

挂在**子路径**（如 `example.com/billing/`）也可以：前端全部使用相对路径，
只需让代理把前缀剥掉再转发，并把 `/billing` 重定向到 `/billing/`（带斜杠）：

```nginx
location /billing/ {
    proxy_pass http://127.0.0.1:8000/;   # 末尾斜杠 = 去掉前缀
}
location = /billing { return 301 /billing/; }
```

## 数据与备份

- `data/billing.json`：账本本体，明文 JSON，与静态时代格式一致
- `data/meta.json`：revision 与更新时间（不污染账本文件）
- `data/backups/billing-*.json`：每次保存前自动备份，保留最近 20 份
- 管理页的「导出备份 JSON」可随时把当前编辑下载为本地文件；
  「导入账本」可导入本地文件（含旧的加密格式，浏览器内解密）——导入后
  仍需点「保存到看板」才会写回服务器

## 本地开发

```bash
python3 -m pip install -r requirements.txt -r requirements-dev.txt
export SECRET_KEY=dev-secret ADMIN_PASSWORD=dev
python3 -m uvicorn server.main:app --reload --port 8000
python3 -m pytest -q          # 运行测试
```

本地直连 `http://127.0.0.1:8000` 时浏览器按可信来源对待 `Secure` cookie，
一般无需改 `COOKIE_SECURE`；局域网 IP 访问则设为 `false`。

## 发布镜像到 GHCR（GitHub Actions 自动构建）

镜像地址 `ghcr.io/doloopo/club-billing`（在 `.github/workflows/docker.yml` 和
`docker-compose.yml` 中）。推送到 `main` 即自动构建并发布 `:latest` 和
`:<commit sha>` 两个标签。

- **首次发布后**：GitHub → 你的头像 → Packages → club-billing → Package settings →
  Change visibility。新包默认是私有的，改为 Public 则服务器拉取免登录
- **Actions 报 403**：仓库 Settings → Actions → General → Workflow permissions
  选「Read and write permissions」
- **服务器更新**（不需要源码，只要 compose + `.env` + `data/`）：

  ```bash
  docker compose pull && docker compose up -d
  ```

  私有镜像的服务器需先 `docker login ghcr.io`（用 PAT）
- compose 里 `image` 与 `build` 并存：本地 `docker compose build` 构建出的镜像
  也会打上 GHCR 的名字，方便 `docker compose push`（需先 login）手动补发

## 用量同步（CPA 请求事件 → 实际用量）

配置 `CPA_MANAGEMENT_KEY` 后，管理面板底部出现「用量同步」面板：

- **手动运行**：填 `days`（拉取最近 N 天）、`cycle`（倒数第 N 个次要周期，留空自动
  选择）后点「立即同步」。任务在服务器后台执行，面板显示实时进度，完成后弹报告
  （目标周期、每位成员填入的实际用量及原值、警告、未归属用量）
- **自动同步**：在面板里开启并设置间隔（最小 5 分钟）。到点自动拉取并填写当期
  实际用量（滚动更新）；已结束但未录入的周期若被数据完整覆盖也会自动补录；
  次要周期过期会自动顺延（可在设置中禁止）
- **看板**：账本下方显示「上次用量同步」时间与结果

行为要点：

- 同步选择目标周期的逻辑与旧脚本 `export_request_events.py` 完全一致
  （指定周期 → 补录已结束未录入的 → 进行中的当期 → 时间最近的）
- 同步保存走 revision 乐观锁：若保存瞬间管理员刚好保存过账本，本次同步放弃并
  在下次到点重试，绝不静默覆盖；管理员浏览器里未保存的编辑不受影响
- 同一时刻只允许一个同步任务；`CPA_MANAGEMENT_KEY` 未配置时整个功能禁用

**同机部署提示**：CPA 站点与账本服务在同一台服务器时，容器默认走公网域名即可
访问；若因 NAT 回环连不通，取消 `docker-compose.yml` 里 `extra_hosts` 的注释并
填入实际域名，让容器直连宿主机端口。**时区很重要**：周期边界按本地挂钟时间与
CSV 绝对时间比较，compose 已设 `TZ=Asia/Shanghai`（与原脚本/浏览器行为一致），
不要改动。

## export_request_events.py 过渡流程（脚本暂未接入 API）

脚本仍写**本地** `billing/billing.json` 并通过 Hexo 发布，而服务器账本会因
管理员页面编辑而变化。过渡期请按以下顺序手工同步，避免互相覆盖：

1. **跑脚本前**：在管理页点「导出备份 JSON」，用导出的文件覆盖脚本用的
   `billing/billing.json`（让脚本基于服务端最新数据工作）
2. **跑脚本后**：在管理页「导入账本」选择脚本产出的 `billing.json`，
   再点「保存到看板」

切换上线时：把 Hexo 站点里旧的 billing 静态页面下掉或做跳转，由反向代理
把相应域名/路径指向本服务，避免两个版本并存。

二期计划：脚本改为直接调用 API（拉事件 → PUT 账本），或把整条链路搬进
后端做定时任务，彻底无人值守。
