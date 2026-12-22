"""А02.5: воспроизводимый профиль синтетического архива на PostgreSQL/Redis CI."""
import argparse
import json
import os
import resource
import time
import tracemalloc
from pathlib import Path
from statistics import median
from threading import Thread
from urllib.request import Request, urlopen
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from flask import url_for
from werkzeug.serving import make_server

from app import create_app
from components.models import (Article, ArticleProfile, ArticleCitation, HistoricalEntity,
    HistoricalEvent, HistoricalEventParticipant, ResearchSource, ResearchSuggestion, User)
from database import engine,SessionFactory
from scripts.backfill_research_suggestions import run
from services.historical_assertions import create_group,create_assertion,add_evidence,link_alternatives,review_assertion
from services.historical_relations import add_relation_evidence
from services.research_review import resolve_question

OUT=Path("artifacts/a025-scale")


def seed(size):
    with SessionFactory() as db:
        admin=User(username="scale-admin",email="scale-admin@example.test",hash_password="fixture-disabled",
            user_data={"role":"admin"})
        church_doc=Article(title="Казанский храм",slug="scale-church",content="<p>История храма</p>",status="published",author=admin)
        place_doc=Article(title="Поселение",slug="scale-place",content="<p>История поселения</p>",status="published",author=admin)
        source=ResearchSource(title="Метрическая книга (синтетическая)",source_type="archive",fingerprint="d"*64)
        db.add_all([admin,church_doc,place_doc,source]);db.flush()
        church=HistoricalEntity(kind="church",canonical_name="Казанский храм",slug="scale-church-entity",primary_article_id=church_doc.id)
        place=HistoricalEntity(kind="place",canonical_name="Поселение",slug="scale-place-entity",primary_article_id=place_doc.id)
        db.add_all([church,place]);db.flush()
        db.add_all([ArticleProfile(article=church_doc,entity=church,kind="temple"),
                    ArticleProfile(article=place_doc,entity=place,kind="article")]);db.flush()
        # 5% насыщенных материалов; остальные архивные HTML, часть старых ссылок.
        # Нагрузка и доля каждого типа явно зафиксированы в отчёте.
        mixed=max(5,size//20)
        anchors={}
        articles=[Article(title=f"Архивная статья {i}",slug=f"scale-{i}",status="published",author=admin,
            content=('<p>Родился 12 марта 1871 года. Служил в Казанском храме.</p><p><em>Спорный фрагмент</em> [12]</p>'
                if i<mixed else '<p>Старый текст [12]</p>' if i%2==0 else '<p>Старый исторический текст ѣ и і.</p>'))
            for i in range(size-2)]
        db.add_all(articles);db.flush()
        for i,article in enumerate(articles[:mixed]):
            person=HistoricalEntity(kind="person",canonical_name=f"Историческая персона {i}",slug=f"scale-person-{i}",
                                  primary_article_id=article.id)
            citation=ArticleCitation(article=article,source=source,quote="Спорный фрагмент",pages=str(i+1))
            db.add_all([person,citation]);db.flush()
            db.add(ArticleProfile(article=article,entity=person,kind="person"));db.flush()
            group=create_group(db,admin.id,person.id,"other","Исторические версии")
            a=create_assertion(db,admin.id,group.id,value_kind="text",value_text="Версия А",origin_article_id=article.id)
            b=create_assertion(db,admin.id,group.id,value_kind="text",value_text="Версия Б",origin_article_id=article.id)
            proof=add_evidence(db,admin.id,a.id,source_id=source.id,article_citation_id=citation.id,
                                character="supports",quote="Спорный фрагмент")
            link_alternatives(db,admin.id,a.id,b.id,"contradiction")
            if i==0:
                review_assertion(db,admin.id,a.id,status="confirmed",public=True,argument="Лабораторная оценка",evidence_ids=[proof.id])
                event=HistoricalEvent(event_type="service",title="Служение",date_qualifier="exact",start_year=1901,origin_article_id=article.id)
                event.participants.append(HistoricalEventParticipant(entity_id=person.id))
                db.add(event);db.flush()
                add_relation_evidence(db,source_entity_id=person.id,target_entity_id=church.id,
                    relation_type="served_at",origin_article_id=article.id,evidence_text="Сверенная связь")
                anchors.update(article_id=article.id,article_slug=article.slug,person=person.slug,group_id=group.id,
                    admin_id=admin.id,admin_name=admin.username,source_id=source.id,church=church.slug,place=place.slug)
        db.add_all([Article(title="Черновик",slug="scale-draft",status="draft",content="<p>Скрытая ссылка [12]</p>",author=admin),
                    Article(title="Удалённая",slug="scale-deleted",status="deleted",content="<p>Не показывать [13]</p>",author=admin)])
        db.commit()
        return anchors,mixed


def rss_kib():
    # Linux CI: настоящий RSS процесса, не объём PostgreSQL/Redis.
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1])
    return None


def batch_profile(actor,size,selected_batch):
    reports=[]
    for batch_size in (selected_batch,):
        with SessionFactory() as db:
            # Исключительно синтетическая БД, одинаковая пустая очередь для размера пакета.
            db.query(ResearchSuggestion).delete()
            db.commit()
        outcomes={}
        for mode in ("dry-run","apply","repeat"):
            sql=[0]; dml=[0]; opened={}; windows={}; transactions=[]; locks=[]
            def trace(conn,cursor,statement,params,context,many):
                sql[0]+=1
                normalized=statement.lstrip().upper()
                if normalized.startswith(("INSERT","UPDATE","DELETE")):
                    dml[0]+=1
                if "FOR UPDATE" in normalized:
                    windows.setdefault(id(conn),time.perf_counter())
            def begin(conn):
                opened[id(conn)]=time.perf_counter()
            def end(conn):
                now=time.perf_counter()
                start=opened.pop(id(conn),None)
                if start is not None:transactions.append(now-start)
                start=windows.pop(id(conn),None)
                if start is not None:locks.append(now-start)
            callbacks=[("before_cursor_execute",trace),("begin",begin),("commit",end),("rollback",end)]
            for name,callback in callbacks:sa.event.listen(engine,name,callback)
            start_rss=rss_kib()
            messages=[]
            tracemalloc.start(); started=time.perf_counter()
            try:
                scanned,_=run(actor_id=actor,batch_size=batch_size,dry_run=mode=="dry-run",emit=messages.append)
                elapsed=time.perf_counter()-started
                _,peak=tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
                for name,callback in callbacks:sa.event.remove(engine,name,callback)
            result=json.loads(messages[-1])["outcomes"]
            outcomes[mode]=result
            assert scanned==size,(size,scanned)
            if mode in {"dry-run","repeat"}:assert dml[0]==0
            report=dict(size=size,batch=batch_size,mode=mode,articles=scanned,seconds=round(elapsed,3),
                articles_per_second=round(scanned/elapsed,2),sql=sql[0],dml=dml[0],
                rss_before_kib=start_rss,rss_after_kib=rss_kib(),process_peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                python_peak_bytes=peak,max_transaction_ms=round(max(transactions,default=0)*1000,3),
                max_lock_upper_ms=round(max(locks,default=0)*1000,3),outcomes=result)
            reports.append(report)
            print("A02.5_SCALE "+json.dumps(report,ensure_ascii=False),flush=True)
        assert outcomes["dry-run"]==outcomes["apply"],(size,batch_size)
        assert all(v["created"]==v["reopened"]==0 for v in outcomes["repeat"].values())
        assert all(v["created"]>0 for v in outcomes["apply"].values())
    return reports


def http_profile(anchors,size):
    with SessionFactory() as db:
        row=db.query(ResearchSuggestion).filter_by(assertion_group_id=anchors["group_id"]).one()
        resolve_question(db,anchors["admin_id"],row.id,expected_version=row.version,action="reject",reason="Лабораторное решение")
        db.commit()
    app=create_app()
    prefix=f"a025-scale:{size}:{uuid4().hex}:"
    app.config.update(TESTING=True,CONTENT_CACHE_ENABLED=True,CACHE_KEY_PREFIX=prefix)
    server=make_server("127.0.0.1",0,app,threaded=True)
    origin=f"http://127.0.0.1:{server.server_port}"
    app.config["PUBLIC_BASE_URL"]=origin
    thread=Thread(target=server.serve_forever,daemon=True);thread.start()
    cookie=app.session_interface.get_signing_serializer(app).dumps({"user_id":anchors["admin_id"],"username":anchors["admin_name"]})
    cookie_header=f'{app.config["SESSION_COOKIE_NAME"]}={cookie}'
    with app.test_request_context():
        article=url_for("public.article_detail",article_slug=anchors["article_slug"])
        person=url_for("public.person_detail",entity_slug=anchors["person"])
        church=url_for("public.church_detail",entity_slug=anchors["church"])
        place=url_for("public.place_detail",entity_slug=anchors["place"])
        source=url_for("public.source_detail",source_id=anchors["source_id"])
        dashboard=url_for("admin.dashboard")
        api=url_for("admin.article_research_suggestions",article_id=anchors["article_id"])
        edit=url_for("admin.articles_edit",article_id=anchors["article_id"],research=1)
    routes={"article":(article,False),"person_chronology_relations_assertions":(person,False),
        "church":(church,False),"place":(place,False),"source":(source,False),"queue_dashboard":(dashboard,True),
        "queue_filter":(dashboard+"?research_type=assertion&research_status=pending&research_page=1",True),
        "queue_page":(dashboard+"?research_page=2",True),
        "quality_page":(dashboard+"?quality_kind=no_preview&quality_page=2",True),"question_page":(api+"&limit=2",True),
        "question_history":(api+"&status=resolved",True),"historical_editor":(api+"&mode=historical",True),
        "article_editor":(edit,True)}
    def memory_probe(path,auth):
        headers={"Cookie":cookie_header} if auth else {}
        before=rss_kib();tracemalloc.start();begin=time.perf_counter()
        try:
            with urlopen(Request(origin+path,headers=headers),timeout=30) as resp:
                assert resp.status==200
                data=resp.read()
            _,peak=tracemalloc.get_traced_memory()
            return {"bytes":len(data),"traced_ms":round((time.perf_counter()-begin)*1000,3),
                "python_peak_bytes":peak,"rss_before_kib":before,"rss_after_kib":rss_kib()}
        finally:tracemalloc.stop()
    try:
        results={}
        for scenario,(path,auth) in routes.items():
            samples={"cold":[],"warm":[]}
            for attempt in range(3):
                # Только новый namespace, не сбрасываем Redis даже на стенде.
                app.config["CACHE_KEY_PREFIX"]=f"{prefix}{scenario}:{attempt}:"
                for mode in ("cold","warm"):
                    count=[0]
                    def count_sql(*args):count[0]+=1
                    sa.event.listen(engine,"before_cursor_execute",count_sql)
                    started=time.perf_counter()
                    try:
                        headers={"Cookie":cookie_header} if auth else {}
                        with urlopen(Request(origin+path,headers=headers),timeout=30) as resp:
                            assert resp.status==200,(scenario,resp.status)
                            payload=resp.read()
                    finally:sa.event.remove(engine,"before_cursor_execute",count_sql)
                    assert payload,scenario
                    samples[mode].append({"sql":count[0],"ms":round((time.perf_counter()-started)*1000,3),"bytes":len(payload)})
            results[scenario]={mode:{"samples":rows,"median":{k:median(r[k] for r in rows) for k in rows[0]}}
                               for mode,rows in samples.items()}
            results[scenario]["memory_probe"]=memory_probe(path,auth)
        # Диагностический контроль в том же процессе: прежняя неограниченная
        # выборка только в синтетическом HTTP-запросе, не путь приложения.
        original=Article.get_problematic_articles
        def unbounded(*args,**kwargs):
            kwargs["quality_offsets"]=None
            return original(*args,**kwargs)
        with patch.object(Article,"get_problematic_articles",side_effect=unbounded):
            old=memory_probe(dashboard,True)
        new=results["queue_dashboard"]["memory_probe"]
        assert new["bytes"]<old["bytes"],(size,new,old)
        print("A02.5_DASHBOARD_DIAGNOSTIC "+json.dumps({"size":size,"bounded":new,"unbounded":old}),flush=True)
        print("A02.5_HTTP "+json.dumps({"size":size,"metrics":results},ensure_ascii=False),flush=True)
        return results
    finally:
        server.shutdown();server.server_close();thread.join(timeout=5)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--size",type=int,choices=(100,500,1500,5000),required=True)
    parser.add_argument("--batch-size",type=int,choices=(10,50,100),required=True)
    args=parser.parse_args()
    size,batch_size=args.size,args.batch_size
    if os.getenv("RUN_A025_PROFILE")!="1" or engine.url.get_backend_name()!="postgresql" or engine.url.database!="vrn_history_a025_profile" or engine.url.host!="localhost":
        raise RuntimeError("Разрешена только отдельная локальная синтетическая БД профиля А02.5")
    anchors,mixed=seed(size)
    result={"fixture":{"published":size,"mixed":mixed,"draft_deleted_excluded":2,
        "postgres":16,"redis":7,"memory":"RSS KiB / Python tracemalloc bytes; lock window is upper bound"},
        "batch":batch_profile(anchors["admin_id"],size,batch_size),"http":http_profile(anchors,size) if batch_size==10 else None}
    OUT.mkdir(parents=True,exist_ok=True)
    (OUT/f"scale-{size}-batch-{batch_size}.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")


if __name__=="__main__":
    main()
