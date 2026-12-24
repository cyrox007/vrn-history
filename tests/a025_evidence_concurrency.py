"""А02.5-R01: конкурирующие редакторские операции на независимых соединениях."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import sqlalchemy as sa
from sqlalchemy.orm import Session

from components.models import (Article, ArticleCitation, ArticleProfile, AssertionDecision,
    AssertionEvidence, EventCitation, HistoricalAssertion, HistoricalAssertionGroup, HistoricalEntity,
    HistoricalEvent, HistoricalEventParticipant, ResearchSource, User)
from services.historical_assertions import create_group, create_assertion, add_evidence, review_assertion, list_groups
from services.public_historical_assertions import get_public_article_assertions
from services.research_review import ReviewConflict


def exercise_evidence_concurrency(test, target):
    """Проверить отказ при изменении до/во время решения и сохранность после записи."""
    with Session(target) as db:
        editor=User(username="r01-editor",email="r01-editor@example.test",hash_password="fixture",
                    role="editor", user_data={})
        other=User(username="r01-other",email="r01-other@example.test",hash_password="fixture",
                   role="editor", user_data={})
        admin=User(username="r01-admin",email="r01-admin@example.test",hash_password="fixture",
                   role="admin", user_data={})
        article=Article(title="Синтетический факт",slug="r01-concurrent-origin",
                        content="<p>Исходный HTML</p>",status="published",author=editor)
        source=ResearchSource(title="Исходный источник",source_type="archive",fingerprint="d"*64)
        replacement=ResearchSource(title="Другой источник",source_type="archive",fingerprint="e"*64)
        db.add_all([editor,other,admin,article,source,replacement]);db.flush()
        entity=HistoricalEntity(kind="person",canonical_name="Исследователь",slug="r01-concurrent-person",
                                primary_article_id=article.id)
        db.add(entity);db.flush()
        db.add(ArticleProfile(article=article,entity=entity,kind="person"))
        db.add(ArticleCitation(article=article,source=source,pages="99"))
        group=create_group(db,editor.id,entity.id,"name","Конкурентное доказательство")
        cases={}
        for scope in ("article","event"):
            for action in ("retarget","delete","revoke","after"):
                marker=f"r01-{scope}-{action}"
                parent=Article(title=marker,slug=marker,content="<p>Цитата</p>",
                               status="published",author=other)
                db.add(parent);db.flush()
                if scope=="article":
                    cite=ArticleCitation(article=parent,source=source,pages="1")
                else:
                    event=HistoricalEvent(event_type="other",title=marker,origin_article_id=parent.id)
                    event.participants.append(HistoricalEventParticipant(entity_id=entity.id))
                    db.add(event);db.flush()
                    cite=EventCitation(event=event,source=source,pages="1")
                db.add(cite);db.flush()
                claim=create_assertion(db,editor.id,group.id,value_kind="text",value_text=marker,
                                       origin_article_id=article.id)
                evidence=add_evidence(db,editor.id,claim.id,source_id=source.id,character="supports",
                                      quote=marker,**{scope+"_citation_id":cite.id})
                cases[scope,action]=(claim.id,evidence.id,cite.id,parent.id)
        editor_id,admin_id,entity_id,group_id,article_id,source_id,new_source=(
            editor.id,admin.id,entity.id,group.id,article.id,source.id,replacement.id)
        db.commit()

    def decide(db, claim_id, proof_id, actor_id=editor_id):
        return review_assertion(db,actor_id,claim_id,status="confirmed",primary=True,public=True,
                               argument="Действительное основание",evidence_ids=[proof_id])

    def assert_denied(db, claim_id, proof_id, actor_id=editor_id):
        with test.assertRaises(PermissionError):
            decide(db,claim_id,proof_id,actor_id)

    for scope in ("article","event"):
        model=ArticleCitation if scope=="article" else EventCitation
        for action in ("retarget","delete","revoke"):
            claim_id,proof_id,cite_id,parent_id=cases[scope,action]
            with Session(target) as db:
                before=db.get(HistoricalAssertionGroup,group_id).editor_version
                opened=next(a for a in list_groups(db,editor_id,entity_id)[0].assertions if a.id==claim_id)
                test.assertTrue(opened.evidence[0].admissible)
            entered,finish=Event(),Event()
            def mutate():
                with Session(target) as db:
                    if action=="retarget":
                        db.get(model,cite_id).source_id=new_source
                    elif action=="delete":
                        db.delete(db.get(model,cite_id))
                    else:
                        db.get(Article,parent_id).status="draft"
                    db.flush()
                    entered.set()
                    if not finish.wait(20):
                        raise RuntimeError("Не получен сигнал завершения проверки")
                    db.commit()
            with ThreadPoolExecutor(max_workers=1) as pool:
                future=pool.submit(mutate)
                try:
                    test.assertTrue(entered.wait(20))
                    with Session(target) as db:
                        with test.assertRaises(ReviewConflict):
                            decide(db,claim_id,proof_id)
                        # SAVEPOINT не повреждает внешнюю транзакцию.
                        test.assertEqual(db.get(HistoricalAssertion,claim_id).status,"unreviewed")
                        test.assertEqual(db.get(HistoricalAssertionGroup,group_id).editor_version,before)
                        test.assertEqual(db.query(AssertionDecision).filter_by(assertion_id=claim_id).count(),0)
                finally:
                    finish.set()
                future.result(timeout=30)
            with Session(target) as db:
                assert_denied(db,claim_id,proof_id)
                if action!="revoke":
                    assert_denied(db,claim_id,proof_id,admin_id)
                current=db.get(AssertionEvidence,proof_id)
                test.assertEqual((current.source_id,current.citation_scope),(source_id,scope))
                test.assertEqual(current.quote,f"r01-{scope}-{action}")
                test.assertEqual(db.get(HistoricalAssertionGroup,group_id).editor_version,before)
                test.assertEqual(db.query(AssertionDecision).filter_by(assertion_id=claim_id).count(),0)
                test.assertEqual(db.get(Article,article_id).content,"<p>Исходный HTML</p>")
            print(f"А02.5_R01_PG_CONCURRENT {scope} {action} denied_and_atomic",flush=True)

        # Обратный порядок: уже начатое решение удерживает точную привязку до commit.
        claim_id,proof_id,cite_id,parent_id=cases[scope,"after"]
        entered,finish=Event(),Event()
        def decide_first():
            with Session(target) as db:
                decide(db,claim_id,proof_id)
                entered.set()
                if not finish.wait(20):
                    raise RuntimeError("Не получен сигнал подтверждения блокировки")
                db.commit()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(decide_first)
            try:
                test.assertTrue(entered.wait(20))
                with Session(target) as db:
                    with test.assertRaises(sa.exc.OperationalError) as conflict, db.begin_nested():
                        db.scalar(sa.select(model).where(model.id==cite_id).with_for_update(nowait=True))
                    error=conflict.exception.orig
                    test.assertEqual(getattr(error,"pgcode",None) or getattr(error,"sqlstate",None),"55P03")
            finally:
                finish.set()
            future.result(timeout=30)
        with Session(target) as db:
            def public_values():
                return {item.value for group in get_public_article_assertions(db,article_id)
                        for item in group.alternatives}
            marker=f"r01-{scope}-after"
            test.assertIn(marker,public_values())
            decision=db.query(AssertionDecision).filter_by(assertion_id=claim_id).one()
            snapshot=decision.evidence_snapshot
            db.get(model,cite_id).source_id=new_source
            db.commit()
            test.assertNotIn(marker,public_values())
            assert_denied(db,claim_id,proof_id)
            test.assertEqual(db.get(HistoricalAssertion,claim_id).status,"confirmed")
            test.assertEqual(db.query(AssertionDecision).filter_by(assertion_id=claim_id).one().evidence_snapshot,snapshot)
            test.assertEqual(db.get(Article,article_id).content,"<p>Исходный HTML</p>")
        print(f"А02.5_R01_PG_CONCURRENT {scope} decision_first locked_then_hidden",flush=True)
