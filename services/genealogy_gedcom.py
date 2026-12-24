"""Экспорт ограниченного публичного дерева в FamilySearch GEDCOM 7.0 (UTF-8)."""
from collections import defaultdict
import unicodedata

from components.models.historical_relation import GENEALOGY_PARENT_TYPES


def _text(value):
    # Не превращать перевод строки, CR или управляющий символ источника в
    # отдельную GEDCOM-команду. В GEDCOM 7 экранируется только начальный @.
    value = " ".join("".join(
        " " if unicodedata.category(char) in {"Cc", "Cs"} or char in "\ufffe\uffff" else char
        for char in str(value or "")).split())
    return "@" + value if value.startswith("@") else value


def render_gedcom(graph):
    people = graph.export_people()
    ids = {person.id for person in people}
    edges = [edge for edge in graph.edges if edge.confirmed and edge.source in ids and edge.target in ids]
    families = []
    associations = defaultdict(list)
    membership = defaultdict(list)
    sources = {}

    def evidence_lines(edge_sources, level):
        result = []
        for proof in dict.fromkeys(edge_sources):
            if proof.character != "Подтверждает":
                continue
            key = (proof.source_id, proof.reference, proof.url, proof.archive_code)
            source_id = sources.setdefault(key, len(sources) + 1)
            result.append(f"{level} SOUR @S{source_id}@")
        return result

    # Одна самостоятельная семья на подтверждённую пару родитель/ребёнок;
    # совпадение ребёнка не доказывает брака/супружества двух родителей.
    parent_pairs = defaultdict(list)
    for edge in edges:
        if edge.kind in GENEALOGY_PARENT_TYPES:
            parent_pairs[edge.source, edge.target].append(edge)
        elif edge.kind == "spouse_of":
            families.append((edge.source, edge.target, None, "spouse_of", edge.sources))
        elif edge.kind == "godparent_of":
            associations[edge.target].append((edge.source, "GODP", None, edge.sources))
        elif edge.kind == "sibling_of":
            associations[edge.source].append((edge.target, "OTHER", "Брат/сестра", edge.sources))
            associations[edge.target].append((edge.source, "OTHER", "Брат/сестра", edge.sources))
    for (parent, child), claims in sorted(parent_pairs.items()):
        role = next((edge.kind for edge in claims if edge.kind != "parent_of"), "parent_of")
        proofs = tuple(proof for claim in claims for proof in claim.sources)
        families.append((parent, None, child, role, proofs))

    family_lines = []
    for fid, (parent, partner, child, kind, proofs) in enumerate(families, 1):
        family_lines.append(f"0 @F{fid}@ FAM")
        label = "WIFE" if kind == "mother_of" else "HUSB"
        family_lines.append(f"1 {label} @I{parent}@")
        membership[parent].append(("FAMS", fid))
        if partner is not None:
            family_lines.extend([f"1 WIFE @I{partner}@", "1 MARR Y",
                                 "1 NOTE Порядок HUSB/WIFE не означает пол или гендер."])
            membership[partner].append(("FAMS", fid))
        if child is not None:
            family_lines.append(f"1 CHIL @I{child}@")
            membership[child].append(("FAMC", fid))
            if kind == "parent_of":
                family_lines.append("1 NOTE Тип родителя не уточнён; HUSB — только позиция записи.")
        family_lines.extend(evidence_lines(proofs, 1))

    lines = ["0 HEAD", "1 GEDC", "2 VERS 7.0", "1 SOUR VRN-HISTORY",
             "2 NAME Церковная генеалогия",
             "1 NOTE Ограниченная публикация: только доступные подтверждённые связи; не полная родословная."]
    if graph.incomplete:
        lines.append("2 CONT Достигнут предел проверки или размера выборки.")
    for person in people:
        lines.append(f"0 @I{person.id}@ INDI")
        # Имя цельное: разбор на фамилию/имя по пробелам недостоверен.
        lines.append(f"1 NAME {_text(person.name).replace('/', '／')}")
        for tag, fid in membership[person.id]:
            lines.append(f"1 {tag} @F{fid}@")
        for other, role, phrase, proofs in associations[person.id]:
            lines.extend([f"1 ASSO @I{other}@", f"2 ROLE {role}"])
            if phrase:
                lines.append(f"3 PHRASE {phrase}")
            lines.extend(evidence_lines(proofs, 2))
    lines.extend(family_lines)
    for (source_id, reference, url, code), sid in sources.items():
        lines.extend([f"0 @S{sid}@ SOUR", f"1 TITL {_text(reference)}"])
        if url:
            lines.append(f"1 NOTE {_text(url)}")
        if code:
            lines.append(f"1 NOTE {_text(code)}")
    lines.append("0 TRLR")
    return ("\r\n".join(lines) + "\r\n").encode("utf-8-sig")
