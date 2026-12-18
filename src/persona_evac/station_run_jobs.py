"""UI와 명령행에서 공통으로 사용하는 별도 보존 실행. 기존 결과를 교체하지 않는다."""
from __future__ import annotations

from contextlib import contextmanager,redirect_stdout,redirect_stderr
from datetime import datetime,timedelta,timezone
from pathlib import Path
from typing import Literal
import gc
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import traceback

from persona_evac.integration.station import StationRequest

RUN_ID=re.compile(r'^\d{8}T\d{6}$')
STAGED_FDS='gaehwasan_stair_fire_20261106_peak50_500s'


class SavedRunRequest(StationRequest):
    scenario_id:Literal['gaehwasan','gaehwasan_stair_fire']='gaehwasan'
    population_id:str|None=None


def read(path):return json.loads(Path(path).read_bytes())


def sha(path):
    with Path(path).open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()


def stamp():return datetime.now(timezone.utc).isoformat()


def write(path,value):
    path=Path(path);temp=path.with_name(path.name+'.partial')
    with temp.open('w',encoding='utf-8') as stream:
        json.dump(value,stream,ensure_ascii=False,indent=2);stream.write('\n')
    temp.replace(path)


def run_path(output,run_id):
    if not RUN_ID.fullmatch(run_id):raise ValueError('실행 번호 형식이 올바르지 않습니다.')
    path=Path(output)/'simulation_runs'/run_id
    if path.is_symlink():raise ValueError('연결 경로는 실행 폴더로 사용하지 않습니다.')
    return path


def prepare_inputs(root,output,request):
    from persona_evac.persona.population_inputs import population_input_paths
    from persona_evac.integration.fire_scenarios import build_fire_scenario
    from persona_evac.integration.fds_environment import geometry_hash
    root,output=Path(root),Path(output)
    source_path,config_path=population_input_paths(output/'gaehwasan/persona_source.json',root/'configs/scenarios/gaehwasan.json',request.agent_count,population_id=request.population_id)
    config=read(config_path)
    if config.get('simulation_enabled') is False:raise ValueError('계산 보류 설정을 먼저 해제해야 합니다.')
    source=read(source_path)
    if source.get('provenance',{}).get('provider') not in (None,'ollama'):
        raise ValueError('로컬 Ollama용 페르소나 준비가 필요합니다.')
    fds=None
    if request.scenario_id=='gaehwasan_stair_fire':
        config=build_fire_scenario(config,read(root/'configs/scenarios/gaehwasan_stair_fire.json'))
        if request.fire_mode!='fds':raise ValueError('계단 앞 화재 시나리오는 FDS 화재를 선택해야 합니다.')
        fds=output/'fds'/STAGED_FDS
        if read(fds/'validation.json').get('status')!='validated':raise ValueError('계단 앞 화재의 FDS 검증이 필요합니다.')
        deck=fds/'gaehwasan.fds'
    elif request.fire_mode=='fds':
        fds=output/'fds/gaehwasan';deck=root/'configs/fds/gaehwasan.fds'
    if fds:
        meta=read(fds/'derived/metadata.json')
        if meta['geometry_sha256']!=geometry_hash(config) or meta['deck_sha256']!=sha(deck):
            raise ValueError('선택한 시나리오와 FDS 입력이 일치하지 않습니다.')
        available=meta['time_end_s']-meta['fire'].get('evacuation_start_s',0)
        if request.duration_s>available+1e-6:raise ValueError(f'선택한 FDS 자료는 {available:g}초까지 계산할 수 있습니다.')
    return source_path,config_path,config,({'directory':str(fds/'derived'),'deck':str(deck)} if fds else None)


def find_saved_run(output,request):
    """같은 실행 설정의 완료 결과를 찾는다. 현재 코드로 재계산한 결과라고 표시하지 않는다."""
    directory=Path(output)/'simulation_runs'
    if not directory.is_dir():return None
    for run in sorted(directory.iterdir(),reverse=True):
        if not RUN_ID.fullmatch(run.name) or run.is_symlink() or not run.is_dir():continue
        try:
            report=read(run/'report.json')
            if not report.get('status','').startswith('계산 완료') or not (run/'results.json').is_file():continue
            manifest=read(run/('job.json' if (run/'job.json').is_file() else 'manifest.json'))
            settings=manifest.get('request',manifest.get('settings'))
            if not isinstance(settings,dict):continue
            settings=dict(settings)
            legacy_fire=settings.pop('fire',None)
            if 'fire_mode' not in settings and isinstance(legacy_fire,bool):
                settings['fire_mode']='fds' if legacy_fire else 'off'
            if 'behavior_mode' not in settings and manifest.get('model') and settings.get('profile_method')=='full_persona':
                settings['behavior_mode']='gemma'
            if (run/'job.json').is_file() and not (run/'local_replay/manifest.json').is_file():continue
            scenario=settings.get('scenario_id')
            if not scenario:
                config=run/'inputs/scenario.json'
                if config.is_file():scenario=read(config).get('station_slug')
                else:
                    # 이전 실행의 요청에는 시나리오 번호가 없으므로 결과의 작은 머리 부분만 읽는다.
                    with (run/'results.json').open('r',encoding='utf-8') as stream:head=stream.read(524288)
                    match=re.search(r'"scenario"\s*:\s*',head)
                    if not match:continue
                    scenario=json.JSONDecoder().raw_decode(head,match.end())[0].get('station_slug')
            saved=SavedRunRequest.model_validate({**settings,'scenario_id':scenario})
            if saved.model_dump()!=request.model_dump():continue
            if report.get('summary',{}).get('count')!=request.agent_count:continue
            if report.get('termination',{}).get('requested_duration_s')!=request.duration_s:continue
            bundle_path=run/'local_replay/manifest.json'
            if bundle_path.is_file():
                computed_code=read(bundle_path).get('source_implementation_sha256')
                if computed_code:
                    from persona_evac.station_artifacts import station_signature
                    if computed_code!=station_signature():continue
            return run
        except (OSError,ValueError,TypeError,KeyError):continue
    return None


def create_run(root,output,request):
    root,output=Path(root).resolve(),Path(output).resolve()
    if output!=root/'output':raise ValueError('보존 실행은 프로젝트의 output 폴더를 사용해야 합니다.')
    source_path,config_path,config,fds=prepare_inputs(root,output,request)
    directory=output/'simulation_runs';directory.mkdir(parents=True,exist_ok=True)
    now=datetime.now(timezone.utc)
    for offset in range(100):
        run=directory/(now+timedelta(seconds=offset)).strftime('%Y%m%dT%H%M%S')
        try:run.mkdir(exist_ok=False);break
        except FileExistsError:continue
    else:raise ValueError('새 실행 번호를 만들 수 없습니다.')
    write(run/'progress.json',{'state':'preparing','status':'입력·소스 보존 중','created_at':stamp(),'run_id':run.name})
    try:
        inputs=run/'inputs';inputs.mkdir()
        shutil.copy2(source_path,inputs/'persona_source.json')
        shutil.copy2(config_path,inputs/'population_scenario.json')
        write(inputs/'scenario.json',config);write(inputs/'request.json',request.model_dump())
        snapshots={}
        for folder in ('src','configs','scripts'):
            original=root/folder;destination=run/'workspace'/folder
            shutil.copytree(original,destination,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
            for path in destination.rglob('*'):
                if not path.is_file():continue
                relative=path.relative_to(run/'workspace');digest=sha(path)
                if digest!=sha(root/relative):raise ValueError('복사 중 소스가 변경됐습니다. 새로 계산을 시작해 주세요.')
                snapshots[str(relative).replace('\\','/')]=digest
        # 프로필 캐시와 모델 실행 설정만 별도 복제한다. 기존 결과와 판단 캐시는 건드리지 않는다.
        runtime=run/'rt';runtime.mkdir()
        profiles=output/'gaehwasan/private_profile_cache'
        if profiles.exists():
            from persona_evac.persona.experimental_profile import ExperimentalProfiles
            method=request.profile_method or ('full_persona' if request.behavior_mode=='gemma' else 'keyword_candidates')
            version=ExperimentalProfiles(profiles,method=method).version
            selected_profiles=profiles/version
            if selected_profiles.exists():shutil.copytree(selected_profiles,runtime/'gaehwasan/private_profile_cache'/version)
        settings=output/'ollama/runtime_config.json'
        if settings.exists():
            (runtime/'ollama').mkdir();shutil.copy2(settings,runtime/'ollama/runtime_config.json')
        manifest={'version':1,'run_id':run.name,'project_root':str(root),'output_root':str(output),
                  'request':request.model_dump(),'fds':fds,'source_sha256':sha(inputs/'persona_source.json'),
                  'config_sha256':sha(inputs/'scenario.json'),'snapshot_sha256':snapshots}
        if fds:
            manifest['fds_sha256']={name:sha(Path(fds['directory'])/name) for name in ('metadata.json','fields.npz')}
            shutil.copy2(fds['deck'],inputs/'gaehwasan.fds')
        write(run/'job.json',manifest)
        write(run/'progress.json',{'state':'queued','status':'계산 대기','run_id':run.name,'created_at':stamp(),'requested_duration_s':request.duration_s})
        return run
    except BaseException as exc:
        write(run/'progress.json',{'state':'failed','status':'입력 준비 실패','run_id':run.name,'error':str(exc),'finished_at':stamp()})
        raise


def launch_worker(run):
    run=Path(run).resolve();workspace=run/'workspace'
    env={**os.environ,'PYTHONPATH':os.pathsep.join([str(workspace/'src'),str(workspace)]),
         'PERSONA_EVAC_OUTPUT':str(run/'rt'),'PERSONA_EVAC_DECISION_CACHE':str(run/'decision_cache')}
    flags={'creationflags':subprocess.CREATE_NO_WINDOW} if os.name=='nt' else {'start_new_session':True}
    with (run/'worker.log').open('ab') as log:
        return subprocess.Popen([sys.executable,'-u','-B',str(workspace/'scripts/run_station_simulation.py'),
                                 '--worker-run',str(run)],cwd=workspace,env=env,stdin=subprocess.DEVNULL,
                                stdout=log,stderr=subprocess.STDOUT,**flags)


@contextmanager
def calculation_lock(output):
    directory=Path(output)/'runtime';directory.mkdir(exist_ok=True)
    with (directory/'station_simulation.lock').open('a+b') as lock:
        if os.name=='nt':
            import msvcrt
            import time
            lock.seek(0);lock.write(b'0');lock.flush();lock.seek(0)
            while True:
                try:msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1);break
                except OSError:time.sleep(1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(),fcntl.LOCK_EX)
        try:yield
        finally:
            if os.name=='nt':lock.seek(0);msvcrt.locking(lock.fileno(),msvcrt.LK_UNLCK,1)
            else:fcntl.flock(lock.fileno(),fcntl.LOCK_UN)


class ProgressStream:
    def __init__(self,stream,run,state):self.stream,self.run,self.state,self.buffer=stream,run,state,''
    def write(self,text):
        self.stream.write(text);self.stream.flush();self.buffer+=text
        while '\n' in self.buffer:
            line,self.buffer=self.buffer.split('\n',1)
            try:row=json.loads(line)
            except ValueError:continue
            if isinstance(row,dict) and 'time_s' in row:
                self.state.update(simulation_time_s=row['time_s'],updated_at=stamp())
                if 'private_phases' in row:self.state['phases']=row['private_phases']
                write(self.run/'progress.json',self.state)
        return len(text)
    def flush(self):self.stream.flush()


def execute_worker(run):
    run=Path(run).resolve();manifest=read(run/'job.json')
    if run.name!=manifest['run_id'] or run!=run_path(manifest['output_root'],manifest['run_id']).resolve():
        raise ValueError('실행 폴더와 보존 기록이 일치하지 않습니다.')
    retention=read(Path(manifest['project_root'])/'configs/result_retention.json')
    protected={'20261103T094404','20261103T120134'}|{r['run_id'] for r in retention['protected_runs']}
    if run.name in protected:raise ValueError('영구 보존 실행은 다시 계산하지 않습니다.')
    if (run/'results.json').exists():raise ValueError('완료 결과를 다시 계산하거나 덮어쓰지 않습니다.')
    with (run/'worker_claim.json').open('x',encoding='utf-8') as claim:json.dump({'pid':os.getpid(),'started_at':stamp()},claim)
    state={'state':'queued','status':'계산 대기','run_id':run.name,'worker_pid':os.getpid(),'updated_at':stamp(),
           'requested_duration_s':manifest['request']['duration_s']}
    write(run/'progress.json',state)
    try:
        with calculation_lock(manifest['output_root']):
            state.update(state='running',status='대피 계산 중',started_at=stamp(),simulation_time_s=0.)
            write(run/'progress.json',state)
            from persona_evac.station_artifacts import station_signature
            from persona_evac.integration.station_dynamics import simulate
            from persona_evac.integration.fds_environment import FireField
            signature=station_signature();request=SavedRunRequest.model_validate(manifest['request'])
            config=read(run/'inputs/scenario.json');source=read(run/'inputs/persona_source.json')
            if sha(run/'inputs/scenario.json')!=manifest['config_sha256'] or sha(run/'inputs/persona_source.json')!=manifest['source_sha256']:
                raise ValueError('보존된 입력 해시가 다릅니다.')
            for name,digest in manifest['snapshot_sha256'].items():
                if sha(run/'workspace'/name)!=digest:raise ValueError('보존한 소스가 변경됐습니다.')
            field=None
            if manifest['fds']:
                for name,digest in manifest['fds_sha256'].items():
                    if sha(Path(manifest['fds']['directory'])/name)!=digest:raise ValueError('FDS 자료가 변경됐습니다.')
                field=FireField(config,Path(manifest['fds']['directory']),run/'inputs/gaehwasan.fds')
            physical_settings={k:v for k,v in request.model_dump().items() if k not in {'scenario_id','population_id'}}
            physical=StationRequest.model_validate(physical_settings)
            stream=ProgressStream(sys.stdout,run,state)
            with redirect_stdout(stream),redirect_stderr(stream):result=simulate(source,config,physical,fire_field=field)
            if result['summary']['count']!=request.agent_count:raise ValueError('계산 인원과 요청 인원이 다릅니다.')
            if result['termination']['requested_duration_s']!=request.duration_s:raise ValueError('계산 시간과 요청 시간이 다릅니다.')
            if station_signature()!=signature:raise ValueError('실행 중 보존한 계산 코드가 변경됐습니다.')
            result['source']['artifact_sha256']=manifest['source_sha256']
            result['input_config_sha256']=manifest['config_sha256'];result['implementation_sha256']=signature
            result['calculation_request']=request.model_dump()
            result['computation']={'kind':'saved_station_run','code_sha256':signature,'run_id':run.name,'requested_duration_s':request.duration_s}
            state.update(state='saving',status='계산 결과 저장 중');write(run/'progress.json',state)
            temporary=run/'results.json.partial'
            with temporary.open('x',encoding='utf-8',buffering=1024*1024) as out:
                json.dump(result,out,ensure_ascii=False,separators=(',',':'));out.write('\n')
            try:os.link(temporary,run/'results.json')
            except FileExistsError:raise ValueError('기존 완료 결과를 덮어쓰지 않습니다.')
            except OSError:
                # 하드 링크가 없는 파일 시스템에서도 최종 경로는 배타적으로 생성한다.
                with temporary.open('rb') as source, (run/'results.json').open('xb') as target:
                    shutil.copyfileobj(source,target,1024*1024)
            temporary.unlink()
            digest=sha(run/'results.json')
            fallback=sum(d.get('source')=='fallback' for d in result.get('decisions',[]))
            report={'status':'계산 완료·별도 보존','finished_at':stamp(),'result_sha256':digest,
                    'summary':result['summary'],'termination':result['termination'],'fallback_count':fallback,
                    'performance':result.get('performance',{}),
                    'validation_scope':'인원·요청 시간·입력·계산 소스 확인. 전체 물리 타당성 검증을 의미하지 않습니다.'}
            write(run/'report.json',report)
            from persona_evac.integration.connector_stalls import audit_connector_approaches
            from persona_evac.integration.station_connectors import compile_network
            audit=audit_connector_approaches(result,compile_network(config))
            reviews=[] if audit['passed'] else ['시설 입구 장기 정체']
            if fallback:reviews.append('대체 판단 포함')
            write(run/'stair_fire_audit.json',{'artifact_sha256':digest,'passed':not reviews,
                  'checks_requiring_review':reviews,'checks':{'시설 입구 장기 정체':audit},'fallback_count':fallback})
            state.update(state='preparing_replay',status='화면용 재생 자료 생성 중');write(run/'progress.json',state)
            gc.collect()
            from scripts.build_saved_run_replay import build
            build(Path(manifest['project_root']),run,result=result)
            state.update(state='completed',status='계산 완료',finished_at=stamp(),summary=result['summary'],
                         result_url=f'/?result={run.name}',audit_review=bool(reviews))
            write(run/'progress.json',state)
    except BaseException as exc:
        state.update(state='failed',status='계산 실패',error=str(exc),finished_at=stamp())
        write(run/'progress.json',state);traceback.print_exc();raise
