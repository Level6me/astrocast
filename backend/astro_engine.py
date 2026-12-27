from __future__ import annotations

import html
import logging
import math
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx

from .cache import TTLCache
from .open_meteo import FORECAST_URL

logger = logging.getLogger("gfs.astro")
CST = timezone(timedelta(hours=8))

# 全国 12 大标志性观星 / 流星雨暗空观测地标（覆盖西北/西南/华北/东北/华东/华南）
CHINA_STARGAZING_SPOTS: list[dict[str, Any]] = [
    {"name": "青海冷湖", "region": "西北", "tag": "赛什腾山暗空", "lat": 38.74, "lon": 93.33},
    {"name": "西藏阿里", "region": "西南", "tag": "暗夜保护区", "lat": 32.50, "lon": 80.10},
    {"name": "新疆喀纳斯", "region": "西北", "tag": "禾木高纬暗空", "lat": 48.71, "lon": 87.01},
    {"name": "甘肃敦煌", "region": "西北", "tag": "戈壁极干燥", "lat": 40.14, "lon": 94.66},
    {"name": "四川稻城", "region": "西南", "tag": "高海拔暗空", "lat": 29.04, "lon": 100.30},
    {"name": "云南丽江", "region": "西南", "tag": "高美古观测站", "lat": 26.86, "lon": 100.23},
    {"name": "内蒙正镶白旗", "region": "华北", "tag": "明安图草原", "lat": 42.30, "lon": 115.00},
    {"name": "河北兴隆", "region": "华北", "tag": "国家天文台基地", "lat": 40.40, "lon": 117.50},
    {"name": "黑龙江漠河", "region": "东北", "tag": "北极村暗空", "lat": 53.48, "lon": 122.36},
    {"name": "吉林长白山", "region": "东北", "tag": "火山高原星空", "lat": 42.00, "lon": 128.05},
    {"name": "浙江安吉", "region": "华东", "tag": "江南天池暗空", "lat": 30.47, "lon": 119.59},
    {"name": "深圳西涌", "region": "华南", "tag": "国际暗夜社区", "lat": 22.48, "lon": 114.55},
]

# 全国 8 大极光黄金观测地标（按地理纬度梯度覆盖东北/内蒙/新疆/华北）
CHINA_AURORA_SPOTS: list[dict[str, Any]] = [
    {"name": "黑龙江漠河·北极村", "region": "东北", "lat": 53.48, "lon": 122.36},
    {"name": "内蒙根河·满归", "region": "内蒙", "lat": 52.04, "lon": 122.05},
    {"name": "黑龙江黑河", "region": "东北", "lat": 50.25, "lon": 127.53},
    {"name": "呼伦贝尔·额尔古纳", "region": "内蒙", "lat": 50.24, "lon": 120.18},
    {"name": "新疆阿勒泰·禾木", "region": "西北", "lat": 48.57, "lon": 87.44},
    {"name": "黑龙江哈尔滨周边", "region": "东北", "lat": 45.80, "lon": 126.53},
    {"name": "新疆赛里木湖", "region": "西北", "lat": 44.60, "lon": 81.17},
    {"name": "北京怀柔·长城", "region": "华北", "lat": 40.32, "lon": 116.63},
]

NOAA_KP_OBSERVED_URL = "https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json"
NOAA_KP_FORECAST_URL = "https://services.swpc.noaa.gov/products/noaa-planetary-k-index-forecast.json"

# 2000-01-06 18:14:00 UTC 基准新月历元与朔望月周期（天）
_NEW_MOON_EPOCH_UTC = datetime(2000, 1, 6, 18, 14, 0, tzinfo=timezone.utc)
_SYNODIC_MONTH = 29.53058867

# IMO（国际流星组织）年度 11 大主要流星雨目录
METEOR_SHOWERS: list[dict[str, Any]] = [
    {
        "id": "quadrantids",
        "name": "象限仪座流星雨",
        "en_name": "Quadrantids",
        "start": (12, 28),
        "peak": (1, 4),
        "end": (1, 12),
        "zhr": 120,
        "radiant": "东北偏北 · 牧夫座/天龙座交界",
        "parent": "小行星 2003 EH1",
        "major": True,
    },
    {
        "id": "lyrids",
        "name": "天琴座流星雨",
        "en_name": "Lyrids",
        "start": (4, 14),
        "peak": (4, 22),
        "end": (4, 30),
        "zhr": 18,
        "radiant": "东北天顶 · 织女星附近",
        "parent": "C/1861 G1 撒切尔彗星",
        "major": False,
    },
    {
        "id": "eta_aquariids",
        "name": "宝瓶座η流星雨",
        "en_name": "Eta Aquariids",
        "start": (4, 19),
        "peak": (5, 6),
        "end": (5, 28),
        "zhr": 50,
        "radiant": "东南偏东 · 黎明前最佳",
        "parent": "1P/哈雷彗星",
        "major": True,
    },
    {
        "id": "delta_aquariids",
        "name": "宝瓶座δ南流星雨",
        "en_name": "Southern Delta Aquariids",
        "start": (7, 12),
        "peak": (7, 30),
        "end": (8, 23),
        "zhr": 25,
        "radiant": "南方低空 · 午夜后最佳",
        "parent": "96P/马赫霍尔茨彗星",
        "major": False,
    },
    {
        "id": "perseids",
        "name": "英仙座流星雨",
        "en_name": "Perseids",
        "start": (7, 17),
        "peak": (8, 12),
        "end": (8, 24),
        "zhr": 100,
        "radiant": "东北高空 · 亮流星与火流星多",
        "parent": "109P/斯威夫特-塔特尔彗星",
        "major": True,
    },
    {
        "id": "draconids",
        "name": "天龙座流星雨",
        "en_name": "Draconids",
        "start": (10, 6),
        "peak": (10, 8),
        "end": (10, 10),
        "zhr": 10,
        "radiant": "西北高空 · 入夜即适宜观测",
        "parent": "21P/贾科比尼-津纳彗星",
        "major": False,
    },
    {
        "id": "orionids",
        "name": "猎户座流星雨",
        "en_name": "Orionids",
        "start": (10, 2),
        "peak": (10, 21),
        "end": (11, 7),
        "zhr": 20,
        "radiant": "东南天区 · 参宿四附近",
        "parent": "1P/哈雷彗星",
        "major": False,
    },
    {
        "id": "northern_taurids",
        "name": "金牛座北流星雨",
        "en_name": "Northern Taurids",
        "start": (10, 20),
        "peak": (11, 12),
        "end": (12, 10),
        "zhr": 5,
        "radiant": "南方高空 · 慢速火流星常见",
        "parent": "2P/恩克彗星",
        "major": False,
    },
    {
        "id": "leonids",
        "name": "狮子座流星雨",
        "en_name": "Leonids",
        "start": (11, 6),
        "peak": (11, 17),
        "end": (11, 30),
        "zhr": 15,
        "radiant": "东方升起 · 午夜后高速流星",
        "parent": "55P/坦普尔-塔特尔彗星",
        "major": False,
    },
    {
        "id": "geminids",
        "name": "双子座流星雨",
        "en_name": "Geminids",
        "start": (12, 4),
        "peak": (12, 14),
        "end": (12, 17),
        "zhr": 150,
        "radiant": "整夜高挂 · 全年流量最稳最旺",
        "parent": "小行星 3200 法厄同",
        "major": True,
    },
    {
        "id": "ursids",
        "name": "小熊座流星雨",
        "en_name": "Ursids",
        "start": (12, 17),
        "peak": (12, 26),
        "end": (12, 26),
        "zhr": 10,
        "radiant": "正北极区 · 北极星附近",
        "parent": "8P/塔特尔彗星",
        "major": False,
    },
]
# 修正小熊座极大日期（IMO 标准极大 12 月 22 日）
METEOR_SHOWERS[-1]["peak"] = (12, 22)


def calc_moon_phase(dt: datetime | None = None) -> dict[str, Any]:
    """纯本地天文历元推算月龄、月相中文名、照明率与月光干扰度。"""
    if dt is None:
        dt_utc = datetime.now(timezone.utc)
    elif dt.tzinfo is None:
        dt_utc = dt.replace(tzinfo=CST).astimezone(timezone.utc)
    else:
        dt_utc = dt.astimezone(timezone.utc)

    days_since = (dt_utc - _NEW_MOON_EPOCH_UTC).total_seconds() / 86400.0
    age = days_since % _SYNODIC_MONTH
    phase_frac = age / _SYNODIC_MONTH  # 0..1
    illum_pct = int(round((1.0 - math.cos(2.0 * math.pi * phase_frac)) * 50.0))

    if age < 1.85 or age >= 27.68:
        name, icon, interference = "新月", "🌑", "极低（无月光干扰）"
    elif age < 5.54:
        name, icon, interference = "蛾眉月", "🌒", "低（入夜后月落）"
    elif age < 9.23:
        name, icon, interference = "上弦月", "🌓", "中等（后半夜暗空佳）"
    elif age < 12.92:
        name, icon, interference = "盈凸月", "🌔", "偏高（月光较亮）"
    elif age < 16.61:
        name, icon, interference = "满月", "🌕", "强（满月光害明显）"
    elif age < 20.30:
        name, icon, interference = "亏凸月", "🌖", "偏高（前半夜略暗）"
    elif age < 23.99:
        name, icon, interference = "下弦月", "🌗", "中等（前半夜暗空佳）"
    else:
        name, icon, interference = "残月", "🌘", "低（整夜暗空优秀）"

    return {
        "age_days": round(age, 1),
        "phase_fraction": round(phase_frac, 3),
        "illumination_pct": illum_pct,
        "phase_name": name,
        "icon": icon,
        "interference": interference,
        "is_dark_sky_moon": illum_pct <= 25,
        "is_full_moon": 13.8 <= age <= 15.8,
    }


def _nearest_peak_delta(target: date, peak_md: tuple[int, int]) -> int:
    """计算 target 距离该流星雨最近一次极大日的天数差（正数=距极大还有几天，0=当晚极大，负数=已过极大）。"""
    best_delta = 999
    for yr in (target.year - 1, target.year, target.year + 1):
        try:
            pk = date(yr, peak_md[0], peak_md[1])
        except ValueError:
            continue
        delta = (pk - target).days
        if abs(delta) < abs(best_delta):
            best_delta = delta
    return best_delta


def _is_date_in_md_range(target: date, start_md: tuple[int, int], end_md: tuple[int, int]) -> bool:
    s_m, s_d = start_md
    e_m, e_d = end_md
    t_md = (target.month, target.day)
    if (s_m, s_d) <= (e_m, e_d):
        return (s_m, s_d) <= t_md <= (e_m, e_d)
    # 跨年区间（如 12/28 ~ 01/12）
    return t_md >= (s_m, s_d) or t_md <= (e_m, e_d)


def get_active_meteor_showers(target_date: date | None = None) -> list[dict[str, Any]]:
    """返回指定日期处于活跃期、极大期或未来 3 天内即将极大的流星雨清单。"""
    d = target_date or datetime.now(CST).date()
    hits: list[dict[str, Any]] = []
    for sh in METEOR_SHOWERS:
        active = _is_date_in_md_range(d, sh["start"], sh["end"])
        days_to_peak = _nearest_peak_delta(d, sh["peak"])
        is_peak = abs(days_to_peak) <= 1
        upcoming_soon = 1 <= days_to_peak <= 3
        if not (active or upcoming_soon):
            continue

        if days_to_peak == 0:
            status_label = "今晚极大"
        elif days_to_peak == 1:
            status_label = "明晚极大"
        elif days_to_peak == -1:
            status_label = "极大次夜"
        elif days_to_peak > 1:
            status_label = f"{days_to_peak}天后极大"
        else:
            status_label = "活跃期"

        hits.append({
            **sh,
            "peak_date_str": f"{sh['peak'][0]:02d}-{sh['peak'][1]:02d}",
            "days_to_peak": days_to_peak,
            "is_peak": is_peak,
            "is_active": active,
            "status_label": status_label,
        })

    # 排序：极大期优先 > 三大/主要流星雨优先 > ZHR 高优先
    hits.sort(key=lambda x: (0 if x["is_peak"] else 1, 0 if x["major"] else 1, -int(x["zhr"])))
    return hits


def calc_milky_way_core(target_date: date | None = None) -> dict[str, Any]:
    """按北半球中纬地区季节推算银河银心（人马座方向）可见时段与拍摄建议。"""
    d = target_date or datetime.now(CST).date()
    m = d.month
    if m in (3, 4):
        return {"in_season": True, "season_label": "春季银河拱桥季", "window": "01:30 ~ 04:30", "tip": "后半夜东南升起低仰角拱桥，极易拍地景合影"}
    if m == 5:
        return {"in_season": True, "season_label": "银河拱桥黄金季", "window": "00:00 ~ 04:00", "tip": "午夜前后横跨东到南天际，全年拱桥构图最佳"}
    if m in (6, 7):
        return {"in_season": True, "season_label": "夏季银河全夜高悬", "window": "21:30 ~ 03:30", "tip": "入夜不久即见明亮银心，整夜适宜深空与竖幅银河"}
    if m == 8:
        return {"in_season": True, "season_label": "夏末银河黄金夜", "window": "20:30 ~ 01:30", "tip": "入夜即升至南方高空，常与英仙座流星雨同框"}
    if m in (9, 10):
        return {"in_season": True, "season_label": "秋夜银河前半夜", "window": "19:30 ~ 22:30", "tip": "天黑后向西南方向拍摄，前半夜即可收工"}
    return {"in_season": False, "season_label": "冬季银河季（无银心）", "window": "21:00 ~ 03:00", "tip": "银心隐于地平线下，推荐拍猎户座冬季银河与星轨"}


def _classify_stargazing(score: int, has_peak_meteor: bool) -> dict[str, str]:
    if score >= 85:
        return {
            "level": "极佳暗空" if not has_peak_meteor else "流星雨绝佳夜",
            "badge": "🌠 绝佳观测夜" if has_peak_meteor else "🌌 银河级晴空",
            "tone": "indigo",
            "color": "#5856d6",
            "sky_grad": "linear-gradient(90deg,#080d24,#162456,#2b3a8c,#5856d6,#30b0c7)",
        }
    if score >= 70:
        return {
            "level": "优质观星",
            "badge": "✨ 优质观星夜",
            "tone": "accent",
            "color": "#007aff",
            "sky_grad": "linear-gradient(90deg,#0f1733,#1e3469,#2e5ca8,#4da1ff)",
        }
    if score >= 50:
        return {
            "level": "局地可见",
            "badge": "🌙 间隙可观",
            "tone": "teal",
            "color": "#30b0c7",
            "sky_grad": "linear-gradient(90deg,#1d283f,#364d73,#5b79a6)",
        }
    return {
        "level": "观测不佳",
        "badge": "☁️ 云遮月扰",
        "tone": "neutral",
        "color": "#8e8e93",
        "sky_grad": "linear-gradient(90deg,#2c3340,#4b5566,#727d8f)",
    }


def _raw_hourly_to_wx_list(raw_h: dict[str, Any]) -> list[dict[str, Any]]:
    """将 Open-Meteo 批量接口返回的列式 hourly 转为 AstroEngine 所需的行式列表。"""
    times = raw_h.get("time") or []
    out: list[dict[str, Any]] = []
    for i, t_str in enumerate(times):
        def _pick(k: str, default: Any = None) -> Any:
            arr = raw_h.get(k)
            if not arr or i >= len(arr) or arr[i] is None:
                return default
            return arr[i]
        out.append({
            "time": t_str,
            "cloud": _pick("cloud_cover", 0.0),
            "cloud_low": _pick("cloud_cover_low", 0.0),
            "cloud_mid": _pick("cloud_cover_mid", 0.0),
            "cloud_high": _pick("cloud_cover_high", 0.0),
            "precip": _pick("precipitation", 0.0),
            "visibility": _pick("visibility", 20000.0),
            "humidity": _pick("relative_humidity_2m", 55.0),
            "wind_speed": _pick("wind_speed_10m", 2.5),
            "temp": _pick("temperature_2m"),
        })
    return out


class AstroEngine:
    """本地天文观星 / 流星雨 / 月相综合评分与 Poster 卡片构建引擎（零外部付费接口）。"""

    def __init__(self) -> None:
        self._national_cache = TTLCache(max_items=4, default_ttl=1800)

    def rank_spots_from_batch(
        self,
        spots: list[dict[str, Any]],
        raw_list: list[dict[str, Any]],
        top_k: int = 5,
        now_cst: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """对批量拉取的全国观测地标进行今夜观星统一打分并按得分降序返回 Top K。"""
        ranked: list[dict[str, Any]] = []
        for idx, spot in enumerate(spots):
            if idx >= len(raw_list):
                break
            fc = raw_list[idx] or {}
            wx_stub = {
                "location_name": spot["name"],
                "hourly": _raw_hourly_to_wx_list(fc.get("hourly") or {}),
                "daily": [],
                "aqi": {},
            }
            ev = self.evaluate_tonight(wx_stub, now_cst=now_cst)
            fac = ev.get("factors") or {}
            ranked.append({
                "name": spot["name"],
                "region": spot.get("region", ""),
                "tag": spot.get("tag", ""),
                "lat": spot["lat"],
                "lon": spot["lon"],
                "score": ev["score"],
                "level": ev["level"],
                "color": ev["color"],
                "best_window": ev["best_window"],
                "clear_hours": ev["clear_hours"],
                "avg_cloud_pct": fac.get("avg_cloud_pct", 0),
            })
        ranked.sort(key=lambda x: (-int(x["score"]), -int(x["clear_hours"]), int(x["avg_cloud_pct"])))
        return ranked[:top_k]

    async def get_china_best_spots(
        self,
        top_k: int = 5,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """单次 Open-Meteo 批量坐标请求评估全国 12 大观星暗空圣地，返回今夜最佳观测地 Top K。"""
        ckey = f"china:astro:{top_k}"
        if not force_refresh:
            cached = self._national_cache.get(ckey)
            if cached is not None:
                return list(cached)

        lats = ",".join(str(s["lat"]) for s in CHINA_STARGAZING_SPOTS)
        lons = ",".join(str(s["lon"]) for s in CHINA_STARGAZING_SPOTS)
        params = {
            "latitude": lats,
            "longitude": lons,
            "hourly": "cloud_cover,cloud_cover_low,cloud_cover_mid,cloud_cover_high,precipitation,visibility,relative_humidity_2m,wind_speed_10m",
            "forecast_days": 2,
            "timezone": "Asia/Shanghai",
            "wind_speed_unit": "ms",
        }
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0)) as client:
                resp = await client.get(FORECAST_URL, params=params)
                resp.raise_for_status()
                raw_list = resp.json()
            if isinstance(raw_list, dict):
                raw_list = [raw_list]
            ranked = self.rank_spots_from_batch(CHINA_STARGAZING_SPOTS, raw_list, top_k=top_k)
            if ranked:
                self._national_cache.set(ckey, ranked)
            return ranked
        except Exception as exc:
            logger.warning("National stargazing spots fetch failed: %s", exc)
            return []

    def evaluate_tonight(
        self,
        wx: dict[str, Any],
        now_cst: datetime | None = None,
    ) -> dict[str, Any]:
        now = now_cst or datetime.now(CST)
        today_str = now.strftime("%Y-%m-%d")
        tomorrow_str = (now + timedelta(days=1)).strftime("%Y-%m-%d")
        hourly = wx.get("hourly") or []
        daily = wx.get("daily") or []
        aqi = wx.get("aqi") or {}
        city_name = str(wx.get("location_name") or "城市")

        # 筛选今夜 20:00 ~ 次日 05:00 逐小时窗口
        night_slots: list[dict[str, Any]] = []
        for h in hourly:
            t_str = str(h.get("time") or "")
            if len(t_str) < 13:
                continue
            d_part = t_str[:10]
            try:
                hr = int(t_str[11:13])
            except ValueError:
                continue
            if (d_part == today_str and hr >= 20) or (d_part == tomorrow_str and hr <= 5):
                night_slots.append(h)

        # 兼容测试用例或跨时区数据：若未命中则取前 10 个小时做兜底
        if not night_slots:
            night_slots = hourly[:10]

        moon = calc_moon_phase(now.replace(hour=23, minute=0, second=0, microsecond=0))
        milky_way = calc_milky_way_core(now.date())
        showers = get_active_meteor_showers(now.date())
        primary_shower = showers[0] if showers else None

        # 计算每小时暗空云量与可观测性
        slot_details: list[dict[str, Any]] = []
        weighted_clouds: list[float] = []
        vis_list: list[float] = []
        rh_list: list[float] = []
        wind_list: list[float] = []
        precip_sum = 0.0

        for h in night_slots:
            c_low = float(h.get("cloud_low") if h.get("cloud_low") is not None else (h.get("cloud") or 0.0))
            c_mid = float(h.get("cloud_mid") if h.get("cloud_mid") is not None else (h.get("cloud") or 0.0))
            c_high = float(h.get("cloud_high") if h.get("cloud_high") is not None else (h.get("cloud") or 0.0))
            c_tot = float(h.get("cloud") if h.get("cloud") is not None else max(c_low, c_mid, c_high))
            # 观星对低中云极敏感，薄高云仍有穿透性
            eff_cloud = min(100.0, max(c_low * 0.65 + c_mid * 0.30 + c_high * 0.15, c_tot * 0.72))
            prec = float(h.get("precip") or 0.0)
            vis_km = float(h.get("visibility") if h.get("visibility") is not None else 20000.0) / 1000.0
            rh = float(h.get("humidity") if h.get("humidity") is not None else 60.0)
            wspd = float(h.get("wind_speed") if h.get("wind_speed") is not None else 3.0)

            weighted_clouds.append(eff_cloud)
            vis_list.append(vis_km)
            rh_list.append(rh)
            wind_list.append(wspd)
            precip_sum += prec

            slot_ok = eff_cloud <= 32.0 and prec < 0.1
            t_str = str(h.get("time") or "")
            slot_details.append({
                "time": t_str,
                "hm": t_str[11:16] if len(t_str) >= 16 else "--:--",
                "cloud": int(round(c_tot)),
                "eff_cloud": int(round(eff_cloud)),
                "precip": round(prec, 2),
                "temp": h.get("temp"),
                "clear": slot_ok,
            })

        avg_cloud = sum(weighted_clouds) / len(weighted_clouds) if weighted_clouds else 50.0
        avg_vis = sum(vis_list) / len(vis_list) if vis_list else 18.0
        avg_rh = sum(rh_list) / len(rh_list) if rh_list else 65.0
        avg_wind = sum(wind_list) / len(wind_list) if wind_list else 3.0

        # 寻找最长连续晴空观测窗
        best_run: list[dict[str, Any]] = []
        cur_run: list[dict[str, Any]] = []
        for sd in slot_details:
            if sd["clear"]:
                cur_run.append(sd)
                if len(cur_run) > len(best_run):
                    best_run = list(cur_run)
            else:
                cur_run = []

        if best_run:
            win_start = best_run[0]["hm"]
            win_end = best_run[-1]["hm"]
            clear_hours = len(best_run)
            best_window = f"{win_start} ~ {win_end} ({clear_hours}h晴空)"
        elif slot_details:
            best_slot = min(slot_details, key=lambda x: x["eff_cloud"])
            win_start = best_slot["hm"]
            win_end = best_slot["hm"]
            clear_hours = 0
            best_window = f"{win_start} 前后云量最少({best_slot['cloud']}%)"
        else:
            win_start, win_end, clear_hours, best_window = "21:00", "04:00", 0, "暂无夜间数据"

        # 1. 云量得分（0~100）：若存在 >=3h 连续晴空，取最佳晴空段加权鼓励，而非被整夜其余时段拉死
        if best_run:
            run_avg_cloud = sum(x["eff_cloud"] for x in best_run) / len(best_run)
            eff_cloud_for_score = run_avg_cloud * 0.65 + avg_cloud * 0.35
        else:
            eff_cloud_for_score = avg_cloud
        cloud_score = max(0.0, min(100.0, 100.0 - eff_cloud_for_score * 1.15))

        # 2. 月光干扰得分（0~100）：照明率 0% -> 100 分，100% -> 22 分
        moon_score = max(20.0, min(100.0, 100.0 - moon["illumination_pct"] * 0.78))

        # 3. 大气通透度得分（0~100）：能见度 + 湿度 + AOD + US AQI
        vis_s = max(15.0, min(100.0, (avg_vis / 24.0) * 100.0))
        rh_s = 100.0 if avg_rh <= 65.0 else max(25.0, 100.0 - (avg_rh - 65.0) * 2.1)
        aod_val = aqi.get("aod")
        us_aqi = aqi.get("us_aqi")
        air_pen = 0.0
        if aod_val is not None:
            try:
                aod_f = float(aod_val)
                if aod_f > 0.4:
                    air_pen += min(28.0, (aod_f - 0.4) * 35.0)
                elif aod_f < 0.2:
                    air_pen -= 6.0
            except (TypeError, ValueError):
                pass
        if us_aqi is not None:
            try:
                if float(us_aqi) > 100:
                    air_pen += min(22.0, (float(us_aqi) - 100.0) * 0.15)
            except (TypeError, ValueError):
                pass
        transparency_score = max(10.0, min(100.0, vis_s * 0.55 + rh_s * 0.45 - air_pen))

        # 4. 宁静度得分（微风平稳、无降水）
        seeing_score = max(25.0, min(100.0, 100.0 - max(0.0, avg_wind - 2.5) * 7.5))

        raw = (
            cloud_score * 0.48
            + moon_score * 0.22
            + transparency_score * 0.20
            + seeing_score * 0.10
        )
        if precip_sum >= 1.0:
            raw *= 0.25
        elif precip_sum >= 0.2:
            raw *= 0.55

        score = max(0, min(100, int(round(raw))))
        has_peak_meteor = bool(primary_shower and primary_shower.get("is_peak"))
        meta = _classify_stargazing(score, has_peak_meteor)

        # 计算自动隐藏时间（次日日出后 30 分钟，兜底次日 07:00）
        ends_at_iso = ""
        try:
            tmr_sunrise = (daily[1].get("sunrise") if len(daily) > 1 else None) or f"{tomorrow_str}T06:30"
            dt_sr = datetime.strptime(str(tmr_sunrise)[:16], "%Y-%m-%dT%H:%M").replace(tzinfo=CST)
            ends_at_iso = (dt_sr + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%S+08:00")
        except Exception:
            ends_at_iso = f"{tomorrow_str}T07:00:00+08:00"

        # 归因摘要
        reasons: list[str] = []
        if clear_hours >= 4:
            reasons.append(f"夜间连续晴空{clear_hours}h")
        elif avg_cloud <= 35:
            reasons.append(f"夜间少云({int(round(avg_cloud))}%)")
        else:
            reasons.append(f"夜间云量偏多({int(round(avg_cloud))}%)")
        reasons.append(f"{moon['icon']}{moon['phase_name']}(亮度{moon['illumination_pct']}%)")
        if primary_shower:
            reasons.append(f"☄️{primary_shower['name']}({primary_shower['status_label']}·ZHR{primary_shower['zhr']})")
        elif aod_val is not None and float(aod_val) < 0.25:
            reasons.append(f"通透度极佳(AOD {float(aod_val):.2f})")

        return {
            "location_name": city_name,
            "date": today_str,
            "score": score,
            "level": meta["level"],
            "badge": meta["badge"],
            "tone": meta["tone"],
            "color": meta["color"],
            "sky_grad": meta["sky_grad"],
            "best_window": best_window,
            "window_start": win_start,
            "window_end": win_end,
            "clear_hours": clear_hours,
            "ends_at": ends_at_iso,
            "summary_reason": " · ".join(reasons[:3]),
            "moon": moon,
            "milky_way": milky_way,
            "meteor_showers": showers,
            "primary_shower": primary_shower,
            "factors": {
                "cloud_score": int(round(cloud_score)),
                "moon_score": int(round(moon_score)),
                "transparency_score": int(round(transparency_score)),
                "seeing_score": int(round(seeing_score)),
                "avg_cloud_pct": int(round(avg_cloud)),
                "avg_vis_km": round(avg_vis, 1),
                "avg_humidity": int(round(avg_rh)),
                "avg_wind_ms": round(avg_wind, 1),
                "min_night_temp": round(min((float(s["temp"]) for s in slot_details if s.get("temp") is not None), default=0.0), 1) if any(s.get("temp") is not None for s in slot_details) else None,
                "aod": round(float(aod_val), 2) if aod_val is not None else None,
            },
            "night_slots": slot_details,
        }


def build_astro_html_block(astro_data: dict[str, Any]) -> dict[str, Any]:
    """构建 100% 纯 HTML+CSS（Poster mode=inline 白名单）天文观星 / 流星雨可视化面板。"""
    city_name = str(astro_data.get("location_name") or "城市")
    fac = astro_data.get("factors") or {}
    moon = astro_data.get("moon") or {}
    milky_way = astro_data.get("milky_way") or {}
    shower = astro_data.get("primary_shower")
    slots = astro_data.get("night_slots") or []

    # 1. 顶部暗空星轨条 + 最佳窗口
    meteor_banner = ""
    if shower:
        meteor_banner = (
            f"<div style='margin-top:8px;padding:7px 10px;border-radius:10px;"
            f"background:rgba(88,86,214,0.12);border:1px solid rgba(88,86,214,0.28);font-size:11px'>"
            f"<strong style='color:#5856d6'>☄️ {html.escape(shower['name'])} · {html.escape(shower['status_label'])}</strong>"
            f"<div style='color:#8e8e93;margin-top:2px'>ZHR 约 {shower['zhr']}/时 · 辐射点：{html.escape(shower['radiant'])} · 母体：{html.escape(shower['parent'])}</div>"
            f"</div>"
        )
    mw_banner = ""
    if milky_way:
        mw_col = "#30b0c7" if milky_way.get("in_season") else "#8e8e93"
        mw_banner = (
            f"<div style='margin-top:6px;font-size:11px;color:#8e8e93'>"
            f"<strong style='color:{mw_col}'>🌌 {html.escape(str(milky_way.get('season_label', '')))}</strong>"
            f" ({html.escape(str(milky_way.get('window', '')))}) · {html.escape(str(milky_way.get('tip', '')))}"
            f"</div>"
        )
    cel_events = astro_data.get("celestial_events") or []
    cel_banner = ""
    if cel_events:
        ev0 = cel_events[0]
        cel_banner = (
            f"<div style='margin-top:6px;padding:6px 9px;border-radius:9px;"
            f"background:rgba(255,149,0,0.10);border:1px solid rgba(255,149,0,0.28);font-size:11px'>"
            f"<strong style='color:#ff9500'>{html.escape(str(ev0.get('icon', '✨')))} 稀缺天象 · {html.escape(str(ev0.get('name', '')))} ({html.escape(str(ev0.get('status_label', '')))})</strong>"
            f"<div style='color:#8e8e93;margin-top:2px'>{html.escape(str(ev0.get('tip', '')))}</div>"
            f"</div>"
        )
    st_passes = astro_data.get("station_passes") or []
    st_banner = ""
    if st_passes:
        p0 = st_passes[0]
        st_banner = (
            f"<div style='margin-top:6px;font-size:11px;color:#8e8e93'>"
            f"<strong style='color:#5856d6'>{html.escape(str(p0.get('icon', '🛰️')))} 空间站过境</strong> · "
            f"{html.escape(str(p0.get('name', '')))} {html.escape(str(p0.get('start_cst', '')))}~{html.escape(str(p0.get('end_cst', '')))} "
            f"(最高仰角 {p0.get('max_elev', '--')}° · {p0.get('start_dir', '')}→{p0.get('end_dir', '')})"
            f"</div>"
        )

    header_html = (
        f"<div style='margin-bottom:12px;padding-bottom:10px;border-bottom:1px solid rgba(120,120,128,0.16)'>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:6px;flex-wrap:wrap'>"
        f"<strong style='font-size:13px'>{html.escape(city_name)} · 今夜观星暗空指数</strong>"
        f"<span style='font-size:11px;font-weight:700;color:{astro_data.get('color', '#5856d6')}'>"
        f"{html.escape(str(moon.get('icon', '🌙')))} {html.escape(str(moon.get('phase_name', '月相')))} · 亮度 {moon.get('illumination_pct', '--')}%</span>"
        f"</div>"
        f"<div style='width:100%;height:12px;border-radius:99px;background-image:{astro_data.get('sky_grad', 'linear-gradient(90deg,#0f1733,#5856d6)')}'></div>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;margin-top:5px;font-size:10px;font-family:monospace;color:#8e8e93'>"
        f"<span>最佳观测窗：{html.escape(str(astro_data.get('best_window', '--')))}</span>"
        f"<span>月龄 {moon.get('age_days', '--')}天</span>"
        f"</div>"
        f"{meteor_banner}{cel_banner}{mw_banner}{st_banner}"
        f"</div>"
    )

    # 2. 四维观星条件条
    bars_spec = [
        ("夜间晴空度", fac.get("cloud_score", 0), "linear-gradient(90deg,#5856d6,#007aff)"),
        ("暗空无月干扰", fac.get("moon_score", 0), "linear-gradient(90deg,#30b0c7,#5856d6)"),
        ("大气通透度", fac.get("transparency_score", 0), "linear-gradient(90deg,#34c759,#30b0c7)"),
        ("气流宁静度", fac.get("seeing_score", 0), "linear-gradient(90deg,#ff9500,#34c759)"),
    ]
    rows = []
    for lbl, val, grad in bars_spec:
        pct = max(0, min(100, int(val)))
        w = "0%" if pct == 0 else f"{max(4, pct)}%"
        rows.append(
            f"<div style='display:flex;align-items:center;gap:8px;margin-bottom:6px;font-size:11px'>"
            f"<span style='width:92px;color:#8e8e93;flex-shrink:0'>{html.escape(lbl)}</span>"
            f"<div style='flex:1;height:7px;background:rgba(120,120,128,0.16);border-radius:99px'>"
            f"<div style='width:{w};height:7px;border-radius:99px;background-image:{grad}'></div>"
            f"</div>"
            f"<span style='width:34px;text-align:right;font-family:monospace;font-weight:700'>{pct}%</span>"
            f"</div>"
        )
    factors_html = (
        f"<div style='margin-bottom:10px;padding-bottom:6px;border-bottom:1px solid rgba(120,120,128,0.16)'>"
        f"{''.join(rows)}"
        f"</div>"
    )

    # 3. 今夜逐时晴空条（展示云量越低柱子越亮越高）
    cols = []
    for sd in slots[:10]:
        clarity = max(0, min(100, 100 - int(sd.get("eff_cloud", 50))))
        bar_h = max(4, int(round((clarity / 100.0) * 44)))
        bar_grad = (
            "linear-gradient(180deg,#5856d6,#30b0c7)" if sd.get("clear")
            else "linear-gradient(180deg,#6c7587,#9aa3b2)"
        )
        cols.append(
            f"<div style='flex:1;min-width:22px;display:flex;flex-direction:column;align-items:center;gap:2px'>"
            f"<span style='font-size:8px;font-family:monospace;color:#8e8e93'>{sd.get('cloud', 0)}%</span>"
            f"<div style='height:46px;display:flex;align-items:flex-end;justify-content:center;width:100%'>"
            f"<div style='width:8px;height:{bar_h}px;border-radius:3px 3px 1px 1px;background-image:{bar_grad}'></div>"
            f"</div>"
            f"<span style='font-size:8px;font-family:monospace;color:#8e8e93'>{html.escape(str(sd.get('hm', ''))[:2])}时</span>"
            f"</div>"
        )

    slots_html = (
        f"<div>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:5px'>"
        f"<strong style='font-size:12px'>今夜逐时晴空窗口（顶部为云量%）</strong>"
        f"<span style='font-size:10px;color:#8e8e93'>蓝紫=晴空可拍</span>"
        f"</div>"
        f"<div style='display:flex;align-items:stretch;gap:3px;padding:6px 4px 4px;border-radius:10px;background:rgba(120,120,128,0.06)'>"
        f"{''.join(cols)}"
        f"</div>"
        f"</div>"
    )

    # 4. 全国今夜最佳观星 / 流星雨地区 Top 5 榜单（可选）
    national_spots = astro_data.get("national_best_spots") or []
    national_html = ""
    if national_spots:
        spot_rows = []
        for rank_i, sp in enumerate(national_spots[:5], start=1):
            sc = int(sp.get("score") or 0)
            sc_col = "#5856d6" if sc >= 85 else ("#007aff" if sc >= 70 else "#30b0c7")
            border_s = "border-bottom:1px solid rgba(120,120,128,0.12);" if rank_i < min(5, len(national_spots)) else ""
            region_str = f"[{sp.get('region')}] " if sp.get("region") else ""
            spot_rows.append(
                f"<div style='display:flex;align-items:center;justify-content:space-between;gap:6px;padding:5px 2px;{border_s}font-size:11px'>"
                f"<div style='min-width:0'>"
                f"<span style='font-weight:700'>{rank_i}. {html.escape(region_str + str(sp.get('name', '')))}</span>"
                f"<span style='color:#8e8e93;font-size:10px;margin-left:5px'>云{sp.get('avg_cloud_pct', 0)}% · {html.escape(str(sp.get('best_window', '')))}</span>"
                f"</div>"
                f"<span style='font-family:monospace;font-weight:700;color:{sc_col};flex-shrink:0'>{sc}分</span>"
                f"</div>"
            )
        national_html = (
            f"<div style='margin-top:10px;padding-top:10px;border-top:1px solid rgba(120,120,128,0.16)'>"
            f"<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:4px'>"
            f"<strong style='font-size:12px'>🗺️ 全国今夜最佳观看地区 Top {min(5, len(national_spots))}</strong>"
            f"<span style='font-size:10px;color:#8e8e93'>12大暗空基地实况优选</span>"
            f"</div>"
            f"{''.join(spot_rows)}"
            f"</div>"
        )

    # 3b. 夜间穿衣防寒与星空拍摄参数建议
    min_t = fac.get("min_night_temp")
    avg_rh_v = fac.get("avg_humidity")
    dew_tip = "湿度较高注意镜头加装除雾带" if (avg_rh_v is not None and avg_rh_v >= 78) else "空气干爽不易结露"
    cold_tip = f"夜间最低 {min_t}°C 注意防寒保暖" if (min_t is not None and min_t <= 5.0) else (f"夜间最低约 {min_t}°C" if min_t is not None else "")
    shoot_tip = "ISO 1600~3200 · F2.0~2.8 · 15~20s（广角对焦无穷远）" if int(moon.get("illumination_pct") or 50) <= 35 else "月光较亮建议 ISO 400~800 · 8~12s 或拍月色星轨"
    tips_html = (
        f"<div style='margin-top:8px;padding:7px 9px;border-radius:9px;background:rgba(120,120,128,0.07);font-size:10px;color:#8e8e93'>"
        f"🔭 <strong>观测与拍摄建议</strong>：{html.escape(shoot_tip)}"
        + (f" · {html.escape(cold_tip)}" if cold_tip else "")
        + f" · {html.escape(dew_tip)}"
        f"</div>"
    )

    body = (
        f"<section style='border:1px solid rgba(120,120,128,0.18);border-radius:14px;padding:12px 14px'>"
        f"{header_html}{factors_html}{slots_html}{tips_html}{national_html}"
        f"</section>"
    )
    return {"type": "html", "mode": "inline", "html": body}


def kp_to_g_scale(kp: float) -> dict[str, str]:
    """NOAA 地磁暴 G0–G5 分级。"""
    if kp >= 9.0:
        return {"scale": "G5", "label": "极端地磁暴", "tone": "danger", "color": "#ff3b30"}
    if kp >= 8.0:
        return {"scale": "G4", "label": "严重地磁暴", "tone": "danger", "color": "#ff375f"}
    if kp >= 7.0:
        return {"scale": "G3", "label": "强烈地磁暴", "tone": "warning", "color": "#ff9500"}
    if kp >= 6.0:
        return {"scale": "G2", "label": "中等地磁暴", "tone": "teal", "color": "#30b0c7"}
    if kp >= 5.0:
        return {"scale": "G1", "label": "轻微地磁暴", "tone": "accent", "color": "#007aff"}
    return {"scale": "G0", "label": "地磁平静", "tone": "neutral", "color": "#8e8e93"}


def estimate_aurora_visibility(lat: float, kp: float, avg_night_cloud: float | None = None) -> dict[str, Any]:
    """结合城市纬度与 Kp 估算极光可视可能性。"""
    abs_lat = abs(float(lat))
    # 经验近似：极光卵南缘地理纬度约 67° - (Kp - 1) * 3.1°
    oval_lat = max(30.0, 67.0 - max(0.0, kp - 1.0) * 3.1)
    # 摄影机低空地平线可视范围较极光卵再向低纬延伸约 6°
    photo_lat = max(24.0, oval_lat - 6.0)

    if abs_lat >= oval_lat:
        chance, hint = "高概率肉眼/摄影可见", f"极光卵已覆盖至约 {oval_lat:.0f}° 纬线"
    elif abs_lat >= photo_lat:
        chance, hint = "低空摄影有机会", f"朝北地平线长曝光可尝试捕捉（极光边界约 {oval_lat:.0f}°）"
    elif kp >= 8.0:
        chance, hint = "罕见强地磁暴关注", f"G4+ 强暴期间中低纬偶见红绿极光（需极通透北向视野）"
    else:
        chance, hint = "本地纬度偏低", f"当前极光卵边界约 {oval_lat:.0f}°，高纬地区可见"

    cloud_note = ""
    if avg_night_cloud is not None:
        if avg_night_cloud <= 30:
            cloud_note = f"今夜少云({int(round(avg_night_cloud))}%)利观测"
        elif avg_night_cloud <= 65:
            cloud_note = f"今夜多云({int(round(avg_night_cloud))}%)需守云隙"
        else:
            cloud_note = f"今夜云层较厚({int(round(avg_night_cloud))}%)"

    return {
        "abs_lat": round(abs_lat, 2),
        "oval_lat": round(oval_lat, 1),
        "chance": chance,
        "hint": hint,
        "cloud_note": cloud_note,
    }


def _parse_noaa_kp_rows(raw: Any) -> list[dict[str, Any]]:
    """解析 NOAA SWPC JSON（同时兼容新版 dict 列表与旧版首行表头二维数组）。"""
    if not isinstance(raw, list) or not raw:
        return []

    out: list[dict[str, Any]] = []
    # 新版格式：[{'time_tag': '2026-12-18T00:00:00', 'Kp'/'kp': 0.33, 'observed': 'observed'}, ...]
    if isinstance(raw[0], dict):
        for item in raw:
            if not isinstance(item, dict):
                continue
            t_raw = str(item.get("time_tag") or "").strip()
            kp_raw = item.get("Kp") if item.get("Kp") is not None else item.get("kp")
            if kp_raw is None:
                kp_raw = item.get("kp_index")
            try:
                kp_val = float(kp_raw)
            except (TypeError, ValueError):
                continue
            status = str(item.get("observed") or "observed").strip().lower()
            out.append({"time_utc": t_raw, "kp": round(kp_val, 2), "status": status})
        return out

    # 旧版格式：[['time_tag', 'Kp', ...], ['2026-12-18 00:00:00', '0.33', ...]]
    if len(raw) < 2:
        return []
    header = [str(x).lower() for x in raw[0]] if isinstance(raw[0], list) else []
    kp_idx = 1
    for i, col in enumerate(header):
        if col in ("kp", "kp_index"):
            kp_idx = i
            break
    status_idx = header.index("observed") if "observed" in header else None

    for row in raw[1:]:
        if not isinstance(row, list) or len(row) <= kp_idx:
            continue
        t_raw = str(row[0] or "").strip()
        try:
            kp_val = float(row[kp_idx])
        except (TypeError, ValueError):
            continue
        status = str(row[status_idx]).lower() if (status_idx is not None and len(row) > status_idx) else "observed"
        out.append({"time_utc": t_raw, "kp": round(kp_val, 2), "status": status})
    return out


class AuroraEngine:
    """NOAA SWPC 地磁暴 Kp 指数与极光监测引擎（免费免 Key，20 分钟缓存）。"""

    def __init__(self) -> None:
        self._cache = TTLCache(max_items=8, default_ttl=1200)
        self._spots_cache = TTLCache(max_items=4, default_ttl=1800)

    @staticmethod
    def rank_aurora_spots(
        spots: list[dict[str, Any]],
        clouds_by_idx: list[float | None],
        peak_kp: float,
        top_k: int = 5,
    ) -> list[dict[str, Any]]:
        """结合地理纬度极光卵距离与今夜平均云量，对全国极光观测地标评分并排序。"""
        ranked: list[dict[str, Any]] = []
        for idx, spot in enumerate(spots):
            avg_c = clouds_by_idx[idx] if idx < len(clouds_by_idx) else None
            vis = estimate_aurora_visibility(spot["lat"], peak_kp, avg_night_cloud=avg_c)
            # 纬度优势分（0~60）+ 晴空分（0~40）
            lat_bonus = max(0.0, min(60.0, (float(spot["lat"]) - 36.0) * 3.2))
            if float(spot["lat"]) >= float(vis["oval_lat"]):
                lat_bonus = min(60.0, lat_bonus + 12.0)
            cloud_bonus = 40.0 * (1.0 - min(100.0, float(avg_c if avg_c is not None else 45.0)) / 100.0)
            rec_score = max(0, min(100, int(round(lat_bonus + cloud_bonus))))
            ranked.append({
                "name": spot["name"],
                "region": spot.get("region", ""),
                "lat": spot["lat"],
                "lon": spot["lon"],
                "score": rec_score,
                "avg_cloud_pct": int(round(avg_c)) if avg_c is not None else None,
                "chance": vis["chance"],
                "cloud_note": vis["cloud_note"],
            })
        ranked.sort(key=lambda x: (-int(x["score"]), -float(x["lat"])))
        return ranked[:top_k]

    async def get_china_best_aurora_spots(
        self,
        peak_kp: float,
        top_k: int = 5,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """单次批量查询中国 8 大中高纬极光地标今夜云量，结合 Kp 给出全国最佳极光观测地 Top K。"""
        ckey = f"china:aurora:{round(float(peak_kp), 1)}:{top_k}"
        if not force_refresh:
            cached = self._spots_cache.get(ckey)
            if cached is not None:
                return list(cached)

        lats = ",".join(str(s["lat"]) for s in CHINA_AURORA_SPOTS)
        lons = ",".join(str(s["lon"]) for s in CHINA_AURORA_SPOTS)
        params = {
            "latitude": lats,
            "longitude": lons,
            "hourly": "cloud_cover",
            "forecast_days": 2,
            "timezone": "Asia/Shanghai",
        }
        clouds: list[float | None] = [None] * len(CHINA_AURORA_SPOTS)
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0)) as client:
                resp = await client.get(FORECAST_URL, params=params)
                resp.raise_for_status()
                raw_list = resp.json()
            if isinstance(raw_list, dict):
                raw_list = [raw_list]
            now_cst = datetime.now(CST)
            today_str = now_cst.strftime("%Y-%m-%d")
            tomorrow_str = (now_cst + timedelta(days=1)).strftime("%Y-%m-%d")
            for idx, fc in enumerate(raw_list[:len(CHINA_AURORA_SPOTS)]):
                h = (fc or {}).get("hourly") or {}
                times = h.get("time") or []
                cc = h.get("cloud_cover") or []
                vals = []
                for i, t_str in enumerate(times):
                    if i >= len(cc) or cc[i] is None or len(t_str) < 13:
                        continue
                    d_p = t_str[:10]
                    try:
                        hr = int(t_str[11:13])
                    except ValueError:
                        continue
                    if (d_p == today_str and hr >= 20) or (d_p == tomorrow_str and hr <= 5):
                        vals.append(float(cc[i]))
                if vals:
                    clouds[idx] = sum(vals) / len(vals)
        except Exception as exc:
            logger.warning("National aurora spots cloud fetch failed: %s", exc)

        ranked = self.rank_aurora_spots(CHINA_AURORA_SPOTS, clouds, peak_kp=peak_kp, top_k=top_k)
        self._spots_cache.set(ckey, ranked)
        return ranked

    async def get_aurora_status(
        self,
        lat: float = 39.9,
        lon: float = 116.4,
        name: str = "",
        avg_night_cloud: float | None = None,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        base_key = "noaa:kp:global"
        kp_bundle = None if force_refresh else self._cache.get(base_key)

        if kp_bundle is None:
            observed_rows: list[dict[str, Any]] = []
            forecast_rows: list[dict[str, Any]] = []
            source_ok = False
            err_msg = ""
            try:
                async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0)) as client:
                    obs_resp, fc_resp = await client.get(NOAA_KP_OBSERVED_URL), None
                    try:
                        fc_resp = await client.get(NOAA_KP_FORECAST_URL)
                    except Exception as exc:
                        err_msg = str(exc)
                    if obs_resp.status_code == 200:
                        observed_rows = _parse_noaa_kp_rows(obs_resp.json())
                        source_ok = bool(observed_rows)
                    if fc_resp is not None and fc_resp.status_code == 200:
                        forecast_rows = _parse_noaa_kp_rows(fc_resp.json())
                        source_ok = source_ok or bool(forecast_rows)
            except Exception as exc:
                err_msg = str(exc)
                logger.warning("NOAA SWPC fetch failed: %s", exc)

            kp_bundle = {
                "observed": observed_rows[-16:],
                "forecast": forecast_rows,
                "source_ok": source_ok,
                "error": err_msg,
                "fetched_at": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
            }
            if source_ok:
                self._cache.set(base_key, kp_bundle)

        return self.summarize_for_location(
            kp_bundle=kp_bundle,
            lat=lat,
            lon=lon,
            name=name,
            avg_night_cloud=avg_night_cloud,
        )

    @staticmethod
    def summarize_for_location(
        kp_bundle: dict[str, Any],
        lat: float,
        lon: float,
        name: str = "",
        avg_night_cloud: float | None = None,
    ) -> dict[str, Any]:
        obs = kp_bundle.get("observed") or []
        fc = kp_bundle.get("forecast") or []

        current_kp = float(obs[-1]["kp"]) if obs else (float(fc[0]["kp"]) if fc else 0.0)
        current_time = obs[-1]["time_utc"] if obs else (fc[0]["time_utc"] if fc else "")

        # 提取未来 24h 预报片段（优先非 observed 行，即 estimated / predicted）
        future_slots = [r for r in fc if r.get("status") != "observed"][:8]
        if not future_slots:
            future_slots = fc[-8:] if fc else obs[-8:]

        next_12h_slots = future_slots[:4]
        max_kp_12h = max([current_kp] + [float(r["kp"]) for r in next_12h_slots])
        max_kp_24h = max([current_kp] + [float(r["kp"]) for r in future_slots])
        peak_kp = round(max_kp_12h, 2)

        g_cur = kp_to_g_scale(current_kp)
        g_peak = kp_to_g_scale(peak_kp)
        vis = estimate_aurora_visibility(lat, peak_kp, avg_night_cloud=avg_night_cloud)

        # 转为北京时间标注（方便展示）
        timeline: list[dict[str, Any]] = []
        for r in future_slots[:8]:
            lbl = str(r.get("time_utc") or "")
            hm_cn = lbl[11:16] if len(lbl) >= 16 else lbl
            try:
                norm_lbl = lbl[:19].replace("T", " ")
                dt_u = datetime.strptime(norm_lbl, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                dt_c = dt_u.astimezone(CST)
                hm_cn = dt_c.strftime("%d日%H时")
            except Exception:
                pass
            g_i = kp_to_g_scale(float(r["kp"]))
            timeline.append({
                "time_utc": lbl,
                "label_cst": hm_cn,
                "kp": float(r["kp"]),
                "scale": g_i["scale"],
                "color": g_i["color"],
                "status": r.get("status", "predicted"),
            })

        ends_at_iso = (datetime.now(CST) + timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%S+08:00")

        return {
            "location_name": name or f"{lat:.2f}°, {lon:.2f}°",
            "lat": round(float(lat), 4),
            "lon": round(float(lon), 4),
            "source_ok": bool(kp_bundle.get("source_ok")),
            "error": kp_bundle.get("error") or "",
            "fetched_at": kp_bundle.get("fetched_at") or "",
            "current_kp": round(current_kp, 2),
            "current_time_utc": current_time,
            "current_scale": g_cur["scale"],
            "current_label": g_cur["label"],
            "peak_kp_12h": peak_kp,
            "peak_kp_24h": round(max_kp_24h, 2),
            "peak_scale": g_peak["scale"],
            "peak_label": g_peak["label"],
            "tone": g_peak["tone"],
            "color": g_peak["color"],
            "visibility": vis,
            "timeline": timeline,
            "ends_at": ends_at_iso,
        }


def build_aurora_html_block(aurora_data: dict[str, Any], city_name: str = "") -> dict[str, Any]:
    """构建 Poster mode=inline 地磁暴 Kp 走势与极光监测 HTML 面板。"""
    c_name = city_name or str(aurora_data.get("location_name") or "城市")
    vis = aurora_data.get("visibility") or {}
    timeline = aurora_data.get("timeline") or []
    peak_kp = float(aurora_data.get("peak_kp_12h") or 0.0)
    peak_pct = max(6, min(100, int(round((peak_kp / 9.0) * 100))))

    cols = []
    for item in timeline[:8]:
        kp = float(item.get("kp") or 0.0)
        bar_h = max(4, int(round((min(9.0, kp) / 9.0) * 52)))
        col = item.get("color") or "#30b0c7"
        cols.append(
            f"<div style='flex:1;min-width:28px;display:flex;flex-direction:column;align-items:center;gap:2px'>"
            f"<span style='font-size:9px;font-family:monospace;font-weight:700;color:{col}'>{kp:.1f}</span>"
            f"<div style='height:54px;display:flex;align-items:flex-end;justify-content:center;width:100%'>"
            f"<div style='width:10px;height:{bar_h}px;border-radius:3px 3px 1px 1px;background:{col}'></div>"
            f"</div>"
            f"<span style='font-size:8px;font-family:monospace;color:#8e8e93;white-space:nowrap'>{html.escape(str(item.get('label_cst', '')))}</span>"
            f"</div>"
        )

    chart_html = (
        f"<div style='display:flex;align-items:stretch;gap:4px;padding:6px 4px 4px;border-radius:10px;background:rgba(120,120,128,0.06)'>"
        f"{''.join(cols)}"
        f"</div>"
        if cols else "<div style='font-size:11px;color:#8e8e93'>暂无 NOAA SWPC 预报序列</div>"
    )

    # 全国最佳极光观测地 Top 5 榜单（可选）
    national_spots = aurora_data.get("national_best_spots") or []
    national_html = ""
    if national_spots:
        rows = []
        for rank_i, sp in enumerate(national_spots[:5], start=1):
            c_txt = f"云{sp['avg_cloud_pct']}%" if sp.get("avg_cloud_pct") is not None else "云量未知"
            border_s = "border-bottom:1px solid rgba(120,120,128,0.12);" if rank_i < min(5, len(national_spots)) else ""
            rows.append(
                f"<div style='display:flex;align-items:center;justify-content:space-between;gap:6px;padding:5px 2px;{border_s}font-size:11px'>"
                f"<div style='min-width:0'>"
                f"<span style='font-weight:700'>{rank_i}. {html.escape(str(sp.get('name', '')))}</span>"
                f"<span style='color:#8e8e93;font-size:10px;margin-left:5px'>{sp.get('lat', '')}°N · {c_txt}</span>"
                f"</div>"
                f"<span style='font-size:10px;font-weight:700;color:#30b0c7;flex-shrink:0'>{html.escape(str(sp.get('chance', '')))}</span>"
                f"</div>"
            )
        national_html = (
            f"<div style='margin-top:10px;padding-top:10px;border-top:1px solid rgba(120,120,128,0.16)'>"
            f"<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:4px'>"
            f"<strong style='font-size:12px'>🗺️ 全国最佳极光观测地区 Top {min(5, len(national_spots))}</strong>"
            f"<span style='font-size:10px;color:#8e8e93'>按纬度 + 今夜晴空优选</span>"
            f"</div>"
            f"{''.join(rows)}"
            f"</div>"
        )

    flare = aurora_data.get("solar_flare") or {}
    r_sc = str(flare.get("r_scale") or "R0")
    s_sc = str(flare.get("s_scale") or "S0")
    g_sc = str(aurora_data.get("peak_scale") or "G0")
    rsg_bar = (
        f"<div style='display:flex;gap:6px;margin-bottom:8px;font-size:10px'>"
        f"<div style='flex:1;padding:6px 8px;border-radius:8px;background:rgba(120,120,128,0.07);text-align:center'>"
        f"<div style='color:#8e8e93'>地磁暴 (G)</div><strong style='font-family:monospace;font-size:12px;color:{aurora_data.get('color', '#30b0c7')}'>{html.escape(g_sc)}</strong></div>"
        f"<div style='flex:1;padding:6px 8px;border-radius:8px;background:rgba(120,120,128,0.07);text-align:center'>"
        f"<div style='color:#8e8e93'>耀斑中断 (R)</div><strong style='font-family:monospace;font-size:12px;color:{'#ff3b30' if flare.get('is_major_flare') else '#ff9500' if r_sc != 'R0' else '#8e8e93'}'>{html.escape(r_sc)}</strong></div>"
        f"<div style='flex:1;padding:6px 8px;border-radius:8px;background:rgba(120,120,128,0.07);text-align:center'>"
        f"<div style='color:#8e8e93'>辐射风暴 (S)</div><strong style='font-family:monospace;font-size:12px;color:{'#ff9500' if s_sc != 'S0' else '#8e8e93'}'>{html.escape(s_sc)}</strong></div>"
        f"</div>"
    )
    flare_html = ""
    if flare and flare.get("source_ok"):
        fl_col = "#ff3b30" if flare.get("is_major_flare") else "#ff9500" if int(flare.get("rank") or 0) >= 2 else "#8e8e93"
        flare_html = (
            f"<div style='margin-bottom:8px;padding:6px 9px;border-radius:9px;"
            f"background:rgba(255,149,0,0.08);border:1px solid rgba(255,149,0,0.22);font-size:11px'>"
            f"<strong style='color:{fl_col}'>☀️ 太阳耀斑前置监测 · {html.escape(r_sc)} / {html.escape(s_sc)} ({html.escape(str(flare.get('latest_class', '--')))})</strong>"
            f"<div style='color:#8e8e93;margin-top:2px'>{html.escape(str(flare.get('precursor_tip', '')))}</div>"
            f"</div>"
        )
    aurora_tip = (
        f"<div style='margin-top:8px;padding:7px 9px;border-radius:9px;background:rgba(120,120,128,0.07);font-size:10px;color:#8e8e93'>"
        f"📷 <strong>极光守候建议</strong>：面向<strong>正北无光害地平线</strong>，手机夜景/相机 ISO 1600~3200 · 5~10s 曝光；当 Kp≥6（G2+）时漠河/根河/禾木极易出红绿光柱。"
        f"</div>"
    )

    body = (
        f"<section style='border:1px solid rgba(120,120,128,0.18);border-radius:14px;padding:12px 14px'>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:6px;flex-wrap:wrap'>"
        f"<strong style='font-size:13px'>🌌 NOAA 地磁暴实时监测 · {html.escape(c_name)}</strong>"
        f"<span style='font-size:11px;font-weight:700;color:{aurora_data.get('color', '#30b0c7')}'>"
        f"{html.escape(g_sc)} · {html.escape(str(aurora_data.get('peak_label', '平静')))}</span>"
        f"</div>"
        f"<div style='width:100%;height:10px;border-radius:99px;background:rgba(120,120,128,0.16);margin-bottom:8px'>"
        f"<div style='width:{peak_pct}%;height:10px;border-radius:99px;background-image:linear-gradient(90deg,#34c759,#30b0c7,#af52de,#ff375f)'></div>"
        f"</div>"
        f"{rsg_bar}"
        f"<div style='font-size:11px;margin-bottom:8px'>"
        f"<strong>{html.escape(str(vis.get('chance', '')))}</strong>"
        f"<span style='color:#8e8e93'> · {html.escape(str(vis.get('hint', '')))}</span>"
        f"{(' · ' + html.escape(str(vis.get('cloud_note')))) if vis.get('cloud_note') else ''}"
        f"</div>"
        f"{flare_html}"
        f"<div style='font-size:11px;font-weight:700;margin-bottom:5px'>未来 24 小时 Kp 指数走势（北京时间）</div>"
        f"{chart_html}"
        f"{aurora_tip}"
        f"{national_html}"
        f"</section>"
    )
    return {"type": "html", "mode": "inline", "html": body}
