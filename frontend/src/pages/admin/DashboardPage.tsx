import { ArrowUpRight, Clock3, DownloadCloud, MessageCircleQuestion, MessagesSquare, RefreshCcw, ShieldCheck, Star, TrendingUp } from 'lucide-react';
import { useCallback, useState } from 'react';
import { Link } from 'react-router-dom';
import { getDailyStatistics, getFeedbackOverview, getStatisticsOverview, getUnanswered, getWebReviewSummary } from '../../api/admin';
import { ActivityChart } from '../../charts/ActivityChart';
import { RatingChart } from '../../charts/RatingChart';
import { Badge, Button, EmptyState, GlassCard, LoadingState, SectionHeader, StatCard } from '../../components/UI';
import { useAutoRefresh } from '../../hooks/useAutoRefresh';
import { formatDateTime, truncate } from '../../lib/format';

export default function DashboardPage() {
  const [days, setDays] = useState<7|30|90>(30);
  const fetcher = useCallback(async () => {
    const [overview, daily, feedback, review, unanswered] = await Promise.all([
      getStatisticsOverview(days),
      getDailyStatistics(days),
      getFeedbackOverview(days),
      getWebReviewSummary(),
      getUnanswered(days, 0, 4),
    ]);
    return {overview,daily,feedback,review,unanswered};
  }, [days]);
  const {data,loading,refresh,updatedAt,error,refreshing} = useAutoRefresh(fetcher,30000);
  return <div className="page-stack dashboard-page">
    <section className="dashboard-hero glass-card">
      <div className="dashboard-hero__copy">
        <span className="eyebrow"><span className="live-dot"/> TNUT AI • LIVE ANALYTICS</span>
        <h1>Chào mừng trở lại <span className="heading-gradient">👋</span></h1>
        <p>Hiệu năng chatbot, tài liệu và phản hồi người dùng — cập nhật trực tiếp từ hệ thống.</p>
      </div>
      <div className="dashboard-hero__art" aria-hidden="true"><div className="orb orb--yellow"/><div className="orb orb--violet"/><div className="orb orb--blue"/><TrendingUp size={56}/></div>
    </section>
    <div className="toolbar-row">
      <div className="auto-refresh-chip"><span className="live-dot"/> Tự làm mới sau 30 giây {updatedAt && <span className="muted">· {formatDateTime(updatedAt.toISOString())}</span>}</div>
      <div className="row-actions wrap">
        <div className="segmented" aria-label="Chọn khoảng thời gian">
          {([7,30,90] as const).map(d => <button key={d} aria-pressed={days===d} className={days===d?'active':''} onClick={()=>setDays(d)}>{d} ngày</button>)}
        </div>
        <Button className="secondary compact" onClick={refresh} disabled={refreshing}><RefreshCcw size={16} className={refreshing?'spin':''}/><span>Làm mới</span></Button>
      </div>
    </div>
    {error && <div className="callout caution">Không thể cập nhật thống kê: {error}. {data && 'Đang hiển thị dữ liệu tải thành công gần nhất.'}</div>}
    {loading && !data ? <LoadingState/> : data ? <>
      <div className="stat-grid">
        <StatCard title="Tổng câu hỏi" value={data.overview.questions.toLocaleString('vi-VN')} caption={`Trong ${days} ngày gần nhất`} icon={<MessagesSquare size={20}/>}/>
        <StatCard title="Đã trả lời" value={data.overview.answered.toLocaleString('vi-VN')} caption={`${data.overview.assistant_responses} phản hồi AI`} icon={<ShieldCheck size={20}/>}/>
        <StatCard title="Đánh giá trung bình" value={data.feedback.average_rating != null ? `${data.feedback.average_rating.toFixed(1)} / 5` : '—'} caption={`${data.feedback.rated_answers} lượt đánh giá`} icon={<Star size={20}/>}/>
        <StatCard title="Chờ kiểm duyệt" value={data.review.review_inbox.pending??0} caption="Web Review Inbox" icon={<DownloadCloud size={20}/>}/>
      </div>
      <div className="dashboard-panels">
        <GlassCard className="panel-padded dashboard-activity">
          <SectionHeader title="Hoạt động chatbot" subtitle="Thống kê dữ liệu thực tế theo ngày" action={<Badge className="badge-live">Live API</Badge>}/>
          <ActivityChart data={data.daily}/>
        </GlassCard>
        <GlassCard className="panel-padded dashboard-ratings">
          <SectionHeader title="Đánh giá người dùng" subtitle="Phân bố đánh giá 1–5 sao" action={<Star size={18} color="#f2bc55"/>}/>
          <RatingChart distribution={data.feedback.rating_distribution}/>
          <Link className="text-link" to="/admin/feedback">Chi tiết phản hồi <ArrowUpRight size={15}/></Link>
        </GlassCard>
      </div>
      <div className="dashboard-panels dashboard-panels--bottom">
        <GlassCard className="panel-padded">
          <SectionHeader title="Câu hỏi cần cải thiện" subtitle={`${data.unanswered.total} câu hỏi thiếu ngữ cảnh trong ${days} ngày`}/>
          {data.unanswered.items.length ? <div className="insight-list">
            {data.unanswered.items.map(item => <div className="insight-list__item" key={item.assistant_message_id}>
              <span className="insight-icon"><MessageCircleQuestion size={18}/></span>
              <div><strong>{truncate(item.question,120)}</strong><small>{formatDateTime(item.asked_at)}</small></div>
            </div>)}
          </div> : <EmptyState title="Chưa có câu hỏi thiếu ngữ cảnh" description="Dữ liệu sẽ xuất hiện khi có câu hỏi cần cải thiện."/>}
          <Link to="/admin/unanswered" className="text-link">Xem danh sách câu hỏi <ArrowUpRight size={15}/></Link>
        </GlassCard>
        <GlassCard className="panel-padded">
          <SectionHeader title="Tình trạng hệ thống" subtitle="Số liệu được tổng hợp trực tiếp từ API"/>
          <div className="metric-list">
            <div className="metric-list__item"><span>AI cần làm rõ</span><strong>{data.overview.needs_clarification}</strong></div>
            <div className="metric-list__item"><span>Không đủ ngữ cảnh</span><strong>{data.overview.insufficient_context}</strong></div>
            <div className="metric-list__item"><span>Lỗi tạo phản hồi</span><strong>{data.overview.errors}</strong></div>
            <div className="metric-list__item"><span>Đánh giá thấp (≤2 sao)</span><strong>{data.feedback.low_rated_count}</strong></div>
          </div>
          <div className="hero-metric compact"><Clock3 size={20}/><div><strong>{data.overview.average_response_time_ms?.toLocaleString('vi-VN')??'—'} ms</strong><span>Thời gian phản hồi trung bình</span></div></div>
        </GlassCard>
      </div>
      <p className="muted micro">Số liệu cập nhật mỗi 30 giây khi tab hiển thị.</p>
    </> : <EmptyState title="Không có dữ liệu để hiển thị" description="Hãy xác nhận Backend đang chạy và API quản trị đã được đăng nhập."/>}
  </div>;
}
