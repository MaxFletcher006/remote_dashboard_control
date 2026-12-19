const { createApp, ref, reactive, computed, onMounted, onBeforeUnmount } = Vue;

const actionLabel = { lock: 'Lock', sleep: 'Sleep', shutdown: 'Shut down' };
const statusLabel = {
  ok: 'Done', failed: 'Failed', offline: 'Offline', timeout: 'No reply',
  disconnected: 'Sent', error: 'Error', unknown: 'Not found',
};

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
      if (res.status === 401 && token.value) { logout(); throw new Error('Session expired. Sign in again.'); }
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `Request failed (${res.status})`);
      return data;
    }

    function timeAgo(ts) {
      if (!ts) return 'never';
      const s = Math.max(0, Math.floor((now.value - ts * 1000) / 1000));
      if (s < 60) return 'just now';
      if (s < 3600) return Math.floor(s / 60) + ' min ago';
      if (s < 86400) return Math.floor(s / 3600) + ' h ago';
      return Math.floor(s / 86400) + ' d ago';
    }
    const fmtTime = ts => new Date(ts * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' });
    const statusClass = s => (s === 'ok' ? 'good' : s === 'disconnected' ? 'info' : 'bad');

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
      lock:     { title: 'Lock',      verb: 'Lock',      note: 'The user will need to sign in again.' },
      sleep:    { title: 'Sleep',     verb: 'Sleep',     note: 'Unsaved work stays in memory, but the PC goes offline until someone wakes it.' },
      shutdown: { title: 'Shut down', verb: 'Shut down', note: 'Unsaved work will be lost and the PC stays off until someone turns it on.' },
    };

    function ask(action, ids) {
      if (!ids.length) return;
      const names = ids.map(id => pcs.value[id]?.name).filter(Boolean);
      if (action === 'lock') return send(action, ids);   // low impact: no confirmation
      const c = dialogCopy[action];
      confirmState.value = {
        title: `${c.title} ${names.length === 1 ? names[0] : names.length + ' computers'}?`,
        message: c.note,
        names,
        danger: action === 'shutdown',
        confirmLabel: names.length === 1 ? c.verb : `${c.verb} ${names.length}`,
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
          const label = actionLabel[action].toLowerCase();
          if (x.status === 'ok') toast(`${x.name}: ${label} command completed`, 'good');
          else if (x.status === 'disconnected') toast(`${x.name}: ${label} command sent. The PC went offline.`, 'info');
          else toast(`${x.name || x.pc_id}: ${x.detail || statusLabel[x.status]}`, 'bad');
        } else {
          const okCount = r.filter(x => ['ok', 'disconnected'].includes(x.status)).length;
          const failed = r.filter(x => !['ok', 'disconnected'].includes(x.status));
          toast(`${actionLabel[action]}: ${okCount} of ${r.length} sent` + (failed.length ? `. Failed: ${failed.map(x => x.name).join(', ')}` : ''),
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
        title: `Remove ${pc.name}?`,
        message: 'The PC is disconnected and its token stops working. You can add it again later with a new token.',
        names: [], danger: true, confirmLabel: 'Remove PC',
        run: async () => {
          confirmState.value = null;
          try { await api('/api/pcs/' + pc.id, { method: 'DELETE' }); toast(`${pc.name} removed`, 'good'); }
          catch (e) { toast(e.message, 'bad'); }
        },
      };
    }

    async function copyText(text) {
      try { await navigator.clipboard.writeText(text); toast('Copied', 'good'); }
      catch { toast('Copy failed. Select the text and copy it manually.', 'bad'); }
    }

    // ---------- rooms (doorway occupancy, shadow mode) ----------
    const roomLabels = { OCCUPIED: 'Occupied', VACANCY_PENDING: 'Checking if empty', VACANT_CANDIDATE: 'Likely empty', UNKNOWN: 'Unknown' };
    const roomClasses = { OCCUPIED: 'room-occ', VACANCY_PENDING: 'room-pend', VACANT_CANDIDATE: 'room-vac', UNKNOWN: 'room-unk' };
    const reasonText = {
      sensor_offline: 'The sensor is not connected',
      waiting_for_data: 'Sensor connected, waiting for its first reading',
      heartbeat_timeout: 'No data from the sensor for over 10 seconds',
      device_offline: 'The sensor disconnected',
      initial_count_unverified: 'Starting head-count was not confirmed on the Pi',
      camera_or_inference_stale: 'The camera or detector stopped producing frames',
      camera_or_inference_gap: 'The camera or detector paused',
      track_lost_during_crossing: 'A person was lost while crossing the door',
      track_first_seen_mid_crossing: 'A person was first seen in the middle of the door',
      untracked_person_in_crossing_band: 'A person at the door could not be tracked',
      crossing_band_not_observed: 'A crossing was not observed properly',
      count_underflow: 'The count would have gone below zero',
      inside_person_but_zero_count: 'A person was seen inside while the count was zero',
      invalid_track_position: 'Invalid camera position',
      process_stopped: 'The counter program stopped',
    };
    const fmtDur = s => (s >= 60 ? Math.round(s / 60) + ' min' : Math.round(s) + ' s');
    const roomLabel = r => roomLabels[r.state] || r.state;
    const roomClass = r => roomClasses[r.state] || 'room-unk';
    function roomDetail(r) {
      if (r.state === 'UNKNOWN') return reasonText[r.reason] || (r.reason || 'No data').replaceAll('_', ' ');
      if (r.state === 'OCCUPIED') return `${r.entries} in, ${r.exits} out since the counter started`;
      if (r.state === 'VACANCY_PENDING') return `Empty for ${fmtDur(r.server_zero_seconds || 0)} of ${fmtDur(r.vacancy_delay)} needed`;
      return `Empty for over ${fmtDur(r.vacancy_delay)}. No action taken (shadow mode)`;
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
        title: `Remove ${r.name}?`,
        message: 'The sensor is disconnected and its token stops working. You can add the room again later with a new token.',
        names: [], danger: true, confirmLabel: 'Remove room',
        run: async () => {
          confirmState.value = null;
          try { await api('/api/rooms/' + encodeURIComponent(r.room_id), { method: 'DELETE' }); toast(`${r.name} removed`, 'good'); }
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
      timeAgo, fmtTime, statusClass, actionLabel, statusLabel,
      rooms, roomAdd, openAddRoom, closeAddRoom, onRoomName, createRoom, askRemoveRoom, roomLabel, roomClass, roomDetail,
    };
  },
}).mount('#app');
