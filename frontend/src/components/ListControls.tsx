import { useEffect, useRef, useState } from 'react';
import type {
  LibraryStatus,
  MediaListQuery,
  PublicationStatusFilter,
  ReleaseStateFilter,
  SortField,
  SortOrder,
} from '../api/types';
import {
  SORT_FIELD_LABELS_RU,
  STATUS_LABELS_RU,
  statusesForCategory,
} from '../api/types';
import { PAGE_SIZES } from '../lib/mediaView';

interface Props {
  query: MediaListQuery;
  onChange: (patch: Partial<MediaListQuery>) => void;
  view: 'grid' | 'list';
  onViewChange: (view: 'grid' | 'list') => void;
  availableYears?: number[];
  hasActiveFilters?: boolean;
  onResetFilters?: () => void;
  onToggleExternalSearch?: () => void;
  externalSearchOpen?: boolean;
  onToggleCreate?: () => void;
  createOpen?: boolean;
}

type DropdownFilterValue = 'all' | 'favorites' | 'no_status' | LibraryStatus;

function currentFilterValue(query: MediaListQuery): DropdownFilterValue {
  if (query.is_favorite) return 'favorites';
  if (query.status) return query.status;
  return 'all';
}

function currentYearFilterValue(query: MediaListQuery): string {
  if (typeof query.year === 'number') return `year:${query.year}`;
  if (typeof query.year_from === 'number' && typeof query.year_to === 'number') {
    return `decade:${query.year_from}:${query.year_to}`;
  }
  return 'all';
}

export function ListControls({
  query,
  onChange,
  view,
  onViewChange,
  availableYears,
  hasActiveFilters = false,
  onResetFilters,
  onToggleExternalSearch,
  externalSearchOpen = false,
  onToggleCreate,
  createOpen = false,
}: Props) {
  const [searchInput, setSearchInput] = useState(query.q ?? '');
  const debounceRef = useRef<number | null>(null);

  useEffect(() => {
    setSearchInput(query.q ?? '');
  }, [query.q]);

  useEffect(() => {
    return () => {
      if (debounceRef.current !== null) {
        window.clearTimeout(debounceRef.current);
      }
    };
  }, []);

  function handleSearchChange(value: string) {
    setSearchInput(value);
    if (debounceRef.current !== null) {
      window.clearTimeout(debounceRef.current);
    }
    const trimmed = value.trim();
    if (!trimmed) {
      onChange({ q: undefined, page: 1 });
      return;
    }
    debounceRef.current = window.setTimeout(() => {
      onChange({ q: trimmed, page: 1 });
    }, 250);
  }

  const allowedStatuses = statusesForCategory(query.category);
  const yearChoices =
    availableYears && availableYears.length > 0
      ? availableYears
      : Array.from({ length: 30 }, (_, i) => new Date().getFullYear() - i);

  function handleFilterChange(value: DropdownFilterValue) {
    if (value === 'all') {
      onChange({ status: undefined, is_favorite: undefined, page: 1 });
    } else if (value === 'favorites') {
      onChange({ status: undefined, is_favorite: true, page: 1 });
    } else {
      onChange({ status: value, is_favorite: undefined, page: 1 });
    }
  }

  function handleYearChange(value: string) {
    if (value === 'all') {
      onChange({ year: undefined, year_from: undefined, year_to: undefined, page: 1 });
      return;
    }
    if (value.startsWith('year:')) {
      const y = Number(value.slice(5));
      if (Number.isInteger(y)) {
        onChange({ year: y, year_from: undefined, year_to: undefined, page: 1 });
      }
      return;
    }
    if (value.startsWith('decade:')) {
      const parts = value.split(':');
      const from = Number(parts[1]);
      const to = Number(parts[2]);
      if (Number.isInteger(from) && Number.isInteger(to)) {
        onChange({ year: undefined, year_from: from, year_to: to, page: 1 });
      }
    }
  }

  return (
    <div className="list-controls">
      <input
        type="search"
        aria-label="Фильтр по названию"
        placeholder="Фильтр по названию…"
        value={searchInput}
        onChange={(e) => handleSearchChange(e.target.value)}
      />
      <select
        aria-label="Фильтр по статусу"
        value={currentFilterValue(query)}
        onChange={(e) => handleFilterChange(e.target.value as DropdownFilterValue)}
      >
        <option value="all">Все статусы</option>
        <option value="favorites">★ Только избранное</option>
        <option value="no_status">Без статуса</option>
        {allowedStatuses.map((s) => (
          <option key={s} value={s}>
            {STATUS_LABELS_RU[s]}
          </option>
        ))}
      </select>
      {query.category === 'manga' ? (
        <select
          aria-label="Статус выпуска"
          value={query.publication_status ?? 'all'}
          onChange={(e) => {
            const val = e.target.value;
            onChange({
              publication_status: val === 'all' ? undefined : (val as PublicationStatusFilter),
              page: 1,
            });
          }}
        >
          <option value="all">Все статусы выпуска</option>
          <option value="completed">✓ Завершено</option>
          <option value="ongoing">⏳ Выходит (онгоинг)</option>
          <option value="hiatus">⏸ На паузе</option>
          <option value="cancelled">✕ Отменено</option>
        </select>
      ) : (
        <select
          aria-label="Статус выхода"
          value={query.release_state ?? 'all'}
          onChange={(e) => {
            const val = e.target.value;
            onChange({
              release_state: val === 'all' ? undefined : (val as ReleaseStateFilter),
              page: 1,
            });
          }}
        >
          <option value="all">Все (вышедшие и анонсы)</option>
          <option value="released">✓ Уже вышли</option>
          <option value="unreleased">⏳ Ещё не вышло</option>
        </select>
      )}
      <select
        aria-label="Год выхода"
        value={currentYearFilterValue(query)}
        onChange={(e) => handleYearChange(e.target.value)}
      >
        <option value="all">Все годы</option>
        <optgroup label="Периоды">
          <option value="decade:2020:2029">2020-е</option>
          <option value="decade:2010:2019">2010-е</option>
          <option value="decade:2000:2009">2000-е</option>
          <option value="decade:1990:1999">1990-е</option>
          <option value="decade:1800:1989">До 1990</option>
        </optgroup>
        <optgroup label="Конкретный год">
          {yearChoices.map((y) => (
            <option key={y} value={`year:${y}`}>
              {y} г.
            </option>
          ))}
        </optgroup>
      </select>
      <select
        aria-label="Поле сортировки"
        value={query.sort ?? 'created_at'}
        onChange={(e) => onChange({ sort: e.target.value as SortField, page: 1 })}
      >
        {(Object.keys(SORT_FIELD_LABELS_RU) as SortField[]).map((f) => (
          <option key={f} value={f}>
            {SORT_FIELD_LABELS_RU[f]}
          </option>
        ))}
      </select>
      <select
        aria-label="Порядок сортировки"
        value={query.order ?? 'desc'}
        onChange={(e) => onChange({ order: e.target.value as SortOrder, page: 1 })}
      >
        <option value="desc">По убыванию</option>
        <option value="asc">По возрастанию</option>
      </select>
      <select
        aria-label="Количество на странице"
        value={query.page_size ?? 20}
        onChange={(e) => {
          const size = Number(e.target.value);
          localStorage.setItem('mv_page_size', String(size));
          onChange({ page_size: size, page: 1 });
        }}
      >
        {PAGE_SIZES.map((size) => (
          <option key={size} value={size}>
            По {size} на стр.
          </option>
        ))}
      </select>
      {query.status !== 'not_wanted' && (
        <label
          className="list-controls__checkbox"
          title="Показывать скрытые тайтлы со статусом «Не хочу»"
        >
          <input
            type="checkbox"
            checked={Boolean(query.include_archived)}
            onChange={(e) =>
              onChange({ include_archived: e.target.checked ? true : undefined, page: 1 })
            }
          />
          Включая архив
        </label>
      )}
      {hasActiveFilters && onResetFilters && (
        <button
          type="button"
          className="btn-ghost"
          onClick={onResetFilters}
          title="Сбросить все активные фильтры"
        >
          ✕ Сбросить
        </button>
      )}
      <div className="list-controls__view">
        <button
          type="button"
          className={view === 'grid' ? 'active' : ''}
          onClick={() => onViewChange('grid')}
          title="Сетка"
        >
          ▦ Сетка
        </button>
        <button
          type="button"
          className={view === 'list' ? 'active' : ''}
          onClick={() => onViewChange('list')}
          title="Список"
        >
          ☰ Список
        </button>
      </div>
      {onToggleExternalSearch && (
        <button
          type="button"
          className={externalSearchOpen ? 'active' : ''}
          onClick={onToggleExternalSearch}
          title="Найти на Steam, TMDB или MangaDex и добавить в базу"
        >
          {externalSearchOpen ? 'Скрыть поиск' : '🔍 Поиск в каталогах'}
        </button>
      )}
      {onToggleCreate && (
        <button
          type="button"
          className={createOpen ? 'active' : ''}
          onClick={onToggleCreate}
        >
          {createOpen ? 'Закрыть форму' : '+ Своя карточка'}
        </button>
      )}
    </div>
  );
}
