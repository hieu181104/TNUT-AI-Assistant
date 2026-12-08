import { useCallback, useEffect, useRef, useState } from 'react';

/** Auto refresh only while tab is visible; never turns network failure into fake data. */
export function useAutoRefresh<T>(fetcher: () => Promise<T>, intervalMs = 30000) {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const active = useRef(true);
  const busy = useRef(false);

  const refresh = useCallback(async (silent = false) => {
    if (busy.current) return;
    busy.current = true;
    if (!silent) setRefreshing(true);
    try {
      const result = await fetcher();
      if (active.current) {
        setData(result);
        setError(null);
        setUpdatedAt(new Date());
      }
    } catch (err: unknown) {
      if (active.current) setError(err instanceof Error ? err.message : 'Không thể làm mới dữ liệu');
    } finally {
      busy.current = false;
      if (active.current) { setLoading(false); setRefreshing(false); }
    }
  }, [fetcher]);

  useEffect(() => {
    active.current = true;
    void refresh();
    const onVisible = () => { if (!document.hidden) void refresh(true); };
    const timer = window.setInterval(() => { if (!document.hidden) void refresh(true); }, intervalMs);
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      active.current = false;
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [refresh, intervalMs]);
  return { data, error, loading, refreshing, updatedAt, refresh: () => refresh(false) };
}
