from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from backend.astro_engine import (
    CHINA_AURORA_SPOTS,
    CHINA_STARGAZING_SPOTS,
    AstroEngine,
    AuroraEngine,
    _parse_noaa_kp_rows,
    build_astro_html_block,
    build_aurora_html_block,
    calc_milky_way_core,
    calc_moon_phase,
    get_active_meteor_showers,
    kp_to_g_scale,
)
from backend.glow_engine import CHINA_GLOW_SPOTS, GlowEngine, _score_single_event, build_glow_html_block
from backend.poster_bridge import DEFAULT_POSTER_CONFIG, PosterBridge, _detect_weather_alerts
from backend.quake_engine import (
    QuakeEngine,
    build_quake_html_block,
    classify_china_region,
    estimate_local_intensity,
    merge_and_dedup_quakes,
    parse_cenc_eqlist,
    parse_usgs_geojson,
)
from backend.scenic_engine import (
    CHINA_CLOUD_SEA_SPOTS,
    CHINA_RIME_SNOW_SPOTS,
    ScenicEngine,
    build_scenic_html_block,
    evaluate_local_city_scenic,
)
from backend.space_events_engine import (
    STATIONS,
    build_station_pass_html_block,
    compute_visible_passes_from_gp,
    get_upcoming_celestial_events,
    parse_flare_class_rank,
)

CST = timezone(timedelta(hours=8))


def test_moon_phase_and_meteor_shower_calendar():
    # 2000-01-06 18:14 UTC 是基准新月
    nm = calc_moon_phase(datetime(2000, 1, 6, 18, 14, 0, tzinfo=timezone.utc))
    assert nm["phase_name"] == "新月"
    assert nm["illumination_pct"] <= 1
    assert nm["is_dark_sky_moon"] is True

    # 半个朔望月后应为满月
    fm = calc_moon_phase(datetime(2000, 1, 21, 12, 30, 0, tzinfo=timezone.utc))
    assert fm["phase_name"] == "满月"
    assert fm["illumination_pct"] >= 97
    assert fm["is_full_moon"] is True

    # 跨年象限仪座流星雨（1/4 极大；12/31 活跃）
    s_jan4 = get_active_meteor_showers(date(2026, 1, 4))
    assert s_jan4 and s_jan4[0]["id"] == "quadrantids" and s_jan4[0]["is_peak"] is True
    assert s_jan4[0]["status_label"] == "今晚极大"

    s_dec31 = get_active_meteor_showers(date(2026, 12, 31))
    assert any(x["id"] == "quadrantids" and x["is_active"] for x in s_dec31)

    # 双子座极大前一天预告（12/13）
    s_dec13 = get_active_meteor_showers(date(2026, 12, 13))
    assert s_dec13 and s_dec13[0]["id"] == "geminids" and s_dec13[0]["days_to_peak"] == 1
    assert s_dec13[0]["status_label"] == "明晚极大"


def test_astro_scoring_and_poster_payload():
    now_cst = datetime(2026, 12, 14, 19, 30, 0, tzinfo=CST)  # 双子座极大夜
    hourly = []
    for hr in [20, 21, 22, 23]:
        hourly.append({
            "time": f"2026-12-14T{hr:02d}:00",
            "cloud": 10,
            "cloud_low": 5,
            "cloud_mid": 5,
            "cloud_high": 10,
            "precip": 0.0,
            "visibility": 24000,
            "humidity": 52,
            "wind_speed": 2.0,
            "temp": 4.0,
        })
    for hr in [0, 1, 2, 3, 4, 5]:
        hourly.append({
            "time": f"2026-12-15T{hr:02d}:00",
            "cloud": 12,
            "cloud_low": 4,
            "cloud_mid": 8,
            "cloud_high": 12,
            "precip": 0.0,
            "visibility": 24000,
            "humidity": 58,
            "wind_speed": 2.2,
            "temp": 2.0,
        })
    wx = {
        "location_name": "鄂州",
        "aqi": {"us_aqi": 45, "aod": 0.15},
        "daily": [
            {"date": "2026-12-14", "sunrise": "2026-12-14T07:08"},
            {"date": "2026-12-15", "sunrise": "2026-12-15T07:09"},
        ],
        "hourly": hourly,
    }
    engine = AstroEngine()
    res = engine.evaluate_tonight(wx, now_cst=now_cst)
    assert res["score"] >= 75
    assert res["clear_hours"] == 10
    assert res["primary_shower"]["id"] == "geminids"
    assert res["ends_at"].startswith("2026-12-15T07:39:00")

    html_block = build_astro_html_block(res)
    assert html_block["type"] == "html" and html_block["mode"] == "inline"
    assert "双子座流星雨" in html_block["html"]

    # 验证全国最佳观星地区批量评分排序与 Poster HTML 渲染
    mock_batch = []
    for idx in range(len(CHINA_STARGAZING_SPOTS)):
        cc = 5.0 if idx == 0 else (90.0 if idx % 2 == 1 else 25.0)
        mock_batch.append({
            "hourly": {
                "time": [f"2026-12-14T{hr:02d}:00" for hr in [20, 21, 22, 23]],
                "cloud_cover": [cc] * 4,
                "cloud_cover_low": [cc * 0.5] * 4,
                "cloud_cover_mid": [cc * 0.3] * 4,
                "cloud_cover_high": [cc * 0.2] * 4,
                "precipitation": [0.0] * 4,
                "visibility": [24000.0] * 4,
                "relative_humidity_2m": [45.0] * 4,
                "wind_speed_10m": [2.0] * 4,
            }
        })
    best_astro = engine.rank_spots_from_batch(CHINA_STARGAZING_SPOTS, mock_batch, top_k=5, now_cst=now_cst)
    assert len(best_astro) == 5 and best_astro[0]["name"] == "青海冷湖"
    res["national_best_spots"] = best_astro
    html_with_top = build_astro_html_block(res)
    assert "全国今夜最佳观看地区" in html_with_top["html"] and "青海冷湖" in html_with_top["html"]

    bridge = PosterBridge(weather_service=None, gfs_pipeline=None, subs_loader=lambda: [])
    payload = bridge.build_astro_payload({"name": "鄂州", "lat": 30.39, "lon": 114.89}, res, notify=True)
    assert payload["channel"] == "weather/astro"
    assert payload["channel_name"] == "天文观星"
    assert payload["channel_icon"] == "🌠"
    assert payload["parent_channel_name"] == "全球气象"
    assert payload["card_mode"] == "process"
    assert payload["ends_at"] == res["ends_at"]


def test_aurora_kp_grading_and_poster_payload():
    assert kp_to_g_scale(4.3)["scale"] == "G0"
    assert kp_to_g_scale(6.3)["scale"] == "G2"
    assert kp_to_g_scale(8.3)["scale"] == "G4"

    # 验证 NOAA SWPC 新版 dict 列表与旧版二维数组均可准确解析
    parsed_new = _parse_noaa_kp_rows([
        {"time_tag": "2026-12-25T09:00:00", "Kp": 6.67, "a_running": 111},
        {"time_tag": "2026-12-25T12:00:00", "kp": 7.33, "observed": "predicted"},
    ])
    assert len(parsed_new) == 2 and parsed_new[0]["kp"] == 6.67 and parsed_new[1]["status"] == "predicted"
    parsed_old = _parse_noaa_kp_rows([
        ["time_tag", "Kp", "observed"],
        ["2026-12-25 12:00:00", "7.33", "predicted"],
    ])
    assert len(parsed_old) == 1 and parsed_old[0]["kp"] == 7.33

    kp_bundle = {
        "source_ok": True,
        "error": "",
        "fetched_at": "2026-12-25 18:00:00",
        "observed": [{"time_utc": "2026-12-25 09:00:00", "kp": 6.67, "status": "observed"}],
        "forecast": [
            {"time_utc": "2026-12-25 12:00:00", "kp": 7.33, "status": "predicted"},
            {"time_utc": "2026-12-25 15:00:00", "kp": 6.00, "status": "predicted"},
        ],
    }
    aurora = AuroraEngine.summarize_for_location(kp_bundle, lat=45.8, lon=126.5, name="哈尔滨", avg_night_cloud=18)
    assert aurora["current_scale"] == "G2"
    assert aurora["peak_scale"] == "G3"
    assert aurora["peak_kp_12h"] == 7.33
    assert "可见" in aurora["visibility"]["chance"] or "机会" in aurora["visibility"]["chance"]

    aurora["national_best_spots"] = AuroraEngine.rank_aurora_spots(
        CHINA_AURORA_SPOTS, [10.0, 85.0, 20.0, 30.0, 15.0, 50.0, 40.0, 10.0], peak_kp=7.33, top_k=5
    )
    assert len(aurora["national_best_spots"]) == 5 and "漠河" in aurora["national_best_spots"][0]["name"]

    html_block = build_aurora_html_block(aurora, city_name="哈尔滨")
    assert html_block["type"] == "html" and "NOAA 地磁暴" in html_block["html"]
    assert "全国最佳极光观测地区" in html_block["html"] and "漠河" in html_block["html"]

    bridge = PosterBridge(weather_service=None, gfs_pipeline=None, subs_loader=lambda: [])
    payload = bridge.build_aurora_payload({"name": "哈尔滨", "lat": 45.8, "lon": 126.5}, aurora, notify=True)
    assert payload["channel"] == "weather/aurora"
    assert payload["channel_name"] == "地磁极光"
    assert payload["channel_icon"] == "🌌"
    assert payload["parent_channel_name"] == "全球气象"
    assert payload["level"] == "timeSensitive"


def test_enhanced_alerts_fog_cape_dust_and_glow_aod():
    base = datetime(2026, 7, 15, 14, 0, tzinfo=CST)
    hourly = []
    for h in range(24):
        t_iso = (base + timedelta(hours=h)).strftime("%Y-%m-%dT%H:00")
        # 16:00~18:00 强对流 CAPE 2600 + 冻层 3600m；次日 03:00~06:00 能见度 180m 大雾
        is_conv = 2 <= h <= 4
        is_fog = 13 <= h <= 16
        hourly.append({
            "time": t_iso,
            "temp": 28.0 if not is_fog else 18.2,
            "dew_point": 20.0 if not is_fog else 17.5,
            "humidity": 65 if not is_fog else 96,
            "wind_speed": 4.0 if not is_fog else 1.5,
            "wind_gusts": 9.0,
            "snowfall": 0.0,
            "precip": 0.0,
            "visibility": 180.0 if is_fog else 18000.0,
            "cape": 2650.0 if is_conv else 120.0,
            "freezing_level_height": 3600.0 if is_conv else 4800.0,
            "weather_text": "多云",
        })
    wx = {
        "current": {"snow_depth_cm": 0.0, "temp": 28.0},
        "aqi": {"us_aqi": 120, "level": "轻度污染", "pm2_5": 42, "pm10": 210, "dust": 380.0},
        "daily": [{"temp_max": 31.0, "temp_min": 18.0}, {"temp_max": 30.0, "temp_min": 19.0}],
        "hourly": hourly,
    }
    alerts = _detect_weather_alerts(wx, DEFAULT_POSTER_CONFIG)
    by_code = {a["code"]: a for a in alerts}
    assert "hail" in by_code
    assert "CAPE 2650" in by_code["hail"]["title"]
    assert "3600m" in by_code["hail"]["detail"]
    assert by_code["hail"]["window"] != "" and by_code["hail"]["ends_at"] != ""

    assert "fog" in by_code
    assert "强浓雾" in by_code["fog"]["title"]
    assert "180m" in by_code["fog"]["detail"]
    assert by_code["fog"]["duration_h"] == 4

    assert "dust" in by_code
    assert "沙尘暴预警" in by_code["dust"]["title"]
    assert by_code["dust"]["level"] == "timeSensitive"

    # 验证 AOD 气溶胶对朝晚霞通透度评分的影响
    h_mock = {
        "cloud_cover_low": [10.0],
        "cloud_cover_mid": [35.0],
        "cloud_cover_high": [55.0],
        "relative_humidity_2m": [55.0],
        "visibility": [18000.0],
        "precipitation": [0.0],
    }
    clean_ev = _score_single_event(h_mock, h_mock, h_mock, 0, "2026-07-15T19:10", is_sunset=True, aqi_val=50, aod_val=0.12)
    hazy_ev = _score_single_event(h_mock, h_mock, h_mock, 0, "2026-07-15T19:10", is_sunset=True, aqi_val=50, aod_val=1.15)
    assert clean_ev["factors"]["clarity"] > hazy_ev["factors"]["clarity"]
    assert clean_ev["score"] >= hazy_ev["score"]


def test_national_glow_scenic_and_milky_way():
    # 1. 银河银心季节彩蛋
    mw_may = calc_milky_way_core(date(2026, 5, 18))
    mw_dec = calc_milky_way_core(date(2026, 12, 25))
    assert mw_may["in_season"] is True and "拱桥" in mw_may["season_label"]
    assert mw_dec["in_season"] is False

    # 2. 全国朝晚霞 Top 5 排序与 HTML 渲染
    glow_batch = []
    for i in range(len(CHINA_GLOW_SPOTS)):
        high_c = 60.0 if i == 0 else 10.0
        glow_batch.append({
            "daily": {"time": ["2026-12-25"], "sunrise": ["2026-12-25T07:00"], "sunset": ["2026-12-25T17:30"]},
            "hourly": {
                "time": ["2026-12-25T17:00"],
                "cloud_cover_low": [10.0],
                "cloud_cover_mid": [35.0 if i == 0 else 5.0],
                "cloud_cover_high": [high_c],
                "precipitation": [0.0],
                "visibility": [22000.0],
                "relative_humidity_2m": [58.0],
            },
        })
    top_glow = GlowEngine.rank_china_glow_from_batch(CHINA_GLOW_SPOTS, glow_batch, focus_kind="sunset", day_index=0, top_k=5)
    assert len(top_glow) == 5 and top_glow[0]["name"] == CHINA_GLOW_SPOTS[0]["name"]
    glow_html = build_glow_html_block({
        "location_name": "鄂州",
        "sunset_azimuth": 243,
        "days": [{"date": "2026-12-25", "sunrise": _score_single_event(glow_batch[0]["hourly"], glow_batch[0]["hourly"], glow_batch[0]["hourly"], 0, "2026-12-25T07:00", False, None), "sunset": _score_single_event(glow_batch[0]["hourly"], glow_batch[0]["hourly"], glow_batch[0]["hourly"], 0, "2026-12-25T17:30", True, None)}],
        "national_best_spots": top_glow,
    })
    assert "全国最佳晚霞出片地" in glow_html["html"] and CHINA_GLOW_SPOTS[0]["name"] in glow_html["html"]

    # 3. 全国高山云海 / 日照金山 / 雾凇 / 赏雪综合评估与 Poster weather/scenic 载荷
    t_list = [f"2026-12-26T{hr:02d}:00" for hr in range(24)]
    cs_batch = []
    for i in range(len(CHINA_CLOUD_SEA_SPOTS)):
        # 第 0 个梅里雪山晴空易出金山；第 5 个黄山低云 75% 高空晴朗易出云海
        low_c = 75.0 if i == 5 else (5.0 if i == 0 else 40.0)
        tot_c = 75.0 if i == 5 else (8.0 if i == 0 else 50.0)
        cs_batch.append({
            "daily": {"time": ["2026-12-26"], "sunrise": ["2026-12-26T07:30"], "sunset": ["2026-12-26T18:10"]},
            "hourly": {
                "time": t_list,
                "cloud_cover": [tot_c] * 24,
                "cloud_cover_low": [low_c] * 24,
                "cloud_cover_mid": [10.0] * 24,
                "cloud_cover_high": [10.0] * 24,
                "relative_humidity_2m": [88.0 if i == 5 else 55.0] * 24,
                "wind_speed_10m": [2.0] * 24,
                "visibility": [22000.0] * 24,
                "precipitation": [0.0] * 24,
            },
        })
    rs_batch = []
    for i in range(len(CHINA_RIME_SNOW_SPOTS)):
        rs_batch.append({
            "hourly": {
                "time": t_list,
                "temperature_2m": [-12.0 if i == 0 else -6.0] * 24,
                "relative_humidity_2m": [92.0 if i == 0 else 70.0] * 24,
                "wind_speed_10m": [1.8] * 24,
                "snowfall": [0.5 if i == 1 else 0.0] * 24,
                "snow_depth": [0.45 if i == 1 else 0.12] * 24,
                "cloud_cover": [20.0] * 24,
            }
        })
    sc_engine = ScenicEngine()
    sc_data = sc_engine.summarize_from_batches(cs_batch, rs_batch, now_cst=datetime(2026, 12, 25, 20, 15, tzinfo=CST), top_k=5)
    assert sc_data["cloud_sea_top5"][0]["name"] == "安徽黄山"
    assert sc_data["golden_peak_top5"][0]["name"] == "云南梅里雪山"
    assert sc_data["rime_top5"][0]["name"] == "吉林雾凇岛"
    assert sc_data["snow_top5"][0]["name"] == "黑龙江雪乡"

    local_wx = {
        "location_name": "鄂州",
        "grid_lat": 30.39,
        "grid_lon": 114.89,
        "daily": [{"date": "2026-12-26", "sunrise": "2026-12-26T07:14", "sunset": "2026-12-26T17:25"}],
        "hourly": [
            {
                "time": f"2026-12-26T{hr:02d}:00",
                "cloud": 70.0,
                "cloud_low": 68.0,
                "cloud_mid": 10.0,
                "cloud_high": 10.0,
                "humidity": 88.0,
                "wind_speed": 2.0,
                "visibility": 18000.0,
                "precip": 0.0,
                "temp": -2.0,
                "snowfall": 0.0,
                "snow_depth_cm": 0.0,
            }
            for hr in range(24)
        ],
    }
    lc_ev = evaluate_local_city_scenic({"name": "鄂州", "lat": 30.39, "lon": 114.89}, local_wx, scenic_data=sc_data, now_cst=datetime(2026, 12, 25, 20, 15, tzinfo=CST))
    assert lc_ev["name"] == "鄂州" and lc_ev["cloud_sea_score"] >= 70 and lc_ev["nearest_spot"] is not None
    sc_data["local_cities"] = [lc_ev]

    sc_html = build_scenic_html_block(sc_data)
    assert "鄂州 · 本地奇观指数" in sc_html["html"]
    assert "高山云海最佳观赏地" in sc_html["html"] and "日照金山最佳观赏地" in sc_html["html"] and "全国雾凇最佳观赏地" in sc_html["html"]

    bridge = PosterBridge(weather_service=None, gfs_pipeline=None, subs_loader=lambda: [])
    payload = bridge.build_scenic_payload(sc_data, notify=True)
    assert payload["channel"] == "weather/scenic"
    assert payload["channel_name"] == "奇观景观"
    assert payload["channel_icon"] == "🏔️"
    assert payload["parent_channel_name"] == "全球气象"
    assert any(m["key"] == "local_scenic" for m in payload["blocks"][0]["items"])


def test_space_events_huinantian_and_rainbow():
    # 1. 稀缺天象日历（2026-03-02 查询应命中 2026-03-03 月全食红月亮）
    evs = get_upcoming_celestial_events(date(2026, 3, 2), window_days=5)
    assert evs and "月全食" in evs[0]["name"] and evs[0]["is_imminent"] is True

    # 2. 太阳耀斑等级解析
    assert parse_flare_class_rank("X2.5")[0] == "R3"
    assert parse_flare_class_rank("M6.1")[0] == "R2"
    assert parse_flare_class_rank("C3.4")[0] == "R0"

    # 3. 空间站轨道推算函数健壮性与 HTML 面板
    mock_gp = {
        "EPOCH": "2026-12-25T12:00:00.000000",
        "MEAN_MOTION": 15.58,
        "ECCENTRICITY": 0.0005,
        "INCLINATION": 41.47,
        "RA_OF_ASC_NODE": 120.0,
        "ARG_OF_PERICENTER": 45.0,
        "MEAN_ANOMALY": 10.0,
    }
    passes = compute_visible_passes_from_gp(
        mock_gp, STATIONS[0], lat=30.39, lon=114.89,
        start_utc=datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc), hours=12, min_elev=15.0
    )
    assert isinstance(passes, list)
    st_html = build_station_pass_html_block(
        passes, "鄂州",
        china_passes={
            "css": [{"city": "北京", "region": "华北", "start_cst": "12-26 18:55", "end_cst": "19:00", "max_elev": 65, "est_mag": -1.4, "start_dir": "西南", "peak_dir": "正南", "end_dir": "东北", "cloud_pct": 10, "clear_sky": True}],
            "iss": [{"city": "上海", "region": "华东", "start_cst": "12-26 19:10", "end_cst": "19:16", "max_elev": 58, "est_mag": -2.5, "start_dir": "西北", "peak_dir": "正北", "end_dir": "东南", "cloud_pct": 15, "clear_sky": True}],
        },
    )
    assert st_html["type"] == "html" and "中国空间站（天宫 CSS）" in st_html["html"] and "国际空间站（ISS）" in st_html["html"]

    # 4. 回南天返潮与雨后彩虹/耶稣光短临检测
    hourly = []
    for hr in range(24):
        # 16:00 有雨，17:00 骤停且云量 45% -> 触发彩虹/耶稣光；同时持续高湿偏南风 -> 触发回南天
        hourly.append({
            "time": f"2026-03-18T{hr:02d}:00",
            "temp": 18.0,
            "dew_point": 17.0,
            "humidity": 94.0,
            "wind_dir": 175.0,
            "wind_speed": 2.0,
            "wind_gusts": 4.0,
            "cloud": 45.0,
            "precip": 1.2 if hr == 16 else 0.0,
            "snowfall": 0.0,
            "visibility": 12000.0,
            "weather_text": "多云",
        })
    # 从 15:00 开始切片 24h，使 16->17 点落在未来 6 小时内
    wx_h = hourly[15:] + hourly[:15]
    alerts = _detect_weather_alerts({"current": {}, "aqi": {}, "daily": [], "hourly": wx_h}, DEFAULT_POSTER_CONFIG)
    codes = {a["code"] for a in alerts}
    assert "huinantian" in codes
    assert "rainbow" in codes

    # 5. 每模块独立通知等级与静默刷新配置覆写验证（禁用落盘避免污染本地 poster_config.json）
    bridge = PosterBridge(weather_service=None, gfs_pipeline=None, subs_loader=lambda: [])
    bridge._save_config = lambda: None  # type: ignore[method-assign]
    bridge.update_config({
        "module_settings": {
            "glow": {"level": "passive", "silent_refresh": False},
            "astro": {"level": "critical", "silent_refresh": True},
        },
        "typhoon_alert_km": 900,
    })
    assert bridge._resolve_notify_level("glow", "timeSensitive", True) == (False, "passive")
    assert bridge._module_silent_refresh_enabled("glow") is False
    assert bridge._resolve_notify_level("astro", "active", True) == (True, "critical")
    assert bridge._resolve_notify_level("astro", "active", False) == (False, "passive")
    assert bridge.config["typhoon_alert_km"] == 900

    # 6. 全局与分模块推送时间段（含跨午夜与紧急穿透）验证
    assert PosterBridge.is_in_time_window("12:00", "07:00", "22:30") is True
    assert PosterBridge.is_in_time_window("23:15", "07:00", "22:30") is False
    assert PosterBridge.is_in_time_window("02:30", "19:00", "05:00") is True   # 跨午夜允许
    assert PosterBridge.is_in_time_window("14:00", "19:00", "05:00") is False  # 跨午夜时段外

    bridge.update_config({
        "global_push_window_enabled": True,
        "global_push_start": "07:00",
        "global_push_end": "22:30",
        "global_window_action": "mute",
        "global_window_allow_critical": True,
        "module_settings": {
            "alert": {"level": "auto", "window_mode": "inherit"},
            "brief": {"level": "active", "window_mode": "inherit"},
            "astro": {"level": "active", "window_mode": "custom", "window_start": "19:00", "window_end": "05:00"},
            "station": {"level": "active", "window_mode": "always"},
        },
    })
    dt_night = datetime(2026, 12, 25, 23, 45, tzinfo=CST)
    # 23:45 在全局时段外：brief 跟随全局被静音，紧急告警 critical 仍可穿透，astro 在自定义跨午夜时段内放行，station 全天放行
    assert bridge._resolve_notify_level("brief", "active", True, now_cst=dt_night) == (False, "passive")
    assert bridge._resolve_notify_level("alert", "critical", True, now_cst=dt_night) == (True, "critical")
    assert bridge._resolve_notify_level("astro", "active", True, now_cst=dt_night) == (True, "active")
    assert bridge._resolve_notify_level("station", "active", True, now_cst=dt_night) == (True, "active")
    # 切换时段外策略为 skip 后，brief 应跳过，critical 仍穿透
    bridge.update_config({"global_window_action": "skip"})
    assert bridge._should_skip_scheduled_push("brief", level="active", now_cst=dt_night) is True
    assert bridge._should_skip_scheduled_push("alert", level="critical", now_cst=dt_night) is False


def test_quake_engine_china_hmt_and_poster_payload():
    assert classify_china_region(23.9, 121.6, "台湾花莲县海域") == (True, "中国台湾")
    assert classify_china_region(22.3, 114.2, "香港大屿山附近") == (True, "中国香港")
    assert classify_china_region(31.2, 103.5, "四川阿坝州汶川县") == (True, "中国大陆")
    assert classify_china_region(35.6, 139.7, "Tokyo, Japan") == (False, "海外/全球")

    est_near = estimate_local_intensity(5.5, 40.0, 10.0)
    est_far = estimate_local_intensity(5.5, 1800.0, 10.0)
    assert est_near["intensity"] > est_far["intensity"] and est_near["intensity"] >= 4.0

    now_str = datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S")
    now_ms = int(datetime.now(CST).timestamp() * 1000)
    cenc = parse_cenc_eqlist({
        "No1": {"type": "reviewed", "EventID": "CD.1", "time": now_str, "location": "台湾花莲县海域", "magnitude": "5.2", "depth": "15", "latitude": "23.90", "longitude": "121.65", "intensity": "5"},
        "No2": {"type": "reviewed", "EventID": "CD.2", "time": now_str, "location": "新疆阿克陶县", "magnitude": "3.4", "depth": "10", "latitude": "39.40", "longitude": "73.63", "intensity": "4"},
    })
    usgs = parse_usgs_geojson({
        "features": [
            # 与 CENC No1 时空重合应合并去重
            {"id": "u1", "properties": {"mag": 5.3, "place": "15 km E of Hualien, Taiwan", "time": now_ms, "status": "reviewed"}, "geometry": {"coordinates": [121.68, 23.92, 14.0]}},
            # 全球海外独立地震
            {"id": "u2", "properties": {"mag": 6.6, "place": "50 km S of Tonga", "time": now_ms - 60000, "status": "reviewed"}, "geometry": {"coordinates": [-175.0, -21.0, 30.0]}},
        ]
    })
    merged = merge_and_dedup_quakes(cenc, usgs)
    assert len(merged) == 3  # 2 + 2 - 1(去重)
    assert any(e["source"] == "CENC+USGS" and e["region_tag"] == "中国台湾" for e in merged)

    summary = QuakeEngine.summarize_for_location(
        {"events": merged, "cenc_ok": True, "usgs_ok": True, "source_ok": True, "fetched_at": now_str},
        lat=30.39, lon=114.89, name="鄂州", cfg=DEFAULT_POSTER_CONFIG,
    )
    assert summary["china_24h_count"] == 2
    assert summary["hmt_24h_count"] == 1
    assert len(summary["triggered_events"]) >= 2

    q_html = build_quake_html_block(summary, city_name="鄂州")
    assert "中国（含港澳台）实时地震活动" in q_html["html"] and "台湾花莲县海域" in q_html["html"]

    bridge = PosterBridge(weather_service=None, gfs_pipeline=None, subs_loader=lambda: [])
    payload = bridge.build_quake_payload({"name": "鄂州", "lat": 30.39, "lon": 114.89}, summary, notify=True, bypass_window=True)
    assert payload["channel"] == "weather/quake"
    assert payload["channel_name"] == "地震速报"
    assert payload["channel_icon"] == "🌋"
    assert payload["parent_channel_name"] == "全球气象"


if __name__ == "__main__":
    test_moon_phase_and_meteor_shower_calendar()
    test_astro_scoring_and_poster_payload()
    test_aurora_kp_grading_and_poster_payload()
    test_enhanced_alerts_fog_cape_dust_and_glow_aod()
    test_national_glow_scenic_and_milky_way()
    test_space_events_huinantian_and_rainbow()
    test_quake_engine_china_hmt_and_poster_payload()
    print("ASTRO_AND_POSTER_TESTS_SUCCESS")
