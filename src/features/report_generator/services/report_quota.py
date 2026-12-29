"""Daily report quotas per authenticated member."""

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import Depends

from src.features.membership.core.auth_middleware import require_permission
from src.features.membership.core.database import get_membership_connection, membership_transaction
from src.features.membership.core.exceptions import MembershipError

TAIPEI = ZoneInfo("Asia/Taipei")
LIMITS = {
    "FREE": {"messages": 50, "reports": 5},
    "PAID": {"messages": 10000, "reports": 1000},
}
Action = Literal["messages", "reports"]


@dataclass(frozen=True)
class ReportActor:
    id: str
    subject: str
    plan: str
    requested_at: str | None = None
    declined_at: str | None = None


def report_actor(user: dict = Depends(require_permission("report-generator.create"))) -> ReportActor:
    return ReportActor(
        user["id"], "member:" + user["id"], user["report_plan"],
        user["report_upgrade_requested_at"], user["report_upgrade_declined_at"],
    )


def usage_period() -> tuple[str, str]:
    day = datetime.now(TAIPEI).date()
    reset = datetime.combine(day + timedelta(days=1), time.min, tzinfo=TAIPEI)
    return day.isoformat(), reset.isoformat()


def remaining_quota(plan: str, used: dict[str, int]) -> dict[str, int]:
    # A downgrade can leave today's usage above the new limit.
    return {action: max(0, limit - used.get(action, 0)) for action, limit in LIMITS[plan].items()}


def usage_snapshot(actor: ReportActor) -> dict:
    day, reset = usage_period()
    with get_membership_connection() as db:
        rows = db.execute(
            "SELECT action, used FROM report_daily_usage WHERE subject = ? AND usage_day = ?",
            [actor.subject, day],
        ).fetchall()
    used = {row["action"]: row["used"] for row in rows}
    return {
        "plan": actor.plan, "plans": LIMITS, "resetsAt": reset,
        "upgradeRequestedAt": actor.requested_at, "upgradeDeclinedAt": actor.declined_at,
        "remaining": remaining_quota(actor.plan, used),
    }


@dataclass(frozen=True)
class Reservation:
    subject: str
    day: str
    action: Action

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        if exc_type is not None:
            self.refund()

    def refund(self) -> None:
        # Even a task finishing after midnight belongs to its original period.
        with membership_transaction() as db:
            db.execute(
                "UPDATE report_daily_usage SET used = used - 1 "
                "WHERE subject = ? AND usage_day = ? AND action = ? AND used > 0",
                [self.subject, self.day, self.action],
            )


def reserve(actor: ReportActor, action: Action) -> Reservation:
    day, reset = usage_period()
    limit = LIMITS[actor.plan][action]
    # The conditional upsert serializes competing requests without holding a
    # transaction open during LLM calls. D1 exposes rowcount only after commit.
    with membership_transaction() as db:
        result = db.execute(
            "INSERT INTO report_daily_usage (subject, usage_day, action, used) VALUES (?, ?, ?, 1) "
            "ON CONFLICT (subject, usage_day, action) DO UPDATE SET used = report_daily_usage.used + 1 "
            "WHERE report_daily_usage.used < ?",
            [actor.subject, day, action, limit],
        )
    if result.rowcount != 1:
        label = "對話修改" if action == "messages" else "報告產生"
        raise MembershipError(
            message=f"今日{label}已達 {limit:,} 次上限，請於台北時間午夜後再試。",
            status_code=429, code="REPORT_QUOTA_EXCEEDED",
            details={"action": action, "limit": limit, "plan": actor.plan, "resetsAt": reset},
        )
    return Reservation(actor.subject, day, action)
