"""即席洞察报告 SSE 重放的归属与权限摘要。"""

import json
from dataclasses import dataclass

from redis.asyncio import Redis

from app.conf.app_config import RedisConfig
from app.entities.auth import QueryPrincipal


@dataclass(frozen=True)
class InsightReportAccess:
    """报告发起时用于后续重放校验的不可变访问摘要。"""

    user_id: str
    policy_version: int
    allowed_department_ids: tuple[str, ...]

    @classmethod
    def from_principal(cls, principal: QueryPrincipal) -> "InsightReportAccess":
        return cls(
            user_id=principal.auth.user_id,
            policy_version=principal.permissions.policy_version,
            allowed_department_ids=tuple(
                sorted(principal.permissions.allowed_department_ids)
            ),
        )

    def matches(self, principal: QueryPrincipal) -> bool:
        current = self.from_principal(principal)
        return self == current


class InsightReportAccessRepository:
    """使用与 SSE 帧相同 TTL 保存即席报告访问摘要。"""

    def __init__(self, client: Redis | None, config: RedisConfig):
        self.client = client
        self.config = config

    def _key(self, request_id: str) -> str:
        return f"shopkeeper:insight-report-access:{request_id}"

    async def save(self, request_id: str, access: InsightReportAccess) -> None:
        if self.client is None:
            return
        value = json.dumps(
            {
                "user_id": access.user_id,
                "policy_version": access.policy_version,
                "allowed_department_ids": list(access.allowed_department_ids),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        await self.client.set(
            self._key(request_id),
            value,
            ex=self.config.event_ttl_seconds,
        )

    async def get(self, request_id: str) -> InsightReportAccess | None:
        if self.client is None:
            return None
        value = await self.client.get(self._key(request_id))
        if value is None:
            return None
        try:
            item = json.loads(value)
            user_id = item["user_id"]
            policy_version = item["policy_version"]
            department_ids = item["allowed_department_ids"]
            if (
                not isinstance(user_id, str)
                or not user_id
                or not isinstance(policy_version, int)
                or isinstance(policy_version, bool)
                or not isinstance(department_ids, list)
                or not all(
                    isinstance(department_id, str) and department_id
                    for department_id in department_ids
                )
            ):
                return None
            return InsightReportAccess(
                user_id=user_id,
                policy_version=policy_version,
                allowed_department_ids=tuple(sorted(department_ids)),
            )
        except (TypeError, ValueError, KeyError, json.JSONDecodeError):
            return None
