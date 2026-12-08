import { ArrowLeft, ArrowRight, MessageSquareQuote, RefreshCcw, Star, ThumbsDown } from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';
import { getFeedbackOverview, getLowRated } from '../../api/admin';
import type { LowRatedItem } from '../../api/admin';
import { RatingChart } from '../../charts/RatingChart';
import { Modal } from '../../components/Modal';
import { Badge, Button, EmptyState, GlassCard, LoadingState, SectionHeader, Select, StatCard } from '../../components/UI';
import { useToast } from '../../hooks/useToast';
import { formatDateTime, truncate } from '../../lib/format';
import { errorMessage } from '../../lib/error';

const PAGE_SIZE=10;
export default function FeedbackPage() {
  const [days, setDays] = useState(30);
  const [maxRating,setMaxRating] = useState(2);
  const [offset,setOffset] = useState(0);
  const [overview,setOverview] = useState<Awaited<ReturnType<typeof getFeedbackOverview>>|null>(null);
  const [results,setResults] = useState<Awaited<ReturnType<typeof getLowRated>>|null>(null);
  const [selected,setSelected] = useState<LowRatedItem|null>(null);
  const [loading,setLoading] = useState(true);
  const {push} = useToast();
  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [summary,detail] = await Promise.all([getFeedbackOverview(days),getLowRated(days,maxRating,offset,PAGE_SIZE)]);
      setOverview(summary);setResults(detail);
    } catch(error) {push({kind:'error',title:'Không tải được phản hồi',message:errorMessage(error)});}
    finally {setLoading(false);}
  },[days,maxRating,offset,push]);
  useEffect(()=>{void load();},[load]);
  useEffect(() => {
    let active = true;
    const timer = window.setInterval(async () => {
      if (document.hidden) return;
      try {
        const [summary, detail] = await Promise.all([getFeedbackOverview(days), getLowRated(days,maxRating,offset,PAGE_SIZE)]);
        if (active) {setOverview(summary); setResults(detail);}
      } catch { /* Keep last successful data and allow manual refresh. */ }
    }, 30000);
    return () => {active=false; window.clearInterval(timer);};
  }, [days,maxRating,offset]);
  const total = results?.total??0;
  return <div className="page-stack">
    <SectionHeader title="Chất lượng phản hồi" subtitle="Phân tích các lượt đánh giá thấp; biểu đồ tự làm mới mỗi 30 giây khi tab đang mở." action={<Button className="secondary" onClick={()=>void load()}><RefreshCcw size={16}/> Làm mới</Button>}/>
    <div className="toolbar-row"><span className="muted">Bộ lọc dữ liệu</span><div className="row-actions wrap"><Select aria-label="Khoảng thời gian" value={days} onChange={e=>{setDays(Number(e.target.value));setOffset(0);}}><option value={7}>7 ngày</option><option value={30}>30 ngày</option><option value={90}>90 ngày</option><option value={365}>365 ngày</option></Select><Select aria-label="Mức đánh giá tối đa" value={maxRating} onChange={e=>{setMaxRating(Number(e.target.value));setOffset(0);}}>{[1,2,3,4,5].map(x=><option key={x} value={x}>≤ {x} sao</option>)}</Select></div></div>
    {loading ? <LoadingState/> : <>
      <div className="stat-grid stat-grid--three">
        <StatCard title="Câu trả lời đã đánh giá" value={overview?.rated_answers??0} caption={`Trong ${days} ngày`} icon={<Star size={20}/>}/>
        <StatCard title="Đánh giá trung bình" value={overview?.average_rating?.toFixed(2)??'—'} caption="Thang điểm 5" icon={<MessageSquareQuote size={20}/>}/>
        <StatCard title="Đánh giá thấp" value={overview?.low_rated_count??0} caption={`Mặc định API thống kê là ≤${overview?.low_rating_max??2} sao`} icon={<ThumbsDown size={20}/>}/>
      </div>
      <div className="dashboard-panels">
        <GlassCard className="panel-padded"><SectionHeader title="Phân bố đánh giá" subtitle="Dữ liệu thực từ bảng feedback"/><RatingChart distribution={overview?.rating_distribution??{}}/></GlassCard>
        <GlassCard className="panel-padded"><SectionHeader title="Về các phản hồi"/><p className="muted">Chọn một đánh giá bên dưới để xem câu hỏi, phản hồi AI và nhận xét gốc. Màn hình chỉ đọc, không thay đổi dữ liệu trò chuyện.</p><div className="metric-list"><div className="metric-list__item"><span>Có nhận xét</span><strong>{overview?.commented_feedback??0}</strong></div><div className="metric-list__item"><span>Đang lọc đánh giá</span><strong>≤ {maxRating} sao</strong></div></div></GlassCard>
      </div>
      <GlassCard className="panel-padded">
        <SectionHeader title="Phản hồi cần chú ý" subtitle={`${total} kết quả phù hợp · ${Math.min(offset+1,total)}–${Math.min(offset+PAGE_SIZE,total)}`}/>
        {!results?.items.length ? <EmptyState title="Không có phản hồi phù hợp"/> : <div className="record-grid">
          {results.items.map(item=><button className="record-card" key={item.feedback_id} onClick={()=>setSelected(item)}>
            <div className="record-card__top"><span className="rating-stars">{'★'.repeat(item.rating)}{'☆'.repeat(5-item.rating)}</span><Badge>{item.rating}/5</Badge></div>
            <strong>{truncate(item.question||'Câu hỏi trước đây không còn liên kết',120)}</strong>
            <p>{truncate(item.comment||item.assistant_answer,190)}</p>
            <small>{formatDateTime(item.feedback_created_at)}</small>
          </button>)}
        </div>}
        <div className="pagination"><span className="muted micro">Trang {Math.floor(offset/PAGE_SIZE)+1} / {Math.max(1,Math.ceil(total/PAGE_SIZE))}</span><div className="row-actions"><Button className="secondary compact" disabled={offset===0} onClick={()=>setOffset(Math.max(0,offset-PAGE_SIZE))}><ArrowLeft size={16}/> Trước</Button><Button className="secondary compact" disabled={offset+PAGE_SIZE>=total} onClick={()=>setOffset(offset+PAGE_SIZE)}>Sau <ArrowRight size={16}/></Button></div></div>
      </GlassCard>
    </>}
    <Modal open={!!selected} onClose={()=>setSelected(null)} title="Chi tiết đánh giá"><div className="detail-stack"><Badge>{selected?.rating??0}/5 sao</Badge><div><strong>Câu hỏi</strong><p className="prewrap">{selected?.question||'Không có câu hỏi liên kết'}</p></div><div><strong>Câu trả lời AI</strong><p className="prewrap">{selected?.assistant_answer}</p></div><div><strong>Nhận xét</strong><p className="prewrap">{selected?.comment||'Không có ghi chú'}</p></div><small>{formatDateTime(selected?.feedback_created_at)}</small></div></Modal>
  </div>;
}
