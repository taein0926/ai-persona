// 지정 실행과 기본 링크의 실제 재생을 검사한다. 계산 POST는 허용하지 않는다.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict'),crypto=require('node:crypto');
const {chromium}=require('playwright');

(async()=>{
  const runId=process.env.QA_RUN_ID,output=process.env.REPLAY_QA_DIR;
  assert(/^\d{8}T\d{6}$/.test(runId||'')&&output,'실행 번호와 검증 폴더가 필요합니다.');
  const useDefault=process.argv.includes('--default'),mode=useDefault?'default':'history';
  const storedSnapshot=process.argv.includes('--stored-snapshot');
  const expected=JSON.parse(fs.readFileSync(`output/simulation_runs/${runId}/report.json`,'utf8'));
  const frozen=JSON.parse(fs.readFileSync(`output/simulation_runs/${runId}/manifest.json`,'utf8'));
  if(storedSnapshot){
    // 다른 작업이 현재 소스를 바꿔도 계산 당시 스냅샷의 진위는 별도로 검증한다.
    for(const [name,digest] of Object.entries(frozen.input_files)){
      const bytes=fs.readFileSync(path.join('output/simulation_runs',runId,'workspace',name));
      assert.equal(crypto.createHash('sha256').update(bytes).digest('hex'),digest,name);
    }
  }
  fs.mkdirSync(output,{recursive:true});
  const browser=await chromium.launch({headless:true,channel:'chrome',args:['--use-angle=swiftshader','--enable-unsafe-swiftshader']});
  try{
    const page=await browser.newPage({viewport:{width:1600,height:1000}}),errors=[],posts=[];
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/api/**',route=>{
      if(route.request().method()!=='GET'){posts.push(route.request().url());return route.abort();}
      return route.continue();
    });
    await page.goto(useDefault?'http://localhost:8010/':`http://localhost:8010/?result=${runId}`,{waitUntil:'domcontentloaded'});
    await page.waitForFunction(()=>typeof state!=='undefined'&&state.hasResults&&window.station3D?.ready,{timeout:180000});
    assert.equal(new URL(page.url()).searchParams.get('result'),runId);
    const snapshot=await page.evaluate(()=>({summary:state.data.summary,artifact:state.data.artifact_status,
      implementation_sha256:state.data.implementation_sha256,computed_code_sha256:state.data.computation.code_sha256,
      strategies:state.data.decisions.reduce((counts,d)=>(counts[d.priority]=(counts[d.priority]||0)+1,counts),{}),
      people:state.data.agents.filter(a=>[6,22,71].includes(a.agent_id)).map(a=>({agent_id:a.agent_id,evacuation_time_s:a.evacuation_time_s,noncompletion_cause:a.noncompletion_cause})),
      message:document.getElementById('message').textContent,max_time:Number(document.getElementById('time').max)}));
    assert.deepEqual(snapshot.summary,expected.summary);
    assert.equal(snapshot.artifact.artifact_sha256,expected.result_sha256);
    assert(snapshot.artifact.snapshot_verified&&snapshot.artifact.config_matches,JSON.stringify(snapshot.artifact));
    assert.equal(snapshot.implementation_sha256,frozen.implementation_sha256);
    assert.equal(snapshot.computed_code_sha256,frozen.implementation_sha256);
    if(!storedSnapshot)assert(snapshot.artifact.implementation_matches,JSON.stringify(snapshot.artifact));
    assert.equal(snapshot.artifact.automatic_recomputation,false);
    const frames=[];
    for(const time of [0,15,30,60,95,110,120,140,200,540,570,expected.summary.total_time_s,0]){
      await page.evaluate(t=>seekToTime(t),time);
      frames.push(await page.evaluate(()=>({time:state.time,people:state.data.agents.filter(a=>[6,22,30,42,47,51,57,58,63,71,92].includes(a.agent_id)).map(a=>({agent_id:a.agent_id,...position(a,state.time)}))})));
      if(time===15||time===30)await page.screenshot({path:path.join(output,`replay_${mode}_${time}s.png`),fullPage:true});
    }
    assert.deepEqual(frames[0],frames.at(-1));
    await page.getByRole('button',{name:'페르소나 6 선택',exact:true}).click();
    assert.equal(await page.evaluate(()=>state.selected),6);
    await page.locator('#play').click();
    await page.waitForFunction(()=>state.time>.2);
    await page.locator('#play').click();
    await page.evaluate(()=>seekToTime(120));
    await page.screenshot({path:path.join(output,`replay_${mode}.png`),fullPage:true});
    assert.deepEqual(errors,[]);assert.deepEqual(posts,[]);
    const report={passed:true,url:page.url(),verification_basis:storedSnapshot?'verified_computation_snapshot':'current_implementation',snapshot,frames,rewind_verified:true,selection_and_playback:true,page_errors:errors,post_requests:posts};
    fs.writeFileSync(path.join(output,`browser_${mode}.json`),JSON.stringify(report,null,2));
    console.log(JSON.stringify({passed:true,url:page.url(),summary:snapshot.summary,strategies:snapshot.strategies,people:snapshot.people}));
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
