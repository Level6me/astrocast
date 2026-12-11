from __future__ import annotations

from pathlib import Path
import tempfile

import numpy as np
from PIL import Image

from backend.cache import TTLCache, quantize_coord
from backend.config import GFS_RANGES
from backend.gfs_pipeline import (
    pack_textures,
    parse_gfs_idx,
    select_target_entries,
)


def test_parse_gfs_idx_and_select():
    sample_idx = "\n".join([
        "1:0:d=2026121000:PRMSL:mean sea level:anl:",
        "2:750000:d=2026121000:HGT:500 mb:anl:",
        "578:401647358:d=2026121000:SNOD:surface:anl:",
        "580:402360128:d=2026121000:TMP:2 m above ground:anl:",
        "585:407073128:d=2026121000:UGRD:10 m above ground:anl:",
        "586:408032271:d=2026121000:VGRD:10 m above ground:anl:",
        "589:409562445:d=2026121000:PRATE:surface:anl:",
        "590:410144047:d=2026121000:CSNOW:surface:anl:",
    ])
    entries = parse_gfs_idx(sample_idx)
    assert len(entries) == 8
    selected = select_target_entries(entries)
    assert set(selected.keys()) == {"prmsl", "t2m", "u10", "v10", "prate", "snod", "csnow"}


def test_texture_pack_roundtrip_accuracy():
    h, w = 361, 720
    fields = {
        "u10": np.full((h, w), 12.5, dtype=np.float32),
        "v10": np.full((h, w), -8.0, dtype=np.float32),
        "t2m": np.full((h, w), 273.15 + 23.4, dtype=np.float32),
        "prate": np.full((h, w), 4.5 / 3600.0, dtype=np.float32),
        "prmsl": np.full((h, w), 101325.0, dtype=np.float32),
        "snod": np.full((h, w), 0.25, dtype=np.float32),   # 25 cm
        "csnow": np.full((h, w), 1.0, dtype=np.float32),
    }

    with tempfile.TemporaryDirectory() as tmp:
        out_dir = Path(tmp)
        meta = pack_textures(fields, run_id="test_00z", fh=0, out_dir=out_dir)

        wt_img = np.asarray(Image.open(out_dir / "wt_test_00z_f000.png"))
        pp_img = np.asarray(Image.open(out_dir / "pp_test_00z_f000.png"))
        sn_img = np.asarray(Image.open(out_dir / "sn_test_00z_f000.png"))
        assert wt_img.shape == (h, w, 3)
        assert pp_img.shape == (h, w, 3)
        assert sn_img.shape == (h, w, 3)

        r_snod = sn_img[10, 10, 0] / 255.0
        dec_snod = (r_snod ** 2) * GFS_RANGES["snod"]["max"]
        assert abs(dec_snod - 25.0) < 0.6

        g_srate = sn_img[10, 10, 1] / 255.0
        dec_srate = (g_srate ** 2) * GFS_RANGES["snow_rate"]["max"]
        assert abs(dec_srate - 4.5) < 0.2
        assert meta["snow_bytes"] > 0


def test_ttl_cache_and_grid_quantization():
    cache = TTLCache(max_items=2, default_ttl=60)
    assert cache.get("a") is None
    cache.set("a", 1)
    cache.set("b", 2)
    assert cache.get("a") == 1
    cache.set("c", 3)
    assert cache.get("b") is None
    assert cache.get("a") == 1

    assert quantize_coord(39.9042, 116.4074, 0.1) == (39.9, 116.4)
    assert quantize_coord(39.9411, 116.4420, 0.1) == (39.9, 116.4)


if __name__ == "__main__":
    test_parse_gfs_idx_and_select()
    test_texture_pack_roundtrip_accuracy()
    test_ttl_cache_and_grid_quantization()
    print("UNIT_TESTS_SUCCESS")
