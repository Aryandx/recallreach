import PageHead from '../components/PageHead.jsx';

export default function HowItWorks() {
  return (
    <>
      <PageHead
        eyebrow="HOW IT WORKS"
        title="Design notes"
        sub="What this does, what it refuses to do, and why the matching is harder than a lookup."
      />

      <div className="g11">
        <div className="card">
          <div className="chead"><h3>The problem</h3></div>
          <div className="cbody" style={{ lineHeight: 1.75, fontSize: 13.5 }}>
            <p style={{ marginBottom: 11 }}>
              CDSCO tests medicine samples and publishes the ones that fail. The list is public — but it is a list
              of <em>batches</em>, and a pharmacist holds <em>stock</em>. Joining the two is manual work nobody has
              time to do every month, so failed batches stay on shelves and get sold.
            </p>
            <p>This turns the direction around. Instead of a pharmacist searching the list, the list watches the shelf — automatically, every few hours.</p>
          </div>
        </div>

        <div className="card">
          <div className="chead"><h3>The five stages</h3></div>
          <div className="ml">
            <div className="mrow"><span><b>1 · INTAKE</b> — stock arrives by CSV from billing software</span></div>
            <div className="mrow"><span><b>2 · MATCH</b> — each line is compared against every published batch</span></div>
            <div className="mrow"><span><b>3 · ALERT</b> — ranked by danger, not by date</span></div>
            <div className="mrow"><span><b>4 · ACT</b> — quarantine, return, escalate or dismiss</span></div>
            <div className="mrow"><span><b>5 · LEDGER</b> — the decision becomes evidence</span></div>
          </div>
        </div>
      </div>

      <div className="card">
        <div className="chead"><h3>Why matching is not a simple lookup</h3></div>
        <div className="cbody" style={{ lineHeight: 1.75, fontSize: 13.5, color: 'var(--ink2)' }}>
          <p style={{ marginBottom: 11 }}>
            <b style={{ color: 'var(--ink)' }}>The published data is damaged.</b> Batch codes arrive with line
            breaks inside them; product names arrive with broken characters where an encoding step failed. Roughly
            one record in twelve needs repair before it can be compared at all — and an unrepaired record fails
            silently, which is the worst outcome because the screen still says clear.
          </p>
          <p style={{ marginBottom: 11 }}>
            <b style={{ color: 'var(--ink)' }}>Batch codes are not unique.</b> Different companies reuse the same
            short codes. The batch signal carries 0.60 of the score and the alert threshold is 0.75 — so a batch
            match alone is arithmetically incapable of raising an alert. The medicine name or the manufacturer must
            agree as well.
          </p>
          <p>
            <b style={{ color: 'var(--ink)' }}>Some rows have no batch code at all.</b> When CDSCO reports
            unlabelled or counterfeit product, the batch column holds words like "Not applicable". Those records
            are kept and shown, but never matched — otherwise one placeholder would link two dozen unrelated
            products together.
          </p>
        </div>
      </div>

      <div className="card">
        <div className="chead"><h3>What this deliberately does not do</h3></div>
        <div className="cbody" style={{ lineHeight: 1.75, fontSize: 13.5, color: 'var(--ink2)' }}>
          <p style={{ marginBottom: 10 }}>It does not make a medical judgement. The severity shown is CDSCO's own recall class, derived from which test the sample failed.</p>
          <p style={{ marginBottom: 10 }}>It does not act on its own. No stock is quarantined, no report is sent and no ledger entry is written without a person pressing a button. Dismissals are recorded too.</p>
          <p>It does not claim to see counterfeits CDSCO has not published. If a batch was never tested it will not appear here, and the application says so rather than implying the shelf is clean.</p>
        </div>
      </div>
    </>
  );
}
