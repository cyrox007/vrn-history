"""А02.5: предметные церковно-исторические сценарии на существующих моделях."""
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

from sqlalchemy.orm import Session

from components.models import (Article,ArticleCitation,ArticleProfile,AssertionDecision,HistoricalAssertion,
    HistoricalEntity,HistoricalEvent,HistoricalEventParticipant,HistoricalRelation,ResearchSource,ResearchSuggestion,User)
from scripts import backfill_research_suggestions as batch
from services.historical_assertions import create_group,create_assertion,add_evidence,link_alternatives,review_assertion
from services.historical_relations import add_relation_evidence
from services.public_historical_assertions import get_public_article_assertions,get_public_entity_assertions
from services.research_review import resolve_question


def exercise_scientific_scenarios(test,target):
    """Даты, родство, служение, храм, хронология и новое свидетельство."""
    with Session(target) as db:
        admin=User(username="scientific-admin",email="scientific@example.test",hash_password="fixture-disabled",user_data={"role":"admin"})
        db.add(admin);db.flush()
        source_a=ResearchSource(title="Метрическая книга (синтетическая)",source_type="archive",fingerprint="1"*64)
        source_b=ResearchSource(title="Исповедная ведомость (синтетическая)",source_type="archive",fingerprint="2"*64)
        source_c=ResearchSource(title="Клировая ведомость (синтетическая)",source_type="archive",fingerprint="3"*64)
        db.add_all([source_a,source_b,source_c]);db.flush()
        person_body="<p>Дата рождения.</p><p>Отец персоны.</p><p>Назначение.</p><p>Рукоположение.</p><p>Перевод.</p><p>Увольнение за штат.</p>"
        church_body="<p>Строительство.</p><p>Освящение.</p><p>Закрытие.</p><p>Разрушение.</p>"
        def entity(kind,slug,body,profile):
            article=Article(title=slug,slug=slug,status="published",content=body,author=admin)
            db.add(article);db.flush()
            e=HistoricalEntity(kind=kind,canonical_name=slug,slug=slug+"-entity",primary_article_id=article.id)
            db.add(e);db.flush()
            db.add(ArticleProfile(article=article,entity=e,kind=profile));db.flush()
            return article,e
        person,subject=entity("person","a025-science-person",person_body,"person")
        church,temple=entity("church","a025-science-temple",church_body,"temple")
        _,father_a=entity("person","a025-father-a","<p>Персона А.</p>","person")
        _,father_b=entity("person","a025-father-b","<p>Персона Б.</p>","person")
        _,destination=entity("church","a025-other-temple","<p>Другой приход.</p>","temple")
        # Уже подтверждённая отдельная связь по существующим механизмам; конфликт
        # о родстве не создаёт и не изменяет её автоматически.
        old_relation,_=add_relation_evidence(db,source_entity_id=subject.id,target_entity_id=temple.id,
            relation_type="served_at",origin_article_id=person.id,evidence_text="Сверенная связь")
        def event(kind,title,year):
            row=HistoricalEvent(event_type=kind,title=title,date_qualifier="exact",start_year=year,
                origin_article_id=person.id)
            row.participants.append(HistoricalEventParticipant(entity_id=subject.id))
            db.add(row);db.flush()
            return row
        appointment_a=event("appointment","Назначение А",1901)
        appointment_b=event("appointment","Назначение Б",1902)
        ordination_a=event("ordination","Рукоположение А",1899)
        ordination_b=event("ordination","Рукоположение Б",1900)
        scenarios={}
        def alternatives(article,subject,kind,fragment,values):
            group=create_group(db,admin.id,subject.id,kind,fragment)
            ids=[];proofs=[]
            for src,fields in zip((source_a,source_b),values):
                cite=ArticleCitation(article=article,source=src,quote=fragment,pages="27")
                db.add(cite);db.flush()
                row=create_assertion(db,admin.id,group.id,origin_article_id=article.id,**fields)
                proof=add_evidence(db,admin.id,row.id,source_id=src.id,article_citation_id=cite.id,
                    character="supports",quote=fragment)
                ids.append(row.id);proofs.append(proof.id)
            link_alternatives(db,admin.id,*ids,"contradiction",note="Явно сопоставленные версии")
            scenarios[kind]=(group.id,ids,proofs)
        def date(year,qualifier="exact",style="julian",original=None,end=None):
            data={"date_qualifier":qualifier,"start_year":year,"calendar_style":style,"date_original":original}
            if end is not None:data["end_year"]=end
            return {"value_kind":"date","date":data}
        alternatives(person,subject,"birth_date","Дата рождения.",
            [date(1862,original="1862 старого стиля"),date(1863,"circa","gregorian","около 1863 нового стиля")])
        alternatives(person,subject,"kinship","Отец персоны.",
            [{"value_kind":"entity","reference_id":father_a.id,"value_text":"Отец А"},
             {"value_kind":"entity","reference_id":father_b.id,"value_text":"Отец Б"}])
        alternatives(person,subject,"appointment","Назначение.",
            [{"value_kind":"event","reference_id":appointment_a.id,"value_text":"Назначение А"},
             {"value_kind":"event","reference_id":appointment_b.id,"value_text":"Назначение Б"}])
        alternatives(person,subject,"ordination","Рукоположение.",
            [{"value_kind":"event","reference_id":ordination_a.id,"value_text":"Рукоположение А"},
             {"value_kind":"event","reference_id":ordination_b.id,"value_text":"Рукоположение Б"}])
        alternatives(person,subject,"transfer","Перевод.",
            [{"value_kind":"entity","reference_id":temple.id,"value_text":"Первый приход"},
             {"value_kind":"entity","reference_id":destination.id,"value_text":"Другой приход"}])
        alternatives(person,subject,"retirement","Увольнение за штат.",
            [date(1910,original="1910"),date(1911,"between","gregorian","1911–1912",1912)])
        for kind,fragment,year in (("construction","Строительство.",1860),("consecration","Освящение.",1862),
                                  ("closure","Закрытие.",1930),("destruction","Разрушение.",1941)):
            alternatives(church,temple,kind,fragment,[date(year,original=str(year)),date(year+1,"circa","gregorian","около "+str(year+1))])
        actor_id,person_id,church_id,src_c=admin.id,person.id,church.id,source_c.id
        relation_id=old_relation.id
        db.commit()
    with patch.object(batch,"SessionFactory",side_effect=lambda:Session(target)):
        for article_id in (person_id,church_id):
            messages=[]
            batch.run(actor_id=actor_id,article_id=article_id,dry_run=False,emit=messages.append)
            test.assertEqual(json.loads(messages[-1])["outcomes"]["assertion"]["created"],6 if article_id==person_id else 4)
        with Session(target) as db:
            test.assertEqual(db.query(HistoricalRelation).filter_by(id=relation_id).count(),1)
            test.assertEqual(db.query(HistoricalRelation).filter_by(relation_type="relative").count(),0)
            for kind,(group_id,ids,proofs) in scenarios.items():
                question=db.query(ResearchSuggestion).filter_by(assertion_group_id=group_id).one()
                test.assertEqual(question.status,"pending")
                test.assertEqual(len(json.loads(question.payload_json)["alternatives"]),2)
                for aid in ids:
                    row=db.get(HistoricalAssertion,aid)
                    test.assertEqual(row.status,"unreviewed")
                    test.assertFalse(row.is_public)
            test.assertFalse(get_public_article_assertions(db,person_id))
            test.assertFalse(get_public_article_assertions(db,church_id))
            birth_group,birth_ids,birth_proofs=scenarios["birth_date"]
            question=db.query(ResearchSuggestion).filter_by(assertion_group_id=birth_group).one()
            resolve_question(db,actor_id,question.id,expected_version=question.version,action="accept",
                detail={"assertion_id":birth_ids[0]},reason="Предпочтён первый источник")
            test.assertTrue(db.get(HistoricalAssertion,birth_ids[0]).is_primary)
            test.assertEqual(db.get(HistoricalAssertion,birth_ids[0]).status,"unreviewed")
            test.assertFalse(db.get(HistoricalAssertion,birth_ids[0]).is_public)
            review_assertion(db,actor_id,birth_ids[0],status="confirmed",public=True,
                argument="Сверено по точной выписке",evidence_ids=[birth_proofs[0]])
            test.assertEqual(len(get_public_article_assertions(db,person_id)),1)
            public=get_public_article_assertions(db,person_id)[0].alternatives
            test.assertEqual(len(public),1)
            test.assertIn("1862",public[0].value)
            first=db.get(HistoricalAssertion,birth_ids[0]);second=db.get(HistoricalAssertion,birth_ids[1])
            test.assertEqual((first.start_year,first.calendar_style,first.date_original),(1862,"julian","1862 старого стиля"))
            test.assertEqual((second.start_year,second.date_qualifier,second.calendar_style,second.date_original),(1863,"circa","gregorian","около 1863 нового стиля"))
            interval=db.get(HistoricalAssertion,scenarios["retirement"][1][1])
            test.assertEqual((interval.start_year,interval.end_year,interval.date_original),(1911,1912,"1911–1912"))
            question_id=question.id
            db.commit()
        # Отдельные PostgreSQL-транзакции: научная оценка меняется,
        # публичный читатель не наблюдает незакоммиченный переход.
        ready,release=Event(),Event()
        def reassess():
            with Session(target) as db:
                review_assertion(db,actor_id,birth_ids[0],status="disputed",public=True,
                    argument="Независимая оценка",evidence_ids=[birth_proofs[0]])
                ready.set()
                if not release.wait(20):
                    raise RuntimeError("Не получено подтверждение публичного чтения")
                db.commit()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(reassess)
            try:
                test.assertTrue(ready.wait(20))
                with Session(target) as db:
                    test.assertEqual(get_public_article_assertions(db,person_id)[0].alternatives[0].status,"Подтверждено")
            finally:
                release.set()
            future.result(timeout=30)
        with Session(target) as db:
            test.assertEqual(get_public_article_assertions(db,person_id)[0].alternatives[0].status,"Спорная версия")
            review_assertion(db,actor_id,birth_ids[0],status="confirmed",public=True,
                argument="Повторно сверено",evidence_ids=[birth_proofs[0]])
            db.commit()
        batch.run(actor_id=actor_id,article_id=person_id,dry_run=False,emit=lambda _:None)
        with Session(target) as db:
            question=db.get(ResearchSuggestion,question_id)
            test.assertEqual(question.status,"accepted")
            prior_basis=question.basis_hash;prior_history=list(question.decision_history)
            add_evidence(db,actor_id,birth_ids[1],source_id=src_c,character="supports",quote="Новая архивная выписка")
            db.commit()
        batch.run(actor_id=actor_id,article_id=person_id,dry_run=False,emit=lambda _:None)
        with Session(target) as db:
            q=db.get(ResearchSuggestion,question_id)
            test.assertEqual(q.status,"pending")
            test.assertNotEqual(q.basis_hash,prior_basis)
            test.assertEqual(q.decision_history[:-1],prior_history)
            test.assertEqual(q.decision_history[-1]["action"],"new_evidence")
            test.assertEqual(db.get(Article,person_id).content,person_body)
            test.assertEqual(db.get(Article,church_id).content,church_body)
            test.assertEqual(db.query(HistoricalRelation).filter_by(relation_type="relative").count(),0)
    print("А02.5_SCIENTIFIC_SCENARIOS",json.dumps({"groups":list(scenarios),"alternatives":20,
        "public_choice":True,"concurrent_public_assessment":True,"chronology_preserved":True,"new_evidence_reopens":True,
        "kinship_not_created":True},ensure_ascii=False),flush=True)
