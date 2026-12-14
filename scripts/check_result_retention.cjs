// 파일을 수정하지 않고 사용자 지정 실행의 존재와 원본 해시를 확인한다.
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const root = path.resolve(__dirname, '..');
const policy = JSON.parse(fs.readFileSync(path.join(root, 'configs/result_retention.json'), 'utf8'));
if (!Array.isArray(policy.protected_runs)
    || !policy.protected_runs.some(run => run.run_id === '20261103T120134' && run.retention === 'permanent')
    || new Set(policy.protected_runs.map(run => run.run_id)).size !== policy.protected_runs.length
    || (policy.replacement_policy?.replaceable_run_id
        && !policy.protected_runs.some(run => run.run_id === policy.replacement_policy.replaceable_run_id))) {
  throw new Error('영구 보존 실행과 현재 교체 대상이 보존 정책에 올바르게 등록되어야 합니다.');
}
function sha(file) {
  const digest = crypto.createHash('sha256');
  const fd = fs.openSync(file, 'r');
  const buffer = Buffer.alloc(4 * 1024 * 1024);
  try {
    let size;
    while ((size = fs.readSync(fd, buffer, 0, buffer.length, null))) digest.update(buffer.subarray(0, size));
  } finally { fs.closeSync(fd); }
  return digest.digest('hex');
}
const runs = policy.protected_runs.map(run => {
  if (run.path !== `output/simulation_runs/${run.run_id}` || !/^\d{8}T\d{6}$/.test(run.run_id)
      || !/^[0-9a-f]{64}$/.test(run.result_sha256)) {
    throw new Error('보존 대상 경로가 올바르지 않습니다.');
  }
  const file = path.join(root, run.path, 'results.json');
  if (!fs.existsSync(file)) return {run_id: run.run_id, status: '원본 누락', verified: false};
  const actual = sha(file);
  return {run_id: run.run_id, status: actual === run.result_sha256 ? '원본 해시 일치' : '원본 해시 불일치',
    verified: actual === run.result_sha256, actual_sha256: actual};
});
const ok = runs.every(run => run.verified);
console.log(JSON.stringify({status: ok ? '현재 보호 결과 보존 확인' : '결과 관련 정리 금지', runs}, null, 2));
process.exitCode = ok ? 0 : 1;
