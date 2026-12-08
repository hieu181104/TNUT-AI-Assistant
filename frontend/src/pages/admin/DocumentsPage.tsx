import { Archive, ArrowLeft, ArrowRight, BadgeCheck, ExternalLink, FilePlus2, FileText, Pencil, Play, RefreshCw, Save, Search, ShieldCheck, UploadCloud } from 'lucide-react';
import { FormEvent, useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { activateDocument, archiveDocument, createDocument, deactivateDocument, getDocument, listDocuments, patchDocument, queueDocument, uploadDocumentFile, verifyPortalOCR, getReviewedMetadata, saveReviewedMetadata, getMetadataHistory } from '../../api/admin';
import { Modal } from '../../components/Modal';
import { Badge, Button, EmptyState, GlassCard, Input, LoadingState, SectionHeader, Select, ToggleSwitch } from '../../components/UI';
import { useToast } from '../../hooks/useToast';
import { errorMessage } from '../../lib/error';
import { formatDateTime, prettyStatus, truncate } from '../../lib/format';
import type { DocumentItem } from '../../types';
import type { ScopeRulePayload } from '../../api/admin';

const LIMIT = 20;
const initialCreate = { title: '', document_number: '', category: 'manual', source_type: 'pdf', source_url: '', scope_type: 'unknown', version_no: 1 };
const webCategories = new Set(['web_tnut','web_tuyen_sinh']);

type Editable = {
  title: string;
  document_number: string;
  category: string;
  source_url: string;
  issued_at: string;
  effective_from: string;
  effective_to: string;
  scope_type: 'general' | 'specific' | 'unknown';
};
const fromDocument = (d: DocumentItem): Editable => ({
  title: d.title, document_number: d.document_number ?? '', category: d.category,
  source_url: d.source_url ?? '', issued_at: d.issued_at ?? '',
  effective_from: d.effective_from ?? '', effective_to: d.effective_to ?? '', scope_type: d.scope_type,
});
const emptyVerification = { issued_at: '', effective_from: '', effective_to: '' };
const emptyRule = {academic_year:'',cohort:'',major_group:'',description:''};
type RuleForm = typeof emptyRule;
const ruleForApi = (r:RuleForm):ScopeRulePayload => ({academic_year:r.academic_year.trim()||null,cohort:r.cohort.trim()||null,major_group:r.major_group.trim()||null,description:r.description.trim()||null});
const mapRule = (r:ScopeRulePayload):RuleForm => ({academic_year:r.academic_year||'',cohort:r.cohort||'',major_group:r.major_group||'',description:r.description||''});


export default function DocumentsPage() {
  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [offset,setOffset] = useState(0);
  const [loading,setLoading] = useState(true);
  const [query,setQuery] = useState('');
  const [selected,setSelected] = useState<DocumentItem|null>(null);
  const [createOpen,setCreateOpen] = useState(false);
  const [createForm,setCreateForm] = useState(initialCreate);
  const [editOpen,setEditOpen] = useState(false);
  const [edit,setEdit] = useState<Editable | null>(null);
  const [editRules,setEditRules]=useState<RuleForm[]>([]);
  const [editReviewNote,setEditReviewNote]=useState('');
  const [editConfirmed,setEditConfirmed]=useState(false);
  const [metadataHistory,setMetadataHistory]=useState<{action:string;reviewer_note:string;created_at:string}[]>([]);
  const [verifyOpen,setVerifyOpen] = useState(false);
  const [verifyDates,setVerifyDates] = useState(emptyVerification);
  const [verifiedOriginal,setVerifiedOriginal] = useState(false);
  const [verifyScope,setVerifyScope]=useState<'general'|'specific'>('general');
  const [verifyRules,setVerifyRules]=useState<RuleForm[]>([emptyRule]);
  const [verifyNote,setVerifyNote]=useState('');
  const [file,setFile] = useState<File|null>(null);
  const [busy,setBusy] = useState(false);
  const [confirmation,setConfirmation] = useState<'activate'|'deactivate'|'archive'|null>(null);
  const {push}=useToast();
  const [params] = useSearchParams();
  const linkedDocumentId = params.get('documentId');

  const load=useCallback(async()=>{
    setLoading(true);
    try {
      const rows=await listDocuments(offset,LIMIT);
      setDocuments(rows);
      if(selected) {
        const current=rows.find(d=>d.id===selected.id);
        if(current) setSelected(current);
        else setSelected(await getDocument(selected.id));
      }
    } catch(error) {push({kind:'error',title:'Không tải được danh sách tài liệu',message:errorMessage(error)});}
    finally {setLoading(false);}
  },[offset,push,selected?.id]);
  useEffect(()=>{void load();},[load]);
  useEffect(()=>{
    if(!linkedDocumentId || selected?.id===linkedDocumentId) return;
    let alive=true;
    getDocument(linkedDocumentId).then(doc=>{if(alive)setSelected(doc);})
      .catch(error=>push({kind:'error',title:'Không tìm thấy tài liệu từ approval',message:errorMessage(error)}));
    return ()=>{alive=false;};
  },[linkedDocumentId,selected?.id,push]);

  const filtered=useMemo(()=>documents.filter(doc=>[doc.title,doc.category,doc.document_number||'',doc.id].some(x=>x.toLowerCase().includes(query.toLowerCase()))),[documents,query]);
  const webDoc=!!selected&&webCategories.has(selected.category);
  const portalDoc=!!selected && ['pdf','text','docx','pptx'].includes(selected.source_type) && (()=>{
    try{return new URL(selected.source_url||'').hostname.toLowerCase()==='portal.tnut.edu.vn';}catch{return false;}
  })();
  const canEditFull=!!selected&&['pending','failed'].includes(selected.status);
  const canEditReady=!!selected&&selected.status==='ready';
  const canEdit=canEditFull||canEditReady;
  const canVerify=!!selected&&portalDoc&&selected.status==='ready'&&!selected.is_active&&selected.scope_type==='unknown';
  const uploadAllowed=canEditFull&&['pdf','docx','pptx'].includes(selected?.source_type||'');
  const canToggle=!!selected&&!webDoc&&selected.status==='ready'&&(selected.is_active||selected.scope_type!=='unknown');

  async function perform(op:()=>Promise<unknown>, success:string) {
    setBusy(true);
    try {await op();push({kind:'success',title:success});await load();return true;}
    catch(error){push({kind:'error',title:'Không thể thực hiện',message:errorMessage(error)});return false;}
    finally{setBusy(false);setConfirmation(null);}
  }
  async function handleCreate(e:FormEvent){
    e.preventDefault();
    const saved=await perform(async()=>{
      await createDocument({...createForm,document_number:createForm.document_number||null,source_url:createForm.source_type==='url'?createForm.source_url||null:null});
    },'Đã tạo tài liệu');
    if(saved){setCreateOpen(false);setCreateForm(initialCreate);setOffset(0);}
  }
  async function handleUpload(){if(!selected||!file)return;const saved=await perform(()=>uploadDocumentFile(selected.id,file),'Đã upload file');if(saved)setFile(null);}
  async function confirm(){
    if(!selected||!confirmation)return;
    const id=selected.id;
    if(confirmation==='activate')await perform(()=>activateDocument(id),'Đã kích hoạt tài liệu');
    if(confirmation==='deactivate')await perform(()=>deactivateDocument(id),'Đã tắt tài liệu');
    if(confirmation==='archive')await perform(()=>archiveDocument(id),'Đã lưu trữ tài liệu');
  }
  async function openEdit(){
    if(!selected||!canEdit)return;
    setEdit(fromDocument(selected));setEditReviewNote('');setEditConfirmed(false);
    setEditRules([]);setEditOpen(true);
    if (selected.status==='ready') {
      try {
        const meta=await getReviewedMetadata(selected.id);
        setEditRules(meta.scope_rules.map(mapRule));
        const history=await getMetadataHistory(selected.id);
        setMetadataHistory(history.items);
      } catch(error) {push({kind:'error',title:'Không tải được metadata đã duyệt',message:errorMessage(error)});}
    }
  }
  async function handleSaveEdit(e:FormEvent){
    e.preventDefault();
    if(!selected||!edit||!canEdit)return;
    if(canEditReady&&(!editConfirmed||editReviewNote.trim().length<15)) {
      push({kind:'error',title:'Cần xác nhận nội dung gốc và ghi lý do tối thiểu 15 ký tự'});
      return;
    }
    if (canEditReady&&edit.scope_type==='specific'&&!editRules.some(r=>r.academic_year.trim()||r.cohort.trim()||r.major_group.trim())) {
      push({kind:'error',title:'Scope specific cần ít nhất một giới hạn cụ thể'});return;
    }
    const payload:Record<string,unknown> = {
      title:edit.title.trim(), document_number:edit.document_number.trim()||null,
      category:edit.category.trim(), source_url:edit.source_url.trim()||null,
      issued_at:edit.issued_at||null, effective_from:edit.effective_from||null,
      effective_to:edit.effective_to||null, scope_type:edit.scope_type,
    };
    const ok=await perform(()=>canEditReady
      ? saveReviewedMetadata(selected.id,{
          title:edit.title.trim(),document_number:edit.document_number.trim()||null,
          issued_at:edit.issued_at||null,effective_from:edit.effective_from||null,effective_to:edit.effective_to||null,
          scope_type:edit.scope_type,scope_rules:edit.scope_type==='specific'?editRules.map(ruleForApi):[],
          reviewer_note:editReviewNote.trim(),confirmed_against_original:editConfirmed,
        })
      : patchDocument(selected.id,payload),'Đã lưu chỉnh sửa metadata');
    if(ok){setEditOpen(false);setEdit(null);}
  }
  function openVerify(){
    if(!selected||!canVerify)return;
    setVerifyDates({ issued_at:selected.issued_at??'', effective_from:selected.effective_from??'', effective_to:selected.effective_to??'' });
    setVerifiedOriginal(false);setVerifyScope('general');setVerifyRules([emptyRule]);setVerifyNote('');setVerifyOpen(true);
  }
  async function handleVerify(e:FormEvent){
    e.preventDefault();if(!selected||!verifiedOriginal||!canVerify||verifyNote.trim().length<15)return;
    if(verifyScope==='specific'&&!verifyRules.some(r=>r.academic_year.trim()||r.cohort.trim()||r.major_group.trim())){
      push({kind:'error',title:'Specific cần năm học, khóa hoặc nhóm ngành'});return;
    }
    const ok=await perform(()=>verifyPortalOCR(selected.id,{
      scope_type:verifyScope,
      scope_rules:verifyScope==='specific'?verifyRules.map(ruleForApi):[],
      reviewer_note:verifyNote.trim(),
      issued_at:verifyDates.issued_at||null,
      effective_from:verifyDates.effective_from||null,
      effective_to:verifyDates.effective_to||null,
      confirmed_against_original:verifiedOriginal,
    }),'Đã xác minh phạm vi Portal');
    if(ok)setVerifyOpen(false);
  }

  return <div className="page-stack">
    <SectionHeader title="Kho tài liệu" subtitle="Sửa metadata hợp lệ, xác minh phạm vi Portal và công bố đúng quy trình từng nguồn." action={<div className="row-actions wrap"><Button className="secondary" onClick={()=>void load()}><RefreshCw size={16}/> Làm mới</Button><Button onClick={()=>setCreateOpen(true)}><FilePlus2 size={17}/> Thêm tài liệu</Button></div>}/>
    <GlassCard className="panel-padded document-toolbar"><div className="search-field"><Search size={18}/><Input placeholder="Tìm trong trang hiện tại..." value={query} onChange={e=>setQuery(e.target.value)}/></div><span className="muted micro">Hiển thị {documents.length?offset+1:0}–{offset+documents.length} · {LIMIT} tài liệu/trang</span></GlassCard>
    <div className="documents-layout">
      <GlassCard className="documents-list">
        {loading&&!documents.length?<LoadingState/>:<div className="list-stack">
          {filtered.length===0?<EmptyState title="Không tìm thấy tài liệu" description="Hãy đổi từ khóa hoặc chuyển trang."/>:filtered.map(doc=><button className={`doc-item ${selected?.id===doc.id?'active':''}`} key={doc.id} onClick={()=>{setSelected(doc);setFile(null);}}>
            <div className="doc-item__top"><div className="doc-icon"><FileText size={18}/></div><strong>{truncate(doc.title,64)}</strong><Badge className={`status status--${doc.status}`}>{prettyStatus(doc.status)}</Badge></div>
            <div className="doc-item__meta"><span>{doc.source_type.toUpperCase()}</span><span>v{doc.version_no}</span><span>{doc.category}</span><span>{doc.is_active?'● Đang bật':'○ Đang tắt'}</span></div>
          </button>)}
        </div>}
        <div className="pagination"><span className="muted micro">Trang {Math.floor(offset/LIMIT)+1}</span><div className="row-actions"><Button className="secondary compact" disabled={offset===0} onClick={()=>setOffset(Math.max(0,offset-LIMIT))}><ArrowLeft size={16}/> Trước</Button><Button className="secondary compact" disabled={documents.length<LIMIT} onClick={()=>setOffset(offset+LIMIT)}>Sau <ArrowRight size={16}/></Button></div></div>
      </GlassCard>
      <GlassCard className="document-detail">
        {!selected?<EmptyState title="Chọn một tài liệu" description="Chọn tài liệu bên trái để xem chi tiết, chỉnh sửa hoặc xác minh phạm vi."/>:<>
          <div className="document-detail__header"><div><span className="eyebrow small">DOCUMENT DETAIL · v{selected.version_no}</span><h3>{selected.title}</h3><p>{selected.document_number||'Không có số văn bản'}</p></div><div className="toggle-block"><ToggleSwitch checked={selected.is_active} disabled={!canToggle||busy} onChange={next=>setConfirmation(next?'activate':'deactivate')}/><small>{selected.is_active?'Đang kích hoạt':'Chưa kích hoạt'}</small></div></div>
          {webDoc?<div className="callout caution"><strong>Tài liệu Web:</strong> chỉ được bật/tắt qua RAG Publication. <Link className="text-link" to={`/admin/publication?documentId=${selected.id}`}>Kiểm duyệt & công bố <ExternalLink size={14}/></Link></div>
          :selected.scope_type==='unknown'&&selected.status==='ready'?<div className="callout caution"><strong>Chưa xác minh phạm vi.</strong> Tài liệu `ready` nhưng `scope_type = unknown` chưa thể bật RAG. {canVerify?<Button className="secondary compact" onClick={openVerify}><ShieldCheck size={16}/> Xác minh phạm vi Portal</Button>:<p className="muted micro">Tài liệu chưa đủ điều kiện bật. Hãy kiểm tra phạm vi và ngày hiệu lực trước.</p>}</div>:null}
          {selected.effective_to && Date.parse(`${selected.effective_to}T23:59:59+07:00`) < Date.now() &&
            <div className="callout caution"><strong>Đã qua ngày hiệu lực ({selected.effective_to}).</strong> Không thể bật RAG khi metadata vẫn thể hiện đã hết hạn. Có thể mở <strong>Chỉnh sửa thông tin</strong> để đối chiếu với văn bản chính thức; không tự kéo dài ngày nếu không có căn cứ. Tra cứu lịch sử cần luồng RAG riêng.</div>}
          <div className="detail-grid compact"><div><span>Trạng thái</span><strong>{prettyStatus(selected.status)}</strong></div><div><span>Loại file</span><strong>{selected.source_type.toUpperCase()}</strong></div><div><span>Scope</span><strong>{selected.scope_type}</strong></div><div><span>Ngày cập nhật</span><strong>{formatDateTime(selected.updated_at)}</strong></div></div>
          {selected.source_url&&<a className="text-link" target="_blank" rel="noreferrer" href={selected.source_url}><ExternalLink size={16}/> Mở nguồn tài liệu</a>}
          <div className="metadata-card"><div><strong>Thông tin tài liệu</strong><p className="muted micro">Số văn bản: {selected.document_number||'—'} · Ban hành: {selected.issued_at||'—'} · Hiệu lực: {selected.effective_from||'—'} đến {selected.effective_to||'—'}</p></div>{canEdit?<Button className="secondary" onClick={openEdit}><Pencil size={16}/> Chỉnh sửa thông tin</Button>:<span className="muted micro">Chỉ đọc khi archived/processing; tài liệu ready có quy trình hiệu chỉnh kiểm duyệt.</span>}</div>
          {canEditReady?<p className="muted micro">Tài liệu ready: có thể rà soát metadata, ngày hiệu lực và scope khi không active. Nếu đang active, cần tắt hoặc Withdraw trước khi đổi ngày hiệu lực/scope. URL, file gốc và chuỗi phiên bản không thể chỉnh trực tiếp.</p>:null}
          {uploadAllowed&&<div className="action-panel"><label><span>Chọn file {selected.source_type.toUpperCase()} để upload</span><Input type="file" accept={`.${selected.source_type}`} onChange={e=>setFile(e.target.files?.[0]||null)}/></label><div className="row-actions wrap"><Button disabled={!file||busy} onClick={()=>void handleUpload()}><UploadCloud size={16}/> Upload</Button></div></div>}
          <div className="row-actions wrap detail-actions"><Button className="secondary" disabled={!canEditFull||busy} onClick={()=>void perform(()=>queueDocument(selected.id),'Đã xếp job xử lý')}><Play size={16}/> Queue xử lý</Button><Button className="danger" disabled={selected.status==='archived'||busy} onClick={()=>setConfirmation('archive')}><Archive size={16}/> Lưu trữ mềm</Button></div>
          <div className="muted micro">Document ID: <code>{selected.id}</code></div>
        </>}
      </GlassCard>
    </div>
    <Modal open={createOpen} onClose={()=>setCreateOpen(false)} title="Tạo tài liệu mới"><form className="form-grid two-col" onSubmit={handleCreate}>
      <label className="col-span-2"><span>Tiêu đề *</span><Input required maxLength={255} value={createForm.title} onChange={e=>setCreateForm({...createForm,title:e.target.value})}/></label>
      <label><span>Số văn bản</span><Input value={createForm.document_number} onChange={e=>setCreateForm({...createForm,document_number:e.target.value})}/></label>
      <label><span>Category *</span><Input required value={createForm.category} onChange={e=>setCreateForm({...createForm,category:e.target.value})}/></label>
      <label><span>Định dạng</span><Select value={createForm.source_type} onChange={e=>setCreateForm({...createForm,source_type:e.target.value})}><option value="pdf">PDF</option><option value="docx">DOCX</option><option value="pptx">PPTX</option><option value="url">URL</option></Select></label>
      <label><span>Phạm vi</span><Select value={createForm.scope_type} onChange={e=>setCreateForm({...createForm,scope_type:e.target.value})}><option value="unknown">Chưa xác minh</option><option value="general">Áp dụng chung</option><option value="specific">Có điều kiện</option></Select></label>
      {createForm.source_type==='url'&&<label className="col-span-2"><span>URL chính thức *</span><Input required type="url" value={createForm.source_url} onChange={e=>setCreateForm({...createForm,source_url:e.target.value})}/></label>}
      <div className="row-actions end col-span-2"><Button className="secondary" type="button" onClick={()=>setCreateOpen(false)}>Hủy</Button><Button type="submit" disabled={busy}><FilePlus2 size={16}/> Tạo tài liệu</Button></div>
    </form></Modal>
    <Modal open={editOpen} onClose={()=>setEditOpen(false)} title="Chỉnh sửa thông tin tài liệu">
      {edit&&<form className="form-grid two-col" onSubmit={handleSaveEdit}>
        <label className="col-span-2"><span>Tiêu đề *</span><Input value={edit.title} maxLength={255} required onChange={e=>setEdit({...edit,title:e.target.value})}/></label>
        <label><span>Số văn bản</span><Input value={edit.document_number} maxLength={100} onChange={e=>setEdit({...edit,document_number:e.target.value})}/></label>
        {canEditFull&&<>
          <label><span>Category *</span><Input value={edit.category} required maxLength={100} onChange={e=>setEdit({...edit,category:e.target.value})}/></label>
          <label className="col-span-2"><span>URL nguồn</span><Input type="url" value={edit.source_url} onChange={e=>setEdit({...edit,source_url:e.target.value})}/></label>
        </>}
        <label><span>Ngày ban hành</span><Input type="date" value={edit.issued_at} onChange={e=>setEdit({...edit,issued_at:e.target.value})}/></label>
        <label><span>Hiệu lực từ</span><Input type="date" value={edit.effective_from} onChange={e=>setEdit({...edit,effective_from:e.target.value})}/></label>
        <label><span>Hiệu lực đến</span><Input type="date" value={edit.effective_to} onChange={e=>setEdit({...edit,effective_to:e.target.value})}/></label>
        <label><span>Scope</span><Select value={edit.scope_type} onChange={e=>setEdit({...edit,scope_type:e.target.value as Editable['scope_type']})}><option value="unknown">Chưa xác minh</option><option value="general">Áp dụng chung</option><option value="specific">Có điều kiện</option></Select></label>
        {canEditReady&&edit.scope_type==='specific'&&<div className="col-span-2 form-grid two-col">
          {editRules.map((rule,i)=><div className="metadata-rule" key={i}>
            <label><span>Năm học</span><Input value={rule.academic_year} maxLength={9} placeholder="2026-2027" onChange={e=>setEditRules(v=>v.map((x,j)=>j===i?{...x,academic_year:e.target.value}:x))}/></label>
            <label><span>Khóa</span><Input value={rule.cohort} maxLength={20} placeholder="K62" onChange={e=>setEditRules(v=>v.map((x,j)=>j===i?{...x,cohort:e.target.value}:x))}/></label>
            <label><span>Nhóm ngành</span><Input value={rule.major_group} maxLength={100} onChange={e=>setEditRules(v=>v.map((x,j)=>j===i?{...x,major_group:e.target.value}:x))}/></label>
            <label><span>Ghi chú phạm vi</span><Input value={rule.description} maxLength={500} onChange={e=>setEditRules(v=>v.map((x,j)=>j===i?{...x,description:e.target.value}:x))}/></label>
            <Button type="button" className="secondary compact" onClick={()=>setEditRules(v=>v.filter((_,j)=>j!==i))}>Bỏ quy tắc #{i+1}</Button>
          </div>)}
          <Button type="button" className="secondary compact" disabled={editRules.length>=30} onClick={()=>setEditRules(v=>[...v,{...emptyRule}])}>+ Thêm quy tắc phạm vi</Button>
        </div>}
        {canEditReady&&<div className="col-span-2 form-grid">
          <div className="callout caution">Chỉ sửa metadata nếu đã đối chiếu nguồn chính thức. Không tự kéo dài ngày hiệu lực để vượt khóa. Khi tài liệu đang active, phải Withdraw/Deactivate trước khi đổi ngày hiệu lực hoặc scope.</div>
          <label><span>Lý do hiệu chỉnh (tối thiểu 15 ký tự) *</span><Input value={editReviewNote} maxLength={500} onChange={e=>setEditReviewNote(e.target.value)} placeholder="Đã đối chiếu văn bản gốc và sửa metadata theo..."/></label>
          <label className="check-line"><input type="checkbox" checked={editConfirmed} onChange={e=>setEditConfirmed(e.target.checked)}/><span>Tôi đã kiểm tra nội dung với tài liệu gốc và xác nhận thông tin chỉnh sửa chính xác.</span></label>
          {metadataHistory.length>0&&<details><summary>Lịch sử metadata ({metadataHistory.length})</summary><div className="audit-history">{metadataHistory.slice(0,8).map((h,i)=><p key={i}>{formatDateTime(h.created_at)} · {h.action}: {h.reviewer_note}</p>)}</div></details>}
        </div>}
        <div className="row-actions end col-span-2"><Button className="secondary" type="button" onClick={()=>setEditOpen(false)}>Hủy</Button><Button type="submit" disabled={busy||!edit.title.trim()}><Save size={16}/> Lưu chỉnh sửa</Button></div>
      </form>}
    </Modal>
    <Modal open={verifyOpen} onClose={()=>setVerifyOpen(false)} title="Xác minh nội dung và phạm vi Portal">
      <form className="form-grid" onSubmit={handleVerify}>
        <p className="muted">Hãy mở bài viết/tệp gốc trên Portal và đối chiếu nội dung trích xuất (OCR nếu là PDF/ảnh), tên văn bản, số liệu, ngày hiệu lực và đối tượng áp dụng. Chọn general nếu áp dụng chung; chọn specific nếu có giới hạn theo năm học, khóa hoặc ngành.</p>
        {selected?.source_url&&<a className="text-link" href={selected.source_url} target="_blank" rel="noreferrer"><ExternalLink size={16}/> Mở bài viết gốc trên Portal</a>}
        <label><span>Phạm vi áp dụng *</span><Select value={verifyScope} onChange={e=>setVerifyScope(e.target.value as typeof verifyScope)}><option value="general">Áp dụng chung (general)</option><option value="specific">Có điều kiện (specific)</option></Select></label>
        {verifyScope==='specific'&&<div className="form-grid two-col">
          {verifyRules.map((rule,i)=><div className="metadata-rule" key={i}>
            <label><span>Năm học</span><Input value={rule.academic_year} maxLength={9} placeholder="2026-2027" onChange={e=>setVerifyRules(v=>v.map((x,j)=>j===i?{...x,academic_year:e.target.value}:x))}/></label>
            <label><span>Khóa sinh viên</span><Input value={rule.cohort} maxLength={20} placeholder="K62" onChange={e=>setVerifyRules(v=>v.map((x,j)=>j===i?{...x,cohort:e.target.value}:x))}/></label>
            <label><span>Nhóm ngành</span><Input value={rule.major_group} maxLength={100} onChange={e=>setVerifyRules(v=>v.map((x,j)=>j===i?{...x,major_group:e.target.value}:x))}/></label>
            <label><span>Ghi chú phạm vi</span><Input value={rule.description} maxLength={500} onChange={e=>setVerifyRules(v=>v.map((x,j)=>j===i?{...x,description:e.target.value}:x))}/></label>
            <Button type="button" className="secondary compact" onClick={()=>setVerifyRules(v=>v.filter((_,j)=>j!==i))}>Bỏ quy tắc</Button>
          </div>)}
          <Button type="button" className="secondary compact" disabled={verifyRules.length>=30} onClick={()=>setVerifyRules(v=>[...v,{...emptyRule}])}>+ Thêm quy tắc</Button>
        </div>}
        <div className="form-grid two-col">
          <label><span>Ngày ban hành (nếu có)</span><Input type="date" value={verifyDates.issued_at} onChange={e=>setVerifyDates({...verifyDates,issued_at:e.target.value})}/></label>
          <label><span>Hiệu lực từ (nếu có)</span><Input type="date" value={verifyDates.effective_from} onChange={e=>setVerifyDates({...verifyDates,effective_from:e.target.value})}/></label>
          <label><span>Hiệu lực đến (nếu có)</span><Input type="date" value={verifyDates.effective_to} onChange={e=>setVerifyDates({...verifyDates,effective_to:e.target.value})}/></label>
        </div>
        <label><span>Ghi chú xác minh *</span><Input maxLength={500} value={verifyNote} onChange={e=>setVerifyNote(e.target.value)} placeholder="Đã kiểm tra bài viết/tệp gốc và phạm vi áp dụng..."/></label>
        <label className="check-line"><input type="checkbox" checked={verifiedOriginal} onChange={e=>setVerifiedOriginal(e.target.checked)}/><span>Tôi đã đọc bài viết/tệp gốc, đối chiếu nội dung trích xuất và xác nhận phạm vi khai báo.</span></label>
        <div className="row-actions end"><Button className="secondary" type="button" onClick={()=>setVerifyOpen(false)}>Hủy</Button><Button type="submit" disabled={busy||!verifiedOriginal||verifyNote.trim().length<15}><BadgeCheck size={16}/> Xác nhận phạm vi</Button></div>
      </form>
    </Modal>
    <Modal open={!!confirmation} onClose={()=>setConfirmation(null)} title="Xác nhận thay đổi tài liệu">
      <p>{confirmation==='activate'?'Xác nhận kích hoạt tài liệu cho tìm kiếm RAG?':confirmation==='deactivate'?'Xác nhận dừng truy xuất tài liệu này?':'Lưu trữ mềm tài liệu và ngừng truy xuất RAG nếu đang hoạt động?'}</p>
      <div className="row-actions end"><Button className="secondary" onClick={()=>setConfirmation(null)}>Hủy</Button><Button disabled={busy} onClick={()=>void confirm()}><ShieldCheck size={16}/> Xác nhận</Button></div>
    </Modal>
  </div>;
}
