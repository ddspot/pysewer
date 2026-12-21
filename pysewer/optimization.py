# SPDX-FileCopyrightText: 2023 Helmholtz Centre for Environmental Research (UFZ)
# SPDX-License-Identifier: GPL-3.0-only

import logging
import math
from collections.abc import Hashable

import networkx as nx
import numpy as np

from .config.manager import get_config
from .helper import get_mean_slope, get_node_keys, get_sewer_info, get_upstream_nodes
from .routing import rsph_tree

logger = logging.getLogger(__name__)

NodeType = str | int | Hashable | None


def place_lifting_station(G, node):
    """
    Places a lifting station at the specified node in the graph.

    Parameters
    ----------
    G : networkx.Graph
        The graph to add the lifting station to.
    node : int
        The node to add the lifting station to.

    Returns
    -------
    networkx.Graph
        The graph with the added lifting station.
    """
    node_attrs = {node: {"lifting_station": True}}
    nx.set_node_attributes(G, node_attrs)
    return G


def get_max_upstream_diameter(G: nx.DiGraph, edge: tuple):
    """
    Returns the maximum diameter of all upstream edges of the given edge in the directed graph G.

    Parameters
    ----------
    G : networkx.DiGraph
        The directed graph.
    edge : tuple
        The edge for which to find the maximum upstream diameter.

    Returns
    -------
    float
        The maximum diameter of all upstream edges of the given edge.
    """
    diameters = []
    for _u, _v, data in G.in_edges(edge[0], data=True):
        diameters.append(data["diameter"])
    return max(diameters)


def place_pump(G, node):
    """
    Places a pump at the specified node in the graph G and sets downstream edges "pressurized" attribute.

    Parameters
    ----------
    G : networkx.Graph
        The graph in which the pump is to be placed.
    node : hashable
        The node at which the pump is to be placed.

    Returns
    -------
    networkx.Graph
        The graph with the pump placed at the specified node and downstream edges "pressurized" attribute set.
    """
    if G.out_degree(node) != 1:
        logger.warning("Pump placed at %s, which has %d outgoing edges", node, G.out_degree(node))
    node_attrs = {node: {"pumping_station": True}}
    nx.set_node_attributes(G, node_attrs)
    downstream = next(G.neighbors(node))
    edge_attrs = {(node, downstream): {"pressurized": True}}
    nx.set_edge_attributes(G, edge_attrs)
    return G


def set_diameter(G: nx.Graph, edge: tuple, diameter: float):
    """
    Set the diameter of an edge in a graph.

    Parameters:
    -----------
    G : networkx.Graph
        The graph to modify.
    edge : tuple
        The edge to modify.
    diameter : float
        The diameter to set.

    Returns:
    --------
    networkx.Graph
        The modified graph.
    """
    max_us = get_max_upstream_diameter(G, edge)
    diameter = max(diameter, max_us)
    edge_attrs = {(edge[0], edge[1]): {"diameter": diameter}}
    nx.set_edge_attributes(G, edge_attrs)
    return G


def get_downstream_junction(G: nx.Graph, node: int):
    """
    Returns the next downstream junction from the specified node in G.

    Parameters
    ----------
    G : networkx.Graph
        The graph to search for the downstream junction.
    node : int
        The node to start the search from.

    Returns
    -------
    int
        The downstream junction from the specified node in G.

    Notes
    -----
    The downstream junction is defined as the next junction in the graph that has a degree greater than 2 or an out-degree of 0.
    """
    junction = next(G.neighbors(node))
    while G.degree(junction) <= 2 and G.out_degree(junction) > 0:
        junction = next(G.neighbors(junction))
    return junction


def get_junction_front(G: nx.Graph, junctions):
    """
    Returns a list of junctions or terminals which have as many entries for inflow trench depths as they have incoming edges.

    Parameters
    ----------
    G : networkx.DiGraph
        A directed graph representing the sewer network.
    junctions : list
        A list of junctions or terminals in the sewer network.

    Returns
    -------
    list
        A list of junctions or terminals which have as many entries for inflow trench depths as they have incoming edges.
    """
    r = [
        n
        for n in G.nodes()
        if G.in_degree(n) == G.nodes[n]["upstream_traversed"] and n in junctions
    ]
    return r


def reverse_bfs(G, sink: str, include_private_sewer: bool = True):
    """
    Returns an iterator over edges in a sequential fashion, starting at the terminals (i.e. buildings) and returning all upstream edges of a junction before moving downstream

    Parameters
    ----------
    G : networkx.DiGraph
        The graph to traverse
    sink : str
        The node to start the traversal from
    include_private_sewer : bool, optional
        Whether to include private sewer nodes in the traversal, by default True

    Yields
    ------
    tuple
        A tuple representing an edge in the graph, in the form (source, target)
    """
    if not include_private_sewer:
        # skip buildings (and with them the private sewers) in a view; removing
        # them from G deleted the buildings from the caller's network
        buildings = set(get_node_keys(G, field="node_type", value="building"))
        G = G.subgraph(n for n in G.nodes if n not in buildings)
    # We start from the sink in reversed graph direction
    bfs_edges = list(nx.edge_bfs(G, sink, orientation="reverse"))
    # We then flip the list and return the reversed edges to start from sources
    for edge in reversed(bfs_edges):
        yield ((edge[0], edge[1]))


def calculate_hydraulic_parameters(
    G,
    sinks: list,
    pressurized_diameter: float | None = None,
    diameters: list[float] | None = None,
    roughness: float | None = None,
    include_private_sewer: bool | None = None,
    combined_sewer_factor: float = 1.0,
    lifting_stations=None,
):
    """
    Calculates hydraulic parameters for a sewer network graph.

    Parameters
    ----------
    G : networkx.Graph
        The sewer network graph.
    sinks : list
        A list of sink nodes in the graph.
    pressurized_diameter : float
        The diameter of pressurized pipes in the network.
    diameters : list
        A list of available pipe diameters.
    roughness : float
        The roughness coefficient of the pipes.
    include_private_sewer : bool, optional
        Whether to include private sewer connections in the graph, by default True.
    combined_sewer_factor : float, optional
        Multiplicative factor applied to the dry-weather peak wastewater flow to represent
        additional stormwater and inflow contributions in a combined sewer system. The
        design flow used for pipe sizing becomes:

            Q_design = Q_peak_wastewater * combined_sewer_factor

        where Q_peak_wastewater is computed in `estimate_peakflow` as

            Q_peak_wastewater = (((P * daily_wastewater_person)/24) * peak_factor) / 3600

        with P being the total upstream population. Typical values vary by catchment and
        design standard; use calibration (see Notes) if a reference network exists.

    lifting_stations : iterable of nodes, optional
        Nodes that get a lifting station even when gravity is possible. If
        None and ``optimization.design_method`` is ``"gravity_first"`` or
        ``"depth_aware"``, :func:`pysewer.depth_design.plan_lifting_stations`
        plans them. The
        design step still adds a lifting station wherever a pipe would be
        deeper than ``tmax``.

    Returns
    -------
    networkx.Graph
        The sewer network graph with updated hydraulic parameters. With
        ``design_method`` ``"gravity_first"`` or ``"depth_aware"``,
        ``G.graph["depth_aware"]`` holds
        the plan (see :func:`pysewer.depth_design.plan_lifting_stations`).

    Notes
    -----
    This function places pumps/lifting stations on linear sections between road junctions.
    Three cases are possible:
    1. Terrain does not allow for gravity flow to the downstream node (this check uses the "needs_pump" attribute from the preprocessing
    to reduce computational load) -> place pump
    2. Terrain does not require pump but lowest inflow trench depth is too low for gravitational flow -> place lifting station
    3. Gravity flow is possible within given constraints

     Calibration tip
     --------------
     If you need the modeled design flows or aggregate volumes to match a known/reference
     combined system (e.g., legacy network capacity), you can iteratively adjust
     `combined_sewer_factor`:

     1. Choose an initial value (e.g., 1-10).
     2. Run `estimate_peakflow` (dry-weather) and then this function with that factor.
     3. Compute a comparison metric (e.g., sum of edge design flows at a key cross-section,
         maximum trunk flow, or total storage/throughput proxy) and compare to the reference.
     4. Update the factor using a simple proportional control, e.g.,
         factor_new = factor_old * (ReferenceValue / ModeledValue), and iterate until within tolerance.

     This approach scales the design flows uniformly and is a coarse substitute for a
     full hydrologic rainfall-runoff model when only reference totals are available.
    """
    config = get_config()
    pressurized_diameter = (
        config.optimization.pressurized_diameter
        if pressurized_diameter is None
        else pressurized_diameter
    )
    diameters = config.optimization.diameters if diameters is None else diameters
    roughness = config.optimization.roughness if roughness is None else roughness
    include_private_sewer = (
        config.preprocessing.add_private_sewer
        if include_private_sewer is None
        else include_private_sewer
    )
    min_trench_depth = config.optimization.min_trench_depth
    design_method = config.optimization.design_method
    if lifting_stations is None and design_method in ("depth_aware", "gravity_first"):
        from .depth_design import design_with_plan

        designed = design_with_plan(
            G,
            sinks,
            gravity_first=design_method == "gravity_first",
            pressurized_diameter=pressurized_diameter,
            diameters=diameters,
            roughness=roughness,
            include_private_sewer=include_private_sewer,
            combined_sewer_factor=combined_sewer_factor,
        )
        # keep the contract of this function: G itself holds the design
        G.clear()
        G.update(designed)
        G.graph.update(designed.graph)
        return G
    planned_lifts = set(lifting_stations or ())

    nx.set_node_attributes(G, [0], name="inflow_trench_depths")
    nx.set_node_attributes(G, [0], name="inflow_diameters")
    nx.set_edge_attributes(G, False, name="pressurized")
    edge_counter = 0
    buildings = get_node_keys(G, field="node_type", value="building")
    if not include_private_sewer:
        # house connections are not designed: pressurized=None keeps them out
        # of the gravity and pressurized sewer lengths and plots
        building_set = set(buildings)
        for u, v in G.edges():
            if u in building_set or v in building_set:
                G.edges[u, v]["pressurized"] = None
    onsite_nodes = [n for n in G.nodes() if G.degree(n) == 0 and n in buildings]
    logger.debug("%d buildings without a sewer connection (onsite)", len(onsite_nodes))
    node_attrs = {n: {"onsite": True} for n in onsite_nodes}
    nx.set_node_attributes(G, node_attrs)
    for sink in sinks:
        if sink not in G:
            logger.warning("Sink %s not in graph", sink)
        for edge in reverse_bfs(G, sink, include_private_sewer=include_private_sewer):
            # Node Values for trench depths cant be clearly defined for pumps and lifting stations because they have seperate incoming and outcoming values
            pressurized = False
            upstream = edge[0]
            downstream = edge[1]
            max_inflow_diameters = max(G.nodes[upstream]["inflow_diameters"])
            max_inflow_tds = max(G.nodes[upstream]["inflow_trench_depths"])
            profile = G.edges[edge]["profile"]
            peak_flow = G.nodes[upstream]["peak_flow"] * combined_sewer_factor

            # Estimate the diameter before the pipe is laid (see
            # _edge_estimate). It sets the minimum slope and the minimum depth.
            diam_est, edge_min_slope = _edge_estimate(
                profile, peak_flow, max_inflow_diameters, diameters, roughness
            )
            t_pressure = min_invert_depth(pressurized_diameter)

            def lay(gravity_diameter, profile=profile, inflow=max_inflow_tds,
                    slope=edge_min_slope, t_pressure=t_pressure,
                    force_lift=upstream in planned_lifts):
                return _lay_edge(
                    profile,
                    inflow_depth=inflow,
                    min_slope=slope,
                    t_gravity=min_invert_depth(gravity_diameter),
                    t_pressure=t_pressure,
                    start_depth=min_trench_depth,
                    force_lift=force_lift,
                )

            def size(td_profile, graph=G, upstream=upstream, downstream=downstream,
                     peak_flow=peak_flow, floor=max_inflow_diameters):
                slope = get_mean_slope(
                    graph, upstream, downstream, td_profile[0][1], td_profile[-1][1]
                )
                diam, violations = select_diameter_with_constraints(
                    peak_flow,
                    diameters,
                    roughness,
                    slope,
                    max_depth_ratio=config.optimization.max_depth_ratio,
                    vmin=config.optimization.velocity_min,
                    vmax=config.optimization.velocity_max,
                )
                return slope, max(diam, floor), violations

            kind, out_trench_depth, td_profile, head_depth = lay(diam_est)
            violations = []
            if kind != "pump":
                slope, diam, violations = size(td_profile)
                if min_invert_depth(diam) > min_invert_depth(diam_est) + 1e-9:
                    # The pipe is larger than estimated, so it needs more
                    # depth for the same cover. Lay it again for its diameter.
                    # The diameter never becomes smaller than the first one.
                    kind, out_trench_depth, td_profile, head_depth = lay(diam)
                    if kind != "pump":
                        slope, diam2, violations = size(td_profile)
                        diam = max(diam, diam2)
            pressurized = kind == "pump"
            if pressurized:
                diam = pressurized_diameter
                violations = []
                slope = get_mean_slope(
                    G, upstream, downstream, td_profile[0][1], td_profile[-1][1]
                )

            if pressurized:
                G = place_pump(G, upstream)
                edge_attrs = {
                    edge: {
                        "trench_depth_profile": td_profile,
                        "mean_td": np.mean(
                            [
                                topo[1] - td[1]
                                for td, topo in zip(
                                    td_profile, [profile[0], profile[-1]], strict=False
                                )
                            ]
                        ),
                    }
                }
                # rise of the pressure main plus the depth of the deepest
                # inflow below the start of the main
                node_attrs = {
                    upstream: {
                        "total_static_head": round(
                            td_profile[1][1]
                            - td_profile[0][1]
                            + max(0, max_inflow_tds - t_pressure),
                            2,
                        )
                    }
                }
                nx.set_node_attributes(G, node_attrs)

            else:
                if kind == "lift":
                    G = place_lifting_station(G, upstream)
                # append downstream inflow td value and upstream total static head
                # (for a lifting station: from the deepest inflow up to the
                # start depth of the new pipe)
                node_attrs = {
                    downstream: {
                        "inflow_trench_depths": G.nodes()[downstream][
                            "inflow_trench_depths"
                        ]
                        + [out_trench_depth]
                    },
                    upstream: {
                        "total_static_head": round(max_inflow_tds - head_depth, 2)
                    }
                }
                nx.set_node_attributes(G, node_attrs)
                # add trenchdepth profile to edge:
                edge_attrs = {
                    edge: {
                        "trench_depth_profile": td_profile,
                        "mean_td": np.mean(
                            [topo[1] - td[1] for td, topo in zip(td_profile, profile, strict=False)]
                        ),
                    }
                }
            nx.set_edge_attributes(G, edge_attrs)


            # Hydraulic checks for reporting: true proportional depth d/D
            # (normal depth via wetted angle, Butler's quantity — NOT the
            # flow ratio Q/Q_full) and partial-flow velocity
            depth_ratio = _proportional_depth(diam, roughness, slope, peak_flow)
            velocity = _partial_flow_velocity(diam, roughness, slope, peak_flow)
            # depth criterion applies to gravity pipes only — a pressurized
            # main flows full by design (d/D = 1 is its normal state)
            if (
                not pressurized
                and depth_ratio > config.optimization.max_depth_ratio
                and "depth_ratio" not in violations
            ):
                violations.append("depth_ratio")
            # Self-cleansing reporting (Butler / BS EN 752 deemed-to-satisfy).
            # The steady partial-flow velocity at foul design flows sits well
            # below velocity_min in any reasonably graded sewer, so velocity_min
            # is not a meaningful acceptance test at design flow; a pipe laid at
            # its deemed-to-satisfy minimum gradient is *deemed* to self-cleanse.
            if not pressurized:
                if config.optimization.min_slope_model == "self_cleansing":
                    # Every pipe is laid at its diameter's self-cleansing
                    # gradient where terrain permits, so the gradient itself is
                    # the deemed-to-satisfy acceptance criterion (Butler /
                    # BS EN 752). The steady velocity at foul design flow is not
                    # a meaningful additional test — it is always well below
                    # velocity_min in a minimally graded sewer — so velocity_min
                    # is not recorded. (velocity_max, below, still applies.)
                    violations = [v for v in violations if v != "velocity_min"]
                elif peak_flow < config.optimization.small_sewer_flow_threshold:
                    # legacy uniform model, intermittent-head regime (Butler
                    # §9.4): single deemed-to-satisfy gradient (dts_min_gradient)
                    violations = [v for v in violations if v != "velocity_min"]
                    if -slope < config.optimization.dts_min_gradient:
                        violations.append("gradient_below_dts")
                elif (
                    velocity < config.optimization.velocity_min
                    and "velocity_min" not in violations
                ):
                    violations.append("velocity_min")
            if (
                velocity > config.optimization.velocity_max
                and "velocity_max" not in violations
            ):
                violations.append("velocity_max")

            # Write results to graph
            edge_attrs = {
                edge: {
                    "diameter": diam,
                    "peak_flow": peak_flow,
                    "edge_counter": edge_counter,
                    "velocity": velocity,
                    "d_over_D": depth_ratio,
                    "hydraulic_violations": violations,
                }
            }
            nx.set_edge_attributes(G, edge_attrs)
            edge_counter += 1
            node_attrs = {
                downstream: {
                    "inflow_trench_depths": G.nodes[downstream]["inflow_trench_depths"]
                    + [out_trench_depth]
                }
            }
            nx.set_node_attributes(G, node_attrs)

            # diameter
            node_attrs = {
                downstream: {
                    "inflow_diameters": G.nodes()[downstream]["inflow_diameters"]
                    + [diam]
                }
            }
            nx.set_node_attributes(G, node_attrs)

    # Strip the routing-internal terrain flag from the designed network:
    # it is a per-candidate-edge feasibility input for the pump penalty, not
    # a design result, and exporting it next to `pressurized` has repeatedly
    # been misread as "this pipe needs a pump" (Elan bug report 2026-08-06).
    for _, _, data in G.edges(data=True):
        data.pop("needs_pump", None)

    return G


def route_and_design(
    connection_graph: nx.MultiDiGraph,
    sinks: list,
    station_cost: float | None = None,
    max_iterations: int | None = None,
    *,
    strict: bool = False,
    router=None,
    **design_kwargs,
) -> nx.DiGraph:
    """
    Route and design the sewer network, and reroute to avoid stations.

    The routing weight of an edge is its length, multiplied by
    ``pump_penalty`` when the edge has ``needs_pump``. The design step
    places most stations for a different reason: the trench depth along
    the route becomes more than ``tmax``. The routing weight does not
    include this trench depth. This function adds it in a loop:

    1. Route the network (``router``, by default
       :func:`~pysewer.routing.rsph_tree`).
    2. Do the design step (:func:`estimate_peakflow` and
       :func:`calculate_hydraulic_parameters`).
    3. Add ``station_cost`` to the weight of each edge that starts at a
       new pumping station or lifting station.
    4. Route the network again.

    The loop stops when the design step places no station on a new edge,
    or after ``max_iterations`` routings. The function returns the
    designed network with the lowest cost::

        cost = gravity length + pressurized length
               + station_cost * (pumping stations + lifting stations)

    The number of stations can increase between iterations, so the best
    network is not always the last one. Private pumps are not in the cost.

    Parameters
    ----------
    connection_graph : nx.MultiDiGraph
        The connection graph from ``ModelDomain.generate_connection_graph``.
        The function does not change it.
    sinks : list
        The sink nodes.
    station_cost : float, optional
        The cost of one station, in metres of gravity pipe. If None, the
        value of ``optimization.station_cost`` in the config (default 200).
        This is a proxy: set it from local construction and operation costs.
    max_iterations : int, optional
        The maximum number of routings. If None, the value of
        ``optimization.station_max_iterations`` in the config (default 8).
        With 1, the result is the same as without this function.
    strict : bool, optional, keyword-only
        Passed to the router.
    router : callable, optional, keyword-only
        The routing function, called as ``router(graph, sinks, strict=strict)``.
        It returns a ``DiGraph`` like :func:`~pysewer.routing.rsph_tree` does:
        edges point downstream, carry the connection-graph attributes and
        ``sink_coords``, and ``graph["unrouted_terminals"]`` lists the
        terminals without a path. If None, :func:`~pysewer.routing.rsph_tree`.
        :func:`pysewer.steiner.make_steiner_router` gives a Steiner router.
    **design_kwargs
        Passed to :func:`calculate_hydraulic_parameters`.

    Returns
    -------
    nx.DiGraph
        The designed network with the lowest cost.
        ``graph["station_aware"]["iterations"]`` holds one record per
        iteration: ``iteration``, ``pumping_stations``, ``lifting_stations``,
        ``length`` [m], ``cost`` [m] and ``router`` (the ``graph["router"]``
        record of the routed tree, if the router sets one).
        ``graph["station_aware"]["best"]`` is the number of the returned
        iteration; ``graph["station_aware"]["router_fallbacks"]`` counts the
        iterations in which the router fell back (for example the exact
        router at its time limit).
    """
    config = get_config()
    station_cost = config.optimization.station_cost if station_cost is None else station_cost
    max_iterations = (
        config.optimization.station_max_iterations if max_iterations is None else max_iterations
    )
    if station_cost < 0:
        raise ValueError(f"station_cost must be >= 0, got {station_cost}")
    if max_iterations < 1:
        raise ValueError(f"max_iterations must be >= 1, got {max_iterations}")

    # Change the weights of a copy only. The copy shares the edge profiles
    # and geometries with the input graph, but has its own attribute dicts.
    graph = connection_graph.copy()
    penalized = set()
    records = []
    best = None
    for iteration in range(max_iterations):
        tree = (rsph_tree if router is None else router)(graph, sinks, strict=strict)
        designed = calculate_hydraulic_parameters(
            estimate_peakflow(tree), sinks=sinks, **design_kwargs
        )
        info = get_sewer_info(designed)
        length = info["Gravity Sewer Length [m]"] + info["Pressurized Sewer Length [m]"]
        n_stations = info["Pumping Stations"] + info["Lifting Stations"]
        record = {
            "iteration": iteration,
            "pumping_stations": info["Pumping Stations"],
            "lifting_stations": info["Lifting Stations"],
            "length": length,
            "cost": length + station_cost * n_stations,
        }
        if "router" in tree.graph:
            record["router"] = dict(tree.graph["router"])
        records.append(record)
        logger.info(
            "Station-aware routing, iteration %d: %d pumping stations, "
            "%d lifting stations, %.0f m of sewer, cost %.0f m",
            iteration, record["pumping_stations"], record["lifting_stations"],
            length, record["cost"],
        )
        if best is None or record["cost"] < best[0]["cost"]:
            best = (record, designed)

        buildings = set(get_node_keys(designed, field="node_type", value="building"))
        new_edges = [
            (u, v)
            for u, v in designed.edges()
            if u not in buildings
            and (designed.nodes[u].get("pumping_station") or designed.nodes[u].get("lifting_station"))
            and (u, v) not in penalized
            and graph.has_edge(u, v)
        ]
        if not new_edges:
            break
        for u, v in new_edges:
            for data in graph[u][v].values():
                data["weight"] += station_cost
        penalized.update(new_edges)

    record, designed = best
    fallbacks = sum(bool((r.get("router") or {}).get("fell_back")) for r in records)
    designed.graph["station_aware"] = {
        "iterations": records,
        "best": record["iteration"],
        "router_fallbacks": fallbacks,
    }
    if fallbacks:
        logger.warning(
            "Station-aware routing: the router fell back in %d of %d iterations",
            fallbacks, len(records),
        )
    logger.info(
        "Station-aware routing: iteration %d has the lowest cost (%d pumping stations, "
        "%d lifting stations)",
        record["iteration"], record["pumping_stations"], record["lifting_stations"],
    )
    return designed


def peak_factor_for_population(
    population: float,
    method: str | None = None,
    constant: float | None = None,
    cap: float | None = None,
) -> float:
    """
    Peak factor for a given cumulative upstream population.

    Butler & Davies (Urban Drainage, ch. 9): the peak-to-average ratio
    decreases downstream with population served (diversification and
    attenuation). Supported methods (P = population in thousands):

    - "constant": the fixed ``peak_factor`` everywhere (legacy behavior)
    - "babbitt":  5 / P^0.2
    - "harman":   1 + 14 / (4 + sqrt(P))
    - "gifft":    5 / P^(1/6)

    Variable factors are capped at ``peak_factor_max`` (BS EN 752 multiple:
    6) and floored at 1.
    """
    config = get_config()
    method = config.optimization.peak_factor_method if method is None else method
    constant = config.optimization.peak_factor if constant is None else constant
    cap = config.optimization.peak_factor_max if cap is None else cap

    if method == "constant":
        return constant
    p_thousands = max(population, 1.0) / 1000.0
    if method == "babbitt":
        pf = 5.0 / p_thousands**0.2
    elif method == "harman":
        pf = 1.0 + 14.0 / (4.0 + p_thousands**0.5)
    elif method == "gifft":
        pf = 5.0 / p_thousands ** (1.0 / 6.0)
    else:
        raise ValueError(
            f"Unknown peak_factor_method {method!r}; expected constant, "
            "babbitt, harman or gifft"
        )
    return min(max(pf, 1.0), cap)


def estimate_peakflow(
    G: nx.Graph,
    inhabitants_dwelling: int | None = None,
    inhabitants_dwelling_attribute_name: str | None = None,
    daily_wastewater_person: float | None = None,
    peak_factor: float | None = None,
    peak_factor_method: str | None = None,
    infiltration_fraction: float | None = None,
):
    """
    Estimate the peakflow in m³/s for a node n in Graph G.

    Parameters
    ----------
    G : networkx.Graph
        The graph to estimate peakflow for.
    inhabitants_dwelling : int
        The number of inhabitants per dwelling to use if inhabitants_dwelling_attribute_name is empty.
    inhabitants_dwelling_attribute_name : str
        The attribute name with the number of inhabitants per dwelling.
    daily_wastewater_person : float
        The daily wastewater generated per person in m³.
    peak_factor : float, optional
        The peak factor used when ``peak_factor_method`` is "constant"
        (default from config).
    peak_factor_method : str, optional
        "constant" (default), or "babbitt"/"harman"/"gifft" to vary the
        factor with cumulative upstream population, capped at
        ``peak_factor_max`` (see ``peak_factor_for_population``).
    infiltration_fraction : float, optional
        Infiltration as a fraction of the domestic daily flow (Butler
        Eq. 9.1; conventional 0.1). Added unfactored: Q_peak = PF*PG + I.

    Returns
    -------
    networkx.Graph
        The graph with updated node attributes: peak_flow, average_daily_flow,
        upstream_pe and the applied peak_factor.
    """
    logger.info("Estimating dry-weather flow")

    config = get_config()
    inhabitants_dwelling_attribute_name = (
        config.optimization.inhabitants_dwelling_attribute_name
        if inhabitants_dwelling_attribute_name is None
        else inhabitants_dwelling_attribute_name
    )
    inhabitants_dwelling = (
        config.optimization.inhabitants_dwelling
        if inhabitants_dwelling is None
        else inhabitants_dwelling
    )
    daily_wastewater_person = (
        config.optimization.daily_wastewater_person
        if daily_wastewater_person is None
        else daily_wastewater_person
    )
    peak_factor = (
        config.optimization.peak_factor if peak_factor is None else peak_factor
    )
    infiltration_fraction = (
        config.optimization.infiltration_fraction
        if infiltration_fraction is None
        else infiltration_fraction
    )

    for n in G.nodes():
        upstream_buildings = get_upstream_nodes(G, n, "node_type", "building")
        logger.debug(f"  Building node {n}: upstream_buildings={upstream_buildings}")
        total_population = 0
        # Sum up populations from each upstream building/block
        for building in upstream_buildings:
            building_data = G.nodes[building]
            # Try to get population in this priority:
            # 1. custom inhabitants_dwelling_attribute_name (total population for the block)
            # 2. block_population (total population for the block)
            # 3. number_of_dwellings * inhabitants_dwelling
            # 4. fallback to single dwelling with inhabitants_dwelling
            if inhabitants_dwelling_attribute_name != "":
                logger.debug(f"  Using custom attribute name '{inhabitants_dwelling_attribute_name}'")
                block_pop = float(building_data[inhabitants_dwelling_attribute_name])
            elif "block_population" in building_data:
                logger.debug("  Using block_population")
                block_pop = float(building_data["block_population"])
            elif "number_of_dwellings" in building_data:
                logger.debug("  Using number_of_dwellings")
                block_pop = (
                    float(building_data["number_of_dwellings"]) * inhabitants_dwelling
                )
            else:
                # Fallback: assume one dwelling with default inhabitants
                block_pop = inhabitants_dwelling

            total_population += block_pop

        # Calculate total daily wastewater volume
        upstream_daily = total_population * daily_wastewater_person
        # Calculate total upstream peak flow
        upstream_pe = total_population
        pf = peak_factor_for_population(
            total_population, method=peak_factor_method, constant=peak_factor
        )
        # Butler Eq. 9.1 / §9.3.6: infiltration is part of DWF but not of
        # the diurnal peak — the factor applies to the domestic component
        # only: Q_peak = PF*PG + I  (the "4(DWF-I)+I" form)
        infiltration_daily = infiltration_fraction * upstream_daily
        peak_flow = (pf * upstream_daily + infiltration_daily) / 86400.0
        logger.debug(f"  Peak flow: {peak_flow:.6f} m³/s (PF={pf:.2f})")
        logger.debug(f"  Average daily flow: {upstream_daily:.6f} m³/s")
        logger.debug(f"  Upstream peak flow: {upstream_pe:.6f} people")

        atr = {
            n: {
                "peak_flow": peak_flow,
                "average_daily_flow": upstream_daily,
                "upstream_pe": upstream_pe,
                "peak_factor": pf,
            }
        }
        nx.set_node_attributes(G, atr)
    return G


def mannings_equation(pipe_diameter: float, roughness: float, slope: float) -> float:
    """
    Calculates the volume flow rate of a pipe using Manning's equation.

    Parameters
    ----------
    pipe_diameter : float
        Diameter of the pipe in meters.
    roughness : float
        Manning's roughness coefficient n (dimensionless, ~0.009-0.015 for
        sewer pipes). NOT the Colebrook-White absolute roughness k_s.
    slope : float
        Slope of the pipe in units of elevation drop per unit length.

    Returns
    -------
    float
        Volume flow rate of the pipe in cubic meters per second.

    Raises
    ------
    ValueError
        If the slope is greater than 0.

    Notes
    -----
    Manning's equation is used to calculate the volume flow rate of a pipe based on its diameter, roughness coefficient, and slope.
    """
    # check slope for correctness:
    if slope > 0:
        raise ValueError(
            "Slope > 0, make sure slope is in negative units in elevation drop/ unit in length"
        )
    # calculating cross section for half full flow:
    A = 0.5 * math.pi * (pipe_diameter / 2) ** 2
    # wetted perimeter
    P = 0.5 * 2 * math.pi * pipe_diameter / 2
    # hydraulic radius
    Rh = A / P
    # cross sectional mean velocity
    v = (1 / roughness) * Rh ** (2 / 3) * (-1 * slope) ** 0.5
    # volume_flow
    q = A * v
    return q


def select_diameter(
    target_flow: float, diameters: list[float], roughness: float, slope: float
):
    """
    Returns the minimum pipe diameter.

    Parameters
    ----------
    target_flow : float
        The target flow rate in cubic meters per second.
    diameters : list
        A list of possible pipe diameters in meters.
    roughness : float
        The pipe roughness coefficient in meters.
    slope : float
        The pipe slope in meters per meter.

    Returns
    -------
    float
        The minimum pipe diameter required to achieve the target flow rate.

    Raises
    ------
    ValueError
        If the maximum diameter is insufficient to reach the target flow rate.
    """
    diameters = diameters.copy()
    flow = 0
    while flow <= target_flow:
        try:
            selected_diameter = diameters.pop(0)
        except IndexError:
            raise ValueError("Maximum Diameter insufficient to reach target flow") from None
        flow = mannings_equation(selected_diameter, roughness, slope)
    return selected_diameter


def _full_flow_manning(diameter: float, roughness: float, slope: float) -> float:
    """
    Manning full-flow capacity for a circular pipe.
    """
    if slope >= 0:
        slope = -1e-6
    area = math.pi * (diameter / 2) ** 2
    perimeter = math.pi * diameter
    rh = area / perimeter
    velocity = (1 / roughness) * rh ** (2 / 3) * (-slope) ** 0.5
    return area * velocity


def min_self_cleansing_slope(
    diameter: float,
    roughness: float | None = None,
    velocity_min: float | None = None,
    min_slope_abs: float | None = None,
) -> float:
    """Minimum gravity gradient for a pipe to reach the self-cleansing velocity.

    Larger pipes self-cleanse at flatter grades: for a target velocity the
    Manning slope scales as ``1 / Rh**(4/3)`` and the hydraulic radius grows
    with diameter. Inverting Manning at full bore (``Rh = D/4``):

        S_min = (velocity_min * roughness / (D / 4) ** (2/3)) ** 2

    The result is returned **negative** (elevation drop per unit length), the
    sign convention used by :func:`needs_pump` and :func:`mannings_equation`,
    and is clamped no flatter than ``min_slope_abs`` (a constructability floor).

    Reference values (n = 0.013, velocity_min = 0.7 m/s), cross-checked against
    the Butler & Davies / BS EN 752 deemed-to-satisfy gradients:

        =====  ==================  =====================
        DN     self-cleansing S    Butler deemed-to-satisfy
        =====  ==================  =====================
        200    0.00450  (1:222)    1:264 (DN225)
        300    0.00262  (1:382)    1:360
        450    0.00152  (1:656)    1:600
        500    0.00132  (1:755)    --
        =====  ==================  =====================

    Values sit within ~10% of Butler and slightly steeper (the safe side).

    Parameters
    ----------
    diameter : float
        Pipe internal diameter [m].
    roughness, velocity_min, min_slope_abs : float, optional
        Manning's n, self-cleansing velocity [m/s], and the absolute slope
        floor magnitude. Default to the corresponding config values.
        ``None``-checks (not ``or``) so an explicit 0 is respected.

    Returns
    -------
    float
        The minimum slope, negative (drop/length).
    """
    config = get_config()
    if roughness is None:
        roughness = config.optimization.roughness
    if velocity_min is None:
        velocity_min = config.optimization.velocity_min
    if min_slope_abs is None:
        min_slope_abs = config.optimization.min_slope_abs
    rh_full = diameter / 4
    s_cleansing = (velocity_min * roughness / rh_full ** (2 / 3)) ** 2
    return -max(s_cleansing, min_slope_abs)


def _partial_flow_capacity(
    diameter: float, roughness: float, slope: float, depth_ratio: float
) -> float:
    """
    Manning capacity of a circular pipe flowing at a given proportional
    depth d/D (exact wetted-angle geometry). depth_ratio=1 gives the
    full-bore capacity, 0.5 gives exactly half of it (same hydraulic
    radius), and 0.75 gives ~0.91 of full-bore. Butler's capacity
    criterion is Q_design <= this capacity at d/D = max_depth_ratio.
    """
    if not 0 < depth_ratio <= 1:
        raise ValueError("depth_ratio must be in (0, 1]")
    if slope >= 0:
        slope = -1e-6
    r = diameter / 2
    # wetted angle for flow depth h = depth_ratio * D
    theta = 2 * math.acos(1 - 2 * depth_ratio)
    area = r * r * (theta - math.sin(theta)) / 2
    perimeter = r * theta
    rh = area / perimeter
    velocity = (1 / roughness) * rh ** (2 / 3) * (-slope) ** 0.5
    return area * velocity


def _proportional_depth(
    diameter: float, roughness: float, slope: float, flow: float
) -> float:
    """
    Normal-flow proportional depth d/D for a given discharge (Manning,
    bisection on the wetted angle — Butler's quantity for the d/D <= 0.75
    capacity criterion). Returns 0.0 for no flow and 1.0 when the pipe is
    surcharged (flow >= full-bore capacity).
    """
    if flow <= 0:
        return 0.0
    if slope >= 0:
        slope = -1e-6
    s = -slope
    r = diameter / 2

    def q_of(theta):
        area = r * r * (theta - math.sin(theta)) / 2
        perimeter = r * theta
        if perimeter == 0:
            return 0.0
        rh = area / perimeter
        return area * (1 / roughness) * rh ** (2 / 3) * s**0.5

    if flow >= q_of(2 * math.pi):
        return 1.0
    lo, hi = 1e-6, 2 * math.pi
    for _ in range(60):
        mid = (lo + hi) / 2
        if q_of(mid) < flow:
            lo = mid
        else:
            hi = mid
    theta = (lo + hi) / 2
    depth = r * (1 - math.cos(theta / 2))
    return depth / diameter


def _partial_flow_velocity(
    diameter: float, roughness: float, slope: float, flow: float
) -> float:
    """
    Flow velocity at normal depth for a given discharge in a circular pipe
    (Manning), found by bisection on the wetted angle. Falls back to
    continuity (flow / full area) when the pipe is surcharged.
    """
    if flow <= 0:
        return 0.0
    if slope >= 0:
        slope = -1e-6
    s = -slope
    r = diameter / 2

    def q_of(theta):
        area = r * r * (theta - math.sin(theta)) / 2
        perimeter = r * theta
        if perimeter == 0:
            return 0.0
        rh = area / perimeter
        return area * (1 / roughness) * rh ** (2 / 3) * s**0.5

    if flow >= q_of(2 * math.pi):
        return flow / (math.pi * r * r)
    lo, hi = 1e-6, 2 * math.pi
    for _ in range(60):
        mid = (lo + hi) / 2
        if q_of(mid) < flow:
            lo = mid
        else:
            hi = mid
    theta = (lo + hi) / 2
    area = r * r * (theta - math.sin(theta)) / 2
    return flow / area


def select_diameter_with_constraints(
    target_flow: float,
    diameters: list[float],
    roughness: float,
    slope: float,
    max_depth_ratio: float,
    vmin: float,
    vmax: float,
):
    """
    Pick the smallest diameter that conveys the design flow at a
    proportional depth d/D <= max_depth_ratio (Butler / BS EN 752 capacity
    criterion; the capacity at that depth is computed with exact
    wetted-angle geometry, e.g. d/D = 0.75 allows ~0.91 of full-bore flow).
    Velocity bounds are evaluated at partial flow on the selected pipe and
    recorded as violations only: sizing cannot fix a slow pipe (a smaller
    pipe raises velocity but breaks capacity, a larger one lowers it
    further), so velocity must not drive the size choice.

    Returns (diameter, violations).
    """
    violations = []
    chosen = None
    for d in sorted(diameters):
        if target_flow <= _partial_flow_capacity(d, roughness, slope, max_depth_ratio):
            chosen = d
            break
    if chosen is None:
        chosen = max(diameters)
        violations.append("no_diameter_meets_depth_ratio")
    velocity = _partial_flow_velocity(chosen, roughness, slope, target_flow)
    if velocity < vmin:
        violations.append("velocity_min")
    elif velocity > vmax:
        violations.append("velocity_max")
    return chosen, violations


def _min_slope_of(diameter: float) -> float:
    """The minimum laying slope of a diameter (negative, drop per length)."""
    config = get_config()
    if config.optimization.min_slope_model == "self_cleansing":
        return min_self_cleansing_slope(diameter)
    return config.optimization.min_slope


def _edge_estimate(profile, peak_flow, max_inflow_diameter, diameters, roughness):
    """
    Estimate the diameter and the minimum slope of a pipe before it is laid.

    The diameter sets the minimum laying slope (self-cleansing model) and the
    minimum invert depth (cover rule). The estimate uses a terrain-following
    reference slope, never flatter than the minimum slope, and is never
    smaller than the largest inflow diameter (diameters never decrease
    downstream).

    Returns
    -------
    tuple
        ``(diameter, min_slope)``; the slope is negative (drop per length).
    """
    config = get_config()
    if profile and profile[-1][0] != profile[0][0]:
        ref_slope = (profile[-1][1] - profile[0][1]) / (profile[-1][0] - profile[0][0])
    else:
        ref_slope = 0.0
    self_cleansing = config.optimization.min_slope_model == "self_cleansing"
    if self_cleansing:
        # both negative; never flatter than the smallest-pipe grade so sizing
        # has a valid slope on flat/uphill ground
        ref_slope = min(ref_slope, min_self_cleansing_slope(min(diameters)))
    else:
        ref_slope = min(ref_slope, config.optimization.min_slope)
    diameter, _ = select_diameter_with_constraints(
        peak_flow,
        diameters,
        roughness,
        ref_slope,
        max_depth_ratio=config.optimization.max_depth_ratio,
        vmin=config.optimization.velocity_min,
        vmax=config.optimization.velocity_max,
    )
    diameter = max(diameter, max_inflow_diameter)
    return diameter, _min_slope_of(diameter)


def min_invert_depth(
    diameter: float,
    tmin: float | None = None,
    min_cover: float | None = None,
) -> float:
    """
    Return the minimum depth of the invert of a pipe (the cover rule).

    The ground must be at least ``min_cover`` above the crown of the pipe.
    The crown is one ``diameter`` above the invert, so the invert must be at
    least ``min_cover + diameter`` below the ground. ``tmin`` is an absolute
    lower limit of the invert depth, for any diameter::

        min_invert_depth = max(tmin, min_cover + diameter)

    The wall thickness is not included.

    Parameters
    ----------
    diameter : float
        The inner diameter of the pipe [m].
    tmin : float, optional
        The minimum invert depth [m]. Default: ``optimization.tmin``.
    min_cover : float, optional
        The minimum cover over the crown [m]. Default:
        ``optimization.min_cover``.

    Returns
    -------
    float
        The minimum invert depth [m].

    Examples
    --------
    With ``tmin`` 0.25 m and ``min_cover`` 0.25 m, a DN200 pipe needs an
    invert depth of 0.45 m and a DN500 pipe 0.75 m:

    >>> min_invert_depth(0.2, tmin=0.25, min_cover=0.25)
    0.45
    """
    config = get_config()
    tmin = config.optimization.tmin if tmin is None else tmin
    min_cover = config.optimization.min_cover if min_cover is None else min_cover
    return max(tmin, round(min_cover + diameter, 9))


def _lay_edge(
    profile,
    inflow_depth: float,
    min_slope: float,
    t_gravity: float,
    t_pressure: float,
    start_depth: float,
    force_lift: bool = False,
):
    """
    Decide how one pipe is laid: gravity, a lifting station, or a pump.

    1. A **pump** (pressure main) when the pipe cannot drain by gravity even
       when it starts at its minimum depth. The pressure main lies at
       ``t_pressure`` below the ground at both ends.
    2. A **lifting station** when the pipe can drain from its minimum depth,
       but not from the depth of its deepest inflow (``inflow_depth``). The
       new pipe then starts at its minimum depth.
    3. **Gravity** otherwise. The pipe starts at the deeper of the inflow
       depth and its own minimum depth.

    With ``force_lift``, a pipe that would be gravity gets a lifting station
    (a station planned by :func:`pysewer.depth_design.plan_lifting_stations`).

    ``t_gravity`` is the minimum invert depth of the gravity pipe (see
    :func:`min_invert_depth`). The minimum depth at the start is the larger
    of ``start_depth`` (``optimization.min_trench_depth``) and
    ``t_gravity``.

    Returns
    -------
    tuple
        ``(kind, out_depth, td_profile, head_depth)``: ``kind`` is
        ``"pump"``, ``"lift"`` or ``"gravity"``; ``out_depth`` is the invert
        depth at the downstream end (0 for a pump); ``td_profile`` the invert
        elevations; ``head_depth`` the minimum depth at the start.
    """
    head_depth = max(start_depth, t_gravity)
    needs_p, out_depth, td_profile = needs_pump(
        profile=profile,
        min_slope=min_slope,
        tmin=t_gravity,
        inflow_trench_depth=head_depth,
    )
    if needs_p:
        x, y = zip(*profile, strict=False)
        return (
            "pump",
            0,
            [(0, y[0] - t_pressure), (x[-1], y[-1] - t_pressure)],
            head_depth,
        )
    if force_lift:
        return "lift", out_depth, td_profile, head_depth
    needs_p, out_depth, td_profile = needs_pump(
        profile=profile,
        min_slope=min_slope,
        tmin=t_gravity,
        inflow_trench_depth=max(inflow_depth, t_gravity),
    )
    if needs_p:
        _, out_depth, td_profile = needs_pump(
            profile=profile,
            min_slope=min_slope,
            tmin=t_gravity,
            inflow_trench_depth=head_depth,
        )
        return "lift", out_depth, td_profile, head_depth
    return "gravity", out_depth, td_profile, head_depth


def needs_pump(
    profile,
    min_slope: float | None = None,
    tmax: float | None = None,
    tmin: float | None = None,
    inflow_trench_depth: float | None = None,
):
    """
    Traces a profile to determine if gravitational flow can be achieved within slope and trench depth constraints.

    Parameters
    ----------
    profile : list of tuples
        A list of (x, y) tuples representing the profile to be traced.
    min_slope : float, optional
        The minimum slope required for gravitational flow. Default is -0.01.
    tmax : float, optional
        The maximum trench depth allowed. Default is 8.
    tmin : float, optional
        The minimum trench depth allowed. Default is 0.25.
    inflow_trench_depth : float, optional
        The trench depth at the inflow point. If not specified, it is set to tmin.

    Returns
    -------
    tuple
        A tuple containing:
        - A boolean indicating whether a pump is needed.
        - The height difference between the outflow and the trench depth at the outflow point.
        - A list of (x, trench_depth) tuples representing the trench depth at each point along the profile.
    """
    # Get current config values if not provided. None-checks, not `or`: an
    # explicit 0 (e.g. inflow_trench_depth=0 for head edges, meaning "start
    # at tmin") must not be swallowed by the config fallback.
    config = get_config()
    min_slope = config.optimization.min_slope if min_slope is None else min_slope
    tmax = config.optimization.tmax if tmax is None else tmax
    tmin = config.optimization.tmin if tmin is None else tmin
    if inflow_trench_depth is None:
        inflow_trench_depth = config.optimization.inflow_trench_depth

    x, y = zip(*profile, strict=False)
    if inflow_trench_depth == 0:
        inflow_trench_depth = tmin
        logger.debug(f"  Using tmin as inflow_trench_depth: {inflow_trench_depth}")

    trench_depth = [0] * len(x)
    # adjust inflow trenchdepth
    trench_depth[0] = np.array(y)[0] - inflow_trench_depth
    logger.debug(f"  Initial trench depth: {trench_depth[0]}")

    for i in range(len(x) - 1):
        dx = x[i + 1] - x[i]
        next_min_elevation = dx * min_slope + trench_depth[i]
        logger.debug(f"Checking segment {i} to {i+1}:")
        logger.debug(f"  Distance: {dx}")
        logger.debug(f"  Current elevation: {y[i]}")
        logger.debug(f"  Next elevation: {y[i+1]}")
        logger.debug(f"  Required next_min_elevation: {next_min_elevation}")
        logger.debug(f"  Max allowed depth: {y[i+1] - tmax}")
        logger.debug(f"  Min allowed depth: {y[i+1] - tmin}")
        ## Case 1: to achieve the min slope we would need to dig a trench deeper than tmax -> needs pump
        if next_min_elevation < y[i + 1] - tmax:
            logger.debug("  CASE 1: Pump needed - trench would be too deep")
            logger.debug(f"  Would need depth: {y[i+1] - next_min_elevation}")
            logger.debug(f"  Max allowed: {tmax}")
            return (
                True,
                0,
                [
                    (
                        0,
                        y[0] - tmin,
                    ),
                    (x[-1], y[-1] - tmin),
                ],
            )
        ## case 2: min slope point is within Trench depth range: set trench depth to calculated height
        elif (
            next_min_elevation < y[i + 1] - tmin
            and next_min_elevation > y[i + 1] - tmax
        ):
            trench_depth[i + 1] = next_min_elevation
        ##case 3: min slope point is higher than min trenchdepth: set to tmin
        elif next_min_elevation >= y[i + 1] - tmin:
            trench_depth[i + 1] = y[i + 1] - tmin
    logger.debug("Final result: No pump needed")
    logger.debug(f"  Final trench depth: {trench_depth[-1]}")
    logger.debug(f"  Final elevation difference: {y[-1] - trench_depth[-1]}")
    return (False, y[-1] - trench_depth[-1], list(zip(x, trench_depth, strict=False)))
