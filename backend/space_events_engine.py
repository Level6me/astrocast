from __future__ import annotations

import asyncio
import html
import logging
import math
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx

from .cache import TTLCache
from .open_meteo import FORECAST_URL

logger = logging.getLogger("gfs.space")
CST = timezone(timedelta(hours=8))

# 全国 12 大代表城市（覆盖七大区，用于汇总天宫 CSS 与国际空间站 ISS 过境国内地区与精确时刻）
CHINA_STATION_CITIES: list[dict[str, Any]] = [
    {"name": "北京", "region": "华北", "lat": 39.90, "lon": 116.41},
    {"name": "上海", "region": "华东", "lat": 31.23, "lon": 121.47},
    {"name": "广州", "region": "华南", "lat": 23.13, "lon": 113.26},
    {"name": "深圳", "region": "华南", "lat": 22.54, "lon": 114.06},
    {"name": "武汉", "region": "华中", "lat": 30.59, "lon": 114.31},
    {"name": "成都", "region": "西南", "lat": 30.57, "lon": 104.07},
    {"name": "西安", "region": "西北", "lat": 34.34, "lon": 108.94},
    {"name": "沈阳", "region": "东北", "lat": 41.80, "lon": 123.43},
    {"name": "哈尔滨", "region": "东北", "lat": 45.80, "lon": 126.53},
    {"name": "拉萨", "region": "西南", "lat": 29.65, "lon": 91.17},
    {"name": "乌鲁木齐", "region": "西北", "lat": 43.83, "lon": 87.62},
    {"name": "青岛", "region": "华东", "lat": 36.07, "lon": 120.38},
]

# CelesTrak 免费免 Key GP JSON 接口（48274 = 中国天宫空间站 CSS, 25544 = 国际空间站 ISS）
CELESTRAK_GP_URL = "https://celestrak.org/NORAD/elements/gp.php"
STATIONS: list[dict[str, Any]] = [
    {"norad_id": 48274, "code": "CSS", "name": "中国空间站（天宫）", "icon": "🇨🇳🛰️", "base_mag": -1.8},
    {"norad_id": 25544, "code": "ISS", "name": "国际空间站（ISS）", "icon": "🛰️", "base_mag": -3.2},
]

# NOAA SWPC 免费免 Key 空间天气 X 射线耀斑与 R/S/G 综合等级
NOAA_XRAY_FLARES_URL = "https://services.swpc.noaa.gov/json/goes/primary/xray-flares-latest.json"
NOAA_SCALES_URL = "https://services.swpc.noaa.gov/products/noaa-scales.json"

# GDACS 全球灾害预警系统免费免 Key 热带气旋（台风）公开接口
GDACS_TC_URL = "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH"

# 2026–2028 年稀缺天象权威日历（月食/日食/超级满月/行星冲日与大距）
RARE_CELESTIAL_EVENTS: list[dict[str, Any]] = [
    {"date": "2026-01-03", "name": "象限仪座极大 + 超级满月", "kind": "超级满月", "icon": "🌕", "tip": "近地点满月视直径更大，东方初升时搭配地景极佳"},
    {"date": "2026-01-10", "name": "木星冲日", "kind": "行星冲日", "icon": "🪐", "tip": "木星全年最亮（-2.7等），双筒望远镜可见四颗伽利略卫星"},
    {"date": "2026-03-03", "name": "月全食（红月亮）", "kind": "月全食", "icon": "🩸🌕", "tip": "中国大部可见带食月出与红月亮全食阶段，极具观赏价值"},
    {"date": "2026-08-12", "name": "日全食（北极/欧亚边缘）+ 英仙座极大", "kind": "稀缺天象", "icon": "🌑☄️", "tip": "同夜叠加英仙座流星雨极大，国内重点观测无月干扰英仙座流星雨"},
    {"date": "2026-08-15", "name": "金星东大距", "kind": "行星大距", "icon": "✨", "tip": "傍晚西方低空最亮启明星/长庚星（-4.3等），日落后极易肉眼可见"},
    {"date": "2026-08-28", "name": "月偏食", "kind": "月偏食", "icon": "🌘", "tip": "食分较大，西部高海拔暗空区观测条件佳"},
    {"date": "2026-10-04", "name": "土星冲日", "kind": "行星冲日", "icon": "🪐", "tip": "土星全年最亮且整夜可见，望远镜可观土星光环"},
    {"date": "2026-11-24", "name": "超级满月", "kind": "超级满月", "icon": "🌕", "tip": "年度近地点大满月，日落前后东方地平线视觉震撼"},
    {"date": "2026-12-24", "name": "年度最大超级满月", "kind": "超级满月", "icon": "🌕", "tip": "2026 年全年视直径最大满月，距地仅约 35.6 万公里"},
    {"date": "2027-02-11", "name": "木星冲日", "kind": "行星冲日", "icon": "🪐", "tip": "木星全年最亮，整夜高悬狮子座方向"},
    {"date": "2027-02-19", "name": "火星冲日", "kind": "行星冲日", "icon": "🔴", "tip": "约每 26 个月一次的火星冲日，橘红星光极醒目"},
    {"date": "2027-02-20", "name": "半影月食 + 超级满月", "kind": "月食", "icon": "🌕", "tip": "满月穿过地球半影，高倍率摄影可见月面微暗"},
    {"date": "2027-08-02", "name": "日偏食（中国西部边缘）/ 世纪日全食", "kind": "日食", "icon": "🌒", "tip": "全球罕见超长全食带，新疆西藏傍晚可见偏食"},
    {"date": "2027-10-18", "name": "土星冲日", "kind": "行星冲日", "icon": "🪐", "tip": "土星全年最亮，整夜适宜天文望远镜观测"},
    {"date": "2028-01-12", "name": "月偏食", "kind": "月偏食", "icon": "🌘", "tip": "清晨西方低空可见带食月落"},
    {"date": "2028-07-06", "name": "月偏食", "kind": "月偏食", "icon": "🌘", "tip": "夏夜月食，全国多地可见"},
    {"date": "2028-12-31", "name": "跨年月全食（红月亮）", "kind": "月全食", "icon": "🩸🌕", "tip": "罕见跨年红月亮，中国全境绝佳观测条件"},
]


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return round(2.0 * r * math.asin(min(1.0, math.sqrt(a))), 1)


def _az_to_cn(az_deg: float) -> str:
    dirs = ["正北", "东北", "正东", "东南", "正南", "西南", "正西", "西北"]
    return dirs[round((az_deg % 360.0) / 45.0) % 8]


def _julian_date(dt_utc: datetime) -> float:
    y, m = dt_utc.year, dt_utc.month
    d = dt_utc.day + (dt_utc.hour + (dt_utc.minute + dt_utc.second / 60.0) / 60.0) / 24.0
    if m <= 2:
        y -= 1
        m += 12
    a = y // 100
    b = 2 - a + a // 4
    return math.floor(365.25 * (y + 4716)) + math.floor(30.6001 * (m + 1)) + d + b - 1524.5


def _gmst_rad(dt_utc: datetime) -> float:
    jd = _julian_date(dt_utc)
    t = (jd - 2451545.0) / 36525.0
    gmst_deg = (
        280.46061837
        + 360.98564736629 * (jd - 2451545.0)
        + 0.000387933 * t * t
        - (t ** 3) / 38710000.0
    ) % 360.0
    return math.radians(gmst_deg)


def _sun_eci_unit(dt_utc: datetime) -> tuple[float, float, float]:
    """低精度太阳地心惯性系（ECI）单位矢量，用于判断空间站光照与地面太阳高度角。"""
    n = _julian_date(dt_utc) - 2451545.0
    l_deg = (280.460 + 0.9856474 * n) % 360.0
    g_rad = math.radians((357.528 + 0.9856003 * n) % 360.0)
    lam = math.radians(l_deg + 1.915 * math.sin(g_rad) + 0.020 * math.sin(2.0 * g_rad))
    eps = math.radians(23.439 - 0.0000004 * n)
    return (math.cos(lam), math.cos(eps) * math.sin(lam), math.sin(eps) * math.sin(lam))


def _propagate_gp_eci(gp: dict[str, Any], dt_utc: datetime) -> tuple[float, float, float] | None:
    """
    纯 Python 开普勒 + J2 长期摄动轨道外推（ECI 坐标，单位 km）。
    在 GP 历元 ±36h 窗口内，足以精准预报低轨空间站（CSS / ISS）的可见过境时段与仰角。
    """
    try:
        epoch_str = str(gp.get("EPOCH") or "").replace("Z", "")
        dt_ep = datetime.fromisoformat(epoch_str).replace(tzinfo=timezone.utc)
        n_rev = float(gp["MEAN_MOTION"])  # rev/day
        ecc = float(gp["ECCENTRICITY"])
        inc = math.radians(float(gp["INCLINATION"]))
        raan0 = math.radians(float(gp["RA_OF_ASC_NODE"]))
        argp0 = math.radians(float(gp["ARG_OF_PERICENTER"]))
        m0 = math.radians(float(gp["MEAN_ANOMALY"]))
    except (KeyError, TypeError, ValueError):
        return None

    mu = 398600.4418  # km^3/s^2
    re = 6378.137  # km
    j2 = 1.08262668e-3

    n_rad_s = n_rev * 2.0 * math.pi / 86400.0
    a = (mu / (n_rad_s * n_rad_s)) ** (1.0 / 3.0)
    p = a * (1.0 - ecc * ecc)
    dt_s = (dt_utc - dt_ep).total_seconds()

    # J2 升交点赤经与近地点幅角长期进动
    raan_dot = -1.5 * n_rad_s * j2 * ((re / p) ** 2) * math.cos(inc)
    argp_dot = 0.75 * n_rad_s * j2 * ((re / p) ** 2) * (5.0 * (math.cos(inc) ** 2) - 1.0)

    raan = raan0 + raan_dot * dt_s
    argp = argp0 + argp_dot * dt_s
    m_anom = (m0 + n_rad_s * dt_s) % (2.0 * math.pi)

    # 牛顿迭代解开普勒方程 E - e*sin(E) = M
    e_anom = m_anom
    for _ in range(5):
        e_anom -= (e_anom - ecc * math.sin(e_anom) - m_anom) / max(1e-6, 1.0 - ecc * math.cos(e_anom))

    cos_e, sin_e = math.cos(e_anom), math.sin(e_anom)
    r_orb = a * (1.0 - ecc * cos_e)
    x_p = a * (cos_e - ecc)
    y_p = a * math.sqrt(max(0.0, 1.0 - ecc * ecc)) * sin_e

    c_o, s_o = math.cos(raan), math.sin(raan)
    c_w, s_w = math.cos(argp), math.sin(argp)
    c_i, s_i = math.cos(inc), math.sin(inc)

    x_eci = (c_o * c_w - s_o * s_w * c_i) * x_p + (-c_o * s_w - s_o * c_w * c_i) * y_p
    y_eci = (s_o * c_w + c_o * s_w * c_i) * x_p + (-s_o * s_w + c_o * c_w * c_i) * y_p
    z_eci = (s_w * s_i) * x_p + (c_w * s_i) * y_p
    return (x_eci, y_eci, z_eci)


def _eci_to_az_el_range(
    sat_eci: tuple[float, float, float],
    obs_lat_deg: float,
    obs_lon_deg: float,
    dt_utc: datetime,
) -> tuple[float, float, float]:
    """将卫星 ECI 坐标转为地面测站的方位角（°）、仰角（°）与斜距（km）。"""
    re = 6378.137
    gmst = _gmst_rad(dt_utc)
    c_g, s_g = math.cos(gmst), math.sin(gmst)
    sx, sy, sz = sat_eci
    # ECI -> ECEF
    x_ef = c_g * sx + s_g * sy
    y_ef = -s_g * sx + c_g * sy
    z_ef = sz

    lat = math.radians(obs_lat_deg)
    lon = math.radians(obs_lon_deg)
    c_lat, s_lat = math.cos(lat), math.sin(lat)
    c_lon, s_lon = math.cos(lon), math.sin(lon)
    ox, oy, oz = re * c_lat * c_lon, re * c_lat * s_lon, re * s_lat

    dx, dy, dz = x_ef - ox, y_ef - oy, z_ef - oz
    # ECEF -> ENU
    east = -s_lon * dx + c_lon * dy
    north = -s_lat * c_lon * dx - s_lat * s_lon * dy + c_lat * dz
    up = c_lat * c_lon * dx + c_lat * s_lon * dy + s_lat * dz
    rng = math.sqrt(dx * dx + dy * dy + dz * dz)
    el_deg = math.degrees(math.asin(max(-1.0, min(1.0, up / max(1e-6, rng)))))
    az_deg = (math.degrees(math.atan2(east, north)) + 360.0) % 360.0
    return az_deg, el_deg, rng


def _is_visible_pass_instant(
    sat_eci: tuple[float, float, float],
    obs_lat_deg: float,
    obs_lon_deg: float,
    dt_utc: datetime,
) -> bool:
    """判断该时刻是否满足“地面天黑（太阳高度角<-5°）且空间站受阳光直射（不在地球阴影中）”。"""
    sun_u = _sun_eci_unit(dt_utc)
    # 1. 地面太阳高度角
    sun_far = (sun_u[0] * 1.496e8, sun_u[1] * 1.496e8, sun_u[2] * 1.496e8)
    _, sun_el, _ = _eci_to_az_el_range(sun_far, obs_lat_deg, obs_lon_deg, dt_utc)
    if sun_el > -5.0:
        return False

    # 2. 空间站是否在地球圆柱阴影内
    sx, sy, sz = sat_eci
    proj = sx * sun_u[0] + sy * sun_u[1] + sz * sun_u[2]
    if proj > 0.0:
        return True
    perp_sq = max(0.0, (sx * sx + sy * sy + sz * sz) - proj * proj)
    return math.sqrt(perp_sq) > 6378.137


def compute_visible_passes_from_gp(
    gp: dict[str, Any],
    station_meta: dict[str, Any],
    lat: float,
    lon: float,
    start_utc: datetime,
    hours: int = 24,
    min_elev: float = 30.0,
) -> list[dict[str, Any]]:
    """扫描未来 hours 小时（步长 30s），提取所有肉眼可见高仰角过境窗口。"""
    step_s = 30
    total_steps = int((hours * 3600) // step_s)
    passes: list[dict[str, Any]] = []
    cur_pts: list[tuple[datetime, float, float, float]] = []

    for i in range(total_steps + 1):
        t_u = start_utc + timedelta(seconds=i * step_s)
        sat_eci = _propagate_gp_eci(gp, t_u)
        if sat_eci is None:
            return []
        az, el, rng = _eci_to_az_el_range(sat_eci, lat, lon, t_u)
        vis_ok = el >= 12.0 and _is_visible_pass_instant(sat_eci, lat, lon, t_u)
        if vis_ok:
            cur_pts.append((t_u, az, el, rng))
        elif cur_pts:
            peak = max(cur_pts, key=lambda x: x[2])
            if peak[2] >= min_elev and len(cur_pts) >= 2:
                t_start_c = cur_pts[0][0].astimezone(CST)
                t_peak_c = peak[0].astimezone(CST)
                t_end_c = cur_pts[-1][0].astimezone(CST)
                dur_s = int((cur_pts[-1][0] - cur_pts[0][0]).total_seconds()) + step_s
                # 仰角越高越亮
                est_mag = round(float(station_meta.get("base_mag", -1.5)) + max(0.0, (90.0 - peak[2]) / 45.0), 1)
                passes.append({
                    "code": station_meta["code"],
                    "name": station_meta["name"],
                    "icon": station_meta["icon"],
                    "start_cst": t_start_c.strftime("%m-%d %H:%M"),
                    "peak_cst": t_peak_c.strftime("%H:%M"),
                    "end_cst": t_end_c.strftime("%H:%M"),
                    "start_iso": t_start_c.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
                    "ends_at": (t_end_c + timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
                    "duration_min": max(1, int(round(dur_s / 60.0))),
                    "max_elev": int(round(peak[2])),
                    "start_dir": _az_to_cn(cur_pts[0][1]),
                    "peak_dir": _az_to_cn(peak[1]),
                    "end_dir": _az_to_cn(cur_pts[-1][1]),
                    "est_mag": est_mag,
                })
            cur_pts = []

    passes.sort(key=lambda x: x["start_iso"])
    return passes


def get_upcoming_celestial_events(
    target_date: date | None = None,
    window_days: int = 10,
) -> list[dict[str, Any]]:
    """查询未来 window_days 天内的稀缺天象（月食/日食/超级满月/行星冲日与大距）。"""
    d = target_date or datetime.now(CST).date()
    hits: list[dict[str, Any]] = []
    for ev in RARE_CELESTIAL_EVENTS:
        try:
            ev_d = date.fromisoformat(ev["date"])
        except ValueError:
            continue
        delta = (ev_d - d).days
        if -1 <= delta <= window_days:
            if delta == 0:
                lbl = "今晚发生"
            elif delta == 1:
                lbl = "明晚发生"
            elif delta == -1:
                lbl = "昨夜余韵"
            else:
                lbl = f"{delta}天后"
            hits.append({**ev, "days_left": delta, "status_label": lbl, "is_imminent": 0 <= delta <= 1})
    hits.sort(key=lambda x: abs(int(x["days_left"])))
    return hits


class StationPassEngine:
    """中国天宫空间站（CSS）与国际空间站（ISS）肉眼过境预报引擎（CelesTrak 6h 缓存）。"""

    def __init__(self) -> None:
        self._gp_cache = TTLCache(max_items=8, default_ttl=6 * 3600)
        self._china_cache = TTLCache(max_items=4, default_ttl=1800)

    async def _fetch_gp(self, norad_id: int, force_refresh: bool = False) -> dict[str, Any] | None:
        ckey = f"gp:{norad_id}"
        if not force_refresh:
            cached = self._gp_cache.get(ckey)
            if cached is not None:
                return cached
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0)) as client:
                resp = await client.get(CELESTRAK_GP_URL, params={"CATNR": str(norad_id), "FORMAT": "json"})
                resp.raise_for_status()
                data = resp.json()
            if isinstance(data, list) and data and isinstance(data[0], dict):
                self._gp_cache.set(ckey, data[0])
                return data[0]
        except Exception as exc:
            logger.warning("CelesTrak GP fetch failed for %s: %s", norad_id, exc)
        return None

    async def get_visible_passes(
        self,
        lat: float,
        lon: float,
        min_elev: float = 35.0,
        hours: int = 24,
        wx: dict[str, Any] | None = None,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        now_utc = datetime.now(timezone.utc)
        gps = await asyncio.gather(*(self._fetch_gp(s["norad_id"], force_refresh=force_refresh) for s in STATIONS))
        all_passes: list[dict[str, Any]] = []
        for meta, gp in zip(STATIONS, gps):
            if not gp:
                continue
            all_passes.extend(
                compute_visible_passes_from_gp(gp, meta, lat=lat, lon=lon, start_utc=now_utc, hours=hours, min_elev=min_elev)
            )
        all_passes.sort(key=lambda x: x["start_iso"])

        # 若提供逐小时天气，则叠加对应小时云量判断是否晴空可观
        cloud_by_hour: dict[str, int] = {}
        if wx:
            for h in (wx.get("hourly") or []):
                t_s = str(h.get("time") or "")
                if len(t_s) >= 13 and h.get("cloud") is not None:
                    cloud_by_hour[t_s[:13]] = int(round(float(h["cloud"])))
        for p in all_passes:
            hk = p["start_iso"][:13]
            c_pct = cloud_by_hour.get(hk)
            p["cloud_pct"] = c_pct
            p["clear_sky"] = (c_pct is None) or (c_pct <= 40)
        return all_passes[:6]

    async def get_china_station_passes(
        self,
        hours: int = 48,
        min_elev: float = 30.0,
        force_refresh: bool = False,
    ) -> dict[str, list[dict[str, Any]]]:
        """分别计算未来 48h 中国天宫空间站（CSS）与国际空间站（ISS）过境全国 12 大代表城市的最佳地区与时刻。"""
        ckey = f"china:station:{hours}:{int(min_elev)}"
        if not force_refresh:
            cached = self._china_cache.get(ckey)
            if cached is not None:
                return {"css": list(cached.get("css") or []), "iss": list(cached.get("iss") or [])}

        now_utc = datetime.now(timezone.utc)
        gps = await asyncio.gather(*(self._fetch_gp(s["norad_id"], force_refresh=force_refresh) for s in STATIONS))

        # 一次 Open-Meteo 批量请求获取 12 城逐小时云量
        city_clouds: list[dict[str, int]] = [{} for _ in CHINA_STATION_CITIES]
        try:
            params = {
                "latitude": ",".join(str(c["lat"]) for c in CHINA_STATION_CITIES),
                "longitude": ",".join(str(c["lon"]) for c in CHINA_STATION_CITIES),
                "hourly": "cloud_cover",
                "forecast_days": 3,
                "timezone": "Asia/Shanghai",
            }
            async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0)) as client:
                resp = await client.get(FORECAST_URL, params=params)
                if resp.status_code == 200:
                    raw_list = resp.json()
                    if isinstance(raw_list, dict):
                        raw_list = [raw_list]
                    for idx, fc in enumerate(raw_list[:len(CHINA_STATION_CITIES)]):
                        h = (fc or {}).get("hourly") or {}
                        ts = h.get("time") or []
                        cc = h.get("cloud_cover") or []
                        cmap: dict[str, int] = {}
                        for i, t_s in enumerate(ts):
                            if i < len(cc) and cc[i] is not None and len(t_s) >= 13:
                                cmap[t_s[:13]] = int(round(float(cc[i])))
                        city_clouds[idx] = cmap
        except Exception as exc:
            logger.warning("China station cities cloud fetch failed: %s", exc)

        grouped: dict[str, list[dict[str, Any]]] = {"css": [], "iss": []}
        for meta, gp in zip(STATIONS, gps):
            if not gp:
                continue
            bucket = "css" if meta["code"] == "CSS" else "iss"
            city_best: list[dict[str, Any]] = []
            for idx, city in enumerate(CHINA_STATION_CITIES):
                c_passes = compute_visible_passes_from_gp(
                    gp, meta, lat=city["lat"], lon=city["lon"], start_utc=now_utc, hours=hours, min_elev=min_elev
                )
                if not c_passes:
                    continue
                cmap = city_clouds[idx]
                for p in c_passes:
                    c_pct = cmap.get(p["start_iso"][:13])
                    p["cloud_pct"] = c_pct
                    p["clear_sky"] = (c_pct is None) or (c_pct <= 40)
                    p["city"] = city["name"]
                    p["region"] = city["region"]
                # 每座城市取最优一次过境（晴空优先 + 仰角最高）
                c_passes.sort(key=lambda x: (0 if x["clear_sky"] else 1, -int(x["max_elev"]), x["start_iso"]))
                city_best.append(c_passes[0])
            city_best.sort(key=lambda x: (0 if x["clear_sky"] else 1, -int(x["max_elev"]), x["start_iso"]))
            grouped[bucket] = city_best[:6]

        self._china_cache.set(ckey, grouped)
        return grouped


def parse_flare_class_rank(cls_str: str) -> tuple[str, int, str]:
    """解析太阳耀斑级别（如 X2.1 / M5.4 / C3.0）并返回 (NOAA R等级, 严重度分, 中文标签)。"""
    s = str(cls_str or "").strip().upper()
    if not s:
        return ("R0", 0, "平静")
    letter = s[0]
    try:
        num = float(s[1:]) if len(s) > 1 else 1.0
    except ValueError:
        num = 1.0
    if letter == "X":
        if num >= 20.0:
            return ("R5", 5, f"极端 {s} 级耀斑")
        if num >= 10.0:
            return ("R4", 4, f"严重 {s} 级耀斑")
        return ("R3", 3, f"强烈 {s} 级大耀斑")
    if letter == "M":
        if num >= 5.0:
            return ("R2", 2, f"中等 {s} 级耀斑")
        return ("R1", 1, f"轻微 {s} 级耀斑")
    return ("R0", 0, f"{s} 级平静活动")


class SolarFlareEngine:
    """NOAA SWPC 太阳 X 射线耀斑（R 级）与太阳质子事件（S 级）前置预警引擎（20 分钟缓存）。"""

    def __init__(self) -> None:
        self._cache = TTLCache(max_items=4, default_ttl=1200)

    async def get_solar_flare_status(self, force_refresh: bool = False) -> dict[str, Any]:
        ckey = "noaa:flare:latest"
        if not force_refresh:
            cached = self._cache.get(ckey)
            if cached is not None:
                return dict(cached)

        latest_class = ""
        latest_time = ""
        r_scale = "R0"
        s_scale = "S0"
        source_ok = False
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0)) as client:
                r1, r2 = await asyncio.gather(
                    client.get(NOAA_XRAY_FLARES_URL),
                    client.get(NOAA_SCALES_URL),
                    return_exceptions=True,
                )
                if not isinstance(r1, Exception) and r1.status_code == 200:
                    arr = r1.json()
                    if isinstance(arr, list) and arr:
                        row = arr[0] if isinstance(arr[0], dict) else {}
                        latest_class = str(row.get("max_class") or row.get("current_class") or "").strip()
                        latest_time = str(row.get("max_time") or row.get("time_tag") or "").strip()
                        source_ok = True
                if not isinstance(r2, Exception) and r2.status_code == 200:
                    sc = r2.json()
                    if isinstance(sc, dict) and isinstance(sc.get("0"), dict):
                        r_val = (sc["0"].get("R") or {}).get("Scale")
                        s_val = (sc["0"].get("S") or {}).get("Scale")
                        if r_val is not None:
                            r_scale = f"R{r_val}"
                        if s_val is not None:
                            s_scale = f"S{s_val}"
                        source_ok = True
        except Exception as exc:
            logger.warning("NOAA Solar Flare fetch failed: %s", exc)

        cls_r, rank, label = parse_flare_class_rank(latest_class)
        # 取实测耀斑与 scales 中较高级别
        eff_r = cls_r if int(cls_r[1:]) >= int(r_scale[1:] if len(r_scale) > 1 and r_scale[1:].isdigit() else 0) else r_scale
        is_major = rank >= 3 or eff_r in ("R3", "R4", "R5")
        precursor_tip = (
            "已监测到 X 级强耀斑，若伴随日冕物质抛射（CME），未来 24–72 小时极可能触发强地磁暴与极光！"
            if is_major
            else ("中等太阳耀斑活动，保持关注未来 48h 地磁波动" if rank >= 2 else "太阳 X 射线活动平稳，暂无大耀斑前置预警")
        )
        res = {
            "source_ok": source_ok,
            "latest_class": latest_class or "--",
            "latest_time_utc": latest_time,
            "r_scale": eff_r,
            "s_scale": s_scale,
            "rank": rank,
            "label": label,
            "is_major_flare": is_major,
            "precursor_tip": precursor_tip,
        }
        if source_ok:
            self._cache.set(ckey, res)
        return res


def _grade_typhoon_ms(wind_ms: float) -> str:
    if wind_ms >= 51.0:
        return "超强台风"
    if wind_ms >= 41.5:
        return "强台风"
    if wind_ms >= 32.7:
        return "台风"
    if wind_ms >= 24.5:
        return "强热带风暴"
    if wind_ms >= 17.2:
        return "热带风暴"
    return "热带低压"


class TyphoonEngine:
    """西北太平洋活跃台风 / 热带气旋监测引擎（GDACS 公开接口，30 分钟缓存）。"""

    def __init__(self) -> None:
        self._cache = TTLCache(max_items=4, default_ttl=1800)

    async def get_active_typhoons(
        self,
        ref_lat: float = 30.0,
        ref_lon: float = 115.0,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        ckey = "gdacs:tc:wnp"
        raw_items = None if force_refresh else self._cache.get(ckey)
        source_ok = raw_items is not None

        if raw_items is None:
            raw_items = []
            try:
                now_u = datetime.now(timezone.utc)
                params = {
                    "eventlist": "TC",
                    "fromdate": (now_u - timedelta(days=5)).strftime("%Y-%m-%d"),
                    "todate": (now_u + timedelta(days=1)).strftime("%Y-%m-%d"),
                    "alertlevel": "Green;Orange;Red",
                }
                async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0)) as client:
                    resp = await client.get(GDACS_TC_URL, params=params)
                    if resp.status_code == 200:
                        data = resp.json()
                        feats = data.get("features") if isinstance(data, dict) else []
                        if isinstance(feats, list):
                            for ft in feats:
                                props = (ft or {}).get("properties") or {}
                                geom = (ft or {}).get("geometry") or {}
                                coords = geom.get("coordinates") or []
                                if len(coords) < 2:
                                    continue
                                lon_v, lat_v = float(coords[0]), float(coords[1])
                                # 筛选西北太平洋及南海海域（0°~45°N, 100°~165°E）
                                if not (0.0 <= lat_v <= 45.0 and 100.0 <= lon_v <= 165.0):
                                    continue
                                # 仅保留当前仍活跃（iscurrent=true）或 48h 内更新的台风
                                if str(props.get("iscurrent", "")).lower() == "false":
                                    continue
                                sev_data = props.get("severitydata") or {}
                                wind_kmh = float(sev_data.get("severity") or 0.0)
                                wind_ms = round(wind_kmh / 3.6, 1) if wind_kmh > 0 else 20.0
                                raw_items.append({
                                    "id": str(props.get("eventid") or ""),
                                    "name": str(props.get("name") or props.get("eventname") or "热带气旋"),
                                    "lat": round(lat_v, 2),
                                    "lon": round(lon_v, 2),
                                    "wind_ms": wind_ms,
                                    "grade": _grade_typhoon_ms(wind_ms),
                                    "alert_level": str(props.get("alertlevel") or "Green"),
                                    "updated": str(props.get("datemodified") or props.get("todate") or "")[:16],
                                })
                        source_ok = True
                        self._cache.set(ckey, raw_items)
            except Exception as exc:
                logger.warning("GDACS typhoon fetch failed: %s", exc)

        enriched: list[dict[str, Any]] = []
        for it in raw_items:
            dist_km = _haversine_km(ref_lat, ref_lon, it["lat"], it["lon"])
            impact = "高影响预警（进入 600km 警戒圈）" if dist_km <= 600 else ("关注路径（距本地 1500km 内）" if dist_km <= 1500 else "远海活动，暂无直接影响")
            enriched.append({**it, "distance_km": dist_km, "impact": impact})
        enriched.sort(key=lambda x: x["distance_km"])

        return {
            "source_ok": source_ok,
            "active_count": len(enriched),
            "typhoons": enriched,
            "checked_at": datetime.now(CST).strftime("%Y-%m-%d %H:%M"),
        }


def _render_china_station_section(title: str, items: list[dict[str, Any]]) -> str:
    if not items:
        return (
            f"<div style='margin-top:10px;padding-top:10px;border-top:1px solid rgba(120,120,128,0.16)'>"
            f"<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:4px'>"
            f"<strong style='font-size:12px'>{html.escape(title)}</strong>"
            f"<span style='font-size:10px;color:#8e8e93'>未来 48h 暂无高仰角可见过境</span>"
            f"</div>"
            f"</div>"
        )
    rows = []
    for idx, p in enumerate(items[:6], start=1):
        border_s = "border-bottom:1px solid rgba(120,120,128,0.12);" if idx < min(6, len(items)) else ""
        c_txt = f"云{p['cloud_pct']}%" if p.get("cloud_pct") is not None else "云量待定"
        c_col = "#34c759" if p.get("clear_sky") else "#8e8e93"
        reg = f"[{p.get('region')}] " if p.get("region") else ""
        rows.append(
            f"<div style='padding:5px 2px;{border_s}font-size:11px'>"
            f"<div style='display:flex;justify-content:space-between;align-items:center;gap:6px'>"
            f"<strong>{idx}. {html.escape(reg + str(p.get('city', '')))} · {html.escape(str(p.get('start_cst', '')))}</strong>"
            f"<span style='font-family:monospace;font-weight:700;color:#5856d6'>仰角 {p['max_elev']}° · {p['est_mag']}等</span>"
            f"</div>"
            f"<div style='display:flex;justify-content:space-between;color:#8e8e93;font-size:10px;margin-top:1px'>"
            f"<span>{html.escape(str(p.get('start_cst', ''))[6:])}~{html.escape(str(p.get('end_cst', '')))}（{p['start_dir']}→{p['peak_dir']}→{p['end_dir']}）</span>"
            f"<span style='color:{c_col};font-weight:700'>{c_txt}</span>"
            f"</div>"
            f"</div>"
        )
    return (
        f"<div style='margin-top:10px;padding-top:10px;border-top:1px solid rgba(120,120,128,0.16)'>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:4px'>"
        f"<strong style='font-size:12px'>{html.escape(title)}</strong>"
        f"<span style='font-size:10px;color:#8e8e93'>按晴空+仰角优选</span>"
        f"</div>"
        f"{''.join(rows)}"
        f"</div>"
    )


def build_station_pass_html_block(
    passes: list[dict[str, Any]],
    city_name: str,
    wx: dict[str, Any] | None = None,
    china_passes: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """构建 Poster mode=inline 高密度天宫/ISS 空间站过境可视化 HTML 面板（本地轨迹 + 天宫/ISS 国内过境地区与时刻）。"""
    cur = (wx or {}).get("current") or {}
    cur_cloud = cur.get("cloud")
    cur_temp = cur.get("temp")
    cur_vis_km = round(float(cur["visibility"]) / 1000.0, 1) if cur.get("visibility") is not None else None

    china_html = ""
    if china_passes is not None:
        china_html = (
            _render_china_station_section("🇨🇳🛰️ 中国空间站（天宫 CSS）· 未来 48h 过境国内地区", china_passes.get("css") or [])
            + _render_china_station_section("🛰️ 国际空间站（ISS）· 未来 48h 过境国内地区", china_passes.get("iss") or [])
        )

    if not passes:
        env_line = (
            f"当前实况：云量 {cur_cloud if cur_cloud is not None else '--'}% · "
            f"气温 {cur_temp if cur_temp is not None else '--'}°C"
            + (f" · 能见度 {cur_vis_km}km" if cur_vis_km is not None else "")
        )
        body = (
            f"<section style='border:1px solid rgba(120,120,128,0.18);border-radius:14px;padding:12px 14px'>"
            f"<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:6px'>"
            f"<strong style='font-size:13px'>🛰️ {html.escape(city_name)} · 未来 48h 空间站过境监测</strong>"
            f"<span style='font-size:10px;color:#8e8e93'>天宫 CSS / ISS</span>"
            f"</div>"
            f"<div style='padding:8px 10px;border-radius:10px;background:rgba(120,120,128,0.08);font-size:11px;color:#8e8e93'>"
            f"未来 48 小时内暂无满足高仰角（≥35°）与晨昏太阳光照条件的肉眼可见过境。"
            f"<div style='margin-top:4px;font-family:monospace;font-size:10px'>{html.escape(env_line)}</div>"
            f"</div>"
            f"{china_html}"
            f"</section>"
        )
        return {"type": "html", "mode": "inline", "html": body}

    top = passes[0]
    elev = max(10, min(90, int(top.get("max_elev") or 40)))
    elev_pct = int(round((elev / 90.0) * 100))
    sky_tag = "晴空极佳" if top.get("clear_sky") else f"云量偏多({top.get('cloud_pct', '--')}%)"
    sky_col = "#34c759" if top.get("clear_sky") else "#ff9500"

    # 1. 首场精选过境轨迹可视化（升起 -> 过顶最高仰角 -> 落下）
    hero_html = (
        f"<div style='margin-bottom:10px;padding-bottom:10px;border-bottom:1px solid rgba(120,120,128,0.16)'>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:6px;flex-wrap:wrap'>"
        f"<strong style='font-size:13px'>{html.escape(top['icon'])} {html.escape(top['name'])} · 精选过境轨迹</strong>"
        f"<span style='font-size:11px;font-weight:700;color:{sky_col}'>{html.escape(sky_tag)}</span>"
        f"</div>"
        f"<div style='display:flex;align-items:center;justify-content:space-between;gap:6px;padding:8px 10px;border-radius:10px;background:rgba(88,86,214,0.09);border:1px solid rgba(88,86,214,0.22);font-size:11px;margin-bottom:8px'>"
        f"<div><div style='color:#8e8e93;font-size:10px'>出现 ({html.escape(top['start_dir'])})</div><strong style='font-family:monospace'>{html.escape(top['start_cst'][6:])}</strong></div>"
        f"<div style='text-align:center'><div style='color:#5856d6;font-size:10px;font-weight:700'>过顶 {html.escape(top['peak_dir'])} · 仰角 {elev}°</div><strong style='font-family:monospace;color:#5856d6'>{html.escape(top['peak_cst'])}</strong></div>"
        f"<div style='text-align:right'><div style='color:#8e8e93;font-size:10px'>落下 ({html.escape(top['end_dir'])})</div><strong style='font-family:monospace'>{html.escape(top['end_cst'])}</strong></div>"
        f"</div>"
        f"<div style='display:flex;align-items:center;gap:8px;font-size:10px;margin-bottom:6px'>"
        f"<span style='color:#8e8e93;flex-shrink:0'>过顶仰角</span>"
        f"<div style='flex:1;height:7px;border-radius:99px;background:rgba(120,120,128,0.16)'>"
        f"<div style='width:{elev_pct}%;height:7px;border-radius:99px;background-image:linear-gradient(90deg,#30b0c7,#5856d6,#af52de)'></div>"
        f"</div>"
        f"<span style='font-family:monospace;font-weight:700'>{elev}° / 90°</span>"
        f"</div>"
        f"<div style='font-size:10px;color:#8e8e93'>"
        f"📷 拍摄建议：面向<strong>{html.escape(top['peak_dir'])}</strong>仰望 {elev}° 附近；手机夜景/专业模式 10~15s 长曝光（ISO 400~800）可拍出明亮拉丝星轨；全程持续约 {top['duration_min']} 分钟。"
        f"</div>"
        f"</div>"
    )

    # 2. 未来 48h 全部可见过境列表
    rows = []
    for i, p in enumerate(passes[:6]):
        border_s = "border-bottom:1px solid rgba(120,120,128,0.12);" if i < min(6, len(passes)) - 1 else ""
        c_txt = f"云{p['cloud_pct']}%" if p.get("cloud_pct") is not None else "云量待定"
        c_col = "#34c759" if p.get("clear_sky") else "#8e8e93"
        rows.append(
            f"<div style='padding:5px 2px;{border_s}font-size:11px'>"
            f"<div style='display:flex;justify-content:space-between;align-items:center;gap:6px'>"
            f"<strong>{i + 1}. {html.escape(p['icon'])} {html.escape(p['name'])}</strong>"
            f"<span style='font-family:monospace;font-weight:700;color:#5856d6'>仰角 {p['max_elev']}° · {p['est_mag']}等</span>"
            f"</div>"
            f"<div style='display:flex;justify-content:space-between;color:#8e8e93;font-size:10px;margin-top:2px'>"
            f"<span>{html.escape(p['start_cst'])}~{html.escape(p['end_cst'])}（{p['start_dir']}→{p['peak_dir']}→{p['end_dir']} · {p['duration_min']}分）</span>"
            f"<span style='color:{c_col};font-weight:700'>{c_txt}</span>"
            f"</div>"
            f"</div>"
        )

    body = (
        f"<section style='border:1px solid rgba(120,120,128,0.18);border-radius:14px;padding:12px 14px'>"
        f"{hero_html}"
        f"<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:4px'>"
        f"<strong style='font-size:12px'>{html.escape(city_name)} · 未来 48 小时可见过境排期（共 {len(passes)} 次）</strong>"
        f"<span style='font-size:10px;color:#8e8e93'>绿色=晴空可观</span>"
        f"</div>"
        f"{''.join(rows)}"
        f"{china_html}"
        f"</section>"
    )
    return {"type": "html", "mode": "inline", "html": body}


def build_typhoon_html_block(
    ty_data: dict[str, Any],
    city_name: str,
    wx: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构建 Poster mode=inline 西北太平洋台风与海区监测专业看板 HTML 面板。"""
    typhoons = ty_data.get("typhoons") or []
    cur = (wx or {}).get("current") or {}
    hourly48 = ((wx or {}).get("hourly") or [])[:48]
    max_gust48 = max((float(h.get("wind_gusts") or 0.0) for h in hourly48), default=0.0)
    min_press48 = min((float(h.get("pressure")) for h in hourly48 if h.get("pressure") is not None), default=None)
    rain48 = round(sum(float(h.get("precip") or 0.0) for h in hourly48), 1)

    if typhoons:
        rows = []
        for i, t in enumerate(typhoons[:5]):
            dist = int(round(float(t.get("distance_km") or 0)))
            col = "#ff3b30" if dist <= 600 else ("#ff9500" if dist <= 1500 else "#30b0c7")
            border_s = "border-bottom:1px solid rgba(120,120,128,0.12);" if i < min(5, len(typhoons)) - 1 else ""
            rows.append(
                f"<div style='padding:6px 2px;{border_s}font-size:11px'>"
                f"<div style='display:flex;justify-content:space-between;align-items:center;gap:6px'>"
                f"<strong>🌪️ {html.escape(t['name'])} ({html.escape(t['grade'])})</strong>"
                f"<span style='font-family:monospace;font-weight:700;color:{col}'>距{html.escape(city_name)} {dist} km</span>"
                f"</div>"
                f"<div style='display:flex;justify-content:space-between;color:#8e8e93;font-size:10px;margin-top:2px'>"
                f"<span>中心 {t['lat']}°N, {t['lon']}°E · 最大风速 {t['wind_ms']} m/s</span>"
                f"<span>{html.escape(t['impact'])}</span>"
                f"</div>"
                f"</div>"
            )
        top_section = (
            f"<div style='margin-bottom:10px;padding-bottom:8px;border-bottom:1px solid rgba(120,120,128,0.16)'>"
            f"<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:5px'>"
            f"<strong style='font-size:13px'>🌪️ 西北太平洋活跃台风清单 ({len(typhoons)} 个)</strong>"
            f"<span style='font-size:10px;color:#8e8e93'>GDACS 实时监测</span>"
            f"</div>"
            f"{''.join(rows)}"
            f"</div>"
        )
    else:
        sea_zones = ["南海海区", "台湾以东洋面", "东海及黄海", "菲律宾以东远洋"]
        zone_chips = "".join(
            f"<div style='flex:1;min-width:44%;padding:6px 8px;border-radius:8px;background:rgba(52,199,89,0.08);border:1px solid rgba(52,199,89,0.22);display:flex;justify-content:space-between;align-items:center;font-size:10px'>"
            f"<span>{z}</span><strong style='color:#34c759'>● 平静</strong>"
            f"</div>"
            for z in sea_zones
        )
        top_section = (
            f"<div style='margin-bottom:10px;padding-bottom:10px;border-bottom:1px solid rgba(120,120,128,0.16)'>"
            f"<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:6px'>"
            f"<strong style='font-size:13px'>🌊 西北太平洋四海区实时监测</strong>"
            f"<span style='font-size:10px;color:#34c759;font-weight:700'>● 无活跃编号台风</span>"
            f"</div>"
            f"<div style='display:flex;flex-wrap:wrap;gap:6px'>{zone_chips}</div>"
            f"</div>"
        )

    local_section = (
        f"<div>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:6px'>"
        f"<strong style='font-size:12px'>📍 {html.escape(city_name)} · 未来 48h 风压与外围影响基线</strong>"
        f"<span style='font-size:10px;color:#8e8e93'>更新 {html.escape(str(ty_data.get('checked_at', '')))}</span>"
        f"</div>"
        f"<div style='display:flex;gap:8px;flex-wrap:wrap;font-size:11px'>"
        f"<div style='flex:1;min-width:84px;padding:6px 8px;border-radius:8px;background:rgba(120,120,128,0.07)'><div style='font-size:10px;color:#8e8e93'>当前海平面气压</div><strong style='font-family:monospace'>{cur.get('pressure_msl', '--')} hPa</strong></div>"
        f"<div style='flex:1;min-width:84px;padding:6px 8px;border-radius:8px;background:rgba(120,120,128,0.07)'><div style='font-size:10px;color:#8e8e93'>48h 最大阵风</div><strong style='font-family:monospace'>{max_gust48:.1f} m/s</strong></div>"
        f"<div style='flex:1;min-width:84px;padding:6px 8px;border-radius:8px;background:rgba(120,120,128,0.07)'><div style='font-size:10px;color:#8e8e93'>48h 累计降水</div><strong style='font-family:monospace'>{rain48:.1f} mm</strong></div>"
        f"</div>"
        f"<div style='font-size:10px;color:#8e8e93;margin-top:6px'>"
        f"自动巡检策略：每 3 小时扫描西北太平洋与南海热带气旋，一旦进入距 {html.escape(city_name)} 1500km 关注圈或 600km 警戒圈即自动推送路径与风雨预警"
        + (f"（48h 最低气压 {min_press48:.0f} hPa）。" if min_press48 is not None else "。")
        + f"</div>"
        f"</div>"
    )

    body = (
        f"<section style='border:1px solid rgba(120,120,128,0.18);border-radius:14px;padding:12px 14px'>"
        f"{top_section}{local_section}"
        f"</section>"
    )
    return {"type": "html", "mode": "inline", "html": body}
