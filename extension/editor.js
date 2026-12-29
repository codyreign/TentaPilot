'use strict';

// Runs in the authorized tab. Keep this function self-contained. Source and
// offsets stay in the renderer; only a status and a verified count leave it.
function editRich({step, url, title, ticket}) {
  const miss = {status:'miss'}, uncertain = {status:'uncertain'}, blocked = {status:'blocked'};
  const clean = s => (s || '').replace(/\s+/g,' ').trim().toLowerCase();
  const current = () => document.visibilityState === 'visible' && document.hasFocus() &&
    location.href === url && document.title === title &&
    (!ticket || (globalThis.__tentaPilotTicket===ticket && Date.now() < Number(ticket.split('.')[1])));
  const omitted = '[hidden],[inert],[aria-hidden=true],[contenteditable=false],blockquote,[role=doc-endnotes],'+
    '[data-signature],[data-quoted],[class*="signature" i],[class*="quoted" i],[type=cite],script,style';
  const fieldName = el => el.getAttribute('aria-label') || (el.getAttribute('aria-labelledby') || '')
    .split(/\s+/).map(id => document.getElementById(id)?.textContent || '').join(' ').trim() ||
    el.getAttribute('data-placeholder') || el.title || '';
  if (!current()) return blocked;
  const scope=globalThis.__tentaPilotModal();
  if(scope.ambiguous)return blocked;
  if(!scope.fresh)return {status:'dialog'};
  const editors = Array.from(document.querySelectorAll('[contenteditable]')).filter(el =>
    scope.allows(el) && el.isContentEditable && !el.parentElement?.isContentEditable && el.contentEditable !== 'plaintext-only' &&
    !el.closest(omitted + ',[aria-readonly=true],[aria-disabled=true]') &&
    !/password|secret|security code|credit card|one.time|passcode|verification code/i.test(fieldName(el)) &&
    el.getClientRects().length && getComputedStyle(el).visibility === 'visible');
  const wanted = clean(step.field);
  const pattern=['unit','first','stride'].some(k=>Object.hasOwn(step,k));
  const ordinal=n=>Number.isInteger(n) && n>=1 && n<=100;
  if (pattern && (step.op!=='edit' || !wanted || !['items','paragraphs','lines','sentences'].includes(step.unit) ||
      !ordinal(step.first) || !ordinal(step.stride) || !['bold','italic','underline'].includes(step.style) ||
      !['on','off'].includes(step.state) || ('count' in step && (!ordinal(step.count) || step.count<2)) ||
      Object.keys(step).some(k=>!['op','field','unit','first','stride','style','state','count'].includes(k))))return blocked;
  const itemPhrase=Object.hasOwn(step,'item') && Object.hasOwn(step,'text');
  const removeItem=Object.hasOwn(step,'item') && !itemPhrase;
  const insertItem=Object.hasOwn(step,'insert_item');
  const listEdit=removeItem || insertItem || itemPhrase;
  if (itemPhrase && (step.op!=='edit' || !wanted || !ordinal(step.item) ||
      typeof step.text!=='string' || !step.text.trim() ||
      Object.keys(step).some(k=>!['op','field','item','text','occurrence','replacement','style','state','font'].includes(k)) ||
      ['replacement','style','font'].filter(k=>k in step).length>1 ||
      ('state' in step)!==('style' in step) ||
      ('replacement' in step && (typeof step.replacement!=='string' || /[\x00-\x1f\x7f-\x9f]/.test(step.replacement))) ||
      ('style' in step && (!['bold','italic','underline'].includes(step.style) || !['on','off'].includes(step.state)))))return blocked;
  if (insertItem && (step.op!=='edit' || !wanted || !Number.isInteger(step.insert_item) ||
      step.insert_item<1 || step.insert_item>100 || typeof step.replacement!=='string' ||
      !step.replacement.trim() || step.replacement.length>1600 ||
      /[\x00-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069]/.test(step.replacement) ||
      Object.keys(step).some(k=>!['op','field','insert_item','replacement'].includes(k))))return blocked;
  if (removeItem && (step.op!=='edit' || !wanted || step.replacement!=='' ||
      !Number.isInteger(step.item) || step.item<1 || step.item>100 ||
      Object.keys(step).some(k=>!['op','field','item','replacement','count'].includes(k)))) return blocked;
  const sections=['word','line','paragraph'].filter(k=>Object.hasOwn(step,k));
  if (sections.length && (sections.length!==1 || !ordinal(step[sections[0]]) ||
      ['sentence','unit','scope','item','insert_item','distinct_fonts','count','first','stride'].some(k=>k in step) ||
      ('word' in step && 'text' in step)))return blocked;
  if ('occurrence' in step && (!step.text || !ordinal(step.occurrence)))return blocked;
  const active=/^(active|current|focused) (editor|field|document)$/.test(wanted);
  const focused=document.activeElement;
  const protectedField=el=>el.form?.querySelector('input[type=password]') ||
    /password|secret|security.?code|credit.?card|one.?time|passcode|verification.?code|cc-|token|api.?key/i
      .test([fieldName(el),el.name,el.autocomplete,el.id,el.placeholder,el.labels?.[0]?.textContent].join(' '));
  const plainFields=Array.from(document.querySelectorAll('textarea,input:not([type]),input[type=text]'))
    .filter(el=>scope.allows(el) && !el.readOnly && !el.disabled && !el.matches(':disabled') &&
      !el.closest(omitted+',[aria-disabled=true],[aria-readonly=true]') &&
      !protectedField(el) &&
      el.getClientRects().length && getComputedStyle(el).visibility==='visible');
  const rich=active ? editors.filter(el=>el.contains(focused)) :
    editors.filter(el=>clean(fieldName(el))===wanted);
  const plain=active ? plainFields.filter(el=>el===focused) :
    plainFields.filter(el=>clean(fieldName(el) || el.labels?.[0]?.textContent)===wanted);
  if (active && focused?.matches('input,textarea') && protectedField(focused))return blocked;
  if (!active && plain.length && rich.length)return blocked;
  let candidates=rich;
  // Whole-document formatting requires a rich surface. A focused one-line
  // label is evidence of the group only, never an editable substitute.
  const appearance=active && / (editor|document)$/.test(wanted) && step.scope==='all' &&
    (step.font || step.style) && !('replacement' in step) && !('text' in step);
  const plainEdit=plain.length && !(listEdit || pattern || step.distinct_fonts || appearance);
  if (plainEdit) {
    if (step.font || step.style || plain.length!==1) return blocked;
    candidates=plain;
  } else if (active && !rich.length) {
    // Focus may remain in a short field after a multi-field edit. Distinct
    // fonts need a rich document and must not jump across forms or dialogs.
    const competitor=focused?.closest('[contenteditable],textarea,input,[role=textbox]');
    const sharedDocument=()=>{
      if (!competitor?.matches('input') || editors.length!==1)return false;
      const owner='form,dialog,[role=dialog],[role=form]';
      const scope=competitor.closest(owner);
      if (scope!==editors[0].closest(owner))return false;
      const group=competitor.closest('[role=group],fieldset');
      const other=editors[0].closest('[role=group],fieldset');
      if (appearance && group!==other)return false;
      return !!scope || !!group && group===other;
    };
    const groupedFonts=(step.distinct_fonts || appearance) && sharedDocument();
    const heading=listEdit || pattern || groupedFonts;
    if (competitor && !(heading && plainFields.includes(competitor) && competitor.matches('input')))return blocked;
    const lone=editors.length===1 && !plainFields.length && !competitor;
    if (!(listEdit || step.font || step.distinct_fonts || step.style || lone))return miss;
    if (heading && (editors.length!==1 || plainFields.some(el=>el.matches('textarea')) ||
        Array.from(document.querySelectorAll('[role=textbox][aria-multiline=true]')).some(el=>
          !el.closest(omitted+', [disabled],[readonly],[aria-disabled=true],[aria-readonly=true]') &&
          el.getClientRects().length && !editors.some(editor=>editor.contains(el))))) return miss;
    candidates=editors;
  }
  if (!candidates.length && /^(message( body)?|body|editor|content|document|text|email body|draft body)$/.test(wanted))
    candidates = editors.filter(el => /(?:^| )(message|body|editor|content|document|text)( |$)/.test(clean(fieldName(el))) ||
      (!fieldName(el) && el.getAttribute('aria-multiline') === 'true'));
  if (active && candidates.length && !candidates[0].contains(focused) && focused?.closest('textarea,[contenteditable]')) return miss;
  if (!candidates.length) return scope.root ? blocked : miss;
  if (candidates.length !== 1) return blocked;
  const root = candidates[0];
  const safe = () => current() && root.isConnected &&
    (plainEdit ? root.matches('textarea,input:not([type]),input[type=text]') && !root.matches(':disabled,[readonly]') &&
      !protectedField(root) : root.isContentEditable) && root.getClientRects().length &&
    !root.closest(omitted + ',[aria-readonly=true],[aria-disabled=true]');
  const read = () => {
    const runs = [];
    let text = '', count = 0;
    function walk(node) {
      if (++count > 15000 || text.length > 48000) throw Error();
      if (node.nodeType === 3) {
        runs.push({node,start:text.length,end:text.length + node.length});
        text += node.data;
        return;
      }
      if (node.nodeType !== 1 || node.matches(omitted)) return;
      if (node.tagName === 'BR') { text += '\n'; return; }
      const style = getComputedStyle(node);
      if (style.display === 'none' || style.visibility !== 'visible') return;
      const block = /^(block|list-item|table-row)$/.test(style.display);
      if (block && text && !text.endsWith('\n')) text += '\n';
      const start = text.length;
      for (const child of node.childNodes) walk(child);
      if (block && (text.length === start || !text.endsWith('\n'))) text += '\n';
    }
    walk(root);
    return {runs,text:text.replace(/\n+$/,'')};
  };
  // Use UTF-16 throughout, just like the browser's Range API.
  const initial = plainEdit ? {text:root.value,runs:[]} : read(), source = initial.text, original = root.textContent;
  if (!source.trim() || source.length > 48000) return miss;
  function spans(re) {
    return Array.from(source.matchAll(re), m => [m.index + m[0].length - m[0].trimStart().length,
      m.index + m[0].trimEnd().length]).filter(([l,r]) => r > l);
  }
  const lines = spans(/[^\r\n\u2028\u2029]+/gu);
  function sentences() {
    const result = [];
    for (const [l,r] of lines) {
      const sentence = new Intl.Segmenter(undefined, {granularity:'sentence'});
      for (const m of sentence.segment(source.slice(l,r))) {
        const start = l + m.index;
        if (m.segment.trim()) result.push([start, start + m.segment.trimEnd().length]);
      }
    }
    return result;
  }
  function passages(unit) {
    if (unit === 'sentences') return sentences().map(s => [s]);
    if (unit === 'lines') return lines.map(s => [s]);
    if (unit === 'items' && root.querySelector('li,[role=listitem]')) {
      // Bullet markers may be generated by CSS and absent from text.
      // Keep every continuation with its actual list entry. Avoid merging
      // adjacent lists or applying a range across different entry owners.
      const entries=new Map();
      const owner=node=>node.parentElement.closest('li,[role=listitem]');
      let list=null, i=0;
      for (const span of lines) {
        const [l,r]=span;
        while (i<initial.runs.length && initial.runs[i].end<=l) i++;
        if (i===initial.runs.length) return [];
        const entry=owner(initial.runs[i].node);
        if (!entry || !root.contains(entry)) continue;
        for (let j=i; j<initial.runs.length && initial.runs[j].start<r; j++)
          if (owner(initial.runs[j].node)!==entry) return [];
        const container=entry.parentElement.closest('ol,ul,[role=list]') || entry.parentElement;
        if (list && container!==list) return [];
        list=container;
        if (!entries.has(entry)) entries.set(entry,[]);
        entries.get(entry).push(span);
      }
      if (entries.size) return [...entries.values()];
    }
    if (unit === 'paragraphs') {
      const paragraphs = Array.from(root.querySelectorAll('p,li')).filter(el => !el.closest(omitted));
      if (paragraphs.length>1) {
        const result=[];
        for (const p of paragraphs) {
          const group=lines.filter(([l])=>initial.runs.some(r=>r.start<=l && r.end>l && p.contains(r.node)));
          if (group.length) result.push(group);
        }
        if (result.flat().length===lines.length && new Set(result.flat()).size===lines.length) return result;
      }
    }
    const rows = [];
    for (const span of lines) {
      const [l,r] = span, body = source.slice(l,r);
      if (unit === 'items' && body === '--') break;
      const match = /^(?:\(?(\d{1,3})[.)]|[•●◦▪*–—-])\s+/.exec(body);
      rows.push({span,body,mark:match ? Number(match[1] || 0) : null,
        gap:rows.length > 0 && /\n\s*\n/.test(source.slice(rows.at(-1).span[1],l))});
    }
    const items = unit === 'items';
    const marks = items ? rows.filter(row => row.mark !== null) : [];
    if (marks.length === 1 || marks.some(({mark}, i) => i && (mark ?
      !marks[i-1].mark || (listEdit ? mark <= marks[i-1].mark : mark !== marks[i-1].mark + 1)
        : marks[i-1].mark !== 0))) return [];
    if (items && !marks.length && rows[0]?.body.endsWith(':')) rows.shift();
    const blocks = rows.slice(1).some(row => row.gap);
    // Some editors add a blank paragraph after every line. Consistently
    // paired prompts and replies still form one item, even with those gaps.
    const pairs = items && rows.length >= 4 && !(rows.length % 2) &&
      rows.every((row,i) => /[?？][^\p{L}\p{N}.!]*$/u.test(row.body) === !(i%2) &&
        (!marks.length || (row.mark!==null)===!(i%2)));
    if (pairs) return rows.filter((_,i)=>!(i%2)).map((row,i)=>[row.span,rows[i*2+1].span]);
    const groups = [];
    for (const [i,row] of rows.entries()) {
      if (marks.length && row.mark === null) {
        if (!groups.length) continue;
        if (row.gap) break;
      }
      if (marks.length ? row.mark !== null : !i || row.gap || (items && !blocks))
        groups.push([]);
      groups.at(-1).push(row.span);
    }
    return marks.length && marks.length !== groups.length ? [] : groups;
  }
  function insertEntry(groups,labels,numbered) {
    const number=step.insert_item;
    const slot=numbered?labels.filter(n=>n<number).length:number-1;
    if(slot>groups.length || numbered && (
      (slot===0 ? number!==1 : labels[slot-1]!==number-1) ||
      (slot<groups.length && labels[slot]!==number+1)))return blocked;
    const after=slot===groups.length;
    const neighbor=groups[after?slot-1:slot];
    const marker=/^(?:\(?(\d{1,3})[.)]|[•●◦▪*–—-])\s+/;
    const prefix=(marker.exec(source.slice(...neighbor[0]))?.[0] || '').replace(/\d+/,String(number));
    const requested=step.replacement.trim(), supplied=marker.exec(requested);
    if(supplied && (supplied[1]?Number(supplied[1])!==number:numbered))return blocked;
    const body=requested.slice(supplied?.[0].length || 0);
    if(!body || marker.test(body))return blocked;
    const line=prefix+body;
    const at=after?neighbor.at(-1)[1]:neighbor[0][0];
    const run=initial.runs.find(r=>after?r.start<at && r.end>=at:r.start<=at && r.end>at);
    if(!run || !root.contains(run.node))return miss;
    const anchor=run.node.parentElement.closest('li,[role=listitem],p,div');
    const standalone=anchor && anchor!==root && root.contains(anchor) &&
      initial.runs.every(r=>!r.node.length || !anchor.contains(r.node) ||
        (r.start>=neighbor[0][0] && r.end<=neighbor.at(-1)[1]));
    const range=document.createRange(), fragment=document.createDocumentFragment();
    let gap='\n';
    if(standalone){
      if(anchor.matches('[role=listitem]:not(li)') || anchor.querySelector(omitted+',button,textarea,select,input'))return miss;
      if(after)range.setStartAfter(anchor);else range.setStartBefore(anchor);
      const row=document.createElement(anchor.localName);
      row.textContent=line;
      fragment.append(row);
    }else{
      const i=Math.max(1,Math.min(groups.length-1,slot));
      gap=source.slice(groups[i-1].at(-1)[1],groups[i][0][0]);
      if(!/^(?:\r?\n){1,3}$/.test(gap) || run.node.parentElement.closest('a,button,[role=button]'))return miss;
      if(at===(after?run.end:run.start)){
        // Keep new content outside the neighboring entry's formatting.
        // A zero-offset insertion in a span also modifies its textContent.
        let edge=run.node;
        while(edge.parentElement!==root && edge.parentElement.matches('span,b,i,strong,em,u,s,font,sub,sup') &&
            edge===(after?edge.parentElement.lastChild:edge.parentElement.firstChild))edge=edge.parentElement;
        if(after)range.setStartAfter(edge);else range.setStartBefore(edge);
      }else range.setStart(run.node,at-run.start);
      if(run.node.data.includes('\n') || initial.runs.some(r=>r.node.data.includes('\n') &&
          r.start<groups[i][0][0] && r.end>groups[i-1].at(-1)[1])){
        fragment.append(after?gap+line:line+gap);
      }else{
        if(!after)fragment.append(line);
        for(const _ of gap.match(/\n/g))fragment.append(document.createElement('br'));
        if(after)fragment.append(line);
      }
    }
    range.collapse(true);
    const expected=source.slice(0,at)+(after?gap+line:line+gap)+source.slice(at);
    const intact=()=>safe() && root.contains(range.startContainer) && root.contains(run.node) &&
      root.textContent===original && read().text===source && range.collapsed;
    if(!intact())return blocked;
    root.focus({preventScroll:true});
    if(!intact() || !root.contains(document.activeElement))return blocked;
    const options={bubbles:true,composed:true,inputType:'insertText',data:line};
    if(!root.dispatchEvent(new InputEvent('beforeinput',{...options,cancelable:true})) ||
       !intact() || !root.contains(document.activeElement))return uncertain;
    range.insertNode(fragment);
    root.dispatchEvent(new InputEvent('input',options));
    return new Promise(resolve=>requestAnimationFrame(()=>{
      try{resolve(safe() && read().text===expected ? {status:'ok',code:1}:uncertain);}
      catch{resolve(uncertain);}
    }));
  }
  let entry;
  if (listEdit) {
    // Resolve the ordinal on this live document with the *same* grouping
    // used for formatting. No previous content or offsets are cached.
    const groups=passages('items');
    const labels=groups.map(([[l,r]])=>Number(/^\(?(\d{1,3})[.)]\s+/.exec(source.slice(l,r))?.[1] || 0));
    // Preserve printed numbers across edits. A missing number is not
    // permission to remove whichever row now occupies its position.
    const numbered=labels.some(Boolean);
    if(numbered && labels.some((n,i)=>!n || (i && n<=labels[i-1]))) return blocked;
    if(insertItem)return groups.length>=2 && groups.length<100?insertEntry(groups,labels,numbered):blocked;
    entry=groups[numbered?labels.indexOf(step.item):step.item-1];
    if (!entry || groups.length<2 || groups.length>100 ||
        ('count' in step && step.count!==groups.length)) return blocked;
  }
  if (removeItem) {
    const left=entry[0][0], right=entry.at(-1)[1];
    let start=source.lastIndexOf('\n',left-1)+1, end=source.indexOf('\n',right);
    if (end<0) end=source.length;
    if (source.slice(start,left).trim() || source.slice(right,end).trim()) return blocked;
    const runs=initial.runs.filter(r=>r.end>start && r.start<end && r.node.length);
    if (!runs.length) return blocked;
    const first=runs[0], last=runs.at(-1);
    const container=r=>r.node.parentElement.closest('li,[role=listitem],p,div');
    const head=container(first), tail=container(last);
    const range=document.createRange();
    const separate=head && tail && head!==root && tail!==root && root.contains(head) && root.contains(tail) &&
      head.parentNode===tail.parentNode && initial.runs.every(r=>!r.node.length ||
        (!head.contains(r.node) && !tail.contains(r.node)) || (r.start>=start && r.end<=end));
    if (separate) {
      range.setStartBefore(head);
      range.setEndAfter(tail);
      if (end<source.length) end++;
      else if (start) start--;
    } else {
      // Inline formatting can split an entry over many runs. Select only
      // those characters and one separator, keeping adjacent styles intact.
      if (end<source.length) end++;
      else if (start) start--;
      const a=initial.runs.find(r=>r.start<=start && r.end>start);
      const b=initial.runs.find(r=>r.start<end && r.end>=end);
      if (a) range.setStart(a.node,start-a.start);
      else if (first.start===start+1) {
        // Earlier range deletions can leave empty inline wrappers between
        // a BR and the final entry. Cross only empty text/inline nodes.
        let node=first.node, previous;
        while (node && node!==root) {
          previous=node.previousSibling;
          while (previous && (previous.nodeType===3 && !previous.length ||
            previous.nodeName==='SPAN' && !previous.textContent)) previous=previous.previousSibling;
          if (previous) break;
          node=node.parentElement;
        }
        if (previous?.nodeName!=='BR') return miss;
        range.setStartBefore(previous);
      }
      else return miss;
      if (b) range.setEnd(b.node,end-b.start);
      else {
        const next=initial.runs.find(r=>r.start===end && r.node.length);
        if (!next) return miss;
        range.setEnd(next.node,0);
      }
    }
    const expected=(source.slice(0,start)+source.slice(end)).replace(/\n+$/,'');
    const visible=initial.runs.map(r=>r.end<=start || r.start>=end?'':r.node.data.slice(
      Math.max(start-r.start,0),Math.min(end,r.end)-r.start)).join('');
    const intact=()=>safe() && root.textContent===original && read().text===source &&
      root.contains(range.commonAncestorContainer) && range.toString()===visible &&
      !range.cloneContents().querySelector(omitted+',img,svg,video,audio,iframe,input,button,textarea,select');
    if (!visible.trim() || !expected.trim() || !intact()) return blocked;
    root.focus({preventScroll:true});
    if (!intact() || !root.contains(document.activeElement)) return blocked;
    const options={bubbles:true,composed:true,inputType:'deleteContentBackward'};
    if (!root.dispatchEvent(new InputEvent('beforeinput',{...options,cancelable:true})) ||
        !intact() || !root.contains(document.activeElement)) return uncertain;
    range.deleteContents();
    root.dispatchEvent(new InputEvent('input',options));
    return new Promise(resolve=>requestAnimationFrame(()=>{
      try { resolve(safe() && read().text===expected ? {status:'ok',code:1} : uncertain); }
      catch { resolve(uncertain); }
    }));
  }
  let groups;
  if (step.distinct_fonts || pattern) {
    groups = passages(step.distinct_fonts || step.unit);
    if (groups.length < 2 || groups.length > 100 || (step.count && step.count !== groups.length) ||
        (pattern && step.first>groups.length)) return blocked;
  } else if (step.scope === 'all') groups = [lines];
  else {
    let group=entry;
    if (step.sentence) {
      const span=sentences()[step.sentence-1];
      if (span) group=[span];
    } else if (step.word) {
      let index=0;
      for (const match of source.matchAll(/\S+/gu)) {
        const word=match[0].match(/[\p{L}\p{N}](?:.*[\p{L}\p{N}\p{M}])?/u);
        if (!word || ++index!==step.word) continue;
        const left=match.index+word.index;
        group=[[left,left+word[0].length]];
        break;
      }
    } else if (step.line) {
      if (lines[step.line-1])group=[lines[step.line-1]];
    } else if (step.paragraph) {
      const blocks=passages('paragraphs');
      group=(blocks.length===1 ? lines.map(s=>[s]) : blocks)[step.paragraph-1];
    }
    if ((sections.length || step.sentence) && !group?.length) return blocked;
    if (step.text) {
      const l=group ? group[0][0] : 0, r=group ? group.at(-1)[1] : source.length;
      const matches=[];
      for(let at=source.indexOf(step.text,l);at!==-1 && at+step.text.length<=r;
          at=source.indexOf(step.text,at+step.text.length))matches.push([at,at+step.text.length]);
      // Match the native range resolver. Speech loses capitalization, but a
      // case-folded match can never authorize a replacement or deletion.
      if (!matches.length && !('replacement' in step) && (step.occurrence??1)===1 &&
          /^[\x20-\x7e]+$/.test(step.text)) {
        const folded=source.slice(l,r).replace(/[A-Z]/g,c=>c.toLowerCase());
        const needle=step.text.toLowerCase(), start=folded.indexOf(needle);
        if (start>=0 && folded.indexOf(needle,start+1)===-1)
          matches.push([l+start,l+start+needle.length]);
      }
      const pick=matches[(step.occurrence || 1)-1];
      if (!pick || (!step.occurrence && matches.length!==1))return blocked;
      group=[pick];
    }
    if (!group) return blocked;
    groups=[group];
  }
  if (plainEdit) {
    const [l,r]=[groups[0][0][0],groups[0].at(-1)[1]];
    const currentField=()=>safe() && document.activeElement===root;
    if (!(l>=0 && r>l && r<=source.length) || (step.replacement==='' &&
        !(source.slice(0,l)+source.slice(r)).trim())) return blocked;
    root.focus({preventScroll:true});
    if (!currentField() || root.value!==source) return uncertain;
    root.setSelectionRange(l,r);
    const selected=()=>currentField() && root.value===source && root.selectionStart===l && root.selectionEnd===r;
    if (!selected())return uncertain;
    let expected=source;
    if ('replacement' in step) {
      const value=step.replacement, init={bubbles:true,data:value,inputType:'insertReplacementText'};
      expected=source.slice(0,l)+value+source.slice(r);
      if (!root.dispatchEvent(new InputEvent('beforeinput',{...init,cancelable:true})) || !selected())return uncertain;
      root.setRangeText(value,l,r,'end');
      root.dispatchEvent(new InputEvent('input',init));
    }
    return new Promise(resolve=>requestAnimationFrame(()=>resolve(
      currentField() && root.value===expected && ('replacement' in step || selected()) ?
        {status:'ok',code:1} : uncertain)));
  }
  const family = font => clean(font.split(',')[0].replace(/["']/g,''));
  const families = ['Georgia','Arial','Courier New','Verdana','Times New Roman','Trebuchet MS','Comic Sans MS',
    'Tahoma','Impact','Garamond','Lucida Console','Palatino Linotype','Segoe UI','Consolas','Cambria',
    'Calibri','Constantia','Book Antiqua','Century Gothic','Corbel','Franklin Gothic Medium','Sylfaen'];
  const aliases = {'sans serif':'Arial',serif:'Times New Roman','fixed width':'Courier New',monospace:'Courier New'};
  // document.fonts.check alone returns true for some absent platform fonts.
  function installed(font) {
    if (!/^[A-Za-z][a-zA-Z0-9 -]{0,71}$/.test(font) || !document.fonts?.check('20px "'+font+'"')) return false;
    const ctx = document.createElement('canvas').getContext('2d');
    if (!ctx) return false;
    const width = f => { ctx.font = '31px '+f; return ctx.measureText('ilWMqj01234.!').width; };
    return width('"'+font+'",serif') === width('"'+font+'",monospace') && width('serif') !== width('monospace');
  }
  const fonts = [];
  if (step.font || step.distinct_fonts) {
    for (const name of step.font ? [aliases[clean(step.font)] || step.font] : families) {
      if (installed(name)) fonts.push(name);
      if (fonts.length === groups.length) break;
    }
    if (fonts.length !== groups.length) return miss;
  }
  const segments = (runs,[l,r]) => runs.filter(x => x.start < r && x.end > l && x.node.length);
  const makeRange = (runs,span) => {
    const nodes = segments(runs,span);
    if (!nodes.length) throw Error();
    const a = nodes[0], b = nodes.at(-1), range = document.createRange();
    range.setStart(a.node,span[0]-a.start);
    range.setEnd(b.node,span[1]-b.start);
    if (range.toString() !== source.slice(...span)) throw Error();
    return range;
  };
  const styled = node => {
    const s=getComputedStyle(node.parentElement);
    if (step.style==='bold')return s.fontWeight==='bold' || Number(s.fontWeight)>=600;
    if (step.style==='italic')return s.fontStyle==='italic';
    for (let p=node.parentElement;p && root.contains(p);p=p.parentElement)
      if ((getComputedStyle(p).textDecorationLine || '').includes('underline'))return true;
    return false;
  };
  const verify = (runs,span,font) => {
    const nodes = segments(runs,span);
    return nodes.length > 0 && nodes.every(({node}) => {
      const s = getComputedStyle(node.parentElement);
      if (font) {
        let inherited=s.fontFamily;
        for (let p=node.parentElement.parentElement; !inherited && p && root.contains(p); p=p.parentElement)
          inherited=getComputedStyle(p).fontFamily;
        return family(inherited || '') === family(font);
      }
      return styled(node) === (step.state === 'on');
    });
  };
  const planned=groups.flatMap((g,i)=>g.map(span=>({span,font:fonts[i],
    selected:!pattern || (i+1>=step.first && (i+1-step.first)%step.stride===0)})));
  const untouched=[];
  if (pattern) {
    for (const {span,selected} of planned) {
      const states=new Set(segments(initial.runs,span).map(({node})=>styled(node)));
      if (states.size!==1)return blocked;
      if (!selected)untouched.push({span,before:states.values().next().value});
    }
  }
  const writes=planned.filter(w=>w.selected);
  if (writes.length > 200 || (!fonts.length && !step.style && writes.length > 1)) return miss;
  for (const {span} of writes) makeRange(initial.runs,span);
  if (writes.length===1 && step.replacement==='' &&
      !(source.slice(0,writes[0].span[0])+source.slice(writes[0].span[1])).trim())return blocked;
  if (!safe() || (typeof document.execCommand !== 'function' &&
      (step.style || fonts.length || 'replacement' in step)))return miss;
  root.focus({preventScroll:true});
  const selection = document.getSelection();
  for (const {span,font} of writes.reverse()) {
    const now = read();
    if (!safe() || now.text !== source || root.textContent !== original || !root.contains(document.activeElement)) return uncertain;
    if ((font || step.style) && verify(now.runs,span,font)) continue;
    const range = makeRange(now.runs,span);
    selection.removeAllRanges();
    selection.addRange(range);
    // Editors can normalize a text endpoint into an equivalent parent
    // boundary. Compare the logical prefix and the selected characters,
    // never object identity or the selected text alone.
    const selectionMatches=()=>{
      if (!safe() || !root.contains(document.activeElement) || selection.rangeCount!==1) return false;
      const current=selection.getRangeAt(0);
      if (!root.contains(current.commonAncestorContainer) || current.toString()!==source.slice(...span))return false;
      const fresh=read();
      if (fresh.text!==source || root.textContent!==original) return false;
      const expected=makeRange(fresh.runs,span);
      const prefix=r=>{
        const before=document.createRange();
        before.selectNodeContents(root);
        before.setEnd(r.startContainer,r.startOffset);
        return before.toString().length;
      };
      return prefix(current)===prefix(expected);
    };
    if (!font && !step.style && step.replacement === undefined) {
      return new Promise(resolve=>requestAnimationFrame(()=>{
        try {resolve(selectionMatches()?{status:'ok',code:1}:uncertain);}
        catch {resolve(uncertain);}
      }));
    }
    if (!selectionMatches())return uncertain;
    const command = font ? 'fontName' : step.style || 'insertText';
    if (!document.execCommand(command, false, font || step.replacement || '')) return uncertain;
  }
  // Re-read after the editor's own input handlers and layout have run.
  return new Promise(resolve => requestAnimationFrame(() => {
    try {
      const final = read();
      const expected = step.replacement === undefined ? source :
        source.slice(0,writes[0].span[0]) + step.replacement + source.slice(writes[0].span[1]);
      if (safe() && final.text === expected && untouched.every(({span,before})=>{
        const runs=segments(final.runs,span);
        return runs.length && runs.every(({node})=>styled(node)===before);
      }) && (step.replacement !== undefined ||
          (root.textContent === original && writes.every(w => verify(final.runs,w.span,w.font))))) {
        selection.collapseToEnd();
        resolve({status:'ok',code:groups.length});
      } else resolve(uncertain);
    } catch { resolve(uncertain); }
  }));
}
if (typeof module!=='undefined')module.exports = {editRich};
