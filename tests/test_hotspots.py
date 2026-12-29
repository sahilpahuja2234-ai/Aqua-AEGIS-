"""Tests for gis/hotspots.py."""

import unittest

from gis.hotspots import (
    district_hotspot_summary,
    local_getis_ord_gi_star,
    summarize_poor_station_context,
    wilson_interval,
)


class TestHotspots(unittest.TestCase):
    def test_wilson_interval_bounds(self):
        lo, hi = wilson_interval(0, 10)
        self.assertGreaterEqual(lo, 0.0)
        self.assertLess(hi, 0.35)

        lo2, hi2 = wilson_interval(5, 5)
        self.assertGreater(lo2, 0.5)
        self.assertLessEqual(hi2, 1.0)

    def test_district_hotspot_summary(self):
        stations = [
            {"station_id": "S1", "district": "Bhopal", "band": "Poor", "wqi": 65.0},
            {"station_id": "S2", "district": "Bhopal", "band": "Very Poor", "wqi": 82.0},
            {"station_id": "S3", "district": "Bhopal", "band": "Good", "wqi": 35.0},
            {"station_id": "S4", "district": "Sehore", "band": "Poor", "wqi": 55.0},
        ]
        summary = district_hotspot_summary(stations, min_stations=3)
        self.assertEqual(len(summary), 2)
        # Sehore has 1/1 = 1.0, flagged as low_sample_flag=True
        self.assertEqual(summary[0].district, "Sehore")
        self.assertEqual(summary[0].poor_share, 1.0)
        self.assertTrue(summary[0].low_sample_flag)
        # Bhopal has 2/3, low_sample_flag=False
        self.assertEqual(summary[1].district, "Bhopal")
        self.assertAlmostEqual(summary[1].poor_share, 2 / 3)
        self.assertFalse(summary[1].low_sample_flag)

    def test_local_getis_ord_gi_star_cluster(self):
        # 4 poor stations clustered near Bhopal, 4 good stations far away near Indore
        stations = [
            {"station_id": "B1", "district": "Bhopal", "lat": 23.25, "lon": 77.41, "is_poor": True},
            {"station_id": "B2", "district": "Bhopal", "lat": 23.26, "lon": 77.42, "is_poor": True},
            {"station_id": "B3", "district": "Bhopal", "lat": 23.24, "lon": 77.40, "is_poor": True},
            {"station_id": "B4", "district": "Bhopal", "lat": 23.27, "lon": 77.43, "is_poor": True},
            {"station_id": "I1", "district": "Indore", "lat": 22.71, "lon": 75.85, "is_poor": False},
            {"station_id": "I2", "district": "Indore", "lat": 22.72, "lon": 75.86, "is_poor": False},
            {"station_id": "I3", "district": "Indore", "lat": 22.70, "lon": 75.84, "is_poor": False},
            {"station_id": "I4", "district": "Indore", "lat": 22.73, "lon": 75.87, "is_poor": False},
        ]
        res = local_getis_ord_gi_star(stations, k=3)
        self.assertEqual(len(res), 8)
        bhopal_z = [r.gi_star_z for r in res if r.district == "Bhopal"]
        indore_z = [r.gi_star_z for r in res if r.district == "Indore"]
        self.assertTrue(all(z > 1.96 for z in bhopal_z))
        self.assertTrue(all(z < -1.96 for z in indore_z))

    def test_summarize_poor_station_context(self):
        stations = [
            {
                "station_id": "S1",
                "is_poor": True,
                "lu_urban_1000m": 0.6,
                "lu_crop_1000m": 0.2,
                "nearest_gpi_km": 0.5,
            },
            {
                "station_id": "S2",
                "is_poor": False,
                "lu_urban_1000m": 0.1,
                "lu_crop_1000m": 0.7,
                "nearest_gpi_km": 5.0,
            },
        ]
        ctx = summarize_poor_station_context(stations)
        self.assertEqual(ctx["n_total"], 2)
        self.assertEqual(ctx["n_poor"], 1)
        self.assertEqual(ctx["n_non_poor"], 1)
        self.assertAlmostEqual(ctx["poor_landuse_mean"]["lu_urban_1000m"], 0.6)
        self.assertAlmostEqual(ctx["non_poor_landuse_mean"]["lu_urban_1000m"], 0.1)
        self.assertAlmostEqual(ctx["poor_source_dist_mean_km"]["nearest_gpi_km"], 0.5)


if __name__ == "__main__":
    unittest.main()
