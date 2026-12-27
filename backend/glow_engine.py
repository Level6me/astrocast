from __future__ import annotations

import html
import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from .cache import TTLCache, quantize_coord
from .open_meteo import FORECAST_URL

logger = logging.getLogger("gfs.glow")
CST = timezone(timedelta(hours=8))

# 全国 12 大经典朝霞 / 晚霞（火烧云）出片地标
CHINA_GLOW_SPOTS: list[dict[str, Any]] = [
    {"name": "厦门环岛路", "region": "华东", "lat": 24.44, "lon": 118.14},
    {"name": "青岛栈桥", "region": "华东", "lat": 36.06, "lon": 120.32},
    {"name": "三亚海棠湾", "region": "华南", "lat": 18.36, "lon": 109.74},
    {"name": "云南大理洱海", "region": "西南", "lat": 25.70, "lon": 100.19},
    {"name": "青海湖二郎剑", "region": "西北", "lat": 36.60, "lon": 100.48},
    {"name": "杭州西湖", "region": "华东", "lat": 30.25, "lon": 120.14},
    {"name": "上海外滩", "region": "华东", "lat": 31.24, "lon": 121.49},
    {"name": "北京景山", "region": "华北", "lat": 39.92, "lon": 116.39},
    {"name": "深圳湾海滨", "region": "华南", "lat": 22.52, "lon": 113.95},
    {"name": "重庆南山", "region": "西南", "lat": 29.55, "lon": 106.62},
    {"name": "武汉东湖", "region": "华中", "lat": 30.55, "lon": 114.40},
    {"name": "桂林漓江", "region": "华南", "lat": 24.97, "lon": 110.49},
]


def calc_solar_azimuth(lat_deg: float, date_str: str, is_sunset: bool = True) -> float:
    """
    计算指定纬度与日期的日落/日出太阳方位角（度，正北=0，正东=90，正南=180，正西=270）。
    冬季北半球日落偏西南（~243°），夏季偏西北（~297°）；日出关于南北轴对称。
    """
    try:
        doy = datetime.strptime(date_str[:10], "%Y-%m-%d").timetuple().tm_yday
    except Exception:
        doy = 172
    # 太阳赤纬角近似（度）
    decl_deg = -23.44 * math.cos(math.radians((360.0 / 365.0) * (doy + 10)))
    lat_r = math.radians(max(-66.0, min(66.0, lat_deg)))
    decl_r = math.radians(decl_deg)
    cos_az = math.sin(decl_r) / max(0.15, math.cos(lat_r))
    cos_az = max(-1.0, min(1.0, cos_az))
    az_from_north = math.degrees(math.acos(cos_az))  # 0..180（日出在东半侧）
    return round(360.0 - az_from_north, 1) if is_sunset else round(az_from_north, 1)


def offset_point_km(lat_deg: float, lon_deg: float, bearing_deg: float, dist_km: float) -> tuple[float, float]:
    """沿方位角 bearing_deg 向前推算 dist_km 处的球面经纬度，用于检测日落/日出上游光路云量。"""
    r_earth = 6371.0
    ang = dist_km / r_earth
    lat1 = math.radians(lat_deg)
    lon1 = math.radians(lon_deg)
    brng = math.radians(bearing_deg)

    lat2 = math.asin(
        math.sin(lat1) * math.cos(ang) + math.cos(lat1) * math.sin(ang) * math.cos(brng)
    )
    lon2 = lon1 + math.atan2(
        math.sin(brng) * math.sin(ang) * math.cos(lat1),
        math.cos(ang) - math.sin(lat1) * math.sin(lat2),
    )
    lon_norm = ((math.degrees(lon2) + 180.0) % 360.0) - 180.0
    return round(math.degrees(lat2), 4), round(lon_norm, 4)


def _safe_float(arr: list[Any] | None, idx: int, default: float = 0.0) -> float:
    if not arr or idx < 0 or idx >= len(arr) or arr[idx] is None:
        return default
    try:
        return float(arr[idx])
    except (TypeError, ValueError):
        return default


def _classify_glow(score: int, is_sunset: bool, high_c: float, mid_c: float) -> dict[str, str]:
    kind_cn = "晚霞" if is_sunset else "朝霞"
    if score >= 85:
        return {
            "level": "火烧云高概率",
            "badge": "🔥 火烧云",
            "tone": "danger",
            "color": "#ff375f",
            "palette_name": "紫红绯霞 · 云幕层次丰盈" if high_c >= 35 else "炽烈橙红 · 大范围火烧云",
            "sky_grad": "linear-gradient(90deg,#1d2b64,#7b2ff7,#ff375f,#ff9500,#ffd60a)",
        }
    if score >= 70:
        return {
            "level": f"优质{kind_cn}",
            "badge": f"🌅 优质{kind_cn}",
            "tone": "warning",
            "color": "#ff6b35",
            "palette_name": "橙红渐粉 · 层次分明" if mid_c >= 25 else "绯红金边 · 通透清晰",
            "sky_grad": "linear-gradient(90deg,#2c3e75,#c84b8a,#ff6b35,#ffb347)",
        }
    if score >= 50:
        return {
            "level": "局部彩霞",
            "badge": "🌤️ 局部彩霞",
            "tone": "accent",
            "color": "#ff9500",
            "palette_name": "金橙微霞 · 天际柔和",
            "sky_grad": "linear-gradient(90deg,#3a5a8c,#d48a6a,#f7b267)",
        }
    if score >= 30:
        return {
            "level": "淡霞微晖",
            "badge": "☁️ 淡霞微晖",
            "tone": "neutral",
            "color": "#8e8e93",
            "palette_name": "淡金余晖 · 云层偏少或略厚",
            "sky_grad": "linear-gradient(90deg,#4c5d75,#8a95a5,#d9b48f)",
        }
    return {
        "level": "无霞 / 遮挡",
        "badge": "🌫️ 观赏不佳",
        "tone": "neutral",
        "color": "#8e8e93",
        "palette_name": "云层遮挡或雨雪影响",
        "sky_grad": "linear-gradient(90deg,#3d4654,#636d7c,#8a93a2)",
    }


def _score_single_event(
    local_h: dict[str, Any],
    near_h: dict[str, Any],
    far_h: dict[str, Any],
    idx: int,
    sun_iso: str,
    is_sunset: bool,
    aqi_val: float | None,
    aod_val: float | None = None,
) -> dict[str, Any]:
    """根据本地高/中/低云分层 + 上游 140km/240km 光路开窗 + 通透度计算 0~100 霞光评分。"""
    low_c = _safe_float(local_h.get("cloud_cover_low"), idx, 0.0)
    mid_c = _safe_float(local_h.get("cloud_cover_mid"), idx, 0.0)
    high_c = _safe_float(local_h.get("cloud_cover_high"), idx, 0.0)
    rh = _safe_float(local_h.get("relative_humidity_2m"), idx, 60.0)
    vis_km = _safe_float(local_h.get("visibility"), idx, 18000.0) / 1000.0
    precip_now = _safe_float(local_h.get("precipitation"), idx, 0.0)
    precip_prev = _safe_float(local_h.get("precipitation"), max(0, idx - 2), 0.0)

    # 上游太阳光路云量（140km 与 240km 处的低云与中云决定地平线低角度光线能否穿过）
    near_low = _safe_float(near_h.get("cloud_cover_low"), idx, low_c)
    near_mid = _safe_float(near_h.get("cloud_cover_mid"), idx, mid_c)
    far_low = _safe_float(far_h.get("cloud_cover_low"), idx, low_c)
    far_mid = _safe_float(far_h.get("cloud_cover_mid"), idx, mid_c)

    # 1. 画布评分（0~100）：高云 + 中云合计 40~85% 最佳；过少缺画布，过满易闷暗
    canvas_cov = min(100.0, high_c * 0.85 + mid_c * 0.95)
    if canvas_cov < 8.0:
        canvas_score = 18.0 + canvas_cov * 1.5
    elif canvas_cov <= 68.0:
        canvas_score = 30.0 + ((canvas_cov - 8.0) / 60.0) * 70.0
    elif canvas_cov <= 92.0:
        canvas_score = 100.0 - ((canvas_cov - 68.0) / 24.0) * 20.0
    else:
        canvas_score = 72.0

    # 本地低云遮挡因子（低云 <= 25% 几乎无影响，>= 85% 严重遮挡）
    local_block = max(0.0, (low_c - 22.0) / 78.0)

    # 2. 光路开窗评分（0~100）：上游 140km & 240km 的低云越少、中云不封死，光路越通透
    path_block_pct = (near_low * 0.42 + far_low * 0.38 + near_mid * 0.10 + far_mid * 0.10)
    light_path_score = max(0.0, min(100.0, 100.0 - path_block_pct * 1.08))

    # 3. 大气通透度评分（0~100）：能见度 + 湿度 + AQI
    vis_score = max(15.0, min(100.0, (vis_km / 24.0) * 100.0))
    if 38.0 <= rh <= 76.0:
        rh_score = 95.0
    elif rh < 38.0:
        rh_score = 75.0 + (rh / 38.0) * 20.0
    else:
        rh_score = max(20.0, 95.0 - (rh - 76.0) * 3.0)
    aqi_pen = 0.0
    if aqi_val is not None:
        if aqi_val > 150:
            aqi_pen = min(28.0, (aqi_val - 150.0) * 0.2)
        elif aqi_val > 100:
            aqi_pen = (aqi_val - 100.0) * 0.12
    aod_adj = 0.0
    if aod_val is not None:
        try:
            aod_f = float(aod_val)
            if aod_f < 0.25:
                aod_adj = 6.0
            elif aod_f > 0.60:
                aod_adj = -min(24.0, (aod_f - 0.60) * 32.0)
        except (TypeError, ValueError):
            aod_adj = 0.0
    clarity_score = max(10.0, min(100.0, vis_score * 0.55 + rh_score * 0.45 - aqi_pen + aod_adj))

    # 4. 加权合成 + 本地低云/降水修正 + 雨后初晴彩蛋
    raw = (
        canvas_score * 0.44
        + light_path_score * 0.38
        + clarity_score * 0.18
    )
    raw *= (1.0 - local_block * 0.62)

    # 若当时正在下明显雨雪，直接压低分数；若 2 小时前刚下过雨而此刻停雨且光路开窗，雨后火烧云加分！
    post_rain_bonus = False
    if precip_now >= 1.2:
        raw *= 0.25
    elif precip_now >= 0.3:
        raw *= 0.55
    elif precip_prev >= 0.4 and precip_now < 0.1 and light_path_score >= 45.0:
        raw = min(100.0, raw + 10.0)
        post_rain_bonus = True

    score = max(0, min(100, int(round(raw))))
    meta = _classify_glow(score, is_sunset, high_c, mid_c)

    # 精确推算观赏时间窗
    peak_hm = sun_iso[11:16] if len(sun_iso) >= 16 else ("17:30" if is_sunset else "06:45")
    win_start_hm = peak_hm
    win_end_hm = peak_hm
    ends_at_iso = ""
    try:
        dt_sun = datetime.strptime(sun_iso[:16], "%Y-%m-%dT%H:%M").replace(tzinfo=CST)
        if is_sunset:
            dt_s = dt_sun - timedelta(minutes=15)
            dt_e = dt_sun + timedelta(minutes=28)
            dt_hide = dt_sun + timedelta(minutes=35)
        else:
            dt_s = dt_sun - timedelta(minutes=28)
            dt_e = dt_sun + timedelta(minutes=12)
            dt_hide = dt_sun + timedelta(minutes=25)
        win_start_hm = dt_s.strftime("%H:%M")
        win_end_hm = dt_e.strftime("%H:%M")
        ends_at_iso = dt_hide.strftime("%Y-%m-%dT%H:%M:%S+08:00")
    except Exception:
        pass

    # 生成简明物理归因说明
    reasons: list[str] = []
    if high_c >= 30 or mid_c >= 30:
        reasons.append(f"中高云充足({int(round(high_c))}%/{int(round(mid_c))}%)")
    elif canvas_cov < 12:
        reasons.append("天空过晴缺云幕")
    if light_path_score >= 65:
        reasons.append("光路开窗通透")
    elif light_path_score < 35:
        reasons.append("上游低云遮挡光路")
    if low_c >= 65:
        reasons.append(f"本地低云偏厚({int(round(low_c))}%)")
    if post_rain_bonus:
        reasons.append("雨后初晴易出大霞")
    if aod_val is not None:
        try:
            if float(aod_val) < 0.25:
                reasons.append(f"气溶胶低({float(aod_val):.2f})色彩通透")
            elif float(aod_val) > 0.70:
                reasons.append(f"气溶胶偏高({float(aod_val):.2f})略显灰蒙")
        except (TypeError, ValueError):
            pass
    if precip_now >= 0.3:
        reasons.append("有降水干扰")

    return {
        "kind": "sunset" if is_sunset else "sunrise",
        "kind_label": "晚霞" if is_sunset else "朝霞",
        "date": sun_iso[:10],
        "sun_time": peak_hm,
        "window": f"{win_start_hm} ~ {win_end_hm}",
        "window_start": win_start_hm,
        "window_end": win_end_hm,
        "ends_at": ends_at_iso,
        "score": score,
        "level": meta["level"],
        "badge": meta["badge"],
        "tone": meta["tone"],
        "color": meta["color"],
        "palette_name": meta["palette_name"],
        "sky_grad": meta["sky_grad"],
        "summary_reason": " · ".join(reasons[:3]) or meta["palette_name"],
        "factors": {
            "high_cloud": int(round(high_c)),
            "mid_cloud": int(round(mid_c)),
            "low_cloud": int(round(low_c)),
            "light_path": int(round(light_path_score)),
            "clarity": int(round(clarity_score)),
            "canvas": int(round(canvas_score)),
            "aod": round(float(aod_val), 2) if aod_val is not None else None,
        },
    }


def build_glow_html_block(glow_data: dict[str, Any], focus_kind: str = "sunset") -> dict[str, Any]:
    """
    构建 100% 纯 HTML+CSS（Poster mode=inline 白名单，零 PNG 图片、自适应深浅色）朝晚霞可视化面板：
    1. 模拟天际霞光色带（正下方标注黄金时刻 · 日落/日出 · 蓝调时刻）；
    2. 四维物理归因横条（高云幕布 / 中云层次 / 上游光路开窗 / 大气通透）；
    3. 未来 7 天晚霞 & 朝霞评分竖向对比柱图。
    """
    city_name = str(glow_data.get("location_name") or "城市")
    days = glow_data.get("days") or []
    if not days:
        return {"type": "html", "mode": "inline", "html": "<p>暂无朝晚霞预报数据</p>"}

    today = days[0]
    ev = today.get(focus_kind) or today.get("sunset") or today.get("sunrise")
    if not ev:
        return {"type": "html", "mode": "inline", "html": "<p>暂无朝晚霞预报数据</p>"}

    fac = ev.get("factors") or {}
    is_sunset = ev["kind"] == "sunset"
    dir_lbl = f"西侧光路开窗 ({glow_data.get('sunset_azimuth', 250)}°)" if is_sunset else f"东侧光路开窗 ({glow_data.get('sunrise_azimuth', 110)}°)"

    # 1. 模拟天际霞光渐变条 + 精确时刻刻度
    t_left = f"黄金起 {ev['window_start']}"
    t_mid = f"{'日落' if is_sunset else '日出'} {ev['sun_time']}"
    t_right = f"{'蓝调止' if is_sunset else '霞散'} {ev['window_end']}"
    sky_strip = (
        f"<div style='margin-bottom:12px;padding-bottom:10px;border-bottom:1px solid rgba(120,120,128,0.16)'>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:6px;flex-wrap:wrap'>"
        f"<strong style='font-size:13px'>{html.escape(city_name)} · 今日{ev['kind_label']}色温模拟</strong>"
        f"<span style='font-size:11px;font-weight:700;color:{ev['color']}'>{html.escape(ev['palette_name'])}</span>"
        f"</div>"
        f"<div style='width:100%;height:14px;border-radius:99px;background-image:{ev['sky_grad']}'></div>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;margin-top:5px;font-size:10px;font-family:monospace;color:#8e8e93'>"
        f"<span>{html.escape(t_left)}</span>"
        f"<span style='color:{ev['color']};font-weight:700'>{html.escape(t_mid)}</span>"
        f"<span>{html.escape(t_right)}</span>"
        f"</div>"
        f"<div style='font-size:11px;color:#8e8e93;margin-top:6px'>{html.escape(ev['summary_reason'])}</div>"
        f"</div>"
    )

    # 2. 四维物理归因横柱
    bars_spec = [
        ("高云画布 (>6km)", fac.get("high_cloud", 0), "linear-gradient(90deg,#ff6b35,#ff375f)"),
        ("中云层次 (2~6km)", fac.get("mid_cloud", 0), "linear-gradient(90deg,#ffb347,#ff6b35)"),
        (dir_lbl, fac.get("light_path", 0), "linear-gradient(90deg,#30b0c7,#007aff)"),
        ("大气通透度", fac.get("clarity", 0), "linear-gradient(90deg,#34c759,#30b0c7)"),
    ]
    factor_rows = []
    for lbl, val, grad in bars_spec:
        pct = max(0, min(100, int(val)))
        w_str = "0%" if pct == 0 else f"{max(4, pct)}%"
        factor_rows.append(
            f"<div style='display:flex;align-items:center;gap:8px;margin-bottom:6px;font-size:11px'>"
            f"<span style='width:118px;color:#8e8e93;flex-shrink:0;white-space:nowrap'>{html.escape(lbl)}</span>"
            f"<div style='flex:1;height:7px;background:rgba(120,120,128,0.16);border-radius:99px'>"
            f"<div style='width:{w_str};height:7px;border-radius:99px;background-image:{grad}'></div>"
            f"</div>"
            f"<span style='width:34px;text-align:right;font-family:monospace;font-weight:700'>{pct}%</span>"
            f"</div>"
        )
    factors_html = (
        f"<div style='margin-bottom:12px;padding-bottom:6px;border-bottom:1px solid rgba(120,120,128,0.16)'>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:6px'>"
        f"<strong style='font-size:12px'>物理成霞四维归因</strong>"
        f"<span style='font-size:10px;color:#8e8e93;font-family:monospace'>本地低云 {fac.get('low_cloud', 0)}%</span>"
        f"</div>"
        f"{''.join(factor_rows)}"
        f"</div>"
    )

    # 3. 未来 7 天晚霞 & 朝霞评分竖向双柱图（底线像素级对齐）
    day_cols = []
    for idx, d in enumerate(days[:7]):
        sr = d.get("sunrise") or {}
        ss = d.get("sunset") or {}
        sr_s = int(sr.get("score") or 0)
        ss_s = int(ss.get("score") or 0)
        h_sr = max(4, int(round((sr_s / 100.0) * 56)))
        h_ss = max(4, int(round((ss_s / 100.0) * 56)))
        top_sc = max(sr_s, ss_s)
        top_col = "#ff375f" if top_sc >= 85 else ("#ff6b35" if top_sc >= 70 else "#8e8e93")
        d_lbl = "今天" if idx == 0 else ("明天" if idx == 1 else f"{int(d['date'][8:10])}日")
        day_cols.append(
            f"<div style='flex:1;min-width:34px;display:flex;flex-direction:column;align-items:center;gap:2px'>"
            f"<span style='height:12px;line-height:12px;font-size:9px;font-weight:700;font-family:monospace;color:{top_col};white-space:nowrap'>{ss_s}</span>"
            f"<div style='height:58px;display:flex;align-items:flex-end;justify-content:center;gap:3px;width:100%'>"
            f"<div style='width:7px;height:{h_sr}px;border-radius:3px 3px 1px 1px;background-image:linear-gradient(180deg,#ffd60a,#ff9500)'></div>"
            f"<div style='width:9px;height:{h_ss}px;border-radius:3px 3px 1px 1px;background-image:linear-gradient(180deg,#ff375f,#ff6b35)'></div>"
            f"</div>"
            f"<span style='height:12px;line-height:12px;font-size:9px;font-family:monospace;color:#8e8e93;white-space:nowrap'>{html.escape(d_lbl)}</span>"
            f"</div>"
        )

    week_html = (
        f"<div>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;gap:6px;flex-wrap:wrap'>"
        f"<strong style='font-size:12px'>未来 7 天出片指数（朝霞 / 晚霞）</strong>"
        f"<span style='font-size:10px;color:#8e8e93'><span style='color:#ff9500;font-weight:700'>■朝霞</span> <span style='color:#ff375f;font-weight:700'>■晚霞</span> · 顶部标晚霞分</span>"
        f"</div>"
        f"<div style='display:flex;align-items:stretch;gap:4px;padding:6px 4px 4px;border-radius:10px;background:rgba(120,120,128,0.06)'>"
        f"{''.join(day_cols)}"
        f"</div>"
        f"</div>"
    )

    # 4. 全国最佳朝霞 / 晚霞（火烧云）出片地 Top 5 榜单（可选）
    national_spots = glow_data.get("national_best_spots") or []
    national_html = ""
    if national_spots:
        spot_rows = []
        for rank_i, sp in enumerate(national_spots[:5], start=1):
            sc = int(sp.get("score") or 0)
            sc_col = "#ff375f" if sc >= 85 else ("#ff6b35" if sc >= 70 else "#ff9500")
            border_s = "border-bottom:1px solid rgba(120,120,128,0.12);" if rank_i < min(5, len(national_spots)) else ""
            region_str = f"[{sp.get('region')}] " if sp.get("region") else ""
            spot_rows.append(
                f"<div style='display:flex;align-items:center;justify-content:space-between;gap:6px;padding:5px 2px;{border_s}font-size:11px'>"
                f"<div style='min-width:0'>"
                f"<span style='font-weight:700'>{rank_i}. {html.escape(region_str + str(sp.get('name', '')))}</span>"
                f"<span style='color:#8e8e93;font-size:10px;margin-left:5px'>{html.escape(str(sp.get('window', '')))} · {html.escape(str(sp.get('level', '')))}</span>"
                f"</div>"
                f"<span style='font-family:monospace;font-weight:700;color:{sc_col};flex-shrink:0'>{sc}分</span>"
                f"</div>"
            )
        national_html = (
            f"<div style='margin-top:10px;padding-top:10px;border-top:1px solid rgba(120,120,128,0.16)'>"
            f"<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:4px'>"
            f"<strong style='font-size:12px'>🗺️ 全国最佳{ev['kind_label']}出片地 Top {min(5, len(national_spots))}</strong>"
            f"<span style='font-size:10px;color:#8e8e93'>12大地标实时火烧云指数</span>"
            f"</div>"
            f"{''.join(spot_rows)}"
            f"</div>"
        )

    body = (
        f"<section style='border:1px solid rgba(120,120,128,0.18);border-radius:14px;padding:12px 14px'>"
        f"{sky_strip}"
        f"{factors_html}"
        f"{week_html}"
        f"{national_html}"
        f"</section>"
    )
    return {"type": "html", "mode": "inline", "html": body}


class GlowEngine:
    """物理光路朝霞 / 晚霞（火烧云）7 天预报引擎。"""

    def __init__(self) -> None:
        self._cache = TTLCache(max_items=256, default_ttl=1800)
        self._national_cache = TTLCache(max_items=8, default_ttl=1800)

    @staticmethod
    def rank_china_glow_from_batch(
        spots: list[dict[str, Any]],
        raw_list: list[dict[str, Any]],
        focus_kind: str = "sunset",
        day_index: int = 0,
        top_k: int = 5,
    ) -> list[dict[str, Any]]:
        """对批量拉取的全国 12 大拍霞地标进行朝/晚霞打分并排序返回 Top K。"""
        is_sunset = focus_kind != "sunrise"
        ranked: list[dict[str, Any]] = []
        for idx, spot in enumerate(spots):
            if idx >= len(raw_list):
                break
            fc = raw_list[idx] or {}
            local_h = fc.get("hourly") or {}
            times = local_h.get("time") or []
            time_to_idx = {t[:13]: i for i, t in enumerate(times)}
            daily = fc.get("daily") or {}
            d_dates = daily.get("time") or []
            d_sr = daily.get("sunrise") or []
            d_ss = daily.get("sunset") or []
            di = min(day_index, max(0, len(d_dates) - 1)) if d_dates else 0
            d_str = d_dates[di] if d_dates else datetime.now(CST).strftime("%Y-%m-%d")
            sun_arr = d_ss if is_sunset else d_sr
            sun_iso = (sun_arr[di] if di < len(sun_arr) and sun_arr[di] else f"{d_str}T{'17:30' if is_sunset else '06:45'}")
            h_idx = time_to_idx.get(sun_iso[:13], 0) if len(sun_iso) >= 13 else 0
            ev = _score_single_event(local_h, local_h, local_h, h_idx, sun_iso, is_sunset=is_sunset, aqi_val=None, aod_val=None)
            ranked.append({
                "name": spot["name"],
                "region": spot.get("region", ""),
                "lat": spot["lat"],
                "lon": spot["lon"],
                "score": ev["score"],
                "level": ev["level"],
                "window": ev["window"],
                "sun_time": ev["sun_time"],
                "palette_name": ev["palette_name"],
            })
        ranked.sort(key=lambda x: (-int(x["score"]), x["name"]))
        return ranked[:top_k]

    async def get_china_best_glow_spots(
        self,
        focus_kind: str = "sunset",
        day_index: int = 0,
        top_k: int = 5,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """单次批量查询全国 12 大地标，返回今日/明日最佳朝晚霞（火烧云）出片地 Top K。"""
        ckey = f"china:glow:{focus_kind}:{day_index}:{top_k}"
        if not force_refresh:
            cached = self._national_cache.get(ckey)
            if cached is not None:
                return list(cached)

        params = {
            "latitude": ",".join(str(s["lat"]) for s in CHINA_GLOW_SPOTS),
            "longitude": ",".join(str(s["lon"]) for s in CHINA_GLOW_SPOTS),
            "hourly": "cloud_cover_low,cloud_cover_mid,cloud_cover_high,precipitation,visibility,relative_humidity_2m",
            "daily": "sunrise,sunset",
            "forecast_days": 2,
            "timezone": "Asia/Shanghai",
        }
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0)) as client:
                resp = await client.get(FORECAST_URL, params=params)
                resp.raise_for_status()
                raw_list = resp.json()
            if isinstance(raw_list, dict):
                raw_list = [raw_list]
            ranked = self.rank_china_glow_from_batch(
                CHINA_GLOW_SPOTS, raw_list, focus_kind=focus_kind, day_index=day_index, top_k=top_k
            )
            if ranked:
                self._national_cache.set(ckey, ranked)
            return ranked
        except Exception as exc:
            logger.warning("National glow spots fetch failed: %s", exc)
            return []

    async def get_glow_forecast(
        self,
        lat: float,
        lon: float,
        name: str = "",
        aqi_val: float | None = None,
        aod_val: float | None = None,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        q_lat, q_lon = quantize_coord(lat, lon, 0.1)
        ckey = f"glow7d:{q_lat:.2f}:{q_lon:.2f}"
        if not force_refresh:
            cached = self._cache.get(ckey)
            if cached is not None:
                res = dict(cached)
                if name:
                    res["location_name"] = name
                return res

        today_str = datetime.now(CST).strftime("%Y-%m-%d")
        ss_az = calc_solar_azimuth(q_lat, today_str, is_sunset=True)
        sr_az = calc_solar_azimuth(q_lat, today_str, is_sunset=False)

        # 一次批量请求 5 个坐标：本地 + 日落方向 140km/240km + 日出方向 140km/240km
        ss_near_lat, ss_near_lon = offset_point_km(q_lat, q_lon, ss_az, 140.0)
        ss_far_lat, ss_far_lon = offset_point_km(q_lat, q_lon, ss_az, 240.0)
        sr_near_lat, sr_near_lon = offset_point_km(q_lat, q_lon, sr_az, 140.0)
        sr_far_lat, sr_far_lon = offset_point_km(q_lat, q_lon, sr_az, 240.0)

        params = {
            "latitude": f"{q_lat},{ss_near_lat},{ss_far_lat},{sr_near_lat},{sr_far_lat}",
            "longitude": f"{q_lon},{ss_near_lon},{ss_far_lon},{sr_near_lon},{sr_far_lon}",
            "hourly": "cloud_cover_low,cloud_cover_mid,cloud_cover_high,precipitation,visibility,relative_humidity_2m",
            "daily": "sunrise,sunset",
            "forecast_days": 7,
            "timezone": "auto",
        }
        async with httpx.AsyncClient(timeout=httpx.Timeout(12.0, connect=5.0)) as client:
            resp = await client.get(FORECAST_URL, params=params)
            resp.raise_for_status()
            raw_list = resp.json()

        if isinstance(raw_list, dict):
            raw_list = [raw_list] * 5
        while len(raw_list) < 5:
            raw_list.append(raw_list[0])

        local_fc = raw_list[0]
        local_h = local_fc.get("hourly") or {}
        ss_near_h = raw_list[1].get("hourly") or local_h
        ss_far_h = raw_list[2].get("hourly") or local_h
        sr_near_h = raw_list[3].get("hourly") or local_h
        sr_far_h = raw_list[4].get("hourly") or local_h

        times = local_h.get("time") or []
        time_to_idx = {t[:13]: i for i, t in enumerate(times)}
        daily = local_fc.get("daily") or {}
        d_dates = daily.get("time") or []
        d_sr = daily.get("sunrise") or []
        d_ss = daily.get("sunset") or []

        def _nearest_hour_idx(iso_str: str) -> int:
            if len(iso_str) >= 13 and iso_str[:13] in time_to_idx:
                return time_to_idx[iso_str[:13]]
            return 0

        days_out: list[dict[str, Any]] = []
        for i, d_str in enumerate(d_dates[:7]):
            sr_iso = d_sr[i] if i < len(d_sr) and d_sr[i] else f"{d_str}T06:45"
            ss_iso = d_ss[i] if i < len(d_ss) and d_ss[i] else f"{d_str}T17:30"
            sr_idx = _nearest_hour_idx(sr_iso)
            ss_idx = _nearest_hour_idx(ss_iso)

            sr_ev = _score_single_event(
                local_h, sr_near_h, sr_far_h, sr_idx, sr_iso, is_sunset=False,
                aqi_val=aqi_val if i == 0 else None,
                aod_val=aod_val if i == 0 else None,
            )
            ss_ev = _score_single_event(
                local_h, ss_near_h, ss_far_h, ss_idx, ss_iso, is_sunset=True,
                aqi_val=aqi_val if i == 0 else None,
                aod_val=aod_val if i == 0 else None,
            )
            days_out.append({
                "date": d_str,
                "sunrise": sr_ev,
                "sunset": ss_ev,
            })

        best_sunset = max((d["sunset"] for d in days_out), key=lambda x: x["score"]) if days_out else None
        best_sunrise = max((d["sunrise"] for d in days_out), key=lambda x: x["score"]) if days_out else None

        result = {
            "location_name": name or f"{q_lat:.2f}°, {q_lon:.2f}°",
            "lat": round(lat, 4),
            "lon": round(lon, 4),
            "sunset_azimuth": ss_az,
            "sunrise_azimuth": sr_az,
            "today_sunrise": days_out[0]["sunrise"] if days_out else None,
            "today_sunset": days_out[0]["sunset"] if days_out else None,
            "tomorrow_sunrise": days_out[1]["sunrise"] if len(days_out) > 1 else None,
            "best_sunset_7d": best_sunset,
            "best_sunrise_7d": best_sunrise,
            "days": days_out,
        }
        self._cache.set(ckey, result)
        return result
