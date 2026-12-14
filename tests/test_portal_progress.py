from types import SimpleNamespace

import pytest

from persona_evac.integration.private_agents import PrivateController


@pytest.mark.parametrize('phase',['walking','queueing'])
def test_pre_entry_stall_is_remembered_even_when_yield_restarts_stall_clock(phase):
    c=PrivateController.__new__(PrivateController)
    c.minds={42:SimpleNamespace(failed_lanes={})}
    r={'agent':{'agent_id':42},'target':'A_W','entry_lane':5,'phase':phase,
       'goal_is_portal':True,'pos':(.47,0.),'goal':(0.,0.)}
    for t in range(11):
        r['stall_since']=t
        c.record_portal_progress(r,t)
    assert c.minds[42].failed_lanes=={('A_W',5):2}
    assert [f['time_s'] for f in r['agent']['portal_approach_failures']]==[5,10]


@pytest.mark.parametrize('reason',['movement','intentional_wait','visibility','different_lane'])
def test_progress_or_non_entry_wait_does_not_create_false_lane_failure(reason):
    c=PrivateController.__new__(PrivateController)
    c.minds={42:SimpleNamespace(failed_lanes={})}
    r={'agent':{'agent_id':42},'target':'A_W','entry_lane':5,'phase':'walking',
       'goal_is_portal':True,'pos':(.47,0.),'goal':(0.,0.)}
    c.record_portal_progress(r,0)
    if reason=='movement':r['pos']=(.1,0.)
    elif reason=='intentional_wait':r['phase']='waiting'
    elif reason=='visibility':r['movement_block_reason']='visibility'
    else:r['entry_lane']=4
    c.record_portal_progress(r,5)
    assert not c.minds[42].failed_lanes


def test_retreat_and_return_do_not_erase_time_without_portal_progress():
    c=PrivateController.__new__(PrivateController)
    c.minds={51:SimpleNamespace(failed_lanes={})}
    r={'agent':{'agent_id':51},'target':'G13','entry_lane':0,'phase':'walking',
       'goal_is_portal':True,'pos':(.8,0.),'goal':(0.,0.)}
    for t in range(13):
        r['pos']=(.8 if t%2==0 else 1.3,0.)
        c.record_portal_progress(r,t)
    assert r['portal_delay']['progress_at']==0
    r['pos']=(.4,0.)
    c.record_portal_progress(r,13)
    assert r['portal_delay']['progress_at']==13
