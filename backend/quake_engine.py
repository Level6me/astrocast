from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from .cache import TTLCache

logger = logging.getLogger("gfs.quake")
CST = timezone(timedelta(hours=8))

CENC_EQLIST_URL = "https://api.wolfx.jp/cenc_eqlist.json"
USGS_M25_DAY_URL = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/2.5_day.geojson"

_CN_PROVINCE_KEYWORDS = (
    "北京", "天津", "上海", "重庆", "河北", "山西", "辽宁", "吉林", "黑龙江",
    "江苏", "浙江", "安徽", "福建", "江西", "山东", "河南", "湖北", "湖南",
    "广东", "海南", "四川", "贵州", "云南", "陕西", "甘肃", "青海",
    "内蒙古", "广西", "西藏", "宁夏", "新疆",
    "东海", "黄海", "渤海", "南海", "北部湾", "台湾海峡", "中国",
)
_TW_KEYWORDS = (
    "台湾", "花莲", "台东", "宜兰", "嘉义", "台南", "高雄", "台中", "台北",
    "新北", "桃园", "新竹", "苗栗", "彰化", "南投", "云林", "屏东", "澎湖",
    "金门", "马祖", "基隆", "taiwan", "hualien", "taitung", "yilan", "kaohsiung", "taipei",
)
_HK_KEYWORDS = ("香港", "hong kong")
_MO_KEYWORDS = ("澳门", "macau", "macao")
_USGS_CN_EN_KEYWORDS = (
    "china", "xinjiang", "xizang", "tibet", "sichuan", "yunnan", "qinghai",
    "gansu", "fujian", "guangdong", "hainan", "hebei", "shandong", "liaoning",
    "jilin", "heilongjiang", "shaanxi", "shanxi", "ningxia", "inner mongolia",
    "guizhou", "guangxi", "hubei", "hunan", "henan", "jiangsu", "zhejiang",
    "anhui", "jiangxi", "chongqing", "beijing", "tianjin", "shanghai",
)


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return round(2.0 * r * math.asin(min(1.0, math.sqrt(a))), 1)


def classify_china_region(lat: float, lon: float, location: str) -> tuple[bool, str]:
    """
    精准判定地震是否属于中国（包含香港、澳门、台湾及近海）。
    返回 (is_china_hmt, region_tag)。
    """
    loc = str(location or "").strip()
    low = loc.lower()

    if any(k in loc or k in low for k in _TW_KEYWORDS):
        return True, "中国台湾"
    if any(k in loc or k in low for k in _HK_KEYWORDS):
        return True, "中国香港"
    if any(k in loc or k in low for k in _MO_KEYWORDS):
        return True, "中国澳门"
    if any(k in loc for k in _CN_PROVINCE_KEYWORDS) or any(k in low for k in _USGS_CN_EN_KEYWORDS):
        return True, "中国大陆"

    # 若地名为英文海洋/岛屿名，再用台湾与港澳近海精细坐标兜底
    if 21.5 <= lat <= 25.6 and 119.2 <= lon <= 122.4:
        return True, "中国台湾"
    if 22.1 <= lat <= 22.6 and 113.4 <= lon <= 114.5:
        return True, "中国港澳"
    return False, "海外/全球"


def estimate_local_intensity(mag: float, dist_km: float, depth_km: float = 10.0) -> dict[str, Any]:
    """根据震级、震中距与震源深度估算订阅城市本地预估地震烈度（度）与震感描述。"""
    d_km = max(0.0, float(dist_km))
    h_km = max(5.0, float(depth_km or 10.0))
    hypo_km = math.sqrt(d_km * d_km + h_km * h_km)
    est = max(0.0, min(12.0, 1.45 * float(mag) - 3.65 * math.log10(max(10.0, hypo_km)) + 3.2))
    est_r = round(est, 1)

    if est_r >= 6.0:
        feel, tone, color = "强震烈度 · 立即就近避险", "danger", "#ff3b30"
    elif est_r >= 4.5:
        feel, tone, color = "明显晃动 · 注意防坠物", "danger", "#ff375f"
    elif est_r >= 3.5:
        feel, tone, color = "室内明显有感 · 悬挂物晃动", "warning", "#ff9500"
    elif est_r >= 2.0:
        feel, tone, color = "高层或静止时轻微有感", "accent", "#007aff"
    else:
        feel, tone, color = "本地基本无感", "neutral", "#8e8e93"

    return {
        "intensity": est_r,
        "feel": feel,
        "tone": tone,
        "color": color,
        "hypo_km": round(hypo_km, 1),
        "s_wave_sec": int(round(hypo_km / 3.5)),
    }


def _mag_style(mag: float) -> tuple[str, str]:
    if mag >= 6.5:
        return "danger", "#ff3b30"
    if mag >= 5.0:
        return "danger", "#ff375f"
    if mag >= 4.0:
        return "warning", "#ff9500"
    if mag >= 3.0:
        return "accent", "#007aff"
    return "neutral", "#8e8e93"


def parse_cenc_eqlist(raw: Any) -> list[dict[str, Any]]:
    """解析中国地震台网（CENC / wolfx 镜像）实时速报 JSON。"""
    if not isinstance(raw, dict):
        return []
    out: list[dict[str, Any]] = []
    for k, item in raw.items():
        if not isinstance(item, dict) or not str(k).startswith("No"):
            continue
        try:
            mag = float(item.get("magnitude"))
            lat = float(item.get("latitude"))
            lon = float(item.get("longitude"))
        except (TypeError, ValueError):
            continue
        depth = 10.0
        try:
            depth = float(item.get("depth") or 10.0)
        except (TypeError, ValueError):
            depth = 10.0
        t_str = str(item.get("time") or "").strip()
        ts = 0.0
        try:
            dt = datetime.strptime(t_str[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=CST)
            ts = dt.timestamp()
            t_cst = dt.strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            t_cst = t_str
        loc = str(item.get("location") or item.get("placeName") or "未知震中").strip()
        is_cn, reg_tag = classify_china_region(lat, lon, loc)
        ev_id = str(item.get("EventID") or hashlib.sha1(f"cenc:{t_cst}:{lat:.2f}:{lon:.2f}".encode()).hexdigest()[:12])
        out.append({
            "id": ev_id,
            "source": "CENC",
            "status": "正式测定" if str(item.get("type") or "").lower() == "reviewed" else "自动测定",
            "time_cst": t_cst,
            "ts": ts,
            "location": loc,
            "magnitude": round(mag, 1),
            "depth_km": round(depth, 1),
            "lat": round(lat, 3),
            "lon": round(lon, 3),
            "epicenter_intensity": str(item.get("intensity") or ""),
            "is_china_hmt": is_cn,
            "region_tag": reg_tag,
        })
    return out


def parse_usgs_geojson(raw: Any) -> list[dict[str, Any]]:
    """解析 USGS 全球实时地震 GeoJSON Feed。"""
    if not isinstance(raw, dict):
        return []
    feats = raw.get("features")
    if not isinstance(feats, list):
        return []
    out: list[dict[str, Any]] = []
    for ft in feats:
        props = (ft or {}).get("properties") or {}
        geom = (ft or {}).get("geometry") or {}
        coords = geom.get("coordinates") or []
        if len(coords) < 2:
            continue
        try:
            mag = float(props.get("mag"))
            lon = float(coords[0])
            lat = float(coords[1])
            depth = float(coords[2]) if len(coords) >= 3 and coords[2] is not None else 10.0
        except (TypeError, ValueError):
            continue
        t_ms = props.get("time")
        ts = float(t_ms) / 1000.0 if t_ms is not None else 0.0
        t_cst = datetime.fromtimestamp(ts, tz=CST).strftime("%Y-%m-%d %H:%M:%S") if ts > 0 else ""
        loc = str(props.get("place") or "Unknown").strip()
        is_cn, reg_tag = classify_china_region(lat, lon, loc)
        ev_id = str(ft.get("id") or hashlib.sha1(f"usgs:{t_cst}:{lat:.2f}:{lon:.2f}".encode()).hexdigest()[:12])
        out.append({
            "id": f"usgs-{ev_id}",
            "source": "USGS",
            "status": "正式测定" if str(props.get("status") or "").lower() == "reviewed" else "自动测定",
            "time_cst": t_cst,
            "ts": ts,
            "location": loc,
            "magnitude": round(mag, 1),
            "depth_km": round(max(0.0, depth), 1),
            "lat": round(lat, 3),
            "lon": round(lon, 3),
            "epicenter_intensity": "",
            "is_china_hmt": is_cn,
            "region_tag": reg_tag,
        })
    return out


def merge_and_dedup_quakes(
    cenc_events: list[dict[str, Any]],
    usgs_events: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """融合 CENC（中文优先）与 USGS 地震列表，按时间(<=150s)+空间(<=90km)智能去重。"""
    merged: list[dict[str, Any]] = [dict(e) for e in cenc_events]
    for u in usgs_events:
        dup = None
        for m in merged:
            if abs(float(u["ts"]) - float(m["ts"])) <= 150.0:
                if _haversine_km(u["lat"], u["lon"], m["lat"], m["lon"]) <= 90.0:
                    dup = m
                    break
        if dup is not None:
            if "USGS" not in str(dup.get("source", "")):
                dup["source"] = "CENC+USGS"
        else:
            merged.append(dict(u))
    merged.sort(key=lambda x: (-float(x.get("ts") or 0.0), -float(x.get("magnitude") or 0.0)))
    return merged


class QuakeEngine:
    """多源实时地震速报引擎：覆盖中国大陆 + 港澳台实时地震活动 + 全球强震 + 本地烈度震感估算。"""

    def __init__(self) -> None:
        self._cache = TTLCache(max_items=4, default_ttl=120)

    async def _fetch_merged_raw(self, force_refresh: bool = False) -> dict[str, Any]:
        ckey = "quakes:merged"
        if not force_refresh:
            cached = self._cache.get(ckey)
            if cached is not None:
                return dict(cached)

        cenc_list: list[dict[str, Any]] = []
        usgs_list: list[dict[str, Any]] = []
        cenc_ok = False
        usgs_ok = False
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0), headers={"User-Agent": "AstroCast/2.0"}) as client:
            r1, r2 = await asyncio.gather(
                client.get(CENC_EQLIST_URL),
                client.get(USGS_M25_DAY_URL),
                return_exceptions=True,
            )
            if not isinstance(r1, Exception) and r1.status_code == 200:
                try:
                    cenc_list = parse_cenc_eqlist(r1.json())
                    cenc_ok = bool(cenc_list)
                except Exception:
                    pass
            if not isinstance(r2, Exception) and r2.status_code == 200:
                try:
                    usgs_list = parse_usgs_geojson(r2.json())
                    usgs_ok = bool(usgs_list)
                except Exception:
                    pass

        merged = merge_and_dedup_quakes(cenc_list, usgs_list)
        bundle = {
            "events": merged,
            "cenc_ok": cenc_ok,
            "usgs_ok": usgs_ok,
            "source_ok": cenc_ok or usgs_ok,
            "fetched_at": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
        }
        if bundle["source_ok"]:
            self._cache.set(ckey, bundle)
        return bundle

    @staticmethod
    def summarize_for_location(
        bundle: dict[str, Any],
        lat: float,
        lon: float,
        name: str = "",
        cfg: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        cfg = cfg or {}
        china_mag = float(cfg.get("quake_china_mag", 4.5))
        local_km = float(cfg.get("quake_local_km", 500.0))
        local_mag = float(cfg.get("quake_local_mag", 3.0))
        global_mag = float(cfg.get("quake_global_mag", 6.5))

        now_ts = datetime.now(CST).timestamp()
        enriched: list[dict[str, Any]] = []
        for ev in (bundle.get("events") or []):
            dist = _haversine_km(lat, lon, ev["lat"], ev["lon"])
            est = estimate_local_intensity(ev["magnitude"], dist, ev.get("depth_km", 10.0))
            m_tone, m_col = _mag_style(ev["magnitude"])
            age_h = round(max(0.0, (now_ts - float(ev.get("ts") or 0.0)) / 3600.0), 1) if ev.get("ts") else 999.0

            # 判定是否达到自动报警触发条件（仅近 6 小时内事件可触发自动强推送）
            hit_local = dist <= local_km and ev["magnitude"] >= local_mag
            hit_china = ev["is_china_hmt"] and ev["magnitude"] >= china_mag
            hit_global = ev["magnitude"] >= global_mag
            is_alert_trigger = bool(age_h <= 6.0 and (hit_local or hit_china or hit_global))
            is_critical = bool(
                (hit_local and (est["intensity"] >= 4.5 or ev["magnitude"] >= 5.0))
                or (ev["is_china_hmt"] and ev["magnitude"] >= 6.0)
                or ev["magnitude"] >= 7.0
            )
            trigger_reason = (
                f"距{name or '本地'} {int(round(dist))}km 关注圈" if hit_local
                else (f"{ev['region_tag']} M{ev['magnitude']} 达标" if hit_china
                      else (f"全球 M{ev['magnitude']} 强震" if hit_global else ""))
            )

            enriched.append({
                **ev,
                "distance_km": dist,
                "local_intensity": est["intensity"],
                "local_feel": est["feel"],
                "feel_tone": est["tone"],
                "feel_color": est["color"],
                "s_wave_sec": est["s_wave_sec"],
                "mag_tone": m_tone,
                "mag_color": m_col,
                "age_hours": age_h,
                "is_alert_trigger": is_alert_trigger,
                "is_critical": is_critical,
                "trigger_reason": trigger_reason,
            })

        china_hmt = [e for e in enriched if e["is_china_hmt"]]
        global_major = [e for e in enriched if not e["is_china_hmt"] and e["magnitude"] >= 4.5]
        triggered = [e for e in enriched if e["is_alert_trigger"]]

        # 焦点地震：优先最新达标报警事件，否则取最新一条中国（含港澳台）实时地震，最后兜底全球最新
        focal = (triggered[0] if triggered else (china_hmt[0] if china_hmt else (enriched[0] if enriched else None)))

        cn_24h = [e for e in china_hmt if e["age_hours"] <= 24.0]
        hmt_24h = [e for e in cn_24h if e["region_tag"] in ("中国台湾", "中国香港", "中国澳门", "中国港澳")]

        return {
            "location_name": name or f"{lat:.2f}°, {lon:.2f}°",
            "lat": round(float(lat), 4),
            "lon": round(float(lon), 4),
            "source_ok": bool(bundle.get("source_ok")),
            "cenc_ok": bool(bundle.get("cenc_ok")),
            "usgs_ok": bool(bundle.get("usgs_ok")),
            "fetched_at": bundle.get("fetched_at") or "",
            "focal_quake": focal,
            "triggered_events": triggered[:5],
            "china_hmt_events": china_hmt[:12],
            "china_24h_count": len(cn_24h),
            "hmt_24h_count": len(hmt_24h),
            "global_major_events": global_major[:6],
            "total_count": len(enriched),
        }

    async def get_earthquake_monitor(
        self,
        lat: float = 30.39,
        lon: float = 114.89,
        name: str = "",
        cfg: dict[str, Any] | None = None,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        bundle = await self._fetch_merged_raw(force_refresh=force_refresh)
        return self.summarize_for_location(bundle, lat=lat, lon=lon, name=name, cfg=cfg)


def build_quake_html_block(quake_data: dict[str, Any], city_name: str = "") -> dict[str, Any]:
    """构建 Poster mode=inline 地震速报 + 中国（含港澳台）实时地震活动看板 HTML。"""
    c_name = city_name or str(quake_data.get("location_name") or "城市")
    focal = quake_data.get("focal_quake")
    china_events = quake_data.get("china_hmt_events") or []
    global_events = quake_data.get("global_major_events") or []

    # 1. 焦点震情主卡
    if focal:
        m_col = focal.get("mag_color") or "#ff9500"
        f_col = focal.get("feel_color") or "#8e8e93"
        hero_html = (
            f"<div style='margin-bottom:10px;padding-bottom:10px;border-bottom:1px solid rgba(120,120,128,0.16)'>"
            f"<div style='display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:6px;flex-wrap:wrap'>"
            f"<strong style='font-size:13px'>🌋 最新焦点震情 · {html.escape(str(focal.get('region_tag', '')))}</strong>"
            f"<span style='font-size:10px;color:#8e8e93;font-family:monospace'>{html.escape(str(focal.get('source', '')))} · {html.escape(str(focal.get('status', '')))}</span>"
            f"</div>"
            f"<div style='display:flex;align-items:center;gap:10px;padding:8px 10px;border-radius:10px;background:rgba(255,59,48,0.07);border:1px solid rgba(255,59,48,0.22)'>"
            f"<div style='min-width:52px;text-align:center;padding:5px 6px;border-radius:8px;background:{m_col};color:#fff;font-family:monospace;font-weight:800;font-size:15px'>M{focal['magnitude']:.1f}</div>"
            f"<div style='min-width:0;flex:1'>"
            f"<div style='font-size:12px;font-weight:700'>{html.escape(str(focal.get('location', '')))}</div>"
            f"<div style='font-size:10px;color:#8e8e93;font-family:monospace;margin-top:2px'>{html.escape(str(focal.get('time_cst', '')))} · 深度 {focal.get('depth_km', '--')}km · {focal.get('lat', '')}°N, {focal.get('lon', '')}°E</div>"
            f"<div style='font-size:11px;margin-top:3px'>距{html.escape(c_name)} <strong>{int(round(float(focal.get('distance_km') or 0)))} km</strong> · <span style='color:{f_col};font-weight:700'>预估 {focal.get('local_intensity', 0)} 度（{html.escape(str(focal.get('local_feel', '')))}）</span></div>"
            f"</div>"
            f"</div>"
            f"</div>"
        )
    else:
        hero_html = "<div style='font-size:11px;color:#8e8e93;margin-bottom:8px'>当前暂无最新地震记录。</div>"

    # 2. 中国（含港澳台）实时地震活动列表
    cn_rows = []
    for idx, ev in enumerate(china_events[:8]):
        border_s = "border-bottom:1px solid rgba(120,120,128,0.12);" if idx < min(8, len(china_events)) - 1 else ""
        m_col = ev.get("mag_color") or "#007aff"
        reg = str(ev.get("region_tag") or "中国")
        is_hmt = reg in ("中国台湾", "中国香港", "中国澳门", "中国港澳")
        reg_col = "#ff9500" if is_hmt else "#8e8e93"
        t_short = str(ev.get("time_cst") or "")[5:16]
        cn_rows.append(
            f"<div style='display:flex;align-items:center;justify-content:space-between;gap:6px;padding:5px 2px;{border_s}font-size:11px'>"
            f"<div style='min-width:0;flex:1'>"
            f"<div><span style='font-size:10px;font-weight:700;color:{reg_col}'>[{html.escape(reg)}]</span> <strong>{html.escape(str(ev.get('location', '')))}</strong></div>"
            f"<div style='font-size:10px;color:#8e8e93;font-family:monospace'>{html.escape(t_short)} · 深{ev.get('depth_km', '--')}km · 距{html.escape(c_name)}{int(round(float(ev.get('distance_km') or 0)))}km</div>"
            f"</div>"
            f"<span style='font-family:monospace;font-weight:800;color:{m_col};flex-shrink:0'>M{ev['magnitude']:.1f}</span>"
            f"</div>"
        )

    cn_section = (
        f"<div style='margin-bottom:10px'>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;gap:6px;flex-wrap:wrap'>"
        f"<strong style='font-size:12px'>🇨🇳 中国（含港澳台）实时地震活动</strong>"
        f"<span style='font-size:10px;color:#8e8e93'>近24h {quake_data.get('china_24h_count', 0)} 次（港澳台 {quake_data.get('hmt_24h_count', 0)} 次）</span>"
        f"</div>"
        f"{''.join(cn_rows) if cn_rows else '<div style=\"font-size:11px;color:#8e8e93\">近期中国及港澳台地区暂无显著地震记录</div>'}"
        f"</div>"
    )

    # 3. 全球强震动态（M4.5+ 最新 4 条）
    gl_section = ""
    if global_events:
        gl_rows = []
        for idx, ev in enumerate(global_events[:4]):
            border_s = "border-bottom:1px solid rgba(120,120,128,0.12);" if idx < min(4, len(global_events)) - 1 else ""
            m_col = ev.get("mag_color") or "#ff9500"
            t_short = str(ev.get("time_cst") or "")[5:16]
            gl_rows.append(
                f"<div style='display:flex;align-items:center;justify-content:space-between;gap:6px;padding:4px 2px;{border_s}font-size:10px'>"
                f"<div style='min-width:0;color:#8e8e93'><strong style='color:inherit'>{html.escape(str(ev.get('location', '')))}</strong> · {html.escape(t_short)} · 深{ev.get('depth_km', '--')}km</div>"
                f"<span style='font-family:monospace;font-weight:700;color:{m_col};flex-shrink:0'>M{ev['magnitude']:.1f}</span>"
                f"</div>"
            )
        gl_section = (
            f"<div style='padding-top:8px;border-top:1px solid rgba(120,120,128,0.16);margin-bottom:8px'>"
            f"<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:3px'>"
            f"<strong style='font-size:11px'>🌍 全球显著地震动态（M4.5+）</strong>"
            f"<span style='font-size:10px;color:#8e8e93'>USGS + CENC</span>"
            f"</div>"
            f"{''.join(gl_rows)}"
            f"</div>"
        )

    disclaimer = (
        "<div style='font-size:10px;color:#8e8e93;padding-top:6px;border-top:1px solid rgba(120,120,128,0.12)'>"
        "⚠️ 提示：本卡为近实时地震速报与本地烈度参考，不可替代手机系统原生秒级地震预警（EEW）。"
        "</div>"
    )

    body = (
        f"<section style='border:1px solid rgba(120,120,128,0.18);border-radius:14px;padding:12px 14px'>"
        f"{hero_html}{cn_section}{gl_section}{disclaimer}"
        f"</section>"
    )
    return {"type": "html", "mode": "inline", "html": body}
