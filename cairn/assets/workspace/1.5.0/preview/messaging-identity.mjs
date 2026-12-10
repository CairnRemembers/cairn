// Teammate identity for the standalone ADE messaging panel (Claude 9, 2026-10-18).
// Pure, dependency-free. The host injects `portrait` (workspace.mjs renderer) and
// `appearanceFor(seat)` (appearance.mjs reportedAppearanceMember). Nothing here
// verifies authorship or changes a native chat: rocks are presentation only, any
// rock may front any model, and the native title shown is only what the server
// verified from the provider's own record (member.native_title).

export const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
export const DEFAULT_ART={codex:'steady',claude:'scout',gemini:'spark',specs:'anchor'};
const TITLE_KEY='cairn-ade-collab-title-v1';
export const DEFAULT_COLLAB_TITLE='Untitled collaboration';

// Seat shape appearance.mjs expects; native id stays exactly as the server sent it.
export function seatOf(member){
  return {role:member?.id,native_id:member?.native_id,label:member?.label,status:member?.available?'compatible':'unavailable'};
}

export function presentation(member,appearanceFor=()=>null){
  const look=(member?.available&&appearanceFor(seatOf(member)))||null;
  const verified=member?.native_title?.verified===true&&typeof member.native_title.title==='string';
  return {
    id:member.id,
    name:member.label,
    art:look?.art||DEFAULT_ART[member.id]||'kin',
    color:look?.color??null,
    tone:look?.tone||'original',
    nativeTitle:verified?member.native_title.title:null,
    nativeId:member.native_id,
    model:member.model||'Unknown',
    available:!!member.available,
    reason:member.reason||'',
  };
}

// Compact roster row: rock, friendly name, small verified native title, details on demand.
export function rosterCard(p,portrait){
  const title=p.nativeTitle?esc(p.nativeTitle):'Native title not verified';
  return '<div class="am-mate" data-mate="'+esc(p.id)+'">'+portrait(p,'am-mate-rock')+
    '<div class="am-mate-text"><strong>'+esc(p.name)+'</strong><small class="am-native-title'+(p.nativeTitle?'':' am-unverified')+'">'+title+'</small>'+
    '<details class="am-mate-details"><summary>Details</summary><dl><dt>Native chat</dt><dd><code>'+esc(p.nativeId)+'</code></dd>'+
    '<dt>Model</dt><dd>'+esc(p.model)+'</dd><dt>Route</dt><dd>'+esc(p.available?'Connected for this test':p.reason||'Unavailable')+'</dd></dl></details></div>'+
    '<button type="button" class="am-mate-look" data-action="mate-appearance" data-mate="'+esc(p.id)+'" '+(p.available?'':'disabled')+'>Rock</button></div>';
}

// Header above each reply, so the same rock/color follows the teammate's words.
export function replyHead(p,portrait,stateLabel){
  return '<div class="am-reply-head">'+portrait(p,'am-reply-rock')+'<strong>'+esc(p.name)+'</strong>'+(stateLabel?'<small>'+esc(stateLabel)+'</small>':'')+'</div>';
}

// ── collaboration title (owner-editable; native chat titles stay separate) ──
export function cleanTitle(value){
  const t=String(value??'').replace(/\s+/g,' ').trim();
  return t.length>=1&&t.length<=80?t:null;
}
export function loadCollabTitle(storage,collabId='default'){
  try{const all=JSON.parse((storage??globalThis.localStorage)?.getItem(TITLE_KEY)||'{}');return cleanTitle(all?.[collabId])||DEFAULT_COLLAB_TITLE;}
  catch{return DEFAULT_COLLAB_TITLE;}
}
export function saveCollabTitle(storage,value,collabId='default'){
  const t=cleanTitle(value);if(!t)return {ok:false,error:'Use 1 to 80 characters.'};
  try{const s=storage??globalThis.localStorage;const all=JSON.parse(s.getItem(TITLE_KEY)||'{}');all[collabId]=t;s.setItem(TITLE_KEY,JSON.stringify(all));return {ok:true,title:t};}
  catch{return {ok:false,error:'Could not save in this browser. Your title is unchanged.'};}
}
export function collabTitleView(title,editing=false,error=''){
  if(editing)return '<form class="am-collab-title" data-action="save-collab-title"><label class="ca-sr" for="am-collab-name">Collaboration name</label>'+
    '<input id="am-collab-name" maxlength="80" value="'+esc(title===DEFAULT_COLLAB_TITLE?'':title)+'" placeholder="Name this collaboration">'+
    '<button type="submit" class="ca-button ca-primary">Save</button><button type="button" class="ca-button" data-action="cancel-collab-title">Cancel</button>'+
    (error?'<p role="alert">'+esc(error)+'</p>':'')+'</form>';
  return '<div class="am-collab-title"><h2>'+esc(title)+'</h2><button type="button" class="am-rename" data-action="edit-collab-title" aria-label="Rename collaboration">Rename</button></div>';
}

// ── reply text: small, safe Markdown subset (escape first, then format) ──
// Owner saw literal tables/bold in reply bubbles. Supports paragraphs, **bold**,
// `code`, - / 1. lists, | tables |, and ``` fences. No links, no raw HTML.
export function replyHtml(text){
  const lines=String(text??'').replace(/\r\n/g,'\n').split('\n');
  const out=[];let i=0;
  const inline=s=>esc(s).replace(/`([^`]+)`/g,'<code>$1</code>').replace(/\*\*([^*]+)\*\*/g,'<strong>$1</strong>');
  const cells=l=>l.trim().replace(/^\||\|$/g,'').split('|').map(c=>c.trim());
  while(i<lines.length){
    const l=lines[i];
    if(/^```/.test(l)){const buf=[];i++;while(i<lines.length&&!/^```/.test(lines[i]))buf.push(lines[i++]);i++;out.push('<pre><code>'+esc(buf.join('\n'))+'</code></pre>');continue;}
    if(/^\s*\|.*\|\s*$/.test(l)&&i+1<lines.length&&/^\s*\|?\s*:?-{3,}/.test(lines[i+1])){
      const head=cells(l);i+=2;const rows=[];
      while(i<lines.length&&/^\s*\|.*\|\s*$/.test(lines[i]))rows.push(cells(lines[i++]));
      out.push('<div class="am-table"><table><thead><tr>'+head.map(c=>'<th>'+inline(c)+'</th>').join('')+'</tr></thead><tbody>'+
        rows.map(r=>'<tr>'+r.map(c=>'<td>'+inline(c)+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>');continue;}
    if(/^\s*[-*] /.test(l)){const items=[];while(i<lines.length&&/^\s*[-*] /.test(lines[i]))items.push(lines[i++].replace(/^\s*[-*] /,''));out.push('<ul>'+items.map(x=>'<li>'+inline(x)+'</li>').join('')+'</ul>');continue;}
    if(/^\s*\d+[.)] /.test(l)){const items=[];while(i<lines.length&&/^\s*\d+[.)] /.test(lines[i]))items.push(lines[i++].replace(/^\s*\d+[.)] /,''));out.push('<ol>'+items.map(x=>'<li>'+inline(x)+'</li>').join('')+'</ol>');continue;}
    if(!l.trim()){i++;continue;}
    const para=[];while(i<lines.length&&lines[i].trim()&&!/^```|^\s*[-*] |^\s*\d+[.)] |^\s*\|.*\|\s*$/.test(lines[i]))para.push(lines[i++]);
    if(para.length)out.push('<p>'+para.map(inline).join('<br>')+'</p>');else{out.push('<p>'+inline(l)+'</p>');i++;}
  }
  return out.join('');
}
