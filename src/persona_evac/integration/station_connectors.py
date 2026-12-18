"""Layered JuPedSim connectors. Building a network never advances its clock.

JuPedSim is planar: each stair branch is an unfolded (distance, lateral) walking
domain. Its native positions are mapped onto the surveyed display path in XYZ.
Gate channels have independent capacity-one ownership, retained during spillback.
"""
from copy import deepcopy
from functools import lru_cache
import math

from shapely.geometry import LineString,Point,Polygon,box
from shapely.ops import unary_union

from persona_evac.integration.station_geometry import floor_geometry
from persona_evac.integration.station_layout import view_geometry,stair_path

# 계단 전면의 0.4m 평지 연장과 한 몸 폭을 모두 벗어날 때까지 접촉을 연결한다.
ENTRY_TRANSITION_M=.85
# 반경 15cm 경유점의 가장 이른 완료 위치도 전환 구간 끝(0.85m) 뒤에 둔다.
ENTRY_STRAIGHT_M=ENTRY_TRANSITION_M+.15
# 엔진의 엄격한 반경 초과 검사에 사용하는 수치 여유. 몸 반경은 변경하지 않는다.
ENTRY_GEOMETRY_EPS_M=1e-6
BENT_SEPARATION_M=1e-4


def entry_transition_distance(connector):
    return .7 if connector.get('kind')=='fare_gate' else ENTRY_TRANSITION_M


def path_length(path):
    return sum(math.dist(a,b) for a,b in zip(path,path[1:]))


def path_position(path, distance, lateral=0):
    """Map an unfolded coordinate to a branch, preserving its vertical profile."""
    return PreparedPath(path).position(distance,lateral)


class PreparedPath:
    """Fixed branch geometry; preserve the original arithmetic and segment order."""
    def __init__(self,path):
        self.path=tuple(tuple(p) for p in path)
        self.lengths=tuple(math.dist(a,b) for a,b in zip(self.path,self.path[1:]))
        self.length=sum(self.lengths)
        normals=[]
        for a,b in zip(self.path,self.path[1:]):
            dx,dy=b[0]-a[0],b[1]-a[1];flat=math.hypot(dx,dy)
            normals.append((-dy/flat,dx/flat) if flat else (0,1))
        vertex_normals=[normals[0]]
        for previous,following in zip(normals,normals[1:]):
            denominator=1+sum(a*b for a,b in zip(previous,following))
            vertex_normals.append(tuple((a+b)/denominator for a,b in zip(previous,following)) if denominator>.05 else following)
        vertex_normals.append(normals[-1])
        self.vertex_normals=tuple(vertex_normals)

    def position(self,distance,lateral=0,*,extend_entry=False):
        if extend_entry and distance<0:
            a,b=self.path[:2];length=self.lengths[0]
            return [a[k]+distance*(b[k]-a[k])/length+lateral*(self.vertex_normals[0][k] if k<2 else 0)
                    for k in range(3)]
        distance=max(0,min(distance,self.length))
        for index,(a,b) in enumerate(zip(self.path,self.path[1:])):
            length=self.lengths[index]
            if distance<=length+1e-9:
                t=distance/length if length else 0
                dx,dy=b[0]-a[0],b[1]-a[1]
                nx,ny=[(1-t)*self.vertex_normals[index][k]+t*self.vertex_normals[index+1][k] for k in (0,1)]
                return [a[0]+t*dx+lateral*nx,a[1]+t*dy+lateral*ny,a[2]+t*(b[2]-a[2])]
            distance-=length
        return list(self.path[-1])


class BentPath:
    """수평 회전은 엔진에서도 걷고 높이만 경사 구간에 따라 복원한다."""
    def __init__(self,path):
        self.path=tuple(tuple(p) for p in path)
        self.lengths=tuple(math.dist(a,b) for a,b in zip(self.path,self.path[1:]))
        self.flat_lengths=tuple(math.dist(a[:2],b[:2]) for a,b in zip(self.path,self.path[1:]))
        self.length=sum(self.lengths)
        self.line=LineString([p[:2] for p in self.path])

    def sample(self,xy):
        flat_distance=self.line.project(Point(xy));remaining=flat_distance;distance=0
        for index,(a,b) in enumerate(zip(self.path,self.path[1:])):
            flat=self.flat_lengths[index]
            if remaining<=flat+1e-9 or index==len(self.flat_lengths)-1:
                fraction=max(0,min(1,remaining/flat)) if flat else 0
                progress=(distance+fraction*self.lengths[index])/self.length
                z=a[2]+fraction*(b[2]-a[2])
                return progress,[xy[0],xy[1],z],flat/self.lengths[index]
            remaining-=flat;distance+=self.lengths[index]

    def geometry(self,width):
        start,next_point=self.path[:2];previous,end=self.path[-2:]
        first=self.flat_lengths[0];last=self.flat_lengths[-1]
        a=[start[k]-.6*(next_point[k]-start[k])/first for k in (0,1)]
        b=[end[k]+.6*(end[k]-previous[k])/last for k in (0,1)]
        # 높이가 다른 평행 계단을 2D에 놓을 때 경계가 붙어 지름길이
        # 생기지 않도록 0.1mm 수치 여유를 둔다. 실측 폭 변경이 아니다.
        return LineString([a,*[p[:2] for p in self.path],b]).buffer(width/2-BENT_SEPARATION_M,cap_style=2,join_style=2)


def has_horizontal_turn(path):
    directions=[]
    for a,b in zip(path,path[1:]):
        dx,dy=b[0]-a[0],b[1]-a[1];length=math.hypot(dx,dy)
        if length:directions.append((dx/length,dy/length))
    return any(sum(x*y for x,y in zip(a,b))<1-1e-8 for a,b in zip(directions,directions[1:]))


@lru_cache(maxsize=256)
def _native_branch_domain(path,width):
    """진입 판정과 실제 엔진이 같은 경계를 사용한다. 경계는 경로별로 재사용한다."""
    bent=has_horizontal_turn(path)
    geometry=BentPath(path).geometry(width) if bent else box(-.6,-width/2,path_length(path)+.6,width/2)
    return geometry,geometry.boundary,bent


def native_entry_coordinate(connector,lane,position=None,radius=.22):
    spec=connector['native_lane_specs'][lane];path=connector['native_paths'][spec['branch']]
    geometry,boundary,bent=_native_branch_domain(tuple(tuple(p) for p in path),connector['native_branch_width_m'])
    if position is None:
        entry=tuple(spec['entry'][:2]) if bent else (0.,spec['offset'])
    else:
        if connector.get('kind') not in {'stairs','fare_gate'}:raise ValueError('연속 진입은 계단과 개찰구에만 적용합니다.')
        a,b=path[:2];dx,dy=b[0]-a[0],b[1]-a[1];flat=math.hypot(dx,dy)
        u=((position[0]-a[0])*dx+(position[1]-a[1])*dy)/flat
        lateral=(-(position[0]-a[0])*dy+(position[1]-a[1])*dx)/flat
        lower=-.35 if connector.get('kind')=='fare_gate' else -.15
        if not lower-1e-9<=u<=.15+1e-9 or abs(lateral)>connector['native_branch_width_m']/2-radius:
            raise ValueError('현재 위치가 계단 진입 폭을 벗어났습니다.')
        entry=tuple(position[:2]) if bent else (u*math.dist(a,b)/flat,lateral)
    point=Point(entry)
    if not geometry.contains(point) or boundary.distance(point)<=radius+ENTRY_GEOMETRY_EPS_M:
        raise ValueError('계단 엔진 경계에서 몸 반경만큼 떨어진 뒤 진입해야 합니다.')
    return entry


def compile_network(config):
    """Compile structural openings, solid walls and gate-separated floor areas."""
    nodes=deepcopy(config['nodes']);connectors=deepcopy(config['stairs'])
    from persona_evac.integration.station import resolve_stair
    for s in connectors:resolve_stair(s)
    views=view_geometry(config,1)
    floors={f['id']:f for f in config['floors']}
    geometry={}
    for spec in config['areas']:
        floor=floors[spec['floor']]
        slab=unary_union([Polygon(p['outer'],p['holes']) for p in views[spec['floor']]])
        solid_walls=unary_union([Polygon(w['polygon']) for w in floor.get('walls',[])])
        ramps=[]
        for s in connectors:
            if s.get('kind')!='stairs':continue
            if nodes[s['from_node']]['floor']==spec['floor']:
                role='lower'
            elif nodes[s['to_node']]['floor']==spec['floor']:
                role='upper'
            else:continue
            # 상부 경사면도 층의 평면 보행 공간이 아니다. 이를 남겨 두면
            # 층의 사람이 올라오는 사람의 경로 위를 가로질러 걸을 수 있다.
            flights=[f for f in s.get('flights',[]) if f.get('role')==role]
            if not flights:flights=[{'path_xyz':stair_path(config,s),'width_m':s['width_m']}]
            ramps.extend(LineString([p[:2] for p in f['path_xyz']]).buffer(f['width_m']/2,cap_style=2,join_style=2) for f in flights)
        geometry[spec['id']]=floor_geometry(floor,spec.get('region')).intersection(slab).difference(unary_union([solid_walls,*ramps]))
    specs=deepcopy(config['areas'])
    gates=config.get('fare_gates',[])
    if gates:
        center=gates[0]['center'];normal=gates[0]['normal'];tangent=gates[0]['tangent']
        half=gates[0]['depth_m']/2
        def half_plane(side):
            return Polygon([[center[k]+a*tangent[k]+side*b*normal[k] for k in (0,1)]
                            for a,b in [(-1000,half),(1000,half),(1000,1000),(-1000,1000)]])
        hall=geometry['hall']
        geometry['hall_paid']=hall.intersection(half_plane(-1))
        geometry['hall']=hall.intersection(half_plane(1))
        specs.append({'id':'hall_paid','floor':'B1'})
        for s in connectors:
            dest=nodes[s['to_node']]
            if nodes[s['from_node']]['floor']=='B2' and dest['floor']=='B1':dest['area']='hall_paid'
        for g in gates:
            offset=g['depth_m']/2+.36
            start=[g['center'][k]-offset*g['normal'][k] for k in (0,1)]
            end=[g['center'][k]+offset*g['normal'][k] for k in (0,1)]
            a,b=g['id']+'_in',g['id']+'_out'
            nodes[a]={'floor':'B1','area':'hall_paid','x':start[0],'y':start[1]}
            nodes[b]={'floor':'B1','area':'hall','x':end[0],'y':end[1]}
            connectors.append({'id':g['id'],'kind':'fare_gate','label':'개찰구 '+g['id'],
                'from_node':a,'to_node':b,'width_m':g['width_m'],'speed_mps':1.,
                'length_m':math.dist(start,end),'capacity':1,'parallel_lanes':1,
                'entry_rate_per_s':10.,'travel_time_s':math.dist(start,end),
                'portal_tangent':g['tangent'],'path_xyz':[[*start,4.],[*end,4.]]})
    for s in connectors:
        paths=s.get('branch_paths_xyz') or [stair_path(config,s)]
        if s.get('kind')=='stairs':
            # 상부 인계점은 몸 반경 22cm와 여유 3cm만큼 층 안쪽에 둔다.
            # 너무 멀리 두면 도착점 예약 몸체와 경사면 끝 사이에 빈틈이 생긴다.
            extended=[]
            for path in paths:
                path=deepcopy(path);a,b=path[:2];c,d=path[-2:]
                first=math.hypot(b[0]-a[0],b[1]-a[1]);last=math.hypot(d[0]-c[0],d[1]-c[1])
                extended.append([[a[0]-.4*(b[0]-a[0])/first,a[1]-.4*(b[1]-a[1])/first,a[2]],
                                 *path,[d[0]+.25*(d[0]-c[0])/last,d[1]+.25*(d[1]-c[1])/last,d[2]]])
            paths=extended
        width=s['width_m']/len(paths)
        branch_lanes=max(1,int(width/.60)) if s['kind']!='fare_gate' else 1
        entries=[]
        for branch,path in enumerate(paths):
            prepared=PreparedPath(path)
            for i in range(branch_lanes):
                offset=(i-(branch_lanes-1)/2)*width/branch_lanes
                entries.append({'branch':branch,'offset':offset,
                    'entry':prepared.position(0,offset),
                    'destination':prepared.position(prepared.length,offset)})
        s['parallel_lanes']=len(entries);s['native_lane_specs']=entries
        s['native_paths']=paths;s['native_branch_width_m']=width
        if s.get('kind')=='stairs':
            nodes[s['from_node']].update(x=sum(p['entry'][0] for p in entries)/len(entries),
                                         y=sum(p['entry'][1] for p in entries)/len(entries))
    excluded={}
    from persona_evac.integration.station_dynamics import pedestrian_geometry
    for area,geom in geometry.items():
        geom=pedestrian_geometry(geom);geometry[area]=geom
        parts=[p for p in getattr(geom,'geoms',[geom]) if p.geom_type=='Polygon' and not p.is_empty]
        if len(parts)>1:
            main=max(parts,key=lambda p:p.area)
            excluded[area]=sum(p.area for p in parts if p is not main)
            geometry[area]=main
    return {'nodes':nodes,'connectors':{s['id']:s for s in connectors},
            'area_specs':specs,'geometry':geometry,'excluded_island_areas_m2':excluded}


def connector_landing(connector,nodes,lane,lateral=None):
    spec=connector['native_lane_specs'][lane];path=connector['native_paths'][spec['branch']]
    # Defaults are fixed during network compilation. Return fresh node metadata.
    xyz=spec['destination'] if lateral is None else path_position(path,path_length(path),lateral)
    return {**nodes[connector['to_node']],'x':xyz[0],'y':xyz[1]}


class NativePassage:
    """A real JuPedSim simulation per branch; no timed/FIFO position updates."""
    def __init__(self,connector,simulation_factory,parameter_factory,radius=.22):
        self.connector=connector;self.parameters=parameter_factory;self.radius=radius
        self.branches=[];self.occupants={};self.incapacitated=set()
        self.entry_models={}
        self.landing_released=set()
        for path in connector['native_paths']:
            prepared=PreparedPath(path)
            length=prepared.length;width=connector['native_branch_width_m']
            bent=BentPath(path) if has_horizontal_turn(path) else None
            geometry,_,_=_native_branch_domain(tuple(tuple(p) for p in path),width)
            sim=simulation_factory(geometry)
            self.branches.append({'sim':sim,'path':path,'prepared_path':prepared,'length':length,'stages':{},'bent_path':bent,'prev_positions':{}})
        # Register all exit targets without creating passengers or advancing time.
        import jupedsim as jps
        for lane,spec in enumerate(connector['native_lane_specs']):
            branch=self.branches[spec['branch']]
            final_xy=spec['destination'][:2] if branch.get('bent_path') else (branch['length'],spec['offset'])
            final=branch['sim'].add_waypoint_stage(final_xy,.07)
            hold_distance=max(.25,branch['length']-(.08 if connector.get('kind')=='fare_gate' else 1.))
            hold_xy=branch['prepared_path'].position(hold_distance,spec['offset'])[:2] if branch.get('bent_path') else (hold_distance,spec['offset'])
            hold=branch['sim'].add_waypoint_stage(hold_xy,.07)
            turns=[]
            if branch.get('bent_path'):
                distance=0
                for i in range(1,len(branch['path'])-1):
                    distance+=branch['prepared_path'].lengths[i-1]
                    a,b,c=branch['path'][i-1:i+2]
                    before=(b[0]-a[0],b[1]-a[1]);after=(c[0]-b[0],c[1]-b[1])
                    if sum(x*y for x,y in zip(before,after))<math.hypot(*before)*math.hypot(*after)*(1-1e-8):
                        xy=branch['prepared_path'].position(distance,spec['offset'])[:2]
                        # A turn is an area to pass through, not a tiny point
                        # that competing bodies must both touch. The actual
                        # corridor walls still constrain every engine step.
                        turns.append(branch['sim'].add_waypoint_stage(xy,self.radius+.08))
            def journey_to(target):
                stages=[*turns,target];journey=jps.JourneyDescription(stages)
                for a,b in zip(stages,stages[1:]):journey.set_transition_for_stage(a,jps.Transition.create_fixed_transition(b))
                return branch['sim'].add_journey(journey)
            final_journey=journey_to(final);hold_journey=journey_to(hold)
            branch['stages'][lane]=(hold_journey,turns[0] if turns else hold)
            branch.setdefault('entry_tail_stages',{})[lane]=[*turns,hold]
            branch.setdefault('turn_stages',{})[lane]=set(turns)
            branch.setdefault('final_stages',{})[lane]=(final_journey,final)

    def entry_coordinate(self,lane,position=None):
        return native_entry_coordinate(self.connector,lane,position,self.radius)

    def can_enter(self,lane,position=None):
        if len(self.occupants)>=self.connector['capacity']:return False
        spec=self.connector['native_lane_specs'][lane];branch=self.branches[spec['branch']]
        try:entry=self.entry_coordinate(lane,position)
        except ValueError:return False
        gap=2*self.radius+(.001 if position is not None else .08)
        if position is not None:
            if branch.get('bent_path'):
                a,b=branch['path'][:2];dx,dy=b[0]-a[0],b[1]-a[1];flat=math.hypot(dx,dy)
                lateral=(-(position[0]-a[0])*dy+(position[1]-a[1])*dx)/flat
                end=tuple(branch['prepared_path'].position(ENTRY_TRANSITION_M,lateral)[:2])
            else:end=(entry[0]+ENTRY_TRANSITION_M,entry[1])
            corridor=LineString([entry,end])
            if any(corridor.distance(Point(a.position))<gap for a in branch['sim'].agents()):return False
        prev = branch.get('prev_positions', {})
        for a in branch['sim'].agents():
            if math.dist(entry, a.position) < gap:
                return False
            prev_pos = prev.get(a.id)
            if prev_pos is not None and math.dist(entry, prev_pos) < 2 * self.radius + 1e-6:
                return False
        return True

    def enter(self,agent_id,lane,speed,position=None):
        if agent_id in self.occupants or not self.can_enter(lane,position):return False
        spec=self.connector['native_lane_specs'][lane];branch=self.branches[spec['branch']]
        journey,stage=branch['stages'][lane]
        entry=self.entry_coordinate(lane,position)
        if position is not None:
            # 평지와 접하는 첫 구간에서는 현재의 측면 위치를 유지한다.
            # 지정 레인의 중앙으로 즉시 조향하면 옆의 평지 몸체 쪽으로 기운다.
            if branch.get('bent_path'):
                a,b=branch['path'][:2];dx,dy=b[0]-a[0],b[1]-a[1];flat=math.hypot(dx,dy)
                lateral=(-(position[0]-a[0])*dy+(position[1]-a[1])*dx)/flat
                apron=branch['prepared_path'].position(ENTRY_STRAIGHT_M,lateral)[:2]
            else:apron=((.8 if self.connector.get('kind')=='fare_gate' else ENTRY_STRAIGHT_M),entry[1])
            import jupedsim as jps
            first=branch['sim'].add_waypoint_stage(apron,.15)
            stages=[first,*branch['entry_tail_stages'][lane]]
            route=jps.JourneyDescription(stages)
            for a,b in zip(stages,stages[1:]):route.set_transition_for_stage(a,jps.Transition.create_fixed_transition(b))
            journey=branch['sim'].add_journey(route);stage=first
        try:
            jid=branch['sim'].add_agent(self.parameters(entry,journey,stage,speed))
        except RuntimeError as exc:
            if 'Model constraint violation' in str(exc):
                return False
            raise
        self.occupants[agent_id]=(lane,jid)
        if position is not None:
            model=branch['sim'].agent(jid).model
            self.entry_models[agent_id]=(model.strength_neighbor_repulsion,model.wall_buffer_distance,model.reaction_time)
            model.strength_neighbor_repulsion=0.;model.wall_buffer_distance=0.;model.reaction_time=.05
        return True

    def release_landing(self,agent_id):
        """Allow the final metre only after the receiving floor is reserved."""
        if agent_id in self.incapacitated:return
        if self.connector.get('kind')=='fare_gate' and agent_id in self.entry_models:
            lane,_=self.occupants[agent_id]
            branch=self.branches[self.connector['native_lane_specs'][lane]['branch']]
            if self.sample(agent_id)[0]*branch['length']<entry_transition_distance(self.connector):return
        self.landing_released.add(agent_id)
        lane,jid=self.occupants[agent_id];spec=self.connector['native_lane_specs'][lane]
        branch=self.branches[spec['branch']];journey,stage=branch['final_stages'][lane]
        current=branch['sim'].agent(jid).stage_id
        if current in branch.get('turn_stages',{}).get(lane,set()):stage=current
        branch['sim'].switch_agent_journey(jid,journey,stage)

    def sample(self,agent_id):
        lane,jid=self.occupants[agent_id];spec=self.connector['native_lane_specs'][lane]
        branch=self.branches[spec['branch']]
        if branch.get('bent_path'):
            xy=branch['sim'].agent(jid).position
            progress,xyz,_=branch['bent_path'].sample(xy)
            center=branch['prepared_path'].position(progress*branch['length'],0)
            normal=branch['prepared_path'].position(progress*branch['length'],1)
            axis=[normal[i]-center[i] for i in (0,1)]
            lateral=sum((xy[i]-center[i])*axis[i] for i in (0,1))/sum(v*v for v in axis)
            return progress,lateral,xyz
        s,lateral=branch['sim'].agent(jid).position
        progress=max(0,min(1,s/branch['length']))
        xyz=branch['prepared_path'].position(s,lateral,extend_entry=True)
        return progress,lateral,xyz

    def engine_position(self,agent_id):
        lane,jid=self.occupants[agent_id]
        branch=self.branches[self.connector['native_lane_specs'][lane]['branch']]
        return list(branch['sim'].agent(jid).position)

    def ready(self,agent_id):
        if agent_id in self.incapacitated:return False
        lane,jid=self.occupants[agent_id];spec=self.connector['native_lane_specs'][lane]
        branch=self.branches[spec['branch']];length=branch['length']
        if branch.get('bent_path'):
            return math.dist(branch['sim'].agent(jid).position,spec['destination'][:2])<=.09
        s,lateral=branch['sim'].agent(jid).position
        progress=max(0,min(1,s/length))
        return math.hypot((1-progress)*length,lateral-spec['offset'])<=.09

    def release(self,agent_id):
        self.landing_released.discard(agent_id)
        self.incapacitated.discard(agent_id)
        self.entry_models.pop(agent_id,None)
        lane,jid=self.occupants.pop(agent_id)
        branch=self.branches[self.connector['native_lane_specs'][lane]['branch']]
        branch['sim'].mark_agent_for_removal(jid)

    def incapacitate(self,agent_id):
        self.incapacitated.add(agent_id)
        lane,jid=self.occupants[agent_id]
        branch=self.branches[self.connector['native_lane_specs'][lane]['branch']]
        branch['sim'].agent(jid).model.desired_speed=0.

    def advance(self,speed_factor=1):
        for aid,values in list(self.entry_models.items()):
            lane,jid=self.occupants[aid];branch=self.branches[self.connector['native_lane_specs'][lane]['branch']]
            if self.sample(aid)[0]*branch['length']>=entry_transition_distance(self.connector):
                model=branch['sim'].agent(jid).model
                model.strength_neighbor_repulsion,model.wall_buffer_distance,model.reaction_time=values
                self.entry_models.pop(aid)
        stopped={(self.connector['native_lane_specs'][self.occupants[aid][0]]['branch'],self.occupants[aid][1])
                 for aid in self.incapacitated}
        for index,branch in enumerate(self.branches):
            for actor in branch['sim'].agents():
                if (index,actor.id) in stopped:
                    actor.model.desired_speed=0.
                    continue
                slope=branch['bent_path'].sample(actor.position)[2] if branch.get('bent_path') else 1
                actor.model.desired_speed=self.connector['speed_mps']*speed_factor*slope
                if self.connector.get('kind')=='fare_gate':
                    owner=next((aid for aid,(_,jid) in self.occupants.items() if jid==actor.id),None)
                    if owner not in self.landing_released:
                        # 출구 예약 전에는 목표를 지나쳐 되돌아오지 않고 앞에서 멈춘다.
                        remaining=branch['length']-.16-actor.position[0]
                        actor.model.desired_speed=min(actor.model.desired_speed,max(0.,remaining/.05))
            branch['prev_positions'] = {a.id: tuple(a.position) for a in branch['sim'].agents()}
            branch['sim'].iterate()
