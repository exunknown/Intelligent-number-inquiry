"""可加指标的结构贡献、异动贡献和对账计算。"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal


@dataclass(frozen=True)
class ContributionRow:
    member: str
    current: Decimal | None
    baseline: Decimal | None
    change: Decimal | None
    structure_share: Decimal | None
    net_change_share: Decimal | None
    status: Literal["present", "new", "lost", "missing"]


@dataclass(frozen=True)
class AttributionResult:
    rows: tuple[ContributionRow, ...]
    parent_current: Decimal
    parent_baseline: Decimal
    parent_change: Decimal
    current_reconciled: bool
    baseline_reconciled: bool
    reconciled: bool
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class StructureAttributionResult:
    rows: tuple[ContributionRow, ...]
    parent_current: Decimal
    current_reconciled: bool
    warnings: tuple[str, ...]


def supports_additive_attribution(aggregation_type: str) -> bool:
    """只有明确可加的聚合类型允许进入统一贡献公式。"""

    return aggregation_type in {"sum", "count"}


def calculate_additive_attribution(
    *,
    current: Mapping[str, Decimal],
    baseline: Mapping[str, Decimal],
    parent_current: Decimal,
    parent_baseline: Decimal,
    unmapped_current: Decimal = Decimal("0"),
    unmapped_baseline: Decimal = Decimal("0"),
    empty_member_policy: Literal["zero", "missing"] = "missing",
    current_complete: bool = False,
    baseline_complete: bool = False,
    epsilon: Decimal = Decimal("0.000001"),
) -> AttributionResult:
    """计算成员贡献并校验成员合计是否等于父级指标。"""

    members = sorted(set(current) | set(baseline))
    single_sided_members = {
        member for member in members if member not in current or member not in baseline
    }
    parent_change = parent_current - parent_baseline
    complete = current_complete and baseline_complete
    if not complete and empty_member_policy == "missing" and single_sided_members:
        rows = tuple(
            ContributionRow(
                member=member,
                current=current.get(member),
                baseline=baseline.get(member),
                change=None,
                structure_share=None,
                net_change_share=None,
                status="missing",
            )
            for member in members
        )
        return AttributionResult(
            rows=rows,
            parent_current=parent_current,
            parent_baseline=parent_baseline,
            parent_change=parent_change,
            current_reconciled=False,
            baseline_reconciled=False,
            reconciled=False,
            warnings=("期间数据不完整，不能将单边缺失补零。",),
        )

    current_values = {member: current.get(member, Decimal("0")) for member in members}
    baseline_values = {member: baseline.get(member, Decimal("0")) for member in members}
    show_net_share = abs(parent_change) > epsilon
    show_structure = (
        parent_current > 0
        and all(value >= 0 for value in current_values.values())
        and unmapped_current >= 0
    )
    rows = []
    for member in members:
        current_value = current_values[member]
        baseline_value = baseline_values[member]
        status = (
            "new"
            if member not in baseline
            else "lost"
            if member not in current
            else "present"
        )
        change = current_value - baseline_value
        rows.append(
            ContributionRow(
                member=member,
                current=current_value,
                baseline=baseline_value,
                change=change,
                structure_share=(
                    current_value / parent_current if show_structure else None
                ),
                net_change_share=change / parent_change if show_net_share else None,
                status=status,
            )
        )

    current_reconciled = (
        current_complete
        and abs(sum(current_values.values(), unmapped_current) - parent_current)
        <= epsilon
    )
    baseline_reconciled = (
        baseline_complete
        and abs(sum(baseline_values.values(), unmapped_baseline) - parent_baseline)
        <= epsilon
    )
    reconciled = current_reconciled and baseline_reconciled
    warnings = []
    if not show_net_share:
        warnings.append("总量基本持平，但内部可能存在正负贡献对冲。")
    if not reconciled:
        warnings.append("维度成员合计与父级指标不一致，当前层为部分证据。")
    return AttributionResult(
        rows=tuple(rows),
        parent_current=parent_current,
        parent_baseline=parent_baseline,
        parent_change=parent_change,
        current_reconciled=current_reconciled,
        baseline_reconciled=baseline_reconciled,
        reconciled=reconciled,
        warnings=tuple(warnings),
    )


def calculate_structure_contribution(
    *,
    current: Mapping[str, Decimal],
    parent_current: Decimal,
    unmapped_current: Decimal = Decimal("0"),
    complete: bool = False,
    epsilon: Decimal = Decimal("0.000001"),
) -> StructureAttributionResult:
    """只依据本期完整证据计算结构占比，不制造基期或变化值。"""

    show_share = (
        complete
        and parent_current > 0
        and all(value >= 0 for value in current.values())
        and unmapped_current >= 0
    )
    rows = tuple(
        ContributionRow(
            member=member,
            current=current[member],
            baseline=None,
            change=None,
            structure_share=(current[member] / parent_current if show_share else None),
            net_change_share=None,
            status="present",
        )
        for member in sorted(current)
    )
    current_reconciled = (
        complete
        and abs(sum(current.values(), unmapped_current) - parent_current) <= epsilon
    )
    return StructureAttributionResult(
        rows=rows,
        parent_current=parent_current,
        current_reconciled=current_reconciled,
        warnings=() if current_reconciled else ("本期结构证据不完整。",),
    )


def select_expansion_members(
    result: AttributionResult,
    limit: int = 1,
) -> tuple[str, ...]:
    """只在完整证据中选择绝对变化额最大的下钻成员。"""

    if not result.reconciled or limit <= 0:
        return ()
    candidates = [
        row for row in result.rows if row.change is not None and row.status != "missing"
    ]
    candidates.sort(key=lambda row: (-abs(row.change), row.member))
    return tuple(row.member for row in candidates[:limit])
