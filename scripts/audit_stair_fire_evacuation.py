"""계단 앞 화재 실행의 보존 입력·궤적을 독립 감사하고 실행 폴더에만 기록한다."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import traceback


def read(path):
    with Path(path).open('r', encoding='utf-8') as stream:
        return json.load(stream)


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def inspect(run, result=None):
    """저장 자료를 검사한다. 기존 result를 전달하면 대용량 결과를 다시 파싱하지 않는다."""
    from persona_evac.agent_policy import POLICY_HASH
    from persona_evac.hashing import canonical_json
    from persona_evac.integration.connector_stalls import audit_connector_approaches
    from persona_evac.integration.fds_environment import FireField, geometry_hash
    from persona_evac.integration.personal_space import familiarity_basis
    from persona_evac.integration.station import StationRequest, initialize_station
    from persona_evac.integration.station_connectors import compile_network
    from persona_evac.llm.private_decisions import project_private, validate_private
    from persona_evac.persona.experimental_profile import validate_profile
    from persona_evac.station_artifacts import policy_matches, station_signature
    from audit_private_result import audit_native_passages
    from audit_movement_recurrence import scan
    from audit_portal_boundaries import audit as audit_boundaries

    if result is None:
        result = read(run / 'results.json')
    manifest = read(run / 'manifest.json')
    count = manifest['settings']['agent_count']
    config = read(run / 'inputs/scenario.json')
    source = read(run / 'inputs/persona_source.json')
    fds = Path(manifest['fds_directory'])
    report = {'artifact_sha256': sha(run / 'results.json'), 'summary': result['summary'],
              'checks': {}, 'checks_requiring_review': [], 'new_simulation': False,
              'new_llm_calls': 0, 'saved_result_modified': False}

    def check(name, operation):
        try:
            detail = operation()
            detail = detail if isinstance(detail, dict) else {'passed': True}
            detail.setdefault('passed', True)
            report['checks'][name] = detail
            if not detail['passed']:
                report['checks_requiring_review'].append(name)
        except Exception as exc:
            report['checks'][name] = {'passed': False, 'error': str(exc),
                                    'traceback': traceback.format_exc()}
            report['checks_requiring_review'].append(name)

    def provenance():
        expected = {'persona_source.json': 'source_sha256', 'scenario.json': 'config_sha256',
                    'profiles.json': 'profiles_sha256', 'population_scenario.json': 'population_config_sha256',
                    'fds_scenario.json': 'fds_scenario_sha256'}
        for name, key in expected.items():
            require(sha(run / 'inputs' / name) == manifest[key], f'보존 입력 해시 불일치: {name}')
        for name, digest in manifest['input_files'].items():
            path = (run / 'workspace' / name).resolve()
            require(path.is_relative_to(run / 'workspace'), '스냅샷 경로가 실행 폴더 밖입니다.')
            require(sha(path) == digest, f'계산 소스 스냅샷 해시 불일치: {name}')
        signature = manifest['implementation_sha256']
        require(station_signature() == signature == result['implementation_sha256']
                == result['computation']['code_sha256'], '계산 당시 소스 서명이 다릅니다.')
        require(result['source']['artifact_sha256'] == manifest['source_sha256']
                and result['input_config_sha256'] == manifest['config_sha256'], '결과 입력 서명이 다릅니다.')
        completed = read(run / 'report.json')
        require(completed['result_sha256'] == report['artifact_sha256']
                and completed['summary'] == result['summary'], '완료 기록과 결과가 다릅니다.')
        return {'passed': True, 'snapshot_files_checked': len(manifest['input_files'])}

    def inputs_and_people():
        request = StationRequest.model_validate(manifest['settings'])
        require(request.agent_count in (100, 200) and request.duration_s == 500
                and request.fire_mode == 'fds' and request.behavior_mode == 'gemma', '요청 조건이 다릅니다.')
        population = read(run / 'inputs/population_scenario.json')
        original_fire = read(run / 'inputs/fds_scenario.json')
        require(config['spawn_points'] == population['spawn_points'] and len(config['spawn_points']) >= count,
                '계산 배치가 해당 인원 사전 준비 원본과 다릅니다.')
        require({k: v for k, v in config.items() if k != 'spawn_points'}
                == {k: v for k, v in original_fire.items() if k != 'spawn_points'},
                '배치 외의 FDS 원본 설정이 변경되었습니다.')
        require(geometry_hash({**population, 'fire': original_fire['fire']}) == geometry_hash(original_fire),
                '사전 준비 배치와 화재 시나리오의 공간이 다릅니다.')
        initial = initialize_station(source, config, request)['agents']
        agents = result['agents']
        require(len(agents) == len(initial) == result['summary']['count'] == count,
                f'결과 인원이 요청한 {count}명과 다릅니다.')
        require(len({a['persona']['uuid'] for a in agents}) == count, 'UUID가 중복되었습니다.')
        require(policy_matches(result), '계산 당시 개인 판단 정책과 결과가 다릅니다.')
        prepared = read(run / 'inputs/profiles.json')
        require(prepared['source_sha256'] == manifest['source_sha256'], '성향 준비 원본 해시가 다릅니다.')
        profiles = {row['agent_id']: row['profile'] for row in prepared['profiles']}
        for actual, original in zip(agents, initial):
            for key in ('agent_id', 'source_agent_id', 'persona', 'mapping', 'empirical',
                        'pre_movement_s', 'desired_speed_mps', 'spawn'):
                require(actual[key] == original[key], f"인물 #{actual['agent_id']} 입력 불일치: {key}")
            validate_profile(actual['experimental_profile'], actual['persona'], request.experiment_seed)
            require(actual['experimental_profile'] == profiles[actual['source_agent_id']], '준비 성향이 달라졌습니다.')
            require(canonical_json(actual['familiarity']) == canonical_json(
                familiarity_basis(actual['persona'], actual.get('mapping'))), '역사 친숙도 근거가 다릅니다.')
            require(all(v['current_state'] is None for v in actual['initial_knowledge'].values()),
                    '초기 지식에 현재 상황이 유출되었습니다.')
        return {'passed': True, 'unique_people': count, 'prepared_profiles_checked': count}

    def duration_and_closure():
        termination, summary = result['termination'], result['summary']
        require(termination['requested_duration_s'] == termination['available_duration_s'] == 500,
                '요청 시간 또는 자료 범위가 500초가 아닙니다.')
        finish = summary['total_time_s']
        require(0 < finish <= 500 and (summary['all_evacuated'] or abs(finish - 500) < 1e-6),
                '500초 전에 미완료 상태로 종료했거나 범위를 넘었습니다.')
        require(0 < result['replay_duration_s'] <= 500, '재생 시간이 FDS 범위를 벗어났습니다.')
        agents = result['agents']
        require(summary['completed_count'] == sum(a['evacuation_time_s'] is not None for a in agents),
                '대피 완료 집계가 다릅니다.')
        require(summary['incapacitated_count'] == sum(a['incapacitated_at_s'] is not None for a in agents),
                '대피 불능 집계가 다릅니다.')
        require(config['id'] == 'gaehwasan_stair_fire', '다른 시나리오입니다.')
        require(result['scenario']['fire'] == config['fire'], '계산 결과와 입력 화재 설정이 다릅니다.')
        for key in ('stages', 'stair_closures', 'time_end_s', 'evacuation_start_s'):
            require(result['fire']['metadata']['fire'][key] == config['fire'][key],
                    f'재생 화재 조건이 다릅니다: {key}')
        closures = config['fire']['stair_closures']
        require(any(c['stair_id'] == 'A_E' and c['start_s'] == 50
                    and c['scope'] == 'new_entries' for c in closures), '50초 계단 차단 설정이 없습니다.')
        forbidden = [p for p in result['passages'] if p['stair_id'] == 'A_E' and p['entry'] >= 50]
        require(not forbidden, f'차단 후 A_E 신규 진입 {len(forbidden)}건')
        require(all(0 <= p['entry'] <= finish and (p['exit'] is None or p['entry'] <= p['exit'] <= finish)
                    for p in result['passages']), '시설 통과 시각이 계산 범위를 벗어났습니다.')
        return {'passed': True, 'requested_duration_s': 500, 'actual_duration_s': finish,
                'replay_duration_s': result['replay_duration_s'], 'entries_after_closure': 0}

    def fire_samples():
        for name, digest in manifest['fds_files'].items():
            require(sha(fds / name) == digest, f'FDS 원본 해시 불일치: {name}')
        validation = read(run / 'inputs/fds_validation.json')
        require(validation['status'] == 'validated' and validation['time_end_s'] == 500,
                'FDS 완료 검증 기록이 없습니다.')
        require('FDS completed successfully' in (fds / 'gaehwasan.out').read_text(errors='replace'),
                'FDS 정상 종료 기록이 없습니다.')
        require(sha(run / 'inputs/gaehwasan.fds') == validation['deck_sha256'], '보존 FDS 입력 해시가 다릅니다.')
        require(sha(run / 'inputs/fds_scenario.json') == manifest['fds_files']['scenario.json'],
                '보존한 FDS 원본 시나리오 해시가 다릅니다.')
        original = read(run / 'inputs/fds_scenario.json')
        require(geometry_hash(config) == geometry_hash(original),
                '인원 배치를 결합하면서 공간 또는 화재 조건이 달라졌습니다.')
        field = FireField(config, fds / 'derived', fds / 'gaehwasan.fds')
        field.require_gases()
        require(field.offset == 0 and float(field.times[-1]) == 500, 'FDS 시간 범위가 다릅니다.')
        require(result['fire']['metadata']['fields_sha256'] == validation['fields_sha256']
                == field.meta['fields_sha256'], '결과에 다른 FDS 농도장이 연결되었습니다.')
        require(result['fire']['metadata']['fire'] == field.meta['fire'], '재생 화재 메타데이터가 다릅니다.')
        groups = defaultdict(list)
        for row in result['hazard_history']:
            if not row.get('stair_id'):
                groups[row['agent_id']].append(row)
        sampled = 0
        for rows in groups.values():
            for row in (rows[0], rows[len(rows) // 2], rows[-1]):
                expected = field.sample(row['floor'], (row['x'], row['y']), row['time_s'])
                require(all(row[k] == expected[k] for k in ('extinction_per_m', 'temperature_c')),
                        f"인물 #{row['agent_id']} FDS 표본 불일치")
                sampled += 1
        require(sampled > 0, '대조할 개인별 화재 관측이 없습니다.')
        return {'passed': True, 'people_sampled': len(groups), 'samples_checked': sampled,
                'gas_fields_validated': True,
                'scope': '원본 농도장 해시·가스 격자와 개인별 처음·중간·마지막 평면 연기·온도 표본. FED 적분 독립 재계산은 포함하지 않는다.'}

    def private_observations():
        agents = {a['agent_id']: a for a in result['agents']}
        forbidden = {'temperature_c', 'extinction_per_m', 'available_routes', 'planned_exit',
                     'expected_exit_time_s', 'queue_count', 'stair_capacity', 'destination', 'route_plan'}
        def no_leak(value):
            if isinstance(value, dict):
                require(not forbidden.intersection(value), '모델 입력에 비공개 전역 정보가 있습니다.')
                for item in value.values(): no_leak(item)
            elif isinstance(value, list):
                for item in value: no_leak(item)
        for a in agents.values():
            for key in ('observations', 'people_observations'):
                rows = a[key]
                require([r['time_s'] for r in rows] == sorted(r['time_s'] for r in rows)
                        and len({r['id'] for r in rows}) == len(rows), '개인 관측 순서 또는 식별자가 잘못되었습니다.')
        checked = 0
        for d in result['decisions']:
            a = agents[d['agent_id']]; o = d['observation']; now = d['time_s']
            require(o['agent_id'] == a['agent_id'] and o['profile'] == a['experimental_profile']
                    and a['pre_movement_s'] <= now <= result['summary']['total_time_s'], '개인 판단 대상·시각이 다릅니다.')
            require(d['policy_versions'] == result['agent_policy']['versions'] and d['policy_hash'] == POLICY_HASH,
                    '개인 판단 정책 버전이 다릅니다.')
            own = {row['id']: row for row in a['observations']}
            memories = {row['id']: row for row in a['personal_memory']}
            for row in o['observations']:
                require(row == own[row['id']] and row['time_s'] <= now, '다른 사람 또는 미래 관측을 참조했습니다.')
            for row in o['memory']:
                final = memories[row['id']]
                require(all(row[k] == final[k] for k in ('id', 'time_s', 'floor', 'action', 'stair_id', 'selection_source'))
                        and row['time_s'] + row['elapsed_s'] <= now + .11
                        and row['elapsed_s'] <= final['elapsed_s'] + .11, '본인 경험 시각 또는 내용이 다릅니다.')
            known = {row['id'] for row in o['private_knowledge']['known_landmarks']}
            for option in o['options']:
                require(set(option['observation_ids']) <= set(own), '본인에게 없는 관측을 경로에 사용했습니다.')
                require(option['kind'] == 'frontier' or option['id'] in known, '알지 못하는 시설을 선택지로 사용했습니다.')
                if not option['state_is_current']:
                    require(option['visible_people'] is None and option['hazard'] is None, '과거 지식을 현재 상황으로 사용했습니다.')
            require(set(d['used_memory_ids']) <= {row['id'] for row in o['memory']}
                    and set(d['used_observation_ids']) <= {row['id'] for row in o['observations']}, '없는 판단 근거를 참조했습니다.')
            projected = project_private(o); no_leak(projected)
            if d['source'] in {'ollama_live', 'ollama_cache'}:
                require(d['subject_agent_id'] == a['agent_id'] and d['subject_uuid'] == a['persona']['uuid']
                        and d['context_people_count'] == 1, '독립적인 개인별 추론이 아닙니다.')
                require(d['input_sha256'] == hashlib.sha256(canonical_json([projected]).encode()).hexdigest(),
                        '모델 요청 입력 해시가 다릅니다.')
                validated = validate_private({str(a['agent_id']): d.get('raw_model_choice', d['model_choice'])}, [o])[0]
                require(validated['strategy_costs'] == d['strategy_costs'] and validated['priority'] == d['priority'],
                        '저장 모델 선택의 전략 계산이 다릅니다.')
                if d.get('execution_source') != 'stair_physical_constraint':
                    require(validated['final_target'] == d['final_target'], '저장 모델 선택의 목표 계산이 다릅니다.')
                checked += 1
        return {'passed': True, 'decisions_checked': len(result['decisions']), 'model_choices_revalidated': checked,
                'scope': '개인별 관측·기억·시설 지식·모델 입력 및 선택. 지도 경로의 모든 간선 관측 시각은 별도 재검산하지 않는다.'}

    def inference_and_overlap():
        perf = result['performance']; attempts = result['behavior']['inference_attempts']
        fallback = [d for d in result['decisions'] if d['source'] == 'fallback']
        failed = sum(row['status'] == 'failed' for row in attempts)
        require(len(attempts) == perf['llm_call_count'] and failed == perf['llm_failed_attempt_count'],
                '추론 시도·실패 집계가 다릅니다.')
        require(sum(d['source'] == 'ollama_cache' for d in result['decisions']) == perf['cache_request_count'],
                '판단 캐시 집계가 다릅니다.')
        require(len(fallback) == result['behavior']['fallback_count'], '대체 판단 집계가 다릅니다.')
        require(perf['profile_inference_calls'] == 0, '사전 성향이 다시 추론되었습니다.')
        overlap = result['movement_diagnostics']['overlap_pair_steps']
        return {'passed': not fallback and not failed and overlap == 0, 'fallback_count': len(fallback),
                'fallback_errors': dict(Counter(d.get('error', '원인 미기록') for d in fallback)),
                'failed_inference_attempts': failed, 'body_overlap_pair_steps': overlap,
                'cache_request_count': perf['cache_request_count']}

    check('보존 입력·소스·결과 해시', provenance)
    check(f'{count}명 원본 입력·성향', inputs_and_people)
    check('500초 범위·계단 진입 차단', duration_and_closure)
    check('FDS 원본·개인 화재 표본', fire_samples)
    check('개인 관측·기억·판단', private_observations)
    check('추론 실패·층 보행 겹침', inference_and_overlap)
    check('연결 통로 몸 간격·점유', lambda: audit_native_passages(result, config))
    check('시설 입구 장기 정체', lambda: audit_connector_approaches(result, compile_network(config)))
    check('반복 양보·탐색 왕복', lambda: scan(result, compile_network(config))['recurrence_validation'])
    check('연결 통로·층 경계 몸 간격', lambda: audit_boundaries(result))
    report['passed'] = not report['checks_requiring_review']
    report['checks_passed'] = [name for name, value in report['checks'].items() if value['passed']]
    report['interpretation_limit'] = '실험 계산의 입력·기록 일관성 검사이며 실제 인간 행동이나 화재 안전성을 검증한 결과가 아니다.'
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_dir', type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    run = args.run_dir.resolve()
    require(run.parent == root / 'output/simulation_runs' and re.fullmatch(r'\d{8}T\d{6}', run.name),
            '이 프로젝트의 별도 실행 폴더를 지정해 주세요.')
    protected = {row['run_id'] for row in read(root / 'configs/result_retention.json')['protected_runs']}
    require(run.name not in protected, '영구 보존 실행에는 검증 파일을 쓰지 않습니다.')
    destination = run / 'stair_fire_audit.json'
    require(not destination.exists(), '검증 기록이 이미 있습니다. 덮어쓰지 않습니다.')
    workspace = run / 'workspace'
    os.chdir(workspace)
    sys.path[:0] = [str(workspace / 'src'), str(workspace / 'scripts')]
    sys.dont_write_bytecode = True
    try:
        report = inspect(run)
    except Exception as exc:
        report = {'passed': False, 'checks_requiring_review': ['감사 초기화 실패'],
                  'error': str(exc), 'traceback': traceback.format_exc()}
    with destination.open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    print(json.dumps({'passed': report['passed'], 'report': str(destination),
                      'checks_requiring_review': report['checks_requiring_review']}, ensure_ascii=False))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
