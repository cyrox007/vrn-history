"""Public-only reading snapshot, manifest and explicit service-worker scope."""
import unittest
from components.models import Article
import test_public_routes_runtime as fixtures
from views.public.offline import MAX_BYTES,TTL_MS


class OfflinePwaTests(unittest.TestCase):
    def setUp(self):
        self.fx=fixtures.PublicRouteRuntimeTests();self.fx.setUpClass();self.fx.setUp();self.addCleanup(self.fx.tearDown);self.db=self.fx.db
    def get(self,path):return self.fx._get(path)
    def test_public_snapshot_no_hidden_data_and_revocation(self):
        aid=self.fx.article.id;slug=self.fx.article.slug
        article=self.db.get(Article,aid);article.content='<h2>Заголовок</h2><p>Первый <em>абзац</em>.</p><script>SECRET_SCRIPT</script><div hidden>SECRET_HIDDEN</div><div style="display:none">SECRET_STYLE</div><p>Второй абзац.</p>';self.db.commit()
        path='/offline/v1/articles/'+slug
        response=self.get(path);self.assertEqual(200,response.status_code);self.assertEqual('no-store',response.headers['Cache-Control']);self.assertEqual('v1',response.headers['X-Offline-Public-Snapshot'])
        data=response.json;self.assertEqual('vrn-public-text-v1',data['schema']);self.assertEqual(TTL_MS,data['expires_at']-data['issued_at'])
        self.assertIn('Первый абзац.',data['text']);self.assertIn('\n\nВторой абзац.',data['text']);self.assertNotIn('SECRET',str(data));self.assertNotIn('author@example',str(data));self.assertEqual('/article/'+slug,data['url'])
        self.assertEqual(404,self.get('/offline/v1/articles/'+self.fx.draft.slug).status_code)
        self.assertEqual(400,self.get(path+'?foo=1').status_code)
        self.db.get(Article,aid).content='a'*(MAX_BYTES+1);self.db.commit();self.assertEqual(413,self.get(path).status_code)
        self.db.get(Article,aid).status='draft';self.db.commit();self.assertEqual(404,self.get(path).status_code)
    def test_manifest_and_shell_are_only_static_public_assets(self):
        shell=self.get('/offline/');self.assertEqual(200,shell.status_code);self.assertNotIn(b'metrika',shell.data);self.assertNotIn(b'admin-session',shell.data)
        worker=self.get('/offline/sw.js');self.assertEqual(200,worker.status_code);self.assertEqual('/',worker.headers['Service-Worker-Allowed']);self.assertEqual('no-store',worker.headers['Cache-Control'])
        self.assertIn(b'/offline/',worker.data);self.assertNotIn(b'/offline/v1/articles',worker.data)
        m=self.get('/static/icons/site.webmanifest');self.assertEqual(200,m.status_code)
        import json
        manifest=json.loads(m.data);self.assertEqual('/offline/',manifest['start_url']);self.assertEqual('standalone',manifest['display'])
        for icon in manifest['icons']:
            response=self.get(icon['src']);self.assertEqual(200,response.status_code);response.close()
        worker.close();m.close()
