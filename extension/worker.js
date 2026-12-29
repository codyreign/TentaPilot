'use strict';

importScripts('shared.js','controls.js','editor.js','router.js');
const route=createRouter(chrome,{operations,resultFor,controls,editRich});
const application='com.tentapilot.chrome';
const wake='tentapilot-reconnect';
const localUpdate='tentapilot-local-update';
const installed=chrome.runtime.getManifest?.().version;
let wanted='', checking=false, reloading=false, running=0, deferred;
function newer(version) {
  if (!installed || typeof version!=='string' || !/^\d{1,5}(\.\d{1,5}){1,3}$/.test(version))return false;
  const next=version.split('.').map(Number), now=installed.split('.').map(Number);
  for(let i=0;i<4;i++){
    const diff=(next[i]||0)-(now[i]||0);
    if(diff)return diff>0;
  }
  return false;
}
// Chrome keeps connected workers alive. The Windows app has verified the
// bundled version, or Chrome itself has staged a Web Store update. Neither
// source can supply a script or URL. Never interrupt a prepared action.
async function refreshWhenIdle() {
  if(!wanted || checking || reloading || running)return;
  if(route.busy){
    if(!deferred)deferred=setTimeout(()=>{deferred=null;refreshWhenIdle();},5700);
    return;
  }
  checking=true;
  try{
    const attempt=installed+'>'+wanted;
    const prior=await chrome.storage.local.get('reloadAttempt');
    if(prior.reloadAttempt===attempt){wanted='';return;}
    if(running || route.busy)return;
    await chrome.storage.local.set({reloadAttempt:attempt});
    if(running || route.busy){
      await chrome.storage.local.remove('reloadAttempt');
      return;
    }
    reloading=true;
    chrome.runtime.reload();
  }catch{reloading=false;wanted='';}
  finally{
    checking=false;
    if(wanted && !reloading)refreshWhenIdle();
  }
}
chrome.runtime.onUpdateAvailable?.addListener(info=>{
  if(newer(info.version)){wanted=info.version;refreshWhenIdle();}
});
async function checkLocalVersion(){
  // A checkout can be upgraded separately from the installed Windows
  // package. This reads only Chrome's own unpacked manifest, never a URL
  // supplied by Windows, an active page or a remote update server.
  if(!enabled || !installed || reloading || chrome.runtime.getManifest().update_url)return;
  try{
    const response=await fetch(chrome.runtime.getURL('manifest.json'),
      {cache:'no-store',credentials:'omit',redirect:'error'});
    if(!response.ok)return;
    const manifest=await response.json();
    if(enabled && manifest.name==='TentaPilot' && manifest.manifest_version===3 && newer(manifest.version)){
      wanted=manifest.version;
      await refreshWhenIdle();
    }
  }catch{ /* A partial package replacement is retried by the next alarm. */ }
}
function watchLocalVersion(){
  if(!installed || chrome.runtime.getManifest().update_url)return;
  if(!enabled){chrome.alarms.clear(localUpdate).catch(()=>{});return;}
  chrome.alarms.create(localUpdate,{periodInMinutes:1});
  checkLocalVersion();
}
let link=null, ready=false, enabled=false, serial=0, attempt=0, retry=null;
function clearRetry() {
  clearTimeout(retry);
  retry=null;
  chrome.alarms.clear(wake).catch(()=>{});
}
function retryLater() {
  if (!enabled || link) return;
  if(attempt<3)retry=setTimeout(connect,1000*2**attempt++);
  else chrome.alarms.create(wake,{delayInMinutes:1});
}
const changed=()=>chrome.runtime.sendMessage({kind:'changed'}).catch(()=>{});

function reset() {
  clearRetry();
  route.invalidate();
  ready=false;
  const old=link;
  link=null;
  if (old)old.disconnect();
}

function connect() {
  if (!enabled || link) return;
  clearRetry();
  let port;
  try{port=chrome.runtime.connectNative(application);}
  catch{retryLater();return;}
  const cancelled=new Set();
  link=port;
  port.onDisconnect.addListener(()=>{
    void chrome.runtime.lastError;
    if(link!==port)return;
    link=null;
    ready=false;
    route.invalidate();
    changed();
    retryLater();
  });
  port.onMessage.addListener(async m=>{
    if (port!==link || !enabled || m?.v!==1)return;
    if (m.kind==='online'){ready=true;attempt=0;changed();return;}
    if (m.kind==='disabled'){
      serial++;
      enabled=false;
      reset();
      watchLocalVersion();
      await chrome.storage.local.set({enabled:false});
      changed();
      return;
    }
    if (!ready || reloading || !['prepare','act','cancel'].includes(m.kind))return;
    if(m.kind==='prepare' && m.companionVersion!==undefined){
      if(!/^[a-f0-9]{32}$/.test(m.id) || m.address!=='about:blank' || m.caption!=='')return;
      if(newer(m.companionVersion))wanted=m.companionVersion;
      port.postMessage({v:1,id:m.id,kind:m.kind,result:{status:'version',version:installed}});
      refreshWhenIdle();
      return;
    }
    if(m.kind==='cancel'){
      cancelled.add(m.id);
      if(cancelled.size>64)cancelled.delete(cancelled.values().next().value);
    }
    running++;
    try{
      const result=await route.dispatch(m);
      if(!result || port!==link || !enabled || cancelled.has(m.id))return;
      try{port.postMessage({v:1,id:m.id,kind:m.kind,result});}catch{}
    }finally{running--;refreshWhenIdle();}
  });
  try{port.postMessage({v:1,kind:'hello',revision:2});}
  catch{reset();retryLater();}
}
async function restore() {
  const epoch=++serial;
  const state=await chrome.storage.local.get('enabled');
  if(epoch!==serial)return;
  enabled=state.enabled!==false;
  watchLocalVersion();
  if(enabled)connect();else clearRetry();
}
chrome.alarms.onAlarm.addListener(alarm=>{
  if(alarm.name===localUpdate)initial.then(checkLocalVersion);
  if(alarm.name===wake)initial.then(()=>{if(enabled && !link && !retry)connect();});
});
chrome.runtime.onStartup.addListener(restore);
chrome.runtime.onInstalled.addListener(restore);
chrome.runtime.onMessage.addListener((m,sender,reply)=>{
  // Only the packaged popup can change preferences. It cannot issue actions.
  if (sender.id!==chrome.runtime.id || sender.url!==chrome.runtime.getURL('popup.html'))return false;
  if (!['enable','disable','status'].includes(m?.kind))return false;
  (async()=>{
    if (m.kind==='status')await initial;
    else{
      serial++;
      enabled=m.kind==='enable';
      attempt=0;
      if(!enabled)reset();
      await chrome.storage.local.set({enabled});
      watchLocalVersion();
      if(enabled)connect();
    }
    reply({enabled,ready,version:installed});
  })().catch(()=>reply({enabled:false,ready:false}));
  return true;
});
chrome.tabs.onActivated.addListener(()=>route.invalidate());
chrome.tabs.onRemoved.addListener(id=>route.invalidate(id));
chrome.tabs.onReplaced.addListener((_,old)=>route.invalidate(old));
chrome.tabs.onUpdated.addListener((id,c)=>{
  if(c.url || c.status==='loading' || c.discarded)route.invalidate(id);
});
chrome.windows.onFocusChanged.addListener(id=>{
  route.invalidate();
  // A source install can precede Windows registration. Try the link when
  // Chrome regains focus rather than waiting a minute for the next alarm.
  if(id>=0 && enabled && !link && !retry)connect();
});
chrome.permissions.onRemoved.addListener(()=>route.invalidate());
const initial=restore();
