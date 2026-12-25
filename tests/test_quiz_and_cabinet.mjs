/**
 * Юнит-тесты для вкладки «👤 Кабинет» (js/app.js) и синхронизации формы подбора (js/quiz.js)
 * с профилем Вело-радара lrl_user_profiles.
 */

import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import vm from 'node:vm';

const repoRoot = path.resolve(import.meta.dirname, '..');
const appJsCode = fs.readFileSync(path.join(repoRoot, 'js', 'app.js'), 'utf8');
const quizJsCode = fs.readFileSync(path.join(repoRoot, 'js', 'quiz.js'), 'utf8');
const indexHtml = fs.readFileSync(path.join(repoRoot, 'index.html'), 'utf8');

const styleCss = fs.readFileSync(path.join(repoRoot, 'style.css'), 'utf8');

function createClassList(initial = []) {
  const classes = new Set(initial);
  return {
    add: (...names) => names.forEach(n => classes.add(n)),
    remove: (...names) => names.forEach(n => classes.delete(n)),
    contains: name => classes.has(name)
  };
}

function createEnv({
  initData = 'user=%7B%22id%22%3A777%7D&hash=abc',
  startParam = '',
  search = '',
  fetchImpl = null
} = {}) {
  const fetchCalls = [];
  const scrollCalls = [];
  const topBannersEl = { style: { display: 'block' } };
  const cabinetEl = { innerHTML: '', style: { display: 'none' } };
  const catalogEl = {
    innerHTML: '',
    style: { display: 'grid' },
    scrollIntoView: opts => scrollCalls.push({ id: 'catalog', opts })
  };
  const filtersEl = {
    style: { display: 'block' },
    scrollIntoView: opts => scrollCalls.push({ id: 'filters', opts })
  };
  const calcEl = { style: { display: 'none' } };
  const fititiEl = { style: { display: 'none' } };
  const quizContentEl = { innerHTML: '' };
  const quizProgressBarEl = { style: { width: '25%' } };
  const quizModalEl = { id: 'lrl-quiz-modal', style: { display: 'none' } };

  const tabBtns = ['bikes', 'upgrade_kits', 'components', 'cabinet', 'reviews'].map(cat => ({
    cat,
    classList: createClassList(cat === 'bikes' ? ['active'] : []),
    getAttribute: attr => (attr === 'data-cat' ? cat : (attr === 'onclick' ? `setCategory('${cat}')` : null))
  }));

  const pills = [
    '#вналичии',
    '#150_160cm',
    '#170_180cm',
    '#180_190cm',
    '#гравел',
    '#шоссер',
    '#аэрошоссер',
    '#эндуранс',
    '#гоночныйэндуранс',
    '#0_150к',
    '#150_250к',
    '#250_400к',
    '#400_600к',
    '#электро'
  ].map(tag => ({
    tag,
    classList: createClassList(),
    getAttribute: attr => (attr === 'onclick' ? `toggleTag(this, '${tag}')` : null)
  }));

  const elements = {
    'bikes-top-banners': topBannersEl,
    'cabinet-section': cabinetEl,
    catalog: catalogEl,
    filters: filtersEl,
    'size-calculator': calcEl,
    'fititi-card': fititiEl,
    'lrl-quiz-modal': quizModalEl,
    'quiz-content': quizContentEl,
    'quiz-progress-bar': quizProgressBarEl
  };

  const document = {
    readyState: 'loading',
    addEventListener: () => {},
    getElementById: id => elements[id] || null,
    createElement: () => ({ style: {}, innerHTML: '' }),
    body: { appendChild: () => {} },
    querySelectorAll: selector => {
      if (selector === '.tab-btn') return tabBtns;
      if (selector === '.tag-pill') return pills;
      return [];
    }
  };

  const windowObj = {
    Telegram: {
      WebApp: {
        initData,
        initDataUnsafe: startParam ? { start_param: startParam } : {},
        ready: () => {},
        expand: () => {}
      }
    },
    location: { search }
  };

  const defaultFetch = async (url, opts = {}) => {
    fetchCalls.push({ url, opts });
    if (fetchImpl) return fetchImpl(url, opts);
    if (String(url).startsWith('./products.json')) {
      return { ok: true, status: 200, json: async () => [] };
    }
    return { ok: true, status: 200, json: async () => ({ ok: true, exists: false, profile: null }) };
  };

  const context = {
    window: windowObj,
    document,
    console,
    URLSearchParams,
    Set,
    Map,
    Array,
    JSON,
    Number,
    Boolean,
    String,
    Object,
    Math,
    parseInt,
    encodeURIComponent,
    localStorage: { getItem: () => null, setItem: () => {} },
    fetch: defaultFetch,
    setTimeout: fn => { fn(); return 1; }
  };

  vm.runInNewContext(appJsCode, context, { filename: 'js/app.js' });
  vm.runInNewContext(quizJsCode, context, { filename: 'js/quiz.js' });

  return {
    window: windowObj,
    topBannersEl,
    cabinetEl,
    catalogEl,
    quizContentEl,
    tabBtns,
    pills,
    fetchCalls,
    scrollCalls
  };
}

test('index.html uses fixed bottom-nav with 5 tabs, #bikes-top-banners wrapper, and safe-area CSS', () => {
  assert.ok(!indexHtml.includes('<div class="tabs">'), 'Top .tabs row must be removed');
  assert.ok(indexHtml.includes('id="bikes-top-banners"'));
  assert.ok(indexHtml.includes('class="bottom-nav"'));
  for (const cat of ['bikes', 'upgrade_kits', 'components', 'cabinet', 'reviews']) {
    assert.ok(indexHtml.includes(`data-cat="${cat}"`), `Missing bottom tab ${cat}`);
  }
  assert.ok(indexHtml.includes('id="cabinet-section"'));
  assert.ok(styleCss.includes('position: fixed;'));
  assert.ok(styleCss.includes('env(safe-area-inset-bottom'));
  assert.ok(styleCss.includes('padding-bottom: calc('));
});

test('Top banners (#bikes-top-banners) show ONLY on Bikes tab and hide on all other tabs', () => {
  const env = createEnv();
  env.window.setCategory('bikes');
  assert.equal(env.topBannersEl.style.display, 'block');

  for (const otherCat of ['upgrade_kits', 'components', 'cabinet', 'reviews']) {
    env.window.setCategory(otherCat);
    assert.equal(
      env.topBannersEl.style.display,
      'none',
      `#bikes-top-banners must be hidden on ${otherCat}`
    );
  }

  env.window.setCategory('bikes');
  assert.equal(env.topBannersEl.style.display, 'block');
});

test('All startapp tab deep links (filter, kits, parts, cabinet, reviews) activate correct tabs', async () => {
  const cases = [
    { param: 'filter', expectedCat: 'bikes', expectScroll: true },
    { param: 'kits', expectedCat: 'upgrade_kits', expectScroll: false },
    { param: 'parts', expectedCat: 'components', expectScroll: false },
    { param: 'cabinet', expectedCat: 'cabinet', expectScroll: false },
    { param: 'reviews', expectedCat: 'reviews', expectScroll: false }
  ];

  for (const { param, expectedCat, expectScroll } of cases) {
    // 1. Через Telegram.WebApp.initDataUnsafe.start_param
    const envTg = createEnv({ startParam: param });
    await envTg.window.loadProducts();
    const activeTab = envTg.tabBtns.find(b => b.classList.contains('active'));
    assert.equal(activeTab?.cat, expectedCat, `start_param=${param} should activate ${expectedCat}`);
    assert.equal(
      envTg.topBannersEl.style.display,
      expectedCat === 'bikes' ? 'block' : 'none'
    );
    if (expectScroll) {
      assert.ok(envTg.scrollCalls.some(c => c.id === 'filters'));
    }

    // 2. Через URL query ?startapp=...
    const envUrl = createEnv({ startParam: '', search: `?startapp=${param}` });
    assert.equal(envUrl.window.getStartParam(), param);
    await envUrl.window.loadProducts();
    const activeUrlTab = envUrl.tabBtns.find(b => b.classList.contains('active'));
    assert.equal(activeUrlTab?.cat, expectedCat, `?startapp=${param} should activate ${expectedCat}`);
  }
});

test('Mini App API uses exact Render URL https://liferidelife-t03g.onrender.com and friendly fetch error text', async () => {
  const env = createEnv({
    fetchImpl: async () => {
      throw new TypeError('Failed to fetch');
    }
  });
  assert.equal(env.window.LRL_API_BASE_URL, 'https://liferidelife-t03g.onrender.com');

  await assert.rejects(
    () => env.window.lrlApiFetch('/api/profile'),
    err => {
      assert.ok(err.message.includes('Сервер просыпается'));
      return true;
    }
  );
  assert.equal(env.fetchCalls[0].url, 'https://liferidelife-t03g.onrender.com/api/profile');
});

test('mapQuizStateToProfile maps gravel + bikepacking + inseam + budget upper bound cleanly', () => {
  const env = createEnv();
  const mapped = env.window.mapQuizStateToProfile({
    height: 181,
    knowInseam: true,
    inseam: 84,
    surface: 'gravel',
    posture: 'comfort_endurance',
    tasks: { longDistance: true, fasterAsphalt: false, bikepacking: true },
    budget: '150_250k',
    onlyCarbon: false,
    onlyElectronic: false
  });

  assert.equal(mapped.height_cm, 181);
  assert.equal(mapped.inseam_cm, 84);
  assert.equal(mapped.surface, 'gravel');
  assert.equal(mapped.riding_style, 'comfort_endurance');
  assert.deepEqual(Array.from(mapped.bike_types), ['гравел', 'туринг']);
  assert.deepEqual(Array.from(mapped.tasks), ['bikepacking', 'long_distance']);
  assert.equal(mapped.budget_max, 250000);
  assert.equal(mapped.only_carbon, false);
  assert.equal(mapped.only_electronic, false);
});

test('mapQuizStateToProfile maps race road and sport endurance with correct budget bounds', () => {
  const env = createEnv();

  const raceRoad = env.window.mapQuizStateToProfile({
    height: 176,
    knowInseam: false,
    inseam: 80,
    surface: 'road',
    posture: 'race',
    tasks: { longDistance: false, fasterAsphalt: true, bikepacking: false },
    budget: '250_400k'
  });
  assert.equal(raceRoad.inseam_cm, null);
  assert.deepEqual(Array.from(raceRoad.bike_types), ['шоссер', 'аэрошоссер']);
  assert.deepEqual(Array.from(raceRoad.tasks), ['faster_asphalt']);
  assert.equal(raceRoad.budget_max, 400000);

  const sportEndurance = env.window.mapQuizStateToProfile({
    height: 170,
    knowInseam: false,
    surface: 'asphalt_gravel',
    posture: 'sport_endurance',
    tasks: { longDistance: false, fasterAsphalt: false, bikepacking: false },
    budget: '0_150k'
  });
  assert.deepEqual(Array.from(sportEndurance.bike_types), ['эндуранс', 'гоночныйэндуранс']);
  assert.equal(sportEndurance.budget_max, 150000);

  const comfortEndurance = env.window.mapQuizStateToProfile({
    height: 168,
    knowInseam: false,
    surface: 'road',
    posture: 'comfort_endurance',
    tasks: {},
    budget: '400_600k'
  });
  assert.deepEqual(Array.from(comfortEndurance.bike_types), ['эндуранс', 'гоночныйэндуранс']);
  assert.equal(comfortEndurance.budget_max, 600000);
});

test('Cabinet tab loads GET /api/profile, renders new Abhaz Band cert text + inseam, and toggles radar', async () => {
  const storedProfile = {
    telegram_id: 777,
    height_cm: 180,
    inseam_cm: 83,
    surface: 'gravel',
    riding_style: 'comfort_endurance',
    bike_types: ['гравел', 'туринг'],
    tasks: ['bikepacking'],
    budget_max: 250000,
    only_carbon: true,
    only_electronic: false,
    radar_active: true
  };

  const env = createEnv({
    fetchImpl: async (url, opts) => {
      if (url.endsWith('/api/profile') && opts.method === 'GET') {
        assert.ok(opts.headers['X-Telegram-Init-Data']);
        return {
          ok: true,
          status: 200,
          json: async () => ({ ok: true, exists: true, profile: storedProfile })
        };
      }
      if (url.endsWith('/api/profile/toggle') && opts.method === 'POST') {
        const body = JSON.parse(opts.body);
        storedProfile.radar_active = body.radar_active;
        return {
          ok: true,
          status: 200,
          json: async () => ({
            ok: true,
            exists: true,
            radar_active: storedProfile.radar_active,
            profile: storedProfile
          })
        };
      }
      return { ok: true, status: 200, json: async () => [] };
    }
  });

  env.window.setCategory('cabinet');
  await env.window.loadCabinetProfile(true);

  assert.equal(env.cabinetEl.style.display, 'flex');
  assert.equal(env.catalogEl.style.display, 'none');
  assert.equal(env.topBannersEl.style.display, 'none');
  assert.ok(env.cabinetEl.innerHTML.includes('🎁 Клубный сертификат Abhaz Band'));
  assert.ok(
    env.cabinetEl.innerHTML.includes(
      '🔒 Разблокируется при покупке велосипеда — даёт право скидок на кемпы и продукцию Abhaz Band, а также дружеских клубов и магазинов.'
    )
  );
  assert.ok(env.cabinetEl.innerHTML.includes('🟢 Активен'));
  assert.ok(env.cabinetEl.innerHTML.includes('180 см'));
  assert.ok(env.cabinetEl.innerHTML.includes('83 см'));
  assert.ok(env.cabinetEl.innerHTML.includes('🎒 Байкпакинг'));
  assert.ok(env.cabinetEl.innerHTML.includes('Только карбон'));

  await env.window.toggleCabinetRadar();
  assert.ok(env.cabinetEl.innerHTML.includes('⏸ На паузе'));
  assert.ok(env.cabinetEl.innerHTML.includes('▶️ Включить радар'));
});

test('Quiz Step 5 saves profile and shows smart in-stock count for N > 0 and N == 0', async () => {
  const sampleProducts = [
    {
      id: 101,
      category: 'bikes',
      title: 'Карбоновый гравел Canyon на рост 174-182 см',
      rawText: '🔥 В наличии. – фреймсет: карбон;',
      tags: ['#250_400k', '#вналичии', '#170_180cm', '#гравел'],
      price: '310 000 ₽'
    },
    {
      id: 102,
      category: 'bikes',
      title: 'Хромолевый туринг Surly Disc Trucker на рост 175-183 см',
      rawText: '🔥 В наличии. – фреймсет: хромоль;',
      tags: ['#250_400k', '#вналичии', '#170_180cm', '#туринг'],
      price: '270 000 ₽'
    },
    {
      id: 103,
      category: 'bikes',
      title: 'Карбоновый гравел Giant на рост 175-182 см (под заказ)',
      rawText: '🔥 Под заказ.',
      tags: ['#250_400k', '#подзаказ', '#170_180cm', '#гравел'],
      price: '280 000 ₽'
    },
    {
      id: 104,
      category: 'bikes',
      title: 'Карбоновый шоссер Giant на рост 175-182 см',
      rawText: '🔥 В наличии.',
      tags: ['#250_400k', '#вналичии', '#170_180cm', '#шоссер'],
      price: '290 000 ₽'
    }
  ];

  let postedBody = null;
  const env = createEnv({
    fetchImpl: async (url, opts) => {
      if (url.startsWith('./products.json')) {
        return { ok: true, status: 200, json: async () => sampleProducts };
      }
      if (url.endsWith('/api/profile') && opts.method === 'POST') {
        postedBody = JSON.parse(opts.body);
        return {
          ok: true,
          status: 200,
          json: async () => ({
            ok: true,
            exists: true,
            profile: { ...postedBody, telegram_id: 777, radar_active: true }
          })
        };
      }
      return { ok: true, status: 200, json: async () => ({ ok: true, exists: false, profile: null }) };
    }
  });

  await env.window.loadProducts();

  // Случай 1: N = 2 (байки 101 и 102 подходят; 103 под заказ, 104 шоссер)
  env.window.openQuiz();
  env.window.quizUpdateHeight(178);
  env.window.quizToggleInseam(true);
  env.window.quizUpdateInseam(82);
  env.window.quizSetField('surface', 'gravel');
  env.window.quizToggleTask('bikepacking', true);
  env.window.quizSetField('budget', '250_400k');
  env.window.quizFinish();

  assert.ok(env.quizContentEl.innerHTML.includes('🔔 Сохранить в Вело-радар'));
  await env.window.quizSaveToRadar();

  assert.ok(postedBody);
  assert.equal(postedBody.height_cm, 178);
  assert.equal(postedBody.inseam_cm, 82);
  assert.deepEqual(Array.from(postedBody.bike_types), ['гравел', 'туринг']);
  assert.deepEqual(Array.from(postedBody.tasks), ['bikepacking']);
  assert.equal(postedBody.budget_max, 400000);

  assert.ok(
    env.quizContentEl.innerHTML.includes(
      '✅ Сохранено! Прямо сейчас в наличии есть 2 подходящих вариантов — посмотри их ниже. Если не устроят, помощник пришлёт уведомление при поступлении новых байков под твои параметры.'
    )
  );
  assert.ok(env.quizContentEl.innerHTML.includes('🔍 Показать подходящие в наличии (2)'));
  assert.ok(env.cabinetEl.innerHTML.includes('178 см'));
  assert.ok(env.cabinetEl.innerHTML.includes('82 см'));

  // Случай 2: N = 0 (рост 150 см — ни один байк не подходит)
  env.window.openQuiz();
  env.window.quizUpdateHeight(150);
  env.window.quizSetField('surface', 'gravel');
  env.window.quizSetField('budget', '0_150k');
  env.window.quizFinish();
  await env.window.quizSaveToRadar();

  assert.ok(
    env.quizContentEl.innerHTML.includes(
      '✅ Сохранено! Прямо сейчас точных вариантов в наличии нет, но помощник пришлёт уведомление первым, как только поступит байк под твои параметры.'
    )
  );
  assert.ok(!env.quizContentEl.innerHTML.includes('в наличии (0)'));
});

test('Comfort Sport (#эндуранс + #гоночныйэндуранс): exact parity between quiz counter N and catalog output + manual single-select preserved', async () => {
  const catalogProducts = [
    {
      id: 201,
      category: 'bikes',
      title: 'Trek Domane SL 6 (только #эндуранс)',
      rawText: '🔥 В наличии.',
      tags: ['#150_250k', '#вналичии', '#170_180cm', '#эндуранс'],
      price: '195 000 ₽'
    },
    {
      id: 202,
      category: 'bikes',
      title: 'Giant Defy Advanced (только #гоночныйэндуранс)',
      rawText: '🔥 В наличии.',
      tags: ['#150_250k', '#вналичии', '#170_180cm', '#гоночныйэндуранс'],
      price: '215 000 ₽'
    },
    {
      id: 203,
      category: 'bikes',
      title: 'Canyon Endurace CF SL (оба тега)',
      rawText: '🔥 В наличии.',
      tags: ['#150_250k', '#вналичии', '#170_180cm', '#эндуранс', '#гоночныйэндуранс'],
      price: '230 000 ₽'
    },
    {
      id: 204,
      category: 'bikes',
      title: 'Под заказ — не должен считаться',
      rawText: '🔥 Под заказ.',
      tags: ['#150_250k', '#подзаказ', '#170_180cm', '#эндуранс'],
      price: '200 000 ₽'
    },
    {
      id: 205,
      category: 'bikes',
      title: 'Другой класс (#шоссер)',
      rawText: '🔥 В наличии.',
      tags: ['#150_250k', '#вналичии', '#170_180cm', '#шоссер'],
      price: '205 000 ₽'
    },
    {
      id: 206,
      category: 'bikes',
      title: 'Другой бюджет (#250_400k)',
      rawText: '🔥 В наличии.',
      tags: ['#250_400k', '#вналичии', '#170_180cm', '#гоночныйэндуранс'],
      price: '310 000 ₽'
    },
    {
      id: 207,
      category: 'bikes',
      title: 'Другая ростовка (#180_190cm)',
      rawText: '🔥 В наличии.',
      tags: ['#150_250k', '#вналичии', '#180_190cm', '#эндуранс'],
      price: '210 000 ₽'
    }
  ];

  let postedBody = null;
  const env = createEnv({
    fetchImpl: async (url, opts) => {
      if (url.startsWith('./products.json')) {
        return { ok: true, status: 200, json: async () => catalogProducts };
      }
      if (url.endsWith('/api/profile') && opts.method === 'POST') {
        postedBody = JSON.parse(opts.body);
        return {
          ok: true,
          status: 200,
          json: async () => ({
            ok: true,
            exists: true,
            profile: { ...postedBody, telegram_id: 777, radar_active: true }
          })
        };
      }
      return { ok: true, status: 200, json: async () => ({ ok: true, exists: false, profile: null }) };
    }
  });

  await env.window.loadProducts();

  // Выбираем «Комфортный спорт» на шоссе/all-road (рост 175 -> #170_180cm, бюджет 150-250к)
  env.window.openQuiz();
  env.window.quizUpdateHeight(175);
  env.window.quizSetField('surface', 'asphalt_gravel');
  env.window.quizSetField('posture', 'sport_endurance');
  env.window.quizSetField('budget', '150_250k');
  env.window.quizFinish();
  await env.window.quizSaveToRadar();

  // В Вело-радар передаются оба класса
  assert.deepEqual(Array.from(postedBody.bike_types), ['эндуранс', 'гоночныйэндуранс']);

  // Счётчик N = 3 (байки 201, 202, 203)
  assert.ok(env.quizContentEl.innerHTML.includes('в наличии есть 3 подходящих вариантов'));
  assert.ok(env.quizContentEl.innerHTML.includes('🔍 Показать подходящие в наличии (3)'));

  // Переходим в каталог по кнопке «🔍 Показать подходящие в наличии (3)»
  env.window.quizApplyFilters();

  // Подсвечены оба чипа классов одновременно
  const endurancePill = env.pills.find(p => p.tag === '#эндуранс');
  const raceEndurancePill = env.pills.find(p => p.tag === '#гоночныйэндуранс');
  const roadPill = env.pills.find(p => p.tag === '#шоссер');
  assert.equal(endurancePill.classList.contains('active'), true);
  assert.equal(raceEndurancePill.classList.contains('active'), true);
  assert.equal(roadPill.classList.contains('active'), false);

  // Количество карточек в выдаче каталога строго равно N (3: bike-201, bike-202, bike-203)
  const renderedCards = env.catalogEl.innerHTML.match(/id="bike-\d+"/g) || [];
  assert.equal(renderedCards.length, 3);
  assert.ok(env.catalogEl.innerHTML.includes('id="bike-201"'));
  assert.ok(env.catalogEl.innerHTML.includes('id="bike-202"'));
  assert.ok(env.catalogEl.innerHTML.includes('id="bike-203"'));

  // Ручной клик по чипу #шоссер по-прежнему работает как жёсткий single-select (сбрасывает оба прежних класса)
  env.window.toggleTag(roadPill, '#шоссер');
  assert.equal(roadPill.classList.contains('active'), true);
  assert.equal(endurancePill.classList.contains('active'), false);
  assert.equal(raceEndurancePill.classList.contains('active'), false);
  const roadCards = env.catalogEl.innerHTML.match(/id="bike-\d+"/g) || [];
  assert.equal(roadCards.length, 1);
  assert.ok(env.catalogEl.innerHTML.includes('id="bike-205"'));
});

