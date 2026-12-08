import { useId, useMemo, useState } from 'react';
import type { DailyStatistics } from '../api/admin';

const WIDTH = 780;
const HEIGHT = 262;
const L = 48; const R = 20; const T = 20; const B = 42;
const graphW = WIDTH - L - R; const graphH = HEIGHT - T - B;

const fmt = (day: string) => {
  const parts = day.split('-');
  return parts.length >= 3 ? `${parts[2]}/${parts[1]}` : day;
};

export function ActivityChart({ data }: {data: DailyStatistics[]}) {
  const id = useId().replace(/:/g, '');
  const [hover, setHover] = useState<number | null>(null);
  const series = useMemo(() => data.map(d => ({ x: d.date, question: d.questions || 0, answered: d.answered || 0 })), [data]);
  if (!series.length) return <div className="chart-empty">API chưa có số liệu theo ngày trong khoảng thời gian này.</div>;
  const max = Math.max(4, ...series.map(d => Math.max(d.question, d.answered)));
  const cap = Math.ceil(max / 4) * 4;
  const px = (i: number) => L + (series.length < 2 ? graphW / 2 : (i * graphW) / (series.length - 1));
  const py = (value: number) => T + graphH - (value / cap) * graphH;
  const path = (key: 'question'|'answered') => series.map((item, i) => `${i === 0 ? 'M' : 'L'} ${px(i)} ${py(item[key])}`).join(' ');
  const area = `${path('question')} L ${px(series.length - 1)} ${py(0)} L ${px(0)} ${py(0)} Z`;
  const ticks = [...new Set([0, Math.floor((series.length - 1)/4), Math.floor((series.length-1)/2), Math.floor((series.length-1)*3/4), series.length - 1])];
  return <div className="activity-chart" role="group" aria-label="Biểu đồ số câu hỏi và câu trả lời theo ngày">
    <svg viewBox={`0 0 ${WIDTH} ${HEIGHT}`} preserveAspectRatio="xMidYMid meet" role="img" aria-label="Biểu đồ số câu hỏi màu xanh và số câu trả lời đúng màu tím">
      <defs>
        <linearGradient id={`fill-${id}`} x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor="#5b9cff" stopOpacity=".26"/><stop offset="1" stopColor="#5b9cff" stopOpacity=".015"/></linearGradient>
      </defs>
      {[0,1,2,3,4].map(i => {
        const val = cap * i / 4;
        return <g key={i}><line x1={L} x2={WIDTH-R} y1={py(val)} y2={py(val)} stroke="currentColor" opacity=".10" strokeDasharray="4 5"/><text x={L-12} y={py(val)+4} textAnchor="end" fontSize="12" fill="currentColor" opacity=".6">{val}</text></g>;
      })}
      <path d={area} fill={`url(#fill-${id})`}/>
      <path d={path('question')} fill="none" stroke="#4d91f6" strokeWidth="3.5" strokeLinecap="round" strokeLinejoin="round"/>
      <path d={path('answered')} fill="none" stroke="#9d7bef" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" strokeDasharray="8 5"/>
      {ticks.map(i => <text key={i} x={px(i)} y={HEIGHT-14} fontSize="12" textAnchor="middle" fill="currentColor" opacity=".66">{fmt(series[i].x)}</text>)}
      {hover !== null && <g>
        <line x1={px(hover)} x2={px(hover)} y1={T} y2={py(0)} stroke="#619dec" strokeDasharray="3 4"/>
        <circle cx={px(hover)} cy={py(series[hover].question)} r="6" fill="#4d91f6" stroke="white" strokeWidth="3"/>
        <circle cx={px(hover)} cy={py(series[hover].answered)} r="5" fill="#9d7bef" stroke="white" strokeWidth="2"/>
      </g>}
      {series.map((item, i) => <rect key={item.x} x={px(i)-Math.max(3,graphW/series.length/2)} y={T} width={Math.max(6,graphW/series.length)} height={graphH} fill="transparent" onMouseEnter={()=>setHover(i)} onMouseLeave={()=>setHover(null)}><title>{`${fmt(item.x)}: ${item.question} câu hỏi, ${item.answered} trả lời đạt`}</title></rect>)}
    </svg>
    <div className="chart-footer">
      <span><i className="chart-dot blue"/> Câu hỏi</span><span><i className="chart-dot purple"/> Đã trả lời</span>
      <span className="chart-footnote">{hover !== null ? `${fmt(series[hover].x)} · ${series[hover].question} câu hỏi · ${series[hover].answered} đã trả lời` : 'Di chuột lên biểu đồ để xem số liệu'}</span>
    </div>
  </div>;
}
