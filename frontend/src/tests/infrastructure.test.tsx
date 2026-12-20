// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import Infrastructure from '../Infrastructure';

const NOW='2026-12-20T12:00:00Z';
const point={sampled_at:NOW,received_at:NOW,cpu_percent:41.5,memory_percent:60,disk_percent:50,
  sent_bytes_per_second:null,received_bytes_per_second:2048};
const latest={...point,memory_total_bytes:1000,memory_available_bytes:400,disk_total_bytes:2000,
  disk_used_bytes:1000,uptime_seconds:86401,services:{'app.service':'active','db.service':'failed'}};
const host={host_id:'test-host',status:'reporting',last_received_at:NOW,latest,history:[point]};
const never={host_id:'empty-host',status:'never_reported',last_received_at:null,latest:null,history:[]};
const view={status:'enabled',as_of:NOW,hosts:[host,never],max_points:360,retention_seconds:86400,fresh_seconds:90};
const fetchMock=vi.fn();
const response=(data:unknown,status=200)=>new Response(JSON.stringify(data),{status,headers:{'Content-Type':'application/json'}});
beforeEach(()=>{fetchMock.mockReset();vi.stubGlobal('fetch',fetchMock)});
afterEach(()=>{cleanup();vi.unstubAllGlobals()});

describe('Infrastructure dashboard',()=>{
  it('displays configured host metrics, rates, services and retained history',async()=>{
    fetchMock.mockImplementation(()=>Promise.resolve(response(view)));
    render(<Infrastructure revision={0}/>);
    await screen.findByText('41.5%');
    expect(screen.getByText('60.0%')).toBeTruthy();
    expect(screen.getByText('2.0 KiB/s')).toBeTruthy();
    const sent=screen.getByText('Network sent').closest('article')!;
    expect(within(sent).getByText('—')).toBeTruthy();
    expect(screen.getByText('db.service')).toBeTruthy();
    expect(screen.getByText('failed')).toBeTruthy();
    expect(screen.getByRole('img',{name:/CPU history/})).toBeTruthy();
    expect(fetchMock.mock.calls[0][0]).toBe('/api/telemetry');
  });

  it('switches hosts and does not fabricate readings for unreported hosts',async()=>{
    fetchMock.mockImplementation(()=>Promise.resolve(response(view)));
    render(<Infrastructure revision={0}/>);
    await screen.findByText('41.5%');
    fireEvent.click(screen.getByRole('button',{name:/empty-host/}));
    expect(screen.getByText('Waiting for the first authenticated report.')).toBeTruthy();
    expect(screen.queryByText('41.5%')).toBeNull();
    expect(screen.queryByText('db.service')).toBeNull();
  });

  it('labels stale data as historical rather than offline',async()=>{
    fetchMock.mockImplementation(()=>Promise.resolve(response({...view,hosts:[{...host,status:'stale'}]})));
    render(<Infrastructure revision={0}/>);
    await screen.findByText(/This does not confirm the server is offline/);
    expect(screen.getByText(/Historical measurement/)).toBeTruthy();
  });

  it('reports disabled configuration without dummy resources',async()=>{
    fetchMock.mockImplementation(()=>Promise.resolve(response({...view,status:'disabled',hosts:[]})));
    render(<Infrastructure revision={0}/>);
    await screen.findByText(/Telemetry is disabled/);
    expect(screen.queryByText('CPU')).toBeNull();
  });

  it('shows misconfiguration without exposing secrets',async()=>{
    fetchMock.mockImplementation(()=>Promise.resolve(response({...view,status:'misconfigured',hosts:[]})));
    render(<Infrastructure revision={0}/>);
    await screen.findByRole('alert');
    expect(screen.getByText(/configuration is invalid/)).toBeTruthy();
    expect(screen.queryByText('CPU')).toBeNull();
  });

  it('clears previous measurements when refresh fails',async()=>{
    fetchMock.mockImplementationOnce(()=>Promise.resolve(response(view))).mockImplementation(()=>Promise.resolve(response({},503)));
    render(<Infrastructure revision={0}/>);
    await screen.findByText('41.5%');
    fireEvent.click(screen.getByRole('button',{name:'Refresh telemetry'}));
    await screen.findByRole('alert');
    expect(screen.queryByText('41.5%')).toBeNull();
    expect(screen.getByText(/no current resource readings/)).toBeTruthy();
  });

  it('can disable automatic refresh',async()=>{
    fetchMock.mockImplementation(()=>Promise.resolve(response(view)));
    render(<Infrastructure revision={0}/>);
    await screen.findByText('41.5%');
    const toggle=screen.getByRole('checkbox',{name:/Refresh every/}) as HTMLInputElement;
    expect(toggle.checked).toBe(true);
    fireEvent.click(toggle);
    expect(toggle.checked).toBe(false);
  });
});
