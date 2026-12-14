"""계단 입구 화재를 별도 폴더에서 준비·검증한다. 기존 결과는 활성화/변경하지 않는다."""
import argparse
import csv
import hashlib
import json
from pathlib import Path

from persona_evac.integration.fire_scenarios import build_fire_scenario
from persona_evac.integration.fds_station_geometry import write_station_fds, rasterize

ROOT=Path(__file__).resolve().parents[1]
DEFINITION=ROOT/'configs/scenarios/gaehwasan_stair_fire.json'


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path,payload):
    path.write_text(json.dumps(payload,ensure_ascii=False,indent=2)+'\n',encoding='utf8')


def prepare(run):
    definition=json.loads(DEFINITION.read_text(encoding='utf8'))
    base=ROOT/definition['base_config']
    config=build_fire_scenario(json.loads(base.read_text(encoding='utf8')),definition)
    grid=rasterize(config)
    for stage in config['fire']['stages']:
        x,y,w,h=stage['rect']
        if grid['solid'][0,x:x+w,y-grid['y0']:y+h-grid['y0']].any():
            raise ValueError(f"화원이 벽 또는 계단 고체와 겹칩니다: {stage['id']}")
    run.mkdir(parents=True,exist_ok=False)
    save(run/'scenario.json',config)
    (run/'definition.json').write_bytes(DEFINITION.read_bytes())
    (run/'base_scenario.json').write_bytes(base.read_bytes())
    write_station_fds(config,run/'gaehwasan.fds',run/'geometry_audit.json')
    # 진입부 양끝·중앙과 열차 내부의 호흡 높이에서 실제 계산값을 기록한다.
    devices=[]
    for name,x,y in [('CAR6',117.5,22.5),('ENTRY_S',117.5,27.5),
                     ('ENTRY_C',117.5,29.5),('ENTRY_N',117.5,31.5)]:
        for suffix,quantity in [('T','TEMPERATURE'),('K','EXTINCTION COEFFICIENT')]:
            devices.append(f"&DEVC ID='{name}_{suffix}', XYZ={x},{y},1.5, QUANTITY='{quantity}' /")
    deck=run/'gaehwasan.fds'
    text=deck.read_text(encoding='utf8').replace('&TAIL /','\n'.join(devices)+'\n&TAIL /')
    deck.write_text(text,encoding='utf8')
    audit=json.loads((run/'geometry_audit.json').read_text(encoding='utf8'))
    audit.update(deck_sha256=sha(deck),monitor_devices=len(devices))
    save(run/'geometry_audit.json',audit)
    check=run/'check';check.mkdir()
    (check/'gaehwasan.fds').write_text(text.replace(f"&TIME T_END={config['fire']['time_end_s']}.0 /",'&TIME T_END=0.0 /'),encoding='utf8')
    sources={}
    for relative in ['scripts/stair_fire_fds.py','src/persona_evac/integration/fire_scenarios.py',
                     'src/persona_evac/integration/fds_station_geometry.py',
                     'src/persona_evac/integration/fds_environment.py',
                     'src/persona_evac/integration/station_dynamics.py',
                     'src/persona_evac/integration/personal_space.py',
                     'src/persona_evac/integration/station_layout.py']:
        target=run/'sources'/relative;target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes((ROOT/relative).read_bytes());sources[relative]=sha(target)
    manifest={'status':'prepared','definition_sha256':sha(DEFINITION),'base_sha256':sha(base),
              'scenario_sha256':sha(run/'scenario.json'),'deck_sha256':sha(deck),
              'sources_sha256':sources,'target_stair_id':definition['target_stair_id'],
              'closures':config['fire']['stair_closures'],'activated':False}
    save(run/'manifest.json',manifest)
    print(json.dumps(manifest,ensure_ascii=False))


def finish(run):
    from persona_evac.integration.fds_environment import export_fds,FireField
    manifest=json.loads((run/'manifest.json').read_text(encoding='utf8'))
    for filename,key in [('scenario.json','scenario_sha256'),('gaehwasan.fds','deck_sha256')]:
        if sha(run/filename)!=manifest[key]:raise ValueError('계산 준비 후 입력이 변경되었습니다.')
    if (run/'derived').exists() or (run/'validation.json').exists():
        raise ValueError('이미 변환한 결과를 덮어쓸 수 없습니다.')
    config=json.loads((run/'scenario.json').read_text(encoding='utf8'))
    export_fds(run,run/'derived',run/'scenario.json',run/'gaehwasan.fds')
    field=FireField(config,run/'derived',run/'gaehwasan.fds');field.require_gases()
    from persona_evac.integration.station_connectors import compile_network,PreparedPath
    positions=0
    for connector in compile_network(config)['connectors'].values():
        for lane in connector['native_lane_specs']:
            path=PreparedPath(connector['native_paths'][lane['branch']])
            steps=max(1,int(path.length/.25)+1)
            for step in range(steps+1):
                field.sample_gases_xyz(path.position(path.length*step/steps,lane['offset']),0)
                positions+=1
    for p in config['spawn_points']:
        for time in (0,50,config['fire']['time_end_s']):
            field.sample_gases_xyz([p['x'],p['y'],0],time-field.offset)
    with (run/'gaehwasan_devc.csv').open() as stream:
        next(stream)
        devices=[{key:float(value) for key,value in row.items()} for row in csv.DictReader(stream)]
    with (run/'gaehwasan_hrr.csv').open() as stream:
        next(stream)
        hrr=[{key:float(value) for key,value in row.items()} for row in csv.DictReader(stream)]
    entry_max={key:max(row[key] for row in devices) for key in devices[0] if key.startswith('ENTRY_')}
    initial=[row['HRR'] for row in hrr if 10<=row['Time']<50]
    expanded=[row['HRR'] for row in hrr if 100<=row['Time']<=config['fire']['time_end_s']]
    report={'status':'validated','deck_sha256':sha(run/'gaehwasan.fds'),
            'fields_sha256':field.meta['fields_sha256'],'time_end_s':float(field.times[-1]),
            'closures':manifest['closures'],'activated':False,
            'validated_connector_breathing_positions':positions,
            'entrance_device_maxima':entry_max,
            'mean_hrr_10_to_50_s_kw':sum(initial)/len(initial),
            'mean_hrr_100_to_end_s_kw':sum(expanded)/len(expanded),
            'notice':'차단 시각은 입구 화원의 지정 발화 시각이며 온도 임계치 판정이 아닙니다.'}
    save(run/'validation.json',report)
    print(json.dumps(report,ensure_ascii=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['prepare','finish'])
    parser.add_argument('--run-dir',type=Path,required=True,help='기존 결과와 구분되는 실행 폴더')
    args=parser.parse_args()
    run=args.run_dir.resolve()
    if run.parent!=(ROOT/'output/fds').resolve():
        raise ValueError('실행 폴더는 output/fds 바로 아래에 두어야 합니다.')
    (prepare if args.action=='prepare' else finish)(run)
