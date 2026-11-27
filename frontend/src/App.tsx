import { useEffect, useState } from 'react';
import {
  BrowserRouter,
  Link,
  Navigate,
  Route,
  Routes,
  useParams,
  useSearchParams,
} from 'react-router-dom';
import { api } from './api/client';
import type { Category, CategoryCode, StatusFilterQuery } from './api/types';
import { CATEGORY_CODES, LIBRARY_STATUSES } from './api/types';
import { CATEGORY_LABELS, CategoryNav } from './components/CategoryNav';
import { SettingsProvider } from './context/SettingsContext';
import { DashboardPage } from './pages/DashboardPage';
import { MediaDetailPage } from './pages/MediaDetailPage';
import { MediaListPage } from './pages/MediaListPage';
import { RecommendationsPage } from './pages/RecommendationsPage';
import { SettingsPage } from './pages/SettingsPage';

// Метки категорий: берём name_ru из API, с фолбэком на локальные метки.
function useCategoryNames() {
  const [names, setNames] = useState<Record<string, string>>({ ...CATEGORY_LABELS });
  useEffect(() => {
    api
      .listCategories()
      .then((cats: Category[]) => {
        const map: Record<string, string> = { ...CATEGORY_LABELS };
        for (const c of cats) map[c.code] = c.name_ru;
        setNames(map);
      })
      .catch(() => {
        // Фолбэк на статические русские метки; не блокирует UI.
      });
  }, []);
  return names;
}

export default function App() {
  const names = useCategoryNames();
  return (
    <SettingsProvider>
      <BrowserRouter>
        <AppShell names={names} />
      </BrowserRouter>
    </SettingsProvider>
  );
}

function AppShell({ names }: { names: Record<string, string> }) {
  const [searchParams] = useSearchParams();
  const initialSearchQuery = searchParams.get('q') ?? '';

  return (
    <>
      <CategoryNav initialQuery={initialSearchQuery} />
      <Routes>
        <Route path="/" element={<DashboardPage names={names} />} />
        <Route path="/catalog" element={<CatalogRoute />} />
        <Route path="/category/:code" element={<CategoryRoute names={names} />} />
        <Route path="/search" element={<SearchRoute />} />
        <Route path="/media/:id" element={<MediaDetailPage />} />
        <Route path="/recommendations" element={<RecommendationsPage />} />
        <Route path="/settings" element={<SettingsPage />} />
        <Route path="/imports" element={<Navigate to="/settings?tab=imports" replace />} />
        <Route path="/backups" element={<Navigate to="/settings?tab=backups" replace />} />
        <Route
          path="/archive"
          element={<MediaListPage key="archive" title="Архив («Не хочу»)" initialStatus="not_wanted" />}
        />
        <Route
          path="*"
          element={
            <main className="page">
              <p className="muted">Страница не найдена.</p>
              <Link to="/">На главную</Link>
            </main>
          }
        />
      </Routes>
    </>
  );
}

function parseStatusParam(raw: string | null): StatusFilterQuery | undefined {
  if (!raw) return undefined;
  if (raw === 'no_status') return 'no_status';
  if ((LIBRARY_STATUSES as readonly string[]).includes(raw)) {
    return raw as StatusFilterQuery;
  }
  return undefined;
}

function CatalogRoute() {
  const [searchParams] = useSearchParams();
  const status = parseStatusParam(searchParams.get('status'));
  const isFavorite = searchParams.get('is_favorite') === 'true' ? true : undefined;

  return (
    <MediaListPage
      key="catalog"
      title="Весь каталог"
      initialStatus={status}
      initialFavorite={isFavorite}
    />
  );
}

function CategoryRoute({ names }: { names: Record<string, string> }) {
  const { code } = useParams<{ code: string }>();
  if (!code || !CATEGORY_CODES.includes(code as CategoryCode)) {
    return (
      <main className="page">
        <p className="muted">Неизвестная категория.</p>
      </main>
    );
  }
  return (
    <MediaListPage
      key={`category:${code}`}
      title={names[code] ?? code}
      fixedCategory={code as CategoryCode}
    />
  );
}

function SearchRoute() {
  const [searchParams] = useSearchParams();
  const q = searchParams.get('q') ?? '';
  return <MediaListPage key="search" title={`Поиск: ${q || '…'}`} initialQuery={q} />;
}
