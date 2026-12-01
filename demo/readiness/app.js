'use strict';
const by = id => document.getElementById(id);
let session, state, candidateRef, parsedBinding;
const templates = {coach_training:'师资培训教案',youth_session:'一线实训教案'};
const listFields = {objectives:'教学目标',prerequisites:'先修要求',risks:'风险提示',equipment:'器材与场地核查',
  regressions:'降阶条件与变式',progressions:'进阶前提与变式',stop_criteria:'停止红线'};
const permissions = {internal_parse:'本地解析',retrieve:'检索和引用',adapt:'教学改编',redistribute:'分发',
  model_training:'模型训练',external_model_processing:'外部模型处理',ocr:'图像文字识别',asr:'语音识别',video_processing:'视频处理'};
const labels = {pending_review:'待准入',admitted:'已准入',expired:'已过期',revoked:'已撤回',
  quarantined:'已隔离',approved:'已批准',review_pending:'待审核',withdrawn:'已撤回',completed:'已完成',draft_ready:'草稿完成',
  published:'已发布',invalidated:'已失效',failed:'失败',rejected:'已驳回',blocked:'已阻断'};
function el(tag,text) {const node=document.createElement(tag);if(text!==undefined) node.textContent=text;return node;}
function detail(title,data) {const d=el('details');d.append(el('summary',title),el('pre',JSON.stringify(data,null,2)));return d;}
function message(text,bad=false) {by('status').textContent=text;by('status').classList.toggle('bad',bad);}
async function api(path,body) {
  const options = body===undefined ? {} : {method:'POST',headers:{'Content-Type':'application/json','X-Workbench-Session':session},body:JSON.stringify(body)};
  const r=await fetch(path,options);const obj=await r.json();if(!r.ok) throw new Error(obj.error);return obj;
}
function handle(node, event, task) {node.addEventListener(event, async e => {
  e.preventDefault();
  const button=e.submitter||(node.tagName==='BUTTON'?node:null);
  if(button) button.disabled=true;
  try {message('本地执行中…');const result=await task(e);message(result||'本地工作区已更新');}
  catch(error) {message(error.message,true);}
  finally {if(button) button.disabled=button.id==='candidate-save'&&!candidateRef;}
});}
function option(id,title) {const opt=el('option',title);opt.value=id;return opt;}
function options(select, entries, empty) {
  const previous=new Set(Array.from(select.selectedOptions, item=>item.value));
  select.replaceChildren(...(empty===undefined?[]:[option('',empty)]),...entries.map(([id,label])=>option(id,label)));
  if(Array.from(select.options).some(item=>previous.has(item.value))) {
    for(const item of select.options) item.selected=previous.has(item.value);
  }
}
function field(text,name,kind='input') {
  const label=el('label',text), input=el(kind);
  input.name=name;
  label.append(input);
  return label;
}
function checkbox(text,name,value,checked=false) {
  const label=el('label');
  label.className='checkbox';
  const input=el('input');
  Object.assign(input,{type:'checkbox',name,value,checked});
  label.append(input,document.createTextNode(text));
  return label;
}
function object(form) {return Object.fromEntries(new FormData(form));}
function showImpact(kind,id) {
  return async ()=>{
    const impact=by('impact-report');
    const report=await api('/api/impact?'+new URLSearchParams({[kind]:id}));
    impact.textContent=JSON.stringify(report,null,2);
    impact.hidden=false;
    impact.scrollIntoView({block:'nearest'});
  };
}
function operatorReview(route,target,decisions) {
  const box=el('details'), form=el('form');
  form.className='field-grid';
  const reviewer=field('审核人','reviewer'), note=field('审核理由','note','textarea');
  reviewer.lastChild.required=note.lastChild.required=true;
  note.lastChild.rows=2;
  form.append(reviewer,note);
  for(const [decision,label] of decisions) {
    const button=el('button',label);
    button.value=decision;
    form.append(button);
  }
  handle(form,'submit',async e=>{
    await api(route,{...target,...object(form),decision:e.submitter.value});
    await refresh();
  });
  box.append(el('summary','审核操作'),form);
  return box;
}
function listRun(run) {
  const card=el('article'), name=run.request.track;
  const kind=run.steps.blueprint?.template_kind||run.request.template_kind||state.courses[name]?.default_template;
  const heading=el('strong',[state.courses[name]?.title||name,templates[kind],labels[run.state]||run.state].filter(Boolean).join(' · '));card.append(heading);
  card.append(el('p',run.id+(run.error?' · '+run.error:'')));
  if (['draft_ready','approved','published'].includes(run.state)) {
    const links=el('div');links.className='links';
    Object.keys(run.steps.artifacts||{}).forEach(file=>{const link=el('a',file);
      link.href='/api/artifacts/'+encodeURIComponent(run.id)+'/'+encodeURIComponent(file);
      if(/\.(docx|pptx)$/.test(file)) link.download=file;
      else {link.target='_blank';link.rel='noopener';}
      links.append(link);
    });
    card.append(links);
  }
  if (run.state==='draft_ready'||run.state==='approved') {
    const decisions=run.state==='draft_ready'?[['approved',state.operator_mode?'批准草稿':'批准合成草稿'],['rejected','驳回']]:[['withdrawn','撤回']];
    if(state.operator_mode) card.append(operatorReview('/api/review',{run:run.id},decisions));
    else decisions.forEach(([decision,label])=>{const button=el('button',label);button.className='quiet';
      card.append(button);handle(button,'click',async()=>{await api('/api/review',{run:run.id,decision});await refresh();});});
  }
  if (run.state==='failed') {
    const button=el('button','恢复执行');card.append(button);handle(button,'click',async()=>{
      const {version,input_mode,...request}=run.request;
      await api('/api/run',{request,key:run.request_key,retry:true});await refresh();
    });
  }
  card.append(detail('Request · EvidencePack · CourseBlueprint', {request:run.request,evidence:run.steps.evidence,
    blueprint:run.steps.blueprint,review:run.review,timeline:run.steps.timeline}));
  return card;
}
async function refresh() {
  state=await api('/api/state');session=state.session;
  document.querySelectorAll('[data-operator]').forEach(node=>{node.hidden=!state.operator_mode;});
  document.querySelector('.lab').textContent=state.operator_mode?'OPERATOR · PERSISTENT':'SYNTHETIC · LOCAL';
  by('reset').hidden=state.persistent;
  by('demo-parse').hidden=state.operator_mode;
  if(state.operator_mode) {
    by('workspace-description').textContent='登记授权资料，校对证据，审核知识卡，并生成可追溯的教案与课件。';
    by('workspace-cta').textContent='登记与授权';
    by('workspace-cta').href='#sources';
  }
  by('counts').replaceChildren();
  [['来源',state.sources.length],['知识',state.units.length],['运行',state.runs.length]].forEach(([label,count])=>by('counts').append(el('dt',label),el('dd',count)));
  const rows=state.sources.map(s=>{const row=el('tr');[s.title,'v'+s.version,labels[s.status]||s.status].forEach(v=>row.append(el('td',v)));
    const meta=el('td');meta.append(detail(s.sha256.slice(0,12)+'…', {sha256:s.sha256,format:s.format,sensitivity:s.sensitivity,authorization:s.authorization}));row.append(meta);
    const impactCell=el('td');const impactBtn=el('button','查看影响面');impactBtn.className='quiet';
    handle(impactBtn,'click',showImpact('source',s.id));
    impactCell.append(impactBtn);row.append(impactCell);return row;});
  by('source-rows').replaceChildren(...rows);
  by('parse-source').replaceChildren(...state.parses.map(r=>option(r.body.source,r.body.source+' · '+r.body.stages.join(' / '))));
  by('units').replaceChildren(...state.units.map(u=>{
    const card=detail(u.body.title+' · '+(labels[u.state]||u.state),u);
    if(state.operator_mode) {
      const impact=el('button','查看影响面');
      impact.className='quiet';
      handle(impact,'click',showImpact('unit',u.id));
      card.append(impact);
      const decisions=[];
      if(u.state==='review_pending') {
        if(u.body.references) decisions.push(['approved','批准候选卡']);
        decisions.push(['rejected','驳回']);
      }
      if(['approved','review_pending'].includes(u.state)) decisions.push(['withdrawn','撤回']);
      if(decisions.length) card.append(operatorReview('/api/unit-review',{unit:u.id},decisions));
    } else if(u.body.references && u.state==='review_pending'){
      const button=el('button','批准合成候选');card.append(button);
      handle(button,'click',async()=>{await api('/api/unit-review',{unit:u.id,decision:'approved'});await refresh();});
    }
    return card;
  }));
  by('relations').textContent=JSON.stringify(state.relations,null,2);
  by('search-domain').replaceChildren(option('','全部'),...Object.entries(state.courses).map(([id,course])=>option(id,course.title)));
  const previousTrack=by('track').value;
  by('track').replaceChildren(...Object.entries(state.courses).map(([id,course])=>option(id,course.title)));
  if(previousTrack) by('track').value=previousTrack;
  by('media-label').hidden=!state.full||state.operator_mode;
  by('bench').hidden=state.operator_mode;
  by('run-list').replaceChildren(...state.runs.map(listRun));
  by('events').textContent=JSON.stringify(state.events,null,2);
  if(state.operator_mode) await refreshOperator();
}

function refreshParseOptions() {
  const form=by('operator-parse'), source=state.sources.find(s=>s.id===form.elements.id.value);
  const saved=state.parses.filter(row=>row.body.source===source?.id);
  options(form.elements.saved,saved.map(row=>[row.id,row.body.stages.join(' / ')+' · '+(labels[row.state]||row.state)]),'新建解析');
  const selected=saved.find(row=>row.id===form.elements.saved.value);
  const stages=selected?.body.stages||source?.stages||[];
  by('parse-stages').replaceChildren(...stages.map(stage=>{
    const control=checkbox(stage,'stage',stage,Boolean(selected)||stage==='native'||stage==='chunk');
    control.firstChild.disabled=Boolean(selected);
    return control;
  }));
}
async function refreshOperator() {
  const intake=by('intake-form'), grant=by('grant-form');
  const files=(await api('/api/staging')).files;
  options(intake.elements.staged_name,files.map(f=>[f.name,f.name+' · '+f.size.toLocaleString()+' B']),'选择待登记文件');
  options(intake.elements.sensitivity,state.sensitivity_levels.map(level=>[level,level]));
  options(grant.elements.id,state.sources.map(source=>[source.id,source.title]),'选择来源');
  by('upload-form').elements.file.accept=state.staging_suffixes.join(',');
  by('upload-limit').textContent='文件上限 '+(state.staging_upload_max_bytes/1024**2).toLocaleString()+' MiB，支持 '+state.staging_suffixes.join('、');
  if(!by('grant-scopes').children.length) {
    by('grant-scopes').append(...state.permissions.map(scope=>checkbox(permissions[scope]||scope,'scope',scope)));
  }
  const admitted=state.sources.filter(source=>source.status==='admitted'
    && source.authorization?.scopes.internal_parse && source.authorization?.scopes.retrieve);
  options(by('operator-parse').elements.id,admitted.map(source=>[source.id,source.title]),'选择已准入来源');
  refreshParseOptions();
  const stillAdmitted=ref=>admitted.some(source=>source.id===ref.source&&source.revision===ref.revision);
  if(parsedBinding&&!stillAdmitted(parsedBinding)) by('parsed').replaceChildren();
  if(candidateRef&&!stillAdmitted(candidateRef)) clearCandidate();
  const units=state.units.filter(u=>u.body.references&&['approved','review_pending'].includes(u.state));
  const unitOptions=units.map(u=>[u.id,u.body.title+' · '+u.id]);
  options(by('merge-form').elements.members,unitOptions);
  options(by('relate-form').elements.left,unitOptions,'选择主体');
  options(by('relate-form').elements.right,unitOptions,'选择客体');
  options(by('relate-form').elements.predicate,state.relations_vocab.map(v=>[v,v]));
  options(by('candidate-form').elements.evidence_level,state.evidence_levels.map(v=>[v,v]));
  options(by('extract-mode'),state.extraction_modes.map(v=>[v,v==='rule'?'规则辅助抽卡':v]));
}

function clearCandidate() {
  candidateRef=null;
  by('candidate-form').reset();
  by('candidate-ref').textContent='从原文片段或人工校对记录开始抽卡。';
  by('candidate-save').disabled=true;
}
async function prefillCandidate(ref) {
  const track=by('track').value, course=state.courses[track], form=by('candidate-form');
  const facets={domain:[track],learner:[course.learner],training_population:[course.training_population]};
  const mode=by('extract-mode').value;
  const candidate=await api('/api/extract',{id:'unit-'+crypto.randomUUID(),ref,facets,mode});
  candidateRef=ref;
  for(const name of ['id','title','statement','teaching_application','limits','evidence_level',...Object.keys(listFields)]) {
    const value=candidate[name];
    form.elements[name].value=Array.isArray(value)?value.join('\n'):value;
  }
  form.elements.facets.value=JSON.stringify(candidate.facets,null,2);
  by('candidate-ref').textContent=ref.source+' · '+ref.segment+' · '+(ref.layer==='human'?'人工校对':'机器原文');
  by('candidate-save').disabled=false;
  form.scrollIntoView({block:'start'});
}
function extractionButton(text,ref) {
  const button=el('button',text);
  button.className='quiet';
  handle(button,'click',()=>prefillCandidate(ref));
  return button;
}
function addCorrection(container,correction) {
  const card=el('blockquote');
  card.append(el('strong','人工校对 · '+correction.editor),el('p',correction.text),el('p','理由｜'+correction.note),
    extractionButton('从校对稿辅助抽卡',correction.ref));
  container.append(card);
}
function spanCard(segment) {
  const card=el('article'), original=el('blockquote',segment.extracted_content), corrections=el('div');
  const editor=el('details'), form=el('form');
  form.className='field-grid';
  const text=field('校对文本','content','textarea'), byline=field('校对人','editor'), reason=field('校对理由','note');
  text.className='wide';
  Object.assign(text.lastChild,{required:true,rows:4,value:segment.extracted_content});
  byline.lastChild.required=reason.lastChild.required=true;
  form.append(text,byline,reason,el('button','保存校对'));
  handle(form,'submit',async()=>{
    const correction=object(form);
    const result=await api('/api/span-correct',{id:'correct-'+crypto.randomUUID(),ref:segment.ref,...correction});
    addCorrection(corrections,{...correction,text:correction.content,ref:result.corrected_ref});
    editor.open=false;
  });
  editor.append(el('summary','校对原文'),form);
  card.append(el('strong','机器原文'),el('pre',JSON.stringify(segment.locator)),original,
    extractionButton('从原文辅助抽卡',segment.ref),editor,corrections);
  for(const correction of segment.corrections) addCorrection(corrections,correction);
  return card;
}
handle(by('search-form'),'submit',async()=>{
  const result=await api('/api/search?'+new URLSearchParams(new FormData(by('search-form'))));
  by('search-results').replaceChildren(el('p','命中 '+result.entries.length+' 个知识单元'),
    ...result.entries.map(e=>detail(e.knowledge.title,e)),...(result.conflicts.length?[detail('冲突证据',result.conflicts)]:[]));
});
handle(by('production-form'),'submit',async()=>{
  const data=new FormData(by('production-form'));
  const request={track:data.get('track'),query:data.get('query')};
  if(data.get('template_kind')) request.template_kind=data.get('template_kind');
  if(data.has('media')) request.timeline=[{asset:'media-mp4',start_ms:0,end_ms:320},{asset:'media-mov',start_ms:160,end_ms:560}];
  const run=await api('/api/run',{request,key:'ui-'+crypto.randomUUID()});
  by('output').replaceChildren(el('p','产出见任务与审核，运行 ID '+run.id));
  await refresh();
});
handle(by('parse-check'),'click',async()=>{
  const result=await api('/api/parse',{id:by('parse-source').value});
  by('parsed').replaceChildren(...result.parts.map(p=>{const d=detail(p.stage,p.segments);d.open=true;return d;}));
});
handle(by('bench'),'click',async()=>{
  const {rows,...metrics}=await api('/api/benchmark');
  by('metrics').textContent=JSON.stringify(metrics,null,2);
});
handle(by('reset'),'click',async()=>{
  if(!window.confirm('用一套新的合成资料替换当前展示？旧运行目录将保留。')) return;
  await api('/api/reset',{});await refresh();by('output').replaceChildren();by('parsed').replaceChildren();
});

for(const [name,label] of Object.entries(listFields)) {
  const input=field(label,name,'textarea');
  input.lastChild.rows=2;
  by('candidate-lists').append(input);
}
const localTime=date=>new Date(date.getTime()-date.getTimezoneOffset()*60000).toISOString().slice(0,16);
by('intake-form').elements.created_at.value=localTime(new Date());
by('grant-form').elements.expires_at.value=localTime(new Date(Date.now()+86400000));
handle(by('upload-form'),'submit',async e=>{
  const file=e.currentTarget.elements.file.files[0];
  if(!file||file.size>state.staging_upload_max_bytes) throw new Error('请选择大小符合上限的本地文件');
  const encoded=await new Promise((resolve,reject)=>{
    const reader=new FileReader();
    reader.addEventListener('load',()=>resolve(reader.result.split(',',2)[1]));
    reader.addEventListener('error',()=>reject(new Error('无法读取本地文件')));
    reader.readAsDataURL(file);
  });
  const result=await api('/api/staging/upload',{filename:file.name,content_base64:encoded});
  by('upload-form').reset();
  await refresh();
  by('intake-form').elements.staged_name.value=result.staged_name;
  return '已上传 '+result.staged_name+'。请继续登记来源。';
});
handle(by('intake-form'),'submit',async e=>{
  const data=object(e.currentTarget);
  data.created_at=new Date(data.created_at).toISOString();
  const source=await api('/api/source/intake',data);
  await refresh();
  by('grant-form').elements.id.value=source.id;
  return '来源已登记，等待独立授权。';
});
handle(by('grant-form'),'submit',async e=>{
  const form=e.currentTarget, data=object(form);
  delete data.scope;
  data.expires_at=new Date(data.expires_at).toISOString();
  data.scopes=Object.fromEntries(Array.from(by('grant-scopes').querySelectorAll('input'),box=>[box.value,box.checked]));
  const result=await api('/api/source/grant',data);
  await refresh();
  if(result.state==='admitted') {
    by('operator-parse').elements.id.value=data.id;
    refreshParseOptions();
  }
  return '授权已记录 · '+(labels[result.state]||result.state);
});
for(const name of ['id','saved']) {
  by('operator-parse').elements[name].addEventListener('change',refreshParseOptions);
}
handle(by('operator-parse'),'submit',async e=>{
  const form=e.currentTarget, data=new FormData(form);
  const saved=data.get('saved');
  const stages=saved?state.parses.find(row=>row.id===saved).body.stages:data.getAll('stage');
  if(!stages.length) throw new Error('请选择至少一个解析阶段');
  const result=await api('/api/parse/run',{id:data.get('id'),key:saved||'parse-'+crypto.randomUUID(),
    stages,retry:data.has('retry')});
  parsedBinding={source:result.source,revision:result.revision};
  by('parsed').replaceChildren(...result.parts.map(part=>{
    const group=el('details');
    group.open=true;
    group.append(el('summary',part.stage+' · '+part.segments.length+' 个片段'),...part.segments.map(spanCard));
    return group;
  }));
  await refresh();
  form.elements.saved.value=result.id;
  refreshParseOptions();
  return '解析完成 · '+result.parts.map(part=>part.stage).join(' / ');
});
handle(by('candidate-form'),'submit',async e=>{
  if(!candidateRef) throw new Error('请先从证据片段辅助抽卡');
  const data=object(e.currentTarget);
  try {data.facets=JSON.parse(data.facets);}
  catch {throw new Error('分类维度需要有效的 JSON 对象');}
  for(const name of Object.keys(listFields)) data[name]=data[name].split('\n').map(v=>v.trim()).filter(Boolean);
  await api('/api/unit-draft',{...data,ref:candidateRef});
  clearCandidate();
  await refresh();
  return '候选知识卡已保存，等待审核。';
});
handle(by('merge-form'),'submit',async e=>{
  const form=e.currentTarget, data=new FormData(form), members=data.getAll('members');
  if(members.length<2) throw new Error('请选择至少两张知识卡');
  const originals=members.map(id=>state.units.find(unit=>unit.id===id).body);
  const target={id:data.get('id'),title:data.get('title'),statement:data.get('statement'),facets:{}};
  for(const original of originals) {
    for(const [key,values] of Object.entries(original.facets)) {
      target.facets[key]=[...new Set([...(target.facets[key]||[]),...values])];
    }
  }
  for(const key of ['objectives','prerequisites','risks']) target[key]=[...new Set(originals.flatMap(unit=>unit[key]))];
  await api('/api/unit/merge',{target,members,reviewer:data.get('reviewer'),note:data.get('note')});
  form.reset();
  await refresh();
  return '合并卡已保存，等待审核。';
});
handle(by('relate-form'),'submit',async e=>{
  await api('/api/unit/relate',object(e.currentTarget));
  await refresh();
  return '知识关系已记录。';
});
refresh().then(()=>message('本地工作区 '+state.workspace)).catch(error=>message(error.message,true));
