from flask import flash, redirect, render_template, request, url_for
from flask.views import MethodView

from components.decorators.auth import admin_required
from components.decorators.db import get_session
from services.historical_map import (
    GEOGRAPHY_PRECISION_CHOICES,
    list_admin_map_entities,
    parse_geography_form,
    save_entity_geography,
)


class HistoricalMapAdminView(MethodView):
    @admin_required
    @get_session
    def get(self, current_user, db_session):
        return render_template(
            "admin/settings/historical_map.html",
            current_user=current_user,
            entities=list_admin_map_entities(db_session),
            precision_choices=GEOGRAPHY_PRECISION_CHOICES,
        )

    @admin_required
    @get_session
    def post(self, current_user, db_session):
        entity_id = request.form.get("entity_id")
        try:
            if not entity_id:
                raise ValueError("Не указана историческая сущность.")
            payload = parse_geography_form(request.form)
            geography = save_entity_geography(db_session, entity_id, payload)
            db_session.commit()
            if geography is None:
                flash("Точка удалена с исторической карты.", "success")
            else:
                flash("Координаты исторической сущности сохранены.", "success")
        except ValueError as exc:
            db_session.rollback()
            flash(str(exc), "error")
        return redirect(url_for("admin.historical_map"))
