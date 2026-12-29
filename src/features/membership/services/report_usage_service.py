"""Read-only member profile and administrative report usage."""

from datetime import date, timedelta

from src.features.membership.core.database import get_membership_connection
from src.features.report_generator.services.report_quota import LIMITS, remaining_quota, usage_period


def member_profile(user: dict) -> dict:
    day, reset = usage_period()
    today = date.fromisoformat(day)
    days = [(today - timedelta(days=offset)).isoformat() for offset in range(6, -1, -1)]
    counts = {key: {"messages": 0, "reports": 0} for key in days}
    with get_membership_connection() as db:
        rows = db.execute(
            "SELECT usage_day, action, used FROM report_daily_usage "
            "WHERE subject = ? AND usage_day BETWEEN ? AND ?",
            ["member:" + user["id"], days[0], day],
        ).fetchall()
    for row in rows:
        counts[row["usage_day"]][row["action"]] = row["used"]

    plan = user["report_plan"]
    return {
        "id": user["id"], "username": user["username"], "email": user["email"],
        "displayName": user["display_name"], "status": user["status"],
        "emailVerifiedAt": user["email_verified_at"],
        "emailVerificationRequired": bool(user["email_verification_required"]),
        "createdAt": user["created_at"], "lastLoginAt": user["last_login_at"],
        "plan": plan, "upgradeRequestedAt": user["report_upgrade_requested_at"],
        "limits": LIMITS[plan], "remaining": remaining_quota(plan, counts[day]),
        "resetsAt": reset, "history": [{"day": key, **counts[key]} for key in days],
    }


def daily_report_usage(*, page: int, page_size: int, keyword: str, plan: str) -> dict:
    day, reset = usage_period()
    filters = ["u.deleted_at IS NULL"]
    params = [day, day]
    if plan:
        filters.append("u.report_plan = ?")
        params.append(plan)
    if keyword.strip():
        term = keyword.strip().replace("!", "!!").replace("%", "!%").replace("_", "!_")
        filters.append(
            "(LOWER(u.display_name) LIKE LOWER(?) ESCAPE '!' OR "
            "LOWER(u.username) LIKE LOWER(?) ESCAPE '!' OR LOWER(u.email) LIKE LOWER(?) ESCAPE '!')"
        )
        params.extend([f"%{term}%"] * 3)

    # Each join targets the usage primary key. Keep members without usage and
    # compute totals across the entire filtered result, even on an empty page.
    with get_membership_connection() as db:
        rows = db.execute(
            f"""
            WITH members AS (
                SELECT u.id, u.username, u.display_name, u.report_plan, u.status,
                       COALESCE(m.used, 0) AS messages, COALESCE(r.used, 0) AS reports
                FROM membership_user u
                LEFT JOIN report_daily_usage m
                  ON m.subject = 'member:' || u.id AND m.usage_day = ? AND m.action = 'messages'
                LEFT JOIN report_daily_usage r
                  ON r.subject = 'member:' || u.id AND r.usage_day = ? AND r.action = 'reports'
                WHERE {" AND ".join(filters)}
            ), totals AS (
                SELECT COUNT(*) AS total,
                       COUNT(CASE WHEN messages > 0 OR reports > 0 THEN 1 END) AS used_members,
                       COALESCE(SUM(messages), 0) AS total_messages,
                       COALESCE(SUM(reports), 0) AS total_reports
                FROM members
            ), page_rows AS (
                SELECT * FROM members ORDER BY messages DESC, reports DESC, id LIMIT ? OFFSET ?
            )
            SELECT totals.*, page_rows.* FROM totals LEFT JOIN page_rows ON 1 = 1
            ORDER BY messages DESC, reports DESC, id
            """,
            [*params, page_size, (page - 1) * page_size],
        ).fetchall()
    totals = rows[0]
    users = []
    for row in rows:
        if row["id"] is None:
            continue
        used = {"messages": row["messages"], "reports": row["reports"]}
        users.append({
            "id": row["id"], "username": row["username"], "displayName": row["display_name"],
            "status": row["status"], "plan": row["report_plan"], "used": used,
            "remaining": remaining_quota(row["report_plan"], used),
        })
    return {
        "day": day, "resetsAt": reset, "plans": LIMITS,
        "total": totals["total"], "usedMembers": totals["used_members"],
        "used": {"messages": totals["total_messages"], "reports": totals["total_reports"]},
        "page": page, "pageSize": page_size, "users": users,
    }
