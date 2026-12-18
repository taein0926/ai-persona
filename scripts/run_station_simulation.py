"""화면과 같은 입력·보존 절차로 기본 또는 계단 앞 화재의 대피 계산을 실행한다."""
import argparse
import json
from pathlib import Path
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))


def main():
    parser=argparse.ArgumentParser(description=__doc__,add_help=False)
    parser.add_argument('-h','--help',action='help',help='도움말을 표시합니다.')
    parser._optionals.title='실행 옵션'
    parser.add_argument('--scenario',choices=('gaehwasan','gaehwasan_stair_fire'),default='gaehwasan_stair_fire',help='계산할 시나리오')
    parser.add_argument('--agents',type=int,default=200,help='대피 인원(10~200명)')
    parser.add_argument('--seconds',type=float,default=500,help='시뮬레이션 계산 시간(초)')
    parser.add_argument('--behavior',type=lambda value:'gemma' if value=='qwen' else value,
                        choices=('gemma','off'),default='gemma',help='gemma: 로컬 Gemma 판단, off: 기본 이동')
    parser.add_argument('--fire',choices=('fds','off'),default='fds',help='FDS 화재 또는 화재 끄기')
    parser.add_argument('--population-id',default=None,help='사용할 별도 준비 인구 디렉터리명(output/gaehwasan/populations/<id>)')
    parser.add_argument('--profile-method',choices=('full_persona','full_persona_v4','keyword_candidates'),default=None,help='성향 분류 방식')
    parser.add_argument('--enable-overtaking',action='store_true',help='추월 적극성 기반 국소 추월 활성화')
    parser.add_argument('--background',action='store_true',help='계산을 백그라운드에서 시작하고 실행 번호를 출력')
    parser.add_argument('--check',action='store_true',help='입력과 FDS 범위만 점검하고 계산을 시작하지 않음')
    parser.add_argument('--worker-run',type=Path,help=argparse.SUPPRESS)
    args=parser.parse_args()
    from persona_evac.station_run_jobs import SavedRunRequest,create_run,launch_worker,execute_worker,read,prepare_inputs
    if args.worker_run:
        execute_worker(args.worker_run);return
    root=Path(__file__).resolve().parents[1]
    request=SavedRunRequest(scenario_id=args.scenario,agent_count=args.agents,duration_s=args.seconds,
                           behavior_mode=args.behavior,fire_mode=args.fire,
                           profile_method=args.profile_method or ('full_persona' if args.behavior=='gemma' else 'keyword_candidates'),
                           enable_overtaking=args.enable_overtaking,
                           population_id=args.population_id)
    if args.check:
        source,config,_,fds=prepare_inputs(root,root/'output',request)
        print(json.dumps({'상태':'입력 점검 완료·계산 시작 안 함','요청':request.model_dump(),
                          '페르소나':str(source),'지도':str(config),'FDS':fds},ensure_ascii=False),flush=True)
        return
    run=create_run(root,root/'output',request);process=launch_worker(run)
    print(f'실행 번호: {run.name}\n진행 기록: {run / "progress.json"}\n완료 화면: http://localhost:8010/?result={run.name}',flush=True)
    if args.background:return
    previous=None
    while process.poll() is None:
        status=read(run/'progress.json');current=(status['state'],status.get('simulation_time_s'))
        if current!=previous:
            print(f'{status["status"]} · {status.get("simulation_time_s",0):g}/{args.seconds:g}초',flush=True);previous=current
        time.sleep(2)
    final=read(run/'progress.json')
    print(json.dumps(final,ensure_ascii=False),flush=True)
    if process.returncode:raise SystemExit(process.returncode)


if __name__=='__main__':main()
