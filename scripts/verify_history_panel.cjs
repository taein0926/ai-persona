const {chromium}=require('playwright');
const assert=require('node:assert/strict'),fs=require('node:fs');

(async()=>{
  const setup=await(await fetch('http://localhost:8010/api/gaehwasan/setup')).json();
  const traits=['crowd_avoidance','waiting_patience','risk_avoidance','exploration','social_following','overtaking_tendency'];
  const fixture={...setup,fire:{enabled:false},behavior:{mode:'off'},replay_duration_s:600,
    summary:{count:10,completed_count:0,total_time_s:600,exit_split:{}},navigation_updates:[],hazard_history:[],movement_diagnostics:{}};
  fixture.agents=setup.agents.slice(0,10).map((a,i)=>({...a,classification_pending:false,
    persona:{...a.persona,occupation:i===0?'철도교통 안전관리 및 시설운영 지원 담당자':a.persona.occupation},
    pre_movement_s:1.25,desired_speed_mps:1.24,
    mapping:{...a.mapping,familiarity:{level:'familiar'}},
    experimental_profile:{traits:Object.fromEntries(traits.map(name=>[name,{level:'normal',assumption:'검증용 근거'}]))},
    observations:[{id:'O1',time_s:0,kind:'local_hazard',floor:'B2',perceived:{smoke:'opaque',heat:'hot'}}],
    people_observations:[],gas_exposure_history:[{time_s:0,fed:.025}],visibility_blocked_history:[],
    evacuation_time_s:null,incapacitated_at_s:null,
    segments:[{start:0,end:600,status:'walking',from:a.spawn,to:a.spawn}]}));
  fixture.decisions=Array.from({length:60},(_,i)=>({agent_id:fixture.agents[0].agent_id,time_s:i*10,
    priority:'time',requested_movement:'reroute',executed_target:'explore:0,0'}));
  const browser=await chromium.launch({headless:true,channel:'chrome',args:['--use-angle=swiftshader','--enable-unsafe-swiftshader']});
  try{
    const page=await browser.newPage({viewport:{width:1920,height:1080}}),errors=[],posts=[],report=[];
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/api/gaehwasan',r=>{if(r.request().method()!=='GET')posts.push(r.request().method());return r.fulfill({json:fixture});});
    await page.goto('http://localhost:8010/?result=ui-fixture',{waitUntil:'domcontentloaded'});
    await page.waitForFunction(()=>typeof state!=='undefined'&&state.hasResults);
    await page.evaluate(()=>seekToTime(400));
    assert.equal(await page.locator('details[data-section="history"],[data-section="history"]>summary').count(),0);
    assert(await page.locator('#decisionLog').isVisible());
    assert.equal(await page.locator('#decisionLog b,#decisionLog strong').count(),0);
    assert(await page.locator('#decisionLog button').evaluateAll(rows=>rows.every(row=>[row,...row.children].every(n=>getComputedStyle(n).fontWeight==='400'))));
    for(const [width,height] of [[1920,1080],[1440,900],[1366,768],[1100,720]]){
      await page.setViewportSize({width,height});
      for(const phase of ['walking','evacuated','incapacitated']){
        await page.evaluate(phase=>{
          const agent=state.data.agents[0];
          agent.evacuation_time_s=phase==='evacuated'?300:null;
          agent.exit_id=Object.keys(state.data.scenario.exit_labels)[1];
          agent.incapacitated_at_s=phase==='incapacitated'?300:null;
          playbackFrame=null;seekToTime(400);
        },phase);
        await page.evaluate(()=>new Promise(requestAnimationFrame));
        const audit=await page.locator('#decisionLog').evaluate(n=>{
          const panel=n.closest('.inspector-content'),rows=[...n.children].slice(0,5),sums=[];
          for(const row of rows)sums.push((sums.at(-1)||0)+row.getBoundingClientRect().height);
          const remaining=panel.clientHeight-(panel.lastElementChild.getBoundingClientRect().bottom-panel.getBoundingClientRect().top+panel.scrollTop+parseFloat(getComputedStyle(panel).paddingBottom)-n.getBoundingClientRect().height);
          return {width:innerWidth,height:innerHeight,panelOverflow:panel.scrollHeight-panel.clientHeight,remaining,
            listHeight:n.clientHeight,listScrollHeight:n.scrollHeight,visibleRows:sums.findIndex(h=>Math.abs(h-n.clientHeight)<1)+1,
            stateLabel:document.getElementById('selectedMotionStatus').textContent};
        });
        assert(audit.panelOverflow<=1,JSON.stringify({...audit,phase}));
        assert(audit.visibleRows>=1&&audit.visibleRows<=5,JSON.stringify({...audit,phase}));
        assert(audit.listScrollHeight>audit.listHeight,JSON.stringify(audit));
        if(phase==='evacuated')assert.equal(audit.stateLabel,'대피 완료');
        report.push({...audit,phase});
      }
    }
    await page.setViewportSize({width:1440,height:900});
    await page.evaluate(()=>{
      const agent=state.data.agents[0];agent.evacuation_time_s=null;agent.incapacitated_at_s=null;
      playbackFrame=null;seekToTime(400);state.playing=true;state.time=410.6;draw();
    });
    assert(await page.locator('#decisionLog').evaluate(n=>Math.abs(n.scrollHeight-n.clientHeight-n.scrollTop)<2));
    await page.locator('#decisionLog').evaluate(n=>n.scrollTop=0);
    await page.evaluate(()=>{state.time=410.9;draw();});
    assert.equal(await page.locator('#decisionLog').evaluate(n=>n.scrollTop),0);
    await page.locator('#decisionLog [data-decision-time="400"]').click();
    assert.equal(await page.evaluate(()=>state.time),400);
    assert.equal(await page.evaluate(()=>state.playing),false);
    assert(await page.locator('.inspector-content').evaluate(n=>n.scrollHeight<=n.clientHeight+1));
    assert.deepEqual(errors,[]);assert.deepEqual(posts,[]);
    const dir='output/qa/history_open_20261109';fs.mkdirSync(dir,{recursive:true});
    await page.locator('#personaInspector').screenshot({path:dir+'/panel.png'});
    fs.writeFileSync(dir+'/report.json',JSON.stringify({report,errors,posts},null,2));
    console.log('화면 4종·상태 3종의 패널 전체 스크롤 방지·완료 문구·최신 기록 이동 검증 통과');
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exit(1);});
