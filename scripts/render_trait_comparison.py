"""비교 결과를 외부 의존성이 없는 한국어 HTML 보고서로 표시한다."""
import argparse
import json
from pathlib import Path


TEMPLATE = r'''<!doctype html>
<html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>성향별 판단 비교</title>
<style>
body{font-family:system-ui,sans-serif;margin:0;background:#f4f6f8;color:#17212b;line-height:1.6}main{max-width:1200px;margin:auto;padding:32px 24px}h1{font-size:28px;margin-bottom:8px}h2{font-size:21px}p{max-width:1000px}.note{padding:16px;background:#e8eff7;border-radius:10px}.stats{display:flex;gap:16px;flex-wrap:wrap;margin:24px 0}.stat{background:white;padding:16px 24px;border-radius:10px}.stat b{font-size:26px;display:block}table{border-collapse:collapse;width:100%;background:white}th,td{text-align:left;padding:10px 12px;border-bottom:1px solid #dfe5ea;vertical-align:top}th{background:#eaf0f5}select{font:inherit;padding:7px;margin:0 18px 0 6px}details{background:white;padding:15px 18px;border-radius:10px;margin:12px 0}summary{cursor:pointer;font-weight:600}.badge{display:inline-block;font-size:12px;padding:2px 8px;border-radius:8px;background:#eaf0f5;margin-left:8px}.change{background:#e2f2e9}.variable{background:#fff0cd}.muted{color:#566474;font-size:14px}.scroll{overflow-x:auto}footer{margin:30px 0;font-size:13px;color:#566474}button{font:inherit;padding:5px 12px}a{color:#125f9c}
</style><main>
<h1>성향별 판단 비교</h1>
<p>동일한 관측·기억·선택지에서 성향 하나의 등급만 낮음·보통·높음으로 변경했습니다. 각 조건을 반복해서 새로 추론해 LLM 전략과 계산된 이동 목표를 비교합니다.</p>
<p class="note"><strong>여기서 ‘목표’는 경로 선택 코드의 출력입니다.</strong> 물리 엔진이나 화면의 이동 궤적은 재실행하지 않았습니다. 같은 조건의 반복은 온도 0·고정 시드에서 실행 일관성을 확인한 것이며 통계적 유의성 검정이 아닙니다.</p>
<div class="stats" id="stats"></div>
<h2>성향별 비교 결과</h2>
<p class="muted">표의 각 건은 장면·성향 조합입니다. 같은 장면이 여러 성향에 포함될 수 있습니다. 반복에서 ‘목표 변화 / 전략만 변화 / 전략·목표 동일’ 범주가 다르면 ‘분류 변동’에 집계합니다. ‘전략·목표 동일’에도 이동 의도나 참조 근거 차이가 있을 수 있습니다.</p>
<div class="scroll"><table id="summary"></table></div>
<h2>장면별 상세</h2>
<div><label>성향<select id="trait"><option value="">전체</option></select></label><label>표본<select id="role"><option value="">전체</option><option value="candidate">후보</option><option value="control">대조</option></select></label><label>결과<select id="category"><option value="">전체</option><option value="target">목표 변화</option><option value="strategy">전략만 변화</option><option value="same">전략·목표 동일</option><option value="variable">분류 변동</option></select></label></div>
<p id="count" class="muted"></p><section id="cases"></section>
<footer>원본 상세: <a href="report.json">report.json</a> · <a href="comparisons.csv">comparisons.csv</a> · 입력·코드·모델 서명: <a href="manifest.json">manifest.json</a><br>원본 LLM 선택 고정 및 성향 비용 보통 고정 계산은 분리 진단입니다. 두 효과를 합산하지 않습니다. 실제 기록과 유사한 표본을 목적 표집했으므로 모집단 전체의 효과로 일반화하지 않습니다.</footer>
</main><script>
const report=__REPORT__;
const traits={risk_avoidance:'위험 회피',crowd_avoidance:'혼잡 회피',waiting_patience:'대기 인내',exploration:'탐색 적극성',social_following:'타인 추종성'};
const strategies={time:'이동 부담',risk:'위험',crowding:'혼잡',patience:'대기',explore:'탐색',follow:'타인 추종',experience:'자신의 경험',environment:'현재 관측'};
const moves={continue:'계속 이동',hurry:'서둘러 이동',wait:'짧은 정지',overtake:'추월 의도'};
const labels={target:'목표 변화',strategy:'전략만 변화',same:'전략·목표 동일',variable:'분류 변동',incomplete:'미완료'};
const levels=['low','normal','high'];
function el(tag,text,parent){const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(parent)parent.append(e);return e;}
function primary(round){const values=Object.values(round.levels);if(values.length!==3||values.some(v=>v.status!=='success'))return 'incomplete';if(new Set(values.map(v=>v.resolved_target)).size>1)return 'target';if(new Set(values.map(v=>v.priority)).size>1)return 'strategy';return 'same';}
function combined(pair){const groups=new Set(pair.rounds.map(primary));return groups.has('incomplete')?'incomplete':groups.size===1?[...groups][0]:'variable';}
report.pairs.forEach(p=>p.primary=combined(p));
for(const [name,value] of [['장면·성향 비교',report.total_pairs],['성공 판단',report.successful_trials],['반복 간 전략·의도·목표 일치',report.repeatable_count],['실패 판단',report.failed_trials]]){const e=el('div',undefined,document.querySelector('#stats'));e.className='stat';el('b',value,e);el('span',name,e);}
const summary=document.querySelector('#summary'),head=el('tr',undefined,el('thead',undefined,summary));['성향','표본','비교 수','목표 변화','전략만 변화','전략·목표 동일','분류 변동','반복 일치'].forEach(x=>el('th',x,head));const body=el('tbody',undefined,summary);
for(const [key,label] of Object.entries(traits)){const option=el('option',label,document.querySelector('#trait'));option.value=key;for(const role of ['candidate','control']){const pairs=report.pairs.filter(p=>p.trait===key&&p.role===role);const tr=el('tr',undefined,body);[label,role==='candidate'?'후보':'대조',pairs.length,...['target','strategy','same','variable'].map(c=>pairs.filter(p=>p.primary===c).length),pairs.filter(p=>p.repeatable_strategy_movement_target).length].forEach(x=>el('td',x,tr));}}
function render(){const trait=document.querySelector('#trait').value,role=document.querySelector('#role').value,category=document.querySelector('#category').value;const pairs=report.pairs.filter(p=>(!trait||p.trait===trait)&&(!role||p.role===role)&&(!category||p.primary===category));document.querySelector('#count').textContent=`${pairs.length}개 비교 표시`;const root=document.querySelector('#cases');root.replaceChildren();for(const p of pairs){const d=el('details',undefined,root),s=el('summary',`${p.scene_id} · 인물 ${p.agent_id} · ${p.time_s}초 · ${p.floor} · ${traits[p.trait]} · ${p.role==='candidate'?'후보':'대조'}`,d);const b=el('span',labels[p.primary],s);b.className='badge '+(p.primary==='target'?'change':p.primary==='variable'?'variable':'');el('p',p.repeatable_strategy_movement_target?'두 반복의 전략·이동 의도·목표가 등급별로 일치합니다.':'같은 등급에서도 반복 간 전략·이동 의도·목표가 달라졌거나 미완료입니다.',d).className='muted';el('p',`원본: ${strategies[p.original_priority]||p.original_priority} 전략 · 계산 목표 ${p.original_resolved_target} · 실행 당시 목표 ${p.original_executed_target}`,d).className='muted';const scroll=el('div',undefined,d);scroll.className='scroll';const t=el('table',undefined,scroll),h=el('tr',undefined,t);['반복','항목','낮음','보통','높음'].forEach(x=>el('th',x,h));for(const r of p.rounds){for(const [key,label] of [['priority','LLM 전략'],['movement','이동 의도'],['resolved_target','계산된 이동 목표'],['target_with_normal_trait_cost','성향 비용 보통 고정 목표'],['target_with_original_model_choice','원본 LLM 선택 고정 목표']]){const tr=el('tr',undefined,t);el('td',r.repeat,tr);el('td',label,tr);for(const level of levels){const v=r.levels[level]?.[key];el('td',key==='priority'?(strategies[v]||v||'—'):key==='movement'?(moves[v]||v||'—'):(v??'—'),tr);}}}el('p','기억·관측 참조의 세부 차이는 report.json의 model_choice에 기록되어 있습니다.',d).className='muted';}}
document.querySelectorAll('select').forEach(e=>e.addEventListener('change',render));render();
</script></html>'''


def render(report_path, output_path):
    report = json.loads(report_path.read_text(encoding="utf-8"))
    payload = json.dumps(report, ensure_ascii=False).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    output_path.write_text(TEMPLATE.replace("__REPORT__", payload), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="성향 비교 JSON에서 한국어 HTML 보고서를 생성합니다.")
    parser.add_argument("--input", type=Path, required=True, help="완료된 report.json")
    parser.add_argument("--output", type=Path, required=True, help="HTML 결과 파일")
    args = parser.parse_args()
    if args.output.exists() or args.input.resolve() == args.output.resolve():
        parser.error("기존 파일을 덮어쓰지 않습니다. 새 출력 파일을 지정하세요.")
    render(args.input, args.output)
    print(f"비교 보고서 생성: {args.output}")
