from flask import render_template, request
from flask.views import MethodView

from components.decorators.auth import admin_required
from components.decorators.db import get_session
from components.models.collaboration import UserActivity
from components.models.user import User


class UserActivityListView(MethodView):
    @admin_required
    @get_session
    def get(self, current_user, db_session):
        page = max(1, request.args.get("page", 1, type=int))
        user_id = request.args.get("user_id", type=int)
        query = db_session.query(UserActivity)
        if user_id:
            query = query.filter(UserActivity.user_id == user_id)
        total = query.count()
        activities = query.order_by(UserActivity.created_at.desc()).offset((page - 1) * 50).limit(50).all()
        return render_template(
            "admin/settings/activity.html",
            current_user=current_user,
            activities=activities,
            users=db_session.query(User).order_by(User.username.asc()).all(),
            selected_user_id=user_id,
            page=page,
            pages=max(1, (total + 49) // 50),
            total=total,
        )
