Examples
==================

.. toctree::
   :maxdepth: 2
   :caption: Examples

Example Jupyter Notebook
------------------------


You can view the example Jupyter notebook by clicking the link below:

`View example_notebook.ipynb on GitHub <https://github.com/ddspot/pysewer/blob/main/notebooks/example_sewer_network.ipynb>`_

Fetch the input data
--------------------

The tutorial notebook for the fetch downloads roads, buildings and a DEM
for a bounding box. It shows the source, grid and margin of the fetched
DEM, the provenance and attribution, the offline cache, Overture Maps and
a local DEM, and designs a network from the result. It goes with the page
:doc:`../user_guide/dem`:

`View fetch_data.ipynb on GitHub <https://github.com/ddspot/pysewer/blob/main/notebooks/fetch_data.ipynb>`_

Population estimate notebook
----------------------------

The tutorial notebook for the population estimate shows the three methods
(``none``, ``floor_area``, ``ghsl``), each step of the method, and how to
change the defaults:

`View population_estimate.ipynb on GitHub <https://github.com/ddspot/pysewer/blob/main/notebooks/population_estimate.ipynb>`_

Trade-off between stations and trench depth
-------------------------------------------

The tutorial notebook for the design methods compares greedy and gravity
first, makes the trade-off curve, finds its knee, converts local prices
into settings, and compares two points of the curve on a map and along a
flow path. It goes with the pages :doc:`../user_guide/design_rules` and
:doc:`../user_guide/design_guide`:

`View design_tradeoff.ipynb on GitHub <https://github.com/ddspot/pysewer/blob/main/notebooks/design_tradeoff.ipynb>`_
