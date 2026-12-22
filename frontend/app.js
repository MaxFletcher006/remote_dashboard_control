const { createApp, ref, reactive, computed, onMounted, onBeforeUnmount } = Vue;

const actionLabel = { lock: 'Түгжих', sleep: 'Унтуулах', shutdown: 'Унтраах' };
const filterLabel = { all: 'Бүгд', online: 'Асаалттай', offline: 'Унтраалттай' };
const statusLabel = {
  ok: 'Биелсэн', failed: 'Амжилтгүй', offline: 'Унтраалттай', timeout: 'Хариу ирээгүй',
  disconnected: 'Илгээсэн', error: 'Алдаа', unknown: 'Олдсонгүй',
};
// The server answers in English; anything not listed here is shown as it came.
const serverTexts = {
  'Not authenticated': 'Нэвтрээгүй байна',
  'Too many failed attempts. Try again in a few minutes.': 'Хэт олон удаа буруу оролдлоо. Хэдэн минутын дараа дахин оролдоно уу.',
  'Wrong username or password': 'Нэвтрэх нэр эсвэл нууц үг буруу байна',
  'PC not found': 'Компьютер олдсонгүй',
  'Room not found': 'Өрөө олдсонгүй',
  'A room with this ID already exists': 'Ийм ID-тай өрөө бүртгэлтэй байна',
  'PC is offline': 'Компьютер холбогдоогүй байна',
  'PC disconnected before acknowledging (it may be shutting down)': 'Хариу өгөхөөс өмнө салсан (унтарч байж магадгүй)',
  'Command failed': 'Команд биелсэнгүй',
};
const serverText = t => serverTexts[t] || t.replace(/^No acknowledgement within (.+)s$/, '$1 секундэд хариу ирсэнгүй');

createApp({
  setup() {
    // ---------- state ----------
    const token = ref(localStorage.getItem('labdash_token') || '');
    const form = reactive({ username: '', password: '' });
    const loginError = ref('');
    const loggingIn = ref(false);

    const pcs = ref({});            // id -> pc
    const logs = ref([]);
    const rooms = ref([]);
    const roomAdd = ref(null);
    const wsState = ref('connecting');
    const search = ref('');
    const filter = ref('all');
    const selected = ref([]);
    const busy = reactive({});      // pc id -> action in flight
    const toasts = ref([]);
    const confirmState = ref(null);
    const addState = ref(null);
    const now = ref(Date.now());

    // ---------- helpers ----------
    function toast(text, kind = 'info') {
      const id = Math.random().toString(36).slice(2);
      toasts.value.push({ id, text, kind });
      setTimeout(() => { toasts.value = toasts.value.filter(t => t.id !== id); }, 5000);
    }

    async function api(path, opts = {}) {
      const res = await fetch(path, {
        ...opts,
        headers: {
          'Content-Type': 'application/json',
          ...(token.value ? { Authorization: 'Bearer ' + token.value } : {}),
          ...(opts.headers || {}),
        },
      });
      if (res.status === 401 && token.value) { logout(); throw new Error('Нэвтрэлтийн хугацаа дууссан. Дахин нэвтэрнэ үү.'); }
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof data.detail === 'string' ? serverText(data.detail) : `Хүсэлт амжилтгүй (${res.status})`);
      return data;
    }

    function timeAgo(ts) {
      if (!ts) return '—';
      const s = Math.max(0, Math.floor((now.value - ts * 1000) / 1000));
      if (s < 60) return 'дөнгөж сая';
      if (s < 3600) return Math.floor(s / 60) + ' мин өмнө';
      if (s < 86400) return Math.floor(s / 3600) + ' цагийн өмнө';
      return Math.floor(s / 86400) + ' өдрийн өмнө';
    }
    const fmtTime = ts => new Date(ts * 1000).toLocaleString('en-CA', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' });
    const statusClass = s => (s === 'ok' ? 'good' : s === 'disconnected' ? 'info' : 'bad');

    function toggleTheme() {        // same saved choice as the energy pages
      const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
      document.documentElement.dataset.theme = next;
      try { localStorage.setItem('energy_theme', next); } catch { /* storage blocked: the choice lasts until reload */ }
    }

    // ---------- auth ----------
    async function login() {
      loginError.value = ''; loggingIn.value = true;
      try {
        const data = await api('/api/login', { method: 'POST', body: JSON.stringify(form) });
        token.value = data.token;
        localStorage.setItem('labdash_token', data.token);
        form.password = '';
        connectWs();
      } catch (e) { loginError.value = e.message; }
      finally { loggingIn.value = false; }
    }

    function logout() {
      disconnectWs();
      token.value = '';
      localStorage.removeItem('labdash_token');
      pcs.value = {}; logs.value = []; rooms.value = []; selected.value = [];
    }

    // ---------- live connection ----------
    let ws = null, retry = 0, retryTimer = null, closedByUs = false;

    function connectWs() {
      if (!token.value) return;
      closedByUs = false;
      wsState.value = 'connecting';
      const proto = location.protocol === 'https:' ? 'wss' : 'ws';
      ws = new WebSocket(`${proto}://${location.host}/ws/admin`);
      ws.onopen = () => ws.send(JSON.stringify({ type: 'auth', token: token.value }));
      ws.onmessage = e => {
        const m = JSON.parse(e.data);
        if (m.type === 'snapshot') {
          pcs.value = Object.fromEntries(m.pcs.map(p => [p.id, p]));
          logs.value = m.logs;
          rooms.value = m.rooms || [];
          wsState.value = 'live'; retry = 0;
        } else if (m.type === 'pc_update') {
          pcs.value = { ...pcs.value, [m.pc.id]: m.pc };
        } else if (m.type === 'pc_removed') {
          const { [m.id]: _, ...rest } = pcs.value;
          pcs.value = rest;
          selected.value = selected.value.filter(i => i !== m.id);
        } else if (m.type === 'rooms') {
          rooms.value = m.rooms;
        } else if (m.type === 'log') {
          if (!logs.value.some(l => l.id === m.entry.id)) logs.value = [m.entry, ...logs.value].slice(0, 100);
        }
      };
      ws.onclose = e => {
        wsState.value = 'reconnecting';
        if (e.code === 4401) { logout(); return; }
        if (!closedByUs) retryTimer = setTimeout(connectWs, Math.min(1000 * 2 ** retry++, 15000));
      };
    }

    function disconnectWs() {
      closedByUs = true;
      clearTimeout(retryTimer);
      if (ws) { ws.close(); ws = null; }
    }

    // ---------- list ----------
    const list = computed(() =>
      Object.values(pcs.value).sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true })));

    const filtered = computed(() => {
      const q = search.value.trim().toLowerCase();
      return list.value.filter(p =>
        (filter.value === 'all' || (filter.value === 'online') === p.online) &&
        (!q || [p.name, p.hostname, p.ip].some(v => (v || '').toLowerCase().includes(q))));
    });

    const stats = computed(() => {
      const online = list.value.filter(p => p.online).length;
      return { online, offline: list.value.length - online, total: list.value.length };
    });

    const selectedOnline = computed(() => selected.value.filter(id => pcs.value[id]?.online));
    const allVisibleSelected = computed(() =>
      filtered.value.length > 0 && filtered.value.every(p => selected.value.includes(p.id)));

    function toggleAll(checked) {
      const ids = filtered.value.map(p => p.id);
      selected.value = checked
        ? [...new Set([...selected.value, ...ids])]
        : selected.value.filter(id => !ids.includes(id));
    }

    // ---------- commands ----------
    const dialogCopy = {
      sleep:    { question: 'компьютерыг унтуулах уу?', note: 'Хадгалаагүй ажил санах ойд үлдэнэ. Хүн сэрээх хүртэл компьютер холбогдохгүй.' },
      shutdown: { question: 'компьютерыг унтраах уу?', note: 'Хадгалаагүй ажил устана. Хүн асаах хүртэл компьютер унтраалттай байна.' },
    };

    function ask(action, ids) {
      if (!ids.length) return;
      const names = ids.map(id => pcs.value[id]?.name).filter(Boolean);
      if (action === 'lock') return send(action, ids);   // low impact: no confirmation
      const c = dialogCopy[action];
      confirmState.value = {
        title: `${names.length === 1 ? names[0] : names.length} ${c.question}`,
        message: c.note,
        names,
        danger: action === 'shutdown',
        confirmLabel: names.length === 1 ? actionLabel[action] : `${actionLabel[action]} (${names.length})`,
        run: () => { confirmState.value = null; send(action, ids); },
      };
    }

    async function send(action, ids) {
      ids.forEach(id => { busy[id] = action; });
      try {
        const data = await api('/api/commands', { method: 'POST', body: JSON.stringify({ pc_ids: ids, action }) });
        const r = data.results;
        if (r.length === 1) {
          const x = r[0];
          const label = actionLabel[action];
          if (x.status === 'ok') toast(`${x.name}: «${label}» команд биелсэн`, 'good');
          else if (x.status === 'disconnected') toast(`${x.name}: «${label}» команд илгээсэн. Компьютер салсан.`, 'info');
          else toast(`${x.name || x.pc_id}: ${x.detail ? serverText(x.detail) : statusLabel[x.status]}`, 'bad');
        } else {
          const okCount = r.filter(x => ['ok', 'disconnected'].includes(x.status)).length;
          const failed = r.filter(x => !['ok', 'disconnected'].includes(x.status));
          toast(`${actionLabel[action]}: ${r.length}-с ${okCount} нь илгээгдсэн` + (failed.length ? `. Амжилтгүй: ${failed.map(x => x.name).join(', ')}` : ''),
                failed.length ? 'bad' : 'good');
        }
      } catch (e) { toast(e.message, 'bad'); }
      finally { ids.forEach(id => { delete busy[id]; }); }
    }

    // ---------- add / remove ----------
    const openAdd = () => { addState.value = { name: '', creating: false, error: '', result: null }; };
    const closeAdd = () => { addState.value = null; };

    async function createPc() {
      const s = addState.value;
      s.creating = true; s.error = '';
      try { s.result = await api('/api/pcs', { method: 'POST', body: JSON.stringify({ name: s.name }) }); }
      catch (e) { s.error = e.message; }
      finally { s.creating = false; }
    }

    function askRemove(pc) {
      confirmState.value = {
        title: `${pc.name} компьютерыг хасах уу?`,
        message: 'Компьютер салж, токен нь хүчингүй болно. Дараа шинэ токеноор дахин нэмж болно.',
        names: [], danger: true, confirmLabel: 'Хасах',
        run: async () => {
          confirmState.value = null;
          try { await api('/api/pcs/' + pc.id, { method: 'DELETE' }); toast(`${pc.name} хасагдлаа`, 'good'); }
          catch (e) { toast(e.message, 'bad'); }
        },
      };
    }

    async function copyText(text) {
      try { await navigator.clipboard.writeText(text); toast('Хуулсан', 'good'); }
      catch { toast('Хуулж чадсангүй. Текстийг сонгоод гараар хуулна уу.', 'bad'); }
    }

    // ---------- rooms (doorway occupancy, shadow mode) ----------
    const roomLabels = { OCCUPIED: 'Хүнтэй', VACANCY_PENDING: 'Хүнгүй эсэхийг шалгаж байна', VACANT_CANDIDATE: 'Хүнгүй байж болзошгүй', UNKNOWN: 'Тодорхойгүй' };
    const roomClasses = { OCCUPIED: 'room-occ', VACANCY_PENDING: 'room-pend', VACANT_CANDIDATE: 'room-vac', UNKNOWN: 'room-unk' };
    const reasonText = {
      sensor_offline: 'Мэдрэгч холбогдоогүй',
      waiting_for_data: 'Мэдрэгч холбогдсон, эхний өгөгдлийг хүлээж байна',
      heartbeat_timeout: 'Мэдрэгчээс 10 секундээс удаан өгөгдөл ирээгүй',
      device_offline: 'Мэдрэгч салсан',
      initial_count_unverified: 'Эхний хүний тоог Pi дээр баталгаажуулаагүй',
      camera_or_inference_stale: 'Камер эсвэл илрүүлэгч зогссон',
      camera_or_inference_gap: 'Камер эсвэл илрүүлэгч түр зогссон',
      track_lost_during_crossing: 'Хаалгаар өнгөрөх үед хүнийг алдсан',
      track_first_seen_mid_crossing: 'Хүн хаалганы дунд анх илэрсэн',
      untracked_person_in_crossing_band: 'Хаалганд байсан хүнийг мөрдөж чадаагүй',
      crossing_band_not_observed: 'Хаалгаар өнгөрснийг бүрэн ажиглаагүй',
      count_underflow: 'Хүний тоо тэгээс бага болох байсан',
      inside_person_but_zero_count: 'Тоо тэг байхад өрөөнд хүн илэрсэн',
      invalid_track_position: 'Камерын байрлал буруу',
      process_stopped: 'Тоолуурын програм зогссон',
    };
    const fmtDur = s => (s >= 60 ? Math.round(s / 60) + ' мин' : Math.round(s) + ' с');
    const roomLabel = r => roomLabels[r.state] || r.state;
    const roomClass = r => roomClasses[r.state] || 'room-unk';
    function roomDetail(r) {
      if (r.state === 'UNKNOWN') return reasonText[r.reason] || (r.reason || 'Өгөгдөл алга').replaceAll('_', ' ');
      if (r.state === 'OCCUPIED') return `Тоолуур ассанаас хойш ${r.entries} орж, ${r.exits} гарсан`;
      if (r.state === 'VACANCY_PENDING') return `${fmtDur(r.server_zero_seconds || 0)} хүнгүй (шаардлагатай: ${fmtDur(r.vacancy_delay)})`;
      return `${fmtDur(r.vacancy_delay)}-с удаан хүнгүй. Ямар ч үйлдэл хийгээгүй`;
    }
    const slug = t => t.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 64);
    const openAddRoom = () => { roomAdd.value = { name: '', room_id: '', touched: false, creating: false, error: '', result: null }; };
    const closeAddRoom = () => { roomAdd.value = null; };
    function onRoomName() { const s = roomAdd.value; if (!s.touched) s.room_id = slug(s.name); }

    async function createRoom() {
      const s = roomAdd.value;
      s.creating = true; s.error = '';
      try { s.result = await api('/api/rooms', { method: 'POST', body: JSON.stringify({ room_id: s.room_id, name: s.name }) }); }
      catch (e) { s.error = e.message; }
      finally { s.creating = false; }
    }

    function askRemoveRoom(r) {
      confirmState.value = {
        title: `${r.name} өрөөний мэдрэгчийг хасах уу?`,
        message: 'Мэдрэгч салж, токен нь хүчингүй болно. Дараа шинэ токеноор дахин нэмж болно.',
        names: [], danger: true, confirmLabel: 'Хасах',
        run: async () => {
          confirmState.value = null;
          try { await api('/api/rooms/' + encodeURIComponent(r.room_id), { method: 'DELETE' }); toast(`${r.name} хасагдлаа`, 'good'); }
          catch (e) { toast(e.message, 'bad'); }
        },
      };
    }

    // ---------- lifecycle ----------
    let tick;
    onMounted(() => { tick = setInterval(() => { now.value = Date.now(); }, 15000); connectWs(); });
    onBeforeUnmount(() => { clearInterval(tick); disconnectWs(); });

    return {
      token, form, loginError, loggingIn, login, logout,
      wsState, search, filter, filtered, stats, selected, selectedOnline, allVisibleSelected, toggleAll,
      busy, ask, logs, toasts, confirmState, addState, openAdd, closeAdd, createPc, askRemove, copy: copyText,
      timeAgo, fmtTime, statusClass, actionLabel, statusLabel, filterLabel, serverText, toggleTheme,
      rooms, roomAdd, openAddRoom, closeAddRoom, onRoomName, createRoom, askRemoveRoom, roomLabel, roomClass, roomDetail,
    };
  },
}).mount('#app');
