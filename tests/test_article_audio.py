"""A15 synthetic non-musical audio: validation, exact revision, rights and byte serving."""
from hashlib import sha256
from io import BytesIO
from datetime import datetime
import subprocess
import unittest
from unittest.mock import patch
import wave
from werkzeug.datastructures import FileStorage
from sqlalchemy import select
from components.models import Article,ArticleNarration,User,UserActivity
from services.article_audio import audio_info,binding,AudioUnavailable,public_media,public_media_slice
from setting import config
import test_admin_runtime_routes as admin_routes


def synthetic_wav(seconds=1):
    out=BytesIO()
    with wave.open(out,'wb') as writer:
        writer.setnchannels(1);writer.setsampwidth(2);writer.setframerate(8000)
        # Silence, not musical or borrowed recording.
        writer.writeframes(b'\x00\x00'*int(8000*seconds))
    return out.getvalue()


def file(data,name='fixture.wav',mime='audio/wav'):
    return FileStorage(stream=BytesIO(data),filename=name,content_type=mime)


class AudioValidationTests(unittest.TestCase):
    def test_wav_validation_metadata_stripping_and_bounds(self):
        data=synthetic_wav()
        checked=audio_info(file(data+b'PRIVATE_SUFFIX'))
        self.assertEqual(checked['audio_data'],data)
        self.assertEqual(checked['sha256'],sha256(data).hexdigest())
        self.assertEqual(checked['duration_ms'],1000)
        for bad in (b'',b'RIFF-invalid',data[:100],synthetic_wav(0.01)):
            with self.subTest(data=len(bad)),self.assertRaises(ValueError):audio_info(file(bad))
        with self.assertRaises(ValueError):audio_info(file(data,'fixture.wav','text/html'))
        with self.assertRaises(ValueError):audio_info(file(data,'fixture.mp3','audio/wav'))
        with patch('services.article_audio.MAX_AUDIO_BYTES',100),self.assertRaises(ValueError):audio_info(file(data))

    def test_mp3_real_decode_and_metadata_removal(self):
        # Explicit system tool installed in CI. Synthetic silence only, not a protected recording.
        raw=subprocess.run([config.ARTICLE_AUDIO_FFMPEG,'-nostdin','-hide_banner','-loglevel','error','-f','wav','-i','pipe:0','-ac','1','-ar','16000','-c:a','libmp3lame','-b:a','32k','-metadata','title=PRIVATE_METADATA','-f','mp3','pipe:1'],input=synthetic_wav(1),capture_output=True,check=True,timeout=10).stdout
        self.assertIn(b'PRIVATE_METADATA',raw)
        normalized=audio_info(file(raw,'fixture.mp3','audio/mpeg'))
        self.assertEqual(normalized['media_type'],'audio/mpeg')
        self.assertNotIn(b'PRIVATE_METADATA',normalized['audio_data'])
        self.assertGreaterEqual(normalized['duration_ms'],900)
        self.assertLessEqual(normalized['duration_ms'],1200)
        for data in (b'ID3invalid',raw[:30],synthetic_wav()):
            with self.subTest(data=len(data)),self.assertRaises(ValueError):audio_info(file(data,'fixture.mp3','audio/mpeg'))
        with patch.object(config,'ARTICLE_AUDIO_FFMPEG','/does-not-exist-a15-ffmpeg'),self.assertRaises(AudioUnavailable):audio_info(file(raw,'fixture.mp3','audio/mpeg'))


class AudioRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):admin_routes.AdminRuntimeRouteTests.setUpClass()
    def setUp(self):
        self.fixture=admin_routes.AdminRuntimeRouteTests();self.fixture.setUp()
        self.db=self.fixture.db;self.client=self.fixture.client;self.app=self.fixture.app
        self.app.config['ARTICLE_AUDIO_ENABLED']=True
        self.article=self.fixture._fresh(Article,self.fixture.article_id);self.article.author_id=self.fixture.editor_id;self.article.category.slug='audio-fixture';self.db.commit()
        foreign=User(username='foreign-editor',email='foreign-audio@example.test',hash_password='unused',role='editor')
        researcher=User(username='audio-researcher',email='researcher-audio@example.test',hash_password='unused',role='researcher')
        self.db.add_all([foreign,researcher]);self.db.commit();self.foreign=foreign.id;self.researcher=researcher.id
        self.admin_url=self.fixture._url('admin.article_audio',article_id=self.article.id)
        self.public_url=self.fixture._url('public.article_detail_with_category',category_slug='audio-fixture',article_slug=self.article.slug)
        self.anonymous=self.app.test_client();self.data=synthetic_wav()
    def tearDown(self):
        self.app.config['ARTICLE_AUDIO_ENABLED']=False
        self.fixture.tearDown()
    def row(self):
        self.db.expire_all();return self.db.scalar(select(ArticleNarration).order_by(ArticleNarration.id.desc()).limit(1))
    def digest(self):return binding(self.fixture._fresh(Article,self.fixture.article_id))
    def upload(self,*,pending=0,digest=None,rights='yes',data=None):
        return self.client.post(self.admin_url,data={'operation':'upload','expected_pending':str(pending),'current_digest':digest if digest is not None else self.digest(),'rights_confirmed':rights,'audio':(BytesIO(self.data if data is None else data),'fixture.wav')})
    def decision(self,row,operation,*,expected=None,confirmed='yes',digest=None):
        return self.client.post(self.admin_url,data={'operation':operation,'narration_id':row.id,'expected_state':expected or row.state,'current_digest':digest or self.digest(),'review_confirmed':confirmed})
    def media(self,row):return self.fixture._url('public.article_audio_media',article_slug='old-article',narration_id=row if isinstance(row,int) else row.id)
    def preview(self,row):return self.fixture._url('admin.article_audio_preview',article_id=self.fixture.article_id,narration_id=row.id)
    def test_editor_private_then_admin_public_range_and_withdrawal(self):
        self.fixture._login_as(self.foreign);self.assertEqual(self.client.get(self.admin_url).status_code,404)
        self.fixture._login_as(self.researcher);self.assertEqual(self.client.get(self.admin_url).status_code,403)
        self.fixture._login_as(self.fixture.editor_id)
        self.assertEqual(self.client.get(self.admin_url).status_code,200)
        self.assertEqual(self.upload(rights='').status_code,302);self.assertIsNone(self.row())
        self.assertEqual(self.upload(data=b'not audio').status_code,302);self.assertIsNone(self.row())
        self.assertEqual(self.upload().status_code,302);row=self.row();rid=row.id
        self.assertEqual(row.state,'pending');self.assertEqual(row.sha256,sha256(self.data).hexdigest())
        self.assertEqual(self.client.get(self.preview(row)).data,self.data)
        self.assertEqual(self.anonymous.get(self.media(row)).status_code,404)
        self.assertNotIn(b'\"article__audio\"',self.anonymous.get(self.public_url).data)
        self.assertEqual(self.anonymous.get(self.preview(row)).status_code,302)
        self.fixture._login_as(self.foreign);self.assertEqual(self.client.get(self.preview(row)).status_code,404)
        self.fixture._login_as(self.fixture.editor_id);self.assertEqual(self.decision(row,'approve').status_code,403)
        self.fixture._login_as(self.fixture.admin_id)
        self.assertEqual(self.decision(row,'approve',confirmed='').status_code,302);self.assertEqual(self.row().state,'pending')
        self.assertEqual(self.decision(row,'approve').status_code,302);row=self.row();self.assertEqual(row.state,'published')
        public=self.anonymous.get(self.public_url);self.assertEqual(public.status_code,200);self.assertIn(self.media(row).encode(),public.data);self.assertIn(b'preload="none"',public.data)
        response=self.anonymous.get(self.media(row));self.assertEqual(response.data,self.data);self.assertEqual(response.mimetype,'audio/wav');self.assertIn('no-store',response.headers['Cache-Control']);self.assertEqual(response.headers['Accept-Ranges'],'bytes')
        response=self.anonymous.get(self.media(row),headers={'Range':'bytes=10-29'});self.assertEqual(response.status_code,206);self.assertEqual(response.data,self.data[10:30]);self.assertEqual(response.headers['Content-Range'],f'bytes 10-29/{len(self.data)}')
        self.assertEqual(self.anonymous.get(self.media(row),headers={'Range':'bytes=-10'}).data,self.data[-10:])
        self.assertEqual(self.anonymous.get(self.media(row),headers={'Range':'bytes=20-'}).data,self.data[20:])
        for value in ('bytes=999999-','bytes=10-2','bytes=1-2,4-5','bytes=-0','invalid'):
            response=self.anonymous.get(self.media(row),headers={'Range':value});self.assertEqual(response.status_code,416);self.assertEqual(response.headers['Content-Range'],f'bytes */{len(self.data)}')
        head=self.anonymous.head(self.media(row),headers={'Range':'bytes=10-29'});self.assertEqual(head.status_code,200);self.assertEqual(head.data,b'');self.assertEqual(head.headers['Content-Length'],str(len(self.data)))
        self.assertEqual(self.anonymous.get(self.media(row),headers={'Range':'bytes=10-29','If-Range':'"wrong"'}).data,self.data)
        self.fixture._login_as(self.fixture.editor_id);self.assertEqual(self.decision(row,'withdraw').status_code,302)
        row=self.row();self.assertEqual(row.state,'withdrawn');self.assertIsNone(row.audio_data);self.assertEqual(self.anonymous.get(self.media(row)).status_code,404)
        self.assertNotIn(b'\"article__audio\"',self.anonymous.get(self.public_url).data)
        audit=self.db.scalars(select(UserActivity).where(UserActivity.entity_type=='article_narration').order_by(UserActivity.id)).all()
        self.assertEqual([x.action for x in audit],['article.audio.upload','article.audio.approve','article.audio.withdrawn'])
        self.assertEqual(self.fixture._fresh(Article,self.fixture.article_id).content,'<p>Исходный текст статьи</p>')
    def test_exact_revision_and_pending_replacement(self):
        self.fixture._login_as(self.fixture.editor_id);self.upload();first=self.row();first_id=first.id
        self.fixture._login_as(self.fixture.admin_id);self.decision(first,'approve');first=self.row()
        self.fixture._login_as(self.fixture.editor_id);self.upload();candidate=self.row();candidate_id=candidate.id
        self.assertEqual(self.anonymous.get(self.media(first_id)).status_code,200)
        self.assertEqual(self.upload(pending=0).status_code,302);self.assertEqual(self.row().id,candidate_id)
        self.assertEqual(self.upload(pending=candidate_id).status_code,302);self.assertEqual(self.row().id,candidate_id)
        self.assertEqual(self.upload(pending=candidate_id,data=synthetic_wav(1.2)).status_code,302);replacement=self.row();replacement_id=replacement.id
        self.assertEqual(self.db.get(ArticleNarration,candidate_id).state,'replaced');self.assertIsNone(self.db.get(ArticleNarration,candidate_id).audio_data)
        original=self.digest();article=self.fixture._fresh(Article,self.fixture.article_id)
        # Simulate a missed timestamp update as well as an ordinary edit.
        self.db.execute(Article.__table__.update().where(Article.id==article.id).values(content='<p>Другая редакция без смены времени</p>',updated_at=article.updated_at));self.db.commit()
        self.assertNotEqual(self.digest(),original);self.assertEqual(self.anonymous.get(self.media(first_id)).status_code,404)
        self.fixture._login_as(self.fixture.admin_id);self.assertEqual(self.decision(self.row(),'approve',digest=original).status_code,302);self.assertEqual(self.row().state,'pending')
        self.fixture._login_as(self.fixture.editor_id);self.upload(pending=replacement_id,digest=original);self.assertEqual(self.row().id,replacement_id)
        self.upload(pending=replacement_id);current=self.row();self.fixture._login_as(self.fixture.admin_id);self.decision(current,'approve');current=self.row();current_id=current.id
        self.assertEqual(current.state,'published');self.assertEqual(self.db.get(ArticleNarration,first_id).state,'replaced');self.assertIsNone(self.db.get(ArticleNarration,first_id).audio_data)
        self.assertEqual(self.anonymous.get(self.media(current_id)).status_code,200)
        article=self.fixture._fresh(Article,self.fixture.article_id);article.status='draft';self.db.commit()
        self.assertEqual(self.anonymous.get(self.media(current_id)).status_code,404)
    def test_disabled_gate_and_csrf(self):
        self.app.config['ARTICLE_AUDIO_ENABLED']=False
        self.assertEqual(self.client.get(self.admin_url).status_code,404)
        self.assertEqual(self.client.post(self.admin_url,data={'operation':'upload'}).status_code,404)
        self.app.config['ARTICLE_AUDIO_ENABLED']=True;self.app.config['WTF_CSRF_ENABLED']=True
        try:self.assertEqual(self.upload().status_code,400)
        finally:self.app.config['WTF_CSRF_ENABLED']=False
