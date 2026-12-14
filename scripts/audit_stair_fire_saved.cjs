// Docker·Python 없이 저장 파일의 구조·입력 일관성과 추론 품질을 구분해 검사한다.
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..');
const read = file => JSON.parse(fs.readFileSync(file, 'utf8'));
const same = (actual, expected, message) => assert.deepStrictEqual(actual, expected, message);
const requireValue = (condition, message) => { if (!condition) throw new Error(message); };

function sha(file) {
  const hash = crypto.createHash('sha256'), buffer = Buffer.alloc(4 * 1024 * 1024);
  const fd = fs.openSync(file, 'r');
  try {
    let size;
    while ((size = fs.readSync(fd, buffer, 0, buffer.length, null))) hash.update(buffer.subarray(0, size));
  } finally { fs.closeSync(fd); }
  return hash.digest('hex');
}

function inside(base, target) {
  const relative = path.relative(base, target);
  return relative === '' || (!relative.startsWith(`..${path.sep}`) && relative !== '..' && !path.isAbsolute(relative));
}

function localPath(value) {
  requireValue(typeof value === 'string', '기록된 경로가 문자열이 아닙니다.');
  const portable = value.replaceAll('\\', '/');
  const mapped = portable === '/app' ? root : portable.startsWith('/app/')
    ? path.resolve(root, portable.slice(5)) : path.resolve(root, value);
  requireValue(inside(root, mapped), `프로젝트 밖의 기록 경로입니다: ${value}`);
  requireValue(inside(fs.realpathSync(root), fs.realpathSync(mapped)), `프로젝트 밖을 가리키는 경로입니다: ${value}`);
  return mapped;
}

function finite(value, label) {
  requireValue(typeof value === 'number' && Number.isFinite(value), `유한한 숫자가 아닙니다: ${label}`);
}

function histogram(rows, key) {
  const counts = {};
  for (const row of rows) counts[row[key]] = (counts[row[key]] || 0) + 1;
  return counts;
}

function audit(run, retention) {
  const resultPath = path.join(run, 'results.json');
  const result = read(resultPath), manifest = read(path.join(run, 'manifest.json'));
  const complete = read(path.join(run, 'report.json'));
  const input = name => path.join(run, 'inputs', name);
  const source = read(input('persona_source.json')), config = read(input('scenario.json'));
  const population = read(input('population_scenario.json')), fdsConfig = read(input('fds_scenario.json'));
  const profiles = read(input('profiles.json'));
  const report = {created_at: new Date().toISOString(), artifact_sha256: sha(resultPath),
    summary: result.summary, structure_checks: {}, inference_quality: null,
    audit_scope: '저장된 파일의 해시·입력·집계·유한 좌표·시간·차단 기록 검사. 물리 계산과 모델 판단을 재실행하지 않는다.',
    not_checked: ['JuPedSim 궤적 간 몸 겹침·정체·반복 왕복 독립 판정',
      '개인 지도 모든 간선과 관측·기억 근거의 의미 재검산', 'FDS 농도장 표본 추출 및 FED 적분 재계산',
      'LLM 전략 비용·최종 목표의 Python 검증기 재실행'],
    new_simulation: false, new_llm_calls: 0, saved_result_modified: false};
  const check = (name, fn) => {
    try { report.structure_checks[name] = {passed: true, ...fn()}; }
    catch (error) { report.structure_checks[name] = {passed: false, error: error.message}; }
  };

  check('보존 입력·계산 소스·완료 기록', () => {
    for (const [name, key] of Object.entries({
      'persona_source.json': 'source_sha256', 'scenario.json': 'config_sha256',
      'population_scenario.json': 'population_config_sha256', 'fds_scenario.json': 'fds_scenario_sha256',
      'profiles.json': 'profiles_sha256'})) same(sha(input(name)), manifest[key], `입력 해시 불일치: ${name}`);
    same(sha(localPath(manifest.source_path)), manifest.source_sha256, '준비 인물 원본 파일 해시가 다릅니다.');
    same(sha(localPath(manifest.population_config_path)), manifest.population_config_sha256,
      '준비 배치 원본 파일 해시가 다릅니다.');
    const workspace = path.join(run, 'workspace');
    for (const [name, digest] of Object.entries(manifest.input_files)) {
      const file = path.resolve(workspace, name);
      requireValue(inside(workspace, file) && inside(fs.realpathSync(workspace), fs.realpathSync(file)),
        `스냅샷 밖의 경로입니다: ${name}`);
      same(sha(file), digest, `소스 스냅샷 해시 불일치: ${name}`);
    }
    same(report.artifact_sha256, complete.result_sha256, '완료 기록과 결과 해시가 다릅니다.');
    same(result.summary, complete.summary, '완료 기록과 요약이 다릅니다.');
    same(result.performance, complete.performance, '완료 기록과 추론 성능 집계가 다릅니다.');
    same(result.termination, complete.termination, '완료 기록과 종료 조건이 다릅니다.');
    same(result.implementation_sha256, manifest.implementation_sha256, '결과 소스 서명이 다릅니다.');
    same(result.computation.code_sha256, manifest.implementation_sha256, '계산 소스 서명이 다릅니다.');
    same(result.source.artifact_sha256, manifest.source_sha256, '결과 인물 입력 서명이 다릅니다.');
    same(result.input_config_sha256, manifest.config_sha256, '결과 설정 서명이 다릅니다.');
    return {snapshot_files_checked: Object.keys(manifest.input_files).length};
  });

  check('기존 결과·FDS 보존', () => {
    let existing = 0;
    for (const [file, digest] of Object.entries(manifest.preserved_files)) {
      same(sha(localPath(file)), digest, `기존 파일 해시 불일치: ${file}`); existing++;
    }
    const protectedRuns = retention.protected_runs.map(item => {
      const file = path.resolve(root, item.path, 'results.json');
      requireValue(inside(root, file), '보존 정책 경로가 프로젝트 밖입니다.');
      if (!fs.existsSync(file)) {
        const listed = Object.keys(manifest.preserved_files).some(name =>
          name.replaceAll('\\', '/').endsWith(`/${item.path}/results.json`));
        requireValue(!listed, `실행 시작 시 존재했던 보호 결과가 누락되었습니다: ${item.run_id}`);
        return {run_id: item.run_id, status: '원본 누락·실행 시작 시 보존 해시 목록에도 없음', verified: false};
      }
      same(sha(file), item.result_sha256, `영구 보존 원본 해시 불일치: ${item.run_id}`);
      return {run_id: item.run_id, status: '원본 해시 일치', verified: true};
    });
    return {existing_files_unchanged: existing, protected_runs: protectedRuns,
      notice: '누락된 보호 결과를 복구되었다고 판단하지 않는다. 기존 파일 보존 여부와 이번 결과의 유효성은 별개이다.'};
  });

  check('200명 원본·초기 배치·준비 성향', () => {
    same(manifest.settings.agent_count, 200, '요청 인원이 200명이 아닙니다.');
    const originals = [...source.variants.C].sort((a, b) => a.agent_slot - b.agent_slot).slice(0, 200);
    same(result.agents.length, 200); same(originals.length, 200);
    same(new Set(result.agents.map(a => a.persona.uuid)).size, 200, 'UUID 중복이 있습니다.');
    same(config.spawn_points, population.spawn_points, '준비된 시작 위치가 변경되었습니다.');
    const withoutSpawn = value => Object.fromEntries(Object.entries(value).filter(([key]) => key !== 'spawn_points'));
    same(withoutSpawn(config), withoutSpawn(fdsConfig), '시작 위치 외 FDS 시나리오가 변경되었습니다.');
    same(profiles.source_sha256, manifest.source_sha256, '성향 준비 입력 해시가 다릅니다.');
    const byProfile = new Map(profiles.profiles.map(row => [row.agent_id, row.profile]));
    result.agents.forEach((agent, i) => {
      const original = originals[i];
      same(agent.agent_id, i + 1); same(agent.source_agent_id, original.agent_id);
      for (const key of ['persona', 'mapping', 'empirical', 'pre_movement_s', 'desired_speed_mps'])
        same(agent[key], original[key], `#${agent.agent_id} 원본 입력 불일치: ${key}`);
      same(agent.spawn, config.spawn_points[i], `#${agent.agent_id} 시작 위치 불일치`);
      same(agent.experimental_profile, byProfile.get(agent.source_agent_id), `#${agent.agent_id} 준비 성향 불일치`);
    });
    return {unique_people: 200, original_people_checked: 200, prepared_profiles_checked: 200};
  });

  check('500초 범위·결과 집계·계단 진입 차단', () => {
    same(manifest.settings.duration_s, 500); same(manifest.settings.fire_mode, 'fds');
    same(manifest.settings.behavior_mode, 'gemma');
    same(result.termination.requested_duration_s, 500); same(result.termination.available_duration_s, 500);
    same(result.summary.total_time_s, 500, '실제 계산 시간이 500초가 아닙니다.');
    same(result.replay_duration_s, 500, '실제 재생 범위가 500초가 아닙니다.');
    same(result.summary.count, 200);
    const completed = result.agents.filter(a => a.evacuation_time_s !== null).length;
    const incapacitated = result.agents.filter(a => a.incapacitated_at_s !== null).length;
    same(result.summary.completed_count, completed); same(result.summary.incapacitated_count, incapacitated);
    same(result.summary.all_evacuated, completed === 200);
    for (const [exit, count] of Object.entries(result.summary.exit_split))
      same(count, result.agents.filter(a => a.exit_id === exit).length, `출구별 집계 불일치: ${exit}`);
    same(Object.values(result.summary.exit_split).reduce((sum, n) => sum + n, 0), completed);
    same(config.id, 'gaehwasan_stair_fire'); same(result.scenario.fire, config.fire);
    same(result.fire.metadata.fire.stages, config.fire.stages);
    same(result.fire.metadata.fire.stair_closures, config.fire.stair_closures);
    requireValue(config.fire.stair_closures.some(c => c.stair_id === 'A_E' && c.start_s === 50
      && c.scope === 'new_entries'), '50초 계단 진입 차단 설정이 없습니다.');
    const forbidden = result.passages.filter(p => p.stair_id === 'A_E' && p.entry >= 50);
    same(forbidden.length, 0, '50초 이후 A_E 신규 진입 기록이 있습니다.');
    return {requested_duration_s: 500, actual_duration_s: 500, completed_count: completed,
      incapacitated_count: incapacitated, entries_after_closure: 0};
  });

  check('FDS 원본 파일·재생 연결', () => {
    const directory = localPath(manifest.fds_directory);
    for (const [name, digest] of Object.entries(manifest.fds_files)) {
      const file = path.resolve(directory, name);
      requireValue(inside(directory, file), `FDS 폴더 밖 경로: ${name}`);
      same(sha(localPath(file)), digest, `FDS 원본 해시 불일치: ${name}`);
    }
    const metadata = read(path.join(directory, 'derived/metadata.json'));
    const validation = read(input('fds_validation.json'));
    same(validation.status, 'validated'); same(validation.time_end_s, 500);
    same(sha(input('fds_scenario.json')), manifest.fds_files['scenario.json']);
    same(sha(input('gaehwasan.fds')), manifest.fds_files['gaehwasan.fds']);
    same(sha(input('fds_validation.json')), manifest.fds_files['validation.json']);
    same(validation.deck_sha256, metadata.deck_sha256);
    same(validation.fields_sha256, manifest.fds_files['derived/fields.npz']);
    same(result.fire.metadata, metadata, '결과에 연결된 FDS 메타데이터가 다릅니다.');
    requireValue(fs.readFileSync(path.join(directory, 'gaehwasan.out'), 'utf8').includes('FDS completed successfully'),
      'FDS 정상 종료 기록이 없습니다.');
    same(metadata.fire.evacuation_start_s, 0); same(metadata.time_end_s, 500);
    return {files_checked: Object.keys(manifest.fds_files).length,
      scope: '원본 파일 바이트·검증 기록과 결과 연결 검사. NPZ 내용의 물리량과 FED를 재계산하지 않는다.'};
  });

  check('모든 숫자·좌표·기록 시각', () => {
    let numbers = 0, segments = 0, samples = 0;
    const visit = (value, label) => {
      if (typeof value === 'number') { finite(value, label); numbers++; }
      else if (value && typeof value === 'object')
        for (const [key, item] of Object.entries(value)) visit(item, `${label}.${key}`);
    };
    visit(result, 'result');
    const time = (value, label) => { finite(value, label); requireValue(value >= 0 && value <= 500 + 1e-6, `시간 범위 초과: ${label}`); };
    const point = (value, label) => { finite(value.x, `${label}.x`); finite(value.y, `${label}.y`);
      if ('z' in value) finite(value.z, `${label}.z`); };
    for (const a of result.agents) {
      point(a.spawn, `#${a.agent_id} 시작 위치`);
      for (const key of ['evacuation_time_s', 'incapacitated_at_s']) if (a[key] !== null) time(a[key], `#${a.agent_id}.${key}`);
      let previous = -1;
      for (const s of a.segments) {
        time(s.start, '구간 시작'); time(s.end, '구간 종료');
        requireValue(s.start >= previous - 1e-6 && s.end >= s.start, '구간 기록 순서가 다릅니다.');
        point(s.from, '구간 출발'); point(s.to, '구간 도착'); previous = s.start; segments++;
      }
      for (const key of ['observations', 'people_observations', 'personal_memory'])
        for (const row of a[key] || []) time(row.time_s, `개인 ${key}`);
    }
    for (const p of result.passages) {
      time(p.arrival, '통로 도착'); time(p.entry, '통로 진입');
      requireValue(p.arrival <= p.entry, '통로 도착보다 진입이 빠릅니다.');
      if (p.exit !== null) { time(p.exit, '통로 이탈'); requireValue(p.exit >= p.entry, '통로 이탈이 진입보다 빠릅니다.'); }
      for (const [key, width] of [['motion', 2], ['native_motion', 4], ['native_engine_motion', 3]]) {
        let previous = -1;
        for (const row of p[key] || []) {
          same(row.length, width, `통로 좌표 차원 불일치: ${key}`);
          row.forEach((v, i) => finite(v, `${key}[${i}]`)); time(row[0], key);
          requireValue(row[0] >= previous && row[0] >= p.entry - 1e-6 && row[0] <= (p.exit ?? 500) + 1e-6,
            '통로 좌표 시각이 구간과 다릅니다.'); previous = row[0]; samples++;
        }
      }
    }
    for (const rows of [result.hazard_history, result.decisions, result.navigation_updates])
      for (const row of rows || []) { time(row.time_s, '관측·판단·이동 기록'); if ('x' in row || 'y' in row) point(row, '관측 좌표'); }
    for (const cell of result.fire.cells) point(cell, '연기 표시 셀');
    for (const voxel of result.fire.volume?.voxels || []) point(voxel, '입체 연기 셀');
    for (const frame of result.fire.frames) {
      same(frame.k.length, result.fire.cells.length, '연기 표시 셀 수가 프레임과 다릅니다.');
      same(frame.temperature_c.length, result.fire.cells.length, '온도 표시 셀 수가 프레임과 다릅니다.');
    }
    for (const frame of result.fire.volume?.frames || [])
      same(frame.k.length, result.fire.volume.voxels.length, '입체 연기 셀 수가 프레임과 다릅니다.');
    for (const frames of [result.fire.frames, result.fire.volume?.frames || []]) {
      let previous = -1;
      for (const frame of frames) { time(frame.time_s, '화재 프레임'); requireValue(frame.time_s >= previous, '화재 프레임 순서가 다릅니다.'); previous = frame.time_s; }
      if (frames.length) same(frames.at(-1).time_s, 500, '화재 프레임이 500초까지 없습니다.');
    }
    return {finite_numbers_checked: numbers, movement_segments_checked: segments, passage_samples_checked: samples};
  });

  check('추론 실패·대체 판단 집계 일치', () => {
    const decisions = result.decisions, attempts = result.behavior.inference_attempts;
    const fallback = decisions.filter(d => d.source === 'fallback'), failed = attempts.filter(a => a.status === 'failed');
    const cached = decisions.filter(d => d.source === 'ollama_cache').length;
    report.inference_quality = {review_required: fallback.length > 0 || failed.length > 0,
      status: fallback.length || failed.length ? '추론 fallback 검토 필요' : '저장 기록에 추론 실패·fallback 없음',
      fallback_count: fallback.length, failed_attempt_count: failed.length,
      cache_request_count: cached, decision_sources: histogram(decisions, 'source'),
      fallback_events: fallback.map(d => ({agent_id: d.agent_id, time_s: d.time_s, error: d.error || '원인 미기록'})),
      note: '대체 판단이 포함된 결과는 전원·전시점 LLM 판단 성공 결과로 해석하지 않는다.'};
    same(result.behavior.fallback_count, fallback.length); same(complete.fallback_count, fallback.length);
    same(result.performance.llm_failed_attempt_count, failed.length);
    same(result.performance.llm_call_count, attempts.length);
    same(result.performance.cache_request_count, cached);
    same(result.performance.profile_inference_calls, 0);
    same(complete.decision_sources, histogram(decisions, 'source'));
    return {fallback_count: fallback.length, failed_attempt_count: failed.length, counts_match: true};
  });

  check('감사 중 결과 파일 보존', () => {
    same(sha(resultPath), report.artifact_sha256, '감사 도중 결과 파일이 변경되었습니다.');
    return {result_file_unchanged: true};
  });

  report.structure_passed = Object.values(report.structure_checks).every(row => row.passed);
  report.structure_status = report.structure_passed ? '구조·입력 검증 통과' : '구조·입력 검증 실패';
  report.checks_requiring_review = Object.entries(report.structure_checks).filter(([, row]) => !row.passed).map(([name]) => name);
  if (report.inference_quality?.review_required) report.checks_requiring_review.push('추론 fallback 검토 필요');
  report.passed = report.structure_passed && report.inference_quality?.review_required === false;
  return report;
}

function main() {
  requireValue(process.argv.length === 3, '사용법: node scripts/audit_stair_fire_saved.cjs <실행 폴더>');
  const run = path.resolve(process.argv[2]);
  requireValue(path.dirname(run) === path.join(root, 'output/simulation_runs') && /^\d{8}T\d{6}$/.test(path.basename(run)),
    '이 프로젝트의 별도 시뮬레이션 실행 폴더를 지정해 주세요.');
  requireValue(inside(fs.realpathSync(root), fs.realpathSync(run)), '실행 폴더가 프로젝트 밖을 가리킵니다.');
  const retention = read(path.join(root, 'configs/result_retention.json'));
  requireValue(!retention.protected_runs.some(row => row.run_id === path.basename(run)), '영구 보존 실행에 감사 파일을 쓰지 않습니다.');
  const destination = path.join(run, 'stair_fire_saved_audit.json');
  requireValue(!fs.existsSync(destination), '감사 기록이 이미 있습니다. 덮어쓰지 않습니다.');
  let report;
  try { report = audit(run, retention); }
  catch (error) { report = {passed: false, structure_passed: false, structure_status: '구조·입력 검증 초기화 실패',
    checks_requiring_review: ['감사 초기화 실패'], error: error.message, inference_quality: null}; }
  fs.writeFileSync(destination, `${JSON.stringify(report, null, 2)}\n`, {encoding: 'utf8', flag: 'wx'});
  console.log(JSON.stringify({report: destination, structure_passed: report.structure_passed,
    structure_status: report.structure_status, inference_quality: report.inference_quality?.status,
    fallback_count: report.inference_quality?.fallback_count, checks_requiring_review: report.checks_requiring_review}));
  process.exitCode = !report.structure_passed ? 1 : report.inference_quality?.review_required ? 2 : 0;
}

if (require.main === module) {
  try { main(); } catch (error) { console.error(error.message); process.exitCode = 1; }
}
