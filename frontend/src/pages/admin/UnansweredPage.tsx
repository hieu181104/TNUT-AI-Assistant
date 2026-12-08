import { ArrowLeft, ArrowRight, CircleHelp, RefreshCcw } from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';
import type { UnansweredItem } from '../../api/admin';
import { getUnanswered } from '../../api/admin';
import { Modal } from '../../components/Modal';
import { Button, EmptyState, GlassCard, LoadingState, SectionHeader, Select, StatCard } from '../../components/UI';
import { useToast } from '../../hooks/useToast';
import { errorMessage } from '../../lib/error';
import { formatDateTime, truncate } from '../../lib/format';

const PAGE_SIZE=12;
export default function UnansweredPage() {
  const [days,setDays] = useState(30);
  const [offset,setOffset] = useState(0);
  const [data,setData] = useState<Awaited<ReturnType<typeof getUnanswered>>|null>(null);
  const [selected,setSelected] = useState<UnansweredItem|null>(null);
  const [loading,setLoading] = useState(true);
  const {push} = useToast();
  const load = useCallback(async () => {
    setLoading(true);
    try {setData(await getUnanswered(days,offset,PAGE_SIZE));}
    catch(error) {push({kind:'error',title:'Không tải được câu hỏi chưa trả lời',message:errorMessage(error)});}
    finally {setLoading(false);}
  },[days,offset,push]);
  useEffect(()=>{void load();},[load]);
  const total=data?.total??0;
  return <div className="page-stack">
    <SectionHeader title="Câu hỏi chưa có lời giải" subtitle="Các câu hỏi mà chatbot trả về insufficient_context; dùng để cải thiện nguồn tri thức." action={<Button className="secondary" onClick={()=>void load()}><RefreshCcw size={16}/> Làm mới</Button>}/>
    <div className="toolbar-row"><Select aria-label="Khoảng thời gian" value={days} onChange={e=>{setDays(Number(e.target.value));setOffset(0);}}><option value={7}>7 ngày</option><option value={30}>30 ngày</option><option value={90}>90 ngày</option><option value={365}>365 ngày</option></Select></div>
    <div className="stat-grid stat-grid--three"><StatCard title="Câu hỏi thiếu ngữ cảnh" value={total} caption={`Trong ${days} ngày gần nhất`} icon={<CircleHelp size={20}/>}/></div>
    <GlassCard className="panel-padded">
      {loading ? <LoadingState/> : !data?.items.length ? <EmptyState title="Không có câu hỏi cần cải thiện"/> : <div className="record-grid">
        {data.items.map(item=><button key={item.assistant_message_id} className="record-card" onClick={()=>setSelected(item)}>
          <div className="record-card__top"><span className="badge">Thiếu ngữ cảnh</span><small>{formatDateTime(item.asked_at)}</small></div>
          <strong>{truncate(item.question,145)}</strong><p>{truncate(item.assistant_answer,160)}</p>
        </button>)}
      </div>}
      <div className="pagination"><span className="muted micro">Trang {Math.floor(offset/PAGE_SIZE)+1} / {Math.max(1,Math.ceil(total/PAGE_SIZE))}</span><div className="row-actions"><Button className="secondary compact" disabled={offset===0} onClick={()=>setOffset(Math.max(0,offset-PAGE_SIZE))}><ArrowLeft size={16}/> Trước</Button><Button className="secondary compact" disabled={offset+PAGE_SIZE>=total} onClick={()=>setOffset(offset+PAGE_SIZE)}>Sau <ArrowRight size={16}/></Button></div></div>
    </GlassCard>
    <Modal open={!!selected} onClose={()=>setSelected(null)} title="Chi tiết câu hỏi"><div className="detail-stack"><div><strong>Câu hỏi</strong><p className="prewrap">{selected?.question}</p></div><div><strong>Phản hồi AI</strong><p className="prewrap">{selected?.assistant_answer}</p></div><small>Thời điểm hỏi: {formatDateTime(selected?.asked_at)}</small></div></Modal>
  </div>;
}
