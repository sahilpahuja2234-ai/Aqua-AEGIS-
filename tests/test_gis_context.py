"""Unit tests for gis/context.py (coordinate range, CRS, known distance, rainfall window)."""

import unittest
from datetime import date

from gis.context import (
    BUFFER_RADII_M,
    STORAGE_CRS,
    UTM_43N_EPSG,
    UTM_44N_EPSG,
    build_spatial_context,
    check_rainfall_dates_strictly_before,
    compute_rainfall_windows,
    fill_device_spatial_features,
    fill_station_context,
    nearest_industry_km,
    select_utm_epsg,
    utm_distance_m,
    validate_wgs84,
)


class TestGisContext(unittest.TestCase):
    def test_storage_crs_and_utm_selection(self) -> None:
        self.assertEqual(STORAGE_CRS, "EPSG:4326")
        self.assertEqual(select_utm_epsg(77.4175), UTM_43N_EPSG)  # Bhopal -> 32643
        self.assertEqual(select_utm_epsg(79.9339), UTM_44N_EPSG)  # Jabalpur -> 32644
        self.assertEqual(BUFFER_RADII_M, (500, 1000, 3000))

    def test_coordinate_range_validation(self) -> None:
        validate_wgs84(23.25, 77.41)
        with self.assertRaises(ValueError):
            validate_wgs84(95.0, 77.41)
        with self.assertRaises(ValueError):
            validate_wgs84(23.25, 185.0)

    def test_known_distance_utm(self) -> None:
        # 1 degree of latitude near 23°N is ~110.74 km
        d_m = utm_distance_m(23.0, 77.0, 24.0, 77.0)
        self.assertAlmostEqual(d_m / 1000.0, 110.74, delta=0.5)

        # Nearest industry distance
        nearest = nearest_industry_km(
            23.0,
            77.0,
            [(24.0, 77.0), (23.0, 78.0)],
        )
        self.assertIsNotNone(nearest)
        self.assertAlmostEqual(nearest, 102.4, delta=1.0)

    def test_rainfall_windows_strictly_before_sample_date(self) -> None:
        sdate = date(2021, 7, 10)
        self.assertTrue(
            check_rainfall_dates_strictly_before(sdate, [date(2021, 7, 9), date(2021, 7, 3)])
        )
        self.assertFalse(
            check_rainfall_dates_strictly_before(sdate, [date(2021, 7, 9), date(2021, 7, 10)])
        )

        daily = {
            date(2021, 7, 9): 10.0,   # D-1 (included in 7d, 30d, 90d)
            date(2021, 7, 10): 99.0,  # D (same day -> MUST be excluded)
            date(2021, 7, 11): 50.0,  # D+1 (future -> MUST be excluded)
        }
        res = compute_rainfall_windows(sdate, daily)
        self.assertEqual(res["rain_7d"], 10.0)
        self.assertEqual(res["rain_30d"], 10.0)
        self.assertEqual(res["rain_90d"], 10.0)

    def test_build_spatial_context(self) -> None:
        ctx = build_spatial_context("node-01", 23.2542, 77.4090, district="BHOPAL")
        self.assertEqual(ctx.utm_epsg, UTM_43N_EPSG)
        self.assertEqual(ctx.district, "BHOPAL")

    def test_fill_station_and_device_context(self) -> None:
        calls: list[tuple[str, tuple[object, ...]]] = []

        class FakeConn:
            def execute(self, sql: str, params: tuple[object, ...]) -> None:
                calls.append((sql, params))

        conn = FakeConn()
        st = build_spatial_context("MPCPCB007", 23.0299, 79.0194, district="NARSIMHAPUR")
        dev = build_spatial_context("node-01", 23.2542, 77.4090, district="BHOPAL")
        self.assertEqual(fill_station_context(conn, [st]), 1)
        self.assertEqual(fill_device_spatial_features(conn, [dev]), 1)
        self.assertIn("INSERT INTO station_context", calls[0][0])
        self.assertIn("INSERT INTO device_spatial_features", calls[1][0])
        self.assertEqual(calls[0][1][0], "MPCPCB007")
        self.assertEqual(calls[1][1][0], "node-01")


if __name__ == "__main__":
    unittest.main()
