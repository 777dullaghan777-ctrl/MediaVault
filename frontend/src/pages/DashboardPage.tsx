import { useState } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../api/client';
import { VISIBLE_CATEGORY_CODES, type AdapterInfo, type MediaItem } from '../api/types';
import { CreateMediaForm } from '../components/CreateMediaForm';
import { MediaCard } from '../components/MediaCard';
import { useAsync } from '../hooks/useAsync';
import { invalidateAllListSnapshots } from '../lib/listStateCache';
import { worksCountLabel } from '../lib/mediaView';

interface Props {
  names: Record<string, string>;
}

const SOURCE_LABELS: Record<string, string> = {
  steam: 'Steam (PC-игры)',
  anilist: 'AniList (Аниме)',
  tmdb: 'TMDB (Кино и сериалы)',
  mangadex: 'MangaDex (Манга, манхва, комиксы)',
};

const ADAPTER_STATUS_LABELS: Record<AdapterInfo['status'], string> = {
  available: 'Доступен',
  not_configured: 'Не настроен',
  not_implemented: 'Не реализован',
  error: 'Ошибка',
};

export function DashboardPage({ names }: Props) {
  const [reloadKey, setReloadKey] = useState(0);
  const [createOpen, setCreateOpen] = useState(false);
  const [createdItem, setCreatedItem] = useState<MediaItem | null>(null);
  const [syncingSource, setSyncingSource] = useState<string | null>(null);
  const [syncMessage, setSyncMessage] = useState<string | null>(null);
  const [syncError, setSyncError] = useState<string | null>(null);

  const {
    data: stats,
    loading: statsLoading,
    error: statsError,
    reload: reloadStats,
  } = useAsync(() => api.getStats(), [reloadKey]);

  const { data: adapters } = useAsync(() => api.listAdapters(), [reloadKey]);

  async function quickSync(source: string) {
    setSyncingSource(source);
    setSyncMessage(null);
    setSyncError(null);
    try {
      const job = await api.runSync({ source, max_items: 40 });
      setSyncMessage(
        `${SOURCE_LABELS[source] ?? source}: добавлено ${job.items_imported}, обновлено ${job.items_existing}, пропущено ${job.items_skipped}.`,
      );
      setReloadKey((k) => k + 1);
    } catch (err) {
      setSyncError(err instanceof Error ? err.message : 'Ошибка синхронизации');
    } finally {
      setSyncingSource(null);
    }
  }

  return (
    <main className="page">
      <div className="page-header">
        <div>
          <h1>MediaVault</h1>
          <p className="muted">
            Локальная медиатека: игры (PC), аниме, сериалы, фильмы, мультфильмы и манга/комиксы.
          </p>
        </div>
        <div className="page-header__actions">
          <button
            type="button"
            className={createOpen ? 'active' : 'btn-primary'}
            onClick={() => {
              setCreateOpen((open) => !open);
              setCreatedItem(null);
            }}
          >
            {createOpen ? 'Закрыть форму' : '+ Своя карточка'}
          </button>
          <Link to="/catalog" className="btn-link">
            Весь каталог
          </Link>
          <Link to="/settings?tab=imports" className="btn-link">
            Импорт
          </Link>
          <Link to="/settings?tab=backups" className="btn-link">
            Бэкапы
          </Link>
        </div>
      </div>

      {createdItem && (
        <div className="banner banner--success" style={{ marginBottom: '16px' }}>
          <span>Создана карточка «{createdItem.title_ru}».</span>{' '}
          <Link to={`/media/${createdItem.id}`}>Открыть карточку →</Link>
        </div>
      )}

      {createOpen && (
        <CreateMediaForm
          onCreated={(item) => {
            setCreatedItem(item);
            setCreateOpen(false);
            invalidateAllListSnapshots();
            setReloadKey((k) => k + 1);
          }}
          onCancel={() => setCreateOpen(false)}
        />
      )}

      {statsLoading && <p className="muted">Загрузка сводки…</p>}
      {statsError && (
        <div className="state state--error">
          <p>Не удалось загрузить статистику: {statsError}</p>
          <button type="button" onClick={reloadStats}>
            Повторить
          </button>
        </div>
      )}

      {stats && (
        <>
          <section className="stats-grid" aria-label="Сводка библиотеки">
            <Link to="/catalog" className="stat-card">
              <span className="stat-card__value">{stats.total}</span>
              <span className="stat-card__label">Всего в каталоге</span>
            </Link>
            <Link to="/catalog?is_favorite=true" className="stat-card">
              <span className="stat-card__value">{stats.favorites}</span>
              <span className="stat-card__label">★ Избранное</span>
            </Link>
            <div className="stat-card">
              <span className="stat-card__value">{stats.with_status}</span>
              <span className="stat-card__label">Со статусом</span>
            </div>
            <Link to="/catalog?status=no_status" className="stat-card">
              <span className="stat-card__value">{stats.without_status}</span>
              <span className="stat-card__label">Без статуса</span>
            </Link>
          </section>

          <section className="section-block">
            <h2>Категории</h2>
            <nav className="dashboard" aria-label="Категории медиатеки">
              {VISIBLE_CATEGORY_CODES.map((code) => (
                <Link key={code} to={`/category/${code}`} className="dashboard__tile">
                  <span className="dashboard__tile-title">{names[code] ?? code}</span>
                  <span className="dashboard__tile-count">
                    {worksCountLabel(stats.by_category[code] ?? 0)}
                  </span>
                </Link>
              ))}
            </nav>
          </section>
        </>
      )}

      {adapters && (
        <section className="section-block">
          <div className="section-head">
            <h2>Внешние источники</h2>
            <Link to="/settings?tab=imports">Управление импортом →</Link>
          </div>
          {syncMessage && <div className="banner banner--success">{syncMessage}</div>}
          {syncError && <div className="banner banner--error">{syncError}</div>}
          <div className="adapters-grid">
            {adapters.map((adapter) => {
              const available = adapter.status === 'available';
              return (
                <div key={adapter.source} className="panel-card">
                  <div className="panel-card__head">
                    <strong>{SOURCE_LABELS[adapter.source] ?? adapter.source}</strong>
                    <span className={`badge badge--${adapter.status}`}>
                      {ADAPTER_STATUS_LABELS[adapter.status] ?? adapter.status}
                    </span>
                  </div>
                  {adapter.detail && <p className="muted small">{adapter.detail}</p>}
                  <div className="panel-card__actions">
                    <button
                      type="button"
                      disabled={!available || syncingSource !== null}
                      onClick={() => quickSync(adapter.source)}
                    >
                      {syncingSource === adapter.source ? 'Синхронизация…' : 'Обновить базу'}
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}

      <section className="section-block">
        <div className="section-head">
          <h2>Недавние добавления</h2>
          <Link to="/catalog">Открыть каталог →</Link>
        </div>
        {stats && stats.recent_items.length > 0 ? (
          <div className="media-grid">
            {stats.recent_items.map((item) => (
              <MediaCard key={item.id} item={item} view="grid" showCategory />
            ))}
          </div>
        ) : (
          <div className="state state--empty">
            <p>
              Каталог пока пуст. Запустите импорт из внешнего источника в{' '}
              <Link to="/settings?tab=imports">Настройки → Импорт</Link> или добавьте произведение
              вручную в <Link to="/catalog">Каталоге</Link>.
            </p>
          </div>
        )}
      </section>
    </main>
  );
}
