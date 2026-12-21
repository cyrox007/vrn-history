"""Editor API for extraction suggestions and explicit review actions."""
from datetime import datetime
import json

from flask import jsonify, request
from flask.views import MethodView

from components.decorators.auth import login_required
from components.decorators.db import get_session
from components.models.article import Article
from components.models.historical_event import ResearchSuggestion
from services.legacy_footnotes import refresh_article_citation_suggestions
from services.relation_extraction import (
    accept_relation_suggestion,
    extract_relation_suggestions,
    persist_relation_suggestions,
)
from services.research_extraction import (
    accept_event_suggestion,
    extract_research_suggestions,
    pending_article_suggestions,
    persist_article_suggestions,
    reject_suggestion,
    serialize_suggestion,
)


MAX_CONTENT_CHARS = 2_000_000
PROFILE_KINDS = {"article", "person", "temple"}


def _profile_value_matches(article, row):
    if row.suggestion_type != "profile" or article.profile is None:
        return False
    try:
        payload = json.loads(row.payload_json)
    except (TypeError, ValueError):
        return False
    field = payload.get("field")
    expected = str(payload.get("value") or "")
    if field not in {"birth_date", "death_date", "founded_year", "closed_year"}:
        return False
    actual = getattr(article.profile, field, None)
    if actual is None:
        return False
    actual_value = actual.isoformat() if hasattr(actual, "isoformat") else str(actual)
    return actual_value == expected


def _visible_rows(article, rows):
    return [row for row in rows if not _profile_value_matches(article, row)]


class ArticleResearchSuggestionsView(MethodView):
    @login_required
    @get_session
    def get(self, current_user, db_session):
        """Read the already persisted review queue without changing it."""
        article_id = request.args.get("article_id", type=int)
        if not article_id:
            return jsonify({"error": "article_id is required"}), 400
        article = Article.get_by_id(db_session, article_id)
        if article is None:
            return jsonify({"error": "Статья не найдена"}), 404
        rows = _visible_rows(
            article,
            pending_article_suggestions(db_session, article.id),
        )
        return jsonify({"suggestions": [serialize_suggestion(row) for row in rows]})

    @login_required
    @get_session
    def post(self, current_user, db_session):
        """Analyze unsaved editor text ephemerally; do not write canonical data."""
        data = request.get_json(silent=True) or {}
        content = data.get("content") or ""
        if not isinstance(content, str):
            return jsonify({"error": "content must be a string"}), 400
        if len(content) > MAX_CONTENT_CHARS:
            return jsonify({"error": "Текст слишком велик для анализа."}), 413
        profile_kind = data.get("profile_kind")
        if profile_kind not in PROFILE_KINDS:
            profile_kind = None

        suggestions = extract_research_suggestions(content, profile_kind=profile_kind)
        article_id = data.get("article_id")
        if article_id:
            try:
                article_id = int(article_id)
            except (TypeError, ValueError):
                article_id = None
            article = Article.get_by_id(db_session, article_id) if article_id else None
            if article is not None:
                suggestions.extend(extract_relation_suggestions(db_session, article, html=content))
                suggestions.sort(key=lambda row: (-row.get("confidence", 0), row.get("suggestion_type", ""), row.get("target_key", "")))
        return jsonify({"suggestions": suggestions})


class ArticleResearchSuggestionsRefreshView(MethodView):
    @login_required
    @get_session
    def post(self, current_user, db_session, article_id):
        """Re-scan the saved article and update its review queue explicitly."""
        article = db_session.get(Article, article_id, with_for_update=True)
        if article is None:
            return jsonify({"error": "Статья не найдена"}), 404

        persist_article_suggestions(db_session, article)
        persist_relation_suggestions(db_session, article)
        refresh_article_citation_suggestions(db_session, article)
        rows = pending_article_suggestions(db_session, article.id)
        visible = []
        for row in rows:
            if _profile_value_matches(article, row):
                row.status = "accepted"
                row.reviewed_by = current_user.id
                row.reviewed_at = datetime.utcnow()
                continue
            visible.append(row)
        db_session.commit()
        return jsonify({"suggestions": [serialize_suggestion(row) for row in visible]})


class ArticleResearchSuggestionReviewView(MethodView):
    @login_required
    @get_session
    def post(self, current_user, db_session, suggestion_id):
        row = db_session.get(ResearchSuggestion, suggestion_id)
        if row is None:
            return jsonify({"error": "Предложение не найдено"}), 404
        article = Article.get_by_id(db_session, row.article_id)
        if article is None:
            return jsonify({"error": "Статья не найдена"}), 404

        action = (request.get_json(silent=True) or {}).get("action")
        if action == "reject":
            reject_suggestion(db_session, row, current_user.id)
            db_session.commit()
            return jsonify({"ok": True, "status": "rejected"})
        if action == "accept_event":
            try:
                event = accept_event_suggestion(db_session, article, row, current_user.id)
                db_session.commit()
            except ValueError as exc:
                db_session.rollback()
                return jsonify({"error": str(exc)}), 400
            return jsonify({"ok": True, "status": "accepted", "event_id": event.id})
        if action == "accept_relation":
            try:
                relation, _ = accept_relation_suggestion(db_session, article, row, current_user.id)
                db_session.commit()
            except ValueError as exc:
                db_session.rollback()
                return jsonify({"error": str(exc)}), 400
            return jsonify({"ok": True, "status": "accepted", "relation_id": relation.id})
        return jsonify({"error": "Неизвестное действие"}), 400
