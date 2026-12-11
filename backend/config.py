from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("GFS_DATA_DIR", str(BASE_DIR / "data")))
TEXTURE_DIR = DATA_DIR / "textures"
FRONTEND_DIR = BASE_DIR / "frontend"

DATA_DIR.mkdir(parents=True, exist_ok=True)
TEXTURE_DIR.mkdir(parents=True, exist_ok=True)

# 链路 A：Open-Meteo 缓存配置
WEATHER_CACHE_TTL_SECONDS = int(os.getenv("WEATHER_CACHE_TTL", "1200"))  # 20 分钟
GEOCODE_CACHE_TTL_SECONDS = int(os.getenv("GEOCODE_CACHE_TTL", "86400"))  # 24 小时
CACHE_MAX_ITEMS = int(os.getenv("CACHE_MAX_ITEMS", "1024"))
GRID_PRECISION_DEG = 0.1  # 经纬度网格归一化精度

# 链路 B：NOAA GFS (AWS Open Data) 切片配置
GFS_S3_BASE = "https://noaa-gfs-bdp-pds.s3.amazonaws.com"
GFS_FORECAST_HOURS = [0, 3, 6, 12, 18, 24, 36, 48, 72]
GFS_TARGET_HEIGHT = 361  # 0.5° 纬度 (90 -> -90)
GFS_TARGET_WIDTH = 720   # 0.5° 经度 (-180 -> 179.5)
GFS_SYNC_INTERVAL_SECONDS = int(os.getenv("GFS_SYNC_INTERVAL", "3600"))

# 量化编码量程（前后端严格一致，用于 8-bit 无损通道还原）
GFS_RANGES = {
    "u10": {"min": -45.0, "max": 45.0, "unit": "m/s", "scale": "linear"},
    "v10": {"min": -45.0, "max": 45.0, "unit": "m/s", "scale": "linear"},
    "t2m": {"min": -60.0, "max": 55.0, "unit": "°C", "scale": "linear"},
    "prate": {"min": 0.0, "max": 50.0, "unit": "mm/h", "scale": "sqrt"},
    "prmsl": {"min": 940.0, "max": 1060.0, "unit": "hPa", "scale": "linear"},
    "wspd": {"min": 0.0, "max": 55.0, "unit": "m/s", "scale": "linear"},
    "snod": {"min": 0.0, "max": 150.0, "unit": "cm", "scale": "sqrt"},
    "snow_rate": {"min": 0.0, "max": 20.0, "unit": "mm/h", "scale": "sqrt"},
    "acc_precip": {"min": 0.0, "max": 300.0, "unit": "mm", "scale": "sqrt"},
    "acc_snow": {"min": 0.0, "max": 150.0, "unit": "mm", "scale": "sqrt"},
}
