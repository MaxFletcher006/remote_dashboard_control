'use strict';
// Energy dashboard. Reads data.json (made by simulation/build_dashboard_data.py) and recalculates in the browser.
// Its only contact with the PC control system is two GET requests: /api/pcs and /api/rooms.
const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const fmt = (n, d = 0) => n.toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });

const KINDS = [
  { key: 'pc', name: 'Компьютер', color: 'var(--pc)' },
  { key: 'light', name: 'Гэрэл', color: 'var(--light)' },
  { key: 'proj', name: 'Проектор, дэлгэц', color: 'var(--proj)' },
];
const PERIODS = [
  { key: 1, name: 'Өдөр', label: 'Өдрийн' },
  { key: 30, name: 'Сар', label: 'Сарын' },
  { key: 365, name: 'Жил', label: 'Жилийн' },
];
const PARAMS = [
  { key: 'hours', name: 'Ажиллах цаг (өдөрт)', max: 24 },
  { key: 'pc_w', name: 'Компьютер (Вт)', max: 5000 },
  { key: 'light_w', name: 'Гэрэл (Вт)', max: 5000 },
  { key: 'projector_w', name: 'Проектор (Вт)', max: 5000 },
  { key: 'tariff', name: 'Тариф (₮/кВт·ц)', max: 100000 },
  { key: 'co2', name: 'CO₂ (кг/кВт·ц)', max: 10 },
];
const PRESETS = [
  ...[10, 15, 25, 50].map(p => ({ name: `Бүгд −${p}%`, cut: { pc: p, light: p, proj: p } })),
  ...[25, 50].map(p => ({ name: `Гэрэл −${p}%`, cut: { pc: 0, light: p, proj: 0 } })),
];

const GROWTH = [
  { key: 'tariff', name: 'Тарифын жилийн өсөлт', min: 0, max: 30 },
  { key: 'use', name: 'Хэрэглээний жилийн өөрчлөлт', min: -10, max: 20 },
];

const PAGES = {
  overview: { title: 'Хэрэглээний тойм', icon: '#i-grid' },
  analysis: { title: 'Хэрэглээний шинжилгээ', icon: '#i-chart' },
  savings: { title: 'Хэмнэлт ба ирээдүйн зардал', icon: '#i-save' },
};

let data, live = null;
const state = { building: 'all', period: 365, view: 'chart', cut: { pc: 25, light: 25, proj: 25 }, p: {}, years: 5, growth: { tariff: 0, use: 0 } };

// ---------- calculation ----------
function roomKw(r) {
  const p = state.p;
  return {
    pc: r.pcs * (r.pc_w ?? p.pc_w) / 1000,
    light: r.lights * p.light_w / 1000,
    proj: r.projectors * (r.projector_w ?? p.projector_w) / 1000,
  };
}
const sum = o => o.pc + o.light + o.proj;
const scale = (o, f) => ({ pc: o.pc * f, light: o.light * f, proj: o.proj * f });
const afterCut = o => ({ pc: o.pc * (1 - state.cut.pc / 100), light: o.light * (1 - state.cut.light / 100), proj: o.proj * (1 - state.cut.proj / 100) });
const roomName = r => (/^\d/.test(r.room) ? `${r.building}-${r.room}` : r.room);

// ---------- units ----------
const energy = k => (k >= 1e6 ? `${fmt(k / 1e6, 2)} ГВт·ц` : k >= 1e4 ? `${fmt(k / 1e3, 1)} МВт·ц` : `${fmt(k, k < 100 ? 1 : 0)} кВт·ц`);
const mass = k => (k >= 1000 ? `${fmt(k / 1000, 1)} т` : `${fmt(k, k < 100 ? 1 : 0)} кг`);
const money = m => (m >= 1e6 ? `${fmt(m / 1e6, 1)} сая ₮` : `${fmt(m)} ₮`);

// ---------- pages ----------
function showPage(moved) {
  const name = location.hash.slice(2), key = Object.hasOwn(PAGES, name) ? name : 'overview', page = PAGES[key];
  document.querySelectorAll('.view').forEach(v => { v.hidden = v.dataset.page !== key; });
  document.querySelectorAll('#nav a').forEach(a => {
    if (a.getAttribute('href') === '#/' + key) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  });
  $('pageTitle').textContent = page.title;
  $('pageIcon').setAttribute('href', page.icon);
  document.title = `${page.title} · Эрчим хүчний хяналт`;
  if (moved === true) { scrollTo(0, 0); $('pageTitle').focus({ preventScroll: true }); }
}
addEventListener('hashchange', () => showPage(true));
showPage();

$('theme').onclick = () => {
  const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem('energy_theme', next); } catch { /* storage blocked: the choice lasts until reload */ }
};

// ---------- controls ----------
function segment(el, options, get, set) {
  el.innerHTML = options.map((o, i) => `<button type="button" data-i="${i}">${esc(o.name)}</button>`).join('');
  el.onclick = e => { const b = e.target.closest('button'); if (b) { set(options[b.dataset.i].key); render(); } };
  el.sync = () => [...el.children].forEach((b, i) => b.setAttribute('aria-pressed', options[i].key === get()));
}

function setup() {
  segment($('building'), [{ key: 'all', name: 'Бүх өрөө' }, { key: '8', name: '8-р байр' }, { key: '7', name: '7-р байр' }],
    () => state.building, v => { state.building = v; });
  segment($('period'), PERIODS, () => state.period, v => { state.period = v; });
  segment($('roomView'), [{ key: 'chart', name: 'График' }, { key: 'table', name: 'Хүснэгт' }], () => state.view, v => { state.view = v; });

  segment($('horizon'), [1, 3, 5, 10].map(y => ({ key: y, name: `${y} жил` })), () => state.years, v => { state.years = v; });
  $('growth').innerHTML = GROWTH.map(g => `<label class="slider"><span>${g.name}<output id="go-${g.key}"></output></span>
    <input type="range" id="g-${g.key}" min="${g.min}" max="${g.max}" step="1" aria-label="${g.name}, хувь"></label>`).join('');
  GROWTH.forEach(g => { $('g-' + g.key).oninput = e => { state.growth[g.key] = +e.target.value; render(); }; });

  $('presets').innerHTML = PRESETS.map((p, i) => `<button type="button" class="btn" data-i="${i}">${p.name}</button>`).join('');
  $('presets').onclick = e => { const b = e.target.closest('button'); if (b) { state.cut = { ...PRESETS[b.dataset.i].cut }; render(); } };

  $('sliders').innerHTML = KINDS.map(k => `<label class="slider"><span>${k.name}<output id="o-${k.key}"></output></span>
    <input type="range" id="c-${k.key}" min="0" max="100" step="5" aria-label="${k.name}: ажиллах цагийн бууралт, хувь"></label>`).join('');
  KINDS.forEach(k => { $('c-' + k.key).oninput = e => { state.cut[k.key] = +e.target.value; render(); }; });

  $('params').innerHTML = PARAMS.map(p => `<label>${p.name}<input type="number" id="p-${p.key}" min="0" max="${p.max}" step="any"></label>`).join('');
  PARAMS.forEach(p => {
    $('p-' + p.key).oninput = e => {
      const v = e.target.valueAsNumber;
      if (Number.isFinite(v) && v >= 0 && v <= p.max) { state.p[p.key] = v; render(); }
    };
    $('p-' + p.key).onblur = render;      // an invalid entry goes back to the value in use
  });
  $('reset').onclick = () => { state.p = { ...data.defaults }; render(); };

  const legend = KINDS.map(k => `<span><i style="background:${k.color}"></i>${k.name}</span>`).join('');
  $('legend').innerHTML = $('legend2').innerHTML = legend;
  setupTip();
}

// ---------- drawing ----------
const tipFor = (title, o) => `<b>${esc(title)}</b>` + KINDS.map(k => `<div><i style="background:${k.color}"></i>${k.name}: ${energy(o[k.key])}</div>`).join('')
  + `<div>Нийт: ${energy(sum(o))}</div>`;

function barRow(name, o, max, tip) {
  const total = sum(o);
  const parts = KINDS.filter(k => o[k.key] > 0).map(k => `<i style="flex:${o[k.key] / total} 1 0;background:${k.color}"></i>`).join('');
  // 6rem is kept free for the value at the end of the longest bar
  return `<div class="row" tabindex="0" data-tip="${esc(tip)}"><span class="name">${esc(name)}</span>
    <div class="track"><div class="stack" style="width:calc((100% - 6rem) * ${max ? total / max : 0})">${parts}</div><span class="val">${energy(total)}</span></div></div>`;
}

// ---------- future cost ----------
// The first year uses today's tariff and consumption; growth compounds from the second year.
function forecast(baseKwh, afterKwh) {
  const g = state.growth, first = new Date().getFullYear() + 1;
  return Array.from({ length: state.years }, (_, i) => {
    const tariff = state.p.tariff * (1 + g.tariff / 100) ** i, use = (1 + g.use / 100) ** i;
    return { year: first + i, tariff, kwh: baseKwh * use, base: baseKwh * use * tariff, after: afterKwh * use * tariff };
  });
}

function niceStep(max) {
  const raw = max / 4, mag = 10 ** Math.floor(Math.log10(raw));
  return [1, 2, 2.5, 5, 10].find(m => m * mag >= raw) * mag;
}

function renderFuture(baseKwh, afterKwh) {
  const rows = forecast(baseKwh, afterKwh), total = k => rows.reduce((a, r) => a + r[k], 0);
  $('horizon').sync();
  GROWTH.forEach(g => { const v = state.growth[g.key]; $('g-' + g.key).value = v; $('go-' + g.key).textContent = `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v)}%`; });
  $('fBase').textContent = money(total('base'));
  $('fAfter').textContent = money(total('after'));
  $('fSaved').textContent = money(total('base') - total('after'));

  const max = Math.max(...rows.map(r => r.base));
  if (max > 0) {
    const step = niceStep(max), top = Math.ceil(max / step - 1e-9) * step;
    const ticks = Array.from({ length: Math.round(top / step) + 1 }, (_, i) => i * step);
    $('futureChart').innerHTML = `<div class="plot">${ticks.map(t => `<div class="grid" style="bottom:${t / top * 100}%"><span>${t ? money(t) : '0'}</span></div>`).join('')}
      <div class="cols">${rows.map(r => `<div tabindex="0" data-tip="${esc(`<b>${r.year} он</b><div><i style="background:var(--base)"></i>Одоогийн хэвээр: ${money(r.base)}</div><div><i style="background:var(--save)"></i>Хэмнэлттэй: ${money(r.after)}</div><div>Хэмнэлт: ${money(r.base - r.after)}</div>`)}">
        <i style="height:${r.base / top * 100}%;background:var(--base)"></i><i style="height:${r.after / top * 100}%;background:var(--save)"></i><span>${r.year}</span></div>`).join('')}</div></div>`;
  } else $('futureChart').innerHTML = '';

  $('futureTable').innerHTML = `<table><thead><tr><th>Он</th><th>Тариф (₮/кВт·ц)</th><th>Хэрэглээ (кВт·ц)</th><th>Одоогийн хэвээр (₮)</th><th>Хэмнэлттэй (₮)</th><th>Хэмнэлт (₮)</th></tr></thead>
    <tbody>${rows.map(r => `<tr><td>${r.year}</td><td>${fmt(r.tariff, 1)}</td><td>${fmt(r.kwh)}</td><td>${fmt(r.base)}</td><td>${fmt(r.after)}</td><td>${fmt(r.base - r.after)}</td></tr>`).join('')}</tbody>
    <tfoot><tr><td>Нийт</td><td></td><td>${fmt(total('kwh'))}</td><td>${fmt(total('base'))}</td><td>${fmt(total('after'))}</td><td>${fmt(total('base') - total('after'))}</td></tr></tfoot></table>`;
}

function render() {
  const { p, period } = state;
  const per = PERIODS.find(x => x.key === period).label;
  const rows = data.rooms.filter(r => state.building === 'all' || r.building === state.building)
    .map(r => { const kw = roomKw(r); return { r, kw, kwh: scale(kw, p.hours * period) }; });
  const add = key => rows.reduce((a, x) => ({ pc: a.pc + x[key].pc, light: a.light + x[key].light, proj: a.proj + x[key].proj }), { pc: 0, light: 0, proj: 0 });
  const kw = add('kw'), base = add('kwh'), after = afterCut(base);
  const total = sum(base), saved = total - sum(after);

  ['building', 'period', 'roomView'].forEach(id => $(id).sync());

  $('heroLabel').textContent = `${per} хэрэглээ (тооцоолсон)`;
  $('kKwh').textContent = energy(total);
  $('kKwhSub').textContent = `${rows.length} өрөө`;
  $('kCo2').textContent = mass(total * p.co2);
  $('kCo2Sub').textContent = `${fmt(p.co2, 3)} кг/кВт·ц`;
  $('kCost').textContent = money(total * p.tariff);
  $('kCostSub').textContent = `${fmt(p.tariff)} ₮/кВт·ц`;
  $('kKw').textContent = `${fmt(sum(kw), 1)} кВт`;
  $('kKwSub').textContent = sum(kw) ? `Компьютер ${fmt(kw.pc / sum(kw) * 100)}%` : '';

  KINDS.forEach(k => { $('c-' + k.key).value = state.cut[k.key]; $('o-' + k.key).textContent = state.cut[k.key] ? `−${state.cut[k.key]}%` : "0%"; });
  [...$('presets').children].forEach((b, i) => b.setAttribute('aria-pressed', KINDS.every(k => PRESETS[i].cut[k.key] === state.cut[k.key])));
  PARAMS.forEach(x => { const el = $('p-' + x.key); if (el !== document.activeElement) el.value = +p[x.key].toFixed(4); });
  $('savedLabel').textContent = `${per} хэмнэлт${total ? ` (${fmt(saved / total * 100, 1)}%)` : ''}`;
  $('sKwh').textContent = energy(saved);
  $('sCo2').textContent = mass(saved * p.co2);
  $('sCost').textContent = money(saved * p.tariff);
  $('compare').innerHTML = barRow('Одоо', base, total, tipFor('Одоо', base)) + barRow('Хэмнэлттэй', after, total, tipFor('Хэмнэлттэй', after));

  const yearly = scale(kw, p.hours * 365);
  renderFuture(sum(yearly), sum(afterCut(yearly)));

  rows.sort((a, b) => sum(b.kwh) - sum(a.kwh));
  const top = rows.slice(0, 5).reduce((a, x) => a + sum(x.kwh), 0);
  $('roomNote').textContent = rows.length > 5 && total ? `Эхний 5 өрөө: ${fmt(top / total * 100)}%` : '';
  $('legend2').hidden = state.view === 'table';
  if (state.view === 'chart') {
    const max = rows.length ? sum(rows[0].kwh) : 0;
    $('rooms').innerHTML = rows.map(x => barRow(roomName(x.r), x.kwh, max,
      tipFor(roomName(x.r), x.kwh) + `<div>${x.r.pcs} компьютер, ${x.r.lights} гэрэл, ${x.r.projectors} проектор</div>`)).join('');
  } else {
    const cells = (o, all) => KINDS.map(k => `<td>${fmt(o[k.key])}</td>`).join('') + `<td>${fmt(all)}</td><td>${fmt(all * p.co2)}</td><td>${fmt(all * p.tariff)}</td>`;
    $('rooms').innerHTML = `<div class="scroll"><table><thead><tr><th>Өрөө</th><th>Компьютер (кВт·ц)</th><th>Гэрэл (кВт·ц)</th><th>Проектор (кВт·ц)</th><th>Нийт (кВт·ц)</th><th>CO₂ (кг)</th><th>Зардал (₮)</th></tr></thead>
      <tbody>${rows.map(x => `<tr><td>${esc(roomName(x.r))}</td>${cells(x.kwh, sum(x.kwh))}</tr>`).join('')}</tbody>
      <tfoot><tr><td>Нийт</td>${cells(base, total)}</tr></tfoot></table></div>`;
  }
  renderLive();
}

function renderHeat() {
  const days = ['Ня', 'Да', 'Мя', 'Лх', 'Пү', 'Ба', 'Бя'];
  const color = ([on, n]) => `var(--h${on === 0 ? 0 : on === n ? 3 : 2})`;
  $('heatkey').innerHTML = [['var(--h0)', 'Унтраалттай'], ['var(--h2)', 'Зарим үед асаалттай'], ['var(--h3)', 'Асаалттай']]
    .map(([c, t]) => `<span><i style="background:${c}"></i>${t}</span>`).join('') + '<span><i class="none"></i>Хэмжилтгүй</span>';
  $('heats').innerHTML = data.lights.map(l => `<div><h3>${l.room} тоот: хоногт дунджаар ${fmt(l.on_hours / l.span_hours * 24, 1)} цаг</h3>
    <div class="heat">${l.days.map(d => {
      const [y, m, day] = d.date.split('-').map(Number);
      const label = `${m}/${day} ${days[new Date(y, m - 1, day).getDay()]}`;
      return `<span>${label}</span>` + d.hours.map((c, h) => (c
        ? `<i style="background:${color(c)}" data-tip="${esc(`<b>${label}, ${h}:00–${h + 1}:00</b><div>Асаалттай: ${c[1]} хэмжилтийн ${c[0]}</div>`)}"></i>`
        : '<i class="none"></i>')).join('');
    }).join('')}<span></span>${Array.from({ length: 24 }, (_, h) => `<span>${h % 6 ? '' : h}</span>`).join('')}</div></div>`).join('');
}

// ---------- tooltip ----------
function setupTip() {
  const tip = $('tip');
  const show = (el, x, y) => {
    tip.innerHTML = el.dataset.tip; tip.hidden = false;
    tip.style.left = Math.max(8, Math.min(x + 14, innerWidth - tip.offsetWidth - 8)) + 'px';
    tip.style.top = (y + 16 + tip.offsetHeight > innerHeight ? Math.max(8, y - tip.offsetHeight - 10) : y + 16) + 'px';
  };
  document.addEventListener('pointermove', e => { const el = e.target.closest?.('[data-tip]'); if (el) show(el, e.clientX, e.clientY); else tip.hidden = true; });
  document.addEventListener('focusin', e => { const el = e.target.closest('[data-tip]'); if (el && el.matches(':focus-visible')) { const b = el.getBoundingClientRect(); show(el, b.left + 120, b.top + 8); } });
  document.addEventListener('focusout', () => { tip.hidden = true; });
  document.addEventListener('scroll', () => { tip.hidden = true; }, true);
}

// ---------- live PCs (read only) ----------
async function loadLive() {
  const token = localStorage.getItem('labdash_token');      // the control page's sign-in; never changed here
  if (!token) live = { error: 'signin' };
  else {
    try {
      const get = async path => {
        const res = await fetch(path, { headers: { Authorization: 'Bearer ' + token } });
        if (!res.ok) throw new Error(res.status === 401 ? 'signin' : 'failed');
        return res.json();
      };
      const [pcs, rooms] = await Promise.all([get('/api/pcs'), get('/api/rooms')]);
      live = { pcs, rooms, at: new Date() };
    } catch (e) { live = { error: e.message === 'signin' ? 'signin' : 'failed' }; }
  }
  renderLive();
}

function renderLive() {
  if (!live) return;
  $('livePanel').hidden = live.error === 'signin';      // PC status is for signed-in admins only
  $('liveTime').textContent = live.at ? `Шинэчилсэн: ${live.at.toLocaleTimeString('en-GB')}` : '';
  if (live.error) {
    $('live').innerHTML = '<p>Төлөвийг уншиж чадсангүй. 15 секундийн дараа дахин оролдоно.</p>';
    return;
  }
  const on = live.pcs.filter(x => x.online).length;
  const empty = live.rooms.filter(x => x.state === 'VACANT_CANDIDATE').length;
  $('live').innerHTML = `<div class="live">
    <div><span class="label">Асаалттай компьютер</span><strong>${on} / ${live.pcs.length}</strong></div>
    <div><span class="label">Тооцоолсон чадал (${fmt(state.p.pc_w)} Вт тус бүр)</span><strong>${fmt(on * state.p.pc_w / 1000, 2)} кВт</strong></div>
    <div><span class="label">Хүнгүй байж болзошгүй өрөө</span><strong>${empty} / ${live.rooms.length}</strong></div></div>`;
}

fetch('data.json').then(r => { if (!r.ok) throw new Error(r.status); return r.json(); }).then(d => {
  data = d;
  state.p = { ...d.defaults };
  setup(); render(); renderHeat(); loadLive();
  setInterval(() => { if (!document.hidden) loadLive(); }, 15000);
}).catch(e => {
  console.error(e);
  $('loadError').hidden = false;
  $('loadError').textContent = 'Симуляцийн өгөгдлийг ачаалж чадсангүй. simulation/build_dashboard_data.py ажиллуулаад хуудсаа дахин ачаална уу.';
});
