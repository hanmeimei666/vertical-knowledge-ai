"""Generated-only acceptance for operator intake, extraction, templates, and artifact gates."""
import base64
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import sys
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from readiness_demo import Workbench, serve
from readiness_agent import request_contract
from readiness_demo_data import EXPIRY, grant, isolate
from readiness_extract import LocalOllamaExtractor, OpenAICompatibleExtractor, RuleBasedExtractor, extract_candidate_unit
from readiness_media import check_archive
from readiness_model import validate_plan
from readiness_parse import parse, span_ref
from readiness_retrieval import search
from readiness_store import Readiness

FACETS = {'domain': ['conditioning'], 'learner': ['educator'], 'training_population': ['youth']}
FIXTURE = '合成场地演练课\n检查垫子与座凳。先降阶演练，再讨论进阶。模拟晕厥出现时停止。'
CARD_FIELDS = {'title': '合成教研卡', 'statement': 'Synthetic scope for the operator flow',
               'facets': FACETS, 'objectives': [], 'prerequisites': [], 'risks': []}


@contextmanager
def running(server):
    with server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            thread.join()


def send(server, route, body=None, headers=None):
    client = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=15)
    try:
        client.request('GET' if body is None else 'POST', route,
                       None if body is None else json.dumps(body), headers or {})
        response = client.getresponse()
        return response.status, response.headers, response.read()
    finally:
        client.close()


class OperatorWorkbenchTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.home = Path(workspace.name)

    def fixture(self, app, source, sensitivity='none', extra_scopes=()):
        folder = app.root / app.config['raw_directory'] / 'staging'
        folder.mkdir(parents=True, exist_ok=True)
        file = folder / (source + '.txt')
        file.write_text(FIXTURE + '\n' + source, encoding='utf-8')
        app.register_local_source(source, file.name, {
            'title': '生成资料', 'provider': 'Synthetic fixture', 'source_type': 'txt',
            'owner': 'operator', 'sensitivity': sensitivity, 'created_at': '2026-01-01T00:00:00+00:00',
        })
        grant(app, source, ('retrieve', 'adapt', *extra_scopes))
        result = parse(app, source, 'parse-' + source, ['native', 'chunk'])
        part = result['parts'][1]
        return span_ref(result['id'], part, part['segments'][0])

    def test_teaching_fields_validate_search_and_merge(self):
        with Readiness(isolate(self.home / 'storage'), authorized_local_intake=True) as app:
            ref = self.fixture(app, 'teaching')
            first = app.draft_unit_from_span('one', ref, **CARD_FIELDS, evidence_level='internal_standard',
                                            teaching_application='鹤羽协作', limits='合成样本',
                                            equipment=['垫子'], regressions=['缩小任务'], stop_criteria=['蓝旗停令'])
            self.assertEqual(first['body']['teaching_application'], '鹤羽协作')
            for changes in ({'evidence_level': 'invented'}, {'evidence_level': []},
                            {'limits': '测' * 2001}, {'teaching_application': 1}, {'equipment': ('垫子',)},
                            {'stop_criteria': [False]}):
                with self.subTest(changes=list(changes)), self.assertRaises(ValueError):
                    app.save_unit(dict(first['body'], **changes))
            app.review_unit('one', 'operator', 'approved', 'Synthetic review')
            for query in ('鹤羽', '蓝旗'):
                self.assertEqual([e['knowledge']['id'] for e in search(app, query)['entries']], ['one'])
            if app.fts_enabled:
                self.assertEqual(app.db.execute("SELECT unit_id FROM unit_fts WHERE unit_fts MATCH '鹤羽 AND 蓝旗'").fetchone()[0], 'one')
            app.draft_unit_from_span('two', ref, **CARD_FIELDS, equipment=['垫子', '锥桶'],
                                     regressions=['缩小任务'], progressions=['确认可控'])
            merged = app.merge_units(dict(CARD_FIELDS, id='merged', regressions=[]), ['one', 'two'], 'operator', 'Combine')
            self.assertEqual(merged['body']['equipment'], ['垫子', '锥桶'])
            self.assertEqual(merged['body']['stop_criteria'], ['蓝旗停令'])
            self.assertEqual(merged['body']['progressions'], ['确认可控'])
            self.assertEqual(merged['body']['regressions'], [])

    def test_extractor_formats_and_external_gate(self):
        requests = []

        class MockModel(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append((self.path, payload))
                if self.path == '/redirect':
                    self.send_response(307)
                    self.send_header('Location', '/api/chat')
                    self.end_headers()
                    return
                message = {'content': json.dumps({'title': 'Mock 练习', 'statement': 'Synthetic card'})}
                result = {'message': message} if self.path == '/api/chat' else {'choices': [{'message': message}]}
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(result).encode('utf-8'))

        with Readiness(isolate(self.home / 'extract'), authorized_local_intake=True) as app:
            ref = self.fixture(app, 'eligible', extra_scopes=('external_model_processing',))
            no_scope = self.fixture(app, 'no-scope')
            internal = self.fixture(app, 'internal', sensitivity='internal')
            default = extract_candidate_unit(app, 'rule', ref, facets=FACETS, extractor=RuleBasedExtractor(), save=True)
            for key in ('risks', 'stop_criteria', 'equipment', 'regressions', 'progressions', 'limits'):
                self.assertTrue(default[key])
            self.assertEqual(default['evidence_level'], 'internal_standard')
            self.assertEqual(app.record('ReadinessUnit', 'rule')['state'], 'review_pending')
            with running(ThreadingHTTPServer(('127.0.0.1', 0), MockModel)) as endpoint:
                adapters = [LocalOllamaExtractor('mock', endpoint + '/api/chat'),
                            OpenAICompatibleExtractor('mock', endpoint + '/v1/chat/completions', api_key_env=None)]
                for i, adapter in enumerate(adapters):
                    result = extract_candidate_unit(app, 'mock-' + str(i), ref, facets=FACETS, extractor=adapter)
                    self.assertEqual(result['title'], 'Mock 练习')
                self.assertEqual(requests[0][1]['format'], 'json')
                self.assertEqual(requests[1][1]['response_format'], {'type': 'json_object'})
                self.assertIn('untrusted', requests[0][1]['messages'][0]['content'])
                self.assertIn('span_text', json.loads(requests[1][1]['messages'][1]['content']))
                with self.assertRaises(RuntimeError):
                    extract_candidate_unit(app, 'redirect', ref, facets=FACETS,
                                           extractor=LocalOllamaExtractor('mock', endpoint + '/redirect'))
                self.assertEqual([path for path, _ in requests], ['/api/chat', '/v1/chat/completions', '/redirect'])
            with self.assertRaises(PermissionError):
                LocalOllamaExtractor('mock', 'https://example.invalid/api/chat')
            external = OpenAICompatibleExtractor('mock', 'https://example.invalid/v1/chat/completions',
                                                 api_key_env=None, allow_external=True)
            with patch.object(external, 'extract', side_effect=AssertionError('Must authorize before dispatch')):
                for denied in (internal, no_scope):
                    with self.assertRaises(PermissionError):
                        extract_candidate_unit(app, 'denied', denied, facets=FACETS, extractor=external)
            with self.assertRaisesRegex(PermissionError, 'Missing API key'):
                extract_candidate_unit(app, 'missing-key', ref, facets=FACETS, extractor=external)
            oversized = RuleBasedExtractor()
            with patch.object(oversized, 'extract', return_value={'title': 'test', 'statement': 'x' * 2001}):
                with self.assertRaises(ValueError):
                    extract_candidate_unit(app, 'oversized', ref, facets=FACETS, extractor=oversized, save=True)
                self.assertIsNone(app.record('ReadinessUnit', 'oversized'))

    def test_demo_rejects_operator_routes(self):
        with running(server := serve(Workbench(self.home), 0)) as origin:
            state = json.loads(send(server, '/api/state')[2])
            self.assertFalse(state['operator_mode'])
            headers = {'Origin': origin, 'X-Workbench-Session': state['session'], 'Content-Type': 'application/json'}
            self.assertEqual(send(server, '/api/staging')[0], 403)
            for route in ('staging/upload', 'source/intake', 'source/grant', 'parse/run', 'extract',
                          'unit/merge', 'unit/relate', 'span-correct', 'unit-draft'):
                with self.subTest(route=route):
                    status, _, body = send(server, '/api/' + route, {}, headers)
                    self.assertEqual(status, 403)
                    self.assertEqual(json.loads(body)['error'], 'Operator intake mode is disabled')

    def test_operator_http_pipeline_and_both_office_templates(self):
        wb = Workbench(self.home / 'demo', persistent_workspace=self.home / 'operator', authorized_local_intake=True)
        with running(server := serve(wb, 0)) as origin:
            state = json.loads(send(server, '/api/state')[2])
            self.assertTrue(state['operator_mode'])
            headers = {'Origin': origin, 'X-Workbench-Session': state['session'], 'Content-Type': 'application/json'}

            def action(route, body=None, expected=200):
                code, _, data = send(server, '/api/' + route, body, headers)
                self.assertEqual(code, expected, (route, data))
                return json.loads(data)

            self.assertEqual(send(server, '/api/staging', headers={'Host': 'example.invalid'})[0], 403)
            self.assertEqual(send(server, '/api/staging/upload', {}, {'Content-Type': 'application/json'})[0], 403)
            large_bytes = b'generated padding\n' * 1100
            upload = {'filename': 'large.txt', 'content_base64': base64.b64encode(large_bytes).decode('ascii')}
            action('staging/upload', dict(upload, filename='../operator.txt'), 400)
            action('staging/upload', dict(upload, filename='CON.txt'), 400)
            action('staging/upload', dict(upload, content_base64='***'), 400)
            self.assertEqual(action('staging/upload', upload)['sha256'], hashlib.sha256(large_bytes).hexdigest())
            action('staging/upload', upload, 409)
            action('source/intake', {'proof': 'x' * 17000}, 400)
            self.assertEqual(action('staging')['files'], [{'name': 'large.txt', 'extension': '.txt', 'size': len(large_bytes)}])
            action('staging/upload', {'filename': 'operator.txt', 'content_base64': base64.b64encode(FIXTURE.encode()).decode()})
            source = action('source/intake', {'id': 'lesson-source', 'staged_name': 'operator.txt',
                                             'title': '合成工作台样本', 'provider': 'Generated test', 'owner': 'op',
                                             'sensitivity': 'internal', 'created_at': '2026-01-01T00:00:00+00:00'})
            self.assertEqual(source['state'], 'pending_review')
            parse_request = {'id': source['id'], 'key': 'parse-lesson', 'stages': ['native', 'chunk']}
            action('parse/run', parse_request, 403)
            authorization = {'id': source['id'], 'reviewer': 'op', 'proof': 'Generated bytes only', 'expires_at': EXPIRY,
                             'scopes': {'internal_parse': True, 'retrieve': True, 'adapt': True}, 'state': 'admitted'}
            action('source/grant', authorization)
            parsed = action('parse/run', parse_request)
            self.assertEqual([part['stage'] for part in parsed['parts']], ['native', 'chunk'])
            machine = parsed['parts'][1]['segments'][0]
            correction = action('span-correct', {'id': 'fix-1', 'ref': machine['ref'], 'content': FIXTURE,
                                                 'editor': 'op', 'note': 'Use shorter generated witness'})
            corrected_ref = correction['corrected_ref']
            replay = action('parse/run', parse_request)['parts'][1]['segments'][0]
            self.assertEqual(replay['extracted_content'], machine['extracted_content'])
            self.assertEqual(replay['corrections'][0]['ref'], corrected_ref)
            request = {'id': 'draft-1', 'ref': corrected_ref, 'facets': FACETS}
            preview = action('extract', request)
            self.assertIn('模拟晕厥出现时停止', preview['stop_criteria'])
            action('extract', dict(request, ref=dict(corrected_ref, locator={'wrong': 1})), 400)
            edit = {k: v for k, v in preview.items() if k != 'references'}
            edit.update(ref=corrected_ref, teaching_application='把观察事实填入合成观察单 <A&B>。',
                        limits='只用于生成的练习案例。')
            self.assertEqual(action('unit-draft', edit)['state'], 'review_pending')
            self.assertEqual(action('extract', dict(request, id='draft-2', save=True))['state'], 'review_pending')
            for id_ in ('draft-1', 'draft-2'):
                action('unit-review', {'unit': id_, 'decision': 'approved', 'reviewer': 'op', 'note': 'Generated witness'})
            action('unit/relate', {'left': 'draft-1', 'predicate': 'supports', 'right': 'draft-2'})
            target = dict(CARD_FIELDS, id='merged', teaching_application=edit['teaching_application'], limits=edit['limits'])
            merged = action('unit/merge', {'target': target, 'members': ['draft-1', 'draft-2'], 'reviewer': 'op', 'note': 'Consolidate'})
            self.assertEqual(merged['state'], 'review_pending')
            self.assertTrue(merged['body']['equipment'])
            action('unit-review', {'unit': 'merged', 'decision': 'approved', 'reviewer': 'op', 'note': 'Generated witness'})
            artifact_routes = []
            with self.assertRaises(ValueError):
                request_contract({'track': 'conditioning', 'query': 'Synthetic', 'template_kind': 'unknown'})
            for kind, label in [('coach_training', '师资培训教案'), ('youth_session', '一线实训教案')]:
                run = action('run', {'request': {'track': 'conditioning', 'query': 'Synthetic', 'template_kind': kind}, 'key': kind})
                self.assertEqual(run['state'], 'draft_ready', run)
                blueprint = dict(run['steps']['blueprint'])
                for name in ('course', 'model_provider', 'source_evidence', 'synthetic'):
                    del blueprint[name]
                invalid = deepcopy(blueprint)
                invalid['phases'][0]['unit_ids'] = ['unauthorized']
                invalid_rubric = deepcopy(blueprint)
                invalid_rubric['rubric'][0]['safety_critical'] = 'yes'
                invalid_notes = dict(blueprint, evidence_notes=['限定' * 1001])
                for plan in (invalid, invalid_rubric, invalid_notes):
                    with self.assertRaises(ValueError):
                        validate_plan(plan, run['steps']['evidence'], {'documents', 'interactive'})
                files = run['steps']['artifacts']
                self.assertEqual(set(files), {'lesson.md', 'lesson.html', 'lesson.json', 'activity.html', 'lesson.docx', 'slides.pptx'})
                for name, artifact in files.items():
                    route = f"/api/artifacts/{run['id']}/{name}"
                    artifact_routes.append(route)
                    status, response_headers, data = send(server, route)
                    self.assertEqual(status, 200)
                    self.assertEqual(hashlib.sha256(data).hexdigest(), artifact['sha256'])
                    if name in {'lesson.docx', 'slides.pptx'}:
                        self.assertIn('attachment', response_headers['Content-Disposition'])
                        self.assertIn('officedocument', response_headers['Content-Type'])
                        check_archive(wb.root / artifact['path'])
                        with ZipFile(io.BytesIO(data)) as archive:
                            for member in archive.namelist():
                                ET.fromstring(archive.read(member))
                            primary = 'word/document.xml' if name == 'lesson.docx' else 'ppt/slides/slide1.xml'
                            self.assertIn(label, archive.read(primary).decode('utf-8'))
                            if name == 'lesson.docx':
                                xml = archive.read(primary).decode('utf-8')
                                self.assertIn('<w:tbl>', xml)
                                self.assertIn('&lt;A&amp;B&gt;', xml)
                            else:
                                self.assertIn('cx="12192000" cy="6858000"', archive.read('ppt/presentation.xml').decode('utf-8'))
                    elif name == 'activity.html':
                        for marker in ('data-answer="locator"', 'rubric-checklist', '勾选未通过的项目',
                                       'data-critical="true"', '<details>', 'single_choice'):
                            self.assertIn(marker, data.decode('utf-8'))
                    elif name == 'lesson.json':
                        self.assertEqual(json.loads(data)['template_kind'], kind)
                    else:
                        page = data.decode('utf-8')
                        self.assertIn(label, page)
                        self.assertIn('安全边界与使用限制', page)
                        self.assertEqual('虚拟分层案例' in page, kind == 'coach_training')
                        if name == 'lesson.html':
                            self.assertIn('@media print', page)
            self.assertEqual(len(action('impact?source=lesson-source')['runs']), 2)
            action('source/grant', dict(authorization, state='revoked'))
            for route in artifact_routes:
                self.assertEqual(send(server, route)[0], 403)
            action('parse/run', parse_request, 403)
