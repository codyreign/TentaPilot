'use strict';

const miss = {status:'miss'}, uncertain = {status:'uncertain'};
const operations = new Set(['page_images','image_bytes','inspect','field_state','edit','fill','contact','invoke','set_range','set_value','set_toggle','expand','collapse','choose']);
const kinds = new Set(['button','group','toggle','option','range','field']);

function resultFor(result,step) {
  if(step.op==='contact' && result?.status==='uncertain' &&
      ['document','replaced','focus','hidden','value'].includes(result.phase))
    return {status:'uncertain',phase:result.phase};
  if (result?.status==='miss') return miss;
  if (result?.status==='blocked') return {status:'blocked'};
  if (result?.status!=='ok') return uncertain;
  if (step.op==='field_state') {
    const fieldState=result.fieldState;
    if (!['blank','decorated','matches','occupied','protected'].includes(fieldState)) return uncertain;
    return {status:'ok',code:1,rows:[],via:'companion',fieldState};
  }
  const rows = [];
  for (const data of (Array.isArray(result.rows) ? result.rows : []).slice(0,24)) {
    const clean = s => typeof s==='string' && s.length>0 && new TextEncoder().encode(s).length<=150 &&
      !/[@\x00-\x1f\u202a-\u202e\u2066-\u2069]|https?:|sk-|password|bearer |secret|token|private key/i.test(s);
    if (!kinds.has(data.kind) || !clean(data.label)) continue;
    const row={kind:data.kind,label:data.label};
    if (clean(data.group)) row.group=data.group;
    if (typeof data._local==='string' && /^[0-9a-f]{32}$/.test(data._local)) row._local=data._local;
    if (row.kind==='field' && data.picker===true) row.picker=true;
    if (row.kind==='field' && data.focused===true) {
      row.focused=true;
      if (data.empty===true)row.empty=true;
    }
    for (const prop of ['on','expanded','selected']) if (typeof data[prop]==='boolean') row[prop]=data[prop];
    if (Number.isFinite(data.value) && row.kind==='range') row.value=data.value;
    rows.push(row);
    if (JSON.stringify(rows).length > 4500) {rows.pop(); break;}
  }
  if (step.op==='inspect' && !rows.length) return miss;
  const code = result.code ?? (['inspect','invoke'].includes(step.op) ? 1 : 0);
  if (!Number.isInteger(code) || (step.distinct_fonts || step.unit ?
      code<2 || code>100 || code<(step.first||1) || (step.count && code!==step.count) : code!==1)) return uncertain;
  return {status:'ok',code,rows,via:step.op==='inspect' && result.used===true ? 'webmcp' : 'companion',
    ...(step.op==='inspect' && result.dialog===true ? {dialog:true,
      ...(typeof result.context==='string' && result.context.length<=200 ? {context:result.context} : {})} : {}),
    ...(step.op==='fill' && result.pendingChoice===true ? {pendingChoice:true} : {})};
}

if (typeof module!=='undefined')module.exports={miss,uncertain,operations,resultFor};
