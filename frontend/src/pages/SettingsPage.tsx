import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { api } from '../api/client';
import type {
  AiTestResponse,
  AppearanceSettings,
  BorderRadiusOption,
  CardSizeOption,
  DensityOption,
  ExperienceSettings,
  FontScaleOption,
  HeaderStyleOption,
  PaletteColors,
  SortField,
  SortOrder,
} from '../api/types';
import { SORT_FIELD_LABELS_RU } from '../api/types';
import { useSettings } from '../context/SettingsContext';
import { PAGE_SIZES } from '../lib/mediaView';
import {
  DEFAULT_APPEARANCE,
  DEFAULT_EXPERIENCE,
  THEME_PRESETS,
  getPresetPalette,
  resolvePaletteColors,
} from '../lib/theme';
import { BackupsPage } from './BackupsPage';
import { ImportsPage } from './ImportsPage';

export type SettingsTab = 'appearance' | 'experience' | 'ai' | 'imports' | 'backups';

const VALID_TABS: readonly SettingsTab[] = [
  'appearance',
  'experience',
  'ai',
  'imports',
  'backups',
];

const TAB_LABELS: Record<SettingsTab, string> = {
  appearance: '🎨 Внешний вид',
  experience: '✨ Удобство',
  ai: '🤖 Нейросеть',
  imports: '📥 Импорт',
  backups: '💾 Бэкапы',
};

const COLOR_LABELS: Array<{ key: keyof PaletteColors; label: string }> = [
  { key: 'bg', label: 'Фон страницы' },
  { key: 'surface', label: 'Карточки и панели' },
  { key: 'surface2', label: 'Вторичные блоки и поля' },
  { key: 'accent', label: 'Акцент (кнопки, ссылки)' },
  { key: 'text', label: 'Основной текст' },
  { key: 'textMuted', label: 'Приглушённый текст' },
];

const HEX_RE = /^#[0-9a-fA-F]{6}$/;

function parseTab(raw: string | null): SettingsTab {
  if (raw && (VALID_TABS as readonly string[]).includes(raw)) {
    return raw as SettingsTab;
  }
  return 'appearance';
}

export function SettingsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const activeTab = parseTab(searchParams.get('tab'));

  const { settings, saving, updateSettings, previewAppearance } = useSettings();

  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Appearance state
  const [appearanceDraft, setAppearanceDraft] = useState<AppearanceSettings>(settings.appearance);
  const [customPalette, setCustomPalette] = useState<PaletteColors>(() =>
    resolvePaletteColors(settings.appearance),
  );

  // Experience state
  const [expDraft, setExpDraft] = useState<ExperienceSettings>(settings.experience);

  // AI state
  const [aiModel, setAiModel] = useState(settings.ai.model);
  const [aiBaseUrl, setAiBaseUrl] = useState(settings.ai.base_url);
  const [aiApiKey, setAiApiKey] = useState('');
  const [aiFallbackEnabled, setAiFallbackEnabled] = useState(settings.ai.fallback_enabled);
  const [aiFallbacksText, setAiFallbacksText] = useState(settings.ai.fallback_models.join(', '));
  const [availableModels, setAvailableModels] = useState<string[]>([settings.ai.model]);
  const [modelsDetail, setModelsDetail] = useState<string | null>(null);
  const [loadingModels, setLoadingModels] = useState(false);
  const [modelSearch, setModelSearch] = useState('');
  const [testingAi, setTestingAi] = useState(false);
  const [aiTestResult, setAiTestResult] = useState<AiTestResponse | null>(null);

  useEffect(() => {
    setAppearanceDraft(settings.appearance);
    setCustomPalette(resolvePaletteColors(settings.appearance));
  }, [settings.appearance]);

  useEffect(() => {
    setExpDraft(settings.experience);
  }, [settings.experience]);

  useEffect(() => {
    setAiModel(settings.ai.model);
    setAiBaseUrl(settings.ai.base_url);
    setAiFallbackEnabled(settings.ai.fallback_enabled);
    setAiFallbacksText(settings.ai.fallback_models.join(', '));
    setAvailableModels((prev) =>
      prev.includes(settings.ai.model) ? prev : [settings.ai.model, ...prev],
    );
  }, [settings.ai]);

  function selectTab(nextTab: SettingsTab) {
    setNotice(null);
    setError(null);
    setSearchParams(nextTab === 'appearance' ? {} : { tab: nextTab }, { replace: true });
  }

  async function saveAppearanceImmediate(next: AppearanceSettings, msg?: string) {
    setAppearanceDraft(next);
    previewAppearance(next);
    setError(null);
    setNotice(null);
    try {
      await updateSettings({ appearance: next });
      setNotice(msg ?? 'Оформление сохранено.');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось сохранить оформление');
    }
  }

  function handleColorPick(key: keyof PaletteColors, value: string) {
    const updatedPalette = { ...customPalette, [key]: value };
    setCustomPalette(updatedPalette);
    if (HEX_RE.test(value)) {
      const nextAppearance: AppearanceSettings = {
        ...appearanceDraft,
        preset: 'custom',
        custom_colors: updatedPalette,
      };
      setAppearanceDraft(nextAppearance);
      previewAppearance(nextAppearance);
    }
  }

  async function handleSaveCustomPalette() {
    for (const { key, label } of COLOR_LABELS) {
      if (!HEX_RE.test(customPalette[key])) {
        setError(`Некорректный hex-цвет для «${label}» (нужен формат #RRGGBB).`);
        return;
      }
    }
    const nextAppearance: AppearanceSettings = {
      ...appearanceDraft,
      preset: 'custom',
      custom_colors: customPalette,
    };
    await saveAppearanceImmediate(nextAppearance, 'Своя цветовая палитра сохранена.');
  }

  async function handleSaveExperience() {
    setError(null);
    setNotice(null);
    try {
      await updateSettings({ experience: expDraft });
      setNotice('Настройки удобства сохранены.');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось сохранить настройки удобства');
    }
  }

  async function handleSaveAi(e: React.FormEvent) {
    e.preventDefault();
    const cleanedModel = aiModel.trim();
    const cleanedBaseUrl = aiBaseUrl.trim().replace(/\/+$/, '');
    if (!cleanedModel) {
      setError('Укажите идентификатор модели.');
      return;
    }
    if (!cleanedBaseUrl) {
      setError('Укажите Base URL провайдера.');
      return;
    }
    setError(null);
    setNotice(null);
    setAiTestResult(null);

    const fallbackModels = aiFallbacksText
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean);

    try {
      await updateSettings({
        ai: {
          model: cleanedModel,
          base_url: cleanedBaseUrl,
          fallback_enabled: aiFallbackEnabled,
          fallback_models: fallbackModels,
          ...(aiApiKey.trim() ? { api_key: aiApiKey.trim() } : {}),
        },
      });
      setAiApiKey('');
      setNotice(
        `Настройки нейросети сохранены. Активная модель для рекомендаций: ${cleanedModel}.`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось сохранить настройки ИИ');
    }
  }

  async function handleLoadModels() {
    setLoadingModels(true);
    setError(null);
    try {
      const res = await api.listAiModels();
      setAvailableModels(res.models);
      setModelsDetail(res.detail);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось загрузить список моделей');
    } finally {
      setLoadingModels(false);
    }
  }

  async function handleTestAi() {
    setTestingAi(true);
    setError(null);
    setAiTestResult(null);
    try {
      // Save unsaved model/url changes before testing if user edited them
      const cleanedModel = aiModel.trim();
      const cleanedBaseUrl = aiBaseUrl.trim().replace(/\/+$/, '');
      if (
        cleanedModel &&
        cleanedBaseUrl &&
        (cleanedModel !== settings.ai.model ||
          cleanedBaseUrl !== settings.ai.base_url ||
          aiApiKey.trim())
      ) {
        await updateSettings({
          ai: {
            model: cleanedModel,
            base_url: cleanedBaseUrl,
            ...(aiApiKey.trim() ? { api_key: aiApiKey.trim() } : {}),
          },
        });
        setAiApiKey('');
      }
      const res = await api.testAiConnection();
      setAiTestResult(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Ошибка проверки подключения');
    } finally {
      setTestingAi(false);
    }
  }

  const filteredModels = availableModels.filter((m) =>
    !modelSearch.trim() ? true : m.toLowerCase().includes(modelSearch.trim().toLowerCase()),
  );

  return (
    <main className="page">
      <div className="page-header">
        <div>
          <h1>Настройки приложения</h1>
          <p className="muted">
            Внешний вид и палитры, поведение интерфейса, единая нейросеть для всего приложения,
            импорт каталогов и резервные копии.
          </p>
        </div>
      </div>

      <div className="settings-tabs" role="tablist" aria-label="Разделы настроек">
        {VALID_TABS.map((t) => (
          <button
            key={t}
            type="button"
            role="tab"
            aria-selected={activeTab === t}
            className={`settings-tab ${activeTab === t ? 'active' : ''}`}
            onClick={() => selectTab(t)}
          >
            {TAB_LABELS[t]}
          </button>
        ))}
      </div>

      {notice && <div className="banner banner--success" style={{ marginBottom: '16px' }}>{notice}</div>}
      {error && <div className="banner banner--error" style={{ marginBottom: '16px' }}>{error}</div>}

      {activeTab === 'appearance' && (
        <div className="settings-stack">
          <section className="panel-card">
            <div className="panel-card__head">
              <h2>Заготовленные цветовые темы</h2>
              <button
                type="button"
                className="btn-secondary"
                disabled={saving}
                onClick={() => {
                  setCustomPalette(getPresetPalette('midnight'));
                  void saveAppearanceImmediate(DEFAULT_APPEARANCE, 'Оформление сброшено к теме «Полночь».');
                }}
              >
                Сбросить к стандартной
              </button>
            </div>
            <p className="muted small">
              Выберите готовую тёмную или светлую палитру — изменения применяются мгновенно.
            </p>
            <div className="presets-grid">
              {THEME_PRESETS.map((preset) => {
                const isActive = appearanceDraft.preset === preset.code;
                return (
                  <button
                    key={preset.code}
                    type="button"
                    className={`preset-card ${isActive ? 'active' : ''}`}
                    disabled={saving}
                    onClick={() => {
                      const next: AppearanceSettings = {
                        ...appearanceDraft,
                        preset: preset.code,
                      };
                      setCustomPalette({ ...preset.colors });
                      void saveAppearanceImmediate(next, `Применена тема «${preset.label}».`);
                    }}
                  >
                    <div className="preset-swatches" aria-hidden="true">
                      <span className="preset-swatch" style={{ background: preset.colors.bg }} />
                      <span className="preset-swatch" style={{ background: preset.colors.surface }} />
                      <span className="preset-swatch" style={{ background: preset.colors.surface2 }} />
                      <span className="preset-swatch" style={{ background: preset.colors.accent }} />
                      <span className="preset-swatch" style={{ background: preset.colors.text }} />
                    </div>
                    <strong>{preset.label}</strong>
                    <span className="muted small">{preset.description}</span>
                  </button>
                );
              })}
            </div>
          </section>

          <section className="panel-card">
            <div className="panel-card__head">
              <h2>Своя палитра цветов</h2>
              {appearanceDraft.preset === 'custom' && (
                <span className="badge badge--accent">Активна своя палитра</span>
              )}
            </div>
            <p className="muted small">
              Настройте любые цвета вручную. Предпросмотр работает в реальном времени, затем нажмите
              «Сохранить палитру».
            </p>
            <div className="custom-palette-grid">
              {COLOR_LABELS.map(({ key, label }) => (
                <label key={key} className="color-field">
                  <span>{label}</span>
                  <div className="color-field__inputs">
                    <input
                      type="color"
                      value={HEX_RE.test(customPalette[key]) ? customPalette[key] : '#0f1117'}
                      onChange={(e) => handleColorPick(key, e.target.value)}
                    />
                    <input
                      type="text"
                      value={customPalette[key]}
                      maxLength={7}
                      onChange={(e) => handleColorPick(key, e.target.value)}
                    />
                  </div>
                </label>
              ))}
            </div>
            <div className="panel-card__actions">
              <button
                type="button"
                className="btn-primary"
                disabled={saving}
                onClick={() => void handleSaveCustomPalette()}
              >
                {saving ? 'Сохранение…' : 'Сохранить свою палитру'}
              </button>
              <button
                type="button"
                className="btn-secondary"
                disabled={saving}
                onClick={() => {
                  const base = getPresetPalette(
                    appearanceDraft.preset === 'custom' ? 'midnight' : appearanceDraft.preset,
                  );
                  setCustomPalette(base);
                  const reverted: AppearanceSettings = {
                    ...appearanceDraft,
                    preset: appearanceDraft.preset === 'custom' ? 'midnight' : appearanceDraft.preset,
                  };
                  void saveAppearanceImmediate(reverted, 'Цвета возвращены к выбранному пресету.');
                }}
              >
                Отменить и вернуть пресет
              </button>
            </div>
          </section>

          <section className="panel-card">
            <h2>Геометрия и детали интерфейса</h2>
            <div className="settings-options-grid">
              <div className="settings-option-group">
                <span className="settings-option-group__label">Скругление углов</span>
                <div className="settings-pills">
                  {(
                    [
                      ['sharp', 'Острые'],
                      ['medium', 'Средние'],
                      ['rounded', 'Плавные'],
                    ] as Array<[BorderRadiusOption, string]>
                  ).map(([code, label]) => (
                    <button
                      key={code}
                      type="button"
                      className={appearanceDraft.border_radius === code ? 'active' : ''}
                      onClick={() =>
                        void saveAppearanceImmediate({ ...appearanceDraft, border_radius: code })
                      }
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>

              <div className="settings-option-group">
                <span className="settings-option-group__label">Плотность интерфейса</span>
                <div className="settings-pills">
                  {(
                    [
                      ['compact', 'Компактная'],
                      ['comfortable', 'Обычная'],
                      ['spacious', 'Просторная'],
                    ] as Array<[DensityOption, string]>
                  ).map(([code, label]) => (
                    <button
                      key={code}
                      type="button"
                      className={appearanceDraft.density === code ? 'active' : ''}
                      onClick={() =>
                        void saveAppearanceImmediate({ ...appearanceDraft, density: code })
                      }
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>

              <div className="settings-option-group">
                <span className="settings-option-group__label">Размер карточек в сетке</span>
                <div className="settings-pills">
                  {(
                    [
                      ['small', 'Компактные'],
                      ['medium', 'Средние'],
                      ['large', 'Крупные'],
                    ] as Array<[CardSizeOption, string]>
                  ).map(([code, label]) => (
                    <button
                      key={code}
                      type="button"
                      className={appearanceDraft.card_size === code ? 'active' : ''}
                      onClick={() =>
                        void saveAppearanceImmediate({ ...appearanceDraft, card_size: code })
                      }
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>

              <div className="settings-option-group">
                <span className="settings-option-group__label">Масштаб текста</span>
                <div className="settings-pills">
                  {([90, 100, 110] as FontScaleOption[]).map((scale) => (
                    <button
                      key={scale}
                      type="button"
                      className={appearanceDraft.font_scale === scale ? 'active' : ''}
                      onClick={() =>
                        void saveAppearanceImmediate({ ...appearanceDraft, font_scale: scale })
                      }
                    >
                      {scale}%
                    </button>
                  ))}
                </div>
              </div>

              <div className="settings-option-group">
                <span className="settings-option-group__label">Фон верхней шапки</span>
                <div className="settings-pills">
                  {(
                    [
                      ['glass', 'Полупрозрачное стекло'],
                      ['solid', 'Плотный цвет'],
                    ] as Array<[HeaderStyleOption, string]>
                  ).map(([code, label]) => (
                    <button
                      key={code}
                      type="button"
                      className={appearanceDraft.header_style === code ? 'active' : ''}
                      onClick={() =>
                        void saveAppearanceImmediate({ ...appearanceDraft, header_style: code })
                      }
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>
            </div>

            <div className="settings-toggle-list" style={{ marginTop: '16px' }}>
              <label className="settings-toggle-row">
                <div className="settings-toggle-row__text">
                  <strong>Уменьшить анимации</strong>
                  <span className="muted small">
                    Отключает плавные переходы и подпрыгивания карточек при наведении
                  </span>
                </div>
                <input
                  type="checkbox"
                  checked={appearanceDraft.reduce_motion}
                  onChange={(e) =>
                    void saveAppearanceImmediate({
                      ...appearanceDraft,
                      reduce_motion: e.target.checked,
                    })
                  }
                />
              </label>
            </div>
          </section>
        </div>
      )}

      {activeTab === 'experience' && (
        <div className="settings-stack">
          <section className="panel-card">
            <h2>Поведение каталога и списков</h2>
            <div className="form-grid" style={{ marginTop: '12px' }}>
              <label>
                Вид каталога по умолчанию
                <select
                  value={expDraft.default_view}
                  onChange={(e) =>
                    setExpDraft((p) => ({ ...p, default_view: e.target.value as 'grid' | 'list' }))
                  }
                >
                  <option value="grid">▦ Сетка</option>
                  <option value="list">☰ Список</option>
                </select>
              </label>
              <label>
                Элементов на странице
                <select
                  value={expDraft.default_page_size}
                  onChange={(e) =>
                    setExpDraft((p) => ({
                      ...p,
                      default_page_size: Number(e.target.value) as 20 | 40 | 60 | 100,
                    }))
                  }
                >
                  {PAGE_SIZES.map((sz) => (
                    <option key={sz} value={sz}>
                      По {sz} на стр.
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Сортировка по умолчанию
                <select
                  value={expDraft.default_sort}
                  onChange={(e) =>
                    setExpDraft((p) => ({ ...p, default_sort: e.target.value as SortField }))
                  }
                >
                  {(Object.keys(SORT_FIELD_LABELS_RU) as SortField[]).map((f) => (
                    <option key={f} value={f}>
                      {SORT_FIELD_LABELS_RU[f]}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Порядок сортировки
                <select
                  value={expDraft.default_order}
                  onChange={(e) =>
                    setExpDraft((p) => ({ ...p, default_order: e.target.value as SortOrder }))
                  }
                >
                  <option value="desc">По убыванию</option>
                  <option value="asc">По возрастанию</option>
                </select>
              </label>
            </div>

            <div className="settings-toggle-list" style={{ marginTop: '14px' }}>
              <label className="settings-toggle-row">
                <div className="settings-toggle-row__text">
                  <strong>Автоподгрузка при прокрутке</strong>
                  <span className="muted small">
                    Автоматически догружать следующие страницы при скролле каталога вниз
                  </span>
                </div>
                <input
                  type="checkbox"
                  checked={expDraft.infinite_scroll}
                  onChange={(e) =>
                    setExpDraft((p) => ({ ...p, infinite_scroll: e.target.checked }))
                  }
                />
              </label>

              <label className="settings-toggle-row">
                <div className="settings-toggle-row__text">
                  <strong>Показывать рейтинг на постерах карточек</strong>
                  <span className="muted small">Значок ★ 8.5 в углу обложки в каталоге</span>
                </div>
                <input
                  type="checkbox"
                  checked={expDraft.show_ratings_on_cards}
                  onChange={(e) =>
                    setExpDraft((p) => ({ ...p, show_ratings_on_cards: e.target.checked }))
                  }
                />
              </label>

              <label className="settings-toggle-row">
                <div className="settings-toggle-row__text">
                  <strong>Показывать оригинальные названия на карточках</strong>
                  <span className="muted small">
                    Вторая строка с английским/оригинальным заголовком под русским названием
                  </span>
                </div>
                <input
                  type="checkbox"
                  checked={expDraft.show_original_titles}
                  onChange={(e) =>
                    setExpDraft((p) => ({ ...p, show_original_titles: e.target.checked }))
                  }
                />
              </label>

              <label className="settings-toggle-row">
                <div className="settings-toggle-row__text">
                  <strong>Кнопки быстрых действий на карточках</strong>
                  <span className="muted small">
                    Отметки «Смотрел/Играл», «Хочу», «Не хочу» и ★ прямо в сетке каталога
                  </span>
                </div>
                <input
                  type="checkbox"
                  checked={expDraft.show_quick_actions}
                  onChange={(e) =>
                    setExpDraft((p) => ({ ...p, show_quick_actions: e.target.checked }))
                  }
                />
              </label>
            </div>

            <div className="panel-card__actions" style={{ marginTop: '16px' }}>
              <button
                type="button"
                className="btn-primary"
                disabled={saving}
                onClick={() => void handleSaveExperience()}
              >
                {saving ? 'Сохранение…' : 'Сохранить настройки удобства'}
              </button>
              <button
                type="button"
                className="btn-secondary"
                disabled={saving}
                onClick={() => {
                  setExpDraft(DEFAULT_EXPERIENCE);
                  void updateSettings({ experience: DEFAULT_EXPERIENCE }).then(() =>
                    setNotice('Настройки удобства сброшены к значениям по умолчанию.'),
                  );
                }}
              >
                Сбросить по умолчанию
              </button>
            </div>
          </section>
        </div>
      )}

      {activeTab === 'ai' && (
        <div className="settings-stack">
          <section className="panel-card">
            <div className="panel-card__head">
              <h2>Единая нейросеть приложения</h2>
              <span className={`badge ${settings.ai.configured ? 'badge--available' : 'badge--not_configured'}`}>
                {settings.ai.configured ? 'Ключ настроен' : 'Ключ не задан'}
              </span>
            </div>
            <p className="muted small">
              Эта конфигурация используется в разделе <strong>«Рекомендации»</strong>. Поддерживается
              любой OpenAI-совместимый API (OpenAI, OpenRouter, DeepSeek, Groq, локальный Ollama / LM Studio и др.).
            </p>
            <p className="muted small">
              Текущий ключ: <code>{settings.ai.api_key_hint ?? 'не задан'}</code>
              {settings.ai.proxy_url ? ` · Прокси: ${settings.ai.proxy_url}` : ''}
            </p>

            <form onSubmit={handleSaveAi} style={{ marginTop: '14px' }}>
              <div className="form-grid">
                <label>
                  Активная модель ИИ
                  <input
                    type="text"
                    required
                    value={aiModel}
                    onChange={(e) => setAiModel(e.target.value)}
                    placeholder="Например: gpt-4o-mini"
                  />
                </label>
                <label>
                  Base URL (OpenAI-совместимый API)
                  <input
                    type="url"
                    required
                    value={aiBaseUrl}
                    onChange={(e) => setAiBaseUrl(e.target.value)}
                    placeholder="https://api.openai.com/v1"
                  />
                </label>
                <label>
                  API-ключ (оставьте пустым, чтобы не менять)
                  <input
                    type="password"
                    value={aiApiKey}
                    onChange={(e) => setAiApiKey(e.target.value)}
                    placeholder={settings.ai.api_key_hint ? `Текущий: ${settings.ai.api_key_hint}` : 'Вставьте API-ключ…'}
                  />
                </label>
              </div>

              <div className="panel-card__actions" style={{ marginTop: '12px' }}>
                <button
                  type="button"
                  disabled={loadingModels}
                  onClick={() => void handleLoadModels()}
                >
                  {loadingModels ? 'Загрузка моделей…' : '🔄 Загрузить модели с сервера'}
                </button>
                <input
                  type="search"
                  placeholder="Фильтр моделей…"
                  value={modelSearch}
                  onChange={(e) => setModelSearch(e.target.value)}
                  style={{ maxWidth: '240px' }}
                />
              </div>

              {modelsDetail && <p className="muted small" style={{ marginTop: '8px' }}>{modelsDetail}</p>}

              <div className="ai-models-list" aria-label="Быстрый выбор модели">
                {filteredModels.map((m) => (
                  <button
                    key={m}
                    type="button"
                    className={`model-pill ${aiModel === m ? 'active' : ''}`}
                    onClick={() => setAiModel(m)}
                  >
                    {m}
                  </button>
                ))}
              </div>

              <div className="settings-toggle-list" style={{ marginTop: '14px' }}>
                <label className="settings-toggle-row">
                  <div className="settings-toggle-row__text">
                    <strong>Автопереключение на резервные модели (Fallback)</strong>
                    <span className="muted small">
                      Если основная модель временно недоступна (429 / 5xx), пробовать запасные модели
                    </span>
                  </div>
                  <input
                    type="checkbox"
                    checked={aiFallbackEnabled}
                    onChange={(e) => setAiFallbackEnabled(e.target.checked)}
                  />
                </label>
              </div>

              {aiFallbackEnabled && (
                <label className="form-full">
                  Список резервных моделей (через запятую)
                  <input
                    type="text"
                    value={aiFallbacksText}
                    onChange={(e) => setAiFallbacksText(e.target.value)}
                    placeholder="gpt-4o-mini, gpt-4.1"
                  />
                </label>
              )}

              <div className="panel-card__actions" style={{ marginTop: '16px' }}>
                <button type="submit" className="btn-primary" disabled={saving}>
                  {saving ? 'Сохранение…' : 'Сохранить настройки ИИ'}
                </button>
                <button
                  type="button"
                  disabled={testingAi || saving}
                  onClick={() => void handleTestAi()}
                >
                  {testingAi ? 'Проверка…' : '🔌 Проверить подключение'}
                </button>
              </div>
            </form>

            {aiTestResult && (
              <div
                className={`banner ${aiTestResult.ok ? 'banner--success' : 'banner--error'}`}
                style={{ marginTop: '14px' }}
              >
                <p>
                  <strong>{aiTestResult.ok ? '✓ Подключение работает' : '✕ Ошибка проверки'}</strong> ·{' '}
                  {aiTestResult.detail}
                </p>
              </div>
            )}
          </section>
        </div>
      )}

      {activeTab === 'imports' && <ImportsPage embedded />}
      {activeTab === 'backups' && <BackupsPage embedded />}
    </main>
  );
}
