import { useEffect, useState } from 'react';
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom';
import { api } from '../api/client';
import type { LibraryEntry } from '../api/types';
import { CATEGORY_LABELS } from '../components/CategoryNav';
import { LibraryControls } from '../components/LibraryControls';
import { MediaImage, resolveMediaImageUrl } from '../components/MediaImage';
import { useAsync } from '../hooks/useAsync';
import {
  parseMediaId,
  publicationStatusLabel,
  releaseLabel,
  sourceFormatLabel,
  statusIcon,
  statusLabel,
} from '../lib/mediaView';

interface DetailLocationState {
  backTo?: string;
  fromList?: boolean;
}

export function MediaDetailPage() {
  const { id } = useParams<{ id: string }>();
  const location = useLocation();
  const navigate = useNavigate();
  const navState = (location.state as DetailLocationState | null) ?? null;
  const backTo = navState?.backTo;
  const fromList = Boolean(navState?.fromList);
  const mediaId = parseMediaId(id);

  const [failedImages, setFailedImages] = useState<Record<string, boolean>>({});
  const [activeScreenshotIdx, setActiveScreenshotIdx] = useState<number | null>(null);

  const {
    data: item,
    setData: setItem,
    loading,
    error,
    reload,
  } = useAsync(
    () => (mediaId !== null ? api.getMedia(mediaId) : Promise.resolve(null)),
    [mediaId],
  );

  // При открытии новой карточки прокручиваем наверх и сбрасываем локальное состояние галереи.
  useEffect(() => {
    window.scrollTo({ top: 0, behavior: 'auto' });
    setFailedImages({});
    setActiveScreenshotIdx(null);
  }, [mediaId]);

  const screenshots = (item?.screenshots ?? []).filter((url) => !failedImages[url]);

  // Клавиатурная навигация в лайтбоксе (Esc, стрелки) и блокировка скролла фона.
  useEffect(() => {
    if (activeScreenshotIdx === null) return;
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setActiveScreenshotIdx(null);
      } else if (e.key === 'ArrowRight' && screenshots.length > 1) {
        setActiveScreenshotIdx((idx) =>
          idx === null ? null : (idx + 1) % screenshots.length,
        );
      } else if (e.key === 'ArrowLeft' && screenshots.length > 1) {
        setActiveScreenshotIdx((idx) =>
          idx === null ? null : (idx - 1 + screenshots.length) % screenshots.length,
        );
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => {
      document.body.style.overflow = prevOverflow;
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [activeScreenshotIdx, screenshots.length]);

  if (mediaId === null) {
    return (
      <main className="page">
        <p className="error">Неверный идентификатор произведения.</p>
        <Link to="/catalog">← В каталог</Link>
      </main>
    );
  }

  const isSwitchingItem = item !== null && item.id !== mediaId;
  if (loading || isSwitchingItem) {
    return (
      <main className="page">
        <div className="loading-state">
          <span className="spinner" aria-hidden="true" />
          <span>Загрузка карточки…</span>
        </div>
      </main>
    );
  }
  if (error) {
    return (
      <main className="page">
        <div className="state state--error">
          <p>Ошибка: {error}</p>
          <div className="panel-card__actions panel-card__actions--center">
            <button type="button" onClick={reload}>
              Повторить
            </button>
            <Link to="/catalog" className="btn-link">
              В каталог
            </Link>
          </div>
        </div>
      </main>
    );
  }
  if (!item) {
    return (
      <main className="page">
        <div className="loading-state">
          <span className="spinner" aria-hidden="true" />
          <span>Загрузка карточки…</span>
        </div>
      </main>
    );
  }

  const showBackdrop = Boolean(
    item.backdrop_url && item.external_source !== 'steam' && !failedImages[item.backdrop_url],
  );
  const showLogo = Boolean(item.logo_url && !failedImages[item.logo_url]);
  const activeScreenshotUrl =
    activeScreenshotIdx !== null ? screenshots[activeScreenshotIdx] ?? null : null;

  function handleLibraryUpdated(updated: Partial<LibraryEntry>) {
    setItem((prev) => {
      if (!prev) return prev;
      return {
        ...prev,
        library: {
          ...prev.library,
          ...updated,
        },
      };
    });
  }

  function handleBackToList() {
    if (fromList) {
      navigate(-1);
    } else if (backTo) {
      navigate(backTo, { state: { restoreList: true } });
    } else {
      navigate(`/category/${item?.category ?? 'movie'}`);
    }
  }

  return (
    <main className="page detail-page">
      <div className="detail-page__back">
        {backTo ? (
          <button type="button" className="btn-back" onClick={handleBackToList}>
            ← Назад к списку
          </button>
        ) : (
          <Link to={`/category/${item.category}`} className="btn-back">
            ← {CATEGORY_LABELS[item.category as keyof typeof CATEGORY_LABELS] ?? 'К разделу'}
          </Link>
        )}
        <div className="detail-page__breadcrumbs">
          {backTo && (
            <Link to={`/category/${item.category}`}>
              {CATEGORY_LABELS[item.category as keyof typeof CATEGORY_LABELS] ?? 'Раздел'}
            </Link>
          )}
          <Link to="/catalog">Весь каталог</Link>
        </div>
      </div>

      {showBackdrop && item.backdrop_url && (
        <div className="detail-backdrop">
          <img
            src={resolveMediaImageUrl(item.backdrop_url) ?? item.backdrop_url}
            alt=""
            onError={() =>
              setFailedImages((prev) => ({ ...prev, [item.backdrop_url!]: true }))
            }
          />
        </div>
      )}

      <div className="detail-page__layout">
        <MediaImage
          src={item.image_url}
          alt={item.title_ru}
          className="detail-page__image"
          landscape={item.category === 'game'}
        />
        <div className="detail-page__info">
          {showLogo && item.logo_url && (
            <img
              src={resolveMediaImageUrl(item.logo_url) ?? item.logo_url}
              alt={item.title_ru}
              className="detail-logo"
              onError={() =>
                setFailedImages((prev) => ({ ...prev, [item.logo_url!]: true }))
              }
            />
          )}
          <h1>{item.title_ru}</h1>
          {item.title_original && item.title_original !== item.title_ru && (
            <p className="muted detail-subtitle">{item.title_original}</p>
          )}
          {item.title_en && item.title_en !== item.title_original && item.title_en !== item.title_ru && (
            <p className="muted detail-subtitle">{item.title_en}</p>
          )}
          <div className="detail-meta-row">
            <span className="badge">
              {CATEGORY_LABELS[item.category as keyof typeof CATEGORY_LABELS] ?? item.category}
            </span>
            <span className="muted">{releaseLabel(item)}</span>
            {typeof item.rating === 'number' && (
              <span className="badge badge--available">★ {item.rating.toFixed(1)}</span>
            )}
            {item.source_format && (
              <span className="badge">{sourceFormatLabel(item.source_format)}</span>
            )}
            {item.publication_status && (
              <span className="badge">{publicationStatusLabel(item.publication_status)}</span>
            )}
            {item.library.status && (
              <span className="badge badge--accent">
                {statusIcon(item.library.status)} {statusLabel(item.library.status)}
              </span>
            )}
            {item.library.is_favorite && (
              <span className="badge badge--gold">★ Избранное</span>
            )}
          </div>
          {item.description ? (
            <p className="detail-description">{item.description}</p>
          ) : (
            <p className="muted">Описание отсутствует.</p>
          )}
          {item.external_source && item.external_id && (
            <p className="muted small">
              Внешний источник: {item.external_source.toUpperCase()} ({item.external_id})
            </p>
          )}
        </div>
      </div>

      {screenshots.length > 0 && (
        <section className="section-block">
          <h2>Скриншоты ({screenshots.length})</h2>
          <div className="screenshots-grid">
            {screenshots.map((url, idx) => (
              <button
                key={url}
                type="button"
                className="screenshot-btn"
                onClick={() => setActiveScreenshotIdx(idx)}
                title="Открыть скриншот полностью"
              >
                <img
                  src={url}
                  alt={`${item.title_ru} — скриншот ${idx + 1}`}
                  loading="lazy"
                  className="screenshot-thumb"
                  onError={() => setFailedImages((prev) => ({ ...prev, [url]: true }))}
                />
              </button>
            ))}
          </div>
        </section>
      )}

      {activeScreenshotUrl && activeScreenshotIdx !== null && (
        <div
          className="lightbox-overlay"
          role="dialog"
          aria-modal="true"
          aria-label="Просмотр скриншота"
          onClick={() => setActiveScreenshotIdx(null)}
        >
          <div className="lightbox-content" onClick={(e) => e.stopPropagation()}>
            <div className="lightbox-toolbar">
              <span className="muted small">
                {activeScreenshotIdx + 1} / {screenshots.length}
              </span>
              <div className="lightbox-toolbar__actions">
                {screenshots.length > 1 && (
                  <>
                    <button
                      type="button"
                      onClick={() =>
                        setActiveScreenshotIdx(
                          (activeScreenshotIdx - 1 + screenshots.length) % screenshots.length,
                        )
                      }
                      title="Предыдущий (←)"
                    >
                      ←
                    </button>
                    <button
                      type="button"
                      onClick={() =>
                        setActiveScreenshotIdx((activeScreenshotIdx + 1) % screenshots.length)
                      }
                      title="Следующий (→)"
                    >
                      →
                    </button>
                  </>
                )}
                <button
                  type="button"
                  className="lightbox-close"
                  onClick={() => setActiveScreenshotIdx(null)}
                  title="Закрыть (Esc)"
                >
                  ✕ Закрыть
                </button>
              </div>
            </div>
            <img src={activeScreenshotUrl} alt={item.title_ru} className="lightbox-image" />
          </div>
        </div>
      )}

      <LibraryControls
        mediaId={item.id}
        category={item.category}
        status={item.library.status}
        userRating={item.library.user_rating}
        isFavorite={item.library.is_favorite}
        personalNote={item.library.personal_note}
        onUpdated={handleLibraryUpdated}
      />
    </main>
  );
}
