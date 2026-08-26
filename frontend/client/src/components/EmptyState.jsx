import Icon from '../icons/Icon.jsx';

export default function EmptyState({ icon, title, message }) {
  return (
    <div className="empty">
      <div className="et">
        <Icon name={icon} />
      </div>
      <b>{title}</b>
      <p>{message}</p>
    </div>
  );
}
