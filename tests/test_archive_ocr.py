"""Синтетические сканы, очереди и закрытые маршруты, без реального архива."""
from datetime import datetime, timedelta
from io import BytesIO
from unittest.mock import patch
import os
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import shutil
from subprocess import PIPE, CompletedProcess
import unittest

from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import select

from components.models import ArchiveOCR, ArchiveOCRReview, ArchiveOCRFragment, ArchivePage, ResearchSource, UserActivity
from services.archive_ocr import (normalize_transcription, process_one, recognize_scan,
                                  request_ocr, review_ocr, _take)
from services.archive_ocr_profiles import PROFILES, ProfileUnavailable, setup_profile
from services.archive_pages import add_page, replace_page_scan
from services.archive_ocr_fragments import save_fragment
import test_admin_runtime_routes as admin_routes


def sample_scan(color='white'):
    result = BytesIO()
    Image.new('RGB', (32, 24), color).save(result, 'PNG')
    return result.getvalue()


class ArchiveOCRTests(unittest.TestCase):
    def setUp(self):
        self.fixture = admin_routes.AdminRuntimeRouteTests()
        # Fixture's setUp() is independent of test method.
        self.fixture.setUpClass()
        self.fixture.setUp()
        self.db = self.fixture.db
        self.client = self.fixture.client
        self.source = ResearchSource(title='Синтетическая ведомость', source_type='archive', fingerprint=uuid4().hex)
        self.db.add(self.source)
        self.db.flush()
        self.source_id = self.source.id
        self.data = sample_scan()
        page = add_page(self.db, self.fixture.admin_id, self.source_id, locator='21', position=1, stream=BytesIO(self.data))
        self.page_id = page.id
        self.db.commit()

    def tearDown(self):
        self.fixture.tearDown()

    def current(self, revision=1):
        self.db.expire_all()
        return self.db.get(ArchiveOCR, (self.page_id, revision))

    def queue(self, revision=1):
        job = self.current(revision)
        result = request_ocr(self.db, self.fixture.admin_id, self.source_id, self.page_id, revision,
                             expected_generation=job.queue_generation if job else 0)
        self.db.commit()
        return result

    def finish(self, text='Ѳеодоръ и мѣсто'):
        return process_one(self.fixture.Session, lambda data, profile: (text, 'test-fixture', None))

    def replace(self):
        replace_page_scan(self.db, self.fixture.admin_id, self.source_id, self.page_id, expected_revision=1,
                          reason='Синтетическая замена', stream=BytesIO(sample_scan('blue')))
        self.db.commit()

    def test_queue_worker_review_and_normalized_search_are_private(self):
        self.assertTrue(self.queue())
        self.assertFalse(self.queue())
        self.assertTrue(self.finish('Ѳеодоръ и мѣсто <script>'))
        self.assertFalse(self.finish())
        self.assertEqual('recognized', self.current().status)
        self.assertEqual('Ѳеодоръ и мѣсто <script>', self.current().raw_text)
        details = self.fixture._url('admin.archive_ocr', source_id=self.source_id, page_id=self.page_id)
        result = self.client.get(details)
        self.assertEqual(200, result.status_code)
        self.assertIn(b'&lt;script&gt;', result.data)
        self.assertIn('no-store', result.headers['Cache-Control'])
        self.assertEqual(302, self.client.post(details, data={'action':'review','revision':1,'transcription':'Ѳеодоръ и мѣсто'}).status_code)
        job = self.current()
        self.assertEqual(('reviewed','Ѳеодоръ и мѣсто','феодор и место'), (job.status,job.reviewed_text,job.normalized_text))
        with self.assertRaises(ValueError):
            review_ocr(self.db,self.fixture.admin_id,self.source_id,self.page_id,1,'silent overwrite')
        self.db.rollback()
        listing = self.fixture._url('admin.archive_source_pages', source_id=self.source_id)
        self.assertIn(details.encode(), self.client.get(listing, query_string={'ocr_q':'Феодор'}).data)
        self.assertNotIn(details.encode(), self.client.get(listing, query_string={'ocr_q':'missing'}).data)
        self.assertFalse(self.db.get(ArchivePage, self.page_id).is_public)
        self.fixture._login_as(self.fixture.editor_id)
        self.assertNotEqual(200, self.client.get(details).status_code)
        self.assertNotEqual(200, self.client.post(details, data={'action':'queue','revision':1}).status_code)
        self.assertEqual(1, self.db.query(UserActivity).filter_by(action='archive.ocr.queue').count())
        self.assertEqual(1, self.db.query(UserActivity).filter_by(action='archive.ocr.review').count())

    def test_replacement_during_ocr_cannot_attach_text_to_new_scan(self):
        self.queue()
        def recognize(data, profile):
            self.assertEqual(self.data, data)
            self.replace()
            return 'old scan text', 'fixture', None
        self.assertTrue(process_one(self.fixture.Session, recognize))
        self.assertEqual('obsolete', self.current().status)
        self.assertIsNone(self.current().raw_text)
        self.assertTrue(self.queue(2))
        self.assertTrue(self.finish('new scan text'))
        self.assertEqual('new scan text', self.current(2).raw_text)
        self.assertEqual('obsolete', self.current(1).status)
        with self.assertRaises(ValueError):
            review_ocr(self.db, self.fixture.admin_id, self.source_id, self.page_id, 1, 'stale')

    def test_worker_failure_retry_and_expired_lease(self):
        self.queue()
        self.finish('')
        self.assertEqual(('failed','engine_failed'), (self.current().status,self.current().error_code))
        self.assertTrue(self.queue())
        lease = _take(self.fixture.Session)
        self.assertIsNotNone(lease)
        self.assertFalse(self.finish())
        job = self.current()
        job.lease_until = datetime.utcnow() - timedelta(seconds=1)
        self.db.commit()
        self.assertTrue(self.finish('recovered'))
        self.assertEqual('recovered', self.current().raw_text)

    def test_late_worker_cannot_overwrite_reclaimed_lease(self):
        self.queue()
        def late(_, profile):
            job = self.current()
            job.lease_until = datetime.utcnow() - timedelta(seconds=1)
            self.db.commit()
            self.assertTrue(self.finish('new worker'))
            return 'late worker','fixture', None
        self.assertFalse(process_one(self.fixture.Session, late))
        self.assertEqual('new worker', self.current().raw_text)
        self.assertEqual(2, self.current().attempts)

    def test_manual_failure_form_version_provenance_fragments_and_private_search(self):
        self.queue()
        self.assertTrue(self.finish(''))
        job = self.current()
        self.assertEqual(('failed','engine_failed',1,1),(job.status,job.error_code,job.attempts,job.queue_generation))
        details = self.fixture._url('admin.archive_ocr', source_id=self.source_id,page_id=self.page_id)
        form = {'action':'manual_review','revision':1,'review_version':0,'queue_generation':1,
                'transcription':'Ѳеодоръ manual-private','reason':'Сверено по оригиналу'}
        self.assertIn('Ввести транскрипцию вручную'.encode(),self.client.get(details).data)
        self.fixture._login_as(self.fixture.editor_id)
        self.assertNotEqual(200,self.client.get(details).status_code)
        self.assertNotEqual(200,self.client.post(details,data=form).status_code)
        self.assertEqual('failed',self.current().status)
        self.fixture._login_as(self.fixture.admin_id)
        self.client.post(details,data={**form,'reason':''})
        self.assertEqual('failed',self.current().status)
        self.client.post(details,data={**form,'action':'review'})
        self.assertEqual('failed',self.current().status)
        self.client.post(details,data={'action':'queue','revision':1,'queue_generation':1})
        self.assertEqual(('queued',2),(self.current().status,self.current().queue_generation))
        self.client.post(details,data=form)
        self.assertEqual('queued',self.current().status)
        self.finish('')
        self.assertEqual(('failed',2),(self.current().status,self.current().queue_generation))
        self.client.post(details,data=form) # ABA: failed again, but the form is from generation 1.
        self.client.post(details,data={'action':'queue','revision':1,'queue_generation':1})
        self.assertEqual(('failed',2),(self.current().status,self.current().queue_generation))
        self.assertEqual(0,self.db.query(ArchiveOCRReview).count())
        self.assertEqual(302,self.client.post(details,data={**form,'queue_generation':2}).status_code)
        job=self.current()
        self.assertEqual(('reviewed',None,None,'engine_failed',1,2,1),
                         (job.status,job.raw_text,job.engine,job.error_code,job.attempts,job.queue_generation,job.review_version))
        self.assertTrue(job.manual_transcription)
        self.assertEqual('феодор manual-private',job.normalized_text)
        self.assertFalse(self.db.get(ArchivePage,self.page_id).is_public)
        snapshot=self.db.get(ArchiveOCRReview,(self.page_id,1,1))
        self.assertEqual('Ѳеодоръ manual-private',snapshot.text)
        self.assertIn('Ручной ввод после ошибки OCR',snapshot.reason)
        self.assertEqual(self.fixture.admin_id,snapshot.reviewed_by)
        audit=self.db.query(UserActivity).filter_by(action='archive.ocr.review').one()
        self.assertEqual('manual',audit.changes['origin'])
        self.assertEqual('engine_failed',audit.changes['engine_error'])
        self.assertNotIn('manual-private',str(audit.changes))
        self.client.post(details,data={**form,'queue_generation':2})
        self.assertEqual(1,self.db.query(ArchiveOCRReview).count())
        self.assertFalse(self.queue())
        self.assertFalse(self.finish())
        page=self.client.get(details)
        self.assertIn('Источник транскрипции: ручной ввод по оригиналу'.encode(),page.data)
        self.assertNotIn('Исходный результат OCR (без исправлений)'.encode(),page.data)
        self.assertIn('no-store',page.headers['Cache-Control'])
        listing=self.fixture._url('admin.archive_source_pages',source_id=self.source_id)
        self.assertIn(details.encode(),self.client.get(listing,query_string={'ocr_q':'Феодор'}).data)
        self.assertTrue(save_fragment(self.db,self.fixture.admin_id,self.source_id,self.page_id,1,1,
                                     x=1,y=1,width=4,height=4,quote='Ѳеодоръ'))
        self.db.commit()
        self.assertTrue(review_ocr(self.db,self.fixture.admin_id,self.source_id,self.page_id,1,
                                   'Ѳеодоръ уточнено',expected_version=1,reason='Уточнение'))
        self.db.commit()
        self.assertTrue(self.current().manual_transcription)
        self.assertEqual('Ѳеодоръ manual-private',self.db.get(ArchiveOCRReview,(self.page_id,1,1)).text)
        self.assertEqual(1,self.db.query(ArchiveOCRFragment).count())
        self.replace()
        with self.assertRaises(ValueError):
            review_ocr(self.db,self.fixture.admin_id,self.source_id,self.page_id,1,'Старая форма',
                       manual=True,expected_generation=2,reason='Сверено')
        self.db.rollback()
        self.assertIsNone(self.current(2))

    def test_manual_confirmation_rejects_running_corrupt_and_wrong_source(self):
        self.queue()
        self.assertIsNotNone(_take(self.fixture.Session))
        args=(self.db,self.fixture.admin_id,self.source_id,self.page_id,1,'Ручная проверка')
        with self.assertRaises(ValueError):
            review_ocr(*args,manual=True,expected_generation=1,reason='Сверено')
        self.db.rollback()
        job=self.current();job.status='failed';job.error_code='scan_changed';job.lease_token=job.lease_until=None
        self.db.commit()
        with self.assertRaises(ValueError):
            review_ocr(*args,manual=True,expected_generation=1,reason='Сверено')
        self.db.rollback()
        job=self.current();job.error_code='engine_failed';self.db.get(ArchivePage,self.page_id).scan_data=sample_scan('blue')
        self.db.commit()
        with self.assertRaises(ValueError):
            review_ocr(*args,manual=True,expected_generation=1,reason='Сверено')
        self.db.rollback()
        self.assertEqual(0,self.db.query(ArchiveOCRReview).count())


    def test_explicit_profile_route_retry_unicode_and_missing_model(self):
        details = self.fixture._url('admin.archive_ocr', source_id=self.source_id,page_id=self.page_id)
        for key in PROFILES:
            self.assertIn(('value="'+key+'"').encode(),self.client.get(details).data)
        self.client.post(details,data={'action':'queue','revision':1,'ocr_profile':'--psm 13'})
        self.assertIsNone(self.current())
        self.client.post(details,data={'action':'queue','revision':1,'ocr_profile':'old-slavonic'})
        self.assertEqual('old-slavonic',self.current().ocr_profile)
        self.assertTrue(process_one(self.fixture.Session))
        self.assertEqual(('failed','profile_unsupported'),(self.current().status,self.current().error_code))
        self.assertIn('Ввести транскрипцию вручную'.encode(),self.client.get(details).data)
        self.client.post(details,data={'action':'queue','revision':1,'queue_generation':1,'ocr_profile':'cu'})
        self.assertEqual(('cu',2),(self.current().ocr_profile,self.current().queue_generation))
        with patch.dict(os.environ, {'ARCHIVE_OCR_CU_SHA256':'','ARCHIVE_OCR_LANGUAGE':'eng'}):
            self.assertTrue(process_one(self.fixture.Session))
        self.assertEqual(('failed','model_unverified','cu'),(self.current().status,self.current().error_code,self.current().ocr_profile))
        self.client.post(details,data={'action':'queue','revision':1,'queue_generation':2,'ocr_profile':'grc'})
        marker='Ἐν ἀρχῇ, б҃ъ, ѣ ѧ'
        provenance={'profile':'grc','model_sha256':{'grc':'0'*64},'model_release':'fixture','engine_version':'fixture'}
        def run(data, profile):
            self.assertEqual('grc', profile)
            return marker, 'fixture', provenance
        with patch.dict(os.environ, {'ARCHIVE_OCR_LANGUAGE':'rus'}):
            self.assertTrue(process_one(self.fixture.Session,run))
        self.assertEqual((marker,provenance),(self.current().raw_text,self.current().model_provenance))
        self.assertTrue(review_ocr(self.db,self.fixture.admin_id,self.source_id,self.page_id,1,marker))
        self.db.commit()
        self.assertEqual(marker,self.db.get(ArchiveOCRReview,(self.page_id,1,1)).text)
        self.assertTrue(save_fragment(self.db,self.fixture.admin_id,self.source_id,self.page_id,1,1,
                                     x=1,y=1,width=4,height=4,quote='б҃ъ'))
        self.db.commit()
        self.assertFalse(request_ocr(self.db,self.fixture.admin_id,self.source_id,self.page_id,1,profile='rus'))
        self.assertEqual('grc', self.current().ocr_profile)

    def test_partial_model_load_with_success_exit_cannot_save_provenance(self):
        details = self.fixture._url('admin.archive_ocr', source_id=self.source_id,page_id=self.page_id)
        self.client.post(details,data={'action':'queue','revision':1,'ocr_profile':'rus+eng'})
        hashes={'rus':'0'*64,'eng':'1'*64}
        provenance={'profile':'rus+eng','model_sha256':hashes,'engine_version':'fixture','model_release':'fixture'}
        # Tesseract can return code 0 and a nonempty result using just eng,
        # though both named files existed and were hashed during setup.
        with patch('services.archive_ocr_profiles.setup_profile',return_value=(Path('/synthetic'),provenance)), \
                patch('services.archive_ocr_profiles._run',return_value=CompletedProcess(
                    [],0,b'PARTIAL TEXT',b"Failed loading language 'rus'\nEstimating resolution as 502\n")) as run:
            self.assertTrue(process_one(self.fixture.Session))
        self.assertEqual('rus+eng',self.current().ocr_profile)
        self.assertEqual(('failed','engine_failed'),(self.current().status,self.current().error_code))
        self.assertIsNone(self.current().raw_text)
        self.assertIsNone(self.current().engine)
        self.assertIsNone(self.current().model_provenance)
        self.assertEqual(PIPE,run.call_args.kwargs['stderr'])
        result=self.client.get(details)
        self.assertIn('Ввести транскрипцию вручную'.encode(),result.data)
        self.assertNotIn(b'PARTIAL TEXT',result.data)
        self.assertNotIn(b'Failed loading language',result.data)
        self.assertTrue(review_ocr(self.db,self.fixture.admin_id,self.source_id,self.page_id,1,
                                   'Сверено по оригиналу',manual=True,expected_generation=1,reason='Сверено'))
        self.db.commit()
        self.assertTrue(self.current().manual_transcription)
        self.assertIsNone(self.current().raw_text)
        self.assertIsNone(self.current().model_provenance)

    def test_old_queued_profile_adopted_at_first_lease(self):
        self.queue()
        job=self.current();job.ocr_profile=None;self.db.commit()
        with patch.dict(os.environ,{'ARCHIVE_OCR_LANGUAGE':'lat'}):
            self.assertTrue(self.finish())
        self.assertEqual('lat',self.current().ocr_profile)
        self.assertIsNone(self.current().model_provenance)

    def test_request_rechecks_source_and_admin_role(self):
        with self.assertRaises(PermissionError):
            request_ocr(self.db, self.fixture.editor_id, self.source_id, self.page_id, 1)
        self.db.rollback()
        with self.assertRaises(ValueError):
            request_ocr(self.db, self.fixture.admin_id, self.source_id+1, self.page_id, 1)
        self.assertIsNone(self.current())


class ArchiveOCRTextTests(unittest.TestCase):
    def test_old_orthography_normalization(self):
        self.assertEqual('феодор и место, мир, ель', normalize_transcription('Ѳеодоръ\n і мѣсто, міръ, Ёль'))
        self.assertEqual('объезд', normalize_transcription('объездъ'))

    @unittest.skipUnless(shutil.which('tesseract'), 'Tesseract not installed')
    def test_real_engine_synthetic_english_only(self):
        font_path = '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'
        image = Image.new('RGB',(800,160),'white')
        ImageDraw.Draw(image).text((25,35),'ARCHIVE TEST 1910',font=ImageFont.truetype(font_path,52),fill='black')
        data = BytesIO()
        image.save(data, 'PNG')
        text, engine, provenance = recognize_scan(data.getvalue(), 'eng')
        self.assertIn('ARCHIVE TEST 1910', text)
        self.assertEqual('tesseract/eng',engine)
        self.assertEqual('eng',provenance['profile'])
        self.assertRegex(provenance['model_sha256']['eng'],r'^[0-9a-f]{64}$')

    def test_profiles_require_models_and_verified_hashes(self):
        with TemporaryDirectory() as tmp, patch('services.archive_ocr_profiles._data_dir',return_value=Path(tmp)):
            with self.assertRaisesRegex(ProfileUnavailable,'model_missing'):
                setup_profile('lat')
            with self.assertRaisesRegex(ProfileUnavailable,'profile_unsupported'):
                setup_profile('old-slavonic')
            model=Path(tmp)/'cu.traineddata';model.write_bytes(b'fixture')
            with patch.dict(os.environ,{'ARCHIVE_OCR_CU_SHA256':sha256(b'fixture').hexdigest()}):
                with self.assertRaisesRegex(ProfileUnavailable,'model_unverified'):
                    setup_profile('cu')
            with self.assertRaises(ValueError):
                setup_profile('../../eng')

    @unittest.skipUnless(shutil.which('tesseract'), 'Tesseract not installed')
    def test_real_mixed_profile_rejects_missing_and_corrupt_file(self):
        # Only temporary copies. A nonempty invalid file is hashable, and
        # some Tesseract versions nevertheless return 0 with partial text.
        directory,_=setup_profile('eng')
        image=Image.new('RGB',(800,160),'white')
        ImageDraw.Draw(image).text((25,35),'ARCHIVE TEST 1910',
            font=ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',52),fill='black')
        data=BytesIO();image.save(data,'PNG')
        with TemporaryDirectory() as tmp:
            model=Path(tmp)/'rus.traineddata'
            shutil.copyfile(directory/'eng.traineddata',Path(tmp)/'eng.traineddata')
            with patch.dict(os.environ,{'TESSDATA_PREFIX':tmp}):
                with self.assertRaisesRegex(ProfileUnavailable,'model_missing'):
                    recognize_scan(data.getvalue(),'rus+eng')
                model.write_bytes(b'corrupt nonempty fixture')
                with self.assertRaisesRegex(ProfileUnavailable,'engine_failed'):
                    recognize_scan(data.getvalue(),'rus+eng')
                # Normal diagnostics (e.g. resolution estimation) are not
                # a language-load failure for the valid selected model.
                text,engine,provenance=recognize_scan(data.getvalue(),'eng')
                self.assertIn('ARCHIVE TEST 1910',text)
                self.assertEqual('tesseract/eng',engine)
                self.assertEqual({'eng'},set(provenance['model_sha256']))
                if (directory/'rus.traineddata').is_file():
                    shutil.copyfile(directory/'rus.traineddata',model)
                    text,engine,provenance=recognize_scan(data.getvalue(),'rus+eng')
                    self.assertTrue(text.strip())
                    self.assertEqual('tesseract/rus+eng',engine)
                    self.assertEqual({'rus','eng'},set(provenance['model_sha256']))
                elif os.getenv('REQUIRE_OCR_MODELS')=='1':
                    self.fail('Official model missing: rus')

    def test_real_official_language_profiles_when_installed(self):
        # CI installs the official language packages. This is a routing/Unicode
        # smoke on synthetic print, not a quality evaluation on archival scans.
        samples={'rus':'АРХИВ РОССИИ 1910','lat':'ARCHIVUM LATINUM 1910',
                 'ell':'ΑΡΧΕΙΟ ΕΛΛΑΔΟΣ 1910','grc':'Ἐν ἀρχῇ ἦν ὁ λόγος'}
        for language, sample in samples.items():
            with self.subTest(language=language):
                try:
                    setup_profile(language)
                except (ProfileUnavailable, FileNotFoundError):
                    if os.getenv('REQUIRE_OCR_MODELS') == '1':
                        self.fail('Official model missing: '+language)
                    continue
                image=Image.new('RGB',(1400,240),'white')
                ImageDraw.Draw(image).text((40,60),sample,
                    font=ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',64),fill='black')
                data=BytesIO();image.save(data,'PNG')
                raw,engine,provenance=recognize_scan(data.getvalue(),language)
                self.assertTrue(raw.strip())
                self.assertEqual('tesseract/'+language,engine)
                self.assertEqual(language,provenance['profile'])
                self.assertRegex(provenance['model_sha256'][language],r'^[0-9a-f]{64}$')
