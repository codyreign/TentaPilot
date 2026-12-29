'use strict';
// End-to-end through the real Windows helper, packaged worker, synthetic
// Chrome API and in-memory editor. No browser, registration or live account.
const test=require('node:test');
const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const {spawn,execFile}=require('node:child_process');
const {once}=require('node:events');
const {createHash}=require('node:crypto');
const {promisify}=require('node:util');
const vm=require('node:vm');
const {fixture,address,editor}=require('./SyntheticDOM.cjs');
const root=process.env.TENTAPILOT_WIRE_FIXTURE;
const options={timeout:18000,skip:!root};
const event=()=>{let handler;return {addListener:f=>{handler=f;},emit:(...args)=>handler(...args)};};
const binary=(path,expected)=>{
  assert.equal(createHash('sha256').update(readFileSync(path)).digest('hex'),expected.toLowerCase());
  return path;
};
test('Windows Chrome companion • cancel, changed draft, fill, three fonts, disconnect, lost reply',options,async t=>{
  const dir=join(root,'brain','companion'),ext=join(dir,'extension');
  const read=name=>readFileSync(join(ext,name),'utf8');
  const app=binary(join(root,'TentaPilot.exe'),process.env.TENTAPILOT_WIRE_CLIENT);
  const host=binary(join(dir,'TentaPilot.ChromeHost.exe'),process.env.TENTAPILOT_WIRE_HOST);
  const [origin]=JSON.parse(readFileSync(join(dir,'com.tentapilot.chrome.json'))).allowed_origins;
  const id=origin.split('/')[2];
  const run=arg=>promisify(execFile)(app,[arg],{windowsHide:true,timeout:8000});
  const f=fixture('<input placeholder="Topic">'+editor(''));
  const before='1. Heron\n2. Seal\n3. Dolphin';
  const stored={},ports=[],packets=[],operations=[];
  let lose=false;
  const rpc={id,getURL:path=>origin+path,getManifest:()=>JSON.parse(read('manifest.json')),
    onMessage:event(),onStartup:event(),onInstalled:event(),sendMessage:async()=>{},
    connectNative(name){
      assert.equal(name,'com.tentapilot.chrome');
      const proc=spawn(host,[origin,'--parent-window=0'],{windowsHide:true,stdio:['pipe','pipe','pipe']});
      t.after(()=>{if(proc.exitCode===null)proc.kill();});
      const port={onMessage:event(),onDisconnect:event(),proc,
        postMessage(obj){
          if(lose && obj.kind==='act'){proc.stdin.end();return;}
          const msg=Buffer.from(JSON.stringify(obj)),size=Buffer.alloc(4);
          size.writeUInt32LE(msg.length);
          proc.stdin.write(Buffer.concat([size,msg]));
        },disconnect(){proc.stdin.end();}};
      ports.push(port);
      let buffer=Buffer.alloc(0);
      proc.stdout.on('data',bytes=>{
        buffer=Buffer.concat([buffer,bytes]);
        while(buffer.length>=4){
          const end=buffer.readUInt32LE()+4;
          assert(end<=65540);
          if(buffer.length<end)break;
          const m=JSON.parse(buffer.subarray(4,end));
          buffer=buffer.subarray(end);
          if(m.kind==='prepare')assert(!('payload' in m));
          if(m.kind==='act')operations.push(JSON.parse(Buffer.from(m.payload,'base64').toString('utf8')).op);
          packets.push(m.kind);
          port.onMessage.emit(m);
          if(m.kind==='online')port.online();
        }
      });
      proc.once('close',()=>port.onDisconnect.emit());
      port.connected=new Promise(resolve=>port.online=resolve);
      return port;
    }};
  const chrome={runtime:rpc,storage:{local:{get:async()=>({...stored}),set:async d=>Object.assign(stored,d)}},
    permissions:{onRemoved:event(),contains:async()=>true},
    alarms:{onAlarm:event(),clear:async()=>{},create:()=>{}},
    windows:{onFocusChanged:event(),get:async()=>({focused:true})},
    tabs:{onActivated:event(),onRemoved:event(),onReplaced:event(),onUpdated:event(),
      query:async()=>[{active:true,id:8,windowId:7,url:address,title:'Sample'}]},
    scripting:{executeScript:async({func,args})=>[
      {frameId:0,documentId:'current',result:await f.page.evaluate(func,args[0])}
    ]}};
  const ctx=vm.createContext({chrome,URL,atob,TextDecoder,TextEncoder,clearTimeout,
    setTimeout:(cb,ms)=>setTimeout(cb,ms).unref(),importScripts:(...names)=>names.forEach(load)});
  function load(n){vm.runInContext(read(n),ctx,{filename:n});}
  load('worker.js');
  const popup=(kind)=>new Promise(resolve=>rpc.onMessage.emit({kind},{id,url:origin+'popup.html'},resolve));
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(ports.length,1);
  assert.equal(rpc.onMessage.emit({kind:'enable'},{id,url:address},()=>assert.fail()),false);
  assert.equal(rpc.onMessage.emit({kind:'act'},{id,url:origin+'popup.html'},()=>assert.fail()),false);
  await ports[0].connected;
  assert((await popup('status')).ready);
  assert.deepEqual(stored,{});
  await run('version');
  assert.deepEqual(packets.splice(1),['prepare']);
  assert.equal(f.count(),0,'a version probe must not touch the document');
  await run('cancel');
  await run('changed');
  assert.equal(f.doc.body.textContent,'');
  assert.equal(f.doc.querySelector('input').value,'');
  await run('fill');
  assert.equal(f.doc.querySelector('input').value,'Marine life');
  assert.equal(f.doc.body.textContent,before);
  await run('ok');
  assert.deepEqual(packets,['online','prepare','cancel','prepare','cancel','prepare','act','prepare','act']);
  await run('bound');
  assert.equal(f.doc.querySelector('input').value,'Water');
  assert.equal(new Set([...f.doc.querySelectorAll('span')].map(e=>e.style.fontFamily)).size,3);
  assert.equal(f.doc.body.textContent,before);
  await run('pattern');
  assert.deepEqual([...f.doc.querySelectorAll('[style*="font-weight"]')].map(el=>el.textContent),
    ['1. Heron','3. Dolphin']);
  assert.equal(f.doc.body.textContent,before);
  const photo=f.doc.createElement("img");
  photo.alt="Snowy ridge";photo.style.opacity='1';
  Object.defineProperties(photo,{currentSrc:{value:'https://example.test/ridge.jpg'},
    complete:{value:true},naturalWidth:{value:500},naturalHeight:{value:360}});
  photo.getBoundingClientRect=()=>({left:2,top:8,right:102,bottom:80,width:100,height:72});
  f.doc.body.appendChild(photo);
  const canvas=f.win.HTMLCanvasElement.prototype,original=canvas.getContext;
  canvas.getContext=()=>({fillRect(){},drawImage(){}});
  canvas.toDataURL=()=>'data:image/jpeg;base64,'+'A'.repeat(44004);
  await run('images');
  canvas.getContext=original;
  photo.remove();
  const first=once(ports[0].proc,'close');
  await run('disconnect');
  await first;
  assert.equal((await popup('status')).enabled,false);
  rpc.onStartup.emit();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(ports.length,1,'persisted pause prevents autoconnect');
  // Chrome starts the worker again with the remembered opt-in.
  stored.enabled=true;
  rpc.onStartup.emit();
  await new Promise(resolve=>setImmediate(resolve));
  await ports[1].connected;
  assert.equal((await popup('status')).ready,true);
  lose=true;
  await run('lost');
  await popup('disable');
  assert.deepEqual(stored,{enabled:false});
  assert.deepEqual(operations,['fill','edit','inspect','field_state','fill','fill','edit','page_images','image_bytes','image_bytes','edit']);
});
