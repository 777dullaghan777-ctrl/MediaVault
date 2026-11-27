import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../api/client';
import {
  STATUS_LABELS_RU,
  STATUS_SHORT_LABELS_RU,
  statusesForCategory,
  type ExternalSearchResultItem,
  type LibraryStatus,
  type MediaItem,
} from '../api/types';
import { recordLibraryMutation } from '../lib/listStateCache';
import { STATUS_ICONS, publicationStatusLabel, sourceFormatLabel, truncate } from '../lib/mediaView';
import { CATEGORY_LABELS } from './CategoryNav';
import { MediaImage } from './MediaImage';

export type ExternalSourceCode = 'steam' | 'tmdb' | 'mangadex';

interface Props {
  defaultSource?: ExternalSourceCode;
  initialQuery?: string;
  onImported?: (item: MediaItem) => void;
  onClose?: () => void;
}

const SOURCE_OPTIONS: Array<{ code: ExternalSourceCode; label: string; placeholder: string }> = [
  {
    code: 'steam',
    label: 'Steam (PC-игры)',
    placeholder: 'Название игры, AppID или ссылка store.steampowered.com/app/…',
  },
  {
    code: 'tmdb',
    label: 'TMDB (Фильмы, сериалы, мультфильмы, аниме)',
    placeholder: 'Название фильма/сериала/аниме или ссылка themoviedb.org/…',
  },
  {
    code: 'mangadex',
    label: 'MangaDex (Манга, манхва, комиксы)',
    placeholder: 'Название манги/манхвы/комикса или ссылка mangadex.org/title/…',
  },
];

export function ExternalCatalogSearch({
  defaultSource = 'tmdb',
  initialQuery = '',
  onImported,
  onClose,
}: Props) {
  const [source, setSource] = useState<ExternalSourceCode>(defaultSource);
  const [queryText, setQueryText] = useState(initialQuery);
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [searchedQuery, setSearchedQuery] = useState<string | null>(null);
  const [results, setResults] = useState<ExternalSearchResultItem[]>([]);
  const [addingKey, setAddingKey] = useState<string | null>(null);
  const [savingLibraryId, setSavingLibraryId] = useState<number | null>(null);
  const [notice, setNotice] = useState<{ id: number; title: string } | null>(null);

  useEffect(() => {
    setSource(defaultSource);
  }, [defaultSource]);

  useEffect(() => {
    if (initialQuery && !queryText) {
      setQueryText(initialQuery);
    }
  }, [initialQuery]);

  const activeSourceMeta =
    SOURCE_OPTIONS.find((opt) => opt.code === source) ?? SOURCE_OPTIONS[0];

  async function handleSearch(e: React.FormEvent) {
    e.preventDefault();
    const trimmed = queryText.trim();
    if (!trimmed) {
      setSearchError('Введите название, ID или ссылку для поиска.');
      return;
    }
    setSearching(true);
    setSearchError(null);
    setNotice(null);
    try {
      const response = await api.searchExternal(source, trimmed, 10);
      setResults(response.items);
      setSearchedQuery(trimmed);
    } catch (err) {
      setSearchError(err instanceof Error ? err.message : 'Не удалось выполнить поиск');
      setResults([]);
    } finally {
      setSearching(false);
    }
  }

  async function handleAdd(item: ExternalSearchResultItem) {
    const itemKey = `${item.external_source}:${item.external_id}:${item.category}`;
    setAddingKey(itemKey);
    setSearchError(null);
    setNotice(null);
    try {
      const {
        existing_media_id: _unused,
        existing_status: _unusedStatus,
        existing_user_rating: _unusedRating,
        existing_is_favorite: _unusedFav,
        ...payload
      } = item;
      const saved = await api.addExternalItem(payload);
      setResults((prev) =>
        prev.map((row) =>
          row.external_source === item.external_source &&
          row.external_id === item.external_id &&
          row.category === item.category
            ? {
                ...row,
                existing_media_id: saved.id,
                existing_status: saved.library.status,
                existing_user_rating: saved.library.user_rating ?? null,
                existing_is_favorite: saved.library.is_favorite,
              }
            : row,
        ),
      );
      setNotice({ id: saved.id, title: saved.title_ru });
      onImported?.(saved);
    } catch (err) {
      setSearchError(err instanceof Error ? err.message : 'Не удалось добавить произведение в базу');
    } finally {
      setAddingKey(null);
    }
  }

  async function handleStatusToggle(item: ExternalSearchResultItem, target: LibraryStatus) {
    const mediaId = item.existing_media_id;
    if (!mediaId) return;
    const prevStatus = item.existing_status ?? null;
    const prevRating = item.existing_user_rating ?? null;
    const nextStatus = prevStatus === target ? null : target;
    const nextCompleted =
      nextStatus === 'watched' || nextStatus === 'played' || nextStatus === 'read';
    const nextRating = nextCompleted ? (prevRating ?? 5) : null;
    setSavingLibraryId(mediaId);
    setResults((prev) =>
      prev.map((row) =>
        row.existing_media_id === mediaId
          ? { ...row, existing_status: nextStatus, existing_user_rating: nextRating }
          : row,
      ),
    );
    try {
      const updated = await api.updateLibrary(mediaId, { status: nextStatus });
      const resolvedRating = updated.user_rating !== undefined ? updated.user_rating : nextRating;
      if (updated.user_rating !== undefined) {
        setResults((prev) =>
          prev.map((row) =>
            row.existing_media_id === mediaId ? { ...row, existing_user_rating: updated.user_rating } : row,
          ),
        );
      }
      recordLibraryMutation(mediaId, { status: nextStatus, user_rating: resolvedRating });
    } catch (err) {
      setResults((prev) =>
        prev.map((row) =>
          row.existing_media_id === mediaId
            ? { ...row, existing_status: prevStatus, existing_user_rating: prevRating }
            : row,
        ),
      );
      setSearchError(err instanceof Error ? err.message : 'Не удалось обновить статус');
    } finally {
      setSavingLibraryId(null);
    }
  }

  async function handleRatingChange(item: ExternalSearchResultItem, nextVal: number) {
    const mediaId = item.existing_media_id;
    if (!mediaId) return;
    const prevRating = item.existing_user_rating ?? 5;
    setSavingLibraryId(mediaId);
    setResults((prev) =>
      prev.map((row) =>
        row.existing_media_id === mediaId ? { ...row, existing_user_rating: nextVal } : row,
      ),
    );
    try {
      await api.updateLibrary(mediaId, { user_rating: nextVal });
      recordLibraryMutation(mediaId, { user_rating: nextVal });
    } catch (err) {
      setResults((prev) =>
        prev.map((row) =>
          row.existing_media_id === mediaId ? { ...row, existing_user_rating: prevRating } : row,
        ),
      );
      setSearchError(err instanceof Error ? err.message : 'Не удалось обновить оценку');
    } finally {
      setSavingLibraryId(null);
    }
  }

  async function handleFavoriteToggle(item: ExternalSearchResultItem) {
    const mediaId = item.existing_media_id;
    if (!mediaId) return;
    const prevFav = Boolean(item.existing_is_favorite);
    const nextFav = !prevFav;
    setSavingLibraryId(mediaId);
    setResults((prev) =>
      prev.map((row) =>
        row.existing_media_id === mediaId ? { ...row, existing_is_favorite: nextFav } : row,
      ),
    );
    try {
      await api.updateLibrary(mediaId, { is_favorite: nextFav });
      recordLibraryMutation(mediaId, { is_favorite: nextFav });
    } catch (err) {
      setResults((prev) =>
        prev.map((row) =>
          row.existing_media_id === mediaId ? { ...row, existing_is_favorite: prevFav } : row,
        ),
      );
      setSearchError(err instanceof Error ? err.message : 'Не удалось обновить избранное');
    } finally {
      setSavingLibraryId(null);
    }
  }

  return (
    <section className="panel-card section-block" aria-label="Поиск во внешних каталогах">
      <div className="panel-card__head">
        <h2>Поиск в оригинальных каталогах (Steam / TMDB / MangaDex)</h2>
        {onClose && (
          <button type="button" onClick={onClose}>
            Закрыть
          </button>
        )}
      </div>
      <p className="muted small">
        Если нужного произведения ещё нет в локальной базе, найдите его по названию или вставьте
        прямую ссылку/ID с сайта источника и добавьте в каталог.
      </p>

      <form className="inline-form" onSubmit={handleSearch}>
        <select
          aria-label="Внешний каталог"
          value={source}
          onChange={(e) => {
            setSource(e.target.value as ExternalSourceCode);
            setResults([]);
            setSearchedQuery(null);
            setSearchError(null);
          }}
        >
          {SOURCE_OPTIONS.map((opt) => (
            <option key={opt.code} value={opt.code}>
              {opt.label}
            </option>
          ))}
        </select>
        <input
          type="search"
          aria-label="Запрос для поиска во внешнем каталоге"
          placeholder={activeSourceMeta.placeholder}
          value={queryText}
          onChange={(e) => setQueryText(e.target.value)}
        />
        <button type="submit" disabled={searching}>
          {searching ? 'Поиск…' : 'Найти'}
        </button>
      </form>

      {searchError && <p className="error">{searchError}</p>}
      {notice && (
        <div className="banner banner--success">
          Добавлено в базу: <Link to={`/media/${notice.id}`}>{notice.title}</Link>
        </div>
      )}

      {searchedQuery !== null && !searching && !searchError && results.length === 0 && (
        <p className="muted">
          По запросу «{searchedQuery}» ничего не найдено. Попробуйте английское название или
          прямую ссылку/ID с сайта.
        </p>
      )}

      {results.length > 0 && (
        <div className="external-search-results">
          {results.map((item) => {
            const key = `${item.external_source}:${item.external_id}:${item.category}`;
            const isAdding = addingKey === key;
            const categoryLabel =
              CATEGORY_LABELS[item.category as keyof typeof CATEGORY_LABELS] ?? item.category;
            return (
              <article key={key} className="external-search-card">
                <MediaImage
                  src={item.image_url}
                  alt={item.title_ru}
                  landscape={item.category === 'game'}
                  className="external-search-card__img"
                />
                <div className="external-search-card__body">
                  <div className="external-search-card__head">
                    <strong>{item.title_ru}</strong>
                    <span className="badge">{categoryLabel}</span>
                    {item.category === 'manga' && item.source_format && (
                      <span className="badge">{sourceFormatLabel(item.source_format)}</span>
                    )}
                    {item.publication_status && (
                      <span className="badge">{publicationStatusLabel(item.publication_status)}</span>
                    )}
                    {typeof item.rating === 'number' && (
                      <span className="badge badge--available">★ {item.rating.toFixed(1)}</span>
                    )}
                  </div>
                  {item.title_original && item.title_original !== item.title_ru && (
                    <p className="muted small external-search-card__sub">{item.title_original}</p>
                  )}
                  <p className="muted small external-search-card__sub">
                    {item.release_date ?? item.release_year ?? 'Дата неизвестна'} · ID:{' '}
                    {item.external_id}
                    {item.screenshots.length > 0 ? ` · скриншотов: ${item.screenshots.length}` : ''}
                  </p>
                  {item.description && (
                    <p className="muted small external-search-card__desc">
                      {truncate(item.description, 220)}
                    </p>
                  )}
                  <div className="panel-card__actions">
                    {item.existing_media_id ? (
                      <>
                        <Link className="btn-link" to={`/media/${item.existing_media_id}`}>
                          ✓ В базе · Открыть
                        </Link>
                        <button
                          type="button"
                          disabled={addingKey !== null}
                          onClick={() => void handleAdd(item)}
                        >
                          {isAdding ? 'Обновление…' : 'Обновить метаданные'}
                        </button>
                        <div className="media-card__quick-actions" style={{ marginTop: 0 }}>
                          {statusesForCategory(item.category).map((statusCode) => {
                            const active = item.existing_status === statusCode;
                            return (
                              <button
                                key={statusCode}
                                type="button"
                                className={`media-card__status-btn ${active ? 'active' : ''}`}
                                disabled={savingLibraryId === item.existing_media_id}
                                title={
                                  active
                                    ? `${STATUS_LABELS_RU[statusCode]} (нажмите, чтобы снять)`
                                    : STATUS_LABELS_RU[statusCode]
                                }
                                onClick={() => void handleStatusToggle(item, statusCode)}
                              >
                                {STATUS_ICONS[statusCode]} {STATUS_SHORT_LABELS_RU[statusCode]}
                              </button>
                            );
                          })}
                          <button
                            type="button"
                            className={`media-card__status-btn media-card__fav-btn ${item.existing_is_favorite ? 'active' : ''}`}
                            disabled={savingLibraryId === item.existing_media_id}
                            title={item.existing_is_favorite ? 'Убрать из избранного' : 'В избранное'}
                            onClick={() => void handleFavoriteToggle(item)}
                          >
                            {item.existing_is_favorite ? '★' : '☆'}
                          </button>
                          {(item.existing_status === 'watched' ||
                            item.existing_status === 'played' ||
                            item.existing_status === 'read') && (
                            <label
                              style={{ display: 'inline-flex', alignItems: 'center', gap: '0.25rem', fontSize: '0.8rem' }}
                              title="Ваша личная оценка от 0 до 10"
                            >
                              <span>Оценка:</span>
                              <select
                                aria-label="Моя оценка от 0 до 10"
                                disabled={savingLibraryId === item.existing_media_id}
                                value={item.existing_user_rating ?? 5}
                                onChange={(e) => void handleRatingChange(item, Number(e.target.value))}
                                style={{ padding: '0.15rem 0.3rem', fontSize: '0.8rem' }}
                              >
                                {Array.from({ length: 11 }, (_, idx) => (
                                  <option key={idx} value={idx}>
                                    {idx}/10
                                  </option>
                                ))}
                              </select>
                            </label>
                          )}
                        </div>
                      </>
                    ) : (
                      <button
                        type="button"
                        disabled={addingKey !== null}
                        onClick={() => void handleAdd(item)}
                      >
                        {isAdding ? 'Добавление…' : '+ Добавить в базу'}
                      </button>
                    )}
                  </div>
                </div>
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}
