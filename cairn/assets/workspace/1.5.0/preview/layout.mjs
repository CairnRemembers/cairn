import {realContextView} from './real-context.mjs';
import {contextPreviewView} from './workspace-context.mjs';
import {MEMBERS,PAIR_BINDINGS,currentBindingMembers} from './release-ui.mjs';

const escape=value=>String(value).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const DETAILS={
  codex:{account:'Account A · Codex',assignment:'Build and inspect the local preview'},
  claude:{account:'Account B · Claude',assignment:'Independent design and contract review'},
  specs:{account:'Specs · separate coordination chat',assignment:'Scope and decision record'},
};
const ROLES=['codex','claude','specs'];
const scopeName=scope=>scope==='current'?'Current collaboration':'Previous collaboration';
const scopedMember=(role,scope,member)=>member;

export function teammateStrip(scope,portrait,member,stack=()=> ''){
  const roster=ROLES.map(role=>member(role)),names=roster.map(m=>m.name).join(', ');
  return '<details class="lr-team-roster"><summary aria-label="Team: '+escape(names)+'; show individual teammate details">'+stack(roster)+'<span><strong>Team</strong><span>'+escape(names)+'</span></span></summary><div class="lr-teammate-strip" aria-label="Teammates in '+scopeName(scope)+'"><div class="lr-teammate-intro"><strong>In this conversation</strong><span>Choose a teammate to see their details. This roster does not indicate live activity.</span></div>'+ROLES.map(role=>{
    const m=scopedMember(role,scope,member(role));
    return '<button type="button" class="lr-stone-button" data-action="inspect-stone" data-role="'+role+'" aria-label="Inspect '+escape(m.name)+'">'+portrait(m)+'<span><strong>'+escape(m.name)+'</strong><small>'+escape(DETAILS[role].account)+'</small></span></button>';
  }).join('')+'</div></details>';
}

export function disabledComposer(){
  return '<div class="lr-composer" role="group" aria-label="Message composer unavailable"><div class="lr-compose-line"><textarea rows="2" disabled aria-describedby="lr-compose-reason" placeholder="Message your teammates…"></textarea><button type="button" disabled aria-describedby="lr-compose-reason">Send</button></div><p id="lr-compose-reason">Sending is not connected in this local preview. Continue in the native chats; nothing typed here is delivered.</p></div>';
}

export function currentChat(){
  const binding=currentBindingMembers().map(m=>'<span>'+escape(MEMBERS[m.id].name)+' · configured chat '+escape(m.session_id.slice(0,8))+'… · '+escape(m.label)+'</span>').join('');
  return '<div class="lr-current-empty"><div class="ca-eyebrow">Configured current binding · separate view</div><h2>This view awaits its feed.</h2><p>These chats are linked through Cairn relay notes, with Specs coordinating. The selected native sessions and their availability need verification in Team &amp; connections. This preview has not connected their current message sources, so it shows no invented transcript. A different replying reviewer is not automatically rebound here.</p><div class="lr-current-scope">'+binding+'</div><button type="button" data-action="open-chat" data-chat="live">Read the previous source-backed conversation</button></div>';
}

export function workView(scope){
  return '<div class="lr-work"><div class="ca-page-heading"><div><div class="ca-eyebrow">'+scopeName(scope)+' · Work</div><h2>Results and revisions</h2><p>Work made in a conversation belongs beside the messages and review that shaped it.</p></div></div><section class="lr-work-empty"><span class="lr-work-mark" aria-hidden="true">↗</span><div><h3>No linked result in this view yet</h3><p>'+(scope==='current'?'The current transcript reads recorded messages; no result attachment is verified here.':'The previous native message feed has no verified result or revision attachment.')+' Nothing here has been accepted or published by this preview.</p></div></section><details class="lr-work-example"><summary>See the result and revision layout <small>Simulated design example</small></summary><div class="lr-work-example-body"><div class="lr-work-example-head"><span>Welcome page</span><strong>Revision 03 → 04</strong></div><p>One teammate drafts. Another reviews the current revision. A later change keeps the earlier review with the revision it covered.</p><div class="lr-work-steps"><span>Draft 03</span><span>Review 03</span><span>Revision 04</span><span>Fresh review</span></div><p class="lr-work-disclaimer">Example only. No live result, acceptance, or publication is implied.</p><button type="button" data-action="open-work-example">Open the full design example</button></div></details></div>';
}

export function inspectorView(role,scope,portrait,member){
  const info=DETAILS[role];if(!info)return '<p>Teammate details unavailable.</p>';
  const m=scopedMember(role,scope,member(role));
  const bound=(scope==='current'?PAIR_BINDINGS.new:PAIR_BINDINGS.old)[role];
  return '<div class="lr-inspector"><div class="lr-inspector-identity">'+portrait(m)+'<div><strong>'+escape(m.name)+'</strong><p>'+escape(info.account)+'</p><small>'+(scope==='current'?'Configured native chat ':'Native chat ')+escape(bound.slice(0,8))+'…</small></div></div><dl><div><dt>Assignment in this review</dt><dd>'+escape(info.assignment)+'</dd></div><div><dt>Activity</dt><dd>Current work, listener status, and sign-in are not verified by this view.</dd></div><div><dt>Context</dt><dd>'+(scope==='current'?'Current messages come from the bounded Cairn transcript; native identity and activity remain unverified.':'Messages shown in Chat are read from the previous native source pair.')+'</dd></div></dl><div class="lr-inspector-actions"><h3>Available here</h3>'+('<button type="button" data-action="edit-live-appearance" data-role="'+role+'">Change this rock and color</button>')+'<button type="button" disabled>Send a task</button><p>No verified send connection is available.</p><button type="button" disabled>Change native access</button><p>Identity, credentials, permissions, and sessions stay with their native connection.</p></div>'+realContextView()+'<details class="wc-inspector-context" data-uw-disclosure="context-sample"><summary>What they’d receive <small>Demonstration sample</small></summary><p class="wc-binding-note">No context preview is bound to '+escape(m.name)+' by this demonstration. The separate sample below uses only Moss or Flint.</p>'+contextPreviewView()+'</details></div>';
}

export function sourcesPanel(scope,liveSources){
  return scope==='current'?'<p>Current collaboration reads the scoped Cairn transcript. Complete native Specs history is not mirrored. Each message retains source and delivery evidence.</p>':liveSources();
}
