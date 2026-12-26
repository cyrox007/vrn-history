"""Explicit review of plain-text public discussion on a live publication."""
from datetime import datetime,timedelta
from hashlib import sha256
import json,re,unicodedata
from flask import current_app, has_app_context
from sqlalchemy import select,func
from components.models import Article,ArticleComment,User
from components.models.user import USER_ROLES
from services.article_revisions import article_version
from services.historical_access import article_manageable
from services.research_review import ReviewConflict
from services.admin_audit import stage_activity

STATUSES={"pending":"Ожидает модерации","approved":"Одобрен","rejected":"Отклонён","withdrawn":"Отозван"}
MAX_PUBLIC=50
MAX_PENDING=10
MAX_HOUR=5


def comments_enabled():
    return has_app_context() and bool(current_app.config.get("ARTICLE_COMMENTS_ENABLED",False))


def _positive(value):
    if type(value) is int or (type(value) is str and value.isascii() and value.isdecimal() and len(value)<=10):
        value=int(value)
        if 1<=value<=2147483647:return value
    raise ValueError("Некорректный идентификатор или версия")


def _binding(article):
    if article is None or article.status!="published" or not article_version(article):return None
    basis=[article.id,article_version(article),article.title,article.content,article.slug,article.category_id]
    return sha256(json.dumps(basis,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()


def comment_binding(db,article_id):
    article=db.scalar(select(Article).where(Article.id==article_id,Article.status=="published").execution_options(populate_existing=True))
    return _binding(article)


def _actor(db,owner):
    user=db.scalar(select(User).where(User.id==owner).with_for_update().execution_options(populate_existing=True))
    if user is None or not user.has_access:raise PermissionError("Необходим действующий аккаунт")
    return user


def _article(db,article_id):
    article=db.scalar(select(Article).where(Article.id==article_id).with_for_update().execution_options(populate_existing=True))
    if article is None:raise LookupError("Материал не найден")
    return article


def _normalize(value,limit,minimum=1):
    if not isinstance(value,str):raise ValueError("Некорректный текст")
    value=unicodedata.normalize("NFC",value).strip()
    if not minimum<=len(value)<=limit or any(unicodedata.category(c).startswith("C") and c not in "\n\t" for c in value):
        raise ValueError("Недопустимый текст или длина")
    return value


def _text(data):
    alias=_normalize(data.get("display_name"),60,2)
    if not re.fullmatch(r"[\w .,'’-]+",alias,flags=re.UNICODE) or '@' in alias:
        raise ValueError("Укажите псевдоним или имя без контактных данных")
    body=_normalize(data.get("body"),2000,3)
    # Discussion is not a source submission; direct evidence links already
    # have a separate reviewed workflow. Fail closed on obvious link spam.
    if re.search(r"(?i)(https?\s*:|www\.|t\.me/|@\w+\.|mailto:)",body):
        raise ValueError("Ссылки и контакты не допускаются; источник можно предложить редактору отдельно")
    return alias,body


def _audit(db,actor,row,action):
    # No comment body or email in the administrative journal.
    stage_activity(db_session=db,user_id=actor.id,username=actor.username,
        action="discussion."+action,entity_type="article_comment",entity_id=row.id,
        description="Изменение статуса комментария",changes={"article_id":row.article_id,"status":row.status,"version":row.version})


def submit_comment(db,owner,data):
    if not comments_enabled():raise PermissionError("Комментарии отключены")
    actor=_actor(db,owner)
    article=_article(db,_positive(data.get("article_id")))
    binding=_binding(article)
    if not binding or data.get("binding")!=binding:raise ReviewConflict("Публикация изменилась. Откройте её заново.")
    alias,body=_text(data)
    fingerprint=sha256(json.dumps([binding,alias,body],ensure_ascii=False).encode()).hexdigest()
    existing=db.scalar(select(ArticleComment).where(ArticleComment.owner_id==owner,ArticleComment.article_id==article.id,
        ArticleComment.fingerprint==fingerprint))
    if existing is not None:return existing
    now=datetime.utcnow()
    if db.scalar(select(func.count()).select_from(ArticleComment).where(ArticleComment.owner_id==owner,
        ArticleComment.created_at>=now-timedelta(hours=1)))>=MAX_HOUR:
        raise ValueError("Лимит комментариев за час")
    if db.scalar(select(func.count()).select_from(ArticleComment).where(ArticleComment.owner_id==owner,
        ArticleComment.status=="pending"))>=MAX_PENDING:
        raise ValueError("Дождитесь модерации прежних комментариев")
    row=ArticleComment(article_id=article.id,owner_id=actor.id,binding=binding,fingerprint=fingerprint,
                       display_name=alias,body=body,status="pending",version=1)
    db.add(row);db.flush();_audit(db,actor,row,"submit")
    return row


def withdraw_comment(db,owner,data):
    actor=_actor(db,owner)
    row=db.scalar(select(ArticleComment).where(ArticleComment.owner_id==owner,
        ArticleComment.id==_positive(data.get("id"))).with_for_update().execution_options(populate_existing=True))
    if row is None:raise LookupError("Комментарий не найден")
    if row.status=="withdrawn":return row
    if row.version!=_positive(data.get("version")):raise ReviewConflict("Комментарий уже изменён")
    if row.status not in {"pending","approved"}:raise ValueError("Комментарий уже рассмотрен")
    row.status="withdrawn";row.version+=1;_audit(db,actor,row,"withdraw");db.flush()
    return row


def _moderatable(db,actor_id,article_id):
    actor=db.get(User,actor_id,populate_existing=True)
    if actor is None or not actor.can_access_admin:raise PermissionError("Требуются полномочия модератора")
    article=db.scalar(select(Article).where(Article.id==article_id,article_manageable(actor)).execution_options(populate_existing=True))
    if article is None:raise LookupError("Материал не найден")
    return actor,article


def moderation_rows(db,actor_id,article_id=None,after=0):
    actor=db.get(User,actor_id,populate_existing=True)
    if not actor or not actor.can_access_admin:raise PermissionError("Требуются полномочия модератора")
    if article_id is not None:
        _moderatable(db,actor_id,article_id)
    q=select(ArticleComment,Article.title,Article.status,Article.updated_at,Article.id).select_from(ArticleComment).join(Article,Article.id==ArticleComment.article_id).where(
        article_manageable(actor),ArticleComment.id>after)
    if article_id is None:q=q.where(ArticleComment.status=="pending")
    else:q=q.where(ArticleComment.article_id==article_id)
    rows=db.execute(q.order_by(ArticleComment.id).limit(51)).all()
    return rows[:50],rows[49][0].id if len(rows)>50 else None


def moderate(db,actor_id,article_id,data):
    if not comments_enabled():raise PermissionError("Комментарии отключены")
    # Lock moderator and target user in consistent ascending order. Acquire
    # the article before the comment; the submit path uses owner->article.
    rid=_positive(data.get("id"))
    owner=db.scalar(select(ArticleComment.owner_id).where(ArticleComment.id==rid,ArticleComment.article_id==article_id))
    if owner is None:raise LookupError("Комментарий не найден")
    actors={u.id:u for u in db.scalars(select(User).where(User.id.in_({actor_id,owner}))
        .order_by(User.id).with_for_update().execution_options(populate_existing=True)).all()}
    actor=actors.get(actor_id);author=actors.get(owner)
    if actor is None or not actor.can_access_admin:raise PermissionError("Требуются полномочия модератора")
    article=_article(db,article_id)
    if not actor.is_admin and article.author_id!=actor.id:raise LookupError("Материал не найден")
    row=db.scalar(select(ArticleComment).where(ArticleComment.id==rid,ArticleComment.article_id==article_id)
                  .with_for_update().execution_options(populate_existing=True))
    if row is None:raise LookupError("Комментарий не найден")
    action=data.get("decision")
    expected=_positive(data.get("version"))
    target={"approve":"approved","reject":"rejected","revoke":"withdrawn"}.get(action)
    if not target:raise ValueError("Неизвестное решение")
    if row.status==target and row.version==expected+1:return row
    if row.version!=expected:raise ReviewConflict("Комментарий уже изменён")
    if action=="approve":
        if row.status!="pending" or actor.id==owner or author is None or not author.has_access:
            raise PermissionError("Нельзя одобрить этот комментарий")
        if _binding(article)!=row.binding or data.get("binding")!=row.binding:
            raise ReviewConflict("Публикация изменилась; одобрение недопустимо")
        if db.scalar(select(func.count()).select_from(ArticleComment).where(ArticleComment.article_id==article.id,
                ArticleComment.binding==row.binding,ArticleComment.status=="approved"))>=MAX_PUBLIC:
            raise ValueError("Лимит одобренных комментариев для редакции")
    elif action=="reject":
        if row.status!="pending":raise ReviewConflict("Комментарий уже рассмотрен")
    elif row.status!="approved":raise ReviewConflict("Комментарий не опубликован")
    row.status=target;row.version+=1;row.reviewed_by=actor.id;row.reviewed_at=datetime.utcnow()
    _audit(db,actor,row,action);db.flush()
    return row


def own_comments(db,owner):
    rows=db.scalars(select(ArticleComment).where(ArticleComment.owner_id==owner).order_by(ArticleComment.id.desc()).limit(50)).all()
    return [{"id":r.id,"version":r.version,"display_name":r.display_name,"body":r.body,"status":r.status,"label":STATUSES[r.status]} for r in rows]


def public_comments(db,article):
    if not comments_enabled():return []
    binding=_binding(article)
    if not binding or comment_binding(db,article.id)!=binding:return []
    rows=db.execute(select(ArticleComment.display_name,ArticleComment.body,ArticleComment.reviewed_at)
        .join(User,User.id==ArticleComment.owner_id).join(Article,Article.id==ArticleComment.article_id)
        .where(Article.status=="published",Article.updated_at==article.updated_at,Article.title==article.title,
               Article.content==article.content,Article.slug==article.slug,Article.category_id==article.category_id,
               ArticleComment.article_id==article.id,ArticleComment.binding==binding,
               ArticleComment.status=="approved",User.is_blocked.is_(False),
               User.must_change_password.is_(False),User.role.in_(USER_ROLES))
        .order_by(ArticleComment.id).limit(MAX_PUBLIC)).all()
    return [{"display_name":r.display_name,"body":r.body,"reviewed_at":r.reviewed_at} for r in rows]
