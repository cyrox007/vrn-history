from flask import render_template, request
from flask.views import MethodView

from components.decorators.auth import admin_required
from components.decorators.db import get_session
from components.models.user import User
from services.admin_audit import list_activity


class UserActivityListView(MethodView):
    @admin_required
    @get_session
    def get(self, current_user, db_session):
        page = max(1, request.args.get("page", 1, type=int))
        per_page = min(100, max(10, request.args.get("per_page", 50, type=int)))
        selected_user_id = request.args.get("user_id", type=int)
        selected_action = (request.args.get("action") or "").strip()
        selected_entity_type = (request.args.get("entity_type") or "").strip()

        rows = list_activity(limit=2000)
        actions = sorted({row["action"] for row in rows})
        entity_types = sorted({row["entity_type"] for row in rows if row["entity_type"]})
        if selected_user_id:
            rows = [row for row in rows if row["user_id"] == selected_user_id]
        if selected_action:
            rows = [row for row in rows if row["action"] == selected_action]
        if selected_entity_type:
            rows = [row for row in rows if row["entity_type"] == selected_entity_type]

        total = len(rows)
        pages = max(1, (total + per_page - 1) // per_page)
        if page > pages:
            page = pages
        start = (page - 1) * per_page
        activities = rows[start:start + per_page]

        return render_template(
            "admin/settings/activity.html",
            current_user=current_user,
            activities=activities,
            users=db_session.query(User).order_by(User.username.asc()).all(),
            actions=actions,
            entity_types=entity_types,
            selected_user_id=selected_user_id,
            selected_action=selected_action,
            selected_entity_type=selected_entity_type,
            page=page,
            pages=pages,
            per_page=per_page,
            total=total,
        )
