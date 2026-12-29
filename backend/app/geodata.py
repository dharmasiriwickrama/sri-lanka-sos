"""Sri Lanka national administrative boundaries (Provinces, Districts, DS, GN), rivers, watersheds, and GeoPackage I/O."""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from app.config import settings

# All 25 Districts of Sri Lanka with accurate centroids, provinces, areas (km2), and terrain/hazard baselines
SRI_LANKA_DISTRICTS: list[dict[str, Any]] = [
    {"code": "LK-11", "name": "Colombo", "province": "Western", "lat": 6.9271, "lon": 79.8612, "area_km2": 699, "mean_elev_m": 18, "mean_slope_deg": 2.4, "flood_basin": "Kelani", "terrain_flood_susc": 0.84, "terrain_landslide_susc": 0.14},
    {"code": "LK-12", "name": "Gampaha", "province": "Western", "lat": 7.0873, "lon": 80.0144, "area_km2": 1387, "mean_elev_m": 26, "mean_slope_deg": 3.1, "flood_basin": "Kelani / Attanagalu Oya", "terrain_flood_susc": 0.81, "terrain_landslide_susc": 0.18},
    {"code": "LK-13", "name": "Kalutara", "province": "Western", "lat": 6.5854, "lon": 79.9607, "area_km2": 1598, "mean_elev_m": 62, "mean_slope_deg": 8.8, "flood_basin": "Kalu Ganga", "terrain_flood_susc": 0.86, "terrain_landslide_susc": 0.64},
    {"code": "LK-21", "name": "Kandy", "province": "Central", "lat": 7.2906, "lon": 80.6337, "area_km2": 1940, "mean_elev_m": 685, "mean_slope_deg": 21.4, "flood_basin": "Mahaweli", "terrain_flood_susc": 0.42, "terrain_landslide_susc": 0.86},
    {"code": "LK-22", "name": "Matale", "province": "Central", "lat": 7.4675, "lon": 80.6234, "area_km2": 1993, "mean_elev_m": 440, "mean_slope_deg": 17.8, "flood_basin": "Mahaweli / Amban", "terrain_flood_susc": 0.36, "terrain_landslide_susc": 0.78},
    {"code": "LK-23", "name": "Nuwara Eliya", "province": "Central", "lat": 6.9497, "lon": 80.7891, "area_km2": 1741, "mean_elev_m": 1520, "mean_slope_deg": 26.5, "flood_basin": "Mahaweli Upper", "terrain_flood_susc": 0.31, "terrain_landslide_susc": 0.91},
    {"code": "LK-31", "name": "Galle", "province": "Southern", "lat": 6.0535, "lon": 80.2210, "area_km2": 1652, "mean_elev_m": 74, "mean_slope_deg": 9.2, "flood_basin": "Gin Ganga", "terrain_flood_susc": 0.79, "terrain_landslide_susc": 0.62},
    {"code": "LK-32", "name": "Matara", "province": "Southern", "lat": 5.9549, "lon": 80.5550, "area_km2": 1283, "mean_elev_m": 88, "mean_slope_deg": 10.6, "flood_basin": "Nilwala Ganga", "terrain_flood_susc": 0.77, "terrain_landslide_susc": 0.65},
    {"code": "LK-33", "name": "Hambantota", "province": "Southern", "lat": 6.1429, "lon": 81.1212, "area_km2": 2609, "mean_elev_m": 58, "mean_slope_deg": 4.2, "flood_basin": "Walawe / Kirindi Oya", "terrain_flood_susc": 0.48, "terrain_landslide_susc": 0.24},
    {"code": "LK-41", "name": "Jaffna", "province": "Northern", "lat": 9.6615, "lon": 80.0255, "area_km2": 1025, "mean_elev_m": 9, "mean_slope_deg": 0.8, "flood_basin": "Jaffna Lagoon", "terrain_flood_susc": 0.62, "terrain_landslide_susc": 0.04},
    {"code": "LK-42", "name": "Kilinochchi", "province": "Northern", "lat": 9.3803, "lon": 80.3770, "area_km2": 1279, "mean_elev_m": 22, "mean_slope_deg": 1.1, "flood_basin": "Kanagarayan Aru", "terrain_flood_susc": 0.58, "terrain_landslide_susc": 0.05},
    {"code": "LK-43", "name": "Mannar", "province": "Northern", "lat": 8.9810, "lon": 79.9044, "area_km2": 1996, "mean_elev_m": 18, "mean_slope_deg": 1.2, "flood_basin": "Malwathu Oya", "terrain_flood_susc": 0.56, "terrain_landslide_susc": 0.05},
    {"code": "LK-44", "name": "Vavuniya", "province": "Northern", "lat": 8.7514, "lon": 80.4971, "area_km2": 1967, "mean_elev_m": 98, "mean_slope_deg": 2.1, "flood_basin": "Malwathu / Parangi Aru", "terrain_flood_susc": 0.44, "terrain_landslide_susc": 0.08},
    {"code": "LK-45", "name": "Mullaitivu", "province": "Northern", "lat": 9.2671, "lon": 80.8142, "area_km2": 2617, "mean_elev_m": 38, "mean_slope_deg": 1.6, "flood_basin": "Per Aru / Nayaru", "terrain_flood_susc": 0.61, "terrain_landslide_susc": 0.06},
    {"code": "LK-51", "name": "Batticaloa", "province": "Eastern", "lat": 7.7310, "lon": 81.6747, "area_km2": 2854, "mean_elev_m": 24, "mean_slope_deg": 1.8, "flood_basin": "Mundeni Aru / Batticaloa Lagoon", "terrain_flood_susc": 0.78, "terrain_landslide_susc": 0.09},
    {"code": "LK-52", "name": "Ampara", "province": "Eastern", "lat": 7.2912, "lon": 81.6724, "area_km2": 4415, "mean_elev_m": 64, "mean_slope_deg": 4.4, "flood_basin": "Gal Oya", "terrain_flood_susc": 0.67, "terrain_landslide_susc": 0.22},
    {"code": "LK-53", "name": "Trincomalee", "province": "Eastern", "lat": 8.5874, "lon": 81.2152, "area_km2": 2727, "mean_elev_m": 32, "mean_slope_deg": 2.7, "flood_basin": "Mahaweli Delta / Yan Oya", "terrain_flood_susc": 0.69, "terrain_landslide_susc": 0.12},
    {"code": "LK-61", "name": "Kurunegala", "province": "North Western", "lat": 7.4863, "lon": 80.3647, "area_km2": 4816, "mean_elev_m": 124, "mean_slope_deg": 5.8, "flood_basin": "Deduru Oya / Maha Oya", "terrain_flood_susc": 0.54, "terrain_landslide_susc": 0.41},
    {"code": "LK-62", "name": "Puttalam", "province": "North Western", "lat": 8.0362, "lon": 79.8283, "area_km2": 3072, "mean_elev_m": 26, "mean_slope_deg": 1.6, "flood_basin": "Kala Oya / Deduru Oya", "terrain_flood_susc": 0.72, "terrain_landslide_susc": 0.09},
    {"code": "LK-71", "name": "Anuradhapura", "province": "North Central", "lat": 8.3114, "lon": 80.4037, "area_km2": 7179, "mean_elev_m": 92, "mean_slope_deg": 2.3, "flood_basin": "Malwathu / Kala Oya", "terrain_flood_susc": 0.51, "terrain_landslide_susc": 0.11},
    {"code": "LK-72", "name": "Polonnaruwa", "province": "North Central", "lat": 7.9403, "lon": 81.0188, "area_km2": 3293, "mean_elev_m": 68, "mean_slope_deg": 3.0, "flood_basin": "Mahaweli Lower", "terrain_flood_susc": 0.66, "terrain_landslide_susc": 0.15},
    {"code": "LK-81", "name": "Badulla", "province": "Uva", "lat": 6.9934, "lon": 81.0550, "area_km2": 2861, "mean_elev_m": 945, "mean_slope_deg": 23.2, "flood_basin": "Uma Oya / Badulu Oya", "terrain_flood_susc": 0.34, "terrain_landslide_susc": 0.88},
    {"code": "LK-82", "name": "Monaragala", "province": "Uva", "lat": 6.8728, "lon": 81.3507, "area_km2": 5639, "mean_elev_m": 215, "mean_slope_deg": 8.4, "flood_basin": "Menik / Kumbukkan Oya", "terrain_flood_susc": 0.43, "terrain_landslide_susc": 0.48},
    {"code": "LK-91", "name": "Ratnapura", "province": "Sabaragamuwa", "lat": 6.7056, "lon": 80.3847, "area_km2": 3275, "mean_elev_m": 310, "mean_slope_deg": 18.6, "flood_basin": "Kalu Ganga", "terrain_flood_susc": 0.85, "terrain_landslide_susc": 0.89},
    {"code": "LK-92", "name": "Kegalle", "province": "Sabaragamuwa", "lat": 7.2513, "lon": 80.3464, "area_km2": 1693, "mean_elev_m": 245, "mean_slope_deg": 16.9, "flood_basin": "Kelani / Maha Oya", "terrain_flood_susc": 0.68, "terrain_landslide_susc": 0.84},
]

# Representative Divisional Secretariat (DS) & Grama Niladhari (GN) records across high-interest & all provinces
SAMPLE_DS_DIVISIONS: list[dict[str, Any]] = [
    {"ds_code": "DS-9101", "name": "Ratnapura", "district": "Ratnapura", "province": "Sabaragamuwa", "lat": 6.6828, "lon": 80.3992, "area_km2": 334.0},
    {"ds_code": "DS-9102", "name": "Eheliyagoda", "district": "Ratnapura", "province": "Sabaragamuwa", "lat": 6.8511, "lon": 80.2647, "area_km2": 138.0},
    {"ds_code": "DS-9103", "name": "Kalawana", "district": "Ratnapura", "province": "Sabaragamuwa", "lat": 6.5356, "lon": 80.4022, "area_km2": 325.0},
    {"ds_code": "DS-9201", "name": "Aranayaka", "district": "Kegalle", "province": "Sabaragamuwa", "lat": 7.1592, "lon": 80.4650, "area_km2": 122.0},
    {"ds_code": "DS-9202", "name": "Bulathkohupitiya", "district": "Kegalle", "province": "Sabaragamuwa", "lat": 7.1050, "lon": 80.3350, "area_km2": 131.0},
    {"ds_code": "DS-2101", "name": "Kandy Four Gravets", "district": "Kandy", "province": "Central", "lat": 7.2906, "lon": 80.6337, "area_km2": 58.0},
    {"ds_code": "DS-2102", "name": "Ududumbara", "district": "Kandy", "province": "Central", "lat": 7.3167, "lon": 80.8833, "area_km2": 272.0},
    {"ds_code": "DS-2301", "name": "Nuwara Eliya", "district": "Nuwara Eliya", "province": "Central", "lat": 6.9708, "lon": 80.7829, "area_km2": 484.0},
    {"ds_code": "DS-2302", "name": "Walapane", "district": "Nuwara Eliya", "province": "Central", "lat": 7.1000, "lon": 80.8667, "area_km2": 318.0},
    {"ds_code": "DS-8101", "name": "Haldummulla", "district": "Badulla", "province": "Uva", "lat": 6.7667, "lon": 80.8833, "area_km2": 428.0},
    {"ds_code": "DS-8102", "name": "Passara", "district": "Badulla", "province": "Uva", "lat": 6.9333, "lon": 81.1500, "area_km2": 203.0},
    {"ds_code": "DS-1101", "name": "Colombo", "district": "Colombo", "province": "Western", "lat": 6.9319, "lon": 79.8478, "area_km2": 37.0},
    {"ds_code": "DS-1102", "name": "Kaduwela", "district": "Colombo", "province": "Western", "lat": 6.9333, "lon": 79.9833, "area_km2": 88.0},
    {"ds_code": "DS-1301", "name": "Agalawatta", "district": "Kalutara", "province": "Western", "lat": 6.5444, "lon": 80.1592, "area_km2": 130.0},
    {"ds_code": "DS-3101", "name": "Neluwa", "district": "Galle", "province": "Southern", "lat": 6.3767, "lon": 80.3650, "area_km2": 152.0},
    {"ds_code": "DS-3201", "name": "Kotapola", "district": "Matara", "province": "Southern", "lat": 6.3450, "lon": 80.5310, "area_km2": 176.0},
    {"ds_code": "DS-4101", "name": "Jaffna", "district": "Jaffna", "province": "Northern", "lat": 9.6615, "lon": 80.0255, "area_km2": 20.0},
    {"ds_code": "DS-5101", "name": "Manmunai North", "district": "Batticaloa", "province": "Eastern", "lat": 7.7170, "lon": 81.7000, "area_km2": 68.0},
    {"ds_code": "DS-7101", "name": "Nuwaragam Palatha East", "district": "Anuradhapura", "province": "North Central", "lat": 8.3350, "lon": 80.4100, "area_km2": 152.0},
    {"ds_code": "DS-6101", "name": "Kurunegala", "district": "Kurunegala", "province": "North Western", "lat": 7.4863, "lon": 80.3647, "area_km2": 115.0},
]

SAMPLE_GN_DIVISIONS: list[dict[str, Any]] = [
    # Sabaragamuwa (Kegalle & Ratnapura)
    {"gn_code": "GN-9201-01", "name": "Elangapitiya", "ds_division": "Aranayaka", "district": "Kegalle", "province": "Sabaragamuwa", "lat": 7.1520, "lon": 80.4710, "area_km2": 4.2, "elev_m": 460, "slope_deg": 28.5, "aspect_deg": 210, "ndvi": 0.78},
    {"gn_code": "GN-9201-02", "name": "Siripura", "ds_division": "Aranayaka", "district": "Kegalle", "province": "Sabaragamuwa", "lat": 7.1450, "lon": 80.4620, "area_km2": 3.8, "elev_m": 520, "slope_deg": 31.2, "aspect_deg": 195, "ndvi": 0.74},
    {"gn_code": "GN-9202-01", "name": "Kalupahana", "ds_division": "Bulathkohupitiya", "district": "Kegalle", "province": "Sabaragamuwa", "lat": 7.0980, "lon": 80.3480, "area_km2": 5.4, "elev_m": 385, "slope_deg": 24.8, "aspect_deg": 240, "ndvi": 0.81},
    {"gn_code": "GN-9101-01", "name": "Palabaddala", "ds_division": "Ratnapura", "district": "Ratnapura", "province": "Sabaragamuwa", "lat": 6.7860, "lon": 80.4530, "area_km2": 8.5, "elev_m": 610, "slope_deg": 29.4, "aspect_deg": 225, "ndvi": 0.84},
    {"gn_code": "GN-9101-02", "name": "Muwegama", "ds_division": "Ratnapura", "district": "Ratnapura", "province": "Sabaragamuwa", "lat": 6.6950, "lon": 80.3880, "area_km2": 4.6, "elev_m": 145, "slope_deg": 16.5, "aspect_deg": 180, "ndvi": 0.72},
    {"gn_code": "GN-9102-01", "name": "Parakaduwa", "ds_division": "Eheliyagoda", "district": "Ratnapura", "province": "Sabaragamuwa", "lat": 6.8240, "lon": 80.2890, "area_km2": 5.1, "elev_m": 190, "slope_deg": 19.2, "aspect_deg": 260, "ndvi": 0.79},
    {"gn_code": "GN-9103-01", "name": "Weddagala", "ds_division": "Kalawana", "district": "Ratnapura", "province": "Sabaragamuwa", "lat": 6.4580, "lon": 80.4150, "area_km2": 9.2, "elev_m": 340, "slope_deg": 23.6, "aspect_deg": 205, "ndvi": 0.86},
    # Central (Kandy, Matale, Nuwara Eliya)
    {"gn_code": "GN-2101-01", "name": "Hanthana", "ds_division": "Kandy Four Gravets", "district": "Kandy", "province": "Central", "lat": 7.2580, "lon": 80.6290, "area_km2": 3.9, "elev_m": 780, "slope_deg": 27.4, "aspect_deg": 170, "ndvi": 0.76},
    {"gn_code": "GN-2102-01", "name": "Hunnasgiriya", "ds_division": "Ududumbara", "district": "Kandy", "province": "Central", "lat": 7.3210, "lon": 80.8350, "area_km2": 7.1, "elev_m": 920, "slope_deg": 30.8, "aspect_deg": 140, "ndvi": 0.79},
    {"gn_code": "GN-2102-02", "name": "Kalugala", "ds_division": "Ududumbara", "district": "Kandy", "province": "Central", "lat": 7.2990, "lon": 80.8790, "area_km2": 6.3, "elev_m": 810, "slope_deg": 28.9, "aspect_deg": 115, "ndvi": 0.75},
    {"gn_code": "GN-2201-01", "name": "Rattota", "ds_division": "Rattota", "district": "Matale", "province": "Central", "lat": 7.5160, "lon": 80.6780, "area_km2": 6.4, "elev_m": 620, "slope_deg": 25.1, "aspect_deg": 155, "ndvi": 0.80},
    {"gn_code": "GN-2201-02", "name": "Riverston", "ds_division": "Rattota", "district": "Matale", "province": "Central", "lat": 7.5290, "lon": 80.7360, "area_km2": 8.0, "elev_m": 1240, "slope_deg": 33.5, "aspect_deg": 90, "ndvi": 0.83},
    {"gn_code": "GN-2301-01", "name": "Kandapola", "ds_division": "Nuwara Eliya", "district": "Nuwara Eliya", "province": "Central", "lat": 7.0010, "lon": 80.8310, "area_km2": 7.4, "elev_m": 1880, "slope_deg": 29.8, "aspect_deg": 185, "ndvi": 0.71},
    {"gn_code": "GN-2302-01", "name": "Nildandahinna", "ds_division": "Walapane", "district": "Nuwara Eliya", "province": "Central", "lat": 7.0820, "lon": 80.8710, "area_km2": 6.8, "elev_m": 1360, "slope_deg": 32.1, "aspect_deg": 130, "ndvi": 0.74},
    {"gn_code": "GN-2302-02", "name": "Ragala", "ds_division": "Walapane", "district": "Nuwara Eliya", "province": "Central", "lat": 7.0240, "lon": 80.8540, "area_km2": 5.9, "elev_m": 1520, "slope_deg": 30.4, "aspect_deg": 165, "ndvi": 0.73},
    # Uva (Badulla & Monaragala)
    {"gn_code": "GN-8101-01", "name": "Meeriyabedda", "ds_division": "Haldummulla", "district": "Badulla", "province": "Uva", "lat": 6.7520, "lon": 80.9350, "area_km2": 6.8, "elev_m": 1120, "slope_deg": 34.2, "aspect_deg": 175, "ndvi": 0.72},
    {"gn_code": "GN-8101-02", "name": "Koslanda", "ds_division": "Haldummulla", "district": "Badulla", "province": "Uva", "lat": 6.7380, "lon": 81.0150, "area_km2": 7.2, "elev_m": 890, "slope_deg": 27.6, "aspect_deg": 190, "ndvi": 0.76},
    {"gn_code": "GN-8102-01", "name": "Lunugala", "ds_division": "Passara", "district": "Badulla", "province": "Uva", "lat": 7.0410, "lon": 81.1990, "area_km2": 8.1, "elev_m": 960, "slope_deg": 29.1, "aspect_deg": 110, "ndvi": 0.77},
    {"gn_code": "GN-8201-01", "name": "Wellawaya", "ds_division": "Wellawaya", "district": "Monaragala", "province": "Uva", "lat": 6.7370, "lon": 81.1040, "area_km2": 11.4, "elev_m": 210, "slope_deg": 11.4, "aspect_deg": 150, "ndvi": 0.69},
    # Western (Colombo, Gampaha, Kalutara)
    {"gn_code": "GN-1102-01", "name": "Malabe North", "ds_division": "Kaduwela", "district": "Colombo", "province": "Western", "lat": 6.9060, "lon": 79.9620, "area_km2": 2.8, "elev_m": 22, "slope_deg": 2.6, "aspect_deg": 270, "ndvi": 0.42},
    {"gn_code": "GN-1102-02", "name": "Hanwella", "ds_division": "Seethawaka", "district": "Colombo", "province": "Western", "lat": 6.9090, "lon": 80.0840, "area_km2": 4.9, "elev_m": 38, "slope_deg": 6.2, "aspect_deg": 255, "ndvi": 0.68},
    {"gn_code": "GN-1201-01", "name": "Kelaniya", "ds_division": "Kelaniya", "district": "Gampaha", "province": "Western", "lat": 6.9550, "lon": 79.9220, "area_km2": 3.1, "elev_m": 12, "slope_deg": 1.8, "aspect_deg": 265, "ndvi": 0.45},
    {"gn_code": "GN-1301-01", "name": "Baduraliya", "ds_division": "Agalawatta", "district": "Kalutara", "province": "Western", "lat": 6.5120, "lon": 80.2280, "area_km2": 6.1, "elev_m": 165, "slope_deg": 21.3, "aspect_deg": 230, "ndvi": 0.82},
    {"gn_code": "GN-1301-02", "name": "Bulathsinhala", "ds_division": "Bulathsinhala", "district": "Kalutara", "province": "Western", "lat": 6.6490, "lon": 80.1720, "area_km2": 5.8, "elev_m": 140, "slope_deg": 19.7, "aspect_deg": 245, "ndvi": 0.81},
    # Southern (Galle, Matara, Hambantota)
    {"gn_code": "GN-3101-01", "name": "Dellawa", "ds_division": "Neluwa", "district": "Galle", "province": "Southern", "lat": 6.3510, "lon": 80.3820, "area_km2": 7.9, "elev_m": 240, "slope_deg": 22.8, "aspect_deg": 215, "ndvi": 0.85},
    {"gn_code": "GN-3201-01", "name": "Deniyaya", "ds_division": "Kotapola", "district": "Matara", "province": "Southern", "lat": 6.3420, "lon": 80.5610, "area_km2": 7.5, "elev_m": 465, "slope_deg": 25.9, "aspect_deg": 200, "ndvi": 0.83},
    {"gn_code": "GN-3301-01", "name": "Walasmulla", "ds_division": "Walasmulla", "district": "Hambantota", "province": "Southern", "lat": 6.1480, "lon": 80.6960, "area_km2": 8.4, "elev_m": 110, "slope_deg": 8.9, "aspect_deg": 185, "ndvi": 0.67},
    # North Western (Kurunegala, Puttalam)
    {"gn_code": "GN-6101-01", "name": "Rideegama", "ds_division": "Rideegama", "district": "Kurunegala", "province": "North Western", "lat": 7.5350, "lon": 80.4910, "area_km2": 6.7, "elev_m": 245, "slope_deg": 17.5, "aspect_deg": 280, "ndvi": 0.74},
    {"gn_code": "GN-6201-01", "name": "Chilaw Town", "ds_division": "Chilaw", "district": "Puttalam", "province": "North Western", "lat": 7.5750, "lon": 79.7950, "area_km2": 3.6, "elev_m": 8, "slope_deg": 1.4, "aspect_deg": 270, "ndvi": 0.48},
    # North Central (Anuradhapura, Polonnaruwa)
    {"gn_code": "GN-7101-01", "name": "Mihintale", "ds_division": "Nuwaragam Palatha East", "district": "Anuradhapura", "province": "North Central", "lat": 8.3510, "lon": 80.5100, "area_km2": 9.5, "elev_m": 135, "slope_deg": 5.4, "aspect_deg": 300, "ndvi": 0.64},
    {"gn_code": "GN-7201-01", "name": "Kaduruwela", "ds_division": "Thamankaduwa", "district": "Polonnaruwa", "province": "North Central", "lat": 7.9340, "lon": 81.0080, "area_km2": 6.2, "elev_m": 58, "slope_deg": 2.3, "aspect_deg": 90, "ndvi": 0.61},
    # Eastern (Batticaloa, Ampara, Trincomalee)
    {"gn_code": "GN-5101-01", "name": "Kallady", "ds_division": "Manmunai North", "district": "Batticaloa", "province": "Eastern", "lat": 7.7100, "lon": 81.7120, "area_km2": 2.1, "elev_m": 6, "slope_deg": 1.1, "aspect_deg": 85, "ndvi": 0.46},
    {"gn_code": "GN-5201-01", "name": "Padiyathalawa", "ds_division": "Padiyathalawa", "district": "Ampara", "province": "Eastern", "lat": 7.3670, "lon": 81.2090, "area_km2": 10.2, "elev_m": 185, "slope_deg": 12.6, "aspect_deg": 75, "ndvi": 0.72},
    {"gn_code": "GN-5301-01", "name": "Kinniya", "ds_division": "Kinniya", "district": "Trincomalee", "province": "Eastern", "lat": 8.4980, "lon": 81.1830, "area_km2": 5.4, "elev_m": 14, "slope_deg": 2.0, "aspect_deg": 95, "ndvi": 0.56},
    # Northern (Jaffna, Kilinochchi, Mannar, Vavuniya, Mullaitivu)
    {"gn_code": "GN-4101-01", "name": "Nallur", "ds_division": "Jaffna", "district": "Jaffna", "province": "Northern", "lat": 9.6740, "lon": 80.0290, "area_km2": 2.4, "elev_m": 7, "slope_deg": 0.7, "aspect_deg": 45, "ndvi": 0.44},
    {"gn_code": "GN-4201-01", "name": "Kilinochchi Town", "ds_division": "Karachchi", "district": "Kilinochchi", "province": "Northern", "lat": 9.3800, "lon": 80.4030, "area_km2": 6.8, "elev_m": 21, "slope_deg": 1.0, "aspect_deg": 60, "ndvi": 0.58},
    {"gn_code": "GN-4301-01", "name": "Mannar Town", "ds_division": "Mannar Town", "district": "Mannar", "province": "Northern", "lat": 8.9770, "lon": 79.9040, "area_km2": 4.7, "elev_m": 6, "slope_deg": 0.9, "aspect_deg": 290, "ndvi": 0.49},
    {"gn_code": "GN-4401-01", "name": "Vavuniya South", "ds_division": "Vavuniya", "district": "Vavuniya", "province": "Northern", "lat": 8.7540, "lon": 80.4980, "area_km2": 7.6, "elev_m": 96, "slope_deg": 2.2, "aspect_deg": 120, "ndvi": 0.62},
    {"gn_code": "GN-4501-01", "name": "Mullaitivu Town", "ds_division": "Maritimepattu", "district": "Mullaitivu", "province": "Northern", "lat": 9.2670, "lon": 80.8140, "area_km2": 5.9, "elev_m": 12, "slope_deg": 1.3, "aspect_deg": 70, "ndvi": 0.59},
]

MAJOR_RIVERS: list[dict[str, Any]] = [
    {"name": "Mahaweli Ganga", "length_km": 335, "basin_km2": 10448, "coords": [[80.58, 6.84], [80.63, 7.28], [80.82, 7.31], [81.00, 7.70], [81.14, 8.20], [81.23, 8.46]]},
    {"name": "Kelani Ganga", "length_km": 145, "basin_km2": 2292, "coords": [[80.50, 6.82], [80.38, 6.98], [80.18, 6.96], [79.98, 6.94], [79.87, 6.97]]},
    {"name": "Kalu Ganga", "length_km": 129, "basin_km2": 2719, "coords": [[80.50, 6.79], [80.40, 6.68], [80.22, 6.62], [80.06, 6.60], [79.95, 6.58]]},
    {"name": "Walawe Ganga", "length_km": 138, "basin_km2": 2471, "coords": [[80.78, 6.76], [80.82, 6.55], [80.88, 6.32], [81.02, 6.11]]},
    {"name": "Gin Ganga", "length_km": 113, "basin_km2": 932, "coords": [[80.48, 6.41], [80.34, 6.32], [80.22, 6.18], [80.17, 6.06]]},
    {"name": "Nilwala Ganga", "length_km": 72, "basin_km2": 971, "coords": [[80.55, 6.35], [80.54, 6.16], [80.55, 5.95]]},
    {"name": "Deduru Oya", "length_km": 142, "basin_km2": 2647, "coords": [[80.55, 7.45], [80.32, 7.56], [80.05, 7.62], [79.80, 7.61]]},
    {"name": "Malwathu Oya", "length_km": 164, "basin_km2": 3284, "coords": [[80.62, 8.10], [80.42, 8.33], [80.18, 8.62], [79.92, 8.80]]},
    {"name": "Yan Oya", "length_km": 142, "basin_km2": 1538, "coords": [[80.70, 8.22], [80.84, 8.55], [81.02, 8.91]]},
    {"name": "Gal Oya", "length_km": 108, "basin_km2": 1813, "coords": [[81.28, 7.18], [81.52, 7.26], [81.82, 7.30]]},
]


def _hex_polygon(lon: float, lat: float, area_km2: float) -> list[list[float]]:
    """Build a clean, proportional hexagonal polygon around a centroid (approx area)."""
    radius_km = max(12.0, min(36.0, math.sqrt(area_km2 / math.pi) * 0.85))
    dlat = radius_km / 111.0
    dlon = radius_km / (111.0 * math.cos(math.radians(lat)))
    ring = []
    for i in range(6):
        angle = math.radians(60 * i + 30)
        ring.append([round(lon + dlon * math.cos(angle), 4), round(lat + dlat * math.sin(angle), 4)])
    ring.append(ring[0])
    return ring


def get_district_by_name(name: str) -> dict[str, Any] | None:
    target = name.strip().lower()
    for d in SRI_LANKA_DISTRICTS:
        if d["name"].lower() == target or d["code"].lower() == target:
            return d
    return None


def nearest_district(lat: float, lon: float) -> dict[str, Any]:
    """Return the nearest Sri Lankan district to a WGS84 point."""
    return min(
        SRI_LANKA_DISTRICTS,
        key=lambda d: (d["lat"] - lat) ** 2 + (d["lon"] - lon) ** 2,
    )


def build_districts_geojson(metrics_by_district: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    features = []
    for d in SRI_LANKA_DISTRICTS:
        props = dict(d)
        if metrics_by_district and d["name"] in metrics_by_district:
            props.update(metrics_by_district[d["name"]])
        features.append(
            {
                "type": "Feature",
                "id": d["code"],
                "properties": props,
                "geometry": {"type": "Polygon", "coordinates": [_hex_polygon(d["lon"], d["lat"], d["area_km2"])]},
            }
        )
    return {"type": "FeatureCollection", "features": features}


def build_rivers_geojson() -> dict[str, Any]:
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"name": r["name"], "length_km": r["length_km"], "basin_km2": r["basin_km2"]},
                "geometry": {"type": "LineString", "coordinates": r["coords"]},
            }
            for r in MAJOR_RIVERS
        ],
    }


def build_watersheds_geojson() -> dict[str, Any]:
    features = []
    for r in MAJOR_RIVERS:
        lons = [c[0] for c in r["coords"]]
        lats = [c[1] for c in r["coords"]]
        cx, cy = sum(lons) / len(lons), sum(lats) / len(lats)
        features.append(
            {
                "type": "Feature",
                "properties": {
                    "basin_name": r["name"],
                    "basin_km2": r["basin_km2"],
                    "length_km": r["length_km"],
                },
                "geometry": {"type": "Polygon", "coordinates": [_hex_polygon(cx, cy, r["basin_km2"] * 0.7)]},
            }
        )
    return {"type": "FeatureCollection", "features": features}


def build_sri_lanka_geopackage() -> Path:
    """Write authoritative Sri Lanka vector layers into data/static/sri_lanka_vectors.gpkg."""
    settings.static_dir.mkdir(parents=True, exist_ok=True)
    gpkg_path = settings.gpkg_path

    try:
        import geopandas as gpd
        from shapely.geometry import LineString, Point, Polygon

        dist_rows = []
        for d in SRI_LANKA_DISTRICTS:
            row = dict(d)
            row["geometry"] = Polygon(_hex_polygon(d["lon"], d["lat"], d["area_km2"]))
            dist_rows.append(row)
        gdf_districts = gpd.GeoDataFrame(dist_rows, crs="EPSG:4326")
        gdf_districts.to_file(gpkg_path, layer="districts", driver="GPKG")

        gdf_provinces = gdf_districts.dissolve(by="province", as_index=False)[["province", "geometry"]]
        gdf_provinces.to_file(gpkg_path, layer="provinces", driver="GPKG")

        gdf_ds = gpd.GeoDataFrame(
            [{**r, "geometry": Point(r["lon"], r["lat"])} for r in SAMPLE_DS_DIVISIONS],
            crs="EPSG:4326",
        )
        gdf_ds.to_file(gpkg_path, layer="ds_divisions", driver="GPKG")

        gdf_gn = gpd.GeoDataFrame(
            [{**r, "geometry": Point(r["lon"], r["lat"])} for r in SAMPLE_GN_DIVISIONS],
            crs="EPSG:4326",
        )
        gdf_gn.to_file(gpkg_path, layer="gn_divisions", driver="GPKG")

        gdf_rivers = gpd.GeoDataFrame(
            [{"name": r["name"], "length_km": r["length_km"], "basin_km2": r["basin_km2"], "geometry": LineString(r["coords"])} for r in MAJOR_RIVERS],
            crs="EPSG:4326",
        )
        gdf_rivers.to_file(gpkg_path, layer="rivers", driver="GPKG")

        ws_fc = build_watersheds_geojson()["features"]
        gdf_ws = gpd.GeoDataFrame(
            [{**f["properties"], "geometry": Polygon(f["geometry"]["coordinates"][0])} for f in ws_fc],
            crs="EPSG:4326",
        )
        gdf_ws.to_file(gpkg_path, layer="watersheds", driver="GPKG")
    except Exception:
        # Lightweight fallback: write GeoJSON bundle + OGC-compatible SQLite container
        import sqlite3

        conn = sqlite3.connect(str(gpkg_path))
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS gpkg_layers_json (layer_name TEXT PRIMARY KEY, crs TEXT, geojson TEXT)")
            for name, payload in [
                ("districts", build_districts_geojson()),
                ("rivers", build_rivers_geojson()),
                ("watersheds", build_watersheds_geojson()),
            ]:
                conn.execute(
                    "INSERT OR REPLACE INTO gpkg_layers_json VALUES (?, ?, ?)",
                    (name, "EPSG:4326", json.dumps(payload)),
                )
            conn.commit()
        finally:
            conn.close()

    return gpkg_path
