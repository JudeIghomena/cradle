// Loads data for a key (a memoised object that changes when the request should run again: a new period,
// page or "Try again"). Keeps the last data shown while the next request runs; a stale answer is dropped.
import { useEffect, useState } from "react";

export function useLoad<K, T>(key: K, load: (key: K, signal: AbortSignal) => Promise<T>): { data: T | null; failed: boolean } {
  const [data, setData] = useState<T | null>(null);
  // The request whose load failed, so the next request clears the error by itself.
  const [failedFor, setFailedFor] = useState<K | null>(null);
  useEffect(() => {
    const abort = new AbortController();
    load(key, abort.signal).then(
      (value) => {
        if (!abort.signal.aborted) setData(value);
      },
      () => {
        if (!abort.signal.aborted) setFailedFor(key);
      },
    );
    return () => abort.abort();
  }, [key, load]);
  return { data, failed: failedFor === key };
}
