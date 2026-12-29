'use strict';
const el=id=>document.getElementById(id);
let enabled=false,epoch=0;
async function update(kind='status') {
  const turn=++epoch;
  try{
    const state=await chrome.runtime.sendMessage({kind});
    if(turn!==epoch)return;
    if(typeof state?.enabled!=='boolean')throw Error();
    // Bootstrap a worker predating version probes when this packaged
    // popup is opened for the first time after an in-place upgrade.
    if(kind==='status' && !state.version && chrome.storage?.local){
      const store=chrome.storage.local;
      if(!(await store.get('legacyReload')).legacyReload && turn===epoch){
        await store.set({legacyReload:true});
        el('state').textContent='Updating TentaPilot…';
        chrome.runtime.reload();
        return;
      }
    }
    enabled=state.enabled;
    const online=enabled && state.ready;
    el('message').textContent='';
    el('status').textContent=online?'Connected':enabled?'Waiting':'Paused';
    el('status').classList.toggle('on',online);
    el('state').textContent=online?'Ready for voice actions':enabled?'Looking for the Windows link':'Chrome connection paused';
    el('detail').textContent=online?'Use Listen in TentaPilot for Windows. No tab selection is needed.':
      enabled?'In TentaPilot for Windows, open Settings → Chrome to finish setup. This extension retries automatically.':
      'Resume once to reconnect automatically on future visits.';
    el('retry').hidden=!enabled || online;
    el('toggle').hidden=false;
    el('toggle').textContent=enabled?'Pause Chrome connection':'Resume connection';
    el('toggle').classList.toggle('secondary',enabled);
  }catch{
    if(turn!==epoch)return;
    el('status').textContent='Offline';
    el('status').classList.remove('on');
    el('state').textContent='Connection unavailable';
    el('detail').textContent='Reopen TentaPilot in Chrome or retry the link.';
    el('toggle').hidden=true;
    el('retry').hidden=false;
  }
}
el('toggle').onclick=()=>update(enabled?'disable':'enable');
el('retry').onclick=()=>update(enabled?'enable':'status');
chrome.runtime.onMessage.addListener((msg,sender)=>{
  if(msg?.kind==='changed' && sender.id===chrome.runtime.id)update();
});
update();
