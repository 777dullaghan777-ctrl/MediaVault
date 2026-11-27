import { useState } from 'react';
import { api } from '../api/client';
import type { AdapterInfo, CategoryCode, ImportJob } from '../api/types';
import { ExternalCatalogSearch } from '../components/ExternalCatalogSearch';
import { useAsync } from '../hooks/useAsync';
import { invalidateAllListSnapshots } from '../lib/listStateCache';

const SOURCE_LABELS: Record<string, string> = {
  steam: 'Steam (PC-игры)',
  rawg: 'RAWG (PC-игры)',
  tmdb: 'TMDB (Фильмы, сериалы, мультфильмы, аниме)',
  mangadex: 'MangaDex (Манга, манхва, комиксы)',
};

const TMDB_SYNC_CATEGORIES: Array<{ code: CategoryCode; label: string }> = [
  { code: 'movie', label: 'Фильмы' },
  { code: 'series', label: 'Сериалы' },
  { code: 'animation', label: 'Аниме и мультфильмы' },
];

const ADAPTER_STATUS_RU: Record<AdapterInfo['status'], string> = {
  available: 'Доступен',
  not_configured: 'Нет API-ключа',
  not_implemented: 'Не реализован',
  error: 'Ошибка',
};

const JOB_STATUS_RU: Record<ImportJob['status'], string> = {
  queued: 'В очереди',
  running: 'Выполняется',
  paused: 'Пауза',
  failed: 'Ошибка',
  completed: 'Завершено',
  cancelled: 'Отменено',
  partial: 'Частично',
};

function formatDateTime(value: string | null | undefined): string {
  if (!value) return '—';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('ru-RU');
}

interface Props {
  embedded?: boolean;
}

export function ImportsPage({ embedded = false }: Props) {
  const [reloadKey, setReloadKey] = useState(0);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [banner, setBanner] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const [source, setSource] = useState('tmdb');
  const [tmdbCategory, setTmdbCategory] = useState<CategoryCode | ''>('');
  const [scope, setScope] = useState<'popular' | 'incremental'>('popular');
  const [maxItems, setMaxItems] = useState(40);
  const [tmdbKeyInput, setTmdbKeyInput] = useState('');

  const { data: adapters, loading: adaptersLoading, error: adaptersError } = useAsync(
    () => api.listAdapters(),
    [reloadKey],
  );
  const { data: cursors } = useAsync(() => api.listSyncCursors(), [reloadKey]);
  const { data: jobsData, error: jobsError } = useAsync(() => api.listImportJobs(), [reloadKey]);
  const { data: history } = useAsync(() => api.listSyncHistory(), [reloadKey]);

  const cursorBySource = new Map((cursors ?? []).map((c) => [c.source, c]));

  async function handleSaveTmdbKey(e: React.FormEvent) {
    e.preventDefault();
    const trimmed = tmdbKeyInput.trim();
    if (!trimmed) {
      setActionError('Вставьте API-ключ или Read Access Token от TMDB.');
      return;
    }
    setBusyKey('tmdb-key');
    setBanner(null);
    setActionError(null);
    try {
      const info = await api.saveTmdbKey(trimmed);
      setTmdbKeyInput('');
      setBanner(`TMDB: ${info.detail ?? 'ключ сохранён в .env, адаптер готов к работе.'}`);
      setReloadKey((k) => k + 1);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Не удалось сохранить ключ TMDB');
    } finally {
      setBusyKey(null);
    }
  }

  async function handleQuickSync(src: string, category?: CategoryCode) {
    const key = category ? `sync:${src}:${category}` : `sync:${src}`;
    setBusyKey(key);
    setBanner(null);
    setActionError(null);
    try {
      const job = await api.runSync({
        source: src,
        category,
        max_items: 40,
      });
      setBanner(
        `Синхронизация ${src} (${JOB_STATUS_RU[job.status] ?? job.status}): добавлено ${job.items_imported}, обновлено ${job.items_existing}, пропущено ${job.items_skipped}, ошибок ${job.items_failed}.`,
      );
      invalidateAllListSnapshots();
      setReloadKey((k) => k + 1);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Не удалось выполнить синхронизацию');
    } finally {
      setBusyKey(null);
    }
  }

  async function handleCreateJob(runImmediately: boolean) {
    setBusyKey(runImmediately ? 'create-run' : 'create');
    setBanner(null);
    setActionError(null);
    try {
      const created = await api.createImportJob({
        source,
        scope,
        category: source === 'tmdb' && tmdbCategory ? tmdbCategory : undefined,
        max_items: maxItems,
      });
      if (runImmediately) {
        const ran = await api.runImportJob(created.id);
        setBanner(
          `Задача ${ran.id.slice(0, 8)} (${ran.source}) завершена со статусом «${JOB_STATUS_RU[ran.status] ?? ran.status}»: добавлено ${ran.items_imported}, обновлено ${ran.items_existing}.`,
        );
      } else {
        setBanner(`Создана задача импорта ${created.id.slice(0, 8)} (${created.source}).`);
      }
      invalidateAllListSnapshots();
      setReloadKey((k) => k + 1);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Не удалось создать задачу импорта');
    } finally {
      setBusyKey(null);
    }
  }

  async function handleJobAction(
    jobId: string,
    action: 'run' | 'step' | 'pause' | 'cancel',
  ) {
    setBusyKey(`${action}:${jobId}`);
    setBanner(null);
    setActionError(null);
    try {
      let updated: ImportJob;
      if (action === 'step') updated = await api.runImportJob(jobId, 1);
      else if (action === 'run') updated = await api.runImportJob(jobId);
      else if (action === 'pause') updated = await api.pauseImportJob(jobId);
      else updated = await api.cancelImportJob(jobId);

      setBanner(
        `Задача ${updated.id.slice(0, 8)}: статус «${JOB_STATUS_RU[updated.status] ?? updated.status}», добавлено ${updated.items_imported}.`,
      );
      setReloadKey((k) => k + 1);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Не удалось выполнить действие');
    } finally {
      setBusyKey(null);
    }
  }

  const content = (
    <>
      {embedded ? <h2>Импорт и синхронизация</h2> : <h1>Импорт и синхронизация</h1>}
      <p className="muted">
        Импорт добавляет новые произведения и обновляет метаданные существующих записей, не
        затрагивая пользовательские статусы, избранное и личные заметки.
      </p>

      {banner && <div className="banner banner--success">{banner}</div>}
      {actionError && <div className="banner banner--error">{actionError}</div>}

      <section className="section-block">
        <h2>Источники данных</h2>
        {adaptersLoading && <p className="muted">Проверка адаптеров…</p>}
        {adaptersError && <p className="error">Ошибка загрузки адаптеров: {adaptersError}</p>}
        {adapters && (
          <div className="adapters-grid">
            {adapters.map((adapter) => {
              const cursor = cursorBySource.get(adapter.source);
              const available = adapter.status === 'available';
              return (
                <div key={adapter.source} className="panel-card">
                  <div className="panel-card__head">
                    <strong>{SOURCE_LABELS[adapter.source] ?? adapter.source}</strong>
                    <span className={`badge badge--${adapter.status}`}>
                      {ADAPTER_STATUS_RU[adapter.status] ?? adapter.status}
                    </span>
                  </div>
                  {adapter.detail && <p className="muted small">{adapter.detail}</p>}
                  <p className="muted small">
                    Последняя синхронизация: {formatDateTime(cursor?.last_synced_at)}
                    {cursor ? ` · полнота: ${cursor.completeness}` : ''}
                  </p>
                  {adapter.source === 'tmdb' && (
                    <form className="inline-form" onSubmit={handleSaveTmdbKey}>
                      <input
                        type="password"
                        aria-label="API-ключ или токен TMDB"
                        placeholder="Вставьте API-ключ или Read Access Token TMDB…"
                        value={tmdbKeyInput}
                        onChange={(e) => setTmdbKeyInput(e.target.value)}
                      />
                      <button type="submit" disabled={busyKey !== null}>
                        {busyKey === 'tmdb-key' ? 'Сохранение…' : 'Сохранить ключ'}
                      </button>
                    </form>
                  )}
                  <div className="panel-card__actions">
                    {adapter.source === 'tmdb' ? (
                      <>
                        {TMDB_SYNC_CATEGORIES.map((cat) => (
                          <button
                            key={cat.code}
                            type="button"
                            disabled={!available || busyKey !== null}
                            onClick={() => handleQuickSync('tmdb', cat.code)}
                          >
                            {busyKey === `sync:tmdb:${cat.code}`
                              ? 'Синхронизация…'
                              : `Обновить: ${cat.label}`}
                          </button>
                        ))}
                        <button
                          type="button"
                          className="btn-secondary"
                          disabled={!available || busyKey !== null}
                          onClick={() => handleQuickSync('tmdb')}
                        >
                          {busyKey === 'sync:tmdb' ? 'Синхронизация…' : 'Обновить всё (TMDB)'}
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        disabled={!available || busyKey !== null}
                        onClick={() => handleQuickSync(adapter.source)}
                      >
                        {busyKey === `sync:${adapter.source}` ? 'Синхронизация…' : 'Обновить базу'}
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>

      <ExternalCatalogSearch defaultSource="steam" />

      <section className="section-block panel-card">
        <h2>Новая задача импорта</h2>
        <div className="form-grid">
          <label>
            Источник
            <select value={source} onChange={(e) => setSource(e.target.value)}>
              <option value="tmdb">TMDB (Фильмы, сериалы, мультфильмы, аниме)</option>
              <option value="steam">Steam (PC-игры)</option>
              <option value="mangadex">MangaDex (Манга, манхва, комиксы)</option>
            </select>
          </label>
          {source === 'tmdb' && (
            <label>
              Категория TMDB
              <select
                value={tmdbCategory}
                onChange={(e) => setTmdbCategory(e.target.value as CategoryCode | '')}
              >
                <option value="">Все категории</option>
                {TMDB_SYNC_CATEGORIES.map((cat) => (
                  <option key={cat.code} value={cat.code}>
                    {cat.label}
                  </option>
                ))}
              </select>
            </label>
          )}
          <label>
            Режим
            <select
              value={scope}
              onChange={(e) => setScope(e.target.value as 'popular' | 'incremental')}
            >
              <option value="popular">Популярное (popular)</option>
              <option value="incremental">Обновление с последней синхронизации (incremental)</option>
            </select>
          </label>
          <label>
            Макс. записей
            <input
              type="number"
              min={1}
              max={1000}
              value={maxItems}
              onChange={(e) => setMaxItems(Math.max(1, Math.min(1000, Number(e.target.value) || 40)))}
            />
          </label>
        </div>
        <p className="muted small" style={{ marginTop: '8px', marginBottom: 0 }}>
          Количество страниц и запросов к API рассчитывается автоматически под выбранный лимит записей.
        </p>
        <div className="panel-card__actions">
          <button
            type="button"
            disabled={busyKey !== null}
            onClick={() => handleCreateJob(true)}
          >
            {busyKey === 'create-run' ? 'Запуск…' : 'Создать и запустить'}
          </button>
          <button
            type="button"
            disabled={busyKey !== null}
            onClick={() => handleCreateJob(false)}
          >
            {busyKey === 'create' ? 'Создание…' : 'Создать в очереди'}
          </button>
        </div>
      </section>

      <section className="section-block">
        <h2>Задачи импорта</h2>
        {jobsError && <p className="error">Ошибка загрузки задач: {jobsError}</p>}
        {jobsData && jobsData.items.length === 0 && (
          <p className="muted">Задачи импорта ещё не создавались.</p>
        )}
        {jobsData && jobsData.items.length > 0 && (
          <div className="jobs-list">
            {jobsData.items.map((job) => {
              const progressPct =
                job.max_items > 0 ? Math.min(100, Math.round((job.items_seen / job.max_items) * 100)) : 0;
              const isTerminal = ['completed', 'cancelled', 'failed'].includes(job.status);
              return (
                <article key={job.id} className="panel-card">
                  <div className="panel-card__head">
                    <div>
                      <strong>
                        {job.source.toUpperCase()} · {job.scope}
                      </strong>{' '}
                      <span className="muted small">#{job.id.slice(0, 8)}</span>
                    </div>
                    <span className={`badge badge--job-${job.status}`}>
                      {JOB_STATUS_RU[job.status] ?? job.status}
                    </span>
                  </div>
                  <div className="progress-track" aria-label="Прогресс импорта">
                    <div className="progress-fill" style={{ width: `${progressPct}%` }} />
                  </div>
                  <p className="muted small">
                    Записей: {job.items_seen}/{job.max_items} · Добавлено: {job.items_imported} ·
                    Обновлено: {job.items_existing} · Пропущено: {job.items_skipped} · Ошибок:{' '}
                    {job.items_failed} · запросов: {job.pages_fetched}
                  </p>
                  {job.errors.length > 0 && (
                    <ul className="error-list">
                      {job.errors.map((err, idx) => (
                        <li key={idx}>
                          [{err.stage}/{err.kind}] {err.message}
                        </li>
                      ))}
                    </ul>
                  )}
                  <div className="panel-card__actions">
                    {!isTerminal && (
                      <>
                        <button
                          type="button"
                          disabled={busyKey !== null}
                          onClick={() => handleJobAction(job.id, 'step')}
                        >
                          Шаг
                        </button>
                        <button
                          type="button"
                          disabled={busyKey !== null}
                          onClick={() => handleJobAction(job.id, 'run')}
                        >
                          Запустить
                        </button>
                        {job.status !== 'paused' && (
                          <button
                            type="button"
                            disabled={busyKey !== null}
                            onClick={() => handleJobAction(job.id, 'pause')}
                          >
                            Пауза
                          </button>
                        )}
                        <button
                          type="button"
                          disabled={busyKey !== null}
                          onClick={() => handleJobAction(job.id, 'cancel')}
                        >
                          Отменить
                        </button>
                      </>
                    )}
                    <span className="muted small">Обновлено: {formatDateTime(job.updated_at)}</span>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </section>

      <section className="section-block">
        <h2>История синхронизаций</h2>
        {!history || history.length === 0 ? (
          <p className="muted">История синхронизаций пока пуста.</p>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Источник</th>
                  <th>Режим</th>
                  <th>Статус</th>
                  <th>Добавлено</th>
                  <th>Обновлено</th>
                  <th>Пропущено</th>
                  <th>Ошибок</th>
                  <th>Время</th>
                </tr>
              </thead>
              <tbody>
                {history.map((entry) => (
                  <tr key={entry.id}>
                    <td>{entry.source}</td>
                    <td>{entry.scope}</td>
                    <td>{entry.status}</td>
                    <td>{entry.items_imported}</td>
                    <td>{entry.items_existing}</td>
                    <td>{entry.items_skipped}</td>
                    <td>{entry.items_failed}</td>
                    <td>{formatDateTime(entry.finished_at ?? entry.started_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );

  return embedded ? <div className="settings-embedded">{content}</div> : <main className="page">{content}</main>;
}
