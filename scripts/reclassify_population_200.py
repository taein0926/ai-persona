"""200명 기본 분류를 교체한다. 원문·여섯 성향·저장 결과는 유지하며 시간 진행은 금지한다."""
import argparse
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import shutil

from persona_evac.hashing import sha256_value
from persona_evac.llm.baseline_profile import POLICY, PROMPT
from persona_evac.llm.ollama import OllamaProvider, atomic_json
from persona_evac.persona.population_inputs import file_hash
from persona_evac.persona.station_population import prepare_population
from prepare_population_200 import validate_placement, write_once

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = ROOT/'output/gaehwasan/populations/200'


def distribution(source):
    return {key: dict(Counter(a['mapping'][key] for a in source['variants']['C']))
            for key in ('speed_tendency', 'response_tendency')}


def assert_originals(hashes):
    for name, digest in hashes.items():
        if file_hash(ROOT/name) != digest:
            raise ValueError(f'보존 파일의 해시가 다릅니다: {name}')


def discard_old_classifications(directory):
    """사용자가 교체·삭제를 요청한 200명 기본 분류 산출물에만 한정한다."""
    expected = (ROOT/'output/gaehwasan/populations/200').resolve()
    if directory.resolve() != expected:
        raise ValueError('200명 분류 디렉터리 밖에서는 삭제할 수 없습니다.')
    removed = []
    for name in ('additional_source.json', 'persona_source.audit.json', 'verification.json',
                 'api_verification.json', 'mapping_cache'):
        target = directory/name
        if target.is_symlink() or not target.resolve().is_relative_to(expected):
            raise ValueError('삭제 경로가 허용된 200명 분류 디렉터리를 벗어납니다.')
        if target.is_dir():
            # 중첩 심볼릭 링크로 보호 경로를 참조하는 경우에도 중단한다.
            if any(p.is_symlink() for p in target.rglob('*')):
                raise ValueError('분류 캐시에 심볼릭 링크가 있습니다.')
            shutil.rmtree(target); removed.append(name)
        elif target.exists():
            target.unlink(); removed.append(name)
    return removed


def verify(directory):
    report = json.loads((directory/'preparation.json').read_bytes())
    if report.get('mapping_policy') != POLICY:
        raise ValueError('현재 정책으로 준비된 분류가 아닙니다.')
    assert_originals(json.loads((directory/'original_hashes.json').read_bytes()))
    for name, digest in report['prepared_files'].items():
        if file_hash(directory/name) != digest:
            raise ValueError(f'준비 파일의 해시가 다릅니다: {name}')
    source = json.loads((directory/'persona_source.json').read_bytes())
    rows = [json.loads(line) for line in (directory/'nemotron_personas_200.jsonl').read_text(encoding='utf-8').splitlines()]
    assert [a['persona'] for a in source['variants']['C']] == rows
    assert len(rows) == len({p['uuid'] for p in rows}) == 200
    assert all(a['provenance']['mapping']['policy'] == POLICY for a in source['variants']['C'])
    placement = validate_placement(source, json.loads((directory/'scenario.json').read_bytes()))
    result = {'status':'verified_not_run','mapping_policy':POLICY,'count':200,
              'simulation_executed':False,'existing_files_unchanged':True,
              'distribution':distribution(source),'placement':placement}
    atomic_json(directory/'verification.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--verify-only', action='store_true')
    args = parser.parse_args()
    import jupedsim as jps
    def forbidden(*a, **kw):
        raise RuntimeError('재분류 중 실제 시뮬레이션 진행은 금지됩니다.')
    jps.Simulation.iterate = forbidden
    if args.verify_only:
        print(json.dumps(verify(DIRECTORY), ensure_ascii=False), flush=True)
        return
    directory = DIRECTORY
    source_path = directory/'persona_source.json'
    snapshot = directory/'nemotron_personas_200.jsonl'
    profile_relative = 'profile_preparations/full_persona/full_persona_traits_v3/profiles.json'
    profile_path = directory/profile_relative
    original_hashes = json.loads((directory/'original_hashes.json').read_bytes())
    assert_originals(original_hashes)
    work = directory/POLICY
    work.mkdir(parents=True, exist_ok=True)
    profile = json.loads(profile_path.read_bytes())
    old = json.loads(source_path.read_bytes())
    signature = {'policy':POLICY,'prompt':PROMPT,'snapshot_sha256':file_hash(snapshot),
                 'scenario_sha256':file_hash(directory/'scenario.json'),
                 'profile_values_hash':sha256_value(profile['profiles']),
                 'empirical_sha256':file_hash(ROOT/'data/processed/julich_features.csv'),
                 'code_hashes':{name:file_hash(ROOT/name) for name in (
                     'src/persona_evac/llm/baseline_profile.py', 'src/persona_evac/llm/ollama.py',
                     'src/persona_evac/persona/station_population.py', 'src/persona_evac/empirical/resolver.py')}}
    write_once(work/'signature.json', signature)
    # 등급별 집계만 기록하며 이전 200명 개별 분류의 별도 사본은 만들지 않는다.
    if not (work/'previous_counts.json').exists():
        atomic_json(work/'previous_counts.json', distribution(old))
    provider = OllamaProvider(cache_dir=work/'mapping_cache')
    write_once(work/'model.json', {'model':provider.model,'digest':provider.local.digest})
    prepared_path = work/'prepared_source.json'
    if not prepared_path.exists():
        prepare_population(snapshot, ROOT/'data/processed/julich_features.csv', prepared_path, provider)
    source = json.loads(prepared_path.read_bytes())
    assert [a['persona'] for a in source['variants']['C']] == [a['persona'] for a in old['variants']['C']]
    assert len(source['variants']['C']) == 200
    assert all(a['provenance']['mapping']['policy'] == POLICY for a in source['variants']['C'])
    # 요청한 두 축만 교체한다. 함께 출력된 친숙도는 채택하지 않는다.
    for agent, previous in zip(source['variants']['C'], old['variants']['C'], strict=True):
        agent['mapping']['familiarity'] = deepcopy(previous['mapping']['familiarity'])
        agent['provenance']['mapping']['artifact_hash'] = sha256_value(agent['mapping'])
        agent['provenance']['mapping']['familiarity_retained'] = True
    source['provenance']['reclassification'] = {
        'policy':POLICY,'reclassified_fields':['response_tendency','speed_tendency'],
        'familiarity_retained':True,'six_traits_retained':True,'simulation_executed':False}
    placement = validate_placement(source, json.loads((directory/'scenario.json').read_bytes()))
    updated_profile = deepcopy(profile)
    # 여섯 성향은 원문 기반의 독립 분류이므로 값은 유지하고 입력 파일 연결만 갱신한다.
    atomic_json(source_path, source)
    updated_profile['source_sha256'] = file_hash(source_path)
    atomic_json(profile_path, updated_profile)
    assert sha256_value(updated_profile['profiles']) == signature['profile_values_hash']
    assert_originals(original_hashes)
    prepared = ['persona_source.json','scenario.json','nemotron_personas_200.jsonl',
                'nemotron_personas_200.metadata.json',profile_relative]
    base = ROOT/'output/gaehwasan/persona_source.json'
    config = ROOT/'configs/scenarios/gaehwasan.json'
    report = {'status':'prepared_not_run','count':200,'mapping_policy':POLICY,
              'use_for_all_counts':True,'simulation_executed':False,
              'base_source_sha256':file_hash(base),'base_config_sha256':file_hash(config),
              'prepared_files':{name:file_hash(directory/name) for name in prepared},
              'raw_personas_unchanged':True,'spawn_points_unchanged':True,
              'existing_files_unchanged':True,'existing_profiles_unchanged':True,
              'fds_geometry_unchanged':True,'placement':placement,'profile_count':200,
              'distribution':distribution(source)}
    atomic_json(directory/'preparation.json', report)
    removed = discard_old_classifications(directory)
    atomic_json(work/'completion.json', {'status':'reclassified_not_run','mapping_policy':POLICY,
                'count':200,'simulation_executed':False,'previous_individual_classifications_retained':False,
                'removed_obsolete_files':removed,'existing_files_unchanged':True,
                'previous_counts':json.loads((work/'previous_counts.json').read_bytes()),
                'distribution':distribution(source),'six_traits_unchanged':True,'familiarity_unchanged':True})
    print(json.dumps(verify(directory), ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
