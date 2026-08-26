import AlertsList from './AlertsList.jsx';

export default function MatchedBatches() {
  return (
    <AlertsList
      eyebrow="MATCHED BATCHES"
      title="Full match history"
      sub="Every batch that has ever matched your shelf, open or resolved — the complete audit trail behind NSQ Alerts."
      statusFilter="ALL"
    />
  );
}
