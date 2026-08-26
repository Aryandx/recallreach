import { useEffect, useState } from 'react';
import { countdown } from '../format.js';

export function useCountdown(nextRunAt) {
  const [text, setText] = useState('—');
  useEffect(() => {
    if (!nextRunAt) {
      setText('—');
      return undefined;
    }
    setText(countdown(nextRunAt));
    const id = setInterval(() => setText(countdown(nextRunAt)), 1000);
    return () => clearInterval(id);
  }, [nextRunAt]);
  return text;
}
