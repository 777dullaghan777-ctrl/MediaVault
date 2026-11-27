import { useState } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../api/client';
import {
  STATUS_LABELS_RU,
  STATUS_SHORT_LABELS_RU,
  statusesForCategory,
  type LibraryStatus,
  type RecommendationItem,
  type RecommendationTargetType,
} from '../api/types';
import { CATEGORY_LABELS } from '../components/CategoryNav';
import { MediaImage } from '../components/MediaImage';
import { useAsync } from '../hooks/useAsync';
import { STATUS_ICONS, truncate } from '../lib/mediaView';

const TARGET_OPTIONS: Array<{ code: RecommendationTargetType; label: string }> = [
  { code: 'game', label: '🎮 Игры (PC)' },
  { code: 'anime', label: '⛩️ Аниме' },
  { code: 'movie', label: '🎬 Фильмы' },
  { code: 'series', label: '📺 Сериалы' },
  { code: 'animation', label: '🎨 Мультфильмы' },
  { code: 'manga', label: '📚 Манга / Комиксы' },
];

export function RecommendationsPage() {
  const [profileReloadKey, setProfileReloadKey] = useState(0);
  const {
    data: profile,
    loading: profileLoading,
    error: profileError,
  } = useAsync(() => api.getRecommendationProfile(), [profileReloadKey]);

  const [targetType, setTargetType] = useState<RecommendationTargetType>('game');
  const [customWish, setCustomWish] = useState('');
  const [loadingRecs, setLoadingRecs] = useState(false);
  const [recError, setRecError] = useState<string | null>(null);
  const [items, setItems] = useState<RecommendationItem[]>([]);
  const [seenByTarget, setSeenByTarget] = useState<Record<string, string[]>>({});
  const [lastPrompt, setLastPrompt] = useState<string | null>(null);
  const [showRatedList, setShowRatedList] = useState(false);
  const [showPrompt, setShowPrompt] = useState(false);
  const [copiedPrompt, setCopiedPrompt] = useState(false);

  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [savingMediaId, setSavingMediaId] = useState<number | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  async function requestRecommendations(appendSeen: boolean) {
    setLoadingRecs(true);
    setRecError(null);
    setNotice(null);
    const currentSeen = appendSeen ? (seenByTarget[targetType] ?? []) : [];
    try {
      const response = await api.generateRecommendations({
        target_type: targetType,
        count: 10,
        custom_wish: customWish.trim() || null,
        exclude_titles: currentSeen,
      });
      setItems(response.items);
      setLastPrompt(response.prompt_used);
      const newTitles = response.items.flatMap((it) =>
        [it.title_ru, it.title_original].filter((x): x is string => Boolean(x)),
      );
      setSeenByTarget((prev) => ({
        ...prev,
        [targetType]: Array.from(new Set([...currentSeen, ...newTitles])),
      }));
    } catch (err) {
      setRecError(err instanceof Error ? err.message : 'Не удалось получить рекомендации');
    } finally {
      setLoadingRecs(false);
    }
  }

  async function handleProfileRatingChange(mediaId: number, nextScore: number) {
    setSavingMediaId(mediaId);
    try {
      await api.updateLibrary(mediaId, { user_rating: nextScore });
      setProfileReloadKey((k) => k + 1);
    } catch (err) {
      setRecError(err instanceof Error ? err.message : 'Не удалось обновить оценку');
    } finally {
      setSavingMediaId(null);
    }
  }

  async function handleAddRecommendation(
    item: RecommendationItem,
    idx: number,
    initialStatus?: LibraryStatus,
  ) {
    const key = `add:${idx}`;
    setBusyKey(key);
    setRecError(null);
    setNotice(null);
    try {
      let savedMediaId = item.existing_media_id;
      let savedTitle = item.title_ru;
      if (!savedMediaId) {
        if (item.external_source && item.external_id) {
          const created = await api.addExternalItem({
            external_source: item.external_source,
            external_id: item.external_id,
            category: item.category,
            title_ru: item.title_ru,
            title_original: item.title_original,
            title_en: item.title_en,
            description: item.description,
            release_date: item.release_date,
            release_year: item.release_year,
            image_url: item.image_url,
            rating: item.rating,
            logo_url: item.logo_url,
            backdrop_url: item.backdrop_url,
            screenshots: item.screenshots,
            source_format: item.source_format,
            publication_status: item.publication_status,
          });
          savedMediaId = created.id;
          savedTitle = created.title_ru;
        } else {
          const created = await api.createMedia({
            category: item.category,
            title_ru: item.title_ru,
            title_original: item.title_original,
            title_en: item.title_en,
            description: item.description,
            release_date: item.release_date,
            release_year: item.release_year,
            image_url: item.image_url,
            rating: item.rating,
            logo_url: item.logo_url,
            backdrop_url: item.backdrop_url,
            screenshots: item.screenshots,
            publication_status: item.publication_status,
          });
          savedMediaId = created.id;
          savedTitle = created.title_ru;
        }
      }

      let nextStatus: LibraryStatus | null = item.existing_status;
      let nextRating: number | null = item.existing_user_rating;
      if (initialStatus && savedMediaId) {
        const updatedLib = await api.updateLibrary(savedMediaId, { status: initialStatus });
        nextStatus = initialStatus;
        nextRating =
          updatedLib.user_rating !== undefined
            ? updatedLib.user_rating
            : initialStatus === 'watched' || initialStatus === 'played' || initialStatus === 'read'
              ? 5
              : null;
      }

      setItems((prev) =>
        prev.map((row, i) =>
          i === idx
            ? {
                ...row,
                existing_media_id: savedMediaId,
                existing_status: nextStatus,
                existing_user_rating: nextRating,
              }
            : row,
        ),
      );
      setNotice(`Добавлено в базу: «${savedTitle}»`);
      setProfileReloadKey((k) => k + 1);
    } catch (err) {
      setRecError(err instanceof Error ? err.message : 'Не удалось добавить в базу');
    } finally {
      setBusyKey(null);
    }
  }

  async function handleStatusToggle(item: RecommendationItem, idx: number, target: LibraryStatus) {
    const mediaId = item.existing_media_id;
    if (!mediaId) return;
    const prevStatus = item.existing_status;
    const prevRating = item.existing_user_rating;
    const nextStatus = prevStatus === target ? null : target;
    const nextCompleted =
      nextStatus === 'watched' || nextStatus === 'played' || nextStatus === 'read';
    const nextRating = nextCompleted ? (prevRating ?? 5) : null;

    setSavingMediaId(mediaId);
    setItems((prev) =>
      prev.map((row, i) =>
        i === idx
          ? { ...row, existing_status: nextStatus, existing_user_rating: nextRating }
          : row,
      ),
    );
    try {
      const updated = await api.updateLibrary(mediaId, { status: nextStatus });
      if (updated.user_rating !== undefined) {
        setItems((prev) =>
          prev.map((row, i) =>
            i === idx ? { ...row, existing_user_rating: updated.user_rating ?? null } : row,
          ),
        );
      }
      setProfileReloadKey((k) => k + 1);
    } catch (err) {
      setItems((prev) =>
        prev.map((row, i) =>
          i === idx
            ? { ...row, existing_status: prevStatus, existing_user_rating: prevRating }
            : row,
        ),
      );
      setRecError(err instanceof Error ? err.message : 'Не удалось изменить статус');
    } finally {
      setSavingMediaId(null);
    }
  }

  async function handleItemRatingChange(item: RecommendationItem, idx: number, nextScore: number) {
    const mediaId = item.existing_media_id;
    if (!mediaId) return;
    const prevRating = item.existing_user_rating ?? 5;
    setSavingMediaId(mediaId);
    setItems((prev) =>
      prev.map((row, i) => (i === idx ? { ...row, existing_user_rating: nextScore } : row)),
    );
    try {
      await api.updateLibrary(mediaId, { user_rating: nextScore });
      setProfileReloadKey((k) => k + 1);
    } catch (err) {
      setItems((prev) =>
        prev.map((row, i) => (i === idx ? { ...row, existing_user_rating: prevRating } : row)),
      );
      setRecError(err instanceof Error ? err.message : 'Не удалось изменить оценку');
    } finally {
      setSavingMediaId(null);
    }
  }

  async function handleFavoriteToggle(item: RecommendationItem, idx: number) {
    const mediaId = item.existing_media_id;
    if (!mediaId) return;
    const prevFav = item.existing_is_favorite;
    const nextFav = !prevFav;
    setSavingMediaId(mediaId);
    setItems((prev) =>
      prev.map((row, i) => (i === idx ? { ...row, existing_is_favorite: nextFav } : row)),
    );
    try {
      await api.updateLibrary(mediaId, { is_favorite: nextFav });
      setProfileReloadKey((k) => k + 1);
    } catch (err) {
      setItems((prev) =>
        prev.map((row, i) => (i === idx ? { ...row, existing_is_favorite: prevFav } : row)),
      );
      setRecError(err instanceof Error ? err.message : 'Не удалось изменить избранное');
    } finally {
      setSavingMediaId(null);
    }
  }

  const promptToDisplay = lastPrompt ?? profile?.prompt_preview ?? '';

  return (
    <main className="page">
      <div className="page-header">
        <div>
          <h1>Рекомендации ИИ</h1>
          <p className="muted">
            Персональный подбор 10 рекомендаций (5 точных попаданий + 5 неожиданных открытий) через{' '}
            <strong>{profile?.model ?? 'ИИ'}</strong> на основе ваших оценок в библиотеке и
            текущего пожелания.
          </p>
        </div>
      </div>

      {profileLoading && <p className="muted">Загрузка вкусового профиля…</p>}
      {profileError && <p className="error">Ошибка профиля: {profileError}</p>}

      {profile && (
        <section className="panel-card section-block" aria-label="Вкусовой профиль">
          <div className="panel-card__head">
            <h2>Ваш вкусовой профиль</h2>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
              <span className="badge badge--available">{profile.model}</span>
              <Link to="/settings?tab=ai" className="small">
                ⚙️ Сменить модель →
              </Link>
            </div>
          </div>
          <p className="muted small">
            Оценено («Смотрел» / «Играл» / «Читал»): <strong>{profile.rated_count}</strong> · Средняя оценка:{' '}
            <strong>{profile.average_rating !== null ? `${profile.average_rating}/10` : '—'}</strong>{' '}
            · Исключено из предложки (все тайтлы со статусами): <strong>{profile.excluded_count}</strong>
          </p>
          <div className="panel-card__actions" style={{ marginTop: '0.6rem' }}>
            <button type="button" onClick={() => setShowRatedList((v) => !v)}>
              {showRatedList
                ? 'Скрыть мои оценки'
                : `Мои оценки «Смотрел / Играл / Читал» (${profile.rated_count})`}
            </button>
            <button type="button" onClick={() => setShowPrompt((v) => !v)}>
              {showPrompt ? 'Скрыть промпт для нейронки' : 'Показать промпт для нейронки'}
            </button>
          </div>

          {showRatedList && (
            <div style={{ marginTop: '0.9rem', display: 'grid', gap: '0.45rem' }}>
              {profile.rated_items.map((r) => (
                <div key={r.media_id} className="rated-profile-row">
                  <div>
                    <Link to={`/media/${r.media_id}`}>
                      <strong>{r.title_ru}</strong>
                    </Link>{' '}
                    <span className="muted small">
                      ({CATEGORY_LABELS[r.category as keyof typeof CATEGORY_LABELS] ?? r.category}
                      {r.release_year ? `, ${r.release_year}` : ''})
                    </span>
                    {r.is_favorite && <span title="Избранное"> ★</span>}
                  </div>
                  <label
                    style={{ display: 'inline-flex', alignItems: 'center', gap: '0.35rem', fontSize: '0.85rem' }}
                  >
                    <span>Оценка:</span>
                    <select
                      value={r.user_rating}
                      disabled={savingMediaId === r.media_id}
                      onChange={(e) => void handleProfileRatingChange(r.media_id, Number(e.target.value))}
                    >
                      {Array.from({ length: 11 }, (_, idx) => (
                        <option key={idx} value={idx}>
                          {idx}/10
                        </option>
                      ))}
                    </select>
                  </label>
                </div>
              ))}
            </div>
          )}

          {showPrompt && (
            <div style={{ marginTop: '0.9rem' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '0.4rem' }}>
                <span className="muted small">
                  Структурированный промпт, отправляемый нейросети (профиль вкусов, баланс 5/5, хотелка и список исключений):
                </span>
                <button
                  type="button"
                  onClick={() => {
                    void navigator.clipboard.writeText(promptToDisplay);
                    setCopiedPrompt(true);
                    setTimeout(() => setCopiedPrompt(false), 2000);
                  }}
                >
                  {copiedPrompt ? '✓ Скопировано' : 'Скопировать промпт'}
                </button>
              </div>
              <textarea
                readOnly
                value={promptToDisplay}
                rows={10}
                style={{ width: '100%', fontFamily: 'monospace', fontSize: '0.8rem' }}
              />
            </div>
          )}
        </section>
      )}

      <section className="panel-card section-block" aria-label="Запрос рекомендаций">
        <h2>Что подобрать?</h2>
        <div
          style={{
            display: 'flex',
            flexWrap: 'wrap',
            gap: '0.5rem',
            marginTop: '0.6rem',
            marginBottom: '0.8rem',
          }}
        >
          {TARGET_OPTIONS.map((opt) => (
            <button
              key={opt.code}
              type="button"
              className={targetType === opt.code ? 'active' : ''}
              disabled={loadingRecs}
              onClick={() => setTargetType(opt.code)}
            >
              {opt.label}
            </button>
          ))}
        </div>

        <div className="inline-form">
          <input
            type="text"
            aria-label="Дополнительное пожелание"
            placeholder="Пожелание (необязательно): например, хочу комедию, психологический триллер, киберпанк…"
            value={customWish}
            onChange={(e) => setCustomWish(e.target.value)}
          />
          <button
            type="button"
            disabled={loadingRecs}
            onClick={() => void requestRecommendations(false)}
          >
            {loadingRecs ? `Подбираем (${profile?.model ?? 'ИИ'})…` : '✨ Получить 10 рекомендаций'}
          </button>
          {items.length > 0 && (
            <button
              type="button"
              disabled={loadingRecs}
              onClick={() => void requestRecommendations(true)}
              title="Запросить ещё 10 новых вариантов, исключив уже показанные"
            >
              {loadingRecs ? 'Генерация…' : '🔄 Предложить другое'}
            </button>
          )}
        </div>

        {recError && <p className="error" style={{ marginTop: '0.6rem' }}>{recError}</p>}
        {notice && <div className="banner banner--success" style={{ marginTop: '0.6rem' }}>{notice}</div>}
      </section>

      {items.length > 0 && (
        <section className="section-block" aria-label="Список рекомендаций">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.75rem' }}>
            <h2>Подобранные рекомендации ({items.length})</h2>
            <button
              type="button"
              disabled={loadingRecs}
              onClick={() => void requestRecommendations(true)}
            >
              {loadingRecs ? 'Подбираем новые…' : '🔄 Предложить другое (новые 10)'}
            </button>
          </div>

          <div className="external-search-results">
            {items.map((item, idx) => {
              const key = `${item.external_source ?? 'ai'}:${item.external_id ?? item.title_ru}:${idx}`;
              const isAdding = busyKey === `add:${idx}`;
              const categoryLabel =
                CATEGORY_LABELS[item.category as keyof typeof CATEGORY_LABELS] ?? item.category;
              const wantStatus: LibraryStatus =
                item.category === 'game'
                  ? 'want_to_play'
                  : item.category === 'manga'
                    ? 'want_to_read'
                    : 'want_to_watch';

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
                      <strong>
                        {idx + 1}. {item.title_ru}
                      </strong>
                      <span className="badge">{categoryLabel}</span>
                      {item.recommendation_kind === 'hit' && (
                        <span className="badge badge--available" title="Надёжное попадание во вкусы">
                          🎯 Вкус
                        </span>
                      )}
                      {item.recommendation_kind === 'unexpected' && (
                        <span className="badge" title="Неожиданное открытие">
                          🎲 Неожиданное
                        </span>
                      )}
                      {typeof item.rating === 'number' ? (
                        <span className="badge badge--available">★ {item.rating.toFixed(1)}</span>
                      ) : (
                        item.audience_rating_text && (
                          <span className="badge badge--available">{item.audience_rating_text}</span>
                        )
                      )}
                    </div>
                    {item.title_original && item.title_original !== item.title_ru && (
                      <p className="muted small external-search-card__sub">{item.title_original}</p>
                    )}
                    <p className="muted small external-search-card__sub">
                      {item.release_date ?? item.release_year ?? 'Год не указан'}
                      {item.genres ? ` · ${item.genres}` : ''}
                      {item.completion_info ? ` · ${item.completion_info}` : ''}
                      {item.external_source && item.external_id
                        ? ` · ${item.external_source.toUpperCase()} (${item.external_id})`
                        : ''}
                    </p>
                    <p className="rec-reason-box">
                      💡 <strong>Почему вам понравится:</strong> {item.reason}
                    </p>
                    {item.risks && (
                      <p className="rec-risk-box">
                        ⚠️ <strong>Возможные риски:</strong> {item.risks}
                      </p>
                    )}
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
                          <div className="media-card__quick-actions" style={{ marginTop: 0 }}>
                            {statusesForCategory(item.category).map((statusCode) => {
                              const active = item.existing_status === statusCode;
                              return (
                                <button
                                  key={statusCode}
                                  type="button"
                                  className={`media-card__status-btn ${active ? 'active' : ''}`}
                                  disabled={savingMediaId === item.existing_media_id}
                                  title={
                                    active
                                      ? `${STATUS_LABELS_RU[statusCode]} (нажмите, чтобы снять)`
                                      : STATUS_LABELS_RU[statusCode]
                                  }
                                  onClick={() => void handleStatusToggle(item, idx, statusCode)}
                                >
                                  {STATUS_ICONS[statusCode]} {STATUS_SHORT_LABELS_RU[statusCode]}
                                </button>
                              );
                            })}
                            <button
                              type="button"
                              className={`media-card__status-btn media-card__fav-btn ${item.existing_is_favorite ? 'active' : ''}`}
                              disabled={savingMediaId === item.existing_media_id}
                              title={item.existing_is_favorite ? 'Убрать из избранного' : 'В избранное'}
                              onClick={() => void handleFavoriteToggle(item, idx)}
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
                                  disabled={savingMediaId === item.existing_media_id}
                                  value={item.existing_user_rating ?? 5}
                                  onChange={(e) => void handleItemRatingChange(item, idx, Number(e.target.value))}
                                  style={{ padding: '0.15rem 0.3rem', fontSize: '0.8rem' }}
                                >
                                  {Array.from({ length: 11 }, (_, score) => (
                                    <option key={score} value={score}>
                                      {score}/10
                                    </option>
                                  ))}
                                </select>
                              </label>
                            )}
                          </div>
                        </>
                      ) : (
                        <>
                          <button
                            type="button"
                            disabled={busyKey !== null}
                            onClick={() => void handleAddRecommendation(item, idx, wantStatus)}
                          >
                            {isAdding ? 'Добавление…' : `+ В базу («${STATUS_SHORT_LABELS_RU[wantStatus]}»)`}
                          </button>
                          <button
                            type="button"
                            className="btn-secondary"
                            disabled={busyKey !== null}
                            onClick={() => void handleAddRecommendation(item, idx)}
                          >
                            + Просто добавить в базу
                          </button>
                        </>
                      )}
                    </div>
                  </div>
                </article>
              );
            })}
          </div>
        </section>
      )}
    </main>
  );
}
