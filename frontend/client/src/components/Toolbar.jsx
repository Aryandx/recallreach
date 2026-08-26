import Icon from '../icons/Icon.jsx';

export function FilterTabs({ options, value, onChange }) {
  return (
    <div className="tabs">
      {options.map((opt) => (
        <button key={opt.value} className={`tab${opt.value === value ? ' on' : ''}`} onClick={() => onChange(opt.value)}>
          {opt.label}
        </button>
      ))}
    </div>
  );
}

export function SearchBox({ value, onChange, placeholder = 'Search…' }) {
  return (
    <div className="searchwrap">
      <Icon name="search" />
      <input value={value} onChange={(e) => onChange(e.target.value)} placeholder={placeholder} />
    </div>
  );
}
