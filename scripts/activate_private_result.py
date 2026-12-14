"""Activate an audited computation; never attach a new signature to old data."""
import argparse,hashlib,json,os
from datetime import datetime,timezone
from pathlib import Path
from uuid import uuid4
from persona_evac.agent_policy import ROOT
from persona_evac.station_artifacts import station_signature,policy_matches
from persona_evac.llm.ollama import atomic_json

parser=argparse.ArgumentParser();parser.add_argument('result',type=Path);args=parser.parse_args()
data=args.result.read_bytes();r=json.loads(data);digest=hashlib.sha256(data).hexdigest()
audit=json.loads(args.result.with_suffix('.audit.json').read_text(encoding='utf-8'))
assert audit['artifact_sha256']==digest and audit['checks_passed']
assert audit.get('passed') is True and not audit.get('checks_requiring_review'), '미해결 검증 항목이 있어 화면에 반영할 수 없습니다.'
assert audit.get('connector_approach_checks',{}).get('passed') is True, '시설 입구 장기 정체 검증이 필요합니다.'
assert audit.get('movement_recurrence_checks',{}).get('passed') is True, '개찰구 반복 양보·탐색 왕복 검증이 필요합니다.'
assert audit['movement_recurrence_checks'].get('long_unproductive_exploration')==[], '장시간 정보 획득 없는 탐색 왕복 검증이 필요합니다.'
signature=station_signature()
assert r['implementation_sha256']==signature and r['computation']['code_sha256']==signature
assert policy_matches(r)
output=Path(os.environ.get('PERSONA_EVAC_OUTPUT',ROOT/'output'))
source=output/'gaehwasan/persona_source.json';config=ROOT/'configs/scenarios/gaehwasan.json'
from persona_evac.persona.population_inputs import population_input_paths
source,config=population_input_paths(source,config,r['summary']['count'])
assert r['source']['artifact_sha256']==hashlib.sha256(source.read_bytes()).hexdigest()
assert r['input_config_sha256']==hashlib.sha256(config.read_bytes()).hexdigest()
people=json.loads(source.read_text(encoding='utf-8'))['variants']['C'][:r['summary']['count']]
assert [a['persona'] for a in people]==[a['persona'] for a in r['agents']]
target=output/'gaehwasan/results.json';archive=output/'gaehwasan/private_verification/previous_active'
if target.exists() and target.read_bytes()!=data:
    archive.mkdir(parents=True,exist_ok=True)
    (archive/(datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')+'_results.json')).write_bytes(target.read_bytes())
temp=target.with_suffix(f'.{uuid4().hex}.tmp');temp.write_bytes(data);temp.replace(target)
assert hashlib.sha256(target.read_bytes()).hexdigest()==digest
report={'activated':str(target),'artifact_sha256':digest,'implementation_sha256':signature,
        'policy_versions':r['agent_policy']['versions'],'summary':r['summary'],'inference_provenance':r['performance']}
atomic_json(output/'gaehwasan/private_verification/activation.json',report)
print(json.dumps(report,ensure_ascii=False))
