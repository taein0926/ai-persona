"""격자에 맞지 않는 좁은 통로의, 현재 직접 관측 가능한 몸 중심 경로."""
import math

import jupedsim as jps
from shapely.geometry import Point,LineString
from shapely.ops import nearest_points


class ObservedLocalRoutes:
    def __init__(self,geometry,radius=.22):
        self.geometry=geometry
        self.radius=radius
        # 실제 몸 반경에 1mm만 더한다. 좁은 통로를 별도의 큰 여유로 닫지 않는다.
        centers=geometry.buffer(-radius-.001)
        self.parts=[p for p in getattr(centers,'geoms',[centers]) if p.geom_type=='Polygon' and not p.is_empty]
        self.engines={}

    def paths(self,pos,visible,fire_clear):
        if not self.parts:return []
        point=Point(pos);index=min(range(len(self.parts)),key=lambda i:self.parts[i].distance(point))
        part=self.parts[index]
        anchor=tuple(nearest_points(part,point)[0].coords)[0]
        if math.dist(anchor,pos)>.05:return []
        if index not in self.engines:self.engines[index]=jps.RoutingEngine(part)
        engine=self.engines[index];out=[];ends=[]
        initial_clearance=max(0,min(self.radius,self.geometry.boundary.distance(point)-1e-5))
        for distance in (2.,1.):
            for direction in range(16):
                angle=direction*math.tau/16
                probe=Point(pos[0]+distance*math.cos(angle),pos[1]+distance*math.sin(angle))
                end=tuple(nearest_points(part,probe)[0].coords)[0]
                # 벽에 막혀 멀리 못 가는 투영점을 새 탐색 방향으로 만들지 않는다.
                # 좁은 통로의 미세한 중심선 보정만 허용한다.
                if math.dist(end,tuple(probe.coords)[0])>.25:continue
                if math.dist(pos,end)<.6 or any(math.dist(end,q)<.15 for q in ends):continue
                try:route=[tuple(p) for p in engine.compute_waypoints(anchor,end)]
                except RuntimeError:continue
                points=[tuple(pos)]+[p for p in route if math.dist(p,pos)>1e-7]
                if sum(math.dist(a,b) for a,b in zip(points,points[1:]))>3.:continue
                valid=True
                for n,(a,b) in enumerate(zip(points,points[1:])):
                    line=LineString([a,b]);clearance=initial_clearance if n==0 else self.radius
                    if not self.geometry.covers(line.buffer(clearance)) or not fire_clear(a,b):valid=False;break
                    # 모든 구간을 현재 관측 위치에서 본다. 모서리 뒤편은 추가하지 않는다.
                    samples=max(1,math.ceil(math.dist(a,b)/.2))
                    if any(not visible(tuple(a[i]+fraction/samples*(b[i]-a[i]) for i in (0,1))) for fraction in range(samples+1)):
                        valid=False;break
                if valid:out.append(points);ends.append(end)
        return out
