Routing Solvers
================================

.. currentmodule:: pysewer

.. autosummary::
   :toctree: _autosummary/


.. automodule:: pysewer.routing
   :members:
   :undoc-members:
   :show-inheritance:

Steiner routing and bounds
--------------------------

Optional: :func:`~pysewer.steiner.routing_certificate` works without extra
packages; the exact routers need SteinerPy (``pip install "pysewer[steiner]"``).
See :doc:`../user_guide/routing_backends`.

.. automodule:: pysewer.steiner
   :members: routing_certificate, dual_ascent_bound, steiner_tree,
      make_steiner_router, near_optimal_trees, prize_collecting_tree,
      build_instance, RoutingInstance, solve, SteinerResult
   :show-inheritance:

