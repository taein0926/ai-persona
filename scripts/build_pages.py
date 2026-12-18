"""검증된 저장 결과만 GitHub Pages의 읽기 전용 정적 사이트로 내보낸다."""
from __future__ import annotations

import argparse
import base64
from functools import partial
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
MAX_PAYLOAD_BYTES = 128 * 1024 * 1024
PUBLIC_REPLAY_DIR = 'runtime/pages'
FIRE_LABELS = {'fds': '5호선 열차 화재', 'stair_fire': '계단 앞 화재', 'off': '화재 없음'}
AGENT_FIELDS = (
    'agent_id','persona','mapping','pre_movement_s','desired_speed_mps','spawn','segments',
    'evacuation_time_s','exit_id','fed','incapacitated_at_s','gas_exposure_history',
    'visibility_blocked_history','experimental_profile','familiarity','initial_knowledge',
    'personal_knowledge','observations','people_observations',
)
DECISION_FIELDS = ('agent_id','time_s','priority','requested_movement','raw_model_choice','executed_target')
OBSERVATION_FIELDS = ('id','time_s','kind','landmark_id','to_floor','floor','perceived','area','polygons')
FRONTEND_ASSETS = ('gaehwasan.js','gaehwasan3d.js','station_viewer.js','private_inspector.js',
    'gaehwasan.css','station_base.css','pages_replay.js')
ASSETS = (*FRONTEND_ASSETS,'vendor/three/three.module.js',
    'vendor/three/three.core.js','vendor/three/OrbitControls.js','vendor/three/LICENSE')
ALTERNATE_REPLAY_RE = re.compile(r'^replay_\d+\.json\.gz$')
PUBLISHED_FILES = {*ASSETS,'index.html','data/replay.json.gz','data/manifest.json','.nojekyll',
    'build-info.json'}


def allowed_public_file(name):
    return name in PUBLISHED_FILES or (
        name.startswith('data/') and bool(ALTERNATE_REPLAY_RE.fullmatch(name[5:]))
    )


def sha(content):
    return hashlib.sha256(content).hexdigest()


def pick(value, names):
    return {name:value[name] for name in names if name in value}


def project_replay(source):
    """시각·좌표·농도 값을 반올림하거나 시간 표본을 줄이지 않는다."""
    data=pick(source,('schema_version','scenario','backend','backend_notice','scenario_hash','summary',
        'replay_duration_s','fire','agent_policy','movement_diagnostics','navigation_updates',
        'input_config_sha256','implementation_sha256'))
    data['behavior']=pick(source.get('behavior',{}),('mode','model'))
    data['agents']=[]
    for original in source['agents']:
        agent=pick(original,AGENT_FIELDS)
        agent['personal_knowledge']=pick(original.get('personal_knowledge',{}),('local_ids',))
        agent['initial_knowledge']={key:pick(value,('to_floor',))
                                    for key,value in original.get('initial_knowledge',{}).items()}
        agent['observations']=[pick(row,OBSERVATION_FIELDS) for row in original.get('observations',[])
            if row['kind'] in {'landmark_seen','connection_learned','local_hazard','fire_area_seen'}]
        agent['people_observations']=[{**pick(row,('time_s','floor')),'people_count':len(row['people'])}
                                      for row in original.get('people_observations',[])]
        data['agents'].append(agent)
    data['decisions']=[pick(row,DECISION_FIELDS) for row in source.get('decisions',[])]
    data['hazard_history']=[pick(row,('agent_id','time_s','floor','stair_id','extinction_per_m'))
                            for row in source.get('hazard_history',[])]
    return data


def csp(importmap=None):
    scripts="'self'"
    if importmap:
        scripts+=" 'sha256-"+base64.b64encode(hashlib.sha256(importmap.encode()).digest()).decode()+"'"
    return ("default-src 'self'; script-src "+scripts+"; style-src 'self' 'unsafe-inline'; "
        "connect-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
        "form-action 'none'; frame-src 'none'")


def write(root,name,content):
    if not allowed_public_file(name):raise ValueError('허용하지 않은 공개 파일입니다.')
    target=root/name
    target.parent.mkdir(parents=True,exist_ok=True)
    if isinstance(content,bytes):target.write_bytes(content)
    else:target.write_text(content,encoding='utf-8',newline='\n')


def validate_output(root, output, source_revision):
    if output.resolve()==root.resolve():raise ValueError('소스 저장소에 직접 배포 파일을 덮어쓸 수 없습니다.')
    if source_revision and not re.fullmatch(r'[0-9a-f]{40}',source_revision):
        raise ValueError('배포 소스 커밋 형식이 올바르지 않습니다.')
    if output.exists():
        for path in output.rglob('*'):
            name=path.relative_to(output)
            if path.is_file() and '.git' not in name.parts and not allowed_public_file(name.as_posix()):
                raise ValueError(f'배포 폴더에 허용하지 않은 파일이 있습니다: {name}')


def build(root,output,source_path=None,activation_path=None,source_revision=None):
    validate_output(root, output, source_revision)
    source_path=source_path or root/'output/gaehwasan/results.json'
    activation_path=activation_path or root/'output/gaehwasan/private_verification/activation.json'
    raw=source_path.read_bytes();activation=json.loads(activation_path.read_bytes())
    source=json.loads(raw)
    if (activation.get('artifact_sha256')!=sha(raw) or
            activation.get('implementation_sha256')!=source.get('implementation_sha256') or
            not activation.get('activated')):
        raise ValueError('저장 결과와 활성화 검증 기록이 일치하지 않습니다.')
    if __package__:
        from .final_result import require_final_result
    else:
        from final_result import require_final_result
    final=require_final_result(root,raw)
    if source['summary']['count']!=len(source['agents']):
        raise ValueError('저장 결과의 인원 정보가 다릅니다.')
    projection=project_replay(source)
    payload=json.dumps(projection,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()
    if len(payload)>MAX_PAYLOAD_BYTES:raise ValueError('정적 재생 자료가 브라우저 로딩 한도를 넘었습니다.')
    compressed=gzip.compress(payload,compresslevel=9,mtime=0)
    manifest=replay_manifest(compressed, payload, source['summary'], sha(raw), source['implementation_sha256'])
    if final:manifest['source_run_id']=final['run_id']
    render_site(root, output, compressed, manifest, source_revision)
    return manifest


def replay_manifest(compressed, payload, summary, artifact_sha256, implementation_sha256):
    return {'version':1,'file':'replay.json.gz','summary':summary,
        'source_artifact_sha256':artifact_sha256,'source_implementation_sha256':implementation_sha256,
        'payload_bytes':len(payload),'payload_sha256':sha(payload),
        'compressed_bytes':len(compressed),'compressed_sha256':sha(compressed),
        'notice':'저장된 계산의 시간·좌표·연기·가스·판단 시점을 유지한 재생용 자료입니다.'}


def validate_replay_entry(entry, compressed, expected_file=None):
    summary = entry.get('summary', {})
    filename = entry.get('file', '')
    valid_file = (filename == expected_file) if expected_file else (
        filename == 'replay.json.gz' or bool(ALTERNATE_REPLAY_RE.fullmatch(filename))
    )
    if (not valid_file
            or not re.fullmatch(r'\d{8}T\d{6}', entry.get('source_run_id', ''))
            or entry.get('fire_mode') not in FIRE_LABELS
            or entry.get('behavior_mode') not in {'gemma', 'qwen', 'off'}
            or type(summary.get('count')) is not int or summary['count'] < 1
            or type(entry.get('requested_duration_s')) is not int or entry['requested_duration_s'] < 1
            or type(entry.get('payload_bytes')) is not int
            or not 0 < entry['payload_bytes'] <= MAX_PAYLOAD_BYTES):
        raise ValueError('공개 재생 목록의 실행 정보가 올바르지 않습니다.')
    if len(compressed) != entry.get('compressed_bytes') or sha(compressed) != entry.get('compressed_sha256'):
        raise ValueError('공개 재생 압축 파일의 크기 또는 해시가 다릅니다.')
    digest, size = hashlib.sha256(), 0
    with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
        for chunk in iter(partial(stream.read, 1024 * 1024), b''):
            size += len(chunk)
            if size > entry['payload_bytes']:
                raise ValueError('공개 재생 자료의 해제 크기가 목록과 다릅니다.')
            digest.update(chunk)
    if size != entry['payload_bytes'] or digest.hexdigest() != entry.get('payload_sha256'):
        raise ValueError('공개 재생 자료의 해제 크기 또는 해시가 다릅니다.')


def build_from_public_replay(root, output, source_revision=None):
    """공개용으로 내보낸 현재 실행을 검증하고 정적 페이지를 만든다."""
    validate_output(root, output, source_revision)
    directory = root / PUBLIC_REPLAY_DIR
    manifest = json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))
    if manifest.get('version') != 1:
        raise ValueError('공개 재생 목록의 실행 정보가 올바르지 않습니다.')
    compressed = (directory / 'replay.json.gz').read_bytes()
    validate_replay_entry(manifest, compressed, expected_file='replay.json.gz')
    alternate_blobs = {}
    seen_counts = {manifest['summary']['count']}
    for alt in manifest.get('alternates', []):
        if not isinstance(alt, dict):
            raise ValueError('공개 재생 목록의 실행 정보가 올바르지 않습니다.')
        alt_file = alt.get('file', '')
        if not ALTERNATE_REPLAY_RE.fullmatch(alt_file) or alt_file in alternate_blobs:
            raise ValueError('공개 재생 목록의 실행 정보가 올바르지 않습니다.')
        alt_bytes = (directory / alt_file).read_bytes()
        validate_replay_entry(alt, alt_bytes)
        if alt['summary']['count'] in seen_counts:
            raise ValueError('공개 재생 목록의 인원 구성이 중복되었습니다.')
        seen_counts.add(alt['summary']['count'])
        alternate_blobs[alt_file] = alt_bytes
    render_site(root, output, compressed, manifest, source_revision, alternate_blobs=alternate_blobs)
    return manifest


def render_site(root, output, compressed, manifest, source_revision, alternate_blobs=None):
    write(output,'data/replay.json.gz',compressed)
    for alt_file, alt_bytes in (alternate_blobs or {}).items():
        write(output,f'data/{alt_file}',alt_bytes)
    write(output,'data/manifest.json',json.dumps(manifest,ensure_ascii=False,indent=2)+'\n')
    html=(root/'frontend/gaehwasan.html').read_text(encoding='utf-8').replace('href="/','href="./').replace('src="/','src="./')
    html=html.replace('"three":"/vendor/','"three":"./vendor/')
    has_alternates=bool(manifest.get('alternates'))
    static_attrs='data-static-replay="true" data-static-multi-replay="true"' if has_alternates else 'data-static-replay="true"'
    html=html.replace('data-station="gaehwasan"',f'data-station="gaehwasan" {static_attrs}')
    html=html.replace('<title>개화산역 · 페르소나 대피 시뮬레이션</title>','<title>개화산역 · 저장된 대피 시뮬레이션</title>')
    if not has_alternates:
        html=html.replace('<h2 class="panel-title">시뮬레이션 설정</h2>',
                          '<h2 class="panel-title">저장된 시뮬레이션</h2>')
    disabled_ids='fireMode|durationSeconds|behaviorMode|behaviorRun' if has_alternates else 'agentCount|fireMode|durationSeconds|behaviorMode|behaviorRun'
    html=re.sub(rf'(<(?:select|button)\b[^>]*\bid="(?:{disabled_ids})"[^>]*)>',
                lambda m:m[0] if re.search(r'\bdisabled\b',m[1]) else m[1]+' disabled>',html)
    html=html.replace('<script src="./gaehwasan.js','<script src="./pages_replay.js"></script><script src="./gaehwasan.js')
    count = int(manifest['summary']['count'])
    duration = manifest.get('requested_duration_s', 600)
    fire_mode = manifest.get('fire_mode', 'fds')
    behavior = 'off' if manifest.get('behavior_mode') == 'off' else 'gemma'
    behavior_label = '기본 이동' if behavior == 'off' else (manifest.get('behavior_model') or ('gemma4:e4b-it-q8_0' if has_alternates else '저장된 개인별 판단'))
    if has_alternates:
        counts = [count] + sorted({int(alt['summary']['count']) for alt in manifest.get('alternates', [])} - {count})
        agent_options = ''.join(
            f'<option value="{c}"{" selected" if c == count else ""}>{c}명</option>'
            for c in counts
        )
        html = re.sub(r'(<select\b[^>]*id="agentCount"[^>]*>).*?(</select>)',
                      rf'\g<1>{agent_options}\2', html, flags=re.S)
    field_specs = [
        ('fireMode', fire_mode, FIRE_LABELS[fire_mode]),
        ('durationSeconds', duration, f'{duration}초'),
        ('behaviorMode', behavior, behavior_label),
    ]
    if not has_alternates:
        field_specs.insert(0, ('agentCount', count, f'{count}명'))
    for field, value, label in field_specs:
        html = re.sub(rf'(<select\b[^>]*id="{field}"[^>]*>).*?(</select>)',
                      rf'\g<1><option value="{value}" selected>{label}</option>\2', html, flags=re.S)
    importmap=re.search(r'<script type="importmap">(.*?)</script>',html).group(1)
    security='<meta name="referrer" content="no-referrer"><meta http-equiv="Content-Security-Policy" content="'+csp(importmap)+'">'
    html=html.replace('<head>','<head>\n  '+security)
    write(output,'index.html',html)
    for name in ASSETS:
        source_asset=root/'frontend'/name if name in FRONTEND_ASSETS else root/name
        text=source_asset.read_text(encoding='utf-8')
        text=text.replace("'/station_base.css'","'./station_base.css'")
        text=text.replace("from '/vendor/three/","from './vendor/three/")
        if name=='gaehwasan.css':
            text+='\nbody[data-static-replay]:not([data-static-multi-replay]) #behaviorRun{display:none}\n'
        write(output,name,text)
    write(output,'.nojekyll','')
    info=pick(manifest, ('source_artifact_sha256', 'summary', 'source_run_id'))
    if has_alternates:
        info['alternate_run_ids'] = [alt['source_run_id'] for alt in manifest['alternates']]
    info.update(read_only=True, external_services=False)
    if source_revision:
        info['source_revision']=source_revision
    write(output,'build-info.json',json.dumps(info,ensure_ascii=False,indent=2)+'\n')


def build_from_runtime(root,output,source_revision=None):
    """추론 없이 Git에 고정된 묶음에서 검증된 결과 두 파일만 읽는다."""
    if __package__:
        from .runtime_data import ARCHIVE, open_archive
    else:
        from runtime_data import ARCHIVE, open_archive
    bundle=root/'runtime'
    manifest=json.loads((bundle/'manifest.json').read_text(encoding='utf-8'))
    if manifest.get('version') not in (1,2) or manifest.get('archive',{}).get('path')!=ARCHIVE:
        raise ValueError('지원하지 않는 실행 데이터 형식입니다.')
    names=('output/gaehwasan/results.json','output/gaehwasan/private_verification/activation.json')
    entries={item['path']:item for item in manifest['files']}
    if len(entries)!=len(manifest['files']) or not set(names).issubset(entries):
        raise ValueError('실행 데이터 목록이 중복되었거나 저장 결과가 없습니다.')
    with open_archive(bundle,manifest) as archive, zipfile.ZipFile(archive) as zipped:
        if len(zipped.namelist())!=len(entries) or set(zipped.namelist())!=set(entries):
            raise ValueError('압축 파일과 실행 데이터 목록이 다릅니다.')
        with tempfile.TemporaryDirectory() as temporary:
            paths=[]
            for index,name in enumerate(names):
                if zipped.getinfo(name).file_size!=entries[name]['size']:
                    raise ValueError('저장 결과의 압축 항목 크기가 다릅니다.')
                raw=zipped.read(name)
                if sha(raw)!=entries[name]['sha256']:
                    raise ValueError('저장 결과의 압축 항목 해시가 다릅니다.')
                path=Path(temporary)/f'{index}.json';path.write_bytes(raw);paths.append(path)
            return build(root,output,*paths,source_revision=source_revision)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=ROOT/'public')
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument('--from-runtime', action='store_true', help='기존 영구 보존 결과를 실행 데이터에서 생성')
    sources.add_argument('--from-public-replay', action='store_true', help='Git의 현재 공개용 재생 자료에서 생성')
    parser.add_argument('--source-revision',help='배포 소스의 Git 커밋 SHA')
    args=parser.parse_args()
    if args.from_public_replay:
        builder = build_from_public_replay
    elif args.from_runtime:
        builder = build_from_runtime
    else:
        builder = build
    info=builder(ROOT,args.output.resolve(),source_revision=args.source_revision)
    print(json.dumps({'status':'정적 재생 사이트 생성 완료','summary':info['summary'],
                      'download_mb':round(info['compressed_bytes']/1e6,2)},ensure_ascii=False))
