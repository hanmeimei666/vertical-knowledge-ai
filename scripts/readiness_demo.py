"""Loopback-only threaded workbench (synthetic demo by default; optional persistent operator workspace)."""
import argparse
import base64
import binascii
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path, PureWindowsPath
import re
import secrets
from threading import Lock
from urllib.parse import parse_qs, urlsplit
import uuid
import webbrowser

from pipeline import ROOT, inside, load
from platform_store import RELATIONS
from readiness_agent import artifact, ensure_current, produce, review
from readiness_demo_data import isolate, seed, evaluate
from readiness_extract import LocalOllamaExtractor, OpenAICompatibleExtractor, extract_candidate_unit
from readiness_media import ParserRegistry, SUFFIXES
from readiness_parse import correct_span, parse, span_ref
from readiness_retrieval import search
from readiness_store import EVIDENCE_LEVELS, PERMISSIONS, SOURCE_FIELDS, TEACHING_FIELDS, Readiness, sha256

STATIC = ROOT / 'demo/readiness'
COURSES = load(ROOT / 'config/course_tracks.json')
MEDIA = {'.png': 'image/png', '.wav': 'audio/wav', '.mp4': 'video/mp4', '.json': 'application/json',
         '.js': 'text/javascript', '.css': 'text/css', '.html': 'text/html', '.md': 'text/plain',
         '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
         '.pptx': 'application/vnd.openxmlformats-officedocument.presentationml.presentation'}
OPERATOR_POST = {
    '/api/staging/upload', '/api/source/intake', '/api/source/grant', '/api/parse/run', '/api/extract',
    '/api/unit/merge', '/api/unit/relate', '/api/span-correct', '/api/unit-draft',
}
EXTRACTION_MODES = {'ollama': LocalOllamaExtractor, 'openai-compatible': OpenAICompatibleExtractor}
STAGES = ParserRegistry().routes
UNIT_DRAFT_FIELDS = {'title', 'statement', 'facets', 'objectives', 'prerequisites', 'risks', *TEACHING_FIELDS}


def staged_filename(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= 150 or value != value.strip()
            or value.startswith('.') or '..' in value or re.search(r'[<>:"/\\|?*\x00-\x1f\x7f]', value)
            or PureWindowsPath(value).is_reserved() or Path(value).suffix.lower() not in SUFFIXES):
        raise ValueError('Invalid staged filename or format')
    return value


def staging_dir(app):
    raw = inside(app.root, app.config['raw_directory'])
    staging = raw / 'staging'
    if staging.is_symlink():
        raise PermissionError('Staging must be a local directory')
    return inside(raw, 'staging')


def upload_limit(app):
    limit = app.config.get('staging_upload_max_bytes', 10 * 1024**2)
    if type(limit) is not int or not 1 <= limit <= 50 * 1024**2:
        raise ValueError('Invalid staging_upload_max_bytes')
    return min(limit, app.max_file_size())


def check_fields(body, required, optional=()):
    if body.keys() - (required | set(optional)) or required - body.keys():
        raise ValueError('Invalid request fields')


def load_operator_parse(app, result):
    corrections = {}
    for row in app.records('SpanCorrection'):
        if row['body']['source'] == result['source'] and row['body']['revision'] == result['revision']:
            original = row['body']['machine_ref']
            corrections.setdefault((original['extraction'], original['segment']), []).append(row)
    for part in result['parts']:
        for segment in part['segments']:
            ref = span_ref(result['id'], part, segment)
            app.evidence_span(ref)
            segment['ref'] = ref
            segment['corrections'] = [
                {'ref': dict(ref, extraction=row['id'], layer='human'), 'text': row['body']['segments'][0]['extracted_content'],
                 'note': row['body']['note'], 'editor': row['body']['editor']}
                for row in corrections.get((ref['extraction'], ref['segment']), [])
            ]
    return result


def operator_action(app, route, body):
    if route == '/api/staging/upload':
        check_fields(body, {'filename', 'content_base64'})
        name = staged_filename(body['filename'])
        encoded = body['content_base64']
        limit = upload_limit(app)
        if not isinstance(encoded, str) or len(encoded) > 4 * ((limit + 2) // 3):
            raise ValueError('Upload content exceeds staging limit')
        try:
            content = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError('Invalid base64 upload content') from None
        if not 1 <= len(content) <= limit:
            raise ValueError('Upload content size outside staging limit')
        folder = staging_dir(app)
        folder.mkdir(parents=True, exist_ok=True)
        file = folder / name
        stream = file.open('xb')
        try:
            with stream:
                stream.write(content)
        except OSError:
            file.unlink(missing_ok=True)
            raise
        return {'staged_name': name, 'size': len(content), 'sha256': sha256(file)}
    if route == '/api/source/intake':
        check_fields(body, {'id', 'staged_name', *(SOURCE_FIELDS - {'source_type'})})
        name = staged_filename(body['staged_name'])
        staged = staging_dir(app) / name
        if staged.is_symlink() or not staged.is_file():
            raise ValueError('Select a staged file')
        if body['sensitivity'] not in app.sensitivity_policy():
            raise ValueError('Unknown sensitivity level')
        metadata = {k: body[k] for k in SOURCE_FIELDS if k != 'source_type'}
        return app.register_local_source(body['id'], name, dict(metadata, source_type=Path(name).suffix.lower()[1:]))
    if route == '/api/source/grant':
        check_fields(body, {'id', 'reviewer', 'proof', 'scopes', 'expires_at'}, {'state'})
        if not isinstance(body['scopes'], dict) or not all(isinstance(body[key], str)
                for key in ('id', 'reviewer', 'proof', 'expires_at')):
            raise ValueError('Invalid authorization fields')
        id_ = body.pop('id')
        app.record_grant(id_, **body)
        return app.record('SourceAuthorization', id_)
    if route == '/api/parse/run':
        check_fields(body, {'id', 'key', 'stages'}, {'retry'})
        stages = body['stages']
        if (not isinstance(stages, list) or not 1 <= len(stages) <= 6
                or not all(isinstance(stage, str) for stage in stages)):
            raise ValueError('Select valid parser stages')
        source = app.authorize(body['id'], 'retrieve', 'internal_parse')
        if source['body']['mode'] != 'synthetic' and set(stages) & {'ocr', 'asr'}:
            raise ValueError('Select tesseract or whisper for authorized-local sources')
        with app.verification_cache():
            result = parse(app, body['id'], body['key'], stages, retry=body.get('retry') is True)
            return load_operator_parse(app, result)
    if route == '/api/extract':
        check_fields(body, {'id', 'ref', 'facets'}, {'save', 'mode'})
        mode = body.get('mode', 'rule')
        config = app.config.get('extraction', {}).get(mode) if mode in EXTRACTION_MODES else None
        if mode != 'rule' and not config:
            raise ValueError('Extraction mode is not configured')
        if type(body.get('save', False)) is not bool:
            raise ValueError('save must be boolean')
        provider = EXTRACTION_MODES[mode](**config) if config else None
        save = body.get('save', False)
        draft = extract_candidate_unit(app, body['id'], body['ref'], facets=body['facets'], extractor=provider, save=save)
        return dict(draft, state='review_pending') if save else draft
    if route == '/api/unit/merge':
        check_fields(body, {'target', 'members', 'reviewer', 'note'})
        members = body['members']
        if not isinstance(members, list) or not all(isinstance(id_, str) for id_ in members):
            raise ValueError('Select knowledge units to merge')
        if app.record('ReadinessUnit', body['target']['id']):
            raise FileExistsError('Merge target ID already exists')
        return app.merge_units(body['target'], members, body['reviewer'], body['note'])
    if route == '/api/unit/relate':
        check_fields(body, {'left', 'predicate', 'right'})
        for key in ('left', 'right'):
            unit = app.record('ReadinessUnit', body[key])
            if not unit:
                raise ValueError('Unknown relation endpoint')
            for ref in unit['body']['references']:
                app.evidence_span(ref)
        return {'revision': app.relate(**body)}
    if route == '/api/span-correct':
        check_fields(body, {'id', 'ref', 'content', 'note'}, {'editor'})
        if app.record('SpanCorrection', body['id']):
            raise FileExistsError('Correction ID already exists')
        return {'corrected_ref': correct_span(app, body['id'], body['ref'], body['content'],
                                             body.get('editor', 'local-operator'), body['note'])}
    if route == '/api/unit-draft':
        check_fields(body, {'id', 'ref', 'title', 'facets'}, UNIT_DRAFT_FIELDS)
        return app.draft_unit_from_span(body.pop('id'), **body)
    raise ValueError('Unknown operator action')


class Workbench:
    def __init__(self, home, full=False, *, persistent_workspace=None, authorized_local_intake=False):
        self.home = Path(home)
        self.full = full
        self.persistent_workspace = Path(persistent_workspace).resolve() if persistent_workspace else None
        self.authorized_local_intake = bool(authorized_local_intake and self.persistent_workspace)
        self.root = None
        if self.persistent_workspace:
            if not (self.persistent_workspace / 'config/readiness.json').is_file():
                isolate(self.persistent_workspace)
            self.root = self.persistent_workspace
        else:
            self.reset()

    def open_app(self):
        return Readiness(self.root, authorized_local_intake=self.authorized_local_intake)

    def reset(self):
        if self.persistent_workspace:
            raise PermissionError('Reset is disabled for persistent workspaces')
        target = isolate(self.home / uuid.uuid4().hex)
        with Readiness(target) as app:
            seed(app, self.full)
        self.root = target
        return {'workspace': self.root.name}

    def overview(self, app):
        with app.verification_cache():
            sources = []
            for row in app.records('ReadinessSource'):
                p = app.record('SourceAuthorization', row['id'])
                sources.append(dict(id=row['id'], revision=row['revision'], version=row['body']['version'], title=row['body']['title'],
                                    format=row['body']['source_type'], sha256=row['body']['sha256'],
                                    sensitivity=row['body'].get('sensitivity', 'none'),
                                    status=app.source_status(row), authorization=p and p['body'],
                                    stages=[stage for stage in STAGES.get('.' + row['body']['source_type'], {})
                                            if row['body']['mode'] == 'synthetic' or stage not in {'ocr', 'asr'}]))
            units = []
            permitted = set()
            for item in app.records('ReadinessUnit'):
                try:
                    for ref in item['body']['references']:
                        app.evidence_span(ref)
                except (PermissionError, ValueError, OSError):
                    item = {'id': item['id'], 'state': item['state'], 'revision': item['revision'],
                            'body': {'title': '受限条目 / ' + item['id']}}
                else:
                    permitted.add(item['id'])
                units.append(item)
            relations = [r for r in app.records('ReadinessRelation') if
                         {r['body']['subject'], r['body']['object']} <= permitted]
            runs = []
            for row in app.db.execute('SELECT id FROM runs ORDER BY created DESC'):
                run = app.get_run(row['id'], check=False)
                if 'evidence' in run['steps']:
                    try:
                        ensure_current(app, run)
                    except (PermissionError, ValueError, OSError):
                        run['steps'] = {}
                        if run['state'] in {'draft_ready', 'approved', 'published'}:
                            run['state'] = 'invalidated'
                runs.append(run)
        return {
            'workspace': self.root.name,
            'synthetic': not self.authorized_local_intake,
            'persistent': bool(self.persistent_workspace),
            'operator_mode': self.authorized_local_intake,
            'relations_vocab': RELATIONS,
            'sensitivity_levels': sorted(app.sensitivity_policy()),
            'evidence_levels': EVIDENCE_LEVELS,
            'permissions': PERMISSIONS,
            'staging_suffixes': sorted(SUFFIXES),
            'staging_upload_max_bytes': upload_limit(app) if self.authorized_local_intake else 0,
            'extraction_modes': ['rule', *(mode for mode in EXTRACTION_MODES if app.config.get('extraction', {}).get(mode))],
            'courses': COURSES,
            'sources': sources,
            'units': units,
            'relations': relations,
            'parses': app.records('ParseRun'),
            'runs': runs,
            'events': [dict(r) for r in app.db.execute('SELECT * FROM audit ORDER BY seq DESC LIMIT 30')],
        }


def serve(workbench, port=8766):
    key = secrets.token_urlsafe(32)
    writes = Lock()

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, body, mime='application/json; charset=utf-8', activity=False, attachment=None):
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('X-Frame-Options', 'DENY')
            if attachment:
                self.send_header('Content-Disposition', f'attachment; filename="{attachment}"')
            scripts = "'self' 'unsafe-inline'" if activity else "'self'"
            self.send_header('Content-Security-Policy', f"default-src 'self'; style-src 'self' 'unsafe-inline'; script-src {scripts}; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def json(self, status, data):
            self.reply(status, json.dumps(data, ensure_ascii=False).encode('utf8'))

        def check_host(self):
            host = f'127.0.0.1:{self.server.server_port}'
            if self.headers.get('Host') != host:
                raise PermissionError('Use the loopback workbench address')
            return 'http://' + host

        def check_operator(self):
            if not workbench.authorized_local_intake:
                raise PermissionError('Operator intake mode is disabled')

        def do_GET(self):
            try:
                self.check_host()
                url = urlsplit(self.path)
                if url.path == '/api/staging':
                    self.check_operator()
                static = {'/': 'index.html', '/style.css': 'style.css', '/app.js': 'app.js'}
                if url.path in static:
                    file = STATIC / static[url.path]
                    return self.reply(200, file.read_bytes(), MEDIA[file.suffix] + '; charset=utf-8')
                with workbench.open_app() as app:
                    if url.path == '/api/state':
                        return self.json(200, dict(workbench.overview(app), session=key + '.' + workbench.root.name, full=workbench.full))
                    if url.path == '/api/staging':
                        folder = staging_dir(app)
                        files = []
                        if folder.is_dir():
                            for file in sorted(folder.iterdir()):
                                if not file.is_file() or file.is_symlink():
                                    continue
                                try:
                                    staged_filename(file.name)
                                except ValueError:
                                    continue
                                files.append({'name': file.name, 'size': file.stat().st_size, 'extension': file.suffix.lower()})
                        return self.json(200, {'files': files})
                    if url.path == '/api/search':
                        query = parse_qs(url.query, keep_blank_values=True)
                        method = query.get('method', ['lexical'])[0]
                        facet = query.get('domain', [''])[0]
                        return self.json(200, search(app, query.get('q', [''])[0],
                                                     {'domain': [facet]} if facet else None, method=method, expand=True))
                    if url.path == '/api/benchmark':
                        return self.json(200, evaluate(app))
                    if url.path == '/api/impact':
                        query = parse_qs(url.query, keep_blank_values=True)
                        source_id = query.get('source', [''])[0] or None
                        unit_id = query.get('unit', [''])[0] or None
                        return self.json(200, app.impact_analysis(source_id=source_id, unit_id=unit_id))
                    pieces = url.path.split('/')
                    if len(pieces) == 5 and pieces[1:3] == ['api', 'artifacts']:
                        pieces = ['', *pieces[2:]]
                    if len(pieces) == 4 and pieces[1] == 'artifacts':
                        file = artifact(app, pieces[2], pieces[3])
                        mime = MEDIA.get(file.suffix, 'application/octet-stream')
                        return self.reply(200, file.read_bytes(), mime, activity=file.name == 'activity.html',
                                          attachment=file.name if file.suffix in {'.docx', '.pptx'} else None)
                self.json(404, {'error': 'Unknown route'})
            except PermissionError as exc:
                self.json(403, {'error': str(exc)})
            except (ValueError, OSError) as exc:
                self.json(400, {'error': str(exc)})

        def do_POST(self):
            try:
                origin = self.check_host()
                if self.path in OPERATOR_POST:
                    self.check_operator()
                session = self.headers.get('X-Workbench-Session', '').encode('utf8')
                if (self.headers.get('Origin') != origin
                        or not secrets.compare_digest(session, (key + '.' + workbench.root.name).encode('utf8'))
                        or self.headers.get_content_type() != 'application/json'):
                    raise PermissionError('Same-origin operator session required')
                max_length = 16384
                if self.path == '/api/staging/upload':
                    with workbench.open_app() as app:
                        max_length = 4 * ((upload_limit(app) + 2) // 3) + 4096
                length = int(self.headers.get('Content-Length', 0))
                if not 1 <= length <= max_length:
                    raise ValueError('Request size outside local limit')
                self.connection.settimeout(10)
                payload = self.rfile.read(length)
                body = json.loads(payload)
                if not isinstance(body, dict):
                    raise ValueError('Expected an object')
                with writes, workbench.open_app() as app:
                    if not secrets.compare_digest(session, (key + '.' + workbench.root.name).encode('utf8')):
                        raise PermissionError('Workbench session changed')
                    if self.path == '/api/reset' and not body:
                        return self.json(200, workbench.reset())
                    if self.path in OPERATOR_POST:
                        return self.json(200, operator_action(app, self.path, body))
                    if self.path == '/api/run' and set(body) <= {'request', 'key', 'retry'} and {'request', 'key'} <= body.keys():
                        run = produce(app, body['request'], body['key'], retry=body.get('retry') is True)
                        return self.json(200, run)
                    if self.path == '/api/parse' and set(body) == {'id'} and isinstance(body['id'], str):
                        existing = next((r for r in app.records('ParseRun') if r['body']['source'] == body['id']), None)
                        if not existing:
                            raise ValueError('Unknown generated sample')
                        result = parse(app, body['id'], existing['id'], existing['body']['stages'], retry=True)
                        return self.json(200, result)
                    if self.path == '/api/unit-review':
                        check_fields(body, {'unit', 'decision'}, {'reviewer', 'note'} if workbench.authorized_local_intake else ())
                        unit = app.record('ReadinessUnit', body['unit'])
                        if (not unit or body['decision'] not in {'approved', 'rejected', 'withdrawn'}):
                            raise ValueError('Unknown unit or decision')
                        if not workbench.authorized_local_intake or body['decision'] == 'approved':
                            for ref in unit['body']['references']:
                                app.evidence_span(ref)
                        reviewer, note = self.review_details(body)
                        revision = app.review_unit(body['unit'], reviewer, body['decision'], note)
                        return self.json(200, {'unit': body['unit'], 'revision': revision})
                    if self.path == '/api/review':
                        check_fields(body, {'run', 'decision'}, {'reviewer', 'note'} if workbench.authorized_local_intake else ())
                        reviewer, note = self.review_details(body)
                        result = review(app, body['run'], reviewer=reviewer, decision=body['decision'], note=note)
                        return self.json(200, result)
                self.json(404, {'error': 'Unknown local action'})
            except PermissionError as exc:
                self.json(403, {'error': str(exc)})
            except FileExistsError as exc:
                self.json(409, {'error': str(exc)})
            except (ValueError, OSError, KeyError, TypeError, RuntimeError, AttributeError) as exc:
                self.json(400, {'error': str(exc)})

        def review_details(self, body):
            if workbench.authorized_local_intake:
                if 'reviewer' not in body and 'note' not in body:
                    return 'local-operator', 'Local workbench review decision'
                reviewer, note = body.get('reviewer'), body.get('note')
                if not all(isinstance(value, str) and value.strip() for value in (reviewer, note)):
                    raise ValueError('Operator reviewer and rationale are required')
                return reviewer, note
            return 'synthetic-local-operator', 'Local demonstration review of generated fixtures'

    return ThreadingHTTPServer(('127.0.0.1', port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8766)
    parser.add_argument('--full', action='store_true', help='Include PDF, image, FFmpeg and media timeline')
    parser.add_argument('--workspace', type=str, default=None, help='Open or initialize a persistent local workspace directory')
    parser.add_argument('--authorized-local-intake', action='store_true', help='Enable operator authorized-local mode (requires --workspace)')
    parser.add_argument('--no-browser', action='store_true')
    args = parser.parse_args()
    app = Workbench(ROOT / 'data/v04-demo', args.full,
                    persistent_workspace=args.workspace,
                    authorized_local_intake=args.authorized_local_intake)
    with serve(app, args.port) as http:
        address = f'http://127.0.0.1:{http.server_port}'
        mode_tag = 'Persistent operator workbench' if app.authorized_local_intake else 'Synthetic workbench'
        print(f'{mode_tag} {address} | {app.root}', flush=True)
        if not args.no_browser:
            webbrowser.open(address)
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
