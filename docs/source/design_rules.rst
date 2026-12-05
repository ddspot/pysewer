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

The design step does not compare the cost of a deeper trench with the cost of
a station. Up to ``tmax``, depth has no cost.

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
