import { useRef, useState } from 'react';
import { api } from '../api/client';
import {
  STATUS_LABELS_RU,
  VISIBLE_CATEGORY_CODES,
  statusesForCategory,
  type CategoryCode,
  type LibraryStatus,
  type LibraryUpdate,
  type MediaItem,
  type MediaItemCreate,
} from '../api/types';
import { SOURCE_FORMAT_LABELS_RU, STATUS_ICONS } from '../lib/mediaView';
import { CATEGORY_LABELS } from './CategoryNav';

interface Props {
  defaultCategory?: CategoryCode;
  onCreated: (item: MediaItem) => void;
  onCancel: () => void;
}

function readFileAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      if (typeof reader.result === 'string') {
        resolve(reader.result);
      } else {
        reject(new Error('Не удалось прочитать файл'));
      }
    };
    reader.onerror = () => reject(new Error('Ошибка чтения файла'));
    reader.readAsDataURL(file);
  });
}

function isCompletedStatus(status: LibraryStatus | null): boolean {
  return status === 'played' || status === 'watched' || status === 'read';
}

export function CreateMediaForm({ defaultCategory, onCreated, onCancel }: Props) {
  const [category, setCategory] = useState<CategoryCode>(defaultCategory ?? 'game');
  const [titleRu, setTitleRu] = useState('');
  const [titleOriginal, setTitleOriginal] = useState('');
  const [releaseDate, setReleaseDate] = useState('');
  const [releaseYear, setReleaseYear] = useState('');
  const [rating, setRating] = useState('');
  const [sourceFormat, setSourceFormat] = useState('manga');
  const [pubStatus, setPubStatus] = useState('');

  const [imageUrl, setImageUrl] = useState('');
  const [screenshots, setScreenshots] = useState<string[]>([]);
  const [screenshotUrlInput, setScreenshotUrlInput] = useState('');

  const [description, setDescription] = useState('');

  const [status, setStatus] = useState<LibraryStatus | null>(null);
  const [userRating, setUserRating] = useState<number>(8);
  const [isFavorite, setIsFavorite] = useState(false);
  const [personalNote, setPersonalNote] = useState('');

  const [uploadingCover, setUploadingCover] = useState(false);
  const [uploadingShots, setUploadingShots] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const coverInputRef = useRef<HTMLInputElement | null>(null);
  const shotsInputRef = useRef<HTMLInputElement | null>(null);

  function handleCategoryChange(nextCategory: CategoryCode) {
    setCategory(nextCategory);
    const allowed = statusesForCategory(nextCategory);
    if (status && !allowed.includes(status)) {
      setStatus(null);
    }
  }

  function handleReleaseDateChange(val: string) {
    setReleaseDate(val);
    if (val && /^\d{4}-\d{2}-\d{2}$/.test(val)) {
      setReleaseYear(val.slice(0, 4));
    }
  }

  async function handleCoverFileChange(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    setUploadingCover(true);
    setError(null);
    try {
      const dataUrl = await readFileAsDataUrl(file);
      const uploaded = await api.uploadMediaImage(dataUrl, file.name);
      setImageUrl(uploaded.url);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось загрузить превью');
    } finally {
      setUploadingCover(false);
    }
  }

  async function handleScreenshotsFilesChange(e: React.ChangeEvent<HTMLInputElement>) {
    const files = Array.from(e.target.files ?? []);
    e.target.value = '';
    if (files.length === 0) return;
    setUploadingShots(true);
    setError(null);
    try {
      const uploadedUrls: string[] = [];
      for (const file of files) {
        const dataUrl = await readFileAsDataUrl(file);
        const uploaded = await api.uploadMediaImage(dataUrl, file.name);
        uploadedUrls.push(uploaded.url);
      }
      setScreenshots((prev) => Array.from(new Set([...prev, ...uploadedUrls])));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось загрузить скриншоты');
    } finally {
      setUploadingShots(false);
    }
  }

  function handleAddScreenshotUrl() {
    const trimmed = screenshotUrlInput.trim();
    if (!trimmed) return;
    if (!/^https?:\/\/\S+$/i.test(trimmed) && !trimmed.startsWith('/api/v1/media/uploads/')) {
      setError('Ссылка на скриншот должна начинаться с http:// или https://');
      return;
    }
    setError(null);
    setScreenshots((prev) => (prev.includes(trimmed) ? prev : [...prev, trimmed]));
    setScreenshotUrlInput('');
  }

  function handleRemoveScreenshot(urlToRemove: string) {
    setScreenshots((prev) => prev.filter((u) => u !== urlToRemove));
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    const trimmedTitle = titleRu.trim();
    if (!trimmedTitle) {
      setError('Укажите название произведения.');
      return;
    }

    const payload: MediaItemCreate = {
      category,
      title_ru: trimmedTitle,
      title_original: titleOriginal.trim() || null,
      description: description.trim() || null,
      release_date: releaseDate.trim() || null,
      image_url: imageUrl.trim() || null,
      screenshots,
      source_format: category === 'manga' ? sourceFormat || null : null,
      publication_status: category === 'manga' ? pubStatus || null : null,
    };

    if (releaseYear.trim()) {
      const parsedYear = Number(releaseYear.trim());
      if (!Number.isInteger(parsedYear) || parsedYear < 1800 || parsedYear > 2100) {
        setError('Год выхода должен быть целым числом от 1800 до 2100.');
        return;
      }
      payload.release_year = parsedYear;
    }

    if (rating.trim()) {
      const parsedRating = Number(rating.trim().replace(',', '.'));
      if (!Number.isFinite(parsedRating) || parsedRating < 0 || parsedRating > 10) {
        setError('Внешний рейтинг должен быть числом от 0 до 10.');
        return;
      }
      payload.rating = parsedRating;
    }

    setSubmitting(true);
    setError(null);
    try {
      const created = await api.createMedia(payload);
      const trimmedNote = personalNote.trim();
      const shouldUpdateLibrary =
        status !== null || isFavorite || trimmedNote.length > 0;

      if (shouldUpdateLibrary) {
        const libPatch: LibraryUpdate = {
          status,
          is_favorite: isFavorite,
          personal_note: trimmedNote || null,
          ...(isCompletedStatus(status) ? { user_rating: userRating } : {}),
        };
        const updatedLib = await api.updateLibrary(created.id, libPatch);
        created.library = {
          media_id: created.id,
          status: updatedLib.status ?? null,
          user_rating: updatedLib.user_rating ?? null,
          is_favorite: Boolean(updatedLib.is_favorite),
          personal_note: updatedLib.personal_note ?? null,
        };
      }
      onCreated(created);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось создать карточку');
    } finally {
      setSubmitting(false);
    }
  }

  const categoryStatuses = statusesForCategory(category);

  return (
    <form className="panel-card section-block custom-card-form" onSubmit={handleSubmit}>
      <div className="panel-card__head">
        <div>
          <h2>Создать свою карточку</h2>
          <p className="muted small">
            Для анонсированных релизов или тайтлов, которых нет во внешних каталогах.
          </p>
        </div>
        <button type="button" className="btn-secondary" onClick={onCancel} disabled={submitting}>
          ✕ Закрыть
        </button>
      </div>

      <div className="form-grid" style={{ marginTop: '12px' }}>
        <label>
          Категория *
          <select
            value={category}
            onChange={(e) => handleCategoryChange(e.target.value as CategoryCode)}
          >
            {VISIBLE_CATEGORY_CODES.map((code) => (
              <option key={code} value={code}>
                {CATEGORY_LABELS[code]}
              </option>
            ))}
          </select>
        </label>
        <label>
          Название *
          <input
            type="text"
            required
            value={titleRu}
            onChange={(e) => setTitleRu(e.target.value)}
            placeholder="Например, GTA VI или Ковбой Бибоп"
          />
        </label>
        <label>
          Оригинальное название
          <input
            type="text"
            value={titleOriginal}
            onChange={(e) => setTitleOriginal(e.target.value)}
            placeholder="Grand Theft Auto VI"
          />
        </label>
        <label>
          Дата выхода (можно будущую)
          <input
            type="date"
            value={releaseDate}
            onChange={(e) => handleReleaseDateChange(e.target.value)}
          />
        </label>
        <label>
          Год выхода
          <input
            type="number"
            min={1800}
            max={2100}
            value={releaseYear}
            onChange={(e) => setReleaseYear(e.target.value)}
            placeholder="2026"
          />
        </label>
        <label>
          Внешний рейтинг (0–10)
          <input
            type="number"
            step="0.1"
            min={0}
            max={10}
            value={rating}
            onChange={(e) => setRating(e.target.value)}
            placeholder="Необязательно"
          />
        </label>
        {category === 'manga' && (
          <>
            <label>
              Формат
              <select value={sourceFormat} onChange={(e) => setSourceFormat(e.target.value)}>
                {Object.entries(SOURCE_FORMAT_LABELS_RU).map(([code, label]) => (
                  <option key={code} value={code}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Статус выпуска
              <select value={pubStatus} onChange={(e) => setPubStatus(e.target.value)}>
                <option value="">Не указан</option>
                <option value="completed">Завершено</option>
                <option value="ongoing">Выходит (онгоинг)</option>
                <option value="hiatus">На паузе</option>
                <option value="cancelled">Отменено</option>
              </select>
            </label>
          </>
        )}
      </div>

      {/* Превью / обложка */}
      <div className="custom-card-media-block">
        <span className="custom-card-section-label">Превью / обложка</span>
        <div className="custom-card-upload-row">
          <input
            ref={coverInputRef}
            type="file"
            accept="image/jpeg,image/png,image/webp,image/gif,image/avif"
            style={{ display: 'none' }}
            onChange={(e) => void handleCoverFileChange(e)}
          />
          <button
            type="button"
            disabled={uploadingCover || submitting}
            onClick={() => coverInputRef.current?.click()}
          >
            {uploadingCover ? 'Загрузка…' : '📁 Загрузить файл'}
          </button>
          <input
            type="text"
            value={imageUrl}
            onChange={(e) => setImageUrl(e.target.value)}
            placeholder="Или вставьте URL изображения (https://...)"
            style={{ flex: 1, minWidth: '220px' }}
          />
          {imageUrl && (
            <button
              type="button"
              className="btn-secondary"
              onClick={() => setImageUrl('')}
              title="Убрать обложку"
            >
              ✕ Убрать
            </button>
          )}
        </div>
        {imageUrl && (
          <div className="custom-card-cover-preview">
            <img src={imageUrl} alt="Предпросмотр обложки" />
          </div>
        )}
      </div>

      {/* Скриншоты */}
      <div className="custom-card-media-block">
        <span className="custom-card-section-label">
          Скриншоты и кадры ({screenshots.length})
        </span>
        <div className="custom-card-upload-row">
          <input
            ref={shotsInputRef}
            type="file"
            accept="image/jpeg,image/png,image/webp,image/gif,image/avif"
            multiple
            style={{ display: 'none' }}
            onChange={(e) => void handleScreenshotsFilesChange(e)}
          />
          <button
            type="button"
            disabled={uploadingShots || submitting}
            onClick={() => shotsInputRef.current?.click()}
          >
            {uploadingShots ? 'Загрузка…' : '🖼️ Прикрепить скриншоты'}
          </button>
          <input
            type="text"
            value={screenshotUrlInput}
            onChange={(e) => setScreenshotUrlInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault();
                handleAddScreenshotUrl();
              }
            }}
            placeholder="Или вставьте URL скриншота и нажмите «+»"
            style={{ flex: 1, minWidth: '220px' }}
          />
          <button type="button" className="btn-secondary" onClick={handleAddScreenshotUrl}>
            + Добавить URL
          </button>
        </div>
        {screenshots.length > 0 && (
          <div className="custom-card-shots-grid">
            {screenshots.map((shotUrl) => (
              <div key={shotUrl} className="custom-card-shot-thumb">
                <img src={shotUrl} alt="Скриншот" />
                <button
                  type="button"
                  className="custom-card-shot-remove"
                  onClick={() => handleRemoveScreenshot(shotUrl)}
                  title="Удалить скриншот"
                  aria-label="Удалить скриншот"
                >
                  ✕
                </button>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Описание */}
      <label className="form-full">
        Описание
        <textarea
          rows={3}
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          placeholder="О чём произведение, завязка, особенности релиза…"
        />
      </label>

      {/* Личный статус, оценка и заметка */}
      <div className="custom-card-media-block">
        <span className="custom-card-section-label">Ваш статус и оценка</span>
        <div className="custom-card-status-row">
          {categoryStatuses.map((code) => {
            const active = status === code;
            return (
              <button
                key={code}
                type="button"
                className={`media-card__status-btn ${active ? 'active' : ''}`}
                onClick={() => setStatus(active ? null : code)}
              >
                {STATUS_ICONS[code]} {STATUS_LABELS_RU[code]}
              </button>
            );
          })}
          <button
            type="button"
            className={`media-card__status-btn media-card__fav-btn ${isFavorite ? 'active' : ''}`}
            onClick={() => setIsFavorite((prev) => !prev)}
          >
            {isFavorite ? '★ В избранном' : '☆ В избранное'}
          </button>
          {isCompletedStatus(status) && (
            <label className="custom-card-rating-select">
              <span>Моя оценка:</span>
              <select
                value={userRating}
                onChange={(e) => setUserRating(Number(e.target.value))}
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
      </div>

      <label className="form-full">
        Личная заметка
        <textarea
          rows={2}
          value={personalNote}
          onChange={(e) => setPersonalNote(e.target.value)}
          placeholder="Впечатления, почему ждёте релиз, с кем планируете смотреть/играть…"
        />
      </label>

      {error && <p className="error">{error}</p>}

      <div className="panel-card__actions">
        <button
          type="submit"
          className="btn-primary"
          disabled={submitting || uploadingCover || uploadingShots}
        >
          {submitting ? 'Создание…' : '✓ Создать карточку'}
        </button>
        <button type="button" className="btn-secondary" onClick={onCancel} disabled={submitting}>
          Отмена
        </button>
      </div>
    </form>
  );
}
