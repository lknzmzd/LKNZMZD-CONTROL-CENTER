import { useEffect, useState } from 'react';

type Point = { sampled_at: string; received_at: string; cpu_percent: number; memory_percent: number; disk_percent: number;
  sent_bytes_per_second: number | null; received_bytes_per_second: number | null };
type Latest = Point & { uptime_seconds: number; memory_total_bytes: number; memory_available_bytes: number;
  disk_total_bytes: number; disk_used_bytes: number; services: Record<string,string> };
type Host = { host_id: string; status: 'never_reported' | 'reporting' | 'stale'; last_received_at: string | null;
  latest: Latest | null; history: Point[] };
type Telemetry = { status: 'disabled' | 'misconfigured' | 'enabled'; as_of: string; hosts: Host[];
  max_points: number; retention_seconds: number; fresh_seconds: number };

const time = (value: string | null | undefined) => value ? new Date(value).toLocaleString() : '—';
const pct = (value: number | null | undefined) => value == null ? '—' : value.toFixed(1)+'%';
const bytes = (value: number | null | undefined) => {
  if (value == null) return '—';
  if (value < 1024) return value.toFixed(0)+' B';
  const power=Math.min(4,Math.floor(Math.log(value)/Math.log(1024)));
  return (value/1024**power).toFixed(1)+' '+['B','KiB','MiB','GiB','TiB'][power];
};
const rate = (v:number|null|undefined) => v == null ? '—' : bytes(v)+'/s';
const duration = (v: number | undefined) => {
  if (v == null) return '—';
  return Math.floor(v/86400)+'d '+Math.floor(v%86400/3600)+'h '+Math.floor(v%3600/60)+'m';
};
const stateLabels = {never_reported:'No reports',reporting:'Reporting',stale:'Stale'};
const stateTone = (state:Host['status']) => state==='reporting'?'positive':state==='stale'?'attention':'';

function Metric({label,value,detail,percent}: {label:string;value:string;detail:string;percent?:number|null}) {
  return <article className="resource-card"><small>{label}</small><strong>{value}</strong><p>{detail}</p>
    {percent != null && <div className="resource-meter" aria-label={label+' '+pct(percent)}>
      <div className={percent>=90?'critical':percent>=75?'warning':''} style={{width:Math.max(0,Math.min(100,percent))+'%'}}/>
    </div>}
  </article>;
}

function Trend({label,points,field}: {label:string;points:Point[];field:'cpu_percent'|'memory_percent'|'disk_percent'}) {
  const values=points.slice(-60);
  return <article className="trend-card">
    <div className="section-head"><h4>{label}</h4><small>0–100%</small></div>
    <div className="trend-bars" role="img" aria-label={label+' history, newest '+pct(values.at(-1)?.[field])}>
      {values.map((p,i)=><div key={p.received_at+i} title={time(p.sampled_at)+': '+pct(p[field])}
        style={{height: Math.max(0,Math.min(100,p[field]))+'%'}}/>)}
    </div>
    <div className="trend-times"><small>{time(values[0]?.sampled_at)}</small><small>{time(values.at(-1)?.sampled_at)}</small></div>
  </article>;
}

export default function Infrastructure({revision}:{revision:number}) {
  const [view,setView]=useState<Telemetry|null>(null);
  const [loading,setLoading]=useState(true);
  const [error,setError]=useState(false);
  const [refresh,setRefresh]=useState(0);
  const [automatic,setAutomatic]=useState(true);
  const [selected,setSelected]=useState('');
  useEffect(()=>{
    let disposed=false;
    let timer:number|undefined;
    let controller:AbortController|undefined;
    let timeout:number|undefined;
    async function load() {
      controller=new AbortController();
      setLoading(true);
      setError(false);
      timeout=window.setTimeout(()=>controller?.abort(),8000);
      let keepPolling=true;
      try {
        const response=await fetch('/api/telemetry',{signal:controller.signal,cache:'no-store'});
        if(!response.ok) throw new Error('HTTP '+response.status);
        const data=await response.json() as Telemetry;
        if(!disposed) setView(data);
        keepPolling=data.status==='enabled';
      } catch {
        if(!disposed) {setView(null);setError(true);}
      } finally {
        window.clearTimeout(timeout);
        if(!disposed) {
          setLoading(false);
          if(automatic&&keepPolling) timer=window.setTimeout(load,15000);
        }
      }
    }
    void load();
    return ()=>{disposed=true;controller?.abort();window.clearTimeout(timer);window.clearTimeout(timeout);};
  },[revision,refresh,automatic]);
  const hosts=view?.hosts??[];
  const host=hosts.find(h=>h.host_id===selected)??hosts[0];
  const latest=host?.latest;
  const samples=host?.history??[];
  return <section id="infrastructure" className="panel registry infrastructure">
    <div className="section-head infrastructure-heading">
      <div><h2>Server infrastructure</h2><p>Read-only collector telemetry</p></div>
      <button onClick={()=>setRefresh(n=>n+1)} disabled={loading}>{loading?'Refreshing…':'Refresh telemetry'}</button>
    </div>
    <div className="github-status" role="status">
      <span className={'pill '+(view?.status==='enabled'?'positive':'')}>{loading?'Checking':error?'Unavailable':view?.status==='enabled'?'Configured':view?.status==='misconfigured'?'Misconfigured':'Disabled'}</span>
      {view&&<span>Snapshot: {time(view.as_of)}</span>}
      <label className="poll-toggle"><input type="checkbox" checked={automatic} onChange={e=>setAutomatic(e.target.checked)}/> Refresh every 15s when enabled</label>
    </div>
    {error&&<p className="notice" role="alert">Telemetry unavailable. Check your local backend connection; no current resource readings are available.</p>}
    {view?.status==='disabled'&&<p className="notice">Telemetry is disabled. Configure allowlisted hosts and run the collector using the setup instructions in the repository README. No server data has been connected.</p>}
    {view?.status==='misconfigured'&&<p className="notice" role="alert">Telemetry configuration is invalid. Check host IDs and per-host tokens in the private backend environment.</p>}
    {view?.status==='enabled'&&<>
      <div className="github-stats">
        <div><small>Configured hosts</small><strong>{hosts.length}</strong></div>
        <div><small>Reporting</small><strong>{hosts.filter(h=>h.status==='reporting').length}</strong></div>
        <div><small>Stale reports</small><strong>{hosts.filter(h=>h.status==='stale').length}</strong></div>
        <div><small>Awaiting first report</small><strong>{hosts.filter(h=>h.status==='never_reported').length}</strong></div>
      </div>
      {host&&<>
        <div className="host-picker" aria-label="Select server">
          {hosts.map(h=><button key={h.host_id} className={'host-option '+(host.host_id===h.host_id?'selected':'')}
            aria-pressed={host.host_id===h.host_id} onClick={()=>setSelected(h.host_id)}>
            <strong>{h.host_id}</strong><span className={'pill '+stateTone(h.status)}>{stateLabels[h.status]}</span>
          </button>)}
        </div>
        <div className="section-head host-heading"><div><h3>{host.host_id}</h3><small>Last received: {time(host.last_received_at)}</small></div>
          <span className={'pill '+stateTone(host.status)}>{stateLabels[host.status]}</span></div>
        {host.status==='stale'&&<p className="notice">No fresh report within {view.fresh_seconds} seconds. This does not confirm the server is offline. Any visible readings are historical.</p>}
        {!latest&&<p className="empty">{host.status==='never_reported'?'Waiting for the first authenticated report.':'No retained resource measurements.'}</p>}
        {latest&&<>
          <p className="telemetry-evidence">{host.status==='stale'?'Historical measurement':'Latest measurement'}: {time(latest.sampled_at)}</p>
          <div className="resource-grid">
            <Metric label="CPU" value={pct(latest.cpu_percent)} detail="One-second utilization sample" percent={latest.cpu_percent}/>
            <Metric label="RAM" value={pct(latest.memory_percent)} detail={bytes(latest.memory_total_bytes-latest.memory_available_bytes)+' / '+bytes(latest.memory_total_bytes)} percent={latest.memory_percent}/>
            <Metric label="Configured disk" value={pct(latest.disk_percent)} detail={bytes(latest.disk_used_bytes)+' / '+bytes(latest.disk_total_bytes)} percent={latest.disk_percent}/>
            <Metric label="Uptime at sample" value={duration(latest.uptime_seconds)} detail="Since reported system boot"/>
            <Metric label="Network received" value={rate(latest.received_bytes_per_second)} detail={latest.received_bytes_per_second==null?'Waiting for comparable counters':'Aggregate interface delta'}/>
            <Metric label="Network sent" value={rate(latest.sent_bytes_per_second)} detail={latest.sent_bytes_per_second==null?'Waiting for comparable counters':'Aggregate interface delta'}/>
          </div>
          <h3 className="telemetry-subhead">Resource history</h3>
          <p className="github-foot">{samples.length} retained samples · displaying last {Math.min(60,samples.length)} in report order</p>
          <div className="trend-grid">
            <Trend label="CPU history" points={samples} field="cpu_percent"/>
            <Trend label="RAM history" points={samples} field="memory_percent"/>
            <Trend label="Disk history" points={samples} field="disk_percent"/>
          </div>
          <h3 className="telemetry-subhead">Local service states</h3>
          <div className="service-list">
            {Object.entries(latest.services).sort(([a],[b])=>a.localeCompare(b)).map(([name,status])=><div key={name}>
              <span>{name}</span><span className={'pill '+(status==='active'?'positive':status==='failed'?'negative':'attention')}>{status}</span>
            </div>)}
            {!Object.keys(latest.services).length&&<p className="empty">No services configured in this collector.</p>}
          </div>
        </>}
      </>}
      <p className="github-foot">History is in memory only, limited to {view.max_points} points per host and {view.retention_seconds/3600} hours. Network rates use aggregate OS counters and may include virtual or loopback traffic. Service state is not an end-to-end availability check.</p>
    </>}
  </section>;
}
