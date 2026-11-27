import { useState } from 'react';
import { api } from '../api/client';
import type {
  BackupCreateResponse,
  BackupRestoreResponse,
  BackupValidationResponse,
} from '../api/types';
import { useAsync } from '../hooks/useAsync';
import { invalidateAllListSnapshots } from '../lib/listStateCache';

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} Б`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} КБ`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} МБ`;
}

function formatDateTime(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('ru-RU');
}

interface Props {
  embedded?: boolean;
}

export function BackupsPage({ embedded = false }: Props) {
  const [reloadKey, setReloadKey] = useState(0);
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [createdInfo, setCreatedInfo] = useState<BackupCreateResponse | null>(null);
  const [validationInfo, setValidationInfo] = useState<BackupValidationResponse | null>(null);
  const [restoreTarget, setRestoreTarget] = useState<string | null>(null);
  const [restoreConfirmed, setRestoreConfirmed] = useState(false);
  const [restoredInfo, setRestoredInfo] = useState<BackupRestoreResponse | null>(null);

  const { data, loading, error: listError, reload } = useAsync(
    () => api.listBackups(),
    [reloadKey],
  );

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault();
    setBusy('create');
    setError(null);
    setCreatedInfo(null);
    try {
      const res = await api.createBackup(note);
      setCreatedInfo(res);
      setNote('');
      setReloadKey((k) => k + 1);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось создать резервную копию');
    } finally {
      setBusy(null);
    }
  }

  async function handleValidate(name: string) {
    setBusy(`validate:${name}`);
    setError(null);
    setValidationInfo(null);
    try {
      const res = await api.validateBackup(name);
      setValidationInfo(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Ошибка проверки архива');
    } finally {
      setBusy(null);
    }
  }

  async function handleRestore(name: string) {
    if (!restoreConfirmed) return;
    setBusy(`restore:${name}`);
    setError(null);
    setRestoredInfo(null);
    try {
      const res = await api.restoreBackup(name);
      invalidateAllListSnapshots();
      setRestoredInfo(res);
      setRestoreTarget(null);
      setRestoreConfirmed(false);
      setReloadKey((k) => k + 1);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Ошибка восстановления');
    } finally {
      setBusy(null);
    }
  }

  const content = (
    <>
      {embedded ? (
        <h2>Резервное копирование и восстановление</h2>
      ) : (
        <h1>Резервное копирование и восстановление</h1>
      )}
      <p className="muted">
        Архивы создаются через SQLite Online Backup API с проверкой целостности и SHA-256. Ключи из
        .env и секреты в архив не включаются.
      </p>

      <section className="section-block panel-card">
        <h2>Создать резервную копию</h2>
        <form className="inline-form" onSubmit={handleCreate}>
          <input
            type="text"
            maxLength={500}
            aria-label="Заметка к резервной копии"
            placeholder="Комментарий к бэкапу (необязательно)…"
            value={note}
            onChange={(e) => setNote(e.target.value)}
          />
          <button type="submit" disabled={busy !== null}>
            {busy === 'create' ? 'Создание…' : 'Создать бэкап'}
          </button>
        </form>
      </section>

      {error && <div className="banner banner--error">{error}</div>}

      {createdInfo && (
        <section className="banner banner--success">
          <p>
            <strong>Создан архив:</strong> {createdInfo.name} ({formatBytes(createdInfo.archive_size_bytes)})
          </p>
          <p className="small">
            SHA-256 архива: <code>{createdInfo.archive_sha256}</code>
          </p>
          <p className="small">
            Схема: {createdInfo.manifest.schema_version ?? '—'} · Произведений:{' '}
            {createdInfo.manifest.counts.media_items ?? 0} · Записей библиотеки:{' '}
            {createdInfo.manifest.counts.user_library ?? 0}
          </p>
        </section>
      )}

      {restoredInfo && (
        <section className="banner banner--success">
          <p>
            <strong>База восстановлена из:</strong> {restoredInfo.name}
          </p>
          <p className="small">
            Схема: {restoredInfo.schema_version ?? '—'} · Произведений:{' '}
            {restoredInfo.counts.media_items ?? 0} · Записей библиотеки:{' '}
            {restoredInfo.counts.user_library ?? 0}
          </p>
          {restoredInfo.previous_copy && (
            <p className="small">
              Страховочная копия предыдущей БД: <code>{restoredInfo.previous_copy}</code>
            </p>
          )}
        </section>
      )}

      {validationInfo && (
        <section
          className={`banner ${validationInfo.valid ? 'banner--success' : 'banner--error'}`}
        >
          <p>
            <strong>Проверка архива {validationInfo.name}:</strong>{' '}
            {validationInfo.valid ? 'Архив корректен и готов к восстановлению' : 'Обнаружены проблемы'}
          </p>
          {validationInfo.schema_version && (
            <p className="small">
              Схема: {validationInfo.schema_version} · Произведений:{' '}
              {validationInfo.counts.media_items ?? 0} · Библиотека:{' '}
              {validationInfo.counts.user_library ?? 0}
            </p>
          )}
          {validationInfo.archive_sha256 && (
            <p className="small">
              SHA-256 архива: <code>{validationInfo.archive_sha256}</code>
            </p>
          )}
          {validationInfo.problems.length > 0 && (
            <ul className="error-list">
              {validationInfo.problems.map((p, idx) => (
                <li key={idx}>{p}</li>
              ))}
            </ul>
          )}
        </section>
      )}

      {restoreTarget && (
        <section className="panel-card confirm-box">
          <h2>Подтверждение восстановления</h2>
          <p>
            Вы собираетесь заменить текущую базу данных содержимым архива{' '}
            <strong>{restoreTarget}</strong>. Перед заменой будет создана страховочная копия
            текущей БД.
          </p>
          <label className="library-controls__favorite">
            <input
              type="checkbox"
              checked={restoreConfirmed}
              onChange={(e) => setRestoreConfirmed(e.target.checked)}
            />
            Подтверждаю восстановление из {restoreTarget}
          </label>
          <div className="panel-card__actions">
            <button
              type="button"
              className="btn-danger"
              disabled={!restoreConfirmed || busy !== null}
              onClick={() => handleRestore(restoreTarget)}
            >
              {busy === `restore:${restoreTarget}` ? 'Восстановление…' : 'Восстановить базу'}
            </button>
            <button
              type="button"
              disabled={busy !== null}
              onClick={() => {
                setRestoreTarget(null);
                setRestoreConfirmed(false);
              }}
            >
              Отмена
            </button>
          </div>
        </section>
      )}

      <section className="section-block">
        <h2>Доступные архивы</h2>
        {loading && <p className="muted">Загрузка списка архивов…</p>}
        {listError && (
          <div className="state state--error">
            <p>Ошибка: {listError}</p>
            <button type="button" onClick={reload}>
              Повторить
            </button>
          </div>
        )}
        {data && data.items.length === 0 && (
          <p className="muted">Резервных копий пока нет.</p>
        )}
        {data && data.items.length > 0 && (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Файл</th>
                  <th>Размер</th>
                  <th>Дата изменения</th>
                  <th>Действия</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((backup) => (
                  <tr key={backup.name}>
                    <td>
                      <code>{backup.name}</code>
                    </td>
                    <td>{formatBytes(backup.size_bytes)}</td>
                    <td>{formatDateTime(backup.modified_at)}</td>
                    <td className="table-actions">
                      <button
                        type="button"
                        disabled={busy !== null}
                        onClick={() => handleValidate(backup.name)}
                      >
                        {busy === `validate:${backup.name}` ? 'Проверка…' : 'Проверить'}
                      </button>
                      <button
                        type="button"
                        disabled={busy !== null}
                        onClick={() => {
                          setRestoreTarget(backup.name);
                          setRestoreConfirmed(false);
                        }}
                      >
                        Восстановить
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );

  return embedded ? <div className="settings-embedded">{content}</div> : <main className="page">{content}</main>;
}
