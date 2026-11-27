// Типы, отражающие Pydantic-схемы backend/app/schemas/media.py.

export const CATEGORY_CODES = ['game', 'anime', 'series', 'movie', 'animation', 'manga'] as const;
export const VISIBLE_CATEGORY_CODES = ['game', 'series', 'movie', 'animation', 'manga'] as const;
export type CategoryCode = (typeof CATEGORY_CODES)[number];

export interface Category {
  id: number;
  code: string;
  name_ru: string;
  sort_order: number;
}

export interface FormatCount {
  format: string;
  count: number;
}

export const LIBRARY_STATUSES = [
  'played',
  'want_to_play',
  'watched',
  'want_to_watch',
  'read',
  'want_to_read',
  'not_wanted',
] as const;
export type LibraryStatus = (typeof LIBRARY_STATUSES)[number];

export const STATUS_LABELS_RU: Record<LibraryStatus, string> = {
  played: 'Играл',
  want_to_play: 'Хочу поиграть',
  watched: 'Смотрел',
  want_to_watch: 'Хочу посмотреть',
  read: 'Читал',
  want_to_read: 'Хочу прочитать',
  not_wanted: 'Не хочу / исключить',
};

export const STATUS_SHORT_LABELS_RU: Record<LibraryStatus, string> = {
  played: 'Играл',
  want_to_play: 'Хочу',
  watched: 'Смотрел',
  want_to_watch: 'Хочу',
  read: 'Читал',
  want_to_read: 'Хочу',
  not_wanted: 'Не хочу',
};

export const STATUSES_BY_CATEGORY: Record<CategoryCode, readonly LibraryStatus[]> = {
  game: ['played', 'want_to_play', 'not_wanted'],
  anime: ['watched', 'want_to_watch', 'not_wanted'],
  series: ['watched', 'want_to_watch', 'not_wanted'],
  movie: ['watched', 'want_to_watch', 'not_wanted'],
  animation: ['watched', 'want_to_watch', 'not_wanted'],
  manga: ['read', 'want_to_read', 'not_wanted'],
};

export function statusesForCategory(category?: string): readonly LibraryStatus[] {
  if (category === 'game') return STATUSES_BY_CATEGORY.game;
  if (category && category in STATUSES_BY_CATEGORY) {
    return STATUSES_BY_CATEGORY[category as CategoryCode];
  }
  return LIBRARY_STATUSES;
}

export type StatusFilterQuery = LibraryStatus | 'no_status';
export type ReleaseStateFilter = 'released' | 'unreleased';
export type PublicationStatusFilter = 'completed' | 'ongoing' | 'hiatus' | 'cancelled';

export interface LibraryEntry {
  media_id: number;
  status: LibraryStatus | null;
  user_rating?: number | null;
  is_favorite: boolean;
  personal_note: string | null;
}

export interface MediaItem {
  id: number;
  category: CategoryCode | string;
  title_ru: string;
  title_original: string | null;
  title_en: string | null;
  description: string | null;
  release_date: string | null;
  release_year: number | null;
  image_url: string | null;
  rating?: number | null;
  logo_url?: string | null;
  backdrop_url?: string | null;
  screenshots?: string[];
  source_format: string | null;
  publication_status?: string | null;
  external_source: string | null;
  external_id: string | null;
  created_at: string;
  updated_at: string;
  library: LibraryEntry;
}

export interface MediaListResponse {
  items: MediaItem[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
}

export interface CatalogStats {
  total: number;
  favorites: number;
  with_status: number;
  without_status: number;
  by_category: Record<string, number>;
  by_status: Record<string, number>;
  recent_items: MediaItem[];
}

export type SortField =
  | 'created_at'
  | 'updated_at'
  | 'release_date'
  | 'release_year'
  | 'rating'
  | 'title_ru'
  | 'title_original';

export type SortOrder = 'asc' | 'desc';

export interface MediaListQuery {
  q?: string;
  category?: CategoryCode;
  status?: StatusFilterQuery;
  is_favorite?: boolean;
  include_archived?: boolean;
  year?: number;
  year_from?: number;
  year_to?: number;
  release_state?: ReleaseStateFilter;
  publication_status?: PublicationStatusFilter;
  source_format?: string;
  sort?: SortField;
  order?: SortOrder;
  page?: number;
  page_size?: number;
}

export interface LibraryUpdate {
  status?: LibraryStatus | null;
  user_rating?: number | null;
  is_favorite?: boolean;
  personal_note?: string | null;
}

export interface MediaItemCreate {
  category: CategoryCode;
  title_ru: string;
  title_original?: string | null;
  title_en?: string | null;
  description?: string | null;
  release_date?: string | null;
  release_year?: number | null;
  image_url?: string | null;
  rating?: number | null;
  logo_url?: string | null;
  backdrop_url?: string | null;
  screenshots?: string[];
  source_format?: string | null;
  publication_status?: string | null;
}

export interface ImageUploadResponse {
  url: string;
  filename: string;
  size_bytes: number;
  content_type: string;
}

export const SORT_FIELD_LABELS_RU: Record<SortField, string> = {
  created_at: 'По дате добавления',
  updated_at: 'По дате изменения',
  release_date: 'По дате выхода',
  release_year: 'По году',
  rating: 'По рейтингу',
  title_ru: 'По названию',
  title_original: 'По оригинальному названию',
};

export type AdapterHealthStatus =
  | 'available'
  | 'not_implemented'
  | 'not_configured'
  | 'error';

export interface AdapterInfo {
  source: string;
  status: AdapterHealthStatus;
  detail: string | null;
}

export type ImportJobStatus =
  | 'queued'
  | 'running'
  | 'paused'
  | 'failed'
  | 'completed'
  | 'cancelled'
  | 'partial';

export interface ImportJobError {
  kind: string;
  stage: string;
  message: string;
}

export interface PageCursor {
  page: number;
  token: string | null;
}

export interface ImportJob {
  id: string;
  source: string;
  scope: string;
  status: ImportJobStatus;
  page_size: number;
  max_items: number;
  max_pages: number;
  checkpoint: PageCursor | null;
  pages_fetched: number;
  retries: number;
  items_seen: number;
  items_imported: number;
  items_existing: number;
  items_skipped: number;
  items_failed: number;
  errors: ImportJobError[];
  created_at: string;
  updated_at: string;
  finished_at: string | null;
}

export interface ImportJobListResponse {
  items: ImportJob[];
  total: number;
}

export interface ImportJobCreate {
  source: string;
  scope?: 'popular' | 'incremental';
  category?: CategoryCode;
  page_size?: number;
  max_items?: number;
  max_pages?: number;
}

export interface ImportSyncRequest {
  source: string;
  category?: CategoryCode;
  page_size?: number;
  max_items?: number;
  max_pages?: number;
}

export interface SyncCursor {
  source: string;
  last_synced_at: string | null;
  cursor_token: string | null;
  last_page: number | null;
  completeness: string;
  updated_at: string;
}

export interface SyncHistoryEntry {
  id: number;
  job_id: string | null;
  source: string;
  scope: string;
  status: string;
  items_seen: number;
  items_imported: number;
  items_existing: number;
  items_skipped: number;
  items_failed: number;
  started_at: string;
  finished_at: string | null;
  detail: string | null;
}

export interface ExternalSearchResultItem {
  external_source: string;
  external_id: string;
  category: CategoryCode;
  title_ru: string;
  title_original: string | null;
  title_en: string | null;
  description: string | null;
  release_date: string | null;
  release_year: number | null;
  image_url: string | null;
  rating: number | null;
  existing_status?: LibraryStatus | null;
  existing_user_rating?: number | null;
  existing_is_favorite?: boolean;
  logo_url: string | null;
  backdrop_url: string | null;
  screenshots: string[];
  source_format: string | null;
  publication_status?: string | null;
  existing_media_id: number | null;
}

export interface ExternalSearchResponse {
  source: string;
  query: string;
  items: ExternalSearchResultItem[];
}

export type ExternalImportItemRequest = Omit<
  ExternalSearchResultItem,
  'existing_media_id' | 'existing_status' | 'existing_user_rating' | 'existing_is_favorite'
>;

export type RecommendationTargetType = 'game' | 'movie' | 'series' | 'anime' | 'animation' | 'manga';

export interface RecommendationProfileItem {
  media_id: number;
  category: string;
  title_ru: string;
  title_original: string | null;
  release_year: number | null;
  status: string;
  user_rating: number;
  is_favorite: boolean;
  personal_note: string | null;
}

export interface RecommendationProfileResponse {
  model: string;
  provider_url: string;
  configured: boolean;
  rated_count: number;
  excluded_count: number;
  average_rating: number | null;
  rated_items: RecommendationProfileItem[];
  prompt_preview: string;
}

export interface RecommendationRequest {
  target_type: RecommendationTargetType;
  count?: number;
  custom_wish?: string | null;
  exclude_titles?: string[];
}

export interface RecommendationItem {
  title_ru: string;
  title_original: string | null;
  title_en: string | null;
  category: CategoryCode;
  release_date: string | null;
  release_year: number | null;
  description: string | null;
  reason: string;
  recommendation_kind?: 'hit' | 'unexpected' | null;
  genres?: string | null;
  risks?: string | null;
  completion_info?: string | null;
  audience_rating_text?: string | null;
  image_url: string | null;
  rating: number | null;
  logo_url: string | null;
  backdrop_url: string | null;
  screenshots: string[];
  source_format: string | null;
  publication_status?: string | null;
  external_source: string | null;
  external_id: string | null;
  existing_media_id: number | null;
  existing_status: LibraryStatus | null;
  existing_user_rating: number | null;
  existing_is_favorite: boolean;
}

export interface RecommendationResponse {
  target_type: RecommendationTargetType;
  model: string;
  rated_count: number;
  excluded_count: number;
  prompt_used: string;
  items: RecommendationItem[];
}

export interface BackupInfo {
  name: string;
  size_bytes: number;
  modified_at: string;
}

export interface BackupListResponse {
  items: BackupInfo[];
  total: number;
}

export interface BackupDatabaseEntry {
  path: string;
  size_bytes: number;
  sha256: string;
}

export interface BackupManifest {
  format: string;
  format_version: number;
  app_version: string;
  schema_version: string | null;
  created_at: string;
  database: BackupDatabaseEntry;
  counts: Record<string, number>;
  secrets_included: boolean;
  note: string | null;
  excluded: string[];
}

export interface BackupCreateResponse {
  name: string;
  archive_sha256: string;
  archive_size_bytes: number;
  database_sha256: string;
  database_size_bytes: number;
  manifest: BackupManifest;
}

export interface BackupValidationResponse {
  name: string;
  valid: boolean;
  problems: string[];
  manifest: BackupManifest | null;
  archive_sha256: string | null;
  archive_size_bytes: number | null;
  database_sha256: string | null;
  database_size_bytes: number | null;
  schema_version: string | null;
  counts: Record<string, number>;
  entries: string[];
}

export interface BackupRestoreResponse {
  name: string;
  restored: boolean;
  database_sha256: string;
  database_size_bytes: number;
  schema_version: string | null;
  counts: Record<string, number>;
  previous_copy: string | null;
  manifest: BackupManifest;
}

// --- Settings & Theme -------------------------------------------------------

export type ThemePresetCode =
  | 'midnight'
  | 'amethyst'
  | 'emerald'
  | 'amber'
  | 'cyber_rose'
  | 'nordic'
  | 'paper_light'
  | 'warm_sand'
  | 'custom';

export interface PaletteColors {
  bg: string;
  surface: string;
  surface2: string;
  accent: string;
  text: string;
  textMuted: string;
}

export type BorderRadiusOption = 'sharp' | 'medium' | 'rounded';
export type DensityOption = 'compact' | 'comfortable' | 'spacious';
export type CardSizeOption = 'small' | 'medium' | 'large';
export type FontScaleOption = 90 | 100 | 110;
export type HeaderStyleOption = 'glass' | 'solid';

export interface AppearanceSettings {
  preset: ThemePresetCode;
  custom_colors: PaletteColors | null;
  border_radius: BorderRadiusOption;
  density: DensityOption;
  card_size: CardSizeOption;
  font_scale: FontScaleOption;
  header_style: HeaderStyleOption;
  reduce_motion: boolean;
}

export interface ExperienceSettings {
  default_view: 'grid' | 'list';
  default_page_size: 20 | 40 | 60 | 100;
  default_sort: SortField;
  default_order: SortOrder;
  infinite_scroll: boolean;
  show_ratings_on_cards: boolean;
  show_original_titles: boolean;
  show_quick_actions: boolean;
}

export interface AiSettings {
  model: string;
  base_url: string;
  fallback_enabled: boolean;
  fallback_models: string[];
  configured: boolean;
  api_key_hint: string | null;
  proxy_url: string | null;
}

export interface AiSettingsUpdate {
  model?: string;
  base_url?: string;
  fallback_enabled?: boolean;
  fallback_models?: string[];
  api_key?: string;
}

export interface AppSettings {
  ai: AiSettings;
  appearance: AppearanceSettings;
  experience: ExperienceSettings;
}

export interface AppSettingsUpdate {
  ai?: AiSettingsUpdate;
  appearance?: AppearanceSettings;
  experience?: ExperienceSettings;
}

export interface AiModelsResponse {
  models: string[];
  source: 'live' | 'preset';
  detail: string | null;
}

export interface AiTestResponse {
  ok: boolean;
  model: string;
  latency_ms: number;
  detail: string;
}
