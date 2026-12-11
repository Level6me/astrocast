from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import eccodes
import httpx
import numpy as np
from PIL import Image

from .config import (
    DATA_DIR,
    GFS_FORECAST_HOURS,
    GFS_RANGES,
    GFS_S3_BASE,
    GFS_TARGET_HEIGHT,
    GFS_TARGET_WIDTH,
    TEXTURE_DIR,
)

logger = logging.getLogger("gfs.pipeline")
META_PATH = DATA_DIR / "gfs_meta.json"
TEXTURE_SCHEMA_VERSION = 3  # v3: 新增累计总降水与累计总降雪纹理 (acc_*.png)


@dataclass
class IdxEntry:
    msg_num: int
    start: int
    end: int | None
    var: str
    level: str
    forecast_desc: str


def parse_gfs_idx(text: str) -> list[IdxEntry]:
    """解析 NOAA GFS .idx 文件，计算每条 GRIB2 记录的精确字节区间。"""
    raw_rows: list[tuple[int, int, str, str, str]] = []
    for line in text.splitlines():
        parts = line.strip().split(":")
        if len(parts) < 6:
            continue
        try:
            msg_num = int(parts[0])
            offset = int(parts[1])
        except ValueError:
            continue
        raw_rows.append((msg_num, offset, parts[3], parts[4], parts[5]))

    entries: list[IdxEntry] = []
    for i, (msg_num, start, var, level, fdesc) in enumerate(raw_rows):
        end = raw_rows[i + 1][1] - 1 if i + 1 < len(raw_rows) else None
        entries.append(IdxEntry(msg_num=msg_num, start=start, end=end, var=var, level=level, forecast_desc=fdesc))
    return entries


def select_target_entries(entries: list[IdxEntry]) -> dict[str, IdxEntry]:
    """从几百条 GRIB2 记录中仅筛选 7 个核心地面气象变量（含积雪深度与降雪掩码）。"""
    selected: dict[str, IdxEntry] = {}
    for entry in entries:
        if entry.var == "TMP" and entry.level == "2 m above ground" and "t2m" not in selected:
            selected["t2m"] = entry
        elif entry.var == "UGRD" and entry.level == "10 m above ground" and "u10" not in selected:
            selected["u10"] = entry
        elif entry.var == "VGRD" and entry.level == "10 m above ground" and "v10" not in selected:
            selected["v10"] = entry
        elif entry.var == "PRMSL" and entry.level == "mean sea level" and "prmsl" not in selected:
            selected["prmsl"] = entry
        elif entry.var == "SNOD" and entry.level == "surface" and "snod" not in selected:
            selected["snod"] = entry
        elif entry.var == "PRATE" and entry.level == "surface":
            if "prate" not in selected or ("ave" in selected["prate"].forecast_desc and "ave" not in entry.forecast_desc):
                selected["prate"] = entry
        elif entry.var == "CSNOW" and entry.level == "surface":
            if "csnow" not in selected or ("ave" in selected["csnow"].forecast_desc and "ave" not in entry.forecast_desc):
                selected["csnow"] = entry
    return selected


def decode_grib2_message(raw_bytes: bytes) -> np.ndarray:
    """使用 eccodes 在内存中直接解码单条 GRIB2 切片，对齐到 [-180, +180] 与 0.5° 格点。"""
    gid = eccodes.codes_new_from_message(raw_bytes)
    try:
        ni = int(eccodes.codes_get(gid, "Ni"))
        nj = int(eccodes.codes_get(gid, "Nj"))
        j_pos = int(eccodes.codes_get(gid, "jScansPositively"))
        values = eccodes.codes_get_values(gid)
    finally:
        eccodes.codes_release(gid)

    arr = np.asarray(values, dtype=np.float32).reshape((nj, ni))
    # GRIB2 缺失值掩码（常见 9999 / 9.999e20）置 0，避免污染积雪等陆地字段
    arr = np.where((np.abs(arr) > 1e10) | (arr == 9999.0), 0.0, arr)
    if j_pos == 1:
        arr = arr[::-1, :]
    # 将经度 [0, 360) 滚动对齐到 [-180, +180)
    arr = np.roll(arr, shift=ni // 2, axis=1)

    if arr.shape == (721, 1440) and (GFS_TARGET_HEIGHT, GFS_TARGET_WIDTH) == (361, 720):
        arr = arr[::2, ::2]
    elif arr.shape != (GFS_TARGET_HEIGHT, GFS_TARGET_WIDTH):
        row_idx = np.linspace(0, arr.shape[0] - 1, GFS_TARGET_HEIGHT).astype(int)
        col_idx = np.linspace(0, arr.shape[1] - 1, GFS_TARGET_WIDTH).astype(int)
        arr = arr[np.ix_(row_idx, col_idx)]

    return np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0)


def encode_u8_linear(arr: np.ndarray, vmin: float, vmax: float) -> np.ndarray:
    clipped = np.clip(arr, vmin, vmax)
    norm = (clipped - vmin) / (vmax - vmin)
    return np.rint(norm * 255.0).astype(np.uint8)


def encode_u8_sqrt(arr: np.ndarray, vmin: float, vmax: float) -> np.ndarray:
    clipped = np.clip(arr, vmin, vmax)
    norm = np.sqrt((clipped - vmin) / (vmax - vmin))
    return np.rint(norm * 255.0).astype(np.uint8)


def pack_textures(
    fields: dict[str, np.ndarray],
    run_id: str,
    fh: int,
    out_dir: Path = TEXTURE_DIR,
) -> dict[str, Any]:
    """将 7 个气象场压缩编码为三张无损 RGB PNG 纹理（零 Premultiplied Alpha 失真）。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    h, w = fields["t2m"].shape
    zeros = np.zeros((h, w), dtype=np.float32)

    u10 = fields["u10"]
    v10 = fields["v10"]
    t2m_c = fields["t2m"] - 273.15
    prate_mmh = np.maximum(fields.get("prate", zeros), 0.0) * 3600.0
    prmsl_hpa = fields["prmsl"] / 100.0
    wspd = np.hypot(u10, v10)

    # SNOD 单位 m -> cm；CSNOW 为 0/1 降雪分类掩码
    snod_cm = np.maximum(fields.get("snod", zeros), 0.0) * 100.0
    csnow_mask = np.clip(fields.get("csnow", zeros), 0.0, 1.0)
    snow_rate_mmh = prate_mmh * csnow_mask

    # 1. Wind + Temp
    r_u = encode_u8_linear(u10, GFS_RANGES["u10"]["min"], GFS_RANGES["u10"]["max"])
    g_v = encode_u8_linear(v10, GFS_RANGES["v10"]["min"], GFS_RANGES["v10"]["max"])
    b_t = encode_u8_linear(t2m_c, GFS_RANGES["t2m"]["min"], GFS_RANGES["t2m"]["max"])
    wt_name = f"wt_{run_id}_f{fh:03d}.png"
    wt_path = out_dir / wt_name
    Image.fromarray(np.stack([r_u, g_v, b_t], axis=-1), mode="RGB").save(
        wt_path, format="PNG", optimize=True, compress_level=9
    )

    # 2. Precip + Pressure + WindSpeed
    r_p = encode_u8_sqrt(prate_mmh, GFS_RANGES["prate"]["min"], GFS_RANGES["prate"]["max"])
    g_msl = encode_u8_linear(prmsl_hpa, GFS_RANGES["prmsl"]["min"], GFS_RANGES["prmsl"]["max"])
    b_ws = encode_u8_linear(wspd, GFS_RANGES["wspd"]["min"], GFS_RANGES["wspd"]["max"])
    pp_name = f"pp_{run_id}_f{fh:03d}.png"
    pp_path = out_dir / pp_name
    Image.fromarray(np.stack([r_p, g_msl, b_ws], axis=-1), mode="RGB").save(
        pp_path, format="PNG", optimize=True, compress_level=9
    )

    # 3. Snow Depth (R) + Snow Rate (G) + Active Snow Mask (B)
    r_snod = encode_u8_sqrt(snod_cm, GFS_RANGES["snod"]["min"], GFS_RANGES["snod"]["max"])
    g_srate = encode_u8_sqrt(snow_rate_mmh, GFS_RANGES["snow_rate"]["min"], GFS_RANGES["snow_rate"]["max"])
    b_smask = np.rint(csnow_mask * 255.0).astype(np.uint8)
    sn_name = f"sn_{run_id}_f{fh:03d}.png"
    sn_path = out_dir / sn_name
    Image.fromarray(np.stack([r_snod, g_srate, b_smask], axis=-1), mode="RGB").save(
        sn_path, format="PNG", optimize=True, compress_level=9
    )

    # 4. Accumulated Precip (R) + Accumulated Snow Water Eq (G) + Snow Depth Backup (B)
    acc_precip = fields.get("acc_precip", prate_mmh)
    acc_snow = fields.get("acc_snow", snow_rate_mmh)
    acc_info = pack_acc_texture(acc_precip, acc_snow, snod_cm, run_id=run_id, fh=fh, out_dir=out_dir)

    return {
        "fh": fh,
        "width": w,
        "height": h,
        "wind_temp_url": f"/textures/{wt_name}",
        "precip_press_url": f"/textures/{pp_name}",
        "snow_url": f"/textures/{sn_name}",
        "acc_url": acc_info["acc_url"],
        "wind_temp_bytes": wt_path.stat().st_size,
        "precip_press_bytes": pp_path.stat().st_size,
        "snow_bytes": sn_path.stat().st_size,
        "acc_bytes": acc_info["acc_bytes"],
        "stats": {
            "t2m_min": round(float(t2m_c.min()), 1),
            "t2m_max": round(float(t2m_c.max()), 1),
            "wspd_max": round(float(wspd.max()), 1),
            "prmsl_min": round(float(prmsl_hpa.min()), 1),
            "prmsl_max": round(float(prmsl_hpa.max()), 1),
            "prate_max": round(float(prate_mmh.max()), 1),
            "snod_max": round(float(snod_cm.max()), 1),
            "snow_rate_max": round(float(snow_rate_mmh.max()), 1),
            "acc_precip_max": round(float(acc_precip.max()), 1),
            "acc_snow_max": round(float(acc_snow.max()), 1),
        },
    }


def pack_acc_texture(
    acc_precip_mm: np.ndarray,
    acc_snow_mm: np.ndarray,
    snod_cm: np.ndarray,
    run_id: str,
    fh: int,
    out_dir: Path = TEXTURE_DIR,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    r_ap = encode_u8_sqrt(acc_precip_mm, GFS_RANGES["acc_precip"]["min"], GFS_RANGES["acc_precip"]["max"])
    g_as = encode_u8_sqrt(acc_snow_mm, GFS_RANGES["acc_snow"]["min"], GFS_RANGES["acc_snow"]["max"])
    b_sd = encode_u8_sqrt(snod_cm, GFS_RANGES["snod"]["min"], GFS_RANGES["snod"]["max"])
    acc_name = f"acc_{run_id}_f{fh:03d}.png"
    acc_path = out_dir / acc_name
    Image.fromarray(np.stack([r_ap, g_as, b_sd], axis=-1), mode="RGB").save(
        acc_path, format="PNG", optimize=True, compress_level=9
    )
    return {
        "acc_url": f"/textures/{acc_name}",
        "acc_bytes": acc_path.stat().st_size,
    }


class GFSPipeline:
    """链路 B：自动探测最新 NOAA GFS 周期、Range 切片下载、编码纹理并管理状态。"""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self.syncing = False
        self.last_error: str | None = None
        self.meta: dict[str, Any] = self._load_meta()

    def _load_meta(self) -> dict[str, Any]:
        if META_PATH.exists():
            try:
                data = json.loads(META_PATH.read_text(encoding="utf-8"))
                if data.get("schema_version") == TEXTURE_SCHEMA_VERSION:
                    valid_frames = []
                    for f in data.get("frames") or []:
                        if not f.get("snow_url") or not f.get("acc_url"):
                            continue
                        wt_file = TEXTURE_DIR / Path(f["wind_temp_url"]).name
                        pp_file = TEXTURE_DIR / Path(f["precip_press_url"]).name
                        sn_file = TEXTURE_DIR / Path(f["snow_url"]).name
                        acc_file = TEXTURE_DIR / Path(f["acc_url"]).name
                        if wt_file.exists() and pp_file.exists() and sn_file.exists() and acc_file.exists():
                            valid_frames.append(f)
                    data["frames"] = valid_frames
                    data["ranges"] = GFS_RANGES
                    return data
            except Exception as exc:
                logger.warning("Failed to load cached gfs_meta.json: %s", exc)
        return {
            "schema_version": TEXTURE_SCHEMA_VERSION,
            "run_id": None,
            "run_iso": None,
            "updated_at": None,
            "ranges": GFS_RANGES,
            "grid": {"width": GFS_TARGET_WIDTH, "height": GFS_TARGET_HEIGHT, "deg": 0.5},
            "frames": [],
            "metrics": {
                "estimated_full_grib_mb": 480.0,
                "total_sliced_bytes": 0,
                "total_texture_bytes": 0,
                "sync_duration_s": 0.0,
            },
        }

    def _save_meta(self) -> None:
        self.meta["schema_version"] = TEXTURE_SCHEMA_VERSION
        META_PATH.write_text(json.dumps(self.meta, ensure_ascii=False, indent=2), encoding="utf-8")

    def get_status(self) -> dict[str, Any]:
        return {
            **self.meta,
            "syncing": self.syncing,
            "last_error": self.last_error,
            "target_hours": GFS_FORECAST_HOURS,
        }

    async def discover_latest_run(self, client: httpx.AsyncClient) -> tuple[str, str, datetime]:
        now_utc = datetime.now(timezone.utc)
        base_hour = (now_utc.hour // 6) * 6
        candidate = now_utc.replace(hour=base_hour, minute=0, second=0, microsecond=0)

        for step in range(9):
            dt = candidate - timedelta(hours=step * 6)
            date_str = dt.strftime("%Y%m%d")
            cyc = dt.strftime("%H")
            for check_fh in (72, 0):
                idx_url = f"{GFS_S3_BASE}/gfs.{date_str}/{cyc}/atmos/gfs.t{cyc}z.pgrb2.0p25.f{check_fh:03d}.idx"
                try:
                    resp = await client.head(idx_url, timeout=8.0)
                    if resp.status_code == 200:
                        if check_fh == 72 or step >= 1:
                            return date_str, cyc, dt
                except Exception:
                    continue
        raise RuntimeError("无法在最近 48 小时内定位到可用的 AWS NOAA GFS 周期")

    async def _fetch_frame(
        self,
        client: httpx.AsyncClient,
        date_str: str,
        cyc: str,
        run_dt: datetime,
        fh: int,
    ) -> tuple[dict[str, Any], int]:
        base_url = f"{GFS_S3_BASE}/gfs.{date_str}/{cyc}/atmos/gfs.t{cyc}z.pgrb2.0p25.f{fh:03d}"
        idx_resp = await client.get(f"{base_url}.idx")
        idx_resp.raise_for_status()

        entries = parse_gfs_idx(idx_resp.text)
        targets = select_target_entries(entries)
        required = ("t2m", "u10", "v10", "prmsl")
        missing = [k for k in required if k not in targets]
        if missing:
            raise RuntimeError(f"GFS f{fh:03d} 缺少关键索引字段: {missing}")

        async def download_slice(key: str, entry: IdxEntry) -> tuple[str, bytes]:
            range_hdr = f"bytes={entry.start}-{entry.end}" if entry.end is not None else f"bytes={entry.start}-"
            r = await client.get(base_url, headers={"Range": range_hdr})
            if r.status_code not in (200, 206):
                r.raise_for_status()
            return key, r.content

        slice_results = await asyncio.gather(*(download_slice(k, e) for k, e in targets.items()))
        sliced_bytes = sum(len(b) for _, b in slice_results)

        def decode_and_pack() -> tuple[dict[str, Any], dict[str, np.ndarray]]:
            fields: dict[str, np.ndarray] = {}
            for k, raw in slice_results:
                fields[k] = decode_grib2_message(raw)
            run_id = f"{date_str}_{cyc}z"
            frame_info = pack_textures(fields, run_id=run_id, fh=fh)
            valid_dt = run_dt + timedelta(hours=fh)
            frame_info["valid_iso"] = valid_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
            frame_info["sliced_bytes"] = sliced_bytes
            h, w = fields["t2m"].shape
            zeros = np.zeros((h, w), dtype=np.float32)
            prate_mmh = np.maximum(fields.get("prate", zeros), 0.0) * 3600.0
            csnow_mask = np.clip(fields.get("csnow", zeros), 0.0, 1.0)
            snod_cm = np.maximum(fields.get("snod", zeros), 0.0) * 100.0
            rate_bundle = {
                "prate": prate_mmh,
                "snow_rate": prate_mmh * csnow_mask,
                "snod": snod_cm,
            }
            return frame_info, rate_bundle

        frame_meta, rate_bundle = await asyncio.to_thread(decode_and_pack)
        return frame_meta, rate_bundle

    def _cleanup_old_textures(self, active_run_id: str) -> None:
        for path in TEXTURE_DIR.glob("*.png"):
            if active_run_id not in path.name:
                try:
                    path.unlink()
                except OSError:
                    pass

    async def sync_latest(self, force: bool = False, hours: list[int] | None = None) -> dict[str, Any]:
        if self._lock.locked():
            return self.get_status()

        async with self._lock:
            self.syncing = True
            self.last_error = None
            t0 = time.perf_counter()
            target_hours = hours or list(GFS_FORECAST_HOURS)

            try:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(30.0, connect=10.0),
                    limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
                ) as client:
                    date_str, cyc, run_dt = await self.discover_latest_run(client)
                    run_id = f"{date_str}_{cyc}z"

                    existing_by_fh = {
                        f["fh"]: f
                        for f in (self.meta.get("frames") or [])
                        if self.meta.get("run_id") == run_id and f.get("snow_url") and f.get("acc_url")
                    }

                    if not force and len(existing_by_fh) >= len(target_hours):
                        logger.info("GFS run %s already complete (%d frames)", run_id, len(existing_by_fh))
                        return self.get_status()

                    self.meta["run_id"] = run_id
                    self.meta["run_iso"] = run_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                    self.meta["ranges"] = GFS_RANGES
                    self.meta["grid"] = {
                        "width": GFS_TARGET_WIDTH,
                        "height": GFS_TARGET_HEIGHT,
                        "deg": 0.5,
                    }

                    frames_map: dict[int, dict[str, Any]] = dict(existing_by_fh)
                    rates_by_fh: dict[int, dict[str, np.ndarray]] = {}
                    ordered_hours = [fh for fh in target_hours if force or fh not in frames_map]
                    if 0 in ordered_hours:
                        ordered_hours.remove(0)
                        ordered_hours.insert(0, 0)

                    if ordered_hours and ordered_hours[0] == 0:
                        f0_meta, f0_rates = await self._fetch_frame(client, date_str, cyc, run_dt, 0)
                        frames_map[0] = f0_meta
                        rates_by_fh[0] = f0_rates
                        self._update_meta_frames(frames_map, t0)
                        ordered_hours = ordered_hours[1:]

                    sem = asyncio.Semaphore(3)

                    async def worker(fh: int) -> None:
                        async with sem:
                            try:
                                f_meta, f_rates = await self._fetch_frame(client, date_str, cyc, run_dt, fh)
                                frames_map[fh] = f_meta
                                rates_by_fh[fh] = f_rates
                                self._update_meta_frames(frames_map, t0)
                            except Exception as exc:
                                logger.warning("Skip GFS f%03d due to error: %s", fh, exc)

                    await asyncio.gather(*(worker(fh) for fh in ordered_hours))

                    # 按预报时效升序梯形积分计算真实累计总降水(mm)与累计总降雪(mm)纹理
                    if rates_by_fh:
                        def rebuild_acc_textures() -> None:
                            sorted_fhs = sorted(rates_by_fh.keys())
                            first_shape = rates_by_fh[sorted_fhs[0]]["prate"].shape
                            cum_p = np.zeros(first_shape, dtype=np.float32)
                            cum_s = np.zeros(first_shape, dtype=np.float32)
                            prev_fh = sorted_fhs[0]
                            prev_p = rates_by_fh[prev_fh]["prate"]
                            prev_s = rates_by_fh[prev_fh]["snow_rate"]
                            for idx, fh in enumerate(sorted_fhs):
                                cur_p = rates_by_fh[fh]["prate"]
                                cur_s = rates_by_fh[fh]["snow_rate"]
                                cur_sd = rates_by_fh[fh]["snod"]
                                if idx == 0:
                                    cum_p = cur_p * 1.0
                                    cum_s = cur_s * 1.0
                                else:
                                    dt = max(1.0, float(fh - prev_fh))
                                    cum_p = cum_p + 0.5 * (prev_p + cur_p) * dt
                                    cum_s = cum_s + 0.5 * (prev_s + cur_s) * dt
                                acc_info = pack_acc_texture(cum_p, cum_s, cur_sd, run_id=run_id, fh=fh)
                                frames_map[fh]["acc_url"] = acc_info["acc_url"]
                                frames_map[fh]["acc_bytes"] = acc_info["acc_bytes"]
                                frames_map[fh]["stats"]["acc_precip_max"] = round(float(cum_p.max()), 1)
                                frames_map[fh]["stats"]["acc_snow_max"] = round(float(cum_s.max()), 1)
                                prev_fh, prev_p, prev_s = fh, cur_p, cur_s

                        await asyncio.to_thread(rebuild_acc_textures)

                    self._cleanup_old_textures(run_id)
                    self._update_meta_frames(frames_map, t0)
                    logger.info(
                        "GFS sync complete: run=%s frames=%d duration=%.1fs",
                        run_id,
                        len(frames_map),
                        time.perf_counter() - t0,
                    )
            except Exception as exc:
                self.last_error = str(exc)
                logger.exception("GFS sync failed: %s", exc)
            finally:
                self.syncing = False

            return self.get_status()

    def _update_meta_frames(self, frames_map: dict[int, dict[str, Any]], t0: float) -> None:
        frames = [frames_map[fh] for fh in sorted(frames_map.keys())]
        total_sliced = sum(int(f.get("sliced_bytes", 0)) for f in frames)
        total_tex = sum(
            int(f.get("wind_temp_bytes", 0))
            + int(f.get("precip_press_bytes", 0))
            + int(f.get("snow_bytes", 0))
            + int(f.get("acc_bytes", 0))
            for f in frames
        )
        self.meta["frames"] = frames
        self.meta["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.meta["metrics"] = {
            "estimated_full_grib_mb": round(len(frames) * 480.0, 1),
            "total_sliced_bytes": total_sliced,
            "total_texture_bytes": total_tex,
            "slice_compression_ratio": round((len(frames) * 480 * 1024 * 1024) / max(total_sliced, 1), 1)
            if frames else 0.0,
            "texture_compression_ratio": round((len(frames) * 480 * 1024 * 1024) / max(total_tex, 1), 1)
            if frames else 0.0,
            "sync_duration_s": round(time.perf_counter() - t0, 2),
        }
        self._save_meta()
