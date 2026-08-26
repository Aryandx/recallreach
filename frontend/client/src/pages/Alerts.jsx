import AlertsList from './AlertsList.jsx';

export default function Alerts() {
  return (
    <AlertsList
      eyebrow="NSQ ALERTS"
      title="Batches flagged against your shelf"
      sub="Each open alert pairs one stock line with one published CDSCO finding. Nothing is actioned without you."
      statusFilter="OPEN"
    />
  );
}
