from __future__ import annotations

import logging
from datetime import datetime

from flask import abort, flash, g, redirect, render_template, request, session, url_for
from flask.views import MethodView
from sqlalchemy.orm import sessionmaker

from components.decorators.auth import login_required
from components.decorators.db import get_session
from components.models.article import Article
from components.models.article_revision import ArticleRevision
from database import SessionFactory
from services.admin_audit import record_activity
from services.article_revisions import (
    article_version,
    diff_snapshots,
    list_revisions,
    reason_label,
    record_revision,
    restore_snapshot,
    snapshot_article,
)
from utils.search import add_article_to_index, delete_article_from_index


logger = logging.getLogger(__name__)
_TRACKED_MUTATIONS = {
    "admin.articles_create": "create",
    "admin.articles_edit": "update",
    "admin.articles_delete": "delete",
}


def _actor():
    user_id = session.get("user_id")
    if user_id is None:
        return None, "unknown"
    return int(user_id), (session.get("username") or f"user-{user_id}")[:80]


def _request_article_id(endpoint):
    if endpoint in {"admin.articles_edit", "admin.articles_delete"}:
        return (request.view_args or {}).get("article_id")
    return None


def _revision_session():
    """Open an independent transaction on the same database as this request."""
    bind = getattr(g, "article_revision_bind", None)
    if bind is not None:
        return sessionmaker(bind=bind, expire_on_commit=False)()
    return SessionFactory()


def install_article_revision_hooks(app):
    @app.before_request
    def capture_article_before_mutation():
        endpoint = request.endpoint or ""
        if request.method != "POST" or endpoint not in _TRACKED_MUTATIONS:
            return None
        try:
            from components.decorators import db as db_decorator

            # Store the bind before the view runs. @get_session closes its Session
            # before Flask executes after_request, while the Engine itself remains
            # valid and lets us persist the revision in an independent transaction.
            g.article_revision_bind = db_decorator.db_session.get_bind()
            article_id = _request_article_id(endpoint)
            if not article_id:
                return None
            article = db_decorator.db_session.get(Article, int(article_id))
            if article is not None:
                g.article_revision_before = snapshot_article(article)
                g.article_revision_before_version = article_version(article)
        except Exception:
            logger.warning("Не удалось подготовить снимок статьи перед сохранением", exc_info=True)
        return None

    @app.after_request
    def append_revision_after_successful_mutation(response):
        endpoint = request.endpoint or ""
        if request.method != "POST" or endpoint not in _TRACKED_MUTATIONS:
            return response
        if not (300 <= response.status_code < 400):
            return response

        db = None
        try:
            db = _revision_session()
            article_id = _request_article_id(endpoint)
            if endpoint == "admin.articles_create":
                slug = (request.form.get("slug") or "").strip()
                article = db.query(Article).filter(Article.slug == slug).one_or_none()
            else:
                article = db.get(Article, int(article_id)) if article_id else None
            if article is None:
                return response

            before = getattr(g, "article_revision_before", None)
            before_version = getattr(g, "article_revision_before_version", None)
            current_snapshot = snapshot_article(article)
            # Some legacy handlers redirect even after a rolled-back failure. A
            # redirect alone is therefore not proof of a successful mutation.
            if before is not None and before == current_snapshot:
                return response

            user_id, username = _actor()
            has_history = (
                db.query(ArticleRevision.id)
                .filter(ArticleRevision.article_id == article.id)
                .first()
                is not None
            )
            if before is not None and not has_history:
                record_revision(
                    db,
                    article,
                    user_id=None,
                    username="Состояние до истории",
                    reason="baseline",
                    snapshot=before,
                    article_version_value=before_version,
                    skip_if_unchanged=False,
                )

            record_revision(
                db,
                article,
                user_id=user_id,
                username=username,
                reason=_TRACKED_MUTATIONS[endpoint],
                snapshot=current_snapshot,
                skip_if_unchanged=True,
            )
            db.commit()
        except Exception:
            if db is not None:
                db.rollback()
            # История не должна превращать успешное сохранение статьи в ошибку,
            # в том числе если миграция ещё не применена на сервере.
            logger.warning("Не удалось записать историю версии статьи", exc_info=True)
        finally:
            if db is not None:
                db.close()
        return response


class ArticleHistoryView(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session, article_id):
        article = Article.get_by_id(db_session, article_id)
        if article is None:
            abort(404)
        rows, total, pages, page = list_revisions(
            db_session,
            article_id,
            page=request.args.get("page", 1, type=int),
            per_page=50,
        )
        return render_template(
            "admin/articles/history.html",
            current_user=current_user,
            article=article,
            revisions=rows,
            total=total,
            pages=pages,
            page=page,
            current_version=article_version(article),
            reason_label=reason_label,
        )


class ArticleRevisionDetailView(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session, article_id, revision_id):
        article = Article.get_by_id(db_session, article_id)
        if article is None:
            abort(404)
        revision = (
            db_session.query(ArticleRevision)
            .filter(
                ArticleRevision.id == revision_id,
                ArticleRevision.article_id == article_id,
            )
            .one_or_none()
        )
        if revision is None:
            abort(404)

        compare = request.args.get("compare", "current")
        compare_revision = None
        if compare == "current":
            right_snapshot = snapshot_article(article)
            compare_label = "Текущее состояние"
        else:
            try:
                compare_id = int(compare)
            except (TypeError, ValueError):
                abort(404)
            compare_revision = (
                db_session.query(ArticleRevision)
                .filter(
                    ArticleRevision.id == compare_id,
                    ArticleRevision.article_id == article_id,
                )
                .one_or_none()
            )
            if compare_revision is None:
                abort(404)
            right_snapshot = compare_revision.snapshot
            compare_label = f"Версия #{compare_revision.id}"

        diff = diff_snapshots(revision.snapshot, right_snapshot)
        return render_template(
            "admin/articles/revision.html",
            current_user=current_user,
            article=article,
            revision=revision,
            compare_revision=compare_revision,
            compare_label=compare_label,
            diff=diff,
            current_version=article_version(article),
            reason_label=reason_label,
        )


class ArticleRevisionRestoreView(MethodView):
    @login_required
    @get_session
    def post(self, current_user, db_session, article_id, revision_id):
        article = (
            db_session.query(Article)
            .filter(Article.id == article_id)
            .with_for_update()
            .one_or_none()
        )
        if article is None:
            abort(404)
        revision = (
            db_session.query(ArticleRevision)
            .filter(
                ArticleRevision.id == revision_id,
                ArticleRevision.article_id == article_id,
            )
            .one_or_none()
        )
        if revision is None:
            abort(404)

        expected = (request.form.get("current_version") or "").strip()
        if not expected or expected != (article_version(article) or ""):
            db_session.rollback()
            flash(
                "Статья изменилась после открытия истории. Обновите страницу и повторите восстановление.",
                "error",
            )
            return redirect(url_for("admin.article_revision", article_id=article_id, revision_id=revision_id))

        before_snapshot = snapshot_article(article)
        before_version = article_version(article)
        try:
            record_revision(
                db_session,
                article,
                user_id=current_user.id,
                username=current_user.username,
                reason="pre_restore",
                snapshot=before_snapshot,
                article_version_value=before_version,
                skip_if_unchanged=True,
            )
            warnings = restore_snapshot(db_session, article, revision.snapshot)
            article.updated_at = datetime.utcnow()
            db_session.flush()
            restored_revision = record_revision(
                db_session,
                article,
                user_id=current_user.id,
                username=current_user.username,
                reason="restore",
                skip_if_unchanged=False,
            )
            db_session.commit()
        except ValueError as exc:
            db_session.rollback()
            flash(str(exc), "error")
            return redirect(url_for("admin.article_revision", article_id=article_id, revision_id=revision_id))
        except Exception:
            db_session.rollback()
            logger.exception("Не удалось восстановить версию статьи %s", article_id)
            flash("Не удалось восстановить версию статьи.", "error")
            return redirect(url_for("admin.article_revision", article_id=article_id, revision_id=revision_id))

        try:
            if article.status == "published":
                add_article_to_index(article)
            else:
                delete_article_from_index(article.id)
        except Exception:
            logger.warning("Не удалось обновить поисковый индекс после восстановления", exc_info=True)

        record_activity(
            user_id=current_user.id,
            username=current_user.username,
            action="article.restore",
            entity_type="article",
            entity_id=article.id,
            description=f"Восстановление версии #{revision.id}",
            changes={
                "source_revision_id": revision.id,
                "restored_revision_id": restored_revision.id,
            },
            ip_address=request.remote_addr,
        )
        for warning in warnings:
            flash(warning, "warning")
        flash(f"Версия #{revision.id} восстановлена. Предыдущее состояние сохранено в истории.", "success")
        return redirect(url_for("admin.articles_edit", article_id=article.id))
