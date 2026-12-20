import { useEffect, useState } from 'react';

type Section<T> = {
  status: 'fresh' | 'stale' | 'unavailable' | 'rate_limited';
  data: T | null;
  fetched_at: string | null;
  reason: string | null;
  next_attempt_at: string;
};
type Release = { tag: string; name: string; published_at: string; url: string };
type Commit = { sha: string; message: string; committed_at: string; url: string };
type WorkflowRun = { id: number; name: string; status: string; conclusion: string | null; event: string; created_at: string; head_sha: string; url: string };
type Activity = {
  repository: string;
  default_branch: string;
  inventory_status: 'fresh' | 'stale';
  release: Section<{release: Release | null; latest_endpoint_not_found: boolean}>;
  commits: Section<Commit[]>;
  workflows: Section<WorkflowRun[]>;
};

type Event = { key: string; kind: 'Release' | 'Commit' | 'Workflow'; at: string; title: string; detail: string; url: string; stale: boolean; tone?: string };

const localTime = (value: string | null | undefined) => value ? new Date(value).toLocaleString() : '—';
const stateLabel = (state: Section<unknown>['status']) => ({fresh:'Fresh snapshot',stale:'Stale snapshot',unavailable:'Unavailable',rate_limited:'Rate limited'})[state];
const failure = (run: WorkflowRun) => run.status === 'completed' && ['failure','timed_out','startup_failure'].includes(run.conclusion ?? '');
const runTone = (run: WorkflowRun) => failure(run) ? 'negative' : run.status === 'completed' && run.conclusion === 'success' ? 'positive' : 'attention';

function Evidence({section}: {section: Section<unknown>}) {
  return <div className="evidence">
    <span className={'pill '+(section.status === 'fresh' ? 'positive' : 'attention')}>{stateLabel(section.status)}</span>
    {section.fetched_at && <small>As of {localTime(section.fetched_at)}</small>}
    {section.reason && <small>{section.reason}</small>}
    {section.status !== 'fresh' && <small>Next check eligible: {localTime(section.next_attempt_at)}</small>}
  </div>;
}

export default function RepositoryActivity({name, revision, onClose}: {name: string; revision: number; onClose: () => void}) {
  const [data,setData] = useState<Activity | null>(null);
  const [loading,setLoading] = useState(true);
  const [error,setError] = useState('');
  const [refresh,setRefresh] = useState(0);
  const [kind,setKind] = useState('All');
  useEffect(() => {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 45000);
    let disposed = false;
    setLoading(true);
    setError('');
    setData(null);
    async function load() {
      try {
        const response = await fetch('/api/github/repositories/'+encodeURIComponent(name)+'/activity',
          {cache:'no-store',signal:controller.signal});
        if (!response.ok) throw new Error(response.status === 404 ? 'Repository is no longer in the public inventory snapshot.' :
          response.status === 403 ? 'GitHub integration is disabled.' : 'Activity endpoint unavailable.');
        const result = await response.json() as Activity;
        if (!result.repository || result.repository.toLowerCase() !== name.toLowerCase()) throw new Error('Activity response did not match the selected repository.');
        if (!disposed) setData(result);
      } catch (e) {
        if (!disposed) setError(e instanceof Error && e.name !== 'AbortError' ? e.message : 'Activity request timed out.');
      } finally {
        window.clearTimeout(timeout);
        if (!disposed) setLoading(false);
      }
    }
    void load();
    return () => { disposed = true; controller.abort(); window.clearTimeout(timeout); };
  },[name,revision,refresh]);

  const events: Event[] = [];
  if (data) {
    const release = data.release.data?.release;
    if (release) events.push({key:'release',kind:'Release',at:release.published_at,title:release.tag,detail:release.name,
      url:release.url,stale:data.release.status==='stale'});
    for (const commit of data.commits.data ?? []) events.push({key:'commit-'+commit.sha,kind:'Commit',at:commit.committed_at,
      title:commit.message,detail:commit.sha.slice(0,7),url:commit.url,stale:data.commits.status==='stale'});
    for (const run of data.workflows.data ?? []) events.push({key:'run-'+run.id,kind:'Workflow',at:run.created_at,
      title:run.name,detail:(run.status==='completed' ? run.conclusion ?? 'conclusion unknown' : run.status)+' · '+run.event+' · '+run.head_sha.slice(0,7),
      url:run.url,stale:data.workflows.status==='stale',tone:runTone(run)});
  }
  const visibleEvents=events.filter(event=>kind==='All'||event.kind===kind).sort((a,b)=>Date.parse(b.at)-Date.parse(a.at));
  const failed = data?.workflows.data?.length ? data.workflows.data.filter(failure).length : undefined;
  return <div className="activity-panel">
    <div className="section-head activity-heading">
      <div><h3>{name}</h3><small>{data ? 'Default branch: '+data.default_branch : 'Repository activity'}</small></div>
      <div className="activity-actions"><button onClick={()=>setRefresh(n=>n+1)} disabled={loading}>{loading?'Checking…':'Refresh activity'}</button>
      <button className="secondary-button" onClick={onClose}>Close</button></div>
    </div>
    {loading && <p className="empty" role="status">Loading release, commits and workflow runs…</p>}
    {error && <p className="notice" role="alert">{error}</p>}
    {data && <>
      {data.inventory_status==='stale' && <p className="notice">Repository selection is based on a stale inventory snapshot.</p>}
      <div className="activity-summary">
        <article><small>Latest full published release</small>
          <strong>{data.release.data?.release?.tag ?? '—'}</strong>
          {data.release.data?.latest_endpoint_not_found && <p>GitHub returned 404 for the latest-release endpoint; no full release confirmed.</p>}
          <Evidence section={data.release}/>
        </article>
        <article><small>Recent default-branch commits</small>
          <strong>{data.commits.data?.length ?? '—'}</strong><p>Up to 5 returned commits</p>
          <Evidence section={data.commits}/>
        </article>
        <article><small>Failed runs in returned sample</small>
          <strong className={failed ? 'failure-text' : ''}>{failed ?? '—'}</strong>
          <p>{data.workflows.data===null?'CI runs unavailable':data.workflows.data.length===0?'No runs returned':data.workflows.data.length+' recent workflow runs inspected'}</p>
          <Evidence section={data.workflows}/>
        </article>
      </div>
      <div className="section-head timeline-heading">
        <h3>Development timeline</h3>
        <label>Event type <select value={kind} onChange={e=>setKind(e.target.value)}>
          {['All','Release','Commit','Workflow'].map(value=><option key={value}>{value}</option>)}
        </select></label>
      </div>
      <div className="activity-timeline">
        {visibleEvents.map(event=><article key={event.key}>
          <div className="event-meta"><span className={'pill '+(event.tone ?? '')}>{event.kind}</span><small>{localTime(event.at)}</small>
            {event.stale&&<span className="pill attention">Stale</span>}</div>
          <a href={event.url} target="_blank" rel="noopener noreferrer">{event.title}</a>
          <p>{event.detail}</p>
        </article>)}
        {!visibleEvents.length && <p className="empty">No events available for this filter.</p>}
      </div>
      <p className="github-foot">Release excludes draft/prerelease entries and ordinary tags. Workflow results are a bounded default-branch sample, not the current commit's combined CI status or deployment health. Run timeline uses creation time.</p>
    </>}
  </div>;
}
