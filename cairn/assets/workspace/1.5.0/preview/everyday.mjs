// Everyday's one live view. Only messaging starts; gated feature adapters do not.
import {messagingView,startMessaging} from './messaging.mjs';
const root=document.getElementById('cairn-ade-stacks');
const mount=root.querySelector('#ca-app');
function render(){
 if(mount.querySelector('#am-compose'))return;
 mount.innerHTML='<main class="ca-main"><header class="ca-header"><div class="ca-breadcrumb">Cairn / Personal workspace</div><h1>Everyday workspace</h1></header><section class="ca-content">'+messagingView()+'</section></main>';
}
async function start(){
 const abort=new AbortController(),timer=setTimeout(()=>abort.abort(),10000);
 try{
  const response=await fetch('/api/messages',{cache:'no-store',signal:abort.signal}),value=await response.json();
  if(!response.ok)throw Error(value.error||'The workspace is unavailable.');
  if(['ade-everyday-ui/2','ade-everyday-ui/3'].includes(value.everyday?.schema)){
   const style=document.createElement('link');style.rel='stylesheet';style.href='./messaging-m2b.css';document.head.append(style);
   const {startM2B}=await import('./messaging-m2b.mjs');await startM2B(root,value);
  }else if(value.everyday?.schema==='ade-everyday-ui/1'){render();startMessaging(root,render,()=>true);}
  else throw Error('This workspace contract is not supported.');
 }catch(error){mount.replaceChildren();const line=document.createElement('p');line.setAttribute('role','alert');line.textContent=error.message;const retry=document.createElement('button');retry.textContent='Retry workspace';retry.onclick=start;mount.append(line,retry);}finally{clearTimeout(timer);}
}
start();
