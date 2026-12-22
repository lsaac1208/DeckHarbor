(async()=>{
 const doc=()=>document.getElementById('nfd-layout-preview').contentDocument;
 const wait=(ms=300)=>new Promise(r=>setTimeout(r,ms));
 const results={};
 await __nfdPreviewSetLocale('zh-CN');
 __nfdPreviewShow('discover',1280,800);await wait(700);
 const searchInput=doc().querySelector('input[type="text"],input[type="search"],input');
 if(searchInput){
  searchInput.focus();
  results.searchFocused=doc().activeElement===searchInput;
 }
 doc().querySelector('.nfd-button')?.focus();
 results.focusVisible=doc().activeElement===doc().querySelector('.nfd-button');

 __nfdPreviewShow('install-ok',1280,800);await wait(700);window.__nfdPreviewCalls=[];window.__nfdPreviewDownloadError='';
 const dlBtn=[...doc().querySelectorAll('.nfd-button,button')].find(b=>/^(安装|Install|下载|Download)/.test(b.textContent.trim()));
 const modal=doc().querySelector('[role="dialog"]');
 const stops=Array.from(modal.querySelectorAll('button:not([disabled]),[role="button"]:not([aria-disabled="true"]),[tabindex]:not([tabindex="-1"]),a[href],input:not([disabled]),select:not([disabled])')).filter(el=>el.offsetParent!==null);
 function cycle(from,to,shiftKey) {
  if(stops.length<2) return false;
  from.focus();
  if(doc().activeElement!==from)return false;
  const event=new (doc().defaultView.KeyboardEvent)('keydown',{key:'Tab',shiftKey,bubbles:true,cancelable:true});
  from.dispatchEvent(event);
  return event.defaultPrevented && doc().activeElement===to;
 }
 results.tabForward=cycle(stops.at(-1),stops[0],false);
 results.tabBackward=cycle(stops[0],stops.at(-1),true);
 dlBtn?.click();
 await wait(30);
 const currentPrimary=[...doc().querySelectorAll('.nfd-button,button')].find(b=>/正在提交|安装|Install|下载/.test(b.textContent.trim()));
 results.disabledDuringDownload=!!currentPrimary?.disabled||!!currentPrimary?.classList?.contains('Disabled')||currentPrimary?.getAttribute('aria-disabled')==='true'||/正在提交/.test(currentPrimary?.textContent||'');
 await wait(550);
 results.downloadStarted=window.__nfdPreviewCalls.some(c=>c[0]==='started');

 __nfdPreviewShow('install-err',1280,800);await wait(700);window.__nfdPreviewCalls=[];window.__nfdPreviewDownloadError='天翼云盘接口超时';
 const dlErrBtn=[...doc().querySelectorAll('.nfd-button,button')].find(b=>/^(安装|Install|下载|Download)/.test(b.textContent.trim()));
 dlErrBtn?.click();await wait(550);
 const errAlert=doc().querySelector('.nf-install-panel [role="alert"],.nfd-message.is-error');
 results.downloadErrorShown=!!(errAlert&&errAlert.textContent.trim().length>0)||doc().body.innerText.includes('超时');
 __nfdPreviewSetReducedMotion(true);
 const closeBtn=[...doc().querySelectorAll('.nfd-button,button')].find(b=>/^(关闭|Close|后台继续|×)/.test(b.textContent.trim()));
 closeBtn?.click();await wait(450);
 __nfdPreviewSetReducedMotion(false);
 results.modalCancelled=window.__nfdPreviewCalls.some(c=>c[0]==='close');

 __nfdPreviewShow('external-flathub',1280,800);await wait(500);window.__nfdPreviewCalls=[];
 doc().querySelector('.nfd-external-dialog .nfd-button')?.click();await wait(200);
 const plBtn=[...doc().querySelectorAll('.nfd-external-dialog button,.nfd-external-dialog .nfd-button')].find(b=>/稍后再玩|Play Later/.test(b.textContent));
 plBtn?.click();await wait(200);
 results.playLaterTriggered=window.__nfdPreviewCalls.some(c=>c[0]==='playLater');


 __nfdPreviewFailSettings=true;__nfdPreviewShow('settings',1280,800);await wait(700);
 const alertText=doc().querySelector('[role="alert"],.nfd-message.is-error')?.textContent||'';
 __nfdPreviewFailSettings=false;
 results.settingsAlertRecovered=alertText.includes('读取失败');

 __nfdPreviewShow('toolbox',1280,800);await wait(500);
 const backupTab=[...doc().querySelectorAll('.nfd-tab-bar .nfd-button')].find(b=>/备份|云端|Backup|时光机/.test(b.textContent));
 backupTab?.click();await wait(300);
 results.toolboxAccessible=doc().querySelectorAll('.nfd-tab-bar .nfd-button').length>=4;
 return results;
})()
