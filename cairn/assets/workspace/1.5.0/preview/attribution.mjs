// Presentation associations only. Never import this module for routing or authority.
// Synthetic example roster. No names, models or connector accounts create entries.
export const DISPLAY_PARTICIPANTS=Object.freeze([
 {role:'codex',scope:'old',id:'00000000-0000-4000-9000-000000000002',session:'codex-00000000-0000-4000-9000-000000000002'},
 {role:'claude',scope:'old',id:'00000000-0000-4000-9000-000000000010',session:'00000000-0000-4000-9000-000000000010'},
 {role:'codex',scope:'current',id:'00000000-0000-4000-9000-000000000003',session:'codex-00000000-0000-4000-9000-000000000003'},
 {role:'claude',scope:'current',id:'00000000-0000-4000-9000-000000000012',session:'00000000-0000-4000-9000-000000000012'},
 {role:'specs',scope:'current',id:'00000000-0000-4000-9000-000000000001',session:'00000000-0000-4000-9000-000000000001'},
 // Synthetic continuation example; presentation only.
 {role:'claude',scope:'current',id:'00000000-0000-4000-9000-000000000005',session:'00000000-0000-4000-9000-000000000005'}
].map(Object.freeze));
const names={codex:'Codex',claude:'Claude',specs:'Specs'};
const families={codex:'codex',claude:'claude',specs:'specs_bridge'};
const claim=/^(Codex task|Claude (?:reviewer )?session|Specs thread) ([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/i;
const unknown=reason=>({role:'unknown',scope:null,label:'Unknown author',tier:'unknown',reason});

export function messagePresentation(m){
 const captured=m.kind==='conversation_turn';
 const recorded=captured&&DISPLAY_PARTICIPANTS.find(p=>p.session===m.session);
 if(recorded&&m.speaker==='user')return {role:'owner',scope:null,label:'You',tier:'recorded',reason:'User turn in a recorded participant session.'};
 if(recorded&&m.speaker==='agent')return {...pick(recorded),tier:'recorded',reason:'Recorded participant session. Display association is not permission to act.'};
 // A captured but unbound turn is never reclassified through its quoted content.
 if(captured)return unknown('Recorded source is not associated with a participant.');
 if(m.fields?.PROTOCOL!=='CAIRN_RELAY_V0_6')return unknown('No recognized participant attribution.');
 const matched=typeof m.fields.FROM==='string'&&claim.exec(m.fields.FROM.trim());
 if(!matched)return unknown('No exact participant claim.');
 const role=matched[1].split(' ')[0].toLowerCase();
 const member=DISPLAY_PARTICIPANTS.find(p=>p.role===role&&p.id===matched[2].toLowerCase());
 if(!member)return unknown('The claimed session is not in the participant display map.');
 const channel=m.identity?.channel_family;
 if(!channel||channel==='other')return unknown('Connection does not establish a compatible source family.');
 if(channel!==families[role])return unknown('Conflicting attribution: connection and claimed participant differ.');
 return {...pick(member),tier:'reported',reason:'The note names this participant through a compatible connection. Exact author is reported, not verified.'};
}
function pick(member){return {role:member.role,scope:member.scope,label:names[member.role]};}
