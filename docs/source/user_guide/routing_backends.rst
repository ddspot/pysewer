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

1. Keep the default router, RSPH. On every network that we tested, it was
   close to the cheapest possible routing (see `How good is RSPH?`_).
2. To *prove* how close it is on your network, run
   :func:`pysewer.steiner.routing_certificate`. It needs no extra package and
   takes seconds.
3. The exact router (:func:`pysewer.steiner.steiner_tree`, with SteinerPy)
   gives the cheapest routing. It rarely changes the design much, because
   the routing weight does not include the trench depth. Use it to check a
   design or to study alternatives, not as a default.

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

The bound comes from Wong's dual ascent (1984), implemented in pysewer. It
runs in well under a second on networks of a few thousand buildings. With
``method="exact"``, the integer program gives the optimum itself (it needs
SteinerPy and more time).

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
  tree.

Several sinks are supported. The router never routes one catchment through
another sink.

Limits
------

* **The routing weight is not the design cost.** The weight is length (with
  a pump penalty). The design step then adds depth, diameters and stations.
  A cheaper routing can need *more* stations. :func:`route_and_design` adds
  the station cost to the routing in a loop; it is the main tool to reduce
  stations, with either router.
* **Time.** The exact router solves networks of a few hundred buildings in
  seconds. On some networks of several thousand buildings it finds no tree
  within minutes; it then falls back to RSPH.
* **Ties.** Many streets have almost the same length. Both routers break
  ties by the node order, so a small change of the input can change the
  tree, without a real change of cost.
* SteinerPy's graph reductions, local search and few-terminal dynamic
  program work on undirected problems only. pysewer's routing problem is
  directed (pump penalties and depths depend on the direction), so they are
  not used.

How good is RSPH?
-----------------

.. note::

   This section is filled from the benchmark study
   (``benchmarks/scripts/steiner_study.py``); see `Roadmap`_.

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
   * - R2
     - Router choice in ``pipeline.generate`` and the CLI.
     - Only if the exact router improves designs (benchmark decision rule).
   * - R3
     - The same routers in pysewer-storm (stormwater and combined sewers).
     - Planned.
   * - R4
     - A routing weight that includes trench depth and stations.
     - Research; the benchmark shows whether it pays.
   * - R5
     - A planning mode for central versus decentralised sanitation.
     - Research.
