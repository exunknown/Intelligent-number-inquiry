"""独立洞察报告编排，不经过智能问数图或 HTTP 接口。"""

import asyncio
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from time import perf_counter

from app.conf.app_config import InsightReportConfig, app_config
from app.core.log import logger
from app.core.query_errors import QueryExecutionError
from app.core.query_metrics import QueryMetrics, get_query_metrics
from app.core.resource_governance import RequestBudget
from app.entities.auth import QueryPrincipal
from app.entities.insight import (
    AnalysisBlock,
    Evidence,
    InsightQueryBudget,
)
from app.entities.insight_report import (
    CompletedInsightReport,
    InsightReportRequest,
    InsightReportWriter,
)
from app.entities.metric_execution import MetricExecutionRequest, MetricExecutionResult
from app.entities.metric_query import MetricFilter
from app.services.insight_attribution import (
    AttributionResult,
    StructureAttributionResult,
    calculate_additive_attribution,
    calculate_structure_contribution,
    select_expansion_members,
)
from app.services.insight_claim_validator import _number_literals
from app.services.insight_evidence import EvidenceRegistry, query_fingerprint
from app.services.insight_fact_registry import (
    FactRegistry,
    evidence_period_sources,
    percentage_display,
    source_period_metadata,
)
from app.services.insight_plan_scheduler import topological_block_order
from app.services.insight_query_planner import (
    build_period_query,
    build_trend_query,
    next_drill_dimension,
)
from app.services.semantic_model_release_adapter import _cube_member

_TERMINAL_TYPES = {"report_result", "error", "cancelled"}


def _progress(step: str, status: str) -> dict:
    return {"type": "progress", "step": step, "status": status}


def _public_error(error: QueryExecutionError) -> dict:
    return {
        "type": "error",
        "code": error.code,
        "message": error.message,
        "retryable": error.retryable,
    }


def _decimal(value) -> Decimal:
    if value is None:
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _required_total(rows, metric_member) -> Decimal:
    """主指标总量无行或为 NULL 时属于缺失，不得转换为零。"""

    if not rows or rows[0].get(metric_member) is None:
        raise QueryExecutionError(
            "insight_metric_value_missing",
            "主指标结果缺失，无法建立洞察证据",
            False,
        )
    return _decimal(rows[0][metric_member])


def _decimal_text(value: Decimal | None) -> str | None:
    return format(value, "f") if value is not None else None


def _refresh_completeness(evidence, registered, *, truncated, has_null_metric):
    """查询截断或指标值为 NULL 的原始证据登记为不完整。"""

    if not truncated and not has_null_metric:
        return registered
    updated = replace(registered, complete=False)
    evidence[updated.evidence_id] = updated
    return updated


def _json_safe(value):
    if isinstance(value, Decimal):
        return _decimal_text(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _derived_literals(value) -> set[str]:
    literals = set()
    if isinstance(value, dict):
        for item in value.values():
            literals |= _derived_literals(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            literals |= _derived_literals(item)
    elif isinstance(value, Decimal):
        literals.add(_decimal_text(value))
    elif isinstance(value, str):
        literals.update(_number_literals(value))
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        literals.add(str(value))
    return literals


def _contribution_literals(rows) -> set[str]:
    literals = _derived_literals(rows)
    for row in rows:
        for field_name in ("structure_share", "net_change_share", "change_rate"):
            value = row.get(field_name)
            if value is not None:
                literals.add(_decimal_text(_decimal(value) * 100) + "%")
    return literals


def _unique(values: Sequence[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(values))


def _filter_binding(item: MetricFilter) -> dict:
    result = {"member": item.member, "operator": item.operator}
    if item.values is not None:
        result["values"] = list(item.values)
    return result


def _single_period_source(evidence, period):
    sources = evidence_period_sources(evidence, period)
    if len(sources) != 1:
        raise ValueError(f"ambiguous {period} evidence sources for fact registration")
    return sources[0]


def _period_from_source(source, kind):
    period = {"kind": kind}
    time_range = source.bindings.get("time_range") or {}
    for key in ("start", "end"):
        if time_range.get(key) is not None:
            period[key] = str(time_range[key])
    if period.get("start") and period.get("end"):
        label = f"{period['start']}至{period['end']}"
    else:
        label = source.bindings.get("period_label") or kind
    period["label"] = str(label)
    period.update(source_period_metadata((source,)))
    return period


def _comparison_period(current, baseline):
    period = {
        "kind": "comparison",
        "current": current,
        "baseline": baseline,
        "label": f"{current['label']} 对比 {baseline['label']}",
    }
    for key in ("start", "end"):
        if key in current:
            period[key] = current[key]
    for key in ("source_scopes", "time_ranges", "query_fingerprints"):
        period[key] = {
            **current.get(key, {}),
            **baseline.get(key, {}),
        }
    return period


def _fact_filters(source):
    filters = []
    for item in (
        *source.bindings.get("filters", ()),
        *source.bindings.get("parent_filters", ()),
    ):
        normalized = _json_safe(item)
        if normalized not in filters:
            filters.append(normalized)
    return tuple(filters)


def _projected_fact_member(breakdown, rows, row_index, top_n):
    real_count = min(top_n, len(breakdown.result.rows))
    has_remainder = len(breakdown.result.rows) > top_n
    member = rows[row_index]["member"]
    if row_index < real_count:
        return member, None
    if has_remainder and row_index == real_count:
        return "其他（Top N 余量）", "other"
    return "未映射（空维度成员）", "unmapped"


def _fact_dimension_path(breakdown, member, synthetic):
    path = []
    for item in breakdown.parent_filters:
        if item.operator == "equals" and item.values and len(item.values) == 1:
            path.append({"member": item.member, "value": str(item.values[0])})
    current = {"member": breakdown.dimension, "value": member}
    if synthetic is not None:
        current["synthetic"] = synthetic
    path.append(current)
    return tuple(path)


def _register_breakdown_facts(
    *,
    facts,
    derived_evidence,
    breakdown,
    rows,
    block_type,
    top_n,
    state,
):
    """按展示行登记完整对账事实，不从不完整证据制造肯定归因。"""

    current_source = _single_period_source(derived_evidence, "current")
    baseline_source = (
        None
        if block_type == "structure_contribution"
        else _single_period_source(derived_evidence, "baseline")
    )
    current_period = _period_from_source(current_source, "current")
    baseline_period = (
        None
        if baseline_source is None
        else _period_from_source(baseline_source, "baseline")
    )
    comparison_period = (
        None
        if baseline_period is None
        else _comparison_period(current_period, baseline_period)
    )
    metric_member = current_source.bindings.get("metric_member")
    if metric_member is None or state.totals is None:
        return
    for row_index, row in enumerate(rows):
        member, synthetic = _projected_fact_member(
            breakdown,
            rows,
            row_index,
            top_n,
        )
        dimension_path = _fact_dimension_path(breakdown, member, synthetic)
        if block_type == "structure_contribution":
            share = row.get("structure_share")
            if share is None:
                continue
            value = _decimal_text(_decimal(share))
            facts.register(
                evidence_id=derived_evidence.evidence_id,
                metric_member=metric_member,
                value_kind="structure_share",
                value=value,
                display_literals=(percentage_display(_decimal(share)),),
                period=current_period,
                filters=_fact_filters(current_source),
                dimension_path=dimension_path,
                member=member,
                source_fact_ids=(state.totals.fact_ids[0],),
            )
            continue
        if any(row.get(key) is None for key in ("current", "baseline", "change")):
            continue
        current_fact = facts.register(
            evidence_id=derived_evidence.evidence_id,
            metric_member=metric_member,
            value_kind="current",
            value=_decimal_text(_decimal(row["current"])),
            display_literals=(_decimal_text(_decimal(row["current"])),),
            period=current_period,
            filters=_fact_filters(current_source),
            dimension_path=dimension_path,
            member=member,
        )
        baseline_fact = facts.register(
            evidence_id=derived_evidence.evidence_id,
            metric_member=metric_member,
            value_kind="baseline",
            value=_decimal_text(_decimal(row["baseline"])),
            display_literals=(_decimal_text(_decimal(row["baseline"])),),
            period=baseline_period,
            filters=_fact_filters(baseline_source),
            dimension_path=dimension_path,
            member=member,
        )
        change_fact = facts.register(
            evidence_id=derived_evidence.evidence_id,
            metric_member=metric_member,
            value_kind="change",
            value=_decimal_text(_decimal(row["change"])),
            display_literals=(_decimal_text(_decimal(row["change"])),),
            period=comparison_period,
            filters=_fact_filters(current_source),
            dimension_path=dimension_path,
            member=member,
            source_fact_ids=(current_fact.fact_id, baseline_fact.fact_id),
        )
        share = row.get("net_change_share")
        if share is None:
            continue
        facts.register(
            evidence_id=derived_evidence.evidence_id,
            metric_member=metric_member,
            value_kind="net_change_share",
            value=_decimal_text(_decimal(share)),
            display_literals=(percentage_display(_decimal(share)),),
            period=comparison_period,
            filters=_fact_filters(current_source),
            dimension_path=dimension_path,
            member=member,
            source_fact_ids=(change_fact.fact_id, state.totals.fact_ids[2]),
        )


@dataclass(slots=True)
class _Totals:
    current: Decimal
    baseline: Decimal
    change: Decimal
    change_rate: Decimal | None
    evidence_refs: tuple[str, ...]
    fact_ids: tuple[str, ...]


@dataclass(slots=True)
class _Breakdown:
    dimension: str
    path: tuple[str, ...]
    parent_filters: tuple[MetricFilter, ...]
    result: AttributionResult | StructureAttributionResult
    unmapped_current: Decimal
    unmapped_baseline: Decimal
    truncated: bool
    evidence_refs: tuple[str, ...]


@dataclass(slots=True)
class _NumericState:
    totals: _Totals | None = None
    breakdowns: dict[tuple[str, tuple[MetricFilter, ...]], _Breakdown] = field(
        default_factory=dict
    )
    audit_sequence: int = 0
    attribution_failed: bool = False
    loading_totals: bool = False
    execution_cache: dict[str, asyncio.Future[MetricExecutionResult]] = field(
        default_factory=dict
    )
    execution_cache_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class InsightReportService:
    def __init__(
        self,
        *,
        semantic_model_repository,
        template_provider,
        metric_execution,
        graph_evidence_service=None,
        narrative_service=None,
        config: InsightReportConfig | None = None,
        query_audit_service=None,
        report_writer: InsightReportWriter | None = None,
        metrics: QueryMetrics | None = None,
    ):
        self.semantic_model_repository = semantic_model_repository
        self.template_provider = template_provider
        self.metric_execution = metric_execution
        self.graph_evidence_service = graph_evidence_service
        self.narrative_service = narrative_service
        self.config = config or app_config.insight_report
        self.query_audit_service = query_audit_service
        self.report_writer = report_writer
        self.metrics = metrics or get_query_metrics()
        self._cube_semaphore = asyncio.Semaphore(self.config.max_cube_concurrency)

    async def generate(
        self,
        request: InsightReportRequest,
        principal: QueryPrincipal,
        request_id: str,
    ) -> AsyncIterator[dict]:
        started_at = perf_counter()
        outcome = "error"
        error_code = None
        terminal_sent = False
        try:
            if request.save_report and self.report_writer is None:
                error = QueryExecutionError(
                    "insight_report_store_unavailable",
                    "报告存储尚未启用",
                    False,
                )
                error_code = error.code
                terminal_sent = True
                yield _public_error(error)
                return
            async for event in self._generate_events(request, principal, request_id):
                event_type = event.get("type")
                if event_type in _TERMINAL_TYPES:
                    if terminal_sent:
                        continue
                    terminal_sent = True
                    if event_type == "report_result":
                        outcome = (
                            "success"
                            if event.get("status") == "completed"
                            else "partial"
                        )
                    elif event_type == "error":
                        outcome = "error"
                        error_code = event.get("code")
                yield event
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except QueryExecutionError as error:
            outcome = "error"
            error_code = error.code
            if not terminal_sent:
                terminal_sent = True
                yield _public_error(error)
        except Exception:
            outcome = "error"
            error_code = "internal_error"
            logger.error("Unexpected insight report error")
            if not terminal_sent:
                terminal_sent = True
                yield {
                    "type": "error",
                    "code": "internal_error",
                    "message": "洞察报告生成失败，请稍后重试",
                    "retryable": False,
                }
        finally:
            self.metrics.record_request(
                duration_ms=max(0, round((perf_counter() - started_at) * 1000)),
                outcome=outcome,
                route="insight",
                error_code=error_code,
            )

    async def _load_semantic_context(self):
        try:
            snapshot = await self.semantic_model_repository.get_active_snapshot()
        except Exception as error:
            raise QueryExecutionError(
                "insight_semantic_snapshot_unavailable",
                "当前语义模型快照不可用",
                True,
            ) from error
        if snapshot is None:
            raise QueryExecutionError(
                "insight_semantic_snapshot_unavailable",
                "当前语义模型快照不可用",
                True,
            )
        catalog = {
            member.qualified_name: _cube_member(member) for member in snapshot.members
        }
        return snapshot, catalog

    async def _generate_events(self, request, principal, request_id):
        yield _progress("加载洞察分析计划", "running")
        snapshot, catalog = await self._load_semantic_context()
        try:
            plan = await self.template_provider.resolve(
                request,
                snapshot,
                principal.permissions,
            )
            ordered_definitions = topological_block_order(plan.blocks)
        except QueryExecutionError:
            raise
        except ValueError as error:
            raise QueryExecutionError(
                "insight_analysis_plan_invalid",
                str(error),
                False,
            ) from error
        budget = RequestBudget.from_timeout(
            self.config.request_timeout_seconds,
            max_llm_calls=self.config.max_llm_calls,
        )
        query_budget = InsightQueryBudget(
            min(plan.max_queries, self.config.max_queries),
            min(plan.max_members, self.config.max_members),
        )
        yield _progress("加载洞察分析计划", "success")

        evidence = EvidenceRegistry()
        facts = FactRegistry()
        state = _NumericState()
        completed = {}
        display_positions = {
            definition.block_id: position
            for position, definition in enumerate(plan.blocks)
        }
        for definition in ordered_definitions:
            block = self._dependency_error_block(definition, completed)
            if block is None:
                try:
                    block = await self._execute_definition(
                        definition,
                        completed=completed,
                        plan=plan,
                        principal=principal,
                        catalog=catalog,
                        snapshot=snapshot,
                        budget=budget,
                        query_budget=query_budget,
                        state=state,
                        evidence=evidence,
                        facts=facts,
                        root_request_id=request_id,
                    )
                except Exception as error:
                    if state.loading_totals:
                        raise
                    block = self._degraded_block(definition, error, state)
            if block is None:
                continue
            display_order = (
                definition.display_order
                if definition.display_order is not None
                else display_positions[definition.block_id]
            )
            block = replace(block, display_order=display_order)
            completed[definition.block_id] = block
            yield block.to_event()

        completed_blocks = sorted(
            completed.values(),
            key=lambda block: block.display_order,
        )
        partial = any(block.status != "success" for block in completed_blocks)
        status = "partial" if partial else "completed"
        graph_block = next(
            (
                block
                for block in completed_blocks
                if block.block_type == "knowledge_graph_context"
            ),
            None,
        )
        graph_snapshot_version = (
            graph_block.data.get("graph_snapshot_version")
            if graph_block is not None
            else None
        )
        report_id, save_warning = await self._save_if_requested(
            request=request,
            principal=principal,
            request_id=request_id,
            plan=plan,
            blocks=completed_blocks,
            status=status,
            metadata_release_version=snapshot.release_version,
            graph_snapshot_version=graph_snapshot_version,
        )
        if save_warning is not None:
            status = "partial"
        yield {
            "type": "report_result",
            "report_id": report_id,
            "status": status,
            "warnings": [
                *(warning for block in completed_blocks for warning in block.warnings),
                *([save_warning] if save_warning else []),
            ],
        }

    async def _run_query(
        self,
        *,
        decision,
        principal,
        snapshot,
        budget,
        query_budget,
        state,
        root_request_id,
        block_id,
        depth,
        dimension_path,
    ):
        if decision.status != "matched" or decision.cube_query is None:
            raise QueryExecutionError(
                "insight_metric_evidence_unavailable",
                "洞察派生查询未能匹配语义模型",
                False,
            )
        fingerprint = query_fingerprint(
            decision.cube_query,
            principal,
            snapshot.release_version,
        )
        async with state.execution_cache_lock:
            pending = state.execution_cache.get(fingerprint)
            if pending is None:
                pending = asyncio.get_running_loop().create_future()
                state.execution_cache[fingerprint] = pending
                owner = True
            else:
                owner = False
        if not owner:
            return await asyncio.shield(pending)
        try:
            execution = await self._execute_uncached_query(
                decision=decision,
                principal=principal,
                snapshot=snapshot,
                budget=budget,
                query_budget=query_budget,
                state=state,
                root_request_id=root_request_id,
                block_id=block_id,
                depth=depth,
                dimension_path=dimension_path,
            )
        except asyncio.CancelledError:
            async with state.execution_cache_lock:
                if state.execution_cache.get(fingerprint) is pending:
                    del state.execution_cache[fingerprint]
            pending.cancel()
            raise
        except Exception as error:
            async with state.execution_cache_lock:
                if state.execution_cache.get(fingerprint) is pending:
                    del state.execution_cache[fingerprint]
            if not pending.done():
                pending.set_exception(error)
                pending.exception()
            raise
        pending.set_result(execution)
        return execution

    async def _execute_uncached_query(
        self,
        *,
        decision,
        principal,
        snapshot,
        budget,
        query_budget,
        state,
        root_request_id,
        block_id,
        depth,
        dimension_path,
    ):
        state.audit_sequence += 1
        sequence = state.audit_sequence
        started_at = perf_counter()
        try:
            query_budget.consume_query()
            async with self._cube_semaphore:
                execution = await self.metric_execution.execute(
                    MetricExecutionRequest(
                        cube_query=decision.cube_query,
                        principal=principal,
                        metadata_release_version=snapshot.release_version,
                        cacheable=True,
                        budget=budget,
                    )
                )
            query_budget.consume_members(len(execution.data))
            if not execution.verified:
                raise QueryExecutionError(
                    "insight_metric_evidence_unavailable",
                    "指标结果未通过验证，不能作为洞察证据",
                    False,
                )
        except Exception as error:
            error_code = (
                error.code
                if isinstance(error, QueryExecutionError)
                else "internal_error"
            )
            if isinstance(error, ValueError) and "budget exhausted" in str(error):
                error_code = "insight_query_budget_exhausted"
                error = QueryExecutionError(
                    error_code,
                    (
                        "洞察维度成员预算已用尽"
                        if "member budget" in str(error)
                        else "洞察查询次数预算已用尽"
                    ),
                    False,
                )
            if self.query_audit_service is not None:
                await self.query_audit_service.record(
                    root_request_id=root_request_id,
                    sequence=sequence,
                    principal=principal,
                    decision=decision,
                    execution=MetricExecutionResult(
                        data=[],
                        cube_query=decision.cube_query,
                        verified=False,
                    ),
                    insight_context={
                        "root_request_id": root_request_id,
                        "parent_request_id": root_request_id,
                        "block_id": block_id,
                        "depth": depth,
                        "dimension_path": list(dimension_path),
                    },
                    outcome="error",
                    error_code=error_code,
                    duration_ms=round((perf_counter() - started_at) * 1000),
                    metadata_release_version=snapshot.release_version,
                )
            raise error
        if self.query_audit_service is not None:
            await self.query_audit_service.record(
                root_request_id=root_request_id,
                sequence=sequence,
                principal=principal,
                decision=decision,
                execution=execution,
                insight_context={
                    "root_request_id": root_request_id,
                    "parent_request_id": root_request_id,
                    "block_id": block_id,
                    "depth": depth,
                    "dimension_path": list(dimension_path),
                },
                outcome="success",
                duration_ms=round((perf_counter() - started_at) * 1000),
                metadata_release_version=snapshot.release_version,
            )
        return execution

    async def _ensure_totals(
        self,
        *,
        plan,
        principal,
        catalog,
        snapshot,
        budget,
        query_budget,
        state,
        evidence,
        facts,
        root_request_id,
        block_id,
    ) -> _Totals:
        if state.totals is not None:
            return state.totals
        state.loading_totals = True
        decisions = {
            period: build_period_query(plan, period, catalog)
            for period in ("current", "comparison")
        }
        current_execution, comparison_execution = await asyncio.gather(
            *(
                self._run_query(
                    decision=decisions[period],
                    principal=principal,
                    snapshot=snapshot,
                    budget=budget,
                    query_budget=query_budget,
                    state=state,
                    root_request_id=root_request_id,
                    block_id=block_id,
                    depth=0,
                    dimension_path=(),
                )
                for period in ("current", "comparison")
            )
        )
        current = _required_total(current_execution.data, plan.metric_member)
        baseline = _required_total(comparison_execution.data, plan.metric_member)
        change = current - baseline
        change_rate = change / baseline if baseline != 0 else None
        current_evidence = evidence.bind_metric(
            decisions["current"],
            current_execution,
            principal,
            snapshot,
            number_literals={
                _decimal_text(current),
                plan.variables.current_period.start,
                plan.variables.current_period.end,
            },
            binding={"period": "current"},
        )
        comparison_evidence = evidence.bind_metric(
            decisions["comparison"],
            comparison_execution,
            principal,
            snapshot,
            number_literals={
                _decimal_text(baseline),
                plan.variables.comparison_period.start,
                plan.variables.comparison_period.end,
            },
            binding={"period": "comparison"},
        )
        derived_literals = {
            _decimal_text(current),
            _decimal_text(baseline),
            _decimal_text(change),
        }
        if change_rate is not None:
            derived_literals.add(_decimal_text(change_rate))
            derived_literals.add(_decimal_text(change_rate * 100) + "%")
        derived_evidence = evidence.bind(
            Evidence(
                evidence_id="",
                source="metric",
                verified=True,
                payload={
                    "current": _decimal_text(current),
                    "baseline": _decimal_text(baseline),
                    "change": _decimal_text(change),
                    "change_rate": _decimal_text(change_rate),
                    "number_literals": derived_literals,
                },
                metadata_release_version=snapshot.release_version,
            ),
            parent_evidence_ids=(
                current_evidence.evidence_id,
                comparison_evidence.evidence_id,
            ),
            binding={
                "metric_member": plan.metric_member,
                "period": "change",
                "dimension_path": [],
            },
        )
        current_source = _single_period_source(current_evidence, "current")
        baseline_source = _single_period_source(comparison_evidence, "baseline")
        current_period = _period_from_source(current_source, "current")
        baseline_period = _period_from_source(baseline_source, "baseline")
        current_fact = facts.register(
            evidence_id=current_evidence.evidence_id,
            metric_member=plan.metric_member,
            value_kind="current",
            value=_decimal_text(current),
            display_literals=(_decimal_text(current),),
            period=current_period,
            filters=_fact_filters(current_source),
            dimension_path=(),
            member=None,
        )
        baseline_fact = facts.register(
            evidence_id=comparison_evidence.evidence_id,
            metric_member=plan.metric_member,
            value_kind="baseline",
            value=_decimal_text(baseline),
            display_literals=(_decimal_text(baseline),),
            period=baseline_period,
            filters=_fact_filters(baseline_source),
            dimension_path=(),
            member=None,
        )
        derived_current_source = _single_period_source(derived_evidence, "current")
        derived_baseline_source = _single_period_source(derived_evidence, "baseline")
        change_period = _comparison_period(
            _period_from_source(derived_current_source, "current"),
            _period_from_source(derived_baseline_source, "baseline"),
        )
        change_fact = facts.register(
            evidence_id=derived_evidence.evidence_id,
            metric_member=plan.metric_member,
            value_kind="change",
            value=_decimal_text(change),
            display_literals=(_decimal_text(change),),
            period=change_period,
            filters=_fact_filters(derived_current_source),
            dimension_path=(),
            member=None,
            source_fact_ids=(current_fact.fact_id, baseline_fact.fact_id),
        )
        fact_ids = [current_fact.fact_id, baseline_fact.fact_id, change_fact.fact_id]
        if change_rate is not None:
            rate_fact = facts.register(
                evidence_id=derived_evidence.evidence_id,
                metric_member=plan.metric_member,
                value_kind="change_rate",
                value=_decimal_text(change_rate),
                display_literals=(percentage_display(change_rate),),
                period=change_period,
                filters=_fact_filters(derived_current_source),
                dimension_path=(),
                member=None,
                source_fact_ids=(change_fact.fact_id, baseline_fact.fact_id),
            )
            fact_ids.append(rate_fact.fact_id)
        state.totals = _Totals(
            current=current,
            baseline=baseline,
            change=change,
            change_rate=change_rate,
            evidence_refs=(
                current_evidence.evidence_id,
                comparison_evidence.evidence_id,
                derived_evidence.evidence_id,
            ),
            fact_ids=tuple(fact_ids),
        )
        state.loading_totals = False
        return state.totals

    async def _trend_block(
        self,
        definition,
        *,
        plan,
        principal,
        catalog,
        snapshot,
        budget,
        query_budget,
        state,
        evidence,
        facts,
        root_request_id,
    ):
        decision = build_trend_query(plan, catalog)
        execution = await self._run_query(
            decision=decision,
            principal=principal,
            snapshot=snapshot,
            budget=budget,
            query_budget=query_budget,
            state=state,
            root_request_id=root_request_id,
            block_id=definition.block_id,
            depth=0,
            dimension_path=(),
        )
        trend_evidence = evidence.bind_metric(
            decision,
            execution,
            principal,
            snapshot,
            binding={"period": "current"},
        )
        trend_source = _single_period_source(trend_evidence, "current")
        for row in execution.data:
            raw_value = row.get(plan.metric_member)
            time_bucket = row.get(plan.time_dimension)
            if raw_value is None or time_bucket is None:
                continue
            value = _decimal(raw_value)
            facts.register(
                evidence_id=trend_evidence.evidence_id,
                metric_member=plan.metric_member,
                value_kind="current",
                value=_decimal_text(value),
                display_literals=(_decimal_text(value),),
                period={
                    **_period_from_source(trend_source, "current"),
                    "label": str(time_bucket),
                    "time_bucket": str(time_bucket),
                },
                filters=_fact_filters(trend_source),
                dimension_path=(),
                member=None,
            )
        series = [
            {
                "time": row.get(plan.time_dimension),
                "value": _decimal_text(_decimal(row.get(plan.metric_member))),
            }
            for row in execution.data
        ]
        return AnalysisBlock(
            block_id=definition.block_id,
            block_type="trend",
            title=definition.title,
            status="success",
            data={"series": series},
            evidence_refs=(trend_evidence.evidence_id,),
        )

    @staticmethod
    def _member_values(rows, dimension, metric_member):
        mapped = {}
        unmapped = Decimal("0")
        has_null_metric = False
        for row in rows:
            raw_value = row.get(metric_member)
            if raw_value is None:
                has_null_metric = True
                continue
            value = _decimal(raw_value)
            member = row.get(dimension)
            if member is None or str(member) == "":
                unmapped += value
                continue
            key = str(member)
            mapped[key] = mapped.get(key, Decimal("0")) + value
        return mapped, unmapped, has_null_metric

    async def _get_breakdown(
        self,
        *,
        path,
        parent_filters=(),
        parent_current=None,
        parent_baseline=None,
        include_baseline=True,
        plan,
        principal,
        catalog,
        snapshot,
        budget,
        query_budget,
        state,
        evidence,
        facts,
        root_request_id,
        block_id,
    ) -> _Breakdown | None:
        dimension = next_drill_dimension(plan, path)
        if dimension is None:
            return None
        key = (dimension, tuple(parent_filters), include_baseline)
        if key in state.breakdowns:
            return state.breakdowns[key]
        if parent_current is None or (include_baseline and parent_baseline is None):
            totals = await self._ensure_totals(
                plan=plan,
                principal=principal,
                catalog=catalog,
                snapshot=snapshot,
                budget=budget,
                query_budget=query_budget,
                state=state,
                evidence=evidence,
                facts=facts,
                root_request_id=root_request_id,
                block_id=block_id,
            )
            if parent_current is None:
                parent_current = totals.current
            if include_baseline and parent_baseline is None:
                parent_baseline = totals.baseline
        periods = ("current", "comparison") if include_baseline else ("current",)
        decisions = {
            period: build_period_query(
                plan,
                period,
                catalog,
                extra_dimensions=(dimension,),
                extra_filters=tuple(parent_filters),
            )
            for period in periods
        }
        depth = len(path)
        executions = await asyncio.gather(
            *(
                self._run_query(
                    decision=decisions[period],
                    principal=principal,
                    snapshot=snapshot,
                    budget=budget,
                    query_budget=query_budget,
                    state=state,
                    root_request_id=root_request_id,
                    block_id=block_id,
                    depth=depth,
                    dimension_path=(*path, dimension),
                )
                for period in periods
            )
        )
        current_execution = executions[0]
        comparison_execution = executions[1] if include_baseline else None
        current, unmapped_current, current_has_null = self._member_values(
            current_execution.data,
            dimension,
            plan.metric_member,
        )
        if include_baseline:
            baseline, unmapped_baseline, baseline_has_null = self._member_values(
                comparison_execution.data,
                dimension,
                plan.metric_member,
            )
        else:
            baseline, unmapped_baseline, baseline_has_null = {}, Decimal("0"), False
        current_truncated = (
            decisions["current"].query is not None
            and len(current_execution.data) >= decisions["current"].query.limit
        )
        comparison_truncated = (
            include_baseline
            and decisions["comparison"].query is not None
            and len(comparison_execution.data) >= decisions["comparison"].query.limit
        )
        current_complete = (
            not current_truncated
            and not current_has_null
            and parent_current is not None
        )
        baseline_complete = (
            include_baseline
            and not comparison_truncated
            and not baseline_has_null
            and parent_baseline is not None
        )
        if include_baseline:
            result = calculate_additive_attribution(
                current=current,
                baseline=baseline,
                parent_current=parent_current,
                parent_baseline=parent_baseline,
                unmapped_current=unmapped_current,
                unmapped_baseline=unmapped_baseline,
                empty_member_policy=plan.empty_member_policy,
                current_complete=current_complete,
                baseline_complete=baseline_complete,
            )
        else:
            result = calculate_structure_contribution(
                current=current,
                parent_current=parent_current,
                unmapped_current=unmapped_current,
                complete=current_complete,
            )
        truncated = current_truncated or comparison_truncated
        dimension_path = [*path, dimension]
        filter_bindings = [_filter_binding(item) for item in parent_filters]
        current_evidence = evidence.bind_metric(
            decisions["current"],
            current_execution,
            principal,
            snapshot,
            binding={
                "period": "current",
                "dimension_path": dimension_path,
                "parent_filters": filter_bindings,
                "truncated": current_truncated,
            },
        )
        current_evidence = _refresh_completeness(
            evidence,
            current_evidence,
            truncated=current_truncated,
            has_null_metric=current_has_null,
        )
        evidence_refs = (current_evidence.evidence_id,)
        if include_baseline:
            comparison_evidence = evidence.bind_metric(
                decisions["comparison"],
                comparison_execution,
                principal,
                snapshot,
                binding={
                    "period": "comparison",
                    "dimension_path": dimension_path,
                    "parent_filters": filter_bindings,
                    "truncated": comparison_truncated,
                },
            )
            comparison_evidence = _refresh_completeness(
                evidence,
                comparison_evidence,
                truncated=comparison_truncated,
                has_null_metric=baseline_has_null,
            )
            evidence_refs = (*evidence_refs, comparison_evidence.evidence_id)
        breakdown = _Breakdown(
            dimension=dimension,
            path=tuple(path),
            parent_filters=tuple(parent_filters),
            result=result,
            unmapped_current=unmapped_current,
            unmapped_baseline=unmapped_baseline,
            truncated=truncated,
            evidence_refs=evidence_refs,
        )
        state.breakdowns[key] = breakdown
        return breakdown

    @staticmethod
    def _change_row(member, current, baseline, parent_current, parent_change, status):
        change = (
            current - baseline if current is not None and baseline is not None else None
        )
        return {
            "member": member,
            "current": _decimal_text(current),
            "baseline": _decimal_text(baseline),
            "change": _decimal_text(change),
            "net_change_share": _decimal_text(
                change / parent_change
                if change is not None and abs(parent_change) > Decimal("0.000001")
                else None
            ),
            "status": status,
        }

    def _project_rows(self, breakdown, block_type, top_n):
        result = breakdown.result
        rows = list(result.rows)
        show_structure_share = (
            block_type == "structure_contribution"
            and result.current_reconciled
            and result.parent_current > 0
            and all(row.current is not None and row.current >= 0 for row in rows)
            and breakdown.unmapped_current >= 0
        )
        if block_type == "structure_contribution":
            rows.sort(
                key=lambda row: (
                    -(row.current or Decimal("0")),
                    row.member,
                )
            )
        else:
            rows.sort(
                key=lambda row: (
                    -abs(row.change or Decimal("0")),
                    row.member,
                )
            )
        selected, remainder = rows[:top_n], rows[top_n:]
        projected = []
        for row in selected:
            if block_type == "structure_contribution":
                projected.append(
                    {
                        "member": row.member,
                        "current": _decimal_text(row.current),
                        "structure_share": _decimal_text(
                            row.structure_share if show_structure_share else None
                        ),
                        "status": row.status,
                    }
                )
            else:
                projected.append(
                    {
                        "member": row.member,
                        "current": _decimal_text(row.current),
                        "baseline": _decimal_text(row.baseline),
                        "change": _decimal_text(row.change),
                        "net_change_share": _decimal_text(row.net_change_share),
                        "status": row.status,
                    }
                )
        if remainder:
            if block_type == "structure_contribution":
                has_missing = any(
                    row.status == "missing" or row.current is None for row in remainder
                )
            else:
                has_missing = any(
                    row.status == "missing"
                    or row.current is None
                    or row.baseline is None
                    for row in remainder
                )
            if has_missing:
                current = None
                baseline = None
                remainder_status = "missing"
            else:
                current = sum(
                    (row.current or Decimal("0") for row in remainder),
                    Decimal("0"),
                )
                baseline = sum(
                    (row.baseline or Decimal("0") for row in remainder),
                    Decimal("0"),
                )
                remainder_status = "present"
            if block_type == "structure_contribution":
                projected.append(
                    {
                        "member": "其他",
                        "current": _decimal_text(current),
                        "structure_share": _decimal_text(
                            current / result.parent_current
                            if show_structure_share and current is not None
                            else None
                        ),
                        "status": remainder_status,
                    }
                )
            else:
                projected.append(
                    self._change_row(
                        "其他",
                        current,
                        baseline,
                        result.parent_current,
                        result.parent_change,
                        remainder_status,
                    )
                )
        if breakdown.unmapped_current != 0 or breakdown.unmapped_baseline != 0:
            if block_type == "structure_contribution":
                projected.append(
                    {
                        "member": "未映射",
                        "current": _decimal_text(breakdown.unmapped_current),
                        "structure_share": _decimal_text(
                            breakdown.unmapped_current / result.parent_current
                            if show_structure_share
                            else None
                        ),
                        "status": "present",
                    }
                )
            else:
                projected.append(
                    self._change_row(
                        "未映射",
                        breakdown.unmapped_current,
                        breakdown.unmapped_baseline,
                        result.parent_current,
                        result.parent_change,
                        "present",
                    )
                )
        return projected

    async def _contribution_block(
        self,
        definition,
        *,
        plan,
        principal,
        catalog,
        snapshot,
        budget,
        query_budget,
        state,
        evidence,
        facts,
        root_request_id,
    ):
        is_structure = definition.block_type == "structure_contribution"
        breakdown = await self._get_breakdown(
            path=(),
            include_baseline=not is_structure,
            plan=plan,
            principal=principal,
            catalog=catalog,
            snapshot=snapshot,
            budget=budget,
            query_budget=query_budget,
            state=state,
            evidence=evidence,
            facts=facts,
            root_request_id=root_request_id,
            block_id=definition.block_id,
        )
        if breakdown is None:
            return AnalysisBlock(
                block_id=definition.block_id,
                block_type=definition.block_type,
                title=definition.title,
                status="partial",
                data={"rows": []},
                warnings=("未配置贡献归因维度。",),
            )
        rows = self._project_rows(
            breakdown,
            definition.block_type,
            plan.top_n,
        )
        result = breakdown.result
        if is_structure:
            reconciled = result.current_reconciled
            data = {
                "rows": rows,
                "parent_current": _decimal_text(result.parent_current),
                "reconciled": reconciled,
                "truncated": breakdown.truncated,
            }
        else:
            reconciled = result.reconciled
            data = {
                "rows": rows,
                "parent_current": _decimal_text(result.parent_current),
                "parent_baseline": _decimal_text(result.parent_baseline),
                "parent_change": _decimal_text(result.parent_change),
                "reconciled": reconciled,
                "truncated": breakdown.truncated,
            }
        derived_evidence = evidence.bind(
            Evidence(
                evidence_id="",
                source="metric",
                verified=True,
                payload={
                    "rows": rows,
                    "number_literals": _contribution_literals(rows),
                },
                metadata_release_version=snapshot.release_version,
            ),
            parent_evidence_ids=(
                *breakdown.evidence_refs,
                *((state.totals.evidence_refs[2],) if state.totals is not None else ()),
            ),
            binding={
                "dimension_path": [*breakdown.path, breakdown.dimension],
                "parent_filters": [
                    _filter_binding(item) for item in breakdown.parent_filters
                ],
                "reconciled": reconciled,
                "truncated": breakdown.truncated,
            },
            complete=reconciled,
        )
        if reconciled and not breakdown.truncated and derived_evidence.complete:
            _register_breakdown_facts(
                facts=facts,
                derived_evidence=derived_evidence,
                breakdown=breakdown,
                rows=rows,
                block_type=definition.block_type,
                top_n=plan.top_n,
                state=state,
            )
        warnings = list(result.warnings)
        if breakdown.truncated:
            warnings.append("维度查询已达到返回上限，当前层为截断证据。")
        status = "success" if reconciled and not breakdown.truncated else "partial"
        if status != "success" and not is_structure:
            state.attribution_failed = True
        return AnalysisBlock(
            block_id=definition.block_id,
            block_type=definition.block_type,
            title=definition.title,
            status=status,
            data=data,
            evidence_refs=(*breakdown.evidence_refs, derived_evidence.evidence_id),
            warnings=tuple(warnings),
        )

    async def _drilldown_block(
        self,
        definition,
        *,
        plan,
        principal,
        catalog,
        snapshot,
        budget,
        query_budget,
        state,
        evidence,
        facts,
        root_request_id,
    ):
        if state.attribution_failed:
            return None
        breakdown = await self._get_breakdown(
            path=(),
            plan=plan,
            principal=principal,
            catalog=catalog,
            snapshot=snapshot,
            budget=budget,
            query_budget=query_budget,
            state=state,
            evidence=evidence,
            facts=facts,
            root_request_id=root_request_id,
            block_id=definition.block_id,
        )
        if breakdown is None:
            return None
        levels = []
        evidence_refs = []
        warnings = []
        status = "success"
        stop_reason = "max_depth_reached"
        depth = 0
        upstream_refs = (
            (state.totals.evidence_refs[2],) if state.totals is not None else ()
        )
        parent_member = None
        while breakdown is not None:
            rows = self._project_rows(
                breakdown,
                "change_contribution",
                plan.top_n,
            )
            levels.append(
                {
                    "dimension": breakdown.dimension,
                    "path": [*breakdown.path, breakdown.dimension],
                    "rows": rows,
                    "reconciled": breakdown.result.reconciled,
                    "truncated": breakdown.truncated,
                }
            )
            evidence_refs.extend(breakdown.evidence_refs)
            # 先确定本层停止原因与选中成员，再注册带成员上下文的派生证据
            halt_reason = None
            expanded_member = None
            if not breakdown.result.reconciled or breakdown.truncated:
                halt_reason = (
                    "truncated" if breakdown.truncated else "reconciliation_failed"
                )
            else:
                expansion = select_expansion_members(breakdown.result, limit=1)
                if not expansion:
                    halt_reason = "no_expansion_member"
                elif (
                    next_drill_dimension(
                        plan,
                        (*breakdown.path, breakdown.dimension),
                    )
                    is None
                ):
                    halt_reason = "max_depth_reached"
                else:
                    expanded_member = expansion[0]
            member_binding = {}
            if parent_member is not None:
                member_binding["parent_member"] = parent_member
            if expanded_member is not None:
                member_binding["member"] = {
                    "dimension": breakdown.dimension,
                    "value": expanded_member,
                }
            derived_evidence = evidence.bind(
                Evidence(
                    evidence_id="",
                    source="metric",
                    verified=True,
                    payload={
                        "dimension": breakdown.dimension,
                        "path": [*breakdown.path, breakdown.dimension],
                        "rows": rows,
                        "number_literals": _contribution_literals(rows),
                    },
                    metadata_release_version=snapshot.release_version,
                ),
                parent_evidence_ids=(*breakdown.evidence_refs, *upstream_refs),
                binding={
                    "dimension_path": [*breakdown.path, breakdown.dimension],
                    "parent_filters": [
                        _filter_binding(item) for item in breakdown.parent_filters
                    ],
                    "reconciled": breakdown.result.reconciled,
                    "truncated": breakdown.truncated,
                    **member_binding,
                },
                complete=breakdown.result.reconciled,
            )
            if (
                breakdown.result.reconciled
                and not breakdown.truncated
                and derived_evidence.complete
            ):
                _register_breakdown_facts(
                    facts=facts,
                    derived_evidence=derived_evidence,
                    breakdown=breakdown,
                    rows=rows,
                    block_type="change_contribution",
                    top_n=plan.top_n,
                    state=state,
                )
            evidence_refs.append(derived_evidence.evidence_id)
            if halt_reason is not None:
                if halt_reason in ("truncated", "reconciliation_failed"):
                    if depth == 0:
                        state.attribution_failed = True
                        return None
                    status = "partial"
                    stop_reason = halt_reason
                    if halt_reason == "truncated":
                        warnings.append("维度查询已达到返回上限，已停止继续下钻。")
                    else:
                        warnings.append("当前层未完成对账，已停止继续下钻。")
                else:
                    stop_reason = halt_reason
                break
            member = expanded_member
            selected = next(
                row for row in breakdown.result.rows if row.member == member
            )
            parent_filters = (
                *breakdown.parent_filters,
                MetricFilter(breakdown.dimension, "equals", (member,)),
            )
            try:
                next_breakdown = await self._get_breakdown(
                    path=(*breakdown.path, breakdown.dimension),
                    parent_filters=parent_filters,
                    parent_current=selected.current,
                    parent_baseline=selected.baseline,
                    plan=plan,
                    principal=principal,
                    catalog=catalog,
                    snapshot=snapshot,
                    budget=budget,
                    query_budget=query_budget,
                    state=state,
                    evidence=evidence,
                    facts=facts,
                    root_request_id=root_request_id,
                    block_id=definition.block_id,
                )
            except Exception as error:
                logger.warning(
                    "Insight drilldown degraded error_type={}",
                    type(error).__name__,
                )
                status = "partial"
                stop_reason = (
                    "query_budget_exhausted"
                    if isinstance(error, QueryExecutionError)
                    and error.code == "insight_query_budget_exhausted"
                    else "query_failed"
                )
                warnings.append("下钻查询失败，已停止当前分支。")
                break
            upstream_refs = (derived_evidence.evidence_id,)
            parent_member = {"dimension": breakdown.dimension, "value": member}
            breakdown = next_breakdown
            depth += 1
        return AnalysisBlock(
            block_id=definition.block_id,
            block_type="drilldown",
            title=definition.title,
            status=status,
            data={"levels": levels, "stop_reason": stop_reason},
            evidence_refs=_unique(evidence_refs),
            warnings=tuple(warnings),
        )

    @staticmethod
    def _dependency_error_block(definition, completed):
        dependencies = [completed.get(block_id) for block_id in definition.depends_on]
        if any(block is None or block.status == "error" for block in dependencies):
            blocked = True
        elif definition.block_type == "ai_summary":
            blocked = False
        else:
            blocked = any(block.status != "success" for block in dependencies)
        if not blocked:
            return None
        data = {"claims": []} if definition.block_type == "ai_summary" else {}
        if definition.block_type == "drilldown":
            data = {"levels": [], "stop_reason": "dependency_failed"}
        elif definition.block_type in {
            "structure_contribution",
            "change_contribution",
        }:
            data = {"rows": []}
        elif definition.block_type == "trend":
            data = {"series": []}
        return AnalysisBlock(
            block_id=definition.block_id,
            block_type=definition.block_type,
            title=definition.title,
            status="error",
            data=data,
            warnings=("依赖块未成功完成，当前块已跳过。",),
        )

    def _degraded_block(self, definition, error, state):
        logger.warning(
            "Insight block degraded block={} error_type={}",
            definition.block_id,
            type(error).__name__,
        )
        if definition.block_type == "change_contribution":
            state.attribution_failed = True
        data = {}
        warning = "分析块执行失败，当前块已降级。"
        if definition.block_type in {
            "structure_contribution",
            "change_contribution",
        }:
            data = {"rows": []}
            warning = "贡献归因查询失败，当前块已降级。"
        elif definition.block_type == "trend":
            data = {"series": []}
        elif definition.block_type == "drilldown":
            data = {
                "levels": [],
                "stop_reason": (
                    "query_budget_exhausted"
                    if isinstance(error, QueryExecutionError)
                    and error.code == "insight_query_budget_exhausted"
                    else "query_failed"
                ),
            }
        elif definition.block_type == "ai_summary":
            data = {"claims": []}
            warning = "AI归纳暂不可用，已跳过。"
        elif definition.block_type == "knowledge_graph_context":
            data = {
                "degraded": True,
                "nodes": [],
                "edges": [],
                "paths": [],
                "graph_snapshot_version": "unavailable",
            }
            warning = "知识图谱暂不可用，已降级为空证据。"
        return AnalysisBlock(
            block_id=definition.block_id,
            block_type=definition.block_type,
            title=definition.title,
            status="error",
            data=data,
            warnings=(warning,),
        )

    async def _execute_definition(
        self,
        definition,
        *,
        completed,
        plan,
        principal,
        catalog,
        snapshot,
        budget,
        query_budget,
        state,
        evidence,
        facts,
        root_request_id,
    ):
        arguments = {
            "plan": plan,
            "principal": principal,
            "catalog": catalog,
            "snapshot": snapshot,
            "budget": budget,
            "query_budget": query_budget,
            "state": state,
            "evidence": evidence,
            "facts": facts,
            "root_request_id": root_request_id,
        }
        if definition.block_type == "metric_overview":
            totals = await self._ensure_totals(
                block_id=definition.block_id,
                **arguments,
            )
            return AnalysisBlock(
                block_id=definition.block_id,
                block_type="metric_overview",
                title=definition.title,
                status="success",
                data={
                    "current": _decimal_text(totals.current),
                    "baseline": _decimal_text(totals.baseline),
                    "change": _decimal_text(totals.change),
                    "change_rate": _decimal_text(totals.change_rate),
                },
                evidence_refs=totals.evidence_refs,
            )
        if definition.block_type == "trend":
            return await self._trend_block(definition, **arguments)
        if definition.block_type in {
            "structure_contribution",
            "change_contribution",
        }:
            return await self._contribution_block(definition, **arguments)
        if definition.block_type == "drilldown":
            return await self._drilldown_block(definition, **arguments)
        if definition.block_type == "static_text":
            return AnalysisBlock(
                block_id=definition.block_id,
                block_type="static_text",
                title=definition.title,
                status="success",
                data=_json_safe(definition.config),
            )
        if definition.block_type == "knowledge_graph_context":
            return await self._graph_block(
                definition,
                plan=plan,
                principal=principal,
                snapshot=snapshot,
                evidence=evidence,
                budget=budget,
            )
        if definition.block_type == "ai_summary":
            return await self._narrative_block(
                definition,
                completed_blocks=tuple(completed.values()),
                evidence=evidence,
                facts=facts,
                budget=budget,
            )
        raise ValueError(f"unsupported block type: {definition.block_type}")

    async def _load_graph_snapshot_version(self, budget):
        if self.graph_evidence_service is None:
            return None
        repository = getattr(self.graph_evidence_service, "repository", None)
        if repository is None:
            return None
        try:
            list_versions = (
                getattr(repository, "list_business_release_versions", None)
                or repository.list_release_versions
            )
            async with asyncio.timeout(min(0.5, budget.remaining_seconds())):
                versions = await list_versions()
            return next(
                (
                    version
                    for version in versions
                    if isinstance(version, str) and version.strip()
                ),
                None,
            )
        except Exception:
            logger.warning("Failed to read insight business graph snapshot")
            return None

    @staticmethod
    def _graph_data(evidence, snapshot_version):
        payload = evidence.payload
        return {
            "degraded": bool(payload.get("degraded")),
            "nodes": [
                node.to_dict() if hasattr(node, "to_dict") else _json_safe(node)
                for node in payload.get("nodes", ())
            ],
            "edges": [
                edge.to_dict() if hasattr(edge, "to_dict") else _json_safe(edge)
                for edge in payload.get("edges", ())
            ],
            "paths": [
                path.to_dict() if hasattr(path, "to_dict") else _json_safe(path)
                for path in payload.get("paths", ())
            ],
            "graph_snapshot_version": snapshot_version,
        }

    async def _graph_block(
        self,
        definition,
        *,
        plan,
        principal,
        snapshot,
        evidence,
        budget,
    ):
        snapshot_version = await self._load_graph_snapshot_version(budget)
        members = [
            _cube_member(member)
            for member in snapshot.members
            if member.qualified_name
            in {plan.metric_member, *plan.variables.drill_dimensions}
        ]
        try:
            if self.graph_evidence_service is None or snapshot_version is None:
                raise RuntimeError("graph unavailable")
            provided = await self.graph_evidence_service.recall_for_members(
                members=members,
                release_version=snapshot_version,
                permissions=principal.permissions,
            )
        except Exception:
            snapshot_version = snapshot_version or "unavailable"
            provided = Evidence(
                evidence_id="",
                source="knowledge_graph",
                verified=False,
                payload={
                    "degraded": True,
                    "nodes": [],
                    "edges": [],
                    "paths": [],
                },
                graph_snapshot_version=snapshot_version,
            )
        graph_evidence = evidence.bind(replace(provided, evidence_id=""))
        degraded = bool(graph_evidence.payload.get("degraded"))
        return AnalysisBlock(
            block_id=definition.block_id,
            block_type="knowledge_graph_context",
            title=definition.title,
            status="partial" if degraded else "success",
            data=self._graph_data(graph_evidence, snapshot_version),
            evidence_refs=(graph_evidence.evidence_id,),
            warnings=("知识图谱暂不可用，已降级为空证据。",) if degraded else (),
        )

    async def _narrative_block(
        self,
        definition,
        *,
        completed_blocks,
        evidence,
        facts,
        budget,
    ):
        allowed_blocks = [
            block
            for block in completed_blocks
            if block.block_id in definition.depends_on
        ]
        try:
            if self.narrative_service is None:
                raise RuntimeError("narrative unavailable")
            narrative = await self.narrative_service.summarize(
                blocks=allowed_blocks,
                evidence=evidence,
                facts=facts,
                instruction=definition.config.get(
                    "instruction",
                    definition.title,
                ),
                budget=budget,
            )
        except Exception as error:
            logger.warning(
                "Insight narrative degraded error_type={}",
                type(error).__name__,
            )
            return AnalysisBlock(
                block_id=definition.block_id,
                block_type="ai_summary",
                title=definition.title,
                status="error",
                data={"claims": []},
                warnings=("AI归纳暂不可用，已跳过。",),
            )
        claims = narrative.claims
        return AnalysisBlock(
            block_id=definition.block_id,
            block_type="ai_summary",
            title=definition.title,
            status="success",
            data={
                "claims": [
                    {
                        "text": claim.text,
                        "claim_type": claim.claim_type,
                        "evidence_refs": list(claim.evidence_refs),
                    }
                    for claim in claims
                ],
                "validation": {"rejected_count": narrative.rejected_count},
            },
            evidence_refs=_unique(
                [ref for claim in claims for ref in claim.evidence_refs]
            ),
        )

    async def _save_if_requested(
        self,
        *,
        request,
        principal,
        request_id,
        plan,
        blocks,
        status,
        metadata_release_version,
        graph_snapshot_version,
    ):
        if not request.save_report:
            return None, None
        report = CompletedInsightReport(
            request_id=request_id,
            owner_user_id=principal.auth.user_id,
            metric_member=plan.metric_member,
            template_version_id=plan.template_version_id,
            variables=plan.variables,
            allowed_department_ids=tuple(
                sorted(principal.permissions.allowed_department_ids)
            ),
            policy_version=principal.permissions.policy_version,
            metadata_release_version=metadata_release_version,
            graph_snapshot_version=graph_snapshot_version,
            status=status,
            warnings=tuple(warning for block in blocks for warning in block.warnings),
            blocks=tuple(blocks),
        )
        try:
            report_id = await self.report_writer.save(report)
        except Exception:
            logger.warning("Failed to save completed insight report")
            return None, "报告内容已生成，但保存失败。"
        return report_id, None
