from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .astro_engine import AstroEngine, AuroraEngine
from .cities_data import CITY_DIRECTORY
from .config import DATA_DIR, FRONTEND_DIR, GFS_SYNC_INTERVAL_SECONDS, TEXTURE_DIR
from .gfs_pipeline import GFSPipeline
from .glow_engine import GlowEngine
from .open_meteo import OpenMeteoService, PRESET_CITIES
from .poster_bridge import PosterBridge
from .quake_engine import QuakeEngine
from .scenic_engine import ScenicEngine, evaluate_local_city_scenic
from .space_events_engine import (
    SolarFlareEngine,
    StationPassEngine,
    TyphoonEngine,
    get_upcoming_celestial_events,
)
from .storm_tracker import StormTracker

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("gfs.app")

SUBS_PATH = DATA_DIR / "subscriptions.json"
weather_service = OpenMeteoService()
gfs_pipeline = GFSPipeline()
storm_tracker = StormTracker()
glow_engine = GlowEngine()
astro_engine = AstroEngine()
aurora_engine = AuroraEngine()
scenic_engine = ScenicEngine()
station_engine = StationPassEngine()
flare_engine = SolarFlareEngine()
typhoon_engine = TyphoonEngine()
quake_engine = QuakeEngine()
_sync_task: asyncio.Task[Any] | None = None
_poster_task: asyncio.Task[Any] | None = None


class SubscriptionIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    lat: float = Field(..., ge=-90.0, le=90.0)
    lon: float = Field(..., ge=-180.0, le=180.0)
    admin1: str = ""
    country: str = ""


class PosterConfigIn(BaseModel):
    enabled: bool = False
    server_url: str = ""
    push_key: str = ""
    channel: str = "weather"
    subchannel_mode: str = "by_type"
    gfs_public_url: str = ""
    enable_live_card: bool = True
    enable_widget_progress: bool = True
    enable_daily_brief: bool = True
    enable_alerts: bool = True
    enable_gfs_bulletin: bool = True
    enable_storm_tracker: bool = True
    enable_glow: bool = True
    enable_astro: bool = True
    enable_aurora: bool = True
    enable_scenic: bool = True
    enable_station_pass: bool = True
    enable_typhoon: bool = True
    enable_quake: bool = True
    live_card_interval_min: int = Field(default=30, ge=10, le=360)
    storm_interval_hours: int = Field(default=3, ge=1, le=24)
    morning_time: str = "07:30"
    evening_time: str = "20:00"
    alert_snow_mm: float = Field(default=2.0, ge=0.1, le=200.0)
    alert_rain_mm: float = Field(default=15.0, ge=1.0, le=500.0)
    alert_temp_drop_c: float = Field(default=8.0, ge=2.0, le=30.0)
    alert_wind_ms: float = Field(default=12.0, ge=3.0, le=60.0)
    alert_aqi: int = Field(default=150, ge=50, le=500)
    alert_cape: float = Field(default=1500.0, ge=300.0, le=5000.0)
    alert_dust: float = Field(default=150.0, ge=30.0, le=2000.0)
    storm_snow_cm: float = Field(default=3.0, ge=0.5, le=100.0)
    storm_rain_mm: float = Field(default=35.0, ge=5.0, le=300.0)
    storm_cold_drop_c: float = Field(default=10.0, ge=4.0, le=30.0)
    storm_wind_ms: float = Field(default=14.0, ge=5.0, le=50.0)
    glow_threshold: int = Field(default=70, ge=30, le=95)
    astro_threshold: int = Field(default=75, ge=30, le=95)
    aurora_kp_threshold: float = Field(default=6.0, ge=4.0, le=9.0)
    scenic_threshold: int = Field(default=70, ge=30, le=95)
    station_min_elev: int = Field(default=35, ge=15, le=75)
    glow_lead_min: int = Field(default=90, ge=30, le=180)
    astro_eval_time: str = "19:30"
    scenic_eval_time: str = "20:15"
    typhoon_alert_km: int = Field(default=1500, ge=300, le=3000)
    quake_china_mag: float = Field(default=4.5, ge=2.0, le=8.0)
    quake_local_km: int = Field(default=500, ge=50, le=2000)
    quake_local_mag: float = Field(default=3.0, ge=1.5, le=7.0)
    quake_global_mag: float = Field(default=6.5, ge=4.5, le=9.0)
    global_push_window_enabled: bool = False
    global_push_start: str = "07:00"
    global_push_end: str = "22:30"
    global_window_action: str = "mute"
    global_window_allow_critical: bool = True
    module_settings: dict[str, dict[str, Any]] | None = None


class PosterPushIn(BaseModel):
    kind: str = Field(default="all")  # live_card | daily_brief | alert_test | gfs_bulletin | storm_tracker | glow | astro | aurora | scenic | station | typhoon | all
    city_name: str | None = None
    lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    lon: float | None = Field(default=None, ge=-180.0, le=180.0)


def _load_subscriptions() -> list[dict[str, Any]]:
    if SUBS_PATH.exists():
        try:
            data = json.loads(SUBS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except Exception as exc:
            logger.warning("Failed to read subscriptions.json: %s", exc)
    return []


def _save_subscriptions(items: list[dict[str, Any]]) -> None:
    SUBS_PATH.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


poster_bridge = PosterBridge(
    weather_service=weather_service,
    gfs_pipeline=gfs_pipeline,
    subs_loader=_load_subscriptions,
    storm_tracker=storm_tracker,
    glow_engine=glow_engine,
    astro_engine=astro_engine,
    aurora_engine=aurora_engine,
    scenic_engine=scenic_engine,
    station_engine=station_engine,
    flare_engine=flare_engine,
    typhoon_engine=typhoon_engine,
    quake_engine=quake_engine,
)


async def _periodic_gfs_sync() -> None:
    """后台守护协程：启动即确保首帧就绪，随后周期性检测最新 GFS Run。"""
    while True:
        try:
            await gfs_pipeline.sync_latest(force=False)
        except Exception as exc:
            logger.error("Periodic GFS sync error: %s", exc)
        await asyncio.sleep(GFS_SYNC_INTERVAL_SECONDS)


async def _periodic_poster_scheduler() -> None:
    """后台定时推送调度协程：每 60 秒检查 Poster 实时卡、早晚报、突变告警与 GFS 快报。"""
    await asyncio.sleep(15)
    while True:
        try:
            await poster_bridge.scheduler_tick()
        except Exception as exc:
            logger.error("Poster scheduler tick error: %s", exc)
        await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _sync_task, _poster_task
    _sync_task = asyncio.create_task(_periodic_gfs_sync())
    _poster_task = asyncio.create_task(_periodic_poster_scheduler())
    try:
        yield
    finally:
        for t in (_sync_task, _poster_task):
            if t and not t.done():
                t.cancel()
        await weather_service.close()


app = FastAPI(
    title="AstroCast",
    version="1.2.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
async def health() -> dict[str, Any]:
    status = gfs_pipeline.get_status()
    return {
        "status": "ok",
        "gfs_run": status.get("run_id"),
        "gfs_frames": len(status.get("frames") or []),
        "gfs_syncing": status.get("syncing"),
        "subscriptions": len(_load_subscriptions()),
        "weather_cache": weather_service.weather_cache.stats(),
        "geocode_cache": weather_service.geocode_cache.stats(),
    }


@app.get("/api/weather/point")
async def get_weather_point(
    lat: float = Query(..., ge=-90.0, le=90.0),
    lon: float = Query(..., ge=-180.0, le=180.0),
    name: str | None = Query(default=None),
    refresh: bool = Query(default=False),
) -> dict[str, Any]:
    try:
        return await weather_service.get_point_weather(lat=lat, lon=lon, name=name, force_refresh=refresh)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/geocode")
async def geocode_cities(
    q: str = Query(default=""),
    count: int = Query(default=10, ge=1, le=16),
    remote: bool = Query(default=False),
) -> dict[str, Any]:
    results = await weather_service.search_cities(q, count=count, force_remote=remote)
    return {"query": q, "results": results}


@app.get("/api/cities/presets")
async def preset_cities() -> dict[str, Any]:
    return {"results": PRESET_CITIES}


@app.get("/api/cities/index")
async def cities_compact_index() -> JSONResponse:
    """下发 427 座内置城市紧凑数组给浏览器做 0ms 本地即时模糊匹配（~14KB）。"""
    rows = [
        [c["name"], c.get("en", ""), c.get("admin1", ""), c.get("country", ""), c["lat"], c["lon"]]
        for c in CITY_DIRECTORY
    ]
    return JSONResponse(
        content={"rows": rows},
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/api/reverse-geocode")
async def reverse_geocode_point(
    lat: float = Query(..., ge=-90.0, le=90.0),
    lon: float = Query(..., ge=-180.0, le=180.0),
) -> dict[str, Any]:
    return await weather_service.reverse_geocode(lat=lat, lon=lon)


@app.get("/api/locate/ip")
async def locate_by_ip(request: Request) -> dict[str, Any]:
    client_ip = (
        request.headers.get("cf-connecting-ip")
        or request.headers.get("x-real-ip")
        or request.headers.get("x-forwarded-for")
        or (request.client.host if request.client else None)
    )
    try:
        return await weather_service.locate_by_ip(client_ip)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/subscriptions")
async def list_subscriptions() -> dict[str, Any]:
    return {"items": _load_subscriptions()}


@app.post("/api/subscriptions")
async def add_subscription(body: SubscriptionIn) -> dict[str, Any]:
    items = _load_subscriptions()
    sub_id = f"{round(body.lat, 2):.2f},{round(body.lon, 2):.2f}"
    existing = next((x for x in items if x.get("id") == sub_id), None)
    if existing:
        existing["name"] = body.name.strip()
        if body.admin1:
            existing["admin1"] = body.admin1
        if body.country:
            existing["country"] = body.country
        _save_subscriptions(items)
        return {"item": existing, "items": items, "existed": True}

    new_item = {
        "id": sub_id,
        "name": body.name.strip(),
        "admin1": body.admin1.strip(),
        "country": body.country.strip(),
        "lat": round(body.lat, 4),
        "lon": round(body.lon, 4),
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    items.insert(0, new_item)
    _save_subscriptions(items)
    return {"item": new_item, "items": items, "existed": False}


@app.delete("/api/subscriptions")
async def remove_subscription(sub_id: str = Query(..., min_length=3)) -> dict[str, Any]:
    items = _load_subscriptions()
    next_items = [x for x in items if x.get("id") != sub_id]
    _save_subscriptions(next_items)
    return {"removed": len(items) - len(next_items), "items": next_items}


@app.get("/api/gfs/meta")
async def get_gfs_meta() -> dict[str, Any]:
    return gfs_pipeline.get_status()


@app.post("/api/gfs/sync")
async def trigger_gfs_sync(force: bool = Query(default=False)) -> dict[str, Any]:
    if not gfs_pipeline.syncing:
        asyncio.create_task(gfs_pipeline.sync_latest(force=force))
    return {"accepted": True, "status": gfs_pipeline.get_status()}


@app.post("/api/cache/clear")
async def clear_cache() -> dict[str, Any]:
    w_cleared = weather_service.weather_cache.clear()
    g_cleared = weather_service.geocode_cache.clear()
    return {"cleared_weather": w_cleared, "cleared_geocode": g_cleared}


@app.get("/api/poster/config")
async def get_poster_config() -> dict[str, Any]:
    return poster_bridge.get_public_config()


@app.post("/api/poster/config")
async def save_poster_config(body: PosterConfigIn) -> dict[str, Any]:
    return poster_bridge.update_config(body.model_dump())


@app.post("/api/poster/push")
async def trigger_poster_push(body: PosterPushIn) -> dict[str, Any]:
    city = None
    if body.city_name and body.lat is not None and body.lon is not None:
        city = {"name": body.city_name, "lat": body.lat, "lon": body.lon}
    try:
        return await poster_bridge.trigger_manual_push(kind=body.kind, city=city)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/glow")
async def get_glow_forecast(
    lat: float = Query(..., ge=-90.0, le=90.0),
    lon: float = Query(..., ge=-180.0, le=180.0),
    name: str | None = Query(default=None),
    refresh: bool = Query(default=False),
) -> dict[str, Any]:
    """基于高/中/低云分层 + 太阳方位角上游 140/240km 光路检测 + AOD 气溶胶计算未来 7 天朝霞与晚霞评分。"""
    aqi_val = None
    aod_val = None
    try:
        wx = await weather_service.get_point_weather(lat=lat, lon=lon, name=name, force_refresh=False)
        aqi_obj = wx.get("aqi") or {}
        aqi_val = aqi_obj.get("us_aqi")
        aod_val = aqi_obj.get("aod")
    except Exception:
        aqi_val = None
        aod_val = None
    try:
        res, best_spots = await asyncio.gather(
            glow_engine.get_glow_forecast(
                lat=lat, lon=lon, name=name or "", aqi_val=aqi_val, aod_val=aod_val, force_refresh=refresh
            ),
            glow_engine.get_china_best_glow_spots(focus_kind="sunset", day_index=0, top_k=5, force_refresh=refresh),
        )
        res["national_best_spots"] = best_spots
        return res
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/scenic")
async def get_scenic_forecast(
    lat: float | None = Query(default=None, ge=-90.0, le=90.0),
    lon: float | None = Query(default=None, ge=-180.0, le=180.0),
    name: str | None = Query(default=None),
    refresh: bool = Query(default=False),
) -> dict[str, Any]:
    """批量评估全国高山云海、日照金山、雾凇与赏雪最佳观赏地区 Top 5，并附带订阅城市本地观看指数。"""
    try:
        scenic_data = await scenic_engine.get_national_scenic_forecast(top_k=5, force_refresh=refresh)
        if lat is not None and lon is not None:
            targets = [{"name": name or f"{lat:.2f}°, {lon:.2f}°", "lat": lat, "lon": lon}]
        else:
            targets = _load_subscriptions()[:3]
        local_list: list[dict[str, Any]] = []
        for c in targets:
            try:
                wx = await weather_service.get_point_weather(c["lat"], c["lon"], name=c["name"], force_refresh=False)
                local_list.append(evaluate_local_city_scenic(c, wx, scenic_data=scenic_data))
            except Exception:
                continue
        return {**scenic_data, "local_cities": local_list}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/astro")
async def get_astro_forecast(
    lat: float = Query(..., ge=-90.0, le=90.0),
    lon: float = Query(..., ge=-180.0, le=180.0),
    name: str | None = Query(default=None),
    refresh: bool = Query(default=False),
) -> dict[str, Any]:
    """评估指定城市今夜天文观星评分、连续晴空观测窗、月相照明率、活跃流星雨、稀缺天象、空间站过境及全国最佳观看地区 Top 5。"""
    try:
        wx, best_spots = await asyncio.gather(
            weather_service.get_point_weather(lat=lat, lon=lon, name=name, force_refresh=refresh),
            astro_engine.get_china_best_spots(top_k=5, force_refresh=refresh),
        )
        res = astro_engine.evaluate_tonight(wx)
        res["national_best_spots"] = best_spots
        res["celestial_events"] = get_upcoming_celestial_events(window_days=10)
        res["station_passes"] = await station_engine.get_visible_passes(
            lat=lat, lon=lon, min_elev=float(poster_bridge.config.get("station_min_elev") or 35), wx=wx, force_refresh=refresh
        )
        return res
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/aurora")
async def get_aurora_forecast(
    lat: float = Query(default=39.9042, ge=-90.0, le=90.0),
    lon: float = Query(default=116.4074, ge=-180.0, le=180.0),
    name: str | None = Query(default=None),
    refresh: bool = Query(default=False),
) -> dict[str, Any]:
    """查询 NOAA SWPC 实时与未来 24h 地磁暴 Kp 指数、太阳耀斑前置监测、本地极光研判及全国最佳极光观测地 Top 5。"""
    avg_night_cloud = None
    try:
        wx = await weather_service.get_point_weather(lat=lat, lon=lon, name=name, force_refresh=False)
        avg_night_cloud = (astro_engine.evaluate_tonight(wx).get("factors") or {}).get("avg_cloud_pct")
    except Exception:
        avg_night_cloud = None
    try:
        res, flare = await asyncio.gather(
            aurora_engine.get_aurora_status(
                lat=lat, lon=lon, name=name or "", avg_night_cloud=avg_night_cloud, force_refresh=refresh
            ),
            flare_engine.get_solar_flare_status(force_refresh=refresh),
        )
        res["solar_flare"] = flare
        res["national_best_spots"] = await aurora_engine.get_china_best_aurora_spots(
            peak_kp=float(res.get("peak_kp_12h") or 0.0), top_k=5, force_refresh=refresh
        )
        return res
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/space/passes")
async def get_station_passes(
    lat: float = Query(..., ge=-90.0, le=90.0),
    lon: float = Query(..., ge=-180.0, le=180.0),
    min_elev: float = Query(default=35.0, ge=10.0, le=75.0),
    refresh: bool = Query(default=False),
) -> dict[str, Any]:
    """预报未来 48h 中国空间站（天宫 CSS）与国际空间站（ISS）在指定坐标及全国 12 大代表城市的肉眼可见过境窗口。"""
    wx = None
    try:
        wx = await weather_service.get_point_weather(lat=lat, lon=lon, force_refresh=False)
    except Exception:
        wx = None
    passes, china_passes = await asyncio.gather(
        station_engine.get_visible_passes(lat=lat, lon=lon, min_elev=min_elev, hours=48, wx=wx, force_refresh=refresh),
        station_engine.get_china_station_passes(hours=48, min_elev=min(30.0, min_elev), force_refresh=refresh),
    )
    return {"lat": lat, "lon": lon, "min_elev": min_elev, "passes": passes, "china_passes": china_passes}


@app.get("/api/space/events")
async def get_space_events(refresh: bool = Query(default=False)) -> dict[str, Any]:
    """查询未来 30 天稀缺天象日历与 NOAA 太阳 X 射线耀斑实时监测。"""
    flare = await flare_engine.get_solar_flare_status(force_refresh=refresh)
    return {
        "celestial_events": get_upcoming_celestial_events(window_days=30),
        "solar_flare": flare,
    }


@app.get("/api/typhoons")
async def get_active_typhoons(
    lat: float = Query(default=30.39, ge=-90.0, le=90.0),
    lon: float = Query(default=114.89, ge=-180.0, le=180.0),
    refresh: bool = Query(default=False),
) -> dict[str, Any]:
    """查询西北太平洋与南海当前活跃台风及距参考坐标的距离与影响研判。"""
    return await typhoon_engine.get_active_typhoons(ref_lat=lat, ref_lon=lon, force_refresh=refresh)


@app.get("/api/earthquakes")
async def get_earthquake_monitor(
    lat: float = Query(default=30.39, ge=-90.0, le=90.0),
    lon: float = Query(default=114.89, ge=-180.0, le=180.0),
    name: str | None = Query(default=None),
    refresh: bool = Query(default=False),
) -> dict[str, Any]:
    """查询 CENC + USGS 双源实时地震速报、中国（含港澳台）实时地震活动与本地预估烈度。"""
    return await quake_engine.get_earthquake_monitor(
        lat=lat, lon=lon, name=name or "", cfg=poster_bridge.config, force_refresh=refresh
    )


@app.get("/api/storms")
async def get_storm_tracks(
    city_name: str | None = Query(default=None),
    lat: float | None = Query(default=None, ge=-90.0, le=90.0),
    lon: float | None = Query(default=None, ge=-180.0, le=180.0),
    refresh: bool = Query(default=False),
) -> dict[str, Any]:
    """扫描指定城市（或全部已订阅城市）未来 15 天（逐 3 小时双模式）恶劣天气过程与积雪深度。"""
    targets: list[dict[str, Any]] = []
    if city_name and lat is not None and lon is not None:
        targets = [{"name": city_name, "lat": lat, "lon": lon}]
    else:
        targets = _load_subscriptions()

    tracks: list[dict[str, Any]] = []
    errors: list[str] = []
    for c in targets[:8]:
        try:
            active_list, _ = await storm_tracker.scan_city(c, poster_bridge.config, force_refresh=refresh)
            tracks.extend(active_list)
        except Exception as exc:
            logger.warning("Storm scan failed for %s: %s", c.get("name"), exc)
            errors.append(f"{c.get('name')}: {exc}")

    return {
        "scanned_cities": len(targets[:8]),
        "tracks": tracks,
        "errors": errors,
    }


@app.post("/api/storms/push")
async def push_storm_tracks(body: PosterPushIn) -> dict[str, Any]:
    """手动扫描并立刻向 Poster 推送/更新 15 天恶劣天气跟踪实时卡。"""
    city = None
    if body.city_name and body.lat is not None and body.lon is not None:
        city = {"name": body.city_name, "lat": body.lat, "lon": body.lon}
    try:
        return await poster_bridge.scan_and_push_storms(city=city, force_notify=True, force_refresh=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


# 静态托管 GFS 压缩纹理与前端资源
app.mount("/textures", StaticFiles(directory=str(TEXTURE_DIR)), name="textures")
app.mount("/css", StaticFiles(directory=str(FRONTEND_DIR / "css")), name="css")
app.mount("/js", StaticFiles(directory=str(FRONTEND_DIR / "js")), name="js")


@app.get("/")
async def index_page() -> FileResponse:
    return FileResponse(str(FRONTEND_DIR / "index.html"))
