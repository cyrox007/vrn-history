"""Thematic email outbox, default off; no provider is configured by default.

A provider adapter can be installed only after separate operational acceptance.
The controlled SMTP pilot reuses this contract; tests use synthetic transports.
"""
from datetime import datetime
import hashlib
from sqlalchemy import select, update, or_, and_
from components.models import (User, Article, ArticleProfile, HistoricalEntity, ResearchWorkspaceItem,
    ThematicEmailPreference as Preference, ThematicEmailDelivery as Delivery)
from services.public_search import validate_query, normalized_search_terms, SearchLimit, ENTITY_KIND_LABELS

MAX_USERS=20
MAX_ARTICLES=100


def _binding(email):return hashlib.sha256(email.strip().casefold().encode()).hexdigest()


def _user(db,owner,skip=False):
    return db.scalar(select(User).where(User.id==owner).with_for_update(skip_locked=skip).execution_options(populate_existing=True))


def _preference(db,owner):return db.get(Preference,owner,with_for_update=True,populate_existing=True)


def _active(user,pref):
    return bool(user and user.has_access and pref and pref.enabled and pref.enabled_at and pref.email_binding==_binding(user.email))


def email_consent_active(user,pref):return _active(user,pref)


def _channel_fields(channel):
    if channel=="email":
        return "enabled","enabled_at","cursor_at","cursor_id","checked_at"
    if channel=="telegram":
        return "telegram_enabled","telegram_enabled_at","telegram_cursor_at","telegram_cursor_id","telegram_checked_at"
    raise ValueError("Неизвестный канал")


def _channel_active(user,pref,channel):
    if channel=="email":return _active(user,pref)
    return bool(user and user.has_access and pref and pref.telegram_enabled and pref.telegram_enabled_at and pref.telegram_binding)


def _suppress(db,owner,channel):
    db.execute(update(Delivery).where(Delivery.owner_id==owner,Delivery.channel==channel,
        Delivery.status=='pending').values(status='suppressed',finished_at=datetime.utcnow()))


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
    normalized=' '.join(normalized_search_terms(title))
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
        _suppress(db,owner,'email')
    db.flush();return pref


def prepare_batch(db, channel="email", *, owner_id=None, recipient_allowed=None):
    """Same bounded scan and durable dedupe, independently per verified channel."""
    enabled,epoch,cursor_field,cursor_id,checked=_channel_fields(channel)
    owners_query=select(Preference.owner_id).where(getattr(Preference,enabled).is_(True))
    if owner_id is not None:owners_query=owners_query.where(Preference.owner_id==owner_id)
    owners=db.scalars(owners_query.order_by(
        getattr(Preference,checked).asc().nulls_first(),Preference.owner_id).limit(MAX_USERS)).all()
    created=0
    for owner in owners:
        user=_user(db,owner,skip=True)
        if user is None:continue
        # A controlled pilot never modifies a preference/outbox outside its scope,
        # including stale consent after the configured recipient changed.
        if recipient_allowed is not None and not recipient_allowed(user):continue
        pref=_preference(db,owner)
        if not _channel_active(user,pref,channel):
            if pref:
                setattr(pref,enabled,False)
                if channel=="email":pref.email_binding=None
                _suppress(db,owner,channel)
            continue
        subs=_subscriptions(db,owner)
        epoch_value=getattr(pref,epoch)
        cursor=getattr(pref,cursor_field) or epoch_value
        rows=db.execute(select(Article.id,Article.title,Article.updated_at,HistoricalEntity.kind).join(
            ArticleProfile,ArticleProfile.article_id==Article.id).join(HistoricalEntity,HistoricalEntity.id==ArticleProfile.entity_id)
            .where(Article.status=='published',Article.updated_at>=epoch_value,
                or_(Article.updated_at>cursor,and_(Article.updated_at==cursor,Article.id>getattr(pref,cursor_id))))
            .order_by(Article.updated_at,Article.id).limit(MAX_ARTICLES)).all()
        existing=set(db.scalars(select(Delivery.article_id).where(Delivery.owner_id==owner,Delivery.channel==channel,
            Delivery.article_id.in_([r.id for r in rows])))) if rows else set()
        for row in rows:
            if row.id not in existing and _matches(row.title,row.kind,row.updated_at,subs):
                db.add(Delivery(owner_id=owner,article_id=row.id,channel=channel,status='pending'));created+=1
            setattr(pref,cursor_field,row.updated_at);setattr(pref,cursor_id,row.id)
        if len(rows)<MAX_ARTICLES:
            setattr(pref,cursor_field,epoch_value);setattr(pref,cursor_id,0)
        setattr(pref,checked,datetime.utcnow());db.flush()
    return created


def _admissible(db,user,pref,row):
    if not _channel_active(user,pref,row.channel):return None
    if row.created_at<getattr(pref,_channel_fields(row.channel)[1]):return None
    article=db.execute(select(Article.id,Article.slug,Article.title,Article.updated_at,HistoricalEntity.kind).join(
        ArticleProfile,ArticleProfile.article_id==Article.id).join(HistoricalEntity,HistoricalEntity.id==ArticleProfile.entity_id)
        .where(Article.id==row.article_id,Article.status=='published').with_for_update(of=Article)).one_or_none()
    if article is None or not _matches(article.title,article.kind,article.updated_at,_subscriptions(db,row.owner_id)):return None
    return article


def dispatch_one(db,transport,channel="email", *, owner_id=None, recipient_allowed=None, before_transport=None):
    """Single durable attempt, optionally restricted to a confirmed pilot recipient.

    Persist the claim before invoking a transport. An ambiguous exception or
    process interruption is NOT retried automatically: uncertain/sending need
    reconciliation before any future provider implementation. An explicit False
    from before_transport may release a claim only because transport has not
    been called. The next invocation rechecks consent and article eligibility.
    No credentials,
    email text or exception payload are persisted in the queue.
    """
    _channel_fields(channel)
    candidate_query=select(Delivery.id,Delivery.owner_id).where(Delivery.channel==channel,Delivery.status=='pending')
    if owner_id is not None:candidate_query=candidate_query.where(Delivery.owner_id==owner_id)
    candidate=db.execute(candidate_query.order_by(Delivery.id).limit(1)).one_or_none()
    if candidate is None:return None
    user=_user(db,candidate.owner_id,skip=True)
    if user is None:db.rollback();return None
    if recipient_allowed is not None and not recipient_allowed(user):
        db.rollback();return 'recipient_not_allowed'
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
    if article is None or (recipient_allowed is not None and not recipient_allowed(user)):
        row.status='suppressed';row.finished_at=datetime.utcnow();db.commit();return 'suppressed'
    # The optional guard is separate from the transport. Only this explicit
    # pre-invocation refusal proves no delivery attempt took place. Never
    # infer that from a False result, exception, or interrupted transport.
    if before_transport is not None and before_transport() is False:
        row.status='pending';row.claimed_at=None;row.finished_at=None;db.commit();return 'deferred'
    try:
        # A future provider must supply a verified idempotency/reconciliation
        # contract; the controlled SMTP pilot intentionally performs no retries.
        recipient=user.email if channel=='email' else pref.telegram_binding
        acknowledged=transport(recipient=recipient,subject='Новый тематический материал',article_slug=article.slug,title=article.title,delivery_id=row.id)
        row.status='sent' if acknowledged is True else 'uncertain'
    except Exception:
        row.status='uncertain'
    row.finished_at=datetime.utcnow();db.commit();return row.status


def thematic_recommendations(db, owner, limit=8):
    """Private, explicitly saved interests only: at most 300 recent passports.

    No tracking history, profile of visitors, new scientific claims, or cache.
    """
    from sqlalchemy.orm import joinedload, load_only
    from utils.seo import article_public_path
    user=db.get(User,owner,populate_existing=True)
    if not user or not user.has_access:return []
    subscriptions=_subscriptions(db,owner)[:20]
    if not subscriptions:return []
    rows=db.execute(select(Article,HistoricalEntity.kind).join(
        ArticleProfile,ArticleProfile.article_id==Article.id).join(HistoricalEntity,HistoricalEntity.id==ArticleProfile.entity_id)
        .where(Article.status=="published").options(load_only(Article.id,Article.title,Article.slug,Article.category_id,Article.updated_at),
            joinedload(Article.category))
        .order_by(Article.updated_at.desc(),Article.id.desc()).limit(300)).all()
    results=[]
    for article,kind in rows:
        if _matches(article.title,kind,None,subscriptions):
            results.append({"title":article.title,"url":article_public_path(article)})
            if len(results)>=max(1,min(8,limit)):break
    return results
