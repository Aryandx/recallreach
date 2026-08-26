export default function Chip({ kind = 'n', flat = false, children }) {
  return <span className={`chip ${kind}${flat ? ' flat' : ''}`}>{children}</span>;
}
