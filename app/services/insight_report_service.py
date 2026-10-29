"""独立洞察报告编排，不经过智能问数图或 HTTP 接口。"""

import asyncio
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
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
    calculate_additive_attribution,
    select_expansion_members,
)
from app.services.insight_claim_validator import _number_literals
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


def _decimal_text(value: Decimal | None) -> str | None:
    return format(value, "f") if value is not None else None


def _json_safe(value):
    if isinstance(value, Decimal):
        return _decimal_text(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _row_literals(rows: Sequence[dict]) -> set[str]:
    literals = set()
    for row in rows:
        for value in row.values():
            if value is not None and isinstance(value, (str, int, float, Decimal)):
                literals.add(str(value))
    return literals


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


@dataclass(slots=True)
class _Totals:
    current: Decimal
    baseline: Decimal
    change: Decimal
    change_rate: Decimal | None
    evidence_refs: tuple[str, ...]


@dataclass(slots=True)
class _Breakdown:
    dimension: str
    path: tuple[str, ...]
    parent_filters: tuple[MetricFilter, ...]
    result: AttributionResult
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

        evidence = {}
        completed_blocks = []
        partial = False
        async for block in self._execute_numeric_blocks(
            plan=plan,
            principal=principal,
            catalog=catalog,
            snapshot=snapshot,
            budget=budget,
            query_budget=query_budget,
            evidence=evidence,
            root_request_id=request_id,
        ):
            completed_blocks.append(block)
            partial = partial or block.status != "success"
            yield block.to_event()

        graph_block = await self._graph_block(
            plan,
            principal,
            snapshot,
            evidence,
            budget,
        )
        graph_snapshot_version = None
        if graph_block is not None:
            completed_blocks.append(graph_block)
            partial = partial or graph_block.status != "success"
            graph_snapshot_version = graph_block.data.get("graph_snapshot_version")
            yield graph_block.to_event()

        async for block in self._narrative_blocks(
            plan,
            completed_blocks,
            evidence,
            budget,
        ):
            completed_blocks.append(block)
            partial = partial or block.status != "success"
            yield block.to_event()

        status = "partial" if partial else "completed"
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

    def _metric_evidence(
        self,
        *,
        evidence_id,
        decision,
        execution,
        snapshot,
        number_literals,
    ) -> Evidence:
        return Evidence(
            evidence_id=evidence_id,
            source="metric",
            verified=True,
            payload={
                "rows": _json_safe(execution.data),
                "cube_query": _json_safe(decision.cube_query),
                "number_literals": set(number_literals) | _row_literals(execution.data),
            },
            metadata_release_version=snapshot.release_version,
        )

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
        root_request_id,
        block_id,
    ) -> _Totals:
        if state.totals is not None:
            return state.totals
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
        current = _decimal(
            current_execution.data[0].get(plan.metric_member)
            if current_execution.data
            else None
        )
        baseline = _decimal(
            comparison_execution.data[0].get(plan.metric_member)
            if comparison_execution.data
            else None
        )
        change = current - baseline
        change_rate = change / baseline if baseline != 0 else None
        evidence["overview-current"] = self._metric_evidence(
            evidence_id="overview-current",
            decision=decisions["current"],
            execution=current_execution,
            snapshot=snapshot,
            number_literals={
                _decimal_text(current),
                plan.variables.current_period.start,
                plan.variables.current_period.end,
            },
        )
        evidence["overview-comparison"] = self._metric_evidence(
            evidence_id="overview-comparison",
            decision=decisions["comparison"],
            execution=comparison_execution,
            snapshot=snapshot,
            number_literals={
                _decimal_text(baseline),
                plan.variables.comparison_period.start,
                plan.variables.comparison_period.end,
            },
        )
        derived_literals = {
            _decimal_text(current),
            _decimal_text(baseline),
            _decimal_text(change),
        }
        if change_rate is not None:
            derived_literals.add(_decimal_text(change_rate))
            derived_literals.add(_decimal_text(change_rate * 100) + "%")
        evidence["overview-derived"] = Evidence(
            evidence_id="overview-derived",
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
        )
        state.totals = _Totals(
            current=current,
            baseline=baseline,
            change=change,
            change_rate=change_rate,
            evidence_refs=(
                "overview-current",
                "overview-comparison",
                "overview-derived",
            ),
        )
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
        evidence[definition.block_id] = self._metric_evidence(
            evidence_id=definition.block_id,
            decision=decision,
            execution=execution,
            snapshot=snapshot,
            number_literals=set(),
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
            evidence_refs=(definition.block_id,),
        )

    @staticmethod
    def _member_values(rows, dimension, metric_member):
        mapped = {}
        unmapped = Decimal("0")
        for row in rows:
            value = _decimal(row.get(metric_member))
            member = row.get(dimension)
            if member is None or str(member) == "":
                unmapped += value
                continue
            key = str(member)
            mapped[key] = mapped.get(key, Decimal("0")) + value
        return mapped, unmapped

    async def _get_breakdown(
        self,
        *,
        path,
        parent_filters=(),
        parent_current=None,
        parent_baseline=None,
        plan,
        principal,
        catalog,
        snapshot,
        budget,
        query_budget,
        state,
        evidence,
        root_request_id,
        block_id,
    ) -> _Breakdown | None:
        dimension = next_drill_dimension(plan, path)
        if dimension is None:
            return None
        key = (dimension, tuple(parent_filters))
        if key in state.breakdowns:
            return state.breakdowns[key]
        if parent_current is None or parent_baseline is None:
            totals = await self._ensure_totals(
                plan=plan,
                principal=principal,
                catalog=catalog,
                snapshot=snapshot,
                budget=budget,
                query_budget=query_budget,
                state=state,
                evidence=evidence,
                root_request_id=root_request_id,
                block_id=block_id,
            )
            parent_current = totals.current
            parent_baseline = totals.baseline
        decisions = {
            period: build_period_query(
                plan,
                period,
                catalog,
                extra_dimensions=(dimension,),
                extra_filters=tuple(parent_filters),
            )
            for period in ("current", "comparison")
        }
        depth = len(path)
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
                    depth=depth,
                    dimension_path=(*path, dimension),
                )
                for period in ("current", "comparison")
            )
        )
        current, unmapped_current = self._member_values(
            current_execution.data,
            dimension,
            plan.metric_member,
        )
        baseline, unmapped_baseline = self._member_values(
            comparison_execution.data,
            dimension,
            plan.metric_member,
        )
        result = calculate_additive_attribution(
            current=current,
            baseline=baseline,
            parent_current=parent_current,
            parent_baseline=parent_baseline,
            unmapped_current=unmapped_current,
            unmapped_baseline=unmapped_baseline,
            empty_member_policy=plan.empty_member_policy,
        )
        current_ref = f"breakdown-{depth}-current"
        comparison_ref = f"breakdown-{depth}-comparison"
        evidence[current_ref] = self._metric_evidence(
            evidence_id=current_ref,
            decision=decisions["current"],
            execution=current_execution,
            snapshot=snapshot,
            number_literals=set(),
        )
        evidence[comparison_ref] = self._metric_evidence(
            evidence_id=comparison_ref,
            decision=decisions["comparison"],
            execution=comparison_execution,
            snapshot=snapshot,
            number_literals=set(),
        )
        truncated = any(
            decision.query is not None and len(execution.data) >= decision.query.limit
            for decision, execution in (
                (decisions["current"], current_execution),
                (decisions["comparison"], comparison_execution),
            )
        )
        breakdown = _Breakdown(
            dimension=dimension,
            path=tuple(path),
            parent_filters=tuple(parent_filters),
            result=result,
            unmapped_current=unmapped_current,
            unmapped_baseline=unmapped_baseline,
            truncated=truncated,
            evidence_refs=(current_ref, comparison_ref),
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
                        "structure_share": _decimal_text(row.structure_share),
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
            has_missing = any(
                row.status == "missing" or row.current is None or row.baseline is None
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
                            if current is not None
                            and current >= 0
                            and result.parent_current > 0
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
                            if breakdown.unmapped_current >= 0
                            and result.parent_current > 0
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
        root_request_id,
    ):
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
        if definition.block_type == "structure_contribution":
            data = {
                "rows": rows,
                "parent_current": _decimal_text(result.parent_current),
                "reconciled": result.reconciled,
                "truncated": breakdown.truncated,
            }
        else:
            data = {
                "rows": rows,
                "parent_current": _decimal_text(result.parent_current),
                "parent_baseline": _decimal_text(result.parent_baseline),
                "parent_change": _decimal_text(result.parent_change),
                "reconciled": result.reconciled,
                "truncated": breakdown.truncated,
            }
        derived_ref = f"{definition.block_id}-derived"
        evidence[derived_ref] = Evidence(
            evidence_id=derived_ref,
            source="metric",
            verified=True,
            payload={
                "rows": rows,
                "number_literals": _contribution_literals(rows),
            },
            metadata_release_version=snapshot.release_version,
        )
        warnings = list(result.warnings)
        if breakdown.truncated:
            warnings.append("维度查询已达到返回上限，当前层为截断证据。")
        status = (
            "success" if result.reconciled and not breakdown.truncated else "partial"
        )
        if status != "success":
            state.attribution_failed = True
        return AnalysisBlock(
            block_id=definition.block_id,
            block_type=definition.block_type,
            title=definition.title,
            status=status,
            data=data,
            evidence_refs=(*breakdown.evidence_refs, derived_ref),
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
            derived_ref = f"drilldown-{depth}-derived"
            evidence[derived_ref] = Evidence(
                evidence_id=derived_ref,
                source="metric",
                verified=True,
                payload={
                    "dimension": breakdown.dimension,
                    "path": [*breakdown.path, breakdown.dimension],
                    "rows": rows,
                    "number_literals": _contribution_literals(rows),
                },
                metadata_release_version=snapshot.release_version,
            )
            evidence_refs.append(derived_ref)
            if not breakdown.result.reconciled or breakdown.truncated:
                if depth == 0:
                    state.attribution_failed = True
                    return None
                status = "partial"
                if breakdown.truncated:
                    stop_reason = "truncated"
                    warnings.append("维度查询已达到返回上限，已停止继续下钻。")
                else:
                    stop_reason = "reconciliation_failed"
                    warnings.append("当前层未完成对账，已停止继续下钻。")
                break
            expansion = select_expansion_members(breakdown.result, limit=1)
            if not expansion:
                stop_reason = "no_expansion_member"
                break
            next_dimension = next_drill_dimension(
                plan,
                (*breakdown.path, breakdown.dimension),
            )
            if next_dimension is None:
                stop_reason = "max_depth_reached"
                break
            member = expansion[0]
            selected = next(
                row for row in breakdown.result.rows if row.member == member
            )
            parent_filters = (
                *breakdown.parent_filters,
                MetricFilter(breakdown.dimension, "equals", (member,)),
            )
            try:
                breakdown = await self._get_breakdown(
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

    async def _execute_numeric_blocks(
        self,
        *,
        plan,
        principal,
        catalog,
        snapshot,
        budget,
        query_budget,
        evidence,
        root_request_id,
    ):
        state = _NumericState()
        for definition in plan.blocks:
            arguments = {
                "plan": plan,
                "principal": principal,
                "catalog": catalog,
                "snapshot": snapshot,
                "budget": budget,
                "query_budget": query_budget,
                "state": state,
                "evidence": evidence,
                "root_request_id": root_request_id,
            }
            if definition.block_type == "metric_overview":
                totals = await self._ensure_totals(
                    block_id=definition.block_id,
                    **arguments,
                )
                yield AnalysisBlock(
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
            elif definition.block_type == "trend":
                yield await self._trend_block(definition, **arguments)
            elif definition.block_type in {
                "structure_contribution",
                "change_contribution",
            }:
                yield await self._contribution_block(definition, **arguments)
            elif definition.block_type == "drilldown":
                block = await self._drilldown_block(definition, **arguments)
                if block is not None:
                    yield block
            elif definition.block_type == "static_text":
                yield AnalysisBlock(
                    block_id=definition.block_id,
                    block_type="static_text",
                    title=definition.title,
                    status="success",
                    data=_json_safe(definition.config),
                )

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
        plan,
        principal,
        snapshot,
        evidence,
        budget,
    ):
        definition = next(
            (
                block
                for block in plan.blocks
                if block.block_type == "knowledge_graph_context"
            ),
            None,
        )
        if definition is None:
            return None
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
            graph_evidence = await self.graph_evidence_service.recall_for_members(
                members=members,
                release_version=snapshot_version,
                permissions=principal.permissions,
            )
        except Exception:
            snapshot_version = snapshot_version or "unavailable"
            graph_evidence = Evidence(
                evidence_id=f"graph:{snapshot_version}",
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
        evidence[graph_evidence.evidence_id] = graph_evidence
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

    async def _narrative_blocks(self, plan, completed_blocks, evidence, budget):
        for definition in plan.blocks:
            if definition.block_type != "ai_summary":
                continue
            allowed_blocks = [
                block
                for block in completed_blocks
                if block.block_id in definition.depends_on
            ]
            try:
                if self.narrative_service is None:
                    raise RuntimeError("narrative unavailable")
                claims = await self.narrative_service.summarize(
                    blocks=allowed_blocks,
                    evidence=evidence,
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
                yield AnalysisBlock(
                    block_id=definition.block_id,
                    block_type="ai_summary",
                    title=definition.title,
                    status="error",
                    data={"claims": []},
                    warnings=("AI归纳暂不可用，已跳过。",),
                )
                continue
            yield AnalysisBlock(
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
                    ]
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
