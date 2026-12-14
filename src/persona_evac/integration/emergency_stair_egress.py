"""발밑에 생긴 화원에서 계단 위로 빠져나오는 예외. 새로운 화원 횡단은 금지한다."""
import math
from shapely.geometry import Point,LineString
from persona_evac.integration.fire_navigation import FireBarriers
from persona_evac.integration.station_connectors import PreparedPath
from persona_evac.integration.fire_scenarios import stair_fire_closure


def emergency_stair_route(config,stair,pos,now,radius=.22):
    if not config.get('navigation',{}).get('emergency_stair_egress') or stair.get('kind')!='stairs':return None
    node=config['nodes'][stair['from_node']]
    active=FireBarriers(config).active(node['floor'],now)
    if not active or not any(g.distance(Point(pos))<radius+.002 for _,g in active):return None
    candidates=[]
    for branch,path in enumerate(stair.get('native_paths',[])):
        a,b=path[:2];dx,dy=b[0]-a[0],b[1]-a[1];flat=math.hypot(dx,dy);ux,uy=dx/flat,dy/flat
        u=(pos[0]-a[0])*ux+(pos[1]-a[1])*uy
        lateral=-(pos[0]-a[0])*uy+(pos[1]-a[1])*ux
        half=stair['native_branch_width_m']/2-radius-.001
        if not -1.8<=u<=.15 or abs(lateral)>half+.6:continue
        lateral=max(-half,min(half,lateral))
        mouth=(a[0]-uy*lateral,a[1]+ux*lateral)
        at_entry=abs(u)<=.15 and abs(-(pos[0]-a[0])*uy+(pos[1]-a[1])*ux)<=half
        start=pos if at_entry else mouth
        prepared=PreparedPath(path)
        upper=prepared.position(.95,lateral)
        if upper[2]<=a[2]+.05:continue
        points=[tuple(pos),tuple(start),tuple(upper[:2])]
        valid=True
        for _,g in active:
            blocked=g.buffer(radius)
            start_point=Point(pos)
            if not blocked.covers(start_point):
                if blocked.intersects(LineString(points)):valid=False;break
            else:
                # 화원 안쪽으로 더 들어가지 않고 이미 접촉한 화원 밖으로 나올 때만 허용한다.
                depth=blocked.boundary.distance(start_point)
                if blocked.covers(Point(upper[:2])):valid=False;break
                for p,q in zip(points,points[1:]):
                    for i in range(1,9):
                        sample=Point(p[0]+i/8*(q[0]-p[0]),p[1]+i/8*(q[1]-p[1]))
                        if blocked.covers(sample) and blocked.boundary.distance(sample)>depth+.03:valid=False;break
                    if not valid:break
            if not valid:break
        if not valid:continue
        lanes=[(i,spec) for i,spec in enumerate(stair['native_lane_specs']) if spec['branch']==branch]
        lane=min(lanes,key=lambda row:abs(row[1]['offset']-lateral))[0]
        candidates.append({'lane':lane,'mouth':mouth,'at_entry':at_entry,'distance_m':math.dist(pos,mouth)})
    return min(candidates,key=lambda row:row['distance_m']) if candidates else None


def eligible_fire_stair_waiters(config,sid,stair,waiting,now):
    if not stair_fire_closure(config,sid,now):return waiting
    return [r for r in waiting if (route:=emergency_stair_route(config,stair,r['pos'],now))
            and route['at_entry'] and route['lane']==r['entry_lane']]
