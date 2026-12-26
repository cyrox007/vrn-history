"""Public canonical identity lookup; article full text stays in Whoosh."""
from dataclasses import dataclass
from functools import lru_cache
import re
from sqlalchemy import func, case

from components.models.article import Article
from components.models.historical_entity import HistoricalEntity
from components.models.research import ArticleProfile
from services.archive_ocr import normalize_transcription
from utils.search import normalize_query

ENTITY_KIND_LABELS = {"person": "Персона", "church": "Храм", "place": "Место"}
MAX_PROFILES = 5000
MAX_VARIANTS = 8000
MAX_QUERY = 120
MAX_TERMS = 8

# Lexical equivalents only, never promote a person to a rank.
RANK_EQUIVALENTS = (("диакон", "дьякон"), ("иерей", "священник"),
                    ("протодиакон", "протодьякон"))
_RANK = {normalize_query(word): normalize_query(group[0])
         for group in RANK_EQUIVALENTS for word in group}


class SearchLimit(ValueError):
    """Refuse an incomplete corpus rather than present a truncated answer."""


@dataclass(frozen=True)
class IdentityMatch:
    entity_id: int
    rank: tuple
    label: str


def normalized_search_terms(value):
    """Normalize historical spelling and morphology without query-only limits."""
    return tuple(normalize_query(normalize_transcription(value or "")).split())


def validate_query(value, *, required=False):
    """Validate the exact text that public lookup executes, before storing it."""
    if not isinstance(value, str) or "\x00" in value:
        raise SearchLimit("Некорректный поисковый запрос.")
    query = value.strip()
    if len(query) > MAX_QUERY:
        raise SearchLimit(f"Сократите запрос до {MAX_QUERY} символов.")
    terms = normalized_search_terms(query)
    if len(terms) > MAX_TERMS:
        raise SearchLimit("Укажите не более восьми слов.")
    if (required or query) and not terms:
        raise SearchLimit("Укажите слова поиска.")
    return query, terms


def _one_edit(a, b):
    """At most one insertion/deletion/substitution/adjacent transposition."""
    if a == b or min(len(a), len(b)) < 5 or abs(len(a)-len(b)) > 1:
        return False
    if len(a) == len(b):
        bad = [i for i,(x,y) in enumerate(zip(a,b)) if x != y]
        return len(bad) == 1 or (len(bad)==2 and bad[1]==bad[0]+1
            and a[bad[0]]==b[bad[1]] and a[bad[1]]==b[bad[0]])
    if len(a)>len(b):
        a,b=b,a
    pos=next((i for i,(x,y) in enumerate(zip(a,b)) if x!=y),len(a))
    return a==b[:pos]+b[pos+1:]


def _raw_terms(value):
    return tuple(re.findall(r"[A-Za-zА-Яа-яЁё0-9-]+",normalize_transcription(value or "")))

def _match(terms, raw_terms, candidate, rank_terms, normalize):
    if not terms:
        return 0
    words=normalize(candidate)
    if not words:
        return None
    rank_words={_RANK.get(t,t) for t in rank_terms}
    fuzzy=0
    raw_words=_raw_terms(candidate)
    for i,term in enumerate(terms):
        if _RANK.get(term,term) in rank_words or any(term in w for w in words):
            continue
        raw_match=len(terms)==len(raw_terms) and any(_one_edit(raw_terms[i],w) for w in raw_words)
        if fuzzy or not (raw_match or any(_one_edit(term,w) for w in words)):
            return None
        fuzzy+=1
    return 3 if fuzzy else (0 if terms==words else 1)


def ranked_public_identities(db, query="", *, kind=None):
    query, terms = validate_query(query)
    raw_terms = _raw_terms(query)
    # Fetch scalar columns only. Limit row count and field lengths at SQL
    # boundary; never load draft passports (including their alias/rank).
    q=(db.query(HistoricalEntity.id,HistoricalEntity.canonical_name,
                case((func.length(ArticleProfile.alternate_names)<=1024,ArticleProfile.alternate_names),else_=None),
                ArticleProfile.secular_name,ArticleProfile.church_rank)
       .join(ArticleProfile,ArticleProfile.entity_id==HistoricalEntity.id)
       .join(Article,Article.id==ArticleProfile.article_id)
       .filter(Article.status=="published",HistoricalEntity.kind.in_(tuple(ENTITY_KIND_LABELS))))
    if kind:
        q=q.filter(HistoricalEntity.kind==kind)
    profiles=q.order_by(HistoricalEntity.id,ArticleProfile.article_id).limit(MAX_PROFILES+1).all()
    if len(profiles)>MAX_PROFILES:
        raise SearchLimit("Слишком много открытых паспортов для полного сравнения. Уточните тип объекта.")
    ranked={}
    normalize=lru_cache(maxsize=MAX_VARIANTS)(normalized_search_terms)
    scanned_variants=0
    for entity_id,name,aliases,secular,church_rank in profiles:
        ranks=normalize(church_rank)
        variants=[(name,"Имя или название")]
        if secular:
            variants.append((secular,"Мирское имя из опубликованного паспорта"))
        variants.extend((a.strip(),"Вариант имени из опубликованного паспорта")
                        for a in re.split(r"[,;\n]+",aliases or "")[:30] if 0<len(a.strip())<=255)
        scanned_variants+=len(variants)
        if scanned_variants>MAX_VARIANTS:
            raise SearchLimit("Слишком много вариантов имён для полного сравнения. Уточните тип объекта.")
        for value,label in variants:
            score=_match(terms,raw_terms,value,ranks,normalize)
            if score is None:
                continue
            # Canonical literal first, then exact normalized, existing aliases,
            # and finally approximate matches. No claims of identity equivalence.
            priority=(score, value!=name, name.casefold()!=query.casefold(),
                      len(name),name.casefold(),entity_id)
            hint=("Возможное совпадение (опечатка)" if score==3 else
                  "Имя / сан из опубликованного паспорта" if ranks and
                  any(_RANK.get(t,t) in {_RANK.get(r,r) for r in ranks} for t in terms) else label)
            old=ranked.get(entity_id)
            if old is None or priority<old.rank:
                ranked[entity_id]=IdentityMatch(entity_id,priority,hint)
    return sorted(ranked.values(),key=lambda m:m.rank if terms else m.rank[-2:])


def search_public_entities(db_session, query: str, limit: int = 3):
    if limit<=0 or not query.strip():
        return []
    try:
        ids=[m.entity_id for m in ranked_public_identities(db_session,query)[:min(50,limit)]]
    except SearchLimit:
        return []
    entities={e.id:e for e in db_session.query(HistoricalEntity).filter(HistoricalEntity.id.in_(ids)).all()}
    return [entities[i] for i in ids if i in entities]
