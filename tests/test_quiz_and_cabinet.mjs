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

function createEnv({ initData = 'user=%7B%22id%22%3A777%7D&hash=abc', fetchImpl = null } = {}) {
  const fetchCalls = [];
  const cabinetEl = { innerHTML: '', style: { display: 'none' } };
  const catalogEl = {
    innerHTML: '',
    style: { display: 'grid' },
    scrollIntoView: () => {}
  };
  const filtersEl = { style: { display: 'block' }, scrollIntoView: () => {} };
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
    '#170_180cm',
    '#180_190cm',
    '#гравел',
    '#шоссер',
    '#150_250к',
    '#250_400к',
    '#электро'
  ].map(tag => ({
    tag,
    classList: createClassList(),
    getAttribute: attr => (attr === 'onclick' ? `toggleTag(this, '${tag}')` : null)
  }));

  const elements = {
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
        initDataUnsafe: {},
        ready: () => {},
        expand: () => {}
      }
    },
    location: { search: '' }
  };

  const defaultFetch = async (url, opts = {}) => {
    fetchCalls.push({ url, opts });
    if (fetchImpl) return fetchImpl(url, opts);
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

  return { window: windowObj, cabinetEl, catalogEl, quizContentEl, tabBtns, pills, fetchCalls };
}

test('index.html uses fixed bottom-nav with 5 tabs and style.css accounts for safe-area-inset-bottom', () => {
  assert.ok(!indexHtml.includes('<div class="tabs">'), 'Top .tabs row must be removed');
  assert.ok(indexHtml.includes('class="bottom-nav"'));
  for (const cat of ['bikes', 'upgrade_kits', 'components', 'cabinet', 'reviews']) {
    assert.ok(indexHtml.includes(`data-cat="${cat}"`), `Missing bottom tab ${cat}`);
  }
  assert.ok(indexHtml.includes('id="cabinet-section"'));
  assert.ok(styleCss.includes('position: fixed;'));
  assert.ok(styleCss.includes('env(safe-area-inset-bottom'));
  assert.ok(styleCss.includes('padding-bottom: calc('));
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
  assert.deepEqual(Array.from(sportEndurance.bike_types), ['гоночныйэндуранс']);
  assert.equal(sportEndurance.budget_max, 150000);

  const comfortEndurance = env.window.mapQuizStateToProfile({
    height: 168,
    knowInseam: false,
    surface: 'road',
    posture: 'comfort_endurance',
    tasks: {},
    budget: '400_600k'
  });
  assert.deepEqual(Array.from(comfortEndurance.bike_types), ['эндуранс']);
  assert.equal(comfortEndurance.budget_max, 600000);
});

test('Cabinet tab loads GET /api/profile, renders Abhaz Band cert + inseam, and toggles radar', async () => {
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
  assert.ok(env.cabinetEl.innerHTML.includes('🎁 Клубный сертификат Abhaz Band'));
  assert.ok(env.cabinetEl.innerHTML.includes('🟢 Активен'));
  assert.ok(env.cabinetEl.innerHTML.includes('180 см'));
  assert.ok(env.cabinetEl.innerHTML.includes('83 см'));
  assert.ok(env.cabinetEl.innerHTML.includes('🎒 Байкпакинг'));
  assert.ok(env.cabinetEl.innerHTML.includes('Только карбон'));

  await env.window.toggleCabinetRadar();
  assert.ok(env.cabinetEl.innerHTML.includes('⏸ На паузе'));
  assert.ok(env.cabinetEl.innerHTML.includes('▶️ Включить радар'));
});

test('Quiz Step 5 saves profile to POST /api/profile and immediately syncs Cabinet state', async () => {
  let postedBody = null;
  const env = createEnv({
    fetchImpl: async (url, opts) => {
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
      '✅ Сохранено! Помощник пришлёт уведомление, как только появится подходящий байк'
    )
  );
  // Вкладка «Кабинет» сразу получила сохранённый профиль
  assert.ok(env.cabinetEl.innerHTML.includes('178 см'));
  assert.ok(env.cabinetEl.innerHTML.includes('82 см'));
});
