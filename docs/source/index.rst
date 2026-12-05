.. SPDX-FileCopyrightText: 2023 Helmholtz Centre for Environmental Research (UFZ)
.. SPDX-License-Identifier: GPL-3.0-only

=====================
pysewer documentation
=====================

pysewer generates sewer network layouts from a DEM, the roads and the
buildings of an area. It routes the network, sizes the pipes, sets the
trench depth and places the stations. See :doc:`about/index`.

.. grid:: 1 2 2 2
   :gutter: 3

   .. grid-item-card:: Installation
      :link: install
      :link-type: doc

      Install pysewer with pip or with conda and uv. Choose a flavour
      (core, plot, fetch). Run it on an HPC system.

   .. grid-item-card:: User guide
      :link: user_guide/index
      :link-type: doc

      The command line, the population estimate, the trench depth and the
      stations, and how to choose a design.

   .. grid-item-card:: Examples
      :link: examples/index
      :link-type: doc

      Tutorial notebooks: a full network, the population estimate and the
      trade-off between stations and trench depth.

   .. grid-item-card:: API reference
      :link: api_reference/index
      :link-type: doc

      The Python modules, functions and settings.

.. toctree::
   :hidden:
   :maxdepth: 2

   About <about/index>
   Installation <install>
   User guide <user_guide/index>
   Examples <examples/index>
   API reference <api_reference/index>

Indices and tables
==================

* :ref:`genindex`
* :ref:`modindex`
* :ref:`search`
