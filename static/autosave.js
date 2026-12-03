'use strict';
// Autosave enhancement for the original АРМ Кафедра 4.1 editors.
// Debounced, serialized draft saves. Capture the form before navigation so a
// slow response never overwrites a later edit. This does not update a registry
// document or an approval snapshot until the user explicitly saves the form.
let officeAutosaveTimer=null,officeDirty=false,officeSaveChain=Promise.resolve(),officeSaveGeneration=0;
const officeDirtyKinds=new Set(),officePendingSaves=new Set(),officeEditVersions=new Map();
function officeSaveHint(message,error=false){const f=$('#office-form');if(!f)return;let el=$('#office-save-status');if(!el){el=document.createElement('p');el.id='office-save-status';el.className='pro-save-status';el.setAttribute('role','status');f.prepend(el)}el.textContent=message;el.classList.toggle('error',error)}
function markOfficeDraftDirty(){if(!$('#office-form'))return;officeDirtyKinds.add(officeTab);officeEditVersions.set(officeTab,(officeEditVersions.get(officeTab)||0)+1);officeDirty=true;officeSaveHint('Есть несохранённые изменения');clearTimeout(officeAutosaveTimer);officeAutosaveTimer=setTimeout(enqueueOfficeDraft,1300)}
function enqueueOfficeDraft(force=false){
 if(!$('#office-form')||(!force&&!officeDirtyKinds.has(officeTab)))return officeSaveChain;
 officeCapture();const kind=officeTab,values=JSON.parse(JSON.stringify(officeDrafts[kind])),generation=officeSaveGeneration,editVersion=officeEditVersions.get(kind)||0,sessionCsrf=state.csrf,pending=Symbol();
 officeDirtyKinds.add(kind);officeDirty=true;officePendingSaves.add(pending);officeSaveHint('Сохраняем черновик…');
 const operation=officeSaveChain.catch(()=>false).then(async()=>{
  if(generation!==officeSaveGeneration||!state.csrf||state.csrf!==sessionCsrf)return false;
  try{await api('office/draft','PUT',{kind,values});if(generation!==officeSaveGeneration||state.csrf!==sessionCsrf)return false;
   if((officeEditVersions.get(kind)||0)===editVersion)officeDirtyKinds.delete(kind);officeDirty=officeDirtyKinds.size>0;
   if(current==='office'&&kind===officeTab&&!officeDirtyKinds.has(kind))officeSaveHint('Черновик сохранён · '+new Date().toLocaleTimeString('ru-RU',{hour:'2-digit',minute:'2-digit'}));return true;
  }catch(e){if(generation===officeSaveGeneration){officeDirtyKinds.add(kind);officeDirty=true;if(current==='office'&&kind===officeTab)officeSaveHint('Не удалось сохранить черновик. '+e.message,true)}return false;}
 }).finally(()=>officePendingSaves.delete(pending));
 officeSaveChain=operation;return operation;
}
document.addEventListener('input',e=>{if(e.target.closest('#office-form'))markOfficeDraftDirty()});
document.addEventListener('change',e=>{if(e.target.closest('#office-form'))markOfficeDraftDirty()});
document.addEventListener('click',e=>{if(e.target.closest('[data-nav],[data-office-tab],[data-pro-office],[data-pro-edit],[data-open-office],[data-pro-search-nav],#pro-notifications')){clearTimeout(officeAutosaveTimer);enqueueOfficeDraft()}},true);
// Grid controls change values programmatically and do not emit input/change.
document.addEventListener('click',e=>{if(e.target.closest('[data-grid-add],[data-grid-remove],[data-calc-row],[data-remove-load],#new-load')&&$('#office-form'))markOfficeDraftDirty()});
document.addEventListener('keydown',e=>{if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='s'&&$('#office-form')){e.preventDefault();clearTimeout(officeAutosaveTimer);enqueueOfficeDraft(true)}});
window.addEventListener('beforeunload',e=>{if(officeDirty||officePendingSaves.size){e.preventDefault();e.returnValue=''}});
const legacyAutosaveBeforeLogin=showLogin;showLogin=function(){clearTimeout(officeAutosaveTimer);officeSaveGeneration++;officeDirtyKinds.clear();officeEditVersions.clear();officePendingSaves.clear();officeDirty=false;legacyAutosaveBeforeLogin()};
const legacyBeforeAutosaveSubmit=officeSubmit;
officeSubmit=async function(form,action){
 if(form.id!=='office-form')return legacyBeforeAutosaveSubmit(form,action);
 if(officeBusy)return false;clearTimeout(officeAutosaveTimer);
 const kind=officeTab,generation=officeSaveGeneration,wasInert=form.inert;form.inert=true;
 try{return await legacyBeforeAutosaveSubmit(form,async()=>{
  // Serialize the final draft with autosaves/manual saves before create() removes it.
  if(!await enqueueOfficeDraft(true))throw Error('Черновик не сохранён. Повторите сохранение перед формированием документа.');
  if(!form.isConnected||officeTab!==kind||generation!==officeSaveGeneration)throw Error('Редактор изменился. Откройте черновик и повторите действие.');
  try{await action();officeDirtyKinds.delete(kind);officeDirty=officeDirtyKinds.size>0;}
  catch(e){officeDirtyKinds.add(kind);officeDirty=true;throw e;}
 });}finally{form.inert=wasInert;}
};
