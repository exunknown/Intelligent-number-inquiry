"""报告内证据身份、查询指纹与父级关系。"""

import hashlib
import json
from dataclasses import replace
from decimal import Decimal

from app.entities.insight import Evidence


def _row_literals(rows) -> set:
    literals = set()
    for row in rows:
        for value in row.values():
            if value is not None and isinstance(value, (str, int, float, Decimal)):
                literals.add(str(value))
    return literals


def _json_safe(value):
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_json_safe(item) for item in value), key=str)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def query_fingerprint(cube_query, principal, metadata_release_version):
    permissions = principal.permissions
    payload = {
        "cube_query": _json_safe(cube_query),
        "metadata_release_version": metadata_release_version,
        "timezone": "Asia/Shanghai",
        "policy_version": permissions.policy_version,
        "allowed_metrics": sorted(permissions.allowed_metrics),
        "allowed_columns": sorted(permissions.allowed_columns),
        "allowed_department_ids": sorted(permissions.allowed_department_ids),
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class EvidenceRegistry(dict[str, Evidence]):
    def __init__(self):
        super().__init__()
        self._sequence = 0

    def bind(
        self,
        evidence: Evidence,
        *,
        parent_evidence_ids=(),
        complete: bool | None = None,
        query_fingerprint: str | None = None,
        binding: dict | None = None,
    ) -> Evidence:
        self._sequence += 1
        payload = dict(evidence.payload)
        if parent_evidence_ids:
            inherited, fingerprints = self._inherited_query_context(parent_evidence_ids)
            if inherited:
                query_bindings = dict(inherited)
                if binding is not None:
                    query_bindings.update(_json_safe(binding))
                payload["query_bindings"] = query_bindings
                binding = None
            if fingerprints:
                payload["query_fingerprints"] = fingerprints
        if query_fingerprint is not None:
            payload["query_fingerprint"] = query_fingerprint
        if binding is not None:
            query_bindings = dict(payload.get("query_bindings", {}))
            query_bindings.update(_json_safe(binding))
            payload["query_bindings"] = query_bindings
        registered = replace(
            evidence,
            evidence_id=f"ev_{self._sequence:06d}",
            payload=payload,
            parent_evidence_ids=tuple(parent_evidence_ids),
            complete=evidence.complete if complete is None else complete,
        )
        self[registered.evidence_id] = registered
        return registered

    def _inherited_query_context(self, parent_evidence_ids):
        """合并来源查询父级的绑定与指纹。

        只有携带查询指纹的原始证据贡献查询上下文，派生父级只保留父链；
        来源集合以来源证据 ID 作为稳定唯一键，同期间多来源不互相覆盖；
        各父级一致的字段提升到顶层，期间等歧义字段保留在来源集合内，
        current/comparison 读取另建 period_index 投影，不做覆盖式更新。
        """

        scopes = {}
        fingerprints = {}
        for parent_id in parent_evidence_ids:
            parent = self[parent_id]
            fingerprint = parent.payload.get("query_fingerprint")
            if fingerprint is None:
                continue
            bindings = parent.payload.get("query_bindings") or {}
            scopes[parent.evidence_id] = _json_safe(bindings)
            fingerprints[parent.evidence_id] = fingerprint
        if not scopes:
            return {}, {}
        merged = {}
        common_keys = set.intersection(*(set(scope) for scope in scopes.values()))
        for key in sorted(common_keys):
            values = [scope[key] for scope in scopes.values()]
            if all(value == values[0] for value in values[1:]):
                merged[key] = values[0]
        time_ranges = {
            key: scope["time_range"]
            for key, scope in scopes.items()
            if "time_range" in scope
        }
        if time_ranges:
            merged["time_ranges"] = time_ranges
        period_index = {}
        for key, scope in scopes.items():
            period = scope.get("period")
            if period is not None:
                period_index.setdefault(period, []).append(key)
        if period_index:
            merged["period_index"] = period_index
        merged["source_scopes"] = scopes
        return merged, fingerprints

    def bind_metric(
        self,
        decision,
        execution,
        principal,
        snapshot,
        *,
        number_literals=(),
        binding: dict | None = None,
    ) -> Evidence:
        """创建并注册原始指标证据，绑定规范化查询上下文。"""

        cube_query = decision.cube_query or {}
        bindings: dict = {"metadata_release_version": snapshot.release_version}
        measures = cube_query.get("measures") or []
        if measures:
            bindings["metric_member"] = measures[0]
        time_dimensions = cube_query.get("timeDimensions") or []
        if time_dimensions:
            time_dimension = time_dimensions[0]
            bindings["time_dimension"] = time_dimension.get("dimension")
            date_range = time_dimension.get("dateRange") or []
            if len(date_range) == 2:
                bindings["time_range"] = {
                    "start": date_range[0],
                    "end": date_range[1],
                }
            if time_dimension.get("granularity") is not None:
                bindings["granularity"] = time_dimension["granularity"]
        bindings["dimensions"] = list(cube_query.get("dimensions") or [])
        bindings["filters"] = _json_safe(cube_query.get("filters") or [])
        if binding:
            bindings.update(binding)
        return self.bind(
            Evidence(
                evidence_id="",
                source="metric",
                verified=True,
                payload={
                    "rows": _json_safe(execution.data),
                    "cube_query": _json_safe(cube_query),
                    "number_literals": set(number_literals)
                    | _row_literals(execution.data),
                },
                metadata_release_version=snapshot.release_version,
            ),
            query_fingerprint=query_fingerprint(
                cube_query,
                principal,
                snapshot.release_version,
            ),
            binding=bindings,
        )
