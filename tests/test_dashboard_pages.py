"""Unit tests for Member 3's dashboard helper and pages 1–6."""

from __future__ import annotations

import py_compile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGES_DIR = ROOT / "dashboard" / "pages"

PAGE_FILES = [
    PAGES_DIR / "1_Overview.py",
    PAGES_DIR / "2_Map.py",
    PAGES_DIR / "3_Trends.py",
    PAGES_DIR / "4_Station_Drilldown.py",
    PAGES_DIR / "5_Context_and_Hotspots.py",
    PAGES_DIR / "6_Model_and_SHAP.py",
]


class TestDashboardPages(unittest.TestCase):
    def test_all_files_compile(self) -> None:
        files = [ROOT / "dashboard" / "common.py", *PAGE_FILES]
        for path in files:
            self.assertTrue(path.exists(), f"Missing file: {path}")
            py_compile.compile(str(path), doraise=True)

    def test_pages_use_common_and_labels(self) -> None:
        for path in PAGE_FILES:
            src = path.read_text(encoding="utf-8")
            self.assertIn("from dashboard.common import", src, f"{path.name} must use dashboard.common")
            self.assertIn("label_tag", src, f"{path.name} must display provenance labels")
            self.assertNotIn("read_csv", src, f"{path.name} must not read CSV files directly")

    def test_label_validation(self) -> None:
        # Import only label constants/helper without requiring streamlit
        common_src = (ROOT / "dashboard" / "common.py").read_text(encoding="utf-8")
        for label in (
            "Measured (lab)",
            "Measured (sensor)",
            "Derived",
            "Predicted",
            "Association",
        ):
            self.assertIn(label, common_src)


if __name__ == "__main__":
    unittest.main()
