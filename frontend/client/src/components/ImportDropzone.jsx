import { useRef, useState } from 'react';
import Icon from '../icons/Icon.jsx';

export default function ImportDropzone({ onFile }) {
  const inputRef = useRef(null);
  const [over, setOver] = useState(false);

  const stop = (e) => e.preventDefault();

  return (
    <div
      className={'drop' + (over ? ' over' : '')}
      onClick={() => inputRef.current?.click()}
      onDragEnter={(e) => { stop(e); setOver(true); }}
      onDragOver={stop}
      onDragLeave={(e) => { stop(e); setOver(false); }}
      onDrop={(e) => {
        stop(e);
        setOver(false);
        const f = e.dataTransfer.files[0];
        if (f) onFile(f);
      }}
    >
      <div className="dt"><Icon name="upload" /></div>
      <h4>Drop a CSV here, or click to choose</h4>
      <p>Up to 8 MB · title rows above the header are ignored automatically</p>
      <input
        ref={inputRef}
        type="file"
        accept=".csv,.txt,text/csv"
        hidden
        onChange={(e) => e.target.files[0] && onFile(e.target.files[0])}
      />
    </div>
  );
}
