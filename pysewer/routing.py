# SPDX-FileCopyrightText: 2023 Helmholtz Centre for Environmental Research (UFZ)
# SPDX-License-Identifier: GPL-3.0-only

import itertools
import logging
import warnings
from collections.abc import Hashable

import networkx as nx
import numpy as np

from .helper import get_node_keys

logger = logging.getLogger(__name__)

NodeType = int | str | Hashable

NodeType_t = tuple[float, float]


def rsph_tree_fast(
    connection_graph: nx.Graph,
    sink: list[NodeType_t],
    from_type: str = "building",
) -> nx.DiGraph:
    """
    Returns the directed routed steiner tree that connects all terminal nodes to the sink using the repeated shortest path heuristic.

    Parameters:
    -----------
    connection_graph : nx.Graph
        The graph representing the sewer network.
    sink : List[Tuple[float, float]]
        The coordinates of the sink node.
    from_type : str, optional
        The type of the source nodes, by default "building".
    to_type : str, optional
        The type of the destination nodes, by default "wwtp".

    Returns:
    --------
    nx.DiGraph
        A directed graph representing the routed steiner tree that connects all terminal nodes to the sink.
    """
    sewer_graph = nx.DiGraph(nx.create_empty_copy(connection_graph))
    terminals = get_node_keys(connection_graph, field="node_type", value=from_type)
    # one sink node or a list of sink nodes
    sinks = list(sink) if isinstance(sink, list) else [sink]
    unrouted = []
    for terminal in terminals:
        # shortest path to the nearest reachable sink
        path, cost = None, None
        for s in sinks:
            try:
                p = nx.dijkstra_path(connection_graph, terminal, s, weight="weight")
            except (nx.NetworkXNoPath, nx.NodeNotFound):
                continue
            c = nx.path_weight(connection_graph, p, weight="weight")
            if cost is None or c < cost:
                path, cost = p, c
        if path is None:
            logger.debug("No path from building %s to a sink", terminal)
            unrouted.append(terminal)
            continue
        # add edges of path to sewer graph while keeping edge attributes
        nx.add_path(sewer_graph, path)
        for e in itertools.pairwise(path):
            data = connection_graph.get_edge_data(e[0], e[1])
            if connection_graph.is_multigraph():
                data = data[0]
            nx.set_edge_attributes(sewer_graph, {(e[0], e[1]): data})
    _report_unrouted(sewer_graph, unrouted, from_type, strict=False)
    return sewer_graph


class UnroutedTerminalsError(ValueError):
    """Raised by :func:`rsph_tree` with ``strict=True`` when terminals cannot reach a sink."""

    def __init__(self, unrouted):
        self.unrouted = list(unrouted)
        super().__init__(
            f"{len(self.unrouted)} terminal(s) cannot reach a sink: "
            f"{self.unrouted[:5]}{' ...' if len(self.unrouted) > 5 else ''}"
        )


def _report_unrouted(sewer_graph, unrouted, from_type, strict):
    """Store unrouted terminals in ``sewer_graph.graph`` and warn (or raise)."""
    unrouted = sorted(set(unrouted), key=str)
    sewer_graph.graph["unrouted_terminals"] = unrouted
    if not unrouted:
        return
    if strict:
        raise UnroutedTerminalsError(unrouted)
    warnings.warn(
        f"{len(unrouted)} {from_type} node(s) have no path to a sink and are not "
        f"connected; they are listed in graph['unrouted_terminals']: "
        f"{unrouted[:5]}{' ...' if len(unrouted) > 5 else ''}",
        stacklevel=3,
    )


def rsph_tree(
    connection_graph: nx.Graph,
    sinks: list[NodeType],
    from_type: str = "building",
    skip_nodes: list[NodeType] | None = None,
    *,
    strict: bool = False,
) -> nx.DiGraph:
    """
    Returns the directed routed steiner tree that connects all terminal nodes to the sink using the repeated shortest path heuristic.

    Parameters
    ----------
    connection_graph : nx.Graph
        The graph representing the sewer network.
    sinks : List[NodeType]
        The nodes representing the sinks in the sewer network.
    from_type : str, optional
        The type of the source nodes, by default "building".
    to_type : str, optional
        The type of the sink nodes, by default "wwtp".
    skip_nodes : List[NodeType], optional
        The nodes to skip in the routing, by default [].
    strict : bool, optional, keyword-only
        Raise :class:`UnroutedTerminalsError` (a ``ValueError``) if any terminal
        cannot reach a sink, by default False.

    Returns
    -------
    nx.DiGraph
        The directed routed steiner tree that connects all terminal nodes to the sink using the repeated shortest path heuristic.
        Terminals without a path to any sink stay in the graph as isolated
        nodes; they are listed in ``graph["unrouted_terminals"]`` (empty list
        if every terminal is connected) and a warning is issued.
    """
    # Create a new DiGraph with the same nodes and attributes as connection_graph
    if skip_nodes is None:
        skip_nodes = []
    sewer_graph = nx.DiGraph(nx.create_empty_copy(connection_graph))
    terminals = get_node_keys(connection_graph, field="node_type", value=from_type)
    terminals = [n for n in terminals if n not in skip_nodes]
    subgraph_nodes = list(set(sinks))  # Remove duplicates

    # Print number of weakly connected components
    wcc = list(nx.weakly_connected_components(connection_graph))
    logger.info("Weakly connected components: %d", len(wcc))

    # TODO: add virtual path, adressing the issue of multiple components in the graph slows down the computation, especially for larger networks. need to be tested
    # If there are multiple components, try to connect them
    # if len(wcc) > 1:
    #     print("Attempting to connect components...")
    #     for i in range(len(wcc) - 1):
    #         source = next(iter(wcc[i]))
    #         target = next(iter(wcc[i+1]))
    #         try:
    #             path = nx.shortest_path(connection_graph, source, target)
    #             nx.add_path(sewer_graph, path)
    #             print(f"Connected component {i} to {i+1}")
    #         except nx.NetworkXNoPath:
    #             print(f"No path found between components {i} and {i+1}.")
    # print(f"No path found between components {i} and {i+1}. Adding virtual path.")
    # add_virtual_path(sewer_graph, source, target)

    # Safeguard against sinks not being in the connection graph
    for sink in sinks:
        if sink not in connection_graph.nodes:
            raise ValueError(f"Sink {sink} not found in the connection graph.")

    # Handling single sink case
    if len(subgraph_nodes) == 1:
        subgraph_nodes = subgraph_nodes * 2

    # Keep the components that contain a sink; terminals elsewhere cannot be
    # routed and are reported instead of being dropped silently
    unrouted = []
    if not nx.is_weakly_connected(connection_graph):
        sink_set = set(sinks)
        keep = set().union(*(c for c in wcc if c & sink_set))
        connection_graph = connection_graph.subgraph(keep).copy()
        unrouted = [t for t in terminals if t not in keep]
        terminals = [t for t in terminals if t in keep]
        subgraph_nodes = [s for s in subgraph_nodes if s in keep]

    # Distances are only ever needed *from* terminals: one single-source
    # Dijkstra per terminal, kept as a float64 row (T x V x 8 bytes) instead of
    # all-pairs paths and lengths over every node (V^2 Python objects). The
    # numbers are the ones all_pairs_dijkstra_path_length returns (it calls the
    # same function per node), and the chosen path is recomputed with
    # nx.dijkstra_path, which returns the same path as the all-pairs run, so the
    # layout is identical to the all-pairs implementation (see
    # tests/test_rsph_memory.py).
    index, rows = _terminal_distance_rows(connection_graph, terminals)
    node_at = list(index)
    row_of = {t: r for r, t in enumerate(terminals)}
    in_tree = np.zeros(len(index), dtype=bool)
    in_tree[[index[n] for n in subgraph_nodes]] = True
    # best[r]: distance from terminal r to the nearest tree node so far
    best = rows[:, in_tree].min(axis=1) if rows.size else np.empty(0)

    logger.info("Terminals (buildings) to route: %d", len(terminals))

    while terminals:
        selected = _select_rsph_path(
            connection_graph, subgraph_nodes, terminals, row_of, rows, best, in_tree, index, node_at
        )
        if selected is None:
            logger.debug(
                "No remaining terminal can reach the tree; %d left unrouted", len(terminals)
            )
            unrouted.extend(terminals)
            break  # exit the loop if no viable terminal is found
        path = selected

        # Add edges of path to sewer graph while keeping edge attributes
        # and propagate sink node in sewer graph attributes (edges and nodes)
        nx.add_path(sewer_graph, path)

        edgesinpath = itertools.pairwise(path)
        for edge in edgesinpath:
            attrs = dict(connection_graph.get_edge_data(edge[0], edge[1])[0])
            path_dest_node = path[-1]
            try:
                sink_node = str(sewer_graph.nodes(data=True)[path_dest_node]["sink_coords"])
            except KeyError:
                sink_node = path_dest_node

            attrs["sink_coords"] = str(sink_node)
            nx.set_node_attributes(
                sewer_graph,
                {edge_node: {"sink_coords": str(sink_node)} for edge_node in edge}
            )
            nx.set_edge_attributes(
                sewer_graph, {(edge[0], edge[1]): attrs},
            )
        subgraph_nodes.extend(path[1:-1])
        subgraph_nodes = list(set(subgraph_nodes))  # Remove duplicates
        new_nodes = [index[n] for n in path[1:-1]]
        if new_nodes:
            in_tree[new_nodes] = True
            np.minimum(best, rows[:, new_nodes].min(axis=1), out=best)
        terminals.remove(path[0])

    logger.info(
        "Sewer graph: %d nodes, %d edges",
        sewer_graph.number_of_nodes(),
        sewer_graph.number_of_edges(),
    )

    _report_unrouted(sewer_graph, unrouted, from_type, strict)
    sewer_graph.graph["router"] = {"name": "rsph", "objective": tree_cost(sewer_graph)}
    return sewer_graph


def tree_cost(tree: nx.DiGraph, weight: str = "weight") -> float:
    """Sum of the edge ``weight`` of a routed tree (missing weights count as 1)."""
    return float(sum(d.get(weight, 1) for _, _, d in tree.edges(data=True)))


def tree_from_arcs(
    connection_graph: nx.Graph,
    sinks: list[NodeType],
    arcs,
    *,
    weight: str = "weight",
    from_type: str = "building",
    unrouted=(),
) -> nx.DiGraph:
    """
    Build the sewer graph that :func:`rsph_tree` would return for given arcs.

    Use it to turn the arcs of an external router (for example a Steiner
    solver) into a tree that the design step accepts.

    Parameters
    ----------
    connection_graph : nx.Graph
        The connection graph (usually a ``MultiDiGraph``).
    sinks : list
        The sink nodes. Each arc gets the ``sink_coords`` of the sink that its
        downstream path reaches.
    arcs : iterable of (u, v)
        Arcs that point downstream, from the buildings towards a sink. Of
        parallel edges, the one with the lowest ``weight`` is used.
    weight : str, optional
        The edge attribute that selects among parallel edges.
    from_type : str, optional
        The ``node_type`` of the terminals, by default "building".
    unrouted : iterable, optional
        Terminals that are known to have no path to a sink. They are not
        required to be in the tree and go to ``graph["unrouted_terminals"]``.

    Returns
    -------
    nx.DiGraph
        The tree, with all nodes of the connection graph.

    Raises
    ------
    ValueError
        If an arc is not in the connection graph, or the arcs do not form an
        in-forest that ends at the sinks and reaches every routed terminal.
    """
    tree = nx.DiGraph(nx.create_empty_copy(connection_graph))
    multi = connection_graph.is_multigraph()
    for u, v in arcs:
        if not connection_graph.has_edge(u, v):
            raise ValueError(f"arc {u} -> {v} is not in the connection graph")
        if multi:
            data = min(connection_graph[u][v].values(), key=lambda d: d.get(weight, 1))
        else:
            data = connection_graph[u][v]
        tree.add_edge(u, v, **dict(data))
    check_tree(connection_graph, sinks, tree, from_type=from_type, unrouted=unrouted)
    # Label each node with the end of its downstream path (a sink)
    outlet: dict = {}
    for node in tree.nodes:
        if tree.degree(node) == 0 or node in outlet:
            continue
        path = [node]
        while path[-1] not in outlet and tree.out_degree(path[-1]):
            path.append(next(iter(tree.successors(path[-1]))))
        end = outlet.get(path[-1], path[-1])
        for n in path:
            outlet[n] = end
    for node, end in outlet.items():
        tree.nodes[node]["sink_coords"] = str(end)
        for _, _, d in tree.out_edges(node, data=True):
            d["sink_coords"] = str(end)
    tree.graph["unrouted_terminals"] = sorted(set(unrouted), key=str)
    return tree


def check_tree(
    connection_graph: nx.Graph,
    sinks: list[NodeType],
    tree: nx.DiGraph,
    *,
    from_type: str = "building",
    unrouted=(),
) -> None:
    """
    Check that ``tree`` is an in-forest that drains into the sinks.

    Every node has at most one outgoing edge, there is no cycle, every node
    without an outgoing edge is a sink, every node without an incoming edge
    is a terminal of ``from_type`` (no branch serves nothing), and every
    terminal that is not in ``unrouted`` is in the tree.

    Raises
    ------
    ValueError
        If one of the conditions does not hold.
    """
    sink_set = set(sinks)
    T = tree.edge_subgraph(tree.edges)
    split = [n for n in T if T.out_degree(n) > 1]
    if split:
        raise ValueError(f"{len(split)} node(s) have more than one outgoing edge: {split[:3]}")
    if not nx.is_directed_acyclic_graph(T):
        raise ValueError("the arcs contain a cycle")
    ends = [n for n in T if T.out_degree(n) == 0 and n not in sink_set]
    if ends:
        raise ValueError(f"{len(ends)} path(s) end at a node that is not a sink: {ends[:3]}")
    terminals = set(get_node_keys(connection_graph, field="node_type", value=from_type))
    idle = [n for n in T if T.in_degree(n) == 0 and n not in terminals]
    if idle:
        raise ValueError(f"{len(idle)} branch(es) serve no {from_type} node: {idle[:3]}")
    missing = terminals - set(T) - set(unrouted) - sink_set
    if missing:
        raise ValueError(f"the arcs do not reach {len(missing)} {from_type} node(s)")


def _terminal_distance_rows(connection_graph, terminals, weight="weight"):
    """``(index, rows)``: node -> column, and the shortest-path length from each
    terminal (row, in ``terminals`` order) to every node (``inf`` = unreachable)."""
    index = {n: i for i, n in enumerate(connection_graph.nodes)}
    rows = np.full((len(terminals), len(index)), np.inf)
    for r, terminal in enumerate(terminals):
        lengths = nx.single_source_dijkstra_path_length(connection_graph, terminal, weight=weight)
        rows[r, [index[n] for n in lengths]] = list(lengths.values())
    return index, rows


def _select_rsph_path(
    connection_graph, subgraph_nodes, terminals, row_of, rows, best, in_tree, index, node_at
):
    """Next RSPH path, with the tie-breaks of :func:`find_rsph_path`: the first
    terminal (in ``terminals`` order) with the smallest distance to the tree, to
    the first tree node (in ``subgraph_nodes`` order) at that distance. ``None``
    when no terminal reaches the tree."""
    distances = best[[row_of[t] for t in terminals]]
    if not np.isfinite(distances).any():
        return None
    k = int(np.argmin(distances))  # first occurrence of the minimum
    terminal, min_dist = terminals[k], distances[k]
    row = rows[row_of[terminal]]
    at_min = np.flatnonzero((row == min_dist) & in_tree)
    if len(at_min) == 1:  # the usual case: no tie, no scan
        tree_node = node_at[int(at_min[0])]
    else:
        columns = set(at_min.tolist())
        tree_node = next(n for n in subgraph_nodes if index[n] in columns)
    return nx.dijkstra_path(connection_graph, terminal, tree_node, weight="weight")


def find_rsph_path(
    connection_graph: nx.Graph,
    subgraph_nodes: list[NodeType],
    terminals: list[NodeType],
    all_paths: dict,
    all_lengths: dict,
) -> list[NodeType]:
    # (distance, terminal, tree node) per terminal that reaches the tree;
    # terminals that reach no tree node are skipped without shifting the others
    candidates = []
    for terminal in terminals:
        distances = [
            all_lengths[terminal][node]
            for node in subgraph_nodes
            if node in all_lengths[terminal]
        ]
        if not distances:
            continue  # Skip this terminal if no valid distances are found

        min_dist = min(distances)
        tree_node = subgraph_nodes[
            subgraph_nodes.index(
                next(
                    node
                    for node in subgraph_nodes
                    if node in all_lengths[terminal]
                    and all_lengths[terminal][node] == min_dist
                )
            )
        ]
        candidates.append((min_dist, terminal, tree_node))

    if not candidates:
        raise ValueError(
            f"No viable terminal found to connect to the subgraph nodes: {subgraph_nodes}."
        )
    # first terminal with the smallest distance (same tie-break as before)
    _, closest_terminal, tree_node = min(candidates, key=lambda c: c[0])

    if tree_node not in all_paths[closest_terminal]:
        raise ValueError(
            f"No recorded path from {closest_terminal} to {tree_node} in the all_paths dictionary."
        )
    return all_paths[closest_terminal][tree_node]


# def add_virtual_path(graph: nx.DiGraph, source: Tuple, target: Tuple) -> None:
#     """
#     Adds a virtual path between two nodes in the graph.
#     """
#     midpoint = ((source[0] + target[0]) / 2, (source[1] + target[1]) / 2)
#     graph.add_edge(source, midpoint, virtual=True, weight=1000)  # High weight for virtual edges
#     graph.add_edge(midpoint, target, virtual=True, weight=1000)
#     print(f"Added virtual path between {source} and {target}")
