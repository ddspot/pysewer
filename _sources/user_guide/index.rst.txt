.. SPDX-FileCopyrightText: 2025 Helmholtz Centre for Environmental Research (UFZ)
.. SPDX-License-Identifier: GPL-3.0-only

==========
User guide
==========

These pages explain how to use pysewer and how it makes its design
decisions. Read them in this order when you start:

1. :doc:`cli`: design a network from the command line, without Python code.
2. :doc:`dem`: which DEM pysewer fetches, how to use your own, and what the
   DEM errors and warnings mean.
3. :doc:`population`: how pysewer estimates the people in each building,
   which sets the wastewater flow.
4. :doc:`design_rules`: how pysewer sets the trench depth, the cover and the
   stations.
5. :doc:`design_guide`: how to choose between more stations and deeper
   trenches.
6. :doc:`routing_backends`: how good the default routing is, how to prove
   it, and the optional exact router.

The tutorial notebooks on the :doc:`../examples/index` page show the same
steps in Python.

.. grid:: 1 2 2 2
   :gutter: 3

   .. grid-item-card:: Command line
      :link: cli
      :link-type: doc

      ``pysewer run``, ``fetch``, ``report``, ``compare`` and the other
      subcommands, with their options.

   .. grid-item-card:: DEM: sources, fetching and checks
      :link: dem
      :link-type: doc

      The Copernicus DEM that ``fetch`` downloads, your own DEM, the DEM
      errors and their fixes, and where to get a DEM.

   .. grid-item-card:: Population estimate
      :link: population
      :link-type: doc

      The three methods (``none``, ``floor_area``, ``ghsl``), every default
      value and how to change it.

   .. grid-item-card:: Trench depth, cover and stations
      :link: design_rules
      :link-type: doc

      The cover rule, ``tmax``, drops, lifting and pumping stations, and the
      three design methods.

   .. grid-item-card:: Choosing a design: stations or depth
      :link: design_guide
      :link-type: doc

      The trade-off curve, its knee, and how to convert local prices into
      settings.

   .. grid-item-card:: Routing: RSPH, exact trees and bounds
      :link: routing_backends
      :link-type: doc

      The default router, the lower bound that checks it, the exact router
      (SteinerPy), near-optimal and prize-collecting trees.

.. toctree::
   :hidden:

   cli
   dem
   population
   design_rules
   design_guide
   routing_backends
