from flask import render_template, request
from flask.views import MethodView

from components.decorators.auth import admin_required
from components.decorators.db import get_session
from components.models.user import User
from components.models.user_activity import UserActivity
from services.admin_audit import list_activity


class UserActivityListView(MethodView):
    @admin_required
    @get_session
    def get(self, current_user, db_session):
        page = max(1, request.args.get("page", 1, type=int))
        per_page = min(200, max(10, request.args.get("per_page", 50, type=int)))
        selected_user_id = request.args.get("user_id", type=int)
        selected_action = (request.args.get("action") or "").strip()
        selected_entity_type = (request.args.get("entity_type") or "").strip()
        selected_date_from = (request.args.get("date_from") or "").strip()
        selected_date_to = (request.args.get("date_to") or "").strip()

        activities, total, pages, page = list_activity(
            db_session,
            page=page,
            per_page=per_page,
            user_id=selected_user_id,
            action=selected_action or None,
            entity_type=selected_entity_type or None,
            date_from=selected_date_from or None,
            date_to=selected_date_to or None,
        )
        actions = [
            row[0]
            for row in db_session.query(UserActivity.action)
            .distinct()
            .order_by(UserActivity.action.asc())
            .all()
        ]
        entity_types = [
            row[0]
            for row in db_session.query(UserActivity.entity_type)
            .filter(UserActivity.entity_type.is_not(None))
            .distinct()
            .order_by(UserActivity.entity_type.asc())
            .all()
        ]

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
            selected_date_from=selected_date_from,
            selected_date_to=selected_date_to,
            page=page,
            pages=pages,
            per_page=per_page,
            total=total,
        )
