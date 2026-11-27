import { useEffect, useState } from 'react';
import { Link, NavLink, useNavigate } from 'react-router-dom';
import type { CategoryCode } from '../api/types';
import { VISIBLE_CATEGORY_CODES } from '../api/types';

const CATEGORY_LABELS: Record<CategoryCode, string> = {
  game: 'Игры',
  anime: 'Аниме и мультфильмы',
  series: 'Сериалы',
  movie: 'Фильмы',
  animation: 'Аниме и мультфильмы',
  manga: 'Манга',
};

export { CATEGORY_LABELS };

interface Props {
  initialQuery?: string;
  onSearch?: (q: string) => void;
}

export function CategoryNav({ initialQuery = '', onSearch }: Props) {
  const [query, setQuery] = useState(initialQuery);
  const navigate = useNavigate();

  useEffect(() => {
    setQuery(initialQuery);
  }, [initialQuery]);

  function submit(e: React.FormEvent) {
    e.preventDefault();
    const trimmed = query.trim();
    if (onSearch) onSearch(trimmed);
    else navigate(`/search?q=${encodeURIComponent(trimmed)}`);
  }

  return (
    <header className="app-header">
      <Link to="/" className="app-header__logo">
        MediaVault
      </Link>
      <nav className="app-header__nav" aria-label="Основная навигация">
        <NavLink to="/" end>
          Обзор
        </NavLink>
        <NavLink to="/catalog">Каталог</NavLink>
        {VISIBLE_CATEGORY_CODES.map((code) => (
          <NavLink key={code} to={`/category/${code}`}>
            {CATEGORY_LABELS[code]}
          </NavLink>
        ))}
        <NavLink to="/recommendations">Рекомендации</NavLink>
        <NavLink to="/archive">Архив</NavLink>
      </nav>
      <div className="app-header__actions">
        <NavLink
          to="/settings"
          className={({ isActive }) =>
            `app-header__settings-link ${isActive ? 'active' : ''}`
          }
          title="Настройки темы, удобства, нейросети, импорта и бэкапов"
        >
          ⚙️ Настройки
        </NavLink>
        <form className="app-header__search" onSubmit={submit} role="search">
          <input
            type="search"
            aria-label="Поиск по каталогу"
            value={query}
            placeholder="Поиск…"
            onChange={(e) => setQuery(e.target.value)}
          />
          <button type="submit">Найти</button>
        </form>
      </div>
    </header>
  );
}
