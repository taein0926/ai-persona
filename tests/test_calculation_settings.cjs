const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const source=fs.readFileSync('frontend/station_viewer.js','utf8');
function fixture(fire='stair_fire',station='gaehwasan'){
  const controls={fireMode:{value:fire},agentCount:{value:'200'},durationSeconds:{value:'500'},behaviorMode:{value:'gemma'}};
  const context={document:{body:{dataset:{station}},querySelectorAll:()=>[]},$:id=>controls[id]};
  vm.createContext(context);
  vm.runInContext(source.slice(source.indexOf('function calculationSettings()'),source.indexOf('function customStationReplay()')),context);
  return JSON.parse(JSON.stringify(context.calculationSettings()));
}
test('계단 앞 화재의 인원·시간·실제 화재 모드를 보낸다',()=>{
  const payload=fixture();
  assert.equal(payload.scenario_id,'gaehwasan_stair_fire');assert.equal(payload.duration_s,500);
  assert.equal(payload.agent_count,200);assert.equal(payload.fire_mode,'fds');
  assert.equal(payload.behavior_mode,'gemma');assert.equal(payload.profile_method,'full_persona_v4');
  assert.equal(payload.population_id,'200_normal_evac');assert.equal(payload.enable_overtaking,true);
});
test('기본 화재와 화재 끄기를 구분한다',()=>{
  assert.equal(fixture('fds').scenario_id,'gaehwasan');
  assert.equal(fixture('off').fire_mode,'off');
});
test('다른 역사 화면의 기존 계산 요청은 유지한다',()=>{
  assert.equal(fixture('fds','other').scenario_id,undefined);
  assert.equal(fixture('fds','other').duration_s,undefined);
});
test('로컬 저장 결과에서도 지원하는 시나리오는 계산할 수 있다',()=>{
  const state={data:{scenario:{station_slug:'gaehwasan_stair_fire'},summary:{count:200},calculation_available:false}};
  const context={state,document:{body:{dataset:{station:'gaehwasan'}}}};
  vm.createContext(context);
  vm.runInContext(source.slice(source.indexOf('function customStationReplay()'),source.indexOf('function updateCalculationMessage()')),context);
  assert.equal(context.calculationEnabled(),true);
  context.document.body.dataset.staticReplay='true';assert.equal(context.calculationEnabled(),false);
  delete context.document.body.dataset.staticReplay;
  state.data.scenario.station_slug='unrecognized';assert.equal(context.calculationEnabled(),false);
});

test('개화산역 100명 선택 시 30m 이격 통제 인구를 연결하고 정적 다중 재생 모드에서 계산 버튼을 활성화한다',()=>{
  const payload=fixture('fds');
  assert.equal(payload.population_id,'200_normal_evac');
  const controls100={fireMode:{value:'fds'},agentCount:{value:'100'},durationSeconds:{value:'240'},behaviorMode:{value:'gemma'}};
  const ctx100={document:{body:{dataset:{station:'gaehwasan'}},querySelectorAll:()=>[]},$:id=>controls100[id]};
  vm.createContext(ctx100);
  vm.runInContext(source.slice(source.indexOf('function calculationSettings()'),source.indexOf('function customStationReplay()')),ctx100);
  assert.equal(ctx100.calculationSettings().population_id,'100_stair_offset_30m_25');

  const multiCtx={state:{data:{scenario:{station_slug:'gaehwasan'},summary:{count:200},calculation_available:false}},document:{body:{dataset:{station:'gaehwasan',staticReplay:'true',staticMultiReplay:'true'}}}};
  vm.createContext(multiCtx);
  vm.runInContext(source.slice(source.indexOf('function customStationReplay()'),source.indexOf('function updateCalculationMessage()')),multiCtx);
  assert.equal(multiCtx.calculationEnabled(),true);
});

test('Gemma를 지원하는 API에는 새 옵션명만 보낸다',async()=>{
  const calls=[];const response={status:202};
  const context={fetch:async(url,options)=>{calls.push(JSON.parse(options.body));return response;}};
  vm.createContext(context);
  vm.runInContext(source.slice(source.indexOf('async function submitSavedRun('),source.indexOf('async function waitForSavedRun(')),context);
  assert.equal(await context.submitSavedRun({behavior_mode:'gemma'}),response);
  assert.equal(calls.length,1);assert.equal(calls[0].behavior_mode,'gemma');
});
test('이전 API의 옵션 검증 거절만 호환 요청으로 다시 보낸다',async()=>{
  const calls=[];
  const response={status:202};
  const rejected={status:422,clone:()=>({json:async()=>({detail:[{type:'literal_error',loc:['body','behavior_mode'],input:'gemma'}]})})};
  const context={fetch:async(url,options)=>{calls.push(JSON.parse(options.body));return calls.length===1?rejected:response;}};
  vm.createContext(context);
  vm.runInContext(source.slice(source.indexOf('async function submitSavedRun('),source.indexOf('async function waitForSavedRun(')),context);
  assert.equal(await context.submitSavedRun({behavior_mode:'gemma'}),response);
  assert.deepEqual(calls.map(c=>c.behavior_mode),['gemma','qwen']);
  calls.length=0;rejected.clone=()=>({json:async()=>({detail:[{type:'greater_than_equal',loc:['body','agent_count'],input:0}]})});
  assert.equal(await context.submitSavedRun({behavior_mode:'gemma'}),rejected);
  assert.equal(calls.length,1);
  calls.length=0;
  rejected.clone=()=>({json:async()=>({detail:[
    {type:'literal_error',loc:['body','profile_method'],input:'full_persona_v4'},
    {type:'extra_forbidden',loc:['body','population_id'],input:'200_normal_evac'},
    {type:'extra_forbidden',loc:['body','enable_overtaking'],input:true},
  ]})});
  const payload=fixture('fds');
  assert.equal(await context.submitSavedRun(payload),response);
  assert.equal(calls.length,2);
  assert.deepEqual(calls[1],{
    stairs:[],behavior_mode:'gemma',profile_method:'full_persona',agent_count:200,
    fire_mode:'fds',scenario_id:'gaehwasan',duration_s:500,
  });
});

function analyticsFixture(){
  const context={};
  vm.createContext(context);
  const start=source.indexOf('const analyticsState =');
  const end=source.indexOf('function positionAnalyticsTooltip(');
  vm.runInContext(
    `${source.slice(start,end)};this.__analyticsState=analyticsState;`,
    context
  );
  return context;
}

test('결과 그래프 기본 모드는 구간 탈출 비율이며 HTML 토글 기본 상태와 일치한다',()=>{
  const ctx=analyticsFixture();
  assert.equal(ctx.__analyticsState.metric,'pct');
  const htmlText=fs.readFileSync('frontend/gaehwasan.html','utf8');
  const pctIdx=htmlText.indexOf('data-analytics-metric="pct" aria-pressed="true"');
  const cumIdx=htmlText.indexOf('data-analytics-metric="cumulative" aria-pressed="false"');
  assert.ok(pctIdx>=0&&cumIdx>pctIdx);
  const tTraits=htmlText.indexOf('data-analytics-tab="traits"');
  const tSex=htmlText.indexOf('data-analytics-tab="sex"');
  const tAge=htmlText.indexOf('data-analytics-tab="age"');
  const tFam=htmlText.indexOf('data-analytics-tab="familiarity"');
  assert.ok(tTraits>=0&&tSex>tTraits&&tAge>tSex&&tFam>tAge);
  assert.ok(htmlText.includes('/station_viewer.js?v=20261218-model-and-100-3'));
});

test('첫 탈출 직전부터 마지막 탈출 직후까지 X축을 자동 확대하고 짧은 실행은 전체 구간을 표시한다',()=>{
  const ctx=analyticsFixture();
  assert.equal(ctx.analyticsChartStartSeconds([],240),0);
  assert.equal(ctx.analyticsChartStartSeconds([{evacuation_time_s:15}],240),0);
  assert.equal(ctx.analyticsChartStartSeconds([{evacuation_time_s:91.8},{evacuation_time_s:150}],240),80);
  assert.equal(ctx.analyticsChartStartSeconds([{evacTimes:[94.0,120.0]},{evacTimes:[113.7]}],240),80);
  assert.equal(ctx.analyticsChartEndSeconds([],240,0),240);
  assert.equal(ctx.analyticsChartEndSeconds([{evacuation_time_s:185.7}],240,80),200);
  assert.equal(ctx.analyticsChartEndSeconds([{evacuation_time_s:228.7}],240,80),240);
  const built=ctx.buildAnalyticsGroups({
    agents:[
      {evacuation_time_s:91.8,persona:{sex:'남자',age:25},familiarity:{level:'familiar'},experimental_profile:{traits:{overtaking_tendency:{level:'high'}}}},
      {evacuation_time_s:185.7,persona:{sex:'여자',age:65},familiarity:{level:'first_visit'},experimental_profile:{traits:{overtaking_tendency:{level:'low'}}}},
    ],
    termination:{requested_duration_s:240},
  },'traits','cumulative');
  assert.equal(built.xMin,80);
  assert.equal(built.xMax,200);
  assert.equal(built.duration,240);
});

test('4개 탭 상단 요약 문구가 가장 특출난 결과와 자연스러운 조사를 사용한다',()=>{
  const ctx=analyticsFixture();
  const agents=[
    {evacuation_time_s:110,desired_speed_mps:2.2,familiarity:{level:'familiar'},persona:{sex:'남자',age:24},experimental_profile:{traits:{overtaking_tendency:{level:'high'},waiting_patience:{level:'normal'},exploration:{level:'high'}}}},
    {evacuation_time_s:130,desired_speed_mps:1.9,familiarity:{level:'familiar'},persona:{sex:'남자',age:28},experimental_profile:{traits:{overtaking_tendency:{level:'high'},waiting_patience:{level:'normal'},exploration:{level:'high'}}}},
    {evacuation_time_s:170,desired_speed_mps:1.1,familiarity:{level:'first_visit'},persona:{sex:'여자',age:72},experimental_profile:{traits:{overtaking_tendency:{level:'low'},waiting_patience:{level:'normal'},exploration:{level:'low'}}}},
    {evacuation_time_s:null,desired_speed_mps:1.0,familiarity:{level:'first_visit'},persona:{sex:'여자',age:76},experimental_profile:{traits:{overtaking_tendency:{level:'low'},waiting_patience:{level:'normal'},exploration:{level:'low'}}}},
  ];
  const data={agents,termination:{requested_duration_s:240}};
  const tOut=ctx.buildAnalyticsGroups(data,'traits','cumulative');
  assert.match(tOut.insight,/6개 성향 중 추월 적극성 차이가 가장 두드러져, 높음\(평균 120\.0초\)이 가장 앞서고 낮음\(평균 170\.0초\)과 50\.0초 차이를 보였습니다\./);
  assert.match(tOut.insight,/특히 추월 적극성\(높음\)·탐색 적극성\(높음\)은 모두 적극적 이동 집단이 초·중반에 빠르게 치고 올라가는 유사한 곡선 형태를 보였습니다\./);
  const fOut=ctx.buildAnalyticsGroups(data,'familiarity','cumulative');
  assert.match(fOut.insight,/역 구조 익숙\(완료 100\.0%, 평균 120\.0초\)이 초행\(완료 50\.0%, 평균 170\.0초\)보다 최종 탈출률이 50\.0%p 앞섰습니다\./);
  const sOut=ctx.buildAnalyticsGroups(data,'sex','cumulative');
  assert.match(sOut.insight,/남자\(평균 120\.0초\)가 가장 앞서고 여자\(평균 170\.0초\)와 50\.0초 차이를 보였습니다\./);
  const aOut=ctx.buildAnalyticsGroups(data,'age','cumulative');
  assert.match(aOut.insight,/20대\(평균 120\.0초\)가 가장 앞서고 70대\+\(평균 170\.0초\)와 50\.0초 차이를 보였습니다\./);

  const threeAgents=[
    {evacuation_time_s:110,persona:{sex:'남자',age:24},experimental_profile:{traits:{overtaking_tendency:{level:'high'},waiting_patience:{level:'low'},exploration:{level:'high'}}}},
    {evacuation_time_s:175,persona:{sex:'여자',age:72},experimental_profile:{traits:{overtaking_tendency:{level:'low'},waiting_patience:{level:'high'},exploration:{level:'low'}}}},
  ];
  const tThree=ctx.buildAnalyticsGroups({agents:threeAgents,termination:{requested_duration_s:240}},'traits','cumulative');
  assert.match(tThree.insight,/특히 추월 적극성\(높음\)·대기 인내\(낮음\)·탐색 적극성\(높음\)은 모두 적극적 이동 집단이 초·중반에 빠르게 치고 올라가는 유사한 곡선 형태를 보였습니다\./);
});
