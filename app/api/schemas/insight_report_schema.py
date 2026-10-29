"""独立洞察报告生成接口的请求模型。"""

from datetime import date

from pydantic import BaseModel, Field, model_validator

from app.entities.insight import ReportVariables
from app.entities.insight_report import InsightReportRequest
from app.entities.metric_query import (
    AbsoluteTimeRange,
    FilterOperator,
    FilterValue,
    MetricFilter,
)


class InsightReportPeriodSchema(BaseModel):
    """闭区间绝对日期周期。"""

    start: date
    end: date

    @model_validator(mode="after")
    def validate_range(self):
        if self.end < self.start:
            raise ValueError("end must be on or after start")
        return self

    def to_domain(self) -> AbsoluteTimeRange:
        return AbsoluteTimeRange(
            start=self.start.isoformat(),
            end=self.end.isoformat(),
        )


class InsightReportFilterSchema(BaseModel):
    """复用 Metric Query 操作符的过滤变量。"""

    member: str = Field(min_length=3, max_length=255)
    operator: FilterOperator
    values: list[FilterValue] | None = None

    def to_domain(self) -> MetricFilter:
        return MetricFilter(
            member=self.member,
            operator=self.operator,
            values=tuple(self.values) if self.values is not None else None,
        )


class InsightReportVariablesSchema(BaseModel):
    """报告周期、过滤条件和显式下钻路径。"""

    current_period: InsightReportPeriodSchema
    comparison_period: InsightReportPeriodSchema
    filters: list[InsightReportFilterSchema] = Field(default_factory=list)
    drill_dimensions: list[str] = Field(default_factory=list, max_length=8)

    def to_domain(self) -> ReportVariables:
        return ReportVariables(
            current_period=self.current_period.to_domain(),
            comparison_period=self.comparison_period.to_domain(),
            filters=tuple(item.to_domain() for item in self.filters),
            drill_dimensions=tuple(self.drill_dimensions),
        )


class InsightReportGenerateSchema(BaseModel):
    """`POST /api/insight-reports/generate` 请求体。"""

    metric_member: str = Field(min_length=3, max_length=255)
    template_id: str | None = Field(default=None, max_length=128)
    variables: InsightReportVariablesSchema
    save_report: bool = False

    def to_domain(self) -> InsightReportRequest:
        return InsightReportRequest(
            metric_member=self.metric_member,
            template_id=self.template_id,
            variables=self.variables.to_domain(),
            save_report=self.save_report,
        )
