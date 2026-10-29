import json
import unittest
from dataclasses import replace
from unittest.mock import patch

from app.conf.app_config import InsightReportConfig
from app.core.query_errors import QueryExecutionError
from app.core.query_metrics import QueryMetrics
from app.entities.auth import AuthContext, PermissionSnapshot, QueryPrincipal
from app.entities.insight import (
    AnalysisPlan,
    BlockDefinition,
    Evidence,
    InsightClaim,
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
from app.services.insight_claim_validator import validate_claims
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
    ):
        self.main_error = main_error
        self.reconcile = reconcile
        self.drill_error = drill_error
        self.drill_runtime_error = drill_runtime_error
        self.missing_member = missing_member
        self.deeper_truncated = deeper_truncated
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
        if time_dimensions and time_dimensions[0].get("granularity"):
            rows = [
                {"ecommerce.order_date": f"2026-08-0{index}", "ecommerce.gmv": value}
                for index, value in ((1, "30"), (2, "30"), (3, "40"))
            ]
            return MetricExecutionResult(rows, query, True)
        if not dimensions:
            if self.deeper_truncated:
                value = "70" if current else "50"
            else:
                value = "100" if current else "80"
            return MetricExecutionResult([{"ecommerce.gmv": value}], query, True)

        dimension = dimensions[0]
        if dimension == "ecommerce.region_name":
            if self.deeper_truncated:
                values = {"华东": "70"} if current else {"华东": "50"}
            elif self.missing_member:
                values = (
                    {"A": "50", "B": "30", "C": "20"}
                    if current
                    else {"A": "50", "B": "30"}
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
        return Evidence(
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


class _Narrative:
    def __init__(self, error=None):
        self.error = error
        self.evidence = None

    async def summarize(self, *, blocks, evidence, instruction, budget):
        self.evidence = evidence
        if self.error is not None:
            raise self.error
        return (
            InsightClaim(
                "9月GMV为100。",
                "trend",
                ("overview-derived",),
            ),
        )


class _Audit:
    def __init__(self):
        self.records = []

    async def record(self, **kwargs):
        self.records.append(kwargs)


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
        service = _service(_MetricExecution(reconcile=False))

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
        self.assertFalse(
            any(event.get("block_type") == "drilldown" for event in events)
        )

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

        self.assertEqual("insight_query_budget_exhausted", events[-1]["code"])
        self.assertEqual(2, len(metric.calls))
        self.assertEqual("error", audit.records[-1]["outcome"])
        self.assertEqual(
            "insight_query_budget_exhausted",
            audit.records[-1]["error_code"],
        )
        self.assertEqual(
            "trend",
            audit.records[-1]["insight_context"]["block_id"],
        )

    async def test_successful_gmv_report_emits_traceable_blocks(self):
        audit = _Audit()
        narrative = _Narrative()
        service = _service(
            _MetricExecution(),
            audit=audit,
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
        self.assertIn("graph:graph-1", narrative.evidence)
        self.assertEqual("completed", events[-1]["status"])
        self.assertEqual(9, len(audit.records))
        self.assertEqual(
            list(range(1, 10)),
            [record["sequence"] for record in audit.records],
        )
        contribution_claim = InsightClaim(
            "华东变化20，贡献率100%。",
            "attribution",
            ("change_contribution-derived",),
        )
        self.assertEqual(
            (contribution_claim,),
            validate_claims([contribution_claim], narrative.evidence),
        )
        drill_claim = InsightClaim(
            "服饰变化15。",
            "attribution",
            ("drilldown-1-derived",),
        )
        self.assertEqual(
            (drill_claim,),
            validate_claims([drill_claim], narrative.evidence),
        )
        self.assertIn("drilldown-0-derived", narrative.evidence)
        self.assertIn("drilldown-2-derived", narrative.evidence)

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
        payload = json.dumps(structure["data"], ensure_ascii=False)
        self.assertNotIn("net_change_share", payload)
        self.assertNotIn("baseline", payload)
        self.assertNotIn("change", payload)
        self.assertEqual(4, len(metric.calls))
        block_ids = {record["insight_context"]["block_id"] for record in audit.records}
        self.assertIn("structure", block_ids)
        self.assertNotIn("drilldown", block_ids)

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
        other = next(
            row for row in contribution["data"]["rows"] if row["member"] == "其他"
        )
        self.assertEqual("missing", other["status"])
        for field in ("current", "baseline", "change", "net_change_share"):
            self.assertIsNone(other[field])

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
