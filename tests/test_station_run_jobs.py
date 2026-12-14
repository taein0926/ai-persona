from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
import shutil

import pytest
from fastapi.testclient import TestClient

from persona_evac import station_run_jobs as jobs


@pytest.fixture
def project(tmp_path):
    root=tmp_path;output=root/'output'
    (root/'configs/scenarios').mkdir(parents=True);(root/'scripts').mkdir();(root/'src').mkdir()
    (root/'src/example.py').write_text('snapshot = True\n')
    (root/'scripts/run_station_simulation.py').write_text('# 실행 파일 사본\n',encoding='utf-8')
    (root/'configs/result_retention.json').write_text('{"protected_runs":[]}',encoding='utf-8')
    config=json.loads(Path('configs/scenarios/gaehwasan.json').read_text(encoding='utf-8'))
    (root/'configs/scenarios/gaehwasan.json').write_text(json.dumps(config))
    shutil_source=Path('configs/scenarios/gaehwasan_stair_fire.json').read_bytes()
    (root/'configs/scenarios/gaehwasan_stair_fire.json').write_bytes(shutil_source)
    (output/'gaehwasan').mkdir(parents=True)
    (output/'gaehwasan/persona_source.json').write_text(json.dumps({'variants':{'C':[{}]*10}}))
    (output/'gaehwasan/results.json').write_bytes(b'previous-result')
    return root,output,config


def request(**kwargs):
    return jobs.SavedRunRequest(agent_count=10,duration_s=5,behavior_mode='off',fire_mode='off',
                                profile_method='keyword_candidates',**kwargs)


def test_each_request_gets_new_inputs_sources_and_preserves_previous_result(project):
    root,output,config=project
    first=jobs.create_run(root,output,request());second=jobs.create_run(root,output,request())
    assert first!=second
    assert (output/'gaehwasan/results.json').read_bytes()==b'previous-result'
    assert jobs.read(first/'inputs/scenario.json')==config
    assert jobs.read(first/'inputs/request.json')['duration_s']==5
    manifest=jobs.read(first/'job.json')
    assert manifest['snapshot_sha256']['src/example.py']==jobs.sha(first/'workspace/src/example.py')
    assert not (first/'results.json').exists()


def test_staged_scenario_and_duration_use_matching_fds_and_reject_out_of_range(project):
    from persona_evac.integration.fire_scenarios import build_fire_scenario
    from persona_evac.integration.fds_environment import geometry_hash
    root,output,base=project
    config=build_fire_scenario(base,jobs.read(root/'configs/scenarios/gaehwasan_stair_fire.json'))
    fds=output/'fds'/jobs.STAGED_FDS;(fds/'derived').mkdir(parents=True)
    (fds/'gaehwasan.fds').write_bytes(b'fds-fixture')
    jobs.write(fds/'validation.json',{'status':'validated'})
    jobs.write(fds/'derived/metadata.json',{'geometry_sha256':geometry_hash(config),
               'deck_sha256':jobs.sha(fds/'gaehwasan.fds'),'time_end_s':500,'fire':config['fire']})
    selected=jobs.SavedRunRequest(scenario_id='gaehwasan_stair_fire',agent_count=10,duration_s=500,fire_mode='fds')
    _,_,chosen,field=jobs.prepare_inputs(root,output,selected)
    assert chosen['station_slug']=='gaehwasan_stair_fire'
    assert chosen['fire']['stair_closures'][0]['start_s']==50
    assert field['directory']==str(fds/'derived')
    with pytest.raises(ValueError,match='500'):jobs.prepare_inputs(root,output,selected.model_copy(update={'duration_s':600}))
    assert not (output/'simulation_runs').exists()


def test_worker_streams_result_and_builds_bound_replay_without_global_overwrite(project,monkeypatch):
    root,output,_=project;run=jobs.create_run(root,output,request())
    monkeypatch.setattr('persona_evac.station_artifacts.station_signature',lambda:'frozen-code')
    payload={'scenario':{'station_slug':'gaehwasan','floors':[{'id':'B2'}]},'source':{},
             'summary':{'count':10,'completed_count':0,'all_evacuated':False,'total_time_s':5.},
             'termination':{'reason':'time_limit','requested_duration_s':5.,'available_duration_s':5.},
             'fire':{'enabled':False},'agents':[{'agent_id':i,'observations':[],'people_observations':[],'segments':[]} for i in range(10)]}
    calls=[]
    def simulate(source,config,req,**kwargs):calls.append(req);return deepcopy(payload)
    monkeypatch.setattr('persona_evac.integration.station_dynamics.simulate',simulate)
    monkeypatch.setattr('persona_evac.integration.connector_stalls.audit_connector_approaches',lambda *args:{'passed':True})
    jobs.execute_worker(run)
    assert len(calls)==1 and calls[0].duration_s==5
    assert jobs.read(run/'progress.json')['state']=='completed'
    assert jobs.read(run/'local_replay/manifest.json')['source_result_sha256']==jobs.sha(run/'results.json')
    assert (output/'gaehwasan/results.json').read_bytes()==b'previous-result'
    with pytest.raises(ValueError,match='덮어쓰지'):jobs.execute_worker(run)


def test_changed_snapshot_fails_before_any_physics(project,monkeypatch):
    root,output,_=project;run=jobs.create_run(root,output,request())
    (run/'workspace/src/example.py').write_text('changed = True\n')
    monkeypatch.setattr('persona_evac.station_artifacts.station_signature',lambda:'frozen-code')
    monkeypatch.setattr('persona_evac.integration.station_dynamics.simulate',lambda *args,**kwargs:pytest.fail('입력이 바뀐 실행의 계산 금지'))
    with pytest.raises(ValueError,match='소스'):jobs.execute_worker(run)
    assert jobs.read(run/'progress.json')['state']=='failed'
    assert not (run/'results.json').exists()


def test_frozen_command_line_worker_runs_short_fixture_and_preserves_existing_result(tmp_path,monkeypatch):
    from station_fixtures import source
    root=tmp_path/'project';root.mkdir();output=root/'output'
    for name in ('src','configs','scripts'):
        shutil.copytree(Path(name),root/name,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    (output/'gaehwasan').mkdir(parents=True)
    jobs.write(output/'gaehwasan/persona_source.json',source(10))
    previous=output/'gaehwasan/results.json';previous.write_bytes(b'previous-result')
    monkeypatch.setenv('OLLAMA_BASE_URL','http://127.0.0.1:1')
    run=jobs.create_run(root,output,request());process=jobs.launch_worker(run)
    try:
        code=process.wait(timeout=90)
        assert code==0,(run/'worker.log').read_text(errors='replace')[-5000:]
        assert jobs.read(run/'progress.json')['state']=='completed'
        report=jobs.read(run/'report.json')
        assert report['summary']['count']==10 and report['termination']['requested_duration_s']==5
        assert report['performance']['profile_inference_calls']==0
        assert report['performance']['llm_call_count']==0
        assert (run/'local_replay/replay.json.gz').is_file()
        assert previous.read_bytes()==b'previous-result'
    finally:
        if process.poll() is None:process.terminate();process.wait(timeout=10)


def test_api_accepts_selected_scenario_time_and_exposes_progress_without_calculation(tmp_path,monkeypatch):
    from persona_evac.visualization import app as api
    monkeypatch.setattr(api,'OUTPUT',tmp_path/'output');calls=[]
    run=tmp_path/'output/simulation_runs/20261109T120000';run.mkdir(parents=True)
    jobs.write(run/'job.json',{'version':1})
    jobs.write(run/'progress.json',{'state':'running','status':'대피 계산 중','simulation_time_s':20})
    monkeypatch.setattr(api,'create_run',lambda root,output,req:(calls.append(req) or run))
    monkeypatch.setattr(api,'launch_worker',lambda path:SimpleNamespace(poll=lambda:None))
    with TestClient(api.app) as client:
        response=client.post('/api/gaehwasan/runs',json={'scenario_id':'gaehwasan_stair_fire','agent_count':200,'duration_s':500,'fire_mode':'fds'})
        assert response.status_code==202
        assert calls[0].scenario_id=='gaehwasan_stair_fire' and calls[0].duration_s==500
        status=client.get(response.json()['status_url'])
        assert status.status_code==200 and status.json()['simulation_time_s']==20
        assert client.post('/api/gaehwasan/runs',json={'scenario_id':'unknown'}).status_code==422
        assert client.get('/api/gaehwasan/runs/not-a-run').status_code==422
    api.SAVED_JOBS.pop(run.name,None)


def test_saved_result_lookup_matches_settings_and_never_launches_new_worker(tmp_path,monkeypatch):
    from persona_evac.visualization import app as api
    output=tmp_path/'output';run=output/'simulation_runs/20261106T163417'
    (run/'inputs').mkdir(parents=True)
    selected=jobs.SavedRunRequest(scenario_id='gaehwasan_stair_fire',agent_count=200,duration_s=500,fire_mode='fds',behavior_mode='gemma',profile_method='full_persona')
    old_settings=selected.model_dump();old_settings.pop('scenario_id')
    jobs.write(run/'manifest.json',{'settings':old_settings})
    jobs.write(run/'inputs/scenario.json',{'station_slug':'gaehwasan_stair_fire'})
    jobs.write(run/'results.json',{'scenario':{'station_slug':'gaehwasan_stair_fire'}})
    jobs.write(run/'report.json',{'status':'계산 완료·미적용','summary':{'count':200},'termination':{'requested_duration_s':500}})
    assert jobs.find_saved_run(output,selected)==run
    for change in ({'duration_s':600},{'scenario_id':'gaehwasan'},{'behavior_mode':'off'},{'agent_count':100}):
        assert jobs.find_saved_run(output,selected.model_copy(update=change)) is None
    monkeypatch.setattr(api,'OUTPUT',output)
    monkeypatch.setattr(api,'create_run',lambda *args:pytest.fail('저장 결과가 있는데 새 실행 생성'))
    monkeypatch.setattr(api,'launch_worker',lambda *args:pytest.fail('저장 결과가 있는데 계산 시작'))
    with TestClient(api.app) as client:
        response=client.post('/api/gaehwasan/runs',json=selected.model_dump())
        assert response.status_code==202 and response.json()['reused'] is True
        assert response.json()['run_id']==run.name
    (run/'inputs/scenario.json').unlink()
    assert jobs.find_saved_run(output,selected)==run
    jobs.write(run/'report.json',{'status':'계산 실패'})
    assert jobs.find_saved_run(output,selected) is None


def test_known_outdated_computation_is_not_reused_after_movement_fix(tmp_path,monkeypatch):
    from persona_evac import station_artifacts
    output=tmp_path/'output';run=output/'simulation_runs/20261109T053707'
    (run/'local_replay').mkdir(parents=True)
    selected=jobs.SavedRunRequest(scenario_id='gaehwasan_stair_fire',agent_count=200,duration_s=500,fire_mode='fds')
    jobs.write(run/'job.json',{'request':selected.model_dump()})
    jobs.write(run/'results.json',{'unchanged':'stored-result'})
    jobs.write(run/'report.json',{'status':'계산 완료','summary':{'count':200},'termination':{'requested_duration_s':500}})
    jobs.write(run/'local_replay/manifest.json',{'source_implementation_sha256':'before-fix'})
    before=(run/'results.json').read_bytes()
    monkeypatch.setattr(station_artifacts,'station_signature',lambda:'after-fix')
    assert jobs.find_saved_run(output,selected) is None
    assert (run/'results.json').read_bytes()==before
    jobs.write(run/'local_replay/manifest.json',{'source_implementation_sha256':'after-fix'})
    assert jobs.find_saved_run(output,selected)==run


def test_original_100_person_manifest_reuses_train_fire_600s_without_recalculation(tmp_path,monkeypatch):
    from persona_evac.visualization import app as api
    output=tmp_path/'output';run=output/'simulation_runs/20261103T120134';run.mkdir(parents=True)
    jobs.write(run/'manifest.json',{'model':'gemma4:e2b-it-qat','settings':{
        'agent_count':100,'fire':True,'duration_s':600,'experiment_seed':20261027,'profile_method':'full_persona'}})
    jobs.write(run/'results.json',{'scenario':{'station_slug':'gaehwasan'}})
    jobs.write(run/'report.json',{'status':'계산 완료·미적용','summary':{'count':100},'termination':{'requested_duration_s':600}})
    request=jobs.SavedRunRequest(scenario_id='gaehwasan',agent_count=100,duration_s=600,
                               fire_mode='fds',behavior_mode='gemma',profile_method='full_persona')
    assert jobs.find_saved_run(output,request)==run
    assert jobs.find_saved_run(output,request.model_copy(update={'duration_s':500})) is None
    assert jobs.find_saved_run(output,request.model_copy(update={'behavior_mode':'off'})) is None
    monkeypatch.setattr(api,'OUTPUT',output)
    monkeypatch.setattr(api,'create_run',lambda *args:pytest.fail('기존 100명 결과 대신 신규 실행 생성'))
    monkeypatch.setattr(api,'launch_worker',lambda *args:pytest.fail('기존 100명 결과 대신 신규 계산 시작'))
    with TestClient(api.app) as client:
        response=client.post('/api/gaehwasan/runs',json=request.model_dump())
        assert response.json()['reused'] is True and response.json()['run_id']=='20261103T120134'


def test_gemma_is_saved_canonical_name_and_legacy_alias_reuses_same_result(tmp_path):
    selected=jobs.SavedRunRequest(behavior_mode='gemma',agent_count=200,duration_s=500,
                                 fire_mode='fds',profile_method='full_persona',scenario_id='gaehwasan_stair_fire')
    legacy=jobs.SavedRunRequest.model_validate({**selected.model_dump(),'behavior_mode':'qwen'})
    assert selected.model_dump()==legacy.model_dump()
    assert selected.model_dump()['behavior_mode']=='gemma'
    run=tmp_path/'simulation_runs/20261106T163417';(run/'inputs').mkdir(parents=True)
    jobs.write(run/'manifest.json',{'settings':{**selected.model_dump(),'behavior_mode':'qwen'}})
    jobs.write(run/'results.json',{'scenario':{'station_slug':'gaehwasan_stair_fire'}})
    jobs.write(run/'report.json',{'status':'계산 완료','summary':{'count':200},'termination':{'requested_duration_s':500}})
    assert jobs.find_saved_run(tmp_path,selected)==run
