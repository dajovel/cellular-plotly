// CELLDBG pane chrome + keyboard transport. Client-only; Dash callbacks own the data.
(function () {
  const PANES = ['pane-map', 'pane-insp', 'pane-sig', 'pane-raw'];
  const HIDE = {'pane-map': 'hide-map', 'pane-insp': 'hide-insp', 'pane-sig': 'hide-sig', 'pane-raw': 'hide-raw'};
  const relayout = () => requestAnimationFrame(() => window.dispatchEvent(new Event('resize')));
  const $ = (id) => document.getElementById(id);

  function togglePane(id, show) {
    const ws = $('workspace');
    if (!ws) return;
    const hidden = ws.classList.toggle(HIDE[id], show === undefined ? undefined : !show);
    document.querySelectorAll(`.pane-toggle[data-pane="${id}"]`).forEach((b) => b.classList.toggle('on', !hidden));
    relayout();
  }

  function maximize(id) {
    const pane = $(id);
    if (!pane) return;
    const on = !pane.classList.contains('max');
    document.querySelectorAll('.pane.max').forEach((p) => p.classList.remove('max'));
    if (on) { togglePane(id, true); pane.classList.add('max'); }
    relayout();
  }

  document.addEventListener('click', (event) => {
    const toggle = event.target.closest('.pane-toggle');
    if (toggle) return togglePane(toggle.dataset.pane);
    const tool = event.target.closest('.pane-tools button');
    if (!tool) return;
    const id = tool.closest('.pane').id;
    if (tool.dataset.act === 'max') maximize(id);
    else { $(id).classList.remove('max'); togglePane(id, false); }
  });

  // Drag splitters → CSS variables on the workspace.
  document.addEventListener('pointerdown', (event) => {
    const bar = event.target.closest('.splitter');
    if (!bar) return;
    event.preventDefault();
    const ws = $('workspace');
    const box = ws.getBoundingClientRect();
    const bottom = ws.querySelector('.bottom').getBoundingClientRect();
    bar.classList.add('drag');
    const move = (e) => {
      if (bar.dataset.split === 'insp') ws.style.setProperty('--insp-w', Math.max(260, Math.min(box.right - e.clientX, box.width - 300)) + 'px');
      if (bar.dataset.split === 'top') ws.style.setProperty('--top-h', Math.max(15, Math.min(90, (e.clientY - box.top) / box.height * 100)) + '%');
      if (bar.dataset.split === 'raw') ws.style.setProperty('--raw-w', Math.max(10, Math.min(85, (bottom.right - e.clientX) / bottom.width * 100)) + '%');
    };
    const up = () => { bar.classList.remove('drag'); removeEventListener('pointermove', move); removeEventListener('pointerup', up); relayout(); };
    addEventListener('pointermove', move);
    addEventListener('pointerup', up);
  });

  // Keyboard: ignored while typing in inputs.
  const KEYS = {ArrowLeft: 'prev', ArrowRight: 'next', 'Shift+ArrowLeft': 'back10', 'Shift+ArrowRight': 'fwd10',
                ' ': 'play', Home: 'first', End: 'last', '[': 'prev-ho', ']': 'next-ho'};
  document.addEventListener('keydown', (event) => {
    const tag = (event.target.tagName || '').toLowerCase();
    if (['input', 'textarea', 'select'].includes(tag) || event.target.isContentEditable || event.metaKey || event.ctrlKey || event.altKey) return;
    const combo = (event.shiftKey && event.key.startsWith('Arrow') ? 'Shift+' : '') + event.key;
    if (KEYS[combo]) { event.preventDefault(); $(KEYS[combo])?.click(); return; }
    if (/^[1-4]$/.test(event.key)) return togglePane(PANES[+event.key - 1]);
    if (event.key === 'm' || event.key === 'M') return maximize('pane-map');
    if (event.key === 'Escape') { document.querySelectorAll('.pane.max').forEach((p) => p.classList.remove('max')); relayout(); }
  });
})();
