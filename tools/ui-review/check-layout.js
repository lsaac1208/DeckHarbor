(async()=>{
const doc=()=>document.getElementById('nfd-layout-preview').contentDocument;
const wait=(ms=500)=>new Promise(r=>setTimeout(r,ms));
const issues=[],checked=[];
const minTouch=24;

function measure(label){
 const d=doc();
 if(d.querySelector('[data-preview-error]')){
  issues.push({type:'render-error',label,detail:d.body.innerText});
  return;
 }
 if(!d.getElementById('preview-root')?.childElementCount){
  issues.push({type:'empty-preview',label});
  return;
 }
 const r=d.documentElement;
 const scrollOverflow=r.scrollWidth>r.clientWidth+2;
 if(scrollOverflow)issues.push({type:'overflow',label,scroll:r.scrollWidth,client:r.clientWidth});
 const root=d.querySelector('.nfd-ui,.nfd-qam')||d.body;
 const visible=[...root.querySelectorAll('.nfd-button,.nfd-tab-bar button,button')].filter(el=>el.offsetWidth>0&&el.offsetHeight>0);
 const rects=visible.map(el=>({el,r:el.getBoundingClientRect(),t:el.textContent.trim().slice(0,24)}));
 const overlaps=[];
 for(let i=0;i<rects.length;i++){
  const a=rects[i];
  if((a.r.width<minTouch||a.r.height<minTouch)&&!a.el.classList.contains('nfd-badge')){
   issues.push({type:'small-touch-target',label,control:a.t||a.el.className,w:Math.round(a.r.width),h:Math.round(a.r.height)});
  }
  if(a.el.scrollWidth>a.el.clientWidth+6&&!a.el.classList.contains('nfd-path')&&!a.el.classList.contains('nfd-mono')){
   issues.push({type:'clipped-control',label,control:a.t,scrollW:a.el.scrollWidth,clientW:a.el.clientWidth});
  }
  for(let j=i+1;j<rects.length;j++){
   const b=rects[j];
   if(a.r.left<b.r.right-2&&a.r.right>b.r.left+2&&a.r.top<b.r.bottom-2&&a.r.bottom>b.r.top+2){
    overlaps.push([a.t,b.t]);
   }
  }
 }
 if(overlaps.length)issues.push({type:'overlap',label,overlaps:overlaps.slice(0,5)});
 const reducedRule=[...d.styleSheets].some(s=>{try{return [...s.cssRules].some(r=>String(r.cssText).includes('prefers-reduced-motion'))}catch{return false}});
 checked.push({label,buttons:rects.length,overflow:scrollOverflow,overlaps:overlaps.length,reducedRule});
}
 const viewports=[[1280,800],[1280,720],[800,600]];
 const pages=['library','install-long','install-err','settings','emulator','discover','toolbox','login','sources','switch','external-steam','external-flathub','external-homebrew'];
 for(const lang of ['zh-CN','en']){
  await __nfdPreviewSetLocale(lang);
  for(const [width,height] of viewports){
   for(const page of pages){
    __nfdPreviewShow(page,width,height);
    await wait(550);
    if(page==='install-err'){
     window.__nfdPreviewDownloadError='Fixture timeout';
     [...doc().querySelectorAll('button')].find(b=>/^(安装|Install)$/.test(b.textContent.trim()))?.click();
     await wait(400);
     if(!doc().body.innerText.includes('Fixture timeout'))issues.push({type:'missing-error',label:lang+width});
     window.__nfdPreviewDownloadError='';
    }
    if(page.startsWith('install-')&&!doc().querySelector('[role="dialog"] .nf-install-panel,.nf-install-panel'))issues.push({type:'missing-install',label:page});
    measure(`${lang}:${page} ${width}x${height}`);
    if(page==='settings'){
     for(const button of [...doc().querySelectorAll('.nfd-settings-nav .nfd-button')]){
      button.click();await wait(250);
      measure(`${lang}:settings/${button.textContent.trim()} ${width}x${height}`);
     }
    }
    if(page==='discover'||page==='toolbox'){
     for(const button of [...doc().querySelectorAll('.nfd-tab-bar .nfd-button')]){
      button.click();await wait(350);
      measure(`${lang}:${page}/${button.textContent.trim()} ${width}x${height}`);
     }
    }
   }
  }
  for(const [qamW,qamH] of [[300,800],[360,800]]){
   __nfdPreviewShow('home',qamW,qamH);
   await wait(450);
   measure(`${lang}:home/qam ${qamW}x${qamH}`);
   for(const button of [...doc().querySelectorAll('.nfd-tab-bar .nfd-button')]){
    button.click();await wait(250);
    measure(`${lang}:home/qam/${button.textContent.trim()} ${qamW}x${qamH}`);
   }
  }
 }
 __nfdPreviewSetReducedMotion(true);
 const focusMod=__nfdPreviewLoad('library/focus');
 const rmActive=focusMod.prefersReducedMotion();
 __nfdPreviewShow('library',1280,800);await wait(350);
 const rmBtn=doc().querySelector('.nfd-button');
 const rmTransition=rmBtn?getComputedStyle(rmBtn).transitionDuration:'none';
 __nfdPreviewSetReducedMotion(false);
 await __nfdPreviewSetLocale('zh-CN');
 if(!rmActive)issues.push({type:'reduced-motion',label:'prefersReducedMotion',detail:'did not return true when override enabled'});
 return {summary:{checks:checked.length,issueCount:issues.length,reducedMotionActive:rmActive,reducedTransition:rmTransition},issues,checks:checked};
})()
