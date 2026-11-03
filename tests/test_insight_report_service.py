import asyncio
import json
import unittest
import uuid
from dataclasses import replace
from unittest.mock import patch

from sqlalchemy.exc import InvalidRequestError

from app.conf.app_config import InsightReportConfig
from app.core.query_errors import QueryExecutionError
from app.core.query_metrics import QueryMetrics
from app.entities.auth import AuthContext, PermissionSnapshot, QueryPrincipal
from app.entities.insight import (
    AnalysisPlan,
    BlockDefinition,
    Evidence,
    InsightClaim,
    NarrativeResult,
    ReportVariables,
)
from app.entities.insight_report import InsightReportRequest
from app.entities.knowledge_graph import KnowledgeGraphNode
from app.entities.metric_execution import MetricExecutionResult
from app.entities.metric_query import AbsoluteTimeRange
from app.entities.semantic_model import (
    SemanticDimensionDefinition,
    SemanticMeasureDefinition,
    SemanticMember,
    SemanticModelSnapshot,
)
from app.repositories.mysql.meta.query_audit_repository import QueryAuditRepository
from app.services.insight_claim_validator import validate_claims
from app.services.insight_query_audit_service import InsightQueryAuditService
from app.services.insight_report_service import InsightReportService
from app.services.insight_template_provider import BuiltinInsightTemplateProvider


def _member(name, member_type, data_type, source_column_id):
    is_measure = member_type == "measure"
    return SemanticMember(
        release_version="release-1",
        member_id=name,
        cube_name="ecommerce",
        member_name=name.split(".", 1)[1],
        member_type=member_type,
        title=name,
        description="",
        data_type=data_type,
        source_column_id=source_column_id,
        ai_context="",
        aliases=(),
        filterable=member_type == "dimension",
        groupable=not is_measure,
        measure=(
            SemanticMeasureDefinition("SUM(amount)", "sum") if is_measure else None
        ),
        dimension=(
            SemanticDimensionDefinition(
                dimension_type=(
                    "time" if member_type == "time_dimension" else data_type
                ),
                time_granularity=("day" if member_type == "time_dimension" else None),
                primary_key=False,
            )
            if not is_measure
            else None
        ),
    )


def _snapshot():
    return SemanticModelSnapshot(
        release_version="release-1",
        cubes=(),
        joins=(),
        members=(
            _member("ecommerce.gmv", "measure", "number", "fact_order.amount"),
            _member(
                "ecommerce.order_date",
                "time_dimension",
                "time",
                "fact_order.order_date",
            ),
            _member(
                "ecommerce.region_name",
                "dimension",
                "string",
                "dim_region.region_name",
            ),
            _member(
                "ecommerce.category",
                "dimension",
                "string",
                "dim_product.category",
            ),
            _member(
                "ecommerce.brand",
                "dimension",
                "string",
                "dim_product.brand",
            ),
        ),
    )


class _SemanticRepository:
    async def get_active_snapshot(self):
        return _snapshot()


class _MetricExecution:
    def __init__(
        self,
        *,
        main_error=False,
        reconcile=True,
        drill_error=False,
        drill_runtime_error=False,
        missing_member=False,
        deeper_truncated=False,
        empty_main=False,
        null_main=False,
        null_metric_member=False,
        baseline_group_error=False,
        current_region_rows=None,
        trend_rows=None,
    ):
        self.main_error = main_error
        self.reconcile = reconcile
        self.drill_error = drill_error
        self.drill_runtime_error = drill_runtime_error
        self.missing_member = missing_member
        self.deeper_truncated = deeper_truncated
        self.empty_main = empty_main
        self.null_main = null_main
        self.null_metric_member = null_metric_member
        self.baseline_group_error = baseline_group_error
        self.current_region_rows = current_region_rows
        self.trend_rows = trend_rows
        self.calls = []

    async def execute(self, request):
        query = request.cube_query
        self.calls.append(query)
        dimensions = query.get("dimensions", [])
        time_dimensions = query.get("timeDimensions", [])
        current = (
            time_dimensions
            and time_dimensions[0].get("dateRange", [None])[0] == "2026-08-01"
        )
        if self.main_error and not dimensions:
            raise QueryExecutionError("cube_timeout", "Cube timeout", True)
        if self.drill_error and dimensions == ["ecommerce.category"]:
            raise QueryExecutionError("cube_unavailable", "Cube unavailable", True)
        if self.drill_runtime_error and dimensions == ["ecommerce.category"]:
            raise RuntimeError("unexpected drill failure")
        if self.baseline_group_error and dimensions and not current:
            raise QueryExecutionError("cube_unavailable", "Cube unavailable", True)
        if time_dimensions and time_dimensions[0].get("granularity"):
            if self.trend_rows is not None:
                return MetricExecutionResult(self.trend_rows, query, True)
            rows = [
                {"ecommerce.order_date": f"2026-08-0{index}", "ecommerce.gmv": value}
                for index, value in ((1, "30"), (2, "30"), (3, "40"))
            ]
            return MetricExecutionResult(rows, query, True)
        if not dimensions:
            if self.empty_main:
                return MetricExecutionResult([], query, True)
            if self.null_main:
                return MetricExecutionResult([{"ecommerce.gmv": None}], query, True)
            if self.deeper_truncated:
                value = "70" if current else "50"
            else:
                value = "100" if current else "80"
            return MetricExecutionResult([{"ecommerce.gmv": value}], query, True)

        dimension = dimensions[0]
        if dimension == "ecommerce.region_name":
            if current and self.current_region_rows is not None:
                return MetricExecutionResult(self.current_region_rows, query, True)
            if self.deeper_truncated:
                values = {"华东": "70"} if current else {"华东": "50"}
            elif self.missing_member:
                values = (
                    {"A": "50", "B": "30", "C": "20"}
                    if current
                    else {"A": "50", "B": "30"}
                )
            elif self.null_metric_member:
                values = (
                    {"A": "50", "B": "30", "C": "20"}
                    if current
                    else {"A": "50", "B": None}
                )
            elif not self.reconcile and current:
                values = {"华东": "60", "华北": "30"}
            else:
                values = (
                    {"华东": "70", "华北": "30"}
                    if current
                    else {"华东": "50", "华北": "30"}
                )
        elif dimension == "ecommerce.category":
            values = (
                {"家居": "45", "服饰": "25"}
                if current
                else {"家居": "40", "服饰": "10"}
            )
        elif dimension == "ecommerce.brand":
            values = (
                {"品牌A": "15", "品牌B": "10"}
                if current
                else {"品牌A": "5", "品牌B": "5"}
            )
        else:
            values = {}
        rows = [
            {dimension: member, "ecommerce.gmv": value}
            for member, value in values.items()
        ]
        return MetricExecutionResult(rows, query, True)


class _GraphRepository:
    async def list_business_release_versions(self):
        return ["graph-1"]


class _GraphEvidence:
    def __init__(self, *, degraded=False, error=False):
        self.degraded = degraded
        self.error = error
        self.repository = _GraphRepository()
        self.last_returned = None

    async def recall_for_members(self, *, members, release_version, permissions):
        if self.error:
            raise RuntimeError("graph unavailable")
        node = KnowledgeGraphNode(
            node_id="member:measure:ecommerce:gmv",
            node_type="semantic_member",
            title="GMV",
            description="",
            payload={"member_type": "measure"},
            source="test",
            confidence=1.0,
            release_version=release_version,
        )
        self.last_returned = Evidence(
            evidence_id=f"graph:{release_version}",
            source="knowledge_graph",
            verified=False,
            payload={
                "degraded": self.degraded,
                "nodes": [] if self.degraded else [node],
                "edges": [],
                "paths": [],
            },
            graph_snapshot_version=release_version,
        )
        return self.last_returned


class _Narrative:
    def __init__(self, error=None):
        self.error = error
        self.evidence = None
        self.facts = None
        self.blocks = None
        self.calls = 0

    async def summarize(self, *, blocks, evidence, facts, instruction, budget):
        self.calls += 1
        self.blocks = blocks
        self.evidence = evidence
        self.facts = facts
        if self.error is not None:
            raise self.error
        overview_ref = next(
            evidence_id
            for evidence_id, item in evidence.items()
            if "change_rate" in item.payload
        )
        current_ref = evidence[overview_ref].parent_evidence_ids[0]
        current_fact = next(
            fact for fact in facts.values() if fact.evidence_id == current_ref
        )
        return NarrativeResult(
            claims=(
                InsightClaim(
                    text="100",
                    claim_type="trend",
                    evidence_refs=(current_fact.evidence_id,),
                    claim_form="metric_value",
                    fact_ids=(current_fact.fact_id,),
                    text_template=f"{{{{{current_fact.fact_id}.display}}}}",
                ),
            ),
            rejected_count=2,
        )


class _Audit:
    def __init__(self):
        self.records = []

    async def record(self, **kwargs):
        self.records.append(kwargs)


class _ConcurrentGuardSession:
    """模拟请求级 AsyncSession 的并发护栏：提交进行中禁止并发操作。"""

    def __init__(self):
        self.saved = []
        self._pending = None
        self._provisioning = False

    def add(self, model):
        if self._provisioning:
            raise InvalidRequestError(
                "This session is provisioning a new connection; "
                "concurrent operations are not permitted"
            )
        self._pending = model

    async def commit(self):
        if self._provisioning:
            raise InvalidRequestError(
                "This session is provisioning a new connection; "
                "concurrent operations are not permitted"
            )
        self._provisioning = True
        try:
            await asyncio.sleep(0)
            model = self._pending
            json.dumps(model.metric_query)
            json.dumps(model.cube_query)
            json.dumps(model.roles)
            json.dumps(model.allowed_department_ids)
            self.saved.append(self._pending)
            self._pending = None
        finally:
            self._provisioning = False

    async def rollback(self):
        self._pending = None
        self._provisioning = False


class _Writer:
    def __init__(self, error=None):
        self.error = error
        self.report = None

    async def save(self, report):
        self.report = report
        if self.error is not None:
            raise self.error
        return "report-1"


class _Provider:
    def __init__(self, plan):
        self.plan = plan

    async def resolve(self, request, snapshot, permissions):
        return self.plan


def _principal():
    snapshot = _snapshot()
    return QueryPrincipal(
        auth=AuthContext(
            user_id="user-1",
            username="analyst",
            roles=frozenset({"analyst"}),
            token_id="token-1",
            issued_at=1,
            expires_at=2,
        ),
        permissions=PermissionSnapshot(
            policy_version=1,
            allowed_metrics=frozenset({"ecommerce.gmv"}),
            allowed_tables=frozenset({"fact_order"}),
            allowed_columns=frozenset(
                member.source_column_id for member in snapshot.members
            ),
            allowed_department_ids=frozenset({"D001"}),
            sql_fallback_allowed=False,
        ),
    )


def _variables():
    return ReportVariables(
        current_period=AbsoluteTimeRange("2026-08-01", "2026-08-03"),
        comparison_period=AbsoluteTimeRange("2026-07-01", "2026-07-03"),
    )


def _request():
    return InsightReportRequest(
        metric_member="ecommerce.gmv",
        template_id="builtin.gmv.monthly",
        variables=_variables(),
        save_report=False,
    )


def _structure_plan(*, top_n=5):
    return AnalysisPlan(
        metric_member="ecommerce.gmv",
        time_dimension="ecommerce.order_date",
        variables=replace(
            _variables(),
            drill_dimensions=("ecommerce.region_name",),
        ),
        trend_granularity="day",
        top_n=top_n,
        blocks=(
            BlockDefinition("overview", "metric_overview", "指标概览"),
            BlockDefinition(
                "structure",
                "structure_contribution",
                "结构贡献",
                depends_on=("overview",),
            ),
        ),
    )


def _service(
    metric,
    *,
    graph=None,
    narrative=None,
    provider=None,
    audit=None,
    writer=None,
    metrics=None,
    max_queries=32,
):
    return InsightReportService(
        semantic_model_repository=_SemanticRepository(),
        template_provider=provider or BuiltinInsightTemplateProvider(),
        metric_execution=metric,
        graph_evidence_service=graph or _GraphEvidence(),
        narrative_service=narrative or _Narrative(),
        config=InsightReportConfig(
            enabled=False,
            request_timeout_seconds=90,
            max_queries=max_queries,
            max_members=500,
            max_cube_concurrency=2,
            max_llm_calls=2,
        ),
        query_audit_service=audit,
        report_writer=writer,
        metrics=metrics or QueryMetrics(),
    )


class InsightReportServiceTest(unittest.IsolatedAsyncioTestCase):
    async def test_main_metric_failure_emits_single_error(self):
        metric = _MetricExecution(main_error=True)
        metrics = QueryMetrics()
        service = _service(metric, metrics=metrics)

        events = [
            event
            async for event in service.generate(
                _request(),
                _principal(),
                "request-1",
            )
        ]

        self.assertEqual("cube_timeout", events[-1]["code"])
        self.assertFalse(any(event["type"] == "report_result" for event in events))
        self.assertEqual(1, sum(event["type"] == "error" for event in events))
        self.assertEqual(
            1,
            metrics.snapshot()["errors_by_code"]["cube_timeout"],
        )

    async def test_missing_main_metric_rows_fail_report(self):
        service = _service(_MetricExecution(empty_main=True))

        events = [
            event
            async for event in service.generate(
                _request(),
                _principal(),
                "request-1",
            )
        ]

        self.assertEqual("insight_metric_value_missing", events[-1]["code"])
        self.assertFalse(events[-1]["retryable"])
        self.assertEqual(1, sum(event["type"] == "error" for event in events))
        self.assertFalse(any(event["type"] == "report_result" for event in events))
        self.assertFalse(any(event["type"] == "analysis_block" for event in events))

    async def test_null_main_metric_value_fails_report(self):
        service = _service(_MetricExecution(null_main=True))

        events = [
            event
            async for event in service.generate(
                _request(),
                _principal(),
                "request-1",
            )
        ]

        self.assertEqual("insight_metric_value_missing", events[-1]["code"])
        self.assertFalse(events[-1]["retryable"])
        self.assertEqual(1, sum(event["type"] == "error" for event in events))
        self.assertFalse(any(event["type"] == "report_result" for event in events))
        self.assertFalse(any(event["type"] == "analysis_block" for event in events))

    async def test_missing_main_metric_fails_even_without_overview_block(self):
        plan = AnalysisPlan(
            metric_member="ecommerce.gmv",
            time_dimension="ecommerce.order_date",
            variables=replace(
                _variables(),
                drill_dimensions=("ecommerce.region_name",),
            ),
            trend_granularity="day",
            blocks=(
                BlockDefinition(
                    "structure",
                    "structure_contribution",
                    "结构贡献",
                ),
            ),
        )
        service = _service(
            _MetricExecution(empty_main=True),
            provider=_Provider(plan),
        )

        events = [
            event
            async for event in service.generate(
                InsightReportRequest("ecommerce.gmv", None, plan.variables, False),
                _principal(),
                "request-1",
            )
        ]

        self.assertEqual("insight_metric_value_missing", events[-1]["code"])
        self.assertEqual(1, sum(event["type"] == "error" for event in events))
        self.assertFalse(any(event["type"] == "report_result" for event in events))
        self.assertFalse(any(event["type"] == "analysis_block" for event in events))

    async def test_graph_and_llm_failure_preserve_numeric_blocks(self):
        service = _service(
            _MetricExecution(),
            graph=_GraphEvidence(degraded=True),
            narrative=_Narrative(
                QueryExecutionError(
                    "insight_llm_validation_failed",
                    "AI归纳未通过证据校验",
                    False,
                )
            ),
        )
        metrics = service.metrics

        events = [
            event
            async for event in service.generate(
                _request(),
                _principal(),
                "request-1",
            )
        ]

        self.assertTrue(
            any(event.get("block_type") == "change_contribution" for event in events)
        )
        self.assertEqual("report_result", events[-1]["type"])
        self.assertEqual("partial", events[-1]["status"])
        self.assertEqual(
            1,
            sum(event["type"] == "report_result" for event in events),
        )
        snapshot = metrics.snapshot()
        self.assertEqual(1, snapshot["partials_total"])
        self.assertEqual(0, snapshot["successes_total"])
        self.assertEqual(1, snapshot["routes"]["insight"])

    async def test_reconciliation_failure_stops_drilldown(self):
        metric = _MetricExecution(reconcile=False)
        service = _service(metric)

        events = [
            event
            async for event in service.generate(
                _request(),
                _principal(),
                "request-1",
            )
        ]

        contribution = next(
            event
            for event in events
            if event.get("block_type") == "change_contribution"
        )
        self.assertEqual("partial", contribution["status"])
        drilldown = next(
            event for event in events if event.get("block_type") == "drilldown"
        )
        self.assertEqual("error", drilldown["status"])
        self.assertEqual(5, len(metric.calls))

    async def test_unexpected_drill_failure_degrades_only_drilldown(self):
        service = _service(_MetricExecution(drill_runtime_error=True))

        events = [
            event
            async for event in service.generate(
                _request(),
                _principal(),
                "request-1",
            )
        ]

        drilldown = next(
            event for event in events if event.get("block_type") == "drilldown"
        )
        self.assertEqual("partial", drilldown["status"])
        self.assertEqual("query_failed", drilldown["data"]["stop_reason"])
        self.assertFalse(any(event["type"] == "error" for event in events))
        self.assertEqual("partial", events[-1]["status"])

    async def test_truncated_drilldown_reports_truncation_not_reconciliation(self):
        service = _service(_MetricExecution(deeper_truncated=True))

        with patch("app.services.insight_query_planner.app_config.cube.max_limit", 2):
            events = [
                event
                async for event in service.generate(
                    _request(),
                    _principal(),
                    "request-1",
                )
            ]

        drilldown = next(
            event for event in events if event.get("block_type") == "drilldown"
        )
        self.assertEqual("partial", drilldown["status"])
        self.assertEqual("truncated", drilldown["data"]["stop_reason"])
        self.assertIn("上限", drilldown["warnings"][-1])

    async def test_save_without_writer_fails_before_cube(self):
        metric = _MetricExecution()
        service = _service(metric)

        events = [
            event
            async for event in service.generate(
                replace(_request(), save_report=True),
                _principal(),
                "request-1",
            )
        ]

        self.assertEqual("insight_report_store_unavailable", events[-1]["code"])
        self.assertEqual(0, len(metric.calls))
        self.assertEqual(1, len(events))

    async def test_query_budget_rejection_is_audited(self):
        metric = _MetricExecution()
        audit = _Audit()
        service = _service(metric, audit=audit, max_queries=2)

        events = [
            event
            async for event in service.generate(
                _request(),
                _principal(),
                "request-1",
            )
        ]

        self.assertEqual("report_result", events[-1]["type"])
        self.assertEqual("partial", events[-1]["status"])
        self.assertFalse(any(event["type"] == "error" for event in events))
        self.assertEqual(2, len(metric.calls))
        self.assertEqual("error", audit.records[-1]["outcome"])
        self.assertEqual(
            "insight_query_budget_exhausted",
            audit.records[-1]["error_code"],
        )
        self.assertEqual(
            "change_contribution",
            audit.records[-1]["insight_context"]["block_id"],
        )

    async def test_successful_gmv_report_emits_traceable_blocks(self):
        audit = _Audit()
        narrative = _Narrative()
        graph_fake = _GraphEvidence()
        service = _service(
            _MetricExecution(),
            audit=audit,
            narrative=narrative,
            graph=graph_fake,
        )

        events = [
            event
            async for event in service.generate(
                _request(),
                _principal(),
                "request-1",
            )
        ]

        block_types = [
            event["block_type"] for event in events if event["type"] == "analysis_block"
        ]
        self.assertEqual(
            [
                "metric_overview",
                "trend",
                "change_contribution",
                "drilldown",
                "knowledge_graph_context",
                "ai_summary",
            ],
            block_types,
        )
        overview = next(
            event for event in events if event.get("block_type") == "metric_overview"
        )
        self.assertEqual("100", overview["data"]["current"])
        self.assertEqual("80", overview["data"]["baseline"])
        self.assertEqual("20", overview["data"]["change"])
        self.assertEqual("0.25", overview["data"]["change_rate"])
        drilldown = next(
            event for event in events if event.get("block_type") == "drilldown"
        )
        self.assertEqual(3, len(drilldown["data"]["levels"]))
        self.assertEqual("max_depth_reached", drilldown["data"]["stop_reason"])
        contribution = next(
            event
            for event in events
            if event.get("block_type") == "change_contribution"
        )
        for row in contribution["data"]["rows"]:
            self.assertNotIn("structure_share", row)
        for level in drilldown["data"]["levels"]:
            for row in level["rows"]:
                self.assertNotIn("structure_share", row)
        graph = next(
            event
            for event in events
            if event.get("block_type") == "knowledge_graph_context"
        )
        self.assertEqual(
            "member:measure:ecommerce:gmv",
            graph["data"]["nodes"][0]["node_id"],
        )
        evidence = narrative.evidence
        facts = narrative.facts
        self.assertEqual(15, len(evidence))
        self.assertEqual(39, len(facts))
        for evidence_id, item in evidence.items():
            self.assertRegex(evidence_id, r"^ev_\d{6}$")
            self.assertEqual(evidence_id, item.evidence_id)
            for parent_id in item.parent_evidence_ids:
                self.assertIn(parent_id, evidence)
        for position, (fact_id, fact) in enumerate(facts.items(), start=1):
            self.assertEqual(f"fact_{position:06d}", fact_id)
            self.assertEqual(fact_id, fact.fact_id)
            self.assertIn(fact.evidence_id, evidence)
            self.assertTrue(evidence[fact.evidence_id].verified)
            self.assertTrue(evidence[fact.evidence_id].complete)
            for source_fact_id in fact.source_fact_ids:
                self.assertIn(source_fact_id, facts)
        block_refs = [
            ref
            for event in events
            if event["type"] == "analysis_block"
            for ref in event["evidence_refs"]
        ]
        for ref in block_refs:
            self.assertIn(ref, evidence)
        overview_refs = overview["evidence_refs"]
        current_raw = evidence[overview_refs[0]]
        self.assertEqual(
            "ecommerce.gmv",
            current_raw.payload["query_bindings"]["metric_member"],
        )
        self.assertEqual("current", current_raw.payload["query_bindings"]["period"])
        self.assertEqual(
            {"start": "2026-08-01", "end": "2026-08-03"},
            current_raw.payload["query_bindings"]["time_range"],
        )
        self.assertRegex(current_raw.payload["query_fingerprint"], r"^[0-9a-f]{64}$")
        comparison_raw = evidence[overview_refs[1]]
        self.assertEqual(
            "comparison", comparison_raw.payload["query_bindings"]["period"]
        )
        overview_derived = evidence[overview_refs[2]]
        self.assertEqual(
            (overview_refs[0], overview_refs[1]),
            overview_derived.parent_evidence_ids,
        )
        drilldown_refs = drilldown["evidence_refs"]
        self.assertEqual(
            contribution["evidence_refs"][:2],
            drilldown_refs[:2],
        )
        drilled_raw = next(
            item
            for item in evidence.values()
            if item.payload.get("query_bindings", {}).get("dimension_path")
            == ["ecommerce.region_name", "ecommerce.category"]
        )
        self.assertEqual(
            [
                {
                    "member": "ecommerce.region_name",
                    "operator": "equals",
                    "values": ["华东"],
                }
            ],
            drilled_raw.payload["query_bindings"]["parent_filters"],
        )
        self.assertEqual("current", drilled_raw.payload["query_bindings"]["period"])
        graph_evidence = next(
            item for item in evidence.values() if item.source == "knowledge_graph"
        )
        self.assertFalse(graph_evidence.verified)
        self.assertEqual("graph-1", graph_evidence.graph_snapshot_version)
        self.assertEqual("graph:graph-1", graph_fake.last_returned.evidence_id)
        ai = next(event for event in events if event.get("block_type") == "ai_summary")
        self.assertEqual({"claims", "validation"}, set(ai["data"]))
        self.assertEqual({"rejected_count": 2}, ai["data"]["validation"])
        for claim in ai["data"]["claims"]:
            self.assertEqual({"text", "claim_type", "evidence_refs"}, set(claim))
        overview_current_fact = next(
            fact for fact in facts.values() if fact.evidence_id == overview_refs[0]
        )
        overview_baseline_fact = next(
            fact for fact in facts.values() if fact.evidence_id == overview_refs[1]
        )
        overview_change_fact = next(
            fact
            for fact in facts.values()
            if fact.evidence_id == overview_refs[2] and fact.value_kind == "change"
        )
        overview_rate_fact = next(
            fact
            for fact in facts.values()
            if fact.evidence_id == overview_refs[2] and fact.value_kind == "change_rate"
        )
        self.assertEqual(
            "2026-08-01至2026-08-03", overview_current_fact.period["label"]
        )
        self.assertEqual(
            (overview_current_fact.fact_id, overview_baseline_fact.fact_id),
            overview_change_fact.source_fact_ids,
        )
        self.assertEqual(
            (overview_change_fact.fact_id, overview_baseline_fact.fact_id),
            overview_rate_fact.source_fact_ids,
        )
        self.assertEqual(("25%",), overview_rate_fact.display_literals)
        self.assertEqual("completed", events[-1]["status"])
        self.assertEqual(9, len(audit.records))
        self.assertEqual(
            list(range(1, 10)),
            [record["sequence"] for record in audit.records],
        )
        contribution_fact = next(
            fact
            for fact in facts.values()
            if fact.evidence_id == contribution["evidence_refs"][-1]
            and fact.value_kind == "change"
            and fact.member == "华东"
        )
        contribution_claim = InsightClaim(
            text="模型伪造文本",
            claim_type="attribution",
            evidence_refs=(contribution_fact.evidence_id,),
            claim_form="member_increase",
            fact_ids=(contribution_fact.fact_id,),
            text_template=(
                f"{{{{{contribution_fact.fact_id}.member}}}}变化"
                f"{{{{{contribution_fact.fact_id}.display}}}}"
            ),
        )
        valid = validate_claims(
            [contribution_claim],
            narrative.evidence,
            narrative.facts,
        )
        self.assertEqual("华东变化20", valid[0].text)
        category_derived = next(
            evidence_id
            for evidence_id, item in evidence.items()
            if item.payload.get("dimension") == "ecommerce.category"
        )
        drill_fact = next(
            fact
            for fact in facts.values()
            if fact.evidence_id == category_derived
            and fact.value_kind == "change"
            and fact.member == "服饰"
        )
        drill_claim = InsightClaim(
            text="",
            claim_type="attribution",
            evidence_refs=(category_derived,),
            claim_form="member_increase",
            fact_ids=(drill_fact.fact_id,),
            text_template=(
                f"{{{{{drill_fact.fact_id}.member}}}}变化"
                f"{{{{{drill_fact.fact_id}.display}}}}"
            ),
        )
        valid = validate_claims(
            [drill_claim],
            narrative.evidence,
            narrative.facts,
        )
        self.assertEqual("服饰变化15", valid[0].text)

    async def test_trend_registers_only_returned_non_null_buckets(self):
        narrative = _Narrative()
        service = _service(
            _MetricExecution(
                trend_rows=[
                    {"ecommerce.order_date": "2026-08-01", "ecommerce.gmv": "30"},
                    {"ecommerce.order_date": "2026-08-02", "ecommerce.gmv": None},
                    {"ecommerce.order_date": "2026-08-03", "ecommerce.gmv": "40"},
                ]
            ),
            narrative=narrative,
        )

        events = [
            event
            async for event in service.generate(
                _request(),
                _principal(),
                "request-1",
            )
        ]

        trend = next(event for event in events if event.get("block_type") == "trend")
        facts = [
            fact
            for fact in narrative.facts.values()
            if fact.evidence_id == trend["evidence_refs"][0]
        ]
        self.assertEqual(["30", "40"], [fact.value for fact in facts])
        self.assertEqual(
            ["2026-08-01", "2026-08-03"],
            [fact.period["label"] for fact in facts],
        )
        self.assertTrue(all(fact.value_kind == "current" for fact in facts))

    async def test_real_current_baseline_facts_support_strict_metric_comparison(self):
        plan = AnalysisPlan(
            metric_member="ecommerce.gmv",
            time_dimension="ecommerce.order_date",
            variables=_variables(),
            trend_granularity="day",
            blocks=(
                BlockDefinition("overview", "metric_overview", "指标概览"),
                BlockDefinition(
                    "summary",
                    "ai_summary",
                    "智能总结",
                    depends_on=("overview",),
                ),
            ),
        )
        narrative = _Narrative()
        service = _service(
            _MetricExecution(),
            provider=_Provider(plan),
            narrative=narrative,
        )

        events = [
            event
            async for event in service.generate(
                InsightReportRequest("ecommerce.gmv", None, plan.variables, False),
                _principal(),
                "request-1",
            )
        ]

        overview = next(
            event for event in events if event.get("block_id") == "overview"
        )
        current_ref, baseline_ref = overview["evidence_refs"][:2]
        current = next(
            fact
            for fact in narrative.facts.values()
            if fact.evidence_id == current_ref and fact.value_kind == "current"
        )
        baseline = next(
            fact
            for fact in narrative.facts.values()
            if fact.evidence_id == baseline_ref and fact.value_kind == "baseline"
        )
        claim = InsightClaim(
            text="模型伪造文本",
            claim_type="trend",
            evidence_refs=(current_ref, baseline_ref),
            claim_form="metric_value",
            fact_ids=(current.fact_id, baseline.fact_id),
            text_template=(
                f"{{{{{current.fact_id}.period_label}}}}为"
                f"{{{{{current.fact_id}.display}}}}，对比"
                f"{{{{{baseline.fact_id}.period_label}}}}为"
                f"{{{{{baseline.fact_id}.display}}}}"
            ),
        )

        valid = validate_claims((claim,), narrative.evidence, narrative.facts)
        self.assertEqual(
            ["2026-08-01至2026-08-03为100，对比2026-07-01至2026-07-03为80"],
            [item.text for item in valid],
        )

        baseline_source = baseline.period["source_scopes"][baseline_ref]
        rejected = (
            ("metric", replace(baseline, metric_member="ecommerce.orders")),
            (
                "filters",
                replace(
                    baseline,
                    filters=(
                        {
                            "member": "ecommerce.channel",
                            "operator": "equals",
                            "values": ["线上"],
                        },
                    ),
                ),
            ),
            ("member", replace(baseline, member="华东")),
            (
                "dimension_path",
                replace(
                    baseline,
                    dimension_path=(
                        {"member": "ecommerce.region_name", "value": "华东"},
                    ),
                ),
            ),
            ("value_kind", replace(baseline, value_kind="current")),
            (
                "period_kind",
                replace(baseline, period={**baseline.period, "kind": "current"}),
            ),
            (
                "period_start",
                replace(
                    baseline,
                    period={**baseline.period, "start": "2026-06-01"},
                ),
            ),
            (
                "fingerprint",
                replace(
                    baseline,
                    period={
                        **baseline.period,
                        "query_fingerprints": {baseline_ref: "tampered"},
                    },
                ),
            ),
            (
                "time_range",
                replace(
                    baseline,
                    period={
                        **baseline.period,
                        "time_ranges": {
                            baseline_ref: {
                                "start": "2026-06-01",
                                "end": "2026-07-03",
                            }
                        },
                    },
                ),
            ),
            (
                "source_period",
                replace(
                    baseline,
                    period={
                        **baseline.period,
                        "source_scopes": {
                            baseline_ref: {**baseline_source, "period": "current"}
                        },
                    },
                ),
            ),
        )
        for label, changed in rejected:
            with self.subTest(changed=label):
                facts = {current.fact_id: current, changed.fact_id: changed}
                self.assertEqual(
                    (),
                    validate_claims((claim,), narrative.evidence, facts),
                )

    async def test_derived_evidence_binds_source_context_and_drill_chain(self):
        narrative = _Narrative()
        service = _service(_MetricExecution(), narrative=narrative)

        events = [
            event
            async for event in service.generate(
                _request(),
                _principal(),
                "request-1",
            )
        ]

        evidence = narrative.evidence
        overview = next(
            event for event in events if event.get("block_type") == "metric_overview"
        )
        contribution = next(
            event
            for event in events
            if event.get("block_type") == "change_contribution"
        )
        drilldown = next(
            event for event in events if event.get("block_type") == "drilldown"
        )
        overview_raw_current = evidence[overview["evidence_refs"][0]]
        overview_raw_comparison = evidence[overview["evidence_refs"][1]]

        # 概览派生证据自身保存完整来源查询上下文，不依赖父 ID 间接追溯
        overview_derived = evidence[overview["evidence_refs"][2]]
        bindings = overview_derived.payload["query_bindings"]
        self.assertEqual("ecommerce.gmv", bindings.get("metric_member"))
        self.assertEqual("ecommerce.order_date", bindings.get("time_dimension"))
        self.assertEqual("release-1", bindings.get("metadata_release_version"))
        self.assertEqual([], bindings.get("filters"))
        self.assertEqual([], bindings.get("dimension_path"))
        self.assertEqual("change", bindings.get("period"))
        self.assertEqual(
            {
                overview_raw_current.evidence_id: {
                    "start": "2026-08-01",
                    "end": "2026-08-03",
                },
                overview_raw_comparison.evidence_id: {
                    "start": "2026-07-01",
                    "end": "2026-07-03",
                },
            },
            bindings.get("time_ranges"),
        )
        self.assertEqual(
            {
                overview_raw_current.evidence_id: overview_raw_current.payload[
                    "query_fingerprint"
                ],
                overview_raw_comparison.evidence_id: overview_raw_comparison.payload[
                    "query_fingerprint"
                ],
            },
            overview_derived.payload.get("query_fingerprints"),
        )
        self.assertNotIn("query_fingerprint", overview_derived.payload)

        # 贡献派生证据继承首层归因查询上下文，并链接总量派生证据
        contribution_derived = evidence[contribution["evidence_refs"][-1]]
        self.assertIn(
            overview_derived.evidence_id,
            contribution_derived.parent_evidence_ids,
        )
        bindings = contribution_derived.payload["query_bindings"]
        self.assertEqual("ecommerce.gmv", bindings.get("metric_member"))
        self.assertEqual(["ecommerce.region_name"], bindings.get("dimension_path"))
        self.assertEqual([], bindings.get("parent_filters"))
        self.assertTrue(bindings.get("reconciled"))
        self.assertFalse(bindings.get("truncated"))
        self.assertEqual(
            {
                contribution["evidence_refs"][0]: evidence[
                    contribution["evidence_refs"][0]
                ].payload["query_fingerprint"],
                contribution["evidence_refs"][1]: evidence[
                    contribution["evidence_refs"][1]
                ].payload["query_fingerprint"],
            },
            contribution_derived.payload.get("query_fingerprints"),
        )

        # 下钻派生证据逐层表达“总量 → 选中父成员 → 本层成员”
        refs = drilldown["evidence_refs"]
        level_one = evidence[refs[2]]
        self.assertIn(
            overview_derived.evidence_id,
            level_one.parent_evidence_ids,
        )
        level_one_bindings = level_one.payload["query_bindings"]
        self.assertNotIn("parent_member", level_one_bindings)
        self.assertEqual(
            {"dimension": "ecommerce.region_name", "value": "华东"},
            level_one_bindings.get("member"),
        )
        self.assertEqual(
            ["ecommerce.region_name"],
            level_one_bindings.get("dimension_path"),
        )

        level_two = evidence[refs[5]]
        self.assertEqual(
            (refs[3], refs[4], refs[2]),
            level_two.parent_evidence_ids,
        )
        level_two_bindings = level_two.payload["query_bindings"]
        self.assertEqual(
            {"dimension": "ecommerce.region_name", "value": "华东"},
            level_two_bindings.get("parent_member"),
        )
        self.assertEqual(
            {"dimension": "ecommerce.category", "value": "服饰"},
            level_two_bindings.get("member"),
        )
        self.assertEqual(
            ["ecommerce.region_name", "ecommerce.category"],
            level_two_bindings.get("dimension_path"),
        )
        self.assertEqual(
            [
                {
                    "member": "ecommerce.region_name",
                    "operator": "equals",
                    "values": ["华东"],
                }
            ],
            level_two_bindings.get("parent_filters"),
        )
        # 反例：本层指纹必须来自本层原始查询，不得沿用上一层派生证据
        self.assertEqual(
            {
                refs[3]: evidence[refs[3]].payload["query_fingerprint"],
                refs[4]: evidence[refs[4]].payload["query_fingerprint"],
            },
            level_two.payload.get("query_fingerprints"),
        )
        self.assertNotEqual(
            evidence[refs[0]].payload["query_fingerprint"],
            level_two.payload["query_fingerprints"][refs[3]],
        )
        level_two_change_fact = next(
            fact
            for fact in narrative.facts.values()
            if fact.evidence_id == refs[5]
            and fact.value_kind == "change"
            and fact.member == "服饰"
        )
        parent_filter = {
            "member": "ecommerce.region_name",
            "operator": "equals",
            "values": ["华东"],
        }
        self.assertEqual((parent_filter,), level_two_change_fact.filters)
        self.assertEqual("2026-08-01", level_two_change_fact.period["start"])
        self.assertEqual("2026-08-03", level_two_change_fact.period["end"])
        self.assertEqual(
            "2026-07-01",
            level_two_change_fact.period["baseline"]["start"],
        )
        self.assertEqual(
            "2026-07-03",
            level_two_change_fact.period["baseline"]["end"],
        )
        self.assertEqual(
            level_two.payload["query_fingerprints"],
            level_two_change_fact.period["query_fingerprints"],
        )
        self.assertEqual(
            level_two_bindings["time_ranges"],
            level_two_change_fact.period["time_ranges"],
        )
        self.assertEqual(
            level_two_bindings["source_scopes"],
            level_two_change_fact.period["source_scopes"],
        )
        self.assertEqual(refs[5], level_two_change_fact.evidence_id)

        level_three = evidence[refs[8]]
        self.assertEqual(
            (refs[6], refs[7], refs[5]),
            level_three.parent_evidence_ids,
        )
        level_three_bindings = level_three.payload["query_bindings"]
        self.assertEqual(
            {"dimension": "ecommerce.category", "value": "服饰"},
            level_three_bindings.get("parent_member"),
        )
        self.assertNotIn("member", level_three_bindings)

    async def test_structure_contribution_does_not_expose_net_change_fields(self):
        plan = AnalysisPlan(
            metric_member="ecommerce.gmv",
            time_dimension="ecommerce.order_date",
            variables=replace(
                _variables(),
                drill_dimensions=("ecommerce.region_name",),
            ),
            trend_granularity="day",
            blocks=(
                BlockDefinition("overview", "metric_overview", "指标概览"),
                BlockDefinition(
                    "structure",
                    "structure_contribution",
                    "结构贡献",
                    depends_on=("overview",),
                ),
            ),
        )
        metric = _MetricExecution()
        audit = _Audit()
        service = _service(metric, provider=_Provider(plan), audit=audit)

        events = [
            event
            async for event in service.generate(
                InsightReportRequest("ecommerce.gmv", None, plan.variables, False),
                _principal(),
                "request-1",
            )
        ]

        structure = next(
            event
            for event in events
            if event.get("block_type") == "structure_contribution"
        )
        self.assertEqual("success", structure["status"])
        self.assertTrue(structure["data"]["reconciled"])
        self.assertEqual(
            {"华东": "0.7", "华北": "0.3"},
            {
                row["member"]: row["structure_share"]
                for row in structure["data"]["rows"]
            },
        )
        payload = json.dumps(structure["data"], ensure_ascii=False)
        self.assertNotIn("net_change_share", payload)
        self.assertNotIn("baseline", payload)
        self.assertNotIn("change", payload)
        # 结构块只查询本期：总量两期 + 本期分组，共 3 次查询
        self.assertEqual(3, len(metric.calls))
        block_ids = {record["insight_context"]["block_id"] for record in audit.records}
        self.assertEqual({"overview", "structure"}, block_ids)

    async def test_incomplete_structure_hides_unmapped_share(self):
        plan = _structure_plan()
        plan = replace(
            plan,
            blocks=(
                *plan.blocks,
                BlockDefinition(
                    "ai",
                    "ai_summary",
                    "AI归纳",
                    depends_on=("overview", "structure"),
                ),
            ),
        )
        narrative = _Narrative()
        service = _service(
            _MetricExecution(
                current_region_rows=[
                    {"ecommerce.region_name": "A", "ecommerce.gmv": "50"},
                    {"ecommerce.region_name": "B", "ecommerce.gmv": "30"},
                    {"ecommerce.region_name": None, "ecommerce.gmv": "20"},
                    {"ecommerce.region_name": "C", "ecommerce.gmv": None},
                ]
            ),
            provider=_Provider(plan),
            narrative=narrative,
        )

        events = [
            event
            async for event in service.generate(
                InsightReportRequest("ecommerce.gmv", None, plan.variables, False),
                _principal(),
                "request-1",
            )
        ]

        structure = next(
            event
            for event in events
            if event.get("block_type") == "structure_contribution"
        )
        self.assertEqual("partial", structure["status"])
        self.assertFalse(structure["data"]["reconciled"])
        self.assertEqual(
            {"A": None, "B": None, "未映射": None},
            {
                row["member"]: row["structure_share"]
                for row in structure["data"]["rows"]
            },
        )
        self.assertFalse(
            any(
                fact.evidence_id == structure["evidence_refs"][-1]
                for fact in narrative.facts.values()
            )
        )

    async def test_negative_member_hides_topn_other_structure_share(self):
        plan = _structure_plan(top_n=1)
        service = _service(
            _MetricExecution(
                current_region_rows=[
                    {"ecommerce.region_name": "A", "ecommerce.gmv": "90"},
                    {"ecommerce.region_name": "B", "ecommerce.gmv": "20"},
                    {"ecommerce.region_name": "C", "ecommerce.gmv": "-10"},
                ]
            ),
            provider=_Provider(plan),
        )

        events = [
            event
            async for event in service.generate(
                InsightReportRequest("ecommerce.gmv", None, plan.variables, False),
                _principal(),
                "request-1",
            )
        ]

        structure = next(
            event
            for event in events
            if event.get("block_type") == "structure_contribution"
        )
        self.assertTrue(structure["data"]["reconciled"])
        rows = {row["member"]: row for row in structure["data"]["rows"]}
        self.assertEqual({"A", "其他"}, set(rows))
        self.assertEqual("10", rows["其他"]["current"])
        self.assertIsNone(rows["A"]["structure_share"])
        self.assertIsNone(rows["其他"]["structure_share"])

    async def test_complete_structure_projects_other_and_unmapped_shares(self):
        plan = _structure_plan(top_n=1)
        service = _service(
            _MetricExecution(
                current_region_rows=[
                    {"ecommerce.region_name": "A", "ecommerce.gmv": "50"},
                    {"ecommerce.region_name": "B", "ecommerce.gmv": "20"},
                    {"ecommerce.region_name": "C", "ecommerce.gmv": "10"},
                    {"ecommerce.region_name": None, "ecommerce.gmv": "20"},
                ]
            ),
            provider=_Provider(plan),
        )

        events = [
            event
            async for event in service.generate(
                InsightReportRequest("ecommerce.gmv", None, plan.variables, False),
                _principal(),
                "request-1",
            )
        ]

        structure = next(
            event
            for event in events
            if event.get("block_type") == "structure_contribution"
        )
        self.assertEqual("success", structure["status"])
        self.assertTrue(structure["data"]["reconciled"])
        self.assertEqual(
            {"A": "0.5", "其他": "0.3", "未映射": "0.2"},
            {
                row["member"]: row["structure_share"]
                for row in structure["data"]["rows"]
            },
        )

    async def test_structure_registers_only_reconciled_display_share_facts(self):
        plan = _structure_plan(top_n=1)
        plan = replace(
            plan,
            blocks=(
                *plan.blocks,
                BlockDefinition(
                    "ai",
                    "ai_summary",
                    "AI归纳",
                    depends_on=("overview", "structure"),
                ),
            ),
        )
        narrative = _Narrative()
        service = _service(
            _MetricExecution(
                current_region_rows=[
                    {"ecommerce.region_name": "A", "ecommerce.gmv": "50"},
                    {"ecommerce.region_name": "B", "ecommerce.gmv": "20"},
                    {"ecommerce.region_name": "C", "ecommerce.gmv": "10"},
                    {"ecommerce.region_name": None, "ecommerce.gmv": "20"},
                ]
            ),
            provider=_Provider(plan),
            narrative=narrative,
        )

        events = [
            event
            async for event in service.generate(
                InsightReportRequest("ecommerce.gmv", None, plan.variables, False),
                _principal(),
                "request-1",
            )
        ]

        structure = next(
            event
            for event in events
            if event.get("block_type") == "structure_contribution"
        )
        facts = [
            fact
            for fact in narrative.facts.values()
            if fact.evidence_id == structure["evidence_refs"][-1]
        ]
        self.assertEqual(3, len(facts))
        self.assertTrue(all(fact.value_kind == "structure_share" for fact in facts))
        self.assertEqual(
            {
                "A": "50%",
                "其他（Top N 余量）": "30%",
                "未映射（空维度成员）": "20%",
            },
            {fact.member: fact.display_literals[0] for fact in facts},
        )
        for fact in facts:
            self.assertTrue(fact.source_fact_ids)
            self.assertTrue(
                all(source_id in narrative.facts for source_id in fact.source_fact_ids)
            )

    async def test_complete_periods_reconcile_new_and_lost_members(self):
        plan = AnalysisPlan(
            metric_member="ecommerce.gmv",
            time_dimension="ecommerce.order_date",
            variables=replace(
                _variables(),
                drill_dimensions=("ecommerce.region_name",),
            ),
            trend_granularity="day",
            empty_member_policy="missing",
            blocks=(
                BlockDefinition("overview", "metric_overview", "指标概览"),
                BlockDefinition(
                    "contribution",
                    "change_contribution",
                    "变化归因",
                    depends_on=("overview",),
                ),
            ),
        )
        service = _service(
            _MetricExecution(missing_member=True),
            provider=_Provider(plan),
        )

        events = [
            event
            async for event in service.generate(
                InsightReportRequest("ecommerce.gmv", None, plan.variables, False),
                _principal(),
                "request-1",
            )
        ]

        contribution = next(
            event
            for event in events
            if event.get("block_type") == "change_contribution"
        )
        self.assertEqual("success", contribution["status"])
        self.assertTrue(contribution["data"]["reconciled"])
        statuses = {
            row["member"]: row["status"] for row in contribution["data"]["rows"]
        }
        self.assertEqual("new", statuses["C"])
        self.assertEqual("present", statuses["A"])
        new_row = next(
            row for row in contribution["data"]["rows"] if row["member"] == "C"
        )
        self.assertEqual("0", new_row["baseline"])
        self.assertEqual("20", new_row["change"])
        self.assertEqual("completed", events[-1]["status"])

    async def test_baseline_group_failure_isolates_change_block(self):
        plan = AnalysisPlan(
            metric_member="ecommerce.gmv",
            time_dimension="ecommerce.order_date",
            variables=replace(
                _variables(),
                drill_dimensions=("ecommerce.region_name",),
            ),
            trend_granularity="day",
            blocks=(
                BlockDefinition("overview", "metric_overview", "指标概览"),
                BlockDefinition(
                    "structure",
                    "structure_contribution",
                    "结构贡献",
                    depends_on=("overview",),
                ),
                BlockDefinition(
                    "contribution",
                    "change_contribution",
                    "变化归因",
                    depends_on=("overview",),
                ),
                BlockDefinition(
                    "drilldown",
                    "drilldown",
                    "下钻",
                    depends_on=("contribution",),
                ),
                BlockDefinition(
                    "ai",
                    "ai_summary",
                    "AI归纳",
                    depends_on=("overview", "structure"),
                ),
            ),
        )
        metric = _MetricExecution(baseline_group_error=True)
        narrative = _Narrative()
        service = _service(metric, provider=_Provider(plan), narrative=narrative)

        events = [
            event
            async for event in service.generate(
                InsightReportRequest("ecommerce.gmv", None, plan.variables, False),
                _principal(),
                "request-1",
            )
        ]

        overview = next(
            event for event in events if event.get("block_type") == "metric_overview"
        )
        structure = next(
            event
            for event in events
            if event.get("block_type") == "structure_contribution"
        )
        self.assertEqual("success", structure["status"])
        self.assertTrue(structure["data"]["reconciled"])
        self.assertEqual(
            {"华东": "0.7", "华北": "0.3"},
            {
                row["member"]: row["structure_share"]
                for row in structure["data"]["rows"]
            },
        )
        self.assertEqual(2, len(structure["evidence_refs"]))
        contribution = next(
            event
            for event in events
            if event.get("block_type") == "change_contribution"
        )
        self.assertEqual("error", contribution["status"])
        drilldown = next(
            event for event in events if event.get("block_type") == "drilldown"
        )
        self.assertEqual("error", drilldown["status"])
        self.assertFalse(any(event["type"] == "error" for event in events))
        self.assertEqual("report_result", events[-1]["type"])
        self.assertEqual("partial", events[-1]["status"])
        self.assertEqual(
            1,
            sum(event["type"] == "report_result" for event in events),
        )
        # 结构派生证据只绑定本期来源，不虚构基期证据或指纹
        evidence = narrative.evidence
        structure_derived = evidence[structure["evidence_refs"][-1]]
        self.assertEqual(
            (structure["evidence_refs"][0], overview["evidence_refs"][2]),
            structure_derived.parent_evidence_ids,
        )
        bindings = structure_derived.payload["query_bindings"]
        self.assertEqual(
            {"current": [structure["evidence_refs"][0]]},
            bindings.get("period_index"),
        )
        self.assertEqual(
            {
                structure["evidence_refs"][0]: evidence[
                    structure["evidence_refs"][0]
                ].payload["query_fingerprint"]
            },
            structure_derived.payload.get("query_fingerprints"),
        )
        self.assertTrue(structure_derived.complete)
        self.assertTrue(bindings["reconciled"])
        self.assertEqual(4, len(metric.calls))

    async def test_topn_other_preserves_missing_member_semantics(self):
        plan = AnalysisPlan(
            metric_member="ecommerce.gmv",
            time_dimension="ecommerce.order_date",
            variables=replace(
                _variables(),
                drill_dimensions=("ecommerce.region_name",),
            ),
            trend_granularity="day",
            top_n=1,
            empty_member_policy="missing",
            blocks=(
                BlockDefinition("overview", "metric_overview", "指标概览"),
                BlockDefinition(
                    "contribution",
                    "change_contribution",
                    "变化归因",
                    depends_on=("overview",),
                ),
                BlockDefinition(
                    "ai",
                    "ai_summary",
                    "AI归纳",
                    depends_on=("contribution",),
                ),
            ),
        )
        narrative = _Narrative()
        service = _service(
            _MetricExecution(null_metric_member=True),
            provider=_Provider(plan),
            narrative=narrative,
        )

        events = [
            event
            async for event in service.generate(
                InsightReportRequest("ecommerce.gmv", None, plan.variables, False),
                _principal(),
                "request-1",
            )
        ]

        contribution = next(
            event
            for event in events
            if event.get("block_type") == "change_contribution"
        )
        self.assertEqual("partial", contribution["status"])
        self.assertFalse(contribution["data"]["reconciled"])
        other = next(
            row for row in contribution["data"]["rows"] if row["member"] == "其他"
        )
        self.assertEqual("missing", other["status"])
        for field in ("current", "baseline", "change", "net_change_share"):
            self.assertIsNone(other[field])
        # 基期分组含 NULL 指标值：基期原始证据不完整，派生证据同样不完整
        evidence = narrative.evidence
        comparison_raw = evidence[contribution["evidence_refs"][1]]
        self.assertFalse(comparison_raw.complete)
        derived = evidence[contribution["evidence_refs"][-1]]
        self.assertFalse(derived.complete)
        self.assertFalse(
            any(
                fact.evidence_id == derived.evidence_id
                for fact in narrative.facts.values()
            )
        )
        self.assertEqual(1, narrative.calls)
        self.assertEqual(["partial"], [block.status for block in narrative.blocks])

    async def test_ai_dependency_error_skips_llm(self):
        plan = AnalysisPlan(
            metric_member="ecommerce.gmv",
            time_dimension="ecommerce.order_date",
            variables=replace(
                _variables(),
                drill_dimensions=("ecommerce.region_name",),
            ),
            trend_granularity="day",
            blocks=(
                BlockDefinition("overview", "metric_overview", "指标概览"),
                BlockDefinition(
                    "contribution",
                    "change_contribution",
                    "变化归因",
                    depends_on=("overview",),
                ),
                BlockDefinition(
                    "summary",
                    "ai_summary",
                    "智能总结",
                    depends_on=("contribution",),
                ),
            ),
        )
        metric = _MetricExecution(baseline_group_error=True)
        narrative = _Narrative()
        service = _service(metric, provider=_Provider(plan), narrative=narrative)

        events = [
            event
            async for event in service.generate(
                InsightReportRequest("ecommerce.gmv", None, plan.variables, False),
                _principal(),
                "request-1",
            )
        ]

        summary = next(event for event in events if event.get("block_id") == "summary")
        self.assertEqual("error", summary["status"])
        self.assertEqual(0, narrative.calls)
        self.assertEqual(4, len(metric.calls))
        self.assertEqual("report_result", events[-1]["type"])

    async def test_graph_runs_at_independent_dag_position_with_display_order(self):
        plan = AnalysisPlan(
            metric_member="ecommerce.gmv",
            time_dimension="ecommerce.order_date",
            variables=_variables(),
            trend_granularity="day",
            blocks=(
                BlockDefinition(
                    "summary",
                    "ai_summary",
                    "智能总结",
                    depends_on=("overview",),
                    display_order=2,
                ),
                BlockDefinition(
                    "overview",
                    "metric_overview",
                    "指标概览",
                    display_order=1,
                ),
                BlockDefinition(
                    "graph",
                    "knowledge_graph_context",
                    "业务关系背景",
                    display_order=99,
                ),
            ),
        )
        service = _service(_MetricExecution(), provider=_Provider(plan))

        events = [
            event
            async for event in service.generate(
                InsightReportRequest("ecommerce.gmv", None, plan.variables, False),
                _principal(),
                "request-1",
            )
        ]

        blocks = [event for event in events if event["type"] == "analysis_block"]
        self.assertEqual(
            ["overview", "summary", "graph"],
            [block["block_id"] for block in blocks],
        )
        self.assertEqual([1, 2, 99], [block["display_order"] for block in blocks])

    async def test_same_fingerprint_reuses_budget_audit_and_projects_each_block(self):
        plan = AnalysisPlan(
            metric_member="ecommerce.gmv",
            time_dimension="ecommerce.order_date",
            variables=replace(
                _variables(),
                drill_dimensions=("ecommerce.region_name",),
            ),
            trend_granularity="day",
            blocks=(
                BlockDefinition("overview", "metric_overview", "指标概览"),
                BlockDefinition(
                    "structure",
                    "structure_contribution",
                    "结构贡献",
                    depends_on=("overview",),
                ),
                BlockDefinition(
                    "contribution",
                    "change_contribution",
                    "变化归因",
                    depends_on=("overview",),
                ),
                BlockDefinition(
                    "summary",
                    "ai_summary",
                    "智能总结",
                    depends_on=("structure", "contribution"),
                ),
            ),
        )
        metric = _MetricExecution()
        audit = _Audit()
        narrative = _Narrative()
        service = _service(
            metric,
            provider=_Provider(plan),
            audit=audit,
            narrative=narrative,
            max_queries=4,
        )

        events = [
            event
            async for event in service.generate(
                InsightReportRequest("ecommerce.gmv", None, plan.variables, False),
                _principal(),
                "request-1",
            )
        ]

        structure = next(
            event for event in events if event.get("block_id") == "structure"
        )
        contribution = next(
            event for event in events if event.get("block_id") == "contribution"
        )
        self.assertEqual("success", structure["status"])
        self.assertEqual("success", contribution["status"])
        self.assertNotIn("baseline", structure["data"]["rows"][0])
        self.assertIn("baseline", contribution["data"]["rows"][0])
        self.assertEqual(4, len(metric.calls))
        self.assertEqual(4, len(audit.records))
        structure_fingerprint = narrative.evidence[
            structure["evidence_refs"][0]
        ].payload["query_fingerprint"]
        contribution_fingerprint = narrative.evidence[
            contribution["evidence_refs"][0]
        ].payload["query_fingerprint"]
        self.assertEqual(structure_fingerprint, contribution_fingerprint)
        self.assertNotEqual(
            structure["evidence_refs"][0],
            contribution["evidence_refs"][0],
        )
        self.assertEqual("completed", events[-1]["status"])

    async def test_concurrent_identical_period_queries_share_execution(self):
        variables = replace(
            _variables(),
            current_period=_variables().comparison_period,
        )
        plan = AnalysisPlan(
            metric_member="ecommerce.gmv",
            time_dimension="ecommerce.order_date",
            variables=variables,
            trend_granularity="day",
            blocks=(BlockDefinition("overview", "metric_overview", "指标概览"),),
        )
        metric = _MetricExecution()
        audit = _Audit()
        service = _service(
            metric,
            provider=_Provider(plan),
            audit=audit,
            max_queries=1,
        )

        events = [
            event
            async for event in service.generate(
                InsightReportRequest("ecommerce.gmv", None, variables, False),
                _principal(),
                "request-1",
            )
        ]

        self.assertEqual(1, len(metric.calls))
        self.assertEqual(1, len(audit.records))
        self.assertEqual("report_result", events[-1]["type"])
        self.assertEqual("completed", events[-1]["status"])

    async def test_concurrent_period_audits_persist_on_shared_request_session(self):
        session = _ConcurrentGuardSession()
        audit = InsightQueryAuditService(QueryAuditRepository(session))
        service = _service(
            _MetricExecution(),
            audit=audit,
            narrative=_Narrative(),
            graph=_GraphEvidence(),
        )

        events = [
            event
            async for event in service.generate(
                _request(),
                _principal(),
                "request-1",
            )
        ]

        self.assertEqual("report_result", events[-1]["type"])
        self.assertEqual("completed", events[-1]["status"])
        self.assertEqual(9, len(session.saved))
        self.assertEqual(
            [f"request-1:{sequence}" for sequence in range(1, 10)],
            [model.request_id for model in session.saved],
        )

    async def test_uuid_request_id_audits_persist_with_serializable_json(self):
        session = _ConcurrentGuardSession()
        audit = InsightQueryAuditService(QueryAuditRepository(session))
        service = _service(
            _MetricExecution(),
            audit=audit,
            narrative=_Narrative(),
            graph=_GraphEvidence(),
        )
        request_id = uuid.uuid4()

        events = [
            event
            async for event in service.generate(
                _request(),
                _principal(),
                request_id,
            )
        ]

        self.assertEqual("report_result", events[-1]["type"])
        self.assertEqual("completed", events[-1]["status"])
        self.assertEqual(9, len(session.saved))
        self.assertEqual(
            [f"{request_id}:{sequence}" for sequence in range(1, 10)],
            [model.request_id for model in session.saved],
        )
        for model in session.saved:
            insight_context = model.metric_query["insight_context"]
            self.assertEqual(str(request_id), insight_context["root_request_id"])
            self.assertEqual(str(request_id), insight_context["parent_request_id"])

    async def test_saved_blocks_use_display_order_without_overriding_dependencies(self):
        plan = AnalysisPlan(
            metric_member="ecommerce.gmv",
            time_dimension="ecommerce.order_date",
            variables=_variables(),
            trend_granularity="day",
            blocks=(
                BlockDefinition(
                    "overview",
                    "metric_overview",
                    "指标概览",
                    display_order=10,
                ),
                BlockDefinition(
                    "summary",
                    "ai_summary",
                    "智能总结",
                    depends_on=("overview",),
                    display_order=0,
                ),
            ),
        )
        writer = _Writer()
        service = _service(
            _MetricExecution(),
            provider=_Provider(plan),
            writer=writer,
        )

        events = [
            event
            async for event in service.generate(
                InsightReportRequest(
                    "ecommerce.gmv",
                    None,
                    plan.variables,
                    True,
                ),
                _principal(),
                "request-1",
            )
        ]

        self.assertEqual(
            ["overview", "summary"],
            [
                event["block_id"]
                for event in events
                if event["type"] == "analysis_block"
            ],
        )
        self.assertEqual(
            ["summary", "overview"],
            [block.block_id for block in writer.report.blocks],
        )
        self.assertEqual(
            [0, 10], [block.display_order for block in writer.report.blocks]
        )

    async def test_save_success_returns_report_id_and_provenance(self):
        writer = _Writer()
        service = _service(_MetricExecution(), writer=writer)

        events = [
            event
            async for event in service.generate(
                replace(_request(), save_report=True),
                _principal(),
                "request-1",
            )
        ]

        self.assertEqual("report-1", events[-1]["report_id"])
        self.assertEqual("release-1", writer.report.metadata_release_version)
        self.assertEqual("graph-1", writer.report.graph_snapshot_version)
        self.assertEqual("completed", writer.report.status)
        self.assertEqual(6, len(writer.report.blocks))

    async def test_save_failure_keeps_single_partial_result(self):
        writer = _Writer(error=RuntimeError("store unavailable"))
        service = _service(_MetricExecution(), writer=writer)

        events = [
            event
            async for event in service.generate(
                replace(_request(), save_report=True),
                _principal(),
                "request-1",
            )
        ]

        self.assertEqual("report_result", events[-1]["type"])
        self.assertEqual("partial", events[-1]["status"])
        self.assertIsNone(events[-1]["report_id"])
        self.assertIn("保存失败", events[-1]["warnings"][-1])
        self.assertEqual(
            1,
            sum(event["type"] == "report_result" for event in events),
        )


if __name__ == "__main__":
    unittest.main()
