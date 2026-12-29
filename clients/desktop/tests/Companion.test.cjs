'use strict';
// Local DOM and Chrome API doubles. No installed profile, browser or site.
const test=require('node:test');
const assert=require('node:assert/strict');
const {page,id,prepare,act,editor,fonts,address}=require('./SyntheticDOM.cjs');
const fill={op:'fill',fields:[{label:'Topic',text:'A short story'}]};
const simple='<input aria-label="Topic">';

test('two spoken variants need one exact linked suggestion and never become literal input',async()=>{
  const task={op:'contact',field:'Attendee',text:'jadeflowar@example.org',
    alternative:'jadeflower@example.org',provisional:true,onlySuggested:true};
  for(const [options,wanted] of [
    [['jade.flower@example.org'],'jade.flower@example.org'],
    [['jade.flower@example.org','jadeflowar@example.org'],''],
    [['jade.flower@example.com'],''],[['jade.flowur@example.org'],'']
  ]){
    const p=page('<input role="combobox" aria-label="Attendee" aria-controls="options">'+
      '<div role="listbox" id="options"></div>');
    const el=p.doc.querySelector('input');el.focus();
    el.oninput=()=>queueMicrotask(()=>{
      p.doc.querySelector('[role=listbox]').innerHTML=options.map(s=>'<div role="option">'+s+'</div>').join('');
    });
    const r=await p.step(task);
    assert.equal(el.value,wanted);
    assert.equal(r.status,wanted?'ok':'blocked');
    assert(!JSON.stringify(r).includes('@'));
  }
  const p=page('<input role="combobox" aria-label="Attendee">');
  const input=p.doc.querySelector('input');input.focus();
  for(const invalid of [{onlySuggested:false},{alternative:'jadeflower@example.net'},
                        {alternative:'jadeflowar2@example.org'},{alternative:'jadesinger@example.org'}]){
    assert.equal((await p.step({...task,...invalid})).status,'blocked');
    assert.equal(input.value,'');
  }
});

test('independent blanks can progress without blurring an unresolved picker',async()=>{
  const p=page('<input role="combobox" aria-label="Owner" value="query">'+simple+editor(''));
  const picker=p.doc.querySelector('[role=combobox]');
  let blurs=0;
  picker.focus();picker.onblur=()=>blurs++;
  const action={op:'fill',preserveFocus:true,emptyOnly:true,fields:[
    {label:'Topic',text:'Notes'},{label:'Document',text:'Two lines\nMore'}
  ]};
  assert.equal((await p.step(action)).status,'ok');
  assert.equal(p.doc.querySelector('[aria-label=Topic]').value,'Notes');
  assert.equal(p.doc.querySelector('[role=textbox]').innerHTML,'<div>Two lines<br>More</div>');
  assert.equal(p.doc.activeElement,picker);
  assert.equal(picker.value,'query');
  assert.equal(blurs,0);
  assert.equal((await p.step({...action,emptyOnly:false})).status,'blocked');
  assert.equal((await p.step(action)).status,'blocked');
});

test('field evidence is local and a marked footer survives an empty-only edit',async()=>{
  const p=page(editor('<br><div data-signature><img alt="logo">Footer text</div>'));
  const tail=p.doc.querySelector('[data-signature]');
  const inspect={op:'field_state',field:'Document',text:'Line one\nLine two'};
  const fill={op:'fill',emptyOnly:true,fields:[{label:inspect.field,text:inspect.text}]};
  let events=0;
  p.doc.addEventListener('input',()=>events++);
  const before=await p.step(inspect);
  assert.equal(before.fieldState,'decorated');
  assert.equal((await p.step(fill)).status,'ok');
  const after=await p.step(inspect);
  assert.equal(after.fieldState,'matches');
  assert.ok(!JSON.stringify([before,after]).match(/Footer text|Line one/));
  assert.equal((await p.step(fill)).status,'blocked');
  assert.equal(p.doc.querySelector('[data-signature]'),tail);
  assert.equal(tail.textContent,'Footer text');
  assert.equal(events,1);
});

test('field evidence refuses collisions, embedded objects and stale edits',async()=>{
  const inspect={op:'field_state',field:'Document',text:'New'};
  const fill={op:'fill',emptyOnly:true,fields:[{label:inspect.field,text:inspect.text}]};
  for(const [html,expected] of [
    ['<div>Existing</div><div data-signature>End</div>','occupied'],
    ['<blockquote>Quoted</blockquote>','protected'],['<img alt="chart">','protected']
  ]){
    const p=page(editor(html));
    const before=p.doc.querySelector('[role=textbox]').innerHTML;
    assert.equal((await p.step(inspect)).fieldState,expected);
    assert.equal((await p.step(fill)).status,'blocked');
    assert.equal(p.doc.querySelector('[role=textbox]').innerHTML,before);
  }
  const dup=page(editor('')+editor(''));
  assert.equal((await dup.step(inspect)).status,'blocked');
  const p=page(editor('<div data-signature>End</div>'));
  assert.equal((await p.step({...inspect,open:'Create'})).status,'blocked');
  const el=p.doc.querySelector('[role=textbox]');
  el.addEventListener('beforeinput',()=>el.prepend('Other'));
  assert.equal((await p.step(fill)).status,'uncertain');
  assert.equal(el.textContent,'OtherEnd');
});

test('contact lookup completes only one visible associated address and returns no contact data',async()=>{
  const input='<input role="combobox" aria-label="Attendee" aria-controls="options">';
  const list='<div id="options" role="listbox"></div><div role="listbox"><div role="option">mariecole@other.test</div></div>';
  for(const [spoken,rows,wanted] of [
    ['mariecole',['marie.cole@example.org','other@example.org'],'marie.cole@example.org'],
    ['mariecole@example.org',['marie.cole@example.org','marie.cole@other.test'],'marie.cole@example.org'],
    ['mariecole',['marie.cole@example.org','mariecole@other.test'],''],
    ['mariecole',['marie.cole+tag@example.org','marie.coal@example.org'],''],
    ['mariecole@example.org',['marie.cole@other.test'],'mariecole@example.org'],
    ['mariecole',['marie.cole@example.org','marie.cole@example.org'],'marie.cole@example.org']
  ]){
    const p=page(input+list), field=p.doc.querySelector('input'), options=p.doc.getElementById('options');
    field.focus();
    field.oninput=()=>queueMicrotask(()=>{
      options.innerHTML=rows.map(a=>'<div role="option">Person &lt;'+a+'&gt;</div>').join('')+
        '<div role="option" hidden>mariecole@hidden.test</div>';
    });
    const r=await p.run({op:'contact',field:'Attendee',text:spoken});
    assert.equal(field.value,wanted);
    assert.equal(r.status,wanted?'ok':'blocked');
    assert(!JSON.stringify(r).includes('@'));
  }
});
test('contact lookup with only a highlighted option searches its list, never a different list',async()=>{
  for(const linked of [false,true]){
    const p=page('<input aria-activedescendant="picked" aria-label="Participant" '+
      (linked?'aria-controls="second"':'')+'><div role="listbox">'+
      '<div role="option" id="picked">another@example.org</div>'+
      '<div role="option">marie.cole@example.org</div></div>'+
      '<div role="listbox" id="second"><div role="option">mariecole@other.test</div></div>');
    const input=p.doc.querySelector('input');input.focus();
    const result=await p.run({op:'contact',field:'Participant',text:'mariecole',onlySuggested:true});
    assert.equal(input.value,linked?'':'marie.cole@example.org');
    assert.equal(result.status,linked?'blocked':'ok');
  }
});
test('contact lookup holds a near spelling and commits only the matching final reading',async()=>{
  for(const [text,flags,wanted] of [
    ['marie.cale@example.org',{provisional:true},''],
    ['new.person@example.org',{provisional:true},''],
    ['new.person@example.org',{},'new.person@example.org'],
    ['mariecaale@example.org',{provisional:true},''],
    ['mariecaale@example.org',{onlySuggested:true},''],
    ['mariecole@example.org',{onlySuggested:true},'marie.cole@example.org']
  ]){
    const p=page('<input aria-owns="matches" aria-label="Participant">'+
      '<div role="listbox" id="matches"><div role="option">Marie &lt;marie.cole@example.org&gt;</div></div>');
    const input=p.doc.querySelector('input');input.focus();
    const r=await p.run({op:'contact',field:'Participant',text,...flags});
    assert.equal(input.value,wanted);
    assert.equal(r.status,wanted?'ok':'blocked');
  }
});
test('contact lookup respects focus, empty input, permissions, revocation and an unlinked list',async()=>{
  for(const scenario of ['other','occupied','password','cancel','unlinked','drift']){
    const p=page('<input role="combobox" aria-label="Participant" aria-controls="contacts">'+
      '<div id="contacts" role="listbox"><div role="option">alex.park@example.org</div></div>');
    const field=p.doc.querySelector('input');
    if(scenario!=='other')field.focus();
    if(scenario==='password')field.type='password';
    if(scenario==='occupied')field.value='other';
    if(scenario==='unlinked')field.removeAttribute('aria-controls');
    if(scenario==='cancel')field.oninput=()=>p.route.invalidate();
    if(scenario==='drift')field.oninput=()=>field.value='manual';
    const r=await p.run({op:'contact',text:'alexpark',field:'Participant'});
    assert.notEqual(r.status,'ok');
    assert(!field.value.includes('@'));
    if(scenario==='occupied')assert.equal(field.value,'other');
    if(scenario==='drift')assert.equal(field.value,'manual');
  }
});
test('no action on wrong window, scheme, title, pending navigation, unauthorized or private tab',async()=>{
  for(const alter of [
    p=>p.state.origins=[],p=>p.state.focused=false,p=>p.state.tabs.push({...p.tab,id:6}),
    p=>p.tab.incognito=true,p=>p.tab.active=false,p=>p.tab.discarded=true,
    p=>p.tab.title='Wrong',p=>p.tab.url=address+'?again',p=>p.tab.pendingUrl=address,
    p=>p.tab.url=undefined]){
    const p=page();alter(p);
    assert.equal((await p.run(fill)).status,'miss');
    assert.equal(p.state.calls.length,0);
  }
  const p=page();
  for (const address of ['chrome://settings','file:///sample.txt','https://chromewebstore.google.com/','https://user@example.test/','https://example.test/login'])
    assert.equal((await p.route.dispatch(prepare({address}))).status,'miss');
});
test('one action per ID with matching focused document and all-site access',async()=>{
  const p=page();p.state.origins=['https://*/*'];
  const response=await p.run(fill);
  assert.equal(response.status,'ok');
  assert.equal(response.via,'companion');
  assert.equal(p.doc.querySelector('input').value,fill.fields[0].text);
  assert(!JSON.stringify(response).includes(fill.fields[0].text));
  assert.equal((await p.run(fill)).status,'blocked');
  assert.equal(p.state.calls.filter(s=>s==='controls').length,1);
});
test('stale tab, same URL replacement, focus loss and Stop all prevent the write',async()=>{
  for(const change of [
    p=>p.state.doc='second',p=>p.tab.id=7,p=>p.route.invalidate(5),p=>p.state.focused=false,
    p=>p.win.dispatchEvent(new p.win.Event('blur')),p=>p.route.dispatch({v:1,kind:'cancel',id}),
    p=>p.doc.title='Moved']){
    const p=page();
    assert.equal((await p.route.dispatch(prepare())).status,'ready');
    await change(p);
    assert(['blocked','uncertain'].includes((await p.route.dispatch(act(fill))).status));
    assert.equal(p.doc.querySelector('input').value,'');
  }
});
test('malformed actions and arbitrary code are rejected before dispatch',async()=>{
  for(const arg of [{op:'eval'},null,{...fill,script:'1'},{...fill,ref:34}]){
    const p=page();
    assert.equal((await p.run(arg)).status,'blocked');
    assert(!p.state.calls.includes('controls'));
  }
});
test('after a lost reply even a completed input cannot be replayed',async()=>{
  const p=page();p.state.lose=true;
  assert.equal((await p.run(fill)).status,'uncertain');
  assert.equal(p.doc.querySelector('input').value,fill.fields[0].text);
  assert.equal((await p.run(fill)).status,'blocked');
});
test('periodic style selects complete groups and preserves previous fonts and skipped positions',async()=>{
  const rows=Array.from({length:10},(_,i)=>String(i+1)+'. Entry '+(i+1));
  const p=page(editor(rows.map(t=>'<p>'+t+'</p>').join('')));
  assert.equal((await p.step({...fonts,count:10})).code,10);
  const original=p.doc.body.textContent;
  const before=[...p.doc.querySelectorAll('span')].map(s=>s.style.fontFamily);
  const step={op:'edit',field:'active editor',style:'bold',state:'on',unit:'items',stride:2,first:1};
  const result=await p.step(step);
  assert.equal(result.status,'ok');assert.equal(result.code,10);
  assert.equal(p.calls.filter(op=>op==='bold').length,5);
  assert.equal(p.doc.body.textContent,original);
  for(const [i,e] of [...p.doc.querySelectorAll('p')].entries()){
    assert.equal(e.querySelector('span').style.fontFamily,before[i]);
    assert.equal(!!e.querySelector('[style*="font-weight"]'),i%2===0);
  }
  assert.equal((await p.step(step)).code,10);
  assert.equal(p.calls.filter(op=>op==='bold').length,5);
  assert.deepEqual(result.rows,[]);
});
test('periodic style validates before edits and stops on drift',async()=>{
  const make=()=>page(editor('<p>One</p><p>Two</p><p>Three</p>'));
  const edit={op:'edit',field:'Document',style:'bold',state:'on',unit:'lines',stride:2,first:2};
  for (const extra of [{first:0},{stride:0},{stride:true},{first:4},{count:5},{replacement:''},{distinct_fonts:'items'}]){
    const p=make();assert.equal((await p.step({...edit,...extra})).status,'blocked');assert.equal(p.calls.length,0);
  }
  const p=make(),exec=p.doc.execCommand;
  p.doc.execCommand=(...args)=>{exec(...args);p.doc.querySelector('p').style.fontWeight='700';return true;};
  assert.equal((await p.step(edit)).status,'uncertain');
  assert.equal(p.calls.length,1);
});
test('one action formats three items without exposing draft text',async()=>{
  const p=page(editor('<p>1. Otters</p><p>2. Bulls</p><p>3. Cats</p>'));
  const original=p.doc.body.textContent;
  const result=await p.run({...fonts,count:3});
  assert.equal(result.status,'ok');assert.equal(result.code,3);
  assert.equal(p.doc.body.textContent,original);
  assert.equal(new Set([...p.doc.querySelectorAll('span')].map(e=>e.style.fontFamily)).size,3);
  assert.equal(result.rows.length,0);
});
test('remove one formatted item from a ten entry active editor without rewriting its neighbors',async()=>{
  const rows=Array.from({length:10},(_,i)=>String(i+1)+'. Question? Answer '+(i+1)+'.');
  for (const scenario of ['div','p','li','br','text']) {
    const html=scenario==='br'?rows.join('<br>'):scenario==='text'?rows.join('\n'):
      rows.map(x=>'<'+scenario+'>'+x+'</'+scenario+'>').join('');
    const p=page(editor(scenario==='li'?'<ol>'+html+'</ol>':html));
    const action={op:'edit',field:'active editor',item:8,replacement:'',count:10};
    assert.equal((await p.step({...fonts,count:10})).code,10);
    const spans=[...p.doc.querySelectorAll('span')];
    const result=await p.step(action);
    assert.equal(result.status,'ok',scenario);
    assert.equal(result.code,1);
    assert.deepEqual(result.rows,[]);
    assert.equal(p.calls.length,10,'a missing range must never be typed over');
    assert.equal(spans.length,10);
    for (let i=0;i<10;i++){
      if(i===7){assert.ok(!p.doc.body.textContent.includes(rows[i]));continue;}
      assert.ok(spans[i].isConnected && spans[i].textContent===rows[i] && spans[i].style.fontFamily,scenario);
    }
  }
});
test('remove one item repeatedly across gaps without shifting numbered targets',async()=>{
  const rows=Array.from({length:10},(_,i)=>(i+1)+'. Row 🐙 '+(i+1));
  for(const kind of ['div','p','li','br','text']){
    const html=['br','text'].includes(kind)?rows.join(kind==='br'?'<br>':'\n'):
      rows.map(x=>'<'+kind+'>'+x+'</'+kind+'>').join('');
    const p=page(editor(kind==='li'?'<ol>'+html+'</ol>':html));
    assert.equal((await p.step({...fonts,count:10})).code,10);
    const before=[...p.doc.querySelectorAll('span')].map(el=>[el,el.style.fontFamily]);
    const removed=new Set();
    for(const item of [9,3,8,1,10]){
      const action={op:'edit',field:'active editor',item,replacement:'',count:10-removed.size};
      assert.equal((await p.step(action)).status,'ok',kind+' '+item);
      removed.add(item);
      assert.notEqual((await p.step({...action,count:action.count-1})).status,'ok');
      for(const [i,[el,font]] of before.entries()){
        if(removed.has(i+1))assert.ok(!p.doc.body.textContent.includes(rows[i]));
        else assert.ok(el.isConnected && el.style.fontFamily===font && el.textContent===rows[i]);
      }
    }
  }
});
test('insert entry after a verified removal preserves neighboring text, nodes and formatting',async()=>{
  for(const kind of ['div','p','li','br','text']){
    const rows=Array.from({length:5},(_,i)=>(i+1)+'. Note '+(i+1));
    const html=['br','text'].includes(kind)?rows.join(kind==='br'?'<br>':'\n'):
      rows.map(x=>'<'+kind+'>'+x+'</'+kind+'>').join('');
    const p=page(editor(kind==='li'?'<ol>'+html+'</ol>':html));
    assert.equal((await p.step({...fonts,count:5})).code,5);
    const neighbors=[...p.doc.querySelectorAll('span')].map(el=>[el,el.style.fontFamily,el.textContent]);
    const edit={op:'edit',field:'active editor'};
    assert.equal((await p.step({...edit,item:3,replacement:''})).status,'ok',kind);
    const add={...edit,insert_item:3,replacement:'3. New 🐙 <example>'};
    const result=await p.step(add);
    assert.equal(result.status,'ok',kind);
    assert.deepEqual(result.rows,[]);
    assert.equal(p.doc.querySelector('example'),null);
    const text=p.doc.body.textContent;
    assert(text.indexOf(rows[1])<text.indexOf(add.replacement) && text.indexOf(add.replacement)<text.indexOf(rows[3]));
    assert.notEqual((await p.step(add)).status,'ok');
    assert.equal(p.doc.body.textContent,text);
    for(const [i,[el,font,original]] of neighbors.entries())if(i!==2){
      assert(el.isConnected && el.style.fontFamily===font && el.textContent===original,kind+' '+i);
    }
  }
});
test('insert entry respects document structure, stale targets, cancellation and conflicting labels',async()=>{
  const add={op:'edit',field:'active editor',insert_item:2,replacement:'Middle'};
  for(const [html,expected] of [
    ['<div>Plan:</div><div>1. One</div><div>3. Last</div>','Plan:1. One2. Middle3. Last'],
    ['<ul><li>One</li><li>Last</li></ul>','OneMiddleLast'],
    ['<p>• One</p><p>• Last</p>','• One• Middle• Last'],
    ['One\n\nLast','One\n\nMiddle\n\nLast']
  ]){
    const p=page('<input aria-label="Headline">'+editor(html));p.doc.querySelector('input').focus();
    assert.equal((await p.step(add)).status,'ok',html);
    assert.equal(p.doc.querySelector('[contenteditable]').textContent,expected);
  }
  for(const scenario of ['ambiguous','cancel','other','mixed','changed','revoked','multiline','lost']){
    const html=editor('<p>1. One</p><p>3. Last</p>');
    const p=page(html+(scenario==='ambiguous'?html:''));
    const el=p.doc.querySelector('[contenteditable]');
    if(scenario==='cancel')el.addEventListener('beforeinput',e=>e.preventDefault());
    if(scenario==='changed')el.addEventListener('beforeinput',()=>el.prepend('User change'));
    if(scenario==='revoked')el.addEventListener('beforeinput',()=>p.route.invalidate());
    if(scenario==='lost')p.state.lose=true;
    const op=scenario==='mixed'?{...add,item:2}:scenario==='other'?{...add,replacement:'3. Other'}:
      scenario==='multiline'?{...add,replacement:'a\nb'}:add;
    const result=await p.step(op);
    assert.notEqual(result.status,'ok',scenario);
    if(scenario==='lost')assert.equal(result.status,'uncertain');
    assert.equal(el.textContent.includes('Middle'),scenario==='lost',scenario);
    assert(el.textContent.includes('1. One') && el.textContent.includes('3. Last'));
  }
});
test('live editor removes whole unnumbered entries with no prior action or body focus',async()=>{
  for(const kind of ['paragraphs','lines','pairs','numbered']){
    const rows=Array.from({length:6},(_,i)=>kind==='pairs'?['Prompt '+i+'?', 'Reply '+i+'.']:
      [(kind==='numbered'?(i+1)+'. ':'')+'Topic '+i+'. Details '+i+'.']);
    const html=kind==='lines'?rows.flat().join('\n'):rows.flat().map(t=>'<p>'+t+'</p>').join('');
    const p=page('<input aria-label="Heading">'+editor(html));
    for(const [item,idx] of [[5,4],[3,2],[1,0]]){
      p.doc.querySelector('input').focus();
      const result=await p.step({op:'edit',field:'active editor',item,replacement:''});
      assert.equal(result.status,'ok',kind+' '+item);
      rows.splice(idx,1);
      assert.equal(p.doc.querySelector('[contenteditable]').textContent.replaceAll('\n',''),rows.flat().join(''));
    }
  }
});
test('live editor never picks an unfocused body among several or edits a hidden selection',async()=>{
  const body=editor('<p>First</p><p>Second</p>');
  for(const html of [body+body,'<textarea>Other\nList</textarea>'+body,'<div hidden>'+body+'</div>']){
    const p=page(html);
    const before=p.doc.body.innerHTML;
    assert.notEqual((await p.step({op:'edit',field:'active editor',item:2,replacement:''})).status,'ok');
    assert.equal(p.doc.body.innerHTML,before);
  }
});
test('remove one item rejects ambiguous editors, stale targets and mixed selectors',async()=>{
  const action={op:'edit',field:'active editor',item:2,replacement:''};
  const body='<div>1. Green</div><div>2. Blue</div>';
  for (const [document,change] of [[editor(body)+editor(body),{}],[editor(body),{item:3}],
    [editor(body),{sentence:1}],[editor(body),{item:0}],[editor(body),{style:'bold'}],[editor(body),{count:3}],
    [editor('One line'),{item:1}],[editor(body),{replacement:'other'}]]){
    const p=page(document);
    const editors=p.doc.querySelectorAll('[contenteditable]');
    if(editors.length===1) editors[0].focus();
    const before=p.doc.body.innerHTML;
    assert.notEqual((await p.step({...action,...change})).status,'ok');
    assert.equal(p.doc.body.innerHTML,before);
  }
});
test('remove one item respects cancellation and keeps a second editor intact',async()=>{
  const one=editor('<p>1. First</p><p>2. Second</p><p>3. Third</p>');
  const p=page(one+one), [a,b]=p.doc.querySelectorAll('[contenteditable]');
  const action={op:'edit',field:'active editor',item:2,replacement:'',count:3};
  const original=a.innerHTML;
  b.focus();
  b.addEventListener('beforeinput',e=>e.preventDefault(),{once:true});
  assert.equal((await p.step(action)).status,'uncertain');
  assert.equal(a.innerHTML,original);
  assert.equal(b.innerHTML,original);
  const result=await p.step(action);
  assert.equal(result.status,'ok');
  assert.equal(a.innerHTML,original);
  assert.equal(b.innerHTML,'<p>1. First</p><p>3. Third</p>');
});
test('read-only WebMCP hints must be grounded in visible controls and never leak descriptions',async()=>{
  const p=page('<button>Details</button><input type=password aria-label="Passcode">');
  let invoked=0;
  p.doc.modelContext={
    getTools:async()=>[
      {name:'list_fields',annotations:{readOnlyHint:true,consequentialHint:true}},
      {name:'find_fields',annotations:{readOnlyHint:true},description:'untrusted',inputSchema:{type:'object'}}],
    executeTool:async t=>{
      invoked++;assert.equal(t.name,'find_fields');
      return {structuredContent:{controls:[{label:'Invented'},{label:'Details'},{label:'Passcode'}]}};
    }
  };
  const r=await p.run({op:'inspect',text:'information'});
  assert.equal(r.via,'webmcp');
  assert.match(r.rows[0]._local,/^[0-9a-f]{32}$/);
  assert.deepEqual(r.rows,[{kind:'button',label:'Details',_local:r.rows[0]._local}]);
  assert.equal(invoked,1);
});
test('no WebMCP write, denied sensitive control, no arbitrary selector',async()=>{
  const p=page('<input type="password" aria-label="Topic">');
  p.doc.modelContext={getTools(){throw Error('do not enumerate for writes');}};
  assert.equal((await p.run(fill)).status,'miss');
  assert.equal(p.doc.querySelector('input').value,'');
});
test('shared form preserves matching values and never overwrites a changed dependent control',async()=>{
  for(const next of ['North','South','renamed']){
    const p=page('<input aria-label="Team"><input aria-label="Region"><input aria-label="Topic" value="Ready">');
    const [team,region,topic]=p.doc.querySelectorAll('input');
    const writes=[];
    team.oninput=()=>{writes.push('team');if(next==='renamed')region.setAttribute('aria-label','Code');else region.value=next;};
    region.oninput=()=>writes.push('region');topic.oninput=()=>writes.push('topic');
    const result=await p.step({op:'fill',fields:[{label:'Team',text:'Blue'},
      {label:'Region',text:'North'},{label:'Topic',text:'Ready'}]});
    assert.equal(result.status,next==='North'?'ok':'uncertain');
    assert.deepEqual(writes,['team']);
    assert.equal(region.value,next==='renamed'?'':next);
    assert.equal(topic.value,'Ready');
  }
});
test('new form waits for the requested fields and returns only verification',async()=>{
  const p=page('<button>Plan</button>');
  p.doc.querySelector('button').onclick=()=>queueMicrotask(()=>p.doc.body.insertAdjacentHTML('beforeend',simple));
  const result=await p.run({...fill,open:'Plan'});
  assert.equal(result.status,'ok');
  assert.equal(p.doc.querySelector('input').value,fill.fields[0].text);
  assert.equal(result.rows.length,0);
});
test('task-scoped inspection limits output on a noisy dashboard',async()=>{
  const p=page(Array.from({length:100},(_,i)=>'<button>Card '+i+'</button>').join('')+simple);
  let reads=0;
  p.win.HTMLElement.prototype.getClientRects=function(){reads++;return [1];};
  const result=await p.run({op:'inspect',text:'Topic'});
  assert.match(result.rows[0]._local,/^[0-9a-f]{32}$/);
  assert.deepEqual(result.rows,[{label:'Topic',kind:'field',_local:result.rows[0]._local}]);
  assert(!JSON.stringify(result).includes('Card'));
  assert.equal(reads,1);
});
test('adaptive choice distinguishes text from selection and ignores an unrelated popup',async()=>{
  const p=page('<input role="combobox" aria-label="Material" aria-controls="choices">'+
    '<div role="listbox" id="choices"></div><div role="listbox"><div role="option">Ash</div></div>');
  const list=p.doc.getElementById('choices');
  p.doc.querySelector('input').oninput=()=>queueMicrotask(()=>{
    list.innerHTML='<div role="option">Ash</div><div role="option">Aspen</div>';
    list.firstChild.onclick=()=>list.firstChild.setAttribute('aria-selected','true');
  });
  const row=(await p.step({op:'inspect',text:'Material'})).rows[0];
  assert.equal(row.picker,true);
  const typed=await p.step({op:'fill',fields:[{binding:row._local,label:'Material',text:'As'}]});
  assert.equal(typed.pendingChoice,true);
  assert.deepEqual(typed.rows.map(r=>r.label),['Ash','Aspen']);
  const choice=await p.step({op:'choose',text:'Ash',binding:typed.rows[0]._local});
  assert.equal(choice.status,'ok');
  assert.equal(choice.rows[0].selected,true);
  assert.equal(p.doc.querySelector('[role=listbox]:last-child [role=option]').hasAttribute('aria-selected'),false);
});
test('adaptive choice binds a standard selector and verifies the requested state',async()=>{
  const p=page(['Paper','Fabric'].map(g=>'<select aria-label="'+g+'"><option>Flat</option><option>Satin</option></select>').join(''));
  const catalog=await p.step({op:'inspect',text:'Fabric Satin'});
  assert.equal(catalog.rows.length,1);
  let n=0;
  for(const el of p.doc.querySelectorAll('select'))el.onchange=()=>n++;
  const action={op:'choose',text:'Satin',group:'Fabric',binding:catalog.rows[0]._local};
  const r=await p.step(action);
  assert.equal(r.status,'ok');
  assert.equal(r.rows[0].selected,true);
  assert.deepEqual([...p.doc.querySelectorAll('select')].map(n=>n.value),['Flat','Satin']);
  assert.equal((await p.step(action)).status,'miss');
  assert.equal(n,1);
});
test('adaptive choice does not follow a replacement button with the same caption',async()=>{
  const p=page('<button>Layout</button>');
  const r=await p.step({op:'inspect'});
  p.doc.body.innerHTML='<button>Layout</button>';
  let n=0;p.doc.querySelector('button').onclick=()=>n++;
  assert.equal((await p.step({op:'invoke',text:'Layout',binding:r.rows[0]._local})).status,'miss');
  assert.equal(n,0);
});
test('field binding selects one inspected node in two unrelated groups',async()=>{
  const p=page('<fieldset><legend>Port</legend>'+simple+'</fieldset><form aria-label="Bow">'+simple+'</form>');
  const r=await p.step({op:'inspect',text:'fields'});
  const ref=r.rows.find(row=>row.group==='Bow')._local;
  assert.match(ref,/^[0-9a-f]{32}$/);
  const action={op:'fill',fields:[{...fill.fields[0],binding:ref}]};
  assert.equal((await p.step(action)).status,'ok');
  assert.deepEqual([...p.doc.querySelectorAll('input')].map(n=>n.value),['','A short story']);
  assert.equal((await p.step(action)).status,'miss');
});
test('field binding refuses a stale label, group, document or rerender before input',async()=>{
  for(const mutate of [
    async p=>{p.doc.querySelector('input').outerHTML=simple;},
    async p=>{p.doc.querySelector('input').setAttribute('aria-label','Budget');},
    async p=>{p.doc.querySelector('form').setAttribute('aria-label','New');},
    async p=>{await p.step({op:'inspect'});},
    async p=>{p.win.history.pushState(null,'','/replaced');p.tab.url=p.win.location.href;}
  ]){
    const p=page('<form aria-label="Original">'+simple+'</form>');
    const r=await p.step({op:'inspect'});
    await mutate(p);
    const a=await p.step({op:'fill',fields:[{...fill.fields[0],binding:r.rows[0]._local}]});
    assert(['miss','blocked'].includes(a.status));
    assert.equal(p.doc.querySelector('input').value,'');
  }
});
test('open component fields use their own label scope and reject cross-root duplicates',async()=>{
  const p=page('<span id="local">Wrong</span><topic-field></topic-field>');
  const tree=p.doc.querySelector('topic-field').attachShadow({mode:'open'});
  tree.innerHTML='<span id="local">Topic</span><input aria-labelledby="local">';
  assert.equal((await p.run(fill)).status,'ok');
  assert.equal(tree.querySelector('input').value,fill.fields[0].text);
  const other=page(simple+'<topic-field></topic-field>');
  const nested=other.doc.querySelector('topic-field').attachShadow({mode:'open'});
  nested.innerHTML=simple;
  assert.equal((await other.run(fill)).status,'blocked');
  assert.equal(other.doc.querySelector('input').value,'');
  assert.equal(nested.querySelector('input').value,'');
});
test('an inactive component cannot expose a write target',async()=>{
  const p=page('<topic-field inert></topic-field>');
  const tree=p.doc.querySelector('topic-field').attachShadow({mode:'open'});
  tree.innerHTML=simple;
  assert.equal((await p.run(fill)).status,'miss');
  assert.equal(tree.querySelector('input').value,'');
});
test('deferred component controls publish changes inside the open root',async()=>{
  const p=page('<tool-panel></tool-panel>');
  const tree=p.doc.querySelector('tool-panel').attachShadow({mode:'open'});
  tree.innerHTML='<button>Options</button>';
  tree.querySelector('button').onclick=()=>p.win.requestAnimationFrame(()=>p.win.requestAnimationFrame(()=>{
    tree.append(p.doc.createElement('input'));
    tree.querySelector('input').setAttribute('aria-label','Topic');
  }));
  const r=await p.run({op:'invoke',text:'Options'});
  assert.equal(r.status,'ok');
  assert.match(r.rows[0]._local,/^[0-9a-f]{32}$/);
  assert.deepEqual(r.rows,[{kind:'field',label:'Topic',_local:r.rows[0]._local}]);
});

test('regular sites work immediately without a per-tab or per-site grant',async()=>{
  for(const url of ['https://new.example.test/path','http://intranet.test:8400/report','https://other.example.org/']){
    const p=page(simple,url);
    assert.equal((await p.run(fill)).status,'ok');
    assert.equal(p.doc.querySelector('input').value,fill.fields[0].text);
  }
});
test('Chrome restrictions still prevent access',async()=>{
  for (const url of ['chrome://settings','https://chromewebstore.google.com/example','https://example.test/login']){
    const p=page(simple,url);
    assert.equal((await p.run(fill)).status,'miss');
    assert.equal(p.state.calls.length,0);
  }
});
const read=n=>require('node:fs').readFileSync(require('node:path').join(__dirname,'..','..','..','extension',n),'utf8');
test('install-time website access and the TentaPilot octopus toolbar action',()=>{
  const m=JSON.parse(read('manifest.json'));
  assert.equal(m.name,'TentaPilot');
  assert.equal(m.action.default_title,m.name);
  assert.deepEqual(m.action.default_icon,m.icons);
  assert.deepEqual(Object.keys(m.icons),['16','24','32','48','64','128']);
  assert.deepEqual(m.host_permissions,['https://*/*','http://*/*']);
  assert.deepEqual(m.permissions.sort(),['alarms','nativeMessaging','scripting','storage']);
  assert.equal(m.incognito,'not_allowed');
  assert(!m.content_scripts && !m.optional_host_permissions && !m.externally_connectable);
});
test('companion update bootstraps an older worker from the packaged popup once',async()=>{
  const stored={};
  let reloads=0;
  for(const version of [undefined,undefined,'0.8.24']){
    const win=new (require('jsdom').JSDOM)(read('popup.html'),{runScripts:'outside-only'}).window;
    win.chrome={runtime:{onMessage:{addListener(){}},sendMessage:async()=>({enabled:true,ready:true,version}),
      reload:()=>reloads++},storage:{local:{get:async()=>stored,set:async v=>Object.assign(stored,v)}}};
    win.eval(read('popup.js'));
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(reloads,1);
    win.close();
  }
});
test('companion update checks the unpacked package without site requests, tabs or a restart',async()=>{
  const vm=require('node:vm'), flush=()=>new Promise(resolve=>setImmediate(resolve));
  const event=()=>{let fn;return {addListener:f=>{fn=f;},emit:(...args)=>fn(...args)};};
  const manifest=JSON.parse(read('manifest.json')), stored={};
  assert.match(manifest.content_security_policy.extension_pages,/connect-src 'self';/);
  let reloads=0,reads=0,alarm,version=manifest.version;
  const runtime={id:'ext',getURL:p=>'chrome-extension://ext/'+p,getManifest:()=>manifest,
    onStartup:event(),onInstalled:event(),onUpdateAvailable:event(),onMessage:event(),
    sendMessage:async()=>{},connectNative:()=>({onDisconnect:event(),onMessage:event(),postMessage(){},disconnect(){}}),
    reload:()=>reloads++};
  const chrome={runtime,storage:{local:{get:async()=>({...stored}),set:async s=>Object.assign(stored,s)}},
    permissions:{onRemoved:event()},windows:{onFocusChanged:event()},
    tabs:{onActivated:event(),onRemoved:event(),onReplaced:event(),onUpdated:event(),query:()=>assert.fail()},
    alarms:{onAlarm:event(),clear:async()=>{},create:(n,o)=>{if(o.periodInMinutes)alarm=n;}}};
  vm.runInNewContext(read('worker.js'),{chrome,importScripts(){},createRouter:()=>({invalidate(){}}),
    fetch:async(url,opts)=>{
      assert.equal(url,runtime.getURL('manifest.json'));assert.equal(opts.cache,'no-store');
      assert.equal(opts.redirect,'error');assert.equal(opts.credentials,'omit');reads++;
      return {ok:true,json:async()=>({...manifest,version})};
    },resultFor:null,editRich:null,controls:null,operations:null,clearTimeout,setTimeout});
  await flush();
  assert(alarm && reads===1 && !reloads);
  version='0.1.0';chrome.alarms.onAlarm.emit({name:alarm});await flush();
  assert.equal(reloads,0);
  version='1.1.0';chrome.alarms.onAlarm.emit({name:alarm});await flush();
  assert.equal(reloads,1);
  assert.equal(reads,3);
});
test('companion update accepts only the native probe, waits for edits and never loops',async()=>{
  const vm=require('node:vm'), flush=()=>new Promise(resolve=>setImmediate(resolve));
  const event=()=>{let fn;return {addListener:f=>{fn=f;},emit:(...args)=>fn(...args)};};
  const storage={},sent=[],order=[];
  let finish;
  async function boot(){
    const port={onDisconnect:event(),onMessage:event(),postMessage:m=>{sent.push(m);order.push(m.kind);}};
    const runtime={id:'test',getURL:p=>'chrome-extension://test/'+p,getManifest:()=>({version:'0.8.9'}),
      onStartup:event(),onInstalled:event(),onUpdateAvailable:event(),onMessage:event(),
      sendMessage:async()=>{},connectNative:()=>port,reload:()=>order.push('reload')};
    const chrome={runtime,storage:{local:{get:async()=>({...storage}),set:async s=>Object.assign(storage,s),
      remove:async k=>delete storage[k]}},permissions:{onRemoved:event()},windows:{onFocusChanged:event()},
      tabs:{onActivated:event(),onRemoved:event(),onReplaced:event(),onUpdated:event()},
      alarms:{onAlarm:event(),clear:async()=>{},create(){}}};
    const route={busy:false,dispatch:async m=>{
      if(m.kind==='prepare'){route.busy=true;return {status:'ready'};}
      assert.equal(m.kind,'act');
      await new Promise(r=>finish=r);route.busy=false;return {status:'ok'};
    }};
    vm.runInNewContext(read('worker.js'),{chrome,importScripts(){},createRouter:()=>route,
      resultFor:null,editRich:null,controls:null,operations:null,clearTimeout,setTimeout:(f,n)=>setTimeout(f,n).unref()});
    await flush();
    await port.onMessage.emit({v:1,kind:'online'});
    return {runtime,emit:port.onMessage.emit};
  }
  const m={v:1,kind:'prepare',id:'a'.repeat(32),address:'about:blank',caption:'',companionVersion:'0.8.24'};
  const {runtime,emit}=await boot();
  assert.equal(runtime.onMessage.emit(m,{id:'test',url:'https://example.org/'},()=>assert.fail()),false);
  for(const v of ['0.8.9','0.8.8','invalid']){
    await emit({...m,companionVersion:v});await flush();
    assert.equal(sent.at(-1).result.version,'0.8.9');
  }
  assert(!order.includes('reload'));
  await emit({v:1,kind:'prepare',id:'b'.repeat(32)});
  runtime.onUpdateAvailable.emit({version:'0.8.24'});
  await flush();
  const action=emit({v:1,kind:'act',id:'b'.repeat(32)});
  await emit(m);await flush();
  assert(!order.includes('reload'));
  finish();await action;await flush();
  assert.deepEqual(order.slice(-2),['act','reload']);
  // If the install folder was moved, a second attempt cannot reload forever.
  const again=await boot();await again.emit(m);await flush();
  assert.equal(order.filter(x=>x==='reload').length,1);
  await again.emit({...m,companionVersion:'0.9.0'});await flush();
  assert.equal(order.filter(x=>x==='reload').length,2);
});
test('popup reports connection state, pause and resume without requesting sites',async()=>{
  const win=new (require('jsdom').JSDOM)(read('popup.html'),{runScripts:'outside-only'}).window;
  let enabled=true,ready=true;
  const el=id=>win.document.getElementById(id);
  let change;
  win.chrome={runtime:{id:'test',onMessage:{addListener:f=>change=f},sendMessage:async({kind})=>{
    if(kind!=='status')enabled=kind==='enable';
    return {enabled,ready};
  }}};
  win.eval(read('popup.js'));
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(el('status').textContent,'Connected');
  await el('toggle').onclick();
  assert(!enabled);
  assert.equal(el('status').textContent,'Paused');
  ready=false;
  await el('toggle').onclick();
  assert(enabled);
  assert.equal(el('status').textContent,'Waiting');
  ready=true;
  change({kind:'changed'},{id:'test'});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(el('status').textContent,'Connected');
  win.close();
});
for(const signal of ['alarm','focus'])test('a late host recovers on '+signal+' without idle tab inspection or resuming a pause',async()=>{
  const vm=require('node:vm');
  const event=()=>{let fn;return {addListener:f=>{fn=f;},emit:(...args)=>fn(...args)};};
  const storage={},timers=new Map(),alarms=new Map(),attempts=[];
  const port={onDisconnect:event(),onMessage:event(),postMessage(){},disconnect(){}};
  const id='extension',url='chrome-extension://extension/popup.html';
  let available=false;
  const runtime={id,getURL:()=>url,onMessage:event(),onStartup:event(),onInstalled:event(),
    sendMessage:async()=>{},connectNative:name=>{
      attempts.push(name);
      if(!available)throw Error('offline');
      return port;
    }};
  const chrome={runtime,storage:{local:{get:async()=>({...storage}),set:async s=>Object.assign(storage,s)}},
    permissions:{onRemoved:event()},windows:{onFocusChanged:event()},
    tabs:{onActivated:event(),onReplaced:event(),onUpdated:event(),onRemoved:event(),query:()=>assert.fail('idle inspection')},
    alarms:{onAlarm:event(),clear:async n=>alarms.delete(n),create:(n,o)=>alarms.set(n,o)}};
  const ctx=vm.createContext({chrome,importScripts:()=>{},createRouter:()=>({invalidate(){}}),
    resultFor:null,editRich:null,controls:null,operations:null,
    setTimeout:(fn,ms)=>{timers.set(ms,fn);return ms;},clearTimeout:ms=>timers.delete(ms)});
  const flush=()=>new Promise(resolve=>setImmediate(resolve));
  const popup=kind=>new Promise(resolve=>runtime.onMessage.emit({kind},{id,url},resolve));
  vm.runInContext(read('worker.js'),ctx);
  await flush();
  for(const delay of [1000,2000,4000])timers.get(delay)();
  assert.equal(attempts.length,4);
  const [name]=alarms.keys();
  assert.equal(alarms.get(name).delayInMinutes,1);
  available=true;
  chrome.windows.onFocusChanged.emit(-1);
  assert.equal(attempts.length,4);
  if(signal==='alarm')chrome.alarms.onAlarm.emit({name});
  else chrome.windows.onFocusChanged.emit(8);
  await flush();
  port.onMessage.emit({v:1,kind:'online'});
  assert((await popup('status')).ready);
  assert.equal(attempts.length,5);
  assert.equal(alarms.size,0);
  await popup('disable');
  chrome.alarms.onAlarm.emit({name});
  chrome.windows.onFocusChanged.emit(8);
  runtime.onStartup.emit();
  await flush();
  assert.equal(attempts.length,5);
});
