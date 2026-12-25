"""A09: real PostgreSQL calendar selection without invented precision."""
from datetime import date
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from components.models import (Article, ArticleCitation, ArticleProfile, AssertionEvidence,
    HistoricalAssertion, HistoricalAssertionGroup, HistoricalEntity, ResearchSource)
from database import SessionFactory, engine
from services.historical_calendar import calendar_day
from setting import config


def calendar_fixture(db):
    suffix=uuid4().hex
    article=Article(title="Синтетическое календарное свидетельство "+suffix[:8],slug="calendar-"+suffix,
                    content="<p>Лабораторный текст</p>",status="published",
                    commemoration_date=date(1900,1,13),commemoration_type="clergy_death")
    citation_article=Article(title="Календарный источник "+suffix[:8],slug="calendar-source-"+suffix,
                    content="<p>Лабораторная цитата</p>",status="published")
    entity=HistoricalEntity(kind="person",canonical_name="Лабораторная персона "+suffix[:8],slug="calendar-person-"+suffix,
                            primary_article=article)
    db.add_all([article,citation_article,entity]);db.flush()
    db.add(ArticleProfile(article=article,entity=entity,kind="person"))
    source=ResearchSource(title="Лабораторный источник "+suffix[:8],source_type="archive",archive_code="Ф. 1. Оп. 2",fingerprint=uuid4().hex)
    db.add(source);db.flush()
    citation=ArticleCitation(article=citation_article,source=source,pages="27");db.add(citation);db.flush()
    def claim(kind,year,month,day,style="julian",group=None,status="confirmed",proof=True,qualifier="exact"):
        group=group or HistoricalAssertionGroup(entity_id=entity.id,assertion_type=kind,fact_key=uuid4().hex)
        db.add(group);db.flush()
        assertion=HistoricalAssertion(group_id=group.id,value_kind="date",date_qualifier=qualifier,
            start_year=year,start_month=month,start_day=day,calendar_style=style,status=status,
            is_public=True,origin_article_id=article.id)
        db.add(assertion);db.flush()
        if proof:
            db.add(AssertionEvidence(assertion_id=assertion.id,source_id=source.id,article_citation_id=citation.id,
                character="supports",locator="л. 27",quote="ЗАКРЫТЫЙ ТЕКСТ",note="СЛУЖЕБНАЯ ПОМЕТА"))
        db.flush()
        return assertion
    return suffix,article,entity,citation_article,claim


@unittest.skipUnless(os.getenv("RUN_SERVICE_INTEGRATION")=="1","requires isolated PostgreSQL")
class HistoricalCalendarPostgresTests(unittest.TestCase):
    def test_exact_sql_century_dates_live_proofs_conflicts_and_caps(self):
        self.assertEqual(config.DB_NAME,"vrn_history_integration")
        self.assertIn(config.DB_HOST,("localhost","127.0.0.1","::1"))
        with SessionFactory() as db:
            suffix,article,entity,citation_article,claim=calendar_fixture(db)
            try:
                claim("ordination",1900,1,1)
                claim("consecration",1900,2,29)
                claim("jubilee",1700,2,29)
                claim("birth_date",2000,2,29,style="gregorian")
                claim("church_feast",1900,12,25)
                conflict=claim("appointment",1900,1,1)
                claim("appointment",1900,2,1,group=conflict.group,status="disputed")
                for _ in range(305):
                    claim("appointment",1800,1,1)
                    claim("consecration",1900,1,1,proof=False)
                result=calendar_day(db,date(2026,1,13))
                self.assertFalse(result.incomplete)
                mine=[v for v in result.entries if v.entity_slug==entity.slug]
                self.assertEqual(["Рукоположение"],[v.label for v in mine])
                self.assertEqual(("1900-01-01","1900-01-13",126),(mine[0].old_style,mine[0].new_style,mine[0].anniversary))
                for day,expected in ((date(2026,3,13),"Освящение"),(date(2026,3,11),"Юбилей"),
                    (date(2024,2,29),"Дата рождения"),(date(2101,1,8),"Церковная дата")):
                    rows=[v.label for v in calendar_day(db,day).entries if v.entity_slug==entity.slug]
                    self.assertIn(expected,rows)
                citation_article.status="draft";db.flush()
                self.assertFalse([v for v in calendar_day(db,date(2026,1,13)).entries if v.entity_slug==entity.slug])
            finally:
                db.rollback()
