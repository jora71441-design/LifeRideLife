/**
 * Юнит-тесты для фронтенда Mini App (js/app.js + index.html):
 * - переход по startapp=filter (Telegram.WebApp.initDataUnsafe.start_param и ?startapp=filter);
 * - одиночный выбор (single-select + снятие повторным кликом) для 5 групп фильтров;
 * - выбор до 2 диапазонов роста по FIFO;
 * - логика ИЛИ внутри роста и И между разными группами фильтров.
 */

import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import vm from 'node:vm';

const repoRoot = path.resolve(import.meta.dirname, '..');
const appJsCode = fs.readFileSync(path.join(repoRoot, 'js', 'app.js'), 'utf8');
const indexHtml = fs.readFileSync(path.join(repoRoot, 'index.html'), 'utf8');

function createClassList(initial = []) {
  const classes = new Set(initial);
  return {
    add: (...names) => names.forEach(n => classes.add(n)),
    remove: (...names) => names.forEach(n => classes.delete(n)),
    contains: name => classes.has(name),
    toArray: () => Array.from(classes)
  };
}

function createMockAppEnv({ startParam = '', search = '' } = {}) {
  const scrollCalls = [];
  const timers = [];

  const groups = {
    budget: ['#0_150к', '#150_250к', '#250_400к', '#400_600к'],
    availability: ['#вналичии', '#подвыкуп', '#подзаказ'],
    height: ['#150_160cm', '#160_170cm', '#170_180cm', '#180_190cm', '#190_200cm'],
    class: ['#гравел', '#шоссер', '#эндуранс', '#гоночныйэндуранс', '#аэрошоссер', '#кроссач'],
    brand: ['#giant', '#canyon', '#trek', '#bmc'],
    drivetrain: ['#shimano', '#sram', '#электро']
  };

  const pills = [];
  const pillByTag = new Map();

  for (const [groupName, tags] of Object.entries(groups)) {
    const groupEl = {
      getAttribute: attr => (attr === 'data-filter-group' ? groupName : null)
    };
    for (const tag of tags) {
      const pill = {
        tag,
        classList: createClassList(),
        getAttribute: attr => (attr === 'onclick' ? `toggleTag(this, '${tag}')` : null),
        closest: sel => (sel === '.filter-group' ? groupEl : null)
      };
      pills.push(pill);
      pillByTag.set(tag, pill);
    }
  }

  const tabBtns = ['bikes', 'upgrade_kits', 'components', 'guides', 'reviews'].map(cat => ({
    cat,
    classList: createClassList(cat === 'guides' ? ['active'] : []),
    getAttribute: attr => (attr === 'onclick' ? `setCategory('${cat}')` : null)
  }));

  const filtersEl = {
    style: { display: 'none' },
    scrollIntoView: opts => scrollCalls.push({ id: 'filters', opts })
  };
  const calcEl = {
    style: { display: 'none' },
    scrollIntoView: opts => scrollCalls.push({ id: 'size-calculator', opts })
  };
  const fititiEl = { style: { display: 'none' } };
  const catalogEl = { innerHTML: '' };

  const elements = {
    filters: filtersEl,
    'size-calculator': calcEl,
    'fititi-card': fititiEl,
    catalog: catalogEl
  };

  const document = {
    readyState: 'loading',
    addEventListener: () => {},
    getElementById: id => elements[id] || null,
    querySelectorAll: selector => {
      if (selector === '.tag-pill') return pills;
      if (selector === '.tab-btn') return tabBtns;
      return [];
    }
  };

  const windowObj = {
    Telegram: startParam
      ? {
          WebApp: {
            initDataUnsafe: { start_param: startParam },
            ready: () => {},
            expand: () => {}
          }
        }
      : undefined,
    location: { search }
  };

  const context = {
    window: windowObj,
    document,
    console,
    URLSearchParams,
    Set,
    Map,
    Array,
    localStorage: { getItem: () => null, setItem: () => {} },
    fetch: async () => ({ ok: true, json: async () => [] }),
    setTimeout: (fn, delay) => {
      timers.push({ fn, delay });
      return timers.length;
    }
  };

  vm.runInNewContext(appJsCode, context, { filename: 'js/app.js' });

  return {
    window: windowObj,
    pillByTag,
    pills,
    tabBtns,
    filtersEl,
    scrollCalls,
    flushTimers: () => {
      while (timers.length) {
        const next = timers.shift();
        next.fn();
      }
    }
  };
}

test('index.html has data-filter-group on all 6 filter groups', () => {
  for (const group of ['budget', 'availability', 'height', 'class', 'brand', 'drivetrain']) {
    assert.ok(
      indexHtml.includes(`data-filter-group="${group}"`),
      `Missing data-filter-group="${group}" in index.html`
    );
  }
});

test('start_param=filter activates Bikes tab and smoothly scrolls to #filters', async () => {
  const env = createMockAppEnv({ startParam: 'filter' });
  await env.window.loadProducts();
  env.flushTimers();

  const bikesTab = env.tabBtns.find(b => b.cat === 'bikes');
  const guidesTab = env.tabBtns.find(b => b.cat === 'guides');
  assert.equal(bikesTab.classList.contains('active'), true);
  assert.equal(guidesTab.classList.contains('active'), false);
  assert.equal(env.filtersEl.style.display, 'block');
  assert.equal(env.scrollCalls.length, 1);
  assert.equal(env.scrollCalls[0].id, 'filters');
  assert.equal(env.scrollCalls[0].opts.behavior, 'smooth');
  assert.equal(env.scrollCalls[0].opts.block, 'start');
});

test('URL query ?startapp=filter fallback activates Bikes tab and scrolls to #filters', async () => {
  const env = createMockAppEnv({ startParam: '', search: '?startapp=filter' });
  assert.equal(env.window.getStartParam(), 'filter');

  await env.window.loadProducts();
  env.flushTimers();

  assert.equal(env.filtersEl.style.display, 'block');
  assert.equal(env.scrollCalls.length, 1);
  assert.equal(env.scrollCalls[0].id, 'filters');
  assert.equal(env.scrollCalls[0].opts.behavior, 'smooth');
});

test('single-select groups replace previous choice and toggle off on second click', () => {
  const env = createMockAppEnv();
  const singleGroupPairs = [
    ['#0_150к', '#150_250к'],
    ['#вналичии', '#подзаказ'],
    ['#гравел', '#шоссер'],
    ['#giant', '#canyon'],
    ['#shimano', '#электро']
  ];

  for (const [first, second] of singleGroupPairs) {
    env.window.toggleTag(env.pillByTag.get(first), first);
    assert.equal(env.window.selectedTags.has(first), true);
    assert.equal(env.pillByTag.get(first).classList.contains('active'), true);

    env.window.toggleTag(env.pillByTag.get(second), second);
    assert.equal(env.window.selectedTags.has(first), false, `${first} should be deselected`);
    assert.equal(env.window.selectedTags.has(second), true, `${second} should be selected`);
    assert.equal(env.pillByTag.get(first).classList.contains('active'), false);
    assert.equal(env.pillByTag.get(second).classList.contains('active'), true);

    // Повторный клик снимает выбор
    env.window.toggleTag(env.pillByTag.get(second), second);
    assert.equal(env.window.selectedTags.has(second), false);
    assert.equal(env.pillByTag.get(second).classList.contains('active'), false);
  }
});

test('height group allows up to 2 ranges with FIFO replacement and toggle-off', () => {
  const env = createMockAppEnv();
  const toggle = tag => env.window.toggleTag(env.pillByTag.get(tag), tag);

  toggle('#160_170cm');
  assert.deepEqual(Array.from(env.window.selectedTags), ['#160_170cm']);

  toggle('#170_180cm');
  assert.deepEqual(Array.from(env.window.selectedTags), ['#160_170cm', '#170_180cm']);
  assert.equal(env.pillByTag.get('#160_170cm').classList.contains('active'), true);
  assert.equal(env.pillByTag.get('#170_180cm').classList.contains('active'), true);

  // 3-й диапазон вытесняет самый первый выбранный (#160_170cm) по FIFO
  toggle('#180_190cm');
  assert.deepEqual(Array.from(env.window.selectedTags), ['#170_180cm', '#180_190cm']);
  assert.equal(env.pillByTag.get('#160_170cm').classList.contains('active'), false);
  assert.equal(env.pillByTag.get('#170_180cm').classList.contains('active'), true);
  assert.equal(env.pillByTag.get('#180_190cm').classList.contains('active'), true);

  // Повторный клик по выбранному диапазону снимает его
  toggle('#170_180cm');
  assert.deepEqual(Array.from(env.window.selectedTags), ['#180_190cm']);
  assert.equal(env.pillByTag.get('#170_180cm').classList.contains('active'), false);

  // Добавляем второй и затем третий — вытесняется #180_190cm
  toggle('#150_160cm');
  toggle('#190_200cm');
  assert.deepEqual(Array.from(env.window.selectedTags), ['#150_160cm', '#190_200cm']);
  assert.equal(env.pillByTag.get('#180_190cm').classList.contains('active'), false);
});

test('filtering uses OR within height group and AND across different groups (including Cyrillic k tags)', () => {
  const env = createMockAppEnv();
  const samplePosts = [
    {
      id: 1,
      category: 'bikes',
      tags: ['#150_250k', '#подзаказ', '#160_170cm', '#кроссач', '#giant', '#электро'],
      rawText: 'Giant TCX #150_250к #подзаказ #160_170cm #кроссач #giant #электро'
    },
    {
      id: 2,
      category: 'bikes',
      tags: ['#150_250k', '#подзаказ', '#170_180cm', '#кроссач', '#canyon', '#электро'],
      rawText: 'Canyon Inflite #150_250к #подзаказ #170_180cm #кроссач #canyon #электро'
    },
    {
      id: 3,
      category: 'bikes',
      tags: ['#150_250k', '#подзаказ', '#180_190cm', '#кроссач', '#giant', '#электро'],
      rawText: 'Giant TCX L #150_250к #подзаказ #180_190cm #кроссач #giant #электро'
    },
    {
      id: 4,
      category: 'bikes',
      tags: ['#250_400k', '#подзаказ', '#170_180cm', '#кроссач', '#giant', '#электро'],
      rawText: 'Дороже #250_400к #подзаказ #170_180cm #кроссач #giant #электро'
    }
  ];

  // ИЛИ внутри роста (#160_170cm ИЛИ #170_180cm) + И с бюджетом, наличием, классом и навеской
  const matched = env.window.filterPosts(samplePosts, 'bikes', [
    '#150_250к',
    '#подзаказ',
    '#160_170cm',
    '#170_180cm',
    '#кроссач',
    '#электро'
  ]);
  assert.deepEqual(
    matched.map(p => p.id),
    [1, 2]
  );

  // Добавляем марку #giant -> остаётся только байк 1 (И между группами)
  const matchedBrand = env.window.filterPosts(samplePosts, 'bikes', [
    '#150_250к',
    '#подзаказ',
    '#160_170cm',
    '#170_180cm',
    '#кроссач',
    '#электро',
    '#giant'
  ]);
  assert.deepEqual(
    matchedBrand.map(p => p.id),
    [1]
  );
});
