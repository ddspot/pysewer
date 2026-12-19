.. SPDX-FileCopyrightText: 2025 Helmholtz Centre for Environmental Research (UFZ)
.. SPDX-License-Identifier: GPL-3.0-only

Routing: RSPH, exact trees and bounds
=====================================

pysewer first chooses *which* streets get a sewer (the routing), then
designs the pipes on that choice (depths, diameters, stations). This page
explains the routing step, how good the default router is, and the optional
tools that check it or replace it.

The short answer
----------------

1. Keep the default router, RSPH. It is fast, and on gently sloping terrain
   its routing is within about 1 % of the cheapest possible routing (see
   `How good is RSPH?`_). On terrain with steep hills and closed
   depressions, where some streets need a pump, it can be 10 to 50 % off
   the routing weight.
2. To *prove* how close it is on your network, run
   :func:`pysewer.steiner.routing_certificate`. It needs no extra package. It
   takes less time than routing the network.
3. If the certificate shows a gap above about 2 %, or the design has many
   stations, try the exact router (:func:`pysewer.steiner.steiner_tree`,
   with SteinerPy) inside the station loop of
   :func:`~pysewer.optimization.route_and_design`. On networks with many
   stations it can give fewer stations and a cheaper design. It is practical
   up to about 1000 buildings per sink.

What the routing problem is
---------------------------

The connection graph has an arc for each direction of each street segment
and each house connection. The ``weight`` of an arc is its length, times
``pump_penalty`` when the arc needs a pump (see :doc:`design_rules`). The
routing must connect every building to a sink along arcs that point
downstream, at the lowest total ``weight``.

This is the *directed Steiner tree problem* (also called the Steiner
arborescence problem). The street junctions that the network passes through
are the optional "Steiner nodes". The problem is NP-hard: no fast method is
known that always finds the optimum on large networks.

The routers
-----------

.. list-table::
   :header-rows: 1
   :widths: 22 40 38

   * - Router
     - What it does
     - When to use it
   * - :func:`~pysewer.routing.rsph_tree` (default)
     - Starts at the sinks and adds the building that is cheapest to connect
       to the network built so far, again and again (the shortest-path
       heuristic of Takahashi and Matsuyama, 1980).
     - Always. It is fast and needs no extra package.
   * - :func:`~pysewer.steiner.steiner_tree` (``mode="exact"``)
     - Solves the integer program of the problem with SteinerPy and HiGHS
       (directed cuts). It returns the optimum if it proves it within the
       time limit, else the best tree found, else the RSPH tree.
     - To check RSPH on a network, or to compare designs.
   * - :func:`~pysewer.steiner.near_optimal_trees`
     - Several different trees, each within a given cost of the optimum.
     - To see how much the design changes between almost equally cheap
       routings.
   * - :func:`~pysewer.steiner.prize_collecting_tree`
     - Connects a building only where the sewer costs less than a given
       alternative per building (for example on-site treatment).
     - Planning studies: central versus decentralised sanitation.

The proof: a lower bound
------------------------

:func:`~pysewer.steiner.routing_certificate` computes a **lower bound**: a
cost that no routing of the network can go below. With the cost of the RSPH
tree, it gives the largest saving that *any* other routing could give::

    from pysewer.steiner import routing_certificate

    tree = pysewer.rsph_tree(connection_graph, sinks)
    cert = routing_certificate(connection_graph, sinks, tree)
    print(f"No routing is more than {cert['gap']:.2%} cheaper than RSPH.")

``gap`` is the saving over the RSPH cost: ``(cost - bound) / cost``. The
excess of RSPH over the bound, ``(cost - bound) / bound``, is a little larger
(a gap of 20 % is an excess of 25 %).

The bound comes from Wong's dual ascent (1984), implemented in pysewer. On
all our test networks with a known optimum, it was at most 0.6 % below the
optimum, so the gap it reports is close to the true one. It takes about a
second for 1000 buildings and 3 to 70 s for 3000 buildings, less than RSPH
itself. With ``method="exact"``, the integer program gives the optimum itself
(it needs SteinerPy and more time).

.. note::

   SteinerPy has its own dual ascent. In SteinerPy 1.1 its bound is much
   weaker on networks with loops (30 to 40 % below the optimum on our
   street grids), because of the order in which it treats the buildings.
   pysewer therefore uses its own implementation for the certificate.

Using the exact router
----------------------

Install the extra::

    pip install "pysewer[steiner]"

Route once::

    from pysewer.steiner import steiner_tree

    tree = steiner_tree(connection_graph, sinks, time_limit=120)
    print(tree.graph["router"])  # status, objective, lower_bound, gap, runtime_s

or inside the station loop of :func:`~pysewer.optimization.route_and_design`::

    from pysewer.steiner import make_steiner_router

    designed = pysewer.route_and_design(
        connection_graph, sinks, router=make_steiner_router(time_limit=120)
    )

``graph["router"]["status"]`` tells you what you got:

* ``"optimal"``: the solver proved optimality, within its relative tolerance
  (HiGHS: 1e-4 by default; set ``mip_rel_gap=0`` for a full proof);
* ``"feasible"``: the time limit stopped the solver with a tree, but without
  a proof; ``gap`` is None;
* ``"fallback"``: the solver found no tree in time; the tree is the RSPH
  tree. Each fallback is logged as a warning, and
  ``graph["station_aware"]["router_fallbacks"]`` counts them in the station
  loop. A station loop that falls back in every iteration is just RSPH;
  raise ``time_limit``.

Several sinks are supported. The router never routes one catchment through
another sink.

Limits
------

* **The routing weight is not the design cost.** The weight is length (with
  a pump penalty). The design step then adds depth, diameters and stations,
  and the depth of a pipe depends on the whole path upstream. Two routings
  that differ by less than 0.5 % in weight can differ by several stations
  and by 5 to 15 % in design cost. :func:`route_and_design` adds the station
  cost to the routing in a loop; it is the main tool to reduce stations,
  with either router.
* **Time and memory.** The exact router proved the optimum on all our test
  networks of up to 1000 buildings (typically 20 to 60 s). At 3000
  buildings it found no tree within 300 s on most networks, and used 4 to
  5 GB of memory; it then falls back to RSPH. In the station loop the time
  limit applies to every iteration (up to 8).
* **Pump penalty.** On pump arcs the weight is the length times
  ``pump_penalty`` (1000 by default). Gaps in percent of the weight are then
  mostly gaps in pumped length, not in pipe length.
* **Node order.** In our tests, reordering the nodes never changed the RSPH
  tree: exact ties of the weight are rare.
* SteinerPy's graph reductions, local search and few-terminal dynamic
  program work on undirected problems only. pysewer's routing problem is
  directed (pump penalties and depths depend on the direction), so they are
  not used.

How good is RSPH?
-----------------

We compared RSPH with the exact optimum on synthetic towns
(``benchmarks/scripts/synthetic_cases.py``: three street patterns, four
terrains, 100 to 3000 buildings, several seeds) and on the public test cases
``small_test`` and ``example_case``. The scripts and the instructions are in
``benchmarks/README.md`` (section "Routing study"). The routing weight is
the default one (``pump_penalty`` 1000); the design uses the default
settings (``gravity_first``, ``tmax`` 6 m, ``station_cost`` 200 m).

**Routing weight.** RSPH above the proven optimum, median (max) over the
street patterns and seeds, at 300 and 1000 buildings:

.. list-table::
   :header-rows: 1
   :widths: 40 30 30

   * - Terrain
     - 300 buildings
     - 1000 buildings
   * - flat (a few decimetres of relief)
     - 0.3 to 0.6 % (0.9 %)
     - 0.4 to 0.7 % (0.8 %)
   * - uniform slope of 0.5 %
     - 0.3 to 0.7 % (1.1 %)
     - 0.3 to 0.6 % (0.9 %)
   * - gentle hills and hollows (2 to 5 m)
     - 0.2 to 0.9 % (1.4 %)
     - 0.2 to 0.4 % (0.6 %)
   * - steep hills and pockets (10 to 25 m; a stress test)
     - 0.1 to 15 % (33 %)
     - 10 to 24 % (56 %)

On ``small_test`` and ``example_case`` RSPH is optimal within the solver
tolerance (0.01 %).

Where RSPH is far off, it routes through more pumped streets than needed:
it picks the way out of a depression for the first building there and never
reconsiders it. The pipe length stays close to the optimum (within 2 %,
at most 4 %).

**Design.** We designed both routings with :func:`route_and_design`. We
count a difference as material when the exact router gives at least
max(2, 10 %) fewer stations **and** at most 97 % of the design cost, outside
the spread of runs with ±0.5 to 2 % noise on the weights:

.. list-table::
   :header-rows: 1
   :widths: 40 20 20 20

   * - Terrain (300 buildings, 3 seeds x 3 street patterns)
     - material win
     - no material difference
     - fewer than 2 stations
   * - flat
     - 0
     - 6
     - 3
   * - uniform slope
     - 1
     - 2
     - 6
   * - gentle hills and hollows
     - 1
     - 5
     - 3
   * - steep hills and pockets
     - 6
     - 3
     - 0

The exact router never gave a material loss. On ``example_case`` it gives 36
instead of 37 stations (design cost −1 %), not a material difference.

In short: the exact router matters where the design needs many stations,
and much less where gravity drains the network. A routing that is cheaper
by less than 1 % in weight says little about the design; compare designs,
not routing weights.

Roadmap
-------

.. list-table::
   :header-rows: 1
   :widths: 10 50 40

   * - Step
     - Content
     - Status
   * - R1
     - Router parameter, exact router, certificate, near-optimal trees,
       prize-collecting tree (optional extra ``[steiner]``).
     - This release.
   * - R1b
     - The certificate in the output of ``pipeline.generate`` (seconds).
     - Next.
   * - R2
     - Router choice in ``pipeline.generate`` and the CLI (opt-in).
     - When the exact router runs without fallback on large real networks
       (warm start from RSPH, reductions) and wins on several of them.
   * - R3
     - The same routers in pysewer-storm (stormwater and combined sewers).
     - After R2.
   * - R4
     - A routing weight that includes trench depth and stations.
     - Research. A simple depth penalty on the arcs gave mixed results.
   * - R5
     - A planning mode for central versus decentralised sanitation.
     - Research; needs real costs of on-site treatment.
