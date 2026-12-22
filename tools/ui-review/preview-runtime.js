// Isolated native Steam UI preview. All plugin/backend actions use fixtures.
window.__nfdPreviewRoot?.unmount?.(); document.getElementById('nfd-layout-preview')?.remove();
try { window.DeckyPluginLoader?.routerHook?.removeGlobalComponent?.('__nfdPreviewHost'); } catch {}
// Let the old Steam portal unmount before registering its replacement.
await new Promise(resolve=>setTimeout(resolve,350));
const iframe=document.createElement('iframe'); iframe.id='nfd-layout-preview';iframe.style.cssText='position:absolute;left:0;top:0;width:1280px;height:800px;border:0;z-index:99999';
document.body.append(iframe);const doc=iframe.contentDocument;
doc.open();doc.write('<!doctype html><html><head></head><body style="margin:0"><div id="preview-root"></div></body></html>');doc.close();
for(const sheet of document.styleSheets){if(sheet.href){const link=doc.createElement('link');link.rel='stylesheet';link.href=sheet.href;doc.head.append(link);}}
const reset=doc.createElement('style');reset.textContent='html,body,#preview-root{margin:0;width:100%;height:100%;background:#101923;font-family:Arial,"Noto Sans CJK SC",sans-serif}';doc.head.append(reset);
const ok=data=>Promise.resolve({status:'success',data});
const games=docsPreview?communityGames.filter(g=>g.source_id==='flathub').slice(0,8).map((g,i)=>({...g,game_id:'demo-'+i,platform:'pc',steam_appid:2147483666+i,favorite:i===0,running:false,available:true,last_played:i<3?1796600000-i*86400:0,playtime_seconds:1200*(i+1),managed_files:false,installed_at:'2026-12-08'})):Array.from({length:8},(_,i)=>({game_id:'g'+i,title:['超级马里奥 奥德赛','最终幻想 X 高清重制版 — 中文版','星之卡比 探索发现','塞尔达传说 旷野之息'][i%4],platform:['switch','ps2','gba','pc'][i%4],steam_appid:2147483666+i,favorite:i===0,running:i===2,available:i!==3,last_played:i?1770000000:0,playtime_seconds:4000*(i+1),managed_files:i%2===0,installed_at:'2026-12-08'}));
const settings={download_path:docsPreview?'/home/deck/FreedeckGames/Downloads':'/run/media/deck/SteamDeck/非常长的下载目录名称/Downloaded Games',install_path:'/home/deck/FreedeckGames',show_playtime_widget:true,show_freedeck_library_entry:true,emulator_crt_enabled:true,lsfg_enabled:false,cloud_save_auto_upload:false,cloud_save_sync_on_launch:true,cloud_save_auto_restore_on_install:true,ui_language:'zh-CN',library_tab_merge:true,sgdb_api_key:''};
const toolboxOverview={disk_total_bytes:1024*1024**3,disk_free_bytes:618*1024**3,deckharbor_cache_bytes:126*1024**2,deckharbor_downloads_bytes:0,deckharbor_snapshots_bytes:38*1024**2,deckharbor_logs_bytes:1.4*1024**2,steam_shadercache_bytes:1.6*1024**3,steam_compatdata_bytes:11.8*1024**3,orphaned_shadercache:[{appid:'228980',size_bytes:142*1024**2,path:'/home/deck/.local/share/Steam/steamapps/shadercache/228980'},{appid:'1070560',size_bytes:89*1024**2,path:'/home/deck/.local/share/Steam/steamapps/shadercache/1070560'}],orphaned_compatdata:[{appid:'1426210',size_bytes:512*1024**2,has_saves:true,path:'/home/deck/.local/share/Steam/steamapps/compatdata/1426210'},{appid:'990080',size_bytes:268*1024**2,has_saves:false,path:'/home/deck/.local/share/Steam/steamapps/compatdata/990080'}],protons:[{name:'GE-Proton11-17-x86_64',path:'/home/deck/.local/share/Steam/compatibilitytools.d/GE-Proton11-17-x86_64',is_ge:true,size_bytes:1.15*1024**3},{name:'GE-Proton10-25',path:'/home/deck/.local/share/Steam/compatibilitytools.d/GE-Proton10-25',is_ge:true,size_bytes:1.08*1024**3},{name:'LegacyRuntime',path:'/home/deck/.local/share/Steam/compatibilitytools.d/LegacyRuntime',is_ge:false,size_bytes:412*1024**2}]};
const toolboxEmulators=[{platform:'switch',name:'Eden',source:'emudeck',executable:'/home/deck/Applications/Eden-Linux-x86_64.AppImage',rom_dirs:['/home/deck/Emulation/roms/switch'],already_configured:false},{platform:'ps2',name:'PCSX2',source:'flatpak',executable:'flatpak:net.pcsx2.PCSX2',rom_dirs:['/home/deck/Emulation/roms/ps2'],already_configured:false},{platform:'ps1',name:'DuckStation',source:'flatpak',executable:'flatpak:org.duckstation.DuckStation',rom_dirs:['/home/deck/Emulation/roms/psx'],already_configured:true},{platform:'gba',name:'RetroArch',source:'flatpak',executable:'flatpak:org.libretro.RetroArch',rom_dirs:['/home/deck/Emulation/roms/gba'],already_configured:false}];
const toolboxRoms=[{platform:'gba',title:'Celeste Classic (Homebrew)',path:'/home/deck/Emulation/roms/gba/Celeste-Classic.gba',size_bytes:2.4*1024**2,ext:'.gba',already_imported:false},{platform:'switch',title:'2048 Homebrew',path:'/home/deck/Emulation/roms/switch/2048-switch.nro',size_bytes:4.8*1024**2,ext:'.nro',already_imported:false},{platform:'ps1',title:'OpenLara Demo',path:'/home/deck/Emulation/roms/psx/OpenLara.chd',size_bytes:68*1024**2,ext:'.chd',already_imported:true},{platform:'nds',title:'SuperTux DS (Homebrew)',path:'/home/deck/Emulation/roms/nds/SuperTux-DS.nds',size_bytes:11.2*1024**2,ext:'.nds',already_imported:false}];
const toolboxSnapshots=[{game_id:'demo-0',title:'SuperTuxKart',platform:'pc',save_paths:['/home/deck/.local/share/Steam/steamapps/compatdata/2147483666/pfx/drive_c/users/steamuser/Documents/SuperTuxKart'],snapshots:[{snapshot_id:'a1b2c3d4e5f60718293a4b5c6d7e8f90',created_at:'2026-12-08T03:30:00Z',label:'主线通关前备份',size_bytes:18.4*1024**2,file_count:14},{snapshot_id:'09f8e7d6c5b4a39281706f5e4d3c2b1a',created_at:'2026-12-07T14:15:00Z',label:'auto-before-restore',size_bytes:17.9*1024**2,file_count:14}]},{game_id:'demo-1',title:'OpenTTD',platform:'pc',save_paths:['/home/deck/.local/share/Steam/steamapps/compatdata/2147483667/pfx/drive_c/users/steamuser/Documents/OpenTTD/save'],snapshots:[{snapshot_id:'11223344556677889900aabbccddeeff',created_at:'2026-12-08T01:10:00Z',label:'百年生存档快照',size_bytes:19.6*1024**2,file_count:9}]}];
const toolboxUpdate={current_version:'1.0.0',latest_version:'1.0.0',has_update:false,release_name:'DeckHarbor v1.0.0 — 发布候选稳定性与体验打磨',release_notes:'- 存储与 GE-Proton 体检清理顾问（支持孤立缓存识别与存档预警）\n- EmuDeck / RetroDECK / Flatpak 零配置模拟器探测与批量 ROM 雷达\n- 零云盘依赖的本地存档时光机与天翼云盘冲突安全区\n- SHA-256 校验的 GitHub Releases 原子在线自更新\n- 中英双语国际化 + Steam 库标签融合自愈熔断器',release_url:'https://github.com/lsaac1208/DeckHarbor/releases/tag/v1.0.0',asset_url:'https://github.com/lsaac1208/DeckHarbor/releases/download/v1.0.0/DeckHarbor.v.1.0.0.zip',sha256_url:'https://github.com/lsaac1208/DeckHarbor/releases/download/v1.0.0/DeckHarbor.v.1.0.0.zip.sha256',asset_size:8579125};
const pendingConflicts=[{game_id:'g0',cloud_id:'cloud-g0',title:'超级马里奥 奥德赛 — 长标题测试',reason:'conflict',local_mtime:'2026-12-20T10:15:00Z',cloud_mtime:'2026-12-20T11:30:00Z',local_files:12,cloud_files:14,device_name:'SteamDeck-OLED'}];
const cloudBackups=[{backup_id:'bak-001',game_id:'g0',title:'超级马里奥 奥德赛',created_at:'2026-12-20T10:00:00Z',size_bytes:4.2*1024**2,reason:'pre-cloud-restore'}];
const buildInfoFixture={version:'1.0.0',backend_build_id:'100candidate',frontend_build_id:'100candidate',mixed_build:false,files_checked:60};
const emulators=['ps1','ps2','ps3','psp','switch','3ds','gba','nds','fc','md'].map(platform=>({platform,name:platform.toUpperCase(),adapter:{ps1:'DuckStation',ps2:'PCSX2',switch:'Eden'}[platform]||platform,icon:docsPreview?platform+'.webp':'',installed:true,executable:'/home/deck/FreedeckGames/Emulators/'+platform+'/nested-folder/Emulator-x86_64.AppImage',install_dir:'/home/deck/FreedeckGames/Emulators/'+platform,external:false,checks:[{label:'模拟器程序',path:'/home/deck/FreedeckGames/Emulators/'+platform+'/nested-folder/Emulator-x86_64.AppImage',ok:true},{label:'执行权限',path:'/home/deck/FreedeckGames/Emulators/'+platform+'/Emulator.AppImage',ok:true},{label:'配置文件',path:'/home/deck/FreedeckGames/Emulators/'+platform+'/settings.ini',ok:false}],guidance:'BIOS 放在 bios 目录；请在模拟器中选择正确区域的文件。',firmware_files:[],backup_count:2,latest_backup:'20261208-120000'}));
const catalog=docsPreview?communityGames.filter(g=>g.platform==='pc'):Array.from({length:24},(_,i)=>({game_id:'catalog'+i,item_id:'item'+i,title:'预览游戏 '+i+' — 很长的中文标题',title_zh:'预览游戏 '+i+' — 很长的中文标题',title_en:'Long preview title '+i,platform:'pc',size_text:'12.5 GB',cover_url:''}));
window.__nfdPreviewFailSettings=false;
window.__nfdPreviewCalls=[];
window.__nfdPreviewDownloadError="";
const sourceRows=[{id:'legacy',name:'原有目录',count:24,error:'部分目录暂时不可用',description:'本地目录',updated_at:0,refreshing:false},...['steam','flathub','homebrew'].map(id=>({id,name:({steam:'Steam · 官方免费游戏',flathub:'Flathub · Linux 游戏',homebrew:'4TU · Switch 自制游戏'})[id],count:communityGames.filter(g=>g.source_id===id).length,error:'',description:({steam:'Steam 官方商店获取；免费状态与 Deck 兼容性以商店为准。',flathub:'Linux 免费游戏，打开 Flathub 安装页面。',homebrew:'Switch 自制游戏，打开项目页面；NRO 模拟器兼容性未验证。'})[id],updated_at:0,refreshing:false}))];
const api=new Proxy({formatDownloadErrorMessage:s=>String(s||'未知错误'),getBuildInfo:()=>ok(buildInfoFixture),downloadPreflight:()=>ok({sufficient:true,same_volume:true,download_known:true,install_known:true,download_bytes:1024,install_bytes:2048,staging_bytes:2048,same_volume_peak_bytes:3072,download_volume:{ok:true,free_bytes:618*1024**3},install_volume:{ok:true,free_bytes:618*1024**3},warnings:[],removable_mounts:[]}),getCatalogSources:()=>ok({sources:sourceRows,total:56}),updateCatalog:()=>ok({queued:true,total:56}),playLaterAdd:payload=>{window.__nfdPreviewCalls.push(['playLater',payload]);return ok({added:true});},downloadStart:payload=>{window.__nfdPreviewCalls.push(['download',payload]);return new Promise(resolve=>setTimeout(()=>resolve(window.__nfdPreviewDownloadError?{status:'error',message:window.__nfdPreviewDownloadError}:{status:'success',data:{task_id:'fixture-task',status:'downloading'}}),100));},libraryDashboard:()=>ok({games,show_playtime:true}),emulatorInventory:()=>ok({emulators}),getSettings:()=>window.__nfdPreviewFailSettings?Promise.reject(new Error('测试：读取失败')):ok(settings),setSettings:p=>ok(Object.assign(settings,p)),listMediaMounts:()=>ok({mounts:[]}),readLog:()=>ok({log:'[INFO] UI preview — isolated data\n[INFO] All services ready'}),cloudSaveHistory:()=>ok({records:[]}),cloudSaveGetPending:()=>ok({items:pendingConflicts}),cloudSaveGetBackups:()=>ok({backups:cloudBackups}),cloudSavePreview:()=>ok({status:'ok',local_files:12,cloud_files:14,would_overwrite:10,safe_new:2}),cloudSaveResolveConflict:()=>ok({resolved:true}),cloudSaveBackupRestore:()=>ok({restored:true}),toolboxBackupsList:()=>ok({backups:cloudBackups}),toolboxRepairCovers:()=>ok({repaired:2}),getPlatformGames:({platform})=>{const rows=platform==='switch'?communityGames.filter(g=>g.platform==='switch'):catalog;return ok({games:rows,total:rows.length,has_more:false});},getShelfGames:()=>ok({games:catalog}),getCuratedShelf:({platform})=>ok({games:(docsPreview?communityGames.filter(g=>g.platform===platform):catalog).slice(0,8)}),listCatalog:(p={})=>{const rows=p.source&&p.source!=='all'?communityGames.filter(g=>g.server===p.source):catalog;return ok({items:rows,total:rows.length,genres:[],sources:['Steam 官方','Flathub','4TU Homebrew']});},playLaterList:()=>ok({items:catalog.slice(0,10)}),toolboxStorageOverview:()=>ok(toolboxOverview),toolboxStorageClean:()=>ok({freed_bytes:126*1024**2,cleaned:['cover_cache'],skipped:[]}),toolboxDiscoverEmulators:()=>ok({emulators:toolboxEmulators}),toolboxApplyDiscoveredEmulator:p=>ok({platform:p?.platform||'switch',configured:true}),toolboxScanRoms:()=>ok({roms:toolboxRoms,scanned_dirs:['/home/deck/Emulation/roms/gba','/home/deck/Emulation/roms/switch','/home/deck/Emulation/roms/psx','/home/deck/Emulation/roms/nds']}),toolboxSaveSnapshotList:()=>ok({games:toolboxSnapshots}),toolboxSaveSnapshotCreate:()=>ok(toolboxSnapshots[0].snapshots[0]),toolboxSaveSnapshotRestore:()=>ok({restored_files:14,backup_snapshot_id:'backup001'}),toolboxSaveSnapshotDelete:()=>ok({deleted:true}),toolboxCheckUpdate:()=>ok(toolboxUpdate),toolboxApplyUpdate:()=>ok({updated:true,version:'1.0.0',backup_path:'/tmp/backup',needs_reload:true})},{get:(obj,k)=>obj[k]||(()=>ok({}))});
const jsx=(type,props,...children)=>SP_REACT.createElement(type,props,...children);
const react={...SP_REACT,default:SP_REACT};
const fakeDecky={addEventListener:()=>()=>{},removeEventListener:()=>{},toaster:{toast:()=>{}},FileSelectionType:{FILE:0,FOLDER:1},openFilePicker:async()=>({}),callable:()=>async()=>({status:'success',data:{}})};
const cache={};
function load(key){if(cache[key])return cache[key].exports;const module={exports:{}};cache[key]=module;const localRequire=name=>{
 if(name==='react')return react;
 if(name==='@decky/ui')return {...DFL,showModal:element=>{window.__nfdPreviewModal=element.props;return {Close(){window.__nfdPreviewModal=null;}}},showContextMenu:(...args)=>{window.__nfdPreviewCalls.push(['menu']);},Navigation:{Navigate:path=>{window.__nfdPreviewNavigation=path;},NavigateBack:()=>{window.__nfdPreviewNavigation='back';},NavigateToExternalWeb:url=>{window.__nfdPreviewNavigation=url;},CloseSideMenus:()=>{}},Router:{CloseSideMenus:()=>{}}};
 if(name==='@decky/api')return fakeDecky;
 if(name.startsWith('react-icons/'))return new Proxy({},{get:()=>()=>jsx('span',null,'↻')});
 const parts=(key.split('/').slice(0,-1).join('/')+'/'+name).split('/');const normalized=[];for(const p of parts){if(p==='..')normalized.pop();else if(p&&p!=='.')normalized.push(p);}const target=normalized.join('/');
 if(target==='api')return api;
 if(target==='loginState')return {useLoginState:()=>({login:{logged_in:false},loading:false}),setLoginState:()=>{}};
 if(target==='downloadPoller')return {getDownloadPoller:()=>({resumeAll:async()=>{},addTask:()=>{},stopIfIdle:()=>{}})};
 if(target==='libraryTabs')return {useLibraryTabMergeHealth:()=>({enabled:true,tripped:false,reason:'',detail:''}),getLibraryTabMergeHealth:()=>({enabled:true,tripped:false,reason:'',detail:''})};
 return load(target);
};new Function('require','module','exports','React',sources[key])(localRequire,module,module.exports,SP_REACT);return module.exports;}
class Boundary extends SP_REACT.Component {constructor(p){super(p);this.state={error:''}}static getDerivedStateFromError(e){return {error:e.stack||String(e)}}render(){return this.state.error?jsx('pre',{'data-preview-error':true,style:{color:'red'}},this.state.error):this.props.children;}}
const previewHostEl=doc.getElementById('preview-root');
let QueryProvider=({children})=>children;
let queryClient=null;
if(typeof webpackChunksteamui!=='undefined'){
 if(!window.__nfdReviewRequire)webpackChunksteamui.push([[`nfd-review-${Date.now()}`],{},r=>window.__nfdReviewRequire=r]);
 const client=Object.entries(__nfdReviewRequire.m).filter(([id,f])=>/\.createRoot=/.test(String(f))).map(([id])=>__nfdReviewRequire(id)).find(m=>m.createRoot);
 QueryProvider=__nfdReviewRequire(3715).Ht;
 queryClient=new (__nfdReviewRequire(38215).E)({defaultOptions:{queries:{retry:false}}});
 window.__nfdPreviewRoot=client.createRoot(previewHostEl);
} else if(window.DeckyPluginLoader?.routerHook?.addGlobalComponent&&window.SP_REACTDOM?.createPortal){
 let setVNode=null;
 window.__nfdPreviewPending=null;
 const PreviewHost=()=>{
  const [node,setNode]=SP_REACT.useState(()=>window.__nfdPreviewPending);
  SP_REACT.useEffect(()=>{
   setVNode=setNode;
   if(window.__nfdPreviewPending!==node)setNode(window.__nfdPreviewPending);
   return ()=>{setVNode=null;};
  },[]);
  return node?SP_REACTDOM.createPortal(node,previewHostEl):null;
 };
 window.DeckyPluginLoader.routerHook.addGlobalComponent('__nfdPreviewHost',PreviewHost);
 window.__nfdPreviewRoot={
  render(vnode){window.__nfdPreviewPending=vnode;if(setVNode)setVNode(vnode);},
  unmount(){
   window.__nfdPreviewPending=null;
   try{if(setVNode)setVNode(null);}catch{}
   try{window.DeckyPluginLoader.routerHook.removeGlobalComponent('__nfdPreviewHost');}catch{}
  }
 };
} else {
 throw new Error('No React 18/19 mount mechanism available in current SteamUI context');
}
window.__nfdPreviewLoad=load;
window.__nfdPreviewSetLocale=async lang=>{
 settings.ui_language=lang;
 const i18n=load('i18n');
 const resolved=await i18n.refreshLocale(lang);
 window.dispatchEvent(new CustomEvent('newfreedeck-settings-changed',{detail:{ui_language:lang}}));
 return resolved;
};
window.__nfdPreviewSetReducedMotion=enabled=>{
 const existing=doc.getElementById('nfd-reduced-motion-override');
 if(enabled&&!existing){
  const s=doc.createElement('style');s.id='nfd-reduced-motion-override';
  s.textContent='*{transition:none!important;animation:none!important;scroll-behavior:auto!important}';
  doc.head.append(s);
 } else if(!enabled&&existing){existing.remove();}
 if(!window.__nfdOrigMatchMedia)window.__nfdOrigMatchMedia=window.matchMedia?.bind(window);
 window.matchMedia=q=>{
  if(String(q).includes('prefers-reduced-motion')){
   return {matches:!!enabled,media:q,addEventListener:()=>{},removeEventListener:()=>{},addListener:()=>{},removeListener:()=>{},onchange:null,dispatchEvent:()=>true};
  }
  return window.__nfdOrigMatchMedia?window.__nfdOrigMatchMedia(q):{matches:false,media:q,addEventListener:()=>{},removeEventListener:()=>{}};
 };
};
window.__nfdPreviewShow=(page='library',width=1280,height=800)=>{
 iframe.style.width=width+'px';iframe.style.height=height+'px';
 const ui=load('ui'); const component=page.startsWith('install-')?jsx(load('library/InstallOverlay').InstallOverlay,{game:{...catalog[0],game_id:'fixture-game',title_zh:page==='install-long'?'过山车之星 · 豪华版 动物园与水上乐园扩展包 '.repeat(5):'下载按钮测试',title_en:page==='install-long'?'Planet Coaster Deluxe Edition with expansion pack '.repeat(4):'Download test',title:page==='install-long'?'Planet Coaster 过山车之星 — Deluxe Edition with expansion pack '.repeat(4):'下载按钮测试',file_name:'fixture.zip',acquisition:'cloud',down_url:'https://example.invalid/share',size_bytes:1024},sourceRect:{left:20,top:20,width:180,height:260},onClose:()=>{window.__nfdPreviewCalls.push(['close']);},onStartDownload:(task)=>{window.__nfdPreviewCalls.push(['started',task]);}}):page.startsWith('external-')?jsx(load('library/ExternalGameDetails').ExternalGameDetails,{game:communityGames.find(g=>g.source_id===page.slice(9)),onClose:()=>{window.__nfdPreviewNavigation='close';}}):page==='toolbox'?jsx(load('ToolboxPage').default):page==='sources'?jsx(ui.PageShell,null,jsx('div',{className:'nfd-content'},jsx(load('CatalogSourcesPanel').default))):page==='switch'?jsx(load('LibraryPage').default,{initialPlatform:'switch'}):page==='settings'?jsx(load('SettingsPage').default):page==='emulator'?jsx(load('EmuManagerPage').default):page==='login'?jsx(load('QrLoginPage').default):page==='home'?jsx(load('HomePanel').default):page==='discover'?jsx(load('LibraryPage').default):jsx(ui.PageShell,null,jsx('div',{className:'nfd-content'},jsx(load('LibraryDashboard').default)));
 window.__nfdPreviewRoot.render(jsx(Boundary,{key:page+width+(window.__nfdPreviewFailSettings?1:0)},jsx(QueryProvider,{client:queryClient},component)));
};
__nfdPreviewShow();
await new Promise(r=>setTimeout(r,1500));
if(!doc.getElementById('preview-root')?.childElementCount)throw Error('Steam preview host did not mount');
return {text:doc.body.innerText.slice(0,1500),size:[iframe.clientWidth,iframe.clientHeight]};
