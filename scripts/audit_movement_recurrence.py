"""저장 결과 전원의 입구 체류·반복 보행·복구 실패를 별도 파일로 조사한다."""
import argparse
from bisect import bisect_right
from collections import Counter,defaultdict
import hashlib
import json
import math
from pathlib import Path

import numpy as np

from persona_evac.integration.station_connectors import compile_network
from persona_evac.integration.connector_stalls import audit_connector_approaches


def scan(result,network):
    finish=result['summary']['total_time_s'];facilities=defaultdict(list)
    for sid,c in network['connectors'].items():
        facilities[network['nodes'][c['from_node']]['floor']].extend(
            (sid,tuple(lane['entry'][:2])) for lane in c['native_lane_specs'])
    recoveries=result['movement_diagnostics']['counterflow_recoveries']
    by_agent=defaultdict(list);navigation=defaultdict(list)
    for event in recoveries:by_agent[event['agent_id']].append(event)
    for event in result['navigation_updates']:navigation[event['agent_id']].append(event)
    dwell=[];loops=[];long_exploration=[];people=[]
    for a in result['agents']:
        aid=a['agent_id'];segments=a['segments'];starts=[s['start'] for s in segments]
        end=a['evacuation_time_s'] or finish
        samples=[];current=None
        def flush():
            if current and current['end_s']-current['start_s']>=15:
                dwell.append(current)
        for t in np.arange(0,end,.5):
            s=segments[max(0,bisect_right(starts,float(t))-1)]
            f=min(1.,max(0.,(t-s['start'])/max(1e-8,s['end']-s['start'])))
            p=tuple(s['from'][k]+f*(s['to'][k]-s['from'][k]) for k in ('x','y'))
            floor=s['from']['floor'];walking=s['status']=='walking'
            samples.append((float(t),p,floor,walking))
            if s['status'] not in {'walking','queueing','waiting'}:
                flush();current=None;continue
            dist,sid=min(((math.dist(p,q),sid) for sid,q in facilities[floor]),default=(math.inf,None))
            if dist>2.:
                flush();current=None;continue
            if current and current['connector_id']==sid and t-current['end_s']<=.51:
                current['end_s']=float(t)
                current['walked_m']+=math.dist(p,current['last_position'])
                current['last_position']=p
                current['intentional_wait_s']+=.5*(s['status']=='waiting')
            else:
                flush();current={'agent_id':aid,'connector_id':sid,'floor':floor,'start_s':float(t),
                                 'end_s':float(t),'walked_m':0.,'last_position':p,'intentional_wait_s':0.}
        flush()
        # 연속 보행 30초 동안 멀리 걷고 시작점 근처로 되돌아온 구간을 찾는다.
        # 탐색에 의한 정상 재방문도 포함하므로 후보로만 표시한다.
        candidates=[]
        for i in range(0,len(samples)-60,2):
            block=samples[i:i+61]
            if not all(s[3] and s[2]==block[0][2] for s in block):continue
            xy=np.array([s[1] for s in block]);walked=float(np.linalg.norm(np.diff(xy,axis=0),axis=1).sum())
            net=float(np.linalg.norm(xy[-1]-xy[0]));span=float(np.linalg.norm(xy.max(axis=0)-xy.min(axis=0)))
            if walked>=12 and net<=2 and span<=12:
                candidates.append({'agent_id':aid,'start_s':block[0][0],'end_s':block[-1][0],
                                   'floor':block[0][2],'walked_m':walked,'net_m':net,'bounding_diagonal_m':span,
                                   'max_window_navigation_updates':sum(block[0][0]<=n['time_s']<=block[-1][0] for n in navigation[aid])})
        groups=[]
        for e in candidates:
            if groups and groups[-1]['floor']==e['floor'] and e['start_s']<=groups[-1]['end_s']:
                groups[-1]['end_s']=e['end_s'];groups[-1]['windows']+=1
                groups[-1]['max_window_walked_m']=max(groups[-1]['max_window_walked_m'],e['walked_m'])
                groups[-1]['max_window_navigation_updates']=max(groups[-1]['max_window_navigation_updates'],e['max_window_navigation_updates'])
            else:groups.append({**e,'windows':1,'max_window_walked_m':e['walked_m']})
        loops.extend(groups)
        # 작은 원을 빨리 도는 경우뿐 아니라, 알려진 긴 복도를 돌아오는
        # 탐색도 확인한다. 실제 새 관측이 있는 탐색은 이 실패 조건에서 제외한다.
        if a.get('known_map'):
            cell_times=sorted(v[-1] for m in a['known_map'].values() for v in m['cell_first_seen'])
            nav=navigation[aid];nav_times=[n['time_s'] for n in nav]
            for i in range(0,len(samples)-240,20):
                block=samples[i:i+241];start=block[0][0];end=block[-1][0]
                if not all(s[3] and s[2]==block[0][2] for s in block):continue
                first=max(0,bisect_right(nav_times,start)-1);last=bisect_right(nav_times,end)
                if not nav[first:last] or not all(n.get('target','').startswith('explore:') for n in nav[first:last]):continue
                new_cells=bisect_right(cell_times,end)-bisect_right(cell_times,start)
                if new_cells>5:continue
                xy=np.array([s[1] for s in block]);walked=float(np.linalg.norm(np.diff(xy,axis=0),axis=1).sum())
                net=float(np.linalg.norm(xy[-1]-xy[0]))
                if walked>=50 and net<=10:
                    long_exploration.append({'agent_id':aid,'start_s':start,'end_s':end,'walked_m':walked,
                                             'net_m':net,'new_cells':new_cells,'floor':block[0][2]})
        people.append({'agent_id':aid,'evacuation_time_s':a['evacuation_time_s'],
                       'walked_m':a['distance_walked_m'],'noncompletion_cause':a.get('noncompletion_cause'),
                       'recovery_count':len(by_agent[aid]),'failed_recoveries':[e for e in by_agent[aid] if e.get('outcome')=='stalled_replan'],
                       'portal_approach_failures':a.get('portal_approach_failures',[]),'loop_candidates':groups,
                       'navigation_count':len(navigation[aid]),
                       'passages':[{k:p.get(k) for k in ('stair_id','arrival','entry','exit','lane')}
                                   for p in result['passages'] if p['agent_id']==aid]})
    for episode in dwell:
        aid=episode['agent_id'];start=episode['start_s'];end=episode['end_s'];sid=episode['connector_id']
        episode['duration_s']=end-start
        episode['recovery_count']=sum(start<=e['time_s']<=end for e in by_agent[aid])
        episode['other_entries']=sum(p['agent_id']!=aid and p['stair_id']==sid and start<=p['entry']<=end for p in result['passages'])
        episode['entry_after_s']=next((p['entry'] for p in result['passages'] if p['agent_id']==aid and p['stair_id']==sid and p['entry']>=start),None)
        occupied=sorted((max(start,p['entry']),min(end,p['exit'] if p['exit'] is not None else finish))
                        for p in result['passages'] if p['stair_id']==sid and p['entry']<end and (p['exit'] is None or p['exit']>start))
        merged=[]
        for left,right in occupied:
            if merged and left<=merged[-1][1]:merged[-1][1]=max(merged[-1][1],right)
            else:merged.append([left,right])
        episode['occupied_s']=sum(right-left for left,right in merged)
    suspicious_gates=[e for e in dwell if network['connectors'][e['connector_id']]['kind']=='fare_gate'
                      and e['duration_s']>=30 and e['intentional_wait_s']<5 and e['occupied_s']<e['duration_s']*.5]
    suspicious_loops=[e for e in loops if e['max_window_navigation_updates']>=30]
    localized=audit_connector_approaches(result,network,minimum_duration_s=5)
    localized.pop('passed')
    localized['interpretation']='5초 이상 짧은 정체를 조사하기 위한 기록이며 활성화 승인·실패 판정이 아니다.'
    return {'people_checked':len(people),'recurrence_validation':{'passed':not suspicious_gates and not suspicious_loops and not long_exploration,
            'gate_dwell_with_unused_capacity':suspicious_gates,'high_churn_returning_walks':suspicious_loops,
            'long_unproductive_exploration':long_exploration},
            'criteria':{'sample_s':.5,'facility_radius_m':2.,'facility_minimum_dwell_s':15.,
             'loop_window_s':30,'loop_minimum_walked_m':12,'loop_maximum_net_m':2,'loop_maximum_bounding_diagonal_m':12,
             'recurrence_gate_minimum_dwell_s':30,'recurrence_gate_maximum_intentional_wait_s':5,
             'recurrence_gate_maximum_occupied_fraction':.5,'recurrence_loop_minimum_navigation_updates':30,
             'long_exploration_window_s':120,'long_exploration_minimum_walked_m':50,
             'long_exploration_maximum_net_m':10,'long_exploration_maximum_new_cells':5},
            'caution':'입구 체류는 줄 대기·양보·경로 선택을 포함하고, 반복 보행 후보는 정상 탐색도 포함한다. 원인을 별도 확인해야 하며 대피 완료를 복구 동작 성공과 동일시하지 않는다.',
            'connector_stalls':localized,
            'recovery_count':len(recoveries),'failed_recovery_count':sum(e.get('outcome')=='stalled_replan' for e in recoveries),
            'long_facility_dwell':sorted(dwell,key=lambda e:e['duration_s'],reverse=True),
            'loop_candidates':sorted(loops,key=lambda e:e['end_s']-e['start_s'],reverse=True),
            'people':people}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('result',type=Path);p.add_argument('--output',type=Path,required=True)
    args=p.parse_args();raw=args.result.read_bytes();r=json.loads(raw)
    net=compile_network(json.loads(Path('configs/scenarios/gaehwasan.json').read_bytes()))
    report=scan(r,net);report['result_sha256']=hashlib.sha256(raw).hexdigest()
    report['source_result']=str(args.result);report['new_llm_calls']=0
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with args.output.open('x',encoding='utf-8') as out:json.dump(report,out,ensure_ascii=False,indent=2)
    print(json.dumps({k:v for k,v in report.items() if k not in {'people','connector_stalls'}},ensure_ascii=False))


if __name__=='__main__':main()
