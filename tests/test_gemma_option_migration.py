import json
from pathlib import Path

import pytest

from scripts.rename_saved_gemma_options import migrate,sha


def saved_run(root,run_id,model='gemma4:e2b-it-qat'):
    run=root/'output/simulation_runs'/run_id;run.mkdir(parents=True)
    (run/'results.json').write_bytes(b'{"physical_values":[1.0123456789,2,3],"behavior":{"mode":"qwen"}}')
    (run/'report.json').write_text(json.dumps({'status':'계산 완료','result_sha256':sha(run/'results.json')}),encoding='utf-8')
    (run/'manifest.json').write_text(json.dumps({'model':model,'settings':{'behavior_mode':'qwen','agent_count':100,'duration_s':600}}),encoding='utf-8')
    return run


def test_only_metadata_changes_and_exact_result_bytes_are_preserved(tmp_path):
    run=saved_run(tmp_path,'20261103T120134');original=(run/'results.json').read_bytes()
    result=migrate(tmp_path,apply=False)
    assert result['changes'][0]['after']=='gemma'
    assert json.loads((run/'manifest.json').read_bytes())['settings']['behavior_mode']=='qwen'
    result=migrate(tmp_path,apply=True)
    assert json.loads((run/'manifest.json').read_bytes())['settings']['behavior_mode']=='gemma'
    assert (run/'results.json').read_bytes()==original
    assert result['unchanged_result_sha256'][run.name]==sha(run/'results.json')
    assert (Path(result['backup'])/'simulation_runs'/run.name/'manifest.json').is_file()


def test_other_models_and_active_jobs_are_not_relabelled(tmp_path):
    other=saved_run(tmp_path,'20261103T120134',model='qwen3:4b')
    active=saved_run(tmp_path,'20261109T053707')
    (active/'job.json').write_text('{}');(active/'progress.json').write_text('{"state":"running"}')
    assert migrate(tmp_path)['changes']==[]
    assert json.loads((other/'manifest.json').read_bytes())['settings']['behavior_mode']=='qwen'


def test_result_hash_failure_prevents_any_metadata_update(tmp_path):
    run=saved_run(tmp_path,'20261103T120134');(run/'results.json').write_bytes(b'changed-result')
    with pytest.raises(ValueError,match='해시'):migrate(tmp_path,apply=True)
    assert json.loads((run/'manifest.json').read_bytes())['settings']['behavior_mode']=='qwen'
