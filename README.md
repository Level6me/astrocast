# AstroCast（星象播报）

**AstroCast** 是一款面向个人与摄影/观星爱好者的 **天文气象实时观测与智能推送引擎**。项目融合了全球 NOAA GFS 0.25° 数值天气模式、Open-Meteo 气象与空气质量数据、太阳光路物理霞光模型、空间天气（NOAA SWPC）、空间站轨道预报（CelesTrak）、台风与准实时地震速报（CENC / USGS），并原生对接开源推送服务 **[Poster](https://github.com/Level6me/poster)**（`poster.push.v1` 协议），实现 7×24 小时自动监测、活跃期静默原地刷新与精细化时段推送。

---

## 核心特性

### 1. 全球混合气象视界（Web 看板）
- **交互式全球气象地图**：基于 MapLibre GL + WebGL/Canvas，支持降雪、降水、气温、风速、积雪、海平面气压热力图层，以及流体风场粒子动画与 48 小时逐 3 小时时间轴回放。
- **中国气象局（CMA）标准分级**：统一按国标对 24 小时降雨/降雪量、大风、寒潮、强对流（CAPE）、大雾、冰雹与沙尘分级研判。
- **城市订阅与多维实况**：支持全球任意城市/区县/经纬度检索与订阅，展示逐小时预报、15 天趋势、空气质量（AQI / PM2.5 / PM10 / 臭氧 / 沙尘）及恶劣天气过程追踪。

### 2. 天文与自然奇观评估引擎
- **朝霞 / 晚霞出片预测（`glow_engine.py`）**：基于太阳高度角与远方云层光路物理模型计算朝晚霞出片评分，提前提醒最佳拍摄窗口。
- **天文观星与月相（`astro_engine.py`）**：综合总云量、高/中/低云层透光率、大气视宁度（边界层风切变）、湿度露点与月光干扰，输出夜间观星指数与常见天象日程。
- **地磁极光与太阳耀斑（`astro_engine.py` / `space_events_engine.py`）**：接入 NOAA SWPC 实时 Kp 指数、3 日地磁预报、G/R/S 空间天气等级与 GOES X 射线耀斑监测。
- **空间站过境预报（`space_events_engine.py`）**：实时拉取 CelesTrak TLE 轨道根数，预报 **中国空间站（天宫 CSS）** 与 **国际空间站（ISS）** 未来 48 小时过境国内地区及本地可见仰角、方位与精确起止时刻。
- **全国高山奇观榜（`scenic_engine.py`）**：计算本地及全国代表性高山的 **云海、日照金山、雾凇、赏雪** 指数并生成 Top 5 榜单。

### 3. 自然灾害与准实时监测
- **15 天恶劣天气与短临突变预警**：自动识别强降雪、暴雨、剧烈降温、大风、重污染与强对流过程，追踪过程起止与累计量。
- **热带气旋 / 台风追踪**：基于 GDACS 全球热带气旋事件，计算距订阅城市警戒半径与实时路径动态。
- **准实时地震速报（`quake_engine.py`）**：双源融合 **中国地震台网（CENC，含港澳台地区实时地震活动）** 与 **USGS 全球地震数据**，支持本地半径震感烈度估算、中国区震级阈值与全球强震阈值独立触发。

### 4. Poster 智能推送中心（11 大模块 × 精细化控制）
深度集成 **[Poster](https://github.com/Level6me/poster)**（`poster.push.v1`）：
- **11 个独立推送模块**：实时天气卡、每日早晚简报、GFS 模式公报、短临天气预警、15 天恶劣天气追踪、台风动态、地震速报、朝晚霞提醒、天文观星、空间站过境、地磁极光与全国奇观榜。
- **活跃期静默原地刷新**：利用 Poster 卡片 key 原地更新机制，在事件活跃期内自动静默更新卡片数据（不重复打扰响铃）。
- **分频道自动路由**：支持按类型自动归入对应二级子频道，互不干扰。
- **全局与分模块推送时段**：支持跨午夜安静时段（静音/延迟策略）与紧急告警（如强震/高级别预警）穿透，每个模块均支持独立通知等级（`auto / passive / active / timeSensitive / critical`）与专属阈值配置。

---

## 数据源说明

所有上游数据均来自公开免费接口，无需额外付费 API Key：

| 领域 | 数据源 |
| :--- | :--- |
| 全球数值气象模式 | NOAA GFS 0.25° GRIB2（AWS Open Data / NOMADS） |
| 城市天气与空气质量 | Open-Meteo Forecast & Air Quality API |
| 地磁极光与太阳耀斑 | NOAA Space Weather Prediction Center (SWPC) |
| 空间站轨道（天宫 / ISS） | CelesTrak GP/TLE |
| 台风 / 热带气旋 | GDACS API |
| 地震速报（中国含港澳台 / 全球） | CENC（via Wolfx） & USGS Earthquake Hazards Program |

---

## 快速开始

### 环境要求
- Python 3.11+（推荐 3.12）
- 系统库 `libeccodes0`（用于解析 NOAA GFS GRIB2 气象切片）

```bash
# Ubuntu / Debian 安装 eccodes 系统依赖
sudo apt-get update && sudo apt-get install -y libeccodes0
```

### 本地启动

```bash
git clone https://github.com/Level6me/astrocast.git
cd astrocast

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 默认监听 0.0.0.0:8080，可通过 PORT 环境变量调整
PORT=8080 ./run.sh
```

启动后在浏览器访问 `http://127.0.0.1:8080`。

### systemd 生产部署示例

```ini
[Unit]
Description=AstroCast Astronomy & Weather Web Application
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/astrocast
Environment=HOST=0.0.0.0
Environment=PORT=8096
ExecStart=/opt/astrocast/.venv/bin/python -m uvicorn backend.app:app --host 0.0.0.0 --port 8096 --workers 1
Restart=on-failure
RestartSec=5
MemoryMax=320M
CPUQuota=60%

[Install]
WantedBy=multi-user.target
```

---

## 对接 Poster 推送

1. 部署并获取你的 [Poster](https://github.com/Level6me/poster) 服务地址与设备推送密钥（`pst_...`）。
2. 打开 AstroCast 页面底部 **「推送」→「连接与记录」**，填写：
   - **Poster 服务地址**（如 `https://poster.example.com`）
   - **推送密钥**（`pst_...`，服务端落盘存储且接口自动脱敏）
   - **主频道 Slug**（默认 `weather`）
3. 点击顶部 **「保存配置」** 并开启 **「自动推送」**，可随时点击各模块 **「试推」** 或顶部 **「全形态预览」** 验证效果。

---

## 目录结构

```text
astrocast/
├── backend/
│   ├── app.py                  # FastAPI 主入口、REST 接口与后台调度生命周期
│   ├── config.py               # 目录与调度周期配置
│   ├── gfs_pipeline.py         # NOAA GFS 0.25° GRIB2 下载与纹理切片管线
│   ├── open_meteo.py           # Open-Meteo 气象 / AQI / 地理编码服务
│   ├── weather_standards.py    # CMA 国标气象分级与强对流研判
│   ├── storm_tracker.py        # 15 天恶劣天气过程跟踪引擎
│   ├── glow_engine.py          # 物理光路朝晚霞出片预测引擎
│   ├── astro_engine.py         # 天文观星与地磁极光引擎
│   ├── space_events_engine.py  # 天宫/ISS 过境、太阳耀斑与台风引擎
│   ├── quake_engine.py         # 中国(含港澳台)与全球准实时地震速报引擎
│   ├── scenic_engine.py        # 全国高山云海/日照金山/雾凇/赏雪榜单引擎
│   ├── poster_bridge.py        # Poster poster.push.v1 推送编排与调度器
│   └── map_snapshot.py         # 推送卡片附带气象底图快照生成
├── frontend/
│   ├── index.html              # 主页面（地图 / 实况 / 订阅 / 推送 / 偏好设置）
│   ├── css/weather.css         # 界面样式（支持浅色/深色/自动主题）
│   └── js/                     # 前端状态管理与 MapLibre / 粒子风场引擎
├── tests/                      # 后端核心引擎与推送逻辑单元测试
├── requirements.txt
└── run.sh
```

---

## 安全与部署提示

- 运行时持久化数据默认存放在 `data/` 目录（已在 `.gitignore` 中排除），请勿将其提交至公共仓库。
- 当前应用默认面向个人自建场景，配置与订阅接口本身未内置登录鉴权；**如需公网暴露，强烈建议在反向代理层（Nginx / OpenResty / Caddy / Cloudflare Access / Keycloak SSO）配置访问认证**，避免推送配置与订阅城市信息被未授权访问或修改。
- 地震速报模块基于公开台网准实时数据，**不可替代手机系统或地震局官方秒级地震预警（EEW）**。
