.. SPDX-FileCopyrightText: 2025 Helmholtz Centre for Environmental Research (UFZ)
.. SPDX-License-Identifier: GPL-3.0-only

Choosing a design: stations or depth
====================================

A sewer network on flat or rising ground needs either deep trenches or
stations. This page helps you choose between them. It uses the trade-off
curve of :doc:`design_rules` (section "The trade-off curve").

pysewer does not make this choice for you. The right choice depends on local
costs, on the ground, and on the capacity of the operator to run stations.

The tutorial notebook `design_tradeoff.ipynb <https://github.com/ddspot/pysewer/blob/main/notebooks/design_tradeoff.ipynb>`_ runs every step of
this page on the example case. The figures on this page come from it.

The short answer
----------------

1. Start with **gravity first** (the default). It has the fewest stations that the rules
   allow, and less depth than the greedy design.
2. Run the trade-off curve. Look at how much depth the next stations save.
3. Move towards the **knee** only when deep trenches are a real problem and
   the operator can run more stations.
4. If you have local prices, convert them into settings with
   :func:`pysewer.tradeoff.weights_from_prices`.

The rest of this page explains each step.

What each side costs
--------------------

.. list-table::
   :header-rows: 1
   :widths: 50 50

   * - A station costs
     - A deep trench costs
   * - Construction: the wet well, the pumps, the electrical supply and the
       control system.
     - Excavation that grows faster than the depth: the trench gets deeper
       and wider.
   * - Energy for each cubic metre of wastewater, for the full design life.
     - Shoring of the trench walls. Many countries require it from 1.25 m
       to 2 m depth.
   * - Maintenance and staff: pumps wear, wet wells collect grease and
       sediment.
     - Dewatering where the groundwater is high.
   * - Risk: a power cut or a pump failure can flood streets and houses. A
       station needs a standby pump, an alarm and an access road.
     - Traffic disruption and risk to the buildings next to the trench.
   * - A rising main downstream for a pumping station (a lifting station
       only lifts the flow).
     - Higher cost of repair: a deep pipe is expensive to reach later.

The cost of a station continues for the whole design life. The cost of a
trench is paid once. Thus the operation cost decides most choices.

Step 1. Start with gravity first
--------------------------------

Gravity first is the default ``design_method``. The design step places the
fewest public stations that the cover rule, the minimum slope and ``tmax``
allow. Among the designs with that number of stations, it takes the one with
the least excavation.

On the seven benchmark cases, gravity first has the same number of stations
as greedy, and 12 % less gravity length deeper than 3 m.

.. code-block:: bash

    pysewer run --dem dem.tif --roads roads.shp --buildings buildings.shp \
        --report net.html

Step 2. Run the trade-off curve
-------------------------------

Add ``--tradeoff``. The report then shows the section "Stations and trench
depth".

.. code-block:: bash

    pysewer run --dem dem.tif --roads roads.shp --buildings buildings.shp \
        --report net.html --tradeoff

Read the curve from left to right:

- **The left end** is gravity first: the fewest stations, the most depth.
- **The steep part** is where each station removes much deep trench.
- **The knee** is where the curve bends. After it, each station removes
  little deep trench.
- **The flat part** is where stations buy almost nothing.

.. figure:: ../figures/tradeoff_curve.png
   :width: 100%
   :alt: Trade-off curve: excavation cost and gravity length deeper than 3 m and 5 m against the number of stations, with the knee marked.

   The trade-off curve. Left: excavation cost. Right: gravity length deeper
   than 3 m and 5 m. Example case (``notebooks/example_data``), made by the tutorial notebook.

A second view shows the same bend: divide the deep trench that disappears
between two points of the curve by the stations that are added.

.. figure:: ../figures/tradeoff_gain_per_station.png
   :width: 70%
   :alt: Bar chart of the gravity length deeper than 3 m removed per added station, for each step of the curve.

   Deep trench removed for each added station. Before the knee, a station
   removes 80 to 170 m of pipe deeper than 3 m; after it, 45 m. Example case (``notebooks/example_data``), made by the tutorial notebook.

Look at the table too. The excavation cost depends on
``excavation_weight``, but the gravity length deeper than 3 m and 5 m does
not. Use these lengths to judge the depth.

Step 3. Choose a region of the curve
------------------------------------

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Region
     - Choose it when
   * - Gravity first
     - The power supply is unreliable. The operator is small, or has no
       staff or telemetry for stations. Energy is expensive. A station
       failure floods houses. The ground is soft and dry, so deep trenches
       are cheap. You have no local prices.
   * - Between gravity first and the knee
     - Some deep trenches are a problem (rock, groundwater, narrow streets),
       and the operator can run a few more stations.
   * - The knee
     - Deep trenches are expensive everywhere: rock near the surface, high
       groundwater, dense streets that need shoring, heavy traffic. The
       operator already runs stations and has the staff for more.
   * - Beyond the knee
     - Rarely. Each extra station saves little depth. If no trench may be
       deeper than a limit, set ``tmax`` to that limit instead.

``tmax`` is a hard limit, and the curve is a choice. If the local rules
forbid trenches deeper than 4 m, set ``tmax: 4``, and then run the curve
again.

The maps and the depth along the longest flow path compare gravity first
with the knee of the example case:

.. figure:: ../figures/tradeoff_maps.png
   :width: 100%
   :alt: Two maps of the example network coloured by pipe depth, with stations, for gravity first and for the knee.

   Pipe depth and stations: gravity first (left) and the knee (right).
   Example case (``notebooks/example_data``), made by the tutorial notebook.

.. figure:: ../figures/tradeoff_depth_along_path.png
   :width: 100%
   :alt: Depth of the pipe invert along the longest flow path, for gravity first (shaded) and the knee (line).

   Depth of the invert along the longest flow path. At the knee, lifting
   stations bring the deep sections back near the surface. Example case (``notebooks/example_data``), made by the tutorial notebook.

To use a point of the curve, set the method and the station cost of that
point:

.. code-block:: bash

    pysewer run ... --set optimization.design_method=depth_aware \
        --station-cost 200

What the benchmark cases show
-----------------------------

Gravity first and the knee (default settings, RSPH routing):

.. list-table::
   :header-rows: 1

   * - Case
     - Stations, gravity first
     - Stations, knee
     - Deeper than 3 m, gravity first
     - Deeper than 3 m, knee
   * - Arima
     - 42
     - 69 (+64 %)
     - 11.4 km
     - 4.3 km (−62 %)
   * - Chaguanas
     - 51
     - 102 (+100 %)
     - 24.0 km
     - 8.2 km (−66 %)
   * - Couva
     - 78
     - 143 (+83 %)
     - 35.5 km
     - 14.6 km (−59 %)
   * - Wasweta II
     - 126
     - 144 (+14 %)
     - 12.9 km
     - 9.3 km (−28 %)
   * - Example case
     - 42
     - 63 (+50 %)
     - 4.8 km
     - 2.4 km (−50 %)
   * - London
     - 14
     - 23 (+64 %)
     - 4.7 km
     - 2.7 km (−43 %)

On the flat cases (Chaguanas, Couva), the knee removes about two thirds of
the deep trench, but it doubles the stations. On Wasweta II, most stations
are already needed by ``tmax``, and the knee adds only 18 stations.

**The knee is a guide, not an optimum.** Run the curve with a dense sweep
of station costs and three values of ``excavation_weight`` (0.05, 0.1 and
0.2):

- The curves lie almost on top of each other. The weight changes which
  points the sweep finds, not the shape of the curve.
- On Arima, the bend is sharp: the knee is at 66 to 76 stations. The station
  cost at the knee changes with the weight (120 to 245).
- On the example case, the bend is gradual: the knee is at 60, 63 and 87
  stations.

Thus read the knee as a region of the curve, a number of stations and a
depth, not as one station cost.

.. figure:: ../figures/tradeoff_knee_weights.png
   :width: 70%
   :alt: Three trade-off curves for excavation_weight 0.05, 0.1 and 0.2, nearly on top of each other, with their knees marked.

   The trade-off curve for three values of ``excavation_weight``. The
   circles are the knees. Example case (``notebooks/example_data``), made by the tutorial notebook.

Step 4. Use local prices
------------------------

The cost model counts all costs in metres of sewer at the surface:

- one metre of gravity pipe at depth *d* costs ``1 + excavation_weight * d**2``;
- one station costs ``station_cost``.

The routing fixes the length of the pipes. Thus only the ratio
``station_cost / excavation_weight`` changes the design. Two settings with
the same ratio give the same stations.

To convert prices:

1. Find the cost of one station: construction, plus the operation over the
   design life (:func:`pysewer.tradeoff.lifetime_cost`).
2. Find the price of one metre of sewer, laid, at about 1 m depth.
3. Find the price of one metre of the same sewer at about 5 m depth,
   with shoring and dewatering where they apply.
4. Call :func:`pysewer.tradeoff.weights_from_prices`.
5. Put the result in the ``optimization`` section, with
   ``design_method: "depth_aware"``.

Example. These numbers show the method only. They are not prices.

.. code-block:: python

    from pysewer.tradeoff import lifetime_cost, weights_from_prices

    # construction 120 000, operation 5 000 each year, 30 years at 3 %
    station = lifetime_cost(120_000, annual=5_000, years=30, rate=0.03)  # 218 002
    weights_from_prices(station, pipe_price_shallow=400, pipe_price_deep=1400)
    # {'station_cost': 608.4, 'excavation_weight': 0.116}

On Arima, these settings give 51 stations and 7.7 km of gravity pipe deeper
than 3 m: between gravity first and the knee.

The model has one curve, ``1 + w * d**2``. It fits two prices exactly. If
the price rises in steps (for example where shoring becomes compulsory),
fit the model at the depths that most of your pipes have.

Limits
------

- The routing stays the same for all points. A different design method can
  change the best routing; ``route_and_design`` uses the method of the
  configuration.
- A lifting station and a pumping station have the same ``station_cost``.
  The pumping stations are forced by the terrain, so this changes little.
- Private pumps at buildings are not part of the station count. Buildings
  below the street can still drag the public sewer down.
- The excavation cost is a model. Check the chosen design in the report:
  the depth bands, the drops, and the longitudinal profile.
