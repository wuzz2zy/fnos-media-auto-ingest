# fnos-media-auto-ingest

CloudDrive2（CD2）网盘文件变动 → 自动通知飞牛影视（fnOS trim-media）定向刷新入库。

当你在 CD2 挂载的网盘（如 115、阿里云盘）里新增、移动影视文件时，本服务会自动调用飞牛影视的「定向刷新」接口，只刷变动的那个文件夹，**不做全局扫描**，避免整库遍历触发网盘风控。

## 特性

- **Webhook 实时触发**：利用 CD2 会员的 webhook 功能，文件变动后秒级感知（网盘侧延迟见[注意事项](#注意事项)）
- **定向刷新**：调用 `POST /v/api/v1/mdb/scan/{guid}` 并带 `dir_list`，只刷变动文件夹，不触发全局 `scanall`
- **精确到文件夹**：自动把 CD2 云端路径映射成飞牛本地路径，刷新的目录精确到具体影片/剧集文件夹
- **自动登录续期**：用飞牛影视账号密码自动登录，token 失效自动重新登录，无需手动抓 token
- **零依赖**：纯 Python 标准库，飞牛自带 python3，无需 pip 安装
- **Docker Compose 一键部署**：配置集中在 `.env` 一个文件

## 工作原理

```
115/阿里云盘 新增文件
      │
      ▼
CloudDrive2（感知变化，会员功能）
      │  webhook POST（create/rename 事件）
      ▼
webhook_server.py（本服务）
      │  1. 过滤：只处理命中媒体库映射的事件
      │  2. 映射：云端路径 → 飞牛本地路径
      │  3. 定向刷新：mdb/scan/{guid} + dir_list
      ▼
飞牛影视（只刷变动文件夹，刮削入库）
```

## 前置条件

1. **CloudDrive2 会员（Pro）**：webhook 通知是会员功能
2. **CD2 版本 ≥ 0.8.5**
3. 飞牛影视已创建好媒体库（电影、电视剧等）
4. 运行环境有 Docker（或飞牛宿主机 python3）

## 快速开始

### 方式 A：直接用 Docker Hub 现成镜像（最简单，不用构建）

镜像已发布到 Docker Hub，无需本地构建，直接 pull 即可：

```bash
docker pull wuzz2zy/fnos-media-auto-ingest:latest
```

然后在 `docker-compose.yml` 里把 `build: .` 换成 `image: wuzz2zy/fnos-media-auto-ingest:latest`：

```yaml
services:
  fnos-webhook:
    image: wuzz2zy/fnos-media-auto-ingest:latest   # 用现成镜像，不用 build
    container_name: fnos-webhook
    restart: unless-stopped
    network_mode: host
    environment:
      FNOS_IP: "${FNOS_IP}"
      # ... 其余不变
```

> 镜像支持 `linux/amd64` 和 `linux/arm64`，飞牛常见机型都能用。

### 方式 B：本地构建

如果你想自己构建（改了代码、或想用最新源码）：

### 1. 准备配置文件

```bash
# 克隆项目
git clone <你的仓库地址>
cd fnos-media-auto-ingest

# 复制配置模板
cp .env.example .env
```

### 2. 编辑 `.env`

填写飞牛影视地址、账号密码、媒体库映射（详细说明见[配置详解](#配置详解)）：

```env
FNOS_IP=192.168.1.100
FNOS_PORT=5667
FNOS_USERNAME=你的影视账号
FNOS_PASSWORD=你的影视密码
WEBHOOK_BASE_URL=http://192.168.1.100:8090
```

### 3. 配置媒体库映射

编辑 `webhook_server.py` 顶部的 `DEFAULT_MDB_MAP`（或 `.env` 的 `MDB_MAP`），填入媒体库的 `prefix`（云端路径）和 `dir`（飞牛本地路径）。**`guid` 不用填**，启动时自动匹配。

不确定目录路径？先运行 `python3 list_libraries.py` 查看所有媒体库的目录。

### 4. 构建并启动

```bash
docker compose up -d --build
docker compose logs -f     # 看到「登录成功 ✅」即正常
```

### 5. 配置 CD2 的 webhook

```bash
# 生成 CD2 的 webhook.toml（自动读取 .env 里的 WEBHOOK_BASE_URL）
python3 generate_webhook_toml.py
```

把生成的 `webhook.toml` 放进 CD2 配置目录，重启 CD2（详见[CD2 侧配置](#cd2-侧配置)）。

### 6. 验证

往网盘影视目录里新增一个视频，观察日志：

```
[RAW] 收到推送 body={...}
CD2 文件事件 [create] /你的网盘/电影/xxx → 媒体库 xxx
  定向刷新目录：/vol1/1000/电影/xxx
刷新成功 ✅
```

打开飞牛影视，新片已入库。

## 配置详解

### `.env` 配置项

| 配置项 | 必填 | 说明 |
| --- | --- | --- |
| `FNOS_IP` | ✅ | 飞牛影视地址（局域网 IP 或外网域名） |
| `FNOS_PORT` | ✅ | 飞牛影视端口（默认 5667） |
| `FNOS_SCHEME` | ✅ | `http` 或 `https` |
| `FNOS_USERNAME` | ✅ | 飞牛影视登录账号 |
| `FNOS_PASSWORD` | ✅ | 飞牛影视登录密码 |
| `LISTEN_PORT` | - | 本服务监听端口（默认 8090） |
| `WEBHOOK_BASE_URL` | ✅ | CD2 推送地址（`http://本机局域网IP:8090`） |
| `DEBOUNCE_SEC` | - | 去抖时间，默认 30 秒 |
| `VERBOSE` | - | 日志开关，默认 true |
| `MDB_MAP` | - | 用 JSON 覆盖媒体库映射（留空则用脚本内置默认值） |
| `CD2_API_HOST` | - | CD2 地址（开启「外部整理 CD2 刷新」时必填） |
| `CD2_API_PORT` | - | CD2 gRPC-Web 端口（默认 19798） |
| `CD2_API_TOKEN` | - | CD2 API 令牌（CD2 网页「API 令牌」页创建） |
| `CD2_REFRESH_TRIGGERS` | - | 触发 CD2 刷新的 delete 事件前缀（临时目录） |
| `CD2_REFRESH_TARGETS` | - | 刷新目标（云端路径，逗号分隔）；留空自动从媒体库推导 |
| `CD2_REFRESH_DEBOUNCE_SEC` | - | CD2 刷新去抖时间，默认 15 秒 |

> **关于 `WEBHOOK_BASE_URL`**：必须填「运行本服务的机器」的局域网 IP，不能用外网域名——因为 CD2 推送到的是内网机器。

### 媒体库映射（DEFAULT_MDB_MAP）

在 `webhook_server.py` 顶部（或 `.env` 的 `MDB_MAP`），每个媒体库一项：

```python
DEFAULT_MDB_MAP = [
    {"prefix": "/你的网盘/电影",   "dir": "/vol1/1000/电影"},     # guid 可留空，自动匹配
    {"prefix": "/你的网盘/电视剧", "dir": "/vol1/1000/电视剧"},
]
```

字段说明：

- **`prefix`**（必填）：CD2 webhook 推送的「云端路径」前缀。在 CD2 网页里看到的网盘路径，如 `/115/电影`
- **`dir`**（必填）：该媒体库在飞牛上的「本地路径」，即飞牛影视媒体库设置里登记的目录
- **`guid`**（可留空）：飞牛影视媒体库 ID。**留空时服务启动会自动按 `dir` 匹配媒体库，无需手动查** 

> **关键**：`prefix` 和 `dir` 的层级必须对应（`dir` 是 `prefix` 在飞牛本地对应的目录）。定向刷新时，服务会把云端路径里的 `prefix` 替换成 `dir`，得到精确到文件夹的本地路径。

### 获取媒体库 guid（可选，一般不用手动查）

**`guid` 留空即可**，服务启动时会自动用 `dir` 匹配媒体库。如果你想查看有哪些媒体库、确认目录对不对，可以运行：

```bash
python3 list_libraries.py
```

它会自动登录并列印所有媒体库的名称、guid、目录，还会生成可直接复制的 `MDB_MAP` 配置片段：

```
【电影】 类型=Movie
  guid = xxxxx
  目录: /vol1/1000/media/电影/
  目录: /vol1/1000/CD2/CloudDrive/<你的网盘>/电影/
...
示例：
  {"prefix": "<你的云端路径>", "dir": "/vol1/1000/CD2/CloudDrive/<你的网盘>/电影"}   # 电影
```

> 提示：`dir` 只填 CD2 挂载的那条目录（通常含 `CD2/CloudDrive`）。

### CD2 侧配置

1. 运行 `python3 generate_webhook_toml.py` 生成 `webhook.toml`
2. 把它放进 CD2 的配置目录（通常在 CD2 网页「设置 → Webhook」里粘贴内容，或放到 config 目录的 `webhook.toml`）
3. **重启 CD2**

CD2 的 webhook 配置文件 `webhook.toml` 结构如下（`base_url` 由脚本自动生成）：

```toml
[global_params]
base_url = "http://192.168.1.100:8090"
enabled = true

[file_system_watcher]
url = "{base_url}/file_notify"
method = "POST"
enabled = true
```

### 本地直跑（不用 Docker）

飞牛宿主机自带 python3，可以直接跑：

```bash
python3 webhook_server.py
# 后台常驻
nohup python3 webhook_server.py > webhook.log 2>&1 &
```

## 事件处理规则

| CD2 事件 | 处理 | 说明 |
| --- | --- | --- |
| `create` 文件 | ✅ 刷新父目录 | 新增单个文件 |
| `create` 目录 | ✅ 刷新目录本身 | 复制/移动整个文件夹进库 |
| `rename` 文件 | ✅ 刷新目标父目录 | 移动文件 |
| `rename` 目录 | ✅ 刷新目标目录 | 移动整个文件夹 |
| `delete` | ↪️ 触发 CD2 刷新（配置了 `CD2_REFRESH_TRIGGERS` 时） | 临时目录的文件被移走 = 整理完成，刷新整理后目录 |

所有事件先经过「媒体库映射」过滤，只处理命中 `prefix` 的事件，其余网盘变动（如临时目录）自动忽略。

## 外部整理 CD2 看不到？用 CD2 刷新兜底

CD2 官方机制：**在网盘自己的 App / 网页（网盘服务端）做的上传、删除、改名，CloudDrive2 是看不到的，不会产生任何事件**。所以如果你的整理流程是「下载到临时目录 → 网盘服务端整理到媒体库目录」，整理后的新增事件 CD2 不会推，服务收不到。

开启 **CD2 刷新** 功能后可自动兜底：

```
临时目录 ns 出现 delete 事件（文件被整理走）
      │  （这是 CD2 能感知的，因为下载经过 CD2 挂载点）
      ▼
webhook_server.py（去抖后）
      │  调 CD2 gRPC-Web GetSubFiles(forceRefresh=True)
      ▼
CD2 刷新「整理后目录」→ 发现新文件 → 推 webhook → 正常入库
```

### 配置（`.env`）

```env
CD2_API_HOST=192.168.1.100       # CD2 地址
CD2_API_PORT=19798               # CD2 gRPC-Web 端口（默认 19798）
CD2_API_TOKEN=你的CD2 API令牌     # CD2 网页「API 令牌」页创建（权限给「文件读取」）
CD2_REFRESH_TRIGGERS=/115/临时目录  # 触发刷新的 delete 事件前缀（临时目录）
CD2_REFRESH_TARGETS=             # 刷新目标（云端路径，逗号分隔）；留空则自动从媒体库目录推导
CD2_REFRESH_DEBOUNCE_SEC=15      # 刷新去抖时间（秒）
```

- **刷新目标**：留空时自动从飞牛媒体库的登记目录推导（覆盖电影/电视剧各子目录等所有 CD2 目录），推荐留空
- **两级刷新**：先刷新媒体库根目录（发现新剧集/新影片）；再根据临时目录被删文件的 `{tmdbid-xxx}` / 片名，找到对应剧集文件夹并逐层刷新它和下面的 `Season N` 子目录（发现已有剧集的新增单集）——后者是必须的，因为 CD2 刷新只比对同一层目录，不会递归进子目录
- 纯标准库实现（手写 protobuf + gRPC-Web），**无需 grpcio 依赖**
- 前提：CD2 已开启「目录缓存持久化」（CD2 设置 → 系统 → 目录缓存），这样刷新时才能比对出差异

## 常见问题

| 现象 | 可能原因 | 处理 |
| --- | --- | --- |
| 登录失败 | 账号密码错 / IP端口错 | 用 `python3 get_token.py` 单独验证 |
| 收到推送但无有效事件 | 事件路径不在媒体库映射里 | 检查 `DEFAULT_MDB_MAP` 的 `prefix` 是否匹配 |
| 飞牛影视不入库 | 媒体库 `guid` 或 `dir` 填错 | 重新查 `mdb/list` 核对 |
| 网盘风控（429） | 访问太频繁 | CD2 里把 115 的 `MaxQueriesPerSecond` 设为 0.9 |
| 扫描慢 | 目录缓存时间太大 | CD2 系统设置里调小目录缓存时间（建议 60 秒，别设 0） |
| 只有临时目录有事件，整理后目录没事件 | 外部整理（115 自身）CD2 看不到 | 开启 CD2 刷新功能（见上节） |

## 注意事项

- **CD2 会员必需**：webhook 是会员功能，非会员收不到推送
- **网盘侧延迟**：115 网盘的新文件感知有「几分钟」客观延迟（115 最近记录 + CD2 轮询），无法彻底消除。建议在 115 App 开启「最近记录」
- **不做全局扫描**：本服务只做定向刷新。建议同时把飞牛影视自带的「定时扫描」频率调低或关闭，避免两者叠加触发全局遍历
- **敏感信息**：`.env` 含账号密码，已被 `.gitignore` 排除，切勿提交到公开仓库
- **签名密钥**：`secret_string` / `api_key` 是飞牛影视前端的公共常量（所有用户通用，非个人隐私），已内置在脚本里。若飞牛更新前端导致密钥失效，需重新提取（见下方说明）

### 关于签名密钥

`webhook_server.py` 里的 `SECRET_STRING` 和 `API_KEY` 是飞牛影视前端 JS 中写死的公共常量，用于生成 API 请求的 `authx` 签名头。它们不是个人隐私，但属于飞牛的未公开接口参数。

如果飞牛影视更新后接口签名失效（返回 `invalid sign`），需要从飞牛影视前端 JS 重新提取这两个值。方法：浏览器打开飞牛影视网页，`F12` 看加载的 JS 文件，搜索 `authx` 相关的签名逻辑（`secret` 常量 + `api_key`）。

## 文件清单

| 文件 | 说明 |
| --- | --- |
| `webhook_server.py` | 核心服务：接收 CD2 webhook + 定向刷新飞牛影视 |
| `list_libraries.py` | 工具：列印所有媒体库的名称/guid/目录，自动生成配置片段 |
| `get_token.py` | 工具：验证账号密码、打印 token |
| `generate_webhook_toml.py` | 工具：根据 `.env` 生成 CD2 的 `webhook.toml` |
| `.env.example` | 配置模板（复制为 `.env` 后填写） |
| `webhook.toml` | CD2 侧 webhook 配置模板（由脚本生成） |
| `Dockerfile` | Docker 镜像构建文件 |
| `docker-compose.yml` | Docker Compose 部署配置 |
| `.github/workflows/docker-publish.yml` | GitHub Actions：自动构建并推送镜像到 Docker Hub |
| `watch.sh` | 备选方案：inotify 监听本地挂载点（非会员可用） |

## 发布镜像到 Docker Hub（开发者）

项目已配置 GitHub Actions 自动构建推送。如果你 fork 后想发布自己的镜像：

1. **Docker Hub 准备**：注册账号，创建 Access Token（Account Settings → Security → New Access Token，权限选 Read & Write）
2. **GitHub 配置 Secrets**（仓库 Settings → Secrets and variables → Actions）：
   - `DOCKERHUB_USERNAME`：你的 Docker Hub 用户名
   - `DOCKERHUB_TOKEN`：刚创建的 Access Token（**不是登录密码**）
3. **触发构建**：push 到 main 分支、打 `v*` 标签、或在 Actions 页面手动运行 workflow
4. 构建完成后，镜像发布到 `<你的用户名>/fnos-media-auto-ingest:latest`

> 镜像自动构建 `linux/amd64` + `linux/arm64` 双架构。

## 备选方案：inotify 监听（非 CD2 会员）

如果你不是 CD2 会员，无法用 webhook，可以用 `watch.sh` 监听 CD2 挂载到本地的目录，文件变动后调用飞牛影视扫描接口。需在宿主机安装 `inotify-tools`，详见 `watch.sh` 顶部的注释。

## 免责声明

本项目仅供个人学习和技术研究使用，请勿用于非法用途。使用本工具时请遵守相关法律法规和飞牛、CloudDrive2 的服务条款。
