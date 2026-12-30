from flask import abort, flash, g, redirect, render_template, request, url_for
from flask.views import MethodView
from sqlalchemy import select

from components.decorators.auth import admin_required
from components.decorators.db import get_session
from components.models import SocialLinks
from services.social_links import validate_social_url


class SocialLinksSettingsView(MethodView):
    @admin_required
    @get_session
    def get(self, current_user, db_session):
        row = db_session.get(SocialLinks, 1)
        if row is None:
            abort(503)
        return self._render(current_user, {"telegram": row.telegram_url, "vk": row.vk_url})

    @admin_required
    @get_session
    def post(self, current_user, db_session):
        if any(len(request.form.getlist(name)) != 1 for name in ("telegram", "vk")):
            abort(400)
        form = {name: request.form[name] for name in ("telegram", "vk")}
        try:
            values = {name: validate_social_url(name, value) for name, value in form.items()}
        except ValueError as exc:
            return self._render(current_user, form, error=str(exc), status=400)
        row = db_session.scalar(select(SocialLinks).where(SocialLinks.id == 1).with_for_update())
        if row is None:
            abort(503)
        if (row.telegram_url, row.vk_url) != (values["telegram"], values["vk"]):
            row.telegram_url = values["telegram"]
            row.vk_url = values["vk"]
            db_session.commit()
            g.admin_audit_committed = True
        flash("Ссылки сохранены.", "success")
        return redirect(url_for("admin.social_links"))

    @staticmethod
    def _render(current_user, form, error=None, status=200):
        return render_template("admin/settings/social_links.html", current_user=current_user,
                               form=form, error=error), status
