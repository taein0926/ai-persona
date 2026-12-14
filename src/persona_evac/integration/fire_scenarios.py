"""기존 입력을 수정하지 않는 화재 시나리오 조합과 계단 진입 차단."""
from copy import deepcopy


def build_fire_scenario(base, definition):
    config=deepcopy(base)
    config.update(id=definition['id'],name=definition['name'],station_slug=definition['id'])
    config['fire'].update(deepcopy(definition['fire_overrides']))
    config.setdefault('navigation',{}).update(deepcopy(definition.get('navigation_overrides',{})))
    config['assumptions'].extend(definition['assumptions'])
    stages={s['id']:s for s in config['fire']['stages']}
    stairs={s['id']:s for s in config['stairs']}
    for closure in config['fire'].get('stair_closures',[]):
        if closure['stair_id'] not in stairs:
            raise ValueError('화재로 차단할 계단이 지도에 없습니다.')
        stage=stages[closure['stage_id']]
        if closure['start_s']!=stage['start_s']:
            raise ValueError('계단 차단과 입구 화재 발생 시각이 다릅니다.')
        if closure['scope']!='new_entries' or closure['reopens'] is not False:
            raise ValueError('현재는 재개방 없는 신규 진입 차단만 지원합니다.')
    for stage in stages.values():
        initial_peak=stage['start_s']==stage['full_s']==0
        if not initial_peak and not 0<=stage['start_s']<stage['full_s']<=config['fire']['time_end_s']:
            raise ValueError('화재 확대 시각이 계산 범위를 벗어났습니다.')
        if stage['peak_hrr_kw']<=0 or min(stage['rect'][2:])<=0:
            raise ValueError('화원 면적과 발열률은 양수여야 합니다.')
    return config


def stair_fire_closure(config, stair_id, evacuation_time):
    fire=(config or {}).get('fire',{})
    time=evacuation_time+fire.get('evacuation_start_s',0)
    return next((c for c in fire.get('stair_closures',[])
                 if c['stair_id']==stair_id and time>=c['start_s']),None)
