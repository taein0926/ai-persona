"""관측 해상도와 실제 도달 기억이 탐색 선택에 미치는 영향을 검사한다."""
from persona_evac.integration.personal_space import PersonalSpace


def space_with_two_resolutions():
    space=PersonalSpace({'uuid':'resolution'})
    m=space.map_for('A');m['adaptive']=True
    m['cells']={(0.,0.),(.25,0.),(1.,0.),(2.,0.)}
    m['fine_cells']={(0.,0.),(.25,0.)}
    m['edges']={(0.,0.):{(.25,0.):.5,(1.,0.):2.},(1.,0.):{(2.,0.):2.}}
    space.current_origin_links=[(0.,0.)]
    return space


def test_coarse_samples_do_not_become_false_fine_frontiers():
    space=space_with_two_resolutions()
    choices=space.options('A',(0.,0.),1.,20.)
    assert choices and all(tuple(p['position'])==(.5,0.) for p in choices)


def test_sensor_refreshes_do_not_count_as_repeated_frontier_arrivals():
    space=space_with_two_resolutions()
    before=space.options('A',(0.,0.),1.,20.)
    space.visits['A',(.25,0.)]=1000
    assert space.options('A',(0.,0.),1.,20.)==before
    for time in (0.,1.,2.):space.mark_frontier_reached('A',(.5,0.),time)
    after=space.options('A',(0.,0.),1.,20.)
    assert after[0]['visited']==3 and before[0]['visited']==0
