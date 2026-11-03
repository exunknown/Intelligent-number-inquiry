"""洞察分析块的稳定拓扑排序。"""

from collections.abc import Iterable

from app.entities.insight import BlockDefinition


def topological_block_order(
    blocks: Iterable[BlockDefinition],
) -> tuple[BlockDefinition, ...]:
    """使用 Kahn 算法排序，显示顺序只在可执行项之间打破平局。"""

    definitions = tuple(blocks)
    by_id = {}
    original_indices = {}
    display_orders = {}
    for index, definition in enumerate(definitions):
        if definition.block_id in by_id:
            raise ValueError(f"duplicate block id: {definition.block_id}")
        by_id[definition.block_id] = definition
        original_indices[definition.block_id] = index
        display_orders[definition.block_id] = (
            definition.display_order if definition.display_order is not None else index
        )

    dependents = {block_id: [] for block_id in by_id}
    indegree = {}
    for definition in definitions:
        if len(definition.depends_on) != len(set(definition.depends_on)):
            raise ValueError(f"duplicate block dependency: {definition.block_id}")
        for dependency in definition.depends_on:
            if dependency not in by_id:
                raise ValueError(
                    f"unknown block dependency: {definition.block_id} -> {dependency}"
                )
            dependents[dependency].append(definition.block_id)
        indegree[definition.block_id] = len(definition.depends_on)

    def selection_key(block_id):
        return (
            display_orders[block_id],
            original_indices[block_id],
            block_id,
        )

    ready = {block_id for block_id, degree in indegree.items() if degree == 0}
    ordered = []
    while ready:
        block_id = min(ready, key=selection_key)
        ready.remove(block_id)
        ordered.append(by_id[block_id])
        for dependent in dependents[block_id]:
            indegree[dependent] -= 1
            if indegree[dependent] == 0:
                ready.add(dependent)

    if len(ordered) != len(definitions):
        raise ValueError("cyclic block dependency")
    return tuple(ordered)
