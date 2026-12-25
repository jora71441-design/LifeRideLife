// === МОДУЛЬ ЭКСПРЕСС-ПОДБОРА БАЙКА (QUIZ) LIFERIDELIFE ===

(function () {
  const BUDGET_UPPER_BOUNDS = {
    '0_150k': 150000,
    '150_250k': 250000,
    '250_400k': 400000,
    '400_600k': 600000,
    unlimited: null
  };

  let quizState = {
    step: 1,
    height: 175,
    knowInseam: false,
    inseam: 81,
    surface: 'asphalt_gravel', // 'road', 'asphalt_gravel', 'gravel_asphalt', 'gravel'
    posture: 'sport_endurance', // 'comfort_endurance', 'sport_endurance', 'race'
    tasks: {
      longDistance: false,
      fasterAsphalt: false,
      bikepacking: false
    },
    budget: '150_250k', // '0_150k', '150_250k', '250_400k', '400_600k'
    onlyCarbon: false,
    onlyElectronic: false,
    isSaving: false,
    saveStatus: null, // null | 'success' | 'error'
    saveMessage: '',
    matchedCount: null
  };

  // Расчет параметров геометрии, класса и бюджета
  function calculateFit(stateArg) {
    const state = stateArg || quizState;
    const h = parseInt(state.height, 10) || 175;
    const tasks = state.tasks || {};

    // 1. Определение размера рамы по росту
    let sizeTag = '#170_180cm';
    let sizeLabel = 'M (54)';
    if (h < 160) { sizeTag = '#150_160cm'; sizeLabel = 'XXS/XS (47–49)'; }
    else if (h < 170) { sizeTag = '#160_170cm'; sizeLabel = 'XS/S (50–52)'; }
    else if (h < 180) { sizeTag = '#170_180cm'; sizeLabel = 'S/M (53–55)'; }
    else if (h < 190) { sizeTag = '#180_190cm'; sizeLabel = 'L/XL (56–58)'; }
    else { sizeTag = '#190_200cm'; sizeLabel = 'XL/XXL (58–61)'; }

    // 2. Логика подбора классов рамы (синхронизировано с opencycle_pipeline.py и Mini App)
    let recommendedClass = 'Endurance Road';
    let classTag = '#эндуранс';
    let bikeTypes = ['эндуранс', 'гоночныйэндуранс'];

    if (state.surface === 'gravel') {
      if (tasks.bikepacking) {
        recommendedClass = 'Adventure / Touring Gravel';
        classTag = '#гравел';
        bikeTypes = ['гравел', 'туринг'];
      } else {
        recommendedClass = 'Gravel';
        classTag = '#гравел';
        bikeTypes = ['гравел'];
      }
    } else if (state.surface === 'gravel_asphalt') {
      if (state.posture === 'sport_endurance') {
        recommendedClass = 'Fast Gravel / Спорт-гравел';
      } else if (state.posture === 'race') {
        recommendedClass = 'Race Gravel';
      } else {
        recommendedClass = 'Comfort Gravel';
      }
      classTag = '#гравел';
      bikeTypes = tasks.bikepacking ? ['гравел', 'туринг'] : ['гравел'];
    } else if (state.surface === 'asphalt_gravel') {
      if (state.posture === 'race') {
        recommendedClass = 'Aero / Race Road';
        classTag = '#шоссер';
        bikeTypes = ['шоссер', 'аэрошоссер'];
      } else if (state.posture === 'sport_endurance') {
        recommendedClass = 'Спорт-эндюранс / All-Road';
        classTag = '#гоночныйэндуранс';
        bikeTypes = ['эндуранс', 'гоночныйэндуранс'];
      } else {
        recommendedClass = 'Endurance Road / All-Road';
        classTag = '#эндуранс';
        bikeTypes = ['эндуранс', 'гоночныйэндуранс'];
      }
    } else {
      if (state.posture === 'race') {
        recommendedClass = 'Aero / Race Road';
        classTag = '#шоссер';
        bikeTypes = ['шоссер', 'аэрошоссер'];
      } else if (state.posture === 'sport_endurance') {
        recommendedClass = 'Спорт-эндюранс';
        classTag = '#гоночныйэндуранс';
        bikeTypes = ['эндуранс', 'гоночныйэндуранс'];
      } else {
        recommendedClass = 'Endurance Road';
        classTag = '#эндуранс';
        bikeTypes = ['эндуранс', 'гоночныйэндуранс'];
      }
    }

    const classTags = bikeTypes.map(bt => (bt.startsWith('#') ? bt : `#${bt}`));

    // 3. Сопоставление тега бюджета каталога строго по хэштегам LifeRideLife
    let budgetTag = '#150_250к';
    if (state.budget === '0_150k') budgetTag = '#0_150к';
    else if (state.budget === '150_250k') budgetTag = '#150_250к';
    else if (state.budget === '250_400k') budgetTag = '#250_400к';
    else if (state.budget === '400_600k') budgetTag = '#400_600к';

    const budgetMax = Object.prototype.hasOwnProperty.call(BUDGET_UPPER_BOUNDS, state.budget)
      ? BUDGET_UPPER_BOUNDS[state.budget]
      : 250000;

    return { sizeTag, sizeLabel, recommendedClass, classTag, classTags, bikeTypes, budgetTag, budgetMax };
  }

  // Единый набор тегов каталога для подсчёта N и кнопки «Показать подходящие в наличии»
  function buildQuizCatalogTags(stateArg) {
    const fit = calculateFit(stateArg);
    return ['#вналичии', fit.sizeTag, ...fit.classTags, fit.budgetTag].filter(Boolean);
  }

  // Единый маппинг ответов формы подбора в поля таблицы lrl_user_profiles
  function mapQuizStateToProfile(stateArg) {
    const state = stateArg || quizState;
    const fit = calculateFit(state);
    const heightVal = parseInt(state.height, 10) || 175;
    const inseamVal = state.knowInseam ? (parseInt(state.inseam, 10) || null) : null;

    const tasksList = [];
    if (state.tasks?.bikepacking) tasksList.push('bikepacking');
    if (state.tasks?.longDistance) tasksList.push('long_distance');
    if (state.tasks?.fasterAsphalt) tasksList.push('faster_asphalt');

    return {
      height_cm: heightVal,
      inseam_cm: inseamVal,
      surface: state.surface || 'asphalt_gravel',
      riding_style: state.posture || 'sport_endurance',
      bike_types: fit.bikeTypes.slice(),
      tasks: tasksList,
      budget_max: fit.budgetMax,
      only_carbon: Boolean(state.onlyCarbon),
      only_electronic: Boolean(state.onlyElectronic)
    };
  }

  // Предзаполнение формы из сохранённого профиля lrl_user_profiles
  function prefillQuizFromProfile(profile) {
    if (!profile || typeof profile !== 'object') return;

    const h = parseInt(profile.height_cm, 10);
    if (h >= 140 && h <= 215) {
      quizState.height = Math.max(145, Math.min(205, h));
    }

    const inseam = parseInt(profile.inseam_cm, 10);
    if (inseam >= 50 && inseam <= 115) {
      quizState.knowInseam = true;
      quizState.inseam = Math.max(65, Math.min(100, inseam));
    } else {
      quizState.knowInseam = false;
    }

    const validSurfaces = ['road', 'asphalt_gravel', 'gravel_asphalt', 'gravel'];
    if (profile.surface && validSurfaces.includes(profile.surface)) {
      quizState.surface = profile.surface;
    } else if (Array.isArray(profile.bike_types)) {
      const typesLower = profile.bike_types.map(t => String(t).toLowerCase());
      if (typesLower.includes('гравел') || typesLower.includes('туринг')) {
        quizState.surface = 'gravel';
      } else if (typesLower.length > 0) {
        quizState.surface = 'road';
      }
    }

    const validPostures = ['comfort_endurance', 'sport_endurance', 'race'];
    if (profile.riding_style && validPostures.includes(profile.riding_style)) {
      quizState.posture = profile.riding_style;
    } else if (Array.isArray(profile.bike_types)) {
      const typesLower = profile.bike_types.map(t => String(t).toLowerCase());
      if (typesLower.includes('аэрошоссер') || typesLower.includes('шоссер')) {
        quizState.posture = 'race';
      } else if (typesLower.includes('гоночныйэндуранс')) {
        quizState.posture = 'sport_endurance';
      } else if (typesLower.includes('эндуранс')) {
        quizState.posture = 'comfort_endurance';
      }
    }

    const tasksLower = (profile.tasks || []).map(t => String(t).toLowerCase());
    quizState.tasks = {
      longDistance: tasksLower.includes('long_distance'),
      fasterAsphalt: tasksLower.includes('faster_asphalt'),
      bikepacking: tasksLower.includes('bikepacking') || tasksLower.includes('байкпакинг')
    };

    const bMax = profile.budget_max === null || profile.budget_max === undefined
      ? null
      : Number(profile.budget_max);
    if (bMax && bMax > 0) {
      if (bMax <= 150000) quizState.budget = '0_150k';
      else if (bMax <= 250000) quizState.budget = '150_250k';
      else if (bMax <= 400000) quizState.budget = '250_400k';
      else quizState.budget = '400_600k';
    } else if (bMax === null) {
      quizState.budget = '400_600k';
    }

    quizState.onlyCarbon = Boolean(profile.only_carbon);
    quizState.onlyElectronic = Boolean(profile.only_electronic);
  }

  // Создание модального окна в DOM
  function injectQuizModal() {
    if (document.getElementById('lrl-quiz-modal')) return;

    const modal = document.createElement('div');
    modal.id = 'lrl-quiz-modal';
    modal.className = 'quiz-modal-backdrop';
    modal.style.cssText = `
      display: none; position: fixed; inset: 0; z-index: 9999;
      background: rgba(10, 15, 20, 0.85); backdrop-filter: blur(8px);
      align-items: center; justify-content: center; padding: 16px;
    `;

    modal.innerHTML = `
      <div style="
        background: #18222d; border: 1px solid rgba(255,255,255,0.12);
        border-radius: 16px; width: 100%; max-width: 440px; max-height: 90vh;
        overflow-y: auto; color: #fff; padding: 22px 18px; box-shadow: 0 16px 36px rgba(0,0,0,0.5);
        font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
      ">
        <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px;">
          <div style="font-size: 16px; font-weight: 700; color: #24a1de;">🎯 Подбор байка под задачи</div>
          <button onclick="closeQuiz()" style="background: none; border: none; color: #aaa; font-size: 26px; cursor: pointer; line-height: 1;">&times;</button>
        </div>
        <div style="height: 4px; background: rgba(255,255,255,0.1); border-radius: 2px; margin-bottom: 18px; overflow: hidden;">
          <div id="quiz-progress-bar" style="width: 25%; height: 100%; background: #24a1de; transition: width 0.3s ease;"></div>
        </div>
        <div id="quiz-content"></div>
      </div>
    `;

    document.body.appendChild(modal);
  }

  function renderStep() {
    const container = document.getElementById('quiz-content');
    const bar = document.getElementById('quiz-progress-bar');
    if (!container || !bar) return;

    bar.style.width = Math.min(100, quizState.step * 25) + '%';

    if (quizState.step === 1) {
      container.innerHTML = `
        <div style="font-size: 14px; font-weight: 600; margin-bottom: 12px;">Шаг 1 из 4: Твой рост и параметры</div>
        
        <div style="margin-bottom: 16px;">
          <label style="font-size: 13px; color: #8fa3b4;">Рост: <strong id="quiz-height-val" style="color: #fff; font-size: 16px;">${quizState.height}</strong> см</label>
          <input type="range" min="145" max="205" value="${quizState.height}" style="width: 100%; accent-color: #24a1de; margin-top: 8px;" oninput="quizUpdateHeight(this.value)">
        </div>

        <div style="margin-bottom: 16px; background: rgba(255,255,255,0.04); padding: 12px; border-radius: 10px;">
          <label style="display: flex; align-items: center; gap: 8px; font-size: 13px; cursor: pointer;">
            <input type="checkbox" ${quizState.knowInseam ? 'checked' : ''} onchange="quizToggleInseam(this.checked)" style="accent-color: #24a1de;">
            <span>Знаю внутреннюю длину ноги (инсим)</span>
          </label>
          <div id="quiz-inseam-wrap" style="display: ${quizState.knowInseam ? 'block' : 'none'}; margin-top: 10px;">
            <label style="font-size: 12px; color: #8fa3b4;">Инсим: <strong id="quiz-inseam-val" style="color: #fff;">${quizState.inseam}</strong> см</label>
            <input type="range" min="65" max="100" value="${quizState.inseam}" style="width: 100%; accent-color: #24a1de; margin-top: 4px;" oninput="quizUpdateInseam(this.value)">
          </div>
        </div>

        <button onclick="quizNext()" style="width: 100%; padding: 12px; border-radius: 10px; font-weight: 700; background: #24a1de; color: #fff; border: none; cursor: pointer;">Далее: Покрытие ➔</button>
      `;
    } else if (quizState.step === 2) {
      container.innerHTML = `
        <div style="font-size: 14px; font-weight: 600; margin-bottom: 12px;">Шаг 2 из 4: Где планируешь кататься?</div>
        
        <div style="display: flex; flex-direction: column; gap: 8px; margin-bottom: 18px;">
          ${renderRadio('surface', 'road', '🛣 Шоссе / асфальт 100%', 'Гладкий асфальт, чистая скорость, быстрый шоссейный накат.')}
          ${renderRadio('surface', 'asphalt_gravel', '🏙 Асфальт / гравий 70/30%', 'Преимущественно шоссе с периодическими съездами на грунты и парковые дорожки.')}
          ${renderRadio('surface', 'gravel_asphalt', '🌲 Гравий / асфальт 70/30%', 'В основном гравийные и грунтовые дороги с перегонами по асфальту.')}
          ${renderRadio('surface', 'gravel', '🚵‍♂️ В основном гравий 70%+', 'Гравий, каменистые тропы, сложный рельеф и лесные маршруты.')}
        </div>

        <div style="display: flex; gap: 8px;">
          <button onclick="quizPrev()" style="flex: 1; padding: 10px; border-radius: 8px; background: rgba(255,255,255,0.08); border: none; color: #fff; cursor: pointer;">Назад</button>
          <button onclick="quizNext()" style="flex: 2; padding: 10px; border-radius: 8px; background: #24a1de; border: none; color: #fff; font-weight: 700; cursor: pointer;">Далее: Характер посадки ➔</button>
        </div>
      `;
    } else if (quizState.step === 3) {
      container.innerHTML = `
        <div style="font-size: 14px; font-weight: 600; margin-bottom: 12px;">Шаг 3 из 4: Характер посадки и задачи</div>
        
        <div style="font-size: 12px; color: #8fa3b4; margin-bottom: 6px; text-transform: uppercase;">Посадка:</div>
        <div style="display: flex; flex-direction: column; gap: 8px; margin-bottom: 14px;">
          ${renderRadio('posture', 'comfort_endurance', '🛋 Комфортная', 'Максимальный комфорт, разгруженные руки и спина, спокойный темп.')}
          ${renderRadio('posture', 'sport_endurance', '🚀 Комфортный спорт', 'Бодрый спортивный темп и тренировки, но с комфортом на 4+ часа.')}
          ${renderRadio('posture', 'race', '⚡️ Спортивная', 'Низкая плотная аэро-посадка, жесткость рамы, бескомпромиссная скорость.')}
        </div>

        <div style="font-size: 12px; color: #8fa3b4; margin-bottom: 6px; text-transform: uppercase;">Дополнительные задачи (можно несколько):</div>
        <div style="display: flex; flex-direction: column; gap: 8px; margin-bottom: 18px;">
          ${renderCheckbox('longDistance', '🏔 Длинные дистанции и объемы')}
          ${renderCheckbox('fasterAsphalt', '⚡️ Быть чуть быстрее на асфальте')}
          ${renderCheckbox('bikepacking', '🎒 Туризм и байкпакинг (бонки под сумки)')}
        </div>

        <div style="display: flex; gap: 8px;">
          <button onclick="quizPrev()" style="flex: 1; padding: 10px; border-radius: 8px; background: rgba(255,255,255,0.08); border: none; color: #fff; cursor: pointer;">Назад</button>
          <button onclick="quizNext()" style="flex: 2; padding: 10px; border-radius: 8px; background: #24a1de; border: none; color: #fff; font-weight: 700; cursor: pointer;">Далее: Бюджет ➔</button>
        </div>
      `;
    } else if (quizState.step === 4) {
      container.innerHTML = `
        <div style="font-size: 14px; font-weight: 600; margin-bottom: 12px;">Шаг 4 из 4: Планируемый бюджет</div>
        
        <div style="display: flex; flex-direction: column; gap: 8px; margin-bottom: 18px;">
          ${renderRadio('budget', '0_150k', 'До 150 000 ₽', 'Начальный карбон или предтоповый алюминий на гидравлике.')}
          ${renderRadio('budget', '150_250k', '150 000 – 250 000 ₽', 'Оптимальный уровень: легкий карбон, надежные группы Shimano / SRAM.')}
          ${renderRadio('budget', '250_400k', '250 000 – 400 000 ₽', 'Электронная трансмиссия (Di2 / AXS), карбоновые вилсеты.')}
          ${renderRadio('budget', '400_600k', '400 000 – 600 000 ₽', 'Флагманские аэро-болиды, топовые карбоновые колеса и группы.')}
        </div>

        <div style="display: flex; gap: 8px;">
          <button onclick="quizPrev()" style="flex: 1; padding: 10px; border-radius: 8px; background: rgba(255,255,255,0.08); border: none; color: #fff; cursor: pointer;">Назад</button>
          <button onclick="quizFinish()" style="flex: 2; padding: 10px; border-radius: 8px; background: #24a1de; border: none; color: #fff; font-weight: 700; cursor: pointer;">Сформировать резюме 🏁</button>
        </div>
      `;
    } else if (quizState.step === 5) {
      const fit = calculateFit();

      let surfaceText = 'Асфальт / гравий (70% / 30%)';
      if (quizState.surface === 'road') surfaceText = 'Шоссе / асфальт 100%';
      if (quizState.surface === 'gravel_asphalt') surfaceText = 'Гравий / асфальт (70% / 30%)';
      if (quizState.surface === 'gravel') surfaceText = 'В основном гравий (70%+)';

      let postureText = 'Комфортный спорт (баланс скорости и удобства на 4+ часа)';
      if (quizState.posture === 'comfort_endurance') postureText = 'Комфортная (максимальное удобство, разгруженная спина)';
      if (quizState.posture === 'race') postureText = 'Спортивная (аэродинамичная посадка, акцент на скорость)';

      let tasksArr = [];
      if (quizState.tasks.longDistance) tasksArr.push('длинные дистанции и объемы');
      if (quizState.tasks.fasterAsphalt) tasksArr.push('накат и скорость на асфальте');
      if (quizState.tasks.bikepacking) tasksArr.push('туризм и крепления под сумки');
      const tasksStr = tasksArr.length > 0 ? tasksArr.join(', ') : 'универсальные тренировки и поездки';

      let budgetText = '150 000 – 250 000 ₽';
      if (quizState.budget === '0_150k') budgetText = 'до 150 000 ₽';
      if (quizState.budget === '250_400k') budgetText = '250 000 – 400 000 ₽';
      if (quizState.budget === '400_600k') budgetText = '400 000 – 600 000 ₽';

      const inseamSummaryLine = quizState.knowInseam ? `\n• Инсим: ${quizState.inseam} см` : '';
      const fullSummary = `Резюме подбора LifeRideLife:\n\n• Рост: ${quizState.height} см (размер рамы: ${fit.sizeLabel})${inseamSummaryLine}\n• Покрытие: ${surfaceText}\n• Посадка: ${postureText}\n• Дополнительные задачи: ${tasksStr}\n• Рекомендованный класс: ${fit.recommendedClass}\n• Бюджет: ${budgetText}`;

      let saveFeedbackHtml = '';
      if (quizState.saveStatus === 'success') {
        saveFeedbackHtml = `
          <div id="quiz-radar-feedback" style="background: rgba(46, 204, 113, 0.16); border: 1px solid rgba(46, 204, 113, 0.4); color: #86efac; border-radius: 10px; padding: 10px 12px; font-size: 12px; line-height: 1.4;">
            ${quizState.saveMessage}
          </div>
        `;
      } else if (quizState.saveStatus === 'error') {
        saveFeedbackHtml = `
          <div id="quiz-radar-feedback" style="background: rgba(239, 68, 68, 0.15); border: 1px solid rgba(239, 68, 68, 0.35); color: #fca5a5; border-radius: 10px; padding: 10px 12px; font-size: 12px; line-height: 1.4;">
            ⚠️ ${quizState.saveMessage}
          </div>
        `;
      }

      const saveBtnLabel = quizState.isSaving
        ? '⏳ Сохраняю в Вело-радар...'
        : (quizState.saveStatus === 'success' ? '✅ Сохранено в Вело-радар' : '🔔 Сохранить в Вело-радар');

      const showMatchesBtnLabel =
        quizState.saveStatus === 'success' && typeof quizState.matchedCount === 'number' && quizState.matchedCount > 0
          ? `🔍 Показать подходящие в наличии (${quizState.matchedCount})`
          : '🔍 Показать подходящие в наличии';

      container.innerHTML = `
        <div style="background: rgba(36, 161, 222, 0.1); border: 1px solid rgba(36, 161, 222, 0.3); border-radius: 12px; padding: 14px; margin-bottom: 16px; font-size: 13px; line-height: 1.5;">
          <div style="font-weight: 700; color: #24a1de; margin-bottom: 8px; font-size: 14px;">📋 Твое персональное резюме:</div>
          <div>📏 <strong>Размер рамы:</strong> ${fit.sizeLabel}${quizState.knowInseam ? ` (инсим ${quizState.inseam} см)` : ''}</div>
          <div>🚲 <strong>Класс:</strong> ${fit.recommendedClass}</div>
          <div>💰 <strong>Бюджет:</strong> ${budgetText}</div>
        </div>

        <div style="display: flex; flex-direction: column; gap: 8px;">
          <button id="quiz-save-radar-btn" onclick="quizSaveToRadar()" ${quizState.isSaving ? 'disabled' : ''} style="padding: 12px; border-radius: 10px; background: linear-gradient(135deg, #2ecc71, #1e9e56); color: #fff; font-weight: 700; border: none; cursor: pointer; box-shadow: 0 4px 14px rgba(46, 204, 113, 0.3); opacity: ${quizState.isSaving ? '0.7' : '1'};">
            ${saveBtnLabel}
          </button>

          ${saveFeedbackHtml}

          <button id="quiz-show-matches-btn" onclick="quizApplyFilters()" style="padding: 12px; border-radius: 10px; background: rgba(255,255,255,0.12); border: 1px solid rgba(255,255,255,0.2); color: #fff; font-weight: 600; cursor: pointer;">
            ${showMatchesBtnLabel}
          </button>
          
          <button onclick="quizSendToTg('${encodeURIComponent(fullSummary)}')" style="padding: 12px; border-radius: 10px; background: #24a1de; color: #fff; font-weight: 700; border: none; cursor: pointer; text-align: center;">
            📩 Отправить запрос в Telegram
          </button>

          <button onclick="quizPrev()" style="padding: 10px; border-radius: 8px; background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.1); color: #aaa; cursor: pointer; font-size: 12px; text-align: center; margin-top: 4px;">
            ⬅️ Назад (изменить параметры)
          </button>
        </div>
      `;
    }
  }

  function renderRadio(name, val, title, desc) {
    const isChecked = quizState[name] === val;
    return `
      <label style="
        display: block; padding: 10px 12px; border-radius: 10px; cursor: pointer;
        background: ${isChecked ? 'rgba(36, 161, 222, 0.18)' : 'rgba(255,255,255,0.04)'};
        border: 1px solid ${isChecked ? '#24a1de' : 'rgba(255,255,255,0.08)'};
      ">
        <div style="display: flex; align-items: center; gap: 8px;">
          <input type="radio" name="${name}" value="${val}" ${isChecked ? 'checked' : ''} onchange="quizSetField('${name}', '${val}')" style="accent-color: #24a1de;">
          <strong style="font-size: 13px; color: #fff;">${title}</strong>
        </div>
        <div style="font-size: 11px; color: #8fa3b4; margin-top: 4px; padding-left: 24px;">${desc}</div>
      </label>
    `;
  }

  function renderCheckbox(key, label) {
    const isChecked = quizState.tasks[key];
    return `
      <label style="
        display: flex; align-items: center; gap: 8px; padding: 8px 12px; border-radius: 8px; cursor: pointer;
        background: ${isChecked ? 'rgba(36, 161, 222, 0.15)' : 'rgba(255,255,255,0.03)'};
        border: 1px solid ${isChecked ? '#24a1de' : 'rgba(255,255,255,0.06)'};
        font-size: 13px;
      ">
        <input type="checkbox" ${isChecked ? 'checked' : ''} onchange="quizToggleTask('${key}', this.checked)" style="accent-color: #24a1de;">
        <span>${label}</span>
      </label>
    `;
  }

  // Методы управления
  window.openQuiz = function (prefillProfile) {
    injectQuizModal();
    if (prefillProfile) {
      prefillQuizFromProfile(prefillProfile);
    } else if (window.lrlUserProfile) {
      prefillQuizFromProfile(window.lrlUserProfile);
    }
    quizState.step = 1;
    quizState.isSaving = false;
    quizState.saveStatus = null;
    quizState.saveMessage = '';
    quizState.matchedCount = null;
    renderStep();
    const modal = document.getElementById('lrl-quiz-modal');
    if (modal) modal.style.display = 'flex';
  };

  window.closeQuiz = function () {
    const modal = document.getElementById('lrl-quiz-modal');
    if (modal) modal.style.display = 'none';
  };

  window.quizNext = function () {
    quizState.step++;
    renderStep();
  };

  window.quizPrev = function () {
    quizState.saveStatus = null;
    quizState.saveMessage = '';
    quizState.matchedCount = null;
    quizState.step--;
    renderStep();
  };

  window.quizFinish = function () {
    quizState.saveStatus = null;
    quizState.saveMessage = '';
    quizState.matchedCount = null;
    quizState.step = 5;
    renderStep();
  };

  window.quizUpdateHeight = function (val) {
    quizState.height = val;
    const el = document.getElementById('quiz-height-val');
    if (el) el.innerText = val;
  };

  window.quizToggleInseam = function (checked) {
    quizState.knowInseam = checked;
    const wrap = document.getElementById('quiz-inseam-wrap');
    if (wrap) wrap.style.display = checked ? 'block' : 'none';
  };

  window.quizUpdateInseam = function (val) {
    quizState.inseam = val;
    const el = document.getElementById('quiz-inseam-val');
    if (el) el.innerText = val;
  };

  window.quizSetField = function (field, val) {
    quizState[field] = val;
    renderStep();
  };

  window.quizToggleTask = function (taskKey, val) {
    quizState.tasks[taskKey] = val;
    renderStep();
  };

  window.quizSaveToRadar = async function () {
    if (quizState.isSaving) return;

    const initData = typeof window.getTelegramInitData === 'function'
      ? window.getTelegramInitData()
      : String(window.Telegram?.WebApp?.initData || '').trim();

    if (!initData) {
      quizState.saveStatus = 'error';
      quizState.saveMessage = 'Открой каталог внутри Telegram-помощника Life Ride Life, чтобы сохранить параметры в «Вело-радар».';
      renderStep();
      return;
    }

    quizState.isSaving = true;
    quizState.saveStatus = null;
    quizState.saveMessage = '';
    quizState.matchedCount = null;
    renderStep();

    const payload = mapQuizStateToProfile(quizState);
    try {
      let data;
      if (typeof window.lrlApiFetch === 'function') {
        data = await window.lrlApiFetch('/api/profile', {
          method: 'POST',
          body: JSON.stringify(payload)
        });
      } else {
        const baseUrl = String(
          window.LRL_API_BASE_URL || 'https://liferidelife-t03g.onrender.com'
        ).replace(/\/+$/, '');
        let resp;
        try {
          resp = await fetch(`${baseUrl}/api/profile`, {
            method: 'POST',
            headers: {
              'Content-Type': 'application/json',
              'X-Telegram-Init-Data': initData
            },
            body: JSON.stringify(payload)
          });
        } catch (netErr) {
          throw new Error('Сервер просыпается или временно недоступен — попробуйте через пару секунд.');
        }
        try {
          data = await resp.json();
        } catch (e) {
          data = null;
        }
        if (!resp.ok || (data && data.ok === false)) {
          throw new Error(
            (data && data.error)
              ? `${data.error} (HTTP ${resp.status})`
              : `Ошибка сервера (HTTP ${resp.status}). Попробуйте через пару секунд.`
          );
        }
      }

      const catalogTags = buildQuizCatalogTags(quizState);
      const matchCount = typeof window.countCatalogBikesForTags === 'function'
        ? window.countCatalogBikesForTags(catalogTags)
        : 0;

      quizState.matchedCount = matchCount;
      quizState.saveStatus = 'success';
      if (matchCount > 0) {
        quizState.saveMessage = `✅ Сохранено! Прямо сейчас в наличии есть ${matchCount} подходящих вариантов — посмотри их ниже. Если не устроят, помощник пришлёт уведомление при поступлении новых байков под твои параметры.`;
      } else {
        quizState.saveMessage = '✅ Сохранено! Прямо сейчас точных вариантов в наличии нет, но помощник пришлёт уведомление первым, как только поступит байк под твои параметры.';
      }

      if (data && data.profile && typeof window.updateCabinetProfileFromSave === 'function') {
        window.updateCabinetProfileFromSave(data.profile);
      }
    } catch (err) {
      quizState.saveStatus = 'error';
      quizState.saveMessage = err.message || 'Не удалось сохранить параметры. Попробуй чуть позже.';
    } finally {
      quizState.isSaving = false;
      renderStep();
    }
  };

  window.quizApplyFilters = function (sizeTag, classTagsOrSingle, budgetTag) {
    window.closeQuiz();

    let tagsToActivate;
    if (!sizeTag && !classTagsOrSingle && !budgetTag) {
      tagsToActivate = buildQuizCatalogTags(quizState);
    } else {
      const classList = Array.isArray(classTagsOrSingle)
        ? classTagsOrSingle
        : (classTagsOrSingle ? [classTagsOrSingle] : []);
      tagsToActivate = ['#вналичии', sizeTag, ...classList, budgetTag].filter(Boolean);
    }

    if (typeof window.applyProgrammaticCatalogFilters === 'function') {
      window.applyProgrammaticCatalogFilters(tagsToActivate);
      return;
    }

    if (typeof window.setCategory === 'function') {
      window.setCategory('bikes');
    }

    if (window.selectedTags) {
      window.selectedTags.clear();
      tagsToActivate.forEach(t => window.selectedTags.add(t));

      if (typeof window.syncFilterPillsUI === 'function') {
        window.syncFilterPillsUI();
      } else {
        document.querySelectorAll('.tag-pill').forEach(pill => {
          const onclickAttr = (pill.getAttribute('onclick') || '').toLowerCase().replace(/#(\d+_\d+)к/g, '#$1k');
          const isMatched = tagsToActivate.some(t => {
            const cleanT = t.toLowerCase().replace(/^#(\d+_\d+)к$/, '#$1k');
            return onclickAttr.includes("'" + cleanT + "'") || onclickAttr.includes('"' + cleanT + '"');
          });
          if (isMatched) {
            pill.classList.add('active');
          } else {
            pill.classList.remove('active');
          }
        });
      }

      if (typeof window.renderCatalog === 'function') {
        window.renderCatalog();
      }
    }
  };

  window.quizSendToTg = function (encodedText) {
    const url = `https://t.me/Piti4?text=${encodedText}`;
    if (window.Telegram?.WebApp?.openTelegramLink) {
      window.Telegram.WebApp.openTelegramLink(url);
    } else {
      window.open(url, '_blank');
    }
  };

  window.calculateFit = calculateFit;
  window.buildQuizCatalogTags = buildQuizCatalogTags;
  window.mapQuizStateToProfile = mapQuizStateToProfile;
  window.prefillQuizFromProfile = prefillQuizFromProfile;
})();
