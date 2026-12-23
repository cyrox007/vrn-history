from datetime import date
from types import SimpleNamespace

from flask import abort, flash, g, jsonify, redirect, render_template, request, url_for
from flask.views import MethodView
from sqlalchemy import select

from components.decorators.auth import admin_required
from components.decorators.db import get_session
from components.models import Article, CitationTemplateVersion
from services.bibliographic_formatter import article_reference
from services.citation_templates import (
    DEFAULT_NAME, EXAMPLE_PATTERN, FIELDS, active_version, publish_version, validate_pattern,
)
from utils.seo import article_public_url, public_base_url


HISTORY_PAGE_SIZE = 20


class CitationSettingsView(MethodView):
    @admin_required
    @get_session
    def get(self, current_user, db_session):
        return self._render(current_user, db_session, active_version(db_session))

    @admin_required
    @get_session
    def post(self, current_user, db_session):
        action = request.form.get("action")
        if action not in {"preview", "publish", "restore"}:
            abort(400)
        base_version = request.form.get("base_version", type=int)
        restored_from = request.form.get("restored_from", type=int) if action == "restore" else None
        if base_version is None or base_version < 0 or (action == "restore" and (
            restored_from is None or restored_from < 0
        )):
            abort(400)

        form = {
            "name": request.form.get("name", "").strip()[:121],
            "pattern": request.form.get("pattern", "").strip()[:2001],
            "base_version": base_version,
        }
        live = action == "preview" and request.accept_mimetypes.best == "application/json"
        try:
            if action == "preview":
                validate_pattern(form["pattern"])
                if live:
                    return jsonify(previews=self._previews(db_session, form["pattern"]))
                return self._render(current_user, db_session, active_version(db_session), form=form,
                                    preview_pattern=form["pattern"])
            publish_version(db_session, name=form["name"], pattern=form["pattern"],
                            author=current_user.username, base_version=base_version, restored_from=restored_from)
            db_session.commit()
        except LookupError:
            db_session.rollback()
            abort(404)
        except ValueError as exc:
            db_session.rollback()
            if live:
                return jsonify(error=str(exc)), 400
            return self._render(current_user, db_session, active_version(db_session),
                                form=None if action == "restore" else form, error=str(exc), status=400)

        g.citation_settings_changed = True
        flash("Предыдущий формат восстановлен." if action == "restore" else "Шаблон опубликован.", "success")
        return redirect(url_for("admin.citation_settings"))

    @staticmethod
    def _render(current_user, db, current, *, form=None, preview_pattern=None, error=None, status=200):
        query = select(CitationTemplateVersion).order_by(CitationTemplateVersion.id.desc())
        before = request.args.get("before", type=int)
        if before:
            query = query.where(CitationTemplateVersion.id < before)
        history = db.scalars(query.limit(HISTORY_PAGE_SIZE + 1)).all()
        current_pattern = current.pattern if current else None
        if form is None:
            form = {
                "name": "",
                "pattern": current_pattern or EXAMPLE_PATTERN,
                "base_version": current.id if current else 0,
            }
        pattern = preview_pattern if preview_pattern is not None else current_pattern
        previews = CitationSettingsView._previews(db, pattern)
        return render_template(
            "admin/settings/citation.html", current_user=current_user, current=current, form=form,
            fields=FIELDS, previews=previews, preview_mode=preview_pattern is not None, error=error,
            default_name=DEFAULT_NAME, history=history[:HISTORY_PAGE_SIZE],
            next_before=history[HISTORY_PAGE_SIZE - 1].id if len(history) > HISTORY_PAGE_SIZE else None,
        ), status

    @staticmethod
    def _previews(db, pattern):
        article = db.scalar(select(Article).where(Article.status == "published")
                            .order_by(Article.id.desc()).limit(1))
        today = date.today()
        public_example_url = public_base_url() + "/primer-tsitirovaniya"
        missing = SimpleNamespace(title="Статья без автора и даты", author=None, created_at=None)
        if article is None:
            article = SimpleNamespace(
                title="История приходского храма", created_at=date(2020, 5, 14),
                category=SimpleNamespace(name="Храмы"),
                author=SimpleNamespace(user_data={"firstname": "Иван", "surname": "Петров"}),
            )
            example_url = public_example_url
        else:
            example_url = article_public_url(article)
        return (
            article_reference(article, example_url, today, pattern=pattern).text,
            article_reference(missing, public_example_url, today, pattern=pattern).text,
        )
