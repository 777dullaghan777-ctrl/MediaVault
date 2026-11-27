import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Link, useLocation, useNavigationType, useSearchParams } from 'react-router-dom';
import { api } from '../api/client';
import {
  VISIBLE_CATEGORY_CODES,
  type CategoryCode,
  type ExperienceSettings,
  type LibraryStatus,
  type MediaItem,
  type MediaItemCreate,
  type MediaListQuery,
  type PublicationStatusFilter,
  type StatusFilterQuery,
} from '../api/types';
import { BackToTop } from '../components/BackToTop';
import { CATEGORY_LABELS } from '../components/CategoryNav';
import {
  ExternalCatalogSearch,
  type ExternalSourceCode,
} from '../components/ExternalCatalogSearch';
import { ListControls } from '../components/ListControls';
import { MediaCard } from '../components/MediaCard';
import { useSettings } from '../context/SettingsContext';
import { useAsync } from '../hooks/useAsync';
import {
  getListSnapshot,
  invalidateAllListSnapshots,
  saveListSnapshot,
  updateListScroll,
} from '../lib/listStateCache';
import {
  SOURCE_FORMAT_LABELS_RU,
  buildPaginationItems,
  canGoToPage,
  displayPage,
  nextPage,
  parseMediaId,
  parseStoredPageSize,
  parseStoredView,
  rangeLabel,
  sourceFormatLabel,
  totalPages,
  type ViewMode,
} from '../lib/mediaView';

interface Props {
  title: string;
  fixedCategory?: MediaListQuery['category'];
  initialQuery?: string;
  initialStatus?: MediaListQuery['status'];
  initialFavorite?: boolean;
}

function buildQueryFromParams(
  params: URLSearchParams,
  fixedCategory: MediaListQuery['category'],
  initialQuery: string,
  initialStatus: MediaListQuery['status'],
  initialFavorite: boolean | undefined,
  experience: ExperienceSettings,
): MediaListQuery {
  const yearParam = parseMediaId(params.get('year'));
  const yearFromParam = parseMediaId(params.get('year_from'));
  const yearToParam = parseMediaId(params.get('year_to'));
  const releaseParam = params.get('release_state');
  const pubStatusParam = params.get('publication_status');
  const sourceFormatParam = params.get('source_format');
  const sortParam = params.get('sort');
  const orderParam = params.get('order');
  const favParam = params.get('is_favorite');
  const category =
    fixedCategory ?? ((params.get('category') as CategoryCode | null) || undefined);

  return {
    q: params.get('q') || initialQuery || undefined,
    category,
    status: (params.get('status') as StatusFilterQuery | null) || initialStatus,
    is_favorite: favParam === 'true' ? true : favParam === 'false' ? false : initialFavorite,
    include_archived: params.get('include_archived') === 'true' ? true : undefined,
    year: yearParam ?? undefined,
    year_from: yearFromParam ?? undefined,
    year_to: yearToParam ?? undefined,
    release_state:
      category !== 'manga' && (releaseParam === 'released' || releaseParam === 'unreleased')
        ? releaseParam
        : undefined,
    publication_status:
      pubStatusParam === 'completed' ||
      pubStatusParam === 'ongoing' ||
      pubStatusParam === 'hiatus' ||
      pubStatusParam === 'cancelled'
        ? (pubStatusParam as PublicationStatusFilter)
        : undefined,
    source_format: sourceFormatParam || undefined,
    sort:
      sortParam === 'rating' ||
      sortParam === 'release_date' ||
      sortParam === 'release_year' ||
      sortParam === 'title_ru' ||
      sortParam === 'title_original' ||
      sortParam === 'updated_at' ||
      sortParam === 'created_at'
        ? sortParam
        : experience.default_sort,
    order:
      orderParam === 'asc' || orderParam === 'desc' ? orderParam : experience.default_order,
    page: parseMediaId(params.get('page')) ?? 1,
    page_size: parseStoredPageSize(
      localStorage.getItem('mv_page_size') ?? String(experience.default_page_size),
    ),
  };
}

export function MediaListPage({
  title,
  fixedCategory,
  initialQuery = '',
  initialStatus,
  initialFavorite,
}: Props) {
  const { settings, loaded: settingsLoaded } = useSettings();
  const experience = settings.experience;
  const location = useLocation();
  const navigationType = useNavigationType();
  const [searchParams, setSearchParams] = useSearchParams();
  const initialPage = parseMediaId(searchParams.get('page')) ?? 1;

  const initialCacheKey = `${location.pathname}${location.search}`;
  const shouldRestoreOnMount =
    navigationType === 'POP' ||
    Boolean((location.state as { restoreList?: boolean } | null)?.restoreList);
  const initialSnapshotRef = useRef(
    shouldRestoreOnMount ? getListSnapshot(initialCacheKey) : null,
  );
  const initialSnapshot = initialSnapshotRef.current;
  const skipFirstResetRef = useRef<boolean>(Boolean(initialSnapshot));
  const pendingScrollYRef = useRef<number | null>(
    initialSnapshot ? initialSnapshot.scrollY : null,
  );
  const latestScrollYRef = useRef<number>(initialSnapshot ? initialSnapshot.scrollY : 0);
  const cacheKeyRef = useRef<string>(initialCacheKey);
  const lastWrittenSearchRef = useRef<string>(searchParams.toString());
  const appliedLoadedExpRef = useRef<boolean>(false);

  const [query, setQuery] = useState<MediaListQuery>(() =>
    buildQueryFromParams(
      searchParams,
      fixedCategory,
      initialQuery,
      initialStatus,
      initialFavorite,
      experience,
    ),
  );
  const [view, setView] = useState<ViewMode>(() =>
    parseStoredView(localStorage.getItem('mv_view') ?? experience.default_view),
  );
  const [extraItems, setExtraItems] = useState<MediaItem[]>(
    () => initialSnapshot?.extraItems ?? [],
  );
  const [hiddenIds, setHiddenIds] = useState<Record<number, boolean>>(
    () => initialSnapshot?.hiddenIds ?? {},
  );
  const [lastLoadedPage, setLastLoadedPage] = useState<number>(
    () => initialSnapshot?.lastLoadedPage ?? initialPage,
  );
  const [loadingMore, setLoadingMore] = useState(false);
  const [loadMoreError, setLoadMoreError] = useState<string | null>(null);
  const [autoLoad, setAutoLoad] = useState<boolean>(() => {
    const stored = localStorage.getItem('mv_infinite_scroll');
    return stored !== null ? stored === '1' : experience.infinite_scroll;
  });
  const [jumpInput, setJumpInput] = useState('');
  const sentinelRef = useRef<HTMLDivElement | null>(null);
  const loadingMoreRef = useRef(false);

  const [createOpen, setCreateOpen] = useState(false);
  const [externalSearchOpen, setExternalSearchOpen] = useState(false);
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const [createdNotice, setCreatedNotice] = useState<string | null>(null);
  const [backfillingStatuses, setBackfillingStatuses] = useState(false);

  const [newCategory, setNewCategory] = useState<CategoryCode>(fixedCategory ?? 'movie');
  const [newTitleRu, setNewTitleRu] = useState('');
  const [newTitleOriginal, setNewTitleOriginal] = useState('');
  const [newYear, setNewYear] = useState('');
  const [newRating, setNewRating] = useState('');
  const [newImageUrl, setNewImageUrl] = useState('');
  const [newDescription, setNewDescription] = useState('');
  const [newPubStatus, setNewPubStatus] = useState('');
  const [newSourceFormat, setNewSourceFormat] = useState('manga');

  const { data: yearsData } = useAsync(
    () => api.listYears(fixedCategory ?? query.category),
    [fixedCategory ?? query.category ?? ''],
  );

  const currentCategory = fixedCategory ?? query.category;
  const { data: formatsData, reload: reloadFormats } = useAsync(
    () =>
      currentCategory === 'manga'
        ? api.listFormats('manga', Boolean(query.include_archived))
        : Promise.resolve([]),
    [currentCategory ?? '', query.include_archived ? '1' : ''],
  );

  const { data, loading, refreshing, error, reload } = useAsync(
    () => api.listMedia(query),
    [
      query.q ?? '',
      query.category ?? '',
      query.status ?? '',
      query.is_favorite ? '1' : '',
      query.include_archived ? '1' : '',
      query.year ?? '',
      query.year_from ?? '',
      query.year_to ?? '',
      query.release_state ?? '',
      query.publication_status ?? '',
      query.source_format ?? '',
      query.sort ?? '',
      query.order ?? '',
      query.page,
      query.page_size,
    ],
    {
      initialData: initialSnapshot?.data ?? null,
      skipInitialFetch: Boolean(initialSnapshot),
    },
  );

  const cacheKey = `${location.pathname}${location.search}`;
  cacheKeyRef.current = cacheKey;

  useEffect(() => {
    if (!settingsLoaded || appliedLoadedExpRef.current || initialSnapshotRef.current) return;
    appliedLoadedExpRef.current = true;
    setQuery((prev) => ({
      ...prev,
      sort: searchParams.get('sort') ? prev.sort : experience.default_sort,
      order: searchParams.get('order') ? prev.order : experience.default_order,
      page_size: localStorage.getItem('mv_page_size')
        ? prev.page_size
        : experience.default_page_size,
    }));
    if (localStorage.getItem('mv_view') === null) {
      setView(experience.default_view);
    }
    if (localStorage.getItem('mv_infinite_scroll') === null) {
      setAutoLoad(experience.infinite_scroll);
    }
  }, [settingsLoaded, experience, searchParams]);

  // Синхронизируем query при внешней навигации (например, поиск из шапки или переход по ссылке с фильтрами).
  const currentSearchStr = searchParams.toString();
  useEffect(() => {
    if (currentSearchStr !== lastWrittenSearchRef.current) {
      lastWrittenSearchRef.current = currentSearchStr;
      setQuery(
        buildQueryFromParams(
          searchParams,
          fixedCategory,
          initialQuery,
          initialStatus,
          initialFavorite,
          experience,
        ),
      );
    }
  }, [
    currentSearchStr,
    fixedCategory,
    initialFavorite,
    initialQuery,
    initialStatus,
    searchParams,
    experience,
  ]);

  useEffect(() => {
    if (skipFirstResetRef.current) {
      skipFirstResetRef.current = false;
      return;
    }
    setExtraItems([]);
    setHiddenIds({});
    setLastLoadedPage(data?.page ?? (query.page ?? 1));
    loadingMoreRef.current = false;
    setLoadingMore(false);
    setLoadMoreError(null);
  }, [data, query.page]);

  // Сохраняем снимок состояния списка (включая подгруженные страницы) в кэш.
  useEffect(() => {
    if (!data) return;
    saveListSnapshot(cacheKey, {
      data,
      extraItems,
      lastLoadedPage,
      hiddenIds,
      scrollY: latestScrollYRef.current,
      queryContext: {
        status: query.status,
        include_archived: query.include_archived,
      },
      savedAt: Date.now(),
    });
  }, [cacheKey, data, extraItems, hiddenIds, lastLoadedPage, query.include_archived, query.status]);

  // Отслеживаем текущую позицию прокрутки и фиксируем её перед уходом со страницы.
  useEffect(() => {
    const onScroll = () => {
      latestScrollYRef.current = window.scrollY;
      updateListScroll(cacheKeyRef.current, window.scrollY);
    };
    window.addEventListener('scroll', onScroll, { passive: true });
    return () => {
      window.removeEventListener('scroll', onScroll);
      updateListScroll(cacheKeyRef.current, latestScrollYRef.current);
    };
  }, []);

  // Восстанавливаем точную позицию прокрутки при возврате из карточки,
  // либо прокручиваем наверх при переходе в новый раздел.
  useLayoutEffect(() => {
    if (pendingScrollYRef.current !== null) {
      if (!data) return;
      const targetY = pendingScrollYRef.current;
      pendingScrollYRef.current = null;
      window.scrollTo({ top: targetY, behavior: 'auto' });
      const rafId = window.requestAnimationFrame(() => {
        if (Math.abs(window.scrollY - targetY) > 8) {
          window.scrollTo({ top: targetY, behavior: 'auto' });
        }
      });
      return () => window.cancelAnimationFrame(rafId);
    }
  }, [data]);

  useEffect(() => {
    if (!initialSnapshotRef.current) {
      window.scrollTo({ top: 0, behavior: 'auto' });
    }
  }, []);

  useEffect(() => {
    const next = new URLSearchParams();
    if (query.q) next.set('q', query.q);
    if (!fixedCategory && query.category) next.set('category', query.category);
    if (query.status) next.set('status', query.status);
    if (query.is_favorite !== undefined) next.set('is_favorite', String(query.is_favorite));
    if (query.include_archived) next.set('include_archived', 'true');
    if (query.year !== undefined) next.set('year', String(query.year));
    if (query.year_from !== undefined) next.set('year_from', String(query.year_from));
    if (query.year_to !== undefined) next.set('year_to', String(query.year_to));
    if (query.release_state) next.set('release_state', query.release_state);
    if (query.publication_status) next.set('publication_status', query.publication_status);
    if (query.source_format) next.set('source_format', query.source_format);
    if (query.sort && query.sort !== 'created_at') next.set('sort', query.sort);
    if (query.order && query.order !== 'desc') next.set('order', query.order);
    if (query.page && query.page > 1) next.set('page', String(query.page));

    const nextStr = next.toString();
    if (nextStr !== searchParams.toString()) {
      lastWrittenSearchRef.current = nextStr;
      setSearchParams(next, { replace: true });
    }
  }, [fixedCategory, query, searchParams, setSearchParams]);

  const syncPageParam = useCallback(
    (targetPage: number) => {
      const next = new URLSearchParams(searchParams);
      if (targetPage <= 1) {
        next.delete('page');
      } else {
        next.set('page', String(targetPage));
      }
      const nextStr = next.toString();
      lastWrittenSearchRef.current = nextStr;
      setSearchParams(next, { replace: true });
    },
    [searchParams, setSearchParams],
  );

  const goToPage = useCallback(
    (targetPage: number, scrollTop = true) => {
      const maxPages = Math.max(1, totalPages(data?.pages));
      const clamped = Math.min(Math.max(1, Math.trunc(targetPage)), maxPages);
      setQuery((prev) => ({ ...prev, page: clamped }));
      syncPageParam(clamped);
      if (scrollTop) {
        window.scrollTo({ top: 0, behavior: 'smooth' });
      }
    },
    [data?.pages, syncPageParam],
  );

  const resetFilters = useCallback(() => {
    setQuery((prev) => ({
      ...prev,
      q: undefined,
      status: undefined,
      is_favorite: undefined,
      year: undefined,
      year_from: undefined,
      year_to: undefined,
      release_state: undefined,
      publication_status: undefined,
      source_format: undefined,
      page: 1,
    }));
    syncPageParam(1);
  }, [syncPageParam]);

  const loadNextPage = useCallback(async () => {
    if (!data || loadingMoreRef.current || lastLoadedPage >= data.pages) return;
    loadingMoreRef.current = true;
    setLoadingMore(true);
    setLoadMoreError(null);
    const nextP = lastLoadedPage + 1;
    try {
      const res = await api.listMedia({ ...query, page: nextP });
      setExtraItems((prev) => {
        const seen = new Set<number>([
          ...data.items.map((item) => item.id),
          ...prev.map((item) => item.id),
        ]);
        const fresh = res.items.filter((item) => !seen.has(item.id));
        return [...prev, ...fresh];
      });
      setLastLoadedPage(nextP);
    } catch (err) {
      setLoadMoreError(err instanceof Error ? err.message : 'Не удалось подгрузить следующую страницу');
    } finally {
      loadingMoreRef.current = false;
      setLoadingMore(false);
    }
  }, [data, lastLoadedPage, query]);

  useEffect(() => {
    const el = sentinelRef.current;
    if (
      !el ||
      !autoLoad ||
      !data ||
      loading ||
      refreshing ||
      loadingMore ||
      loadMoreError ||
      lastLoadedPage >= data.pages
    ) {
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          void loadNextPage();
        }
      },
      { rootMargin: '360px' },
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [autoLoad, data, loading, refreshing, loadingMore, loadMoreError, lastLoadedPage, loadNextPage]);

  function changeView(v: ViewMode) {
    setView(v);
    localStorage.setItem('mv_view', v);
  }

  function toggleAutoLoad(checked: boolean) {
    setAutoLoad(checked);
    localStorage.setItem('mv_infinite_scroll', checked ? '1' : '0');
  }

  async function handleCreateSubmit(e: React.FormEvent) {
    e.preventDefault();
    const trimmedTitle = newTitleRu.trim();
    if (!trimmedTitle) {
      setCreateError('Укажите название произведения.');
      return;
    }
    const payload: MediaItemCreate = {
      category: fixedCategory ?? newCategory,
      title_ru: trimmedTitle,
      title_original: newTitleOriginal.trim() || null,
      description: newDescription.trim() || null,
      image_url: newImageUrl.trim() || null,
      source_format: (fixedCategory ?? newCategory) === 'manga' ? newSourceFormat || null : null,
      publication_status: (fixedCategory ?? newCategory) === 'manga' ? newPubStatus || null : null,
    };
    if (newYear.trim()) {
      const parsedYear = Number(newYear.trim());
      if (!Number.isInteger(parsedYear) || parsedYear < 1800 || parsedYear > 2100) {
        setCreateError('Год выхода должен быть целым числом от 1800 до 2100.');
        return;
      }
      payload.release_year = parsedYear;
    }
    if (newRating.trim()) {
      const parsedRating = Number(newRating.trim().replace(',', '.'));
      if (!Number.isFinite(parsedRating) || parsedRating < 0 || parsedRating > 10) {
        setCreateError('Рейтинг должен быть числом от 0 до 10.');
        return;
      }
      payload.rating = parsedRating;
    }

    setCreating(true);
    setCreateError(null);
    setCreatedNotice(null);
    try {
      const created = await api.createMedia(payload);
      setNewTitleRu('');
      setNewTitleOriginal('');
      setNewYear('');
      setNewRating('');
      setNewImageUrl('');
      setNewDescription('');
      setNewPubStatus('');
      setNewSourceFormat('manga');
      setCreateOpen(false);
      setCreatedNotice(`Добавлено произведение «${created.title_ru}».`);
      invalidateAllListSnapshots();
      reload();
      reloadFormats();
    } catch (err) {
      setCreateError(err instanceof Error ? err.message : 'Не удалось добавить произведение');
    } finally {
      setCreating(false);
    }
  }

  async function handleBackfillMangaStatuses() {
    setBackfillingStatuses(true);
    setCreateError(null);
    setCreatedNotice(null);
    try {
      const res = await api.backfillMangaDexStatuses();
      setCreatedNotice(
        res.updated > 0
          ? `Обновлены статусы выпуска из MangaDex для ${res.updated} тайтлов.`
          : 'Статусы выпуска уже актуальны (новых обновлений не найдено).',
      );
      reload();
    } catch (err) {
      setCreateError(
        err instanceof Error ? err.message : 'Не удалось загрузить статусы выпуска из MangaDex',
      );
    } finally {
      setBackfillingStatuses(false);
    }
  }

  const hasActiveFilters = Boolean(
    query.q ||
      query.status ||
      query.is_favorite ||
      query.year ||
      query.year_from ||
      query.year_to ||
      query.release_state ||
      query.publication_status ||
      query.source_format,
  );
  const activeCategory = fixedCategory ?? query.category;
  const totalFormatsCount = (formatsData ?? []).reduce((sum, entry) => sum + entry.count, 0);
  const defaultExternalSource: ExternalSourceCode =
    activeCategory === 'game'
      ? 'steam'
      : activeCategory === 'manga'
        ? 'mangadex'
        : 'tmdb';

  return (
    <main className="page">
      <h1>{title}</h1>
      {activeCategory === 'manga' && formatsData && formatsData.length > 0 && (
        <div className="format-pills" role="group" aria-label="Разбивка по форматам">
          <button
            type="button"
            className={`format-pill ${!query.source_format ? 'active' : ''}`}
            onClick={() => {
              setQuery((prev) => ({ ...prev, source_format: undefined, page: 1 }));
              syncPageParam(1);
            }}
          >
            Все ({totalFormatsCount})
          </button>
          {formatsData.map((entry) => {
            const active = query.source_format === entry.format;
            return (
              <button
                key={entry.format}
                type="button"
                className={`format-pill ${active ? 'active' : ''}`}
                onClick={() => {
                  setQuery((prev) => ({
                    ...prev,
                    source_format: active ? undefined : entry.format,
                    page: 1,
                  }));
                  syncPageParam(1);
                }}
              >
                {sourceFormatLabel(entry.format)} ({entry.count})
              </button>
            );
          })}
        </div>
      )}
      <ListControls
        query={query}
        onChange={(patch) => {
          setQuery((prev) => ({ ...prev, ...patch }));
          if (patch.page === 1) {
            syncPageParam(1);
          }
        }}
        view={view}
        onViewChange={changeView}
        availableYears={yearsData ?? undefined}
        hasActiveFilters={hasActiveFilters}
        onResetFilters={resetFilters}
        externalSearchOpen={externalSearchOpen}
        onToggleExternalSearch={() => setExternalSearchOpen((open) => !open)}
        createOpen={createOpen}
        onToggleCreate={() => {
          setCreateOpen((open) => !open);
          setCreateError(null);
        }}
      />

      {externalSearchOpen && (
        <ExternalCatalogSearch
          defaultSource={defaultExternalSource}
          initialQuery={query.q}
          onImported={() => {
            invalidateAllListSnapshots();
            reload();
            reloadFormats();
          }}
          onClose={() => setExternalSearchOpen(false)}
        />
      )}

      {createdNotice && <div className="banner banner--success">{createdNotice}</div>}
      {!createOpen && createError && <div className="banner banner--error">{createError}</div>}

      {createOpen && (
        <form className="panel-card section-block" onSubmit={handleCreateSubmit}>
          <h2>Добавить произведение</h2>
          <div className="form-grid">
            {!fixedCategory && (
              <label>
                Категория
                <select
                  value={newCategory}
                  onChange={(e) => setNewCategory(e.target.value as CategoryCode)}
                >
                  {VISIBLE_CATEGORY_CODES.map((code) => (
                    <option key={code} value={code}>
                      {CATEGORY_LABELS[code]}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <label>
              Название (рус.) *
              <input
                type="text"
                required
                value={newTitleRu}
                onChange={(e) => setNewTitleRu(e.target.value)}
                placeholder="Например, Ковбой Бибоп"
              />
            </label>
            <label>
              Оригинальное название
              <input
                type="text"
                value={newTitleOriginal}
                onChange={(e) => setNewTitleOriginal(e.target.value)}
                placeholder="Cowboy Bebop"
              />
            </label>
            <label>
              Год выхода
              <input
                type="number"
                min={1800}
                max={2100}
                value={newYear}
                onChange={(e) => setNewYear(e.target.value)}
                placeholder="1998"
              />
            </label>
            <label>
              Рейтинг (0–10)
              <input
                type="number"
                step="0.1"
                min={0}
                max={10}
                value={newRating}
                onChange={(e) => setNewRating(e.target.value)}
                placeholder="8.9"
              />
            </label>
            <label>
              URL постера
              <input
                type="url"
                value={newImageUrl}
                onChange={(e) => setNewImageUrl(e.target.value)}
                placeholder="https://..."
              />
            </label>
            {(fixedCategory ?? newCategory) === 'manga' && (
              <>
                <label>
                  Формат
                  <select
                    value={newSourceFormat}
                    onChange={(e) => setNewSourceFormat(e.target.value)}
                  >
                    {Object.entries(SOURCE_FORMAT_LABELS_RU).map(([code, label]) => (
                      <option key={code} value={code}>
                        {label}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  Статус выпуска
                  <select
                    value={newPubStatus}
                    onChange={(e) => setNewPubStatus(e.target.value)}
                  >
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
          <label className="form-full">
            Описание
            <textarea
              rows={3}
              value={newDescription}
              onChange={(e) => setNewDescription(e.target.value)}
              placeholder="Краткое описание…"
            />
          </label>
          {createError && <p className="error">{createError}</p>}
          <div className="panel-card__actions">
            <button type="submit" disabled={creating}>
              {creating ? 'Сохранение…' : 'Сохранить'}
            </button>
            <button type="button" onClick={() => setCreateOpen(false)}>
              Отмена
            </button>
          </div>
        </form>
      )}

      {loading && (
        <div className="loading-state">
          <span className="spinner" aria-hidden="true" />
          <span>Загрузка каталога…</span>
        </div>
      )}
      {error && (
        <div className="state state--error">
          <p>Ошибка: {error}</p>
          <button type="button" onClick={reload}>
            Повторить
          </button>
        </div>
      )}
      {!loading && !error && data && data.items.length === 0 && (
        <div className="state state--empty">
          {hasActiveFilters ? (
            <>
              <p>По выбранным фильтрам ничего не найдено.</p>
              <div className="panel-card__actions panel-card__actions--center">
                {activeCategory === 'manga' && query.publication_status && (
                  <button
                    type="button"
                    disabled={backfillingStatuses}
                    onClick={() => void handleBackfillMangaStatuses()}
                  >
                    {backfillingStatuses
                      ? 'Загрузка статусов…'
                      : '🔄 Подтянуть статусы выпуска из MangaDex'}
                  </button>
                )}
                <button type="button" onClick={() => setExternalSearchOpen(true)}>
                  🔍 Найти в оригинальных каталогах
                </button>
                <button type="button" onClick={resetFilters}>
                  Сбросить фильтры
                </button>
              </div>
            </>
          ) : (
            <p>
              В этом разделе пока нет произведений. Нажмите «+ Добавить» выше или загрузите каталог
              в разделе <Link to="/settings?tab=imports">Настройки → Импорт</Link>.
            </p>
          )}
        </div>
      )}
      {!loading && !error && data && data.items.length > 0 && (() => {
        const rawItems = extraItems.length > 0 ? [...data.items, ...extraItems] : data.items;
        const allItems = rawItems.filter((it) => !hiddenIds[it.id]);
        const handleCardStatusChanged = (mediaId: number, nextStatus: LibraryStatus | null) => {
          const isArchiveView = query.status === 'not_wanted';
          const shouldHide = isArchiveView
            ? nextStatus !== 'not_wanted'
            : !query.include_archived && nextStatus === 'not_wanted';
          if (shouldHide) {
            setHiddenIds((prev) => ({ ...prev, [mediaId]: true }));
          }
        };
        const pageCount = Math.max(totalPages(data.pages), 1);
        const paginationItems = buildPaginationItems(lastLoadedPage, data.pages);
        const startIdx = (data.page - 1) * data.page_size + 1;
        const endIdx = Math.min(startIdx + allItems.length - 1, data.total);
        const summaryText =
          extraItems.length > 0
            ? `Показано ${startIdx}–${endIdx} из ${data.total} · Страницы ${data.page}–${lastLoadedPage} из ${pageCount}`
            : `${rangeLabel(data.total, data.page, data.page_size)} · Страница ${displayPage(data.page, data.pages)} из ${pageCount}`;

        const renderPaginationButtons = (scrollTop: boolean) => (
          <nav className="pagination" aria-label="Навигация по страницам">
            <button
              type="button"
              className="pagination__btn"
              disabled={!canGoToPage(data.page, 'prev', data.pages)}
              onClick={() => goToPage(nextPage(data.page, 'prev', data.pages), scrollTop)}
            >
              ← Назад
            </button>
            {paginationItems.map((entry, idx) =>
              entry === 'ellipsis' ? (
                <span key={`ellipsis-${idx}`} className="pagination__ellipsis" aria-hidden="true">
                  …
                </span>
              ) : (
                <button
                  key={entry}
                  type="button"
                  className={`pagination__btn ${
                    entry >= data.page && entry <= lastLoadedPage ? 'active' : ''
                  }`}
                  aria-current={entry === data.page ? 'page' : undefined}
                  onClick={() => goToPage(entry, scrollTop)}
                >
                  {entry}
                </button>
              ),
            )}
            <button
              type="button"
              className="pagination__btn"
              disabled={!canGoToPage(lastLoadedPage, 'next', data.pages)}
              onClick={() => goToPage(nextPage(lastLoadedPage, 'next', data.pages), scrollTop)}
            >
              Вперёд →
            </button>
          </nav>
        );

        return (
          <>
            <div className="list-summary-bar">
              <div className="list-summary-bar__left">
                <p className="muted list-summary-bar__text">{summaryText}</p>
                {refreshing && (
                  <span className="inline-refresh-indicator" aria-live="polite">
                    <span className="spinner spinner--sm" aria-hidden="true" />
                    Обновление…
                  </span>
                )}
              </div>
              <div className="list-summary-bar__right">
                {data.pages > 1 && (
                  <label
                    className="autoload-toggle"
                    title="Автоматически подгружать следующие страницы при прокрутке вниз"
                  >
                    <input
                      type="checkbox"
                      checked={autoLoad}
                      onChange={(e) => toggleAutoLoad(e.target.checked)}
                    />
                    Автопрокрутка
                  </label>
                )}
                {data.pages > 1 && !autoLoad && renderPaginationButtons(false)}
              </div>
            </div>
            <div
              className={`${
                view === 'grid'
                  ? `media-grid ${(fixedCategory ?? query.category) === 'game' ? 'media-grid--games' : ''}`
                  : 'media-list'
              }${refreshing ? ' is-refreshing' : ''}`}
            >
              {allItems.map((item) => (
                <MediaCard
                  key={item.id}
                  item={item}
                  view={view}
                  showCategory={!fixedCategory}
                  onStatusChanged={handleCardStatusChanged}
                />
              ))}
            </div>
            <div className="pagination-block">
              {lastLoadedPage < data.pages && (
                <>
                  <div className="load-more-row">
                    <button
                      type="button"
                      className="load-more-btn"
                      disabled={loadingMore}
                      onClick={() => void loadNextPage()}
                    >
                      {loadingMore ? (
                        <span className="btn-loading">
                          <span className="spinner spinner--sm" aria-hidden="true" />
                          Загрузка стр. {lastLoadedPage + 1}…
                        </span>
                      ) : (
                        `+ Показать ещё (стр. ${lastLoadedPage + 1} из ${data.pages})`
                      )}
                    </button>
                    <label className="autoload-toggle">
                      <input
                        type="checkbox"
                        checked={autoLoad}
                        onChange={(e) => toggleAutoLoad(e.target.checked)}
                      />
                      Автоподгрузка при прокрутке
                    </label>
                  </div>
                  {loadMoreError && (
                    <div className="load-more-error">
                      <span className="error">{loadMoreError}</span>
                      <button type="button" onClick={() => void loadNextPage()}>
                        Повторить
                      </button>
                    </div>
                  )}
                  <div ref={sentinelRef} className="scroll-sentinel" aria-hidden="true" />
                </>
              )}
              {lastLoadedPage >= data.pages && extraItems.length > 0 && (
                <p className="muted small list-end-note">
                  Показаны все {allItems.length} произведений
                </p>
              )}
              {data.pages > 1 && (
                <div className="pagination-controls-row">
                  {renderPaginationButtons(true)}
                  {data.pages > 7 && (
                    <form
                      className="pagination__jump"
                      onSubmit={(e) => {
                        e.preventDefault();
                        const parsed = Number(jumpInput.trim());
                        if (Number.isFinite(parsed) && parsed >= 1) {
                          goToPage(parsed, true);
                          setJumpInput('');
                        }
                      }}
                    >
                      <label>
                        Стр.:
                        <input
                          type="number"
                          min={1}
                          max={data.pages}
                          value={jumpInput}
                          onChange={(e) => setJumpInput(e.target.value)}
                          placeholder={`1–${data.pages}`}
                          aria-label="Перейти на страницу"
                        />
                      </label>
                      <button type="submit">→</button>
                    </form>
                  )}
                </div>
              )}
            </div>
          </>
        );
      })()}
      <BackToTop />
    </main>
  );
}
