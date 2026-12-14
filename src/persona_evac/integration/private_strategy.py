"""Selection arithmetic over private, explicitly sourced alternatives only."""
import math
from persona_evac.agent_policy import POLICY, PROFILE_CLASSIFICATION


def eligible_experience_ids(observation):
    """현재 선택지에 해당하는 실제 막힘 기록만 경험 전략의 근거로 허용한다."""
    targets = {option['id'] for option in observation['options']}
    return {m['id'] for m in observation['memory']
            if m.get('result') == 'still_blocked' and m.get('stair_id') in targets
            and any(isinstance(m.get(key), (int, float)) and not isinstance(m.get(key), bool)
                    and math.isfinite(m[key]) and m[key] > 0
                    for key in ('waited_s', 'stalled_s'))}


def observed_flow_strength(observation,option):
    flow=option.get('observed_flow') or {}
    fresh=0<=observation.get('time_s',0)-flow.get('observed_at_s',-1e9)<=POLICY['sensor']['current_observation_ttl_s']
    return max(0,min(1,flow.get('strength',0))) if fresh and flow.get('source')=='own_observed_movement' else 0


def resolve_private(observation,choice):
    traits=observation['profile']['traits'];priority=choice['priority'];rows=[]
    params=POLICY['trait_parameters']
    crowd=params['crowd_seconds'][traits['crowd_avoidance']['level']]
    patience=params['patience_seconds'][traits['waiting_patience']['level']]
    risk=params['risk_multiplier'][traits['risk_avoidance']['level']]
    explore=params['exploration_bonus'][traits['exploration']['level']]
    following_level=traits.get('social_following',{}).get('level','low')
    following=PROFILE_CLASSIFICATION['full_persona']['following_bonus_seconds'][following_level]
    smoke_cost={'clear':0,'light':3,'dense':15,'opaque':45}
    heat_cost={'normal':0,'warm':8,'hot':45}
    observed_smoke=[smoke_cost[p['hazard']['smoke']] for p in observation['options']
        if p['kind']!='frontier' and p['state_is_current'] and p.get('hazard') and p['hazard'].get('smoke') in smoke_cost]
    unknown_smoke_reference=min(observed_smoke,default=0)
    unknown_heat_reference=heat_cost.get((observation.get('local_hazard') or {}).get('heat'),0)
    for option in observation['options']:
        # Missing observations remain unknown; they are never filled from engine state.
        people=option['visible_people'];h=option['hazard'] or {}
        uncertainty=0 if option['state_is_current'] else max(1,12-explore)
        crowd_cost=0 if people is None else crowd*min(1,people/12)**2
        hazard_cost=risk*({'clear':0,'light':3,'dense':15,'opaque':45}.get(h.get('smoke'),0)+
                          {'normal':0,'warm':8,'hot':45}.get(h.get('heat'),0))
        past=(option.get('past_state') or {}).get('hazard') or {}
        confidence=max(.25,1-(option.get('age_s') or 0)/60)
        historical_hazard_cost=0 if option['state_is_current'] else risk*confidence*(
            {'clear':0,'light':3,'dense':15,'opaque':45}.get(past.get('smoke'),0)+{'normal':0,'warm':8,'hot':45}.get(past.get('heat'),0))
        own_wait=observation['queue_wait_s'] if option['id']==observation['current_target'] else 0
        impatience=max(0,own_wait-patience)*2
        remembered=sum(max(m['waited_s'],m.get('stalled_s',0)) for m in observation['memory'] if m['id'] in choice['memory']
                       and m['stair_id']==option['id'] and m['result']=='still_blocked')
        frontier=option['kind']=='frontier'
        unknown_smoke_cost=risk*unknown_smoke_reference if frontier else 0
        # 보이는 시설도 먼 곳의 열은 미관측일 수 있다. 이를 0점(서늘함)으로
        # 취급하면 가까워질 때마다 다른 먼 개찰구로 도망가는 선택이 반복된다.
        unknown_heat_cost=risk*unknown_heat_reference if frontier or h.get('heat') in {None,'unknown'} else 0
        novelty=explore*option.get('novelty',0) if frontier else 0
        revisit=option.get('visited',0)*12 if frontier else 0
        bearing_bonus=max(-18,min(18,option.get('remembered_bearing_progress_m',0))) if frontier else 0
        following_bonus=following*observed_flow_strength(observation,option)
        # Ascending stairs are an observed evacuation affordance, not a known exit.
        upward_bonus=18 if not frontier else 0
        if priority=='crowding':crowd_cost*=1.5
        if priority=='risk':hazard_cost*=1.5;historical_hazard_cost*=1.5;unknown_smoke_cost*=1.5;unknown_heat_cost*=1.5
        if priority=='explore':novelty*=1.5
        if priority=='patience':impatience*=1.5
        if priority=='experience':remembered*=1.5
        if priority=='follow':following_bonus*=1.5
        walking_cost=option['walking_s']*(1.5 if priority=='time' else 1)
        score=walking_cost+crowd_cost+hazard_cost+historical_hazard_cost+uncertainty+unknown_smoke_cost+unknown_heat_cost+impatience+remembered+revisit-novelty-upward_bonus-bearing_bonus-following_bonus
        rows.append({'target_id':option['id'],'score':round(score,4),'walking_s':option['walking_s'],
                     'crowd_cost':round(crowd_cost,3),'hazard_cost':round(hazard_cost,3),'uncertainty_cost':uncertainty,
                     'historical_hazard_cost':round(historical_hazard_cost,3),
                     'unknown_smoke_cost':round(unknown_smoke_cost,3),
                     'unknown_heat_cost':round(unknown_heat_cost,3),
                     'own_wait_cost':impatience,'memory_cost':remembered,'exploration_bonus':novelty,
                     'revisit_cost':revisit,'upward_affordance_bonus':upward_bonus,
                     'walking_cost':walking_cost,'remembered_bearing_bonus':bearing_bonus,
                     'following_bonus':round(following_bonus,3),
                     'knowledge_observation_ids':option['observation_ids']})
    if not rows:return None,rows
    current=observation['current_target']
    if choice['movement'] in {'wait','overtake'} and any(r['target_id']==current for r in rows):target=current
    else:target=min(rows,key=lambda r:(r['score'],r['target_id']!=current,r['target_id']))['target_id']
    from persona_evac.integration.navigation_progress import gate_choice
    stable=gate_choice(observation,rows,target)
    if stable!=target:
        for row in rows:row['route_commitment_held']=row['target_id']==stable
    target=stable
    return target,rows
