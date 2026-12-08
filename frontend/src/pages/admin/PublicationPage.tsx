import { AlertTriangle, ArrowRightLeft, BookOpenCheck, ExternalLink, FileClock, History, RefreshCcw, Search, ShieldCheck, ShieldOff } from 'lucide-react';
import { FormEvent, useCallback, useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { getDocument, getDocumentVersions, getPublicationHistory, publicationPreview, publishDocument, withdrawDocument } from '../../api/admin';
import type { PublishDocumentPayload, ScopeRulePayload } from '../../api/admin';
import { Modal } from '../../components/Modal';
import { Badge, Button, EmptyState, GlassCard, Input, LoadingState, SectionHeader, Select, TextArea, ToggleSwitch } from '../../components/UI';
import { useToast } from '../../hooks/useToast';
import { errorMessage } from '../../lib/error';
import { formatDateTime } from '../../lib/format';
import type { DocumentItem, PublicationHistoryResponse, PublicationPreview } from '../../types';

const emptyConfirm={read:false,privacy:false,validity:false};
export default function PublicationPage(){
  const [params,setParams]=useSearchParams();
  const [searchId,setSearchId]=useState(params.get('documentId')??'');
  const [document,setDocument]=useState<DocumentItem|null>(null);
  const [preview,setPreview]=useState<PublicationPreview|null>(null);
  const [history,setHistory]=useState<PublicationHistoryResponse|null>(null);
  const [versions,setVersions]=useState<{document_id:string;version_no:number;is_active:boolean;status:string;scope_type:string;replaces_document_id?:string|null}[]>([]);
  const [loading,setLoading]=useState(false);
  const [busy,setBusy]=useState(false);
  const [note,setNote]=useState('');
  const [scopeType,setScopeType]=useState<''|'general'|'specific'>('');
  const [rule,setRule]=useState({academic_year:'',cohort:'',major_group:'',description:''});
  const [flags,setFlags]=useState(emptyConfirm);
  const [replacePrevious,setReplacePrevious]=useState(false);
  const [withdrawOpen,setWithdrawOpen]=useState(false);
  const [withdrawNote,setWithdrawNote]=useState('');
  const {push}=useToast();

  const lookup=useCallback(async(id:string)=>{
    if(!id.trim())return;
    setLoading(true);
    try {
      const [doc,p,h,v]=await Promise.all([getDocument(id.trim()),publicationPreview(id.trim()),getPublicationHistory(id.trim()),getDocumentVersions(id.trim())]);
      setDocument(doc);setPreview(p);setHistory(h);setVersions(v.items);setScopeType(doc.scope_type==='general'||doc.scope_type==='specific'?doc.scope_type:'');setNote('');setFlags(emptyConfirm);setReplacePrevious(false);
    } catch(error){setDocument(null);setPreview(null);setHistory(null);setVersions([]);push({kind:'error',title:'Không tải được hồ sơ công bố',message:errorMessage(error)});}
    finally{setLoading(false);}
  },[push]);
  useEffect(()=>{const id=params.get('documentId');if(id){setSearchId(id);void lookup(id);}},[params,lookup]);
  async function onLookup(e:FormEvent){e.preventDefault();if(searchId.trim()){setParams({documentId:searchId.trim()});void lookup(searchId.trim());}}
  async function handlePublish(){
    if(!document||!preview||!scopeType)return;
    const rules:ScopeRulePayload[]=scopeType==='specific'?[{academic_year:rule.academic_year||null,cohort:rule.cohort||null,major_group:rule.major_group||null,description:rule.description||null}]:[];
    if(scopeType==='specific'&&!rule.academic_year&&!rule.cohort&&!rule.major_group){push({kind:'error',title:'Phạm vi chưa hợp lệ',message:'Chọn ít nhất một giới hạn khóa, năm học hoặc nhóm ngành.'});return;}
    if(note.trim().length<15||!Object.values(flags).every(Boolean)){push({kind:'error',title:'Cần xác nhận kiểm duyệt'});return;}
    const payload:PublishDocumentPayload={scope_type:scopeType,scope_rules:rules,confirmed_read_extracted_content:flags.read,confirmed_no_private_data:flags.privacy,confirmed_validity_and_scope:flags.validity,reviewer_note:note.trim(),replace_previous_active:replacePrevious};
    setBusy(true);
    try{await publishDocument(document.id,payload);push({kind:'success',title:'Đã công bố tài liệu vào RAG'});await lookup(document.id);}
    catch(error){push({kind:'error',title:'Publish thất bại',message:errorMessage(error)});}
    finally{setBusy(false);}
  }
  async function handleWithdraw(){
    if(!document||withdrawNote.trim().length<15)return;
    setBusy(true);
    try{await withdrawDocument(document.id,withdrawNote.trim());push({kind:'success',title:'Đã thu hồi tài liệu khỏi RAG'});setWithdrawOpen(false);await lookup(document.id);}
    catch(error){push({kind:'error',title:'Thu hồi thất bại',message:errorMessage(error)});}
    finally{setBusy(false);}
  }
  const ready=!!preview&&!preview.readiness.blocking_reasons.length&&preview.status==='ready'&&preview.readiness.chunks>0&&preview.readiness.chunks===preview.readiness.embeddings;
  const canPublish=ready&&!!document&&!document.is_active&&!!scopeType&&note.trim().length>=15&&Object.values(flags).every(Boolean)&&(scopeType==='general'||!!(rule.academic_year||rule.cohort||rule.major_group));
  return <div className="page-stack">
    <SectionHeader title="RAG Publication" subtitle="Công bố/thu hồi tài liệu Web có kiểm duyệt, giữ nguyên lịch sử và quản lý phiên bản."/>
    <GlassCard className="panel-padded"><form className="publication-lookup" onSubmit={onLookup}><div className="search-field"><Search size={18}/><Input value={searchId} placeholder="Nhập document_id từ Kho tài liệu" onChange={e=>setSearchId(e.target.value)}/></div><Button type="submit" disabled={!searchId.trim()}><Search size={16}/> Tra cứu</Button>{document&&<Button type="button" className="secondary" onClick={()=>void lookup(document.id)}><RefreshCcw size={16}/> Làm mới</Button>}</form></GlassCard>
    {loading?<LoadingState/>:!preview||!document?<EmptyState title="Nhập ID để xem xét tài liệu" description="Bạn có thể vào Kho tài liệu và chọn 'Mở RAG Publication'."/>:<>
      <div className="two-columns publication-overview">
        <GlassCard className="panel-padded"><SectionHeader title="Thông tin tài liệu" action={<Badge>{document.category}</Badge>}/><h3 className="document-title">{document.title}</h3><div className="detail-grid"><div><span>Version</span><strong>v{document.version_no}</strong></div><div><span>Trạng thái</span><strong>{document.status}</strong></div><div><span>Đang công bố</span><strong>{document.is_active?'Có':'Chưa'}</strong></div><div><span>Scope hiện tại</span><strong>{document.scope_type}</strong></div></div>{document.source_url&&<a className="text-link" href={document.source_url} target="_blank" rel="noreferrer"><ExternalLink size={16}/> Mở bài viết chính thức</a>}
          {preview.attachment?.url&&<a className="text-link" href={preview.attachment.url} target="_blank" rel="noreferrer"><ExternalLink size={16}/> Mở đúng tệp đính kèm: {preview.attachment.name}</a>}
          {preview.attachment?.url&&<p className="muted micro">Một bài viết có thể có nhiều PDF độc lập. Hệ thống công bố theo từng tệp đính kèm, không buộc thay thế PDF khác cùng bài viết.</p>}</GlassCard>
        <GlassCard className="panel-padded"><SectionHeader title="Kiểm tra điều kiện" action={<ShieldCheck size={18}/>}/><div className="metric-list"><div className="metric-list__item"><span>Chunks</span><strong>{preview.readiness.chunks}</strong></div><div className="metric-list__item"><span>Embeddings</span><strong>{preview.readiness.embeddings}</strong></div><div className="metric-list__item"><span>Điều kiện chưa đạt</span><strong>{preview.readiness.blocking_reasons.length}</strong></div></div>{!ready?<div className="callout caution">Chưa thể publish: {preview.readiness.blocking_reasons.join('; ')||'Tài liệu chưa ready hoặc chưa đủ embeddings.'}</div>:<div className="callout success">Tài liệu đủ điều kiện kỹ thuật. Admin vẫn phải tự kiểm tra toàn bộ nội dung.</div>}</GlassCard>
      </div>
      <div className="two-columns">
        <GlassCard className="panel-padded"><SectionHeader title="Nội dung trích xuất mẫu" subtitle="Các chunk đầu tiên, không thay thế việc đọc toàn bộ tài liệu."/>{preview.sample_chunks.map(c=><div className="chunk-card" key={c.chunk_index}><strong>Chunk #{c.chunk_index}</strong><p>{c.content}</p></div>)}{!preview.sample_chunks.length&&<EmptyState title="Chưa có chunk mẫu"/>}</GlassCard>
        <GlassCard className="panel-padded publication-form">
          <SectionHeader title="Xác nhận công bố" subtitle="Mọi tùy chọn đều do Admin xác nhận thủ công."/>
          <label><span>Phạm vi tài liệu *</span><Select value={scopeType} onChange={e=>setScopeType(e.target.value as typeof scopeType)}><option value="">Chọn phạm vi</option><option value="general">Áp dụng chung (general)</option><option value="specific">Có điều kiện (specific)</option></Select></label>
          {scopeType==='specific'&&<div className="form-grid scope-form"><label><span>Năm học (nếu có)</span><Input value={rule.academic_year} onChange={e=>setRule({...rule,academic_year:e.target.value})} placeholder="2026-2027" maxLength={9}/></label><label><span>Khóa (nếu có)</span><Input value={rule.cohort} onChange={e=>setRule({...rule,cohort:e.target.value})} placeholder="K62" maxLength={20}/></label><label><span>Nhóm ngành (nếu có)</span><Input value={rule.major_group} onChange={e=>setRule({...rule,major_group:e.target.value})} maxLength={100}/></label><label><span>Ghi chú phạm vi</span><Input value={rule.description} onChange={e=>setRule({...rule,description:e.target.value})} maxLength={500}/></label></div>}
          <label><span>Ghi chú công bố (tối thiểu 15 ký tự) *</span><TextArea value={note} rows={3} onChange={e=>setNote(e.target.value)} placeholder="Đã xác minh nguồn, thời hạn, phạm vi áp dụng và văn bản trích xuất..."/></label>
          <div className="check-stack"><label className="check-line"><input type="checkbox" checked={flags.read} onChange={e=>setFlags({...flags,read:e.target.checked})}/><span>Đã đọc toàn bộ nội dung trích xuất</span></label><label className="check-line"><input type="checkbox" checked={flags.privacy} onChange={e=>setFlags({...flags,privacy:e.target.checked})}/><span>Không chứa dữ liệu riêng tư cần bảo vệ</span></label><label className="check-line"><input type="checkbox" checked={flags.validity} onChange={e=>setFlags({...flags,validity:e.target.checked})}/><span>Đã xác minh hiệu lực và phạm vi</span></label></div>
          {preview.replaces_document_id&&<div className="replacement-row"><div><strong>Phiên bản thay thế</strong><p className="micro muted">Tắt bản đang active và bật bản mới trong cùng giao dịch nếu quan hệ phiên bản hợp lệ.</p></div><ToggleSwitch checked={replacePrevious} onChange={setReplacePrevious}/></div>}
          <div className="row-actions wrap"><Button disabled={!canPublish||busy} onClick={()=>void handlePublish()}><BookOpenCheck size={17}/> Công bố RAG</Button><Button className="danger" disabled={!document.is_active||busy} onClick={()=>setWithdrawOpen(true)}><ShieldOff size={17}/> Thu hồi</Button></div>
        </GlassCard>
      </div>
      <div className="two-columns"><GlassCard className="panel-padded"><SectionHeader title="Lịch sử công bố" action={<History size={18}/>}/>{history?.items.length?<div className="simple-table">{history.items.map((item,i)=><div className="simple-row vertical" key={`${item.action}-${i}`}><div className="row-actions wrap"><Badge>{item.action}</Badge><span className="muted micro">{formatDateTime(item.created_at)}</span></div><p className="prewrap">{item.reviewer_note}</p></div>)}</div>:<EmptyState title="Chưa có lịch sử"/>}</GlassCard><GlassCard className="panel-padded"><SectionHeader title="Các phiên bản cùng nguồn" action={<FileClock size={18}/>}/><div className="simple-table">{versions.map(v=><button className="simple-row" key={v.document_id} onClick={()=>setParams({documentId:v.document_id})}><span>Phiên bản {v.version_no}</span><Badge>{v.status}</Badge><span>{v.is_active?'● Active':'○ Inactive'}</span><ArrowRightLeft size={15}/></button>)}</div></GlassCard></div>
    </>}
    <Modal open={withdrawOpen} title="Xác nhận thu hồi tài liệu" onClose={()=>setWithdrawOpen(false)}><p>Thao tác này ngừng đưa tài liệu vào truy xuất RAG nhưng vẫn giữ embeddings và lịch sử.</p><label><span>Lý do thu hồi (tối thiểu 15 ký tự)</span><TextArea rows={3} value={withdrawNote} onChange={e=>setWithdrawNote(e.target.value)}/></label><div className="row-actions end"><Button className="secondary" onClick={()=>setWithdrawOpen(false)}>Hủy</Button><Button className="danger" disabled={busy||withdrawNote.trim().length<15} onClick={()=>void handleWithdraw()}><AlertTriangle size={16}/> Xác nhận thu hồi</Button></div></Modal>
  </div>;
}
