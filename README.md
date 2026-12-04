<h1 align="center">axdata-tick-api-adapter</h1>

<p align="center">
  <strong>基于 AxData 的 Tick Stock Panel 行情适配器</strong>
</p>

<p align="center">
  <a href="https://github.com/mynameisbreak/axdata-tick-api-adapter"><img alt="GitHub" src="https://img.shields.io/badge/GitHub-axdata--tick--api--adapter-0969da"></a>
  <a href="https://github.com/electkismet/AxData"><img alt="Upstream AxData" src="https://img.shields.io/badge/上游-AxData-2ea043"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white">
  <a href="./LICENSE"><img alt="Research-Only" src="https://img.shields.io/badge/协议-Research--Only-6f42c1"></a>
</p>

## 项目简介

**axdata-tick-api-adapter** 在 AxData API 服务中嵌入 `/tick/*` 路由，为 [tick-stock-panel](https://github.com/waditu/tick-stock-panel) 提供兼容的行情数据接口。所有数据通过 `AxDataClient` 本地模式直接读取 AxData 数据目录，无需独立部署额外服务。

### 端点一览

| 端点 | 方法 | 说明 | 数据源 |
|------|------|------|--------|
| `/tick/health` | GET | 健康检查 | — |
| `/tick/realtime` | GET | 实时行情快照 | `stock_realtime_snapshot_tdx` |
| `/tick/daily` | GET | 日 K 线 | AxData `daily` 核心表 |
| `/tick/minute` | GET | 分时逐笔数据 | `stock_intraday_sina` |
| `/tick/adj_factor` | GET | 复权因子 | AxData `adj_factor` 核心表 |
| `/tick/depth5` | GET | 盘口深度（买一/卖一） | `stock_realtime_snapshot_tdx` |
| `/tick/financial` | GET | 财务报表 | `stock_financial_report_sina` |
| `/tick/trade_cal` | GET | 交易日历 | AxData `trade_cal` 核心表 |
| `/tick/stock_basic` | GET | 股票基础信息 | AxData `stock_basic_exchange` 核心表 |

### 快速启动

```bash
# 启动 API（端口 8666，含 /tick/* 路由）
python3 -m uvicorn apps.api.main:app --host 0.0.0.0 --port 8666

# 启动 Web 控制台（端口 8667）
cd apps/web && npm run dev
```

验证端点：

```bash
curl http://127.0.0.1:8666/tick/health
# {"status":"ok","backend":"axdata-sdk","provider":"axdata-tick-adapter"}
```

### AI 辅助部署提示词

将下方整段提示词复制给你的 AI 编程助手（Trae / Claude Code / Cursor 等），即可自动完成部署与验证；完整步骤与故障判定见 [`docs/deploy-ai-prompt.md`](./docs/deploy-ai-prompt.md)。

```text
请帮我部署 axdata-tick-api-adapter（AxData tick 行情适配器），严格按以下步骤执行：

1. 环境准备：Python 3.11+（Windows 用 py -3.11）。安装依赖：
   python3 -m pip install -e ".[dev]"
   python3 -m pip install -e "libs/axdata_core[cli]"
2. 启动 API（端口 8666，含 /tick/* 路由），并保持后台常驻：
   nohup python3 -m uvicorn apps.api.main:app --host 0.0.0.0 --port 8666 > /tmp/axdata-api.log 2>&1 &
   Windows PowerShell 用：Start-Process -WindowStyle Hidden -FilePath py -ArgumentList "-3.11","-m","uvicorn","apps.api.main:app","--host","0.0.0.0","--port","8666"
3. 验证（必须实际执行 curl 并确认返回，不要跳过）：
   curl http://127.0.0.1:8666/tick/health
   预期返回：{"status":"ok","backend":"axdata-sdk","provider":"axdata-tick-adapter"}
4. 若 /tick/health 返回 {"detail":"Not Found"}，说明 8666 端口被其它服务占用
   （uvicorn 启动时会报 address already in use 并退出，该报错容易被忽略）。
   用 ss -tlnp | grep 8666（Windows: netstat -ano | findstr 8666）找到占用进程，
   停掉后重新启动本项目，或改用其它端口并同步修改 tick-stock-panel.yaml 的 url。
5. 如需接入 tick-stock-panel：仅当面板 data/data_sources/axdata_source.yaml 不存在时，
   才将本仓库 tick-stock-panel.yaml 复制为该文件（已存在则不得覆盖，其中是用户定制的 URL/auth），
   并把 url 的 host 替换为实际部署地址。
   注意：面板在 Linux Docker 中运行时，host 不能用 localhost 或 host.docker.internal，
   要用宿主机实际 IP（如 192.168.x.x）；升级面板或重新部署本项目时均不得覆盖已有
   axdata_source.yaml，升级后 diff 备份核对未被重置。
6. 数据目录为 data_root 下的 data/（默认取本仓库 data/）；仅有样本数据时面板显示有限属预期。
7. 部署完成后输出各项验证命令的实际结果，未验证通过前不要宣布完成。
更多判定规则见 docs/deploy-ai-prompt.md 的【故障判定】章节。
```

### tick-stock-panel 自定义数据源配置

本仓库提供 [`tick-stock-panel.yaml`](./tick-stock-panel.yaml)，符合 [tick-stock-panel 自定义数据源规范](https://github.com/shy3130/tick-stock-panel/blob/main/docs/custom-data-source.md)。接口形态对齐 [eltdx-tick-adapter](https://github.com/mynameisbreak/eltdx-tick-adapter)：`realtime` 为 GET 全市场快照，其余为 POST 批量端点（`symbols` + `start_time`/`end_time`）。

**使用步骤**：

1. 下载本仓库的 `tick-stock-panel.yaml`；
2. 放到 tick-stock-panel 的 `data/data_sources/` 目录（Docker 部署时对应容器内 `/app/data/data_sources/`）；
3. 在面板『设置 → 数据源』点击『重新加载』；
4. 按需将文件中 `url` 的 host 替换为实际部署地址。

**配置覆盖的数据集**（全部 7 个）：

| 数据集 | 端点 | 方式 | 说明 |
|--------|------|------|------|
| `realtime` | `/tick/realtime` | GET 全市场快照 | stock_basic 全代码 + 逐标的快照聚合 |
| `daily` | `/tick/daily` | POST 批量 | 逐标的查询后按日期区间过滤 |
| `adj_factor` | `/tick/adj_factor` | POST 批量 | 复权因子 |
| `minute` | `/tick/minute` | POST 批量 | 分时数据聚合为 1 分钟 OHLC |
| `full_minute` | `/tick/full_minute` | POST 批量 | 同 minute |
| `financial` | `/tick/financial` | POST 批量 | 财务报表 |
| `depth5` | `/tick/depth5` | POST 批量 | 快照买一/卖一档组装 asks/bids（AxData 快照无二至五档） |

**部署前校验与标准部署流程**：

- 配置校验脚本：`python3 scripts/validate_panel_config.py tick-stock-panel.yaml`（内置面板必填字段规则，部署前预检，避免校验静默失败）
- AI 部署提示词：[`docs/deploy-ai-prompt.md`](./docs/deploy-ai-prompt.md)（标准部署步骤与验证命令，可直接投喂 AI 助手执行部署）

**上游同步**：

- 同步脚本：`python scripts/sync_upstream.py`（默认只检查，`--apply` 才写入；`--offline` 使用本地已有的 `upstream/main`）
- 当前同步点：AxData `f8ce3ce`（v0.1.4，2026-09-16），记录在 `.upstream-sync.json`
- 冲突策略：三方比较（baseline / 本地 / 上游）后，本地适配层（`/tick/*`、面板配置、部署脚本、README）与上游同改的文件只报告不覆盖，人工合并后重跑

### tick-stock-panel 数据源插件（进程内，无需 HTTP 服务）

除 HTTP 适配层外，本仓库还提供面板原生**数据源插件** [`integrations/tick-panel/axdata_tick/`](./integrations/tick-panel/axdata_tick/)：面板后端以 `runtime: python` 在自身进程内加载 Provider，直接调用 `axdata_core.request_interface`（导入失败才回退 `AxDataClient`），**不需要再起 uvicorn，也不需要 `tick-stock-panel.yaml` 里的远程 `url`**。

| 对比 | HTTP 适配器（`/tick/*`） | 数据源插件 `axdata_tick` |
|------|--------------------------|--------------------------|
| 部署形态 | 独立进程 + 面板远程调用 | 面板进程内加载 |
| 依赖 | 适配器进程装 AxData | **面板后端环境**装 `axdata` |
| 精度 | depth5 仅买一/卖一 | 真五档 `stock_order_book_tdx` |
| 适用范围 | 跨机/跨容器共享行情 | 单机或同容器部署 |

**安装前提**：把 `axdata_core` 与 TDX 源包 `axdata_source_tdx` 放进面板后端环境（外部插件不会自动安装依赖）。通达信接口全部由 `axdata_source_tdx` 提供，缺它时只有 `financial` 可用；`adj_factor` 另需 AxData 本地数据仓已同步该表。

- 标准 Python 后端：`pip install "axdata>=0.1.4"`。
- 冻结宿主（PyInstaller 桌面版，如 `D:\TSP`）：`python integrations/tick-panel/deploy_frozen_host.py "D:/TSP/_internal"`，脚本会复制三个纯 Python 包并补 `.dist-info`（否则 entry point 发现不到 TDX Provider）。

**安装方式**：

- 目录式：`integrations/tick-panel/axdata_tick/` 复制为面板 `data/plugins/axdata_tick/`，重启后端；
- ZIP 式：`python integrations/tick-panel/build_zip.py`（`plugin.yaml` 在 ZIP 根目录），面板「数据源插件 → 上传插件」安装后**重启后端**生效。

**支持数据集**：`daily`、`adj_factor`、`minute`、`realtime`、`depth5`、`financial`；单位口径与实现细节见 [插件 README](./integrations/tick-panel/axdata_tick/README.md)（`volume` 手、`amount` 元、`change_pct` 小数制、`datetime` 北京墙钟 naive）。

**离线验证**：

```bash
python -m pytest tests/test_axdata_tick_plugin_provider.py -q   # 26 项契约测试，不依赖网络与 Key
```

> 源码放在 `integrations/` 而非 `plugins/`：本仓 `.gitignore` 把 `plugins/**` 视为运行时安装目录整体忽略。

---

## 附：上游 AxData 项目说明



  ·
  <a href="https://electkismet.github.io/AxData/interfaces/">接口一览</a>
  ·
  <a href="https://pypi.org/project/axdata/">PyPI</a>
</p>

<p align="center">
  <a href="https://github.com/electkismet/AxData/actions/workflows/ci.yml"><img alt="检查通过" src="https://img.shields.io/badge/检查-通过-2ea043"></a>
  <a href="https://pypi.org/project/axdata/"><img alt="PyPI axdata" src="https://img.shields.io/pypi/v/axdata?label=PyPI&color=0969da"></a>
  <a href="https://electkismet.github.io/AxData/"><img alt="文档站" src="https://img.shields.io/badge/文档站-接口文档-0969da"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white">
  <a href="./LICENSE"><img alt="Research-Only" src="https://img.shields.io/badge/协议-Research--Only-6f42c1"></a>
</p>

![AxData 界面预览](docs/assets/axdata-readme-banner.png)

<p align="center">
  <a href="https://api.astlane.com/">
    <img alt="Astlane token 赞助方" src="docs/assets/astlane-sponsor.svg" width="860">
  </a>
</p>

## 项目简介

> AxData 是一个 **开源量化数据库框架**，将 `数据源接口`、`采集任务`、`开放文件存储`、`本地查询`、`插件管理`、`Python SDK`、`HTTP API` 和 `Web 控制台` 集合在同一个可扩展的数据平台里。
>
> 项目主要面向 **个人量化研究**、**本地数据管理** 和 **数据源插件开发**。

本项目前身为 `eltdx`，因此当前主要数据源和基础采集能力优先围绕通达信体系建设；同时默认数据源能力覆盖交易所、通达信、通达信扩展行情、巨潮、腾讯财经、新浪财经、东方财富、财联社、开盘红等公开源接口。由于接口目录会持续扩展，默认采集插件只内置少量稳定示例；有长期入库需求的接口，可以按数据源插件或采集器插件规范自行编写。欢迎开发者通过 AXP 分享插件，或提交 PR 将成熟数据源或采集器合并进项目。

## 致谢与使用声明

> [!IMPORTANT]
> 本项目仅是一个开源量化数据库框架，数据接口部分基于互联网公开信息搜集整理。项目不提供商业数据服务，也不代表任何第三方数据源、网站或开源项目的授权。

感谢以下开源项目为本项目的数据源接口研究和实现提供参考：

| 参考项目 | 主要参考方向 |
| --- | --- |
| [rainx/pytdx](https://github.com/rainx/pytdx) | TDX 协议研究和 Python 实现 |
| [akfamily/akshare](https://github.com/akfamily/akshare) | 巨潮、腾讯财经、新浪财经等公开财经数据接口整理 |
| [fleetinglife/levistock](https://github.com/fleetinglife/levistock) | 东方财富、财联社、开盘红等 A 股公开数据接口整理 |

**完整使用边界**

1. 本项目代码按 AxData Research-Only License 提供，主要面向个人学习、协议研究和非商业研究场景。
2. 本项目仅是一个开源量化数据库框架，其中数据接口部分基于互联网公开信息搜集、整理和适配。
3. 本项目不提供任何商业数据服务，也不对任何第三方数据的商业使用作出授权。通过本项目访问或获取第三方数据的，用户需自行确认并遵守对应网站、数据源、开源项目或服务协议；因商业使用、付费服务、生产服务、转售或其他用途产生的风险与责任由使用者自行承担。
4. 对第三方服务器或服务的访问，用户需自行遵守相关法律法规、数据源条款及服务协议。
5. 请勿将本项目用于侵犯他人权益、违反监管规定、绕过访问限制或滥用第三方服务的行为。

代码授权见 [LICENSE](LICENSE)；第三方项目、第三方网站和第三方数据源仍归其各自权利人所有，并适用其各自许可证、条款和规则。

## 快速开始

推荐先安装 **完整项目 + Web 控制台**。这一种方式会拉取源码，并准备 Python SDK、CLI、API 和 Web 控制台。

**一行命令安装完整项目**

Windows PowerShell：

```powershell
git clone https://github.com/electkismet/AxData.git AxData; cd AxData; powershell -ExecutionPolicy Bypass -File .\scripts\bootstrap.ps1
```

macOS / Linux：

```bash
git clone https://github.com/electkismet/AxData.git AxData && cd AxData && bash scripts/bootstrap.sh
```

**启动本地 API 和 Web**

Windows PowerShell：

```powershell
.\.venv\Scripts\python -m uvicorn apps.api.main:app --host 127.0.0.1 --port 8666 --reload
npm run dev:web
```

macOS / Linux：

```bash
./.venv/bin/python -m uvicorn apps.api.main:app --host 127.0.0.1 --port 8666 --reload
npm run dev:web
```

**打开 Web 控制台**

```text
http://127.0.0.1:8667
```

完整项目需要本机先具备 3 个运行环境：

| 环境 | 用途 |
| --- | --- |
| Git | 拉取 AxData 源码 |
| Python 3.11+ | 运行 SDK、CLI、API 和后端服务 |
| Node.js 22.12+ 或更新 LTS | 运行和构建 Web 控制台 |

<details>
<summary><strong>运行环境安装示例</strong></summary>

Windows PowerShell：

```powershell
winget install --id Git.Git -e
winget install --id Python.Python.3.12 -e
winget install --id OpenJS.NodeJS.LTS -e
```

macOS Homebrew：

```bash
brew install git python@3.12 node
```

Ubuntu / Debian：

```bash
sudo apt update
sudo apt install -y git python3 python3-venv python3-pip curl ca-certificates
```

Ubuntu / Debian 自带的 `nodejs` 版本可能偏旧；如果 `node --version` 低于 `22.12`，请从 Node.js 官网、NodeSource、nvm/fnm 或系统软件源安装更新的 Node.js。

</details>

如果只需要在脚本、Notebook 或命令行里使用 Python SDK/CLI，可以直接安装 Python 包：

```powershell
pip install axdata
```

`pip install axdata` 面向 Python SDK 和 CLI 使用，会安装 AxData Python 主包、核心依赖，以及随包提供的数据源能力。完整 Web 控制台、接口文档、本地 API 服务和前端源码请使用上面的完整项目安装方式。

**升级现有安装**

通过 PyPI 安装的 Python 包：

```powershell
python -m pip install --upgrade axdata
```

通过源码安装的完整项目，请在项目目录运行：

Windows PowerShell：

```powershell
git pull --ff-only
powershell -ExecutionPolicy Bypass -File .\scripts\bootstrap.ps1
```

macOS / Linux：

```bash
git pull --ff-only
bash scripts/bootstrap.sh
```

## 核心能力

| 能力 | 说明 |
| --- | --- |
| <kbd>数据源插件</kbd> | 提供接口目录、参数字段、真实样例和源端临时请求能力。 |
| <kbd>采集器插件</kbd> | 将需要长期保存的数据写入本地 Parquet 数据资产。 |
| <kbd>本地数据层</kbd> | `raw -> staging -> core -> factor`，以 Parquet 作为事实源。 |
| <kbd>统一查询</kbd> | DuckDB、Python SDK、CLI、HTTP API 和 Web 使用同一套契约。 |
| <kbd>AXP 分享</kbd> | 数据源接口、采集器和 Web 内容跟随插件声明，可安装、导出和分享。 |

## Python SDK

本地模式默认直接读取当前机器的数据目录和本机插件，不需要先启动 HTTP 服务。

```python
import axdata as ax

client = ax.AxDataClient()

stocks = client.stock_basic_exchange(
    exchange="SSE",
    fields=["instrument_id", "name", "region", "company_full_name"],
)

quote = client.call(
    "stock_realtime_snapshot_tdx",
    code="000001.SZ",
    fields=["instrument_id", "last_price", "change_pct"],
)
```

`client.call(...)` 默认只请求源端一次，不创建采集任务，也不写入本地数据层。需要远程调用时，可连接已启动的 AxData API：

```python
import axdata as ax

remote = ax.AxDataClient(api_base="http://192.168.1.20:8666")
stocks = remote.stock_basic_exchange(exchange="SZSE", fields=["instrument_id", "name", "list_date"])
```

## 界面预览

### 接口目录与字段说明

![AxData 接口目录与字段说明](docs/assets/axdata-interface-catalog.png)

<details>
<summary>展开更多界面截图</summary>

### 开始页与架构边界

![AxData 开始页架构总览](docs/assets/axdata-start-overview.png)

### 采集任务

![AxData 采集任务页面](docs/assets/axdata-collector-task.png)

### 插件管理

![AxData 插件管理页面](docs/assets/axdata-plugin-management.png)

</details>

## 采集与本地数据

AxData 的稳定数据资产以 Parquet 为事实源。采集任务会记录任务、运行、输出路径、行数、字段、日期范围、质量状态、日志和错误分类。

```powershell
.\.venv\Scripts\axdata data list
.\.venv\Scripts\axdata data inspect daily
.\.venv\Scripts\axdata data preview daily --limit 20
.\.venv\Scripts\axdata query daily --symbol 000001.SZ --start 20240101 --end 20240131 --limit 100
```

当前默认采集器目录为 TDX 8 个独立采集器，主要用于验证采集链路、提供基础示例和覆盖常用核心数据。默认任务保持小样本参数，不会一键全市场重采。更多接口可以按同一套采集器规范扩展为独立采集器插件。

## 插件体系

AxData 插件是本地安装、本地启用、本地运行的 Python 扩展包。

| 文件 | 作用 |
| --- | --- |
| `axdata-provider.json` | 数据源 Provider 插件，提供接口目录和源端临时请求。 |
| `axdata-plugin.json` | 多能力插件或采集器插件，提供采集器声明、运行入口、输出数据集等能力。 |
| `.axp` | 本地安装信封，可包含 wheel、manifest、README、LICENSE、checksum 和依赖 wheels。 |

数据源插件和采集器插件可以独立存在：只想提供临时查询时写数据源插件；需要写入本地数据库时再写采集器插件。成熟插件可以导出为 AXP 分享给其他 AxData 用户，也可以提交 PR 合并到项目内置插件中。

```powershell
.\.venv\Scripts\axdata plugin list --json
.\.venv\Scripts\axdata plugin installed --json
.\.venv\Scripts\axdata plugin collectors --json
.\.venv\Scripts\axdata plugin axp-preview C:\path\to\plugin.axp --json
.\.venv\Scripts\axdata plugin axp-install C:\path\to\plugin.axp --json
```

插件卸载不会删除已采集数据、metadata、任务或 run history，只会让插件贡献的接口、采集器、下载器和任务模板从当前可用能力中消失。

## 真实源小样本检查

默认测试不请求真实网络。真实源小样本检查必须显式启用，并建议写到临时目录。

```powershell
.\.venv\Scripts\python scripts\smoke_real_sources.py --json

.\.venv\Scripts\python scripts\smoke_real_sources.py --run `
  --interfaces tencent_realtime_snapshot `
  --output-dir $env:TEMP\axdata-real-source-smoke `
  --json
```

`pass` 表示真实源返回小样本、写出 Parquet、质量检查通过且 DuckDB 能读回；`skip` 通常表示未安装、未启用、状态异常或未显式运行；`fail` 通常表示网络、上游、参数或限流问题。

## 目录结构

```text
data/
  raw/       上游原始快照
  staging/   标准化中间层
  core/      稳定用户表
  factor/    因子和研究数据
metadata/
  collector/
  manifests/
  quality/
cache/
logs/
plugins/
```

`data/`、`metadata/plugins.json`、`metadata/*.sqlite`、`metadata/*.db`、`cache/`、`logs/` 都是本地运行产物，不应提交。

## 文档

| 用户入口 | 插件开发 |
| --- | --- |
| [快速开始](docs/quickstart.md) | [数据源插件开发](docs/source-provider-development.md) |
| [文档目录](docs/README.md) | [采集器插件开发](docs/collector-plugin-development.md) |
| [架构设计](docs/architecture.md) | [插件协议](docs/plugin-spec.md) |
|  | [AXP 打包与安装](docs/axp-packaging-guide.md) |

## 开发与验证

```powershell
.\.venv\Scripts\python -m pytest -q
npm run lint:web
npm run build:web
.\.venv\Scripts\python -m compileall -q libs\axdata_core apps\api packages\axdata-sdk services scripts tests
```

## 交流

- 交流群：[点击链接加入群聊](https://qm.qq.com/q/zAjpZsvfzy)
