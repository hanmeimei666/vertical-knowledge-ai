"""Checkpointed, locally governed Request → Evidence → Blueprint → Artifact workflow."""
from datetime import datetime, timezone
from html import escape
import multiprocessing
from pathlib import Path
import re
import tempfile
import uuid

from pipeline import digest, encode, inside, load, now
from platform_tools import _worker
from readiness_export import export_docx, export_pptx
from readiness_media import run_media
from readiness_model import PHASE_GUIDANCE, SESSION_LISTS, TEMPLATE_KINDS, TEMPLATE_LABELS, SyntheticModel, validate_plan
from readiness_retrieval import search
from readiness_store import sha256, timestamp

TRACKS = Path(__file__).resolve().parents[1] / 'config/course_tracks.json'
FILES = {'lesson.md', 'lesson.html', 'lesson.json', 'activity.html', 'lesson.docx', 'slides.pptx', 'timeline.json', 'clip.mp4'}


def check_domain_rules(query, rules):
    """Reject out-of-scope medical/diagnostic/device-control phrases defined in domain_rules.json."""
    if not isinstance(rules, dict):
        return None
    for phrase in rules.get('excluded_request_phrases', []):
        if phrase and phrase in query:
            return phrase
    return None


def invoke_model(provider, request, evidence, timeout):
    if not 0 < timeout <= 120:
        raise ValueError('Model timeout outside supported range')
    ctx = multiprocessing.get_context('spawn')
    rx, tx = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_worker, args=(tx, provider_plan, (provider, request, evidence)))
    try:
        proc.start()
        tx.close()
        if not rx.poll(timeout):
            raise TimeoutError('Model provider timed out')
        result = rx.recv()
        if not result['ok']:
            raise RuntimeError(result['error'])
        return result['output']
    finally:
        rx.close()
        tx.close()
        if proc.pid:
            proc.join(.25)
            if proc.is_alive():
                proc.terminate()
                proc.join()


def provider_plan(payload):
    provider, request, evidence = payload
    return provider.plan(request, evidence)


def request_contract(request, *, max_clip_ms=60_000):
    if not isinstance(request, dict) or set(request) - {'track', 'query', 'timeline', 'template_kind'}:
        raise ValueError('Invalid production request fields')
    tracks = load(TRACKS)
    if (not isinstance(request.get('track'), str) or request['track'] not in tracks or not isinstance(request.get('query'), str)
            or not 1 <= len(request['query'].strip()) <= 2000):
        raise ValueError('A known track and query are required')
    if 'template_kind' in request and request['template_kind'] not in TEMPLATE_KINDS:
        raise ValueError('Unknown lesson template')
    timeline = request.get('timeline', [])
    if not isinstance(timeline, list) or len(timeline) > 8:
        raise ValueError('Timeline requires at most eight clips')
    for clip in timeline:
        if (not isinstance(clip, dict) or set(clip) != {'asset', 'start_ms', 'end_ms'}
                or not isinstance(clip['asset'], str) or not re.fullmatch('[A-Za-z0-9_-]{1,80}', clip['asset'])
                or type(clip['start_ms']) is not int or type(clip['end_ms']) is not int
                or not 0 <= clip['start_ms'] < clip['end_ms'] <= max_clip_ms):
            raise ValueError('Invalid milliseconds or asset ID')
    return tracks[request['track']]


def media_inputs(app, timeline):
    result = []
    output_time = 0
    for clip in timeline:
        item = app.record('ReadinessMediaAsset', clip['asset'])
        if not item or item['state'] != 'available' or item['body']['duration_ms'] < clip['end_ms']:
            raise ValueError('Unknown media asset or clip exceeds duration')
        asset = item['body']
        source = app.authorize(asset['source'], 'retrieve', 'adapt', 'video_processing', revision=asset['revision'])
        duration = clip['end_ms'] - clip['start_ms']
        result.append(dict(clip, source=source['id'], revision=source['revision'], source_sha256=source['body']['sha256'],
                           output_start_ms=output_time, output_end_ms=output_time + duration))
        output_time += duration
    return result


def _has_audio_stream(path):
    info = run_media('-i', path, '-map', '0', '-t', '0.01', '-f', 'null', '-').stderr.decode('utf8', 'replace')
    return bool(re.search(r'Stream #0:\d+.*Audio:', info))


def render_media(app, directory, timeline):
    media_cfg = app.config.get('media', {}) if isinstance(app.config, dict) else {}
    scale = media_cfg.get('video_scale', '320:180')
    if not isinstance(scale, str) or not re.fullmatch(r'\d{2,4}:\d{2,4}', scale):
        raise ValueError('Invalid media.video_scale configuration')
    args = []
    commands = []
    for i, clip in enumerate(timeline):
        source = app.authorize(clip['source'], 'retrieve', 'adapt', 'video_processing', revision=clip['revision'])
        path = app.path(source['body'])
        dur_s = (clip['end_ms'] - clip['start_ms']) / 1000
        args += ['-ss', str(clip['start_ms'] / 1000), '-t', str(dur_s), '-i', path]
        commands.append(f'[{i}:v]scale={scale},setsar=1,fps=25,format=yuv420p,setpts=PTS-STARTPTS[v{i}]')
        if _has_audio_stream(path):
            commands.append(f'[{i}:a]aresample=16000,aformat=channel_layouts=mono,asetpts=PTS-STARTPTS[a{i}]')
        else:
            commands.append(f'anullsrc=r=16000:cl=mono,atrim=duration={dur_s:.3f},asetpts=PTS-STARTPTS[a{i}]')
    inputs = ''.join(f'[v{i}][a{i}]' for i in range(len(timeline)))
    commands.append(f'{inputs}concat=n={len(timeline)}:v=1:a=1[v][a]')
    run_media('-loglevel', 'error', *args, '-filter_complex_threads', '1', '-filter_complex', ';'.join(commands),
              '-map', '[v]', '-map', '[a]', '-c:v', 'libx264', '-threads', '1', '-c:a', 'aac', '-movflags', '+faststart',
              '-y', directory / 'clip.mp4')
    (directory / 'timeline.json').write_text(encode(timeline) + '\n', encoding='utf8')


def lesson_html(title, body):
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)}</title><style>
body{{font:17px/1.7 system-ui;max-width:54rem;margin:3rem auto;padding:0 1.3rem;color:#203032;background:#f7faf8}}
details,section{{padding:1rem;border:1px solid #b5c7c1;margin:1rem 0;border-radius:.5rem}}
code,td{{overflow-wrap:anywhere}} button,input{{font:inherit}} .notice{{background:#fff8eb;border-color:#d4a756}}
table{{width:100%;border-collapse:collapse}} th,td{{padding:.45rem;border-bottom:1px solid #b5c7c1;text-align:left;vertical-align:top}}
label{{display:block}} .critical{{color:#983825;font-weight:700}}
@media print{{@page{{margin:16mm}} body{{margin:0;padding:0;color:#000;background:white;font-size:11pt}} h2{{break-after:avoid}} tr{{break-inside:avoid}} button{{display:none}}}}
</style></head><body>{body}</body></html>"""


def document_blocks(blueprint, entries, limitations):
    yield {'heading': '安全边界与使用限制', 'warning': True,
           'items': ['教学草稿须经专业复核后使用。', *limitations, *blueprint.get('safety_notes', [])]}
    yield {'heading': '教学任务与证据限制',
           'items': [*blueprint['objectives'], *blueprint.get('evidence_notes', [])]}
    meta = blueprint.get('session_meta', {})
    readiness = [*blueprint.get('prerequisites', [])]
    readiness.extend(f'{label}｜{item}' for key, label in SESSION_LISTS.items() for item in meta.get(key, []))
    if readiness:
        yield {'heading': '先修、器材与安全检查', 'items': readiness}
    if blueprint.get('case_profiles'):
        yield {'heading': '虚拟分层案例', 'headers': ['案例', '档案', '调整任务'],
               'rows': [[c[k] for k in ('label', 'profile', 'adjustment')] for c in blueprint['case_profiles']]}
    elapsed = 0
    for phase in blueprint.get('phases', []):
        end = elapsed + phase['duration_minutes']
        items = list(phase['activities'])
        items.extend(f'{label}｜{item}' for key, label in PHASE_GUIDANCE.items() for item in phase.get(key, []))
        items.append('依据单元｜' + ', '.join(phase['unit_ids']))
        yield {'heading': f"教学流程安排 · {elapsed}–{end} 分钟 · {phase['name']}", 'items': items}
        elapsed = end
    if blueprint.get('rubric'):
        yield {'heading': '观察量表', 'headers': ['维度', '可观察证据', '需补做', '安全关键'],
               'rows': [[r['dimension'], r['observable_evidence'], r['remediation'],
                         '是' if r['safety_critical'] else '—'] for r in blueprint['rubric']]}
    yield {'heading': '互动练习', 'items': [blueprint['interaction']['prompt'],
                                       *(e['prompt'] for e in blueprint.get('exercises', []))]}
    if blueprint.get('citations'):
        yield {'heading': '关键结论溯源', 'items': [f"{c['claim']} [{c['unit_id']}]" for c in blueprint['citations']]}
    rows = []
    for entry in entries:
        unit = entry['knowledge']
        refs = [f"{r['source']} v{r['revision']} · {r['extraction']} / {r['segment']}"
                f" · {r.get('layer', 'machine')} · {encode(r['locator'])}" for r in entry['references']]
        rows.append([f"{unit['id']} · {unit['title']} · v{entry['version']}",
                     '原文证据归纳｜' + unit['statement'],
                     ' / '.join(v for v in (unit.get('evidence_level'), unit.get('limits')) if v) or '待核验',
                     '\n'.join(refs)])
    yield {'heading': '知识与原文坐标回查', 'headers': ['知识单元', '证据陈述', '核验层级与限制', '来源坐标'], 'rows': rows}


def html_block(block):
    title = f"<h2>{escape(block['heading'])}</h2>"
    items = ''.join(f'<li>{escape(item)}</li>' for item in block.get('items', []))
    table = ''
    if 'headers' in block:
        heads = ''.join(f'<th scope="col">{escape(v)}</th>' for v in block['headers'])
        rows = ''.join('<tr>' + ''.join(f'<td>{escape(v)}</td>' for v in row) + '</tr>' for row in block['rows'])
        table = f'<table><thead><tr>{heads}</tr></thead><tbody>{rows}</tbody></table>'
    return f'<section class="{"notice" if block.get("warning") else "lesson-section"}">{title}' + (f'<ul>{items}</ul>' if items else '') + table + '</section>'


def render_activity(blueprint, evidence):
    exercise = blueprint['interaction']
    quizzes = []
    for idx, ex in enumerate(blueprint.get('exercises', []), 1):
        if ex['type'] == 'single_choice':
            control = ''.join(f'<label><input type="radio" name="ex-{idx}" value="{escape(v)}" required> {escape(v)}</label>'
                              for v in ex['options'])
        else:
            control = '<label>答案 <input required></label>'
        quizzes.append(
            f'<form class="quiz" data-type="{ex["type"]}" data-answer="{escape(ex["answer"])}" '
            f'data-feedback="{escape(ex["feedback"])}"><p>{escape(ex["prompt"])}</p>'
            f'{control}<button>检查</button><p class="quiz-status" role="status"></p></form>'
        )
    rubric = blueprint.get('rubric', [])
    checklist = ''
    if rubric:
        rows = ''.join(
            f'<li><label class="{"critical" if r["safety_critical"] else ""}"><input type="checkbox" '
            f'data-remediation="{escape(r["remediation"])}" data-critical="{str(r["safety_critical"]).lower()}"> '
            f'{escape(r["dimension"])} · {escape(r["observable_evidence"])}</label></li>' for r in rubric)
        checklist = (f'<section id="rubric-checklist"><h2>观察量表自检</h2><p>勾选未通过的项目，查看需补做的内容。</p><ul>{rows}</ul>'
                     '<ul id="remediation" aria-live="polite"></ul></section>')
    sources = ''.join(f'<details><summary>{escape(row[0])}</summary><p>{escape(row[1])}</p>'
                      f'<p>{escape(row[2])}</p><code>{escape(row[-1])}</code></details>'
                      for row in evidence['rows'])
    return f"""<section aria-labelledby="practice"><h2 id="practice">结构练习</h2>
<p>{escape(exercise["prompt"])}</p><form data-answer="{escape(exercise["answer"])}" data-feedback="{escape(exercise["feedback"])}"><label>答案 <input required></label> <button>检查</button></form><p role="status"></p>{''.join(quizzes)}</section>
{checklist}<section><h2>原文证据坐标</h2>{sources}</section>
<script>
document.querySelectorAll('form[data-answer]').forEach(form=>form.addEventListener('submit',event=>{{
  event.preventDefault();
  const answer=form.querySelector(form.dataset.type==='single_choice'?'input:checked':'input');
  const status=form.querySelector('[role=status]')||form.nextElementSibling;
  status.textContent=answer&&answer.value.trim().toLowerCase()===form.dataset.answer.toLowerCase()?form.dataset.feedback:'再试一次';
}}));
const checklist=document.querySelector('#rubric-checklist');
if(checklist){{
  const output=document.querySelector('#remediation');
  function update(){{
    output.replaceChildren(...Array.from(checklist.querySelectorAll('input:checked'),input=>{{
      const row=document.createElement('li'),critical=input.dataset.critical==='true';
      row.classList.toggle('critical',critical);
      row.textContent=(critical?'安全关键项 · ':'需补做 · ')+input.dataset.remediation;
      return row;
    }}));
  }}
  checklist.addEventListener('change',update);
  update();
}}
</script>"""


def render_documents(directory, run, review_status, timeline, *, limitations=()):
    steps = run['steps']
    blueprint = steps['blueprint']
    by_id = {e['knowledge']['id']: e for e in steps['evidence']['entries']}
    entries = [by_id[id_] for id_ in blueprint['units']]
    mode = run['request']['input_mode']
    kind = blueprint.get('template_kind', blueprint['course'].get('default_template', 'coach_training'))
    title = blueprint['course']['title'] + ' · ' + TEMPLATE_LABELS[kind]
    summary = [f"Run {run['id']} · {review_status}", f"Planner: {blueprint.get('model_provider', 'legacy-provider-unrecorded')}",
               f"Input: {'Synthetic' if mode == 'synthetic' else 'Local authorized input'}"]
    if meta := blueprint.get('session_meta'):
        summary.append(f"{meta['duration_minutes']} 分钟 · {meta['target_audience']} · 训练人群 {meta['training_population']}")
    blocks = list(document_blocks(blueprint, entries, limitations))
    plain = [f'# {escape(title)}', *map(escape, summary)]
    deck = [{'title': title, 'items': summary}]
    for block in blocks:
        plain.extend(['## ' + escape(block['heading']), *(f'- {escape(item)}' for item in block.get('items', []))])
        slide_items = list(block.get('items', []))
        if 'headers' in block:
            def md_row(row):
                return '| ' + ' | '.join(escape(v).replace('|', '&#124;').replace('\n', '<br>') for v in row) + ' |'
            plain.append('\n'.join([md_row(block['headers']), md_row(['---'] * len(block['headers'])),
                                    *(md_row(row) for row in block['rows'])]))
            for row in block['rows']:
                slide_items.extend(f'{label}｜{value}' for label, value in zip(block['headers'], row))
        deck.append({'title': block['heading'], 'items': slide_items, 'warning': block.get('warning', False)})
    shell = f'<header><h1>{escape(title)}</h1>' + ''.join(f'<p>{escape(v)}</p>' for v in summary) + '</header>'
    (directory / 'lesson.md').write_text('\n\n'.join(plain) + '\n', encoding='utf8')
    (directory / 'lesson.html').write_text(lesson_html(title, shell + ''.join(map(html_block, blocks))), encoding='utf8')
    content = ''.join(html_block(b) for b in blocks[:-1] if b['heading'] != '互动练习')
    activity = render_activity(blueprint, blocks[-1])
    (directory / 'activity.html').write_text(lesson_html(title, shell + content + activity), encoding='utf8')
    model = dict(run=run['id'], mode=mode, review_state=review_status, template_kind=kind, limitations=list(limitations),
                 evidence=steps['evidence'], blueprint=blueprint, timeline=timeline)
    (directory / 'lesson.json').write_text(encode(model) + '\n', encoding='utf8')
    export_docx(directory / 'lesson.docx', {'title': title, 'summary': summary, 'blocks': blocks})
    export_pptx(directory / 'slides.pptx', deck)


def ensure_current(app, run, *, public=False):
    steps = run['steps']
    if run['state'] in {'invalidated', 'withdrawn', 'blocked', 'rejected'} or 'evidence' not in steps:
        raise PermissionError('Run not current')
    for e in steps['evidence']['entries']:
        current = app.record('ReadinessUnit', e['knowledge']['id'])
        if not current or current['state'] != 'approved' or current['revision'] != e['version']:
            raise PermissionError('Evidence unit version changed')
        expiry = current['body'].get('valid_until')
        if expiry and timestamp(expiry) <= datetime.now(timezone.utc):
            raise PermissionError('Evidence unit expired')
        for ref in e['references']:
            app.evidence_span(ref, 'adapt')
            if public:
                app.authorize(ref['source'], 'redistribute', revision=ref['revision'])
    for clip in steps.get('timeline', []):
        app.authorize(clip['source'], 'retrieve', 'adapt', 'video_processing',
                      *(['redistribute'] if public else []), revision=clip['revision'])


def publish_files(app, run, review_status):
    ensure_current(app, run)
    output = inside(app.root, app.config['output_directory']) / 'lessons' / run['id']
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as temporary:
        staging = Path(temporary)
        timeline = run['steps']['timeline']
        limitations = app.rules.get('limitations', []) if isinstance(getattr(app, 'rules', None), dict) else []
        render_documents(staging, run, review_status, timeline, limitations=limitations)
        if timeline:
            render_media(app, staging, timeline)
        ensure_current(app, run)
        folder = output / review_status
        folder.mkdir(exist_ok=True)
        files = {}
        for path in sorted(staging.iterdir()):
            final = folder / path.name
            path.replace(final)
            files[path.name] = {'path': final.relative_to(app.root).as_posix(),
                                'sha256': sha256(final), 'review_state': review_status}
        return files


def produce(app, request, key, *, provider=None, retry=False, timeout=20):
    media_cfg = app.config.get('media', {}) if isinstance(getattr(app, 'config', None), dict) else {}
    course = request_contract(request, max_clip_ms=media_cfg.get('max_clip_ms', 60_000))
    if not isinstance(key, str) or not re.fullmatch('[A-Za-z0-9_-]{1,80}', key):
        raise ValueError('An explicit idempotency key is required')
    full_request = dict(request, version='0.4', input_mode='authorized-local' if app.authorized_local_intake else 'synthetic')
    previous = app.db.execute('SELECT id,request_hash FROM runs WHERE request_key=?', (key,)).fetchone()
    if previous:
        if previous['request_hash'] != digest(full_request):
            raise ValueError('Idempotency key reused')
        run = app.get_run(previous['id'], check=False)
        if run['state'] in {'draft_ready', 'approved', 'published'}:
            ensure_current(app, run)
            for name in run['steps']['artifacts']:
                artifact(app, run['id'], name)
            return run
        if run['state'] in {'invalidated', 'withdrawn', 'blocked', 'rejected'} or run['state'] == 'failed' and not retry:
            raise ValueError('New key or explicit failure recovery required')
    else:
        id_ = uuid.uuid4().hex
        with app.db:
            app.db.execute('INSERT INTO runs VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                           (id_, key, digest(full_request), encode(full_request), 'created', 'revision-checked',
                            encode({'platform': '0.4'}), '{}', None, None, now(), now()))
            app.audit('run_created', id_, {'key': key})
        run = app.get_run(id_, check=False)
    try:
        excluded = check_domain_rules(request['query'], getattr(app, 'rules', None))
        if excluded:
            run.update(state='blocked', error='excluded_domain_request: ' + excluded)
            app.audit('domain_rule_blocked', run['id'], {'phrase': excluded})
            app.save_run(run)
            return app.get_run(run['id'], check=False)
        steps = run['steps']
        if 'evidence' not in steps:
            pack = search(app, request['query'], {'domain': [request['track']],
                                                  'learner': [course['learner']], 'training_population': [course['training_population']]}, purpose='adapt')
            if not pack['entries'] or pack['conflicts']:
                steps['evidence'] = pack
                run.update(state='blocked', error='no_evidence_or_unresolved_conflict')
                app.save_run(run)
                return run
            modes = {'synthetic', 'authorized-local'} if app.authorized_local_intake else {'synthetic'}
            if any(app.record('ReadinessSource', ref['source'])['body']['mode'] not in modes
                   for e in pack['entries'] for ref in e['references']):
                raise PermissionError('Source mode is not enabled by the local operator')
            steps['timeline'] = media_inputs(app, request.get('timeline', []))
            steps['evidence'] = pack
            run.update(state='evidence_ready', error=None)
            app.save_run(run)
        ensure_current(app, run)
        if 'blueprint' not in steps:
            active_provider = provider or SyntheticModel()
            if getattr(active_provider, 'requires_external_processing', False):
                for e in steps['evidence']['entries']:
                    for ref in e['references']:
                        app.authorize(ref['source'], 'external_model_processing', revision=ref['revision'])
            allowed = {'documents', 'interactive'} | ({'media'} if steps['timeline'] else set())
            template_kind = request.get('template_kind', course['default_template'])
            model_request = dict(request, template_kind=template_kind)
            if type(active_provider) is SyntheticModel:
                model_request['course'] = course
            plan = validate_plan(invoke_model(active_provider, model_request, steps['evidence'], timeout),
                                 steps['evidence'], allowed)
            if plan.get('template_kind', template_kind) != template_kind:
                raise ValueError('Planner returned the wrong lesson template')
            steps['blueprint'] = dict(plan, course=course, template_kind=template_kind,
                                      synthetic=full_request['input_mode'] == 'synthetic',
                                      model_provider=type(active_provider).__name__,
                                      source_evidence=steps['evidence']['id'])
            run.update(state='blueprint_ready', error=None)
            app.save_run(run)
        steps['artifacts'] = publish_files(app, run, 'review_pending')
        run.update(state='draft_ready', error=None)
    except Exception as exc:
        run.update(state='failed', error=type(exc).__name__ + ': ' + str(exc)[:300])
    app.save_run(run)
    return app.get_run(run['id'], check=False)


def review(app, id_, *, reviewer, decision, note):
    run = app.get_run(id_, check=False)
    if (run['snapshot'].get('platform') != '0.4' or not reviewer.strip() or not note.strip()
            or decision not in {'approved', 'rejected', 'withdrawn'}):
        raise ValueError('An operator decision and rationale are required')
    if decision == 'approved':
        if run['state'] != 'draft_ready':
            raise ValueError('Review requires a current draft')
        ensure_current(app, run)
        for name in run['steps']['artifacts']:
            artifact(app, id_, name)
        run['steps']['artifacts'] = publish_files(app, run, 'approved')
    run['review'] = dict(reviewer=reviewer, decision=decision, note=note, at=now())
    run['state'] = decision
    app.save_run(run)
    return app.get_run(id_, check=False)


def publish(app, id_, *, public=False):
    run = app.get_run(id_, check=False)
    if run['state'] != 'approved' or not run['review']:
        raise PermissionError('Operator approval is required')
    ensure_current(app, run, public=public)
    if public:
        raise PermissionError('Synthetic workspace cannot publish externally')
    for name in run['steps']['artifacts']:
        artifact(app, id_, name)
    run['state'] = 'published'
    app.save_run(run)
    return app.get_run(id_, check=False)


def artifact(app, id_, name):
    run = app.get_run(id_, check=False)
    if (name not in FILES or run['snapshot'].get('platform') != '0.4'
            or run['state'] not in {'draft_ready', 'approved', 'published'}):
        raise PermissionError('Artifact state or name unavailable')
    ensure_current(app, run)
    item = run['steps']['artifacts'].get(name)
    if not item:
        raise ValueError('Unknown artifact')
    path = inside(app.root, item['path'])
    if not path.is_file() or sha256(path) != item['sha256']:
        raise PermissionError('Artifact fingerprint changed')
    return path
