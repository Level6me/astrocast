from __future__ import annotations

from typing import Iterable

# 中国气象局标准天气现象映射（覆盖 WMO 4677 天气码）
WMO_CODES: dict[int, tuple[str, str]] = {
    0: ("晴", "sun"),
    1: ("晴间多云", "sun"),
    2: ("多云", "cloud-sun"),
    3: ("阴", "cloud"),
    45: ("雾", "fog"),
    48: ("冻雾", "fog"),
    51: ("毛毛雨", "drizzle"),
    53: ("毛毛雨", "drizzle"),
    55: ("毛毛雨", "drizzle"),
    56: ("冻雨", "sleet"),
    57: ("冻雨", "sleet"),
    61: ("小雨", "rain"),
    63: ("中雨", "rain"),
    65: ("大雨", "rain-heavy"),
    66: ("冻雨", "sleet"),
    67: ("冻雨", "sleet"),
    71: ("小雪", "snow"),
    73: ("中雪", "snow"),
    75: ("大雪", "snow"),
    77: ("米雪", "snow"),
    80: ("阵雨", "rain"),
    81: ("阵雨", "rain"),
    82: ("强阵雨", "rain-heavy"),
    85: ("阵雪", "snow"),
    86: ("强阵雪", "snow"),
    95: ("雷阵雨", "storm"),
    96: ("雷阵雨伴冰雹", "storm"),
    99: ("强雷阵雨伴冰雹", "storm"),
}

_FREEZING_RAIN_CODES = {56, 57, 66, 67}
_HAIL_STORM_CODES = {96, 99}
_THUNDER_CODES = {95, 96, 99}
_SHOWER_RAIN_CODES = {80, 81, 82}
_DRIZZLE_CODES = {51, 53, 55}
_FOG_CODES = {45, 48}
_PRECIP_WMO_CODES = set(range(51, 87)) | _THUNDER_CODES

# Open-Meteo snowfall 单位为 cm，官方按 0.7 cm = 1.0 mm 降雪水当量换算
SNOW_CM_PER_MM_SWE = 0.7

SNOW_GRADE_ORDER = ["零星小雪", "小雪", "中雪", "大雪", "暴雪", "大暴雪", "特大暴雪"]
RAIN_GRADE_ORDER = ["零星小雨", "小雨", "中雨", "大雨", "暴雨", "大暴雨", "特大暴雨"]

_SNOW_ADJACENT_COMPOUND: dict[tuple[str, str], str] = {
    ("小雪", "中雪"): "小到中雪",
    ("中雪", "大雪"): "中到大雪",
    ("大雪", "暴雪"): "大到暴雪",
    ("暴雪", "大暴雪"): "暴雪到大暴雪",
    ("大暴雪", "特大暴雪"): "大暴雪到特大暴雪",
}

_RAIN_ADJACENT_COMPOUND: dict[tuple[str, str], str] = {
    ("小雨", "中雨"): "小到中雨",
    ("中雨", "大雨"): "中到大雨",
    ("大雨", "暴雨"): "大到暴雨",
    ("暴雨", "大暴雨"): "暴雨到大暴雨",
    ("大暴雨", "特大暴雨"): "大暴雨到特大暴雨",
}


def describe_wmo(code: int | None) -> tuple[str, str]:
    if code is None:
        return ("未知", "cloud")
    return WMO_CODES.get(int(code), ("多云", "cloud-sun"))


def snow_cm_to_swe_mm(snow_cm: float) -> float:
    """Open-Meteo 降雪量 (cm) 换算为国标降雪水当量 (mm)。"""
    return max(0.0, float(snow_cm or 0.0)) / SNOW_CM_PER_MM_SWE


def grade_snow_24h(snow_cm: float) -> tuple[str, str]:
    """
    严格按中国气象局 GB/T 28592-2012《降水量等级》24 小时降雪水当量 (mm) 分级：
    小雪 0.1~2.4 / 中雪 2.5~4.9 / 大雪 5.0~9.9 / 暴雪 10.0~19.9 / 大暴雪 20.0~29.9 / 特大暴雪 ≥30.0 mm
    """
    swe = snow_cm_to_swe_mm(snow_cm)
    if swe >= 30.0:
        return ("特大暴雪", "critical")
    if swe >= 20.0:
        return ("大暴雪", "critical")
    if swe >= 10.0:
        return ("暴雪", "critical")
    if swe >= 5.0:
        return ("大雪", "timeSensitive")
    if swe >= 2.5:
        return ("中雪", "active")
    if swe >= 0.1:
        return ("小雪", "active")
    return ("零星小雪", "active")


def grade_rain_24h(rain_mm: float) -> tuple[str, str]:
    """
    严格按中国气象局 GB/T 28592-2012《降水量等级》24 小时降雨量 (mm) 分级：
    小雨 0.1~9.9 / 中雨 10.0~24.9 / 大雨 25.0~49.9 / 暴雨 50.0~99.9 / 大暴雨 100.0~249.9 / 特大暴雨 ≥250.0 mm
    """
    val = max(0.0, float(rain_mm or 0.0))
    if val >= 250.0:
        return ("特大暴雨", "critical")
    if val >= 100.0:
        return ("大暴雨", "critical")
    if val >= 50.0:
        return ("暴雨", "critical")
    if val >= 25.0:
        return ("大雨", "timeSensitive")
    if val >= 10.0:
        return ("中雨", "active")
    if val >= 0.1:
        return ("小雨", "active")
    return ("零星小雨", "active")


def combine_grade_range(grade_a: str, grade_b: str, kind: str) -> str:
    """将双模式量级分歧时的两个国标等级合并为规范区间（相邻用国标复合词如「中到大雪」，跨档用「中雪~暴雪」）。"""
    order = SNOW_GRADE_ORDER if kind == "snow" else RAIN_GRADE_ORDER
    compounds = _SNOW_ADJACENT_COMPOUND if kind == "snow" else _RAIN_ADJACENT_COMPOUND
    if grade_a == grade_b:
        return grade_a
    if grade_a not in order or grade_b not in order:
        return f"{grade_a}~{grade_b}"
    ia, ib = order.index(grade_a), order.index(grade_b)
    lo_i, hi_i = (ia, ib) if ia < ib else (ib, ia)
    lo, hi = order[lo_i], order[hi_i]
    if (lo, hi) in compounds:
        return compounds[(lo, hi)]
    if lo == "零星小雪" and hi == "小雪":
        return "小雪"
    if lo == "零星小雨" and hi == "小雨":
        return "小雨"
    return f"{lo}~{hi}"


def grade_cold_wave(drop_c: float, min_temp_c: float | None, window_hours: int = 48) -> tuple[str, bool, str]:
    """
    严格按中国气象局 GB/T 21987-2017《寒潮等级》分级：
    - 寒潮：24h ≥8°C 或 48h ≥10°C 或 72h ≥12°C，且最低气温 ≤4°C
    - 强寒潮：24h ≥10°C 或 48h ≥12°C 或 72h ≥14°C，且最低气温 ≤2°C
    - 特强寒潮：24h ≥12°C 或 48h ≥14°C 或 72h ≥16°C，且最低气温 ≤0°C
    未满足最低气温条件者绝不标「寒潮」，按降幅称「强降温 / 明显降温 / 降温」。
    返回: (grade_label, is_cold_wave, poster_level)
    """
    drop = max(0.0, float(drop_c or 0.0))
    if window_hours <= 24:
        th_cw, th_strong, th_extreme = 8.0, 10.0, 12.0
    elif window_hours <= 48:
        th_cw, th_strong, th_extreme = 10.0, 12.0, 14.0
    else:
        th_cw, th_strong, th_extreme = 12.0, 14.0, 16.0

    if min_temp_c is not None:
        tmin = float(min_temp_c)
        if drop >= th_extreme and tmin <= 0.0:
            return ("特强寒潮", True, "critical")
        if drop >= th_strong and tmin <= 2.0:
            return ("强寒潮", True, "critical")
        if drop >= th_cw and tmin <= 4.0:
            return ("寒潮", True, "timeSensitive")

    if drop >= 10.0:
        return ("强降温", False, "active")
    if drop >= 6.0:
        return ("明显降温", False, "active")
    return ("降温", False, "active")


def beaufort_wind_grade(speed_ms: float) -> tuple[int, str, str]:
    """
    严格按中国气象局 GB/T 28591-2012《风力等级》蒲福风级映射：
    返回 (风力级数, 国标风名, 组合展示标签如 '8级大风')
    """
    v = max(0.0, float(speed_ms or 0.0))
    thresholds: list[tuple[float, int, str]] = [
        (32.7, 12, "飓风"),
        (28.5, 11, "暴风"),
        (24.5, 10, "狂风"),
        (20.8, 9, "烈风"),
        (17.2, 8, "大风"),
        (13.9, 7, "疾风"),
        (10.8, 6, "强风"),
        (8.0, 5, "清风"),
        (5.5, 4, "和风"),
        (3.4, 3, "微风"),
        (1.6, 2, "轻风"),
        (0.3, 1, "软风"),
    ]
    for th, lvl, name in thresholds:
        if v >= th:
            return (lvl, name, f"{lvl}级{name}")
    return (0, "无风", "0级无风")


def grade_high_temp(max_temp_c: float | None) -> tuple[str, str] | None:
    """中国气象局高温分级：≥35°C 高温 / ≥37°C 强高温 / ≥40°C 极端高温。"""
    if max_temp_c is None:
        return None
    t = float(max_temp_c)
    if t >= 40.0:
        return ("极端高温", "critical")
    if t >= 37.0:
        return ("强高温", "timeSensitive")
    if t >= 35.0:
        return ("高温", "active")
    return None


def grade_fog_visibility(visibility_m: float | None, is_freezing: bool = False) -> tuple[str, str]:
    """中国气象局 GB/T 27964-2011《雾的预报等级》分级。"""
    if is_freezing:
        if visibility_m is not None and visibility_m < 200.0:
            return ("强浓冻雾", "fog")
        return ("冻雾", "fog")
    if visibility_m is None:
        return ("雾", "fog")
    vis = float(visibility_m)
    if vis < 50.0:
        return ("特强浓雾", "fog")
    if vis < 200.0:
        return ("强浓雾", "fog")
    if vis < 500.0:
        return ("浓雾", "fog")
    if vis < 1000.0:
        return ("大雾", "fog")
    return ("雾", "fog")


def aqi_level_cma(aqi_val: float | None) -> dict[str, str]:
    """空气质量 6 级分类（优 / 良 / 轻度污染 / 中度污染 / 重度污染 / 严重污染）。"""
    if aqi_val is None:
        return {"label": "未知", "tone": "neutral"}
    v = float(aqi_val)
    if v <= 50:
        return {"label": "优", "tone": "success"}
    if v <= 100:
        return {"label": "良", "tone": "accent"}
    if v <= 150:
        return {"label": "轻度污染", "tone": "warning"}
    if v <= 200:
        return {"label": "中度污染", "tone": "warning"}
    if v <= 300:
        return {"label": "重度污染", "tone": "danger"}
    return {"label": "严重污染", "tone": "danger"}


def _grade_snow_window(snow_cm: float, window_hours: int) -> str:
    """按 1h / 3h / 24h 时间窗口将降雪量 (cm) 映射至严格单调的国标降雪等级。"""
    if window_hours >= 20:
        return grade_snow_24h(snow_cm)[0]
    swe = snow_cm_to_swe_mm(snow_cm)
    if window_hours >= 3:
        # 3h 业务强度（与 GB/T 28592-2012 12h/24h 口径严格单调衔接）
        if swe >= 8.5:  # >= ~6.0 cm
            return "大暴雪"
        if swe >= 4.5:  # >= ~3.15 cm
            return "暴雪"
        if swe >= 2.3:  # >= ~1.61 cm
            return "大雪"
        if swe >= 1.1:  # >= ~0.77 cm
            return "中雪"
        if swe >= 0.35:  # >= ~0.25 cm
            return "小雪"
        return "零星小雪"
    # 1h 口径
    if swe >= 4.3:  # >= ~3.0 cm/h
        return "大暴雪"
    if swe >= 2.3:  # >= ~1.6 cm/h
        return "暴雪"
    if swe >= 1.15:  # >= ~0.8 cm/h
        return "大雪"
    if swe >= 0.55:  # >= ~0.39 cm/h
        return "中雪"
    if swe >= 0.2:  # >= ~0.14 cm/h
        return "小雪"
    return "零星小雪"


def _grade_rain_window(rain_mm: float, window_hours: int) -> tuple[str, str]:
    """按 1h / 3h / 24h 时间窗口将降雨量 (mm) 映射至严格单调的国标降雨等级与图标。"""
    if window_hours >= 20:
        lbl, _ = grade_rain_24h(rain_mm)
        icon = "rain-heavy" if lbl in ("大雨", "暴雨", "大暴雨", "特大暴雨") else "rain"
        return (lbl, icon)
    v = max(0.0, float(rain_mm or 0.0))
    if window_hours >= 3:
        if v >= 100.0:
            return ("特大暴雨", "rain-heavy")
        if v >= 50.0:
            return ("大暴雨", "rain-heavy")
        if v >= 20.0:
            return ("暴雨", "rain-heavy")
        if v >= 10.0:
            return ("大雨", "rain-heavy")
        if v >= 3.0:
            return ("中雨", "rain")
        if v >= 0.3:
            return ("小雨", "rain")
        return ("零星小雨", "rain")
    # 1h 口径
    if v >= 50.0:
        return ("大暴雨", "rain-heavy")
    if v >= 16.0:
        return ("暴雨", "rain-heavy")
    if v >= 8.0:
        return ("大雨", "rain-heavy")
    if v >= 2.5:
        return ("中雨", "rain")
    if v >= 0.1:
        return ("小雨", "rain")
    return ("零星小雨", "rain")


def classify_weather_phenomenon(
    *,
    precip_mm: float | None,
    snow_cm: float | None,
    temp_c: float | None,
    raw_codes: Iterable[int | None] = (),
    window_hours: int = 3,
    cloud_pct: float | None = None,
    visibility_m: float | None = None,
    rain_mm: float | None = None,
) -> tuple[str, str]:
    """
    基于实际物理降水/降雪量、气温、云量、能见度与辅助 WMO 码判定国标天气现象：
    1. 彻底杜绝「+0.2cm 降雪因 max(wmo_code) 虚标中雪/大雪」与「零降水却标雨/雪」；
    2. 按固液降水占比与气温物理识别雨夹雪与冻雨；
    3. 按 GB/T 28592-2012 严格输出单调一致的雨/雪等级，并规范雷暴/冰雹/大雾等特殊天气现象。
    """
    p = max(0.0, float(precip_mm or 0.0))
    sn = max(0.0, float(snow_cm or 0.0))
    codes = [int(c) for c in raw_codes if c is not None]
    code_set = set(codes)
    swe = snow_cm_to_swe_mm(sn)
    liq = max(0.0, float(rain_mm)) if rain_mm is not None else max(0.0, p - swe)

    snow_min = 0.05 if window_hours <= 3 else 0.1
    precip_min = 0.05 if window_hours == 3 else 0.1

    # 1. 有实质降雪：先判定是否雨夹雪，否则按国标雪量分级
    if sn >= snow_min:
        total_eq = swe + liq
        liq_ratio = (liq / total_eq) if total_eq > 0 else 0.0
        min_liq_for_sleet = 0.3 if window_hours == 3 else (0.15 if window_hours == 1 else 2.0)
        sleet_ratio_th = 0.40 if window_hours >= 20 else 0.35
        is_mixed_temp = temp_c is None or (-0.5 <= float(temp_c) <= 4.5)
        if liq >= min_liq_for_sleet and liq_ratio >= sleet_ratio_th and is_mixed_temp:
            return ("雨夹雪", "sleet")
        snow_lbl = _grade_snow_window(sn, window_hours)
        return (snow_lbl, "snow")

    # 2. 无雪但有实质液态降水
    if p >= precip_min or liq >= precip_min:
        eff_rain = max(p, liq)
        # 2a. 冻雨（低温且带冻雨码）
        if (code_set & _FREEZING_RAIN_CODES) and (temp_c is None or float(temp_c) <= 1.0):
            return ("冻雨", "sleet")
        # 2b. 强对流：雷阵雨伴冰雹 / 雷阵雨
        if 99 in code_set:
            return ("强雷阵雨伴冰雹", "storm")
        if 96 in code_set:
            return ("雷阵雨伴冰雹", "storm")
        if 95 in code_set:
            r_lbl, _ = _grade_rain_window(eff_rain, window_hours)
            if r_lbl in ("暴雨", "大暴雨", "特大暴雨"):
                return (f"雷阵雨({r_lbl})", "storm")
            return ("雷阵雨", "storm")
        # 2c. 常规降雨按国标降雨量严格分级
        r_lbl, r_icon = _grade_rain_window(eff_rain, window_hours)
        if r_lbl in ("零星小雨", "小雨") and (code_set & _DRIZZLE_CODES) and eff_rain < (0.4 if window_hours <= 3 else 1.0):
            return ("毛毛雨", "drizzle")
        if r_lbl == "小雨" and (code_set & _SHOWER_RAIN_CODES) and not (code_set & {61, 63, 65}):
            return ("阵雨", "rain")
        return (r_lbl, r_icon)

    # 3. 无有效降水：优先识别雾 / 冻雾（严格排除残留降水 WMO 码）
    if (code_set & _FOG_CODES) or (visibility_m is not None and float(visibility_m) < 1000.0):
        is_frz = (48 in code_set) or (temp_c is not None and float(temp_c) <= 0.0 and (48 in code_set))
        return grade_fog_visibility(visibility_m, is_freezing=is_frz)

    non_precip = [c for c in codes if c not in _PRECIP_WMO_CODES]
    if non_precip:
        # 仅从非降水天空状况码（晴/晴间多云/多云/阴）中取最典型状态
        return describe_wmo(max(non_precip))

    if cloud_pct is not None:
        cl = float(cloud_pct)
        if cl >= 85.0:
            return ("阴", "cloud")
        if cl >= 30.0:
            return ("多云", "cloud-sun")
        if cl >= 10.0:
            return ("晴间多云", "sun")
        return ("晴", "sun")

    return ("多云", "cloud-sun")
