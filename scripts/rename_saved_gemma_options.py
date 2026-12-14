"""Gemma로 계산된 저장 실행의 옵션 메타데이터만 수정한다. 결과 파일은 쓰지 않는다."""
import argparse
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import re


def read(path):return json.loads(path.read_bytes())


def sha(path):
    with path.open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()


def migrate(root,*,apply=False):
    root=Path(root).resolve();output=root/'output';runs=output/'simulation_runs'
    changes=[];artifacts={}
    for run in sorted(runs.iterdir()):
        if not re.fullmatch(r'\d{8}T\d{6}',run.name) or not run.is_dir() or run.is_symlink():continue
        report_path=run/'report.json';result_path=run/'results.json'
        if not report_path.is_file() or not result_path.is_file():continue
        report=read(report_path)
        if not report.get('status','').startswith('계산 완료'):continue
        progress=run/'progress.json'
        if (run/'job.json').is_file() and (not progress.is_file() or read(progress).get('state')!='completed'):continue
        candidates=[]
        for name in ('manifest.json','original_manifest.json'):
            path=run/name
            if not path.is_file():continue
            value=read(path)
            if not str(value.get('model','')).lower().startswith('gemma'):continue
            settings=value.get('settings')
            if isinstance(settings,dict) and settings.get('behavior_mode') in (None,'qwen'):
                candidates.append((path,value,'settings'))
        job=run/'job.json';source=run/'inputs/persona_source.json'
        if job.is_file() and source.is_file():
            model=read(source).get('provenance',{}).get('model','')
            if str(model).lower().startswith('gemma'):
                value=read(job)
                if value.get('request',{}).get('behavior_mode')=='qwen':candidates.append((job,value,'request'))
                request=run/'inputs/request.json'
                if request.is_file() and read(request).get('behavior_mode')=='qwen':candidates.append((request,read(request),None))
        if not candidates:continue
        digest=sha(result_path)
        if digest!=report.get('result_sha256'):raise ValueError(f'{run.name}: 결과 해시 불일치')
        artifacts[run.name]=digest
        for path,value,section in candidates:
            if path.is_symlink() or not path.resolve().is_relative_to(run.resolve()):raise ValueError('메타데이터 경로 검증 실패')
            before=path.read_bytes();target=value[section] if section else value
            previous=target.get('behavior_mode');target['behavior_mode']='gemma'
            after=(json.dumps(value,ensure_ascii=False,indent=2)+'\n').encode('utf-8')
            changes.append((path,before,after,previous))
    plan=[{'file':str(path.relative_to(root)),'before':previous,'after':'gemma'} for path,_,_,previous in changes]
    if not apply:return {'state':'checked','changes':plan}
    backup=output/'maintenance'/('gemma_option_rename_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f'))
    backup.mkdir(parents=True,exist_ok=False)
    applied=[]
    for path,before,after,previous in changes:
        if path.read_bytes()!=before:raise ValueError('준비 중 설정이 변경됐습니다.')
        original=backup/path.relative_to(output);original.parent.mkdir(parents=True,exist_ok=True);original.write_bytes(before)
        temp=path.with_name(path.name+'.gemma-option.tmp')
        with temp.open('xb') as stream:stream.write(after)
        temp.replace(path)
        applied.append({'file':str(path.relative_to(root)),'before':previous,'after':'gemma',
                        'before_sha256':hashlib.sha256(before).hexdigest(),'after_sha256':sha(path)})
    for run_id,digest in artifacts.items():
        if sha(runs/run_id/'results.json')!=digest:raise ValueError('계산 결과가 변경됐습니다.')
    receipt={'state':'completed','changes':applied,'unchanged_result_sha256':artifacts,'backup':str(backup)}
    (backup/'receipt.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return receipt


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true',help='계산값을 유지하고 옵션 메타데이터를 수정합니다.')
    args=parser.parse_args()
    print(json.dumps(migrate(Path(__file__).resolve().parents[1],apply=args.apply),ensure_ascii=False),flush=True)
