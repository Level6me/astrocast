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

from .config import DATA_DIR
from .glow_engine import GlowEngine, build_glow_html_block
from .map_snapshot import render_region_snapshot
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
    # 未来 15 天重大恶劣天气过程跟踪阈值
    "storm_snow_cm": 3.0,
    "storm_rain_mm": 35.0,
    "storm_cold_drop_c": 10.0,
    "storm_wind_ms": 14.0,
    # 晚霞 / 朝霞出片提醒阈值（0~100）
    "glow_threshold": 70,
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

    # 5. 其他特殊天气状态检测：冻雨 / 强对流冰雹 / 浓雾冻雾 / 高温
    h24_texts = [str(h.get("weather_text") or "") for h in hourly24]
    if "冻雨" in h24_texts:
        alerts.append({
            "code": "freezing_rain",
            "title": "冻雨预警 · 谨防道路与电力覆冰",
            "detail": "未来 24 小时存在冻雨过程，路面与电线极易结冰，请特别注意交通安全。",
            "level": "critical",
            "tone": "danger",
        })
    hail_hit = next((t for t in h24_texts if "冰雹" in t), None)
    if hail_hit:
        alerts.append({
            "code": "hail",
            "title": f"强对流预警（{hail_hit}）",
            "detail": f"未来 24 小时预计出现{hail_hit}等强对流天气，请注意躲避雷电与冰雹。",
            "level": "timeSensitive",
            "tone": "danger",
        })
    fog_rank = ["特强浓雾", "强浓冻雾", "强浓雾", "浓雾", "冻雾"]
    fog_hit = next((lbl for lbl in fog_rank if lbl in h24_texts), None)
    if fog_hit:
        fog_lvl = "timeSensitive" if fog_hit in ("特强浓雾", "强浓冻雾", "强浓雾") else "active"
        fog_head = f"大雾预警（{fog_hit}）" if fog_lvl == "timeSensitive" else f"大雾提醒（{fog_hit}）"
        alerts.append({
            "code": "fog",
            "title": f"{fog_head} · 注意低能见度",
            "detail": f"未来 24 小时预计出现{fog_hit}，能见度显著降低，驾车请注意减速慢行。",
            "level": fog_lvl,
            "tone": "warning",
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

    return alerts


class PosterBridge:
    """GFS Weather -> Poster (poster.push.v1) 全形态多元素推送引擎与后台定时调度器。"""

    def __init__(
        self,
        weather_service: Any,
        gfs_pipeline: Any,
        subs_loader: Any,
        storm_tracker: StormTracker | None = None,
        glow_engine: GlowEngine | None = None,
    ) -> None:
        self.weather_service = weather_service
        self.gfs_pipeline = gfs_pipeline
        self.subs_loader = subs_loader
        self.storm_tracker = storm_tracker or StormTracker()
        self.glow_engine = glow_engine or GlowEngine()
        self.config: dict[str, Any] = self._load_config()
        self.state: dict[str, Any] = self._load_state()
        self._lock = asyncio.Lock()

    def _load_config(self) -> dict[str, Any]:
        cfg = dict(DEFAULT_POSTER_CONFIG)
        if POSTER_CFG_PATH.exists():
            try:
                saved = json.loads(POSTER_CFG_PATH.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    cfg.update(saved)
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
            else:
                self.config[k] = v
        self._save_config()
        return self.get_public_config()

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
                    "source": "gfs-weather",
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
            "User-Agent": "GFS-Hybrid-Weather/1.4",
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
                "notify": notify,
                "level": "active" if notify else "passive",
                "blocks": blocks,
                "history": history,
                "actions": self._build_actions(city, f"{city['name']}实时天气：{summary_str}\n{md_text}"),
                "source": "gfs-weather",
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

            payload: dict[str, Any] = {
                **self._channel_fields("brief"),
                "thread": city["name"],
                "title": f"{city['name']} · {slot_label} ({date_tag})",
                "subtitle": f"{cur.get('weather_text', '--')} · {cur.get('temp', '--')}°C · GFS 混合预报",
                "summary": summary_str[:260],
                "tags": [slot_label, city["name"], "GFS"],
                "tone": _temp_tone(cur.get("temp")),
                "level": "active",
                "blocks": blocks,
                "history": history,
                "actions": self._build_actions(city, f"【{city['name']} {slot_label}】{summary_str}\n\n{md_text}"),
                "source": "gfs-weather",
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
        """形态 4：极端/突变天气强告警（timeSensitive / critical + 区域落区图 + 时间线 + 24h TTL）。"""
        wx = await self.weather_service.get_point_weather(city["lat"], city["lon"], name=city["name"])
        alerts = _detect_weather_alerts(wx, self.config)
        if not alerts:
            if not force_preview:
                return {"ok": True, "triggered": 0, "city": city["name"], "detail": "无突变告警"}
            cur = wx.get("current") or {}
            alerts = [{
                "code": "preview",
                "title": f"气象告警演练 · 当前 {cur.get('weather_text', '--')} {cur.get('temp', '--')}°C",
                "detail": "当前城市未触发极端天气阈值，此消息为强告警卡片样式演练推送。",
                "level": "timeSensitive",
                "tone": "warning",
            }]

        today_key = datetime.now(CST).strftime("%Y%m%d")
        alert_sig = f"{city['name']}:{today_key}:{','.join(a['code'] for a in alerts)}"
        if not force_preview and self.state.get("last_alert_keys", {}).get(city["name"]) == alert_sig:
            return {"ok": True, "triggered": 0, "city": city["name"], "detail": "今日相同告警已去重"}

        top = alerts[0]
        if any(a["level"] == "critical" for a in alerts):
            level = "critical"
        elif any(a["level"] == "timeSensitive" for a in alerts):
            level = "timeSensitive"
        else:
            level = "active"
        alert_kind_cn = "天气预警" if level in ("critical", "timeSensitive") else "天气提醒"
        metrics_items, history = _build_metrics_and_history(wx)
        timeline_items = _build_key_timeline(wx)

        md_alert = f"### 触发{alert_kind_cn}项\n\n" + "\n".join(f"- **{a['title']}**：{a['detail']}" for a in alerts)

        async with httpx.AsyncClient(timeout=httpx.Timeout(18.0, connect=8.0)) as client:
            await self._ensure_root_channel_icon(client)
            gallery_items = await self._render_and_upload_maps(client, city, wx)
            blocks: list[dict[str, Any]] = [
                {"type": "markdown", "text": md_alert},
                {"type": "metrics", "items": metrics_items},
            ]
            if gallery_items:
                blocks.append({"type": "gallery", "layout": "hero", "items": gallery_items})
            if timeline_items:
                blocks.append({"type": "timeline", "items": timeline_items})

            payload: dict[str, Any] = {
                **self._channel_fields("alert"),
                "thread": f"{city['name']}预警",
                "title": f"⚠ {city['name']} · {top['title']}",
                "subtitle": f"共 {len(alerts)} 项{alert_kind_cn} · 24h 有效",
                "summary": top["detail"][:260],
                "tags": [alert_kind_cn, city["name"]] + [a["code"] for a in alerts],
                "tone": top["tone"],
                "level": level,
                "ttl": 86400,
                "blocks": blocks,
                "history": history,
                "actions": self._build_actions(city, f"⚠ {city['name']} {top['title']}\n{top['detail']}"),
                "source": "gfs-weather",
            }
            if gallery_items:
                payload["image"] = gallery_items[0]["url"]

            extra_hdrs = {} if force_preview else {"Idempotency-Key": f"gfs-alert-{_slug(alert_sig)}"}
            url = f"{self.config['server_url']}/api/v1/push"
            resp = await client.post(url, headers=self._headers(extra_hdrs), json=payload)
            ok = resp.status_code in (200, 201)
            if ok and not force_preview:
                self.state.setdefault("last_alert_keys", {})[city["name"]] = alert_sig
                self._save_state()
            detail = f"HTTP {resp.status_code} ({len(alerts)}项)" if ok else f"HTTP {resp.status_code}: {resp.text[:120]}"
            self._record_log("突变告警", city["name"], ok, detail)
            return {"ok": ok, "triggered": len(alerts), "status": resp.status_code, "city": city["name"], "detail": detail}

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
            "notify": notify,
            "level": "active" if notify else "passive",
            "blocks": [
                {"type": "metrics", "items": metrics_items},
                {"type": "progress", "label": "GFS 0–72h 纹理帧就绪度", "percent": min(100, int(round(len(frames) / 9 * 100))), "status": f"{len(frames)}/9 帧 · {run_id}", "tone": "success"},
                {"type": "markdown", "text": "\n".join(city_rows)},
            ],
            "source": "gfs-weather",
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
            "notify": bool(notify and not closing),
            "level": level,
            "blocks": blocks,
            "history": history,
            "actions": self._build_actions(city, f"【{title_str}】\n{summary_str}\n\n{md_copy_text}"),
            "source": "gfs-weather",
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
            "notify": notify,
            "level": "timeSensitive" if score >= 85 else ("active" if notify else "passive"),
            "blocks": [
                {"type": "metrics", "items": metrics_items},
                progress_block,
                html_block,
            ],
            "actions": self._build_actions(city, copy_text),
            "source": "gfs-weather",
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
        if self.weather_service is not None:
            try:
                wx = await self.weather_service.get_point_weather(city["lat"], city["lon"], name=city["name"])
                aqi_val = (wx.get("aqi") or {}).get("us_aqi")
            except Exception:
                aqi_val = None

        glow_data = await self.glow_engine.get_glow_forecast(
            float(city["lat"]), float(city["lon"]), name=city["name"], aqi_val=aqi_val, force_refresh=force_preview
        )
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
                    if self.config.get("enable_live_card", True):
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
                    if self.state.get("last_gfs_run_pushed") != run_id:
                        self.state["last_gfs_run_pushed"] = run_id
                        self._save_state()
                        try:
                            await self.push_gfs_bulletin(notify=False)
                        except Exception as exc:
                            logger.warning("Scheduled GFS bulletin failed: %s", exc)

            # 4. 未来 15 天恶劣天气过程跟踪（默认每 3 小时扫描全部订阅城市，原地刷新实时卡）
            if self.config.get("enable_storm_tracker", True):
                storm_interval_s = max(1, int(self.config.get("storm_interval_hours") or 3)) * 3600
                if now_ts - float(self.state.get("last_storm_scan_ts") or 0.0) >= storm_interval_s:
                    self.state["last_storm_scan_ts"] = now_ts
                    self._save_state()
                    for c in subs[:8]:
                        try:
                            _, actions = await self.storm_tracker.scan_city(c, self.config, force_refresh=True)
                            for act in actions:
                                closing = act["action"] == "close"
                                is_legacy_cleanup = closing and "合并" in str(act.get("notify_reason") or "")
                                await self.push_storm_track_card(
                                    act["track"],
                                    notify=bool(act.get("notify")) and not closing,
                                    closing=closing,
                                    ttl_override=60 if is_legacy_cleanup else None,
                                )
                        except Exception as exc:
                            logger.warning("Scheduled 15d storm tracker failed for %s: %s", c["name"], exc)

            # 5. 晚霞（日落前 90 分钟）& 次日朝霞（每晚 20:30）达标自动出片提醒
            if self.config.get("enable_glow", True):
                glow_sent = self.state.setdefault("last_glow_sent", {})
                for c in subs[:6]:
                    try:
                        glow_data = await self.glow_engine.get_glow_forecast(float(c["lat"]), float(c["lon"]), name=c["name"])
                        today_ss = glow_data.get("today_sunset") or {}
                        ss_time = str(today_ss.get("sun_time") or "")
                        ss_key = f"{c['name']}:sunset:{today_str}"
                        if len(ss_time) == 5 and glow_sent.get(ss_key) != today_str:
                            dt_ss = datetime.strptime(f"{today_str}T{ss_time}", "%Y-%m-%dT%H:%M").replace(tzinfo=CST)
                            mins_left = (dt_ss - now_cst).total_seconds() / 60.0
                            if 30.0 <= mins_left <= 95.0:
                                glow_sent[ss_key] = today_str
                                self._save_state()
                                await self.push_glow_card(c, focus_kind="sunset", day_index=0, notify=True, force_preview=False)

                        sr_key = f"{c['name']}:sunrise:{today_str}"
                        if hm_str == "20:30" and glow_sent.get(sr_key) != today_str:
                            glow_sent[sr_key] = today_str
                            self._save_state()
                            await self.push_glow_card(c, focus_kind="sunrise", day_index=1, notify=True, force_preview=False)
                    except Exception as exc:
                        logger.warning("Scheduled glow check failed for %s: %s", c["name"], exc)
