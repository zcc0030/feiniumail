/* 肥牛邮箱（FeiniuMail）· 附件在线预览
 *
 * 渲染统一交给 Flyfish File Viewer（@file-viewer/* 3.3.3，打包产物在
 * /file-viewer/flyfish-viewer.iife.js）：它按扩展名分派到 PDF / 图片 / 文本 /
 * Word / Excel / PowerPoint 各自的渲染器，全部在浏览器本地完成，不经过 NAS 上的
 * Office / PDF 应用，也不做服务端转换。
 * 本文件只负责判断格式能否预览、开预览弹层、把舞台交给 viewer，并在关闭时
 * 释放它占用的 Worker 与 Blob。
 */
(function () {
  'use strict';

  /* 能被 viewer 接管的扩展名，与 file-viewer 的渲染器定义保持一致。
     未命中的格式不提供「在线预览」，仍可「下载」或「用 NAS 默认应用打开」。 */
  var GROUPS = {
    image: ['png', 'jpg', 'jpeg', 'gif', 'bmp', 'webp', 'avif', 'svg', 'ico'],
    media: ['mp3', 'wav', 'ogg', 'flac', 'm4a', 'aac', 'mp4', 'webm', 'ogv', 'mov'],
    pdf: ['pdf'],
    text: ['txt', 'log', 'md', 'markdown', 'json', 'xml', 'yml', 'yaml', 'ini',
      'js', 'mjs', 'cjs', 'css', 'html', 'htm', 'py', 'java', 'c', 'cc', 'cpp', 'h', 'hpp',
      'cs', 'go', 'rs', 'php', 'rb', 'swift', 'kt', 'sql', 'sh', 'bash', 'vue', 'ts',
      'tsx', 'jsx', 'diff', 'patch', 'tex', 'toml'],
    doc: ['doc', 'dot', 'rtf', 'odt'],
    docx: ['docx', 'docm', 'dotx', 'dotm'],
    sheet: ['xls', 'xlsx', 'xlsm', 'xlsb', 'xltx', 'xlt', 'xltm', 'ods', 'fods', 'csv', 'tsv'],
    ppt: ['ppt', 'pot'],
    pptx: ['pptx', 'pptm', 'potx', 'potm', 'ppsx', 'ppsm']
  };

  var KIND_BY_EXT = (function () {
    var map = {};
    Object.keys(GROUPS).forEach(function (kind) {
      GROUPS[kind].forEach(function (ext) { map[ext] = kind; });
    });
    return map;
  })();

  function kindOf(name) {
    var text = String(name || '');
    var dot = text.lastIndexOf('.');
    return dot < 0 ? '' : (KIND_BY_EXT[text.slice(dot + 1).toLowerCase()] || '');
  }

  function canPreview(name) { return !!kindOf(name); }

  var GOOGLE_EXT_SET = (function () {
    var map = {};
    [
      'docx', 'doc', 'docm', 'dot', 'dotx', 'dotm', 'odt', 'rtf', 'txt', 'md', 'markdown', 'html', 'htm', 'pdf',
      'xlsx', 'xls', 'xlsm', 'xltx', 'xlt', 'xltm', 'ods', 'fods', 'csv', 'tsv',
      'pptx', 'ppt', 'pptm', 'potx', 'pot', 'potm', 'ppsx', 'pps', 'ppsm', 'odp'
    ].forEach(function (ext) { map[ext] = true; });
    return map;
  })();

  function canGoogleOffice(name) {
    var text = String(name || '');
    var dot = text.lastIndexOf('.');
    return dot < 0 ? false : !!GOOGLE_EXT_SET[text.slice(dot + 1).toLowerCase()];
  }

  var WPS_EXT_SET = (function () {
    var map = {};
    [
      'docx', 'doc', 'docm', 'dot', 'dotx', 'dotm', 'wps', 'wpt', 'odt', 'rtf', 'txt', 'md', 'markdown', 'html', 'htm', 'xml',
      'xlsx', 'xls', 'xlsm', 'xltx', 'xlt', 'xltm', 'et', 'ett', 'ods', 'fods', 'csv', 'tsv',
      'pptx', 'ppt', 'pptm', 'potx', 'pot', 'potm', 'ppsx', 'pps', 'ppsm', 'dps', 'dpt', 'odp',
      'pdf', 'ofd', 'otl', 'dbt'
    ].forEach(function (ext) { map[ext] = true; });
    return map;
  })();

  function canWpsOffice(name) {
    var text = String(name || '');
    var dot = text.lastIndexOf('.');
    return dot < 0 ? false : !!WPS_EXT_SET[text.slice(dot + 1).toLowerCase()];
  }

  function escHtml(val) {
    return String(val === null || val === undefined ? '' : val)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  var TOOLBAR = {
    download: false,
    exportHtml: false,
    theme: false,
    print: true,
    zoom: true,
    search: true
  };

  var viewerLoaderPromise = null;

  function ensureViewerLoaded() {
    if (window.FnmailFileViewer && typeof window.FnmailFileViewer.mountViewer === 'function') {
      return Promise.resolve(window.FnmailFileViewer);
    }
    if (viewerLoaderPromise) return viewerLoaderPromise;
    viewerLoaderPromise = new Promise(function (resolve, reject) {
      var ver = window.__FNMAIL_VERSION__ || '';
      var script = document.createElement('script');
      script.src = '/file-viewer/flyfish-viewer.iife.js' + (ver ? '?v=' + encodeURIComponent(ver) : '');
      script.async = true;
      script.onload = function () {
        if (window.FnmailFileViewer && typeof window.FnmailFileViewer.mountViewer === 'function') {
          resolve(window.FnmailFileViewer);
        } else {
          viewerLoaderPromise = null;
          reject(new Error('预览组件初始化失败'));
        }
      };
      script.onerror = function () {
        viewerLoaderPromise = null;
        script.remove();
        reject(new Error('预览组件下载失败，请检查网络连接后重试'));
      };
      document.head.appendChild(script);
    });
    return viewerLoaderPromise;
  }

  var KIND_ICONS = {
    image: '🖼️',
    media: '🎬',
    pdf: '📕',
    text: '📄',
    doc: '📘',
    docx: '📘',
    sheet: '📊',
    ppt: '📙',
    pptx: '📙'
  };

  function badgeForKind(kind, name) {
    if (kind === 'sheet') return { cls: 'is-sheet', text: 'X' };
    if (kind === 'doc' || kind === 'docx') return { cls: 'is-doc', text: 'W' };
    if (kind === 'ppt' || kind === 'pptx') return { cls: 'is-ppt', text: 'P' };
    if (kind === 'pdf') return { cls: 'is-pdf', text: 'PDF' };
    if (kind === 'image') return { cls: 'is-image', text: 'IMG' };
    if (kind === 'media') return { cls: 'is-media', text: 'AV' };
    if (kind === 'text') return { cls: 'is-text', text: 'TXT' };
    var text = String(name || '');
    var dot = text.lastIndexOf('.');
    var ext = dot < 0 ? '' : text.slice(dot + 1).toLowerCase();
    if (ext === 'wps' || ext === 'wpt' || ext === 'otl') return { cls: 'is-doc', text: 'W' };
    if (ext === 'et' || ext === 'ett' || ext === 'dbt') return { cls: 'is-sheet', text: 'X' };
    if (ext === 'dps' || ext === 'dpt') return { cls: 'is-ppt', text: 'P' };
    if (ext === 'ofd') return { cls: 'is-pdf', text: 'OFD' };
    if (ext === 'zip' || ext === 'rar' || ext === '7z' || ext === 'tar' || ext === 'gz') {
      return { cls: 'is-text', text: 'ZIP' };
    }
    return { cls: 'is-file', text: ext ? ext.slice(0, 4).toUpperCase() : 'FILE' };
  }

  function badgeForName(name) {
    return badgeForKind(kindOf(name), name);
  }

  function openPreview(info) {
    var name = info.name || '附件';
    var kind = kindOf(name);
    if (!kind) {
      if (typeof toast === 'function') toast('这种格式暂时没法在线预览，请下载或用 NAS 默认应用打开');
      return;
    }

    var tabKey = 'preview:' + String(info.url || name);
    if (window.FnmailTabs) {
      var existing = window.FnmailTabs.findByKey(tabKey);
      if (existing) {
        window.FnmailTabs.activate(existing.id);
        return;
      }
    }

    var viewer = null;
    var closed = false;
    function cleanupViewer() {
      closed = true;
      if (!viewer) return;
      try { viewer.destroy(); } catch (e) { /* 忽略 */ }
      viewer = null;
    }

    var badge = badgeForKind(kind, name);
    var canWps = !!(info && info.messageId && info.partIndex !== undefined && canWpsOffice(name));
    var canGoogle = !!(info && info.messageId && info.partIndex !== undefined && canGoogleOffice(name));
    var wpsBtnHtml = canWps
      ? '  <button class="btn small netease-outline" data-act="wps-office-edit">📄 金山文档</button>'
      : '';
    var googleBtnHtml = canGoogle
      ? '  <button class="btn small netease-outline" data-act="google-office-edit">☁️ Google 编辑</button>'
      : '';
    var sizeHtml = info && info.sizeText
      ? '  <span class="preview-size">' + escHtml(info.sizeText) + '</span>'
      : '';

    var panel = null;
    if (window.FnmailTabs) {
      var opened = window.FnmailTabs.open({
        key: tabKey,
        icon: KIND_ICONS[kind] || '📄',
        title: '预览：' + name,
        tooltip: '本地在线预览：' + name,
        cls: 'preview-tab',
        html:
          '<div class="preview-head">' +
          '  <span class="file-badge ' + badge.cls + '">' + escHtml(badge.text) + '</span>' +
          '  <span class="preview-title" title="' + escHtml(name) + '">' + escHtml(name) + '</span>' +
          sizeHtml +
          '  <div class="spacer"></div>' +
          wpsBtnHtml +
          googleBtnHtml +
          '  <a class="btn small netease-outline" href="' + escHtml(info.downloadUrl) + '">⬇ 保存到本地</a>' +
          '</div>' +
          '<div class="preview-stage"></div>',
        onClose: cleanupViewer
      });
      panel = opened.panel;
    } else {
      panel = openModal(
        modalHeader('预览：' + name) +
        '<div class="preview-stage"></div>' +
        '<div class="modal-foot"><div class="spacer"></div>' +
        (canWps ? '<button class="btn netease-outline" data-act="wps-office-edit">📄 金山文档</button>' : '') +
        (canGoogle ? '<button class="btn netease-outline" data-act="google-office-edit">☁️ Google 编辑</button>' : '') +
        '<a class="btn netease-outline" href="' + escHtml(info.downloadUrl) + '">⬇ 保存到本地</a>' +
        '<button class="btn ghost" data-act="close-modal">关闭</button></div>',
        { wide: true, cls: 'preview', onClose: cleanupViewer }
      );
    }

    if (canWps && panel) {
      var wBtn = panel.querySelector('[data-act="wps-office-edit"]');
      if (wBtn) {
        wBtn.addEventListener('click', function () {
          if (window.FnmailWpsOffice && typeof window.FnmailWpsOffice.open === 'function') {
            window.FnmailWpsOffice.open({
              messageId: info.messageId,
              partIndex: info.partIndex,
              accountId: info.accountId,
              name: name,
              msg: info.msg || null
            });
          } else if (typeof toast === 'function') {
            toast('金山在线文档模块尚未就绪，请刷新页面重试', 'err');
          }
        });
      }
    }

    if (canGoogle && panel) {
      var gBtn = panel.querySelector('[data-act="google-office-edit"]');
      if (gBtn) {
        gBtn.addEventListener('click', function () {
          if (window.FnmailGoogleOffice && typeof window.FnmailGoogleOffice.open === 'function') {
            window.FnmailGoogleOffice.open({
              messageId: info.messageId,
              partIndex: info.partIndex,
              accountId: info.accountId,
              name: name,
              msg: info.msg || null
            });
          } else if (typeof toast === 'function') {
            toast('Google 在线 Office 模块尚未就绪，请刷新页面重试', 'err');
          }
        });
      }
    }

    var stage = panel.querySelector('.preview-stage');
    var loadingNode = null;
    if (!window.FnmailFileViewer) {
      loadingNode = el('div', 'preview-status', '正在按需加载预览引擎，首次打开可能需要几秒钟…');
      stage.appendChild(loadingNode);
    }

    ensureViewerLoaded().then(function (api) {
      if (closed) return;
      if (loadingNode && loadingNode.parentNode) loadingNode.remove();
      try {
        viewer = api.mountViewer(stage, {
          url: info.url,
          filename: name,
          options: Object.assign({
            theme: 'light',
            toolbar: TOOLBAR
          }, api.assetOptions)
        });
      } catch (err) {
        stage.innerHTML = '';
        stage.appendChild(el('div', 'preview-status err',
          '预览失败：' + ((err && err.message) || err) +
          '。可以改用「用 NAS 默认应用打开」或下载后用本地软件查看。'));
      }
    }).catch(function (err) {
      if (closed) return;
      stage.innerHTML = '';
      stage.appendChild(el('div', 'preview-status err',
        ((err && err.message) || '预览组件没有加载成功') +
        '，请刷新页面后重试，或直接下载文件查看。'));
    });
  }

  window.FnmailPreview = {
    canPreview: canPreview,
    canGoogleOffice: canGoogleOffice,
    canWpsOffice: canWpsOffice,
    kindOf: kindOf,
    badgeForName: badgeForName,
    open: openPreview
  };
})();
