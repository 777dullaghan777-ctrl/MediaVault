import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError } from '../api/client';

export interface UseAsyncOptions<T> {
  initialData?: T | null;
  skipInitialFetch?: boolean;
}

// Универсальный хук для запросов: loading / refreshing / error / data.
// Сохраняет предыдущие данные при повторной загрузке, чтобы интерфейс не «прыгал» и не моргал.
export function useAsync<T>(
  fn: () => Promise<T>,
  deps: unknown[],
  options?: UseAsyncOptions<T>,
) {
  const [data, setData] = useState<T | null>(() => options?.initialData ?? null);
  const [fetching, setFetching] = useState<boolean>(() => !options?.skipInitialFetch);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const skipFirstRef = useRef<boolean>(Boolean(options?.skipInitialFetch));

  const reload = useCallback(() => setReloadKey((k) => k + 1), []);

  useEffect(() => {
    if (skipFirstRef.current) {
      skipFirstRef.current = false;
      setFetching(false);
      return;
    }

    let cancelled = false;
    setFetching(true);
    setError(null);
    fn()
      .then((result) => {
        if (!cancelled) setData(result);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        if (err instanceof ApiError) setError(err.message);
        else if (err instanceof Error) setError(err.message);
        else setError('Неизвестная ошибка');
      })
      .finally(() => {
        if (!cancelled) setFetching(false);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, reloadKey]);

  const loading = fetching && data === null;
  const refreshing = fetching && data !== null;

  return { data, setData, loading, refreshing, error, reload };
}
