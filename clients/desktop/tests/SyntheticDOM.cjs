'use strict';
// Shared in-memory document and Chrome API fixture.
const {JSDOM} = require('jsdom');
const assert=require('node:assert/strict');
const address='https://example.test/work';
const caption='Sample - Work - Google Chrome';

function fixture(html,url=address) {
  const dom=new JSDOM('<title>Sample</title>'+html,{url,pretendToBeVisual:true,runScripts:'outside-only'});
  const win=dom.window, doc=win.document;
  const p=win.HTMLElement.prototype;
  Object.defineProperties(p,{
    isContentEditable:{get(){return !!this.closest('[contenteditable=true]');}},
    contentEditable:{get(){return this.getAttribute('contenteditable');}},
    innerText:{get(){return this.textContent;}}
  });
  p.getClientRects=function(){return [1];};
  doc.hasFocus=()=>true;
  doc.fonts={check:()=>true};
  win.HTMLCanvasElement.prototype.getContext=()=>({measureText(){return {width:this.font.includes('"')?3:this.font.endsWith('serif')?4:5};}});
  const calls=[];
  doc.execCommand=(op,_,v)=>{
    calls.push(op);
    const r=doc.getSelection().getRangeAt(0);
    if(op==='insertText'){
      r.deleteContents();
      r.insertNode(doc.createTextNode(v));
    } else {
      const span=doc.createElement('span');
      if(op==='fontName')span.style.fontFamily=v;
      if(op==='bold')span.style.fontWeight='700';
      if(op==='italic')span.style.fontStyle='italic';
      span.append(r.extractContents());
      r.insertNode(span);
    }
    return true;
  };
  let evaluations=0;
  const page={url:()=>address,title:async()=>doc.title,isClosed:()=>false,
    evaluate:async(fn,data)=>{
      evaluations++;
      // Only the reviewed, fixed function, never site or model text.
      return await win.eval('('+fn.toString()+')')(data);
    }};
  return {doc,win,page,calls,count:()=>evaluations};
}
const editor=body=>'<div role="textbox" tabindex="0" contenteditable="true" aria-label="Document">'+body+'</div>';
const fonts={op:'edit',field:'Document',distinct_fonts:'items'};
const {createRouter}=require('../../../extension/router.js');
const engine={...require('../../../extension/shared.js'),...require('../../../extension/editor.js'),...require('../../../extension/controls.js')};
const id='a'.repeat(32);
const prepare=(extra={})=>({v:1,kind:'prepare',id,address,caption,...extra});
const act=(step,extra={})=>({v:1,kind:'act',id,payload:Buffer.from(JSON.stringify(step)).toString('base64'),...extra});
function page(html='<input aria-label="Topic">',url=address){
  const f=fixture(html,url);
  const tab={active:true,id:5,windowId:2,url,title:f.doc.title};
  const state={tabs:[tab],focused:true,origins:['https://*/*','http://*/*'],doc:'first',calls:[]};
  const api={
    tabs:{query:async q=>{
      assert(q.active && q.lastFocusedWindow);
      return state.tabs;
    }},
    windows:{get:async n=>({focused:state.focused && n===tab.windowId})},
    permissions:{contains:async({origins:[pattern]})=>state.origins.some(s=>s===pattern || s===new URL(url).protocol+'//*/*')},
    scripting:{executeScript:async({target,func,world,args})=>{
      assert.equal(world,'ISOLATED');
      assert.equal(target.tabId,5);
      assert.equal(args.length,1);
      state.calls.push(func.name);
      if(func.name==='pinDocument')assert.equal(String(target.frameIds),'0');
      else if(String(target.documentIds)!==state.doc)throw Error('stale');
      const result=await f.page.evaluate(func,args[0]);
      if(state.lose && ['controls','editRich'].includes(func.name))throw Error('lost');
      return [{frameId:0,documentId:state.doc,result}];
    }}
  };
  const route=createRouter(api,engine);
  async function run(step){
    const r=await route.dispatch(prepare({address:url}));
    return r.status==='ready'?route.dispatch(act(step)):r;
  }
  let next=0;
  async function step(data,extra={}) {
    const id=(++next).toString(16).padStart(32,'0');
    const r=await route.dispatch(prepare({id,address:url,...extra}));
    return r.status==='ready'?route.dispatch(act(data,{id})):r;
  }
  return {...f,state,tab,api,route,run,step};
}

module.exports={fixture,address,caption,editor,fonts,page,id,prepare,act};
