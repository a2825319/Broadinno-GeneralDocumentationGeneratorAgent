from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel

from src.features.membership.core.auth_middleware import require_authenticated_user
from src.features.membership.core.database import get_membership_connection
from src.features.membership.core.menu_registry import MENU_ITEMS
from src.features.membership.core.responses import ok
from src.features.membership.schemas.common import StandardResponse
from src.features.membership.services.rbac_service import RbacService


class WorkspaceFeatures(BaseModel):
    chat: bool
    reports: bool
    reportHistory: bool
    administrationPath: str | None
    expertKnowledge: bool
    warehouse: bool


class WorkspaceItem(BaseModel):
    id: str
    title: str
    kind: Literal["chat", "report"]
    updatedAt: str


class WorkspaceResponse(BaseModel):
    features: WorkspaceFeatures
    roleNames: list[str]
    recentWork: list[WorkspaceItem]
    hasMore: bool


def create_workspace_router(*, chat_enabled: bool, reports_enabled: bool) -> APIRouter:
    router = APIRouter(prefix="/api/workspace", tags=["workspace"])

    @router.get("", response_model=StandardResponse[WorkspaceResponse])
    def get_workspace(
        response: Response,
        user: dict = Depends(require_authenticated_user),
        limit: int = Query(default=3, ge=1, le=50),
        offset: int = Query(default=0, ge=0),
    ):
        response.headers["Cache-Control"] = "private, no-store"
        user_id = user["id"]
        permissions = set(RbacService().list_user_permission_codes(user_id))
        features = WorkspaceFeatures(
            chat=chat_enabled and "credit-ai.chat" in permissions,
            reports=reports_enabled and "report-generator.create" in permissions,
            reportHistory=reports_enabled and "report-generator.history" in permissions,
            administrationPath=next(
                (menu.routePath for menu in MENU_ITEMS
                 if menu.routePath and menu.requiredPermissionCode in permissions),
                None,
            ),
            expertKnowledge=chat_enabled and "credit-ai.expert-knowledge.view" in permissions,
            warehouse=chat_enabled and "credit-ai.warehouse-data.view" in permissions,
        )

        queries = []
        if features.chat:
            queries.append(
                "SELECT id, title, updated_at, 'chat' AS kind FROM chat_conversation "
                "WHERE user_id = ? AND deleted_at IS NULL"
            )
        if features.reports:
            queries.append(
                "SELECT id, title, updated_at, 'report' AS kind FROM report_conversation_thread "
                "WHERE user_id = ?"
            )

        with get_membership_connection() as connection:
            roles = connection.execute(
                """
                SELECT DISTINCT r.name, r.is_system
                FROM membership_user_role AS assignment
                JOIN membership_role AS r ON r.id = assignment.role_id
                WHERE assignment.user_id = ? AND assignment.deleted_at IS NULL
                  AND r.deleted_at IS NULL AND r.status = 'ACTIVE'
                ORDER BY r.is_system DESC, r.name
                """,
                [user_id],
            ).fetchall()
            rows = []
            if queries:
                sources = " UNION ALL ".join(queries)
                rows = connection.execute(
                    f"""
                    SELECT id, title, updated_at, kind FROM ({sources}) AS recent_work
                    ORDER BY REPLACE(updated_at, ' ', 'T') DESC, kind, id DESC
                    LIMIT ? OFFSET ?
                    """,
                    [user_id] * len(queries) + [limit + 1, offset],
                ).fetchall()

        return ok({
            "features": features,
            "roleNames": list(dict.fromkeys(row["name"] for row in roles)),
            "recentWork": [
                {"id": row["id"], "title": row["title"], "kind": row["kind"], "updatedAt": row["updated_at"]}
                for row in rows[:limit]
            ],
            "hasMore": len(rows) > limit,
        })

    return router
