import { useEffect, useRef, useState } from 'react';
import RepositoryActivity from './RepositoryActivity';

type Repository = {
  name: string;
  url: string;
  description: string | null;
  language: string | null;
  default_branch: string;
  pushed_at: string | null;
  open_items: number;
  stars: number;
  archived: boolean;
};
type Inventory = {
  status: 'disabled' | 'fresh' | 'stale' | 'unavailable' | 'rate_limited';
  reason: string | null;
  next_attempt_at: string | null;
  snapshot: { fetched_at: string; repositories: Repository[]; possibly_incomplete: boolean } | null;
};

const labels: Record<Inventory['status'], string> = {
  disabled: 'Disabled', fresh: 'Fresh snapshot', stale: 'Stale snapshot',
  unavailable: 'Unavailable', rate_limited: 'Rate limited'
};
const localTime = (value: string | null | undefined) => value ? new Date(value).toLocaleString() : '—';

export default function GitHubInventory({revision}: {revision: number}) {
  const [inventory, setInventory] = useState<Inventory | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [query, setQuery] = useState('');
  const [filter, setFilter] = useState('all');
  const [sort, setSort] = useState('recent');
  const [activityFilter, setActivityFilter] = useState('all');
  const [selected, setSelected] = useState('');
  const detailRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let disposed = false;
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 45000);
    setLoading(true);
    setError(false);
    setInventory(null);
    async function load() {
      try {
        const response = await fetch('/api/github/repositories', { signal: controller.signal, cache: 'no-store' });
        if (!response.ok) throw new Error('HTTP ' + response.status);
        const data = await response.json() as Inventory;
        if (!disposed) setInventory(data);
      } catch {
        if (!disposed) setError(true);
      } finally {
        window.clearTimeout(timeout);
        if (!disposed) setLoading(false);
      }
    }
    void load();
    return () => { disposed = true; controller.abort(); window.clearTimeout(timeout); };
  }, [revision, refresh]);

  const snapshot = inventory?.snapshot;
  const repos = snapshot?.repositories ?? [];
  const asOf = snapshot ? Date.parse(snapshot.fetched_at) : NaN;
  const pushAge = (repo: Repository) => repo.pushed_at ? (asOf - Date.parse(repo.pushed_at)) / 86400000 : NaN;
  const inactive = (repo: Repository) => !repo.archived && pushAge(repo) >= 30;
  const activeRepo = repos.find(repo => repo.name === selected);
  const inspect = (name: string) => { setSelected(name); window.requestAnimationFrame(() => detailRef.current?.scrollIntoView({block:'start',behavior:'smooth'})); };
  const shown = repos.filter(repo =>
    (filter === 'all' || (filter === 'archived' ? repo.archived : !repo.archived)) &&
    (activityFilter === 'all' || (activityFilter === 'idle' ? inactive(repo) : !Number.isFinite(pushAge(repo)))) &&
    (repo.name + ' ' + (repo.description ?? '') + ' ' + (repo.language ?? '')).toLowerCase().includes(query.trim().toLowerCase())
  ).sort((a, b) => sort === 'name' ? a.name.localeCompare(b.name) :
    sort === 'items' ? b.open_items - a.open_items || a.name.localeCompare(b.name) :
    (b.pushed_at ?? '').localeCompare(a.pushed_at ?? '') || a.name.localeCompare(b.name));
  return <section id="github" className="panel registry github">
    <div className="section-head">
      <div><h2>GitHub intelligence</h2><p>Public LKNZMZD repositories · development activity</p></div>
      <button onClick={() => setRefresh(n => n + 1)} disabled={loading}>{loading ? 'Checking…' : 'Check GitHub'}</button>
    </div>
    <div className="github-status" role="status">
      <span className={'pill '+ (inventory?.status === 'fresh' ? 'positive' : inventory?.status === 'stale' || inventory?.status === 'rate_limited' ? 'attention' : '')}>
        {loading ? 'Checking' : error ? 'API unreachable' : inventory ? labels[inventory.status] : 'Unavailable'}
      </span>
      {snapshot && <span>Snapshot: {localTime(snapshot.fetched_at)}</span>}
      {inventory?.next_attempt_at && <span>Next upstream check eligible: {localTime(inventory.next_attempt_at)}</span>}
    </div>
    {error && <p className="notice" role="alert">Control Center could not load its GitHub endpoint. Check the backend connection.</p>}
    {inventory?.status === 'disabled' && <p className="notice">Enable public metadata access with <code>CONTROL_GITHUB_ENABLED=1</code> in the backend environment, then restart the backend. No token is required.</p>}
    {inventory?.reason && inventory.status !== 'disabled' && <p className="notice">{inventory.reason}. {inventory.status === 'stale' ? 'Showing previously retrieved data, not current activity.' : 'No fresh data available.'}</p>}
    {snapshot?.possibly_incomplete && <p className="notice">The scan reached its page limit. Counts and results may be incomplete.</p>}
    <div className="github-stats">
      <div><small>Repositories in snapshot</small><strong>{snapshot ? repos.length : '—'}</strong></div>
      <div><small>Not archived</small><strong>{snapshot ? repos.filter(r => !r.archived).length : '—'}</strong></div>
      <div><small>Archived</small><strong>{snapshot ? repos.filter(r => r.archived).length : '—'}</strong></div>
      <div><small>Open issues + pull requests</small><strong>{snapshot ? repos.reduce((sum,r) => sum + r.open_items, 0) : '—'}</strong></div>
      <div><small>Not archived · no push for 30+ days</small><strong>{snapshot ? repos.filter(inactive).length : '—'}</strong></div>
    </div>
    {snapshot && <>
      <div className="filters">
        <label>Search repositories<input value={query} onChange={e => setQuery(e.target.value)} placeholder="Name, description or language" /></label>
        <label>Archive status<select value={filter} onChange={e => setFilter(e.target.value)}><option value="all">All</option><option value="active">Not archived</option><option value="archived">Archived</option></select></label>
        <label>Push activity<select value={activityFilter} onChange={e => setActivityFilter(e.target.value)}><option value="all">All</option><option value="idle">No push for 30+ days (not archived)</option><option value="unknown">Unknown last push</option></select></label>
        <label>Sort by<select value={sort} onChange={e => setSort(e.target.value)}><option value="recent">Last push</option><option value="name">Name</option><option value="items">Open items</option></select></label>
      </div>
      <p className="result-count">{shown.length} of {repos.length} repositories</p>
      <div className="repo-table-wrap">
        <table className="repo-table">
          <thead><tr><th>Repository</th><th>Language</th><th>Last push</th><th>Open items</th><th>Stars</th><th>Archive status</th><th>Activity</th></tr></thead>
          <tbody>{shown.map(repo => <tr key={repo.name}>
            <td><a href={repo.url} target="_blank" rel="noopener noreferrer">{repo.name}</a><small>{repo.default_branch} · {repo.description || 'No description'}</small></td>
            <td>{repo.language ?? '—'}</td><td>{localTime(repo.pushed_at)}{inactive(repo)&&<small className="attention-text">{Math.floor(pushAge(repo))} days since push</small>}</td><td>{repo.open_items}</td><td>{repo.stars}</td><td>{repo.archived ? 'Archived' : 'Not archived'}</td><td><button className="secondary-button" onClick={()=>inspect(repo.name)} aria-label={'Inspect '+repo.name}>Inspect</button></td>
          </tr>)}</tbody>
        </table>
      </div>
      <div ref={detailRef}>{activeRepo && <RepositoryActivity key={activeRepo.name+'@'+activeRepo.default_branch} name={activeRepo.name} revision={revision+refresh} onClose={()=>setSelected('')}/>}</div>
      {!shown.length && <p className="empty">{repos.length ? 'No repositories match your filters.' : 'No matching public repositories found.'}</p>}
    </>}
    <p className="github-foot">Last-push age is measured at the inventory snapshot time, not proof of abandonment. Open items includes issues and pull requests. Select Inspect to load development activity on demand.</p>
  </section>;
}
