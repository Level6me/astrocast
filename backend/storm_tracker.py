from __future__ import annotations

import hashlib
import html
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from .cache import TTLCache, quantize_coord
from .config import DATA_DIR
from .open_meteo import FORECAST_URL
from .weather_standards import (
    beaufort_wind_grade,
    classify_weather_phenomenon,
    combine_grade_range,
    grade_cold_wave,
    grade_rain_24h,
    grade_snow_24h,
)

logger = logging.getLogger("gfs.storm_tracker")
TRACKS_PATH = DATA_DIR / "storm_tracks.json"
CST = timezone(timedelta(hours=8))

KIND_META: dict[str, dict[str, str]] = {
    "snow": {"label": "降雪过程", "short": "降雪", "icon": "❄", "unit": "cm", "tone": "purple", "color": "#af52de", "grad": "linear-gradient(90deg,#56baff,#5856d6,#af52de)"},
    "rain": {"label": "降雨过程", "short": "降雨", "icon": "🌧", "unit": "mm", "tone": "success", "color": "#10b981", "grad": "linear-gradient(90deg,#34d399,#10b981,#059669)"},
    "cold": {"label": "降温过程", "short": "降温", "icon": "🥶", "unit": "°C", "tone": "indigo", "color": "#5856d6", "grad": "linear-gradient(90deg,#5856d6,#30b0c7)"},
    "wind": {"label": "大风过程", "short": "大风", "icon": "💨", "unit": "m/s", "tone": "warning", "color": "#ff9500", "grad": "linear-gradient(90deg,#ff9500,#ff3b30)"},
}


def short_consensus_tag(consensus: str | None) -> str:
    """将双模式共识描述压缩为紧凑标签，完整区分一致 / 分歧 / 单模式。"""
    txt = str(consensus or "")
    if "分歧" in txt:
        return "双模式分歧"
    if "一致" in txt:
        return "双模式一致"
    if "融合" in txt:
        return "双模式融合"
    return "单模式观察"


def _fmt_md_cn(iso_date: str) -> str:
    """'2026-12-14' -> '12月14日'"""
    try:
        m = int(iso_date[5:7])
        d = int(iso_date[8:10])
        return f"{m}月{d}日"
    except Exception:
        return iso_date[5:10]


def _fmt_span_cn(start_date: str, end_date: str) -> str:
    """'2026-12-14', '2026-12-17' -> '12月14日~17日'（跨月则为 '12月30日~1月2日'）"""
    try:
        sm, sd = int(start_date[5:7]), int(start_date[8:10])
        em, ed = int(end_date[5:7]), int(end_date[8:10])
        if sm == em and sd == ed:
            return f"{sm}月{sd}日"
        if sm == em:
            return f"{sm}月{sd}日~{ed}日"
        return f"{sm}月{sd}日~{em}月{ed}日"
    except Exception:
        return f"{start_date[5:10]}~{end_date[5:10]}"


def _parse_local_dt(iso_str: str) -> datetime | None:
    try:
        return datetime.strptime(iso_str[:16], "%Y-%m-%dT%H:%M").replace(tzinfo=CST)
    except Exception:
        return None


def _slug(text: str) -> str:
    h = hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]
    a = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:18]
    return f"{a}-{h}" if a else h


def _snow_depth_impact(depth_cm: float) -> str:
    if depth_cm >= 20.0:
        return "特深积雪 · 交通严重受阻"
    if depth_cm >= 12.0:
        return "没过脚踝 · 道路积雪严重"
    if depth_cm >= 5.0:
        return "显著积雪 · 谨防道路结冰"
    if depth_cm >= 1.5:
        return "轻度积雪 · 夜间易结冰"
    return "薄雪/融化较快"


def _safe_float(arr: list[Any] | None, idx: int) -> float | None:
    if not arr or idx >= len(arr) or arr[idx] is None:
        return None
    try:
        return float(arr[idx])
    except (TypeError, ValueError):
        return None


def _avg_non_null(*vals: float | None) -> float:
    nums = [v for v in vals if v is not None]
    return sum(nums) / len(nums) if nums else 0.0


def _max_non_null(*vals: float | None) -> float:
    nums = [v for v in vals if v is not None]
    return max(nums) if nums else 0.0


def _min_non_null(*vals: float | None) -> float:
    nums = [v for v in vals if v is not None]
    return min(nums) if nums else 0.0


def _max_sliding_24h(slots: list[dict[str, Any]], field: str) -> float:
    """计算过程内任意连续 24 小时（8 个 3h 槽）的最大累计值，严格对齐国标 24h 分级口径。"""
    if not slots:
        return 0.0
    vals = [float(s.get(field) or 0.0) for s in slots]
    if len(vals) <= 8:
        return round(sum(vals), 1)
    win = sum(vals[:8])
    best = win
    for i in range(8, len(vals)):
        win += vals[i] - vals[i - 8]
        if win > best:
            best = win
    return round(best, 1)


def aggregate_3h_slots(raw_hourly: dict[str, Any]) -> list[dict[str, Any]]:
    """
    将 Open-Meteo 双模式 (GFS + ECMWF) 16 天逐时预报聚合为精确的 3 小时时间段。
    每个 3 小时时段精确给出：3h 新增降雪量、3h 期末预计积雪深度(GFS/EC/融合)、3h 降雨量、气温与阵风。
    """
    times = raw_hourly.get("time") or []
    if not times:
        return []

    def col(base: str, model: str) -> list[Any]:
        return raw_hourly.get(f"{base}_{model}") or raw_hourly.get(base) or []

    g_temp = col("temperature_2m", "gfs_seamless")
    e_temp = col("temperature_2m", "ecmwf_ifs025")
    g_prec = col("precipitation", "gfs_seamless")
    e_prec = col("precipitation", "ecmwf_ifs025")
    g_snow = col("snowfall", "gfs_seamless")
    e_snow = col("snowfall", "ecmwf_ifs025")
    g_dep = col("snow_depth", "gfs_seamless")
    e_dep = col("snow_depth", "ecmwf_ifs025")
    g_wind = col("wind_speed_10m", "gfs_seamless")
    e_wind = col("wind_speed_10m", "ecmwf_ifs025")
    g_gust = col("wind_gusts_10m", "gfs_seamless")
    e_gust = col("wind_gusts_10m", "ecmwf_ifs025")
    g_code = col("weather_code", "gfs_seamless")
    e_code = col("weather_code", "ecmwf_ifs025")
    g_cloud = col("cloud_cover", "gfs_seamless")
    e_cloud = col("cloud_cover", "ecmwf_ifs025")

    # 按 3 小时整点桶对齐分组 (00, 03, 06, 09, 12, 15, 18, 21)
    buckets: dict[str, list[int]] = {}
    bucket_order: list[str] = []
    for idx, t_str in enumerate(times):
        if len(t_str) < 13:
            continue
        day_s = t_str[:10]
        hr = int(t_str[11:13])
        slot_hr = (hr // 3) * 3
        bkey = f"{day_s}T{slot_hr:02d}:00"
        if bkey not in buckets:
            buckets[bkey] = []
            bucket_order.append(bkey)
        buckets[bkey].append(idx)

    slots: list[dict[str, Any]] = []
    for bkey in bucket_order:
        idxs = buckets[bkey]
        start_hr = int(bkey[11:13])
        end_hr = start_hr + 3
        end_label = f"{end_hr:02d}:00" if end_hr < 24 else "24:00"

        g_snow_sum = sum(_safe_float(g_snow, i) or 0.0 for i in idxs)
        e_snow_vals = [_safe_float(e_snow, i) for i in idxs]
        has_ec_snow = any(v is not None for v in e_snow_vals)
        e_snow_sum = sum(v or 0.0 for v in e_snow_vals) if has_ec_snow else None

        g_prec_sum = sum(_safe_float(g_prec, i) or 0.0 for i in idxs)
        e_prec_vals = [_safe_float(e_prec, i) for i in idxs]
        has_ec_prec = any(v is not None for v in e_prec_vals)
        e_prec_sum = sum(v or 0.0 for v in e_prec_vals) if has_ec_prec else None

        # 地面物理积雪深度（米 -> 厘米）：取该 3h 时段内最大（期末累积峰值）积雪深度
        g_dep_vals = [(_safe_float(g_dep, i) or 0.0) * 100.0 for i in idxs]
        g_dep_cm = max(g_dep_vals) if g_dep_vals else 0.0
        e_dep_raw = [_safe_float(e_dep, i) for i in idxs]
        has_ec_dep = any(v is not None for v in e_dep_raw)
        e_dep_cm = max((v or 0.0) * 100.0 for v in e_dep_raw) if has_ec_dep else None

        temps = [_avg_non_null(_safe_float(g_temp, i), _safe_float(e_temp, i)) for i in idxs]
        winds = [_avg_non_null(_safe_float(g_wind, i), _safe_float(e_wind, i)) for i in idxs]
        gusts = [_max_non_null(_safe_float(g_gust, i), _safe_float(e_gust, i)) for i in idxs]
        cloud_vals = [
            _avg_non_null(_safe_float(g_cloud, i), _safe_float(e_cloud, i))
            for i in idxs
            if _safe_float(g_cloud, i) is not None or _safe_float(e_cloud, i) is not None
        ]
        cloud_avg = (sum(cloud_vals) / len(cloud_vals)) if cloud_vals else None

        # 收集双模式原始 WMO 码（仅作雾/冻雨/雷暴等特殊现象参考，严禁再靠 max(codes) 虚标降雪降雨等级）
        codes = []
        for i in idxs:
            gc = _safe_float(g_code, i)
            ec = _safe_float(e_code, i)
            if gc is not None:
                codes.append(int(gc))
            if ec is not None:
                codes.append(int(ec))
        dom_code = max(codes) if codes else 0

        blend_snow = round(_avg_non_null(g_snow_sum, e_snow_sum), 2)
        blend_prec = round(_avg_non_null(g_prec_sum, e_prec_sum), 2)
        blend_depth = round(_avg_non_null(g_dep_cm, e_dep_cm), 1)
        temp_avg = round(sum(temps) / len(temps), 1) if temps else 0.0

        w_text, w_icon = classify_weather_phenomenon(
            precip_mm=blend_prec,
            snow_cm=blend_snow,
            temp_c=temp_avg,
            raw_codes=codes,
            window_hours=3,
            cloud_pct=cloud_avg,
        )

        slots.append({
            "time": bkey,
            "date": bkey[:10],
            "span_label": f"{bkey[5:10]} {start_hr:02d}~{end_label[:2]}时",
            "hm_span": f"{start_hr:02d}:00-{end_label}",
            "snow_cm": blend_snow,
            "gfs_snow_cm": round(g_snow_sum, 2),
            "ec_snow_cm": round(e_snow_sum, 2) if e_snow_sum is not None else None,
            "depth_cm": blend_depth,
            "gfs_depth_cm": round(g_dep_cm, 1),
            "ec_depth_cm": round(e_dep_cm, 1) if e_dep_cm is not None else None,
            "precip_mm": blend_prec,
            "gfs_precip_mm": round(g_prec_sum, 2),
            "ec_precip_mm": round(e_prec_sum, 2) if e_prec_sum is not None else None,
            "temp_avg": temp_avg,
            "temp_min": round(min(temps), 1) if temps else 0.0,
            "temp_max": round(max(temps), 1) if temps else 0.0,
            "wind_max": round(max(winds), 1) if winds else 0.0,
            "gust_max": round(max(gusts), 1) if gusts else 0.0,
            "weather_code": dom_code,
            "weather_text": w_text,
            "weather_icon": w_icon,
        })
    return slots


def _cluster_indices(hit_indices: list[int], max_gap_slots: int) -> list[tuple[int, int]]:
    if not hit_indices:
        return []
    clusters: list[tuple[int, int]] = []
    start = prev = hit_indices[0]
    for idx in hit_indices[1:]:
        if idx - prev <= max_gap_slots:
            prev = idx
        else:
            clusters.append((start, prev))
            start = prev = idx
    clusters.append((start, prev))
    return clusters


def detect_15day_events(
    city: dict[str, Any],
    slots: list[dict[str, Any]],
    cfg: dict[str, Any],
) -> list[dict[str, Any]]:
    """从 15 天（逐 3 小时）双模式数据中聚类识别重大恶劣天气过程。"""
    if not slots:
        return []

    now_local = datetime.now(CST)
    now_iso_prefix = now_local.strftime("%Y-%m-%dT%H")
    # 过滤掉已经结束的历史时段（保留最近 3 小时正在进行的时段）
    future_slots = [s for s in slots if s["time"] >= (now_local - timedelta(hours=3)).strftime("%Y-%m-%dT%H:00")]
    if not future_slots:
        future_slots = slots

    snow_th = float(cfg.get("storm_snow_cm", 3.0))
    rain_th = float(cfg.get("storm_rain_mm", 35.0))
    cold_th = float(cfg.get("storm_cold_drop_c", 10.0))
    wind_th = float(cfg.get("storm_wind_ms", 14.0))

    events: list[dict[str, Any]] = []

    def days_until(iso_str: str) -> tuple[float, str]:
        try:
            dt = datetime.strptime(iso_str[:16], "%Y-%m-%dT%H:%M").replace(tzinfo=CST)
            diff_h = (dt - now_local).total_seconds() / 3600.0
            if diff_h <= 0:
                return 0.0, "进行中"
            if diff_h < 24:
                return round(diff_h / 24.0, 2), f"约 {max(1, int(round(diff_h)))} 小时后"
            d_cnt = int(round(diff_h / 24.0))
            return round(diff_h / 24.0, 2), f"约 {d_cnt} 天后"
        except Exception:
            return 0.0, "近期"

    # ---------- 1. 强降雪 / 暴雪过程聚类 ----------
    snow_hits = [
        i for i, s in enumerate(future_slots)
        if s["snow_cm"] >= 0.15 or s["gfs_snow_cm"] >= 0.25 or (s["ec_snow_cm"] or 0.0) >= 0.25
    ]
    for s_idx, e_idx in _cluster_indices(snow_hits, max_gap_slots=6):
        # 往后多包含 2 个 3h 槽以便展示降雪结束后的残余积雪深度
        view_end = min(len(future_slots) - 1, e_idx + 2)
        seg = future_slots[s_idx:view_end + 1]
        core = future_slots[s_idx:e_idx + 1]

        total_snow = round(sum(x["snow_cm"] for x in core), 1)
        gfs_snow = round(sum(x["gfs_snow_cm"] for x in core), 1)
        ec_vals = [x["ec_snow_cm"] for x in core if x["ec_snow_cm"] is not None]
        ec_snow = round(sum(ec_vals), 1) if ec_vals else None

        base_depth = future_slots[max(0, s_idx - 1)]["depth_cm"] if s_idx > 0 else seg[0]["depth_cm"]
        max_depth = round(max(x["depth_cm"] for x in seg), 1)
        gfs_max_depth = round(max(x["gfs_depth_cm"] for x in seg), 1)
        ec_dep_vals = [x["ec_depth_cm"] for x in seg if x["ec_depth_cm"] is not None]
        ec_max_depth = round(max(ec_dep_vals), 1) if ec_dep_vals else None
        net_depth = round(max(0.0, max_depth - base_depth), 1)

        if max(total_snow, gfs_snow, ec_snow or 0.0, net_depth) < snow_th:
            continue

        peak_snow_slot = max(core, key=lambda x: x["snow_cm"])
        peak_depth_slot = max(seg, key=lambda x: x["depth_cm"])
        min_temp = round(min(x["temp_min"] for x in seg), 1)
        max_gust = round(max(x["gust_max"] for x in seg), 1)

        # 严格按中国气象局国标 GB/T 28592-2012 的「连续 24 小时降雪水当量」定级 + 双模式量级分歧检测
        max_24h_snow = _max_sliding_24h(core, "snow_cm")
        gfs_24h_snow = _max_sliding_24h(core, "gfs_snow_cm")
        ec_24h_snow = _max_sliding_24h(core, "ec_snow_cm") if ec_snow is not None else None

        gfs_agree = gfs_snow >= snow_th * 0.65 or gfs_max_depth >= snow_th * 0.65
        ec_agree = (ec_snow is not None and ec_snow >= snow_th * 0.65) or (ec_max_depth is not None and ec_max_depth >= snow_th * 0.65)

        blend_grade, blend_lvl = grade_snow_24h(max_24h_snow)
        if gfs_agree and ec_agree:
            tot_ratio = max(gfs_snow, ec_snow or 0.0) / max(0.5, min(gfs_snow, ec_snow or 0.0))
            peak_ratio = (
                max(gfs_24h_snow, ec_24h_snow or 0.0) / max(0.5, min(gfs_24h_snow, ec_24h_snow or 0.0))
                if ec_24h_snow is not None else 1.0
            )
            if tot_ratio >= 1.8 or peak_ratio >= 1.8:
                consensus = "双模式报雪 · 量级分歧"
                consensus_tone = "warning"
                g_grade, g_lvl = grade_snow_24h(gfs_24h_snow)
                e_grade, e_lvl = grade_snow_24h(ec_24h_snow or 0.0)
                grade_label = combine_grade_range(g_grade, e_grade, "snow")
                # 仅当双模式 24h 峰值均至少达大雪级（≥3.5cm）且高值达暴雪级时才保留 critical，否则降为 timeSensitive/active
                if min(gfs_24h_snow, ec_24h_snow or 0.0) >= 3.5 and max(gfs_24h_snow, ec_24h_snow or 0.0) >= 7.0:
                    sev_level = "critical"
                elif blend_lvl == "critical":
                    sev_level = "timeSensitive"
                else:
                    sev_level = blend_lvl
            else:
                consensus = "双模式一致 · 高可信"
                consensus_tone = "danger" if max_depth >= 10 or total_snow >= 12 else "purple"
                grade_label = blend_grade
                sev_level = blend_lvl
        else:
            consensus = "单模式报雪 · 待观察"
            consensus_tone = "warning"
            grade_label = blend_grade
            sev_level = "timeSensitive" if blend_lvl == "critical" else blend_lvl

        # 大标题中性化为「降雪过程」，精确国标等级写入 grade_label
        sev_name = "降雪过程"

        lead_days, lead_text = days_until(core[0]["time"])
        is_ongoing = core[0]["time"] <= now_iso_prefix + ":00" <= core[-1]["time"]
        events.append({
            "kind": "snow",
            "title": f"{city['name']} · {core[0]['date'][5:]}~{core[-1]['date'][5:]} {sev_name}（{grade_label}）",
            "severity_label": sev_name,
            "grade_label": grade_label,
            "max_24h_metric": max_24h_snow,
            "gfs_24h_metric": gfs_24h_snow,
            "ec_24h_metric": ec_24h_snow,
            "level": sev_level,
            "tone": "purple",
            "city": city,
            "start_time": core[0]["time"],
            "end_time": core[-1]["time"],
            "duration_hours": len(core) * 3,
            "lead_days": lead_days,
            "lead_text": "降雪进行中" if is_ongoing else lead_text,
            "is_ongoing": is_ongoing,
            "primary_metric": total_snow,
            "primary_unit": "cm",
            "gfs_total": gfs_snow,
            "ec_total": ec_snow,
            "max_depth_cm": max_depth,
            "gfs_max_depth_cm": gfs_max_depth,
            "ec_max_depth_cm": ec_max_depth,
            "net_depth_cm": net_depth,
            "depth_impact": _snow_depth_impact(max_depth),
            "peak_slot": peak_snow_slot["span_label"],
            "peak_slot_val": f"{peak_snow_slot['snow_cm']:.1f}cm",
            "peak_depth_slot": peak_depth_slot["span_label"],
            "min_temp": min_temp,
            "max_gust": max_gust,
            "consensus": consensus,
            "consensus_tone": consensus_tone,
            "slots_3h": seg[:32],
        })

    # ---------- 2. 强降雨 / 暴雨过程聚类 ----------
    rain_hits = [
        i for i, s in enumerate(future_slots)
        if s["precip_mm"] >= 2.0 and s["snow_cm"] < 0.2
    ]
    for s_idx, e_idx in _cluster_indices(rain_hits, max_gap_slots=4):
        core = future_slots[s_idx:e_idx + 1]
        total_rain = round(sum(x["precip_mm"] for x in core), 1)
        gfs_rain = round(sum(x["gfs_precip_mm"] for x in core), 1)
        ec_vals = [x["ec_precip_mm"] for x in core if x["ec_precip_mm"] is not None]
        ec_rain = round(sum(ec_vals), 1) if ec_vals else None
        peak_slot = max(core, key=lambda x: x["precip_mm"])

        if max(total_rain, gfs_rain, ec_rain or 0.0) < rain_th and peak_slot["precip_mm"] < 15.0:
            continue

        # 严格按连续 24 小时降雨量对齐国标 GB/T 28592-2012 + 双模式量级分歧检测
        max_24h_rain = _max_sliding_24h(core, "precip_mm")
        gfs_24h_rain = _max_sliding_24h(core, "gfs_precip_mm")
        ec_24h_rain = _max_sliding_24h(core, "ec_precip_mm") if ec_rain is not None else None

        gfs_agree = gfs_rain >= rain_th * 0.65
        ec_agree = ec_rain is not None and ec_rain >= rain_th * 0.65
        blend_grade, blend_lvl = grade_rain_24h(max_24h_rain)
        if gfs_agree and ec_agree:
            tot_ratio = max(gfs_rain, ec_rain or 0.0) / max(1.0, min(gfs_rain, ec_rain or 0.0))
            peak_ratio = (
                max(gfs_24h_rain, ec_24h_rain or 0.0) / max(1.0, min(gfs_24h_rain, ec_24h_rain or 0.0))
                if ec_24h_rain is not None else 1.0
            )
            if tot_ratio >= 1.8 or peak_ratio >= 1.8:
                consensus = "双模式报雨 · 量级分歧"
                consensus_tone = "warning"
                g_grade, _ = grade_rain_24h(gfs_24h_rain)
                e_grade, _ = grade_rain_24h(ec_24h_rain or 0.0)
                grade_label = combine_grade_range(g_grade, e_grade, "rain")
                if min(gfs_24h_rain, ec_24h_rain or 0.0) >= 25.0 and max(gfs_24h_rain, ec_24h_rain or 0.0) >= 50.0:
                    sev_level = "critical"
                elif blend_lvl == "critical":
                    sev_level = "timeSensitive"
                else:
                    sev_level = blend_lvl
            else:
                consensus = "双模式一致 · 高可信"
                consensus_tone = "accent"
                grade_label = blend_grade
                sev_level = blend_lvl
        else:
            consensus = "单模式报雨 · 待观察"
            consensus_tone = "warning"
            grade_label = blend_grade
            sev_level = "timeSensitive" if blend_lvl == "critical" else blend_lvl

        sev_name = "降雨过程"
        lead_days, lead_text = days_until(core[0]["time"])
        is_ongoing = core[0]["time"] <= now_iso_prefix + ":00" <= core[-1]["time"]

        events.append({
            "kind": "rain",
            "title": f"{city['name']} · {core[0]['date'][5:]}~{core[-1]['date'][5:]} {sev_name}（{grade_label}）",
            "severity_label": sev_name,
            "grade_label": grade_label,
            "max_24h_metric": max_24h_rain,
            "gfs_24h_metric": gfs_24h_rain,
            "ec_24h_metric": ec_24h_rain,
            "level": sev_level,
            "tone": "accent",
            "city": city,
            "start_time": core[0]["time"],
            "end_time": core[-1]["time"],
            "duration_hours": len(core) * 3,
            "lead_days": lead_days,
            "lead_text": "降雨进行中" if is_ongoing else lead_text,
            "is_ongoing": is_ongoing,
            "primary_metric": total_rain,
            "primary_unit": "mm",
            "gfs_total": gfs_rain,
            "ec_total": ec_rain,
            "max_depth_cm": 0.0,
            "gfs_max_depth_cm": 0.0,
            "ec_max_depth_cm": None,
            "net_depth_cm": 0.0,
            "depth_impact": "",
            "peak_slot": peak_slot["span_label"],
            "peak_slot_val": f"{peak_slot['precip_mm']:.1f}mm",
            "peak_depth_slot": "",
            "min_temp": round(min(x["temp_min"] for x in core), 1),
            "max_gust": round(max(x["gust_max"] for x in core), 1),
            "consensus": consensus,
            "consensus_tone": consensus_tone,
            "slots_3h": core[:24],
        })

    # ---------- 3. 寒潮 / 48h 剧烈降温过程 ----------
    by_day: dict[str, list[dict[str, Any]]] = {}
    for s in future_slots:
        by_day.setdefault(s["date"], []).append(s)
    day_keys = sorted(by_day.keys())
    best_drop = 0.0
    best_cold_window: tuple[int, int] | None = None
    for i in range(len(day_keys) - 2):
        hi_now = max(x["temp_max"] for x in by_day[day_keys[i]])
        hi_after = min(
            max(x["temp_max"] for x in by_day[day_keys[i + 1]]),
            max(x["temp_max"] for x in by_day[day_keys[i + 2]]),
        )
        drop = round(hi_now - hi_after, 1)
        if drop >= cold_th and drop > best_drop:
            best_drop = drop
            best_cold_window = (i, min(len(day_keys) - 1, i + 2))

    if best_cold_window is not None:
        d0, d1 = day_keys[best_cold_window[0]], day_keys[best_cold_window[1]]
        cold_slots = [s for s in future_slots if d0 <= s["date"] <= d1]
        if cold_slots:
            low_slot = min(cold_slots, key=lambda x: x["temp_min"])
            lead_days, lead_text = days_until(cold_slots[0]["time"])
            max_depth = round(max(x["depth_cm"] for x in cold_slots), 1)
            # 严格对齐国标 GB/T 21987-2017：主标题统一中性化为「降温过程」，精确国标等级写入 grade_label
            cold_grade, _, cold_lvl = grade_cold_wave(best_drop, low_slot["temp_min"], window_hours=48)
            cold_sev = "降温过程"
            events.append({
                "kind": "cold",
                "title": f"{city['name']} · {d0[5:]}~{d1[5:]} {cold_sev}（{cold_grade} -{best_drop:.0f}°C）",
                "severity_label": cold_sev,
                "grade_label": cold_grade,
                "level": cold_lvl,
                "tone": "indigo",
                "city": city,
                "start_time": cold_slots[0]["time"],
                "end_time": cold_slots[-1]["time"],
                "duration_hours": len(cold_slots) * 3,
                "lead_days": lead_days,
                "lead_text": lead_text,
                "is_ongoing": lead_days <= 0,
                "primary_metric": best_drop,
                "primary_unit": "°C",
                "gfs_total": best_drop,
                "ec_total": None,
                "max_depth_cm": max_depth,
                "gfs_max_depth_cm": round(max(x["gfs_depth_cm"] for x in cold_slots), 1),
                "ec_max_depth_cm": None,
                "net_depth_cm": 0.0,
                "depth_impact": _snow_depth_impact(max_depth) if max_depth >= 1.0 else "气温骤降注意防寒",
                "peak_slot": low_slot["span_label"],
                "peak_slot_val": f"{low_slot['temp_min']:.1f}°C",
                "peak_depth_slot": "",
                "min_temp": low_slot["temp_min"],
                "max_gust": round(max(x["gust_max"] for x in cold_slots), 1),
                "consensus": "双模式融合确认",
                "consensus_tone": "indigo",
                "slots_3h": cold_slots[:16],
            })

    # ---------- 4. 大风过程 ----------
    wind_hits = [i for i, s in enumerate(future_slots) if s["gust_max"] >= wind_th]
    for s_idx, e_idx in _cluster_indices(wind_hits, max_gap_slots=3):
        core = future_slots[s_idx:e_idx + 1]
        peak_slot = max(core, key=lambda x: x["gust_max"])
        lead_days, lead_text = days_until(core[0]["time"])
        peak_gust = float(peak_slot["gust_max"])
        # 严格对齐国标 GB/T 28591-2012 蒲福风级：主标题按是否达 8 级区分「大风过程 / 强阵风过程」，精确风级写入 grade_label
        _, _, wind_grade = beaufort_wind_grade(peak_gust)
        if peak_gust >= 24.5:
            wind_sev, wind_lvl = "大风过程", "critical"
        elif peak_gust >= 17.2:
            wind_sev, wind_lvl = "大风过程", "timeSensitive"
        else:
            wind_sev, wind_lvl = "强阵风过程", "active"
        events.append({
            "kind": "wind",
            "title": f"{city['name']} · {core[0]['date'][5:]}~{core[-1]['date'][5:]} {wind_sev}（{wind_grade} {peak_gust:.0f}m/s）",
            "severity_label": wind_sev,
            "grade_label": wind_grade,
            "level": wind_lvl,
            "tone": "warning",
            "city": city,
            "start_time": core[0]["time"],
            "end_time": core[-1]["time"],
            "duration_hours": len(core) * 3,
            "lead_days": lead_days,
            "lead_text": lead_text,
            "is_ongoing": lead_days <= 0,
            "primary_metric": peak_slot["gust_max"],
            "primary_unit": "m/s",
            "gfs_total": peak_slot["gust_max"],
            "ec_total": None,
            "max_depth_cm": 0.0,
            "gfs_max_depth_cm": 0.0,
            "ec_max_depth_cm": None,
            "net_depth_cm": 0.0,
            "depth_impact": "",
            "peak_slot": peak_slot["span_label"],
            "peak_slot_val": f"{peak_slot['gust_max']:.1f}m/s",
            "peak_depth_slot": "",
            "min_temp": round(min(x["temp_min"] for x in core), 1),
            "max_gust": peak_slot["gust_max"],
            "consensus": "双模式融合确认",
            "consensus_tone": "warning",
            "slots_3h": core[:16],
        })

    # 严格按时间先后排序，确保卡片与界面呈现“时间推进式”演变脉络
    priority = {"snow": 0, "rain": 1, "cold": 2, "wind": 3}
    events.sort(key=lambda e: (e["start_time"], priority.get(e["kind"], 9)))
    return events[:6]


def _build_15day_timeline_segments(
    stages: list[dict[str, Any]],
    now_cst: datetime,
    horizon_days: float = 15.0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    将未来 15 天（horizon_days）切分为无重叠的比例区间，用于绘制带日期标注的推进式进度条。
    返回: (bar_segments, stage_markers)
    """
    day0 = now_cst.replace(hour=0, minute=0, second=0, microsecond=0)
    total_h = horizon_days * 24.0

    # 按半天 (12h) 分桶覆盖 15 天，重叠时按严重度优先（暴雪 > 暴雨 > 寒潮 > 大风）
    prio = {"snow": 4, "rain": 3, "cold": 2, "wind": 1, "calm": 0}
    n_bins = int(horizon_days * 2)  # 30 个半天桶
    bin_kind: list[str] = ["calm"] * n_bins
    bin_stage: list[int] = [0] * n_bins

    markers: list[dict[str, Any]] = []
    for st in stages:
        s_dt = _parse_local_dt(st["start_time"])
        e_dt = _parse_local_dt(st["end_time"])
        if not s_dt or not e_dt:
            continue
        s_h = max(0.0, (s_dt - day0).total_seconds() / 3600.0)
        e_h = min(total_h, max(s_h + 6.0, (e_dt - day0).total_seconds() / 3600.0 + 3.0))
        b0 = max(0, min(n_bins - 1, int(s_h // 12)))
        b1 = max(b0, min(n_bins - 1, int((e_h - 0.1) // 12)))
        k = st["kind"]
        for b in range(b0, b1 + 1):
            if prio.get(k, 0) >= prio.get(bin_kind[b], 0):
                bin_kind[b] = k
                bin_stage[b] = st["stage_no"]

        markers.append({
            "stage_no": st["stage_no"],
            "kind": k,
            "icon": KIND_META.get(k, KIND_META["snow"])["icon"],
            "color": KIND_META.get(k, KIND_META["snow"])["color"],
            "date_cn": st["date_span_cn"],
            "short_label": st["severity_label"].replace("过程", ""),
            "pct_start": round((s_h / total_h) * 100.0, 1),
            "pct_end": round((e_h / total_h) * 100.0, 1),
        })

    # 合并相邻同类型桶为简洁比例段
    segments: list[dict[str, Any]] = []
    idx = 0
    while idx < n_bins:
        cur_k = bin_kind[idx]
        cur_st = bin_stage[idx]
        j = idx + 1
        while j < n_bins and bin_kind[j] == cur_k and bin_stage[j] == cur_st:
            j += 1
        seg_start_dt = day0 + timedelta(hours=idx * 12)
        seg_end_dt = day0 + timedelta(hours=j * 12)
        pct = round(((j - idx) / n_bins) * 100.0, 2)
        kmeta = KIND_META.get(cur_k)
        segments.append({
            "kind": cur_k,
            "stage_no": cur_st,
            "pct": pct,
            "color": kmeta["color"] if kmeta else "rgba(120,120,128,0.18)",
            "grad": kmeta["grad"] if kmeta else "",
            "start_cn": f"{seg_start_dt.month}月{seg_start_dt.day}日",
            "end_cn": f"{seg_end_dt.month}月{seg_end_dt.day}日",
            "label": (f"{kmeta['icon']}{kmeta['short']}" if kmeta else "平稳"),
        })
        idx = j

    return segments, markers


def build_city_progression_html_block(track: dict[str, Any]) -> dict[str, Any]:
    """
    100% 纯 HTML+CSS（Poster mode=inline 白名单，零 PNG 图片、零 SVG、零 JS，原生自适应深浅色）多图表追踪面板：
    1. 未来 15 天天气演变推进进度条（正下方标注精确几月几号与天气状态）+ 焦点阶段倒计时/实时进度条；
    2. 未来 15 天每日「降雪/降雨 + 预计最深积雪」竖向双柱图 + 每日冰点/气温微条；
    3. 焦点阶段「逐 3 小时新增降雪 & 预计积雪深度」竖向演变柱图（底部标注 3h 时段与 ≤0°C 冰蓝气温）；
    4. 按时间推进串联的多阶段「GFS vs ECMWF 双模式对比条」。
    """
    stages = track.get("stages") or ([track["latest_event"]] if track.get("latest_event") else [])
    overall = track.get("overall") or {}
    city_name = str(track.get("city_name") or "城市")
    if not stages:
        return {"type": "html", "mode": "inline", "html": "<p>未来 15 天暂无重大恶劣天气过程</p>"}

    # ---------- Chart 1: 4 列超紧凑微指标带 + 15 天单行日期标注进度条（去除重复倒计时框） ----------
    segs = overall.get("timeline_segments") or []
    markers = overall.get("stage_markers") or []
    win_start = str(overall.get("window_start_cn") or "")
    win_end = str(overall.get("window_end_cn") or "")
    today_cn = str(overall.get("today_cn") or win_start)
    focal = track.get("focal_event") or stages[0]
    f_meta = KIND_META.get(focal.get("kind", "snow"), KIND_META["snow"])

    # 紧凑日期短格式（12月14日~17日 -> 14~17日），保证手机窄屏单行排布不折行
    def _short_tick_date(cn_span: str) -> str:
        s = re.sub(r"^\d+月", "", cn_span)
        s = re.sub(r"日(?=~)", "", s)
        return s or cn_span

    kind_char = {"snow": "雪", "rain": "雨", "cold": "冷", "wind": "风"}
    bar_parts: list[str] = []
    for idx, seg in enumerate(segs):
        bg = f"background-image:{seg['grad']};" if seg.get("grad") else "background:rgba(120,120,128,0.16);"
        radius = ""
        if idx == 0 and len(segs) == 1:
            radius = "border-radius:99px;"
        elif idx == 0:
            radius = "border-radius:99px 0 0 99px;"
        elif idx == len(segs) - 1:
            radius = "border-radius:0 99px 99px 0;"
        bar_parts.append(f"<div style='width:{seg['pct']}%;height:10px;{bg}{radius}'></div>")

    tick_pills: list[str] = [
        f"<span style='font-size:10px;color:#8e8e93;font-family:monospace;white-space:nowrap'>{html.escape(_short_tick_date(today_cn))}</span>"
    ]
    for mk in markers[:4]:
        k_short = kind_char.get(mk["kind"], "雪")
        tick_pills.append(
            f"<span style='font-size:10px;font-weight:700;color:{mk['color']};font-family:monospace;white-space:nowrap'>"
            f"{html.escape(_short_tick_date(mk['date_cn']))}{html.escape(mk['icon'])}{html.escape(k_short)}</span>"
        )
    tick_pills.append(
        f"<span style='font-size:10px;color:#8e8e93;font-family:monospace;white-space:nowrap'>{html.escape(_short_tick_date(win_end))}</span>"
    )

    # 4 列超紧凑微指标带（替代原占高 220px 的 4 张次要原生指标卡）
    cons_short = short_consensus_tag(focal.get("consensus"))
    min_t_val = overall.get("min_temp", focal.get("min_temp", "--"))
    max_g_val = overall.get("max_gust", focal.get("max_gust", "--"))
    micro_kpis = [
        ("首波启动", str(focal.get("lead_text") or "近期"), f"{focal.get('start_md_cn', '')}起", f_meta["color"]),
        ("最强 3h", str(focal.get("peak_slot_val") or "--"), str(focal.get("peak_slot") or "--").replace("时", "h"), "#af52de"),
        ("15天低温", f"{min_t_val}°C", f"共 {len(stages)} 阶段", "#30b0c7" if (isinstance(min_t_val, (int, float)) and min_t_val <= 0) else "#ff9500"),
        ("最大阵风", f"{max_g_val}m/s", cons_short, "#5856d6"),
    ]
    micro_cells = "".join(
        f"<div style='background:rgba(120,120,128,0.08);border-radius:10px;padding:6px 6px;text-align:center'>"
        f"<div style='font-size:9px;color:#8e8e93'>{html.escape(lbl)}</div>"
        f"<div style='font-size:13px;font-weight:700;font-family:monospace;color:{col};margin-top:1px'>{html.escape(val)}</div>"
        f"<div style='font-size:9px;color:#8e8e93;font-family:monospace;white-space:nowrap;overflow:hidden;text-overflow:ellipsis'>{html.escape(sub)}</div>"
        f"</div>"
        for lbl, val, sub, col in micro_kpis
    )

    axis_html = (
        f"<div style='margin-bottom:10px;padding-bottom:10px;border-bottom:1px solid rgba(120,120,128,0.16)'>"
        f"<div style='display:grid;grid-template-columns:repeat(4,1fr);gap:6px;margin-bottom:10px'>"
        f"{micro_cells}"
        f"</div>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:5px;gap:6px;flex-wrap:wrap'>"
        f"<strong style='font-size:12px'>{html.escape(city_name)} · 15 天演变进程</strong>"
        f"<span style='font-size:10px;color:#8e8e93;font-family:monospace'>{html.escape(win_start)} → {html.escape(win_end)}</span>"
        f"</div>"
        f"<div style='display:flex;width:100%;height:10px;background:rgba(120,120,128,0.14);border-radius:99px;gap:1px'>"
        f"{''.join(bar_parts)}"
        f"</div>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;margin-top:5px;gap:4px;overflow-x:auto'>"
        f"{''.join(tick_pills)}"
        f"</div>"
        f"</div>"
    )

    # ---------- Chart 2: 未来 15 天每日「降雪/降雨 + 预计积雪深度 + 气温区间」纯 HTML 竖向柱图 ----------
    chart_slots = track.get("slots_chart") or []
    daily_chart_html = ""
    if chart_slots:
        by_day: dict[str, list[dict[str, Any]]] = {}
        day_order: list[str] = []
        for s in chart_slots:
            d_k = str(s.get("time") or "")[:10]
            if not d_k:
                continue
            if d_k not in by_day:
                by_day[d_k] = []
                day_order.append(d_k)
            by_day[d_k].append(s)

        days_agg: list[dict[str, Any]] = []
        for d_k in day_order[:15]:
            ds = by_day[d_k]
            sn_sum = round(sum(float(x.get("snow_cm") or 0.0) for x in ds), 1)
            pr_sum = round(sum(float(x.get("precip_mm") or 0.0) for x in ds), 1)
            dep_max = round(max((float(x.get("depth_cm") or 0.0) for x in ds), default=0.0), 1)
            t_lo = round(min((float(x.get("temp_min") or 0.0) for x in ds), default=0.0), 0)
            t_hi = round(max((float(x.get("temp_max") or 0.0) for x in ds), default=0.0), 0)
            days_agg.append({
                "date": d_k,
                "dd": f"{int(d_k[8:10])}",
                "md": f"{int(d_k[5:7])}/{int(d_k[8:10])}",
                "snow": sn_sum,
                "rain": pr_sum,
                "depth": dep_max,
                "tmin": t_lo,
                "tmax": t_hi,
            })

        if days_agg:
            has_snow_any = bool(overall.get("has_snow")) or any(d["snow"] >= 0.2 or d["depth"] >= 0.5 for d in days_agg)
            max_sn = max(2.0, max(d["snow"] for d in days_agg))
            max_rn = max(8.0, max(d["rain"] for d in days_agg))
            max_dp = max(2.0, max(d["depth"] for d in days_agg))
            g_tmin = min(d["tmin"] for d in days_agg)
            g_tmax = max(d["tmax"] for d in days_agg)
            t_span = max(4.0, g_tmax - g_tmin)

            def _fmt_int_deg(val: float) -> str:
                iv = int(round(val))
                return "0°" if iv == 0 else f"{iv}°"

            col_htmls: list[str] = []
            for d_i, d in enumerate(days_agg):
                # 顶部主数值标注：固定行高 12px，杜绝底对齐错位
                if d["depth"] >= 0.5:
                    top_lbl = f"<span style='height:12px;line-height:12px;font-size:9px;font-weight:700;color:#af52de;font-family:monospace;white-space:nowrap'>{d['depth']:.0f}</span>"
                elif d["snow"] >= 0.3:
                    top_lbl = f"<span style='height:12px;line-height:12px;font-size:9px;font-weight:700;color:#5856d6;font-family:monospace;white-space:nowrap'>{d['snow']:.0f}</span>"
                elif d["rain"] >= 5.0:
                    top_lbl = f"<span style='height:12px;line-height:12px;font-size:9px;font-weight:700;color:#10b981;font-family:monospace;white-space:nowrap'>{d['rain']:.0f}</span>"
                else:
                    top_lbl = "<span style='height:12px;line-height:12px;font-size:9px'>&nbsp;</span>"

                # 左柱：日降雪(紫蓝)或降雨(青绿)；右柱：日最深积雪(亮紫粉)
                if d["snow"] >= 0.1:
                    h_left = max(4, int(round((d["snow"] / max_sn) * 62)))
                    bg_left = "background-image:linear-gradient(180deg,#56baff,#5856d6)"
                elif d["rain"] >= 0.5:
                    h_left = max(4, int(round((d["rain"] / max_rn) * 62)))
                    bg_left = "background-image:linear-gradient(180deg,#34d399,#10b981)"
                else:
                    h_left = 2
                    bg_left = "background:rgba(120,120,128,0.16)"

                if has_snow_any:
                    if d["depth"] >= 0.3:
                        h_right = max(4, int(round((d["depth"] / max_dp) * 62)))
                        bg_right = "background-image:linear-gradient(180deg,#ff375f,#af52de)"
                    else:
                        h_right = 2
                        bg_right = "background:rgba(120,120,128,0.12)"
                    bars_pair = (
                        f"<div style='width:6px;height:{h_left}px;border-radius:3px 3px 1px 1px;{bg_left}'></div>"
                        f"<div style='width:6px;height:{h_right}px;border-radius:3px 3px 1px 1px;{bg_right}'></div>"
                    )
                else:
                    bars_pair = f"<div style='width:10px;height:{h_left}px;border-radius:3px 3px 1px 1px;{bg_left}'></div>"

                # 每日迷你气温竖条（≤0°C 冰蓝色，>0°C 暖橙色）；日期统一用日号并禁用折行，保证 15 列像素级齐平
                t_col = "#30b0c7" if d["tmin"] <= 0 else "#ff9500"
                t_pct = max(14, min(100, int(round(((d["tmax"] - g_tmin) / t_span) * 100))))
                date_txt = d["dd"]
                is_hot_day = d["depth"] >= 1.0 or d["snow"] >= 1.0 or d["rain"] >= 10.0
                date_col = "#af52de" if (d["depth"] >= 1.0 or d["snow"] >= 1.0) else ("#10b981" if d["rain"] >= 10.0 else "#8e8e93")

                col_htmls.append(
                    f"<div style='flex:1;min-width:18px;display:flex;flex-direction:column;align-items:center;gap:2px'>"
                    f"{top_lbl}"
                    f"<div style='height:64px;display:flex;align-items:flex-end;justify-content:center;gap:2px;width:100%'>"
                    f"{bars_pair}"
                    f"</div>"
                    f"<div style='width:100%;height:3px;border-radius:99px;background:rgba(120,120,128,0.14);margin-top:2px;display:flex;align-items:center'>"
                    f"<div style='width:{t_pct}%;height:3px;border-radius:99px;background:{t_col}'></div>"
                    f"</div>"
                    f"<span style='height:12px;line-height:12px;font-size:9px;font-family:monospace;color:{t_col};white-space:nowrap'>{_fmt_int_deg(d['tmin'])}</span>"
                    f"<span style='height:12px;line-height:12px;font-size:9px;font-family:monospace;font-weight:{'700' if is_hot_day else '500'};color:{date_col};white-space:nowrap'>{html.escape(date_txt)}</span>"
                    f"</div>"
                )

            legend_2 = (
                "<span style='font-size:10px;color:#8e8e93'>"
                "<span style='color:#5856d6;font-weight:700'>■日降雪</span> "
                "<span style='color:#af52de;font-weight:700'>■最深雪深(cm)</span> "
                "<span style='color:#10b981;font-weight:700'>■日降雨</span> "
                "<span style='color:#30b0c7;font-weight:700'>■≤0°C低温</span>"
                "</span>"
                if has_snow_any else
                "<span style='font-size:10px;color:#8e8e93'><span style='color:#10b981;font-weight:700'>■日降雨(mm)</span> · 下方标注日最低温与日期</span>"
            )
            daily_chart_html = (
                f"<div style='margin-bottom:12px;padding-bottom:10px;border-bottom:1px solid rgba(120,120,128,0.16)'>"
                f"<div style='display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:6px'>"
                f"<strong style='font-size:12px'>15 天逐日柱状图（雨雪量 / 预计雪深 / 日最低温）</strong>"
                f"{legend_2}"
                f"</div>"
                f"<div style='display:flex;align-items:stretch;gap:3px;padding:6px 4px 4px;border-radius:10px;background:rgba(120,120,128,0.06);overflow-x:auto'>"
                f"{''.join(col_htmls)}"
                f"</div>"
                f"</div>"
            )

    # ---------- Chart 3: 焦点阶段「逐 3 小时降雪 & 预计积雪深度」竖向演进柱图 ----------
    focal_slots = focal.get("slots_3h") or []
    focal_chart_html = ""
    if focal_slots:
        f_is_snow = focal.get("kind") == "snow"
        if f_is_snow:
            # 保留连续完整的逐 3 小时时段（不跳过中间日期，横向滑动可看全过程）
            f_active = [s for s in focal_slots if s["snow_cm"] >= 0.08 or s["depth_cm"] >= 0.3]
            f_shown = f_active[:28] if f_active else focal_slots[:24]
        else:
            f_shown = focal_slots[:20]

        max_f_amt = max(1.0, max((float(s["snow_cm"] if f_is_snow else s["precip_mm"]) for s in f_shown), default=1.0))
        max_f_dep = max(1.0, max((float(s["depth_cm"]) for s in f_shown), default=1.0))

        slot_cols: list[str] = []
        last_md_lbl = ""
        for s in f_shown:
            amt = float(s["snow_cm"] if f_is_snow else s["precip_mm"])
            dep = float(s["depth_cm"])
            t_avg = float(s["temp_avg"])
            t_int = int(round(t_avg))
            t_str = "0°" if t_int == 0 else f"{t_int}°"
            md = s["time"][5:10]
            hr = s["time"][11:13]
            show_md = md != last_md_lbl
            last_md_lbl = md

            h_amt = max(3, int(round((amt / max_f_amt) * 56))) if amt >= 0.05 else 2
            h_dep = max(3, int(round((dep / max_f_dep) * 56))) if dep >= 0.2 else 2
            t_col = "#30b0c7" if t_avg <= 0.0 else "#ff9500"

            if f_is_snow:
                top_val = (
                    f"<span style='height:12px;line-height:12px;font-size:9px;font-weight:700;color:#af52de;font-family:monospace;white-space:nowrap'>{dep:.1f}</span>"
                    if dep >= 0.5 else "<span style='height:12px;line-height:12px;font-size:9px'>&nbsp;</span>"
                )
                sub_val = (
                    f"<span style='height:11px;line-height:11px;font-size:8px;color:#56baff;font-family:monospace;white-space:nowrap'>+{amt:.1f}</span>"
                    if amt >= 0.2 else "<span style='height:11px;line-height:11px;font-size:8px;color:#8e8e93'>·</span>"
                )
                bars_3h = (
                    f"<div style='width:6px;height:{h_amt}px;border-radius:3px 3px 1px 1px;background:{'#56baff' if amt >= 0.05 else 'rgba(120,120,128,0.16)'}'></div>"
                    f"<div style='width:8px;height:{h_dep}px;border-radius:3px 3px 1px 1px;background-image:{'linear-gradient(180deg,#ff375f,#af52de,#5856d6)' if dep >= 0.2 else 'none'};background-color:{'transparent' if dep >= 0.2 else 'rgba(120,120,128,0.14)'}'></div>"
                )
            else:
                top_val = (
                    f"<span style='height:12px;line-height:12px;font-size:9px;font-weight:700;color:#10b981;font-family:monospace;white-space:nowrap'>{amt:.1f}</span>"
                    if amt >= 0.3 else "<span style='height:12px;line-height:12px;font-size:9px'>&nbsp;</span>"
                )
                sub_val = ""
                bars_3h = f"<div style='width:12px;height:{h_amt}px;border-radius:3px 3px 1px 1px;background-image:linear-gradient(180deg,#34d399,#10b981)'></div>"

            day_mark_html = html.escape(f"{int(md[:2])}/{int(md[3:])}") if show_md else "&nbsp;"
            slot_cols.append(
                f"<div style='flex:0 0 28px;width:28px;display:flex;flex-direction:column;align-items:center;gap:2px'>"
                f"{top_val}"
                f"<div style='height:58px;display:flex;align-items:flex-end;justify-content:center;gap:2px;width:100%'>"
                f"{bars_3h}"
                f"</div>"
                f"{sub_val}"
                f"<span style='height:12px;line-height:12px;font-size:9px;font-family:monospace;color:{t_col};font-weight:600;white-space:nowrap'>{t_str}</span>"
                f"<span style='height:12px;line-height:12px;font-size:9px;font-family:monospace;color:#8e8e93;white-space:nowrap'>{hr}h</span>"
                f"<span style='height:12px;line-height:12px;font-size:8px;font-family:monospace;color:{f_meta['color']};font-weight:700;white-space:nowrap'>{day_mark_html}</span>"
                f"</div>"
            )

        chart3_title = (
            f"阶段 {focal.get('stage_no', 1)} 逐 3 小时降雪 & 预计积雪深度柱图（cm）"
            if f_is_snow else f"阶段 {focal.get('stage_no', 1)} 逐 3 小时降雨强度柱图（mm）"
        )
        chart3_leg = (
            "<span style='font-size:10px;color:#8e8e93'><span style='color:#56baff;font-weight:700'>■3h降雪</span> <span style='color:#af52de;font-weight:700'>■预计雪深</span> · 可横向滑动查看全过程</span>"
            if f_is_snow else "<span style='font-size:10px;color:#8e8e93'><span style='color:#10b981;font-weight:700'>■3h降雨</span> · 可横向滑动查看全过程</span>"
        )
        focal_chart_html = (
            f"<div style='margin-bottom:12px;padding-bottom:10px;border-bottom:1px solid rgba(120,120,128,0.16)'>"
            f"<div style='display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:6px'>"
            f"<strong style='font-size:12px'>{html.escape(chart3_title)}</strong>"
            f"{chart3_leg}"
            f"</div>"
            f"<div style='display:flex;align-items:stretch;gap:4px;padding:6px 6px 4px;border-radius:10px;background:rgba(120,120,128,0.06);overflow-x:auto'>"
            f"{''.join(slot_cols)}"
            f"</div>"
            f"</div>"
        )

    # ---------- Chart 4: 按时间推进串联各阶段「GFS vs ECMWF 双模式对比条」 ----------
    stage_blocks: list[str] = []
    for s_idx, ev in enumerate(stages):
        kind = ev["kind"]
        km = KIND_META.get(kind, KIND_META["snow"])
        g_tot = float(ev.get("gfs_total") or 0.0)
        e_tot = ev.get("ec_total")
        g_dep = float(ev.get("gfs_max_depth_cm") or 0.0)
        e_dep = ev.get("ec_max_depth_cm")
        unit = ev.get("primary_unit") or km["unit"]

        def _bar_w(val: float, max_ref: float) -> str:
            if val <= 0.04 or max_ref <= 0:
                return "0%"
            return f"{max(4.0, min(100.0, val / max_ref * 100.0)):.1f}%"

        cmp_rows: list[str] = []
        if kind == "snow":
            max_s = max(1.0, g_tot, float(e_tot or 0.0))
            max_d = max(1.0, g_dep, float(e_dep or 0.0), float(ev.get("max_depth_cm") or 0.0))
            cmp_rows.append(
                f"<div style='display:flex;align-items:center;gap:6px;margin-top:4px;font-size:11px'>"
                f"<span style='width:58px;color:#8e8e93;flex-shrink:0'>累计降雪</span>"
                f"<div style='flex:1;display:flex;flex-direction:column;gap:3px'>"
                f"<div style='display:flex;align-items:center;gap:6px'>"
                f"<span style='width:30px;font-family:monospace;font-size:10px;color:#64d2ff'>GFS</span>"
                f"<div style='flex:1;height:6px;background:rgba(120,120,128,0.16);border-radius:99px'>"
                f"<div style='width:{_bar_w(g_tot, max_s)};height:6px;border-radius:99px;background:#64d2ff'></div></div>"
                f"<span style='width:46px;text-align:right;font-family:monospace;font-weight:700'>{g_tot:.1f}cm</span></div>"
                + (
                    f"<div style='display:flex;align-items:center;gap:6px'>"
                    f"<span style='width:30px;font-family:monospace;font-size:10px;color:#ff375f'>EC</span>"
                    f"<div style='flex:1;height:6px;background:rgba(120,120,128,0.16);border-radius:99px'>"
                    f"<div style='width:{_bar_w(float(e_tot), max_s)};height:6px;border-radius:99px;background:#ff375f'></div></div>"
                    f"<span style='width:46px;text-align:right;font-family:monospace;font-weight:700'>{float(e_tot):.1f}cm</span></div>"
                    if e_tot is not None else ""
                )
                + f"</div></div>"
            )
            cmp_rows.append(
                f"<div style='display:flex;align-items:center;gap:6px;margin-top:5px;font-size:11px'>"
                f"<span style='width:58px;color:#af52de;font-weight:700;flex-shrink:0'>预计雪深</span>"
                f"<div style='flex:1;display:flex;flex-direction:column;gap:3px'>"
                f"<div style='display:flex;align-items:center;gap:6px'>"
                f"<span style='width:30px;font-family:monospace;font-size:10px;color:#64d2ff'>GFS</span>"
                f"<div style='flex:1;height:6px;background:rgba(120,120,128,0.16);border-radius:99px'>"
                f"<div style='width:{_bar_w(g_dep, max_d)};height:6px;border-radius:99px;background-image:linear-gradient(90deg,#56baff,#5856d6)'></div></div>"
                f"<span style='width:46px;text-align:right;font-family:monospace;font-weight:700'>{g_dep:.1f}cm</span></div>"
                + (
                    f"<div style='display:flex;align-items:center;gap:6px'>"
                    f"<span style='width:30px;font-family:monospace;font-size:10px;color:#ff375f'>EC</span>"
                    f"<div style='flex:1;height:6px;background:rgba(120,120,128,0.16);border-radius:99px'>"
                    f"<div style='width:{_bar_w(float(e_dep), max_d)};height:6px;border-radius:99px;background-image:linear-gradient(90deg,#af52de,#ff375f)'></div></div>"
                    f"<span style='width:46px;text-align:right;font-family:monospace;font-weight:700'>{float(e_dep):.1f}cm</span></div>"
                    if e_dep is not None else ""
                )
                + f"</div></div>"
            )
            sub_line = f"峰值 {ev['peak_slot']} (+{ev['peak_slot_val']}) · 最深积雪 {ev['max_depth_cm']:.1f}cm · {ev['depth_impact']}"
        else:
            max_v = max(1.0, g_tot, float(e_tot or 0.0))
            cmp_rows.append(
                f"<div style='display:flex;align-items:center;gap:6px;margin-top:4px;font-size:11px'>"
                f"<span style='width:58px;color:#8e8e93;flex-shrink:0'>双模式对比</span>"
                f"<div style='flex:1;display:flex;flex-direction:column;gap:3px'>"
                f"<div style='display:flex;align-items:center;gap:6px'>"
                f"<span style='width:30px;font-family:monospace;font-size:10px;color:#64d2ff'>GFS</span>"
                f"<div style='flex:1;height:6px;background:rgba(120,120,128,0.16);border-radius:99px'>"
                f"<div style='width:{_bar_w(g_tot, max_v)};height:6px;border-radius:99px;background-image:{km['grad']}'></div></div>"
                f"<span style='width:54px;text-align:right;font-family:monospace;font-weight:700'>{g_tot:.1f}{unit}</span></div>"
                + (
                    f"<div style='display:flex;align-items:center;gap:6px'>"
                    f"<span style='width:30px;font-family:monospace;font-size:10px;color:#ff375f'>EC</span>"
                    f"<div style='flex:1;height:6px;background:rgba(120,120,128,0.16);border-radius:99px'>"
                    f"<div style='width:{_bar_w(float(e_tot), max_v)};height:6px;border-radius:99px;background:#ff375f'></div></div>"
                    f"<span style='width:54px;text-align:right;font-family:monospace;font-weight:700'>{float(e_tot):.1f}{unit}</span></div>"
                    if e_tot is not None else ""
                )
                + f"</div></div>"
            )
            sub_line = f"峰值 {ev['peak_slot']} ({ev['peak_slot_val']}) · 最低温 {ev['min_temp']:.1f}°C · 阵风 {ev['max_gust']:.1f}m/s"

        gap_mb = "margin-bottom:10px;" if s_idx < len(stages) - 1 else ""
        grade_suffix = f" · {ev['grade_label']}" if ev.get("grade_label") else ""
        stage_blocks.append(
            f"<div style='border-left:3px solid {km['color']};padding:5px 0 5px 10px;{gap_mb}'>"
            f"<div style='display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:2px'>"
            f"<strong style='font-size:12px;color:{km['color']}'>阶段 {ev.get('stage_no', s_idx + 1)} · {html.escape(ev.get('date_span_cn', ''))} · {html.escape(km['icon'])} {html.escape(ev['severity_label'])}{html.escape(grade_suffix)}</strong>"
            f"<span style='font-size:10px;color:#8e8e93'>{html.escape(ev.get('consensus', ''))}</span>"
            f"</div>"
            f"<div style='font-size:11px;color:#8e8e93;margin-bottom:3px'>{html.escape(sub_line)}</div>"
            f"{''.join(cmp_rows)}"
            f"</div>"
        )

    body = (
        f"<section style='border:1px solid rgba(120,120,128,0.18);border-radius:14px;padding:12px 14px'>"
        f"{axis_html}"
        f"{daily_chart_html}"
        f"{focal_chart_html}"
        f"{''.join(stage_blocks)}"
        f"</section>"
    )
    return {"type": "html", "mode": "inline", "html": body}


def build_city_progression_markdown(track: dict[str, Any]) -> str:
    """按时间先后推进生成单城完整逐 3 小时预报 Markdown 表格（每个 3h 时段均标注预计积雪深度与双模式对照）。"""
    stages = track.get("stages") or ([track["latest_event"]] if track.get("latest_event") else [])
    city_name = str(track.get("city_name") or "城市")
    overall = track.get("overall") or {}
    lines = [
        f"### {city_name} · 未来 15 天恶劣天气时间推进明细（3h 粒度）",
        f"> **演变脉络**：{overall.get('chain_summary', '')}",
        "",
    ]

    for idx, ev in enumerate(stages):
        km = KIND_META.get(ev["kind"], KIND_META["snow"])
        slots = ev.get("slots_3h") or []
        g_txt = f" · {ev['grade_label']}" if ev.get("grade_label") else ""
        lines.append(
            f"#### 阶段 {ev.get('stage_no', idx + 1)} · {ev.get('date_span_cn', '')} · {km['icon']} {ev['severity_label']}{g_txt}（{ev['consensus']}）"
        )
        if ev["kind"] == "snow":
            ec_t = f" / EC {ev['ec_total']:.1f}cm" if ev.get("ec_total") is not None else ""
            ec_d = f" / EC {ev['ec_max_depth_cm']:.1f}cm" if ev.get("ec_max_depth_cm") is not None else ""
            m24 = f" · 最大24h **{ev['max_24h_metric']:.1f} cm**" if ev.get("max_24h_metric") is not None else ""
            lines.append(
                f"累计降雪 **{ev['primary_metric']:.1f} cm**（GFS {ev['gfs_total']:.1f}cm{ec_t}）{m24} · "
                f"预计最深积雪 **{ev['max_depth_cm']:.1f} cm**（GFS {ev['gfs_max_depth_cm']:.1f}cm{ec_d} · {ev['depth_impact']}）"
            )
            lines.extend([
                "",
                "| 3小时时段 | 天气 | 3h降雪 | 预计积雪深度 (GFS/EC) | 气温 | 阵风 |",
                "| :--- | :--- | :---: | :---: | :---: | :---: |",
            ])
            for s in slots[:24]:
                ec_ds = f"/{s['ec_depth_cm']:.1f}" if s["ec_depth_cm"] is not None else ""
                dep_str = f"**{s['depth_cm']:.1f} cm** ({s['gfs_depth_cm']:.1f}{ec_ds})"
                sn_str = f"❄ {s['snow_cm']:.1f} cm" if s["snow_cm"] >= 0.05 else "0"
                lines.append(
                    f"| {s['span_label']} | {s['weather_text']} | {sn_str} | {dep_str} | {s['temp_min']:.0f}~{s['temp_max']:.0f}°C | {s['gust_max']:.1f}m/s |"
                )
        else:
            lines.append(
                f"过程强度 **{ev['primary_metric']:.1f} {ev['primary_unit']}** · 最强3h `{ev['peak_slot']}` ({ev['peak_slot_val']}) · 最低温 {ev['min_temp']:.1f}°C"
            )
            lines.extend([
                "",
                "| 3小时时段 | 天气 | 3h降水 | 预计积雪 | 气温 | 阵风 |",
                "| :--- | :--- | :---: | :---: | :---: | :---: |",
            ])
            for s in slots[:16]:
                pr_str = f"{s['precip_mm']:.1f} mm" if s["precip_mm"] >= 0.1 else "0"
                dep_str = f"{s['depth_cm']:.1f} cm" if s["depth_cm"] >= 0.2 else "--"
                lines.append(
                    f"| {s['span_label']} | {s['weather_text']} | {pr_str} | {dep_str} | {s['temp_min']:.0f}~{s['temp_max']:.0f}°C | {s['gust_max']:.1f}m/s |"
                )
        lines.append("")
    return "\n".join(lines).strip()


def build_3h_html_bar_block(event: dict[str, Any]) -> dict[str, Any]:
    """
    生成符合 Poster html_whitelist (mode=inline) 的「逐 3 小时降雪/积雪深度/降雨强度可视化卡片」。
    每一行明确显示 3 小时时段、新增量、期末预计积雪深度与气温。
    """
    slots = event.get("slots_3h") or []
    kind = event["kind"]
    if not slots:
        return {"type": "html", "mode": "inline", "html": "<p>暂无逐 3 小时时段数据</p>"}

    # 暴雪/暴雨优先展示有实质降雪/降水或有积雪的 3h 时段（保留核心与峰值，最多 22 段）
    if kind == "snow":
        active_slots = [s for s in slots if s["snow_cm"] >= 0.2 or s["depth_cm"] >= 0.5]
        shown = active_slots[:22] if len(active_slots) <= 22 else active_slots[-22:]
        if not shown:
            shown = slots[:16]
        max_bar = max(1.0, max(s["depth_cm"] for s in shown), max(s["snow_cm"] * 2.0 for s in shown))
        header_title = f"{event['city']['name']} · 逐 3 小时降雪与预计积雪深度"
        header_sub = f"最深 {event['max_depth_cm']:.1f} cm · {event['depth_impact']}"
    elif kind == "rain":
        shown = [s for s in slots if s["precip_mm"] >= 0.5][:20] or slots[:14]
        max_bar = max(2.0, max(s["precip_mm"] for s in shown))
        header_title = f"{event['city']['name']} · 逐 3 小时降雨强度分布"
        header_sub = f"过程累计 {event['primary_metric']:.1f} mm"
    elif kind == "cold":
        shown = slots[:12]
        max_bar = max(1.0, max(abs(s["temp_min"]) for s in shown))
        header_title = f"{event['city']['name']} · 逐 3 小时降温进程"
        header_sub = f"最低 {event['min_temp']:.1f}°C · 降幅 {event['primary_metric']:.1f}°C"
    else:
        shown = slots[:12]
        max_bar = max(10.0, max(s["gust_max"] for s in shown))
        header_title = f"{event['city']['name']} · 逐 3 小时阵风强度"
        header_sub = f"最大阵风 {event['max_gust']:.1f} m/s"

    rows: list[str] = []
    for idx, s in enumerate(shown):
        border = "border-bottom:1px solid rgba(120,120,128,0.14);" if idx < len(shown) - 1 else ""
        span_txt = html.escape(s["span_label"])
        t_txt = f"{s['temp_avg']:.0f}°"

        if kind == "snow":
            pct = max(4.0, min(100.0, (s["depth_cm"] / max_bar) * 100.0)) if s["depth_cm"] > 0 else max(3.0, min(100.0, (s["snow_cm"] * 2.0 / max_bar) * 100.0))
            mid_txt = f"+{s['snow_cm']:.1f}cm" if s["snow_cm"] >= 0.05 else "间歇"
            right_txt = f"积雪 {s['depth_cm']:.1f}cm"
            grad = "linear-gradient(90deg,#56baff,#5856d6,#af52de)"
            right_col = "#af52de" if s["depth_cm"] >= 5.0 else "#007aff"
        elif kind == "rain":
            pct = max(5.0, min(100.0, (s["precip_mm"] / max_bar) * 100.0))
            mid_txt = s["weather_text"]
            right_txt = f"{s['precip_mm']:.1f}mm"
            grad = "linear-gradient(90deg,#30b0c7,#007aff,#5856d6)"
            right_col = "#007aff"
        elif kind == "cold":
            pct = max(8.0, min(100.0, ((s["temp_max"] - event["min_temp"]) / max(1.0, event["primary_metric"])) * 100.0))
            mid_txt = s["weather_text"]
            right_txt = f"{s['temp_min']:.1f}°C"
            grad = "linear-gradient(90deg,#5856d6,#30b0c7)"
            right_col = "#5856d6"
        else:
            pct = max(8.0, min(100.0, (s["gust_max"] / max_bar) * 100.0))
            mid_txt = f"风{s['wind_max']:.0f}"
            right_txt = f"阵{s['gust_max']:.1f}m/s"
            grad = "linear-gradient(90deg,#ff9500,#ff3b30)"
            right_col = "#ff9500"

        rows.append(
            f"<div style='display:flex;align-items:center;gap:8px;padding:6px 2px;{border}font-size:12px'>"
            f"<span style='width:92px;font-family:monospace;font-weight:700;flex-shrink:0'>{span_txt}</span>"
            f"<span style='width:52px;color:#8e8e93;font-size:11px;flex-shrink:0'>{html.escape(mid_txt)}</span>"
            f"<div style='flex:1;height:7px;background:rgba(120,120,128,0.16);border-radius:99px;display:flex;align-items:center'>"
            f"<div style='width:{pct:.1f}%;height:7px;border-radius:99px;background-image:{grad}'></div>"
            f"</div>"
            f"<span style='width:78px;text-align:right;font-weight:700;font-family:monospace;color:{right_col};flex-shrink:0'>{html.escape(right_txt)}</span>"
            f"<span style='width:32px;text-align:right;color:#8e8e93;font-family:monospace;flex-shrink:0'>{t_txt}</span>"
            f"</div>"
        )

    body = (
        f"<section style='border:1px solid rgba(120,120,128,0.18);border-radius:14px;padding:12px 14px'>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;gap:8px;flex-wrap:wrap'>"
        f"<strong style='font-size:13px'>{html.escape(header_title)}</strong>"
        f"<span style='font-size:11px;color:#af52de;font-weight:700'>{html.escape(header_sub)}</span>"
        f"</div>"
        f"{''.join(rows)}"
        f"</section>"
    )
    return {"type": "html", "mode": "inline", "html": body}


def build_3h_markdown_table(event: dict[str, Any]) -> str:
    """生成过程内完整逐 3 小时预报 Markdown 表格（特别突出每个 3 小时时间段的预计积雪深度与双模式对比）。"""
    slots = event.get("slots_3h") or []
    kind = event["kind"]
    lines = [
        f"### {event['city']['name']} · 过程逐 3 小时精细预报",
        "",
    ]
    if kind == "snow":
        lines.extend([
            "| 3小时时段 | 天气 | 3h降雪 | 预计积雪深度 (GFS/EC) | 气温 | 最大阵风 |",
            "| :--- | :--- | :---: | :---: | :---: | :---: |",
        ])
        for s in slots[:28]:
            ec_d = f"/{s['ec_depth_cm']:.1f}" if s["ec_depth_cm"] is not None else ""
            dep_str = f"**{s['depth_cm']:.1f} cm** ({s['gfs_depth_cm']:.1f}{ec_d})"
            sn_str = f"❄ {s['snow_cm']:.1f} cm" if s["snow_cm"] >= 0.05 else "0"
            lines.append(
                f"| {s['span_label']} | {s['weather_text']} | {sn_str} | {dep_str} | {s['temp_min']:.0f}~{s['temp_max']:.0f}°C | {s['gust_max']:.1f}m/s |"
            )
    else:
        lines.extend([
            "| 3小时时段 | 天气 | 3h降水 | 预计积雪 | 气温 | 最大阵风 |",
            "| :--- | :--- | :---: | :---: | :---: | :---: |",
        ])
        for s in slots[:20]:
            pr_str = f"{s['precip_mm']:.1f} mm" if s["precip_mm"] >= 0.1 else "0"
            dep_str = f"{s['depth_cm']:.1f} cm" if s["depth_cm"] >= 0.2 else "--"
            lines.append(
                f"| {s['span_label']} | {s['weather_text']} | {pr_str} | {dep_str} | {s['temp_min']:.0f}~{s['temp_max']:.0f}°C | {s['gust_max']:.1f}m/s |"
            )
    return "\n".join(lines)


class StormTracker:
    """未来 15 天（逐 3 小时双模式）恶劣天气过程识别、持久化跟踪与演变状态机。"""

    def __init__(self) -> None:
        self._cache = TTLCache(max_items=256, default_ttl=1800)  # 30 分钟双模式缓存
        self.tracks: dict[str, dict[str, Any]] = self._load_tracks()

    def _load_tracks(self) -> dict[str, dict[str, Any]]:
        if TRACKS_PATH.exists():
            try:
                data = json.loads(TRACKS_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception as exc:
                logger.warning("Failed to load storm_tracks.json: %s", exc)
        return {}

    def _save_tracks(self) -> None:
        TRACKS_PATH.write_text(json.dumps(self.tracks, ensure_ascii=False, indent=2), encoding="utf-8")

    async def fetch_16d_dual_3h(self, lat: float, lon: float, force_refresh: bool = False) -> list[dict[str, Any]]:
        q_lat, q_lon = quantize_coord(lat, lon, 0.1)
        ckey = f"dual16d:{q_lat:.2f}:{q_lon:.2f}"
        if not force_refresh:
            cached = self._cache.get(ckey)
            if cached is not None:
                return cached

        params = {
            "latitude": q_lat,
            "longitude": q_lon,
            "hourly": "temperature_2m,precipitation,snowfall,snow_depth,wind_speed_10m,wind_gusts_10m,weather_code,cloud_cover",
            "models": "gfs_seamless,ecmwf_ifs025",
            "forecast_days": 16,
            "timezone": "auto",
            "wind_speed_unit": "ms",
        }
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=6.0)) as client:
            resp = await client.get(FORECAST_URL, params=params)
            resp.raise_for_status()
            data = resp.json()

        slots = aggregate_3h_slots(data.get("hourly") or {})
        self._cache.set(ckey, slots)
        return slots

    def _match_existing_track(self, city_name: str, kind: str, start_time: str) -> str | None:
        """若同城同类型且起报时间差 <= 4 天，复用同一 track_id（同一张实时卡原地跟踪）。"""
        try:
            new_dt = datetime.strptime(start_time[:16], "%Y-%m-%dT%H:%M")
        except Exception:
            return None

        for tid, tr in self.tracks.items():
            if tr.get("status") in ("ended", "cancelled"):
                continue
            if tr.get("city_name") == city_name and tr.get("kind") == kind:
                try:
                    old_dt = datetime.strptime(str(tr.get("start_time", ""))[:16], "%Y-%m-%dT%H:%M")
                    if abs((new_dt - old_dt).days) <= 4:
                        return tid
                except Exception:
                    continue
        return None

    async def scan_city(
        self,
        city: dict[str, Any],
        cfg: dict[str, Any],
        force_refresh: bool = False,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """
        单城统一时间推进式跟踪：每个城市仅维护 1 张 15 天恶劣天气实时卡 (gfs-storm-city-<slug>)，
        将未来 15 天内全部恶劣天气阶段按时间先后串联演进，同时自动静默归档旧版拆分卡片。
        """
        slots = await self.fetch_16d_dual_3h(float(city["lat"]), float(city["lon"]), force_refresh=force_refresh)
        detected = detect_15day_events(city, slots, cfg)

        now_cst = datetime.now(CST)
        now_hm = now_cst.strftime("%m-%d %H:%M")
        city_name = str(city["name"])
        city_tid = f"gfs-storm-city-{_slug(city_name)}"
        actions_out: list[dict[str, Any]] = []

        # 1. 自动清理旧版同一城市拆分出的多张子卡片（静默取消置顶并短 TTL 归档）
        for old_tid, old_tr in list(self.tracks.items()):
            if old_tid == city_tid:
                continue
            if old_tr.get("city_name") == city_name and old_tr.get("status") not in ("ended", "cancelled"):
                old_tr["status"] = "cancelled"
                old_tr["updated_at"] = now_cst.strftime("%Y-%m-%dT%H:%M:%S+08:00")
                actions_out.append({
                    "action": "close",
                    "track": old_tr,
                    "notify": False,
                    "notify_reason": "已合并为单城时间推进追踪卡",
                })

        # 2. 若未来 15 天无达阈值恶劣天气过程，处理单城主卡的结束/消散归档
        if not detected:
            existing = self.tracks.get(city_tid)
            if existing and existing.get("status") not in ("ended", "cancelled"):
                end_str = str(existing.get("end_time") or "")
                already_past = bool(end_str and end_str < now_cst.strftime("%Y-%m-%dT%H:%M"))
                existing["miss_count"] = int(existing.get("miss_count") or 0) + 1
                if already_past or existing["miss_count"] >= 2:
                    existing["status"] = "ended" if already_past else "cancelled"
                    existing["updated_at"] = now_cst.strftime("%Y-%m-%dT%H:%M:%S+08:00")
                    end_title = "全部过程已结束 · 解除跟踪" if already_past else "预报大幅调弱消散 · 自动撤回"
                    tl = existing.get("timeline") or []
                    tl.insert(0, {
                        "time": now_hm,
                        "title": end_title,
                        "text": "15天追踪卡已取消置顶，48 小时后自动清理。",
                        "tone": "success",
                    })
                    existing["timeline"] = tl[:25]
                    actions_out.append({
                        "action": "close",
                        "track": existing,
                        "notify": False,
                        "notify_reason": end_title,
                    })
            self._save_tracks()
            return [], actions_out

        # 3. 为每个阶段补充中文日期标注与阶段内进度百分比
        enriched_stages: list[dict[str, Any]] = []
        for idx, ev in enumerate(detected, start=1):
            st_copy = dict(ev)
            st_copy["stage_no"] = idx
            st_copy["start_md_cn"] = _fmt_md_cn(ev["start_time"][:10])
            st_copy["end_md_cn"] = _fmt_md_cn(ev["end_time"][:10])
            st_copy["date_span_cn"] = _fmt_span_cn(ev["start_time"][:10], ev["end_time"][:10])

            s_dt = _parse_local_dt(ev["start_time"])
            e_dt = _parse_local_dt(ev["end_time"])
            if ev.get("is_ongoing") and s_dt and e_dt:
                total_sec = max(3600.0, (e_dt - s_dt).total_seconds() + 10800.0)
                elapsed_sec = max(0.0, (now_cst - s_dt).total_seconds())
                st_copy["stage_progress_pct"] = max(8, min(96, int(round((elapsed_sec / total_sec) * 100.0))))
                st_copy["elapsed_hours"] = int(round(elapsed_sec / 3600.0))
            else:
                lead_d = float(ev.get("lead_days") or 0.0)
                st_copy["stage_progress_pct"] = max(8, min(90, int(round(max(0.0, (15.0 - min(15.0, lead_d)) / 15.0) * 100.0))))
                st_copy["elapsed_hours"] = 0
            enriched_stages.append(st_copy)

        # 选出焦点阶段：优先正在进行中，否则最早到来的高影响阶段（按时间第一阶段）
        focal = next((s for s in enriched_stages if s.get("is_ongoing")), enriched_stages[0])
        any_ongoing = any(s.get("is_ongoing") for s in enriched_stages)

        # 计算全 15 天聚合汇总指标与时间轴分段
        win_start_dt = now_cst
        win_end_dt = now_cst + timedelta(days=15)
        timeline_segments, stage_markers = _build_15day_timeline_segments(enriched_stages, now_cst, horizon_days=15.0)

        snow_stages = [s for s in enriched_stages if s["kind"] == "snow"]
        rain_stages = [s for s in enriched_stages if s["kind"] == "rain"]
        total_snow_cm = round(sum(float(s["primary_metric"]) for s in snow_stages), 1)
        max_depth_cm = round(max((float(s["max_depth_cm"]) for s in enriched_stages), default=0.0), 1)
        gfs_max_depth = round(max((float(s["gfs_max_depth_cm"]) for s in enriched_stages), default=0.0), 1)
        ec_depths = [float(s["ec_max_depth_cm"]) for s in enriched_stages if s.get("ec_max_depth_cm") is not None]
        ec_max_depth = round(max(ec_depths), 1) if ec_depths else None
        total_rain_mm = round(sum(float(s["primary_metric"]) for s in rain_stages), 1)
        min_temp = round(min(float(s["min_temp"]) for s in enriched_stages), 1)
        max_gust = round(max(float(s["max_gust"]) for s in enriched_stages), 1)

        lvl_rank = {"critical": 3, "timeSensitive": 2, "active": 1}
        highest_level = max((s.get("level", "active") for s in enriched_stages), key=lambda x: lvl_rank.get(x, 0))
        chain_summary = " → ".join(
            f"{s['start_md_cn']}{KIND_META.get(s['kind'], KIND_META['snow'])['icon']}{s['severity_label']}"
            + (f"({s['grade_label']})" if s.get("grade_label") else "")
            for s in enriched_stages
        )

        overall = {
            "stage_count": len(enriched_stages),
            "chain_summary": chain_summary,
            "has_snow": len(snow_stages) > 0,
            "has_rain": len(rain_stages) > 0,
            "total_snow_cm": total_snow_cm,
            "max_depth_cm": max_depth_cm,
            "gfs_max_depth_cm": gfs_max_depth,
            "ec_max_depth_cm": ec_max_depth,
            "depth_impact": _snow_depth_impact(max_depth_cm) if max_depth_cm >= 0.5 else "",
            "total_rain_mm": total_rain_mm,
            "min_temp": min_temp,
            "max_gust": max_gust,
            "highest_level": highest_level,
            "primary_kind": focal["kind"],
            "window_start_cn": f"{win_start_dt.month}月{win_start_dt.day}日",
            "window_end_cn": f"{win_end_dt.month}月{win_end_dt.day}日",
            "today_cn": f"{now_cst.month}月{now_cst.day}日",
            "timeline_segments": timeline_segments,
            "stage_markers": stage_markers,
        }

        # 4. 创建或原地更新单城追踪状态机（附带精简 15 天 3h 图表序列供高清组合图渲染）
        future_chart_slots = [
            {
                "time": s["time"],
                "snow_cm": s["snow_cm"],
                "depth_cm": s["depth_cm"],
                "gfs_depth_cm": s["gfs_depth_cm"],
                "ec_depth_cm": s["ec_depth_cm"],
                "precip_mm": s["precip_mm"],
                "temp_avg": s["temp_avg"],
                "temp_min": s["temp_min"],
                "temp_max": s["temp_max"],
                "gust_max": s["gust_max"],
            }
            for s in slots
            if s["time"] >= (now_cst - timedelta(hours=3)).strftime("%Y-%m-%dT%H:00")
        ][:124]

        existing = self.tracks.get(city_tid)
        cur_primary = float(focal["primary_metric"])
        cur_depth = max_depth_cm

        if existing is None or existing.get("status") in ("ended", "cancelled"):
            init_note = (
                f"捕获 {len(enriched_stages)} 阶段：{chain_summary}"
                + (f"（最深积雪预计 {max_depth_cm:.1f}cm）" if max_depth_cm >= 0.5 else "")
            )
            tr = {
                "track_id": city_tid,
                "city_name": city_name,
                "lat": float(city["lat"]),
                "lon": float(city["lon"]),
                "kind": focal["kind"],
                "status": "ongoing" if any_ongoing else "watching",
                "created_at": now_cst.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
                "updated_at": now_cst.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
                "start_time": enriched_stages[0]["start_time"],
                "end_time": enriched_stages[-1]["end_time"],
                "miss_count": 0,
                "notified_48h": float(focal.get("lead_days") or 99.0) <= 2.0,
                "history_primary": [cur_primary],
                "history_depth": [cur_depth] if overall["has_snow"] else [],
                "delta_primary": "首次捕捉",
                "delta_depth": f"最深{cur_depth:.1f}cm" if overall["has_snow"] else "",
                "timeline": [{
                    "time": now_hm,
                    "title": f"开启15天追踪（{len(enriched_stages)}阶段）",
                    "text": init_note,
                    "tone": focal["tone"],
                }],
                "stages": enriched_stages,
                "focal_event": focal,
                "latest_event": focal,
                "overall": overall,
                "slots_chart": future_chart_slots,
            }
            self.tracks[city_tid] = tr
            actions_out.append({
                "action": "upsert",
                "track": tr,
                "notify": True,
                "notify_reason": "首次捕捉未来15天恶劣天气进程",
            })
        else:
            tr = existing
            prev_focal = tr.get("focal_event") or tr.get("latest_event") or {}
            prev_overall = tr.get("overall") or {}
            prev_val = float(prev_focal.get("primary_metric") or 0.0)
            prev_dep = float(prev_overall.get("max_depth_cm") or prev_focal.get("max_depth_cm") or 0.0)
            prev_chain = str(prev_overall.get("chain_summary") or "")

            diff_val = round(cur_primary - prev_val, 1)
            diff_dep = round(cur_depth - prev_dep, 1)

            tr["miss_count"] = 0
            tr["kind"] = focal["kind"]
            tr["updated_at"] = now_cst.strftime("%Y-%m-%dT%H:%M:%S+08:00")
            tr["start_time"] = enriched_stages[0]["start_time"]
            tr["end_time"] = enriched_stages[-1]["end_time"]
            tr["status"] = "ongoing" if any_ongoing else "watching"

            hist_p = (tr.get("history_primary") or [])[-23:]
            hist_p.append(cur_primary)
            tr["history_primary"] = hist_p
            if overall["has_snow"]:
                hist_d = (tr.get("history_depth") or [])[-23:]
                hist_d.append(cur_depth)
                tr["history_depth"] = hist_d

            tr["delta_primary"] = f"{diff_val:+.1f}{focal['primary_unit']}" if abs(diff_val) >= 0.1 else "基本稳定"
            if overall["has_snow"]:
                tr["delta_depth"] = f"{diff_dep:+.1f}cm" if abs(diff_dep) >= 0.2 else f"稳于{cur_depth:.1f}cm"

            big_surge = prev_val > 0 and ((cur_primary - prev_val) / prev_val >= 0.35 or (overall["has_snow"] and diff_dep >= 3.0))
            stage_changed = prev_chain and prev_chain != chain_summary
            noticeable = abs(diff_val) >= max(0.8, prev_val * 0.15) or abs(diff_dep) >= 1.5 or stage_changed
            entering_48h = float(focal.get("lead_days") or 99.0) <= 2.0 and not tr.get("notified_48h")
            if entering_48h:
                tr["notified_48h"] = True

            tl = tr.get("timeline") or []
            if noticeable or entering_48h or any_ongoing:
                if entering_48h:
                    trend_word = "进入 48h 临近预警"
                elif stage_changed:
                    trend_word = f"进程演变为 {len(enriched_stages)} 阶段"
                elif diff_val > 0.3 or diff_dep > 0.5:
                    trend_word = "预报调强 ↑"
                elif diff_val < -0.3 or diff_dep < -0.5:
                    trend_word = "预报调弱 ↓"
                else:
                    trend_word = "临近确认"
                tl_text = (
                    f"{chain_summary}；焦点 {prev_val:.1f}→{cur_primary:.1f}{focal['primary_unit']}"
                    + (f"，最深积雪 {prev_dep:.1f}→{cur_depth:.1f}cm" if overall["has_snow"] else "")
                )
                tl.insert(0, {
                    "time": now_hm,
                    "title": trend_word,
                    "text": tl_text[:300],
                    "tone": "danger" if big_surge else focal["tone"],
                })
                tr["timeline"] = tl[:25]

            tr["stages"] = enriched_stages
            tr["focal_event"] = focal
            tr["latest_event"] = focal
            tr["overall"] = overall
            tr["slots_chart"] = future_chart_slots

            should_notify = bool(big_surge or entering_48h)
            actions_out.append({
                "action": "upsert",
                "track": tr,
                "notify": should_notify,
                "notify_reason": "预报显著调强/进入48h临近" if should_notify else "例行静默刷新",
            })

        self._save_tracks()
        return [self.tracks[city_tid]], actions_out

    def get_active_tracks(self, city_name: str | None = None) -> list[dict[str, Any]]:
        out = [
            tr for tr in self.tracks.values()
            if tr.get("status") not in ("ended", "cancelled")
            and (not city_name or tr.get("city_name") == city_name)
        ]
        out.sort(key=lambda x: x.get("start_time", ""))
        return out
