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
