import { useEffect, useRef, useState } from 'react';

export function useLiveStream(enabled, handlers) {
  const [live, setLive] = useState(false);
  const handlersRef = useRef(handlers);
  handlersRef.current = handlers;

  useEffect(() => {
    if (!enabled) return undefined;
    const es = new EventSource('/api/stream');
    es.onopen = () => setLive(true);
    es.onerror = () => setLive(false);

    const names = Object.keys(handlersRef.current);
    const bound = names.map((name) => {
      const fn = (e) => handlersRef.current[name]?.(e);
      es.addEventListener(name, fn);
      return [name, fn];
    });

    return () => {
      bound.forEach(([name, fn]) => es.removeEventListener(name, fn));
      es.close();
      setLive(false);
    };
  }, [enabled]);

  return live;
}
