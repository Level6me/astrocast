from __future__ import annotations

import io
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

# 优先匹配随项目隔离内置的中文字体与系统 CJK 字体；绝不依赖宿主机全局安装且绝不出现乱码方块
_BUNDLED_FONT = str(Path(__file__).resolve().parent / "fonts" / "wqy-microhei.ttc")
_CJK_FONT_CANDIDATES = [
    _BUNDLED_FONT,
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
]
_LATIN_FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def _detect_font_path() -> tuple[str | None, bool]:
    for p in _CJK_FONT_CANDIDATES:
        if Path(p).exists():
            return p, True
    for p in _LATIN_FONT_CANDIDATES:
        if Path(p).exists():
            return p, False
    return None, False


_FONT_PATH, _HAS_CJK = _detect_font_path()


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if _FONT_PATH:
        try:
            return ImageFont.truetype(_FONT_PATH, size=size)
        except Exception:
            pass
    return ImageFont.load_default()


def _draw_dashed_hline(
    draw: ImageDraw.ImageDraw,
    x0: int,
    x1: int,
    y: int,
    color: tuple[int, int, int, int],
    dash: int = 8,
    gap: int = 6,
    width: int = 2,
) -> None:
    x = x0
    while x < x1:
        nx = min(x1, x + dash)
        draw.line([(x, y), (nx, y)], fill=color, width=width)
        x += dash + gap


def _draw_pill(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    fnt: Any,
    bg: tuple[int, int, int, int],
    fg: tuple[int, int, int, int],
    pad_x: int = 8,
    pad_y: int = 4,
) -> int:
    bbox = draw.textbbox((0, 0), text, font=fnt)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    rw, rh = tw + pad_x * 2, th + pad_y * 2
    draw.rounded_rectangle([x, y, x + rw, y + rh], radius=rh // 2, fill=bg)
    draw.text((x + pad_x, y + pad_y - bbox[1]), text, font=fnt, fill=fg)
    return rw


def render_15d_storm_overview_png(track: dict[str, Any]) -> bytes | None:
    """
    渲染 1200x740 高清「未来 15 天双模式（GFS + ECMWF）气象演变组合图」：
    - 上图：各恶劣天气阶段阴影底带 + 逐 3h 降雪/降雨柱图 + 地面预计积雪深度双模式曲线（GFS / EC / 融合）与峰值标注；
    - 下图：气温曲线 + 0°C 冰点虚线 + 阵风曲线。
    """
    slots = track.get("slots_chart") or []
    if len(slots) < 4:
        # 兜底：若旧缓存没有 slots_chart，则拼合各阶段 slots_3h
        stages = track.get("stages") or []
        seen: set[str] = set()
        slots = []
        for st in stages:
            for s in st.get("slots_3h") or []:
                if s["time"] not in seen:
                    seen.add(s["time"])
                    slots.append(s)
        slots.sort(key=lambda x: x["time"])
    if len(slots) < 3:
        return None

    W, H = 1200, 740
    img = Image.new("RGBA", (W, H), (15, 19, 28, 255))
    draw = ImageDraw.Draw(img, "RGBA")

    f_title = _font(24)
    f_sub = _font(15)
    f_axis = _font(13)
    f_badge = _font(13)
    f_small = _font(12)

    city_name = str(track.get("city_name") or "City")
    overall = track.get("overall") or {}
    stages = track.get("stages") or []
    has_snow = bool(overall.get("has_snow"))
    max_depth = float(overall.get("max_depth_cm") or 0.0)

    # ---------- 顶部标题与图例 ----------
    if _HAS_CJK:
        title = f"{city_name} · 未来 15 天双模式气象演变 (GFS + ECMWF)"
        sub = f"{overall.get('window_start_cn', '')} → {overall.get('window_end_cn', '')}  |  {overall.get('chain_summary', '')}"
        p1_title = "降雪 / 降雨 (3h柱)  &  地面预计积雪深度 (cm)" if has_snow else "3小时降雨量 (mm)  &  过程演变"
        p2_title = "2m 气温 (°C · 含 0°C 冰点线)  &  最大阵风 (m/s)"
        leg_items = [
            ("3h降雪", (191, 90, 242, 230)),
            ("3h降雨", (10, 132, 255, 220)),
            ("积雪深度(融合)", (218, 112, 255, 255)),
            ("GFS雪深", (100, 210, 255, 230)),
            ("EC雪深", (255, 69, 130, 230)),
            ("气温/0°C", (255, 159, 10, 240)),
            ("阵风", (255, 214, 10, 210)),
        ]
    else:
        title = f"15-Day Dual-Model Weather Progression (GFS + ECMWF)"
        sub = f"{slots[0]['time'][:10]} -> {slots[-1]['time'][:10]}  |  {len(stages)} Stage(s)"
        p1_title = "3h Snow/Rain Bars & Expected Snow Depth (cm)" if has_snow else "3h Precipitation (mm)"
        p2_title = "2m Temperature (C, 0C Line) & Max Wind Gust (m/s)"
        leg_items = [
            ("3h Snow", (191, 90, 242, 230)),
            ("3h Rain", (10, 132, 255, 220)),
            ("Depth(Blend)", (218, 112, 255, 255)),
            ("GFS Depth", (100, 210, 255, 230)),
            ("EC Depth", (255, 69, 130, 230)),
            ("Temp/0C", (255, 159, 10, 240)),
            ("Gust", (255, 214, 10, 210)),
        ]

    draw.text((34, 22), title, font=f_title, fill=(245, 247, 252, 255))
    draw.text((34, 56), sub, font=f_sub, fill=(154, 165, 184, 255))

    # 图例胶囊条
    lx = 34
    for lbl, col in leg_items:
        draw.rounded_rectangle([lx, 86, lx + 12, 98], radius=3, fill=col)
        draw.text((lx + 17, 84), lbl, font=f_small, fill=(195, 205, 220, 255))
        tb = draw.textbbox((0, 0), lbl, font=f_small)
        lx += (tb[2] - tb[0]) + 32

    # ---------- 坐标系区域 ----------
    left, right = 72, W - 70
    plot_w = right - left
    p1_top, p1_bot = 136, 428
    p2_top, p2_bot = 472, 682
    p1_h = p1_bot - p1_top
    p2_h = p2_bot - p2_top

    # 面板背景圆角卡片
    draw.rounded_rectangle([left - 10, p1_top - 24, right + 10, p1_bot + 8], radius=14, fill=(24, 30, 44, 255), outline=(46, 56, 76, 255), width=1)
    draw.rounded_rectangle([left - 10, p2_top - 24, right + 10, p2_bot + 8], radius=14, fill=(24, 30, 44, 255), outline=(46, 56, 76, 255), width=1)
    draw.text((left + 4, p1_top - 20), p1_title, font=f_small, fill=(175, 188, 208, 255))
    draw.text((left + 4, p2_top - 20), p2_title, font=f_small, fill=(175, 188, 208, 255))

    n = len(slots)
    time_to_idx = {s["time"]: i for i, s in enumerate(slots)}

    def x_of(idx: float) -> float:
        return left + (idx / max(1, n - 1)) * plot_w

    # 阶段背景高亮带
    stage_band_colors = {
        "snow": (175, 82, 222, 34),
        "rain": (10, 132, 255, 34),
        "cold": (88, 86, 214, 34),
        "wind": (255, 149, 0, 34),
    }
    stage_pill_colors = {
        "snow": (175, 82, 222, 215),
        "rain": (10, 132, 255, 215),
        "cold": (88, 86, 214, 215),
        "wind": (255, 149, 0, 215),
    }
    for st in stages:
        i0 = time_to_idx.get(st["start_time"])
        i1 = time_to_idx.get(st["end_time"])
        if i0 is None:
            i0 = next((i for i, s in enumerate(slots) if s["time"] >= st["start_time"]), None)
        if i1 is None:
            i1 = next((i for i in range(n - 1, -1, -1) if slots[i]["time"] <= st["end_time"]), None)
        if i0 is None or i1 is None:
            continue
        bx0 = max(left, int(x_of(i0)) - 3)
        bx1 = min(right, int(x_of(i1)) + 4)
        k = st["kind"]
        draw.rectangle([bx0, p1_top, bx1, p1_bot], fill=stage_band_colors.get(k, (120, 120, 140, 26)))
        draw.rectangle([bx0, p2_top, bx1, p2_bot], fill=stage_band_colors.get(k, (120, 120, 140, 22)))
        g_lbl = st.get("grade_label") or st["severity_label"].replace("过程", "")
        tag_txt = f"S{st.get('stage_no', 1)} {st['severity_label'].replace('过程', '')}·{g_lbl}" if (_HAS_CJK and st.get("grade_label")) else (f"S{st.get('stage_no', 1)} {st['severity_label'].replace('过程', '')}" if _HAS_CJK else f"S{st.get('stage_no', 1)} {k.upper()}")
        _draw_pill(draw, min(right - 95, bx0 + 4), p1_top + 4, tag_txt, f_small, stage_pill_colors.get(k, (90, 90, 110, 200)), (255, 255, 255, 255), pad_x=6, pad_y=2)

    # ---------- 上图网格 + 数据 ----------
    max_snow_bar = max((float(s.get("snow_cm") or 0.0) for s in slots), default=0.0)
    max_rain_bar = max((float(s.get("precip_mm") or 0.0) for s in slots), default=0.0)
    max_dep_val = max(
        max_depth,
        max((float(s.get("depth_cm") or 0.0) for s in slots), default=0.0),
        max((float(s.get("gfs_depth_cm") or 0.0) for s in slots), default=0.0),
        max((float(s.get("ec_depth_cm") or 0.0) for s in slots if s.get("ec_depth_cm") is not None), default=0.0),
    )

    y1_left_max = max(3.0, max_snow_bar * 1.35, max_rain_bar * 0.25 if has_snow else max_rain_bar * 1.25)
    y1_right_max = max(4.0, max_dep_val * 1.28) if max_dep_val > 0 else max(10.0, max_rain_bar * 1.25)

    for g in range(5):
        yy = int(p1_top + (g / 4.0) * p1_h)
        draw.line([(left, yy), (right, yy)], fill=(52, 62, 82, 120), width=1)
        lv = y1_left_max * (1.0 - g / 4.0)
        rv = y1_right_max * (1.0 - g / 4.0)
        draw.text((12, yy - 7), f"{lv:.1f}", font=f_small, fill=(138, 152, 174, 255))
        draw.text((right + 14, yy - 7), f"{rv:.1f}cm" if max_dep_val > 0 else f"{rv:.0f}mm", font=f_small, fill=(210, 145, 248, 255))

    bar_w = max(2, int((plot_w / max(1, n)) * 0.65))
    for i, s in enumerate(slots):
        cx = x_of(i)
        sn = float(s.get("snow_cm") or 0.0)
        pr = float(s.get("precip_mm") or 0.0)
        if sn >= 0.05:
            bh = min(p1_h - 4, (sn / y1_left_max) * p1_h)
            draw.rectangle([cx - bar_w / 2, p1_bot - bh, cx + bar_w / 2, p1_bot], fill=(191, 90, 242, 200))
        elif pr >= 0.2:
            scale_pr = (pr * 0.22) if has_snow else pr
            bh = min(p1_h - 4, (scale_pr / y1_left_max) * p1_h)
            draw.rectangle([cx - bar_w / 2, p1_bot - bh, cx + bar_w / 2, p1_bot], fill=(10, 132, 255, 195))

    # 绘制预计积雪深度面积 + GFS / EC / 融合三线
    if max_dep_val > 0.1:
        def y_dep(v: float) -> float:
            return p1_bot - min(1.0, max(0.0, v / y1_right_max)) * (p1_h - 14)

        blend_pts = [(x_of(i), y_dep(float(s.get("depth_cm") or 0.0))) for i, s in enumerate(slots)]
        gfs_pts = [(x_of(i), y_dep(float(s.get("gfs_depth_cm") or 0.0))) for i, s in enumerate(slots)]
        ec_pts = [(x_of(i), y_dep(float(s["ec_depth_cm"]))) for i, s in enumerate(slots) if s.get("ec_depth_cm") is not None]

        poly = [(blend_pts[0][0], p1_bot)] + blend_pts + [(blend_pts[-1][0], p1_bot)]
        draw.polygon(poly, fill=(175, 82, 222, 58))
        if len(gfs_pts) >= 2:
            draw.line(gfs_pts, fill=(100, 210, 255, 220), width=2)
        if len(ec_pts) >= 2:
            draw.line(ec_pts, fill=(255, 69, 130, 220), width=2)
        if len(blend_pts) >= 2:
            draw.line(blend_pts, fill=(224, 136, 255, 255), width=3)

        # 峰值积雪点标注
        peak_i = max(range(n), key=lambda idx: float(slots[idx].get("depth_cm") or 0.0))
        px, py = blend_pts[peak_i]
        pv = float(slots[peak_i].get("depth_cm") or 0.0)
        if pv >= 0.5:
            draw.ellipse([px - 5, py - 5, px + 5, py + 5], fill=(255, 255, 255, 255), outline=(191, 90, 242, 255), width=3)
            plbl = f"最深积雪 {pv:.1f}cm ({slots[peak_i]['time'][5:13]}时)" if _HAS_CJK else f"Peak Depth {pv:.1f}cm ({slots[peak_i]['time'][5:13]}h)"
            pb_x = max(left + 6, min(right - 210, int(px) - 70))
            pb_y = max(p1_top + 26, int(py) - 34)
            _draw_pill(draw, pb_x, pb_y, plbl, f_badge, (175, 82, 222, 235), (255, 255, 255, 255), pad_x=8, pad_y=3)

    # ---------- 下图：气温 + 0°C 冰点线 + 最大阵风 ----------
    t_mins = [float(s.get("temp_min") or 0.0) for s in slots]
    t_maxs = [float(s.get("temp_max") or 0.0) for s in slots]
    t_avgs = [float(s.get("temp_avg") or 0.0) for s in slots]
    gusts = [float(s.get("gust_max") or 0.0) for s in slots]

    t_lo = min(-4.0, min(t_mins) - 2.0)
    t_hi = max(6.0, max(t_maxs) + 2.0)
    t_span = max(4.0, t_hi - t_lo)
    g_hi = max(16.0, max(gusts) * 1.25)

    def y_temp(v: float) -> float:
        return p2_bot - ((v - t_lo) / t_span) * (p2_h - 14)

    def y_gust(v: float) -> float:
        return p2_bot - min(1.0, max(0.0, v / g_hi)) * (p2_h - 14)

    for g in range(5):
        yy = int(p2_top + (g / 4.0) * p2_h)
        draw.line([(left, yy), (right, yy)], fill=(52, 62, 82, 120), width=1)
        tv = t_hi - (g / 4.0) * t_span
        gv = g_hi * (1.0 - g / 4.0)
        draw.text((12, yy - 7), f"{tv:.0f}°", font=f_small, fill=(138, 152, 174, 255))
        draw.text((right + 14, yy - 7), f"{gv:.0f}m/s", font=f_small, fill=(255, 214, 10, 210))

    # 0°C 冰点虚线
    if t_lo <= 0.0 <= t_hi:
        y0 = int(y_temp(0.0))
        _draw_dashed_hline(draw, left, right, y0, (100, 210, 255, 210), dash=8, gap=6, width=2)
        draw.text((left + 6, y0 - 16), "0°C 冰点线" if _HAS_CJK else "0C Freezing", font=f_small, fill=(100, 210, 255, 235))

    # 阵风曲线
    gust_pts = [(x_of(i), y_gust(v)) for i, v in enumerate(gusts)]
    if len(gust_pts) >= 2:
        draw.line(gust_pts, fill=(255, 214, 10, 175), width=2)

    # 气温带与主曲线（<=0°C 冰蓝色，>0°C 暖橙色）
    ribbon = [(x_of(i), y_temp(t_maxs[i])) for i in range(n)] + [(x_of(i), y_temp(t_mins[i])) for i in range(n - 1, -1, -1)]
    if len(ribbon) >= 4:
        draw.polygon(ribbon, fill=(255, 159, 10, 38))
    for i in range(n - 1):
        p_a = (x_of(i), y_temp(t_avgs[i]))
        p_b = (x_of(i + 1), y_temp(t_avgs[i + 1]))
        seg_col = (90, 200, 250, 255) if (t_avgs[i] + t_avgs[i + 1]) * 0.5 <= 0.0 else (255, 159, 10, 255)
        draw.line([p_a, p_b], fill=seg_col, width=3)

    # 最低温点标注
    min_ti = min(range(n), key=lambda idx: t_mins[idx])
    mtx, mty = x_of(min_ti), y_temp(t_mins[min_ti])
    draw.ellipse([mtx - 4, mty - 4, mtx + 4, mty + 4], fill=(90, 200, 250, 255), outline=(255, 255, 255, 255), width=2)
    mt_lbl = f"最低 {t_mins[min_ti]:.1f}°C" if _HAS_CJK else f"Min {t_mins[min_ti]:.1f}C"
    _draw_pill(draw, max(left + 6, min(right - 130, int(mtx) - 44)), min(p2_bot - 26, max(p2_top + 4, int(mty) - 28)), mt_lbl, f_small, (45, 95, 165, 230), (255, 255, 255, 255), pad_x=6, pad_y=2)

    # ---------- 底部日期 X 轴 ----------
    seen_dates: list[tuple[int, str]] = []
    last_d = ""
    for i, s in enumerate(slots):
        d = s["time"][:10]
        if d != last_d:
            seen_dates.append((i, d))
            last_d = d
    step_d = max(1, len(seen_dates) // 8)
    for k_i in range(0, len(seen_dates), step_d):
        idx, d_str = seen_dates[k_i]
        xx = int(x_of(idx))
        draw.line([(xx, p2_bot), (xx, p2_bot + 6)], fill=(120, 134, 158, 200), width=1)
        d_lbl = f"{int(d_str[5:7])}/{int(d_str[8:10])}"
        draw.text((xx - 16, p2_bot + 12), d_lbl, font=f_axis, fill=(182, 194, 212, 255))

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def render_focal_3h_depth_png(track: dict[str, Any]) -> bytes | None:
    """
    渲染 1200x520 高清「焦点阶段 · 逐 3 小时降雪与预计积雪深度图表」：
    直观呈现每个 3 小时时间段的新增降雪/降雨柱、GFS vs EC 积雪深度双曲线与对应气温条。
    """
    focal = track.get("focal_event") or track.get("latest_event")
    if not focal:
        return None
    slots = (focal.get("slots_3h") or [])[:28]
    if len(slots) < 2:
        return None

    W, H = 1200, 520
    img = Image.new("RGBA", (W, H), (15, 19, 28, 255))
    draw = ImageDraw.Draw(img, "RGBA")

    f_title = _font(22)
    f_sub = _font(14)
    f_small = _font(12)
    f_val = _font(11)

    city_name = str(track.get("city_name") or "City")
    kind = str(focal.get("kind") or "snow")
    is_snow = kind == "snow"

    if _HAS_CJK:
        f_grade = f"（{focal['grade_label']}）" if focal.get("grade_label") else ""
        title = (
            f"{city_name} · 阶段 {focal.get('stage_no', 1)} {focal.get('severity_label', '')}{f_grade} · 逐 3 小时积雪深度图表"
            if is_snow else f"{city_name} · 阶段 {focal.get('stage_no', 1)} {focal.get('severity_label', '')}{f_grade} · 逐 3 小时强度图表"
        )
        sub = (
            f"{focal.get('date_span_cn', '')}  |  累计 {focal.get('primary_metric', 0):.1f}cm · 最深积雪 {focal.get('max_depth_cm', 0):.1f}cm ({focal.get('depth_impact', '')}) · {focal.get('consensus', '')}"
            if is_snow else f"{focal.get('date_span_cn', '')}  |  累计 {focal.get('primary_metric', 0):.1f}{focal.get('primary_unit', '')} · 峰值 {focal.get('peak_slot', '')}"
        )
    else:
        title = f"Stage {focal.get('stage_no', 1)} 3-Hour Snowfall & Snow Depth Chart" if is_snow else f"Stage {focal.get('stage_no', 1)} 3-Hour Intensity Chart"
        sub = f"{focal.get('start_time', '')[:16]} -> {focal.get('end_time', '')[:16]} | Peak {focal.get('max_depth_cm', 0):.1f} cm"

    draw.text((34, 20), title, font=f_title, fill=(245, 247, 252, 255))
    draw.text((34, 52), sub, font=f_sub, fill=(154, 165, 184, 255))

    left, right = 68, W - 68
    top, bot = 96, 404
    plot_w = right - left
    plot_h = bot - top

    draw.rounded_rectangle([left - 10, top - 10, right + 10, bot + 10], radius=14, fill=(24, 30, 44, 255), outline=(46, 56, 76, 255), width=1)

    n = len(slots)
    slot_w = plot_w / max(1, n)

    def cx_of(i: int) -> float:
        return left + (i + 0.5) * slot_w

    bars = [float(s.get("snow_cm") or 0.0) if is_snow else float(s.get("precip_mm") or 0.0) for s in slots]
    depths = [float(s.get("depth_cm") or 0.0) for s in slots]
    g_depths = [float(s.get("gfs_depth_cm") or 0.0) for s in slots]
    e_depths = [s.get("ec_depth_cm") for s in slots]

    y_bar_max = max(2.0, max(bars) * 1.35)
    y_dep_max = max(4.0, max(depths + g_depths + [float(v) for v in e_depths if v is not None], default=0.0) * 1.28)

    for g in range(5):
        yy = int(top + (g / 4.0) * plot_h)
        draw.line([(left, yy), (right, yy)], fill=(52, 62, 82, 120), width=1)
        bv = y_bar_max * (1.0 - g / 4.0)
        dv = y_dep_max * (1.0 - g / 4.0)
        draw.text((10, yy - 7), f"{bv:.1f}", font=f_small, fill=(140, 155, 178, 255))
        if is_snow:
            draw.text((right + 14, yy - 7), f"{dv:.1f}cm", font=f_small, fill=(214, 148, 255, 255))

    # 绘制每个 3h 柱状图
    bw = max(6, min(28, int(slot_w * 0.56)))
    bar_col = (175, 82, 222, 195) if is_snow else (10, 132, 255, 200)
    for i, val in enumerate(bars):
        if val <= 0.04:
            continue
        cx = cx_of(i)
        bh = min(plot_h - 6, (val / y_bar_max) * plot_h)
        draw.rounded_rectangle([cx - bw / 2, bot - bh, cx + bw / 2, bot], radius=4, fill=bar_col)
        if val >= y_bar_max * 0.28 and (n <= 18 or i % 2 == 0):
            draw.text((cx - 12, bot - bh - 16), f"{val:.1f}", font=f_val, fill=(224, 186, 255, 240))

    # 绘制预计积雪深度曲线（GFS / EC / 融合）+ 关键节点雪深数值
    if is_snow and max(depths) > 0.1:
        def y_d(v: float) -> float:
            return bot - min(1.0, max(0.0, v / y_dep_max)) * (plot_h - 18)

        b_pts = [(cx_of(i), y_d(depths[i])) for i in range(n)]
        g_pts = [(cx_of(i), y_d(g_depths[i])) for i in range(n)]
        e_pts = [(cx_of(i), y_d(float(e_depths[i]))) for i in range(n) if e_depths[i] is not None]

        if len(g_pts) >= 2:
            draw.line(g_pts, fill=(100, 210, 255, 225), width=2)
        if len(e_pts) >= 2:
            draw.line(e_pts, fill=(255, 69, 130, 225), width=2)
        if len(b_pts) >= 2:
            draw.line(b_pts, fill=(255, 255, 255, 245), width=3)

        label_step = max(1, n // 10)
        peak_i = max(range(n), key=lambda idx: depths[idx])
        for i, (px, py) in enumerate(b_pts):
            if depths[i] >= 0.5 and (i % label_step == 0 or i == peak_i or i == n - 1):
                r = 5 if i == peak_i else 3
                draw.ellipse([px - r, py - r, px + r, py + r], fill=(255, 255, 255, 255), outline=(175, 82, 222, 255), width=2)
                lbl_c = (255, 255, 255, 255) if i == peak_i else (218, 170, 255, 240)
                draw.text((px - 16, max(top + 4, py - 20)), f"{depths[i]:.1f}cm", font=f_val, fill=lbl_c)

    # 底部逐 3 小时气温色带 + 时间刻度
    temp_y = bot + 24
    x_step = max(1, n // 10)
    for i, s in enumerate(slots):
        cx = cx_of(i)
        t_avg = float(s.get("temp_avg") or 0.0)
        t_col = (90, 200, 250, 255) if t_avg <= 0.0 else (255, 168, 52, 240)
        if i % x_step == 0 or i == n - 1:
            draw.text((cx - 12, temp_y), f"{t_avg:.0f}°", font=f_small, fill=t_col)
            hr = s["time"][11:13]
            md = s["time"][5:10]
            draw.text((cx - 18, temp_y + 22), f"{md}", font=f_val, fill=(145, 158, 178, 255))
            draw.text((cx - 14, temp_y + 38), f"{hr}h", font=f_val, fill=(195, 206, 222, 255))

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()
