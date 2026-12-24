/* One static dot tile and a masked copy; no idle animation or data collection. */
(()=>{const root=document.documentElement, fine=matchMedia('(hover:hover) and (pointer:fine)'),reduce=matchMedia('(prefers-reduced-motion: reduce)');let raf=0,x=0,y=0;
function clear(){cancelAnimationFrame(raf);raf=0;root.removeAttribute('data-paper-lit')}
function render(){raf=0;if(!fine.matches||reduce.matches||document.hidden)return clear();root.style.setProperty('--paper-x',x+'px');root.style.setProperty('--paper-y',y+'px');root.dataset.paperLit=''}
document.addEventListener('pointermove',e=>{if(e.pointerType==='touch'||!fine.matches||reduce.matches)return;x=e.clientX;y=e.clientY;if(!raf)raf=requestAnimationFrame(render)},{passive:true});document.addEventListener('pointerout',e=>{if(!e.relatedTarget)clear()},{passive:true});document.addEventListener('visibilitychange',clear);window.addEventListener('blur',clear);fine.addEventListener('change',clear);reduce.addEventListener('change',clear)})();

/* Search is the intersection of this text and the selected local category.
 * Nothing is persisted or sent; a journal query belongs to one visit only. */
(() => {
  const norm = s => s.toLocaleLowerCase('ru').replace(/ё/g, 'е').trim();
  function bind(inputId, listId, rowSelector, outId, groups) {
    const input = document.getElementById(inputId), list = document.getElementById(listId),
      status = document.getElementById(outId);
    if (!input || !list || !status) return;
    let pending = false, previous = '', visit = list._clinicVisit;
    function apply() {
      pending = false;
      if (!groups && visit !== list._clinicVisit) {
        if (visit != null) input.value = '';
        visit = list._clinicVisit;
      }
      const q = norm(input.value);
      if (!q && !previous) return;
      previous = q;
      let n = 0;
      for (const row of list.querySelectorAll(rowSelector)) {
        const match = !q || norm(row.textContent).includes(q);
        row.toggleAttribute('data-find-hidden', !match);
        if (match && !row.hidden && !row.closest('[data-category-hidden]')) n++;
      }
      if (groups) for (const group of list.querySelectorAll('fieldset')) {
        group.toggleAttribute('data-find-hidden', Boolean(q) && !group.querySelector(rowSelector + ':not([data-find-hidden])'));
      }
      const msg = q ? (n ? 'Найдено: ' + n : 'Ничего не найдено') : '';
      if (status.textContent !== msg) status.textContent = msg;
    }
    function clear() { input.value = ''; apply(); }
    const schedule = () => { if (!pending) { pending = true; queueMicrotask(apply); } };
    input.addEventListener('input', apply);
    input.addEventListener('keydown', e => { if (e.key === 'Escape') { e.preventDefault(); clear(); } });
    if (groups) list.addEventListener('clinic-reveal-invalid', () => {
      if (list.querySelector('[data-find-hidden] [aria-invalid="true"]')) clear();
    });
    else list.addEventListener('clinic-reveal-record', e => {
      if (e.target.closest('[data-find-hidden]')) clear();
    });
    new MutationObserver(schedule).observe(list, {childList:true, subtree:true, characterData:true,
      attributes:true, attributeFilter:['hidden','data-category-hidden']});
    apply();
  }
  bind('journal-find','operator-journal-feed',':scope > li','journal-find-status',false);
  bind('settings-find','operator-settings-fields','.operator-setting','settings-find-status',true);
})();
