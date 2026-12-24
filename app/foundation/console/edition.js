/* Only presentation preferences. Never reads auth, session, or visit data. */
(() => {
  const script = document.currentScript;
  const url = new URL(location.href);
  const edition = url.searchParams.get('edition');
  const get=(k,f)=>{try{return localStorage.getItem('mishka.ui.'+k)||f}catch{return f}};
  const set=(k,v)=>{try{localStorage.setItem('mishka.ui.'+k,v)}catch{}};
  if (edition === 'classic' || edition === 'new') {
    set('edition',edition);
  } else if (get('edition','new') === 'classic') {
    url.searchParams.set('edition','classic');
    location.replace(url.href);
  }
  if(script?.dataset.switch==='true') {
    window.clinicEdition = choice => {
      if(!['classic','new'].includes(choice))return;
      set('edition',choice);
      const next=new URL(location.href);
      next.searchParams.set('edition',choice);
      location.assign(next.href);
    };
  }
  const root=document.documentElement, classic=script?.dataset.classic==='true';
  // This script runs in the head; do not paint the light desk while React loads.
  function syncTheme(){
    const saved=get('theme',classic?'light':'auto');
    root.dataset.clinicTheme=saved==='dark'||(saved==='auto'&&matchMedia('(prefers-color-scheme: dark)').matches)?'dark':'light';
  }
  syncTheme();
  if(!classic)return;
  root.dataset.classicEdition='';
  window.addEventListener('storage',e=>{if(e.key===null||e.key==='mishka.ui.theme')syncTheme()});
  document.addEventListener('DOMContentLoaded',()=>{
    const bar=document.querySelector('.toolbar-actions');
    if(!bar)return;
    const prefs=document.createElement('details');
    prefs.className='classic-preferences';
    const language=get('language','ru');
    const words=(ru,en,zh)=>language==='en'?en:language==='zh'?zh:ru;
    const summary=document.createElement('summary');summary.textContent=words('Интерфейс','Interface','界面');prefs.append(summary);
    const theme=document.createElement('button');theme.type='button';theme.textContent='☼ / ☾';
    theme.setAttribute('aria-label',words('Сменить тему','Switch theme','切换主题'));
    theme.onclick=()=>{const v=root.dataset.clinicTheme==='dark'?'light':'dark';root.dataset.clinicTheme=v;set('theme',v)};prefs.append(theme);
    if(script.dataset.locale==='true')for(const [lang,name] of [['ru','Русский'],['en','English'],['zh','中文']]){
      const button=document.createElement('button');button.type='button';button.textContent=name;button.lang=lang;
      button.setAttribute('aria-pressed',String(language===lang));
      button.onclick=()=>{set('language',lang);location.reload()};prefs.append(button);
    }
    bar.append(prefs);
  },{once:true});
})();
