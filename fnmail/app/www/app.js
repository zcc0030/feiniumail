/* 肥牛邮箱（FeiniuMail）· 前端逻辑（原生 JavaScript，无第三方依赖） */
'use strict';

/* ===================================================================== 基础 */

var TOKEN_KEY = 'fnmail_token';

var state = {
  token: localStorage.getItem(TOKEN_KEY) || '',
  boot: null,
  view: 'mail',
  target: { accountId: null, kind: 'inbox', folderId: null },
  filter: 'all',
  query: '',
  page: 1,
  list: null,
  selection: {},
  current: null,
  allowImages: false,
  bodyFrame: null,
  compose: null,
  refreshPending: false,
  syncTimer: null,
  refreshTimer: null,
  mailSig: '',      // 邮箱指纹：后台刷新时用来判断有没有任何变化
  mailTotal: 0,     // 收件箱里的邮件总数
  mailLatestId: null // 收件箱最新邮件 ID：精准识别新到达的未读邮件，避免同步历史已读信时误报
};

function $(sel, root) { return (root || document).querySelector(sel); }
function $$(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }

function esc(value) {
  return String(value === null || value === undefined ? '' : value)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function pad2(n) { return (n < 10 ? '0' : '') + n; }

function fmtDate(ts) {
  if (!ts) return '';
  var d = new Date(ts * 1000), now = new Date();
  if (d.toDateString() === now.toDateString()) return pad2(d.getHours()) + ':' + pad2(d.getMinutes());
  if (d.getFullYear() === now.getFullYear()) return (d.getMonth() + 1) + '-' + pad2(d.getDate());
  return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate());
}

function fmtFull(ts) {
  if (!ts) return '';
  var d = new Date(ts * 1000);
  return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' +
    pad2(d.getHours()) + ':' + pad2(d.getMinutes());
}

function fmtSize(bytes) {
  bytes = Number(bytes) || 0;
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
  return (bytes / 1024 / 1024).toFixed(2) + ' MB';
}

function fmtCompactSize(bytes) {
  bytes = Number(bytes) || 0;
  if (bytes < 1024) return bytes + 'B';
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(bytes < 10 * 1024 ? 1 : 0) + 'K';
  return (bytes / 1024 / 1024).toFixed(1) + 'M';
}

function dateBucketLabel(ts) {
  if (!ts) return '更早';
  var d = new Date(ts * 1000);
  var now = new Date();
  var startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  var startDay = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  var diffDays = Math.round((startToday - startDay) / 86400000);
  if (diffDays === 0) return '今天';
  if (diffDays === 1) return '昨天';
  if (diffDays > 1 && diffDays < 7) return '本周';
  return '更早';
}

function fileBadgeFor(name) {
  if (typeof window !== 'undefined' && window.FnmailPreview && typeof window.FnmailPreview.badgeForName === 'function') {
    return window.FnmailPreview.badgeForName(name);
  }
  var text = String(name || '');
  var dot = text.lastIndexOf('.');
  var ext = dot < 0 ? '' : text.slice(dot + 1).toLowerCase();
  if (/^(xls|xlsx|xlsm|xlsb|ods|csv|tsv)$/.test(ext)) return { cls: 'is-sheet', text: 'X' };
  if (/^(doc|docx|docm|dot|dotx|rtf|odt)$/.test(ext)) return { cls: 'is-doc', text: 'W' };
  if (/^(ppt|pptx|pptm|pot|potx|ppsx|odp)$/.test(ext)) return { cls: 'is-ppt', text: 'P' };
  if (ext === 'pdf') return { cls: 'is-pdf', text: 'PDF' };
  if (/^(png|jpg|jpeg|gif|bmp|webp|avif|svg|ico)$/.test(ext)) return { cls: 'is-image', text: 'IMG' };
  if (/^(mp3|wav|ogg|flac|m4a|aac|mp4|webm|ogv|mov)$/.test(ext)) return { cls: 'is-media', text: 'AV' };
  if (/^(txt|log|md|json|xml|yml|yaml|ini|csv|html|htm|py|js|css|sh)$/.test(ext)) return { cls: 'is-text', text: 'TXT' };
  if (/^(zip|rar|7z|tar|gz)$/.test(ext)) return { cls: 'is-text', text: 'ZIP' };
  return { cls: 'is-file', text: ext ? ext.slice(0, 4).toUpperCase() : 'FILE' };
}

function addrText(item) {
  if (!item) return '';
  if (typeof item === 'string') return item;
  if (item.name && item.addr) {
    var display = String(item.name);
    if (/[,;，；<>"]/.test(display)) {
      display = '"' + display.replace(/\\/g, '\\\\').replace(/"/g, '\\"') + '"';
    }
    return display + ' <' + item.addr + '>';
  }
  return item.name || item.addr || '';
}

function extractAddrEmail(item) {
  if (!item) return '';
  if (typeof item === 'object') return String(item.addr || '').trim().toLowerCase();
  var text = String(item).trim();
  var m = text.match(/<([^<>]+)>/);
  if (m && m[1]) return m[1].trim().toLowerCase();
  return text.toLowerCase();
}

function addrList(list) {
  if (!list || !list.length) return '';
  return list.map(addrText).join(', ');
}

function firstAddr(list) {
  if (!list || !list.length) return '';
  return list[0].addr || '';
}

function parseAddressInput(text) {
  if (!text) return [];
  // 识别双引号与尖括号：避免将 "Last, First" <user@domain.com> 从逗号处截断。
  var raw = String(text);
  var out = [];
  var buf = '';
  var inQuote = false;
  var angleDepth = 0;
  for (var i = 0; i < raw.length; i++) {
    var ch = raw.charAt(i);
    if (inQuote) {
      buf += ch;
      if (ch === '\\' && i + 1 < raw.length) {
        buf += raw.charAt(++i);
      } else if (ch === '"') {
        inQuote = false;
      }
      continue;
    }
    if (ch === '"') {
      inQuote = true;
      buf += ch;
      continue;
    }
    if (ch === '<') {
      angleDepth++;
      buf += ch;
      continue;
    }
    if (ch === '>' && angleDepth > 0) {
      angleDepth--;
      buf += ch;
      continue;
    }
    if (angleDepth === 0 && (ch === ',' || ch === ';' || ch === '，' || ch === '；' || ch === '\r' || ch === '\n')) {
      var trimmed = buf.trim();
      if (trimmed) out.push(trimmed);
      buf = '';
      continue;
    }
    buf += ch;
  }
  if (buf.trim()) out.push(buf.trim());
  return out;
}

var FOLDER_ICONS = {
  inbox: '📥', drafts: '📝', sent: '📤', junk: '🚫', trash: '🗑', archive: '🗄', custom: '📁'
};

/* ===================================================================== API */

function api(path, options) {
  options = options || {};
  var url = new URL(path, location.origin);
  if (options.params) {
    Object.keys(options.params).forEach(function (key) {
      var value = options.params[key];
      if (value === undefined || value === null || value === '') return;
      url.searchParams.set(key, value);
    });
  }
  var headers = { 'X-Requested-With': 'FeiniuMail' };
  if (state.token) headers['Authorization'] = 'Bearer ' + state.token;
  var body;
  if (options.body !== undefined && options.body !== null) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(options.body);
  }
  return fetch(url.toString(), { method: options.method || 'GET', headers: headers, body: body })
    .then(function (res) {
      return res.text().then(function (text) {
        var data = {};
        if (text) { try { data = JSON.parse(text); } catch (e) { data = { error: text.slice(0, 300) }; } }
        if (!res.ok) {
          if (res.status === 401 || res.status === 428) handleUnauthorized(data.error, res.status);
          var err = new Error(data.error || ('请求失败（' + res.status + '）'));
          err.status = res.status;
          throw err;
        }
        return data;
      });
    });
}

function handleUnauthorized(message, status) {
  state.token = '';
  localStorage.removeItem(TOKEN_KEY);
  stopTimers();
  showSplash(status === 428 ? 'setup' : 'login', message || '');
}

function toast(message, kind) {
  var root = $('#toastRoot');
  if (!root) return;
  var el = document.createElement('div');
  el.className = 'toast ' + (kind || '');
  el.textContent = message;
  root.appendChild(el);
  setTimeout(function () {
    el.style.opacity = '0';
    setTimeout(function () { el.remove(); }, 250);
  }, kind === 'err' ? 5200 : 2600);
}

/* ===================================================================== 弹层 */

var modalStack = [];

function openModal(html, options) {
  options = options || {};
  var root = $('#modalRoot');
  if (!root) return null;
  var layer = document.createElement('div');
  layer.className = 'modal-layer';
  var wrapper = document.createElement('div');
  wrapper.className = 'modal' + (options.wide ? ' wide' : '') + (options.cls ? ' ' + options.cls : '');
  wrapper.innerHTML = html;
  layer.appendChild(wrapper);
  // 追加新的一层而不是替换：写信时再打开通讯录选择等场景需要保留下层弹窗。
  root.appendChild(layer);
  root.classList.remove('hidden');
  modalStack.push({ layer: layer, wrapper: wrapper, options: options });
  // 弹窗只在点击「关闭 / 取消」按钮时关闭：点击遮罩空白处不关闭，避免误触丢失已填内容。
  if (options.onMount) options.onMount(wrapper);
  return wrapper;
}

function requestCloseModal() {
  if (!modalStack.length) return;
  var top = modalStack[modalStack.length - 1];
  if (top && top.options && typeof top.options.beforeClose === 'function') {
    var allow = top.options.beforeClose(function () { closeModal(); });
    if (allow === false) return;
  }
  closeModal();
}

function closeModal() {
  var top = modalStack.pop();
  if (top && top.layer && top.layer.parentNode) top.layer.parentNode.removeChild(top.layer);
  // 预览弹层要借这个回调释放 Worker、ObjectURL 之类的资源。
  if (top && top.options && typeof top.options.onClose === 'function') {
    try { top.options.onClose(); } catch (e) { /* 关闭过程的异常不影响界面 */ }
  }
  if (!modalStack.length) {
    var mr = $('#modalRoot');
    if (mr) {
      mr.classList.add('hidden');
      mr.innerHTML = '';
    }
  }
}

function closeAllModals() {
  while (modalStack.length) closeModal();
}

function modalHeader(title, extra) {
  return '<div class="modal-head"><h3>' + esc(title) + '</h3>' +
    (extra || '') + '<div class="spacer"></div>' +
    '<button class="btn ghost small" data-act="close-modal">关闭</button></div>';
}

/* ===================================================================== 多标签工作区 */

var workTabs = [];
var activeTabId = '';
var tabSeq = 0;

function initWorkTabs() {
  resetAllWorkTabs();
}

function getWorkTab(id) {
  for (var i = 0; i < workTabs.length; i++) {
    if (workTabs[i].id === id) return workTabs[i];
  }
  return null;
}

function findWorkTabByKey(key) {
  if (!key) return null;
  for (var i = 0; i < workTabs.length; i++) {
    if (workTabs[i].key === key) return workTabs[i];
  }
  return null;
}

function renderTabBar() {
  var bar = $('#tabBar');
  var emptyEl = $('#emptyWorkspace');
  if (!workTabs.length) {
    if (bar) {
      bar.innerHTML = '';
      bar.classList.add('hidden');
    }
    if (emptyEl) emptyEl.classList.remove('hidden');
    return;
  }
  if (bar) bar.classList.remove('hidden');
  if (emptyEl) emptyEl.classList.add('hidden');
  if (!bar) return;

  var unreadTotal = (state.boot && state.boot.unread && state.boot.unread.total) || 0;
  var stripHtml = workTabs.map(function (tab) {
    var active = tab.id === activeTabId ? ' is-active' : '';
    var badge = (tab.id === 'mail' && unreadTotal > 0)
      ? '<span class="tab-badge">' + unreadTotal + '</span>'
      : '';
    var dirty = tab.dirty
      ? '<span class="tab-dirty" title="有未保存的内容"></span>'
      : '';
    var tooltip = tab.tooltip || tab.title || '未命名';
    var closeBtn = '<button type="button" class="tab-close" data-tab-close="' + esc(tab.id) + '" title="关闭标签页">×</button>';
    return '<div class="work-tab' + active + '" role="tab" data-tab-id="' + esc(tab.id) + '" title="' + esc(tooltip) + '">' +
      '<span class="tab-ico">' + (tab.icon || '📄') + '</span>' +
      '<span class="tab-title">' + esc(tab.title || '未命名') + '</span>' +
      dirty + badge + closeBtn +
      '</div>';
  }).join('');

  var actionsHtml = workTabs.length >= 2
    ? '<div class="tab-actions"><button type="button" class="tab-act-btn" data-tab-act="close-others" title="关闭其余已打开的标签页">关闭其他</button></div>'
    : '';

  bar.innerHTML = '<div class="tab-strip">' + stripHtml + '</div>' + actionsHtml;
  var activeNode = bar.querySelector('.work-tab.is-active');
  if (activeNode && typeof activeNode.scrollIntoView === 'function') {
    try { activeNode.scrollIntoView({ block: 'nearest', inline: 'nearest' }); } catch (e) { }
  }
}

function closeAllDropdowns() {
  $$('.dd-wrap.is-open').forEach(function (node) {
    node.classList.remove('is-open');
  });
}

function renderHeaderStatus() {
  var switchLabel = $('#accountSwitchLabel');
  var switchMenu = $('#accountSwitchMenu');
  var boot = state.boot;
  var unread = (boot && boot.unread) || { total: 0, per_account: {} };
  var accounts = (boot && boot.accounts) || [];

  if (switchLabel) {
    if (state.target.accountId !== null) {
      var curAcc = accounts.filter(function (a) { return a.id === state.target.accountId; })[0];
      if (curAcc) {
        var cnt = (unread.per_account || {})[curAcc.id] || 0;
        switchLabel.textContent = (curAcc.email || curAcc.name || '账号') + (cnt ? ' (' + cnt + ')' : '');
      } else {
        switchLabel.textContent = '聚合收件箱' + (unread.total ? ' (' + unread.total + ')' : '');
      }
    } else {
      switchLabel.textContent = '聚合收件箱' + (unread.total ? ' (' + unread.total + ')' : '');
    }
  }
  if (switchMenu) {
    var html = '<button type="button" class="dd-item" data-switch-kind="inbox">' +
      '<span>📬</span><span class="dd-label">聚合收件箱</span>' +
      (unread.total ? '<span class="dd-count">' + unread.total + '</span>' : '') +
      '</button>';
    if (accounts.length) {
      html += '<div class="dd-sep"></div>';
      accounts.forEach(function (a) {
        var ac = (unread.per_account || {})[a.id] || 0;
        html += '<button type="button" class="dd-item" data-switch-account="' + a.id + '">' +
          '<span>✉️</span><span class="dd-label" title="' + esc(a.email || a.name) + '">' + esc(a.email || a.name) + '</span>' +
          (ac ? '<span class="dd-count">' + ac + '</span>' : '') +
          '</button>';
      });
    }
    html += '<div class="dd-sep"></div>' +
      '<button type="button" class="dd-item" data-switch-act="accounts"><span>⚙️</span><span class="dd-label">账号设置</span></button>' +
      '<button type="button" class="dd-item" data-switch-act="add-account"><span>＋</span><span class="dd-label">添加新邮箱账号</span></button>';
    switchMenu.innerHTML = html;
  }

  var notifyBtn = $('#btnNotifyTop');
  if (notifyBtn) {
    notifyBtn.textContent = notifyOn() ? '🔔' : '🔕';
    notifyBtn.title = notifyLabel();
  }

  var gsInput = $('#globalSearchInput');
  var gsClear = $('#globalSearchClear');
  if (gsInput && gsInput.value !== (state.query || '')) {
    if (document.activeElement !== gsInput) gsInput.value = state.query || '';
  }
  if (gsClear) gsClear.classList.toggle('hidden', !(state.query || (gsInput && gsInput.value)));
}

function syncViewButtonsAndSidebar() {
  var current = getWorkTab(activeTabId);
  var v = (current && current.viewName) || '';
  state.view = v || (workTabs.length ? 'tab' : '');
  $$('.view-btn').forEach(function (btn) {
    btn.classList.toggle('is-active', !!v && btn.dataset.view === v);
  });
  var showMailSidebar = !current || current.id === 'mail' ||
    !!(current.key && current.key.indexOf('mail-read:') === 0);
  if (document.body && document.body.classList && typeof document.body.classList.toggle === 'function') {
    document.body.classList.toggle('full-workspace', !showMailSidebar);
  }
  renderHeaderStatus();
  renderSidebar();
}

function activateWorkTab(id) {
  var tab = getWorkTab(id);
  if (!tab) return;
  activeTabId = id;
  workTabs.forEach(function (item) {
    if (!item.panel) return;
    var isAct = item.id === id;
    item.panel.classList.toggle('is-active', isAct);
    item.panel.hidden = !isAct;
    if (item.panel.style) item.panel.style.display = isAct ? '' : 'none';
    if (typeof item.panel.setAttribute === 'function') {
      item.panel.setAttribute('aria-hidden', isAct ? 'false' : 'true');
    }
  });
  syncViewButtonsAndSidebar();
  renderTabBar();
  if (tab.options && typeof tab.options.onActivate === 'function') {
    try { tab.options.onActivate(tab.panel, tab.id); } catch (e) { }
  }
}

function openWorkTab(options) {
  options = options || {};
  if (options.key) {
    var existing = findWorkTabByKey(options.key);
    if (existing) {
      if (!options.background) activateWorkTab(existing.id);
      else renderTabBar();
      return { id: existing.id, panel: existing.panel, reused: true };
    }
  }
  var id = options.id || ('tab_' + (++tabSeq));
  var panelsRoot = $('#tabPanels');
  var panel = document.createElement('div');
  panel.className = 'tab-panel' + (options.cls ? ' ' + options.cls : '');
  panel.hidden = true;
  if (panel.style) panel.style.display = 'none';
  if (typeof panel.setAttribute === 'function') {
    panel.setAttribute('data-tab-panel', id);
    panel.setAttribute('aria-hidden', 'true');
  }
  panel.innerHTML = options.html || '';
  if (panelsRoot) panelsRoot.appendChild(panel);

  panel.addEventListener('click', function (event) {
    if (event.target.closest('[data-tab-close-self]')) {
      requestCloseWorkTab(id);
    }
  });

  var entry = {
    id: id,
    key: options.key || '',
    viewName: options.viewName || '',
    icon: options.icon || '📄',
    title: options.title || '新标签页',
    tooltip: options.tooltip || '',
    folderId: options.folderId || null,
    dirty: false,
    panel: panel,
    options: options
  };
  workTabs.push(entry);
  if (options.background && activeTabId && getWorkTab(activeTabId)) {
    renderTabBar();
  } else {
    activateWorkTab(id);
  }
  if (typeof options.onMount === 'function') {
    options.onMount(panel, id);
  }
  return { id: id, panel: panel, reused: false };
}

function requestCloseWorkTab(id) {
  var tab = getWorkTab(id);
  if (!tab) return;
  if (tab.options && typeof tab.options.beforeClose === 'function') {
    var allow = tab.options.beforeClose(function () { closeWorkTab(id); });
    if (allow === false) return;
  }
  closeWorkTab(id);
}

function closeWorkTab(id) {
  var idx = -1;
  for (var i = 0; i < workTabs.length; i++) {
    if (workTabs[i].id === id) { idx = i; break; }
  }
  if (idx < 0) return;
  var removed = workTabs.splice(idx, 1)[0];
  if (removed.panel && removed.panel.parentNode) {
    removed.panel.parentNode.removeChild(removed.panel);
  }
  if (removed.options && typeof removed.options.onClose === 'function') {
    try { removed.options.onClose(); } catch (e) { }
  }
  if (activeTabId === id) {
    if (workTabs.length) {
      var nextIdx = Math.min(idx, workTabs.length - 1);
      activateWorkTab(workTabs[nextIdx].id);
    } else {
      activeTabId = '';
      syncViewButtonsAndSidebar();
      renderTabBar();
    }
  } else {
    renderTabBar();
  }
}

function closeAllClosableTabs(keepId) {
  var targets = workTabs.filter(function (t) { return t.id !== keepId; });
  function step(index) {
    if (index >= targets.length) return;
    var tab = getWorkTab(targets[index].id);
    if (!tab) { step(index + 1); return; }
    if (tab.options && typeof tab.options.beforeClose === 'function') {
      activateWorkTab(tab.id);
      var allow = tab.options.beforeClose(function () {
        closeWorkTab(tab.id);
        step(index + 1);
      });
      if (allow === false) return;
    }
    closeWorkTab(tab.id);
    step(index + 1);
  }
  step(0);
}

function resetAllWorkTabs() {
  for (var i = workTabs.length - 1; i >= 0; i--) {
    var tab = workTabs.splice(i, 1)[0];
    if (tab.panel && tab.panel.parentNode) tab.panel.parentNode.removeChild(tab.panel);
    if (tab.options && typeof tab.options.onClose === 'function') {
      try { tab.options.onClose(); } catch (e) { }
    }
  }
  activeTabId = '';
  syncViewButtonsAndSidebar();
  renderTabBar();
}

function closeReaderTabsByFolder(folderId) {
  if (!folderId) return;
  var ids = workTabs.filter(function (t) {
    return t.key && t.key.indexOf('mail-read:') === 0 && t.folderId === folderId;
  }).map(function (t) { return t.id; });
  ids.forEach(closeWorkTab);
}

function setWorkTabTitle(id, title) {
  var tab = getWorkTab(id);
  if (!tab) return;
  tab.title = title || '未命名';
  var bar = $('#tabBar');
  if (!bar) return;
  var node = bar.querySelector('[data-tab-id="' + id + '"]');
  if (node) {
    node.title = tab.tooltip || tab.title;
    var label = node.querySelector('.tab-title');
    if (label) label.textContent = tab.title;
  }
}

function setWorkTabKey(id, key) {
  var tab = getWorkTab(id);
  if (tab) tab.key = key || '';
}

function setWorkTabDirty(id, dirty) {
  var tab = getWorkTab(id);
  if (!tab || tab.dirty === !!dirty) return;
  tab.dirty = !!dirty;
  renderTabBar();
}

window.FnmailTabs = {
  open: openWorkTab,
  activate: activateWorkTab,
  requestClose: requestCloseWorkTab,
  close: closeWorkTab,
  findByKey: findWorkTabByKey,
  setTitle: setWorkTabTitle,
  setKey: setWorkTabKey,
  setDirty: setWorkTabDirty
};

/* ===================================================================== 启动 */

function showSplash(mode, message) {
  $('#shell').classList.add('hidden');
  $('#splash').classList.remove('hidden');
  var isSetup = mode === 'setup';
  $('#splashConfirmField').style.display = isSetup ? '' : 'none';
  $('#splashLabel').textContent = isSetup ? '设置访问口令' : '访问口令';
  $('#splashHint').textContent = isSetup
    ? '首次使用请设置一个访问口令（至少 6 位），用于保护本机上的邮件数据。'
    : '请输入访问口令进入肥牛邮箱。';
  $('#splashSubmit').textContent = isSetup ? '设置并进入' : '登录';
  $('#splashError').textContent = message || '';
  $('#splashPassword').value = '';
  $('#splashConfirm').value = '';
  $('#splashPassword').focus();
  $('#splashForm').dataset.mode = isSetup ? 'setup' : 'login';
}

function submitSplash(event) {
  event.preventDefault();
  var mode = $('#splashForm').dataset.mode;
  var password = $('#splashPassword').value;
  var confirm = $('#splashConfirm').value;
  if (!password) { $('#splashError').textContent = '请输入口令'; return; }
  if (mode === 'setup') {
    if (password.length < 6) { $('#splashError').textContent = '口令至少需要 6 位'; return; }
    if (password !== confirm) { $('#splashError').textContent = '两次输入的口令不一致'; return; }
  }
  $('#splashError').textContent = '';
  $('#splashSubmit').disabled = true;
  var path = mode === 'setup' ? '/api/session/setup' : '/api/session/login';
  api(path, { method: 'POST', body: { password: password } })
    .then(function (data) {
      state.token = data.token;
      localStorage.setItem(TOKEN_KEY, data.token);
      return enterApp();
    })
    .catch(function (err) { $('#splashError').textContent = err.message; })
    .then(function () { $('#splashSubmit').disabled = false; });
}

function enterApp() {
  resetAllWorkTabs();
  return reload().then(function () {
    $('#splash').classList.add('hidden');
    $('#shell').classList.remove('hidden');
    if (state.boot.accounts.length) {
      var first = state.boot.accounts[0];
      state.target = { accountId: first.id, kind: 'inbox', folderId: null };
      openHomeTab({ background: true });
      openMailTab();
    } else {
      state.target = { accountId: null, kind: 'inbox', folderId: null };
      openHomeTab({ background: true });
      setView('accounts');
      toast('还没有邮箱账号，请先添加一个账号', '');
    }
    startTimers();
  });
}

function reload(options) {
  options = options || {};
  var hadBoot = !!state.boot;
  var prevSig = state.mailSig;
  var prevLatestId = state.mailLatestId;
  return api('/api/bootstrap').then(function (data) {
    var nextSig = mailboxSignature(data);
    var nextLatestId = Number((data && data.unread && data.unread.latest_id) || 0);
    var changed = hadBoot && nextSig !== prevSig;
    applyBoot(data);
    renderHeaderStatus();
    renderSidebar();
    renderTabBar();
    renderSyncIndicators();
    refreshHomeTab({ quiet: true });
    if ((changed || options.forceList) && $('#listBody')) {
      loadMessages({ quiet: true });
    }
    if (hadBoot && prevLatestId !== null && nextLatestId > prevLatestId) {
      notifyNewMail(prevLatestId);
    }
    return data;
  });
}

/* 定时刷新与「新邮件」检测共用同一份 bootstrap 数据。applyBoot 记下邮箱指纹，
   refreshMailbox 靠指纹有没有变来决定要不要重绘。写信与预览现已独立为并行标签页，
   后台静默更新列表不会打断其他标签页里的输入和光标。 */
function applyBoot(data) {
  state.boot = data;
  state.mailSig = mailboxSignature(data);
  state.mailTotal = inboxTotal(data);
  state.mailLatestId = Number((data && data.unread && data.unread.latest_id) || 0);
  updateTitle();
}

/* 收件箱（含垃圾箱）里的邮件总数。 */
function inboxTotal(boot) {
  var sum = 0;
  ((boot && boot.folders) || []).forEach(function (folder) {
    if (folder.kind === 'inbox' || folder.kind === 'junk') sum += Number(folder.total) || 0;
  });
  return sum;
}

function mailboxSignature(boot) {
  if (!boot) return '';
  var latestId = Number((boot.unread && boot.unread.latest_id) || 0);
  var parts = [(boot.accounts || []).length, 'L' + latestId];
  (boot.folders || []).forEach(function (folder) {
    parts.push(folder.id + ':' + (folder.total || 0) + ':' + (folder.unread || 0) + ':' + (folder.starred || 0));
  });
  return parts.join('|');
}

function refreshMailbox(options) {
  options = options || {};
  if (!state.boot || !state.token) return Promise.resolve();
  var prevLatestId = state.mailLatestId;
  return api('/api/bootstrap').then(function (data) {
    var changed = mailboxSignature(data) !== state.mailSig;
    var nextLatestId = Number((data && data.unread && data.unread.latest_id) || 0);
    applyBoot(data);
    if (!changed && !options.force) return data;
    renderHeaderStatus();
    renderSidebar();
    renderTabBar();
    renderSyncIndicators();
    if ($('#listBody')) loadMessages({ quiet: true });
    refreshHomeTab({ quiet: true });
    if (prevLatestId !== null && nextLatestId > prevLatestId) {
      notifyNewMail(prevLatestId);
    }
    return data;
  }).catch(function () { });
}

function clearFastSyncPoll() {
  if (state.syncPollTimer) {
    clearTimeout(state.syncPollTimer);
    state.syncPollTimer = null;
  }
}

function scheduleFastSyncPoll(delayMs) {
  clearFastSyncPoll();
  if (!state.token) return;
  state.syncPollTimer = setTimeout(function () {
    state.syncPollTimer = null;
    pollSync();
  }, Math.max(200, Number(delayMs) || 700));
}

function startTimers() {
  stopTimers();
  state.refreshTimer = setInterval(refreshMailbox, 10000);
  state.syncTimer = setInterval(pollSync, 1800);
}

function stopTimers() {
  if (state.refreshTimer) clearInterval(state.refreshTimer);
  if (state.syncTimer) clearInterval(state.syncTimer);
  clearFastSyncPoll();
  state.refreshTimer = null;
  state.syncTimer = null;
  state.syncPolling = false;
}

function doLogout() {
  api('/api/session/logout', { method: 'POST' }).catch(function () { }).then(function () {
    state.token = '';
    localStorage.removeItem(TOKEN_KEY);
    stopTimers();
    state.boot = null;
    state.mailLatestId = null;
    state.lastBusy = false;
    state.manualSync = null;
    document.title = '肥牛邮箱';
    state.list = null;
    state.selection = {};
    closeAllModals();
    resetAllWorkTabs();
    clearMailNotices();
    showSplash('login', '');
  });
}

/* ===================================================================== 独立打开 */

function openExternal() {
  var url = location.origin + '/';
  var win = null;
  try { win = window.open(url, '_blank'); } catch (e) { win = null; }
  if (win) { toast('已在新窗口打开', 'ok'); return; }
  // 桌面窗口（iframe/webview）里可能被拦截，退化为给出可复制地址。
  openModal(modalHeader('在独立网页中打开') +
    '<div class="modal-body">' +
    '  <p>当前环境拦截了新窗口，请在浏览器中手动打开下面的地址：</p>' +
    '  <div class="field"><input id="extUrl" type="text" readonly value="' + esc(url) + '"></div>' +
    '</div>' +
    '<div class="modal-foot">' +
    '  <button class="btn primary" data-ext="copy">复制链接</button>' +
    '  <div class="spacer"></div>' +
    '  <button class="btn ghost" data-act="close-modal">关闭</button>' +
    '</div>', {
    onMount: function (wrapper) {
      var box = $('#extUrl', wrapper);
      if (box) box.select();
      wrapper.addEventListener('click', function (event) {
        if (!event.target.closest('[data-ext="copy"]')) return;
        copyText(url).then(function () { toast('已复制链接', 'ok'); })
          .catch(function () { toast('复制失败，请手动选中后复制', 'err'); });
      });
    }
  });
}

function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text);
  // 非 https/localhost 环境下 Clipboard API 不可用，退回 execCommand。
  return new Promise(function (resolve, reject) {
    var box = document.createElement('textarea');
    box.value = text;
    box.style.position = 'fixed';
    box.style.top = '-1000px';
    document.body.appendChild(box);
    box.select();
    var ok = false;
    try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
    box.remove();
    if (ok) resolve(); else reject(new Error('copy failed'));
  });
}

function anySyncing() {
  if (!state.boot) return false;
  var keys = Object.keys(state.boot.sync || {});
  return keys.some(function (key) {
    var s = state.boot.sync[key] || {};
    return !!(s.busy || s.running);
  });
}

function syncProgressLabel() {
  if (!state.boot || !state.boot.sync) return '';
  var keys = Object.keys(state.boot.sync);
  for (var i = 0; i < keys.length; i++) {
    var s = state.boot.sync[keys[i]] || {};
    if (!s.busy && !s.running) continue;
    var label = '正在收取新邮件';
    if (s.stage) label += ' · ' + s.stage;
    if (Number(s.total) > 0) label += ' (' + (Number(s.current) || 0) + '/' + Number(s.total) + ')';
    return label;
  }
  return '';
}

function renderSyncIndicators() {
  var busy = anySyncing();
  var heroBtn = $('[data-act="hero-sync"]');
  if (heroBtn) {
    if (heroBtn.classList) heroBtn.classList.toggle('is-syncing', busy);
    heroBtn.innerHTML = busy
      ? '<span class="hero-ico">⏳</span><span>收信中</span>'
      : '<span class="hero-ico">📥</span><span>收 信</span>';
  }
  var tbBtn = $('[data-sync-btn="toolbar"]');
  if (tbBtn) {
    if (tbBtn.classList) tbBtn.classList.toggle('is-syncing', busy);
    tbBtn.textContent = busy ? '⏳ 收信中…' : '📥 收信';
  }
  if ($('#mailSubbar')) renderMailSubbar();
}

function recordManualSyncState(key, st) {
  var ms = state.manualSync;
  if (!ms || !st) return;
  if (ms.ids.indexOf(String(key)) < 0 || ms.done[String(key)]) return;
  if (st.busy || st.running) return;
  ms.done[String(key)] = true;
  if (st.error) {
    ms.errors.push(st.error);
  } else if (st.result && typeof st.result.fetched !== 'undefined') {
    ms.fetched += Number(st.result.fetched) || 0;
  }
}

function finishManualSyncIfDone() {
  var ms = state.manualSync;
  if (!ms) return;
  var pending = ms.ids.some(function (id) { return !ms.done[String(id)]; });
  if (pending) return;
  state.manualSync = null;
  if (ms.errors.length) {
    toast('收信失败：' + ms.errors.join('；'), 'err');
  } else if (ms.fetched > 0) {
    toast('收信完成：新收到 ' + ms.fetched + ' 封邮件', 'ok');
  } else {
    toast('收信完成：当前已是最新，暂无新邮件', 'ok');
  }
}

function triggerMailSync(accountIds, opts) {
  opts = opts || {};
  var allAccounts = (state.boot && state.boot.accounts) || [];
  var ids = (accountIds && accountIds.length)
    ? accountIds.map(Number)
    : allAccounts.map(function (a) { return a.id; });
  if (!ids.length) {
    toast('请先添加邮箱账号', 'err');
    setView('accounts');
    return Promise.resolve();
  }
  if (!state.boot) state.boot = {};
  if (!state.boot.sync) state.boot.sync = {};
  if (opts.ensureMailTab && !getWorkTab('mail')) {
    openMailTab({ reloadList: true });
  }
  if (opts.resetPage && activeTabId === 'mail' && state.page > 1) {
    state.page = 1;
  }

  var prevManual = state.manualSync;
  var msIds = prevManual ? prevManual.ids.slice() : [];
  ids.forEach(function (id) {
    var k = String(id);
    if (msIds.indexOf(k) < 0) msIds.push(k);
    if (!state.boot.sync[k] || (!state.boot.sync[k].busy && !state.boot.sync[k].running)) {
      state.boot.sync[k] = {
        running: true,
        busy: true,
        stage: '连接中',
        message: '正在连接服务器…',
        current: 0,
        total: 0
      };
    }
  });
  state.manualSync = {
    ids: msIds,
    done: prevManual ? prevManual.done : {},
    fetched: prevManual ? prevManual.fetched : 0,
    errors: prevManual ? prevManual.errors : []
  };
  ids.forEach(function (id) { delete state.manualSync.done[String(id)]; });
  state.lastBusy = true;
  renderSyncIndicators();
  renderAccountStatus();

  return Promise.all(ids.map(function (id) {
    var key = String(id);
    return api('/api/accounts/' + key + '/sync', { method: 'POST' }).then(function (res) {
      if (res && res.state) {
        state.boot.sync[key] = res.state;
        recordManualSyncState(key, res.state);
      }
    }).catch(function (err) {
      var errState = { running: false, busy: false, error: (err && err.message) || '启动收信失败' };
      state.boot.sync[key] = errState;
      recordManualSyncState(key, errState);
    });
  })).then(function () {
    renderSyncIndicators();
    renderAccountStatus();
    if (anySyncing()) {
      scheduleFastSyncPoll(450);
    } else {
      state.lastBusy = false;
      return refreshMailbox({ force: true }).then(function () {
        refreshAccountsTab();
        renderSyncIndicators();
        finishManualSyncIfDone();
      });
    }
  });
}

function pollSync() {
  if (!state.boot || state.syncPolling) return Promise.resolve();
  if (!state.boot.sync) state.boot.sync = {};
  var keys = Object.keys(state.boot.sync);
  var busySet = {};
  keys.forEach(function (k) {
    var s = state.boot.sync[k] || {};
    if (s.busy || s.running) busySet[k] = true;
  });
  if (state.manualSync) {
    state.manualSync.ids.forEach(function (k) {
      if (!state.manualSync.done[k]) busySet[k] = true;
    });
  }
  var busy = Object.keys(busySet);
  if (!busy.length) {
    clearFastSyncPoll();
    if (state.lastBusy) {
      state.lastBusy = false;
      return refreshMailbox({ force: true }).then(function () {
        refreshAccountsTab();
        renderSyncIndicators();
        finishManualSyncIfDone();
      });
    }
    return Promise.resolve();
  }

  state.lastBusy = true;
  state.syncPolling = true;
  var midSyncProgress = false;
  return Promise.all(busy.map(function (key) {
    var prev = state.boot.sync[key] || {};
    var prevCur = Number(prev.current) || 0;
    return api('/api/accounts/' + key + '/sync').then(function (data) {
      var st = (data && data.state) || {};
      state.boot.sync[key] = st;
      if ((st.busy || st.running) && Number(st.current) > prevCur) {
        midSyncProgress = true;
      }
      recordManualSyncState(key, st);
    }).catch(function () {
      // 网络波动时保留原状态，等待下次轮询重试
    });
  })).then(function () {
    state.syncPolling = false;
    renderSyncIndicators();
    renderAccountStatus();
    if (anySyncing()) {
      if (midSyncProgress) refreshMailbox({ force: true });
      scheduleFastSyncPoll(700);
      return;
    }
    clearFastSyncPoll();
    state.lastBusy = false;
    return refreshMailbox({ force: true }).then(function () {
      refreshAccountsTab();
      renderSyncIndicators();
      finishManualSyncIfDone();
    });
  });
}

/* ===================================================================== 视图切换（标签化） */

function setView(view) {
  closeSidebar();
  if (view === 'home') { openHomeTab(); return; }
  if (view === 'mail') { openMailTab({ reloadList: true }); refreshMailbox({ force: true }); return; }
  if (view === 'contacts') { openContactsTab(); return; }
  if (view === 'accounts') { openAccountsTab(); return; }
  if (view === 'logs') { openLogsTab(); return; }
  if (view === 'tools') { openToolsTab(); return; }
}

/* ===================================================================== 侧栏 */

/* 手机上侧栏是抽屉形态（见 style.css 的 620px 断点）：默认收起，
   点标题栏的「☰」滑出，选完、点遮罩或点「收起目录」都能收回。 */
function openSidebar() { if (document.body && document.body.classList) document.body.classList.add('side-open'); }
function closeSidebar() { if (document.body && document.body.classList) document.body.classList.remove('side-open'); }
function toggleSidebar() { if (document.body && document.body.classList) document.body.classList.toggle('side-open'); }

function renderSidebar() {
  var side = $('#sidebar');
  if (!side) return;
  if (!state.boot) { side.innerHTML = ''; return; }
  var inMailTab = activeTabId === 'mail';
  var accounts = state.boot.accounts || [];
  var unread = state.boot.unread || { total: 0, per_account: {} };

  var html = '<div class="side-mobile-head">' +
    '<button type="button" class="btn small" data-act="close-side">✕ 收起目录</button></div>';

  // 网易邮箱标志性顶栏双按钮：收信 | 写信
  html += '<div class="side-hero">' +
    '<button type="button" class="hero-action" data-act="hero-sync" title="收取邮件"><span class="hero-ico">📥</span><span>收 信</span></button>' +
    '<button type="button" class="hero-action" data-act="hero-compose" title="新建邮件"><span class="hero-ico">✏️</span><span>写 信</span></button>' +
    '</div>';

  // 当前账号文件夹列表
  if (state.target.accountId !== null) {
    var folders = (state.boot.folders || []).filter(function (f) { return f.account_id === state.target.accountId; });
    var stdOrder = { inbox: 0, drafts: 1, sent: 2, junk: 3, trash: 4, archive: 5 };
    var stdFolders = folders.filter(function (f) { return f.kind !== 'custom'; })
      .sort(function (a, b) {
        var oa = stdOrder[a.kind] !== undefined ? stdOrder[a.kind] : 9;
        var ob = stdOrder[b.kind] !== undefined ? stdOrder[b.kind] : 9;
        return oa - ob;
      });
    var customFolders = folders.filter(function (f) { return f.kind === 'custom'; });

    html += '<div class="side-block">';
    var inboxInserted = false;
    stdFolders.forEach(function (folder) {
      var isFolderActive = inMailTab && state.target.folderId === folder.id && state.filter === 'all';
      if (folder.kind === 'inbox' && inMailTab && state.target.folderId === null && state.target.kind === 'inbox' && state.filter === 'all') {
        isFolderActive = true;
      }
      html += sideItem({
        active: isFolderActive,
        icon: FOLDER_ICONS[folder.kind] || '📁',
        label: folder.name,
        count: folder.unread ? folder.unread : '',
        attrs: 'data-folder="' + folder.id + '" data-account="' + folder.account_id + '"'
      });
      if (folder.kind === 'inbox' && !inboxInserted) {
        inboxInserted = true;
        html += sideItem({
          active: inMailTab && state.filter === 'starred',
          icon: '⭐', label: '星标邮件', count: '',
          attrs: 'data-vfilter="starred"'
        });
        html += sideItem({
          active: inMailTab && state.filter === 'attach',
          icon: '📎', label: '含附件邮件', count: '',
          attrs: 'data-vfilter="attach"'
        });
      }
    });
    html += '</div>';

    html += '<div class="side-block">' +
      '<div class="side-sec-head"><span>自定义文件夹</span>' +
      '<button type="button" class="side-sec-btn" data-act="new-folder" title="新建文件夹">＋</button></div>';
    if (customFolders.length) {
      customFolders.forEach(function (folder) {
        html += sideItem({
          active: inMailTab && state.target.folderId === folder.id,
          icon: '📁',
          label: folder.name,
          count: folder.unread ? folder.unread : '',
          attrs: 'data-folder="' + folder.id + '" data-account="' + folder.account_id + '"'
        });
      });
    } else {
      html += '<div class="hint" style="padding:3px 10px">点击右侧 ＋ 创建</div>';
    }
    html += '</div>';
  }

  // 邮箱账号统一入口（关闭邮件标签后点任意账号均可重新打开收件箱）
  html += '<div class="side-block">' +
    '<div class="side-sec-head"><span>邮箱账号</span>' +
    '<button type="button" class="side-sec-btn" data-act="add-account" title="新增邮箱账号">＋</button></div>';
  html += sideItem({
    active: inMailTab && state.target.accountId === null && state.target.kind === 'inbox' && state.filter === 'all',
    icon: '📬', label: '聚合收件箱', count: unread.total || '',
    attrs: 'data-kind="inbox"'
  });
  if (!accounts.length) {
    html += '<div class="hint" style="padding:4px 10px">尚未添加账号</div>';
  }
  accounts.forEach(function (account) {
    var count = (unread.per_account || {})[account.id] || 0;
    var active = inMailTab && state.target.accountId === account.id && state.target.folderId === null && state.filter === 'all';
    html += '<button type="button" class="side-item' + (active ? ' is-active' : '') + '"' +
      ' data-account="' + account.id + '" data-kind="inbox">' +
      '<span class="ico">✉️</span>' +
      '<span class="label" title="' + esc(account.email || account.name) + '">' + esc(account.name || account.email) + '</span>' +
      (count ? '<span class="badge">' + count + '</span>' : '') +
      '</button>';
  });
  html += '</div>';

  side.innerHTML = html;
}

function sideItem(opt) {
  return '<button type="button" class="side-item' + (opt.active ? ' is-active' : '') + '" ' + (opt.attrs || '') + '>' +
    '<span class="ico">' + opt.icon + '</span>' +
    '<span class="label">' + esc(opt.label) + '</span>' +
    (opt.count ? '<span class="count">' + esc(opt.count) + '</span>' : '') +
    '</button>';
}

function switchToMailFolder() {
  closeSidebar();
  openMailTab({ reloadList: true });
  renderHeaderStatus();
  renderSidebar();
}

function onSidebarClick(event) {
  var item = event.target.closest('[data-folder],[data-account],[data-act],[data-kind],[data-vfilter]');
  if (!item) return;
  if (item.dataset.act === 'close-side') { closeSidebar(); return; }
  if (item.dataset.act === 'hero-sync') {
    closeSidebar();
    triggerMailSync(null, { ensureMailTab: !workTabs.length });
    return;
  }
  if (item.dataset.act === 'hero-compose') { closeSidebar(); openCompose({}); return; }
  if (item.dataset.act === 'new-folder') { promptNewFolder(); return; }
  if (item.dataset.act === 'add-account') { closeSidebar(); openAccountModal(null); return; }
  if (item.dataset.vfilter) {
    state.filter = item.dataset.vfilter;
    state.target.folderId = null;
    state.target.kind = 'inbox';
    state.page = 1;
    state.selection = {};
    switchToMailFolder();
    return;
  }
  if (item.dataset.folder) {
    state.target = { accountId: Number(item.dataset.account), folderId: Number(item.dataset.folder), kind: null };
    state.filter = 'all';
    state.page = 1; state.selection = {};
    switchToMailFolder();
    return;
  }
  if (item.dataset.account) {
    state.target = { accountId: Number(item.dataset.account), folderId: null, kind: item.dataset.kind || 'inbox' };
    state.filter = 'all';
    state.page = 1; state.selection = {};
    switchToMailFolder();
    return;
  }
  if (item.dataset.kind) {
    state.target = { accountId: null, folderId: null, kind: item.dataset.kind };
    state.filter = 'all';
    state.page = 1; state.selection = {};
    switchToMailFolder();
  }
}

/* ===================================================================== 新邮件通知 */

var NOTIFY_KEY = 'fnmail_notify';

/* 新邮件有两层提醒，互不依赖：
   1) 页面内的提醒卡片（showMailNotice）——不经过浏览器权限，任何访问方式都生效，
      用 IP:端口 直连、或浏览器不给系统通知时，靠它兜底；
   2) 浏览器的系统通知（Notification）——只在 https/localhost 等安全上下文里，
      且用户允许之后才有，是切到别的标签页时的补充。
   因此「系统通知」开关关掉不影响页面内提醒。 */

/* 飞牛桌面窗口里的应用是 iframe。浏览器要求父页面给跨域 iframe 显式放行（allow="notifications"）
   才允许其申请通知权限，这一项由宿主决定、应用改不了，所以命中时直接引导用户去独立窗口。 */
function notifyInIframe() {
  try { return window.self !== window.top; } catch (e) { return true; }
}

function notifySupported() {
  return typeof Notification !== 'undefined' && window.isSecureContext === true;
}

function notifyOn() {
  return notifySupported() && Notification.permission === 'granted' &&
    localStorage.getItem(NOTIFY_KEY) === '1';
}

function notifyLabel() {
  return notifyOn() ? '🔔 系统通知：开' : '🔕 系统通知：关';
}

/* 逐条判断系统通知能不能开，失败时把真正的原因说清楚：
   浏览器不支持 / 不是安全上下文 / 浏览器拒绝授权，而不是笼统地说一句「不支持」。 */
function toggleNotify() {
  if (localStorage.getItem(NOTIFY_KEY) === '1') {
    localStorage.setItem(NOTIFY_KEY, '0');
    renderHeaderStatus();
    renderSidebar();
    toast('已关闭系统通知（页面内的新邮件提醒仍然有效）', '');
    return;
  }
  if (typeof Notification === 'undefined') {
    toast('当前浏览器不提供系统通知；新邮件仍会在页面右上角提示', 'err');
    return;
  }
  if (window.isSecureContext !== true) {
    toast('浏览器只在 HTTPS（或 localhost）下提供系统通知；新邮件仍会在页面右上角提示', 'err');
    return;
  }
  Notification.requestPermission().then(function (permission) {
    if (permission !== 'granted') {
      toast(notifyInIframe()
        ? '飞牛桌面窗口里浏览器不允许网页申请通知权限：请点标题栏的「独立窗口」，在独立窗口中开启；页面内的新邮件提醒不受影响'
        : '浏览器未允许通知：请在地址栏的站点设置里允许通知后重试', 'err');
      return;
    }
    localStorage.setItem(NOTIFY_KEY, '1');
    renderHeaderStatus();
    renderSidebar();
    toast('已开启系统通知', 'ok');
    try { new Notification('肥牛邮箱', { body: '新邮件通知已开启', icon: '/images/icon_64.png' }); } catch (e) { }
  }).catch(function () { });
}

/* 标题栏未读数：即使浏览器不给系统通知，切到别的标签页时也能一眼看到有新邮件。 */
function updateTitle() {
  var unread = (state.boot && state.boot.unread && state.boot.unread.total) || 0;
  document.title = (unread ? '(' + unread + ') ' : '') + '肥牛邮箱';
}

var NOTIFY_CARD_MS = 10000;   // 单条提醒卡片的停留时间
var NOTIFY_CARD_MAX = 3;      // 同时最多叠几张，超出的从最早的开始挤掉

function clearMailNotices() {
  var root = $('#notifyRoot');
  if (root) root.innerHTML = '';
}

/* 右上角浮出提醒卡片：点一下直接在新标签页打开那封新邮件，也可以点「✕」关掉。 */
function showMailNotice(items, count) {
  var root = $('#notifyRoot');
  if (!root) return;
  var top = (items && items[0]) || null;
  var from = top ? (top.from_name || top.from_addr || '未知发件人') : '未知发件人';
  var subject = top ? (top.subject || '(无主题)') : '';
  var more = count > 1 ? '（另有 ' + (count - 1) + ' 封）' : '';

  var card = document.createElement('div');
  card.className = 'notify-card';
  card.innerHTML =
    '<span class="n-ico">📨</span>' +
    '<div class="n-body">' +
    '<div class="n-title">新邮件 · ' + count + ' 封</div>' +
    '<div class="n-from">' + esc(from) + '</div>' +
    '<div class="n-subject">' + esc(subject) + esc(more) + '</div>' +
    '</div>' +
    '<button type="button" class="n-close" title="关闭提醒">✕</button>';

  var timer = setTimeout(dismiss, NOTIFY_CARD_MS);

  function dismiss() {
    clearTimeout(timer);
    card.classList.remove('is-in');
    setTimeout(function () { card.remove(); }, 220);
  }

  card.addEventListener('click', function (event) {
    if (event.target.closest('.n-close')) { dismiss(); return; }
    dismiss();
    if (!top) return;
    openMessageInTab(top.id, top.subject);
  });

  root.appendChild(card);
  // 先以初始态插入，下一帧再进入，否则过渡不会播放。
  requestAnimationFrame(function () { card.classList.add('is-in'); });
  var cards = root.querySelectorAll('.notify-card');
  for (var i = 0; i < cards.length - NOTIFY_CARD_MAX; i++) cards[i].remove();
}

/* 新邮件到达：仅针对 ID 大于上次基准的新未读收件箱邮件弹出提醒，避免同步历史已读邮件时误报。 */
function notifyNewMail(sinceId) {
  api('/api/messages', { params: { kind: 'inbox', filter: 'unread', page: 1, size: 20 } })
    .then(function (data) {
      var items = ((data && data.items) || []).filter(function (item) {
        return Number(item.id) > Number(sinceId || 0);
      });
      if (!items.length) return;
      var count = items.length;
      var top = items[0] || null;
      showMailNotice(items, count);
      if (!notifyOn()) return;
      var from = top ? (top.from_name || top.from_addr || '未知发件人') : '肥牛邮箱';
      var subject = top ? (top.subject || '(无主题)') : '收到新邮件';
      try {
        new Notification(from, {
          body: subject + (count > 1 ? '（另有 ' + (count - 1) + ' 封）' : ''),
          icon: '/images/icon_64.png',
          tag: 'fnmail-new-mail'
        });
      } catch (e) { }
    })
    .catch(function () { });
}

/* ===================================================================== 首页 / 总结界面 */

function greetingText() {
  var h = new Date().getHours();
  if (h < 6) return '夜深了';
  if (h < 12) return '早上好';
  if (h < 14) return '中午好';
  if (h < 18) return '下午好';
  return '晚上好';
}

function buildHomeHtml() {
  var boot = state.boot || {};
  var accounts = boot.accounts || [];
  var folders = boot.folders || [];
  var unread = boot.unread || { total: 0, per_account: {} };
  var google = boot.google || {};
  var wps = boot.wps || {};
  var totalArchived = folders.reduce(function (sum, f) { return sum + (Number(f.total) || 0); }, 0);
  var inboxUnread = Number(unread.total) || 0;
  var errAccounts = accounts.filter(function (a) { return a.last_sync_status === 'error'; }).length;
  var syncMap = boot.sync || {};
  var mailboxDir = (boot.app && boot.app.mailbox_dir) || 'fnmail/mailbox';

  var gReady = !!google.authorized;
  var wReady = !!wps.ready;
  var gVal, gCls, gHint;
  if (wReady && gReady) {
    gVal = '双套件就绪';
    gCls = 'ok';
    gHint = '金山文档（' + (wps.mode === 'weboffice' ? 'WebOffice' : '个人云盘') + '）与 Google 均已就绪';
  } else if (wReady) {
    gVal = '金山已就绪';
    gCls = 'ok';
    gHint = wps.mode === 'weboffice' ? 'WPS WebOffice 回调模式已配置' : ((wps.user_name || '金山文档个人云盘') + ' 已授权');
  } else if (gReady) {
    gVal = 'Google 已就绪';
    gCls = 'ok';
    gHint = google.user_email || 'Google Drive 云端编辑就绪';
  } else if (wps.configured || google.configured) {
    gVal = '待授权';
    gCls = 'warn';
    gHint = '点击前往系统工具完成授权或回调配置';
  } else {
    gVal = '未配置';
    gCls = '';
    gHint = '支持接入金山文档 / WPS 与 Google 在线 Office';
  }

  var subText = accounts.length
    ? (inboxUnread > 0
      ? '当前共有 ' + inboxUnread + ' 封未读邮件，本地已安全归档 ' + totalArchived + ' 封邮件。'
      : '全部邮件均已阅，本地已安全归档 ' + totalArchived + ' 封邮件。')
    : '尚未接入任何邮箱账号，请先添加 POP3 / IMAP 账号开始收发信。';

  var accHtml = accounts.length ? accounts.map(function (a) {
    var sync = syncMap[String(a.id)] || {};
    var cnt = (unread.per_account || {})[a.id] || 0;
    var badge = sync.running
      ? '<span class="tag">收信中…</span>'
      : (a.last_sync_status === 'error'
        ? '<span class="tag danger">同步异常</span>'
        : (a.last_sync ? '<span class="tag ok">正常 · ' + esc(fmtDate(a.last_sync)) + '</span>' : '<span class="tag gray">未收取</span>'));
    return '<div class="home-acc-row">' +
      '<div class="home-acc-main">' +
      '  <div class="home-acc-name"><span>' + esc(a.name || a.email) + '</span>' + badge +
      (cnt ? '<span class="badge">' + cnt + '</span>' : '') + '</div>' +
      '  <div class="home-acc-sub">' + esc(a.email || '') + ' · ' + esc((a.protocol || '').toUpperCase()) +
      (a.last_error ? ' · 错误：' + esc(a.last_error) : (a.last_sync_message ? ' · ' + esc(a.last_sync_message) : '')) + '</div>' +
      '</div>' +
      '<button type="button" class="btn small" data-home-open-acc="' + a.id + '">进入</button>' +
      '<button type="button" class="btn small" data-home-sync-acc="' + a.id + '">收信</button>' +
      '</div>';
  }).join('') : '<div class="empty" style="padding:28px 16px">还没有邮箱账号<div style="margin-top:10px"><button type="button" class="btn small primary" data-home-act="accounts">立即添加</button></div></div>';

  return '<div class="home-dashboard">' +
    '<div class="home-hero">' +
    '  <div>' +
    '    <h2 class="home-hero-title">' + greetingText() + '，欢迎使用肥牛邮箱</h2>' +
    '    <p class="home-hero-sub">' + esc(subText) + '</p>' +
    '  </div>' +
    '  <div class="home-hero-actions">' +
    '    <button type="button" class="btn primary" data-home-act="compose">✏️ 写邮件</button>' +
    '    <button type="button" class="btn netease-outline" data-home-act="sync-all">📥 立即收信</button>' +
    '    <button type="button" class="btn" data-home-act="contacts">📒 通讯录</button>' +
    '    <button type="button" class="btn" data-home-act="accounts">⚙️ 账号设置</button>' +
    '  </div>' +
    '</div>' +

    '<div class="home-stats">' +
    '  <button type="button" class="home-stat-card" data-home-act="open-unread">' +
    '    <span class="home-stat-label">未读邮件</span>' +
    '    <span class="home-stat-val' + (inboxUnread > 0 ? ' accent' : '') + '">' + inboxUnread + '</span>' +
    '    <span class="home-stat-hint">点击查看全部未读来信</span>' +
    '  </button>' +
    '  <button type="button" class="home-stat-card" data-home-act="open-mail">' +
    '    <span class="home-stat-label">本地归档总数</span>' +
    '    <span class="home-stat-val">' + totalArchived + '</span>' +
    '    <span class="home-stat-hint">原始 .eml 均存于 NAS 本地</span>' +
    '  </button>' +
    '  <button type="button" class="home-stat-card" data-home-act="accounts">' +
    '    <span class="home-stat-label">接入邮箱账号</span>' +
    '    <span class="home-stat-val' + (errAccounts ? ' warn' : ' ok') + '">' + accounts.length + '</span>' +
    '    <span class="home-stat-hint">' + (errAccounts ? errAccounts + ' 个账号最近同步异常' : '全部账号同步状态正常') + '</span>' +
    '  </button>' +
    '  <button type="button" class="home-stat-card" data-home-act="tools">' +
    '    <span class="home-stat-label">在线文档套件</span>' +
    '    <span class="home-stat-val ' + gCls + '" style="font-size:20px;padding-top:3px">' + esc(gVal) + '</span>' +
    '    <span class="home-stat-hint">' + esc(gHint) + '</span>' +
    '  </button>' +
    '</div>' +

    '<div class="home-grid">' +
    '  <div class="home-card">' +
    '    <div class="home-card-head"><h3>📬 最新未读与近期来信</h3><button type="button" class="link-btn" data-home-act="open-mail">查看全部 »</button></div>' +
    '    <div data-home-el="recent"><div class="empty" style="padding:28px 16px">正在加载近期邮件…</div></div>' +
    '  </div>' +
    '  <div class="home-card">' +
    '    <div class="home-card-head"><h3>⚙️ 邮箱账号同步状态</h3><button type="button" class="link-btn" data-home-act="accounts">管理账号 »</button></div>' +
    '    <div>' + accHtml + '</div>' +
    '    <div class="home-storage-note">本地归档目录：<code>' + esc(mailboxDir) + '</code></div>' +
    '  </div>' +
    '</div>' +
    '</div>';
}

function loadHomeRecent(panel) {
  var box = $('[data-home-el="recent"]', panel);
  if (!box) return;
  if (!state.boot || !(state.boot.accounts || []).length) {
    box.innerHTML = '<div class="empty" style="padding:28px 16px">添加邮箱账号后将在此展示最新来信</div>';
    return;
  }
  api('/api/messages', { params: { kind: 'inbox', page: 1, size: 8 } }).then(function (data) {
    var items = (data && data.items) || [];
    if (!items.length) {
      box.innerHTML = '<div class="empty" style="padding:28px 16px">收件箱暂无邮件</div>';
      return;
    }
    box.innerHTML = items.map(function (m) {
      return '<div class="home-mail-row' + (m.is_read ? '' : ' unread') + '" data-home-msg="' + m.id + '" data-subj="' + esc(m.subject || '') + '">' +
        '<span class="' + (m.is_read ? 'dot-read' : 'dot-unread') + '"></span>' +
        '<span class="hm-from" title="' + esc(m.from_name || m.from_addr || '') + '">' + esc(m.from_name || m.from_addr || '(未知)') + '</span>' +
        '<span class="hm-subj" title="' + esc(m.subject || '') + '">' + esc(m.subject || '(无主题)') + '</span>' +
        '<span class="hm-date">' + esc(fmtDate(m.date_ts)) + '</span>' +
        '</div>';
    }).join('');
  }).catch(function (err) {
    box.innerHTML = '<div class="empty" style="padding:24px 16px">加载失败：' + esc(err.message) + '</div>';
  });
}

function refreshHomeTab(opts) {
  var tab = findWorkTabByKey('view:home');
  if (!tab || !tab.panel) return;
  if (opts && opts.quiet && activeTabId !== tab.id) return;
  tab.panel.innerHTML = buildHomeHtml();
  loadHomeRecent(tab.panel);
}

function openHomeTab(opts) {
  opts = opts || {};
  var opened = openWorkTab({
    key: 'view:home',
    viewName: 'home',
    icon: '🏠',
    title: '首页',
    cls: 'home-tab',
    background: !!opts.background,
    html: buildHomeHtml(),
    onActivate: function (panel) {
      panel.innerHTML = buildHomeHtml();
      loadHomeRecent(panel);
    },
    onMount: function (panel) {
      panel.addEventListener('click', function (event) {
        var msgRow = event.target.closest('[data-home-msg]');
        if (msgRow) {
          openMessageInTab(Number(msgRow.dataset.homeMsg), msgRow.dataset.subj || '');
          return;
        }
        var openAcc = event.target.closest('[data-home-open-acc]');
        if (openAcc) {
          state.target = { accountId: Number(openAcc.dataset.homeOpenAcc), folderId: null, kind: 'inbox' };
          state.filter = 'all'; state.page = 1; state.selection = {};
          switchToMailFolder();
          return;
        }
        var syncAcc = event.target.closest('[data-home-sync-acc]');
        if (syncAcc) {
          var aid = Number(syncAcc.dataset.homeSyncAcc);
          triggerMailSync([aid]);
          return;
        }
        var actBtn = event.target.closest('[data-home-act]');
        if (!actBtn) return;
        var act = actBtn.dataset.homeAct;
        if (act === 'compose') { openCompose({}); return; }
        if (act === 'contacts') { openContactsTab(); return; }
        if (act === 'accounts') { openAccountsTab(); return; }
        if (act === 'tools') { openToolsTab(); return; }
        if (act === 'open-mail') {
          state.filter = 'all';
          openMailTab({ reloadList: true });
          return;
        }
        if (act === 'open-unread') {
          state.target.folderId = null;
          state.target.kind = 'inbox';
          state.filter = 'unread';
          state.page = 1;
          switchToMailFolder();
          return;
        }
        if (act === 'sync-all') {
          triggerMailSync(null);
        }
      });
      loadHomeRecent(panel);
    }
  });
  return opened;
}

/* ===================================================================== 邮件全局浏览标签页 */

function openMailTab(opts) {
  opts = opts || {};
  var opened = openWorkTab({
    id: 'mail',
    key: 'view:mail',
    viewName: 'mail',
    icon: '📬',
    title: '收件箱',
    cls: 'mail-list-tab',
    html: '<section class="pane-list" id="listPane"></section>',
    onMount: function (panel) {
      var listPane = $('#listPane', panel);
      if (listPane) {
        listPane.addEventListener('click', onListPaneClick);
        listPane.addEventListener('auxclick', function (event) {
          if (event.button !== 1) return;
          if (event.target.closest('input,button')) return;
          var row = event.target.closest('.msg-row');
          if (!row) return;
          event.preventDefault();
          var subjEl = $('.msg-subject', row);
          openMessageInTab(Number(row.dataset.id), subjEl ? subjEl.textContent : '', { background: true });
        });
      }
      renderMail();
    }
  });
  if (opened.reused && opts.reloadList) {
    renderMail();
  }
  return opened;
}

function renderMail() {
  var pane = $('#listPane');
  if (!pane) return;
  var curFolder = currentFolderRow();
  var scopeName = currentFolderName();
  var mailTab = getWorkTab('mail');
  if (mailTab) {
    mailTab.title = curFolder ? curFolder.name : (state.target.accountId === null ? '聚合收件箱' : '收件箱');
    mailTab.tooltip = scopeName ? ('邮件 · ' + scopeName) : '收件箱';
    renderTabBar();
  }
  var isTrash = !!(curFolder && curFolder.kind === 'trash');
  var folderActions = '';
  if (curFolder && curFolder.kind === 'custom') {
    folderActions = '  <button type="button" class="btn small" data-act="rename-folder">重命名</button>' +
      '  <button type="button" class="btn small danger" data-act="delete-folder">删除文件夹</button>';
  } else if (curFolder && (curFolder.kind === 'trash' || curFolder.kind === 'junk')) {
    folderActions = '  <button type="button" class="btn small danger" data-act="empty-folder">清空</button>';
  }

  var html = '' +
    '<div class="mail-toolbar">' +
    '  <div class="dd-wrap">' +
    '    <div class="select-all-pill">' +
    '      <input type="checkbox" id="chkSelectAll" data-act="toggle-select-all" title="全选 / 取消全选">' +
    '      <button type="button" class="select-all-caret" data-dd-toggle="1" title="更多选择方式">▾</button>' +
    '    </div>' +
    '    <div class="dd-menu">' +
    '      <button type="button" class="dd-item" data-sel="all">全选本页</button>' +
    '      <button type="button" class="dd-item" data-sel="unread">选择未读</button>' +
    '      <button type="button" class="dd-item" data-sel="starred">选择星标</button>' +
    '      <div class="dd-sep"></div>' +
    '      <button type="button" class="dd-item" data-sel="none">取消选择</button>' +
    '    </div>' +
    '  </div>' +
    '  <button type="button" class="btn small" data-batch="delete">' + (isTrash ? '彻底删除' : '删除') + '</button>' +
    '  <div class="dd-wrap">' +
    '    <button type="button" class="btn small" data-dd-toggle="1">标记为 <span class="dd-caret">▾</span></button>' +
    '    <div class="dd-menu">' +
    '      <button type="button" class="dd-item" data-batch="read">已读邮件</button>' +
    '      <button type="button" class="dd-item" data-batch="unread">未读邮件</button>' +
    '      <div class="dd-sep"></div>' +
    '      <button type="button" class="dd-item" data-batch="star">加星标</button>' +
    '      <button type="button" class="dd-item" data-batch="unstar">取消星标</button>' +
    '      <div class="dd-sep"></div>' +
    '      <button type="button" class="dd-item" data-act="mark-page-read">本页全部标为已读</button>' +
    '    </div>' +
    '  </div>' +
    '  <button type="button" class="btn small" data-batch="move">移动到…</button>' +
    '  <button type="button" class="btn small netease-outline" data-act="sync-current" data-sync-btn="toolbar">📥 收信</button>' +
    '  <button type="button" class="btn small" data-act="refresh-list" title="刷新列表">刷新</button>' +
    folderActions +
    '  <div class="spacer"></div>' +
    '  <div class="seg" id="filterSeg">' +
    ['all:全部', 'unread:未读', 'starred:星标', 'attach:附件'].map(function (item) {
      var parts = item.split(':');
      return '<button type="button" data-filter="' + parts[0] + '"' + (state.filter === parts[0] ? ' class="is-active"' : '') + '>' + parts[1] + '</button>';
    }).join('') +
    '  </div>' +
    '  <div class="mail-pager" id="pager"></div>' +
    '</div>' +
    '<div class="mail-subbar" id="mailSubbar"></div>' +
    '<div class="list-body" id="listBody"></div>';
  pane.innerHTML = html;
  renderHeaderStatus();
  renderSyncIndicators();
  loadMessages();
}

function renderMailSubbar() {
  var bar = $('#mailSubbar');
  if (!bar) return;
  var scopeName = currentFolderName() || '收件箱';
  var data = state.list;
  var total = data ? (Number(data.total) || 0) : 0;
  var pageUnread = (data && data.items ? data.items.filter(function (m) { return !m.is_read; }).length : 0);
  var selIds = selectedIds();

  var html = '<span class="sub-scope">' + esc(scopeName) + '</span>' +
    '<span class="muted">共 ' + total + ' 封' + (pageUnread ? ' · 本页未读 ' + pageUnread + ' 封' : '') + '</span>';
  if (anySyncing()) {
    html += '<span class="sync-live-pill">⏳ ' + esc(syncProgressLabel()) + '</span>';
  }
  if (pageUnread > 0) {
    html += '<button type="button" class="link-btn" data-act="mark-page-read">全部设为已读</button>';
  }
  if (state.query) {
    html += '<span class="sub-chip">🔍 “' + esc(state.query) + '” <button type="button" data-act="clear-search" title="清除搜索">×</button></span>';
  }
  if (selIds.length) {
    html += '<span class="sub-chip">已选 ' + selIds.length + ' 封 <button type="button" data-batch="clear" title="取消选择">×</button></span>';
  }
  bar.innerHTML = html;

  var chkAll = $('#chkSelectAll');
  if (chkAll && data && data.items) {
    var totalRows = data.items.length;
    var checkedRows = data.items.filter(function (m) { return !!state.selection[m.id]; }).length;
    chkAll.checked = totalRows > 0 && checkedRows === totalRows;
    chkAll.indeterminate = checkedRows > 0 && checkedRows < totalRows;
  }
}

function currentFolderRow() {
  if (!state.boot || state.target.folderId === null) return null;
  return (state.boot.folders || []).filter(function (f) { return f.id === state.target.folderId; })[0] || null;
}

function currentFolderName() {
  if (!state.boot) return '';
  var folder = currentFolderRow();
  if (folder) return folder.name;
  if (state.target.accountId === null) return '聚合收件箱';
  var account = (state.boot.accounts || []).filter(function (a) { return a.id === state.target.accountId; })[0];
  return (account ? (account.name || account.email) : '') + ' · 收件箱';
}

var listReqSeq = 0;

function loadMessages(options) {
  options = options || {};
  var body = $('#listBody');
  if (!body) return Promise.resolve();
  var scrollTop = body.scrollTop;
  if (!options.quiet) body.innerHTML = '<div class="empty">正在加载…</div>';
  var params = {
    page: state.page,
    size: 50,
    filter: state.filter,
    q: state.query
  };
  if (state.target.folderId !== null) params.folder_id = state.target.folderId;
  else {
    if (state.target.accountId !== null) params.account_id = state.target.accountId;
    params.kind = state.target.kind || 'inbox';
  }
  var reqSeq = ++listReqSeq;
  return api('/api/messages', { params: params }).then(function (data) {
    if (reqSeq !== listReqSeq) return;
    state.list = data;
    renderMessageList();
    if (options.quiet) body.scrollTop = scrollTop;
  }).catch(function (err) {
    if (reqSeq !== listReqSeq) return;
    if (options.quiet) return;
    body.innerHTML = '<div class="empty">加载失败：' + esc(err.message) + '</div>';
  });
}

function renderMessageList() {
  var body = $('#listBody');
  if (!body) return;
  var scrollTop = body.scrollTop;
  var data = state.list;
  if (!data || !data.items.length) {
    body.innerHTML = '<div class="empty"><div class="big">没有邮件</div>' +
      '<div>' + esc(currentFolderName()) + ' 中暂时没有符合条件的邮件</div></div>';
    renderPager();
    renderMailSubbar();
    return;
  }

  var groups = [];
  var groupMap = {};
  data.items.forEach(function (item) {
    var bucket = dateBucketLabel(item.date_ts);
    if (!groupMap[bucket]) {
      groupMap[bucket] = { label: bucket, items: [] };
      groups.push(groupMap[bucket]);
    }
    groupMap[bucket].items.push(item);
  });

  var html = '';
  groups.forEach(function (g) {
    html += '<div class="msg-group-head">' + esc(g.label) + '<span>(' + g.items.length + '封)</span></div>';
    html += g.items.map(function (item) {
      var checked = !!state.selection[item.id];
      var preview = String(item.body_preview || '').trim();
      var fromText = item.from_name || item.from_addr || '(未知发件人)';
      var showFolderTag = state.target.accountId === null && item.folder_name;
      return '<div class="msg-row' + (item.is_read ? '' : ' unread') + (checked ? ' is-selected' : '') + '" data-id="' + item.id + '">' +
        '<input type="checkbox" data-check="' + item.id + '"' + (checked ? ' checked' : '') + '>' +
        '<span class="msg-env" title="' + (item.is_read ? '已读' : '未读') + '">' + (item.is_read ? '📭' : '✉️') + '</span>' +
        '<span class="msg-from" title="' + esc(item.from_addr || fromText) + '">' + esc(fromText) + '</span>' +
        '<button type="button" class="star-btn' + (item.is_starred ? ' on' : '') + '" data-star="' + item.id + '" title="星标">' + (item.is_starred ? '★' : '☆') + '</button>' +
        '<span class="msg-content">' +
        (item.is_draft ? '<span class="tag warn">草稿</span>' : '') +
        (showFolderTag ? '<span class="tag gray">' + esc(item.folder_name) + '</span>' : '') +
        '  <span class="msg-subject" title="' + esc(item.subject || '(无主题)') + '">' + esc(item.subject || '(无主题)') + '</span>' +
        (preview ? '  <span class="msg-inline-preview">— ' + esc(preview) + '</span>' : '') +
        '</span>' +
        '<span class="msg-clip">' + (item.has_attach ? '📎' : '') + '</span>' +
        '<span class="msg-date">' + esc(fmtDate(item.date_ts)) + '</span>' +
        '<span class="msg-size">' + esc(fmtCompactSize(item.size)) + '</span>' +
        '</div>';
    }).join('');
  });

  body.innerHTML = html;
  body.scrollTop = scrollTop;
  renderPager();
  renderMailSubbar();
}

function renderPager() {
  var pager = $('#pager');
  if (!pager) return;
  var data = state.list;
  if (!data) { pager.innerHTML = ''; return; }
  var pages = Math.max(1, Math.ceil(data.total / data.size));
  pager.innerHTML = '<span class="pg-info">' + data.page + '/' + pages + '</span>' +
    '<button type="button" class="pg-btn" data-page="prev" title="上一页"' + (data.page <= 1 ? ' disabled' : '') + '>‹</button>' +
    '<button type="button" class="pg-btn" data-page="next" title="下一页"' + (data.page >= pages ? ' disabled' : '') + '>›</button>';
}

function selectedIds() {
  return Object.keys(state.selection).filter(function (k) { return state.selection[k]; }).map(Number);
}

function renderBatchBar() {
  renderMailSubbar();
}

function onListPaneClick(event) {
  var target = event.target;
  var selMode = target.closest('[data-sel]');
  if (selMode) {
    var items = (state.list && state.list.items) || [];
    state.selection = {};
    var mode = selMode.dataset.sel;
    if (mode === 'all') items.forEach(function (m) { state.selection[m.id] = true; });
    else if (mode === 'unread') items.forEach(function (m) { if (!m.is_read) state.selection[m.id] = true; });
    else if (mode === 'starred') items.forEach(function (m) { if (m.is_starred) state.selection[m.id] = true; });
    renderMessageList();
    return;
  }
  if (target.closest('[data-act="toggle-select-all"]')) {
    var chk = $('#chkSelectAll');
    var listItems = (state.list && state.list.items) || [];
    state.selection = {};
    if (chk && chk.checked) {
      listItems.forEach(function (m) { state.selection[m.id] = true; });
    }
    renderMessageList();
    return;
  }
  if (target.closest('[data-act="clear-search"]')) {
    state.query = '';
    state.page = 1;
    renderHeaderStatus();
    loadMessages();
    return;
  }
  if (target.closest('[data-act="mark-page-read"]')) {
    var unreadIds = ((state.list && state.list.items) || []).filter(function (m) { return !m.is_read; }).map(function (m) { return m.id; });
    if (!unreadIds.length) { toast('本页没有未读邮件', ''); return; }
    api('/api/messages/batch', { method: 'POST', body: { ids: unreadIds, action: 'read' } })
      .then(function (data) {
        toast('已将 ' + data.affected + ' 封邮件设为已读', 'ok');
        loadMessages({ quiet: true });
        reload().catch(function () { });
      }).catch(function (err) { toast(err.message, 'err'); });
    return;
  }

  var pageBtn = target.closest('[data-page]');
  if (pageBtn) {
    state.page += pageBtn.dataset.page === 'next' ? 1 : -1;
    state.page = Math.max(1, state.page);
    loadMessages();
    return;
  }
  var filterBtn = target.closest('[data-filter]');
  if (filterBtn) { state.filter = filterBtn.dataset.filter; state.page = 1; renderMail(); renderSidebar(); return; }

  var star = target.closest('[data-star]');
  if (star) {
    event.stopPropagation();
    var id = Number(star.dataset.star);
    var on = star.classList.contains('on');
    api('/api/messages/' + id + '/star', { method: 'POST', body: { is_starred: !on } }).then(function () {
      star.classList.toggle('on', !on);
      star.textContent = !on ? '★' : '☆';
      if (state.list) {
        state.list.items.forEach(function (m) { if (m.id === id) m.is_starred = !on ? 1 : 0; });
      }
    }).catch(function (err) { toast(err.message, 'err'); });
    return;
  }

  var checkbox = target.closest('[data-check]');
  if (checkbox) {
    event.stopPropagation();
    var cid = Number(checkbox.dataset.check);
    state.selection[cid] = checkbox.checked;
    var r = checkbox.closest('.msg-row');
    if (r) r.classList.toggle('is-selected', checkbox.checked);
    renderMailSubbar();
    return;
  }

  var batch = target.closest('[data-batch]');
  if (batch) { handleBatch(batch.dataset.batch); return; }

  if (target.closest('[data-act="do-search"]')) { doSearch(); return; }
  if (target.closest('[data-act="refresh-list"]')) { refreshMailbox({ force: true }); loadMessages(); return; }
  if (target.closest('[data-act="sync-current"]')) { syncCurrent(); return; }
  if (target.closest('[data-act="rename-folder"]')) { promptRenameFolder(); return; }
  if (target.closest('[data-act="delete-folder"]')) { promptDeleteFolder(); return; }
  if (target.closest('[data-act="empty-folder"]')) { promptEmptyFolder(); return; }

  var row = target.closest('.msg-row');
  if (row) {
    var rowId = Number(row.dataset.id);
    var subjNode = $('.msg-subject', row);
    // 默认在新标签页打开阅读，邮件标签页始终保持全局列表浏览态；按住 Ctrl/Cmd 点击则在后台静默打开标签。
    openMessageInTab(rowId, subjNode ? subjNode.textContent : '', {
      background: !!(event.ctrlKey || event.metaKey)
    });
  }
}

function doSearch() {
  var searchEl = $('#globalSearchInput') || $('#searchInput');
  state.query = searchEl ? searchEl.value.trim() : '';
  state.page = 1;
  loadMessages();
}

function handleBatch(action) {
  if (action === 'clear') { state.selection = {}; renderMessageList(); return; }
  var ids = selectedIds();
  if (!ids.length) { toast('请先勾选要操作的邮件', ''); return; }
  if (action === 'move') {
    var folder = currentFolderRow();
    openFolderPicker(function (folderId) {
      api('/api/messages/batch', { method: 'POST', body: { ids: ids, action: 'move', folder_id: folderId } })
        .then(function () { state.selection = {}; toast('已移动', 'ok'); loadMessages(); reload(); })
        .catch(function (err) { toast(err.message, 'err'); });
    }, folder ? folder.account_id : state.target.accountId);
    return;
  }
  if (action === 'delete') {
    var curFolder = currentFolderRow();
    var inTrash = !!(curFolder && curFolder.kind === 'trash');
    var title = inTrash ? '彻底删除邮件' : '删除邮件';
    var promptText = inTrash
      ? '确定要彻底删除选中的 ' + ids.length + ' 封邮件吗？本地 .eml 归档文件将永久移除且不可恢复。'
      : '确定要将选中的 ' + ids.length + ' 封邮件移入「已删除」吗？';
    confirmBox(title, promptText, function () {
      api('/api/messages/batch', { method: 'POST', body: { ids: ids, action: inTrash ? 'purge' : 'delete' } })
        .then(function (data) {
          state.selection = {};
          ids.forEach(function (mid) {
            var rt = findWorkTabByKey('mail-read:' + mid);
            if (rt) closeWorkTab(rt.id);
          });
          toast((inTrash ? '已彻底删除 ' : '已移入「已删除」 ') + data.affected + ' 封', 'ok');
          loadMessages();
          reload();
        })
        .catch(function (err) { toast(err.message, 'err'); });
    });
    return;
  }
  api('/api/messages/batch', { method: 'POST', body: { ids: ids, action: action } })
    .then(function (data) { state.selection = {}; toast('操作完成（' + data.affected + ' 封）', 'ok'); loadMessages(); reload().catch(function () { }); })
    .catch(function (err) { toast(err.message, 'err'); });
}

function openFolderPicker(onPick, accountId) {
  var folders = (state.boot.folders || []).filter(function (f) { return accountId === null || f.account_id === accountId; });
  openModal(modalHeader('选择文件夹') +
    '<div class="modal-body">' + (folders.length ? folders.map(function (f) {
      return '<button class="side-item" data-pick="' + f.id + '"><span class="ico">' +
        (FOLDER_ICONS[f.kind] || '📁') + '</span><span class="label">' + esc(f.name) + '</span></button>';
    }).join('') : '<div class="empty">没有可用文件夹</div>') + '</div>', {
    onMount: function (wrapper) {
      wrapper.addEventListener('click', function (event) {
        var btn = event.target.closest('[data-pick]');
        if (btn) { closeModal(); onPick(Number(btn.dataset.pick)); }
      });
    }
  });
}

function syncCurrent() {
  return triggerMailSync(state.target.accountId !== null ? [state.target.accountId] : null);
}

/* ===================================================================== 邮件阅读标签页 */

function markMessageReadQuietly(msg, paneRoot) {
  if (!msg || msg.is_read) return;
  api('/api/messages/' + msg.id + '/read', { method: 'POST', body: { is_read: true } }).then(function () {
    msg.is_read = 1;
    if (state.list) {
      state.list.items.forEach(function (m) { if (m.id === msg.id) m.is_read = 1; });
      if ($('#listBody')) renderMessageList();
    }
    if (paneRoot) {
      var toggle = $('[data-act="toggle-read"]', paneRoot);
      if (toggle) toggle.textContent = '标为未读';
    }
    if (state.boot) refreshUnreadLocal();
  }).catch(function () { });
}

function refreshUnreadLocal() { reload().catch(function () { }); }

function renderAddrPills(list, isSender) {
  if (!list || !list.length) return '<span class="muted">—</span>';
  return list.map(function (item) {
    var txt = addrText(item);
    return '<span class="addr-pill' + (isSender ? ' is-sender' : '') + '" title="' + esc(txt) + '">' + esc(txt) + '</span>';
  }).join('');
}

function buildReaderHeadHtml(msg) {
  var mt = encodeURIComponent(msg.media_token || '');
  var toList = msg.to || [], ccList = msg.cc || [], bccList = msg.bcc || [];
  var atts = msg.attachments || [];
  var attTotalSize = atts.reduce(function (s, a) { return s + (Number(a.size) || 0); }, 0);
  var attNames = atts.map(function (a) { return a.filename || '附件'; }).slice(0, 3).join('、');
  var inTrash = msg.folder_kind === 'trash';

  var html = '' +
    '<div class="read-toolbar">' +
    '  <button type="button" class="btn small" data-act="back-to-list">« 返回</button>' +
    '  <button type="button" class="btn small primary" data-act="reply">回复</button>' +
    '  <button type="button" class="btn small" data-act="reply-all">回复全部</button>' +
    '  <button type="button" class="btn small" data-act="forward">转发</button>' +
    (msg.is_draft ? '  <button type="button" class="btn small netease-outline" data-act="edit-draft">继续编辑</button>' : '') +
    '  <button type="button" class="btn small" data-act="delete-msg">' + (inTrash ? '彻底删除' : '删除') + '</button>' +
    '  <div class="dd-wrap">' +
    '    <button type="button" class="btn small" data-dd-toggle="1">标记为 <span class="dd-caret">▾</span></button>' +
    '    <div class="dd-menu">' +
    '      <button type="button" class="dd-item" data-act="toggle-read">' + (msg.is_read ? '标为未读' : '标为已读') + '</button>' +
    '      <button type="button" class="dd-item" data-act="toggle-star">' + (msg.is_starred ? '取消星标' : '加星标') + '</button>' +
    '    </div>' +
    '  </div>' +
    '  <button type="button" class="btn small" data-act="move-msg">移动到…</button>' +
    '  <div class="dd-wrap">' +
    '    <button type="button" class="btn small" data-dd-toggle="1">更多 <span class="dd-caret">▾</span></button>' +
    '    <div class="dd-menu">' +
    '      <a class="dd-item" href="/api/messages/' + msg.id + '/raw?_mt=' + mt + '">⬇ 下载原邮件 (.eml)</a>' +
    '      <div class="dd-sep"></div>' +
    '      <button type="button" class="dd-item" data-act="close-read">关闭当前标签</button>' +
    '    </div>' +
    '  </div>' +
    '  <div class="spacer"></div>' +
    '  <span class="tag gray">' + esc(msg.account_email || '') + (msg.folder_name ? ' · ' + esc(msg.folder_name) : '') + '</span>' +
    '</div>' +

    '<div class="read-head">' +
    '  <div class="read-subject-row">' +
    '    <h2 class="read-subject">' + esc(msg.subject || '(无主题)') + '</h2>' +
    '    <button type="button" class="star-btn' + (msg.is_starred ? ' on' : '') + '" data-act="toggle-star" title="星标">' + (msg.is_starred ? '★' : '☆') + '</button>' +
    '    <button type="button" class="link-btn" data-act="toggle-recipients">精简信息 ▴</button>' +
    '  </div>' +
    '  <div class="read-meta-table">' +
    '    <div class="rm-row"><span class="rm-label">发件人：</span><span class="rm-val">' + renderAddrPills(msg.from ? [msg.from] : [], true) + '</span></div>' +
    '    <div class="rm-row rm-extra"><span class="rm-label">收件人：</span><span class="rm-val">' + renderAddrPills(toList, false) + '</span></div>' +
    (ccList.length ? '    <div class="rm-row rm-extra"><span class="rm-label">抄　送：</span><span class="rm-val">' + renderAddrPills(ccList, false) + '</span></div>' : '') +
    (bccList.length ? '    <div class="rm-row rm-extra"><span class="rm-label">密　送：</span><span class="rm-val">' + renderAddrPills(bccList, false) + '</span></div>' : '') +
    '    <div class="rm-row"><span class="rm-label">时　间：</span><span class="rm-val">' + esc(fmtFull(msg.date_ts)) + ' <span class="muted">(' + esc(fmtSize(msg.size)) + ')</span></span></div>' +
    (atts.length ? '    <div class="rm-row"><span class="rm-label">附　件：</span><span class="rm-val">' + atts.length + ' 个（' + esc(attNames) + (atts.length > 3 ? ' 等' : '') + ' · ' + esc(fmtSize(attTotalSize)) + '） <button type="button" class="link-btn" data-act="scroll-attach">查看附件</button></span></div>' : '') +
    '  </div>' +
    '</div>';

  if (msg.remote_images) {
    html += '<div class="read-banner"><span>此邮件包含 ' + msg.remote_images + ' 张外部图片，已默认阻止以避免被追踪。</span>' +
      '<button type="button" class="btn small" data-act="show-images">显示图片</button></div>';
  }
  return html;
}

function buildReaderAttachHtml(msg) {
  var atts = (msg && msg.attachments) || [];
  if (!atts.length) return '';
  var mt = encodeURIComponent(msg.media_token || '');
  var totalSize = atts.reduce(function (s, a) { return s + (Number(a.size) || 0); }, 0);
  var cards = atts.map(function (a) {
    var name = a.filename || '附件';
    var badge = fileBadgeFor(name);
    var canPrev = !!(window.FnmailPreview && window.FnmailPreview.canPreview(name));
    var canWps = !!(window.FnmailPreview && window.FnmailPreview.canWpsOffice && window.FnmailPreview.canWpsOffice(name));
    var canG = !!(window.FnmailPreview && window.FnmailPreview.canGoogleOffice && window.FnmailPreview.canGoogleOffice(name));
    var wpsReady = !!(state.boot && state.boot.wps && state.boot.wps.ready);
    var gReady = !!(state.boot && state.boot.google && state.boot.google.authorized);
    var dlUrl = '/api/messages/' + msg.id + '/parts/' + a.part_index + '?_mt=' + mt;
    return '<div class="attach-card" data-act="' + (canPrev ? 'attach-preview' : 'attach-menu') + '" data-index="' + a.part_index + '" data-name="' + esc(name) + '" data-size="' + esc(fmtSize(a.size)) + '">' +
      '  <span class="file-badge ' + badge.cls + '">' + esc(badge.text) + '</span>' +
      '  <div class="attach-card-info">' +
      '    <div class="attach-card-name" title="' + esc(name) + '">' + esc(name) + '</div>' +
      '    <div class="attach-card-meta">' +
      '      <span>' + esc(fmtSize(a.size)) + '</span>' +
      '      <span class="attach-card-links">' +
      (canPrev ? '<button type="button" data-act="attach-preview" data-index="' + a.part_index + '" data-name="' + esc(name) + '" data-size="' + esc(fmtSize(a.size)) + '">预览</button>' : '') +
      (canWps ? '<button type="button"' + (wpsReady ? ' class="is-ready"' : '') + ' data-act="attach-wps" data-index="' + a.part_index + '" data-name="' + esc(name) + '">金山文档</button>' : '') +
      (canG ? '<button type="button"' + (gReady ? ' class="is-ready"' : '') + ' data-act="attach-google" data-index="' + a.part_index + '" data-name="' + esc(name) + '">Google 编辑</button>' : '') +
      '        <a href="' + esc(dlUrl) + '" data-act="attach-download">下载</a>' +
      '        <button type="button" data-act="attach-menu" data-index="' + a.part_index + '" data-name="' + esc(name) + '">更多</button>' +
      '      </span>' +
      '    </div>' +
      '  </div>' +
      '</div>';
  }).join('');

  return '<div class="attach-showcase">' +
    '  <div class="attach-showcase-head"><span>📎 附件（' + atts.length + ' 个 · 共 ' + esc(fmtSize(totalSize)) + '）</span></div>' +
    '  <div class="attach-cards">' + cards + '</div>' +
    '</div>';
}

function openMessageInTab(id, subjectHint, opts) {
  opts = opts || {};
  var key = 'mail-read:' + id;
  var existing = findWorkTabByKey(key);
  if (existing) {
    if (!opts.background) activateWorkTab(existing.id);
    return existing;
  }
  var tabFrame = null;
  var tabCtx = { msg: null, allowImages: false };
  var opened = openWorkTab({
    key: key,
    icon: '✉️',
    title: subjectHint || '加载邮件…',
    cls: 'reader-tab',
    background: !!opts.background,
    html: '<div class="reader-tab-head" style="display:contents"><div class="empty">正在读取邮件…</div></div>' +
      '<div class="read-body"></div>' +
      '<div class="reader-tab-foot hidden"></div>',
    onClose: function () {
      if (tabFrame) {
        try { tabFrame.setAttribute('src', 'about:blank'); } catch (e) { }
        if (tabFrame.parentNode) tabFrame.parentNode.removeChild(tabFrame);
        tabFrame = null;
      }
    }
  });
  var panel = opened.panel;
  var tabId = opened.id;

  function ensureTabFrame(url) {
    var holder = $('.read-body', panel);
    if (!holder) return null;
    if (!tabFrame) {
      tabFrame = document.createElement('iframe');
      tabFrame.setAttribute('sandbox', 'allow-popups allow-popups-to-escape-sandbox');
    }
    if (tabFrame.parentNode !== holder) holder.appendChild(tabFrame);
    if (tabFrame.getAttribute('src') !== url) tabFrame.setAttribute('src', url);
    return tabFrame;
  }

  function renderTabReader() {
    var msg = tabCtx.msg;
    if (!msg) return;
    var mt = encodeURIComponent(msg.media_token || '');
    var url = '/api/messages/' + msg.id + '/body?images=' + (tabCtx.allowImages ? 1 : 0) + '&_mt=' + mt;
    var headBox = $('.reader-tab-head', panel);
    if (headBox) headBox.innerHTML = buildReaderHeadHtml(msg);
    if (tabCtx.allowImages) {
      var banner = $('.read-banner', panel);
      if (banner) banner.remove();
    }
    ensureTabFrame(url);
    var footBox = $('.reader-tab-foot', panel);
    if (footBox) {
      var attachHtml = buildReaderAttachHtml(msg);
      footBox.innerHTML = attachHtml;
      if (footBox.classList && typeof footBox.classList.toggle === 'function') {
        footBox.classList.toggle('hidden', !attachHtml);
      }
    }
  }

  panel.addEventListener('click', function (event) {
    var btn = event.target.closest('[data-act]');
    if (!btn) return;
    if (btn.dataset.act === 'attach-download') {
      // 允许原生 <a> 下载并阻止冒泡触发卡片预览
      event.stopPropagation();
      return;
    }
    dispatchReaderAction(btn.dataset.act, btn, {
      msg: tabCtx.msg,
      paneEl: panel,
      setAllowImages: function () { tabCtx.allowImages = true; },
      ensureFrame: ensureTabFrame,
      rerender: renderTabReader,
      closeReader: function () { closeWorkTab(tabId); }
    });
  });

  api('/api/messages/' + id).then(function (data) {
    var tab = getWorkTab(tabId);
    if (!tab) return;
    tabCtx.msg = data.message;
    tab.folderId = data.message.folder_id || null;
    setWorkTabTitle(tabId, data.message.subject || '(无主题)');
    renderTabReader();
    markMessageReadQuietly(data.message, panel);
  }).catch(function (err) {
    var headBox = $('.reader-tab-head', panel);
    if (headBox) headBox.innerHTML = '<div class="empty">读取失败：' + esc(err.message) + '</div>';
  });
  return opened;
}

function replyTargetText(msg) {
  var rt = String((msg && msg.reply_to) || '').trim();
  if (rt) return rt;
  return addrText(msg && msg.from);
}

function buildReplyAllTargets(msg) {
  var selfEmail = String((msg && msg.account_email) || '').trim().toLowerCase();
  if (!selfEmail && state.boot && state.boot.accounts) {
    var acc = state.boot.accounts.filter(function (a) { return a.id === msg.account_id; })[0];
    if (acc && acc.email) selfEmail = String(acc.email).trim().toLowerCase();
  }
  var seen = {};
  if (selfEmail) seen[selfEmail] = true;

  var toOut = [];
  var ccOut = [];
  function pushUnique(targetArr, entry) {
    var formatted = typeof entry === 'string' ? entry.trim() : addrText(entry);
    if (!formatted) return;
    var mail = extractAddrEmail(entry) || formatted.toLowerCase();
    if (seen[mail]) return;
    seen[mail] = true;
    targetArr.push(formatted);
  }

  var fromMail = extractAddrEmail(msg.from);
  var primary = parseAddressInput(replyTargetText(msg));
  if (fromMail && fromMail === selfEmail && !String(msg.reply_to || '').trim()) {
    // 对自己发出的邮件点「回复全部」：收件人沿用原收件人，抄送沿用原抄送
    (msg.to || []).forEach(function (item) { pushUnique(toOut, item); });
    (msg.cc || []).forEach(function (item) { pushUnique(ccOut, item); });
  } else {
    primary.forEach(function (item) { pushUnique(toOut, item); });
    (msg.to || []).forEach(function (item) { pushUnique(ccOut, item); });
    (msg.cc || []).forEach(function (item) { pushUnique(ccOut, item); });
    if (!toOut.length && ccOut.length) {
      toOut.push(ccOut.shift());
    }
  }
  if (!toOut.length && primary.length) {
    toOut.push(primary[0]);
  }
  return { to: toOut.join(', '), cc: ccOut.join(', ') };
}

function dispatchReaderAction(act, btn, rctx) {
  var msg = rctx.msg;
  if (act === 'close-read') { rctx.closeReader(); return; }
  if (act === 'back-to-list') { openMailTab({ reloadList: false }); return; }
  if (!msg) return;
  var mt = encodeURIComponent(msg.media_token || '');
  if (act === 'scroll-attach') {
    var foot = rctx.paneEl && $('.reader-tab-foot', rctx.paneEl);
    if (foot && typeof foot.scrollIntoView === 'function') foot.scrollIntoView({ behavior: 'smooth', block: 'end' });
    return;
  }
  if (act === 'attach-preview') {
    var pIdx = Number(btn.dataset.index);
    var pName = btn.dataset.name || '附件';
    var pSize = btn.dataset.size || '';
    if (window.FnmailPreview) {
      window.FnmailPreview.open({
        name: pName,
        sizeText: pSize,
        url: '/api/messages/' + msg.id + '/parts/' + pIdx + '?inline=1&_mt=' + mt,
        downloadUrl: '/api/messages/' + msg.id + '/parts/' + pIdx + '?_mt=' + mt,
        messageId: msg.id,
        partIndex: pIdx,
        accountId: msg.account_id,
        msg: msg
      });
    }
    return;
  }
  if (act === 'attach-wps') {
    openWpsOfficeTab({
      messageId: msg.id,
      partIndex: Number(btn.dataset.index),
      accountId: msg.account_id,
      name: btn.dataset.name || '附件',
      msg: msg
    });
    return;
  }
  if (act === 'attach-google') {
    openGoogleOfficeTab({
      messageId: msg.id,
      partIndex: Number(btn.dataset.index),
      accountId: msg.account_id,
      name: btn.dataset.name || '附件',
      msg: msg
    });
    return;
  }
  if (act === 'attach-menu') {
    openAttachmentMenu(msg, Number(btn.dataset.index), btn.dataset.name);
    return;
  }
  if (act === 'toggle-recipients') {
    var head = $('.read-head', rctx.paneEl);
    if (!head) return;
    var compact = head.classList.toggle('is-compact');
    btn.textContent = compact ? '详细信息 ▾' : '精简信息 ▴';
    return;
  }
  if (act === 'show-images') {
    rctx.setAllowImages();
    rctx.ensureFrame('/api/messages/' + msg.id + '/body?images=1&_mt=' + mt);
    var banner = $('.read-banner', rctx.paneEl);
    if (banner) banner.remove();
    return;
  }
  if (act === 'toggle-star') {
    api('/api/messages/' + msg.id + '/star', { method: 'POST', body: { is_starred: !msg.is_starred } }).then(function () {
      msg.is_starred = msg.is_starred ? 0 : 1;
      rctx.rerender();
      if ($('#listBody')) loadMessages({ quiet: true });
    }).catch(function (err) { toast(err.message, 'err'); });
    return;
  }
  if (act === 'toggle-read') {
    api('/api/messages/' + msg.id + '/read', { method: 'POST', body: { is_read: !msg.is_read } }).then(function () {
      msg.is_read = msg.is_read ? 0 : 1;
      rctx.rerender();
      if ($('#listBody')) loadMessages({ quiet: true });
      reload().catch(function () { });
    }).catch(function (err) { toast(err.message, 'err'); });
    return;
  }
  if (act === 'move-msg') {
    openFolderPicker(function (folderId) {
      api('/api/messages/' + msg.id + '/move', { method: 'POST', body: { folder_id: folderId } }).then(function () {
        toast('已移动', 'ok');
        rctx.closeReader();
        if ($('#listBody')) loadMessages({ quiet: true });
        reload().catch(function () { });
      }).catch(function (err) { toast(err.message, 'err'); });
    }, msg.account_id);
    return;
  }
  if (act === 'delete-msg') {
    var inTrash = msg.folder_kind === 'trash';
    if (inTrash) {
      confirmBox('彻底删除邮件', '确定要彻底删除这封邮件吗？本地 .eml 归档文件将永久删除且不可恢复。', function () {
        api('/api/messages/' + msg.id + '/delete?purge=1', { method: 'POST' }).then(function () {
          toast('已彻底删除', 'ok');
          rctx.closeReader();
          if ($('#listBody')) loadMessages({ quiet: true });
          reload().catch(function () { });
        }).catch(function (err) { toast(err.message, 'err'); });
      });
    } else {
      api('/api/messages/' + msg.id + '/delete', { method: 'POST' }).then(function () {
        toast('已移入「已删除」', 'ok');
        rctx.closeReader();
        if ($('#listBody')) loadMessages({ quiet: true });
        reload().catch(function () { });
      }).catch(function (err) { toast(err.message, 'err'); });
    }
    return;
  }
  if (act === 'edit-draft') {
    openCompose({
      mode: 'draft',
      accountId: msg.account_id, draftId: msg.id,
      to: addrList(msg.to), cc: addrList(msg.cc), bcc: addrList(msg.bcc),
      subject: msg.subject,
      html: (msg.draft && msg.draft.html) || '',
      text: (msg.draft && msg.draft.text) || '',
      attachments: (msg.draft && msg.draft.attachments) || []
    });
    return;
  }
  if (act === 'reply' || act === 'reply-all' || act === 'forward') {
    var subject = msg.subject || '';
    if (act === 'reply' || act === 'reply-all') {
      var targets = act === 'reply-all'
        ? buildReplyAllTargets(msg)
        : { to: replyTargetText(msg), cc: '' };
      openCompose({
        mode: act,
        accountId: msg.account_id,
        to: targets.to,
        cc: targets.cc,
        subject: /^re:/i.test(subject) ? subject : 'Re: ' + subject,
        html: quoteHtml(msg, false),
        inReplyTo: msg.message_id || '',
        references: (msg.references ? msg.references + ' ' : '') + (msg.message_id || '')
      });
    } else {
      var refAttachments = (msg.attachments || []).map(function (a) {
        return {
          ref_message_id: msg.id,
          part_index: a.part_index,
          filename: a.filename || '附件',
          content_type: a.content_type || 'application/octet-stream',
          size: a.size || 0
        };
      });
      openCompose({
        mode: 'forward',
        accountId: msg.account_id,
        subject: /^fwd:/i.test(subject) ? subject : 'Fwd: ' + subject,
        html: quoteHtml(msg, true),
        attachments: refAttachments
      });
    }
  }
}

/* ===================================================================== 附件操作 */

// 飞牛桌面里的页面可以借助官方 JS SDK 调起宿主能力（用系统默认应用打开文件）。
// SDK 是 ESM 包，这里用动态 import 懒加载；独立浏览器中没有宿主，能力探测会失败，
// 所有失败路径都退化成「下载」，保证附件始终能被取走。
var fnosSdkPromise = null;

function loadFnOsSdk() {
  if (!fnosSdkPromise) {
    fnosSdkPromise = import('/vendor/trim-web-app.js').then(function (mod) {
      var Ctor = mod && (mod.TrimApp || mod.default);
      return Ctor ? new Ctor() : null;
    }).catch(function () { return null; });
  }
  return fnosSdkPromise;
}

// isStandaloneWeb 为 true 表示页面跑在独立浏览器里，没有宿主可以调起。
function sdkHasHost(sdk) {
  return !!(sdk && sdk.isStandaloneWeb === false && typeof sdk.openFile === 'function');
}

// 桌面窗口里的这一页持有宿主能力，把「用系统默认应用打开」挂到 window 上，
// 好让由本页 window.open 出来的独立标签页借道调用（同源，可直接跨窗口访问）。
window.__fnmailHostOpenFile = function (path) {
  return loadFnOsSdk().then(function (sdk) {
    if (!sdkHasHost(sdk)) throw new Error('当前环境无法调起系统应用');
    return Promise.resolve(sdk.openFile(path));
  });
};

// 独立网页（浏览器直连 IP:端口）自己是顶层窗口，没有宿主；但若它是由桌面窗口里的
// 「独立打开」按钮弹出的，window.opener 仍指向那个带宿主的窗口且与本页同源，于是可以
// 借它调起系统应用。手动输入网址打开时没有 opener，只能下载。
function openerHostOpenFile() {
  var opener = null;
  try { opener = window.opener; } catch (e) { opener = null; }
  if (!opener || opener === window) return null;
  try {
    var fn = opener.__fnmailHostOpenFile;
    return typeof fn === 'function' ? fn : null;
  } catch (e) {
    return null; // 跨域取不到，视为不可借道
  }
}

function triggerDownload(url) {
  var link = document.createElement('a');
  link.href = url;
  link.rel = 'noopener';
  document.body.appendChild(link);
  link.click();
  link.remove();
}

// 「借道桌面窗口打开」时的弹窗拦截提示是否不再显示，记在本地。
var ATTACH_TIP_KEY = 'fnmail_attach_host_tip';

function attachTipMuted() {
  try { return localStorage.getItem(ATTACH_TIP_KEY) === 'off'; } catch (e) { return false; }
}

function muteAttachTip() {
  try { localStorage.setItem(ATTACH_TIP_KEY, 'off'); } catch (e) { /* 隐私模式下忽略 */ }
}

// 独立网页里「借道桌面窗口打开」时，真正新开窗口的是那个桌面窗口，用户当前这一次点击
// 的手势传不过去，浏览器容易把弹出的窗口当成广告拦下来，表现为「点了没反应」。首次使用
// 时说清楚，并提供「以后不再提示」的选择。
function openAttachHostTip(proceed) {
  openModal(modalHeader('关于「用 NAS 默认应用打开」') +
    '<div class="modal-body">' +
    '<p>本页是在独立浏览器标签中打开的，飞牛系统的运行环境并不在这里，所以要<b>借道</b>打开它的那个飞牛桌面窗口来调起系统应用。</p>' +
    '<p>这样一来，真正的文件窗口是由桌面窗口新开的，浏览器可能把它判为弹出窗口而拦下来，表现为<b>点按后没有反应</b>。</p>' +
    '<p>同时请注意：<b>允许弹窗，以及查看 / 在线编辑文件，都要回到飞牛桌面所在的那个页面（标签页）去操作</b>，文件会在那里打开。</p>' +
    '<p>如果遇到点按没反应，请在浏览器地址栏右侧的「弹出窗口已被拦截」图标中允许本 NAS 地址弹出窗口，再回到飞牛桌面所在页面重试一次即可。</p>' +
    '</div>' +
    '<div class="modal-foot">' +
    '<label class="tip-mute"><input type="checkbox" id="attachTipMute"> 以后不再提示</label>' +
    '<div class="spacer"></div>' +
    '<button class="btn ghost" data-tip="cancel">取消</button>' +
    '<button class="btn primary" data-tip="go">继续打开</button>' +
    '</div>', {
    onMount: function (wrapper) {
      wrapper.addEventListener('click', function (event) {
        var pick = event.target.closest('[data-tip]');
        if (!pick) return;
        var box = $('#attachTipMute', wrapper);
        if (box && box.checked) muteAttachTip();
        closeModal();
        if (pick.dataset.tip === 'go') proceed();
      });
    }
  });
}

function openAttachmentMenu(msg, index, name) {
  var label = name || '附件';
  var mt = encodeURIComponent(msg.media_token || '');
  var downloadUrl = '/api/messages/' + msg.id + '/parts/' + index + '?_mt=' + mt;
  var previewUrl = '/api/messages/' + msg.id + '/parts/' + index + '?inline=1&_mt=' + mt;
  // 预览完全在浏览器里渲染，跟有没有飞牛宿主无关，所以放在最前面。
  var canPreview = !!(window.FnmailPreview && window.FnmailPreview.canPreview(label));
  var canWps = !!(window.FnmailPreview && window.FnmailPreview.canWpsOffice && window.FnmailPreview.canWpsOffice(label));
  var canGoogle = !!(window.FnmailPreview && window.FnmailPreview.canGoogleOffice && window.FnmailPreview.canGoogleOffice(label));
  loadFnOsSdk().then(function (sdk) {
    var selfHosted = sdkHasHost(sdk);
    var canOpen = selfHosted || !!openerHostOpenFile();
    var hint = selfHosted
      ? '「打开」会交给飞牛系统的默认应用处理，打开方式与文件管理一致（Office 文档将直接进入在线编辑）。'
      : (canOpen
        ? '本页是独立网页，自身无法调起系统应用；将借道打开它的飞牛桌面窗口来打开该附件，文件也会显示在那个页面里。'
        : '本页是用网址 / IP 直接打开的，浏览器里没有飞牛系统的运行环境，因此无法调起 NAS 上的应用来在线打开附件。' +
          '若想在线打开，请在飞牛桌面窗口中进入本应用（或在桌面窗口内点「独立打开」打开本页），再点按附件即可选择「用 NAS 默认应用打开」；' +
          '现在也可以直接下载到本地后再打开。');
    openModal(modalHeader('附件') +
      '<div class="modal-body">' +
      '<div class="attach-target"><span>📎</span><span class="name" title="' + esc(label) + '">' + esc(label) + '</span></div>' +
      '<div class="attach-actions">' +
      (canPreview ? '<button class="btn primary block" data-attach="preview">在线预览</button>' : '') +
      (canPreview ? '<div class="hint">「在线预览」直接在本页渲染，不需要 NAS 上的 Office / PDF 应用，也不会上传文件。</div>' : '') +
      (canWps ? '<button class="btn block" data-attach="wps">📄 用金山在线文档打开（预览 / 编辑）</button>' : '') +
      (canWps ? '<div class="hint">通过金山文档个人云盘或 WPS WebOffice 回调模式进行在线预览与编辑，编辑完可直接下载、回复/发新邮件或存到 NAS。</div>' : '') +
      (canGoogle ? '<button class="btn block" data-attach="google">☁️ 用 Google 在线 Office 打开（预览 / 编辑）</button>' : '') +
      (canGoogle ? '<div class="hint">将附件上传至本人授权的 Google 云端进行在线预览与编辑，编辑完可直接下载、回复/发新邮件或存到 NAS。</div>' : '') +
      (canOpen ? '<button class="btn' + (canPreview ? '' : ' primary') + ' block" data-attach="open">用 NAS 默认应用打开</button>' : '') +
      '<button class="btn block" data-attach="download">直接下载</button>' +
      '<div class="hint">' + hint + '</div>' +
      '</div>' +
      '</div>' +
      '<div class="modal-foot"><div class="spacer"></div>' +
      '<button class="btn ghost" data-act="close-modal">关闭</button></div>', {
      onMount: function (wrapper) {
        wrapper.addEventListener('click', function (event) {
          var pick = event.target.closest('[data-attach]');
          if (!pick) return;
          var mode = pick.dataset.attach;
          if (mode === 'preview') {
            closeModal();
            window.FnmailPreview.open({
              name: label,
              url: previewUrl,
              downloadUrl: downloadUrl,
              messageId: msg.id,
              partIndex: index,
              accountId: msg.account_id,
              msg: msg
            });
            return;
          }
          if (mode === 'wps') {
            closeModal();
            openWpsOfficeTab({
              messageId: msg.id,
              partIndex: index,
              accountId: msg.account_id,
              name: label,
              msg: msg
            });
            return;
          }
          if (mode === 'google') {
            closeModal();
            openGoogleOfficeTab({
              messageId: msg.id,
              partIndex: index,
              accountId: msg.account_id,
              name: label,
              msg: msg
            });
            return;
          }
          closeModal();
          if (mode === 'download') { triggerDownload(downloadUrl); return; }
          // 借道桌面窗口时，先说明弹窗可能被拦截，再实际调起；用户可选不再提示。
          if (!selfHosted && !attachTipMuted()) {
            openAttachHostTip(function () { openAttachmentByHost(msg, index, label, downloadUrl); });
            return;
          }
          openAttachmentByHost(msg, index, label, downloadUrl);
        });
      }
    });
  });
}

function openAttachmentByHost(msg, index, label, downloadUrl) {
  toast('正在准备「' + label + '」…');
  api('/api/messages/' + msg.id + '/parts/' + index + '/export', { method: 'POST' })
    .then(function (data) {
      return loadFnOsSdk().then(function (sdk) {
        if (sdkHasHost(sdk)) return Promise.resolve(sdk.openFile(data.path));
        var bridge = openerHostOpenFile();
        if (bridge) return Promise.resolve(bridge(data.path));
        throw new Error('当前环境无法调起系统应用');
      });
    })
    .then(function () { toast('已用系统默认应用打开', 'ok'); })
    .catch(function (err) {
      toast((err && err.message ? err.message : '打开失败') + '，已改为下载', 'err');
      triggerDownload(downloadUrl);
    });
}


function quoteHtml(msg, withHeader) {
  var head = '';
  if (withHeader) {
    head = '<div><br></div><div>---------- 转发的邮件 ----------</div>' +
      '<div>发件人：' + esc(addrText(msg.from)) + '</div>' +
      '<div>收件人：' + esc(addrList(msg.to)) + '</div>' +
      (msg.cc && msg.cc.length ? '<div>抄送：' + esc(addrList(msg.cc)) + '</div>' : '') +
      '<div>日期：' + esc(fmtFull(msg.date_ts)) + '</div>' +
      '<div>主题：' + esc(msg.subject || '') + '</div><div><br></div>';
  } else {
    head = '<div><br></div><div style="color:#5c6470;font-size:12px">在 ' + esc(fmtFull(msg.date_ts)) + '，' +
      esc(addrText(msg.from)) + ' 写道：</div>';
  }
  var content = msg.quote_html
    ? msg.quote_html
    : (msg.text ? esc(msg.text).replace(/\n/g, '<br>') : '');
  var body = '<blockquote style="margin:4px 0 0 8px;padding-left:12px;border-left:2px solid #dfe3e8">' +
    (content || '<span style="color:#8b939f">（原邮件无正文内容）</span>') + '</blockquote>';
  return head + body;
}

/* ===================================================================== 写信 */

function signatureHtml(sig) {
  var clean = String(sig || '').replace(/^\r?\n+|\r?\n+$/g, '');
  if (!clean.trim()) return '';
  return '<div class="fnmail-sig" data-fnmail-sig="1"><div><br></div><div>-- </div><div>' +
    esc(clean).replace(/\r?\n/g, '<br>') + '</div></div>';
}

function stripSignatureFromHtml(editor) {
  if (!editor) return '';
  var clone = editor.cloneNode(true);
  Array.prototype.forEach.call(clone.querySelectorAll('[data-fnmail-sig]'), function (node) {
    if (node.parentNode) node.parentNode.removeChild(node);
  });
  return clone.innerHTML.trim();
}

function confirmComposeExit(onSaveAndClose, onDiscard) {
  openModal(
    modalHeader('未保存的邮件') +
    '<div class="modal-body">当前写信标签页中有尚未保存的内容，请选择处理方式：</div>' +
    '<div class="modal-foot">' +
    '  <button class="btn primary" data-cmp-exit="save">保存草稿并关闭</button>' +
    '  <button class="btn danger" data-cmp-exit="discard">不保存直接关闭</button>' +
    '  <div class="spacer"></div>' +
    '  <button class="btn ghost" data-act="close-modal">继续编辑</button>' +
    '</div>',
    {
      onMount: function (wrapper) {
        wrapper.addEventListener('click', function (event) {
          var pick = event.target.closest('[data-cmp-exit]');
          if (!pick) return;
          closeModal();
          if (pick.dataset.cmpExit === 'save') onSaveAndClose();
          else if (pick.dataset.cmpExit === 'discard') onDiscard();
        });
      }
    }
  );
}

function openCompose(opts) {
  opts = opts || {};
  var accounts = (state.boot && state.boot.accounts) || [];
  if (!accounts.length) { toast('请先添加邮箱账号', 'err'); setView('accounts'); return; }

  if (opts.draftId) {
    var existingDraftTab = findWorkTabByKey('compose-draft:' + opts.draftId);
    if (existingDraftTab) {
      activateWorkTab(existingDraftTab.id);
      return;
    }
  }

  var accountId = opts.accountId || state.target.accountId || accounts[0].id;
  if (!accounts.some(function (a) { return a.id === accountId; })) accountId = accounts[0].id;
  var compose = {
    accountId: accountId,
    draftId: opts.draftId || null,
    attachments: (opts.attachments || []).slice(),
    pendingAttach: [],
    inReplyTo: opts.inReplyTo || '',
    references: opts.references || ''
  };

  function accountSignature(accId) {
    return (accounts.filter(function (a) { return a.id === Number(accId); })[0] || {}).signature || '';
  }

  var composeMode = opts.mode || (compose.draftId ? 'draft' : 'new');
  var composeIcon = (composeMode === 'reply' || composeMode === 'reply-all')
    ? '↩️'
    : (composeMode === 'forward' ? '↪️' : (compose.draftId ? '📝' : '✏️'));

  function composeTitleFor(subj) {
    var s = String(subj || '').trim();
    var cleanRe = s.replace(/^(?:re|回复)\s*[:：]\s*/i, '').trim();
    var cleanFwd = s.replace(/^(?:fwd?|转发)\s*[:：]\s*/i, '').trim();
    if (composeMode === 'reply') return '回复：' + (cleanRe || '无主题');
    if (composeMode === 'reply-all') return '回复全部：' + (cleanRe || '无主题');
    if (composeMode === 'forward') return '转发：' + (cleanFwd || '无主题');
    if (compose.draftId) return s ? ('草稿：' + s) : '编辑草稿';
    return s ? ('写信：' + s) : '写邮件';
  }

  var signature = accountSignature(accountId);
  var initialHtml = opts.html || (opts.text ? esc(opts.text).replace(/\r?\n/g, '<br>') : '');
  var checkDirtyFn = null;
  var saveAndCloseFn = null;

  var opened = openWorkTab({
    key: compose.draftId ? ('compose-draft:' + compose.draftId) : '',
    icon: composeIcon,
    title: composeTitleFor(opts.subject),
    cls: 'compose-tab',
    html:
      '<div class="compose-workspace">' +
      '  <div class="compose-main">' +
      '    <div class="compose-topbar">' +
      '      <button type="button" class="btn small primary" data-cmp="send">➤ 发 送</button>' +
      '      <button type="button" class="btn small" data-cmp="save-draft">存草稿</button>' +
      '      <button type="button" class="btn small ghost" data-tab-close-self="1">取 消</button>' +
      '      <div class="spacer"></div>' +
      '      <button type="button" class="cmp-toggle-link" data-cmp="toggle-cc">添加抄送</button>' +
      '      <button type="button" class="cmp-toggle-link" data-cmp="toggle-bcc">添加密送</button>' +
      '      <button type="button" class="cmp-toggle-link is-active" data-cmp="toggle-contacts" title="展开/收起右侧通讯录">📒 通讯录</button>' +
      '    </div>' +
      '    <div class="compose-form">' +
      '      <div class="compose-line">' +
      '        <span class="compose-label">收件人</span>' +
      '        <div class="compose-input-wrap">' +
      '          <textarea data-cmp-el="to" class="addr-box compose-bare-input" rows="1" spellcheck="false" placeholder="输入姓名或邮箱，多人用逗号分隔">' +
      esc(opts.to || '') + '</textarea>' +
      '        </div>' +
      '      </div>' +
      '      <div class="compose-line hidden" data-cmp-el="ccRow">' +
      '        <span class="compose-label">抄　送</span>' +
      '        <div class="compose-input-wrap">' +
      '          <input data-cmp-el="cc" class="compose-bare-input" type="text" value="' + esc(opts.cc || '') + '" placeholder="抄送邮箱，多人用逗号分隔">' +
      '        </div>' +
      '      </div>' +
      '      <div class="compose-line hidden" data-cmp-el="bccRow">' +
      '        <span class="compose-label">密　送</span>' +
      '        <div class="compose-input-wrap">' +
      '          <input data-cmp-el="bcc" class="compose-bare-input" type="text" value="' + esc(opts.bcc || '') + '" placeholder="密送邮箱，多人用逗号分隔">' +
      '        </div>' +
      '      </div>' +
      '      <div class="compose-line">' +
      '        <span class="compose-label">主　题</span>' +
      '        <div class="compose-input-wrap">' +
      '          <input data-cmp-el="subject" class="compose-bare-input" type="text" value="' + esc(opts.subject || '') + '" placeholder="请输入邮件主题">' +
      '        </div>' +
      '      </div>' +
      '      <div class="compose-attach-strip">' +
      '        <button type="button" class="compose-attach-link" data-cmp="add-attach">📎 添加附件</button>' +
      '        <input data-cmp-el="file" type="file" multiple class="hidden">' +
      '        <span class="muted" style="font-size:11.5px">支持将文件直接拖入本页面任意位置</span>' +
      '        <div class="chips" data-cmp-el="attachChips"></div>' +
      '      </div>' +
      '      <div class="compose-editor-card">' +
      '        <div class="editor-toolbar">' +
      '          <button type="button" data-cmd="bold" title="加粗"><b>B</b></button>' +
      '          <button type="button" data-cmd="italic" title="斜体"><i>I</i></button>' +
      '          <button type="button" data-cmd="underline" title="下划线"><u>U</u></button>' +
      '          <span class="tb-sep"></span>' +
      '          <select class="tb-select" data-style="fontName" title="字体">' +
      '            <option value="">字体</option>' +
      '            <option value="Microsoft YaHei">微软雅黑</option>' +
      '            <option value="SimSun">宋体</option>' +
      '            <option value="SimHei">黑体</option>' +
      '            <option value="KaiTi">楷体</option>' +
      '            <option value="FangSong">仿宋</option>' +
      '            <option value="Arial">Arial</option>' +
      '            <option value="Times New Roman">Times New Roman</option>' +
      '            <option value="Courier New">Courier New</option>' +
      '          </select>' +
      '          <select class="tb-select" data-style="fontSize" title="字号（像素）">' +
      '            <option value="">字号</option>' +
      '            <option value="12">12</option>' +
      '            <option value="14">14</option>' +
      '            <option value="16">16</option>' +
      '            <option value="18">18</option>' +
      '            <option value="20">20</option>' +
      '            <option value="24">24</option>' +
      '            <option value="32">32</option>' +
      '          </select>' +
      '          <label class="tb-color" title="文字颜色">字色' +
      '            <input type="color" data-style="foreColor" value="#d93025"></label>' +
      '          <label class="tb-color" title="文字底色 / 高亮">底色' +
      '            <input type="color" data-style="backColor" value="#fff3a3"></label>' +
      '          <span class="tb-sep"></span>' +
      '          <button type="button" data-cmd="insertUnorderedList" title="项目符号">• 列表</button>' +
      '          <button type="button" data-cmd="insertOrderedList" title="编号列表">1. 列表</button>' +
      '          <button type="button" data-cmd="createLink" title="插入链接">链接</button>' +
      '          <span class="tb-sep"></span>' +
      '          <button type="button" data-tbl-toggle="1" title="插入表格 / 表格设置">▦ 表格</button>' +
      '          <button type="button" data-cmd="removeFormat" title="清除格式">清格式</button>' +
      '          <div class="tbl-panel hidden" data-cmp-el="tblPanel"></div>' +
      '        </div>' +
      '        <div class="editor" data-cmp-el="body" contenteditable="true" data-placeholder="在此输入邮件正文…"></div>' +
      '      </div>' +
      '    </div>' +
      '    <div class="compose-bottombar">' +
      '      <button type="button" class="btn small primary" data-cmp="send">发 送</button>' +
      '      <button type="button" class="btn small ghost" data-tab-close-self="1">取 消</button>' +
      '      <span class="compose-sender-pick"><span>发件人：</span>' +
      '        <select data-cmp-el="account">' +
      accounts.map(function (a) {
        return '<option value="' + a.id + '"' + (a.id === accountId ? ' selected' : '') + '>' +
          esc(a.email || a.name) + (a.display_name ? '（' + esc(a.display_name) + '）' : '') + '</option>';
      }).join('') +
      '        </select>' +
      '      </span>' +
      '      <div class="spacer"></div>' +
      '      <span class="hint" data-cmp-el="status"></span>' +
      '    </div>' +
      '  </div>' +
      '  <aside class="compose-aside" data-cmp-el="aside">' +
      '    <div class="compose-aside-head"><span>通讯录</span><button type="button" class="side-sec-btn" data-cmp="toggle-contacts" title="收起通讯录">×</button></div>' +
      '    <div class="compose-aside-search"><input type="search" data-cmp-el="asideSearch" placeholder="查找联系人…"></div>' +
      '    <button type="button" class="compose-self-btn" data-cmp="mail-self">✉️ 给自己写一封信</button>' +
      '    <div class="compose-tree" data-cmp-el="asideTree"><div class="hint" style="padding:10px">正在加载联系人…</div></div>' +
      '  </aside>' +
      '</div>',
    beforeClose: function (proceed) {
      if (checkDirtyFn && checkDirtyFn()) {
        confirmComposeExit(
          function () { if (saveAndCloseFn) saveAndCloseFn(proceed); },
          proceed
        );
        return false;
      }
      return true;
    },
    onMount: function (wrapper, tabId) {
      function cmpEl(name) { return $('[data-cmp-el="' + name + '"]', wrapper); }
      var editor = cmpEl('body');
      var subjectInput = cmpEl('subject');
      var addrBox = cmpEl('to');
      var ccBox = cmpEl('cc');
      var bccBox = cmpEl('bcc');
      var ccRow = cmpEl('ccRow');
      var bccRow = cmpEl('bccRow');
      var aside = cmpEl('aside');
      var asideSearch = cmpEl('asideSearch');
      var asideTree = cmpEl('asideTree');
      var activeRecipientBox = addrBox;

      var sigBlock = signatureHtml(signature);
      var body = initialHtml || '';
      if (!opts.draftId) {
        if (!body && sigBlock) {
          body = '<div><br></div>' + sigBlock;
        } else if (body && sigBlock) {
          body = '<div><br></div>' + sigBlock + body;
        }
      }
      editor.innerHTML = body;

      var caretRange = null;
      var toolbar = $('.editor-toolbar', wrapper);
      var tblPanel = cmpEl('tblPanel');
      var initialSnapshot = '';

      function snapshotCompose() {
        return JSON.stringify({
          to: (addrBox && addrBox.value.trim()) || '',
          cc: (ccBox && ccBox.value.trim()) || '',
          bcc: (bccBox && bccBox.value.trim()) || '',
          subject: (subjectInput && subjectInput.value.trim()) || '',
          body: stripSignatureFromHtml(editor),
          attach: (compose.attachments || []).map(function (a) {
            return (a.ref_message_id || '') + ':' + (a.part_index !== undefined ? a.part_index : '') + ':' + (a.staged_id || '') + ':' + (a.filename || '') + ':' + (a.size || 0);
          })
        });
      }

      function syncDirtyState() {
        if (!initialSnapshot) return;
        setWorkTabDirty(tabId, snapshotCompose() !== initialSnapshot);
      }

      function syncSubjectTitle() {
        setWorkTabTitle(tabId, composeTitleFor(subjectInput ? subjectInput.value : ''));
      }

      function setCcVisible(show) {
        if (!ccRow) return;
        ccRow.classList.toggle('hidden', !show);
        var btn = $('[data-cmp="toggle-cc"]', wrapper);
        if (btn) btn.textContent = show ? '删除抄送' : '添加抄送';
      }

      function setBccVisible(show) {
        if (!bccRow) return;
        bccRow.classList.toggle('hidden', !show);
        var btn = $('[data-cmp="toggle-bcc"]', wrapper);
        if (btn) btn.textContent = show ? '删除密送' : '添加密送';
      }

      function renderAttachChips() {
        var chips = cmpEl('attachChips');
        if (!chips) return;
        var pending = (compose.pendingAttach || []).map(function (name) {
          return '<span class="chip pending">' + esc(name) + ' <span class="muted">准备中…</span></span>';
        }).join('');
        chips.innerHTML = compose.attachments.map(function (item, index) {
          return '<span class="chip">' + esc(item.filename) + ' <span class="muted">' + esc(fmtSize(item.size)) + '</span>' +
            '<button type="button" data-rm-attach="' + index + '">×</button></span>';
        }).join('') + pending;
        $$('[data-rm-attach]', chips).forEach(function (btn) {
          btn.onclick = function () {
            compose.attachments.splice(Number(btn.dataset.rmAttach), 1);
            renderAttachChips();
            syncDirtyState();
          };
        });
      }

      function appendRecipientTo(box, valueStr) {
        var target = box || addrBox;
        if (!target || !valueStr) return;
        var existingParts = parseAddressInput(target.value);
        var targetMail = extractAddrEmail(valueStr);
        var exists = existingParts.some(function (p) {
          var pm = extractAddrEmail(p);
          return pm && targetMail && pm === targetMail;
        });
        if (exists) {
          toast('该联系人已在当前栏位中', '');
          return;
        }
        existingParts.push(valueStr);
        target.value = existingParts.join(', ');
        if (target === addrBox) autoGrowAddrBox(addrBox);
        if (target === ccBox) setCcVisible(true);
        if (target === bccBox) setBccVisible(true);
        syncDirtyState();
        target.focus();
      }

      function renderAsideContacts(list) {
        if (!asideTree) return;
        var q = ((asideSearch && asideSearch.value) || '').trim().toLowerCase();
        var filtered = (list || []).filter(function (c) {
          if (!c.email) return false;
          if (!q) return true;
          return (c.name || '').toLowerCase().indexOf(q) >= 0 ||
            (c.email || '').toLowerCase().indexOf(q) >= 0 ||
            (c.company || '').toLowerCase().indexOf(q) >= 0;
        });
        if (!filtered.length) {
          asideTree.innerHTML = '<div class="hint" style="padding:10px">' + (q ? '未找到匹配联系人' : '通讯录暂无联系人') + '</div>';
          return;
        }
        var groups = [];
        var groupMap = {};
        var favs = filtered.filter(function (c) { return !!c.is_favorite; });
        if (favs.length) groups.push({ title: '常用联系人', items: favs });

        var ungrouped = [];
        filtered.forEach(function (c) {
          var gs = c.groups || [];
          if (!gs.length) { ungrouped.push(c); return; }
          gs.forEach(function (gName) {
            if (!groupMap[gName]) {
              groupMap[gName] = { title: gName, items: [] };
              groups.push(groupMap[gName]);
            }
            groupMap[gName].items.push(c);
          });
        });
        if (ungrouped.length) groups.push({ title: groups.length ? '其他联系人' : '全部联系人', items: ungrouped });

        asideTree.innerHTML = groups.map(function (g) {
          return '<div class="ct-group">' +
            '  <button type="button" class="ct-group-btn" data-ct-grp="1"><span class="ct-arrow">▾</span><span>' + esc(g.title) + '</span><span class="ct-cnt">' + g.items.length + '</span></button>' +
            '  <div class="ct-group-items">' +
            g.items.map(function (c) {
              var formatted = addrText({ name: c.name || '', addr: c.email });
              return '<button type="button" class="ct-leaf-btn" data-ct-pick="' + esc(formatted) + '" title="点击添加到收件栏：' + esc(formatted) + '">' +
                '<span class="ct-leaf-name">' + esc(c.name || c.email) + '</span>' +
                (c.name ? '<span class="ct-leaf-mail">' + esc(c.email) + '</span>' : '') +
                '</button>';
            }).join('') +
            '  </div>' +
            '</div>';
        }).join('');
      }

      function rememberCaret() {
        var saved = captureEditorRange(editor);
        if (saved) caretRange = saved;
      }
      function recallCaret() {
        caretRange = restoreEditorRange(editor, caretRange);
        return caretRange;
      }
      editor.addEventListener('keyup', rememberCaret);
      editor.addEventListener('mouseup', rememberCaret);
      editor.addEventListener('input', function () { rememberCaret(); syncDirtyState(); });
      editor.addEventListener('blur', rememberCaret);
      editor.addEventListener('paste', function (event) { handleEditorPaste(event, editor); syncDirtyState(); });

      toolbar.addEventListener('mousedown', function (event) {
        if (event.target.closest('button')) event.preventDefault();
      });
      toolbar.addEventListener('click', function (event) {
        if (event.target.closest('[data-tbl-toggle]')) {
          tblPanel.classList.toggle('hidden');
          return;
        }
        var tblBtn = event.target.closest('[data-tbl]');
        if (!tblBtn) return;
        event.preventDefault();
        var act = tblBtn.dataset.tbl;
        var ok = applyTableAction(editor, editorTableContext(editor, caretRange), act, tblPanel);
        if (ok) {
          rememberCaret();
          syncDirtyState();
        } else {
          toast('请先把光标放进表格，再调整行 / 列、框线或底色', 'err');
        }
      });
      $$('[data-style]', toolbar).forEach(function (ctl) {
        var applyStyle = function () {
          applyEditorStyle(editor, caretRange, ctl.dataset.style, ctl.value);
          rememberCaret();
          syncDirtyState();
          if (ctl.tagName === 'SELECT') ctl.selectedIndex = 0;
        };
        ctl.addEventListener('change', applyStyle);
        if (ctl.type === 'color') ctl.addEventListener('input', applyStyle);
      });
      renderTablePanel(tblPanel, function (rows, cols) {
        tblPanel.classList.add('hidden');
        insertEditorTable(editor, caretRange, rows, cols);
        rememberCaret();
        syncDirtyState();
      });

      wrapper.addEventListener('click', function (event) {
        var grpBtn = event.target.closest('[data-ct-grp]');
        if (grpBtn) {
          var itemsWrap = grpBtn.nextElementSibling;
          var arrow = grpBtn.querySelector('.ct-arrow');
          if (itemsWrap) {
            var collapsed = itemsWrap.classList.toggle('is-collapsed');
            if (arrow) arrow.textContent = collapsed ? '▸' : '▾';
          }
          return;
        }
        var pickBtn = event.target.closest('[data-ct-pick]');
        if (pickBtn) {
          appendRecipientTo(activeRecipientBox || addrBox, pickBtn.dataset.ctPick);
          return;
        }
        var cmdBtn = event.target.closest('[data-cmd]');
        if (cmdBtn) {
          event.preventDefault();
          var cmd = cmdBtn.dataset.cmd;
          recallCaret();
          if (cmd === 'createLink') {
            var href = prompt('请输入链接地址', 'https://');
            if (href) document.execCommand('createLink', false, href);
          } else {
            document.execCommand(cmd, false, null);
          }
          syncDirtyState();
          return;
        }
        var action = event.target.closest('[data-cmp]');
        if (!action) return;
        var act = action.dataset.cmp;
        if (act === 'toggle-cc') {
          var nextCc = ccRow && ccRow.classList.contains('hidden');
          setCcVisible(nextCc);
          if (nextCc && ccBox) ccBox.focus();
          else if (ccBox) { ccBox.value = ''; syncDirtyState(); }
          return;
        }
        if (act === 'toggle-bcc') {
          var nextBcc = bccRow && bccRow.classList.contains('hidden');
          setBccVisible(nextBcc);
          if (nextBcc && bccBox) bccBox.focus();
          else if (bccBox) { bccBox.value = ''; syncDirtyState(); }
          return;
        }
        if (act === 'toggle-contacts') {
          if (!aside) return;
          var isNarrow = typeof window !== 'undefined' && window.innerWidth && window.innerWidth <= 860;
          if (isNarrow) {
            aside.classList.toggle('is-mobile-open');
          } else {
            var hidden = aside.classList.toggle('is-collapsed');
            var topCtBtn = $('[data-cmp="toggle-contacts"].cmp-toggle-link', wrapper);
            if (topCtBtn) topCtBtn.classList.toggle('is-active', !hidden);
          }
          return;
        }
        if (act === 'add-attach') {
          var fInput = cmpEl('file');
          if (fInput) { fInput.value = ''; fInput.click(); }
          return;
        }
        if (act === 'mail-self') {
          var curAcc = accounts.filter(function (a) { return a.id === Number(compose.accountId); })[0] || accounts[0];
          if (curAcc && curAcc.email) {
            appendRecipientTo(activeRecipientBox || addrBox, addrText({ name: curAcc.display_name || curAcc.name || '', addr: curAcc.email }));
          }
          return;
        }
        if (act === 'send') { sendComposeTab(wrapper, compose, tabId, false); return; }
        if (act === 'save-draft') {
          sendComposeTab(wrapper, compose, tabId, true, function () {
            initialSnapshot = snapshotCompose();
            setWorkTabDirty(tabId, false);
            syncSubjectTitle();
          });
        }
      });

      function addComposeFiles(files, autoSubject) {
        var list = Array.prototype.slice.call(files || []);
        if (!list.length) return;
        list.forEach(function (file) {
          var reader = new FileReader();
          reader.onload = function () {
            var dataUrl = String(reader.result);
            compose.attachments.push({
              filename: file.name,
              content_type: file.type || 'application/octet-stream',
              size: file.size,
              data: dataUrl.indexOf(',') >= 0 ? dataUrl.split(',')[1] : dataUrl
            });
            renderAttachChips();
            syncDirtyState();
          };
          reader.readAsDataURL(file);
        });
        if (autoSubject && subjectInput && !subjectInput.value.trim()) {
          subjectInput.value = list[0].name;
          syncSubjectTitle();
        }
      }

      cmpEl('file').addEventListener('change', function (event) {
        addComposeFiles(event.target.files, false);
        event.target.value = '';
      });

      function dragHasFiles(event) {
        var dt = event.dataTransfer;
        if (!dt) return false;
        var types = dt.types || [];
        for (var i = 0; i < types.length; i++) {
          if (types[i] === 'Files') return true;
        }
        return !!(dt.files && dt.files.length);
      }
      wrapper.addEventListener('dragenter', function (event) {
        if (!dragHasFiles(event)) return;
        event.preventDefault();
        wrapper.classList.add('drag-over');
      });
      wrapper.addEventListener('dragover', function (event) {
        if (!dragHasFiles(event)) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = 'copy';
      });
      wrapper.addEventListener('dragleave', function (event) {
        if (wrapper.contains(event.relatedTarget)) return;
        wrapper.classList.remove('drag-over');
      });
      wrapper.addEventListener('drop', function (event) {
        if (!dragHasFiles(event)) return;
        event.preventDefault();
        wrapper.classList.remove('drag-over');
        addComposeFiles(event.dataTransfer.files, true);
      });

      cmpEl('account').addEventListener('change', function () {
        compose.accountId = Number(this.value);
        var nextSig = signatureHtml(accountSignature(compose.accountId));
        var existingSig = editor.querySelector('[data-fnmail-sig]');
        if (existingSig) {
          if (nextSig) existingSig.outerHTML = nextSig;
          else existingSig.remove();
        } else if (nextSig && !compose.draftId) {
          var holder = document.createElement('div');
          holder.innerHTML = nextSig;
          var sigEl = holder.firstElementChild;
          var firstQuote = editor.querySelector('blockquote');
          if (firstQuote && firstQuote.parentNode === editor) {
            editor.insertBefore(sigEl, firstQuote);
          } else {
            editor.appendChild(sigEl);
          }
        }
      });

      [addrBox, ccBox, bccBox].forEach(function (box) {
        if (box) {
          attachContactSuggest(box);
          box.addEventListener('focus', function () { activeRecipientBox = box; });
          box.addEventListener('input', syncDirtyState);
        }
      });
      if (subjectInput) {
        subjectInput.addEventListener('input', function () {
          syncSubjectTitle();
          syncDirtyState();
        });
      }
      if (asideSearch) {
        asideSearch.addEventListener('input', function () {
          renderAsideContacts(suggestContacts || []);
        });
      }
      loadSuggestContacts().then(function (list) {
        renderAsideContacts(list);
      });
      addrBox.addEventListener('input', function () { autoGrowAddrBox(addrBox); });
      autoGrowAddrBox(addrBox);

      if (opts.cc && String(opts.cc).trim()) setCcVisible(true);
      if (opts.bcc && String(opts.bcc).trim()) setBccVisible(true);
      renderAttachChips();

      initialSnapshot = snapshotCompose();
      checkDirtyFn = function () {
        return snapshotCompose() !== initialSnapshot;
      };
      saveAndCloseFn = function (afterClose) {
        sendComposeTab(wrapper, compose, tabId, true, function () {
          initialSnapshot = snapshotCompose();
          setWorkTabDirty(tabId, false);
          afterClose();
        });
      };
    }
  });
  return opened;
}

/* 收件人框自动增高：1 行起步，随内容长高，最多 ADDR_BOX_ROWS 行，再多就在框内滚动。
   上限按实际行高 + 内边距 + 边框换算，避免写死像素值在缩放/不同字体下错位。
   行数压到 3 行，把省下的高度留给下方正文编辑器。 */
var ADDR_BOX_ROWS = 3;

function autoGrowAddrBox(box) {
  if (!box) return;
  var style = window.getComputedStyle(box);
  var lineHeight = parseFloat(style.lineHeight) || 20;
  var chrome = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom) +
    parseFloat(style.borderTopWidth) + parseFloat(style.borderBottomWidth);
  var maxHeight = Math.round(lineHeight * ADDR_BOX_ROWS + chrome);
  box.style.height = 'auto';
  var needed = box.scrollHeight + parseFloat(style.borderTopWidth) + parseFloat(style.borderBottomWidth);
  box.style.height = Math.min(needed, maxHeight) + 'px';
  box.style.overflowY = needed - maxHeight > 1 ? 'auto' : 'hidden';
}

/* ===================================================================== 正文编辑器 */

/* 记录 / 还原正文里的光标位置。点工具栏、取色器或表格面板都会让编辑区失焦，
   不还原的话「改字号」「插表格」就会落到错误的位置。 */
function captureEditorRange(editor) {
  var sel = window.getSelection();
  if (!sel || !sel.rangeCount) return null;
  var range = sel.getRangeAt(0);
  if (range.startContainer !== editor && !editor.contains(range.startContainer)) return null;
  return range.cloneRange();
}

function restoreEditorRange(editor, range) {
  var work = range;
  if (!work) {
    // 没有记录到位置时退到正文末尾，保证命令仍然有落点。
    work = document.createRange();
    work.selectNodeContents(editor);
    work.collapse(false);
  }
  editor.focus();
  var sel = window.getSelection();
  sel.removeAllRanges();
  sel.addRange(work);
  return work;
}

/* 字体、文字颜色、文字底色用 execCommand；字号它只认 1~7 档、给不了像素值，
   所以字号单独用 <span style="font-size:Npx"> 包一层。 */
function applyEditorStyle(editor, range, kind, value) {
  if (!value) return;
  restoreEditorRange(editor, range);
  if (kind === 'fontSize') {
    wrapEditorSelection('font-size', value + 'px');
    return;
  }
  document.execCommand('styleWithCSS', false, true);
  if (kind === 'fontName') document.execCommand('fontName', false, value);
  else if (kind === 'foreColor') document.execCommand('foreColor', false, value);
  else if (kind === 'backColor') document.execCommand('backColor', false, value);
}

function wrapEditorSelection(prop, value) {
  var sel = window.getSelection();
  if (!sel || !sel.rangeCount) return;
  var range = sel.getRangeAt(0);
  var span = document.createElement('span');
  span.style[prop] = value;
  if (range.collapsed) {
    // 没选中文字时插入零宽字符并把光标停在 span 内，做到「先设字号再输入」。
    span.appendChild(document.createTextNode('\u200b'));
    range.insertNode(span);
    var caret = document.createRange();
    caret.setStart(span.firstChild, 1);
    caret.collapse(true);
    sel.removeAllRanges();
    sel.addRange(caret);
    return;
  }
  try {
    range.surroundContents(span);
  } catch (err) {
    span.appendChild(range.extractContents());
    range.insertNode(span);
  }
  var next = document.createRange();
  next.selectNodeContents(span);
  sel.removeAllRanges();
  sel.addRange(next);
}

/* ---------------------------------------------------------------- 表格 */

var TABLE_CELL_STYLE = 'border:1px solid #c9d2de;padding:5px 9px;min-width:44px;vertical-align:top;';
var TABLE_BORDER_PRESETS = {
  thin: '1px solid #c9d2de',
  medium: '2px solid #94a3b8',
  dashed: '1px dashed #94a3b8',
  double: '3px double #94a3b8',
  none: 'none'
};
var TABLE_GRID_ROWS = 6;
var TABLE_GRID_COLS = 8;
var COLOR_HEX = /^#[0-9a-fA-F]{6}$/;

function editorTableContext(editor, range) {
  var node = range ? range.startContainer : null;
  if (!node) {
    var sel = window.getSelection();
    node = sel && sel.rangeCount ? sel.getRangeAt(0).startContainer : null;
  }
  if (!node) return { table: null, cell: null };
  if (node.nodeType === 3) node = node.parentNode;
  if (!node || node.nodeType !== 1 || (node !== editor && !editor.contains(node))) {
    return { table: null, cell: null };
  }
  var cell = node.closest('td, th');
  var table = cell ? cell.closest('table') : node.closest('table');
  return { table: table || null, cell: cell || null };
}

function focusEditorCell(editor, cell) {
  if (!cell) return null;
  editor.focus();
  var range = document.createRange();
  range.selectNodeContents(cell);
  range.collapse(true);
  var sel = window.getSelection();
  sel.removeAllRanges();
  sel.addRange(range);
  return range;
}

function buildEditorTableHtml(rows, cols) {
  var tds = '';
  for (var c = 0; c < cols; c++) tds += '<td style="' + TABLE_CELL_STYLE + '"><br></td>';
  var trs = '';
  for (var r = 0; r < rows; r++) trs += '<tr>' + tds + '</tr>';
  return '<table style="border-collapse:collapse;margin:6px 0"><tbody>' + trs + '</tbody></table>';
}

function insertEditorTable(editor, range, rows, cols) {
  var work = restoreEditorRange(editor, range);
  if (!work.collapsed) work.deleteContents();
  var holder = document.createElement('div');
  holder.innerHTML = buildEditorTableHtml(rows, cols) + '<p><br></p>';
  var table = holder.querySelector('table');
  var frag = document.createDocumentFragment();
  while (holder.firstChild) frag.appendChild(holder.firstChild);
  work.insertNode(frag);
  if (table && table.rows[0] && table.rows[0].cells[0]) focusEditorCell(editor, table.rows[0].cells[0]);
}

function editorTableRows(table) {
  return Array.prototype.slice.call(table.rows);
}

function applyTableAction(editor, ctx, act, panel) {
  if (act === 'row-add') return tableInsertRow(editor, ctx);
  if (act === 'row-del') return tableDeleteRow(editor, ctx);
  if (act === 'col-add') return tableInsertColumn(editor, ctx);
  if (act === 'col-del') return tableDeleteColumn(editor, ctx);
  if (act === 'drop') return tableRemove(editor, ctx);
  if (!ctx.table) return false;
  if (act === 'border-cell' || act === 'border-table') {
    var borderSel = panel ? panel.querySelector('[data-tbl-el="border"]') : null;
    return applyTableBorder(ctx, borderSel ? borderSel.value : 'thin', act === 'border-cell' ? 'cell' : 'table');
  }
  if (act === 'bg-cell' || act === 'bg-table') {
    var bg = panel ? panel.querySelector('[data-tbl-el="bg"]') : null;
    if (!bg || !COLOR_HEX.test(bg.value)) return false;
    return applyTableBackground(ctx, bg.value, act === 'bg-cell' ? 'cell' : 'table');
  }
  return false;
}

function tableInsertRow(editor, ctx) {
  if (!ctx.table) return false;
  var refRow = ctx.cell ? ctx.cell.parentNode : ctx.table.rows[ctx.table.rows.length - 1];
  if (!refRow) refRow = null;
  var index = refRow ? refRow.rowIndex + 1 : ctx.table.rows.length;
  var count = refRow ? refRow.cells.length : 1;
  var row = ctx.table.insertRow(index);
  for (var i = 0; i < count; i++) {
    var src = refRow && refRow.cells[i] ? refRow.cells[i] : null;
    var td = row.insertCell(-1);
    // 新单元格沿用参考行的框线与底色，插入后不用再重新刷一遍样式。
    td.setAttribute('style', (src && src.getAttribute('style')) || TABLE_CELL_STYLE);
    td.innerHTML = '<br>';
  }
  focusEditorCell(editor, row.cells[0]);
  return true;
}

function tableDeleteRow(editor, ctx) {
  if (!ctx.table) return false;
  var row = ctx.cell ? ctx.cell.parentNode : null;
  if (!row) return false;
  if (ctx.table.rows.length <= 1) return tableRemove(editor, ctx);
  var next = row.nextElementSibling || row.previousElementSibling;
  row.parentNode.removeChild(row);
  if (next && next.cells && next.cells.length) focusEditorCell(editor, next.cells[0]);
  return true;
}

function tableInsertColumn(editor, ctx) {
  if (!ctx.table) return false;
  var want = ctx.cell ? ctx.cell.cellIndex + 1 : 0;
  editorTableRows(ctx.table).forEach(function (row) {
    var index = Math.min(want, row.cells.length);
    var src = row.cells[Math.min(Math.max(index - 1, 0), row.cells.length - 1)] || null;
    var td = row.insertCell(index);
    td.setAttribute('style', (src && src.getAttribute('style')) || TABLE_CELL_STYLE);
    td.innerHTML = '<br>';
  });
  var first = ctx.table.rows[0];
  if (first && first.cells.length) {
    focusEditorCell(editor, first.cells[Math.min(want, first.cells.length - 1)]);
  }
  return true;
}

function tableDeleteColumn(editor, ctx) {
  if (!ctx.table || !ctx.cell) return false;
  var index = ctx.cell.cellIndex;
  var rows = editorTableRows(ctx.table);
  if (rows[0] && rows[0].cells.length <= 1) return tableRemove(editor, ctx);
  rows.forEach(function (row) { if (row.cells[index]) row.deleteCell(index); });
  var first = ctx.table.rows[0];
  if (first && first.cells.length) {
    focusEditorCell(editor, first.cells[Math.min(index, first.cells.length - 1)]);
  }
  return true;
}

function tableRemove(editor, ctx) {
  if (!ctx.table) return false;
  var host = ctx.table.parentNode;
  ctx.table.parentNode.removeChild(ctx.table);
  if (host) {
    var range = document.createRange();
    range.selectNodeContents(host);
    range.collapse(false);
    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
  }
  editor.focus();
  return true;
}

function tableTargetCells(ctx, scope) {
  if (scope === 'cell') return ctx.cell ? [ctx.cell] : [];
  if (!ctx.table) return [];
  var cells = [];
  editorTableRows(ctx.table).forEach(function (row) {
    Array.prototype.forEach.call(row.cells, function (cell) { cells.push(cell); });
  });
  return cells;
}

/* 框线与底色都写成单元格的内联样式：邮件客户端不加载外部 CSS，只有内联样式才带得过去。 */
function applyTableBorder(ctx, preset, scope) {
  var border = TABLE_BORDER_PRESETS[preset];
  if (border === undefined) return false;
  var cells = tableTargetCells(ctx, scope);
  if (!cells.length) return false;
  cells.forEach(function (cell) { cell.style.border = border; });
  if (ctx.table) ctx.table.style.borderCollapse = 'collapse';
  return true;
}

function applyTableBackground(ctx, color, scope) {
  var cells = tableTargetCells(ctx, scope);
  if (!cells.length) return false;
  cells.forEach(function (cell) { cell.style.backgroundColor = color; });
  return true;
}

function renderTablePanel(panel, onPick) {
  if (!panel) return;
  panel.innerHTML = '' +
    '<div class="tbl-row tbl-head">按住选行列，点一下即插入 <b data-tbl-el="pickLabel"></b></div>' +
    '<div class="tbl-grid" data-tbl-el="grid"></div>' +
    '<div class="tbl-row">' +
    '  <button data-tbl="row-add" title="在当前行下方插入一行">＋行</button>' +
    '  <button data-tbl="row-del" title="删除当前行">－行</button>' +
    '  <button data-tbl="col-add" title="在当前列右侧插入一列">＋列</button>' +
    '  <button data-tbl="col-del" title="删除当前列">－列</button>' +
    '  <button data-tbl="drop" class="danger" title="删除整个表格">删除表格</button>' +
    '</div>' +
    '<div class="tbl-row"><label>框线</label>' +
    '  <select data-tbl-el="border">' +
    '    <option value="thin">细实线</option>' +
    '    <option value="medium">粗实线</option>' +
    '    <option value="dashed">虚线</option>' +
    '    <option value="double">双线</option>' +
    '    <option value="none">无框线</option>' +
    '  </select>' +
    '  <button data-tbl="border-cell">单元格</button>' +
    '  <button data-tbl="border-table">整表</button>' +
    '</div>' +
    '<div class="tbl-row"><label>底色</label>' +
    '  <input type="color" data-tbl-el="bg" value="#fff3cd">' +
    '  <button data-tbl="bg-cell">单元格</button>' +
    '  <button data-tbl="bg-table">整表</button>' +
    '</div>' +
    '<div class="hint">先把光标放进表格再调整；从 Excel / Word 粘进来的表格同样可以这样改。</div>';
  initTableGrid(panel.querySelector('[data-tbl-el="grid"]'), panel.querySelector('[data-tbl-el="pickLabel"]'), onPick);
}

function initTableGrid(grid, label, onPick) {
  if (!grid || !label) return;
  var html = '';
  for (var r = 1; r <= TABLE_GRID_ROWS; r++) {
    for (var c = 1; c <= TABLE_GRID_COLS; c++) html += '<i data-cell="' + r + '-' + c + '"></i>';
  }
  grid.style.gridTemplateColumns = 'repeat(' + TABLE_GRID_COLS + ', 16px)';
  grid.innerHTML = html;
  var cells = $$('[data-cell]', grid);

  function highlight(rows, cols) {
    cells.forEach(function (cell) {
      var pos = cell.dataset.cell.split('-');
      cell.classList.toggle('on', Number(pos[0]) <= rows && Number(pos[1]) <= cols);
    });
    label.textContent = rows + ' × ' + cols;
  }
  function locate(event) {
    var cell = event.target.closest('[data-cell]');
    if (!cell) return null;
    var pos = cell.dataset.cell.split('-');
    highlight(Number(pos[0]), Number(pos[1]));
    return [Number(pos[0]), Number(pos[1])];
  }
  grid.addEventListener('mouseover', locate);
  grid.addEventListener('mouseleave', function () { highlight(2, 3); });
  grid.addEventListener('click', function (event) {
    var pos = locate(event);
    if (pos) onPick(pos[0], pos[1]);
  });
  highlight(2, 3);
}

/* Excel / Word 复制过来的表格带着 <style>、条件注释和 mso-* 私有样式，直接插入会
   让结构难以维护。这里把样式拍平到元素上，只保留常见排版属性，并强制表格合并边框。 */
var PASTE_STYLE_PROPS = [
  'color', 'background-color', 'font-family', 'font-size', 'font-weight', 'font-style',
  'text-decoration', 'text-align', 'vertical-align', 'white-space', 'line-height',
  'padding', 'margin', 'width', 'height',
  'border-color', 'border-width', 'border-style', 'border-collapse'
];
var PASTE_KEEP_ATTRS = ['href', 'src', 'alt', 'colspan', 'rowspan', 'width', 'height', 'align', 'valign'];

function normalizePastedHtml(html) {
  var box = document.createElement('div');
  box.innerHTML = String(html || '').replace(/<!--[\s\S]*?-->/g, '');
  Array.prototype.forEach.call(box.querySelectorAll('script,style,meta,link,title,iframe,object,embed'), function (node) {
    node.parentNode.removeChild(node);
  });
  Array.prototype.forEach.call(box.querySelectorAll('*'), function (el) {
    var keepStyles = [];
    PASTE_STYLE_PROPS.forEach(function (prop) {
      var value = el.style.getPropertyValue(prop);
      if (!value) return;
      if (/expression|javascript:|url\s*\(/i.test(value)) return;
      keepStyles.push(prop + ':' + value.replace(/windowtext/gi, '#000000').trim());
    });
    var keepAttrs = {};
    PASTE_KEEP_ATTRS.forEach(function (name) {
      if (el.hasAttribute(name)) keepAttrs[name] = el.getAttribute(name);
    });
    // 先清空属性再按白名单写回，class / id / mso 私有标记一并丢掉。
    Array.prototype.slice.call(el.attributes).forEach(function (attr) {
      el.removeAttribute(attr.name);
    });
    Object.keys(keepAttrs).forEach(function (name) { el.setAttribute(name, keepAttrs[name]); });
    if (keepStyles.length) el.setAttribute('style', keepStyles.join(';'));
    if (el.tagName === 'TABLE') {
      el.style.borderCollapse = 'collapse';
      el.style.margin = '6px 0';
    }
  });
  return box.innerHTML;
}

function handleEditorPaste(event, editor) {
  var clip = event.clipboardData || window.clipboardData;
  if (!clip || !clip.getData) return;
  var html = clip.getData('text/html');
  if (!html) return;  // 纯文本交给浏览器默认粘贴
  event.preventDefault();
  document.execCommand('styleWithCSS', false, true);
  document.execCommand('insertHTML', false, normalizePastedHtml(html));
  editor.focus();
}

function collectCompose(editor) {
  var html = editor.innerHTML;
  var text = editor.innerText || '';
  if (!text.trim() && !html.replace(/<[^>]*>/g, '').trim()) {
    html = '';
  }
  return { html: html, text: text };
}

/* ===================================================================== 收件人联想 */

// 写信时在收件人 / 抄送 / 密送里输入姓名或邮箱前缀，自动从通讯录里给出候选。
var suggestContacts = null;

function loadSuggestContacts() {
  return api('/api/contacts').then(function (data) {
    suggestContacts = (data && data.contacts) || [];
    return suggestContacts;
  }).catch(function () { return suggestContacts || []; });
}

function suggestCandidates(word) {
  var q = (word || '').trim().toLowerCase();
  if (!q || !suggestContacts) return [];
  var hits = [];
  suggestContacts.forEach(function (c) {
    var name = (c.name || '').toLowerCase();
    var email = (c.email || '').toLowerCase();
    var nameAt = name.indexOf(q);
    var mailAt = email.indexOf(q);
    if (nameAt < 0 && mailAt < 0) return;
    // 前缀命中的排在包含命中之前，同组内保持通讯录原有顺序。
    var rank = (nameAt === 0 || mailAt === 0) ? 0 : 1;
    hits.push({ rank: rank, order: hits.length, contact: c });
  });
  hits.sort(function (a, b) { return a.rank - b.rank || a.order - b.order; });
  return hits.slice(0, 8).map(function (item) { return item.contact; });
}

function attachContactSuggest(input) {
  var field = input.parentNode;
  field.style.position = 'relative';
  var box = document.createElement('div');
  box.className = 'suggest hidden';
  field.appendChild(box);
  var items = [];
  var active = -1;

  function hide() {
    box.classList.add('hidden');
    box.innerHTML = '';
    items = [];
    active = -1;
  }

  function highlight() {
    $$('[data-index]', box).forEach(function (row) {
      row.classList.toggle('on', Number(row.dataset.index) === active);
    });
  }

  function render(list) {
    items = list;
    active = list.length ? 0 : -1;
    box.innerHTML = list.map(function (c, index) {
      return '<div class="suggest-item' + (index === active ? ' on' : '') + '" data-index="' + index + '">' +
        '<span class="suggest-name">' + esc(c.name || c.email || '') + '</span>' +
        '<span class="suggest-mail">' + esc(c.email || '') + '</span></div>';
    }).join('');
    box.classList.toggle('hidden', !list.length);
  }

  function currentWord() {
    var parts = parseAddressInput(input.value);
    return parts.length ? parts[parts.length - 1] : '';
  }

  function choose(index) {
    var contact = items[index];
    if (!contact || !contact.email) return;
    var parts = parseAddressInput(input.value);
    parts[parts.length - 1] = addrText({ name: contact.name || '', addr: contact.email });
    // 末尾补一个逗号，方便连续选择下一个人。
    input.value = parts.join(', ') + ', ';
    hide();
    // 直接改 value 不会触发 input 事件，这里补一次，让收件人框的自动增高重新量高度。
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.focus();
  }

  function refresh() {
    var word = currentWord();
    // 已经是一个完整邮箱地址时不再提示，避免干扰手工输入。
    if (!word || word.indexOf('@') >= 0 && /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(word)) { hide(); return; }
    render(suggestCandidates(word));
  }

  input.addEventListener('input', refresh);
  input.addEventListener('focus', refresh);
  input.addEventListener('keydown', function (event) {
    if (box.classList.contains('hidden')) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (!items.length) return;
      active += event.key === 'ArrowDown' ? 1 : -1;
      if (active < 0) active = items.length - 1;
      if (active >= items.length) active = 0;
      highlight();
      return;
    }
    if (event.key === 'Enter' || event.key === 'Tab') {
      event.preventDefault();
      choose(active);
      return;
    }
    if (event.key === 'Escape') {
      // 只收起候选框，不要顺手关掉写信窗口。
      event.stopPropagation();
      hide();
    }
  });
  box.addEventListener('mousedown', function (event) {
    var row = event.target.closest('[data-index]');
    if (!row) return;
    event.preventDefault();  // 阻止输入框失焦，选择后还能继续输入
    choose(Number(row.dataset.index));
  });
  box.addEventListener('mousemove', function (event) {
    var row = event.target.closest('[data-index]');
    if (!row) return;
    active = Number(row.dataset.index);
    highlight();
  });
  input.addEventListener('blur', function () { setTimeout(hide, 150); });
}

function sendComposeTab(wrapper, compose, tabId, asDraft, onDraftSaved) {
  if (!wrapper || !compose) return;
  function cmpEl(name) { return $('[data-cmp-el="' + name + '"]', wrapper); }
  var editor = cmpEl('body');
  var body = collectCompose(editor);
  var accEl = cmpEl('account');
  var toEl = cmpEl('to');
  var ccEl = cmpEl('cc');
  var bccEl = cmpEl('bcc');
  var subjEl = cmpEl('subject');
  var accountId = Number(accEl ? accEl.value : compose.accountId);
  var payload = {
    account_id: accountId,
    to: parseAddressInput(toEl ? toEl.value : ''),
    cc: parseAddressInput(ccEl ? ccEl.value : ''),
    bcc: parseAddressInput(bccEl ? bccEl.value : ''),
    subject: subjEl ? subjEl.value : '',
    html: body.html,
    text: body.text,
    attachments: compose.attachments,
    draft_id: compose.draftId,
    in_reply_to: compose.inReplyTo,
    references: compose.references
  };
  if (!asDraft && !payload.to.length && !payload.cc.length && !payload.bcc.length) {
    toast('请至少填写一个收件人（或抄送 / 密送）', 'err');
    return;
  }
  if (compose.pendingAttach && compose.pendingAttach.length) {
    toast('附件还在准备中，请稍候再发送', 'err');
    return;
  }
  var status = cmpEl('status');
  if (status) status.textContent = asDraft ? '正在保存草稿…' : '正在发送…';
  var actionBtns = $$('[data-cmp="send"],[data-cmp="save-draft"]', wrapper);
  actionBtns.forEach(function (b) { b.disabled = true; });
  var promise = asDraft
    ? api('/api/drafts', { method: 'POST', body: payload })
    : api('/api/messages/send', { method: 'POST', body: payload });
  promise.then(function (data) {
    if (asDraft) {
      if (data && data.message_id) {
        compose.draftId = data.message_id;
        setWorkTabKey(tabId, 'compose-draft:' + data.message_id);
      }
      var now = new Date();
      if (status) status.textContent = '草稿已保存 · ' + pad2(now.getHours()) + ':' + pad2(now.getMinutes());
      actionBtns.forEach(function (b) { b.disabled = false; });
      toast('草稿已保存', 'ok');
      if (typeof onDraftSaved === 'function') onDraftSaved(data);
    } else {
      closeWorkTab(tabId);
      var refusedKeys = data.refused ? Object.keys(data.refused) : [];
      var extra = '';
      if (typeof data.recipients !== 'undefined') extra = '（' + data.recipients.length + ' 个收件人）';
      if (refusedKeys.length) {
        toast('邮件已投递，但以下收件人被服务器拒收：' + refusedKeys.join(', '), 'err');
      } else {
        toast('邮件已发送' + extra, 'ok');
      }
      if (data.server_message && data.server_synced === false) toast(data.server_message, '');
    }
    reload().then(function () { if ($('#listBody')) loadMessages({ quiet: true }); });
  }).catch(function (err) {
    if (status) status.textContent = '';
    actionBtns.forEach(function (b) { b.disabled = false; });
    toast(err.message, 'err');
  });
}

/* ===================================================================== 通讯录 */

function renderContactsGroupOptions(panel) {
  var sel = $('[data-ct-list="group"]', panel);
  if (!sel) return;
  var prev = sel.value || '';
  var groups = (state.boot && state.boot.groups) || [];
  sel.innerHTML = '<option value="">全部分组</option>' +
    groups.map(function (g) {
      return '<option value="' + esc(g.name) + '"' + (g.name === prev ? ' selected' : '') + '>' +
        esc(g.name) + '（' + (g.count || 0) + '）</option>';
    }).join('');
}

function openContactsTab() {
  return openWorkTab({
    key: 'view:contacts',
    viewName: 'contacts',
    icon: '📒',
    title: '通讯录',
    html: '' +
      '<div class="list-toolbar">' +
      '  <input class="search" data-ct-list="search" type="search" placeholder="搜索姓名、邮箱、电话或公司" value="' + esc(state.contactQuery || '') + '">' +
      '  <select data-ct-list="group" style="max-width:170px"><option value="">全部分组</option></select>' +
      '  <button class="btn small" data-act="contact-search">搜索</button>' +
      '  <div class="spacer"></div>' +
      '  <button class="btn small primary" data-act="contact-new">新增联系人</button>' +
      '  <button class="btn small" data-act="contact-harvest">从邮件中收集</button>' +
      '  <button class="btn small" data-act="contact-groups">分组管理</button>' +
      '  <button class="btn small" data-act="contact-import">导入 CSV</button>' +
      '  <button class="btn small" data-act="contact-template">下载模板</button>' +
      '  <button class="btn small" data-act="contact-export">导出 CSV</button>' +
      '  <input type="file" data-ct-list="file" accept=".csv,text/csv" class="hidden">' +
      '</div>' +
      '<div class="list-body" data-ct-list="body"></div>',
    onMount: function (panel) {
      renderContactsGroupOptions(panel);
      panel.addEventListener('click', function (event) { onContactsClick(event, panel); });
      panel.addEventListener('keydown', function (event) {
        if (event.key === 'Enter' && event.target.matches('[data-ct-list="search"]')) {
          event.preventDefault();
          state.contactQuery = event.target.value.trim();
          loadContactsInto(panel);
        }
      });
      panel.addEventListener('change', function (event) {
        if (event.target.matches('[data-ct-list="group"]')) loadContactsInto(panel);
        if (event.target.matches('[data-ct-list="file"]')) importContactsFile(event.target.files[0]);
      });
      loadContactsInto(panel);
    }
  });
}

function loadContactsInto(panel) {
  if (!panel) return;
  var list = $('[data-ct-list="body"]', panel);
  if (!list) return;
  var groupSel = $('[data-ct-list="group"]', panel);
  list.innerHTML = '<div class="empty">正在加载…</div>';
  api('/api/contacts', {
    params: { q: state.contactQuery || '', group: (groupSel && groupSel.value) || '' }
  }).then(function (data) {
    state.contacts = data.contacts;
    if (state.boot) state.boot.groups = data.groups;
    renderContactsGroupOptions(panel);
    if (!data.contacts.length) {
      list.innerHTML = '<div class="empty"><div class="big">通讯录为空</div>' +
        '<div>可以手动新增联系人，或点击「从邮件中收集」自动整理往来地址。</div></div>';
      return;
    }
    list.innerHTML = data.contacts.map(function (c) {
      var initial = (c.name || c.email || '?').trim().charAt(0).toUpperCase();
      return '<div class="contact-item" data-id="' + c.id + '">' +
        '<div class="avatar">' + esc(initial) + '</div>' +
        '<div class="contact-main">' +
        '  <div class="contact-name">' + esc(c.name || c.email) + (c.is_favorite ? ' <span class="tag">常用</span>' : '') + '</div>' +
        '  <div class="contact-sub">' + esc(c.email || '') +
        (c.phone ? ' · ' + esc(c.phone) : '') +
        (c.company ? ' · ' + esc(c.company) + (c.title ? ' ' + esc(c.title) : '') : '') + '</div>' +
        '</div>' +
        '<div class="hint">' + esc((c.groups || []).join(' / ')) + '</div>' +
        '<button class="btn small" data-mail="' + esc(c.email) + '">写信</button>' +
        '<button class="btn small" data-edit="' + c.id + '">编辑</button>' +
        '<button class="btn small danger" data-remove="' + c.id + '">删除</button>' +
        '</div>';
    }).join('');
  }).catch(function (err) { list.innerHTML = '<div class="empty">加载失败：' + esc(err.message) + '</div>'; });
}

function refreshContactsTab() {
  loadSuggestContacts();
  var tab = findWorkTabByKey('view:contacts');
  if (tab && tab.panel) {
    renderContactsGroupOptions(tab.panel);
    loadContactsInto(tab.panel);
  }
}

function onContactsClick(event, panel) {
  var target = event.target;
  if (target.closest('[data-act="contact-search"]')) {
    var searchEl = $('[data-ct-list="search"]', panel);
    state.contactQuery = searchEl ? searchEl.value.trim() : '';
    loadContactsInto(panel);
    return;
  }
  if (target.closest('[data-act="contact-new"]')) { openContactModal(null); return; }
  if (target.closest('[data-act="contact-groups"]')) { openGroupManager(); return; }
  if (target.closest('[data-act="contact-export"]')) { exportContacts(); return; }
  if (target.closest('[data-act="contact-template"]')) { downloadContactTemplate(); return; }
  if (target.closest('[data-act="contact-import"]')) {
    var file = $('[data-ct-list="file"]', panel);
    if (file) { file.value = ''; file.click(); }
    return;
  }
  if (target.closest('[data-act="contact-harvest"]')) {
    api('/api/contacts/harvest', { method: 'POST', body: {} }).then(function (data) {
      toast('收集完成：新增 ' + data.added + ' 个，已存在 ' + data.skipped + ' 个', 'ok');
      refreshContactsTab();
    }).catch(function (err) { toast(err.message, 'err'); });
    return;
  }
  var mail = target.closest('[data-mail]');
  if (mail) { openCompose({ to: mail.dataset.mail }); return; }
  var edit = target.closest('[data-edit]');
  if (edit) {
    var contact = (state.contacts || []).filter(function (c) { return c.id === Number(edit.dataset.edit); })[0];
    openContactModal(contact);
    return;
  }
  var remove = target.closest('[data-remove]');
  if (remove) {
    var id = Number(remove.dataset.remove);
    confirmBox('删除联系人', '确定要删除这个联系人吗？', function () {
      api('/api/contacts/' + id, { method: 'DELETE' }).then(function () {
        toast('已删除', 'ok');
        var editTab = findWorkTabByKey('contact-edit:' + id);
        if (editTab) closeWorkTab(editTab.id);
        refreshContactsTab();
      }).catch(function (err) { toast(err.message, 'err'); });
    });
  }
}

function openContactModal(contact) {
  contact = contact || {};
  var groups = (state.boot && state.boot.groups) || [];
  var pfx = 'ct_' + (++tabSeq) + '_';
  var isDirty = function () { return false; };

  function contactTabTitle(nameVal, emailVal) {
    var label = String(nameVal || emailVal || '').trim();
    if (contact.id) return '联系人：' + (label || '编辑');
    return label ? ('新增联系人：' + label) : '新增联系人';
  }

  var initTitle = contactTabTitle(contact.name, contact.email);
  return openWorkTab({
    key: contact.id ? ('contact-edit:' + contact.id) : '',
    icon: '👤',
    title: initTitle,
    html:
      '<div class="work-page-head">' +
      '  <h3 data-ct-el="headTitle">' + esc(initTitle) + '</h3>' +
      '  <div class="spacer"></div>' +
      (contact.email ? '<button class="btn small" data-ct="write">写邮件</button>' : '') +
      '</div>' +
      '<div class="work-page-body"><div class="work-page-inner">' +
      '  <div class="field-row">' +
      '    <div class="field"><label>姓名</label><input data-ct-el="name" type="text" value="' + esc(contact.name || '') + '"></div>' +
      '    <div class="field"><label>邮箱</label><input data-ct-el="email" type="text" value="' + esc(contact.email || '') + '"></div>' +
      '  </div>' +
      '  <div class="field-row">' +
      '    <div class="field"><label>电话</label><input data-ct-el="phone" type="text" value="' + esc(contact.phone || '') + '"></div>' +
      '    <div class="field"><label>公司</label><input data-ct-el="company" type="text" value="' + esc(contact.company || '') + '"></div>' +
      '  </div>' +
      '  <div class="field-row">' +
      '    <div class="field"><label>职务</label><input data-ct-el="title" type="text" value="' + esc(contact.title || '') + '"></div>' +
      '    <div class="field"><label>分组（用逗号分隔）</label><input data-ct-el="groups" type="text" value="' + esc((contact.groups || []).join(', ')) + '" list="' + pfx + 'groupList">' +
      '      <datalist id="' + pfx + 'groupList">' + groups.map(function (g) { return '<option value="' + esc(g.name) + '"></option>'; }).join('') + '</datalist>' +
      '    </div>' +
      '  </div>' +
      '  <div class="field"><label>备注</label><textarea data-ct-el="note" rows="3">' + esc(contact.note || '') + '</textarea></div>' +
      '  <div class="switch-row"><input type="checkbox" data-ct-el="fav" id="' + pfx + 'fav"' + (contact.is_favorite ? ' checked' : '') + '>' +
      '    <label for="' + pfx + 'fav">标记为常用联系人</label></div>' +
      '</div></div>' +
      '<div class="work-page-foot">' +
      '  <button class="btn primary" data-ct="save">保存</button>' +
      (contact.email ? '<button class="btn" data-ct="write">写邮件</button>' : '') +
      '  <div class="spacer"></div>' +
      '  <button class="btn ghost" data-tab-close-self="1">取消</button>' +
      '</div>',
    beforeClose: function (proceed) {
      if (isDirty()) {
        confirmBox('放弃未保存的联系人', '当前联系人标签页中有未保存的修改，确定关闭吗？', proceed);
        return false;
      }
      return true;
    },
    onMount: function (wrapper, tabId) {
      function ctEl(name) { return $('[data-ct-el="' + name + '"]', wrapper); }
      function snapshot() {
        return JSON.stringify({
          name: ctEl('name').value.trim(),
          email: ctEl('email').value.trim(),
          phone: ctEl('phone').value.trim(),
          company: ctEl('company').value.trim(),
          title: ctEl('title').value.trim(),
          groups: ctEl('groups').value.trim(),
          note: ctEl('note').value,
          fav: ctEl('fav').checked
        });
      }
      var initialSnap = snapshot();
      isDirty = function () { return snapshot() !== initialSnap; };

      wrapper.addEventListener('input', function () {
        var nextTitle = contactTabTitle(ctEl('name').value, ctEl('email').value);
        setWorkTabTitle(tabId, nextTitle);
        var h3 = ctEl('headTitle');
        if (h3) h3.textContent = nextTitle;
        setWorkTabDirty(tabId, isDirty());
      });
      wrapper.addEventListener('change', function () {
        setWorkTabDirty(tabId, isDirty());
      });

      wrapper.addEventListener('click', function (event) {
        var btn = event.target.closest('[data-ct]');
        if (!btn) return;
        if (btn.dataset.ct === 'write') {
          var toMail = ctEl('email').value.trim() || contact.email;
          if (toMail) openCompose({ to: toMail });
          return;
        }
        var payload = {
          name: ctEl('name').value.trim(),
          email: ctEl('email').value.trim(),
          phone: ctEl('phone').value.trim(),
          company: ctEl('company').value.trim(),
          title: ctEl('title').value.trim(),
          groups: ctEl('groups').value,
          note: ctEl('note').value,
          is_favorite: ctEl('fav').checked
        };
        if (!payload.name && !payload.email) { toast('请至少填写姓名或邮箱', 'err'); return; }
        var promise = contact.id
          ? api('/api/contacts/' + contact.id, { method: 'PUT', body: payload })
          : api('/api/contacts', { method: 'POST', body: payload });
        promise.then(function () {
          closeWorkTab(tabId);
          toast('已保存', 'ok');
          refreshContactsTab();
        }).catch(function (err) { toast(err.message, 'err'); });
      });
    }
  });
}

function openGroupManager() {
  var groups = (state.boot && state.boot.groups) || [];
  openModal(modalHeader('分组管理') +
    '<div class="modal-body">' +
    '  <div class="field-row"><input id="grpName" type="text" placeholder="新分组名称">' +
    '    <button class="btn" data-grp="add" style="flex:0 0 auto">新增分组</button></div>' +
    '  <div id="grpList">' + (groups.length ? groups.map(function (g) {
      return '<div class="contact-item"><div class="contact-main"><div class="contact-name">' + esc(g.name) + '</div>' +
        '<div class="contact-sub">' + (g.count || 0) + ' 个联系人</div></div>' +
        '<button class="btn small" data-grp-rename="' + g.id + '" data-name="' + esc(g.name) + '">重命名</button>' +
        '<button class="btn small danger" data-grp-remove="' + g.id + '">删除</button></div>';
    }).join('') : '<div class="empty">暂无分组</div>') + '</div>' +
    '</div>', {
    onMount: function (wrapper) {
      wrapper.addEventListener('click', function (event) {
        var btn = event.target.closest('[data-grp],[data-grp-rename],[data-grp-remove]');
        if (!btn) return;
        if (btn.dataset.grp === 'add') {
          var name = $('#grpName', wrapper).value.trim();
          if (!name) { toast('请输入分组名称', 'err'); return; }
          api('/api/contact-groups', { method: 'POST', body: { name: name } }).then(function () {
            closeModal(); refreshGroups(); toast('已新增分组', 'ok');
          }).catch(function (err) { toast(err.message, 'err'); });
          return;
        }
        if (btn.dataset.grpRename) {
          var newName = prompt('新的分组名称', btn.dataset.name);
          if (!newName) return;
          api('/api/contact-groups/' + btn.dataset.grpRename, { method: 'PUT', body: { name: newName } }).then(function () {
            closeModal(); refreshGroups(); toast('已重命名', 'ok');
          }).catch(function (err) { toast(err.message, 'err'); });
          return;
        }
        if (btn.dataset.grpRemove) {
          api('/api/contact-groups/' + btn.dataset.grpRemove, { method: 'DELETE' }).then(function () {
            closeModal(); refreshGroups(); toast('已删除分组', 'ok');
          }).catch(function (err) { toast(err.message, 'err'); });
        }
      });
    }
  });
}

function refreshGroups() {
  api('/api/contact-groups').then(function (data) {
    if (state.boot) state.boot.groups = data.groups;
    refreshContactsTab();
  }).catch(function () { });
}

var CONTACT_CSV_HEADER = ['姓名', '邮箱', '电话', '公司', '职务', '分组', '备注'];

// 表头兼容中英文两种写法，方便用户直接改写模板或沿用已有表格。
var CONTACT_CSV_COLUMNS = {
  '姓名': 'name', 'name': 'name',
  '邮箱': 'email', '邮件地址': 'email', 'email': 'email', 'e-mail': 'email',
  '电话': 'phone', '手机': 'phone', 'phone': 'phone', 'mobile': 'phone',
  '公司': 'company', '单位': 'company', 'company': 'company',
  '职务': 'title', '职位': 'title', 'title': 'title',
  '分组': 'groups', '分类': 'groups', 'group': 'groups', 'groups': 'groups',
  '备注': 'note', 'note': 'note', 'notes': 'note'
};

function toCsv(rows) {
  return rows.map(function (row) {
    return row.map(function (cell) { return '"' + String(cell === null || cell === undefined ? '' : cell).replace(/"/g, '""') + '"'; }).join(',');
  }).join('\r\n');
}

function downloadCsv(rows, filename) {
  var blob = new Blob(['\ufeff' + toCsv(rows)], { type: 'text/csv;charset=utf-8' });
  var link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(function () { URL.revokeObjectURL(link.href); }, 2000);
}

function exportContacts() {
  api('/api/contacts').then(function (data) {
    var list = (data && data.contacts) || [];
    if (!list.length) {
      toast('通讯录暂无可导出的联系人', 'err');
      return;
    }
    var rows = [CONTACT_CSV_HEADER];
    list.forEach(function (c) {
      rows.push([
        c.name || '',
        c.email || '',
        c.phone || '',
        c.company || '',
        c.title || '',
        (c.groups || []).join('/'),
        (c.note || '').replace(/\r?\n/g, ' ')
      ]);
    });
    downloadCsv(rows, 'fnmail-contacts.csv');
  }).catch(function (err) { toast(err.message, 'err'); });
}

function downloadContactTemplate() {
  downloadCsv([CONTACT_CSV_HEADER, ['张三', 'zhangsan@example.com', '13800000000', '示例科技有限公司', '客户经理', '客户/同事', '示例行，导入前可删除']],
    'fnmail-contacts-template.csv');
}

function parseCsvRows(text) {
  var rows = [];
  var row = [];
  var cell = '';
  var quoted = false;
  var i = 0;
  while (i < text.length) {
    var ch = text.charAt(i);
    if (quoted) {
      if (ch === '"') {
        if (text.charAt(i + 1) === '"') { cell += '"'; i += 2; continue; }
        quoted = false; i += 1; continue;
      }
      cell += ch; i += 1; continue;
    }
    if (ch === '"') { quoted = true; i += 1; continue; }
    if (ch === ',') { row.push(cell); cell = ''; i += 1; continue; }
    if (ch === '\r') { i += 1; continue; }
    if (ch === '\n') { row.push(cell); rows.push(row); row = []; cell = ''; i += 1; continue; }
    cell += ch; i += 1;
  }
  if (cell !== '' || row.length) { row.push(cell); rows.push(row); }
  return rows.filter(function (item) {
    return item.some(function (value) { return String(value).trim() !== ''; });
  });
}

function decodeCsvBuffer(buffer) {
  var bytes = new Uint8Array(buffer);
  var text = '';
  try { text = new TextDecoder('utf-8').decode(bytes); } catch (e) { text = ''; }
  // Excel 直接另存的 CSV 多为 GBK 编码，UTF-8 解码失败时用 GBK 重试。
  if (text.indexOf('\ufffd') >= 0 && typeof TextDecoder !== 'undefined') {
    try { text = new TextDecoder('gbk').decode(bytes); } catch (e2) { /* 保留 UTF-8 结果 */ }
  }
  return text.replace(/^\ufeff/, '');
}

function parseContactsCsv(text) {
  var table = parseCsvRows(text);
  if (table.length < 2) return [];
  var keys = table[0].map(function (head) {
    return CONTACT_CSV_COLUMNS[String(head).trim().toLowerCase()] || '';
  });
  if (keys.indexOf('name') < 0 && keys.indexOf('email') < 0) return [];
  var contacts = [];
  for (var i = 1; i < table.length; i++) {
    var contact = {};
    for (var j = 0; j < keys.length; j++) {
      var key = keys[j];
      if (!key) continue;
      var value = String(table[i][j] === undefined ? '' : table[i][j]).trim();
      if (!value) continue;
      if (key === 'groups') {
        contact.groups = (contact.groups || []).concat(value.split(/[,\/;，；、]/).map(function (g) { return g.trim(); }).filter(Boolean));
      } else {
        contact[key] = value;
      }
    }
    if (contact.name || contact.email) contacts.push(contact);
  }
  return contacts;
}

function importContactsFile(file) {
  if (!file) return;
  var reader = new FileReader();
  reader.onload = function () {
    var contacts = parseContactsCsv(decodeCsvBuffer(reader.result));
    if (!contacts.length) {
      toast('未解析到有效数据，请下载模板后按格式填写', 'err');
      return;
    }
    api('/api/contacts/import', { method: 'POST', body: { contacts: contacts } }).then(function (data) {
      toast('导入完成：新增 ' + data.added + '，更新 ' + data.updated + '，跳过 ' + data.skipped, 'ok');
      state.contactQuery = '';
      var tab = findWorkTabByKey('view:contacts');
      if (tab && tab.panel) {
        var searchEl = $('[data-ct-list="search"]', tab.panel);
        if (searchEl) searchEl.value = '';
      }
      refreshGroups();
    }).catch(function (err) { toast(err.message, 'err'); });
  };
  reader.onerror = function () { toast('读取文件失败', 'err'); };
  reader.readAsArrayBuffer(file);
}

function openContactPicker(onPick) {
  api('/api/contacts').then(function (data) {
    openModal(modalHeader('选择联系人') +
      '<div class="modal-body">' +
      '  <input id="pickSearch" type="search" placeholder="搜索联系人…">' +
      '  <div id="pickList" style="margin-top:10px;max-height:44vh;overflow:auto">' +
      data.contacts.map(function (c) {
        return '<label class="contact-item" data-key="' + esc((c.name + c.email).toLowerCase()) + '">' +
          '<input type="checkbox" value="' + esc(addrText({ name: c.name, addr: c.email })) + '">' +
          '<div class="contact-main"><div class="contact-name">' + esc(c.name || c.email) + '</div>' +
          '<div class="contact-sub">' + esc(c.email || '') + '</div></div></label>';
      }).join('') + '</div>' +
      '</div>' +
      '<div class="modal-foot"><button class="btn primary" data-pick="ok">确定</button>' +
      '<div class="spacer"></div><button class="btn ghost" data-act="close-modal">取消</button></div>', {
      onMount: function (wrapper) {
        $('#pickSearch', wrapper).addEventListener('input', function () {
          var q = this.value.trim().toLowerCase();
          $$('[data-key]', wrapper).forEach(function (row) {
            row.style.display = !q || row.dataset.key.indexOf(q) >= 0 ? '' : 'none';
          });
        });
        wrapper.addEventListener('click', function (event) {
          if (!event.target.closest('[data-pick="ok"]')) return;
          var values = $$('input[type=checkbox]:checked', wrapper).map(function (box) { return box.value; });
          closeModal();
          if (values.length) onPick(values);
        });
      }
    });
  }).catch(function (err) { toast(err.message, 'err'); });
}

/* ===================================================================== 账号 */

function renderAccountsInto(pane) {
  if (!pane) return;
  var accounts = (state.boot && state.boot.accounts) || [];
  var html = '<div class="panel"><div class="panel-head"><h2>邮箱账号</h2>' +
    '<div class="spacer"></div>' +
    '<button class="btn small primary" data-act="account-new">新增账号</button>' +
    '<button class="btn small" data-act="account-refresh">刷新状态</button></div>';
  if (!accounts.length) {
    html += '<div class="card"><div class="empty"><div class="big">还没有邮箱账号</div>' +
      '<div>支持的收信协议：POP3 / IMAP；发信协议：SMTP。' +
      '<br>QQ、163、Gmail 等请使用「授权码」而不是登录密码。</div>' +
      '<div style="margin-top:14px"><button class="btn primary" data-act="account-new">立即添加账号</button></div></div></div>';
  } else {
    html += '<div class="grid-2">' + accounts.map(function (a) {
      var sync = ((state.boot && state.boot.sync) || {})[String(a.id)] || {};
      var status = sync.running
        ? '<span class="tag">收信中…</span>'
        : (a.last_sync_status === 'error'
          ? '<span class="tag danger">上次失败</span>'
          : (a.last_sync ? '<span class="tag ok">' + esc(fmtDate(a.last_sync)) + '</span>' : '<span class="tag gray">未收取</span>'));
      return '<div class="card" data-account-card="' + a.id + '">' +
        '<div class="card-title">' + esc(a.name || a.email) + status +
        '<span class="tag gray">' + esc((a.protocol || '').toUpperCase()) + '</span></div>' +
        '<div class="hint">' + esc(a.email || '') + '</div>' +
        '<div class="hint">收信：' + esc(a.in_host || '-') + ':' + esc(a.in_port) + '（' + esc(a.in_security) + '）' +
        ' · 发信：' + esc(a.out_host || '-') + ':' + esc(a.out_port) + '</div>' +
        (a.last_sync_message ? '<div class="hint">最近一次：' + esc(a.last_sync_message) + '</div>' : '') +
        (a.last_error ? '<div class="hint" style="color:#e5484d">错误：' + esc(a.last_error) + '</div>' : '') +
        '<div class="progress"><i style="width:' + (sync.running ? progressPercent(sync) : (a.last_sync ? 100 : 0)) + '%"></i></div>' +
        (sync.running ? '<div class="hint">' + esc(sync.stage || '') + ' ' + esc(sync.message || '') + '</div>' : '') +
        '<div style="margin-top:10px;display:flex;gap:6px;flex-wrap:wrap">' +
        '<button class="btn small" data-acc-sync="' + a.id + '">立即收信</button>' +
        '<button class="btn small" data-acc-test="' + a.id + '">连接测试</button>' +
        '<button class="btn small" data-acc-edit="' + a.id + '">编辑</button>' +
        '<button class="btn small danger" data-acc-remove="' + a.id + '">删除</button>' +
        '</div></div>';
    }).join('') + '</div>';
  }
  html += '</div>';
  pane.innerHTML = html;
}

function openAccountsTab() {
  var opened = openWorkTab({
    key: 'view:accounts',
    viewName: 'accounts',
    icon: '⚙️',
    title: '账号管理',
    html: '',
    onMount: function (panel) {
      renderAccountsInto(panel);
      panel.addEventListener('click', function (event) { onAccountsClick(event); });
    }
  });
  if (opened.reused && opened.panel) renderAccountsInto(opened.panel);
  return opened;
}

function refreshAccountsTab() {
  var tab = findWorkTabByKey('view:accounts');
  if (tab && tab.panel) renderAccountsInto(tab.panel);
}

function progressPercent(sync) {
  if (!sync.total) return sync.running ? 8 : 0;
  return Math.min(100, Math.round((sync.current / sync.total) * 100));
}

function renderAccountStatus() {
  var tab = findWorkTabByKey('view:accounts');
  if (!tab || !tab.panel || !state.boot) return;
  var pane = tab.panel;
  (state.boot.accounts || []).forEach(function (a) {
    var card = pane.querySelector('[data-account-card="' + a.id + '"]');
    if (!card) return;
    var sync = (state.boot.sync || {})[String(a.id)] || {};
    var bar = card.querySelector('.progress > i');
    if (bar) bar.style.width = (sync.running ? progressPercent(sync) : 100) + '%';
  });
}

function onAccountsClick(event) {
  var target = event.target;
  if (target.closest('[data-act="account-new"]')) { openAccountModal(null); return; }
  if (target.closest('[data-act="account-refresh"]')) {
    reload().then(refreshAccountsTab).catch(function (err) { toast(err.message, 'err'); });
    return;
  }
  var sync = target.closest('[data-acc-sync]');
  if (sync) {
    triggerMailSync([Number(sync.dataset.accSync)]);
    return;
  }
  var test = target.closest('[data-acc-test]');
  if (test) {
    var btn = test;
    btn.disabled = true; btn.textContent = '测试中…';
    api('/api/accounts/' + btn.dataset.accTest + '/test', { method: 'POST', body: {} }).then(function (data) {
      var lines = [];
      if (data.incoming) lines.push('收信：' + data.incoming);
      if (data.incoming_error) lines.push('收信失败：' + data.incoming_error);
      if (data.outgoing) lines.push('发信：' + data.outgoing);
      if (data.outgoing_error) lines.push('发信失败：' + data.outgoing_error);
      openModal(modalHeader('连接测试结果') + '<div class="modal-body">' +
        lines.map(function (line) { return '<div class="field">' + esc(line) + '</div>'; }).join('') + '</div>');
    }).catch(function (err) { toast(err.message, 'err'); })
      .then(function () { btn.disabled = false; btn.textContent = '连接测试'; });
    return;
  }
  var edit = target.closest('[data-acc-edit]');
  if (edit) {
    var account = ((state.boot && state.boot.accounts) || []).filter(function (a) { return a.id === Number(edit.dataset.accEdit); })[0];
    openAccountModal(account);
    return;
  }
  var remove = target.closest('[data-acc-remove]');
  if (remove) {
    var id = Number(remove.dataset.accRemove);
    confirmBox('删除账号', '删除账号会同时删除该账号在本地归档的全部邮件（.eml 文件），且不可恢复。是否继续？', function () {
      api('/api/accounts/' + id + '?purge=1', { method: 'DELETE' }).then(function () {
        toast('账号已删除', 'ok');
        var editTab = findWorkTabByKey('account-edit:' + id);
        if (editTab) closeWorkTab(editTab.id);
        reload().then(function () {
          if (state.target.accountId === id) {
            state.target = { accountId: (state.boot.accounts[0] || {}).id || null, folderId: null, kind: 'inbox' };
            if ($('#listBody')) renderMail();
          }
          refreshAccountsTab();
        });
      }).catch(function (err) { toast(err.message, 'err'); });
    });
  }
}

var SECURITY_OPTIONS = [['ssl', 'SSL / TLS（推荐）'], ['starttls', 'STARTTLS'], ['none', '不加密']];

function securityOptions(current) {
  return SECURITY_OPTIONS.map(function (item) {
    return '<option value="' + item[0] + '"' + (current === item[0] ? ' selected' : '') + '>' + item[1] + '</option>';
  }).join('');
}

function openAccountModal(account) {
  account = account || { protocol: 'pop3', in_security: 'ssl', out_security: 'ssl', in_port: 995, out_port: 465, sync_interval: 300, out_use_in_auth: 1, sync_enabled: 1 };
  var isNew = !account.id;
  var pfx = 'ac_' + (++tabSeq) + '_';
  var providers = (state.boot && state.boot.providers) || [];
  var providerList = providers.map(function (p) {
    return '<option value="' + p.id + '">' + esc(p.name) + '</option>';
  }).join('');
  var isDirty = function () { return false; };

  function accountTabTitle(nameVal, emailVal) {
    var label = String(nameVal || emailVal || '').trim();
    if (!isNew) return '编辑账号：' + (label || account.email || '');
    return label ? ('新增账号：' + label) : '新增邮箱账号';
  }

  var initTitle = accountTabTitle(account.name, account.email);
  return openWorkTab({
    key: account.id ? ('account-edit:' + account.id) : '',
    icon: '⚙️',
    title: initTitle,
    html:
      '<div class="work-page-head">' +
      '  <h3 data-ac-el="headTitle">' + esc(initTitle) + '</h3>' +
      '</div>' +
      '<div class="work-page-body"><div class="work-page-inner">' +
      '  <div class="field-row">' +
      '    <div class="field"><label>邮箱服务商</label><select data-ac-el="provider"><option value="">自动识别 / 自定义</option>' + providerList + '</select></div>' +
      '    <div class="field"><label>账号备注名</label><input data-ac-el="name" type="text" value="' + esc(account.name || '') + '" placeholder="例如：工作邮箱"></div>' +
      '  </div>' +
      '  <div class="field-row">' +
      '    <div class="field"><label>邮箱地址 *</label><input data-ac-el="email" type="text" value="' + esc(account.email || '') + '" placeholder="you@example.com"></div>' +
      '    <div class="field"><label>发件显示名</label><input data-ac-el="displayName" type="text" value="' + esc(account.display_name || '') + '"></div>' +
      '  </div>' +
      '  <hr style="border:none;border-top:1px solid #e4e8ee;margin:6px 0 14px">' +
      '  <div class="field-row">' +
      '    <div class="field"><label>收信协议</label><select data-ac-el="protocol">' +
      '<option value="pop3"' + (account.protocol === 'pop3' ? ' selected' : '') + '>POP3</option>' +
      '<option value="imap"' + (account.protocol === 'imap' ? ' selected' : '') + '>IMAP</option></select></div>' +
      '    <div class="field grow-2"><label>收信服务器</label><input data-ac-el="inHost" type="text" value="' + esc(account.in_host || '') + '"></div>' +
      '    <div class="field"><label>端口</label><input data-ac-el="inPort" type="number" value="' + esc(account.in_port || '') + '"></div>' +
      '    <div class="field"><label>加密</label><select data-ac-el="inSecurity">' + securityOptions(account.in_security) + '</select></div>' +
      '  </div>' +
      '  <div class="field-row">' +
      '    <div class="field"><label>收信用户名</label><input data-ac-el="inUser" type="text" value="' + esc(account.in_user || '') + '" placeholder="留空则使用邮箱地址"></div>' +
      '    <div class="field"><label>收信密码 / 授权码' + (isNew ? '' : '（留空表示不修改）') + '</label><input data-ac-el="inPassword" type="password" placeholder="' + (account.in_password_set ? '已保存，留空不修改' : '') + '"></div>' +
      '  </div>' +
      '  <div class="switch-row"><input type="checkbox" data-ac-el="insecure" id="' + pfx + 'insecure"' + (account.in_allow_insecure ? ' checked' : '') + '>' +
      '    <label for="' + pfx + 'insecure">允许自签名 / 无效证书（自建服务器）</label></div>' +
      '  <div class="switch-row"><input type="checkbox" data-ac-el="keep" id="' + pfx + 'keep"' + (account.pop3_keep_server ? ' checked' : '') + '>' +
      '    <label for="' + pfx + 'keep">POP3：保留服务器上的邮件副本<small class="hint">不勾选则收信成功后从服务器删除</small></label></div>' +
      '  <div class="switch-row"><input type="checkbox" data-ac-el="syncAll" id="' + pfx + 'syncAll"' + (account.imap_sync_all ? ' checked' : '') + '>' +
      '    <label for="' + pfx + 'syncAll">IMAP：同步全部文件夹<small class="hint">不勾选则只同步收件箱、已发送、草稿、垃圾、已删除等标准文件夹</small></label></div>' +
      '  <hr style="border:none;border-top:1px solid #e4e8ee;margin:6px 0 14px">' +
      '  <div class="field-row">' +
      '    <div class="field grow-2"><label>发信服务器（SMTP）</label><input data-ac-el="outHost" type="text" value="' + esc(account.out_host || '') + '"></div>' +
      '    <div class="field"><label>端口</label><input data-ac-el="outPort" type="number" value="' + esc(account.out_port || '') + '"></div>' +
      '    <div class="field"><label>加密</label><select data-ac-el="outSecurity">' + securityOptions(account.out_security) + '</select></div>' +
      '  </div>' +
      '  <div class="field-row">' +
      '    <div class="field"><label>发信用户名</label><input data-ac-el="outUser" type="text" value="' + esc(account.out_user || '') + '"></div>' +
      '    <div class="field"><label>发信密码 / 授权码' + (isNew ? '' : '（留空表示不修改）') + '</label><input data-ac-el="outPassword" type="password" placeholder="' + (account.out_password_set ? '已保存，留空不修改' : '') + '"></div>' +
      '  </div>' +
      '  <div class="switch-row"><input type="checkbox" data-ac-el="useIn" id="' + pfx + 'useIn"' + (account.out_use_in_auth ? ' checked' : '') + '>' +
      '    <label for="' + pfx + 'useIn">发信时使用与收信相同的用户名和密码</label></div>' +
      '  <div class="switch-row"><input type="checkbox" data-ac-el="saveSent" id="' + pfx + 'saveSent"' + (account.save_sent_to_server ? ' checked' : '') + '>' +
      '    <label for="' + pfx + 'saveSent">发信后把副本同步到服务器「已发送」（仅 IMAP）<small class="hint">默认关闭。开启后副本会写进服务器「已发送」，若该邮箱同时被 QQ邮箱等客户端「代收」，副本可能被扫进对方的收件箱；肥牛邮箱本地始终保留已发送副本，无需开启</small></label></div>' +
      '  <hr style="border:none;border-top:1px solid #e4e8ee;margin:6px 0 14px">' +
      '  <div class="switch-row"><input type="checkbox" data-ac-el="syncEnabled" id="' + pfx + 'syncEnabled"' + (account.sync_enabled ? ' checked' : '') + '>' +
      '    <label for="' + pfx + 'syncEnabled">自动收取新邮件</label></div>' +
      '  <div class="field"><label>自动收信间隔（秒，最小 60）</label><input data-ac-el="interval" type="number" value="' + esc(account.sync_interval || 300) + '"></div>' +
      '  <div class="field"><label>邮件签名</label><textarea data-ac-el="signature" rows="3">' + esc(account.signature || '') + '</textarea></div>' +
      '</div></div>' +
      '<div class="work-page-foot">' +
      '  <button class="btn primary" data-ac="save">保存</button>' +
      '  <button class="btn" data-ac="test-in">测试收信</button>' +
      '  <button class="btn" data-ac="test-out">测试发信</button>' +
      '  <div class="spacer"></div>' +
      '  <span class="hint" data-ac-el="status"></span>' +
      '  <button class="btn ghost" data-tab-close-self="1">取消</button>' +
      '</div>',
    beforeClose: function (proceed) {
      if (isDirty()) {
        confirmBox('放弃未保存的账号配置', '当前账号标签页中有未保存的修改，确定关闭吗？', proceed);
        return false;
      }
      return true;
    },
    onMount: function (wrapper, tabId) {
      function acEl(name) { return $('[data-ac-el="' + name + '"]', wrapper); }
      var providerSelect = acEl('provider');
      if (account._provider) providerSelect.value = account._provider;

      function refreshProtocolFields() {
        var protocol = acEl('protocol').value;
        var keep = acEl('keep');
        var syncAll = acEl('syncAll');
        var saveSent = acEl('saveSent');
        keep.disabled = protocol !== 'pop3';
        syncAll.disabled = protocol !== 'imap';
        saveSent.disabled = protocol !== 'imap';
        keep.closest('.switch-row').style.opacity = keep.disabled ? '.45' : '';
        syncAll.closest('.switch-row').style.opacity = syncAll.disabled ? '.45' : '';
      }
      refreshProtocolFields();

      function providerFor(email) {
        if (!email || email.indexOf('@') < 0) return null;
        var domain = email.split('@').pop().toLowerCase();
        return providers.filter(function (p) {
          return (p.domains || []).some(function (d) { return d === domain || domain.endsWith('.' + d); });
        })[0] || null;
      }

      function applyProvider(provider, protocol, force) {
        if (!provider) return;
        var incoming = provider[protocol] || provider.pop3;
        if (incoming && (force || !acEl('inHost').value)) {
          acEl('inHost').value = incoming.host;
          acEl('inPort').value = incoming.port;
          acEl('inSecurity').value = incoming.security;
        }
        if (provider.smtp && (force || !acEl('outHost').value)) {
          acEl('outHost').value = provider.smtp.host;
          acEl('outPort').value = provider.smtp.port;
          acEl('outSecurity').value = provider.smtp.security;
        }
        providerSelect.value = provider.id;
      }

      function snapshot() {
        return JSON.stringify(collectAccountForm(wrapper, account.id));
      }
      var initialSnap = snapshot();
      isDirty = function () { return snapshot() !== initialSnap; };

      function syncDirtyAndTitle() {
        var nextTitle = accountTabTitle(acEl('name').value, acEl('email').value);
        setWorkTabTitle(tabId, nextTitle);
        var h3 = acEl('headTitle');
        if (h3) h3.textContent = nextTitle;
        setWorkTabDirty(tabId, isDirty());
      }

      acEl('protocol').addEventListener('change', function () {
        refreshProtocolFields();
        var protocol = this.value;
        var guess = providerFor(acEl('email').value.trim());
        if (guess) applyProvider(guess, protocol, true);
        if (protocol === 'imap' && !acEl('inPort').value) acEl('inPort').value = 993;
        if (protocol === 'pop3' && !acEl('inPort').value) acEl('inPort').value = 995;
        syncDirtyAndTitle();
      });

      providerSelect.addEventListener('change', function () {
        var provider = providers.filter(function (p) { return p.id === providerSelect.value; })[0];
        if (provider) applyProvider(provider, acEl('protocol').value, true);
        syncDirtyAndTitle();
      });

      acEl('email').addEventListener('blur', function () {
        var guess = providerFor(this.value.trim());
        if (guess) applyProvider(guess, acEl('protocol').value, true);
        if (!acEl('name').value) acEl('name').value = this.value.split('@')[0];
        syncDirtyAndTitle();
      });

      wrapper.addEventListener('input', syncDirtyAndTitle);
      wrapper.addEventListener('change', syncDirtyAndTitle);

      wrapper.addEventListener('click', function (event) {
        var btn = event.target.closest('[data-ac]');
        if (!btn) return;
        var payload = collectAccountForm(wrapper, account.id);
        var status = acEl('status');
        if (btn.dataset.ac === 'test-in') {
          status.textContent = '正在测试收信…';
          api('/api/accounts/test-incoming', { method: 'POST', body: payload })
            .then(function (data) { status.textContent = ''; showTestResult('收信测试', [['结果', data.message]]); })
            .catch(function (err) { status.textContent = ''; showTestResult('收信测试失败', [['错误', err.message]], true); });
          return;
        }
        if (btn.dataset.ac === 'test-out') {
          status.textContent = '正在测试发信…';
          api('/api/accounts/test-outgoing', { method: 'POST', body: payload })
            .then(function (data) { status.textContent = ''; showTestResult('发信测试', [['结果', data.message]]); })
            .catch(function (err) { status.textContent = ''; showTestResult('发信测试失败', [['错误', err.message]], true); });
          return;
        }
        if (btn.dataset.ac === 'save') {
          if (!payload.email) { toast('请填写邮箱地址', 'err'); return; }
          status.textContent = '正在保存…';
          var promise = account.id
            ? api('/api/accounts/' + account.id, { method: 'PUT', body: payload })
            : api('/api/accounts', { method: 'POST', body: payload });
          promise.then(function () {
            closeWorkTab(tabId);
            toast('账号已保存', 'ok');
            reload().then(function () {
              if (!account.id && state.boot.accounts.length) {
                var created = state.boot.accounts[state.boot.accounts.length - 1];
                if (state.target.accountId === null) {
                  state.target = { accountId: created.id, folderId: null, kind: 'inbox' };
                  if ($('#listBody')) renderMail();
                }
              }
              refreshAccountsTab();
            });
          }).catch(function (err) { status.textContent = ''; toast(err.message, 'err'); });
        }
      });
    }
  });
}

function showTestResult(title, rows, isError) {
  openModal(modalHeader(title) + '<div class="modal-body">' +
    rows.map(function (row) {
      return '<div class="field"><label>' + esc(row[0]) + '</label><div' +
        (isError ? ' style="color:#e5484d"' : '') + '>' + esc(row[1]) + '</div></div>';
    }).join('') + '</div>');
}

function collectAccountForm(wrapper, id) {
  function acEl(name) { return $('[data-ac-el="' + name + '"]', wrapper); }
  var payload = {
    name: acEl('name').value.trim(),
    email: acEl('email').value.trim(),
    display_name: acEl('displayName').value.trim(),
    protocol: acEl('protocol').value,
    in_host: acEl('inHost').value.trim(),
    in_port: Number(acEl('inPort').value || 0),
    in_security: acEl('inSecurity').value,
    in_user: acEl('inUser').value.trim(),
    in_allow_insecure: acEl('insecure').checked,
    pop3_keep_server: acEl('keep').checked,
    imap_sync_all: acEl('syncAll').checked,
    out_host: acEl('outHost').value.trim(),
    out_port: Number(acEl('outPort').value || 0),
    out_security: acEl('outSecurity').value,
    out_user: acEl('outUser').value.trim(),
    out_use_in_auth: acEl('useIn').checked,
    save_sent_to_server: acEl('saveSent').checked,
    sync_enabled: acEl('syncEnabled').checked,
    sync_interval: Number(acEl('interval').value || 300),
    signature: acEl('signature').value
  };
  if (id) payload.id = id;
  var inPassword = acEl('inPassword').value;
  var outPassword = acEl('outPassword').value;
  if (inPassword) payload.in_password = inPassword;
  if (outPassword) payload.out_password = outPassword;
  return payload;
}

/* ===================================================================== 日志 */

function loadLogsInto(panel) {
  var body = $('[data-log-el="body"]', panel);
  if (!body) return;
  api('/api/logs', { params: { limit: 300 } }).then(function (data) {
    if (!data.logs.length) { body.innerHTML = '<div class="empty">暂无日志</div>'; return; }
    body.innerHTML = '<table class="simple"><thead><tr><th class="nowrap">时间</th><th>级别</th><th>来源</th><th>内容</th></tr></thead><tbody>' +
      data.logs.map(function (log) {
        return '<tr><td class="nowrap">' + esc(fmtFull(log.ts)) + '</td>' +
          '<td><span class="log-level ' + esc(log.level) + '">' + esc(log.level) + '</span></td>' +
          '<td class="nowrap">' + esc(log.source) + '</td>' +
          '<td>' + esc(log.message) + '</td></tr>';
      }).join('') + '</tbody></table>';
  }).catch(function (err) { body.innerHTML = '<div class="empty">加载失败：' + esc(err.message) + '</div>'; });
}

function openLogsTab() {
  var opened = openWorkTab({
    key: 'view:logs',
    viewName: 'logs',
    icon: '📋',
    title: '运行日志',
    html: '<div class="panel"><div class="panel-head"><h2>运行日志</h2>' +
      '<div class="spacer"></div>' +
      '<button class="btn small" data-act="log-refresh">刷新</button></div>' +
      '<div data-log-el="body" class="card" style="padding:0;overflow:auto;max-height:calc(100vh - 180px)">正在加载…</div></div>',
    onMount: function (panel) {
      panel.addEventListener('click', function (event) {
        if (event.target.closest('[data-act="log-refresh"]')) loadLogsInto(panel);
      });
      loadLogsInto(panel);
    }
  });
  if (opened.reused && opened.panel) loadLogsInto(opened.panel);
  return opened;
}

/* ===================================================================== Google 在线 Office */

function updateGoogleStatusState(googleStatus) {
  if (!state.boot) state.boot = {};
  state.boot.google = googleStatus || {};
  refreshToolsGoogleCard();
}

function googleStatusHtml(g) {
  g = g || {};
  if (g.authorized) {
    return '<div class="google-status-line">' +
      '<span class="tag ok">已连接</span>' +
      '<span>' + esc(g.user_email || 'Google 账号已授权') + '</span>' +
      '</div>' +
      '<div class="hint">云端目录：' + esc(g.drive_folder_name || 'FeiniuMail 在线编辑') +
      ' · 默认保存位置：fnmail/mailbox/' + esc(g.default_save_subfolder || '编辑保存') +
      (g.proxy_url ? ' · 代理：' + esc(g.proxy_url) : '') + '</div>';
  }
  if (g.configured) {
    return '<div class="google-status-line">' +
      '<span class="tag">已填凭据 · 未授权</span>' +
      '<span class="hint" style="margin:0">Client ID 已保存，请完成 OAuth 授权以启用在线编辑。</span>' +
      '</div>';
  }
  return '<div class="google-status-line">' +
    '<span class="tag">未配置</span>' +
    '<span class="hint" style="margin:0">配置 Google OAuth 凭据并授权后，可将邮件附件直接打开为 Google Docs / Sheets / Slides 进行在线编辑、下载、回复或存到 NAS。</span>' +
    '</div>';
}

function refreshToolsGoogleCard() {
  var box = $('[data-tool-el="googleStatusBox"]');
  if (!box) return;
  var g = (state.boot && state.boot.google) || {};
  box.innerHTML = googleStatusHtml(g);
  var disBtn = $('[data-act="google-disconnect"]');
  if (disBtn) disBtn.style.display = g.authorized ? '' : 'none';
}

function replaceFileExt(filename, newExt) {
  var text = String(filename || 'document').trim() || 'document';
  var ext = String(newExt || '').replace(/^\./, '').toLowerCase();
  if (!ext) return text;
  var dot = text.lastIndexOf('.');
  var base = dot > 0 ? text.slice(0, dot) : text;
  return base + '.' + ext;
}

function stripFileExt(filename) {
  var text = String(filename || 'document').trim();
  var dot = text.lastIndexOf('.');
  return dot > 0 ? text.slice(0, dot) : (text || 'document');
}

function fmtIsoTime(iso) {
  if (!iso) return '';
  var d = new Date(iso);
  if (isNaN(d.getTime())) return String(iso);
  return fmtFull(Math.floor(d.getTime() / 1000));
}

function renderOfficeErrorPage(stage, opts) {
  if (!stage) return;
  opts = opts || {};
  var suiteName = opts.suiteName || '在线文档';
  var reason = opts.reason || '当前页面无法在标签页内正常显示';
  var externalUrl = opts.externalUrl || '';
  var actAttr = opts.actAttr || 'data-go-act';
  if (stage.classList && typeof stage.classList.remove === 'function') {
    stage.classList.remove('is-frame');
  }
  var title = externalUrl
    ? ('⚠️ 当前页面无法内嵌打开' + suiteName)
    : ('⚠️ 打开' + suiteName + '失败');
  var guideText = externalUrl
    ? '浏览器可能拦截了跨站第三方登录 Cookie，或目标站点限制了内嵌显示。请点击下方「在独立窗口打开文档」直接查看与编辑；编辑保存后，回到本标签页顶部即可下载到本地、存到 NAS 或用附件回复 / 发信。'
    : '请检查网络与授权配置后重试，或点击「查看配置教程」按步骤核对设置。';
  stage.innerHTML =
    '<div class="office-error-page">' +
    '  <div class="office-error-card">' +
    '    <h3>' + esc(title) + '</h3>' +
    '    <div class="office-error-reason">' + esc(reason) + '</div>' +
    '    <p>' + esc(guideText) + '</p>' +
    '    <div class="office-error-actions">' +
    (externalUrl
      ? '      <a class="btn primary" href="' + esc(externalUrl) + '" target="_blank" rel="noopener">↗ 在独立窗口打开文档</a>'
      : '') +
    '      <button type="button" class="btn" ' + actAttr + '="retry">🔄 重新尝试内嵌打开</button>' +
    '      <button type="button" class="btn ghost" ' + actAttr + '="open-setup">⚙️ 查看配置教程</button>' +
    '    </div>' +
    '  </div>' +
    '</div>';
}

function mountOfficeIframe(stage, opts) {
  opts = opts || {};
  var noop = function () {};
  if (!stage) return noop;
  var embedUrl = opts.embedUrl || '';
  var externalUrl = opts.externalUrl || embedUrl;
  var suiteName = opts.suiteName || '在线文档';
  var actAttr = opts.actAttr || 'data-go-act';
  if (!embedUrl) {
    renderOfficeErrorPage(stage, {
      suiteName: suiteName,
      reason: '未获取到有效的在线文档地址',
      externalUrl: externalUrl,
      actAttr: actAttr
    });
    return noop;
  }

  var settled = false;
  var loadTimer = null;
  var abortCtrl = (typeof AbortController === 'function') ? new AbortController() : null;

  function clearWatchers() {
    if (loadTimer) {
      clearTimeout(loadTimer);
      loadTimer = null;
    }
    if (abortCtrl) {
      try { abortCtrl.abort(); } catch (e) { /* 忽略 */ }
    }
  }

  function cleanup() {
    settled = true;
    clearWatchers();
  }

  function fail(reason) {
    if (settled) return;
    settled = true;
    clearWatchers();
    renderOfficeErrorPage(stage, {
      suiteName: suiteName,
      reason: reason,
      externalUrl: externalUrl,
      actAttr: actAttr
    });
  }

  if (stage.classList && typeof stage.classList.add === 'function') {
    stage.classList.add('is-frame');
  }
  stage.innerHTML = '';

  var loadingEl = document.createElement('div');
  loadingEl.className = 'office-frame-loading';
  loadingEl.textContent = '正在内嵌加载' + suiteName + '，请稍候…';
  stage.appendChild(loadingEl);

  var iframe = document.createElement('iframe');
  iframe.className = 'google-office-frame';
  if (typeof iframe.setAttribute === 'function') {
    iframe.setAttribute('allow', 'clipboard-read; clipboard-write; fullscreen');
    if (opts.referrerPolicy) iframe.setAttribute('referrerpolicy', opts.referrerPolicy);
  } else {
    iframe.allow = 'clipboard-read; clipboard-write; fullscreen';
    if (opts.referrerPolicy) iframe.referrerPolicy = opts.referrerPolicy;
  }

  iframe.addEventListener('load', function () {
    if (settled) return;
    settled = true;
    clearWatchers();
    if (loadingEl && typeof loadingEl.remove === 'function') {
      loadingEl.remove();
    } else if (loadingEl && loadingEl.parentNode) {
      loadingEl.parentNode.removeChild(loadingEl);
    }
  });
  iframe.addEventListener('error', function () {
    fail('浏览器内嵌窗口加载失败');
  });

  stage.appendChild(iframe);

  loadTimer = setTimeout(function () {
    fail('内嵌加载超时（15 秒未响应），可能是当前浏览器网络无法直连该文档服务或跨站连接被拦截');
  }, 15000);
  if (loadTimer && typeof loadTimer.unref === 'function') loadTimer.unref();

  if (abortCtrl && typeof fetch === 'function' && /^https?:\/\//i.test(embedUrl)) {
    try {
      var probeOrigin = new URL(embedUrl).origin;
      fetch(probeOrigin + '/favicon.ico', {
        mode: 'no-cors',
        cache: 'no-store',
        signal: abortCtrl.signal
      }).catch(function () {
        if (settled || (abortCtrl && abortCtrl.signal && abortCtrl.signal.aborted)) return;
        fail('当前浏览器无法直连 ' + probeOrigin + '，请检查浏览器网络/代理或在独立窗口中尝试打开');
      });
    } catch (e) { /* 忽略 URL 构造或探测异常 */ }
  }

  iframe.src = embedUrl;
  if (typeof iframe.setAttribute === 'function') {
    iframe.setAttribute('src', embedUrl);
  }
  return cleanup;
}

function openGoogleSetupTab(arg) {
  var opts = (typeof arg === 'function') ? { onAuthorized: arg } : (arg || {});
  var onAuthorized = typeof opts.onAuthorized === 'function' ? opts.onAuthorized : (typeof opts.onReady === 'function' ? opts.onReady : null);
  var pendingName = opts.pendingName || '';

  function buildPendingHtml(name) {
    if (!name) return '';
    return '<div class="setup-pending-banner">📄 待打开附件：<b>' + esc(name) + '</b> —— 完成下方配置与授权后，将自动跳转并内嵌打开该文档。</div>';
  }

  var existing = findWorkTabByKey('view:google-setup');
  if (existing) {
    existing._setupCtx = { onReady: onAuthorized, pendingName: pendingName };
    var pBox = $('[data-gset="pendingBanner"]', existing.panel);
    if (pBox) pBox.innerHTML = buildPendingHtml(pendingName);
    activateWorkTab(existing.id);
    return { id: existing.id, panel: existing.panel, reused: true };
  }

  var pollTimer = null;
  var msgHandler = null;
  var activeAuthTab = 'device';
  var lastWebState = '';
  var lastWebRedirect = '';

  function stopBackgroundWatchers() {
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
    if (msgHandler && typeof window !== 'undefined' && window.removeEventListener) {
      window.removeEventListener('message', msgHandler);
      msgHandler = null;
    }
  }

  var opened = openWorkTab({
    key: 'view:google-setup',
    viewName: 'google-setup',
    icon: '⚙️',
    title: 'Google 文档配置教程',
    cls: 'setup-guide-tab',
    html:
      '<div class="panel"><div class="setup-guide-wrap">' +
      '  <div class="panel-head">' +
      '    <h2>Google 在线文档配置教程</h2>' +
      '    <span class="hint" style="margin:0">仅需配置一次，授权完成后打开附件将默认直接内嵌显示</span>' +
      '    <div class="spacer"></div>' +
      '    <button type="button" class="btn ghost small" data-tab-close-self="1">关闭教程页</button>' +
      '  </div>' +
      '  <div data-gset="pendingBanner">' + buildPendingHtml(pendingName) + '</div>' +
      '  <div class="card" style="margin-bottom:14px"><div data-gset="statusBox"><div class="hint">正在读取当前配置状态…</div></div></div>' +
      '  <div class="setup-step-box">' +
      '    <h4>第一步：3 步获取免费 Google OAuth 凭据（仅需一次）</h4>' +
      '    <ol>' +
      '      <li>打开 <a href="https://console.cloud.google.com/apis/library/drive.googleapis.com" target="_blank" rel="noopener">Google Cloud Console</a>，创建项目并启用 <b>Google Drive API</b>。</li>' +
      '      <li>在「OAuth 同意屏幕」中选择「外部」，添加你自己的 Gmail 为测试用户；权限范围仅申请最小非敏感权限 <code>drive.file</code>（无法访问你网盘里的其他文件）。</li>' +
      '      <li>在「凭据 → 创建凭据 → OAuth 客户端 ID」中选择：<br>' +
      '        · 推荐：<b>电视和输入受限设备 (TVs and Limited Input devices)</b>（局域网 IP 免回调地址，最省心）；<br>' +
      '        · 或：<b>桌面应用 (Desktop app)</b> / <b>Web 应用</b>（使用下方「方式二：浏览器跳转 / 粘贴回调授权」）。创建后可下载 JSON 一键导入。</li>' +
      '    </ol>' +
      '  </div>' +
      '  <div class="card">' +
      '    <div class="card-title">第二步：填写或导入凭据</div>' +
      '    <div class="field-row" style="align-items:center;margin-bottom:8px">' +
      '      <label class="btn small" style="flex:0 0 auto;cursor:pointer">📂 导入 client_secret_*.json<input data-gset="jsonFile" type="file" accept=".json,application/json" style="display:none"></label>' +
      '      <span class="hint" style="margin:0">仅在本地浏览器解析提取 Client ID / Secret，不会上传原始 JSON 文件。</span>' +
      '    </div>' +
      '    <div class="field"><label>OAuth Client ID</label><input data-gset="clientId" type="text" placeholder="例如：1234567890-xxxx.apps.googleusercontent.com"></div>' +
      '    <div class="field"><label>OAuth Client Secret</label><input data-gset="clientSecret" type="password" placeholder="已保存则留空保持不变"></div>' +
      '    <div class="field-row">' +
      '      <div class="field"><label>HTTP 代理地址（可选，国内 NAS 网络推荐）</label><input data-gset="proxyUrl" type="text" placeholder="例如：http://192.168.1.2:7890"></div>' +
      '      <div class="field"><label>Google Drive 专用目录名</label><input data-gset="driveFolder" type="text" placeholder="FeiniuMail 在线编辑"></div>' +
      '    </div>' +
      '    <div class="field-row" style="align-items:flex-end">' +
      '      <div class="field"><label>默认保存到 NAS 的子目录（位于 fnmail/mailbox/ 下）</label><input data-gset="saveSubfolder" type="text" placeholder="编辑保存"></div>' +
      '      <div class="field" style="flex:0 0 auto"><button type="button" class="btn" data-gact="save-config">保存配置</button></div>' +
      '    </div>' +
      '  </div>' +
      '  <div class="card" style="margin-top:14px">' +
      '    <div class="card-title">第三步：完成账号授权</div>' +
      '    <div class="oauth-tabs">' +
      '      <button type="button" class="is-active" data-gtab="device">方式一：设备码快捷授权（推荐，适配局域网 IP）</button>' +
      '      <button type="button" data-gtab="web">方式二：浏览器跳转 / 粘贴回调授权（桌面或 Web 客户端）</button>' +
      '    </div>' +
      '    <div data-gpanel="device">' +
      '      <div class="hint">适用于 Google Cloud「电视和输入受限设备」类型客户端：无需设置回调地址，用手机或电脑打开链接输入授权码即可完成绑定。若 Google 授权确认页出现权限复选框，请务必勾选「Google 云端硬盘」后再点继续。</div>' +
      '      <div style="margin-top:8px"><button type="button" class="btn primary" data-gact="device-start">获取设备授权码</button></div>' +
      '      <div data-gset="deviceBox"></div>' +
      '    </div>' +
      '    <div data-gpanel="web" style="display:none">' +
      '      <div class="hint">若创建的是「桌面应用 (Desktop app)」请点击下方「生成桌面授权链接」；若创建的是「Web 应用」，请先把 <code>' + esc(location.origin + '/api/google/oauth/callback') + '</code> 加入 Google Cloud 授权重定向 URI，再点「自动回调授权」。若 Google 授权确认页出现权限复选框，请务必勾选「Google 云端硬盘」后再点继续。</div>' +
      '      <div class="field-row" style="margin-top:8px;flex-wrap:wrap;gap:8px">' +
      '        <button type="button" class="btn primary" data-gact="web-loopback" style="flex:0 0 auto">生成桌面授权链接（127.0.0.1 粘贴兑换）</button>' +
      '        <button type="button" class="btn" data-gact="web-auto" style="flex:0 0 auto">使用当前地址自动回调授权</button>' +
      '      </div>' +
      '      <div data-gset="webLinkBox" style="margin-top:8px"></div>' +
      '      <div class="field" style="margin-top:10px">' +
      '        <label>授权完成后，粘贴浏览器跳转后的完整地址栏链接（或授权码）</label>' +
      '        <div class="field-row">' +
      '          <input data-gset="webCodeInput" type="text" placeholder="例如：http://127.0.0.1/?state=...&code=...">' +
      '          <button type="button" class="btn primary" data-gact="web-exchange" style="flex:0 0 auto">确认绑定</button>' +
      '        </div>' +
      '      </div>' +
      '    </div>' +
      '    <div class="setup-guide-foot">' +
      '      <button type="button" class="btn danger" data-gact="disconnect" style="display:none">断开授权</button>' +
      '      <div class="spacer"></div>' +
      '      <button type="button" class="btn ghost" data-tab-close-self="1">返回</button>' +
      '    </div>' +
      '  </div>' +
      '</div></div>',
    onClose: stopBackgroundWatchers,
    onMount: function (wrapper, tabId) {
      var tabEntry = getWorkTab(tabId);
      if (tabEntry) tabEntry._setupCtx = { onReady: onAuthorized, pendingName: pendingName };

      function gEl(name) { return $('[data-gset="' + name + '"]', wrapper); }

      function applyStatus(g) {
        updateGoogleStatusState(g);
        var box = gEl('statusBox');
        if (box) box.innerHTML = googleStatusHtml(g);
        if (gEl('clientId') && !gEl('clientId').value && g.client_id) gEl('clientId').value = g.client_id;
        if (gEl('clientSecret')) {
          gEl('clientSecret').placeholder = g.has_client_secret ? '已加密保存，留空保持不变' : '请输入 Client Secret';
        }
        if (gEl('proxyUrl') && !gEl('proxyUrl').value && g.proxy_url) gEl('proxyUrl').value = g.proxy_url;
        if (gEl('driveFolder') && !gEl('driveFolder').value) gEl('driveFolder').value = g.drive_folder_name || 'FeiniuMail 在线编辑';
        if (gEl('saveSubfolder') && !gEl('saveSubfolder').value) gEl('saveSubfolder').value = g.default_save_subfolder || '编辑保存';
        var disBtn = $('[data-gact="disconnect"]', wrapper);
        if (disBtn) disBtn.style.display = g.authorized ? '' : 'none';
      }

      function saveCurrentConfig() {
        var body = {
          client_id: (gEl('clientId') && gEl('clientId').value.trim()) || '',
          proxy_url: (gEl('proxyUrl') && gEl('proxyUrl').value.trim()) || '',
          drive_folder_name: (gEl('driveFolder') && gEl('driveFolder').value.trim()) || 'FeiniuMail 在线编辑',
          default_save_subfolder: (gEl('saveSubfolder') && gEl('saveSubfolder').value.trim()) || '编辑保存'
        };
        var secretVal = gEl('clientSecret') ? gEl('clientSecret').value.trim() : '';
        if (secretVal) body.client_secret = secretVal;
        return api('/api/google/config', { method: 'POST', body: body }).then(function (data) {
          if (gEl('clientSecret')) gEl('clientSecret').value = '';
          applyStatus(data.google);
          return data.google;
        });
      }

      function finishAuthorized(g) {
        stopBackgroundWatchers();
        applyStatus(g);
        toast('Google 账号授权成功' + (g.user_email ? '：' + g.user_email : ''), 'ok');
        var cur = getWorkTab(tabId);
        var cb = (cur && cur._setupCtx && typeof cur._setupCtx.onReady === 'function')
          ? cur._setupCtx.onReady
          : null;
        if (cur && cur._setupCtx) cur._setupCtx.onReady = null;
        if (cb) {
          closeWorkTab(tabId);
          cb(g);
        }
      }

      function switchTab(name) {
        activeAuthTab = name;
        $$('[data-gtab]', wrapper).forEach(function (b) {
          b.classList.toggle('is-active', b.dataset.gtab === name);
        });
        $$('[data-gpanel]', wrapper).forEach(function (p) {
          p.style.display = p.dataset.gpanel === name ? '' : 'none';
        });
      }

      api('/api/google/status').then(function (data) { applyStatus(data.google || {}); }).catch(function (err) {
        toast(err.message, 'err');
      });

      var jsonInput = gEl('jsonFile');
      if (jsonInput) {
        jsonInput.addEventListener('change', function () {
          var file = jsonInput.files && jsonInput.files[0];
          if (!file) return;
          var reader = new FileReader();
          reader.onload = function () {
            try {
              var obj = JSON.parse(String(reader.result || '{}'));
              var sec = obj.installed || obj.web || obj;
              if (!sec || !sec.client_id) throw new Error('未在 JSON 中找到 client_id 字段');
              gEl('clientId').value = String(sec.client_id).trim();
              if (sec.client_secret) gEl('clientSecret').value = String(sec.client_secret).trim();
              if (obj.installed) switchTab('web');
              toast('已导入 OAuth 凭据，请点击「保存配置」或直接开始授权', 'ok');
            } catch (err) {
              toast('JSON 解析失败：' + err.message, 'err');
            }
            jsonInput.value = '';
          };
          reader.readAsText(file);
        });
      }

      if (typeof window !== 'undefined' && window.addEventListener) {
        msgHandler = function (event) {
          if (event.origin !== location.origin) return;
          var data = event.data;
          if (!data || data.type !== 'fnmail-google-auth') return;
          if (data.ok) {
            api('/api/google/status').then(function (res) { finishAuthorized(res.google || {}); }).catch(function () {});
          } else {
            toast(data.message || 'Google 授权失败', 'err');
          }
        };
        window.addEventListener('message', msgHandler);
      }

      wrapper.addEventListener('click', function (event) {
        var tabBtn = event.target.closest('[data-gtab]');
        if (tabBtn) { switchTab(tabBtn.dataset.gtab); return; }

        var actBtn = event.target.closest('[data-gact]');
        if (!actBtn) return;
        var act = actBtn.dataset.gact;

        if (act === 'save-config') {
          saveCurrentConfig().then(function () { toast('Google Office 配置已保存', 'ok'); })
            .catch(function (err) { toast(err.message, 'err'); });
          return;
        }

        if (act === 'disconnect') {
          confirmBox('断开 Google 授权', '确定要断开当前 Google 账号授权吗？本地邮件与已保存到 NAS 的文件不会受影响。', function () {
            api('/api/google/disconnect', { method: 'POST', body: {} }).then(function (data) {
              applyStatus(data.google || {});
              toast('已断开 Google 授权', 'ok');
            }).catch(function (err) { toast(err.message, 'err'); });
          });
          return;
        }

        if (act === 'device-start') {
          stopBackgroundWatchers();
          saveCurrentConfig().then(function () {
            return api('/api/google/oauth/device/start', { method: 'POST', body: {} });
          }).then(function (info) {
            var box = gEl('deviceBox');
            if (box) {
              box.innerHTML =
                '<div class="oauth-code-box">' +
                '  <div class="hint" style="margin:0">请打开下面链接并输入授权码完成绑定（等待确认中…）</div>' +
                '  <div class="oauth-user-code">' + esc(info.user_code) + '</div>' +
                '  <a class="btn primary" href="' + esc(info.verification_url) + '" target="_blank" rel="noopener">↗ 打开 ' + esc(info.verification_url) + '</a>' +
                '  <div data-gset="pollStatus" class="hint" style="margin-top:8px">正在自动等待你的 Google 账号确认…</div>' +
                '</div>';
            }
            var intervalMs = Math.max(3, Number(info.interval || 5)) * 1000;
            pollTimer = setInterval(function () {
              api('/api/google/oauth/device/poll', { method: 'POST', body: { device_code: info.device_code } })
                .then(function (res) {
                  if (res.status === 'authorized') {
                    finishAuthorized(res.google || {});
                    return;
                  }
                  var pStatus = gEl('pollStatus');
                  if (pStatus) {
                    pStatus.textContent = res.status === 'slow_down'
                      ? 'Google 要求放慢查询频率，仍在等待授权确认…'
                      : '正在自动等待你在 Google 页面完成授权确认…';
                  }
                })
                .catch(function (err) {
                  stopBackgroundWatchers();
                  var pStatus = gEl('pollStatus');
                  if (pStatus) pStatus.textContent = '授权已停止：' + err.message;
                  toast(err.message, 'err');
                });
            }, intervalMs);
          }).catch(function (err) {
            toast(err.message, 'err');
          });
          return;
        }

        if (act === 'web-loopback' || act === 'web-auto') {
          var redirectUri = act === 'web-auto'
            ? (location.origin + '/api/google/oauth/callback')
            : 'http://127.0.0.1';
          saveCurrentConfig().then(function () {
            return api('/api/google/oauth/web/start', { method: 'POST', body: { redirect_uri: redirectUri } });
          }).then(function (res) {
            lastWebState = res.state || '';
            lastWebRedirect = res.redirect_uri || redirectUri;
            var box = gEl('webLinkBox');
            if (box) {
              box.innerHTML = '<div class="hint" style="margin:0">' +
                '已生成授权链接：<a href="' + esc(res.auth_url) + '" target="_blank" rel="noopener">↗ 点击在新窗口打开 Google 授权页</a>' +
                (act === 'web-loopback'
                  ? '。授权后浏览器会跳转到无法访问的 <code>http://127.0.0.1/?state=...&code=...</code>，这是正常现象，请直接复制<b>完整地址栏链接</b>粘贴到下方输入框并点「确认绑定」。'
                  : '。授权完成后窗口会自动通知本页并关闭。') +
                '</div>';
            }
            try { window.open(res.auth_url, '_blank', 'noopener'); } catch (e) { /* 忽略弹窗拦截 */ }
          }).catch(function (err) {
            toast(err.message, 'err');
          });
          return;
        }

        if (act === 'web-exchange') {
          var rawInput = (gEl('webCodeInput') && gEl('webCodeInput').value.trim()) || '';
          if (!rawInput) { toast('请先粘贴授权后的回调链接或授权码', 'err'); return; }
          api('/api/google/oauth/web/exchange', {
            method: 'POST',
            body: {
              code_or_url: rawInput,
              redirect_uri: lastWebRedirect || '',
              state: lastWebState || '',
              verify_state: true
            }
          }).then(function (data) {
            finishAuthorized(data.google || {});
          }).catch(function (err) {
            toast(err.message, 'err');
          });
        }
      });
    }
  });
  return opened;
}

var openGoogleSetupModal = openGoogleSetupTab;

function openGoogleSaveNasModal(sessionData, exportExt, exportFilename, onSaved) {
  var defaultSub = (sessionData && sessionData.default_save_subfolder) ||
    ((state.boot && state.boot.google && state.boot.google.default_save_subfolder) || '编辑保存');
  var sessionId = sessionData.session.id;
  openModal(
    modalHeader('保存到 NAS 共享目录') +
    '<div class="modal-body">' +
    '  <div class="hint" style="margin-bottom:10px">文件将直接从 Google 云端导出最新编辑版本并写入飞牛共享目录：<code>应用文件 / fnmail / mailbox /</code></div>' +
    '  <div class="field"><label>目标子目录（相对 mailbox/，可填如「编辑保存」或「合同/2026」）</label>' +
    '    <input data-gnas="subfolder" type="text" value="' + esc(defaultSub) + '"></div>' +
    '  <div class="field"><label>保存文件名（格式：.' + esc(exportExt) + '）</label>' +
    '    <input data-gnas="filename" type="text" value="' + esc(exportFilename) + '"></div>' +
    '  <div class="field">' +
    '    <label style="display:flex;align-items:center;gap:6px;cursor:pointer">' +
    '      <input data-gnas="overwrite" type="checkbox"> 同名文件直接覆盖（不勾选则自动编号保留，如 report (1).' + esc(exportExt) + '）' +
    '    </label>' +
    '  </div>' +
    '</div>' +
    '<div class="modal-foot">' +
    '  <div class="spacer"></div>' +
    '  <button class="btn ghost" data-act="close-modal">取消</button>' +
    '  <button class="btn primary" data-gnas-act="save">立即保存到 NAS</button>' +
    '</div>',
    {
      onMount: function (wrapper) {
        var btn = $('[data-gnas-act="save"]', wrapper);
        if (!btn) return;
        btn.addEventListener('click', function () {
          var subfolder = $('[data-gnas="subfolder"]', wrapper).value.trim();
          var filename = $('[data-gnas="filename"]', wrapper).value.trim();
          var overwrite = !!$('[data-gnas="overwrite"]', wrapper).checked;
          btn.disabled = true;
          btn.textContent = '正在导出并保存…';
          api('/api/google/sessions/' + sessionId + '/save-nas', {
            method: 'POST',
            body: { format: exportExt, subfolder: subfolder, filename: filename, overwrite: overwrite }
          }).then(function (res) {
            closeModal();
            toast('已保存到 NAS：' + res.rel_path, 'ok');
            if (typeof onSaved === 'function') onSaved(res);
          }).catch(function (err) {
            btn.disabled = false;
            btn.textContent = '立即保存到 NAS';
            toast(err.message, 'err');
          });
        });
      }
    }
  );
}

function ensureOrigMessageForReply(opts) {
  var msg = opts && opts.msg;
  if (msg && msg.id && (msg.text !== undefined || msg.quote_html !== undefined) && msg.from !== undefined) {
    return Promise.resolve(msg);
  }
  if (!opts || !opts.messageId) return Promise.resolve(null);
  return api('/api/messages/' + opts.messageId).then(function (data) {
    return (data && data.message) || null;
  });
}

function openGoogleOfficeTab(opts) {
  opts = opts || {};
  var messageId = opts.messageId;
  var partIndex = opts.partIndex;
  var label = opts.name || '附件';
  if (!messageId || partIndex === undefined || partIndex === null) {
    toast('缺少原邮件附件信息，无法启动 Google 在线编辑', 'err');
    return null;
  }

  var knownGoogle = state.boot && state.boot.google;
  if (knownGoogle && !knownGoogle.authorized) {
    openGoogleSetupTab({
      pendingName: label,
      onAuthorized: function () { openGoogleOfficeTab(opts); }
    });
    return null;
  }

  var tabKey = 'google-office:' + messageId + ':' + partIndex;
  var embedCleanup = null;
  function cleanupEmbed() {
    if (embedCleanup) {
      try { embedCleanup(); } catch (e) { /* 忽略 */ }
      embedCleanup = null;
    }
  }

  var opened = openWorkTab({
    key: tabKey,
    icon: '☁️',
    title: '云端编辑：' + label,
    cls: 'google-office-tab',
    html:
      '<div class="google-bar">' +
      '  <div class="google-bar-title">' +
      '    <span class="file-badge sm ' + fileBadgeFor(label).cls + '">' + esc(fileBadgeFor(label).text) + '</span>' +
      '    <strong data-go-el="docTitle">' + esc(label) + '</strong>' +
      '  </div>' +
      '  <span class="google-meta" data-go-el="metaText">正在准备云端文档…</span>' +
      '  <div class="spacer"></div>' +
      '</div>' +
      '<div class="google-stage"><div class="preview-status">正在连接 Google Drive 并转换文档格式，请稍候…</div></div>',
    onClose: cleanupEmbed,
    onMount: function (panel, tabId) {
      var sessionData = null;
      var lastSaved = null;

      function goEl(name) { return $('[data-go-el="' + name + '"]', panel); }

      function currentExport() {
        var fmtSel = goEl('exportFmt');
        var nameInput = goEl('exportName');
        var fmt = (fmtSel && fmtSel.value) || (sessionData && sessionData.default_export_ext) || 'docx';
        var fname = (nameInput && nameInput.value.trim()) || replaceFileExt(label, fmt);
        return { format: fmt, filename: fname };
      }

      function renderStage() {
        var stage = $('.google-stage', panel);
        if (!stage || !sessionData) return;
        cleanupEmbed();
        var s = sessionData.session;
        var externalUrl = s.edit_url || s.preview_url || '';
        var embedUrl = s.edit_url
          ? (s.edit_url + (s.edit_url.indexOf('?') >= 0 ? '&' : '?') + 'embedded=true')
          : (s.preview_url || '');
        embedCleanup = mountOfficeIframe(stage, {
          suiteName: ' Google 在线文档',
          embedUrl: embedUrl,
          externalUrl: externalUrl,
          referrerPolicy: 'no-referrer',
          actAttr: 'data-go-act'
        });
      }

      function renderWorkspace(data) {
        sessionData = data;
        var s = data.session;
        var badge = fileBadgeFor(s.orig_filename);
        setWorkTabTitle(tabId, '云端编辑：' + s.orig_filename);
        var tab = getWorkTab(tabId);
        if (tab) tab.tooltip = 'Google 云端编辑：' + s.orig_filename;
        var formats = data.export_formats || [];
        var defExt = data.default_export_ext || (formats[0] && formats[0].ext) || 'docx';
        var defName = data.default_export_filename || replaceFileExt(s.orig_filename, defExt);
        var metaPieces = [];
        metaPieces.push(data.reused ? '已复用会话' : '已转换');
        if (s.remote_modified_time) metaPieces.push(fmtIsoTime(s.remote_modified_time));

        var bar = $('.google-bar', panel);
        bar.innerHTML =
          '<div class="google-bar-title">' +
          '  <span class="file-badge sm ' + badge.cls + '">' + esc(badge.text) + '</span>' +
          '  <strong data-go-el="docTitle" title="' + esc(s.orig_filename) + '">' + esc(s.orig_filename) + '</strong>' +
          '</div>' +
          '<span class="google-meta" data-go-el="metaText">' + esc(metaPieces.join(' · ')) + '</span>' +
          '<div class="spacer"></div>' +
          '<div class="google-export-inline">' +
          '  <select data-go-el="exportFmt" title="导出格式">' +
          formats.map(function (f) {
            return '<option value="' + esc(f.ext) + '"' + (f.ext === defExt ? ' selected' : '') + '>' + esc(f.label) + '</option>';
          }).join('') +
          '  </select>' +
          '  <input data-go-el="exportName" type="text" value="' + esc(defName) + '" title="导出文件名">' +
          '</div>' +
          '<button type="button" class="btn small netease-outline" data-go-act="download">⬇ 保存到本地</button>' +
          '<button type="button" class="btn small" data-go-act="save-nas">💾 存到 NAS</button>' +
          '<button type="button" class="btn small" data-go-el="openNasBtn" data-go-act="open-nas-file" style="' + (lastSaved ? '' : 'display:none') + '">📂 用 NAS 打开</button>' +
          '<div class="dd-wrap is-right">' +
          '  <button type="button" class="btn small" data-dd-toggle="1">✉ 用附件回复 / 发信 <span class="dd-caret">▾</span></button>' +
          '  <div class="dd-menu">' +
          '    <button type="button" class="dd-item" data-go-act="reply">↩ 直接回复原邮件</button>' +
          '    <button type="button" class="dd-item" data-go-act="reply-all">↩ 回复全部</button>' +
          '    <button type="button" class="dd-item" data-go-act="new-mail">✉ 发起新邮件</button>' +
          '  </div>' +
          '</div>' +
          '<button type="button" class="btn small ghost" data-go-act="embed-error">内嵌打不开？</button>' +
          '<div class="dd-wrap is-right">' +
          '  <button type="button" class="btn small" data-dd-toggle="1" title="更多操作">⋯ 更多 <span class="dd-caret">▾</span></button>' +
          '  <div class="dd-menu">' +
          '    <a class="dd-item" href="' + esc(s.edit_url || s.preview_url || '') + '" target="_blank" rel="noopener">↗ 在独立窗口打开</a>' +
          '    <button type="button" class="dd-item" data-go-act="sync">🔄 同步云端状态</button>' +
          '    <button type="button" class="dd-item" data-go-act="reupload">⤴ 重新上传原附件</button>' +
          '    <button type="button" class="dd-item" data-go-act="open-setup">⚙️ Google 配置教程</button>' +
          '    <div class="dd-sep"></div>' +
          '    <button type="button" class="dd-item danger" data-go-act="delete-cloud">🗑 删除云端副本</button>' +
          '  </div>' +
          '</div>';

        var fmtSel = goEl('exportFmt');
        var nameInput = goEl('exportName');
        if (fmtSel && nameInput) {
          fmtSel.addEventListener('change', function () {
            nameInput.value = replaceFileExt(nameInput.value || s.orig_filename, fmtSel.value);
          });
        }
        renderStage();
      }

      function redirectToSetup(cb) {
        if (!state.boot) state.boot = {};
        if (state.boot.google) state.boot.google.authorized = false;
        cleanupEmbed();
        if (!sessionData) {
          closeWorkTab(tabId);
        }
        openGoogleSetupTab({
          pendingName: label,
          onAuthorized: cb || function () { openGoogleOfficeTab(opts); }
        });
      }

      function loadSession(forceNew) {
        cleanupEmbed();
        var stage = $('.google-stage', panel);
        if (stage) {
          stage.classList.remove('is-frame');
          stage.innerHTML = '<div class="preview-status">' + (forceNew ? '正在重新上传原附件到 Google Drive…' : '正在连接 Google Drive 并准备在线文档…') + '</div>';
        }
        return api('/api/messages/' + messageId + '/parts/' + partIndex + '/google-open', {
          method: 'POST',
          body: { force_new: !!forceNew }
        }).then(function (data) {
          renderWorkspace(data);
        }).catch(function (err) {
          if (err && err.status === 401) {
            redirectToSetup(sessionData ? function () { loadSession(forceNew); } : null);
            toast(err.message || '请先完成 Google 账号授权配置', 'err');
            return;
          }
          if (stage) {
            renderOfficeErrorPage(stage, {
              suiteName: ' Google 在线文档',
              reason: err.message || '打开 Google 在线文档失败',
              externalUrl: (sessionData && sessionData.session && (sessionData.session.edit_url || sessionData.session.preview_url)) || '',
              actAttr: 'data-go-act'
            });
          }
          toast(err.message, 'err');
        });
      }

      function stageAndCompose(mode, triggerBtn) {
        if (!sessionData) return;
        var exp = currentExport();
        var origText = triggerBtn ? triggerBtn.textContent : '';
        if (triggerBtn) { triggerBtn.disabled = true; triggerBtn.textContent = '正在导出附件…'; }
        var origMsgPromise = (mode === 'reply' || mode === 'reply-all')
          ? ensureOrigMessageForReply(opts)
          : Promise.resolve(null);
        Promise.all([
          origMsgPromise,
          api('/api/google/sessions/' + sessionData.session.id + '/stage-mail', {
            method: 'POST',
            body: { format: exp.format, filename: exp.filename }
          })
        ]).then(function (results) {
          var origMsg = results[0];
          var staged = results[1];
          if (triggerBtn) { triggerBtn.disabled = false; triggerBtn.textContent = origText; }
          if (mode === 'new-mail' || !origMsg) {
            openCompose({
              mode: 'new',
              accountId: opts.accountId || (sessionData.session && sessionData.session.account_id) || undefined,
              subject: stripFileExt(staged.filename),
              attachments: [staged]
            });
            toast('已将最新编辑版挂载至新邮件草稿', 'ok');
            return;
          }
          var subject = origMsg.subject || '';
          var targets = mode === 'reply-all'
            ? buildReplyAllTargets(origMsg)
            : { to: replyTargetText(origMsg), cc: '' };
          openCompose({
            mode: mode,
            accountId: origMsg.account_id,
            to: targets.to,
            cc: targets.cc,
            subject: /^re:/i.test(subject) ? subject : 'Re: ' + subject,
            html: quoteHtml(origMsg, false),
            inReplyTo: origMsg.message_id || '',
            references: (origMsg.references ? origMsg.references + ' ' : '') + (origMsg.message_id || ''),
            attachments: [staged]
          });
          toast('已将最新编辑版挂载至回复邮件', 'ok');
        }).catch(function (err) {
          if (triggerBtn) { triggerBtn.disabled = false; triggerBtn.textContent = origText; }
          toast(err.message, 'err');
        });
      }

      panel.addEventListener('click', function (event) {
        var actBtn = event.target.closest('[data-go-act]');
        if (!actBtn) return;
        var act = actBtn.dataset.goAct;
        if (act === 'open-setup') {
          openGoogleSetupTab({
            pendingName: label,
            onAuthorized: function () { loadSession(false); }
          });
          return;
        }
        if (act === 'retry') {
          if (sessionData) renderStage();
          else loadSession(false);
          return;
        }
        if (!sessionData) return;

        if (act === 'embed-error') {
          cleanupEmbed();
          var stg = $('.google-stage', panel);
          var s = sessionData.session;
          renderOfficeErrorPage(stg, {
            suiteName: ' Google 在线文档',
            reason: '浏览器拦截了跨站第三方登录 Cookie，或目标页面拒绝在 iframe 中内嵌显示',
            externalUrl: s.edit_url || s.preview_url || '',
            actAttr: 'data-go-act'
          });
          return;
        }
        if (act === 'sync') {
          api('/api/google/sessions/' + sessionData.session.id + '?sync=1').then(function (data) {
            renderWorkspace(data);
            toast('已同步云端最新状态', 'ok');
          }).catch(function (err) { toast(err.message, 'err'); });
          return;
        }
        if (act === 'reupload') {
          confirmBox('重新上传原附件', '将把原邮件中的初始附件重新上传为新的 Google 在线文档副本（不会覆盖你之前在云端的旧副本）。确定继续吗？', function () {
            loadSession(true);
          });
          return;
        }
        if (act === 'download') {
          var exp = currentExport();
          var dlUrl = '/api/google/sessions/' + sessionData.session.id +
            '/download?format=' + encodeURIComponent(exp.format) +
            '&filename=' + encodeURIComponent(exp.filename) +
            '&_gt=' + encodeURIComponent(sessionData.download_ticket || '');
          triggerDownload(dlUrl);
          toast('正在从 Google 云端导出并下载「' + exp.filename + '」', 'ok');
          return;
        }
        if (act === 'reply' || act === 'reply-all' || act === 'new-mail') {
          stageAndCompose(act, actBtn);
          return;
        }
        if (act === 'save-nas') {
          var sExp = currentExport();
          openGoogleSaveNasModal(sessionData, sExp.format, sExp.filename, function (res) {
            lastSaved = res;
            var openNasBtn = goEl('openNasBtn');
            if (openNasBtn) openNasBtn.style.display = '';
          });
          return;
        }
        if (act === 'open-nas-file' && lastSaved && lastSaved.path) {
          loadFnOsSdk().then(function (sdk) {
            if (sdkHasHost(sdk)) return Promise.resolve(sdk.openFile(lastSaved.path));
            var bridge = openerHostOpenFile();
            if (bridge) return Promise.resolve(bridge(lastSaved.path));
            throw new Error('当前环境为独立浏览器，无法直接调起 NAS 默认应用；请在飞牛「文件管理 → 应用文件 → fnmail → mailbox」查看');
          }).then(function () {
            toast('已调起 NAS 默认应用打开', 'ok');
          }).catch(function (err) {
            toast(err.message, 'err');
          });
          return;
        }
        if (act === 'delete-cloud') {
          confirmBox('删除云端副本', '确定要删除 Google Drive 上的这份在线编辑副本吗？（原邮件附件与已保存到 NAS 的文件不受影响）', function () {
            api('/api/google/sessions/' + sessionData.session.id, { method: 'DELETE' }).then(function () {
              toast('已删除 Google 云端副本', 'ok');
              closeWorkTab(tabId);
            }).catch(function (err) { toast(err.message, 'err'); });
          });
        }
      });

      if (!knownGoogle) {
        api('/api/google/status').then(function (res) {
          updateGoogleStatusState(res.google || {});
          if (!res.google || !res.google.authorized) {
            redirectToSetup(function () { openGoogleOfficeTab(opts); });
            return;
          }
          loadSession(false);
        }).catch(function (err) {
          var stage = $('.google-stage', panel);
          if (stage) {
            renderOfficeErrorPage(stage, {
              suiteName: ' Google 在线文档',
              reason: err.message || '读取 Google 配置状态失败',
              externalUrl: '',
              actAttr: 'data-go-act'
            });
          }
          toast(err.message, 'err');
        });
      } else {
        loadSession(false);
      }
    }
  });
  return opened;
}

if (typeof window !== 'undefined') {
  window.FnmailGoogleOffice = {
    open: openGoogleOfficeTab,
    openSetup: openGoogleSetupTab
  };
}

/* ===================================================================== 金山在线文档 / WPS（三模式） */

function updateWpsStatusState(wpsStatus) {
  if (!state.boot) state.boot = {};
  state.boot.wps = wpsStatus || {};
  refreshToolsWpsCard();
}

function wpsStatusHtml(w) {
  w = w || {};
  var modeLabel = w.mode === 'weboffice'
    ? 'WPS WebOffice 回调模式（文件存 NAS 本地）'
    : (w.mode === 'kdocs' ? 'WPS 365 开放平台 OAuth（需商业高级版）' : '金山文档个人版（官方 Skill · 免费免配置）');
  if (w.ready) {
    if (w.mode === 'weboffice') {
      return '<div class="google-status-line">' +
        '<span class="tag ok">已就绪</span>' +
        '<span>' + esc(modeLabel) + '</span>' +
        '</div>' +
        '<div class="hint">AppID：' + esc(w.weboffice_app_id || '') +
        (w.weboffice_gateway_url ? ' · 回调网关：<code>' + esc(w.weboffice_gateway_url) + '</code>' : '') +
        ' · 默认保存：fnmail/mailbox/' + esc(w.default_save_subfolder || '编辑保存') + '</div>';
    }
    if (w.mode === 'personal') {
      return '<div class="google-status-line">' +
        '<span class="tag ok">已连接</span>' +
        '<span>' + esc(w.personal_user_name || w.user_name || 'WPS 个人账号已授权') + '（' + esc(modeLabel) + '）</span>' +
        '</div>' +
        '<div class="hint">组件：kdocs-cli v' + esc(w.personal_cli_version || '2.10.3') +
        ' · 云盘目录：' + esc(w.kdocs_folder_name || 'FeiniuMail 在线编辑') +
        ' · wps_sid：' + (w.personal_has_sid ? '已配置' : '未配置（Word/PDF 可免配置导出）') +
        ' · 默认保存：fnmail/mailbox/' + esc(w.default_save_subfolder || '编辑保存') +
        (w.proxy_url ? ' · 代理：' + esc(w.proxy_url) : '') + '</div>';
    }
    return '<div class="google-status-line">' +
      '<span class="tag ok">已连接</span>' +
      '<span>' + esc(w.user_name || '金山文档账号已授权') + '（' + esc(modeLabel) + '）</span>' +
      '</div>' +
      '<div class="hint">云盘目录：' + esc(w.kdocs_folder_name || 'FeiniuMail 在线编辑') +
      ' · 默认保存：fnmail/mailbox/' + esc(w.default_save_subfolder || '编辑保存') +
      (w.proxy_url ? ' · 代理：' + esc(w.proxy_url) : '') + '</div>';
  }
  if (w.configured) {
    if (w.mode === 'personal') {
      return '<div class="google-status-line">' +
        '<span class="tag">组件已安装 · 待登录</span>' +
        '<span class="hint" style="margin:0">当前模式：' + esc(modeLabel) + '。请点击「浏览器一键登录」或粘贴个人 Skill Token。</span>' +
        '</div>';
    }
    return '<div class="google-status-line">' +
      '<span class="tag">已填凭据 · 待授权</span>' +
      '<span class="hint" style="margin:0">当前模式：' + esc(modeLabel) + '。请完成 OAuth 授权以启用在线编辑。</span>' +
      '</div>';
  }
  return '<div class="google-status-line">' +
    '<span class="tag">未配置</span>' +
    '<span class="hint" style="margin:0">推荐使用「模式一：金山文档个人版（官方 Skill）」，普通个人 WPS 账号免费免配置；亦支持模式二（WPS 365 商业版）与模式三（WebOffice 回调）。</span>' +
    '</div>';
}

function refreshToolsWpsCard() {
  var box = $('[data-tool-el="wpsStatusBox"]');
  if (!box) return;
  var w = (state.boot && state.boot.wps) || {};
  box.innerHTML = wpsStatusHtml(w);
  var disBtn = $('[data-act="wps-disconnect"]');
  if (disBtn) disBtn.style.display = (w.authorized || w.personal_authorized || w.kdocs_authorized) ? '' : 'none';
}

function loadWpsJsSdk(sdkUrl) {
  if (typeof window !== 'undefined' && window.WebOfficeSDK && typeof window.WebOfficeSDK.init === 'function') {
    return Promise.resolve(window.WebOfficeSDK);
  }
  return new Promise(function (resolve, reject) {
    if (!sdkUrl || !document.head) {
      reject(new Error('未配置有效的 WebOffice JSSDK 地址'));
      return;
    }
    var script = document.createElement('script');
    script.src = sdkUrl;
    script.async = true;
    script.onload = function () {
      if (window.WebOfficeSDK && typeof window.WebOfficeSDK.init === 'function') {
        resolve(window.WebOfficeSDK);
      } else {
        reject(new Error('JSSDK 已加载，但未找到 WebOfficeSDK.init'));
      }
    };
    script.onerror = function () {
      if (script.remove) script.remove();
      reject(new Error('加载 WebOffice JSSDK 失败：' + sdkUrl));
    };
    document.head.appendChild(script);
  });
}

function openWpsSetupTab(arg) {
  var opts = (typeof arg === 'function') ? { onReady: arg } : (arg || {});
  var onReady = typeof opts.onReady === 'function' ? opts.onReady : (typeof opts.onAuthorized === 'function' ? opts.onAuthorized : null);
  var pendingName = opts.pendingName || '';

  function buildPendingHtml(name) {
    if (!name) return '';
    return '<div class="setup-pending-banner">📄 待打开附件：<b>' + esc(name) + '</b> —— 完成下方配置与登录后，将自动跳转并内嵌打开该文档。</div>';
  }

  var existing = findWorkTabByKey('view:wps-setup');
  if (existing) {
    existing._setupCtx = { onReady: onReady, pendingName: pendingName };
    var pBox = $('[data-wset="pendingBanner"]', existing.panel);
    if (pBox) pBox.innerHTML = buildPendingHtml(pendingName);
    activateWorkTab(existing.id);
    return { id: existing.id, panel: existing.panel, reused: true };
  }

  var msgHandler = null;
  var authBc = null;
  var oauthPollTimer = null;
  var personalPollTimer = null;
  var activeMode = 'personal';
  var lastOAuthState = '';
  var lastOAuthRedirect = '';

  function stopWatchers() {
    if (msgHandler && typeof window !== 'undefined' && window.removeEventListener) {
      window.removeEventListener('message', msgHandler);
      msgHandler = null;
    }
    if (authBc) {
      try { authBc.close(); } catch (e) { /* 忽略 */ }
      authBc = null;
    }
    if (oauthPollTimer) {
      clearInterval(oauthPollTimer);
      oauthPollTimer = null;
    }
    if (personalPollTimer) {
      clearInterval(personalPollTimer);
      personalPollTimer = null;
    }
  }

  var opened = openWorkTab({
    key: 'view:wps-setup',
    viewName: 'wps-setup',
    icon: '⚙️',
    title: '金山文档配置教程',
    cls: 'setup-guide-tab',
    html:
      '<div class="panel"><div class="setup-guide-wrap">' +
      '  <div class="panel-head">' +
      '    <h2>金山在线文档 / WPS 配置教程</h2>' +
      '    <span class="hint" style="margin:0">配置完成后打开附件将默认直接内嵌显示</span>' +
      '    <div class="spacer"></div>' +
      '    <button type="button" class="btn ghost small" data-tab-close-self="1">关闭教程页</button>' +
      '  </div>' +
      '  <div data-wset="pendingBanner">' + buildPendingHtml(pendingName) + '</div>' +
      '  <div class="card" style="margin-bottom:14px"><div data-wset="statusBox"><div class="hint">正在读取当前配置状态…</div></div></div>' +
      '  <div class="oauth-tabs" style="margin-top:4px;flex-wrap:wrap">' +
      '    <button type="button" class="is-active" data-wmode="personal">模式一：个人版官方 Skill（推荐 · 免费免配置）</button>' +
      '    <button type="button" data-wmode="kdocs">模式二：WPS 365 开放平台（需商业高级版）</button>' +
      '    <button type="button" data-wmode="weboffice">模式三：WebOffice 回调（文件存 NAS）</button>' +
      '  </div>' +
      '  <div data-wpanel="personal">' +
      '    <div class="setup-step-box">' +
      '      <h4>模式一使用教程（推荐 · 普通 WPS 个人账号免费免配置）</h4>' +
      '      <ol>' +
      '        <li>基于金山官方免费开源 <b>kdocs-cli</b>（<code>kdocs-app/kdocs-skill</code>），<b>无需 AppID / AppKey、无需回调地址、无需公网 IP、无需商业高级版许可</b>（注意仅支持普通 <b>WPS 个人账号</b>，不支持企业/组织账号）。</li>' +
      '        <li><b>方式 A（推荐）</b>：直接点击下方「浏览器一键登录」，首次点击将自动下载并校验官方组件，在新窗口确认登录后本页自动绑定并打开附件。</li>' +
      '        <li><b>方式 B（备选）</b>：打开 <a href="https://www.kdocs.cn/latest" target="_blank" rel="noopener">www.kdocs.cn/latest</a> → 登录个人 WPS 账号 → 点击右上角头像菜单 → <b>「金山文档Skill」</b> → 复制 Token 粘贴到下方并验证保存。</li>' +
      '      </ol>' +
      '    </div>' +
      '    <div class="card">' +
      '      <div class="field">' +
      '        <label>方式 A：浏览器一键登录（推荐，首次点击将自动下载并校验官方 kdocs-cli 组件）</label>' +
      '        <div class="field-row" style="gap:8px;flex-wrap:wrap">' +
      '          <button type="button" class="btn primary" data-wact="personal-login" style="flex:0 0 auto">浏览器一键登录</button>' +
      '          <button type="button" class="btn" data-wact="personal-install-cli" style="flex:0 0 auto">仅安装/更新官方组件</button>' +
      '        </div>' +
      '        <div data-wset="personalLoginBox" style="margin-top:6px"></div>' +
      '      </div>' +
      '      <div class="field" style="margin-top:12px">' +
      '        <label>方式 B：手动粘贴官方个人 Skill Token</label>' +
      '        <div class="field-row">' +
      '          <input data-wset="personalToken" type="password" placeholder="粘贴「金山文档Skill」Token（已加密保存，留空不修改）">' +
      '          <button type="button" class="btn primary" data-wact="personal-save-token" style="flex:0 0 auto">验证并保存 Token</button>' +
      '        </div>' +
      '      </div>' +
      '      <details class="oauth-guide" style="margin-top:12px">' +
      '        <summary>展开高级选项（云盘目录 / wps_sid 增强下载 / 自定义 kdocs-cli 路径）</summary>' +
      '        <div class="field" style="margin-top:8px">' +
      '          <label>个人云盘专用目录名</label>' +
      '          <input data-wset="personalFolder" type="text" placeholder="FeiniuMail 在线编辑">' +
      '        </div>' +
      '        <div class="field">' +
      '          <label>可选：浏览器 wps_sid Cookie（用于下载 Excel / PPT 等非文字文件；Word / PDF 已内置免 Cookie 导出）</label>' +
      '          <div class="field-row">' +
      '            <input data-wset="personalSid" type="password" placeholder="可选：粘贴 kdocs.cn Cookie 中的 wps_sid 值">' +
      '            <button type="button" class="btn small" data-wact="personal-save-sid" style="flex:0 0 auto">更新 wps_sid</button>' +
      '            <button type="button" class="btn small ghost" data-wact="personal-clear-sid" style="flex:0 0 auto">清除</button>' +
      '          </div>' +
      '        </div>' +
      '        <div class="field">' +
      '          <label>官方 kdocs-cli 组件状态：<span data-wset="personalCliStatus">检测中…</span></label>' +
      '          <input data-wset="personalCliPath" type="text" placeholder="留空自动管理（或填写本机已安装的 kdocs-cli 可执行文件绝对路径）">' +
      '        </div>' +
      '      </details>' +
      '    </div>' +
      '  </div>' +
      '  <div data-wpanel="kdocs" style="display:none">' +
      '    <div class="hint" style="margin:8px 0 10px;padding:8px 10px;border-radius:6px;background:#fff8eb;border:1px solid #f2d399;color:#8a5600">' +
      '      ⚠️ <b>重要提示</b>：WPS 开放平台（open.wps.cn）的 <code>/v7/drives</code> 接口需要付费 <b>WPS 365 商业高级版</b> 租户授权。普通个人账号即使开通并发布了 <code>kso.drive.readwrite</code> 也会报错 <code>ErrPrivileges: interface_company_doc</code>。<br>' +
      '      <button type="button" class="btn small" data-wact="switch-personal" style="margin-top:6px">切回「模式一：个人版官方 Skill」（免费可用）</button>' +
      '    </div>' +
      '    <div class="setup-step-box">' +
      '      <h4>WPS 365 开放平台配置步骤（open.wps.cn）</h4>' +
      '      <ol>' +
      '        <li>登录 <a href="https://open.wps.cn/" target="_blank" rel="noopener">WPS 开放平台 (open.wps.cn)</a> 创建应用，在应用「基础信息」中获取 <b>AppID</b>（如 <code>AK...</code>）与 <b>AppKey / AppSecret</b>。</li>' +
      '        <li>在左侧 <b>「开发配置 → 安全设置 → 用户授权回调配置」</b>（注意不是「事件与回调」）中添加下方回调地址：<code>' + esc(location.origin + '/api/wps/oauth/callback') + '</code>，并保持「IP 白名单」与「接口签名」关闭。</li>' +
      '        <li>在左侧 <b>「开发配置 → 权限管理」</b> 中开通<b>用户授权（user）</b>类型的 <code>kso.drive.readwrite</code> 与 <code>kso.file.readwrite</code>，确认所在租户已具备 WPS 365 商业高级版权限，并在 <b>「应用发布 → 版本管理」</b> 创建版本发布使权限生效。</li>' +
      '      </ol>' +
      '    </div>' +
      '    <div class="card">' +
      '      <div class="field-row">' +
      '        <div class="field"><label>APPID</label><input data-wset="kdocsAppId" type="text" placeholder="例如：AK2026xxxx"></div>' +
      '        <div class="field"><label>APPKEY</label><input data-wset="kdocsAppKey" type="password" placeholder="请输入 AppKey / AppSecret"></div>' +
      '      </div>' +
      '      <div class="field-row">' +
      '        <div class="field"><label>个人云盘专用目录名</label><input data-wset="kdocsFolder" type="text" placeholder="FeiniuMail 在线编辑"></div>' +
      '        <div class="field"><label>OAuth 权限范围（Scopes）</label><input data-wset="kdocsScopes" type="text" placeholder="kso.drive.readwrite,kso.file.readwrite"></div>' +
      '      </div>' +
      '      <div class="field">' +
      '        <label>OAuth 授权回调地址（redirect_uri，需与「安全设置 → 用户授权回调配置」一致）</label>' +
      '        <div class="field-row">' +
      '          <input data-wset="kdocsRedirectUri" type="text" placeholder="' + esc(location.origin + '/api/wps/oauth/callback') + '">' +
      '          <button type="button" class="btn small" data-wact="fill-kdocs-redirect" style="flex:0 0 auto">填入当前地址</button>' +
      '        </div>' +
      '      </div>' +
      '      <div class="field-row" style="margin-top:8px;flex-wrap:wrap;gap:8px">' +
      '        <button type="button" class="btn primary" data-wact="kdocs-auto" style="flex:0 0 auto">使用当前地址自动回调授权</button>' +
      '        <button type="button" class="btn" data-wact="kdocs-loopback" style="flex:0 0 auto">生成手动授权链接（127.0.0.1 粘贴绑定）</button>' +
      '      </div>' +
      '      <div data-wset="kdocsLinkBox" style="margin-top:8px"></div>' +
      '      <div class="field" style="margin-top:8px">' +
      '        <label>授权后若未自动跳转回本页，请粘贴完整回调链接（或授权码 code）</label>' +
      '        <div class="field-row">' +
      '          <input data-wset="kdocsCodeInput" type="text" placeholder="例如：http://127.0.0.1/?code=...&state=...">' +
      '          <button type="button" class="btn primary" data-wact="kdocs-exchange" style="flex:0 0 auto">确认绑定</button>' +
      '        </div>' +
      '      </div>' +
      '    </div>' +
      '  </div>' +
      '  <div data-wpanel="weboffice" style="display:none">' +
      '    <div class="setup-step-box">' +
      '      <h4>WPS WebOffice 回调接入步骤（solution.wps.cn / open.wps.cn）</h4>' +
      '      <ol>' +
      '        <li>登录 <a href="https://solution.wps.cn/" target="_blank" rel="noopener">WPS WebOffice 开放平台</a> 创建「在线预览编辑」应用，获取 <b>AppID</b> 与 <b>AppSecret</b>。</li>' +
      '        <li>在下方填写本 NAS 的<b>公网/内网穿透访问根地址</b>（如 <code>https://mail.example.com:7300</code>），将生成的回调网关地址填入 WPS 控制台。</li>' +
      '        <li>在控制台「回调配置」在线调试时，文件 ID 请填 <code>fnmailprobe1</code>（本应用已内置合法探针文档），调试通过后开启预览、编辑（推荐三阶段保存）、用户信息与扩展回调开关即可。</li>' +
      '      </ol>' +
      '    </div>' +
      '    <div class="card">' +
      '      <div class="field-row">' +
      '        <div class="field"><label>WebOffice AppID</label><input data-wset="woAppId" type="text" placeholder="WPS 控制台应用 AppID"></div>' +
      '        <div class="field"><label>WebOffice AppSecret</label><input data-wset="woAppSecret" type="password" placeholder="已加密保存，留空保持不变"></div>' +
      '      </div>' +
      '      <div class="field">' +
      '        <label>公网回调基础地址（WPS 云端服务器可访问的本应用地址）</label>' +
      '        <div class="field-row">' +
      '          <input data-wset="woCallbackBase" type="text" placeholder="例如：https://nas.example.com:7300">' +
      '          <button type="button" class="btn small" data-wact="fill-origin" style="flex:0 0 auto">填入当前地址</button>' +
      '        </div>' +
      '      </div>' +
      '      <div class="field-row">' +
      '        <div class="field"><label>WebOffice 文档服务域名（默认 https://o.wpsgo.com）</label><input data-wset="woDomain" type="text" placeholder="https://o.wpsgo.com"></div>' +
      '        <div class="field"><label>WebOffice JSSDK 脚本 URL（可选）</label><input data-wset="woJssdkUrl" type="text" placeholder="留空则直接内嵌官方编辑页 URL"></div>' +
      '      </div>' +
      '      <div class="wps-probe-box">' +
      '        <div><strong>WPS 控制台回调配置参数</strong>（保存配置后即时生效，使用 WPS-2 签名校验）</div>' +
      '        <div class="wps-probe-row"><span>回调网关地址：</span><code data-wset="gatewayPreview">请先填写公网回调基础地址</code><button type="button" class="btn small" data-wact="copy-gateway">复制</button></div>' +
      '        <div class="wps-probe-row"><span>在线调试文件 ID：</span><code data-wset="probeIdCode">fnmailprobe1</code><button type="button" class="btn small" data-wact="copy-probe">复制</button></div>' +
      '      </div>' +
      '    </div>' +
      '  </div>' +
      '  <div class="card" style="margin-top:14px">' +
      '    <div class="field-row">' +
      '      <div class="field"><label>默认保存到 NAS 的子目录（位于 fnmail/mailbox/ 下）</label><input data-wset="saveSubfolder" type="text" placeholder="编辑保存"></div>' +
      '      <div class="field"><label>HTTP 代理地址（可选，仅云盘/下载组件外网请求使用）</label><input data-wset="proxyUrl" type="text" placeholder="例如：http://192.168.1.2:7890"></div>' +
      '    </div>' +
      '    <div class="setup-guide-foot">' +
      '      <button type="button" class="btn danger" data-wact="disconnect" style="display:none">断开当前授权</button>' +
      '      <div class="spacer"></div>' +
      '      <button type="button" class="btn ghost" data-tab-close-self="1">返回</button>' +
      '      <button type="button" class="btn primary" data-wact="save-config">保存并启用当前模式</button>' +
      '    </div>' +
      '  </div>' +
      '</div></div>',
    onClose: stopWatchers,
    onMount: function (wrapper, tabId) {
      var tabEntry = getWorkTab(tabId);
      if (tabEntry) tabEntry._setupCtx = { onReady: onReady, pendingName: pendingName };

      function wEl(name) { return $('[data-wset="' + name + '"]', wrapper); }

      function updateGatewayPreview() {
        var base = ((wEl('woCallbackBase') && wEl('woCallbackBase').value) || '').trim().replace(/\/+$/, '');
        base = base.replace(/\/api\/wps\/weboffice(\/v3\/3rd)?$/i, '').replace(/\/v3\/3rd$/i, '');
        var gw = base ? (base + '/api/wps/weboffice') : '';
        var node = wEl('gatewayPreview');
        if (node) node.textContent = gw || '请先填写公网回调基础地址';
        return gw;
      }

      function updateDisconnectButton(w) {
        var disBtn = $('[data-wact="disconnect"]', wrapper);
        if (!disBtn) return;
        var show = false;
        if (activeMode === 'personal') show = !!(w && w.personal_authorized);
        else if (activeMode === 'kdocs') show = !!(w && w.kdocs_authorized);
        disBtn.style.display = show ? '' : 'none';
      }

      function switchMode(mode) {
        activeMode = (mode === 'weboffice' || mode === 'kdocs') ? mode : 'personal';
        $$('[data-wmode]', wrapper).forEach(function (b) {
          b.classList.toggle('is-active', b.dataset.wmode === activeMode);
        });
        $$('[data-wpanel]', wrapper).forEach(function (p) {
          p.style.display = p.dataset.wpanel === activeMode ? '' : 'none';
        });
        updateDisconnectButton((state.boot && state.boot.wps) || {});
      }

      function applyStatus(w, keepMode) {
        updateWpsStatusState(w);
        var box = wEl('statusBox');
        if (box) box.innerHTML = wpsStatusHtml(w);
        if (!keepMode && w.mode) switchMode(w.mode);
        if (wEl('personalFolder') && !wEl('personalFolder').value) wEl('personalFolder').value = w.kdocs_folder_name || 'FeiniuMail 在线编辑';
        if (wEl('personalSid')) wEl('personalSid').placeholder = w.personal_has_sid ? '已加密保存，留空保持不变' : '可选：粘贴 kdocs.cn Cookie 中的 wps_sid 值';
        if (wEl('personalCliStatus')) {
          wEl('personalCliStatus').textContent = w.personal_cli_installed
            ? ('已安装（' + (w.personal_cli_resolved || 'kdocs-cli') + '，目标版本 v' + (w.personal_cli_version || '2.10.3') + '）')
            : ('未安装（点击上方按钮自动下载官方 v' + (w.personal_cli_version || '2.10.3') + '）');
        }
        if (wEl('personalCliPath') && !wEl('personalCliPath').value && w.personal_cli_path) {
          wEl('personalCliPath').value = w.personal_cli_path;
        }
        if (wEl('kdocsAppId') && !wEl('kdocsAppId').value && w.kdocs_app_id) wEl('kdocsAppId').value = w.kdocs_app_id;
        if (wEl('kdocsAppKey')) wEl('kdocsAppKey').placeholder = w.has_kdocs_app_key ? '已加密保存，留空保持不变' : '请输入 AppKey / AppSecret';
        if (wEl('kdocsFolder') && !wEl('kdocsFolder').value) wEl('kdocsFolder').value = w.kdocs_folder_name || 'FeiniuMail 在线编辑';
        if (wEl('kdocsScopes')) {
          var curScopes = wEl('kdocsScopes').value || '';
          var nextScopes = w.kdocs_scopes || 'kso.drive.readwrite,kso.file.readwrite';
          if (!curScopes || (w.kdocs_api_version !== 'v1' && curScopes.indexOf('access_personal_files') >= 0)) {
            wEl('kdocsScopes').value = nextScopes;
          }
        }
        if (wEl('kdocsRedirectUri') && !wEl('kdocsRedirectUri').value) {
          wEl('kdocsRedirectUri').value = w.kdocs_redirect_uri || (location.origin + '/api/wps/oauth/callback');
        }
        if (wEl('woAppId') && !wEl('woAppId').value && w.weboffice_app_id) wEl('woAppId').value = w.weboffice_app_id;
        if (wEl('woAppSecret')) wEl('woAppSecret').placeholder = w.has_weboffice_app_secret ? '已加密保存，留空保持不变' : '请输入 AppSecret';
        if (wEl('woCallbackBase') && !wEl('woCallbackBase').value && w.weboffice_callback_base) wEl('woCallbackBase').value = w.weboffice_callback_base;
        if (wEl('woDomain') && !wEl('woDomain').value) wEl('woDomain').value = w.weboffice_domain || 'https://o.wpsgo.com';
        if (wEl('woJssdkUrl') && !wEl('woJssdkUrl').value && w.weboffice_jssdk_url) wEl('woJssdkUrl').value = w.weboffice_jssdk_url;
        if (wEl('saveSubfolder') && !wEl('saveSubfolder').value) wEl('saveSubfolder').value = w.default_save_subfolder || '编辑保存';
        if (wEl('proxyUrl') && !wEl('proxyUrl').value && w.proxy_url) wEl('proxyUrl').value = w.proxy_url;
        if (wEl('probeIdCode')) wEl('probeIdCode').textContent = w.probe_file_id || 'fnmailprobe1';
        updateGatewayPreview();
        updateDisconnectButton(w);
      }

      function saveCurrentConfig() {
        var folderVal = activeMode === 'personal'
          ? ((wEl('personalFolder') && wEl('personalFolder').value.trim()) || (wEl('kdocsFolder') && wEl('kdocsFolder').value.trim()) || 'FeiniuMail 在线编辑')
          : ((wEl('kdocsFolder') && wEl('kdocsFolder').value.trim()) || (wEl('personalFolder') && wEl('personalFolder').value.trim()) || 'FeiniuMail 在线编辑');
        var body = {
          mode: activeMode,
          personal_cli_path: (wEl('personalCliPath') && wEl('personalCliPath').value.trim()) || '',
          kdocs_app_id: (wEl('kdocsAppId') && wEl('kdocsAppId').value.trim()) || '',
          kdocs_folder_name: folderVal,
          kdocs_scopes: (wEl('kdocsScopes') && wEl('kdocsScopes').value.trim()) || '',
          kdocs_redirect_uri: (wEl('kdocsRedirectUri') && wEl('kdocsRedirectUri').value.trim()) || '',
          weboffice_app_id: (wEl('woAppId') && wEl('woAppId').value.trim()) || '',
          weboffice_callback_base: (wEl('woCallbackBase') && wEl('woCallbackBase').value.trim()) || '',
          weboffice_domain: (wEl('woDomain') && wEl('woDomain').value.trim()) || 'https://o.wpsgo.com',
          weboffice_jssdk_url: (wEl('woJssdkUrl') && wEl('woJssdkUrl').value.trim()) || '',
          default_save_subfolder: (wEl('saveSubfolder') && wEl('saveSubfolder').value.trim()) || '编辑保存',
          proxy_url: (wEl('proxyUrl') && wEl('proxyUrl').value.trim()) || ''
        };
        var kKey = wEl('kdocsAppKey') ? wEl('kdocsAppKey').value.trim() : '';
        var woSec = wEl('woAppSecret') ? wEl('woAppSecret').value.trim() : '';
        var pSid = wEl('personalSid') ? wEl('personalSid').value.trim() : '';
        if (kKey) body.kdocs_app_key = kKey;
        if (woSec) body.weboffice_app_secret = woSec;
        if (pSid) body.personal_wps_sid = pSid;
        return api('/api/wps/config', { method: 'POST', body: body }).then(function (data) {
          if (wEl('kdocsAppKey')) wEl('kdocsAppKey').value = '';
          if (wEl('woAppSecret')) wEl('woAppSecret').value = '';
          if (wEl('personalSid')) wEl('personalSid').value = '';
          applyStatus(data.wps || {}, true);
          return data.wps || {};
        });
      }

      function finishReady(w, msg) {
        stopWatchers();
        applyStatus(w);
        toast(msg || '金山在线文档已就绪', 'ok');
        var cur = getWorkTab(tabId);
        var cb = (cur && cur._setupCtx && typeof cur._setupCtx.onReady === 'function')
          ? cur._setupCtx.onReady
          : null;
        if (cur && cur._setupCtx) cur._setupCtx.onReady = null;
        if (cb) {
          closeWorkTab(tabId);
          cb(w);
        }
      }

      function handleAuthNotify(data) {
        if (!data || data.type !== 'fnmail-wps-auth') return;
        if (data.ok) {
          api('/api/wps/status').then(function (res) {
            finishReady(res.wps || {}, '金山文档授权成功' + ((res.wps && res.wps.user_name) ? '：' + res.wps.user_name : ''));
          }).catch(function () {});
        } else {
          if (oauthPollTimer) { clearInterval(oauthPollTimer); oauthPollTimer = null; }
          toast(data.message || '金山文档授权失败', 'err');
        }
      }

      function startOAuthStatusPoll() {
        if (oauthPollTimer) { clearInterval(oauthPollTimer); oauthPollTimer = null; }
        var startedAt = Date.now();
        oauthPollTimer = setInterval(function () {
          if (Date.now() - startedAt > 180000) {
            clearInterval(oauthPollTimer);
            oauthPollTimer = null;
            return;
          }
          api('/api/wps/status').then(function (res) {
            if (res && res.wps && res.wps.kdocs_authorized) {
              finishReady(res.wps, '金山文档授权成功' + (res.wps.user_name ? '：' + res.wps.user_name : ''));
            }
          }).catch(function () {});
        }, 2500);
      }

      function startPersonalLoginPoll() {
        if (personalPollTimer) { clearInterval(personalPollTimer); personalPollTimer = null; }
        var startedAt = Date.now();
        personalPollTimer = setInterval(function () {
          if (Date.now() - startedAt > 310000) {
            clearInterval(personalPollTimer);
            personalPollTimer = null;
            return;
          }
          api('/api/wps/personal/login/poll', { method: 'POST', body: {} }).then(function (res) {
            if (res.status === 'authorized') {
              clearInterval(personalPollTimer);
              personalPollTimer = null;
              finishReady(res.wps || {}, '金山文档个人版登录成功' + ((res.wps && res.wps.personal_user_name) ? '：' + res.wps.personal_user_name : ''));
            } else if (res.status === 'error') {
              clearInterval(personalPollTimer);
              personalPollTimer = null;
              var box = wEl('personalLoginBox');
              if (box) box.innerHTML = '<div class="hint" style="color:#c0392b;margin:0">' + esc(res.error || '登录未完成') + '</div>';
              toast(res.error || '金山文档个人版登录未完成', 'err');
            } else if (res.auth_url) {
              var pBox = wEl('personalLoginBox');
              if (pBox && pBox.innerHTML.indexOf(res.auth_url) < 0) {
                pBox.innerHTML = '<div class="hint" style="margin:0">已生成登录链接：<a href="' + esc(res.auth_url) + '" target="_blank" rel="noopener">↗ 点击在新窗口打开金山文档个人账号登录页</a>（完成后本页自动绑定）</div>';
              }
            }
          }).catch(function () {});
        }, 2500);
      }

      var cbInput = wEl('woCallbackBase');
      if (cbInput) cbInput.addEventListener('input', updateGatewayPreview);

      api('/api/wps/status').then(function (data) { applyStatus(data.wps || {}); }).catch(function (err) {
        toast(err.message, 'err');
      });

      if (typeof window !== 'undefined' && window.addEventListener) {
        msgHandler = function (event) {
          if (event.origin !== location.origin) return;
          handleAuthNotify(event.data);
        };
        window.addEventListener('message', msgHandler);
      }
      if (typeof BroadcastChannel === 'function') {
        try {
          authBc = new BroadcastChannel('fnmail-wps-auth');
          authBc.onmessage = function (ev) { handleAuthNotify(ev && ev.data); };
        } catch (e) { authBc = null; }
      }

      wrapper.addEventListener('click', function (event) {
        var mBtn = event.target.closest('[data-wmode]');
        if (mBtn) { switchMode(mBtn.dataset.wmode); return; }

        var actBtn = event.target.closest('[data-wact]');
        if (!actBtn) return;
        var act = actBtn.dataset.wact;

        if (act === 'switch-personal') {
          switchMode('personal');
          return;
        }
        if (act === 'personal-install-cli') {
          var origTxt = actBtn.textContent;
          actBtn.disabled = true;
          actBtn.textContent = '正在下载并校验…';
          saveCurrentConfig().then(function () {
            return api('/api/wps/personal/cli/install', { method: 'POST', body: { force: false } });
          }).then(function (res) {
            actBtn.disabled = false;
            actBtn.textContent = origTxt;
            applyStatus(res.wps || {}, true);
            toast('官方 kdocs-cli 组件已就绪', 'ok');
          }).catch(function (err) {
            actBtn.disabled = false;
            actBtn.textContent = origTxt;
            toast(err.message, 'err');
          });
          return;
        }
        if (act === 'personal-login') {
          var loginOrig = actBtn.textContent;
          actBtn.disabled = true;
          actBtn.textContent = '正在准备登录…';
          var lBox = wEl('personalLoginBox');
          if (lBox) lBox.innerHTML = '<div class="hint" style="margin:0">正在准备官方组件并发起个人账号登录…</div>';
          saveCurrentConfig().then(function () {
            return api('/api/wps/personal/login/start', { method: 'POST', body: {} });
          }).then(function (res) {
            actBtn.disabled = false;
            actBtn.textContent = loginOrig;
            if (res.status === 'authorized') {
              finishReady(res.wps || {}, '金山文档个人版登录成功');
              return;
            }
            if (lBox) {
              lBox.innerHTML = '<div class="hint" style="margin:0">' +
                (res.auth_url
                  ? '已生成登录链接：<a href="' + esc(res.auth_url) + '" target="_blank" rel="noopener">↗ 点击在新窗口打开金山文档个人账号授权页</a>。'
                  : '正在等待官方授权链接生成…') +
                '请使用普通 <b>WPS 个人账号</b>确认授权，完成后本页会自动绑定。</div>';
            }
            startPersonalLoginPoll();
            if (res.auth_url) {
              try { window.open(res.auth_url, '_blank', 'noopener'); } catch (e) { /* 忽略弹窗拦截 */ }
            }
          }).catch(function (err) {
            actBtn.disabled = false;
            actBtn.textContent = loginOrig;
            if (lBox) lBox.innerHTML = '<div class="hint" style="color:#c0392b;margin:0">' + esc(err.message) + '</div>';
            toast(err.message, 'err');
          });
          return;
        }
        if (act === 'personal-save-token') {
          var tokVal = (wEl('personalToken') && wEl('personalToken').value.trim()) || '';
          if (!tokVal) { toast('请先粘贴「金山文档Skill」Token', 'err'); return; }
          var sidVal = (wEl('personalSid') && wEl('personalSid').value.trim()) || '';
          var folderVal = (wEl('personalFolder') && wEl('personalFolder').value.trim()) || '';
          var tokOrig = actBtn.textContent;
          actBtn.disabled = true;
          actBtn.textContent = '正在验证…';
          saveCurrentConfig().then(function () {
            return api('/api/wps/personal/token', {
              method: 'POST',
              body: { token: tokVal, wps_sid: sidVal, kdocs_folder_name: folderVal }
            });
          }).then(function (data) {
            actBtn.disabled = false;
            actBtn.textContent = tokOrig;
            if (wEl('personalToken')) wEl('personalToken').value = '';
            if (wEl('personalSid')) wEl('personalSid').value = '';
            finishReady(data.wps || {}, '金山文档个人版 Token 验证并绑定成功');
          }).catch(function (err) {
            actBtn.disabled = false;
            actBtn.textContent = tokOrig;
            toast(err.message, 'err');
          });
          return;
        }
        if (act === 'personal-save-sid') {
          var updSid = (wEl('personalSid') && wEl('personalSid').value.trim()) || '';
          if (!updSid) { toast('请先输入 wps_sid 值', 'err'); return; }
          api('/api/wps/personal/token', { method: 'POST', body: { wps_sid: updSid } }).then(function (data) {
            if (wEl('personalSid')) wEl('personalSid').value = '';
            applyStatus(data.wps || {}, true);
            toast('已加密保存 wps_sid', 'ok');
          }).catch(function (err) { toast(err.message, 'err'); });
          return;
        }
        if (act === 'personal-clear-sid') {
          api('/api/wps/personal/token', { method: 'POST', body: { clear_wps_sid: true } }).then(function (data) {
            applyStatus(data.wps || {}, true);
            toast('已清除 wps_sid', 'ok');
          }).catch(function (err) { toast(err.message, 'err'); });
          return;
        }
        if (act === 'fill-kdocs-redirect') {
          if (wEl('kdocsRedirectUri')) wEl('kdocsRedirectUri').value = location.origin + '/api/wps/oauth/callback';
          return;
        }
        if (act === 'fill-origin') {
          if (wEl('woCallbackBase')) wEl('woCallbackBase').value = location.origin;
          updateGatewayPreview();
          return;
        }
        if (act === 'copy-gateway') {
          var gw = updateGatewayPreview();
          if (!gw) { toast('请先填写公网回调基础地址', 'err'); return; }
          copyText(gw).then(function () { toast('已复制回调网关地址', 'ok'); }).catch(function () { toast('复制失败，请手动复制', 'err'); });
          return;
        }
        if (act === 'copy-probe') {
          var pid = (wEl('probeIdCode') && wEl('probeIdCode').textContent) || 'fnmailprobe1';
          copyText(pid).then(function () { toast('已复制调试文件 ID：' + pid, 'ok'); }).catch(function () { toast('复制失败，请手动复制', 'err'); });
          return;
        }
        if (act === 'save-config') {
          saveCurrentConfig().then(function (w) {
            var mName = w.mode === 'weboffice' ? 'WebOffice 回调模式' : (w.mode === 'personal' ? '个人版官方 Skill' : 'WPS 365 OAuth 模式');
            if (w.ready) {
              finishReady(w, '金山在线文档配置已保存并就绪（' + mName + '）');
            } else {
              toast('已保存并切换至「' + mName + '」，请继续完成登录/授权', 'ok');
            }
          }).catch(function (err) { toast(err.message, 'err'); });
          return;
        }
        if (act === 'disconnect') {
          var targetMode = activeMode === 'personal' ? 'personal' : (activeMode === 'kdocs' ? 'kdocs' : '');
          var tip = targetMode === 'personal'
            ? '确定要断开当前金山文档个人版（官方 Skill）授权吗？本地邮件与已保存文件不受影响。'
            : '确定要断开当前 WPS 365 开放平台授权吗？本地邮件与已保存文件不受影响。';
          confirmBox('断开金山文档授权', tip, function () {
            api('/api/wps/disconnect', { method: 'POST', body: { mode: targetMode } }).then(function (data) {
              applyStatus(data.wps || {}, true);
              toast('已断开金山文档授权', 'ok');
            }).catch(function (err) { toast(err.message, 'err'); });
          });
          return;
        }
        if (act === 'kdocs-auto' || act === 'kdocs-loopback') {
          var redirectUri = act === 'kdocs-auto'
            ? (((wEl('kdocsRedirectUri') && wEl('kdocsRedirectUri').value.trim()) || (location.origin + '/api/wps/oauth/callback')))
            : 'http://127.0.0.1';
          saveCurrentConfig().then(function () {
            return api('/api/wps/oauth/web/start', { method: 'POST', body: { redirect_uri: redirectUri } });
          }).then(function (res) {
            lastOAuthState = res.state || '';
            lastOAuthRedirect = res.redirect_uri || redirectUri;
            var box = wEl('kdocsLinkBox');
            if (box) {
              box.innerHTML = '<div class="hint" style="margin:0">' +
                '已生成授权链接：<a href="' + esc(res.auth_url) + '" target="_blank" rel="noopener">↗ 点击在新窗口打开 WPS 授权页</a>' +
                (act === 'kdocs-loopback'
                  ? '。授权后浏览器会跳转到 <code>http://127.0.0.1/?code=...&state=...</code>，请直接复制<b>完整地址栏链接</b>粘贴到下方输入框并点「确认绑定」。'
                  : '。授权完成后窗口会自动通知本页并关闭（本页也会自动轮询授权状态）。') +
                '</div>';
            }
            if (act === 'kdocs-auto') startOAuthStatusPoll();
            try { window.open(res.auth_url, '_blank', 'noopener'); } catch (e) { /* 忽略弹窗拦截 */ }
          }).catch(function (err) { toast(err.message, 'err'); });
          return;
        }
        if (act === 'kdocs-exchange') {
          var rawInput = (wEl('kdocsCodeInput') && wEl('kdocsCodeInput').value.trim()) || '';
          if (!rawInput) { toast('请先粘贴授权回调链接或授权码', 'err'); return; }
          api('/api/wps/oauth/web/exchange', {
            method: 'POST',
            body: {
              code_or_url: rawInput,
              redirect_uri: lastOAuthRedirect || '',
              state: lastOAuthState || '',
              verify_state: true
            }
          }).then(function (data) {
            finishReady(data.wps || {}, '金山文档账号绑定成功');
          }).catch(function (err) { toast(err.message, 'err'); });
        }
      });
    }
  });
  return opened;
}

var openWpsSetupModal = openWpsSetupTab;

function openWpsSaveNasModal(sessionData, exportExt, exportFilename, onSaved) {
  var defaultSub = (sessionData && sessionData.default_save_subfolder) ||
    ((state.boot && state.boot.wps && state.boot.wps.default_save_subfolder) || '编辑保存');
  var sessionId = sessionData.session.id;
  var sourceLabel = sessionData.mode === 'weboffice'
    ? 'WPS WebOffice 本地最新保存版本'
    : (sessionData.mode === 'personal' ? '金山文档个人云盘最新版本（官方 Skill）' : '金山文档云盘最新版本');
  openModal(
    modalHeader('保存到 NAS 共享目录') +
    '<div class="modal-body">' +
    '  <div class="hint" style="margin-bottom:10px">将导出「' + esc(sourceLabel) + '」并写入飞牛共享目录：<code>应用文件 / fnmail / mailbox /</code></div>' +
    '  <div class="field"><label>目标子目录（相对 mailbox/，可填如「编辑保存」或「合同/2026」）</label>' +
    '    <input data-wnas="subfolder" type="text" value="' + esc(defaultSub) + '"></div>' +
    '  <div class="field"><label>保存文件名（格式：.' + esc(exportExt) + '）</label>' +
    '    <input data-wnas="filename" type="text" value="' + esc(exportFilename) + '"></div>' +
    '  <div class="field">' +
    '    <label style="display:flex;align-items:center;gap:6px;cursor:pointer">' +
    '      <input data-wnas="overwrite" type="checkbox"> 同名文件直接覆盖（不勾选则自动编号保留）' +
    '    </label>' +
    '  </div>' +
    '</div>' +
    '<div class="modal-foot">' +
    '  <div class="spacer"></div>' +
    '  <button class="btn ghost" data-act="close-modal">取消</button>' +
    '  <button class="btn primary" data-wnas-act="save">立即保存到 NAS</button>' +
    '</div>',
    {
      onMount: function (wrapper) {
        var btn = $('[data-wnas-act="save"]', wrapper);
        if (!btn) return;
        btn.addEventListener('click', function () {
          var subfolder = $('[data-wnas="subfolder"]', wrapper).value.trim();
          var filename = $('[data-wnas="filename"]', wrapper).value.trim();
          var overwrite = !!$('[data-wnas="overwrite"]', wrapper).checked;
          btn.disabled = true;
          btn.textContent = '正在导出并保存…';
          api('/api/wps/sessions/' + sessionId + '/save-nas', {
            method: 'POST',
            body: { format: exportExt, subfolder: subfolder, filename: filename, overwrite: overwrite }
          }).then(function (res) {
            closeModal();
            toast('已保存到 NAS：' + res.rel_path, 'ok');
            if (typeof onSaved === 'function') onSaved(res);
          }).catch(function (err) {
            btn.disabled = false;
            btn.textContent = '立即保存到 NAS';
            toast(err.message, 'err');
          });
        });
      }
    }
  );
}

function openWpsOfficeTab(opts) {
  opts = opts || {};
  var messageId = opts.messageId;
  var partIndex = opts.partIndex;
  var label = opts.name || '附件';
  if (!messageId || partIndex === undefined || partIndex === null) {
    toast('缺少原邮件附件信息，无法打开金山在线文档', 'err');
    return null;
  }

  var knownWps = state.boot && state.boot.wps;
  if (knownWps && !knownWps.ready) {
    openWpsSetupTab({
      pendingName: label,
      onReady: function () { openWpsOfficeTab(opts); }
    });
    return null;
  }

  var tabKey = 'wps-office:' + messageId + ':' + partIndex;
  var sdkInstance = null;
  var embedCleanup = null;

  function cleanupStage() {
    if (embedCleanup) {
      try { embedCleanup(); } catch (e) { /* 忽略 */ }
      embedCleanup = null;
    }
    if (sdkInstance && typeof sdkInstance.destroy === 'function') {
      try { sdkInstance.destroy(); } catch (e) { /* 忽略 */ }
    }
    sdkInstance = null;
  }

  var opened = openWorkTab({
    key: tabKey,
    icon: '📄',
    title: '金山文档：' + label,
    cls: 'google-office-tab wps-office-tab',
    html:
      '<div class="google-bar">' +
      '  <div class="google-bar-title">' +
      '    <span class="file-badge sm ' + fileBadgeFor(label).cls + '">' + esc(fileBadgeFor(label).text) + '</span>' +
      '    <strong data-wo-el="docTitle">' + esc(label) + '</strong>' +
      '  </div>' +
      '  <span class="google-meta" data-wo-el="metaText">正在准备金山在线文档…</span>' +
      '  <div class="spacer"></div>' +
      '</div>' +
      '<div class="google-stage"><div class="preview-status">正在准备金山在线文档会话，请稍候…</div></div>',
    onClose: cleanupStage,
    onMount: function (panel, tabId) {
      var sessionData = null;
      var lastSaved = null;

      function woEl(name) { return $('[data-wo-el="' + name + '"]', panel); }

      function currentExport() {
        var fmtSel = woEl('exportFmt');
        var nameInput = woEl('exportName');
        var defExt = (sessionData && sessionData.default_export_ext) || '';
        var curName = (sessionData && sessionData.session && (sessionData.session.cur_filename || sessionData.session.orig_filename)) || label;
        var fmt = (fmtSel && fmtSel.value) || defExt;
        var fname = (nameInput && nameInput.value.trim()) || curName;
        return { format: fmt, filename: fname };
      }

      function renderStage() {
        var stage = $('.google-stage', panel);
        if (!stage || !sessionData) return;
        cleanupStage();
        var s = sessionData.session;
        var isWoSdk = sessionData.mode === 'weboffice' && !!sessionData.weboffice_jssdk_url;
        if (isWoSdk) {
          if (stage.classList && typeof stage.classList.add === 'function') {
            stage.classList.add('is-frame');
          }
          stage.innerHTML = '<div class="wps-jssdk-mount" data-wo-el="sdkMount"><div class="preview-status">正在加载 WPS WebOffice SDK…</div></div>';
          var mountNode = woEl('sdkMount');
          loadWpsJsSdk(sessionData.weboffice_jssdk_url).then(function (sdk) {
            if (!mountNode) return;
            mountNode.innerHTML = '';
            sdkInstance = sdk.init({
              officeType: sessionData.session.office_type || 'w',
              appId: sessionData.weboffice_app_id,
              fileId: sessionData.session.wps_file_id,
              token: sessionData.weboffice_token || '',
              mount: mountNode
            });
          }).catch(function (err) {
            renderOfficeErrorPage(stage, {
              suiteName: '金山在线文档',
              reason: 'WebOffice JSSDK 加载失败：' + (err && err.message ? err.message : err),
              externalUrl: s.edit_url || '',
              actAttr: 'data-wo-act'
            });
          });
          return;
        }
        embedCleanup = mountOfficeIframe(stage, {
          suiteName: '金山在线文档',
          embedUrl: s.edit_url || '',
          externalUrl: s.edit_url || '',
          actAttr: 'data-wo-act'
        });
      }

      function renderWorkspace(data) {
        sessionData = data;
        var s = data.session;
        var displayName = s.cur_filename || s.orig_filename;
        var badge = fileBadgeFor(displayName);
        setWorkTabTitle(tabId, '金山文档：' + displayName);
        var tab = getWorkTab(tabId);
        if (tab) tab.tooltip = '金山在线文档：' + displayName;
        var formats = data.export_formats || [];
        var defExt = data.default_export_ext || (formats[0] && formats[0].ext) || '';
        var defName = data.default_export_filename || displayName;
        var metaPieces = [data.mode === 'weboffice'
          ? ('WebOffice · v' + (s.version || 1))
          : (data.mode === 'personal' ? '金山个人版 Skill' : 'WPS 365 云文档')];
        metaPieces.push(data.reused ? '已复用会话' : '已创建');
        if (s.updated_at) metaPieces.push(fmtFull(s.updated_at));

        var bar = $('.google-bar', panel);
        bar.innerHTML =
          '<div class="google-bar-title">' +
          '  <span class="file-badge sm ' + badge.cls + '">' + esc(badge.text) + '</span>' +
          '  <strong data-wo-el="docTitle" title="' + esc(displayName) + '">' + esc(displayName) + '</strong>' +
          '</div>' +
          '<span class="google-meta" data-wo-el="metaText">' + esc(metaPieces.join(' · ')) + '</span>' +
          '<div class="spacer"></div>' +
          '<div class="google-export-inline">' +
          '  <select data-wo-el="exportFmt" title="导出格式">' +
          formats.map(function (f) {
            return '<option value="' + esc(f.ext) + '"' + (f.ext === defExt ? ' selected' : '') + '>' + esc(f.label) + '</option>';
          }).join('') +
          '  </select>' +
          '  <input data-wo-el="exportName" type="text" value="' + esc(defName) + '" title="导出文件名">' +
          '</div>' +
          '<button type="button" class="btn small netease-outline" data-wo-act="download">⬇ 保存到本地</button>' +
          '<button type="button" class="btn small" data-wo-act="save-nas">💾 存到 NAS</button>' +
          '<button type="button" class="btn small" data-wo-el="openNasBtn" data-wo-act="open-nas-file" style="' + (lastSaved ? '' : 'display:none') + '">📂 用 NAS 打开</button>' +
          '<div class="dd-wrap is-right">' +
          '  <button type="button" class="btn small" data-dd-toggle="1">✉ 用附件回复 / 发信 <span class="dd-caret">▾</span></button>' +
          '  <div class="dd-menu">' +
          '    <button type="button" class="dd-item" data-wo-act="reply">↩ 直接回复原邮件</button>' +
          '    <button type="button" class="dd-item" data-wo-act="reply-all">↩ 回复全部</button>' +
          '    <button type="button" class="dd-item" data-wo-act="new-mail">✉ 发起新邮件</button>' +
          '  </div>' +
          '</div>' +
          '<button type="button" class="btn small ghost" data-wo-act="embed-error">内嵌打不开？</button>' +
          '<div class="dd-wrap is-right">' +
          '  <button type="button" class="btn small" data-dd-toggle="1" title="更多操作">⋯ 更多 <span class="dd-caret">▾</span></button>' +
          '  <div class="dd-menu">' +
          '    <a class="dd-item" href="' + esc(s.edit_url || '') + '" target="_blank" rel="noopener">↗ 在独立窗口打开</a>' +
          '    <button type="button" class="dd-item" data-wo-act="sync">🔄 刷新版本状态</button>' +
          '    <button type="button" class="dd-item" data-wo-act="reupload">⤴ 重新载入原附件</button>' +
          '    <button type="button" class="dd-item" data-wo-act="open-setup">⚙️ 金山文档配置教程</button>' +
          '    <div class="dd-sep"></div>' +
          '    <button type="button" class="dd-item danger" data-wo-act="delete-cloud">🗑 清理在线副本</button>' +
          '  </div>' +
          '</div>';

        var fmtSel = woEl('exportFmt');
        var nameInput = woEl('exportName');
        if (fmtSel && nameInput) {
          fmtSel.addEventListener('change', function () {
            nameInput.value = replaceFileExt(nameInput.value || displayName, fmtSel.value);
          });
        }
        renderStage();
      }

      function redirectToSetup(cb) {
        if (!state.boot) state.boot = {};
        if (state.boot.wps) state.boot.wps.ready = false;
        cleanupStage();
        if (!sessionData) {
          closeWorkTab(tabId);
        }
        openWpsSetupTab({
          pendingName: label,
          onReady: cb || function () { openWpsOfficeTab(opts); }
        });
      }

      function loadSession(forceNew) {
        cleanupStage();
        var stage = $('.google-stage', panel);
        if (stage) {
          stage.classList.remove('is-frame');
          stage.innerHTML = '<div class="preview-status">' + (forceNew ? '正在重新载入原附件到金山在线文档…' : '正在连接金山在线文档服务…') + '</div>';
        }
        return api('/api/messages/' + messageId + '/parts/' + partIndex + '/wps-open', {
          method: 'POST',
          body: { force_new: !!forceNew }
        }).then(function (data) {
          renderWorkspace(data);
        }).catch(function (err) {
          if (err && err.status === 401) {
            redirectToSetup(sessionData ? function () { loadSession(forceNew); } : null);
            toast(err.message || '请先完成金山在线文档配置或登录', 'err');
            return;
          }
          if (stage) {
            renderOfficeErrorPage(stage, {
              suiteName: '金山在线文档',
              reason: err.message || '打开金山在线文档失败',
              externalUrl: (sessionData && sessionData.session && sessionData.session.edit_url) || '',
              actAttr: 'data-wo-act'
            });
          }
          toast(err.message, 'err');
        });
      }

      function stageAndCompose(mode, triggerBtn) {
        if (!sessionData) return;
        var exp = currentExport();
        var origText = triggerBtn ? triggerBtn.textContent : '';
        if (triggerBtn) { triggerBtn.disabled = true; triggerBtn.textContent = '正在导出附件…'; }
        var origMsgPromise = (mode === 'reply' || mode === 'reply-all')
          ? ensureOrigMessageForReply(opts)
          : Promise.resolve(null);
        Promise.all([
          origMsgPromise,
          api('/api/wps/sessions/' + sessionData.session.id + '/stage-mail', {
            method: 'POST',
            body: { format: exp.format, filename: exp.filename }
          })
        ]).then(function (results) {
          var origMsg = results[0];
          var staged = results[1];
          if (triggerBtn) { triggerBtn.disabled = false; triggerBtn.textContent = origText; }
          if (mode === 'new-mail' || !origMsg) {
            openCompose({
              mode: 'new',
              accountId: opts.accountId || (sessionData.session && sessionData.session.account_id) || undefined,
              subject: stripFileExt(staged.filename),
              attachments: [staged]
            });
            toast('已将最新编辑版挂载至新邮件草稿', 'ok');
            return;
          }
          var subject = origMsg.subject || '';
          var targets = mode === 'reply-all'
            ? buildReplyAllTargets(origMsg)
            : { to: replyTargetText(origMsg), cc: '' };
          openCompose({
            mode: mode,
            accountId: origMsg.account_id,
            to: targets.to,
            cc: targets.cc,
            subject: /^re:/i.test(subject) ? subject : 'Re: ' + subject,
            html: quoteHtml(origMsg, false),
            inReplyTo: origMsg.message_id || '',
            references: (origMsg.references ? origMsg.references + ' ' : '') + (origMsg.message_id || ''),
            attachments: [staged]
          });
          toast('已将最新编辑版挂载至回复邮件', 'ok');
        }).catch(function (err) {
          if (triggerBtn) { triggerBtn.disabled = false; triggerBtn.textContent = origText; }
          toast(err.message, 'err');
        });
      }

      panel.addEventListener('click', function (event) {
        var actBtn = event.target.closest('[data-wo-act]');
        if (!actBtn) return;
        var act = actBtn.dataset.woAct;
        if (act === 'open-setup') {
          openWpsSetupTab({
            pendingName: label,
            onReady: function () { loadSession(false); }
          });
          return;
        }
        if (act === 'retry') {
          if (sessionData) renderStage();
          else loadSession(false);
          return;
        }
        if (!sessionData) return;

        if (act === 'embed-error') {
          cleanupStage();
          var stg = $('.google-stage', panel);
          var s = sessionData.session;
          renderOfficeErrorPage(stg, {
            suiteName: '金山在线文档',
            reason: '浏览器拦截了跨站第三方登录 Cookie，或目标页面拒绝在 iframe 中内嵌显示',
            externalUrl: s.edit_url || '',
            actAttr: 'data-wo-act'
          });
          return;
        }
        if (act === 'sync') {
          api('/api/wps/sessions/' + sessionData.session.id + '?sync=1').then(function (data) {
            renderWorkspace(data);
            toast('已刷新文档最新状态', 'ok');
          }).catch(function (err) { toast(err.message, 'err'); });
          return;
        }
        if (act === 'reupload') {
          confirmBox('重新载入原附件', '将使用原邮件中的初始附件重新创建一个新的金山文档编辑副本。确定继续吗？', function () {
            loadSession(true);
          });
          return;
        }
        if (act === 'download') {
          var exp = currentExport();
          var dlUrl = '/api/wps/sessions/' + sessionData.session.id +
            '/download?format=' + encodeURIComponent(exp.format) +
            '&filename=' + encodeURIComponent(exp.filename) +
            '&_wt=' + encodeURIComponent(sessionData.download_ticket || '');
          triggerDownload(dlUrl);
          toast('正在下载「' + exp.filename + '」', 'ok');
          return;
        }
        if (act === 'reply' || act === 'reply-all' || act === 'new-mail') {
          stageAndCompose(act, actBtn);
          return;
        }
        if (act === 'save-nas') {
          var sExp = currentExport();
          openWpsSaveNasModal(sessionData, sExp.format, sExp.filename, function (res) {
            lastSaved = res;
            var openNasBtn = woEl('openNasBtn');
            if (openNasBtn) openNasBtn.style.display = '';
          });
          return;
        }
        if (act === 'open-nas-file' && lastSaved && lastSaved.path) {
          loadFnOsSdk().then(function (sdk) {
            if (sdkHasHost(sdk)) return Promise.resolve(sdk.openFile(lastSaved.path));
            var bridge = openerHostOpenFile();
            if (bridge) return Promise.resolve(bridge(lastSaved.path));
            throw new Error('当前环境为独立浏览器，无法直接调起 NAS 默认应用；请在飞牛「文件管理 → 应用文件 → fnmail → mailbox」查看');
          }).then(function () {
            toast('已调起 NAS 默认应用打开', 'ok');
          }).catch(function (err) {
            toast(err.message, 'err');
          });
          return;
        }
        if (act === 'delete-cloud') {
          var delTip = sessionData.mode === 'weboffice'
            ? '确定要删除本地缓存的 WebOffice 编辑版本吗？（原邮件附件与已保存到 NAS 的文件不受影响）'
            : (sessionData.mode === 'personal'
              ? '确定要移除本地会话记录吗？（金山个人云盘官方 Skill 不提供远程删除接口，云盘副本仍保留在你的金山文档中，原邮件附件不受影响）'
              : '确定要将 WPS 365 云文档中的这份副本移入回收站吗？（原邮件附件与已保存到 NAS 的文件不受影响）');
          confirmBox('清理在线副本', delTip, function () {
            api('/api/wps/sessions/' + sessionData.session.id, { method: 'DELETE' }).then(function (res) {
              toast((res && res.remote_kept && res.message) ? res.message : '已清理金山文档在线副本', 'ok');
              closeWorkTab(tabId);
            }).catch(function (err) { toast(err.message, 'err'); });
          });
        }
      });

      if (!knownWps) {
        api('/api/wps/status').then(function (res) {
          updateWpsStatusState(res.wps || {});
          if (!res.wps || !res.wps.ready) {
            redirectToSetup(function () { openWpsOfficeTab(opts); });
            return;
          }
          loadSession(false);
        }).catch(function (err) {
          var stage = $('.google-stage', panel);
          if (stage) {
            renderOfficeErrorPage(stage, {
              suiteName: '金山在线文档',
              reason: err.message || '读取金山文档配置状态失败',
              externalUrl: '',
              actAttr: 'data-wo-act'
            });
          }
          toast(err.message, 'err');
        });
      } else {
        loadSession(false);
      }
    }
  });
  return opened;
}

if (typeof window !== 'undefined') {
  window.FnmailWpsOffice = {
    open: openWpsOfficeTab,
    openSetup: openWpsSetupTab
  };
}

/* ===================================================================== 工具 */

function openToolsTab() {
  var appPort = (state.boot && state.boot.app && state.boot.app.port) || '';
  var googleState = (state.boot && state.boot.google) || {};
  var wpsState = (state.boot && state.boot.wps) || {};
  return openWorkTab({
    key: 'view:tools',
    viewName: 'tools',
    icon: '🛠️',
    title: '系统工具',
    html: '<div class="panel"><div class="panel-head"><h2>系统工具</h2></div>' +
      '<div class="grid-2">' +
      '  <div class="card">' +
      '    <div class="card-title">端口冲突检测</div>' +
      '    <div class="hint">在修改应用端口前先检测是否被占用，可避免部署后服务无法启动。</div>' +
      '    <div class="field-row" style="margin-top:10px">' +
      '      <input data-tool-el="portInput" type="number" value="' + esc(appPort) + '" placeholder="端口号">' +
      '      <button class="btn" data-act="port-check" style="flex:0 0 auto">检测</button>' +
      '      <button class="btn ghost" data-act="port-scan" style="flex:0 0 auto">常用端口扫描</button>' +
      '    </div>' +
      '    <div data-tool-el="portResult" class="hint" style="margin-top:8px">当前服务端口：' + esc(appPort) + '</div>' +
      '  </div>' +
      '  <div class="card">' +
      '    <div class="card-title">金山在线文档 (WPS)</div>' +
      '    <div data-tool-el="wpsStatusBox">' + wpsStatusHtml(wpsState) + '</div>' +
      '    <div class="field-row" style="margin-top:10px;flex-wrap:wrap;gap:8px">' +
      '      <button class="btn primary" data-act="wps-setup" style="flex:0 0 auto">配置教程 / 授权金山文档</button>' +
      '      <button class="btn" data-act="wps-refresh" style="flex:0 0 auto">刷新状态</button>' +
      '      <button class="btn danger" data-act="wps-disconnect" style="flex:0 0 auto;' + (wpsState.authorized ? '' : 'display:none') + '">断开云盘授权</button>' +
      '    </div>' +
      '  </div>' +
      '  <div class="card">' +
      '    <div class="card-title">Google 在线 Office 套件</div>' +
      '    <div data-tool-el="googleStatusBox">' + googleStatusHtml(googleState) + '</div>' +
      '    <div class="field-row" style="margin-top:10px;flex-wrap:wrap;gap:8px">' +
      '      <button class="btn primary" data-act="google-setup" style="flex:0 0 auto">配置教程 / 授权 Google 账号</button>' +
      '      <button class="btn" data-act="google-refresh" style="flex:0 0 auto">刷新状态</button>' +
      '      <button class="btn danger" data-act="google-disconnect" style="flex:0 0 auto;' + (googleState.authorized ? '' : 'display:none') + '">断开授权</button>' +
      '    </div>' +
      '  </div>' +
      '  <div class="card">' +
      '    <div class="card-title">修改访问口令</div>' +
      '    <div class="field"><label>原口令</label><input data-tool-el="pwOld" type="password"></div>' +
      '    <div class="field"><label>新口令（至少 6 位）</label><input data-tool-el="pwNew" type="password"></div>' +
      '    <div class="field"><label>确认新口令</label><input data-tool-el="pwConfirm" type="password"></div>' +
      '    <button class="btn primary" data-act="change-password">修改口令</button>' +
      '    <div class="hint" style="margin-top:6px">修改后所有已登录的会话会立即失效，需要重新登录。</div>' +
      '  </div>' +
      '  <div class="card">' +
      '    <div class="card-title">运行环境</div>' +
      '    <div data-tool-el="envBox" class="hint">正在读取…</div>' +
      '  </div>' +
      '  <div class="card">' +
      '    <div class="card-title">访问方式</div>' +
      '    <div class="hint">本服务同时提供两种访问方式，二者数据完全一致：</div>' +
      '    <div class="field" style="margin-top:8px"><label>飞牛桌面窗口</label><div>在飞牛 OS 桌面双击「肥牛邮箱」图标</div></div>' +
      '    <div class="field"><label>浏览器直连</label><div>http://&lt;NAS 的 IP&gt;:' + esc(appPort) + '</div></div>' +
      '    <div class="hint">端口可在「应用中心 → 已安装 → 肥牛邮箱 → 设置」中修改，保存后服务会自动重启。</div>' +
      '  </div>' +
      '</div></div>',
    onMount: function (panel) {
      panel.addEventListener('click', function (event) { onToolsClick(event, panel); });
      api('/api/wps/status').then(function (res) { updateWpsStatusState(res.wps || {}); }).catch(function () { });
      api('/api/google/status').then(function (res) { updateGoogleStatusState(res.google || {}); }).catch(function () { });
      api('/api/env').then(function (data) {
        var box = $('[data-tool-el="envBox"]', panel);
        if (!box) return;
        box.innerHTML = '<table class="simple">' + [
          ['版本', data.app.name + ' ' + data.app.version],
          ['Python', data.python],
          ['服务端口', data.app.port],
          ['数据目录', data.data_dir],
          ['邮件归档目录', data.mailbox_dir],
          ['索引数据库', data.db_path],
          ['前端目录', data.www_dir],
          ['启动时间', fmtFull(data.started)]
        ].map(function (row) {
          return '<tr><th style="width:110px;position:static">' + esc(row[0]) + '</th><td>' + esc(row[1]) + '</td></tr>';
        }).join('') + '</table>';
      }).catch(function () { });
    }
  });
}

function onToolsClick(event, panel) {
  function toolEl(name) { return $('[data-tool-el="' + name + '"]', panel); }
  var target = event.target;
  if (target.closest('[data-act="wps-setup"]')) {
    openWpsSetupModal();
    return;
  }
  if (target.closest('[data-act="wps-refresh"]')) {
    api('/api/wps/status').then(function (res) {
      updateWpsStatusState(res.wps || {});
      toast('已刷新金山文档状态', 'ok');
    }).catch(function (err) { toast(err.message, 'err'); });
    return;
  }
  if (target.closest('[data-act="wps-disconnect"]')) {
    confirmBox('断开金山文档授权', '确定要断开当前金山文档个人云盘授权吗？本地邮件、WebOffice 回调配置与已保存到 NAS 的文件不受影响。', function () {
      api('/api/wps/disconnect', { method: 'POST', body: {} }).then(function (res) {
        updateWpsStatusState(res.wps || {});
        toast('已断开金山文档授权', 'ok');
      }).catch(function (err) { toast(err.message, 'err'); });
    });
    return;
  }
  if (target.closest('[data-act="google-setup"]')) {
    openGoogleSetupModal();
    return;
  }
  if (target.closest('[data-act="google-refresh"]')) {
    api('/api/google/status').then(function (res) {
      updateGoogleStatusState(res.google || {});
      toast('已刷新 Google 授权状态', 'ok');
    }).catch(function (err) { toast(err.message, 'err'); });
    return;
  }
  if (target.closest('[data-act="google-disconnect"]')) {
    confirmBox('断开 Google 授权', '确定要断开当前 Google 账号授权吗？本地邮件与已保存到 NAS 的文件不会受影响。', function () {
      api('/api/google/disconnect', { method: 'POST', body: {} }).then(function (res) {
        updateGoogleStatusState(res.google || {});
        toast('已断开 Google 授权', 'ok');
      }).catch(function (err) { toast(err.message, 'err'); });
    });
    return;
  }
  if (target.closest('[data-act="port-check"]')) {
    runPortCheck(Number(toolEl('portInput').value), toolEl('portResult'));
    return;
  }
  if (target.closest('[data-act="port-scan"]')) {
    var ports = [7300, 7301, 7302, 8080, 8081, 8888, 9090, 3000, 5000, 8000];
    Promise.all(ports.map(function (p) { return api('/api/port-check', { params: { port: p } }); }))
      .then(function (results) {
        var resBox = toolEl('portResult');
        if (!resBox) return;
        resBox.innerHTML = results.map(function (r) {
          return '<div><span class="tag ' + (r.free ? 'ok' : (r.is_current ? '' : 'danger')) + '">' +
            (r.free ? '可用' : (r.is_current ? '本应用占用' : '已占用')) + '</span> ' + esc(r.message) + '</div>';
        }).join('');
      }).catch(function (err) { toast(err.message, 'err'); });
    return;
  }
  if (target.closest('[data-act="change-password"]')) {
    var oldEl = toolEl('pwOld'), newEl = toolEl('pwNew'), confirmEl = toolEl('pwConfirm');
    var oldPw = oldEl.value, newPw = newEl.value, confirmPw = confirmEl.value;
    if (newPw.length < 6) { toast('新口令至少 6 位', 'err'); return; }
    if (newPw !== confirmPw) { toast('两次输入的新口令不一致', 'err'); return; }
    api('/api/password', { method: 'POST', body: { old_password: oldPw, new_password: newPw } }).then(function (data) {
      state.token = data.token;
      localStorage.setItem(TOKEN_KEY, data.token);
      toast('口令已修改', 'ok');
      oldEl.value = newEl.value = confirmEl.value = '';
    }).catch(function (err) { toast(err.message, 'err'); });
  }
}

function runPortCheck(port, resultEl) {
  if (!port) { toast('请输入端口号', 'err'); return; }
  api('/api/port-check', { params: { port: port } }).then(function (data) {
    if (!resultEl) return;
    resultEl.innerHTML = '<span class="tag ' + (data.free ? 'ok' : (data.is_current ? '' : 'danger')) + '">' +
      (data.free ? '可用' : (data.is_current ? '本应用占用' : '已被占用')) + '</span> ' + esc(data.message);
  }).catch(function (err) { toast(err.message, 'err'); });
}

/* ===================================================================== 通用弹窗 */

function confirmBox(title, message, onOk) {
  openModal(modalHeader(title) + '<div class="modal-body">' + esc(message) + '</div>' +
    '<div class="modal-foot"><button class="btn danger" data-confirm="ok">确定</button>' +
    '<div class="spacer"></div><button class="btn ghost" data-act="close-modal">取消</button></div>', {
    onMount: function (wrapper) {
      wrapper.addEventListener('click', function (event) {
        if (event.target.closest('[data-confirm="ok"]')) { closeModal(); onOk(); }
      });
    }
  });
}

function promptNewFolder() {
  if (state.target.accountId === null) { toast('请先选择一个账号', 'err'); return; }
  openModal(modalHeader('新建文件夹') + '<div class="modal-body">' +
    '<div class="field"><label>文件夹名称</label><input id="nfName" type="text" placeholder="例如：项目邮件"></div>' +
    '</div><div class="modal-foot"><button class="btn primary" data-nf="ok">创建</button>' +
    '<div class="spacer"></div><button class="btn ghost" data-act="close-modal">取消</button></div>', {
    onMount: function (wrapper) {
      var input = $('#nfName', wrapper);
      if (input) input.focus();
      wrapper.addEventListener('click', function (event) {
        if (!event.target.closest('[data-nf="ok"]')) return;
        var name = $('#nfName', wrapper).value.trim();
        if (!name) { toast('请输入文件夹名称', 'err'); return; }
        api('/api/folders', { method: 'POST', body: { account_id: state.target.accountId, name: name } })
          .then(function () { closeModal(); toast('已创建', 'ok'); reload().catch(function () { }); })
          .catch(function (err) { toast(err.message, 'err'); });
      });
    }
  });
}

function promptRenameFolder() {
  var cur = currentFolderRow();
  if (!cur || cur.kind !== 'custom') return;
  openModal(modalHeader('重命名文件夹') + '<div class="modal-body">' +
    '<div class="field"><label>文件夹新名称</label><input id="rfName" type="text" value="' + esc(cur.name || '') + '"></div>' +
    '</div><div class="modal-foot"><button class="btn primary" data-rf="ok">保存</button>' +
    '<div class="spacer"></div><button class="btn ghost" data-act="close-modal">取消</button></div>', {
    onMount: function (wrapper) {
      var input = $('#rfName', wrapper);
      if (input) { input.focus(); input.select(); }
      wrapper.addEventListener('click', function (event) {
        if (!event.target.closest('[data-rf="ok"]')) return;
        var name = $('#rfName', wrapper).value.trim();
        if (!name) { toast('请输入文件夹名称', 'err'); return; }
        api('/api/folders/' + cur.id, { method: 'PUT', body: { name: name } })
          .then(function () {
            closeModal();
            toast('文件夹已重命名', 'ok');
            reload().then(function () { if ($('#listBody')) renderMail(); });
          })
          .catch(function (err) { toast(err.message, 'err'); });
      });
    }
  });
}

function promptDeleteFolder() {
  var cur = currentFolderRow();
  if (!cur || cur.kind !== 'custom') return;
  var count = Number(cur.total || (state.list && state.list.total) || 0);
  var msg = count > 0
    ? '文件夹「' + cur.name + '」内包含 ' + count + ' 封邮件，删除文件夹将同时彻底删除其中的本地邮件归档且不可恢复。确定继续吗？'
    : '确定要删除自定义文件夹「' + cur.name + '」吗？';
  confirmBox('删除文件夹', msg, function () {
    api('/api/folders/' + cur.id, { method: 'DELETE' }).then(function () {
      toast('文件夹已删除', 'ok');
      closeReaderTabsByFolder(cur.id);
      state.selection = {};
      state.target = { accountId: cur.account_id, folderId: null, kind: 'inbox' };
      reload().then(function () { if ($('#listBody')) renderMail(); });
    }).catch(function (err) { toast(err.message, 'err'); });
  });
}

function promptEmptyFolder() {
  var cur = currentFolderRow();
  if (!cur) return;
  var count = Number(cur.total || (state.list && state.list.total) || 0);
  if (!count) { toast('当前文件夹已经是空的', ''); return; }
  confirmBox('清空' + cur.name, '确定要彻底清空「' + cur.name + '」中的全部 ' + count + ' 封邮件吗？本地 .eml 归档将永久移除且不可恢复。', function () {
    api('/api/folders/' + cur.id + '/empty', { method: 'POST', body: {} }).then(function (data) {
      toast('已清空 ' + (data.deleted || 0) + ' 封邮件', 'ok');
      closeReaderTabsByFolder(cur.id);
      state.selection = {};
      state.page = 1;
      reload().then(function () { if ($('#listBody')) loadMessages(); });
    }).catch(function (err) { toast(err.message, 'err'); });
  });
}

/* ===================================================================== 全局绑定 */

function bindEvents() {
  var splashForm = $('#splashForm');
  if (splashForm) splashForm.addEventListener('submit', submitSplash);
  var sidebar = $('#sidebar');
  if (sidebar) sidebar.addEventListener('click', onSidebarClick);
  var btnSidebar = $('#btnSidebar');
  if (btnSidebar) btnSidebar.addEventListener('click', toggleSidebar);
  var sideBackdrop = $('#sideBackdrop');
  if (sideBackdrop) sideBackdrop.addEventListener('click', closeSidebar);

  // 全局下拉菜单点击控制
  if (document && typeof document.addEventListener === 'function') {
    document.addEventListener('click', function (event) {
      var toggle = event.target.closest && event.target.closest('[data-dd-toggle]');
      if (toggle) {
        var wrap = toggle.closest('.dd-wrap');
        if (!wrap) return;
        event.stopPropagation();
        var willOpen = !wrap.classList.contains('is-open');
        closeAllDropdowns();
        if (willOpen) wrap.classList.add('is-open');
        return;
      }
      if (event.target.closest && event.target.closest('.dd-item')) {
        closeAllDropdowns();
        return;
      }
      if (!event.target.closest || !event.target.closest('.dd-menu')) {
        closeAllDropdowns();
      }
    });
  }

  var switchMenu = $('#accountSwitchMenu');
  if (switchMenu) {
    switchMenu.addEventListener('click', function (event) {
      var item = event.target.closest('[data-switch-account],[data-switch-kind],[data-switch-act]');
      if (!item) return;
      if (item.dataset.switchAct === 'accounts') { openAccountsTab(); return; }
      if (item.dataset.switchAct === 'add-account') { openAccountModal(null); return; }
      if (item.dataset.switchKind) {
        state.target = { accountId: null, folderId: null, kind: item.dataset.switchKind };
        state.filter = 'all'; state.page = 1; state.selection = {};
        switchToMailFolder();
        return;
      }
      if (item.dataset.switchAccount) {
        state.target = { accountId: Number(item.dataset.switchAccount), folderId: null, kind: 'inbox' };
        state.filter = 'all'; state.page = 1; state.selection = {};
        switchToMailFolder();
      }
    });
  }

  var gsForm = $('#globalSearchForm');
  var gsInput = $('#globalSearchInput');
  var gsClear = $('#globalSearchClear');
  if (gsForm && gsInput) {
    gsForm.addEventListener('submit', function (event) {
      event.preventDefault();
      state.query = gsInput.value.trim();
      state.page = 1;
      if (gsClear) gsClear.classList.toggle('hidden', !state.query);
      openMailTab({ reloadList: true });
    });
    gsInput.addEventListener('input', function () {
      if (gsClear) gsClear.classList.toggle('hidden', !gsInput.value);
    });
  }
  if (gsClear && gsInput) {
    gsClear.addEventListener('click', function () {
      gsInput.value = '';
      state.query = '';
      state.page = 1;
      gsClear.classList.add('hidden');
      if ($('#listBody')) loadMessages();
    });
  }

  var emptyWs = $('#emptyWorkspace');
  if (emptyWs) {
    emptyWs.addEventListener('click', function (event) {
      var btn = event.target.closest('[data-empty-act]');
      if (!btn) return;
      var act = btn.dataset.emptyAct;
      if (act === 'compose') openCompose({});
      else if (act === 'mail') openMailTab({ reloadList: true });
      else if (act === 'home') openHomeTab();
    });
  }

  var tabBar = $('#tabBar');
  if (tabBar) {
    tabBar.addEventListener('click', function (event) {
      var closeBtn = event.target.closest('[data-tab-close]');
      if (closeBtn) {
        event.stopPropagation();
        requestCloseWorkTab(closeBtn.dataset.tabClose);
        return;
      }
      var actBtn = event.target.closest('[data-tab-act]');
      if (actBtn) {
        if (actBtn.dataset.tabAct === 'close-others') closeAllClosableTabs(activeTabId);
        return;
      }
      var tabEl = event.target.closest('[data-tab-id]');
      if (tabEl) activateWorkTab(tabEl.dataset.tabId);
    });
    tabBar.addEventListener('auxclick', function (event) {
      if (event.button !== 1) return;
      var tabEl = event.target.closest('[data-tab-id]');
      if (!tabEl) return;
      event.preventDefault();
      requestCloseWorkTab(tabEl.dataset.tabId);
    });
  }

  $$('.view-btn').forEach(function (btn) {
    btn.addEventListener('click', function () { setView(btn.dataset.view); });
  });
  var btnNotifyTop = $('#btnNotifyTop');
  if (btnNotifyTop) btnNotifyTop.addEventListener('click', toggleNotify);
  var btnOpenExt = $('#btnOpenExternal');
  if (btnOpenExt) btnOpenExt.addEventListener('click', openExternal);
  var btnLogout = $('#btnLogout');
  if (btnLogout) btnLogout.addEventListener('click', doLogout);

  var modalRoot = $('#modalRoot');
  if (modalRoot) {
    modalRoot.addEventListener('click', function (event) {
      if (event.target.closest('[data-act="close-modal"]')) requestCloseModal();
    });
  }
  if (document && typeof document.addEventListener === 'function') {
    document.addEventListener('keydown', function (event) {
      if (event.isComposing || event.keyCode === 229) return;
      if (event.key === 'Escape') {
        closeAllDropdowns();
        var mr = $('#modalRoot');
        if (mr && !mr.classList.contains('hidden')) requestCloseModal();
      }
    });
  }
}

/* ===================================================================== 启动 */

function boot() {
  bindEvents();
  api('/api/session').then(function (session) {
    $('#splashVersion').textContent = session.app.name + ' ' + session.app.version;
    if (session.authenticated) {
      enterApp().catch(function (err) {
        showSplash('login', err.message);
      });
      return;
    }
    if (session.setup_required) showSplash('setup', '');
    else showSplash('login', '');
  }).catch(function (err) {
    showSplash('login', '无法连接到 FeiniuMail 服务：' + err.message);
  });
}

document.addEventListener('DOMContentLoaded', boot);
