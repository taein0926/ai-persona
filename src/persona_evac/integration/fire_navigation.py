"""지정 화원의 보행 차단과 개인이 실제 본 화원 영역의 경로 회피."""
import math
from shapely.geometry import Point, LineString, box
from shapely.ops import unary_union, nearest_points


class FireBarriers:
    # 후속 보행자가 화원 밖으로 나올 공간을 남기는 국소 이동 여유다.
    # 열·복사 위험을 평가한 안전거리가 아니라 실험용 보행 규칙이다.
    RETREAT_CLEARANCE_M=1.10
    def __init__(self, config=None):
        fire=(config or {}).get('fire',{})
        self.offset=fire.get('evacuation_start_s',0)
        stages=fire.get('stages') or ([{'id':'initial','rect':fire['rect'],'start_s':0}] if fire.get('rect') else [])
        self.stages=[]
        self.exclusions=[]
        for zone in (config or {}).get('navigation',{}).get('fire_retreat_exclusions',[]):
            x,y,w,h=zone['rect']
            self.exclusions.append({**zone,'geometry':box(x,y,x+w,y+h)})
        for i,s in enumerate(stages):
            x,y,w,h=s['rect']
            self.stages.append((s.get('id',str(i)),s.get('floor',fire.get('floor','B2')),
                                s.get('start_s',0),box(x,y,x+w,y+h)))

    def active(self,floor,now):
        return [(sid,geom) for sid,f,start,geom in self.stages if f==floor and now+self.offset>=start]

    def limit_speed(self,r,now,dt,speed,radius=.22):
        """한 스텝의 최대 이동 거리로 신규 신체 진입을 막는다. 발밑 발생은 탈출 허용."""
        seen=r.setdefault('activated_fire_zones',set());escape=r.setdefault('fire_escape_zones',set())
        active=self.active(r['floor'],now)
        active+= [('navigation:'+z['id'],z['geometry']) for z in self.exclusions if z['floor']==r['floor'] and z['area']==r.get('area')]
        if not active:return speed
        p=Point(r['pos'])
        for sid,geom in active:
            key=(r['floor'],sid)
            distance=geom.distance(p)
            if key not in seen:
                seen.add(key)
                if distance<radius+.002:escape.add(key)
            if key in escape:
                if distance>=radius+.004:escape.remove(key)
                else:continue
            # 남은 실제 몸 여유의 절반만 한 스텝에 쓴다. 경계에서 우회·후퇴할
            # 작은 여유를 남겨 속도 0의 흡수 상태가 생기지 않게 한다.
            speed=min(speed,max(0.,distance-radius)*.5/dt)
        return speed

    def flat_route_allowed(self,area,floor,start,end,radius=.22):
        for zone in self.exclusions:
            if zone['area']!=area or zone['floor']!=floor:continue
            blocked=zone['geometry'].buffer(radius)
            line=LineString([start,end]) if tuple(start)!=tuple(end) else Point(start)
            if not blocked.intersects(line):continue
            # 이미 안에 있던 사람은 입구 쪽으로 돌아온다. 외부에서 새로 들어가지는 않는다.
            if not blocked.covers(Point(start)):return False
            if math.dist(end,zone['exit_towards'])>=math.dist(start,zone['exit_towards'])-1e-6:return False
        return True

    def observed(self,sensor,r,now,known=None):
        """보이는 50cm 표본만 반환한다. 보지 못한 화원 위치는 개인에게 넘기지 않는다."""
        pieces=[]
        for _,geom in self.active(r['floor'],now):
            if geom.distance(Point(r['pos']))>6:continue
            x0,y0,x1,y1=geom.bounds
            for ix in range(math.floor(x0*2),math.ceil(x1*2)):
                for iy in range(math.floor(y0*2),math.ceil(y1*2)):
                    cell=geom.intersection(box(ix/2,iy/2,(ix+1)/2,(iy+1)/2))
                    if known is not None and known.covers(cell):continue
                    q=cell.representative_point()
                    if sensor.visible(r['area'],r['floor'],r['pos'],(q.x,q.y),now):pieces.append(cell)
        return unary_union(pieces)

    def escape_goal(self,sensor,r,now,geometry,radius=.22,*,observed=None,route_unavailable=False):
        zones=unary_union([g for _,g in self.active(r['floor'],now)])
        p=Point(r['pos']);distance=zones.distance(p)
        retreat=r.get('fire_retreat')
        context=r.get('fire_retreat_context')
        same_context=bool(context and context['area']==r['area'] and context['floor']==r['floor'])
        if not zones.is_empty and distance>=self.RETREAT_CLEARANCE_M-.03 and route_unavailable and same_context:
            # 앞서 자신이 후퇴했던 방향과 위치만 기억해 다음 관측 구간을 찾는다.
            # 보지 못한 먼 화원이나 출구를 경로 정보로 제공하지 않는다.
            heading=math.atan2(context['direction'][1],context['direction'][0])
            origin=context['origin']
            wall=geometry.boundary.distance(p)
            for step in (.75,.4,.2):
                for turn in (0.,math.pi/8,-math.pi/8,math.pi/4,-math.pi/4,math.pi/2,-math.pi/2,
                             math.pi*.75,-math.pi*.75,math.pi):
                    q=(r['pos'][0]+step*math.cos(heading+turn),r['pos'][1]+step*math.sin(heading+turn))
                    line=LineString([r['pos'],q])
                    if math.dist(q,origin)<=math.dist(r['pos'],origin)+.02:
                        if wall>=radius+.015 or geometry.boundary.distance(Point(q))<radius+.02:continue
                    if not self._retreat_segment_clear(geometry,r['pos'],q,radius):continue
                    if not self.flat_route_allowed(r['area'],r['floor'],r['pos'],q,radius):continue
                    if observed is not None and observed.buffer(radius).intersects(line):continue
                    visible=self._visible_retreat_goal(sensor,r,now,q)
                    if visible is not None:return visible
            return None
        continuing=bool((retreat and retreat['area']==r['area'] and retreat['floor']==r['floor'])
                        or r.get('fire_escape_goal') or r.get('fire_retreat_pending'))
        blocked_near_seen_fire=(route_unavailable and observed is not None and not observed.is_empty
                                and observed.distance(p)<self.RETREAT_CLEARANCE_M)
        if (zones.is_empty or (distance>=self.RETREAT_CLEARANCE_M-.03 and not (continuing and route_unavailable))
                or (not continuing and not blocked_near_seen_fire and distance>=radius+.03)):
            r.pop('fire_retreat',None)
            return None
        # 몸이 나온 직후 일반 경로로 돌아가면 경로를 관측하지 못한 선두가
        # 멈춰 후속 보행자를 화원에 가둔다. 충분히 떨어질 때까지 후퇴한다.
        clearance=max(self.RETREAT_CLEARANCE_M,retreat.get('clearance',0.) if retreat and continuing else 0.)
        if route_unavailable and continuing and distance>=clearance-.03:
            # 일반 경로가 아직 없으면 고정 거리에서 멈추지 않고, 현재 보이는
            # 바깥 방향으로 한 구간 더 탐색한다. 먼 출구 위치를 알려주지 않는다.
            clearance=distance+.75
        forbidden=zones.buffer(clearance,join_style=2)
        body_barrier=zones.buffer(radius+.001)
        def admissible(q):
            line=LineString([r['pos'],q])
            return (self._retreat_segment_clear(geometry,r['pos'],q,radius) and not forbidden.contains(Point(q))
                    and self.flat_route_allowed(r['area'],r['floor'],r['pos'],q,radius)
                    and (distance<=radius+.001 or not body_barrier.intersects(line)))
        goal=retreat.get('goal') if continuing and retreat else None
        if goal is not None and not admissible(goal):goal=None
        nearest=nearest_points(p,forbidden.boundary)[1]
        candidates=[(nearest.x,nearest.y)]
        for i in range(32):
            angle=i*math.tau/32
            for d in (.3,.6,1.2,2.4,4.5):
                q=(r['pos'][0]+d*math.cos(angle),r['pos'][1]+d*math.sin(angle))
                if not forbidden.contains(Point(q)):
                    candidates.append(q);break
        if goal is None:
            valid=[q for q in candidates if admissible(q)]
            if not valid:return None
            goal=min(valid,key=lambda q:math.dist(r['pos'],q))
        r['fire_retreat']={'area':r['area'],'floor':r['floor'],'goal':goal,'clearance':clearance}
        return self._visible_retreat_goal(sensor,r,now,goal)

    @staticmethod
    def _retreat_segment_clear(geometry,start,end,radius):
        line=LineString([start,end])
        if geometry.covers(line.buffer(radius)):return True
        wall=geometry.boundary.distance(Point(start))
        if wall>=radius or not geometry.covers(Point(start)):return False
        # 엔진의 벽 접촉에서 이미 생긴 수 mm의 여유 부족 때문에 모든 복구
        # 방향을 거절하지 않는다. 첫 이동부터 벽과의 간격이 늘어나는 경우만 허용한다.
        if geometry.boundary.distance(Point(end))<radius+.02:return False
        previous=wall
        for fraction in (.1,.25,.5,.75,1.):
            q=tuple(start[i]+fraction*(end[i]-start[i]) for i in (0,1))
            gap=geometry.boundary.distance(Point(q))
            if gap<previous+.001:return False
            previous=gap
        return geometry.covers(line.buffer(max(0.,wall-1e-5)))

    @staticmethod
    def _visible_retreat_goal(sensor,r,now,goal):
        if sensor.visible(r['area'],r['floor'],r['pos'],goal,now):return goal
        # 먼 후퇴 목표가 연기에 가려져도 현재 보이는 짧은 구간을 진행한다.
        low,high=0.,1.
        for _ in range(12):
            fraction=(low+high)/2
            q=tuple(r['pos'][i]+fraction*(goal[i]-r['pos'][i]) for i in (0,1))
            if sensor.visible(r['area'],r['floor'],r['pos'],q,now):low=fraction
            else:high=fraction
        q=tuple(r['pos'][i]+low*(goal[i]-r['pos'][i]) for i in (0,1))
        if math.dist(r['pos'],q)>.04 and sensor.visible(r['area'],r['floor'],r['pos'],q,now):return q
        return None
