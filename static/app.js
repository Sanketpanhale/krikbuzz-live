/* Krikbuzz Live Mobile-First PWA Client */
(() => {
  'use strict';

  const OFFLINE_CACHE_KEY = 'krikbuzz_offline_snapshot_v1';
  const AUTH_STORAGE_KEY = 'krikbuzz_auth_v1';

  const state = {
    matches: [],
    activeMatchId: 'demo',
    match: null,
    ballsBySeq: new Map(),
    lastSeq: 0,
    chatMessages: [],
    leaderboard: [],
    myPredictions: [],
    askHistory: [],
    token: null,
    user: null,
    authMode: 'login',
    leftTab: 'feed',
    rightTab: 'predict',
    mobileView: 'feed',
    ws: null,
    wsRetryMs: 600,
    wsReconnectTimer: null,
    alertsEnabled: false,
    ttsEnabled: false,
    offline: !navigator.onLine,
  };

  const $ = (id) => document.getElementById(id);

  // ── Persistence Helpers ──────────────────────────────────────────────
  function loadAuth() {
    try {
      const raw = localStorage.getItem(AUTH_STORAGE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed.token && parsed.user) {
          state.token = parsed.token;
          state.user = parsed.user;
        }
      }
    } catch (_) {}
  }

  function saveAuth(token, user) {
    state.token = token;
    state.user = user;
    if (token && user) {
      localStorage.setItem(AUTH_STORAGE_KEY, JSON.stringify({ token, user }));
    } else {
      localStorage.removeItem(AUTH_STORAGE_KEY);
    }
    renderAuthUi();
    if (state.token && state.match) {
      fetchMyPredictions();
    } else {
      state.myPredictions = [];
      renderPredictions();
    }
  }

  function saveOfflineSnapshot() {
    if (!state.match) return;
    try {
      const balls = sortedBalls().slice(-40);
      localStorage.setItem(
        OFFLINE_CACHE_KEY,
        JSON.stringify({
          matchId: state.activeMatchId,
          match: state.match,
          balls,
          lastSeq: state.lastSeq,
          leaderboard: state.leaderboard,
          savedAt: new Date().toISOString(),
        })
      );
    } catch (_) {}
  }

  function loadOfflineSnapshot() {
    try {
      const raw = localStorage.getItem(OFFLINE_CACHE_KEY);
      return raw ? JSON.parse(raw) : null;
    } catch (_) {
      return null;
    }
  }

  async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (!headers.has('Content-Type') && options.body !== undefined) {
      headers.set('Content-Type', 'application/json');
    }
    if (state.token) {
      headers.set('Authorization', `Bearer ${state.token}`);
    }
    const resp = await fetch(path, { ...options, headers });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const err = new Error(data.detail || `Request failed (${resp.status})`);
      err.status = resp.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  function sortedBalls() {
    return Array.from(state.ballsBySeq.values()).sort((a, b) => a.seq - b.seq);
  }

  function escapeHtml(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function showToast(msg, variant = 'info') {
    const region = $('toast-region');
    const el = document.createElement('div');
    el.className = `toast ${variant}`;
    el.textContent = msg;
    region.appendChild(el);
    setTimeout(() => el.remove(), 4200);
  }

  // ── Connection & Offline State ───────────────────────────────────────
  function setConnStatus(mode, text) {
    const badge = $('conn-badge');
    badge.className = `conn-badge conn-${mode}`;
    $('conn-label').textContent = text;
  }

  function updateOfflineBanner() {
    const banner = $('offline-banner');
    if (state.offline) {
      $('offline-seq').textContent = String(state.lastSeq);
      banner.classList.remove('hidden');
      setConnStatus('offline', 'Offline · Cached');
    } else {
      banner.classList.add('hidden');
    }
  }

  // ── Wicket Push Notifications (Bonus) ────────────────────────────────
  async function toggleAlerts() {
    if (!('Notification' in window)) {
      showToast('Browser notifications are unavailable here.', 'info');
      return;
    }
    if (!state.alertsEnabled) {
      const perm = await Notification.requestPermission();
      if (perm !== 'granted') {
        showToast('Notification permission was denied.', 'info');
        return;
      }
      state.alertsEnabled = true;
      $('alerts-btn').setAttribute('aria-pressed', 'true');
      $('alerts-btn').classList.add('btn-primary');
      $('alerts-btn').classList.remove('btn-ghost');
      api('/api/push/subscribe', {
        method: 'POST',
        body: JSON.stringify({ enabled: true }),
      }).catch(() => {});
      showToast('Wicket push alerts enabled!', 'info');
    } else {
      state.alertsEnabled = false;
      $('alerts-btn').setAttribute('aria-pressed', 'false');
      $('alerts-btn').classList.remove('btn-primary');
      $('alerts-btn').classList.add('btn-ghost');
      showToast('Wicket alerts paused.', 'info');
    }
  }

  async function notifyWicket(ball) {
    showToast(
      `WICKET! ${ball.batsman} (${ball.wicketType || 'out'}) · ${ball.battingTeam} ${ball.totalRuns}/${ball.totalWickets}`,
      'wicket'
    );
    if (!state.alertsEnabled || !('Notification' in window) || Notification.permission !== 'granted') {
      return;
    }
    const title = `WICKET! ${ball.batsman} OUT (${ball.totalRuns}/${ball.totalWickets})`;
    const options = {
      body: `${ball.ballLabel}: ${ball.bowler} strikes (${ball.wicketType || 'out'}) · ${ball.overs} ov`,
      icon: '/static/icon.svg',
      tag: `wicket-${ball.matchId}-${ball.seq}`,
    };
    try {
      if ('serviceWorker' in navigator) {
        const reg = await navigator.serviceWorker.ready;
        if (reg && reg.showNotification) {
          await reg.showNotification(title, options);
          return;
        }
      }
      new Notification(title, options);
    } catch (_) {}
  }

  // ── Render Functions ─────────────────────────────────────────────────
  function renderMatchPills() {
    const host = $('match-pills');
    host.innerHTML = '';
    for (const m of state.matches) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `match-pill ${m.id === state.activeMatchId ? 'active' : ''}`;
      const badge = m.status === 'live' ? '● LIVE' : 'FINAL';
      btn.textContent = `${m.teamAShort} vs ${m.teamBShort} · ${badge} (${m.score.runs}/${m.score.wickets})`;
      btn.addEventListener('click', () => switchMatch(m.id));
      host.appendChild(btn);
    }
  }

  function ballChipProps(ball) {
    if (ball.wicket) return { text: 'W', cls: 'chip-wicket' };
    if (ball.extraType === 'wide') return { text: `${ball.runs}wd`, cls: 'chip-extra' };
    if (ball.extraType === 'noball') return { text: `${ball.runs}nb`, cls: 'chip-extra' };
    if (ball.extraType === 'bye') return { text: `${ball.runs}b`, cls: 'chip-extra' };
    if (ball.extraType === 'legbye') return { text: `${ball.runs}lb`, cls: 'chip-extra' };
    if (ball.batsmanRuns === 6) return { text: '6', cls: 'chip-six' };
    if (ball.batsmanRuns === 4) return { text: '4', cls: 'chip-four' };
    if (ball.runs === 0) return { text: '•', cls: 'chip-dot' };
    return { text: String(ball.runs), cls: 'chip-run' };
  }

  function renderOverWorm(card) {
    const host = $('over-worm');
    if (!card || !card.oversBreakdown || card.oversBreakdown.length === 0) {
      host.innerHTML = '';
      return;
    }
    const maxOv = Math.max(state.match.maxOvers || 5, card.oversBreakdown.length);
    const maxRuns = Math.max(12, ...card.oversBreakdown.map((o) => o.runs));
    const width = 260;
    const height = 46;
    const barW = Math.max(14, Math.floor((width - 16) / maxOv) - 6);

    const bars = card.oversBreakdown
      .map((o, i) => {
        const h = Math.max(4, Math.round((o.runs / maxRuns) * 28));
        const x = 8 + i * (barW + 6);
        const y = height - 14 - h;
        const fill = o.wickets > 0 ? '#ef4444' : o.runs >= 11 ? '#f59e0b' : '#10b981';
        return `
          <rect x="${x}" y="${y}" width="${barW}" height="${h}" rx="3" fill="${fill}" opacity="0.9"></rect>
          <text x="${x + barW / 2}" y="${height - 2}" text-anchor="middle" fill="#94a3b8" font-size="9">O${o.over}</text>
          <text x="${x + barW / 2}" y="${Math.max(9, y - 2)}" text-anchor="middle" fill="#e2e8f0" font-size="9">${o.runs}</text>
        `;
      })
      .join('');

    host.innerHTML = `<svg viewBox="0 0 ${width} ${height}" width="100%" height="46" role="img" aria-label="Over by over runs chart">${bars}</svg>`;
  }

  function renderScoreboard() {
    const m = state.match;
    if (!m) return;

    $('loading-skeleton').classList.add('hidden');
    $('scoreboard-card').classList.remove('hidden');
    $('workspace').classList.remove('hidden');

    const pill = $('live-pill');
    pill.textContent = m.status === 'live' ? (m.paused ? 'PAUSED' : 'LIVE') : 'FINAL';
    pill.className = `live-pill ${m.status === 'completed' ? 'completed' : ''}`;

    $('match-title').textContent = m.title;
    $('match-venue').textContent = m.venue;
    $('batting-team').textContent = m.battingTeam;
    $('innings-badge').textContent = m.currentInnings === 1 ? '1st Inn' : '2nd Inn';
    $('score-total').textContent = `${m.score.runs}/${m.score.wickets}`;
    $('score-overs').textContent = `(${m.score.overs} / ${m.maxOvers} ov)`;
    $('score-crr').textContent = m.score.runRate.toFixed(2);
    $('seq-indicator').textContent = `seq #${state.lastSeq}`;

    const chaseEl = $('chase-text');
    const inn1El = $('first-inn-summary');
    if (m.chase) {
      chaseEl.textContent = `Target ${m.chase.target} · Need ${m.chase.runsNeeded} off ${m.chase.ballsRemaining}b · RRR ${m.chase.requiredRunRate.toFixed(2)}`;
      chaseEl.classList.remove('hidden');
    } else {
      chaseEl.classList.add('hidden');
    }

    if (m.currentInnings === 2 && m.innings1Score) {
      inn1El.textContent = `${m.bowlingTeam}: ${m.innings1Score}`;
      inn1El.classList.remove('hidden');
    } else {
      inn1El.classList.add('hidden');
    }

    const resBanner = $('result-banner');
    if (m.resultText) {
      resBanner.textContent = m.resultText;
      resBanner.classList.remove('hidden');
    } else {
      resBanner.classList.add('hidden');
    }

    // Active players from current innings card
    const activeCard = m.inningsCards.find((c) => c.innings === m.currentInnings) || m.inningsCards[0];
    const ap = m.activePlayers || {};
    const findBat = (name) => (activeCard?.batting || []).find((b) => b.player === name);
    const findBowl = (name) => (activeCard?.bowling || []).find((b) => b.player === name);

    const striker = findBat(ap.striker);
    const nonStriker = findBat(ap.nonStriker);
    const bowler = findBowl(ap.bowler);

    $('striker-name').textContent = `${ap.striker || '—'} *`;
    $('striker-stats').textContent = striker ? `${striker.runs} (${striker.balls})` : '0 (0)';
    $('non-striker-name').textContent = ap.nonStriker || '—';
    $('non-striker-stats').textContent = nonStriker ? `${nonStriker.runs} (${nonStriker.balls})` : '0 (0)';
    $('bowler-name').textContent = ap.bowler || '—';
    $('bowler-stats').textContent = bowler ? `${bowler.overs}-${bowler.wickets}-${bowler.runsConceded}` : '0.0-0-0';

    // This over chips
    const balls = sortedBalls().filter(
      (b) => b.cycle === m.cycle && b.innings === m.currentInnings
    );
    const currentOverNum = m.score.legalBalls % 6 === 0 && m.score.legalBalls > 0
      ? m.score.completedOvers
      : m.score.completedOvers + 1;
    const overBalls = balls.filter((b) => b.over === currentOverNum);
    const thisOverEl = $('this-over-balls');
    thisOverEl.innerHTML = '';
    if (overBalls.length === 0) {
      thisOverEl.innerHTML = '<span class="panel-sub">New over ready…</span>';
    } else {
      for (const b of overBalls) {
        const chip = document.createElement('span');
        const props = ballChipProps(b);
        chip.className = `ball-chip ${props.cls}`;
        chip.textContent = props.text;
        thisOverEl.appendChild(chip);
      }
    }

    renderOverWorm(activeCard);

    // Admin pause label
    const pauseBtn = $('sim-pause-btn');
    if (pauseBtn) {
      pauseBtn.textContent = m.paused ? 'Resume' : 'Pause';
      pauseBtn.dataset.sim = m.paused ? 'resume' : 'pause';
    }

    renderBallFeed();
    renderScorecard();
    renderHighlights();
    renderPredictControls();
  }

  function renderBallFeed() {
    const feed = $('ball-feed');
    const m = state.match;
    if (!m) return;
    const balls = sortedBalls().filter((b) => b.cycle === m.cycle).slice().reverse().slice(0, 40);
    if (balls.length === 0) {
      feed.innerHTML = '<div class="empty-state">Waiting for the first delivery…</div>';
      return;
    }
    feed.innerHTML = balls
      .map((b) => {
        const props = ballChipProps(b);
        const aiTag = b.commentaryProvider === 'gemini' ? '<span class="ai-tag">AI Gemini</span>' : '<span class="ai-tag">Ball Grounded</span>';
        return `
          <article class="ball-row" data-seq="${b.seq}">
            <span class="ball-over-tag tabular">${escapeHtml(b.ballLabel)}</span>
            <span class="ball-chip ${props.cls}">${escapeHtml(props.text)}</span>
            <div class="ball-text">
              <div>${escapeHtml(b.commentary)}</div>
              <div class="ball-meta tabular">
                <span>${escapeHtml(b.battingTeam)} ${b.totalRuns}/${b.totalWickets} (${escapeHtml(b.overs)} ov)</span>
                ${aiTag}
                <span>#${b.seq}</span>
              </div>
            </div>
          </article>
        `;
      })
      .join('');
  }

  function renderScorecard() {
    const body = $('scorecard-body');
    const m = state.match;
    if (!m || !m.inningsCards || m.inningsCards.length === 0) {
      body.innerHTML = '<div class="empty-state">Scorecard will populate once play begins.</div>';
      return;
    }
    body.innerHTML = m.inningsCards
      .map((card) => {
        const batRows = card.batting.length
          ? card.batting
              .map(
                (b) => `
              <tr>
                <td>
                  <strong>${escapeHtml(b.player)}</strong>
                  <span class="dismissal-sub">${escapeHtml(b.dismissal)}</span>
                </td>
                <td class="tabular"><strong>${b.runs}</strong></td>
                <td class="tabular">${b.balls}</td>
                <td class="tabular">${b.fours}</td>
                <td class="tabular">${b.sixes}</td>
                <td class="tabular">${b.strikeRate.toFixed(1)}</td>
              </tr>`
              )
              .join('')
          : '<tr><td colspan="6" class="empty-state">No deliveries yet.</td></tr>';

        const bowlRows = card.bowling.length
          ? card.bowling
              .map(
                (bw) => `
              <tr>
                <td><strong>${escapeHtml(bw.player)}</strong></td>
                <td class="tabular">${escapeHtml(bw.overs)}</td>
                <td class="tabular">${bw.runsConceded}</td>
                <td class="tabular"><strong>${bw.wickets}</strong></td>
                <td class="tabular">${bw.economy.toFixed(2)}</td>
              </tr>`
              )
              .join('')
          : '<tr><td colspan="5" class="empty-state">No overs bowled yet.</td></tr>';

        const ex = card.extras || { total: 0, wide: 0, noball: 0, bye: 0, legbye: 0 };
        return `
          <div class="innings-card">
            <div class="innings-card-title">
              <span>Innings ${card.innings} · ${escapeHtml(card.battingTeam)}</span>
              <span class="tabular">${card.runs}/${card.wickets} (${escapeHtml(card.overs)} ov · RR ${card.runRate.toFixed(2)})</span>
            </div>
            <div class="table-wrap">
              <table class="stat-table">
                <thead>
                  <tr>
                    <th scope="col">Batter</th>
                    <th scope="col">R</th>
                    <th scope="col">B</th>
                    <th scope="col">4s</th>
                    <th scope="col">6s</th>
                    <th scope="col">SR</th>
                  </tr>
                </thead>
                <tbody>${batRows}</tbody>
              </table>
            </div>
            <p class="panel-sub tabular">Extras: ${ex.total} (wd ${ex.wide}, nb ${ex.noball}, b ${ex.bye}, lb ${ex.legbye})</p>
            <div class="table-wrap">
              <table class="stat-table">
                <thead>
                  <tr>
                    <th scope="col">Bowler</th>
                    <th scope="col">O</th>
                    <th scope="col">R</th>
                    <th scope="col">W</th>
                    <th scope="col">Econ</th>
                  </tr>
                </thead>
                <tbody>${bowlRows}</tbody>
              </table>
            </div>
          </div>
        `;
      })
      .join('');
  }

  function renderHighlights() {
    const host = $('highlights-body');
    const sums = state.match?.inningsSummaries || [];
    if (sums.length === 0) {
      host.innerHTML = '<div class="empty-state">AI innings summary with 3 highlights generates automatically when an innings concludes.</div>';
      return;
    }
    host.innerHTML = sums
      .map(
        (s) => `
        <article class="highlight-card">
          <h3>Innings ${s.innings} · ${escapeHtml(s.headline)}</h3>
          <ul>
            ${s.highlights.map((h) => `<li>${escapeHtml(h)}</li>`).join('')}
          </ul>
          <span class="ask-meta">Grounded via ${escapeHtml(s.provider)}</span>
        </article>
      `
      )
      .join('');
  }

  function renderPredictControls() {
    const m = state.match;
    if (!m) return;
    const nextOver = m.score.nextOpenOver;
    const badge = $('predict-over-badge');
    const buttons = document.querySelectorAll('.bucket-btn');

    if (m.status === 'completed' || nextOver == null) {
      badge.textContent = m.status === 'completed' ? 'Match Completed' : `Innings ${m.currentInnings} Final Over Active`;
      buttons.forEach((b) => {
        b.disabled = true;
        b.classList.remove('selected');
      });
      return;
    }

    badge.textContent = `Innings ${m.currentInnings} · Over ${nextOver}`;
    const existing = state.myPredictions.find(
      (p) => p.innings === m.currentInnings && p.over === nextOver
    );
    buttons.forEach((btn) => {
      const bucket = btn.dataset.bucket;
      btn.disabled = Boolean(existing);
      btn.classList.toggle('selected', existing?.bucket === bucket);
    });
  }

  function renderPredictions() {
    renderPredictControls();
    const myHost = $('my-picks-list');
    if (!state.user) {
      myHost.innerHTML = '<div class="empty-state">Sign in to predict runs for upcoming overs and climb the leaderboard.</div>';
    } else if (state.myPredictions.length === 0) {
      myHost.innerHTML = '<div class="empty-state">No predictions placed in this cycle yet.</div>';
    } else {
      myHost.innerHTML = state.myPredictions
        .map((p) => {
          const badge =
            p.status === 'scored'
              ? `<strong>+${p.points} pts</strong> (${p.actualRuns} runs → ${p.actualBucket})`
              : 'Locked / Pending';
          return `
            <div class="pick-row tabular">
              <span>Inn ${p.innings} · Over ${p.over} · Pick <strong>${escapeHtml(p.bucket)}</strong></span>
              <span>${badge}</span>
            </div>
          `;
        })
        .join('');
    }

    const lbHost = $('leaderboard-list');
    if (state.leaderboard.length === 0) {
      lbHost.innerHTML = '<div class="empty-state">No predictors on the board yet — claim #1!</div>';
    } else {
      lbHost.innerHTML = state.leaderboard
        .map(
          (row) => `
          <div class="lb-row tabular">
            <span><strong>#${row.rank}</strong> ${escapeHtml(row.name)}</span>
            <span><strong>${row.points} pts</strong> (${row.exactHits} exact)</span>
          </div>
        `
        )
        .join('');
    }
  }

  function renderChat() {
    const host = $('chat-messages');
    if (state.chatMessages.length === 0) {
      host.innerHTML = '<div class="empty-state">No messages yet. Start the stadium chant!</div>';
      return;
    }
    host.innerHTML = state.chatMessages
      .map(
        (m) => `
        <div class="chat-msg">
          <div class="chat-msg-head">
            <span class="chat-author ${m.userRole === 'admin' ? 'admin' : ''}">${escapeHtml(m.userName)}${m.userRole === 'admin' ? ' · Referee' : ''}</span>
            <span>${new Date(m.createdAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</span>
          </div>
          <div>${escapeHtml(m.text)}</div>
        </div>
      `
      )
      .join('');
    host.scrollTop = host.scrollHeight;
  }

  function renderAskThread() {
    const host = $('ask-thread');
    if (state.askHistory.length === 0) {
      host.innerHTML = '<div class="empty-state">Ask about top scorers, bowling figures, over totals, extras, or boundaries!</div>';
      return;
    }
    host.innerHTML = state.askHistory
      .map(
        (item) => `
        <div class="ask-item ask-q">${escapeHtml(item.question)}</div>
        <div class="ask-item ask-a ${item.supported ? '' : 'refused'}">
          <div>${escapeHtml(item.answer)}</div>
          <span class="ask-meta">${item.supported ? 'Verified from match data' : 'Out-of-scope refusal'} · ${escapeHtml(item.provider)}</span>
        </div>
      `
      )
      .join('');
    host.scrollTop = host.scrollHeight;
  }

  function renderAuthUi() {
    const btn = $('auth-btn');
    const adminBar = $('admin-toolbar');
    if (state.user) {
      btn.textContent = `${state.user.name.split(' ')[0]} (${state.user.role}) · Sign Out`;
      btn.classList.remove('btn-primary');
      btn.classList.add('btn-ghost');
      if (state.user.role === 'admin') {
        adminBar.classList.remove('hidden');
      } else {
        adminBar.classList.add('hidden');
      }
    } else {
      btn.textContent = 'Sign In';
      btn.classList.add('btn-primary');
      btn.classList.remove('btn-ghost');
      adminBar.classList.add('hidden');
    }
  }

  // ── Data Hydration & WebSocket ───────────────────────────────────────
  async function loadMatchData(matchId) {
    try {
      const [matchesRes, detail, ballsRes, lbRes, chatRes] = await Promise.all([
        api('/api/matches'),
        api(`/api/matches/${encodeURIComponent(matchId)}`),
        api(`/api/matches/${encodeURIComponent(matchId)}/balls?since=0`),
        api(`/api/matches/${encodeURIComponent(matchId)}/leaderboard`),
        api(`/api/matches/${encodeURIComponent(matchId)}/chat?limit=50`),
      ]);

      state.offline = false;
      updateOfflineBanner();
      $('global-error').classList.add('hidden');

      state.matches = matchesRes.matches || [];
      state.match = detail;
      state.ballsBySeq.clear();
      for (const b of ballsRes.balls || []) {
        state.ballsBySeq.set(b.seq, b);
        if (b.seq > state.lastSeq) state.lastSeq = b.seq;
      }
      state.lastSeq = Math.max(state.lastSeq, detail.latestSeq || 0);
      state.leaderboard = lbRes.leaderboard || [];
      state.chatMessages = chatRes.messages || [];

      if (state.token) {
        await fetchMyPredictions();
      }

      renderMatchPills();
      renderScoreboard();
      renderPredictions();
      renderChat();
      renderAskThread();
      saveOfflineSnapshot();
    } catch (err) {
      const snap = loadOfflineSnapshot();
      if (snap && snap.match) {
        state.offline = true;
        state.match = snap.match;
        state.lastSeq = snap.lastSeq || 0;
        state.leaderboard = snap.leaderboard || [];
        state.ballsBySeq.clear();
        for (const b of snap.balls || []) {
          state.ballsBySeq.set(b.seq, b);
        }
        updateOfflineBanner();
        renderScoreboard();
        renderPredictions();
      } else {
        $('loading-skeleton').classList.add('hidden');
        $('global-error-text').textContent = err.message || 'Unable to load match data.';
        $('global-error').classList.remove('hidden');
      }
    }
  }

  async function fetchMyPredictions() {
    if (!state.token) return;
    try {
      const res = await api(`/api/matches/${encodeURIComponent(state.activeMatchId)}/predictions/mine`);
      state.myPredictions = res.predictions || [];
      renderPredictions();
    } catch (err) {
      if (err.status === 401) {
        saveAuth(null, null);
      }
    }
  }

  function closeWs() {
    if (state.wsReconnectTimer) {
      clearTimeout(state.wsReconnectTimer);
      state.wsReconnectTimer = null;
    }
    if (state.ws) {
      state.ws.onclose = null;
      state.ws.close();
      state.ws = null;
    }
  }

  function connectWs() {
    closeWs();
    if (!navigator.onLine) {
      state.offline = true;
      updateOfflineBanner();
      return;
    }
    const proto = window.location.protocol === 'https:' ? 'wss' : 'ws';
    const url = `${proto}://${window.location.host}/ws?matchId=${encodeURIComponent(state.activeMatchId)}&since=${state.lastSeq}`;
    setConnStatus('connecting', 'Syncing…');

    const ws = new WebSocket(url);
    state.ws = ws;

    ws.onopen = () => {
      state.wsRetryMs = 600;
      state.offline = false;
      updateOfflineBanner();
      setConnStatus('live', 'Live · <1s');
    };

    ws.onmessage = (event) => {
      let msg;
      try {
        msg = JSON.parse(event.data);
      } catch (_) {
        return;
      }
      handleWsMessage(msg);
    };

    ws.onclose = () => {
      if (state.ws !== ws) return;
      state.ws = null;
      if (!navigator.onLine) {
        state.offline = true;
        updateOfflineBanner();
        return;
      }
      setConnStatus('connecting', 'Reconnecting…');
      const delay = state.wsRetryMs;
      state.wsRetryMs = Math.min(8000, Math.round(state.wsRetryMs * 1.6));
      state.wsReconnectTimer = setTimeout(connectWs, delay);
    };
  }

  function handleWsMessage(msg) {
    if (msg.type === 'ball') {
      const isNew = !state.ballsBySeq.has(msg.seq);
      state.ballsBySeq.set(msg.seq, msg);
      if (msg.seq > state.lastSeq) state.lastSeq = msg.seq;
      if (isNew && msg.wicket) {
        notifyWicket(msg);
      }
      renderBallFeed();
      saveOfflineSnapshot();
      return;
    }

    if (msg.type === 'commentary') {
      const existing = state.ballsBySeq.get(msg.seq);
      if (existing) {
        existing.commentary = msg.commentary;
        existing.commentaryProvider = msg.provider || 'gemini';
        renderBallFeed();
      }
      return;
    }

    if (msg.type === 'scorecard' && msg.match) {
      state.match = msg.match;
      // Keep match pills fresh
      const idx = state.matches.findIndex((m) => m.id === msg.match.id);
      if (idx >= 0) {
        state.matches[idx] = { ...state.matches[idx], score: msg.match.score, status: msg.match.status };
        renderMatchPills();
      }
      renderScoreboard();
      saveOfflineSnapshot();
      return;
    }

    if (msg.type === 'leaderboard') {
      state.leaderboard = msg.leaderboard || [];
      if (msg.scoredOver) {
        showToast(
          `Over ${msg.scoredOver.over} scored (${msg.scoredOver.actualRuns} runs · ${msg.scoredOver.actualBucket})!`,
          'info'
        );
        fetchMyPredictions();
      }
      renderPredictions();
      return;
    }

    if (msg.type === 'chat' && msg.message) {
      if (!state.chatMessages.some((m) => m.id === msg.message.id)) {
        state.chatMessages.push(msg.message);
        if (state.chatMessages.length > 100) state.chatMessages.shift();
        renderChat();
      }
      return;
    }

    if (msg.type === 'innings_summary' && msg.summary) {
      showToast(`Innings ${msg.innings} Summary ready: ${msg.summary.headline}`, 'info');
      if (state.match) {
        state.match.inningsSummaries = [
          ...(state.match.inningsSummaries || []).filter((s) => s.innings !== msg.innings),
          msg.summary,
        ].sort((a, b) => a.innings - b.innings);
        renderHighlights();
      }
      return;
    }

    if (msg.type === 'match_reset') {
      state.myPredictions = [];
      showToast(`New live match cycle #${msg.cycle} started!`, 'info');
      loadMatchData(state.activeMatchId);
    }
  }

  async function switchMatch(matchId) {
    if (matchId === state.activeMatchId) return;
    state.activeMatchId = matchId;
    state.lastSeq = 0;
    state.ballsBySeq.clear();
    state.askHistory = [];
    await loadMatchData(matchId);
    connectWs();
  }

  // ── UI Tabs & Navigation ─────────────────────────────────────────────
  function setLeftTab(tab) {
    state.leftTab = tab;
    document.querySelectorAll('[data-left-tab]').forEach((el) => {
      const active = el.dataset.leftTab === tab;
      el.classList.toggle('active', active);
      el.setAttribute('aria-selected', String(active));
    });
    ['feed', 'scorecard', 'highlights'].forEach((name) => {
      const panel = $(`panel-${name}`);
      panel.classList.toggle('hidden', name !== tab);
      panel.classList.toggle('active', name === tab);
    });
  }

  function setRightTab(tab) {
    state.rightTab = tab;
    document.querySelectorAll('[data-right-tab]').forEach((el) => {
      const active = el.dataset.rightTab === tab;
      el.classList.toggle('active', active);
      el.setAttribute('aria-selected', String(active));
    });
    ['predict', 'chat', 'ask'].forEach((name) => {
      const panel = $(`panel-${name}`);
      panel.classList.toggle('hidden', name !== tab);
      panel.classList.toggle('active', name === tab);
    });
  }

  function setMobileView(view) {
    state.mobileView = view;
    document.body.dataset.mobileView = view;
    document.querySelectorAll('.mnav-btn').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.mobileView === view);
    });
    if (['feed', 'scorecard', 'highlights'].includes(view)) {
      setLeftTab(view);
    } else {
      setRightTab(view);
    }
  }

  // ── Auth Dialog & Forms ──────────────────────────────────────────────
  function openAuthDialog(mode = 'login') {
    state.authMode = mode;
    document.querySelectorAll('[data-auth-mode]').forEach((el) => {
      el.classList.toggle('active', el.dataset.authMode === mode);
    });
    $('auth-name-field').classList.toggle('hidden', mode === 'login');
    $('demo-creds').classList.toggle('hidden', mode === 'signup');
    $('auth-error').textContent = '';
    $('auth-submit').textContent = mode === 'login' ? 'Log In' : 'Create Fan Account';
    $('auth-dialog').showModal();
  }

  async function handleAuthSubmit(e) {
    e.preventDefault();
    const email = $('auth-email').value.trim();
    const password = $('auth-password').value;
    const name = $('auth-name').value.trim();
    $('auth-error').textContent = '';

    try {
      const path = state.authMode === 'login' ? '/api/auth/login' : '/api/auth/signup';
      const body = state.authMode === 'login' ? { email, password } : { email, password, name };
      const res = await api(path, { method: 'POST', body: JSON.stringify(body) });
      saveAuth(res.token, res.user);
      $('auth-dialog').close();
      showToast(`Signed in as ${res.user.name} (${res.user.role})`, 'info');
    } catch (err) {
      $('auth-error').textContent = err.message || 'Authentication failed';
    }
  }

  async function handlePredictionClick(bucket) {
    const fb = $('predict-feedback');
    fb.className = 'feedback-msg';
    if (!state.token) {
      openAuthDialog('login');
      return;
    }
    const nextOver = state.match?.score?.nextOpenOver;
    if (!nextOver) {
      fb.className = 'feedback-msg error';
      fb.textContent = 'No open over available to predict right now.';
      return;
    }
    try {
      await api(`/api/matches/${encodeURIComponent(state.activeMatchId)}/predictions`, {
        method: 'POST',
        body: JSON.stringify({
          innings: state.match.currentInnings,
          over: nextOver,
          bucket,
        }),
      });
      fb.textContent = `Locked in "${bucket}" for Over ${nextOver}!`;
      await fetchMyPredictions();
    } catch (err) {
      fb.className = 'feedback-msg error';
      fb.textContent = err.message;
    }
  }

  async function handleChatSubmit(e) {
    e.preventDefault();
    const fb = $('chat-feedback');
    fb.className = 'feedback-msg';
    fb.textContent = '';

    if (!state.token) {
      openAuthDialog('login');
      return;
    }
    const input = $('chat-input');
    const text = input.value.trim();
    if (!text) return;

    try {
      const res = await api(`/api/matches/${encodeURIComponent(state.activeMatchId)}/chat`, {
        method: 'POST',
        body: JSON.stringify({ text }),
      });
      input.value = '';
      if (res.message && !state.chatMessages.some((m) => m.id === res.message.id)) {
        state.chatMessages.push(res.message);
        renderChat();
      }
    } catch (err) {
      fb.className = 'feedback-msg error';
      fb.textContent = err.message;
    }
  }

  async function submitQuestion(question) {
    const statusEl = $('ask-status');
    const q = question.trim();
    if (!q) return;
    statusEl.className = 'feedback-msg';
    statusEl.textContent = 'Checking stored match data…';

    try {
      const res = await api(`/api/matches/${encodeURIComponent(state.activeMatchId)}/ask`, {
        method: 'POST',
        body: JSON.stringify({ question: q }),
      });
      statusEl.textContent = '';
      state.askHistory.push({
        question: q,
        answer: res.answer,
        supported: Boolean(res.supported),
        provider: res.provider || 'grounded-engine',
      });
      renderAskThread();

      if (state.ttsEnabled && 'speechSynthesis' in window) {
        window.speechSynthesis.cancel();
        const utter = new SpeechSynthesisUtterance(res.answer);
        utter.rate = 1.04;
        window.speechSynthesis.speak(utter);
      }
    } catch (err) {
      statusEl.className = 'feedback-msg error';
      statusEl.textContent = err.message || 'Could not answer right now.';
    }
  }

  function setupVoiceAsk() {
    const voiceBtn = $('voice-btn');
    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRec) {
      voiceBtn.disabled = true;
      voiceBtn.title = 'Voice recognition is not supported in this browser';
      return;
    }

    let recognition = null;
    let listening = false;

    voiceBtn.addEventListener('click', () => {
      if (listening && recognition) {
        recognition.stop();
        return;
      }
      recognition = new SpeechRec();
      recognition.lang = 'en-IN';
      recognition.interimResults = false;
      recognition.maxAlternatives = 1;

      listening = true;
      voiceBtn.classList.add('listening');
      $('ask-status').textContent = 'Listening… ask your cricket question';

      recognition.onresult = (evt) => {
        const transcript = evt.results?.[0]?.[0]?.transcript || '';
        if (transcript) {
          $('ask-input').value = transcript;
          submitQuestion(transcript);
        }
      };
      recognition.onerror = (evt) => {
        $('ask-status').className = 'feedback-msg error';
        $('ask-status').textContent = `Voice error: ${evt.error}`;
      };
      recognition.onend = () => {
        listening = false;
        voiceBtn.classList.remove('listening');
      };
      recognition.start();
    });
  }

  async function handleAdminAction(action) {
    let payload = { action };
    if (action === 'six') payload = { action: 'step', batsmanRuns: 6, shotZone: 'long-on' };
    if (action === 'wicket') payload = { action: 'step', batsmanRuns: 0, wicket: true, wicketType: 'bowled' };
    try {
      await api(`/api/matches/${encodeURIComponent(state.activeMatchId)}/simulate`, {
        method: 'POST',
        body: JSON.stringify(payload),
      });
    } catch (err) {
      showToast(err.message, 'wicket');
    }
  }

  // ── Bootstrap ────────────────────────────────────────────────────────
  function registerServiceWorker() {
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('/sw.js').catch(() => {});
    }
  }

  function bindEvents() {
    document.querySelectorAll('[data-left-tab]').forEach((el) => {
      el.addEventListener('click', () => setLeftTab(el.dataset.leftTab));
    });
    document.querySelectorAll('[data-right-tab]').forEach((el) => {
      el.addEventListener('click', () => setRightTab(el.dataset.rightTab));
    });
    document.querySelectorAll('.mnav-btn').forEach((el) => {
      el.addEventListener('click', () => setMobileView(el.dataset.mobileView));
    });

    $('alerts-btn').addEventListener('click', toggleAlerts);
    $('auth-btn').addEventListener('click', () => {
      if (state.user) {
        saveAuth(null, null);
        showToast('Signed out', 'info');
      } else {
        openAuthDialog('login');
      }
    });
    $('auth-close').addEventListener('click', () => $('auth-dialog').close());
    $('auth-dialog').addEventListener('click', (e) => {
      if (e.target === $('auth-dialog')) $('auth-dialog').close();
    });
    document.querySelectorAll('[data-auth-mode]').forEach((el) => {
      el.addEventListener('click', () => openAuthDialog(el.dataset.authMode));
    });
    $('auth-form').addEventListener('submit', handleAuthSubmit);

    $('fill-fan-btn').addEventListener('click', () => {
      $('auth-email').value = 'fan@krikbuzz.live';
      $('auth-password').value = 'FanPass123!';
    });
    $('fill-admin-btn').addEventListener('click', () => {
      $('auth-email').value = 'admin@krikbuzz.live';
      $('auth-password').value = 'AdminPass123!';
    });

    document.querySelectorAll('.bucket-btn').forEach((btn) => {
      btn.addEventListener('click', () => handlePredictionClick(btn.dataset.bucket));
    });

    $('chat-form').addEventListener('submit', handleChatSubmit);

    $('ask-form').addEventListener('submit', (e) => {
      e.preventDefault();
      const input = $('ask-input');
      const q = input.value.trim();
      if (!q) return;
      input.value = '';
      submitQuestion(q);
    });

    document.querySelectorAll('[data-ask]').forEach((chip) => {
      chip.addEventListener('click', () => submitQuestion(chip.dataset.ask));
    });

    $('tts-toggle').addEventListener('click', () => {
      state.ttsEnabled = !state.ttsEnabled;
      $('tts-toggle').setAttribute('aria-pressed', String(state.ttsEnabled));
      $('tts-toggle').classList.toggle('btn-primary', state.ttsEnabled);
      $('tts-toggle').classList.toggle('btn-ghost', !state.ttsEnabled);
    });

    document.querySelectorAll('[data-sim]').forEach((btn) => {
      btn.addEventListener('click', () => handleAdminAction(btn.dataset.sim));
    });

    $('retry-btn').addEventListener('click', () => loadMatchData(state.activeMatchId));

    window.addEventListener('online', async () => {
      state.offline = false;
      updateOfflineBanner();
      await loadMatchData(state.activeMatchId);
      connectWs();
    });
    window.addEventListener('offline', () => {
      state.offline = true;
      updateOfflineBanner();
      closeWs();
    });

    setupVoiceAsk();
  }

  async function init() {
    document.body.dataset.mobileView = state.mobileView;
    loadAuth();
    renderAuthUi();
    bindEvents();
    registerServiceWorker();
    await loadMatchData(state.activeMatchId);
    connectWs();
  }

  document.addEventListener('DOMContentLoaded', init);
})();
