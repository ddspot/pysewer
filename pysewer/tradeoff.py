# SPDX-FileCopyrightText: 2025 Helmholtz Centre for Environmental Research (UFZ)
# SPDX-License-Identifier: GPL-3.0-only
"""
The trade-off between stations and trench depth.

One design method with one ``station_cost`` gives one network. This module
designs the same routed network several times and shows how much trench
depth each additional station saves:

* ``greedy``: the reference (a lifting station only where ``tmax`` needs it);
* ``gravity first``: the fewest public stations, then the least excavation;
* ``depth-aware`` with a range of station costs, from expensive to cheap.

The points with the fewest stations for their excavation form the trade-off
curve (the Pareto front). The *knee* is the point after which one more
station saves little excavation. See the docs page "Trench depth, cover and
stations".
"""

from __future__ import annotations

import dataclasses
import logging
import math
from dataclasses import dataclass, field

import pandas as pd

from .config.manager import get_config, use_config
from .depth_design import design_cost
from .optimization import calculate_hydraulic_parameters

logger = logging.getLogger(__name__)

#: Station costs of the depth-aware points [m of shallow pipe], expensive first.
DEFAULT_STATION_COSTS = (2000.0, 1000.0, 500.0, 300.0, 200.0, 100.0, 50.0)

COLUMNS = [
    "point",
    "design_method",
    "station_cost",
    "n_stations",
    "n_lifting_stations",
    "n_pumping_stations",
    "excavation_m",
    "gravity_length_m",
    "gravity_length_deeper_3m_m",
    "gravity_length_deeper_5m_m",
    "max_depth_along_m",
    "n_drops_public_2m",
    "pareto",
    "knee",
]

_DESIGN_NODE_KEYS = ("lifting_station", "pumping_station")


@dataclass
class Tradeoff:
    """
    The result of :func:`design_tradeoff`.

    Attributes
    ----------
    table : pandas.DataFrame
        One row for each point, in the order of the design (columns
        :data:`COLUMNS`). ``n_stations`` counts the lifting stations and the
        public pumping stations. ``excavation_m`` is the excavation cost
        without the stations (:func:`pysewer.depth_design.design_cost` with a
        station cost of 0), in metres of shallow pipe. ``pareto`` marks the
        points on the trade-off curve (greedy is a reference, never on the
        curve); ``knee`` marks one of them.
    excavation_weight : float
        The weight of :func:`pysewer.depth_design.design_cost` used for
        ``excavation_m`` and for the depth-aware points.
    designs : dict
        ``{point: designed graph}``, only with ``keep_designs=True``.
    """

    table: pd.DataFrame
    excavation_weight: float
    designs: dict = field(default_factory=dict, repr=False)

    @property
    def knee(self) -> str | None:
        """The name of the knee point, or None."""
        rows = self.table[self.table["knee"]]
        return None if rows.empty else str(rows["point"].iloc[0])

    @property
    def curve(self) -> pd.DataFrame:
        """The points on the trade-off curve, by number of stations."""
        t = self.table[self.table["pareto"]]
        return t.sort_values(["n_stations", "excavation_m"]).reset_index(drop=True)

    def to_dict(self) -> dict:
        """JSON-able form (schema ``"tradeoff/1"``) for the HTML report."""
        rows = []
        for rec in self.table.to_dict(orient="records"):
            rows.append(
                {
                    k: (None if isinstance(v, float) and not math.isfinite(v) else v)
                    for k, v in rec.items()
                }
            )
        return {
            "schema": "tradeoff/1",
            "excavation_weight": self.excavation_weight,
            "knee": self.knee,
            "points": rows,
        }


def _strip_design(G):
    """A copy of ``G`` without the station flags of an earlier design."""
    H = G.copy()
    for _, d in H.nodes(data=True):
        for key in _DESIGN_NODE_KEYS:
            d.pop(key, None)
    H.graph.pop("depth_aware", None)
    return H


def _pareto(table: pd.DataFrame) -> pd.Series:
    """True for the points that no other point beats on both axes."""
    s = table["n_stations"].to_numpy()
    e = table["excavation_m"].to_numpy()
    out = []
    for i in range(len(table)):
        dominated = any(
            (s[j] <= s[i] and e[j] <= e[i]) and (s[j] < s[i] or e[j] < e[i])
            for j in range(len(table))
        )
        out.append(not dominated)
    # keep one point of each identical pair (the first)
    seen = set()
    for i in range(len(table)):
        key = (s[i], round(float(e[i]), 6))
        if out[i] and key in seen:
            out[i] = False
        seen.add(key)
    return pd.Series(out, index=table.index)


def find_knee(stations, excavation) -> int | None:
    """
    The index of the knee of a trade-off curve.

    The points are sorted by stations. Both axes are scaled to 0..1 between
    the two end points. The knee is the point farthest below the straight
    line between the end points. With fewer than three points, or a straight
    curve, there is no knee.
    """
    pts = sorted(zip(stations, excavation, range(len(stations)), strict=True))
    if len(pts) < 3:
        return None
    s0, e0 = pts[0][0], pts[0][1]
    s1, e1 = pts[-1][0], pts[-1][1]
    if s1 == s0 or e1 == e0:
        return None
    best, best_d = None, 1e-9
    for s, e, i in pts[1:-1]:
        x = (s - s0) / (s1 - s0)
        y = (e - e1) / (e0 - e1)  # 1 at the first point, 0 at the last
        d = (1.0 - x) - y  # distance below the line y = 1 - x (scaled)
        if d > best_d:
            best, best_d = i, d
    return best


def _point_row(name: str, method: str, station_cost, G, sinks, weight) -> dict:
    from .bundle import NetworkBundle
    from .depth_design import n_public_stations
    from .metrics import network_metrics

    m = network_metrics(NetworkBundle.from_graph(G, name=name, sinks=sinks))
    drops = m.get("drop_count_public_by_height") or {}
    n_stations = n_public_stations(G)
    n_lifts = sum(1 for _, d in G.nodes(data=True) if d.get("lifting_station"))
    return {
        "point": name,
        "design_method": method,
        "station_cost": station_cost,
        "n_stations": n_stations,
        "n_lifting_stations": n_lifts,
        "n_pumping_stations": n_stations - n_lifts,
        "excavation_m": design_cost(G, station_cost=0.0, excavation_weight=weight),
        "gravity_length_m": m.get("gravity_length_m"),
        "gravity_length_deeper_3m_m": m.get("gravity_length_deeper_3m_m"),
        "gravity_length_deeper_5m_m": m.get("gravity_length_deeper_5m_m"),
        "max_depth_along_m": m.get("max_depth_along_m"),
        "n_drops_public_2m": int(drops.get("2-5", 0)) + int(drops.get("5+", 0)),
    }


def design_tradeoff(
    G,
    sinks,
    *,
    station_costs=DEFAULT_STATION_COSTS,
    greedy: bool = True,
    keep_designs: bool = False,
    **design_kwargs,
) -> Tradeoff:
    """
    Design a routed network for a range of station costs.

    Parameters
    ----------
    G : networkx.DiGraph
        A routed network after :func:`pysewer.estimate_peakflow`, or a
        designed network (its station flags are ignored). It is not changed.
    sinks : list
        The sink nodes.
    station_costs : sequence of float, optional
        The station costs of the depth-aware points [m of shallow pipe].
    greedy : bool, optional
        Add the greedy design as a reference point.
    keep_designs : bool, optional
        Keep each designed graph in :attr:`Tradeoff.designs`.
    **design_kwargs
        Passed to :func:`pysewer.calculate_hydraulic_parameters`.

    Returns
    -------
    Tradeoff
        The table of points, the curve and the knee.

    Notes
    -----
    Each point is one design: with the defaults, nine designs. The routing
    does not change; to compare routings, run :func:`pysewer.route_and_design`
    with the chosen settings.
    """
    config = get_config()
    weight = config.optimization.excavation_weight
    base = _strip_design(G)
    points = []
    if greedy:
        points.append(("greedy", "greedy", None))
    points.append(("gravity first", "gravity_first", None))
    points.extend(
        (f"station cost {c:g}", "depth_aware", float(c)) for c in station_costs
    )

    rows, designs = [], {}
    for name, method, cost in points:
        opt = dataclasses.replace(
            config.optimization,
            design_method=method,
            station_cost=config.optimization.station_cost if cost is None else cost,
        )
        with use_config(dataclasses.replace(config, optimization=opt)):
            designed = calculate_hydraulic_parameters(base.copy(), sinks, **design_kwargs)
            rows.append(_point_row(name, method, cost, designed, sinks, weight))
        logger.info(
            "trade-off point %s: %d stations", name, rows[-1]["n_stations"]
        )
        if keep_designs:
            designs[name] = designed

    table = pd.DataFrame(rows)
    # greedy is the reference, not a point of the curve: gravity first always
    # has at most its stations and, with as many, at most its excavation
    table["pareto"] = False
    planned = table["design_method"] != "greedy"
    table.loc[planned, "pareto"] = _pareto(table[planned].reset_index(drop=True)).to_numpy()
    table["knee"] = False
    front = table[table["pareto"]]
    k = find_knee(front["n_stations"].tolist(), front["excavation_m"].tolist())
    if k is not None:
        table.loc[front.index[k], "knee"] = True
    return Tradeoff(table=table[COLUMNS], excavation_weight=weight, designs=designs)


def lifetime_cost(build: float, annual: float = 0.0, years: int = 30, rate: float = 0.03) -> float:
    """
    The present value of a cost over the design life.

    ``build + annual * A``, with the annuity factor
    ``A = (1 - (1 + rate) ** -years) / rate`` (``A = years`` for a rate of 0).
    """
    if years < 0 or rate < 0:
        raise ValueError("years and rate must be >= 0")
    factor = years if rate == 0 else (1.0 - (1.0 + rate) ** -years) / rate
    return build + annual * factor


def weights_from_prices(
    station_cost: float,
    pipe_price_shallow: float,
    pipe_price_deep: float,
    *,
    shallow_depth: float = 1.0,
    deep_depth: float = 5.0,
) -> dict:
    """
    Convert local prices into ``station_cost`` and ``excavation_weight``.

    The cost model of :mod:`pysewer.depth_design` counts one metre of gravity
    pipe at depth ``d`` as ``1 + excavation_weight * d**2`` metres of pipe at
    the surface. This function fits that model to two prices of one metre of
    sewer (laid, with the trench), and expresses the station cost in the same
    unit.

    Parameters
    ----------
    station_cost : float
        The cost of one station, in money. Include the operation, for example
        with :func:`lifetime_cost`.
    pipe_price_shallow, pipe_price_deep : float
        The price of one metre of sewer at ``shallow_depth`` and at
        ``deep_depth``, in the same money.
    shallow_depth, deep_depth : float, optional
        The depths of the two prices [m]. Default 1 m and 5 m.

    Returns
    -------
    dict
        ``{"station_cost": ..., "excavation_weight": ...}``, ready for the
        ``optimization`` section of the configuration.

    Raises
    ------
    ValueError
        If the prices do not rise with depth, or rise faster than the model
        allows (``deep/shallow price >= (deep_depth/shallow_depth)**2``).
    """
    if min(station_cost, pipe_price_shallow, pipe_price_deep) <= 0:
        raise ValueError("costs and prices must be > 0")
    if not 0 <= shallow_depth < deep_depth:
        raise ValueError("shallow_depth must be >= 0 and < deep_depth")
    ratio = pipe_price_deep / pipe_price_shallow
    if ratio <= 1.0:
        raise ValueError("the deep pipe must cost more than the shallow pipe")
    denominator = deep_depth**2 - ratio * shallow_depth**2
    if denominator <= 0:
        raise ValueError(
            "the price rises faster with depth than 1 + w * d**2 allows: "
            "use a smaller shallow_depth"
        )
    # (1 + w d1²) / (1 + w d0²) = ratio  ->  w = (ratio - 1) / (d1² - ratio d0²)
    weight = (ratio - 1.0) / denominator
    unit = pipe_price_shallow / (1.0 + weight * shallow_depth**2)  # 1 m at the surface
    return {"station_cost": station_cost / unit, "excavation_weight": weight}
