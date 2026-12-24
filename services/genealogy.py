"""Ограниченная публичная проекция родственных связей, без нового хранилища."""
from collections import defaultdict, deque
from dataclasses import dataclass, replace

from sqlalchemy import or_, select
from sqlalchemy.orm import joinedload

from components.models import Article, HistoricalAssertion, HistoricalAssertionGroup, HistoricalEntity, HistoricalRelation
from components.models.historical_relation import GENEALOGY_TYPES, GENEALOGY_PARENT_TYPES
from services.historical_entities import public_entity_has_profile
from services.historical_relations import public_relation_visibility, relation_label
from services.public_historical_assertions import PublicEvidence, public_relation_claims

DEFAULT_DEPTH = 3
MAX_DEPTH = 5
MAX_NODES = 100
MAX_EDGES = 160
MAX_CANDIDATES = 240
MAX_SEARCH = 30
STATUS_LABELS = {
    "confirmed": "Подтверждено", "tentative": "Предположительно",
    "disputed": "Спорная версия", "refuted": "Опровергнуто",
    "conflict": "Противоречие", "limited": "Проверка неполна",
}


@dataclass(frozen=True)
class Person:
    id: int
    name: str
    slug: str


@dataclass(frozen=True)
class Edge:
    id: int
    source: int
    target: int
    kind: str
    status: str
    sources: tuple[PublicEvidence, ...]
    reason: str | None = None

    @property
    def confirmed(self):
        return self.status == "confirmed"

    def other(self, person_id):
        return self.target if self.source == person_id else self.source

    def label_from(self, person_id):
        return relation_label(self.kind, "outgoing" if self.source == person_id else "incoming")


@dataclass(frozen=True)
class Genealogy:
    root: Person
    people: dict[int, Person]
    edges: tuple[Edge, ...]
    depth: int
    incomplete: bool

    def _confirmed(self):
        return tuple(edge for edge in self.edges if edge.confirmed)

    def generations(self, *, ancestors):
        """Отдельный ориентированный обход только родительских связей."""
        adjacent = defaultdict(list)
        for edge in self._confirmed():
            if edge.kind in GENEALOGY_PARENT_TYPES:
                start, end = (edge.target, edge.source) if ancestors else (edge.source, edge.target)
                adjacent[start].append(end)
        seen = {self.root.id}
        frontier = {self.root.id}
        result = []
        for _ in range(self.depth):
            nxt = {end for start in frontier for end in adjacent[start]} - seen
            if not nxt:
                break
            result.append(tuple(self.people[i] for i in sorted(nxt, key=lambda i: (self.people[i].name, i))))
            seen.update(nxt)
            frontier = nxt
        return tuple(result)

    def tree_layout(self):
        """Компактная детерминированная схема поколений и реальных рёбер.
        Поколение и подписи остаются также в обычном HTML для чтения/печати.
        """
        from textwrap import wrap
        ancestors = self.generations(ancestors=True)
        descendants = self.generations(ancestors=False)
        layers = tuple(reversed(ancestors)) + ((self.root,),) + descendants
        height = max(len(layer) for layer in layers) * 92 + 42
        width = len(layers) * 244 + 24
        nodes = {}
        for column, layer in enumerate(layers):
            for row, person in enumerate(layer):
                lines = wrap(person.name or "Имя не указано", width=23)
                if len(lines) > 3:
                    lines = lines[:3]
                    lines[-1] = lines[-1].rstrip() + "…"
                nodes[person.id] = dict(person=person, x=12+244*column,
                    y=20+(height-42-len(layer)*92)//2+92*row,
                    lines=tuple(lines), root=person.id==self.root.id)
        paths = []
        for edge in self._confirmed():
            if edge.kind not in GENEALOGY_PARENT_TYPES or edge.source not in nodes or edge.target not in nodes:
                continue
            start,end=nodes[edge.source],nodes[edge.target]
            sx,sy=start["x"]+192,start["y"]+35
            ex,ey=end["x"],end["y"]+35
            if ex<=sx:
                # Педигри-коллапс может дать прямые и дальние линии в одном
                # поколении. Не создаём дубликат персоны ради картинки.
                sx,ex=start["x"]+96,end["x"]+96
                sy,ey=start["y"]+70,end["y"]
                path=f"M {sx} {sy} Q {sx+28} {sy+15} {ex} {ey}"
            else:
                mid=(sx+ex)//2
                path=f"M {sx} {sy} C {mid} {sy} {mid} {ey} {ex} {ey}"
            paths.append(dict(d=path,label=f"{start['person'].name} — {edge.label_from(edge.source)}: {end['person'].name}"))
        return dict(width=width,height=height,nodes=tuple(nodes.values()),paths=tuple(paths))

    def path(self, target_id):
        """Кратчайшая подтверждённая цепочка, не вычисление степени крови."""
        if target_id not in self.people:
            return None
        adjacent = defaultdict(list)
        for edge in self._confirmed():
            adjacent[edge.source].append(edge)
            adjacent[edge.target].append(edge)
        previous = {self.root.id: None}
        queue = deque([self.root.id])
        while queue:
            node = queue.popleft()
            if node == target_id:
                break
            for edge in adjacent[node]:
                other = edge.other(node)
                if other not in previous:
                    previous[other] = (node, edge)
                    queue.append(other)
        if target_id not in previous:
            return None
        path = []
        while previous[target_id] is not None:
            start, edge = previous[target_id]
            path.append((self.people[start], edge.label_from(start), self.people[target_id]))
            target_id = start
        return tuple(reversed(path))

    def export_people(self):
        """Не экспортируем персону, связанную только неопределённым вариантом."""
        adjacent = defaultdict(list)
        for edge in self._confirmed():
            adjacent[edge.source].append(edge.target)
            adjacent[edge.target].append(edge.source)
        visited = _reachable(adjacent, self.root.id)
        return tuple(self.people[i] for i in sorted(visited))


def _reachable(adjacency, start):
    seen = {start}
    queue = deque([start])
    while queue:
        for node in adjacency[queue.popleft()]:
            if node not in seen:
                seen.add(node)
                queue.append(node)
    return seen


def public_person(db, slug):
    row = db.execute(select(HistoricalEntity.id, HistoricalEntity.canonical_name, HistoricalEntity.slug)
        .where(HistoricalEntity.slug == slug, HistoricalEntity.kind == "person",
               public_entity_has_profile(HistoricalEntity.id))).one_or_none()
    return Person(*row) if row else None


def search_people(db, query):
    query = query.strip()[:100]
    if not query:
        return ()
    pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    return tuple(Person(*row) for row in db.execute(select(
        HistoricalEntity.id, HistoricalEntity.canonical_name, HistoricalEntity.slug)
        .where(HistoricalEntity.kind == "person", public_entity_has_profile(HistoricalEntity.id),
               HistoricalEntity.canonical_name.ilike(pattern, escape="\\"))
        .order_by(HistoricalEntity.canonical_name, HistoricalEntity.id).limit(MAX_SEARCH)))


def _person(entity):
    return Person(entity.id, entity.canonical_name, entity.slug)


def _status(claims):
    statuses = {status for status, _ in claims}
    if "confirmed" in statuses and statuses.intersection(("refuted", "disputed")):
        return "conflict"
    if "refuted" in statuses and "tentative" in statuses:
        return "disputed"
    for status in ("confirmed", "disputed", "tentative", "refuted"):
        if status in statuses:
            return status
    return None


def _batch(db, frontier, seen, *, parent_targets=False):
    """Ограничить даже выборку исторических кандидатов и научных доказательств."""
    scope = (HistoricalRelation.target_entity_id.in_(frontier) &
             HistoricalRelation.relation_type.in_(("father_of","mother_of"))) if parent_targets else or_(
                 HistoricalRelation.source_entity_id.in_(frontier), HistoricalRelation.target_entity_id.in_(frontier))
    rows = db.scalars(select(HistoricalRelation).where(
        scope,
        HistoricalRelation.id.not_in(seen),
        HistoricalRelation.source_entity_id != HistoricalRelation.target_entity_id,
        HistoricalRelation.relation_type.in_(GENEALOGY_TYPES),
        HistoricalRelation.source_entity.has(HistoricalEntity.kind == "person"),
        HistoricalRelation.target_entity.has(HistoricalEntity.kind == "person"),
        public_relation_visibility(),
        select(HistoricalAssertion.id).join(HistoricalAssertionGroup).where(
            HistoricalAssertion.relation_id == HistoricalRelation.id,
            or_(HistoricalAssertionGroup.entity_id==HistoricalRelation.source_entity_id,
                HistoricalAssertionGroup.entity_id==HistoricalRelation.target_entity_id),
            HistoricalAssertion.value_kind == "relation",
            HistoricalAssertion.is_public.is_(True),
            HistoricalAssertion.status.in_(("confirmed", "tentative", "disputed", "refuted")),
            HistoricalAssertionGroup.assertion_type.in_(("kinship", "marriage", "family")),
            HistoricalAssertion.origin_article.has(Article.status == "published"),
        ).correlate(HistoricalRelation).exists(),
    ).options(joinedload(HistoricalRelation.source_entity), joinedload(HistoricalRelation.target_entity))
        .order_by(HistoricalRelation.id).limit(MAX_CANDIDATES+1)
        .execution_options(populate_existing=True)).all()
    limited = len(rows) > MAX_CANDIDATES
    rows = rows[:MAX_CANDIDATES]
    claims, claims_limited = public_relation_claims(db, [r.id for r in rows])
    result = []
    for row in rows:
        values = claims.get(row.id, [])
        status = _status(values)
        if status is None:
            continue
        # Подтверждённое ребро содержит только доказательства подтверждённых
        # утверждений. Противоречивое/неопределённое — все публичные варианты.
        sources = tuple(dict.fromkeys(item for claim_status, proofs in values
            if status != "confirmed" or claim_status == "confirmed" for item in proofs))
        result.append((Edge(row.id, row.source_entity_id, row.target_entity_id,
                            row.relation_type, status, sources),
                       _person(row.source_entity), _person(row.target_entity)))
    return result, {r.id for r in rows}, limited or claims_limited


def _mark_conflicts(edges, competing=(), limited=False):
    """Сохранить свидетельства, но не выводить ложную родословную из циклов
    и конкурирующих утверждений об одном отце/матери."""
    adjacency = defaultdict(list)
    parents = defaultdict(set)
    parent_kinds = defaultdict(set)
    for edge in (*edges, *competing):
        if edge.confirmed and edge.kind in {"father_of", "mother_of"}:
            parents[edge.target, edge.kind].add(edge.source)
            parent_kinds[edge.source,edge.target].add(edge.kind)
    for edge in edges:
        if edge.confirmed and edge.kind in GENEALOGY_PARENT_TYPES:
            adjacency[edge.source].append(edge.target)
    result = []
    reach = {}
    for edge in edges:
        if edge.confirmed and edge.kind in GENEALOGY_PARENT_TYPES:
            if edge.target not in reach:
                reach[edge.target] = _reachable(adjacency, edge.target)
            if edge.source in reach[edge.target]:
                edge = replace(edge, status="conflict", reason="Цикл родительских связей")
            elif len(parents[edge.target, edge.kind]) > 1 or len(parent_kinds[edge.source,edge.target]) > 1:
                edge = replace(edge, status="conflict", reason="Несколько вариантов одного родителя")
            elif limited and edge.kind in {"father_of","mother_of"}:
                edge = replace(edge, status="limited", reason="Проверка других родительских свидетельств превышает предел")
        result.append(edge)
    return tuple(result)


def public_genealogy(db, root, depth=DEFAULT_DEPTH):
    if type(depth) is not int or not 1 <= depth <= MAX_DEPTH:
        raise ValueError("Глубина вне допустимого диапазона")
    people = {root.id: root}
    edges = []
    seen = set()
    expanded = set()
    frontier = {root.id}
    incomplete = False
    for level in range(depth):
        if not frontier:
            break
        batch, inspected, limited = _batch(db, frontier, seen)
        incomplete |= limited
        seen.update(inspected)
        expanded.update(frontier)
        next_frontier = set()
        # При ограничении сначала сохранять доказанные рёбра, а не вытеснять
        # их предполагаемыми вариантами. Порядок внутри статуса стабилен.
        for edge, source, target in sorted(batch, key=lambda item: (not item[0].confirmed, item[0].id)):
            missing = {source.id, target.id} - people.keys()
            if len(people) + len(missing) > MAX_NODES or len(edges) >= MAX_EDGES:
                incomplete = True
                continue
            people[source.id] = source
            people[target.id] = target
            edges.append(edge)
            if edge.confirmed:
                next_frontier.update({source.id, target.id} - expanded)
        frontier = next_frontier
    # Последнее поколение намеренно не расширяется. Не выдаём результат за
    # полную родословную; явный индикатор глубины есть всегда.
    # Перед ответом повторно проверяем текущий допуск всех вошедших рёбер.
    # Если источник/публикация были отозваны во время соседних запросов,
    # не продолжаем обход по ранее прочитанному разрешению.
    claims, claims_limited = public_relation_claims(db, [edge.id for edge in edges])
    incomplete |= claims_limited
    fresh = []
    for edge in edges:
        values = claims.get(edge.id, [])
        status = _status(values)
        if status is not None:
            sources = tuple(dict.fromkeys(item for claim_status, proofs in values
                if status != "confirmed" or claim_status == "confirmed" for item in proofs))
            fresh.append(replace(edge, status=status, sources=sources))
    edges = fresh
    # Проверим альтернативного отца/мать даже у граничного ребёнка, не
    # раскрывая внешние вершины и не расширяя глубину отображения.
    child_ids = {edge.target for edge in edges if edge.confirmed and edge.kind in {"father_of","mother_of"}}
    competing, _, competing_limited = _batch(db, child_ids, set(), parent_targets=True) if child_ids else ([],set(),False)
    incomplete |= competing_limited
    edges = _mark_conflicts(edges, tuple(edge for edge,_,_ in competing), competing_limited)
    # Не оставлять в карточке дальние ветви, достигнутые только через
    # впоследствии обнаруженный конфликт. Одна неопределённая связь возле
    # подтверждённой области допустима; она не служит мостом.
    adjacency = defaultdict(list)
    for edge in edges:
        if edge.confirmed:
            adjacency[edge.source].append(edge.target)
            adjacency[edge.target].append(edge.source)
    reachable = _reachable(adjacency, root.id)
    edges = tuple(edge for edge in edges if edge.source in reachable or edge.target in reachable)
    visible = reachable | {node for edge in edges for node in (edge.source, edge.target)}
    return Genealogy(root, {i: p for i,p in people.items() if i in visible},
                     edges, depth, incomplete)
