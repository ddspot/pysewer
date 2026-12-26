.. SPDX-FileCopyrightText: 2026 Helmholtz Centre for Environmental Research (UFZ)
.. SPDX-License-Identifier: GPL-3.0-only

=================================
DEM: sources, fetching and checks
=================================

pysewer reads the ground elevation from a digital elevation model (DEM).
The elevation sets the slope of each pipe, the trench depth and the place
of each station. So the DEM has a large effect on the design. This page
explains:

* what pysewer needs from a DEM,
* which DEM ``pysewer fetch`` downloads and how it prepares it,
* how to use your own DEM,
* what each DEM error and warning means and how to fix it,
* where to get a DEM.

The tutorial notebook ``notebooks/fetch_data.ipynb`` (see
:doc:`../examples/index`) shows the fetch step by step.

What pysewer needs from a DEM
=============================

* **A raster file that GDAL can read**, for example a GeoTIFF.
* **A projected CRS in metres**, for example a UTM zone or a national grid.
  pysewer refuses a DEM in degrees (EPSG:4326). The roads and the buildings
  are reprojected to the CRS of the DEM.
* **Coverage of all roads and buildings, with a buffer.** pysewer samples
  the elevation along every road and every building connection. Each
  sample point must be inside the DEM. Roads from OpenStreetMap often reach
  past the area that you are interested in. Use a buffer of a few hundred
  metres, or clip the roads to the DEM (see below).
* **A correct nodata tag.** Cells without data must have the value that
  the file declares as nodata. An untagged fill value (for example 0 or
  −32768 at the edges) looks like real ground to pysewer.
* **Ground, not surface, where you can.** A digital *terrain* model (DTM,
  bare earth) gives the elevation of the ground. A digital *surface* model
  (DSM) gives the top of what is on the ground: roofs, tree crowns,
  bridges. In towns, a DSM can be several metres too high in some cells.

**Resolution.** pysewer samples each profile every
``preprocessing.dx`` metres (default 10 m) and uses the value of the
nearest DEM cell. Pipes between houses are often 20–50 m long. A 1–5 m
DTM gives useful slopes for such pipes. A 30 m DEM gives one or two cells
per pipe, so the slopes of short pipes are rough. It is still useful for a
first layout and for a large area.

The DEM that ``pysewer fetch`` downloads
========================================

``pysewer fetch``, ``pysewer run --bbox`` and
:func:`pysewer.sources.fetch_inputs` download a DEM with the roads and the
buildings. You do not have to supply one. The default source is the
**Copernicus DEM GLO-30**.

The source data
---------------

.. list-table::
   :widths: 30 70

   * - Product
     - Copernicus DEM GLO-30 (public release), from the TanDEM-X mission
       (radar data from 2011 to 2015).
   * - Type
     - Digital **surface** model (DSM). Buildings, trees and bridges raise
       the elevation.
   * - Grid
     - 1 arc-second in latitude (about 30 m). In longitude the spacing
       grows towards the poles: 1 arc-second up to 50°, 1.5 arc-seconds
       from 50° to 60°, 2 arc-seconds from 60° to 70°, and more above.
   * - Heights
     - Metres above the EGM2008 geoid.
   * - Accuracy
     - The producer states an absolute vertical accuracy better than 4 m
       (90 % of the points). Locally, in towns and forests, the errors can
       be larger because the DSM shows roofs and trees.
   * - Distribution
     - Cloud Optimized GeoTIFF tiles of 1° × 1° on AWS open data
       (``copernicus-dem-30m``). No account is needed.
   * - Gaps
     - GLO-30 has no public tiles for some areas, for example Armenia and
       Azerbaijan. There, pysewer uses the **GLO-90** tile (3 arc-seconds,
       about 90 m) of the same 1° cell.
   * - Licence
     - Free use, with attribution. pysewer records the attribution string
       (see `Provenance and attribution`_).

What pysewer does to it
-----------------------

The DEM in the cache is **not** the original tile. pysewer prepares it in
these steps:

1. **Area.** It takes the bounding box plus a **margin of 200 m** on each
   side. It reads twice that margin (400 m) from the tiles, so that the
   reprojected grid has no empty cells at its edges.
2. **Tiles.** It downloads the window of each GLO-30 tile that touches this
   area. For a 1° cell without a GLO-30 tile, it takes the GLO-90 tile and
   logs a warning. If no tile exists at all (for example open water), it
   stops with ``No Copernicus DEM tile (GLO-30 or GLO-90) covers ...``.
3. **Mosaic.** It merges the tiles in their own CRS (EPSG:4326). If GLO-30
   and GLO-90 tiles are mixed, it merges them on the finest grid with
   bilinear resampling.
4. **Reprojection.** It reprojects the mosaic to the working CRS on a
   **30 m grid**, with **bilinear resampling**. The working CRS is the UTM
   zone of the box, unless you give ``crs`` (``--crs``). The grid corners
   are multiples of 30 m in that CRS.
5. **File.** It writes a float32 GeoTIFF with nodata −9999 to the cache
   folder (``dem_copernicus_<key>.tif``), with a JSON file beside it that
   records the GLO-90 tiles used, if any.

So the fetched DEM is **resampled twice**: once when the tiles are merged
(only if GLO-30 and GLO-90 are mixed) and once when it is reprojected. The
grid is 30 m, but the detail is never finer than the source: 30 m for
GLO-30 cells, and 90 m for GLO-90 cells. Bilinear resampling also smooths
sharp edges a little, for example at embankments.

OpenStreetMap buildings that cross the edge of the box stay whole, and
some roads reach a little past it. The 200 m margin of the DEM covers
them. Overture roads are cut exactly at the box. So a fetched data set does not normally give
the error "outside the DEM extent".

.. figure:: ../figures/fetch_dem.png
   :width: 75%
   :alt: A fetched 30 m DEM with roads, buildings and the bounding box.

   A DEM fetched for a 0.7 km × 0.55 km box in Leipzig. The red line is
   the bounding box; the DEM reaches about 200 m past it. Single bright
   or dark cells among smooth terrain are typical of a DSM in a town:
   they show the tops of buildings and trees, not the ground.

Provenance and attribution
--------------------------

The provenance of the fetch (``inputs.provenance``, and the metadata of the
network bundle) records for the DEM: the source, the URL template, the
attribution, the CRS, the bounding box, the fetch time, whether the cache
was used, and the GLO-90 tiles used. When GLO-90 tiles were used, the
source reads ``Copernicus GLO-30 (GLO-90 where GLO-30 has no tile)`` and a
``resolution_note`` names the cells.

Because pysewer resamples the DEM, the result is a *derived* product. Its
attribution is :data:`pysewer.sources.COPERNICUS_DERIVED_ATTRIBUTION`:
"produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus
Defence and Space GmbH 2014-2018 provided under COPERNICUS by the European
Union and ESA; all rights reserved". Put it on maps and in reports that
use the fetched DEM.

Cache and offline use
---------------------

The cache key is the rounded bounding box, the CRS and the DEM source. A
second fetch of the same box reads the cache. With ``--offline``
(``offline=True``) pysewer never uses the network and stops with
``OfflineCacheMissError`` (exit code 5) if the DEM is not in the cache.
:func:`pysewer.sources.fetch_dem` fetches only the DEM, with the same cache
files and without the area limit of ``fetch_inputs``.

Use your own DEM
================

There are two ways.

**As the DEM of the run** (``pysewer run --dem dem.tif ...``,
``Inputs(dem="dem.tif", ...)``, ``ModelDomain("dem.tif", ...)``). pysewer
uses the file as it is. The file must meet the requirements above. You are
responsible for its CRS and its coverage.

**As the DEM source of a fetch** (``--dem-source dem.tif``,
``fetch_inputs(bbox, dem_source="dem.tif")``). pysewer fetches the roads and
the buildings and takes the DEM from your file:

* It reads only the bounding box plus twice the margin (400 m) from the
  file. A large national DEM is fine.
* It **keeps the cell size** of your DEM.
* If the file is in another CRS than the working CRS, it reprojects that
  window with bilinear resampling and writes it to the cache.
* If the file is already in the working CRS and at most 4 times the size
  of the window, it uses the file directly, without a copy.
* Without ``crs``, a projected DEM keeps its own CRS. A DEM in degrees is
  reprojected to the UTM zone of the box.
* It stops with ``The DEM ... does not overlap the bounding box`` if the
  file does not cover the box at all.

What pysewer does when it loads a DEM
-------------------------------------

* If the DEM has a nodata tag, pysewer reads the DEM into memory and
  replaces the nodata cells with 0. The file does not change. The value 0
  then means "no data". So a cell whose real elevation is
  exactly 0.00 m also counts as nodata. This can matter on coasts and
  below sea level.
* It samples each road and connection every ``preprocessing.dx`` metres,
  plus the end point, and takes the value of the nearest cell. It rounds
  the elevation to 0.01 m.

Errors and warnings
===================

pysewer checks the DEM in several places. The table lists each message
and its fix.

.. list-table::
   :header-rows: 1
   :widths: 32 30 38

   * - Message
     - Cause
     - Fix
   * - ``The DEM has no CRS``
     - The file has no coordinate reference system.
     - Set the CRS that the data is in, for example
       ``gdal_edit.py -a_srs EPSG:25833 dem.tif``.
   * - ``The DEM CRS must be projected (metres)``
     - The DEM is in degrees (for example EPSG:4326).
     - Reproject it, for example
       ``gdalwarp -t_srs EPSG:32633 -r bilinear in.tif out.tif``, or use
       it as ``--dem-source``, which reprojects it for you.
   * - ``No Elevation Data for Coordinates X Y: the point is outside the
       DEM extent``
     - A road or a connection reaches past the DEM. The message gives the
       DEM bounds.
     - Use a DEM that covers the roads with a buffer, or clip the roads to
       the DEM (see below). With ``pysewer fetch`` this does not normally
       happen.
   * - ``No Elevation Data for Coordinates X Y: the DEM cell at this point
       is nodata``
     - The point is inside the DEM, on a nodata cell: a gap in the data,
       a lake, or an empty edge after a reprojection.
     - Fill the gap (for example ``gdal_fillnodata.py``), or clip the
       roads away from it. Clip a cell or two inside the edge of a
       reprojected DEM.
   * - ``DEM profile implies a N% gradient ...``
       (a warning, ``preprocessing.max_plausible_gradient``)
     - The gradient between two samples next to each other, measured over
       at least one DEM cell, is more than the limit (default 1.0, so
       100 %). See `The steep-gradient warning`_.
     - Check the location in the message. Act on it only if the DEM is
       wrong there.
   * - ``No Copernicus DEM tile (GLO-30 or GLO-90) covers ...``
     - The fetch found no tile for the box, for example over open water.
     - Use a local DEM with ``--dem-source``.
   * - ``DemConnectionError``
     - The Copernicus server cannot be reached.
     - Check the internet connection, or use the cache with ``--offline``.
   * - ``OfflineCacheMissError``
     - ``--offline`` and the DEM of this box and CRS is not in the cache.
     - Fetch once with a network, with the same box, CRS and cache folder.

Clip the roads to the DEM
-------------------------

If you cannot get a larger DEM, clip the roads (and the buildings) to the
DEM, a little inside its edge:

.. code-block:: python

    import geopandas as gpd
    import rasterio
    from shapely.geometry import box

    with rasterio.open("dem.tif") as src:
        inner = box(*src.bounds).buffer(-2 * max(src.res))  # two cells inside
        crs = src.crs

    roads = gpd.read_file("roads.gpkg").to_crs(crs).clip(inner)
    buildings = gpd.read_file("buildings.gpkg").to_crs(crs).clip(inner)

The two-cell buffer keeps the roads away from the edge cells, which are
often nodata after a reprojection.

The steep-gradient warning
--------------------------

pysewer compares each sample of a profile with the one before it. It
divides the change in elevation by the distance between the two samples,
or by the DEM cell size if that is larger. If the result is more than
``preprocessing.max_plausible_gradient`` (default 1.0, so 100 %), it
gives the warning once for that profile.

**Why at least one cell.** pysewer takes the value of the nearest cell, so
a profile steps where it crosses from one cell to the next. On a coarse
DSM, two cells next to each other can differ by several metres (roofs,
trees, embankments). The last sample of a profile is often only a few
metres from the one before it. Over that short distance, a valid cell step
would look like a cliff. Over one cell it is a plausible gradient, so a
valid coarse DEM does not give the warning.

**The usual cause: untagged nodata.** The DEM has cells without data that
are not tagged as nodata, for example a border of 0 in high terrain. The
profile then drops by hundreds of metres within one cell. These values
corrupt the slopes, the velocities and the station places without any
error. The message shows the two elevations: a drop to 0 or to a large
negative value means untagged nodata. Fix the tag, for example
``gdal_edit.py -a_nodata 0 dem.tif`` (only if 0 is never a real elevation
in the area), and run again.

**Other causes.** Real terrain steeper than 100 % over one cell is rare. It
can occur at a quarry, a retaining wall or a cliff, or on a fine DSM at the
edge of a tall building. Check the location in the message. If the DEM is
correct there, you can ignore the warning or raise the limit.
``preprocessing.max_plausible_gradient`` changes only the limit of the
warning, not the design.

Where to get a DEM
==================

Use the best DEM that exists for your area, in this order:

1. a national or regional **LiDAR DTM** (bare earth, 0.5–5 m),
2. a global **bare-earth** model (30 m),
3. a global **surface** model (30 m), for example the Copernicus DEM that
   ``pysewer fetch`` downloads.

National and regional LiDAR DTMs
--------------------------------

Many countries publish a LiDAR DTM as open data. Some examples:

.. list-table::
   :header-rows: 1
   :widths: 25 35 40

   * - Area
     - Product
     - Notes
   * - Germany
     - DGM1 of the federal states
     - 1 m. Open data in most states, from the state geoportal.
   * - Netherlands
     - AHN (Actueel Hoogtebestand Nederland)
     - 0.5 m, open data.
   * - England
     - Environment Agency LiDAR Composite DTM
     - 1 m (and 2 m), Open Government Licence.
   * - France
     - IGN RGE ALTI, LiDAR HD
     - 1 m and finer, open data.
   * - Switzerland
     - swisstopo swissALTI3D
     - 0.5 m and 2 m, open data.
   * - Denmark
     - Danmarks Højdemodel (DHM)
     - 0.4 m, open data.
   * - USA
     - USGS 3D Elevation Program (3DEP)
     - 1 m where LiDAR exists, otherwise 1/3 arc-second (about 10 m);
       public domain.

Many other countries, states and cities have similar products. Search the
national mapping agency or the open-data portal for "DTM", "DGM",
"bare-earth" or "LiDAR". Check the licence, the CRS and the height system
of each product. Use a DTM, not a DSM, when both exist.

Global DEMs
-----------

.. list-table::
   :header-rows: 1
   :widths: 22 18 60

   * - DEM
     - Type
     - Notes
   * - Copernicus GLO-30
     - surface
     - 30 m, data from 2011–2015. Built into pysewer
       (``dem_source="copernicus"``). GLO-90 (90 m) fills its gaps.
   * - FABDEM
     - bare earth
     - 30 m. The Copernicus DEM with buildings and forests removed by
       machine learning. Often the best global choice in towns. **Licence
       CC BY-NC-SA 4.0: non-commercial use only.** Download it and use it
       with ``--dem-source PATH``.
   * - NASADEM
     - surface
     - 30 m, an improved SRTM from radar data of February 2000. Public
       domain. Older than Copernicus.
   * - ALOS World 3D (AW3D30)
     - surface
     - 30 m, from JAXA, from optical images. Free, with registration.

`OpenTopography <https://opentopography.org>`_ serves most of these global
DEMs, and some national LiDAR data, for a bounding box. It needs a free
API key.

A global 30 m DEM is a good start for a first layout or for an area
without a LiDAR DTM. For a design that you will build, use a DTM with 1–5 m
cells and check the result in the field.
