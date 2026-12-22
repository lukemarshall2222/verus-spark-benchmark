"""Solution-local call graphs used for Entry_Point attribution."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PackageElaboration:
    """Calls performed while elaborating one SPARK package."""

    package: str
    spec_file: str
    body_file: str | None = None
    spec_callees: tuple[str, ...] = ()
    body_callees: tuple[str, ...] = ()
    enclosing_node: str | None = None


@dataclass(frozen=True, slots=True)
class ModuleElaboration:
    """Calls performed by obligations outside Verus functions."""

    module: str
    callees: tuple[str, ...] = ()
    enclosing_node: str | None = None

    @property
    def node(self) -> str:
        return f"{self.module}::<module>"


@dataclass(frozen=True, slots=True, init=False)
class CallGraph:
    """A directed graph whose nodes all belong to one Solution_Version."""

    nodes: frozenset[str]
    edges: tuple[tuple[str, str], ...]
    package_files: tuple[tuple[str, str, str | None], ...]

    def __init__(
        self,
        nodes: Iterable[str],
        edges: Mapping[str, Iterable[str]] | Iterable[tuple[str, str]] = (),
        package_files: Iterable[tuple[str, str, str | None]] = (),
    ) -> None:
        node_set = frozenset(nodes)
        if isinstance(edges, Mapping):
            edge_set = {(source, target) for source, targets in edges.items() for target in targets}
        else:
            edge_set = set(edges)
        unknown = {node for edge in edge_set for node in edge if node not in node_set}
        if unknown:
            names = ", ".join(sorted(unknown))
            raise ValueError(f"call-graph edges reference nodes outside the Solution: {names}")
        object.__setattr__(self, "nodes", node_set)
        object.__setattr__(self, "edges", tuple(sorted(edge_set)))
        object.__setattr__(self, "package_files", tuple(sorted(package_files)))

    def descendants(self, start: str) -> frozenset[str]:
        """Return nodes reachable from *start*, excluding *start* itself."""

        successors: dict[str, set[str]] = {node: set() for node in self.nodes}
        for source, target in self.edges:
            successors[source].add(target)
        seen: set[str] = set()
        pending = list(successors.get(start, ()))
        while pending:
            node = pending.pop()
            if node in seen:
                continue
            seen.add(node)
            pending.extend(successors[node] - seen)
        seen.discard(start)
        return frozenset(seen)

    def attribution_node(self, enclosing_unit: str, file: str) -> str | None:
        """Map a Tool-reported enclosing unit to its graph node."""

        if enclosing_unit in self.nodes:
            return enclosing_unit
        for package, spec_file, body_file in self.package_files:
            if enclosing_unit != package:
                continue
            node = f"{package}'Elab_Spec" if file == spec_file else f"{package}'Elab_Body"
            if body_file is None and file != spec_file:
                return None
            return node if node in self.nodes else None
        return None


def _confirmation_e_values(confirmations: Mapping[str, object]) -> Mapping[str, object]:
    raw = confirmations.get("E", confirmations)
    if isinstance(raw, Mapping):
        return raw
    values = getattr(raw, "values", {})
    return values if isinstance(values, Mapping) else {}


def add_implicit_nodes(
    graph: CallGraph,
    packages: Iterable[PackageElaboration] = (),
    modules: Iterable[ModuleElaboration] = (),
    confirmations: Mapping[str, object] | None = None,
) -> CallGraph:
    """Add SPARK elaboration and confirmed Verus module-level nodes.

    Incoming edges are created only from the explicitly supplied enclosing
    Solution node. Library-level elaboration nodes consequently have no
    incoming edge from code outside the Solution.
    """

    nodes = set(graph.nodes)
    edges = set(graph.edges)
    package_files = list(graph.package_files)
    for package in packages:
        spec_node = f"{package.package}'Elab_Spec"
        body_node = f"{package.package}'Elab_Body"
        nodes.update((spec_node, body_node))
        edges.update((spec_node, callee) for callee in package.spec_callees)
        edges.update((body_node, callee) for callee in package.body_callees)
        if package.enclosing_node is not None:
            edges.add((package.enclosing_node, spec_node))
            edges.add((package.enclosing_node, body_node))
        package_files.append((package.package, package.spec_file, package.body_file))

    values = _confirmation_e_values(confirmations or {})
    if values.get("module_level_obligations") is True:
        for module in modules:
            nodes.add(module.node)
            edges.update((module.node, callee) for callee in module.callees)
            if module.enclosing_node is not None:
                edges.add((module.enclosing_node, module.node))

    return CallGraph(nodes, edges, package_files)
