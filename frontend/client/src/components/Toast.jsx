import { createContext, useCallback, useContext, useRef, useState } from 'react';

const ToastContext = createContext(null);

export function ToastProvider({ children }) {
  const [state, setState] = useState({ on: false, msg: '', err: false });
  const timer = useRef(null);

  const toast = useCallback((msg, kind) => {
    setState({ on: true, msg, err: kind === 'err' });
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setState((s) => ({ ...s, on: false })), 4200);
  }, []);

  return (
    <ToastContext.Provider value={toast}>
      {children}
      <div className={'toast' + (state.on ? ' on' : '') + (state.err ? ' err' : '')}>
        <i className="tb" />
        <span>{state.msg}</span>
      </div>
    </ToastContext.Provider>
  );
}

export const useToast = () => useContext(ToastContext);
