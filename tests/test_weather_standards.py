from __future__ import annotations

from datetime import datetime, timedelta, timezone

from backend.poster_bridge import DEFAULT_POSTER_CONFIG, PosterBridge, _detect_weather_alerts
from backend.storm_tracker import aggregate_3h_slots, detect_15day_events
from backend.weather_standards import (
    aqi_level_cma,
    beaufort_wind_grade,
    classify_weather_phenomenon,
    combine_grade_range,
    grade_cold_wave,
    grade_high_temp,
    grade_rain_24h,
    grade_snow_24h,
)

CST = timezone(timedelta(hours=8))


def test_cma_snow_and_rain_24h_grades():
    # GB/T 28592-2012 24h 降雪（Open-Meteo 0.7cm = 1.0mm SWE）
    assert grade_snow_24h(0.05)[0] == "零星小雪"
    assert grade_snow_24h(1.0)[0] == "小雪"
    assert grade_snow_24h(2.0)[0] == "中雪"
    assert grade_snow_24h(4.2)[0] == "大雪"
    assert grade_snow_24h(8.0)[0] == "暴雪"
    assert grade_snow_24h(15.0)[0] == "大暴雪"
    assert grade_snow_24h(22.0)[0] == "特大暴雪"

    # GB/T 28592-2012 24h 降雨
    assert grade_rain_24h(5.0)[0] == "小雨"
    assert grade_rain_24h(15.0)[0] == "中雨"
    assert grade_rain_24h(30.0)[0] == "大雨"
    assert grade_rain_24h(65.0)[0] == "暴雨"
    assert grade_rain_24h(120.0)[0] == "大暴雨"
    assert grade_rain_24h(260.0)[0] == "特大暴雨"

    # 双模式区间合并
    assert combine_grade_range("中雪", "大雪", "snow") == "中到大雪"
    assert combine_grade_range("中雪", "暴雪", "snow") == "中雪~暴雪"
    assert combine_grade_range("大雨", "暴雨", "rain") == "大到暴雨"


def test_3h_phenomenon_monotonic_and_special_weather():
    # 1. 杜绝 +0.2cm 因 max(wmo=75) 被虚标成中/大雪
    assert classify_weather_phenomenon(precip_mm=0.3, snow_cm=0.2, temp_c=-0.5, raw_codes=[75, 73], window_hours=3)[0] == "零星小雪"
    assert classify_weather_phenomenon(precip_mm=0.8, snow_cm=0.5, temp_c=-0.5, raw_codes=[75], window_hours=3)[0] == "小雪"
    assert classify_weather_phenomenon(precip_mm=1.6, snow_cm=1.0, temp_c=-0.5, raw_codes=[71], window_hours=3)[0] == "中雪"
    assert classify_weather_phenomenon(precip_mm=3.0, snow_cm=2.0, temp_c=-0.5, raw_codes=[73], window_hours=3)[0] == "大雪"
    assert classify_weather_phenomenon(precip_mm=5.8, snow_cm=3.8, temp_c=-0.5, raw_codes=[75], window_hours=3)[0] == "暴雪"

    # 2. 雨夹雪识别（鄂州 12-15 实况特征：temp=1.8°C, prec=3.15mm, snow=0.98cm）
    lbl, icon = classify_weather_phenomenon(precip_mm=3.15, snow_cm=0.98, temp_c=1.8, raw_codes=[73, 75], window_hours=3)
    assert lbl == "雨夹雪" and icon == "sleet"

    # 3. 零降水绝不继承残留降水码
    lbl_dry, _ = classify_weather_phenomenon(precip_mm=0.0, snow_cm=0.0, temp_c=3.0, raw_codes=[73, 61], window_hours=3, cloud_pct=90.0)
    assert lbl_dry == "阴"
    lbl_fog, _ = classify_weather_phenomenon(precip_mm=0.0, snow_cm=0.0, temp_c=-0.5, raw_codes=[45, 71], window_hours=3, visibility_m=180.0)
    assert lbl_fog == "强浓雾"

    # 4. 冻雨与雷阵雨伴冰雹
    assert classify_weather_phenomenon(precip_mm=2.5, snow_cm=0.0, temp_c=-0.5, raw_codes=[66], window_hours=3) == ("冻雨", "sleet")
    assert classify_weather_phenomenon(precip_mm=8.0, snow_cm=0.0, temp_c=22.0, raw_codes=[99], window_hours=3) == ("强雷阵雨伴冰雹", "storm")


def test_cold_wind_heat_aqi_standards():
    # GB/T 21987-2017 寒潮等级
    assert grade_cold_wave(10.0, 6.0, 48) == ("强降温", False, "active")
    assert grade_cold_wave(10.0, 3.5, 48) == ("寒潮", True, "timeSensitive")
    assert grade_cold_wave(12.5, 1.5, 48) == ("强寒潮", True, "critical")
    assert grade_cold_wave(14.5, -1.0, 48) == ("特强寒潮", True, "critical")

    # GB/T 28591-2012 蒲福风级
    assert beaufort_wind_grade(12.0) == (6, "强风", "6级强风")
    assert beaufort_wind_grade(15.0) == (7, "疾风", "7级疾风")
    assert beaufort_wind_grade(18.0) == (8, "大风", "8级大风")
    assert beaufort_wind_grade(25.0) == (10, "狂风", "10级狂风")

    # 高温与 AQI 6 级
    assert grade_high_temp(34.5) is None
    assert grade_high_temp(35.5) == ("高温", "active")
    assert grade_high_temp(38.0) == ("强高温", "timeSensitive")
    assert grade_high_temp(40.5) == ("极端高温", "critical")
    assert aqi_level_cma(320)["label"] == "严重污染"


def test_neutral_title_and_dual_model_divergence():
    base = datetime.now(CST).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=2)
    times = [(base + timedelta(hours=h)).strftime("%Y-%m-%dT%H:00") for h in range(48)]
    # 模拟 GFS 报雪远大于 EC（约 3 倍分歧）
    g_snow = [0.6 if 0 <= h < 24 else 0.0 for h in range(48)]  # GFS 24h = 14.4cm (大暴雪)
    e_snow = [0.15 if 0 <= h < 24 else 0.0 for h in range(48)]  # EC 24h = 3.6cm (大雪)
    raw = {
        "time": times,
        "temperature_2m_gfs_seamless": [-1.0] * 48,
        "temperature_2m_ecmwf_ifs025": [-1.0] * 48,
        "precipitation_gfs_seamless": [s / 0.7 for s in g_snow],
        "precipitation_ecmwf_ifs025": [s / 0.7 for s in e_snow],
        "snowfall_gfs_seamless": g_snow,
        "snowfall_ecmwf_ifs025": e_snow,
        "snow_depth_gfs_seamless": [0.12 if h < 24 else 0.10 for h in range(48)],
        "snow_depth_ecmwf_ifs025": [0.03 if h < 24 else 0.02 for h in range(48)],
        "wind_speed_10m_gfs_seamless": [4.0] * 48,
        "wind_speed_10m_ecmwf_ifs025": [4.0] * 48,
        "wind_gusts_10m_gfs_seamless": [7.0] * 48,
        "wind_gusts_10m_ecmwf_ifs025": [7.0] * 48,
        "weather_code_gfs_seamless": [75] * 24 + [3] * 24,
        "weather_code_ecmwf_ifs025": [71] * 24 + [2] * 24,
        "cloud_cover_gfs_seamless": [95] * 48,
        "cloud_cover_ecmwf_ifs025": [85] * 48,
    }
    slots = aggregate_3h_slots(raw)
    events = detect_15day_events({"name": "鄂州", "lat": 30.39, "lon": 114.89}, slots, DEFAULT_POSTER_CONFIG)
    snow_ev = [e for e in events if e["kind"] == "snow"][0]
    assert snow_ev["severity_label"] == "降雪过程"
    assert "量级分歧" in snow_ev["consensus"]
    assert snow_ev["consensus_tone"] == "warning"
    assert snow_ev["grade_label"] == "大雪~大暴雪"

    # 验证 Poster 15 天追踪卡载荷大标题中性化且携带准确标签
    bridge = PosterBridge(weather_service=None, gfs_pipeline=None, subs_loader=lambda: [])
    track = {
        "track_id": "gfs-storm-city-test",
        "city_name": "鄂州",
        "kind": "snow",
        "status": "watching",
        "start_time": snow_ev["start_time"],
        "end_time": snow_ev["end_time"],
        "stages": [{**snow_ev, "stage_no": 1, "start_md_cn": "12月13日", "end_md_cn": "12月14日", "date_span_cn": "12月13日~14日"}],
        "focal_event": {**snow_ev, "stage_no": 1, "start_md_cn": "12月13日", "end_md_cn": "12月14日", "date_span_cn": "12月13日~14日"},
        "overall": {
            "stage_count": 1,
            "chain_summary": f"12月13日❄降雪过程({snow_ev['grade_label']})",
            "has_snow": True,
            "total_snow_cm": snow_ev["primary_metric"],
            "max_depth_cm": snow_ev["max_depth_cm"],
            "gfs_max_depth_cm": snow_ev["gfs_max_depth_cm"],
            "ec_max_depth_cm": snow_ev["ec_max_depth_cm"],
            "depth_impact": snow_ev["depth_impact"],
            "min_temp": -1.0,
            "max_gust": 7.0,
            "highest_level": snow_ev["level"],
            "window_start_cn": "12月11日",
            "window_end_cn": "12月26日",
            "today_cn": "12月11日",
            "timeline_segments": [],
            "stage_markers": [],
        },
        "slots_chart": slots,
        "timeline": [],
    }
    payload = bridge.build_storm_track_payload(track, notify=False)
    assert "未来 15 天降雪过程追踪" in payload["title"]
    assert "暴雪过程" not in payload["title"]
    assert "双模式分歧" in payload["tags"]
    assert snow_ev["grade_label"] in payload["tags"]
    assert payload["channel"] == "weather/storm"
    assert payload["parent_channel_name"] == "全球气象"
    assert payload["parent_channel_icon"] == "🌦️"
    assert payload["parent_channel_color"] == "accent"


def test_poster_channel_fields_include_root_metadata():
    bridge = PosterBridge(weather_service=None, gfs_pipeline=None, subs_loader=lambda: [])
    bridge.config["channel"] = "weather"
    bridge.config["subchannel_mode"] = "by_type"
    f_live = bridge._channel_fields("live")
    assert f_live["channel"] == "weather/live"
    assert f_live["channel_name"] == "实时天气"
    assert f_live["channel_icon"] == "🌤️"
    assert f_live["parent_channel_name"] == "全球气象"
    assert f_live["parent_channel_icon"] == "🌦️"
    assert f_live["parent_channel_color"] == "accent"

    bridge.config["subchannel_mode"] = "none"
    f_root = bridge._channel_fields("live")
    assert f_root["channel"] == "weather"
    assert f_root["channel_name"] == "全球气象"
    assert f_root["channel_icon"] == "🌦️"
    assert "parent_channel_name" not in f_root


def test_poster_alerts_include_special_weather_and_cma_grades():
    wx = {
        "current": {"snow_depth_cm": 0.0, "temp": 38.2},
        "aqi": {"us_aqi": 165, "level": "中度污染", "pm2_5": 82},
        "daily": [
            {"temp_max": 38.2, "temp_min": 27.0},
            {"temp_max": 28.0, "temp_min": 19.0},
        ],
        "hourly": [
            {"snowfall": 0.0, "precip": 1.0, "wind_gusts": 14.5, "weather_text": "冻雨"},
            {"snowfall": 0.0, "precip": 0.5, "wind_gusts": 10.0, "weather_text": "强浓雾"},
            {"snowfall": 0.0, "precip": 2.0, "wind_gusts": 11.0, "weather_text": "雷阵雨伴冰雹"},
        ] + [{"snowfall": 0.0, "precip": 0.0, "wind_gusts": 5.0, "weather_text": "多云"}] * 21,
    }
    alerts = _detect_weather_alerts(wx, DEFAULT_POSTER_CONFIG)
    by_code = {a["code"]: a for a in alerts}
    assert "阵风提醒（7级疾风）" in by_code["wind"]["title"]
    assert "降温提醒（强降温）" in by_code["cold"]["title"]  # 最低 19°C，绝不能标寒潮
    assert "冻雨预警" in by_code["freezing_rain"]["title"]
    assert "强对流预警（雷阵雨伴冰雹）" in by_code["hail"]["title"]
    assert "大雾预警（强浓雾）" in by_code["fog"]["title"]
    assert "高温预警（强高温）" in by_code["heat"]["title"]
    assert "空气污染提醒" in by_code["aqi"]["title"]


if __name__ == "__main__":
    test_cma_snow_and_rain_24h_grades()
    test_3h_phenomenon_monotonic_and_special_weather()
    test_cold_wind_heat_aqi_standards()
    test_neutral_title_and_dual_model_divergence()
    test_poster_channel_fields_include_root_metadata()
    test_poster_alerts_include_special_weather_and_cma_grades()
    print("WEATHER_STANDARDS_TESTS_SUCCESS")
