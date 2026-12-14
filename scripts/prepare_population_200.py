"""200명 원본·초기값·성향·배치만 준비한다. 대피 시간 진행은 금지한다."""
import argparse
from copy import deepcopy
import json
import math
from pathlib import Path
import random
from urllib.request import Request, urlopen

from persona_evac.hashing import canonical_json, sha256_value, stable_seed
from persona_evac.schemas import PersonaProfile
from persona_evac.persona.population_inputs import file_hash, extend_spawn_points
from persona_evac.persona.station_population import prepare_population
from persona_evac.persona.experimental_profile import ExperimentalProfiles
from persona_evac.llm.ollama import OllamaProvider, atomic_json

ROOT = Path(__file__).resolve().parents[1]


def get_json(url):
    with urlopen(Request(url, headers={'User-Agent': 'persona-evac-preparation/1'}), timeout=60) as response:
        return json.load(response)


def write_once(path, value):
    if path.exists():
        if json.loads(path.read_bytes()) != value:
            raise ValueError(f'기존 준비 파일 내용이 다릅니다: {path}')
    else:
        atomic_json(path, value)


def fetch_additional(directory, base):
    metadata = base['provenance']['snapshot']
    revision = metadata['revision']
    meta_url = 'https://huggingface.co/api/datasets/nvidia/Nemotron-Personas-Korea'
    snapshot = directory / 'additional_personas.jsonl'
    if snapshot.exists():
        stored = json.loads(snapshot.with_suffix('.metadata.json').read_bytes())
        rows = [PersonaProfile.model_validate(json.loads(line)).model_dump(mode='json')
                for line in snapshot.read_text(encoding='utf-8').splitlines()]
        if stored['revision'] != revision or stored['records_hash'] != sha256_value(rows) or len(rows) != 100:
            raise ValueError('추가 원본과 메타데이터가 일치하지 않습니다.')
        return snapshot
    if get_json(meta_url)['sha'] != revision:
        raise ValueError('공개 원본 버전이 변경됐습니다. 고정 버전 원본을 확보해야 합니다.')
    known = {a['persona']['uuid']: a['persona'] for a in base['variants']['C']}
    candidates, pages, offset = [], [], 0
    while offset < 200:
        url = metadata['rows_endpoint'] + f'&offset={offset}&length={min(100,200-offset)}'
        payload = get_json(url)
        write_once(directory / 'source_pages' / f'{offset:04d}.json', payload)
        rows = payload['rows']
        if not rows:
            raise ValueError('추가 원본 인물 100명을 확보하지 못했습니다.')
        if payload.get('truncated') or any(item.get('truncated_cells') for item in rows):
            raise ValueError('공개 원문이 잘렸습니다. 불완전한 원문은 사용하지 않습니다.')
        for item in rows:
            record = PersonaProfile.model_validate(item['row']).model_dump(mode='json')
            if record['uuid'] in known and record != known[record['uuid']]:
                raise ValueError('기존 인물 원문이 공개 자료와 다릅니다.')
            candidates.append(record)
        pages.append(url)
        offset += len(rows)
    if get_json(meta_url)['sha'] != revision:
        raise ValueError('자료를 받는 동안 원본 버전이 변경됐습니다.')
    if len({p['uuid'] for p in candidates}) != len(candidates) or not set(known) <= {p['uuid'] for p in candidates}:
        raise ValueError('원본 인물이 중복됐거나 기존 인물이 누락됐습니다.')
    extra = [p for p in candidates if p['uuid'] not in known]
    extra = random.Random(stable_seed(metadata['selection_seed'], revision, 'extend-200')).sample(extra, 100)
    snapshot.write_text('\n'.join(canonical_json(p) for p in extra)+'\n', encoding='utf-8')
    atomic_json(snapshot.with_suffix('.metadata.json'), {
        'dataset': metadata['dataset'], 'revision': revision, 'count': 100,
        'selection_seed': metadata['selection_seed'], 'records_hash': sha256_value(extra),
        'pages': pages, 'source_window': [0, offset], 'candidate_count': len(extra),
        'sampling': '기존 100명을 제외한 공개 원본 창의 인물 100명을 고정 시드로 추가',
        'revision_verified_before_and_after': True,
    })
    return snapshot


def validate_placement(source, config):
    import jupedsim as jps
    from shapely.geometry import Point
    from persona_evac.integration.station import initialize_station, StationRequest
    from persona_evac.integration.station_connectors import compile_network
    from persona_evac.integration.station_dynamics import make_simulation, parameters
    def forbidden(*args, **kwargs):
        raise RuntimeError('사전 준비 중 대피 시간 진행은 금지됩니다.')
    jps.Simulation.iterate = forbidden
    network = compile_network(config)
    sims = {a: make_simulation(g) for a, g in network['geometry'].items() if a in ('A', 'B')}
    routers = {a: jps.RoutingEngine(network['geometry'][a]) for a in sims}
    entries = {a: [] for a in sims}
    for stair in network['connectors'].values():
        area = network['nodes'][stair['from_node']]['area']
        if area in entries:
            entries[area].extend(tuple(lane['entry'][:2]) for lane in stair['native_lane_specs'])
    for point, agent in zip(config['spawn_points'], source['variants']['C'], strict=True):
        area = point['area']; pos = (point['x'], point['y'])
        if not network['geometry'][area].buffer(-.6).covers(Point(pos)):
            raise ValueError('시작 위치의 벽 이격 거리가 부족합니다.')
        reachable = []
        for goal in entries[area]:
            try:
                if routers[area].compute_waypoints(pos, goal):
                    reachable.append(goal)
            except RuntimeError:
                pass
        if not reachable:
            raise ValueError('시작 위치에서 계단에 도달할 수 없습니다.')
        sim = sims[area]
        stage = sim.add_waypoint_stage(reachable[0], .35)
        journey = sim.add_journey(jps.JourneyDescription([stage]))
        sim.add_agent(parameters(pos, journey, stage, agent['desired_speed_mps']))
    points = config['spawn_points']
    gap = min(math.dist((a['x'],a['y']), (b['x'],b['y'])) for i,a in enumerate(points)
              for b in points[i+1:] if a['area'] == b['area'])
    if gap < 1.2-1e-9:
        raise ValueError('시작 위치 사이의 최소 간격이 부족합니다.')
    checks = {}
    for count in (50, 100, 200):
        preview = initialize_station(source, config, StationRequest(agent_count=count), preview_only=True)
        assert len(preview['agents']) == count and all(not a['segments'] for a in preview['agents'])
        checks[str(count)] = {'unique_people': len({a['persona']['uuid'] for a in preview['agents']}),
                             'spawn_counts': {a:sum(p['area']==a for p in points[:count]) for a in sims}}
    assert all(sim.elapsed_time() == 0 for sim in sims.values())
    return {'cases': checks, 'minimum_center_gap_m': gap, 'all_routes_reachable': True,
            'agents_initialized': sum(sim.agent_count() for sim in sims.values()), 'iterate_calls': 0,
            'elapsed_simulation_time_s': 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--verify-only', action='store_true')
    args = parser.parse_args()
    import jupedsim as jps
    def forbidden(*a, **kw): raise RuntimeError('사전 준비 중 대피 시간 진행은 금지됩니다.')
    jps.Simulation.iterate = forbidden
    source_path = ROOT/'output/gaehwasan/persona_source.json'
    config_path = ROOT/'configs/scenarios/gaehwasan.json'
    directory = source_path.parent/'populations/200'
    directory.mkdir(parents=True, exist_ok=True)
    report_path = directory/'preparation.json'
    if report_path.exists() and json.loads(report_path.read_bytes()).get('use_for_all_counts'):
        if not args.verify_only:
            raise ValueError('200명 재분류가 완료되어 최초 확장을 반복할 수 없습니다. reclassify_population_200.py를 사용하세요.')
        from reclassify_population_200 import verify
        print(json.dumps(verify(directory), ensure_ascii=False), flush=True)
        return
    base = json.loads(source_path.read_bytes()); config = json.loads(config_path.read_bytes())
    if len(base['variants']['C']) != 100 or len(config['spawn_points']) != 100:
        raise ValueError('기존 100명 입력을 기준으로 준비해야 합니다.')
    protected = [source_path, config_path, ROOT/'output/gaehwasan/results.json',
        ROOT/'data/raw/nemotron_personas_100.jsonl', ROOT/'data/raw/nemotron_personas_100.metadata.json',
        ROOT/'output/fds/gaehwasan/derived/fields.npz', ROOT/'output/fds/gaehwasan/derived/metadata.json',
        ROOT/'configs/fds/gaehwasan.fds', ROOT/'output/latest/results.json']
    hashes = {str(p.relative_to(ROOT)): file_hash(p) for p in protected if p.exists()}
    write_once(directory/'original_hashes.json', hashes)
    if not args.verify_only:
        snapshot = fetch_additional(directory, base)
        extra_path = directory/'additional_source.json'
        provider = OllamaProvider(cache_dir=directory/'mapping_cache/ollama')
        identity = base['provenance']['mapping_settings']
        if provider.model != identity['model'] or provider.local.digest != identity['model_digest']:
            raise ValueError('기존 100명과 같은 로컬 모델로 사전 분류해야 합니다.')
        if not extra_path.exists():
            prepare_population(snapshot, ROOT/'data/processed/julich_features.csv', extra_path, provider)
        extra = json.loads(extra_path.read_bytes())
        combined = deepcopy(base)
        for i, agent in enumerate(extra['variants']['C'], 100):
            agent['agent_slot'], agent['agent_id'] = i, i+1
            combined['variants']['C'].append(agent)
        snapshot_200 = directory/'nemotron_personas_200.jsonl'
        rows_200 = [a['persona'] for a in combined['variants']['C']]
        text_200 = '\n'.join(canonical_json(p) for p in rows_200)+'\n'
        if snapshot_200.exists():
            if snapshot_200.read_text(encoding='utf-8') != text_200:
                raise ValueError('기존 200명 원본 내용이 다릅니다.')
        else:
            snapshot_200.write_text(text_200, encoding='utf-8')
        metadata_200 = {**base['provenance']['snapshot'], 'count':200,
            'candidate_count':200, 'source_window':[0,200], 'records_hash':sha256_value(rows_200),
            'pages':extra['provenance']['snapshot']['pages'],
            'sampling':'기존 100명 순서 보존 후 고정 시드로 선택한 중복 없는 원본 100명 추가'}
        write_once(snapshot_200.with_suffix('.metadata.json'), metadata_200)
        combined['provenance'].update(snapshot=metadata_200,
            snapshot_path=str(snapshot_200.relative_to(ROOT)), snapshot_sha256=file_hash(snapshot_200))
        combined['assignment_manifest_hash'] = sha256_value([a['persona']['uuid'] for a in combined['variants']['C']])
        combined['provenance']['population_extension'] = {
            'base_source_sha256': file_hash(source_path), 'preserved_prefix_count': 100,
            'additional_snapshot': str(snapshot.relative_to(ROOT)),
            'additional_snapshot_sha256': file_hash(snapshot), 'additional_provenance': extra['provenance'],
            'total_count': 200}
        write_once(directory/'persona_source.json', combined)
        write_once(directory/'scenario.json', extend_spawn_points(config))
    combined = json.loads((directory/'persona_source.json').read_bytes())
    extended_config = json.loads((directory/'scenario.json').read_bytes())
    assert combined['variants']['C'][:100] == base['variants']['C']
    assert len(combined['variants']['C']) == len({a['persona']['uuid'] for a in combined['variants']['C']}) == 200
    assert extended_config['spawn_points'][:100] == config['spawn_points']
    assert {k:v for k,v in extended_config.items() if k != 'spawn_points'} == {k:v for k,v in config.items() if k != 'spawn_points'}
    placement = validate_placement(combined, extended_config)
    print(json.dumps({'status':'배치 준비 완료','checks':placement}, ensure_ascii=False), flush=True)
    profiles = ExperimentalProfiles(source_path.parent/'private_profile_cache', method='full_persona')
    values = profiles.prepare(combined['variants']['C'], cache_only=args.verify_only)
    profile_path = directory/'profile_preparations/full_persona'/profiles.version/'profiles.json'
    profile_payload = {'classification_method':'full_persona','version':profiles.version,
        'source_sha256':file_hash(directory/'persona_source.json'),
        'profiles':[{'agent_id':aid,'profile':p} for aid,p in values.items()]}
    write_once(profile_path, profile_payload)
    baseline_profiles = json.loads((source_path.parent/'profile_preparations/full_persona'/profiles.version/'profiles.json').read_bytes())
    assert profile_payload['profiles'][:100] == baseline_profiles['profiles']
    for name, digest in hashes.items():
        if file_hash(ROOT/name) != digest: raise ValueError(f'기존 파일이 변경됐습니다: {name}')
    from persona_evac.integration.fds_environment import geometry_hash
    assert geometry_hash(config) == geometry_hash(extended_config)
    prepared = ['persona_source.json','scenario.json','nemotron_personas_200.jsonl',
                'nemotron_personas_200.metadata.json',str(profile_path.relative_to(directory))]
    report = {'status':'prepared_not_run','count':200,'simulation_executed':False,
        'base_source_sha256':file_hash(source_path),'base_config_sha256':file_hash(config_path),
        'prepared_files':{name:file_hash(directory/name) for name in prepared},
        'preserved_prefix_count':100,'existing_files_unchanged':True,'existing_profiles_unchanged':True,
        'fds_geometry_unchanged':True,'placement':placement,'profile_count':len(values),
        'profile_records':profiles.records}
    atomic_json(directory/('verification.json' if args.verify_only else 'preparation.json'),report)
    print(json.dumps({k:v for k,v in report.items() if k not in {'profile_records','prepared_files'}}, ensure_ascii=False),flush=True)


if __name__ == '__main__': main()
