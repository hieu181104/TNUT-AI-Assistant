import { Check, CheckCheck, CircleAlert, ExternalLink, FileCheck, GitCompareArrows, Inbox, RefreshCcw, ShieldCheck, X } from 'lucide-react';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { approveIngest, approveVersion, getReviewCase, getWebReviewSummary, listReviewCases, markReviewCase } from '../../api/admin';
import { Badge, Button, EmptyState, GlassCard, Input, LoadingState, SectionHeader, Select, TextArea } from '../../components/UI';
import { useToast } from '../../hooks/useToast';
import { errorMessage } from '../../lib/error';
import { formatDateTime, truncate } from '../../lib/format';
import type { ReviewCase, WebReviewSummary } from '../../types';
import ApprovalActivityPanel from '../../components/ApprovalActivityPanel';

const CAP=200; // Exact backend maximum for GET /admin/web-review/cases.
const emptyFlags = {original:false,privacy:false,official:false,compared:false,required:false};
export default function WebReviewPage() {
  const [summary,setSummary] = useState<WebReviewSummary|null>(null);
  const [cases,setCases] = useState<ReviewCase[]>([]);
  const [status,setStatus] = useState('pending');
  const [query,setQuery] = useState('');
  const [selected,setSelected] = useState<ReviewCase|null>(null);
  const [details,setDetails] = useState<Awaited<ReturnType<typeof getReviewCase>>|null>(null);
  const [note,setNote] = useState('');
  const [flags,setFlags] = useState(emptyFlags);
  const [busy,setBusy] = useState(false);
  const [loading,setLoading] = useState(true);
  const [action,setAction] = useState<'ingest'|'version'|null>(null);
  const {push} = useToast();
  const load=useCallback(async()=>{
    setLoading(true);
    try {
      const [s,c]=await Promise.all([getWebReviewSummary(),listReviewCases(status,CAP)]);
      setSummary(s);setCases(c.items);
    } catch(error) {push({kind:'error',title:'Không tải được Review Inbox',message:errorMessage(error)});}
    finally {setLoading(false);}
  },[status,push]);
  useEffect(()=>{void load();},[load]);
  const filtered=useMemo(()=>cases.filter(item=>[item.file_name,item.article_url,item.source,item.detection_kind].some(x=>String(x||'').toLowerCase().includes(query.toLowerCase()))),[cases,query]);
  async function selectCase(item:ReviewCase){
    setSelected(item);setFlags(emptyFlags);setNote('');setAction(null);setDetails(null);
    try {setDetails(await getReviewCase(item.case_id));}
    catch(error) {push({kind:'error',title:'Không tải được chi tiết case',message:errorMessage(error)});}
  }
  async function mark(state:'pending'|'reviewed'|'dismissed'){
    if(!selected)return;
    setBusy(true);
    try {await markReviewCase(selected.case_id,state,note);push({kind:'success',title:'Đã cập nhật hồ sơ'});await load();setSelected(null);setDetails(null);}
    catch(error){push({kind:'error',title:'Không đổi được trạng thái',message:errorMessage(error)});}finally{setBusy(false);}
  }
  async function confirmAction(){
    if(!selected||!action)return;
    if(!(flags.original&&flags.privacy&&flags.official) || (action==='version'&&!(flags.compared&&flags.required))||note.trim().length<15){
      push({kind:'error',title:'Chưa đủ xác nhận',message:'Hãy kiểm tra tài liệu và ghi chú tối thiểu 15 ký tự.'});return;
    }
    setBusy(true);
    try {
      const payload={confirmed_checked_original:flags.original,confirmed_no_personal_data:flags.privacy,confirmed_official_source:flags.official,reviewer_note:note.trim()};
      if(action==='ingest') await approveIngest(selected.case_id,payload);
      else await approveVersion(selected.case_id,{...payload,confirmed_compared_previous_version:flags.compared,confirmed_version_change_required:flags.required});
      push({kind:'success',title:action==='ingest'?'Đã duyệt nhập INACTIVE':'Đã duyệt phiên bản mới'});setAction(null);setSelected(null);setDetails(null);await load();
    }catch(error){push({kind:'error',title:'Phê duyệt thất bại',message:errorMessage(error)});}finally{setBusy(false);}
  }
  const caseData=details?.case??selected;
  const eligible=!!caseData&&!details?.approval&&!details?.version_approval&&caseData.review_status!=='dismissed';
  const canApproveIngest=eligible&&caseData?.detection_kind==='new_unregistered';
  const canApproveVersion=eligible&&caseData?.detection_kind==='changed_requires_review';
  return <div className="page-stack">
    <SectionHeader title="Web Review Inbox" subtitle="Kiểm tra tài liệu mới, đối chiếu SHA-256 và phê duyệt theo đúng quy trình." action={<Button className="secondary" onClick={()=>void load()} disabled={loading}><RefreshCcw size={16}/> Làm mới</Button>}/>
    <div className="stat-grid stat-grid--four">
      {[
        { title: 'Đang chờ', value: summary?.review_inbox.pending ?? 0, Icon: Inbox },
        { title: 'Đã xem', value: summary?.review_inbox.reviewed ?? 0, Icon: FileCheck },
        { title: 'Đã duyệt nhập', value: summary?.ingest_approvals.approved ?? 0, Icon: CheckCheck },
        { title: 'Lỗi ingest', value: summary?.ingest_approvals.failed ?? 0, Icon: CircleAlert },
      ].map(({ title, value, Icon }) => (
        <GlassCard className="summary-box" key={title}>
          <Icon size={19} />
          <strong>{value}</strong>
          <span>{title}</span>
        </GlassCard>
      ))}
    </div>
    <div className="documents-layout">
      <GlassCard className="documents-list">
        <div className="field-inline"><Input placeholder="Tìm tên file, nguồn, trạng thái..." value={query} onChange={e=>setQuery(e.target.value)}/><Select aria-label="Trạng thái hồ sơ" value={status} onChange={e=>{setStatus(e.target.value);setSelected(null);setDetails(null);}}><option value="pending">Chờ duyệt</option><option value="reviewed">Đã xem</option><option value="dismissed">Đã bỏ qua</option><option value="resolved">Đã xử lý</option><option value="all">Tất cả</option></Select></div>
        <p className="micro muted">Hiển thị tối đa {CAP} hồ sơ/lần theo giới hạn Backend hiện tại.</p>
        {loading?<LoadingState/>:<div className="list-stack">
          {!filtered.length?<EmptyState title="Không có hồ sơ phù hợp"/>:filtered.map(item=><button key={item.case_id} onClick={()=>void selectCase(item)} className={`doc-item ${selected?.case_id===item.case_id?'active':''}`}>
            <div className="doc-item__top"><strong>{truncate(item.file_name,64)}</strong><Badge>{item.file_kind.toUpperCase()}</Badge></div><div className="doc-item__meta"><span>{item.source}</span><span>{item.detection_kind}</span><span>Đã thấy {item.seen_count} lần</span></div>
          </button>)}
        </div>}
      </GlassCard>
      <GlassCard className="document-detail">
        {!caseData?<EmptyState title="Chọn một hồ sơ kiểm duyệt" description="Đọc nguồn chính thức trước khi xác nhận nhập hay tạo phiên bản."/>:<div className="detail-stack">
          <div className="document-detail__header"><div><span className="eyebrow small">WEB COLLECTOR</span><h3>{caseData.file_name}</h3><p>{caseData.source} · {caseData.detection_kind}</p></div><Badge>{caseData.review_status}</Badge></div>
          <div className="detail-grid compact"><div><span>Định dạng</span><strong>{caseData.file_kind.toUpperCase()}</strong></div><div><span>Lượt phát hiện</span><strong>{caseData.seen_count}</strong></div><div><span>Thấy lần đầu</span><strong>{formatDateTime(caseData.first_seen_utc)}</strong></div><div><span>Gần nhất</span><strong>{formatDateTime(caseData.last_seen_utc)}</strong></div></div>
          <div className="source-links">{caseData.article_url&&<a className="text-link" href={caseData.article_url} target="_blank" rel="noreferrer"><ExternalLink size={15}/> Mở bài viết gốc</a>}{caseData.attachment_url&&<a className="text-link" href={caseData.attachment_url} target="_blank" rel="noreferrer"><ExternalLink size={15}/> Mở nội dung/file</a>}</div>
          <div className="hash-row"><span>SHA-256</span><code>{caseData.sha256||'—'}</code></div>
          {details?.approval||details?.version_approval?<div className="callout success">Hồ sơ đã có quyết định. Không thể duyệt lại cùng trường hợp.</div>:null}
          <label><span>Ghi chú kiểm duyệt (tối thiểu 15 ký tự khi phê duyệt)</span><TextArea rows={3} value={note} onChange={e=>setNote(e.target.value)} placeholder="Ghi rõ nội dung đã đối chiếu, nguồn và lý do..."/></label>
          <div className="row-actions wrap"><Button className="secondary" disabled={busy||!eligible} onClick={()=>void mark('reviewed')}><Check size={16}/> Đánh dấu đã xem</Button><Button className="warning" disabled={busy||!eligible} onClick={()=>void mark('dismissed')}><X size={16}/> Bỏ qua</Button></div>
          <div className="approval-actions"><Button disabled={!canApproveIngest||busy} onClick={()=>{setAction('ingest');setFlags(emptyFlags);}}><ShieldCheck size={16}/> Duyệt nhập</Button><Button className="secondary" disabled={!canApproveVersion||busy} onClick={()=>{setAction('version');setFlags(emptyFlags);}}><GitCompareArrows size={16}/> Duyệt phiên bản</Button></div>
          <p className="muted micro">Approve-ingest chỉ áp dụng `new_unregistered`; approve-version chỉ áp dụng `changed_requires_review`. Cả hai đều nhập INACTIVE, chưa công bố RAG.</p>
        </div>}
      </GlassCard>
    </div>
    <ApprovalActivityPanel/>
    {action&&<div className="modal-backdrop" onClick={()=>setAction(null)}><div className="modal-panel" onClick={e=>e.stopPropagation()}><div className="modal-panel__header"><h3>{action==='version'?'Xác nhận phiên bản mới':'Phê duyệt nhập tài liệu'}</h3><button className="icon-button ghost" onClick={()=>setAction(null)}><X size={18}/></button></div><div className="modal-panel__body"><p className="muted">Hãy tích từng xác nhận sau khi kiểm tra nguồn. Hệ thống không tự đánh dấu thay bạn.</p><div className="check-stack">{([['original','Đã đọc và đối chiếu nội dung gốc'],['privacy','Không chứa dữ liệu cá nhân cần bảo vệ'],['official','Đã xác nhận nguồn website chính thức'],...(action==='version'?[['compared','Đã so sánh phiên bản cũ và mới'],['required','Đã xác nhận cần tạo phiên bản mới']]:[])] as [keyof typeof flags,string][]).map(([key,label])=><label className="check-line" key={key}><input type="checkbox" checked={flags[key]} onChange={e=>setFlags(v=>({...v,[key]:e.target.checked}))}/><span>{label}</span></label>)}</div><p className="muted micro">Reviewer note: {note.trim().length} ký tự</p><div className="row-actions end"><Button className="secondary" onClick={()=>setAction(null)}>Hủy</Button><Button disabled={busy||note.trim().length<15||!(flags.original&&flags.privacy&&flags.official)||(action==='version'&&!(flags.compared&&flags.required))} onClick={()=>void confirmAction()}><CheckCheck size={16}/> Phê duyệt</Button></div></div></div></div>}
  </div>;
}
