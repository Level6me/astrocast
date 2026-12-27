from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from .astro_engine import (
    AstroEngine,
    AuroraEngine,
    build_astro_html_block,
    build_aurora_html_block,
)
from .config import DATA_DIR
from .glow_engine import GlowEngine, build_glow_html_block
from .map_snapshot import render_region_snapshot
from .quake_engine import QuakeEngine, build_quake_html_block
from .scenic_engine import ScenicEngine, build_scenic_html_block, evaluate_local_city_scenic
from .space_events_engine import (
    SolarFlareEngine,
    StationPassEngine,
    TyphoonEngine,
    build_station_pass_html_block,
    build_typhoon_html_block,
    get_upcoming_celestial_events,
)
from .storm_tracker import (
    KIND_META,
    StormTracker,
    build_city_progression_html_block,
    build_city_progression_markdown,
    short_consensus_tag,
)
from .weather_standards import (
    beaufort_wind_grade,
    grade_cold_wave,
    grade_high_temp,
    grade_rain_24h,
    grade_snow_24h,
)

logger = logging.getLogger("gfs.poster")
POSTER_CFG_PATH = DATA_DIR / "poster_config.json"
POSTER_STATE_PATH = DATA_DIR / "poster_state.json"

CST = timezone(timedelta(hours=8))

DEFAULT_POSTER_CONFIG: dict[str, Any] = {
    "enabled": False,
    "server_url": "",
    "push_key": "",
    "channel": "weather",
    "subchannel_mode": "by_type",
    "gfs_public_url": "",
    # 五大展示形态开关（默认全开，满足“我全都要”）
    "enable_live_card": True,
    "enable_widget_progress": True,
    "enable_daily_brief": True,
    "enable_alerts": True,
    "enable_gfs_bulletin": True,
    "enable_storm_tracker": True,
    "enable_glow": True,
    "enable_astro": True,
    "enable_aurora": True,
    "enable_scenic": True,
    "enable_station_pass": True,
    "enable_typhoon": True,
    "enable_quake": True,
    # 定时策略
    "live_card_interval_min": 30,
    "storm_interval_hours": 3,
    "morning_time": "07:30",
    "evening_time": "20:00",
    # 自动突变天气告警阈值
    "alert_snow_mm": 2.0,
    "alert_rain_mm": 15.0,
    "alert_temp_drop_c": 8.0,
    "alert_wind_ms": 12.0,
    "alert_aqi": 150,
    "alert_cape": 1500.0,
    "alert_dust": 150.0,
    # 未来 15 天重大恶劣天气过程跟踪阈值
    "storm_snow_cm": 3.0,
    "storm_rain_mm": 35.0,
    "storm_cold_drop_c": 10.0,
    "storm_wind_ms": 14.0,
    # 晚霞 / 朝霞出片提醒阈值（0~100）
    "glow_threshold": 70,
    # 天文观星评分阈值（0~100）与地磁暴极光 Kp 阈值（默认 6.0 即 G2 中等地磁暴）
    "astro_threshold": 75,
    "aurora_kp_threshold": 6.0,
    # 全国自然奇观（云海 / 日照金山 / 雾凇 / 赏雪）触发阈值（0~100）与空间站过境最小仰角
    "scenic_threshold": 70,
    "station_min_elev": 35,
    # 新增模块专属定时与距离参数
    "glow_lead_min": 90,
    "astro_eval_time": "19:30",
    "scenic_eval_time": "20:15",
    "typhoon_alert_km": 1500,
    # 地震速报与港澳台实时活动阈值
    "quake_china_mag": 4.5,
    "quake_local_km": 500,
    "quake_local_mag": 3.0,
    "quake_global_mag": 6.5,
    # 全局推送时间段控制（支持跨午夜，如 07:00~22:30；window_action: mute 降级静默 | skip 跳过自动推送）
    "global_push_window_enabled": False,
    "global_push_start": "07:00",
    "global_push_end": "22:30",
    "global_window_action": "mute",
    "global_window_allow_critical": True,
    # 每模块独立详细设置（level: auto|passive|active|timeSensitive|critical；silent_refresh；window_mode: inherit|custom|always）
    "module_settings": {
        "live": {"level": "auto", "silent_refresh": True, "window_mode": "inherit", "window_start": "07:00", "window_end": "22:30"},
        "brief": {"level": "auto", "silent_refresh": False, "window_mode": "inherit", "window_start": "07:00", "window_end": "22:30"},
        "gfs": {"level": "auto", "silent_refresh": True, "window_mode": "inherit", "window_start": "07:00", "window_end": "22:30"},
        "alert": {"level": "auto", "silent_refresh": True, "window_mode": "inherit", "window_start": "07:00", "window_end": "22:30"},
        "storm": {"level": "auto", "silent_refresh": True, "window_mode": "inherit", "window_start": "07:00", "window_end": "22:30"},
        "typhoon": {"level": "auto", "silent_refresh": True, "window_mode": "inherit", "window_start": "07:00", "window_end": "22:30"},
        "glow": {"level": "auto", "silent_refresh": True, "window_mode": "inherit", "window_start": "06:00", "window_end": "21:30"},
        "astro": {"level": "auto", "silent_refresh": True, "window_mode": "inherit", "window_start": "18:00", "window_end": "05:00"},
        "station": {"level": "auto", "silent_refresh": True, "window_mode": "inherit", "window_start": "17:00", "window_end": "07:00"},
        "aurora": {"level": "auto", "silent_refresh": True, "window_mode": "inherit", "window_start": "18:00", "window_end": "06:00"},
        "scenic": {"level": "auto", "silent_refresh": True, "window_mode": "inherit", "window_start": "05:00", "window_end": "21:30"},
        "quake": {"level": "auto", "silent_refresh": True, "window_mode": "always", "window_start": "00:00", "window_end": "23:59"},
    },
}


def mask_key(key: str) -> str:
    k = (key or "").strip()
    if not k:
        return ""
    if len(k) <= 10:
        return k[:2] + "***" + k[-2:]
    return k[:7] + "***" + k[-4:]


def _slug(text: str) -> str:
    h = hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]
    ascii_part = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:24]
    return f"{ascii_part}-{h}" if ascii_part else h


def _wind_dir_cn(deg: float | None) -> str:
    if deg is None:
        return "--"
    dirs = ["北", "东北", "东", "东南", "南", "西南", "西", "西北"]
    return dirs[round((float(deg) % 360.0) / 45.0) % 8]


def _temp_tone(temp: float | None) -> str:
    if temp is None:
        return "accent"
    if temp <= 0:
        return "indigo"
    if temp <= 10:
        return "teal"
    if temp <= 26:
        return "success"
    if temp <= 33:
        return "warning"
    return "danger"


def _build_7day_html_block(daily: list[dict[str, Any]], city_name: str) -> dict[str, Any]:
    """
    生成 100% 符合 Poster html_whitelist (mode=inline) 规范的 Apple Weather 风格 7 天温差渐变条卡片。
    Web PWA 与 iOS WKWebView 均原生兼容且自适应深浅色。
    """
    days = daily[:7]
    if not days:
        return {"type": "html", "mode": "inline", "html": "<p>暂无 7 天趋势数据</p>"}

    mins = [float(d.get("temp_min") or 0.0) for d in days]
    maxs = [float(d.get("temp_max") or 0.0) for d in days]
    g_min, g_max = min(mins), max(maxs)
    span = max(1.0, g_max - g_min)
    weekdays = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"]

    rows: list[str] = []
    for idx, d in enumerate(days):
        date_str = str(d.get("date") or "")
        if idx == 0:
            day_lbl = "今天"
        elif idx == 1:
            day_lbl = "明天"
        else:
            try:
                dt = datetime.strptime(date_str, "%Y-%m-%d")
                day_lbl = f"{date_str[5:]} {weekdays[(dt.weekday() + 1) % 7]}"
            except Exception:
                day_lbl = date_str[5:]

        t_min = float(d.get("temp_min") or 0.0)
        t_max = float(d.get("temp_max") or 0.0)
        left_pct = max(0.0, min(88.0, ((t_min - g_min) / span) * 100.0))
        width_pct = max(12.0, min(100.0 - left_pct, ((t_max - t_min) / span) * 100.0))

        w_txt = html.escape(str(d.get("weather_text") or "--"))
        snow_cm = float(d.get("snowfall_sum") or 0.0)
        prob = d.get("precip_prob_max")
        if snow_cm >= 0.1:
            badge = f"<span style='color:#af52de;font-weight:700;font-size:11px'>❄{snow_cm:.1f}cm</span>"
        elif prob is not None and float(prob) >= 20:
            badge = f"<span style='color:#007aff;font-weight:700;font-size:11px'>{int(round(float(prob)))}%</span>"
        else:
            badge = "<span style='color:#8e8e93;font-size:11px'>--</span>"

        border_style = "border-bottom:1px solid rgba(120,120,128,0.14);" if idx < len(days) - 1 else ""
        rows.append(
            f"<div style='display:flex;align-items:center;gap:8px;padding:7px 2px;{border_style}font-size:12px'>"
            f"<span style='width:68px;font-weight:700;flex-shrink:0'>{html.escape(day_lbl)}</span>"
            f"<span style='width:66px;color:#8e8e93;flex-shrink:0'>{w_txt}</span>"
            f"<span style='width:46px;text-align:center;flex-shrink:0'>{badge}</span>"
            f"<span style='width:30px;text-align:right;color:#8e8e93;font-family:monospace;flex-shrink:0'>{round(t_min)}°</span>"
            f"<div style='flex:1;height:6px;background:rgba(120,120,128,0.18);border-radius:99px;display:flex;align-items:center'>"
            f"<div style='margin-left:{left_pct:.1f}%;width:{width_pct:.1f}%;height:6px;border-radius:99px;background-image:linear-gradient(90deg,#30b0c7,#ff9500,#ff3b30)'></div>"
            f"</div>"
            f"<span style='width:30px;text-align:right;font-weight:700;font-family:monospace;flex-shrink:0'>{round(t_max)}°</span>"
            f"</div>"
        )

    safe_city = html.escape(city_name)
    html_body = (
        f"<section style='border:1px solid rgba(120,120,128,0.18);border-radius:14px;padding:12px 14px'>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:6px'>"
        f"<strong style='font-size:13px'>{safe_city} · 未来 7 天温差趋势</strong>"
        f"<span style='font-size:11px;color:#8e8e93;font-family:monospace'>{round(g_min)}° ~ {round(g_max)}°C</span>"
        f"</div>"
        f"{''.join(rows)}"
        f"</section>"
    )
    return {"type": "html", "mode": "inline", "html": html_body}


def _compute_progress_block(wx: dict[str, Any], city_name: str) -> dict[str, Any]:
    """
    构建可直达 iOS 桌面 Widget 与灵动岛（Live Activity）的 progress 块：
    - 若未来 24h 存在雨雪过程：实时追踪本轮降水/降雪进度与预计结束时刻；
    - 否则展示今日日照/白天时段进度与当前体感状态。
    """
    hourly = (wx.get("hourly") or [])[:24]
    cur = wx.get("current") or {}
    today = (wx.get("daily") or [{}])[0]

    wet_indices = [
        i for i, h in enumerate(hourly)
        if float(h.get("snowfall") or 0.0) >= 0.05 or float(h.get("precip") or 0.0) >= 0.2
    ]
    if wet_indices:
        has_snow_wet = any(float(hourly[i].get("snowfall") or 0.0) >= 0.05 for i in wet_indices)
        has_sleet_wet = any(str(hourly[i].get("weather_text") or "") == "雨夹雪" for i in wet_indices)
        has_rain_wet = any(
            float(hourly[i].get("precip") or 0.0) >= 0.2 and float(hourly[i].get("snowfall") or 0.0) < 0.05
            for i in wet_indices
        )
        if has_sleet_wet or (has_snow_wet and has_rain_wet):
            kind_lbl = "雨雪"
        elif has_snow_wet:
            kind_lbl = "降雪"
        else:
            kind_lbl = "降雨"
        is_snow = has_snow_wet
        first_i, last_i = wet_indices[0], wet_indices[-1]
        end_hm = str(hourly[last_i].get("time") or "")[11:16] or "--:--"
        total_span = max(1, last_i - first_i + 1)
        if first_i == 0:
            pct = max(10, min(95, int(round((1.0 / total_span) * 100))))
            status = f"{kind_lbl}进行中 · 约 {end_hm} 停"
        else:
            start_hm = str(hourly[first_i].get("time") or "")[11:16] or "--:--"
            pct = max(5, int(round(((24 - first_i) / 24.0) * 60)))
            status = f"预计 {start_hm} 开始{kind_lbl}"
        return {
            "type": "progress",
            "label": f"{city_name} · 本轮{kind_lbl}过程",
            "percent": pct,
            "status": status[:48],
            "tone": "purple" if is_snow else "accent",
        }

    # 无雨雪时展示今日白天日照进度
    now_local = datetime.now(CST)
    sr = str(today.get("sunrise") or "")[11:16]
    ss = str(today.get("sunset") or "")[11:16]
    pct = int(round((now_local.hour * 60 + now_local.minute) / 14.4))
    if len(sr) == 5 and len(ss) == 5:
        try:
            sr_m = int(sr[:2]) * 60 + int(sr[3:])
            ss_m = int(ss[:2]) * 60 + int(ss[3:])
            cur_m = now_local.hour * 60 + now_local.minute
            if cur_m <= sr_m:
                pct = 0
                st = f"日出 {sr} · {cur.get('weather_text', '')}"
            elif cur_m >= ss_m:
                pct = 100
                st = f"已日落 {ss} · {cur.get('weather_text', '')}"
            else:
                pct = max(1, min(99, int(round((cur_m - sr_m) / max(1, ss_m - sr_m) * 100))))
                st = f"日落 {ss} · {cur.get('weather_text', '')}"
            return {
                "type": "progress",
                "label": f"{city_name} · 今日日照进度",
                "percent": pct,
                "status": st[:48],
                "tone": "warning" if 1 <= pct <= 99 else "indigo",
            }
        except Exception:
            pass

    return {
        "type": "progress",
        "label": f"{city_name} · 今日气象周期",
        "percent": max(0, min(100, pct)),
        "status": f"{cur.get('weather_text', '--')} · 体感 {cur.get('apparent_temp', '--')}°C"[:48],
        "tone": "accent",
    }


def _build_key_timeline(wx: dict[str, Any]) -> list[dict[str, Any]]:
    """从未来 24-48 小时逐时预报提炼整洁的关键天气演变时间线（最多 8 个核心节点）。"""
    hourly = (wx.get("hourly") or [])[:36]
    items: list[dict[str, Any]] = []
    if not hourly:
        return items

    # 固定关键时段（+0h, +3h, +6h, +12h, +18h, +24h）+ 首次雨雪/大风拐点
    pick_indices = [0, 3, 6, 12, 18, 24]
    for i, h in enumerate(hourly):
        if float(h.get("snowfall") or 0.0) >= 0.1 or float(h.get("precip") or 0.0) >= 1.0:
            if i not in pick_indices:
                pick_indices.append(i)
            break
    for i, h in enumerate(hourly):
        if float(h.get("wind_gusts") or 0.0) >= 12.0:
            if i not in pick_indices:
                pick_indices.append(i)
            break

    pick_indices = sorted(set(i for i in pick_indices if i < len(hourly)))[:8]
    for idx in pick_indices:
        h = hourly[idx]
        t_raw = str(h.get("time") or "")
        t_lbl = f"{t_raw[5:10]} {t_raw[11:16]}" if len(t_raw) >= 16 else t_raw
        temp = h.get("temp")
        app_t = h.get("apparent_temp")
        w_txt = h.get("weather_text") or "--"
        wind = h.get("wind_speed")
        gust = h.get("wind_gusts")
        precip = float(h.get("precip") or 0.0)
        snow = float(h.get("snowfall") or 0.0)
        prob = h.get("precip_prob")

        parts = [f"气温 {temp}°C（体感 {app_t}°C）"]
        if snow >= 0.05:
            parts.append(f"降雪 {snow:.1f} cm")
        elif precip >= 0.1:
            parts.append(f"降水 {precip:.1f} mm（概率 {prob}%）")
        elif prob is not None and float(prob) >= 25:
            parts.append(f"降水概率 {int(round(float(prob)))}%")
        parts.append(f"风速 {wind} m/s（阵风 {gust}）")

        tone = "purple" if snow >= 0.05 else ("accent" if precip >= 0.5 else ("warning" if float(gust or 0) >= 12 else "neutral"))
        items.append({
            "time": t_lbl,
            "title": f"{w_txt} · {temp}°C",
            "text": " · ".join(parts),
            "tone": tone,
        })
    return items


def _build_metrics_and_history(wx: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, list[float]]]:
    """构建 Poster metrics 指标卡（8 项核心气象 KPI）+ 24h Sparkline 火花线历史数组。"""
    cur = wx.get("current") or {}
    aqi = wx.get("aqi") or {}
    today = (wx.get("daily") or [{}])[0]
    tomorrow = (wx.get("daily") or [{}, {}])[1] if len(wx.get("daily") or []) > 1 else {}
    hourly24 = (wx.get("hourly") or [])[:24]

    temp_val = cur.get("temp")
    delta_t = ""
    if today.get("temp_max") is not None and tomorrow.get("temp_max") is not None:
        diff = float(tomorrow["temp_max"]) - float(today["temp_max"])
        delta_t = f"明日{diff:+.0f}°"

    snow_depth = float(cur.get("snow_depth_cm") or 0.0)
    snow_today = float(today.get("snowfall_sum") or 0.0)
    precip_today = float(today.get("precip_sum") or 0.0)

    items = [
        {
            "key": "temp",
            "label": "实时气温",
            "value": f"{temp_val}" if temp_val is not None else "--",
            "unit": "°C",
            "delta": delta_t or f"体感 {cur.get('apparent_temp', '--')}°",
            "tone": _temp_tone(temp_val),
        },
        {
            "key": "range",
            "label": "今日温差",
            "value": f"{round(float(today['temp_min']))}~{round(float(today['temp_max']))}"
            if today.get("temp_min") is not None and today.get("temp_max") is not None else "--",
            "unit": "°C",
            "delta": str(cur.get("weather_text") or ""),
            "tone": "accent",
        },
        {
            "key": "wind",
            "label": "10m 风场",
            "value": f"{cur.get('wind_speed', '--')}",
            "unit": "m/s",
            "delta": f"{_wind_dir_cn(cur.get('wind_dir'))} · 阵{cur.get('wind_gusts', '--')}",
            "tone": "warning" if float(cur.get("wind_gusts") or 0) >= 12 else "teal",
        },
        {
            "key": "precip_snow",
            "label": "降水 / 降雪" if snow_today > 0 or snow_depth > 0 else "今日降水",
            "value": f"❄{snow_today:.1f}" if snow_today >= 0.1 else f"{precip_today:.1f}",
            "unit": "cm" if snow_today >= 0.1 else "mm",
            "delta": f"积雪 {snow_depth:.0f}cm" if snow_depth >= 0.5 else f"概率 {today.get('precip_prob_max', 0)}%",
            "tone": "purple" if (snow_today >= 0.1 or snow_depth >= 0.5) else "accent",
        },
        {
            "key": "aqi",
            "label": "空气质量",
            "value": f"{int(round(float(aqi['us_aqi'])))}" if aqi.get("us_aqi") is not None else "--",
            "unit": str(aqi.get("level") or ""),
            "delta": f"PM2.5 {aqi.get('pm2_5', '--')}",
            "tone": aqi.get("tone") if aqi.get("tone") in ("success", "accent", "warning", "danger") else "neutral",
        },
        {
            "key": "pressure",
            "label": "海平面气压",
            "value": f"{cur.get('pressure_msl', '--')}",
            "unit": "hPa",
            "delta": f"湿度 {cur.get('humidity', '--')}%",
            "tone": "indigo",
        },
    ]

    # 顶层 history：Web 端画 24 点 SVG 火花线，iOS 端画 Swift Charts
    history: dict[str, list[float]] = {}
    temps_24 = [round(float(h["temp"]), 1) for h in hourly24 if h.get("temp") is not None]
    winds_24 = [round(float(h["wind_speed"]), 1) for h in hourly24 if h.get("wind_speed") is not None]
    press_24 = [round(float(h["pressure"]), 1) for h in hourly24 if h.get("pressure") is not None]
    if len(temps_24) >= 2:
        history["temp"] = temps_24
    if len(winds_24) >= 2:
        history["wind"] = winds_24
    if len(press_24) >= 2:
        history["pressure"] = press_24

    return items, history


def _build_markdown_forecast_table(wx: dict[str, Any], city_name: str) -> str:
    """构建整洁的 GFM 7 天天气明细与穿衣出行建议表。"""
    daily = (wx.get("daily") or [])[:7]
    cur = wx.get("current") or {}
    aqi = wx.get("aqi") or {}
    lines = [
        f"### {city_name} · 未来 7 天明细与出行提示",
        "",
        "| 日期 | 天气 | 气温 | 降雨 / 降雪 | 最大风速 | UV |",
        "| :--- | :--- | :---: | :---: | :---: | :---: |",
    ]
    for d in daily:
        ds = str(d.get("date") or "")[5:]
        wt = d.get("weather_text") or "--"
        t_rng = f"{round(float(d['temp_min']))}°~{round(float(d['temp_max']))}°" if d.get("temp_min") is not None else "--"
        sn = float(d.get("snowfall_sum") or 0.0)
        pr = float(d.get("precip_sum") or 0.0)
        ps = f"❄{sn:.1f}cm" if sn >= 0.1 else (f"{pr:.1f}mm" if pr >= 0.1 else "0")
        ws = f"{d.get('wind_max', '--')}m/s"
        uv = f"{d.get('uv_max', '--')}"
        lines.append(f"| {ds} | {wt} | {t_rng} | {ps} | {ws} | {uv} |")

    # 简洁生活建议（零废话）
    tips: list[str] = []
    t_now = float(cur.get("temp") or 15.0)
    if t_now <= 0:
        tips.append("气温冰点以下注意防寒防滑")
    elif t_now <= 10:
        tips.append("气温偏低建议加外套")
    elif t_now >= 35:
        tips.append("高温天气注意防暑补水")
    if float(cur.get("snow_depth_cm") or 0) >= 0.5 or any(float(d.get("snowfall_sum") or 0) >= 0.1 for d in daily[:2]):
        tips.append("近期有降雪注意路面结冰")
    if float(aqi.get("us_aqi") or 0) >= 150:
        tips.append("空气污染建议佩戴口罩")
    if float(cur.get("wind_gusts") or 0) >= 10.8:
        tips.append("阵风达6级以上注意防风")
    if tips:
        lines.extend(["", f"> **要点**：{' · '.join(tips)}"])
    return "\n".join(lines)


def _max_sliding_hourly(hourly: list[dict[str, Any]], key: str, window: int = 24) -> float:
    vals = [float(h.get(key) or 0.0) for h in hourly]
    if not vals:
        return 0.0
    if len(vals) <= window:
        return round(sum(vals), 1)
    cur_s = sum(vals[:window])
    best = cur_s
    for i in range(window, len(vals)):
        cur_s += vals[i] - vals[i - window]
        if cur_s > best:
            best = cur_s
    return round(best, 1)


def _extract_hazard_window(
    hourly: list[dict[str, Any]],
    matched_indices: list[int],
) -> dict[str, Any]:
    """从逐小时命中索引中提取起止时间、持续时长与 Poster 自动隐藏时间 ends_at。"""
    if not matched_indices:
        return {}
    first_i = matched_indices[0]
    last_i = matched_indices[-1]
    t_start = str(hourly[first_i].get("time") or "")
    t_end = str(hourly[last_i].get("time") or "")
    ws = t_start[11:16] if len(t_start) >= 16 else ""
    we = t_end[11:16] if len(t_end) >= 16 else ""
    ends_at = ""
    if len(t_end) >= 16:
        try:
            dt_e = datetime.strptime(t_end[:16], "%Y-%m-%dT%H:%M").replace(tzinfo=CST) + timedelta(hours=1)
            ends_at = dt_e.strftime("%Y-%m-%dT%H:%M:%S+08:00")
            we = dt_e.strftime("%H:%M")
        except Exception:
            pass
    # 计算进程进度：若已进入窗口则按经过比例估算，未开始则给临近度 20%
    if first_i == 0:
        pct = max(25, min(90, int(round(100.0 / max(1, len(matched_indices))))))
        status = f"正在影响 · 预计 {we} 趋于消散" if we else "正在影响"
    else:
        pct = max(15, min(55, int(round((1.0 - min(first_i, 18) / 20.0) * 50 + 10))))
        status = f"约 {first_i}h 后起报 · {ws}~{we}" if (ws and we) else f"约 {first_i}h 后起报"
    return {
        "window_start": ws,
        "window_end": we,
        "window": f"{ws}~{we}" if (ws and we) else "",
        "duration_h": len(matched_indices),
        "ends_at": ends_at,
        "percent": pct,
        "progress_status": status,
    }


def _detect_weather_alerts(wx: dict[str, Any], cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """根据中国气象局国家标准与用户配置阈值，检测未来 24-48 小时内的天气预警/提醒事件。"""
    alerts: list[dict[str, Any]] = []
    hourly48 = (wx.get("hourly") or [])[:48]
    hourly24 = hourly48[:24]
    daily = wx.get("daily") or []
    cur = wx.get("current") or {}
    aqi = wx.get("aqi") or {}

    # 1. 降雪检测（严格按 GB/T 28592-2012 连续 24h 最大降雪水当量定级）
    snow_48 = round(sum(float(h.get("snowfall") or 0.0) for h in hourly48), 1)
    snow_24_max = _max_sliding_hourly(hourly48, "snowfall", 24)
    if snow_48 >= float(cfg.get("alert_snow_mm", 2.0)):
        s_grade, s_lvl = grade_snow_24h(snow_24_max)
        s_head = f"降雪预警（{s_grade}）" if s_lvl in ("critical", "timeSensitive") else f"降雪提醒（{s_grade}）"
        alerts.append({
            "code": "snow",
            "title": f"{s_head} · 48h 预计 {snow_48:.1f} cm",
            "detail": f"未来 48 小时累计降雪量约 {snow_48:.1f} cm（最大连续 24h 约 {snow_24_max:.1f} cm，国标等级：{s_grade}），当前积雪 {cur.get('snow_depth_cm', 0)} cm。",
            "level": s_lvl,
            "tone": "purple",
        })

    # 2. 降雨检测（严格按 GB/T 28592-2012 24h 降雨量定级）
    rain_24 = _max_sliding_hourly(hourly24, "precip", 24)
    if rain_24 >= float(cfg.get("alert_rain_mm", 15.0)):
        r_grade, r_lvl = grade_rain_24h(rain_24)
        r_head = f"降雨预警（{r_grade}）" if r_lvl in ("critical", "timeSensitive") else f"降雨提醒（{r_grade}）"
        alerts.append({
            "code": "rain",
            "title": f"{r_head} · 24h 预计 {rain_24:.1f} mm",
            "detail": f"未来 24 小时累计降水量约 {rain_24:.1f} mm（国标等级：{r_grade}），请注意出行与防雨。",
            "level": r_lvl,
            "tone": "accent",
        })

    # 3. 降温 / 寒潮检测（严格按 GB/T 21987-2017：24h 降幅与次日最低温联合判定）
    if len(daily) >= 2 and daily[0].get("temp_max") is not None and daily[1].get("temp_max") is not None:
        drop = float(daily[0]["temp_max"]) - float(daily[1]["temp_max"])
        if drop >= float(cfg.get("alert_temp_drop_c", 8.0)):
            next_min = daily[1].get("temp_min")
            c_grade, is_cold_wave, c_lvl = grade_cold_wave(drop, next_min, window_hours=24)
            c_head = f"寒潮预警（{c_grade}）" if is_cold_wave else f"降温提醒（{c_grade}）"
            alerts.append({
                "code": "cold",
                "title": f"{c_head} · 24h 降幅 {drop:.1f}°C",
                "detail": f"明日最高温由 {daily[0]['temp_max']}°C 降至 {daily[1]['temp_max']}°C，最低 {next_min}°C（国标定级：{c_grade}）。",
                "level": c_lvl,
                "tone": "indigo",
            })

    # 4. 大风 / 阵风检测（严格按 GB/T 28591-2012 蒲福风级）
    max_gust = max((float(h.get("wind_gusts") or 0.0) for h in hourly24), default=0.0)
    if max_gust >= float(cfg.get("alert_wind_ms", 12.0)):
        bf_lvl, _, bf_label = beaufort_wind_grade(max_gust)
        if bf_lvl >= 10:
            w_head, w_lvl = f"大风预警（{bf_label}）", "critical"
        elif bf_lvl >= 8:
            w_head, w_lvl = f"大风预警（{bf_label}）", "timeSensitive"
        else:
            w_head, w_lvl = f"阵风提醒（{bf_label}）", "active"
        alerts.append({
            "code": "wind",
            "title": f"{w_head} · 24h 阵风 {max_gust:.1f} m/s",
            "detail": f"未来 24 小时最大阵风预计达 {max_gust:.1f} m/s（{bf_label}），请注意高空防风。",
            "level": w_lvl,
            "tone": "warning",
        })

    # 5. 其他特殊天气状态检测：冻雨 / 强对流冰雹(含CAPE+0°C冻层) / 浓雾与辐射雾(含能见度与起消窗) / 高温
    h24_texts = [str(h.get("weather_text") or "") for h in hourly24]
    if "冻雨" in h24_texts:
        fr_idxs = [i for i, t in enumerate(h24_texts) if t == "冻雨"]
        fr_win = _extract_hazard_window(hourly24, fr_idxs)
        alerts.append({
            "code": "freezing_rain",
            "title": "冻雨预警 · 谨防道路与电力覆冰",
            "detail": (
                f"未来 24 小时存在冻雨过程"
                f"{('（预计时段 ' + fr_win['window'] + '）') if fr_win.get('window') else ''}，"
                f"路面与电线极易结冰，请特别注意交通安全。"
            ),
            "level": "critical",
            "tone": "danger",
            **fr_win,
        })

    # 5b. 强对流 / 冰雹检测（文本冰雹码 + CAPE 对流有效位能 + 0°C 冻层高度联合诊断）
    hail_idxs = [i for i, t in enumerate(h24_texts) if "冰雹" in t]
    cape_th = float(cfg.get("alert_cape", 1500.0))
    cape_vals = [(i, float(h.get("cape") or 0.0), h.get("freezing_level_height")) for i, h in enumerate(hourly24)]
    cape_idxs = [i for i, cv, _ in cape_vals if cv >= cape_th]
    max_cape_i, max_cape, max_cape_flh = max(cape_vals, key=lambda x: x[1], default=(0, 0.0, None))
    hail_hit = next((t for t in h24_texts if "冰雹" in t), None)
    if hail_hit or cape_idxs:
        conv_idxs = sorted(set(hail_idxs + cape_idxs))
        conv_win = _extract_hazard_window(hourly24, conv_idxs)
        flh_note = ""
        hail_favorable = False
        if max_cape_flh is not None:
            try:
                flh_m = float(max_cape_flh)
                hail_favorable = 2200.0 <= flh_m <= 4500.0
                flh_note = f"，0°C 冻层约 {int(round(flh_m))}m" + ("（利于冰雹维持）" if hail_favorable else "")
            except (TypeError, ValueError):
                flh_note = ""
        if hail_hit:
            c_title = f"强对流预警（{hail_hit}）" + (f" · CAPE {int(round(max_cape))}" if max_cape >= 800 else "")
            c_lvl = "critical" if max_cape >= 2500 else "timeSensitive"
            c_detail = (
                f"未来 24 小时预计出现{hail_hit}等强对流天气"
                f"{('（时段 ' + conv_win['window'] + '）') if conv_win.get('window') else ''}"
                f"{(f'，峰值 CAPE {int(round(max_cape))} J/kg' if max_cape >= 500 else '')}{flh_note}，请注意躲避雷电与冰雹。"
            )
        else:
            is_severe = max_cape >= 2500.0 or (max_cape >= cape_th and hail_favorable)
            c_lbl = "强对流 / 冰雹高风险" if is_severe else "局地强对流风险"
            c_title = f"强对流预警（{c_lbl}） · CAPE {int(round(max_cape))} J/kg"
            c_lvl = "timeSensitive" if is_severe else "active"
            c_detail = (
                f"未来 24 小时对流能量显著抬升（峰值 CAPE {int(round(max_cape))} J/kg{flh_note}）"
                f"{('，高风险时段 ' + conv_win['window']) if conv_win.get('window') else ''}，"
                f"易触发短时强降水、雷暴大风或局地冰雹。"
            )
        alerts.append({
            "code": "hail",
            "title": c_title,
            "detail": c_detail,
            "level": c_lvl,
            "tone": "danger" if c_lvl in ("critical", "timeSensitive") else "warning",
            **conv_win,
        })

    # 5c. 大雾 / 浓雾 / 辐射雾物理检测（WMO 大雾分级 + 能见度 <1000m + 露点差<=1.5°C 联合识别起消窗）
    fog_rank = ["特强浓雾", "强浓冻雾", "强浓雾", "浓雾", "冻雾"]
    fog_hit = next((lbl for lbl in fog_rank if lbl in h24_texts), None)
    fog_idxs: list[int] = []
    min_vis_m: float | None = None
    rad_fog_hit = False
    for i, h in enumerate(hourly24):
        txt = h24_texts[i]
        vis_raw = h.get("visibility")
        vis_m = float(vis_raw) if vis_raw is not None else None
        if vis_m is not None and (min_vis_m is None or vis_m < min_vis_m):
            min_vis_m = vis_m
        t_v = h.get("temp")
        dp_v = h.get("dew_point")
        rh_v = h.get("humidity")
        ws_v = h.get("wind_speed")
        is_rad_fog = (
            t_v is not None
            and dp_v is not None
            and rh_v is not None
            and (float(t_v) - float(dp_v)) <= 1.5
            and float(rh_v) >= 92.0
            and (ws_v is None or float(ws_v) <= 3.0)
        )
        if txt in fog_rank or (vis_m is not None and vis_m < 1000.0) or is_rad_fog:
            fog_idxs.append(i)
            if is_rad_fog:
                rad_fog_hit = True

    if not fog_hit and min_vis_m is not None and min_vis_m < 1000.0:
        if min_vis_m < 50.0:
            fog_hit = "特强浓雾"
        elif min_vis_m < 200.0:
            fog_hit = "强浓雾"
        elif min_vis_m < 500.0:
            fog_hit = "浓雾"
        else:
            fog_hit = "大雾"
    elif not fog_hit and rad_fog_hit and len(fog_idxs) >= 2:
        fog_hit = "辐射雾高风险"

    if fog_hit:
        fog_win = _extract_hazard_window(hourly24, fog_idxs)
        fog_lvl = "timeSensitive" if fog_hit in ("特强浓雾", "强浓冻雾", "强浓雾") or (min_vis_m is not None and min_vis_m < 200.0) else "active"
        fog_head = f"大雾预警（{fog_hit}）" if fog_lvl == "timeSensitive" else f"大雾提醒（{fog_hit}）"
        vis_part = f"，最低能见度约 {int(round(min_vis_m))}m" if (min_vis_m is not None and min_vis_m < 3000.0) else ""
        win_part = f"（预计时段 {fog_win['window']}，持续 {fog_win['duration_h']}h）" if fog_win.get("window") else ""
        alerts.append({
            "code": "fog",
            "title": f"{fog_head} · 注意低能见度",
            "detail": f"未来 24 小时预计出现{fog_hit}{win_part}{vis_part}，能见度显著降低，驾车请注意减速慢行。",
            "level": fog_lvl,
            "tone": "danger" if (min_vis_m is not None and min_vis_m < 100.0) else "warning",
            **fog_win,
        })

    near_tmax_vals = [float(d["temp_max"]) for d in daily[:2] if d.get("temp_max") is not None]
    if near_tmax_vals:
        peak_t = max(near_tmax_vals)
        ht = grade_high_temp(peak_t)
        if ht is not None:
            ht_grade, ht_lvl = ht
            ht_head = f"高温预警（{ht_grade}）" if ht_lvl in ("critical", "timeSensitive") else f"高温提醒（{ht_grade}）"
            alerts.append({
                "code": "heat",
                "title": f"{ht_head} · 最高 {peak_t:.1f}°C",
                "detail": f"今明最高气温预计达 {peak_t:.1f}°C（国标等级：{ht_grade}），请注意防暑降温。",
                "level": ht_lvl,
                "tone": "danger" if ht_lvl == "critical" else "warning",
            })

    # 6. 空气污染检测（对齐 6 级空气质量等级）
    us_aqi = float(aqi.get("us_aqi") or 0.0)
    if us_aqi >= float(cfg.get("alert_aqi", 150)):
        aqi_lbl = str(aqi.get("level") or "")
        aqi_lvl = "timeSensitive" if us_aqi > 200 else "active"
        aqi_head = "空气污染预警" if us_aqi > 200 else "空气污染提醒"
        alerts.append({
            "code": "aqi",
            "title": f"{aqi_head} · US AQI {int(round(us_aqi))} ({aqi_lbl})",
            "detail": f"当前空气质量为{aqi_lbl}，PM2.5 浓度 {aqi.get('pm2_5', '--')} μg/m³，建议减少户外剧烈运动。",
            "level": aqi_lvl,
            "tone": "danger" if us_aqi > 200 else "warning",
        })

    # 7. 沙尘 / 浮尘检测（Open-Meteo Air Quality dust 字段，单位 μg/m³）
    dust_val = float(aqi.get("dust") or 0.0)
    dust_th = float(cfg.get("alert_dust", 150.0))
    if dust_val >= dust_th:
        is_storm = dust_val >= 350.0
        d_head = "沙尘暴预警" if is_storm else "浮尘扬沙提醒"
        alerts.append({
            "code": "dust",
            "title": f"{d_head} · 沙尘浓度 {int(round(dust_val))} μg/m³",
            "detail": f"当前近地面沙尘浓度达 {dust_val:.1f} μg/m³（PM10 {aqi.get('pm10', '--')} μg/m³），出行请关闭门窗并佩戴防护口罩。",
            "level": "timeSensitive" if is_storm else "active",
            "tone": "danger" if is_storm else "warning",
        })

    # 8. 回南天 / 室内结露返潮检测（高湿 >=88% + 露点偏高 + 偏南暖湿气流持续 >=4h）
    hnt_idxs: list[int] = []
    for i, h in enumerate(hourly24):
        rh_v = h.get("humidity")
        dp_v = h.get("dew_point")
        t_v = h.get("temp")
        wd_v = h.get("wind_dir")
        if rh_v is None or dp_v is None or t_v is None:
            continue
        south_wind = (wd_v is None) or (105.0 <= float(wd_v) <= 255.0)
        if float(rh_v) >= 88.0 and float(dp_v) >= 10.0 and (float(t_v) - float(dp_v)) <= 2.2 and south_wind:
            hnt_idxs.append(i)
    if len(hnt_idxs) >= 4:
        hnt_win = _extract_hazard_window(hourly24, hnt_idxs)
        alerts.append({
            "code": "huinantian",
            "title": f"回南天返潮提醒 · 持续 {len(hnt_idxs)}h 高湿结露",
            "detail": (
                f"未来 24 小时受偏南暖湿气流影响，高湿易返潮时段 {hnt_win.get('window') or '全天'}，"
                f"建议关闭朝南门窗并开启除湿设备。"
            ),
            "level": "active",
            "tone": "teal",
            **hnt_win,
        })

    # 9. 雨后彩虹 / 丁达尔光束（耶稣光）短临检测（未来 6h 清晨/傍晚阵雨初歇 + 云隙开窗）
    rb_idxs: list[int] = []
    for i in range(1, min(7, len(hourly24))):
        prev_p = float(hourly24[i - 1].get("precip") or 0.0)
        cur_p = float(hourly24[i].get("precip") or 0.0)
        cur_c = hourly24[i].get("cloud")
        t_s = str(hourly24[i].get("time") or "")
        if len(t_s) < 13 or cur_c is None:
            continue
        try:
            hr = int(t_s[11:13])
        except ValueError:
            continue
        low_sun_hour = (6 <= hr <= 9) or (15 <= hr <= 18)
        if low_sun_hour and prev_p >= 0.3 and cur_p <= 0.4 and 22.0 <= float(cur_c) <= 78.0:
            rb_idxs.append(i)
    if rb_idxs:
        rb_win = _extract_hazard_window(hourly24, rb_idxs)
        alerts.append({
            "code": "rainbow",
            "title": "彩虹 / 耶稣光短临提示 · 阵雨初歇云隙开窗",
            "detail": (
                f"预计 {rb_win.get('window') or '短临'} 时段雨后初晴且太阳高度角适宜，"
                f"背向太阳方向极易出现彩虹或丁达尔光束。"
            ),
            "level": "active",
            "tone": "accent",
            **rb_win,
        })

    return alerts


class PosterBridge:
    """AstroCast -> Poster (poster.push.v1) 全形态多元素推送引擎与后台定时调度器。"""

    def __init__(
        self,
        weather_service: Any,
        gfs_pipeline: Any,
        subs_loader: Any,
        storm_tracker: StormTracker | None = None,
        glow_engine: GlowEngine | None = None,
        astro_engine: AstroEngine | None = None,
        aurora_engine: AuroraEngine | None = None,
        scenic_engine: ScenicEngine | None = None,
        station_engine: StationPassEngine | None = None,
        flare_engine: SolarFlareEngine | None = None,
        typhoon_engine: TyphoonEngine | None = None,
        quake_engine: QuakeEngine | None = None,
    ) -> None:
        self.weather_service = weather_service
        self.gfs_pipeline = gfs_pipeline
        self.subs_loader = subs_loader
        self.storm_tracker = storm_tracker or StormTracker()
        self.glow_engine = glow_engine or GlowEngine()
        self.astro_engine = astro_engine or AstroEngine()
        self.aurora_engine = aurora_engine or AuroraEngine()
        self.scenic_engine = scenic_engine or ScenicEngine()
        self.station_engine = station_engine or StationPassEngine()
        self.flare_engine = flare_engine or SolarFlareEngine()
        self.typhoon_engine = typhoon_engine or TyphoonEngine()
        self.quake_engine = quake_engine or QuakeEngine()
        self.config: dict[str, Any] = self._load_config()
        self.state: dict[str, Any] = self._load_state()
        self._lock = asyncio.Lock()

    def _load_config(self) -> dict[str, Any]:
        cfg = dict(DEFAULT_POSTER_CONFIG)
        cfg["module_settings"] = {
            k: dict(v) for k, v in DEFAULT_POSTER_CONFIG["module_settings"].items()
        }
        if POSTER_CFG_PATH.exists():
            try:
                saved = json.loads(POSTER_CFG_PATH.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    saved_ms = saved.get("module_settings")
                    for k, v in saved.items():
                        if k != "module_settings":
                            cfg[k] = v
                    if isinstance(saved_ms, dict):
                        for mk, mv in saved_ms.items():
                            if mk in cfg["module_settings"] and isinstance(mv, dict):
                                cfg["module_settings"][mk].update(mv)
            except Exception as exc:
                logger.warning("Failed to load poster_config.json: %s", exc)
        return cfg

    def _save_config(self) -> None:
        POSTER_CFG_PATH.write_text(json.dumps(self.config, ensure_ascii=False, indent=2), encoding="utf-8")

    def _load_state(self) -> dict[str, Any]:
        if POSTER_STATE_PATH.exists():
            try:
                data = json.loads(POSTER_STATE_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {
            "last_live_card_ts": 0.0,
            "last_storm_scan_ts": 0.0,
            "last_brief_slots": {},
            "last_gfs_run_pushed": "",
            "last_alert_keys": {},
            "logs": [],
        }

    def _save_state(self) -> None:
        self.state["logs"] = (self.state.get("logs") or [])[:20]
        POSTER_STATE_PATH.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")

    def _record_log(self, kind: str, target: str, ok: bool, detail: str) -> None:
        entry = {
            "time": datetime.now(CST).strftime("%m-%d %H:%M:%S"),
            "kind": kind,
            "target": target,
            "ok": ok,
            "detail": detail[:160],
        }
        logs = self.state.get("logs") or []
        logs.insert(0, entry)
        self.state["logs"] = logs[:20]
        self._save_state()

    def get_public_config(self) -> dict[str, Any]:
        """返回给前端的安全配置（严禁明文回传完整推送密钥）。"""
        safe = dict(self.config)
        raw_key = str(safe.pop("push_key", "") or "")
        safe["has_key"] = bool(raw_key)
        safe["push_key_masked"] = mask_key(raw_key)
        safe["logs"] = self.state.get("logs") or []
        return safe

    def update_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        for k, v in updates.items():
            if k not in DEFAULT_POSTER_CONFIG:
                continue
            if k == "push_key":
                # 若前端留空则保留原已保存密钥；若显式传入新密钥则更新
                if isinstance(v, str) and v.strip():
                    self.config["push_key"] = v.strip()
            elif k == "server_url" or k == "gfs_public_url":
                self.config[k] = str(v or "").strip().rstrip("/")
            elif k == "channel":
                slug = re.sub(r"[^a-z0-9_-]+", "", str(v or "weather").lower())[:32] or "weather"
                self.config[k] = slug
            elif k == "subchannel_mode":
                self.config[k] = "none" if str(v or "").lower() == "none" else "by_type"
            elif k == "module_settings" and isinstance(v, dict):
                cur_ms = self.config.setdefault(
                    "module_settings",
                    {mk: dict(mv) for mk, mv in DEFAULT_POSTER_CONFIG["module_settings"].items()},
                )
                valid_lvls = {"auto", "passive", "active", "timeSensitive", "critical"}
                valid_wmodes = {"inherit", "custom", "always"}
                for mk, mv in v.items():
                    if mk in DEFAULT_POSTER_CONFIG["module_settings"] and isinstance(mv, dict):
                        entry = dict(cur_ms.get(mk) or DEFAULT_POSTER_CONFIG["module_settings"][mk])
                        if "level" in mv and str(mv["level"]) in valid_lvls:
                            entry["level"] = str(mv["level"])
                        if "silent_refresh" in mv:
                            entry["silent_refresh"] = bool(mv["silent_refresh"])
                        if "window_mode" in mv and str(mv["window_mode"]) in valid_wmodes:
                            entry["window_mode"] = str(mv["window_mode"])
                        if "window_start" in mv and re.match(r"^\d{2}:\d{2}$", str(mv["window_start"] or "").strip()):
                            entry["window_start"] = str(mv["window_start"]).strip()
                        if "window_end" in mv and re.match(r"^\d{2}:\d{2}$", str(mv["window_end"] or "").strip()):
                            entry["window_end"] = str(mv["window_end"]).strip()
                        cur_ms[mk] = entry
            elif k == "global_window_action":
                self.config[k] = "skip" if str(v or "").lower() == "skip" else "mute"
            else:
                self.config[k] = v
        self._save_config()
        return self.get_public_config()

    @staticmethod
    def _hm_to_minutes(hm: str) -> int | None:
        s = str(hm or "").strip()
        if not re.match(r"^\d{2}:\d{2}$", s):
            return None
        hh, mm = int(s[:2]), int(s[3:5])
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return hh * 60 + mm
        return None

    @classmethod
    def is_in_time_window(cls, now_hm: str, start_hm: str, end_hm: str) -> bool:
        """判断 now_hm (HH:MM) 是否位于 [start_hm, end_hm] 允许区间内（原生支持跨午夜，如 20:00~05:00）。"""
        n = cls._hm_to_minutes(now_hm)
        s = cls._hm_to_minutes(start_hm)
        e = cls._hm_to_minutes(end_hm)
        if n is None or s is None or e is None or s == e:
            return True
        if s < e:
            return s <= n <= e
        # 跨午夜区间（例如 20:00 ~ 05:00）
        return n >= s or n <= e

    def _module_setting(self, module_key: str) -> dict[str, Any]:
        default_ms = DEFAULT_POSTER_CONFIG["module_settings"].get(
            module_key,
            {"level": "auto", "silent_refresh": True, "window_mode": "inherit", "window_start": "07:00", "window_end": "22:30"},
        )
        cur = (self.config.get("module_settings") or {}).get(module_key)
        if isinstance(cur, dict):
            return {**default_ms, **cur}
        return dict(default_ms)

    def _module_silent_refresh_enabled(self, module_key: str) -> bool:
        return bool(self._module_setting(module_key).get("silent_refresh", True))

    def _check_push_window(self, module_key: str, now_cst: datetime | None = None) -> tuple[bool, str]:
        """
        检查指定模块当前是否处于允许推送时间段内。
        返回 (allowed, outside_action)：
        - allowed=True：处于允许时段（或未启用限制 / 模块设为全天 always）
        - allowed=False：处于时段外，outside_action 为 'mute'（降级静默）或 'skip'（跳过自动推送）
        """
        ms = self._module_setting(module_key)
        wmode = str(ms.get("window_mode") or "inherit")
        if wmode == "always":
            return True, "allow"

        now_hm = (now_cst or datetime.now(CST)).strftime("%H:%M")
        action = "skip" if str(self.config.get("global_window_action") or "mute") == "skip" else "mute"

        if wmode == "custom":
            s_hm = str(ms.get("window_start") or "07:00")
            e_hm = str(ms.get("window_end") or "22:30")
            ok = self.is_in_time_window(now_hm, s_hm, e_hm)
            return (True, "allow") if ok else (False, action)

        # inherit：跟随全局时间段设置
        if not self.config.get("global_push_window_enabled", False):
            return True, "allow"
        g_s = str(self.config.get("global_push_start") or "07:00")
        g_e = str(self.config.get("global_push_end") or "22:30")
        ok = self.is_in_time_window(now_hm, g_s, g_e)
        return (True, "allow") if ok else (False, action)

    def _resolve_notify_level(
        self,
        module_key: str,
        auto_level: str,
        notify: bool,
        bypass_window: bool = False,
        now_cst: datetime | None = None,
    ) -> tuple[bool, str]:
        """根据模块自定义通知等级与推送时间段解析最终 (notify, level)。静默刷新恒为 (False, 'passive')。"""
        if not notify:
            return False, "passive"
        pref = str(self._module_setting(module_key).get("level") or "auto")
        if pref == "passive":
            eff_notify, eff_level = False, "passive"
        elif pref in ("active", "timeSensitive", "critical"):
            eff_notify, eff_level = True, pref
        else:
            eff_notify, eff_level = True, auto_level

        if eff_notify and not bypass_window:
            allowed, _ = self._check_push_window(module_key, now_cst=now_cst)
            if not allowed:
                allow_crit = bool(self.config.get("global_window_allow_critical", True))
                if not (eff_level == "critical" and allow_crit):
                    return False, "passive"
        return eff_notify, eff_level

    def _should_skip_scheduled_push(
        self,
        module_key: str,
        level: str = "active",
        now_cst: datetime | None = None,
    ) -> bool:
        """判断定时自动推送在时段外且策略为 'skip' 时是否应彻底跳过（critical 且开启紧急穿透时放行）。"""
        allowed, action = self._check_push_window(module_key, now_cst=now_cst)
        if allowed or action != "skip":
            return False
        if level == "critical" and bool(self.config.get("global_window_allow_critical", True)):
            return False
        return True

    def is_configured(self) -> bool:
        return bool(self.config.get("server_url") and self.config.get("push_key"))

    ROOT_CHANNEL_NAME = "全球气象"
    ROOT_CHANNEL_ICON = "🌦️"
    ROOT_CHANNEL_COLOR = "accent"

    def _resolve_channel(self, category: str) -> tuple[str, str, str, str]:
        """按方案 1 解析二级子频道路径、中文显示名、Emoji 图标与主题色。"""
        root = re.sub(r"[^a-z0-9_-]+", "", str(self.config.get("channel") or "weather").lower())[:32] or "weather"
        sub_map: dict[str, tuple[str, str, str, str]] = {
            "storm": ("storm", "恶劣天气", "❄️", "purple"),
            "live": ("live", "实时天气", "🌤️", "accent"),
            "alert": ("alert", "天气预警", "⚠️", "danger"),
            "brief": ("brief", "每日简报", "🗓️", "warning"),
            "gfs": ("gfs", "GFS 模式", "🛰️", "indigo"),
            "glow": ("glow", "朝晚霞", "🌅", "warning"),
            "astro": ("astro", "天文观星", "🌠", "indigo"),
            "aurora": ("aurora", "地磁极光", "🌌", "teal"),
            "scenic": ("scenic", "奇观景观", "🏔️", "teal"),
            "quake": ("quake", "地震速报", "🌋", "danger"),
        }
        sub_slug, cn_name, icon, color = sub_map.get(category, ("live", "实时天气", "🌤️", "accent"))
        if str(self.config.get("subchannel_mode") or "by_type") == "none":
            return root, self.ROOT_CHANNEL_NAME, self.ROOT_CHANNEL_ICON, self.ROOT_CHANNEL_COLOR
        return f"{root}/{sub_slug}", cn_name, icon, color

    def _channel_fields(self, category: str) -> dict[str, str]:
        """构造 Poster 推送载荷的频道元数据（含二级子频道及一级父频道中文名与图标）。"""
        ch, ch_name, ch_icon, ch_color = self._resolve_channel(category)
        fields: dict[str, str] = {
            "channel": ch,
            "channel_name": ch_name,
            "channel_icon": ch_icon,
            "channel_color": ch_color,
        }
        if "/" in ch:
            fields["parent_channel_name"] = self.ROOT_CHANNEL_NAME
            fields["parent_channel_icon"] = self.ROOT_CHANNEL_ICON
            fields["parent_channel_color"] = self.ROOT_CHANNEL_COLOR
        return fields

    async def _ensure_root_channel_icon(self, client: httpx.AsyncClient) -> None:
        """
        确保一级父频道（如 weather）具备中文名「全球气象」与图标 🌦️：
        1. 优先查询并调用 Poster 频道管理接口 POST /api/app/channels（保留用户既有免打扰/保留期等配置，仅补齐默认占位）；
        2. 若无频道管理写权限（如非默认推送密钥返回 403），回退至父频道静默占位卡（新版 Poster 亦会在每次子频道推送时通过 parent_channel_* 自动补齐）。
        """
        if str(self.config.get("subchannel_mode") or "by_type") == "none":
            return
        root = re.sub(r"[^a-z0-9_-]+", "", str(self.config.get("channel") or "weather").lower())[:32] or "weather"
        init_sig = f"v2|{self.config.get('server_url')}|{root}|{self.ROOT_CHANNEL_NAME}|{self.ROOT_CHANNEL_ICON}"
        if self.state.get("root_channel_icon_inited") == init_sig:
            return

        # 路径 1：直接通过 Poster 频道管理接口补齐（兼容旧版 Poster 与已有默认占位父频道）
        ch_api_url = f"{self.config['server_url']}/api/app/channels"
        try:
            existing_root: dict[str, Any] | None = None
            list_resp = await client.get(ch_api_url, headers=self._headers())
            if list_resp.status_code == 200:
                raw_data = list_resp.json()
                ch_list = (
                    raw_data.get("items") if raw_data.get("items") is not None else raw_data.get("channels")
                ) if isinstance(raw_data, dict) else raw_data
                if isinstance(ch_list, list):
                    existing_root = next(
                        (c for c in ch_list if isinstance(c, dict) and str(c.get("id") or "") == root),
                        None,
                    )

            if existing_root is not None:
                cur_name = str(existing_root.get("name") or "").strip()
                cur_icon = str(existing_root.get("icon") or "").strip()
                needs_name = cur_name in ("", root)
                needs_icon = cur_icon in ("", "📌") and not bool(existing_root.get("icon_locked"))
                if not needs_name and not needs_icon:
                    self.state["root_channel_icon_inited"] = init_sig
                    self._save_state()
                    return
                upsert_body: dict[str, Any] = {
                    "id": root,
                    "name": self.ROOT_CHANNEL_NAME if needs_name else cur_name,
                    "icon": self.ROOT_CHANNEL_ICON if needs_icon else cur_icon,
                    "color": str(existing_root.get("color") or self.ROOT_CHANNEL_COLOR),
                    "quiet_start": str(existing_root.get("quiet_start") or ""),
                    "quiet_end": str(existing_root.get("quiet_end") or ""),
                    "retention_days": int(existing_root.get("retention_days") or 0),
                    "sort_order": int(existing_root.get("sort_order") if existing_root.get("sort_order") is not None else 50),
                    "show_in_inbox": bool(existing_root.get("show_in_inbox", True)),
                    "parent_id": str(existing_root.get("parent_id") or ""),
                    "icon_locked": bool(existing_root.get("icon_locked", False)),
                }
            else:
                upsert_body = {
                    "id": root,
                    "name": self.ROOT_CHANNEL_NAME,
                    "icon": self.ROOT_CHANNEL_ICON,
                    "color": self.ROOT_CHANNEL_COLOR,
                    "icon_locked": False,
                }

            up_resp = await client.post(ch_api_url, headers=self._headers(), json=upsert_body)
            if up_resp.status_code in (200, 201):
                self.state["root_channel_icon_inited"] = init_sig
                self._save_state()
                return
            logger.debug("Root channel upsert via /api/app/channels returned HTTP %s, falling back to card init", up_resp.status_code)
        except Exception as exc:
            logger.debug("Root channel upsert via /api/app/channels skipped: %s", exc)

        # 路径 2：兜底走父频道静默占位卡（适用于非默认推送密钥或未开放 /api/app/channels 写权限场景）
        init_key = f"gfs-root-icon-{_slug(root)}"
        url = f"{self.config['server_url']}/api/v1/cards/{init_key}"
        try:
            resp = await client.put(
                url,
                headers=self._headers(),
                json={
                    "channel": root,
                    "channel_name": self.ROOT_CHANNEL_NAME,
                    "channel_icon": self.ROOT_CHANNEL_ICON,
                    "channel_color": self.ROOT_CHANNEL_COLOR,
                    "title": "全球气象频道初始化",
                    "summary": "初始化父频道图标",
                    "notify": False,
                    "pinned": False,
                    "level": "passive",
                    "ttl": 5,
                    "source": "astrocast",
                },
            )
            if resp.status_code in (200, 201):
                try:
                    await client.delete(url, headers=self._headers())
                except Exception:
                    pass
                self.state["root_channel_icon_inited"] = init_sig
                self._save_state()
            else:
                logger.warning("Root channel icon init failed: HTTP %s %s", resp.status_code, resp.text[:120])
        except Exception as exc:
            logger.warning("Root channel icon init error: %s", exc)

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        h = {
            "Authorization": f"Bearer {self.config['push_key']}",
            "User-Agent": "AstroCast/2.0",
        }
        if extra:
            h.update(extra)
        return h

    async def _upload_media(self, client: httpx.AsyncClient, png_bytes: bytes, filename: str) -> str | None:
        url = f"{self.config['server_url']}/api/v1/media"
        try:
            resp = await client.post(
                url,
                headers=self._headers(),
                files={"file": (filename, png_bytes, "image/png")},
                timeout=15.0,
            )
            if resp.status_code in (200, 201):
                data = resp.json()
                media_url = data.get("url")
                if media_url:
                    return str(media_url)
        except Exception as exc:
            logger.warning("Poster media upload failed: %s", exc)
        return None

    async def _render_and_upload_maps(
        self,
        client: httpx.AsyncClient,
        city: dict[str, Any],
        wx: dict[str, Any],
    ) -> list[dict[str, str]]:
        """生成 2 张区域 GFS 等值线图（雨雪过程图 + 2m 气温图）并上传到 Poster 媒体库。"""
        lat, lon = float(city["lat"]), float(city["lon"])
        name = city["name"]
        has_snow = any(float(d.get("snowfall_sum") or 0) >= 0.1 for d in (wx.get("daily") or [])[:4]) or float((wx.get("current") or {}).get("snow_depth_cm") or 0) >= 0.5
        primary_layer = "acc_snow" if has_snow else "acc_precip"
        primary_title = f"{name}周边 · GFS 72h 累计降雪等值线 (mm)" if has_snow else f"{name}周边 · GFS 72h 累计降水等值线 (mm)"

        gallery_items: list[dict[str, str]] = []
        for layer, caption in [
            (primary_layer, primary_title),
            ("temp", f"{name}周边 · GFS 2m 气温分布等值线 (°C)"),
        ]:
            rendered = await asyncio.to_thread(render_region_snapshot, lat, lon, layer, -1, 768, 512, name)
            if not rendered:
                continue
            png_bytes, stats = rendered
            media_url = await self._upload_media(client, png_bytes, f"gfs_{layer}_{_slug(name)}.png")
            if media_url:
                gallery_items.append({
                    "url": media_url,
                    "caption": f"{caption} · 区域极值 {stats['region_max']}",
                })
        return gallery_items

    def _build_actions(self, city: dict[str, Any], copy_text: str) -> list[dict[str, Any]]:
        actions: list[dict[str, Any]] = []
        pub_url = (self.config.get("gfs_public_url") or "").strip()
        if pub_url.startswith(("http://", "https://")):
            actions.append({
                "type": "open_url",
                "label": f"打开 {city['name']} 实时气象地图 ↗",
                "url": f"{pub_url}/#p-map",
                "tone": "accent",
            })
            actions.append({
                "type": "open_url",
                "label": "查看 7 天全时段列表",
                "url": f"{pub_url}/#p-subs",
                "tone": "neutral",
            })
        actions.append({
            "type": "copy",
            "label": "复制天气简报",
            "value": copy_text[:3800],
            "tone": "neutral",
        })
        return actions

    async def push_live_card(self, city: dict[str, Any], notify: bool = False) -> dict[str, Any]:
        """形态 1 + 2：城市常驻实时天气卡（含 Widget/灵动岛 progress + 24h 火花线 + 7天温差条 + GFS 图）。"""
        wx = await self.weather_service.get_point_weather(city["lat"], city["lon"], name=city["name"])
        cur = wx.get("current") or {}
        today = (wx.get("daily") or [{}])[0]
        metrics_items, history = _build_metrics_and_history(wx)
        progress_block = _compute_progress_block(wx, city["name"])
        html_block = _build_7day_html_block(wx.get("daily") or [], city["name"])
        timeline_items = _build_key_timeline(wx)
        md_text = _build_markdown_forecast_table(wx, city["name"])

        card_key = f"gfs-wx-{_slug(city['name'] + '-' + str(round(city['lat'], 2)))}"
        summary_str = (
            f"{cur.get('weather_text', '--')} {cur.get('temp', '--')}°C "
            f"({round(float(today['temp_min']))}°~{round(float(today['temp_max']))}°)"
            f" · 风 {cur.get('wind_speed', '--')}m/s · AQI {(wx.get('aqi') or {}).get('us_aqi', '--')}"
            if today.get("temp_min") is not None else f"{cur.get('weather_text', '--')} {cur.get('temp', '--')}°C"
        )

        async with httpx.AsyncClient(timeout=httpx.Timeout(18.0, connect=8.0)) as client:
            await self._ensure_root_channel_icon(client)
            gallery_items = await self._render_and_upload_maps(client, city, wx)
            blocks: list[dict[str, Any]] = [
                {"type": "metrics", "items": metrics_items},
            ]
            if self.config.get("enable_widget_progress", True):
                blocks.append(progress_block)
            if gallery_items:
                blocks.append({"type": "gallery", "layout": "hero", "items": gallery_items})
            blocks.append(html_block)
            if timeline_items:
                blocks.append({"type": "timeline", "items": timeline_items})
            blocks.append({"type": "markdown", "text": md_text})

            live_stale_s = max(3600, int(self.config.get("live_card_interval_min") or 30) * 60 * 3)
            eff_notify, eff_level = self._resolve_notify_level("live", "active", notify)
            payload: dict[str, Any] = {
                **self._channel_fields("live"),
                "thread": city["name"],
                "title": f"{city['name']} · 实时气象看板",
                "subtitle": f"{cur.get('weather_text', '--')} · 更新 {datetime.now(CST).strftime('%H:%M')}",
                "summary": summary_str[:260],
                "tags": ["实时看板", city["name"], str(cur.get("weather_text") or "天气")],
                "tone": _temp_tone(cur.get("temp")),
                "card_mode": "persistent",
                "card_state": "live",
                "stale_after": live_stale_s,
                "pinned": bool(self.config.get("enable_widget_progress", True)),
                "notify": eff_notify,
                "level": eff_level,
                "blocks": blocks,
                "history": history,
                "actions": self._build_actions(city, f"{city['name']}实时天气：{summary_str}\n{md_text}"),
                "source": "astrocast",
            }
            if gallery_items:
                payload["image"] = gallery_items[0]["url"]

            url = f"{self.config['server_url']}/api/v1/cards/{card_key}"
            resp = await client.put(url, headers=self._headers(), json=payload)
            ok = resp.status_code in (200, 201)
            detail = f"HTTP {resp.status_code}" if ok else f"HTTP {resp.status_code}: {resp.text[:120]}"
            self._record_log("实时卡片", city["name"], ok, detail)
            return {"ok": ok, "status": resp.status_code, "card_key": card_key, "city": city["name"], "detail": detail}

    async def push_daily_brief(self, city: dict[str, Any], slot_label: str = "每日简报") -> dict[str, Any]:
        """形态 3 + 5：早/晚多元素富文本气象简报（锁屏大图 + 指标 + 进度 + 7天温差条 + 时间线 + 表格 + 动作）。"""
        wx = await self.weather_service.get_point_weather(city["lat"], city["lon"], name=city["name"])
        cur = wx.get("current") or {}
        today = (wx.get("daily") or [{}])[0]
        metrics_items, history = _build_metrics_and_history(wx)
        progress_block = _compute_progress_block(wx, city["name"])
        html_block = _build_7day_html_block(wx.get("daily") or [], city["name"])
        timeline_items = _build_key_timeline(wx)
        md_text = _build_markdown_forecast_table(wx, city["name"])

        date_tag = datetime.now(CST).strftime("%m-%d")
        summary_str = (
            f"{cur.get('weather_text', '--')}，当前 {cur.get('temp', '--')}°C，"
            f"今日 {round(float(today['temp_min']))}°~{round(float(today['temp_max']))}°C，"
            f"风速 {cur.get('wind_speed', '--')} m/s"
            if today.get("temp_min") is not None else f"{cur.get('weather_text', '--')} {cur.get('temp', '--')}°C"
        )

        async with httpx.AsyncClient(timeout=httpx.Timeout(18.0, connect=8.0)) as client:
            await self._ensure_root_channel_icon(client)
            gallery_items = await self._render_and_upload_maps(client, city, wx)
            blocks: list[dict[str, Any]] = []
            if gallery_items:
                blocks.append({"type": "gallery", "layout": "hero", "items": gallery_items})
            blocks.append({"type": "metrics", "items": metrics_items})
            if self.config.get("enable_widget_progress", True):
                blocks.append(progress_block)
            blocks.append(html_block)
            if timeline_items:
                blocks.append({"type": "timeline", "items": timeline_items})
            blocks.append({"type": "markdown", "text": md_text})

            _, brief_level = self._resolve_notify_level("brief", "active", True)
            payload: dict[str, Any] = {
                **self._channel_fields("brief"),
                "thread": city["name"],
                "title": f"{city['name']} · {slot_label} ({date_tag})",
                "subtitle": f"{cur.get('weather_text', '--')} · {cur.get('temp', '--')}°C · GFS 混合预报",
                "summary": summary_str[:260],
                "tags": [slot_label, city["name"], "GFS"],
                "tone": _temp_tone(cur.get("temp")),
                "level": brief_level,
                "blocks": blocks,
                "history": history,
                "actions": self._build_actions(city, f"【{city['name']} {slot_label}】{summary_str}\n\n{md_text}"),
                "source": "astrocast",
            }
            if gallery_items:
                payload["image"] = gallery_items[0]["url"]

            url = f"{self.config['server_url']}/api/v1/push"
            resp = await client.post(url, headers=self._headers(), json=payload)
            ok = resp.status_code in (200, 201)
            detail = f"HTTP {resp.status_code}" if ok else f"HTTP {resp.status_code}: {resp.text[:120]}"
            self._record_log(slot_label, city["name"], ok, detail)
            return {"ok": ok, "status": resp.status_code, "city": city["name"], "detail": detail}

    async def push_alerts_for_city(self, city: dict[str, Any], force_preview: bool = False) -> dict[str, Any]:
        """形态 4：极端/突变天气强告警进程卡（首次/新增/升级弹窗，活跃持续期间随轮询静默原地刷新，解除后自动收敛）。"""
        wx = await self.weather_service.get_point_weather(city["lat"], city["lon"], name=city["name"])
        alerts = _detect_weather_alerts(wx, self.config)
        card_key = f"gfs-alert-{_slug(city['name'])}"
        active_alerts_map = self.state.setdefault("active_alert_cities", {})
        prev_rec = active_alerts_map.get(city["name"]) or {}
        now_cst = datetime.now(CST)
        today_key = now_cst.strftime("%Y%m%d")

        if not alerts:
            if not force_preview:
                # 若此前存在活跃告警且现已全部解除，静默流转为 completed 自动收尾
                if prev_rec:
                    active_alerts_map.pop(city["name"], None)
                    self.state.setdefault("last_alert_keys", {}).pop(city["name"], None)
                    self._save_state()
                    try:
                        cur = wx.get("current") or {}
                        close_payload: dict[str, Any] = {
                            **self._channel_fields("alert"),
                            "thread": f"{city['name']}预警",
                            "title": f"✅ {city['name']} · 短临天气预警已解除",
                            "subtitle": f"当前 {cur.get('weather_text', '--')} {cur.get('temp', '--')}°C · 解除于 {now_cst.strftime('%H:%M')}",
                            "summary": f"{city['name']}此前的短临天气预警已全部解除，当前天气趋于平稳。",
                            "tags": ["预警解除", city["name"]],
                            "tone": "success",
                            "card_mode": "process",
                            "card_state": "completed",
                            "hide_after": 1800,
                            "complete_ttl": 10800,
                            "notify": False,
                            "level": "passive",
                            "blocks": [{"type": "markdown", "text": f"✅ **{city['name']}** 短临突变天气告警已全部解除（{now_cst.strftime('%m-%d %H:%M')}），卡片即将自动隐藏。"}],
                            "source": "astrocast",
                        }
                        async with httpx.AsyncClient(timeout=httpx.Timeout(12.0, connect=6.0)) as client:
                            await client.put(f"{self.config['server_url']}/api/v1/cards/{card_key}", headers=self._headers(), json=close_payload)
                        self._record_log("告警解除", city["name"], True, "静默收敛")
                    except Exception as exc:
                        logger.warning("Silent alert close failed for %s: %s", city["name"], exc)
                return {"ok": True, "triggered": 0, "city": city["name"], "detail": "无突变告警"}
            cur = wx.get("current") or {}
            alerts = [{
                "code": "preview",
                "title": f"气象告警演练 · 当前 {cur.get('weather_text', '--')} {cur.get('temp', '--')}°C",
                "detail": "当前城市未触发极端天气阈值，此消息为强告警卡片样式演练推送。",
                "level": "timeSensitive",
                "tone": "warning",
            }]

        codes_sorted = sorted({str(a["code"]) for a in alerts})
        alert_sig = f"{city['name']}:{today_key}:{','.join(codes_sorted)}"

        top = alerts[0]
        if any(a["level"] == "critical" for a in alerts):
            level, lvl_rank = "critical", 3
        elif any(a["level"] == "timeSensitive" for a in alerts):
            level, lvl_rank = "timeSensitive", 2
        else:
            level, lvl_rank = "active", 1

        # 判断本次是“弹窗通知”还是“活跃期静默原地刷新”
        prev_codes = set(prev_rec.get("codes") or [])
        prev_same_day = prev_rec.get("date") == today_key
        has_new_code = bool(set(codes_sorted) - prev_codes)
        upgraded = lvl_rank > int(prev_rec.get("rank") or 0)
        should_notify = bool(force_preview or not prev_same_day or has_new_code or upgraded)
        if not should_notify and not self._module_silent_refresh_enabled("alert"):
            return {"ok": True, "triggered": 0, "city": city["name"], "detail": "今日相同告警已去重（静默刷新已关）"}
        if not force_preview and self._should_skip_scheduled_push("alert", level=level, now_cst=now_cst):
            return {"ok": True, "triggered": 0, "city": city["name"], "detail": "当前处于推送时间段外，已按策略跳过"}
        eff_notify, eff_level = self._resolve_notify_level("alert", level, should_notify, bypass_window=force_preview, now_cst=now_cst)

        alert_kind_cn = "天气预警" if level in ("critical", "timeSensitive") else "天气提醒"
        metrics_items, history = _build_metrics_and_history(wx)
        timeline_items = _build_key_timeline(wx)

        md_alert = f"### 触发{alert_kind_cn}项（更新 {now_cst.strftime('%H:%M')}）\n\n" + "\n".join(
            f"- **{a['title']}**：{a['detail']}" for a in alerts
        )

        async with httpx.AsyncClient(timeout=httpx.Timeout(18.0, connect=8.0)) as client:
            await self._ensure_root_channel_icon(client)
            gallery_items = await self._render_and_upload_maps(client, city, wx)
            blocks: list[dict[str, Any]] = [
                {"type": "markdown", "text": md_alert},
                {"type": "metrics", "items": metrics_items},
            ]
            # 若存在带起止窗口的短临灾害（大雾 / 强对流冰雹 / 冻雨 / 回南天 / 彩虹），追加进度条与消散自动收敛时间
            timed_alert = next((a for a in alerts if a.get("window") and a.get("ends_at")), None)
            if timed_alert:
                blocks.insert(1, {
                    "type": "progress",
                    "label": f"{city['name']} · {timed_alert['title'][:40]} ({timed_alert['window']})"[:80],
                    "percent": int(timed_alert.get("percent") or 30),
                    "status": str(timed_alert.get("progress_status") or f"预计 {timed_alert['window_end']} 趋于结束")[:48],
                    "tone": str(timed_alert.get("tone") or "warning"),
                })
            if gallery_items:
                blocks.append({"type": "gallery", "layout": "hero", "items": gallery_items})
            if timeline_items:
                blocks.append({"type": "timeline", "items": timeline_items})

            payload: dict[str, Any] = {
                **self._channel_fields("alert"),
                "thread": f"{city['name']}预警",
                "title": f"⚠ {city['name']} · {top['title']}",
                "subtitle": f"共 {len(alerts)} 项{alert_kind_cn} · 更新 {now_cst.strftime('%H:%M')}",
                "summary": top["detail"][:260],
                "tags": [alert_kind_cn, city["name"]] + codes_sorted,
                "tone": top["tone"],
                "card_mode": "process",
                "card_state": "live",
                "hide_after": 3600,
                "complete_ttl": 43200,
                "stale_after": 7200,
                "pinned": eff_level in ("critical", "timeSensitive"),
                "notify": eff_notify,
                "level": eff_level,
                "blocks": blocks,
                "history": history,
                "actions": self._build_actions(city, f"⚠ {city['name']} {top['title']}\n{top['detail']}"),
                "source": "astrocast",
            }
            if timed_alert and timed_alert.get("ends_at"):
                payload["ends_at"] = timed_alert["ends_at"]
            if gallery_items:
                payload["image"] = gallery_items[0]["url"]

            url = f"{self.config['server_url']}/api/v1/cards/{card_key}"
            resp = await client.put(url, headers=self._headers(), json=payload)
            ok = resp.status_code in (200, 201)
            if ok and not force_preview:
                self.state.setdefault("last_alert_keys", {})[city["name"]] = alert_sig
                active_alerts_map[city["name"]] = {
                    "sig": alert_sig,
                    "codes": codes_sorted,
                    "rank": lvl_rank,
                    "date": today_key,
                    "last_ts": now_cst.timestamp(),
                }
                self._save_state()
            mode_tag = "推送" if should_notify else "静默刷新"
            detail = f"HTTP {resp.status_code} ({len(alerts)}项·{mode_tag})" if ok else f"HTTP {resp.status_code}: {resp.text[:120]}"
            self._record_log("突变告警", city["name"], ok, detail)
            return {
                "ok": ok,
                "triggered": len(alerts),
                "silent_refresh": not should_notify,
                "status": resp.status_code,
                "card_key": card_key,
                "city": city["name"],
                "detail": detail,
            }

    async def push_gfs_bulletin(self, notify: bool = False) -> dict[str, Any]:
        """形态 5：NOAA GFS 最新周期数值模式汇总实时卡（汇总全部订阅城市 + 全球极值）。"""
        meta = self.gfs_pipeline.get_status()
        frames = meta.get("frames") or []
        run_id = meta.get("run_id") or "未知"
        f_last = frames[-1] if frames else {}
        st = f_last.get("stats") or {}
        m = meta.get("metrics") or {}

        subs = self.subs_loader() or [{"name": "北京", "lat": 39.9042, "lon": 116.4074}]
        city_rows = [
            "### 已订阅城市 72h 趋势对比",
            "",
            "| 城市 | 当前 | 未来3日温差 | 累计降水 | 累计降雪 | AQI |",
            "| :--- | :---: | :---: | :---: | :---: | :---: |",
        ]
        for c in subs[:10]:
            try:
                wx = await self.weather_service.get_point_weather(c["lat"], c["lon"], name=c["name"])
                cur = wx.get("current") or {}
                d3 = (wx.get("daily") or [])[:3]
                t_min = min((float(x.get("temp_min") or 0) for x in d3), default=0.0)
                t_max = max((float(x.get("temp_max") or 0) for x in d3), default=0.0)
                p3 = sum(float(x.get("precip_sum") or 0) for x in d3)
                s3 = sum(float(x.get("snowfall_sum") or 0) for x in d3)
                aqi_v = (wx.get("aqi") or {}).get("us_aqi", "--")
                city_rows.append(
                    f"| {c['name']} | {cur.get('temp', '--')}° {cur.get('weather_text', '')} | "
                    f"{round(t_min)}°~{round(t_max)}° | {p3:.1f}mm | ❄{s3:.1f}cm | {aqi_v} |"
                )
            except Exception:
                continue

        metrics_items = [
            {"key": "run", "label": "GFS 起报周期", "value": run_id, "unit": "", "delta": f"{len(frames)} 帧", "tone": "success"},
            {"key": "snow_max", "label": "72h 全球雪极值", "value": f"{st.get('acc_snow_max', '--')}", "unit": "mm", "delta": f"雪深 {st.get('snod_max', '--')}cm", "tone": "purple"},
            {"key": "precip_max", "label": "72h 全球雨极值", "value": f"{st.get('acc_precip_max', '--')}", "unit": "mm", "delta": "过程累计", "tone": "accent"},
            {"key": "wind_max", "label": "全球最大阵风", "value": f"{st.get('wspd_max', '--')}", "unit": "m/s", "delta": f"最低压 {st.get('prmsl_min', '--')}", "tone": "warning"},
            {"key": "ratio", "label": "纹理压缩比", "value": f"{m.get('texture_compression_ratio', '--')}×", "unit": "", "delta": f"耗时 {m.get('sync_duration_s', '--')}s", "tone": "teal"},
            {"key": "subs", "label": "订阅监控城市", "value": str(len(subs)), "unit": "城", "delta": "自动同步", "tone": "indigo"},
        ]

        gfs_notify, gfs_level = self._resolve_notify_level("gfs", "active", notify)
        payload: dict[str, Any] = {
            **self._channel_fields("gfs"),
            "thread": "GFS数值模式",
            "title": f"NOAA GFS 周期快报 · {run_id}",
            "subtitle": f"0–72h 全球格点已更新 · {len(subs)} 个订阅城市",
            "summary": f"最新周期 {run_id}，72h 全球最大降雪 {st.get('acc_snow_max', '--')}mm、最大风速 {st.get('wspd_max', '--')}m/s",
            "tags": ["GFS模式", run_id, "多城对比"],
            "tone": "indigo",
            "card_mode": "persistent",
            "card_state": "live",
            "stale_after": 36000,
            "notify": gfs_notify,
            "level": gfs_level,
            "blocks": [
                {"type": "metrics", "items": metrics_items},
                {"type": "progress", "label": "GFS 0–72h 纹理帧就绪度", "percent": min(100, int(round(len(frames) / 9 * 100))), "status": f"{len(frames)}/9 帧 · {run_id}", "tone": "success"},
                {"type": "markdown", "text": "\n".join(city_rows)},
            ],
            "source": "astrocast",
        }

        async with httpx.AsyncClient(timeout=httpx.Timeout(18.0, connect=8.0)) as client:
            await self._ensure_root_channel_icon(client)
            url = f"{self.config['server_url']}/api/v1/cards/gfs-model-bulletin"
            resp = await client.put(url, headers=self._headers(), json=payload)
            ok = resp.status_code in (200, 201)
            detail = f"HTTP {resp.status_code}" if ok else f"HTTP {resp.status_code}: {resp.text[:120]}"
            self._record_log("GFS周期报", run_id, ok, detail)
            return {"ok": ok, "status": resp.status_code, "run_id": run_id, "detail": detail}

    async def _render_and_upload_storm_maps(
        self,
        client: httpx.AsyncClient,
        city: dict[str, Any],
        kind: str,
    ) -> list[dict[str, str]]:
        """当过程临近 72h 内时，渲染对应气象落区等值线图并上传 Poster 媒体库。"""
        lat, lon = float(city["lat"]), float(city["lon"])
        name = city["name"]
        layer_map = {
            "snow": [("acc_snow", f"{name}周边 · GFS 72h 累计降雪落区 (mm)"), ("snow", f"{name}周边 · GFS 地面雪深分布 (cm)")],
            "rain": [("acc_precip", f"{name}周边 · GFS 72h 累计降水落区 (mm)"), ("temp", f"{name}周边 · GFS 2m 气温分布 (°C)")],
            "cold": [("temp", f"{name}周边 · GFS 2m 降温气温分布 (°C)"), ("wind", f"{name}周边 · GFS 10m 风速分布 (m/s)")],
            "wind": [("wind", f"{name}周边 · GFS 10m 风速分布 (m/s)"), ("pressure", f"{name}周边 · GFS 海平面气压 (hPa)")],
        }
        gallery_items: list[dict[str, str]] = []
        for layer, caption in layer_map.get(kind, [("temp", f"{name}周边 · GFS 2m 气温 (°C)")]):
            rendered = await asyncio.to_thread(render_region_snapshot, lat, lon, layer, -1, 768, 512, name)
            if not rendered:
                continue
            png_bytes, stats = rendered
            media_url = await self._upload_media(client, png_bytes, f"gfs_storm_{layer}_{_slug(name)}.png")
            if media_url:
                gallery_items.append({
                    "url": media_url,
                    "caption": f"{caption} · 区域极值 {stats['region_max']}",
                })
        return gallery_items

    def build_storm_track_payload(
        self,
        track: dict[str, Any],
        notify: bool = False,
        closing: bool = False,
        gallery_items: list[dict[str, str]] | None = None,
        ttl_override: int | None = None,
    ) -> dict[str, Any]:
        """构建「一城一卡 · 时间推进式」15 天恶劣天气实时卡 (live_card) 的标准 poster.push.v1 载荷。"""
        stages = track.get("stages") or ([track["latest_event"]] if track.get("latest_event") else [])
        focal = track.get("focal_event") or track.get("latest_event") or (stages[0] if stages else {})
        overall = track.get("overall") or {}
        city = focal.get("city") or {"name": track.get("city_name", "城市"), "lat": track.get("lat", 0.0), "lon": track.get("lon", 0.0)}
        city_name = str(city.get("name") or track.get("city_name") or "城市")
        kind = str(focal.get("kind") or track.get("kind") or "snow")
        kmeta = KIND_META.get(kind, KIND_META["snow"])
        status = str(track.get("status") or "watching")
        has_snow = bool(overall.get("has_snow") or kind == "snow")

        stage_count = int(overall.get("stage_count") or len(stages) or 1)
        chain_summary = str(overall.get("chain_summary") or focal.get("title") or "")
        win_start_cn = str(overall.get("window_start_cn") or "")
        win_end_cn = str(overall.get("window_end_cn") or "")
        today_cn = str(overall.get("today_cn") or win_start_cn)

        focal_val = float(focal.get("primary_metric") or 0.0)
        focal_unit = str(focal.get("primary_unit") or kmeta["unit"])
        max_depth = float(overall.get("max_depth_cm") or focal.get("max_depth_cm") or 0.0)
        gfs_depth = float(overall.get("gfs_max_depth_cm") or focal.get("gfs_max_depth_cm") or 0.0)
        ec_depth = overall.get("ec_max_depth_cm") if overall.get("ec_max_depth_cm") is not None else focal.get("ec_max_depth_cm")
        total_snow = float(overall.get("total_snow_cm") or (focal_val if kind == "snow" else 0.0))
        total_rain = float(overall.get("total_rain_mm") or (focal_val if kind == "rain" else 0.0))
        lead_days = float(focal.get("lead_days") or 0.0)
        min_temp = overall.get("min_temp", focal.get("min_temp", "--"))
        max_gust = overall.get("max_gust", focal.get("max_gust", "--"))

        # 方案 A：原生 metrics 精简为「1 行 2 大卡」（直接省掉 2 行 ~220px，让首屏直接露出 15 天进程轴与柱状图）
        cons_short = short_consensus_tag(focal.get("consensus"))
        gfs_tot_s = f"{float(focal.get('gfs_total') or 0.0):.1f}"
        ec_tot_s = f"/{float(focal['ec_total']):.1f}" if focal.get("ec_total") is not None else ""
        if has_snow:
            ec_d_txt = f"/{ec_depth:.1f}" if ec_depth is not None else ""
            metrics_items: list[dict[str, Any]] = [
                {
                    "key": "primary",
                    "label": "15天累计降雪",
                    "value": f"{total_snow:.1f}",
                    "unit": "cm",
                    "delta": f"{cons_short} · {gfs_tot_s}{ec_tot_s}"[:30],
                    "tone": "purple",
                },
                {
                    "key": "snow_depth",
                    "label": "预计最深积雪",
                    "value": f"{max_depth:.1f}",
                    "unit": "cm",
                    "delta": f"GFS {gfs_depth:.1f}{ec_d_txt} · {track.get('delta_depth') or ''}".strip(" ·")[:30],
                    "tone": "danger" if max_depth >= 12.0 else "purple",
                },
            ]
        else:
            metrics_items = [
                {
                    "key": "primary",
                    "label": "15天累计降雨" if overall.get("has_rain") else f"焦点{kmeta['short']}强度",
                    "value": f"{total_rain:.1f}" if overall.get("has_rain") else f"{focal_val:.1f}",
                    "unit": "mm" if overall.get("has_rain") else focal_unit,
                    "delta": f"{cons_short} · 共{stage_count}阶段"[:30],
                    "tone": kmeta["tone"],
                },
                {
                    "key": "extremes",
                    "label": "15天低温 / 阵风",
                    "value": f"{min_temp}°",
                    "unit": "C",
                    "delta": f"阵风 {max_gust} m/s · {focal.get('lead_text', '')}"[:30],
                    "tone": "indigo" if (isinstance(min_temp, (int, float)) and min_temp <= 0) else "teal",
                },
            ]

        focal_start_cn = str(focal.get("start_md_cn") or str(focal.get("start_time") or "")[5:10])
        focal_end_cn = str(focal.get("end_md_cn") or str(focal.get("end_time") or "")[5:10])

        # 原生 Poster progress 块（直达 iOS Widget & 灵动岛）：明确标注进度含义与具体日期（几月几号）
        if closing:
            prog_label = f"{city_name} · 15天天气过程追踪已结束 ({today_cn})"
            prog_pct = 100
            prog_status = f"截至{today_cn} · 已归档清理"
            prog_tone = "success"
        elif status == "ongoing" or focal.get("is_ongoing"):
            prog_pct = int(focal.get("stage_progress_pct") or 50)
            prog_label = f"{city_name} · {focal.get('severity_label', kmeta['label'])}进程 ({focal_start_cn}~{focal_end_cn})"
            prog_status = (
                f"{focal_start_cn}→{focal_end_cn} · 已{focal.get('elapsed_hours', 0)}h · 积雪{max_depth:.1f}cm"
                if has_snow else f"{focal_start_cn}→{focal_end_cn} · 峰值{focal.get('peak_slot', '')}"
            )
            prog_tone = "danger"
        else:
            prog_pct = int(focal.get("stage_progress_pct") or max(8, min(90, int(round(max(0.0, (15.0 - min(15.0, lead_days)) / 15.0) * 100)))))
            prog_label = f"{city_name} · 首波{focal.get('severity_label', kmeta['label'])}临近度 ({today_cn} → {focal_start_cn}起)"
            prog_status = (
                f"{focal.get('lead_text', '')}({focal_start_cn}起) · 共{stage_count}阶段 · 积雪{max_depth:.1f}cm"
                if has_snow else f"{focal.get('lead_text', '')}({focal_start_cn}起) · 共{stage_count}阶段"
            )
            prog_tone = kmeta["tone"]

        # 进度卡未结束前保持 1~99%，避免 Poster 在 card_mode=process 下因 percent>=100 提前流转为 completed
        safe_pct = 100 if closing else max(1, min(99, prog_pct))
        progress_block = {
            "type": "progress",
            "label": prog_label[:80],
            "percent": safe_pct,
            "status": prog_status[:48],
            "tone": prog_tone,
        }

        html_progression_block = build_city_progression_html_block(track)
        md_copy_text = build_city_progression_markdown(track)
        timeline_items = (track.get("timeline") or [])[:10]

        # 纯图表化追踪卡：metrics + progress + 高清组合图表图集 + 带日期标注进度条与双模式对比条 + 精简演变日志
        # 彻底移除底部冗长 Markdown 3h 明细表（详细文本保留在「复制」按钮与 Web 订阅页中）
        blocks: list[dict[str, Any]] = [
            {"type": "metrics", "items": metrics_items},
            progress_block,
        ]
        if gallery_items:
            blocks.append({"type": "gallery", "layout": "hero", "items": gallery_items})
        blocks.append(html_progression_block)
        if timeline_items:
            blocks.append({"type": "timeline", "items": timeline_items})

        history: dict[str, list[float]] = {}
        hp = [round(float(x), 1) for x in (track.get("history_primary") or [])]
        hd = [round(float(x), 1) for x in (track.get("history_depth") or [])]
        if len(hp) >= 2:
            history["primary"] = hp
        if has_snow and len(hd) >= 2:
            history["snow_depth"] = hd

        now_hm = datetime.now(CST).strftime("%m-%d %H:%M")
        state_badge = "已归档" if closing else ("进行中" if status == "ongoing" else f"{stage_count}阶段追踪中")
        stage_kinds = {str(st.get("kind") or kind) for st in stages} if stages else {kind}
        proc_headline = str(focal.get("severity_label") or kmeta["label"]) if len(stage_kinds) == 1 else "天气过程"
        title_str = (
            f"✓ {city_name} · 未来 15 天{proc_headline}追踪（已归档）"
            if closing
            else f"{kmeta['icon']} {city_name} · 未来 15 天{proc_headline}追踪（{win_start_cn}~{win_end_cn}）"
        )
        summary_str = (
            f"{chain_summary} · 最深积雪预计 {max_depth:.1f}cm（{overall.get('depth_impact') or focal.get('depth_impact', '')}）"
            if has_snow and max_depth >= 0.5
            else f"{chain_summary} · 最低温 {min_temp}°C · 最大阵风 {max_gust}m/s"
        )

        highest_lvl = str(overall.get("highest_level") or focal.get("level") or "timeSensitive")
        level = "passive" if (closing or not notify) else highest_lvl
        tags = ["15天追踪", city_name, state_badge]
        focal_grade = str(focal.get("grade_label") or "").strip()
        if focal_grade:
            tags.append(focal_grade)
        if cons_short:
            tags.append(cons_short)
        if has_snow and max_depth >= 1.0:
            tags.append(f"积雪{max_depth:.1f}cm")

        # 计算过程计划结束时刻 ends_at（最后一个 3h 槽末尾 +3h），供 Poster process 进度卡自动结单与隐藏
        ends_at_iso: str | None = None
        raw_end = str(track.get("end_time") or focal.get("end_time") or "")
        if len(raw_end) >= 16:
            try:
                end_dt = datetime.strptime(raw_end[:16], "%Y-%m-%dT%H:%M").replace(tzinfo=CST) + timedelta(hours=3)
                if end_dt > datetime.now(CST):
                    ends_at_iso = end_dt.strftime("%Y-%m-%dT%H:%M:%S+08:00")
            except Exception:
                ends_at_iso = None

        storm_stale_s = max(7200, int(self.config.get("storm_interval_hours") or 3) * 3600 * 2)
        payload: dict[str, Any] = {
            **self._channel_fields("storm"),
            "thread": f"{city_name}恶劣天气",
            "title": title_str[:120],
            "subtitle": f"{chain_summary[:64]} · 每 {self.config.get('storm_interval_hours', 3)}h 更新 ({now_hm})",
            "summary": summary_str[:260],
            "tags": tags[:6],
            "tone": "success" if closing else kmeta["tone"],
            # Poster v1.0.29 进度卡生命周期协议：蓝色「进度」徽标 + 到点自动结单/隐藏 + 新过程自动恢复
            "card_mode": "process",
            "card_state": "completed" if closing else "live",
            "stale_after": storm_stale_s,
            "pinned": not closing,
            "notify": self._resolve_notify_level("storm", level, bool(notify and not closing))[0],
            "level": self._resolve_notify_level("storm", level, bool(notify and not closing))[1],
            "blocks": blocks,
            "history": history,
            "actions": self._build_actions(city, f"【{title_str}】\n{summary_str}\n\n{md_copy_text}"),
            "source": "astrocast",
        }
        if closing:
            close_ttl = int(ttl_override if ttl_override is not None else 172800)
            payload["state_label"] = "已合并" if ttl_override else ("预报已撤回" if status == "cancelled" else "过程已结束")
            payload["hide_after"] = 0
            payload["complete_ttl"] = close_ttl
            payload["ttl"] = close_ttl
        else:
            if ends_at_iso:
                payload["ends_at"] = ends_at_iso
            # 过程到达 ends_at 后继续保留展示 6 小时方便复盘，随后自动折叠至「已结束」区，48h 后定时清理
            payload["hide_after"] = 21600
            payload["complete_ttl"] = 172800
        if gallery_items:
            payload["image"] = gallery_items[0]["url"]
        return payload

    async def push_storm_track_card(
        self,
        track: dict[str, Any],
        notify: bool = False,
        closing: bool = False,
        ttl_override: int | None = None,
    ) -> dict[str, Any]:
        """将单城 15 天恶劣天气过程原地推送/刷新到唯一 Poster live_card (PUT /api/v1/cards/<track_id>)。"""
        focal = track.get("focal_event") or track.get("latest_event") or {}
        city = focal.get("city") or {"name": track.get("city_name", "城市"), "lat": track.get("lat", 0.0), "lon": track.get("lon", 0.0)}
        lead_days = float(focal.get("lead_days") or 99.0)
        kind = str(focal.get("kind") or track.get("kind") or "snow")
        card_key = str(track["track_id"])

        async with httpx.AsyncClient(timeout=httpx.Timeout(18.0, connect=8.0)) as client:
            await self._ensure_root_channel_icon(client)
            # 纯 HTML+CSS 矢量级多图表卡片：零 PNG 图片上传、即时推送、Web/iOS 原生深浅色自适应
            payload = self.build_storm_track_payload(
                track,
                notify=notify,
                closing=closing,
                gallery_items=None,
                ttl_override=ttl_override,
            )
            url = f"{self.config['server_url']}/api/v1/cards/{card_key}"
            resp = await client.put(url, headers=self._headers(), json=payload)
            ok = resp.status_code in (200, 201)
            detail = (
                f"HTTP {resp.status_code} ({'旧卡清理' if (closing and ttl_override) else ('归档' if closing else ('强提醒' if notify else '静默刷新'))})"
                if ok else f"HTTP {resp.status_code}: {resp.text[:120]}"
            )
            if not (closing and ttl_override):
                self._record_log("15天跟踪卡", f"{city['name']}·{(track.get('overall') or {}).get('stage_count', 1)}阶段", ok, detail)
            return {
                "ok": ok,
                "status": resp.status_code,
                "card_key": card_key,
                "city": city["name"],
                "kind": kind,
                "notify": notify,
                "closing": closing,
                "detail": detail,
            }

    async def scan_and_push_storms(
        self,
        city: dict[str, Any] | None = None,
        force_notify: bool = False,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """扫描指定城市（或全部订阅城市）未来 15 天恶劣天气，每个城市仅推送/刷新 1 张时间推进实时卡。"""
        if not self.is_configured():
            raise ValueError("请先在偏好设置中填写 Poster 服务地址与推送密钥")

        subs = self.subs_loader()
        targets = [city] if city else (subs if subs else [{"name": "北京", "lat": 39.9042, "lon": 116.4074}])
        results: list[dict[str, Any]] = []
        scanned_tracks: list[dict[str, Any]] = []

        for c in targets[:8]:
            try:
                active_list, actions = await self.storm_tracker.scan_city(c, self.config, force_refresh=force_refresh)
                scanned_tracks.extend(active_list)
                for act in actions:
                    closing = act["action"] == "close"
                    is_legacy_cleanup = closing and "合并" in str(act.get("notify_reason") or "")
                    notify = False if closing else (True if force_notify else bool(act.get("notify")))
                    res = await self.push_storm_track_card(
                        act["track"],
                        notify=notify,
                        closing=closing,
                        ttl_override=60 if is_legacy_cleanup else None,
                    )
                    if not is_legacy_cleanup:
                        results.append(res)
            except Exception as exc:
                logger.warning("Storm scan/push failed for %s: %s", c.get("name"), exc)
                self._record_log("15天跟踪卡", str(c.get("name", "")), False, str(exc)[:120])
                results.append({"ok": False, "city": c.get("name"), "detail": str(exc)[:120]})

        ok_cnt = sum(1 for r in results if r.get("ok"))
        return {
            "ok": ok_cnt == len(results),
            "sent": len(results),
            "succeeded": ok_cnt,
            "active_count": len(scanned_tracks),
            "results": results,
        }

    def build_glow_payload(
        self,
        city: dict[str, Any],
        glow_data: dict[str, Any],
        focus_kind: str = "sunset",
        day_index: int = 0,
        notify: bool = True,
    ) -> dict[str, Any]:
        """构建朝霞 / 晚霞（火烧云）Poster v1.0.29 蓝色进度卡（观赏结束 1h 后自动隐藏）。"""
        days = glow_data.get("days") or []
        day_obj = days[day_index] if day_index < len(days) else (days[0] if days else {})
        ev = day_obj.get(focus_kind) or day_obj.get("sunset") or day_obj.get("sunrise") or {}
        city_name = str(city.get("name") or glow_data.get("location_name") or "城市")
        kind_cn = str(ev.get("kind_label") or ("晚霞" if focus_kind == "sunset" else "朝霞"))
        score = int(ev.get("score") or 0)
        day_lbl = "今日" if day_index == 0 else "明日"

        # 进度百分比：距离最佳观赏时刻越近越高（限制 10~95%，到达 ends_at 后由 Poster 自动流转为 completed 并隐藏）
        now_cst = datetime.now(CST)
        pct = 35
        try:
            dt_sun = datetime.strptime(f"{ev['date']}T{ev['sun_time']}", "%Y-%m-%dT%H:%M").replace(tzinfo=CST)
            diff_min = (dt_sun - now_cst).total_seconds() / 60.0
            if diff_min <= -25:
                pct = 98
            elif diff_min <= 0:
                pct = 86
            elif diff_min <= 180:
                pct = max(25, min(85, int(round((1.0 - diff_min / 180.0) * 65 + 20))))
            else:
                pct = 18
        except Exception:
            pass

        html_block = build_glow_html_block(
            {**glow_data, "days": days[day_index:] if day_index > 0 else days},
            focus_kind=focus_kind,
        )
        metrics_items = [
            {
                "key": "glow_score",
                "label": f"{day_lbl}{kind_cn}评分",
                "value": str(score),
                "unit": "分",
                "delta": str(ev.get("level") or "")[:30],
                "tone": str(ev.get("tone") or "warning"),
            },
            {
                "key": "glow_window",
                "label": "最佳观赏窗",
                "value": str(ev.get("window") or "--"),
                "unit": "",
                "delta": f"{'日落' if focus_kind == 'sunset' else '日出'} {ev.get('sun_time', '--')}"[:30],
                "tone": "accent",
            },
        ]
        progress_block = {
            "type": "progress",
            "label": f"{city_name} · {day_lbl}{kind_cn}观赏窗 ({ev.get('date', '')[5:]} {ev.get('window', '')})"[:80],
            "percent": pct,
            "status": f"{ev.get('badge', '')} · {ev.get('summary_reason', '')}"[:48],
            "tone": str(ev.get("tone") or "warning"),
        }
        copy_text = (
            f"【{city_name} {day_lbl}{kind_cn}预报】评分 {score}/100 ({ev.get('level', '')})\n"
            f"最佳时间：{ev.get('date', '')} {ev.get('window', '')}（{'日落' if focus_kind == 'sunset' else '日出'} {ev.get('sun_time', '')}）\n"
            f"色彩倾向：{ev.get('palette_name', '')}\n"
            f"成霞归因：{ev.get('summary_reason', '')}"
        )

        payload: dict[str, Any] = {
            **self._channel_fields("glow"),
            "thread": f"{city_name}朝晚霞",
            "title": f"{ev.get('badge', '🌅')} · {city_name}{day_lbl}{kind_cn} ({score}分)",
            "subtitle": f"最佳窗 {ev.get('window', '--')} · {ev.get('palette_name', '')}",
            "summary": f"{city_name}{day_lbl}{kind_cn}预计 {score} 分（{ev.get('level', '')}），最佳观赏 {ev.get('window', '')} · {ev.get('summary_reason', '')}"[:260],
            "tags": ["朝晚霞", city_name, str(ev.get("level") or kind_cn), f"{score}分"],
            "tone": str(ev.get("tone") or "warning"),
            "card_mode": "process",
            "card_state": "live",
            "hide_after": 3600,
            "complete_ttl": 43200,
            "stale_after": 14400,
            "pinned": True,
            "notify": self._resolve_notify_level("glow", "timeSensitive" if score >= 85 else "active", notify)[0],
            "level": self._resolve_notify_level("glow", "timeSensitive" if score >= 85 else "active", notify)[1],
            "blocks": [
                {"type": "metrics", "items": metrics_items},
                progress_block,
                html_block,
            ],
            "actions": self._build_actions(city, copy_text),
            "source": "astrocast",
        }
        if ev.get("ends_at"):
            payload["ends_at"] = ev["ends_at"]
        return payload

    async def push_glow_card(
        self,
        city: dict[str, Any],
        focus_kind: str = "sunset",
        day_index: int = 0,
        notify: bool = True,
        force_preview: bool = False,
    ) -> dict[str, Any]:
        """计算并推送单个城市的朝霞 / 晚霞进度卡至 Poster（weather/glow）。"""
        aqi_val = None
        aod_val = None
        if self.weather_service is not None:
            try:
                wx = await self.weather_service.get_point_weather(city["lat"], city["lon"], name=city["name"])
                aqi_obj = wx.get("aqi") or {}
                aqi_val = aqi_obj.get("us_aqi")
                aod_val = aqi_obj.get("aod")
            except Exception:
                aqi_val = None
                aod_val = None

        glow_data = await self.glow_engine.get_glow_forecast(
            float(city["lat"]),
            float(city["lon"]),
            name=city["name"],
            aqi_val=aqi_val,
            aod_val=aod_val,
            force_refresh=force_preview,
        )
        try:
            glow_data["national_best_spots"] = await self.glow_engine.get_china_best_glow_spots(
                focus_kind=focus_kind, day_index=day_index, top_k=5, force_refresh=force_preview
            )
        except Exception:
            glow_data["national_best_spots"] = []
        days = glow_data.get("days") or []
        day_obj = days[day_index] if day_index < len(days) else (days[0] if days else {})
        ev = day_obj.get(focus_kind) or day_obj.get("sunset") or {}
        score = int(ev.get("score") or 0)
        threshold = int(self.config.get("glow_threshold") or 70)

        if not force_preview and score < threshold:
            return {
                "ok": True,
                "skipped": True,
                "score": score,
                "city": city["name"],
                "detail": f"评分 {score} < 阈值 {threshold}，静默跳过",
            }

        card_key = f"gfs-glow-{_slug(city['name'] + '-' + focus_kind)}"
        payload = self.build_glow_payload(city, glow_data, focus_kind=focus_kind, day_index=day_index, notify=notify)
        async with httpx.AsyncClient(timeout=httpx.Timeout(18.0, connect=8.0)) as client:
            await self._ensure_root_channel_icon(client)
            url = f"{self.config['server_url']}/api/v1/cards/{card_key}"
            resp = await client.put(url, headers=self._headers(), json=payload)
            ok = resp.status_code in (200, 201)
            detail = f"HTTP {resp.status_code} ({score}分)" if ok else f"HTTP {resp.status_code}: {resp.text[:120]}"
        self._record_log("朝晚霞预报", f"{city['name']}·{ev.get('kind_label', '晚霞')}", ok, detail)
        return {"ok": ok, "status": resp.status_code, "score": score, "card_key": card_key, "city": city["name"], "detail": detail}

    def build_astro_payload(
        self,
        city: dict[str, Any],
        astro_data: dict[str, Any],
        notify: bool = True,
    ) -> dict[str, Any]:
        """构建流星雨 · 观星 · 月相 Poster 进程卡（weather/astro，次日日出后自动隐藏）。"""
        city_name = str(city.get("name") or astro_data.get("location_name") or "城市")
        score = int(astro_data.get("score") or 0)
        moon = astro_data.get("moon") or {}
        shower = astro_data.get("primary_shower")
        html_block = build_astro_html_block(astro_data)

        if shower and shower.get("is_peak"):
            title = f"☄️ {shower['name']}({shower['status_label']}) · {city_name}观星 {score}分"
            subtitle = f"ZHR {shower['zhr']}/时 · 最佳窗 {astro_data.get('best_window', '--')}"
            tags = ["流星雨", "天文观星", city_name, shower["name"], f"{score}分"]
        elif shower:
            title = f"🌠 {city_name}今夜观星 {score}分 · {shower['name']}{shower['status_label']}"
            subtitle = f"{moon.get('icon', '🌙')}{moon.get('phase_name', '')}({moon.get('illumination_pct', '--')}%) · {astro_data.get('best_window', '--')}"
            tags = ["流星雨", "天文观星", city_name, f"{score}分"]
        else:
            title = f"{astro_data.get('badge', '🌠 观星')} · {city_name}今夜暗空 {score}分"
            subtitle = f"{moon.get('icon', '🌙')}{moon.get('phase_name', '')}({moon.get('illumination_pct', '--')}%) · {astro_data.get('best_window', '--')}"
            tags = ["天文观星", city_name, str(astro_data.get("level") or "观星"), f"{score}分"]

        now_cst = datetime.now(CST)
        hr = now_cst.hour
        pct = 25 if hr < 20 else (min(90, 35 + (hr - 20) * 12) if hr >= 20 else min(95, 75 + hr * 4))

        fac = astro_data.get("factors") or {}
        metrics_items = [
            {
                "key": "astro_score",
                "label": "今夜观星评分",
                "value": str(score),
                "unit": "分",
                "delta": str(astro_data.get("level") or "")[:30],
                "tone": str(astro_data.get("tone") or "indigo"),
            },
            {
                "key": "moon_phase",
                "label": f"{moon.get('icon', '🌙')} 月相照明",
                "value": f"{moon.get('illumination_pct', '--')}",
                "unit": "%",
                "delta": str(moon.get("phase_name") or "")[:30],
                "tone": "teal" if moon.get("is_dark_sky_moon") else "neutral",
            },
            {
                "key": "clear_hours",
                "label": "连续晴空时长",
                "value": str(astro_data.get("clear_hours", 0)),
                "unit": "h",
                "delta": str(astro_data.get("window_start", "--") + "~" + astro_data.get("window_end", "--"))[:30],
                "tone": "accent",
            },
            {
                "key": "night_vis",
                "label": "大气通透",
                "value": f"{fac.get('avg_vis_km', '--')}",
                "unit": "km",
                "delta": (f"AOD {fac['aod']}" if fac.get("aod") is not None else f"云量 {fac.get('avg_cloud_pct', '--')}%")[:30],
                "tone": "success" if int(fac.get("transparency_score") or 0) >= 75 else "neutral",
            },
        ]
        if fac.get("min_night_temp") is not None:
            metrics_items.append({
                "key": "night_temp",
                "label": "夜间最低温",
                "value": f"{fac['min_night_temp']}",
                "unit": "°C",
                "delta": f"湿 {fac.get('avg_humidity', '--')}% · 风 {fac.get('avg_wind_ms', '--')}m/s"[:30],
                "tone": "indigo" if float(fac["min_night_temp"]) <= 2.0 else "teal",
            })
        if shower:
            metrics_items.append({
                "key": "meteor_zhr",
                "label": shower["name"][:8],
                "value": str(shower["zhr"]),
                "unit": "ZHR",
                "delta": str(shower["status_label"])[:30],
                "tone": "purple",
            })

        # 今夜观星关键时间线 + 晴空度火花线
        astro_timeline: list[dict[str, str]] = [
            {"time": f"{astro_data.get('window_start', '20:00')}", "title": "最佳暗空窗口开启", "detail": f"预计连续晴空 {astro_data.get('clear_hours', 0)}h，平均云量 {fac.get('avg_cloud_pct', '--')}%", "tone": "indigo"},
        ]
        mw = astro_data.get("milky_way") or {}
        if mw.get("window"):
            astro_timeline.append({"time": str(mw["window"]), "title": str(mw.get("season_label") or "银河窗口"), "detail": str(mw.get("tip") or ""), "tone": "teal"})
        st_p = (astro_data.get("station_passes") or [None])[0]
        if st_p:
            astro_timeline.append({"time": str(st_p.get("start_cst") or ""), "title": f"{st_p['name']}肉眼过境", "detail": f"最高仰角 {st_p['max_elev']}° · {st_p['start_dir']}→{st_p['end_dir']} · {st_p['est_mag']}等", "tone": "purple"})
        astro_timeline.append({"time": f"{astro_data.get('window_end', '05:00')}", "title": "观测窗结束 / 晨光渐亮", "detail": "次日日出后卡片自动隐藏", "tone": "neutral"})

        astro_history = [
            {"value": max(0, 100 - int(s.get("eff_cloud", 50)))}
            for s in (astro_data.get("night_slots") or [])
        ]

        progress_block = {
            "type": "progress",
            "label": f"{city_name} · 今夜暗空观测窗 ({astro_data.get('best_window', '--')})"[:80],
            "percent": pct,
            "status": str(astro_data.get("summary_reason") or "")[:48],
            "tone": str(astro_data.get("tone") or "indigo"),
        }
        top_spots = astro_data.get("national_best_spots") or []
        spots_copy = (
            "\n全国今夜最佳观星地区："
            + "、".join(f"{s['name']}({s['score']}分)" for s in top_spots[:3])
            if top_spots else ""
        )
        copy_text = (
            f"【{city_name} 天文观星与流星雨预报】评分 {score}/100 ({astro_data.get('level', '')})\n"
            f"最佳观测窗：{astro_data.get('best_window', '--')}\n"
            f"月相：{moon.get('icon', '')}{moon.get('phase_name', '')}（照明率 {moon.get('illumination_pct', '--')}%，{moon.get('interference', '')}）\n"
            + (f"流星雨：{shower['name']}（{shower['status_label']}，ZHR {shower['zhr']}/时，辐射点：{shower['radiant']}）\n" if shower else "")
            + f"归因：{astro_data.get('summary_reason', '')}"
            + spots_copy
        )

        is_urgent = bool(shower and shower.get("is_peak") and score >= 60) or score >= 88
        payload: dict[str, Any] = {
            **self._channel_fields("astro"),
            "thread": f"{city_name}天文观星",
            "title": title,
            "subtitle": subtitle,
            "summary": f"{city_name}今夜观星 {score} 分（{astro_data.get('level', '')}），最佳窗 {astro_data.get('best_window', '--')} · {astro_data.get('summary_reason', '')}"[:260],
            "tags": tags,
            "tone": str(astro_data.get("tone") or "indigo"),
            "card_mode": "process",
            "card_state": "live",
            "hide_after": 3600,
            "complete_ttl": 43200,
            "stale_after": 28800,
            "pinned": bool(shower and shower.get("is_peak")),
            "notify": self._resolve_notify_level("astro", "timeSensitive" if is_urgent else "active", notify)[0],
            "level": self._resolve_notify_level("astro", "timeSensitive" if is_urgent else "active", notify)[1],
            "blocks": [
                {"type": "metrics", "items": metrics_items},
                progress_block,
                html_block,
                {"type": "timeline", "items": astro_timeline},
            ],
            "history": astro_history,
            "actions": self._build_actions(city, copy_text),
            "source": "astrocast",
        }
        if astro_data.get("ends_at"):
            payload["ends_at"] = astro_data["ends_at"]
        return payload

    async def push_astro_card(
        self,
        city: dict[str, Any],
        notify: bool = True,
        force_preview: bool = False,
    ) -> dict[str, Any]:
        """评估并推送单个城市的今夜流星雨 / 观星 / 月相进程卡至 Poster（weather/astro）。"""
        wx = await self.weather_service.get_point_weather(city["lat"], city["lon"], name=city["name"])
        astro_data = self.astro_engine.evaluate_tonight(wx)
        astro_data["celestial_events"] = get_upcoming_celestial_events(window_days=10)
        try:
            best_spots, st_passes = await asyncio.gather(
                self.astro_engine.get_china_best_spots(top_k=5, force_refresh=force_preview),
                self.station_engine.get_visible_passes(
                    float(city["lat"]), float(city["lon"]),
                    min_elev=float(self.config.get("station_min_elev") or 35),
                    wx=wx,
                    force_refresh=force_preview,
                ),
            )
            astro_data["national_best_spots"] = best_spots
            astro_data["station_passes"] = st_passes
        except Exception:
            astro_data.setdefault("national_best_spots", [])
            astro_data.setdefault("station_passes", [])
        score = int(astro_data.get("score") or 0)
        shower = astro_data.get("primary_shower")
        cel_imminent = any(e.get("is_imminent") for e in (astro_data.get("celestial_events") or []))
        threshold = int(self.config.get("astro_threshold") or 75)

        # 自动调度策略：有极大/活跃流星雨或今明稀缺天象时门槛放宽至 55 分（明晚极大/稀缺天象必预告）；常规观星需 >= astro_threshold
        meteor_trigger = bool(shower and (shower.get("days_to_peak") == 1 or (shower.get("is_active") and score >= 55)))
        if not force_preview and not meteor_trigger and not cel_imminent and score < threshold:
            return {
                "ok": True,
                "skipped": True,
                "score": score,
                "city": city["name"],
                "detail": f"观星评分 {score} < 阈值 {threshold} 且无流星雨触发，静默跳过",
            }

        card_key = f"gfs-astro-{_slug(city['name'])}"
        payload = self.build_astro_payload(city, astro_data, notify=notify)
        async with httpx.AsyncClient(timeout=httpx.Timeout(18.0, connect=8.0)) as client:
            await self._ensure_root_channel_icon(client)
            url = f"{self.config['server_url']}/api/v1/cards/{card_key}"
            resp = await client.put(url, headers=self._headers(), json=payload)
            ok = resp.status_code in (200, 201)
            detail = f"HTTP {resp.status_code} ({score}分)" if ok else f"HTTP {resp.status_code}: {resp.text[:120]}"
            self._record_log("天文观星", city["name"], ok, detail)
            return {"ok": ok, "status": resp.status_code, "score": score, "card_key": card_key, "city": city["name"], "detail": detail}

    def build_aurora_payload(
        self,
        city: dict[str, Any],
        aurora_data: dict[str, Any],
        notify: bool = True,
    ) -> dict[str, Any]:
        """构建 NOAA 地磁暴与极光预警 Poster 进程卡（weather/aurora）。"""
        city_name = str(city.get("name") or aurora_data.get("location_name") or "城市")
        cur_kp = float(aurora_data.get("current_kp") or 0.0)
        peak_kp = float(aurora_data.get("peak_kp_12h") or cur_kp)
        scale = str(aurora_data.get("peak_scale") or "G0")
        label = str(aurora_data.get("peak_label") or "地磁平静")
        vis = aurora_data.get("visibility") or {}
        html_block = build_aurora_html_block(aurora_data, city_name=city_name)

        flare = aurora_data.get("solar_flare") or {}
        metrics_items = [
            {
                "key": "kp_now",
                "label": "实时 Kp 指数",
                "value": f"{cur_kp:.1f}",
                "unit": "",
                "delta": f"{aurora_data.get('current_scale', 'G0')} {aurora_data.get('current_label', '')}"[:30],
                "tone": str(aurora_data.get("tone") or "teal"),
            },
            {
                "key": "kp_peak",
                "label": "12h 峰值 Kp",
                "value": f"{peak_kp:.1f}",
                "unit": "",
                "delta": f"{scale} {label}"[:30],
                "tone": "danger" if peak_kp >= 7.0 else "teal",
            },
            {
                "key": "kp_24h",
                "label": "24h 峰值 Kp",
                "value": f"{float(aurora_data.get('peak_kp_24h') or peak_kp):.1f}",
                "unit": "",
                "delta": "未来3h步长"[:30],
                "tone": "accent",
            },
            {
                "key": "oval_lat",
                "label": "极光卵边界",
                "value": f"{vis.get('oval_lat', '--')}",
                "unit": "°N",
                "delta": f"本地 {vis.get('abs_lat', '--')}°"[:30],
                "tone": "indigo",
            },
            {
                "key": "solar_flare",
                "label": "太阳耀斑(R)",
                "value": str(flare.get("r_scale") or "R0"),
                "unit": "",
                "delta": f"最新 {flare.get('latest_class', '--')} · {flare.get('s_scale', 'S0')}"[:30],
                "tone": "danger" if flare.get("is_major_flare") else "warning" if str(flare.get("r_scale") or "R0") != "R0" else "neutral",
            },
        ]
        aurora_history = [{"value": float(x.get("kp") or 0.0)} for x in (aurora_data.get("timeline") or [])]
        aurora_timeline = [
            {
                "time": str(x.get("label_cst") or ""),
                "title": f"Kp {x.get('kp', 0):.1f} · {x.get('scale', 'G0')}",
                "detail": "地磁暴活跃期" if float(x.get("kp") or 0) >= 5.0 else "地磁平稳期",
                "tone": "danger" if float(x.get("kp") or 0) >= 7.0 else ("teal" if float(x.get("kp") or 0) >= 5.0 else "neutral"),
            }
            for x in (aurora_data.get("timeline") or [])[:4]
        ]
        progress_block = {
            "type": "progress",
            "label": f"NOAA 地磁暴强度 · {scale} {label} (Kp {peak_kp:.1f}/9.0)"[:80],
            "percent": max(8, min(100, int(round((peak_kp / 9.0) * 100)))),
            "status": f"{vis.get('chance', '')} · {vis.get('cloud_note') or vis.get('hint', '')}"[:48],
            "tone": str(aurora_data.get("tone") or "teal"),
        }
        top_spots = aurora_data.get("national_best_spots") or []
        spots_copy = (
            "\n全国最佳极光观测地："
            + "、".join(f"{s['name']}({s['chance']})" for s in top_spots[:3])
            if top_spots else ""
        )
        copy_text = (
            f"【{city_name} NOAA 地磁暴与极光监测】{scale} {label}\n"
            f"实测 Kp：{cur_kp:.1f} | 未来 12h 峰值 Kp：{peak_kp:.1f}\n"
            f"可视研判：{vis.get('chance', '')}（{vis.get('hint', '')}）"
            + spots_copy
        )

        is_storm = peak_kp >= float(self.config.get("aurora_kp_threshold") or 6.0)
        payload: dict[str, Any] = {
            **self._channel_fields("aurora"),
            "thread": "地磁暴与极光",
            "title": f"🌌 {scale} {label} (Kp {peak_kp:.1f}) · {city_name}",
            "subtitle": f"{vis.get('chance', '地磁监测')} · 实测 Kp {cur_kp:.1f}",
            "summary": f"NOAA SWPC 监测到 {scale} {label}（12h 峰值 Kp {peak_kp:.1f}），{vis.get('chance', '')}，{vis.get('hint', '')}"[:260],
            "tags": ["地磁极光", scale, f"Kp{peak_kp:.1f}", city_name],
            "tone": str(aurora_data.get("tone") or "teal"),
            "card_mode": "process",
            "card_state": "live",
            "hide_after": 3600,
            "complete_ttl": 43200,
            "stale_after": 21600,
            "pinned": is_storm,
            "notify": self._resolve_notify_level("aurora", "critical" if peak_kp >= 8.0 else ("timeSensitive" if is_storm else "active"), notify)[0],
            "level": self._resolve_notify_level("aurora", "critical" if peak_kp >= 8.0 else ("timeSensitive" if is_storm else "active"), notify)[1],
            "blocks": [
                {"type": "metrics", "items": metrics_items},
                progress_block,
                html_block,
                *([{"type": "timeline", "items": aurora_timeline}] if aurora_timeline else []),
            ],
            "history": aurora_history,
            "actions": self._build_actions(city, copy_text),
            "source": "astrocast",
        }
        if aurora_data.get("ends_at"):
            payload["ends_at"] = aurora_data["ends_at"]
        return payload

    async def push_aurora_card(
        self,
        city: dict[str, Any],
        notify: bool = True,
        force_preview: bool = False,
    ) -> dict[str, Any]:
        """拉取 NOAA SWPC Kp 数据并在达到阈值时推送地磁极光卡至 Poster（weather/aurora）。"""
        avg_night_cloud = None
        if self.weather_service is not None:
            try:
                wx = await self.weather_service.get_point_weather(city["lat"], city["lon"], name=city["name"])
                astro = self.astro_engine.evaluate_tonight(wx)
                avg_night_cloud = (astro.get("factors") or {}).get("avg_cloud_pct")
            except Exception:
                avg_night_cloud = None

        aurora_data = await self.aurora_engine.get_aurora_status(
            lat=float(city["lat"]),
            lon=float(city["lon"]),
            name=city["name"],
            avg_night_cloud=avg_night_cloud,
            force_refresh=force_preview,
        )
        peak_kp = float(aurora_data.get("peak_kp_12h") or 0.0)
        try:
            best_spots, flare_info = await asyncio.gather(
                self.aurora_engine.get_china_best_aurora_spots(peak_kp=peak_kp, top_k=5, force_refresh=force_preview),
                self.flare_engine.get_solar_flare_status(force_refresh=force_preview),
            )
            aurora_data["national_best_spots"] = best_spots
            aurora_data["solar_flare"] = flare_info
        except Exception:
            aurora_data.setdefault("national_best_spots", [])
            aurora_data.setdefault("solar_flare", {})
        kp_th = float(self.config.get("aurora_kp_threshold") or 6.0)
        major_flare = bool((aurora_data.get("solar_flare") or {}).get("is_major_flare"))

        if not force_preview and peak_kp < kp_th and not major_flare:
            return {
                "ok": True,
                "skipped": True,
                "peak_kp": peak_kp,
                "city": city["name"],
                "detail": f"当前/12h 峰值 Kp {peak_kp:.1f} < 阈值 {kp_th:.1f}，地磁平静静默跳过",
            }
        aurora_auto_lvl = "critical" if peak_kp >= 8.0 else ("timeSensitive" if peak_kp >= kp_th else "active")
        if not force_preview and self._should_skip_scheduled_push("aurora", level=aurora_auto_lvl):
            return {"ok": True, "skipped": True, "peak_kp": peak_kp, "city": city["name"], "detail": "当前处于推送时间段外，已按策略跳过"}

        card_key = f"gfs-aurora-{_slug(city['name'])}"
        payload = self.build_aurora_payload(city, aurora_data, notify=notify)
        async with httpx.AsyncClient(timeout=httpx.Timeout(18.0, connect=8.0)) as client:
            await self._ensure_root_channel_icon(client)
            url = f"{self.config['server_url']}/api/v1/cards/{card_key}"
            resp = await client.put(url, headers=self._headers(), json=payload)
            ok = resp.status_code in (200, 201)
            detail = f"HTTP {resp.status_code} ({aurora_data.get('peak_scale')} Kp {peak_kp:.1f})" if ok else f"HTTP {resp.status_code}: {resp.text[:120]}"
            self._record_log("地磁极光", city["name"], ok, detail)
            return {"ok": ok, "status": resp.status_code, "peak_kp": peak_kp, "card_key": card_key, "city": city["name"], "detail": detail}

    def build_scenic_payload(
        self,
        scenic_data: dict[str, Any],
        notify: bool = True,
    ) -> dict[str, Any]:
        """构建全国自然奇观（高山云海 / 日照金山 / 雾凇 / 赏雪）Poster 进程卡（weather/scenic）。"""
        t_date = str(scenic_data.get("target_date") or "")
        lead_kind = str(scenic_data.get("lead_kind") or "云海")
        lead_spot = str(scenic_data.get("lead_spot") or "全国名山")
        peak_score = int(scenic_data.get("peak_score") or 0)
        cs_top = (scenic_data.get("cloud_sea_top5") or [{}])[0]
        gp_top = (scenic_data.get("golden_peak_top5") or [{}])[0]
        rime_top = (scenic_data.get("rime_top5") or [{}])[0]
        snow_top = (scenic_data.get("snow_top5") or [{}])[0]
        local_cities = scenic_data.get("local_cities") or []
        html_block = build_scenic_html_block(scenic_data)

        metrics_items = []
        if local_cities:
            lc0 = local_cities[0]
            metrics_items.append({
                "key": "local_scenic",
                "label": f"📍 {str(lc0.get('name') or '本地')[:6]}本地",
                "value": str(lc0.get("best_score", 0)),
                "unit": "分",
                "delta": f"{lc0.get('best_kind', '云海')} · 雾凇{lc0.get('rime_score', 0)}"[:30],
                "tone": "accent",
            })
        metrics_items.extend([
            {
                "key": "cs_top",
                "label": "☁️ 云海榜首",
                "value": str(cs_top.get("cloud_sea_score", "--")),
                "unit": "分",
                "delta": str(cs_top.get("name") or "--")[:30],
                "tone": "teal",
            },
            {
                "key": "gp_top",
                "label": "🏔️ 金山榜首",
                "value": str(gp_top.get("golden_peak_score", "--")),
                "unit": "分",
                "delta": str(gp_top.get("name") or "--")[:30],
                "tone": "warning",
            },
        ])
        if rime_top.get("name"):
            metrics_items.append({
                "key": "rime_top",
                "label": "❄️ 雾凇榜首",
                "value": str(rime_top.get("rime_score", "--")),
                "unit": "分",
                "delta": str(rime_top.get("name"))[:30],
                "tone": "indigo",
            })
        if snow_top.get("name"):
            metrics_items.append({
                "key": "snow_top",
                "label": "🎿 赏雪榜首",
                "value": str(snow_top.get("snow_score", "--")),
                "unit": "分",
                "delta": f"{snow_top.get('name')} {snow_top.get('snow_depth_cm', 0)}cm"[:30],
                "tone": "purple",
            })

        progress_block = {
            "type": "progress",
            "label": f"{t_date[5:]}晨全国奇观指数 · 领衔：{lead_spot} ({lead_kind} {peak_score}分)"[:80],
            "percent": max(15, min(100, peak_score)),
            "status": f"云海{cs_top.get('cloud_sea_score', 0)} · 金山{gp_top.get('golden_peak_score', 0)}" + (f" · 雾凇{rime_top.get('rime_score', 0)}" if rime_top.get("name") else ""),
            "tone": "warning" if peak_score >= 85 else "teal",
        }
        copy_lines = [f"【{t_date} 全国自然奇观最佳观赏地 Top 5】"]
        if local_cities:
            lc0 = local_cities[0]
            copy_lines.append(
                f"📍 {lc0['name']}本地：云海 {lc0['cloud_sea_score']}分 · 雾凇 {lc0['rime_score']}分 · 赏雪 {lc0['snow_score']}分"
            )
        if scenic_data.get("cloud_sea_top5"):
            copy_lines.append("☁️ 云海：" + "、".join(f"{x['name']}({x['cloud_sea_score']}分)" for x in scenic_data["cloud_sea_top5"][:3]))
        if scenic_data.get("golden_peak_top5"):
            copy_lines.append("🏔️ 日照金山：" + "、".join(f"{x['name']}({x['golden_peak_score']}分)" for x in scenic_data["golden_peak_top5"][:3]))
        if scenic_data.get("rime_top5"):
            copy_lines.append("❄️ 雾凇：" + "、".join(f"{x['name']}({x['rime_score']}分)" for x in scenic_data["rime_top5"][:3]))
        if scenic_data.get("snow_top5"):
            copy_lines.append("🎿 赏雪：" + "、".join(f"{x['name']}({x['snow_score']}分)" for x in scenic_data["snow_top5"][:3]))

        scenic_timeline = [
            {"time": f"{t_date[5:]} 05:30", "title": "雾凇挂霜黄金窗", "detail": f"榜首：{rime_top.get('name', '暂无')} ({rime_top.get('rime_reason', '低温高湿')})" if rime_top.get("name") else "低温微风时段", "tone": "indigo"},
            {"time": f"{t_date[5:]} {gp_top.get('sunrise', '07:15')}", "title": "日照金山日出窗口", "detail": f"榜首：{gp_top.get('name', '--')} ({gp_top.get('golden_peak_score', 0)}分 · {gp_top.get('golden_peak_reason', '')})", "tone": "warning"},
            {"time": f"{t_date[5:]} 07:00~09:30", "title": "高山云海鼎盛窗", "detail": f"榜首：{cs_top.get('name', '--')} ({cs_top.get('cloud_sea_score', 0)}分 · {cs_top.get('cloud_sea_reason', '')})", "tone": "teal"},
            {"time": f"{t_date[5:]} 10:30", "title": "晨间奇观窗口收尾", "detail": "气温升高云海渐散，卡片自动隐藏", "tone": "neutral"},
        ]
        scenic_actions: list[dict[str, Any]] = []
        pub_url = str(self.config.get("gfs_public_url") or "").strip().rstrip("/")
        if pub_url:
            scenic_actions.append({"type": "open_url", "label": "打开 GFS 实况看板", "url": pub_url, "tone": "accent"})
        scenic_actions.append({"type": "copy", "label": "复制全国奇观榜", "value": "\n".join(copy_lines), "tone": "neutral"})

        payload: dict[str, Any] = {
            **self._channel_fields("scenic"),
            "thread": "全国奇观榜单",
            "title": f"🏔️ 全国奇观榜 · {lead_spot}{lead_kind} {peak_score}分",
            "subtitle": f"{t_date[5:]}晨优选 · 云海 / 日照金山" + (" / 雾凇赏雪" if scenic_data.get("has_winter_scenic") else ""),
            "summary": "；".join(copy_lines[1:])[:260],
            "tags": ["奇观景观", lead_kind, lead_spot, f"{peak_score}分"],
            "tone": "warning" if peak_score >= 85 else "teal",
            "card_mode": "process",
            "card_state": "live",
            "hide_after": 3600,
            "complete_ttl": 43200,
            "stale_after": 28800,
            "pinned": False,
            "notify": self._resolve_notify_level("scenic", "active", notify)[0],
            "level": self._resolve_notify_level("scenic", "active", notify)[1],
            "blocks": [
                {"type": "metrics", "items": metrics_items},
                progress_block,
                html_block,
                {"type": "timeline", "items": scenic_timeline},
            ],
            "actions": scenic_actions,
            "source": "astrocast",
        }
        if scenic_data.get("ends_at"):
            payload["ends_at"] = scenic_data["ends_at"]
        return payload

    async def push_scenic_card(
        self,
        city: dict[str, Any] | None = None,
        notify: bool = True,
        force_preview: bool = False,
    ) -> dict[str, Any]:
        """批量评估全国高山云海 / 日照金山 / 雾凇 / 赏雪 + 当前订阅城市本地指数并推送至 Poster（weather/scenic）。"""
        scenic_data = await self.scenic_engine.get_national_scenic_forecast(top_k=5, force_refresh=force_preview)

        # 补充当前订阅城市的本地云海 / 雾凇 / 赏雪观看指数
        local_targets = [city] if city else (self.subs_loader() or [])[:3]
        local_list: list[dict[str, Any]] = []
        if self.weather_service is not None and local_targets:
            for c in local_targets[:3]:
                try:
                    wx = await self.weather_service.get_point_weather(c["lat"], c["lon"], name=c["name"])
                    local_list.append(evaluate_local_city_scenic(c, wx, scenic_data=scenic_data))
                except Exception:
                    continue
        scenic_data = {**scenic_data, "local_cities": local_list}

        peak_score = int(scenic_data.get("peak_score") or 0)
        threshold = int(self.config.get("scenic_threshold") or 70)

        if not force_preview and peak_score < threshold:
            return {
                "ok": True,
                "skipped": True,
                "score": peak_score,
                "city": "全国奇观",
                "detail": f"最高奇观评分 {peak_score} < 阈值 {threshold}，静默跳过",
            }

        card_key = "gfs-scenic-china-top5"
        payload = self.build_scenic_payload(scenic_data, notify=notify)
        async with httpx.AsyncClient(timeout=httpx.Timeout(18.0, connect=8.0)) as client:
            await self._ensure_root_channel_icon(client)
            url = f"{self.config['server_url']}/api/v1/cards/{card_key}"
            resp = await client.put(url, headers=self._headers(), json=payload)
            ok = resp.status_code in (200, 201)
            detail = f"HTTP {resp.status_code} ({scenic_data.get('lead_spot')} {peak_score}分)" if ok else f"HTTP {resp.status_code}: {resp.text[:120]}"
        self._record_log("全国奇观", str(scenic_data.get("lead_spot") or "全国"), ok, detail)
        return {"ok": ok, "status": resp.status_code, "score": peak_score, "card_key": card_key, "city": "全国奇观", "detail": detail}

    async def push_station_pass_card(
        self,
        city: dict[str, Any],
        notify: bool = True,
        force_preview: bool = False,
    ) -> dict[str, Any]:
        """计算并推送天宫 CSS / 国际空间站 ISS 肉眼过境提醒卡至 Poster（weather/astro）。"""
        wx = None
        if self.weather_service is not None:
            try:
                wx = await self.weather_service.get_point_weather(city["lat"], city["lon"], name=city["name"])
            except Exception:
                wx = None
        min_elev = float(self.config.get("station_min_elev") or 35)
        passes, china_passes = await asyncio.gather(
            self.station_engine.get_visible_passes(
                float(city["lat"]), float(city["lon"]), min_elev=min_elev, hours=48, wx=wx, force_refresh=force_preview
            ),
            self.station_engine.get_china_station_passes(hours=48, min_elev=30.0, force_refresh=force_preview),
        )
        clear_passes = [p for p in passes if p.get("clear_sky")]
        if not force_preview and not clear_passes:
            return {"ok": True, "skipped": True, "city": city["name"], "detail": "未来 48h 无高仰角晴空过境，静默跳过"}

        top_p = (clear_passes or passes or [None])[0]
        css_cn = china_passes.get("css") or []
        iss_cn = china_passes.get("iss") or []
        html_block = build_station_pass_html_block(passes, city["name"], wx=wx, china_passes=china_passes)
        title = (
            f"🛰️ 天宫 & ISS 空间站过境 · {city['name']} {top_p['start_cst']} ({top_p['code']} {top_p['max_elev']}°)"
            if top_p else "🛰️ 天宫 & ISS 空间站过境 · 国内 48h 观测排期"
        )
        subtitle = (
            f"主推 {top_p['name']} · {top_p['start_dir']}→{top_p['peak_dir']}→{top_p['end_dir']} · {top_p['est_mag']}等 · 含国内 48h 排期"
            if top_p else f"{city['name']}暂无高仰角过境 · 天宫 {len(css_cn)} 城 / ISS {len(iss_cn)} 城可见"
        )
        cur_wx = (wx or {}).get("current") or {}
        st_metrics = (
            [
                {"key": "st_elev", "label": "最高仰角", "value": str(top_p["max_elev"]), "unit": "°", "delta": f"过顶方位 {top_p['peak_dir']}", "tone": "indigo"},
                {"key": "st_mag", "label": "肉眼星等", "value": str(top_p["est_mag"]), "unit": "等", "delta": "极亮肉眼可见" if float(top_p["est_mag"]) <= -1.0 else "肉眼清晰可见", "tone": "warning"},
                {"key": "st_dur", "label": "可见时长", "value": str(top_p["duration_min"]), "unit": "分", "delta": f"{top_p['start_cst'][6:]}~{top_p['end_cst']}", "tone": "accent"},
                {"key": "st_cloud", "label": "过境云量", "value": str(top_p["cloud_pct"] if top_p.get("cloud_pct") is not None else cur_wx.get("cloud", "--")), "unit": "%", "delta": "晴空极佳" if top_p.get("clear_sky") else "注意云隙", "tone": "success" if top_p.get("clear_sky") else "neutral"},
            ]
            if top_p else [
                {"key": "st_cnt", "label": "48h 可见次数", "value": "0", "unit": "次", "delta": f"仰角门槛 ≥{int(min_elev)}°", "tone": "neutral"},
                {"key": "st_cloud", "label": "当地云量", "value": str(cur_wx.get("cloud", "--")), "unit": "%", "delta": str(cur_wx.get("weather_text", "--")), "tone": "accent"},
            ]
        )
        blocks_st: list[dict[str, Any]] = [{"type": "metrics", "items": st_metrics}]
        if top_p:
            now_c = datetime.now(CST)
            mins_left = 60.0
            try:
                mins_left = max(0.0, (datetime.fromisoformat(top_p["start_iso"]) - now_c).total_seconds() / 60.0)
            except Exception:
                pass
            pct_st = max(12, min(95, int(round((1.0 - min(mins_left, 1440.0) / 1440.0) * 80 + 12))))
            eta_lbl = f"约 {int(mins_left // 60)}h {int(mins_left % 60)}m 后过境" if mins_left >= 60 else f"约 {int(mins_left)} 分钟后过境"
            blocks_st.append({
                "type": "progress",
                "label": f"{top_p['name']} · {city['name']} 过境倒计时 ({top_p['start_cst']})"[:80],
                "percent": pct_st,
                "status": f"{eta_lbl} · {top_p['start_dir']}→{top_p['end_dir']}"[:48],
                "tone": "indigo",
            })
        blocks_st.append(html_block)
        if top_p:
            blocks_st.append({
                "type": "timeline",
                "items": [
                    {"time": top_p["start_cst"], "title": f"从{top_p['start_dir']}地平线出现", "detail": "仰角升至 12° 以上，亮度渐增", "tone": "accent"},
                    {"time": f"{top_p['start_cst'][:6]}{top_p['peak_cst']}", "title": f"过顶{top_p['peak_dir']}最高仰角 {top_p['max_elev']}°", "detail": f"最佳拍摄时刻，估算星等 {top_p['est_mag']} 等", "tone": "indigo"},
                    {"time": f"{top_p['start_cst'][:6]}{top_p['end_cst']}", "title": f"向{top_p['end_dir']}方向落下/入影", "detail": "过境结束 15 分钟后卡片自动隐藏", "tone": "neutral"},
                ],
            })
        cn_extra = ""
        if css_cn:
            cn_extra += "\n🇨🇳天宫国内过境：" + "、".join(f"{x['city']}({x['start_cst']} 仰角{x['max_elev']}°)" for x in css_cn[:3])
        if iss_cn:
            cn_extra += "\n🛰️ISS国内过境：" + "、".join(f"{x['city']}({x['start_cst']} 仰角{x['max_elev']}°)" for x in iss_cn[:3])
        copy_st = (
            f"【{city['name']} {top_p['name']}肉眼过境】{top_p['start_cst']} ~ {top_p['end_cst']}\n"
            f"轨迹：{top_p['start_dir']} → {top_p['peak_dir']}(最高仰角 {top_p['max_elev']}°) → {top_p['end_dir']}\n"
            f"亮度：{top_p['est_mag']} 等 · 时长约 {top_p['duration_min']} 分钟"
            + cn_extra
            if top_p else f"【{city['name']} 空间站过境】未来 48h 暂无高仰角可见过境。" + cn_extra
        )

        payload: dict[str, Any] = {
            **self._channel_fields("astro"),
            "thread": f"{city['name']}空间站过境",
            "title": title,
            "subtitle": subtitle,
            "summary": f"{title}，{subtitle}"[:260],
            "tags": ["空间站过境", city["name"], top_p["code"] if top_p else "CSS/ISS"],
            "tone": "indigo",
            "card_mode": "process",
            "card_state": "live",
            "hide_after": 1800,
            "complete_ttl": 21600,
            "pinned": bool(top_p),
            "notify": self._resolve_notify_level("station", "timeSensitive" if (top_p and top_p["max_elev"] >= 50) else "active", notify)[0],
            "level": self._resolve_notify_level("station", "timeSensitive" if (top_p and top_p["max_elev"] >= 50) else "active", notify)[1],
            "blocks": blocks_st,
            "actions": self._build_actions(city, copy_st),
            "source": "astrocast",
        }
        if top_p and top_p.get("ends_at"):
            payload["ends_at"] = top_p["ends_at"]

        card_key = f"gfs-station-{_slug(city['name'])}"
        async with httpx.AsyncClient(timeout=httpx.Timeout(18.0, connect=8.0)) as client:
            await self._ensure_root_channel_icon(client)
            url = f"{self.config['server_url']}/api/v1/cards/{card_key}"
            resp = await client.put(url, headers=self._headers(), json=payload)
            ok = resp.status_code in (200, 201)
            detail = f"HTTP {resp.status_code} ({len(passes)}次过境)" if ok else f"HTTP {resp.status_code}: {resp.text[:120]}"
        self._record_log("空间站过境", city["name"], ok, detail)
        return {"ok": ok, "status": resp.status_code, "count": len(passes), "card_key": card_key, "city": city["name"], "detail": detail}

    async def push_typhoon_card(
        self,
        city: dict[str, Any],
        notify: bool = True,
        force_preview: bool = False,
    ) -> dict[str, Any]:
        """巡检西北太平洋活跃台风并推送至 Poster（weather/storm）。"""
        ty_data = await self.typhoon_engine.get_active_typhoons(
            ref_lat=float(city["lat"]), ref_lon=float(city["lon"]), force_refresh=force_preview
        )
        typhoons = ty_data.get("typhoons") or []
        ty_alert_km = float(self.config.get("typhoon_alert_km") or 1500.0)
        near_ty = [t for t in typhoons if float(t.get("distance_km") or 9999) <= ty_alert_km]
        if not force_preview and not near_ty:
            return {"ok": True, "skipped": True, "city": city["name"], "detail": f"西北太平洋 {int(ty_alert_km)}km 内无活跃台风"}
        ty_auto_lvl = "critical" if (typhoons and float(typhoons[0].get("distance_km") or 9999) <= 600.0) else "timeSensitive"
        if not force_preview and self._should_skip_scheduled_push("typhoon", level=ty_auto_lvl):
            return {"ok": True, "skipped": True, "city": city["name"], "detail": "当前处于推送时间段外，已按策略跳过"}

        wx = None
        if self.weather_service is not None:
            try:
                wx = await self.weather_service.get_point_weather(city["lat"], city["lon"], name=city["name"])
            except Exception:
                wx = None
        cur_wx = (wx or {}).get("current") or {}
        ty_html = build_typhoon_html_block(ty_data, city["name"], wx=wx)

        if typhoons:
            t0 = typhoons[0]
            dist0 = int(round(float(t0["distance_km"])))
            title = f"🌪️ {t0['grade']} {t0['name']} · 距{city['name']} {dist0}km"
            subtitle = f"最大风速 {t0['wind_ms']} m/s · {t0['impact']}"
            level = "critical" if dist0 <= 600 else "timeSensitive"
            tone = "danger" if dist0 <= 600 else "warning"
            alert_pct = max(15, min(98, int(round((1.0 - min(dist0, 2000) / 2000.0) * 90 + 8))))
            prog_status = f"{t0['grade']} {t0['name']} · {t0['impact']}"[:48]
            ty_metrics = [
                {"key": "ty_cnt", "label": "活跃台风", "value": str(len(typhoons)), "unit": "个", "delta": t0["name"][:20], "tone": tone},
                {"key": "ty_dist", "label": f"距{city['name']}", "value": str(dist0), "unit": "km", "delta": t0["grade"], "tone": tone},
                {"key": "ty_wind", "label": "中心最大风", "value": str(t0["wind_ms"]), "unit": "m/s", "delta": f"{t0['lat']}°N {t0['lon']}°E", "tone": "danger"},
                {"key": "local_p", "label": "本地气压", "value": str(cur_wx.get("pressure_msl", "--")), "unit": "hPa", "delta": f"风 {cur_wx.get('wind_speed', '--')}m/s", "tone": "accent"},
            ]
        else:
            title = f"🌪️ 西北太平洋台风监测 · 当前四海区平静"
            subtitle = f"参考城市 {city['name']} · 实时气压 {cur_wx.get('pressure_msl', '--')} hPa · 风速 {cur_wx.get('wind_speed', '--')} m/s"
            level = "active" if notify else "passive"
            tone = "teal"
            alert_pct = 5
            prog_status = "南海 / 东海 / 台湾以东 / 菲东洋面均无编号台风"
            ty_metrics = [
                {"key": "ty_cnt", "label": "活跃台风", "value": "0", "unit": "个", "delta": "西北太平洋平静", "tone": "success"},
                {"key": "ty_dist", "label": "警戒态势", "value": "安全", "unit": "", "delta": "1500km 内无气旋", "tone": "teal"},
                {"key": "local_wind", "label": f"{city['name']}风速", "value": str(cur_wx.get("wind_speed", "--")), "unit": "m/s", "delta": f"阵风 {cur_wx.get('wind_gusts', '--')}m/s", "tone": "accent"},
                {"key": "local_p", "label": "本地气压", "value": str(cur_wx.get("pressure_msl", "--")), "unit": "hPa", "delta": str(cur_wx.get("weather_text", "--")), "tone": "indigo"},
            ]

        ty_progress = {
            "type": "progress",
            "label": f"台风警戒圈逼近度（参考：{city['name']} · 1500km 关注 / 600km 警戒）"[:80],
            "percent": alert_pct,
            "status": prog_status,
            "tone": tone,
        }
        copy_ty = f"【{title}】\n{subtitle}\n监测时间：{ty_data.get('checked_at', '')}"

        payload: dict[str, Any] = {
            **self._channel_fields("storm"),
            "thread": "台风实时追踪",
            "title": title,
            "subtitle": subtitle,
            "summary": f"{title}，{subtitle}"[:260],
            "tags": ["台风追踪", city["name"], "活跃警戒" if typhoons else "海域平静"],
            "tone": tone,
            "card_mode": "process",
            "card_state": "live",
            "stale_after": 21600,
            "notify": self._resolve_notify_level("typhoon", level if level != "passive" else "active", notify)[0],
            "level": self._resolve_notify_level("typhoon", level if level != "passive" else "active", notify)[1],
            "blocks": [
                {"type": "metrics", "items": ty_metrics},
                ty_progress,
                ty_html,
            ],
            "actions": self._build_actions(city, copy_ty),
            "source": "astrocast",
        }
        card_key = "gfs-typhoon-wnp"
        async with httpx.AsyncClient(timeout=httpx.Timeout(18.0, connect=8.0)) as client:
            await self._ensure_root_channel_icon(client)
            url = f"{self.config['server_url']}/api/v1/cards/{card_key}"
            resp = await client.put(url, headers=self._headers(), json=payload)
            ok = resp.status_code in (200, 201)
            detail = f"HTTP {resp.status_code} ({len(typhoons)}个台风)" if ok else f"HTTP {resp.status_code}: {resp.text[:120]}"
        self._record_log("台风追踪", city["name"], ok, detail)
        return {"ok": ok, "status": resp.status_code, "active_count": len(typhoons), "card_key": card_key, "city": city["name"], "detail": detail}

    def build_quake_payload(
        self,
        city: dict[str, Any],
        quake_data: dict[str, Any],
        notify: bool = True,
        bypass_window: bool = False,
    ) -> dict[str, Any]:
        """构建地震速报 + 中国（含港澳台）实时地震活动 Poster 看板卡（weather/quake）。"""
        city_name = str(city.get("name") or quake_data.get("location_name") or "城市")
        focal = quake_data.get("focal_quake")
        china_events = quake_data.get("china_hmt_events") or []
        html_block = build_quake_html_block(quake_data, city_name=city_name)

        if focal:
            mag = float(focal["magnitude"])
            dist = int(round(float(focal.get("distance_km") or 0)))
            title = f"🌋 {focal['location']} M{mag:.1f} · 距{city_name} {dist}km"
            subtitle = f"{focal.get('region_tag', '')} · 深度 {focal.get('depth_km', '--')}km · 预估 {focal.get('local_intensity', 0)} 度（{focal.get('local_feel', '')}）"
            auto_level = "critical" if focal.get("is_critical") else ("timeSensitive" if focal.get("is_alert_trigger") else "active")
            tone = str(focal.get("mag_tone") or "warning")
            q_metrics = [
                {"key": "q_mag", "label": "焦点震级", "value": f"M{mag:.1f}", "unit": "", "delta": str(focal.get("region_tag") or "")[:20], "tone": tone},
                {"key": "q_depth", "label": "震源深度", "value": f"{focal.get('depth_km', '--')}", "unit": "km", "delta": str(focal.get("status") or "速报")[:20], "tone": "indigo"},
                {"key": "q_dist", "label": f"距{city_name}", "value": str(dist), "unit": "km", "delta": f"预估 {focal.get('local_intensity', 0)} 度"[:20], "tone": str(focal.get("feel_tone") or "neutral")},
                {"key": "q_cn24", "label": "中国(含港澳台)", "value": str(quake_data.get("china_24h_count", 0)), "unit": "次/24h", "delta": f"港澳台 {quake_data.get('hmt_24h_count', 0)} 次"[:20], "tone": "accent"},
            ]
            prog_pct = max(8, min(100, int(round((min(8.5, mag) / 8.5) * 100))))
            q_progress = {
                "type": "progress",
                "label": f"震级与本地震感评估 · {focal['location']} (M{mag:.1f})"[:80],
                "percent": prog_pct,
                "status": f"{focal.get('local_feel', '')} · 24h国内{quake_data.get('china_24h_count', 0)}次"[:48],
                "tone": tone,
            }
        else:
            title = f"🌋 中国（含港澳台）地震监测 · 暂无最新震情"
            subtitle = f"参考城市 {city_name} · 双源监测 CENC + USGS"
            auto_level = "active"
            tone = "teal"
            q_metrics = [
                {"key": "q_cn24", "label": "中国(含港澳台)", "value": "0", "unit": "次/24h", "delta": "监测正常", "tone": "success"},
            ]
            q_progress = {"type": "progress", "label": "CENC + USGS 双源实时监测", "percent": 10, "status": "当前无显著地震活动", "tone": "teal"}

        q_timeline = [
            {
                "time": str(ev.get("time_cst") or "")[5:16],
                "title": f"[{ev.get('region_tag', '中国')}] {ev['location']} M{ev['magnitude']:.1f}",
                "detail": f"深度 {ev.get('depth_km', '--')}km · 距{city_name} {int(round(float(ev.get('distance_km') or 0)))}km · {ev.get('local_feel', '')}",
                "tone": str(ev.get("mag_tone") or "accent"),
            }
            for ev in china_events[:4]
        ]

        eff_notify, eff_level = self._resolve_notify_level("quake", auto_level, notify, bypass_window=bypass_window)
        copy_lines = [f"【{title}】", subtitle]
        if china_events:
            copy_lines.append("中国(含港澳台)近期活动：" + "；".join(f"{e['time_cst'][5:16]} {e['location']} M{e['magnitude']}" for e in china_events[:4]))

        blocks: list[dict[str, Any]] = [
            {"type": "metrics", "items": q_metrics},
            q_progress,
            html_block,
        ]
        if q_timeline:
            blocks.append({"type": "timeline", "items": q_timeline})

        return {
            **self._channel_fields("quake"),
            "thread": "地震速报与港澳台活动",
            "title": title,
            "subtitle": subtitle,
            "summary": f"{title}，{subtitle}"[:260],
            "tags": ["地震速报", "中国含港澳台", city_name] + ([f"M{focal['magnitude']:.1f}"] if focal else []),
            "tone": tone,
            "card_mode": "persistent",
            "card_state": "live",
            "stale_after": 21600,
            "pinned": bool(focal and focal.get("is_critical")),
            "notify": eff_notify,
            "level": eff_level,
            "blocks": blocks,
            "actions": self._build_actions(city, "\n".join(copy_lines)),
            "source": "astrocast",
        }

    async def push_quake_card(
        self,
        city: dict[str, Any],
        notify: bool = True,
        force_preview: bool = False,
    ) -> dict[str, Any]:
        """拉取 CENC + USGS 实时地震并推送至 Poster（weather/quake），包含中国港澳台实时活动列表。"""
        quake_data = await self.quake_engine.get_earthquake_monitor(
            lat=float(city["lat"]),
            lon=float(city["lon"]),
            name=city["name"],
            cfg=self.config,
            force_refresh=force_preview,
        )
        focal = quake_data.get("focal_quake")
        triggered = quake_data.get("triggered_events") or []

        if not force_preview and notify:
            if not triggered:
                return {"ok": True, "skipped": True, "city": city["name"], "detail": "无达到阈值的最新地震事件"}
            top_ev = triggered[0]
            auto_lvl = "critical" if top_ev.get("is_critical") else "timeSensitive"
            if self._should_skip_scheduled_push("quake", level=auto_lvl):
                return {"ok": True, "skipped": True, "city": city["name"], "detail": "当前处于推送时间段外，已按策略跳过"}

        card_key = "gfs-quake-monitor"
        payload = self.build_quake_payload(city, quake_data, notify=notify, bypass_window=force_preview)
        async with httpx.AsyncClient(timeout=httpx.Timeout(18.0, connect=8.0)) as client:
            await self._ensure_root_channel_icon(client)
            url = f"{self.config['server_url']}/api/v1/cards/{card_key}"
            resp = await client.put(url, headers=self._headers(), json=payload)
            ok = resp.status_code in (200, 201)
            f_tag = f"{focal['location']} M{focal['magnitude']:.1f}" if focal else "监测正常"
            detail = f"HTTP {resp.status_code} ({f_tag})" if ok else f"HTTP {resp.status_code}: {resp.text[:120]}"
        self._record_log("地震速报", city["name"], ok, detail)
        return {
            "ok": ok,
            "status": resp.status_code,
            "card_key": card_key,
            "city": city["name"],
            "focal_id": focal["id"] if focal else "",
            "latest_china_id": (quake_data.get("china_hmt_events") or [{}])[0].get("id", ""),
            "detail": detail,
        }

    async def trigger_manual_push(self, kind: str = "all", city: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.is_configured():
            raise ValueError("请先在偏好设置中填写 Poster 服务地址与推送密钥")

        subs = self.subs_loader()
        targets = [city] if city else (subs if subs else [{"name": "北京", "lat": 39.9042, "lon": 116.4074}])
        results: list[dict[str, Any]] = []

        if kind in ("live_card", "all"):
            for c in targets[:6]:
                results.append(await self.push_live_card(c, notify=(kind == "live_card")))
        if kind in ("daily_brief", "all"):
            for c in targets[:4]:
                results.append(await self.push_daily_brief(c, slot_label="天气简报"))
        if kind in ("alert_test", "all"):
            results.append(await self.push_alerts_for_city(targets[0], force_preview=True))
        if kind in ("gfs_bulletin", "all"):
            results.append(await self.push_gfs_bulletin(notify=(kind == "gfs_bulletin")))
        if kind in ("glow", "all"):
            for c in targets[:4]:
                results.append(await self.push_glow_card(c, focus_kind="sunset", day_index=0, notify=(kind == "glow"), force_preview=True))
        if kind in ("astro", "all"):
            for c in targets[:4]:
                results.append(await self.push_astro_card(c, notify=(kind == "astro"), force_preview=True))
        if kind in ("aurora", "all"):
            results.append(await self.push_aurora_card(targets[0], notify=(kind == "aurora"), force_preview=True))
        if kind in ("scenic", "all"):
            results.append(await self.push_scenic_card(city=city, notify=(kind == "scenic"), force_preview=True))
        if kind in ("station", "all"):
            results.append(await self.push_station_pass_card(targets[0], notify=(kind == "station"), force_preview=True))
        if kind in ("typhoon", "all"):
            results.append(await self.push_typhoon_card(targets[0], notify=(kind == "typhoon"), force_preview=True))
        if kind in ("quake", "all"):
            results.append(await self.push_quake_card(targets[0], notify=(kind == "quake"), force_preview=True))
        if kind in ("storm_tracker", "all"):
            st_res = await self.scan_and_push_storms(city=city, force_notify=(kind == "storm_tracker"), force_refresh=(kind == "storm_tracker"))
            results.extend(st_res.get("results") or [])
            if kind == "storm_tracker" and not results:
                return {
                    "ok": True,
                    "sent": 0,
                    "succeeded": 0,
                    "active_count": 0,
                    "detail": "未来 15 天暂无达到阈值的重大恶劣天气过程",
                    "results": [],
                }

        ok_cnt = sum(1 for r in results if r.get("ok"))
        return {"ok": ok_cnt == len(results) and len(results) > 0, "sent": len(results), "succeeded": ok_cnt, "results": results}

    async def scheduler_tick(self) -> None:
        """每 60 秒轮询一次，按用户配置的策略自动触发实时卡刷新、早晚报、突变告警与 GFS 周期快报。"""
        if not self.config.get("enabled") or not self.is_configured():
            return
        if self._lock.locked():
            return

        async with self._lock:
            subs = self.subs_loader()
            if not subs:
                return

            now_cst = datetime.now(CST)
            now_ts = now_cst.timestamp()
            today_str = now_cst.strftime("%Y-%m-%d")
            hm_str = now_cst.strftime("%H:%M")

            # 1. 常驻实时卡静默刷新 + 自动突变告警扫描
            interval_s = max(10, int(self.config.get("live_card_interval_min") or 30)) * 60
            if now_ts - float(self.state.get("last_live_card_ts") or 0.0) >= interval_s:
                self.state["last_live_card_ts"] = now_ts
                self._save_state()
                for c in subs[:8]:
                    if self.config.get("enable_live_card", True) and not self._should_skip_scheduled_push("live", now_cst=now_cst):
                        try:
                            await self.push_live_card(c, notify=False)
                        except Exception as exc:
                            logger.warning("Scheduled live_card failed for %s: %s", c["name"], exc)
                    if self.config.get("enable_alerts", True):
                        try:
                            await self.push_alerts_for_city(c, force_preview=False)
                        except Exception as exc:
                            logger.warning("Scheduled alert check failed for %s: %s", c["name"], exc)

            # 2. 每日早报 / 晚报定时推送
            if self.config.get("enable_daily_brief", True):
                slots = self.state.setdefault("last_brief_slots", {})
                for slot_key, time_cfg_key, label in [
                    ("morning", "morning_time", "早安天气简报"),
                    ("evening", "evening_time", "晚间天气简报"),
                ]:
                    target_hm = str(self.config.get(time_cfg_key) or "").strip()
                    if target_hm and hm_str == target_hm and slots.get(slot_key) != today_str:
                        slots[slot_key] = today_str
                        self._save_state()
                        if self._should_skip_scheduled_push("brief", now_cst=now_cst):
                            continue
                        for c in subs[:6]:
                            try:
                                await self.push_daily_brief(c, slot_label=label)
                            except Exception as exc:
                                logger.warning("Scheduled brief failed for %s: %s", c["name"], exc)

            # 3. GFS 新周期完成自动更新监控卡
            if self.config.get("enable_gfs_bulletin", True):
                meta = self.gfs_pipeline.get_status()
                run_id = meta.get("run_id") or ""
                if run_id and not meta.get("syncing") and len(meta.get("frames") or []) >= 9:
                    if self.state.get("last_gfs_run_pushed") != run_id and not self._should_skip_scheduled_push("gfs", now_cst=now_cst):
                        self.state["last_gfs_run_pushed"] = run_id
                        self._save_state()
                        try:
                            await self.push_gfs_bulletin(notify=False)
                        except Exception as exc:
                            logger.warning("Scheduled GFS bulletin failed: %s", exc)

            # 4. 未来 15 天恶劣天气过程跟踪（常规按 storm_interval_hours=3h 刷新；有过程进入 24h 临近/实况影响期自动加密至 60 分钟静默刷新）
            if self.config.get("enable_storm_tracker", True):
                base_storm_s = max(1, int(self.config.get("storm_interval_hours") or 3)) * 3600
                storm_imminent = bool(self.state.get("storm_imminent_active")) and self._module_silent_refresh_enabled("storm")
                storm_interval_s = min(base_storm_s, 3600) if storm_imminent else base_storm_s
                if now_ts - float(self.state.get("last_storm_scan_ts") or 0.0) >= storm_interval_s:
                    self.state["last_storm_scan_ts"] = now_ts
                    self._save_state()
                    any_imminent = False
                    for c in subs[:8]:
                        try:
                            active_tracks, actions = await self.storm_tracker.scan_city(c, self.config, force_refresh=True)
                            for tr in active_tracks:
                                if tr.get("status") == "active":
                                    any_imminent = True
                                else:
                                    fe = tr.get("focal_event") or {}
                                    st_iso = str(fe.get("start_time") or tr.get("start_time") or "")
                                    if len(st_iso) >= 16:
                                        try:
                                            dt_st = datetime.strptime(st_iso[:16], "%Y-%m-%dT%H:%M").replace(tzinfo=CST)
                                            if (dt_st - now_cst).total_seconds() <= 24 * 3600:
                                                any_imminent = True
                                        except Exception:
                                            pass
                            for act in actions:
                                closing = act["action"] == "close"
                                is_legacy_cleanup = closing and "合并" in str(act.get("notify_reason") or "")
                                tr_lvl = str(((act.get("track") or {}).get("overall") or {}).get("highest_level") or "active")
                                if not closing and self._should_skip_scheduled_push("storm", level=tr_lvl, now_cst=now_cst):
                                    continue
                                await self.push_storm_track_card(
                                    act["track"],
                                    notify=bool(act.get("notify")) and not closing,
                                    closing=closing,
                                    ttl_override=60 if is_legacy_cleanup else None,
                                )
                        except Exception as exc:
                            logger.warning("Scheduled 15d storm tracker failed for %s: %s", c["name"], exc)
                    if any_imminent != storm_imminent:
                        self.state["storm_imminent_active"] = any_imminent
                        self._save_state()

            # 5. 晚霞（日落前 90m 弹窗 + 活跃窗每 15m 静默刷新）& 朝霞（前晚 20:30 弹窗 + 次晨日出前 60m 起每 15m 静默刷新）
            if self.config.get("enable_glow", True) and not self._should_skip_scheduled_push("glow", now_cst=now_cst):
                glow_sent = self.state.setdefault("last_glow_sent", {})
                active_glow = self.state.setdefault("active_glow_cards", {})
                for c in subs[:6]:
                    try:
                        glow_data = await self.glow_engine.get_glow_forecast(float(c["lat"]), float(c["lon"]), name=c["name"])
                        today_ss = glow_data.get("today_sunset") or {}
                        ss_time = str(today_ss.get("sun_time") or "")
                        ss_key = f"{c['name']}:sunset:{today_str}"
                        if len(ss_time) == 5 and glow_sent.get(ss_key) != today_str:
                            dt_ss = datetime.strptime(f"{today_str}T{ss_time}", "%Y-%m-%dT%H:%M").replace(tzinfo=CST)
                            mins_left = (dt_ss - now_cst).total_seconds() / 60.0
                            glow_lead = max(30.0, min(180.0, float(self.config.get("glow_lead_min") or 90)))
                            if 20.0 <= mins_left <= glow_lead + 5.0:
                                glow_sent[ss_key] = today_str
                                res = await self.push_glow_card(c, focus_kind="sunset", day_index=0, notify=True, force_preview=False)
                                if res.get("ok") and not res.get("skipped"):
                                    active_glow[f"{c['name']}:sunset"] = {"date": today_str, "sun_time": ss_time, "last_ts": now_ts}
                                self._save_state()

                        sr_key = f"{c['name']}:sunrise:{today_str}"
                        if hm_str == "20:30" and glow_sent.get(sr_key) != today_str:
                            glow_sent[sr_key] = today_str
                            res = await self.push_glow_card(c, focus_kind="sunrise", day_index=1, notify=True, force_preview=False)
                            if res.get("ok") and not res.get("skipped"):
                                tmr_sr = glow_data.get("tomorrow_sunrise") or {}
                                tmr_d = str(tmr_sr.get("date") or (now_cst + timedelta(days=1)).strftime("%Y-%m-%d"))
                                tmr_t = str(tmr_sr.get("sun_time") or "06:45")
                                active_glow[f"{c['name']}:sunrise"] = {"date": tmr_d, "sun_time": tmr_t, "last_ts": now_ts}
                            self._save_state()

                        # 活跃观赏窗口内每 15 分钟静默原地刷新（更新进度条与最新云量/光路）
                        if self._module_silent_refresh_enabled("glow"):
                            for g_kind, pre_m, post_m in [("sunset", float(self.config.get("glow_lead_min") or 90), 32.0), ("sunrise", 60.0, 18.0)]:
                                ag_k = f"{c['name']}:{g_kind}"
                                rec = active_glow.get(ag_k)
                                if not rec:
                                    continue
                                g_date = str(rec.get("date") or "")
                                g_hm = str(rec.get("sun_time") or "")
                                if len(g_date) != 10 or len(g_hm) != 5:
                                    active_glow.pop(ag_k, None)
                                    self._save_state()
                                    continue
                                dt_ev = datetime.strptime(f"{g_date}T{g_hm}", "%Y-%m-%dT%H:%M").replace(tzinfo=CST)
                                mins_to = (dt_ev - now_cst).total_seconds() / 60.0
                                if mins_to < -post_m:
                                    active_glow.pop(ag_k, None)
                                    self._save_state()
                                elif -post_m <= mins_to <= pre_m and (now_ts - float(rec.get("last_ts") or 0.0) >= 900):
                                    rec["last_ts"] = now_ts
                                    self._save_state()
                                    await self.push_glow_card(
                                        c,
                                        focus_kind=g_kind,
                                        day_index=0 if g_date == today_str else 1,
                                        notify=False,
                                        force_preview=True,
                                    )
                    except Exception as exc:
                        logger.warning("Scheduled glow check failed for %s: %s", c["name"], exc)

            # 6. 天文观星 / 流星雨 / 月相：按 astro_eval_time 首次评估弹窗推送，活跃期（20:00~次日 05:00）每 60 分钟静默原地刷新
            if self.config.get("enable_astro", True) and not self._should_skip_scheduled_push("astro", now_cst=now_cst):
                astro_sent = self.state.setdefault("last_astro_sent", {})
                active_astro = self.state.setdefault("active_astro_cards", {})
                astro_hm = str(self.config.get("astro_eval_time") or "19:30").strip()
                if hm_str == astro_hm:
                    for c in subs[:6]:
                        a_key = f"{c['name']}:{today_str}"
                        if astro_sent.get(a_key) == today_str:
                            continue
                        try:
                            astro_sent[a_key] = today_str
                            res = await self.push_astro_card(c, notify=True, force_preview=False)
                            if res.get("ok") and not res.get("skipped"):
                                active_astro[c["name"]] = {"date": today_str, "last_ts": now_ts}
                            self._save_state()
                        except Exception as exc:
                            logger.warning("Scheduled astro check failed for %s: %s", c["name"], exc)

                in_astro_night = (now_cst.hour >= 20) or (now_cst.hour < 5)
                if in_astro_night and active_astro and self._module_silent_refresh_enabled("astro"):
                    for c in subs[:6]:
                        rec = active_astro.get(c["name"])
                        if not rec:
                            continue
                        if now_ts - float(rec.get("last_ts") or 0.0) >= 3600:
                            rec["last_ts"] = now_ts
                            self._save_state()
                            try:
                                await self.push_astro_card(c, notify=False, force_preview=True)
                            except Exception as exc:
                                logger.warning("Silent astro refresh failed for %s: %s", c["name"], exc)
                elif now_cst.hour >= 6 and active_astro:
                    active_astro.clear()
                    self._save_state()

            # 7. NOAA SWPC 地磁暴 / 极光 + 耀斑：每 30 分钟静默轮询；达标期间每 30 分钟原地静默刷新 Kp，仅首次/6h后/等级升级弹窗通知
            if self.config.get("enable_aurora", True):
                last_aurora_poll = float(self.state.get("last_aurora_poll_ts") or 0.0)
                if now_ts - last_aurora_poll >= 1800:
                    self.state["last_aurora_poll_ts"] = now_ts
                    self._save_state()
                    last_aurora_push = float(self.state.get("last_aurora_push_ts") or 0.0)
                    last_aurora_kp = float(self.state.get("last_aurora_kp") or 0.0)
                    primary_city = subs[0]
                    try:
                        need_notify = (now_ts - last_aurora_push >= 6 * 3600)
                        if need_notify or self._module_silent_refresh_enabled("aurora"):
                            res = await self.push_aurora_card(primary_city, notify=need_notify, force_preview=False)
                            if res.get("ok") and not res.get("skipped"):
                                cur_peak_kp = float(res.get("peak_kp") or 0.0)
                                if not need_notify and cur_peak_kp >= last_aurora_kp + 1.0:
                                    await self.push_aurora_card(primary_city, notify=True, force_preview=False)
                                    need_notify = True
                                if need_notify:
                                    self.state["last_aurora_push_ts"] = now_ts
                                    self.state["last_aurora_kp"] = cur_peak_kp
                                self._save_state()
                            elif res.get("skipped") and last_aurora_kp > 0.0:
                                self.state["last_aurora_kp"] = 0.0
                                self._save_state()
                    except Exception as exc:
                        logger.warning("Scheduled aurora check failed: %s", exc)

            # 8. 全国自然奇观榜（云海 / 日照金山 / 雾凇 / 赏雪）：按 scenic_eval_time 首次评估弹窗，次晨 05:30 / 07:00 自动静默刷新
            if self.config.get("enable_scenic", True) and not self._should_skip_scheduled_push("scenic", now_cst=now_cst):
                scenic_hm = str(self.config.get("scenic_eval_time") or "20:15").strip()
                if hm_str == scenic_hm and self.state.get("last_scenic_sent_date") != today_str:
                    self.state["last_scenic_sent_date"] = today_str
                    try:
                        res = await self.push_scenic_card(notify=True, force_preview=False)
                        if res.get("ok") and not res.get("skipped"):
                            tmr_str = (now_cst + timedelta(days=1)).strftime("%Y-%m-%d")
                            self.state["active_scenic_date"] = tmr_str
                    except Exception as exc:
                        logger.warning("Scheduled scenic check failed: %s", exc)
                    self._save_state()
                elif hm_str in ("05:30", "07:00") and self.state.get("active_scenic_date") == today_str and self._module_silent_refresh_enabled("scenic"):
                    slot_sig = f"{today_str}:{hm_str}"
                    if self.state.get("last_scenic_silent_slot") != slot_sig:
                        self.state["last_scenic_silent_slot"] = slot_sig
                        self._save_state()
                        try:
                            await self.push_scenic_card(notify=False, force_preview=True)
                        except Exception as exc:
                            logger.warning("Silent scenic morning refresh failed: %s", exc)

            # 9. 天宫 CSS / ISS 空间站过境：每 15 分钟巡检；过境前 20~75m 首次弹窗，随后每 15 分钟静默原地刷新倒计时与云量
            if self.config.get("enable_station_pass", True) and not self._should_skip_scheduled_push("station", now_cst=now_cst):
                last_st_poll = float(self.state.get("last_station_poll_ts") or 0.0)
                if now_ts - last_st_poll >= 900:
                    self.state["last_station_poll_ts"] = now_ts
                    self._save_state()
                    st_sent = self.state.setdefault("last_station_sent", {})
                    active_st = self.state.setdefault("active_station_cards", {})
                    for c in subs[:3]:
                        try:
                            wx = await self.weather_service.get_point_weather(c["lat"], c["lon"], name=c["name"])
                            passes = await self.station_engine.get_visible_passes(
                                float(c["lat"]), float(c["lon"]),
                                min_elev=float(self.config.get("station_min_elev") or 35),
                                hours=3, wx=wx,
                            )
                            hit_imminent = False
                            for p in passes:
                                if not p.get("clear_sky"):
                                    continue
                                dt_p = datetime.fromisoformat(p["start_iso"])
                                mins_to = (dt_p - now_cst).total_seconds() / 60.0
                                sig = f"{c['name']}:{p['code']}:{p['start_iso'][:16]}"
                                if 20.0 <= mins_to <= 75.0 and st_sent.get(c["name"]) != sig:
                                    st_sent[c["name"]] = sig
                                    active_st[c["name"]] = {"sig": sig, "ends_at": p.get("ends_at", ""), "last_ts": now_ts}
                                    self._save_state()
                                    await self.push_station_pass_card(c, notify=True, force_preview=False)
                                    hit_imminent = True
                                    break
                            if not hit_imminent and c["name"] in active_st:
                                rec = active_st[c["name"]]
                                end_iso = str(rec.get("ends_at") or "")
                                expired = False
                                if end_iso:
                                    try:
                                        expired = now_cst >= datetime.fromisoformat(end_iso)
                                    except Exception:
                                        expired = True
                                if expired:
                                    active_st.pop(c["name"], None)
                                    self._save_state()
                                elif self._module_silent_refresh_enabled("station"):
                                    rec["last_ts"] = now_ts
                                    self._save_state()
                                    await self.push_station_pass_card(c, notify=False, force_preview=True)
                        except Exception as exc:
                            logger.warning("Scheduled station pass check failed for %s: %s", c["name"], exc)

            # 10. 西北太平洋台风监测：平时每 3 小时巡检；警戒圈内有活跃台风时自动加密至每 60 分钟静默刷新，每 6 小时弹窗提醒
            if self.config.get("enable_typhoon", True):
                ty_active = bool(self.state.get("typhoon_alert_active"))
                ty_poll_interval = 3600 if (ty_active and self._module_silent_refresh_enabled("typhoon")) else 3 * 3600
                last_ty_poll = float(self.state.get("last_typhoon_poll_ts") or 0.0)
                if now_ts - last_ty_poll >= ty_poll_interval:
                    self.state["last_typhoon_poll_ts"] = now_ts
                    self._save_state()
                    last_ty_push = float(self.state.get("last_typhoon_push_ts") or 0.0)
                    need_notify = (now_ts - last_ty_push >= 6 * 3600)
                    if need_notify or self._module_silent_refresh_enabled("typhoon"):
                        try:
                            res = await self.push_typhoon_card(subs[0], notify=need_notify, force_preview=False)
                            if res.get("ok") and not res.get("skipped"):
                                self.state["typhoon_alert_active"] = True
                                if need_notify:
                                    self.state["last_typhoon_push_ts"] = now_ts
                                self._save_state()
                            elif res.get("skipped") and ty_active:
                                self.state["typhoon_alert_active"] = False
                                self._save_state()
                        except Exception as exc:
                            logger.warning("Scheduled typhoon check failed: %s", exc)

            # 11. 地震速报 + 中国（含港澳台）实时地震活动（每 2 分钟轻量化巡检；新发达标事件立即弹窗，国内小震每 30m 静默刷新看板）
            if self.config.get("enable_quake", True):
                last_q_poll = float(self.state.get("last_quake_poll_ts") or 0.0)
                if now_ts - last_q_poll >= 120:
                    self.state["last_quake_poll_ts"] = now_ts
                    self._save_state()
                    primary_city = subs[0]
                    try:
                        q_data = await self.quake_engine.get_earthquake_monitor(
                            lat=float(primary_city["lat"]),
                            lon=float(primary_city["lon"]),
                            name=primary_city["name"],
                            cfg=self.config,
                            force_refresh=False,
                        )
                        pushed_ids = list(self.state.get("pushed_quake_ids") or [])
                        triggered = q_data.get("triggered_events") or []
                        new_trigger = next((e for e in triggered if e["id"] not in pushed_ids), None)
                        if new_trigger is not None:
                            res = await self.push_quake_card(primary_city, notify=True, force_preview=False)
                            if res.get("ok") and not res.get("skipped"):
                                pushed_ids.insert(0, new_trigger["id"])
                                self.state["pushed_quake_ids"] = pushed_ids[:40]
                                self.state["last_quake_silent_ts"] = now_ts
                                self.state["last_quake_cn_id"] = (q_data.get("china_hmt_events") or [{}])[0].get("id", "")
                                self._save_state()
                        elif self._module_silent_refresh_enabled("quake"):
                            # 中国（含港澳台）出现新小震记录时，每 30 分钟静默原地刷新一次地震活动看板
                            latest_cn_id = (q_data.get("china_hmt_events") or [{}])[0].get("id", "")
                            last_silent = float(self.state.get("last_quake_silent_ts") or 0.0)
                            if latest_cn_id and latest_cn_id != self.state.get("last_quake_cn_id") and (now_ts - last_silent >= 1800):
                                if not self._should_skip_scheduled_push("quake", level="passive", now_cst=now_cst):
                                    res = await self.push_quake_card(primary_city, notify=False, force_preview=False)
                                    if res.get("ok"):
                                        self.state["last_quake_cn_id"] = latest_cn_id
                                        self.state["last_quake_silent_ts"] = now_ts
                                        self._save_state()
                    except Exception as exc:
                        logger.warning("Scheduled quake check failed: %s", exc)
