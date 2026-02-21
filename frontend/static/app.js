/* ============================================================
   Broadcastify Transcriber — Frontend Application
   Vanilla JS, no frameworks, no build step.
   ============================================================ */

'use strict';

document.addEventListener('DOMContentLoaded', () => {

  /* ----------------------------------------------------------
     Constants
     ---------------------------------------------------------- */
  const API_BASE          = '';
  const WS_PATH           = '/ws';
  const LIMIT             = 50;
  const SEARCH_DEBOUNCE_MS = 300;
  const WS_RECONNECT_BASE = 1000;   // 1s base
  const WS_RECONNECT_MAX  = 30000;  // 30s cap

  /* ----------------------------------------------------------
     State
     ---------------------------------------------------------- */
  const state = {
    transmissions: new Map(),   // id (number) → transmission object
    channels:      new Map(),   // channel_id (string) → channel object
    stats: {
      total_transmissions: 0,
      transmissions_today: 0,
      pending_transcription: 0,
      channel_count: 0,
    },
    filters: {
      channel_id: '',
      search:     '',
      date_from:  '',
      date_to:    '',
    },
    page:        1,
    hasMore:     true,
    isLoading:   false,
    wsConnected: false,
    wsRetries:   0,
    ws:          null,
    searchTimer: null,
    initialized: false,
  };

  /* ----------------------------------------------------------
     DOM refs
     ---------------------------------------------------------- */
  const els = {
    feed:            document.getElementById('feed'),
    emptyState:      document.getElementById('empty-state'),
    loadingState:    document.getElementById('loading-state'),
    loadMoreBar:     document.getElementById('load-more-bar'),
    loadMoreBtn:     document.getElementById('load-more'),
    searchInput:     document.getElementById('search-input'),
    dateFrom:        document.getElementById('date-from'),
    dateTo:          document.getElementById('date-to'),
    clearFiltersBtn: document.getElementById('clear-filters'),
    connectionDot:   document.getElementById('connection-dot'),
    liveIndicator:   document.getElementById('live-indicator'),
    statTotal:       document.getElementById('stat-total'),
    statToday:       document.getElementById('stat-today'),
    statPending:     document.getElementById('stat-pending'),
    statChannels:    document.getElementById('stat-channels'),
    channelList:     document.getElementById('channel-list'),
    channelCountAll: document.getElementById('channel-count-all'),
  };

  /* ==========================================================
     WEBSOCKET
     ========================================================== */

  function connectWebSocket() {
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const url   = `${proto}//${location.host}${WS_PATH}`;
    const ws    = new WebSocket(url);
    state.ws = ws;

    ws.addEventListener('open', () => {
      console.log('[WS] Connected');
      state.wsConnected = true;
      state.wsRetries   = 0;
      setConnectionStatus(true);
    });

    ws.addEventListener('message', (evt) => {
      let msg;
      try { msg = JSON.parse(evt.data); }
      catch (e) { console.warn('[WS] Unparse-able message:', evt.data); return; }
      handleWebSocketMessage(msg);
    });

    ws.addEventListener('close', (evt) => {
      console.log(`[WS] Closed (code=${evt.code})`);
      state.wsConnected = false;
      state.ws          = null;
      setConnectionStatus(false);
      scheduleReconnect();
    });

    ws.addEventListener('error', (err) => {
      console.warn('[WS] Error', err);
    });
  }

  function scheduleReconnect() {
    const delay = Math.min(
      WS_RECONNECT_BASE * Math.pow(2, state.wsRetries),
      WS_RECONNECT_MAX
    );
    state.wsRetries++;
    console.log(`[WS] Reconnecting in ${delay}ms (attempt ${state.wsRetries})`);
    setTimeout(connectWebSocket, delay);
  }

  function handleWebSocketMessage(msg) {
    const { type, data } = msg;
    switch (type) {
      case 'connected':
        updateStats(data);
        break;
      case 'transmission_new':
        handleNewTransmission(data);
        break;
      case 'transmission_updated':
        handleUpdatedTransmission(data);
        break;
      default:
        console.log('[WS] Unknown event type:', type);
    }
  }

  /* ----------------------------------------------------------
     WebSocket event handlers
     ---------------------------------------------------------- */

  function handleNewTransmission(tx) {
    state.transmissions.set(tx.id, tx);

    // Update stats
    state.stats.total_transmissions = (state.stats.total_transmissions || 0) + 1;
    state.stats.transmissions_today = (state.stats.transmissions_today || 0) + 1;
    state.stats.pending_transcription = (state.stats.pending_transcription || 0) + 1;
    renderStats();

    // Update sidebar count for this channel
    updateSidebarCount(tx.channel_id);

    if (txMatchesFilters(tx)) {
      prependTxCard(tx);
      updateEmptyState();
    }
  }

  function handleUpdatedTransmission(tx) {
    const prev = state.transmissions.get(tx.id);
    state.transmissions.set(tx.id, tx);

    // Decrement pending count when moving to done/failed
    if (prev && prev.transcription_status !== tx.transcription_status) {
      if (
        (prev.transcription_status === 'pending' || prev.transcription_status === 'processing') &&
        (tx.transcription_status === 'done' || tx.transcription_status === 'failed')
      ) {
        state.stats.pending_transcription = Math.max(0, (state.stats.pending_transcription || 0) - 1);
        renderStats();
      }
    }

    const card = els.feed.querySelector(`.call-card[data-id="${tx.id}"]`);
    if (card) {
      updateTxCard(card, tx);
    }
  }

  /* ==========================================================
     API
     ========================================================== */

  async function apiFetch(path) {
    const res = await fetch(API_BASE + path);
    if (!res.ok) throw new Error(`HTTP ${res.status} for ${path}`);
    return res.json();
  }

  async function loadTransmissions(page = 1, append = false) {
    if (state.isLoading) return;
    state.isLoading = true;

    if (!append && !state.initialized) {
      els.loadingState.style.display = '';
      els.emptyState.style.display   = 'none';
    }

    try {
      const params = new URLSearchParams({ page, limit: LIMIT });
      if (state.filters.channel_id) params.set('channel_id', state.filters.channel_id);
      if (state.filters.search)     params.set('search',     state.filters.search);
      if (state.filters.date_from)  params.set('date_from',  state.filters.date_from);
      if (state.filters.date_to)    params.set('date_to',    state.filters.date_to);

      const data = await apiFetch(`/api/transmissions?${params}`);
      const txs  = data.transmissions || [];
      const total = data.total || 0;

      if (!append) {
        els.feed.innerHTML = '';
        state.transmissions.clear();
        state.page = 1;
      }

      txs.forEach(tx => {
        state.transmissions.set(tx.id, tx);
        appendTxCard(tx);
      });

      state.page    = page;
      state.hasMore = (page * LIMIT) < total;

      els.loadMoreBar.style.display = state.hasMore ? '' : 'none';
      els.loadMoreBtn.disabled = false;

      state.initialized = true;
      els.loadingState.style.display = 'none';
      updateEmptyState();

    } catch (err) {
      console.error('[API] loadTransmissions failed:', err);
      els.loadingState.style.display = 'none';
    } finally {
      state.isLoading = false;
    }
  }

  async function loadChannels() {
    try {
      const channels = await apiFetch('/api/channels');
      state.channels.clear();
      (channels || []).forEach(ch => state.channels.set(ch.id, ch));
      renderChannelSidebar(channels || []);
    } catch (err) {
      console.error('[API] loadChannels failed:', err);
    }
  }

  async function loadStats() {
    try {
      const stats = await apiFetch('/api/stats');
      updateStats(stats);
    } catch (err) {
      console.error('[API] loadStats failed:', err);
    }
  }

  async function refetchWithFilters() {
    state.page    = 1;
    state.hasMore = true;
    await loadTransmissions(1, false);
  }

  /* ==========================================================
     RENDERING — STATS
     ========================================================== */

  function updateStats(data) {
    if (data.total_transmissions    !== undefined) state.stats.total_transmissions    = data.total_transmissions;
    if (data.transmissions_today    !== undefined) state.stats.transmissions_today    = data.transmissions_today;
    if (data.pending_transcription  !== undefined) state.stats.pending_transcription  = data.pending_transcription;
    if (data.channel_count          !== undefined) state.stats.channel_count          = data.channel_count;
    renderStats();
  }

  function renderStats() {
    els.statTotal.textContent    = formatNumber(state.stats.total_transmissions);
    els.statToday.textContent    = formatNumber(state.stats.transmissions_today);
    els.statPending.textContent  = formatNumber(state.stats.pending_transcription);
    els.statChannels.textContent = formatNumber(state.stats.channel_count);
  }

  /* ==========================================================
     RENDERING — CHANNEL SIDEBAR
     ========================================================== */

  function renderChannelSidebar(channels) {
    // Remove all items except the first "All Channels" entry
    const items = els.channelList.querySelectorAll('.channel-item:not(:first-child)');
    items.forEach(el => el.remove());

    // Update "All Channels" total count
    const totalCount = channels.reduce((sum, ch) => sum + (ch.transmission_count || 0), 0);
    els.channelCountAll.textContent = formatNumber(totalCount);

    channels.forEach(ch => {
      const li = document.createElement('li');
      li.className          = 'channel-item';
      li.dataset.channelId  = ch.id;
      if (state.filters.channel_id === ch.id) {
        li.classList.add('active');
      }
      li.innerHTML = `
        <span class="channel-dot"></span>
        <span class="channel-name">${escapeHtml(ch.name)}</span>
        <span class="channel-count">${formatNumber(ch.transmission_count)}</span>
      `;
      els.channelList.appendChild(li);
    });
  }

  function updateSidebarCount(channelId) {
    // Reload channels to get fresh counts
    // (lightweight: called only on new transmission)
    loadChannels().catch(() => {});
  }

  /* ==========================================================
     RENDERING — TRANSMISSION CARDS
     ========================================================== */

  function prependTxCard(tx) {
    const card = createTxCard(tx);
    card.classList.add('card-enter');
    els.feed.insertBefore(card, els.feed.firstChild);
    card.addEventListener('animationend', () => {
      card.classList.remove('card-enter');
    }, { once: true });
  }

  function appendTxCard(tx) {
    const card = createTxCard(tx);
    els.feed.appendChild(card);
  }

  function createTxCard(tx) {
    const card = document.createElement('div');
    card.className  = 'call-card';
    card.dataset.id = tx.id;
    card.innerHTML  = buildCardHTML(tx);
    return card;
  }

  function updateTxCard(card, tx) {
    const statusBadge    = card.querySelector('.transcription-status-badge');
    const transcriptText = card.querySelector('.transcription-text');

    if (statusBadge) {
      statusBadge.className   = `transcription-status-badge ${statusClass(tx.transcription_status)}`;
      statusBadge.textContent = statusLabel(tx.transcription_status);
    }

    if (transcriptText) {
      const { text, isPlaceholder } = transcriptionContent(tx);
      transcriptText.textContent = text;
      transcriptText.className   = `transcription-text${isPlaceholder ? ' placeholder' : ''}`;
    }

    // Flash update highlight
    card.classList.remove('card-updated');
    void card.offsetWidth;  // force reflow to re-trigger animation
    card.classList.add('card-updated');
    card.addEventListener('animationend', () => {
      card.classList.remove('card-updated');
    }, { once: true });
  }

  function buildCardHTML(tx) {
    const { text, isPlaceholder } = transcriptionContent(tx);
    const tsCls = statusClass(tx.transcription_status);
    const tsLbl = statusLabel(tx.transcription_status);

    // Channel name from sidebar state
    const channel     = state.channels.get(tx.channel_id);
    const channelName = escapeHtml(channel ? channel.name : tx.channel_id);

    // Timestamp + duration meta
    const tsFormatted  = escapeHtml(formatTimestamp(tx.timestamp));
    const durFormatted = tx.duration != null ? escapeHtml(formatDuration(tx.duration)) : null;

    let metaItems = `<span class="meta-item meta-timestamp">${tsFormatted}</span>`;
    if (durFormatted) {
      metaItems += `<span class="meta-item"><span class="meta-label">dur</span>&nbsp;${durFormatted}</span>`;
    }

    // Audio player
    const audioSrc = escapeHtml(tx.audio_url || `/audio/${tx.filename}`);
    const audioPlayer = `
      <div class="audio-wrapper">
        <audio class="audio-player" controls preload="none">
          <source src="${audioSrc}" type="audio/wav">
          <source src="${audioSrc}" type="audio/mpeg">
          Your browser does not support the audio element.
        </audio>
      </div>`;

    return `
      <div class="call-header">
        <span class="channel-badge">${channelName}</span>
        <div class="call-meta">${metaItems}</div>
      </div>
      <div class="transcription-area">
        <span class="transcription-status-badge ${tsCls}">${tsLbl}</span>
        <span class="transcription-text${isPlaceholder ? ' placeholder' : ''}">${escapeHtml(text)}</span>
      </div>
      ${audioPlayer}
    `;
  }

  /* ==========================================================
     FILTERING
     ========================================================== */

  function txMatchesFilters(tx) {
    if (state.filters.channel_id && tx.channel_id !== state.filters.channel_id) {
      return false;
    }
    if (state.filters.search) {
      const needle   = state.filters.search.toLowerCase();
      const haystack = (tx.transcription || '').toLowerCase();
      if (!haystack.includes(needle)) return false;
    }
    return true;
  }

  function applyClientSearch() {
    const cards = els.feed.querySelectorAll('.call-card');
    let visible = 0;
    cards.forEach(card => {
      const txId = Number(card.dataset.id);
      const tx   = state.transmissions.get(txId);
      if (!tx) return;
      const show = txMatchesFilters(tx);
      card.style.display = show ? '' : 'none';
      if (show) visible++;
    });
    updateEmptyState(visible);
  }

  /* ==========================================================
     EMPTY STATE
     ========================================================== */

  function updateEmptyState(visibleCount = null) {
    if (visibleCount === null) {
      visibleCount = els.feed.querySelectorAll('.call-card:not([style*="display: none"])').length;
    }
    if (!state.initialized) {
      els.loadingState.style.display = '';
      els.emptyState.style.display   = 'none';
      return;
    }
    els.emptyState.style.display = visibleCount === 0 ? '' : 'none';
  }

  /* ==========================================================
     CONNECTION STATUS
     ========================================================== */

  function setConnectionStatus(connected) {
    state.wsConnected = connected;
    if (connected) {
      els.connectionDot.classList.add('connected');
      els.connectionDot.title = 'Connected';
      els.liveIndicator.classList.add('active');
    } else {
      els.connectionDot.classList.remove('connected');
      els.connectionDot.title = 'Disconnected';
      els.liveIndicator.classList.remove('active');
    }
  }

  /* ==========================================================
     EVENT LISTENERS
     ========================================================== */

  // Search — debounced client-side filter
  els.searchInput.addEventListener('input', () => {
    clearTimeout(state.searchTimer);
    state.searchTimer = setTimeout(() => {
      state.filters.search = els.searchInput.value.trim();
      applyClientSearch();
    }, SEARCH_DEBOUNCE_MS);
  });

  // Date from/to — server-side re-fetch
  els.dateFrom.addEventListener('change', () => {
    state.filters.date_from = els.dateFrom.value;
    refetchWithFilters();
  });

  els.dateTo.addEventListener('change', () => {
    state.filters.date_to = els.dateTo.value;
    refetchWithFilters();
  });

  // Channel sidebar click — server-side re-fetch
  els.channelList.addEventListener('click', (e) => {
    const item = e.target.closest('.channel-item');
    if (!item) return;

    els.channelList.querySelectorAll('.channel-item').forEach(el => {
      el.classList.remove('active');
    });
    item.classList.add('active');

    state.filters.channel_id = item.dataset.channelId || '';
    refetchWithFilters();
  });

  // Clear all filters
  els.clearFiltersBtn.addEventListener('click', () => {
    state.filters.channel_id = '';
    state.filters.search     = '';
    state.filters.date_from  = '';
    state.filters.date_to    = '';

    els.searchInput.value = '';
    els.dateFrom.value    = '';
    els.dateTo.value      = '';

    // Reset sidebar to "All Channels"
    els.channelList.querySelectorAll('.channel-item').forEach(el => {
      el.classList.toggle('active', el.dataset.channelId === '');
    });

    refetchWithFilters();
  });

  // Load more
  els.loadMoreBtn.addEventListener('click', async () => {
    if (state.isLoading || !state.hasMore) return;
    els.loadMoreBtn.disabled    = true;
    els.loadMoreBtn.textContent = 'Loading…';
    await loadTransmissions(state.page + 1, true);
    els.loadMoreBtn.textContent = 'Load more transmissions';
    els.loadMoreBtn.disabled    = false;
  });

  /* ==========================================================
     UTILITY FUNCTIONS
     ========================================================== */

  function formatTimestamp(isoString) {
    if (!isoString) return '—';
    let dt;
    try { dt = new Date(isoString); } catch (e) { return isoString; }
    if (isNaN(dt.getTime())) return isoString;

    const now      = new Date();
    const todayMid = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const yestMid  = new Date(todayMid.getTime() - 86400000);
    const dtMid    = new Date(dt.getFullYear(), dt.getMonth(), dt.getDate());
    const timeStr  = dt.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });

    if (dtMid.getTime() === todayMid.getTime())  return timeStr;
    if (dtMid.getTime() === yestMid.getTime())   return `Yesterday ${timeStr}`;

    const monthDay = dt.toLocaleDateString([], { month: 'short', day: 'numeric' });
    if (dt.getFullYear() === now.getFullYear())  return `${monthDay}, ${timeStr}`;
    return `${monthDay} ${dt.getFullYear()}, ${timeStr}`;
  }

  function formatDuration(seconds) {
    if (seconds == null || isNaN(seconds)) return '—';
    const s   = Math.round(seconds);
    const m   = Math.floor(s / 60);
    const rem = s % 60;
    return `${m}:${String(rem).padStart(2, '0')}`;
  }

  function statusClass(status) {
    switch (status) {
      case 'pending':    return 'status-pending';
      case 'processing': return 'status-processing';
      case 'done':       return 'status-done';
      case 'failed':     return 'status-failed';
      default:           return 'status-pending';
    }
  }

  function statusLabel(status) {
    switch (status) {
      case 'pending':    return 'PENDING';
      case 'processing': return 'TRANSCRIBING';
      case 'done':       return 'DONE';
      case 'failed':     return 'FAILED';
      default:           return 'UNKNOWN';
    }
  }

  function transcriptionContent(tx) {
    if (tx.transcription_status === 'done' && tx.transcription) {
      return { text: tx.transcription, isPlaceholder: false };
    }
    if (tx.transcription_status === 'processing') {
      return { text: 'Transcribing…', isPlaceholder: true };
    }
    if (tx.transcription_status === 'failed') {
      return { text: 'Transcription failed.', isPlaceholder: true };
    }
    return { text: 'Waiting for transcription…', isPlaceholder: true };
  }

  function formatNumber(n) {
    if (n == null || isNaN(n)) return '—';
    return Number(n).toLocaleString();
  }

  function escapeHtml(str) {
    if (str == null) return '';
    return String(str)
      .replace(/&/g,  '&amp;')
      .replace(/</g,  '&lt;')
      .replace(/>/g,  '&gt;')
      .replace(/"/g,  '&quot;')
      .replace(/'/g,  '&#39;');
  }

  /* ==========================================================
     INITIALIZATION
     ========================================================== */

  async function init() {
    els.loadingState.style.display = '';
    els.emptyState.style.display   = 'none';
    els.loadMoreBar.style.display  = 'none';

    connectWebSocket();

    try {
      await Promise.all([
        loadChannels(),
        loadTransmissions(1, false),
        loadStats(),
      ]);
    } catch (err) {
      console.error('[Init] Failed to load initial data:', err);
      els.loadingState.style.display = 'none';
      updateEmptyState(0);
    }
  }

  init();

}); // end DOMContentLoaded
