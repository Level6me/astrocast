from __future__ import annotations

import asyncio
import html
import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from .cache import TTLCache
from .open_meteo import FORECAST_URL

logger = logging.getLogger("gfs.scenic")
CST = timezone(timedelta(hours=8))

# 全国 12 大高山云海 & 日照金山经典观测名山
CHINA_CLOUD_SEA_SPOTS: list[dict[str, Any]] = [
    {"name": "云南梅里雪山", "region": "西南", "lat": 28.43, "lon": 98.68, "has_snow_peak": True, "tag": "卡瓦格博金顶"},
    {"name": "四川贡嘎·冷噶措", "region": "西南", "lat": 29.59, "lon": 101.87, "has_snow_peak": True, "tag": "蜀山之王倒影"},
    {"name": "云南玉龙雪山", "region": "西南", "lat": 27.10, "lon": 100.18, "has_snow_peak": True, "tag": "丽江日照金山"},
    {"name": "四川牛背山", "region": "西南", "lat": 29.75, "lon": 102.38, "has_snow_peak": True, "tag": "360°云海观景台"},
    {"name": "吉林长白山", "region": "东北", "lat": 42.00, "lon": 128.05, "has_snow_peak": True, "tag": "天池雪峰晨光"},
    {"name": "安徽黄山", "region": "华东", "lat": 30.13, "lon": 118.17, "has_snow_peak": False, "tag": "光明顶云海奇松"},
    {"name": "四川峨眉山", "region": "西南", "lat": 29.52, "lon": 103.33, "has_snow_peak": False, "tag": "金顶云海佛光"},
    {"name": "江西武功山", "region": "华东", "lat": 27.46, "lon": 114.17, "has_snow_peak": False, "tag": "高山草甸云海"},
    {"name": "河南老君山", "region": "华中", "lat": 33.72, "lon": 111.65, "has_snow_peak": False, "tag": "金殿云海仙境"},
    {"name": "山东泰山", "region": "华东", "lat": 36.26, "lon": 117.10, "has_snow_peak": False, "tag": "玉皇顶日出云海"},
    {"name": "江西三清山", "region": "华东", "lat": 28.92, "lon": 118.06, "has_snow_peak": False, "tag": "花岗岩峰林云雾"},
    {"name": "贵州梵净山", "region": "西南", "lat": 27.91, "lon": 108.70, "has_snow_peak": False, "tag": "红云金顶云瀑"},
]

# 全国 10 大雾凇 & 赏雪（粉雪/新雪）地标
CHINA_RIME_SNOW_SPOTS: list[dict[str, Any]] = [
    {"name": "吉林雾凇岛", "region": "东北", "lat": 44.00, "lon": 126.47, "tag": "松花江沿岸雾凇"},
    {"name": "黑龙江雪乡", "region": "东北", "lat": 44.50, "lon": 128.28, "tag": "林海雪蘑菇"},
    {"name": "长白山北坡", "region": "东北", "lat": 42.10, "lon": 128.08, "tag": "火山粉雪雾凇"},
    {"name": "新疆禾木", "region": "西北", "lat": 48.57, "lon": 87.44, "tag": "阿勒泰粉雪木屋"},
    {"name": "新疆将军山", "region": "西北", "lat": 47.84, "lon": 88.14, "tag": "中国粉雪之都"},
    {"name": "安徽黄山", "region": "华东", "lat": 30.13, "lon": 118.17, "tag": "南方高山雨凇雾凇"},
    {"name": "江西庐山", "region": "华东", "lat": 29.56, "lon": 115.99, "tag": "牯岭云雾雾凇"},
    {"name": "张家界天门山", "region": "华中", "lat": 29.05, "lon": 110.48, "tag": "南方绝壁冰挂"},
    {"name": "四川西岭雪山", "region": "西南", "lat": 30.69, "lon": 103.16, "tag": "成都近郊林海雪原"},
    {"name": "四川达古冰川", "region": "西南", "lat": 32.22, "lon": 102.77, "tag": "高海拔冰川新雪"},
]


def _pick_f(raw_h: dict[str, Any], key: str, idx: int, default: float = 0.0) -> float:
    arr = raw_h.get(key)
    if not arr or idx < 0 or idx >= len(arr) or arr[idx] is None:
        return default
    try:
        return float(arr[idx])
    except (TypeError, ValueError):
        return default


def _target_morning_date(now_cst: datetime) -> str:
    """10:00 前评估今晨，10:00 后评估明晨（方便前晚 20:15 推送次晨出行参考）。"""
    if now_cst.hour >= 10:
        return (now_cst + timedelta(days=1)).strftime("%Y-%m-%d")
    return now_cst.strftime("%Y-%m-%d")


def score_cloud_sea_and_golden_peak(
    spot: dict[str, Any],
    raw_fc: dict[str, Any],
    target_date: str,
) -> dict[str, Any]:
    """根据次晨 05:00~09:00 分层云量、湿度、风速、能见度计算云海指数与日照金山指数（0~100）。"""
    h = (raw_fc or {}).get("hourly") or {}
    times = h.get("time") or []
    daily = (raw_fc or {}).get("daily") or {}
    d_dates = daily.get("time") or []
    d_sr = daily.get("sunrise") or []
    d_ss = daily.get("sunset") or []

    sunrise_hm = "06:45"
    sunset_hm = "17:45"
    for di, ds in enumerate(d_dates):
        if ds == target_date:
            if di < len(d_sr) and d_sr[di]:
                sunrise_hm = str(d_sr[di])[11:16]
            if di < len(d_ss) and d_ss[di]:
                sunset_hm = str(d_ss[di])[11:16]
            break

    # 筛选目标日 05:00 ~ 09:00 晨间窗口
    m_idxs: list[int] = []
    for i, t_str in enumerate(times):
        if len(t_str) >= 13 and t_str[:10] == target_date:
            try:
                hr = int(t_str[11:13])
            except ValueError:
                continue
            if 5 <= hr <= 9:
                m_idxs.append(i)
    if not m_idxs and times:
        m_idxs = list(range(min(5, len(times))))

    if not m_idxs:
        return {
            **spot,
            "target_date": target_date,
            "sunrise": sunrise_hm,
            "sunset": sunset_hm,
            "cloud_sea_score": 0,
            "cloud_sea_reason": "暂无数据",
            "golden_peak_score": 0 if spot.get("has_snow_peak") else None,
            "golden_peak_reason": "暂无数据" if spot.get("has_snow_peak") else "",
            "low_cloud": 0,
            "high_cloud": 0,
        }

    low_avg = sum(_pick_f(h, "cloud_cover_low", i, 0.0) for i in m_idxs) / len(m_idxs)
    mid_avg = sum(_pick_f(h, "cloud_cover_mid", i, 0.0) for i in m_idxs) / len(m_idxs)
    high_avg = sum(_pick_f(h, "cloud_cover_high", i, 0.0) for i in m_idxs) / len(m_idxs)
    tot_avg = sum(_pick_f(h, "cloud_cover", i, 0.0) for i in m_idxs) / len(m_idxs)
    rh_avg = sum(_pick_f(h, "relative_humidity_2m", i, 70.0) for i in m_idxs) / len(m_idxs)
    wind_avg = sum(_pick_f(h, "wind_speed_10m", i, 3.0) for i in m_idxs) / len(m_idxs)
    vis_km = (sum(_pick_f(h, "visibility", i, 18000.0) for i in m_idxs) / len(m_idxs)) / 1000.0
    precip_sum = sum(_pick_f(h, "precipitation", i, 0.0) for i in m_idxs)

    # 1. 云海指数（0~100）：低云 50~90% 最理想 + 中高云少（出蓝天日出）+ 高湿微风
    if low_avg < 15.0:
        low_s = low_avg * 1.4
    elif low_avg <= 55.0:
        low_s = 21.0 + ((low_avg - 15.0) / 40.0) * 74.0
    elif low_avg <= 92.0:
        low_s = 95.0 + ((low_avg - 55.0) / 37.0) * 5.0
    else:
        low_s = 82.0  # 100% 满低云略易成纯雾遮山顶

    upper_c = mid_avg * 0.65 + high_avg * 0.35
    upper_clear_s = max(15.0, min(100.0, 100.0 - upper_c * 0.95))
    rh_s = max(20.0, min(100.0, 40.0 + max(0.0, rh_avg - 55.0) * 1.6))
    wind_s = 100.0 if wind_avg <= 4.0 else max(20.0, 100.0 - (wind_avg - 4.0) * 11.0)

    cs_raw = low_s * 0.46 + upper_clear_s * 0.24 + rh_s * 0.18 + wind_s * 0.12
    if precip_sum >= 2.0:
        cs_raw *= 0.35
    elif precip_sum >= 0.4:
        cs_raw *= 0.68
    cs_score = max(0, min(100, int(round(cs_raw))))

    cs_reasons: list[str] = []
    if 45 <= low_avg <= 92:
        cs_reasons.append(f"低云充沛({int(round(low_avg))}%)")
    elif low_avg < 20:
        cs_reasons.append("低云偏少")
    if upper_c <= 30:
        cs_reasons.append("高空晴朗")
    if wind_avg <= 4.0:
        cs_reasons.append("微风稳云")
    if precip_sum >= 0.4:
        cs_reasons.append("有降水干扰")

    # 2. 日照金山指数（仅雪山主峰）：日出前后少云通透，零降水，低云不遮挡主峰
    gp_score: int | None = None
    gp_reason = ""
    if spot.get("has_snow_peak"):
        # 取日出附近 2 小时均值
        sr_hr = 7
        try:
            sr_hr = int(sunrise_hm[:2])
        except ValueError:
            sr_hr = 7
        sr_idxs = [
            i for i in m_idxs
            if abs(int(times[i][11:13]) - sr_hr) <= 1
        ] or m_idxs
        sr_low = sum(_pick_f(h, "cloud_cover_low", i, 0.0) for i in sr_idxs) / len(sr_idxs)
        sr_tot = sum(_pick_f(h, "cloud_cover", i, 0.0) for i in sr_idxs) / len(sr_idxs)
        sr_prec = sum(_pick_f(h, "precipitation", i, 0.0) for i in sr_idxs)
        sr_vis = (sum(_pick_f(h, "visibility", i, 20000.0) for i in sr_idxs) / len(sr_idxs)) / 1000.0

        peak_clear_s = max(0.0, min(100.0, 100.0 - (sr_low * 0.65 + sr_tot * 0.35) * 1.15))
        vis_s = max(20.0, min(100.0, (sr_vis / 24.0) * 100.0))
        gp_raw = peak_clear_s * 0.72 + vis_s * 0.28
        if sr_prec >= 0.3:
            gp_raw *= 0.30
        gp_score = max(0, min(100, int(round(gp_raw))))
        gp_reason = (
            f"日出{sunrise_hm} · 峰区云{int(round(sr_tot))}%"
            + (" · 极易见金顶" if gp_score >= 80 else (" · 云隙可见" if gp_score >= 60 else " · 云层偏厚"))
        )

    return {
        "name": spot["name"],
        "region": spot.get("region", ""),
        "tag": spot.get("tag", ""),
        "lat": spot["lat"],
        "lon": spot["lon"],
        "has_snow_peak": bool(spot.get("has_snow_peak")),
        "target_date": target_date,
        "sunrise": sunrise_hm,
        "sunset": sunset_hm,
        "cloud_sea_score": cs_score,
        "cloud_sea_reason": " · ".join(cs_reasons[:2]) or f"低云{int(round(low_avg))}%",
        "golden_peak_score": gp_score,
        "golden_peak_reason": gp_reason,
        "low_cloud": int(round(low_avg)),
        "high_cloud": int(round(high_avg)),
        "total_cloud": int(round(tot_avg)),
        "avg_vis_km": round(vis_km, 1),
    }


def score_rime_and_snow(
    spot: dict[str, Any],
    raw_fc: dict[str, Any],
    target_date: str,
) -> dict[str, Any]:
    """根据低温高湿微风判据评估雾凇指数，并结合 24h 新雪与当前雪深评估赏雪指数（0~100）。"""
    h = (raw_fc or {}).get("hourly") or {}
    times = h.get("time") or []

    # 晨间雾凇窗口（目标日 04:00 ~ 09:00）
    m_idxs: list[int] = []
    for i, t_str in enumerate(times):
        if len(t_str) >= 13 and t_str[:10] == target_date:
            try:
                hr = int(t_str[11:13])
            except ValueError:
                continue
            if 4 <= hr <= 9:
                m_idxs.append(i)
    if not m_idxs and times:
        m_idxs = list(range(min(6, len(times))))

    # 未来 24h 新雪与当前最大雪深
    h24_idxs = list(range(min(24, len(times))))
    new_snow_24 = round(sum(_pick_f(h, "snowfall", i, 0.0) for i in h24_idxs), 1)
    max_depth_cm = round(max((_pick_f(h, "snow_depth", i, 0.0) * 100.0 for i in h24_idxs), default=0.0), 1)

    if not m_idxs:
        return {
            **spot,
            "rime_score": 0,
            "snow_score": 0,
            "temp_c": None,
            "humidity": None,
            "wind_ms": None,
            "new_snow_cm": new_snow_24,
            "snow_depth_cm": max_depth_cm,
            "rime_reason": "暂无数据",
            "snow_reason": "暂无数据",
        }

    t_avg = sum(_pick_f(h, "temperature_2m", i, 0.0) for i in m_idxs) / len(m_idxs)
    rh_avg = sum(_pick_f(h, "relative_humidity_2m", i, 60.0) for i in m_idxs) / len(m_idxs)
    w_avg = sum(_pick_f(h, "wind_speed_10m", i, 3.0) for i in m_idxs) / len(m_idxs)
    cloud_avg = sum(_pick_f(h, "cloud_cover", i, 40.0) for i in m_idxs) / len(m_idxs)

    # 1. 雾凇指数（0~100）：必须在 0°C 以下，-18~-6°C 最佳；湿度 >=82% 显著加分；风速 <=3.5m/s 利于凝华挂霜
    if t_avg >= 0.0:
        rime_score = 0
        rime_reason = f"晨温 {t_avg:.1f}°C 偏高不结凇"
    else:
        if -18.0 <= t_avg <= -5.0:
            t_s = 95.0
        elif -26.0 <= t_avg < -18.0:
            t_s = 78.0
        elif -5.0 < t_avg < -1.0:
            t_s = 55.0 + ((-t_avg - 1.0) / 4.0) * 35.0
        else:
            t_s = 40.0
        rh_s = max(10.0, min(100.0, (rh_avg - 45.0) * 2.1))
        w_s = 100.0 if w_avg <= 2.5 else max(15.0, 100.0 - (w_avg - 2.5) * 18.0)
        rime_raw = t_s * 0.42 + rh_s * 0.38 + w_s * 0.20
        if rh_avg < 72.0:
            rime_raw *= 0.65
        rime_score = max(0, min(100, int(round(rime_raw))))
        rime_reason = f"晨温{t_avg:.0f}°C · 湿{int(round(rh_avg))}% · 风{w_avg:.1f}m/s"

    # 2. 赏雪 / 粉雪指数（0~100）：雪深 + 24h 新雪 + 零下保雪 + 少风/晴空舒适度
    if max_depth_cm < 1.0 and new_snow_24 < 0.5:
        snow_score = 0
        snow_reason = "无积雪"
    else:
        depth_s = min(100.0, (max_depth_cm / 35.0) * 85.0 + (15.0 if max_depth_cm >= 8.0 else 0.0))
        fresh_s = min(100.0, new_snow_24 * 18.0)
        cold_s = 100.0 if t_avg <= -2.0 else (70.0 if t_avg <= 1.0 else 30.0)
        sky_s = max(40.0, 100.0 - cloud_avg * 0.45)
        snow_raw = depth_s * 0.48 + fresh_s * 0.24 + cold_s * 0.16 + sky_s * 0.12
        snow_score = max(0, min(100, int(round(snow_raw))))
        snow_reason = (
            f"雪深{max_depth_cm:.0f}cm"
            + (f" · 新雪+{new_snow_24:.1f}cm" if new_snow_24 >= 0.3 else "")
            + f" · {t_avg:.0f}°C"
        )

    return {
        "name": spot["name"],
        "region": spot.get("region", ""),
        "tag": spot.get("tag", ""),
        "lat": spot["lat"],
        "lon": spot["lon"],
        "rime_score": rime_score,
        "snow_score": snow_score,
        "temp_c": round(t_avg, 1),
        "humidity": int(round(rh_avg)),
        "wind_ms": round(w_avg, 1),
        "new_snow_cm": new_snow_24,
        "snow_depth_cm": max_depth_cm,
        "rime_reason": rime_reason,
        "snow_reason": snow_reason,
    }


class ScenicEngine:
    """全国自然奇观引擎：高山云海 / 日照金山 / 雾凇 / 赏雪 Top 5 批量评估（30 分钟缓存）。"""

    def __init__(self) -> None:
        self._cache = TTLCache(max_items=4, default_ttl=1800)

    def summarize_from_batches(
        self,
        cloud_raw_list: list[dict[str, Any]],
        rime_raw_list: list[dict[str, Any]],
        now_cst: datetime | None = None,
        top_k: int = 5,
    ) -> dict[str, Any]:
        now = now_cst or datetime.now(CST)
        target_date = _target_morning_date(now)

        cs_items: list[dict[str, Any]] = []
        gp_items: list[dict[str, Any]] = []
        for i, sp in enumerate(CHINA_CLOUD_SEA_SPOTS):
            if i >= len(cloud_raw_list):
                break
            scored = score_cloud_sea_and_golden_peak(sp, cloud_raw_list[i], target_date)
            cs_items.append(scored)
            if scored.get("golden_peak_score") is not None:
                gp_items.append(scored)

        cs_items.sort(key=lambda x: (-int(x["cloud_sea_score"]), -int(x["low_cloud"])))
        gp_items.sort(key=lambda x: (-int(x["golden_peak_score"] or 0), int(x["total_cloud"])))

        rs_items: list[dict[str, Any]] = []
        for i, sp in enumerate(CHINA_RIME_SNOW_SPOTS):
            if i >= len(rime_raw_list):
                break
            rs_items.append(score_rime_and_snow(sp, rime_raw_list[i], target_date))

        rime_sorted = sorted(rs_items, key=lambda x: (-int(x["rime_score"]), float(x["temp_c"] or 0.0)))
        snow_sorted = sorted(rs_items, key=lambda x: (-int(x["snow_score"]), -float(x["snow_depth_cm"] or 0.0)))

        top_cs = cs_items[:top_k]
        top_gp = gp_items[:top_k]
        top_rime = [x for x in rime_sorted if x["rime_score"] >= 35][:top_k]
        top_snow = [x for x in snow_sorted if x["snow_score"] >= 35][:top_k]

        best_cs = top_cs[0]["cloud_sea_score"] if top_cs else 0
        best_gp = int(top_gp[0]["golden_peak_score"] or 0) if top_gp else 0
        best_rime = top_rime[0]["rime_score"] if top_rime else 0
        best_snow = top_snow[0]["snow_score"] if top_snow else 0
        peak_score = max(best_cs, best_gp, best_rime, best_snow)

        # 确定封面主导奇观类型
        candidates = [
            ("云海", best_cs, top_cs[0]["name"] if top_cs else ""),
            ("日照金山", best_gp, top_gp[0]["name"] if top_gp else ""),
            ("雾凇", best_rime, top_rime[0]["name"] if top_rime else ""),
            ("赏雪", best_snow, top_snow[0]["name"] if top_snow else ""),
        ]
        lead_kind, lead_score, lead_spot = max(candidates, key=lambda x: x[1])
        ends_at_iso = f"{target_date}T10:30:00+08:00"

        return {
            "target_date": target_date,
            "lead_kind": lead_kind,
            "lead_score": lead_score,
            "lead_spot": lead_spot,
            "peak_score": peak_score,
            "ends_at": ends_at_iso,
            "has_winter_scenic": bool(best_rime >= 55 or best_snow >= 55),
            "cloud_sea_top5": top_cs,
            "golden_peak_top5": top_gp,
            "rime_top5": top_rime,
            "snow_top5": top_snow,
        }

    async def get_national_scenic_forecast(
        self,
        top_k: int = 5,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        ckey = f"china:scenic:{top_k}"
        if not force_refresh:
            cached = self._cache.get(ckey)
            if cached is not None:
                return dict(cached)

        cs_params = {
            "latitude": ",".join(str(s["lat"]) for s in CHINA_CLOUD_SEA_SPOTS),
            "longitude": ",".join(str(s["lon"]) for s in CHINA_CLOUD_SEA_SPOTS),
            "hourly": "cloud_cover,cloud_cover_low,cloud_cover_mid,cloud_cover_high,relative_humidity_2m,wind_speed_10m,visibility,precipitation",
            "daily": "sunrise,sunset",
            "forecast_days": 2,
            "timezone": "Asia/Shanghai",
            "wind_speed_unit": "ms",
        }
        rs_params = {
            "latitude": ",".join(str(s["lat"]) for s in CHINA_RIME_SNOW_SPOTS),
            "longitude": ",".join(str(s["lon"]) for s in CHINA_RIME_SNOW_SPOTS),
            "hourly": "temperature_2m,relative_humidity_2m,wind_speed_10m,snowfall,snow_depth,cloud_cover",
            "forecast_days": 2,
            "timezone": "Asia/Shanghai",
            "wind_speed_unit": "ms",
        }

        cloud_raw: list[dict[str, Any]] = []
        rime_raw: list[dict[str, Any]] = []
        async with httpx.AsyncClient(timeout=httpx.Timeout(12.0, connect=5.0)) as client:
            r1, r2 = await asyncio.gather(
                client.get(FORECAST_URL, params=cs_params),
                client.get(FORECAST_URL, params=rs_params),
                return_exceptions=True,
            )
            if not isinstance(r1, Exception) and r1.status_code == 200:
                d1 = r1.json()
                cloud_raw = [d1] if isinstance(d1, dict) else d1
            if not isinstance(r2, Exception) and r2.status_code == 200:
                d2 = r2.json()
                rime_raw = [d2] if isinstance(d2, dict) else d2

        res = self.summarize_from_batches(cloud_raw, rime_raw, top_k=top_k)
        if cloud_raw or rime_raw:
            self._cache.set(ckey, res)
        return res


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return round(2.0 * r * math.asin(min(1.0, math.sqrt(a))), 0)


def _wx_to_raw_fc(wx: dict[str, Any]) -> dict[str, Any]:
    """将 OpenMeteoService.get_point_weather() 返回的行式 wx 转换为列式 raw_fc，复用统一物理评分器。"""
    hourly = wx.get("hourly") or []
    daily = wx.get("daily") or []
    return {
        "hourly": {
            "time": [h.get("time") for h in hourly],
            "cloud_cover": [h.get("cloud") for h in hourly],
            "cloud_cover_low": [h.get("cloud_low") for h in hourly],
            "cloud_cover_mid": [h.get("cloud_mid") for h in hourly],
            "cloud_cover_high": [h.get("cloud_high") for h in hourly],
            "relative_humidity_2m": [h.get("humidity") for h in hourly],
            "wind_speed_10m": [h.get("wind_speed") for h in hourly],
            "visibility": [h.get("visibility") for h in hourly],
            "precipitation": [h.get("precip") for h in hourly],
            "temperature_2m": [h.get("temp") for h in hourly],
            "snowfall": [h.get("snowfall") for h in hourly],
            "snow_depth": [(float(h.get("snow_depth_cm") or 0.0) / 100.0) for h in hourly],
        },
        "daily": {
            "time": [d.get("date") for d in daily],
            "sunrise": [d.get("sunrise") for d in daily],
            "sunset": [d.get("sunset") for d in daily],
        },
    }


def evaluate_local_city_scenic(
    city: dict[str, Any],
    wx: dict[str, Any],
    scenic_data: dict[str, Any] | None = None,
    now_cst: datetime | None = None,
) -> dict[str, Any]:
    """评估指定订阅城市本地的云海 / 雾凇 / 赏雪观看指数，并附带距本地最近的推荐奇观名山。"""
    now = now_cst or datetime.now(CST)
    target_date = str((scenic_data or {}).get("target_date") or _target_morning_date(now))
    c_name = str(city.get("name") or wx.get("location_name") or "当前城市")
    c_lat = float(city.get("lat") if city.get("lat") is not None else (wx.get("grid_lat") or 30.0))
    c_lon = float(city.get("lon") if city.get("lon") is not None else (wx.get("grid_lon") or 114.0))

    raw_fc = _wx_to_raw_fc(wx)
    spot_stub = {"name": c_name, "region": "本地", "tag": "订阅城市", "lat": c_lat, "lon": c_lon, "has_snow_peak": False}
    cs_res = score_cloud_sea_and_golden_peak(spot_stub, raw_fc, target_date)
    rs_res = score_rime_and_snow(spot_stub, raw_fc, target_date)

    # 结合全国榜单，找出距当前订阅城市最近的高分奇观地标
    nearest_rec: dict[str, Any] | None = None
    if scenic_data:
        pool: list[tuple[str, str, int, float, float]] = []
        for it in (scenic_data.get("cloud_sea_top5") or []):
            pool.append(("云海", it["name"], int(it.get("cloud_sea_score") or 0), float(it["lat"]), float(it["lon"])))
        for it in (scenic_data.get("golden_peak_top5") or []):
            pool.append(("日照金山", it["name"], int(it.get("golden_peak_score") or 0), float(it["lat"]), float(it["lon"])))
        for it in (scenic_data.get("rime_top5") or []):
            pool.append(("雾凇", it["name"], int(it.get("rime_score") or 0), float(it["lat"]), float(it["lon"])))
        for it in (scenic_data.get("snow_top5") or []):
            pool.append(("赏雪", it["name"], int(it.get("snow_score") or 0), float(it["lat"]), float(it["lon"])))
        if pool:
            best_near = min(
                pool,
                key=lambda x: _haversine_km(c_lat, c_lon, x[3], x[4]) - x[2] * 3.0,
            )
            dist_km = int(_haversine_km(c_lat, c_lon, best_near[3], best_near[4]))
            nearest_rec = {
                "kind": best_near[0],
                "name": best_near[1],
                "score": best_near[2],
                "distance_km": dist_km,
            }

    best_local = max(
        ("云海", cs_res["cloud_sea_score"], cs_res["cloud_sea_reason"]),
        ("雾凇", rs_res["rime_score"], rs_res["rime_reason"]),
        ("赏雪", rs_res["snow_score"], rs_res["snow_reason"]),
        key=lambda x: x[1],
    )

    return {
        "name": c_name,
        "lat": round(c_lat, 4),
        "lon": round(c_lon, 4),
        "target_date": target_date,
        "cloud_sea_score": cs_res["cloud_sea_score"],
        "cloud_sea_reason": cs_res["cloud_sea_reason"],
        "rime_score": rs_res["rime_score"],
        "rime_reason": rs_res["rime_reason"],
        "snow_score": rs_res["snow_score"],
        "snow_reason": rs_res["snow_reason"],
        "best_kind": best_local[0],
        "best_score": best_local[1],
        "best_reason": best_local[2],
        "nearest_spot": nearest_rec,
    }


def _render_rank_section(
    title: str,
    subtitle: str,
    items: list[dict[str, Any]],
    score_key: str,
    reason_key: str,
    accent_color: str,
    top_border: bool = True,
) -> str:
    if not items:
        return ""
    rows = []
    for idx, it in enumerate(items[:5], start=1):
        sc = int(it.get(score_key) or 0)
        sc_col = accent_color if sc >= 75 else ("#007aff" if sc >= 55 else "#8e8e93")
        border_s = "border-bottom:1px solid rgba(120,120,128,0.12);" if idx < min(5, len(items)) else ""
        region_str = f"[{it.get('region')}] " if it.get("region") else ""
        rows.append(
            f"<div style='display:flex;align-items:center;justify-content:space-between;gap:6px;padding:5px 2px;{border_s}font-size:11px'>"
            f"<div style='min-width:0'>"
            f"<span style='font-weight:700'>{idx}. {html.escape(region_str + str(it.get('name', '')))}</span>"
            f"<span style='color:#8e8e93;font-size:10px;margin-left:5px'>{html.escape(str(it.get(reason_key, '')))}</span>"
            f"</div>"
            f"<span style='font-family:monospace;font-weight:700;color:{sc_col};flex-shrink:0'>{sc}分</span>"
            f"</div>"
        )
    tb = "margin-top:10px;padding-top:10px;border-top:1px solid rgba(120,120,128,0.16);" if top_border else ""
    return (
        f"<div style='{tb}'>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;gap:6px;flex-wrap:wrap'>"
        f"<strong style='font-size:12px'>{html.escape(title)}</strong>"
        f"<span style='font-size:10px;color:#8e8e93'>{html.escape(subtitle)}</span>"
        f"</div>"
        f"{''.join(rows)}"
        f"</div>"
    )


def build_scenic_html_block(scenic_data: dict[str, Any]) -> dict[str, Any]:
    """构建 Poster mode=inline 全国自然奇观（订阅城市本地指数 + 云海 / 日照金山 / 雾凇 / 赏雪 Top 5）面板。"""
    t_date = str(scenic_data.get("target_date") or "")

    # 0. 当前订阅城市本地观看指数（置顶展示）
    local_cities = scenic_data.get("local_cities") or []
    local_html = ""
    if local_cities:
        c_blocks = []
        for idx, lc in enumerate(local_cities[:3]):
            cs_s = int(lc.get("cloud_sea_score") or 0)
            rm_s = int(lc.get("rime_score") or 0)
            sn_s = int(lc.get("snow_score") or 0)
            near = lc.get("nearest_spot") or {}
            near_txt = (
                f" · 周边最近优选：{html.escape(str(near.get('name', '')))}({html.escape(str(near.get('kind', '')))}{near.get('score', 0)}分, 约{near.get('distance_km', 0)}km)"
                if near.get("name") else ""
            )
            mb = "margin-bottom:8px;padding-bottom:8px;border-bottom:1px solid rgba(120,120,128,0.12);" if idx < min(3, len(local_cities)) - 1 else ""
            c_blocks.append(
                f"<div style='{mb}'>"
                f"<div style='display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:4px;flex-wrap:wrap'>"
                f"<strong style='font-size:12px'>📍 {html.escape(str(lc.get('name', '')))} · 本地奇观指数 ({t_date[5:]}晨)</strong>"
                f"<span style='font-size:11px;font-family:monospace;font-weight:700;color:#007aff'>"
                f"☁️云海{cs_s} · ❄️雾凇{rm_s} · 🎿赏雪{sn_s}</span>"
                f"</div>"
                f"<div style='font-size:10px;color:#8e8e93'>"
                f"本地主导：{html.escape(str(lc.get('best_kind', '')))} {lc.get('best_score', 0)}分（{html.escape(str(lc.get('best_reason', '')))}）{near_txt}"
                f"</div>"
                f"</div>"
            )
        local_html = (
            f"<div style='margin-bottom:10px;padding:8px 10px;border-radius:10px;"
            f"background:rgba(0,122,255,0.07);border:1px solid rgba(0,122,255,0.18)'>"
            f"{''.join(c_blocks)}"
            f"</div>"
        )

    cs_html = _render_rank_section(
        f"☁️ 高山云海最佳观赏地 Top 5 ({t_date[5:]}晨)",
        "低云丰沛 + 高空开窗 + 微风",
        scenic_data.get("cloud_sea_top5") or [],
        "cloud_sea_score",
        "cloud_sea_reason",
        "#30b0c7",
        top_border=False,
    )
    gp_html = _render_rank_section(
        "🏔️ 日照金山最佳观赏地 Top 5",
        "雪山主峰少云 + 日出光路通透",
        scenic_data.get("golden_peak_top5") or [],
        "golden_peak_score",
        "golden_peak_reason",
        "#ff9500",
        top_border=bool(cs_html),
    )
    rime_html = _render_rank_section(
        "❄️ 全国雾凇最佳观赏地 Top 5",
        "零下低温 + 高湿 + 微风挂霜",
        scenic_data.get("rime_top5") or [],
        "rime_score",
        "rime_reason",
        "#5856d6",
        top_border=bool(cs_html or gp_html),
    )
    snow_html = _render_rank_section(
        "🎿 全国赏雪 / 粉雪最佳地 Top 5",
        "实时积雪深度 + 24h 新雪增量",
        scenic_data.get("snow_top5") or [],
        "snow_score",
        "snow_reason",
        "#af52de",
        top_border=bool(cs_html or gp_html or rime_html),
    )

    body = (
        f"<section style='border:1px solid rgba(120,120,128,0.18);border-radius:14px;padding:12px 14px'>"
        f"{local_html}{cs_html}{gp_html}{rime_html}{snow_html}"
        f"</section>"
    )
    return {"type": "html", "mode": "inline", "html": body}
