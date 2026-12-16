'use strict';
// One scale for x and y, and for every floor. Panel offsets only separate levels.
const stationScale = 5.6;
const stationPanels = {F1: 330, B1: 660, B2: 1010, OUTSIDE: 330};
const stationView = {zoom:1, center:null, follow:false, initialSelection:true,lastTime:null};
function stationXY(p) {
  return {x: 45+p.x*stationScale, y: stationPanels[p.floor]-p.y*stationScale};
}
function stationPolygon(points, floor, attributes, parent) {
  return svg('polygon', {'data-map-floor':floor,...attributes, points: points.map(([x,y]) => {
    const p=stationXY({floor,x,y}); return `${p.x},${p.y}`;
  }).join(' ')}, '', parent);
}
// 관찰자 화면의 시설 이름. 개인 지도에 부여한 L번호와는 독립적이다.
const stationStairNames = {A_W:'북측 서쪽 계단',A_E:'북측 동쪽 계단',B_W:'남측 서쪽 계단',B_E:'남측 동쪽 계단',H_E:'중앙 연결 계단'};
function stationFacilityId(id) {
  const c=state.data?.scenario;
  return (c?.stairs||[]).find(s=>s.id===id||s.from_node===id||s.to_node===id||s.destination_nodes?.includes(id))?.id||id;
}
function stationFacilityLabel(id) {
  const c=state.data?.scenario, canonical=stationFacilityId(id);
  const connector=(c?.stairs||[]).find(s=>s.id===canonical);
  if(connector?.kind==='exit'||(c?.exits||[]).includes(id))return c.exit_labels?.[connector?.to_node||id]||connector?.label||'출구';
  const gate=(c?.fare_gates||[]).find(g=>g.id===canonical);
  if(gate||connector?.kind==='fare_gate')return gate?.display_name||`개찰구 ${/^G_(\d+)$/.exec(canonical)?.[1].replace(/^0+(?=\d)/,'')||canonical}`;
  return stationStairNames[canonical]||connector?.label||'시설 정보 없음';
}
function stationExitLabel(id) {return stationFacilityLabel(id);}
function buildStationMap() {
  state.fireCells=[];state.lastFireDraw=null;
  setupStationView();
  if(window.station3D)window.station3D.init(state.data);
}

function stationSelectAgent(agent) {
  if(stationView.initialSelection) {stationView.initialSelection=false;return;}
  if(window.station3D?.ready)window.station3D.follow();
}
function stationPlaybackStarted() {
  if(window.station3D?.ready){window.station3D.follow();return;}
}
function setupStationView() {
  Object.assign(stationView,{zoom:1,center:null,follow:false,initialSelection:true,lastTime:null});
  $('zoomFit').onclick=()=>{if(window.station3D?.ready)window.station3D.fit();};
}
function zoomStation(factor) {
  if(window.station3D?.ready)window.station3D.zoom(factor);
}
function drawStationView() {
  if(!state.data)return;
  if(window.station3D?.ready)window.station3D.update(state.data,state.time,state.selected);
}
