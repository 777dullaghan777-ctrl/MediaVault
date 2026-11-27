import { useEffect, useRef, useState } from 'react';
import type { LibraryEntry, LibraryStatus, LibraryUpdate } from '../api/types';
import { STATUS_LABELS_RU, statusesForCategory } from '../api/types';
import { api } from '../api/client';
import { recordLibraryMutation } from '../lib/listStateCache';
import { STATUS_ICONS } from '../lib/mediaView';

interface Props {
  mediaId: number;
  category?: string;
  status: LibraryStatus | null;
  userRating?: number | null;
  isFavorite: boolean;
  personalNote: string | null;
  onUpdated: (updated: Partial<LibraryEntry>) => void;
}

function statusToneClass(s: LibraryStatus): string {
  if (s === 'played' || s === 'watched' || s === 'read') return 'status-btn--done';
  if (s === 'not_wanted') return 'status-btn--archive';
  return 'status-btn--want';
}

export function LibraryControls({
  mediaId,
  category,
  status,
  userRating,
  isFavorite,
  personalNote,
  onUpdated,
}: Props) {
  const [note, setNote] = useState(personalNote ?? '');
  const [saving, setSaving] = useState(false);
  const [savedToast, setSavedToast] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const toastTimerRef = useRef<number | null>(null);

  useEffect(() => {
    setNote(personalNote ?? '');
  }, [mediaId, personalNote]);

  useEffect(() => {
    return () => {
      if (toastTimerRef.current !== null) {
        window.clearTimeout(toastTimerRef.current);
      }
    };
  }, []);

  const allowedStatuses = statusesForCategory(category);
  const isCompleted = status === 'watched' || status === 'played' || status === 'read';
  const noteDirty = (note.trim() || null) !== (personalNote?.trim() || null);

  function showSaved(message: string) {
    setSavedToast(message);
    if (toastTimerRef.current !== null) {
      window.clearTimeout(toastTimerRef.current);
    }
    toastTimerRef.current = window.setTimeout(() => {
      setSavedToast(null);
    }, 2000);
  }

  async function patch(payload: LibraryUpdate, feedback = 'Сохранено') {
    setSaving(true);
    setError(null);
    try {
      const updated = await api.updateLibrary(mediaId, payload);
      const merged: Partial<LibraryEntry> = {
        ...payload,
        ...(updated.status !== undefined ? { status: updated.status } : {}),
        ...(updated.user_rating !== undefined ? { user_rating: updated.user_rating } : {}),
        ...(updated.is_favorite !== undefined ? { is_favorite: updated.is_favorite } : {}),
        ...(updated.personal_note !== undefined ? { personal_note: updated.personal_note } : {}),
      };
      recordLibraryMutation(mediaId, merged);
      onUpdated(merged);
      showSaved(feedback);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось сохранить');
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="library-controls" aria-label="Моя библиотека">
      <div className="library-controls__header">
        <h2>Моя библиотека</h2>
        <div className="library-controls__feedback" aria-live="polite">
          {saving && (
            <span className="inline-refresh-indicator">
              <span className="spinner spinner--sm" aria-hidden="true" />
              Сохранение…
            </span>
          )}
          {!saving && savedToast && <span className="saved-pill">✓ {savedToast}</span>}
        </div>
      </div>

      <div className="library-controls__statuses" role="group" aria-label="Статус в библиотеке">
        {allowedStatuses.map((s) => {
          const isActive = s === status;
          return (
            <button
              key={s}
              type="button"
              disabled={saving}
              aria-pressed={isActive}
              title={isActive ? 'Нажмите повторно, чтобы убрать статус' : STATUS_LABELS_RU[s]}
              className={`status-btn ${statusToneClass(s)} ${isActive ? 'active' : ''}`}
              onClick={() =>
                void patch(
                  { status: isActive ? null : s },
                  isActive ? 'Статус снят' : `Статус: ${STATUS_LABELS_RU[s]}`,
                )
              }
            >
              <span aria-hidden="true">{STATUS_ICONS[s]}</span>
              <span>{STATUS_LABELS_RU[s]}</span>
            </button>
          );
        })}
      </div>

      {isCompleted && (
        <div className="library-controls__rating" role="group" aria-label="Моя оценка от 0 до 10">
          <span className="library-controls__rating-label">Моя оценка (0–10):</span>
          <div className="rating-pills">
            {Array.from({ length: 11 }, (_, score) => {
              const currentScore = userRating ?? 5;
              const activeScore = currentScore === score;
              return (
                <button
                  key={score}
                  type="button"
                  disabled={saving}
                  aria-pressed={activeScore}
                  className={`rating-pill ${activeScore ? 'active' : ''}`}
                  onClick={() => void patch({ user_rating: score }, `Оценка: ${score}/10`)}
                >
                  {score}
                </button>
              );
            })}
          </div>
        </div>
      )}

      <div className="library-controls__fav-row">
        <button
          type="button"
          disabled={saving}
          aria-pressed={isFavorite}
          className={`fav-toggle-btn ${isFavorite ? 'active' : ''}`}
          onClick={() =>
            void patch(
              { is_favorite: !isFavorite },
              !isFavorite ? 'Добавлено в избранное' : 'Убрано из избранного',
            )
          }
        >
          <span aria-hidden="true">{isFavorite ? '★' : '☆'}</span>
          <span>{isFavorite ? 'В избранном' : 'Добавить в избранное'}</span>
        </button>
      </div>

      <div className="library-controls__note-block">
        <label className="library-controls__note-label" htmlFor={`note-${mediaId}`}>
          Личная заметка
          {noteDirty && <span className="note-dirty-dot">· не сохранено</span>}
        </label>
        <textarea
          id={`note-${mediaId}`}
          aria-label="Личная заметка"
          value={note}
          placeholder="Впечатления, на какой серии остановился, где посмотреть…"
          onChange={(e) => setNote(e.target.value)}
        />
        <div className="library-controls__note-actions">
          <button
            type="button"
            className="btn-primary"
            disabled={saving || !noteDirty}
            onClick={() =>
              void patch(
                { personal_note: note.trim() === '' ? null : note },
                note.trim() === '' ? 'Заметка очищена' : 'Заметка сохранена',
              )
            }
          >
            Сохранить заметку
          </button>
        </div>
      </div>

      {error && <p className="error">{error}</p>}
    </section>
  );
}
