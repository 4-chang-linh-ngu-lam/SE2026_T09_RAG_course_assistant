'use client';
import {Suspense,useCallback,useEffect,useMemo,useRef,useState} from 'react';
import dynamic from 'next/dynamic';
import Link from 'next/link';
import {useRouter, useSearchParams} from 'next/navigation';
import {getRoute,homeFor,type RouteId} from '@/config/routes';
import {adapter} from '@/lib/data';
import {canOpenRoute,SAFE_ROUTE_QUERY_KEYS,withSafeRouteQuery} from '@/lib/navigation';
import {canonicalParams,featureOwnsRead,resourceParamsKey} from '@/lib/route-load-plan';
import type {ClassSummary,Role,RouteParams,WorkspaceData} from '@/lib/domain';
import {ApiError,errorMessage,isAbortError} from '@/lib/api/errors';
import {useSession} from './session-provider';
import {Brand,StatePanel} from './ui';
import {PageShell} from './shell';
import {ClassSummaryProvider,type ClassSummaryState} from './class-summary-context';
import {AuthView} from '@/features/identity/auth-view';

// Public auth screens do not eagerly load the authenticated feature registry.
const FeatureEntry=dynamic(()=>import('@/features').then(module=>module.FeatureEntry),{
  loading:()=> <StatePanel busy title="Đang mở nội dung…"/>,
});

function hasActiveDocumentProcessing(data:WorkspaceData|null):boolean{
  if(!data||data.kind!=='ready')return false;
  const isBusy=(status:string|undefined)=>status==='PROCESSING'||status==='PENDING';
  if(data.libraryDocuments?.some(d=>isBusy(d.processingStatus)))return true;
  if(data.classDocuments?.some(d=>isBusy(d.processingStatus)))return true;
  if(data.sourceDocumentDetail){
    if(isBusy(data.sourceDocumentDetail.document.processingStatus))return true;
    if(data.sourceDocumentDetail.versions.some(v=>isBusy(v.status)))return true;
  }
  return false;
}

const LIVE_REFRESH_EXCLUDED_ROUTES=new Set<RouteId>([
  's.tutor',
  's.examAttempt',
  's.assignment',
  't.assessmentEditor',
  't.assignmentEditor',
  't.practiceEditor',
  't.examStudio',
]);

const LIVE_PERIODIC_REFRESH_ROUTES=new Set<string>([
  's.home',
  't.home',
  's.classes',
  't.classes',
  's.overview',
  't.overview',
  's.feed',
  't.feed',
  's.documents',
  't.documents',
  't.library',
  't.libraryDocument',
  's.notifications',
  't.notifications',
  's.calendar',
  't.calendar',
]);

const WORKSPACE_CACHE_TTL_MS=45_000;
const WORKSPACE_CACHE_MAX_ENTRIES=40;
let cachedActorKey='';
const workspaceCache=new Map<string,{data:WorkspaceData;ts:number}>();
const classSummaryCache=new Map<string,ClassSummary>();

function syncWorkspaceCacheActor(actorKey:string){
  if(cachedActorKey!==actorKey){
    cachedActorKey=actorKey;
    workspaceCache.clear();
    classSummaryCache.clear();
  }
}
function readWorkspaceCache(scopeKey:string):WorkspaceData|null{
  const entry=workspaceCache.get(scopeKey);
  if(!entry)return null;
  if(Date.now()-entry.ts>WORKSPACE_CACHE_TTL_MS){workspaceCache.delete(scopeKey);return null;}
  return entry.data;
}
function writeWorkspaceCache(scopeKey:string,data:WorkspaceData){
  if(data.kind!=='ready')return;
  if(workspaceCache.size>=WORKSPACE_CACHE_MAX_ENTRIES){
    const oldest=workspaceCache.keys().next().value;
    if(oldest)workspaceCache.delete(oldest);
  }
  workspaceCache.set(scopeKey,{data,ts:Date.now()});
  if(data.classSummary?.id){
    classSummaryCache.set(data.classSummary.id,data.classSummary);
  }
}

function RouteScreenInner({routeId,params}:{routeId:RouteId;params:RouteParams}){
  const session=useSession(),route=getRoute(routeId),searchParams=useSearchParams(),router=useRouter();
  const queryParams:RouteParams={};
  searchParams?.forEach((value,key)=>{if(SAFE_ROUTE_QUERY_KEYS.has(key))queryParams[key]=value;});
  const paramsKey=canonicalParams({...queryParams,...params});
  const effectiveParams=useMemo<RouteParams>(()=>JSON.parse(paramsKey),[paramsKey]);
  const resourceKey=resourceParamsKey(routeId,effectiveParams);
  const [revision,setRevision]=useState(0);
  const actorKey=JSON.stringify([session.user?.id,session.user?.roles,session.user?.school_id]);
  const snapshotKey=JSON.stringify([routeId,resourceKey,actorKey,revision]);
  const tutorClassKey=params.classId??effectiveParams.classId??'';
  // Selecting a Tutor conversation loads its history in-place without unmounting or blanking the workspace.
  const featureKey=JSON.stringify([routeId,routeId==='s.tutor'?tutorClassKey:resourceKey,actorKey]);
  const summaryKey=JSON.stringify([routeId,resourceKey,actorKey]);
  const scopeKey=routeId==='s.tutor'?featureKey:summaryKey;
  const loadKey=routeId==='s.tutor'?JSON.stringify([routeId,tutorClassKey,actorKey,revision]):snapshotKey;
  const selfLoading=featureOwnsRead(routeId);
  syncWorkspaceCacheActor(session.status==='authenticated'?actorKey:'');
  const cachedInitial=session.status==='authenticated'&&!selfLoading?readWorkspaceCache(scopeKey):null;
  const [snapshot,setSnapshot]=useState<{key:string;scopeKey:string;data:WorkspaceData}|null>(()=>(
    cachedInitial?{key:loadKey,scopeKey,data:cachedInitial}:null
  ));
  const [domain,setDomain]=useState<{key:string;value:ClassSummaryState}|null>(null);
  const publicRoute=route.allowedRoles.includes('public');
  const publish=useCallback((value:ClassSummaryState)=>{
    if(value.summary&&params.classId&&value.summary.id!==params.classId)return;
    if(value.summary?.id)classSummaryCache.set(value.summary.id,value.summary);
    setDomain(previous=>previous?.key===summaryKey&&JSON.stringify(previous.value)===JSON.stringify(value)?previous:{key:summaryKey,value});
  },[summaryKey,params.classId]);

  const lastActivityRef=useRef<number>(Date.now());
  const lastAutoSyncRef=useRef<number>(0);

  useEffect(()=>{
    if(!publicRoute&&session.status==='signed-out'&&!session.user){
      router.replace('/login?next='+encodeURIComponent(windowPath(route.path,effectiveParams)));
    }
  },[publicRoute,session.status,session.user,router,route.path,effectiveParams]);
  useEffect(()=>{
    if(selfLoading||publicRoute||session.status!=='authenticated'||!session.user||!canOpenRoute(route,session.user.roles)){
      setSnapshot(null);return;
    }
    const warm=readWorkspaceCache(scopeKey);
    if(warm){
      setSnapshot(prev=>prev?.scopeKey===scopeKey&&prev.data===warm?prev:{key:loadKey,scopeKey,data:warm});
    }
    const controller=new AbortController();
    void adapter.workspace.load(routeId,effectiveParams,controller.signal)
      .then(data=>{
        if(!controller.signal.aborted){
          writeWorkspaceCache(scopeKey,data);
          setSnapshot({key:loadKey,scopeKey,data});
        }
      })
      .catch(error=>{
        if(controller.signal.aborted||isAbortError(error))return;
        const denied=error instanceof ApiError&&(error.status===401||error.status===403||error.status===404);
        if(denied){
          workspaceCache.delete(scopeKey);
          if(params.classId)classSummaryCache.delete(params.classId);
        }
        setSnapshot(prev=>{
          if(!denied&&prev&&prev.scopeKey===scopeKey&&prev.data.kind==='ready')return prev;
          if(!denied&&warm&&warm.kind==='ready')return {key:loadKey,scopeKey,data:warm};
          return {key:loadKey,scopeKey,data:{kind:'unavailable',message:errorMessage(error)}};
        });
      });
    return()=>controller.abort();
    // Position-only query updates keep the current resource; explicit reload reads current params.
  },[loadKey,scopeKey,selfLoading,publicRoute,session.status]);

  const activeData=snapshot&&(snapshot.key===loadKey||snapshot.scopeKey===scopeKey)?snapshot.data:null;
  const docProcessingActive=hasActiveDocumentProcessing(activeData);

  // Live silent sync across workspace screens (on tab focus, while docs are processing, and during active viewing),
  // stopping completely when tab is hidden or user is idle > 3 min to preserve 0 VND Auto-freeze.
  useEffect(()=>{
    if(selfLoading||publicRoute||session.status!=='authenticated'||!session.user)return;
    if(LIVE_REFRESH_EXCLUDED_ROUTES.has(routeId))return;

    const IDLE_FREEZE_MS=3*60*1000;
    const MIN_SYNC_GAP_MS=15_000;
    const triggerRefresh=()=>{
      if(typeof document!=='undefined'&&document.visibilityState!=='visible')return;
      const now=Date.now();
      if(now-lastAutoSyncRef.current<MIN_SYNC_GAP_MS)return;
      lastAutoSyncRef.current=now;
      setRevision(value=>value+1);
    };
    const markActive=()=>{lastActivityRef.current=Date.now();};
    const handleFocusOrVisible=()=>{
      markActive();
      if(typeof document==='undefined'||document.visibilityState==='visible')triggerRefresh();
    };

    window.addEventListener('pointerdown',markActive,{passive:true});
    window.addEventListener('keydown',markActive,{passive:true});
    window.addEventListener('focus',handleFocusOrVisible);
    document.addEventListener('visibilitychange',handleFocusOrVisible);

    const pollMs=docProcessingActive?15_000:LIVE_PERIODIC_REFRESH_ROUTES.has(routeId)?60_000:0;
    const timer=pollMs>0?window.setInterval(()=>{
      if(document.visibilityState!=='visible')return;
      if(!docProcessingActive&&Date.now()-lastActivityRef.current>IDLE_FREEZE_MS)return;
      triggerRefresh();
    },pollMs):null;

    return()=>{
      if(timer!==null)window.clearInterval(timer);
      window.removeEventListener('pointerdown',markActive);
      window.removeEventListener('keydown',markActive);
      window.removeEventListener('focus',handleFocusOrVisible);
      document.removeEventListener('visibilitychange',handleFocusOrVisible);
    };
  },[routeId,selfLoading,publicRoute,session.status,session.user,docProcessingActive]);

  if(publicRoute)return <AuthView key={routeId} route={route}/>;
  if(session.status==='loading')return <main id="main-content" tabIndex={-1} className="standalone"><Brand/><StatePanel busy title="Đang kiểm tra phiên…"/></main>;
  if(session.status==='unavailable')return <main id="main-content" tabIndex={-1} className="standalone"><Brand/><StatePanel title="Chưa thể kiểm tra phiên" message={session.error??undefined}><button className="button" onClick={()=>void session.reload()}>Thử lại</button><Link href="/login">Đăng nhập</Link></StatePanel></main>;
  if(!session.user)return <main id="main-content" tabIndex={-1} className="standalone"><Brand/><StatePanel title="Đăng nhập để tiếp tục"><Link className="button primary" href={'/login?next='+encodeURIComponent(windowPath(route.path,effectiveParams))}>Đăng nhập</Link></StatePanel></main>;
  if(!canOpenRoute(route,session.user.roles))return <main id="main-content" tabIndex={-1} className="standalone"><Brand/><StatePanel title="Bạn không có quyền mở nội dung này"><Link href={homeFor(session.user.roles)}>Về trang chủ</Link></StatePanel></main>;
  const pathRole:Role|null=route.path.startsWith('/teacher')?'LECTURER':route.path.startsWith('/admin')?'ADMIN':route.path.startsWith('/student')?'STUDENT':null;
  const role=pathRole&&session.user.roles.includes(pathRole)?pathRole:session.user.roles.includes('ADMIN')?'ADMIN':session.user.roles.includes('LECTURER')?'LECTURER':'STUDENT';
  const data=snapshot&&(snapshot.key===loadKey||snapshot.scopeKey===scopeKey)?snapshot.data:cachedInitial;
  const summaryState=domain?.key===summaryKey?domain.value:undefined;
  const cachedClassSummary=params.classId?classSummaryCache.get(params.classId):undefined;
  const summary=(selfLoading?summaryState?.summary:data?.kind==='ready'?data.classSummary:undefined)??cachedClassSummary;
  const classLoading=Boolean(params.classId)&&!summary&&(selfLoading?summaryState?.pending??true:data===null);
  const ownsHeading=['t.libraryDocument','s.progress','t.analytics','t.studentAnalytics','a.dataRequests','a.audit','a.reports','a.exports','s.reader','s.tutor','s.assessments','s.assessment','s.examAttempt','s.receipt','s.examResult','t.assessmentEditor','t.assessmentApproval','t.examGrading','s.assignments','s.assignment','s.historyResult','t.assignmentEditor','t.gradingQueue','t.assignmentGrading','t.correction','t.correctionApproval','t.activities','t.practiceEditor','t.examStudio'].includes(routeId);
  return <ClassSummaryProvider publish={publish}>
    <PageShell route={route} params={effectiveParams} role={role} user={session.user} summary={summary} classLoading={classLoading} resourceTitle={data?.kind==='ready'?data.readerModel?.document.title:undefined}>
      {!ownsHeading&&<div className="page-heading"><div><h1>{route.title}</h1>{routeId.endsWith('home')&&<p className="muted">{role==='LECTURER'?`Chào ${session.user.display_name??session.user.username??'thầy/cô'}, chúc thầy/cô một ngày giảng dạy hiệu quả.`:`Chào ${session.user.display_name??session.user.username??'bạn'}, chúc bạn một ngày học tập hiệu quả.`}</p>}</div></div>}
      <FeatureEntry key={featureKey} route={route} params={effectiveParams} data={data} role={role} user={session.user} reload={()=>setRevision(value=>value+1)}/>
    </PageShell>
  </ClassSummaryProvider>;
}
export function RouteScreen({routeId,params}:{routeId:RouteId;params:RouteParams}){
  return <Suspense fallback={<main id="main-content" tabIndex={-1} className="standalone"><Brand/><StatePanel busy title="Đang tải trang…"/></main>}><RouteScreenInner routeId={routeId} params={params}/></Suspense>;
}
function windowPath(path:string,params:RouteParams){return withSafeRouteQuery(path.replace(/:(\w+)/g,(_,key:string)=>encodeURIComponent(params[key]??'')),params);}
