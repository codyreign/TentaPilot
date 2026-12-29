'use strict';

// No selectors, script, URLs or keyboard sequences from the model. Only fixed
// operations on visible controls in the document proven by the outer bridge.
async function controls({step,url,title,hints=[],ticket}) {
  const miss = {status:'miss'}, blocked = {status:'blocked'}, uncertain = {status:'uncertain'};
  const current = () => location.href === url && document.title === title &&
    document.hasFocus() && document.visibilityState === 'visible' &&
    (!ticket || (globalThis.__tentaPilotTicket===ticket && Date.now() < Number(ticket.split('.')[1])));
  if (!current()) return blocked;
  const clean = v => String(v || '').replace(/\s+/g,' ').trim();
  const key = v => clean(v).toLowerCase();
  const unsafe = /@|[\x00-\x1f\u202a-\u202e\u2066-\u2069]|https?:|sk-|token|secret|password|passcode|pin code|verification|sign[ -]?in|log[ -]?in|captcha|passkey|authenticat|security|credentials|one.time|recovery|accounts|permissions?|wallet|banking|cc-|credit.?card|card.?number|card.?holder|card.?expiry|billing|cvv|cvc|social security|private key|administrator|firewall|protection|reset|remove|erase|delete|factory|install|restart|shut down|allow access|remote desktop|developer mode|registry|encrypt|execute|upload|share|checkout|check out|place order|subscribe|purchase|(?:^|\s)(?:otp|buy|pay|order|submit|send|post|publish|transfer|approve|authorize|confirm)(?:\s|$)/i;
  const inactive = '[hidden],[disabled],[inert],[aria-hidden=true],[aria-disabled=true]';
  // Keep the lookup local to the action. A component can be replaced even
  // when its page URL and label stay identical.
  const roots = () => {
    const list=[document];
    for (const tree of list) {
      for (const el of tree.querySelectorAll('*')) {
        if (el.shadowRoot) list.push(el.shadowRoot);
      }
    }
    return list;
  };
  const initialTrees=roots();
  const scope=globalThis.__tentaPilotModal(initialTrees);
  if(scope.ambiguous)return blocked;
  if(step.op!=='inspect' && !scope.fresh)return {status:'dialog'};
  const disclosure = el => el.matches('details > summary') &&
    el.parentElement.querySelector(':scope > summary')===el ? el.parentElement : null;
  const visible = el => {
    if (!el.isConnected || !scope.allows(el)) return false;
    for(let node=el;node;node=node.getRootNode().host) {
      if (node.closest(inactive)) return false;
      for(let box=node.parentElement?.closest('details:not([open])');box;
          box=box.parentElement?.closest('details:not([open])')){
        if(!box.querySelector(':scope > summary')?.contains(node))return false;
      }
      const s=getComputedStyle(node);
      if(s.visibility!=='visible' || s.display==='none' || s.opacity==='0' ||
          (!node.getClientRects().length && (node===el || s.display!=='contents')))return false;
    }
    return true;
  };
  const role = el => {
    const r = el.getAttribute('role');
    if (el.matches('input[type=hidden],input[type=password],input[type=file],input[type=image]')) return '';
    if (el.isContentEditable || el.matches('textarea,input:not([type]),input:is([type=text],[type=email],[type=search],[type=url],[type=tel])')) return 'field';
    if (el.matches('input[type=checkbox]') || ['switch','checkbox','menuitemcheckbox'].includes(r)) return 'toggle';
    if (el.matches('input[type=range],input[type=number]') || r === 'slider') return 'range';
    if (el.matches('input[type=radio],option') || ['radio','option','tab','menuitemradio'].includes(r)) return 'option';
    if (el.hasAttribute('aria-expanded') || disclosure(el)) return 'group';
    if (el.matches('button,a[href],input[type=button]') || ['button','link','menuitem'].includes(r)) return 'button';
    return '';
  };
  const iconLabel = el => {
    // A unique visible image can supply a control's accessible name. Never
    // infer names from URLs or hidden metadata, or label an edit this way.
    const icons=el.querySelectorAll('img[alt]');
    return icons.length===1 && visible(icons[0]) ? icons[0].getAttribute('alt') : '';
  };
  const label = (el,kind) => clean(el.getAttribute('aria-label') ||
    (el.getAttribute('aria-labelledby') || '').split(/\s+/).map(id => el.getRootNode().getElementById(id)?.textContent || '').join(' ').trim() ||
    el.labels?.[0]?.textContent || el.getAttribute('placeholder') || el.getAttribute('data-placeholder') || el.title ||
    (kind === 'field' ? '' : clean(el.innerText || el.textContent) ||
      (kind==='button' || kind==='group' ? iconLabel(el) : '')));
  const safe = (el,kind,name) => name && name.length <= 100 && !unsafe.test(name) &&
    !unsafe.test([el.name,el.autocomplete,el.getAttribute('type'),el.getAttribute('aria-description')].join(' ')) &&
    !el.matches('[readonly],[aria-readonly=true]') &&
    !(kind === 'field' && (el.closest('form')?.querySelector('input[type=password]') ||
       el.getAttribute('autocomplete')?.includes('cc-')));
  if(step.op==='contact'){
    // Private autocomplete inside one already focused, empty input. Never
    // enumerate unrelated people, invoke a suggestion, or return addresses.
    const el=document.activeElement;
    if(Object.keys(step).some(k=>!['op','text','field','provisional','onlySuggested','alternative'].includes(k)) ||
       typeof step.text!=='string' || typeof step.field!=='string' ||
       !/^[a-z0-9][a-z0-9._-]{2,63}(?:@[a-z0-9.-]{1,176}\.[a-z]{2,24})?$/i.test(step.text))return blocked;
    if(!el?.matches('input') || role(el)!=='field' ||
       !el.matches('[role=combobox],[aria-autocomplete],[aria-controls],[aria-owns],[aria-activedescendant]'))return miss;
    const valid=value=>current() && document.activeElement===el && visible(el) && el.value===value &&
      role(el)==='field' && key(label(el,'field'))===key(step.field) && safe(el,'field',step.field);
    if(!valid(''))return blocked;
    const [local,domain]=step.text.toLowerCase().split('@');
    const names=[local];
    if('alternative' in step){
      // Only locally observed choices count. Never invent an address from
      // edit distance and never use a variant as a literal fallback.
      if(step.onlySuggested!==true || !domain || typeof step.alternative!=='string')return blocked;
      const [other,host,...extra]=step.alternative.toLowerCase().split('@');
      const a=local.replaceAll('.',''),b=other.replaceAll('.','');
      if(extra.length || host!==domain || !/^[a-z]{7,64}$/.test(a) || !/^[a-z]{7,64}$/.test(b) ||
         a.slice(0,4)!==b.slice(0,4) || a===b || Math.abs(a.length-b.length)>1)return blocked;
      let i=0;
      while(a[i]===b[i])i++;
      if(a.slice(i+Number(a.length>=b.length))!==b.slice(i+Number(b.length>=a.length)))return blocked;
      names.push(other);
    }
    const lost=()=>({status:'uncertain',phase:!current()?'document':!el.isConnected?'replaced':
      document.activeElement!==el?'focus':!visible(el)?'hidden':'value'});
    const query=local.slice(0,Math.min(4,local.length));
    const set=value=>{
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(el,value);
      el.dispatchEvent(new Event('input',{bubbles:true,composed:true}));
    };
    const resolve=()=>{
      const ids=new Set(['aria-controls','aria-owns'].flatMap(k=>(el.getAttribute(k)||'').split(/\s+/)).filter(Boolean));
      const root=el.getRootNode();
      const lists=Array.from(ids,id=>root.getElementById(id)).filter(n=>n?.matches('[role=listbox]') && visible(n));
      // Some inputs link only the highlighted option. Search its whole
      // list, never assume the highlighted row is the requested contact.
      const active=el.getAttribute('aria-activedescendant');
      const option=active && root.getElementById(active);
      if(option && option.matches('[role=option]') && visible(option)){
        const list=option.closest('[role=listbox]');
        if(list && visible(list) && !lists.includes(list))lists.push(list);
      }
      if(lists.length!==1)return null;
      const options=Array.from(lists[0].querySelectorAll('[role=option]')).filter(visible);
      if(!options.length || options.length>40)return null;
      const matches=new Map();
      for(const row of options){
        const value=clean(row.innerText)+' '+clean(row.getAttribute('aria-label'));
        const addresses=value.matchAll(/(?:^|[\s<(])([\w.+%-]{1,64}@[\w.-]{1,176}\.[a-z]{2,24})(?=$|[\s>),;])/ig);
        for(const [,address] of addresses){
          const [name,host]=address.toLowerCase().split('@');
          if(domain && domain!==host)continue;
          if(names.some(n=>name===n || (!n.includes('.') && name.replaceAll('.','')===n)))
            matches.set(address.toLowerCase(),address);
        }
      }
      if(names.length===1 && domain && matches.has(step.text.toLowerCase()))return step.text;
      if(matches.size===1)return matches.values().next().value;
      return matches.size?'':null;
    };
    set(query);
    // Wait for the associated list, including asynchronously mounted
    // popups. Require agreement on a second paint before using a match.
    const choice=await new Promise(resolveChoice=>{
      let previous,frame;
      const done=value=>{clearTimeout(limit);cancelAnimationFrame(frame);resolveChoice(value);};
      const check=()=>{
        if(!valid(query))return done(null);
        const match=resolve();
        if(match!==null && match===previous)return done(match);
        previous=match;
        frame=requestAnimationFrame(check);
      };
      const limit=setTimeout(()=>done(null),domain && !step.onlySuggested?250:650);
      check();
    });
    if(!valid(query))return lost();
    // A prefix can query a known contact, never supply a literal on a miss.
    // An empty string denotes ambiguous matches, distinct from no match.
    const selected=choice ?? (domain && !step.provisional && !step.onlySuggested?step.text:'');
    set(selected);
    if(!valid(selected))return lost();
    return selected?{status:'ok',code:1}:blocked;
  }
  const query=key(step.text);
  const terms=query.split(/\s+/);
  // Speech and UI labels can differ by a letter. A near match is discovery
  // evidence only, never an authorization to click or a replacement label.
  const nearby=new WeakSet();
  const multi=step.op==='inspect' && terms.filter(t=>t.length>=4).length>=2;
  const oneEdit=(a,b)=>{
    if (Math.abs(a.length-b.length)>1)return false;
    let i=0;
    while (i<a.length && a[i]===b[i])i++;
    return a.slice(i+Number(a.length>=b.length))===b.slice(i+Number(b.length>=a.length));
  };
  const relevant=item=>{
    if(scope.root)return true;
    if (query==='fields')return item.kind==='field';
    if (hints.includes(item.label))return true;
    const label=key([item.kind,item.label,item.group].join(' '));
    const missing=terms.filter(t=>!label.includes(t));
    if (!missing.length)return true;
    if (!multi || missing.length!==1 || !/^\p{L}{6,}$/u.test(missing[0]) ||
        !key(item.label).split(/[^\p{L}]+/u).some(word=>oneEdit(missing[0],word)))return false;
    nearby.add(item);
    return true;
  };
  const fillKeys=new Set(step.op==='fill' && Array.isArray(step.fields)?step.fields.map(f=>key(f.label)):[]);
  const groupName=el=>{
    const box=el.parentElement?.closest('fieldset,[role=dialog],[role=toolbar],[role=group],form');
    const name=clean(box?.getAttribute('aria-label') || box?.querySelector(':scope > legend')?.textContent);
    return name && !unsafe.test(name) && name.length<=54 ? name : '';
  };
  // One inspection in the isolated extension world. Never put a handle on
  // a DOM node or store user text. A new document cannot inherit this map.
  const prior=globalThis.__tentaPilotControls;
  const handles=new Map();
  if(step.op!=='field_state')globalThis.__tentaPilotControls=handles;
  const remember=(item,el)=>{
    if(typeof WeakRef!=='function')return item;
    const id=Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,'0')).join('');
    handles.set(id,{node:new WeakRef(el),group:groupName(el),owner:new WeakRef(el.parentNode),
      expires:performance.now()+40000,url:location.href});
    return {...item,_local:id};
  };
  const bound=(el,field)=>{
    if (!('binding' in field)) return true;
    const entry=prior?.get(field.binding);
    return !!entry && entry.node.deref()===el && entry.owner.deref()===el.parentNode && entry.group===groupName(el) &&
      entry.expires>performance.now() && entry.url===location.href && el.isConnected;
  };
  function catalogue(fieldsOnly=false,trees=roots()) {
    const selector = fieldsOnly ? 'input,textarea,[contenteditable]' : 'button,a[href],details > summary,select,textarea,input,[role],[aria-expanded],[contenteditable]';
    const rows = [];
    for (const tree of trees) for (const el of tree.querySelectorAll(selector)) {
      if(el.matches('select:not([multiple])') && step.op!=='fill'){
        const group=label(el,'field');
        if(!group || group.length>54 || !safe(el,'field',group) || !visible(el))continue;
        for(const option of el.options){
          const name=clean(option.label);
          if(option.closest(inactive) || !safe(option,'option',name))continue;
          const item={kind:'option',label:name,group,selected:option.selected};
          if(step.op!=='inspect' || relevant(item))rows.push({item,el:option,owner:el});
        }
        continue;
      }
      if(el.matches('option'))continue;
      const kind = role(el);
      if (!kind || (fieldsOnly && kind !== 'field')) continue;
      const name = label(el,kind);
      if(step.op==='field_state' && key(name)!==key(step.field))continue;
      if (step.op==='fill' && !(kind==='field' && fillKeys.has(key(name))) &&
          !(kind==='button' && step.open && key(name)===key(step.open))) continue;
      if (!safe(el,kind,name)) continue;
      const group = groupName(el);
      const item = {kind,label:name};
      if (group) item.group=group;
      // Layout reads are expensive on big pages. Match locally first, then
      // check visibility of every candidate, including possible duplicates.
      if ((step.op==='inspect' && !relevant(item)) || !visible(el)) continue;
      if (kind === 'toggle') item.on = el.checked ?? (el.getAttribute('aria-checked')==='true');
      if (kind === 'option') item.selected = el.checked ?? (el.getAttribute('aria-selected')==='true');
      if (kind === 'range' && el.value !== '' && Number.isFinite(el.valueAsNumber)) item.value=el.valueAsNumber;
      if (kind === 'group') item.expanded=disclosure(el)?.open ?? (el.getAttribute('aria-expanded')==='true');
      if (kind === 'field' && el.matches('[role=combobox],[aria-autocomplete]')) item.picker=true;
      if (kind === 'field' && el === tree.activeElement) {
        item.focused=true;
        if (el.matches('input,textarea') && el.value==='')item.empty=true;
      }
      rows.push({item,el});
    }
    return rows;
  }
  const all = catalogue(step.op==='field_state' || (step.op === 'fill' && !step.open) ||
    (!scope.root && step.op==='inspect' && query==='fields'),initialTrees);
  const matched = (rows,name,kind) => rows.filter(({item}) => item.kind===kind && key(item.label)===key(name));
  const inspection = rows => {
    const score = item => (hints.includes(item.label) ? 5 : 0) + (query===key(item.label)?4:0) +
      (item.kind==='field'?2:0) + (item.group ? 1 : 0);
    return [...rows].sort((a,b) => score(b.item)-score(a.item)).slice(0,24).map(({item,el})=>remember(item,el));
  };
  if (step.op === 'inspect') {
    const exact=all.filter(r=>!nearby.has(r.item));
    const rows = inspection(exact.length ? exact : all);
    globalThis.__tentaPilotSurface=scope.root && rows.length ?
      {node:new WeakRef(scope.root),until:performance.now()+40000} : null;
    if(scope.root){
      if(!rows.length)return blocked;
      const modal=scope.root;
      const label=modal.getAttribute('aria-label') || modal.querySelector('h1,h2,h3,[role=heading]')?.textContent;
      const description=modal.querySelector('p,[role=status]');
      const parts=[label];
      if(description && !description.closest('[contenteditable]') && !description.querySelector(
        'input,textarea,[contenteditable],[hidden],[aria-hidden=true]') && visible(description))
        parts.push(description.textContent);
      const context=parts.map(clean).filter(t=>t && !unsafe.test(t) && !/\d{5}|https?:|[\\/]/i.test(t))
        .join(' ').slice(0,200);
      return {status:'ok',rows,dialog:true,...(context?{context}:{})};
    }
    return rows.length ? {status:'ok',rows,used:rows.some(r=>hints.includes(r.label))} : miss;
  }
  const paint = () => new Promise(resolve => requestAnimationFrame(resolve));
  const focus = el => {
    if (!current() || !visible(el)) return false;
    el.focus({preventScroll:true});
    return current() && el.getRootNode().activeElement===el && visible(el);
  };
  // Read only the editable portion. A marked footer may contain its own
  // images and links. Unknown embedded content must never be selected over.
  const footer='[data-signature],[class*="signature" i],[role=doc-endnotes]';
  const embedded='blockquote,[contenteditable=false],img,video,audio,canvas,iframe,object,svg,table,hr,input,textarea';
  function fieldView(el) {
    if(!el.isContentEditable)return {value:el.value.replace(/\r\n/g,'\n')};
    const tails=[...el.querySelectorAll(footer)];
    const protectedContent=[...el.querySelectorAll(embedded)].some(n=>!n.closest(footer) || !el.contains(n.closest(footer)));
    if(protectedContent)return {protected:true};
    if(!tails.length && !el.querySelector('br'))return {value:el.innerText.replace(/\r\n/g,'\n')};
    let value='';
    function visit(n) {
      if(n.nodeType===3){value+=n.data;return;}
      if(n.nodeType!==1 || n.matches(footer))return;
      if(n.tagName==='BR'){value+='\n';return;}
      const block=n.matches('p,div,li,section');
      if(block && value && !value.endsWith('\n'))value+='\n';
      for(const child of n.childNodes)visit(child);
      if(block && value && !value.endsWith('\n'))value+='\n';
    }
    for(const child of el.childNodes)visit(child);
    return {value:value.replace(/\r\n/g,'\n').replace(/\n+$/,''),tails:tails.length?tails:undefined};
  }
  const emptyText=s=>/^[\s\u200b\ufeff]*$/.test(s);
  const classify=(view,wanted)=>view.protected?'protected':view.value===wanted?'matches':
    !emptyText(view.value)?'occupied':view.tails?'decorated':'blank';
  if(step.op==='field_state'){
    const choices=matched(all,step.field,'field');
    if(choices.length!==1)return choices.length?blocked:miss;
    const fieldState=classify(fieldView(choices[0].el),step.text);
    return current()?{status:'ok',code:1,fieldState}:blocked;
  }
  if (step.op === 'fill') {
    const originalFocus=step.preserveFocus && document.activeElement;
    if(step.preserveFocus && (!originalFocus || step.open || step.emptyOnly!==true))return blocked;
    const stillFocused=()=>!originalFocus || document.activeElement===originalFocus;
    if (!step.fields?.length || step.fields.some(f => unsafe.test(f.label))) return blocked;
    function find(rows) {
      const out = [];
      for (const field of step.fields) {
        const hits = matched(rows,field.label,'field').filter(({el})=>bound(el,field));
        if (hits.length!==1) return hits.length ? blocked : miss;
        if (out.some(e=>e.el===hits[0].el)) return blocked;
        out.push({el:hits[0].el,field});
      }
      return out;
    }
    let targets = find(all);
    if (step.open) {
      if (step.fields.some(f=>matched(all,f.label,'field').length)) return blocked;
      const buttons = matched(all,step.open,'button');
      if (buttons.length!==1) return buttons.length ? blocked : miss;
      const opener = buttons[0].el;
      if (!current() || !visible(opener) || opener.type==='submit' && opener.form) return blocked;
      opener.click();
      // Resolve as soon as the fields exist. The timer is a failure deadline.
      targets = await new Promise(resolve=>{
        const done = result => { observer.disconnect(); clearTimeout(deadline); resolve(result); };
        const check = () => {
          if (!current()) return done(uncertain);
          const trees=roots();
          for(const tree of trees)observer.observe(tree,{subtree:true,childList:true,attributes:true});
          const result = find(catalogue(true,trees));
          if (result !== miss) done(result);
        };
        const observer = new MutationObserver(check);
        const deadline = setTimeout(()=>done(uncertain),3000);
        check();
      });
      if (!Array.isArray(targets)) return uncertain;
    } else if (!Array.isArray(targets)) return scope.root && targets===miss ? blocked : targets;
    const empty = step.open || step.emptyOnly;
    // Bind the original nodes and their values together. A reactive form
    // may fill or replace a subsequent field while handling the first.
    const sameField=(el,field)=>current() && stillFocused() && visible(el) && role(el)==='field' &&
      key(label(el,'field'))===key(field.label) && safe(el,'field',field.label) && bound(el,field);
    const before=new Map(targets.map(({el})=>[el,fieldView(el)]));
    const unchanged=(el,view)=>{
      const old=before.get(el);
      return !view.protected && view.value===old.value && view.tails?.length===old.tails?.length &&
        (!old.tails || old.tails.every((n,i)=>n===view.tails[i]));
    };
    if (targets.some(({el,field}) => {
      const view=before.get(el), state=classify(view,field.text);
      return (originalFocus && (el===originalFocus || el.matches('[role=combobox],[aria-autocomplete]'))) ||
        state==='protected' || (empty && !['blank','decorated'].includes(state)) ||
        (view.tails && !['decorated','matches'].includes(state)) ||
        el.tagName==='INPUT' && field.text.includes('\n') ||
        el.isContentEditable && !view.tails && typeof document.execCommand!=='function';
    }))
      return step.open ? uncertain : blocked;
    for (const {el,field} of targets) {
      if (!sameField(el,field))return uncertain;
      let view=fieldView(el);
      if (view.value===field.text)continue;
      if (!unchanged(el,view) || (!originalFocus && !focus(el)) || !sameField(el,field))return uncertain;
      view=fieldView(el);
      if (view.value===field.text)continue;
      if (!unchanged(el,view))return uncertain;
      if (view.tails || (originalFocus && el.isContentEditable)) {
        // Insert before the existing structure without replacing a single
        // node. Honor cancellation and recheck after reactive listeners run.
        const init={bubbles:true,composed:true,inputType:'insertText',data:field.text};
        if(!el.dispatchEvent(new InputEvent('beforeinput',{...init,cancelable:true})) ||
           !sameField(el,field) || (!originalFocus && el.getRootNode().activeElement!==el) ||
           !unchanged(el,fieldView(el)))return uncertain;
        const block=document.createElement('div');
        for(const line of field.text.split('\n')){
          if(block.childNodes.length)block.append(document.createElement('br'));
          block.append(document.createTextNode(line));
        }
        el.prepend(block);
        el.dispatchEvent(new InputEvent('input',init));
      } else if (el.isContentEditable) {
        const range=document.createRange(), sel=document.getSelection();
        range.selectNodeContents(el);
        sel.removeAllRanges(); sel.addRange(range);
        if (!document.execCommand('insertText', false, field.text)) return uncertain;
      } else {
        const proto = el.tagName==='TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        Object.getOwnPropertyDescriptor(proto,'value').set.call(el,field.text);
        el.dispatchEvent(new Event('input',{bubbles:true,composed:true}));
        el.dispatchEvent(new Event('change',{bubbles:true}));
      }
    }
    await paint();
    if(!targets.every(({el,field}) => sameField(el,field) && fieldView(el).value===field.text &&
       (!before.get(el).tails || before.get(el).tails.every(n=>el.contains(n)))))return uncertain;
    // Reporting a verified text value never commits a suggestion. Discover
    // only choices linked to that input, and let the planner decide.
    const filters=targets.filter(({el})=>el.matches('[role=combobox],[aria-autocomplete]'));
    if(filters.length){
      const choices=[];
      for(const {el} of filters){
        const ids=new Set(['aria-controls','aria-owns'].flatMap(k=>(el.getAttribute(k)||'').split(/\s+/)).filter(Boolean));
        for(const id of ids){
          const box=el.getRootNode().getElementById(id);
          if(!box?.matches('[role=listbox]') || !visible(box))continue;
          for(const option of box.querySelectorAll('[role=option]')){
            const name=label(option,'option');
            if(role(option)==='option' && safe(option,'option',name) && visible(option))
              choices.push(remember({kind:'option',label:name,selected:option.getAttribute('aria-selected')==='true'},option));
            if(choices.length>=24)break;
          }
        }
      }
      return {status:'ok',code:1,pendingChoice:true,rows:choices.slice(0,24)};
    }
    return {status:'ok',code:1};
  }
  const kind = ({invoke:'button',choose:'option',expand:'group',collapse:'group',set_toggle:'toggle',
    set_range:'range',set_value:'range'})[step.op];
  if (!kind || !step.text || unsafe.test(step.text)) return blocked;
  const hits = matched(all,step.text,kind).filter(({item,el})=>(!step.group || item.group===step.group) && bound(el,step));
  if (hits.length!==1) return hits.length || scope.root ? blocked : miss;
  const {el,item,owner} = hits[0];
  if(owner){
    if(step.op!=='choose' || !current() || !visible(owner) || owner.matches(':disabled') ||
       el.closest(inactive) || owner.options[el.index]!==el || owner.multiple)return blocked;
    if(!el.selected){
      owner.selectedIndex=el.index;
      owner.dispatchEvent(new Event('input',{bubbles:true,composed:true}));
      if(!current() || !visible(owner) || owner.options[el.index]!==el)return uncertain;
      owner.dispatchEvent(new Event('change',{bubbles:true}));
      await paint();
    }
    return current() && visible(owner) && owner.options[owner.selectedIndex]===el &&
      label(owner,'field')===item.group && clean(el.label)===item.label && el.selected ?
      {status:'ok',code:1,rows:[{...item,selected:true}]} : uncertain;
  }
  if (!current() || !visible(el) || el.matches('[download],input[type=submit]') ||
      el.form && el.type==='submit' || el.tagName==='A' && !/^https:/.test(el.href)) return blocked;
  if (kind==='range') {
    if (!el.matches('input[type=range],input[type=number]')) return miss;
    const min = Number(el.min||0), max=Number(el.max||100);
    const requested=step.op==='set_value' ? step.value : min+(max-min)*step.percent/100;
    if (!Number.isFinite(requested) || requested<min || requested>max) return blocked;
    el.valueAsNumber=requested;
    el.dispatchEvent(new Event('input',{bubbles:true,composed:true}));
    el.dispatchEvent(new Event('change',{bubbles:true}));
    await paint();
    return current() && visible(el) && el.valueAsNumber===requested ?
      {status:'ok',code:1,rows:[{...item,value:requested}]} : uncertain;
  }
  const expected = row => kind==='toggle' ? row.on===(step.state==='on') : kind==='group' ?
    row.expanded===(step.op==='expand') : kind==='option' && row.selected;
  if (expected(item)) return {status:'ok',code:1,rows:[item]};
  const before = new Set(all.map(r=>JSON.stringify(r.item)));
  function observed() {
    if (!current()) return uncertain;
    const after=catalogue();
    if (kind!=='button') {
      const actual=matched(after,step.text,kind).filter(({item,el})=>(!step.group || item.group===step.group) && bound(el,step));
      if (actual.length>1) return uncertain;
      return actual.length===1 && expected(actual[0].item) ? {status:'ok',code:1,rows:[actual[0].item]} : null;
    }
    const changes=inspection(after.filter(r=>!before.has(JSON.stringify(r.item))).slice(0,20));
    if (!changes.length && all.length===after.length && visible(el)) return null;
    return {status:'ok',rows:changes};
  }
  el.click();
  const immediate=observed();
  if (immediate) return immediate;
  // Never click a second time while a framework is publishing its new state.
  return new Promise(resolve=>{
    let frame=0;
    const done = result => {
      observer.disconnect();clearTimeout(deadline);
      if (frame) cancelAnimationFrame(frame);
      resolve(result);
    };
    const check=()=>{
      frame=0;
      try { const result=observed(); if(result)done(result); }
      catch { done(uncertain); }
    };
    const changed=()=>{ if(!frame)frame=requestAnimationFrame(check); };
    const observer=new MutationObserver(changed);
    for(const tree of roots())observer.observe(tree,{subtree:true,childList:true,characterData:true,attributes:true});
    const deadline=setTimeout(()=>done(uncertain),2000);
    changed();
  });
}
if (typeof module!=='undefined')module.exports = {controls};
