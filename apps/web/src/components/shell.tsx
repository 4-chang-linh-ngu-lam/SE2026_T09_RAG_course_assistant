'use client';
import {useState,type ReactNode} from 'react';
import {NavigationLink as Link} from './navigation-link';
import {ClassHeaderPlaceholder} from './class-header-placeholder';
import {useCurrentClassTabVisibility} from './class-tab-visibility';
import {sidebars,classTabs} from '@/config/navigation';
import {getRoute,routeHref,type RouteDefinition} from '@/config/routes';
import type {ClassSummary,Role,RouteParams,User} from '@/lib/domain';
import {Brand,Dialog,Icon} from './ui';
import {dataMode} from '@/lib/data';
import {isRouteAvailable} from '@/lib/route-availability';
import {actorInitials} from '@/lib/format';
import {useSession} from './session-provider';
import {useNotificationBadge} from './notification-provider';
import {NotificationBell} from './notification-bell';
import {useGuardedRouter as useRouter} from './unsaved-changes';

function navigationIcon(id:string):string{
 const icons:Record<string,string>={'s.home':'home','t.home':'home','s.classes':'folder','t.classes':'folder','a.classes':'book','a.homerooms':'users','s.notes':'bookmark','account.profile':'user','account.calendar':'calendar','account.notifications':'bell','t.library':'folder','t.gradingQueue':'check','a.accounts':'users','a.importNew':'upload','a.catalog':'layers','a.dataRequests':'shield','a.audit':'activity','a.reports':'chart','s.overview':'home','t.overview':'home','s.feed':'chat','t.feed':'chat','s.documents':'file','t.documents':'file','s.tutor':'sparkles','t.tutor':'sparkles','s.practice':'edit','s.assessments':'clipboard','s.assignments':'file','s.calendar':'calendar','t.calendar':'calendar','s.progress':'chart','t.analytics':'chart','t.activities':'clipboard'};
 return icons[id]??'file';
}
function ancestors(route:RouteDefinition){const chain:RouteDefinition[]=[];const seen=new Set<string>();let current:RouteDefinition|null=route;while(current&&!seen.has(current.id)){seen.add(current.id);chain.push(current);current=current.fallbackParentRouteId?getRoute(current.fallbackParentRouteId):null;}return chain;}
const SIDEBAR_GROUPS: Record<Role, readonly { label: string; ids: readonly string[] }[]> = {
  STUDENT: [
    { label: 'Học tập', ids: ['s.home', 's.classes', 's.notes'] },
    { label: 'Lịch & Thông báo', ids: ['account.calendar', 'account.notifications'] },
    { label: 'Tài khoản', ids: ['account.profile'] },
  ],
  LECTURER: [
    { label: 'Giảng dạy', ids: ['t.home', 't.classes', 't.library'] },
    { label: 'Lịch & Thông báo', ids: ['account.calendar', 'account.notifications'] },
    { label: 'Tài khoản', ids: ['account.profile'] },
  ],
  ADMIN: [
    { label: 'Người dùng', ids: ['a.accounts', 'a.importNew'] },
    { label: 'Tổ chức học vụ', ids: ['a.catalog', 'a.homerooms', 'a.classes'] },
    { label: 'Kiểm toán & Báo cáo', ids: ['a.dataRequests', 'a.audit', 'a.reports'] },
    { label: 'Tài khoản', ids: ['account.profile'] },
  ],
};
function Nav({role,route,onNavigate,hideProfile=false}:{role:Role;route:RouteDefinition;onNavigate?():void;hideProfile?:boolean}) {
 const {unreadCount}=useNotificationBadge();
 const active=ancestors(route).find(item=>sidebars[role].some(([,id])=>id===item.id))?.id;
 const items=sidebars[role].filter(([,id])=>isRouteAvailable(id,dataMode)&&(!hideProfile||id!=='account.profile'));
 const byId=new Map<string,readonly [string,string]>(items.map(entry=>[entry[1],entry]));
 const grouped=SIDEBAR_GROUPS[role].map(group=>({label:group.label,entries:group.ids.map(id=>byId.get(id)).filter((v):v is readonly [string,string]=>Boolean(v))})).filter(group=>group.entries.length>0);
 const assigned=new Set(grouped.flatMap(g=>g.entries.map(([,id])=>id)));
 const extra=items.filter(([,id])=>!assigned.has(id));
 if(extra.length>0)grouped.push({label:'Khác',entries:extra});
 return <nav aria-label="Điều hướng chính">{grouped.map(group=><div key={group.label} className="nav-group"><div className="nav-group-label">{group.label}</div>{group.entries.map(([label,id])=><Link key={id} href={routeHref(id)??'/'} onClick={onNavigate} className={active===id?'nav-link active':'nav-link'} aria-current={active===id?'page':undefined}><Icon name={navigationIcon(id)}/><span>{label}</span>{id==='account.notifications'&&unreadCount>0&&<span className="nav-badge" aria-label={`${unreadCount} chưa đọc`}>{unreadCount>99?'99+':unreadCount}</span>}</Link>)}</div>)}</nav>;
}
function Actor({user,role,summary}:{user:User;role:Role;summary?:ClassSummary}){const name=user.display_name??user.username??user.email??'Tài khoản';const detail=role==='ADMIN'?'Quản trị viên':role==='LECTURER'?summary?.teachingRole==='ASSISTING'?'Giáo viên phối hợp':summary?.teachingRole==='PRIMARY'?'Giáo viên chính':'Giáo viên':'Học sinh';const initials=actorInitials(name);return <span className="actor"><span className="avatar" aria-hidden="true">{initials}</span><span className="actor-copy"><strong>{name}</strong><small>{detail}</small></span></span>;}
export function ClassHeader({role,route,params,summary}:{role:Role;route:RouteDefinition;params:RouteParams;summary?:ClassSummary}){const tabsRef=useCurrentClassTabVisibility(route.contextClassTabRouteId,JSON.stringify([role,summary?.id,summary?.status,summary?.membershipStatus,summary?.teachingRole]));if(!summary)return null;const tabs=role==='LECTURER'?classTabs.LECTURER:classTabs.STUDENT;const status=summary.status==='ARCHIVED'?'Đã lưu trữ':role==='LECTURER'?summary.teachingRole==='ASSISTING'?'Giáo viên phối hợp':'Đang giảng dạy':summary.membershipStatus==='ENDED'?'Đã kết thúc ghi danh':'Đang học';const allowed=summary.status==='ACTIVE'&&(role==='LECTURER'?!!summary.teachingRole:summary.membershipStatus==='ACTIVE');return <header className="class-header"><div className="class-summary"><span className="tag">{summary.code}</span><span className={`status ${summary.status==='ARCHIVED'||summary.membershipStatus==='ENDED'?'inactive':''}`}>{status}</span><strong>{summary.name}</strong><span className="muted">{summary.metadata}</span></div>{allowed&&<nav ref={tabsRef} className="class-tabs" aria-label="Chuyên mục lớp">{tabs.filter(([,id])=>isRouteAvailable(id,dataMode)).map(([label,id])=>{const href=routeHref(id,params);const isActive=route.contextClassTabRouteId===id;const isAiTab=id==='s.tutor'||id==='t.tutor';const tabClass=[isActive?'active':'',isAiTab?'class-tab-ai':''].filter(Boolean).join(' ')||undefined;return href?<Link key={id} href={href} aria-current={isActive?'page':undefined} className={tabClass}><Icon name={navigationIcon(id)}/>{label}</Link>:null;})}</nav>}</header>;}
function Breadcrumb({route,params,summary,resourceTitle}:{route:RouteDefinition;params:RouteParams;summary?:ClassSummary;resourceTitle?:string}){const limited=route.layout==='HistoryLayout'||summary?.status==='ARCHIVED'||summary?.membershipStatus==='ENDED'&&!summary.teachingRole;const chain=ancestors(route).slice(1).reverse().filter(item=>!item.id.endsWith('.home')&&(!limited||item.id==='s.classes'||item.id==='t.classes'||item.id==='a.classes'));return <nav aria-label="Đường dẫn" className="breadcrumb">{chain.map(item=>{const href=routeHref(item.id,params);const label=(item.id==='s.overview'||item.id==='t.overview')&&summary?summary.name:item.title;return href?<span className="breadcrumb-part" key={item.id}><Link href={href}>{label}</Link><Icon name="chevronRight"/></span>:null;})}{limited&&summary&&<span className="breadcrumb-part"><span>{summary.name}</span><Icon name="chevronRight"/></span>}<span aria-current="page">{resourceTitle??route.title}</span></nav>;}
export function PageShell({route,params,role,user,summary,resourceTitle,children,classLoading=false}:{route:RouteDefinition;params:RouteParams;role:Role;user:User;summary?:ClassSummary;resourceTitle?:string;children:ReactNode;classLoading?:boolean}){const [menu,setMenu]=useState(false);const [loggingOut,setLoggingOut]=useState(false);const session=useSession();const router=useRouter();async function handleSingleLogout(){if(loggingOut)return;setLoggingOut(true);try{await session.logout(false);router.pushConfirmed('/login');}finally{setLoggingOut(false);}}const focused=route.layout==='FocusedTaskLayout';const reader=route.layout==='ReaderLayout';const back=route.fallbackParentRouteId?routeHref(route.fallbackParentRouteId,params):null;if(focused)return <div className="focused-shell"><header className="task-header"><Brand/><span className="task-title">{resourceTitle??route.title}</span><Link href="/account" className="actor-link" aria-label="Hồ sơ và bảo mật"><Actor user={user} role={role} summary={summary}/></Link></header><main id="main-content" className="focused-main" tabIndex={-1}>{back&&<Link href={back} className="back-link"><Icon name="arrow"/>{route.fallbackParentRouteId?getRoute(route.fallbackParentRouteId)?.title:'Quay lại'}</Link>}{children}</main></div>;return <div className={`app-shell${reader?' reader-shell':''}`}><aside className="sidebar" aria-label="Thanh điều hướng"><div className="sidebar-brand"><Brand/></div><div className="sidebar-nav"><Nav role={role} route={route} hideProfile/></div><div className="sidebar-footer"><Link href="/account" className="actor-link" aria-label="Hồ sơ và bảo mật" aria-current={ancestors(route).some(item=>item.id==='account.profile')?'page':undefined}><Actor user={user} role={role} summary={summary}/></Link></div></aside><header className="topbar"><button type="button" className="icon-button mobile-menu" aria-label="Mở điều hướng" aria-haspopup="dialog" aria-expanded={menu} onClick={()=>setMenu(true)}><Icon name="menu"/></button><Breadcrumb route={route} params={params} summary={summary} resourceTitle={resourceTitle}/><div className="topbar-actions"><NotificationBell user={user}/><Link href="/account" className="actor-link" aria-label="Hồ sơ và bảo mật"><Actor user={user} role={role} summary={summary}/></Link><button type="button" className="button small secondary" disabled={loggingOut} onClick={()=>void handleSingleLogout()} aria-label="Đăng xuất">{loggingOut?'Đang thoát…':'Đăng xuất'}</button></div></header><main className="main-region" id="main-content" tabIndex={-1} aria-label="Nội dung chính">{route.renderClassTabs&&(classLoading?<ClassHeaderPlaceholder role={role}/>:<ClassHeader role={role} route={route} params={params} summary={summary}/>)} {route.layout==='HistoryLayout'&&<p className="notice">Lịch sử cá nhân · Quyền truy cập nguồn được kiểm tra riêng.</p>}{children}</main><Dialog open={menu} title="Điều hướng" onClose={()=>setMenu(false)}><div className="mobile-nav-drawer"><Nav role={role} route={route} onNavigate={()=>setMenu(false)}/></div></Dialog></div>;}
