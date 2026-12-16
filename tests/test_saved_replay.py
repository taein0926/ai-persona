"""현재 계산과 과거 저장 결과의 재생을 분리하고 파일 보존을 검사한다."""
from copy import deepcopy
import hashlib
import json

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest


@pytest.fixture
def saved_replay(tmp_path, monkeypatch):
    from persona_evac.visualization import app as module
    from persona_evac.llm.ollama import LocalOllama

    monkeypatch.setattr(module, 'ROOT', tmp_path)
    monkeypatch.setattr(module, 'OUTPUT', tmp_path/'output')
    monkeypatch.setattr(module, '_station_signature', lambda: 'current-code')
    monkeypatch.setattr(module, 'LOADED_SIGNATURE', 'loaded-before-change')
    monkeypatch.setattr(module, 'policy_matches', lambda _: False)
    module._JSON_FILES.clear()

    def forbidden(*args, **kwargs):
        pytest.fail('저장 결과 조회 중 계산·원본 갱신·모델 연결 금지')

    monkeypatch.setattr(module, 'simulate_station', forbidden)
    monkeypatch.setattr(module, '_station_source_path', forbidden)
    monkeypatch.setattr(LocalOllama, '__init__', forbidden)

    def write(relative, payload):
        path = tmp_path/relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding='utf-8')
        return path

    config = write('configs/scenarios/gaehwasan.json', {'id': 'current-map'})
    result = {
        'implementation_sha256': 'stored-code', 'input_config_sha256': 'stored-map',
        'scenario': {'id': 'stored-map', 'floors': [{'id': 'B2'}]},
        'summary': {'count': 1, 'completed_count': 0, 'total_time_s': 10},
        'agents': [{'agent_id': 1, 'segments': [
            {'start': 0, 'end': 10, 'status': 'walking', 'from': {'x': 0}, 'to': {'x': 1}}
        ]}],
        'fire': {'enabled': True, 'metadata': {'engine': 'stored-FDS'}},
        'decisions': [{'agent_id': 1, 'time_s': 1, 'priority': 'experience'}],
    }
    artifact = write('output/gaehwasan/results.json', result)

    def activate():
        return write('output/gaehwasan/private_verification/activation.json', {
            'artifact_sha256': hashlib.sha256(artifact.read_bytes()).hexdigest(),
            'implementation_sha256': result['implementation_sha256'],
        })

    activation = activate()
    return module, artifact, activation, result, config, activate


def test_verified_history_replays_exact_snapshot_without_mutating_cache_or_files(saved_replay):
    module, artifact, activation, result, _, _ = saved_replay
    before = {path: path.read_bytes() for path in (artifact, activation)}
    with TestClient(module.app) as client:
        assert client.get('/api/gaehwasan').status_code == 409
        response = client.get('/api/gaehwasan/replay')
        assert response.status_code == 200
        payload = response.json()
        assert {key: value for key, value in payload.items() if key != 'artifact_status'} == result
        assert payload['artifact_status'] == {
            'mode': 'stored_replay', 'snapshot_verified': True,
            'artifact_sha256': hashlib.sha256(before[artifact]).hexdigest(),
            'implementation_matches': False, 'config_matches': False,
            'policy_matches': False, 'automatic_recomputation': False,
        }
        # 저장 결과를 현재 코드로 계산한 결과로 취급하지 않는다.
        assert client.post('/api/gaehwasan', json={}).status_code == 409
    assert {path: path.read_bytes() for path in before} == before
    assert 'artifact_status' not in module._read_json(artifact)


@pytest.mark.parametrize('change', ['missing', 'invalid_json', 'digest', 'code'])
def test_missing_or_changed_activation_never_bypasses_verification(saved_replay, change):
    module, artifact, activation, _, _, _ = saved_replay
    before = artifact.read_bytes()
    if change == 'missing':
        activation.unlink()
    elif change == 'invalid_json':
        activation.write_text('{', encoding='utf-8')
    else:
        record = json.loads(activation.read_bytes())
        record['artifact_sha256' if change == 'digest' else 'implementation_sha256'] = 'changed'
        activation.write_text(json.dumps(record), encoding='utf-8')
    with pytest.raises(HTTPException) as error:
        module.gaehwasan_saved_replay()
    assert error.value.status_code == 409
    assert error.value.detail['code'] == 'station_replay_unverified'
    assert artifact.read_bytes() == before


def test_changed_result_bytes_are_rejected_even_when_json_meaning_is_unchanged(saved_replay):
    module, artifact, _, _, _, _ = saved_replay
    module.gaehwasan_saved_replay()
    artifact.write_bytes(artifact.read_bytes()+b'\n')
    before = artifact.read_bytes()
    with pytest.raises(HTTPException) as error:
        module.gaehwasan_saved_replay()
    assert error.value.status_code == 409
    assert artifact.read_bytes() == before


def test_incomplete_snapshot_is_not_replaced_with_current_setup(saved_replay):
    module, artifact, _, result, _, activate = saved_replay
    incomplete = deepcopy(result)
    incomplete['scenario'] = {}
    artifact.write_text(json.dumps(incomplete), encoding='utf-8')
    activate()
    with pytest.raises(HTTPException) as error:
        module.gaehwasan_saved_replay()
    assert error.value.status_code == 422
    assert error.value.detail['code'] == 'station_replay_incomplete'


def test_missing_saved_result_remains_missing_without_computation(saved_replay):
    module, artifact, _, _, _, _ = saved_replay
    artifact.unlink()
    with pytest.raises(HTTPException) as error:
        module.gaehwasan_saved_replay()
    assert error.value.status_code == 404


def test_status_and_compact_replay_avoid_409_and_cache_projected_gzip(saved_replay):
    module, artifact, activation, result, _, _ = saved_replay
    result_with_extra = deepcopy(result)
    result_with_extra['agents'][0]['known_map'] = {'unused': 'large map'}
    result_with_extra['agents'][0]['observations'] = [
        {'id': 'O1', 'kind': 'local_hazard', 'time_s': 1, 'perceived': {'smoke': 'light'}},
        {'id': 'O2', 'kind': 'space_seen', 'time_s': 2, 'new_cells': [[1, 2]]},
    ]
    result_with_extra['agents'][0]['people_observations'] = [
        {'time_s': 1, 'floor': 'B2', 'people': [{'id': 2}, {'id': 3}]},
    ]
    artifact.write_text(json.dumps(result_with_extra), encoding='utf-8')
    activation.write_text(json.dumps({
        'artifact_sha256': hashlib.sha256(artifact.read_bytes()).hexdigest(),
        'implementation_sha256': result_with_extra['implementation_sha256'],
    }), encoding='utf-8')
    with TestClient(module.app) as client:
        status = client.get('/api/gaehwasan/status')
        assert status.status_code == 200 and status.json() == {'mode': 'replay'}
        first = client.get('/api/gaehwasan/replay?compact=1', headers={'Accept-Encoding': 'gzip'})
        second = client.get('/api/gaehwasan/replay?compact=1', headers={'Accept-Encoding': 'gzip'})
        scene = client.get('/api/gaehwasan/scene', headers={'Accept-Encoding': 'gzip'})
        assert first.status_code == 200 and second.status_code == 200 and scene.status_code == 200
        payload = second.json()
        assert 'known_map' not in payload['agents'][0]
        assert len(payload['agents'][0]['observations']) == 1
        assert payload['agents'][0]['people_observations'][0]['people_count'] == 2
        assert payload['artifact_status']['mode'] == 'stored_replay'
        scene_payload = scene.json()
        assert scene_payload['artifact_status']['preview_only'] is True
        assert scene_payload['preview_summary'] == result['summary']
        assert scene_payload['agents'][0]['segments'] == []
        assert scene_payload['fire']['enabled'] is False


def test_compact_caches_skip_full_parse_until_files_change(saved_replay, monkeypatch):
    module, artifact, activation, _, _, _ = saved_replay
    with TestClient(module.app) as client:
        assert client.get('/api/gaehwasan/replay?compact=1', headers={'Accept-Encoding': 'gzip'}).status_code == 200
        module._JSON_FILES.clear()

        orig_read = module._read_json

        def forbid_large_parse(path):
            if path == artifact:
                pytest.fail('캐시 적중 시 전체 results.json 파싱을 생략해야 합니다')
            return json.loads(path.read_bytes())

        monkeypatch.setattr(module, '_read_json', forbid_large_parse)
        assert client.get('/api/gaehwasan/status').json() == {'mode': 'replay'}
        assert client.get('/api/gaehwasan/scene', headers={'Accept-Encoding': 'gzip'}).status_code == 200
        assert client.get('/api/gaehwasan/replay?compact=1', headers={'Accept-Encoding': 'gzip'}).status_code == 200

        monkeypatch.setattr(module, '_read_json', orig_read)
        module._JSON_FILES.clear()
        activation.write_text('{', encoding='utf-8')
        assert client.get('/api/gaehwasan/status').json() == {'mode': 'outdated'}
        assert client.get('/api/gaehwasan/replay?compact=1', headers={'Accept-Encoding': 'gzip'}).status_code == 409

        artifact.write_bytes(artifact.read_bytes() + b'\n')
        assert client.get('/api/gaehwasan/scene', headers={'Accept-Encoding': 'gzip'}).status_code == 409


def test_compress_segments_merges_collinear_motion_within_tolerance():
    from persona_evac.visualization.app import _compress_segments

    segments = [
        {'start': 0.0, 'end': 0.05, 'status': 'walking', 'stair_id': None,
         'from': {'floor': 'B2', 'x': 0.0, 'y': 0.0}, 'to': {'floor': 'B2', 'x': 0.05, 'y': 0.0}},
        {'start': 0.05, 'end': 0.1, 'status': 'walking', 'stair_id': None,
         'from': {'floor': 'B2', 'x': 0.05, 'y': 0.0}, 'to': {'floor': 'B2', 'x': 0.1, 'y': 0.0}},
        {'start': 0.1, 'end': 0.15, 'status': 'walking', 'stair_id': None,
         'from': {'floor': 'B2', 'x': 0.1, 'y': 0.0}, 'to': {'floor': 'B2', 'x': 0.15, 'y': 0.0}},
        {'start': 0.15, 'end': 1.0, 'status': 'on_stairs', 'stair_id': 'A_W',
         'from': {'floor': 'B2', 'x': 0.15, 'y': 0.0}, 'to': {'floor': 'B1', 'x': 0.15, 'y': 5.0},
         'stair_motion': [[0.15, 0.0], [0.5, 0.41176], [1.0, 1.0]]},
    ]
    merged = _compress_segments(segments)
    assert len(merged) == 2
    assert merged[0] == {
        'start': 0.0, 'end': 0.15, 'status': 'walking',
        'from': {'floor': 'B2', 'x': 0.0, 'y': 0.0},
        'to': {'floor': 'B2', 'x': 0.15, 'y': 0.0},
    }
    assert merged[1]['stair_id'] == 'A_W'
    assert merged[1]['stair_motion'][0] == [0.15, 0.0] and merged[1]['stair_motion'][-1] == [1.0, 1.0]


def test_concurrent_result_update_returns_retry_instead_of_mixed_snapshot(saved_replay, monkeypatch):
    module, artifact, activation, _, _, _ = saved_replay
    original = module._read_json

    def changing(path):
        value = original(path)
        if path == activation:
            artifact.write_bytes(artifact.read_bytes()+b'\n')
        return value

    monkeypatch.setattr(module, '_read_json', changing)
    with pytest.raises(HTTPException) as error:
        module.gaehwasan_saved_replay()
    assert error.value.status_code == 503
