'use client';
import {useEffect,useRef,useState,type CSSProperties,type FormEvent} from 'react';
import Link from 'next/link';
import {useGuardedRouter as useRouter} from '@/components/unsaved-changes';
import type {RouteDefinition} from '@/config/routes';
import {routeHref} from '@/config/routes';
import {isRouteAvailable} from '@/lib/route-availability';
import type {PersonalNoteItem,RouteParams,WorkspaceData} from '@/lib/domain';
import {adapter} from '@/lib/data';
import {draftStore,setTutorDraft} from '@/lib/draft-store';
import {useSession} from '@/components/session-provider';
import {Dialog,ErrorNotice,Icon,StatePanel,useUnsavedChanges} from '@/components/ui';
import {MathFormula,ReaderDiagram,RichReaderText} from '../reader-content';
import {extractDocxParagraphs} from '@/lib/docx-preview';
import '../reader.css';
import {createReaderOperationScope,settleReaderOperation} from '../reader-operation-scope';

type Props={route:RouteDefinition;data:WorkspaceData|null;params:RouteParams;reload():void};
export function StudentReaderView({data,params,reload}:Props){
 const router=useRouter();const {user}=useSession();const model=data?.kind==='ready'?data.readerModel:undefined;const doc=model?.document;const docId=doc?.id??params.documentId??'';const lastResolvedVersion=useRef(Number(params.version??1));const viewingVer=model?.viewingVersion??model?.servingVersion??lastResolvedVersion.current;if(model)lastResolvedVersion.current=viewingVer;const requestedPageRead=useRef<string|null>(null);const pageSync=useRef<{context:string;query:string|undefined}|null>(null);
 const [currentPage,setCurrentPage]=useState(1);const [newNoteText,setNewNoteText]=useState('');const [editingNote,setEditingNote]=useState<PersonalNoteItem|null>(null);const [editingText,setEditingText]=useState('');const [deleteNote,setDeleteNote]=useState<PersonalNoteItem|null>(null);const [outlineOpen,setOutlineOpen]=useState(false);const [notesOpen,setNotesOpen]=useState(false);const [actionError,setActionError]=useState<string|null>(null);const pendingKeys=useRef(new Set<string>());const [pendingSnapshot,setPendingSnapshot]=useState<ReadonlySet<string>>(()=>new Set());const [zoom,setZoom]=useState(100);const [fullscreen,setFullscreen]=useState(false);const [viewMode,setViewMode]=useState<'extracted'|'pdf'>('extracted');const [pdfState,setPdfState]=useState<{key:string;url?:string;loading?:boolean;error?:string}>({key:''});const [docxState,setDocxState]=useState<{key:string;paragraphs?:string[];loading?:boolean;error?:string}>({key:''});const pdfUrlRef=useRef<string|null>(null);const root=useRef<HTMLDivElement>(null);const operationScope=useRef(createReaderOperationScope()).current;const noteInput=useRef<HTMLTextAreaElement>(null);const notesTrigger=useRef<HTMLButtonElement>(null);const outlineTrigger=useRef<HTMLButtonElement>(null);
 const activeQuote=params.quote||(typeof window!=='undefined'?new URLSearchParams(window.location.search).get('quote')??undefined:undefined);
 useEffect(()=>{if(model?.isSourceAccessible&&doc?.format==='PDF'&&!model.pageContents?.length)setViewMode('pdf');},[doc?.format,model?.isSourceAccessible,model?.pageContents?.length,viewingVer]);
 const draftKey=`${user?.id??'anon'}:reader-note:${params.classId}:${docId}:${viewingVer}:${currentPage}`;
 useUnsavedChanges(Boolean(newNoteText.trim()) || Boolean(editingNote && editingText !== editingNote.noteText), {queryKeys:['page','version','quote']});
 const operationIdentity={actorId:user?.id??'anon',classId:params.classId,documentId:docId,version:viewingVer,page:currentPage};
 const operationKey=JSON.stringify(operationIdentity);
 const isPending=pendingSnapshot.has(operationKey);
 operationScope.enter(operationIdentity);
 useEffect(()=>{const token=operationScope.enter(operationIdentity);setActionError(null);setEditingNote(null);setDeleteNote(null);return()=>operationScope.invalidate(token);},[operationKey,operationScope]);
 useEffect(()=>{
  if(!model)return;
  const context=JSON.stringify([params.classId,docId,viewingVer]);
  const previous=pageSync.current;
  if(!previous||previous.context!==context||previous.query!==params.page){
   const requested=Number(params.page);const desired=Number.isInteger(requested)&&requested>0?requested:model.currentPage??1;
   setCurrentPage(Math.max(1,Math.min(desired,model.totalPages||1)));pageSync.current={context,query:params.page};
  }else setCurrentPage(current=>Math.max(1,Math.min(current,model.totalPages||1)));
 },[params.page,params.classId,docId,viewingVer,model?.currentPage,model?.totalPages]);
 useEffect(()=>{
  if(!model||!model.isSourceAccessible||!params.page)return;
  const requested=Number(params.page);
  if(Number.isInteger(requested)&&requested>=1&&requested<=model.totalPages&&(model.currentPage===requested||model.pageContents?.some(page=>page.pageNumber===requested)))return;
  const requestKey=JSON.stringify([user?.id,params.classId,docId,viewingVer,params.page]);
  if(requestedPageRead.current===requestKey)return;
  requestedPageRead.current=requestKey;reload();
 },[params.page,model,user?.id,params.classId,docId,viewingVer,reload]);
 useEffect(()=>{setNewNoteText(draftStore.get<string>(draftKey)??'');},[draftKey]);
 useEffect(()=>{const changed=()=>setFullscreen(document.fullscreenElement===root.current);document.addEventListener('fullscreenchange',changed);return()=>document.removeEventListener('fullscreenchange',changed);},[]);
 useEffect(()=>{
  if(viewMode!=='pdf'||!model?.isSourceAccessible||!doc||doc.format!=='PDF')return;
  const pdfKey=JSON.stringify([params.classId,doc.id,viewingVer]);
  if(pdfState.key===pdfKey&&(pdfState.url||pdfState.loading))return;
  let active=true;
  setPdfState({key:pdfKey,loading:true});
  void adapter.document.downloadClassDocument(params.classId,doc.id,viewingVer,doc.activeVersionId)
   .then(({blob})=>{
    const url=URL.createObjectURL(new Blob([blob],{type:'application/pdf'}));
    if(!active){URL.revokeObjectURL(url);return;}
    if(pdfUrlRef.current&&pdfUrlRef.current!==url)URL.revokeObjectURL(pdfUrlRef.current);
    pdfUrlRef.current=url;
    setPdfState({key:pdfKey,url});
   })
   .catch(err=>{
    if(active)setPdfState({key:pdfKey,error:err instanceof Error?err.message:'Chưa thể tải bản PDF gốc.'});
   });
  return()=>{active=false;};
 },[viewMode,model?.isSourceAccessible,doc?.id,doc?.format,params.classId,viewingVer]);
 useEffect(()=>{
  if(!model?.isSourceAccessible||!doc||doc.format!=='DOCX'||model.pageContents?.length)return;
  const docxKey=JSON.stringify([params.classId,doc.id,viewingVer]);
  if(docxState.key===docxKey&&(docxState.paragraphs||docxState.loading))return;
  let active=true;
  setDocxState({key:docxKey,loading:true});
  void adapter.document.downloadClassDocument(params.classId,doc.id,viewingVer,doc.activeVersionId)
   .then(({blob})=>extractDocxParagraphs(blob))
   .then(paragraphs=>{if(active)setDocxState({key:docxKey,paragraphs});})
   .catch(err=>{if(active)setDocxState({key:docxKey,error:err instanceof Error?err.message:'Chưa thể hiển thị nội dung DOCX.'});});
  return()=>{active=false;};
 },[model?.isSourceAccessible,model?.pageContents?.length,doc?.id,doc?.format,doc?.activeVersionId,params.classId,viewingVer]);
 useEffect(()=>()=>{if(pdfUrlRef.current){URL.revokeObjectURL(pdfUrlRef.current);pdfUrlRef.current=null;}},[]);
 useEffect(()=>{
  if(viewMode!=='extracted'||!activeQuote)return;
  const timer=window.requestAnimationFrame(()=>{
   const mark=root.current?.querySelector('[data-citation-highlight="true"]');
   if(mark&&typeof (mark as HTMLElement).scrollIntoView==='function')(mark as HTMLElement).scrollIntoView({behavior:'smooth',block:'center'});
  });
  return()=>window.cancelAnimationFrame(timer);
 },[viewMode,currentPage,activeQuote,model?.pageContents]);
 if(!data)return <StatePanel busy title="Đang mở tài liệu học tập…"/>;
 if(data.kind==='unavailable')return <StatePanel title="Không thể mở tài liệu học tập" message={data.message}><button className="button" onClick={reload}>Thử lại</button></StatePanel>;
 if(data.kind==='empty'||!model||!doc)return <StatePanel title="Tài liệu không khả dụng" message={data.kind==='empty'?data.message:'Không tìm thấy dữ liệu xem tài liệu.'}/>;
 const isAccessible=model.isSourceAccessible;const totalPages=model.totalPages;const page=model.pageContents?.find(p=>p.pageNumber===currentPage);const backHref=routeHref('s.documents',{classId:params.classId})??'/student/classes';const currentNotes=model.notes.filter(n=>n.pageNumber===currentPage||n.locator===`Trang ${currentPage}`);
 function closeNoteEditor(){if(editingNote && editingText !== editingNote.noteText && !window.confirm('Bỏ thay đổi ghi chú chưa lưu?'))return;if(editingNote)draftStore.remove(`${user?.id}:reader-note-edit:${editingNote.id}`);setEditingNote(null);setEditingText('');}
 function changePage(value:number){if(value<1||value>totalPages||value===currentPage)return;operationScope.invalidate();operationScope.enter({...operationIdentity,page:value});setCurrentPage(value);setActionError(null);const query=new URLSearchParams(window.location.search);query.set('page',String(value));window.history.replaceState(null,'',`?${query.toString()}`);}
 function action<T>(work:()=>Promise<T>,confirmed?:(result:T)=>void,refresh=true){
  const key=operationKey;
  if(pendingKeys.current.has(key))return;
  const token=operationScope.enter(operationIdentity);
  pendingKeys.current.add(key);setPendingSnapshot(new Set(pendingKeys.current));setActionError(null);
  // File mutations are independent of Next navigation transitions. A delayed save
  // on one page must not hold the router or another page's composer pending.
  void settleReaderOperation({scope:operationScope,token,work,confirmed:result=>{confirmed?.(result);if(refresh&&operationScope.isCurrent(token))reload();},failed:error=>setActionError(error instanceof Error?error.message:'Chưa thể hoàn tất yêu cầu.')})
   .finally(()=>{pendingKeys.current.delete(key);setPendingSnapshot(new Set(pendingKeys.current));});
 }
 function downloadSource(){
  if(!doc||!isAccessible)return;
    action(()=>adapter.document.downloadClassDocument(params.classId,doc.id,viewingVer,doc.activeVersionId),({blob,filename})=>{
   const url=URL.createObjectURL(blob);
   const link=document.createElement('a');
   link.href=url;
   link.download=filename??`${doc.title}.${doc.format.toLowerCase()}`;
   link.click();
   setTimeout(()=>URL.revokeObjectURL(url),1000);
  },false);
 }
 function saveNote(event:FormEvent){event.preventDefault();if(!newNoteText.trim()||!isAccessible)return;const submitted=newNoteText;const capturedKey=draftKey;const input={documentId:doc!.id,classId:params.classId,locator:`Trang ${currentPage}`,pageNumber:currentPage,version:viewingVer,noteText:submitted.trim()};action(()=>adapter.document.saveNote(input),()=>{if(draftStore.get<string>(capturedKey)===submitted){draftStore.remove(capturedKey);setNewNoteText('');}});}
 function updateNote(event:FormEvent){event.preventDefault();if(!editingNote||!editingText.trim())return;const note=editingNote,text=editingText;const capturedKey=`${user?.id}:reader-note-edit:${note.id}`;const input={id:note.id,documentId:note.documentId,classId:note.classId,locator:note.locator,pageNumber:note.pageNumber,version:note.version,noteText:text.trim()};action(()=>adapter.document.saveNote(input),()=>{if(draftStore.get<string>(capturedKey)===text)draftStore.remove(capturedKey);setEditingNote(null);setEditingText('');});}
 async function toggleFullscreen(){setActionError(null);try{if(document.fullscreenElement===root.current)await document.exitFullscreen();else if(root.current?.requestFullscreen)await root.current.requestFullscreen();else throw new Error('Trình duyệt chưa hỗ trợ chế độ toàn màn hình.');}catch(e){setActionError(e instanceof Error?e.message:'Chưa thể mở toàn màn hình.');}}
 function closePanel(kind:'notes'|'outline'){if(kind==='notes')setNotesOpen(false);else setOutlineOpen(false);requestAnimationFrame(()=>{(kind==='notes'?notesTrigger:outlineTrigger).current?.focus();});}
 function askPage(){if(!user||!isAccessible)return;const prompt=`Mình đang đọc ${doc!.title}, phiên bản ${viewingVer}, trang ${currentPage}${page?.title?`: ${page.title}`:''}. Hãy hướng dẫn mình hiểu nội dung ở trang này, dựa trên tài liệu được phép truy cập trong lớp.`;setTutorDraft(user.id,params.classId,prompt,'new');router.push(`/student/classes/${params.classId}/tutor?compose=new&mode=QUICK_QA`);}
 const noteComposer=(mobile=false)=><form onSubmit={saveNote} className="reader-note-composer card"><label htmlFor={mobile?'reader-note-mobile':'newNoteInput'}>Thêm ghi chú tại trang này</label><textarea id={mobile?'reader-note-mobile':'newNoteInput'} ref={mobile?undefined:noteInput} className="note-textarea" placeholder={`Thêm ghi chú cho Trang ${currentPage}…`} rows={4} value={newNoteText} disabled={isPending} onChange={e=>{setNewNoteText(e.target.value);draftStore.set(draftKey,e.target.value);}}/><div className="composer-footer"><span>Trang {currentPage} đang chọn</span><button type="submit" className="button small primary" disabled={isPending||!newNoteText.trim()}><Icon name="save"/>Lưu ghi chú</button></div></form>;
 const notesList=<div className="reader-notes-stream">{model.notes.length===0?<p className="muted reader-empty-note">Chưa có ghi chú cho tài liệu này.</p>:model.notes.map(note=><article key={note.id} className={`reader-note-item card ${currentNotes.some(n=>n.id===note.id)?'current-note':''}`}><div className="note-item-meta"><button className="reader-note-locator" disabled={!isAccessible||!note.pageNumber} onClick={()=>{if(note.pageNumber)changePage(note.pageNumber);}}><Icon name="bookmark"/>{note.locator}</button><time className="muted">{Number.isFinite(Date.parse(note.updatedAt))?new Date(note.updatedAt).toLocaleString('vi-VN'):note.updatedAt}</time></div>{isAccessible&&note.isSourceAccessible&&note.sourceQuote&&<blockquote className="note-quote-box">{note.sourceQuote}</blockquote>}<p className="note-user-text">{note.noteText}</p><div className="note-item-actions"><button type="button" className="link-button" disabled={isPending} onClick={()=>{setNotesOpen(false);setEditingNote(note);setEditingText(draftStore.get<string>(`${user?.id}:reader-note-edit:${note.id}`)??note.noteText);}}><Icon name="edit"/>Sửa</button><button type="button" className="link-button danger" disabled={isPending} onClick={()=>{setNotesOpen(false);setDeleteNote(note);}}><Icon name="trash"/>Xóa</button></div></article>)}</div>;
 return <div className="reader-workspace-root" ref={root}><header className="reader-topbar"><div className="reader-topbar-left"><Link href={backHref} className="reader-back-link back-btn"><Icon name="arrow"/><span>Quay lại danh sách tài liệu</span></Link><div className="reader-doc-title-group"><Icon name="file"/><h1 className="reader-doc-title">{doc.title}</h1>{isAccessible&&<span className="reader-page-badge">Trang {currentPage}/{totalPages}</span>}</div></div>{isAccessible&&doc.format==='PDF'&&<div className="reader-view-switch" role="group" aria-label="Chế độ hiển thị tài liệu"><button type="button" className={`button small ${viewMode==='extracted'?'primary':'secondary'}`} aria-pressed={viewMode==='extracted'} onClick={()=>setViewMode('extracted')}>Bản trích xuất</button><button type="button" className={`button small ${viewMode==='pdf'?'primary':'secondary'}`} aria-pressed={viewMode==='pdf'} onClick={()=>setViewMode('pdf')}>PDF gốc</button></div>}<div className="reader-zoom-tools" role="group" aria-label="Hiển thị tài liệu"><button className="icon-button" aria-label="Thu nhỏ tài liệu" disabled={zoom<=75||!isAccessible} onClick={()=>setZoom(z=>Math.max(75,z-25))}><Icon name="zoomOut"/></button><output aria-live="polite">{zoom}%</output><button className="icon-button" aria-label="Phóng to tài liệu" disabled={zoom>=175||!isAccessible} onClick={()=>setZoom(z=>Math.min(175,z+25))}><Icon name="zoomIn"/></button><button className="icon-button" aria-label={fullscreen?'Thoát toàn màn hình':'Mở toàn màn hình'} aria-pressed={fullscreen} onClick={()=>void toggleFullscreen()}><Icon name={fullscreen?'minimize':'maximize'}/></button></div><div className="reader-topbar-actions">{isAccessible&&<><button type="button" className={`button small ${doc.isBookmarked?'bookmarked':''}`} disabled={isPending} onClick={()=>action(async()=>{await adapter.document.toggleBookmark(doc.id,params.classId,`Trang ${currentPage}`,viewingVer,currentPage);})}><Icon name="bookmark"/>{doc.isBookmarked?'Đã đánh dấu':'Đánh dấu'}</button><button type="button" className="button small" disabled={isPending} onClick={downloadSource}><Icon name="download"/>Tải tệp gốc</button>{isRouteAvailable('s.tutor',adapter.source)&&<button className="button reader-ask-button" onClick={askPage}><Icon name="sparkles"/>Hỏi Lumi về trang này</button>}</>}<button type="button" ref={outlineTrigger} className="button reader-panel-toggle reader-outline-toggle" aria-label="Mở mục lục" onClick={()=>setOutlineOpen(true)}><Icon name="list"/>Mục lục</button><button type="button" ref={notesTrigger} className="button reader-panel-toggle reader-notes-toggle" aria-label="Mở ghi chú cá nhân" onClick={()=>setNotesOpen(true)}><Icon name="edit"/>Ghi chú</button></div></header><ErrorNotice message={actionError}/>{viewingVer!==model.servingVersion&&<p className="notice reader-version-note">Đang xem phiên bản {viewingVer}. Phiên bản đang phục vụ: {model.servingVersion}. Vị trí và ghi chú gắn với phiên bản đang xem.</p>}<div className="reader-columns-container"><aside className="reader-outline-sidebar"><div className="sidebar-section-title"><h2>Mục lục tài liệu</h2><span>{isAccessible?`${totalPages} trang`:''}</span></div><nav className="outline-nav-list" aria-label="Mục lục">{model.outline.map(sec=><button key={sec.id} type="button" className={`outline-item-btn ${currentPage===sec.pageNumber?'active':''}`} aria-current={currentPage===sec.pageNumber?'location':undefined} onClick={()=>changePage(sec.pageNumber)}><span className="outline-page-tag">Trang {sec.pageNumber}</span><span className="outline-label">{sec.label}</span></button>)}</nav>{!model.outline.length&&<p className="muted reader-empty-note">Không có mục lục khả dụng.</p>}</aside><section className="reader-viewer-region" tabIndex={0} aria-label="Nội dung đọc tài liệu">{!isAccessible?<section className="reader-revoked-panel card" role="alert"><div className="revoked-icon-wrap"><Icon name="lock"/></div><h2>Nguồn tài liệu không khả dụng</h2><p className="revoked-reason">{model.revokedReason??'Bạn hiện không có quyền đọc nguồn tài liệu này.'}</p><p className="revoked-policy-note">Nội dung nguồn và trích dẫn được ẩn. Bạn vẫn có thể đọc và quản lý những ghi chú do mình tự viết.</p><Link href={backHref} className="button primary">Quay lại tài liệu lớp</Link></section>:<div className="reader-document-viewer"><div className="reader-sheet-scroll">{viewMode==='pdf'&&doc.format==='PDF'?<div className="reader-pdf-wrap">{pdfState.loading?<StatePanel busy title="Đang tải tệp PDF gốc…"/>:pdfState.error?<StatePanel title="Chưa thể hiển thị PDF gốc" message={pdfState.error}><button type="button" className="button" onClick={()=>setViewMode('extracted')}>Quay lại bản trích xuất</button></StatePanel>:pdfState.url?<iframe key={`${pdfState.url}#page=${currentPage}`} src={`${pdfState.url}#page=${currentPage}`} className="reader-pdf-frame" title={`PDF gốc: ${doc.title} (Trang ${currentPage})`}/>:null}</div>:<article className="viewer-page-sheet card" style={{'--reader-zoom':zoom/100} as CSSProperties}>{page?<div className="page-sheet-content"><header className="page-sheet-header"><div><p className="reader-source-meta">{doc.format} · Phiên bản {viewingVer}</p><h2>{page.title}</h2></div><span>Trang {page.pageNumber}</span></header><div className="page-sheet-paragraphs">{page.paragraphs.map((text,i)=><p key={i} className="page-paragraph"><RichReaderText text={text} highlight={activeQuote}/></p>)}</div>{!!page.formulas?.length&&<div className="page-formula-box" aria-label="Công thức toán học">{page.formulas.map((formula,i)=><div className="formula-line" key={i}><MathFormula value={formula}/></div>)}</div>}{!!page.diagrams?.length&&<div className="reader-diagrams">{page.diagrams.map((diagram,i)=><ReaderDiagram key={i} diagram={diagram}/>)}</div>}</div>:<div className="page-sheet-empty">{!model.pageContents?.length&&doc.format==='DOCX'?(docxState.loading?<StatePanel busy title="Đang tải nội dung tài liệu DOCX…"/>:docxState.paragraphs?.length?<div className="page-sheet-content"><header className="page-sheet-header"><div><p className="reader-source-meta">{doc.format} · Phiên bản {viewingVer}</p><h2>{doc.title}</h2></div><span>Tệp gốc</span></header><div className="page-sheet-paragraphs">{docxState.paragraphs.map((text,i)=><p key={i} className="page-paragraph"><RichReaderText text={text} highlight={activeQuote}/></p>)}</div></div>:<><p>{docxState.error??`Định dạng ${doc.format} (phiên bản ${viewingVer}) hiện chưa có bản trích xuất trực tiếp trên trình đọc.`}</p><button type="button" className="button primary" disabled={isPending} onClick={downloadSource}><Icon name="download"/>Tải tệp gốc ({doc.format})</button></>):!model.pageContents?.length&&doc.format!=='PDF'?<><p>Định dạng {doc.format} (phiên bản {viewingVer}) hiện chưa có bản trích xuất trực tiếp trên trình đọc. Bạn có thể tải tệp gốc về máy để xem đầy đủ.</p><button type="button" className="button primary" disabled={isPending} onClick={downloadSource}><Icon name="download"/>Tải tệp gốc ({doc.format})</button></>:<p>Nội dung trang {currentPage} chưa khả dụng ở phiên bản {viewingVer}.</p>}</div>}</article>}</div><nav className="viewer-pagination-bar" aria-label="Chuyển trang tài liệu"><button type="button" className="button small" aria-label="Trang trước" disabled={currentPage<=1} onClick={()=>changePage(currentPage-1)}><Icon name="chevronLeft"/>Trang trước</button><label className="reader-page-select"><span>Trang</span><select aria-label="Chọn trang tài liệu" value={currentPage} onChange={e=>changePage(Number(e.target.value))}>{Array.from({length:totalPages},(_,i)=><option value={i+1} key={i}>{i+1}</option>)}</select><span>/ {totalPages}</span></label><button type="button" className="button small" aria-label="Trang sau" disabled={currentPage>=totalPages} onClick={()=>changePage(currentPage+1)}>Trang sau<Icon name="chevronRight"/></button></nav></div>}</section><aside className="reader-notes-sidebar"><div className="sidebar-section-title"><h2>Ghi chú của tôi</h2><span>{currentNotes.length} tại trang {currentPage}</span></div>{notesList}{isAccessible&&noteComposer()}</aside></div><Dialog open={!!editingNote} title={`Chỉnh sửa ghi chú (${editingNote?.locator??''})`} onClose={closeNoteEditor} busy={isPending}><form onSubmit={updateNote} className="form-stack">{isAccessible&&editingNote?.isSourceAccessible&&editingNote.sourceQuote&&<blockquote className="note-quote-box">{editingNote.sourceQuote}</blockquote>}<label htmlFor="editNoteTextarea">Nội dung ghi chú<textarea id="editNoteTextarea" className="note-textarea" rows={5} value={editingText} disabled={isPending} onChange={e=>{setEditingText(e.target.value);if(editingNote)draftStore.set(`${user?.id}:reader-note-edit:${editingNote.id}`,e.target.value);}} required/></label><ErrorNotice message={actionError}/><div className="actions"><button type="button" className="button" disabled={isPending} onClick={closeNoteEditor}>Hủy</button><button type="submit" className="button primary" disabled={isPending||!editingText.trim()}>Lưu thay đổi</button></div></form></Dialog><Dialog open={!!deleteNote} title="Xóa ghi chú cá nhân?" busy={isPending} onClose={()=>setDeleteNote(null)}><p>Ghi chú tại {deleteNote?.locator} sẽ được xóa khỏi sổ tay của bạn.</p><ErrorNotice message={actionError}/><div className="actions"><button className="button" disabled={isPending} onClick={()=>setDeleteNote(null)}>Hủy</button><button className="button danger" disabled={isPending} onClick={()=>{const note=deleteNote;if(note)action(()=>adapter.document.deleteNote(note.id),()=>{draftStore.remove(`${user?.id}:reader-note-edit:${note.id}`);setDeleteNote(null);});}}>Xóa ghi chú</button></div></Dialog><Dialog open={outlineOpen} title="Mục lục tài liệu" onClose={()=>closePanel('outline')}><div className="mobile-outline-dialog-content">{model.outline.map(sec=><button key={sec.id} className={`outline-item-btn ${currentPage===sec.pageNumber?'active':''}`} onClick={()=>{changePage(sec.pageNumber);setOutlineOpen(false);}}><span>Trang {sec.pageNumber}</span><span>{sec.label}</span></button>)}</div></Dialog><Dialog open={notesOpen} title="Ghi chú cá nhân" onClose={()=>closePanel('notes')} busy={isPending} className="reader-notes-dialog">{notesList}{isAccessible&&noteComposer(true)}<ErrorNotice message={actionError}/></Dialog></div>;
}
