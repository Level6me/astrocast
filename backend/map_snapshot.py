from __future__ import annotations

import concurrent.futures
import io
import json
import math
from pathlib import Path
from typing import Any

import httpx
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .config import DATA_DIR, GFS_RANGES, TEXTURE_DIR

TILE_CACHE_DIR = DATA_DIR / "tile_cache"
TILE_CACHE_DIR.mkdir(parents=True, exist_ok=True)

_BUNDLED_FONT = Path(__file__).resolve().parent / "fonts" / "wqy-microhei.ttc"
_FONT_CANDIDATES = [
    str(_BUNDLED_FONT),
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for p in _FONT_CANDIDATES:
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


# 与前端 map-engine.js 一致的 Meteologix 专业离散分级色阶
SNAPSHOT_BINS: dict[str, list[tuple[float, tuple[int, int, int]]]] = {
    "acc_snow": [
        (0.0, (242, 245, 250)),
        (0.1, (220, 232, 248)),
        (1.0, (176, 208, 248)),
        (2.0, (124, 180, 248)),
        (3.0, (74, 148, 244)),
        (5.0, (34, 114, 236)),
        (7.0, (18, 72, 198)),
        (10.0, (14, 50, 140)),
        (15.0, (26, 148, 50)),
        (20.0, (54, 198, 44)),
        (25.0, (138, 228, 48)),
        (30.0, (248, 236, 56)),
        (40.0, (252, 192, 36)),
        (50.0, (246, 124, 28)),
        (60.0, (236, 66, 36)),
        (80.0, (214, 26, 98)),
        (100.0, (148, 16, 136)),
    ],
    "acc_precip": [
        (0.0, (242, 245, 250)),
        (0.1, (214, 232, 250)),
        (1.0, (158, 204, 248)),
        (3.0, (92, 160, 246)),
        (5.0, (36, 118, 236)),
        (10.0, (16, 62, 170)),
        (15.0, (26, 150, 52)),
        (25.0, (58, 200, 48)),
        (35.0, (154, 230, 52)),
        (50.0, (248, 232, 54)),
        (70.0, (252, 174, 34)),
        (100.0, (242, 94, 32)),
        (150.0, (214, 24, 72)),
        (200.0, (146, 16, 132)),
    ],
    "snow": [
        (0.0, (242, 245, 250)),
        (0.3, (208, 234, 255)),
        (1.0, (160, 212, 255)),
        (3.0, (104, 180, 252)),
        (8.0, (54, 136, 246)),
        (15.0, (34, 88, 218)),
        (25.0, (86, 86, 228)),
        (40.0, (138, 72, 236)),
        (65.0, (196, 56, 214)),
        (100.0, (242, 118, 228)),
    ],
    "temp": [
        (-60.0, (64, 16, 118)),
        (-28.0, (46, 52, 172)),
        (-20.0, (32, 92, 218)),
        (-12.0, (28, 138, 244)),
        (-4.0, (58, 196, 242)),
        (0.0, (56, 204, 168)),
        (6.0, (82, 214, 112)),
        (12.0, (186, 234, 72)),
        (18.0, (248, 220, 52)),
        (24.0, (252, 154, 36)),
        (30.0, (238, 72, 38)),
        (36.0, (176, 20, 66)),
    ],
    "wind": [
        (0.0, (236, 244, 252)),
        (3.0, (124, 186, 244)),
        (6.0, (56, 202, 210)),
        (9.0, (72, 214, 128)),
        (12.0, (172, 228, 74)),
        (16.0, (248, 218, 50)),
        (20.0, (252, 146, 36)),
        (26.0, (238, 68, 42)),
        (34.0, (198, 32, 136)),
    ],
}

LAYER_CFG: dict[str, tuple[str, int, str, str, str]] = {
    "acc_snow": ("acc_url", 1, "acc_snow", "GFS 72h 累计降雪", "mm"),
    "acc_precip": ("acc_url", 0, "acc_precip", "GFS 72h 累计降水", "mm"),
    "snow": ("snow_url", 0, "snod", "GFS 地面雪深", "cm"),
    "temp": ("wind_temp_url", 2, "t2m", "GFS 2m 气温", "°C"),
    "wind": ("precip_press_url", 2, "wspd", "GFS 10m 风速", "m/s"),
}


def _in_china(lat: float, lon: float) -> bool:
    return 18.0 <= lat <= 54.0 and 72.0 <= lon <= 136.0


def wgs84_to_gcj02(lat: float, lon: float) -> tuple[float, float]:
    """将标准 WGS-84 坐标精准转换为高德 GCJ-02，消除中文地名瓦片约 500~700m 偏移。"""
    if not _in_china(lat, lon):
        return lat, lon
    a = 6378245.0
    ee = 0.00669342162296594323
    x = lon - 105.0
    y = lat - 35.0
    dlat = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    dlat += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    dlat += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    dlat += (160.0 * math.sin(y / 12.0 * math.pi) + 320.0 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    dlon = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    dlon += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    dlon += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    dlon += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
    rad_lat = lat / 180.0 * math.pi
    magic = math.sin(rad_lat)
    magic = 1.0 - ee * magic * magic
    sqrt_magic = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((a * (1.0 - ee)) / (magic * sqrt_magic) * math.pi)
    dlon = (dlon * 180.0) / (a / sqrt_magic * math.cos(rad_lat) * math.pi)
    return lat + dlat, lon + dlon


def _latlon_to_world_px(lat: float, lon: float, zoom: int) -> tuple[float, float]:
    clamped_lat = max(-85.051128, min(85.051128, lat))
    world_px = 256.0 * (2 ** zoom)
    px = ((lon + 180.0) / 360.0) * world_px
    lat_rad = math.radians(clamped_lat)
    py = (1.0 - math.log(math.tan(lat_rad) + 1.0 / math.cos(lat_rad)) / math.pi) * 0.5 * world_px
    return px, py


def _fetch_tile(kind: str, z: int, tx: int, ty: int) -> Image.Image | None:
    n_tiles = 2 ** z
    if ty < 0 or ty >= n_tiles:
        return None
    tx_wrap = tx % n_tiles
    cache_file = TILE_CACHE_DIR / f"{kind}_{z}_{tx_wrap}_{ty}.png"
    if cache_file.exists():
        try:
            return Image.open(cache_file).convert("RGBA")
        except Exception:
            pass

    def _build_url(attempt: int) -> str:
        sub = ((tx_wrap + ty + attempt) % 4) + 1
        if kind == "amap7":
            return f"https://webrd0{sub}.is.autonavi.com/appmaptile?lang=zh_cn&size=1&scale=1&style=7&x={tx_wrap}&y={ty}&z={z}"
        if kind == "amap8":
            return f"https://webst0{sub}.is.autonavi.com/appmaptile?style=8&x={tx_wrap}&y={ty}&z={z}"
        # 海外地区使用 OpenStreetMap 标准无水印底图
        return f"https://tile.openstreetmap.org/{z}/{tx_wrap}/{ty}.png"

    for attempt in range(3):
        url = _build_url(attempt)
        try:
            resp = httpx.get(
                url,
                headers={"User-Agent": "AstroCast/2.0 (https://github.com/Level6me/astrocast)"},
                timeout=httpx.Timeout(8.0, connect=4.0),
            )
            if resp.status_code == 200 and len(resp.content) > 150:
                im = Image.open(io.BytesIO(resp.content)).convert("RGBA")
                try:
                    cache_file.write_bytes(resp.content)
                except Exception:
                    pass
                return im
        except Exception:
            continue
    return None


def _compose_tile_crop(kind: str, center_lat: float, center_lon: float, zoom: int, map_w: int, map_h: int) -> Image.Image | None:
    cx, cy = _latlon_to_world_px(center_lat, center_lon, zoom)
    x0 = cx - map_w / 2.0
    y0 = cy - map_h / 2.0
    tx_min = int(math.floor(x0 / 256.0))
    tx_max = int(math.floor((x0 + map_w - 1) / 256.0))
    ty_min = int(math.floor(y0 / 256.0))
    ty_max = int(math.floor((y0 + map_h - 1) / 256.0))

    coords = [(tx, ty) for ty in range(ty_min, ty_max + 1) for tx in range(tx_min, tx_max + 1)]
    tiles: dict[tuple[int, int], Image.Image | None] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futs = {pool.submit(_fetch_tile, kind, zoom, tx, ty): (tx, ty) for tx, ty in coords}
        for fut in concurrent.futures.as_completed(futs):
            tiles[futs[fut]] = fut.result()

    if not any(v is not None for v in tiles.values()):
        return None

    full_w = (tx_max - tx_min + 1) * 256
    full_h = (ty_max - ty_min + 1) * 256
    bg = (242, 245, 249, 255) if kind in ("amap7", "osm") else (0, 0, 0, 0)
    mosaic = Image.new("RGBA", (full_w, full_h), bg)
    for (tx, ty), im in tiles.items():
        if im is not None:
            mosaic.paste(im, ((tx - tx_min) * 256, (ty - ty_min) * 256), im)

    crop_x = int(round(x0 - tx_min * 256))
    crop_y = int(round(y0 - ty_min * 256))
    return mosaic.crop((crop_x, crop_y, crop_x + map_w, crop_y + map_h))


def render_region_snapshot(
    lat: float,
    lon: float,
    layer: str = "acc_snow",
    fh_index: int = -1,
    width: int = 768,
    height: int = 512,
    city_name: str = "",
    zoom: int = 7,
) -> tuple[bytes, dict[str, Any]] | None:
    """
    采用标准 Web Mercator 投影（z=7，约 730×440km 省级精度）渲染带真实地理底图 +
    GCJ-02 偏移校正高德中文地名注记 + GFS 平滑等值线 + 精准城市靶心标牌的高清区域云图 PNG。
    """
    meta_path = DATA_DIR / "gfs_meta.json"
    if not meta_path.exists() or layer not in LAYER_CFG:
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return None

    frames = meta.get("frames") or []
    if not frames:
        return None
    frame = frames[fh_index] if (-len(frames) <= fh_index < len(frames)) else frames[-1]

    url_key, channel, range_key, title_txt, unit_txt = LAYER_CFG[layer]
    tex_url = frame.get(url_key)
    if not tex_url:
        return None
    tex_path = TEXTURE_DIR / Path(tex_url).name
    if not tex_path.exists():
        return None

    arr = np.asarray(Image.open(tex_path).convert("RGB"), dtype=np.float32)
    src_h, src_w = arr.shape[:2]
    plane = arr[:, :, channel]

    header_h = 34
    legend_h = 38
    map_w = width
    map_h = height - header_h - legend_h

    # 1. 标准 Web Mercator 逐像素经纬度网格（与 CartoDB 底图 100% 几何对齐）
    world_px = 256.0 * (2 ** zoom)
    cx_w, cy_w = _latlon_to_world_px(lat, lon, zoom)
    x_min = cx_w - map_w / 2.0
    y_min = cy_w - map_h / 2.0

    xs = x_min + np.arange(map_w, dtype=np.float64) + 0.5
    ys = y_min + np.arange(map_h, dtype=np.float64) + 0.5
    lons = (xs / world_px) * 360.0 - 180.0
    merc_n = math.pi * (1.0 - 2.0 * ys / world_px)
    lats = np.degrees(np.arctan(np.sinh(merc_n)))

    # 2. 双线性采样 GFS 0.5° 格点纹理（索引 0 对应 -180°，src_h-1 对应 -90°）
    norm_lons = ((lons + 180.0) % 360.0) / 360.0 * src_w
    fy = ((90.0 - lats) / 180.0) * (src_h - 1)

    x0 = np.floor(norm_lons).astype(np.int32) % src_w
    x1 = (x0 + 1) % src_w
    dx = (norm_lons - np.floor(norm_lons)).astype(np.float32)[None, :]

    y0 = np.clip(np.floor(fy).astype(np.int32), 0, src_h - 1)
    y1 = np.clip(y0 + 1, 0, src_h - 1)
    dy = (fy - np.floor(fy)).astype(np.float32)[:, None]

    v00 = plane[np.ix_(y0, x0)]
    v10 = plane[np.ix_(y0, x1)]
    v01 = plane[np.ix_(y1, x0)]
    v11 = plane[np.ix_(y1, x1)]
    q_grid = (v00 * (1.0 - dx) + v10 * dx) * (1.0 - dy) + (v01 * (1.0 - dx) + v11 * dx) * dy

    r_info = GFS_RANGES[range_key]
    norm_q = np.clip(q_grid / 255.0, 0.0, 1.0)
    if r_info["scale"] == "sqrt":
        phys = r_info["min"] + (norm_q * norm_q) * (r_info["max"] - r_info["min"])
    else:
        phys = r_info["min"] + norm_q * (r_info["max"] - r_info["min"])

    bins = SNAPSHOT_BINS[layer]
    thresholds = np.array([b[0] for b in bins], dtype=np.float32)
    palette = np.array([b[1] for b in bins], dtype=np.uint8)

    bin_idx = np.clip(np.searchsorted(thresholds, phys, side="right") - 1, 0, len(bins) - 1)
    rgb = palette[bin_idx]

    # 1px 细腻暗色等值线
    edge_h = bin_idx[:, :-1] != bin_idx[:, 1:]
    edge_v = bin_idx[:-1, :] != bin_idx[1:, :]
    edge = np.zeros_like(bin_idx, dtype=bool)
    edge[:, :-1] |= edge_h
    edge[:-1, :] |= edge_v
    rgb[edge] = (rgb[edge].astype(np.float32) * 0.45).astype(np.uint8)

    # 构建透明气象图层（无雨雪区全透明，露出真实底图）
    alpha = np.full((map_h, map_w), 178, dtype=np.uint8)
    if layer in ("acc_snow", "acc_precip"):
        alpha = np.where(phys < 0.1, 0, 182).astype(np.uint8)
    elif layer == "snow":
        alpha = np.where(phys < 0.3, 0, 182).astype(np.uint8)
    elif layer == "wind":
        alpha = np.where(phys < 3.0, 40, 170).astype(np.uint8)
    alpha[edge & (alpha > 0)] = 215
    wx_rgba = Image.fromarray(np.dstack([rgb, alpha]), mode="RGBA")

    # 3. 合成真实无水印地理底图 + 气象等值线 + 经 GCJ-02 偏移校正的高德中文县市注记
    if _in_china(lat, lon):
        gcj_lat, gcj_lon = wgs84_to_gcj02(lat, lon)
        basemap = _compose_tile_crop("amap7", gcj_lat, gcj_lon, zoom, map_w, map_h)
        if basemap is None:
            basemap = Image.new("RGBA", (map_w, map_h), (242, 245, 249, 255))
        map_comp = Image.alpha_composite(basemap, wx_rgba)
        cn_labels = _compose_tile_crop("amap8", gcj_lat, gcj_lon, zoom, map_w, map_h)
        if cn_labels is not None:
            map_comp = Image.alpha_composite(map_comp, cn_labels)
    else:
        basemap = _compose_tile_crop("osm", lat, lon, zoom, map_w, map_h)
        if basemap is None:
            basemap = Image.new("RGBA", (map_w, map_h), (242, 245, 249, 255))
        map_comp = Image.alpha_composite(basemap, wx_rgba)

    canvas = Image.new("RGB", (width, height), (248, 250, 253))
    canvas.paste(map_comp.convert("RGB"), (0, header_h))
    draw = ImageDraw.Draw(canvas)

    f_hdr = _font_safe(14)
    f_pin = _font_safe(13)
    f_leg = _font_safe(11)

    # 顶部标题栏
    draw.rectangle([(0, 0), (width, header_h)], fill=(20, 24, 34))
    run_id = meta.get("run_id") or "LIVE"
    fh = frame.get("fh", 0)
    center_val = float(phys[map_h // 2, map_w // 2])
    region_max = float(phys.max())
    region_min = float(phys.min())

    loc_prefix = f"{city_name} · " if city_name else ""
    header_left = f"{loc_prefix}{title_txt} ({unit_txt})  |  {run_id} +{fh:02d}h"
    header_right = f"中心 {center_val:.1f}  区域极值 {region_max:.1f}  ({lat:.2f}°N, {lon:.2f}°E)"
    draw.text((12, 9), header_left, font=f_hdr, fill=(244, 247, 252))
    rb = draw.textbbox((0, 0), header_right, font=f_leg)
    rw = rb[2] - rb[0]
    draw.text((width - rw - 12, 11), header_right, font=f_leg, fill=(140, 200, 255))

    # 中心精准靶心 + 城市名称与实测值胶囊
    cx, cy = map_w // 2, header_h + map_h // 2
    draw.line([(cx - 14, cy), (cx - 7, cy)], fill=(228, 34, 48), width=2)
    draw.line([(cx + 7, cy), (cx + 14, cy)], fill=(228, 34, 48), width=2)
    draw.line([(cx, cy - 14), (cx, cy - 7)], fill=(228, 34, 48), width=2)
    draw.line([(cx, cy + 7), (cx, cy + 14)], fill=(228, 34, 48), width=2)
    draw.ellipse([(cx - 7, cy - 7), (cx + 7, cy + 7)], outline=(255, 255, 255), width=3)
    draw.ellipse([(cx - 4, cy - 4), (cx + 4, cy + 4)], fill=(228, 34, 48), outline=(255, 255, 255), width=1)

    pin_txt = f"{city_name} {center_val:.1f}{unit_txt}" if city_name else f"{center_val:.1f}{unit_txt}"
    pb = draw.textbbox((0, 0), pin_txt, font=f_pin)
    pw, ph = pb[2] - pb[0], pb[3] - pb[1]
    bx0, by0 = cx + 12, cy - (ph + 10) // 2
    draw.rounded_rectangle([bx0, by0, bx0 + pw + 14, by0 + ph + 10], radius=6, fill=(20, 24, 34), outline=(255, 255, 255), width=1)
    draw.text((bx0 + 7, by0 + 4 - pb[1]), pin_txt, font=f_pin, fill=(255, 255, 255))

    # 底部离散阶梯色阶图例条
    bar_y0 = header_h + map_h + 6
    bar_y1 = bar_y0 + 13
    vis_bins = bins[1:] if layer in ("acc_snow", "acc_precip", "snow") else bins
    n_bins = len(vis_bins)
    pad_x = 12
    bar_w = width - pad_x * 2
    for i, (th, col) in enumerate(vis_bins):
        x_a = pad_x + int(i * bar_w / n_bins)
        x_b = pad_x + int((i + 1) * bar_w / n_bins)
        draw.rectangle([(x_a, bar_y0), (x_b, bar_y1)], fill=col, outline=(80, 86, 96))
        if i % 2 == 0 or i == n_bins - 1:
            draw.text((x_a + 1, bar_y1 + 3), f"{th:g}", font=f_leg, fill=(58, 64, 74))

    buf = io.BytesIO()
    canvas.save(buf, format="PNG", optimize=True, compress_level=9)
    return buf.getvalue(), {
        "layer": layer,
        "run_id": run_id,
        "fh": fh,
        "center_val": round(center_val, 1),
        "region_max": round(region_max, 1),
        "region_min": round(region_min, 1),
    }


def _font_safe(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    return _load_font(size)
