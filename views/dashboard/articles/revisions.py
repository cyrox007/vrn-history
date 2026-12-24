from __future__ import annotations

import logging
from datetime import datetime

from flask import abort, flash, g, redirect, render_template, request, session, url_for
from flask.views import MethodView
from sqlalchemy import event

from components.decorators.auth import login_required
from components.decorators.db import get_session
from components.models.article import Article
from components.models.article_revision import ArticleRevision
from database import SessionFactory
from services.admin_audit import record_activity
from services.indexnow import capture_article_pages, notify_public_changes
from services.article_revisions import (
    article_version,
    diff_snapshots,
    list_revisions,
    reason_label,
    record_revision,
    restore_snapshot,
    snapshot_article,
)
from utils.search import add_article_to_index
from utils.image_processor import ensure_article_preview, discard_new_preview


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


def _session_instance(session_or_scoped):
    # Production uses scoped_session, while runtime tests patch it with Session.
    if hasattr(session_or_scoped, "registry"):
        return session_or_scoped()
    return session_or_scoped


def _find_article_for_revision(db_session, endpoint, article_id):
    if endpoint == "admin.articles_create":
        slug = (request.form.get("slug") or "").strip()
        if not slug:
            return None
        for candidate in list(db_session.new) + list(db_session.identity_map.values()):
            if isinstance(candidate, Article) and candidate.slug == slug:
                return candidate
        return db_session.query(Article).filter(Article.slug == slug).one_or_none()
    return db_session.get(Article, int(article_id)) if article_id else None


def install_article_revision_hooks(app):
    @app.before_request
    def prepare_article_revision_transaction():
        endpoint = request.endpoint or ""
        if request.method != "POST" or endpoint not in _TRACKED_MUTATIONS:
            return None

        try:
            from components.decorators import db as db_decorator

            db = _session_instance(db_decorator.db_session)
            article_id = _request_article_id(endpoint)
            before_snapshot = None
            before_version = None
            if article_id:
                if endpoint == "admin.articles_delete":
                    # Deletes had no optimistic-lock route. Serialize them here so
                    # two simultaneous delete requests cannot produce conflicting history.
                    article = (
                        db.query(Article)
                        .filter(Article.id == int(article_id))
                        .with_for_update()
                        .one_or_none()
                    )
                else:
                    article = db.get(Article, int(article_id))
                if article is not None:
                    before_snapshot = snapshot_article(article)
                    before_version = article_version(article)

            user_id, username = _actor()
            reason = _TRACKED_MUTATIONS[endpoint]
            processed = False

            def persist_revision_before_commit(active_session):
                nonlocal processed
                # SQLAlchemy вызывает before_commit и при release SAVEPOINT.
                # Не расходовать обработчик на SEO-снимки, а также не входить
                # повторно из собственного SAVEPOINT или после основного commit.
                if processed or active_session.in_nested_transaction():
                    return
                processed = True
                article = _find_article_for_revision(active_session, endpoint, article_id)
                if article is None:
                    return

                current_snapshot = snapshot_article(article)
                if before_snapshot is not None and before_snapshot == current_snapshot:
                    return

                # Flush the actual article mutation first. Constraint failures still
                # belong to the main write and must abort it. It also resolves IDs and
                # SQLAlchemy onupdate/default timestamps before we store the version.
                active_session.flush()
                current_snapshot = snapshot_article(article)
                current_version = article_version(article)

                # Revision persistence is isolated in a SAVEPOINT. If the history
                # table is temporarily unavailable (for example a missed migration),
                # the article write itself can still commit instead of taking the
                # editor down with the auxiliary subsystem.
                try:
                    with active_session.begin_nested():
                        has_history = (
                            active_session.query(ArticleRevision.id)
                            .filter(ArticleRevision.article_id == article.id)
                            .first()
                            is not None
                        )
                        if before_snapshot is not None and not has_history:
                            record_revision(
                                active_session,
                                article,
                                user_id=None,
                                username="Состояние до истории",
                                reason="baseline",
                                snapshot=before_snapshot,
                                article_version_value=before_version,
                                skip_if_unchanged=False,
                            )

                        record_revision(
                            active_session,
                            article,
                            user_id=user_id,
                            username=username,
                            reason=reason,
                            snapshot=current_snapshot,
                            article_version_value=current_version,
                            skip_if_unchanged=True,
                        )
                        active_session.flush()
                except Exception:
                    logger.warning(
                        "Не удалось записать историю версии статьи %s",
                        article.id,
                        exc_info=True,
                    )

            event.listen(db, "before_commit", persist_revision_before_commit)
            g.article_revision_listener_session = db
            g.article_revision_listener = persist_revision_before_commit
        except Exception:
            logger.warning("Не удалось подготовить историю версии статьи", exc_info=True)
        return None

    @app.teardown_request
    def remove_unused_revision_listener(_exception=None):
        db = getattr(g, "article_revision_listener_session", None)
        listener = getattr(g, "article_revision_listener", None)
        if db is None or listener is None:
            return None
        try:
            event.remove(db, "before_commit", listener)
        except Exception:
            # Сессия могла уже быть освобождена при завершении запроса.
            pass
        return None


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
        generated_preview = None
        original_preview = article.preview_image
        before_version = article_version(article)
        previous_pages = capture_article_pages(db_session, article.id)
        try:
            record_revision(
                db_session,
                article,
                user_id=current_user.id,
                username=current_user.username,
                reason="pre_restore",
                snapshot=before_snapshot,
                article_version_value=before_version,
                skip_if_unchanged=False,
            )
            warnings = restore_snapshot(db_session, article, revision.snapshot, actor=current_user)
            if not article.preview_image:
                filename, generated, warning = ensure_article_preview(article.title, fallback=original_preview)
                article.preview_image = filename
                if generated:
                    generated_preview = filename
                if warning:
                    warnings.append(warning)
                elif generated:
                    warnings.append("Для восстановленной версии создана автоматическая обложка.")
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
            g.admin_audit_committed = True
        except ValueError as exc:
            db_session.rollback()
            discard_new_preview(generated_preview, original_preview)
            flash(str(exc), "error")
            return redirect(url_for("admin.article_revision", article_id=article_id, revision_id=revision_id))
        except Exception:
            db_session.rollback()
            discard_new_preview(generated_preview, original_preview)
            logger.exception("Не удалось восстановить версию статьи %s", article_id)
            flash("Не удалось восстановить версию статьи.", "error")
            return redirect(url_for("admin.article_revision", article_id=article_id, revision_id=revision_id))

        notify_public_changes(db_session, (capture_article_pages, article.id, previous_pages))
        try:
            add_article_to_index(article)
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

