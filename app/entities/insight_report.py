"""洞察报告请求与完成结果的领域对象。"""

from dataclasses import dataclass
from typing import Literal, Protocol

from app.entities.insight import AnalysisBlock, ReportVariables


@dataclass(frozen=True)
class InsightReportRequest:
    metric_member: str
    template_id: str | None
    variables: ReportVariables
    save_report: bool = False


@dataclass(frozen=True)
class CompletedInsightReport:
    request_id: str
    owner_user_id: str
    metric_member: str
    template_version_id: str | None
    variables: ReportVariables
    allowed_department_ids: tuple[str, ...]
    policy_version: int
    metadata_release_version: str | None
    graph_snapshot_version: str | None
    status: Literal["completed", "partial"]
    warnings: tuple[str, ...]
    blocks: tuple[AnalysisBlock, ...]


class InsightReportWriter(Protocol):
    async def save(self, report: CompletedInsightReport) -> str: ...
