.. SPDX-FileCopyrightText: 2025 Helmholtz Centre for Environmental Research (UFZ)
.. SPDX-License-Identifier: GPL-3.0-only

Trench depth, cover and stations
================================

This page explains how pysewer sets the depth of each pipe, how the cover
rule works, and why the design step places drops and lifting stations. The
settings are in the ``optimization`` section of the configuration.

Terms
-----

.. list-table::
   :header-rows: 1
   :widths: 20 80

   * - Term
     - Meaning
   * - ground
     - The elevation of the terrain, from the DEM.
   * - invert
     - The elevation of the inside bottom of the pipe.
   * - crown
     - The elevation of the inside top of the pipe: invert + diameter.
   * - depth
     - Ground minus invert. All depth settings use this depth.
   * - cover
     - Ground minus crown: depth minus diameter.
   * - drop
     - A step at a manhole: an incoming gravity pipe ends higher than the
       outgoing gravity pipe.
   * - lifting station
     - A station that lifts the flow up to a new gravity pipe.
   * - pumping station
     - A station with a pressure main downstream. pysewer places one where
       the terrain does not let a pipe drain by gravity.

The settings
------------

.. list-table::
   :header-rows: 1
   :widths: 25 12 63

   * - Setting
     - Default
     - Meaning
   * - ``tmin``
     - 0.25 m
     - The minimum depth of any pipe, for any diameter.
   * - ``min_cover``
     - 0.5 m
     - The minimum cover over the crown of a pipe. See `The cover rule`_.
   * - ``tmax``
     - 6.0 m
     - The maximum depth of a gravity pipe. Where a pipe would be deeper, the
       design step places a lifting station.
   * - ``inflow_trench_depth``, ``min_trench_depth``
     - 0.25 m
     - The start depth of a pipe at a head node or after a station. The
       design step uses the larger of this value and the minimum depth of
       the cover rule.
   * - ``design_method``
     - ``"gravity_first"``
     - Where the design step places lifting stations. See
       `Depth-aware placement of lifting stations`_.
   * - ``excavation_weight``, ``station_cost``
     - 0.1, 200 m
     - The cost model of ``"depth_aware"``. ``"gravity_first"`` uses only
       ``excavation_weight``.
   * - ``pressurized_diameter``
     - 0.3 m
     - The diameter of the pressure mains. The cover rule uses it for the
       depth of the pressure mains.

The cover rule
--------------

The ground must be at least ``min_cover`` above the crown of each pipe. The
crown is one diameter above the invert. Thus each pipe lies at least at this
depth (:func:`pysewer.optimization.min_invert_depth`)::

    minimum depth = max(tmin, min_cover + diameter)

``tmin`` is a lower limit for small pipes. For most pipes, the cover governs.

.. list-table:: Minimum depth (m) with ``tmin`` = 0.25 m
   :header-rows: 1

   * - Diameter
     - DN200
     - DN300
     - DN400
     - DN500
     - DN600
     - DN800
     - DN1000
   * - ``min_cover`` = 0.25 m
     - 0.45
     - 0.55
     - 0.65
     - 0.75
     - 0.85
     - 1.05
     - 1.25
   * - ``min_cover`` = 0.5 m (default)
     - 0.70
     - 0.80
     - 0.90
     - 1.00
     - 1.10
     - 1.30
     - 1.50
   * - ``min_cover`` = 1.0 m
     - 1.20
     - 1.30
     - 1.40
     - 1.50
     - 1.60
     - 1.80
     - 2.00

Notes:

- The rule applies along the full pipe, not only at the ends.
- A pressure main lies at the minimum depth of ``pressurized_diameter`` at
  both ends.
- The rule does not include the pipe wall or the bedding. To include them,
  add their thickness to ``min_cover``.
- The default of 0.5 m is a general value. Set ``min_cover`` from the local
  standard, for example for frost depth and traffic load. A larger value gives
  deeper pipes and more lifting stations.
- ``tmax`` must be larger than the minimum depth of the smallest pipe. The
  configuration check rejects other values.

How the design step lays a pipe
-------------------------------

The design step (:func:`pysewer.calculate_hydraulic_parameters`) works from
the head nodes to the sink. For each pipe:

1. Estimate the diameter from the peak flow and the slope of the terrain.
   The diameter is never smaller than the largest inflow diameter.
2. Get the minimum slope of that diameter (self-cleansing model) and its
   minimum depth (cover rule).
3. Try to lay the pipe by gravity from its minimum depth. If the pipe would
   be deeper than ``tmax`` even from its minimum depth, place a **pumping
   station** and a pressure main.
4. Else, try to lay the pipe from the depth of its deepest inflow. If the
   pipe would be deeper than ``tmax``, place a **lifting station**. The new
   pipe starts at its minimum depth.
5. Else, lay the pipe by **gravity** from the depth of its deepest inflow.
6. Select the diameter for the laid slope. If it is larger than the
   estimate, lay the pipe again for the larger diameter, so that the cover
   rule holds.

Along the pipe, the invert falls at the minimum slope. Where the ground falls
faster, the invert follows the ground at the minimum depth.

Why pipes get deeper and drops form
-----------------------------------

Two rules of the design step make the network deeper downstream:

1. **The deepest inflow sets the start depth.** A pipe starts at the depth
   of its deepest inflow. One deep branch makes every pipe below it deep.
   Each shallower inflow then drops into the manhole.
2. **On flat or rising ground, the pipe only gets deeper.** The invert falls
   at the minimum slope. A lifting station comes only at ``tmax``.

With ``design_method: "greedy"``, the design step does not compare the cost
of a deeper trench with the cost of a station. Up to ``tmax``, depth has no
cost. The default ``"gravity_first"`` places the same number of stations
where they save the most depth (see `Gravity first`_).
``"depth_aware"`` weighs depth against stations (see `Depth-aware placement
of lifting stations`_).

Use these tools to measure the result:

- :func:`pysewer.metrics.depth_bands`: the gravity length in each depth band.
- :func:`pysewer.metrics.drop_structures`: each drop, with its height.
- :func:`pysewer.metrics.network_metrics`: the summary, for example
  ``gravity_length_deeper_3m_m`` and ``n_drops_public``.
- The HTML report shows the gravity length deeper than 3 m and the drops in
  the public sewer.

Choosing ``tmax``
-----------------

``tmax`` trades lifting stations against trench depth:

- A **smaller** ``tmax`` gives more lifting stations and shallower trenches.
- A **larger** ``tmax`` gives fewer stations, deeper trenches and higher
  drops.

The default is 6 m. Before December 2026 it was 8 m. With 8 m, the deepest
pipe of each benchmark case was at 7.8 to 8.0 m; 4 to 15 % of the gravity
length was deeper than 5 m; and many drops in the public sewer were higher
than 2 m. Use ``benchmarks/scripts/depth_baseline.py`` to compare settings
on your own cases.

Depth-aware placement of lifting stations
-----------------------------------------

With ``design_method: "depth_aware"``, the design step weighs the excavation
against the cost of a station, over the whole network.

**The cost model.** All costs are in metres of shallow gravity pipe, the unit
of ``station_cost``:

- One metre of gravity pipe at depth *d* costs ``1 + excavation_weight * d**2``.
  The square stands for a trench that gets deeper and wider, and needs
  shoring.
- A pumping station or a lifting station costs ``station_cost`` (default
  200 m). A pump at a building (a private pump) is not a station cost.

.. list-table:: Cost of 1 m of pipe, with ``excavation_weight`` = 0.1 (default)
   :header-rows: 1

   * - Depth
     - 1 m
     - 2 m
     - 3 m
     - 4 m
     - 5 m
     - 6 m
   * - Cost (m of shallow pipe)
     - 1.1
     - 1.4
     - 1.9
     - 2.6
     - 3.5
     - 4.6

Example: 100 m of pipe at 5 m depth costs about 250 m more than the same pipe
near the surface. That is more than one station (200 m). Thus a lifting
station pays for itself when it saves about 100 m of trench at 5 m.

The two values are relative weights, not prices. To use local prices, set
``station_cost`` to the cost of a station divided by the cost of 1 m of
shallow sewer, and choose ``excavation_weight`` so that the table above
matches the local cost of deep trenches.

**The method.** After routing, the network is a tree. A pipe starts at the
depth of its deepest inflow, or at its minimum depth after a station. Thus the
only free decision is where to put a lifting station.
:func:`pysewer.depth_design.plan_lifting_stations` makes this decision with
dynamic programming, from the head nodes to the sink:

1. For each node, keep the lowest cost of everything upstream, for each depth
   at which the pipes arrive (a grid of 0.05 m).
2. For each pipe, compare two choices: lay it by gravity from each arrival
   depth, or put a lifting station at its start.
3. At the sink, take the cheapest result and trace the choices back.

The plan uses estimated diameters. The design step selects the final
diameters from the laid slopes, and on some pipes they differ (on Arima, 150
of 1,325 pipes). Thus :func:`pysewer.depth_design.design_with_plan` lays the
network more than once and keeps the best design:

1. Lay the network with the plan.
2. Plan again with the final diameters of step 1. Lay the network with the
   new plan.
3. With ``"gravity_first"``: lay the greedy network too.

Each design still gets a station wherever a pipe would be deeper than
``tmax``. The design step takes about three times as long as with
``"greedy"``. The plan and the selected design (``candidate``) are in
``G.graph["depth_aware"]``.

:func:`pysewer.depth_design.design_cost` gives the total cost of any
designed network with the same model. Use it to compare a greedy and a
depth-aware design.

**Settings.**

- ``excavation_weight`` 0 places only the stations that ``tmax`` needs.
- A large ``station_cost`` moves the result towards ``"gravity_first"``.
- ``route_and_design`` works with all methods.

Gravity first
-------------

A gravity-prioritised network has these two properties, in this order:

1. It has the fewest public stations (pumping and lifting) that the rules
   allow: the cover rule, the minimum slope and ``tmax``.
2. Among the networks with that number of stations, it has the least
   excavation (the cost model above).

``design_method: "gravity_first"`` gives this network for the routed tree.
It is the depth-aware plan with a station cost larger than the excavation of
the whole network (:func:`pysewer.depth_design.gravity_first_station_cost`).
Thus one station less is always better than any saving in excavation.
``station_cost`` has no effect.

.. figure:: ../figures/tradeoff_depth_bands.png
   :width: 70%
   :alt: Gravity length in each depth band for greedy and gravity first.

   Gravity length in each depth band. Both designs have 42 stations; gravity
   first has 0.5 km deeper than 5 m, greedy 1.3 km. Example case (``notebooks/example_data``), made by the tutorial notebook.

The difference to ``"greedy"``: greedy places a lifting station at the last
pipe before ``tmax``. It does not search for the place where the station
saves the most depth, and it does not prove that its count is the smallest.
``"gravity_first"`` does both for the diameters of the plan, and it keeps
the greedy design when that is better. Thus it never has more stations than
``"greedy"``, and with the same number it never has more excavation.

The trade-off curve
-------------------

One design method with one ``station_cost`` gives one network. The trade-off
curve shows the alternatives for the same routed network: how much trench
depth each additional station saves.
To choose a point of the curve, see :doc:`design_guide`.

:func:`pysewer.tradeoff.design_tradeoff` designs the network once for each
point:

1. ``greedy``: the reference.
2. ``gravity first``: the fewest stations.
3. ``depth_aware`` with the station costs 2000, 1000, 500, 300, 200, 100 and
   50 m: from few to many stations.

For each point, the table gives the stations, the excavation cost (without
the stations), the gravity length deeper than 3 m and 5 m, the maximum depth
and the public drops of 2 m or more.

- **The curve** connects the points that no other point beats on both the
  number of stations and the excavation. Greedy is a reference and is not on
  the curve.
- **The knee** is the point after which one more station saves little
  excavation. pysewer scales both axes to 0..1 between the two ends of the
  curve, and takes the point farthest below the straight line between them.

The tutorial notebook `design_tradeoff.ipynb <https://github.com/ddspot/pysewer/blob/main/notebooks/design_tradeoff.ipynb>`_ shows the curve
step by step, and :doc:`design_guide` explains how to choose a point.

Use it from the command line or from Python:

.. code-block:: bash

    pysewer run --dem dem.tif --roads roads.shp --buildings buildings.shp \
        --out net.gpkg --report net.html --tradeoff

.. code-block:: python

    from pysewer.tradeoff import design_tradeoff

    result = design_tradeoff(G, sinks)  # G: routed, after estimate_peakflow
    print(result.curve)
    print(result.knee)

Example: Arima (47 km of gravity sewer, RSPH routing, default settings).

.. list-table::
   :header-rows: 1

   * - Point
     - Stations
     - Deeper than 3 m
     - Deeper than 5 m
     - Public drops ≥ 2 m
   * - greedy (reference)
     - 42
     - 12.4 km
     - 1.6 km
     - 33
   * - gravity first
     - 42
     - 11.4 km
     - 1.1 km
     - 23
   * - station cost 500
     - 51
     - 7.7 km
     - 0.7 km
     - 19
   * - station cost 300
     - 59
     - 5.8 km
     - 0.3 km
     - 11
   * - station cost 200 (knee)
     - 69
     - 4.3 km
     - 0.2 km
     - 8
   * - station cost 50
     - 109
     - 2.2 km
     - 0.1 km
     - 1

The first 27 stations after gravity first remove 7.1 km of trench deeper than
3 m. The next 40 stations remove 2.1 km more.

Notes:

- The routing stays the same for all points. The curve uses the routed
  network of the run (``route_and_design`` with the settings of the run).
- The excavation cost depends on ``excavation_weight``. The gravity length
  deeper than 3 m and 5 m does not.
- Each point is one design. With the defaults, the curve takes about nine
  times as long as one design step.

Changes to earlier versions
---------------------------

Before the cover rule, ``tmin`` was the minimum depth of every pipe, and
``min_cover`` was only a check. A DN300 pipe at 0.25 m depth had its crown
0.05 m above the ground. On the test data, 71 of 111 pipes had less than
0.25 m cover. With the cover rule, every pipe has at least ``min_cover`` over
its crown. The default ``min_cover`` changed from 0.25 m to 0.5 m at the same
time. There is no setting for the old behaviour: with ``min_cover`` 0,
each pipe still lies at least one diameter deep, so its crown stays below the
ground. Set ``tmax`` to 8 to get the old maximum depth.
