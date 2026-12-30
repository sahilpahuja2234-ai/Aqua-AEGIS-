"""Synthetic rasters only: no real WorldCover data and no database."""
import numpy as np
import pytest

rasterio = pytest.importorskip("rasterio")
from rasterio.transform import from_origin  # noqa: E402

from gis.landcover import NAME, shares, tiles_for  # noqa: E402


def write_tile(folder, tile, west, data, res):
    with rasterio.open(folder / NAME.format(tile), "w", driver="GTiff", width=data.shape[1],
                       height=data.shape[0], count=1, dtype="uint8", crs="EPSG:4326",
                       nodata=0, transform=from_origin(west, 24.0, res, res)) as dst:
        dst.write(data, 1)


def test_tile_names():
    assert tiles_for((75.8, 22.7, 75.9, 22.8)) == {"N21E075"}
    assert tiles_for((77.99, 23.99, 78.01, 24.01)) == {"N21E075", "N21E078", "N24E075", "N24E078"}


def test_half_crop_half_built(tmp_path):
    # 75..76 E, 23..24 N at 0.0005 deg; cropland west of 75.5, built-up east of it
    data = np.full((2000, 2000), 40, dtype="uint8")
    data[:, 1000:] = 50
    write_tile(tmp_path, "N21E075", 75.0, data, 0.0005)
    out = shares(23.5, 75.5, 1000, tmp_path)
    assert out["crop"] == pytest.approx(0.5, abs=0.03)
    assert out["urban"] == pytest.approx(0.5, abs=0.03)
    assert sum(out.values()) == pytest.approx(1.0)


def test_buffer_across_two_tiles(tmp_path):
    write_tile(tmp_path, "N21E075", 77.9, np.full((200, 200), 10, dtype="uint8"), 0.0005)
    write_tile(tmp_path, "N21E078", 78.0, np.full((200, 200), 80, dtype="uint8"), 0.0005)
    out = shares(23.95, 78.0, 1000, tmp_path)
    assert out["forest"] == pytest.approx(0.5, abs=0.03)
    assert out["water"] == pytest.approx(0.5, abs=0.03)


def test_missing_tile_fails(tmp_path):
    with pytest.raises(FileNotFoundError):
        shares(23.5, 75.5, 500, tmp_path)
