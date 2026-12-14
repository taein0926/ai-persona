"""기존 결과를 변경하지 않고 모든 계단·출구·개찰구의 장기 정체를 검사한다."""
import argparse
import hashlib
import json
from pathlib import Path

from persona_evac.integration.connector_stalls import audit_connector_approaches
from persona_evac.integration.station_connectors import compile_network


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('result', type=Path)
    parser.add_argument('--config', type=Path, default=Path('configs/scenarios/gaehwasan.json'))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    raw = args.result.read_bytes()
    report = audit_connector_approaches(json.loads(raw), compile_network(json.loads(args.config.read_bytes())))
    report.update(result_sha256=hashlib.sha256(raw).hexdigest(), new_llm_calls=0, saved_result_modified=False)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('x', encoding='utf-8') as target:
        json.dump(report, target, ensure_ascii=False, indent=2)
    print(json.dumps({'passed': report['passed'], 'people_checked': report['people_checked'],
                      'unresolved_agents': sorted({row['agent_id'] for row in report['unresolved_stalls']}),
                      'long_stall_count': len(report['long_stalls'])}, ensure_ascii=False))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
