'use strict';
const $ = id => document.getElementById(id);
const ns = 'http://www.w3.org/2000/svg';
const state = {data: null, hasResults: false, time: 0, playing: false, selected: null, frame: null, last: null, dirty: false};
const labels = {pre_moving: '대피 전 대기', walking: '대피중', waiting: '판단 후 대기', queueing: '통로 진입 대기', on_stairs: '계단 이동', on_gate:'개찰구 통과', evacuated: '대피 완료', incapacitated:'가스 노출로 대피 불능',visibility_blocked:'시야 확보 불가'};
const liveStatsLabels = {pre_moving:'대피 전',evacuating:'대피중',evacuated:'대피 완료',incapacitated:'대피 불능'};
const colors = {pre_moving: '#e6d68d', walking: '#74e0bb', waiting: '#efb35d', queueing: '#efb35d', on_stairs: '#91baff', on_gate: '#74e0bb', evacuated: '#6c9691', incapacitated:'#b91c1c',visibility_blocked:'#ff4e88'};
const actionLabels = {continue: '계속 이동', hurry: '서두르기', wait: '2초 기다리기', reroute: '다른 경로로 우회', overtaking:'추월 시도',overtake:'추월 시도'};
function el(tag, attrs = {}, text = '') {
  const node = document.createElement(tag);
  Object.entries(attrs).forEach(([key, value]) => node.setAttribute(key, value));
  node.textContent = text;
  return node;
}
function svg(tag, attrs = {}, text = '', parent = $('map')) {
  const node = document.createElementNS(ns, tag);
  Object.entries(attrs).forEach(([key, value]) => node.setAttribute(key, value));
  node.textContent = text;
  parent.append(node);
  return node;
}
// Screen height follows physical floor order. B1 is mirrored so street stairs face upward.
function xy(p){return stationXY(p);}
let playbackFrame=null;
function frameEntry(agent,time) {
  if(time!==state.time)return null;
  if(!playbackFrame||playbackFrame.data!==state.data||playbackFrame.time!==time)
    playbackFrame={data:state.data,time,agents:new WeakMap()};
  let value=playbackFrame.agents.get(agent);
  if(!value){value={};playbackFrame.agents.set(agent,value);}
  return value;
}
function position(agent,time) {
  const entry=frameEntry(agent,time);
  if(!entry)return calculatePosition(agent,time);
  return entry.position||(entry.position=calculatePosition(agent,time));
}
function calculatePosition(agent, time) {
  const p=calculatePhysicalPosition(agent,time);
  if(agent.incapacitated_at_s!=null&&time>=agent.incapacitated_at_s)
    return {...p,physical_status:p.status,status:'incapacitated'};
  if(p.status==='walking'&&visibilityBlockedAt(agent,time))
    return {...p,physical_status:p.status,status:'visibility_blocked'};
  return p;
}
function visibilityBlockedAt(agent,time) {
  const history=agent.visibility_blocked_history||[];
  let lo=0,hi=history.length;
  while(lo<hi){const mid=(lo+hi)>>1;if(history[mid].time_s<=time)lo=mid+1;else hi=mid;}
  return lo>0&&history[lo-1].blocked;
}
function smokeObscuredAt(agent,time,p) {
  const history=state.hazardByAgent?.get(agent.agent_id)||[];
  let lo=0,hi=history.length;
  while(lo<hi){const mid=(lo+hi)>>1;if(history[mid].time_s<=time)lo=mid+1;else hi=mid;}
  const sample=history[lo-1];
  if(!sample||time-sample.time_s>1.05)return false;
  const physicalStatus=p.physical_status||p.status;
  const sameLocation=physicalStatus==='on_stairs'
    ?sample.stair_id===p.segment?.stair_id
    :sample.floor===p.floor&&!sample.stair_id;
  // 기존 연기 관측의 opaque 기준을 사용하며, 이동 속도와는 무관하다.
  return sameLocation&&sample.extinction_per_m>=1;
}
function gasExposureAt(agent,time) {
  const history=agent.gas_exposure_history||[];
  let lo=0,hi=history.length;
  while(lo<hi){const mid=(lo+hi)>>1;if(history[mid].time_s<=time)lo=mid+1;else hi=mid;}
  return lo?history[lo-1]:null;
}
function calculatePhysicalPosition(agent, time) {
  const final = agent.segments.at(-1);
  if (agent.evacuation_time_s!=null&&time >= agent.evacuation_time_s) return {status: 'evacuated', floor: 'OUTSIDE', pos: xy(final.to), segment: null};
  let lo = 0, hi = agent.segments.length - 1, s;
  while (lo <= hi) {const mid = (lo + hi) >> 1, candidate = agent.segments[mid];
    if (time < candidate.start) hi = mid - 1;
    else if (time >= candidate.end) lo = mid + 1;
    else {s = candidate; break;}}
  if(!s&&final&&time>=final.end)s=final;
  if (!s) return {status: 'pre_moving', floor: 'B2', pos: xy(agent.spawn), segment: null};
  const duration = s.status === 'on_stairs' ? state.data.scenario.stairs.find(stair => stair.id === s.stair_id).travel_time_s : s.end - s.start;
  const a = xy(s.from), b = xy(s.to); let p = Math.min(1, (time - s.start) / duration);
  if(s.stair_motion){let l=0,h=s.stair_motion.length-1;while(l<h){const m=Math.ceil((l+h)/2);if(s.stair_motion[m][0]<=time)l=m;else h=m-1;}const u=s.stair_motion[l],v=s.stair_motion[Math.min(l+1,s.stair_motion.length-1)];p=u[1]+(v[1]-u[1])*(v[0]>u[0]?(time-u[0])/(v[0]-u[0]):0);}
  return {status: s.status, floor: s.status === 'on_stairs' ? '층간 연결' : s.from.floor,
    pos: {x: a.x + (b.x - a.x) * p, y: a.y + (b.y - a.y) * p}, segment: s, progress: p};
}
function agentVisual(agent,time=state.time) {
  const entry=frameEntry(agent,time);
  if(!entry)return calculateAgentVisual(agent,time);
  return entry.visual||(entry.visual=calculateAgentVisual(agent,time));
}
function prepareManoeuvres(data) {
  const diagnostics=data.movement_diagnostics||{},events=[
    ...(diagnostics.counterflow_recoveries||[]),
    ...(diagnostics.overtake_plans||[]).map(e=>({...e,action:'overtaking'}))
  ];
  const navigation=new Map(),byAgent=new Map();
  for(const row of data.navigation_updates||[]){
    if(!navigation.has(row.agent_id))navigation.set(row.agent_id,[]);
    navigation.get(row.agent_id).push(row);
  }
  const agents=new Map(data.agents.map(a=>[a.agent_id,a]));
  for(const event of events){
    const action=event.action||(event.cause==='visible_gate_approach_yield'?'yielding'
      :event.cause==='visible_person_blocking_path'?'overtaking':null);
    if(!['yielding','overtaking'].includes(action))continue;
    const agent=agents.get(event.agent_id);if(!agent)continue;
    let end=event.end_s;
    if(!Number.isFinite(end)){
      // 종료 시각이 없는 이전 결과는 경유점 도달·경로 변경·이동 중단으로 구간을 복원한다.
      end=Math.min(data.replay_duration_s??data.summary?.total_time_s??agent.segments.at(-1)?.end??event.time_s,
        agent.evacuation_time_s??Infinity,agent.incapacitated_at_s??Infinity);
      for(const row of navigation.get(event.agent_id)||[])
        if(row.time_s>event.time_s)end=Math.min(end,row.time_s);
      for(const next of events)
        if(next.agent_id===event.agent_id&&next.time_s>event.time_s)end=Math.min(end,next.time_s);
      for(const row of agent.visibility_blocked_history||[])
        if(row.blocked&&row.time_s>=event.time_s)end=Math.min(end,row.time_s);
      const last=event.waypoints?.at(-1),radius=event.waypoints?.length===1 ? .08 : .2;
      for(const segment of agent.segments){
        if(segment.end<=event.time_s)continue;
        if(segment.start>=end)break;
        if(segment.status!=='walking'||segment.from.floor!==event.floor){end=Math.min(end,segment.start);break;}
        if(last&&Math.hypot(segment.to.x-last[0],segment.to.y-last[1])<=radius){end=Math.min(end,segment.end);break;}
      }
    }
    if(end<=event.time_s)continue;
    if(!byAgent.has(event.agent_id))byAgent.set(event.agent_id,[]);
    byAgent.get(event.agent_id).push({start_s:event.time_s,end_s:end,action});
  }
  for(const rows of byAgent.values())rows.sort((a,b)=>a.start_s-b.start_s);
  return byAgent;
}
function manoeuvreAt(agent,time) {
  const rows=state.manoeuvresByAgent?.get(agent.agent_id)||[];
  let lo=0,hi=rows.length;
  while(lo<hi){const mid=(lo+hi)>>1;if(rows[mid].start_s<=time)lo=mid+1;else hi=mid;}
  const event=rows[lo-1];
  return event&&time<event.end_s?event.action:null;
}
function calculateAgentVisual(agent,time) {
  const p=position(agent,time),s=p.segment;
  let speed=0;
  if(s&&p.status==='walking')speed=Math.hypot(s.to.x-s.from.x,s.to.y-s.from.y)/Math.max(.001,s.end-s.start);
  if(s&&p.status==='on_stairs'){
    const dt=Math.min(.35,Math.max(.001,time-s.start)),past=position(agent,Math.max(s.start,time-dt));
    speed=Math.max(0,p.progress-past.progress)*state.data.scenario.stairs.find(x=>x.id===s.stair_id).length_m/dt;
  }
  const slow=speed<.25||['pre_moving','waiting','queueing'].includes(p.status);
  const manoeuvre=p.status==='walking'?manoeuvreAt(agent,time):null;
  const overtaking=p.status==='walking'&&(manoeuvre==='overtaking'||(state.overtakesByAgent?.get(agent.agent_id)||[]).some(e=>e.start_s<=time&&time<e.time_s));
  const obscured=p.status==='visibility_blocked'||smokeObscuredAt(agent,time,p);
  const kind=p.status==='incapacitated'?'incapacitated':p.status==='evacuated'?'evacuated':obscured?'visibility_blocked':manoeuvre==='yielding'?'yielding':overtaking?'overtaking':slow?'slow':'moving';
  return {p,speed,kind,color:{slow:'#efb35d',yielding:'#efb35d',visibility_blocked:'#ff4e88',overtaking:'#8050e4',moving:'#138eff',evacuated:'#7c8797',incapacitated:'#b91c1c'}[kind],
    label:kind==='visibility_blocked'?'시야 차단':kind==='yielding'?'양보 중':kind==='overtaking'?'추월 중':kind==='slow'&&p.status==='walking'?'정지·서행':kind==='slow'&&p.status==='on_stairs'?'계단 위 정지·서행':labels[p.status]};
}
function buildMap(){buildStationMap();}
function select(id) {
  state.selected = id;
  const agent = state.data.agents.find(a => a.agent_id === id);
  if (state.data.scenario.drawing) stationSelectAgent(agent);
  $('personTitle').textContent = agent.persona.occupation;
  $('personDescription').textContent = `${agent.persona.sex ? `${agent.persona.sex} · ` : ''}${agent.persona.age}세`;
  document.querySelectorAll('.persona-list button').forEach(b => b.classList.toggle('selected', +b.dataset.id === id));
  document.querySelectorAll('.persona-list button').forEach(b=>b.setAttribute('aria-pressed',String(+b.dataset.id===id)));
  if($('selectedAgentBadge'))$('selectedAgentBadge').textContent=`#${id}`;
  draw();
}
let selectedRouteFrame=null;
function drawSelectedRoute() {
  if(!$('selectedRoute')||window.station3D?.ready)return;
  const agent=state.data.agents.find(a=>a.agent_id===state.selected);if(!agent)return;
  if(selectedRouteFrame?.agent===agent&&selectedRouteFrame.time===state.time)return;
  selectedRouteFrame={agent,time:state.time};
  const layer = $('selectedRoute'); layer.replaceChildren();
  let path = '', last = null;
  const floorPaths = {};
  for (const s of agent.segments) {
    if(s.start>=state.time)break;
    if (s.status !== 'walking') {last = null; continue;}
    const fraction=Math.min(1,(state.time-s.start)/(s.end-s.start));
    const end={...s.to,x:s.from.x+fraction*(s.to.x-s.from.x),y:s.from.y+fraction*(s.to.y-s.from.y)};
    const a = xy(s.from), b = xy(end);
    if (state.data.scenario.drawing) {
      floorPaths[s.from.floor] = (floorPaths[s.from.floor] || '') + `M${a.x},${a.y}L${b.x},${b.y}`;
      continue;
    }
    if (!last || last.x !== a.x || last.y !== a.y) path += `M${a.x},${a.y}`;
    path += `L${b.x},${b.y}`; last = b;
  }
  if (state.data.scenario.drawing) {
    for (const [floor,d] of Object.entries(floorPaths)) svg('path', {'data-map-floor':floor,d,stroke:'#ffffff44','stroke-width':1.5,fill:'none'},'',layer);
  } else svg('path', {d: path, stroke: '#ffffff44', 'stroke-width': 1.5, fill: 'none'}, '', layer);
}
function fact(parent, key, value) {const item = el('div'); item.append(el('small', {}, key), el('b', {}, value)); parent.append(item);}
function drawInspector(){drawPrivateInspector();}
function drawFire() {
  const fire = state.data.fire;
  if (!fire?.enabled) return;
  const mode = $('fieldMode').value, key = `${mode}-${Math.floor(state.time*5)}`;
  if (state.lastFireDraw === key) return;
  state.lastFireDraw = key;
  const frames = fire.frames;
  let hi = frames.findIndex(f => f.time_s >= state.time);
  if (hi < 0) hi = frames.length-1;
  const a = frames[Math.max(0,hi-1)], b = frames[hi];
  const w = a === b ? 0 : (state.time-a.time_s)/(b.time_s-a.time_s);
  let maxK = 0, maxT = 20;
  state.fireCells.forEach((node,i) => {
    const k = a.k[i]+w*(b.k[i]-a.k[i]), t = a.temperature_c[i]+w*(b.temperature_c[i]-a.temperature_c[i]);
    maxK = Math.max(maxK,k); maxT = Math.max(maxT,t);
    node.setAttribute('fill', mode === 'temperature' ? `hsl(${Math.max(0,50-(t-20)/180*50)} 95% 55%)` : '#9ba9b3');
    node.setAttribute('opacity', mode === 'none' ? 0 : mode === 'temperature' ? Math.max(0,Math.min(.85,(t-20)/180)) : Math.min(.85,1-Math.exp(-2*k)));
  });
  const ft = state.time+fire.metadata.fire.evacuation_start_s;
  if($('fireClock'))$('fireClock').textContent = `발화 후 ${ft.toFixed(1)}초 · 대피 ${state.time.toFixed(1)}초 | ${mode==='volume'?'보행 높이 단면':'표시 영역'} 최대 K ${maxK.toFixed(2)} /m · 최고 ${maxT.toFixed(1)}°C`;
  if($('fireSpreadStatus'))$('fireSpreadStatus').textContent=(fire.metadata.fire.stages||[]).map(s=>`${s.label||(s.car_id!=null?`${s.car_id}호차`:s.id==='stair_entrance'?'계단 입구':s.id==='platform_approach'?'승강장 접근부':'확대 화원')} · ${ft<s.start_s?'발화 전':ft<s.full_s?'발화·성장 중':'입력한 연소 단계'}`).join(' → ');
  const closedStairs=(fire.metadata.fire.stair_closures||[]).filter(s=>ft>=s.start_s);
  if($('fireSpreadStatus')&&closedStairs.length)$('fireSpreadStatus').textContent+=` | ${closedStairs.map(s=>s.stair_id).join(', ')} 계단 신규 진입 불가`;
}
function draw() {
  if (!state.data) return;
  drawSelectedRoute();
  drawFire();
  const counts = {pre_moving:0,evacuating:0,evacuated:0,incapacitated:0}, stairCounts = {}, grouped = {};
  for (const stair of state.data.scenario.stairs) stairCounts[stair.id] = {queueing: 0, on_stairs: 0};
  for (const agent of state.data.agents) {
    const p = position(agent, state.time), g = $(`agent-${agent.agent_id}`);
    const category=p.status==='visibility_blocked'?'incapacitated':p.status==='pre_moving'||p.status==='evacuated'||p.status==='incapacitated'?p.status:'evacuating';
    counts[category]++;
    if (stairCounts[p.segment?.stair_id] && ['queueing', 'on_stairs'].includes(p.status)) stairCounts[p.segment.stair_id][p.status]++;
    // Spread only completed agents; live queues retain their actual JuPedSim coordinates.
    let dx = 0, dy = 0;
    if (p.status === 'evacuated') {
      const key = `${p.status}-${p.segment?.stair_id || agent.exit_id}`;
      const i = grouped[key] || 0; grouped[key] = i + 1;
      dx = (i % 5 - 2) * 21; dy = -Math.floor(i / 5) * 23;
    }
    if(g){
      g.setAttribute('transform', `translate(${p.pos.x + dx},${p.pos.y + dy})`);
      const circle = g.querySelector('circle'); circle.setAttribute('fill', agentVisual(agent).color);
      circle.setAttribute('stroke', state.selected === agent.agent_id ? '#ffffff' : '#102127');
      circle.setAttribute('stroke-width', state.selected === agent.agent_id ? 3 : 2);
      g.setAttribute('aria-label', `페르소나 ${agent.agent_id}, ${labels[p.status]}`);
    }
    if(state.data.scenario.drawing){const visual=agentVisual(agent);const dot=document.querySelector(`.persona-list button[data-id="${agent.agent_id}"] .agent-status-dot`);if(dot)dot.style.background=visual.color;}
  }
  for (const [id, count] of Object.entries(stairCounts)) if($(`live-${id}`)) $(`live-${id}`).textContent = `대기 ${count.queueing} · 이동 ${count.on_stairs}`;
  $('clock').textContent = `${state.time.toFixed(1)}초`; $('time').value = state.time;
  const statsKey=JSON.stringify(counts);
  if(state.liveStatsKey!==statsKey){state.liveStatsKey=statsKey;$('liveStats').replaceChildren(...Object.entries(liveStatsLabels).map(([key, label]) => {
    const span = el('span', {}, `${label} `); span.append(el('b', {}, `${counts[key]}명`)); return span;
  }));}
  drawInspector();
  if (state.data.scenario.drawing) drawStationView();
}
function stop() {state.playing = false; state.last = null; if (state.frame !== null) cancelAnimationFrame(state.frame); state.frame = null; $('play').textContent = '▶'; $('play').setAttribute('aria-label', '재생');}
function seekToTime(time) {
  if(!state.hasResults||!Number.isFinite(time))return;
  stop();
  const duration=state.data.replay_duration_s||state.data.summary.total_time_s;
  state.time=Math.max(0,Math.min(time,duration));
  state.inspectorKey=null;
  draw();
}
function animate(now) {
  if (!state.playing) return;
  if (state.last !== null) state.time += (now - state.last) / 1000 * Number($('speed').value);
  state.last = now;
  const duration=state.data.replay_duration_s||state.data.summary.total_time_s;
  if (state.time >= duration) {state.time = duration; stop();}
  draw();
  if (state.playing) state.frame = requestAnimationFrame(animate);
}
const agentTraitFilters=new Map();
function matchesAgentTraits(agent){
  for(const [name,levels] of agentTraitFilters){
    if(levels.size&&!levels.has(agent.experimental_profile?.traits?.[name]?.level))return false;
  }
  return true;
}
function updateTraitFilters(){
  const tags=$('activeTraitFilters');tags.replaceChildren();
  for(const [name,label] of Object.entries(traitNames)){
    const selected=agentTraitFilters.get(name)||new Set();
    for(const button of document.querySelectorAll(`#traitFilterOptions [data-trait="${name}"] button`))
      button.setAttribute('aria-pressed',String(selected.has(button.dataset.level)));
    if(!selected.size)continue;
    const levels=Object.entries(traitLevels).filter(([level])=>selected.has(level)).map(([,text])=>text).join('·');
    const tag=el('button',{type:'button',class:'active-trait-filter','aria-label':`${label} ${levels} 조건 해제`});
    tag.append(el('span',{},`${label} · ${levels}`),el('span',{'aria-hidden':'true'},'×'));
    tag.addEventListener('click',()=>{agentTraitFilters.delete(name);updateTraitFilters();$('toggleTraitFilters').focus();});
    tags.append(tag);
  }
  tags.hidden=!tags.childElementCount;
  sortAgentList();
  if(state.data){
    const visible=state.data.agents.filter(matchesAgentTraits);
    if(visible.length&&!visible.some(a=>a.agent_id===state.selected)){
      const first=$('personaList').querySelector('button:not([hidden])');
      if(first)select(Number(first.dataset.id));
    }
  }
}
function positionTraitFilters(){
  const popover=$('agentTraitFilters');if(!popover.matches(':popover-open'))return;
  const anchor=$('toggleTraitFilters').getBoundingClientRect(),box=popover.getBoundingClientRect();
  popover.style.left=`${Math.max(12,Math.min(anchor.left,innerWidth-box.width-12))}px`;
  const top=anchor.top-box.height-8;
  popover.style.top=`${Math.max(12,Math.min(top,innerHeight-box.height-12))}px`;
}
function initializeTraitFilters(){
  for(const [name,label] of Object.entries(traitNames)){
    const id=`trait-filter-${name}`,row=el('div',{class:'trait-filter-row','data-trait':name,role:'group','aria-labelledby':id});
    const options=el('div',{class:'trait-filter-levels'});
    for(const [level,text] of Object.entries(traitLevels)){
      const button=el('button',{type:'button','data-level':level,'aria-label':`${label} ${text}`,'aria-pressed':'false'},text);
      button.addEventListener('click',()=>{
        const selected=agentTraitFilters.get(name)||new Set();
        if(selected.has(level))selected.delete(level);else selected.add(level);
        if(selected.size)agentTraitFilters.set(name,selected);else agentTraitFilters.delete(name);
        updateTraitFilters();
      });
      options.append(button);
    }
    row.append(el('span',{id},label),options);$('traitFilterOptions').append(row);
  }
  $('agentTraitFilters').addEventListener('toggle',positionTraitFilters);
  window.addEventListener('resize',positionTraitFilters);
}
function sortAgentList(){
  if(!state.data)return;
  const mode=$('agentSort')?.value||'number',agents=[...state.data.agents];
  agents.sort((a,b)=>{
    if(mode==='speed_desc'||mode==='speed_asc'){
      const aKnown=Number.isFinite(a.desired_speed_mps),bKnown=Number.isFinite(b.desired_speed_mps);
      if(aKnown!==bKnown)return aKnown?-1:1;
      if(aKnown&&a.desired_speed_mps!==b.desired_speed_mps)
        return (mode==='speed_desc'?-1:1)*(a.desired_speed_mps-b.desired_speed_mps);
    }
    return a.agent_id-b.agent_id;
  });
  const list=$('personaList'),buttons=new Map([...list.children].map(b=>[b.dataset.id,b]));
  list.append(...agents.map(a=>buttons.get(String(a.agent_id))));
  let matchingCount=0;
  for(const agent of agents){
    const matches=matchesAgentTraits(agent);
    buttons.get(String(agent.agent_id)).hidden=!matches;
    if(matches)matchingCount++;
  }
  $('agentListCount').textContent=`${matchingCount}명`;
  $('agentFilterEmpty').hidden=matchingCount>0;
  list.scrollTop=0;
}
function calculationSettings() {
  const stairs = [...document.querySelectorAll('[data-stair-id]')].map(card => ({id: card.dataset.stairId, ...Object.fromEntries([...card.querySelectorAll('input')].map(input => [input.name, Number(input.value)]))}));
  const settings={stairs, behavior_mode: $('behaviorMode').value, profile_method: ['gemma','qwen'].includes($('behaviorMode').value)?'full_persona':'keyword_candidates', agent_count: Number($('agentCount').value), fire_mode: $('fireMode').value==='stair_fire'?'fds':$('fireMode').value};
  if(document.body.dataset.station==='gaehwasan'){
    settings.scenario_id=$('fireMode').value==='stair_fire'?'gaehwasan_stair_fire':'gaehwasan';
    settings.duration_s=Number($('durationSeconds').value);
    settings.profile_method='full_persona_v4';
    settings.population_id=(settings.scenario_id==='gaehwasan'&&settings.agent_count===100)?'100_stair_offset_30m_25':'200_normal_evac';
    settings.enable_overtaking=true;
  }
  return settings;
}
function updateDurationOptions(){
  const duration=$('durationSeconds');if(!duration)return;
  const stairFire=$('fireMode').value==='stair_fire';
  for(const option of duration.options)option.disabled=stairFire&&option.value==='600';
  if(stairFire&&duration.value==='600')duration.value='500';
  $('fireMode').title=$('fireMode').selectedOptions[0]?.textContent||'';
}
function customStationReplay() {
  return document.body.dataset.station==='gaehwasan'&&!!state.data?.summary&&
    !!state.data.scenario?.station_slug&&state.data.scenario.station_slug!=='gaehwasan';
}
function calculationEnabled(){
  if(document.body.dataset.staticReplay==='true')return document.body.dataset.staticMultiReplay==='true';
  if(state.data?.scenario.simulation_enabled===false)return false;
  if(document.body.dataset.station==='gaehwasan')return !customStationReplay()||state.data.scenario.station_slug==='gaehwasan_stair_fire';
  return state.data?.calculation_available!==false;
}
function updateCalculationMessage() {
  state.dirty = JSON.stringify(calculationSettings()) !== state.resultSettings;
  const previewOnly = !!state.data?.artifact_status?.preview_only;
  const savedReplay = ['stored_replay','static_replay'].includes(state.data?.artifact_status?.mode);
  const fallbackCount=(state.data?.decisions||[]).filter(decision=>decision.source==='fallback').length;
  const notices=[];
  if(state.data?.artifact_status?.audit_review)notices.push(state.data.artifact_status.audit_review_reason==='movement_stall'?'이동 정체 검토 필요':'계산 결과 검토 필요');
  if(fallbackCount)notices.push(`대체 판단 ${fallbackCount}건 포함`);
  $('message').className = '';
  const dirtyText=document.body.dataset.staticMultiReplay==='true'?'설정 변경됨 · 시뮬레이션 계산으로 저장 결과를 전환할 수 있습니다':'설정 변경됨 · 새 결과로 계산할 수 있습니다';
  $('message').textContent = previewOnly?'역사 지도 표시 완료 · 재생 데이터 불러오는 중':state.dirty?dirtyText:savedReplay?`저장 결과 재생${notices.length?' · '+notices.join(' · '):''}`:state.hasResults?'':$('behaviorRun').disabled?'계산 사용 불가':'계산 준비';
  $('message').title = previewOnly?'역사 구조를 먼저 표시하고 저장된 이동·연기·판단 기록을 불러오고 있습니다.':customStationReplay()?state.data.scenario.fire?.notice||state.data.scenario.name:state.dirty?'':savedReplay?'선택한 설정으로 계산해 저장한 결과입니다. 저장된 이동·연기·판단 기록을 재생합니다.':state.data?.backend_notice||'';
}
function showResults(data) {
  const mapOnlyPreview = !!(data.artifact_status?.preview_only && data.artifact_status?.skip_stale_summary);
  if (mapOnlyPreview) {
    playbackFrame = null; state.liveStatsKey = null; resetPrivatePlayback(data);
    stop(); state.data = { ...data, agents: [] }; state.hasResults = false; state.time = 0; state.inspectorKey = null;
    state.dirty = false; updateCalculationMessage(); buildMap();
    return;
  }
  playbackFrame=null;state.liveStatsKey=null;resetPrivatePlayback(data);
  stop(); state.data = data; state.hasResults=!!data.summary; state.time = 0;state.inspectorKey=null;
  state.inspectorKey=null;state.overtakesByAgent=new Map();
  state.manoeuvresByAgent=prepareManoeuvres(data);
  for(const e of data.movement_diagnostics?.overtakes||[]){if(!state.overtakesByAgent.has(e.passing_agent))state.overtakesByAgent.set(e.passing_agent,[]);state.overtakesByAgent.get(e.passing_agent).push(e);}
  state.hazardByAgent = new Map();
  for (const h of data.hazard_history || []) {
    if (!state.hazardByAgent.has(h.agent_id)) state.hazardByAgent.set(h.agent_id, []);
    state.hazardByAgent.get(h.agent_id).push(h);
  }
  const summary = data.summary || data.preview_summary;
  $('metrics').replaceChildren();
  {
    const completed=summary?(summary.completed_count??data.agents.filter(a=>a.evacuation_time_s!=null).length):null;
    const counts=[['대피 완료',completed],['미완료',summary?(summary.count??data.agents.length)-completed:null]];
    const exits=new Set([...Object.keys(data.scenario.exit_labels||{}),...Object.keys(summary?.exit_split||{})]);
    for(const id of exits)counts.push([data.scenario.exit_labels?.[id]||id,summary?(summary.exit_split?.[id]??0):null]);
    const grid=el('div',{class:'result-grid'});
    for(const [label,value] of counts){
      const card=el('div',{class:'result-card'});
      card.append(el('small',{},label),el('strong',{},value??'—'),el('em',{},'명'));grid.append(card);
    }
    $('metrics').append(grid);
  }
  // Round the control endpoint up; browsers may truncate arbitrary float maxima.
  const duration=data.replay_duration_s||summary?.total_time_s||0;
  $('time').max = Math.ceil(duration * 10) / 10; $('endTime').textContent = summary?`${duration.toFixed(1)}초`:'—';
  $('personaList').replaceChildren(...data.agents.map(a => {
    const speed=Number.isFinite(a.desired_speed_mps)?`${a.desired_speed_mps.toFixed(2)}m/s`:'계산 대기';
    const b=el('button',{'data-id':a.agent_id,'aria-label':`페르소나 ${a.agent_id} 선택`,title:`#${a.agent_id} · ${a.persona.occupation} · ${a.persona.age}세 · 목표 이동 속도 ${speed}`});
    if(data.scenario.drawing)b.append(el('span',{class:'agent-status-dot'}),el('span',{class:'agent-list-id'},`#${a.agent_id}`),el('span',{class:'agent-list-job'},a.persona.occupation),el('span',{class:'agent-list-age'},`${a.persona.age}세`));else b.textContent=a.agent_id;
    b.addEventListener('click',()=>select(a.agent_id));return b;
  }));
  sortAgentList();
  if(summary){
    const mode=data.behavior?.mode||'off';
    $('behaviorMode').value=['gemma','qwen'].includes(mode)?(document.body.dataset.station==='gaehwasan'?'gemma':'qwen'):mode;
    const gemmaOption=$('behaviorMode')?.querySelector('option[value="gemma"], option[value="qwen"]');
    if(gemmaOption&&data.behavior?.model)gemmaOption.textContent=data.behavior.model;
    if($('behaviorMode'))$('behaviorMode').title=$('behaviorMode').selectedOptions[0]?.textContent||'';
  }
  $('agentCount').value=String(data.agents.length);
  if(summary)$('fireMode').value=data.fire?.enabled||data.fire?.metadata?.fire?(data.scenario.station_slug==='gaehwasan_stair_fire'?'stair_fire':'fds'):'off';
  if(document.body.dataset.station==='gaehwasan'){
    $('fireMode').title=$('fireMode').selectedOptions[0]?.textContent||'';
    if(document.body.dataset.staticReplay!=='true'){
      const requested=Number(data.termination?.requested_duration_s||data.computation?.requested_duration_s||500);
      const requestedValue=String(Math.round(requested));
      const durSelect=$('durationSeconds');
      durSelect.value=[...durSelect.options].some(o=>o.value===requestedValue)?requestedValue:'500';
      updateDurationOptions();
    }
  }
  $('decisionLog')?.replaceChildren();
  for (const id of ['play', 'reset', 'time', 'download', 'openAnalyticsModal']) if($(id)) $(id).disabled = !state.hasResults;
  for(const id of ['run','behaviorRun'])if($(id))$(id).disabled=!calculationEnabled();
  $('behaviorRun').textContent='시뮬레이션 계산';
  state.resultSettings = JSON.stringify(calculationSettings());
  updateCalculationMessage();
  const visible=data.agents.filter(matchesAgentTraits);
  const selected=visible.find(a=>a.agent_id===state.selected)||visible[0]||data.agents.find(a=>a.agent_id===state.selected)||data.agents[0];
  state.dirty = false; buildMap(); select(selected.agent_id);
  if($('analyticsModal')?.open&&state.hasResults)renderAnalyticsModal();
}
async function submitSavedRun(payload){
  const send=body=>fetch('/api/gaehwasan/runs',{cache:'no-store',method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const response=await send(payload);
  if(response.status!==422)return response;
  const problem=await response.clone().json();
  if(!Array.isArray(problem.detail)||!problem.detail.length)return response;
  const compatible={...payload};
  // 요청 형식이 이전 API에서 거절됐을 때만 해당 필드를 당시 설정으로 바꾼다.
  for(const error of problem.detail){
    const field=error.loc?.at(-1);
    if(error.type==='literal_error'&&field==='behavior_mode'&&error.input==='gemma')
      compatible.behavior_mode='qwen';
    else if(error.type==='literal_error'&&field==='profile_method'&&error.input==='full_persona_v4')
      compatible.profile_method=payload.behavior_mode==='off'?'keyword_candidates':'full_persona';
    else if(error.type==='extra_forbidden'&&['population_id','enable_overtaking'].includes(field))
      delete compatible[field];
    else
      return response;
  }
  return send(compatible);
}
async function waitForSavedRun(job,seconds){
  if(job.state==='completed'){
    const response=await fetch(job.replay_url,{cache:'no-store'});
    if(response.ok){const saved=new URL(location.href);saved.searchParams.set('result',job.run_id);saved.searchParams.delete('running');history.replaceState(null,'',saved);}
    return response;
  }
  const waiting=new URL(location.href);waiting.searchParams.set('running',job.run_id);history.replaceState(null,'',waiting);
  for(;;){
    const statusResponse=await fetch(job.status_url,{cache:'no-store'});
    if(!statusResponse.ok)throw new Error('계산 진행 상태를 확인할 수 없습니다.');
    const progress=await statusResponse.json();
    $('message').textContent=`${progress.status} · ${Number(progress.simulation_time_s||0).toFixed(1)}/${progress.requested_duration_s||seconds||500}초 · ${job.run_id}`;
    if(progress.state==='failed'){
      waiting.searchParams.delete('running');history.replaceState(null,'',waiting);
      throw new Error(progress.error||'계산이 중단됐습니다.');
    }
    if(progress.state==='completed'){
      const response=await fetch(`/api/gaehwasan/history/${job.run_id}`,{cache:'no-store'});
      if(response.ok){waiting.searchParams.set('result',job.run_id);waiting.searchParams.delete('running');history.replaceState(null,'',waiting);}
      return response;
    }
    await new Promise(resolve=>setTimeout(resolve,2000));
  }
}
async function load(payload) {
  if(payload&&!calculationEnabled()){updateCalculationMessage();return;}
  if(payload&&document.body.dataset.station==='gaehwasan'&&state.hasResults&&
      state.resultSettings===JSON.stringify(payload)&&(document.body.dataset.staticMultiReplay==='true'||/^[0-9]{8}T[0-9]{6}$/.test(new URL(location.href).searchParams.get('result')||''))){
    seekToTime(0);updateCalculationMessage();openAnalyticsModal();return;
  }
  const running=new URL(location.href).searchParams.get('running');
  const resumed=!payload&&document.body.dataset.station==='gaehwasan'&&/^[0-9]{8}T[0-9]{6}$/.test(running||'');
  const lockedInputs=(payload||resumed)?[...$('stairsForm').querySelectorAll('input,select')].filter(input=>!input.disabled):[];
  for(const input of lockedInputs)input.disabled=true;
  $('behaviorRun').disabled = true;
  stop(); ($('run')||{}).disabled = true; $('message').className = ''; $('message').title=''; $('message').textContent = payload?'계산 중':'불러오는 중';
  try {
    if(document.body.dataset.staticReplay==='true'){
      if(payload&&document.body.dataset.staticMultiReplay!=='true')throw new Error('이 페이지는 저장된 결과를 재생합니다.');
      if(payload)$('message').textContent='저장 결과 불러오는 중';
      showResults(await loadPublishedReplay(payload||null));
      if(payload&&state.hasResults)openAnalyticsModal();
      return;
    }
    const station=document.body.dataset.station||'gaehwasan';
    const requestedRun=new URL(location.href).searchParams.get('result');
    const historyRun=!payload&&station==='gaehwasan'&&/^[0-9]{8}T[0-9]{6}$/.test(requestedRun||'')?requestedRun:null;
    let endpoint=historyRun?`/api/gaehwasan/history/${historyRun}`:`/api/${station}`;
    let replayPromise=null;
    if(!payload&&!resumed&&historyRun&&station==='gaehwasan'){
      replayPromise=fetch(endpoint,{cache:'no-store'});
      endpoint='/api/gaehwasan/scene';
    } else if(!payload&&!resumed&&!historyRun&&station==='gaehwasan'){
      const statusResponse=await fetch('/api/gaehwasan/status',{cache:'no-store'});
      if(statusResponse.ok){
        const status=await statusResponse.json();
        if(status.mode==='replay'){
          replayPromise=fetch('/api/gaehwasan/replay?compact=1',{cache:'no-store'});
          endpoint='/api/gaehwasan/scene';
        }
        else if(status.mode==='setup')endpoint='/api/gaehwasan/setup';
      }
    }
    if(payload&&station==='gaehwasan')endpoint='/api/gaehwasan/runs';
    let response = resumed?await waitForSavedRun({run_id:running,status_url:`/api/gaehwasan/runs/${running}`}):payload&&station==='gaehwasan'?await submitSavedRun(payload):await fetch(endpoint, payload ? {cache:'no-store',method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)} : {cache:'no-store'});
    if(replayPromise){
      if(response.ok){
        const preview=await response.json();
        if(historyRun)preview.artifact_status={...preview.artifact_status,skip_stale_summary:true};
        showResults(preview);
      }
      response=await replayPromise;
    }
    if(payload&&station==='gaehwasan'&&response.ok){
      const job=await response.json();
      $('message').textContent=job.reused?'저장 결과 불러오는 중':`계산 대기 · 실행 ${job.run_id}`;
      response=await waitForSavedRun(job,payload.duration_s);
    }
    if(!payload&&!resumed&&!historyRun&&station==='gaehwasan'&&[404,409].includes(response.status)){
      const problem=await response.clone().json();
      if(problem.detail?.code==='station_result_outdated')
        response=await fetch('/api/gaehwasan/replay?compact=1',{cache:'no-store'});
      else if(problem.detail?.code==='station_result_missing')
        response=await fetch('/api/gaehwasan/setup',{cache:'no-store'});
    }
    if (!response.ok) {const problem = await response.json(); throw new Error(`계산 실패 (${response.status}): ${typeof problem.detail === 'string' ? problem.detail : problem.detail?.message||'입력값을 확인해 주세요.'}`);}
    const data=await response.json();
    if(response.headers.get('X-Simulation-Audit')==='review')
      data.artifact_status={...data.artifact_status,audit_review:true,audit_review_reason:response.headers.get('X-Simulation-Audit-Reason')};
    showResults(data);
    if((payload||resumed)&&state.hasResults)openAnalyticsModal();
  } catch (error) {$('message').className = 'error'; $('message').textContent = error.message; $('behaviorRun').disabled = !calculationEnabled(); if (state.data) ($('run')||{}).disabled = !calculationEnabled();}
  finally {for(const input of lockedInputs)input.disabled=false;}
}
$('stairsForm').addEventListener('submit', event => {
  event.preventDefault();
  if(document.body.dataset.staticReplay==='true'&&document.body.dataset.staticMultiReplay!=='true')return;
  load(calculationSettings());
});
$('stairsForm').addEventListener('input', updateCalculationMessage);
$('fireMode').addEventListener('change',()=>{
  updateDurationOptions();
  updateCalculationMessage();
});
$('agentSort')?.addEventListener('change',sortAgentList);
window.addEventListener('resize',()=>fitDecisionLog($('decisionLog')));
$('play').addEventListener('click', () => {if (state.playing) return stop(); if (!state.hasResults) return; if (state.time >= (state.data.replay_duration_s||state.data.summary.total_time_s)) state.time = 0; if(state.data.scenario.drawing) stationPlaybackStarted(); state.playing = true; state.last = null; $('play').textContent = '❚❚'; $('play').setAttribute('aria-label', '일시정지'); state.frame = requestAnimationFrame(animate);});
$('reset').addEventListener('click', () => seekToTime(0));
$('time').addEventListener('input', e => seekToTime(Number(e.target.value)));
$('download')?.addEventListener('click', () => {if (!state.data) return; const url = URL.createObjectURL(new Blob([JSON.stringify(state.data, null, 2)], {type: 'application/json'})); const a = el('a', {href: url, download: `${document.body.dataset.station || 'gaehwasan'}-${state.data.scenario_hash.slice(0, 12)}.json`}); document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);});
function updateOpacityControls(){
  $('smokeOpacityControls').hidden=$('fieldMode').value!=='volume';
}
$('fieldMode').addEventListener('change', () => {updateOpacityControls();state.lastFireDraw = null;if(state.data)draw();});
updateOpacityControls();
initializeTraitFilters();
async function followPendingResult() {
  if(document.body.dataset.staticReplay==='true')return;
  const runId=new URL(location.href).searchParams.get('pending');
  if(!runId||!/^\d{8}T\d{6}$/.test(runId))return;
  try{
    const response=await fetch('/api/gaehwasan/activation',{cache:'no-store'});
    if(response.ok){
      const info=await response.json(),run=info.run;
      if(run?.run_id===runId){
        if(run.status==='실패'){
          $('message').className='error';$('message').textContent='새 계산 실패 · 기존 결과 유지';return;
        }
        if(run.artifact_sha256&&run.artifact_sha256===info.active_artifact_sha256){
          const saved=await fetch('/api/gaehwasan/replay?compact=1',{cache:'no-store'});
          if(!saved.ok)throw new Error('새 결과 조회 대기');
          const result=await saved.json();
          if(result.artifact_status?.artifact_sha256!==run.artifact_sha256)throw new Error('새 결과 반영 대기');
          showResults(result);
          const url=new URL(location.href);url.searchParams.set('result',runId);url.searchParams.delete('pending');history.replaceState(null,'',url);
          $('message').textContent=run.status.includes('검증 중')?'새 계산 결과 반영 · 검증 중':'새 계산 결과 반영';
          if(state.hasResults)openAnalyticsModal();
          return;
        }
      }
    }
  }catch(error){ /* 일시적인 파일·연결 전환 중에는 현재 화면을 보존한다. */ }
  setTimeout(followPendingResult,5000);
}
const analyticsState = {tab: 'traits', metric: 'pct'};
const ANALYTICS_TRAIT_META = [
  ['overtaking_tendency', '추월 적극성'],
  ['waiting_patience', '대기 인내'],
  ['exploration', '탐색 적극성'],
  ['risk_avoidance', '위험 회피'],
  ['social_following', '타인 추종성'],
  ['crowd_avoidance', '혼잡 회피'],
];
const ANALYTICS_LEVEL_META = [
  ['high', '높음', '#f59e0b'],
  ['normal', '보통', '#38bdf8'],
  ['low', '낮음', '#a78bfa'],
];
const ANALYTICS_AGE_COLORS = {
  '10대 이하': '#2dd4bf',
  '20대': '#22d3ee',
  '30대': '#38bdf8',
  '40대': '#818cf8',
  '50대': '#c084fc',
  '60대': '#f59e0b',
  '70대+': '#f43f5e',
  '미상': '#94a3b8',
};
function summarizeAnalyticsGroup(key, label, color, rows) {
  const evacTimes = rows
    .map(a => a.evacuation_time_s)
    .filter(v => Number.isFinite(v))
    .sort((a, b) => a - b);
  const n = rows.length;
  const evacCount = evacTimes.length;
  const sumEvac = evacTimes.reduce((acc, v) => acc + v, 0);
  const meanS = evacCount ? sumEvac / evacCount : null;
  const medianS = evacCount
    ? (evacCount % 2 ? evacTimes[(evacCount - 1) >> 1] : (evacTimes[(evacCount >> 1) - 1] + evacTimes[evacCount >> 1]) / 2)
    : null;
  const speeds = rows.map(a => a.desired_speed_mps).filter(v => Number.isFinite(v));
  const meanSpeed = speeds.length ? speeds.reduce((acc, v) => acc + v, 0) / speeds.length : null;
  return {
    key,
    label,
    color,
    n,
    evacCount,
    evacPct: n ? (100 * evacCount) / n : 0,
    meanS,
    medianS,
    meanSpeed,
    evacTimes,
  };
}
function analyticsDurationSeconds(data) {
  return Math.max(
    1,
    Number(data?.termination?.requested_duration_s || data?.replay_duration_s || data?.summary?.total_time_s || 600)
  );
}
function analyticsChartStartSeconds(agentsOrSeries, duration) {
  let minEvac = Infinity;
  for (const item of agentsOrSeries || []) {
    if (Array.isArray(item?.evacTimes)) {
      if (item.evacTimes.length && Number.isFinite(item.evacTimes[0])) {
        minEvac = Math.min(minEvac, item.evacTimes[0]);
      }
    } else if (Number.isFinite(item?.evacuation_time_s)) {
      minEvac = Math.min(minEvac, item.evacuation_time_s);
    }
  }
  if (!Number.isFinite(minEvac) || minEvac <= 20) return 0;
  const xMin = Math.max(0, Math.floor((minEvac - 10) / 20) * 20);
  return xMin < duration - 20 ? xMin : 0;
}
function analyticsChartEndSeconds(agentsOrSeries, duration, xMin = 0) {
  let maxEvac = -Infinity;
  for (const item of agentsOrSeries || []) {
    if (Array.isArray(item?.evacTimes)) {
      const last = item.evacTimes.at(-1);
      if (Number.isFinite(last)) maxEvac = Math.max(maxEvac, last);
    } else if (Number.isFinite(item?.evacuation_time_s)) {
      maxEvac = Math.max(maxEvac, item.evacuation_time_s);
    }
  }
  if (!Number.isFinite(maxEvac)) return duration;
  const xMax = Math.min(duration, Math.ceil((maxEvac + 5) / 20) * 20);
  return xMax > xMin + 20 ? xMax : duration;
}
function countEvacuatedAt(evacTimes, time) {
  let lo = 0, hi = evacTimes.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (evacTimes[mid] <= time) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}
function analyticsBinSize(duration) {
  return duration <= 120 ? 5 : duration <= 300 ? 10 : 20;
}
function binEvacuationCounts(evacTimes, duration, binSize) {
  const numBins = Math.max(1, Math.ceil(duration / binSize));
  const counts = Array(numBins).fill(0);
  for (const t of evacTimes) {
    const idx = Math.min(numBins - 1, Math.max(0, Math.floor(t / binSize)));
    counts[idx] += 1;
  }
  return counts;
}
function ageBracketLabel(ageValue) {
  const age = Number(ageValue);
  if (!Number.isFinite(age)) return '미상';
  if (age < 20) return '10대 이하';
  if (age >= 70) return '70대+';
  return `${Math.floor(age / 10) * 10}대`;
}
function formatSecText(val) {
  return Number.isFinite(val) ? `${val.toFixed(1)}초` : '—';
}
function koParticle(label, withBatchim, withoutBatchim) {
  const text = String(label || '').trim();
  if (!text) return withoutBatchim;
  const ch = text.at(-1);
  if (ch === '+') return withoutBatchim;
  const code = ch.charCodeAt(0);
  if (code >= 0xac00 && code <= 0xd7a3) {
    return (code - 0xac00) % 28 !== 0 ? withBatchim : withoutBatchim;
  }
  if ('013678'.includes(ch)) return withBatchim;
  return withoutBatchim;
}
function formatLeadLagInsight(fastest, slowest) {
  const pIGa = koParticle(fastest.label, '이', '가');
  const pGwaWa = koParticle(slowest.label, '과', '와');
  const gap = Math.abs(slowest.meanS - fastest.meanS).toFixed(1);
  return `${fastest.label}(평균 ${fastest.meanS.toFixed(1)}초)${pIGa} 가장 앞서고 ${slowest.label}(평균 ${slowest.meanS.toFixed(1)}초)${pGwaWa} ${gap}초 차이를 보였습니다.`;
}
function buildAnalyticsGroups(data, tabKey, metric = analyticsState.metric) {
  const agents = data?.agents || [];
  const duration = analyticsDurationSeconds(data);
  const xMin = analyticsChartStartSeconds(agents, duration);
  const xMax = analyticsChartEndSeconds(agents, duration, xMin);
  const binSize = analyticsBinSize(duration);
  const isCumulative = metric === 'cumulative';
  const modeLabel = isCumulative ? '누적 탈출 비율' : '시간대 탈출 비율';
  const modeMeta = isCumulative ? `${agents.length}명 · 누적` : `${agents.length}명 · ${binSize}초 구간`;
  if (tabKey === 'traits') {
    let bestSpread = null;
    const cards = ANALYTICS_TRAIT_META.map(([traitKey, traitLabel]) => {
      const series = ANALYTICS_LEVEL_META
        .map(([lvlKey, lvlLabel, color]) => {
          const rows = agents.filter(a => a.experimental_profile?.traits?.[traitKey]?.level === lvlKey);
          return rows.length ? summarizeAnalyticsGroup(lvlKey, lvlLabel, color, rows) : null;
        })
        .filter(Boolean);
      const validMeans = series.filter(s => Number.isFinite(s.meanS));
      let meta = '';
      if (validMeans.length >= 2) {
        const sorted = [...validMeans].sort((a, b) => a.meanS - b.meanS);
        const fastest = sorted[0];
        const slowest = sorted.at(-1);
        const diff = slowest.meanS - fastest.meanS;
        meta = `평균 차 ${diff.toFixed(1)}초`;
        if (!bestSpread || diff > bestSpread.diff) {
          bestSpread = {title: traitLabel, fastest, slowest, diff};
        }
      }
      return {key: traitKey, title: traitLabel, meta, series};
    });
    const tMid1 = 0.5 * duration;
    const tMid2 = 0.65 * duration;
    const proactiveSpecs = [
      ['overtaking_tendency', 'high', '추월 적극성(높음)'],
      ['waiting_patience', 'low', '대기 인내(낮음)'],
      ['exploration', 'high', '탐색 적극성(높음)'],
    ];
    const matchedProactive = [];
    for (const [traitKey, activeLevel, desc] of proactiveSpecs) {
      const card = cards.find(c => c.key === traitKey);
      const active = card?.series?.find(s => s.key === activeLevel);
      if (!card || card.series.length < 2 || !active) continue;
      const isFastestMean = Number.isFinite(active.meanS)
        && card.series.every(s => !Number.isFinite(s.meanS) || active.meanS <= s.meanS);
      const cumPct = (s, t) => (s.n ? (100 * countEvacuatedAt(s.evacTimes, t)) / s.n : 0);
      const isMidLead = card.series.every(s => cumPct(active, tMid1) >= cumPct(s, tMid1))
        || card.series.every(s => cumPct(active, tMid2) >= cumPct(s, tMid2));
      if (isFastestMean || isMidLead) matchedProactive.push(desc);
    }
    const baseInsight = bestSpread
      ? `6개 성향 중 ${bestSpread.title} 차이가 가장 두드러져, ${formatLeadLagInsight(bestSpread.fastest, bestSpread.slowest)}`
      : (isCumulative
        ? '각 성향 집단의 전체 인원 중 해당 시점까지 탈출한 비율입니다.'
        : `각 성향 집단의 전체 인원 중 해당 ${binSize}초 구간에 탈출한 비율입니다.`);
    const curveNote = matchedProactive.length >= 2
      ? ` 특히 ${matchedProactive.join('·')}은 모두 적극적 이동 집단이 초·중반에 빠르게 치고 올라가는 유사한 곡선 형태를 보였습니다.`
      : '';
    return {duration, xMin, xMax, insight: `${baseInsight}${curveNote}`, cards};
  }
  if (tabKey === 'familiarity') {
    const specs = [
      ['familiar', '역 구조 익숙', '#34d399'],
      ['first_visit', '초행', '#f97316'],
    ];
    const series = specs
      .map(([key, label, color]) => {
        const rows = agents.filter(a => a.familiarity?.level === key);
        return rows.length ? summarizeAnalyticsGroup(key, label, color, rows) : null;
      })
      .filter(Boolean);
    const other = agents.filter(a => !['familiar', 'first_visit'].includes(a.familiarity?.level));
    if (other.length) series.push(summarizeAnalyticsGroup('other', '기타', '#94a3b8', other));
    let insight = `역사 구조를 미리 아는 익숙함 집단과 관측으로 경로를 찾는 초행 집단의 ${isCumulative ? '누적 탈출 비율(%)' : `${binSize}초 구간별 탈출 비율(%)`}입니다.`;
    if (series.length >= 2 && Number.isFinite(series[0].meanS) && Number.isFinite(series[1].meanS)) {
      const pctGap = Math.abs(series[0].evacPct - series[1].evacPct);
      if (pctGap >= 2.0) {
        const higher = series[0].evacPct >= series[1].evacPct ? series[0] : series[1];
        const lower = higher === series[0] ? series[1] : series[0];
        const pIGa = koParticle(higher.label, '이', '가');
        insight = `${higher.label}(완료 ${higher.evacPct.toFixed(1)}%, 평균 ${higher.meanS.toFixed(1)}초)${pIGa} ${lower.label}(완료 ${lower.evacPct.toFixed(1)}%, 평균 ${lower.meanS.toFixed(1)}초)보다 최종 탈출률이 ${pctGap.toFixed(1)}%p 앞섰습니다.`;
      } else {
        const fast = series[0].meanS <= series[1].meanS ? series[0] : series[1];
        const slow = fast === series[0] ? series[1] : series[0];
        insight = formatLeadLagInsight(fast, slow);
      }
    }
    return {duration, xMin, xMax, insight, cards: [{key: 'familiarity', title: `역사 친숙도별 ${modeLabel}`, meta: modeMeta, series}]};
  }
  if (tabKey === 'sex') {
    const specs = [
      ['남자', '남자', '#38bdf8'],
      ['여자', '여자', '#fb7185'],
    ];
    const series = specs
      .map(([key, label, color]) => {
        const rows = agents.filter(a => a.persona?.sex === key);
        return rows.length ? summarizeAnalyticsGroup(key, label, color, rows) : null;
      })
      .filter(Boolean);
    const other = agents.filter(a => !['남자', '여자'].includes(a.persona?.sex));
    if (other.length) series.push(summarizeAnalyticsGroup('other', '기타', '#94a3b8', other));
    let insight = `성별 조건과 이동 속도 분포에 따른 ${isCumulative ? '누적 탈출 비율(%)' : `${binSize}초 구간별 탈출 비율(%)`}입니다.`;
    if (series.length >= 2 && Number.isFinite(series[0].meanS) && Number.isFinite(series[1].meanS)) {
      const fast = series[0].meanS <= series[1].meanS ? series[0] : series[1];
      const slow = fast === series[0] ? series[1] : series[0];
      insight = formatLeadLagInsight(fast, slow);
    }
    return {duration, xMin, xMax, insight, cards: [{key: 'sex', title: `성별 ${modeLabel}`, meta: modeMeta, series}]};
  }
  const order = ['10대 이하', '20대', '30대', '40대', '50대', '60대', '70대+', '미상'];
  const byAge = new Map();
  for (const agent of agents) {
    const label = ageBracketLabel(agent.persona?.age);
    if (!byAge.has(label)) byAge.set(label, []);
    byAge.get(label).push(agent);
  }
  const series = order
    .filter(label => byAge.has(label))
    .map(label => summarizeAnalyticsGroup(label, label, ANALYTICS_AGE_COLORS[label] || '#94a3b8', byAge.get(label)));
  const valid = series.filter(s => Number.isFinite(s.meanS));
  let insight = `연령대별 주행·보행 속도에 따른 ${isCumulative ? '누적 탈출 비율(%)' : `${binSize}초 구간별 탈출 비율(%)`}입니다.`;
  if (valid.length >= 2) {
    const fastest = [...valid].sort((a, b) => a.meanS - b.meanS)[0];
    const slowest = [...valid].sort((a, b) => b.meanS - a.meanS)[0];
    insight = formatLeadLagInsight(fastest, slowest);
  }
  return {duration, xMin, xMax, insight, cards: [{key: 'age', title: `연령대별 ${modeLabel}`, meta: modeMeta, series}]};
}
function computeNiceAxisTicks(maxVal, isPct) {
  const safeMax = Math.max(isPct ? 5 : 1, maxVal * 1.12);
  const rawStep = safeMax / 4;
  const pow = Math.pow(10, Math.floor(Math.log10(rawStep)));
  const norm = rawStep / pow;
  const stepUnit = norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 2.5 ? 2.5 : norm <= 5 ? 5 : 10;
  let step = stepUnit * pow;
  if (!isPct) step = Math.max(1, Math.ceil(step));
  else if (step < 5) step = 5;
  const yMax = Math.ceil(safeMax / step) * step;
  const ticks = [];
  for (let v = 0; v <= yMax + 1e-9; v += step) ticks.push(Number(v.toFixed(2)));
  return {yMax: ticks.at(-1), ticks};
}
function svgEl(tag, attrs = {}, text = '') {
  const node = document.createElementNS(ns, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  if (text) node.textContent = text;
  return node;
}
function positionAnalyticsTooltip(event, tooltip) {
  const pad = 14, rect = tooltip.getBoundingClientRect();
  const left = event.clientX + pad + rect.width > innerWidth - 10
    ? Math.max(10, event.clientX - rect.width - pad)
    : event.clientX + pad;
  const top = event.clientY + pad + rect.height > innerHeight - 10
    ? Math.max(10, event.clientY - rect.height - pad)
    : event.clientY + pad;
  tooltip.style.left = `${left}px`;
  tooltip.style.top = `${top}px`;
}
function createIntervalChartSvg(seriesList, duration, metric, compact, xMin = 0, xMax = duration) {
  const W = compact ? 420 : 940;
  const H = compact ? 236 : 360;
  const pad = compact ? {top: 14, right: 16, bottom: 32, left: 42} : {top: 18, right: 24, bottom: 38, left: 54};
  const plotW = W - pad.left - pad.right;
  const plotH = H - pad.top - pad.bottom;
  const isPct = metric === 'pct';
  const binSize = analyticsBinSize(duration);
  const numBins = Math.max(1, Math.ceil(duration / binSize));
  const xEndLimit = Math.max(xMin + 1, Math.min(duration, Number.isFinite(xMax) ? xMax : duration));
  const startBin = Math.max(0, Math.min(numBins - 1, Math.floor(xMin / binSize)));
  const endBin = Math.min(numBins, Math.max(startBin + 1, Math.ceil(xEndLimit / binSize)));
  const span = Math.max(1, xEndLimit - xMin);
  const binned = seriesList.map(s => {
    const counts = binEvacuationCounts(s.evacTimes, duration, binSize);
    const vals = counts.map(k => (isPct ? (s.n ? (100 * k) / s.n : 0) : k));
    return {s, counts, vals};
  });
  const maxVal = Math.max(0, ...binned.flatMap(b => b.vals.slice(startBin, endBin)));
  const axisInfo = computeNiceAxisTicks(maxVal, isPct);
  const yMax = axisInfo.yMax;
  const sx = t => pad.left + (Math.max(0, Math.min(t - xMin, span)) / span) * plotW;
  const sy = v => pad.top + plotH - (Math.max(0, Math.min(v, yMax)) / yMax) * plotH;

  const root = svgEl('svg', {
    class: 'analytics-svg',
    viewBox: `0 0 ${W} ${H}`,
    role: 'img',
    'aria-label': isPct ? '시간 구간별 탈출 비율 그래프' : '시간 구간별 탈출 인원 그래프',
  });
  root.append(svgEl('rect', {x: pad.left, y: pad.top, width: plotW, height: plotH, fill: '#191c22', stroke: '#363b46', 'stroke-width': 1}));

  for (const yv of axisInfo.ticks) {
    const yy = sy(yv);
    root.append(svgEl('line', {
      x1: pad.left, y1: yy, x2: pad.left + plotW, y2: yy,
      stroke: yv === 0 ? '#4b5260' : '#2b303a',
      'stroke-width': 1,
      ...(yv > 0 && yv < yMax ? {'stroke-dasharray': '3,3'} : {}),
    }));
    root.append(svgEl('text', {
      x: pad.left - 6, y: yy + 4,
      'text-anchor': 'end',
      'font-size': compact ? 11 : 12,
      fill: '#9aa4b5',
    }, isPct ? `${yv}%` : `${yv}`));
  }

  const xStep = span <= 80 ? 20 : span <= 160 ? (compact ? 40 : 20) : span <= 240 ? 40 : span <= 320 ? 50 : 100;
  for (let xv = xMin; xv <= xEndLimit + 1e-6; xv += xStep) {
    const xx = sx(xv);
    root.append(svgEl('line', {
      x1: xx, y1: pad.top, x2: xx, y2: pad.top + plotH,
      stroke: '#272c35', 'stroke-width': 1,
      ...(xv > xMin && xv < xEndLimit ? {'stroke-dasharray': '3,3'} : {}),
    }));
    root.append(svgEl('text', {
      x: xx, y: pad.top + plotH + (compact ? 18 : 22),
      'text-anchor': 'middle',
      'font-size': compact ? 11 : 12,
      fill: '#9aa4b5',
    }, `${Math.round(xv)}초`));
  }

  const binCenters = Array.from({length: numBins}, (_, i) => {
    const start = i * binSize;
    const end = Math.min(duration, (i + 1) * binSize);
    return (start + end) / 2;
  });

  if (!seriesList.length) {
    root.append(svgEl('text', {
      x: pad.left + plotW / 2, y: pad.top + plotH / 2 + 4,
      'text-anchor': 'middle', 'font-size': compact ? 12 : 14, fill: '#9aa4b5',
    }, '표시할 데이터가 없습니다.'));
    return root;
  }

  for (const {s, vals} of binned) {
    const linePts = [];
    for (let i = startBin; i < endBin; i++) {
      linePts.push([sx(binCenters[i]), sy(vals[i])]);
    }
    if (linePts.length) {
      const polyPts = [
        [linePts[0][0], sy(0)],
        ...linePts,
        [linePts.at(-1)[0], sy(0)],
      ];
      root.append(svgEl('polygon', {
        points: polyPts.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(' '),
        fill: s.color,
        'fill-opacity': 0.1,
      }));
      root.append(svgEl('polyline', {
        points: linePts.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(' '),
        fill: 'none',
        stroke: s.color,
        'stroke-width': compact ? 2.1 : 2.6,
        'stroke-linejoin': 'round',
        'stroke-linecap': 'round',
      }));
    }
    for (let i = startBin; i < endBin; i++) {
      if (vals[i] <= 0) continue;
      root.append(svgEl('circle', {
        cx: sx(binCenters[i]).toFixed(1),
        cy: sy(vals[i]).toFixed(1),
        r: compact ? 2.2 : 3.0,
        fill: s.color,
        opacity: 0.9,
      }));
    }
  }

  if (state.time >= xMin && state.time <= xEndLimit && state.time > 0) {
    const curX = sx(state.time);
    root.append(svgEl('line', {
      x1: curX, y1: pad.top, x2: curX, y2: pad.top + plotH,
      stroke: '#f5cf70', 'stroke-width': 1.2, 'stroke-dasharray': '4,3', opacity: 0.8,
    }));
  }

  const hoverBand = svgEl('rect', {
    x: pad.left, y: pad.top, width: 1, height: plotH,
    fill: '#e2e8f0', opacity: 0.09, visibility: 'hidden',
  });
  const hoverLine = svgEl('line', {
    x1: pad.left, y1: pad.top, x2: pad.left, y2: pad.top + plotH,
    stroke: '#e2e8f0', 'stroke-width': 1, 'stroke-dasharray': '3,3', visibility: 'hidden',
  });
  root.append(hoverBand, hoverLine);
  const dots = seriesList.map(s => {
    const c = svgEl('circle', {
      cx: pad.left, cy: pad.top + plotH, r: compact ? 4.0 : 5.0,
      fill: s.color, stroke: '#17191f', 'stroke-width': 1.6, visibility: 'hidden',
    });
    root.append(c);
    return c;
  });

  const hit = svgEl('rect', {
    x: pad.left, y: pad.top, width: plotW, height: plotH,
    fill: 'transparent', style: 'cursor:crosshair',
  });
  hit.addEventListener('mousemove', event => {
    const rect = hit.getBoundingClientRect();
    if (!rect.width) return;
    const ratio = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
    const binIdx = Math.min(endBin - 1, Math.max(startBin, Math.floor((xMin + ratio * span) / binSize)));
    const bStart = binIdx * binSize;
    const bEnd = Math.min(xEndLimit, (binIdx + 1) * binSize);
    const xStart = sx(Math.max(xMin, bStart)), xEnd = sx(bEnd), xCenter = sx(binCenters[binIdx]);
    hoverBand.setAttribute('x', String(xStart));
    hoverBand.setAttribute('width', String(Math.max(1, xEnd - xStart)));
    hoverBand.setAttribute('visibility', 'visible');
    hoverLine.setAttribute('x1', String(xCenter));
    hoverLine.setAttribute('x2', String(xCenter));
    hoverLine.setAttribute('visibility', 'visible');
    const tooltip = $('analyticsTooltip');
    if (!tooltip) return;
    const rows = [];
    binned.forEach(({s, counts, vals}, idx) => {
      const k = counts[binIdx];
      const pct = s.n ? (100 * k) / s.n : 0;
      dots[idx].setAttribute('cx', String(xCenter));
      dots[idx].setAttribute('cy', String(sy(vals[binIdx])));
      dots[idx].setAttribute('visibility', 'visible');
      rows.push({s, k, pct});
    });
    tooltip.replaceChildren(
      el('div', {class: 'analytics-tooltip-time'}, `${bStart}~${Math.round(bEnd)}초 (${binSize}초 구간)`),
      ...rows.map(({s, k, pct}) => {
        const row = el('div', {class: 'analytics-tooltip-row'});
        const left = el('span', {class: 'analytics-tooltip-label'});
        const sw = el('span', {class: 'analytics-legend-swatch'});
        sw.style.background = s.color;
        left.append(sw, s.label);
        row.append(left, el('strong', {}, `${k}명 (${pct.toFixed(1)}%)`));
        return row;
      })
    );
    tooltip.hidden = false;
    positionAnalyticsTooltip(event, tooltip);
  });
  hit.addEventListener('mouseleave', () => {
    hoverBand.setAttribute('visibility', 'hidden');
    hoverLine.setAttribute('visibility', 'hidden');
    for (const dot of dots) dot.setAttribute('visibility', 'hidden');
    if ($('analyticsTooltip')) $('analyticsTooltip').hidden = true;
  });
  root.append(hit);
  return root;
}
function createCumulativePctChartSvg(seriesList, duration, compact, xMin = 0, xMax = duration) {
  const W = compact ? 420 : 940;
  const H = compact ? 236 : 360;
  const pad = compact ? {top: 14, right: 16, bottom: 32, left: 42} : {top: 18, right: 24, bottom: 38, left: 54};
  const plotW = W - pad.left - pad.right;
  const plotH = H - pad.top - pad.bottom;
  const xEndLimit = Math.max(xMin + 1, Math.min(duration, Number.isFinite(xMax) ? xMax : duration));
  const span = Math.max(1, xEndLimit - xMin);
  const sx = t => pad.left + (Math.max(0, Math.min(t - xMin, span)) / span) * plotW;
  const sy = v => pad.top + plotH - (Math.max(0, Math.min(v, 100)) / 100) * plotH;

  const root = svgEl('svg', {
    class: 'analytics-svg',
    viewBox: `0 0 ${W} ${H}`,
    role: 'img',
    'aria-label': '시간에 따른 누적 탈출 비율 그래프',
  });
  root.append(svgEl('rect', {x: pad.left, y: pad.top, width: plotW, height: plotH, fill: '#191c22', stroke: '#363b46', 'stroke-width': 1}));

  for (const yv of [0, 25, 50, 75, 100]) {
    const yy = sy(yv);
    root.append(svgEl('line', {
      x1: pad.left, y1: yy, x2: pad.left + plotW, y2: yy,
      stroke: yv === 0 ? '#4b5260' : '#2b303a',
      'stroke-width': 1,
      ...(yv > 0 && yv < 100 ? {'stroke-dasharray': '3,3'} : {}),
    }));
    root.append(svgEl('text', {
      x: pad.left - 6, y: yy + 4,
      'text-anchor': 'end',
      'font-size': compact ? 11 : 12,
      fill: '#9aa4b5',
    }, `${yv}%`));
  }

  const xStep = span <= 80 ? 20 : span <= 160 ? (compact ? 40 : 20) : span <= 240 ? 40 : span <= 320 ? 50 : 100;
  for (let xv = xMin; xv <= xEndLimit + 1e-6; xv += xStep) {
    const xx = sx(xv);
    root.append(svgEl('line', {
      x1: xx, y1: pad.top, x2: xx, y2: pad.top + plotH,
      stroke: '#272c35', 'stroke-width': 1,
      ...(xv > xMin && xv < xEndLimit ? {'stroke-dasharray': '3,3'} : {}),
    }));
    root.append(svgEl('text', {
      x: xx, y: pad.top + plotH + (compact ? 18 : 22),
      'text-anchor': 'middle',
      'font-size': compact ? 11 : 12,
      fill: '#9aa4b5',
    }, `${Math.round(xv)}초`));
  }

  if (!seriesList.length) {
    root.append(svgEl('text', {
      x: pad.left + plotW / 2, y: pad.top + plotH / 2 + 4,
      'text-anchor': 'middle', 'font-size': compact ? 12 : 14, fill: '#9aa4b5',
    }, '표시할 데이터가 없습니다.'));
    return root;
  }

  for (const s of seriesList) {
    let count = countEvacuatedAt(s.evacTimes, xMin);
    const startPct = s.n ? (100 * count) / s.n : 0;
    const pts = [[sx(xMin), sy(startPct)]];
    for (const t of s.evacTimes) {
      if (t <= xMin || t > xEndLimit) continue;
      const clampedT = Math.min(t, xEndLimit);
      const pctPrev = s.n ? (100 * count) / s.n : 0;
      count += 1;
      const pctNow = s.n ? (100 * count) / s.n : 0;
      pts.push([sx(clampedT), sy(pctPrev)], [sx(clampedT), sy(pctNow)]);
    }
    const finalPct = s.n ? (100 * count) / s.n : 0;
    pts.push([sx(xEndLimit), sy(finalPct)]);
    root.append(svgEl('polyline', {
      points: pts.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(' '),
      fill: 'none',
      stroke: s.color,
      'stroke-width': compact ? 2.2 : 2.8,
      'stroke-linejoin': 'round',
    }));
  }

  if (state.time >= xMin && state.time <= xEndLimit && state.time > 0) {
    const curX = sx(state.time);
    root.append(svgEl('line', {
      x1: curX, y1: pad.top, x2: curX, y2: pad.top + plotH,
      stroke: '#f5cf70', 'stroke-width': 1.2, 'stroke-dasharray': '4,3', opacity: 0.8,
    }));
  }

  const hoverLine = svgEl('line', {
    x1: pad.left, y1: pad.top, x2: pad.left, y2: pad.top + plotH,
    stroke: '#e2e8f0', 'stroke-width': 1, 'stroke-dasharray': '3,3', visibility: 'hidden',
  });
  root.append(hoverLine);
  const dots = seriesList.map(s => {
    const c = svgEl('circle', {
      cx: pad.left, cy: pad.top + plotH, r: compact ? 3.5 : 4.5,
      fill: s.color, stroke: '#17191f', 'stroke-width': 1.5, visibility: 'hidden',
    });
    root.append(c);
    return c;
  });

  const hit = svgEl('rect', {
    x: pad.left, y: pad.top, width: plotW, height: plotH,
    fill: 'transparent', style: 'cursor:crosshair',
  });
  hit.addEventListener('mousemove', event => {
    const rect = hit.getBoundingClientRect();
    if (!rect.width) return;
    const ratio = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
    const t = xMin + ratio * span;
    const xPos = sx(t);
    hoverLine.setAttribute('x1', String(xPos));
    hoverLine.setAttribute('x2', String(xPos));
    hoverLine.setAttribute('visibility', 'visible');
    const tooltip = $('analyticsTooltip');
    if (!tooltip) return;
    const rows = [];
    seriesList.forEach((s, idx) => {
      const k = countEvacuatedAt(s.evacTimes, t);
      const pct = s.n ? (100 * k) / s.n : 0;
      dots[idx].setAttribute('cx', String(xPos));
      dots[idx].setAttribute('cy', String(sy(pct)));
      dots[idx].setAttribute('visibility', 'visible');
      rows.push({s, k, pct});
    });
    tooltip.replaceChildren(
      el('div', {class: 'analytics-tooltip-time'}, `경과 ${t.toFixed(1)}초 (누적)`),
      ...rows.map(({s, k, pct}) => {
        const row = el('div', {class: 'analytics-tooltip-row'});
        const left = el('span', {class: 'analytics-tooltip-label'});
        const sw = el('span', {class: 'analytics-legend-swatch'});
        sw.style.background = s.color;
        left.append(sw, s.label);
        row.append(left, el('strong', {}, `${k}/${s.n}명 (${pct.toFixed(1)}%)`));
        return row;
      })
    );
    tooltip.hidden = false;
    positionAnalyticsTooltip(event, tooltip);
  });
  hit.addEventListener('mouseleave', () => {
    hoverLine.setAttribute('visibility', 'hidden');
    for (const dot of dots) dot.setAttribute('visibility', 'hidden');
    if ($('analyticsTooltip')) $('analyticsTooltip').hidden = true;
  });
  root.append(hit);
  return root;
}
function renderAnalyticsCard(card, duration, metric, compact, xMin = 0, xMax = duration) {
  const wrap = el('section', {class: compact ? 'analytics-card' : 'analytics-card single'});
  const header = el('div', {class: 'analytics-card-header'});
  header.append(el('h3', {class: 'analytics-card-title'}, card.title));
  if (card.meta) header.append(el('span', {class: 'analytics-card-meta'}, card.meta));
  const legend = el('div', {class: 'analytics-legend'});
  for (const s of card.series) {
    const item = el('span', {class: 'analytics-legend-item'});
    const sw = el('span', {class: 'analytics-legend-swatch'});
    sw.style.background = s.color;
    const avg = Number.isFinite(s.meanS) ? `평균 ${s.meanS.toFixed(1)}초` : '미완료';
    item.append(sw, `${s.label} (${s.n}명 · ${avg})`);
    legend.append(item);
  }
  const chartWrap = el('div', {class: 'analytics-chart-wrap'});
  chartWrap.append(
    metric === 'cumulative'
      ? createCumulativePctChartSvg(card.series, duration, compact, xMin, xMax)
      : createIntervalChartSvg(card.series, duration, 'pct', compact, xMin, xMax)
  );
  wrap.append(header, legend, chartWrap);
  return wrap;
}
function renderAnalyticsTable(series) {
  const wrap = el('div', {class: 'analytics-table-wrap'});
  const table = el('table', {class: 'analytics-table'});
  const thead = el('thead'), headRow = el('tr');
  for (const title of ['집단', '전체 인원', '탈출 완료', '최종 탈출률', '평균 탈출시간', '중앙 탈출시간', '평균 목표 이동 속도']) {
    headRow.append(el('th', {scope: 'col'}, title));
  }
  thead.append(headRow);
  const tbody = el('tbody');
  for (const s of series) {
    const tr = el('tr');
    const nameTd = el('td'), groupBox = el('span', {class: 'analytics-group-cell'});
    const sw = el('span', {class: 'analytics-legend-swatch'});
    sw.style.background = s.color;
    groupBox.append(sw, s.label);
    nameTd.append(groupBox);
    tr.append(
      nameTd,
      el('td', {}, `${s.n}명`),
      el('td', {}, `${s.evacCount}명`),
      el('td', {}, `${s.evacPct.toFixed(1)}%`),
      el('td', {}, formatSecText(s.meanS)),
      el('td', {}, formatSecText(s.medianS)),
      el('td', {}, Number.isFinite(s.meanSpeed) ? `${s.meanSpeed.toFixed(2)} m/s` : '—')
    );
    tbody.append(tr);
  }
  table.append(thead, tbody);
  wrap.append(table);
  return wrap;
}
function renderAnalyticsModal() {
  const body = $('analyticsModalBody'), subtitle = $('analyticsModalSubtitle');
  if (!body || !state.data) return;
  if ($('analyticsTooltip')) $('analyticsTooltip').hidden = true;
  for (const btn of document.querySelectorAll('[data-analytics-tab]')) {
    btn.setAttribute('aria-selected', String(btn.dataset.analyticsTab === analyticsState.tab));
  }
  for (const btn of document.querySelectorAll('[data-analytics-metric]')) {
    btn.setAttribute('aria-pressed', String(btn.dataset.analyticsMetric === analyticsState.metric));
  }
  const agents = state.data.agents || [];
  const evac = agents.map(a => a.evacuation_time_s).filter(v => Number.isFinite(v)).sort((a, b) => a - b);
  const duration = analyticsDurationSeconds(state.data);
  const meanAll = evac.length ? (evac.reduce((acc, v) => acc + v, 0) / evac.length).toFixed(1) : '—';
  const overtakesCount = state.data.movement_diagnostics?.overtakes?.length ?? 0;
  const runId = state.data.computation?.run_id || new URL(location.href).searchParams.get('result') || '';
  const isCumulative = analyticsState.metric === 'cumulative';
  const pieces = [
    `전체 ${agents.length}명 중 ${evac.length}명 탈출 (${agents.length ? ((100 * evac.length) / agents.length).toFixed(1) : '0.0'}%)`,
    isCumulative ? `기준 시간 ${duration}초 (누적)` : `기준 시간 ${duration}초 (${analyticsBinSize(duration)}초 구간별)`,
    `평균 탈출 ${meanAll}초`,
    `추월 ${overtakesCount}건`,
  ];
  if (runId) pieces.push(`실행 ${runId}`);
  if (subtitle) subtitle.textContent = pieces.join(' · ');

  const built = buildAnalyticsGroups(state.data, analyticsState.tab, analyticsState.metric);
  const nodes = [];
  if (built.insight) nodes.push(el('p', {class: 'analytics-insight'}, built.insight));
  if (analyticsState.tab === 'traits') {
    const grid = el('div', {class: 'analytics-grid-6'});
    for (const card of built.cards) grid.append(renderAnalyticsCard(card, built.duration, analyticsState.metric, true, built.xMin, built.xMax));
    nodes.push(grid);
  } else {
    const card = built.cards[0];
    nodes.push(renderAnalyticsCard(card, built.duration, analyticsState.metric, false, built.xMin, built.xMax));
    if (card?.series?.length) nodes.push(renderAnalyticsTable(card.series));
  }
  body.replaceChildren(...nodes);
}
function openAnalyticsModal() {
  const modal = $('analyticsModal');
  if (!modal || !state.hasResults) return;
  renderAnalyticsModal();
  if (!modal.open) modal.showModal();
}
function initializeAnalyticsModal() {
  const modal = $('analyticsModal');
  if (!modal) return;
  $('openAnalyticsModal')?.addEventListener('click', openAnalyticsModal);
  $('closeAnalyticsModal')?.addEventListener('click', () => modal.close());
  modal.addEventListener('click', event => {
    if (event.target === modal) modal.close();
  });
  modal.addEventListener('close', () => {
    if ($('analyticsTooltip')) $('analyticsTooltip').hidden = true;
  });
  for (const btn of document.querySelectorAll('[data-analytics-tab]')) {
    btn.addEventListener('click', () => {
      analyticsState.tab = btn.dataset.analyticsTab;
      renderAnalyticsModal();
    });
  }
  for (const btn of document.querySelectorAll('[data-analytics-metric]')) {
    btn.addEventListener('click', () => {
      analyticsState.metric = btn.dataset.analyticsMetric;
      renderAnalyticsModal();
    });
  }
}
initializeAnalyticsModal();
function showMap3DNotice(text, isError = false) {
  const el3d = $('map3dStatus');
  if (!el3d) return;
  if (el3d.classList.contains('error') && !isError) return;
  el3d.textContent = text;
  el3d.classList.toggle('error', isError);
  el3d.hidden = false;
}
function monitorMap3DLoading() {
  const probe = document.createElement('canvas');
  if (!probe.getContext('webgl2') && !probe.getContext('webgl')) {
    showMap3DNotice('3D 지도를 표시할 수 없습니다: 브라우저에서 WebGL 그래픽 가속이 꺼져 있거나 지원되지 않습니다. 브라우저 설정에서 하드웨어 가속을 켠 뒤 새로고침해 주세요.', true);
    return;
  }
  if (typeof HTMLScriptElement.supports === 'function' && !HTMLScriptElement.supports('importmap')) {
    showMap3DNotice('3D 지도를 표시할 수 없습니다: 현재 브라우저가 importmap 기능을 지원하지 않습니다. 최신 브라우저로 접속해 주세요.', true);
    return;
  }
  const modScript = $('station3dScript') || document.querySelector('script[src*="gaehwasan3d.js"]');
  modScript?.addEventListener('error', () => {
    showMap3DNotice('3D 지도를 불러오지 못했습니다: 3D 엔진 스크립트(/gaehwasan3d.js 또는 Three.js) 다운로드에 실패했습니다. 네트워크 연결을 확인한 뒤 새로고침해 주세요.', true);
  });
  setTimeout(() => {
    if (!window.station3D && !$('map3dStatus')?.classList.contains('error')) {
      showMap3DNotice('3D 지도를 불러오지 못했습니다: 3D 엔진 스크립트 응답이 지연되거나 차단되었습니다. 네트워크 상태·방화벽·확장 프로그램을 확인해 주세요.', true);
    }
  }, 12000);
}
monitorMap3DLoading();
load().then(followPendingResult);
