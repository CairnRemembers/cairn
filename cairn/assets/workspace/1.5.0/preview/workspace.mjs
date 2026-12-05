import {messagingView,startMessaging,captureMessagingScroll,restoreMessagingScroll,messagingPortraits,messagingConversations,messagingTeam,messagingTitle} from './messaging.mjs';
import {createRealContext} from './real-context.mjs';
import {createContextPreview,contextTeamSummary,gardenLink} from './workspace-context.mjs';
import {humanChat,liveWork,liveTeam,liveSources,startFeed,refreshView} from './live.mjs';
import {icon as releaseIcon,sidebarRelease,setPortrait,setPresentation,startReadiness,setReadinessBinding,MEMBERS} from './release-ui.mjs';
import {appearanceMembers,appearanceMember,openReportedAppearance,loadAppearance,openAppearance,chooseAppearanceArt,chooseAppearanceColor,resetAppearanceColor,saveAppearance,cancelAppearance,appearancePanel,validColor} from './appearance.mjs';
import {harnessLibrary,startHarness} from './harness-ui.mjs';
import {teammateStrip,disabledComposer,inspectorView,sourcesPanel} from './layout.mjs';
import {OPTIONS,defaultEntry,startView,teammatesView,projectsView,updateRun,resolvedRole,CONNECTIONS} from './unified.mjs';
import {attachTeammates,selectSnapshot} from './teammates.mjs';
import {startCurrent,currentChat,currentTeam,currentWork,currentSummary,currentSources,currentScopeName,currentSidebarPortraits,currentAppearanceSeat} from './current.mjs';
import {assets,outlines} from './stones.mjs';

(() => {
  const root=document.getElementById('cairn-ade-stacks');
  const mount=root.querySelector('#ca-app');
  const contextStyle=document.createElement('link');contextStyle.rel='stylesheet';contextStyle.href=new URL('./workspace-context.css',import.meta.url).href;document.head.append(contextStyle);
  const continuityStyle=document.createElement('link');continuityStyle.rel='stylesheet';continuityStyle.href=new URL('./continuity.css',import.meta.url).href;document.head.append(continuityStyle);
  let gardenUrl=null;
  const characters=['steady','scout','spark','anchor','puzzler','kin'];
  const engines=['Codex / OpenAI','Claude','Gemini','Qwen local','Mistral','Kimi'];
  const jobs=['Builder','Reviewer','Researcher','Writer','Planner','Teammate'];
  const esc=v=>String(v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const cap=v=>v[0].toUpperCase()+v.slice(1);
  const icon=releaseIcon;
  const button=(text,action,primary=false,attrs='')=>'<button type="button" class="ca-button '+(primary?'ca-primary ':'')+'cursor-interaction" data-action="'+action+'" '+attrs+'>'+text+'</button>';
  const initial=[{id:'a',name:'Steady',art:'steady',engine:'Codex / OpenAI',model:'Connection default',job:'Builder'},{id:'b',name:'Scout',art:'scout',engine:'Claude',model:'Connection default',job:'Reviewer'}];
  const state={view:'chat',chat:'current',panel:null,theme:'dusk',density:'comfortable',result:'visual',mobile:false,rosters:{welcome:initial,research:[{id:'r',name:'Kin',art:'kin',engine:'Gemini',model:'Connection default',job:'Researcher'}],draft:[]},revision:3,reviewed:3,accepted:false,artifact:'preview',messages:[],saved:[],handoff:'a',scope:true,continued:false,recipe:'make',entry:defaultEntry()};
  let draft=null,editId=null,error='',inspectorRole='codex';
  const members=(chat=state.chat)=>chat==='live'?appearanceMembers():chat==='current'?appearanceMembers('current'):state.rosters[chat];
  const member=id=>Object.values(state.rosters).flat().find(m=>m.id===id);
  const rights=m=>['Builder','Writer'].includes(m.job)?'Can edit the draft':'Read + comment';
  const speaker=(id,fallback)=>members('welcome').find(m=>m.id===id)||fallback;
  const builder=()=>speaker('a',initial[0]);
  const reviewer=()=>speaker('b',initial[1]);
  function rock(art){
    const points=outlines[art]||outlines.steady,xs=points.map(p=>p[0]),ys=points.map(p=>p[1]);
    const x=Math.min(...xs),y=Math.min(...ys),w=Math.max(...xs)-x,h=Math.max(...ys)-y;
    const shape='polygon('+points.map(p=>((p[0]-x)/w*100)+'% '+((p[1]-y)/h*100)+'%').join(',')+')';
    return '<span class="ca-rock" data-character="'+art+'" style="aspect-ratio:'+w+'/'+h+';--ca-rock-shape:'+shape+'"><img src="'+assets[art]+'" alt="" style="width:'+(181/w*100)+'%;height:'+(181/h*100)+'%;left:'+(-x/w*100)+'%;top:'+(-y/h*100)+'%;clip-path:polygon('+points.map(p=>(p[0]/181*100)+'% '+(p[1]/181*100)+'%').join(',')+')"><span class="ca-rock-tint"></span><span class="ca-rock-shade"></span></span>';
  }
  const rockColor=m=>typeof m==='object'&&validColor(m?.color)?m.color:'';
  const darkRock=m=>{const color=rockColor(m);if(!color)return false;const channels=[1,3,5].map(i=>parseInt(color.slice(i,i+2),16)/255);return (Math.max(...channels)+Math.min(...channels))/2<.31;};
  const lightRock=m=>{const color=rockColor(m);if(!color)return false;const channels=[1,3,5].map(i=>parseInt(color.slice(i,i+2),16)/255);return (Math.max(...channels)+Math.min(...channels))/2>.82;};
  const portrait=(m,extra='')=>'<span class="ca-portrait '+extra+'" data-tone="'+(rockColor(m)?'original':typeof m==='string'?'original':m.tone||'original')+'" data-color-mode="'+(rockColor(m)?'custom':'original')+'" data-dark-color="'+darkRock(m)+'" data-light-color="'+lightRock(m)+'" style="--ca-rock-color:'+(rockColor(m)||'transparent')+'" aria-hidden="true">'+rock(typeof m==='string'?m:m.art)+'</span>';
  const contextPreview=createContextPreview(portrait);
  const realContext=createRealContext();
  // click: null = decorative; {agent:true} = ADE agent card; {action,chat} = existing inspector.
  // Clickable stones are real buttons with the teammate's name on hover.
  function stack(list,extra='',click=null){
    const tag=click?'button':'span';
    const hit=m=>!click?'':' type="button" title="'+esc(m.name)+'" aria-label="Open '+esc(m.name)+' card"'+(click.agent?' data-am-agent="'+esc(m.id)+'"':' data-action="'+esc(click.action)+'" data-role="'+esc(m.role||m.id)+'" data-chat="'+esc(click.chat)+'"');
    return '<span class="ca-stack '+extra+'"'+(click?' role="group" aria-label="Team"':' aria-hidden="true"')+' data-count="'+list.length+'">'+list.map((m,i)=>'<'+tag+hit(m)+' class="ca-stack-stone" data-tone="'+(rockColor(m)?'original':m.tone||'original')+'" data-color-mode="'+(rockColor(m)?'custom':'original')+'" data-dark-color="'+darkRock(m)+'" data-light-color="'+lightRock(m)+'" style="--ca-rock-color:'+(rockColor(m)||'transparent')+';width:'+Math.max(42,100-i*22)+'%;z-index:'+(10-i)+'">'+rock(m.art)+'</'+tag+'>').join('')+'</span>';
  }
  const collabLabel=list=>list.length===1?'Solo':'Collab · '+list.length;
  const rev=()=>String(state.revision).padStart(2,'0');
  const status=()=>state.accepted?'Accepted':state.reviewed!==state.revision?'Ready for review':state.revision===3?'One suggestion':'Review complete';
  function sanitize(m){return m&&typeof m.id==='string'&&characters.includes(m.art)&&engines.includes(m.engine)&&jobs.includes(m.job)?{id:m.id.slice(0,40),name:String(m.name||cap(m.art)).slice(0,28),art:m.art,engine:m.engine,model:String(m.model||'Connection default').slice(0,60),job:m.job}:null;}
  function restore(v){
    const s=v?.privateContent?.version===2?v.privateContent.state:null;if(!s)return;
    for(const [key,options] of Object.entries({view:['chat','work','team','library'],chat:['welcome','research','draft'],theme:['dusk','dawn','system'],density:['comfortable','compact'],result:['visual','compact'],artifact:['preview','changes'],recipe:['make','research','solo']}))if(options.includes(s[key]))state[key]=s[key];
    for(const key of ['welcome','research','draft']){const list=Array.isArray(s.rosters?.[key])?s.rosters[key].slice(0,6).map(sanitize).filter(Boolean):null;if(list?.length)state.rosters[key]=list;}
    if(!members().length)state.chat='welcome';
    state.revision=s.revision===4?4:3;state.reviewed=s.reviewed===4?4:3;state.accepted=!!s.accepted&&state.revision===state.reviewed;
    state.messages=Array.isArray(s.messages)?s.messages.slice(-5).filter(m=>typeof m.text==='string').map(m=>({text:m.text.slice(0,600),to:String(m.to||'Collab').slice(0,28),chat:['welcome','research','draft'].includes(m.chat)?m.chat:'welcome'})):[];
    state.saved=Array.isArray(s.saved)?s.saved.filter(x=>['make','research','solo'].includes(x)):[];state.continued=!!s.continued;state.handoff=member(s.handoff)?s.handoff:members()[0].id;
  }
  /* Standalone: no restored example selection. */
  function persist(){const {entry,...savedState}=state;window.openai?.setWidgetState?.({modelContent:{preview:'Cairn modular teammates and stacked collabs',view:state.view,team:members(),theme:state.theme,exampleRevision:state.revision,exampleAccepted:state.accepted},privateContent:{version:2,state:{...savedState,panel:null,mobile:false}}})?.catch(()=>{});}
  const announce=t=>root.querySelector('#ca-announcement').textContent=t;
  function sidebar(){return sidebarRelease({assets,stack,members,state,gardenUrl,portrait,conversationList:messagingConversations(stack,messagingTeam(),state.chat==='current'&&['chat','work','team'].includes(state.view))});}
  function header(){
    const live=state.chat==='live'||state.chat==='current';
    const special=['start','teammates','projects','library'].includes(state.view);
    const title=state.view==='start'?'Start a conversation':state.view==='teammates'?'My teammates':state.view==='projects'?'Projects':state.view==='library'?'Ways to work':state.chat==='live'?'Previous collaboration':state.chat==='current'?currentScopeName():state.chat==='welcome'?'A place for work to continue':state.chat==='research'?'The wider AI world':'A fresh conversation';
    const label=state.view==='start'||state.view==='teammates'||state.view==='projects'?'DESIGN DRAFT':state.view==='library'?'LOCAL READ':state.chat==='live'?'SOURCE-BACKED READ':state.chat==='current'?'STANDALONE MESSAGING TEST':'DESIGN EXAMPLE';
    const tabs='<div class="ca-tabs-row"><div class="ca-tabs" role="tablist" aria-label="Conversation views">'+['chat','work','team'].map(v=>'<button type="button" class="ca-tab cursor-interaction" role="tab" id="ca-tab-'+v+'" aria-selected="'+(state.view===v)+'" aria-controls="ca-view" data-action="view-'+v+'">'+cap(v)+(v==='work'&&state.chat==='welcome'?'<span class="ca-count">1</span>':'')+'</button>').join('')+'</div>'+(live?'':'<button type="button" class="ca-collab-cue cursor-interaction" data-action="view-team" aria-label="Customize this '+(members().length===1?'teammate':'collab')+'">'+stack(members())+'<span>'+collabLabel(members())+'</span></button>')+'</div>';
    return '<header class="ca-header"><div class="ca-title-row"><div class="ca-title-inner"><button class="ca-quiet ca-mobile-toggle cursor-interaction" data-action="mobile" aria-label="Toggle workspace navigation">'+icon('panel-left')+'</button><div><div class="ca-breadcrumb">Cairn / Personal workspace</div><h1 class="ca-title-collab">'+(live&&!special?stack(state.chat==='current'?messagingTeam():members(state.chat),'ca-stack-title'):'')+'<span>'+(state.chat==='current'&&!special?esc(messagingTitle()||title):title)+'</span></h1></div></div><span class="ca-preview-tag">'+label+'</span></div>'+(special?'':tabs)+(state.chat==='current'&&!special?'<p class="cc-summary">Current test participants and delivery status are shown below.</p>':live&&!special?teammateStrip(state.chat,portrait,role=>appearanceMember(role,state.chat==='current'?'current':'old'),stack):'')+'</header>';
  }
  function team(){if(state.chat==='current')return currentTeam();if(state.chat==='live')return contextTeamSummary()+liveTeam();
    const list=members();
    return '<div class="ca-team-intro"><div class="ca-team-totem">'+stack(list,'ca-stack-large')+'</div><div><div class="ca-eyebrow">'+(list.length===1?'One familiar teammate':'Different minds. Shared ground.')+'</div><h2>'+ (list.length===1?'Your teammate.':'Your collab.')+'</h2><p>'+list.length+' teammate'+(list.length===1?'':'s')+' · one conversation · shared context</p><button type="button" class="ca-context-link cursor-interaction" data-action="view-chat">Open conversation '+icon('arrow-up-right')+'</button></div></div><div class="ca-roster-heading"><span class="ca-eyebrow">In this conversation</span><span class="ca-small">Character · model · role</span></div><div class="ca-roster">'+list.map(m=>'<article class="ca-member-row">'+portrait(m)+'<div class="ca-member-name"><h3>'+esc(m.name)+'</h3><small>'+esc(m.job)+'</small></div><div class="ca-member-engine"><span>'+esc(m.engine)+'</span><small>'+esc(m.model)+'</small></div>'+button('Customize','edit',false,'data-id="'+m.id+'" aria-label="Customize '+esc(m.name)+'"')+'</article>').join('')+'</div><div class="ca-roster-bottom">'+button(icon('plus')+'Add teammate','add',false,list.length>=6?'disabled':'')+'<span class="ca-small">'+(list.length>=6?'Six teammates in this preview':'A new teammate adds a stone to the stack.')+'</span></div><div class="ca-team-foot"><p>Keep the character. Pick the model.<br>Give it a role for the work at hand.</p><div class="ca-character-family" aria-label="Six available character styles">'+characters.map(a=>portrait(a)).join('')+'</div></div><div class="ca-actions">'+button(icon('book-open')+'Shared context','memory')+(state.chat==='welcome'?button(icon('arrow-right-to-line')+'Continue session','handoff'):'')+'</div>';
  }
  function composer(){return '<form id="ca-compose-form" class="ca-compose"><label for="ca-message" class="ca-sr">Message your teammates</label><textarea id="ca-message" rows="2" maxlength="600" placeholder="What do you have in mind?" required></textarea><div class="ca-compose-bottom"><label class="ca-recipient" for="ca-recipient">To<select id="ca-recipient">'+(members().length>1?'<option>Collab</option>':'')+members().map(m=>'<option>'+esc(m.name)+'</option>').join('')+'</select></label><button type="submit" class="ca-button ca-primary cursor-interaction">Send '+icon('arrow-up')+'</button></div></form><div class="ca-compose-help">Example messages · no live agents connected</div>';}
  function chat(){if(state.chat==='current')return messagingView()+'<details class="am-activity" data-uw-disclosure="activity"><summary>Activity &amp; history <small>Agent notes, reviews and handoffs</small></summary>'+currentChat()+'</details>';if(state.chat==='live')return humanChat(state.chat)+disabledComposer();
    const b=builder(),r=reviewer();let content='';
    if(state.chat==='welcome')content='<div class="ca-day">TODAY · EXAMPLE CONVERSATION</div><div class="ca-user">Make the welcome page feel like Cairn. Keep the first screen simple, then give it an independent review.</div><article class="ca-message">'+portrait(b)+'<div><div class="ca-speaker"><strong>'+esc(b.name)+'</strong><small>'+esc(b.engine)+' · draft author</small></div><p>I kept the stone-and-paper direction and brought the conversation to the center. Here’s the draft.</p><button class="ca-context-link cursor-interaction" data-action="memory">'+icon('book-open')+'3 remembered decisions '+icon('chevron-right')+'</button><div class="ca-result"><button type="button" class="ca-result-main cursor-interaction" data-action="view-work"><div class="ca-result-art"><span class="ca-eyebrow">Cairn remembers</span><div class="ca-mini-title">Good work<br>carries forward.</div></div><div class="ca-result-copy"><strong>Welcome page</strong><small>Interactive draft · revision '+rev()+'</small><span class="ca-status">Open result →</span></div></button><div class="ca-result-foot"><span>1 page · 2 changes</span><span class="ca-status">'+status()+'</span></div></div></div></article><article class="ca-message">'+portrait(r)+'<div><div class="ca-speaker"><strong>'+esc(r.name)+'</strong><small>'+esc(r.engine)+' · review author</small></div><p>Let people begin with what they want to do. The team setup can wait until they need it.</p><div class="ca-review"><p>'+(state.revision===3?'Move setup choices behind “Start a conversation.”':state.reviewed===4?'This review covers revision 04. It is ready for your decision.':'Suggestion applied to revision 04. The earlier review still belongs to revision 03.')+'</p><div class="ca-actions">'+(state.revision===3?button('Apply suggestion','apply',true):button(state.reviewed===4?'Open result':'Review revision 04',state.reviewed===4?'view-work':'review',true))+button('See changes','changes')+'</div></div></div></article>';
    else if(state.chat==='research'){const m=members()[0];content='<div class="ca-day">RESEARCH · EXAMPLE CONVERSATION</div><div class="ca-user">Which other AIs would be useful in Cairn?</div><article class="ca-message">'+portrait(m)+'<div><div class="ca-speaker"><strong>'+esc(m.name)+'</strong><small>'+esc(m.engine)+' · research</small></div><p>Start with a useful job, then choose a model to try. Keep the same character as you compare connections.</p><div class="ca-actions">'+button('Choose a teammate','view-team',true)+'</div></div></article>';}
    else content='<div class="ca-new-hero">'+stack(members(),'ca-stack-large')+'<h2>What are we making?</h2><p>Start the conversation. Bring in another perspective whenever you need one.</p><div class="ca-actions" style="justify-content:center">'+button('Choose the team','view-team')+'</div></div>';
    if(state.chat==='welcome'&&state.continued)content+='<div class="ca-handoff-note">'+icon('check')+'Example handoff to '+esc(member(state.handoff)?.name||'your teammate')+' · result, decisions and next step</div>';
    content+=state.messages.filter(m=>m.chat===state.chat).map(m=>'<div class="ca-user"><div class="ca-small">You → '+esc(m.to)+'</div>'+esc(m.text)+'</div>').join('');
    return '<div class="ca-chat">'+content+composer()+'</div>';
  }
  function work(){if(state.chat==='current')return currentWork();if(state.chat==='live')return liveWork(state.chat);
    if(state.chat!=='welcome')return '<div class="ca-new-hero">'+portrait(members()[0])+'<h2>Room for the result.</h2><p>The useful things you make together will live here.</p>'+button('Back to conversation','view-chat')+'</div>';
    const ready=state.reviewed===state.revision;
    const demo='<div class="ca-page-demo"><div class="ca-demo-logo">CAIRN / REMEMBERS</div><div class="ca-eyebrow">A place for your ideas to grow</div><h3>Good work<br>carries<br>forward.</h3><p>Your conversations, decisions and discoveries. Ready for whatever comes next.</p><span class="ca-demo-start">'+(state.revision===3?'Choose your team':'Start a conversation')+' ↗</span><div class="ca-demo-bottom"><span>Your memory.<br>Your choice of AI.</span>'+portrait(builder())+'</div></div>';
    const changes='<div class="ca-code"><span class="ca-small">welcome.html · revision 03 → 04</span>\n\n  Good work carries forward.\n\n<span class="ca-del">− Choose your team</span><span class="ca-add">+ Start a conversation</span>\n<span class="ca-del">− Show model setup on the welcome page</span><span class="ca-add">+ Offer team setup inside the conversation</span>\n  Keep the stone-and-paper identity.</div>';
    return '<div class="ca-page-heading"><div><div class="ca-eyebrow">From conversation to something useful</div><h2 style="margin-top:7px">The welcome page</h2><p>Revision '+rev()+' · draft and review kept together</p></div><span class="ca-status">'+status()+'</span></div><div class="ca-artifact"><div class="ca-artifact-bar"><span>Welcome page · v'+rev()+'</span><div class="ca-segment"><button data-action="artifact-preview" aria-pressed="'+(state.artifact==='preview')+'">Preview</button><button data-action="artifact-changes" aria-pressed="'+(state.artifact==='changes')+'">Changes</button></div></div>'+(state.artifact==='preview'?demo:changes)+'</div><div class="ca-review-bar"><div><strong>'+esc(reviewer().name)+' · '+(ready?'reviewed revision '+rev():'review needed')+'</strong><p>'+(state.accepted?'Accepted in this example.':ready?'Your decision applies to this revision.':'The earlier review covers revision 03.')+'</p></div>'+(state.accepted?button('History','history'):!ready?button('Request review','review',true):state.revision===3?button('Apply suggestion','apply',true):button('Accept revision 04','accept',true))+'</div><div class="ca-actions">'+button('Decisions used','memory')+button('Continue session','handoff')+'</div>';
  }
  const recipes={make:{name:'Make + review',description:'One teammate makes it. Another takes a fresh look.',arts:['steady','scout']},research:{name:'Research + write',description:'Gather the evidence, then turn it into a useful draft.',arts:['scout','kin']},solo:{name:'Solo, with memory',description:'One familiar teammate and the context you need.',arts:['anchor']}};
  function sampleLibrary(){return '<div class="ca-page-heading"><div><div class="ca-eyebrow">Reusable ways to work</div><h2 style="margin-top:7px">Start with a rhythm.</h2><p>Roles and instructions you can reuse with your own characters and models.</p></div></div><div class="ca-recipes">'+Object.entries(recipes).map(([id,r])=>'<article class="ca-recipe">'+stack(r.arts.map(art=>({art})))+'<h3>'+r.name+'</h3><p>'+r.description+'</p><div class="ca-actions">'+button('Try this setup','use-recipe',true,'data-recipe="'+id+'"')+button(state.saved.includes(id)?'Kept for this session':'Keep for this session','save-recipe',false,'data-recipe="'+id+'" aria-pressed="'+state.saved.includes(id)+'"')+'</div></article>').join('')+'</div><div class="ca-team-note">Private sample setups. Kept choices last for this preview session. Choosing one opens a draft conversation in this preview.</div>';}
  function library(){return harnessLibrary()+'<details class="hl-samples" data-uw-disclosure="sample-library"><summary>Explore simulated setups</summary>'+sampleLibrary()+'</details>';}
  function customizer(){
    return '<div class="ca-custom-identity">'+portrait(draft)+'<div><strong>'+esc(draft.name||'Your teammate')+'</strong><div class="ca-small">'+esc(draft.engine)+' · '+esc(draft.job)+'</div></div></div><label class="ca-field" for="ca-name">Name<input id="ca-name" maxlength="28" value="'+esc(draft.name)+'"></label><div class="ca-field-label">Character</div><div class="ca-character-picker" role="group" aria-label="Choose a character">'+characters.map(art=>'<button type="button" class="ca-character-option cursor-interaction" data-action="choose-art" data-art="'+art+'" aria-pressed="'+(draft.art===art)+'">'+portrait(art)+'<span>'+cap(art)+'</span></button>').join('')+'</div><div class="ca-model-fields"><label class="ca-field" for="ca-engine">AI connection<select id="ca-engine">'+engines.map(e=>'<option '+(draft.engine===e?'selected':'')+'>'+e+'</option>').join('')+'</select></label><label class="ca-field" for="ca-model">Model<input id="ca-model" maxlength="60" value="'+esc(draft.model)+'" placeholder="Connection default"></label></div><label class="ca-field" for="ca-job">Role in this conversation<select id="ca-job">'+jobs.map(j=>'<option '+(draft.job===j?'selected':'')+'>'+j+'</option>').join('')+'</select></label><div class="ca-small ca-custom-permission">'+rights(draft)+'</div><p class="ca-custom-error" role="alert">'+esc(error)+'</p><div class="ca-actions">'+button(editId?'Save changes':'Add to conversation','save-member',true)+button('Cancel','close')+'</div>'+(editId?'<div class="ca-remove-row">'+button('Remove from conversation','remove-member',false,members().length===1?'disabled':'')+'</div>':'')+'<p class="ca-source">Model choices are simulated. Changing the AI keeps your chosen character.</p>';
  }
  function memory(){return '<p class="ca-intro">The shared context for this conversation.</p><div class="ca-fact"><span class="ca-status">Current direction</span><p>Keep the first screen focused on the conversation. Team choices are one step away.</p><div class="ca-source">Example decision · design direction</div></div><div class="ca-fact"><span class="ca-eyebrow">Identity</span><p>Living Stone characters. One stone for a teammate; a stack for a collab. Choose the model separately.</p></div><div class="ca-fact"><span class="ca-eyebrow">Working together</span><p>One draft editor. Independent reviewers read and comment. You decide what to accept.</p></div>'+button('See result history','history');}
  function history(){return '<ul class="ca-history"><li>Direction carried forward<small>Simple first screen · Cairn identity</small></li><li>Revision 03 drafted<small>Welcome page attached to the conversation</small></li><li>Independent review returned<small>One suggestion on revision 03</small></li>'+(state.revision===4?'<li>Suggestion applied<small>Revision 04 created; previous review retained</small></li>':'')+(state.reviewed===4?'<li>Revision 04 reviewed<small>Review matches the current result</small></li>':'')+(state.accepted?'<li>You accepted revision 04<small>Example only · no publication</small></li>':'')+'</ul><p class="ca-source">Illustrative history. No live memory records are changed by this preview.</p>';}
  function handoff(){return '<p class="ca-intro">Carry the work into a fresh session with the teammate you choose.</p><ul class="ca-history"><li>Welcome page · revision '+rev()+'<small>Current result and changes</small></li><li>Three relevant decisions<small>First screen · Cairn identity · edit ownership</small></li><li>'+status()+'<small>Review revision '+String(state.reviewed).padStart(2,'0')+'</small></li></ul><label class="ca-field" for="ca-handoff">Continue with<select id="ca-handoff">'+members().map(m=>'<option value="'+m.id+'" '+(state.handoff===m.id?'selected':'')+'>'+esc(m.name)+' · '+esc(m.engine)+'</option>').join('')+'</select></label><label class="ca-choice-row"><input id="ca-scope" type="checkbox" '+(state.scope?'checked':'')+'>Include only this result, relevant decisions and next step.</label><div class="ca-actions">'+button('Preview handoff','do-handoff',true,state.scope?'':'disabled')+'</div><p class="ca-source">Simulation only. No session starts and no context is sent.</p>';}
  function panel(){
    if(!state.panel)return '';
    const titles={appearance:'Change rock and color',inspector:'Teammate details',sources:'Sources & coverage',custom:editId?'Make it your teammate.':'Bring someone in.',memory:'The memory behind the work',history:'How the result came together',handoff:'Carry this forward'};
    const live=state.chat==='live'||state.chat==='current';
    const source=()=>state.chat==='current'?currentSources():sourcesPanel(state.chat,liveSources);
    const body=live?{inspector:()=>state.chat==='current'?currentTeam():inspectorView(inspectorRole,state.chat,portrait,role=>appearanceMember(role,state.chat==='current'?'current':'old')),sources:source,appearance:()=>appearancePanel(portrait),memory:source,history:source,handoff:source}:{custom:customizer,memory,history,handoff};
    return '<div class="ca-overlay"><section class="ca-sheet" role="dialog" aria-modal="true" aria-labelledby="ca-sheet-title"><div class="ca-sheet-top"><div><div class="ca-eyebrow">Cairn / '+(['custom','appearance','inspector'].includes(state.panel)?'Your teammate':'Context')+'</div><h2 id="ca-sheet-title">'+titles[state.panel]+'</h2></div><button class="ca-quiet cursor-interaction" data-action="close" aria-label="Close details">Close</button></div>'+body[state.panel]()+'</section></div>';
  }
  const teammateClient=attachTeammates(state.entry,render,root);
  function fit(){const shell=root.querySelector('.ca-shell'),sheet=root.querySelector('.ca-sheet');if(shell)shell.style.minHeight=sheet?Math.max(820,Math.ceil(sheet.getBoundingClientRect().height)+34)+'px':'';}
  function focusDescriptor(){
    const el=document.activeElement;
    if(!el||el===document.body||!root.contains(el))return null;
    if(el.id)return {id:el.id};
    const keys=['currentAction','currentExpand','currentScope','action','target','role','chat','art','recipe','dir','surface','scopeTarget','profileField','runField','selectMember'];
    const data=Object.fromEntries(keys.filter(k=>el.dataset[k]!==undefined).map(k=>[k,el.dataset[k]]));
    return Object.keys(data).length?{data}:null;
  }
  function restoreFocus(saved){
    if(!saved)return;
    const candidates=[...root.querySelectorAll('button,input,textarea,select,[tabindex]')];
    let next=saved.id?candidates.find(el=>el.id===saved.id):candidates.find(el=>Object.entries(saved.data).every(([k,v])=>el.dataset[k]===v));
    if(!next?.getClientRects().length)next=root.querySelector(state.view==='teammates'?'[data-profile-field="name"]':'.uw-surface-tabs [aria-selected="true"],.ca-tabs [aria-selected="true"],.ca-navlink[aria-current="page"]');
    if(next?.getClientRects().length)next.focus({preventScroll:true});
  }
  function render(){const messageScroll=captureMessagingScroll();const savedFocus=focusDescriptor();contextPreview.deactivate();realContext.deactivate();const expanded=new Set([...root.querySelectorAll("details[data-uw-disclosure][open]")].map(el=>el.dataset.uwDisclosure));root.dataset.theme=state.theme;root.dataset.mobile=state.mobile;root.dataset.density=state.density;root.dataset.result=state.result;const special=['start','teammates','projects','library'].includes(state.view),views={team,chat,work,library,start:()=>(state.entry.surface==='team'?contextTeamSummary():'')+startView(state.entry,portrait),teammates:()=>teammatesView(state.entry,portrait),projects:projectsView};mount.innerHTML='<div class="ca-shell">'+sidebar()+'<main class="ca-main" '+(state.panel?'inert':'')+'>'+header()+'<section class="ca-content" id="ca-view" '+(special?'aria-label="'+({start:'Start a conversation',teammates:'My teammates',projects:'Projects',library:'Ways to work'}[state.view])+'"':'role="tabpanel" aria-labelledby="ca-tab-'+state.view+'"')+'>'+views[state.view]()+'</section><footer class="ca-footer"><span>'+(state.view==='start'||state.view==='teammates'||state.view==='projects'?'Local teammate candidate · no conversation dispatch':state.view==='library'?'Read-only local Harness Library · simulated setups are labeled':state.chat==='live'?'Previous conversation · source-backed and read-only':state.chat==='current'?'Cairn · Continuity · local messaging test':'Design examples · simulated activity · no agent connected')+'</span>'+(special?'':'<button class="ca-quiet cursor-interaction" data-action="history">'+icon('history')+'History</button>')+'</footer></main>'+panel()+'</div>';if(state.panel)root.querySelector('.ca-sidebar').inert=true;globalThis.lucide?.createIcons({attrs:{width:16,height:16}});for(const detail of root.querySelectorAll("details[data-uw-disclosure]"))if(expanded.has(detail.dataset.uwDisclosure))detail.open=true;if(state.panel==='inspector')contextPreview.mount(root.querySelector('.lr-inspector'));if(state.panel==='inspector')realContext.mount(root.querySelector('.lr-inspector'),state.chat==='current'?inspectorRole:null);fit();restoreFocus(savedFocus);restoreMessagingScroll(messageScroll);}
  function readDraft(){if(!draft)return;draft.name=root.querySelector('#ca-name')?.value||draft.name;draft.engine=root.querySelector('#ca-engine')?.value||draft.engine;draft.model=root.querySelector('#ca-model')?.value||'Connection default';draft.job=root.querySelector('#ca-job')?.value||draft.job;}
  function send(){const input=root.querySelector('#ca-message');if(!input)return;const text=input.value.trim();if(!text){input.focus();return;}state.messages.push({text:text.slice(0,600),to:root.querySelector('#ca-recipient').value,chat:state.chat});state.messages=state.messages.slice(-5);render();persist();root.querySelector('#ca-message').focus();announce('Example message added. No agent was contacted.');}
  root.addEventListener('click',e=>{
    if(e.target.closest('#ca-compose-form button[type=submit]')){e.preventDefault();send();return;}
    const el=e.target.closest('button[data-action]');if(!el||el.disabled)return;const a=el.dataset.action,old=state.panel;if(['edit-collab-title','cancel-collab-title','mate-appearance'].includes(a))return;
    if(a.startsWith('teammate-')){teammateClient.action(a,el.dataset.target,el);return;}
    if(a.startsWith('view-')){state.view=a.slice(5);state.panel=null;}
    else if(a==='start-chat'||a==='my-teammates'||a==='projects'){state.view=({"start-chat":"start","my-teammates":"teammates",projects:"projects"})[a];if(a==='start-chat')state.entry.surface='chat';state.panel=null;state.mobile=false;}
    else if(a==='entry-surface'){const surface=el.dataset.surface;if(!['chat','work','team'].includes(surface))return;state.entry.surface=surface;}
    else if(a==='entry-mode'){state.entry.mode=el.dataset.mode;if(state.entry.mode==='solo')state.entry.targets=state.entry.targets.slice(0,1);}
    else if(a==='choose-target'){const id=el.dataset.target;if(!state.entry.profiles[id])return;selectSnapshot(state.entry,id);if(state.entry.mode==='solo')state.entry.targets=[id];else if(state.entry.targets.includes(id)){if(state.entry.targets.length>1)state.entry.targets=state.entry.targets.filter(v=>v!==id);}else state.entry.targets=[...state.entry.targets,id];}
    else if(a==='reset-profile-color'){if(!state.entry.profiles[el.dataset.target])return;state.entry.profiles[el.dataset.target].hex=null;teammateClient.touch(el.dataset.target);}
    else if(a==='move-target'){const id=el.dataset.target,at=state.entry.targets.indexOf(id),to=at+Number(el.dataset.dir);if(at>=0&&to>=0&&to<state.entry.targets.length){const next=[...state.entry.targets];[next[at],next[to]]=[next[to],next[at]];state.entry.targets=next;}}
    else if(a==='open-chat'){state.chat=el.dataset.chat;state.view='chat';state.mobile=false;state.panel=null;if(state.chat==='live'||state.chat==='current')setReadinessBinding(state.chat==='current'?'new':'old');}
    else if(a==='open-team'){if(state.chat!=='live'&&state.chat!=='current')state.chat='live';setReadinessBinding(state.chat==='current'?'new':'old');state.view='team';state.panel=null;state.mobile=false;}
    else if(a==='open-sources'){if(state.chat!=='live'&&state.chat!=='current')state.chat='live';state.panel='sources';state.mobile=false;}
    else if(a==='inspect-stone'){if(el.dataset.chat){state.chat=el.dataset.chat;setReadinessBinding(state.chat==='current'?'new':'old');}inspectorRole=el.dataset.role;state.panel='inspector';state.mobile=false;}
    else if(a==='open-work-example'){state.chat='welcome';state.view='work';state.panel=null;state.mobile=false;}
    else if(a==='mobile')state.mobile=!state.mobile;
    else if(a==='library'){state.view='library';state.mobile=false;}
    else if(a==='new'){state.rosters.draft=[{...initial[0],id:'draft-a'}];state.chat='draft';state.view='chat';state.mobile=false;}
    else if(a==='customize-current-seat'){const seat=currentAppearanceSeat(el.dataset.seatKey);if(!seat)return;openReportedAppearance(seat);state.panel='appearance';}
    else if(a==='edit-live-appearance'&&['live','current'].includes(state.chat)){openAppearance(el.dataset.role,state.chat==='current'?'current':'old');state.panel='appearance';}
    else if(a==='choose-live-art'){chooseAppearanceArt(el.dataset.art);}
    else if(a==='reset-live-color'){resetAppearanceColor();}
    else if(a==='save-live-appearance'){const result=saveAppearance();if(result.persisted){state.panel=null;announce(result.member.name+' appearance saved in this browser.');}else announce('Could not save appearance. Draft retained.');}
    else if(a==='add'||a==='edit'){
      if(a==='add'&&members().length>=6)return;
      editId=a==='edit'?el.dataset.id:null;
      const art=characters.find(c=>!members().some(m=>m.art===c))||'kin';
      draft=editId?{...member(editId)}:{id:'mate-'+Date.now().toString(36),name:cap(art),art,engine:'Gemini',model:'Connection default',job:'Researcher'};
      error='';state.panel='custom';
    }
    else if(a==='choose-art'){readDraft();draft.art=el.dataset.art;}
    else if(a==='save-member'){
      readDraft();draft.name=draft.name.trim()||cap(draft.art);
      if(['Builder','Writer'].includes(draft.job)&&members().some(m=>m.id!==editId&&['Builder','Writer'].includes(m.job))){error='This conversation already has a draft editor. Choose a different role, or change that teammate’s role first.';render();root.querySelector('#ca-job').focus();return;}
      if(editId)state.rosters[state.chat]=members().map(m=>m.id===editId?{...draft}:m);else state.rosters[state.chat]=[...members(),{...draft}];
      state.panel=null;state.view='team';announce(editId?'Teammate updated.':'Teammate added to the stack.');
    }
    else if(a==='remove-member'){if(members().length<=1)return;state.rosters[state.chat]=members().filter(m=>m.id!==editId);state.panel=null;announce('Teammate removed. The conversation stays here.');}
    else if(a==='close'){if(state.panel==='appearance')cancelAppearance();state.panel=null;}
    else if(['memory','history','handoff'].includes(a)){state.panel=a;if(a==='handoff')state.handoff=members()[0].id;}
    else if(a==='apply'){state.revision=4;state.accepted=false;announce('Suggestion applied. Revision 04 needs a fresh review.');}
    else if(a==='review'){state.reviewed=state.revision;state.view='work';announce('Example review completed.');}
    else if(a==='accept'){if(state.reviewed===state.revision){state.accepted=true;announce('Revision accepted in the preview.');}}
    else if(a==='changes'){state.view='work';state.artifact='changes';}
    else if(a.startsWith('artifact-'))state.artifact=a.slice(9);
    else if(a==='do-handoff'&&state.scope){state.continued=true;state.panel=null;state.view='chat';announce('Example handoff prepared. No context was sent.');}
    else if(a==='save-recipe'){const id=el.dataset.recipe;state.saved=state.saved.includes(id)?state.saved.filter(v=>v!==id):[...state.saved,id];}
    else if(a==='use-recipe'){
      const id=el.dataset.recipe;state.recipe=id;state.rosters.draft=recipes[id].arts.map((art,i)=>({id:'draft-'+i,name:cap(art),art,engine:i?'Claude':'Codex / OpenAI',model:'Connection default',job:id==='solo'?'Teammate':id==='research'?(i?'Writer':'Researcher'):(i?'Reviewer':'Builder')}));state.chat='draft';state.view='team';
    }
    render();persist();
    if(a==='edit-live-appearance')root.querySelector('.ca-sheet [data-action="choose-live-art"][aria-pressed="true"]')?.focus();
    else if(state.panel&&!old)root.querySelector('.ca-sheet button')?.focus();
    else if(a==='entry-surface')root.querySelector('#uw-tab-'+state.entry.surface)?.focus();
    else if(a==='choose-art')root.querySelector('[data-art="'+draft.art+'"]')?.focus();
    else if(old&&!state.panel)(root.querySelector('[data-id="'+editId+'"]')||root.querySelector('.ca-tab'))?.focus();
  });
  root.addEventListener('change',e=>{
    if(e.target.dataset.runField){updateRunField(e.target);return;}
    if(e.target.id==='uw-project'){state.entry.project=e.target.value;if(state.entry.project==='none')for(const id of Object.keys(state.entry.scopes))if(state.entry.scopes[id]==='project')state.entry.scopes[id]='thread';render();return;}
    if(e.target.id==='uw-harness'){state.entry.harness=e.target.value;render();return;}
    if(e.target.dataset.scopeTarget){const id=e.target.dataset.scopeTarget;if(!state.entry.profiles[id]||!['thread','project','vault'].includes(e.target.value)||e.target.value==='project'&&state.entry.project==='none')return;state.entry.scopes[id]=e.target.value;render();return;}
    if(e.target.dataset.profileField){const id=e.target.dataset.target,field=e.target.dataset.profileField,styleOpen=!!e.target.closest('.uw-style')?.open;if(!state.entry.profiles[id]||!['name','rock','hex','default_roles','personality','instructions'].includes(field))return;let value=e.target.value;if(field==='rock'&&!characters.includes(value))return;if(field==='hex'&&!validColor(value))return;value=String(value).slice(0,field==='instructions'?400:field==='personality'?240:field==='default_roles'?100:28);teammateClient.touch(id);state.entry.profiles[id][field]=field==='default_roles'?value.split(',').map(v=>v.trim()).filter(Boolean).slice(0,8):value;if(field==='rock'){const art=e.target.closest('.uw-profile')?.querySelector('.uw-profile-head .ca-portrait');if(art)art.outerHTML=portrait({art:value,color:state.entry.profiles[id].hex,tone:'original'});}return;}
    if(e.target.id==='rc-rock-color'){chooseAppearanceColor(e.target.value);render();root.querySelector('#rc-rock-color')?.focus();return;}
    if(['ca-engine','ca-job'].includes(e.target.id)){const id=e.target.id;readDraft();if(id==='ca-engine')draft.model='Connection default';render();root.querySelector('#'+id).focus();}
    if(e.target.id==='ca-handoff'){state.handoff=e.target.value;persist();}
    if(e.target.id==='ca-scope'){state.scope=e.target.checked;render();root.querySelector('#ca-scope').focus();persist();}
  });
  function updateRunField(el){
    const id=el.dataset.target,field=el.dataset.runField;if(!updateRun(state.entry,id,field,el.value))return;
    for(const summary of root.querySelectorAll('[data-role-summary="'+id+'"]'))summary.textContent=resolvedRole({...state.entry,profiles:{...state.entry.profiles,...state.entry.snapshots}},id);
    if(field==='engine'){const model=root.querySelector('[data-run-field="model"][data-target="'+id+'"]');if(model){model.value='';model.disabled=!el.value;}const status=root.querySelector('[data-connection-status="'+id+'"]'),connection=CONNECTIONS.find(c=>c.id===el.value);if(status&&connection){status.innerHTML='<span class="uw-tier">'+esc(connection.tier||'NOT SELECTED')+'</span> '+esc(connection.status);}}
  }
  root.addEventListener('input',e=>{
    if(e.target.id==='teammate-import'){state.entry.persistence.importText=e.target.value;return;}
    if(e.target.dataset.runField){updateRunField(e.target);return;}
    const id=e.target.dataset.profileField&&e.target.dataset.target,field=e.target.dataset.profileField;
    if(!id||!state.entry.profiles[id]||!['name','default_roles','personality','instructions','hex'].includes(field))return;
    const value=String(e.target.value).slice(0,field==='instructions'?400:field==='personality'?240:field==='default_roles'?100:28);
    if(field==='hex'&&!validColor(value))return;
    teammateClient.touch(id);state.entry.profiles[id][field]=field==='default_roles'?value.split(',').map(v=>v.trim()).filter(Boolean).slice(0,8):value;
    if(field==='hex'){const picker=e.target.closest('.uw-color-picker');if(picker)picker.dataset.original='false';const card=e.target.closest('.uw-profile');const art=card?.querySelector('.uw-profile-head .ca-portrait');if(art)art.outerHTML=portrait({art:state.entry.profiles[id].rock,color:value,tone:'original'});const output=card?.querySelector('[data-color-label]');if(output)output.textContent=value;const reset=card?.querySelector('[data-action="reset-profile-color"]');if(reset)reset.disabled=false;}
    if(field==='name'){const label=e.target.closest('.uw-profile')?.querySelector('.uw-profile-head strong');if(label)label.textContent=value||'Your teammate';}
  });
  root.addEventListener('submit',e=>{e.preventDefault();if(e.target.id==='ca-compose-form')send();});
  root.addEventListener('keydown',e=>{
    if(e.target.matches('.uw-surface-tabs [role="tab"]')&&['ArrowLeft','ArrowRight','Home','End'].includes(e.key)){
      e.preventDefault();
      const surfaces=['chat','work','team'],at=surfaces.indexOf(e.target.dataset.surface);
      const next=e.key==='Home'?0:e.key==='End'?surfaces.length-1:(at+(e.key==='ArrowRight'?1:surfaces.length-1))%surfaces.length;
      state.entry.surface=surfaces[next];render();persist();root.querySelector('#uw-tab-'+state.entry.surface)?.focus();return;
    }
    if(e.key==='Enter'&&e.target.id==='ca-message'&&!e.shiftKey&&!e.altKey&&!e.isComposing&&e.keyCode!==229){e.preventDefault();if(!e.repeat)send();}
    if(state.panel&&e.key==='Escape'){if(state.panel==='appearance')cancelAppearance();state.panel=null;render();persist();root.querySelector('.ca-tab')?.focus();}
    if(state.panel&&e.key==='Tab'){const items=[...root.querySelector('.ca-sheet').querySelectorAll('button:not(:disabled),input:not(:disabled),select:not(:disabled),textarea:not(:disabled),summary,a[href]')].filter(el=>el.getClientRects().length),first=items[0],last=items[items.length-1];if(e.shiftKey&&document.activeElement===first){e.preventDefault();last.focus();}else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();first.focus();}}
  });
  /* Standalone: widget state cannot change this view. */
  loadAppearance();setPresentation(appearanceMember);setPortrait(portrait);render();new ResizeObserver(fit).observe(root);
  fetch('/api/workspace-links',{cache:'no-store'}).then(r=>r.ok?r.json():null).then(value=>{const link=gardenLink(value?.garden_url);if(link){gardenUrl=link;render();}}).catch(()=>{});
  startMessaging(root,()=>{if(state.chat==='current'&&!state.panel)render();},()=>state.chat==='current'&&!state.panel,portrait,seat=>{openReportedAppearance(seat);state.panel='appearance';render();});
  teammateClient.start();
  startReadiness(root);
  startCurrent(root,()=>{if(state.chat==='current'&&!state.panel)render();},()=>state.chat==='current'&&!state.panel,portrait);
  startFeed(root,()=>{if(state.chat==='live'&&['chat','work','team'].includes(state.view)&&!state.panel)refreshView(render);});
  startHarness(root,()=>{if(state.view==='library'){const y=scrollY;render();scrollTo(0,y);}});
  if(globalThis.Tweak){const tweak=new Tweak({container:root,onChange:()=>{render();persist();}});tweak.addSelect(state,'theme',{label:'Cairn palette',options:[{label:'Dusk / stone',value:'dusk'},{label:'Dawn / paper',value:'dawn'},{label:'Match appearance',value:'system'}]});tweak.addSelect(state,'density',{label:'Conversation spacing',options:[{label:'Comfortable',value:'comfortable'},{label:'Compact',value:'compact'}]});tweak.addSelect(state,'result',{label:'Results in chat',options:[{label:'Visual preview',value:'visual'},{label:'Compact attachment',value:'compact'}]});}
})();
