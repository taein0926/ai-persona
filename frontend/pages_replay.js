'use strict';
const REPLAY_FILE_RE=/^(?:replay|replay_\d+)\.json\.gz$/;
let publishedManifestPromise=null;
const publishedReplayCache=new Map();

async function fetchPublishedManifest(){
  if(!publishedManifestPromise){
    publishedManifestPromise=(async()=>{
      const response=await fetch('./data/manifest.json',{credentials:'omit',redirect:'error'});
      if(!response.ok)throw new Error('저장 결과 목록을 불러오지 못했습니다.');
      const manifest=await response.json();
      if(manifest.version!==1||manifest.file!=='replay.json.gz'||manifest.payload_bytes>128*1024*1024)
        throw new Error('지원하지 않는 저장 결과 형식입니다.');
      return manifest;
    })().catch(error=>{
      publishedManifestPromise=null;
      throw error;
    });
  }
  return publishedManifestPromise;
}

function selectPublishedEntry(manifest,requestedSettings){
  const entries=[manifest,...(Array.isArray(manifest.alternates)?manifest.alternates:[])];
  if(requestedSettings&&requestedSettings.agent_count!=null){
    const count=Number(requestedSettings.agent_count);
    const matched=entries.find(item=>item?.summary?.count===count);
    if(!matched)throw new Error('선택한 인원의 저장 결과가 없습니다.');
    return matched;
  }
  return manifest;
}

async function loadPublishedReplay(requestedSettings=null){
  const options={credentials:'omit',redirect:'error'};
  const manifest=await fetchPublishedManifest();
  const entry=selectPublishedEntry(manifest,requestedSettings);
  if(typeof entry.file!=='string'||!REPLAY_FILE_RE.test(entry.file)||entry.payload_bytes>128*1024*1024)
    throw new Error('지원하지 않는 저장 결과 형식입니다.');
  if(publishedReplayCache.has(entry.file))return publishedReplayCache.get(entry.file);
  const result=await fetch('./data/'+entry.file,options);
  if(!result.ok)throw new Error('저장 결과를 내려받지 못했습니다.');
  const bytes=new Uint8Array(await result.arrayBuffer());
  const digest=async data=>Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',data)),n=>n.toString(16).padStart(2,'0')).join('');
  let payload=bytes;
  if(bytes[0]===31&&bytes[1]===139){
    if(bytes.length!==entry.compressed_bytes||await digest(bytes)!==entry.compressed_sha256)
      throw new Error('다운로드한 저장 결과의 무결성을 확인하지 못했습니다. 새로고침해 주세요.');
    if(typeof DecompressionStream==='undefined')throw new Error('최신 Chrome·Edge·Firefox·Safari에서 열어 주세요.');
    document.getElementById('message').textContent='저장 결과 확인 중';
    payload=new Uint8Array(await new Response(new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'))).arrayBuffer());
  }
  if(payload.length!==entry.payload_bytes||await digest(payload)!==entry.payload_sha256)
    throw new Error('저장 결과의 내용이 배포 기록과 일치하지 않습니다.');
  const data=JSON.parse(new TextDecoder().decode(payload));
  if(data.agents?.length!==entry.summary.count||data.summary?.count!==entry.summary.count||
     data.summary.completed_count!==entry.summary.completed_count||!data.fire||
     (entry.requested_duration_s!=null&&
      (data.termination?.requested_duration_s!==entry.requested_duration_s||
       data.computation?.run_id!==entry.source_run_id)))
    throw new Error('저장 결과의 지도·인원 정보가 올바르지 않습니다.');
  data.calculation_available=false;
  data.artifact_status={
    mode:'static_replay',
    snapshot_verified:true,
    artifact_sha256:entry.source_artifact_sha256,
    history_run_id:entry.source_run_id,
  };
  publishedReplayCache.set(entry.file,data);
  return data;
}
