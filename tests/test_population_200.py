"""시간 진행과 실제 추론 없이 200명 입력 선택·배치·API 경계를 검사한다."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path

import jupedsim as jps
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from persona_evac.integration.station import StationRequest, initialize_station
from persona_evac.llm.ollama import LocalOllama
from persona_evac.persona.population_inputs import extend_spawn_points, file_hash, population_input_paths
from station_fixtures import config, source


@pytest.fixture(autouse=True)
def no_calculation(monkeypatch):
    def forbidden(*args, **kwargs): pytest.fail('사전 입력 검증 중 시간 진행·실제 추론 금지')
    monkeypatch.setattr(jps.Simulation, 'iterate', forbidden)
    monkeypatch.setattr(LocalOllama, 'generate', forbidden)


@pytest.fixture(scope='module')
def expanded():
    base = config()
    return base, extend_spawn_points(base)


def test_population_placement_preserves_existing_people_and_geometry(expanded):
    base, extended = expanded
    assert extended['spawn_points'][:100] == base['spawn_points']
    assert {k:v for k,v in base.items() if k != 'spawn_points'} == {
        k:v for k,v in extended.items() if k != 'spawn_points'}
    people = source(200)
    for count in (50, 100, 200):
        setup = initialize_station(people, extended, StationRequest(agent_count=count), preview_only=True)
        assert len(setup['agents']) == len({a['persona']['uuid'] for a in setup['agents']}) == count
        assert all(not a['segments'] and a['evacuation_time_s'] is None for a in setup['agents'])
    spec = importlib.util.spec_from_file_location('population_preparation', 'scripts/prepare_population_200.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    proof = module.validate_placement(people, extended)
    assert proof['agents_initialized'] == 200 and proof['iterate_calls'] == 0
    assert proof['elapsed_simulation_time_s'] == 0 and proof['minimum_center_gap_m'] >= 1.2-1e-9
    assert proof['cases']['200']['spawn_counts'] == {'A':160, 'B':40}
    assert proof['cases']['50']['spawn_counts'] == {'A':40, 'B':10}


@pytest.mark.parametrize('count', [201, 9, 200.5, '200', True])
def test_population_request_rejects_invalid_values(count):
    with pytest.raises(ValidationError): StationRequest(agent_count=count)


@pytest.fixture
def prepared(tmp_path, expanded):
    base_config, extended_config = expanded
    def write(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding='utf-8')
        return path
    source_path = write(tmp_path/'output/gaehwasan/persona_source.json', source(100))
    config_path = write(tmp_path/'configs/scenarios/gaehwasan.json', base_config)
    directory = source_path.parent/'populations/200'
    write(directory/'persona_source.json', source(200))
    write(directory/'scenario.json', extended_config)
    report = {'status':'prepared_not_run', 'count':200,
        'base_source_sha256':file_hash(source_path), 'base_config_sha256':file_hash(config_path),
        'prepared_files':{name:file_hash(directory/name) for name in ('persona_source.json','scenario.json')}}
    write(directory/'preparation.json', report)
    return source_path, config_path, directory, write


def test_prepared_input_selection_and_tamper_rejection(prepared):
    base, config_path, directory, write = prepared
    assert population_input_paths(base, config_path, 50) == (base, config_path)
    assert population_input_paths(base, config_path, 100) == (base, config_path)
    assert population_input_paths(base, config_path, 200) == (directory/'persona_source.json', directory/'scenario.json')
    saved = (directory/'scenario.json').read_bytes()
    write(directory/'scenario.json', {})
    with pytest.raises(ValueError, match='해시'): population_input_paths(base, config_path, 200)
    (directory/'scenario.json').write_bytes(saved)
    write(config_path, {})
    with pytest.raises(ValueError, match='기존 입력'): population_input_paths(base, config_path, 200)
    assert population_input_paths(base, config_path, 100) == (base, config_path)


def test_command_line_runner_resolves_extended_inputs_with_stub_only(prepared, monkeypatch, tmp_path):
    from persona_evac.integration import station
    base, config_path, directory, _ = prepared
    captured = []
    def stub(people, settings, request):
        captured.append((people, settings, request))
        return {'source':{}, 'agents':[]}
    monkeypatch.setattr(station, 'simulate_station', stub)
    output = tmp_path/'stub-result.json'
    station.run_station(base, config_path, output, agent_count=200)
    assert len(captured) == 1 and len(captured[0][0]['variants']['C']) == 200
    assert len(captured[0][1]['spawn_points']) == 200
    result = json.loads(output.read_bytes())
    assert result['source']['artifact_sha256'] == file_hash(directory/'persona_source.json')
    assert result['input_config_sha256'] == file_hash(directory/'scenario.json')


def test_reclassified_population_is_shared_by_all_counts_and_verified(prepared):
    base, config_path, directory, write = prepared
    report_path = directory/'preparation.json'
    report = json.loads(report_path.read_bytes())
    report['use_for_all_counts'] = True
    write(report_path, report)
    for count in (50, 100, 200):
        selected, config = population_input_paths(base, config_path, count)
        assert selected == directory/'persona_source.json'
        assert config == (config_path if count <= 100 else directory/'scenario.json')
    write(directory/'persona_source.json', {})
    for count in (50, 100, 200):
        with pytest.raises(ValueError, match='해시'):
            population_input_paths(base, config_path, count)


def test_api_uses_prepared_200_and_keeps_result_on_preview(prepared, monkeypatch, tmp_path):
    from persona_evac.visualization import app as module
    base, config_path, directory, write = prepared
    monkeypatch.setattr(module, 'ROOT', tmp_path)
    monkeypatch.setattr(module, 'OUTPUT', tmp_path/'output')
    monkeypatch.setattr(module, '_station_signature', lambda:'test-code')
    monkeypatch.setattr(module, 'LOADED_SIGNATURE', 'test-code')
    monkeypatch.setattr(module, 'policy_matches', lambda _:True)
    module._JSON_FILES.clear()
    result_path = write(base.parent/'results.json', {'preserved':True})
    before = result_path.read_bytes()
    calls = []
    def stub(people, settings, request):
        calls.append((people, settings, request))
        return {'source':{}, 'agents':[{}]*200, 'summary':{'count':200}}
    monkeypatch.setattr(module, 'simulate_station', stub)
    with TestClient(module.app) as client:
        for count in (50, 100, 200):
            response = client.get(f'/api/gaehwasan/setup?agent_count={count}')
            assert response.status_code == 200, response.text
            assert len(response.json()['agents']) == count
        assert not calls and result_path.read_bytes() == before
        response = client.post('/api/gaehwasan', json={'agent_count':200})
        assert response.status_code == 200, response.text
        assert len(calls) == 1 and len(calls[0][0]['variants']['C']) == 200
        assert len(calls[0][1]['spawn_points']) == 200
        assert response.json()['input_config_sha256'] == file_hash(directory/'scenario.json')
        assert client.get('/api/gaehwasan').status_code == 200
