"""최종 보존 결과의 원본 해시를 검사한다. 계산값이나 입력은 수정하지 않는다."""
import hashlib
import json


def final_spec(root):
    path=root/'configs/final_result.json'
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else None


def require_final_hash(root,digest):
    spec=final_spec(root)
    if spec and digest!=spec['artifact_sha256']:
        raise ValueError('최종 보존 결과의 원본 해시가 다릅니다. 다른 계산 결과로 교체하지 않습니다.')
    return spec


def require_final_result(root,raw):
    spec=require_final_hash(root,hashlib.sha256(raw).hexdigest())
    if spec and json.loads(raw)['summary']!=spec['summary']:
        raise ValueError('최종 보존 결과의 인원·시간·완료 요약이 다릅니다.')
    return spec
