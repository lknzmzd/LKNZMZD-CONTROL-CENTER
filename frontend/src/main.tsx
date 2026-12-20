import { StrictMode, useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import './style.css';
import GitHubInventory from './GitHubInventory';
import Infrastructure from './Infrastructure';

type Project = { id: string; name: string; category: string; description: string; health: 'unmonitored' };
type Registry = { source: 'local' | 'example'; projects: Project[] };
type Health = { status: 'ok'; version: string };

async function get<T>(path: string, signal: AbortSignal): Promise<T> {
  const response = await fetch(path, { signal, cache: 'no-store' });
  if (!response.ok) throw new Error('HTTP ' + response.status);
  return response.json() as Promise<T>;
}

function App() {
  const [registry, setRegistry] = useState<Registry | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [error, setError] = useState(false);
  const [loading, setLoading] = useState(true);
  const [revision, setRevision] = useState(0);
  const [query, setQuery] = useState('');
  const [category, setCategory] = useState('');
  const [checked, setChecked] = useState<string | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 8000);
    setLoading(true);
    setError(false);
    setRegistry(null);
    setHealth(null);
    setChecked(null);
    Promise.allSettled([
      get<Health>('/api/health', controller.signal),
      get<Registry>('/api/projects', controller.signal)
    ]).then(([h, r]) => {
      if (disposed) return;
      if (h.status === 'fulfilled') setHealth(h.value);
      if (r.status === 'fulfilled') setRegistry(r.value);
      setError(h.status === 'rejected' || r.status === 'rejected');
      setChecked(new Date().toLocaleTimeString());
      setLoading(false);
      window.clearTimeout(timeout);
    });
    let disposed = false;
    return () => { disposed = true; controller.abort(); window.clearTimeout(timeout); };
  }, [revision]);
  const projects = registry?.projects ?? [];
  const categories = [...new Set(projects.map(p => p.category))].sort();
  const effectiveCategory = categories.includes(category) ? category : '';
  const shown = projects.filter(p =>
    (!effectiveCategory || p.category === effectiveCategory) &&
    (p.name + ' ' + p.category + ' ' + p.description).toLowerCase().includes(query.trim().toLowerCase())
  );
  return <div className="shell">
    <aside><div className="brand"><span className="mark">L</span><div>LKNZMZD<small>OPERATIONS</small></div></div>
      <nav aria-label="Main"><a href="#overview">Overview</a><a href="#projects">Project registry</a><a href="#github">GitHub intelligence</a><a href="#infrastructure">Server infrastructure</a><a href="#system">System status</a></nav>
      <div className="sidefoot">LOCAL WORKSPACE<br/><span>Read-only · v0.4.0</span></div>
    </aside>
    <main>
      <header id="overview"><div><h1>Control Center</h1><p>One workspace for your engineering ecosystem.</p></div><button onClick={() => setRevision(n => n + 1)} disabled={loading}>{loading ? 'Checking…' : 'Refresh data'}</button></header>
      {error && <div role="alert" className="notice">Some data could not be loaded. Check the local backend and refresh. Missing metrics are not reported as zero.</div>}
      {registry?.source === 'example' && <div className="notice">Example registry — illustrative projects, not live monitoring data.</div>}
      <section className="metrics" aria-label="Overview metrics">
        {[['Registered projects', registry ? projects.length : '—'], ['Categories', registry ? categories.length : '—'], ['Monitored projects', registry ? 0 : '—'], ['Control API', loading ? 'Checking' : health?.status === 'ok' ? 'Reachable' : 'Unavailable']].map(([label,value]) => <article key={label} className="panel metric"><small>{label}</small><strong>{value}</strong></article>)}
      </section>
      <section id="projects" className="panel registry"><div className="section-head"><div><p className="eyebrow">INVENTORY</p><h2>Project registry</h2></div><span>{registry ? shown.length + ' / ' + projects.length : '—'}</span></div>
        <div className="filters"><label>Search<input value={query} onChange={e => setQuery(e.target.value)} placeholder="Project name or description"/></label><label>Category<select value={effectiveCategory} onChange={e => setCategory(e.target.value)}><option value="">All categories</option>{categories.map(c => <option key={c}>{c}</option>)}</select></label></div>
        <div className="projects">{shown.map(p => <article className="project" key={p.id}><div className="project-icon">{p.name.slice(0,2).toUpperCase()}</div><div><small>{p.category}</small><h3>{p.name}</h3><p>{p.description}</p></div><span className="pill">Not monitored</span></article>)}</div>
        {!shown.length && <p className="empty">{loading ? 'Loading registry…' : !registry ? 'Registry unavailable.' : 'No matching projects.'}</p>}
      </section>
      <GitHubInventory revision={revision}/><Infrastructure revision={revision}/><section id="system" className="panel system"><p className="eyebrow">DIAGNOSTICS</p><h2>System status</h2><dl><dt>Control API version</dt><dd>{health?.version ?? '—'}</dd><dt>Registry source</dt><dd>{registry?.source ?? 'Unavailable'}</dd><dt>Last check (local time)</dt><dd>{checked ?? '—'}</dd><dt>Remote operations</dt><dd>Disabled</dd></dl></section>
      <footer>Local operations workspace · Remote actions disabled.</footer>
    </main>
  </div>;
}
createRoot(document.getElementById('root')!).render(<StrictMode><App/></StrictMode>);
