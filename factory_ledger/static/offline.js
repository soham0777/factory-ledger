// Salesman order capture that survives a weak network.
// Orders get a client_uuid on the phone; if sending fails they wait in localStorage
// and are re-sent when the network returns. The server ignores a uuid it has already
// seen, so a retry can never create a duplicate order.
(function () {
  const KEY = 'pendingOrders';
  const net = document.getElementById('net');
  const msgEl = document.getElementById('msg');

  const msg = (t) => { if (msgEl) msgEl.textContent = t; };
  const queue = () => { try { return JSON.parse(localStorage.getItem(KEY) || '[]'); } catch (e) { return []; } };
  const save = (q) => { try { localStorage.setItem(KEY, JSON.stringify(q)); } catch (e) { /* storage blocked */ } };
  const uuid = () => (crypto.randomUUID ? crypto.randomUUID()
    : 'o-' + Date.now().toString(36) + Math.random().toString(36).slice(2));

  function show() {
    if (!net) return;
    const n = queue().length;
    net.textContent = (navigator.onLine ? 'Online' : 'Offline') + (n ? ` · ${n} order(s) saved on this phone, waiting to send` : '');
    net.className = 'net ' + (navigator.onLine ? (n ? 'warn' : 'ok') : 'bad');
  }

  async function send(order) {
    const r = await fetch('/api/orders', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(order),
    });
    if (r.redirected) throw new Error('logged out');
    const body = await r.json();
    if (r.status >= 500) throw new Error('server');
    return { status: r.status, ...body };
  }

  async function flush() {
    const q = queue();
    if (!q.length || !navigator.onLine) { show(); return; }
    const keep = [];
    for (const o of q) {
      try {
        const res = await send(o);
        if (res.ok) msg(`Saved order sent: ${res.number} (${o.customer_name})`);
        else msg(`Order for ${o.customer_name} was refused: ${res.error}`);
      } catch (e) { keep.push(o); }
    }
    save(keep);
    show();
  }

  const form = document.getElementById('orderForm');
  if (form) {
    const inputs = form.querySelectorAll('input[data-item]');
    const totalEl = document.getElementById('total');
    const total = () => {
      let t = 0;
      inputs.forEach(i => { t += (parseInt(i.value, 10) || 0) * parseInt(i.dataset.rate, 10); });
      totalEl.textContent = (t / 100).toFixed(2);
    };
    form.querySelectorAll('button[data-step]').forEach(b => b.addEventListener('click', () => {
      const inp = b.parentElement.querySelector('input');
      inp.value = Math.max(0, (parseInt(inp.value, 10) || 0) + parseInt(b.dataset.step, 10));
      total();
    }));
    inputs.forEach(i => i.addEventListener('input', total));

    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const sel = form.customer_id;
      const lines = [...inputs].map(i => ({ item_id: +i.dataset.item, qty: parseInt(i.value, 10) || 0 }))
        .filter(l => l.qty > 0);
      if (!sel.value) { msg('Choose a customer'); return; }
      if (!lines.length) { msg('Add at least one product'); return; }
      const order = {
        client_uuid: uuid(), customer_id: +sel.value, customer_name: sel.selectedOptions[0].text,
        lines, captured_at: new Date().toISOString(),
      };
      const reset = () => { inputs.forEach(i => { i.value = 0; }); sel.value = ''; total(); };
      if (navigator.onLine) {
        try {
          const res = await send({ ...order, captured_at: null });
          if (res.ok) { msg(`Order ${res.number} sent to the factory`); reset(); return; }
          msg(res.error); return;
        } catch (err) { /* fall through to offline save */ }
      }
      const q = queue(); q.push(order); save(q);
      msg('No network: order saved on this phone and will be sent automatically.');
      reset(); show();
    });
  }

  window.addEventListener('online', flush);
  window.addEventListener('offline', show);
  if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => {});
  flush();
})();
