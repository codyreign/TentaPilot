'use strict';

// Chrome runs these fixed functions in the extension's isolated world.
// No incoming code, selector strings, site callbacks or page messaging.
function pinDocument({url,title,ticket}) {
  if (location.href!==url || document.title!==title || !document.hasFocus() ||
      document.visibilityState!=='visible') return false;
  globalThis.__tentaPilotGuard?.abort();
  const guard = new AbortController();
  globalThis.__tentaPilotGuard=guard;
  globalThis.__tentaPilotTicket=ticket;
  // All operations in this isolated world share the same live modal boundary.
  // Do not infer modal state from an app name, a label or a screenshot.
  globalThis.__tentaPilotModal=(trees=[document])=>{
    const visible=el=>!el.closest('[hidden],[inert],[aria-hidden=true]') &&
      el.getClientRects().length && getComputedStyle(el).visibility==='visible' &&
      getComputedStyle(el).display!=='none' && getComputedStyle(el).opacity!=='0';
    const contains=(parent,el)=>{
      for(let node=el;node;node=node.getRootNode().host)if(parent.contains(node))return true;
      return false;
    };
    const list=[];
    for(const tree of trees) for(const el of tree.querySelectorAll(
        'dialog[open],[role=dialog][aria-modal=true],[role=alertdialog][aria-modal=true]')){
      // show() also sets open. Only showModal() claims the entire surface.
      if(el.localName==='dialog' && el.getAttribute('aria-modal')!=='true'){
        try {if(!el.matches(':modal'))continue;} catch {continue;}
      }
      if(visible(el))list.push(el);
    }
    const active=list.filter(el=>!list.some(other=>el!==other && contains(el,other)));
    const root=active[0];
    const known=globalThis.__tentaPilotSurface;
    return {root,ambiguous:active.length>1,
      allows:el=>!root || active.length===1 && contains(root,el),
      fresh:!root || known?.node.deref()===root && performance.now()<known.until};
  };
  const stop=()=>{
    if (globalThis.__tentaPilotTicket===ticket) globalThis.__tentaPilotTicket=null;
    guard.abort();
  };
  for (const event of ['pagehide','blur','visibilitychange'])
    window.addEventListener(event, stop, {signal:guard.signal});
  return true;
}
function cancelDocument({ticket}) {
  if (globalThis.__tentaPilotTicket===ticket) {
    globalThis.__tentaPilotTicket=null;
    globalThis.__tentaPilotGuard?.abort();
  }
}

// Optional read-only WebMCP hints. Never forward page-provided instructions,
// arbitrary results or arguments. The DOM must independently expose the label.
async function pageHints({ticket,query}) {
  try {
    const ctx=document.modelContext;
    if (!ctx?.getTools || !/^[\p{L} -]{0,48}$/u.test(query)) return [];
    const tools=await ctx.getTools();
    for (const tool of tools.slice(0,64)) {
      const hints=tool.annotations;
      if (!/^(list|find|search|inspect|get)[_-]?(controls|fields|actions)$/i.test(tool.name) ||
          hints?.readOnlyHint!==true || hints.consequentialHint || (tool.source && tool.source!==window) ||
          (tool.window && tool.window!==window)) continue;
      const schema=typeof tool.inputSchema==='string'?JSON.parse(tool.inputSchema):tool.inputSchema || {type:'object'};
      const keys=Object.keys(schema.properties || {});
      if (schema.type!=='object' || schema.$ref || schema.oneOf || schema.anyOf || keys.length>1 ||
          (keys.length && (!query || keys[0]!=='query' || schema.properties.query.type!=='string'))) continue;
      if (globalThis.__tentaPilotTicket!==ticket || !document.hasFocus() ||
          document.visibilityState!=='visible' || Date.now()>=Number(ticket.split('.')[1])) return [];
      const args=keys.length?{query}:{};
      let r=ctx.invokeTool?await ctx.invokeTool(tool.name,args):await ctx.executeTool(tool,args);
      if (typeof r==='string' && r.length<=16384) r=JSON.parse(r);
      if (!r || r.isError) return [];
      if (r.content?.[0]?.type==='text' && r.content[0].text?.length<=16384) r=JSON.parse(r.content[0].text);
      const data=r?.structuredContent || r;
      const rows=Array.isArray(data)?data:data?.controls || data?.fields || data?.actions;
      return Array.isArray(rows)?rows.slice(0,48).map(row=>row?.label || row?.name)
        .filter(s=>typeof s==='string' && s.length<=100):[];
    }
  } catch {}
  return [];
}

// Catalog observed image elements without sending their addresses to the planner.
// Only re-encode a selected, still displayed, browser-readable image. Keep the
// temporary bytes in the isolated world for the duration of a bounded pull.
function pageImages({step,url,title,ticket}) {
  const fail={status:'blocked'};
  const live=()=>location.href===url && document.title===title && document.hasFocus() &&
    document.visibilityState==='visible' && globalThis.__tentaPilotTicket===ticket;
  const visible=el=>{
    if (!globalThis.__tentaPilotModal().allows(el) || !el?.isConnected || !el.complete || el.ownerDocument!==document ||
        !el.currentSrc || !/^(?:https?:|data:image\/|blob:)/i.test(el.currentSrc))return false;
    const {width,height,left,top,bottom,right}=el.getBoundingClientRect();
    if (width<24 || height<24 || right<=0 || bottom<=0 || left>=innerWidth || top>=innerHeight)return false;
    const style=getComputedStyle(el);
    return style.visibility==='visible' && style.display!=='none' && Number(style.opacity)>0 &&
      (!el.checkVisibility || el.checkVisibility({opacityProperty:true,visibilityProperty:true}));
  };
  if (!live() || Object.keys(step).some(k=>!['op','text','value'].includes(k)))return fail;
  const now=Date.now();
  if (step.op==='page_images') {
    if ('value' in step || 'text' in step && (typeof step.text!=='string' || step.text.length>72))return fail;
    globalThis.__tentaPilotGallery?.clear();
    const rows=[], nodes=new Map(), events=new AbortController();
    const clear=()=>{
      events.abort();
      nodes.clear();
      if (globalThis.__tentaPilotGallery?.nodes===nodes)delete globalThis.__tentaPilotGallery;
    };
    const timer=setTimeout(clear,60000);
    timer.unref?.();
    events.signal.addEventListener('abort',()=>clearTimeout(timer),{once:true});
    for(const event of ['blur','pagehide','visibilitychange'])
      window.addEventListener(event,clear,{signal:events.signal});
    globalThis.__tentaPilotGallery={nodes,clear,url,title,until:now+60000};
    const query=(step.text||'').trim().toLowerCase();
    for(let i=0;i<Math.min(2000,document.images.length) && rows.length<12;i++){
      const el=document.images[i], width=el.naturalWidth, height=el.naturalHeight;
      if (Math.min(width,height)<48 || width*height>32000000 || Math.max(width,height)>16384 || !visible(el))continue;
      const label=(el.alt || el.title || el.closest('figure')?.querySelector('figcaption')?.textContent || '')
        .slice(0,200).replace(/[\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]/g,' ').trim().slice(0,84);
      if (query && !label.toLowerCase().includes(query))continue;
      const ref='im_'+crypto.randomUUID().replaceAll('-','').slice(0,24);
      const {left,top}=el.getBoundingClientRect();
      rows.push({ref,label,width,height,x:Math.round(left),y:Math.round(top)});
      nodes.set(ref,{el,src:el.currentSrc,width,height,offset:0});
    }
    return live()?{status:'ok',images:rows}:fail;
  }
  const g=globalThis.__tentaPilotGallery;
  if (step.op!=='image_bytes' || !g || g.url!==url || g.title!==title || now>=g.until)return fail;
  const item=g.nodes.get(step.text);
  if (!item || step.value!==item.offset)return fail;
  const {el,src,width,height}=item;
  if (!visible(el) || el.currentSrc!==src || el.naturalWidth!==width || el.naturalHeight!==height) {
    g.clear();return fail;
  }
  if (!item.data) {
    // Do not retry origin-protected images via a privileged background fetch.
    const canvas=document.createElement('canvas');
    try {
      canvas.width=width;canvas.height=height;
      const ctx=canvas.getContext('2d');
      ctx.fillStyle='#fff';ctx.fillRect(0,0,width,height);
      ctx.drawImage(el,0,0,width,height);
      const encoded=canvas.toDataURL('image/jpeg',.94);
      const header='data:image/jpeg;base64,';
      if (!encoded.startsWith(header) || encoded.length>5592408+header.length)throw Error();
      item.data=encoded.slice(header.length);
      for(const key of g.nodes.keys())if(key!==step.text)g.nodes.delete(key);
    } catch {g.clear();return fail;}
    finally {canvas.width=canvas.height=0;}
  }
  if (!live() || Date.now()>=g.until){g.clear();return fail;}
  const offset=item.offset,total=item.data.length,chunk=item.data.slice(offset,offset+44000);
  item.offset+=chunk.length;
  if (item.offset===total)g.clear();
  return {status:'ok',ref:step.text,width,height,offset,total,chunk};
}

// A request has two phases. Only the first carries the app's foreground
// binding. No form data goes to a tab until both peers verify the target.
function createRouter(api,engine) {
  const {operations,resultFor,controls,editRich}=engine;
  const seen=new Set();
  let pending=null, current=null, generation=0;
  const blocked={status:'blocked'}, miss={status:'miss'}, unsure={status:'uncertain'};
  const titleKey=s=>String(s || '').replace(/[\u200e\u200f\u202a-\u202e\u2066-\u2069]/g,'').replace(/\s+/g,' ').trim();
  const target=p=>({tabId:p.tabId,documentIds:[p.documentId]});
  const run=(where,func,args)=>api.scripting.executeScript({target:where,world:'ISOLATED',func,args:[args]});
  const alive=p=>p && generation===p.generation && Date.now()<p.until;
  const abort=p=>{
    if (p?.documentId) run(target(p),cancelDocument,{ticket:p.ticket}).catch(()=>{});
  };
  function invalidate(tab) {
    if (tab!==undefined && tab!==current?.tabId && tab!==pending?.tabId) return;
    generation++;
    abort(current);abort(pending);
    pending=null;
  }
  async function active() {
    const tabs=await api.tabs.query({active:true,lastFocusedWindow:true});
    if (tabs.length!==1 || !Number.isInteger(tabs[0].id))return null;
    const tab=tabs[0];
    if (tab.incognito || !tab.active || tab.discarded || tab.pendingUrl || !tab.url ||
        !tab.title || !(await api.windows.get(tab.windowId)).focused) return null;
    return tab;
  }
  async function prepare(m) {
    if (current || seen.has(m.id))return blocked;
    invalidate();
    const epoch=generation;
    const uri=new URL(m.address);
    if (!['http:','https:'].includes(uri.protocol) || uri.username || uri.password || !m.caption ||
        ['chromewebstore.google.com','chrome.google.com'].includes(uri.hostname) ||
        /\/(signin|login|checkout|payment|password)(?:\/|$)/i.test(uri.pathname))return miss;
    const tab=await active();
    if (!tab || tab.url!==uri.href || epoch!==generation)return miss;
    const caption=titleKey(m.caption), title=titleKey(tab.title);
    if (!title || !(caption===title || caption.startsWith(title+' - ') || caption.startsWith(title+' – ')))return miss;
    // Chrome may withhold access to individual sites at the user's request.
    // The browser also checks host permission when it injects the script.
    if (!await api.permissions.contains({origins:[uri.protocol+'//'+uri.hostname+'/*']}))return miss;
    const until=Date.now()+5500;
    const ticket=m.id+'.'+until;
    const [frame]=await run({tabId:tab.id,frameIds:[0]},pinDocument,{url:tab.url,title:tab.title,ticket});
    if (!frame?.result || frame.frameId!==0 || !frame.documentId || epoch!==generation)return blocked;
    pending={id:m.id,tabId:tab.id,windowId:tab.windowId,documentId:frame.documentId,
      url:tab.url,title:tab.title,until,ticket,generation:epoch};
    const timer=setTimeout(()=>{if(pending?.ticket===ticket)invalidate();},5600);
    timer.unref?.();
    return {status:'ready',scopedEdit:1,itemEdit:1,itemPhrase:1,insertItem:1,contactMatch:1,fieldRef:1,patternEdit:1,fieldState:1,selectorOptions:1,preserveFocus:1,pageImages:1};
  }
  async function act(m) {
    const p=pending;
    if (!alive(p) || current || p.id!==m.id || seen.has(m.id))return blocked;
    current=p;pending=null;
    let issued=false;
    try {
      const step=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(Uint8Array.from(atob(m.payload),c=>c.charCodeAt(0))));
      if(step?.op==='contact'){
        for(const k of ['provisional','onlySuggested'])if(k in step && typeof step[k]!=='boolean')return blocked;
      }
      if(step?.op==='field_state' && (typeof step.field!=='string' || !step.field.trim() ||
         step.field.length>100 || typeof step.text!=='string' || !step.text || step.text.length>10000 ||
         Object.keys(step).some(k=>!['op','field','text'].includes(k))))return blocked;
      if(step?.op==='fill' && step.fields?.some(f=>'binding' in f)){
        if(step.open || step.emptyOnly || step.fields.some(f=>typeof f.binding!=='string' ||
           !/^[0-9a-f]{32}$/.test(f.binding)))return blocked;
      }
      if(step && 'binding' in step && (!['invoke','set_range','set_value','set_toggle','choose','expand','collapse'].includes(step.op)
         || typeof step.binding!=='string' || !/^[0-9a-f]{32}$/.test(step.binding)))return blocked;
      if (!step || !operations.has(step.op) || step.ref || Object.keys(step).some(k=>
          !(step.op==='contact' && ['provisional','onlySuggested','alternative'].includes(k)) &&
          !(step.op==='fill' && k==='preserveFocus' && step.preserveFocus===true && step.emptyOnly===true && !step.open) &&
          !['op','text','state','fields','open','field','replacement','font','style','sentence','scope','count','item','insert_item',
            'occurrence','line','word','paragraph','distinct_fonts','group','percent','value','emptyOnly','binding','unit','stride','first'].includes(k)))return blocked;
      if (['word','line','paragraph','unit','first','stride'].some(k=>k in step) && step.op!=='edit')return blocked;
      if ('item' in step && (step.op!=='edit' || typeof step.field!=='string' ||
          !step.field.trim() || !Number.isInteger(step.item) || step.item<1 || step.item>100 ||
          ('text' in step ? typeof step.text!=='string' || !step.text.trim() ||
            Object.keys(step).some(k=>!['op','field','item','text','occurrence','replacement','style','state','font'].includes(k))
            : step.replacement!=='' || Object.keys(step).some(k=>!['op','field','item','replacement','count'].includes(k)))))return blocked;
      if ('insert_item' in step && (step.op!=='edit' || typeof step.field!=='string' || !step.field.trim() ||
          !Number.isInteger(step.insert_item) || step.insert_item<1 || step.insert_item>100 ||
          typeof step.replacement!=='string' || !step.replacement.trim() || step.replacement.length>1600 ||
          /[\x00-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069]/.test(step.replacement) ||
          Object.keys(step).some(k=>!['op','field','insert_item','replacement'].includes(k))))return blocked;
      const tab=await active();
      if (!alive(p) || tab?.id!==p.tabId || tab.windowId!==p.windowId || tab.url!==p.url || tab.title!==p.title)return blocked;
      // Claim the attempt before dispatch. Never retain speech, field values,
      // labels, URLs or account data in the receipt history.
      seen.add(m.id);
      if (seen.size>64)seen.delete(seen.values().next().value);
      if (step.op==='page_images' || step.op==='image_bytes') {
      const frames=await run(target(p),pageImages,{step,url:p.url,title:p.title,ticket:p.ticket});
      if (!alive(p) || frames.length!==1 || frames[0].documentId!==p.documentId || frames[0].frameId!==0)return blocked;
      return frames[0].result || blocked;
    }
    let hints=[];
      if(step.op==='inspect'){
        const found=await Promise.race([
          run(target(p),pageHints,{ticket:p.ticket,query:step.text||''}).catch(()=>[]),
          new Promise(resolve=>setTimeout(()=>resolve([]),350))]);
        if (found[0]?.documentId===p.documentId && Array.isArray(found[0].result)) hints=found[0].result;
      }
      if(!alive(p))return blocked;
      issued=true;
      const frames=await run(target(p),step.op==='edit'?editRich:controls,{step,url:p.url,title:p.title,hints,ticket:p.ticket});
      if (!alive(p) || frames.length!==1 || frames[0].documentId!==p.documentId || frames[0].frameId!==0)return unsure;
      if (frames[0].result?.status==='dialog' && step.op!=='inspect' && alive(p)) {
        // Only a pre-input observation can take this path. Never retry a click.
        const inspect={op:'inspect'};
        const read=await run(target(p),controls,{step:inspect,url:p.url,title:p.title,ticket:p.ticket});
        if (!alive(p) || read.length!==1 || read[0].documentId!==p.documentId || read[0].frameId!==0)return blocked;
        const result=resultFor(read[0].result,inspect);
        return result.dialog===true ? {...result,noInput:true} : blocked;
      }
      return resultFor(frames[0].result,step);
    }catch{return issued?unsure:blocked;}
    finally{current=null;abort(p);}
  }
  async function dispatch(m) {
    if (!m || m.v!==1 || !/^[a-f0-9]{32}$/.test(m.id))return blocked;
    if (m.kind==='cancel') {
      if (m.id===pending?.id || m.id===current?.id)invalidate();
      return null;
    }
    try {
      if (m.kind==='prepare')return await prepare(m);
      if (m.kind==='act' && typeof m.payload==='string' && m.payload.length<=20000)return await act(m);
    } catch {return m.kind==='act'?unsure:miss;}
    return blocked;
  }
  return {dispatch,invalidate,get busy(){return !!(current || pending);}};
}
if (typeof module!=='undefined')module.exports={createRouter,pinDocument,cancelDocument,pageHints,pageImages};
