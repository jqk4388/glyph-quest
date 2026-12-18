/* 字形修复局：无预设答案、后台生成、原生字体阅读 */
(() => {
  const $ = (s) => document.querySelector(s);
  const PUNCT = new Set('，。、：；？！“”‘’（）【】《》—…·「」'.split(''));
  const S = {
    sid: null, st: null, settings: null, family: null, busy: false,
    repairCp: null, repairSignature: '', pollTimer: null, refReady: null,
    lastReady: null, lastReplaced: null, muted: localStorage.getItem('glq.muted') === '1',
    fontSize: Number(localStorage.getItem('glq.fontSize') || 22),
  };

  const api = async (path, body) => {
    const opt = body === undefined ? {} : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    };
    const response = await fetch(path, opt);
    let data = {};
    try { data = await response.json(); } catch (e) { /* 非 JSON 错误 */ }
    if (!response.ok) throw new Error(data.error || ('HTTP ' + response.status));
    return data;
  };

  let toastTimer = null;
  function toast(message, error = false) {
    if (error && audioCtx) sound('error');
    const el = $('#toast');
    el.textContent = message;
    el.className = 'toast show' + (error ? ' err' : '');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.className = 'toast'; }, 3000);
  }
  function loading(on, text) {
    $('#loading').hidden = !on;
    if (text) $('#loadingText').textContent = text;
  }
  function showScreen(id) {
    document.querySelectorAll('.screen').forEach((el) => el.classList.toggle('active', el.id === id));
  }
  async function loadFont(family, url) {
    const face = new FontFace(family, `url("${url}")`, { display: 'block' });
    await face.load();
    document.fonts.add(face);
  }
  function isCJK(cp) {
    return (cp >= 0x3400 && cp <= 0x4dbf) || (cp >= 0x4e00 && cp <= 0x9fff) ||
      (cp >= 0xf900 && cp <= 0xfaff);
  }

  /* -------------------------------------------------------------- 声音与动效 */
  const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  let audioCtx = null;
  function getAudio() {
    if (S.muted) return null;
    try {
      const Audio = window.AudioContext || window.webkitAudioContext;
      if (!Audio) return null;
      if (!audioCtx) audioCtx = new Audio();
      if (audioCtx.state === 'suspended') audioCtx.resume().catch(() => {});
      return audioCtx;
    } catch (e) { return null; }
  }
  function tone(ctx, freq, delay, duration, type, volume, endFreq) {
    const start = ctx.currentTime + delay;
    const oscillator = ctx.createOscillator();
    const gain = ctx.createGain();
    oscillator.type = type || 'sine';
    oscillator.frequency.setValueAtTime(freq, start);
    oscillator.frequency.exponentialRampToValueAtTime(endFreq || freq, start + duration);
    gain.gain.setValueAtTime(.0001, start);
    gain.gain.exponentialRampToValueAtTime(volume || .03, start + .012);
    gain.gain.exponentialRampToValueAtTime(.0001, start + duration);
    oscillator.connect(gain); gain.connect(ctx.destination);
    oscillator.start(start); oscillator.stop(start + duration + .03);
  }
  function sound(name) {
    const ctx = getAudio();
    if (!ctx) return;
    const patterns = {
      tap: [[440, 0, .075, 'triangle', .035, 720]],
      untap: [[390, 0, .08, 'triangle', .025, 250]],
      open: [[280, 0, .1, 'sine', .025, 440]],
      submit: [[180, 0, .16, 'sawtooth', .022, 420], [520, .09, .16, 'sine', .035, 780]],
      page: [[160, 0, .22, 'sine', .035, 520]],
      ready: [[523, 0, .24, 'sine', .04, 540], [659, .09, .25, 'sine', .04, 680], [784, .18, .34, 'sine', .045, 820]],
      apply: [[330, 0, .12, 'triangle', .035, 390], [494, .07, .18, 'triangle', .04, 540], [659, .14, .3, 'sine', .045, 720]],
      error: [[190, 0, .22, 'sawtooth', .03, 105]],
      pack: [[262, 0, .3, 'sine', .035, 270], [392, .1, .32, 'sine', .04, 410], [523, .2, .36, 'sine', .04, 550], [784, .32, .5, 'sine', .045, 840]],
    };
    (patterns[name] || []).forEach((args) => tone(ctx, ...args));
  }
  function motion(el, keyframes, options) {
    if (!reduceMotion && el && el.animate) el.animate(keyframes, options);
  }
  function updateSoundButton() {
    const button = $('#soundBtn');
    button.classList.toggle('muted', S.muted);
    button.title = S.muted ? '开启音效' : '关闭音效';
    button.setAttribute('aria-label', button.title);
  }

  /* ---------------------------------------------------------------- 设置 */
  function fillSettings(settings) {
    S.settings = settings;
    $('#setRepo').value = settings.zi2zi_repo || '';
    $('#setModelDir').value = settings.model_dir || '';
    $('#setStyleDir').value = settings.style_dir || '';
    $('#setDevice').value = settings.device || 'auto';
    $('#setAiEnabled').checked = !!settings.ai_enabled;
    $('#setAiProvider').value = settings.ai_provider || 'deepseek';
    $('#setAiBase').value = settings.ai_base_url || '';
    $('#setAiModel').value = settings.ai_model || '';
    fillAiModelOptions([settings.ai_model || ''], settings.ai_model || '');
    $('#setApiKey').value = '';
    $('#setApiKey').placeholder = settings.has_api_key ?
      `已保存 ${settings.ai_api_key_masked}；留空保持不变` : 'API Key；本地 LM Studio 可留空';
    $('#clearApiKey').checked = false;
    $('#setBaseFont').value = settings.base_font || '';
    $('#setRefFont').value = settings.ref_font || '';
    $('#setRefIndex').value = settings.ref_index || 0;
    fillFontStatus(!!settings.fonts_configured);
    fillCheckpointOptions($('#setCheckpoint'), settings.checkpoints || [], settings.checkpoint);
  }

  function fillFontStatus(configured) {
    const el = $('#fontStatus');
    if (!el) return;
    if (configured) {
      el.textContent = '✓ 字体已配置';
      el.style.color = '#2f7d4f';
    } else {
      el.textContent = '尚未配置字体，请填写后保存';
      el.style.color = '';
    }
  }

  function fillAiModelOptions(models, selected) {
    const select = $('#setAiModelSelect');
    select.innerHTML = '';
    const names = [...new Set(models.filter(Boolean))];
    if (selected && !names.includes(selected)) names.unshift(selected);
    if (!names.length) names.push('');
    for (const name of names) {
      const option = document.createElement('option');
      option.value = name;
      option.textContent = name || '点击“获取模型”读取';
      select.appendChild(option);
    }
    select.value = selected || '';
  }

  function fillCheckpointOptions(select, items, selected) {
    select.innerHTML = '';
    for (const item of items) {
      const option = document.createElement('option');
      option.value = item.path;
      option.textContent = item.label + ' · ' + item.name;
      select.appendChild(option);
    }
    if (selected && ![...select.options].some((o) => o.value === selected)) {
      const option = document.createElement('option');
      option.value = selected;
      option.textContent = selected.split(/[\\/]/).pop() + '（当前）';
      select.appendChild(option);
    }
    if (selected) select.value = selected;
  }

  async function openSettings() {
    if (!S.settings) {
      const data = await api('/api/settings');
      S.settings = data.settings;
    }
    fillSettings(S.settings);
    $('#settings').hidden = false;
  }

  function settingsBody() {
    return {
      zi2zi_repo: $('#setRepo').value.trim(), model_dir: $('#setModelDir').value.trim(),
      checkpoint: $('#setCheckpoint').value, style_dir: $('#setStyleDir').value.trim(),
      device: $('#setDevice').value, ai_enabled: $('#setAiEnabled').checked,
      ai_provider: $('#setAiProvider').value, ai_base_url: $('#setAiBase').value.trim(),
      ai_model: $('#setAiModel').value.trim(), api_key: $('#setApiKey').value,
      clear_api_key: $('#clearApiKey').checked,
      base_font: $('#setBaseFont').value.trim(), ref_font: $('#setRefFont').value.trim(),
      ref_index: parseInt($('#setRefIndex').value, 10) || 0,
    };
  }

  async function saveSettings(keepOpen = false) {
    await api('/api/settings', settingsBody());
    location.reload();
  }

  $('#introSettingsBtn').onclick = () => openSettings().catch((e) => toast(e.message, true));
  $('#soundBtn').onclick = () => {
    S.muted = !S.muted;
    localStorage.setItem('glq.muted', S.muted ? '1' : '0');
    updateSoundButton();
    if (!S.muted) sound('open');
  };
  $('#settingsBtn').onclick = () => openSettings().catch((e) => toast(e.message, true));
  $('#settingsClose').onclick = () => { $('#settings').hidden = true; };
  $('#saveSettingsBtn').onclick = async () => {
    try { await saveSettings(false); } catch (e) { toast('保存失败：' + e.message, true); }
  };
  $('#scanCkptBtn').onclick = async () => {
    try { await saveSettings(true); } catch (e) { toast('读取失败：' + e.message, true); }
  };
  $('#setAiProvider').onchange = () => {
    const provider = $('#setAiProvider').value;
    const preset = (S.settings.ai_presets || {})[provider];
    if (!preset) return;
    $('#setAiBase').value = preset.base_url || '';
    $('#setAiModel').value = preset.model || '';
    fillAiModelOptions([preset.model || ''], preset.model || '');
  };
  $('#setAiModelSelect').onchange = () => {
    if ($('#setAiModelSelect').value) $('#setAiModel').value = $('#setAiModelSelect').value;
  };
  $('#fetchModelsBtn').onclick = async () => {
    const status = $('#aiStatus');
    status.textContent = '正在读取 /models…';
    try {
      const data = await api('/api/ai/models', {
        ai_base_url: $('#setAiBase').value.trim(), api_key: $('#setApiKey').value,
      });
      const current = $('#setAiModel').value.trim();
      const selected = data.models.includes(current) ? current : (data.models[0] || '');
      fillAiModelOptions(data.models, selected);
      if (selected) $('#setAiModel').value = selected;
      status.textContent = data.models.length ? `发现 ${data.models.length} 个模型，已填入上方下拉列表。` : '接口正常，但没有返回模型。';
    } catch (e) {
      status.textContent = '获取失败：' + e.message;
    }
  };

  /* -------------------------------------------------------------- 开始与状态 */
  async function loadSaves() {
    const list = $('#saveList');
    try {
      const data = await api('/api/saves'); list.innerHTML = '';
      if (!data.saves.length) { list.textContent = '暂无存档。游戏中点击“保存存档”，其他设备即可在这里读取。'; return; }
      data.saves.forEach((save) => {
        const row = document.createElement('div'); row.className = 'save-row';
        const meta = document.createElement('div'); meta.className = 'save-meta';
        const name = document.createElement('b'); name.textContent = save.name;
        const detail = document.createElement('small');
        const time = new Date(save.saved_at * 1000).toLocaleString();
        detail.textContent = `${save.title} · 第 ${save.round} 篇 · 已替换 ${save.replaced} 字${save.book ? ' · ' + save.book : ''}\n${time}`;
        meta.append(name, detail);
        const open = document.createElement('button'); open.type = 'button'; open.textContent = '读取';
        open.onclick = () => openSavedGame(save.id);
        row.append(meta, open); list.appendChild(row);
      });
    } catch (e) { list.textContent = '存档读取失败：' + e.message; }
  }
  async function openSavedGame(sid) {
    loading(true, '正在读取服务器存档…');
    try {
      const data = await api('/api/save/open', { sid });
      localStorage.setItem('glq.lastSession', sid);
      await enterGame(data.state);
    } catch (e) { toast('读取存档失败：' + e.message, true); }
    finally { loading(false); }
  }
  $('#refreshSavesBtn').onclick = loadSaves;

  async function init() {
    updateSoundButton();
    $('#fontSize').value = S.fontSize;
    updateFontSize();
    try {
      const [meta, settings] = await Promise.all([api('/api/meta'), api('/api/settings')]);
      S.settings = settings.settings;
      $('#metaLine').textContent = `${meta.family} · ${meta.glyphs} 字形 · 每字 3 候选 · ` +
        (meta.ai_enabled ? 'AI 无限文章已开启' : '文章 AI 未开启时使用内置无限循环');
      if (meta.lan_url) {
        $('#phoneConnect').hidden = false;
        $('#phoneQr').src = '/api/qr.svg';
        $('#lanLink').href = meta.lan_url; $('#lanLink').textContent = meta.lan_url;
      }
      loadFont('InaBase', meta.font_url).catch(() => {});
      if (meta.ref_url) {
        S.refReady = loadFont('InaRef', meta.ref_url).catch(() => {
          $('#metaLine').textContent += ' · 思源对照加载失败';
        });
      }
    } catch (e) {
      $('#metaLine').textContent = '后端未连接：' + e.message;
    }
    loadSaves();
    const last = localStorage.getItem('glq.lastSession');
    if (last) {
      try {
        const data = await api('/api/session/' + last);
        if (data.state && !data.state.finished) {
          $('#resumeBtn').hidden = false;
          $('#resumeBtn').onclick = () => enterGame(data.state);
        }
      } catch (e) { /* 会话过期 */ }
    }
  }

  $('#startBtn').onclick = async () => {
    sound('open');
    loading(true, '正在铺开第一篇文章…');
    try {
      const data = await api('/api/session', {});
      localStorage.setItem('glq.lastSession', data.state.id);
      await enterGame(data.state);
    } catch (e) { toast('开局失败：' + e.message, true); }
    finally { loading(false); }
  };

  async function enterGame(state) {
    if (S.sid !== state.id) { S.lastReady = null; S.lastReplaced = null; }
    S.sid = state.id;
    S.st = state;
    loading(true, '正在加载原生字体…');
    try {
      await Promise.all([syncFont(state), S.refReady || Promise.resolve()]);
      renderArticle(state);
      applyState(state);
      showScreen('play');
      if (!S.pollTimer) S.pollTimer = setInterval(pollState, 2000);
    } catch (e) { toast('字体加载失败：' + e.message, true); }
    finally { loading(false); }
  }

  async function syncFont(state) {
    if (S.family === state.font_family) return;
    await loadFont(state.font_family, state.font_url);
    S.family = state.font_family;
    document.documentElement.style.setProperty('--round-font', `"${state.font_family}"`);
    $('#article').style.fontFamily = `"${state.font_family}", var(--serif)`;
  }

  function applyState(state) {
    const previousFamily = S.family;
    const previousReady = S.lastReady;
    const previousReplaced = S.lastReplaced;
    S.st = state;
    S.lastReady = state.ready_count;
    S.lastReplaced = state.replaced_count;
    $('#replacedN').textContent = state.replaced_count;
    $('#selectedN').textContent = state.selected.length;
    $('#prevArticleBtn').disabled = !state.has_previous;
    $('#prevArticleBtn').textContent = state.book ? '上一章' : '上一篇';
    $('#nextArticleBtn').textContent = state.book ? '下一章' : '下一篇';
    $('#tocBtn').hidden = !state.book;
    $('#submitBtn').disabled = !state.selected.length;
    if (previousReady !== null && state.ready_count > previousReady) {
      sound('ready');
      motion($('#queueBtn'), [{ transform: 'scale(1)' }, { transform: 'scale(1.12) rotate(-2deg)' }, { transform: 'scale(1)' }], { duration: 650, easing: 'ease-out' });
    }
    if (previousReplaced !== null && state.replaced_count > previousReplaced) {
      motion($('#replacedN'), [{ transform: 'scale(1)' }, { transform: 'scale(1.5)', color: '#b23a26' }, { transform: 'scale(1)' }], { duration: 520, easing: 'ease-out' });
    }
    const activeJobs = state.jobs.filter((j) => ['pending', 'generating'].includes(j.status));
    const activeDone = activeJobs.reduce((sum, j) => sum + (j.done || 0), 0);
    const activeTotal = activeJobs.reduce((sum, j) => sum + (j.total || 3), 0);
    $('#queueBtn').textContent = state.active_count ?
      `候选 ${state.ready_count} · 生成 ${activeDone}/${activeTotal}` :
      `候选 ${state.ready_count} · 生成 0`;
    $('#queueBtn').classList.toggle('has-ready', state.ready_count > 0);
    const progressJobs = state.jobs.filter((j) => ['pending', 'generating', 'ready'].includes(j.status));
    const progressDone = progressJobs.reduce((sum, j) => sum + (j.done || 0), 0);
    const progressTotal = progressJobs.reduce((sum, j) => sum + (j.total || 3), 0);
    $('#pbar').style.width = progressTotal ? `${Math.round(100 * progressDone / progressTotal)}%` : '0%';
    document.querySelectorAll('.ch[data-cp]').forEach((span) => {
      const cp = Number(span.dataset.cp);
      span.classList.toggle('hit', state.selected.includes(cp));
      const job = state.jobs.find((j) => j.cp === cp);
      span.classList.toggle('queued', !!job && ['pending', 'generating'].includes(job.status));
    });
    if (state.font_error) toast('工作字体更新失败：' + state.font_error, true);
    if (previousFamily !== state.font_family) syncFont(state).catch((e) => toast(e.message, true));
    if (!$('#repair').hidden && !S.busy) renderRepair();
  }

  function renderArticle(state) {
    S.st = state;
    $('#hudTitle').textContent = `第 ${state.round_index} 篇 · ${state.title}`;
    $('#articleSource').textContent = state.article_source === 'book' ?
      `电子书 ${state.book ? (state.book.position || state.book.cursor) + '/' + state.book.total + ' 段' : ''}` :
      (state.article_source === 'ai' ? 'AI 新文章' : '内置文章 · 可无限继续');
    const article = $('#article');
    article.innerHTML = '';
    const paragraph = document.createElement('p');
    const chars = [...state.text];
    for (let i = 0; i < chars.length; i++) {
      const ch = chars[i];
      if (ch === '\n') { paragraph.appendChild(document.createElement('br')); continue; }
      const group = [ch];
      while (i + 1 < chars.length && PUNCT.has(chars[i + 1])) group.push(chars[++i]);
      const unit = document.createElement('span'); unit.className = 'unit';
      group.forEach((c) => unit.appendChild(makeChar(c)));
      paragraph.appendChild(unit);
    }
    article.appendChild(paragraph);
    article.scrollTop = 0;
    motion(article, [
      { opacity: .25, transform: 'translateX(28px) rotateY(-4deg)' },
      { opacity: 1, transform: 'none' },
    ], { duration: 430, easing: 'cubic-bezier(.2,.8,.25,1)' });
    $('#scanHint').classList.remove('gone');
  }

  function makeChar(ch) {
    const cp = ch.codePointAt(0);
    const span = document.createElement('span');
    span.className = 'ch'; span.dataset.cp = cp;
    const inner = document.createElement('i'); inner.textContent = ch; span.appendChild(inner);
    const reference = document.createElement('small');
    reference.className = 'char-ref'; reference.textContent = ch;
    reference.setAttribute('aria-hidden', 'true'); span.appendChild(reference);
    if (!isCJK(cp)) span.classList.add('punct');
    else span.addEventListener('click', () => onCharTap(span, cp));
    return span;
  }

  async function onCharTap(span, cp) {
    if (!S.st) return;
    sound(S.st.selected.includes(cp) ? 'untap' : 'tap');
    const ripple = document.createElement('span'); ripple.className = 'ripple';
    span.appendChild(ripple); setTimeout(() => ripple.remove(), 600);
    $('#scanHint').classList.add('gone');
    span.classList.toggle('hit');
    try {
      const data = await api('/api/tap', { sid: S.sid, cp });
      if (data.error) throw new Error(data.error);
      applyState(data.state);
    } catch (e) { span.classList.toggle('hit'); toast(e.message, true); }
  }

  $('#submitBtn').onclick = async () => {
    if (!S.st.selected.length || S.busy) return;
    sound('submit');
    motion($('#submitBtn'), [{ transform: 'scale(1)' }, { transform: 'scale(.94)' }, { transform: 'scale(1.04)' }, { transform: 'scale(1)' }], { duration: 360 });
    S.busy = true;
    try {
      const data = await api('/api/submit', {
        sid: S.sid, cps: S.st.selected, checkpoint: S.settings.checkpoint,
      });
      if (data.error) throw new Error(data.error);
      applyState(data.state);
      toast(`已提交 ${data.submitted.length} 个字；可以继续阅读，后台会逐批生成`);
    } catch (e) { toast('提交失败：' + e.message, true); }
    finally { S.busy = false; }
  };

  $('#prevArticleBtn').onclick = async () => {
    if (!S.st.has_previous || S.busy) return;
    if (S.st.selected.length && !window.confirm('还有已标记但未发送的字，仍要返回上一篇吗？')) return;
    sound('page'); S.busy = true;
    try {
      const data = await api('/api/round/previous', { sid: S.sid });
      if (data.error) throw new Error(data.error);
      renderArticle(data.state); applyState(data.state);
    } catch (e) { toast('返回上一篇失败：' + e.message, true); }
    finally { S.busy = false; }
  };

  $('#nextArticleBtn').onclick = async () => {
    if (S.st.selected.length && !window.confirm('还有已标记但未发送的字，仍要翻到下一篇吗？')) return;
    sound('page');
    const readingBook = S.st.book && S.st.book.cursor < S.st.book.total;
    loading(true, S.st.has_next_round || readingBook ? '正在翻到下一节…' :
      (S.settings.ai_enabled ? '正在请求 AI 创作新文章…' : '正在换纸…'));
    try {
      const data = await api('/api/round/next', { sid: S.sid });
      renderArticle(data.state);
      applyState(data.state);
      if (data.state.article_error) toast('AI 文章失败，已用内置文章：' + data.state.article_error, true);
      if (data.state.ready_count) openRepair();
    } catch (e) { toast('翻页失败：' + e.message, true); }
    finally { loading(false); }
  };

  async function pollState() {
    if (!S.sid || S.busy || !$('#play').classList.contains('active')) return;
    try { const data = await api('/api/session/' + S.sid); applyState(data.state); }
    catch (e) { /* 短暂断线时保留当前页面 */ }
  }

  /* -------------------------------------------------------------- 电子书 */
  function bytesToBase64(bytes) {
    let binary = '';
    for (let i = 0; i < bytes.length; i += 0x8000) {
      binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    }
    return btoa(binary);
  }
  $('#bookBtn').onclick = () => {
    if (!S.sid || S.busy) return;
    if (S.st.selected.length && !window.confirm('打开电子书会替换当前文章，尚未发送的标记会清除，仍要继续吗？')) return;
    $('#bookFile').click();
  };
  async function uploadBook(file) {
    if (!/\.(txt|epub)$/i.test(file.name)) { toast('只支持 TXT 或 EPUB 电子书', true); return null; }
    if (file.size > 40 * 1024 * 1024) { toast('电子书不能超过 40 MB', true); return null; }
    S.busy = true; loading(true, '正在解析电子书章节…');
    try {
      const bytes = new Uint8Array(await file.arrayBuffer());
      const data = await api('/api/book', {
        sid: S.sid, filename: file.name, data: bytesToBase64(bytes),
      });
      if (data.error) throw new Error(data.error);
      return data.state;
    } catch (e) { toast('打开电子书失败：' + e.message, true); return null; }
    finally { S.busy = false; loading(false); }
  }
  $('#bookFile').onchange = async (event) => {
    const file = event.target.files[0]; event.target.value = '';
    if (!file) return;
    const state = await uploadBook(file);
    if (state) {
      renderArticle(state); applyState(state);
      toast(`已打开《${state.book.title}》，共 ${state.book.total} 个阅读片段`);
    }
  };

  $('#homeBookBtn').onclick = () => { if (!S.busy) $('#homeBookFile').click(); };
  $('#homeBookFile').onchange = async (event) => {
    const file = event.target.files[0]; event.target.value = '';
    if (!file) return;
    if (!/\.epub$/i.test(file.name)) { toast('首页入口只接受 EPUB 电子书', true); return; }
    loading(true, '正在创建电子书存档…');
    try {
      const session = await api('/api/session', {});
      S.sid = session.state.id; S.st = session.state;
      const state = await uploadBook(file);
      if (!state) return;
      const saved = await api('/api/save', { sid: S.sid, name: state.book.title });
      localStorage.setItem('glq.lastSession', S.sid);
      await enterGame(saved.state);
      toast(`已打开《${state.book.title}》，共 ${state.book.total} 个阅读片段`);
    } catch (e) { toast('首页打开 EPUB 失败：' + e.message, true); }
    finally { loading(false); }
  };

  async function jumpToChapter(index) {
    if (S.busy) return;
    sound('page'); S.busy = true;
    try {
      const data = await api('/api/book/chapter', { sid: S.sid, index });
      if (data.error) throw new Error(data.error);
      $('#bookToc').hidden = true;
      renderArticle(data.state); applyState(data.state);
    } catch (e) { toast('章节跳转失败：' + e.message, true); }
    finally { S.busy = false; }
  }
  $('#tocBtn').onclick = async () => {
    if (!S.st.book) return;
    sound('open'); $('#bookToc').hidden = false;
    const list = $('#tocList'); list.textContent = '正在读取目录…';
    try {
      const data = await api('/api/book/toc?sid=' + encodeURIComponent(S.sid));
      $('#tocTitle').textContent = data.title; list.innerHTML = '';
      data.chapters.forEach((chapter) => {
        const button = document.createElement('button'); button.type = 'button';
        button.className = 'toc-row' + (chapter.current ? ' current' : '');
        if (chapter.current) button.setAttribute('aria-current', 'true');
        const number = document.createElement('span'); number.textContent = String(chapter.index + 1).padStart(3, '0');
        const title = document.createElement('b'); title.textContent = chapter.title;
        button.append(number, title); button.onclick = () => jumpToChapter(chapter.index);
        list.appendChild(button);
      });
      requestAnimationFrame(() => list.querySelector('.current')?.scrollIntoView({ block: 'center' }));
    } catch (e) { list.textContent = '目录读取失败：' + e.message; }
  };
  $('#tocClose').onclick = () => { $('#bookToc').hidden = true; };

  /* -------------------------------------------------------------- 候选与重试 */
  function statusLabel(status) {
    return ({ pending: '排队中', generating: '生成中', ready: '候选就绪',
      applied: '已采用', error: '失败，可重试' })[status] || status;
  }

  function openRepair(cp = null) {
    sound('open');
    S.repairCp = cp;
    S.repairSignature = '';
    $('#repair').hidden = false;
    renderRepair();
  }
  $('#queueBtn').onclick = () => openRepair();
  $('#repairBtn').onclick = () => openRepair();
  $('#repairClose').onclick = () => { $('#repair').hidden = true; S.repairCp = null; };

  function renderRepair() {
    if (!S.st) return;
    const jobs = S.st.jobs;
    const ready = jobs.filter((j) => j.status === 'ready');
    $('#repairCount').textContent = `${ready.length} 个就绪`;
    renderJobList(jobs);
    if (!ready.length) {
      $('#repairBody').hidden = true;
      S.repairSignature = 'empty';
      return;
    }
    let job = ready.find((j) => j.cp === S.repairCp) || ready[0];
    S.repairCp = job.cp;
    const signature = `${job.cp}:${job.attempt}:${job.candidates.map((c) => c.id).join(',')}`;
    $('#repairBody').hidden = false;
    if (signature === S.repairSignature) return;
    S.repairSignature = signature;
    $('#repairChar').textContent = job.char;
    $('#repairCp').textContent = 'U+' + job.cp.toString(16).toUpperCase().padStart(4, '0') + ` · 第 ${job.attempt} 批`;
    $('#repairBroken').textContent = job.char;
    fillCheckpointOptions($('#repairModel'), S.settings.checkpoints || [], job.checkpoint);
    const grid = $('#candGrid'); grid.innerHTML = '';
    job.candidates.forEach((candidate) => {
      const button = document.createElement('button');
      button.className = 'cand'; button.type = 'button'; button.title = '采用 ' + candidate.note;
      const img = new Image(); img.src = candidate.url; img.alt = job.char; button.appendChild(img);
      const label = document.createElement('span'); label.className = 'cand-label';
      label.textContent = candidate.note || '采用'; button.appendChild(label);
      button.onclick = () => chooseCandidate(job.cp, candidate.id, button);
      grid.appendChild(button);
    });
    $('#repairHint').textContent = '点击一张即采用；系统不会宣称哪张是标准答案。';
  }

  function renderJobList(jobs) {
    const list = $('#jobList'); list.innerHTML = '';
    if (!jobs.length) {
      list.textContent = '队列还是空的。先在文章里标记可疑字，再统一发送。';
      return;
    }
    [...jobs].reverse().forEach((job) => {
      const row = document.createElement('div'); row.className = 'job-row ' + job.status;
      const char = document.createElement('b'); char.textContent = job.char; row.appendChild(char);
      const info = document.createElement('span');
      const progress = job.status === 'generating' ? ` ${job.done || 0}/${job.total || 3}` : '';
      info.textContent = `${job.phase || statusLabel(job.status)}${progress} · ${job.model || '未选模型'} · 第 ${job.attempt} 批`;
      row.appendChild(info);
      if (job.status === 'generating') {
        const meter = document.createElement('progress');
        meter.className = 'job-progress';
        meter.max = job.total || 3;
        meter.value = job.done || 0;
        row.appendChild(meter);
      }
      if (job.status === 'ready') {
        const button = document.createElement('button'); button.textContent = '查看';
        button.onclick = () => { S.repairCp = job.cp; S.repairSignature = ''; renderRepair(); };
        row.appendChild(button);
      } else if (job.status === 'applied') {
        const button = document.createElement('button'); button.textContent = '撤销';
        button.onclick = () => undoCandidate(job.cp);
        row.appendChild(button);
      } else if (job.status === 'error') {
        const button = document.createElement('button'); button.textContent = '重试';
        button.onclick = () => retryJob(job.cp, job.checkpoint);
        row.appendChild(button);
        row.title = job.error;
      }
      list.appendChild(row);
    });
  }

  async function chooseCandidate(cp, candidate, button) {
    if (S.busy) return;
    sound('apply');
    if (button) button.classList.add('picked');
    S.busy = true;
    try {
      const data = await api('/api/pick', { sid: S.sid, cp, cand: candidate });
      if (data.error) throw new Error(data.error);
      S.repairCp = null; S.repairSignature = '';
      applyState(data.state);
      toast('已采用；工作字体正在后台更新，正文不会叠加图片');
    } catch (e) {
      if (button) button.classList.remove('picked');
      toast('采用失败：' + e.message, true);
    }
    finally { S.busy = false; renderRepair(); }
  }

  async function undoCandidate(cp) {
    if (S.busy) return;
    sound('untap'); S.busy = true;
    try {
      const data = await api('/api/unpick', { sid: S.sid, cp });
      if (data.error) throw new Error(data.error);
      S.repairCp = cp; S.repairSignature = '';
      applyState(data.state);
      toast('已撤销采用，原字体轮廓正在恢复；可重新选择候选');
    } catch (e) { toast('撤销失败：' + e.message, true); }
    finally { S.busy = false; renderRepair(); }
  }

  async function retryJob(cp, checkpoint) {
    if (S.busy) return;
    sound('submit');
    S.busy = true;
    try {
      const data = await api('/api/requeue', { sid: S.sid, cp, checkpoint });
      if (data.error) throw new Error(data.error);
      S.repairCp = null; S.repairSignature = '';
      applyState(data.state);
      toast('已重新插入下一批，将使用新 seed 生成');
    } catch (e) { toast('重排失败：' + e.message, true); }
    finally { S.busy = false; renderRepair(); }
  }

  $('#regenerateBtn').onclick = () => {
    if (S.repairCp) retryJob(S.repairCp, $('#repairModel').value);
  };
  $('#wrongBtn').onclick = () => {
    if (S.repairCp) retryJob(S.repairCp, $('#repairModel').value);
  };

  /* -------------------------------------------------------------- 字号与退出 */
  function updateFontSize() {
    S.fontSize = Number($('#fontSize').value);
    document.documentElement.style.setProperty('--reader-size', S.fontSize + 'px');
    $('#fontSizeValue').textContent = S.fontSize + 'px';
    localStorage.setItem('glq.fontSize', S.fontSize);
  }
  $('#fontSize').oninput = updateFontSize;

  $('#exitBtn').onclick = () => {
    $('#exitSummary').textContent = `已采用 ${S.st.replaced_count} 个字形；仍有 ${S.st.active_count} 个在排队或生成。` +
      '只退出会保留服务器存档；只有选择导出才会生成新字体。';
    $('#exitConfirm').hidden = false;
  };
  $('#saveBtn').onclick = async () => {
    if (!S.sid || S.busy) return;
    const name = window.prompt('存档名称（手机与电脑均可读取）', S.st.save_name || S.st.title);
    if (name === null) return;
    S.busy = true;
    try {
      const data = await api('/api/save', { sid: S.sid, name });
      if (data.error) throw new Error(data.error);
      applyState(data.state); toast('已保存到服务器，可在其他设备的首页读取');
    } catch (e) { toast('存档失败：' + e.message, true); }
    finally { S.busy = false; }
  };
  $('#cancelExitBtn').onclick = () => { $('#exitConfirm').hidden = true; };
  $('#quitOnlyBtn').onclick = async () => {
    $('#exitConfirm').hidden = true; loading(true, '正在保存进度并退出…');
    try {
      await api('/api/quit', { sid: S.sid });
      localStorage.removeItem('glq.lastSession'); S.sid = null;
      showScreen('intro'); await loadSaves();
      toast('已退出，未导出字体；进度已保留在服务器存档');
    } catch (e) { toast('退出失败：' + e.message, true); }
    finally { loading(false); }
  };
  $('#confirmExitBtn').onclick = async () => {
    $('#exitConfirm').hidden = true;
    loading(true, '正在合并 CFF 轮廓并写入日期字体名…');
    try {
      const data = await api('/api/package', { sid: S.sid });
      if (data.error) {
        if (data.error.includes('还没有采用')) showFinal(S.st, null, data.error);
        else toast('打包失败：' + data.error, true);
      } else {
        showFinal(data.state, data.packed);
      }
    } catch (e) { toast('打包失败：' + e.message, true); }
    finally { loading(false); }
  };

  function showFinal(state, packed, message = '') {
    const elapsed = state.elapsed || 0;
    const mm = String(Math.floor(elapsed / 60)).padStart(2, '0');
    const ss = String(elapsed % 60).padStart(2, '0');
    $('#finalStats').innerHTML = '';
    const stats = [[state.round_index, '阅读篇数'], [state.replaced_count, '采用字形'], [`${mm}:${ss}`, '游戏用时']];
    stats.forEach(([value, label]) => {
      const box = document.createElement('div');
      const b = document.createElement('b'); b.textContent = value;
      const span = document.createElement('span'); span.textContent = label;
      box.append(b, span); $('#finalStats').appendChild(box);
    });
    $('#packResult').hidden = !packed;
    $('#packResult').innerHTML = '';
    if (packed) {
      sound('pack');
      const text = document.createElement('div');
      text.textContent = `已合并 ${packed.replaced} 个字形。内部家族名：${packed.family}`;
      const link = document.createElement('a'); link.className = 'file'; link.href = packed.url;
      link.textContent = packed.file; $('#packResult').append(text, link);
      $('#finalLede').textContent = '日期时间已写入文件名和内部家族名，不会覆盖安装旧字体。';
    } else {
      $('#finalLede').textContent = message || '本局没有需要打包的字形。';
    }
    localStorage.removeItem('glq.lastSession');
    showScreen('final');
  }
  $('#againBtn').onclick = () => location.reload();

  init();
})();
