"""A07: editor-confirmed lexical annotations over existing research publications."""
from collections import Counter, defaultdict
from datetime import datetime
import re
from bs4 import BeautifulSoup, NavigableString
from sqlalchemy import select, func
from sqlalchemy.orm import load_only
from components.models import Article, ArticleCitation, ResearchSource, DictionaryEntry, DictionaryLink, User
from components.models.dictionary import KINDS
from services.admin_audit import stage_activity
from services.historical_access import locked_rows, managed_article
from services.research_review import ReviewConflict, _article_lock
from services.research_locator import digest, normalized, block_locations, text_blocks
from utils.html_sanitizer import sanitize_rich_html

PAGE_SIZE = 24
MAX_LINKS = 60
MAX_ARTICLE = 500_000
MAX_OCCURRENCES = 100
FORBIDDEN = {'a', 'sup', 'sub', 'code', 'pre', 'script', 'style', 'textarea', 'button'}


def _text(value, limit):
    value = normalized(value) if isinstance(value,str) else ''
    if not value or len(value)>limit or any(ord(c)<32 for c in value):
        raise ValueError(f'Заполните поле (до {limit} символов).')
    return value


def _actor(db, actor_id, admin=False):
    locked_rows(db,select(User.id).where(User.id==actor_id))
    actor=db.get(User,actor_id,populate_existing=True)
    if not actor or not actor.has_access or (admin and not actor.is_admin):
        raise PermissionError('Недостаточно полномочий.')
    return actor


def _audit(db, actor, action, row, article_id=None):
    stage_activity(db_session=db,user_id=actor.id,username=actor.username,
        action='dictionary.'+action,entity_type='article' if article_id else 'dictionary_entry',
        entity_id=article_id or row.id,description='Редакторское решение словаря',
        changes={'id':row.id,'version':row.version,'active':bool(row.active)})


def _source_query():
    return select(ArticleCitation,Article,ResearchSource).join(Article,Article.id==ArticleCitation.article_id).join(ResearchSource,ResearchSource.id==ArticleCitation.source_id).where(Article.status=='published')


def citation_choices(db,q='',after=0):
    q=(q or '').strip()[:100]
    query=_source_query().where(ArticleCitation.id>max(0,after))
    if q:
        query=query.where(Article.title.icontains(q,autoescape=True))
    rows=db.execute(query.options(load_only(Article.id,Article.title,Article.status)).order_by(ArticleCitation.id).limit(PAGE_SIZE+1)).all()
    return rows[:PAGE_SIZE], rows[PAGE_SIZE-1][0].id if len(rows)>PAGE_SIZE else None


def citation_token(citation,article,source):
    # The administrator confirms the evidence shown in the form, not a later edit.
    return digest([citation.id,article.id,citation.citation_key,citation.pages,citation.quote,citation.note,
                   source.id,source.fingerprint,source.title])


def _locked_source(db,citation_id):
    initial=db.get(ArticleCitation,citation_id,populate_existing=True)
    if initial is None:
        raise ReviewConflict('Выберите действующую ссылку опубликованной статьи.')
    article_id,source_id=initial.article_id,initial.source_id
    locked_rows(db,select(Article.id).where(Article.id==article_id))
    locked_rows(db,select(ArticleCitation.id).where(ArticleCitation.id==citation_id))
    locked_rows(db,select(ResearchSource.id).where(ResearchSource.id==source_id))
    row=db.execute(_source_query().where(ArticleCitation.id==citation_id).execution_options(populate_existing=True)).one_or_none()
    if row is None or row[0].article_id!=article_id or row[0].source_id!=source_id:
        raise ReviewConflict('Ссылка изменилась или статья больше не опубликована.')
    return row


def _public_query():
    return (select(DictionaryEntry, ArticleCitation, Article, ResearchSource)
        .join(ArticleCitation, ArticleCitation.id==DictionaryEntry.citation_id)
        .join(Article, Article.id==ArticleCitation.article_id)
        .join(ResearchSource, ResearchSource.id==ArticleCitation.source_id)
        .where(DictionaryEntry.active.is_(True), Article.status=='published',
            DictionaryEntry.source_article_id==Article.id, DictionaryEntry.source_id==ResearchSource.id,
            DictionaryEntry.source_fingerprint==ResearchSource.fingerprint,
            DictionaryEntry.citation_key==ArticleCitation.citation_key,
            DictionaryEntry.source_pages.is_not_distinct_from(ArticleCitation.pages)))


def _filters(query,q,kind):
    if q:query=query.where(DictionaryEntry.term.icontains(str(q)[:100],autoescape=True))
    if kind in KINDS:query=query.where(DictionaryEntry.kind==kind)
    return query


def public_page(db,q='',kind='',page=1):
    query=_filters(_public_query(),q,kind)
    total=db.scalar(select(func.count()).select_from(query.subquery()))
    return db.execute(query.options(load_only(Article.id,Article.title,Article.slug,Article.category_id,Article.status)).order_by(func.lower(DictionaryEntry.term),DictionaryEntry.id).offset((page-1)*PAGE_SIZE).limit(PAGE_SIZE)).all(), (total+PAGE_SIZE-1)//PAGE_SIZE


def public_entry(db,entry_id):
    return db.execute(_public_query().where(DictionaryEntry.id==entry_id).execution_options(populate_existing=True)).one_or_none()


def admin_page(db,q='',kind='',page=1):
    query=_filters(select(DictionaryEntry),q,kind)
    total=db.scalar(select(func.count()).select_from(query.subquery()))
    rows=db.scalars(query.order_by(func.lower(DictionaryEntry.term),DictionaryEntry.id).offset((page-1)*PAGE_SIZE).limit(PAGE_SIZE)).all()
    live=set(db.scalars(_public_query().with_only_columns(DictionaryEntry.id).where(DictionaryEntry.id.in_([r.id for r in rows])))) if rows else set()
    return rows,live,(total+PAGE_SIZE-1)//PAGE_SIZE


def save_entry(db,actor_id, *, entry_id=None,expected_version=0,term,kind,definition,citation_id,expected_citation_token):
    term,definition=_text(term,160),_text(definition,600)
    if kind not in KINDS or type(citation_id) is not int or citation_id<=0:raise ValueError('Выберите вид и точную ссылку.')
    with db.begin_nested():
        actor=_actor(db,actor_id,admin=True)
        row=db.get(DictionaryEntry,entry_id,with_for_update=True,populate_existing=True) if entry_id else None
        if entry_id and row is None:raise ValueError('Карточка не найдена.')
        citation,article,source=_locked_source(db,citation_id)
        if expected_citation_token!=citation_token(citation,article,source):
            raise ReviewConflict('Научная ссылка изменилась после выбора; обновите карточку.')
        values=dict(term=term,kind=kind,definition=definition,citation_id=citation.id,source_article_id=article.id,
                    source_id=source.id,citation_key=citation.citation_key,source_fingerprint=source.fingerprint,source_pages=citation.pages)
        fingerprint=digest(values)
        if row and row.fingerprint==fingerprint and row.active:return row,False
        if type(expected_version) is not int or expected_version!=(row.version if row else 0):
            raise ReviewConflict('Карточка уже изменена; обновите страницу.')
        duplicate=db.scalar(select(DictionaryEntry).where(DictionaryEntry.fingerprint==fingerprint))
        if duplicate and duplicate.id!=(row.id if row else None):
            if row or not duplicate.active:raise ReviewConflict('Такая карточка уже существует; откройте её.')
            return duplicate,False
        if row is None:
            row=DictionaryEntry(**values,fingerprint=fingerprint,active=True,version=1,reviewed_by=actor.id,reviewed_at=datetime.utcnow())
            db.add(row)
        else:
            for name,value in values.items():setattr(row,name,value)
            row.fingerprint=fingerprint;row.active=True;row.version+=1;row.reviewed_by=actor.id;row.reviewed_at=datetime.utcnow()
        db.flush();_audit(db,actor,'entry.confirm',row)
        return row,True


def withdraw_entry(db,actor_id,entry_id,expected_version):
    with db.begin_nested():
        actor=_actor(db,actor_id,admin=True)
        row=db.get(DictionaryEntry,entry_id,with_for_update=True,populate_existing=True)
        if not row or type(expected_version) is not int or row.version!=expected_version:raise ReviewConflict('Карточка изменилась.')
        if not row.active:return False
        row.active=False;row.version+=1;row.reviewed_by=actor.id;row.reviewed_at=datetime.utcnow()
        _audit(db,actor,'entry.withdraw',row)
        return True


def soup_for_article(content):
    if len(content or '')>MAX_ARTICLE:raise ValueError('Статья слишком велика для безопасного поиска вхождений.')
    return BeautifulSoup(sanitize_rich_html(content,preserve_anchors=True),'html.parser')


def _range(raw, start, end):
    """Map normalized non-whitespace endpoints to original text offsets, without rewriting HTML."""
    pos=0;a=b=None
    for m in re.finditer(r'\S+',raw):
        n=m.end()-m.start()
        if pos<=start<pos+n:a=m.start()+start-pos
        if pos<end<=pos+n:b=m.start()+end-pos;break
        pos+=n+1
    return (a,b) if a is not None and b is not None else None


def _locate(soup,surface):
    # Reuse the established exact context key, including neighbouring repeated blocks.
    # Limit work and reject ambiguous keys even if a different occurrence is legal.
    if len(surface)>160 or normalized(surface)!=surface:return {}
    blocks=text_blocks(soup)
    positions=block_locations(blocks,surface,max_results=MAX_OCCURRENCES)
    if len(positions)>MAX_OCCURRENCES:return {}
    keys=Counter(p['key'] for p in positions)
    result={}
    for loc in positions:
        if keys[loc['key']]!=1 or loc['block_hint']>=len(blocks):continue
        block=blocks[loc['block_hint']]
        nodes=[n for n in block.descendants if type(n) is NavigableString]
        raw=''.join(map(str,nodes))
        text=normalized(raw)
        if text!=normalized(block.get_text('',strip=False)):continue
        start=0
        for _ in range(loc['occurrence_in_block']+1):
            index=text.find(surface,start)
            if index<0:break
            start=index+len(surface)
        if index<0:continue
        # Exact words; inflected forms are separate manually selected surfaces.
        if index>0 and (text[index-1].isalnum() or text[index-1]=='_'):continue
        if start<len(text) and (text[start].isalnum() or text[start]=='_'):continue
        bounds=_range(raw,index,start)
        if not bounds or raw[bounds[0]:bounds[1]]!=surface:continue
        left,right=bounds;offset=0
        for node in nodes:
            next_offset=offset+len(node)
            if offset<=left<right<=next_offset:
                if not any(parent.name in FORBIDDEN or parent.get('hidden') is not None or parent.get('aria-hidden')=='true' for parent in node.parents):
                    result[loc['key']]=(node,left-offset,right-offset,loc)
                break
            offset=next_offset
    return result


def occurrence_choices(db,actor,article_id,surface):
    article=managed_article(db,actor,article_id,include_deleted=False)
    if article is None:raise PermissionError('Нет доступа к статье.')
    surface=_text(surface,160)
    matches=_locate(soup_for_article(article.content),surface)
    versions={r.locator_key:r.version for r in db.scalars(select(DictionaryLink).where(DictionaryLink.article_id==article_id,DictionaryLink.surface==surface))}
    return [{**loc,'link_version':versions.get(key,0)} for key,(_,_,_,loc) in matches.items()]


def article_links(db,actor,article_id):
    article=managed_article(db,actor,article_id,include_deleted=False)
    if article is None:raise PermissionError('Нет доступа к статье.')
    rows=db.execute(select(DictionaryLink,DictionaryEntry).join(DictionaryEntry,DictionaryEntry.id==DictionaryLink.entry_id)
        .where(DictionaryLink.article_id==article_id).order_by(DictionaryLink.id).limit(MAX_LINKS)).all()
    live=set(db.scalars(_public_query().with_only_columns(DictionaryEntry.id).where(DictionaryEntry.id.in_([e.id for _,e in rows])))) if rows else set()
    soup=soup_for_article(article.content) if rows and len(article.content or '')<=MAX_ARTICLE else None
    cache={surface:_locate(soup,surface) for surface in {r.surface for r,_ in rows}} if soup else {}
    return [(r,e,bool(r.active and e.id in live and r.entry_version==e.version and r.locator_key in cache.get(r.surface,{}))) for r,e in rows]


def confirm_link(db,actor_id,article_id,*,entry_id,entry_version,surface,locator_key,expected_version):
    surface=_text(surface,160)
    if not isinstance(locator_key,str) or not re.fullmatch('[a-f0-9]{64}',locator_key):raise ValueError('Выберите точное вхождение.')
    with db.begin_nested():
        article,actor=_article_lock(db,article_id,actor_id)
        actor=_actor(db,actor_id)
        if managed_article(db,actor,article_id,include_deleted=False) is None:raise PermissionError('Нет доступа к статье.')
        locked_rows(db,select(DictionaryEntry.id).where(DictionaryEntry.id==entry_id))
        selected=public_entry(db,entry_id)
        if not selected or type(entry_version) is not int or selected[0].version!=entry_version:
            raise ReviewConflict('Карточка словаря изменилась или отозвана.')
        entry=selected[0];_locked_source(db,entry.citation_id)
        if public_entry(db,entry_id) is None:raise ReviewConflict('Источник карточки изменился.')
        soup=soup_for_article(article.content)
        placement=_locate(soup,surface).get(locator_key)
        if not placement:raise ReviewConflict('Вхождение изменилось, неоднозначно или входит в существующую ссылку.')
        links=db.scalars(select(DictionaryLink).where(DictionaryLink.article_id==article_id).with_for_update()).all()
        current=next((r for r in links if r.surface==surface and r.locator_key==locator_key),None)
        if current and current.active and current.entry_id==entry_id and current.entry_version==entry_version:return current,False
        if type(expected_version) is not int or expected_version!=(current.version if current else 0):
            raise ReviewConflict('Привязка уже изменена.')
        if current is None and len(links)>=MAX_LINKS:raise ValueError('Достигнут предел привязок статьи (60).')
        node,a,b,_=placement
        for r in links:
            if r is current or not r.active:continue
            previous=_locate(soup,r.surface).get(r.locator_key)
            if previous and previous[0] is node and previous[1]<b and a<previous[2]:
                raise ReviewConflict('Вхождение пересекает другую подтверждённую привязку.')
        if current is None:
            current=DictionaryLink(article_id=article_id,surface=surface,locator_key=locator_key,entry_id=entry_id,entry_version=entry_version,
                                   active=True,version=1,reviewed_by=actor.id,reviewed_at=datetime.utcnow());db.add(current)
        else:
            current.entry_id=entry_id;current.entry_version=entry_version;current.active=True;current.version+=1
            current.reviewed_by=actor.id;current.reviewed_at=datetime.utcnow()
        db.flush();_audit(db,actor,'link.confirm',current,article_id)
        return current,True


def withdraw_link(db,actor_id,article_id,link_id,expected_version):
    with db.begin_nested():
        article,actor=_article_lock(db,article_id,actor_id);actor=_actor(db,actor_id)
        if managed_article(db,actor,article_id,include_deleted=False) is None:raise PermissionError('Нет доступа к статье.')
        row=db.scalar(select(DictionaryLink).where(DictionaryLink.id==link_id,DictionaryLink.article_id==article_id).with_for_update())
        if row is None or type(expected_version) is not int or row.version!=expected_version:raise ReviewConflict('Привязка изменилась.')
        if not row.active:return False
        row.active=False;row.version+=1;row.reviewed_by=actor.id;row.reviewed_at=datetime.utcnow()
        _audit(db,actor,'link.withdraw',row,article_id)
        return True


def decorate_article(db,article,soup,href):
    # No links => previous exact output and no transformations.
    rows=db.execute(_public_query().join(DictionaryLink, DictionaryLink.entry_id==DictionaryEntry.id).with_only_columns(DictionaryLink,DictionaryEntry)
        .where(DictionaryLink.article_id==article.id,DictionaryLink.active.is_(True),DictionaryLink.entry_version==DictionaryEntry.version)
        .order_by(DictionaryLink.id).limit(MAX_LINKS+1)).all()
    if not rows or len(rows)>MAX_LINKS or len(article.content or '')>MAX_ARTICLE:return []
    matches={surface:_locate(soup,surface) for surface in {r.surface for r,_ in rows}}
    groups=defaultdict(list)
    for row,entry in rows:
        found=matches[row.surface].get(row.locator_key)
        if found:groups[id(found[0])].append((found,row,entry))
    tips=[]
    for group in groups.values():
        group.sort(key=lambda item:item[0][1])
        # Do not publish an ambiguous/overlapping annotation even with inconsistent stored data.
        if any(group[i][0][2]>group[i+1][0][1] for i in range(len(group)-1)):continue
        node=group[0][0][0];raw=str(node);parts=[];offset=0
        for (_,a,b,_),row,entry in group:
            parts.append(NavigableString(raw[offset:a]))
            desc=f'dictionary-desc-{row.id}'
            link=soup.new_tag('a',attrs={'class':'article-dictionary-link','href':href(entry.id),'aria-describedby':desc})
            link.string=raw[a:b];parts.append(link);offset=b
            text=entry.definition if len(entry.definition)<=280 else entry.definition[:280].rsplit(' ',1)[0]+'… Полное определение — по ссылке.'
            tips.append({'id':desc,'text':text})
        parts.append(NavigableString(raw[offset:]))
        node.replace_with(*parts)
    return tips
