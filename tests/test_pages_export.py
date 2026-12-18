"""정적 배포가 계산 표본을 바꾸거나 내부 자료를 공개하지 않는지 검사한다."""
from copy import deepcopy
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import zipfile

import pytest

from scripts.build_pages import (ASSETS, FRONTEND_ASSETS, PUBLISHED_FILES, build, build_from_public_replay,
                                 build_from_runtime, project_replay, replay_manifest)
from scripts.check_pages_security import source_files, validate_public_files

REPO=Path(__file__).resolve().parents[1]


def recorded():
    return {'implementation_sha256':'recorded-code','scenario':{'floors':[]},
        'summary':{'count':1,'completed_count':0,'total_time_s':3.125},
        'fire':{'enabled':True,'frames':[{'time_s':.125,'k':[.012345678901]}]},
        'agents':[{'agent_id':1,'segments':[{'start':.1,'end':.25,'from':{'x':.1234567890123},
                       'native_motion':[[.125,3.1234567890123]]}],
                   'known_map':{'unused':'internal map'},'provenance':{'private':'local metadata'},
                   'people_observations':[{'time_s':1.25,'floor':'B1','people':[{'id':3},{'id':8}]}],
                   'observations':[{'id':'O1','kind':'local_hazard','time_s':.1,'perceived':{'smoke':'light'}},
                                   {'id':'O2','kind':'space_seen','time_s':.2,'new_cells':[[1,2]]}]}],
        'decisions':[{'agent_id':1,'time_s':.125,'priority':'risk','cache_key':'internal hash',
                      'observation':{'private':'local metadata'}}]}


def fixture(tmp_path):
    root=tmp_path/'project';root.mkdir()
    for name in (*ASSETS,'gaehwasan.html'):
        rel = ('frontend/' + name) if (name in FRONTEND_ASSETS or name == 'gaehwasan.html') else name
        path=root/rel;path.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(REPO/rel,path)
    source=root/'recorded.json';raw=json.dumps(recorded()).encode();source.write_bytes(raw)
    activation=root/'activation.json'
    activation.write_text(json.dumps({'activated':True,'artifact_sha256':hashlib.sha256(raw).hexdigest(),
                                      'implementation_sha256':'recorded-code'}))
    return root,source,activation


def test_projection_preserves_values_and_consumed_observations_without_internal_records():
    original=recorded();before=deepcopy(original);data=project_replay(original)
    assert data['summary']==original['summary'] and data['fire']==original['fire']
    assert data['agents'][0]['segments']==original['agents'][0]['segments']
    assert data['decisions'][0]['time_s']==original['decisions'][0]['time_s']
    assert data['agents'][0]['people_observations'][0]['people_count']==2
    assert data['agents'][0]['observations'][0]==original['agents'][0]['observations'][0]
    assert 'known_map' not in data['agents'][0] and 'provenance' not in data['agents'][0]
    assert 'cache_key' not in data['decisions'][0] and 'observation' not in data['decisions'][0]
    assert original==before


def test_export_is_read_only_and_subdirectory_safe_with_verified_compressed_data(tmp_path):
    root,source,activation=fixture(tmp_path);out=tmp_path/'site'
    info=build(root,out,source,activation)
    compressed=(out/'data/replay.json.gz').read_bytes();payload=gzip.decompress(compressed)
    assert hashlib.sha256(compressed).hexdigest()==info['compressed_sha256']
    assert hashlib.sha256(payload).hexdigest()==info['payload_sha256']
    assert json.loads(payload)['summary']==recorded()['summary']
    assert {p.relative_to(out).as_posix() for p in out.rglob('*') if p.is_file()}==PUBLISHED_FILES
    html=(out/'index.html').read_text(encoding='utf8')
    assert 'data-static-replay="true"' in html and 'Content-Security-Policy' in html
    assert 'src="/' not in html and 'href="/' not in html
    assert "from './vendor/three/" in (out/'gaehwasan3d.js').read_text(encoding='utf8')
    assert not (out/'t-junction').exists() and 'T자 복도' not in html
    assert '계산 결과 재생<br>' not in html and '설치 없이 재생' not in html


def test_unverified_result_and_unexpected_public_file_are_rejected(tmp_path):
    root,source,activation=fixture(tmp_path);out=tmp_path/'site'
    activation.write_text('{}')
    with pytest.raises(ValueError,match='활성화'):build(root,out,source,activation)
    assert not out.exists()
    out.mkdir();(out/'.env').write_text('must not publish')
    with pytest.raises(ValueError,match='허용하지 않은 파일'):build(root,out,source,activation)


def runtime_fixture(tmp_path):
    root,source,activation=fixture(tmp_path)
    bundle=root/'runtime';bundle.mkdir()
    entries=[]
    with zipfile.ZipFile(bundle/'simulation-data.zip','w') as archive:
        for name,path in (('output/gaehwasan/results.json',source),
                          ('output/gaehwasan/private_verification/activation.json',activation)):
            raw=path.read_bytes();archive.writestr(name,raw)
            entries.append({'path':name,'size':len(raw),'sha256':hashlib.sha256(raw).hexdigest()})
    raw=(bundle/'simulation-data.zip').read_bytes()
    manifest={'version':1,'archive':{'path':'simulation-data.zip','size':len(raw),
                                   'sha256':hashlib.sha256(raw).hexdigest()},'files':entries}
    (bundle/'manifest.json').write_text(json.dumps(manifest))
    return root,bundle,manifest


def test_runtime_build_needs_no_local_outputs_and_identifies_source_commit(tmp_path):
    root,bundle,_=runtime_fixture(tmp_path);out=tmp_path/'site'
    revision='a'*40
    info=build_from_runtime(root,out,revision)
    assert not (root/'output').exists()
    assert json.loads(gzip.decompress((out/'data/replay.json.gz').read_bytes()))['summary']==recorded()['summary']
    assert json.loads((out/'build-info.json').read_text())['source_revision']==revision
    assert info['summary']==recorded()['summary']
    validate_public_files(out)
    (out/'.env').write_text('must not publish')
    with pytest.raises(ValueError,match='허용 목록'):validate_public_files(out)


@pytest.mark.parametrize('corrupt_archive',[False,True])
def test_runtime_tampering_stops_build_before_publication(tmp_path,corrupt_archive):
    root,bundle,manifest=runtime_fixture(tmp_path);out=tmp_path/'site'
    if corrupt_archive:
        with (bundle/'simulation-data.zip').open('ab') as stream:stream.write(b'changed')
    else:
        manifest['files'][0]['sha256']='0'*64
        (bundle/'manifest.json').write_text(json.dumps(manifest))
    with pytest.raises(ValueError,match='크기|해시'):build_from_runtime(root,out)
    assert not out.exists()


def test_tracked_secret_file_is_rejected_even_before_scanner_runs(tmp_path,monkeypatch):
    class Files:
        stdout=b'100644 '+b'a'*40+b' 0\t.env\0'
    monkeypatch.setattr('scripts.check_pages_security.subprocess.run',lambda *a,**kw:Files())
    (tmp_path/'.env').write_text('local setting')
    with pytest.raises(ValueError,match='개인키'):list(source_files(tmp_path))


def test_pinned_run_survives_display_changes_and_blocks_other_results(tmp_path):
    root,source,activation=fixture(tmp_path);out=tmp_path/'site'
    (root/'configs').mkdir()
    spec={'run_id':'20261103T120134','artifact_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
          'summary':recorded()['summary']}
    (root/'configs/final_result.json').write_text(json.dumps(spec))
    build(root,out,source,activation)
    assert json.loads((out/'build-info.json').read_text())['source_run_id']=='20261103T120134'
    html=(out/'index.html').read_text(encoding='utf8')
    assert '200명' not in html and 'stair_fire' not in html
    assert '<select id="durationSeconds" required disabled><option value="600" selected>600초</option>' in html
    changed=recorded();changed['agents'][0]['segments'][0]['from']['x']=.5
    source.write_text(json.dumps(changed))
    activation.write_text(json.dumps({'activated':True,'artifact_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
                                      'implementation_sha256':'recorded-code'}))
    rejected=tmp_path/'rejected'
    with pytest.raises(ValueError,match='최종 보존 결과'):build(root,rejected,source,activation)
    assert not rejected.exists()


def test_current_public_replay_uses_saved_run_settings_and_checks_payload(tmp_path):
    root, _, _ = fixture(tmp_path)
    bundle = root / 'runtime/pages'
    bundle.mkdir(parents=True)
    out = tmp_path / 'site'
    data = recorded()
    payload = json.dumps(data).encode()
    compressed = gzip.compress(payload)
    manifest = replay_manifest(compressed, payload, data['summary'], 'a' * 64, data['implementation_sha256'])
    manifest.update(source_run_id='20261217T012308', fire_mode='fds', behavior_mode='gemma',
                    requested_duration_s=240)
    (bundle / 'replay.json.gz').write_bytes(compressed)
    path = bundle / 'manifest.json'
    path.write_text(json.dumps(manifest), encoding='utf-8')
    build_from_public_replay(root, out, 'b' * 40)
    assert (out / 'data/replay.json.gz').read_bytes() == compressed
    assert json.loads((out / 'build-info.json').read_text())['source_run_id'] == '20261217T012308'
    assert '<select id="durationSeconds" required disabled><option value="240" selected>240초</option>' in (
        out / 'index.html').read_text(encoding='utf-8')
    manifest['payload_sha256'] = '0' * 64
    path.write_text(json.dumps(manifest), encoding='utf-8')
    with pytest.raises(ValueError, match='해제 크기 또는 해시'):
        build_from_public_replay(root, tmp_path / 'rejected')
    assert not (tmp_path / 'rejected').exists()


def test_public_replay_supports_alternate_agent_count_and_checks_its_integrity(tmp_path):
    root, _, _ = fixture(tmp_path)
    bundle = root / 'runtime/pages'
    bundle.mkdir(parents=True)
    out = tmp_path / 'site'
    primary = recorded()
    primary['behavior'] = {'mode': 'gemma', 'model': 'gemma4:e4b-it-q8_0'}
    primary_payload = json.dumps(primary).encode()
    primary_gz = gzip.compress(primary_payload)
    manifest = replay_manifest(primary_gz, primary_payload, primary['summary'], 'a' * 64, primary['implementation_sha256'])
    manifest.update(source_run_id='20261217T012308', fire_mode='fds', behavior_mode='gemma',
                    behavior_model='gemma4:e4b-it-q8_0', requested_duration_s=240)

    alt = recorded()
    alt['summary'] = {'count': 2, 'completed_count': 2, 'total_time_s': 3.125}
    alt['agents'] = [alt['agents'][0], {**alt['agents'][0], 'agent_id': 2}]
    alt['behavior'] = {'mode': 'gemma', 'model': 'gemma4:e4b-it-q8_0'}
    alt_payload = json.dumps(alt).encode()
    alt_gz = gzip.compress(alt_payload)
    alt_manifest = replay_manifest(alt_gz, alt_payload, alt['summary'], 'c' * 64, alt['implementation_sha256'])
    alt_manifest.update(file='replay_2.json.gz', source_run_id='20261218T003412', fire_mode='fds',
                        behavior_mode='gemma', behavior_model='gemma4:e4b-it-q8_0', requested_duration_s=240)
    manifest['alternates'] = [alt_manifest]

    (bundle / 'replay.json.gz').write_bytes(primary_gz)
    (bundle / 'replay_2.json.gz').write_bytes(alt_gz)
    (bundle / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    build_from_public_replay(root, out, 'd' * 40)

    validate_public_files(out)
    assert (out / 'data/replay_2.json.gz').read_bytes() == alt_gz
    html = (out / 'index.html').read_text(encoding='utf-8')
    assert 'data-static-multi-replay="true"' in html
    assert '<h2 class="panel-title">시뮬레이션 설정</h2>' in html
    assert '<select id="agentCount"><option value="1" selected>1명</option><option value="2">2명</option></select>' in html
    assert '<option value="gemma" selected>gemma4:e4b-it-q8_0</option>' in html
    assert ':not([data-static-multi-replay]) #behaviorRun{display:none}' in (out / 'gaehwasan.css').read_text(encoding='utf-8')

    (out / 'data/replay_999.json.gz').write_bytes(alt_gz)
    with pytest.raises(ValueError, match='허용 목록'):
        validate_public_files(out)
    (out / 'data/replay_999.json.gz').unlink()

    (bundle / 'replay_2.json.gz').write_bytes(alt_gz + b'x')
    with pytest.raises(ValueError, match='크기 또는 해시'):
        build_from_public_replay(root, tmp_path / 'rejected-alt')
