"""А02.5: синтетический смешанный архив и резервное восстановление PostgreSQL."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
import time
import tracemalloc
from unittest.mock import patch
from uuid import uuid4

from PIL import Image
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.orm import Session

from components.models import (Article, ArticleProfile, ArticleCitation, ArticleRevision,
    AssertionDecision, AssertionEvidence, AssertionLink, HistoricalAssertion, HistoricalAssertionGroup,
    HistoricalEntity, HistoricalEvent, HistoricalEventParticipant, EventCitation, HistoricalRelation,
    HistoricalRelationEvidence, ArticleSource, ArticleRelation, ResearchSource, ResearchSuggestion, User)
from database import engine
from scripts import backfill_research_suggestions as batch
from services.historical_access import scalar_data
from services.research_review import resolve_question
from setting import config
from test_archive_research_review import make_conflict


def seed_legacy_admin_ids(db, logins):
    """Фикстура прежней схемы до U01.6; ORM User требует новую колонку."""
    users = sa.Table("users", sa.MetaData(), autoload_with=db.connection())
    return [db.scalar(users.insert().values(
        username=login, email=f"{login}@example.test",
        hash_password="fixture-disabled", user_data={"role": "admin"},
    ).returning(users.c.id)) for login in logins]



def seed_legacy_archive_page(db, actor_id, source_id, *, locator, position, stream, public=False):
    """Populate an actual pre-DjVu schema without current ORM columns."""
    from datetime import datetime
    from services.archive_pages import page_identity, scan_info
    label, position = page_identity(locator, position)
    table = sa.Table("archive_pages", sa.MetaData(), autoload_with=db.connection())
    return db.execute(table.insert().values(source_id=source_id, locator=label, position=position,
                      is_public=public, created_at=datetime.utcnow(), **scan_info(stream))
                      .returning(table.c.id, table.c.sha256)).one()


MODELS=(Article,ArticleProfile,ArticleCitation,ArticleRevision,ArticleSource,ArticleRelation,ResearchSource,HistoricalEntity,
        HistoricalEvent,HistoricalEventParticipant,EventCitation,HistoricalRelation,HistoricalRelationEvidence,HistoricalAssertionGroup,HistoricalAssertion,
        AssertionEvidence,AssertionLink,AssertionDecision)
ALL_MODELS=(*MODELS,ResearchSuggestion,User)


def _snapshot(db,models):
    values={model.__tablename__:[scalar_data(row) for row in db.scalars(
        sa.select(model).order_by(*model.__table__.primary_key.columns)).all()] for model in models}
    raw=json.dumps(values,ensure_ascii=False,sort_keys=True,default=str).encode()
    return hashlib.sha256(raw).hexdigest(),{key:len(rows) for key,rows in values.items()}


def _pg_args(program, *args):
    container=os.environ.get("A025_POSTGRES_CONTAINER")
    if container:
        if not re.fullmatch(r"[a-fA-F0-9]{12,64}",container):
            raise RuntimeError("Некорректный ID изолированного контейнера PostgreSQL")
        return ["docker","exec","-i",container,program,"-U","postgres",*args]
    if config.DB_HOST not in {"localhost","127.0.0.1","::1"}:
        raise RuntimeError("Резервная проверка разрешена только на локальном лабораторном PostgreSQL")
    binary=shutil.which(program)
    if not binary:
        raise RuntimeError(f"В тестовом окружении отсутствует {program}")
    return [binary,"-h",config.DB_HOST,"-p",str(config.DB_PORT),"-U",config.DB_USER,*args]


def _copy_database(test, target, name, expected, admin_id, admin_name):
    if not name.startswith("vrn_a025_"):
        raise RuntimeError("Резервное копирование разрешено только для синтетической базы")
    restored="vrn_a025_restore_"+uuid4().hex
    env={**os.environ,"PGPASSWORD":str(config.DB_PASSWORD)}
    started=time.perf_counter()
    dump=subprocess.run(_pg_args("pg_dump","--format=c","--no-owner","--no-acl",name),
        env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=True,timeout=120).stdout
    test.assertGreater(len(dump),100)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{restored}"'))
    try:
        subprocess.run(_pg_args("pg_restore","--exit-on-error","--no-owner","--no-acl","--dbname",restored),
            env=env,input=dump,stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=True,timeout=120)
        def verify_clone(simulate_failure=False):
            with patch.object(config,"DB_NAME",restored):
                clone=sa.create_engine(config.database_url(),poolclass=sa.pool.NullPool)
                try:
                    with Session(clone) as db:
                        test.assertEqual(_snapshot(db,ALL_MODELS),expected)
                        revisions=list(db.execute(sa.text("SELECT version_num FROM alembic_version")).scalars())
                        # Сохранённая копия должна иметь единственную текущую вершину репозитория.
                        head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
                        test.assertEqual(revisions,[head])
                        if simulate_failure:
                            db.query(Article).filter_by(slug="a025-mixed-0").one().title="Искусственное повреждение копии"
                            db.commit()
                            test.assertNotEqual(_snapshot(db,ALL_MODELS),expected)
                finally:
                    clone.dispose()
        verify_clone(simulate_failure=True)
        # Второе восстановление после искусственно повреждённой лабораторной
        # копии, без изменения исходной БД и без накатывания поверх приложения.
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sa.text(f'DROP DATABASE "{restored}"'))
            conn.execute(sa.text(f'CREATE DATABASE "{restored}"'))
        subprocess.run(_pg_args("pg_restore","--exit-on-error","--no-owner","--no-acl","--dbname",restored),
            env=env,input=dump,stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=True,timeout=120)
        verify_clone()
        # Согласованный набор пользовательских файлов для синтетической БД.
        # Никаких путей рабочего приложения: всё в tempfile и уничтожается.
        with tempfile.TemporaryDirectory(prefix="a025-files-") as directory:
            root=Path(directory)
            original=root/"original"; restored_files=root/"restored"
            for folder,name in (("previews","a025-preview.png"),("avatars","a025-avatar.png")):
                path=original/folder/name
                path.parent.mkdir(parents=True,exist_ok=True)
                Image.new("RGB",(32,32),(30,70,100)).save(path)
            file_snapshot={str(p.relative_to(original)):hashlib.sha256(p.read_bytes()).hexdigest()
                           for p in original.rglob("*") if p.is_file()}
            archive=root/"files.tar.gz"
            with tarfile.open(archive,"w:gz") as tar:
                tar.add(original/"previews",arcname="previews")
                tar.add(original/"avatars",arcname="avatars")
            restored_files.mkdir()
            with tarfile.open(archive,"r:gz") as tar:
                tar.extractall(restored_files,filter="data")
            restored_snapshot={str(p.relative_to(restored_files)):hashlib.sha256(p.read_bytes()).hexdigest()
                               for p in restored_files.rglob("*") if p.is_file()}
            test.assertEqual(file_snapshot,restored_snapshot)
            child_env={**os.environ,"DB_NAME":restored,"UPLOAD_FOLDER":str(restored_files/"previews"),
                       "AVATARS_FOLDER":str(restored_files/"avatars")}
            subprocess.run([sys.executable,"-m","alembic","upgrade","head"],env=child_env,
                check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=60)
            script="""import hashlib,sys
from app import create_app
app=create_app()
app.config.update(TESTING=True,PUBLIC_BASE_URL="http://localhost",CACHE_KEY_PREFIX="a025-restore:"+sys.argv[4]+":")
with app.test_client() as client:
    article=client.get("/article/a025-mixed-0",base_url="http://localhost")
    assert article.status_code==200 and "Спорный фрагмент" in article.get_data(as_text=True)
    file=client.get("/media/previews/a025-preview.png")
    assert file.status_code==200 and hashlib.sha256(file.data).hexdigest()==sys.argv[3]
    with client.session_transaction() as session:
        session["user_id"]=int(sys.argv[1]);session["username"]=sys.argv[2]
    with app.test_request_context():
        from flask import url_for
        dashboard=url_for("admin.dashboard")
    page=client.get(dashboard)
    assert page.status_code==200 and "Требуется научная проверка" in page.get_data(as_text=True)
"""
            subprocess.run([sys.executable,"-c",script,str(admin_id),admin_name,
                file_snapshot["previews/a025-preview.png"],restored],env=child_env,
                check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=60)
            print("А02.5_RESTORED_FILES_APP",json.dumps({"files":len(file_snapshot),"file_archive_bytes":archive.stat().st_size,
                "hashes_equal":True,"migration_head":True,"public_article":200,"media":200,"admin_dashboard":200,
                "app_sha":subprocess.run(["git","rev-parse","HEAD"],check=True,capture_output=True,text=True).stdout.strip()},
                ensure_ascii=False),flush=True)
        print("А02.5_PG_RESTORE",json.dumps({"bytes":len(dump),"seconds":round(time.perf_counter()-started,3),
            "equal":True,"restored_after_simulated_failure":True,"rows":expected[1]},ensure_ascii=False),flush=True)
    finally:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(sa.text(f'DROP DATABASE "{restored}"'))


def exercise_mixed_archive_and_restore(test,target,name):
    """Проверить все пять типов на одном архиве и реальный pg_dump/pg_restore."""
    with Session(target) as db:
        admin=User(username="mixed-admin",email="mixed-admin@example.test",hash_password="fixture-disabled",
                   role="admin", user_data={})
        church_article=Article(title="Казанский храм",slug="a025-mixed-church",content="<p>История храма</p>",status="published")
        source=ResearchSource(title="Источник лабораторного архива",source_type="archive",fingerprint="b"*64)
        db.add_all([admin,church_article,source]);db.flush()
        church=HistoricalEntity(kind="church",canonical_name="Казанский храм",slug="a025-mixed-church-entity",
            primary_article_id=church_article.id)
        db.add(church);db.flush()
        db.add(ArticleProfile(article=church_article,entity=church,kind="temple"))
        first_group=None
        for n in range(20):
            article=Article(title=f"Архивная статья {n}",slug=f"a025-mixed-{n}",status="published",author=admin,preview_image="a025-preview.png" if n==0 else None,
                content='<p><strong>Родился 12 марта 1871 года.</strong> Служил в Казанском храме.</p><p><em>Спорный фрагмент</em> [12]</p>')
            db.add(article);db.flush()
            entity=HistoricalEntity(kind="person",canonical_name=f"Историческая персона {n}",
                slug=f"a025-mixed-entity-{n}",primary_article_id=article.id)
            db.add(entity);db.flush()
            db.add(ArticleProfile(article=article,entity=entity,kind="person"));db.flush()
            group,_=make_conflict(db,admin.id,article.id,entity.id,source.id,"mixed","Спорный фрагмент")
            if first_group is None:
                first_group=group
        actor_id,actor_name=admin.id,admin.username
        db.commit()
        stable=_snapshot(db,MODELS)
    with patch.object(batch,"SessionFactory",side_effect=lambda:Session(target)):
        reports={}
        for mode in ("dry-run","apply","repeat"):
            sql=[]
            def trace(conn,cursor,statement,params,context,many):
                sql.append(statement)
            sa.event.listen(target,"before_cursor_execute",trace)
            messages=[]
            tracemalloc.start()
            start=time.perf_counter()
            try:
                scanned,_=batch.run(actor_id=actor_id,batch_size=10,dry_run=mode=="dry-run",emit=messages.append)
                elapsed=time.perf_counter()-start
                _,peak=tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
                sa.event.remove(target,"before_cursor_execute",trace)
            reports[mode]=json.loads(messages[-1])["outcomes"]
            if mode=="dry-run":
                test.assertFalse(any(q.lstrip().upper().startswith(("INSERT","UPDATE","DELETE")) for q in sql))
            print("А02.5_MIXED_BATCH",json.dumps({"mode":mode,"articles":scanned,"SQL":len(sql),
                "seconds":round(elapsed,3),"articles_per_second":round(scanned/elapsed,2),
                "peak_python_bytes":peak,"outcomes":reports[mode]},ensure_ascii=False),flush=True)
        test.assertEqual(reports["dry-run"],reports["apply"])
        for kind in ("profile","event","relation","citation","assertion"):
            test.assertGreater(reports["apply"][kind]["created"],0,kind)
            test.assertEqual(reports["repeat"][kind]["created"],0,kind)
            test.assertEqual(reports["repeat"][kind]["reopened"],0,kind)
        with Session(target) as db:
            test.assertEqual(_snapshot(db,MODELS),stable)
            question=db.query(ResearchSuggestion).filter_by(assertion_group_id=first_group).one()
            resolve_question(db,actor_id,question.id,expected_version=question.version,
                action="reject",reason="Лабораторное решение")
            db.commit()
            expected=_snapshot(db,ALL_MODELS)
        batch.run(actor_id=actor_id,batch_size=10,dry_run=False,emit=lambda _:None)
        with Session(target) as db:
            test.assertEqual(_snapshot(db,ALL_MODELS),expected)
    _copy_database(test,target,name,expected,actor_id,actor_name)
