'use client';
import {useSession} from '@/components/session-provider';
import {useVolatileDraft} from '@/components/volatile-draft';
import {useCallback,useEffect,useRef,useState} from 'react';
import Link from 'next/link';
import {useGuardedRouter as useRouter} from '@/components/unsaved-changes';
import type {RouteDefinition} from '@/config/routes';
import type {
  QuizContent,
  QuizJobProgress,
  QuizLevel,
  QuizSectionSummary,
  QuizShortage,
  Role,
  RouteParams,
  User,
  WorkspaceData,
} from '@/lib/domain';
import {
  QUIZ_CONTENT_LABELS,
  QUIZ_FLAG_LABELS,
  QUIZ_LEVEL_LABELS,
  quizContentAllows,
  quizStageLabel,
  summarizeQuizShortages,
} from '@/lib/domain';
import type {AssessmentAnswer,AssessmentAnswers,AssessmentAttempt,AssessmentDraft,AssessmentGrading,AssessmentLoad,AssessmentPage,AssessmentQuestion,AssessmentResult,AssessmentSettings,AssessmentSource,AssessmentSummary,AssessmentType,PublicAssessmentQuestion} from '@/lib/assessment';
import {assessmentAttemptHref,assessmentSourceHref,hasAssessmentAnswer} from '@/lib/assessment';
import {adapter} from '@/lib/data';
import {useClassSummary} from '@/components/class-summary-context';
import {ApiError,isAbortError} from '@/lib/api/errors';
import {draftStore} from '@/lib/draft-store';
import {Dialog,ErrorNotice,Icon,StatePanel,useUnsavedChanges} from '@/components/ui';
import {ClassSourcePreviewDialog,QuestionEvidenceBox,type SourcePreviewRequest} from '@/features/document/class-source-preview';
import {ExamPdfExportPanel} from '@/features/exam-studio/components/exam-pdf-export-panel';
import {AssessmentAnswerSaver} from './answer-save';
import {AssessmentCountdown,assessmentClockRemaining,createAssessmentClock} from './countdown';
import {sameAssessmentAnswers,sameAssessmentAnswer} from './answer-equality';
import './assessment.css';
import { MathText } from '@/components/math-text';
import { QuestionBlocks } from '@/components/question-blocks';
import { VisualBlockEditor } from '@/components/visual-block-editor';
import { choiceOptionRefs, encodeQuestionBlocks } from '@/lib/question-blocks';
import { hasMath } from '@/lib/math-text';
type Props={route:RouteDefinition;data:WorkspaceData|null;role:Role;reload():void;params:RouteParams;user:User};
const dt=(value:string)=>value ? new Date(value).toLocaleString('vi-VN',{hour12:false}) : 'Chưa có lịch';
const message=(e:unknown)=>e instanceof Error?e.message:'Chưa thể hoàn tất yêu cầu.';
const target=(classId:string,assessmentId:string)=>({classId,assessmentId});
const typeName:Record<AssessmentType,string>={single_choice:'Một đáp án',multiple_choice:'Nhiều đáp án',true_false:'Đúng / Sai',short_answer:'Trả lời ngắn',short_essay:'Tự luận ngắn'};
function Back({classId,teacher=false}:{classId:string;teacher?:boolean}){return <Link className="as-back" href={`/${teacher?'teacher':'student'}/classes/${classId}/${teacher?'activities':'assessments'}`}><Icon name="arrow"/>Quay lại {teacher?'Hoạt động học tập':'danh sách kiểm tra'}</Link>;}
export function AssessmentFeature(props:Props){
 const [loaded,setLoaded]=useState<AssessmentLoad|null>(null);const [error,setError]=useState<string|null>(null);const [epoch,setEpoch]=useState(0);const generation=useRef(0);
 const {classId='',assessmentId='',attemptId=''}=props.params;const key=[props.user.id,props.route.id,classId,assessmentId,attemptId].join(':');
 useClassSummary(loaded?.kind==='ready'?loaded.classSummary:undefined,!loaded&&!error);
 useEffect(()=>{const controller=new AbortController();const n=++generation.current;setLoaded(null);setError(null);adapter.assessment.load(props.route.id,props.params,controller.signal).then(data=>{if(n===generation.current)setLoaded(data);}).catch(e=>{if(n===generation.current)setError(message(e));});return()=>{controller.abort();generation.current++;};},[key,epoch]);
 if(error)return <StatePanel title="Chưa thể mở bài kiểm tra" message={error}><button className="button primary" onClick={()=>setEpoch(n=>n+1)}>Thử lại</button><Back classId={classId} teacher={props.role==='LECTURER'}/></StatePanel>;
 if(!loaded)return <StatePanel busy title="Đang kiểm tra quyền và tải bài…"/>;
 if(loaded.kind==='unavailable')return <StatePanel title="Kiểm tra" message={loaded.message}><Back classId={classId} teacher={props.role==='LECTURER'}/></StatePanel>;
 return <div className="assessment-feature" key={key}><Page {...props} page={loaded.page} refresh={()=>setEpoch(n=>n+1)}/></div>;
}
function Page(props:Props&{page:AssessmentPage;refresh():void}){
 const p=props.page;
 if(p.type==='list')return <AssessmentList classId={p.classSummary.id} items={p.items}/>;
 if(p.type==='detail')return <AssessmentDetail classId={p.classSummary.id} item={p.assessment} refresh={props.refresh}/>;
 if(p.type==='attempt')return <AttemptView attempt={p.attempt} actorId={props.user.id}/>;
 if(p.type==='receipt')return <section className="as-receipt card"><div className="as-success"><Icon name="check"/></div><h1>Đã xác nhận nộp bài</h1><h2>{p.title}</h2><p>Biên nhận này xác nhận đúng lượt làm và phiên bản đề đã nộp.</p><dl className="as-facts"><dt>Mã biên nhận</dt><dd>{p.receipt.id}</dd><dt>Lượt làm</dt><dd>{p.receipt.attemptId}</dd><dt>Phiên bản</dt><dd>{p.receipt.versionNumber}</dd><dt>Thời điểm nộp</dt><dd>{dt(p.receipt.submittedAt)}</dd><dt>Hình thức</dt><dd>{p.receipt.reason==='TIMEOUT'?'Tự nộp khi hết giờ':'Học sinh xác nhận nộp'}</dd><dt>Đã lưu thành công</dt><dd>{p.receipt.savedAnswerCount}/{p.receipt.totalQuestionCount} câu · Bản lưu {p.receipt.savedRevision}</dd></dl><p className="notice">{p.receipt.resultReleased?'Kết quả đã được công bố.':'Kết quả đang chờ giáo viên chấm và phê duyệt công bố.'}</p><div className="as-actions"><Link className="button primary" href={assessmentAttemptHref(p.receipt,'/result')}>{p.receipt.resultReleased?'Xem kết quả & bài làm':'Kiểm tra công bố kết quả'}</Link><Back classId={p.receipt.classId}/></div></section>;
 if(p.type==='result')return <ResultView result={p.result} refresh={props.refresh}/>;
 if(p.type==='editor'||p.type==='approval')return <EditorView draft={p.draft} approval={p.type==='approval'} actorId={props.user.id}/>;
 if(p.type==='grading')return <GradingView model={p.grading}/>;return null;
}
function AssessmentList({classId,items}:{classId:string;items:AssessmentSummary[]}){
 const [search,setSearch]=useState('');const [filter,setFilter]=useState('ALL');const visible=items.filter(x=>x.title.toLocaleLowerCase('vi').includes(search.toLocaleLowerCase('vi'))&&(filter==='ALL'||x.status===filter));
 return <><header className="as-heading"><div><h1>Kiểm tra</h1><p>Các bài kiểm tra chính thức, lượt làm và kết quả của bạn.</p></div></header><div className="as-toolbar"><label>Tìm bài kiểm tra<input value={search} onChange={e=>setSearch(e.target.value)} placeholder="Tên bài, chuyên đề…"/></label><label>Trạng thái<select value={filter} onChange={e=>setFilter(e.target.value)}><option value="ALL">Tất cả</option><option value="UPCOMING">Sắp mở</option><option value="OPEN">Đang mở</option><option value="CLOSED">Đã đóng</option></select></label></div>{!visible.length?<StatePanel title={items.length?'Không có bài phù hợp':'Chưa có bài kiểm tra'} message="Bài được giáo viên công bố sẽ xuất hiện tại đây."/>:<div className="as-list">{visible.map(x=><article className="card as-list-item" key={x.id}><div className="as-icon"><Icon name="file"/></div><div><span className={`as-status ${x.status.toLowerCase()}`}>{x.status==='OPEN'?'Đang mở':x.status==='UPCOMING'?'Sắp mở':'Đã đóng'}</span><h2>{x.title}</h2><p>{x.code} · Phiên bản {x.versionNumber} · {x.questionCount} câu · {x.durationMinutes} phút</p><p>{dt(x.opensAt)} – {dt(x.closesAt)} · Đã dùng {x.usedAttempts}/{x.maxAttempts} lượt</p></div><div className="as-actions"><Link className="button primary" href={`/student/classes/${classId}/assessments/${x.id}`}>{x.activeAttemptId?'Tiếp tục lượt làm':'Xem thông tin'}</Link>{x.completedAttemptId&&<Link className="button" href={assessmentAttemptHref({classId,assessmentId:x.id,attemptId:x.completedAttemptId},'/result')}>Xem kết quả</Link>}</div></article>)}</div>}</>;
}
function AssessmentDetail({classId,item,refresh}:{classId:string;item:AssessmentSummary;refresh():void}){
 const router=useRouter();const [open,setOpen]=useState(false);const [busy,setBusy]=useState(false);const [error,setError]=useState<string|null>(null);
 async function begin(){setBusy(true);setError(null);try{const result=await adapter.assessment.start(target(classId,item.id));router.push(result.href);}catch(e){setError(message(e));}finally{setBusy(false);}}
 return <><Back classId={classId}/><header className="as-heading"><div><span className="as-status">{item.status==='OPEN'?'Đang mở':item.status==='UPCOMING'?'Sắp mở':'Đã đóng'}</span><h1>{item.title}</h1><p>Đọc thông tin trước khi bắt đầu; quyền tham gia và số lượt được kiểm tra lại.</p></div></header><div className="as-columns"><section className="card as-panel"><h2>Thông tin bài kiểm tra</h2><dl className="as-facts"><dt>Mã đề và phiên bản</dt><dd>{item.code} · Phiên bản {item.versionNumber}</dd><dt>Khung thời gian</dt><dd>{dt(item.opensAt)} – {dt(item.closesAt)}</dd><dt>Thời lượng</dt><dd>{item.durationMinutes} phút, kết thúc chậm nhất lúc đóng đề</dd><dt>Cấu trúc</dt><dd>{item.questionCount} câu · {item.totalPoints} điểm</dd><dt>Số lượt</dt><dd>Tối đa {item.maxAttempts} · Đã dùng {item.usedAttempts}</dd><dt>Tính điểm</dt><dd>{{BEST:'Điểm cao nhất',LATEST:'Lượt mới nhất',AVERAGE:'Điểm trung bình'}[item.gradingPolicy]}</dd><dt>Dự kiến công bố</dt><dd>{dt(item.resultsAt)} · Sau khi giáo viên phê duyệt</dd></dl><h3>Lưu ý trước khi làm bài</h3><ul className="as-guidance"><li>Chỉ câu trả lời đã lưu thành công được giữ khi mất kết nối.</li><li>Tiếp tục lượt đang làm nếu hệ thống xác nhận còn thời gian.</li><li>Hết giờ, hệ thống tự nộp câu trả lời đã lưu.</li><li>Hỏi Lumi tích hợp tạm tắt trong lượt kiểm tra.</li></ul></section><aside className="card as-panel"><h2>Trạng thái tham gia</h2><p>{item.unavailableReason??'Bạn có thể xác nhận bắt đầu lượt làm.'}</p><ErrorNotice message={error}/>{item.activeAttemptId?<Link className="button primary" href={assessmentAttemptHref({classId,assessmentId:item.id,attemptId:item.activeAttemptId})}>Tiếp tục lượt đang làm</Link>:<button className="button primary" disabled={!item.canStart} onClick={()=>setOpen(true)}>Bắt đầu làm bài</button>}<button className="button" onClick={refresh}>Kiểm tra trạng thái lượt làm</button>{item.completedAttemptId&&<Link className="button" href={assessmentAttemptHref({classId,assessmentId:item.id,attemptId:item.completedAttemptId},'/receipt')}>Xem biên nhận</Link>}</aside></div><Dialog open={open} onClose={()=>setOpen(false)} title="Bắt đầu lượt làm bài?" busy={busy}><h3>{item.title}</h3><p>{item.code} · Phiên bản {item.versionNumber}</p><p>Hỏi Lumi tích hợp tạm tắt. Khi mất kết nối hoặc hết giờ, chỉ câu trả lời đã lưu thành công được giữ.</p><ErrorNotice message={error}/><div className="as-actions"><button className="button" disabled={busy} onClick={()=>setOpen(false)}>Quay lại thông tin</button><button className="button primary" disabled={busy} onClick={begin}>{busy?'Đang xác nhận…':'Xác nhận bắt đầu'}</button></div></Dialog>
</>;
}
function AnswerInput({question:q,answer,onChange,disabled=false}:{question:PublicAssessmentQuestion;answer?:AssessmentAnswer;onChange(a:AssessmentAnswer):void;disabled?:boolean}){
 if(q.type==='single_choice'||q.type==='multiple_choice')return <fieldset disabled={disabled} className="as-options"><legend className="sr-only">Câu trả lời</legend>{q.options.map((o,optionIndex)=><label key={o.id}><input type={q.type==='single_choice'?'radio':'checkbox'} name={`answer-${q.id}`} checked={q.type==='single_choice'?answer?.value===o.id:Array.isArray(answer?.value)&&answer.value.includes(o.id)} onChange={()=>{if(q.type==='single_choice')onChange({questionId:q.id,value:o.id});else{const v=Array.isArray(answer?.value)?answer.value:[];onChange({questionId:q.id,value:v.includes(o.id)?v.filter(x=>x!==o.id):[...v,o.id]});}}}/><span><b>{String.fromCharCode(65+optionIndex)}.</b> <MathText text={o.text}/></span></label>)}</fieldset>;
 if(q.type==='true_false')return <div className="as-statements">{q.statements.map((s,statementIndex)=><fieldset key={s.id} disabled={disabled}><legend>{String.fromCharCode(97+statementIndex)}. <MathText text={s.text}/></legend>{[true,false].map(v=><label key={String(v)}><input type="radio" name={`${q.id}-${s.id}`} checked={!!answer&&typeof answer.value==='object'&&!Array.isArray(answer.value)&&answer.value[s.id]===v} onChange={()=>onChange({questionId:q.id,value:{...(answer&&typeof answer.value==='object'&&!Array.isArray(answer.value)?answer.value:{}),[s.id]:v}})}/>{v?'Đúng':'Sai'}</label>)}</fieldset>)}</div>;
 return <label>Câu trả lời của bạn<textarea disabled={disabled} value={typeof answer?.value==='string'?answer.value:''} onChange={e=>onChange({questionId:q.id,value:e.target.value})} rows={4}/></label>;
}
type AttemptCache={answers:AssessmentAnswers;index:number;flags:string[];operationId:string|null;confirmedRevision:number;needsReview?:boolean};
function AttemptView({attempt:initial,actorId}:{attempt:AssessmentAttempt;actorId:string}){
 const router=useRouter();const cacheKey=`${actorId}:official-attempt:${initial.classId}:${initial.assessmentId}:${initial.attemptId}:${initial.versionId}`;const cached=useRef(draftStore.get<AttemptCache>(cacheKey));
 const [attempt,setAttempt]=useState(initial);const [answers,setAnswers]=useState<AssessmentAnswers>(cached.current?.answers??initial.savedAnswers);const [index,setIndex]=useState(Math.min(cached.current?.index??0,initial.questions.length-1));const [flags,setFlags]=useState<string[]>(cached.current?.flags??[]);const [busy,setBusy]=useState(false);const [saving,setSaving]=useState(false);const [error,setError]=useState<string|null>(null);const [submitOpen,setSubmitOpen]=useState(false);const [leaveOpen,setLeaveOpen]=useState(false);const [operationId,setOperationId]=useState<string|null>(cached.current?.operationId??null);const [expired,setExpired]=useState(false);const [clock,setClock]=useState(()=>createAssessmentClock(initial.serverNow));const [conflict,setConflict]=useState<AssessmentAttempt|null>(()=>cached.current&&(cached.current.needsReview||cached.current.confirmedRevision!==initial.savedRevision)&&!sameAssessmentAnswers(cached.current.answers,initial.savedAnswers)?initial:null);const [online,setOnline]=useState(true);
 const alive=useRef(true);const saver=useRef<AssessmentAnswerSaver|null>(null);const answersRef=useRef(answers);const authority=useRef(initial);const timedOut=useRef(false);const operationInFlight=useRef(false);
 const t={classId:attempt.classId,assessmentId:attempt.assessmentId,attemptId:attempt.attemptId};const dirty=!sameAssessmentAnswers(answers,attempt.savedAnswers);useUnsavedChanges(dirty&&!operationId);
 const receiptNav=useCallback(()=>{draftStore.remove(cacheKey);router.replaceConfirmed(assessmentAttemptHref(t,'/receipt'));},[cacheKey,router,t.classId,t.assessmentId,t.attemptId]);
 useEffect(()=>{alive.current=true;setOnline(navigator.onLine);const update=()=>setOnline(navigator.onLine);window.addEventListener('online',update);window.addEventListener('offline',update);saver.current=new AssessmentAnswerSaver(initial.savedRevision,async(snapshot,revision)=>{if(!navigator.onLine)throw new Error('Mất kết nối. Thay đổi chưa được lưu.');return adapter.assessment.saveAnswers({...t,answers:snapshot,expectedRevision:revision});},(ack,pending)=>{if(alive.current){authority.current=ack;setAttempt(ack);setSaving(pending);if(ack.receipt)receiptNav();}},initial.savedAnswers,e=>{if(alive.current){setError(message(e));setSaving(false);}});if(initial.receipt)receiptNav();return()=>{alive.current=false;saver.current?.dispose();window.removeEventListener('online',update);window.removeEventListener('offline',update);};},[cacheKey]);
 useEffect(()=>{draftStore.set<AttemptCache>(cacheKey,{answers,index,flags,operationId,confirmedRevision:attempt.savedRevision,needsReview:!!conflict});answersRef.current=answers;},[answers,index,flags,operationId,attempt.savedRevision,cacheKey,conflict]);
 function acceptAuthority(remote:AssessmentAttempt):boolean {
  const previous=authority.current;
  if(!sameAssessmentAnswers(answersRef.current,previous.savedAnswers)&&remote.savedRevision!==previous.savedRevision&&!sameAssessmentAnswers(remote.savedAnswers,previous.savedAnswers)&&!sameAssessmentAnswers(remote.savedAnswers,answersRef.current)){
   setConflict(remote);setError('Máy chủ có bản lưu khác. Chọn bản dùng để đối chiếu trước khi lưu hoặc nộp; bản nháp vẫn được giữ trong phiên này.');return false;
  }
  if(sameAssessmentAnswers(answersRef.current,previous.savedAnswers)){answersRef.current=remote.savedAnswers;setAnswers(remote.savedAnswers);}
  installAuthority(remote);return true;
 }
 function installAuthority(remote:AssessmentAttempt){
  saver.current?.reconcile(remote.savedRevision,remote.savedAnswers);authority.current=remote;setAttempt(remote);
  const nextClock=createAssessmentClock(remote.serverNow);setClock(nextClock);
  if(assessmentClockRemaining(remote.endsAt,nextClock)>0){setExpired(false);timedOut.current=false;}
 }
 function chooseConflict(useLocal:boolean){
  if(!conflict||operationInFlight.current)return;
  if(!useLocal){answersRef.current=conflict.savedAnswers;setAnswers(conflict.savedAnswers);}
  installAuthority(conflict);setConflict(null);setError(null);
 }
 const reconcile=useCallback(async()=>{
  if(operationInFlight.current)return;operationInFlight.current=true;setBusy(true);setError(null);
  try{
   const writer=saver.current;writer?.pause();await writer?.waitForIdle();if(!alive.current)return;
   const result=await adapter.assessment.reconcileSubmission({...t,operationId:operationId??undefined});if(!alive.current)return;
   if(result.state==='CONFIRMED'){receiptNav();return;}
   if(result.state==='UNKNOWN'){setOperationId(result.operationId);setError('Chưa xác định được kết quả nộp. Hãy kiểm tra trạng thái, không nộp lại.');return;}
   if(!acceptAuthority(result.attempt))return;setOperationId(null);setSaving(false);
  }catch(e){if(alive.current)setError(message(e));}
  finally{operationInFlight.current=false;if(alive.current){setBusy(false);setSaving(saver.current?.isSaving??false);}}
 },[operationId,receiptNav,t.classId,t.assessmentId,t.attemptId]);
 const remaining=expired?0:assessmentClockRemaining(attempt.endsAt,clock);
 const expire=useCallback(()=>setExpired(true),[]);
 useEffect(()=>{if(remaining===0&&!timedOut.current&&!attempt.receipt&&!busy){timedOut.current=true;void reconcile();}},[remaining,reconcile,attempt.receipt,busy]);
 function change(a:AssessmentAnswer){
  if(operationInFlight.current||operationId||conflict||assessmentClockRemaining(attempt.endsAt,clock)===0||attempt.receipt)return;
  const next={...answersRef.current,[a.questionId]:a};answersRef.current=next;setAnswers(next);if(!saver.current?.needsReconcile)setError(null);
  try{const writer=saver.current;writer?.enqueue(next,['short_answer','short_essay'].includes(attempt.questions.find(q=>q.id===a.questionId)?.type??'')?200:0);setSaving(writer?.isSaving??false);}
  catch(e){setError(message(e));setSaving(false);}
 }
 async function save(){
  if(operationInFlight.current||operationId||conflict||assessmentClockRemaining(attempt.endsAt,clock)===0||attempt.receipt)return;operationInFlight.current=true;setBusy(true);setError(null);
  try{
   const writer=saver.current;writer?.pause();await writer?.waitForIdle();if(!alive.current)return;
   const result=await adapter.assessment.reconcileSubmission({...t,operationId:operationId??undefined});if(!alive.current)return;
   if(result.state==='CONFIRMED'){receiptNav();return;}
   if(result.state==='UNKNOWN'){setOperationId(result.operationId);setError('Chưa xác định được kết quả nộp. Hãy kiểm tra trạng thái, không nộp lại.');return;}
   if(!acceptAuthority(result.attempt))return;
   writer?.enqueue(answersRef.current);setSaving(writer?.isSaving??false);await writer?.flush();
  }catch(e){if(alive.current)setError(message(e));}
  finally{operationInFlight.current=false;if(alive.current){setBusy(false);setSaving(saver.current?.isSaving??false);}}
 }
 async function submit(){
  if(operationInFlight.current||operationId||conflict||assessmentClockRemaining(attempt.endsAt,clock)===0||attempt.receipt)return;operationInFlight.current=true;setBusy(true);setError(null);let dispatched=false;
  try{
   const writer=saver.current;
   if(writer?.needsReconcile){
    await writer.waitForIdle();const check=await adapter.assessment.reconcileSubmission({...t});if(!alive.current)return;
    if(check.state==='CONFIRMED'){receiptNav();return;}
    if(check.state==='UNKNOWN'){setOperationId(check.operationId);setError('Chưa xác định được kết quả nộp. Hãy kiểm tra trạng thái.');return;}
    if(!acceptAuthority(check.attempt))return;
   }
   writer?.enqueue(answersRef.current);await writer?.flush();if(!alive.current)return;
   if(authority.current.receipt){receiptNav();return;}
   const id=operationId??crypto.randomUUID();setOperationId(id);
   draftStore.set<AttemptCache>(cacheKey,{answers:answersRef.current,index,flags,operationId:id,confirmedRevision:writer?.currentRevision??attempt.savedRevision});
   dispatched=true;const result=await adapter.assessment.submit({...t,operationId:id,expectedRevision:writer?.currentRevision??attempt.savedRevision});if(!alive.current)return;
   if(result.state==='CONFIRMED')receiptNav();else{setSubmitOpen(false);setError('Chưa xác định được kết quả nộp. Hãy kiểm tra trạng thái.');}
  }catch(e){if(alive.current){setError(message(e));if(!dispatched||(e instanceof ApiError&&e.outcome==='rejected'))setOperationId(null);setSubmitOpen(false);}}
  finally{operationInFlight.current=false;if(alive.current){setBusy(false);setSaving(saver.current?.isSaving??false);}}
 }
 const q=attempt.questions[index];const answered=attempt.questions.filter(q=>hasAssessmentAnswer(q,answers[q.id])).length;const saved=attempt.questions.filter(q=>hasAssessmentAnswer(q,attempt.savedAnswers[q.id])).length;const pending=attempt.questions.filter(q=>!sameAssessmentAnswer(answers[q.id],attempt.savedAnswers[q.id])).length;
 if(!q)return <StatePanel title="Đề chưa có câu hỏi"/>;
 return <><header className="as-exam-header"><div><h1>{attempt.title}</h1><p>{attempt.className} · {attempt.code} · Phiên bản {attempt.versionNumber} · Lượt {attempt.attemptNumber}</p></div><div className="as-actions"><AssessmentCountdown endsAt={attempt.endsAt} clock={clock} onExpire={expire}/><button className="button primary" disabled={busy||!!operationId||!!conflict||remaining===0} onClick={()=>setSubmitOpen(true)}>Nộp bài kiểm tra</button></div></header><div className="notice"><Icon name="lock"/> Hỏi Lumi tích hợp tạm tắt trong lượt kiểm tra chính thức. Chỉ câu trả lời đã lưu được giữ khi hết giờ.</div><ErrorNotice message={error}/>{conflict&&<section className="notice warning" role="alert"><p>Bản nháp trên thiết bị khác với bản lưu {conflict.savedRevision} trên máy chủ. Chưa gửi thay đổi nào khi đối chiếu.</p><div className="as-actions"><button className="button" disabled={busy} onClick={()=>chooseConflict(false)}>Dùng bản trên máy chủ</button><button className="button" disabled={busy} onClick={()=>chooseConflict(true)}>Dùng bản nháp hiện tại để lưu ở bước sau</button></div></section>}{operationId&&<div className="notice warning"><p>Yêu cầu nộp đang cần xác nhận. Không gửi lại bài.</p><button className="button primary" disabled={busy} onClick={()=>void reconcile()}>Kiểm tra trạng thái nộp bài</button></div>}{!online&&<p className="notice warning">Mất kết nối. Bạn có thể nhập tiếp; thay đổi chưa được lưu. Kết nối lại và kiểm tra trạng thái trước khi lưu.</p>}<div className="as-attempt-grid"><section className="card as-question"><div className="as-question-meta"><span>Câu {index+1}/{attempt.questions.length}</span><span>{typeName[q.type]} · {q.points} điểm</span><span className={sameAssessmentAnswer(answers[q.id],attempt.savedAnswers[q.id])?'as-saved':'as-pending'}>{!sameAssessmentAnswer(answers[q.id],attempt.savedAnswers[q.id])?'Chưa lưu':hasAssessmentAnswer(q,attempt.savedAnswers[q.id])?'Đã lưu':'Chưa trả lời'}</span></div><MathText as="h2" className="as-preline" text={q.prompt}/><QuestionBlocks blocks={q.blocks} options={'options' in q ? choiceOptionRefs(q.options) : undefined}/><AnswerInput question={q} answer={answers[q.id]} disabled={remaining===0||!!operationId||!!conflict||busy} onChange={change}/><footer className="as-question-footer"><button className="button" disabled={index===0} onClick={()=>setIndex(n=>n-1)}>Câu trước</button><button className="button" disabled={index===attempt.questions.length-1} onClick={()=>setIndex(n=>n+1)}>Câu tiếp theo</button><button className="button" aria-pressed={flags.includes(q.id)} onClick={()=>setFlags(xs=>xs.includes(q.id)?xs.filter(x=>x!==q.id):[...xs,q.id])}>{flags.includes(q.id)?'Bỏ cờ xem lại':'Đặt cờ xem lại'}</button></footer></section><aside className="card as-panel"><h2>Bảng câu hỏi bài thi</h2><p>Đã lưu {saved} · Chưa lưu {pending} · Đã trả lời {answered}/{attempt.questions.length}</p><nav className="as-question-grid" aria-label="Chọn câu hỏi">{attempt.questions.map((q,i)=><button key={q.id} aria-current={index===i?'step':undefined} aria-label={`Câu ${i+1}${flags.includes(q.id)?', đánh dấu xem lại':''}`} className={!sameAssessmentAnswer(answers[q.id],attempt.savedAnswers[q.id])?'pending':hasAssessmentAnswer(q,attempt.savedAnswers[q.id])?'saved':''} onClick={()=>setIndex(i)}>{i+1}{flags.includes(q.id)&&<sup>●</sup>}</button>)}</nav><dl className="as-facts"><dt>Trạng thái</dt><dd>{saving?'Đang lưu…':dirty?'Có thay đổi chưa lưu':'Đã lưu thành công'}</dd><dt>Lần lưu xác nhận</dt><dd>{dt(attempt.savedAt)}</dd><dt>Thời điểm kết thúc</dt><dd>{dt(attempt.endsAt)}</dd><dt>Bản lưu</dt><dd>{attempt.savedRevision}</dd></dl><button className="button" disabled={busy||saving||!online||remaining===0||!!operationId||!!conflict} onClick={save}>Kiểm tra và lưu thay đổi</button><button className="button" disabled={busy} onClick={()=>void reconcile()}>Kiểm tra trạng thái lượt làm</button><button className="button" disabled={busy} onClick={()=>setLeaveOpen(true)}>Rời bài kiểm tra</button></aside></div><Dialog open={submitOpen} onClose={()=>setSubmitOpen(false)} title="Rà soát và xác nhận nộp bài" busy={busy}><p>Đã lưu {saved}/{attempt.questions.length} câu · Chưa lưu {pending} câu · Chưa trả lời {attempt.questions.length-answered} câu.</p><p>Các thay đổi phải được lưu thành công trước khi gửi xác nhận. Hết giờ chỉ giữ bản lưu đã được xác nhận.</p><ErrorNotice message={error}/><div className="as-actions"><button className="button" disabled={busy} onClick={()=>setSubmitOpen(false)}>Tiếp tục làm bài</button><button className="button primary" disabled={busy||remaining===0||!online||!!operationId} onClick={submit}>{busy?'Đang xác nhận…':'Xác nhận nộp bài'}</button></div></Dialog><Dialog open={leaveOpen} onClose={()=>setLeaveOpen(false)} title="Rời lượt kiểm tra?" busy={busy}><p>Đồng hồ tiếp tục chạy. Chỉ câu trả lời đã lưu thành công được giữ trên hệ thống; thay đổi chưa lưu chỉ được giữ tạm trong phiên này.</p><div className="as-actions"><button className="button" onClick={()=>setLeaveOpen(false)}>Tiếp tục làm bài</button><button className="button primary" onClick={()=>router.pushConfirmed(`/student/classes/${attempt.classId}/assessments`)}>Rời bài kiểm tra</button></div></Dialog>
</>;
}
function AssessmentSourceLink({classId,source}:{classId:string;source:AssessmentSource|null}){
 if(!source?.accessible)return null;const href=assessmentSourceHref(classId,source);return href?<div className="as-result-source"><Link href={href}>{source.title} · Phiên bản {source.version} · {source.locator}</Link>{source.quotes&&source.quotes.length>0&&<ul className="as-result-quotes">{source.quotes.map((entry,idx)=><li key={`${entry.statementLabel??''}:${idx}`}>{entry.statementLabel&&<strong>Ý {entry.statementLabel}: </strong>}“{entry.quote}”{entry.pageNumber?` (Trang ${entry.pageNumber})`:''}</li>)}</ul>}</div>:null;
}
function ResultView({result:r,refresh}:{result:AssessmentResult;refresh():void}){
 const [open,setOpen]=useState(false);const [reason,setReason]=useState('');const [questionId,setQuestionId]=useState('');const [busy,setBusy]=useState(false);const [error,setError]=useState<string|null>(null);const [tab,setTab]=useState('questions');
 async function appeal(){setBusy(true);setError(null);try{await adapter.assessment.appeal({classId:r.classId,assessmentId:r.assessmentId,attemptId:r.attemptId,reason,questionId:questionId||undefined});setOpen(false);refresh();}catch(e){setError(message(e));}finally{setBusy(false);}}
 return <><Back classId={r.classId}/><header className="as-heading"><div><h1>{r.title}</h1><p>Phiên bản {r.versionNumber} · {r.released?'Đã công bố kết quả':'Chưa công bố kết quả'}</p></div><button className="button" disabled={!r.appeal.allowed} onClick={()=>setOpen(true)}>Yêu cầu xem xét điểm</button></header>{!r.released?<StatePanel title="Kết quả đang được thẩm định" message="Bài đã được xác nhận nộp. Điểm và đáp án được hiển thị sau khi giáo viên chính phê duyệt công bố."><button className="button primary" onClick={refresh}>Kiểm tra công bố</button><Link className="button" href={assessmentAttemptHref(r,'/receipt')}>Xem biên nhận</Link></StatePanel>:<><div className="as-columns"><section className="card as-score"><h2>Điểm số chính thức</h2><strong>{r.effectiveGrade?.score.toLocaleString('vi-VN')} <small>/ {r.effectiveGrade?.maxScore ?? 10}</small></strong><p>Phiên bản điểm {r.effectiveGrade?.version} · {r.effectiveGrade&&dt(r.effectiveGrade.at)}</p><p>{r.effectiveGrade?.feedback}</p>{r.effectiveGrade&&Math.abs(r.questions.reduce((sum,q)=>sum+(q.score??0),0)*(r.effectiveGrade.maxScore??10)/r.questions.reduce((sum,q)=>sum+q.maximum,0)-r.effectiveGrade.score)>0.01&&<p className="notice">Điểm tổng đã được điều chỉnh theo quyết định trong lịch sử điểm.</p>}{r.pendingGradeProposal&&<p className="notice warning">Có đề xuất điểm đang chờ duyệt. Điểm hiện tại vẫn giữ nguyên.</p>}</section><section className="card as-panel"><h2>Biên nhận & quy chế</h2><dl className="as-facts"><dt>Thời điểm nộp</dt><dd>{dt(r.receipt.submittedAt)}</dd><dt>Hình thức</dt><dd>{r.receipt.reason==='TIMEOUT'?'Hết giờ, tự nộp':'Xác nhận nộp thủ công'}</dd><dt>Đã lưu</dt><dd>{r.receipt.savedAnswerCount}/{r.receipt.totalQuestionCount} câu</dd><dt>Phúc khảo</dt><dd>{r.appeal.status==='PENDING'?'Đã gửi, chờ giáo viên xem xét':r.appeal.status==='RESOLVED'?'Đã xử lý':r.appeal.reason??'Có thể gửi yêu cầu xem xét'}</dd></dl></section></div><div className="as-tabs" role="tablist" aria-label="Chi tiết kết quả">{[['questions','Chi tiết câu hỏi'],['receipt','Biên nhận & lượt làm'],['history','Lịch sử điểm số']].map(([id,title])=><button key={id} className="button" role="tab" aria-selected={tab===id} onClick={()=>setTab(id)}>{title}</button>)}</div>{tab==='questions'?<div className="as-list">{r.questions.map((x,i)=><article key={x.question.id} className="card as-panel"><div className="as-question-meta"><b>Câu {i+1} · {typeName[x.question.type]}</b><span>{x.score ?? '—'}/{x.maximum} điểm</span></div><MathText as="h2" className="as-preline" text={x.question.prompt}/><QuestionBlocks blocks={x.question.blocks} options={'options' in x.question ? choiceOptionRefs(x.question.options) : undefined}/><AnswerInput question={x.question} answer={x.answer??undefined} onChange={()=>{}} disabled/><div className="as-solution"><h3>Đáp án và nhận xét đã công bố</h3><MathText as="p" className="as-preline" text={x.releasedSolution}/><p>{x.feedback}</p><AssessmentSourceLink classId={r.classId} source={x.source!}/></div></article>)}</div>:tab==='receipt'?<section className="card as-panel"><h2>Biên nhận {r.receipt.id}</h2><p>Đề phiên bản {r.receipt.versionNumber} · Bản lưu {r.receipt.savedRevision}</p><p>{dt(r.receipt.submittedAt)} · {r.receipt.savedAnswerCount} câu đã lưu</p><Link className="button" href={assessmentAttemptHref(r,'/receipt')}>Mở biên nhận</Link></section>:<section className="card as-panel"><h2>Lịch sử điểm đã xác nhận</h2>{r.gradeHistory.map(g=><article className="as-history" key={g.version}><b>Phiên bản {g.version}: {g.score}/{g.maxScore ?? 10}</b><p>{dt(g.at)} · {g.approvedBy}</p><p>{g.reason}</p><p>{g.feedback}</p></article>)}</section>}</>}<Dialog title="Yêu cầu xem xét điểm bài kiểm tra" open={open} onClose={()=>setOpen(false)} busy={busy}><h3>{r.title}</h3><label>Câu hỏi cần xem xét<select value={questionId} onChange={e=>setQuestionId(e.target.value)}><option value="">Toàn bộ bài kiểm tra</option>{r.questions.map((q,i)=><option value={q.question.id} key={q.question.id}>Câu {i+1} · {q.score ?? '—'}/{q.maximum} điểm</option>)}</select></label><label>Lý do cần giáo viên xem xét<textarea rows={5} value={reason} onChange={e=>setReason(e.target.value)} required/></label><p>Giáo viên được phân công tiếp nhận; thay đổi điểm cần giáo viên chính phê duyệt.</p><ErrorNotice message={error}/><div className="as-actions"><button className="button" disabled={busy} onClick={()=>setOpen(false)}>Hủy</button><button className="button primary" disabled={busy||!reason.trim()} onClick={appeal}>Gửi yêu cầu</button></div></Dialog>
</>;
}
function blankQuestion(type:AssessmentType,id=crypto.randomUUID()):AssessmentQuestion{
 const base={id,prompt:'',points:1,key:'',modelAnswer:'',explanation:'',rubric:'',reviewed:false,aiProposed:false};
 if(type==='single_choice'||type==='multiple_choice')return {...base,type,options:[{id:crypto.randomUUID(),text:''},{id:crypto.randomUUID(),text:''}],key:type==='single_choice'?'':[]};
 if(type==='true_false')return {...base,type,statements:[{id:crypto.randomUUID(),text:''},{id:crypto.randomUUID(),text:''}],key:{}};
 if(type==='short_essay')return {...base,type:'short_essay',manualGradingRequired:true,acceptedAnswers:[],tolerance:1e-6};
 return {...base,type:'short_answer',manualGradingRequired:false,acceptedAnswers:[],tolerance:1e-6};
}
function cloneAssessmentQuestion(q:AssessmentQuestion):AssessmentQuestion{
 const copy=structuredClone(q);
 copy.id=crypto.randomUUID();
 copy.reviewed=false;
 if(copy.type==='single_choice'||copy.type==='multiple_choice'){
  const map=new Map<string,string>();
  copy.options=copy.options.map(o=>{const id=crypto.randomUUID();map.set(o.id,id);return {...o,id};});
  if(copy.type==='single_choice'&&typeof copy.key==='string')copy.key=map.get(copy.key)??'';
  if(copy.type==='multiple_choice'&&Array.isArray(copy.key))copy.key=copy.key.map(k=>map.get(k)).filter((k):k is string=>Boolean(k));
 }else if(copy.type==='true_false'){
  const map=new Map<string,string>();
  const oldKey=typeof copy.key==='object'&&!Array.isArray(copy.key)?copy.key:{};
  copy.statements=copy.statements.map(s=>{const id=crypto.randomUUID();map.set(s.id,id);return {...s,id};});
  const nextKey:Record<string,boolean>={};
  for(const [oldId,val] of Object.entries(oldKey)){const newId=map.get(oldId);if(newId)nextKey[newId]=val;}
  copy.key=nextKey;
 }
 return copy;
}
function shuffleOptions<T>(items:T[]):T[]{
 const next=[...items];
 for(let i=next.length-1;i>0;i--){const j=Math.floor(Math.random()*(i+1));[next[i],next[j]]=[next[j],next[i]];}
 return next;
}
function validateAssessmentSettings(s:AssessmentSettings):string[]{
 const errs:string[]=[];
 if(!s.title.trim())errs.push('Nhập tên bài kiểm tra.');
 if(!s.code.trim())errs.push('Nhập mã đề.');
 if(!Number.isFinite(s.durationMinutes)||s.durationMinutes<=0)errs.push('Thời lượng phải lớn hơn 0 phút.');
 if(!Number.isInteger(s.maxAttempts)||s.maxAttempts<1)errs.push('Số lượt tối đa ít nhất là 1.');
 const open=Date.parse(s.opensAt),close=Date.parse(s.closesAt),res=Date.parse(s.resultsAt);
 if(!Number.isFinite(open)||!Number.isFinite(close))errs.push('Chọn đủ thời điểm mở đề và đóng đề.');
 else if(close<=open)errs.push('Thời điểm đóng đề phải sau thời điểm mở đề.');
 if(!Number.isFinite(res))errs.push('Chọn thời điểm dự kiến công bố kết quả.');
 else if(Number.isFinite(close)&&res<close)errs.push('Thời điểm công bố kết quả không được trước thời điểm đóng đề.');
 return errs;
}
function validateAssessmentQuestion(q:AssessmentQuestion):string|null{
 if(!q.prompt.trim())return 'Nhập nội dung câu hỏi.';
 if(!Number.isFinite(q.points)||q.points<=0)return 'Điểm câu hỏi phải lớn hơn 0.';
 if(q.type==='single_choice'||q.type==='multiple_choice'){
  if(q.options.length<2)return 'Cần ít nhất 2 phương án.';
  if(q.options.some(o=>!o.text.trim()))return 'Nhập nội dung đầy đủ các phương án.';
  if(q.type==='single_choice')return typeof q.key==='string'&&q.options.some(o=>o.id===q.key)?null:'Chọn 1 đáp án đúng.';
  const validKeys=new Set((Array.isArray(q.key)?q.key:[]).filter(k=>q.options.some(o=>o.id===k)));
  return validKeys.size>=2?null:'Chọn ít nhất 2 đáp án đúng.';
 }
 if(q.type==='true_false'){
  if(q.statements.length<1||q.statements.length>4)return 'Cần từ 1 đến 4 mệnh đề.';
  if(q.statements.some(s=>!s.text.trim()))return 'Nhập đầy đủ nội dung các mệnh đề.';
  const keyMap=typeof q.key==='object'&&!Array.isArray(q.key)?q.key:{};
  if(q.statements.some(s=>typeof keyMap[s.id]!=='boolean'))return 'Chọn Đúng hoặc Sai cho từng mệnh đề.';
  return null;
 }
 if(q.type==='short_essay')return null;
 if(!q.manualGradingRequired&&!(typeof q.key==='string'&&q.key.trim()))return 'Nhập đáp án đối chiếu hoặc bật chấm thủ công.';
 return null;
}
function localTime(value:string){const d=new Date(value);if(!Number.isFinite(d.getTime()))return '';return new Date(d.getTime()-d.getTimezoneOffset()*60000).toISOString().slice(0,16);}
function utcTime(value:string){const d=new Date(value);return Number.isFinite(d.getTime())?d.toISOString():'';}
function EditorView({draft:initial,approval,actorId}:{draft:AssessmentDraft;approval:boolean;actorId:string}){
 const key=`${actorId}:official-editor:${initial.classId}:${initial.assessmentId}:${initial.versionNumber}`;const cache=useRef(draftStore.get<AssessmentDraft>(key));const [draft,setDraft]=useState(cache.current?.revision===initial.revision&&initial.status==='DRAFT'?cache.current:initial);const [saved,setSaved]=useState(initial);const [selected,setSelected]=useState(0);const [busy,setBusy]=useState(false);const [error,setError]=useState<string|null>(null);const [notice,setNotice]=useState<string|null>(null);const [preview,setPreview]=useState(false);const [exportOpen,setExportOpen]=useState(false);const [decision,setDecision]=useState<'APPROVE'|'REJECT'|null>(null);const [reason,setReason]=useVolatileDraft(`${key}:approval-reason:${initial.revision}`,'');const [aiOpen,setAiOpen]=useState(false);const [aiSource,setAiSource]=useState('');const [aiType,setAiType]=useState<AssessmentType>('single_choice');const [aiCount,setAiCount]=useState(2);const [aiContent,setAiContent]=useState<QuizContent>('theory');const [aiLevel,setAiLevel]=useState<'auto'|QuizLevel>('auto');const [aiSections,setAiSections]=useState<QuizSectionSummary[]>([]);const [aiSectionKey,setAiSectionKey]=useState('');const [aiExplanations,setAiExplanations]=useState(true);const [aiAllowReuse,setAiAllowReuse]=useState(false);const [aiProgress,setAiProgress]=useState<QuizJobProgress|null>(null);const [aiShortages,setAiShortages]=useState<QuizShortage[]>([]);const [regenDraftId,setRegenDraftId]=useState<string|null>(null);const [regenInstruction,setRegenInstruction]=useState('');const [sourcePreview,setSourcePreview]=useState<SourcePreviewRequest|null>(null);const aiAbortRef=useRef<AbortController|null>(null);const [instructions,setInstructions]=useVolatileDraft(`${key}:ai-instructions:${initial.revision}`,'');const [suggestions,setSuggestions]=useVolatileDraft<AssessmentQuestion[]>(`${key}:ai-suggestions:${initial.revision}`,[]);const alive=useRef(true);
 const dirty=JSON.stringify(draft.settings)!==JSON.stringify(saved.settings)||JSON.stringify(draft.questions)!==JSON.stringify(saved.questions);useUnsavedChanges(dirty || Boolean(reason.trim()));const aiDirty=Boolean(instructions.trim()) || suggestions.length>0;const {confirmDiscard:confirmAiDiscard}=useUnsavedChanges(aiOpen && aiDirty);const editable=!approval&&draft.status==='DRAFT';const t=target(draft.classId,draft.assessmentId);const q=draft.questions[selected];
 const settingsErrors=editable?validateAssessmentSettings(draft.settings):[];
 const questionError=q&&editable?validateAssessmentQuestion(q):null;
 const allQuestionsValid=draft.questions.length>0&&draft.questions.every(item=>!validateAssessmentQuestion(item));
 const approvableQuestions=draft.questions.filter(item=>!item.reviewed&&item.aiMeta?.status!=='FLAGGED'&&!validateAssessmentQuestion(item));
 const flaggedUnreviewedCount=draft.questions.filter(item=>!item.reviewed&&item.aiMeta?.status==='FLAGGED').length;
 const readySources=draft.availableSources.filter(s=>s.accessible);
 const classSources=readySources.filter(s=>s.accessScope!=='TEACHER_LIBRARY');
 const librarySources=readySources.filter(s=>s.accessScope==='TEACHER_LIBRARY');
 const selectedAiSource=readySources.find(s=>`${s.documentId}@${s.version}`===aiSource||s.documentId===aiSource);
 const selectedAiSection=aiSections.find(s=>JSON.stringify(s.sectionPath)===aiSectionKey);
 useEffect(()=>{alive.current=true;return()=>{alive.current=false;aiAbortRef.current?.abort();};},[key]);useEffect(()=>{if(dirty)draftStore.set(key,draft);else draftStore.remove(key);},[draft,dirty,key]);
 useEffect(()=>{
  setAiSections([]);setAiSectionKey('');
  if(!aiOpen||!selectedAiSource||!adapter.assessment.listQuizSections)return;
  const controller=new AbortController();
  void adapter.assessment.listQuizSections({...t,documentId:selectedAiSource.documentId,version:selectedAiSource.version,content:aiContent,signal:controller.signal})
   .then(items=>{if(!controller.signal.aborted&&alive.current)setAiSections(items);})
   .catch(()=>undefined);
  return()=>controller.abort();
 },[aiOpen,t.classId,t.assessmentId,selectedAiSource?.documentId,selectedAiSource?.version,aiContent]);
 function updateQuestion(next:AssessmentQuestion){setDraft(d=>({...d,questions:d.questions.map((x,i)=>i===selected?{...next,reviewed:false}:x)}));}
 function addQuestion(type:AssessmentType){setDraft(d=>({...d,questions:[...d.questions,blankQuestion(type)]}));setSelected(draft.questions.length);}
 async function persist(){const next=await adapter.assessment.saveDraft({...t,expectedRevision:saved.revision,settings:draft.settings,questions:draft.questions});if(alive.current){setDraft(next);setSaved(next);draftStore.remove(key);}return next;}
 async function run(action:()=>Promise<AssessmentDraft>,success:string){setBusy(true);setError(null);setNotice(null);try{const next=await action();if(alive.current){setDraft(next);setSaved(next);if(approval)setReason('');setNotice(success);}}catch(e){if(alive.current)setError(message(e));}finally{if(alive.current)setBusy(false);}}
 async function review(){if(!q)return;await run(async()=>{const current=dirty?await persist():saved;if(!alive.current)throw new Error('Page closed');return adapter.assessment.reviewQuestion({...t,expectedRevision:current.revision,questionId:q.id});},'Đã lưu và duyệt đúng nội dung câu hỏi.');}
 async function reviewAllValid(){
  if(!approvableQuestions.length)return;
  await run(async()=>{
   let current=dirty?await persist():saved;
   const idsToReview=current.questions.filter(item=>!item.reviewed&&item.aiMeta?.status!=='FLAGGED'&&!validateAssessmentQuestion(item)).map(item=>item.id);
   for(const questionId of idsToReview){
    if(!alive.current)throw new Error('Page closed');
    current=await adapter.assessment.reviewQuestion({...t,expectedRevision:current.revision,questionId});
   }
   return current;
  },`Đã duyệt ${approvableQuestions.length} câu hỏi hợp lệ.`);
 }
 async function send(){await run(async()=>{const current=dirty?await persist():saved;if(!alive.current)throw new Error('Page closed');return adapter.assessment.propose({...t,expectedRevision:current.revision});},'Đã gửi giáo viên chính thẩm định.');}
 async function decide(){if(!decision)return;await run(()=>adapter.assessment.decide({...t,expectedRevision:saved.revision,decision,reason}),decision==='APPROVE'?'Đã phê duyệt phiên bản mới cho các lượt giao tiếp theo.':'Đã trả bản nháp cùng yêu cầu chỉnh sửa.');setDecision(null);}
 async function generate(){
  const controller=new AbortController();aiAbortRef.current=controller;
  setBusy(true);setError(null);setAiShortages([]);setRegenDraftId(null);
  try{
   const s=selectedAiSource;if(!s)throw new Error('Chọn tài liệu sẵn sàng để tạo câu hỏi.');
   const count=Math.min(10,Math.max(1,aiCount));
   const items=await adapter.assessment.generateQuestions({
    ...t,documentId:s.documentId,version:s.version,instructions,type:aiType,count,content:aiContent,
    level:aiLevel==='auto'?undefined:aiLevel,
    sectionPaths:selectedAiSection?[selectedAiSection.sectionPath]:undefined,
    explanations:aiExplanations,
    allowFactReuse:aiAllowReuse,
    signal:controller.signal,
    onProgress:p=>{if(alive.current)setAiProgress(p);},
    onShortages:shortages=>{if(alive.current)setAiShortages(shortages);},
   });
   if(alive.current)setSuggestions(items);
  }catch(e){
   if(isAbortError(e)){if(alive.current)setNotice('Đã hủy quá trình sinh câu hỏi AI.');}
   else if(alive.current)setError(message(e));
  }finally{
   if(aiAbortRef.current===controller)aiAbortRef.current=null;
   if(alive.current){setBusy(false);setAiProgress(null);}
  }
 }
 async function regenerateSuggestion(targetQuestion:AssessmentQuestion){
  if(!adapter.assessment.regenerateQuestion||!targetQuestion.aiMeta||!selectedAiSource)return;
  setBusy(true);setError(null);
  try{
   const replacement=await adapter.assessment.regenerateQuestion({
    ...t,draftId:targetQuestion.aiMeta.draftId,documentId:selectedAiSource.documentId,version:selectedAiSource.version,
    type:targetQuestion.type,instruction:regenInstruction,
   });
   if(alive.current){setSuggestions(xs=>xs.map(x=>x.id===targetQuestion.id?replacement:x));setRegenDraftId(null);setRegenInstruction('');}
  }catch(e){if(alive.current)setError(message(e));}
  finally{if(alive.current)setBusy(false);}
 }
 return <>
  <Back classId={draft.classId} teacher/>
  <header className="as-heading as-editor-header card">
   <div>
    <h1>{approval?'Duyệt bài kiểm tra':'Cấu hình & soạn bài kiểm tra'}</h1>
    <p>{draft.settings.title||'Bài kiểm tra mới'} · Phiên bản {draft.versionNumber} · Bản lưu {saved.revision} · {draft.questions.filter(item=>item.reviewed).length}/{draft.questions.length} câu đã duyệt</p>
   </div>
   <div className="as-actions">
    <span className="as-status">{draft.status==='DRAFT'?'Bản nháp':draft.status==='PUBLISHED'?'Đã công bố':'Chờ giáo viên chính duyệt'}</span>
    {editable&&<>
     <button className="button" disabled={busy||!dirty||settingsErrors.length>0} onClick={()=>void run(persist,'Đã lưu bản nháp.')}>Lưu bản nháp</button>
     <button className="button primary" disabled={busy||!allQuestionsValid||settingsErrors.length>0||draft.questions.some(item=>!item.reviewed)} onClick={send}>Gửi giáo viên chính duyệt</button>
    </>}
    <button className="button" onClick={()=>setPreview(true)}>Xem trước</button>
    {!approval&&draft.questions.length>0&&<button className="button" onClick={()=>setExportOpen(true)}>Xuất PDF LaTeX</button>}
    {draft.status==='PUBLISHED'&&!approval&&<button className="button primary" disabled={busy} onClick={()=>void run(()=>adapter.assessment.newVersion(t),'Đã tạo bản nháp phiên bản mới.')}>+ Tạo phiên bản mới</button>}
    {!approval&&<Link className="button" href={`/teacher/classes/${draft.classId}/assessments/${draft.assessmentId}/review`}>Trang thẩm định</Link>}
   </div>
  </header>
  <div className="notice">Mỗi lượt làm gắn một phiên bản đề bất biến. Phiên bản mới chỉ áp dụng cho các lượt tiếp theo; không tự chấm lại bài đã nộp.</div>
  <ErrorNotice message={error}/>{notice&&<p className="notice" role="status">{notice}</p>}{draft.rejectionReason&&<p className="notice warning">Yêu cầu chỉnh sửa: {draft.rejectionReason}</p>}
  <div className="as-editor-grid">
   <section className="card as-panel">
    <h2>Cấu hình bài kiểm tra</h2>
    <fieldset disabled={!editable||busy} className="as-fields">
     <div className="as-field-group">
      <h3>Thông tin cơ bản</h3>
      <label>Tên bài kiểm tra *<input value={draft.settings.title} placeholder="Ví dụ: Kiểm tra 45 phút Chương 1" onChange={e=>setDraft(d=>({...d,settings:{...d.settings,title:e.target.value}}))}/></label>
      <div className="as-fields-pair">
       <label>Mã đề *<input value={draft.settings.code} placeholder="VD: TOAN10-K1" onChange={e=>setDraft(d=>({...d,settings:{...d.settings,code:e.target.value}}))}/></label>
       <label>Chuyên đề<input value={draft.settings.topic??''} placeholder="Tùy chọn" onChange={e=>setDraft(d=>({...d,settings:{...d.settings,topic:e.target.value}}))}/></label>
      </div>
     </div>
     <div className="as-field-group">
      <h3>Lịch mở & công bố</h3>
      {[['opensAt','Thời điểm mở đề *'],['closesAt','Thời điểm đóng đề *'],['resultsAt','Dự kiến công bố kết quả *']].map(([field,label])=><label key={field}>{label}<input type="datetime-local" value={localTime(draft.settings[field as 'opensAt'])} onChange={e=>setDraft(d=>({...d,settings:{...d.settings,[field]:utcTime(e.target.value)}}))}/></label>)}
     </div>
     <div className="as-field-group">
      <h3>Chính sách thi</h3>
      <div className="as-fields-pair">
       <label>Thời lượng (phút) *<input type="number" min="1" value={draft.settings.durationMinutes} onChange={e=>setDraft(d=>({...d,settings:{...d.settings,durationMinutes:Number(e.target.value)}}))}/></label>
       <label>Số lượt tối đa *<input type="number" min="1" value={draft.settings.maxAttempts} onChange={e=>setDraft(d=>({...d,settings:{...d.settings,maxAttempts:Number(e.target.value)}}))}/></label>
      </div>
      <label>Chính sách tính điểm<select value={draft.settings.gradingPolicy} onChange={e=>setDraft(d=>({...d,settings:{...d.settings,gradingPolicy:e.target.value as AssessmentSettings['gradingPolicy']}}))}><option value="BEST">Điểm cao nhất</option><option value="LATEST">Lượt mới nhất</option><option value="AVERAGE">Điểm trung bình</option></select></label>
     </div>
    </fieldset>
    {settingsErrors.length>0&&<ul className="as-validation-list" aria-label="Lỗi cấu hình">{settingsErrors.map(item=><li key={item}>{item}</li>)}</ul>}
    <p className="muted">{dirty?'Có thay đổi chưa lưu':'Đã lưu đúng nội dung hiện tại'}</p>
   </section>
   <section className="card as-panel as-editor-question">
    <div className="as-heading"><h2>{approval?'Nội dung thẩm định':'Biên soạn câu hỏi'}</h2>{editable&&<button className="button ai" disabled={busy} onClick={()=>setAiOpen(true)}>✧ Gợi ý AI từ tài liệu</button>}</div>
    {q?<>
     <label>Câu đang xem<select value={selected} onChange={e=>setSelected(Number(e.target.value))}>{draft.questions.map((x,i)=><option value={i} key={x.id}>Câu {i+1} · {typeName[x.type]} · {x.reviewed?'Đã duyệt':'Chưa duyệt'}</option>)}</select></label>
     {approval?<><MathText as="h3" className="as-preline" text={q.prompt}/><QuestionBlocks blocks={q.blocks} options={'options' in q ? choiceOptionRefs(q.options) : undefined}/><QuestionSolution question={q}/></>:<QuestionEditor classId={draft.classId} question={q} onChange={updateQuestion} disabled={!editable||busy}/>}
     {questionError&&<p className="notice warning">{questionError}</p>}
     <p>{q.reviewed?'Đã duyệt nội dung đã lưu':'Cần giáo viên duyệt nội dung hiện tại'}</p>
     {q.source&&<QuestionEvidenceBox
      title={q.source.title}
      version={q.source.version}
      locator={q.source.locator}
      pageNumber={q.source.pageNumber}
      quotes={q.source.quotes}
      accessScope={q.source.accessScope}
      onPreview={(page,highlightQuote)=>setSourcePreview({classId:draft.classId,documentId:q.source!.documentId,version:q.source!.version,page,accessScope:q.source!.accessScope,highlightQuote})}
     />}
     {editable&&<div className="as-actions">
      <button className="button primary" disabled={busy||Boolean(questionError)||settingsErrors.length>0} title={questionError??settingsErrors[0]} onClick={review}>Lưu và duyệt câu {selected+1}</button>
      <button className="button" disabled={busy||selected===0} onClick={()=>{setDraft(d=>{const qs=[...d.questions];[qs[selected-1],qs[selected]]=[qs[selected],qs[selected-1]];return {...d,questions:qs};});setSelected(n=>n-1);}}>Đưa lên</button>
      <button className="button" disabled={busy||selected===draft.questions.length-1} onClick={()=>{setDraft(d=>{const qs=[...d.questions];[qs[selected+1],qs[selected]]=[qs[selected],qs[selected+1]];return {...d,questions:qs};});setSelected(n=>n+1);}}>Đưa xuống</button>
      <button className="button" disabled={busy} onClick={()=>{const cloned=cloneAssessmentQuestion(q);setDraft(d=>{const qs=[...d.questions];qs.splice(selected+1,0,cloned);return {...d,questions:qs};});setSelected(selected+1);}}>Nhân bản</button>
      <button className="button" disabled={busy} onClick={()=>{setDraft(d=>({...d,questions:d.questions.filter((_,i)=>i!==selected)}));setSelected(n=>Math.max(0,n-1));}}>Xóa câu hỏi</button>
     </div>}
    </>:<p>Chưa có câu hỏi. Chọn dạng bên dưới hoặc dùng AI để bắt đầu soạn đề.</p>}
    {editable&&<div className="as-add-question"><p>Thêm nhanh câu hỏi:</p><div className="as-quick-add">{(Object.entries(typeName) as [AssessmentType,string][]).map(([type,label])=><button key={type} type="button" className="button small" disabled={busy} onClick={()=>addQuestion(type)}>+ {label}</button>)}</div></div>}
   </section>
   <aside className="card as-panel">
    <h2>Cấu trúc đề</h2>
    <p>{draft.questions.filter(item=>item.reviewed).length}/{draft.questions.length} câu đã duyệt · {draft.questions.reduce((sum,item)=>sum+item.points,0)} điểm</p>
    <nav className="as-question-grid" aria-label="Các câu trong đề">{draft.questions.map((item,i)=><button key={item.id} className={item.reviewed?'saved':'pending'} aria-current={i===selected?'step':undefined} onClick={()=>setSelected(i)}>{i+1}</button>)}</nav>
    {editable&&approvableQuestions.length>0&&<button className="button small primary" disabled={busy||settingsErrors.length>0} title={settingsErrors[0]} onClick={reviewAllValid}>Duyệt tất cả câu hợp lệ ({approvableQuestions.length})</button>}
    {editable&&flaggedUnreviewedCount>0&&<p className="notice warning">Có {flaggedUnreviewedCount} câu AI gắn cờ cần giáo viên rà soát riêng — không nằm trong nút duyệt nhanh.</p>}
    <p>Người đề xuất: {draft.authorName || 'Giáo viên phụ trách'}</p>
    <p>{draft.canApprove?'Vai trò hiện tại: Giáo viên chính':'Vai trò hiện tại: Giáo viên phối hợp'}</p>
    {approval&&<>
     <label>Ý kiến thẩm định <span className="muted">(bắt buộc nếu yêu cầu chỉnh sửa)</span><textarea value={reason} onChange={e=>setReason(e.target.value)} rows={4} placeholder="Ghi nhận xét hoặc lý do (tùy chọn khi phê duyệt)…"/></label>
     <div className="as-actions">
      <button className="button" disabled={busy||!draft.canApprove||draft.status!=='PENDING_APPROVAL'||!reason.trim()} onClick={()=>setDecision('REJECT')}>Yêu cầu chỉnh sửa</button>
      <button className="button primary" disabled={busy||!draft.canApprove||draft.status!=='PENDING_APPROVAL'} onClick={()=>setDecision('APPROVE')}>Phê duyệt công bố</button>
     </div>
     {!draft.canApprove&&<p>Chỉ giáo viên chính hiện tại được quyết định công bố.</p>}
    </>}
   </aside>
  </div>
<Dialog open={preview} onClose={()=>setPreview(false)} title="Xem trước nội dung hiện tại" className="as-wide-dialog"><h3>{draft.settings.title}</h3><p>Phiên bản {draft.versionNumber} · {dirty?'Có thay đổi chưa lưu':'Đúng bản lưu hiện tại'}</p>{draft.questions.map((item,i)=><section className="as-preview-question" key={item.id}><h3>Câu {i+1} · {item.points} điểm</h3><MathText as="h4" className="as-preline" text={item.prompt}/><QuestionBlocks blocks={item.blocks} options={'options' in item ? choiceOptionRefs(item.options) : undefined}/><QuestionSolution question={item}/></section>)}</Dialog>
<Dialog open={!!decision} onClose={()=>setDecision(null)} title={decision==='APPROVE'?'Phê duyệt công bố phiên bản đề?':'Trả lại bản nháp?'} busy={busy}><p>{reason || 'Không ghi chú thêm.'}</p><p>Quyết định áp dụng đúng bản lưu {saved.revision}. Những lượt đã được giao tiếp tục dùng phiên bản cũ.</p><div className="as-actions"><button className="button" disabled={busy} onClick={()=>setDecision(null)}>Hủy</button><button className="button primary" disabled={busy} onClick={decide}>Xác nhận quyết định</button></div></Dialog>
<Dialog open={aiOpen} onClose={()=>{if(!confirmAiDiscard())return;setAiOpen(false);setSuggestions([]);setInstructions('');setAiShortages([]);setRegenDraftId(null);}} title="Gợi ý câu hỏi từ tài liệu" busy={busy} className="as-wide-dialog">
 <label>Tài liệu và phiên bản
  <select value={aiSource} onChange={e=>{setAiSource(e.target.value);setAiShortages([]);setRegenDraftId(null);}}>
   <option value="">Chọn tài liệu</option>
   {classSources.length>0&&<optgroup label="Tài liệu đã chia sẻ với lớp">{classSources.map(s=><option value={`${s.documentId}@${s.version}`} key={`${s.documentId}:${s.version}`}>{s.title} · Phiên bản {s.version}</option>)}</optgroup>}
   {librarySources.length>0&&<optgroup label="Thư viện cá nhân (học sinh không thấy)">{librarySources.map(s=><option value={`${s.documentId}@${s.version}`} key={`${s.documentId}:${s.version}`}>{s.title} · Phiên bản {s.version}</option>)}</optgroup>}
  </select>
 </label>
 {selectedAiSource&&<div className="as-actions">
  <button type="button" className="button small" onClick={()=>setSourcePreview({classId:draft.classId,documentId:selectedAiSource.documentId,version:selectedAiSource.version,accessScope:selectedAiSource.accessScope})}>Đọc nguồn đã chọn</button>
 </div>}
 {selectedAiSource?.accessScope==='TEACHER_LIBRARY'&&<p className="notice">Tài liệu thuộc Thư viện cá nhân của bạn; học sinh sẽ không thấy tên hay tệp gốc của tài liệu này.</p>}
 <div className="as-fields-pair">
  <label>Dạng câu hỏi<select value={aiType} onChange={e=>setAiType(e.target.value as AssessmentType)}>{Object.entries(typeName).map(([id,label])=><option value={id} key={id} disabled={!quizContentAllows(aiContent,id as AssessmentType)}>{label}</option>)}</select></label>
  <label>Số lượng gợi ý (1–10)<input type="number" min={1} max={10} value={aiCount} onChange={e=>setAiCount(Math.min(10,Math.max(1,Number(e.target.value)||1)))}/></label>
 </div>
 <div className="as-fields-pair">
  <label>Nội dung câu hỏi<select value={aiContent} onChange={e=>{const content=e.target.value as QuizContent;setAiContent(content);if(!quizContentAllows(content,aiType))setAiType('short_answer');}}>{(Object.keys(QUIZ_CONTENT_LABELS) as QuizContent[]).map(content=><option value={content} key={content}>{QUIZ_CONTENT_LABELS[content]}</option>)}</select></label>
  <label>Mức độ<select value={aiLevel} onChange={e=>setAiLevel(e.target.value as 'auto'|QuizLevel)}><option value="auto">Tự động phân bổ</option>{(Object.keys(QUIZ_LEVEL_LABELS) as QuizLevel[]).map(lvl=><option value={lvl} key={lvl}>{QUIZ_LEVEL_LABELS[lvl]}</option>)}</select></label>
 </div>
 {aiSections.length>0&&<label>Chương / Mục (tuỳ chọn)<select value={aiSectionKey} onChange={e=>setAiSectionKey(e.target.value)}><option value="">Toàn bộ tài liệu</option>{aiSections.map(section=>{const key=JSON.stringify(section.sectionPath);const units=aiContent==='exercise'?section.exerciseUnits:aiContent==='theory'?section.theoryUnits:section.theoryUnits+section.exerciseUnits;return <option key={key} value={key}>{section.label}{units>0?` (${units} đoạn)`:''}</option>;})}</select></label>}
 {aiContent!=='theory'&&<p className="notice">AI viết bài mới cùng dạng với bài tập trong sách (đổi số liệu) và tự kiểm tra đáp án bằng phép tính. Chỉ hỗ trợ Một đáp án và Trả lời ngắn; hãy kiểm tra kỹ trước khi duyệt.</p>}
 {adapter.source==='mock'
  ?<label>Yêu cầu tạo câu hỏi<textarea rows={3} value={instructions} onChange={e=>setInstructions(e.target.value)}/></label>
  :<label>Trọng tâm cần chú ý (tuỳ chọn)<textarea rows={2} maxLength={300} placeholder="Ví dụ: công thức tính vận tốc, bài 3 về hàm số bậc hai" value={instructions} onChange={e=>setInstructions(e.target.value)}/><small>AI ưu tiên nội dung liên quan trong tài liệu đã chọn; không lấy kiến thức ngoài tài liệu.</small></label>}
 {adapter.source!=='mock'&&<div className="as-ai-checks">
  <label className="as-inline-check"><input type="checkbox" checked={aiExplanations} onChange={e=>setAiExplanations(e.target.checked)}/>Kèm lời giải thích</label>
  <label className="as-inline-check"><input type="checkbox" checked={aiAllowReuse} onChange={e=>setAiAllowReuse(e.target.checked)}/>Khai thác nhiều góc độ nếu bài ngắn</label>
 </div>}
 <p>Gợi ý cần được kiểm tra, chỉnh sửa và giáo viên duyệt trước khi dùng trong đề.</p>
 <ErrorNotice message={error}/>
 <div className="as-actions">
  <button className="button primary" disabled={busy||!selectedAiSource||!quizContentAllows(aiContent,aiType)||(adapter.source==='mock'&&!instructions.trim())} onClick={generate}>{busy?'Đang sinh câu hỏi…':`Tạo ${aiCount} gợi ý`}</button>
  {aiProgress&&<button className="button" type="button" onClick={()=>aiAbortRef.current?.abort()}>Hủy sinh</button>}
  {suggestions.length>1&&<button className="button" disabled={busy} onClick={()=>{const added=suggestions.map(s=>({...s,reviewed:false}));setDraft(d=>({...d,questions:[...d.questions,...added]}));setSelected(draft.questions.length);setSuggestions([]);setAiOpen(false);}}>Thêm tất cả vào bản nháp ({suggestions.length})</button>}
 </div>
 {aiProgress&&<p className="as-ai-progress muted" role="status">{quizStageLabel(aiProgress)}</p>}
 {aiShortages.length>0&&<p className="notice warning">{summarizeQuizShortages(aiShortages)}</p>}
 {suggestions.map((s,i)=>{
  const meta=s.aiMeta;
  const statusText=meta?.status==='ACCEPTED'||meta?.status==='EDITED_ACCEPTED'
   ?'Giáo viên đã duyệt':meta?.status==='PASSED'?'Đạt kiểm tra tự động (chờ GV duyệt)':meta?.status==='FLAGGED'?'Cần kiểm tra kỹ':'Chờ giáo viên rà soát';
  return <section className="as-preview-question" key={s.id}>
   {meta&&<div className="as-ai-badges">
    <span className={`as-status ${meta.status==='PASSED'?'ok':meta.status==='FLAGGED'?'warn':''}`}>{statusText}</span>
    <span className="as-status">{QUIZ_LEVEL_LABELS[meta.level]}</span>
    {meta.source==='exercise'&&<span className="as-status">Biến thể bài tập</span>}
    {meta.regenerations>0&&<span className="as-status">Sinh lại lần {meta.regenerations}</span>}
    {meta.flags.map(flag=><span key={flag} className="as-status warn">{QUIZ_FLAG_LABELS[flag]??flag}</span>)}
   </div>}
   <QuestionEditor classId={draft.classId} question={s} disabled={busy} onChange={next=>setSuggestions(xs=>xs.map((x,n)=>n===i?next:x))}/>
   {s.source&&<QuestionEvidenceBox
    title={s.source.title}
    version={s.source.version}
    locator={s.source.locator}
    pageNumber={s.source.pageNumber}
    quotes={s.source.quotes}
    accessScope={s.source.accessScope}
    onPreview={(page,highlightQuote)=>setSourcePreview({classId:draft.classId,documentId:s.source!.documentId,version:s.source!.version,page,accessScope:s.source!.accessScope,highlightQuote})}
   />}
   {regenDraftId===s.id&&<div className="as-ai-regen-box">
    <input type="text" maxLength={300} placeholder="Ghi chú sửa (tuỳ chọn), vd: đổi số liệu dễ hơn" value={regenInstruction} onChange={e=>setRegenInstruction(e.target.value)}/>
    <div className="as-actions">
     <button className="button small primary" type="button" disabled={busy} onClick={()=>void regenerateSuggestion(s)}>Tạo lại câu này</button>
     <button className="button small" type="button" disabled={busy} onClick={()=>{setRegenDraftId(null);setRegenInstruction('');}}>Đóng</button>
    </div>
   </div>}
   <div className="as-actions">
    <button className="button" disabled={busy} onClick={()=>setSuggestions(xs=>xs.filter(x=>x.id!==s.id))}>Bỏ gợi ý</button>
    {adapter.assessment.regenerateQuestion&&meta&&<button className="button" type="button" disabled={busy} onClick={()=>{setRegenDraftId(prev=>prev===s.id?null:s.id);setRegenInstruction('');}}>Sinh lại câu này</button>}
    <button className="button primary" disabled={busy} onClick={()=>{setDraft(d=>({...d,questions:[...d.questions,{...s,reviewed:false}]}));setSelected(draft.questions.length);setSuggestions(xs=>xs.filter(x=>x.id!==s.id));if(suggestions.length<=1)setAiOpen(false);}}>Thêm vào bản nháp để thẩm định</button>
   </div>
  </section>;
 })}
</Dialog>
<ClassSourcePreviewDialog request={sourcePreview} onClose={()=>setSourcePreview(null)}/>
<Dialog open={exportOpen} onClose={()=>setExportOpen(false)} title="Xuất đề PDF & Mã nguồn LaTeX" className="as-wide-dialog">
 <ExamPdfExportPanel
  classId={draft.classId}
  activityId={draft.assessmentId}
  versionId={draft.versionId}
  questionsForLint={draft.questions.map(item=>({id:item.id,type:item.type,prompt:item.prompt,explanation:item.explanation,rubric:item.rubric,blocks:encodeQuestionBlocks(item.blocks??[]),options:'options'in item?item.options:[],statements:'statements'in item?item.statements:[]}))}
  defaultHeader={{examName:draft.settings.title,subjectName:draft.settings.topic,durationMinutes:draft.settings.durationMinutes}}
  disabled={editable&&(dirty||draft.questions.some(item=>!item.reviewed))}
  disabledReason={dirty?'Lưu các thay đổi trong bản nháp trước khi xuất PDF.':editable&&draft.questions.some(item=>!item.reviewed)?'Hãy rà soát và duyệt tất cả câu hỏi trước khi xuất PDF (Quy tắc D1).':undefined}
 />
</Dialog>
</>;
}
function QuestionSolution({question:q}:{question:AssessmentQuestion}){return <>{(q.type==='single_choice'||q.type==='multiple_choice')&&<ul>{q.options.map((o,optionIndex)=><li key={o.id}>{String.fromCharCode(65+optionIndex)}. <MathText text={o.text}/> {q.type==='single_choice'?q.key===o.id?'✓':'':Array.isArray(q.key)&&q.key.includes(o.id)?'✓':''}</li>)}</ul>}{q.type==='true_false'&&<ul>{q.statements.map(s=><li key={s.id}><MathText text={s.text}/> — {(q.key as Record<string,boolean>)[s.id]?'Đúng':'Sai'}</li>)}</ul>}{q.type==='short_answer'&&<p>Đáp án đối chiếu: {q.manualGradingRequired&&!String(q.key||'').trim()?'Chấm thủ công':String(q.key)}</p>}{q.type==='short_essay'&&<p>Tự luận ngắn (giáo viên chấm thủ công){(q.modelAnswer||q.key)?` — Đáp án mẫu: ${String(q.modelAnswer||q.key)}`:''}</p>}<MathText as="p" className="as-preline" text={q.explanation}/><p className="as-preline">Hướng dẫn chấm (chỉ giáo viên xem): <MathText text={q.rubric}/></p></>;}
function QuestionEditor({classId,question:q,onChange,disabled}:{classId:string;question:AssessmentQuestion;onChange(q:AssessmentQuestion):void;disabled:boolean}){
 const [acceptedText,setAcceptedText]=useState(()=>q.acceptedAnswers?.join(', ')??'');
 useEffect(()=>{setAcceptedText(q.acceptedAnswers?.join(', ')??'');},[q.id,q.type]);
 return <fieldset className="as-fields" disabled={disabled}>
  <div className="as-fields-pair">
   <label>Dạng câu hỏi<select value={q.type} onChange={e=>onChange({...blankQuestion(e.target.value as AssessmentType,q.id),prompt:q.prompt,points:q.points,blocks:q.blocks})}>{Object.entries(typeName).map(([id,label])=><option value={id} key={id}>{label}</option>)}</select></label>
   <label>Điểm *<input type="number" min="0.01" step="0.25" value={q.points} onChange={e=>onChange({...q,points:Number(e.target.value)})}/></label>
  </div>
  <label>Nội dung câu hỏi *<textarea rows={4} value={q.prompt} onChange={e=>onChange({...q,prompt:e.target.value})}/></label>{hasMath(q.prompt)&&<MathText as="div" className="math-preview as-preline" text={q.prompt}/>}<VisualBlockEditor classId={classId} blocks={q.blocks} onChange={blocks=>onChange({...q,blocks})} disabled={disabled} maxBlocks={10} options={'options' in q ? choiceOptionRefs(q.options) : undefined}/>
  {(q.type==='single_choice'||q.type==='multiple_choice')&&<>
   <p>Chọn đáp án đúng và nhập nội dung phương án (tối thiểu 2 phương án).</p>
   {q.options.map((o,optionIndex)=><div className="as-option-editor" key={o.id}><label><input type={q.type==='single_choice'?'radio':'checkbox'} name={`key-${q.id}`} checked={q.type==='single_choice'?q.key===o.id:Array.isArray(q.key)&&q.key.includes(o.id)} onChange={()=>onChange({...q,key:q.type==='single_choice'?o.id:Array.isArray(q.key)?q.key.includes(o.id)?q.key.filter(x=>x!==o.id):[...q.key,o.id]:[o.id]})}/>{String.fromCharCode(65+optionIndex)}</label><input aria-label={`Phương án ${o.id}`} value={o.text} placeholder={`Nội dung phương án ${String.fromCharCode(65+optionIndex)}`} onChange={e=>onChange({...q,options:q.options.map(x=>x.id===o.id?{...x,text:e.target.value}:x)})}/><button type="button" className="button" disabled={q.options.length<=2} aria-label={`Xóa phương án ${o.id}`} onClick={()=>onChange({...q,options:q.options.filter(x=>x.id!==o.id),key:q.type==='single_choice'?q.key===o.id?'':q.key:Array.isArray(q.key)?q.key.filter(x=>x!==o.id):[]})}>×</button></div>)}
   <div className="as-actions">
    <button type="button" className="button small" onClick={()=>{const id=crypto.randomUUID();onChange({...q,options:[...q.options,{id,text:''}]});}}>+ Thêm phương án</button>
    <button type="button" className="button small" onClick={()=>onChange({...q,options:shuffleOptions(q.options)})}>Đảo thứ tự phương án</button>
   </div>
  </>}
  {q.type==='true_false'&&<>
   {q.statements.map(s=><div className="as-statement-editor" key={s.id}><label>Nội dung ý<input value={s.text} placeholder="Nội dung mệnh đề" onChange={e=>onChange({...q,statements:q.statements.map(x=>x.id===s.id?{...x,text:e.target.value}:x)})}/></label><label>Đáp án<select value={typeof q.key==='object'&&!Array.isArray(q.key)&&typeof q.key[s.id]==='boolean'?String(q.key[s.id]):''} onChange={e=>onChange({...q,key:{...(typeof q.key==='object'&&!Array.isArray(q.key)?q.key:{}),[s.id]:e.target.value==='true'}})}><option value="" disabled>Chọn đáp án</option><option value="true">Đúng</option><option value="false">Sai</option></select></label><button type="button" className="button small" disabled={q.statements.length<=1} onClick={()=>onChange({...q,statements:q.statements.filter(x=>x.id!==s.id),key:Object.fromEntries(Object.entries(typeof q.key==='object'&&!Array.isArray(q.key)?q.key:{}).filter(([id])=>id!==s.id))})}>Xóa ý</button></div>)}
   <div className="as-actions">
    <button type="button" className="button small" disabled={q.statements.length>=4} onClick={()=>onChange({...q,statements:[...q.statements,{id:crypto.randomUUID(),text:''}]})}>+ Thêm ý đúng/sai</button>
    {q.statements.length>=4&&<span className="muted">Tối đa 4 ý Đúng/Sai</span>}
   </div>
  </>}
  {q.type==='short_answer'&&<div className="as-short-answer">
   <label className="as-inline-check"><input type="checkbox" checked={Boolean(q.manualGradingRequired)} onChange={e=>onChange({...q,manualGradingRequired:e.target.checked})}/>Chấm thủ công (không tự động so khớp đáp án)</label>
   <label>{q.manualGradingRequired?'Đáp án gợi ý (không bắt buộc)':'Đáp án đối chiếu *'}<input value={typeof q.key==='string'?q.key:''} placeholder={q.manualGradingRequired?'Gợi ý đáp án (tùy chọn)':'Nhập đáp án chính xác'} onChange={e=>onChange({...q,key:e.target.value})}/></label>
   <label>Đáp án tương đương (phân tách bằng dấu phẩy, tối đa 5)<input value={acceptedText} placeholder="Ví dụ: 1/2, 0.50" onChange={e=>{const val=e.target.value;setAcceptedText(val);onChange({...q,acceptedAnswers:val.split(',').map(v=>v.trim()).filter(Boolean).slice(0,5)});}}/></label>
  </div>}
  {q.type==='short_essay'&&<div className="as-short-answer">
   <p className="muted">Câu tự luận ngắn luôn do giáo viên chấm thủ công (Quy tắc D4).</p>
   <label>Đáp án mẫu cho học sinh tự đối chiếu sau khi công bố (tùy chọn)<textarea rows={2} value={typeof q.modelAnswer==='string'?q.modelAnswer:(typeof q.key==='string'?q.key:'')} placeholder="Gợi ý câu trả lời mẫu hiển thị khi công bố kết quả (tùy chọn)" onChange={e=>onChange({...q,manualGradingRequired:true,modelAnswer:e.target.value,key:e.target.value})}/></label>
  </div>}
  <label>Giải thích<textarea rows={3} value={q.explanation} onChange={e=>onChange({...q,explanation:e.target.value})}/></label>{hasMath(q.explanation)&&<MathText as="div" className="math-preview as-preline" text={q.explanation}/>}
  <label>Hướng dẫn chấm / rubric (chỉ giáo viên xem — không hiển thị cho học sinh)<textarea rows={3} value={q.rubric} onChange={e=>onChange({...q,rubric:e.target.value})}/></label>
 </fieldset>;
}
function GradingView({model:initial}:{model:AssessmentGrading}){
 const {user}=useSession();
 const [model,setModel]=useState(initial);
 const key=`${user?.id}:official-grading:${initial.classId}:${initial.assessmentId}:${initial.attemptId}:${initial.gradeVersion}`;
 const baselineScores=model.pendingProposal?.scores??Object.fromEntries(model.questions.map(q=>[q.question.id,q.score??0]));
 const baselineFeedback=model.pendingProposal?.feedback??model.effectiveGrade?.feedback??'';
 const [scores,setScores]=useVolatileDraft<Record<string,number>>(`${key}:scores`,baselineScores);
 const [feedback,setFeedback]=useVolatileDraft(`${key}:feedback`,baselineFeedback);
 const [reason,setReason]=useVolatileDraft(`${key}:reason`,'');
 const [busy,setBusy]=useState(false);const [error,setError]=useState<string|null>(null);const [confirm,setConfirm]=useState(false);const [hint,setHint]=useState<string|null>(null);
 const dirty=JSON.stringify(Object.entries(scores).sort())!==JSON.stringify(Object.entries(baselineScores).sort())||feedback!==baselineFeedback||Boolean(reason.trim());
 useUnsavedChanges(dirty);
 const t={classId:model.classId,assessmentId:model.assessmentId,attemptId:model.attemptId};
 const gradeAttempt=adapter.assessment.gradeAttempt;
 const initialGrading=model.released===false&&gradeAttempt!==undefined;
 const manualQuestions=model.questions.filter(item=>item.canGrade);
 const canEdit=(item:AssessmentGrading['questions'][number])=>initialGrading
   ? item.canGrade===true
   : (item.question.type==='short_answer'||item.question.type==='short_essay')&&!model.pendingProposal;
 function adoptGrade(next:AssessmentGrading){setModel(next);setScores(next.pendingProposal?.scores??Object.fromEntries(next.questions.map(q=>[q.question.id,q.score??0])));setFeedback(next.pendingProposal?.feedback??next.effectiveGrade?.feedback??'');setReason('');}

 async function saveGrade(){
  setBusy(true);setError(null);
  try {
   const input={...t,expectedGradeVersion:model.gradeVersion,feedback};
   const next=initialGrading
     ? await gradeAttempt({...input,scores:Object.fromEntries(manualQuestions.map(({question})=>[question.id,scores[question.id]??0]))})
     : await adapter.assessment.proposeGrade({...input,scores,reason});
   adoptGrade(next);
  } catch(e){setError(message(e));}finally{setBusy(false);}
 }
 async function approve(){if(!model.pendingProposal)return;setBusy(true);setError(null);try{const next=await adapter.assessment.approveGrade({...t,proposalId:model.pendingProposal.id,reason});adoptGrade(next);setConfirm(false);}catch(e){setError(message(e));}finally{setBusy(false);}}
 return <><Back classId={model.classId} teacher/><header className="as-heading"><div><h1>Chấm câu chủ quan</h1><h2>{model.title}</h2><p>{model.studentName} · Phiên bản đề {model.versionNumber}</p></div><p>Điểm đang có hiệu lực: <b>{model.effectiveGrade?`${model.effectiveGrade.score}/${model.effectiveGrade.maxScore??10}`:'Chưa công bố'}</b></p></header><ErrorNotice message={error}/><div className="as-columns"><section className="as-list">{model.questions.map((item,i)=><article className="card as-panel" key={item.question.id}><h2>Câu {i+1} · {typeName[item.question.type]} · {item.question.points} điểm</h2><MathText as="h3" className="as-preline" text={item.question.prompt}/><QuestionBlocks blocks={item.question.blocks} options={'options' in item.question ? choiceOptionRefs(item.question.options) : undefined}/><AnswerInput question={item.question} answer={item.answer??undefined} disabled onChange={()=>{}}/><details><summary>Đáp án và hướng dẫn chấm</summary><QuestionSolution question={item.question}/></details><label>Điểm câu {i+1}<input type="number" min="0" max={item.maximum??item.question.points} step="0.25" value={scores[item.question.id]??0} disabled={!canEdit(item)||busy} onChange={e=>setScores(s=>({...s,[item.question.id]:Number(e.target.value)}))}/></label>{(item.question.type==='short_answer'||item.question.type==='short_essay')&&<button className="button" onClick={()=>setHint(item.question.rubric)}>Xem hướng dẫn đối soát</button>}</article>)}</section><aside className="card as-panel"><h2>{initialGrading?'Nhận xét & chấm điểm':'Nhận xét & đề xuất điểm'}</h2><p>{initialGrading?'Điểm được ghi nhận trước khi giáo viên chính công bố kết quả.':'Đề xuất chưa thay điểm đang có hiệu lực.'}</p><label>Nhận xét cho học sinh<textarea rows={5} value={feedback} onChange={e=>setFeedback(e.target.value)} disabled={busy}/></label>{!initialGrading&&<label>Lý do đề xuất / phê duyệt<textarea rows={4} value={reason} onChange={e=>setReason(e.target.value)} disabled={busy}/></label>}<button className="button primary" disabled={busy||Boolean(model.pendingProposal)||(initialGrading?manualQuestions.length===0:!reason.trim()||!feedback.trim())} onClick={saveGrade}>{initialGrading?'Lưu điểm câu chủ quan':'Lưu đề xuất điểm'}</button>{model.pendingProposal&&<section className="notice warning"><h3>Đề xuất chờ duyệt</h3><p>{model.pendingProposal.proposedBy}</p><p>{model.pendingProposal.feedback}</p><p>{model.pendingProposal.reason}</p><p>Tổng điểm thô: {Object.values(model.pendingProposal.scores).reduce((a,b)=>a+b,0)}</p><button className="button primary" disabled={busy||!model.canApprove||!reason.trim()} onClick={()=>setConfirm(true)}>Phê duyệt điều chỉnh điểm</button>{!model.canApprove&&<p>Chờ giáo viên chính hiện tại phê duyệt.</p>}</section>}<h3>Lịch sử hiệu lực</h3><p>Phiên bản điểm {model.gradeVersion}</p>{(model.gradeHistory??(model.effectiveGrade?[model.effectiveGrade]:[])).slice().reverse().map(grade=><article className="as-history" key={grade.version}><b>{grade.score}/{grade.maxScore??10}</b><p>{dt(grade.at)} · {grade.approvedBy}</p><p>{grade.feedback}</p><p>{grade.reason}</p></article>)}</aside></div><Dialog open={confirm} onClose={()=>setConfirm(false)} title="Phê duyệt điều chỉnh điểm?" busy={busy}><p>{model.studentName} · {model.title}</p><p>{reason}</p><p>Quyết định được ghi nhận vào lịch sử điểm. Học sinh sẽ thấy kết quả đã duyệt.</p><div className="as-actions"><button className="button" disabled={busy} onClick={()=>setConfirm(false)}>Hủy</button><button className="button primary" disabled={busy} onClick={approve}>Xác nhận công bố</button></div></Dialog><Dialog open={!!hint} onClose={()=>setHint(null)} title="Hướng dẫn đối soát câu chủ quan"><MathText as="p" className="as-preline" text={hint}/><p>Hướng dẫn hỗ trợ việc chấm; giáo viên rà soát bài làm và xác định điểm chính thức.</p></Dialog>
</>;
}
export {AssessmentFeature as Feature};
