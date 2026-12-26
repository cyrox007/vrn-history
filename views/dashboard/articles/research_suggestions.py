"""Editor API for extraction suggestions and explicit review actions."""
from datetime import datetime
import json

from flask import jsonify, request, g, url_for
from flask.views import MethodView
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from services.historical_editor import editor_state, choices, command, locate_question, refresh_question
from services.historical_access import HistoricalAccess
from services.historical_format import labels_for_values
from services.bibliographic_formatter import source_reference
from services.indexnow import capture_article_pages, capture_assertion_pages, capture_entity_card, notify_public_changes
from setting import config

from components.decorators.auth import login_required
from components.decorators.db import get_session
from components.models.article import Article
from components.models import ResearchSource,HistoricalAssertion,ArchiveOCRFragment
from components.models.historical_event import ResearchSuggestion
from services.legacy_footnotes import refresh_article_citation_suggestions
from services.research_review import article_actor, get_article_questions, question_page, serialize_questions, resolve_question, ReviewConflict, _history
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


def _matching_profile_ids(db,article):
    # Проверяем только тип паспорта конкретной статьи до LIMIT, не всю очередь и не текст.
    rows=db.scalars(select(ResearchSuggestion).where(ResearchSuggestion.article_id==article.id,
        ResearchSuggestion.suggestion_type=="profile",ResearchSuggestion.status=="pending")).all()
    return [row.id for row in rows if _profile_value_matches(article,row)]


def _page(db,actor,article):
    status=request.args.get("status","all")
    if status not in {"all","pending","deferred","resolved"}:raise ValueError("Неизвестный статус")
    statuses=("pending","deferred") if status=="all" else ("accepted","rejected") if status=="resolved" else (status,)
    rows,total,next_id,queue_token=question_page(db,actor.id,article.id,
        after_id=request.args.get("after_id",type=int),offset=request.args.get("offset",0,type=int),
        limit=request.args.get("limit",100,type=int),statuses=statuses,
        legacy=request.args.get("legacy")=="1",excluded_ids=_matching_profile_ids(db,article),include_ocr_stale=status=="resolved")
    values=serialize_questions(db,actor.id,rows)
    if actor.is_admin:
        ocr_values=[v for v in values if v.get("suggestion_type")=="ocr_entity"]
        fragment_ids={v["payload"]["ocr_fragment_id"] for v in ocr_values}
        fragments=dict(db.execute(select(ArchiveOCRFragment.id,ArchiveOCRFragment.quote).where(
            ArchiveOCRFragment.id.in_(fragment_ids))).all()) if fragment_ids else {}
        for value in ocr_values:
            payload=value["payload"]
            value["ocr_quote"]=fragments.get(payload["ocr_fragment_id"])
            value["ocr_archive_url"]=url_for("admin.archive_ocr",source_id=payload["source_id"],page_id=payload["page_id"],
                revision=payload["scan_revision"],version=payload["review_version"])
    evidence=[e for v in values for a in v.get("payload",{}).get("alternatives",[]) for e in a.get("evidence",[]) if e.get("source_id")]
    ids={e["source_id"] for e in evidence}
    names={r.id:source_reference(r).text for r in db.scalars(select(ResearchSource).where(ResearchSource.id.in_(ids)))} if ids else {}
    for e in evidence:e["source_title"]=names.get(e["source_id"])
    alternatives=[a for v in values for a in v.get("payload",{}).get("alternatives",[]) if a.get("id") and not a.get("restricted")]
    ids={a["id"] for a in alternatives}
    states={i:(status,primary,public) for i,status,primary,public in db.execute(select(
        HistoricalAssertion.id,HistoricalAssertion.status,HistoricalAssertion.is_primary,HistoricalAssertion.is_public).where(HistoricalAssertion.id.in_(ids)))} if ids else {}
    history_alternatives=[a for v in values for d in v.get('decision_history',[]) for a in ((d.get('basis_payload') or {}).get('alternatives') or []) if a.get('id') and not a.get('restricted')]
    labels_for_values(db,[*alternatives,*history_alternatives],actor)
    for a in alternatives:
        if a["id"] in states:a["status"],a["is_primary"],a["is_public"]=states[a["id"]]
    return {"suggestions":values,"total":total,"next_after_id":next_id,"queue_token":queue_token}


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
        try:
            article_actor(db_session,current_user.id,article)
            mode=request.args.get('mode')
            if mode=='historical':
                result=editor_state(db_session,current_user.id,article.id,request.args.get('entity_id',type=int))
            elif mode=='choices':
                result=choices(db_session,current_user.id,article.id,request.args.get('kind'),request.args.get('q',''),request.args.get('source_id',type=int),request.args.get('page',1,type=int),request.args.get('selected_id',type=int))
            else:result=_page(db_session,current_user,article)
        except PermissionError:
            return jsonify({"error":"Нет доступа к статье"}),403
        except ValueError as exc:
            return jsonify({"error":str(exc)}),400
        return jsonify(result)

    @login_required
    @get_session
    def post(self, current_user, db_session):
        """Analyze unsaved editor text ephemerally; do not write canonical data."""
        data = request.get_json(silent=True) or {}
        if data.get("mode") in {"historical","locate","refresh_question"}:
            try:
                mode=data["mode"];article_id=int(data["article_id"])
                if mode=="historical":
                    group_id = data.get("group_id")
                    before = capture_assertion_pages(db_session, group_id)
                    result=command(db_session,current_user.id,article_id,data)
                elif mode=="refresh_question":result=refresh_question(db_session,current_user.id,article_id,int(data["question_id"]))
                else:
                    html=data.get("content")
                    if not isinstance(html,str) or len(html)>MAX_CONTENT_CHARS:raise ValueError("Недопустимый текст")
                    result=locate_question(db_session,current_user.id,article_id,int(data["question_id"]),html)
                if mode!="locate":db_session.commit()
                if mode=="historical":
                    notify_public_changes(db_session, (capture_assertion_pages, group_id, before))
                return jsonify(result)
            except PermissionError:
                db_session.rollback();return jsonify({"error":"Нет доступа"}),403
            except (ReviewConflict,IntegrityError):
                db_session.rollback();return jsonify({"error":"Данные изменились; обновите и повторите решение"}),409
            except (ValueError,TypeError,KeyError) as exc:
                db_session.rollback();return jsonify({"error":str(exc)}),400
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
            if article is None:
                return jsonify({"error":"Статья не найдена"}),404
            try:
                article_actor(db_session,current_user.id,article)
            except PermissionError:
                return jsonify({"error":"Нет доступа к статье"}),403
            if article is not None:
                suggestions.extend(extract_relation_suggestions(db_session, article, html=content))
                suggestions.sort(key=lambda row: (-row.get("confidence", 0), row.get("suggestion_type", ""), row.get("target_key", "")))
        actor=db_session.get(type(current_user),current_user.id,populate_existing=True)
        if actor is None or not actor.can_access_admin:return jsonify({"error":"Нет доступа"}),403
        access=HistoricalAccess(db_session,actor,suggestions)
        return jsonify({"suggestions":[value for item in suggestions for value,hidden in [access.sanitize(item)] if not hidden]})


class ArticleResearchSuggestionsRefreshView(MethodView):
    @login_required
    @get_session
    def post(self, current_user, db_session, article_id):
        """Re-scan the saved article and update its review queue explicitly."""
        article = db_session.get(Article, article_id, with_for_update=True)
        if article is None:
            return jsonify({"error": "Статья не найдена"}), 404

        try:
            article_actor(db_session,current_user.id,article)
        except PermissionError:
            return jsonify({"error":"Нет доступа к статье"}),403
        persist_article_suggestions(db_session, article)
        persist_relation_suggestions(db_session, article)
        refresh_article_citation_suggestions(db_session, article)
        for row in db_session.scalars(select(ResearchSuggestion).where(
            ResearchSuggestion.id.in_(_matching_profile_ids(db_session,article)))):
            row.status="accepted"
            row.reviewed_by=current_user.id
            row.reviewed_at=datetime.utcnow()
        db_session.commit()
        return jsonify(_page(db_session,current_user,article))



class ArticleResearchSuggestionReviewView(MethodView):
    @login_required
    @get_session
    def post(self, current_user, db_session, suggestion_id):
        row = db_session.get(ResearchSuggestion, suggestion_id)
        if row is None or (row.suggestion_type == "ocr_entity" and not current_user.is_admin):
            return jsonify({"error": "Предложение не найдено"}), 404
        article = Article.get_by_id(db_session, row.article_id)
        if article is None:
            return jsonify({"error": "Статья не найдена"}), 404

        try:
            actor = article_actor(db_session,current_user.id,article)
        except PermissionError:
            return jsonify({"error":"Нет доступа к статье"}),403
        data = request.get_json(silent=True) or {}
        action = data.get("action")
        if row.suggestion_type in {"ocr_entity","correction"}:
            if row.suggestion_type == "ocr_entity" and not actor.is_admin:
                return jsonify({"error":"Нет доступа к вопросу"}),403
            try:
                result=resolve_question(db_session,current_user.id,row.id,expected_version=data.get("expected_version"),
                    action=action,reason=data.get("reason"),detail=data.get("detail"))
                db_session.commit()
                if row.suggestion_type=="ocr_entity":g.admin_audit_recorded=True
                return jsonify({"ok":True,"status":result.status,"version":result.version})
            except PermissionError:
                db_session.rollback();return jsonify({"error":"Нет доступа к вопросу"}),403
            except ReviewConflict as exc:
                db_session.rollback();return jsonify({"error":str(exc)}),409
            except (ValueError,TypeError,KeyError) as exc:
                db_session.rollback();return jsonify({"error":str(exc)}),400
        if row.suggestion_type in {"assertion","citation"} or action in {"defer","reopen"} or (row.status=="deferred" and action=="reject"):
            try:
                # Старый клиент А01 может отклонить ещё не изменявшийся вопрос.
                expected = data.get("expected_version",1)
                article_before = capture_article_pages(db_session,article.id)
                group_id = row.assertion_group_id
                group_before = capture_assertion_pages(db_session,group_id)
                result = resolve_question(db_session,current_user.id,row.id,
                    expected_version=expected,action=action,
                    reason=data.get("reason") or ("Отклонено редактором" if action=="reject" else None),
                    detail=data.get("detail"))
                db_session.commit()
                notify_public_changes(db_session, (capture_article_pages, article.id, article_before),
                                      (capture_assertion_pages, group_id, group_before))
                return jsonify({"ok":True,"status":result.status,"version":result.version})
            except PermissionError:
                db_session.rollback()
                return jsonify({"error":"Нет доступа к вопросу"}),403
            except ReviewConflict as exc:
                db_session.rollback()
                return jsonify({"error":str(exc)}),409
            except (ValueError,TypeError,KeyError) as exc:
                db_session.rollback()
                return jsonify({"error":str(exc)}),400
        # Штатные команды А01: блокировка статьи и вопроса в одном порядке.
        db_session.get(Article,article.id,with_for_update=True,populate_existing=True)
        row = db_session.get(ResearchSuggestion,suggestion_id,with_for_update=True,populate_existing=True)
        if row.status != "pending" or row.version != data.get("expected_version",1):
            return jsonify({"error":"Вопрос уже изменён"}),409
        if action == "reject":
            reject_suggestion(db_session, row, current_user.id)
            _history(row,actor,action,data.get("reason") or "Отклонено редактором",previous="pending")
            db_session.commit()
            return jsonify({"ok": True, "status": "rejected"})
        if action == "accept_event":
            try:
                entity_id = article.profile.entity_id if config.INDEXNOW_KEY and article.profile else None
                before = capture_entity_card(db_session, entity_id)
                event = accept_event_suggestion(db_session, article, row, current_user.id)
                _history(row,actor,action,data.get("reason") or "Принято редактором",previous="pending")
                db_session.commit()
            except ValueError as exc:
                db_session.rollback()
                return jsonify({"error": str(exc)}), 400
            notify_public_changes(db_session, (capture_entity_card, entity_id, before))
            return jsonify({"ok": True, "status": "accepted", "event_id": event.id})
        if action == "accept_relation":
            try:
                entity_id = article.profile.entity_id if config.INDEXNOW_KEY and article.profile else None
                target_id = int(json.loads(row.payload_json).get("target_entity_id") or 0) if config.INDEXNOW_KEY else None
                before = capture_entity_card(db_session, entity_id)
                target_before = capture_entity_card(db_session, target_id)
                article_before = capture_article_pages(db_session, article.id)
                relation, _ = accept_relation_suggestion(db_session, article, row, current_user.id)
                _history(row,actor,action,data.get("reason") or "Принято редактором",previous="pending")
                db_session.commit()
            except ValueError as exc:
                db_session.rollback()
                return jsonify({"error": str(exc)}), 400
            notify_public_changes(db_session, (capture_article_pages, article.id, article_before),
                                  (capture_entity_card, entity_id, before),
                                  (capture_entity_card, target_id, target_before))
            return jsonify({"ok": True, "status": "accepted", "relation_id": relation.id})
        return jsonify({"error": "Неизвестное действие"}), 400
