"""계산 종료 후 전역 물리 형상의 연결을 검사한다. 개인 판단에는 전달하지 않는다."""
from shapely.geometry import Point
from shapely.ops import unary_union
from persona_evac.integration.fire_navigation import FireBarriers
from persona_evac.integration.fire_scenarios import stair_fire_closure


def polygons(geometry):
    return [p for p in getattr(geometry,'geoms',[geometry]) if p.geom_type=='Polygon' and not p.is_empty]


class FireConnectivityAudit:
    def __init__(self,config,areas,stairs,nodes,radius=.22):
        self.config=config;self.areas=areas;self.stairs=stairs;self.nodes=nodes;self.radius=radius
        self.barriers=FireBarriers(config);self.cache={}

    def classify(self,area,floor,pos,now):
        active=self.barriers.active(floor,now)
        if not active:return None
        closed=tuple(sorted(sid for sid in self.stairs if stair_fire_closure(self.config,sid,now)))
        key=(area,floor,tuple(sid for sid,_ in active),closed)
        if key not in self.cache:
            center=self.areas[area]['geometry'].buffer(-self.radius)
            fire=unary_union([g for _,g in active])
            free=center.difference(fire.buffer(self.radius))
            entries=[]
            for sid,s in self.stairs.items():
                node=self.nodes[s['from_node']]
                if node.get('area')!=area or node['floor']!=floor:continue
                if sid in closed:continue
                lanes=self.areas[area].get('lanes',{}).get(sid,())
                points=[tuple(lane[2]) for lane in lanes] or [(node['x'],node['y'])]
                entries.extend((sid,Point(p)) for p in points)
            self.cache[key]=(polygons(center),polygons(free),fire,entries)
        before,after,fire,entries=self.cache[key];point=Point(pos)
        report={'source':'post_simulation_physical_geometry','provided_to_person':False,
                'area':area,'floor':floor,'body_radius_m':self.radius,
                'active_stages':[sid for sid,_ in active]}
        if fire.distance(point)<self.radius-1e-6:return {**report,'status':'body_intersects_active_fire'}
        def component(parts):return min(parts,key=lambda p:p.distance(point)) if parts else None
        original=component(before);current=component(after)
        if original is None or current is None or current.distance(point)>.05:
            return {**report,'status':'outside_resolved_body_space'}
        # 계단 입구 띠의 평지 쪽 여유(15cm) 안에서 연결되는 경우도 허용한다.
        reachable=sorted({sid for sid,p in entries if current.distance(p)<=.15})
        baseline=sorted({sid for sid,p in entries if original.distance(p)<=.15})
        status='connected_to_open_portal' if reachable else 'isolated_by_active_fire' if baseline else 'no_open_portal_in_body_component'
        return {**report,'status':status,'reachable_open_portals':reachable,
                'portals_without_fire_barriers':baseline,'component_area_m2':current.area,
                'component_bounds':list(current.bounds)}
