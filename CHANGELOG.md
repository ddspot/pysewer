# Changelog

All notable changes to pysewer are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Routing backends and routing bounds (`pysewer.steiner`, optional extra
  `pysewer[steiner]` for SteinerPy). See the docs page "Routing: RSPH,
  exact trees and bounds".
  - `route_and_design(..., router=...)`: the routing function is a
    parameter. The default is `rsph_tree`; the results do not change.
  - `pysewer.steiner.routing_certificate`: a proven lower bound on the cost
    of every tree (Wong's dual ascent, implemented in pysewer; no extra
    package), and with it the largest possible gain over a given tree, for
    example the RSPH tree. `method="exact"` uses the integer program.
  - `pysewer.steiner.steiner_tree` and `make_steiner_router`: the optimal
    tree with SteinerPy (directed Steiner arborescence), with a time limit,
    a solver status and a fallback to RSPH. Several sinks are handled with
    a virtual root. Every fallback is logged; `route_and_design` counts
    them in `graph["station_aware"]["router_fallbacks"]`.
  - `pysewer.steiner.near_optimal_trees`: different trees within a given
    cost of the optimum, to compare their designs.
  - `pysewer.steiner.prize_collecting_tree`: connect a building only where
    the sewer costs less than a given alternative (for example on-site
    treatment).
  - `pysewer.routing.tree_from_arcs` and `check_tree`: build and check a
    tree from the arcs of any external router (moved from
    `benchmarks/scripts/design_from_arcs.py`, now with several sinks).
  - Every routed tree records its router in `graph["router"]`; the network
    bundle keeps it in `metadata["router"]`.
  - Benchmarks: `benchmarks/scripts/steiner_study.py` (routing optimality
    and design effect) and `benchmarks/scripts/synthetic_cases.py`
    (synthetic street networks of three families and four terrains). The
    docs page summarises the results.

- Tutorial notebook `notebooks/fetch_data.ipynb`: fetch roads, buildings
  and a DEM for a bounding box. It shows the source, grid and margin of the
  fetched DEM, the provenance and attribution, the offline cache, Overture
  Maps and a local DEM, and designs a network from the result.
- Docs page "DEM: sources, fetching and checks". It gives the requirements
  for a DEM, the Copernicus DEM that the fetch downloads and how pysewer
  prepares it (margin, 30 m grid, bilinear resampling, GLO-90 fill), how to
  use your own DEM, each DEM error and warning with its fix, and where to
  get a DEM. The API reference now has a page for `pysewer.sources`.

- Depth-aware placement of lifting stations: `optimization.design_method:
  "depth_aware"`. The default `"greedy"` places a lifting station only
  where a gravity pipe would be deeper than `tmax`. `"depth_aware"` weighs
  the excavation against `station_cost` over the whole routed network.
  - Cost model, in metres of shallow pipe: one metre of gravity pipe at
    depth d costs `1 + excavation_weight * d**2` (new setting, default
    0.1); a public station costs `station_cost`.
  - `pysewer.depth_design.plan_lifting_stations` finds the cheapest
    stations by dynamic programming over the arrival depths (0.05 m grid).
    `calculate_hydraulic_parameters` then lays the network with them (new
    argument `lifting_stations`) and still adds a station wherever a pipe
    would pass `tmax`. The plan is in `G.graph["depth_aware"]`.
  - `design_method: "gravity_first"`: the fewest public stations that the
    rules allow (cover, slope, `tmax`); among those, the least excavation.
    It is the depth-aware plan with a station cost larger than any
    excavation (`pysewer.depth_design.gravity_first_station_cost`).
    It never has more stations than `"greedy"`.
  - `pysewer.depth_design.design_with_plan` lays the network with the plan,
    plans again with the final diameters, and keeps the best design.
  - `pysewer.depth_design.design_cost` gives the total cost of a designed
    network with the same model.
  - The docs page "Trench depth, cover and stations" explains the cost
    model and the method.

- Tutorial notebook `notebooks/design_tradeoff.ipynb`: greedy against
  gravity first, the trade-off curve and its knee, local prices, maps and
  depth along a flow path, on the example case. The docs pages "Trench
  depth, cover and stations" and "Choosing a design" show its figures
  (`docs/source/figures/`) and link to it. The figures use the house style
  of the Urban Water toolset (`notebooks/styles/publication.mplstyle`).
- Docs page "Choosing a design: stations or depth": a decision guide for
  the design method and the point of the trade-off curve, with the results
  of the benchmark cases.
  - `pysewer.tradeoff.weights_from_prices` converts local prices (a station,
    one metre of sewer at two depths) into `station_cost` and
    `excavation_weight`. `pysewer.tradeoff.lifetime_cost` adds the operation
    over the design life.

- The trade-off between stations and trench depth:
  `pysewer.tradeoff.design_tradeoff` designs a routed network for greedy,
  gravity first and a range of station costs. It returns the table of
  points, the trade-off curve (Pareto front) and its knee.
  - `pysewer run --tradeoff` (and `generate(..., tradeoff=True)`) records
    the result in `provenance["extra"]["tradeoff"]` of the bundle and lists
    the curve in the summary.
  - The HTML report shows the curve in a new section "Stations and trench
    depth", if the bundle has it.

- Trench depth and drop metrics. They show how deep the design step lays
  the gravity pipes, and where it needs drops.
  - `metrics.depth_bands` gives the gravity length in each depth band
    (0-1.5 m, 1.5-3 m, 3-5 m, 5 m and more), measured along the pipe
    profiles, and the largest depth at a profile point.
  - `metrics.drop_structures` lists each manhole where a gravity pipe ends
    above the outgoing gravity pipe (0.05 m or more). It tells a public
    sewer from a house connection. Stations and sinks give no drops.
  - `network_metrics` has the new keys `gravity_length_by_depth_m`,
    `gravity_length_deeper_3m_m`, `gravity_length_deeper_5m_m`,
    `max_depth_along_m`, `n_drops_public`, `n_drops_private`,
    `max_drop_public_m`, `total_drop_public_m` and
    `drop_count_public_by_height`. The schema stays `metrics/1`: no key
    changes or disappears.
  - The HTML report shows the gravity length deeper than 3 m and the
    drops in the public sewer, in the key numbers and in the comparison
    of variants.
  - `benchmarks/scripts/depth_baseline.py` records these metrics for a
    list of cases, with RSPH and with `route_and_design`.

- `pysewer.population` gives each building a number of inhabitants.
  Before, every fetched building counted as one dwelling with 2 people.
  - It spreads the people of each GHS-POP E2025 grid cell (100 m, JRC
    GHSL, CC BY 4.0) over the residential buildings in that cell. The
    weight of a building is its footprint area times its floors. Each
    cell keeps its count. People in cells without a residential
    building are recorded as unassigned.
  - Non-residential buildings (for example garages, warehouses and
    schools) and footprints smaller than 25 m2 get no inhabitants.
  - Floors come from `building:levels` (OSM), `num_floors` (Overture)
    or the height divided by 3 m. The default is 1 floor.
  - When no grid is available, the number of inhabitants is the floor
    area divided by 35 m2 per person.
  - A local population raster (for example WorldPop or Zensus) can
    replace GHS-POP.
- `pipeline.generate` has the options `population`,
  `population_options`, `cache_dir` and `offline`. Fetched inputs use
  `"ghsl"` by default. Local inputs keep the old behaviour.
  - The engine reads the result through
    `optimization.inhabitants_dwelling_attribute_name` for this run
    only.
  - The bundle provenance records the source, the grid total and the
    assigned and unassigned people.
  - If the grid is not available, the default mode uses the floor area
    and records the reason in the notes. An explicit mode raises the
    error.
- A GHS-POP tile that the server does not find (404) is no longer open
  sea.
  - If no needed tile exists, `fetch_population_grid` raises
    `FetchError`. The default mode then uses the floor area.
  - If only some tiles are missing, their area is no data. Buildings
    there use the floor area. The provenance lists `missing_tiles`.
    The tool logs a warning and does not cache the clip.
    The clip is written as `*.partial.tif`. Later fetches delete partial
    clips older than one day, and a complete clip of the same box
    replaces its partial clip.
- `pysewer run --population ghsl|floor_area|none|PATH`.
- Fetched buildings keep `levels` and `height`. The cache file names
  change, so buildings fetched before are fetched again.
- `fetch_inputs` and `fetch_dem` use Copernicus GLO-90 (90 m) for a
  1 degree cell that has no GLO-30 tile. GLO-30 has no tiles for Armenia
  and Azerbaijan. The tool resamples the mixed tiles to the 30 m grid.
  It logs a warning and records the GLO-90 cells in
  `provenance["dem"]["fallback_glo90_tiles"]`. The HTML report names
  them in the DEM note.
  When neither tile exists, the error shows the bounding box. A network
  failure raises `DemConnectionError` (a `FetchError`) instead of a
  "no tile" message.
- `fetch_inputs` can get roads and buildings from Overture Maps
  (`source="overture"`) as well as from OpenStreetMap. Overture data
  comes from GeoParquet files on S3, so it works on networks that block
  the Overpass servers. Buildings that are underground or smaller than
  20 m2 are not used. The CLI option is `--source overture`.
- You can set the Overpass server: the `overpass_url` argument, the
  environment variable `PYSEWER_OVERPASS_URL`, or `--overpass-url`.
- `pysewer.sources.fetch_dem` gets only the DEM for a bounding box.

- The `pysewer` command runs pysewer from a terminal. `pysewer run`
  designs a network from files or from a bounding box (`--bbox`) and
  writes a bundle and an HTML report. `pysewer fetch`, `pysewer report`,
  `pysewer compare` and `pysewer profile` do one task each. The exit
  code tells the type of error: 3 for bad input, 4 for an area that is
  too large, 5 for no data in the cache when offline, 6 when a server
  cannot be reached. `--progress jsonl` writes one JSON object for each
  progress step (version 1).
- CI tests pysewer on Python 3.12 from wheels only, as the RustGIS
  plugin installs it.

- `pysewer.sources.fetch_inputs` gets the input data for a bounding box
  anywhere in the world: roads and buildings from OpenStreetMap and the
  Copernicus GLO-30 DEM (30 m). It reprojects the data to a UTM CRS and
  keeps it in a cache. Use `offline=True` to use only the cache.
  Install the `fetch` extra (osmnx 2.0 or later). The Copernicus DEM is
  a surface model: buildings and trees can make the ground too high.
  `preflight_building_count` counts the buildings in a box before you
  get the data.

- The HTML report compares design variants. Give `build_report` two or
  more bundles. A selector changes the variant on the map, in the key
  numbers, in the findings and in the profile. A map layer shows the
  pipes that were added, removed or changed against the first variant.
  Bar charts show the key numbers of each variant and the difference to
  the first variant. A table shows the settings that are different.

- `pysewer.pipeline.generate` designs a network from a DEM, roads and
  buildings in one call and returns a `NetworkBundle`. You can give the
  sink, a sink in another CRS and configuration overrides. The
  overrides apply only during the call. `progress` receives the stage,
  a fraction and a message, also during the routing. An exception from
  `progress` stops the run. Roads and buildings in another CRS are
  reprojected to the CRS of the DEM.
- `pysewer.config.manager.use_config` sets the active configuration in
  a `with` block and sets the old configuration again at the end.

- `pysewer.viz.mpl` draws a network and a longitudinal profile with
  matplotlib (`plot` extra). `plot_network` colours the pipes by
  diameter, pipe type, depth or another column, and can mark the pipes
  with findings. `plot_profile` draws the ground, the pipe, the water
  level, the manholes, the drops, the stations and a band with the
  diameter and the fall of each pipe.

- `pysewer.viz.report.build_report` writes one HTML file for a network.
  The file shows the network on a web map, the key numbers, the
  findings of the quality check and a longitudinal profile. Click a
  node on the map to show its profile to the sink. The file loads
  MapLibre GL and Plotly.js from a CDN (with integrity hashes) and the
  basemap from OpenFreeMap. All network data is in the file. It has a
  light and a dark theme and works on a phone.
- `NetworkBundle.to_geojson_dict(rounding=False)` gives the GeoJSON
  without rounding.

- `quality_checks` and `summarize_findings` give the design engine
  findings in plain words, for example "the slope is steeper than the
  maximum slope". The check names do not change.

- In the longitudinal profile, a pressure main follows the terrain.
  pysewer keeps only the invert at the two ends of a pressure main. The
  profile now calculates the depth at the two ends, interpolates it
  along the pipe and subtracts it from the ground. Before, the profile
  drew a straight line between the two ends. That line can go above the
  ground where the terrain goes down. The levels at the two ends do not
  change. `Profile.params` gives the rule (`pressurized_invert`) and
  `tmin`.

- `pysewer.compare.compare` compares two or more variants of a network.
  It gives the metrics of each variant and the difference to a base
  variant, the configuration values that are different, the pipe length
  for each diameter, the number of stations, and a spatial difference.
  The spatial difference finds the same pipe in two variants when both
  ends are within `tolerance` (default 0.01 m), also if the flow
  direction changed. It gives the shared, added, removed and changed
  length.

- `pysewer.viz.longitudinal_profile` makes the longitudinal profile
  from a node to the sink. The profile gives the ground, the invert, the
  crown and the water level along the flow path. It also gives the
  manholes, the drops, the lifting stations and the pumping stations.
  A drop is an invert step of 0.05 m or more (`drop_threshold`). A
  `pump_relay` is a pumping station that the path reaches through a
  pressure main, so the path has no lift there. `Profile.to_dict()`
  gives the profile as JSON for the report and other clients.

- `pysewer.metrics` gives key numbers and a quality check for a
  network. `network_metrics` returns lengths by pipe type, station
  counts, diameters, trench depths, an excavation proxy, hydraulic
  values and graph values. `quality_checks` returns one row for each
  problem on a pipe or node, with a severity. `summarize_findings`
  returns one line for each type of problem.
- `quality_checks` measures the cover over the pipe crown. pysewer
  measures `tmin` to the pipe invert. Thus with the default `tmin` of
  0.25 m, a pipe with a diameter of 0.2 m has 0.05 m of cover. The check
  shows this as a warning.

- `NetworkBundle` can write and read a network as a GeoPackage
  (`to_gpkg`), a GeoJSON directory (`to_geojson`) or a GeoParquet
  directory (`to_parquet`). Use `NetworkBundle.read(path)` to read it
  again. The GeoJSON files are in EPSG:4326 (RFC 7946). GeoParquet keeps
  all values without rounding. Use `to_geojson_dict()` to get the
  GeoJSON content without files.
- `export_sewer_network` can write GeoJSON (`file_format="geojson"`).

- `pysewer.bundle.NetworkBundle` holds a designed network as a pipe
  table, a node table, metadata and profiles. Use
  `NetworkBundle.from_graph(G)` to make it. The pipe table gives the
  ground, invert, crown and depth at each end of each pipe. The invert
  comes from `trench_depth_profile`. The crown is the invert plus the
  diameter. The node table gives a role for each node: `sink`,
  `building`, `pumping_station`, `lifting_station` or `junction`. The
  metadata holds the schema version, the pysewer version, the
  configuration, the CRS and the input sources. Use `to_wgs84()` to get
  a copy in EPSG:4326 for web maps.

- `pysewer.route_and_design` routes and designs the network, and routes
  it again to avoid stations. It is optional. The results of
  `rsph_tree` and `calculate_hydraulic_parameters` do not change.

  The routing weight does not include the trench depth. But the design
  step places most stations where the trench depth along the route
  becomes more than `tmax`. Thus `pump_penalty` has almost no effect on
  the stations (Arima: pump penalty 1 to 1,000,000 changes 10 of
  approximately 1,320 pipes and 1 station).

  `route_and_design` uses a loop:
  1. Route the network.
  2. Do the design step.
  3. Add `station_cost` to the weight of each edge that starts at a new
     pumping station or lifting station.
  4. Route the network again.

  The loop stops when there is no new station edge, or after
  `station_max_iterations` routings. The function returns the network
  with the lowest cost: pipe length plus `station_cost` for each pumping
  station and lifting station. `graph["station_aware"]` holds the
  results of each iteration.

  Results with the default `station_cost` (200 m), with the
  `needs_pump` change below:

  | case | stations | pipe length |
  |---|---|---|
  | Wasweta II | 81 → 60 | +3.2 % |
  | Arima | 23 → 20 | +1.1 % |
  | example | 24 → 22 | +0.5 % |
  | Chaguanas (flat) | 35 → 35 | 0 % |
  | London (flat) | 5 → 5 | 0 % |

  Only lifting stations decrease. The terrain sets the pumping stations.
  On flat terrain the gain is small or zero. A higher `station_cost`
  removes more stations and adds more pipe (at 500 m: Wasweta II
  81 → 46 stations, +7.6 %; Chaguanas 35 → 31, +2.1 %). Each iteration takes
  the time of one routing and one design step.

- Config settings `optimization.station_cost` (default 200, metres of
  gravity pipe for one station) and `optimization.station_max_iterations`
  (default 8). Only `route_and_design` uses them. The value 200 m is a
  proxy. Set it from local costs.

- The option `units` of `assign_population` (and of the `population_options`
  of `pipeline.generate`) sets the unit of a local population raster.
  The values are `"count"` (default), `"per_km2"`, `"per_ha"` and
  `"per_m2"`. A density is multiplied by the cell area. In a projected
  CRS, the area comes from the transform. In a geographic CRS, the area
  is the geodesic area of each row. The command `pysewer run` has the
  matching option `--population-units`. GHS-POP is always a count.
  The provenance records the unit.

- Population: new options for the grid method. The command
  `pysewer run` has the matching options.
  - `aoi` is the area of interest (AOI): a bounding box in WGS84 (west,
    south, east, north) or a polygon in the CRS of the buildings. An
    invalid value raises `ValueError`.
  - `max_density_m2_per_person` is the density cap. The default is
    10 m2 per person. `None` switches the density cap off.
  - `redistribute_radius_m` is the radius of the redistribution. The
    default is 200 m. `None` or 0 switches it off.
  - `pysewer run --population-max-density M2` and
    `--population-radius M` set the density cap and the radius. Use them with
    `--population ghsl` or a raster file. Use 0 to switch the option off.
  - The output has the new column `population_redistributed`. It gives
    the people that a building received from other cells. The column
    `population` holds the total.
  - The provenance records `grid_population_unscaled`, `aoi`,
    `n_capped`, `capped_population`, `n_received`,
    `redistributed_population` and `floor_area_population`.

- Population: new options for the building use, the floor area and the
  tile reading. `pysewer run` has the matching options.
  - `pysewer run --population-m2-per-person M2` sets the floor area per
    person. `--population-min-area M2` sets the smallest footprint that
    gets residents (default 25). Use a lower value in informal or rural
    areas with small dwellings. Both options work with `--population
    ghsl`, `floor_area` or a raster file. `pysewer run
    --population-no-calibration` switches the calibration off. All three
    options need a population mode other than `none`.
  - `pysewer run --population auto` is the default behaviour (the same as
    no flag): `ghsl` with `--bbox` and a fallback to floor area if the grid
    is not available, `none` with your own files. `pipeline.generate`
    accepts `population="auto"`, which equals `None`. A program such as the
    RustGIS plugin can always pass the flag. The other population options
    follow the same rules as without the flag.
  - `pysewer run --aoi W,S,E,N` gives your own files an area of interest
    (AOI) in WGS84 degrees. It fetches nothing and sets no area limit. It
    works only with `--dem`, `--roads` and `--buildings`. pysewer puts the
    box into `provenance["bbox_wgs84"]`, so the population default becomes
    `ghsl`, the grid edge is scaled to the AOI, and a grid failure falls back
    to floor area. This is the same as a foreground call of `generate` with
    that provenance. `--cache-dir` and `--offline` work with `--aoi`.
    `--aoi` and `--bbox` exclude each other. The population options follow
    the same rules as with `--bbox`.
  - `pysewer.population.POPULATION_MODES` lists the named values of
    `population`: `auto`, `ghsl`, `floor_area` and `none`. A raster path is
    the fifth form.
  - The script `scripts/update_ghsl_land_index.py` writes the land-tile
    index from the JRC server. `--check` compares the shipped file with
    the server.
  - `assign_population` has the new parameters `calibrate` (default
    True) and `calibration_min_buildings` (default 20).
  - `classify_building_use` is the one place of the use rules. It returns
    the answer and the reason (`class`, `subtype`, `tag` or `default`).
    The tables are `RESIDENTIAL_CLASSES`, `NON_RESIDENTIAL_CLASSES`,
    `OVERTURE_RESIDENTIAL_SUBTYPES`, `OVERTURE_NON_RESIDENTIAL_SUBTYPES`,
    `NON_RESIDENTIAL_TOURISM` and `RESIDENTIAL_AMENITIES`.
  - The provenance records `n_by_use_reason`, `calibration` (with
    `requested`, `used`, `reason`, `n_covered_buildings` and
    `m2_per_person`) and `m2_per_person_used`.
  - The package ships the land-tile index of GHS-POP E2025
    (`pysewer/data/ghsl_pop_tiles.json`, 375 tiles). `ghsl_land_tiles()`
    returns it. A tile that is not in the index is open sea:
    pysewer makes no request and counts zero people. The clip is complete and
    pysewer caches it. The provenance lists these tiles as `sea_tiles`.
    A tile of the index that returns 404 is still a server problem: its
    area is no data and the clip is not cached.
  - `fetch_population_grid` keeps each GHS-POP tile zip in the cache.
    GHSL tiles are single deflate streams, so a partial read does not
    save data. pysewer downloads each needed tile once (about 40 MB) into
    `<cache>/ghsl/`. It checks that the zip and its GeoTIFF open, and then
    stores the file. It never keeps a corrupt or partial download. It clips
    every box from the local zip. A later box in the same tile needs no
    download, also with `offline=True`. To free the space, delete the
    folder `<cache>/ghsl`.
  - The download retries a connection failure (`retries`, default 2;
    `retry_wait`, default 2 s) and then raises `PopulationConnectionError`.
    It sends the pysewer User-Agent. The parameter `download` writes the
    tile zip (for tests).
  - The provenance has `tile_cache` with the tile zips found in the cache
    (`hits`), the tile zips downloaded (`misses`) and `bytes_downloaded` in
    this call.
  - New module `pysewer._io` holds the helpers that `sources` and
    `population` share: bounding box check, bounding box rounding,
    retry, HTTP headers, GeoTIFF writer and unique temporary names. The
    cache file names of the roads, the DEM and the population clip do not
    change.

### Changed

- Documentation: the installation page and the README have a table of the
  Python versions (3.10 to 3.15), with what works through pip and through
  conda. pip on 3.14 and 3.15 fails because fiona has no wheels yet
  (issue 5). The classifiers now list Python 3.13.

- Documentation: new tab "User guide" with the pages Command line,
  Population estimate, Trench depth, cover and stations, and Choosing a
  design. The old URLs of these pages redirect to the new ones. The
  installation page now explains the flavours (core, plot, fetch, all, dev,
  docs) and gives a general example for HPC systems (Slurm job array,
  offline data).
- New extra `all` (`pip install "pysewer[all]"`): core, plot and fetch.

- The default `optimization.design_method` is now `"gravity_first"`
  (before: `"greedy"`). It places the same number of public stations as
  greedy on the benchmark cases, with 12 % less gravity length deeper than
  3 m and 37 % less deeper than 5 m. The design step takes about 2.5 times
  as long, because it lays up to three candidate designs. Set
  `design_method: "greedy"` for the earlier result.

- **Breaking: the cover rule.** The design step lays each pipe at least at the depth
  `max(tmin, min_cover + diameter)`, so the ground is at least `min_cover`
  above the crown of every pipe. Before, every pipe could lie at `tmin`
  (0.25 m) below the ground, measured to the invert. A DN300 pipe then had
  its crown 0.05 m above the ground. On the test data, 71 of 111 pipes had
  less than 0.25 m cover. Now none has.
  - Gravity pipes use their own diameter. When the selected diameter is
    larger than the estimate, the design step lays the pipe again for the
    larger diameter.
  - Pressure mains lie at the minimum depth of `pressurized_diameter`.
  - The routing flag `needs_pump` uses the minimum depth of the smallest
    diameter, as the design step does. Its `min_cover` check now measures
    the cover over the crown.
  - New: `optimization.min_invert_depth`, `pysewer run --min-cover`.
  - The configuration check rejects a `tmax` that is not larger than the
    minimum depth of the smallest pipe.
  - Pipes lie deeper, so some networks get more lifting stations.
  - `tmin` (and `pysewer run --tmin`) is now the minimum depth of the
    invert. Before, it acted as the minimum cover. A saved configuration
    with `tmin` keeps its value, but the value has the new meaning.
  - These changes give different networks for the same input. On the
    benchmark cases there are more stations and shallower trenches. To get
    the old maximum depth, set `tmax` to 8. No setting gives the old cover
    behaviour.
- **Breaking: the default `min_cover` is 0.5 m** (was 0.25 m). With the cover rule, a
  DN200 pipe lies at least 0.70 m deep and a DN500 pipe 1.00 m. It is a
  general value: set `min_cover` from the local standard.
- **Breaking: the default `tmax` is 6 m** (was 8 m). With 8 m, the deepest pipe of
  each benchmark case was at 7.8 to 8.0 m, 4 to 15 % of the gravity length
  was deeper than 5 m, and many drops were higher than 2 m. A lower `tmax`
  gives more lifting stations and shallower trenches.
- The new docs page "Trench depth, cover and stations" explains the
  settings, the cover rule, how the design step lays a pipe, and why drops
  form. The API reference has a page for `pysewer.metrics`.
- Population: the building use follows new rules. The order is the
  building class, then the Overture `subtype`, then the OSM tags.
  - An explicit residential class (`house`, `apartments`, `residential`,
    `detached`, `semidetached_house`, `terrace`, `bungalow`, `dormitory`,
    `hut`, `cabin`, `farm`, `ger`, `static_caravan`, `houseboat`) is
    residential. A class in the non-residential table (for example
    `garage`) is not residential. Subtype and tags do not change this.
    Some Overture garages have the subtype `residential`. They get no
    people.
  - The subtype decides only for a generic or unknown class (`yes`, empty,
    or a class in neither table).
  - For a generic or unknown class, a `shop`, an `office`, an `amenity` or
    `tourism` = `hotel`, `hostel` or `guest_house` makes the building
    non-residential. `amenity=social_facility` stays residential.
  - The non-residential table has more classes (for example `glasshouse`,
    `library`, `post_office`, `boathouse`, `bridge`, `slurry_tank`,
    `water_tower`, `monastery`).
  - `hut` is now residential. It is a small, simple dwelling.
  - The lookup of classes and tags ignores the case. Missing values
    (`None`, NaN, `pd.NA`) count as empty.
- Population: the floors from a height use `floor(height / floor_height)`
  with at least 1 floor. Before, pysewer rounded. A 4.6 m house with a
  pitched roof now has 1 floor, and 6.2 m has 2 floors. Levels still come
  first. The change lowers the floors of buildings that have only a height:
  for example 4.75 m was 2 floors and is now 1 floor. A level or a height
  of 0 or below counts as missing.
- Population: the grid method calibrates the floor-area fallback. The
  buildings that no cell with people covers used `m2_per_person`
  (35 m2). Now they use the floor area per person of the covered buildings
  in the same run: floor area divided by the people of the cells, before
  the redistribution. pysewer uses this value only if at least 20
  covered buildings exist and the value is between 10 and 200 m2 per
  person (and not below the density cap). The fallback stays under the
  density cap. `calibrate=False` switches this off.
- Fetched buildings keep the tags `amenity`, `shop`, `office` and
  `tourism` (OSM) and `subtype` (Overture). The cache keys change to v3,
  so pysewer fetches buildings again.
- Population (grid method): one redistribution step now replaces the
  plain split. It changes the numbers of fetched runs. Local data are
  not scaled at the edge. The floor-area method keeps its numbers.
  - Edge cells: `pipeline.generate` passes the fetched bounding box to
    `assign_population` as the area of interest (AOI). The count of each cell
    is scaled to the part of the cell inside the area of interest (AOI). Before, a cell at the edge counted fully.
    `total_grid_population` is now the sum of the scaled counts.
  - Density cap: a building gets at most its floor area divided by
    10 m2 per person. Before, a small house in a dense cell could get
    more people than fit inside it.
  - Redistribution: the people that a cell cannot place (no residential
    building in the cell, or the density cap) go to the nearest residential
    buildings within 200 m of the cell centre. The nearest ring of 25 m
    is filled first. The people are shared by floor area and respect the
    density cap. People that nobody can take stay in `unassigned_population`.
  - When no building is eligible, the grid is still read and scaled.
    All people of the grid are then unassigned. Before,
    `total_grid_population` and `unassigned_population` were empty.
  - Buildings with the same centroid are merged into one node. The
    density cap acts on each footprint before the merge. A merged
    building can thus hold the sum of the caps of its footprints.
  - For the grid method, `sum(population) - floor_area_population +
    unassigned_population` equals `total_grid_population`.

- `import pysewer` loads the submodules `viz`, `bundle`, `metrics`,
  `compare`, `sources`, `pipeline`, `cli` and `plotting` only when you
  use them. Thus `import pysewer` does not load matplotlib or other
  optional dependencies. If an optional dependency is missing, the error
  message tells which extra to install.

- `needs_pump` on the connection graph uses the minimum slope of the
  design step. With `min_slope_model: "self_cleansing"` (the default),
  the design step uses the self-cleansing slope of the pipe diameter
  (1:222 for DN200, flatter for larger pipes). `needs_pump` used
  `min_slope` (1:100). Thus the routing put the pump penalty on edges
  that the design step builds as gravity pipes (Chaguanas: 42 of 53
  edges). The diameter is not known before routing, so `needs_pump` now
  uses the slope of the smallest diameter. With `min_slope_model:
  "uniform"`, `needs_pump` uses `min_slope`, as before.

  Some networks change:

  | case | edges with `needs_pump` | stations | pipe length |
  |---|---|---|---|
  | Chaguanas | 53 → 11 | 35 → 35 | 0 % |
  | Wasweta II | 68 → 42 | 78 → 81 | −0.5 % |
  | Arima | 114 → 95 | 22 → 23 | −0.5 % |
  | example | 33 → 31 | 24 → 24 | 0 % |
  | London | 1 → 1 | 5 → 5 | 0 % |

  The number of stations does not decrease. The routing weight does not
  include the trench depth that causes most lifting stations. To reroute
  the network around the stations, use `route_and_design`.

### Fixed

- `rsph_tree` no longer writes `sink_coords` into the edge attributes of
  the input connection graph.
- DEM: the steep-gradient warning (`preprocessing.max_plausible_gradient`)
  came on valid coarse DEMs. pysewer reads the nearest cell, so a profile
  steps by the whole cell-to-cell difference where it crosses into the next
  cell. When that step fell between two samples only a few metres apart,
  the gradient looked very steep. The guard now measures the gradient over
  at least one DEM cell. A cliff from untagged nodata still gives the
  warning. The design does not change.
- DEM: `DEM.get_elevation` gave the same "No Elevation Data" error for a
  point outside the DEM and for a nodata cell. It now checks the DEM
  extent first. For a point outside the extent, the message gives the DEM
  bounds and tells you to use a larger DEM or to clip the roads. For a
  nodata cell, the message tells you to fill the gap or to clip the roads.
  The error type is still `ValueError`.
- Population: the options `--population-m2-per-person`,
  `--population-min-area`, `--population-max-density` and
  `--population-radius` did not check for NaN and infinity. They now
  reject these values with a clear message. `assign_population` raises
  `ValueError` for a non-finite `m2_per_person`, `min_area_m2`,
  `floor_height`, `default_floors`, `max_density_m2_per_person` or
  `redistribute_radius_m`.
- Population: an Overture `subtype` of `pd.NA` raised an error in the use
  rules. It now counts as empty.
- Population: `population_options` with the key `method` raised a
  `TypeError`. It now raises a `ValueError` with a clear message, before
  any download.
- Population: the temporary file of a clip had the name
  `<clip>.<pid>.tmp`. Two threads of one process could collide. The name now
  has the thread id and a random token.
- Population: the bounding box check of `fetch_population_grid` now
  rejects NaN and infinite values with the same message as `sources`.
- Population: an invalid building footprint lost its people. The
  engine drops invalid polygons. Now `assign_population` repairs each
  footprint first (`make_valid`, polygon parts only) and returns the
  repaired geometry. The area filter and the floor-area method use the
  repaired area. The provenance records `n_repaired`.

- Population: duplicate footprints (for example an OSM way and a
  relation) split a cell and then collapsed to one engine node. Now
  `assign_population` drops exact duplicates and keeps the most specific
  building class. It also merges buildings with an identical centroid
  and sums their people. The provenance records `n_duplicates_dropped`
  and `n_centroid_merged`.

- Population: a corrupt or truncated GHS-POP download crashed
  `pysewer run --bbox`. Now a bad zip file, an incomplete read or an
  unreadable tile raises `FetchError` (`PopulationConnectionError` for a
  network failure) and names the tile. Nothing is cached. The implicit
  default then uses the floor-area method.

- Population: a building that overlaps only cells with 0 people counted
  as covered and got 0 people. Now only a cell with more than 0 people
  covers a building. In `"auto"` mode and in `pipeline.generate`, such a
  building uses the floor-area method. With `method="grid"`, it gets 0
  and the method `"grid_zero"`.

- Population: an empty building frame, or a frame without a usable
  polygon, crashed `assign_population`. Now it returns an empty frame
  with the columns `population` and `population_method` and counters
  of 0. In `pipeline.generate`, a run without a residential building
  does not fail. The provenance counters now add up after the merge of
  identical centroids.

- `pysewer run` now rejects `--population-units` unless `--population`
  is a raster path. Before, the option had no effect with `none`,
  `floor_area` or `ghsl`.

- Population: a density raster was used as a count. Use the new option
  `units` (see Added).

- `plot_model_domain` with `plot_junction_graph=True` no longer fails.
  The junction graph does not exist. The function now plots the
  connection graph and shows a `DeprecationWarning`.

- `plot_connection_graph` now marks the nodes that need a pump.
  `needs_pump` is an edge attribute. The function now marks the
  upstream node of each edge with `needs_pump`. Before, it read
  `needs_pump` from the nodes and marked no node.

## [0.4.0] - 2026-11-14

Networks change: buildings connect to the street instead of chaining
through their neighbours, cluster centers are computed correctly, and
results no longer depend on the row order of the input files. Routing is
20–40× faster and needs a fraction of the memory, so towns of several
thousand buildings run on a laptop.

Upgrading from 0.3:

- Expect different networks with default settings: house connections
  grow 20–45 %, the street network changes by about 1 %, and some
  stations move. Reported lengths are measured along the pipes, so they
  grow too.
- pysewer no longer prints. Call `pysewer.show_progress()` to see its
  messages, or `with pysewer.capture_log() as log:` to collect them.
- In exported files `private_sewer` is a true/false column (NULL for
  street pipes), not text, and layers carry their CRS.
- The DEM file is no longer modified, so copying it before a run is not
  needed any more.

### Changed

- `rsph_tree` no longer computes all-pairs shortest paths. It runs one
  Dijkstra per terminal and gives the same layout as 0.3.1, 20–40×
  faster and with a small fraction of the memory (Chaguanas 14.3 →
  0.3 GB).
- pysewer logs instead of printing. Messages go to the `pysewer.*`
  loggers: run summaries at INFO, the per-edge pump/gravity lines
  (one per connection-graph edge) and the per-building and
  per-profile-segment details at DEBUG, problems at WARNING. Use
  `pysewer.show_progress()` (below) to see the summaries.
- `get_sewer_info` measures gravity and pressurized lengths along each
  pipe's geometry instead of the straight line between its end nodes.
  The network does not change, but the reported lengths grow: gravity
  by 0.6–1.8 % on the benchmark cases, Couva's pressurized mains by
  13 %.
- Buildings connect to the street, never through a neighbour's house
  connection. A building whose nearest road edge had already been split
  by an earlier building looked for the nearest edge of any kind, and in
  34–44 % of cases that was a neighbour's house connection, so buildings
  chained through each other depending on which came first in the file.
  House connections now grow 20–45 % (every building has its own), the
  street network changes by about 1 %, and some stations change
  (Chaguanas: 32 → 35 lifting stations and no pressurized main; Couva:
  6 → 4 pumping stations, 1 → 6 private pumps).
- Roads and buildings are put in a fixed order (by coordinates) when
  they are read, so the network no longer depends on the row order of
  the input files (shuffled Arima rows gave 41.2–42.8 km and 21–23
  lifting stations). `Roads.get_gdf()` and `Buildings.get_gdf()` return
  the rows in that order, with a fresh index.

### Added

- Graphs from `ModelDomain` carry the input CRS in `graph["crs"]`, and
  routing keeps it. `get_edge_gdf` and `get_node_gdf` return
  GeoDataFrames with that CRS, and `write_gdf_to_gpkg`,
  `write_gdf_to_shp` and `export_sewer_network` write it to the file
  (0.3.1 wrote GeoPackage and Shapefile layers without a CRS).
- `pysewer.show_progress()` prints pysewer's messages as it works
  (`"debug"` for every pipe decision, `False` to stop), and
  `with pysewer.capture_log() as log:` collects them, together with any
  warnings, into `log.lines`, `log.warnings`, `log.tail()` and
  `log.save(path)`, printing one line at the end if there were problems.
  No knowledge of Python's `logging` module needed.

### Fixed

- Reading buildings no longer warns "Geometry column does not contain
  geometry" on every run.
- No pandas 3.1 deprecation warning about `sort_values(inplace=True)`
  when clustering buildings.
- `clustering: "centers"` makes one center per cluster of two or more
  buildings, at the mean of its buildings. `Buildings.cluster_centers`
  looped over buildings instead of clusters: a cluster of n buildings
  got n copies of its center, and a building alone in its cluster added
  another copy of the previous cluster's center (Arima: 233 centers, 61
  distinct). Centers of clusters with 3 or more buildings were the
  centroid of a polygon drawn through the points in table order, which
  can cross itself and put the center away from the buildings. A
  building exactly `max_connection_length` from a road raised a
  length-mismatch error. Networks built with `"centers"` can change;
  `"none"` is unaffected.
- pysewer no longer writes to the DEM file. `DEM` (and so `ModelDomain`)
  filled declared nodata cells by overwriting the input file, and
  `DEM.reproject_dem` overwrote it with the reprojected raster while it
  was still reading from it. Both now keep the result in memory; the
  elevations pysewer works with are unchanged.
- `add_private_sewer: False` no longer gives an empty network. Buildings
  were not linked to the road at all, so none could be routed, and the
  design step then removed every building from the network
  (`get_sewer_info` reported 0 buildings). Buildings are now always
  linked; with `False` the house connections are routed but not
  designed: they get `pressurized=None` and are left out of the sewer
  lengths, plots and private pumps. `reverse_bfs` no longer removes
  nodes from the graph it is given. The default (`True`) is unaffected.
- The link from a building to its cluster center is flagged
  `private_sewer=True` like every other house connection.
- `connect_buildings` uses the nearest road edges it looks up in
  advance. A list was indexed with a table row, which always failed and
  fell back to a fresh search per building.
- Pipes keep the attributes of the roads they follow, and house
  connections keep `private_sewer`. `simplify_graph` collected the
  attributes of the pieces it merged and then dropped them, and
  splitting a road edge for a house connection dropped them from both
  halves, so most pipes had none. Where merged pieces differ, the value
  is a list in the order the pieces were met. `simplify_graph` no longer
  adds a `length` attribute (`distance` is the pipe length).
- GeoPackage and Shapefile exports write each column with the type of
  its values and missing values as NULL. A column with gaps was written
  as text: `private_sewer` came out as the strings `"1"` and `"nan"`
  (both of which read back as true), and list columns with gaps as
  Python repr. Lists are now always JSON. Parquet export writes columns
  that mix lists and single values as text.

## [0.3.1] - 2026-10-25

Bug-fix release: buildings are no longer left unconnected without a
message.

### Fixed

- `clustering: "centers"` no longer strands buildings. A cluster center
  whose pre-computed closest road edge had already been split by an
  earlier center failed to connect, linked to itself (self-loop) and,
  with the buildings attached to it, formed an island without a road
  link. `rsph_tree` then kept only the largest component and dropped
  those buildings without a message (13 of 800 on the example data).
  `add_node` now looks up a stale closest edge again and never treats a
  node as its own nearest cluster center.
- `rsph_tree` never drops terminals silently: buildings without a path
  to a sink are listed in `graph["unrouted_terminals"]` with a warning,
  and `strict=True` raises `UnroutedTerminalsError` (a `ValueError`).
  It keeps every component that contains a sink instead of the largest
  component, and `find_rsph_path` keeps terminals and distances aligned
  when a terminal is skipped (previously the wrong terminal was chosen,
  and with sinks in separate components nothing was routed).
- `rsph_tree_fast` accepts a list of sinks as documented (it routed no
  building at all for a list) and only treats a missing path as
  unrouted; unrouted terminals are reported as in `rsph_tree`.

### Added

- `get_sewer_info` reports `Connected Buildings` and
  `Unconnected Buildings` next to `Total Buildings`.

### Changed

- Release workflow: a version tag now also creates the GitHub release
  (notes from this CHANGELOG, wheel and sdist attached) after the PyPI
  upload succeeds.

## [0.3.0] - 2026-10-21

Follow-ups from the Elan integration meeting (2026-06-08) and the Elan
bug report (2026-08-06).

### Added

- Benchmark suite (`benchmarks/`): declarative scenario YAMLs, a CLI
  runner writing JSON + markdown summaries to `work/benchmarks/results`,
  and a beginner walkthrough notebook. `small_*` scenarios run on the
  repository test data; `elan_*` scenarios use the (uncommitted) French
  dataset.
- Config value validation at load time: negative
  `tmin`/`tmax`/`inflow_trench_depth`/`min_trench_depth`/`min_cover`/
  `min_pipe_length` are rejected, and `tmax > tmin`,
  `velocity_max > velocity_min` are enforced.

- Configurable rounding of exported float attributes
  (`export.round_decimals`, default 3 decimals, `peak_flow` 6, `slope` 5);
  also applies to serialized profile tuples. Requested by the Elan team to
  avoid 7+ decimal places in GPKG outputs.
- `plot` optional dependency extra: matplotlib is no longer a required
  dependency; `pysewer.plotting` is imported lazily so `import pysewer`
  works without matplotlib installed (a "light" install for embedding,
  e.g. the Elan QGIS plugin).

### Changed

- `write_gdf_to_gpkg` / `write_gdf_to_shp` no longer mutate the caller's
  GeoDataFrame (JSON conversion and rounding happen on a copy).
- `needs_pump` is no longer present on the designed network's edges (and
  therefore no longer exported): it is a routing-internal terrain flag
  (pump-penalty input) that was repeatedly misread as the pump indicator.
  On the design, `pressurized` plus the `pumping_station`/
  `lifting_station` node flags are authoritative. The flag remains on the
  connection graph.

### Added (Butler conformity, P1)

- Variable peak factor: `optimization.peak_factor_method` supports
  `babbitt` (5/P^0.2), `harman` (1+14/(4+√P)) and `gifft` (5/P^(1/6)) in
  addition to the legacy `constant`; the factor is evaluated per node from
  the cumulative upstream population, capped at `peak_factor_max`
  (BS EN 752 multiple: 6) and stored as a `peak_factor` node attribute.
- Infiltration allowance: `optimization.infiltration_fraction` (Butler
  Eq. 9.1; conventional 0.1) — added to the peak unfactored:
  `Q_peak = PF·PG + I`. Default 0 keeps previous behavior.
- Self-cleansing at intermittent heads: below
  `small_sewer_flow_threshold` (default 1 L/s — Butler's small-sewer
  regime) the physically meaningless steady `velocity_min` flag is no
  longer recorded; the BS EN 752 deemed-to-satisfy minimum gradient is
  checked instead (`dts_min_gradient`, default 1:150; violation
  `gradient_below_dts`).

### Changed (design realism — self-cleansing minimum slope)

- Minimum laying gradient is now **diameter-dependent** by default
  (`optimization.min_slope_model: "self_cleansing"`). The uniform
  `min_slope` (1%) was applied to every diameter, which over-buries trunks
  on flat terrain until burial reaches `tmax` and forces a lifting station
  roughly every `tmax/min_slope` of flow path — the source of implausibly
  high lift counts on flat networks. Larger pipes self-cleanse at much
  flatter grades, so `min_self_cleansing_slope(D)` inverts Manning at full
  bore (`S = (velocity_min·n / (D/4)**(2/3))**2`, floored at
  `min_slope_abs`, default 1:2000). Values match the Butler & Davies /
  BS EN 752 deemed-to-satisfy gradients within ~10% (DN200 1:222, DN300
  1:382, DN500 1:755). On the Wasweta II benchmark this cuts lifting
  stations 124 → 96 and pumping stations 12 → 9 with routing/topology
  unchanged. Set `min_slope_model: "uniform"` to restore the legacy
  single-gradient behaviour.
- Under the self-cleansing model the partial-flow `velocity_min` acceptance
  flag is not recorded: every pipe is laid at its diameter's self-cleansing
  gradient where terrain permits, so the gradient itself is the
  deemed-to-satisfy criterion (Butler / BS EN 752). The steady velocity at
  foul design flow is always below 0.7 m/s in a minimally graded sewer, so it
  is not a meaningful additional acceptance test (this is exactly why the
  standard specifies minimum *gradients*, not a design-flow velocity).
  `velocity_max` still applies. The legacy `uniform` model keeps its
  `velocity_min` / small-sewer `gradient_below_dts` reporting.
- Default `tmax` raised 6 m → 8 m (the historical Pysewer-1 value). A gravity
  pipe is buried down to `tmax` before a lifting station is forced, so a
  deeper limit converts many shallow lifts into a modest deep-trench tail —
  the median trench stays ~0.4 m; only the deep p95 grows (~4.5 m → ~5.8 m).
  On Wasweta II (self-cleansing model, routing rebuilt at each `tmax`) this
  takes lifting stations 96 → 70 and pumping stations 9 → 5. Combined with the
  self-cleansing slope, total stations fall from 136 (uniform, `tmax` 6:
  12 pumps / 124 lifts) to 75 (5 / 70), a 45% reduction. `tmax` remains a
  per-project knob — 10 m cuts stations further where deeper excavation
  (shoring / groundwater) is acceptable.

### Fixed

- Pipe geometries no longer contain float-noise duplicate vertices or
  near-zero-length segments when a connection point lands on an existing road
  vertex (#4). New helpers `dedupe_coords` / `points_close` (tolerance
  `COORD_TOL` = 1e-6 CRS units) are applied where pipe LineStrings are built.

- Buildings and cluster centers now connect to the road edge that is truly
  nearest (point-to-segment distance), with ties broken by edge endpoint
  coordinates. The previous nearest-*vertex* search (`ckdnearest`, a KD-tree
  over edge vertices) stored every shared junction once per edge, and which
  copy it returned on an exact tie depended on the C++ standard library: the
  same inputs and library versions gave different networks on macOS-arm64
  (95 edges) and Linux-x86_64 (101 edges) for the example dataset. Both now
  give the same network (106 edges, 3 pumping + 1 lifting station, 2017 m;
  previously 2060 m / 2066 m). It also no longer attaches a point to a short
  edge whose vertex happens to be near while a long edge passes closer.
  New helper `closest_edges`; `ckdnearest` is kept but no longer used for
  edge selection. Networks generated by earlier versions will differ.

- Capacity criterion and `d_over_D` now use the true proportional flow
  depth (Butler / BS EN 752). Previously the exported `d_over_D` was the
  flow ratio `Q/Q_full` and the sizing check `Q/Q_full <= max_depth_ratio`
  effectively enforced d/D ≈ 0.65 instead of the intended 0.75 (for
  circular pipes, d/D = 0.75 corresponds to Q/Q_full ≈ 0.912). Sizing now
  selects the smallest diameter conveying the design flow at
  d/D ≤ `max_depth_ratio` (exact wetted-angle capacity), and `d_over_D`
  reports the normal-flow proportional depth. Realistic designs are
  unchanged (capacity rarely binds); near-capacity pipes may now
  legitimately stay one size smaller.
- Default `roughness` corrected from `0.0015` to `0.013` in
  `settings.yaml`. `0.0015` is a Colebrook-White absolute roughness height
  (1.5 mm) that was being used as Manning's *n* (which should be ~0.013),
  understating friction ~8× — this inflated pipe capacity and produced
  unphysical design velocities (up to ~9 m/s). It did **not** affect chosen
  diameters (flows on typical small catchments run the pipes far below
  capacity regardless), but it made the reported `velocity` and velocity
  `hydraulic_violations` unreliable. Config validation now rejects a
  `roughness` outside the plausible Manning's-n range [0.008, 0.1] to catch
  the k_s/n confusion; the Manning docstrings clarify the expected quantity.
- User-defined config values were partially ignored: `needs_pump()` used
  falsy `or` fallbacks, so a custom `tmin` never applied to head edges
  (`inflow_trench_depth=0` was swallowed before the documented "0 → tmin"
  branch) and explicit zero `min_slope`/`tmax`/`tmin` arguments were
  replaced by defaults.
- `ModelDomain` froze `pump_penalty` at construction; config overrides set
  afterwards (e.g. `set_custom_config` after creating the model domain)
  had no effect on routing weights. `pump_penalty` is now resolved lazily
  from the current config unless explicitly set.

## [0.2.0] - 2026-07-24

Repository migrated from `git.ufz.de/despot/pysewer` to
[codebase.helmholtz.cloud/wasp/pysewer](https://codebase.helmholtz.cloud/wasp/pysewer)
with full history.

### Added

- External contributions from the ELAN project
  (Jacky Volpes, [Djedouas/pysewer](https://github.com/Djedouas/pysewer),
  branch `elan-sprint-18`):
  - Support for an inhabitants number given as a buildings attribute
    (`optimization.inhabitants_dwelling_attribute_name`) in peak flow
    estimation.
  - Multi-layer GeoPackage export: `write_gdf_to_gpkg` accepts a layer name
    and an explicit CRS.
  - Fiona schema mapping for list and bool column dtypes.
  - `total_static_head` attribute on pumping and lifting stations.
  - `sink_coords` attribute on all routed nodes and edges, identifying the
    sink each element drains to.
- Hydraulic constraint checking during network generation and diameter
  selection: minimum cover, minimum pipe length, maximum slope, velocity
  bounds (`velocity_min`/`velocity_max`) and maximum depth ratio, recorded
  per edge as `constraint_violations` / `hydraulic_violations`.
- Centralized runtime configuration (`pysewer.config`) with
  `get_config`/`set_config` and YAML-based settings, replacing scattered
  defaults.
- Tests for the ELAN-contributed features, hydraulic constraints, pump
  penalty routing, and configuration management (41 tests).
- `CITATION.cff` referencing the JOSS article
  ([10.21105/joss.06430](https://doi.org/10.21105/joss.06430)) and this
  changelog.

### Changed

- Packaging modernized: `setup.py` and the conda recipe (`bld.bat`,
  `build.sh`) replaced by `pyproject.toml`; environment management moved to
  the two-layer mamba (`environment.yml`, native geospatial stack) +
  uv (`uv pip install -e '.[dev]'`, pure-Python layer) workflow with
  `conda-lock` for reproducibility (managed via `hpc-env`).
- Python baseline raised to 3.11 in the conda layer (package still declares
  `requires-python >= 3.10`); geospatial stack unpinned so conda-forge
  co-resolves GDAL/PROJ/GEOS (previously geopandas 0.9 / shapely 1.x era).
- Pump requirement logic reworked: slope calculated correctly along the
  DEM profile and `needs_pump` assigned consistently; pump penalty
  demonstrably influences shortest-path routing.

### Fixed

- Trench depth profile and mean trench depth for pressurized edges
  (ELAN contribution).
- `Roads` and `Buildings` accept `pathlib.Path` inputs, not only `str`.
- `min_cover` default (1.5 m) contradicted `tmin`/`inflow_trench_depth`
  (0.25 m), flagging every gravity edge with a cover violation and forcing
  pumps network-wide. Cover violations are still recorded but no longer
  force `needs_pump`; the default is aligned with `tmin`.
- Built Sphinx HTML removed from version control (`docs/build/`).

## [0.1.20] - 2024-12

Last release of the JOSS-reviewed line
([Zenodo 10.5281/zenodo.14355668](https://doi.org/10.5281/zenodo.14355668)):
automated routing and optimization of sewer networks with RSPH and
RSPH-fast solvers, DEM-based trench and pump placement, dry-weather-flow
based dimensioning, plotting and GPKG/SHP/Parquet export.
