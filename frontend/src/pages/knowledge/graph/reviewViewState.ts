import { createContext, useContext, useEffect, useState } from 'react';

export const ReviewViewStateContext = createContext<Map<string, unknown> | null>(null);

export function useReviewViewState<T>(key: string, initialValue: T) {
  const cache = useContext(ReviewViewStateContext);
  const [value, setValue] = useState<T>(() =>
    cache?.has(key) ? cache.get(key) as T : initialValue,
  );
  useEffect(() => {
    cache?.set(key, value);
  }, [cache, key, value]);
  return [value, setValue] as const;
}
