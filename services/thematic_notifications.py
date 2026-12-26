"""Thematic email outbox, default off; transport is deliberately not configured.

A provider adapter can be installed only after separate operational acceptance.
The current dispatch contract is exercised by an in-process fake in tests.
"""
from datetime import datetime
import hashlib
from sqlalchemy import select, update, or_, and_
from components.models import (User, Article, ArticleProfile, HistoricalEntity, ResearchWorkspaceItem,
    ThematicEmailPreference as Preference, ThematicEmailDelivery as Delivery)
from utils.search import normalize_query
from services.public_search import validate_query, SearchLimit, ENTITY_KIND_LABELS

MAX_USERS=20
MAX_ARTICLES=100


def _binding(email):return hashlib.sha256(email.strip().casefold().encode()).hexdigest()


def _user(db,owner,skip=False):
    return db.scalar(select(User).where(User.id==owner).with_for_update(skip_locked=skip).execution_options(populate_existing=True))


def _preference(db,owner):return db.get(Preference,owner,with_for_update=True,populate_existing=True)


def _active(user,pref):
    return bool(user and user.has_access and pref and pref.enabled and pref.enabled_at and pref.email_binding==_binding(user.email))


def email_consent_active(user,pref):return _active(user,pref)


def _subscriptions(db,owner):
    rows=db.scalars(select(ResearchWorkspaceItem).where(ResearchWorkspaceItem.owner_id==owner,
        ResearchWorkspaceItem.kind=='subscription').order_by(ResearchWorkspaceItem.id).limit(500)).all()
    active=[]
    for row in rows:
        filters=row.filters
        if not isinstance(filters,dict) or not isinstance(filters.get('kind'),str) or filters['kind'] not in ENTITY_KIND_LABELS:continue
        try:_,terms=validate_query(filters.get('q',''),required=True)
        except SearchLimit:continue
        active.append((filters['kind'],terms,row.created_at))
    return active


def _matches(title,kind,updated,subscriptions):
    # Match the user's thematic filters with the same morphology used by public
    # search; match a currently published passport title, not a draft canonical name.
    normalized=normalize_query(title or '')
    for target,terms,created in subscriptions:
        if target!=kind or (updated and created>updated):continue
        if terms and all(term in normalized for term in terms):return True
    return False


def configure(db,owner,enabled):
    if type(enabled) is not bool:raise ValueError('Некорректная настройка')
    user=_user(db,owner)
    if not user or not user.has_access:raise PermissionError('Войдите в кабинет')
    pref=_preference(db,owner)
    if pref is None:
        pref=Preference(owner_id=owner);db.add(pref)
    if enabled and not _active(user,pref):
        now=datetime.utcnow();pref.enabled=True;pref.enabled_at=now;pref.email_binding=_binding(user.email);pref.cursor_at=now;pref.cursor_id=0;pref.checked_at=None
    elif not enabled:
        pref.enabled=False;pref.email_binding=None
        # Already sent/claimed/uncertain rows remain terminal; pending jobs are
        # suppressed permanently, no historical resend after re-enabling.
        db.execute(update(Delivery).where(Delivery.owner_id==owner,Delivery.status=='pending').values(status='suppressed',finished_at=datetime.utcnow()))
    db.flush();return pref


def prepare_batch(db):
    """Bounded scan of recently created/updated public passport publications.

    This is not a reconstructed publication timeline. Article.updated_at is the
    existing modification time; an old article newly edited/published can match
    once after consent. No pre-consent digest and no duplicate per owner/article.
    """
    owners=db.scalars(select(Preference.owner_id).where(Preference.enabled.is_(True)).order_by(
        Preference.checked_at.asc().nulls_first(),Preference.owner_id).limit(MAX_USERS)).all()
    created=0
    for owner in owners:
        user=_user(db,owner,skip=True)
        if user is None:continue
        pref=_preference(db,owner)
        if not _active(user,pref):
            if pref:
                pref.enabled=False;pref.email_binding=None
                db.execute(update(Delivery).where(Delivery.owner_id==owner,Delivery.status=='pending').values(status='suppressed',finished_at=datetime.utcnow()))
            continue
        subs=_subscriptions(db,owner)
        cursor=pref.cursor_at or pref.enabled_at
        rows=db.execute(select(Article.id,Article.title,Article.updated_at,HistoricalEntity.kind).join(
            ArticleProfile,ArticleProfile.article_id==Article.id).join(HistoricalEntity,HistoricalEntity.id==ArticleProfile.entity_id)
            .where(Article.status=='published',Article.updated_at>=pref.enabled_at,
                or_(Article.updated_at>cursor,and_(Article.updated_at==cursor,Article.id>pref.cursor_id)))
            .order_by(Article.updated_at,Article.id).limit(MAX_ARTICLES)).all()
        existing=set(db.scalars(select(Delivery.article_id).where(Delivery.owner_id==owner,Delivery.article_id.in_([r.id for r in rows])))) if rows else set()
        for row in rows:
            if row.id not in existing and _matches(row.title,row.kind,row.updated_at,subs):
                db.add(Delivery(owner_id=owner,article_id=row.id,status='pending'));created+=1
            pref.cursor_at=row.updated_at;pref.cursor_id=row.id
        # Revisit the consent epoch once the bounded cursor reaches the end.
        # Late commits with an earlier updated_at are not lost forever; existing
        # owner/article rows protect against re-scanning duplicates.
        if len(rows)<MAX_ARTICLES:pref.cursor_at=pref.enabled_at;pref.cursor_id=0
        pref.checked_at=datetime.utcnow();db.flush()
    return created


def _admissible(db,user,pref,row):
    if not _active(user,pref):return None
    if row.created_at<pref.enabled_at:return None
    article=db.execute(select(Article.id,Article.slug,Article.title,Article.updated_at,HistoricalEntity.kind).join(
        ArticleProfile,ArticleProfile.article_id==Article.id).join(HistoricalEntity,HistoricalEntity.id==ArticleProfile.entity_id)
        .where(Article.id==row.article_id,Article.status=='published').with_for_update(of=Article)).one_or_none()
    if article is None or not _matches(article.title,article.kind,article.updated_at,_subscriptions(db,row.owner_id)):return None
    return article


def dispatch_one(db,transport):
    """Single durable attempt. Only the local fake is wired today.

    Persist the claim before invoking a transport. An ambiguous exception or
    process interruption is NOT retried automatically: uncertain/sending need
    reconciliation before any future provider implementation. No credentials,
    email text or exception payload are persisted in the queue.
    """
    candidate=db.execute(select(Delivery.id,Delivery.owner_id).where(Delivery.status=='pending').order_by(Delivery.id).limit(1)).one_or_none()
    if candidate is None:return None
    user=_user(db,candidate.owner_id,skip=True)
    if user is None:db.rollback();return None
    pref=_preference(db,candidate.owner_id)
    row=db.get(Delivery,candidate.id,with_for_update=True,populate_existing=True)
    if row is None or row.status!='pending':db.rollback();return None
    if _admissible(db,user,pref,row) is None:
        row.status='suppressed';row.finished_at=datetime.utcnow();db.commit();return 'suppressed'
    row.status='sending';row.claimed_at=datetime.utcnow();db.commit()
    # Recheck under the same owner -> preference -> delivery lock order.
    user=_user(db,candidate.owner_id);pref=_preference(db,candidate.owner_id)
    row=db.get(Delivery,candidate.id,with_for_update=True,populate_existing=True)
    if row is None or row.status!='sending':db.rollback();return None
    article=_admissible(db,user,pref,row)
    if article is None:
        row.status='suppressed';row.finished_at=datetime.utcnow();db.commit();return 'suppressed'
    try:
        # A future provider must supply a verified idempotency/reconciliation
        # contract; current task never configures or invokes a real provider.
        acknowledged=transport(recipient=user.email,subject='Новый тематический материал',article_slug=article.slug,title=article.title,delivery_id=row.id)
        row.status='sent' if acknowledged is True else 'uncertain'
    except Exception:
        row.status='uncertain'
    row.finished_at=datetime.utcnow();db.commit();return row.status
