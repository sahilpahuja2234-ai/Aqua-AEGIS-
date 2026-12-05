# Task 3A: GIS Layers, Sources, Licences, and Land-Cover Recommendation

> **Scope:** District boundaries, CPCB Grossly Polluting Industries (GPI) list, and one 10 m land-cover layer. Rainfall is deferred to Task 3B.

---

## 1. District Boundaries (Madhya Pradesh)
- **Official source:** Survey of India (SOI) / Local Government Directory (LGD, Ministry of Panchayati Raj) administrative boundaries, or Census of India district boundary shapefiles. (Match against `district_lgd_code` in the station master.)
- **Licence to check:** Government Open Data License – India (GODL) / Survey of India Open Data terms (check attribution and redistribution terms before publishing).
- **Format:** GeoPackage (`.gpkg`) or Shapefile (`.shp` + `.dbf` + `.prj` + `.shx`), reprojected to `EPSG:4326` for storage.
- **Load script:** `gis/load_layers.py --districts <path_to_districts.gpkg_or_shp>`

---

## 2. CPCB Grossly Polluting Industries (GPI) List
- **Official source:** Central Pollution Control Board (CPCB) / Madhya Pradesh Pollution Control Board (MPPCB) official GPI inventory / OCEMS (Online Continuous Effluent Monitoring System) portal.
- **Licence to check:** Government of India / CPCB public-domain / GODL terms (verify whether coordinates may be redistributed or only aggregated/distance-queried).
- **Format:** CSV or Excel (`.csv` / `.xlsx`) containing industry name, sector, district, and `latitude`/`longitude` (in `EPSG:4326`), or geocoded from official address if coordinates are absent.
- **Load script:** `gis/load_layers.py --gpi <path_to_gpi.csv>`

---

## 3. Land-Cover Layer: ESA WorldCover 10 m vs. Esri 10 m Land Cover
- **Recommendation:** **ESA WorldCover 10 m (v200 / 2021)**
- **Why ESA WorldCover 10 m is recommended:**
  1. **Temporal alignment:** ESA WorldCover v200 (2021) aligns directly with the 2018–2021 CPCB water-quality monitoring window in our dataset.
  2. **Open licence:** Released under **CC BY 4.0**, which is straightforward for academic/college projects and reproducible pipelines.
  3. **Class schema:** 11 distinct land-cover classes (including built-up, cropland, tree cover, grassland, bare/sparse vegetation, permanent water bodies, herbaceous wetland) at 10 m resolution, well-suited for 0.5 km, 1 km, and 3 km buffer shares in Task 3B.
  4. *(Note on Esri 10 m: Esri Land Cover is also 10 m and CC BY 4.0, and offers annual time series, so it is a valid fallback if multi-year land-cover change is needed later, but ESA WorldCover v200 is simpler and has higher thematic detail for wetlands/cropland.)*
- **Official source:** European Space Agency (ESA) WorldCover portal (or AWS Open Data Registry / Planetary Computer ESA WorldCover collection).
- **Licence to check:** Creative Commons Attribution 4.0 International (**CC BY 4.0**).
- **Format:** Cloud-Optimized GeoTIFF (`.tif`) in `EPSG:4326` (3°×3° tiles covering Madhya Pradesh).
- **Load script:** `gis/load_layers.py --landcover <path_to_worldcover_tile.tif>`
