"""Точные координаты, неизменяемая история и закрытые маршруты OCR."""
from io import BytesIO
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw
from components.models import ArchiveOCRFragment, ArchiveOCRReview, ArchivePage, UserActivity
from services.archive_ocr import review_ocr
from services.archive_ocr_fragments import exact_quote, save_fragment, scan_preview
from services.archive_pages import add_page
import test_archive_ocr as fixtures


class ArchiveOCRFragmentTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ArchiveOCRTests()
        self.fixture.setUp()
        self.db = self.fixture.db
        self.client = self.fixture.client
        self.actor_id = self.fixture.fixture.admin_id
        self.source_id = self.fixture.source_id
        self.page_id = self.fixture.page_id
        self.url = self.fixture.fixture._url('admin.archive_ocr',source_id=self.source_id,page_id=self.page_id)
        self.fixture.queue()
        self.fixture.finish('мѣсто')
        self.initial = '\nѲеодоръ 😀\r\nмѣсто и мѣсто'
        self.assertTrue(review_ocr(self.db,self.actor_id,self.source_id,self.page_id,1,self.initial))
        self.db.commit()

    def tearDown(self):
        self.fixture.tearDown()

    def fragment(self, version=1, **values):
        result = save_fragment(self.db,self.actor_id,self.source_id,self.page_id,1,version,
                               **{'x':1,'y':2,'width':10,'height':5,'quote':'мѣсто','occurrence':2,**values})
        self.db.commit()
        return result

    def test_review_versions_and_exact_fragments_remain_distinct(self):
        self.assertTrue(self.fragment())
        self.assertFalse(self.fragment())
        saved = self.db.query(ArchiveOCRFragment).one()
        self.assertEqual('мѣсто', saved.quote)
        self.assertEqual(self.initial.rindex('мѣсто'), saved.text_start)
        audit = self.db.query(UserActivity).filter_by(action='archive.ocr.fragment').count()
        self.assertEqual(1,audit)
        old = self.db.get(ArchiveOCRReview,(self.page_id,1,1))
        self.assertEqual(self.initial,old.text)
        self.assertFalse(review_ocr(self.db,self.actor_id,self.source_id,self.page_id,1,self.initial.replace('\r\n','\n'),expected_version=1))
        self.db.commit()
        self.assertEqual(1,self.db.query(ArchiveOCRReview).count())
        with self.assertRaises(ValueError):
            review_ocr(self.db,self.actor_id,self.source_id,self.page_id,1,'уточнение',expected_version=1)
        self.db.rollback()
        self.assertTrue(review_ocr(self.db,self.actor_id,self.source_id,self.page_id,1,'уточнение',expected_version=1,reason='Уточнено по скану'))
        self.db.commit()
        self.assertEqual(self.initial,self.db.get(ArchiveOCRReview,(self.page_id,1,1)).text)
        self.assertEqual('уточнение',self.db.get(ArchiveOCRReview,(self.page_id,1,2)).text)
        self.assertEqual('мѣсто',self.fixture.current().raw_text)
        self.assertFalse(review_ocr(self.db,self.actor_id,self.source_id,self.page_id,1,'уточнение',expected_version=2,reason='повтор'))
        self.db.commit()
        self.assertEqual(2,self.db.query(ArchiveOCRReview).count())
        with self.assertRaises(ValueError):
            self.fragment()
        self.db.rollback()
        current=self.client.get(self.url)
        self.assertIn('Проверенный текст (версия 2)'.encode(),current.data)
        self.assertNotIn('Область 1, 2'.encode(),current.data)
        old_page=self.client.get(self.url,query_string={'revision':1,'version':1})
        self.assertIn('Область 1, 2'.encode(),old_page.data)
        self.assertIn('Прежняя версия доступна только для чтения'.encode(),old_page.data)
        self.assertNotIn('data-ocr-fragment-form'.encode(),old_page.data)
        self.fixture.replace()
        old_scan=self.client.get(self.url,query_string={'revision':1,'version':1})
        self.assertIn('Область 1, 2'.encode(),old_scan.data)
        self.assertEqual(404,self.client.get(self.url,query_string={'revision':9}).status_code)
        with self.assertRaises(ValueError):
            self.fragment(version=2,quote='уточнение',occurrence=None)
        self.db.rollback()
        self.assertEqual(1,self.db.query(ArchiveOCRFragment).count())
        self.assertFalse(self.db.get(ArchivePage,self.page_id).is_public)

    def test_coordinate_validation_and_nojs_form(self):
        for fields in ({'x':-1},{'height':0},{'x':31,'width':2},{'y':23,'height':2},{'quote':'missing'}, {'occurrence':None}, {'start':0,'occurrence':None}):
            with self.subTest(fields=fields):
                with self.assertRaises(ValueError):self.fragment(**fields)
                self.db.rollback()
        response=self.client.post(self.url,data={'action':'fragment','revision':1,'review_version':1,'x':0,'y':0,'width':32,'height':24,'quote':'мѣсто','occurrence':1})
        self.assertEqual(302,response.status_code)
        self.assertEqual(self.initial.index('мѣсто'),self.db.query(ArchiveOCRFragment).one().text_start)
        with patch('services.archive_ocr_fragments.MAX_FRAGMENTS',1):
            # Exact repeat is still a no-op even at the cap.
            self.assertFalse(self.fragment(x=0,y=0,width=32,height=24,occurrence=1))
            with self.assertRaises(ValueError):self.fragment()
            self.db.rollback()
        self.fixture.fixture._login_as(self.fixture.fixture.editor_id)
        self.assertNotEqual(200,self.client.get(self.url).status_code)
        self.assertNotEqual(200,self.client.post(self.url,data={'action':'fragment','revision':1,'review_version':1}).status_code)

    def test_original_pixel_preview_ignores_exif_orientation_and_is_private(self):
        image=Image.new('RGB',(40,20),'red')
        ImageDraw.Draw(image).rectangle((20,0,39,19),fill='blue')
        exif=Image.Exif();exif[274]=6
        buf=BytesIO();image.save(buf,'JPEG',exif=exif)
        raw=buf.getvalue()
        page=add_page(self.db,self.actor_id,self.source_id,locator='22',position=2,stream=BytesIO(raw))
        pid=page.id;self.db.commit()
        out=scan_preview(self.db,self.source_id,pid,1)
        with Image.open(out) as preview:
            self.assertEqual((40,20),preview.size)
            self.assertGreater(preview.getpixel((5,5))[0],220)
            self.assertGreater(preview.getpixel((35,5))[2],220)
            self.assertNotIn(274,preview.getexif())
        self.assertEqual(raw,self.db.get(ArchivePage,pid).scan_data)
        url=self.fixture.fixture._url('admin.archive_ocr_preview',source_id=self.source_id,page_id=pid,revision=1)
        response=self.client.get(url)
        self.assertEqual(200,response.status_code)
        self.assertIn('no-store',response.headers['Cache-Control'])
        self.assertEqual('nosniff',response.headers['X-Content-Type-Options'])
        self.fixture.fixture._login_as(self.fixture.fixture.editor_id)
        self.assertNotEqual(200,self.client.get(url).status_code)


class ExactQuoteTests(unittest.TestCase):
    def test_crlf_unicode_and_repeated_occurrence(self):
        text='😀\r\nмѣсто\r\nи мѣсто'
        self.assertEqual((3,8,'мѣсто'),exact_quote(text,'мѣсто',start=2))
        self.assertEqual((0,3,'😀\r\n'),exact_quote(text,'😀\n',start=0))
        self.assertEqual(text.rindex('мѣсто'),exact_quote(text,'мѣсто',occurrence=2)[0])
        with self.assertRaises(ValueError):exact_quote(text,'мѣсто')
        with self.assertRaises(ValueError):exact_quote(text,'мѣсто',start=3)
