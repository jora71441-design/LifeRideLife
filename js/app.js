// === ОСНОВНОЙ МОДУЛЬ ПРИЛОЖЕНИЯ LIFERIDELIFE ===

let postsData = [];
let currentCategory = 'bikes';
let selectedTags = new Set();
let currentBikeType = 'road_race';
let hasHandledDeepLink = false;

const bikeFactors = {
  'road_race': 0.665,
  'endurance': 0.65,
  'gravel': 0.63
};

const tg = window.Telegram?.WebApp;
if (tg) {
  try {
    tg.ready();
    tg.expand();
  } catch (e) {
    console.warn('Telegram WebApp init error:', e);
  }
}

const fallbackImg = 'https://images.unsplash.com/photo-1485965120184-e220f721d03e?w=600';

// Нативный шеринг велосипеда в Telegram (текст сверху, ссылка снизу, фото в превью)
function shareBike(bikeId, bikeTitle, bikePrice) {
  const cleanId = String(bikeId).replace(/\s+/g, '_');
  const shareLandingUrl = `https://jora71441-design.github.io/LifeRideLife/share/bike_${encodeURIComponent(cleanId)}.html`;
  
  // Формируем сообщение так, чтобы ссылка стояла строго внизу
  const fullMessage = `Зацени велосипед в LifeRideLife:\n${bikeTitle} (${bikePrice}) 🚲🔥\n\n${shareLandingUrl}`;
  const shareUrl = `https://t.me/share/url?text=${encodeURIComponent(fullMessage)}`;

  if (window.Telegram?.WebApp?.openTelegramLink) {
    window.Telegram.WebApp.openTelegramLink(shareUrl);
  } else {
    window.open(shareUrl, '_blank');
  }
}

// Обработка диплинка товара
function handleBikeDeepLink(startParam) {
  if (hasHandledDeepLink || !postsData || postsData.length === 0) return;

  const rawId = decodeURIComponent(startParam.replace('bike_', '')).trim().toLowerCase();

  const targetBike = postsData.find(post => {
    const bId = String(post.id || '').toLowerCase();
    const bTitle = String(post.title || '').toLowerCase().replace(/\s+/g, '_');
    return bId === rawId || bTitle.includes(rawId) || rawId.includes(bTitle);
  });

  if (targetBike) {
    hasHandledDeepLink = true;

    let targetCat = (targetBike.category || 'bikes').toLowerCase();
    if (targetCat === 'reviews' && !targetBike.tags?.some(t => t.includes('отзыв'))) {
      targetCat = 'bikes';
    }

    setCategory(targetCat);

    setTimeout(() => {
      const card = document.getElementById(`bike-${targetBike.id}`);
      if (card) {
        card.scrollIntoView({ behavior: 'smooth', block: 'center' });
        card.style.border = '2px solid #24a1de';
        card.style.boxShadow = '0 0 18px rgba(36, 161, 222, 0.7)';
      }
    }, 350);
  }
}

// Внешние ссылки с Яндекс Метрикой
function openExternalLink(url) {
  if (window.ym) {
    try {
      window.ym(112661781, 'reachGoal', 'click_fititi');
    } catch (e) {}
  }
  if (window.Telegram?.WebApp?.openLink) {
    window.Telegram.WebApp.openLink(url);
  } else {
    window.open(url, '_blank');
  }
}

const FILTER_GROUP_LIMITS = {
  budget: 1,
  availability: 1,
  height: 2,
  class: 1,
  brand: 1,
  drivetrain: 1
};

const AVAILABILITY_TAGS = new Set(['#вналичии', '#подвыкуп', '#подзаказ']);
const CLASS_TAGS = new Set([
  '#гравел',
  '#шоссер',
  '#эндуранс',
  '#гоночныйэндуранс',
  '#аэрошоссер',
  '#кроссач',
  '#туринг'
]);
const DRIVETRAIN_TAGS = new Set(['#shimano', '#sram', '#электро', '#campagnolo']);

function normalizeTagForMatch(tag) {
  return String(tag || '')
    .trim()
    .toLowerCase()
    .replace(/^#(\d+_\d+)к$/, '#$1k');
}

function getFilterGroup(tag, el) {
  const domGroup = el?.closest?.('.filter-group')?.getAttribute?.('data-filter-group');
  if (domGroup && Object.prototype.hasOwnProperty.call(FILTER_GROUP_LIMITS, domGroup)) {
    return domGroup;
  }

  const lower = String(tag || '').trim().toLowerCase();
  if (/^#(?:\d+_\d+[кk]|до150[кk])$/i.test(lower)) return 'budget';
  if (AVAILABILITY_TAGS.has(lower)) return 'availability';
  if (/^#\d{3}_\d{3}cm$/i.test(lower)) return 'height';
  if (CLASS_TAGS.has(lower)) return 'class';
  if (DRIVETRAIN_TAGS.has(lower)) return 'drivetrain';
  return 'brand';
}

function extractTagFromPill(pill) {
  if (!pill || typeof pill.getAttribute !== 'function') return '';
  const dataTag = pill.getAttribute('data-tag');
  if (dataTag) return dataTag;
  const onclickAttr = pill.getAttribute('onclick') || '';
  const match = onclickAttr.match(/toggleTag\s*\(\s*this\s*,\s*['"]([^'"]+)['"]\s*\)/);
  return match ? match[1] : '';
}

function syncFilterPillsUI() {
  const normalizedSelected = new Set(Array.from(selectedTags).map(normalizeTagForMatch));
  document.querySelectorAll('.tag-pill').forEach(pill => {
    const pillTag = extractTagFromPill(pill);
    if (pillTag && normalizedSelected.has(normalizeTagForMatch(pillTag))) {
      pill.classList.add('active');
    } else {
      pill.classList.remove('active');
    }
  });
}

function applyTagSelection(tagSet, tag, group) {
  const targetNorm = normalizeTagForMatch(tag);
  for (const existing of Array.from(tagSet)) {
    if (normalizeTagForMatch(existing) === targetNorm) {
      tagSet.delete(existing);
      return;
    }
  }

  const resolvedGroup = group || getFilterGroup(tag);
  const maxAllowed = FILTER_GROUP_LIMITS[resolvedGroup] || 1;
  const sameGroupTags = Array.from(tagSet).filter(t => getFilterGroup(t) === resolvedGroup);

  while (sameGroupTags.length >= maxAllowed) {
    const oldestTag = sameGroupTags.shift();
    tagSet.delete(oldestTag);
  }

  tagSet.add(tag);
}

function postMatchesTag(postTags, postRaw, tag) {
  const rawTag = String(tag || '').trim().toLowerCase();
  const normalizedTag = normalizeTagForMatch(rawTag);
  return (
    postTags.some(t => t === normalizedTag || t === rawTag || t.includes(normalizedTag)) ||
    postRaw.includes(normalizedTag) ||
    postRaw.includes(rawTag)
  );
}

function filterPosts(posts, category, activeTags) {
  const tagsByGroup = new Map();
  for (const tag of activeTags || []) {
    const group = getFilterGroup(tag);
    if (!tagsByGroup.has(group)) {
      tagsByGroup.set(group, []);
    }
    tagsByGroup.get(group).push(tag);
  }

  return (posts || []).filter(post => {
    let cat = (post.category || 'bikes').toLowerCase();
    const tags = (post.tags || []).map(t => String(t).toLowerCase());
    const raw = (post.rawText || '').toLowerCase();

    const isReview = tags.some(t => t.includes('отзыв')) || raw.includes('#отзыв');
    const isGuide =
      tags.some(t => t.includes('полезное') || t.includes('гайд')) ||
      raw.includes('#полезное') ||
      raw.includes('#гайд');

    if (isReview) {
      cat = 'reviews';
    } else if (isGuide) {
      cat = 'guides';
    } else if (cat === 'reviews' || cat === 'guides') {
      cat = 'bikes';
    }

    if (category !== cat) return false;

    for (const [group, groupTags] of tagsByGroup.entries()) {
      const groupMatched =
        group === 'height' || group === 'class'
          ? groupTags.some(tag => postMatchesTag(tags, raw, tag))
          : groupTags.every(tag => postMatchesTag(tags, raw, tag));
      if (!groupMatched) return false;
    }

    return true;
  });
}

function getStartParam() {
  const tgParam = tg?.initDataUnsafe?.start_param;
  if (tgParam) return String(tgParam).trim();
  try {
    const params = new URLSearchParams(window.location.search);
    const queryParam = params.get('startapp') || params.get('tgWebAppStartParam');
    if (queryParam) return String(queryParam).trim();
  } catch (e) {}
  return '';
}

const START_PARAM_CATEGORY_MAP = {
  bikes: 'bikes',
  kits: 'upgrade_kits',
  upgrade_kits: 'upgrade_kits',
  parts: 'components',
  components: 'components',
  cabinet: 'cabinet',
  reviews: 'reviews',
  guides: 'guides',
  winspace: 'winspace'
};

function handleStartParamNavigation(startParam) {
  const normalized = String(startParam || '').trim().toLowerCase();
  if (!normalized || hasHandledDeepLink) return false;

  if (normalized === 'filter') {
    hasHandledDeepLink = true;
    setCategory('bikes');
    setTimeout(() => {
      const filtersEl = document.getElementById('filters');
      if (filtersEl) {
        filtersEl.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
    }, 150);
    return true;
  }

  if (normalized === 'calculator') {
    hasHandledDeepLink = true;
    setCategory('guides');
    setTimeout(() => {
      const calcEl = document.getElementById('size-calculator');
      if (calcEl) calcEl.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }, 300);
    return true;
  }

  if (Object.prototype.hasOwnProperty.call(START_PARAM_CATEGORY_MAP, normalized)) {
    hasHandledDeepLink = true;
    setCategory(START_PARAM_CATEGORY_MAP[normalized]);
    return true;
  }

  return false;
}

// === КОНФИГ API И ЛИЧНЫЙ КАБИНЕТ («👤 Кабинет») ===

const LRL_API_BASE_URL = String(
  window.LRL_API_BASE_URL || 'https://liferidelife-t03g.onrender.com'
).replace(/\/+$/, '');

const CABINET_CLASS_LABELS = {
  'шоссер': 'Шоссер',
  'аэрошоссер': 'Аэрошоссер',
  'эндуранс': 'Эндуранс',
  'гоночныйэндуранс': 'Гоночный эндуранс',
  'гравел': 'Гравел',
  'кроссач': 'Кроссач',
  'туринг': 'Туринг'
};

const CABINET_TASK_LABELS = {
  bikepacking: '🎒 Байкпакинг',
  'байкпакинг': '🎒 Байкпакинг',
  long_distance: 'Длинные дистанции',
  faster_asphalt: 'Быстрее на асфальте'
};

let cabinetState = {
  loaded: false,
  loading: false,
  exists: false,
  profile: null,
  error: null,
  toggling: false
};

function escapeHtml(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function getTelegramInitData() {
  return String(window.Telegram?.WebApp?.initData || tg?.initData || '').trim();
}

async function lrlApiFetch(path, options = {}) {
  const initData = getTelegramInitData();
  const headers = Object.assign(
    { Accept: 'application/json' },
    options.headers || {}
  );
  if (initData) {
    headers['X-Telegram-Init-Data'] = initData;
  }
  if (options.body && !headers['Content-Type']) {
    headers['Content-Type'] = 'application/json';
  }

  let response;
  try {
    response = await fetch(`${LRL_API_BASE_URL}${path}`, {
      method: options.method || 'GET',
      headers,
      body: options.body
    });
  } catch (netErr) {
    const err = new Error('Сервер просыпается или временно недоступен — попробуйте через пару секунд.');
    err.cause = netErr;
    throw err;
  }

  let data = null;
  try {
    data = await response.json();
  } catch (e) {
    data = null;
  }
  if (!response.ok || (data && data.ok === false)) {
    const serverMsg = data && data.error ? `${data.error} (HTTP ${response.status})` : `Ошибка сервера (HTTP ${response.status}). Попробуйте через пару секунд.`;
    const err = new Error(serverMsg);
    err.status = response.status;
    throw err;
  }
  return data || {};
}

function formatCabinetBudget(budgetMax) {
  if (!budgetMax || Number(budgetMax) <= 0) return 'Без ограничений';
  return `до ${Number(budgetMax).toLocaleString('ru-RU')} ₽`;
}

function formatCabinetClassesAndTasks(profile) {
  const items = [];
  for (const bt of profile?.bike_types || []) {
    const key = String(bt || '').trim().toLowerCase().replace(/^#/, '');
    if (key) items.push(CABINET_CLASS_LABELS[key] || key);
  }
  for (const task of profile?.tasks || []) {
    const key = String(task || '').trim().toLowerCase();
    if (key) items.push(CABINET_TASK_LABELS[key] || key);
  }
  return items.length > 0 ? Array.from(new Set(items)).join(', ') : 'Любой класс';
}

function formatCabinetPreferences(profile) {
  const prefs = [];
  if (profile?.only_carbon) prefs.push('Только карбон');
  if (profile?.only_electronic) prefs.push('Только электроника');
  return prefs.length > 0 ? prefs.join(', ') : 'Без особых требований';
}

function renderCabinetView() {
  const container = document.getElementById('cabinet-section');
  if (!container) return;

  const certCardHtml = `
    <div class="cabinet-card cabinet-card-cert">
      <div class="cabinet-card-header">
        <h3 class="cabinet-card-title">🎁 Клубный сертификат Abhaz Band</h3>
      </div>
      <p class="cabinet-card-desc">
        🔒 Разблокируется при покупке велосипеда — даёт право скидок на кемпы и продукцию Abhaz Band, а также дружеских клубов и магазинов.
      </p>
    </div>
  `;

  let radarBodyHtml = '';

  if (cabinetState.loading && !cabinetState.loaded) {
    radarBodyHtml = `
      <div class="cabinet-card">
        <div class="cabinet-card-header">
          <h3 class="cabinet-card-title">📡 Мой Вело-радар</h3>
        </div>
        <p class="cabinet-card-desc">⏳ Загружаю твои параметры из помощника...</p>
      </div>
    `;
  } else if (!getTelegramInitData() && !cabinetState.exists) {
    radarBodyHtml = `
      <div class="cabinet-card">
        <div class="cabinet-card-header">
          <h3 class="cabinet-card-title">📡 Мой Вело-радар</h3>
        </div>
        <p class="cabinet-card-desc" style="margin-bottom: 14px;">
          Открой Mini App внутри Telegram-помощника Life Ride Life, чтобы синхронизировать «Вело-радар» и получать точечные уведомления о новых байках.
        </p>
        <div class="cabinet-actions">
          <button type="button" class="cabinet-btn" onclick="openQuiz()">🎯 Настроить Вело-радар</button>
        </div>
      </div>
    `;
  } else if (cabinetState.error && !cabinetState.exists) {
    radarBodyHtml = `
      <div class="cabinet-card">
        <div class="cabinet-card-header">
          <h3 class="cabinet-card-title">📡 Мой Вело-радар</h3>
        </div>
        <p class="cabinet-card-desc" style="margin-bottom: 14px;">
          ⚠️ ${escapeHtml(cabinetState.error)}
        </p>
        <div class="cabinet-actions">
          <button type="button" class="cabinet-btn cabinet-btn-secondary" onclick="loadCabinetProfile(true)">🔄 Повторить загрузку</button>
          <button type="button" class="cabinet-btn" onclick="openQuiz()">🎯 Настроить Вело-радар</button>
        </div>
      </div>
    `;
  } else if (!cabinetState.exists || !cabinetState.profile) {
    radarBodyHtml = `
      <div class="cabinet-card">
        <div class="cabinet-card-header">
          <h3 class="cabinet-card-title">📡 Мой Вело-радар</h3>
        </div>
        <p class="cabinet-card-desc" style="margin-bottom: 14px;">
          Анкета ещё не заполнена. Укажи свой рост, задачи и бюджет — помощник подберёт подходящие велосипеды из наличия и первым пришлёт уведомление, когда появится твой вариант.
        </p>
        <div class="cabinet-actions">
          <button type="button" class="cabinet-btn" onclick="openQuiz()">🎯 Настроить Вело-радар</button>
        </div>
      </div>
    `;
  } else {
    const p = cabinetState.profile;
    const isActive = Boolean(p.radar_active);
    const statusClass = isActive ? 'is-active' : 'is-paused';
    const statusText = isActive ? '🟢 Активен' : '⏸ На паузе';
    const toggleBtnClass = isActive ? 'cabinet-btn-pause' : 'cabinet-btn-resume';
    const toggleBtnText = cabinetState.toggling
      ? '⏳ Обновляю...'
      : (isActive ? '⏸ Пауза радара' : '▶️ Включить радар');

    const heightVal = p.height_cm ? `${escapeHtml(p.height_cm)} см` : 'Не указан';
    const inseamBlock = p.inseam_cm
      ? `
          <div class="cabinet-param-item">
            <span class="cabinet-param-label">Инсим</span>
            <span class="cabinet-param-value">${escapeHtml(p.inseam_cm)} см</span>
          </div>
        `
      : '';
    const heightSpanClass = p.inseam_cm ? '' : 'full';

    radarBodyHtml = `
      <div class="cabinet-card">
        <div class="cabinet-card-header">
          <h3 class="cabinet-card-title">📡 Мой Вело-радар</h3>
          <span class="cabinet-status-pill ${statusClass}">${statusText}</span>
        </div>

        <div class="cabinet-params-grid">
          <div class="cabinet-param-item ${heightSpanClass}">
            <span class="cabinet-param-label">Рост</span>
            <span class="cabinet-param-value">${heightVal}</span>
          </div>
          ${inseamBlock}
          <div class="cabinet-param-item full">
            <span class="cabinet-param-label">Классы и задачи</span>
            <span class="cabinet-param-value">${escapeHtml(formatCabinetClassesAndTasks(p))}</span>
          </div>
          <div class="cabinet-param-item full">
            <span class="cabinet-param-label">Бюджет</span>
            <span class="cabinet-param-value">${escapeHtml(formatCabinetBudget(p.budget_max))}</span>
          </div>
          <div class="cabinet-param-item full">
            <span class="cabinet-param-label">Пожелания</span>
            <span class="cabinet-param-value">${escapeHtml(formatCabinetPreferences(p))}</span>
          </div>
        </div>

        ${cabinetState.error ? `<p class="cabinet-card-desc" style="color: #fca5a5; margin-bottom: 10px;">⚠️ ${escapeHtml(cabinetState.error)}</p>` : ''}

        <div class="cabinet-actions">
          <button type="button" class="cabinet-btn ${toggleBtnClass}" onclick="toggleCabinetRadar()" ${cabinetState.toggling ? 'disabled' : ''}>
            ${toggleBtnText}
          </button>
          <button type="button" class="cabinet-btn cabinet-btn-secondary" onclick="openQuizFromCabinet()">
            🎯 Обновить параметры
          </button>
          <button type="button" class="cabinet-btn" onclick="applyCabinetProfileToCatalog()">
            🔍 Показать подходящие в наличии
          </button>
        </div>
      </div>
    `;
  }

  container.innerHTML = certCardHtml + radarBodyHtml;
}

let cabinetLoadPromise = null;

async function loadCabinetProfile(force = false) {
  if (cabinetState.loading && cabinetLoadPromise) {
    return cabinetLoadPromise;
  }
  if (cabinetState.loaded && !force) {
    renderCabinetView();
    return;
  }

  if (!getTelegramInitData()) {
    cabinetState.loaded = true;
    cabinetState.loading = false;
    renderCabinetView();
    return;
  }

  cabinetState.loading = true;
  cabinetState.error = null;
  renderCabinetView();

  cabinetLoadPromise = (async () => {
    try {
      const data = await lrlApiFetch('/api/profile', { method: 'GET' });
      cabinetState.loaded = true;
      cabinetState.exists = Boolean(data.exists && data.profile);
      cabinetState.profile = data.profile || null;
      window.lrlUserProfile = cabinetState.profile;
    } catch (err) {
      cabinetState.error = err.message || 'Не удалось загрузить профиль.';
    } finally {
      cabinetState.loading = false;
      cabinetLoadPromise = null;
      renderCabinetView();
    }
  })();

  return cabinetLoadPromise;
}

async function toggleCabinetRadar() {
  if (cabinetState.toggling || !cabinetState.profile) return;
  cabinetState.toggling = true;
  cabinetState.error = null;
  renderCabinetView();

  try {
    const nextState = !Boolean(cabinetState.profile.radar_active);
    const data = await lrlApiFetch('/api/profile/toggle', {
      method: 'POST',
      body: JSON.stringify({ radar_active: nextState })
    });
    if (data.profile) {
      cabinetState.profile = data.profile;
    } else {
      cabinetState.profile = Object.assign({}, cabinetState.profile, {
        radar_active: Boolean(data.radar_active)
      });
    }
    cabinetState.exists = true;
    window.lrlUserProfile = cabinetState.profile;
  } catch (err) {
    cabinetState.error = err.message || 'Не удалось переключить статус радара.';
  } finally {
    cabinetState.toggling = false;
    renderCabinetView();
  }
}

function updateCabinetProfileFromSave(savedProfile) {
  if (!savedProfile) return;
  cabinetState.loaded = true;
  cabinetState.loading = false;
  cabinetState.exists = true;
  cabinetState.error = null;
  cabinetState.profile = savedProfile;
  window.lrlUserProfile = savedProfile;
  renderCabinetView();
}

function openQuizFromCabinet() {
  if (typeof window.openQuiz === 'function') {
    window.openQuiz(cabinetState.profile || null);
  }
}

function applyProgrammaticCatalogFilters(tagsList) {
  setCategory('bikes');
  selectedTags.clear();

  for (const rawTag of tagsList || []) {
    const tag = String(rawTag || '').trim();
    if (tag) {
      selectedTags.add(tag);
    }
  }

  syncFilterPillsUI();
  renderCatalog();

  const catalogEl = document.getElementById('catalog');
  if (catalogEl && typeof catalogEl.scrollIntoView === 'function') {
    catalogEl.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
}

function countCatalogBikesForTags(tagsList, postsArg) {
  const source = Array.isArray(postsArg) ? postsArg : (postsData || []);
  return filterPosts(source, 'bikes', tagsList || []).length;
}

function applyCabinetProfileToCatalog(profileArg) {
  const profile = profileArg || cabinetState.profile;
  if (!profile) {
    setCategory('bikes');
    return;
  }

  const tagsToSelect = ['#вналичии'];

  const h = Number(profile.height_cm);
  if (h >= 140 && h <= 215) {
    if (h < 160) tagsToSelect.push('#150_160cm');
    else if (h < 170) tagsToSelect.push('#160_170cm');
    else if (h < 180) tagsToSelect.push('#170_180cm');
    else if (h < 190) tagsToSelect.push('#180_190cm');
    else tagsToSelect.push('#190_200cm');
  }

  const catalogClassSet = new Set([
    'гравел',
    'шоссер',
    'эндуранс',
    'гоночныйэндуранс',
    'аэрошоссер',
    'кроссач',
    'туринг'
  ]);
  const pickedClasses = [];
  for (const bt of profile.bike_types || []) {
    const clean = String(bt || '').trim().toLowerCase().replace(/^#/, '');
    if (catalogClassSet.has(clean)) {
      const tag = `#${clean}`;
      if (!pickedClasses.includes(tag)) pickedClasses.push(tag);
    }
  }
  if (
    pickedClasses.length === 0 &&
    (profile.tasks || []).some(t => ['bikepacking', 'байкпакинг'].includes(String(t).toLowerCase()))
  ) {
    pickedClasses.push('#гравел', '#туринг');
  }
  tagsToSelect.push(...pickedClasses);

  const bMax = Number(profile.budget_max);
  if (bMax > 0) {
    if (bMax <= 150000) tagsToSelect.push('#0_150к');
    else if (bMax <= 250000) tagsToSelect.push('#150_250к');
    else if (bMax <= 400000) tagsToSelect.push('#250_400к');
    else if (bMax <= 600000) tagsToSelect.push('#400_600к');
  }

  if (profile.only_electronic) {
    tagsToSelect.push('#электро');
  }

  applyProgrammaticCatalogFilters(tagsToSelect);
}

// === КЛИЕНТСКИЙ МАТЧИНГ ПРОФИЛЯ ПО КАТАЛОГУ products.json (ИЗ НАЛИЧИЯ) ===

const ELECTRONIC_MATCH_RE = /(?:#электро|\b(?:di2|axs|etap|eps|wheeltop|eds|l-?twoo\s*e(?:rx|gr)|erx|egr|электро(?:нн\w*)?|electronic)\b)/i;
const NON_CARBON_MATCH_RE = /\b(?:алюмин\w*|аллюмин\w*|alloy|alumin\w*|aluxx|smartform|caad|хромол\w*|cr-?mo|chromoly|сталь\w*|steel|титан\w*|titanium)\b/i;
const CARBON_MATCH_RE = /\b(?:карбон\w*|carbon|composite|oclv|fact\s*\d+r?|toray\w*|t700|t800|t1000|t1100|hmf|hmx|cf\s*slx?|cfr)\b/i;
const TOURING_MATCH_RE = /\b(?:туринг\w*|touring|байкпакинг\w*|bikepack\w*|disc\s*trucker|kona\s*sutra|hobootleg|bridge\s*club|four\s*corners)\b/i;

function extractCatalogItemMeta(post) {
  const title = String(post?.title || '');
  const rawText = String(post?.rawText || '');
  const tagsLower = (post?.tags || []).map(t => String(t).toLowerCase());
  const rawLower = rawText.toLowerCase();
  const combined = `${title}\n${rawText}`;

  let cat = String(post?.category || 'bikes').toLowerCase();
  const isReview = tagsLower.some(t => t.includes('отзыв')) || rawLower.includes('#отзыв');
  const isGuide =
    tagsLower.some(t => t.includes('полезное') || t.includes('гайд')) ||
    rawLower.includes('#полезное') ||
    rawLower.includes('#гайд');
  if (isReview) cat = 'reviews';
  else if (isGuide) cat = 'guides';
  else if (cat === 'reviews' || cat === 'guides') cat = 'bikes';

  const inStock =
    tagsLower.includes('#вналичии') ||
    (rawLower.includes('в наличии') && !tagsLower.includes('#подзаказ') && !tagsLower.includes('#подвыкуп'));

  let heightMin = null;
  let heightMax = null;
  const hMatch = combined.match(/(?:на\s+рост:?|рост:?)\s*(\d{3})\s*[-–—]\s*(\d{3})/i);
  if (hMatch) {
    const lo = parseInt(hMatch[1], 10);
    const hi = parseInt(hMatch[2], 10);
    heightMin = Math.min(lo, hi);
    heightMax = Math.max(lo, hi);
  } else {
    const ranges = [];
    for (const tag of tagsLower) {
      const bm = tag.match(/^#(\d{3})_(\d{3})cm$/);
      if (bm) ranges.push([parseInt(bm[1], 10), parseInt(bm[2], 10)]);
    }
    if (ranges.length > 0) {
      heightMin = Math.min(...ranges.map(r => r[0]));
      heightMax = Math.max(...ranges.map(r => r[1]));
    }
  }

  let priceRub = null;
  const priceField = String(post?.price || '');
  if (priceField && !priceField.toLowerCase().includes('запрос')) {
    const digits = priceField.replace(/[^\d]/g, '');
    if (digits) {
      const val = parseInt(digits, 10);
      if (val >= 10000 && val <= 10000000) priceRub = val;
    }
  }
  if (priceRub === null) {
    const pLine = rawText.match(/💰\s*Цена:\s*(\d{1,3}(?:[\s\u00a0.]\d{3})+|\d{5,7})/i);
    if (pLine) {
      const digits = pLine[1].replace(/[^\d]/g, '');
      if (digits) priceRub = parseInt(digits, 10);
    }
  }

  const bikeTypes = new Set();
  for (const tag of tagsLower) {
    if (CLASS_TAGS.has(tag)) bikeTypes.add(tag.slice(1));
  }
  if (TOURING_MATCH_RE.test(combined)) bikeTypes.add('туринг');
  if (bikeTypes.size === 0) {
    const titleLower = title.toLowerCase();
    if (titleLower.includes('гравел') || titleLower.includes('гравий')) bikeTypes.add('гравел');
    else if (titleLower.includes('аэро')) bikeTypes.add('аэрошоссер');
    else if (titleLower.includes('гоночный') && titleLower.includes('эндуранс')) bikeTypes.add('гоночныйэндуранс');
    else if (titleLower.includes('эндуранс') || titleLower.includes('эндюранс')) bikeTypes.add('эндуранс');
    else if (titleLower.includes('кросс') || titleLower.includes('циклокросс')) bikeTypes.add('кроссач');
    else if (titleLower.includes('шосс')) bikeTypes.add('шоссер');
  }

  const isElectronic = ELECTRONIC_MATCH_RE.test(`${rawText} ${tagsLower.join(' ')}`);

  const frameMatch = rawText.match(/[–—-]\s*фреймсет:\s*([^\n;]+)/i);
  const frameText = `${title} ${frameMatch ? frameMatch[1] : ''}`.replace(
    /карбонов\w*\s+вилк\w*|carbon\s+fork/gi,
    ' '
  );
  let isCarbon = false;
  if (NON_CARBON_MATCH_RE.test(frameText)) {
    isCarbon = false;
  } else if (CARBON_MATCH_RE.test(frameText) || tagsLower.includes('#карбон') || tagsLower.includes('#carbon')) {
    isCarbon = true;
  }

  return {
    category: cat,
    inStock,
    heightMin,
    heightMax,
    priceRub,
    bikeTypes,
    isElectronic,
    isCarbon
  };
}

function matchCatalogPostToProfile(post, profile) {
  if (!post || !profile) return false;
  const meta = extractCatalogItemMeta(post);
  if (meta.category !== 'bikes' || !meta.inStock) return false;

  // 1. Рост (±2 см)
  const userHeight = profile.height_cm != null ? Number(profile.height_cm) : null;
  if (userHeight && (meta.heightMin !== null || meta.heightMax !== null)) {
    if (meta.heightMin !== null && meta.heightMax !== null) {
      if (userHeight < meta.heightMin - 2 || userHeight > meta.heightMax + 2) return false;
    } else if (meta.heightMin !== null && userHeight < meta.heightMin - 2) {
      return false;
    } else if (meta.heightMax !== null && userHeight > meta.heightMax + 2) {
      return false;
    }
  }

  // 2. Классы и задачи (байкпакинг -> гравел/туринг)
  const allowedTypes = new Set();
  for (const bt of profile.bike_types || []) {
    const clean = String(bt || '').trim().toLowerCase().replace(/^#/, '');
    if (clean) allowedTypes.add(clean);
  }
  const hasBikepacking = (profile.tasks || []).some(t =>
    ['bikepacking', 'байкпакинг'].includes(String(t || '').trim().toLowerCase())
  );
  if (hasBikepacking) {
    allowedTypes.add('гравел');
    allowedTypes.add('туринг');
  }
  if (allowedTypes.size > 0) {
    let classMatched = false;
    for (const pt of meta.bikeTypes) {
      if (allowedTypes.has(pt)) {
        classMatched = true;
        break;
      }
    }
    if (!classMatched) return false;
  }

  // 3. Бюджет (+10% люфт, точная целочисленная проверка)
  const budgetMax = profile.budget_max != null ? Number(profile.budget_max) : null;
  if (budgetMax && budgetMax > 0) {
    if (meta.priceRub === null) return false;
    if (meta.priceRub * 100 > budgetMax * 110) return false;
  }

  // 4. Флаги карбон / электроника
  if (profile.only_carbon && !meta.isCarbon) return false;
  if (profile.only_electronic && !meta.isElectronic) return false;

  return true;
}

function findMatchingInStockBikes(profile, postsArg) {
  const source = Array.isArray(postsArg) ? postsArg : (postsData || []);
  return source.filter(post => matchCatalogPostToProfile(post, profile));
}

function countMatchingInStockBikes(profile, postsArg) {
  return findMatchingInStockBikes(profile, postsArg).length;
}

// Переключение главных категорий
function setCategory(cat) {
  currentCategory = cat;

  if (cat === 'winspace') {
    if (typeof window.openWinspaceCatalog === 'function') {
      window.openWinspaceCatalog('complete', 'all');
    } else {
      console.error('Функция openWinspaceCatalog не найдена!');
    }
    return;
  }

  selectedTags.clear();
  syncFilterPillsUI();

  document.querySelectorAll('.tab-btn').forEach(btn => {
    btn.classList.remove('active');
    const onclickAttr = btn.getAttribute('onclick') || '';
    const dataCat = btn.getAttribute('data-cat') || '';
    if (dataCat === cat || onclickAttr.includes(`'${cat}'`)) {
      btn.classList.add('active');
    }
  });

  const topBannersDiv = document.getElementById('bikes-top-banners');
  if (topBannersDiv && topBannersDiv.style) {
    topBannersDiv.style.display = (cat === 'bikes') ? 'block' : 'none';
  }

  const filtersDiv = document.getElementById('filters');
  if (filtersDiv && filtersDiv.style) {
    filtersDiv.style.display = (cat === 'bikes') ? 'block' : 'none';
  }

  const calcDiv = document.getElementById('size-calculator');
  const fititiDiv = document.getElementById('fititi-card');
  const cabinetDiv = document.getElementById('cabinet-section');
  const catalogDiv = document.getElementById('catalog');

  if (cat === 'cabinet') {
    if (calcDiv && calcDiv.style) calcDiv.style.display = 'none';
    if (fititiDiv && fititiDiv.style) fititiDiv.style.display = 'none';
    if (catalogDiv && catalogDiv.style) catalogDiv.style.display = 'none';
    if (cabinetDiv && cabinetDiv.style) cabinetDiv.style.display = 'flex';
    loadCabinetProfile();
    return;
  }

  if (cabinetDiv && cabinetDiv.style) cabinetDiv.style.display = 'none';
  if (catalogDiv && catalogDiv.style) catalogDiv.style.display = 'grid';

  if (cat === 'guides') {
    if (calcDiv) {
      calcDiv.style.display = 'block';
      if (typeof window.updateCalc === 'function') window.updateCalc();
    }
    if (fititiDiv) fititiDiv.style.display = 'block';
  } else {
    if (calcDiv) calcDiv.style.display = 'none';
    if (fititiDiv) fititiDiv.style.display = 'none';
  }

  renderCatalog();
}

// Переключение фильтра-тега (single-select по группам, до 2 диапазонов FIFO по росту)
function toggleTag(el, tag) {
  const group = getFilterGroup(tag, el);
  applyTagSelection(selectedTags, tag, group);
  syncFilterPillsUI();
  renderCatalog();
}

// Загрузка products.json с турбо-кэшированием (Stale-While-Revalidate)
async function loadProducts() {
  const catalogEl = document.getElementById('catalog');
  const CACHE_KEY = 'lrl_catalog_cache_v1';
  const startParam = getStartParam();

  // Мгновенно обрабатываем параметры запуска (например, ?startapp=filter, kits, parts, cabinet, reviews)
  handleStartParamNavigation(startParam);

  // 1. МГНОВЕННЫЙ СТАРТ: если есть кэш — отрисовываем за 0 мс без спиннера
  try {
    const cachedRaw = localStorage.getItem(CACHE_KEY);
    if (cachedRaw) {
      const cachedData = JSON.parse(cachedRaw);
      if (Array.isArray(cachedData) && cachedData.length > 0) {
        postsData = cachedData;
        window.postsData = postsData;
        renderCatalog();

        // Если перешли по диплинку товара — сразу прыгаем к карточке
        if (startParam && startParam.startsWith('bike_')) {
          handleBikeDeepLink(startParam);
        }
      }
    }
  } catch (cacheErr) {
    console.warn('Ошибка чтения кэша:', cacheErr);
  }

  // 2. ФОНОВОЕ ОБНОВЛЕНИЕ: тихо запрашиваем свежие данные из сети
  try {
    const response = await fetch('./products.json?v=' + Date.now());
    if (!response.ok) throw new Error('products.json not found');

    const freshData = await response.json();
    const freshRaw = JSON.stringify(freshData);
    let cachedRaw = null;
    try {
      cachedRaw = localStorage.getItem(CACHE_KEY);
    } catch (e) {}

    // Если данные изменились или кэша ещё не было — обновляем память и интерфейс
    if (freshRaw !== cachedRaw || !postsData || postsData.length === 0) {
      postsData = freshData;
      window.postsData = postsData;
      try {
        localStorage.setItem(CACHE_KEY, freshRaw);
      } catch (e) {}

      if (startParam && startParam.startsWith('bike_') && !hasHandledDeepLink) {
        renderCatalog();
        handleBikeDeepLink(startParam);
      } else if (!hasHandledDeepLink && handleStartParamNavigation(startParam)) {
        // Навигация по startParam сама вызвала setCategory/renderCatalog
      } else {
        renderCatalog();
      }
    }
  } catch (err) {
    console.error('Ошибка фонового обновления:', err);
    if (!postsData || postsData.length === 0) {
      if (catalogEl) {
        catalogEl.innerHTML = '<div class="status-msg">⚠️ Ошибка загрузки базы товаров. Проверьте соединение.</div>';
      }
    }
  }
}

// Отрисовка каталога
function renderCatalog() {
  const catalogEl = document.getElementById('catalog');
  if (!catalogEl) return;

  if (currentCategory === 'cabinet') return;

  if (!postsData || postsData.length === 0) {
    catalogEl.innerHTML = '<div class="status-msg">⏳ Загрузка базы товаров...</div>';
    return;
  }

  const filtered = filterPosts(postsData, currentCategory, selectedTags);

  if (filtered.length === 0) {
    catalogEl.innerHTML = '<div class="status-msg">🚴‍♂️ Ничего не найдено по выбранным фильтрам</div>';
    return;
  }

  catalogEl.innerHTML = filtered.map(post => {
    const titleText = post.title || 'Товар LifeRideLife';
    const imgUrl = post.imgUrl || fallbackImg;
    
    // В отзывах убираем плашку наличия и надпись "По запросу"
    let footerHtml = '';
    if (currentCategory === 'reviews') {
      const hasRealPrice = post.price && post.price !== 'По запросу';
      if (hasRealPrice) {
        footerHtml = `
          <div class="card-footer">
            <div class="card-price">${post.price}</div>
          </div>
        `;
      }
    } else {
      footerHtml = `
        <div class="card-footer">
          <div class="card-price">${post.price || 'По запросу'}</div>
          <div class="badge">🟢 В наличии</div>
        </div>
      `;
    }

    return `
      <div class="card" id="bike-${post.id}">
        <img
          src="${imgUrl}" 
          class="card-img" 
          alt="${titleText}" 
          loading="lazy"
          onerror="this.onerror=null; this.src='${fallbackImg}';"
        >
        <div class="card-body">
          <div class="card-title">${titleText}</div>
          <div class="card-tags">${post.originalTagsText || ''}</div>
          ${footerHtml}
          <div class="card-actions" style="display: flex; gap: 4px; align-items: center; margin-top: 8px;">
            <a href="${post.postUrl || 'https://t.me/LifeRideLife'}" target="_blank" class="btn btn-secondary" style="flex: 1; text-align: center; padding: 8px 2px; font-size: 11px;">📖 Пост</a>
            <a href="https://t.me/Piti4?text=${encodeURIComponent('Здравствуйте! Интересует: ' + titleText + '\n' + (post.postUrl || ''))}" target="_blank" class="btn btn-primary" style="flex: 1; text-align: center; padding: 8px 2px; font-size: 11px;">💬 Обсудить</a>
            <button onclick="shareBike('${post.id || post.title}', '${titleText.replace(/'/g, "\\'")}', '${post.price || 'По запросу'}')" class="btn" style="flex: 1; padding: 8px 2px; background: rgba(255,255,255,0.12); border: 1px solid rgba(255,255,255,0.2); border-radius: 8px; color: #fff; cursor: pointer; font-size: 11px; text-align: center;">🔗 Отправить</button>
          </div>
        </div>
      </div>
    `;
  }).join('');
}

// ЭКСПОРТ В ГЛОБАЛЬНУЮ ОБЛАСТЬ ВИДИМОСТИ WINDOW ДЛЯ HTML ONCLICK
window.LRL_API_BASE_URL = LRL_API_BASE_URL;
window.postsData = postsData;
window.selectedTags = selectedTags;
window.currentBikeType = currentBikeType;
window.shareBike = shareBike;
window.handleBikeDeepLink = handleBikeDeepLink;
window.openExternalLink = openExternalLink;
window.setCategory = setCategory;
window.toggleTag = toggleTag;
window.loadProducts = loadProducts;
window.renderCatalog = renderCatalog;
window.getFilterGroup = getFilterGroup;
window.applyTagSelection = applyTagSelection;
window.filterPosts = filterPosts;
window.getStartParam = getStartParam;
window.handleStartParamNavigation = handleStartParamNavigation;
window.getTelegramInitData = getTelegramInitData;
window.lrlApiFetch = lrlApiFetch;
window.loadCabinetProfile = loadCabinetProfile;
window.renderCabinetView = renderCabinetView;
window.toggleCabinetRadar = toggleCabinetRadar;
window.updateCabinetProfileFromSave = updateCabinetProfileFromSave;
window.openQuizFromCabinet = openQuizFromCabinet;
window.applyCabinetProfileToCatalog = applyCabinetProfileToCatalog;
window.applyProgrammaticCatalogFilters = applyProgrammaticCatalogFilters;
window.countCatalogBikesForTags = countCatalogBikesForTags;
window.syncFilterPillsUI = syncFilterPillsUI;
window.extractCatalogItemMeta = extractCatalogItemMeta;
window.matchCatalogPostToProfile = matchCatalogPostToProfile;
window.findMatchingInStockBikes = findMatchingInStockBikes;
window.countMatchingInStockBikes = countMatchingInStockBikes;

// Надежный запуск: если DOM уже готов — стартуем сразу, если нет — ждем DOMContentLoaded
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', loadProducts);
} else {
  loadProducts();
}
