import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import PageHead from '../components/PageHead.jsx';
import EmptyState from '../components/EmptyState.jsx';
import ImportDropzone from '../components/ImportDropzone.jsx';
import ImportPreview from '../components/ImportPreview.jsx';
import Chip from '../components/Chip.jsx';
import { upload } from '../api.js';
import { usePharmacyData } from '../hooks/usePharmacyData.jsx';
import { useToast } from '../components/Toast.jsx';

export default function Import() {
  const { pid, stats, loadStats, refresh } = usePharmacyData();
  const toast = useToast();
  const navigate = useNavigate();

  const [preview, setPreview] = useState(null);
  const [file, setFile] = useState(null);
  const [committing, setCommitting] = useState(false);

  useEffect(() => {
    loadStats();
  }, [loadStats]);

  const imports = stats?.pharmacy?.recent_imports || [];

  const handleFile = async (f) => {
    const fd = new FormData();
    fd.append('file', f);
    toast(`Reading ${f.name}…`);
    try {
      const p = await upload(`/api/pharmacy/${pid}/import/preview`, fd);
      setPreview(p);
      setFile(f);
      if (p.ok) toast(`${p.total_rows.toLocaleString('en-IN')} usable lines found`);
    } catch (e) {
      toast(e.message, 'err');
    }
  };

  const commit = async (replace) => {
    if (!file) return;
    if (replace && !confirm('Replace the whole shelf?\n\nEverything currently on shelf is retired and replaced by this file. Ledger history is preserved.')) return;
    const fd = new FormData();
    fd.append('file', file);
    fd.append('replace', replace ? 'true' : 'false');
    setCommitting(true);
    try {
      const r = await upload(`/api/pharmacy/${pid}/import/commit`, fd);
      setPreview(null);
      setFile(null);
      await Promise.all([refresh(), loadStats(true)]);
      toast(
        `${r.inserted} added, ${r.updated} updated` + (r.alerts_opened ? ` — ${r.alerts_opened} alert(s) raised` : ' — no matches found'),
        r.alerts_opened ? 'err' : undefined,
      );
      navigate(r.alerts_opened ? '/alerts' : '/inventory');
    } catch (e) {
      toast(e.message, 'err');
    } finally {
      setCommitting(false);
    }
  };

  return (
    <>
      <PageHead
        eyebrow="IMPORT STOCK"
        title="Bring in your purchase register"
        sub="Export a purchase register or closing-stock report from your billing software. Column names do not need to match anything — they are detected."
      />

      <div className="notice">
        <b>Why import rather than type.</b> Retyping batch numbers is the slowest step and the main cause of missed
        matches — our own measurements show recall drops on mistyped codes. Exports from Marg, Vasu, Tally or a
        plain spreadsheet all work. Sample registers to try:{' '}
        <a href="/api/samples/purchase_register.csv">22 lines</a>,{' '}
        <a href="/api/samples/pharmacy_inventory_full.csv">316 lines</a>, or{' '}
        <a href="/api/samples/pharmacy_inventory_large.csv">1,610 lines</a> (a full chain-branch stock statement).
      </div>

      <ImportDropzone onFile={handleFile} />

      {preview && (
        <ImportPreview
          preview={preview}
          committing={committing}
          onCommit={() => commit(false)}
          onReplace={() => commit(true)}
          onCancel={() => { setPreview(null); setFile(null); }}
        />
      )}

      <div className="card" style={{ marginTop: 16 }}>
        <div className="chead"><h3>Import history</h3><span className="n">{imports.length}</span></div>
        {imports.length ? (
          <div style={{ overflowX: 'auto' }}>
            <table>
              <thead><tr><th>WHEN</th><th>FILE</th><th>BY</th><th>ADDED</th><th>UPDATED</th><th>SKIPPED</th><th>ALERTS</th></tr></thead>
              <tbody>
                {imports.map((r, i) => (
                  <tr key={i}>
                    <td className="tnum faint" style={{ fontSize: 11.5 }}>{(r.created_at || '').replace('T', ' ').slice(0, 16)}</td>
                    <td style={{ fontSize: 12.5 }}>{r.filename}</td>
                    <td className="muted" style={{ fontSize: 12 }}>{r.actor}</td>
                    <td className="tnum">{r.rows_imported}</td>
                    <td className="tnum">{r.rows_updated}</td>
                    <td className="tnum faint">{r.rows_skipped}</td>
                    <td>{r.alerts_opened ? <Chip kind="c">{r.alerts_opened}</Chip> : <span className="faint tnum">0</span>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <EmptyState icon="file" title="No imports yet" message="Your first import will be listed here." />
        )}
      </div>
    </>
  );
}
