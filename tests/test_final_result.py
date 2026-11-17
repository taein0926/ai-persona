import hashlib
import json
import pytest
from scripts.final_result import require_final_result


def test_result_pin_rejects_changed_bytes_even_when_summary_is_identical(tmp_path):
    raw=b'{"summary":{"count":100},"coordinate":1.0123456789}'
    (tmp_path/'configs').mkdir()
    spec={'run_id':'20261103T120134','artifact_sha256':hashlib.sha256(raw).hexdigest(),'summary':{'count':100}}
    (tmp_path/'configs/final_result.json').write_text(json.dumps(spec))
    assert require_final_result(tmp_path,raw)['run_id']=='20261103T120134'
    with pytest.raises(ValueError,match='원본 해시'):
        require_final_result(tmp_path,raw.replace(b'1.0123456789',b'1.0123456788'))
