"""План и пакетное обновление явно связанных вопросов исторического архива."""

from collections import Counter, defaultdict
import json

from sqlalchemy import and_, func, or_, select

from components.models import (ArticleCitation, AssertionEvidence, AssertionLink,
    HistoricalAssertion, ResearchSuggestion, User)
from services.historical_assertions import _locked_group
from services.research_locator import fragment_locations, locate_fragment, normalized
from services.research_review import register_assertion_question, ReviewConflict


def archive_admin(db, actor_id):
    """Массовый архивный проход — отдельное локальное действие администратора."""
    actor = db.get(User, actor_id, populate_existing=True) if actor_id else None
    if actor is None or not actor.is_admin or not actor.has_access:
        raise PermissionError("Для обработки архива требуется действующий администратор")
    return actor


def _existing_questions(db, article_id):
    return db.scalars(select(ResearchSuggestion).where(
        ResearchSuggestion.article_id == article_id,
        ResearchSuggestion.suggestion_type == "assertion",
    ).order_by(ResearchSuggestion.id).execution_options(populate_existing=True)).all()


def plan_assertion_questions(db, article):
    """План без записи: существующие локаторы и только явно связанные противоречия.

    Для нового вопроса нужна действующая точная цитата статьи и единственное
    место. Значение исторической даты, имя и подобные признаки не являются
    достаточным основанием для установления противоречия или выбора фрагмента.
    """
    diagnostics = Counter()
    candidates = []
    existing = _existing_questions(db, article.id)
    known_groups = {row.assertion_group_id for row in existing}
    for row in existing:
        try:
            payload = json.loads(row.payload_json)
        except (ValueError, TypeError):
            diagnostics["invalid_context"] += 1
            continue
        if not isinstance(payload, dict):
            diagnostics["invalid_context"] += 1
            continue
        stored = payload.get("locator")
        if not isinstance(stored, dict) or not stored.get("key"):
            diagnostics["invalid_context"] += 1
            continue
        reason = payload.get("reason") or "Противоречащие свидетельства"
        if not isinstance(reason, str):
            diagnostics["invalid_context"] += 1
            continue
        locator = locate_fragment(article.content, row.evidence_text, locator=stored)
        if locator is None:
            diagnostics["unlocated_existing"] += 1
            continue
        locations = fragment_locations(article.content, row.evidence_text)
        occurrence = next(i for i, item in enumerate(locations) if item["key"] == locator["key"])
        candidates.append((row.assertion_group_id, row.evidence_text,
                           reason, occurrence))

    # Явная связь contradiction уже существует. Привязка цитаты проверяется
    # одновременно по статье и источнику: переназначенную цитату не используем.
    # Происхождение без точной цитаты позволяет только сообщить о проблеме.
    linked = db.execute(select(AssertionLink.group_id, ArticleCitation.id,
                              ArticleCitation.quote, AssertionEvidence.quote)
        .join(HistoricalAssertion, or_(HistoricalAssertion.id == AssertionLink.left_id,
                                      HistoricalAssertion.id == AssertionLink.right_id))
        .outerjoin(AssertionEvidence, AssertionEvidence.assertion_id == HistoricalAssertion.id)
        .outerjoin(ArticleCitation, and_(ArticleCitation.id == AssertionEvidence.article_citation_id,
                    ArticleCitation.source_id == AssertionEvidence.source_id,
                    ArticleCitation.article_id == article.id))
        .where(AssertionLink.kind == "contradiction", or_(
            HistoricalAssertion.origin_article_id == article.id, ArticleCitation.id.is_not(None)))
        .order_by(AssertionLink.group_id)).all()
    quotes = defaultdict(set)
    inconsistent = set()
    missing_quotes = set()
    for group_id, citation_id, citation_quote, evidence_quote in linked:
        if group_id in known_groups:
            continue
        group_quotes = quotes[group_id]
        if citation_id is None:
            continue
        quote, evidence = normalized(citation_quote), normalized(evidence_quote)
        if quote and evidence and quote != evidence:
            inconsistent.add(group_id)
        elif quote:
            group_quotes.add(quote)
        else:
            missing_quotes.add(group_id)
    for group_id, fragments in sorted(quotes.items()):
        if group_id in missing_quotes:
            diagnostics["missing_exact_quote"] += 1
            continue
        if group_id in inconsistent or len(fragments) > 1:
            diagnostics["ambiguous_fragment"] += 1
            continue
        if not fragments:
            diagnostics["missing_fragment"] += 1
            continue
        fragment = next(iter(fragments))
        if locate_fragment(article.content, fragment) is None:
            diagnostics["ambiguous_or_missing_location"] += 1
            continue
        candidates.append((group_id, fragment, "Явно связанные противоречащие свидетельства", None))
    group_ids = {item[0] for item in candidates}
    if group_ids:
        valid = set(db.scalars(select(HistoricalAssertion.group_id)
            .where(HistoricalAssertion.group_id.in_(group_ids))
            .group_by(HistoricalAssertion.group_id).having(func.count(HistoricalAssertion.id) >= 2)))
        diagnostics["incomplete_group"] += len(group_ids - valid)
        candidates = [item for item in candidates if item[0] in valid]
    candidates.sort(key=lambda item: item[0])
    return candidates, diagnostics


def refresh_assertion_questions(db, article, actor_id, *, dry_run=False, outcomes=None, locked_groups=None):
    """План и применение используют одну регистрацию и правила переходов."""
    archive_admin(db, actor_id)
    candidates, diagnostics = plan_assertion_questions(db, article)
    groups = {item[0] for item in candidates}
    if not dry_run:
        if locked_groups is None:
            for group_id in sorted(groups):
                _locked_group(db, actor_id, group_id)
        else:
            groups = locked_groups
        candidates, diagnostics = plan_assertion_questions(db, article)
    transitions = Counter()
    for group_id, fragment, reason, occurrence in candidates:
        if group_id not in groups:
            diagnostics["changed_during_plan"] += 1
            continue
        try:
            register_assertion_question(db, actor_id, article_id=article.id,
                group_id=group_id, fragment=fragment, reason=reason, occurrence=occurrence,
                dry_run=dry_run, outcomes=transitions)
        except ReviewConflict:
            diagnostics["context_conflict"] += 1
    diagnostics.update(transitions)
    if outcomes is not None:
        outcomes[("assertion", "candidates")] += len(candidates)
        for key, value in transitions.items():
            outcomes[("assertion", key)] += value
        for key, value in diagnostics.items():
            if key not in transitions:
                category = "invalid_context" if key in {"invalid_context","unlocated_existing","missing_exact_quote","missing_fragment"} else "conflicts"
                outcomes[("assertion", category)] += value
    return len(candidates), diagnostics
