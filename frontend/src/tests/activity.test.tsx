// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import GitHubInventory from '../GitHubInventory';
import RepositoryActivity from '../RepositoryActivity';

const NOW = '2026-12-19T10:00:00Z';
const OLD = '2026-10-19T10:00:00Z';
const SHA='a'.repeat(40);
const repo = (name:string, pushed_at:string|null, archived=false) => ({name,url:'https://github.com/lknzmzd/'+name,
  description:'Test',language:'Python',default_branch:'main',pushed_at,open_items:0,stars:0,archived});
const inventory = {status:'fresh',snapshot:{fetched_at:NOW,possibly_incomplete:false,repositories:[
  repo('LKNZMZD-RECENT',NOW),repo('LKNZMZD-IDLE',OLD),repo('LKNZMZD-ARCHIVED',OLD,true),repo('LKNZMZD-UNKNOWN',null)
]},reason:null,next_attempt_at:NOW};
const section = <T,>(data:T,status='fresh') => ({status,data,fetched_at:NOW,reason:null,next_attempt_at:NOW});
const detail = (name='LKNZMZD-RECENT') => ({
  repository:name,default_branch:'main',inventory_status:'fresh',
  release:section({release:{tag:'v2.0.0',name:'Stable release',published_at:NOW,url:'https://github.com/lknzmzd/'+name+'/releases/tag/v2.0.0'},latest_endpoint_not_found:false}),
  commits:section([{sha:SHA,message:'Fix test',committed_at:NOW,url:'https://github.com/lknzmzd/'+name+'/commit/'+SHA}]),
  workflows:section([{id:12,name:'Build',status:'completed',conclusion:'failure',event:'push',created_at:NOW,head_sha:SHA,url:'https://github.com/lknzmzd/'+name+'/actions/runs/12'}])
});
const response = (value:unknown,status=200) => new Response(JSON.stringify(value),{status,headers:{'Content-Type':'application/json'}});
const fetchMock=vi.fn();

beforeEach(()=>{
  fetchMock.mockReset();
  vi.stubGlobal('fetch',fetchMock);
  Object.defineProperty(Element.prototype,'scrollIntoView',{configurable:true,value:vi.fn()});
});
afterEach(()=>{cleanup();vi.unstubAllGlobals()});

describe('GitHub inventory and activity',()=>{
  it('only loads detail on demand and scopes it to the chosen repository',async()=>{
    fetchMock.mockImplementation((url:string)=>Promise.resolve(response(url.endsWith('/activity')?detail():inventory)));
    render(<GitHubInventory revision={0}/>);
    const button=await screen.findByRole('button',{name:'Inspect LKNZMZD-RECENT'});
    expect(fetchMock.mock.calls.every(([url])=>!url.endsWith('/activity'))).toBe(true);
    fireEvent.click(button);
    await screen.findByText('v2.0.0',{selector:'strong'});
    expect(fetchMock).toHaveBeenCalledWith('/api/github/repositories/LKNZMZD-RECENT/activity',expect.anything());
    expect(screen.getByText('Failed runs in returned sample')).toBeTruthy();
    expect(screen.getByText('failure · push · aaaaaaa')).toBeTruthy();
    fireEvent.click(screen.getByRole('button',{name:'Close'}));
    expect(screen.queryByText('Development timeline')).toBeNull();
  });

  it('filters only nonarchived old pushes and preserves unknown as its own state',async()=>{
    fetchMock.mockResolvedValue(response(inventory));
    render(<GitHubInventory revision={0}/>);
    await screen.findByRole('button',{name:'Inspect LKNZMZD-IDLE'});
    fireEvent.change(screen.getByLabelText('Push activity'),{target:{value:'idle'}});
    expect(screen.getByRole('button',{name:'Inspect LKNZMZD-IDLE'})).toBeTruthy();
    expect(screen.queryByRole('button',{name:'Inspect LKNZMZD-ARCHIVED'})).toBeNull();
    expect(screen.queryByRole('button',{name:'Inspect LKNZMZD-UNKNOWN'})).toBeNull();
    fireEvent.change(screen.getByLabelText('Push activity'),{target:{value:'unknown'}});
    expect(screen.getByRole('button',{name:'Inspect LKNZMZD-UNKNOWN'})).toBeTruthy();
    expect(screen.queryByRole('button',{name:'Inspect LKNZMZD-IDLE'})).toBeNull();
  });

  it('filters timeline and links to canonical event pages',async()=>{
    fetchMock.mockResolvedValue(response(detail()));
    render(<RepositoryActivity name="LKNZMZD-RECENT" revision={0} onClose={()=>{}}/>);
    const link=await screen.findByRole('link',{name:'Fix test'});
    expect(link.getAttribute('href')).toBe('https://github.com/lknzmzd/LKNZMZD-RECENT/commit/'+SHA);
    fireEvent.change(screen.getByLabelText('Event type'),{target:{value:'Workflow'}});
    expect(screen.queryByRole('link',{name:'Fix test'})).toBeNull();
    expect(screen.getByRole('link',{name:'Build'})).toBeTruthy();
  });

  it('distinguishes stale releases from unavailable workflow counts',async()=>{
    const sample=detail();
    const data={...sample,release:{...sample.release,status:'stale',reason:'GitHub unavailable'},
      workflows:{status:'rate_limited',data:null,reason:'GitHub rate limit reached',fetched_at:null,next_attempt_at:NOW}};
    fetchMock.mockResolvedValue(response(data));
    render(<RepositoryActivity name="LKNZMZD-RECENT" revision={0} onClose={()=>{}}/>);
    await screen.findByText('Stale snapshot');
    expect(screen.getByText('Rate limited')).toBeTruthy();
    const card=screen.getByText('Failed runs in returned sample').closest('article')!;
    expect(within(card).getByText('—')).toBeTruthy();
    expect(screen.getByText('CI runs unavailable')).toBeTruthy();
    expect(screen.getByText('Stale',{exact:true})).toBeTruthy();
  });

  it('does not present a missing latest release as a version or failed workflow',async()=>{
    const sample=detail();
    fetchMock.mockResolvedValue(response({...sample,release:section({release:null,latest_endpoint_not_found:true}),workflows:section([])}));
    render(<RepositoryActivity name="LKNZMZD-RECENT" revision={0} onClose={()=>{}}/>);
    await screen.findByText(/no full release confirmed/);
    expect(screen.queryByText('v2.0.0')).toBeNull();
    expect(screen.getByText('No runs returned')).toBeTruthy();
  });

  it('does not count pending or canceled workflows as failed',async()=>{
    const sample=detail();
    const base=sample.workflows.data[0];
    fetchMock.mockResolvedValue(response({...sample,workflows:section([
      {...base,id:21,status:'in_progress',conclusion:null},
      {...base,id:22,status:'completed',conclusion:'cancelled'}
    ])}));
    render(<RepositoryActivity name="LKNZMZD-RECENT" revision={0} onClose={()=>{}}/>);
    const card=(await screen.findByText('Failed runs in returned sample')).closest('article')!;
    expect(within(card).getByText('0')).toBeTruthy();
    expect(screen.getByText('2 recent workflow runs inspected')).toBeTruthy();
    expect(screen.getByText('in_progress · push · aaaaaaa')).toBeTruthy();
    expect(screen.getByText('cancelled · push · aaaaaaa')).toBeTruthy();
  });

  it('rejects a response for the wrong repository',async()=>{
    fetchMock.mockResolvedValue(response(detail('LKNZMZD-OTHER')));
    render(<RepositoryActivity name="LKNZMZD-RECENT" revision={0} onClose={()=>{}}/>);
    await screen.findByRole('alert');
    expect(screen.queryByText('Development timeline')).toBeNull();
  });

  it('does not let late data replace a newly selected repository',async()=>{
    let resolveOld!: (value:Response)=>void;
    fetchMock.mockImplementation((url:string)=>url.includes('RECENT')?new Promise<Response>(resolve=>{resolveOld=resolve}):
      Promise.resolve(response(detail('LKNZMZD-IDLE'))));
    const {rerender}=render(<RepositoryActivity name="LKNZMZD-RECENT" revision={0} onClose={()=>{}}/>);
    await waitFor(()=>expect(fetchMock).toHaveBeenCalled());
    rerender(<RepositoryActivity name="LKNZMZD-IDLE" revision={0} onClose={()=>{}}/>);
    await screen.findByText('v2.0.0',{selector:'strong'});
    resolveOld(response(detail('LKNZMZD-RECENT')));
    await waitFor(()=>expect(screen.getByRole('link',{name:'Fix test'}).getAttribute('href')).toContain('LKNZMZD-IDLE'));
    expect(screen.queryByRole('heading',{name:'LKNZMZD-RECENT'})).toBeNull();
  });
});
