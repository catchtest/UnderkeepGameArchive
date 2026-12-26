'use strict';

const underkeepSiteName = document.title;
const underkeepSiteConfig = {{site:config}};
const underkeepSharedAssets = new URL('{{site:root-path}}', document.currentScript.src).href;
const sharedScriptRevisions = {{site:shared-script-revisions}};
const underkeepScriptFactories = new Map();
{{site:script-bindings}}

// Resolve routes from the page and the build manifest before downloading view scripts.
const guideNav = [...document.querySelectorAll('#sections a[data-title]')];
const guideSections = Object.fromEntries(guideNav.map(link => [link.hash.slice(1), link.dataset.title]));

function underkeepGuideSection(key) {
  if (key === 'skills') return 'classes';
  if (key === 'equipment') return 'items';
  return Object.hasOwn(guideSections, key) ? key : 'races';
}

function isUnderkeepMap(id) {
  const path = 'scripts/data/maps/' + id + '.js';
  return Object.hasOwn(sharedScriptRevisions, path) || Object.hasOwn(underkeepSiteConfig.revisions, path);
}

function underkeepMapId(hash) {
  const id = hash.slice(1).split('@', 1)[0];
  return isUnderkeepMap(id) ? id : 'Starting_forest';
}

function unpackUnderkeepTranslations(data) {
  return Array.isArray(data) ? data : data.refs.map(index => data.values[index]);
}

async function readUnderkeepPack(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error('Unable to load ' + response.url);
  if (typeof DecompressionStream === 'function') {
    return new Response(response.body.pipeThrough(new DecompressionStream('gzip'))).json();
  }
  const path = 'scripts/gunzip.js';
  const { gunzipSync } = await import(underkeepSharedAssets + path + '?v=' + sharedScriptRevisions[path]);
  return new Response(gunzipSync(new Uint8Array(await response.arrayBuffer()))).json();
}

function underkeepCoordinates([x, y]) {
  return '(' + x + ', ' + y + ')';
}

function underkeepCoordinateText(text) {
  return text.replace(/([\p{L}\p{M}\p{N}])?[（(][ \t]*(-?\d+)[ \t]*[,，][ \t]*(-?\d+)[ \t]*[）)](?=([\p{L}\p{M}\p{N}])?)/gu,
    (_, previous, x, y, next) =>
      (previous ? previous + ' ' : '') + underkeepCoordinates([x, y]) + (next ? ' ' : ''));
}

function underkeepElement(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = typeof text === 'string' ? underkeepCoordinateText(text) : text;
  if (className) element.className = className;
  return element;
}

function createUnderkeepDetailDialog() {
  const dialog = document.getElementById('detail-dialog-template').content.firstElementChild.cloneNode(true);
  document.getElementById('view').append(dialog);
  return dialog;
}

function bindUnderkeepSearch(input, signal, reveal) {
  document.addEventListener('keydown', event => {
    if (event.key !== '/' || event.defaultPrevented || event.isComposing ||
        event.ctrlKey || event.altKey || event.metaKey) return;
    const target = event.target;
    if (target.isContentEditable || target.closest?.('textarea,select,input:not([type="checkbox"]):not([type="radio"])') ||
        document.querySelector('dialog[open]')) return;
    reveal?.();
    if (!input.getClientRects().length) return;
    event.preventDefault();
    input.focus();
  }, { signal });
}

function underkeepXp(value, withUnit = true) {
  const span = document.createElement('span');
  const amount = typeof value === 'number' ? value.toLocaleString(underkeepSiteConfig.locale) : String(value);
  span.className = 'choice-xp';
  if (withUnit) {
    const format = underkeepSiteConfig.xpAmount;
    if (format === '{n} XP') span.lang = 'en';
    span.textContent = format.replace('{n}', () => amount.replace(/^\+/, ''));
  } else {
    span.textContent = amount;
  }
  return span;
}

function underkeepXpText(text, formatText = underkeepCoordinateText) {
  let fragment;
  let start = 0;
  for (const match of text.matchAll(/([+-]?\d+(?:,\d{3})*(?:–\d+(?:,\d{3})*)?(%?))([ \t]*(?:{{t:site.xp-pattern|pattern}}|XP\b))/gi)) {
    fragment ??= document.createDocumentFragment();
    const [label, amount, percent, unit] = match;
    const xp = underkeepXp(amount, !percent);
    xp.replaceChildren(formatText(xp.textContent));
    fragment.append(formatText(text.slice(start, match.index)), xp);
    if (percent) fragment.append(formatText(unit));
    start = match.index + label.length;
  }
  if (!fragment) return formatText(text);
  fragment.append(formatText(text.slice(start)));
  return fragment;
}

(() => {
  const bundle = new URL(underkeepSiteConfig.locale + '/', underkeepSharedAssets);
  const bundleRevisions = underkeepSiteConfig.revisions;
  if (underkeepSiteConfig.packs) {
    // The shared script manifest provides the paths for every locale.
    Object.keys(sharedScriptRevisions).forEach((path, index) => {
      const revision = underkeepSiteConfig.packs[index];
      if (revision) bundleRevisions[path.replace(/\.js$/, '.bin')] = revision;
    });
  }
  const styleRevisions = {
    'map.css': '{{rev:css/map.css}}',
    'guide.css': '{{rev:css/guide.css}}',
    'sheet.css': '{{rev:css/sheet.css}}'
  };
  const base = new URL('.', location.href);
  const entry = new URL('index.html', base);
  const view = document.getElementById('view');
  const status = document.getElementById('view-status');
  const mapLink = document.getElementById('to-map');
  const homeLink = document.querySelector('a.brand');
  const language = document.getElementById('site-language');
  const sections = document.getElementById('sections');
  const sectionsToggle = document.getElementById('sections-toggle');
  const mast = sections.parentElement;
  const homeContent = [...view.children];
  const sheetStyle = 'sheet.css';
  const styleOrder = Object.keys(styleRevisions);
  const scripts = new Map();
  // Keep the link for stylesheet ordering and switching its media on navigation.
  const styles = new Map();
  const templates = new Map();
  const spoilerStorageKey = 'underkeep.walkthrough.showSpoilers';
  let spoilersAccepted = false;
  let activePage;
  let activeUrl;
  let lifecycle;
  let refreshView;
  let navigation = 0;
  let pendingUrl;

  if (language) {
    const storageKey = 'underkeep.language';
    const options = new Map(Array.from(language.options, option => [option.lang.toLowerCase(), option]));
    const url = new URL(location.href);
    const isSiteRoot = base.href === underkeepSharedAssets;
    const requested = options.get(url.searchParams.get('lang')?.toLowerCase());
    let preferred = requested;

    if (!preferred && isSiteRoot) {
      try {
        preferred = options.get(localStorage.getItem(storageKey)?.toLowerCase());
      } catch {
        // Browser language detection also works when storage is unavailable.
      }
      if (!preferred) {
        const chineseByRegion = new Map([
          ['tw', 'zh-tw'], ['hk', 'zh-tw'], ['mo', 'zh-tw'],
          ['cn', 'zh-cn'], ['my', 'zh-cn'], ['sg', 'zh-cn']
        ]);
        const languages = navigator.languages?.length ? navigator.languages : [navigator.language];
        for (const tag of languages) {
          const code = tag.toLowerCase();
          const [primary, subtag, afterScript] = code.split('-');
          const region = subtag?.length === 4 ? afterScript : subtag;
          const regionalChinese = chineseByRegion.get(region);
          let fallback = primary;
          if (primary === 'zh' || primary === 'yue') {
            const traditional = subtag === 'hant' || (primary === 'yue' && subtag !== 'hans');
            fallback = regionalChinese ?? (traditional ? 'zh-tw' : 'zh-cn');
          }
          preferred = options.get(code) ?? options.get(fallback) ?? options.get(regionalChinese);
          if (preferred) break;
        }
        preferred ??= options.get('en');
      }
    }

    function languageUrl(option, current) {
      const target = new URL(option.value + (current.protocol === 'file:' ? 'index.html' : ''), base);
      target.search = current.search;
      target.hash = current.hash;
      return target;
    }

    if (requested) url.searchParams.delete('lang');
    if (preferred && (!preferred.defaultSelected || (requested && isSiteRoot))) {
      location.replace(languageUrl(preferred, url));
      return;
    }
    if (requested) history.replaceState(history.state, '', url);

    language.addEventListener('change', () => {
      const option = language.selectedOptions[0];
      try {
        localStorage.setItem(storageKey, option.lang);
      } catch {
        // The language switch can still proceed without persistent storage.
      }
      const target = languageUrl(option, new URL(location.href));
      target.searchParams.delete('lang');
      location.assign(target);
    });
    window.addEventListener('pageshow', () => {
      language.querySelector('[selected]').selected = true;
    });
  }

  function sectionsOpen() {
    return sectionsToggle.getAttribute('aria-expanded') === 'true';
  }

  function closeSections(restoreFocus = false) {
    if (!sectionsOpen()) return;
    sectionsToggle.setAttribute('aria-expanded', 'false');
    if (restoreFocus) sectionsToggle.focus({ preventScroll: true });
  }

  sectionsToggle.addEventListener('click', () => {
    sectionsToggle.setAttribute('aria-expanded', String(!sectionsOpen()));
  });
  document.addEventListener('pointerdown', event => {
    if (!sections.contains(event.target) && !sectionsToggle.contains(event.target)) closeSections();
  });
  mast.addEventListener('focusout', event => {
    if (!mast.contains(event.relatedTarget)) closeSections();
  });
  document.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || event.defaultPrevented || !sectionsOpen()) return;
    event.preventDefault();
    closeSections(true);
  });
  // Measure the inline links even while the disclosure is closed or displayed as a grid.
  const sectionsMeasure = sections.cloneNode(true);
  sectionsMeasure.removeAttribute('id');
  for (const link of sectionsMeasure.querySelectorAll('[id]')) link.removeAttribute('id');
  sectionsMeasure.classList.add('sections-measure');
  sectionsMeasure.inert = true;
  mast.append(sectionsMeasure);

  function fitSections() {
    const gap = parseFloat(getComputedStyle(mast).columnGap);
    const requiredWidth = homeLink.getBoundingClientRect().width + gap + sectionsMeasure.getBoundingClientRect().width;
    const compact = requiredWidth > mast.getBoundingClientRect().width;
    if (compact === !sectionsToggle.hidden) return;

    const focused = document.activeElement;
    closeSections();
    sectionsToggle.hidden = !compact;
    if (compact && sections.contains(focused)) sectionsToggle.focus({ preventScroll: true });
    if (!compact && focused === sectionsToggle) {
      (sections.querySelector('[aria-current]') || sections.firstElementChild).focus({ preventScroll: true });
    }
  }

  fitSections();
  const sectionsResize = new ResizeObserver(fitSections);
  sectionsResize.observe(mast);
  sectionsResize.observe(sectionsMeasure);

  navigator.serviceWorker?.register(new URL('shared-cache.js', underkeepSharedAssets), {
    updateViaCache: 'none'
  }).catch(() => {
    // The site can load normally if the browser disallows service workers.
  });

  const pages = {
    home: {
      title: underkeepSiteName,
      styles: []
    },
    walkthrough: {
      title: '{{t:walkthrough.title|sq}} | ' + underkeepSiteName,
      styles: ['guide.css'],
      mount(signal) {
        const content = document.getElementById('walkthrough-content');
        try {
          spoilersAccepted ||= localStorage.getItem(spoilerStorageKey) === 'true';
        } catch {
          // Keep the choice for this visit when browser storage is unavailable.
        }
        if (spoilersAccepted) {
          content.hidden = false;
          return;
        }
        const notice = document.getElementById('spoiler-notice');
        notice.hidden = false;
        document.getElementById('reveal-walkthrough').addEventListener('click', () => {
          spoilersAccepted = true;
          try {
            localStorage.setItem(spoilerStorageKey, 'true');
          } catch {
            // The walkthrough can still be opened without persistent storage.
          }
          notice.hidden = true;
          content.hidden = false;
          document.getElementById('flow-title').focus({ preventScroll: true });
        }, { signal });
      }
    },
    map: {
      title: '{{t:maps.ui.title|sq}} | ' + underkeepSiteName,
      styles: ['map.css'],
      load: async url => {
        const art = sharedScriptRevisions['scripts/map-art.js'] && loadScript('map-art.js');
        await Promise.all([art, loadMapRoute(url)]);
        Object.assign(window.UNDERKEEP_ATLAS, underkeepMapArt);
      },
      loadRoute: loadMapRoute,
      mount: signal => mountUnderkeepAtlas(signal, group => loadMapDetails(signal, group))
    },
    guide: {
      title: underkeepSiteName,
      styles: ['guide.css', sheetStyle],
      load: url => Promise.all([loadScript('guide.js'), loadGuideSection(url)]),
      loadRoute: loadGuideSection,
      mount: signal => mountUnderkeepGuide(signal, () => navigate(new URL(location.href), 'guide'), loadGuideSearch)
    }
  };

  function appendResource(element, before = null) {
    return new Promise((resolve, reject) => {
      element.onload = resolve;
      element.onerror = () => {
        element.remove();
        reject(new Error('Unable to load ' + (element.src || element.href)));
      };
      document.head.insertBefore(element, before);
    });
  }

  function assetUrl(file) {
    return new URL(file + '?v=' + bundleRevisions[file], bundle);
  }

  function appendScript(url) {
    const script = document.createElement('script');
    script.src = url;
    return appendResource(script);
  }

  async function loadScriptAsset(file, prerequisite) {
    const path = 'scripts/' + file;
    const sharedRevision = sharedScriptRevisions[path];
    if (!sharedRevision) {
      // Preview scripts execute immediately, so their dependencies must be ready first.
      if (prerequisite) await prerequisite;
      await appendScript(assetUrl(path));
      return;
    }
    // Shared data scripts only register a factory. Fetch everything together, then initialize in order.
    const sharedUrl = new URL(path + '?v=' + sharedRevision, underkeepSharedAssets);
    const shared = underkeepScriptFactories.has(path) ? undefined : appendScript(sharedUrl);
    const dataPath = path.replace(/\.js$/, '.bin');
    const localized = bundleRevisions[dataPath] && readUnderkeepPack(assetUrl(dataPath));
    const [data] = await Promise.all([localized, shared, prerequisite]);
    const initialize = underkeepScriptFactories.get(path);
    if (localized && !initialize) throw new Error('Unable to initialize ' + sharedUrl);
    initialize?.(unpackUnderkeepTranslations(data?.translations ?? data ?? []));
    if (data?.template) templates.set(file.slice(0, -3), parseTemplate(data.template));
  }

  function loadScript(file, prerequisite) {
    // A completed script needs no promise or loading indicator on subsequent navigation.
    if (!scripts.has(file)) {
      scripts.set(file, loadScriptAsset(file, prerequisite).then(() => {
        scripts.set(file, null);
      }, error => {
        scripts.delete(file);
        throw error;
      }));
    }
    return scripts.get(file);
  }

  function loadStyle(file) {
    if (!styles.has(file)) {
      const link = document.createElement('link');
      link.rel = 'stylesheet';
      link.href = underkeepSharedAssets + 'css/' + file + '?v=' + styleRevisions[file];
      link.media = 'not all';
      const next = styleOrder.slice(styleOrder.indexOf(file) + 1).find(name => styles.has(name));
      const ready = appendResource(link, styles.get(next)?.link).catch(error => {
        styles.delete(file);
        throw error;
      });
      styles.set(file, { link, ready });
    }
    return styles.get(file).ready;
  }

  function parseTemplate(html) {
    const template = document.createElement('template');
    template.innerHTML = html;
    for (const image of template.content.querySelectorAll('img[src]')) {
      image.src = new URL(image.getAttribute('src'), bundle);
    }
    return template.content;
  }

  async function loadTemplate(page) {
    const file = 'views/' + page + '.html';
    if (!bundleRevisions[file]) {
      // The minified map and guide carry their HTML in the same pack as the UI text.
      await loadScript(page + '.js');
      return templates.get(page);
    }
    if (!templates.has(page)) {
      const url = assetUrl(file);
      const loading = fetch(url).then(async response => {
        if (!response.ok) throw new Error('Unable to load ' + url);
        return parseTemplate(await response.text());
      }).catch(error => {
        templates.delete(page);
        throw error;
      });
      templates.set(page, loading);
    }
    return templates.get(page);
  }

  function loadMapRoute(url) {
    const id = underkeepMapId(url.hash);
    return loadScript('data/maps/' + id + '.js', loadScript('map.js'));
  }

  function loadGuideParts(...parts) {
    const details = loadScript('guide-details.js');
    const loading = parts.filter(Boolean).map(part => loadScript('data/guide/' + part + '.js', details));
    if (loading.some(Boolean)) return Promise.all(loading);
  }

  function loadGuideSection(url) {
    const parents = url.href === location.href ? history.state?.catalogParents || [] : [];
    const loading = [...parents, url.hash].map(loadGuideRoute).filter(Boolean);
    if (loading.length) return Promise.all(loading);
  }

  function loadGuideRoute(hash) {
    const [key, entry, related] = hash.slice(1).split('/');
    const section = underkeepGuideSection(key);
    switch (section) {
      case 'items':
        return entry && entry !== 'category' ? loadGuideParts('items', 'map-points', 'catalog', 'enemies') : loadGuideParts('items');
      case 'recipes':
      case 'shops':
        return loadGuideParts('catalog', 'map-points', 'items', related && 'enemies', section === 'shops' && 'quests');
      case 'enemies':
      case 'quests':
        return loadGuideParts(section, entry && 'map-points', entry && 'items');
      default:
        return loadGuideParts('characters');
    }
  }

  function loadGuideSearch(section) {
    return loadGuideParts('map-points', section === 'items' && 'enemies');
  }

  async function loadMapDetails(signal, group) {
    await Promise.all([
      loadGuideParts('catalog', 'map-points', 'items', 'enemies', group === 'quests' && 'quests'),
      loadStyle(sheetStyle)
    ]);
    if (!signal.aborted) styles.get(sheetStyle).link.media = 'all';
  }

  function mount(page, signal) {
    mapLink.href = '?view=map';
    for (const [name, link] of [['home', homeLink], ['map', mapLink], ['walkthrough', document.getElementById('to-walkthrough')]]) {
      if (page === name) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    }
    for (const link of guideNav) {
      link.href = (page === 'guide' ? '' : '?view=guide') + link.hash;
      link.removeAttribute('aria-current');
    }
    delete document.body.dataset.section;
    return pages[page].mount?.(signal);
  }

  function routePage(url) {
    if (url.protocol !== base.protocol || url.origin !== base.origin ||
      (url.pathname !== entry.pathname && url.pathname !== base.pathname)) return;
    const page = url.searchParams.get('view');
    if (Object.hasOwn(pages, page)) return page;
    return url.hash || url.searchParams.has('guide') ? 'map' : 'home';
  }

  function sameView(url, page) {
    return page === activePage && url.pathname === activeUrl.pathname && url.search === activeUrl.search;
  }

  function setStatus(message = '') {
    status.textContent = message;
    status.hidden = !message;
    if (message) view.setAttribute('aria-busy', 'true');
    else view.removeAttribute('aria-busy');
  }

  async function navigate(url, page, push = false) {
    const ticket = ++navigation;
    pendingUrl = url.href;
    const next = pages[page];

    try {
      if (sameView(url, page)) {
        const data = next.loadRoute?.(url);
        if (data) {
          setStatus('{{t:site.loading|sq}}');
          await data;
        }
        if (ticket !== navigation || location.href !== url.href) return;
        refreshView?.();
        setStatus();
        return;
      }

      let template;
      if (page !== 'home') {
        setStatus('{{t:site.loading|sq}}');
        [template] = await Promise.all([loadTemplate(page), next.load?.(url), ...next.styles.map(loadStyle)]);
      }
      if (ticket !== navigation || (!push && location.href !== url.href)) return;
      if (push && location.href !== url.href) history.pushState(null, '', url);

      const hasPreviousView = Boolean(activePage);
      lifecycle?.abort();
      lifecycle = new AbortController();
      for (const [file, style] of styles) {
        style.link.media = next.styles.includes(file) ? 'all' : 'not all';
      }
      activePage = page;
      activeUrl = url;
      document.body.dataset.page = page;
      document.title = next.title;
      if (page === 'home') {
        if (hasPreviousView) view.replaceChildren(...homeContent);
      } else view.replaceChildren(template.cloneNode(true));
      view.dataset.ready = '';
      window.scrollTo(0, 0);
      refreshView = mount(page, lifecycle.signal);
      if (hasPreviousView && !view.querySelector('dialog[open]')) {
        view.querySelector('main').focus({ preventScroll: true });
      }
      setStatus();
    } catch (error) {
      if (ticket !== navigation) return;
      setStatus('{{t:site.load-failed|sq}}');
      view.removeAttribute('aria-busy');
      const retry = document.createElement('button');
      retry.type = 'button';
      retry.textContent = '{{t:site.retry|sq}}';
      retry.addEventListener('click', () => navigate(url, page, push));
      status.append(' ', retry);
      console.error('Failed to load', url.href, error);
    } finally {
      if (ticket === navigation) pendingUrl = undefined;
    }
  }

  function cancelNavigation() {
    if (!pendingUrl) return;
    ++navigation;
    pendingUrl = undefined;
    setStatus();
  }

  document.addEventListener('click', event => {
    if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const anchor = event.target.closest('a[href]');
    if (!(anchor instanceof HTMLAnchorElement) || anchor.hasAttribute('download') || (anchor.target && anchor.target !== '_self')) return;
    const url = new URL(anchor.href);
    const page = routePage(url);
    if (!page) return;
    if (sections.contains(anchor)) closeSections(true);
    if (sameView(url, page)) {
      if (pendingUrl !== url.href) cancelNavigation();
      return;
    }
    event.preventDefault();
    if (pendingUrl !== url.href) navigate(url, page, true);
  });

  function syncRoute(event) {
    const url = new URL(location.href);
    const page = routePage(url);
    if (pendingUrl === url.href) return;
    if (page && (!sameView(url, page) || event?.type === 'hashchange')) navigate(url, page);
    else cancelNavigation();
  }

  window.addEventListener('popstate', syncRoute);
  window.addEventListener('hashchange', syncRoute);
  syncRoute();
})();
