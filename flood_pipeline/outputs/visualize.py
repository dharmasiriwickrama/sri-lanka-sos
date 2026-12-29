"""Publication-ready Matplotlib static maps & interactive Folium web dashboard."""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import folium
import geopandas as gpd
import matplotlib
import numpy as np
import rasterio
from matplotlib.colors import BoundaryNorm, ListedColormap
from rasterio.warp import Resampling, calculate_default_transform, reproject

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

logger = logging.getLogger("flood_pipeline.outputs.visualize")


def _reproject_to_wgs84(raster_path: Path, categorical: bool = False) -> tuple[np.ndarray, list[list[float]]]:
    """Reproject a projected raster to EPSG:4326 and return (array, [[south, west], [north, east]])."""
    with rasterio.open(raster_path) as src:
        dst_crs = "EPSG:4326"
        transform, width, height = calculate_default_transform(
            src.crs, dst_crs, src.width, src.height, *src.bounds
        )
        dst_arr = np.zeros((height, width), dtype=np.float32)
        reproject(
            source=rasterio.band(src, 1),
            destination=dst_arr,
            src_transform=src.transform,
            src_crs=src.crs,
            dst_transform=transform,
            dst_crs=dst_crs,
            resampling=Resampling.nearest if categorical else Resampling.bilinear,
        )
        west = transform.c
        north = transform.f
        east = west + width * transform.a
        south = north + height * transform.e
    return dst_arr, [[south, west], [north, east]]


def _rgba_from_compound_class(arr: np.ndarray) -> np.ndarray:
    """Convert compound hazard classes (1..4) to RGBA uint8 image for Folium ImageOverlay."""
    rgba = np.zeros((arr.shape[0], arr.shape[1], 4), dtype=np.uint8)
    colors = {
        1: (34, 197, 94, 80),     # Low: soft green
        2: (250, 204, 21, 145),   # Moderate: amber
        3: (249, 115, 22, 185),   # High: orange
        4: (220, 38, 38, 215),    # Very High: red
    }
    cls_int = np.rint(arr).astype(int)
    for k, col in colors.items():
        rgba[cls_int == k] = col
    return rgba


def _rgba_from_probability(arr: np.ndarray) -> np.ndarray:
    """Convert 0..1 pluvial ML susceptibility raster to plasma-like RGBA uint8 image."""
    cmap = plt.get_cmap("YlOrRd")
    clipped = np.clip(np.nan_to_num(arr, nan=0.0), 0.0, 1.0)
    rgba = (cmap(clipped) * 255).astype(np.uint8)
    rgba[..., 3] = np.where(clipped < 0.15, 0, (110 + 130 * clipped).astype(np.uint8))
    return rgba


def generate_static_maps(cfg: dict[str, Any]) -> Path:
    """Generate a publication-ready 4-panel Matplotlib compound flood risk figure."""
    proc_dir: Path = cfg["processed_dir"]
    raw_dir: Path = cfg["raw_dir"]
    out_dir: Path = cfg["outputs_dir"]

    with rasterio.open(proc_dir / "hand_m.tif") as src:
        hand = src.read(1)
        extent = [src.bounds.left, src.bounds.right, src.bounds.bottom, src.bounds.top]
        crs = src.crs
    with rasterio.open(proc_dir / "fluvial_depth_major_flood_4m.tif") as src:
        depth4 = src.read(1)
    with rasterio.open(proc_dir / "pluvial_susceptibility.tif") as src:
        pluvial = src.read(1)
    with rasterio.open(proc_dir / "compound_flood_hazard_class.tif") as src:
        compound = src.read(1)

    ww_gdf = gpd.read_file(raw_dir / "osm_waterways.gpkg").to_crs(crs) if (raw_dir / "osm_waterways.gpkg").exists() else None
    crit_gdf = gpd.read_file(raw_dir / "osm_critical_facilities.gpkg").to_crs(crs) if (raw_dir / "osm_critical_facilities.gpkg").exists() else None

    fig, axes = plt.subplots(2, 2, figsize=(14, 11), dpi=180)
    fig.suptitle(
        f"Compound Pluvial + Fluvial Flood Risk Assessment\n{cfg['area']['name']} ({cfg['area']['target_crs']}, 30m)",
        fontsize=14,
        fontweight="bold",
        y=0.98,
    )

    # Panel 1: HAND
    im1 = axes[0, 0].imshow(np.clip(hand, 0, 15), extent=extent, cmap="terrain", origin="upper")
    if ww_gdf is not None and not ww_gdf.empty:
        ww_gdf.plot(ax=axes[0, 0], color="#1d4ed8", linewidth=1.2, label="Waterways")
    axes[0, 0].set_title("1. Height Above Nearest Drainage (HAND, m)", fontweight="bold")
    plt.colorbar(im1, ax=axes[0, 0], fraction=0.046, pad=0.04, label="Meters above drainage")

    # Panel 2: Fluvial Depth (+4m Major Flood)
    depth_masked = np.ma.masked_less(depth4, 0.05)
    axes[0, 1].imshow(hand, extent=extent, cmap="Greys", alpha=0.35, origin="upper")
    im2 = axes[0, 1].imshow(depth_masked, extent=extent, cmap="Blues", vmin=0.0, vmax=4.0, origin="upper")
    axes[0, 1].set_title("2. Fluvial River Inundation Depth (+4m Stage)", fontweight="bold")
    plt.colorbar(im2, ax=axes[0, 1], fraction=0.046, pad=0.04, label="Water depth (m)")

    # Panel 3: Pluvial ML Susceptibility
    im3 = axes[1, 0].imshow(pluvial, extent=extent, cmap="YlOrRd", vmin=0.0, vmax=1.0, origin="upper")
    axes[1, 0].set_title("3. Urban Flash Flood Susceptibility (RF + GB ML)", fontweight="bold")
    plt.colorbar(im3, ax=axes[1, 0], fraction=0.046, pad=0.04, label="Flood probability (0-1)")

    # Panel 4: Composite Compound Hazard Class
    cmap4 = ListedColormap(["#22c55e", "#facc15", "#f97316", "#dc2626"])
    norm4 = BoundaryNorm([0.5, 1.5, 2.5, 3.5, 4.5], cmap4.N)
    im4 = axes[1, 1].imshow(compound, extent=extent, cmap=cmap4, norm=norm4, origin="upper")
    if crit_gdf is not None and not crit_gdf.empty:
        crit_gdf.plot(ax=axes[1, 1], color="#0f172a", edgecolor="white", markersize=45, marker="^", zorder=5)
    axes[1, 1].set_title("4. Composite Compound Flood Hazard Map", fontweight="bold")
    cbar4 = plt.colorbar(im4, ax=axes[1, 1], fraction=0.046, pad=0.04, ticks=[1, 2, 3, 4])
    cbar4.ax.set_yticklabels(["Low", "Moderate", "High", "Very High"])

    for ax in axes.ravel():
        ax.set_xlabel("Easting (m)")
        ax.set_ylabel("Northing (m)")
        ax.ticklabel_format(style="plain", useOffset=False)

    plt.tight_layout(rect=[0, 0, 1, 0.94])
    out_png = out_dir / "compound_flood_hazard_map.png"
    fig.savefig(out_png, dpi=180)
    plt.close(fig)
    logger.info("Static 4-panel flood risk map saved to %s", out_png)
    return out_png


def generate_interactive_dashboard(cfg: dict[str, Any]) -> Path:
    """Generate an interactive Folium HTML dashboard with toggleable hazard & exposure layers."""
    proc_dir: Path = cfg["processed_dir"]
    raw_dir: Path = cfg["raw_dir"]
    out_dir: Path = cfg["outputs_dir"]

    compound_wgs, bounds = _reproject_to_wgs84(proc_dir / "compound_flood_hazard_class.tif", categorical=True)
    pluvial_wgs, _ = _reproject_to_wgs84(proc_dir / "pluvial_susceptibility.tif", categorical=False)

    center_lat = 0.5 * (bounds[0][0] + bounds[1][0])
    center_lon = 0.5 * (bounds[0][1] + bounds[1][1])

    m = folium.Map(location=[center_lat, center_lon], zoom_start=13, tiles="CartoDB positron", control_scale=True)
    folium.TileLayer("OpenStreetMap", name="OpenStreetMap").add_to(m)

    # 1. Compound Flood Hazard Raster Overlay
    folium.raster_layers.ImageOverlay(
        image=_rgba_from_compound_class(compound_wgs),
        bounds=bounds,
        name="Compound Flood Hazard (Low/Mod/High/Very High)",
        opacity=0.80,
        show=True,
    ).add_to(m)

    # 2. Pluvial ML Susceptibility Overlay
    folium.raster_layers.ImageOverlay(
        image=_rgba_from_probability(pluvial_wgs),
        bounds=bounds,
        name="Urban Flash Flood ML Susceptibility",
        opacity=0.75,
        show=False,
    ).add_to(m)

    # 3. Fluvial River Stage Scenarios (+2m, +4m, +6m)
    stage_styles = {
        "minor_flood_2m": ("#38bdf8", "River Stage +2m (Minor Flood)", False),
        "major_flood_4m": ("#2563eb", "River Stage +4m (Major Flood)", True),
        "critical_flood_6m": ("#1e3a8a", "River Stage +6m (Critical Flood)", False),
    }
    for scen, (color, label, show_default) in stage_styles.items():
        gj_path = proc_dir / f"fluvial_extent_{scen}.geojson"
        if gj_path.exists():
            with open(gj_path, "r", encoding="utf-8") as fh:
                gj = json.load(fh)
            if gj.get("features"):
                folium.GeoJson(
                    gj,
                    name=label,
                    show=show_default,
                    style_function=lambda _feat, c=color: {
                        "fillColor": c,
                        "color": c,
                        "weight": 1.5,
                        "fillOpacity": 0.30,
                    },
                    tooltip=folium.GeoJsonTooltip(fields=["scenario", "stage_rise_m", "area_km2"]),
                ).add_to(m)

    # 4. Flooded Roads (+4m)
    roads_gj = out_dir / "flooded_roads_major_4m.geojson"
    if roads_gj.exists():
        with open(roads_gj, "r", encoding="utf-8") as fh:
            rgj = json.load(fh)
        if rgj.get("features"):
            folium.GeoJson(
                rgj,
                name="Flooded Roads (+4m Major Stage)",
                show=True,
                style_function=lambda _f: {"color": "#b91c1c", "weight": 3.0, "opacity": 0.9},
            ).add_to(m)

    # 5. Exposed Buildings
    bldg_gj = out_dir / "flooded_buildings.geojson"
    if bldg_gj.exists():
        fg_bldg = folium.FeatureGroup(name="Exposed Buildings (Depth & Damage)", show=True)
        b_gdf = gpd.read_file(bldg_gj)
        for _, row in b_gdf.head(400).iterrows():
            c = row.geometry.centroid
            depth_v = float(row.get("depth_major_4m_m", 0.0))
            dmg_usd = float(row.get("damage_usd_4m", 0.0))
            haz = str(row.get("hazard_label", "High"))
            col = "#dc2626" if haz == "Very High" else ("#f97316" if haz == "High" else "#eab308")
            folium.CircleMarker(
                location=[c.y, c.x],
                radius=4,
                color=col,
                fill=True,
                fill_opacity=0.85,
                popup=(
                    f"<b>{row.get('building_class', 'building').title()}</b><br>"
                    f"Hazard: {haz}<br>"
                    f"+4m Depth: {depth_v:.2f} m<br>"
                    f"Est. Damage: ${dmg_usd:,.0f} USD"
                ),
            ).add_to(fg_bldg)
        fg_bldg.add_to(m)

    # 6. Critical Facilities
    crit_path = raw_dir / "osm_critical_facilities.gpkg"
    if crit_path.exists():
        fg_crit = folium.FeatureGroup(name="Critical Facilities (Hospitals / Schools / Grid)", show=True)
        c_gdf = gpd.read_file(crit_path).to_crs("EPSG:4326")
        for _, row in c_gdf.iterrows():
            pt = row.geometry.centroid
            folium.Marker(
                location=[pt.y, pt.x],
                popup=f"<b>{row.get('name', 'Facility')}</b><br>Type: {row.get('amenity', 'critical')}",
                icon=folium.Icon(color="darkblue", icon="info-sign"),
            ).add_to(fg_crit)
        fg_crit.add_to(m)

    # Legend box
    legend_html = f"""
    <div style="position: fixed; bottom: 24px; left: 24px; z-index: 9999; background: rgba(15,23,42,0.92);
                color: #f8fafc; padding: 12px 14px; border-radius: 8px; font-family: sans-serif; font-size: 12px;
                box-shadow: 0 4px 12px rgba(0,0,0,0.35);">
      <div style="font-weight: 700; margin-bottom: 6px;">{cfg['area']['name']}</div>
      <div><span style="display:inline-block;width:12px;height:12px;background:#dc2626;margin-right:6px;"></span>Very High Compound Hazard</div>
      <div><span style="display:inline-block;width:12px;height:12px;background:#f97316;margin-right:6px;"></span>High Compound Hazard</div>
      <div><span style="display:inline-block;width:12px;height:12px;background:#facc15;margin-right:6px;"></span>Moderate Compound Hazard</div>
      <div><span style="display:inline-block;width:12px;height:12px;background:#22c55e;margin-right:6px;"></span>Low Compound Hazard</div>
    </div>
    """
    m.get_root().html.add_child(folium.Element(legend_html))
    folium.LayerControl(collapsed=False).add_to(m)

    out_html = out_dir / "flood_risk_dashboard.html"
    m.save(str(out_html))
    logger.info("Interactive Folium dashboard saved to %s", out_html)
    return out_html
