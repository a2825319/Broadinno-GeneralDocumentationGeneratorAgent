"""Manual approval workflow for paid report quotas."""

from src.features.membership.core.database import membership_transaction
from src.features.membership.core.exceptions import ConflictError, ForbiddenError
from src.features.membership.core.time import utc_now_iso
from src.features.membership.schemas.user import ReportPlanDecision
from src.features.membership.services.audit_service import AuditService


def request_upgrade(user_id: str) -> str:
    now = utc_now_iso()
    with membership_transaction() as db:
        changed = db.execute(
            "UPDATE membership_user SET report_upgrade_requested_at = ?, "
            "report_upgrade_declined_at = NULL, updated_at = ? "
            "WHERE id = ? AND deleted_at IS NULL AND status = 'ACTIVE' "
            "AND report_plan = 'FREE' AND report_upgrade_requested_at IS NULL",
            [now, now, user_id],
        )
    if changed.rowcount != 1:
        raise ConflictError("已申請或已開通付費方案，請重新整理。")
    AuditService().record(actor_user_id=user_id, action="report.plan.request",
                          resource_type="membership_user", resource_id=user_id)
    return now


def review_plan(admin_id: str, user_id: str, decision: ReportPlanDecision) -> None:
    if admin_id == user_id and decision.decision == "APPROVE":
        raise ForbiddenError("請由其他管理員審核自己的升級申請。")
    now = utc_now_iso()
    plan = "PAID" if decision.decision == "APPROVE" else "FREE"
    declined = now if decision.decision == "DECLINE" else None
    # Match the exact application shown to the reviewer. A stale tab cannot
    # approve a later submission or undo another administrator's decision.
    if decision.decision == "DOWNGRADE":
        condition = "report_plan = 'PAID'"
        params = []
    else:
        condition = "report_plan = 'FREE' AND report_upgrade_requested_at = ?"
        params = [decision.requestedAt]
    with membership_transaction() as db:
        changed = db.execute(
            "UPDATE membership_user SET report_plan = ?, report_upgrade_requested_at = NULL, "
            "report_upgrade_declined_at = ?, updated_at = ? "
            f"WHERE id = ? AND deleted_at IS NULL AND {condition}",
            [plan, declined, now, user_id, *params],
        )
    if changed.rowcount != 1:
        raise ConflictError("申請或方案狀態已變更，請重新整理後再試。")
    AuditService().record(
        actor_user_id=admin_id, action="report.plan." + decision.decision.lower(),
        resource_type="membership_user", resource_id=user_id,
        metadata={"plan": plan, "requestedAt": decision.requestedAt},
    )
