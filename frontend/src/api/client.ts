// Единственный API-клиент приложения. Обращается только к /api/v1,
// напрямую к SQLite не обращаемся.
import type {
  AdapterInfo,
  AiModelsResponse,
  AiTestResponse,
  AppSettings,
  AppSettingsUpdate,
  BackupCreateResponse,
  BackupListResponse,
  BackupRestoreResponse,
  BackupValidationResponse,
  CatalogStats,
  Category,
  CategoryCode,
  ExternalImportItemRequest,
  ExternalSearchResponse,
  FormatCount,
  ImageUploadResponse,
  ImportJob,
  ImportJobCreate,
  ImportJobListResponse,
  ImportSyncRequest,
  LibraryUpdate,
  MediaItem,
  MediaItemCreate,
  MediaListQuery,
  MediaListResponse,
  RecommendationProfileResponse,
  RecommendationRequest,
  RecommendationResponse,
  SyncCursor,
  SyncHistoryEntry,
} from './types';

const API_BASE = '/api/v1';

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
    this.name = 'ApiError';
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      headers: { 'Content-Type': 'application/json' },
      ...init,
    });
  } catch (err) {
    throw new ApiError(0, 'Не удалось связаться с сервером. Проверьте, что backend запущен.');
  }
  if (!response.ok) {
    let detail = `Ошибка сервера: ${response.status}`;
    try {
      const body = await response.json();
      if (typeof body?.detail === 'string') {
        detail = body.detail;
      } else if (Array.isArray(body?.detail) && body.detail.length > 0) {
        detail = body.detail.map((d: { msg?: string }) => d?.msg ?? JSON.stringify(d)).join('; ');
      } else if (body?.detail && typeof body.detail === 'object') {
        const msg = typeof body.detail.message === 'string' ? body.detail.message : '';
        const problems = Array.isArray(body.detail.problems)
          ? body.detail.problems.filter((p: unknown): p is string => typeof p === 'string')
          : [];
        if (msg && problems.length > 0) detail = `${msg}: ${problems.join('; ')}`;
        else if (msg) detail = msg;
        else if (problems.length > 0) detail = problems.join('; ');
      }
    } catch {
      // тело не JSON — оставляем стандартное сообщение
    }
    throw new ApiError(response.status, detail);
  }
  return (await response.json()) as T;
}

function buildListQuery(query: MediaListQuery): string {
  const params = new URLSearchParams();
  if (query.q) params.set('q', query.q);
  if (query.category) params.set('category', query.category);
  if (query.status) params.set('status', query.status);
  if (typeof query.is_favorite === 'boolean') params.set('is_favorite', String(query.is_favorite));
  if (query.include_archived) params.set('include_archived', 'true');
  if (typeof query.year === 'number') params.set('year', String(query.year));
  if (typeof query.year_from === 'number') params.set('year_from', String(query.year_from));
  if (typeof query.year_to === 'number') params.set('year_to', String(query.year_to));
  if (query.release_state) params.set('release_state', query.release_state);
  if (query.publication_status) params.set('publication_status', query.publication_status);
  if (query.source_format) params.set('source_format', query.source_format);
  if (query.sort) params.set('sort', query.sort);
  if (query.order) params.set('order', query.order);
  if (query.page) params.set('page', String(query.page));
  if (query.page_size) params.set('page_size', String(query.page_size));
  const s = params.toString();
  return s ? `?${s}` : '';
}

export const api = {
  health: () => request<{ status: string; version: string }>('/health'),

  listCategories: () => request<Category[]>('/categories'),

  getStats: () => request<CatalogStats>('/stats'),

  listMedia: (query: MediaListQuery = {}) =>
    request<MediaListResponse>(`/media${buildListQuery(query)}`),

  listYears: (category?: CategoryCode) =>
    request<number[]>(`/media/years${category ? `?category=${encodeURIComponent(category)}` : ''}`),

  listFormats: (category?: CategoryCode, includeArchived = false) => {
    const params = new URLSearchParams();
    if (category) params.set('category', category);
    if (includeArchived) params.set('include_archived', 'true');
    const qs = params.toString();
    return request<FormatCount[]>(`/media/formats${qs ? `?${qs}` : ''}`);
  },

  getMedia: (id: number) => request<MediaItem>(`/media/${id}`),

  createMedia: (payload: MediaItemCreate) =>
    request<MediaItem>('/media', { method: 'POST', body: JSON.stringify(payload) }),

  uploadMediaImage: (dataBase64: string, filename?: string) =>
    request<ImageUploadResponse>('/media/upload-image', {
      method: 'POST',
      body: JSON.stringify({ data_base64: dataBase64, filename }),
    }),

  updateLibrary: (mediaId: number, payload: LibraryUpdate) =>
    request<LibraryUpdate & { media_id: number }>(`/media/${mediaId}/library`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),

  listAdapters: () => request<AdapterInfo[]>('/imports/adapters'),

  listImportJobs: () => request<ImportJobListResponse>('/imports'),

  createImportJob: (payload: ImportJobCreate) =>
    request<ImportJob>('/imports', { method: 'POST', body: JSON.stringify(payload) }),

  runImportJob: (jobId: string, pageLimit?: number) =>
    request<ImportJob>(`/imports/${encodeURIComponent(jobId)}/run`, {
      method: 'POST',
      body: JSON.stringify(pageLimit ? { page_limit: pageLimit } : {}),
    }),

  pauseImportJob: (jobId: string) =>
    request<ImportJob>(`/imports/${encodeURIComponent(jobId)}/pause`, { method: 'POST' }),

  cancelImportJob: (jobId: string) =>
    request<ImportJob>(`/imports/${encodeURIComponent(jobId)}/cancel`, { method: 'POST' }),

  listSyncCursors: () => request<SyncCursor[]>('/imports/cursors'),

  listSyncHistory: () => request<SyncHistoryEntry[]>('/imports/history'),

  runSync: (payload: ImportSyncRequest) =>
    request<ImportJob>('/imports/sync', { method: 'POST', body: JSON.stringify(payload) }),

  backfillMangaDexStatuses: () =>
    request<{ updated: number; remaining_without_status: number }>(
      '/imports/mangadex-backfill-status',
      { method: 'POST' },
    ),

  saveTmdbKey: (key: string) =>
    request<AdapterInfo>('/imports/tmdb-key', {
      method: 'POST',
      body: JSON.stringify({ key }),
    }),

  searchExternal: (source: string, q: string, limit = 10) => {
    const params = new URLSearchParams({ source, q, limit: String(limit) });
    return request<ExternalSearchResponse>(`/imports/search?${params.toString()}`);
  },

  addExternalItem: (payload: ExternalImportItemRequest) =>
    request<MediaItem>('/imports/add-item', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  listBackups: () => request<BackupListResponse>('/backup'),

  createBackup: (note?: string) =>
    request<BackupCreateResponse>('/backup/create', {
      method: 'POST',
      body: JSON.stringify(note?.trim() ? { note: note.trim() } : {}),
    }),

  validateBackup: (name: string) =>
    request<BackupValidationResponse>('/backup/validate', {
      method: 'POST',
      body: JSON.stringify({ name }),
    }),

  restoreBackup: (name: string) =>
    request<BackupRestoreResponse>('/backup/restore', {
      method: 'POST',
      body: JSON.stringify({ name, confirm: true }),
    }),

  getRecommendationProfile: () =>
    request<RecommendationProfileResponse>('/recommendations/profile'),

  generateRecommendations: (payload: RecommendationRequest) =>
    request<RecommendationResponse>('/recommendations', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  getSettings: () => request<AppSettings>('/settings'),

  updateSettings: (payload: AppSettingsUpdate) =>
    request<AppSettings>('/settings', {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),

  listAiModels: () => request<AiModelsResponse>('/settings/ai/models'),

  testAiConnection: () =>
    request<AiTestResponse>('/settings/ai/test', {
      method: 'POST',
    }),
};
