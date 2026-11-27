import { useEffect, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { api } from '../api/client';
import {
  STATUS_LABELS_RU,
  STATUS_SHORT_LABELS_RU,
  statusesForCategory,
  type LibraryStatus,
  type MediaItem,
} from '../api/types';
import { useSettings } from '../context/SettingsContext';
import { recordLibraryMutation } from '../lib/listStateCache';
import {
  STATUS_ICONS,
  publicationStatusLabel,
  sourceFormatLabel,
  statusIcon,
  statusLabel,
  truncate,
} from '../lib/mediaView';
import { CATEGORY_LABELS } from './CategoryNav';
import { MediaImage } from './MediaImage';

function statusToneClass(s: LibraryStatus): string {
  if (s === 'played' || s === 'watched' || s === 'read') return 'status-btn--done';
  if (s === 'not_wanted') return 'status-btn--archive';
  return 'status-btn--want';
}

interface Props {
  item: MediaItem;
  view: 'grid' | 'list';
  showCategory?: boolean;
  onStatusChanged?: (mediaId: number, nextStatus: LibraryStatus | null) => void;
}

export function MediaCard({ item, view, showCategory = false, onStatusChanged }: Props) {
  const location = useLocation();
  const { settings } = useSettings();
  const { show_ratings_on_cards, show_original_titles, show_quick_actions } = settings.experience;
  const backTo = `${location.pathname}${location.search}`;
  const [currentStatus, setCurrentStatus] = useState<LibraryStatus | null>(item.library.status);
  const [userRating, setUserRating] = useState<number | null>(
    item.library.user_rating ??
      (item.library.status === 'watched' ||
      item.library.status === 'played' ||
      item.library.status === 'read'
        ? 5
        : null),
  );
  const [isFavorite, setIsFavorite] = useState<boolean>(item.library.is_favorite);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    setCurrentStatus(item.library.status);
    setUserRating(
      item.library.user_rating ??
        (item.library.status === 'watched' ||
        item.library.status === 'played' ||
        item.library.status === 'read'
          ? 5
          : null),
    );
    setIsFavorite(item.library.is_favorite);
  }, [item.id, item.library.status, item.library.user_rating, item.library.is_favorite]);

  const categoryName =
    CATEGORY_LABELS[item.category as keyof typeof CATEGORY_LABELS] ?? item.category;
  const allowedStatuses = statusesForCategory(item.category);
  const isGame = item.category === 'game';
  const isCompleted =
    currentStatus === 'watched' || currentStatus === 'played' || currentStatus === 'read';

  async function handleStatusToggle(target: LibraryStatus) {
    const prev = currentStatus;
    const prevRating = userRating;
    const nextStatus = prev === target ? null : target;
    const nextCompleted =
      nextStatus === 'watched' || nextStatus === 'played' || nextStatus === 'read';
    const nextRating = nextCompleted ? (prevRating ?? 5) : null;
    setCurrentStatus(nextStatus);
    setUserRating(nextRating);
    setSaving(true);
    try {
      const updated = await api.updateLibrary(item.id, { status: nextStatus });
      const resolvedRating = updated.user_rating !== undefined ? updated.user_rating : nextRating;
      if (updated.user_rating !== undefined) {
        setUserRating(updated.user_rating);
      }
      recordLibraryMutation(item.id, { status: nextStatus, user_rating: resolvedRating });
      onStatusChanged?.(item.id, nextStatus);
    } catch {
      setCurrentStatus(prev);
      setUserRating(prevRating);
    } finally {
      setSaving(false);
    }
  }

  async function handleRatingChange(nextVal: number) {
    const prevRating = userRating;
    setUserRating(nextVal);
    setSaving(true);
    try {
      await api.updateLibrary(item.id, { user_rating: nextVal });
      recordLibraryMutation(item.id, { user_rating: nextVal });
    } catch {
      setUserRating(prevRating);
    } finally {
      setSaving(false);
    }
  }

  async function handleFavoriteToggle() {
    const prev = isFavorite;
    const nextFav = !prev;
    setIsFavorite(nextFav);
    setSaving(true);
    try {
      await api.updateLibrary(item.id, { is_favorite: nextFav });
      recordLibraryMutation(item.id, { is_favorite: nextFav });
    } catch {
      setIsFavorite(prev);
    } finally {
      setSaving(false);
    }
  }

  return (
    <article className={`media-card media-card--${view} ${isGame ? 'media-card--game' : ''}`}>
      <Link className="media-card__link" to={`/media/${item.id}`} state={{ backTo, fromList: true }}>
        <div className="media-card__poster-wrap">
          <MediaImage
            src={item.image_url}
            alt={item.title_ru}
            className="media-card__image"
            landscape={isGame}
          />
          {show_ratings_on_cards && typeof item.rating === 'number' && (
            <span className="media-card__rating" title="Рейтинг">
              ★ {item.rating.toFixed(1)}
            </span>
          )}
        </div>
        <div className="media-card__body">
          <h3 className="media-card__title">{item.title_ru}</h3>
          {show_original_titles && item.title_original && item.title_original !== item.title_ru && (
            <p className="media-card__original">{item.title_original}</p>
          )}
          <p className="media-card__meta">
            {showCategory ? `${categoryName} · ` : ''}
            {item.category === 'manga' && item.source_format
              ? `${sourceFormatLabel(item.source_format)} · `
              : ''}
            {item.category === 'manga' && item.publication_status
              ? `${publicationStatusLabel(item.publication_status)} · `
              : ''}
            {item.release_year ?? '—'}
            {` · ${statusIcon(currentStatus)} ${statusLabel(currentStatus)}`}
            {isCompleted && typeof userRating === 'number' ? ` · Оценка: ${userRating}/10` : ''}
            {isFavorite ? ' · ★' : ''}
          </p>
          {view === 'list' && item.description && (
            <p className="media-card__description">{truncate(item.description, 180)}</p>
          )}
        </div>
      </Link>
      {show_quick_actions && (
        <div className="media-card__actions" aria-label="Быстрые действия">
        {allowedStatuses.map((s) => {
          const isActive = currentStatus === s;
          return (
            <button
              key={s}
              type="button"
              disabled={saving}
              aria-pressed={isActive}
              className={`card-status-btn ${statusToneClass(s)} ${isActive ? 'active' : ''}`}
              title={isActive ? 'Нажмите повторно, чтобы убрать статус' : STATUS_LABELS_RU[s]}
              onClick={() => handleStatusToggle(s)}
            >
              <span aria-hidden="true">{STATUS_ICONS[s]}</span> {STATUS_SHORT_LABELS_RU[s]}
            </button>
          );
        })}
        <button
          type="button"
          disabled={saving}
          aria-pressed={isFavorite}
          className={`card-status-btn card-status-btn--fav ${isFavorite ? 'active' : ''}`}
          title={isFavorite ? 'Убрать из избранного' : 'В избранное'}
          onClick={handleFavoriteToggle}
        >
          {isFavorite ? '★' : '☆'}
        </button>
        {isCompleted && (
          <label className="card-user-rating" title="Ваша личная оценка от 0 до 10">
            <span>Оценка:</span>
            <select
              aria-label="Моя оценка от 0 до 10"
              disabled={saving}
              value={userRating ?? 5}
              onChange={(e) => void handleRatingChange(Number(e.target.value))}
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
      )}
    </article>
  );
}
