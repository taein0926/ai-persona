"""개인이 관측·이동한 공간만으로 탐색 진전과 개찰구 선택 유지를 판단한다."""
from collections import defaultdict,deque
import math

SMOKE={'clear':0,'light':1,'dense':2,'opaque':3}
HEAT={'normal':0,'unknown':0,'warm':1,'hot':3}


def risk_rank(hazard):
    h=hazard or {};smoke=SMOKE.get(h.get('smoke'),0);heat=HEAT.get(h.get('heat'),0)
    return (max(smoke,heat),heat,smoke)


def hazard_worsened(old,current):
    old=old or {};h=current or {}
    return (h.get('smoke') in SMOKE and old.get('smoke') in SMOKE and SMOKE[h['smoke']]>SMOKE[old['smoke']] or
            h.get('heat') in HEAT and old.get('heat') not in {None,'unknown'} and HEAT[h['heat']]>HEAT[old['heat']])


def gate_choice(observation,rows,preferred):
    """점수 차이가 작으면 진행 중인 개찰구를 유지한다. 새 위험·막힘은 즉시 해제한다."""
    context=observation.get('route_commitment') or {}
    current=observation.get('current_target');options={o['id']:o for o in observation['options']}
    if context.get('target')!=current or options.get(current,{}).get('kind')!='fare_gate':return preferred
    if options.get(preferred,{}).get('kind')!='fare_gate':return preferred
    if preferred==current:return preferred
    now=observation['time_s'];option=options[current]
    if context.get('blocked') or now-context.get('progress_at_s',now)>=8:return preferred
    if option.get('state_is_current'):
        h=option.get('hazard') or {};old=context.get('hazard') or {}
        worsened=context.get('risk_worsened') or hazard_worsened(old,h)
        alternative=options[preferred]
        if (worsened and alternative.get('state_is_current') and
                risk_rank(alternative.get('hazard'))<risk_rank(h) and
                (alternative.get('hazard') or {}).get('heat') not in {None,'unknown'}):return preferred
    scores={row['target_id']:row['score'] for row in rows}
    if current not in scores:return preferred
    gain=scores[current]-scores[preferred]
    # 실측 값이 아닌 실험용 안정화 조건: 최초 4초, 이후 3초 미만의 점수 차이.
    if now-context.get('since_s',now)<4 or gain<3:return current
    return preferred


class ExplorationProgress:
    def __init__(self):
        self.tiles=defaultdict(set);self.landmarks=defaultdict(set);self.epochs=defaultdict(int)
        self.trail=deque();self.cycle_epochs={}
        self.last_positions={};self.walked=defaultdict(float)
        self.epoch_walk_points=defaultdict(list)

    @staticmethod
    def tile(point):return (math.floor(point[0]/2),math.floor(point[1]/2))

    def reveal(self,area,points,landmarks):
        tiles={self.tile(p) for p in points};new=tiles-self.tiles[area]
        names=set(landmarks);fresh=names-self.landmarks[area]
        self.tiles[area].update(tiles);self.landmarks[area].update(names)
        if new or fresh:
            self.epochs[area]+=1;self.cycle_epochs.pop(area,None)
            self.epoch_walk_points[area]=[]
        return new,fresh

    def observe(self,area,points,landmarks,now,pos,walked):
        if walked is None:
            if area in self.last_positions:self.walked[area]+=math.dist(pos,self.last_positions[area])
            walked=self.walked[area]
        self.last_positions[area]=tuple(pos)
        new,fresh=self.reveal(area,points,landmarks)
        points=self.epoch_walk_points[area]
        if not points or math.dist(points[-1],pos)>=.5:points.append(tuple(pos))
        epoch=self.epochs[area];detected=False
        while self.trail and now-self.trail[0][0]>120:self.trail.popleft()
        for t,a,p,d,e in self.trail:
            if a==area and e==epoch and now-t>=30 and walked-d>=20 and math.dist(pos,p)<=2:
                if self.cycle_epochs.get(area)!=epoch:detected=True
                self.cycle_epochs[area]=epoch;break
        self.trail.append((now,area,tuple(pos),walked,epoch))
        return {'new_regions':len(new),'new_landmarks':len(fresh),'cycle_detected':detected,'epoch':epoch}

    def allows_frontier(self,area,point):
        epoch=self.epochs[area]
        if self.cycle_epochs.get(area)!=epoch:return True
        return not any(math.dist(point,p)<=1.5 for p in self.epoch_walk_points[area])

    def newly_visible(self,area,point):return self.tile(point) not in self.tiles[area]
