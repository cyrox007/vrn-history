"""Единое представление исторических значений без изменения исходных данных."""
from sqlalchemy import select
from sqlalchemy.orm import joinedload
from components.models import HistoricalEntity,HistoricalEvent,HistoricalRelation
from services.historical_access import HistoricalAccess

_MONTHS=("январь","февраль","март","апрель","май","июнь","июль","август","сентябрь","октябрь","ноябрь","декабрь")
_GENITIVE=("января","февраля","марта","апреля","мая","июня","июля","августа","сентября","октября","ноября","декабря")


_RELATIONS={"served_at":"служил в","associated_with":"связан с","relative":"родственник",
            "dedicated_to":"посвящён","located_in":"находится в","mentioned_with":"упоминается вместе",
            "parent_of":"родитель", "father_of":"отец", "mother_of":"мать",
            "spouse_of":"супруг(а)", "sibling_of":"брат/сестра", "godparent_of":"восприемник"}


def relation_label(relation):
    kind=_RELATIONS.get(relation.relation_type,"историческая связь")
    return f"{relation.source_entity.canonical_name} — {kind} — {relation.target_entity.canonical_name}"


def format_date(value):
    def part(prefix,genitive=False):
        y,m,d=(value.get(prefix+"_"+key) for key in ("year","month","day"))
        if y is None:return ""
        if m is None:return f"{y} года" if genitive else f"{y} год"
        if d is None:return f"{_MONTHS[m-1].capitalize()} {y} года" if not genitive else f"{_GENITIVE[m-1]} {y} года"
        return f"{d} {_GENITIVE[m-1]} {y} года"
    qualifier=value.get("date_qualifier")
    if qualifier=="unknown":result="Дата неизвестна"
    elif qualifier=="between":
        if value.get("start_month") is None and value.get("end_month") is None:
            result=f"Между {value.get('start_year')} и {value.get('end_year')} годами"
        else:result=f"Между {part('start',True)} и {part('end',True)}"
    elif qualifier in {"circa","before","after"}:
        result={"circa":"Около","before":"До","after":"После"}[qualifier]+" "+part("start",True)
    else:result=part("start") or "Дата неизвестна"
    original=value.get("date_original")
    style={"julian":"юлианский календарь","gregorian":"григорианский календарь","unknown":"календарный стиль неизвестен"}.get(value.get("calendar_style"))
    annotations=[x for x in (("Исходная запись: "+original) if original else None,style) if x]
    return result+(" ("+"; ".join(annotations)+")" if annotations else "")


def format_value(value, reference_label=None):
    """Формат значения один для редактора и публичной проекции."""
    kind=value.get("value_kind")
    if kind=="date":
        return format_date(value)
    if kind in {"entity","event","relation"}:
        return reference_label or "Связанный объект недоступен"
    return value.get("value_text") or "Значение не указано"


def labels_for_values(db,values,actor):
    """Текущие названия только доступных объектов, одним запросом на вид."""
    access=HistoricalAccess(db,actor,[v for v in values if v.get('value_kind') in {'entity','event','relation'}])
    names={}
    for key,model,column,kind in (("value_entity_id",HistoricalEntity,HistoricalEntity.canonical_name,"entity"),
                                  ("event_id",HistoricalEvent,HistoricalEvent.title,"event")):
        ids={v[key] for v in values if v.get(key) and access.allows(kind,v[key])}
        if ids:names[key]=dict(db.execute(select(model.id,column).where(model.id.in_(ids))).all())
    ids={v["relation_id"] for v in values if v.get("relation_id") and access.allows("relation",v["relation_id"])}
    if ids:
        rows=db.scalars(select(HistoricalRelation).where(HistoricalRelation.id.in_(ids)).options(
            joinedload(HistoricalRelation.source_entity),joinedload(HistoricalRelation.target_entity)))
        names["relation_id"]={r.id:relation_label(r) for r in rows}
    keys={"entity":"value_entity_id","event":"event_id","relation":"relation_id"}
    for v in values:
        kind=v.get("value_kind")
        key=keys.get(kind)
        v["value_label"]=format_value(v,names.get(key,{}).get(v.get(key)) if key else None)
