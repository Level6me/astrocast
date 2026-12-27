from __future__ import annotations

import asyncio
import ipaddress
import math
import re
import time
from typing import Any

import httpx

from .cache import TTLCache, quantize_coord
from .cities_data import CITY_DIRECTORY, get_preset_cities
from .config import (
    CACHE_MAX_ITEMS,
    GEOCODE_CACHE_TTL_SECONDS,
    GRID_PRECISION_DEG,
    WEATHER_CACHE_TTL_SECONDS,
)
from .weather_standards import (
    WMO_CODES,
    aqi_level_cma,
    classify_weather_phenomenon,
    describe_wmo,
)

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
AIR_QUALITY_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
NOMINATIM_REVERSE_URL = "https://nominatim.openstreetmap.org/reverse"
IP_API_URL = "http://ip-api.com/json"
IPWHOIS_URL = "https://ipwho.is"

PRESET_CITIES: list[dict[str, Any]] = get_preset_cities()

_COORD_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*[,，\s]\s*(-?\d+(?:\.\d+)?)\s*$")

def aqi_level(us_aqi: float | None) -> dict[str, str]:
    return aqi_level_cma(us_aqi)


def _clean_cn_query(q: str) -> str:
    return re.sub(r"(特别行政区|自治区|市|省|县|区)$", "", q.strip())


class OpenMeteoService:
    """链路 A：聚合 Open-Meteo 实时、逐小时、16 天预报（含降雪）、空气质量与地理编码。"""

    def __init__(self) -> None:
        self.weather_cache = TTLCache(max_items=CACHE_MAX_ITEMS, default_ttl=WEATHER_CACHE_TTL_SECONDS)
        self.geocode_cache = TTLCache(max_items=512, default_ttl=GEOCODE_CACHE_TTL_SECONDS)
        self._client: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(12.0, connect=6.0),
                limits=httpx.Limits(max_connections=30, max_keepalive_connections=15),
                headers={"User-Agent": "AstroCast/2.0"},
            )
        return self._client

    async def close(self) -> None:
        if self._client and not self._client.is_closed:
            await self._client.aclose()

    async def get_point_weather(
        self,
        lat: float,
        lon: float,
        name: str | None = None,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        q_lat, q_lon = quantize_coord(lat, lon, GRID_PRECISION_DEG)
        cache_key = f"wx:{q_lat:.2f}:{q_lon:.2f}"

        if not force_refresh:
            cached = self.weather_cache.get(cache_key)
            if cached is not None:
                res = dict(cached)
                if name:
                    res["location_name"] = name
                res["meta"] = {
                    **cached["meta"],
                    "cache_hit": True,
                    "requested_lat": round(lat, 4),
                    "requested_lon": round(lon, 4),
                }
                return res

        t0 = time.perf_counter()
        client = await self._get_client()

        forecast_params = {
            "latitude": q_lat,
            "longitude": q_lon,
            "current": ",".join([
                "temperature_2m",
                "relative_humidity_2m",
                "apparent_temperature",
                "is_day",
                "precipitation",
                "rain",
                "snowfall",
                "weather_code",
                "cloud_cover",
                "pressure_msl",
                "surface_pressure",
                "wind_speed_10m",
                "wind_direction_10m",
                "wind_gusts_10m",
            ]),
            "hourly": ",".join([
                "temperature_2m",
                "apparent_temperature",
                "relative_humidity_2m",
                "dew_point_2m",
                "precipitation_probability",
                "precipitation",
                "snowfall",
                "snow_depth",
                "weather_code",
                "pressure_msl",
                "cloud_cover",
                "cloud_cover_low",
                "cloud_cover_mid",
                "cloud_cover_high",
                "visibility",
                "wind_speed_10m",
                "wind_direction_10m",
                "wind_gusts_10m",
                "uv_index",
                "cape",
                "freezing_level_height",
            ]),
            "daily": ",".join([
                "weather_code",
                "temperature_2m_max",
                "temperature_2m_min",
                "apparent_temperature_max",
                "apparent_temperature_min",
                "sunrise",
                "sunset",
                "uv_index_max",
                "precipitation_sum",
                "snowfall_sum",
                "precipitation_probability_max",
                "wind_speed_10m_max",
                "wind_direction_10m_dominant",
            ]),
            "forecast_days": 16,
            "forecast_hours": 168,
            "timezone": "auto",
            "wind_speed_unit": "ms",
        }

        aqi_params = {
            "latitude": q_lat,
            "longitude": q_lon,
            "current": ",".join([
                "us_aqi",
                "european_aqi",
                "pm10",
                "pm2_5",
                "carbon_monoxide",
                "nitrogen_dioxide",
                "sulphur_dioxide",
                "ozone",
                "uv_index",
                "dust",
                "aerosol_optical_depth",
            ]),
            "timezone": "auto",
        }

        fc_task = client.get(FORECAST_URL, params=forecast_params)
        aqi_task = client.get(AIR_QUALITY_URL, params=aqi_params)
        fc_resp, aqi_resp = await asyncio.gather(fc_task, aqi_task, return_exceptions=True)

        if isinstance(fc_resp, Exception):
            raise RuntimeError(f"Open-Meteo 预报请求失败: {fc_resp}") from fc_resp
        fc_resp.raise_for_status()
        fc = fc_resp.json()

        aqi_data: dict[str, Any] = {}
        if not isinstance(aqi_resp, Exception) and aqi_resp.status_code == 200:
            try:
                aqi_data = aqi_resp.json().get("current") or {}
            except Exception:
                aqi_data = {}

        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)

        cur = fc.get("current") or {}

        hourly_raw = fc.get("hourly") or {}
        h_times = hourly_raw.get("time") or []
        hourly_list = []
        for idx in range(min(168, len(h_times))):
            code = (hourly_raw.get("weather_code") or [None] * len(h_times))[idx]
            h_temp = _pick(hourly_raw, "temperature_2m", idx)
            h_prec = _pick(hourly_raw, "precipitation", idx)
            h_snow = _pick(hourly_raw, "snowfall", idx)
            h_cloud = _pick(hourly_raw, "cloud_cover", idx)
            h_vis = _pick(hourly_raw, "visibility", idx)
            htext, hicon = classify_weather_phenomenon(
                precip_mm=h_prec,
                snow_cm=h_snow,
                temp_c=h_temp,
                raw_codes=[code],
                window_hours=1,
                cloud_pct=h_cloud,
                visibility_m=h_vis,
            )
            sd_m = _pick(hourly_raw, "snow_depth", idx)
            hourly_list.append({
                "time": h_times[idx],
                "temp": h_temp,
                "apparent_temp": _pick(hourly_raw, "apparent_temperature", idx),
                "humidity": _pick(hourly_raw, "relative_humidity_2m", idx),
                "dew_point": _pick(hourly_raw, "dew_point_2m", idx),
                "precip_prob": _pick(hourly_raw, "precipitation_probability", idx),
                "precip": h_prec,
                "snowfall": h_snow,  # cm
                "snow_depth_cm": round(float(sd_m) * 100.0, 1) if sd_m is not None else 0.0,
                "pressure": _pick(hourly_raw, "pressure_msl", idx),
                "cloud": h_cloud,
                "cloud_low": _pick(hourly_raw, "cloud_cover_low", idx),
                "cloud_mid": _pick(hourly_raw, "cloud_cover_mid", idx),
                "cloud_high": _pick(hourly_raw, "cloud_cover_high", idx),
                "visibility": h_vis,
                "wind_speed": _pick(hourly_raw, "wind_speed_10m", idx),
                "wind_dir": _pick(hourly_raw, "wind_direction_10m", idx),
                "wind_gusts": _pick(hourly_raw, "wind_gusts_10m", idx),
                "uv": _pick(hourly_raw, "uv_index", idx),
                "cape": _pick(hourly_raw, "cape", idx),
                "freezing_level_height": _pick(hourly_raw, "freezing_level_height", idx),
                "weather_code": code,
                "weather_text": htext,
                "weather_icon": hicon,
            })

        wmo_text, wmo_icon = classify_weather_phenomenon(
            precip_mm=cur.get("precipitation"),
            snow_cm=cur.get("snowfall"),
            temp_c=cur.get("temperature_2m"),
            raw_codes=[cur.get("weather_code")],
            window_hours=1,
            cloud_pct=cur.get("cloud_cover"),
            visibility_m=hourly_list[0]["visibility"] if hourly_list else None,
            rain_mm=cur.get("rain"),
        )

        daily_raw = fc.get("daily") or {}
        d_times = daily_raw.get("time") or []
        daily_list = []
        for idx in range(len(d_times)):
            code = (daily_raw.get("weather_code") or [None] * len(d_times))[idx]
            d_tmax = _pick(daily_raw, "temperature_2m_max", idx)
            d_tmin = _pick(daily_raw, "temperature_2m_min", idx)
            d_prec = _pick(daily_raw, "precipitation_sum", idx)
            d_snow = _pick(daily_raw, "snowfall_sum", idx)
            d_tmid = (
                (float(d_tmax) + float(d_tmin)) / 2.0
                if (d_tmax is not None and d_tmin is not None)
                else (d_tmin if d_tmin is not None else d_tmax)
            )
            dtext, dicon = classify_weather_phenomenon(
                precip_mm=d_prec,
                snow_cm=d_snow,
                temp_c=d_tmid,
                raw_codes=[code],
                window_hours=24,
            )
            daily_list.append({
                "date": d_times[idx],
                "temp_max": d_tmax,
                "temp_min": d_tmin,
                "apparent_max": _pick(daily_raw, "apparent_temperature_max", idx),
                "apparent_min": _pick(daily_raw, "apparent_temperature_min", idx),
                "sunrise": _pick(daily_raw, "sunrise", idx),
                "sunset": _pick(daily_raw, "sunset", idx),
                "uv_max": _pick(daily_raw, "uv_index_max", idx),
                "precip_sum": d_prec,
                "snowfall_sum": d_snow,  # cm
                "precip_prob_max": _pick(daily_raw, "precipitation_probability_max", idx),
                "wind_max": _pick(daily_raw, "wind_speed_10m_max", idx),
                "wind_dir": _pick(daily_raw, "wind_direction_10m_dominant", idx),
                "weather_code": code,
                "weather_text": dtext,
                "weather_icon": dicon,
            })

        us_aqi = aqi_data.get("us_aqi")
        level_info = aqi_level(us_aqi)

        payload = {
            "location_name": name or f"{q_lat:.2f}°, {q_lon:.2f}°",
            "grid_lat": q_lat,
            "grid_lon": q_lon,
            "elevation": fc.get("elevation"),
            "timezone": fc.get("timezone"),
            "timezone_abbreviation": fc.get("timezone_abbreviation"),
            "current": {
                "time": cur.get("time"),
                "temp": cur.get("temperature_2m"),
                "apparent_temp": cur.get("apparent_temperature"),
                "humidity": cur.get("relative_humidity_2m"),
                "is_day": bool(cur.get("is_day", 1)),
                "precip": cur.get("precipitation"),
                "rain": cur.get("rain"),
                "snowfall": cur.get("snowfall"),
                "snow_depth_cm": hourly_list[0]["snow_depth_cm"] if hourly_list else 0.0,
                "cloud": cur.get("cloud_cover"),
                "pressure_msl": cur.get("pressure_msl"),
                "surface_pressure": cur.get("surface_pressure"),
                "wind_speed": cur.get("wind_speed_10m"),
                "wind_dir": cur.get("wind_direction_10m"),
                "wind_gusts": cur.get("wind_gusts_10m"),
                "weather_code": cur.get("weather_code"),
                "weather_text": wmo_text,
                "weather_icon": wmo_icon,
                "uv": aqi_data.get("uv_index") if aqi_data.get("uv_index") is not None else (hourly_list[0]["uv"] if hourly_list else None),
                "visibility": hourly_list[0]["visibility"] if hourly_list else None,
                "dew_point": hourly_list[0]["dew_point"] if hourly_list else None,
                "cape": hourly_list[0]["cape"] if hourly_list else None,
                "freezing_level_height": hourly_list[0]["freezing_level_height"] if hourly_list else None,
            },
            "aqi": {
                "us_aqi": us_aqi,
                "eu_aqi": aqi_data.get("european_aqi"),
                "level": level_info["label"],
                "tone": level_info["tone"],
                "pm2_5": aqi_data.get("pm2_5"),
                "pm10": aqi_data.get("pm10"),
                "o3": aqi_data.get("ozone"),
                "no2": aqi_data.get("nitrogen_dioxide"),
                "so2": aqi_data.get("sulphur_dioxide"),
                "co": aqi_data.get("carbon_monoxide"),
                "dust": aqi_data.get("dust"),
                "aod": aqi_data.get("aerosol_optical_depth"),
            },
            "hourly": hourly_list,
            "daily": daily_list,
            "meta": {
                "source": "Open-Meteo (GFS/ECMWF Blend)",
                "cache_hit": False,
                "upstream_ms": elapsed_ms,
                "grid_step_deg": GRID_PRECISION_DEG,
                "requested_lat": round(lat, 4),
                "requested_lon": round(lon, 4),
            },
        }

        self.weather_cache.set(cache_key, payload)
        return payload

    async def search_cities(self, query: str, count: int = 10, force_remote: bool = False) -> list[dict[str, Any]]:
        q = query.strip()
        if not q:
            return PRESET_CITIES[:count]

        # 0. 支持直接输入经纬度坐标（如 "39.9, 116.4" 或 "31.23 121.47"）
        m = _COORD_RE.match(q)
        if m:
            lat_v, lon_v = float(m.group(1)), float(m.group(2))
            if -90.0 <= lat_v <= 90.0 and -180.0 <= lon_v <= 180.0:
                return [{
                    "name": f"{lat_v:.2f}°, {lon_v:.2f}°",
                    "admin1": "自定义坐标",
                    "country": "全球定位",
                    "country_code": "",
                    "lat": round(lat_v, 4),
                    "lon": round(lon_v, 4),
                }]

        q_clean = _clean_cn_query(q)
        q_low = q.lower()
        q_clean_low = q_clean.lower()

        cache_key = f"geo:{q_low}:{count}:{'r' if force_remote else 'f'}"
        cached = self.geocode_cache.get(cache_key)
        if cached is not None:
            return cached

        # 1. 本地 427 座全中国地级市及全球城市极速索引（<0.5ms 命中）
        local_exact: list[dict[str, Any]] = []
        local_prefix: list[dict[str, Any]] = []
        local_partial: list[dict[str, Any]] = []
        for c in CITY_DIRECTORY:
            cn = c["name"].lower()
            en = c.get("en", "").lower()
            ad = c.get("admin1", "").lower()
            co = c.get("country", "").lower()
            if q_low in (cn, en) or (q_clean_low and q_clean_low in (cn, en)):
                local_exact.append(c)
            elif cn.startswith(q_low) or en.startswith(q_low) or (q_clean_low and cn.startswith(q_clean_low)):
                local_prefix.append(c)
            elif (
                q_low in cn
                or q_low in en
                or q_low in ad
                or q_low in co
                or (q_clean_low and (q_clean_low in cn or q_clean_low in ad))
            ):
                local_partial.append(c)

        local_matches = local_exact + local_prefix + local_partial

        # 核心提速：本地已精确命中，或前缀/模糊命中 >= 3 个且未强制查远端时，直接 0.5ms 短路返回！
        if not force_remote and (len(local_exact) > 0 or len(local_matches) >= 3):
            fast_res = [
                {
                    "name": c["name"],
                    "admin1": c.get("admin1") or "",
                    "country": c.get("country") or "",
                    "country_code": c.get("country_code") or "",
                    "lat": c["lat"],
                    "lon": c["lon"],
                }
                for c in local_matches[:count]
            ]
            self.geocode_cache.set(cache_key, fast_res)
            return fast_res

        # 2. 仅当本地未命中（区县/乡镇/景区/海外小城）时才并发请求在线双源，且严格收紧超时
        client = await self._get_client()
        search_term = q_clean if q_clean else q

        async def fetch_nominatim() -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            try:
                resp = await client.get(
                    NOMINATIM_URL,
                    params={
                        "q": q,
                        "format": "jsonv2",
                        "addressdetails": 1,
                        "accept-language": "zh-CN",
                        "limit": min(count, 6),
                    },
                    headers={"User-Agent": "AstroCast/2.0 (geocoding-service)"},
                    timeout=3.0,
                )
                if resp.status_code != 200:
                    return out
                items = resp.json() or []

                def rank(it: dict[str, Any]) -> tuple[int, float]:
                    cls = it.get("class") or ""
                    priority = 0 if cls in ("boundary", "place") else 1
                    return (priority, -float(it.get("importance") or 0.0))

                for it in sorted(items, key=rank):
                    addr = it.get("address") or {}
                    name = (
                        it.get("name")
                        or addr.get("city")
                        or addr.get("county")
                        or addr.get("town")
                        or addr.get("village")
                        or (it.get("display_name") or "").split(",")[0].strip()
                    )
                    if not name:
                        continue
                    admin_parts = []
                    for k in ("state", "city", "county"):
                        v = addr.get(k)
                        if v and v != name and v not in admin_parts:
                            admin_parts.append(v)
                    out.append({
                        "name": name,
                        "admin1": " · ".join(admin_parts[:2]),
                        "country": addr.get("country") or "",
                        "country_code": (addr.get("country_code") or "").upper(),
                        "lat": round(float(it["lat"]), 4),
                        "lon": round(float(it["lon"]), 4),
                    })
            except Exception:
                pass
            return out

        async def fetch_open_meteo() -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            try:
                resp = await client.get(
                    GEOCODING_URL,
                    params={"name": search_term, "count": count, "language": "zh", "format": "json"},
                    timeout=2.5,
                )
                if resp.status_code == 200:
                    for item in resp.json().get("results") or []:
                        out.append({
                            "name": item.get("name"),
                            "admin1": item.get("admin1") or "",
                            "country": item.get("country") or "",
                            "country_code": item.get("country_code") or "",
                            "lat": round(float(item["latitude"]), 4),
                            "lon": round(float(item["longitude"]), 4),
                        })
            except Exception:
                pass
            return out

        nom_list, om_list = await asyncio.gather(fetch_nominatim(), fetch_open_meteo())

        merged: list[dict[str, Any]] = []
        seen: set[tuple[str, int, int]] = set()
        seen_coord: set[tuple[int, int]] = set()
        for item in local_matches + nom_list + om_list:
            nm = str(item.get("name") or "").strip()
            if not nm:
                continue
            c_bucket = (round(item["lat"] * 8), round(item["lon"] * 8))
            key = (_clean_cn_query(nm).lower(), c_bucket[0], c_bucket[1])
            if key in seen or c_bucket in seen_coord:
                continue
            seen.add(key)
            seen_coord.add(c_bucket)
            merged.append({
                "name": nm,
                "admin1": item.get("admin1") or "",
                "country": item.get("country") or "",
                "country_code": item.get("country_code") or "",
                "lat": item["lat"],
                "lon": item["lon"],
            })
            if len(merged) >= count:
                break

        self.geocode_cache.set(cache_key, merged)
        return merged

    async def reverse_geocode(self, lat: float, lon: float) -> dict[str, Any]:
        """将 GPS 经纬度精准还原为真实行政区划中文名称（优先 Nominatim 真实市/区县边界，防止鄂州等近邻城市被误吸附到武汉）。"""
        r_lat = round(round(lat / 0.02) * 0.02, 3)
        r_lon = round(round(lon / 0.02) * 0.02, 3)
        cache_key = f"rev:{r_lat:.3f}:{r_lon:.3f}"
        cached = self.geocode_cache.get(cache_key)
        if cached is not None:
            return cached

        # 1. 仅当坐标严格位于内置城市主城区中心 <= 6km 内时直接 0ms 返回，避免 28km 半径跨市误吸附
        best_city = None
        best_km = 99999.0
        for c in CITY_DIRECTORY:
            km = _haversine_km(lat, lon, c["lat"], c["lon"])
            if km < best_km:
                best_km = km
                best_city = c

        if best_city is not None and best_km <= 6.0:
            res = {
                "name": best_city["name"],
                "admin1": best_city.get("admin1") or "",
                "country": best_city.get("country") or "",
                "lat": round(lat, 4),
                "lon": round(lon, 4),
                "distance_km": round(best_km, 1),
            }
            self.geocode_cache.set(cache_key, res)
            return res

        # 2. 优先使用 Nominatim 逆地理编码（zoom=12 精确识别地级市与区县真实行政边界，如鄂州市/华容区）
        client = await self._get_client()
        try:
            resp = await client.get(
                NOMINATIM_REVERSE_URL,
                params={
                    "lat": round(lat, 5),
                    "lon": round(lon, 5),
                    "format": "jsonv2",
                    "accept-language": "zh-CN",
                    "zoom": 12,
                },
                headers={"User-Agent": "AstroCast/2.0 (reverse-geocoding)"},
                timeout=4.0,
            )
            if resp.status_code == 200:
                data = resp.json() or {}
                addr = data.get("address") or {}
                raw_city = addr.get("city") or addr.get("municipality") or ""
                raw_sub = addr.get("county") or addr.get("city_district") or addr.get("district") or addr.get("town") or ""
                clean_city = _clean_cn_query(raw_city) if len(raw_city) > 2 and raw_city.endswith("市") else raw_city
                if clean_city and raw_sub and raw_sub != raw_city and raw_sub != clean_city:
                    name = f"{clean_city} · {raw_sub}"
                else:
                    name = clean_city or raw_sub or addr.get("state") or data.get("name")
                if name:
                    res = {
                        "name": name,
                        "admin1": addr.get("state") or "",
                        "country": addr.get("country") or "",
                        "lat": round(lat, 4),
                        "lon": round(lon, 4),
                    }
                    self.geocode_cache.set(cache_key, res)
                    return res
        except Exception:
            pass

        # 3. Nominatim 超时时兜底使用最近本地城市（<= 35km）
        if best_city is not None and best_km <= 35.0:
            res = {
                "name": best_city["name"],
                "admin1": best_city.get("admin1") or "",
                "country": best_city.get("country") or "",
                "lat": round(lat, 4),
                "lon": round(lon, 4),
                "distance_km": round(best_km, 1),
            }
            self.geocode_cache.set(cache_key, res)
            return res

        return {
            "name": f"{lat:.2f}°, {lon:.2f}°",
            "admin1": "",
            "country": "",
            "lat": round(lat, 4),
            "lon": round(lon, 4),
        }

    async def locate_by_ip(self, client_ip: str | None) -> dict[str, Any]:
        """根据客户端公网 IP 自动解析城市与经纬度（支持 HTTP 非安全上下文兜底定位）。"""
        ip_str = _sanitize_public_ip(client_ip)
        cache_key = f"iploc:{ip_str or 'self'}"
        cached = self.geocode_cache.get(cache_key)
        if cached is not None:
            return cached

        client = await self._get_client()
        result: dict[str, Any] | None = None

        # 主源：ip-api.com（原生简体中文）
        try:
            url = f"{IP_API_URL}/{ip_str}" if ip_str else IP_API_URL
            resp = await client.get(
                url,
                params={"lang": "zh-CN", "fields": "status,country,regionName,city,lat,lon,query"},
                timeout=4.0,
            )
            if resp.status_code == 200:
                d = resp.json() or {}
                if d.get("status") == "success" and d.get("lat") is not None and d.get("lon") is not None:
                    raw_city = str(d.get("city") or d.get("regionName") or d.get("country") or "").strip()
                    name = _clean_cn_query(raw_city) if len(raw_city) > 2 and raw_city.endswith("市") else (raw_city or "当前位置")
                    result = {
                        "name": name,
                        "admin1": str(d.get("regionName") or ""),
                        "country": str(d.get("country") or ""),
                        "lat": round(float(d["lat"]), 4),
                        "lon": round(float(d["lon"]), 4),
                        "source": "ip",
                    }
        except Exception:
            pass

        # 备源：ipwho.is
        if result is None:
            try:
                url = f"{IPWHOIS_URL}/{ip_str}" if ip_str else f"{IPWHOIS_URL}/"
                resp = await client.get(url, timeout=4.0)
                if resp.status_code == 200:
                    d = resp.json() or {}
                    if d.get("success") and d.get("latitude") is not None and d.get("longitude") is not None:
                        lat_v, lon_v = float(d["latitude"]), float(d["longitude"])
                        rev = await self.reverse_geocode(lat_v, lon_v)
                        result = {
                            "name": rev.get("name") or str(d.get("city") or "当前位置"),
                            "admin1": rev.get("admin1") or str(d.get("region") or ""),
                            "country": rev.get("country") or str(d.get("country") or ""),
                            "lat": round(lat_v, 4),
                            "lon": round(lon_v, 4),
                            "source": "ip",
                        }
            except Exception:
                pass

        if result is None:
            raise RuntimeError("IP 自动定位暂不可用")

        self.geocode_cache.set(cache_key, result, ttl=3600)
        return result


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def _sanitize_public_ip(raw_ip: str | None) -> str | None:
    if not raw_ip:
        return None
    candidate = raw_ip.split(",")[0].strip()
    try:
        ip_obj = ipaddress.ip_address(candidate)
        if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_reserved or ip_obj.is_link_local:
            return None
        return str(ip_obj)
    except ValueError:
        return None


def _pick(mapping: dict[str, Any], key: str, idx: int) -> Any:
    arr = mapping.get(key)
    if not arr or idx >= len(arr):
        return None
    return arr[idx]
