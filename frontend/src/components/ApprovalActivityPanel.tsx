import { ArrowLeft, ArrowRight, ExternalLink, FileClock, RefreshCcw, ShieldCheck, RotateCcw } from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { getApprovalActivity, refreshBlockedHtml, retryBlockedHtml } from '../api/admin';
import type { ApprovalActivityResponse } from '../api/admin';
import { Badge, Button, EmptyState, GlassCard, LoadingState, SectionHeader, Select } from './UI';
import { useToast } from '../hooks/useToast';
import { errorMessage } from '../lib/error';
import { formatDateTime } from '../lib/format';

const PAGE_SIZE = 30;

function phase(item: ApprovalActivityResponse['items'][number]) {
  if (item.state === 'approved') return { name: 'Chờ tác vụ nhập', tone: 'waiting' };
  if (item.state === 'processing') return { name: 'Đang nhập tài liệu', tone: 'working' };
  if (item.state === 'failed' || item.state === 'blocked') return { name: `Nhập ${item.state}`, tone: 'error' };
  if (item.document_id && item.is_active) return { name: 'Đã công bố RAG', tone: 'active' };
  if (item.latest_job_status === 'success' && item.document_status === 'ready') return { name: 'Embedding xong · chưa công bố', tone: 'ready' };
  if (item.latest_job_status === 'failed') return { name: 'Worker lỗi', tone: 'error' };
  if (item.latest_job_status === 'processing') return { name: 'Worker đang xử lý', tone: 'working' };
  if (item.latest_job_status === 'queued') return { name: 'Chờ Worker tạo embedding', tone: 'waiting' };
  if (item.state === 'linked_existing') return { name: 'Tài liệu đã tồn tại', tone: 'ready' };
  if (item.state === 'queued') return { name: 'Document đã tạo · chờ Worker', tone: 'waiting' };
  return { name: 'Chưa có trạng thái tài liệu', tone: 'muted' };
}

export default function ApprovalActivityPanel() {
  const [hours, setHours] = useState(24);
  const [kind, setKind] = useState<'all'|'ingest'|'version'>('all');
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<ApprovalActivityResponse|null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [updatedAt,setUpdatedAt] = useState<Date|null>(null);
  const { push } = useToast();

  const load = useCallback(async (quiet = false) => {
    if (!quiet) setLoading(true);
    else setRefreshing(true);
    try {
      const result = await getApprovalActivity(hours, offset, PAGE_SIZE, kind);
      setData(result);
      setUpdatedAt(new Date());
    } catch (error) {
      push({kind:'error',title:'Không tải được lịch sử duyệt nhập',message:errorMessage(error)});
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [hours, kind, offset, push]);

  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    const timer = window.setInterval(() => {if (!document.hidden) void load(true);}, 30000);
    return () => window.clearInterval(timer);
  }, [load]);

  async function refreshHtml(caseId:string){
    try {
      const result=await refreshBlockedHtml(caseId);
      push({kind:'success',title:'Đã lập case HTML mới',message:`Case ${result.new_case_id.slice(0,14)}...; vào Review Inbox để xem và duyệt lại.`});
      await load(true);
    } catch(error) {push({kind:'error',title:'Không thể quét lại HTML',message:errorMessage(error)});}
  }

  async function recoverHtml(caseId:string){
    if (!window.confirm('Chỉ khôi phục nếu HTML hiện tại có cùng SHA-256 với nội dung đã duyệt. Nếu khác, bạn cần tạo case mới và duyệt lại. Tiếp tục?')) return;
    try {
      await retryBlockedHtml(caseId);
      push({kind:'success',title:'Đã khôi phục phê duyệt HTML',message:'Đã xác thực đúng SHA và lưu bản chụp; worker nhập tài liệu sẽ xử lý ở trạng thái INACTIVE.'});
      await load(true);
    } catch(error) {push({kind:'error',title:'Không thể khôi phục phê duyệt cũ',message:errorMessage(error)});}
  }

  return <GlassCard className="panel-padded approval-activity">
    <SectionHeader title="Tài liệu đã duyệt nhập" subtitle="Hiển thị theo thời điểm phê duyệt; theo dõi từ Review Inbox → document → Worker → RAG."
      action={<div className="row-actions wrap"><Select aria-label="Khoảng thời gian" value={String(hours)} onChange={e=>{setHours(Number(e.target.value));setOffset(0);}}><option value="24">24 giờ gần nhất</option><option value="72">3 ngày gần nhất</option><option value="168">7 ngày gần nhất</option><option value="720">30 ngày gần nhất</option></Select><Select aria-label="Loại phê duyệt" value={kind} onChange={e=>{setKind(e.target.value as typeof kind);setOffset(0);}}><option value="all">Tất cả loại</option><option value="ingest">Duyệt nhập mới</option><option value="version">Duyệt phiên bản</option></Select><Button className="secondary" disabled={refreshing} onClick={()=>void load(true)}><RefreshCcw size={16}/> Làm mới</Button></div>}/>
    <p className="muted micro">{data?`Có ${data.total} quyết định trong khoảng thời gian đã chọn · trang ${Math.floor(offset/PAGE_SIZE)+1}`:'Đang kết nối...'}{updatedAt?` · cập nhật ${formatDateTime(updatedAt.toISOString())}`:''} · tự cập nhật 30 giây khi tab hiển thị.</p>
    {loading&&!data?<LoadingState/>:!data?.items.length?<EmptyState title="Không có hồ sơ phê duyệt trong khoảng thời gian này" description="Bạn có thể chọn khoảng thời gian dài hơn hoặc duyệt nhập tài liệu mới."/>:
      <div className="approval-scroll" role="region" aria-label="Danh sách tài liệu duyệt nhập có thanh cuộn" tabIndex={0}>
        <div className="approval-table">
          <div className="approval-table__head"><span>Tài liệu</span><span>Phê duyệt</span><span>Document / Worker</span><span>Tiến độ</span><span>Thao tác</span></div>
          {data.items.map(item=>{
            const p=phase(item);
            return <div className="approval-table__row" key={`${item.approval_kind}:${item.case_id}`}>
              <div className="approval-table__cell approval-table__title"><strong title={item.file_name}>{item.document_title || item.file_name}</strong><small>{item.source} · {item.file_kind.toUpperCase()} · {item.approval_kind==='version'?'Phiên bản':'Tài liệu mới'}</small>{item.article_url&&<a href={item.article_url} className="text-link" target="_blank" rel="noreferrer"><ExternalLink size={13}/> Bài gốc</a>}</div>
              <div className="approval-table__cell"><Badge>{item.state}</Badge><small>{formatDateTime(item.approved_at_utc)}</small></div>
              <div className="approval-table__cell"><small className="approval-mono" title={item.document_id??undefined}>{item.document_id||'Chưa có document_id'}</small><small>Doc: {item.document_status||'—'} · Job: {item.latest_job_status||'—'}</small>{item.chunks>0&&<small>{item.chunks} chunks · {item.active_chunks} active</small>}</div>
              <div className="approval-table__cell"><Badge className={`approval-phase approval-phase--${p.tone}`}>{p.name}</Badge>{item.last_error&&<small title={item.last_error}>Lỗi nhập: {item.last_error}</small>}{item.latest_job_error&&<small title={item.latest_job_error}>Lỗi Worker: {item.latest_job_error}</small>}</div>
              <div className="approval-table__actions"><span className="approval-mobile-label">Thao tác</span>
                {item.state==='blocked'&&item.file_kind==='html'&&item.last_error?.includes('HTML text changed after review')&&<Button className="secondary compact" onClick={()=>void refreshHtml(item.case_id)}><RotateCcw size={14}/> Quét lại HTML → case mới</Button>}
                {item.state==='blocked'&&item.file_kind==='html'&&item.last_error?.includes('HTML text changed after review')&&<Button className="secondary compact" onClick={()=>void recoverHtml(item.case_id)}><ShieldCheck size={14}/> Khôi phục nếu SHA không đổi</Button>}
                {item.document_id&&<Link className="button secondary compact" to={`/admin/documents?documentId=${item.document_id}`}><FileClock size={15}/> Kho tài liệu</Link>}
                {item.document_id&&item.document_status==='ready'?<Link className="button compact" to={`/admin/publication?documentId=${item.document_id}`}><ShieldCheck size={15}/> {item.is_active?'Xem công bố':'Công bố RAG'}</Link>:<span className="muted micro">{item.document_id?'Chưa ready để công bố':'Chờ tạo document'}</span>}
              </div>
            </div>;
          })}
        </div>
      </div>}
    <div className="pagination"><span className="muted micro">Hiển thị {data?.total?offset+1:0}–{offset+(data?.items.length||0)}/{data?.total||0} quyết định</span><div className="row-actions"><Button className="secondary compact" disabled={loading||offset<=0} onClick={()=>setOffset(Math.max(0,offset-PAGE_SIZE))}><ArrowLeft size={16}/> Trước</Button><Button className="secondary compact" disabled={loading||offset+PAGE_SIZE >= (data?.total||0)} onClick={()=>setOffset(offset+PAGE_SIZE)}>Sau <ArrowRight size={16}/></Button></div></div>
  </GlassCard>;
}
