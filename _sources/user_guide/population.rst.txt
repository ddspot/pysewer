.. SPDX-FileCopyrightText: 2023 Helmholtz Centre for Environmental Research (UFZ)
.. SPDX-License-Identifier: GPL-3.0-only

Population estimate
===================

pysewer sizes the pipes from the wastewater that each building sends to the
network. The wastewater comes from the number of people in the building.
Buildings from OpenStreetMap or Overture Maps have no population. The module
:mod:`pysewer.population` estimates it. This page describes the method, every
default value, the reason for the value and how to change it.

Tutorial
--------

A tutorial notebook runs the method on a small area in Leipzig and shows
each step with maps: `population_estimate.ipynb
<https://github.com/ddspot/pysewer/blob/main/notebooks/population_estimate.ipynb>`_.

When the estimate is used
-------------------------

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Input
     - Behaviour
   * - Buildings fetched for a bounding box (``pysewer run --bbox``,
       :func:`pysewer.sources.fetch_inputs`)
     - The estimate runs by default with the GHS-POP grid (``population="ghsl"``).
   * - Your own building file (``--buildings``) with an area of interest
       (``--aoi W,S,E,N``, or ``provenance["bbox_wgs84"]`` in Python)
     - The estimate runs by default with the GHS-POP grid, exactly as for
       fetched buildings, including the edge scaling to the area of
       interest (AOI).
   * - Your own building file (``--buildings``), no area of interest
     - No estimate by default. The engine uses its old rule (see
       :ref:`population-engine`). Give ``--population`` to use the estimate.
   * - You set ``optimization.inhabitants_dwelling_attribute_name``, or you
       override ``optimization.inhabitants_dwelling`` without
       ``--population``
     - No estimate. Your setting wins.

The choices for ``population`` (CLI ``--population``):

``auto``
    The default behaviour of the table above, in a form that you can write
    down (``None`` in Python gives the same). With fetched buildings, or with
    your own files and ``--aoi``, it is ``ghsl``. If the grid is not available, pysewer uses ``floor_area`` and
    records the reason in the notes. With your own files and no ``--aoi`` it is ``none``. The
    CLI and :func:`pysewer.pipeline.generate` follow the same rules, so a
    background run gives the same result as a foreground call.
``ghsl``
    Spread the GHS-POP grid over the buildings (default for fetched data).
``floor_area``
    No grid. People = floor area / m² per person.
``PATH``
    A local population raster, for example WorldPop or the German Zensus 2022
    grid. Set its unit with ``units`` (``--population-units``).
``none``
    No estimate.

The result is the building column ``population``. pysewer passes it to the
engine through ``optimization.inhabitants_dwelling_attribute_name`` for this
run only. Your configuration does not change.

Method
------

:func:`pysewer.population.assign_population` does these steps in this order.

1. **Repair the footprints.** Invalid polygons are repaired
   (``shapely.make_valid``). Only polygon parts are kept, and multi-part
   footprints are split into parts. The engine keeps only valid polygons, so
   a repaired footprint makes sure that its people reach the network.
2. **Remove duplicates.** Exactly equal footprints (for example an OSM way and
   a relation) are kept once. The footprint with the most specific
   ``building`` class is kept.
3. **Classify the use.** Each footprint is residential or not (see
   :ref:`population-classes`). Footprints smaller than ``min_area_m2`` get no
   people.
4. **Count the floors.** See :ref:`population-floors`. Floor area =
   footprint area × floors.
5. **Scale the grid to the area of interest (AOI).** A grid cell that crosses
   the edge of the AOI keeps only the share of its people that matches the
   share of its area inside the AOI. Without this step, the few buildings
   inside the AOI get all the people of the cell.
6. **Spread each cell over its buildings.** The people of a cell go to the
   residential buildings that overlap it, in proportion to
   (footprint area inside the cell × floors). Each cell keeps its count.
7. **Apply the density cap.** A building gets at most
   floor area / ``max_density_m2_per_person`` people. The excess goes to step 8.
8. **Place the remaining people.** People of cells without a residential
   building, and the excess of step 7, go to the nearest residential buildings
   within ``redistribute_radius_m`` of the cell centre. The nearest 25 m ring
   is filled first. In a ring, people are shared by floor area, up to the
   density cap of each building. People that cannot be placed stay
   *unassigned* and are reported.
9. **Use floor area where the grid gives no people.** A residential building
   that gets no grid people at all uses floor area / m² per person (method
   ``floor_area``). "No grid people at all" means: no cell with people
   overlaps the building, and it received nothing in step 8. See
   :ref:`population-calibration`.
10. **Merge equal centroids.** The engine identifies a building by its
    centroid. Buildings with the same centroid are merged and their people are
    added, so that no person is lost.

After these steps one equation is true, and the tests check it::

    sum(population) - floor_area_population + unassigned_population
        == total_grid_population

``total_grid_population`` is the sum of the scaled cells (step 5). The
floor-area people are outside the grid, so the equation subtracts them.

Default values
--------------

The table gives each default, the reason for it and how to change it.
Python names are arguments of :func:`~pysewer.population.assign_population`.
In :func:`pysewer.pipeline.generate` give them in ``population_options``.

.. list-table::
   :header-rows: 1
   :widths: 22 12 40 26

   * - Setting
     - Default
     - Reason
     - Change it with
   * - Population grid
     - GHS-POP E2025, R2023A, 100 m
     - Open (CC BY 4.0), global, 100 m cells, census-based. It is good for
       totals. For single blocks it can be wrong by about 40 % (Leipzig,
       compared with the city's own register). Use a national grid where you
       have one.
     - ``--population PATH``
   * - Unit of a local raster
     - ``count`` (people per cell)
     - GHS-POP and most census grids give counts. A density raster
       (people/km²) read as counts gives about 100× too many people.
     - ``units``, ``--population-units`` (``count``, ``per_km2``, ``per_ha``,
       ``per_m2``)
   * - Area of interest (AOI)
     - The bounding box of the fetch; none for your own files
     - Grid cells at the edge must not give all their people to the few
       buildings inside the AOI. Measured case: Leipzig, 0.39 km², 2,257
       people before scaling and 1,386 after.
     - ``aoi`` (a WGS84 bounding box or a polygon in the building CRS)
   * - Minimum footprint
     - 25 m²
     - Sheds, garages and kiosks are often not mapped with a use. In informal
       or rural areas, dwellings can be smaller: use a lower value there.
     - ``min_area_m2``, ``--population-min-area``
   * - Floor height
     - 3.0 m
     - A typical storey height. Floors = floor(height / 3.0 m), at least 1.
       The roof does not count as a floor: a 4.6 m house is 1 floor.
     - ``floor_height``
   * - Floors when unknown
     - 1
     - Many buildings have no levels and no height. One floor is the safe
       lower value.
     - ``default_floors``
   * - Floor area per person (fallback)
     - 35 m² (or calibrated)
     - Gross floor area (walls and stairs included) per person. Used only
       where the grid has no people. When possible, the value is measured in
       the same run (see :ref:`population-calibration`).
     - ``m2_per_person``, ``--population-m2-per-person``
   * - Calibration of the fallback
     - On
     - Uses the local density of the grid-covered buildings instead of one
       global value.
     - ``calibrate``, ``--population-no-calibration``
   * - Calibration: minimum buildings
     - 20
     - Fewer buildings give an unreliable value. The value must be at least 1.
     - ``calibration_min_buildings``
   * - Calibration: allowed range
     - density cap (10 m²) to 200 m² per person
     - Values outside the range come from bad data. The lower end is the
       density cap (at least 10 m²), so a fallback building cannot exceed the
       cap.
     - fixed
   * - Density cap
     - 10 m² floor area per person
     - Where mapping is incomplete, a whole cell can land on one small house
       (for example 400 people on 80 m²). The cap only stops such errors.
       Normal housing is far below it. Dense informal settlements may need a
       lower value.
     - ``max_density_m2_per_person``, ``--population-max-density``
       (0 switches it off)
   * - Search radius for remaining people
     - 200 m (rings of 25 m)
     - About two grid cells. People are placed near the cell they belong to.
     - ``redistribute_radius_m``, ``--population-radius`` (0 switches it off)
   * - Floor-area buildings receive remaining people
     - No
     - They already have their own estimate. Adding grid people would count
       people twice, and the *unassigned* value would no longer show where
       the grid and the map do not agree.
     - fixed
   * - Method
     - ``auto``
     - Grid where the grid has people, floor area elsewhere.
     - ``method`` (``auto``, ``grid``, ``floor_area``). Not allowed in
       ``population_options``.
   * - Grid margin around the bounding box
     - 300 m
     - Buildings near the edge need the cells next to them.
     - fixed
   * - Download retries
     - 2 retries, first wait 2 s (doubled per retry); timeout 60 s per
       network read
     - Short network failures do not stop the run. The timeout applies to each
       network read, not to the whole download of a tile.
     - ``retries``, ``retry_wait`` of
       :func:`~pysewer.population.fetch_population_grid`

.. _population-classes:

Residential and non-residential buildings
-----------------------------------------

A building gets people only if it is residential. The use is found in this
order. The first rule that decides wins.

1. **The** ``building`` **class** (OSM tag or Overture class; reason
   ``class``). A class in :data:`~pysewer.population.RESIDENTIAL_CLASSES`
   (``residential``, ``house``, ``apartments``, ``detached``,
   ``semidetached_house``, ``terrace``, ``bungalow``, ``dormitory``, ``hut``,
   ``cabin``, ``farm``, ``ger``, ``static_caravan``, ``houseboat``) is
   residential, also when the building has a subtype or the tags of step 3. A
   class in :data:`~pysewer.population.NON_RESIDENTIAL_CLASSES` (for example
   ``garage``, ``shed``, ``warehouse``, ``school``, ``church``,
   ``greenhouse``, ``water_tower``) is not residential, whatever the subtype
   or the tags say. The reason: some Overture garages carry the subtype
   ``residential``.
2. **Overture** ``subtype`` (reason ``subtype``), only when the class is
   generic or unknown (``yes``, empty, or a value in neither table). A value in
   :data:`~pysewer.population.OVERTURE_RESIDENTIAL_SUBTYPES` (``residential``)
   is residential. A value in
   :data:`~pysewer.population.OVERTURE_NON_RESIDENTIAL_SUBTYPES`
   (``commercial``, ``industrial``, ``civic``, ``education``, ``medical``,
   ``religious``, ``agricultural``, ``transportation``, ``service``,
   ``military``, ``entertainment``, ``outbuilding``) is not. Other values are
   skipped.
3. **OSM tags**, only for a generic or unknown class (reason ``tag``). A
   ``shop`` or ``office`` tag, an ``amenity`` tag that is not in
   :data:`~pysewer.population.RESIDENTIAL_AMENITIES` (``social_facility``), or
   ``tourism`` in :data:`~pysewer.population.NON_RESIDENTIAL_TOURISM`
   (``hotel``, ``hostel``, ``guest_house``) makes the building
   non-residential.
4. **Any other building** is residential (reason ``default``).

``hut`` is residential because OSM defines it as a small, simple dwelling.
The lookup ignores upper and lower case. A value with several parts (for
example ``house;garage``) is residential if one part is residential. The
provenance key ``n_by_use_reason`` counts the buildings per reason.

Non-residential buildings get no people. They still get a house connection.
Their own wastewater (schools, hospitals, offices) is not yet part of the
design flow.

.. _population-floors:

Floors
------

The floors come from the first value that is present:

1. ``levels``, ``num_floors`` (Overture) or ``building:levels`` (OSM);
2. floor(``height`` / ``floor_height``), at least 1 (``height`` or
   ``building:height``);
3. ``default_floors``.

.. _population-calibration:

Floor-area fallback and calibration
-----------------------------------

A residential building that gets no grid people at all (no cell with people
overlaps it, and it received nothing in step 8) uses
floor area / m² per person. This happens in new areas that the grid does not
show yet, in a missing grid tile, or when there is no grid at all.

With a grid and ``method="auto"``, pysewer measures the floor area per person
of the buildings that overlap a cell with people in the same run: the sum of
their floor area divided by the sum of their grid people (before step 8). If
at least ``calibration_min_buildings`` (20) such buildings exist and the value
is between the density cap and 200 m² per person, the fallback uses that
value. Else it uses ``m2_per_person`` (35 m²). The provenance key
``calibration`` records the value, whether it was used and why;
``m2_per_person_used`` gives the value that was applied.

The fallback is an estimate, also with calibration:

- The calibrated value is the **average** of the run. An area with a lower or
  higher density than the average gets the wrong number of people. In a test
  in Leipzig (0.39 km², grid set to 0 in the east), the full grid gave 179
  people to the fallback buildings. The calibrated fallback gave 363 people,
  and the fixed 35 m² gave 967 people. Calibration made the error smaller, but
  the error was still a factor of 2.
- The calibrated value also tends to be a little high: the edge scaling and
  the density cap remove people but not floor area, and a building that
  overlaps an empty cell counts all its floor area. The range of 10 to 200 m²
  limits the effect.

Check the fallback buildings (``population_method == "floor_area"``) when
they carry a large part of the people. The tutorial notebook shows this test.

Data download
-------------

GHS-POP is published as zip files of 1000 km × 1000 km tiles (about 40 MB
each). A zip file is one compressed stream, so a partial read does not save
data. pysewer therefore:

1. downloads each needed tile once into ``<cache>/ghsl/`` and checks it;
2. cuts the bounding box (plus 300 m) out of the local tile and caches this
   small clip.

A later bounding box in the same tile needs no download, and works offline.
The same bounding box again uses the clip. Delete ``<cache>/ghsl`` to free
the space.

A list of the tiles that exist ships with pysewer
(``pysewer/data/ghsl_pop_tiles.json``, 375 tiles). A tile that is not on the
list is sea: it gives 0 people and needs no download, and the clip is
complete and cached. A listed tile that the server does not find (404) is a
server or release problem: pysewer logs a warning and marks its area as no
data. Buildings there use the floor-area fallback, and the clip is not
cached (it is written as ``*.partial.tif``). Only when all needed tiles are
missing, pysewer raises an error (``FetchError``). The provenance key
``tile_cache`` records the tiles found in the cache, the tiles downloaded and
the number of bytes. The download of a tile has a timeout of 60 s per network
read, not per download. A network failure is retried and then raises
``PopulationConnectionError``.

How the list is kept up to date: the script
``scripts/update_ghsl_land_index.py`` reads the directory listing of the
release on the JRC server and writes the JSON file (release, source URL,
retrieval date, number of tiles and the columns of each row). Run it when JRC
publishes a new release. ``python scripts/update_ghsl_land_index.py --check``
compares the shipped file with the server and exits with 1 if they differ.

Provenance
----------

The bundle metadata records the estimate under
``provenance["extra"]["population"]``:

- the mode, the grid source, release, licence and attribution;
- ``total_grid_population`` (scaled to the AOI) and
  ``grid_population_unscaled``;
- ``assigned_population``, ``unassigned_population`` and
  ``floor_area_population``;
- ``n_capped``, ``capped_population``, ``n_received`` and
  ``redistributed_population``;
- the number of buildings per method (``n_by_method``), and the numbers of
  repaired, duplicate and merged footprints;
- the values of the settings in the table above.

The building column ``population_method`` gives the method of each building:
``grid``, ``floor_area``, ``grid_zero``, ``grid_uncovered``,
``non_residential`` or ``too_small``. The column ``population_redistributed``
gives the people that the building received in step 8.

.. _population-engine:

From people to flow
-------------------

The engine turns people into flow with the ``optimization`` settings (see
:doc:`../api_reference/config_settings`):

.. list-table::
   :header-rows: 1
   :widths: 35 15 50

   * - Setting
     - Default
     - Meaning
   * - ``daily_wastewater_person``
     - 0.15 m³
     - Wastewater per person and day (150 L).
   * - ``peak_factor``
     - 4.0
     - Peak flow / mean flow, with ``peak_factor_method: constant``.
       ``harmon`` and ``babbitt`` make the factor smaller for more people,
       up to ``peak_factor_max`` (6).
   * - ``infiltration_fraction``
     - 0.0
     - Infiltration as a fraction of the daily flow. It is added to the peak,
       not multiplied.
   * - ``inhabitants_dwelling``
     - 2
     - People per building when there is no population column (the old rule;
       used for your own files without ``--population``).

Peak flow at a node = (peak factor × people × daily wastewater + infiltration)
/ 86 400 s, summed over all buildings upstream.

Limits
------

- GHS-POP is a model. Check the totals against local data where you can.
- Non-residential wastewater is not included.
- The population is for one year (2025). There is no growth to a design year.
- A building with several parts gets one engine node per part. A population
  column that you give yourself is copied to each part.

Data licence
------------

GHS-POP R2023A: Schiavina, M., Freire, S., Carioli, A., MacManus, K. (2023),
European Commission, Joint Research Centre (JRC), CC BY 4.0. Name this source
when you publish results that use it.
