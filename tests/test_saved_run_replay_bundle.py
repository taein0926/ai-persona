"""실제 실행 자료 없이 로컬 압축 재생의 검증과 기존 이력 경로를 검사한다."""
from copy import deepcopy
import gzip
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from scripts import build_saved_run_replay as builder
from persona_evac.visualization import app as module


class SavedRunReplayBundleTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='saved-run-replay-test-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / 'configs').mkdir()
        (self.root / 'configs/result_retention.json').write_text('{"protected_runs":[]}', encoding='utf-8')
        self.run = self.root / 'output/simulation_runs/20261107T010101'
        self.run.mkdir(parents=True)
        self.result = {
            'implementation_sha256': 'recorded-code', 'input_config_sha256': 'recorded-config',
            'scenario': {'station_slug': 'gaehwasan_stair_fire', 'floors': [{'id': 'B2'}]},
            'summary': {'count': 1, 'all_evacuated': False, 'completed_count': 0, 'total_time_s': 500},
            'termination': {'requested_duration_s': 500, 'available_duration_s': 500, 'reason': 'time_limit'},
            'fire': {'enabled': True, 'frames': [{'time_s': 500, 'k': [0.123456789012345]}]},
            'source': {'artifact_sha256': 'persona-input'}, 'computation': {'code_sha256': 'recorded-code'},
            'agents': [{'agent_id': 1, 'classification_pending': False, 'noncompletion_cause': 'time_limit',
                        'segments': [{'start': 0.125, 'end': 500, 'from': {'x': 1.234567890123}}],
                        'observations': [], 'people_observations': []}],
            'decisions': [{'agent_id': 1, 'time_s': 42.125, 'priority': 'risk', 'source': 'fallback',
                           'error': '검증용', 'execution_source': 'fallback', 'final_target': 'A_W'}]}
        self.artifact = self.run / 'results.json'
        self.original_bytes = json.dumps(self.result, ensure_ascii=False).encode('utf-8')
        self.artifact.write_bytes(self.original_bytes)
        self.report = {'status': '계산 완료·미적용', 'finished_at': '2026-11-07T01:01:01Z',
                       'summary': self.result['summary'], 'termination': self.result['termination'],
                       'result_sha256': hashlib.sha256(self.original_bytes).hexdigest()}
        self.write_report()
        self.addCleanup(module._JSON_FILES.clear)
        for name, value in (('OUTPUT', self.root / 'output'), ('_station_signature', lambda: 'current-code'),
                            ('_result_config_matches', lambda _: False), ('policy_matches', lambda _: False)):
            mock = patch.object(module, name, value)
            mock.start()
            self.addCleanup(mock.stop)
        self.client = TestClient(module.app)
        self.addCleanup(self.client.close)

    def write_report(self):
        (self.run / 'report.json').write_text(json.dumps(self.report, ensure_ascii=False), encoding='utf-8')

    def build(self):
        return builder.build(self.root, self.run, result=self.result)

    def request(self):
        return self.client.get('/api/gaehwasan/history/' + self.run.name)

    def test_in_memory_build_and_gzip_response_preserve_values_without_full_parse(self):
        before = deepcopy(self.result)
        original_load = builder.json.load

        def no_full_parse(stream, *args, **kwargs):
            if Path(stream.name) == self.artifact:
                self.fail('전체 결과 JSON을 다시 해석했습니다.')
            return original_load(stream, *args, **kwargs)

        with patch.object(builder.json, 'load', no_full_parse):
            manifest = self.build()
            with patch.object(module, '_read_json', side_effect=AssertionError('기존 전체 JSON 경로 호출')):
                response = self.request()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['content-encoding'], 'gzip')
        compressed = (self.run / 'local_replay/replay.json.gz').read_bytes()
        raw = gzip.decompress(compressed)
        self.assertEqual(response.content, raw)
        expected = builder.project_local_replay(self.result, self.run.name, self.report['result_sha256'])
        self.assertEqual(response.json(), expected)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), manifest['payload_sha256'])
        self.assertEqual(response.json()['decisions'][0]['source'], 'fallback')
        self.assertEqual(response.json()['agents'][0]['segments'], before['agents'][0]['segments'])
        self.assertEqual(self.result, before)
        self.assertEqual(self.artifact.read_bytes(), self.original_bytes)

    def test_missing_bundle_keeps_original_history_route(self):
        response = self.request()
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual({k: v for k, v in payload.items() if k != 'artifact_status'}, self.result)
        self.assertEqual(payload['artifact_status']['artifact_sha256'], self.report['result_sha256'])

    def test_invalid_bundle_never_falls_back_to_full_json(self):
        self.build()
        manifest_path = self.run / 'local_replay/manifest.json'
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        manifest['payload_sha256'] = '0' * 64
        manifest_path.write_text(json.dumps(manifest), encoding='utf-8')
        with patch.object(module, '_read_json', side_effect=AssertionError('전체 JSON 경로로 복귀')):
            self.assertEqual(self.request().status_code, 409)

    def test_changed_full_result_is_rejected_without_changing_it(self):
        self.build()
        self.artifact.write_bytes(self.original_bytes + b'\n')
        changed = self.artifact.read_bytes()
        self.assertEqual(self.request().status_code, 409)
        self.assertEqual(self.artifact.read_bytes(), changed)

    def test_incomplete_bundle_is_rejected(self):
        (self.run / 'local_replay').mkdir()
        self.assertEqual(self.request().status_code, 409)

    def test_payload_limit_is_enforced_for_manifest_and_decompression(self):
        manifest = self.build()
        with self.assertRaises(ValueError):
            builder.validate_bundle(self.run, max_payload_bytes=manifest['payload_bytes'] - 1)
        manifest_path = self.run / 'local_replay/manifest.json'
        manifest['payload_bytes'] = 16
        manifest_path.write_text(json.dumps(manifest), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '상한'):
            builder.validate_bundle(self.run, max_payload_bytes=16)

    def test_builder_rejects_report_hash_mismatch_and_keeps_original(self):
        self.report['result_sha256'] = '0' * 64
        self.write_report()
        with self.assertRaisesRegex(ValueError, '해시'):
            self.build()
        self.assertEqual(self.artifact.read_bytes(), self.original_bytes)
        self.assertFalse((self.run / 'local_replay').exists())

    def test_builder_rejects_existing_bundle_and_protected_run(self):
        self.build()
        with self.assertRaisesRegex(ValueError, '덮어쓰지'):
            self.build()
        protected = self.root / 'output/simulation_runs/20261103T120134'
        protected.mkdir()
        with self.assertRaisesRegex(ValueError, '영구 보존'):
            builder.build(self.root, protected, result=self.result)
        self.assertEqual(list(protected.iterdir()), [])

    @unittest.skipUnless(importlib.util.find_spec('ijson'), '스트리밍 검증에는 ijson이 필요합니다.')
    def test_stream_projection_matches_std_json_and_in_memory_projection(self):
        original = deepcopy(self.result)
        original.update(schema_version='station-1', backend='기록 엔진', backend_notice='저장 결과',
                        scenario_hash='scenario-hash', replay_duration_s=500,
                        agent_policy={'large_integer': 2**90, 'nested': [None, True, -0.0, 1.0000000000000002, 1e-300, 1e300]},
                        movement_diagnostics={'events': [{'time_s': 1e-8, 'xy': [0.123456789012345, -0.0]}]},
                        navigation_updates=[{'agent_id': 1, 'time_s': 9.125, 'target': 'A_W'}],
                        noncompletion=[{'agent_id': 1, 'cause': 'time_limit'}],
                        performance={'wall_s': 9.123456789012345},
                        behavior={'mode': 'qwen', 'model': '기록 모델', 'provider': 'ollama',
                                  'fallback_count': 1, 'inference_attempts': [{'discarded': [1, 2, 3]}]},
                        hazard_history=[{'agent_id': 1, 'time_s': 7.125, 'floor': 'B2',
                                         'extinction_per_m': 0.987654321012345, 'unused': '제외'}])
        original['agents'][0].update(
            personal_knowledge={'local_ids': ['A_W'], 'unused': '제외'},
            initial_knowledge={'A_W': {'to_floor': 'B1', 'unused': '제외'}},
            observations=[{'id': 'O1', 'time_s': 1.125, 'kind': 'local_hazard', 'floor': 'B2',
                           'perceived': {'smoke': 'light', 'heat': 'normal'}, 'unused': '제외'},
                          {'id': 'O2', 'time_s': 2.25, 'kind': 'space_seen', 'new_cells': [[1, 2]]},
                          {'id': 'O3', 'time_s': 3.5, 'kind': 'connection_learned',
                           'landmark_id': 'A_W', 'to_floor': 'B1'}],
            people_observations=[{'time_s': 3.5, 'floor': 'B2', 'people': [{'id': 2}, {'id': 3}]}])
        original['decisions'][0].update(raw_model_choice={'priority': 'risk', 'movement': 'wait'},
                                       model_choice={'priority': 'risk'}, decision_revision='recorded',
                                       observation={'discarded': [0.125, 2**90]})
        original['decisions'].append({'agent_id': 1, 'time_s': 83.125, 'priority': 'explore', 'source': 'ollama_cache'})
        raw = json.dumps(original, ensure_ascii=False).encode('utf-8')
        decoded = json.load(io.BytesIO(raw))
        digest = hashlib.sha256(raw).hexdigest()
        expected = builder.project_local_replay(decoded, self.run.name, digest)
        self.assertEqual(expected, builder.project_local_replay(original, self.run.name, digest))
        out = io.StringIO()
        implementation = builder.stream_project(io.BytesIO(raw), out, self.run.name, digest, self.report)
        actual = json.loads(out.getvalue())
        # float 표기 및 -0.0도 포함해 JSON 표준 해석과 모든 값이 같은지 확인한다.
        self.assertEqual(json.dumps(actual, sort_keys=True), json.dumps(expected, sort_keys=True))
        self.assertEqual(implementation, original['implementation_sha256'])

    @unittest.skipUnless(importlib.util.find_spec('ijson'), '스트리밍 검증에는 ijson이 필요합니다.')
    def test_stream_build_does_not_call_full_json_load(self):
        original_load = builder.json.load

        def no_full_parse(stream, *args, **kwargs):
            if Path(stream.name) == self.artifact:
                self.fail('스트리밍 빌드가 전체 JSON을 다시 해석했습니다.')
            return original_load(stream, *args, **kwargs)

        with patch.object(builder.json, 'load', no_full_parse):
            builder.build(self.root, self.run, streaming=True)
            path = builder.validate_bundle(self.run)
        expected = builder.project_local_replay(self.result, self.run.name, self.report['result_sha256'])
        self.assertEqual(json.loads(gzip.decompress(path.read_bytes())), expected)
        self.assertEqual(self.artifact.read_bytes(), self.original_bytes)

    def test_local_limit_is_512_mib_without_changing_public_projection_limit(self):
        self.assertEqual(builder.MAX_PAYLOAD_BYTES, 512 * 1024 * 1024)


if __name__ == '__main__':
    unittest.main()
